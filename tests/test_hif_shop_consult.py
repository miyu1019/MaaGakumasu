"""相谈商店动态货架等待、读价跳过余额不足、连购只读稳态等待与模板路径测试。"""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from test_hif_behavior import COMMON, PRODUCE, hif_patch


def _shop_frame(bright_shelf: bool = True, brightness: int = 230):
    frame = np.full((1280, 720, 3), 60, dtype=np.uint8)
    if bright_shelf:
        frame[765:835, 80:640] = brightness
    return frame


class ShopConsultEnhancementsTest(unittest.TestCase):
    def test_dynamic_shelf_ready_accelerates_on_real_720p_frames(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        clock = [0.0]
        frame = _shop_frame(bright_shelf=True)
        context = NS(tasker=NS(stopping=False))
        action._shop_visible = lambda _c, _img: True

        with hif_patch("_hif_nonbattle_screencap", return_value=frame), \
                hif_patch("np", np), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)):
            self.assertTrue(action._wait_for_shop_ready(context, finish_only=False))

        self.assertGreaterEqual(clock[0], action.SHOP_READY_MIN_DELAY)
        self.assertLess(clock[0], 3.0)

    def test_dynamic_shelf_ready_waits_for_dark_animation_before_finishing(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        clock = [0.0]
        dark = _shop_frame(bright_shelf=False)
        ready = _shop_frame(bright_shelf=True)
        context = NS(tasker=NS(stopping=False))
        action._shop_visible = lambda _c, _img: True

        with hif_patch("_hif_nonbattle_screencap", side_effect=lambda _c: ready if clock[0] >= 3.0 else dark), \
                hif_patch("np", np), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)):
            self.assertTrue(action._wait_for_shop_ready(context, finish_only=False))

        self.assertGreaterEqual(clock[0], 3.4)
        self.assertLess(clock[0], 5.0)

    def test_read_slot_price_handles_normal_and_sale_rightmost_price(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        pos = action.DRINK_SLOTS[0]

        ctx_normal = NS(
            tasker=NS(stopping=False),
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[NS(text="70", box=[100, 795, 40, 26])]),
        )
        self.assertEqual(action._read_slot_price(ctx_normal, object(), pos), 70)

        # SALE：左侧原价 100，右侧折后现价 50
        ctx_sale = NS(
            tasker=NS(stopping=False),
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[
                NS(text="100", box=[75, 795, 42, 24]),
                NS(text="50", box=[135, 795, 36, 26]),
            ]),
        )
        self.assertEqual(action._read_slot_price(ctx_sale, object(), pos), 50)

        ctx_empty = NS(
            tasker=NS(stopping=False),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
        )
        self.assertIsNone(action._read_slot_price(ctx_empty, object(), pos))

    def test_run_shop_skips_unaffordable_top_drink_and_buys_affordable_lower_rank(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        action._shop_finish_guard_active = lambda: False
        action._buy_drinks_enabled = lambda _c: True
        action._delete_card_enabled = lambda _c: False

        slots = action.DRINK_SLOTS
        # 第 1 格 100P（买不起），第 2 格 50P（买得起）；买完第 2 格后余额剩 10P 结束
        slot_names = {slots[0]: "初星スペシャル青汁", slots[1]: "初星水", slots[2]: "烏龍茶", slots[3]: "ほっと緑茶"}
        slot_prices = {slots[0]: 100, slots[1]: 50, slots[2]: 60, slots[3]: 60}
        bought = []
        points_state = [60]
        redeemed = set()
        clicks = []

        context = NS(
            tasker=NS(stopping=False, controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: _shop_frame(True))),
                post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
            )),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
        )

        def fake_read_drink(_c, pos, _idx):
            if pos in redeemed:
                return "", None
            return slot_names[pos], _shop_frame(True)

        action._read_shop_drink = fake_read_drink
        action._read_shop_points = lambda _c, _img: points_state[0]
        action._read_slot_price = lambda _c, _img, pos: slot_prices[pos]
        action._shop_visible = lambda _c, _img: True

        def fake_exchange(_c, _img, roi, _exp, _fb, label, **_kw):
            if label == "交换する":
                bought.append(slots[1])
                redeemed.add(slots[1])
                points_state[0] -= 50
            elif label == "终了":
                clicks.append(("finish",))

        action._click_ocr_or_fallback = fake_exchange
        action._confirm_exchange = lambda _c: True

        with hif_patch("_hif_drink_priority_names", return_value=["初星スペシャル青汁", "初星水"]), \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                hif_patch("np", np), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run_shop(context, wait_for_ready=False))

        # 必须成功购买第 2 格 初星水，且连购等待绝不盲点 (360, 640)
        self.assertEqual(bought, [slots[1]])
        self.assertNotIn((360, 640), clicks)
        self.assertIn(("finish",), clicks)

    def test_post_purchase_wait_is_strictly_read_only(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        clicks = []
        context = NS(tasker=NS(stopping=False, controller=NS(
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
        )))
        frame = _shop_frame(True)
        action._shop_visible = lambda _c, _img: True
        with hif_patch("_hif_nonbattle_screencap", return_value=frame), \
                hif_patch("np", np), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._wait_after_consult_exchange(context))
        self.assertEqual(clicks, [])

    def test_heal_plus_template_uses_deduplicated_root_path(self):
        captured = []

        def run_rec(_node, _img, pipeline_override=None):
            captured.append(pipeline_override)
            return NS(hit=True, box=[580, 930, 30, 30])

        pos = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto._heal_plus_pos(NS(run_recognition=run_rec), object())
        self.assertEqual(pos, (595, 945))
        self.assertEqual(captured[0]["ProduceHIF__ProduceRecognitionScore"]["template"], "shopping_plus.png")

    def test_shop_points_support_four_digits_comma_and_interval_roi(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        seen_overrides = []

        def make_ctx(results):
            def run_rec(_node, _img, pipeline_override=None):
                seen_overrides.append(pipeline_override["ProduceHIF__ProduceRecognitionScore"])
                return NS(hit=True, filtered_results=results)
            return NS(tasker=NS(stopping=False), run_recognition=run_rec)

        # 相谈商店四位数与千分位逗号（ROI [320, 100, 130, 54]）
        self.assertEqual(
            action._read_shop_points(make_ctx([NS(text="1,250", box=[340, 108, 86, 32])]), object()),
            1250,
        )
        self.assertEqual(seen_overrides[-1]["roi"], [320, 100, 130, 54])
        self.assertEqual(seen_overrides[-1]["expected"], action.SHOP_POINTS_OCR_EXPECTED)
        self.assertEqual(action.SHOP_POINTS_EXPECTED, r"^[0-9]+(?:,[0-9]{3})*$")

        self.assertEqual(
            action._read_shop_points(make_ctx([NS(text="1050", box=[345, 108, 76, 32])]), object()),
            1050,
        )
        # 拆分逗号片段（1 + , + 250）及全角逗号
        self.assertEqual(
            action._read_shop_points(
                make_ctx([
                    NS(text="1", box=[340, 106, 18, 32]),
                    NS(text=",", box=[358, 126, 8, 12]),
                    NS(text="250", box=[366, 106, 56, 32]),
                ]),
                object(),
            ),
            1250,
        )
        self.assertEqual(
            action._read_shop_points(make_ctx([NS(text="１，２５０", box=[340, 108, 86, 32])]), object()),
            1250,
        )
        # 非法千分位或 6 位串行拼接仍拒绝
        self.assertIsNone(action._read_shop_points(make_ctx([NS(text="1,25", box=[340, 108, 70, 32])]), object()))
        self.assertIsNone(action._read_shop_points(make_ctx([NS(text="143120", box=[340, 108, 86, 32])]), object()))

        # 中场商店（interval=True）使用上移 ROI [320, 80, 130, 60]，y=82..112 的高位置余额须命中
        high_interval_pts = [NS(text="1,250", box=[340, 82, 86, 28])]
        self.assertIsNone(action._read_shop_points(make_ctx(high_interval_pts), object(), interval=False))
        self.assertEqual(action._read_shop_points(make_ctx(high_interval_pts), object(), interval=True), 1250)
        self.assertEqual(seen_overrides[-1]["roi"], [320, 80, 130, 60])

    def test_shop_points_per_box_ocr_expected_preserves_split_comma_and_fullwidth(self):
        import re

        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()

        def make_filtering_ctx(raw_results):
            def run_rec(_node, _img, pipeline_override=None):
                pattern = pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"]
                filtered = [item for item in raw_results if re.search(pattern, item.text)]
                return NS(hit=bool(filtered), filtered_results=filtered)
            return NS(tasker=NS(stopping=False), run_recognition=run_rec)

        cases = (
            # 拆框 ["1,", "250"] 不可丢弃 "1," 误读成 250
            ([NS(text="1,", box=[340, 106, 26, 32]), NS(text="250", box=[366, 106, 56, 32])], 1250),
            # 拆框 ["1", ",", "250"] 保留逗号并正确跨逗号对齐合并
            (
                [
                    NS(text="1", box=[340, 106, 18, 32]),
                    NS(text=",", box=[358, 126, 8, 12]),
                    NS(text="250", box=[366, 106, 56, 32]),
                ],
                1250,
            ),
            # 全角数字与全角逗号单框/拆框均通过底层过滤并 NFKC 归一化
            ([NS(text="１，２５０", box=[340, 108, 86, 32])], 1250),
            (
                [
                    NS(text="１", box=[340, 106, 18, 32]),
                    NS(text="，", box=[358, 126, 8, 12]),
                    NS(text="２５０", box=[366, 106, 56, 32]),
                ],
                1250,
            ),
            # 干扰词 "P" 被底层 expected 滤除不影响余额；孤立前导逗号被最终正则拒收
            ([NS(text="P", box=[322, 108, 14, 28]), NS(text="1,250", box=[340, 108, 86, 32])], 1250),
            ([NS(text=",", box=[350, 126, 8, 12]), NS(text="250", box=[358, 106, 56, 32])], None),
        )
        for raw, expected in cases:
            with self.subTest(texts=[item.text for item in raw], expected=expected):
                self.assertEqual(action._read_shop_points(make_filtering_ctx(raw), object()), expected)

    def test_custom_end_drink_slots_decoupled_at_y757_and_interval_price_roi_uncropped(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        self.assertEqual(action.DRINK_SLOTS, [(128, 730), (282, 730), (437, 730), (592, 730)])
        self.assertEqual(action.CUSTOM_END_DRINK_SLOTS, [(437, 757), (597, 757)])

        # 中场下排右两格：非 SALE 读 [x+24, y+132, 104, 35]（y=826..861），SALE 右切 [x+68, y+132, 60, 35]
        for pos, expected_box_xy in (((437, 757), (374, 694)), ((597, 757), (534, 694))):
            bx, by = expected_box_xy
            calls = []

            def run_normal(_node, _img, pipeline_override=None):
                cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                calls.append(cfg)
                if cfg["roi"] == [bx + 24, by + 112, 104, 23]:
                    return NS(hit=False, filtered_results=[])
                return NS(hit=True, filtered_results=[NS(text="80", box=[bx + 50, by + 136, 40, 26])])

            ctx_normal = NS(tasker=NS(stopping=False), run_recognition=run_normal)
            self.assertEqual(action._read_slot_price(ctx_normal, object(), pos), 80)
            self.assertEqual(calls[0]["roi"], [bx + 24, by + 112, 104, 23])
            self.assertEqual(calls[1]["roi"], [bx + 24, by + 132, 104, 35])
            self.assertEqual(calls[1]["roi"][1] + calls[1]["roi"][3], 861)

            sale_calls = []

            def run_sale(_node, _img, pipeline_override=None):
                cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                sale_calls.append(cfg)
                if cfg["roi"] == [bx + 24, by + 112, 104, 23]:
                    return NS(hit=True, filtered_results=[NS(text="SALE", score=0.95, box=[bx + 28, by + 114, 52, 20])])
                # 若未右切到 [bx+68, by+132, 60, 35]，模拟原现价粘连成 "10050" 导致读价失败
                if cfg["roi"] == [bx + 68, by + 132, 60, 35]:
                    return NS(hit=True, filtered_results=[NS(text="50", box=[bx + 76, by + 136, 36, 26])])
                return NS(hit=True, filtered_results=[NS(text="10050", box=[bx + 30, by + 136, 80, 26])])

            ctx_sale = NS(tasker=NS(stopping=False), run_recognition=run_sale)
            self.assertEqual(action._read_slot_price(ctx_sale, object(), pos), 50)
            self.assertEqual(sale_calls[1]["roi"], [bx + 68, by + 132, 60, 35])

    def test_shop_slot_redeemed_matches_all_sold_out_markers(self):
        import re

        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        image = NS(shape=(1280, 720, 3))
        for marker in ("交換済み", "購入済", "購入済み", "SOLD OUT", "SOLDOUT", "売り切れ"):
            with self.subTest(marker=marker):
                self.assertIsNotNone(re.search(action.REDEEMED_EXPECTED, marker))
                captured = []

                def run_rec(_node, _img, pipeline_override=None):
                    cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                    captured.append(cfg)
                    hit = bool(re.search(cfg["expected"], marker))
                    return NS(hit=hit, filtered_results=[NS(text=marker)] if hit else [])

                ctx = NS(tasker=NS(stopping=False), run_recognition=run_rec)
                self.assertTrue(action._shop_slot_redeemed(ctx, image, action.CUSTOM_END_DRINK_SLOTS[0]))
                self.assertEqual(captured[-1]["roi"], [372, 777, 130, 55])

    def test_shelf_ready_supports_upper_strip_interval_lower_strip_and_balance_stability(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()

        # 1) 上排亮条（frame[610:680, 50:665] >230 占比 >0.12）满足上游 wait_hif_shelf 判据
        upper_only = np.full((1280, 720, 3), 60, dtype=np.uint8)
        upper_only[615:675, 60:660] = 240
        self.assertTrue(action._shop_shelf_rendered(upper_only, interval=False))
        self.assertTrue(action._shop_shelf_rendered(upper_only, interval=True))

        # 2) 中场下排亮条（842:865 仅落在中场 820:865，不在相谈 760:840）
        interval_lower = np.full((1280, 720, 3), 60, dtype=np.uint8)
        interval_lower[842:864, 60:660] = 225
        self.assertFalse(action._shop_shelf_rendered(interval_lower, interval=False))
        self.assertTrue(action._shop_shelf_rendered(interval_lower, interval=True))

        # 3) P 点区滚动期间（frame[92:137, 354:442] 帧间变化率 >=0.015）即使货架已亮也不提前放行
        clock = [0.0]
        rolling_a = upper_only.copy()
        rolling_b = upper_only.copy()
        settled = upper_only.copy()
        rolling_a[95:132, 360:435] = 240
        rolling_b[95:132, 360:435] = 40
        settled[95:132, 360:435] = 140
        tick = [0]

        def next_frame(_c):
            tick[0] += 1
            if clock[0] < 3.0:
                return rolling_a if tick[0] % 2 else rolling_b
            return settled

        context = NS(tasker=NS(stopping=False))
        action._shop_main_visible = lambda _c, _img: True
        with hif_patch("_hif_nonbattle_screencap", side_effect=next_frame), \
                hif_patch("np", np), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)):
            self.assertTrue(action._wait_for_shop_ready(context, finish_only=False, interval=True))

        # 3.0s 前余额持续抖动不得结束，3.0s 止滚并连续 3 帧稳定后（3.4s）立即放行（不退化到 10s）
        self.assertGreaterEqual(clock[0], 3.4)
        self.assertLess(clock[0], 5.0)

        # 4) 连购后只读稳态等待同样受 P 点止滚门控
        clock_post = [0.0]
        tick_post = [0]

        def next_post_frame(_c):
            tick_post[0] += 1
            if clock_post[0] < 1.0:
                return rolling_a if tick_post[0] % 2 else rolling_b
            return settled

        action._shop_visible = lambda _c, _img: True
        with hif_patch("_hif_nonbattle_screencap", side_effect=next_post_frame), \
                hif_patch("np", np), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock_post[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock_post.__setitem__(0, clock_post[0] + s)):
            self.assertTrue(action._wait_after_consult_exchange(context))
        self.assertGreaterEqual(clock_post[0], 1.25)
        self.assertLess(clock_post[0], 2.0)


if __name__ == "__main__":
    unittest.main()
