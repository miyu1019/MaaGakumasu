"""HIF 战斗 5 态事件驱动执行状态机（零 maa 导入）。"""
from __future__ import annotations

import enum
import math
from typing import Any, Callable, Optional, Protocol, Sequence, runtime_checkable
from dataclasses import dataclass

import numpy as np

from extensions.hif import battle_vision as _battle_vision
from extensions.hif.ui_vision import coerce_box4

from .trace import BattleTraceRecorder
from .settle import (
    StageMode,
    SettleConfig,
    SettleDecision,
    FastProbeResult,
    AdaptiveSettleController,
)
from .transport import BattleTransport, NetworkRetryTimeoutError


class BattleState(str, enum.Enum):
    WAIT_ANIMATION = "WAIT_ANIMATION"
    HAND_SETTLING = "HAND_SETTLING"
    READY_TO_ACT = "READY_TO_ACT"
    SELECTING = "SELECTING"
    CONFIRMING = "CONFIRMING"


class BattleFatalError(RuntimeError):
    """战斗执行不可恢复错误。"""


@dataclass(frozen=True)
class SelectionSnapshot:
    panel_open: bool = False
    target_orange_badge: bool = False
    any_orange_badge: bool = False
    same_title_panel: bool = True
    max_card_rise_px: float = 0.0
    baseline_inner_mad: float = 0.0
    selected_index: int = -1  # -1=未选中, >=0=明确选中槽, -2=外部残留/歧义抬牌


@runtime_checkable
class PerceptionEngine(Protocol):
    """战斗感知引擎协议。"""

    def fast_probe(self, frame: np.ndarray, prev_frame: Optional[np.ndarray] = None) -> FastProbeResult:
        ...

    def full_perceive(self, frame: np.ndarray, **kwargs: Any) -> Any:
        ...


@runtime_checkable
class DecisionCallback(Protocol):
    """出牌决策回调协议。"""

    def __call__(self, frame_state: Any) -> dict[str, Any]:
        ...


@dataclass(frozen=True)
class BattleMachineConfig:
    tick_interval_s: float = 0.070
    wait_animation_timeout_s: float = 15.0
    hand_settling_timeout_s: float = 15.0
    stall_soft_reset_s: float = 120.0
    stall_fatal_grace_s: float = 30.0
    network_retry_wall_cap_s: float = 300.0
    deselect_pos: tuple[int, int] = (5, 5)
    skip_button_pos: tuple[int, int] = (655, 780)
    card_detail_close_pos: tuple[int, int] = (360, 1220)
    drink_detail_close_pos: tuple[int, int] = (215, 1180)
    max_deselect_attempts: int = 3
    max_select_retry_clicks: int = 1
    max_confirm_retry_clicks: int = 1
    battle_end_confirm_ticks: int = 2
    play_confirm_ticks: int = 2
    deselect_confirm_live_frames: int = 3
    select_confirm_live_frames: int = 2
    retry_safe_live_frames: int = 2
    max_safe_card_rise_px: float = 8.0
    baseline_stable_mad_max: float = 2.0
    confirm_hand_change_mad_min: float = 6.0


@dataclass(frozen=True)
class TickOutcome:
    state: BattleState
    prev_state: BattleState
    action: str
    sleep_s: float
    finished: bool = False
    finish_reason: Optional[str] = None
    stage_mode: StageMode = StageMode.PROBING


@dataclass(frozen=True)
class BattleRunSummary:
    status: str
    ticks: int
    confirmed_plays: int
    confirmed_skips: int
    soft_resets: int
    stage_mode: StageMode
    last_state: BattleState


def _is_bgr_frame(image: Any) -> bool:
    return (
        isinstance(image, np.ndarray)
        and image.ndim == 3
        and image.shape[0] > 0
        and image.shape[1] > 0
        and image.shape[2] >= 3
    )


def _extract_box_and_label(item: Any) -> tuple[Optional[list[int]], str]:
    if isinstance(item, dict):
        parsed = coerce_box4(item.get("box"), require_positive=True)
        label = str(item.get("yolo_label") or item.get("label") or "")
    elif hasattr(item, "box"):
        parsed = coerce_box4(getattr(item, "box", None), require_positive=True)
        label = str(getattr(item, "yolo_label", None) or getattr(item, "label", None) or "")
    else:
        label = ""
        parsed = coerce_box4(item, require_positive=True)
        if parsed is None and isinstance(item, (tuple, list)) and len(item) == 2:
            parsed = coerce_box4(item[0], require_positive=True)
    return (list(parsed) if parsed is not None else None), label


def _extract_box(item: Any) -> Optional[list[int]]:
    box, _ = _extract_box_and_label(item)
    return box


def _canonicalize_card_box(box: Sequence[int], label: str = "") -> list[int]:
    bx, by, bw, bh = int(box[0]), int(box[1]), int(box[2]), int(box[3])
    # 仅外扩呼吸框（w>196 或 h>258）回收至 188x250，避免右截断 suggestions 左移出卡。
    if bw > 196 or bh > 258:
        cx, cy, cw, ch = _battle_vision._canonical_hand_card_box(bx, by, bw, bh, yolo_label=label or None)
        return [int(cx), int(cy), int(cw), int(ch)]
    return [bx, by, bw, bh]


def _extract_cards(frame_state: Any) -> list[Any]:
    if frame_state is None:
        return []
    if isinstance(frame_state, dict):
        cards = frame_state.get("cards")
        if cards is None:
            cards = frame_state.get("hand_cards") or frame_state.get("hand") or []
        return list(cards)
    for attr in ("cards", "hand_cards", "hand"):
        val = getattr(frame_state, attr, None)
        if val is not None:
            return list(val)
    return []


def _extract_extra_detections(frame_state: Any) -> list[Any]:
    if frame_state is None:
        return []
    if isinstance(frame_state, dict):
        raw = frame_state.get("raw_detections") or frame_state.get("flight_boxes") or []
        return list(raw)
    for attr in ("raw_detections", "flight_boxes", "detections"):
        val = getattr(frame_state, attr, None)
        if val is not None:
            return list(val)
    return []


def _extract_remaining_turns(frame_state: Any) -> Optional[int]:
    if frame_state is None:
        return None
    hud = frame_state.get("hud") if isinstance(frame_state, dict) else getattr(frame_state, "hud", None)
    if hud is None:
        return None
    val = hud.get("remaining_turns") if isinstance(hud, dict) else getattr(hud, "remaining_turns", None)
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    return None


def _card_nameplate_strip(
    box: Any,
    boxes: Sequence[Any],
    frame_h: int,
    frame_w: int,
) -> Optional[tuple[int, int, int, int]]:
    raw_box, label = _extract_box_and_label(box)
    if raw_box is None:
        return None
    bx, by, bw, bh = _canonicalize_card_box(raw_box, label)
    if bw <= 0 or bh <= 0:
        return None
    vis_right = bx + bw
    for other in boxes:
        o_raw, o_label = _extract_box_and_label(other)
        if o_raw is None:
            continue
        ox, oy, ow, oh = _canonicalize_card_box(o_raw, o_label)
        if ox >= bx + 50 and oy < by + bh and oy + oh > by:
            vis_right = min(vis_right, ox - 2)
    x0 = max(0, bx + 8)
    x1 = min(frame_w, vis_right - 8)
    bot = min(frame_h, by + bh, 1134) if frame_h >= 1134 else min(frame_h, by + bh)
    y0 = max(0, bot - 28)
    y1 = max(y0, bot - 4)
    if x1 - x0 < 12 or y1 - y0 < 8:
        return None
    return x0, y0, x1, y1


def compute_card_interior_mad(
    baseline_frame: Any,
    current_frame: Any,
    card_boxes: Sequence[Any],
) -> float:
    """计算手牌名字条内区相对基线的平均 MAD（与 perception.compute_local_card_band_mad 统一，无有效牌框返 nan）。"""
    if not (_is_bgr_frame(baseline_frame) and _is_bgr_frame(current_frame)):
        return math.nan
    if baseline_frame.shape != current_frame.shape:
        return 999.0
    if not card_boxes:
        return math.nan
    try:
        from .perception import compute_local_card_band_mad as _local_mad_fn

        mad_val = _local_mad_fn(current_frame, baseline_frame, card_boxes)
        return float(mad_val) if mad_val is not None else math.nan
    except ImportError:
        pass

    # 无 cv2 环境纯 numpy 等价实现（与 perception.compute_local_card_band_mad 同掩码语义）。
    img_h, img_w = int(current_frame.shape[0]), int(current_frame.shape[1])
    band_y0, band_y1 = max(0, 1104), min(img_h, 1130)
    if band_y1 - band_y0 < 8:
        return math.nan
    mask = np.zeros((band_y1 - band_y0, img_w), dtype=bool)
    for item in card_boxes:
        raw_box, label = _extract_box_and_label(item)
        if raw_box is None:
            continue
        bx, by, bw, bh = _canonicalize_card_box(raw_box, label)
        if bw <= 0 or bh <= 0:
            continue
        iy0, iy1 = max(band_y0, by), min(band_y1, by + bh)
        if iy1 - iy0 < 8:
            continue
        ix0 = max(20, bx + 8)
        ix1 = min(min(img_w, 700), bx + bw - 8)
        if ix1 - ix0 < 16:
            continue
        mask[iy0 - band_y0 : iy1 - band_y0, ix0:ix1] = True
    if not mask.any():
        return math.nan
    a = baseline_frame[band_y0:band_y1, :, :3].astype(np.int16)
    b = current_frame[band_y0:band_y1, :, :3].astype(np.int16)
    return float(np.abs(a - b)[mask].mean())


def _estimate_card_rise_px(
    baseline_frame: Any,
    current_frame: Any,
    card_boxes: Sequence[Any],
) -> float:
    if not (_is_bgr_frame(baseline_frame) and _is_bgr_frame(current_frame)) or baseline_frame.shape != current_frame.shape:
        return 0.0
    h, w = current_frame.shape[:2]
    max_rise = 0.0
    for box in card_boxes or ():
        strip = _card_nameplate_strip(box, card_boxes, h, w)
        if strip is None:
            continue
        x0, y0, x1, y1 = strip
        base_patch = baseline_frame[y0:y1, x0:x1, :3].astype(np.float32)
        cur_zero = current_frame[y0:y1, x0:x1, :3].astype(np.float32)
        mad0 = float(np.abs(base_patch - cur_zero).mean())
        if mad0 < 2.0:
            continue
        b0 = base_patch - float(base_patch.mean())
        b_norm = float(np.linalg.norm(b0))
        c0 = cur_zero - float(cur_zero.mean())
        c_norm = float(np.linalg.norm(c0))
        ncc0 = float(np.sum(b0 * c0) / (b_norm * c_norm)) if (b_norm > 1e-3 and c_norm > 1e-3) else 0.0

        best_mad = mad0
        best_mad_shift = 0
        best_ncc = -1.0
        best_ncc_shift = 0
        for shift in range(8, 65, 2):
            if y0 - shift < 0:
                break
            shifted = current_frame[y0 - shift : y1 - shift, x0:x1, :3].astype(np.float32)
            mad = float(np.abs(base_patch - shifted).mean())
            if mad < best_mad:
                best_mad = mad
                best_mad_shift = shift
            if b_norm > 1e-3:
                s0 = shifted - float(shifted.mean())
                s_norm = float(np.linalg.norm(s0))
                if s_norm > 1e-3:
                    ncc = float(np.sum(b0 * s0) / (b_norm * s_norm))
                    if ncc > best_ncc:
                        best_ncc = ncc
                        best_ncc_shift = shift
        if best_ncc_shift >= 8 and best_ncc >= 0.85 and best_ncc >= (ncc0 + 0.15):
            max_rise = max(max_rise, float(best_ncc_shift))
        elif best_mad_shift >= 8 and best_mad < min(mad0 * 0.65, 6.0):
            max_rise = max(max_rise, float(best_mad_shift))
    return max_rise


def default_probe_selection(
    frame: Any,
    *,
    target_box: Optional[Sequence[int]] = None,
    card_boxes: Sequence[Sequence[int]] = (),
    baseline_frame: Any = None,
    selected_frame: Any = None,
    metrics: Any = None,
) -> SelectionSnapshot:
    """零 YOLO 选卡状态探测，优先复用 metrics 字段否则回退像素判定。"""
    panel_attr = getattr(metrics, "panel_open", None) if metrics is not None else None
    if panel_attr is not None:
        panel_open = bool(panel_attr)
    else:
        panel_open = _battle_vision.panel_title_roi(frame) is not None if _is_bgr_frame(frame) else False

    parsed_target = coerce_box4(target_box, require_positive=True) if target_box is not None else None

    orange_attr = getattr(metrics, "target_orange_badge", None) if metrics is not None else None
    if orange_attr is None and metrics is not None:
        orange_attr = getattr(metrics, "orange_badge", None)
    if orange_attr is not None:
        target_orange = bool(orange_attr)
    elif parsed_target is not None and _is_bgr_frame(frame):
        target_orange = _battle_vision.detect_select_badge_orange(frame, list(parsed_target))
    else:
        target_orange = False

    any_orange_attr = getattr(metrics, "any_orange_badge", None) if metrics is not None else None
    non_target_orange = False
    if any_orange_attr is not None:
        any_orange = bool(any_orange_attr)
        non_target_orange = any_orange and (not target_orange)
    else:
        t_cx = (parsed_target[0] + parsed_target[2] * 0.5) if parsed_target is not None else None
        if _is_bgr_frame(frame):
            for b in card_boxes:
                b_raw, _ = _extract_box_and_label(b)
                if b_raw is None:
                    continue
                if _battle_vision.detect_select_badge_orange(frame, list(b_raw)):
                    if t_cx is None or abs((b_raw[0] + b_raw[2] * 0.5) - t_cx) > 30.0:
                        non_target_orange = True
                        break
        any_orange = target_orange or non_target_orange

    same_panel_attr = getattr(metrics, "same_title_panel", None) if metrics is not None else None
    if same_panel_attr is not None:
        same_panel = bool(same_panel_attr)
    elif selected_frame is not None and _is_bgr_frame(selected_frame) and _is_bgr_frame(frame):
        same_panel = _battle_vision.same_title_panel(selected_frame, frame)
    else:
        same_panel = panel_open

    mad_attr = getattr(metrics, "baseline_inner_mad", None) if metrics is not None else None
    if mad_attr is not None:
        baseline_mad = float(mad_attr)
    elif baseline_frame is not None:
        baseline_mad = compute_card_interior_mad(baseline_frame, frame, card_boxes)
    else:
        baseline_mad = float(getattr(metrics, "bar_mad", 0.0)) if metrics is not None else 0.0

    rise_attr = getattr(metrics, "max_card_rise_px", None) if metrics is not None else None
    if rise_attr is not None:
        max_rise = float(rise_attr)
    elif getattr(metrics, "any_card_raised", False):
        max_rise = 28.0
    elif baseline_frame is not None:
        max_rise = _estimate_card_rise_px(baseline_frame, frame, card_boxes)
    else:
        max_rise = 0.0

    sel_idx_attr = getattr(metrics, "selected_index", None) if metrics is not None else None
    if sel_idx_attr is not None:
        selected_index = int(sel_idx_attr)
    elif parsed_target is not None:
        # 选牌态过渡帧（单帧 panel_open/orange 分离或目标牌刚开始抬起 max_rise>=8）严禁直接判 -2 自取消。
        if target_orange and panel_open:
            selected_index = 0
        elif non_target_orange:
            selected_index = -2
        else:
            selected_index = -1
    elif panel_open or any_orange or max_rise >= 8.0:
        selected_index = -2
    else:
        selected_index = -1

    return SelectionSnapshot(
        panel_open=panel_open,
        target_orange_badge=target_orange,
        any_orange_badge=any_orange,
        same_title_panel=same_panel,
        max_card_rise_px=max_rise,
        baseline_inner_mad=baseline_mad,
        selected_index=selected_index,
    )


class BattleStateMachine:
    """战斗 5 态事件驱动状态机。"""

    def __init__(
        self,
        transport: BattleTransport,
        perception: PerceptionEngine,
        decide_callback: DecisionCallback,
        *,
        settle: Optional[AdaptiveSettleController] = None,
        trace: Optional[BattleTraceRecorder] = None,
        config: Optional[BattleMachineConfig] = None,
        selection_probe: Optional[Callable[..., SelectionSnapshot]] = None,
        on_play_confirmed: Optional[Callable[[dict[str, Any]], Any]] = None,
        on_move_cards: Optional[Callable[[np.ndarray], Any]] = None,
        on_action: Optional[Callable[[dict[str, Any], Any], Any]] = None,
        on_close_card_detail: Optional[Callable[[np.ndarray], Any]] = None,
        on_close_drink_detail: Optional[Callable[[np.ndarray], Any]] = None,
        on_wait_animation_timeout: Optional[Callable[[np.ndarray], Any]] = None,
    ) -> None:
        self.transport: BattleTransport = transport
        self.perception: PerceptionEngine = perception
        self.decide_callback: DecisionCallback = decide_callback
        self.settle: AdaptiveSettleController = settle or AdaptiveSettleController(SettleConfig())
        self.trace: BattleTraceRecorder = trace or BattleTraceRecorder(debug_enabled=False)
        self.config: BattleMachineConfig = config or BattleMachineConfig()
        self._selection_probe = selection_probe or default_probe_selection
        self._on_play_confirmed = on_play_confirmed
        self._on_move_cards = on_move_cards
        self._on_action = on_action
        self._on_close_card_detail = on_close_card_detail
        self._on_close_drink_detail = on_close_drink_detail
        self._on_wait_animation_timeout = on_wait_animation_timeout

        now = self.transport.now()
        self.state: BattleState = BattleState.WAIT_ANIMATION
        self._state_entered_at: float = now
        self._prev_frame: Optional[np.ndarray] = None
        self._pending_ready_frame: Optional[np.ndarray] = None
        self._pending_ready_metrics: Optional[FastProbeResult] = None

        self._active_decision: Optional[dict[str, Any]] = None
        self._target_slot: int = -1
        self._target_box: Optional[list[int]] = None
        self._pre_select_frame: Optional[np.ndarray] = None
        self._pre_select_boxes: list[list[int]] = []
        self._selected_frame: Optional[np.ndarray] = None
        self._select_click_at: float = 0.0
        self._select_attempts: int = 0
        self._select_confirm_live_frames: int = 0
        self._select_retry_safe_live_frames: int = 0
        self._select_ambiguous_live_frames: int = 0
        self._confirm_click_at: float = 0.0
        self._confirm_attempts: int = 0
        self._confirm_transition_ticks: int = 0
        self._confirm_saw_skip_gone: bool = False
        self._confirm_still_selected_live_frames: int = 0
        self._deselect_live_frames: int = 0
        self._deselect_live_ms: float = 0.0
        self._deselect_last_live_ts: Optional[float] = None
        self._external_deselect_attempts: int = 0

        self.confirmed_plays: int = 0
        self.confirmed_skips: int = 0
        self.soft_resets: int = 0
        self._last_remaining_turns: Optional[int] = None
        self._progress_signature: tuple[Any, ...] = (None, 0, 0, 0)
        self._extra_progress_count: int = 0
        self._last_progress_at: float = now
        self._recovery_deadline: Optional[float] = None
        self._battle_end_ticks: int = 0
        self._network_error_started_at: Optional[float] = None
        self._ticks: int = 0

    def mark_progress(self, *, remaining_turns: Optional[int] = None) -> None:
        """通知外部业务进展以重置停滞看门狗。"""
        if isinstance(remaining_turns, int) and not isinstance(remaining_turns, bool):
            self._last_remaining_turns = remaining_turns
        self._extra_progress_count += 1
        self.settle.notify_flow_progress()
        self._refresh_progress_watchdog(self.transport.now())

    def _transition(
        self,
        new_state: BattleState,
        *,
        now_s: float,
        reason: str,
        image: Optional[np.ndarray] = None,
        payload: Optional[dict[str, Any]] = None,
    ) -> None:
        prev = self.state
        if prev != new_state:
            self.state = new_state
            self._state_entered_at = now_s
            self.trace.record(
                "transition",
                state=new_state.value,
                prev_state=prev.value,
                stage_mode=self.settle.stage_mode.value,
                reason=reason,
                payload=payload,
                image=image,
            )

    def _clear_selection_context(self) -> None:
        self._active_decision = None
        self._target_slot = -1
        self._target_box = None
        self._pre_select_frame = None
        self._pre_select_boxes = []
        self._selected_frame = None
        self._select_attempts = 0
        self._select_confirm_live_frames = 0
        self._select_retry_safe_live_frames = 0
        self._select_ambiguous_live_frames = 0
        self._confirm_attempts = 0
        self._confirm_transition_ticks = 0
        self._confirm_saw_skip_gone = False
        self._confirm_still_selected_live_frames = 0
        self._deselect_live_frames = 0
        self._deselect_live_ms = 0.0
        self._deselect_last_live_ts = None

    def _refresh_progress_watchdog(self, now_s: float) -> None:
        sig = (
            self._last_remaining_turns,
            self.confirmed_plays,
            self.confirmed_skips,
            self._extra_progress_count,
        )
        if sig != self._progress_signature:
            self._progress_signature = sig
            self._last_progress_at = now_s
            self._recovery_deadline = None

    def _check_stall_watchdog(self, now_s: float, frame: Optional[np.ndarray]) -> bool:
        self._refresh_progress_watchdog(now_s)
        if (now_s - self._last_progress_at) < self.config.stall_soft_reset_s:
            return False
        if self._recovery_deadline is None:
            self.soft_resets += 1
            self._recovery_deadline = now_s + self.config.stall_fatal_grace_s
            self.trace.record(
                "soft_reset",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="stall_120s_soft_reset",
                payload={
                    "stalled_s": round(now_s - self._last_progress_at, 3),
                    "grace_s": self.config.stall_fatal_grace_s,
                },
                image=frame,
            )
            self._perform_soft_reset(now_s, frame)
            return True
        if now_s >= self._recovery_deadline:
            self.trace.record(
                "fatal",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="stall_recovery_exhausted",
                payload={"stalled_s": round(now_s - self._last_progress_at, 3)},
                image=frame,
            )
            raise BattleFatalError("HIF本战: 120秒停滞软复位后30秒仍无业务进展，致命终止")
        return False

    def _perform_soft_reset(self, now_s: float, frame: Optional[np.ndarray]) -> None:
        if frame is not None:
            metrics = self.perception.fast_probe(frame, self._prev_frame)
            if getattr(metrics, "card_detail_open", False):
                self._dismiss_card_detail(frame)
            if getattr(metrics, "drink_detail_open", False):
                self._dismiss_drink_detail(frame)
        self.transport.click(*self.config.deselect_pos)
        self._clear_selection_context()
        self._external_deselect_attempts = 0
        self.settle.reset_settle()
        self._transition(BattleState.WAIT_ANIMATION, now_s=now_s, reason="soft_reset")

    def _dismiss_card_detail(self, frame: np.ndarray) -> None:
        if self._on_close_card_detail is not None:
            self._on_close_card_detail(frame)
        else:
            self.transport.click(*self.config.card_detail_close_pos)

    def _dismiss_drink_detail(self, frame: np.ndarray) -> None:
        if self._on_close_drink_detail is not None:
            self._on_close_drink_detail(frame)
        else:
            self.transport.click(*self.config.drink_detail_close_pos)

    def _capture_and_probe(self) -> tuple[np.ndarray, FastProbeResult, SettleDecision, float]:
        t0 = self.transport.now()
        try:
            frame = self.transport.screencap()
        except NetworkRetryTimeoutError as exc:
            self.trace.record(
                "fatal",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="network_retry_wall_cap",
                payload={"error": str(exc)},
            )
            raise
        now = self.transport.now()
        cap_ms = max(0.0, (now - t0) * 1000.0)
        if cap_ms <= 0.0:
            reported = getattr(self.transport, "last_screencap_ms", 0.0)
            if isinstance(reported, (int, float)) and math.isfinite(reported) and reported > 0.0:
                cap_ms = float(reported)
        metrics = self.perception.fast_probe(frame, self._prev_frame)
        self._prev_frame = frame
        if getattr(metrics, "network_error_visible", False):
            if self._network_error_started_at is None:
                self._network_error_started_at = now
            elif (now - self._network_error_started_at) >= self.config.network_retry_wall_cap_s:
                self.trace.record(
                    "fatal",
                    state=self.state.value,
                    stage_mode=self.settle.stage_mode.value,
                    reason="network_retry_wall_cap",
                    payload={"elapsed_s": round(now - self._network_error_started_at, 3)},
                    image=frame,
                )
                raise NetworkRetryTimeoutError(
                    f"HIF通信错误持续超过{self.config.network_retry_wall_cap_s:.0f}秒未恢复，安全停止"
                )
        else:
            self._network_error_started_at = None
        decision = self.settle.observe(metrics, now_s=now, screencap_ms=cap_ms)
        return frame, metrics, decision, now

    def _handle_common_overlays(
        self,
        frame: np.ndarray,
        metrics: FastProbeResult,
        now_s: float,
        *,
        dismiss_card_detail: bool = True,
    ) -> Optional[TickOutcome]:
        prev = self.state
        if getattr(metrics, "battle_end_visible", False):
            self._battle_end_ticks += 1
            if self._battle_end_ticks >= self.config.battle_end_confirm_ticks:
                self.trace.record(
                    "transition",
                    state="BATTLE_END",
                    prev_state=prev.value,
                    stage_mode=self.settle.stage_mode.value,
                    reason="battle_end_confirmed",
                    image=frame,
                )
                return TickOutcome(
                    state=self.state,
                    prev_state=prev,
                    action="battle_end",
                    sleep_s=0.0,
                    finished=True,
                    finish_reason="battle_end",
                    stage_mode=self.settle.stage_mode,
                )
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="battle_end_confirming",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )
        self._battle_end_ticks = 0

        if getattr(metrics, "move_cards_open", False):
            self._clear_selection_context()
            self.settle.reset_settle()
            if self._on_move_cards is not None:
                if self._on_move_cards(frame):
                    self.mark_progress()
            self._transition(BattleState.WAIT_ANIMATION, now_s=now_s, reason="move_cards_open", image=frame)
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="move_cards",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        if dismiss_card_detail and getattr(metrics, "card_detail_open", False):
            self._dismiss_card_detail(frame)
            self._clear_selection_context()
            self.settle.reset_settle()
            self._transition(BattleState.WAIT_ANIMATION, now_s=now_s, reason="close_card_detail", image=frame)
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="close_card_detail",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        if getattr(metrics, "drink_detail_open", False):
            self._dismiss_drink_detail(frame)
            self._clear_selection_context()
            self.settle.reset_settle()
            self._transition(BattleState.WAIT_ANIMATION, now_s=now_s, reason="close_drink_detail", image=frame)
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="close_drink_detail",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )
        return None

    def _detect_lingering_raised_card(self, cards: Sequence[Any], frame: np.ndarray) -> bool:
        cboxes: list[list[int]] = []
        for card in cards:
            raw_box, label = _extract_box_and_label(card)
            if raw_box is not None:
                cboxes.append(_canonicalize_card_box(raw_box, label))
        if not cboxes:
            return False
        resting_ys = sorted(b[1] for b in cboxes if b[1] >= 880)
        baseline_y = resting_ys[len(resting_ys) // 2] if resting_ys else 885
        for box in cboxes:
            rise = baseline_y - box[1]
            if rise >= 18:
                return True
            if rise >= self.config.max_safe_card_rise_px and _is_bgr_frame(frame):
                if _battle_vision.is_raised_hand_box(frame, box, baseline_y):
                    return True
        return False

    def _try_clear_external_selection(self, now_s: float, frame: np.ndarray, reason: str) -> TickOutcome:
        prev = self.state
        if self._external_deselect_attempts < self.config.max_deselect_attempts:
            self._external_deselect_attempts += 1
            self.transport.click(*self.config.deselect_pos)
            self.trace.record(
                "reject_click",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason=reason,
                payload={"attempt": self._external_deselect_attempts, "pos": list(self.config.deselect_pos)},
                image=frame,
            )
            self.settle.reset_settle()
            self._transition(BattleState.HAND_SETTLING, now_s=now_s, reason="clear_external_selection")
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="clear_external_selection",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )
        self._external_deselect_attempts = 0
        self.settle.reset_settle()
        self.trace.record(
            "stall",
            state=self.state.value,
            stage_mode=self.settle.stage_mode.value,
            reason="external_selection_clear_exhausted",
            image=frame,
        )
        self._transition(BattleState.WAIT_ANIMATION, now_s=now_s, reason="external_selection_exhausted")
        return TickOutcome(
            state=self.state,
            prev_state=prev,
            action="external_selection_exhausted",
            sleep_s=self.config.tick_interval_s,
            stage_mode=self.settle.stage_mode,
        )

    def _step_wait_animation(self) -> TickOutcome:
        prev = self.state
        frame, metrics, settle_dec, now = self._capture_and_probe()
        if self._check_stall_watchdog(now, frame):
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="soft_reset",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )
        overlay = self._handle_common_overlays(frame, metrics, now)
        if overlay is not None:
            return overlay

        if metrics.skip_visible and not metrics.flashing:
            if settle_dec.settled:
                self._pending_ready_frame = frame
                self._pending_ready_metrics = metrics
                self._transition(
                    BattleState.READY_TO_ACT,
                    now_s=now,
                    reason="fast_settled_from_wait",
                    payload={"min_settle_ms": round(settle_dec.min_settle_ms, 1)},
                )
                return TickOutcome(
                    state=self.state,
                    prev_state=prev,
                    action="enter_ready",
                    sleep_s=0.0,
                    stage_mode=self.settle.stage_mode,
                )
            self._transition(BattleState.HAND_SETTLING, now_s=now, reason="skip_visible_no_flash")
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="enter_settling",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        if (now - self._state_entered_at) >= self.config.wait_animation_timeout_s:
            self.trace.record(
                "stall",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="wait_animation_timeout",
                payload={"elapsed_s": round(now - self._state_entered_at, 3)},
                image=frame,
            )
            if self._on_wait_animation_timeout is not None:
                self._on_wait_animation_timeout(frame)
            self._state_entered_at = now
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="wait_animation_timeout",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        return TickOutcome(
            state=self.state,
            prev_state=prev,
            action="waiting_animation",
            sleep_s=self.config.tick_interval_s,
            stage_mode=self.settle.stage_mode,
        )

    def _step_hand_settling(self) -> TickOutcome:
        prev = self.state
        frame, metrics, settle_dec, now = self._capture_and_probe()
        if self._check_stall_watchdog(now, frame):
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="soft_reset",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )
        overlay = self._handle_common_overlays(frame, metrics, now)
        if overlay is not None:
            return overlay

        if not metrics.skip_visible:
            self.settle.reset_settle()
            self._transition(BattleState.WAIT_ANIMATION, now_s=now, reason="skip_disappeared")
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="back_to_wait",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        if settle_dec.settled:
            self._pending_ready_frame = frame
            self._pending_ready_metrics = metrics
            self._transition(
                BattleState.READY_TO_ACT,
                now_s=now,
                reason=settle_dec.reason,
                payload={
                    "min_settle_ms": round(settle_dec.min_settle_ms, 1),
                    "elapsed_ms": round(settle_dec.settle_elapsed_ms, 1),
                    "live_frames": settle_dec.stable_live_frames,
                    "low_mask_bypass": settle_dec.low_mask_bypass,
                },
            )
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="settled",
                sleep_s=0.0,
                stage_mode=self.settle.stage_mode,
            )

        if (now - self._state_entered_at) >= self.config.hand_settling_timeout_s:
            self.settle.reset_settle()
            self.trace.record(
                "stall",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="hand_settling_timeout",
                payload={"elapsed_s": round(now - self._state_entered_at, 3)},
                image=frame,
            )
            self._transition(BattleState.WAIT_ANIMATION, now_s=now, reason="hand_settling_timeout")
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="hand_settling_timeout",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        return TickOutcome(
            state=self.state,
            prev_state=prev,
            action=settle_dec.reason,
            sleep_s=self.config.tick_interval_s,
            stage_mode=self.settle.stage_mode,
        )

    def _step_ready_to_act(self) -> TickOutcome:
        prev = self.state
        if self._pending_ready_frame is not None:
            frame = self._pending_ready_frame
            metrics = self._pending_ready_metrics
            self._pending_ready_frame = None
            self._pending_ready_metrics = None
            now = self.transport.now()
        else:
            frame, metrics, _, now = self._capture_and_probe()
            overlay = self._handle_common_overlays(frame, metrics, now)
            if overlay is not None:
                return overlay
            if not metrics.skip_visible:
                self.settle.reset_settle()
                self._transition(BattleState.WAIT_ANIMATION, now_s=now, reason="skip_lost_before_decide")
                return TickOutcome(
                    state=self.state,
                    prev_state=prev,
                    action="skip_lost",
                    sleep_s=self.config.tick_interval_s,
                    stage_mode=self.settle.stage_mode,
                )
            if metrics.flashing:
                self.settle.reset_settle()
                self._transition(BattleState.HAND_SETTLING, now_s=now, reason="flashing_before_decide")
                return TickOutcome(
                    state=self.state,
                    prev_state=prev,
                    action="flashing",
                    sleep_s=self.config.tick_interval_s,
                    stage_mode=self.settle.stage_mode,
                )

        if self._check_stall_watchdog(now, frame):
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="soft_reset",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        # 存在外部残留抬牌（-2）时在全量感知前清选。
        pre_sel = self._selection_probe(frame, metrics=metrics)
        if pre_sel.selected_index == -2:
            return self._try_clear_external_selection(now, frame, "external_selected_minus_2")

        frame_state = self.perception.full_perceive(frame)
        cards = _extract_cards(frame_state)
        extra_dets = _extract_extra_detections(frame_state)
        rem_turns = _extract_remaining_turns(frame_state)
        if rem_turns is not None:
            self._last_remaining_turns = rem_turns
            self._refresh_progress_watchdog(now)

        if self._detect_lingering_raised_card(cards, frame):
            return self._try_clear_external_selection(now, frame, "external_raised_card")

        geom = self.settle.verify_rest_geometry(cards, now_s=now, extra_detections=extra_dets)
        if not geom.ok:
            self.trace.record(
                "reject_click",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason=geom.reason,
                payload={
                    "non_canonical_boxes": list(geom.non_canonical_boxes),
                    "flight_boxes": list(geom.flight_boxes),
                    "recent_freeze_ms": round(self.settle.recent_freeze_ms, 1),
                },
                image=frame,
            )
            self._transition(BattleState.HAND_SETTLING, now_s=now, reason=geom.reason)
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="geometry_rejected",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        self._external_deselect_attempts = 0
        unknown_slots = [
            idx
            for idx, card in enumerate(cards)
            if (card.get("key") if isinstance(card, dict) else getattr(card, "key", None)) is None
            and (card.get("card_id") if isinstance(card, dict) else getattr(card, "card_id", None)) is None
        ]
        if unknown_slots:
            self.trace.record(
                "unknown_card",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="unknown_hand_card",
                payload={"unknown_slots": unknown_slots, "card_count": len(cards)},
                image=frame,
            )

        decision = self.decide_callback(frame_state) or {"type": "wait"}
        action_type = str(decision.get("type", "wait"))
        self.trace.record(
            "decision",
            state=self.state.value,
            stage_mode=self.settle.stage_mode.value,
            reason=action_type,
            payload={"decision": decision, "card_count": len(cards), "remaining_turns": rem_turns},
            image=frame,
        )

        if action_type == "play":
            box = _extract_box(decision)
            slot = int(decision.get("slot", -1))
            if box is None and 0 <= slot < len(cards):
                box = _extract_box(cards[slot])
            if box is None:
                self.settle.reset_settle()
                self._transition(BattleState.HAND_SETTLING, now_s=now, reason="missing_play_box")
                return TickOutcome(
                    state=self.state,
                    prev_state=prev,
                    action="invalid_play_decision",
                    sleep_s=self.config.tick_interval_s,
                    stage_mode=self.settle.stage_mode,
                )
            cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
            if not self.transport.click(cx, cy):
                self.settle.reset_settle()
                self._transition(BattleState.HAND_SETTLING, now_s=now, reason="select_click_failed")
                return TickOutcome(
                    state=self.state,
                    prev_state=prev,
                    action="select_click_failed",
                    sleep_s=self.config.tick_interval_s,
                    stage_mode=self.settle.stage_mode,
                )
            self._clear_selection_context()
            self._active_decision = dict(decision)
            self._target_slot = slot
            self._target_box = list(box)
            self._pre_select_frame = frame.copy() if hasattr(frame, "copy") else frame
            self._pre_select_boxes = [b for b in (_extract_box(c) for c in cards) if b is not None]
            self._select_click_at = now
            self._select_attempts = 0
            self._transition(
                BattleState.SELECTING,
                now_s=now,
                reason="play_first_click",
                payload={"slot": slot, "point": [cx, cy], "key": decision.get("key")},
            )
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="select_click",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        if action_type == "skip":
            box = _extract_box(decision)
            pos = (box[0] + box[2] // 2, box[1] + box[3] // 2) if box is not None else self.config.skip_button_pos
            if self.transport.click(*pos):
                self.confirmed_skips += 1
                self.settle.notify_flow_progress()
                self._refresh_progress_watchdog(now)
            self.settle.reset_settle()
            self._transition(BattleState.WAIT_ANIMATION, now_s=now, reason="skip_round")
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="skip_round",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        if action_type in ("drink", "custom_action"):
            if self._on_action is not None and self._on_action(decision, frame_state):
                self.mark_progress()
            self.settle.reset_settle()
            self._transition(BattleState.WAIT_ANIMATION, now_s=now, reason=action_type)
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action=action_type,
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        if action_type in ("stop", "finish"):
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="stop",
                sleep_s=0.0,
                finished=True,
                finish_reason=str(decision.get("reason", "decision_stop")),
                stage_mode=self.settle.stage_mode,
            )

        self.settle.reset_settle()
        self._transition(BattleState.HAND_SETTLING, now_s=now, reason="decision_wait")
        return TickOutcome(
            state=self.state,
            prev_state=prev,
            action="decision_wait",
            sleep_s=self.config.tick_interval_s,
            stage_mode=self.settle.stage_mode,
        )

    def _step_selecting(self) -> TickOutcome:
        prev = self.state
        frame, metrics, settle_dec, now = self._capture_and_probe()
        if self._check_stall_watchdog(now, frame):
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="soft_reset",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )
        # 选牌态绝不先执行 card_detail_open 自动关闭（选中预览板即 panel_title_roi）。
        overlay = self._handle_common_overlays(frame, metrics, now, dismiss_card_detail=False)
        if overlay is not None:
            return overlay

        elapsed_state_s = now - self._state_entered_at
        if elapsed_state_s >= self.settle.state_timeout_s("SELECTING"):
            self.trace.record(
                "reject_click",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="selecting_state_timeout",
                payload={"elapsed_s": round(elapsed_state_s, 3)},
                image=frame,
            )
            self._clear_selection_context()
            self.settle.reset_settle()
            self._transition(BattleState.READY_TO_ACT, now_s=now, reason="selecting_timeout")
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="selecting_timeout",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        sel = self._selection_probe(
            frame,
            target_box=self._target_box,
            card_boxes=self._pre_select_boxes,
            baseline_frame=self._pre_select_frame,
            metrics=metrics,
        )

        # 外部残留/歧义抬牌（-2）须越过过渡期（>=3 活帧且 >=min_settle_ms）再清选，防单帧过渡竞态自取消。
        elapsed_click_ms = (now - self._select_click_at) * 1000.0
        if sel.selected_index == -2 and not (sel.target_orange_badge and sel.panel_open):
            if settle_dec.is_live and not settle_dec.is_frozen:
                self._select_ambiguous_live_frames += 1
            if self._select_ambiguous_live_frames >= 3 and elapsed_click_ms >= self.settle.min_settle_ms:
                self._clear_selection_context()
                return self._try_clear_external_selection(now, frame, "selecting_external_minus_2")
            self._select_confirm_live_frames = 0
            self._select_retry_safe_live_frames = 0
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="select_transition_guarding",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        self._select_ambiguous_live_frames = 0

        # 快确认：连续 >=2 活帧且 >= min_settle_ms 见橙标与详情板后直接确认点击。
        if sel.target_orange_badge and sel.panel_open:
            self._select_retry_safe_live_frames = 0
            if settle_dec.is_live and not settle_dec.is_frozen:
                self._select_confirm_live_frames += 1
            if (
                self._select_confirm_live_frames >= self.config.select_confirm_live_frames
                and elapsed_click_ms >= self.settle.min_settle_ms
            ):
                self._selected_frame = frame.copy() if hasattr(frame, "copy") else frame
                box = self._target_box
                if box is None:
                    self._clear_selection_context()
                    self.settle.reset_settle()
                    self._transition(BattleState.READY_TO_ACT, now_s=now, reason="missing_target_box")
                    return TickOutcome(
                        state=self.state,
                        prev_state=prev,
                        action="missing_target_box",
                        sleep_s=self.config.tick_interval_s,
                        stage_mode=self.settle.stage_mode,
                    )
                cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
                if not self.transport.click(cx, cy):
                    self._clear_selection_context()
                    self.settle.reset_settle()
                    self._transition(BattleState.READY_TO_ACT, now_s=now, reason="confirm_click_failed")
                    return TickOutcome(
                        state=self.state,
                        prev_state=prev,
                        action="confirm_click_failed",
                        sleep_s=self.config.tick_interval_s,
                        stage_mode=self.settle.stage_mode,
                    )
                self._confirm_click_at = now
                self._confirm_attempts = 0
                self._confirm_transition_ticks = 0
                self._confirm_saw_skip_gone = False
                self._confirm_still_selected_live_frames = 0
                self._deselect_live_frames = 0
                self._deselect_live_ms = 0.0
                self._deselect_last_live_ts = None
                self._transition(
                    BattleState.CONFIRMING,
                    now_s=now,
                    reason="select_fast_confirmed",
                    payload={
                        "elapsed_ms": round(elapsed_click_ms, 1),
                        "live_frames": self._select_confirm_live_frames,
                        "confirm_point": [cx, cy],
                    },
                )
                return TickOutcome(
                    state=self.state,
                    prev_state=prev,
                    action="confirm_click",
                    sleep_s=self.config.tick_interval_s,
                    stage_mode=self.settle.stage_mode,
                )
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="select_confirming",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        self._select_confirm_live_frames = 0

        # 防误双击 6 条件：活帧非冻结、详情未开、无橙标、未抬牌、Skip 可见、卡内 MAD 未偏离基线。
        cond_a = settle_dec.is_live and not settle_dec.is_frozen
        cond_b = not sel.panel_open
        cond_c = (not sel.target_orange_badge) and (not sel.any_orange_badge)
        cond_d = sel.max_card_rise_px < self.config.max_safe_card_rise_px
        cond_e = bool(metrics.skip_visible)
        cond_f = math.isfinite(sel.baseline_inner_mad) and sel.baseline_inner_mad < self.config.baseline_stable_mad_max
        all_six_pass = cond_a and cond_b and cond_c and cond_d and cond_e and cond_f

        if all_six_pass:
            self._select_retry_safe_live_frames += 1
        else:
            self._select_retry_safe_live_frames = 0

        retry_wait_s = self.settle.select_retry_wait_s
        if (now - self._select_click_at) < retry_wait_s:
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="select_waiting",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        # 满 3.0s 保守重试窗仅 6 条件连稳 >=2 活帧才补点 1 次，否则退回 READY_TO_ACT。
        if (
            self._select_attempts < self.config.max_select_retry_clicks
            and all_six_pass
            and self._select_retry_safe_live_frames >= self.config.retry_safe_live_frames
            and self._target_box is not None
        ):
            box = self._target_box
            cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
            self._select_attempts += 1
            self._select_click_at = now
            self._select_confirm_live_frames = 0
            self._select_retry_safe_live_frames = 0
            self.transport.click(cx, cy)
            self.trace.record(
                "decision",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="select_retry_click",
                payload={
                    "attempt": self._select_attempts,
                    "retry_wait_s": round(retry_wait_s, 3),
                    "point": [cx, cy],
                },
                image=frame,
            )
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="select_retry_click",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        failed_gates = [
            gate
            for gate, passed in (
                ("a_live_not_frozen", cond_a),
                ("b_panel_closed", cond_b),
                ("c_no_orange_badge", cond_c),
                ("d_no_card_raised", cond_d),
                ("e_skip_visible", cond_e),
                ("f_baseline_mad_lt_2", cond_f),
                ("two_safe_live_frames", self._select_retry_safe_live_frames >= self.config.retry_safe_live_frames),
                ("retry_budget", self._select_attempts < self.config.max_select_retry_clicks),
            )
            if not passed
        ]
        self.trace.record(
            "reject_click",
            state=self.state.value,
            stage_mode=self.settle.stage_mode.value,
            reason="select_retry_blocked",
            payload={"failed_gates": failed_gates, "retry_wait_s": round(retry_wait_s, 3)},
            image=frame,
        )
        self._clear_selection_context()
        self.settle.reset_settle()
        self._transition(BattleState.READY_TO_ACT, now_s=now, reason="select_retry_aborted")
        return TickOutcome(
            state=self.state,
            prev_state=prev,
            action="select_retry_blocked",
            sleep_s=self.config.tick_interval_s,
            stage_mode=self.settle.stage_mode,
        )

    def _step_confirming(self) -> TickOutcome:
        prev = self.state
        frame, metrics, settle_dec, now = self._capture_and_probe()
        if self._check_stall_watchdog(now, frame):
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="soft_reset",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        if getattr(metrics, "battle_end_visible", False):
            overlay = self._handle_common_overlays(frame, metrics, now)
            if overlay is not None:
                return overlay

        elapsed_state_s = now - self._state_entered_at
        if elapsed_state_s >= self.settle.state_timeout_s("CONFIRMING"):
            self.trace.record(
                "reject_click",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="confirming_state_timeout",
                payload={"elapsed_s": round(elapsed_state_s, 3)},
                image=frame,
            )
            self._clear_selection_context()
            self.settle.reset_settle()
            self._transition(BattleState.READY_TO_ACT, now_s=now, reason="confirming_timeout")
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="confirming_timeout",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        sel = self._selection_probe(
            frame,
            target_box=self._target_box,
            card_boxes=self._pre_select_boxes,
            baseline_frame=self._pre_select_frame,
            selected_frame=self._selected_frame,
            metrics=metrics,
        )

        if not metrics.skip_visible:
            self._confirm_saw_skip_gone = True

        hand_changed_big = (
            sel.baseline_inner_mad > self.config.confirm_hand_change_mad_min
            or float(getattr(metrics, "bar_mad", 0.0)) > self.config.confirm_hand_change_mad_min
            or bool(metrics.flashing)
        )
        causal_play = (
            (not metrics.skip_visible)
            or bool(getattr(metrics, "move_cards_open", False))
            or ((not sel.panel_open) and (self._confirm_saw_skip_gone or hand_changed_big))
        )

        if causal_play:
            if settle_dec.is_live and not settle_dec.is_frozen:
                self._confirm_transition_ticks += 1
            elif self._confirm_transition_ticks == 0 and self.config.play_confirm_ticks > 1:
                self._confirm_transition_ticks = 1
            self._confirm_still_selected_live_frames = 0
            self._deselect_live_frames = 0
            self._deselect_live_ms = 0.0
            self._deselect_last_live_ts = None
            if self._confirm_transition_ticks >= self.config.play_confirm_ticks:
                decision = self._active_decision or {}
                self.confirmed_plays += 1
                self.settle.notify_flow_progress()
                self._refresh_progress_watchdog(now)
                if self._on_play_confirmed is not None:
                    self._on_play_confirmed(decision)
                move_open = bool(getattr(metrics, "move_cards_open", False))
                self.trace.record(
                    "transition",
                    state=BattleState.WAIT_ANIMATION.value,
                    prev_state=prev.value,
                    stage_mode=self.settle.stage_mode.value,
                    reason="play_confirmed",
                    payload={
                        "key": decision.get("key"),
                        "move_cards_open": move_open,
                        "elapsed_ms": round((now - self._confirm_click_at) * 1000.0, 1),
                    },
                )
                self._clear_selection_context()
                self.settle.reset_settle()
                self.state = BattleState.WAIT_ANIMATION
                self._state_entered_at = now
                if move_open and self._on_move_cards is not None:
                    if self._on_move_cards(frame):
                        self.mark_progress()
                return TickOutcome(
                    state=self.state,
                    prev_state=prev,
                    action="play_confirmed",
                    sleep_s=self.config.tick_interval_s,
                    stage_mode=self.settle.stage_mode,
                )
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="confirm_transitioning",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        self._confirm_transition_ticks = 0

        # 误取消选中护栏：需卡内回落基线且持续 >=3 活帧与 deselect_confirm_wait_ms。
        deselect_candidate = (
            (not sel.panel_open)
            and (not sel.target_orange_badge)
            and (not sel.any_orange_badge)
            and bool(metrics.skip_visible)
            and (not metrics.flashing)
            and math.isfinite(sel.baseline_inner_mad)
            and sel.baseline_inner_mad < self.config.baseline_stable_mad_max
        )
        if deselect_candidate:
            self._confirm_still_selected_live_frames = 0
            if settle_dec.is_live and not settle_dec.is_frozen:
                if self._deselect_live_frames == 0:
                    self._deselect_live_frames = 1
                    self._deselect_live_ms = 0.0
                    self._deselect_last_live_ts = now
                else:
                    step_ms = max(0.0, (now - self._deselect_last_live_ts) * 1000.0) if self._deselect_last_live_ts is not None else 0.0
                    freeze_cap = max(220.0, 1.6 * self.settle.ema_frame_period_ms)
                    if step_ms >= freeze_cap:
                        # 冻结间隔不计入误取消持续时长。
                        self._deselect_live_frames = 1
                        self._deselect_live_ms = 0.0
                    else:
                        self._deselect_live_frames += 1
                        self._deselect_live_ms += step_ms
                    self._deselect_last_live_ts = now
                need_ms = self.settle.deselect_confirm_wait_ms
                if (
                    self._deselect_live_frames >= self.config.deselect_confirm_live_frames
                    and self._deselect_live_ms >= need_ms
                ):
                    self.trace.record(
                        "reject_click",
                        state=self.state.value,
                        stage_mode=self.settle.stage_mode.value,
                        reason="accidental_deselect_confirmed",
                        payload={
                            "live_frames": self._deselect_live_frames,
                            "elapsed_ms": round(self._deselect_live_ms, 1),
                            "need_ms": round(need_ms, 1),
                        },
                        image=frame,
                    )
                    self._clear_selection_context()
                    self.settle.reset_settle()
                    self._transition(BattleState.READY_TO_ACT, now_s=now, reason="accidental_deselect")
                    return TickOutcome(
                        state=self.state,
                        prev_state=prev,
                        action="accidental_deselect",
                        sleep_s=self.config.tick_interval_s,
                        stage_mode=self.settle.stage_mode,
                    )
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="confirm_deselect_guarding",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        self._deselect_live_frames = 0
        self._deselect_live_ms = 0.0
        self._deselect_last_live_ts = None

        # 确认点击保守重试：满 >=3.0s 且连续活帧确认原卡仍选中且标题板未变才补点。
        still_selected = sel.target_orange_badge and sel.panel_open and sel.same_title_panel
        if still_selected and settle_dec.is_live and not settle_dec.is_frozen:
            self._confirm_still_selected_live_frames += 1
        elif not still_selected:
            self._confirm_still_selected_live_frames = 0

        confirm_retry_wait_s = self.settle.confirm_retry_wait_s
        if (now - self._confirm_click_at) >= confirm_retry_wait_s:
            if (
                self._confirm_attempts < self.config.max_confirm_retry_clicks
                and still_selected
                and self._confirm_still_selected_live_frames >= self.config.retry_safe_live_frames
                and self._target_box is not None
            ):
                box = self._target_box
                cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
                self._confirm_attempts += 1
                self._confirm_click_at = now
                self._confirm_still_selected_live_frames = 0
                self.transport.click(cx, cy)
                self.trace.record(
                    "decision",
                    state=self.state.value,
                    stage_mode=self.settle.stage_mode.value,
                    reason="confirm_retry_click",
                    payload={"attempt": self._confirm_attempts, "point": [cx, cy]},
                    image=frame,
                )
                return TickOutcome(
                    state=self.state,
                    prev_state=prev,
                    action="confirm_retry_click",
                    sleep_s=self.config.tick_interval_s,
                    stage_mode=self.settle.stage_mode,
                )
            self.trace.record(
                "reject_click",
                state=self.state.value,
                stage_mode=self.settle.stage_mode.value,
                reason="confirm_retry_blocked",
                payload={"still_selected": still_selected, "live_frames": self._confirm_still_selected_live_frames},
                image=frame,
            )
            self._clear_selection_context()
            self.settle.reset_settle()
            self._transition(BattleState.READY_TO_ACT, now_s=now, reason="confirm_retry_aborted")
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="confirm_retry_blocked",
                sleep_s=self.config.tick_interval_s,
                stage_mode=self.settle.stage_mode,
            )

        return TickOutcome(
            state=self.state,
            prev_state=prev,
            action="confirm_waiting",
            sleep_s=self.config.tick_interval_s,
            stage_mode=self.settle.stage_mode,
        )

    def step(self) -> TickOutcome:
        prev = self.state
        if self.transport.is_stopping():
            return TickOutcome(
                state=self.state,
                prev_state=prev,
                action="stopped",
                sleep_s=0.0,
                finished=True,
                finish_reason="stopping",
                stage_mode=self.settle.stage_mode,
            )
        self._ticks += 1
        if self.state == BattleState.WAIT_ANIMATION:
            return self._step_wait_animation()
        if self.state == BattleState.HAND_SETTLING:
            return self._step_hand_settling()
        if self.state == BattleState.READY_TO_ACT:
            return self._step_ready_to_act()
        if self.state == BattleState.SELECTING:
            return self._step_selecting()
        return self._step_confirming()

    def run(self, *, max_ticks: Optional[int] = None) -> BattleRunSummary:
        ticks = 0
        finish_reason = "max_ticks"
        while max_ticks is None or ticks < max_ticks:
            outcome = self.step()
            ticks += 1
            if outcome.finished:
                finish_reason = outcome.finish_reason or "finished"
                break
            if outcome.sleep_s > 0.0:
                self.transport.sleep(outcome.sleep_s)
                if self.transport.is_stopping():
                    finish_reason = "stopping"
                    break
        return BattleRunSummary(
            status=finish_reason,
            ticks=ticks,
            confirmed_plays=self.confirmed_plays,
            confirmed_skips=self.confirmed_skips,
            soft_resets=self.soft_resets,
            stage_mode=self.settle.stage_mode,
            last_state=self.state,
        )
