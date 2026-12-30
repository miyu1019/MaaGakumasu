"""非战斗 P1-1 / P1-2 / P2 提速与护栏专项单测（deck.py + shop.py）。"""
from __future__ import annotations

import pathlib
import sys
import unittest
from contextlib import contextmanager
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_hif_behavior import STUB_MODULES, _Context, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
DECK = _MODS["deck"]
SHOP = _MODS["shop"]
DRINKS = _MODS["drinks"]

SWAP_CLS = DECK.ProduceHIF__ProduceHIFCardSwapAuto
EXCHANGE_CLS = DECK.ProduceHIF__ProduceHIFExchangeAuto
DELETE_CLS = DECK.ProduceHIF__ProduceHIFCardDeleteAuto
SUPPLY_CLS = DECK.ProduceHIF__ProduceHIFSupplyCardAuto
CONSULT_CLS = SHOP.ProduceHIF__ProduceHIFConsultAuto


def _blank_720p(val: int = 40) -> np.ndarray:
    return np.full((1280, 720, 3), val, dtype=np.uint8)


def _paint_orange_corners(frame: np.ndarray, pos: tuple[int, int], half: int = 62) -> None:
    x, y, width, height = int(pos[0]) - half, int(pos[1]) - half, half * 2, half * 2
    for cx, cy in ((x, y), (x + width, y), (x, y + height), (x + width, y + height)):
        top, bottom = cy - 12, cy + 12
        left, right = cx - 12, cx + 12
        frame[top:bottom, left:right] = (30, 150, 245)


@contextmanager
def _virtual_clock(start: float = 100.0):
    now = [float(start)]

    def fake_mono() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        now[0] += max(0.0, float(seconds))

    with patch.object(DECK.time, "monotonic", side_effect=fake_mono), \
            patch.object(SHOP.time, "monotonic", side_effect=fake_mono), \
            patch.object(COMMON.time, "monotonic", side_effect=fake_mono), \
            patch.object(COMMON.time, "sleep", side_effect=fake_sleep):
        yield now


def _make_ocr_reco(text: str, box: list[int] | None = None, score: float = 1.0):
    if not text:
        return NS(hit=False, filtered_results=[])
    return NS(hit=True, filtered_results=[NS(text=text, box=box or [340, 95, 70, 30], score=score)])


class ExchangeScrollEarlyStopTests(unittest.TestCase):
    """P1-1：HIF 交换滚动后遇空位/置灰卡立即早停，免探底与无谓回滚。"""

    def _build_exchange(self, *, deltas: list[int], names_by_pos: dict, empty_positions=(), disabled_positions=()):
        clicks: list[tuple[int, int]] = []
        swipes: list[int] = []
        list_calls = [0]
        empty_set = set(empty_positions)
        disabled_set = set(disabled_positions)
        down_iter = iter(deltas)

        ctx = _Context({})
        ctx.tasker = NS(
            stopping=False,
            controller=NS(post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: None)),
        )
        action = EXCHANGE_CLS()
        action._has_exchange_icon = lambda _c, _img: True
        action._replacement_targets = lambda _c: ["不存在目标", action.TARGET]
        action._swap_out_options = lambda _c: {}
        action._customized_card = lambda _img: False
        action._list_image = lambda _c: (list_calls.__setitem__(0, list_calls[0] + 1), object())[1]
        action._empty_cell = lambda _img, pos: pos in empty_set
        action._disabled_cell = lambda _img, pos: pos in disabled_set
        action._wait_stable_name = lambda _c: (object(), names_by_pos.get(clicks[-1], "其他卡+"))

        def fake_scroll(_c, direction):
            delta = next(down_iter, 0) if direction > 0 else -action._list_offset
            swipes.append(direction)
            action._list_offset += delta
            return delta

        action._scroll_list = fake_scroll
        return action, ctx, clicks, swipes, list_calls

    def test_stops_immediately_on_empty_cell_after_scroll_without_bottom_probe(self):
        # 12 张满首屏 + 第 4 行第 1 列为基本卡、第 2 列空位 -> 遇空位即停，不做第 2 次 delta=0 探底，也不查第 3/4 列
        row4_y = EXCHANGE_CLS.ROW_CENTER_Y0 + 3 * EXCHANGE_CLS.ROW_PITCH - 134  # 1001
        empty_pos = (EXCHANGE_CLS.COLUMN_X[1], row4_y)
        basic_pos = (EXCHANGE_CLS.COLUMN_X[0], row4_y)
        action, ctx, clicks, swipes, list_calls = self._build_exchange(
            deltas=[134, 0],
            names_by_pos={basic_pos: "落ち着きの基本"},
            empty_positions={empty_pos, (EXCHANGE_CLS.COLUMN_X[2], row4_y), (EXCHANGE_CLS.COLUMN_X[3], row4_y)},
        )
        with patch.object(SWAP_CLS, "_delete_card_exchange_count", 0), \
                patch.object(COMMON.time, "sleep"), \
                patch.object(action, "_confirm_exchange", return_value=True) as confirm:
            self.assertTrue(action.run(ctx, None))

        confirm.assert_called_once()
        self.assertEqual(swipes, [1])
        self.assertNotIn(empty_pos, clicks)
        self.assertEqual(clicks[-1], basic_pos)
        # 1(入场检查) + 12(首屏) + 2(第4行第1列与第2列空位即止，跳过第3/4列) = 15
        self.assertEqual(list_calls[0], 15)

    def test_stops_immediately_on_disabled_cell_avoiding_row6_scroll_and_rewind(self):
        # 模拟 Day 1 场景：基本卡在第 10 格 (285, 990)，下滑 2 次 offset=268 后第 5 行第 4 列置灰 ->
        # 立即停止（省去第 6 行下滑+探底），且第 10 格仍在可视区 y=722，免回滚上滑直接复选！
        slot10 = EXCHANGE_CLS.CARD_GRID[9]  # (285, 990)
        row5_y = EXCHANGE_CLS.ROW_CENTER_Y0 + 4 * EXCHANGE_CLS.ROW_PITCH - 268  # 1013
        disabled_pos = (EXCHANGE_CLS.COLUMN_X[3], row5_y)
        reselect_pos = (slot10[0], slot10[1] - 268)  # (285, 722) in ROW_CLICK_RANGE (674, 1048)
        action, ctx, clicks, swipes, _ = self._build_exchange(
            deltas=[134, 134, 134, 0],
            names_by_pos={slot10: "落ち着きの基本", reselect_pos: "落ち着きの基本"},
            disabled_positions={disabled_pos},
        )
        with patch.object(SWAP_CLS, "_delete_card_exchange_count", 0), \
                patch.object(COMMON.time, "sleep"), \
                patch.object(action, "_confirm_exchange", return_value=True) as confirm:
            self.assertTrue(action.run(ctx, None))

        confirm.assert_called_once()
        # 仅 2 次下滑，无第 3 次下滑，无 -1 回滚上滑
        self.assertEqual(swipes, [1, 1])
        self.assertNotIn(disabled_pos, clicks)
        self.assertEqual(clicks[-1], reselect_pos)

    def test_post_click_disabled_also_triggers_scroll_early_stop(self):
        # 即使点前未判灰、点后截图确认置灰，也必须立即终止后续下滑探测
        row4_y = EXCHANGE_CLS.ROW_CENTER_Y0 + 3 * EXCHANGE_CLS.ROW_PITCH - 134
        target_col = (EXCHANGE_CLS.COLUMN_X[0], row4_y)
        post_disabled_img = object()
        action, ctx, clicks, swipes, _ = self._build_exchange(
            deltas=[134, 134, 0],
            names_by_pos={EXCHANGE_CLS.CARD_GRID[0]: "落ち着きの基本"},
        )
        action._disabled_cell = lambda img, pos: img is post_disabled_img and pos == target_col
        action._wait_stable_name = lambda _c: (
            (post_disabled_img, "眠気")
            if clicks[-1] == target_col
            else (object(), "落ち着きの基本" if clicks[-1] == EXCHANGE_CLS.CARD_GRID[0] else "其他卡+")
        )
        with patch.object(SWAP_CLS, "_delete_card_exchange_count", 0), \
                patch.object(COMMON.time, "sleep"), \
                patch.object(action, "_confirm_exchange", return_value=True) as confirm:
            self.assertTrue(action.run(ctx, None))

        confirm.assert_called_once()
        # 第 1 次下滑见点后置灰立即停滑（随后仅 -1 回滚选首格）
        self.assertEqual(swipes, [1, -1])

    def test_scroll_early_stop_still_runs_second_pass_when_recorded_a_missing(self):
        # 两次扫描模式（recorded_a 激活）：第 1 轮在滚动行遇空位早停后，仍回顶执行第 2 轮扫描
        row4_y = EXCHANGE_CLS.ROW_CENTER_Y0 + 3 * EXCHANGE_CLS.ROW_PITCH - 134
        empty_pos = (EXCHANGE_CLS.COLUMN_X[0], row4_y)
        action, ctx, clicks, swipes, _ = self._build_exchange(
            deltas=[134, 0, 134, 0],
            names_by_pos={EXCHANGE_CLS.CARD_GRID[0]: "落ち着きの基本"},
            empty_positions={empty_pos},
        )
        # 重写 _scroll_list 支持两轮下滑各返回 134
        down_values = iter([134, 134])

        def fake_scroll(_c, direction):
            delta = next(down_values, 0) if direction > 0 else -action._list_offset
            swipes.append(direction)
            action._list_offset += delta
            return delta

        action._scroll_list = fake_scroll
        action._replacement_targets = lambda _c: ["首次换入卡A", action.TARGET]
        with patch.object(SWAP_CLS, "_tracked_swap_enabled", return_value=True), \
                patch.object(SWAP_CLS, "_delete_card_swap_matches_task", return_value=True), \
                patch.object(SWAP_CLS, "_delete_card_exchange_count", 1), \
                patch.object(SWAP_CLS, "_delete_card_a", "首次换入卡A"), \
                patch.object(COMMON.time, "sleep"), \
                patch.object(action, "_confirm_exchange", return_value=True) as confirm:
            self.assertTrue(action.run(ctx, None))

        confirm.assert_called_once()
        # 第1轮下滑1次遇空即停 -> 回顶(-1) -> 第2轮下滑1次遇空即停 -> 回顶选首格(-1)
        self.assertEqual(swipes, [1, -1, 1, -1])


class DeckSettledAndReselectSpeedTests(unittest.TestCase):
    """P2(deck)：_settled_list_image 先拍首帧再睡 0.25s；支给/换卡回点补记 _scan_click_at。"""

    def test_settled_list_image_captures_first_frame_before_sleep_with_mad_guard(self):
        for cls, stop_exc, poll_attr in (
            (EXCHANGE_CLS, DECK._ExchangeStopped, "SCROLL_SETTLE_POLL_INTERVAL"),
            (DELETE_CLS, COMMON.HifTaskStopped, "POLL_INTERVAL"),
        ):
            with self.subTest(cls=cls.__name__):
                still_a = _blank_720p(60)
                still_b = _blank_720p(61)  # MAD = 1.0 <= 2.5
                moving = _blank_720p(140)  # MAD = 80.0 > 2.5
                ctx = NS(tasker=NS(stopping=False))

                # 1) 滚动已稳态：先拍第 1 帧(t=0) -> 睡 1 次 0.25s -> 拍第 2 帧(t=0.25) -> 立即返回
                action = cls()
                frames = iter([still_a, still_b])
                action._list_image = lambda _c: next(frames)
                with _virtual_clock(100.0) as clock:
                    res = action._settled_list_image(ctx)
                    elapsed = clock[0] - 100.0
                self.assertIs(res, still_b)
                self.assertAlmostEqual(elapsed, getattr(cls, poll_attr), places=6)

                # 2) 首两帧仍在惯性移动（MAD > 2.5），第 2/3 帧才静止 -> 耗时 0.50s，双帧稳态校验完好
                action2 = cls()
                frames2 = iter([moving, still_a, still_b])
                action2._list_image = lambda _c: next(frames2)
                with _virtual_clock(200.0) as clock:
                    res2 = action2._settled_list_image(ctx)
                    elapsed2 = clock[0] - 200.0
                self.assertIs(res2, still_b)
                self.assertAlmostEqual(elapsed2, 2.0 * getattr(cls, poll_attr), places=6)

                # 3) 持续未稳定 + noop sleep + 冻结时钟 -> 逻辑超时不死循环，返回末帧
                action3 = cls()
                toggle = [0]

                def oscillating(_c):
                    toggle[0] += 1
                    return _blank_720p(40 if toggle[0] % 2 else 180)

                action3._list_image = oscillating
                with patch.object(DECK.time, "monotonic", return_value=300.0), \
                        patch.object(COMMON.time, "monotonic", return_value=300.0), \
                        patch.object(COMMON.time, "sleep", return_value=None):
                    res3 = action3._settled_list_image(ctx)
                self.assertIsNotNone(res3)
                self.assertEqual(toggle[0], 9)  # t=0 + 8*0.25s = 2.0s

                # 4) _list_image 返回 None -> 0 次等待直接返 None
                action4 = cls()
                action4._list_image = lambda _c: None
                with _virtual_clock(400.0) as clock:
                    self.assertIsNone(action4._settled_list_image(ctx))
                    self.assertEqual(clock[0], 400.0)

                # 5) 停止请求 -> 立即抛对应中断异常
                action5 = cls()
                action5._list_image = lambda _c: moving
                stop_ctx = NS(tasker=NS(stopping=True))
                with self.assertRaises(stop_exc):
                    action5._settled_list_image(stop_ctx)

    def test_supply_reselect_records_scan_click_at_and_avoids_redundant_075s_wait(self):
        slots = list(SUPPLY_CLS.SUPPLY_CARD_SLOTS)
        plain = _blank_720p(60)
        selected = _blank_720p(60)
        _paint_orange_corners(selected, slots[0])

        action = SUPPLY_CLS()
        clicked = [False]
        ocr_reads = []
        click_delays = []

        def fake_click_running(_ctx, x, y, *, delay=0.0, source_size=None):
            clicked[0] = True
            click_delays.append(((x, y), delay))
            COMMON.time.sleep(delay)
            return True

        def fake_rec(_node, _img, pipeline_override=None):
            roi = (pipeline_override or {}).get("ProduceHIF__ProduceRecognitionScore", {}).get("roi")
            if roi == SUPPLY_CLS.CARD_NAME_ROI:
                ocr_reads.append(1)
                return _make_ocr_reco("静かな意志", [160, 495, 220, 32])
            return NS(hit=False, filtered_results=[])

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: selected if clicked[0] else plain))
                ),
            ),
            run_recognition=fake_rec,
        )
        with _virtual_clock(500.0) as clock, \
                patch.object(COMMON, "click_running", side_effect=fake_click_running):
            verified = action._reselect_and_verify_supply_slot(
                ctx, SWAP_CLS(), slots[0], slots, expected_name="静かな意志", expected_upgraded=False
            )
            elapsed = clock[0] - 500.0

        self.assertEqual(verified, "静かな意志")
        self.assertEqual(click_delays, [(slots[0], 1.0)])
        # 补记 _scan_click_at 后：1.0s 点击延迟已满足 >=0.75s 安全窗，仅需 3 帧稳态确认 (1.0 + 2*0.12 = 1.24s)
        self.assertEqual(len(ocr_reads), 3)
        self.assertAlmostEqual(elapsed, 1.24, places=6)
        self.assertIsNone(action._scan_click_at)

        # 停止路径清理 _scan_click_at
        action_stop = SUPPLY_CLS()
        stop_ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: plain))),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
        )
        action_stop._click = lambda c, _pos: setattr(c.tasker, "stopping", True)
        self.assertIsNone(
            action_stop._reselect_and_verify_supply_slot(
                stop_ctx, SWAP_CLS(), slots[0], slots, expected_name="静かな意志", expected_upgraded=False
            )
        )
        self.assertIsNone(action_stop._scan_click_at)
        self.assertEqual(action_stop._scan_click_delay, 0.0)

    def test_card_swap_reselect_records_scan_click_at_and_avoids_redundant_075s_wait(self):
        slots = list(SWAP_CLS.CARD_SLOTS)
        plain = _blank_720p(60)
        selected = _blank_720p(60)
        _paint_orange_corners(selected, slots[0])

        action = SWAP_CLS()
        clicked = [False]
        ocr_reads = []
        click_delays = []

        def fake_click_running(_ctx, x, y, *, delay=0.0, source_size=None):
            clicked[0] = True
            click_delays.append(((x, y), delay))
            COMMON.time.sleep(delay)
            return True

        def fake_rec(_node, _img, pipeline_override=None):
            roi = (pipeline_override or {}).get("ProduceHIF__ProduceRecognitionScore", {}).get("roi")
            if roi == SWAP_CLS.NAME_ROI:
                ocr_reads.append(1)
                return _make_ocr_reco("意地", [200, 510, 120, 32])
            return NS(hit=False, filtered_results=[])

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: selected if clicked[0] else plain))
                ),
            ),
            run_recognition=fake_rec,
        )
        with _virtual_clock(600.0) as clock, \
                patch.object(COMMON, "click_running", side_effect=fake_click_running):
            verified = action._reselect_and_verify_candidate(
                ctx, slots[0], slots, expected_name="意地", expected_upgraded=False
            )
            elapsed = clock[0] - 600.0

        self.assertEqual(verified, "意地")
        self.assertEqual(click_delays, [(slots[0], 0.8)])
        # 0.8s 点击延迟已满足 >=0.75s，仅需 3 帧稳态确认 (0.8 + 2*0.12 = 1.04s)
        self.assertEqual(len(ocr_reads), 3)
        self.assertAlmostEqual(elapsed, 1.04, places=6)
        self.assertIsNone(action._scan_click_at)


class ShopRefreshPassthroughTests(unittest.TestCase):
    """P1-2：中场刷新 2 帧稳态透传 (points, image) 免重复 _wait_shop_points；超时/异常强制回退。"""

    def test_normal_two_frame_steady_refresh_reuses_points_and_image_skipping_wait_shop_points(self):
        frame_r1 = _blank_720p(40)
        frame_r2 = _blank_720p(40)
        frame_r2[700:815, 380:650] = 200  # 货架显著变化且稳态

        action = CONSULT_CLS()
        action._buy_custom_end_drinks_enabled = lambda _c: True
        action._drink_fallback_buy_enabled = lambda _c: False
        action._drink_reserve_points = lambda _c: 0
        action._v2_drinks_view = lambda _c: ("集中", None)

        round_idx = [0]
        # R1 初始读余额走 _wait_shop_points (580, 580)；刷新后进入 _wait_after_custom_end_refresh：
        # 模拟实机滚动序列 579 -> 572 -> 570 -> 570（必须拒绝 579->572 和 572->570，在 570==570 才达成稳态透传）
        refresh_pts_seq = iter([579, 572, 570, 570])
        refresh_pts_reads = []
        wait_pts_calls = []
        seen_prescreen_images = []
        seen_cost_images = []
        seen_points = []
        orig_wait_pts = action._wait_shop_points
        orig_read_cost = action._read_refresh_cost

        def tracked_wait_pts(ctx, img, interval=False):
            wait_pts_calls.append(round_idx[0])
            return orig_wait_pts(ctx, img, interval=interval)

        def tracked_read_cost(ctx, img):
            seen_cost_images.append(img)
            return orig_read_cost(ctx, img)

        def fake_read_pts(_c, img, interval=False):
            if round_idx[0] == 0:
                return 580
            val = next(refresh_pts_seq, 570)
            refresh_pts_reads.append(val)
            return val

        def fake_invoke(_c, _slots, _prio, available_points, _reserve, *, prescreen_image=None, **_kw):
            seen_points.append(available_points)
            seen_prescreen_images.append(prescreen_image)
            return None

        def fake_rec(_node, _img, pipeline_override=None):
            roi = (pipeline_override or {}).get("ProduceHIF__ProduceRecognitionScore", {}).get("roi")
            if roi == action.CUSTOM_END_REFRESH_COST_ROI:
                # R1 刷新费 10P（580-10 >= 50 放行）；R2 刷新费 530P（570-530=40 < 50 停刷）
                cost = 10 if round_idx[0] == 0 else 530
                return _make_ocr_reco(str(cost), [103, 1095, 37, 28])
            return NS(hit=False, filtered_results=[])

        def fake_click_running(_ctx, x, y, *, delay=0.0, source_size=None):
            if (x, y) == action.CUSTOM_END_REFRESH_POS:
                round_idx[0] += 1
            COMMON.time.sleep(delay)
            return True

        action._wait_shop_points = tracked_wait_pts
        action._read_shop_points = fake_read_pts
        action._read_refresh_cost = tracked_read_cost
        action._invoke_select_shop_drink = fake_invoke

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(
                        wait=lambda: NS(get=lambda: frame_r1 if round_idx[0] == 0 else frame_r2)
                    )
                ),
            ),
            run_recognition=fake_rec,
        )
        with _virtual_clock(100.0), \
                patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星水"]), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                patch.object(COMMON, "click_running", side_effect=fake_click_running):
            action.buy_custom_end_drinks(ctx)

        # R1 调过 1 次 _wait_shop_points，R2 复用刷新稳态透传结果，跳过冗余 _wait_shop_points！
        self.assertEqual(wait_pts_calls, [0])
        self.assertEqual(refresh_pts_reads, [579, 572, 570, 570])
        self.assertEqual(seen_points, [580, 570])
        self.assertEqual(len(seen_prescreen_images), 2)
        self.assertIs(seen_prescreen_images[0], frame_r1)
        self.assertIs(seen_prescreen_images[1], frame_r2)
        self.assertEqual(len(seen_cost_images), 2)
        self.assertIs(seen_cost_images[0], frame_r1)
        self.assertIs(seen_cost_images[1], frame_r2)

    def test_timeout_or_invalid_points_never_passthrough_and_force_wait_shop_points(self):
        before = _blank_720p(40)
        after = _blank_720p(40)
        after[700:815, 380:650] = 200

        cases = [
            ("timeout_no_change", lambda _i: before, [300] * 20),
            ("steady_but_pts_none", lambda _i: after, [None, None, None]),
            ("steady_but_pts_not_dropped", lambda _i: after, [300, 300, 300]),
            ("steady_but_single_frame_ocr", lambda _i: after, [None, 290, 290]),
        ]
        for label, frame_fn, pts_values in cases:
            with self.subTest(case=label):
                action = CONSULT_CLS()
                pts_iter = iter(pts_values)
                frame_idx = [0]
                action._read_shop_points = lambda _c, _img, interval=False: next(pts_iter, pts_values[-1])

                def next_frame():
                    idx = frame_idx[0]
                    frame_idx[0] += 1
                    return frame_fn(idx)

                ctx = NS(
                    tasker=NS(
                        stopping=False,
                        controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=next_frame))),
                    )
                )
                with _virtual_clock(200.0):
                    ok = action._wait_after_custom_end_refresh(ctx, before, 300)
                self.assertTrue(ok)
                self.assertIsNone(action._last_refresh_stable_state)

        # 端到端验证：超时分支在下一轮必须重新调用完整 _wait_shop_points
        action_e2e = CONSULT_CLS()
        action_e2e._buy_custom_end_drinks_enabled = lambda _c: True
        action_e2e._drink_fallback_buy_enabled = lambda _c: False
        action_e2e._drink_reserve_points = lambda _c: 0
        action_e2e._v2_drinks_view = lambda _c: ("集中", None)
        action_e2e._select_priority_shop_drink = lambda *_a, **_kw: None
        wait_pts_calls = [0]
        refreshed = [0]

        def fake_wait_pts(_c, img, interval=False):
            wait_pts_calls[0] += 1
            action_e2e._last_points_image = img
            # R1=300, R2=300(第1次未降), R3=300(第2次未降停刷)
            return 300

        action_e2e._wait_shop_points = fake_wait_pts
        action_e2e._read_shop_points = lambda *_a, **_kw: 300

        def fake_click_running(_ctx, x, y, *, delay=0.0, source_size=None):
            if (x, y) == action_e2e.CUSTOM_END_REFRESH_POS:
                refreshed[0] += 1
            COMMON.time.sleep(delay)
            return True

        ctx_e2e = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: before))),
            ),
            run_recognition=lambda *_a, **_kw: NS(hit=False, filtered_results=[]),
        )
        with _virtual_clock(300.0), \
                patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星水"]), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                patch.object(COMMON, "click_running", side_effect=fake_click_running):
            action_e2e.buy_custom_end_drinks(ctx_e2e)

        # 每次刷新超时后均回退执行完整 _wait_shop_points（R1 + 2 次刷新后复检 = 3 次）
        self.assertEqual(refreshed[0], 2)
        self.assertEqual(wait_pts_calls[0], 3)


class ShopPostExchangeSafeRetryTests(unittest.TestCase):
    """P2(shop)：安全区坐标 + 金光浮层退场后最多 2 次有界间隔补点（防 3+ 被动卡超时）。"""

    def test_continue_pos_avoids_shelf_and_topbar_and_redline_constants_untouched(self):
        cx, cy = CONSULT_CLS.CUSTOM_END_CONTINUE_POS
        self.assertNotEqual((cx, cy), (360, 640))
        self.assertEqual(cx, 360)
        # 避开顶栏 (y<=170) 与上下两排商品槽 (y>=450)
        self.assertGreater(cy, 170)
        self.assertLess(cy, 450)
        # 严守 #417 驳回红线常量不变
        self.assertEqual(CONSULT_CLS.SHOP_FINISH_ONLY_MIN_DELAY, 1.0)
        self.assertEqual(CONSULT_CLS.DRINK_DETAIL_WAIT, 1.5)
        self.assertEqual(CONSULT_CLS.CUSTOM_END_POST_EXCHANGE_DELAY, 3.0)
        self.assertEqual(CONSULT_CLS.CUSTOM_END_POST_EXCHANGE_RETRY_TAP_AFTER, 1.5)
        self.assertEqual(CONSULT_CLS.CUSTOM_END_POST_EXCHANGE_MAX_RETRY_TAPS, 2)
        self.assertEqual(EXCHANGE_CLS.SCAN_CLICK_DELAY, 0.35)

    def test_three_plus_passives_after_overlay_exit_recover_on_second_bounded_safe_retry(self):
        overlay_frame = _blank_720p(70)
        passive_frame = _blank_720p(170)  # diff=100 >= 15，金光浮层已退场但顶栏被被动横幅占住
        shop_frame = _blank_720p(210)

        action = CONSULT_CLS()
        taps: list[tuple[tuple[int, int], float]] = []
        stage = ["overlay"]

        def fake_click(_c, pos, delay=None):
            taps.append((pos, round(clock[0] - 400.0, 2)))
            if len(taps) == 1:
                stage[0] = "passive"  # 首点已关金光浮层，进入 3+ 张买饮被动横幅
            elif len(taps) == 3:
                stage[0] = "shop"  # 第 2 次补点后被动横幅结束，恢复商店主界面
            COMMON.time.sleep(delay or 0.0)

        def get_frame():
            if stage[0] == "overlay":
                return overlay_frame
            if stage[0] == "passive":
                return passive_frame
            return shop_frame

        action._click = fake_click
        action._shop_main_visible = lambda _c, img: img is shop_frame
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=get_frame))),
            )
        )
        with _virtual_clock(400.0) as clock:
            self.assertTrue(action._wait_after_custom_end_exchange(ctx))
            total_elapsed = clock[0] - 400.0

        # 1 次首点 + 2 次有界安全区补点，全部落在上方安全区，零触碰 (360, 640)
        self.assertEqual(len(taps), 3)
        self.assertTrue(all(pos == CONSULT_CLS.CUSTOM_END_CONTINUE_POS for pos, _ in taps))
        self.assertTrue(all(pos != (360, 640) for pos, _ in taps))
        # 两次补点之间有界间隔 >= EXITED_RETRY_AFTER + CONTINUE_DELAY (1.25s)
        self.assertGreaterEqual(taps[2][1] - taps[1][1], CONSULT_CLS.CUSTOM_END_POST_EXCHANGE_EXITED_RETRY_AFTER)
        self.assertLess(total_elapsed, 4.5)

    def test_retry_caps_strictly_at_two_when_exited_and_one_when_stuck_on_overlay(self):
        overlay_frame = _blank_720p(70)
        passive_frame = _blank_720p(170)

        # 场景 A：金光已退场但始终未回商店 -> 最多 1 首点 + 2 补点 = 3 击，超时 5.0s 返回 False
        action_exited = CONSULT_CLS()
        taps_exited = []
        after_first = [False]

        def click_exited(_c, pos, delay=None):
            taps_exited.append(pos)
            after_first[0] = True
            COMMON.time.sleep(delay or 0.0)

        action_exited._click = click_exited
        action_exited._shop_main_visible = lambda *_a: False
        ctx_exited = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(
                        wait=lambda: NS(get=lambda: passive_frame if after_first[0] else overlay_frame)
                    )
                ),
            )
        )
        with _virtual_clock(500.0):
            self.assertFalse(action_exited._wait_after_custom_end_exchange(ctx_exited))
        self.assertEqual(len(taps_exited), 3)

        # 场景 B：始终停留在金光浮层未退场 -> 保持保守上限 1 首点 + 1 补点 = 2 击，超时返回 False
        action_stuck = CONSULT_CLS()
        taps_stuck = []
        action_stuck._click = lambda _c, pos, delay=None: (
            taps_stuck.append((pos, round(clock[0] - 600.0, 2))),
            COMMON.time.sleep(delay or 0.0),
        )
        action_stuck._shop_main_visible = lambda *_a: False
        ctx_stuck = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: overlay_frame))),
            )
        )
        with _virtual_clock(600.0) as clock:
            self.assertFalse(action_stuck._wait_after_custom_end_exchange(ctx_stuck))
        self.assertEqual(len(taps_stuck), 2)
        self.assertGreaterEqual(taps_stuck[1][1] - taps_stuck[0][1], CONSULT_CLS.CUSTOM_END_POST_EXCHANGE_RETRY_TAP_AFTER)

        # 场景 C：单帧闪烁偏离后立即回到金光浮层 -> 连续退出帧计数归零，不误放宽至 2 次补点
        action_glitch = CONSULT_CLS()
        taps_glitch = []
        poll_count = [0]
        action_glitch._click = lambda _c, pos, delay=None: (
            taps_glitch.append(pos),
            COMMON.time.sleep(delay or 0.0),
        )
        action_glitch._shop_main_visible = lambda *_a: False

        def glitch_frame():
            poll_count[0] += 1
            # Phase 1 两帧 overlay_frame，Phase 2 仅单帧闪烁 passive_frame 后恢复 overlay_frame
            return passive_frame if poll_count[0] == 3 else overlay_frame

        ctx_glitch = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=glitch_frame))),
            )
        )
        with _virtual_clock(700.0):
            self.assertFalse(action_glitch._wait_after_custom_end_exchange(ctx_glitch))
        self.assertEqual(len(taps_glitch), 2)


if __name__ == "__main__":
    unittest.main()
