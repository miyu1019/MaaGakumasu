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


if __name__ == "__main__":
    unittest.main()
