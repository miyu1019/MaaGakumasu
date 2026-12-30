"""HIF 战斗稳态/感知/状态机 Wave 1 加固回归测试（纯合成帧、零硬编码路径、零 maa 导入）。"""
from __future__ import annotations

import ast
import dataclasses
import math
import pathlib
import re
import subprocess
import sys
import unittest
from dataclasses import dataclass
from unittest.mock import patch

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import battle_vision  # noqa: E402
from extensions.hif.battle_engine import (  # noqa: E402
    BattlePerceptionEngine,
    FastFrameMetrics,
    HudState,
    clear_task_live_gallery,
    get_task_live_gallery,
)
from extensions.hif.battle_engine.perception import (  # noqa: E402
    DRINK_DETAIL_CANCEL_BOX,
    DRINK_DETAIL_USE_BOX,
    FLASH_BAND_SLICE,
    MOVE_CARDS_ROI,
    MOVE_CARDS_TEMPLATE,
    NAME_BAR_SLICE,
    SKIP_ROUND_ROI,
    SKIP_ROUND_TEMPLATES,
    STAGE_HEARTBEAT_RIGHT_SLICE,
    STAGE_HEARTBEAT_SLICE,
    STAGE_HEARTBEAT_TOP_SLICE,
    _detect_temp_support_blue_plus_unified,
    _fast_card_detail_open,
    _fast_drink_detail_open,
    _nameplate_p75_and_partial_flash,
    detect_post_play_score_animation,
    probe_action_gates,
)
from extensions.hif.battle_engine.settle import (  # noqa: E402
    AdaptiveSettleController,
    SettleConfig,
    StageMode,
)
from extensions.hif.battle_engine.state_machine import (  # noqa: E402
    BattleMachineConfig,
    BattleState,
    BattleStateMachine,
    _estimate_card_rise_px,
    compute_card_interior_mad,
    default_probe_selection,
)
from extensions.hif.battle_engine.models import resolve_resource_root  # noqa: E402

RES_ROOT = resolve_resource_root(ROOT)


def _blank_frame(bgr: tuple[int, int, int] = (35, 35, 40)) -> np.ndarray:
    return np.full((1280, 720, 3), bgr, dtype=np.uint8)


def _paint_score_burst(frame: np.ndarray, text: str = "18718", *, dark_outline: bool = True) -> None:
    """在中上部绘制爆发得分大白字（粗深描边 vs 无描边对照）。"""
    org = (170, 248)
    if dark_outline:
        cv2.putText(frame, text, org, cv2.FONT_HERSHEY_DUPLEX, 2.3, (22, 22, 26), 11, cv2.LINE_AA)
    cv2.putText(frame, text, org, cv2.FONT_HERSHEY_DUPLEX, 2.3, (248, 248, 248), 4, cv2.LINE_AA)


def _paint_sidebar_gold_popup(frame: np.ndarray, *, y: int = 490, with_text: bool = True, with_gold: bool = True) -> None:
    """在左侧 Buff 栏右侧绘制金色触发光晕与深描边白字浮标。"""
    if with_gold:
        frame[y : y + 38, 86:208] = (70, 188, 228)
    if with_text:
        mask = np.zeros((42, 130), dtype=np.uint8)
        cv2.putText(mask, "POPUP+", (4, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.85, 255, 2, cv2.LINE_8)
        outline = cv2.dilate(mask, np.ones((5, 5), dtype=np.uint8)) > 0
        glyph = mask > 0
        roi = frame[y : y + 42, 86:216]
        roi[outline & (~glyph)] = (25, 25, 28)
        roi[glyph] = (246, 246, 246)


def _paint_drink_detail_modal(
    frame: np.ndarray,
    *,
    cancel_white: tuple[int, int, int] = (242, 242, 242),
    cancel_ink: bool = True,
    use_orange: bool = True,
    use_white_text: bool = True,
    dark_gap: bool = True,
) -> None:
    """在 720x1280 帧上绘制饮料详情底部双按钮结构。"""
    if dark_gap:
        frame[1140:1240, 100:620] = (55, 62, 78)
    cx0, cy0, cx1, cy1 = DRINK_DETAIL_CANCEL_BOX
    frame[cy0:cy1, cx0:cx1] = cancel_white
    if cancel_ink:
        cv2.putText(frame, "CANCEL", (cx0 + 22, cy0 + 44), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (40, 42, 46), 3, cv2.LINE_AA)
    ux0, uy0, ux1, uy1 = DRINK_DETAIL_USE_BOX
    if use_orange:
        frame[uy0:uy1, ux0:ux1] = (45, 138, 248)
    if use_white_text:
        cv2.putText(frame, "USE", (ux0 + 48, uy0 + 44), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (248, 248, 248), 3, cv2.LINE_AA)


def _paint_compact_detail_panel(frame: np.ndarray, *, top: int = 430, height: int = 104) -> None:
    """绘制紧凑高字密度卡详情白板（老 stride-16 预筛因 <3 行 >=85% 白而漏检）。"""
    # 外灰边 x=90..631（左 90..95、右 624..629）、顶灰边 y=top..top+4、内白底 x=96..623
    frame[top : top + height, 90:630] = (205, 205, 205)
    frame[top + 4 : top + height - 4, 96:623] = (248, 248, 248)
    # 留出 y=top+8 的 text-free 白带，其余主体行填满密集深色文本（令 stride-16 行白比 <0.85）
    for row in range(top + 14, top + height - 8, 10):
        frame[row : row + 8, 160:560:2] = (45, 45, 48)


@dataclass
class _FakeMetrics:
    skip_visible: bool = True
    stage_mad: float = 48.0
    bar_mad: float = 0.4
    bar_iou: float = 0.997
    bar_mask_px: int = 4200
    flashing: bool = False
    move_cards_open: bool = False
    battle_end_visible: bool = False
    drink_detail_open: bool = False
    card_detail_open: bool = False
    panel_open: bool = False
    target_orange_badge: bool = False
    any_orange_badge: bool = False
    same_title_panel: bool = True
    max_card_rise_px: float = 0.0
    baseline_inner_mad: float = 0.3
    selected_index: int | None = None
    network_error_visible: bool = False


class _VirtualClock:
    def __init__(self, start: float = 0.0) -> None:
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += max(0.0, float(dt))


class _VirtualTransport:
    def __init__(self, clock: _VirtualClock) -> None:
        self.clock = clock
        self.stopping = False
        self.clicks: list[tuple[float, int, int]] = []
        self.last_screencap_ms: float = 8.0
        self._on_click = None

    def screencap(self) -> np.ndarray:
        return np.zeros((16, 16, 3), dtype=np.uint8)

    def click(self, x: int, y: int) -> bool:
        now = self.clock.now()
        self.clicks.append((now, int(x), int(y)))
        if self._on_click is not None:
            self._on_click(now, int(x), int(y))
        return True

    def swipe(self, *_args, **_kwargs) -> bool:
        return True

    def is_stopping(self) -> bool:
        return self.stopping

    def run_ocr_fallback(self, *_args, **_kwargs):
        return None

    def now(self) -> float:
        return self.clock.now()

    def sleep(self, seconds: float) -> bool:
        self.clock.advance(seconds)
        return not self.stopping


class _ScriptedPerception:
    def __init__(self, probe_fn, perceive_fn) -> None:
        self._probe_fn = probe_fn
        self._perceive_fn = perceive_fn

    def fast_probe(self, frame, prev_frame=None):
        return self._probe_fn(frame, prev_frame)

    def full_perceive(self, frame, **kwargs):
        return self._perceive_fn(frame)


class AdaptiveScoreAnimGateTests(unittest.TestCase):
    @staticmethod
    def _clean(stage_mad: float = 40.0, **extra) -> FastFrameMetrics:
        base = FastFrameMetrics(skip_visible=True, stage_mad=stage_mad, bar_mad=0.3, bar_iou=0.998, bar_mask_px=4200)
        if not extra:
            return base
        # 构造带 score_animating 属性的轻量包装以验证 metrics 透传路径
        @dataclass(frozen=True)
        class _M(FastFrameMetrics):
            score_animating: bool = False

        return _M(**dataclasses.asdict(base), **extra)

    def test_normal_quiet_play_has_zero_slowdown(self) -> None:
        ctrl = AdaptiveSettleController(SettleConfig(dynamic_min_settle_ms=240.0))
        ctrl.reset_settle(arm_post_play_score_gate=True)
        t = 10.0
        settled_t = None
        for _ in range(10):
            dec = ctrl.observe(self._clean(42.0), now_s=t, screencap_ms=10.0, expected_sleep_ms=80.0 if t > 10.0 else 0.0)
            if dec.settled:
                settled_t = t
                break
            t += 0.09
        self.assertIsNotNone(settled_t)
        self.assertLess(settled_t - 10.0, 0.35)

    def test_chained_score_anim_extends_past_2500ms_and_releases_after_2_clear_live_frames(self) -> None:
        ctrl = AdaptiveSettleController(SettleConfig(dynamic_min_settle_ms=200.0))
        ctrl.reset_settle(arm_post_play_score_gate=True)
        # 0.0s .. 3.4s（越过 2.5s 旧上限）：链式脚光分环/触发浮标持续活跃
        for step in range(35):
            dec = ctrl.observe(
                self._clean(42.0, score_animating=True),
                now_s=10.0 + step * 0.10,
                screencap_ms=10.0,
                expected_sleep_ms=80.0 if step else 0.0,
            )
            self.assertFalse(dec.settled)
            self.assertEqual(dec.reason, "score_animating")

        # 3.5s：第 1 帧冻结（stage_mad=0.0）即使 score_animating=False 也绝不推进清退计数
        d_f = ctrl.observe(self._clean(0.0, score_animating=False), now_s=13.50, screencap_ms=10.0, expected_sleep_ms=80.0)
        self.assertFalse(d_f.settled)
        self.assertEqual(d_f.reason, "score_animating_clearing")

        # 3.6s：第 1 帧活帧消退 -> 仅 1 帧，仍保持 score_animating_clearing
        d_c1 = ctrl.observe(self._clean(42.0, score_animating=False), now_s=13.60, screencap_ms=10.0, expected_sleep_ms=80.0)
        self.assertFalse(d_c1.settled)
        self.assertEqual(d_c1.reason, "score_animating_clearing")

        # 3.7s：第 2 帧连续活帧消退 -> 立即解除动画锁并进入 settling，随即迅速放行
        d_c2 = ctrl.observe(self._clean(42.0, score_animating=False), now_s=13.70, screencap_ms=10.0, expected_sleep_ms=80.0)
        self.assertEqual(d_c2.reason, "settling")
        t = 13.80
        dec = d_c2
        for _ in range(6):
            dec = ctrl.observe(self._clean(42.0, score_animating=False), now_s=t, screencap_ms=10.0, expected_sleep_ms=80.0)
            if dec.settled:
                break
            t += 0.10
        self.assertTrue(dec.settled)
        self.assertLess(t, 14.30)

    def test_score_anim_strictly_bounded_at_5500ms_never_stalls(self) -> None:
        ctrl = AdaptiveSettleController(SettleConfig(dynamic_min_settle_ms=200.0))
        ctrl.reset_settle(arm_post_play_score_gate=True)
        t = 20.0
        for step in range(55):
            dec = ctrl.observe(
                self._clean(42.0, score_animating=True),
                now_s=t,
                screencap_ms=10.0,
                expected_sleep_ms=80.0 if step else 0.0,
            )
            self.assertFalse(dec.settled)
            self.assertEqual(dec.reason, "score_animating")
            t += 0.10
        # 满 5.5s 硬上限自动解除，绝不活锁 / 触发 wait15s
        settled = False
        for _ in range(6):
            dec = ctrl.observe(
                self._clean(42.0, score_animating=True),
                now_s=t,
                screencap_ms=10.0,
                expected_sleep_ms=80.0,
            )
            if dec.settled:
                settled = True
                break
            t += 0.10
        self.assertTrue(settled)
        self.assertLess(t - 20.0, 6.2)

    def test_unarmed_gate_ignores_score_animating(self) -> None:
        ctrl = AdaptiveSettleController(SettleConfig(dynamic_min_settle_ms=200.0))
        ctrl.reset_settle(arm_post_play_score_gate=False)
        dec = None
        for step in range(5):
            dec = ctrl.observe(
                self._clean(42.0, score_animating=True),
                now_s=1.0 + step * 0.10,
                screencap_ms=10.0,
                expected_sleep_ms=80.0 if step else 0.0,
            )
        assert dec is not None
        self.assertTrue(dec.settled)

    def test_detect_score_burst_and_sidebar_popup_and_extended_metrics_replace(self) -> None:
        quiet = _blank_frame((55, 65, 95))
        self.assertFalse(detect_post_play_score_animation(quiet))

        # 1) 爆发大白字（带粗深描边）-> True；无深描边（预览彩虹胶囊类）-> False；纯白闪屏 -> False
        burst = quiet.copy()
        _paint_score_burst(burst, "18718", dark_outline=True)
        self.assertTrue(detect_post_play_score_animation(burst))

        preview_pill = quiet.copy()
        preview_pill[180:255, 185:535] = (230, 180, 110)
        _paint_score_burst(preview_pill, "+12839", dark_outline=False)
        self.assertFalse(detect_post_play_score_animation(preview_pill))

        whiteout = _blank_frame((248, 248, 248))
        self.assertFalse(detect_post_play_score_animation(whiteout))

        # 2) 左侧金色触发浮标（有金晕+深描边白字）-> True；仅金发无字 -> False；仅白字无金晕 -> False
        popup = quiet.copy()
        _paint_sidebar_gold_popup(popup, y=490, with_text=True, with_gold=True)
        self.assertTrue(detect_post_play_score_animation(popup))

        gold_hair_only = quiet.copy()
        _paint_sidebar_gold_popup(gold_hair_only, y=490, with_text=False, with_gold=True)
        self.assertFalse(detect_post_play_score_animation(gold_hair_only))

        normal_counter_only = quiet.copy()
        _paint_sidebar_gold_popup(normal_counter_only, y=490, with_text=True, with_gold=False)
        self.assertFalse(detect_post_play_score_animation(normal_counter_only))

        # 3) probe_action_gates 与 fast_probe 均返回 score_animating 且 dataclasses.replace 保留该字段
        gates = probe_action_gates(burst, quiet)
        self.assertTrue(gates.score_animating)

        eng = BattlePerceptionEngine(base_dir=ROOT)
        skip_path = RES_ROOT / "image" / SKIP_ROUND_TEMPLATES[0]
        if skip_path.is_file():
            tpl = cv2.imread(str(skip_path))
            sx, sy, _, _ = SKIP_ROUND_ROI
            burst[sy + 8 : sy + 8 + tpl.shape[0], sx + 8 : sx + 8 + tpl.shape[1]] = tpl
            fast = eng.fast_probe(burst, quiet)
            self.assertIsInstance(fast, FastFrameMetrics)
            self.assertTrue(getattr(fast, "score_animating", False))
            replaced = dataclasses.replace(fast, skip_visible=True)
            self.assertTrue(getattr(replaced, "score_animating", False))
            self.assertIn("score_animating", replaced.to_dict())


class PerceptionHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.eng = BattlePerceptionEngine(base_dir=ROOT)
        clear_task_live_gallery()

    def tearDown(self) -> None:
        clear_task_live_gallery()

    def test_fast_probe_skip_visible_rejects_dimmed_overlays_and_detects_move_cards(self) -> None:
        skip_path = RES_ROOT / "image" / SKIP_ROUND_TEMPLATES[0]
        move_path = RES_ROOT / "image" / MOVE_CARDS_TEMPLATE
        if not (skip_path.is_file() and move_path.is_file()):
            self.skipTest("skip/move templates missing")

        tpl_s = cv2.imread(str(skip_path))
        tpl_m = cv2.imread(str(move_path))
        sx, sy, _, _ = SKIP_ROUND_ROI
        mx, my, _, _ = MOVE_CARDS_ROI

        bright = _blank_frame((30, 30, 35))
        bright[sy + 8 : sy + 8 + tpl_s.shape[0], sx + 8 : sx + 8 + tpl_s.shape[1]] = tpl_s
        self.assertTrue(self.eng.fast_probe(bright).skip_visible)

        # 0.45x / 0.70x / 0.80x 弹窗压暗下禁止误报 skip_visible=True，并正常检出 move_cards_open
        for scale in (0.45, 0.70, 0.80):
            dim = np.clip(bright.astype(np.float32) * scale, 0, 255).astype(np.uint8)
            dim[my + 20 : my + 20 + tpl_m.shape[0], mx + 20 : mx + 20 + tpl_m.shape[1]] = tpl_m
            m = self.eng.fast_probe(dim)
            self.assertFalse(m.skip_visible, f"scale={scale}")
            self.assertTrue(m.move_cards_open, f"scale={scale}")

    def test_nameplate_fallback_rejects_seamless_gray_stage_and_keeps_tinted_dimmed_cards(self) -> None:
        by0, by1, bx0, bx1 = NAME_BAR_SLICE

        # 1) 无墨无缝中性灰 3D 舞台大面积移动（覆盖 y=1020..1200）-> 拒入 low_mask=True，防误报 hand_moving
        s1 = _blank_frame((30, 30, 35))
        s1[1020:1200, 120:420] = (155, 155, 155)
        s2 = _blank_frame((30, 30, 35))
        s2[1020:1200, 260:560] = (155, 155, 155)
        m_stage = self.eng.fast_probe(s2, s1)
        self.assertTrue(m_stage.low_mask)
        self.assertEqual(m_stage.bar_mask_px, 0)

        # 2) 轻微偏色（sat=20 <= 25）的暗牌滑入且带相对深墨（seg_p75 - ink >= 35）-> 不落 low_mask=True
        # 周围底色设为偏亮彩色（非中性、不触发上下阶跃 >=45），验证纯靠相对暗墨即可放行偏色暗牌。
        c1 = _blank_frame((135, 135, 190))
        c1[by0:by1, 80:265] = (145, 155, 165)  # sat=20
        c1[by0 + 5 : by1 - 6, 120:220:2] = (75, 80, 85)
        c2 = _blank_frame((135, 135, 190))
        c2[by0:by1, 200:385] = (145, 155, 165)
        c2[by0 + 5 : by1 - 6, 240:340:2] = (75, 80, 85)
        m_card = self.eng.fast_probe(c2, c1)
        self.assertFalse(m_card.low_mask)
        self.assertGreaterEqual(m_card.bar_mask_px, 1000)
        self.assertLess(m_card.bar_iou, 0.85)

    def test_stage_heartbeat_perimeter_strips_prevent_panel_occlusion_false_freeze(self) -> None:
        f1 = _blank_frame((45, 55, 80))
        f2 = f1.copy()
        # 静态白详情板完全遮挡中心 STAGE_HEARTBEAT_SLICE
        sy0, sy1, sx0, sx1 = STAGE_HEARTBEAT_SLICE
        f1[sy0:sy1, sx0:sx1] = (245, 245, 245)
        f2[sy0:sy1, sx0:sx1] = (245, 245, 245)
        # 仅右侧外围舞台条带在动 -> 仍须返回高 stage_mad
        ry0, ry1, rx0, rx1 = STAGE_HEARTBEAT_RIGHT_SLICE
        f2[ry0:ry1, rx0:rx1] = (140, 120, 190)
        m_right = self.eng.fast_probe(f2, f1)
        self.assertGreater(m_right.stage_mad, 20.0)

        # 仅顶部外围舞台条带在动 -> 同样返回高 stage_mad
        f3 = f1.copy()
        ty0, ty1, tx0, tx1 = STAGE_HEARTBEAT_TOP_SLICE
        f3[ty0:ty1, tx0:tx1] = (160, 140, 110)
        m_top = self.eng.fast_probe(f3, f1)
        self.assertGreater(m_top.stage_mad, 20.0)

        # 全静止冻结帧 -> 严格 0.0
        self.assertEqual(self.eng.fast_probe(f1, f1).stage_mad, 0.0)

    def test_fast_card_detail_open_catches_compact_text_dense_panel_without_stride16(self) -> None:
        frame = _blank_frame((40, 50, 75))
        _paint_compact_detail_panel(frame, top=430, height=104)
        self.assertIsNotNone(battle_vision.panel_title_roi(frame))
        self.assertTrue(_fast_card_detail_open(frame))

    def test_flashing_tightened_low_sat_and_delegates_when_available(self) -> None:
        fy0, fy1, fx0, _ = FLASH_BAND_SLICE
        base = _blank_frame((40, 40, 45))
        # 1) 偏黄奶油高亮块（sat=45 > 25）-> 不误报 flashing
        cream = base.copy()
        cream[fy0:fy1, fx0 + 100 : fx0 + 260] = (205, 240, 250)
        self.assertFalse(self.eng.fast_probe(cream, base).flashing)

        # 2) 仅 88% 白覆盖（< 0.92）-> 不误报 flashing
        partial = base.copy()
        partial[fy0 : fy0 + int((fy1 - fy0) * 0.88), fx0 + 100 : fx0 + 260] = (245, 245, 245)
        self.assertFalse(self.eng.fast_probe(partial, base).flashing)

        # 3) 真实低饱和全白闪 -> True
        flash = base.copy()
        flash[fy0:fy1, fx0 + 100 : fx0 + 260] = (248, 248, 248)
        self.assertTrue(self.eng.fast_probe(flash, base).flashing)

        # 4) 若 battle_vision 暴露 is_hand_band_flashing 则优先委托
        with patch.object(battle_vision, "is_hand_band_flashing", create=True, return_value=True) as mock_fn:
            self.assertTrue(self.eng.fast_probe(base, base).flashing)
            mock_fn.assert_called_once()

    def test_fast_drink_detail_open_requires_paired_orange_use_ink_and_border(self) -> None:
        # 1) 完整真实结构 -> True
        ok = _blank_frame((40, 50, 75))
        _paint_drink_detail_modal(ok)
        self.assertTrue(_fast_drink_detail_open(ok))

        # 2) 仅左侧白块（模拟舞台白闪 / 底部地板）无右侧亮橙「使う」-> False
        white_only = _blank_frame((40, 50, 75))
        _paint_drink_detail_modal(white_only, use_orange=False, use_white_text=False)
        self.assertFalse(_fast_drink_detail_open(white_only))

        # 3) 无取消字迹暗墨 -> False
        no_ink = _blank_frame((40, 50, 75))
        _paint_drink_detail_modal(no_ink, cancel_ink=False)
        self.assertFalse(_fast_drink_detail_open(no_ink))

        # 4) 无边界对比（底部全白冲光）-> False
        flat_white = _blank_frame((242, 242, 242))
        _paint_drink_detail_modal(flat_white, dark_gap=False)
        self.assertFalse(_fast_drink_detail_open(flat_white))

    def test_nameplate_partial_flash_canonicalizes_suggestions_and_full_perceive_guards_flat_art(self) -> None:
        # 推荐外扩框（209x276）归一化至 188x250 后仍能正确读出名条暗墨，不误报 partial_flash
        frame = _blank_frame((35, 35, 40))
        bx, by, bw, bh = 50, 884, 188, 250
        frame[by : by + bh, bx : bx + bw] = (120, 140, 170)
        frame[1106:1130, bx + 4 : bx + bw - 4] = (242, 242, 242)
        frame[1112:1124, bx + 20 : bx + 110 : 2] = (30, 30, 30)
        p75, pflash = _nameplate_p75_and_partial_flash(
            frame,
            [39, 871, 209, 276],
            39 + 209,
            yolo_label="suggestions",
        )
        self.assertGreaterEqual(p75, 235.0)
        self.assertFalse(pflash)

        # full_perceive 对纯平无纹理卡图（std < ART_MIN_SPATIAL_STD）禁止送入活卡库匹配
        flat_frame = _blank_frame((35, 35, 40))
        flat_frame[by : by + bh, bx : bx + bw] = (130, 130, 130)
        flat_frame[1104:1134, bx : bx + bw] = (245, 245, 245)
        flat_frame[1112:1124, bx + 16 : bx + 110 : 4] = (25, 25, 25)

        class _MockYolo:
            def detect(self, _img):
                return [{"label": "cards", "box": [bx, by, bw, bh], "score": 0.95, "class_id": 0}]

        class _MockRec:
            def decode_batch(self, crops):
                return [("", 0.0, 0.0) for _ in crops]

        class _MockHud:
            def read_hud(self, _img, **_kwargs):
                return HudState()

        eng = BattlePerceptionEngine(
            base_dir=ROOT,
            yolo_detector=_MockYolo(),
            rec_decoder=_MockRec(),
            hud_reader=_MockHud(),
        )
        gal = get_task_live_gallery(task_id="flat_art_guard", base_dir=ROOT, load_static=False)
        gal.id_to_name = {117: "存在感+"}
        gal.name_to_id = {"存在感+": 117}
        with patch.object(gal, "match", wraps=gal.match) as mock_match:
            st = eng.full_perceive(flat_frame, task_id="flat_art_guard", base_dir=ROOT)
            self.assertEqual(len(st.cards), 1)
            self.assertIsNone(st.cards[0].card_id)
            mock_match.assert_not_called()

    def test_temp_support_blue_plus_guards_border_bleed_dim_and_flash(self) -> None:
        box = [60, 884, 188, 250]
        bx, by, bw, bh = box
        # 1) 顶边外缘蓝框渗入（y=bot-28..bot-25）与左侧蓝渗入 -> False
        bleed = _blank_frame((35, 35, 40))
        bleed[1104:1134, bx : bx + bw] = (245, 245, 245)
        bleed[1112:1124, bx + 40 : bx + 110 : 3] = (25, 25, 25)
        bleed[1106:1109, bx + 12 : bx + 48] = (245, 165, 35)  # 顶边渗蓝
        bleed[1112:1124, bx + 8 : bx + 20] = (245, 165, 35)   # 卡名左侧渗蓝
        self.assertIs(_detect_temp_support_blue_plus_unified(bleed, box, bx + bw), False)

        # 2) 卡名右侧真实蓝「+」-> True
        real_blue = bleed.copy()
        real_blue[1112:1124, bx + 150 : bx + 164] = (245, 165, 35)
        self.assertIs(_detect_temp_support_blue_plus_unified(real_blue, box, bx + bw), True)

        # 3) 变暗铭牌 -> None（禁止误判 False）
        dim = np.clip(bleed.astype(np.float32) * 0.65, 0, 255).astype(np.uint8)
        self.assertIsNone(_detect_temp_support_blue_plus_unified(dim, box, bx + bw))


class StateMachineHardeningTests(unittest.TestCase):
    def test_default_click_coordinates_match_720p_rois(self) -> None:
        cfg = BattleMachineConfig()
        self.assertEqual(cfg.skip_button_pos, (655, 780))
        self.assertEqual(cfg.drink_detail_close_pos, (215, 1180))

    def test_selecting_does_not_auto_dismiss_own_card_detail_preview_panel(self) -> None:
        clock = _VirtualClock(0.0)
        transport = _VirtualTransport(clock)
        phase = ["hand"]

        def on_click(_now, _x, _y):
            phase[0] = "selected" if phase[0] == "hand" else "playing"

        transport._on_click = on_click

        def probe(_f, _p):
            if phase[0] == "hand":
                return _FakeMetrics(skip_visible=True, stage_mad=45.0, card_detail_open=False, selected_index=-1)
            if phase[0] == "selected":
                # 真实感知：选卡弹出预览板时 card_detail_open 与 panel_open 同为 True
                return _FakeMetrics(
                    skip_visible=True,
                    stage_mad=45.0,
                    card_detail_open=True,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return _FakeMetrics(skip_visible=False, stage_mad=50.0, bar_mad=25.0, bar_iou=0.5)

        close_calls = [0]
        fsm = BattleStateMachine(
            transport,
            _ScriptedPerception(
                probe,
                lambda _f: {"cards": [{"slot": 0, "box": [120, 884, 188, 250], "key": "脚光+", "yolo_label": "cards"}]},
            ),
            lambda fs: {"type": "play", "slot": 0, "box": fs["cards"][0]["box"], "key": "脚光+"},
            on_close_card_detail=lambda _f: close_calls.__setitem__(0, close_calls[0] + 1),
        )
        while fsm.confirmed_plays < 1:
            out = fsm.step()
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)
        self.assertEqual(fsm.confirmed_plays, 1)
        self.assertEqual(close_calls[0], 0)
        self.assertEqual(len(transport.clicks), 2)

    def test_selecting_transition_frame_race_never_self_cancels(self) -> None:
        # 1) default_probe_selection 在 target_box 存在时，单帧 panel_open/orange 分离或 max_rise>=8 不发 -2
        snap_panel_only = default_probe_selection(
            None,
            target_box=[120, 884, 188, 250],
            metrics=_FakeMetrics(panel_open=True, target_orange_badge=False, any_orange_badge=False, selected_index=None),
        )
        self.assertEqual(snap_panel_only.selected_index, -1)

        snap_rise_only = default_probe_selection(
            None,
            target_box=[120, 884, 188, 250],
            metrics=_FakeMetrics(
                panel_open=False,
                target_orange_badge=False,
                any_orange_badge=False,
                max_card_rise_px=16.0,
                selected_index=None,
            ),
        )
        self.assertEqual(snap_rise_only.selected_index, -1)

        snap_wrong_orange = default_probe_selection(
            None,
            target_box=[120, 884, 188, 250],
            metrics=_FakeMetrics(panel_open=True, target_orange_badge=False, any_orange_badge=True, selected_index=None),
        )
        self.assertEqual(snap_wrong_orange.selected_index, -2)

        # 2) FSM 在 SELECTING 第 1 帧出现短暂过渡帧（仅 panel_open 或 selected_index=-2）不自取消，下一帧确认后顺利打出
        clock = _VirtualClock(0.0)
        transport = _VirtualTransport(clock)
        clicks = [0]
        sel_ticks = [0]
        transport._on_click = lambda _n, _x, _y: clicks.__setitem__(0, clicks[0] + 1)

        def probe(_f, _p):
            if clicks[0] == 0:
                return _FakeMetrics(skip_visible=True, stage_mad=45.0, selected_index=-1)
            if clicks[0] == 1:
                sel_ticks[0] += 1
                if sel_ticks[0] == 1:
                    # 单帧过渡竞态：即使返回 -2 也不得立即点 (5, 5)
                    return _FakeMetrics(skip_visible=True, stage_mad=45.0, panel_open=True, target_orange_badge=False, selected_index=-2)
                return _FakeMetrics(
                    skip_visible=True,
                    stage_mad=45.0,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return _FakeMetrics(skip_visible=False, stage_mad=50.0)

        fsm = BattleStateMachine(
            transport,
            _ScriptedPerception(
                probe,
                lambda _f: {"cards": [{"slot": 0, "box": [120, 884, 188, 250], "key": "脚光+", "yolo_label": "cards"}]},
            ),
            lambda fs: {"type": "play", "slot": 0, "box": fs["cards"][0]["box"], "key": "脚光+"},
        )
        while fsm.confirmed_plays < 1:
            out = fsm.step()
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)
        self.assertNotIn((5, 5), [(x, y) for _, x, y in transport.clicks])
        self.assertEqual(len(transport.clicks), 2)

    def test_suggestions_canonicalization_interior_mad_nan_and_rise_ncc_up_to_64px(self) -> None:
        clock = _VirtualClock(0.0)
        fsm = BattleStateMachine(
            _VirtualTransport(clock),
            _ScriptedPerception(lambda _f, _p: _FakeMetrics(), lambda _f: {"cards": []}),
            lambda _fs: {"type": "wait"},
        )
        frame = _blank_frame((35, 35, 40))
        # 1) 静息 suggestions(y=868, h=282) 与普通卡(y=894, h=250) 不误判 lingering raised
        resting_cards = [
            {"box": [38, 868, 209, 282], "yolo_label": "suggestions"},
            {"box": [483, 894, 188, 250], "yolo_label": "cards"},
        ]
        self.assertFalse(fsm._detect_lingering_raised_card(resting_cards, frame))
        # 真抬牌(y=840) 必须检出
        raised_cards = [
            {"box": [38, 840, 188, 250], "yolo_label": "cards"},
            {"box": [483, 894, 188, 250], "yolo_label": "cards"},
        ]
        self.assertTrue(fsm._detect_lingering_raised_card(raised_cards, frame))

        # 2) compute_card_interior_mad 空列表或飞牌返回 nan，不再回退未掩码舞台条带
        f_a = _blank_frame((40, 40, 45))
        f_b = _blank_frame((180, 180, 185))
        self.assertTrue(math.isnan(compute_card_interior_mad(f_a, f_b, [])))
        self.assertTrue(math.isnan(compute_card_interior_mad(f_a, f_b, [[240, 420, 188, 250]])))

        # 3) _estimate_card_rise_px 扩至 64px 且零均值 NCC 抗提亮偏移
        base = _blank_frame((35, 35, 40))
        box = [120, 884, 188, 250]
        # 绘制有丰富纹理的铭牌
        rng = np.random.default_rng(7)
        strip_tex = rng.integers(30, 210, size=(24, 172, 3), dtype=np.uint8)
        base[1106:1130, 128:300] = strip_tex
        cur = _blank_frame((35, 35, 40))
        # 向上抬升 48px 并整体提亮 +22（旧 36px 上限与 raw MAD<6 均会漏检返 0.0）
        cur[1106 - 48 : 1130 - 48, 128:300] = np.clip(strip_tex.astype(np.int16) + 22, 0, 255).astype(np.uint8)
        rise = _estimate_card_rise_px(base, cur, [box])
        self.assertGreaterEqual(rise, 46.0)
        self.assertLessEqual(rise, 50.0)

        # 未抬升但整体提亮的静牌 -> 不误报抬升
        bright_static = base.copy()
        bright_static[1106:1130, 128:300] = np.clip(strip_tex.astype(np.int16) + 20, 0, 255).astype(np.uint8)
        self.assertEqual(_estimate_card_rise_px(base, bright_static, [box]), 0.0)

    def test_confirming_transition_ticks_requires_live_non_frozen_for_second_tick(self) -> None:
        clock = _VirtualClock(0.0)
        transport = _VirtualTransport(clock)
        clicks = [0]
        confirm_ticks = [0]
        transport._on_click = lambda _n, _x, _y: clicks.__setitem__(0, clicks[0] + 1)

        def probe(_f, _p):
            if clicks[0] == 0:
                return _FakeMetrics(skip_visible=True, stage_mad=48.0, selected_index=-1)
            if clicks[0] == 1:
                return _FakeMetrics(
                    skip_visible=True,
                    stage_mad=48.0,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            confirm_ticks[0] += 1
            # 确认点击后前 4 帧模拟器冻结（stage_mad=0.0）停在单帧瞬态 skip_visible=False -> 严禁误确认出牌
            if confirm_ticks[0] <= 4:
                return _FakeMetrics(skip_visible=False, stage_mad=0.0)
            # 第 5 帧恢复活帧（stage_mad=50.0）且 skip 消失 -> 立即确认出牌
            return _FakeMetrics(skip_visible=False, stage_mad=50.0)

        fsm = BattleStateMachine(
            transport,
            _ScriptedPerception(
                probe,
                lambda _f: {"cards": [{"slot": 0, "box": [120, 884, 188, 250], "key": "脚光+", "yolo_label": "cards"}]},
            ),
            lambda fs: {"type": "play", "slot": 0, "box": fs["cards"][0]["box"], "key": "脚光+"},
        )
        while fsm.state != BattleState.CONFIRMING:
            o = fsm.step()
            if o.sleep_s > 0:
                transport.sleep(o.sleep_s)

        # 冻结 4 帧期间绝不能确认出牌
        for _ in range(4):
            o = fsm.step()
            self.assertEqual(fsm.confirmed_plays, 0)
            self.assertEqual(fsm.state, BattleState.CONFIRMING)
            self.assertEqual(o.action, "confirm_transitioning")
            transport.sleep(o.sleep_s)

        # 恢复活帧 -> 确认出牌
        o_live = fsm.step()
        self.assertEqual(o_live.action, "play_confirmed")
        self.assertEqual(fsm.confirmed_plays, 1)


class HygieneAndZeroMaaTests(unittest.TestCase):
    def test_owned_files_zero_maa_and_zero_drive_paths(self) -> None:
        owned = (
            "extensions/hif/battle_engine/settle.py",
            "extensions/hif/battle_engine/perception.py",
            "extensions/hif/battle_engine/state_machine.py",
        )
        for rel in owned:
            path = ROOT / rel
            src = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"[A-Za-z]:\\", src), rel)
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name == "maa" or alias.name.startswith("maa."), rel)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod == "maa" or mod.startswith("maa."), rel)

        probe_maa = (
            "import importlib, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "class _BlockMaa:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'maa' or name.startswith('maa.'):\n"
            "            raise ImportError(name)\n"
            "        return None\n"
            "sys.meta_path.insert(0, _BlockMaa())\n"
            "for m in ('extensions.hif.battle_engine.settle', 'extensions.hif.battle_engine.perception', "
            "'extensions.hif.battle_engine.state_machine'):\n"
            "    importlib.import_module(m)\n"
        )
        proc = subprocess.run([sys.executable, "-c", probe_maa], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
