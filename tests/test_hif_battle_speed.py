"""P0-C（战斗出牌提速）与 P0-D（战斗末回合 15s 等待早退）专项回归单测。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from extensions.hif import battle_vision as bv

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
PRODUCE = _MODS["produce"]

# 隔离仓库公共默认策略，避免依赖本机私有 config/hif/strategy_v2.json。
COMMON.STRATEGY_V2_CONFIG_PATH = str(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json")


class _FakeClock:
    def __init__(self, start: float = 0.0):
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += float(dt)
        return self.t


def _blank_frame(fill: int = 40) -> np.ndarray:
    return np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), fill, dtype=np.uint8)


def _det(label: str, box: list[int], score: float = 0.95) -> NS:
    return NS(label=label, box=list(box), score=score)


def _draw_detail_panel(img: np.ndarray, *, top_y: int = 380, bottom_y: int = 820) -> None:
    left = 90
    right = left + 542
    gray = (205, 205, 205)
    white = (252, 252, 252)
    img[top_y:bottom_y, left:right] = white
    img[top_y : top_y + 2, left:right] = gray
    img[top_y:bottom_y, left + 1 : left + 5] = gray
    img[top_y:bottom_y, left + 534 : left + 538] = gray
    img[top_y + 20 : top_y + 38, left + 70 : left + 190] = (30, 30, 30)


def _draw_select_badge(img: np.ndarray, box: list[int]) -> None:
    cx = int(box[0] + box[2] / 2)
    x0, x1 = max(0, cx - 36), min(img.shape[1], cx + 36)
    img[1116:1148, x0:x1] = (40, 150, 245)
    if x1 - x0 >= 30:
        img[1126:1138, x0 + 12 : x1 - 12 : 3] = (248, 248, 248)


def _draw_strip_glyphs(img: np.ndarray, roi: list[int], pattern: str) -> None:
    x, y, w, h = roi
    img[y : y + h, x : x + w] = 235
    ix, iy, iw, ih = bv.title_inner_roi(roi)
    if pattern == "alpha":
        for col in range(6, iw - 10, 10):
            img[iy + 4 : iy + ih - 4, ix + col : ix + col + 3] = 30
    else:
        for row in range(4, ih - 4, 6):
            img[iy + row : iy + row + 2, ix + 8 : ix + iw - 8] = 30


def _make_action(clock: _FakeClock | None = None):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._hif_debug_enabled = False
    action._is_drink_detail_open = lambda *_a: False
    action._handle_move_cards = lambda *_a: False
    if clock is not None:
        action._hif_recovery = NS(now=clock.now)
    return action


def _make_ctx(screencap_fn, reco_fn, clicks: list[tuple[int, int]] | None = None):
    click_log = clicks if clicks is not None else []

    def post_click(x: int, y: int):
        click_log.append((x, y))
        return NS(job_id=len(click_log), succeeded=True, wait=lambda: None)

    controller = NS(
        post_click=post_click,
        post_screencap=lambda: NS(wait=lambda: NS(get=screencap_fn)),
    )
    return NS(
        tasker=NS(stopping=False, controller=controller),
        run_recognition=reco_fn,
        get_node_data=lambda _name: None,
    )


class BattlePlaySpeedTest(unittest.TestCase):
    """P0-C：去 1.0s 硬编码等待、同帧快照复用与 lambda 桩兼容性回归。"""

    def test_run_battle_removes_preplay_1s_sleep_and_respects_stopping(self):
        box0 = [100, 885, 188, 248]
        frame = _blank_frame(80)

        for stop_on_decide in (False, True):
            with self.subTest(stop_on_decide=stop_on_decide):
                action = _make_action()
                action._load_config = lambda *_a: None
                action._load_hif_battle_drink_policy = lambda: None
                action._load_hif_sequences = lambda: None
                action._wait_until_playable = lambda *_a, **_k: True
                action._load_hif_battle_skip = lambda *_a: False
                action._is_battle_end = lambda *_a, **_k: False
                action._read_turn_count = lambda *_a: 5
                action._process_battle_drink_timing = lambda *_a, **_k: False
                action._identify_card_cached = lambda *_a: ("脚光+", 0.0)
                action._detect_battle_number = lambda *_a, **_k: (setattr(action, "_last_turn_count", 5) or 1)

                waits_before_play: list[float] = []
                played_boxes: list[list[int]] = []

                def reco(node, _img, **_k):
                    if node == "ProduceHIF__ProduceRecognitionCards":
                        return NS(hit=True, all_results=[_det("cards", box0)])
                    if node == "ProduceHIF__ProduceRecognitionSkipRound":
                        return NS(hit=True)
                    return NS(hit=False, all_results=[])

                ctx = _make_ctx(lambda: frame, reco)

                def fake_decide(_c, _cards):
                    waits_before_play.clear()
                    if stop_on_decide:
                        ctx.tasker.stopping = True
                    return {"type": "play", "box": box0, "key": "脚光+"}

                def fake_play(_c, box):
                    played_boxes.append(list(box))
                    ctx.tasker.stopping = True
                    return True

                action._decide = fake_decide
                action._play_a_card = fake_play

                def track_wait(_c, seconds, **_k):
                    waits_before_play.append(float(seconds))
                    return not ctx.tasker.stopping

                with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame), \
                        patch.object(COMMON, "get_task_battle_session", return_value=None), \
                        patch.object(COMMON, "wait_running", side_effect=track_wait, create=True):
                    self.assertTrue(action._run_battle(ctx, NS(node_name="ProduceHIF__ProduceCardsAuto")))

                self.assertNotIn(1.0, waits_before_play)
                if stop_on_decide:
                    self.assertEqual(played_boxes, [])
                else:
                    self.assertEqual(played_boxes, [box0])

    def test_play_hif_card_reuses_same_frame_snapshots_and_skips_redundant_yolo_and_panel_roi(self):
        clock = _FakeClock()
        action = _make_action(clock)
        action._wait_until_playable = lambda *_a, **_k: True

        box0 = [40, 885, 188, 248]
        box1 = [260, 885, 188, 248]
        box1_raised = [260, 856, 188, 248]
        box2 = [480, 885, 188, 248]
        action._hif_bind_hand([(box0, 0.95), (box1, 0.95), (box2, 0.95)])

        pre_frame = _blank_frame(100)
        for box, pat in ((box0, "alpha"), (box1, "beta"), (box2, "alpha")):
            _draw_strip_glyphs(pre_frame, bv.title_strip_roi(box), pat)
        selected_frame = pre_frame.copy()
        _draw_detail_panel(selected_frame)
        _draw_select_badge(selected_frame, box1_raised)
        played_frame = _blank_frame(50)

        clicks: list[tuple[int, int]] = []
        stage = {"name": "pre_select"}
        screencap_events: list[tuple[str, str]] = []
        yolo_events: list[tuple[str, str]] = []
        skip_events: list[tuple[str, str]] = []
        panel_roi_events: list[tuple[str, str]] = []
        verify_calls: list[int] = []
        selected_index_calls: list[int] = []

        def frame_tag(img) -> str:
            if img is pre_frame:
                return "pre"
            if img is selected_frame:
                return "selected"
            if img is played_frame:
                return "played"
            return "copy"

        def screencap():
            if len(clicks) == 0:
                img = pre_frame
            elif len(clicks) == 1:
                img = selected_frame
            else:
                img = played_frame
            screencap_events.append((stage["name"], frame_tag(img)))
            return img

        def reco(node, img, pipeline_override=None):
            tag = frame_tag(img)
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                skip_events.append((stage["name"], tag))
                return NS(hit=(img is not played_frame))
            if node == "ProduceHIF__ProduceRecognitionCards":
                yolo_events.append((stage["name"], tag))
                if img is pre_frame:
                    return NS(hit=True, all_results=[_det("cards", box0), _det("cards", box1), _det("cards", box2)])
                if img is selected_frame:
                    return NS(hit=True, all_results=[_det("cards", box0), _det("cards", box1_raised), _det("cards", box2)])
                return NS(hit=True, all_results=[])
            return NS(hit=False, filtered_results=[], all_results=[])

        ctx = _make_ctx(screencap, reco, clicks)
        orig_post_click = ctx.tasker.controller.post_click

        def tracked_click(x: int, y: int):
            if len(clicks) == 1:
                stage["name"] = "after_commit_click"
            return orig_post_click(x, y)

        ctx.tasker.controller.post_click = tracked_click

        orig_verify = action._hif_verify_play_target
        orig_sel_idx = action._hif_selected_index
        orig_select_card = action._hif_select_card
        orig_panel_roi = bv.panel_title_roi

        def spy_verify(*args, **kwargs):
            verify_calls.append(args[3])
            return orig_verify(*args, **kwargs)

        def spy_sel_idx(*args, **kwargs):
            selected_index_calls.append(len(args[2]))
            return orig_sel_idx(*args, **kwargs)

        def spy_select_card(*args):
            stage["name"] = "in_select"
            try:
                return orig_select_card(*args)
            finally:
                stage["name"] = "after_select_before_commit"

        def spy_panel_roi(img):
            panel_roi_events.append((stage["name"], frame_tag(img)))
            return orig_panel_roi(img)

        action._hif_verify_play_target = spy_verify
        action._hif_selected_index = spy_sel_idx
        action._hif_select_card = spy_select_card

        with patch.object(bv, "panel_title_roi", side_effect=spy_panel_roi), \
                patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: screencap()), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            self.assertTrue(action._play_hif_card(ctx, box1))

        # 精确去重验证：
        # 1) _hif_select_card 入口跳过对 pre 帧的重复截屏与重复 YOLO；
        # 2) _hif_select_card 返回后至确认出牌点击前，跳过对同帧的重复 YOLO 与重复 panel_title_roi。
        self.assertEqual(
            screencap_events,
            [
                ("pre_select", "pre"),
                ("in_select", "selected"),
                ("in_select", "selected"),
                ("after_commit_click", "played"),
                ("after_commit_click", "played"),
            ],
        )
        self.assertEqual(
            yolo_events,
            [
                ("pre_select", "pre"),
                ("in_select", "selected"),
                ("in_select", "selected"),
            ],
        )
        self.assertEqual([ev for ev in panel_roi_events if ev[0] == "after_select_before_commit"], [])
        self.assertEqual(
            [ev for ev in panel_roi_events if ev[0] == "in_select"],
            [("in_select", "pre"), ("in_select", "selected"), ("in_select", "selected")],
        )
        # 保留两道核心安全护栏：出牌前 _hif_verify_play_target 与选中前 SkipRound + _hif_selected_index。
        self.assertEqual(verify_calls, [1])
        self.assertEqual(selected_index_calls, [3])
        self.assertEqual(skip_events[0], ("in_select", "pre"))
        self.assertEqual(len(clicks), 2)
        self.assertIsNone(action._hif_select_prefetched)
        self.assertIsNone(action._hif_last_selected_snapshot)

    def test_select_card_rejects_mismatched_prefetch_and_works_without_prefetch(self):
        clock = _FakeClock()
        action = _make_action(clock)
        box0 = [100, 885, 188, 248]
        box0_raised = [100, 856, 188, 248]
        action._hif_bind_hand([(box0, 0.95)])

        stale_img = _blank_frame(20)
        fresh_img = _blank_frame(100)
        selected_img = fresh_img.copy()
        _draw_detail_panel(selected_img)
        _draw_select_badge(selected_img, box0_raised)

        clicks: list[tuple[int, int]] = []
        caps: list[str] = []
        yolos: list[str] = []

        def screencap():
            img = fresh_img if not clicks else selected_img
            caps.append("fresh" if img is fresh_img else "selected")
            return img

        def reco(node, img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=True)
            if node == "ProduceHIF__ProduceRecognitionCards":
                yolos.append("fresh" if img is fresh_img else "selected")
                cur = box0 if img is fresh_img else box0_raised
                return NS(hit=True, all_results=[_det("cards", cur)])
            return NS(hit=False, filtered_results=[], all_results=[])

        ctx = _make_ctx(screencap, reco, clicks)
        # 注入不匹配的 prefetched（stale_img is not fresh_img），必须忽略并重新抓帧+YOLO。
        action._hif_select_prefetched = (stale_img, [(box0, 0.95)], [])
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: screencap()), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            result = action._hif_select_card(ctx, fresh_img, 0)

        self.assertIs(result, selected_img)
        self.assertEqual(caps, ["fresh", "selected", "selected"])
        self.assertEqual(yolos, ["fresh", "selected", "selected"])
        self.assertIsNone(action._hif_select_prefetched)

    def test_play_hif_card_preserves_positional_lambda_select_stub_and_cleans_up_on_error(self):
        clock = _FakeClock()
        box0 = [100, 885, 188, 248]
        box0_raised = [100, 856, 188, 248]
        pre_frame = _blank_frame(90)
        selected_frame = pre_frame.copy()
        _draw_detail_panel(selected_frame)
        _draw_select_badge(selected_frame, box0_raised)
        played_frame = _blank_frame(30)

        # 1) 严格仅收 3 个位置参数的 lambda 桩：不报 TypeError，自动回退重算 boxes/panel，并清零实例属性。
        action = _make_action(clock)
        action._wait_until_playable = lambda *_a, **_k: True
        action._hif_bind_hand([(box0, 0.95)])
        clicks: list[tuple[int, int]] = []
        yolo_calls = []
        phase = {"selected": False}

        def screencap():
            if not phase["selected"]:
                return pre_frame
            return played_frame if clicks else selected_frame

        def reco(node, img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=(img is not played_frame))
            if node == "ProduceHIF__ProduceRecognitionCards":
                yolo_calls.append(img)
                cur = box0_raised if img is selected_frame else box0
                return NS(hit=True, all_results=[_det("cards", cur)])
            return NS(hit=False, filtered_results=[], all_results=[])

        ctx = _make_ctx(screencap, reco, clicks)
        action._hif_select_card = lambda _c, _img, idx: (
            phase.__setitem__("selected", True)
            or setattr(action, "_hif_selection_index", idx)
            or selected_frame
        )

        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: screencap()), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            self.assertTrue(action._play_hif_card(ctx, box0))

        self.assertEqual(len(clicks), 1)
        # lambda 桩未写 _hif_last_selected_snapshot，故 _play_hif_card 自动回退执行 selected_frame 的 YOLO。
        self.assertEqual(len(yolo_calls), 2)
        self.assertIs(yolo_calls[1], selected_frame)
        self.assertIsNone(action._hif_select_prefetched)
        self.assertIsNone(action._hif_last_selected_snapshot)

        # 2) _hif_select_card 抛异常时 try...finally 必须清理暂存快照，防止跨次污染。
        err_action = _make_action(clock)
        err_action._hif_bind_hand([(box0, 0.95)])
        err_ctx = _make_ctx(lambda: pre_frame, reco)

        def boom(_c, _img, _idx):
            err_action._hif_last_selected_snapshot = (selected_frame, [(box0_raised, 0.95)], True)
            raise RuntimeError("injected")

        err_action._hif_select_card = boom
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: pre_frame):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                err_action._play_hif_card(err_ctx, box0)
        self.assertIsNone(err_action._hif_select_prefetched)
        self.assertIsNone(err_action._hif_last_selected_snapshot)

    def test_patched_panel_top_does_not_misreport_title_panel_on_blank_bgr_frame(self):
        clock = _FakeClock()
        action = _make_action(clock)
        action._wait_until_playable = lambda *_a, **_k: True
        box0 = [100, 856, 188, 248]
        action._hif_bind_hand([(box0, 0.95)])
        blank = _blank_frame(90)  # 无详情白板，bv.panel_title_roi(blank) 为 None

        clicks: list[tuple[int, int]] = []
        ctx = _make_ctx(
            lambda: blank,
            lambda node, *_a, **_k: (
                NS(hit=True, all_results=[_det("cards", box0)])
                if node == "ProduceHIF__ProduceRecognitionCards"
                else NS(hit=(node == "ProduceHIF__ProduceRecognitionSkipRound" and len(clicks) < 2))
            ),
            clicks,
        )
        # 桩 _hif_panel_top 返回 584，并令首击后仍保持选中，验证重试门禁不被错误 selected_has_panel=True 误伤。
        action._hif_selected_index = lambda *_a, **_k: 0
        action._hif_panel_top = lambda *_a: 584 if len(clicks) < 2 else None
        action._hif_has_select = lambda *_a: len(clicks) < 2

        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: blank), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            self.assertTrue(action._play_hif_card(ctx, box0))
        self.assertEqual(len(clicks), 2)


class WaitUntilPlayableEarlyExitTest(unittest.TestCase):
    """P0-D：_wait_until_playable 末回合 HUD 消失 3 帧早退及零误退守卫。"""

    def _run_wait(
        self,
        action,
        frame_seq,
        reco_fn,
        *,
        confirmation_count: int = 3,
        retry_fn=None,
        move_fn=None,
    ):
        clock = _FakeClock(100.0)
        clicks: list[tuple[int, int]] = []
        idx = {"n": -1}

        def screencap():
            idx["n"] += 1
            return frame_seq[min(idx["n"], len(frame_seq) - 1)]

        ctx = _make_ctx(screencap, reco_fn, clicks)
        action._handle_move_cards = move_fn if move_fn is not None else (lambda *_a: False)
        raw_retry = retry_fn if retry_fn is not None else (lambda *_a: False)
        wall = _FakeClock(500.0)

        def retry_impl(c, img):
            if raw_retry(c, img):
                wall.advance(1.0)
                return True
            return False

        with patch.object(PRODUCE._hif_recovery, "now", clock.now), \
                patch.object(COMMON.time, "monotonic", wall.now), \
                patch.object(COMMON, "_hif_retry_network", side_effect=retry_impl), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            result = action._wait_until_playable(ctx, confirmation_count=confirmation_count)
        return result, idx["n"] + 1, clock.now() - 100.0, clicks

    def test_final_turn_without_extra_exits_after_3_consecutive_hud_misses(self):
        action = _make_action()
        action._last_turn_count = 1
        action._extra_turn_read_confirmed = True
        action._pending_extra_turns = 0
        action._extra_rollover_reserve = None

        hud_calls: list[tuple[str, list[int]]] = []
        # 帧 1-2 缺失，帧 3 HUD 短暂重现清零，帧 4-6 连续 3 帧缺失 → 第 6 帧立即早退（elapsed=5*SKIP_FAIL_SLEEP << 15s）。
        frames = ["miss", "miss", "hud", "miss", "miss", "miss", "miss"]

        def reco(node, img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionScore":
                cfg = (pipeline_override or {}).get(node, {})
                hud_calls.append((cfg.get("expected"), list(cfg.get("roi", []))))
                return NS(hit=(img == "hud"))
            return NS(hit=False, best_result=None)

        result, count, elapsed, clicks = self._run_wait(action, frames, reco)
        self.assertFalse(result)
        self.assertEqual(count, 6)
        self.assertLess(elapsed, action.TIME_OUT)
        self.assertAlmostEqual(elapsed, 5 * action.SKIP_FAIL_SLEEP, places=6)
        self.assertEqual(clicks, [])
        self.assertEqual(hud_calls, [("残りターン", [0, 0, 150, 45])] * 6)

    def test_final_turn_with_unconfirmed_or_pending_extra_turn_never_early_exits(self):
        cases = (
            ("unconfirmed", False, 0, None),
            ("pending_extra", True, 1, None),
            ("rollover_reserve", True, 0, 2),
            ("pending_none", True, None, None),
        )
        for name, confirmed, pending, reserve in cases:
            with self.subTest(case=name):
                action = _make_action()
                action._last_turn_count = 1
                action._extra_turn_read_confirmed = confirmed
                action._pending_extra_turns = pending
                action._extra_rollover_reserve = reserve

                hud_ocr_calls = []

                def reco(node, _img, pipeline_override=None):
                    if node == "ProduceHIF__ProduceRecognitionScore":
                        hud_ocr_calls.append(pipeline_override)
                    return NS(hit=False, best_result=None)

                result, _count, elapsed, clicks = self._run_wait(action, ["miss"], reco)
                self.assertFalse(result)
                self.assertGreaterEqual(elapsed, action.TIME_OUT)
                self.assertEqual(hud_ocr_calls, [])
                self.assertEqual(clicks, [])

    def test_non_final_turn_never_early_exits(self):
        for turn in (None, 2, 9, 12):
            with self.subTest(turn=turn):
                action = _make_action()
                action._last_turn_count = turn
                action._extra_turn_read_confirmed = True
                action._pending_extra_turns = 0
                action._extra_rollover_reserve = None

                hud_ocr_calls = []

                def reco(node, _img, pipeline_override=None):
                    if node == "ProduceHIF__ProduceRecognitionScore":
                        hud_ocr_calls.append(pipeline_override)
                    return NS(hit=False, best_result=None)

                result, _count, elapsed, _clicks = self._run_wait(action, ["miss"], reco)
                self.assertFalse(result)
                self.assertGreaterEqual(elapsed, action.TIME_OUT)
                self.assertEqual(hud_ocr_calls, [])

    def test_skip_network_retry_move_cards_and_battle_end_reset_hud_missing_counter(self):
        # 1) 2 帧 HUD 缺失后 SKIP 恢复连续 3 帧 → 清零计数并正常返回 True，不误退。
        action_ok = _make_action()
        action_ok._last_turn_count = 1
        action_ok._extra_turn_read_confirmed = True
        action_ok._pending_extra_turns = 0
        action_ok._extra_rollover_reserve = None

        def reco_skip(node, img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=(img == "skip"))
            return NS(hit=False, best_result=None)

        res_ok, cnt_ok, _elapsed_ok, _ = self._run_wait(
            action_ok, ["miss", "miss", "skip", "skip", "skip"], reco_skip, confirmation_count=3,
        )
        self.assertTrue(res_ok)
        self.assertEqual(cnt_ok, 5)

        # 2) 2 帧 HUD 缺失后插入单帧 SKIP / 网络重试 / 移卡 / 单帧 BattleEnd，均清零计数，须再连续 3 帧缺失才早退。
        interrupt_cases = (
            ("single_skip", ["miss", "miss", "skip", "miss", "miss", "miss"], 6),
            ("network_retry", ["miss", "miss", "net", "miss", "miss", "miss"], 6),
            ("move_cards", ["miss", "miss", "move", "miss", "miss", "miss"], 6),
            ("single_battle_end", ["miss", "miss", "end1", "miss", "miss", "miss"], 6),
        )
        for label, frames, expected_frames in interrupt_cases:
            with self.subTest(interrupt=label):
                action = _make_action()
                action._last_turn_count = 1
                action._extra_turn_read_confirmed = True
                action._pending_extra_turns = 0
                action._extra_rollover_reserve = None

                def reco(node, img, pipeline_override=None):
                    if node == "ProduceHIF__ProduceRecognitionSkipRound":
                        return NS(hit=(img == "skip"))
                    if node == "ProduceHIF__ProduceRecognitionBattleEnd":
                        return NS(hit=(img == "end1"), best_result=None)
                    return NS(hit=False, best_result=None)

                result, count, elapsed, _ = self._run_wait(
                    action,
                    frames,
                    reco,
                    confirmation_count=3,
                    retry_fn=lambda _c, img: img == "net",
                    move_fn=lambda _c, img: img == "move",
                )
                self.assertFalse(result)
                self.assertEqual(count, expected_frames)
                self.assertLess(elapsed, action.TIME_OUT)


if __name__ == "__main__":
    unittest.main()
