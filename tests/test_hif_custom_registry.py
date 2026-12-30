"""局内定制注册表隔离、合并去重、被动采集、复制优先与跨局清理测试。"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import battle_vision, strategy_v2
from tests.test_hif_behavior import (
    COMMON,
    MODULES,
    PRODUCE,
    _ABSENT_V2_PATH,
    _Context,
    hif_patch,
)

DECK = MODULES["deck"]
SHOP = MODULES["shop"]
ENTRY = MODULES["entry_recovery"]
SCHEDULE = MODULES["schedule"]

SWAP_CLS = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
EXCHANGE_CLS = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto
DELETE_CLS = PRODUCE.ProduceHIF__ProduceHIFCardDeleteAuto
COPY_CLS = PRODUCE.ProduceHIF__ProduceHIFCardCopyAuto
CUSTOM_CLS = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto
LOOP_RESET_CLS = PRODUCE.ProduceHIF__ProduceLoopResetAuto
LESSON_CLS = PRODUCE.ProduceHIF__ProduceHIFLessonAuto


def _frame(fill: int = 40) -> np.ndarray:
    return np.full((1280, 720, 3), fill, dtype=np.uint8)


def _make_controller(frame, clicks: list):
    return NS(
        post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
        post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
    )


class TaskCustomRegistryCommonTest(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()

    def test_scope_isolation_deep_copy_and_validation(self):
        self.assertEqual(COMMON.get_task_custom_registry(), {})
        COMMON.record_task_card_custom(752, custom_count=2, source="memory")
        COMMON.mark_task_card_uncustomized_possible(752)
        self.assertEqual(COMMON.get_task_custom_registry(), {})

        for bad_cid in (0, -5, True, False, None, "752"):
            COMMON.record_task_card_custom(bad_cid, custom_count=1, source="memory", task_id=101)
            COMMON.mark_task_card_uncustomized_possible(bad_cid, task_id=101)
        COMMON.record_task_card_custom(752, custom_count=1, source="unknown", task_id=101)
        COMMON.record_task_card_custom(752, custom_count=-1, source="memory", task_id=101)
        COMMON.record_task_card_custom(752, custom_count=True, source="memory", task_id=101)
        COMMON.record_task_card_custom(752, custom_count=0, source="memory", task_id=101)
        self.assertEqual(COMMON.get_task_custom_registry(task_id=101), {})

        COMMON.record_task_card_custom(762, custom_count=1, source="memory", task_id=0)
        self.assertIn(762, COMMON.get_task_custom_registry(0))
        self.assertEqual(COMMON.get_task_custom_registry(False), {})

        with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
            with COMMON.task_strategy_scope(201):
                COMMON.record_task_card_custom(752, custom_count=2, option_counts={54: 2}, source="interval")
                COMMON.mark_task_card_uncustomized_possible(87)
                snap = COMMON.get_task_custom_registry()
                self.assertEqual(
                    snap,
                    {
                        752: {
                            "variants": [{"count": 2, "options": {54: 2}, "source": "interval"}],
                            "uncustomized_possible": False,
                        },
                        87: {"variants": [], "uncustomized_possible": True},
                    },
                )
                snap[752]["variants"][0]["options"][54] = 99
                snap[752]["variants"].append({"count": 3, "options": {}, "source": "memory"})
                self.assertEqual(COMMON.get_task_custom_registry()[752]["variants"][0]["options"], {54: 2})
                self.assertEqual(len(COMMON.get_task_custom_registry()[752]["variants"]), 1)

                with COMMON.task_strategy_scope(None):
                    self.assertEqual(COMMON.get_task_custom_registry(), {})
                    COMMON.record_task_card_custom(117, custom_count=1, source="memory")
                self.assertNotIn(117, COMMON.get_task_custom_registry())

            COMMON.record_task_card_custom(762, custom_count=1, source="memory", task_id=201, base_dir=dir_a)
            COMMON.record_task_card_custom(117, custom_count=2, source="memory", task_id=201, base_dir=dir_b)
            COMMON.record_task_card_custom(87, custom_count=1, source="memory", task_id=202, base_dir=dir_a)

            self.assertEqual(set(COMMON.get_task_custom_registry(201, dir_a)), {762})
            self.assertEqual(set(COMMON.get_task_custom_registry(201, dir_b)), {117})
            self.assertEqual(set(COMMON.get_task_custom_registry(202, dir_a)), {87})

            COMMON.clear_task_custom_registry(201, base_dir=dir_a)
            self.assertEqual(COMMON.get_task_custom_registry(201, dir_a), {})
            self.assertEqual(set(COMMON.get_task_custom_registry(201, dir_b)), {117})
            self.assertEqual(set(COMMON.get_task_custom_registry(201)), {752, 87})

            COMMON.clear_task_strategy_snapshot(task_id=201)
            self.assertEqual(COMMON.get_task_custom_registry(201), {})
            self.assertEqual(COMMON.get_task_custom_registry(201, dir_b), {})
            self.assertEqual(set(COMMON.get_task_custom_registry(202, dir_a)), {87})

            COMMON.clear_task_strategy_snapshot()
            self.assertEqual(COMMON.get_task_custom_registry(202, dir_a), {})

    def test_merge_dedup_upgrade_and_lru_eviction(self):
        tid = 301
        COMMON.record_task_card_custom(752, custom_count=None, source="memory", task_id=tid)
        COMMON.record_task_card_custom(752, custom_count=None, source="memory", task_id=tid)
        self.assertEqual(
            COMMON.get_task_custom_registry(tid)[752]["variants"],
            [{"count": None, "options": {}, "source": "memory"}],
        )

        COMMON.record_task_card_custom(752, custom_count=2, source="memory", task_id=tid)
        COMMON.record_task_card_custom(752, custom_count=2, source="memory", task_id=tid)
        self.assertEqual(
            COMMON.get_task_custom_registry(tid)[752]["variants"],
            [{"count": 2, "options": {}, "source": "memory"}],
        )

        COMMON.record_task_card_custom(
            752, custom_count=2, option_counts={3: 0, 54: 2, 59: 0}, source="memory", task_id=tid
        )
        COMMON.record_task_card_custom(752, custom_count=2, source="memory", task_id=tid)
        self.assertEqual(
            COMMON.get_task_custom_registry(tid)[752]["variants"],
            [{"count": 2, "options": {54: 2}, "source": "memory"}],
        )

        COMMON.record_task_card_custom(
            752, custom_count=2, option_counts={54: 1, 59: 1}, source="memory", task_id=tid
        )
        self.assertEqual(
            COMMON.get_task_custom_registry(tid)[752]["variants"],
            [{"count": 2, "options": {54: 1, 59: 1}, "source": "memory"}],
        )

        COMMON.record_task_card_custom(
            752, option_counts={54: 1, 59: 2}, source="interval", task_id=tid
        )
        COMMON.mark_task_card_uncustomized_possible(752, task_id=tid)
        entry = COMMON.get_task_custom_registry(tid)[752]
        self.assertTrue(entry["uncustomized_possible"])
        self.assertEqual(
            entry["variants"],
            [
                {"count": 2, "options": {54: 1, 59: 1}, "source": "memory"},
                {"count": 3, "options": {54: 1, 59: 2}, "source": "interval"},
            ],
        )

        COMMON.clear_task_custom_registry()
        for task_id in range(500, 500 + COMMON._TASK_SNAPSHOT_MAX_ENTRIES + 3):
            COMMON.record_task_card_custom(762, custom_count=1, source="memory", task_id=task_id)
        self.assertLessEqual(len(COMMON._TASK_CUSTOM_REGISTRY_CACHE), COMMON._TASK_SNAPSHOT_MAX_ENTRIES)
        self.assertEqual(COMMON.get_task_custom_registry(500), {})
        self.assertIn(762, COMMON.get_task_custom_registry(500 + COMMON._TASK_SNAPSHOT_MAX_ENTRIES + 2))


class DeckCustomBadgeAndPassiveC2Test(unittest.TestCase):
    def setUp(self):
        self.enterContext(hif_patch("STRATEGY_V2_CONFIG_PATH", str(_ABSENT_V2_PATH)))
        COMMON.clear_task_strategy_snapshot()
        SWAP_CLS.reset_delete_card_state()
        self.addCleanup(COMMON.clear_task_strategy_snapshot)
        self.addCleanup(SWAP_CLS.reset_delete_card_state)

    def test_detect_customized_badge_maps_rois_and_delegates_to_battle_vision(self):
        frame = _frame(35)
        calls = []

        def fake_detect(img, box, *, card_kind="hand", yolo_label=None):
            calls.append((img.shape, list(box), card_kind, yolo_label))
            return True, 2

        with patch.object(battle_vision, "detect_custom_badge", side_effect=fake_detect, create=True):
            self.assertEqual(DECK._detect_customized_badge_info(frame, EXCHANGE_CLS.CUSTOM_BADGE_ROI), (True, 2))
            self.assertTrue(DECK._detect_customized_badge(frame, EXCHANGE_CLS.CUSTOM_BADGE_ROI))
            self.assertEqual(calls[-1], ((1280, 720, 3), [35, 266, 143, 143], "detail_thumb", None))

            self.assertEqual(DECK._detect_customized_badge_info(frame, DELETE_CLS.CUSTOM_BADGE_ROI), (True, 2))
            self.assertEqual(calls[-1], ((1280, 720, 3), [35, 111, 143, 143], "detail_thumb", None))

            # 自定义 ROI 按相对偏移 [-57, -96] 推导 143×143 缩略框
            self.assertEqual(DECK._detect_customized_badge_info(frame), (True, 2))
            self.assertEqual(calls[-1], ((1280, 720, 3), [35, 266, 143, 143], "detail_thumb", None))
            self.assertEqual(DECK._detect_customized_badge_info(frame, (120, 300, 152, 332)), (True, 2))
            self.assertEqual(calls[-1], ((1280, 720, 3), [63, 204, 143, 143], "detail_thumb", None))

            before = len(calls)
            self.assertEqual(DECK._detect_customized_badge_info(None), (None, None))
            self.assertIsNone(DECK._detect_customized_badge(frame[:720]))
            self.assertEqual(len(calls), before)

        for ret, expected_bool in (
            ((True, 1), True),
            ((True, 3), True),
            ((True, None), True),
            ((False, 0), False),
            ((None, None), None),
        ):
            with patch.object(battle_vision, "detect_custom_badge", return_value=ret, create=True):
                self.assertEqual(DECK._detect_customized_badge_info(frame, DELETE_CLS.CUSTOM_BADGE_ROI), ret)
                self.assertIs(DECK._detect_customized_badge(frame, DELETE_CLS.CUSTOM_BADGE_ROI), expected_bool)

    def test_exchange_auto_passively_records_customized_and_uncustomized_copies(self):
        cat = strategy_v2.load_catalog()
        cid_seishin = cat.card_id("精神統一+")
        cid_sonzai = cat.card_id("存在感+")
        cid_sprech = cat.card_id("シュプレヒコール+")
        cid_kyakko = cat.card_id("脚光+")
        self.assertTrue(all(isinstance(c, int) for c in (cid_seishin, cid_sonzai, cid_sprech, cid_kyakko)))

        frame = _frame(45)
        clicks = []
        action = EXCHANGE_CLS()
        action.CARD_GRID = [(10, 10), (20, 20), (30, 30), (40, 40)]
        card_map = {
            (10, 10): ("精神統一+", (True, 2)),
            (20, 20): ("存在感+", (True, 1)),
            (30, 30): ("シュプレヒコール+", (False, 0)),
            (40, 40): ("脚光+", (None, None)),
        }
        action._list_image = lambda _ctx: None
        action._scroll_list = lambda *_a: 0
        action._replacement_targets = lambda _ctx: ["シュプレヒコール", action.TARGET]
        action._swap_out_options = lambda _ctx: {"精神統一": (True, False)}
        action._wait_stable_name = lambda _ctx: (clicks[-1], card_map[clicks[-1]][0])
        action._customized_card_info = lambda tag: card_map[tag][1]
        action._confirm_exchange = lambda _ctx, _img: True

        ctx = _Context({})
        ctx.tasker = NS(stopping=False, controller=_make_controller(frame, clicks))
        argv = NS(task_detail=NS(task_id=701))

        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action.run(ctx, argv))

        reg = COMMON.get_task_custom_registry(701)
        self.assertEqual(
            reg[cid_seishin],
            {"variants": [{"count": 2, "options": {}, "source": "memory"}], "uncustomized_possible": False},
        )
        self.assertEqual(
            reg[cid_sonzai],
            {"variants": [{"count": 1, "options": {}, "source": "memory"}], "uncustomized_possible": False},
        )
        self.assertEqual(
            reg[cid_sprech],
            {"variants": [], "uncustomized_possible": True},
        )
        self.assertNotIn(cid_kyakko, reg)

    def test_delete_auto_event_and_consult_passively_record_c2_and_skip_stale_reads(self):
        cat = strategy_v2.load_catalog()
        cid_seishin = cat.card_id("精神統一+")
        cid_kyakko = cat.card_id("脚光+")
        cid_sprech = cat.card_id("シュプレヒコール+")

        action = DELETE_CLS()
        action.CARD_GRID = [(139, 457), (285, 457), (432, 457)]
        clicks = []
        slots_data = {
            (139, 457): ("精神統一+", (True, 2)),
            (285, 457): ("脚光+", (False, 0)),
            (432, 457): ("脚光+", (False, 0)),  # 模拟视觉不变串读
        }
        ctx = NS(tasker=NS(stopping=False, controller=_make_controller(object(), clicks)))
        action.wait_for_delete_page = lambda _c: True
        action._load_swap_out_options = lambda _c: {"精神統一": (True, False)}
        action._wait_stable_card_name = lambda _c: (clicks[-1], slots_data[clicks[-1]][0])
        action._customized_card_info = lambda tag: slots_data[tag][1]
        action._visual_selection_changed = lambda _b, _a, pos: False if pos == (432, 457) else True
        action._primary_button_enabled = lambda *_a: True
        action._click_required_ocr = lambda *_a: True
        action._wait_for_text = lambda *_a: object()
        action._wait_event_closed = lambda _c: True

        with COMMON.task_strategy_scope(702), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._delete_matching_card(ctx, ["脚光"], allow_basic=True, from_consult=False))

        reg = COMMON.get_task_custom_registry(702)
        self.assertEqual(reg[cid_seishin]["variants"], [{"count": 2, "options": {}, "source": "memory"}])
        self.assertTrue(reg[cid_kyakko]["uncustomized_possible"])

        action2 = DELETE_CLS()
        action2.CARD_GRID = [(139, 457), (285, 457)]
        clicks2 = []
        slots2 = {
            (139, 457): ("シュプレヒコール+", (True, 1)),
            (285, 457): ("脚光+", (False, 0)),
        }
        ctx2 = NS(tasker=NS(stopping=False, controller=_make_controller(object(), clicks2)))
        action2.wait_for_delete_page = lambda _c: True
        action2._wait_stable_card_name = lambda _c: (clicks2[-1], slots2[clicks2[-1]][0])
        action2._customized_card_info = lambda tag: slots2[tag][1]
        action2._primary_button_enabled = lambda *_a: True
        action2._click_required_ocr = lambda *_a: True
        action2._wait_for_text = lambda *_a: object()
        action2._wait_for_state = lambda *_a: "consult"

        with COMMON.task_strategy_scope(703), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action2.delete_remembered_card(ctx2, "脚光"))

        reg2 = COMMON.get_task_custom_registry(703)
        self.assertEqual(reg2[cid_sprech]["variants"], [{"count": 1, "options": {}, "source": "memory"}])
        self.assertTrue(reg2[cid_kyakko]["uncustomized_possible"])

    def test_copy_auto_prefers_customized_and_higher_custom_count_in_target_and_fallback(self):
        cat = strategy_v2.load_catalog()
        cid_kyakko = cat.card_id("脚光+")

        def run_copy(cards, targets, *, task_id: int):
            action = COPY_CLS()
            action.CARD_GRID = [(139, 457), (285, 457), (432, 457), (580, 457)][: len(cards)]
            clicks = []
            confirmed_pos = []
            ctx = NS(tasker=NS(stopping=False, controller=_make_controller(object(), clicks)))
            action.wait_for_delete_page = lambda _c: True
            pos_map = {pos: info for pos, info in zip(action.CARD_GRID, cards)}
            action._wait_stable_card_name = lambda _c: (clicks[-1], pos_map[clicks[-1]][0])
            action._customized_card_info = lambda tag: pos_map[tag][1]
            action._visual_selection_changed = lambda *_a: True
            action._primary_button_enabled = lambda *_a: True
            action._click_required_ocr = lambda _c, _roi, _exp, label: confirmed_pos.append((clicks[-1], label)) or True
            action._wait_for_text = lambda *_a: object()
            action._wait_event_closed = lambda _c: True

            with COMMON.task_strategy_scope(task_id), patch.object(COMMON.time, "sleep"):
                ok = action._delete_matching_card(ctx, targets, allow_basic=True, from_consult=False)
            return ok, confirmed_pos, clicks, action.CARD_GRID

        ok, confirmed, clicks, grid = run_copy(
            [
                ("脚光+", (False, 0)),
                ("脚光+", (True, 1)),
                ("脚光+", (True, 2)),
            ],
            ["脚光"],
            task_id=801,
        )
        self.assertTrue(ok)
        self.assertEqual(confirmed[0][0], grid[2])
        reg = COMMON.get_task_custom_registry(801)
        self.assertTrue(reg[cid_kyakko]["uncustomized_possible"])
        self.assertEqual(
            reg[cid_kyakko]["variants"],
            [
                {"count": 1, "options": {}, "source": "memory"},
                {"count": 2, "options": {}, "source": "memory"},
            ],
        )

        ok2, confirmed2, _clicks2, grid2 = run_copy(
            [
                ("脚光+", (True, 2)),
                ("脚光+", (True, 1)),
                ("脚光+", (False, 0)),
            ],
            ["脚光"],
            task_id=802,
        )
        self.assertTrue(ok2)
        self.assertEqual(confirmed2[0][0], grid2[0])

        ok3, confirmed3, _clicks3, grid3 = run_copy(
            [
                ("脚光+", (False, 0)),
                ("脚光+", (True, None)),
            ],
            ["脚光"],
            task_id=803,
        )
        self.assertTrue(ok3)
        self.assertEqual(confirmed3[0][0], grid3[1])

        ok4, confirmed4, clicks4, grid4 = run_copy(
            [
                ("脚光+", (True, 3)),
                ("存在感+", (True, 2)),
                ("精神統一+", (True, 1)),
            ],
            ["脚光"],
            task_id=804,
        )
        self.assertTrue(ok4)
        self.assertEqual(confirmed4[0][0], grid4[0])
        self.assertEqual(clicks4, [grid4[0]])

        ok5, confirmed5, _clicks5, grid5 = run_copy(
            [
                ("存在感+", (True, 2)),
                ("脚光+", (False, 0)),
            ],
            ["脚光", "存在感"],
            task_id=805,
        )
        self.assertTrue(ok5)
        self.assertEqual(confirmed5[0][0], grid5[1])

        ok6, confirmed6, _clicks6, grid6 = run_copy(
            [
                ("精神統一+", (False, 0)),
                ("精神統一+", (True, 2)),
            ],
            ["不存在卡"],
            task_id=806,
        )
        self.assertTrue(ok6)
        self.assertEqual(confirmed6[0][0], grid6[1])


class ShopIntervalCustomWriteTest(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)
        self.addCleanup(COMMON.clear_task_strategy_snapshot)
        self.addCleanup(lambda: PRODUCE._hif_recovery.reset(None))

    def test_card_custom_auto_records_exact_interval_option_vector(self):
        action = CUSTOM_CLS()
        action.custom_cards = {
            "精神統一+": {
                "card_id": 752,
                "option_count": 3,
                "menu": [
                    {"id": 3, "name": "消费降低", "pos": action.MENU_ITEMS[0], "index": 0, "max": 1, "target": 0},
                    {"id": 54, "name": "集中+", "pos": action.MENU_ITEMS[1], "index": 1, "max": 2, "target": 2},
                    {"id": 59, "name": "得分+", "pos": action.MENU_ITEMS[2], "index": 2, "max": 2, "target": 1},
                ],
            }
        }
        action._queue = ["精神統一+"]
        action._queue_idx = 0
        action._cur_card = "精神統一+"
        action._option_counts = {3: 0, 54: 0, 59: 0}
        action._click = lambda *_a, **_kw: None
        ctx = NS(tasker=NS(stopping=False))

        with COMMON.task_strategy_scope(901):
            COMMON.record_task_card_custom(752, custom_count=1, source="memory")
            for opt_id in (54, 54, 59):
                action._pending_option = opt_id
                action._confirm_pending_option()
            self.assertEqual(action._finish_custom_targets(ctx), "list")

        self.assertIn("精神統一+", action.done_cards)
        reg = COMMON.get_task_custom_registry(901)
        self.assertEqual(
            reg[752]["variants"],
            [
                {"count": 1, "options": {}, "source": "memory"},
                {"count": 3, "options": {54: 2, 59: 1}, "source": "interval"},
            ],
        )

    def test_partial_and_zero_interval_custom_behavior(self):
        action = CUSTOM_CLS()
        action.custom_cards = {
            "脚光+": {
                "card_id": 762,
                "option_count": 2,
                "menu": [{"id": 31, "name": "得分+", "pos": (140, 929), "index": 0, "max": 1, "target": 1}],
            },
            "存在感+": {
                "card_id": 117,
                "option_count": 2,
                "menu": [{"id": 39, "name": "集中+", "pos": (140, 929), "index": 0, "max": 1, "target": 1}],
            },
        }
        action._queue = ["脚光+", "存在感+"]
        action._queue_idx = 0
        action._cur_card = "脚光+"
        action._click = lambda *_a, **_kw: None

        with COMMON.task_strategy_scope(902):
            action._option_counts = {31: 1, 17: 0}
            action._advance_queue(completed=False, reason="P点不足")
            action._option_counts = {39: 0}
            action._advance_queue(completed=False, reason="未确认")

        reg = COMMON.get_task_custom_registry(902)
        self.assertEqual(
            reg[762]["variants"],
            [{"count": 1, "options": {31: 1}, "source": "interval"}],
        )
        self.assertNotIn(117, reg)


class RunResetCustomRegistryCleanupTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(hif_patch("STRATEGY_V2_CONFIG_PATH", str(_ABSENT_V2_PATH)))
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        self.addCleanup(COMMON.clear_task_strategy_snapshot)
        self.addCleanup(lambda: PRODUCE._hif_recovery.reset(None))
        self.addCleanup(lambda: ENTRY.reset_history_session(reset_recall=True, reset_progress=True))

    def test_loop_reset_clears_only_current_task_custom_registry(self):
        COMMON.record_task_card_custom(752, custom_count=2, option_counts={54: 2}, source="interval", task_id=1101)
        COMMON.record_task_card_custom(762, custom_count=1, source="memory", task_id=1102)

        ctx = NS(tasker=NS(stopping=False), get_node_data=lambda _n: {}, clear_hit_count=lambda _n: None)
        argv = NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=1101))
        self.assertTrue(LOOP_RESET_CLS().run(ctx, argv))

        self.assertEqual(COMMON.get_task_custom_registry(1101), {})
        self.assertIn(762, COMMON.get_task_custom_registry(1102))

    def test_lesson_day1_clears_custom_registry_while_day4_preserves_it(self):
        COMMON.record_task_card_custom(752, custom_count=2, source="memory", task_id=1201)
        COMMON.record_task_card_custom(762, custom_count=1, source="memory", task_id=1202)

        def run_lesson(day_counter: int, task_id: int) -> None:
            action = LESSON_CLS()
            action._get_screenshot = lambda _ctx: object()
            action._read_day_counter = lambda _ctx, _img: day_counter
            action._lesson_buttons_ready = lambda _ctx, _img: True
            action._arm_recognition_gate = lambda _img: None
            action._click_pos = lambda *_a, **_kw: None
            ctx = _Context({})
            ctx.tasker = NS(stopping=False)
            argv = NS(node_name="ProduceHIF__ProduceHIFLessonFlag", task_detail=NS(task_id=task_id))
            with patch.object(COMMON, "wait_running", return_value=True):
                self.assertTrue(action.run(ctx, argv))

        # day_counter: 3 对应第 4 天，6 对应新局第 1 天
        run_lesson(3, 1201)
        self.assertIn(752, COMMON.get_task_custom_registry(1201))
        self.assertIn(762, COMMON.get_task_custom_registry(1202))

        run_lesson(6, 1201)
        self.assertEqual(COMMON.get_task_custom_registry(1201), {})
        self.assertIn(762, COMMON.get_task_custom_registry(1202))


if __name__ == "__main__":
    unittest.main()
