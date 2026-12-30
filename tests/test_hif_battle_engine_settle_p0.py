"""HIF 战斗稳态引擎 P0-2 / P0-3 / P0-4 专项回归单元测试（纯合成帧、零硬编码路径、零 maa 导入）。"""
from __future__ import annotations

import ast
import pathlib
import re
import subprocess
import sys
import unittest

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif.battle_engine import BattlePerceptionEngine, FastFrameMetrics, HandCardState  # noqa: E402
from extensions.hif.battle_engine.perception import (  # noqa: E402
    NAME_BAR_SLICE,
    compute_local_card_band_mad,
)
from extensions.hif.battle_engine.settle import (  # noqa: E402
    REST_CARD_H_MAX,
    REST_SUGGESTION_H_MAX,
    AdaptiveSettleController,
    SettleConfig,
    StageMode,
    check_canonical_rest_geometry,
)


def _blank_frame(bgr: tuple[int, int, int] = (35, 35, 40)) -> np.ndarray:
    return np.full((1280, 720, 3), bgr, dtype=np.uint8)


def _paint_nameplate(
    frame: np.ndarray,
    x0: int,
    width: int,
    *,
    bg_bgr: tuple[int, int, int] = (242, 242, 242),
    ink_bgr: tuple[int, int, int] = (30, 30, 30),
    ink_cols: int = 44,
    green_top_ratio: float = 0.0,
) -> None:
    """在 NAME_BAR_SLICE 高度带内绘制一张真实结构手牌铭牌（底/顶白边 + 居中深色卡名墨水）。"""
    by0, by1, _, _ = NAME_BAR_SLICE
    x1 = min(720, x0 + width)
    frame[by0:by1, x0:x1] = bg_bgr
    if green_top_ratio > 0.0:
        # 模拟定制卡顶部绿光闪烁打断部分顶边列，但底边白条完整。
        g_cols = max(1, int(round((x1 - x0) * green_top_ratio)))
        step = max(2, (x1 - x0) // max(1, g_cols // 4))
        for gx in range(x0 + 12, x1 - 12, step):
            frame[by0 : by0 + 2, gx : min(x1 - 4, gx + 4)] = (120, 225, 115)
    if ink_cols > 0:
        cx = (x0 + x1) // 2
        ix0 = max(x0 + 10, cx - ink_cols // 2)
        ix1 = min(x1 - 10, ix0 + ink_cols)
        frame[by0 + 5 : by1 - 6, ix0:ix1:2] = ink_bgr


class P0NameplateSegmentFilterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.eng = BattlePerceptionEngine(base_dir=ROOT)

    def test_filters_stage_glare_idol_leg_and_suggestion_halo_outside_cards(self) -> None:
        by0, by1, _, _ = NAME_BAR_SLICE

        # W1 样式：3 卡（左亮卡+外部推荐呼吸光晕、中暗卡、右亮卡）+ 左端舞台白光抖动
        f1 = _blank_frame()
        _paint_nameplate(f1, 51, 185)
        _paint_nameplate(f1, 484, 185)
        # 左侧舞台白光 + 卡体外推荐光晕（帧 1 与帧 2 明显移动）
        f1[by0:by1, 20:46] = (246, 246, 246)
        f1[by0:by1, 239:258] = (240, 245, 248)

        f2 = _blank_frame()
        _paint_nameplate(f2, 51, 185)
        _paint_nameplate(f2, 484, 185)
        f2[by0:by1, 28:48] = (246, 246, 246)
        f2[by0:by1, 466:480] = (244, 244, 244)

        m_w1 = self.eng.fast_probe(f2, f1)
        self.assertFalse(m_w1.low_mask)
        self.assertGreaterEqual(m_w1.bar_mask_px, 4000)
        self.assertGreaterEqual(m_w1.bar_iou, 0.999)
        self.assertLess(m_w1.bar_mad, 1.0)

        # W2 样式：单张居中亮卡 + 右侧 38px 偶像腿部移动白光
        w2_a = _blank_frame()
        _paint_nameplate(w2_a, 268, 184)
        w2_a[by0:by1, 463:501] = (245, 245, 245)

        w2_b = _blank_frame()
        _paint_nameplate(w2_b, 268, 184)
        w2_b[by0:by1, 488:526] = (245, 245, 245)

        m_w2 = self.eng.fast_probe(w2_b, w2_a)
        self.assertFalse(m_w2.low_mask)
        self.assertGreaterEqual(m_w2.bar_iou, 0.999)
        self.assertLess(m_w2.bar_mad, 1.0)

    def test_filters_wide_pure_white_stage_spotlight_without_ink_when_card_present(self) -> None:
        by0, by1, _, _ = NAME_BAR_SLICE
        f1 = _blank_frame()
        _paint_nameplate(f1, 51, 185)
        # 110px 宽纯白无墨水舞台聚光灯，两帧间大幅位移
        f1[by0:by1, 320:430] = (248, 248, 248)

        f2 = _blank_frame()
        _paint_nameplate(f2, 51, 185)
        f2[by0:by1, 450:560] = (248, 248, 248)

        m = self.eng.fast_probe(f2, f1)
        self.assertFalse(m.low_mask)
        self.assertAlmostEqual(m.bar_iou, 1.0, places=4)
        self.assertAlmostEqual(m.bar_mad, 0.0, places=4)

    def test_allows_five_card_short_name_and_custom_green_top_shimmer(self) -> None:
        # 5 卡叠牌短名（120px 宽、短字迹 ~20px 宽）+ 定制绿光打断 35% 顶边列的卡
        f = _blank_frame()
        _paint_nameplate(f, 21, 120, ink_cols=16)  # 类似「意地」2 字短名
        _paint_nameplate(f, 144, 120, ink_cols=40, green_top_ratio=0.35)
        _paint_nameplate(f, 514, 185, ink_cols=50)

        m = self.eng.fast_probe(f, f)
        self.assertFalse(m.low_mask)
        self.assertGreaterEqual(m.bar_mask_px, 6000)
        self.assertAlmostEqual(m.bar_iou, 1.0, places=4)
        self.assertAlmostEqual(m.bar_mad, 0.0, places=4)

        # 单张 5 卡短名独立出现也能稳过 >=1500 主通道
        f_single_short = _blank_frame()
        _paint_nameplate(f_single_short, 144, 120, ink_cols=16)
        m_short = self.eng.fast_probe(f_single_short, f_single_short)
        self.assertFalse(m_short.low_mask)
        self.assertGreaterEqual(m_short.bar_mask_px, 1500)

    def test_dimmed_card_slide_in_never_drops_to_low_mask(self) -> None:
        by0, by1, _, _ = NAME_BAR_SLICE
        # 暗牌/变暗切入期（亮度 >=130, 宽 185px）滑入 + 40px 舞台杂散亮斑
        dim1 = _blank_frame((25, 25, 25))
        _paint_nameplate(dim1, 80, 185, bg_bgr=(152, 154, 156), ink_bgr=(60, 60, 62), ink_cols=36)
        dim1[by0:by1, 560:600] = (165, 165, 165)

        dim2 = _blank_frame((25, 25, 25))
        _paint_nameplate(dim2, 220, 185, bg_bgr=(152, 154, 156), ink_bgr=(60, 60, 62), ink_cols=36)
        dim2[by0:by1, 610:650] = (165, 165, 165)

        m_dim = self.eng.fast_probe(dim2, dim1)
        self.assertFalse(m_dim.low_mask)
        self.assertGreaterEqual(m_dim.bar_mask_px, 1000)
        self.assertLess(m_dim.bar_iou, 0.80)
        self.assertGreater(m_dim.bar_mad, 15.0)

        # 仅有 <85px 窄杂光（无暗牌）时必须落入 low_mask=True
        narrow1 = _blank_frame((25, 25, 25))
        narrow1[by0:by1, 100:160] = (165, 165, 165)
        narrow2 = _blank_frame((25, 25, 25))
        narrow2[by0:by1, 200:260] = (165, 165, 165)
        m_narrow = self.eng.fast_probe(narrow2, narrow1)
        self.assertTrue(m_narrow.low_mask)
        self.assertEqual(m_narrow.bar_mask_px, 0)

    def test_real_bright_card_motion_is_still_detected(self) -> None:
        f1 = _blank_frame()
        _paint_nameplate(f1, 100, 185)
        f2 = _blank_frame()
        _paint_nameplate(f2, 180, 185)

        m = self.eng.fast_probe(f2, f1)
        self.assertFalse(m.low_mask)
        self.assertLess(m.bar_iou, 0.80)
        self.assertGreater(m.bar_mad, 25.0)

    def test_bottom_only_glare_without_top_border_is_rejected(self) -> None:
        by0, by1, _, _ = NAME_BAR_SLICE
        f = _blank_frame()
        # 仅底部 6 行亮白、顶边无白边 -> 拒绝
        f[by1 - 6 : by1, 100:320] = (245, 245, 245)
        m = self.eng.fast_probe(f, f)
        self.assertTrue(m.low_mask)
        self.assertEqual(m.bar_mask_px, 0)

    def test_compute_local_card_band_mad_contracts_and_glow_isolation(self) -> None:
        by0, by1, _, _ = NAME_BAR_SLICE
        f1 = _blank_frame()
        _paint_nameplate(f1, 50, 186)
        # 推荐框外圈光晕在 [38..56] 与 [230..247] 强烈闪烁，但规范卡内 [56..228] 纹丝不动
        f1[by0:by1, 38:56] = (245, 245, 245)
        f1[by0:by1, 230:247] = (245, 245, 245)
        f1[by0:by1, 460:520] = (250, 250, 250)

        f2 = _blank_frame()
        _paint_nameplate(f2, 50, 186)
        f2[by0:by1, 38:56] = (40, 40, 45)
        f2[by0:by1, 230:247] = (40, 40, 45)
        f2[by0:by1, 460:520] = (40, 40, 45)

        sug_det = {"box": [38, 873, 209, 273], "yolo_label": "suggestions"}
        mad_mod = compute_local_card_band_mad(f2, f1, [sug_det])
        mad_cls = BattlePerceptionEngine.compute_local_card_band_mad(f2, f1, [sug_det])
        mad_inst = self.eng.compute_local_card_band_mad(f2, f1, [sug_det])
        self.assertIsNotNone(mad_mod)
        self.assertEqual(mad_mod, mad_cls)
        self.assertEqual(mad_mod, mad_inst)
        self.assertLess(mad_mod, 0.5)

        # 卡内真实位移 -> 立刻报高 MAD
        f_move = _blank_frame()
        _paint_nameplate(f_move, 82, 186)
        mad_move = compute_local_card_band_mad(f_move, f1, [[50, 884, 186, 250]])
        self.assertIsNotNone(mad_move)
        self.assertGreater(mad_move, 15.0)

        # 兼容 HandCardState 对象与 (box, score) 二元组
        hc = HandCardState(slot=0, box=(50, 884, 186, 250))
        self.assertAlmostEqual(compute_local_card_band_mad(f2, f1, [hc]), 0.0, places=4)
        self.assertAlmostEqual(compute_local_card_band_mad(f2, f1, [([50, 884, 186, 250], 0.95)]), 0.0, places=4)

        # 异常输入与中屏飞牌（不与名条带垂直相交）安全返回 None
        self.assertIsNone(compute_local_card_band_mad(f2, f1, []))
        self.assertIsNone(compute_local_card_band_mad(f2, None, [sug_det]))  # type: ignore[arg-type]
        self.assertIsNone(compute_local_card_band_mad(f2, np.zeros((100, 100, 3), dtype=np.uint8), [sug_det]))
        self.assertIsNone(compute_local_card_band_mad(f2, f1, [[260, 420, 188, 250]]))


class P0FreezeSelfPoisoningTests(unittest.TestCase):
    @staticmethod
    def _clean(stage_mad: float = 45.0) -> FastFrameMetrics:
        return FastFrameMetrics(skip_visible=True, stage_mad=stage_mad, bar_mad=0.4, bar_iou=0.998, bar_mask_px=4200)

    @staticmethod
    def _noskip(stage_mad: float = 45.0) -> FastFrameMetrics:
        return FastFrameMetrics(skip_visible=False, stage_mad=stage_mad, bar_mad=20.0, bar_iou=0.5, bar_mask_px=4200)

    @staticmethod
    def _moving(stage_mad: float = 45.0) -> FastFrameMetrics:
        return FastFrameMetrics(skip_visible=True, stage_mad=stage_mad, bar_mad=6.5, bar_iou=0.92, bar_mask_px=4200)

    def test_reset_settle_clears_timers_and_hand_moving_but_preserves_telemetry(self) -> None:
        ctrl = AdaptiveSettleController()
        ctrl.observe(self._clean(45.0), now_s=10.0, screencap_ms=18.0)
        ctrl.observe(self._clean(0.0), now_s=10.35, screencap_ms=18.0)
        ctrl.observe(self._moving(45.0), now_s=10.45, screencap_ms=18.0, hand_box_stable=True)
        self.assertEqual(ctrl.stage_mode, StageMode.DYNAMIC_3D)
        self.assertGreater(ctrl.recent_freeze_ms, 0.0)
        self.assertIsNotNone(ctrl._last_obs_ts)
        self.assertIsNotNone(ctrl._last_live_ts)
        self.assertIsNotNone(ctrl._hand_moving_started_at)
        self.assertEqual(ctrl._hand_moving_in_card_stable, 1)

        prev_mode = ctrl.stage_mode
        prev_cap = ctrl.ema_screencap_ms
        prev_period = ctrl.ema_frame_period_ms
        prev_freeze = ctrl.recent_freeze_ms

        ctrl.reset_settle(arm_post_play_score_gate=True)
        self.assertIsNone(ctrl._last_obs_ts)
        self.assertIsNone(ctrl._last_live_ts)
        self.assertEqual(ctrl._current_freeze_streak_ms, 0.0)
        self.assertIsNone(ctrl._hand_moving_started_at)
        self.assertEqual(ctrl._hand_moving_in_card_stable, 0)
        self.assertEqual(ctrl.stage_mode, prev_mode)
        self.assertEqual(ctrl.ema_screencap_ms, prev_cap)
        self.assertEqual(ctrl.ema_frame_period_ms, prev_period)
        self.assertEqual(ctrl.recent_freeze_ms, prev_freeze)

    def test_15s_play_or_drink_gap_after_reset_settle_never_poisons_freeze(self) -> None:
        ctrl = AdaptiveSettleController()
        for step in range(4):
            ctrl.observe(
                self._clean(45.0),
                now_s=10.0 + step * 0.095,
                screencap_ms=15.0,
                expected_sleep_ms=80.0 if step else 0.0,
            )
        self.assertEqual(ctrl.recent_freeze_ms, 0.0)

        # 出牌/用饮耗时 15s 后重新进入等待
        ctrl.reset_settle(arm_post_play_score_gate=True)
        t = 25.5
        d0 = ctrl.observe(self._clean(45.0), now_s=t, screencap_ms=15.0, expected_sleep_ms=0.0)
        self.assertFalse(d0.settled)
        self.assertEqual(ctrl.recent_freeze_ms, 0.0)
        self.assertEqual(ctrl.select_retry_wait_s, 3.0)
        self.assertEqual(ctrl.confirm_retry_wait_s, 3.0)
        self.assertEqual(ctrl.min_settle_ms, 240.0)

        settled_at = None
        for _ in range(6):
            t += 0.095
            d = ctrl.observe(self._clean(45.0), now_s=t, screencap_ms=15.0, expected_sleep_ms=80.0)
            if d.settled:
                settled_at = t
                break
        self.assertIsNotNone(settled_at)
        self.assertLess(settled_at - 25.5, 0.35)
        self.assertEqual(ctrl.recent_freeze_ms, 0.0)

    def test_expected_sleep_ms_decouples_skip_fail_sleep_and_poll_sleep(self) -> None:
        ctrl = AdaptiveSettleController()
        t = 50.0
        # 6 轮 SKIP_FAIL_SLEEP(300ms) + 识别(140ms) = 440ms，不污染 recent_freeze_ms
        for i in range(6):
            d = ctrl.observe(
                self._noskip(48.0),
                now_s=t,
                screencap_ms=16.0,
                expected_sleep_ms=300.0 if i else 0.0,
            )
            self.assertFalse(d.settled)
            self.assertEqual(ctrl.recent_freeze_ms, 0.0)
            t += 0.440

        # SKIP 恢复后连续 poll_s=80ms（周期 95ms），ema_frame_period 迅速收敛回正常值并 ~0.3s 放行
        t_skip = t
        first = True
        dec = None
        for _ in range(10):
            dec = ctrl.observe(
                self._clean(48.0),
                now_s=t,
                screencap_ms=16.0,
                expected_sleep_ms=300.0 if first else 80.0,
            )
            first = False
            if dec.settled:
                break
            t += 0.095
        self.assertIsNotNone(dec)
        self.assertTrue(dec.settled)
        self.assertEqual(ctrl.recent_freeze_ms, 0.0)
        self.assertLess(t - t_skip, 0.40)
        self.assertLess(ctrl.ema_frame_period_ms, 100.0)

    def test_real_freeze_with_expected_sleep_still_full_credit_and_resets_recovery_frame(self) -> None:
        ctrl = AdaptiveSettleController()
        ctrl.observe(self._clean(45.0), now_s=100.0, screencap_ms=15.0, expected_sleep_ms=0.0)

        # 注入 800ms 真实模拟器冻结（stage_mad=0.0），同时调用方持续传入 expected_sleep_ms=80ms
        t = 100.095
        for _ in range(8):
            d = ctrl.observe(self._clean(0.0), now_s=t, screencap_ms=15.0, expected_sleep_ms=80.0)
            self.assertFalse(d.settled)
            self.assertTrue(d.is_frozen)
            t += 0.095

        self.assertGreaterEqual(ctrl.recent_freeze_ms, 750.0)
        self.assertGreaterEqual(ctrl.min_settle_ms, 800.0)

        # 冻结恢复首帧必须归零重计（stable_live_frames=1, settle_elapsed_ms=0.0），严禁早放
        d_rec = ctrl.observe(self._clean(45.0), now_s=t, screencap_ms=15.0, expected_sleep_ms=80.0)
        self.assertFalse(d_rec.settled)
        self.assertEqual(d_rec.stable_live_frames, 1)
        self.assertEqual(d_rec.settle_elapsed_ms, 0.0)

        # 第 2 帧（95ms << min_settle_ms）仍不放行，需满足完整扩张后的 min_settle_ms
        t += 0.095
        d_next = ctrl.observe(self._clean(45.0), now_s=t, screencap_ms=15.0, expected_sleep_ms=80.0)
        self.assertFalse(d_next.settled)

        while not d_next.settled:
            t += 0.095
            d_next = ctrl.observe(self._clean(45.0), now_s=t, screencap_ms=15.0, expected_sleep_ms=80.0)
        self.assertGreaterEqual(d_next.settle_elapsed_ms, d_next.min_settle_ms)
        self.assertGreaterEqual(d_next.stable_live_frames, 2)

    def test_screencap_block_and_unexplained_eff_dt_stall_trigger_freeze(self) -> None:
        # 场景 A：eff_dt_ms 超阈值（raw=440ms, sleep=80ms -> eff=360ms >= 220ms）
        ctrl_a = AdaptiveSettleController()
        ctrl_a.observe(self._clean(45.0), now_s=1.00, screencap_ms=15.0)
        ctrl_a.observe(self._clean(45.0), now_s=1.10, screencap_ms=15.0, expected_sleep_ms=80.0)
        d_stall = ctrl_a.observe(self._clean(45.0), now_s=1.54, screencap_ms=15.0, expected_sleep_ms=80.0)
        self.assertFalse(d_stall.settled)
        self.assertEqual(d_stall.stable_live_frames, 1)
        self.assertEqual(d_stall.settle_elapsed_ms, 0.0)
        self.assertGreaterEqual(ctrl_a.recent_freeze_ms, 350.0)

        # 场景 B：截屏阻塞（screencap_ms=380ms）即使 raw_dt 接近 sleep 也必须记冻结并重置恢复首帧
        ctrl_b = AdaptiveSettleController()
        ctrl_b.observe(self._clean(45.0), now_s=10.00, screencap_ms=15.0)
        ctrl_b.observe(self._clean(45.0), now_s=10.10, screencap_ms=15.0, expected_sleep_ms=80.0)
        d_cap = ctrl_b.observe(self._clean(45.0), now_s=10.20, screencap_ms=380.0, expected_sleep_ms=80.0)
        self.assertFalse(d_cap.settled)
        self.assertEqual(d_cap.stable_live_frames, 1)
        self.assertGreaterEqual(ctrl_b.recent_freeze_ms, 380.0)

    def test_observe_backward_compatible_with_legacy_signature(self) -> None:
        ctrl = AdaptiveSettleController(SettleConfig(dynamic_min_settle_ms=200.0))
        d = None
        for i in range(5):
            d = ctrl.observe(self._clean(45.0), now_s=1.0 + i * 0.08, screencap_ms=10.0)
        self.assertIsNotNone(d)
        self.assertTrue(d.settled)


class P0RestGeometryAndHandMovingFallbackTests(unittest.TestCase):
    @staticmethod
    def _moving(stage_mad: float = 45.0) -> FastFrameMetrics:
        return FastFrameMetrics(skip_visible=True, stage_mad=stage_mad, bar_mad=6.2, bar_iou=0.92, bar_mask_px=4200)

    def test_rest_suggestion_h_max_282_vs_cards_h_max_260(self) -> None:
        self.assertEqual(REST_CARD_H_MAX, 260)
        self.assertEqual(REST_SUGGESTION_H_MAX, 282)

        # W1 实帧推荐框：y=873, h=273..276 以及边界 y=868, h=282 均放行
        for box in ([38, 873, 209, 273], [38, 871, 209, 276], [38, 868, 209, 282]):
            g = check_canonical_rest_geometry([{"box": box, "yolo_label": "suggestions"}])
            self.assertTrue(g.ok, box)
        # suggestions 超出 282 仍拒
        g_over = check_canonical_rest_geometry([{"box": [38, 868, 209, 283], "yolo_label": "suggestions"}])
        self.assertFalse(g_over.ok)
        self.assertEqual(g_over.reason, "non_canonical_rest_geometry")

        # 普通 cards / useless 严格维持 260 上限
        self.assertTrue(check_canonical_rest_geometry([{"box": [50, 884, 188, 260], "yolo_label": "cards"}]).ok)
        self.assertFalse(check_canonical_rest_geometry([{"box": [50, 884, 188, 261], "yolo_label": "cards"}]).ok)
        self.assertFalse(check_canonical_rest_geometry([{"box": [50, 884, 188, 261], "yolo_label": "useless"}]).ok)

        # 中屏飞牌即使标 suggestions 仍严格拒绝
        g_fly = check_canonical_rest_geometry([{"box": [240, 500, 195, 270], "yolo_label": "suggestions"}])
        self.assertFalse(g_fly.ok)
        self.assertEqual(g_fly.reason, "mid_screen_flight")

        # verify_rest_geometry 对 W1 组合整手放行且不触发 freeze bump
        ctrl = AdaptiveSettleController()
        vg = ctrl.verify_rest_geometry(
            [
                {"box": [38, 873, 209, 273], "yolo_label": "suggestions"},
                {"box": [265, 883, 190, 251], "yolo_label": "useless"},
                {"box": [483, 884, 189, 250], "yolo_label": "cards"},
            ],
            now_s=10.0,
        )
        self.assertTrue(vg.ok)
        self.assertEqual(ctrl.recent_freeze_ms, 0.0)

    def test_hand_moving_never_blind_settles_without_hand_box_stable(self) -> None:
        ctrl = AdaptiveSettleController()
        t = 0.0
        for _ in range(100):  # 连续 9.5 秒 hand_moving，始终未传入 hand_box_stable=True
            d = ctrl.observe(self._moving(45.0), now_s=t, screencap_ms=15.0, expected_sleep_ms=80.0)
            self.assertFalse(d.settled)
            self.assertEqual(d.reason, "hand_moving")
            t += 0.095

    def test_hand_moving_2500ms_bounded_fallback_requires_two_consecutive_live_stable_frames(self) -> None:
        ctrl = AdaptiveSettleController()
        # 前 2.4s 即使传 hand_box_stable=True 也不提前放行
        for step in range(25):
            d = ctrl.observe(
                self._moving(45.0),
                now_s=step * 0.10,
                screencap_ms=15.0,
                expected_sleep_ms=80.0 if step else 0.0,
                hand_box_stable=True,
            )
            self.assertFalse(d.settled)
            self.assertEqual(d.reason, "hand_moving")

        # 2.5s 处先注入一帧抖动 hand_box_stable=False -> 归零连续稳态计数
        d_jit = ctrl.observe(self._moving(45.0), now_s=2.50, screencap_ms=15.0, expected_sleep_ms=80.0, hand_box_stable=False)
        self.assertFalse(d_jit.settled)
        self.assertEqual(ctrl._hand_moving_in_card_stable, 0)

        # 2.6s 第 1 帧 hand_box_stable=True -> 仅 1 帧，仍不放行
        d1 = ctrl.observe(self._moving(45.0), now_s=2.60, screencap_ms=15.0, expected_sleep_ms=80.0, hand_box_stable=True)
        self.assertFalse(d1.settled)
        self.assertEqual(d1.reason, "hand_moving")
        self.assertEqual(ctrl._hand_moving_in_card_stable, 1)

        # 2.7s 第 2 帧连续活帧 hand_box_stable=True -> 有界兜底放行！
        d2 = ctrl.observe(self._moving(45.0), now_s=2.70, screencap_ms=15.0, expected_sleep_ms=80.0, hand_box_stable=True)
        self.assertTrue(d2.settled)
        self.assertEqual(d2.reason, "settled_hand_moving_local_ok")
        self.assertGreaterEqual(d2.stable_live_frames, 2)

    def test_hand_moving_fallback_blocks_during_freeze_and_recovery_first_frame(self) -> None:
        ctrl = AdaptiveSettleController()
        for step in range(25):
            ctrl.observe(
                self._moving(45.0),
                now_s=step * 0.10,
                screencap_ms=15.0,
                expected_sleep_ms=80.0 if step else 0.0,
                hand_box_stable=False,
            )

        # 2.5s~3.0s 期间屏幕冻结（stage_mad=0.0），即使传 hand_box_stable=True 也绝不放行
        for step in range(6):
            df = ctrl.observe(
                self._moving(0.0),
                now_s=2.50 + step * 0.10,
                screencap_ms=15.0,
                expected_sleep_ms=80.0,
                hand_box_stable=True,
            )
            self.assertFalse(df.settled)
            self.assertEqual(ctrl._hand_moving_in_card_stable, 0)

        # 冻结恢复首帧（3.10s）：归零重计置 1，绝不于首帧放行
        d_rec1 = ctrl.observe(self._moving(45.0), now_s=3.10, screencap_ms=15.0, expected_sleep_ms=80.0, hand_box_stable=True)
        self.assertFalse(d_rec1.settled)
        self.assertEqual(ctrl._hand_moving_in_card_stable, 1)

        # 第 2 活帧（3.20s）：满足连续 2 活帧稳态后放行
        d_rec2 = ctrl.observe(self._moving(45.0), now_s=3.20, screencap_ms=15.0, expected_sleep_ms=80.0, hand_box_stable=True)
        self.assertTrue(d_rec2.settled)
        self.assertEqual(d_rec2.reason, "settled_hand_moving_local_ok")

    def test_hand_moving_timer_resets_when_interrupted_by_gates_flash_or_no_skip(self) -> None:
        interrupts = [
            ("no_skip", FastFrameMetrics(skip_visible=False, stage_mad=45.0, bar_mad=6.0, bar_iou=0.9, bar_mask_px=4000), {}),
            ("flashing", FastFrameMetrics(skip_visible=True, stage_mad=45.0, bar_mad=6.0, bar_iou=0.9, bar_mask_px=4000, flashing=True), {}),
            ("gate_a", self._moving(45.0), {"extra_play_banner": True}),
            ("gate_b", self._moving(45.0), {"score_jumping": True, "post_play_window_active": True}),
        ]
        for name, interrupt_m, extra_kw in interrupts:
            with self.subTest(interrupt=name):
                ctrl = AdaptiveSettleController()
                for step in range(23):
                    ctrl.observe(self._moving(45.0), now_s=step * 0.10, screencap_ms=15.0, expected_sleep_ms=80.0 if step else 0.0)
                self.assertIsNotNone(ctrl._hand_moving_started_at)

                # 中断帧清空 hand_moving 计时器与稳态计数
                ctrl.observe(interrupt_m, now_s=2.30, screencap_ms=15.0, expected_sleep_ms=80.0, **extra_kw)
                self.assertIsNone(ctrl._hand_moving_started_at)
                self.assertEqual(ctrl._hand_moving_in_card_stable, 0)

                # 恢复后 0.3s（远未满新 2.5s）绝不沿用旧计时放行
                for k in range(4):
                    d = ctrl.observe(
                        self._moving(45.0),
                        now_s=2.90 + k * 0.10,
                        screencap_ms=15.0,
                        expected_sleep_ms=80.0,
                        hand_box_stable=True,
                    )
                    self.assertFalse(d.settled, name)


class P0ZeroMaaAndHygieneTests(unittest.TestCase):
    def test_perception_and_settle_zero_maa_and_zero_drive_paths(self) -> None:
        for rel in ("extensions/hif/battle_engine/perception.py", "extensions/hif/battle_engine/settle.py"):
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

        probe = (
            "import importlib, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "class _BlockMaa:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'maa' or name.startswith('maa.'):\n"
            "            raise ImportError(name)\n"
            "        return None\n"
            "sys.meta_path.insert(0, _BlockMaa())\n"
            "importlib.import_module('extensions.hif.battle_engine.settle')\n"
            "importlib.import_module('extensions.hif.battle_engine.perception')\n"
        )
        proc = subprocess.run([sys.executable, "-c", probe], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
