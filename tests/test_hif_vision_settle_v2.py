"""战斗视觉稳态门禁 A|B、点击重试消除、`强化=未知` 根治与移卡/选牌提速专项回归测试。"""
from __future__ import annotations

import ast
import pathlib
import re
import subprocess
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

TESTS_DIR = pathlib.Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from extensions.hif import battle_vision as bv  # noqa: E402
from extensions.hif.battle_engine import (  # noqa: E402
    BattlePerceptionEngine,
    FastFrameMetrics,
    HudState,
    clear_task_live_gallery,
    get_task_live_gallery,
)
from extensions.hif.battle_engine.perception import ActionGateMetrics, probe_action_gates  # noqa: E402
from extensions.hif.battle_engine.settle import AdaptiveSettleController, SettleConfig, StageMode  # noqa: E402
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
PRODUCE = _MODS["produce"]
COMMON.STRATEGY_V2_CONFIG_PATH = str(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json")

SKIP = "ProduceHIF__ProduceRecognitionSkipRound"
CARDS = "ProduceHIF__ProduceRecognitionCards"
CHOOSE = "ProduceHIF__ProduceRecognitionChooseMoveCards"
MOVE = "ProduceHIF__ProduceMoveCards"


class _FakeClock:
    def __init__(self, start: float = 100.0):
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += float(dt)
        return self.t


def _frame(fill: int | tuple[int, int, int] = 75) -> np.ndarray:
    return np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), fill, dtype=np.uint8)


def _paint_top_score(frame: np.ndarray, *, text: str = "123456", x_offset: int = 0, dark_bg: bool = True) -> None:
    """在 TOP_SCORE_ROI 内绘制带深描边/暗底板的白色数字，模拟真实顶部总分区。"""
    x, y, w, h = bv.TOP_SCORE_ROI
    if dark_bg:
        frame[y : y + h, x : x + w] = (55, 55, 60)
    # 先画深描边，再画亮白笔画
    org = (x + 28 + x_offset, y + 29)
    cv2.putText(frame, text, org, cv2.FONT_HERSHEY_SIMPLEX, 0.95, (20, 20, 25), 5, cv2.LINE_AA)
    cv2.putText(frame, text, org, cv2.FONT_HERSHEY_SIMPLEX, 0.95, (248, 248, 248), 2, cv2.LINE_AA)


def _paint_cyan_banner(frame: np.ndarray, *, fill_ratio: float = 0.45, with_white_text: bool = True) -> None:
    """在 EXTRA_PLAY_BANNER_ROI 内绘制横贯青蓝再动横幅与居中白字「もう一枚使用できます」。"""
    x, y, w, h = bv.EXTRA_PLAY_BANNER_ROI
    if fill_ratio < 0.25:
        cols = max(1, int(round(w * fill_ratio)))
        frame[y : y + h, x : x + cols] = (240, 210, 45)
        return
    # 横贯三等分（按 fill_ratio 调整高度占比）并绘制居中白色字迹 (>=80px)
    rows = max(1, min(h, int(round(h * min(1.0, fill_ratio + 0.15)))))
    y0 = y + (h - rows) // 2
    frame[y0 : y0 + rows, x : x + w] = (245, 195, 38)
    if with_white_text:
        frame[y + 14 : y + 32, x + 90 : x + 330 : 4] = (250, 250, 250)


def _paint_hand_card(
    frame: np.ndarray,
    box: list[int],
    *,
    seed: int = 11,
    ink_w: int = 44,
    ink_centered: bool = True,
    blue_plus: bool = False,
    top_value_color: tuple[int, int, int] = (240, 240, 240),
) -> None:
    bx, by, bw, bh = box
    rng = np.random.default_rng(seed)
    frame[by : by + bh, bx : bx + bw] = rng.integers(50, 180, size=(bh, bw, 3), dtype=np.uint8)
    # 卡顶数值预览区 (y+4..y+42)
    frame[by + 8 : by + 36, bx + 12 : bx + min(bw - 8, 108)] = (50, 50, 55)
    frame[by + 10 : by + 34, bx + 16 : bx + min(bw - 12, 104) : 2] = top_value_color
    # 底部白名条
    bot = min(bv.FRAME_HEIGHT, by + bh, 1134)
    frame[bot - 30 : bot - 2, bx + 2 : bx + bw - 2] = (242, 242, 242)
    if ink_centered:
        ix0 = bx + max(8, (bw - ink_w) // 2)
    else:
        ix0 = bx + 6
    ix1 = min(bx + bw - 6, ix0 + ink_w)
    frame[bot - 22 : bot - 10, ix0:ix1:2] = (30, 30, 30)
    if blue_plus:
        px0 = min(bx + bw - 18, ix1 + 2)
        frame[bot - 22 : bot - 10, px0 : px0 + 10] = (245, 165, 35)


def _make_action(profession: str = "集中"):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._load_config(profession)
    action._reset_hif_recognition()
    action._reset_battle_upgrade_memory()
    action._last_turn_count = 5
    action._extra_turn_read_confirmed = True
    action._pending_extra_turns = 0
    action._extra_rollover_reserve = None
    return action


class PureModuleBoundaryTests(unittest.TestCase):
    def test_pure_vision_and_settle_modules_zero_maa_and_zero_drive_paths(self):
        targets = (
            ROOT / "extensions" / "hif" / "battle_vision.py",
            ROOT / "extensions" / "hif" / "battle_engine" / "perception.py",
            ROOT / "extensions" / "hif" / "battle_engine" / "settle.py",
        )
        for path in targets:
            src = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"[A-Za-z]:\\", src), f"hardcoded drive path in {path.name}")
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name == "maa" or alias.name.startswith("maa."), path.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod == "maa" or mod.startswith("maa."), path.name)

        # 独立子进程冷启动验证零 maa 导入，杜绝进程内 sys.modules 重载污染父包属性
        probe = (
            "import importlib, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "class _BlockMaa:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'maa' or name.startswith('maa.'):\n"
            "            raise ImportError(f'maa must not be imported: {name}')\n"
            "        return None\n"
            "sys.meta_path.insert(0, _BlockMaa())\n"
            "for m in ('extensions.hif.battle_vision', 'extensions.hif.battle_engine.settle', "
            "'extensions.hif.battle_engine.perception'):\n"
            "    importlib.import_module(m)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"cold-start zero-maa import failed:\n{proc.stderr}")


class ActionGateAndSettleTests(unittest.TestCase):
    def test_gate_a_cyan_banner_threshold_and_invalid_inputs(self):
        clean = _frame(70)
        self.assertFalse(bv.detect_extra_play_banner(clean))
        self.assertAlmostEqual(bv.measure_extra_play_banner_ratio(clean), 0.0)

        below = _frame(70)
        _paint_cyan_banner(below, fill_ratio=0.12)
        self.assertFalse(bv.detect_extra_play_banner(below))

        active = _frame(70)
        _paint_cyan_banner(active, fill_ratio=0.45)
        self.assertTrue(bv.detect_extra_play_banner(active))
        self.assertGreaterEqual(bv.measure_extra_play_banner_ratio(active), 0.25)

        self.assertFalse(bv.detect_extra_play_banner(None))
        self.assertFalse(bv.detect_extra_play_banner(np.zeros((100, 100, 3), dtype=np.uint8)))

    def test_gate_b_top_score_jump_vs_stable_and_3d_glare_rejection(self):
        f1 = _frame(70)
        _paint_top_score(f1, text="192167", x_offset=0)
        f1_same = f1.copy()
        jumping_same, iou_same, mad_same = bv.measure_top_score_stability(f1_same, f1)
        self.assertFalse(jumping_same)
        self.assertGreaterEqual(iou_same, 0.99)
        self.assertAlmostEqual(mad_same, 0.0, places=3)

        # 顶分跳变 + 位置扩展（带深描边白字）-> 命中门禁 B
        f2 = _frame(70)
        _paint_top_score(f2, text="333632", x_offset=28)
        jumping, iou, mad = bv.measure_top_score_stability(f2, f1)
        self.assertTrue(jumping, f"expected jump: iou={iou}, mad={mad}")
        self.assertLess(iou, bv.TOP_SCORE_JUMP_IOU_MAX)
        self.assertGreaterEqual(mad, bv.TOP_SCORE_JUMP_MAD_MIN)

        # 3D 舞台高光防误触 1：纯白闪屏覆盖顶分区 -> 拒绝误触发
        whiteout = _frame(70)
        x, y, w, h = bv.TOP_SCORE_ROI
        whiteout[y : y + h, x : x + w] = (248, 248, 248)
        self.assertFalse(bv.is_top_score_jumping(whiteout, f1))

        # 3D 舞台高光防误触 2：浅亮舞台底上的移动白光斑（无深描边/暗底板）-> 拒绝误触发
        glare1 = _frame((180, 185, 195))
        glare1[y + 4 : y + 30, x + 20 : x + 90] = (245, 245, 245)
        glare2 = _frame((180, 185, 195))
        glare2[y + 4 : y + 30, x + 140 : x + 210] = (245, 245, 245)
        self.assertFalse(bv.is_top_score_jumping(glare2, glare1))

        # probe_action_gates 汇总 A 与 B
        both = f2.copy()
        _paint_cyan_banner(both, fill_ratio=0.35)
        gates = probe_action_gates(both, f1)
        self.assertIsInstance(gates, ActionGateMetrics)
        self.assertTrue(gates.extra_play_banner)
        self.assertTrue(gates.score_jumping)

    def test_settle_controller_gate_a_cooldown_and_2500ms_hard_cap(self):
        cfg = SettleConfig(dynamic_min_settle_ms=200.0)
        ctrl = AdaptiveSettleController(cfg)
        clean_m = FastFrameMetrics(skip_visible=True, stage_mad=20.0, bar_mad=0.2, bar_iou=0.998, bar_mask_px=4000)

        # 1) 横幅展示期间持续拦截；横幅消失后 500ms 内仍处于尾帧冷却；冷却结束后顺利稳态放行
        d0 = ctrl.observe(clean_m, now_s=10.00, extra_play_banner=True)
        self.assertFalse(d0.settled)
        self.assertEqual(d0.reason, "extra_play_banner")

        for ts in (10.10, 10.20, 10.30, 10.40):
            d_cd = ctrl.observe(clean_m, now_s=ts, extra_play_banner=False)
            self.assertFalse(d_cd.settled)
            self.assertEqual(d_cd.reason, "extra_play_banner_cooldown")

        # 超过 500ms 冷却（10.55s 起），连续 100ms 活帧累计 >=200ms 干净放行
        d2 = ctrl.observe(clean_m, now_s=10.55, extra_play_banner=False)
        self.assertFalse(d2.settled)
        self.assertEqual(d2.reason, "settling")
        ctrl.observe(clean_m, now_s=10.65, extra_play_banner=False)
        ctrl.observe(clean_m, now_s=10.75, extra_play_banner=False)
        d3 = ctrl.observe(clean_m, now_s=10.85, extra_play_banner=False)
        self.assertTrue(d3.settled)

        # 2) 异形青蓝场景持续 >2.5s 时必须干净放行，绝不活锁
        ctrl2 = AdaptiveSettleController(cfg)
        t = 20.0
        for _ in range(25):
            dec = ctrl2.observe(clean_m, now_s=t, extra_play_banner=True)
            t += 0.10
        self.assertFalse(dec.settled)
        self.assertEqual(dec.reason, "extra_play_banner")
        # 超出 2.5s 上限后不再拦截，随后连续活帧顺利 settled
        for _ in range(5):
            dec_rel = ctrl2.observe(clean_m, now_s=t, extra_play_banner=True)
            t += 0.10
        self.assertTrue(dec_rel.settled)

    def test_settle_controller_gate_b_bounded_to_2500ms_post_play_window(self):
        cfg = SettleConfig(dynamic_min_settle_ms=200.0)
        ctrl = AdaptiveSettleController(cfg)
        no_skip = FastFrameMetrics(skip_visible=False, stage_mad=25.0, bar_mad=0.2, bar_iou=0.998, bar_mask_px=4000)
        clean_m = FastFrameMetrics(skip_visible=True, stage_mad=25.0, bar_mad=0.2, bar_iou=0.998, bar_mask_px=4000)

        # 1) 未武装（非出牌后等待，如开场/用饮后）：score_jumping 不拦截
        ctrl.reset_settle(arm_post_play_score_gate=False)
        for ts in (1.00, 1.10, 1.20, 1.30):
            d_unarmed = ctrl.observe(clean_m, now_s=ts, score_jumping=True)
        self.assertTrue(d_unarmed.settled)

        # 2) 武装（同回合刚出牌）：4s 动画期 skip_visible=False 不消耗 2.5s 预算；SKIP 回归后立即拦截，2.5s 到时干净放行
        ctrl2 = AdaptiveSettleController(cfg)
        ctrl2.reset_settle(arm_post_play_score_gate=True)
        for step in range(40):
            d_anim = ctrl2.observe(no_skip, now_s=10.0 + step * 0.1, score_jumping=False)
            self.assertFalse(d_anim.settled)
            self.assertEqual(d_anim.reason, "no_skip")
        self.assertEqual(ctrl2._post_play_score_gate_elapsed_ms, 0.0)

        # t=14.0 SKIP 回归并开始跳分：前 2.4s 持续拦截
        for step in range(25):
            d_mid = ctrl2.observe(clean_m, now_s=14.00 + step * 0.10, score_jumping=True)
            self.assertFalse(d_mid.settled)
            self.assertEqual(d_mid.reason, "score_jumping")

        # 超过 2.5s 窗（t=16.50 起）：自动解除门禁 B 并干净放行，绝不死等
        for step in range(5):
            d_release = ctrl2.observe(clean_m, now_s=16.50 + step * 0.10, score_jumping=True)
        self.assertTrue(d_release.settled)

    def test_wait_until_playable_wires_gate_a_and_b_into_adaptive_settle(self):
        action = _make_action("集中")
        clock = _FakeClock(50.0)
        f_banner = _frame(70)
        _paint_cyan_banner(f_banner, fill_ratio=0.35)
        f_score1 = _frame(70)
        _paint_top_score(f_score1, text="192167", x_offset=0)
        f_score2 = _frame(70)
        _paint_top_score(f_score2, text="333632", x_offset=28)
        # 帧序：横幅(t=50.0) -> 冷却期顶分稳定(t=50.1..50.5) -> 跳分(t=50.6) -> 稳态(t=50.7..)
        seq = [f_banner, f_score1, f_score1, f_score1, f_score1, f_score1, f_score2, f_score2, f_score2, f_score2, f_score2]
        idx = [0]
        seen_gates = []

        class _FakeEngine:
            def has_fast_probe_templates(self):
                return True

            def has_yolo_model(self):
                return False

            def fast_probe(self, _img, _prev):
                return FastFrameMetrics(skip_visible=True, stage_mad=25.0, bar_mad=0.2, bar_iou=0.998, bar_mask_px=4000)

            def probe_action_gates(self, img, prev):
                g = probe_action_gates(img, prev)
                seen_gates.append((g.extra_play_banner, g.score_jumping))
                return g

        action._battle_perception_engine = _FakeEngine()
        action._battle_perception_engine_base_dir = COMMON._norm_path(COMMON.BASE_DIR)
        action._battle_settle_controller = AdaptiveSettleController(SettleConfig(dynamic_min_settle_ms=180.0))
        action._hif_clock_now = clock.now
        def next_frame(_c):
            cur = seq[min(idx[0], len(seq) - 1)]
            idx[0] += 1
            return cur

        action._hif_screencap = next_frame
        action._wait_running = lambda _c, sec, **_k: (clock.advance(sec), True)[1]
        ctx = NS(tasker=NS(stopping=False), run_recognition=lambda *_a, **_k: NS(hit=True))

        ok = action._wait_until_playable(ctx, confirmation_count=3, after_card_play=True)
        self.assertTrue(ok)
        self.assertTrue(any(a for a, _ in seen_gates))
        self.assertTrue(any(b for _, b in seen_gates))
        # 至少经过了横幅+冷却+跳分+稳态，绝不会在首 2 帧提前放行
        self.assertGreaterEqual(len(seen_gates), 8)


class SelectCardSpeedAndRefreshFallbackTests(unittest.TestCase):
    def test_select_and_confirm_timing_constants_preserve_move_poll_interval(self):
        action = _make_action()
        self.assertEqual(action.HIF_CARD_SELECT_POST_CLICK_DELAY, 0.15)
        self.assertEqual(action.HIF_CARD_CONFIRM_POLL_INTERVAL, 0.10)
        # 严守移动页 0.2s 轮询契约不动
        self.assertEqual(action.CARD_HAND_POLL_INTERVAL, 0.2)

    def test_select_card_uses_015s_and_010s_with_2_frame_confirm_and_fast_retap_on_buff_refresh(self):
        box0 = [110, 884, 188, 250]
        box1 = [360, 884, 188, 250]
        f_before = _frame(75)
        _paint_hand_card(f_before, box0, seed=1, top_value_color=(240, 240, 240))
        _paint_hand_card(f_before, box1, seed=2, top_value_color=(240, 240, 240))

        # 模拟好印象/元気/全力/強気等非跳分 Buff 动画：顶部总分未动，但卡顶预览区数值刷新（颜色/数字变化）
        f_refreshed = f_before.copy()
        _paint_hand_card(f_refreshed, box0, seed=1, top_value_color=(45, 225, 245))
        _paint_hand_card(f_refreshed, box1, seed=2, top_value_color=(45, 225, 245))
        self.assertGreaterEqual(
            bv.measure_hand_card_top_mad(f_refreshed, f_before, [box0, box1]),
            bv.HAND_CARD_TOP_REFRESH_MAD,
        )

        # 场景 A：首点被 Buff 刷新动画吞掉 -> 等待期检测到卡顶刷新完成 + 连续2帧未选中 -> 提前重试（<1.2s 而非死等 3.0s！）
        action = _make_action("好印象")
        boxes = [(box0, 0.95), (box1, 0.95)]
        action._hif_bind_hand(boxes)
        clock = _FakeClock(100.0)
        clicks, sleeps = [], []
        # 帧序列：入口(f_before) -> 点击1后：未刷新 -> 刷新完成x4（耗时 0.15+0.10*4=0.55s 触发提前重试！）-> 点击2后 2 帧确认选中
        seq_after_c1 = [f_before, f_refreshed, f_refreshed, f_refreshed, f_refreshed]
        c1_idx = [0]

        def fake_cap(_ctx):
            if len(clicks) == 0:
                return f_before
            if len(clicks) == 1:
                idx = min(c1_idx[0], len(seq_after_c1) - 1)
                c1_idx[0] += 1
                return seq_after_c1[idx]
            return f_refreshed

        def fake_wait(_ctx, sec, **_kw):
            sleeps.append(sec)
            clock.advance(sec)
            return True

        action._hif_clock_now = clock.now
        action._hif_screencap = fake_cap
        action._hif_frame_boxes = lambda *_a: boxes
        action._hif_panel_top = lambda *_a: 520 if len(clicks) >= 2 else None
        action._hif_has_select = lambda _c, _img, b, **_k: (len(clicks) >= 2 and b == box0)
        action._wait_running = fake_wait
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_click=lambda x, y: clicks.append((x, y)) or NS(job_id=len(clicks), succeeded=True, wait=lambda: None),
                ),
            ),
            run_recognition=lambda node, *_a, **_k: NS(hit=(node == SKIP)),
        )

        res = action._hif_select_card(ctx, f_before, 0)
        self.assertIsNotNone(res)
        self.assertEqual(len(clicks), 2)
        self.assertEqual(sleeps[0], 0.15)
        self.assertIn(0.10, sleeps)
        # 提前重拍远小于 3.0s 完整死等
        self.assertLess(clock.now() - 100.0, 1.5)

        # 场景 B：无刷新动画的慢机场景 -> 绝不提前重试，仍保满 3.0s 等待时间
        action2 = _make_action("集中")
        action2._hif_bind_hand(boxes)
        clock2 = _FakeClock(200.0)
        clicks2 = []
        action2._hif_clock_now = clock2.now
        action2._hif_screencap = lambda _c: f_before
        action2._hif_frame_boxes = lambda *_a: boxes
        action2._hif_panel_top = lambda *_a: 520 if len(clicks2) >= 2 else None
        action2._hif_has_select = lambda _c, _img, b, **_k: (len(clicks2) >= 2 and b == box0)
        action2._wait_running = lambda _c, sec, **_k: (clock2.advance(sec), True)[1]
        ctx2 = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_click=lambda x, y: clicks2.append((x, y)) or NS(job_id=len(clicks2), succeeded=True, wait=lambda: None),
                ),
            ),
            run_recognition=lambda node, *_a, **_k: NS(hit=(node == SKIP)),
        )
        res2 = action2._hif_select_card(ctx2, f_before, 0)
        self.assertIsNotNone(res2)
        self.assertEqual(len(clicks2), 2)
        self.assertGreaterEqual(clock2.now() - 200.0, 3.0)


class OrangePlusAndUpgradeUnknownFixTests(unittest.TestCase):
    def test_orange_plus_badge_tightened_to_g130_min_px35(self):
        self.assertEqual(bv.PLUS_BADGE_MIN_PIXELS, 35)
        self.assertEqual(bv.PLUS_BADGE_MAX_G, 130)
        self.assertEqual(PRODUCE.ProduceHIF__ProduceCardsAuto.HIF_PLUS_BADGE_MIN_PIXELS, 35)
        self.assertEqual(PRODUCE.ProduceHIF__ProduceCardsAuto.HIF_PLUS_BADGE_MAX_G, 130)

        box = [18, 884, 188, 250]
        # 1) 真实橙红「+」（G=95<=130, 100px>=35）-> True
        pos = _frame(90)
        pos[1036:1046, 190:200] = (40, 95, 245)
        self.assertIs(bv.detect_orange_plus_badge(pos, box), True)
        self.assertIs(PRODUCE.ProduceHIF__ProduceCardsAuto._hif_card_orange_plus_badge(pos, box), True)

        # 2) SR 金橙框在有损帧漂移（G=140 > 130；含亮白铭牌）-> 0 像素命中 -> 亮铭牌但浅珊瑚/金橙保守保护
        drift_g = _frame(90)
        _paint_hand_card(drift_g, box)
        drift_g[1036:1046, 190:200] = (40, 140, 245)
        # G=140 <= 170 属浅珊瑚/降饱和橙红灰区，BT-P0-3 保守返回 None（绝不误报 True，也不在冲白漂移帧误写 False）
        self.assertIsNone(bv.detect_orange_plus_badge(drift_g, box))
        self.assertIsNone(PRODUCE.ProduceHIF__ProduceCardsAuto._hif_card_orange_plus_badge(drift_g, box))

        # 纯亮卡无任何橙红/浅珊瑚像素（仅 Active 金黄边框 B=45, G=195, R=245）-> 明确返回 False
        clean_active = _frame(90)
        _paint_hand_card(clean_active, box)
        clean_active[1036:1046, 190:200] = (45, 195, 245)
        self.assertIs(bv.detect_orange_plus_badge(clean_active, box), False)

        # 3) 零星橙红噪点（G=120<=130, 仅 24px < 35）-> 绝不误报 True
        noise_24 = _frame(90)
        noise_24[1036:1040, 190:196] = (40, 120, 245)  # 4*6 = 24px
        self.assertIsNone(bv.detect_orange_plus_badge(noise_24, box))
        self.assertIsNone(PRODUCE.ProduceHIF__ProduceCardsAuto._hif_card_orange_plus_badge(noise_24, box))

    def test_clipped_short_name_white_margin_and_rec_recheck(self):
        box_short = [20, 884, 188, 250]
        vis_right = 20 + 162  # 4 张叠牌间距 ~162px

        # 短名（居中 44px 宽，右侧留白 >40px）-> 命中白边判据
        f_short = _frame(70)
        _paint_hand_card(f_short, box_short, ink_w=44, ink_centered=True)
        self.assertTrue(bv.has_clipped_title_right_white_margin(f_short, box_short, vis_right))

        # 长名截断至右缘（无留白）-> 拒绝白边判据，保持保守 None
        f_long = _frame(70)
        _paint_hand_card(f_long, box_short, ink_w=172, ink_centered=False)
        self.assertFalse(bv.has_clipped_title_right_white_margin(f_long, box_short, vis_right))

        # 接入 _identify_by_name 图库命中分支：4 张叠牌短名条轻量 rec.onnx 判出 True/False 与临时支援蓝 `+`
        action = _make_action()
        action._hif_name_index = {"脚光": ["脚光+"], "思考の基本": ["思考の基本+"]}
        ctx = NS(run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]))

        def make_fake_engine(card_id, key, rec_text):
            class _Eng:
                _default_gallery = object()

                def match_card_art(self, *_a, **_k):
                    return {
                        "card_id": card_id,
                        "key": key,
                        "score": 0.96,
                        "source": "static_gallery",
                        "feature": None,
                        "flashing": False,
                        "partial_flash": False,
                        "name_p75": 240.0,
                    }

                def has_rec_model(self):
                    return True

                def recognize_title_crop(self, *_a, **_k):
                    return (rec_text, 0.96, 0.99)

            return _Eng()

        # 1) 4 张叠牌短名「脚光+」（无蓝+）-> upgraded=True
        action._battle_perception_engine = make_fake_engine(762, "脚光+", "脚光+")
        action._battle_perception_engine_base_dir = COMMON._norm_path(COMMON.BASE_DIR)
        with patch.object(bv, "detect_custom_badge", return_value=(False, 0), create=True), \
                patch.object(bv, "detect_extra_play_diamond", return_value=False, create=True):
            key = action._identify_by_name(ctx, f_short, box_short, label_right=vis_right + 2)
        self.assertEqual(key, "脚光+")
        self.assertIs(action._hif_last_upgraded, True)
        self.assertIs(action._hif_last_temp_support, False)

        # 2) 4 张叠牌短名「思考の基本」（无+无蓝）-> upgraded=False
        action._battle_perception_engine = make_fake_engine(667, "思考の基本+", "思考の基本")
        with patch.object(bv, "detect_custom_badge", return_value=(False, 0), create=True), \
                patch.object(bv, "detect_extra_play_diamond", return_value=False, create=True):
            key2 = action._identify_by_name(ctx, f_short, box_short, label_right=vis_right + 2)
        self.assertEqual(key2, "思考の基本+")
        self.assertIs(action._hif_last_upgraded, False)

        # 3) 4 张叠牌短名带蓝 `+` 临时支援「脚光+」-> upgraded=False, temp_support=True
        f_blue = _frame(70)
        _paint_hand_card(f_blue, box_short, ink_w=44, ink_centered=True, blue_plus=True)
        action._battle_perception_engine = make_fake_engine(762, "脚光+", "脚光+")
        with patch.object(bv, "detect_custom_badge", return_value=(False, 0), create=True), \
                patch.object(bv, "detect_extra_play_diamond", return_value=False, create=True):
            action._identify_by_name(ctx, f_blue, box_short, label_right=vis_right + 2)
        self.assertIs(action._hif_last_upgraded, False)
        self.assertIs(action._hif_last_temp_support, True)

        # 4) BattlePerceptionEngine.full_perceive 端到端对 4 张叠牌短名条同样补判强化态
        clear_task_live_gallery()
        try:
            box_right = [182, 884, 188, 250]
            f_pair = f_short.copy()
            _paint_hand_card(f_pair, box_right, seed=22, ink_w=44, ink_centered=True)

            class _Yolo2:
                def detect(self, _img):
                    return [
                        {"label": "cards", "box": list(box_short), "score": 0.95, "class_id": 0},
                        {"label": "cards", "box": list(box_right), "score": 0.95, "class_id": 0},
                    ]

            class _Rec2:
                def decode_batch(self, crops):
                    return [("思考の基本", 0.98, 0.99) for _ in crops]

            class _Hud2:
                def read_hud(self, *_a, **_k):
                    return HudState()

            eng = BattlePerceptionEngine(base_dir=ROOT, yolo_detector=_Yolo2(), rec_decoder=_Rec2(), hud_reader=_Hud2())
            gal = get_task_live_gallery(task_id="short_ocr_v2", base_dir=ROOT, load_static=False)
            gal.id_to_name = {667: "思考の基本+", 762: "脚光+"}
            gal.name_to_id = {v: k for k, v in gal.id_to_name.items()}
            # 预先将左槽特征录入活卡库使图库先命中
            from extensions.hif.battle_engine.gallery import extract_safe_art_feature
            feat_l = extract_safe_art_feature(f_pair, box_short)
            gal.observe_for_enrollment(card_id=667, feature=feat_l, source="grid", min_char_prob=0.99, mean_char_prob=0.99)
            st = eng.full_perceive(f_pair, task_id="short_ocr_v2", base_dir=ROOT, read_hud=False)
            self.assertTrue(st.cards[0].clipped)
            self.assertEqual(st.cards[0].card_id, 667)
            self.assertIs(st.cards[0].upgraded, False)
        finally:
            clear_task_live_gallery()

    def test_in_battle_upgrade_memory_conflict_invalidation_and_confirm_hand_debug_log(self):
        action = _make_action()
        logs = []
        action._hif_log_changed = lambda slot, msg, **kw: logs.append((slot, msg))

        # 1) 首次未遮挡确认「思考の基本」未强化(False)与「脚光+」已强化(True)
        hand1 = [
            {"box": [40, 884, 188, 250], "key": "思考の基本+", "conf": 0.95, "upgraded": False, "customized": False, "custom_count": None},
            {"box": [300, 884, 188, 250], "key": "脚光+", "conf": 0.95, "upgraded": True, "customized": False, "custom_count": None},
        ]
        self.assertEqual(action._confirm_card_hand(hand1), "wait")
        self.assertEqual(action._confirm_card_hand(hand1), "stable")
        # HIF手牌 debug 日志补传真实 upgraded：思考の基本 不再带伪 '+'
        hand_msgs = [m for s, m in logs if s == "hand"]
        self.assertTrue(hand_msgs)
        self.assertIn("'思考の基本'", hand_msgs[-1])
        self.assertIn("'脚光+'", hand_msgs[-1])
        self.assertNotIn("'思考の基本+'", hand_msgs[-1])

        # 2) 下回合 4/5 张叠牌遮挡（upgraded=None）自动由局内记忆回填
        hand2 = [
            {"box": [20, 884, 188, 250], "key": "思考の基本+", "conf": 0.95, "upgraded": None, "customized": False, "custom_count": None},
            {"box": [185, 884, 188, 250], "key": "脚光+", "conf": 0.95, "upgraded": None, "customized": False, "custom_count": None},
        ]
        self.assertEqual(action._confirm_card_hand(hand2), "wait")
        self.assertEqual(action._confirm_card_hand(hand2), "stable")
        self.assertIs(hand2[0]["upgraded"], False)
        self.assertIs(hand2[1]["upgraded"], True)

        # 3) 遇同卡名冲突版本（既有未强化又有强化版 思考の基本）-> 自动失效标 mixed 保持保守 None
        hand_conflict = [
            {"box": [20, 884, 188, 250], "key": "思考の基本+", "conf": 0.95, "upgraded": None, "customized": False, "custom_count": None},
            {"box": [510, 884, 188, 250], "key": "思考の基本+", "conf": 0.95, "upgraded": True, "customized": False, "custom_count": None},
        ]
        self.assertEqual(action._confirm_card_hand(hand_conflict), "wait")
        self.assertEqual(action._confirm_card_hand(hand_conflict), "stable")
        self.assertIsNone(hand_conflict[0]["upgraded"])
        self.assertIsNone(action._lookup_battle_upgrade_memory("思考の基本+"))

        # 4) 临时支援不污染局内永久强化记忆
        action._record_battle_upgrade_memory("衝動+", True, temp_support=True)
        self.assertIsNone(action._lookup_battle_upgrade_memory("衝動+"))

        # 5) 切入新场战斗时（_reset_battle_upgrade_memory）清空旧记忆
        action._reset_battle_upgrade_memory()
        self.assertIsNone(action._lookup_battle_upgrade_memory("脚光+"))


class SelectMoveCardsEarlyStopTests(unittest.TestCase):
    def _run_move(self, cells, *, targets, custom_map=None, discard_prompt=False, ordered=True):
        action = _make_action("集中")
        clicks, tasks = [], []
        frame = _frame(80)
        tasker = NS(
            stopping=False,
            controller=NS(
                post_click=lambda x, y: clicks.append((x, y)) or NS(job_id=len(clicks), succeeded=True, wait=lambda: None),
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
            ),
        )

        def reco(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionScore" and discard_prompt:
                cfg = (pipeline_override or {}).get(node, {})
                if "捨" in str(cfg.get("expected", "")):
                    return NS(hit=True, filtered_results=[NS(text="捨札に送るスキルカードを選択", box=[100, 390, 300, 30])])
            return NS(hit=False, filtered_results=[])

        ctx = NS(tasker=tasker, run_recognition=reco, run_task=tasks.append)
        action._move_has_panel = lambda _img: True
        action._move_scroll = lambda _c, _d: 0
        action._move_cell_empty = lambda _c, pos: pos not in cells
        action._read_move_title_stable = lambda _c: (
            setattr(action, "_move_last_title_image", frame) or cells.get(clicks[-1], "眠気")
        )
        action._wait_for_move_enabled = lambda _c: True
        action._submit_move = lambda _c, _l: tasks.append(MOVE) or True

        def fake_badge(_img, cell_box, *, card_kind="hand", yolo_label=None):
            cx = cell_box[0] + cell_box[2] // 2
            cy = cell_box[1] + cell_box[3] // 2
            return (custom_map or {}).get((cx, cy), (False, None))

        with patch.object(bv, "detect_custom_badge", side_effect=fake_badge, create=True), \
                patch.object(COMMON, "wait_running", return_value=True, create=True):
            ok = action._select_move_cards(ctx, frame, targets, ordered, "HIF组合选卡")
        return ok, clicks, action

    def test_unique_single_copy_and_non_upgradable_lr_early_stop(self):
        p0, p1, p2, p3 = (139, 569), (286, 569), (433, 569), (580, 569)

        # 1) unique=True 单副本卡（脚光+）未定制时命即早停，不再白扫后续 3 格
        ok, clicks, _ = self._run_move(
            {p0: "脚光+", p1: "思考の基本", p2: "パフォーマンスの基本", p3: "眠気"},
            targets=["脚光+"],
            custom_map={p0: (False, None)},
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [p0])

        # 2) 28 张不可强化 LR 卡（最高傑作）视为已最优，命中即早停
        ok_lr, clicks_lr, _ = self._run_move(
            {p0: "最高傑作", p1: "思考の基本", p2: "パフォーマンスの基本"},
            targets=["最高傑作"],
            custom_map={p0: (False, None)},
        )
        self.assertTrue(ok_lr)
        self.assertEqual(clicks_lr, [p0])

        # 3) 可强化不可定制普通卡（思考の基本, limit=0）：未强化不早停，继续扫到 思考の基本+ 并择优
        ok_up, clicks_up, act_up = self._run_move(
            {p0: "思考の基本", p1: "パフォーマンスの基本", p2: "思考の基本+", p3: "眠気"},
            targets=["思考の基本+"],
            custom_map={p0: (False, None), p2: (False, None)},
        )
        self.assertTrue(ok_up)
        # 扫 p0(未强化不早停) -> p1 -> p2(强化版最优早停，不扫 p3！)
        self.assertEqual(clicks_up, [p0, p1, p2])
        # 同时卡组扫描发现了 思考の基本 与 思考の基本+ 两个版本 -> 自动标 mixed 保持保守
        self.assertIsNone(act_up._lookup_battle_upgrade_memory("思考の基本+"))

        # 4) 弃牌弹窗：可强化卡 思考の基本+ 不早停，继续扫并优先弃未强化版 思考の基本
        ok_dis, clicks_dis, _ = self._run_move(
            {p0: "思考の基本+", p1: "思考の基本", p2: "眠気"},
            targets=["思考の基本+"],
            custom_map={p0: (False, None), p1: (False, None)},
            discard_prompt=True,
        )
        self.assertTrue(ok_dis)
        self.assertEqual(clicks_dis, [p0, p1])


if __name__ == "__main__":
    unittest.main()
