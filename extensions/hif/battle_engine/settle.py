"""HIF 战斗引擎自适应稳态与静息几何校验。"""
from __future__ import annotations

import enum
import math
from typing import Any, Optional, Protocol, Sequence, runtime_checkable
from dataclasses import dataclass

from extensions.hif.ui_vision import coerce_box4


class StageMode(str, enum.Enum):
    PROBING = "probing"
    DYNAMIC_3D = "dynamic_3d"
    STATIC_2D = "static_2d"


@runtime_checkable
class FastProbeResult(Protocol):
    skip_visible: bool
    stage_mad: float
    bar_mad: float
    bar_iou: float
    bar_mask_px: int
    flashing: bool
    move_cards_open: bool
    battle_end_visible: bool
    drink_detail_open: bool
    card_detail_open: bool


@dataclass(frozen=True)
class SettleConfig:
    """稳态与舞台标定参数（毫秒制）。"""

    stage_dynamic_mad: float = 10.0
    stage_live_mad: float = 2.0
    static_2d_confirm_ms: float = 1500.0
    static_2d_max_screencap_ms: float = 50.0
    static_2d_min_settle_ms: float = 260.0
    probing_static_fallback_ms: float = 1000.0
    probing_static_wall_ms: float = 700.0
    dynamic_min_settle_ms: float = 240.0
    dynamic_max_settle_ms: float = 900.0
    min_live_frames: int = 2
    bar_mask_min_px: int = 1000
    bar_mad_max: float = 2.2
    bar_iou_min: float = 0.990
    ema_alpha: float = 0.30
    frame_period_sample_cap_ms: float = 400.0
    freeze_min_streak_ms: float = 220.0
    freeze_period_multiplier: float = 1.6
    max_recent_freeze_ms: float = 2000.0
    freeze_decay_half_life_s: float = 12.0
    geometry_reject_freeze_bump_ms: float = 180.0
    geometry_fallback_ms: float = 1500.0
    extra_play_banner_cooldown_ms: float = 500.0
    extra_play_banner_max_wait_ms: float = 2500.0
    post_play_score_gate_window_ms: float = 2500.0
    post_play_score_anim_max_window_ms: float = 5500.0
    post_play_score_anim_clear_live_frames: int = 2
    hand_moving_max_ms: float = 2500.0


@dataclass(frozen=True)
class SettleDecision:
    settled: bool
    is_live: bool
    is_frozen: bool
    stage_mode: StageMode
    min_settle_ms: float
    settle_elapsed_ms: float
    stable_live_frames: int
    low_mask_bypass: bool = False
    probing_fallback: bool = False
    reason: str = "settling"


@dataclass(frozen=True)
class GeometryCheckResult:
    ok: bool
    reason: str = "ok"
    bypassed: bool = False
    flight_boxes: tuple[tuple[int, int, int, int], ...] = ()
    non_canonical_boxes: tuple[tuple[int, int, int, int], ...] = ()


REST_CARD_Y_MIN: int = 874
REST_SUGGESTION_Y_MIN: int = 868
REST_CARD_Y_MAX: int = 894
REST_CARD_H_MIN: int = 242
REST_CARD_H_MAX: int = 260
REST_SUGGESTION_H_MAX: int = 282
FLIGHT_CARD_Y_MIN: int = 300
FLIGHT_CARD_Y_MAX: int = 740


def _clamp(lo: float, value: float, hi: float) -> float:
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def _extract_card_box_and_label(card: Any) -> tuple[Optional[tuple[int, int, int, int]], str]:
    if isinstance(card, dict):
        raw_box = card.get("box")
        label = card.get("yolo_label") or card.get("label") or ""
    else:
        raw_box = getattr(card, "box", None)
        label = getattr(card, "yolo_label", None) or getattr(card, "label", None) or ""
    box = coerce_box4(raw_box, require_positive=True)
    return box, str(label)


def check_canonical_rest_geometry(
    cards: Sequence[Any],
    *,
    extra_detections: Optional[Sequence[Any]] = None,
) -> GeometryCheckResult:
    """校验 720x1280 手牌静息几何（cards: y∈[874,894],h∈[242,260]；suggestions: y≥868,h≤282）且无中屏飞牌。"""
    flight: list[tuple[int, int, int, int]] = []
    non_canonical: list[tuple[int, int, int, int]] = []

    for det in extra_detections or ():
        box, label = _extract_card_box_and_label(det)
        if box is None:
            continue
        if label and label not in ("cards", "suggestions", "useless"):
            continue
        _, y, w, h = box
        if FLIGHT_CARD_Y_MIN <= y < FLIGHT_CARD_Y_MAX and w >= 80 and h >= 120:
            flight.append(box)

    hand_items = list(cards or ())
    for card in hand_items:
        box, label = _extract_card_box_and_label(card)
        if box is None:
            continue
        _, y, _, h = box
        if FLIGHT_CARD_Y_MIN <= y < FLIGHT_CARD_Y_MAX:
            flight.append(box)
            continue
        y_min = REST_SUGGESTION_Y_MIN if label == "suggestions" else REST_CARD_Y_MIN
        h_max = REST_SUGGESTION_H_MAX if label == "suggestions" else REST_CARD_H_MAX
        if not (y_min <= y <= REST_CARD_Y_MAX and REST_CARD_H_MIN <= h <= h_max):
            non_canonical.append(box)

    if flight:
        return GeometryCheckResult(
            ok=False,
            reason="mid_screen_flight",
            flight_boxes=tuple(flight),
            non_canonical_boxes=tuple(non_canonical),
        )
    if non_canonical:
        return GeometryCheckResult(
            ok=False,
            reason="non_canonical_rest_geometry",
            non_canonical_boxes=tuple(non_canonical),
        )
    return GeometryCheckResult(ok=True, reason="empty_hand" if not hand_items else "ok")


class AdaptiveSettleController:
    """基于舞台活帧心跳的自适应稳态控制器。"""

    def __init__(self, config: Optional[SettleConfig] = None) -> None:
        self.config: SettleConfig = config or SettleConfig()
        self._stage_mode: StageMode = StageMode.PROBING
        self._ema_screencap_ms: float = 10.0
        self._screencap_initialized: bool = False
        self._ema_frame_period_ms: float = 33.0
        self._frame_period_initialized: bool = False
        self._recent_freeze_ms: float = 0.0
        self._observed_freeze_ms: float = 0.0
        self._current_freeze_streak_ms: float = 0.0
        self._low_stage_streak_ms: float = 0.0
        self._low_stage_skip_seen: bool = False
        self._low_stage_flow_events: int = 0
        self._prev_skip_visible: Optional[bool] = None
        self._last_obs_ts: Optional[float] = None
        self._last_live_ts: Optional[float] = None

        self._stable_live_frames: int = 0
        self._settle_elapsed_ms: float = 0.0
        self._probing_clean_wall_ms: float = 0.0
        self._geom_reject_started_at: Optional[float] = None
        self._banner_gate_started_at: Optional[float] = None
        self._banner_last_seen_ts: Optional[float] = None
        self._post_play_score_gate_armed: bool = False
        self._post_play_score_gate_elapsed_ms: float = 0.0
        self._score_anim_active: bool = False
        self._score_anim_seen_in_window: bool = False
        self._score_anim_clear_live_frames: int = 0
        self._hand_moving_started_at: Optional[float] = None
        self._hand_moving_in_card_stable: int = 0

    @property
    def stage_mode(self) -> StageMode:
        return self._stage_mode

    @property
    def ema_screencap_ms(self) -> float:
        return self._ema_screencap_ms

    @property
    def ema_frame_period_ms(self) -> float:
        return self._ema_frame_period_ms

    @property
    def recent_freeze_ms(self) -> float:
        return self._recent_freeze_ms

    @property
    def observed_freeze_ms(self) -> float:
        return self._observed_freeze_ms

    @property
    def min_settle_ms(self) -> float:
        cfg = self.config
        if self._stage_mode == StageMode.STATIC_2D:
            return _clamp(
                cfg.static_2d_min_settle_ms,
                max(cfg.static_2d_min_settle_ms, 3.0 * self._ema_screencap_ms),
                cfg.dynamic_max_settle_ms,
            )
        raw = 2.5 * self._ema_frame_period_ms + self._recent_freeze_ms
        return _clamp(cfg.dynamic_min_settle_ms, raw, cfg.dynamic_max_settle_ms)

    @property
    def select_retry_wait_s(self) -> float:
        return max(3.0, 3.0 + 2.0 * (self._recent_freeze_ms / 1000.0))

    @property
    def confirm_retry_wait_s(self) -> float:
        return max(3.0, 3.0 + 2.0 * (self._recent_freeze_ms / 1000.0))

    @property
    def deselect_confirm_wait_ms(self) -> float:
        return max(450.0, 3.0 * self._ema_frame_period_ms)

    def state_timeout_s(self, state_name: str) -> float:
        upper = str(state_name or "").upper()
        if upper in ("SELECTING", "CONFIRMING"):
            return 4.5 + 2.0 * (self._recent_freeze_ms / 1000.0)
        return 15.0

    def reset_settle(self, *, arm_post_play_score_gate: bool = False) -> None:
        """重置单轮稳态与帧间计时，保留舞台模式与跨出牌遥测，防出牌/用饮间隔自毒冻结估计。"""
        self._last_obs_ts = None
        self._last_live_ts = None
        self._current_freeze_streak_ms = 0.0
        self._stable_live_frames = 0
        self._settle_elapsed_ms = 0.0
        self._probing_clean_wall_ms = 0.0
        self._geom_reject_started_at = None
        self._banner_gate_started_at = None
        self._banner_last_seen_ts = None
        self._post_play_score_gate_armed = bool(arm_post_play_score_gate)
        self._post_play_score_gate_elapsed_ms = 0.0
        self._score_anim_active = False
        self._score_anim_seen_in_window = False
        self._score_anim_clear_live_frames = 0
        self._hand_moving_started_at = None
        self._hand_moving_in_card_stable = 0

    def arm_post_play_score_gate(self) -> None:
        """武装同回合出牌后有界顶分/链式分环稳态窗（基础 <=2.5s，活动分环/触发浮标自适应至 <=5.5s）。"""
        self._post_play_score_gate_armed = True
        self._post_play_score_gate_elapsed_ms = 0.0
        self._score_anim_active = False
        self._score_anim_seen_in_window = False
        self._score_anim_clear_live_frames = 0

    def disarm_post_play_score_gate(self) -> None:
        """解除顶分/分环稳态窗。"""
        self._post_play_score_gate_armed = False
        self._post_play_score_gate_elapsed_ms = 0.0
        self._score_anim_active = False
        self._score_anim_seen_in_window = False
        self._score_anim_clear_live_frames = 0

    def notify_flow_progress(self) -> None:
        """记录外部流程推进，用于区分 STATIC_2D 与真冻结。"""
        self._low_stage_flow_events += 1

    def bump_freeze(self, delta_ms: Optional[float] = None) -> None:
        cfg = self.config
        inc = cfg.geometry_reject_freeze_bump_ms if delta_ms is None else max(0.0, float(delta_ms))
        self._recent_freeze_ms = min(cfg.max_recent_freeze_ms, self._recent_freeze_ms + inc)

    def _update_ema_screencap(self, screencap_ms: float) -> None:
        if not math.isfinite(screencap_ms) or screencap_ms <= 0.0:
            return
        if not self._screencap_initialized:
            self._ema_screencap_ms = float(screencap_ms)
            self._screencap_initialized = True
        else:
            alpha = self.config.ema_alpha
            self._ema_screencap_ms = alpha * float(screencap_ms) + (1.0 - alpha) * self._ema_screencap_ms

    def _update_ema_frame_period(self, interval_ms: float) -> None:
        if not math.isfinite(interval_ms) or interval_ms <= 0.0:
            return
        sample = min(float(interval_ms), self.config.frame_period_sample_cap_ms)
        if not self._frame_period_initialized:
            self._ema_frame_period_ms = sample
            self._frame_period_initialized = True
        else:
            alpha = self.config.ema_alpha
            self._ema_frame_period_ms = alpha * sample + (1.0 - alpha) * self._ema_frame_period_ms

    def _decay_recent_freeze(self, dt_s: float) -> None:
        if self._recent_freeze_ms <= 0.0 or dt_s <= 0.0:
            return
        half_life = max(0.5, self.config.freeze_decay_half_life_s)
        self._recent_freeze_ms *= 0.5 ** (dt_s / half_life)
        if self._recent_freeze_ms < 5.0:
            self._recent_freeze_ms = 0.0

    def _freeze_threshold_ms(self) -> float:
        cfg = self.config
        return max(cfg.freeze_min_streak_ms, cfg.freeze_period_multiplier * self._ema_frame_period_ms)

    def _card_band_clean(self, metrics: FastProbeResult) -> tuple[bool, bool]:
        cfg = self.config
        mask_px = int(getattr(metrics, "bar_mask_px", 0) or 0)
        low_mask = bool(getattr(metrics, "low_mask", False)) or mask_px < cfg.bar_mask_min_px
        # 掩码像素不足（单眠気/空手/变暗）时跳过 bar_iou 放行。
        if low_mask:
            return True, True
        bar_mad = float(getattr(metrics, "bar_mad", 999.0))
        bar_iou = float(getattr(metrics, "bar_iou", 0.0))
        ok = math.isfinite(bar_mad) and math.isfinite(bar_iou) and bar_mad < cfg.bar_mad_max and bar_iou >= cfg.bar_iou_min
        return ok, False

    def observe(
        self,
        metrics: FastProbeResult,
        *,
        now_s: float,
        screencap_ms: float = 0.0,
        flow_progressed: bool = False,
        extra_play_banner: bool = False,
        score_jumping: bool = False,
        score_animating: bool = False,
        post_play_window_active: Optional[bool] = None,
        expected_sleep_ms: float = 0.0,
        hand_box_stable: bool = False,
    ) -> SettleDecision:
        """输入单帧快检指标，更新舞台模式/卡顿估计并返回稳态判定（含 A|B 门禁、睡眠解耦与 hand_moving 有界兜底）。"""
        cfg = self.config
        now = float(now_s)
        raw_cap = float(screencap_ms) if screencap_ms is not None else 0.0
        cap_ms = raw_cap if (math.isfinite(raw_cap) and raw_cap > 0.0) else 0.0
        raw_sleep = float(expected_sleep_ms) if expected_sleep_ms is not None else 0.0
        sleep_ms = raw_sleep if (math.isfinite(raw_sleep) and raw_sleep > 0.0) else 0.0

        self._update_ema_screencap(cap_ms)
        if flow_progressed:
            self._low_stage_flow_events += 1

        has_prev = self._last_obs_ts is not None
        dt_s = max(0.0, now - self._last_obs_ts) if has_prev else 0.0
        dt_ms = dt_s * 1000.0
        eff_dt_ms = max(0.0, dt_ms - sleep_ms) if has_prev else 0.0
        self._last_obs_ts = now

        stage_mad = float(getattr(metrics, "stage_mad", 0.0))
        if not math.isfinite(stage_mad):
            stage_mad = 0.0
        skip_visible = bool(getattr(metrics, "skip_visible", False))
        flashing = bool(getattr(metrics, "flashing", False))
        prev_skip_visible = self._prev_skip_visible

        if prev_skip_visible is not None and skip_visible != prev_skip_visible:
            self._low_stage_flow_events += 1
        self._prev_skip_visible = skip_visible

        # stage_mad >= 10.0 随时热切 DYNAMIC_3D。
        if stage_mad >= cfg.stage_dynamic_mad:
            if self._stage_mode == StageMode.PROBING and self._current_freeze_streak_ms >= self._freeze_threshold_ms():
                self._recent_freeze_ms = min(
                    cfg.max_recent_freeze_ms,
                    max(self._recent_freeze_ms, self._current_freeze_streak_ms),
                )
            self._stage_mode = StageMode.DYNAMIC_3D
            self._low_stage_streak_ms = 0.0
            self._low_stage_skip_seen = False
            self._low_stage_flow_events = 0
        elif stage_mad < cfg.stage_live_mad:
            if has_prev:
                self._low_stage_streak_ms += dt_ms
            if skip_visible:
                self._low_stage_skip_seen = True
            # 连续静态且抓图正常、流程活跃时切 STATIC_2D，并清零静态误计卡顿。
            if (
                self._stage_mode == StageMode.PROBING
                and self._low_stage_streak_ms >= cfg.static_2d_confirm_ms
                and self._ema_screencap_ms < cfg.static_2d_max_screencap_ms
                and (self._low_stage_skip_seen or self._low_stage_flow_events > 0)
            ):
                self._stage_mode = StageMode.STATIC_2D
                self._current_freeze_streak_ms = 0.0
                self._recent_freeze_ms = 0.0
            elif (
                self._stage_mode == StageMode.DYNAMIC_3D
                and self._low_stage_streak_ms >= cfg.static_2d_confirm_ms
                and self._ema_screencap_ms < cfg.static_2d_max_screencap_ms
                and self._low_stage_flow_events > 0
            ):
                self._stage_mode = StageMode.STATIC_2D
                self._current_freeze_streak_ms = 0.0
                self._recent_freeze_ms = 0.0
        else:
            self._low_stage_streak_ms = 0.0
            self._low_stage_skip_seen = False
            self._low_stage_flow_events = 0

        freeze_gap_credit_ok = True
        if self._stage_mode == StageMode.STATIC_2D:
            is_live = True
            is_frozen = False
            self._current_freeze_streak_ms = 0.0
            if has_prev and dt_ms > 0.0:
                if eff_dt_ms > 0.0:
                    self._update_ema_frame_period(eff_dt_ms)
                self._decay_recent_freeze(dt_s)
            self._last_live_ts = now
            live_dt_ms = dt_ms
        else:
            is_live = stage_mad >= cfg.stage_live_mad
            if is_live:
                is_frozen = False
                raw_live_dt_ms = max(0.0, (now - self._last_live_ts) * 1000.0) if self._last_live_ts is not None else 0.0
                # 扣减调用方显式睡眠，避免 SKIP_FAIL_SLEEP/poll_s 污染卡顿与帧周期；有真实冻结段时保留全额冻结时长。
                eff_live_dt_ms = (
                    max(self._current_freeze_streak_ms, max(0.0, raw_live_dt_ms - sleep_ms))
                    if self._last_live_ts is not None
                    else 0.0
                )
                freeze_thresh = self._freeze_threshold_ms()
                stall_ms = max(self._current_freeze_streak_ms, eff_live_dt_ms, cap_ms)
                was_freeze = stall_ms >= freeze_thresh
                if was_freeze:
                    self._recent_freeze_ms = min(cfg.max_recent_freeze_ms, max(self._recent_freeze_ms, stall_ms))
                    freeze_gap_credit_ok = False
                else:
                    if eff_live_dt_ms > 0.0:
                        self._update_ema_frame_period(eff_live_dt_ms)
                    self._decay_recent_freeze(raw_live_dt_ms / 1000.0 if raw_live_dt_ms > 0.0 else dt_s)
                self._current_freeze_streak_ms = 0.0
                self._last_live_ts = now
                live_dt_ms = raw_live_dt_ms
            else:
                is_frozen = has_prev
                live_dt_ms = 0.0
                if has_prev:
                    # stage_mad < 2.0 为真实画面停滞，全额累计墙钟冻结时长（不扣减 sleep_ms）。
                    self._current_freeze_streak_ms += dt_ms
                    if self._stage_mode == StageMode.DYNAMIC_3D:
                        self._observed_freeze_ms += dt_ms
                        if self._current_freeze_streak_ms >= self._freeze_threshold_ms():
                            self._recent_freeze_ms = min(
                                cfg.max_recent_freeze_ms,
                                max(self._recent_freeze_ms, self._current_freeze_streak_ms),
                            )

        banner_flag = bool(extra_play_banner or getattr(metrics, "extra_play_banner", False))
        score_flag = bool(score_jumping or getattr(metrics, "score_jumping", False))
        anim_flag = bool(score_animating or getattr(metrics, "score_animating", False))

        # 门禁 A：青蓝再动横幅及其消退后 500ms 尾帧冷却，硬上限 2.5s 防活锁。
        banner_blocked = False
        banner_cooldown = False
        if banner_flag:
            if self._banner_gate_started_at is None:
                self._banner_gate_started_at = now
            self._banner_last_seen_ts = now
            if (now - self._banner_gate_started_at) * 1000.0 < cfg.extra_play_banner_max_wait_ms:
                banner_blocked = True
        elif self._banner_last_seen_ts is not None and self._banner_gate_started_at is not None:
            since_banner_ms = (now - self._banner_last_seen_ts) * 1000.0
            total_banner_ms = (now - self._banner_gate_started_at) * 1000.0
            if (
                since_banner_ms < cfg.extra_play_banner_cooldown_ms
                and total_banner_ms < cfg.extra_play_banner_max_wait_ms
            ):
                banner_blocked = True
                banner_cooldown = True
            else:
                self._banner_last_seen_ts = None
                self._banner_gate_started_at = None

        # 门禁 B：出牌后顶分跳分（基础 <=2.5s）与链式触发分环/左侧浮标自适应窗（<=5.5s，消退连稳 2 活帧立即放行）。
        base_score_window_ms = max(0.0, float(cfg.post_play_score_gate_window_ms))
        anim_max_window_ms = max(base_score_window_ms, float(cfg.post_play_score_anim_max_window_ms))
        clear_live_need = max(1, int(cfg.post_play_score_anim_clear_live_frames))

        if self._post_play_score_gate_armed and skip_visible:
            if has_prev and prev_skip_visible is True:
                self._post_play_score_gate_elapsed_ms += dt_ms
            if self._post_play_score_gate_elapsed_ms >= anim_max_window_ms:
                self._post_play_score_gate_armed = False
                self._score_anim_active = False
                self._score_anim_seen_in_window = False
                self._score_anim_clear_live_frames = 0

        if post_play_window_active is not None:
            in_anim_window = bool(post_play_window_active)
            in_score_window = bool(post_play_window_active)
        else:
            in_anim_window = (
                self._post_play_score_gate_armed
                and self._post_play_score_gate_elapsed_ms < anim_max_window_ms
            )
            score_window_limit = (
                anim_max_window_ms
                if (anim_flag or self._score_anim_active or self._score_anim_seen_in_window)
                else base_score_window_ms
            )
            in_score_window = (
                self._post_play_score_gate_armed
                and self._post_play_score_gate_elapsed_ms < score_window_limit
            )

        anim_blocked = False
        anim_clearing = False
        if not skip_visible or not in_anim_window:
            self._score_anim_active = False
            self._score_anim_clear_live_frames = 0
        elif anim_flag:
            self._score_anim_active = True
            self._score_anim_seen_in_window = True
            self._score_anim_clear_live_frames = 0
            anim_blocked = True
        elif self._score_anim_active:
            if is_live and not is_frozen:
                self._score_anim_clear_live_frames += 1
            if self._score_anim_clear_live_frames >= clear_live_need:
                self._score_anim_active = False
                self._score_anim_clear_live_frames = 0
            else:
                anim_blocked = True
                anim_clearing = True

        score_blocked = bool(score_flag and in_score_window)

        band_ok, low_mask_bypass = self._card_band_clean(metrics)
        frame_clean = (
            skip_visible
            and not flashing
            and band_ok
            and not banner_blocked
            and not anim_blocked
            and not score_blocked
        )
        min_ms = self.min_settle_ms

        if not frame_clean:
            self._stable_live_frames = 0
            self._settle_elapsed_ms = 0.0
            self._probing_clean_wall_ms = 0.0
            if not skip_visible:
                reason = "no_skip"
            elif banner_blocked:
                reason = "extra_play_banner_cooldown" if banner_cooldown else "extra_play_banner"
            elif anim_blocked:
                reason = "score_animating_clearing" if anim_clearing else "score_animating"
            elif score_blocked:
                reason = "score_jumping"
            elif flashing:
                reason = "flashing"
            else:
                reason = "hand_moving"

            if reason != "hand_moving":
                self._hand_moving_started_at = None
                self._hand_moving_in_card_stable = 0
                return SettleDecision(
                    settled=False,
                    is_live=is_live,
                    is_frozen=is_frozen,
                    stage_mode=self._stage_mode,
                    min_settle_ms=min_ms,
                    settle_elapsed_ms=0.0,
                    stable_live_frames=0,
                    low_mask_bypass=low_mask_bypass,
                    reason=reason,
                )

            if self._hand_moving_started_at is None:
                self._hand_moving_started_at = now
            hand_moving_elapsed_ms = max(0.0, (now - self._hand_moving_started_at) * 1000.0)
            local_ok = bool(hand_box_stable)
            if not local_ok:
                self._hand_moving_in_card_stable = 0
            elif is_live:
                if freeze_gap_credit_ok:
                    self._hand_moving_in_card_stable += 1
                else:
                    # 冻结恢复首帧归零重计（置 1），不直接放行。
                    self._hand_moving_in_card_stable = 1

            required_frames = max(2, int(cfg.min_live_frames))
            if (
                is_live
                and local_ok
                and hand_moving_elapsed_ms >= cfg.hand_moving_max_ms
                and self._hand_moving_in_card_stable >= required_frames
            ):
                return SettleDecision(
                    settled=True,
                    is_live=True,
                    is_frozen=False,
                    stage_mode=self._stage_mode,
                    min_settle_ms=min_ms,
                    settle_elapsed_ms=hand_moving_elapsed_ms,
                    stable_live_frames=self._hand_moving_in_card_stable,
                    low_mask_bypass=low_mask_bypass,
                    reason="settled_hand_moving_local_ok",
                )

            return SettleDecision(
                settled=False,
                is_live=is_live,
                is_frozen=is_frozen,
                stage_mode=self._stage_mode,
                min_settle_ms=min_ms,
                settle_elapsed_ms=0.0,
                stable_live_frames=0,
                low_mask_bypass=low_mask_bypass,
                reason=reason,
            )

        self._hand_moving_started_at = None
        self._hand_moving_in_card_stable = 0

        if self._stage_mode == StageMode.PROBING and not is_live:
            # PROBING 阶段遇静态 2D 屏不推进 live 计数，超时兜底防首牌死锁。
            if has_prev:
                self._probing_clean_wall_ms += dt_ms
            if (
                self._low_stage_streak_ms >= cfg.probing_static_fallback_ms
                and self._probing_clean_wall_ms >= cfg.probing_static_wall_ms
            ):
                return SettleDecision(
                    settled=True,
                    is_live=False,
                    is_frozen=is_frozen,
                    stage_mode=self._stage_mode,
                    min_settle_ms=min_ms,
                    settle_elapsed_ms=self._probing_clean_wall_ms,
                    stable_live_frames=self._stable_live_frames,
                    low_mask_bypass=low_mask_bypass,
                    probing_fallback=True,
                    reason="probing_static_fallback",
                )
            return SettleDecision(
                settled=False,
                is_live=False,
                is_frozen=is_frozen,
                stage_mode=self._stage_mode,
                min_settle_ms=min_ms,
                settle_elapsed_ms=self._settle_elapsed_ms,
                stable_live_frames=self._stable_live_frames,
                low_mask_bypass=low_mask_bypass,
                reason="probing_frozen",
            )

        if not is_live:
            # DYNAMIC_3D 冻结帧禁止推进静止计数与稳态时长。
            return SettleDecision(
                settled=False,
                is_live=False,
                is_frozen=True,
                stage_mode=self._stage_mode,
                min_settle_ms=min_ms,
                settle_elapsed_ms=self._settle_elapsed_ms,
                stable_live_frames=self._stable_live_frames,
                low_mask_bypass=low_mask_bypass,
                reason="frozen_duplicate_frame",
            )

        if self._stable_live_frames == 0:
            self._stable_live_frames = 1
            self._settle_elapsed_ms = 0.0
        else:
            self._stable_live_frames += 1
            if freeze_gap_credit_ok:
                self._settle_elapsed_ms += live_dt_ms
            else:
                # 冻结恢复首帧不计入静止时长，重新累计。
                self._stable_live_frames = 1
                self._settle_elapsed_ms = 0.0

        settled = self._stable_live_frames >= cfg.min_live_frames and self._settle_elapsed_ms >= min_ms
        return SettleDecision(
            settled=settled,
            is_live=True,
            is_frozen=False,
            stage_mode=self._stage_mode,
            min_settle_ms=min_ms,
            settle_elapsed_ms=self._settle_elapsed_ms,
            stable_live_frames=self._stable_live_frames,
            low_mask_bypass=low_mask_bypass,
            reason="settled" if settled else "settling",
        )

    def verify_rest_geometry(
        self,
        cards: Sequence[Any],
        *,
        now_s: float,
        extra_detections: Optional[Sequence[Any]] = None,
    ) -> GeometryCheckResult:
        """校验静息几何并在拒入时抬升卡顿估计（1.5s 有界兜底防活锁）。"""
        result = check_canonical_rest_geometry(cards, extra_detections=extra_detections)
        if result.ok:
            self._geom_reject_started_at = None
            return result
        now = float(now_s)
        if self._geom_reject_started_at is None:
            self._geom_reject_started_at = now
        elapsed_ms = (now - self._geom_reject_started_at) * 1000.0
        if elapsed_ms >= self.config.geometry_fallback_ms:
            self._geom_reject_started_at = None
            return GeometryCheckResult(
                ok=True,
                reason=f"fallback_bypass:{result.reason}",
                bypassed=True,
                flight_boxes=result.flight_boxes,
                non_canonical_boxes=result.non_canonical_boxes,
            )
        self.bump_freeze()
        self._stable_live_frames = 0
        self._settle_elapsed_ms = 0.0
        self._probing_clean_wall_ms = 0.0
        self._hand_moving_in_card_stable = 0
        return result
