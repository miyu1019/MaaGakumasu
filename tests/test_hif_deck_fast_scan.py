"""P0-A 领卡保护窗查询原语与 P1-7b 分级稳态扫卡提速专项单测。"""
from __future__ import annotations

import inspect
import pathlib
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_hif_behavior import COMMON, MODULES, PRODUCE, _Context, hif_patch  # noqa: E402

DECK = MODULES["deck"]
CARD_SWAP_CLS = DECK.ProduceHIF__ProduceHIFCardSwapAuto
EXCHANGE_CLS = DECK.ProduceHIF__ProduceHIFExchangeAuto
SUPPLY_CLS = DECK.ProduceHIF__ProduceHIFSupplyCardAuto


def _make_virtual_clock(start: float = 100.0):
    clock = [float(start)]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        clock[0] += max(0.0, float(seconds))

    return clock, fake_monotonic, fake_sleep


def _make_supply_ocr_reco(name: str):
    if not name:
        return NS(hit=False, filtered_results=[])
    return NS(hit=True, filtered_results=[NS(text=name, box=[210, 495, 220, 32])])


class SupplyCardGuardActiveTests(unittest.TestCase):
    def setUp(self):
        SUPPLY_CLS._card_received_task_id = None
        SUPPLY_CLS._card_received_until = 0.0

    def tearDown(self):
        SUPPLY_CLS._card_received_task_id = None
        SUPPLY_CLS._card_received_until = 0.0

    def test_guard_active_boundaries_and_readonly_contract(self):
        clock, fake_mono, _ = _make_virtual_clock(100.0)
        with patch.object(DECK.time, "monotonic", side_effect=fake_mono):
            # 初始未设置
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(None))
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(0))
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(321))

            # 激活 task_id=321 保护窗 [100.0, 160.0)
            SUPPLY_CLS._card_received_task_id = 321
            SUPPLY_CLS._card_received_until = 160.0
            self.assertTrue(SUPPLY_CLS.is_card_received_guard_active(321))
            clock[0] = 159.999
            self.assertTrue(SUPPLY_CLS.is_card_received_guard_active(321))

            # 异 task_id / None / bool 均拒绝，且不修改类状态
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(322))
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(None))
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(True))
            self.assertEqual(SUPPLY_CLS._card_received_task_id, 321)
            self.assertEqual(SUPPLY_CLS._card_received_until, 160.0)

            # 精确边界 now == until 视为过期，且保持只读不清空类状态
            clock[0] = 160.0
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(321))
            clock[0] = 160.001
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(321))
            self.assertEqual(SUPPLY_CLS._card_received_task_id, 321)
            self.assertEqual(SUPPLY_CLS._card_received_until, 160.0)

            # task_id=0（falsy 整数）正常命中，bool False 严格拒绝
            clock[0] = 100.0
            SUPPLY_CLS._card_received_task_id = 0
            SUPPLY_CLS._card_received_until = 160.0
            self.assertTrue(SUPPLY_CLS.is_card_received_guard_active(0))
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(False))
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(None))

            # task_id=1 时 bool True 也严格拒绝（防止 Python True == 1）
            SUPPLY_CLS._card_received_task_id = 1
            self.assertTrue(SUPPLY_CLS.is_card_received_guard_active(1))
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(True))

    def test_supply_run_sets_and_honors_guard_without_breaking_other_tasks(self):
        clock, fake_mono, fake_sleep = _make_virtual_clock(200.0)
        actions = []
        controller = NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())))
        context = NS(tasker=NS(stopping=False, controller=controller), run_action=actions.append)
        argv_321 = NS(task_detail=NS(task_id=321))
        argv_999 = NS(task_detail=NS(task_id=999))
        supply = SUPPLY_CLS()
        on_card_page = [True]
        supply._is_card_screen = lambda *_args: on_card_page[0]
        supply._select_wanted_card = lambda *_args: True
        supply._click = lambda *_args: None
        scene_checks = []
        supply._is_supply_scene = lambda *_args: scene_checks.append(1) or False

        with patch.object(DECK.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "sleep", side_effect=fake_sleep), \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_is_receive_drink_screen", return_value=False):
            self.assertTrue(supply.run(context, argv_321))
            self.assertTrue(SUPPLY_CLS.is_card_received_guard_active(321))
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(999))

            # 同 task_id 保护窗内直接返回，不检查 _is_supply_scene 也不点 Click_1
            on_card_page[0] = False
            clock[0] = 230.0
            self.assertTrue(supply.run(context, argv_321))
            self.assertEqual(scene_checks, [])
            self.assertEqual(actions, [])

            # 不同 task_id 不受旧任务保护窗阻挡
            self.assertTrue(supply.run(context, argv_999))
            self.assertEqual(len(scene_checks), 1)

            # 超过 60s 后同 task_id 保护窗失效
            clock[0] = 260.0
            self.assertFalse(SUPPLY_CLS.is_card_received_guard_active(321))
            self.assertTrue(supply.run(context, argv_321))
            self.assertEqual(len(scene_checks), 2)


class DeckFastScanTimingTests(unittest.TestCase):
    def test_scan_constants_and_one_arg_signatures(self):
        for cls, expected_click_delay, method_name in (
            (CARD_SWAP_CLS, 0.8, "_wait_stable_card_name"),
            (EXCHANGE_CLS, 0.8, "_wait_stable_name"),
            (SUPPLY_CLS, 1.0, "_wait_supply_card_name"),
        ):
            with self.subTest(cls=cls.__name__):
                self.assertEqual(cls.CLICK_DELAY, expected_click_delay)
                self.assertEqual(cls.SCAN_CLICK_DELAY, 0.35)
                self.assertEqual(cls.DETAIL_POLL_INTERVAL, 0.12)
                self.assertEqual(cls.DETAIL_STABLE_COUNT, 2)
                self.assertEqual(cls.DETAIL_SAFE_STABLE_COUNT, 3)
                self.assertEqual(cls.DETAIL_SAFE_MIN_ELAPSED, 0.75)
                params = list(inspect.signature(getattr(cls, method_name)).parameters.values())
                self.assertEqual([p.name for p in params], ["self", "context"])

    def test_card_swap_tiered_fast_and_safe_scan_with_preserved_confirm_delay(self):
        clock, fake_mono, fake_sleep = _make_virtual_clock(100.0)
        action = CARD_SWAP_CLS()
        action.reset_redraw_state()
        action.reset_delete_card_state()
        slots = [(224, 902), (346, 902), (506, 902)]
        action._candidate_slots = lambda _ctx: slots

        click_delays = []
        current_slot = [None]
        frame_counts = {pos: 0 for pos in slots}
        slot_names = {slots[0]: "覚悟", slots[1]: "頂点へ+", slots[2]: "頂点へ+"}
        slot_elapsed = {}
        click_start = {}

        def fake_click_running(ctx, x, y, *, delay=0.0, source_size=None):
            pos = (x, y)
            click_delays.append((pos, delay))
            if pos in slot_names:
                current_slot[0] = pos
                click_start[pos] = clock[0]
            fake_sleep(delay)
            return True

        def fake_read_ocr(_ctx, _img, _roi, _expected):
            pos = current_slot[0]
            frame_counts[pos] += 1
            return slot_names[pos]

        action._read_ocr = fake_read_ocr
        orig_wait = action._wait_stable_card_name

        def timed_wait(ctx):
            pos = current_slot[0]
            res = orig_wait(ctx)
            slot_elapsed[pos] = clock[0] - click_start[pos]
            return res

        action._wait_stable_card_name = timed_wait
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
        )

        with patch.object(DECK.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "sleep", side_effect=fake_sleep), \
                patch.object(COMMON, "click_running", side_effect=fake_click_running):
            hit = action._scan(context, [{"name": "不存在卡"}], None)

        self.assertFalse(hit)
        # 扫卡点格使用独立 0.35s 延迟
        self.assertEqual(click_delays, [(slots[0], 0.35), (slots[1], 0.35), (slots[2], 0.35)])
        # 首格（覚悟）：至少 3 帧且点击后累计 >= 0.75s
        self.assertGreaterEqual(frame_counts[slots[0]], 3)
        self.assertGreaterEqual(slot_elapsed[slots[0]], 0.75)
        # 第 2 格（异名 頂点へ+）：仅 2 帧快返且总耗时 < 0.75s
        self.assertEqual(frame_counts[slots[1]], 2)
        self.assertLess(slot_elapsed[slots[1]], 0.75)
        self.assertAlmostEqual(slot_elapsed[slots[1]], 0.47, places=6)
        # 第 3 格（同名 頂点へ+）：触发保守档，>= 3 帧且 >= 0.75s
        self.assertGreaterEqual(frame_counts[slots[2]], 3)
        self.assertGreaterEqual(slot_elapsed[slots[2]], 0.75)

        # 验证确认点击（次へ）与再抽選仍保留原 CLICK_DELAY = 0.8s
        click_delays.clear()
        with patch.object(COMMON, "click_running", side_effect=fake_click_running):
            action._click_next(context)
        self.assertEqual(click_delays, [(CARD_SWAP_CLS.NEXT_POS, 0.8)])

        click_delays.clear()
        action.locate_redraw = lambda *_a: (608, 1093)
        action._wait_candidate_refresh = lambda *_a: True
        action._wait_candidate_page_ready = lambda *_a: True
        with patch.object(COMMON, "click_running", side_effect=fake_click_running):
            self.assertTrue(action._click_redraw(context))
        self.assertEqual(click_delays, [((608, 1093), 0.8)])

    def test_unread_slot_resets_prev_name_for_retry_and_next_slot(self):
        clock, fake_mono, fake_sleep = _make_virtual_clock(400.0)
        action = CARD_SWAP_CLS()
        action._scan_prev_name = "覚悟"
        action._wait_candidate_page_ready = lambda *_a: True
        retry_phase = [0]
        retry_frames = []

        def fake_read_ocr(_ctx, _img, _roi, _expected):
            if retry_phase[0] == 0:
                return ""
            retry_frames.append(round(clock[0] - click_start[0], 2))
            return "頂点へ+"

        click_start = [400.0]

        def fake_click_running(ctx, x, y, *, delay=0.0, source_size=None):
            if click_calls[0] == 1:
                retry_phase[0] = 1
            click_calls[0] += 1
            click_start[0] = clock[0]
            fake_sleep(delay)
            return True

        click_calls = [0]
        action._read_ocr = fake_read_ocr
        action.DETAIL_STABLE_TIMEOUT = 0.3
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            )
        )
        with patch.object(DECK.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "sleep", side_effect=fake_sleep), \
                patch.object(COMMON, "click_running", side_effect=fake_click_running):
            # 第 1 次超时失败后，复核前重置 _scan_prev_name=""，因此复核即便与旧值不同也走 >=0.75s + >=3 帧保守档
            action.DETAIL_STABLE_TIMEOUT = 3.0
            # 让首轮快速返回空串以触发复核
            orig_wait = action._wait_stable_card_name
            first_done = [False]

            def wait_once(ctx):
                if not first_done[0]:
                    first_done[0] = True
                    return None, ""
                return orig_wait(ctx)

            action._wait_stable_card_name = wait_once
            name = action._read_candidate_card(context, (346, 902))

        self.assertEqual(name, "頂点へ+")
        self.assertGreaterEqual(len(retry_frames), 3)
        self.assertGreaterEqual(retry_frames[-1], 0.75)
        self.assertEqual(action._scan_prev_name, "頂点へ+")

    def test_same_name_slot_blocks_stale_title_until_ui_switches(self):
        """UI 卡顿时前 3 帧仍显示上一格旧标题，保守档在 <0.75s 内拒返，切到新卡名后 2 帧快返。"""
        clock, fake_mono, fake_sleep = _make_virtual_clock(500.0)
        action = CARD_SWAP_CLS()
        action._scan_prev_name = "覚悟"
        action._scan_click_at = clock[0]
        action._scan_click_delay = action.SCAN_CLICK_DELAY
        clock[0] += action.SCAN_CLICK_DELAY  # 500.35

        # 500.35 / 500.47 / 500.59 仍残余旧标题「覚悟」；500.71 起 UI 切换至「頂点へ+」
        observed = []

        def fake_read_ocr(_ctx, _img, _roi, _expected):
            elapsed = clock[0] - 500.0
            title = "覚悟" if elapsed < 0.65 else "頂点へ+"
            observed.append((round(elapsed, 2), title))
            return title

        action._read_ocr = fake_read_ocr
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            )
        )
        with patch.object(DECK.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "sleep", side_effect=fake_sleep):
            _, name = action._wait_stable_card_name(context)

        self.assertEqual(name, "頂点へ+")
        self.assertEqual(
            observed,
            [(0.35, "覚悟"), (0.47, "覚悟"), (0.59, "覚悟"), (0.71, "頂点へ+"), (0.83, "頂点へ+")],
        )

    def test_fullwidth_and_whitespace_same_name_triggers_safe_guard(self):
        clock, fake_mono, fake_sleep = _make_virtual_clock(300.0)
        action = CARD_SWAP_CLS()
        action._scan_prev_name = "頂点へ+"
        action._scan_click_at = clock[0]
        action._scan_click_delay = action.SCAN_CLICK_DELAY
        clock[0] += action.SCAN_CLICK_DELAY

        reads = []
        action._read_ocr = lambda *_a: reads.append(round(clock[0] - 300.0, 2)) or " 頂点へ ＋ "
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            )
        )
        with patch.object(DECK.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "sleep", side_effect=fake_sleep):
            _, name = action._wait_stable_card_name(context)

        self.assertEqual(name, " 頂点へ ＋ ")
        self.assertGreaterEqual(len(reads), 3)
        self.assertGreaterEqual(reads[-1], 0.75)

    def test_exchange_auto_tiered_scan_and_reselect_keeps_full_delay(self):
        clock, fake_mono, fake_sleep = _make_virtual_clock(1000.0)
        action = EXCHANGE_CLS()
        action.CARD_GRID = [(139, 697), (285, 697), (432, 697)]
        action._replacement_targets = lambda _ctx: ["不存在卡", action.TARGET]
        action._swap_out_options = lambda _ctx: {}
        action._customized_card = lambda _img: False
        action._list_image = lambda _ctx: None
        action._scroll_list = lambda *_a: 0

        click_delays = []
        current_pos = [None]
        read_counts = []
        slot_names = {
            (139, 697): "表現の基本",
            (285, 697): "達成感",
            (432, 697): "達成感",
        }
        click_start = [1000.0]
        slot_timings = []

        def fake_click_running(ctx, x, y, *, delay=0.0, source_size=None):
            pos = (x, y)
            click_delays.append((pos, delay))
            current_pos[0] = pos
            click_start[0] = clock[0]
            read_counts.append([pos, 0])
            fake_sleep(delay)
            return True

        def fake_read_name(_ctx, _img):
            read_counts[-1][1] += 1
            return slot_names[current_pos[0]]

        action._read_name = fake_read_name
        orig_wait = action._wait_stable_name

        def timed_wait(ctx):
            res = orig_wait(ctx)
            slot_timings.append((current_pos[0], read_counts[-1][1], round(clock[0] - click_start[0], 2)))
            return res

        action._wait_stable_name = timed_wait
        confirm_delays = []

        def fake_confirm(ctx, image):
            confirm_delays.append(action.CLICK_DELAY)
            return True

        action._confirm_exchange = fake_confirm
        context = _Context({})
        context.tasker = NS(
            stopping=False,
            controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
        )

        with patch.object(CARD_SWAP_CLS, "_delete_card_exchange_count", 0), \
                patch.object(DECK.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "sleep", side_effect=fake_sleep), \
                patch.object(COMMON, "click_running", side_effect=fake_click_running):
            self.assertTrue(action.run(context, None))

        # 前 3 格扫卡用 SCAN_CLICK_DELAY=0.35，回点重选（reselect）保留 CLICK_DELAY=0.8
        self.assertEqual(
            click_delays,
            [((139, 697), 0.35), ((285, 697), 0.35), ((432, 697), 0.35), ((139, 697), 0.8)],
        )
        # 第 1 格首格：>=3 帧且 >=0.75s
        self.assertGreaterEqual(slot_timings[0][1], 3)
        self.assertGreaterEqual(slot_timings[0][2], 0.75)
        # 第 2 格异名格（達成感 != 表現の基本）：2 帧快返且 0.47s < 0.75s
        self.assertEqual(slot_timings[1][1], 2)
        self.assertAlmostEqual(slot_timings[1][2], 0.47, places=2)
        # 第 3 格同名格（達成感 == 達成感）：>=3 帧且 >=0.75s
        self.assertGreaterEqual(slot_timings[2][1], 3)
        self.assertGreaterEqual(slot_timings[2][2], 0.75)
        # 回点重选（reselect）：保留 0.8s 点击延迟 + 3 帧稳态确认
        self.assertEqual(slot_timings[3][1], 3)
        self.assertGreaterEqual(slot_timings[3][2], 0.8)
        self.assertEqual(confirm_delays, [0.8])

        # 验证 チェンジ 确认点击仍保留原 CLICK_DELAY = 0.8s
        click_delays.clear()
        with patch.object(COMMON, "click_running", side_effect=fake_click_running):
            action._click_text(context, object(), action.CHANGE_ROI, action.CHANGE_EXPECTED, action.FALLBACK_CHANGE_POS)
        self.assertEqual(click_delays, [(action.FALLBACK_CHANGE_POS, 0.8)])

    def test_supply_card_tiered_scan_and_redraw_resets_first_slot_guard(self):
        clock, fake_mono, fake_sleep = _make_virtual_clock(2000.0)
        supply = SUPPLY_CLS()
        swap = CARD_SWAP_CLS()
        swap.reset_redraw_state()
        slots = [(220, 885), (360, 885), (500, 885)]
        supply._candidate_slots = lambda _ctx: slots

        rounds = [
            {slots[0]: "やる気は満点", slots[1]: "ラブリーウインク", slots[2]: "ラブリーウインク"},
            {slots[0]: "私がスター+", slots[1]: "やる気は満点", slots[2]: "ラブリーウインク"},
        ]
        round_idx = [0]
        click_delays = []
        current_pos = [None]
        click_start = [2000.0]
        per_slot_stats = []
        frame_counter = [0]

        def fake_click_running(ctx, x, y, *, delay=0.0, source_size=None):
            pos = (x, y)
            click_delays.append((pos, delay))
            current_pos[0] = pos
            click_start[0] = clock[0]
            frame_counter[0] = 0
            fake_sleep(delay)
            return True

        def fake_run_recognition(_node, _img, pipeline_override=None):
            frame_counter[0] += 1
            name = rounds[round_idx[0]][current_pos[0]]
            return _make_supply_ocr_reco(name)

        orig_wait = supply._wait_supply_card_name

        def timed_wait(ctx):
            name = orig_wait(ctx)
            per_slot_stats.append((round_idx[0], current_pos[0], name, frame_counter[0], round(clock[0] - click_start[0], 2)))
            return name

        supply._wait_supply_card_name = timed_wait
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            ),
            run_recognition=fake_run_recognition,
        )

        with patch.object(DECK.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "monotonic", side_effect=fake_mono), \
                patch.object(COMMON.time, "sleep", side_effect=fake_sleep), \
                patch.object(COMMON, "click_running", side_effect=fake_click_running):
            # 第 1 轮：首格安全、第 2 格异名 2 帧快返、第 3 格同名安全
            self.assertFalse(supply._scan_wanted_card(context, swap, [{"name": "私がスター+"}]))
            # 模拟重抽点击（再抽選）保留原 CLICK_DELAY = 1.0s，随后重扫首格仍走保守档
            supply._click(context, (600, 1095))
            round_idx[0] = 1
            self.assertTrue(supply._scan_wanted_card(context, swap, [{"name": "私がスター+"}]))
            # 确认受け取る保留原 CLICK_DELAY = 1.0s
            supply._click(context, supply.RECEIVE_POS)

        self.assertEqual(
            click_delays,
            [
                (slots[0], 0.35),
                (slots[1], 0.35),
                (slots[2], 0.35),
                ((600, 1095), 1.0),
                (slots[0], 0.35),
                (supply.RECEIVE_POS, 1.0),
            ],
        )
        # 第 1 轮首格
        self.assertGreaterEqual(per_slot_stats[0][3], 3)
        self.assertGreaterEqual(per_slot_stats[0][4], 0.75)
        # 第 1 轮第 2 格（异名）2 帧快返
        self.assertEqual(per_slot_stats[1][3], 2)
        self.assertAlmostEqual(per_slot_stats[1][4], 0.47, places=2)
        # 第 1 轮第 3 格（同名）保守档
        self.assertGreaterEqual(per_slot_stats[2][3], 3)
        self.assertGreaterEqual(per_slot_stats[2][4], 0.75)
        # 第 2 轮首格（重抽后必须重置 _scan_prev_name 为空串走首格保守档，且保留末尾 +）
        self.assertEqual(per_slot_stats[3][2], "私がスター+")
        self.assertGreaterEqual(per_slot_stats[3][3], 3)
        self.assertGreaterEqual(per_slot_stats[3][4], 0.75)

    def test_noop_sleep_and_frozen_monotonic_never_spin_or_hang(self):
        # 场景 A：真实 monotonic + sleep=None（单测常见写法）下，首格在 5 帧内逻辑推进到 >=0.75s，不忙等 750ms
        action = CARD_SWAP_CLS()
        action._scan_prev_name = ""
        action._scan_click_at = DECK.time.monotonic()
        action._scan_click_delay = action.SCAN_CLICK_DELAY
        calls = []
        action._read_ocr = lambda *_a: calls.append(1) or "覚悟"
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            )
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            _, name = action._wait_stable_card_name(context)
        self.assertEqual(name, "覚悟")
        self.assertEqual(len(calls), 5)  # 0.35 + 4*0.12 = 0.83 >= 0.75

        # 场景 B：monotonic 冻结 + sleep=None 且 OCR 持续为空时，按逻辑等待超时退出不死循环
        action_empty = CARD_SWAP_CLS()
        action_empty._scan_prev_name = ""
        empty_calls = []
        action_empty._read_ocr = lambda *_a: empty_calls.append(1) or ""
        with patch.object(DECK.time, "monotonic", return_value=100.0), \
                patch.object(COMMON.time, "monotonic", return_value=100.0), \
                patch.object(COMMON.time, "sleep", return_value=None):
            _, empty_name = action_empty._wait_stable_card_name(context)
        self.assertEqual(empty_name, "")
        self.assertEqual(len(empty_calls), 25)  # 3.0 / 0.12 = 25

        # 场景 C：直接调用（未进入扫卡上下文，_scan_prev_name=None）保持 DETAIL_STABLE_COUNT=2 帧退出
        standalone = CARD_SWAP_CLS()
        standalone_calls = []
        standalone._read_ocr = lambda *_a: standalone_calls.append(1) or "覚悟"
        with patch.object(COMMON.time, "sleep", return_value=None):
            _, standalone_name = standalone._wait_stable_card_name(context)
        self.assertEqual(standalone_name, "覚悟")
        self.assertEqual(len(standalone_calls), standalone.DETAIL_STABLE_COUNT)

    def test_one_arg_lambda_stubs_and_two_arg_click_stubs_remain_compatible(self):
        # 1) CardSwapAuto: 1 参 _wait_stable_card_name + 2 参 _click
        swap = CARD_SWAP_CLS()
        swap._candidate_slots = lambda _ctx: [(10, 10), (20, 20)]
        swap_clicks = []
        swap._click = lambda _ctx, pos: swap_clicks.append(pos)
        swap_names = iter(["其他卡", "頂点へ+"])
        swap._wait_stable_card_name = lambda _ctx: (object(), next(swap_names))
        swap._click_next = lambda _ctx: swap_clicks.append("next")
        self.assertTrue(swap._scan(_Context({}), [{"name": "頂点へ+"}], None))
        self.assertEqual(swap_clicks, [(10, 10), (20, 20), "next"])
        self.assertEqual(swap._scan_prev_name, "頂点へ+")

        # 2) ExchangeAuto: 1 参 _wait_stable_name
        exchange = EXCHANGE_CLS()
        exchange.CARD_GRID = [(10, 10), (20, 20)]
        ex_clicks = []
        ex_ctx = _Context({})
        ex_ctx.tasker = NS(
            stopping=False,
            controller=NS(post_click=lambda x, y: ex_clicks.append((x, y)) or NS(wait=lambda: None)),
        )
        ex_names = iter(["其他卡", "表現の基本"])
        exchange._replacement_targets = lambda _ctx: [exchange.TARGET]
        exchange._swap_out_options = lambda _ctx: {}
        exchange._customized_card = lambda _img: False
        exchange._wait_stable_name = lambda _ctx: (object(), next(ex_names))
        exchange._confirm_exchange = lambda _ctx, _img: True
        with patch.object(CARD_SWAP_CLS, "_delete_card_exchange_count", 0), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(exchange.run(ex_ctx, None))
        self.assertEqual(ex_clicks, [(10, 10), (20, 20)])
        self.assertEqual(exchange._scan_prev_name, "表現の基本")

        # 3) SupplyCardAuto: 1 参 _wait_supply_card_name + 2 参 _click
        supply = SUPPLY_CLS()
        supply._candidate_slots = lambda _ctx: [(10, 10), (20, 20)]
        supply_clicks = []
        supply._click = lambda _ctx, pos: supply_clicks.append(pos)
        supply_names = iter(["やる気は満点", "私がスター"])
        supply._wait_supply_card_name = lambda _ctx: next(supply_names)
        self.assertTrue(supply._scan_wanted_card(_Context({}), swap, [{"name": "私がスター+"}]))
        self.assertEqual(supply_clicks, [(10, 10), (20, 20)])
        self.assertEqual(supply._scan_prev_name, "私がスター")

    def test_stopping_behavior_preserved_across_all_three_waiters(self):
        stopping_ctx = NS(
            tasker=NS(
                stopping=True,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            )
        )
        warnings = []
        with hif_patch("logger", NS(warning=warnings.append, info=lambda *_: None, debug=lambda *_: None)):
            self.assertEqual(CARD_SWAP_CLS()._wait_stable_card_name(stopping_ctx), (None, ""))
            self.assertEqual(SUPPLY_CLS()._wait_supply_card_name(stopping_ctx), "")
            with self.assertRaises(DECK._ExchangeStopped):
                EXCHANGE_CLS()._wait_stable_name(stopping_ctx)
        self.assertEqual(warnings, [])


if __name__ == "__main__":
    unittest.main()
