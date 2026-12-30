"""普通饮料领取页 3 选 1（identify_supply_drink_slots）与左下持有栏逐槽识别（identify_held_bar_drinks）单元测试。"""
from collections import Counter
import importlib
import json
import pathlib
import sys
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from extensions.hif import drink_vision

ROOT = pathlib.Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "extensions/hif/catalog/hif_drink_catalog.json"
DRINK_ICON_DIR = (
    ROOT / "resource/base/image/hif/hif_drink_icons"
    if (ROOT / "resource/base/image/hif/hif_drink_icons").is_dir()
    else ROOT / "assets/resource/base/image/hif/hif_drink_icons"
)

SUPPLY_REQUIRED_KEYS = frozenset({
    "index",
    "occupied",
    "matched_name",
    "score",
    "margin",
    "second_name",
    "second_score",
    "collision_ambiguous",
    "confident",
    "reason",
})
BAR_REQUIRED_KEYS = frozenset({
    "slot",
    "occupied",
    "matched_name",
    "score",
    "margin",
    "second_name",
    "second_score",
    "collision_ambiguous",
    "confident",
    "reason",
})


class _DrinkVisionReceiveBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))["drinks"]
        cls.by_name = {d["name"]: d for d in cls.catalog}
        cls.templates = drink_vision.load_drink_templates(image_root=DRINK_ICON_DIR, catalog=cls.catalog)

    def _icon_128(self, name: str) -> np.ndarray:
        raw = cv2.imread(str(DRINK_ICON_DIR / f"{self.by_name[name]['id']}.webp"))
        self.assertIsNotNone(raw, name)
        return cv2.resize(raw, (128, 128))

    def _bar_crop_64(self, name: str) -> np.ndarray:
        raw = cv2.imread(str(DRINK_ICON_DIR / f"{self.by_name[name]['id']}.webp"))
        self.assertIsNotNone(raw, name)
        inner = cv2.resize(raw, (96, 96))[12:84, 12:84]
        return cv2.resize(inner, (64, 64))

    def _make_supply_frame(
        self,
        slot_items: list[str | np.ndarray | None],
        *,
        boxes: tuple[tuple[int, int, int, int], ...] = drink_vision.SUPPLY_DRINK_BOXES,
        size: tuple[int, int] = (720, 1280),
        bg: int = 252,
    ) -> np.ndarray:
        width, height = size
        frame = np.full((height, width, 3), bg, dtype=np.uint8)
        for box, item in zip(boxes, slot_items):
            x, y, w, h = box
            if item is None:
                frame[y : y + h, x : x + w] = 255
            elif isinstance(item, str):
                frame[y : y + h, x : x + w] = cv2.resize(self._icon_128(item), (w, h))
            else:
                frame[y : y + h, x : x + w] = cv2.resize(item, (w, h))
        return frame

    def _make_bar_frame(
        self,
        slot_items: list[str | np.ndarray | None],
        *,
        slot_y: int = drink_vision.NONBATTLE_BAR_SLOT_Y,
        slot_xs: tuple[int, ...] = drink_vision.BAR_SLOT_XS,
    ) -> np.ndarray:
        frame = np.full((1280, 720, 3), 132, dtype=np.uint8)
        for sx, item in zip(slot_xs, slot_items):
            x0 = sx + drink_vision.BAR_SLOT_INSET
            y0 = slot_y + drink_vision.BAR_SLOT_INSET
            if item is None:
                cv2.circle(frame, (x0 + 32, y0 + 32), 24, (148, 148, 148), -1)
            elif isinstance(item, str):
                frame[y0 : y0 + 64, x0 : x0 + 64] = self._bar_crop_64(item)
            else:
                frame[y0 : y0 + 64, x0 : x0 + 64] = item
        return frame

    def _assert_supply_schema(self, items: list[dict], expected_len: int) -> None:
        self.assertEqual(len(items), expected_len)
        for idx, item in enumerate(items):
            self.assertEqual(set(item.keys()), SUPPLY_REQUIRED_KEYS)
            self.assertEqual(item["index"], idx)
            self.assertIsInstance(item["occupied"], bool)
            self.assertTrue(item["matched_name"] is None or isinstance(item["matched_name"], str))
            self.assertIsInstance(item["score"], float)
            self.assertIsInstance(item["margin"], float)
            self.assertTrue(item["second_name"] is None or isinstance(item["second_name"], str))
            self.assertIsInstance(item["second_score"], float)
            self.assertIsInstance(item["collision_ambiguous"], bool)
            self.assertIsInstance(item["confident"], bool)
            self.assertIsInstance(item["reason"], str)

    def _assert_bar_schema(self, items: list[dict], expected_len: int) -> None:
        self.assertEqual(len(items), expected_len)
        for idx, item in enumerate(items):
            self.assertEqual(set(item.keys()), BAR_REQUIRED_KEYS)
            self.assertEqual(item["slot"], idx)
            self.assertIsInstance(item["occupied"], bool)
            self.assertTrue(item["matched_name"] is None or isinstance(item["matched_name"], str))
            self.assertIsInstance(item["score"], float)
            self.assertIsInstance(item["margin"], float)
            self.assertTrue(item["second_name"] is None or isinstance(item["second_name"], str))
            self.assertIsInstance(item["second_score"], float)
            self.assertIsInstance(item["collision_ambiguous"], bool)
            self.assertIsInstance(item["confident"], bool)
            self.assertIsInstance(item["reason"], str)


class TestSupplyDrinkSlotsVision(_DrinkVisionReceiveBase):
    def test_protocol_constants_match_contract(self):
        self.assertEqual(
            drink_vision.SUPPLY_DRINK_BOXES,
            ((157, 820, 128, 128), (296, 820, 128, 128), (435, 820, 128, 128)),
        )
        self.assertEqual(drink_vision.SUPPLY_PRESCREEN_MIN_SCORE, 0.82)
        self.assertEqual(drink_vision.SUPPLY_PRESCREEN_MIN_MARGIN, 0.08)
        self.assertEqual(drink_vision.SUPPLY_COLLISION_MIN_MARGIN, 0.14)
        self.assertEqual(drink_vision.SUPPLY_COLLISION_SECOND_CEIL, 0.75)

    def test_identifies_three_supply_drinks_and_proportional_scaling(self):
        targets = ["ビタミンドリンク", "初星ホエイプロテイン", "初星水"]
        frame = self._make_supply_frame(targets)
        res = drink_vision.identify_supply_drink_slots(frame, catalog=self.catalog, image_root=DRINK_ICON_DIR)
        self._assert_supply_schema(res, 3)
        for item, expected_name in zip(res, targets):
            self.assertTrue(item["occupied"], item)
            self.assertTrue(item["confident"], item)
            self.assertFalse(item["collision_ambiguous"], item)
            self.assertEqual(item["matched_name"], expected_name, item)
            self.assertGreaterEqual(item["score"], drink_vision.SUPPLY_PRESCREEN_MIN_SCORE)
            self.assertGreaterEqual(item["margin"], drink_vision.SUPPLY_PRESCREEN_MIN_MARGIN)
            self.assertEqual(item["reason"], "matched")

        # 1080×1920（1.5x）与 540×960（0.75x）等比例 9:16 帧使用默认框自动缩放到 720×1280
        for scaled_size in ((1080, 1920), (540, 960)):
            with self.subTest(scaled_size=scaled_size):
                scaled = cv2.resize(frame, scaled_size)
                scaled_res = drink_vision.identify_supply_drink_slots(
                    scaled, catalog=self.catalog, image_root=DRINK_ICON_DIR,
                )
                self._assert_supply_schema(scaled_res, 3)
                self.assertEqual([r["matched_name"] for r in scaled_res], targets)
                self.assertTrue(all(r["confident"] for r in scaled_res))

        # 1080×1920 传自定义 1.5x 框时不自动缩图，直接按自定义框裁剪识别
        custom_boxes = tuple((int(x * 1.5), int(y * 1.5), int(w * 1.5), int(h * 1.5)) for x, y, w, h in drink_vision.SUPPLY_DRINK_BOXES)
        scaled_1080 = cv2.resize(frame, (1080, 1920))
        custom_res = drink_vision.identify_supply_drink_slots(
            scaled_1080, boxes=custom_boxes, catalog=self.catalog, image_root=DRINK_ICON_DIR,
        )
        self._assert_supply_schema(custom_res, 3)
        self.assertEqual([r["matched_name"] for r in custom_res], targets)
        self.assertTrue(all(r["confident"] for r in custom_res))

        # 4 通道 BGRA 图兼容
        bgra = cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA)
        bgra_res = drink_vision.identify_supply_drink_slots(bgra, catalog=self.catalog, image_root=DRINK_ICON_DIR)
        self._assert_supply_schema(bgra_res, 3)
        self.assertEqual([r["matched_name"] for r in bgra_res], targets)
        self.assertTrue(all(r["confident"] for r in bgra_res))

    def test_empty_white_slots_and_invalid_inputs_degrade_gracefully(self):
        # 混合空白纯白槽位与实瓶
        frame = self._make_supply_frame(["初星黒酢", None, "パワフル漢方ドリンク"])
        res = drink_vision.identify_supply_drink_slots(frame, catalog=self.catalog, image_root=DRINK_ICON_DIR)
        self._assert_supply_schema(res, 3)
        self.assertTrue(res[0]["occupied"] and res[0]["confident"] and res[0]["matched_name"] == "初星黒酢")
        self.assertFalse(res[1]["occupied"])
        self.assertFalse(res[1]["confident"])
        self.assertIsNone(res[1]["matched_name"])
        self.assertEqual(res[1]["reason"], "empty_slot")
        self.assertTrue(res[2]["occupied"] and res[2]["confident"] and res[2]["matched_name"] == "パワフル漢方ドリンク")

        # 纯黑/纯灰/极低对比度平坦帧必须判为空槽且严禁触发青汁 OCR 误判（防转场黑屏或灰底测试图误认青汁）
        low_contrast = np.full((1280, 720, 3), 132, dtype=np.uint8)
        low_contrast[820:948:2, 157:285:2] = 144  # 动态范围 12 < 20
        flat_cases = [
            ("pure_black", np.zeros((1280, 720, 3), dtype=np.uint8)),
            ("pure_gray_132", np.full((1280, 720, 3), 132, dtype=np.uint8)),
            ("low_contrast_gray", low_contrast),
        ]
        for label, flat_frame in flat_cases:
            with self.subTest(flat_case=label):
                ocr_calls = []
                out_flat = drink_vision.identify_supply_drink_slots(
                    flat_frame,
                    catalog=self.catalog,
                    image_root=DRINK_ICON_DIR,
                    ocr_fn=lambda tile, roi: ocr_calls.append(tile.shape) or [{"text": "青汁", "confidence": 0.99}],
                )
                self._assert_supply_schema(out_flat, 3)
                self.assertEqual(ocr_calls, [], out_flat)
                self.assertTrue(
                    all(not item["occupied"] and not item["confident"] and item["reason"] == "empty_slot" for item in out_flat),
                    out_flat,
                )

        # 非法输入与非 ~9:16 比例图均优雅降级返回等长列表且全部 confident=False
        invalid_cases = [
            ("none", None, "invalid_image"),
            ("non_array", "not-an-image", "invalid_image"),
            ("gray_2d", np.zeros((1280, 720), dtype=np.uint8), "invalid_image"),
            ("two_channel", np.zeros((1280, 720, 2), dtype=np.uint8), "invalid_image"),
            ("empty_arr", np.zeros((0, 0, 3), dtype=np.uint8), "invalid_image"),
            ("float32_img", np.zeros((1280, 720, 3), dtype=np.float32), "invalid_image"),
            ("landscape_16_9", np.zeros((720, 1280, 3), dtype=np.uint8), "invalid_aspect_ratio"),
            ("square_1_1", np.zeros((720, 720, 3), dtype=np.uint8), "invalid_aspect_ratio"),
            ("side_by_side_debug", np.zeros((1280, 1440, 3), dtype=np.uint8), "invalid_aspect_ratio"),
            ("tiny_9_16", np.zeros((160, 90, 3), dtype=np.uint8), "invalid_image_size"),
        ]
        for label, bad_img, expected_reason in invalid_cases:
            with self.subTest(case=label):
                out = drink_vision.identify_supply_drink_slots(bad_img)
                self._assert_supply_schema(out, 3)
                self.assertTrue(all(not item["confident"] for item in out), out)
                self.assertTrue(all(item["reason"] == expected_reason for item in out), out)

        # 空 boxes -> 空列表；越界/过小/非法 box -> invalid_box
        self.assertEqual(drink_vision.identify_supply_drink_slots(frame, boxes=()), [])
        bad_boxes = ((-1, 820, 128, 128), (650, 820, 128, 128), (100, 100, 30, 30), None)
        out_bad_boxes = drink_vision.identify_supply_drink_slots(frame, boxes=bad_boxes)
        self._assert_supply_schema(out_bad_boxes, 4)
        self.assertTrue(all(not item["occupied"] and not item["confident"] and item["reason"] == "invalid_box" for item in out_bad_boxes))

    def test_solid_nongray_flat_frame_rejected_by_spatial_range(self):
        # 纯单色非灰图（如全图 BGR=(20, 88, 22)，跨通道极差 68 但空间逐通道极差 0 < 20）必须判空且不触发青汁 OCR
        solid_dark_green = np.full((1280, 720, 3), (20, 88, 22), dtype=np.uint8)
        self.assertFalse(drink_vision._supply_slot_occupied(solid_dark_green[820:948, 157:285]))

        ocr_calls = []
        out = drink_vision.identify_supply_drink_slots(
            solid_dark_green,
            catalog=self.catalog,
            image_root=DRINK_ICON_DIR,
            ocr_fn=lambda tile, roi: ocr_calls.append(tile.shape) or [{"text": "青汁", "confidence": 0.99}],
        )
        self._assert_supply_schema(out, 3)
        self.assertEqual(ocr_calls, [], out)
        self.assertTrue(
            all(not item["occupied"] and not item["confident"] and item["reason"] == "empty_slot" for item in out),
            out,
        )

        # 带内部瓶身反差（空间极差 32 >= 20）的深绿罐仍正常判定为有瓶
        patterned_green_can = np.full((128, 128, 3), (20, 88, 22), dtype=np.uint8)
        patterned_green_can[24:104, 32:96] = (18, 120, 26)
        self.assertTrue(drink_vision._supply_slot_occupied(patterned_green_can))

    def test_cv2_none_graceful_degradation(self):
        frame = self._make_supply_frame(["初星黒酢", None, "初星水"])
        with patch.object(drink_vision, "cv2", None):
            res = drink_vision.identify_supply_drink_slots(frame, catalog=self.catalog, image_root=DRINK_ICON_DIR)
        self._assert_supply_schema(res, 3)
        self.assertTrue(res[0]["occupied"] and not res[0]["confident"] and res[0]["reason"] == "cv2_unavailable")
        self.assertFalse(res[1]["occupied"] or res[1]["confident"])
        self.assertEqual(res[1]["reason"], "empty_slot")
        self.assertTrue(res[2]["occupied"] and not res[2]["confident"] and res[2]["reason"] == "cv2_unavailable")

        # 非 720×1280 默认框需要缩放但 cv2 缺失时也安全降级
        scaled_1080 = np.full((1920, 1080, 3), 255, dtype=np.uint8)
        with patch.object(drink_vision, "cv2", None):
            res_scaled = drink_vision.identify_supply_drink_slots(scaled_1080)
        self._assert_supply_schema(res_scaled, 3)
        self.assertTrue(all(not item["confident"] and item["reason"] == "cv2_unavailable" for item in res_scaled))

    def test_conservative_guards_score_margin_nan_mismatch_and_collision_pairs(self):
        frame = self._make_supply_frame(["初星黒酢"])
        one_box = (drink_vision.SUPPLY_DRINK_BOXES[0],)

        # 1) 真实图库中与高碰撞伙伴（ルイボスティー >= 0.75）撞车时必须保守降级
        herb_frame = self._make_supply_frame(["おしゃれハーブティー"])
        herb_res = drink_vision.identify_supply_drink_slots(
            herb_frame, boxes=one_box, catalog=self.catalog, image_root=DRINK_ICON_DIR,
        )
        self._assert_supply_schema(herb_res, 1)
        self.assertTrue(herb_res[0]["occupied"])
        self.assertTrue(herb_res[0]["collision_ambiguous"], herb_res[0])
        self.assertFalse(herb_res[0]["confident"], herb_res[0])
        self.assertEqual(herb_res[0]["reason"], "collision_ambiguous")

        # 2) 分数/分差边界、NaN、matched_name 不一致
        guard_cases = [
            ("low_score", [(0.819, "初星黒酢"), (0.50, "初星水")], "low_score_or_margin", False),
            ("low_margin", [(0.90, "初星黒酢"), (0.821, "初星水")], "low_score_or_margin", False),
            ("nan_top", [(float("nan"), "初星黒酢"), (0.50, "初星水")], "non_finite_score", False),
            ("inf_second", [(0.92, "初星黒酢"), (float("inf"), "初星水")], "non_finite_score", False),
            # 碰撞伙伴 gap < 0.14（即使 second < 0.75 且 margin >= 0.08）
            ("collision_low_gap", [(0.88, "ほうじ茶"), (0.745, "ほっと緑茶")], "collision_ambiguous", True),
            # 碰撞伙伴 score >= 0.75（即使 gap >= 0.14）
            ("collision_high_second", [(0.95, "ほうじ茶"), (0.75, "ほっと緑茶")], "collision_ambiguous", True),
            # 碰撞伙伴排在第 3 位（第 2 位是非碰撞饮料，match_square_drink_icon 放行但全伙伴守卫必须拦截）
            (
                "collision_partner_rank3",
                [(0.90, "ほうじ茶"), (0.78, "初星水"), (0.76, "ほっと緑茶")],
                "collision_ambiguous",
                True,
            ),
            # 碰撞伙伴为 NaN 时按模糊拒判
            (
                "collision_partner_nan",
                [(0.92, "ほうじ茶"), (0.50, "初星水"), (float("nan"), "ほっと緑茶")],
                "collision_ambiguous",
                True,
            ),
            # 所有 5 组碰撞对中另一组（ホットコーヒー vs 厳選初星ティー）
            ("collision_coffee_tea", [(0.89, "ホットコーヒー"), (0.76, "厳選初星ティー")], "collision_ambiguous", True),
        ]
        for label, mocked_scores, expected_reason, expected_collision in guard_cases:
            with self.subTest(case=label):
                with patch.object(drink_vision, "square_icon_scores", return_value=mocked_scores):
                    out = drink_vision.identify_supply_drink_slots(frame, boxes=one_box, catalog=self.catalog)
                self._assert_supply_schema(out, 1)
                self.assertFalse(out[0]["confident"], out[0])
                self.assertEqual(out[0]["collision_ambiguous"], expected_collision, out[0])
                self.assertEqual(out[0]["reason"], expected_reason, out[0])

        # 碰撞伙伴充分拉开（margin=0.20 >= 0.14 且 partner=0.70 < 0.75）允许通过
        with patch.object(drink_vision, "square_icon_scores", return_value=[(0.90, "ほうじ茶"), (0.70, "ほっと緑茶")]):
            ok_tea = drink_vision.identify_supply_drink_slots(frame, boxes=one_box, catalog=self.catalog)
        self.assertTrue(ok_tea[0]["confident"], ok_tea[0])
        self.assertFalse(ok_tea[0]["collision_ambiguous"])
        self.assertEqual(ok_tea[0]["matched_name"], "ほうじ茶")

        # matched_name != scores[0][1] 时拒判
        with patch.object(drink_vision, "square_icon_scores", return_value=[(0.92, "初星黒酢"), (0.50, "初星水")]), \
                patch.object(drink_vision, "match_square_drink_icon", return_value=("初星水", [(0.92, "初星黒酢"), (0.50, "初星水")])):
            mismatch = drink_vision.identify_supply_drink_slots(frame, boxes=one_box, catalog=self.catalog)
        self.assertFalse(mismatch[0]["confident"], mismatch[0])
        self.assertEqual(mismatch[0]["reason"], "matched_name_mismatch")

    def test_dark_can_protection_and_aojiru_ocr_fallback(self):
        one_box = (drink_vision.SUPPLY_DRINK_BOXES[0],)

        # 1) 深色青汁罐（模板低分），ocr_fn 命中「青汁」时成功识别并置 confident=True
        dark_green_can = np.full((128, 128, 3), (20, 88, 22), dtype=np.uint8)
        dark_green_can[24:104, 32:96] = (18, 120, 26)
        self.assertTrue(drink_vision._is_dark_can(dark_green_can))
        dark_frame = self._make_supply_frame([dark_green_can])

        seen_ocr = []

        def ok_aojiru_ocr(tile, roi):
            seen_ocr.append((tile.shape, list(roi)))
            return [{"text": "青汁", "confidence": 0.96}]

        res_ocr = drink_vision.identify_supply_drink_slots(
            dark_frame, boxes=one_box, catalog=self.catalog, image_root=DRINK_ICON_DIR, ocr_fn=ok_aojiru_ocr,
        )
        self._assert_supply_schema(res_ocr, 1)
        self.assertTrue(res_ocr[0]["occupied"] and res_ocr[0]["confident"], res_ocr[0])
        self.assertEqual(res_ocr[0]["matched_name"], drink_vision.AOJIRU_NAME)
        self.assertEqual(res_ocr[0]["reason"], "aojiru_ocr_confirmed")
        self.assertEqual(seen_ocr, [((126, 126, 3), list(drink_vision.AOJIRU_OCR_ROI))])

        # 未提供 ocr_fn 或低置信 OCR 时保守不置信
        res_no_ocr = drink_vision.identify_supply_drink_slots(
            dark_frame, boxes=one_box, catalog=self.catalog, image_root=DRINK_ICON_DIR, ocr_fn=None,
        )
        self.assertFalse(res_no_ocr[0]["confident"])
        res_low_ocr = drink_vision.identify_supply_drink_slots(
            dark_frame,
            boxes=one_box,
            catalog=self.catalog,
            image_root=DRINK_ICON_DIR,
            ocr_fn=lambda _t, _r: [{"text": "青汁", "confidence": 0.85}],
        )
        self.assertFalse(res_low_ocr[0]["confident"])

        # 2) 深色非青汁罐在 ocr_fn=None 且 score < 0.90 时必须降级 confident=False；>= 0.90 或经 ocr_fn 排除青汁后可放行
        with patch.object(drink_vision, "square_icon_scores", return_value=[(0.88, "初星黒酢"), (0.50, "初星水")]):
            blocked = drink_vision.identify_supply_drink_slots(dark_frame, boxes=one_box, catalog=self.catalog, ocr_fn=None)
            self.assertFalse(blocked[0]["confident"], blocked[0])
            self.assertEqual(blocked[0]["reason"], "dark_can_unverified")

            ocr_checked = []

            def empty_ocr(tile, roi):
                ocr_checked.append(tile.shape)
                return []

            verified = drink_vision.identify_supply_drink_slots(dark_frame, boxes=one_box, catalog=self.catalog, ocr_fn=empty_ocr)
            self.assertTrue(verified[0]["confident"], verified[0])
            self.assertEqual(verified[0]["matched_name"], "初星黒酢")
            self.assertEqual(ocr_checked, [(126, 126, 3)])

        with patch.object(drink_vision, "square_icon_scores", return_value=[(0.91, "初星黒酢"), (0.50, "初星水")]):
            high_dark = drink_vision.identify_supply_drink_slots(dark_frame, boxes=one_box, catalog=self.catalog, ocr_fn=None)
            self.assertTrue(high_dark[0]["confident"], high_dark[0])
            self.assertEqual(high_dark[0]["matched_name"], "初星黒酢")

        # 3) 深色罐模板本身命中青汁时不受 != AOJIRU_NAME 降级拦截
        with patch.object(drink_vision, "square_icon_scores", return_value=[(0.85, drink_vision.AOJIRU_NAME), (0.45, "初星水")]):
            aojiru_tpl = drink_vision.identify_supply_drink_slots(dark_frame, boxes=one_box, catalog=self.catalog, ocr_fn=None)
            self.assertTrue(aojiru_tpl[0]["confident"], aojiru_tpl[0])
            self.assertEqual(aojiru_tpl[0]["matched_name"], drink_vision.AOJIRU_NAME)

        # 4) 明亮高分非青汁（>=0.86）不触发冗余 OCR；明亮 0.84（<0.86）触发 OCR 核对后仍可自信通过
        bright_frame = self._make_supply_frame(["初星黒酢"])
        ocr_calls_bright = []
        with patch.object(drink_vision, "square_icon_scores", return_value=[(0.94, "初星黒酢"), (0.50, "初星水")]):
            fast = drink_vision.identify_supply_drink_slots(
                bright_frame, boxes=one_box, catalog=self.catalog, ocr_fn=lambda *a: ocr_calls_bright.append(a) or [],
            )
        self.assertTrue(fast[0]["confident"])
        self.assertEqual(ocr_calls_bright, [])

        with patch.object(drink_vision, "square_icon_scores", return_value=[(0.84, "初星水"), (0.40, "初星黒酢")]):
            mid = drink_vision.identify_supply_drink_slots(
                bright_frame, boxes=one_box, catalog=self.catalog, ocr_fn=lambda *a: ocr_calls_bright.append(a) or [],
            )
        self.assertTrue(mid[0]["confident"])
        self.assertEqual(mid[0]["matched_name"], "初星水")
        self.assertEqual(len(ocr_calls_bright), 1)


class TestIdentifyHeldBarDrinks(_DrinkVisionReceiveBase):
    def test_identifies_slots_and_delegates_from_count_held_bar_drinks(self):
        frame = self._make_bar_frame(["初星黒酢", "ブーストエキス", None, "初星黒酢"], slot_y=drink_vision.NONBATTLE_BAR_SLOT_Y)
        slots = drink_vision.identify_held_bar_drinks(frame, templates=self.templates)
        self._assert_bar_schema(slots, 4)

        self.assertEqual([s["occupied"] for s in slots], [True, True, False, True])
        self.assertEqual([s["confident"] for s in slots], [True, True, False, True])
        self.assertEqual([s["matched_name"] for s in slots], ["初星黒酢", "ブーストエキス", None, "初星黒酢"])
        self.assertEqual(slots[2]["reason"], "empty_slot")

        # 确认 count_held_bar_drinks 委托调用 identify_held_bar_drinks 且汇总零漂移
        orig_identify = drink_vision.identify_held_bar_drinks
        calls = []

        def spy_identify(*args, **kwargs):
            calls.append((args, kwargs))
            return orig_identify(*args, **kwargs)

        with patch.object(drink_vision, "identify_held_bar_drinks", side_effect=spy_identify):
            counts, unknown = drink_vision.count_held_bar_drinks(frame, templates=self.templates)
        self.assertEqual(len(calls), 1)
        self.assertEqual(counts, Counter({"初星黒酢": 2, "ブーストエキス": 1}))
        self.assertEqual(unknown, 0)

        # 1080×1920 等比例满 4 瓶自动缩放识别
        full_frame = self._make_bar_frame(
            ["センブリソーダ", "ビタミンドリンク", "初星黒酢", "ブーストエキス"],
            slot_y=drink_vision.NONBATTLE_BAR_SLOT_Y,
        )
        scaled_full = cv2.resize(full_frame, (1080, 1920))
        scaled_slots = drink_vision.identify_held_bar_drinks(scaled_full, templates=self.templates)
        self._assert_bar_schema(scaled_slots, 4)
        self.assertEqual(
            [s["matched_name"] for s in scaled_slots],
            ["センブリソーダ", "ビタミンドリンク", "初星黒酢", "ブーストエキス"],
        )
        self.assertTrue(all(s["occupied"] and s["confident"] for s in scaled_slots))

    def test_collision_aojiru_battle_y_and_degradation_parity(self):
        # 1) 高碰撞茶对保守降级
        frame_tea = self._make_bar_frame(["ほうじ茶", "ほっと緑茶", "初星黒酢", None])
        tea_slots = drink_vision.identify_held_bar_drinks(frame_tea, templates=self.templates)
        self._assert_bar_schema(tea_slots, 4)
        for idx in (0, 1):
            self.assertTrue(tea_slots[idx]["occupied"], tea_slots[idx])
            self.assertTrue(tea_slots[idx]["collision_ambiguous"], tea_slots[idx])
            self.assertFalse(tea_slots[idx]["confident"], tea_slots[idx])
            self.assertEqual(tea_slots[idx]["reason"], "collision_ambiguous")
        self.assertTrue(tea_slots[2]["confident"] and tea_slots[2]["matched_name"] == "初星黒酢")
        self.assertFalse(tea_slots[3]["occupied"] or tea_slots[3]["confident"])
        self.assertEqual(drink_vision.count_held_bar_drinks(frame_tea, templates=self.templates), (Counter({"初星黒酢": 1}), 2))

        # 2) 深色青汁罐 OCR 兜底（含真实罐身明暗结构）
        dark_green_can = np.full((64, 64, 3), (22, 95, 22), dtype=np.uint8)
        dark_green_can[14:50, 18:46] = (18, 125, 28)
        dark_green_can[14:50:4, 18:46] = (10, 45, 12)
        dark_green_can[14:50, 18:46:4] = (32, 160, 40)
        blurred_bright_empty = np.zeros((64, 64, 3), dtype=np.uint8)
        yy, xx = np.mgrid[:64, :64]
        ramp = ((xx + yy) / 126.0 * 18.0).astype(np.uint8)
        blurred_bright_empty[:, :, 0] = 95 + ramp
        blurred_bright_empty[:, :, 1] = 195 + ramp
        blurred_bright_empty[:, :, 2] = 185 + ramp
        frame_aojiru = self._make_bar_frame([dark_green_can, "初星黒酢", None, blurred_bright_empty])
        slots_aojiru = drink_vision.identify_held_bar_drinks(
            frame_aojiru,
            templates=self.templates,
            ocr_fn=lambda _t, _r: [{"text": "青汁", "confidence": 0.95}],
        )
        self.assertTrue(slots_aojiru[0]["occupied"] and slots_aojiru[0]["confident"])
        self.assertEqual(slots_aojiru[0]["matched_name"], drink_vision.AOJIRU_NAME)
        self.assertEqual(slots_aojiru[0]["reason"], "aojiru_ocr_confirmed")
        self.assertTrue(slots_aojiru[1]["confident"] and slots_aojiru[1]["matched_name"] == "初星黒酢")
        self.assertFalse(slots_aojiru[3]["occupied"] or slots_aojiru[3]["confident"])
        self.assertEqual(slots_aojiru[3]["reason"], "empty_slot")

        # 3) 战斗槽 y=1165 识别
        battle_frame = self._make_bar_frame(["初星黒酢", None, None, None], slot_y=drink_vision.BATTLE_BAR_SLOT_Y)
        battle_slots = drink_vision.identify_held_bar_drinks(
            battle_frame, slot_y=drink_vision.BATTLE_BAR_SLOT_Y, templates=self.templates,
        )
        self.assertTrue(battle_slots[0]["confident"] and battle_slots[0]["matched_name"] == "初星黒酢")

        # 4) 异常输入与 cv2=None 降级
        none_slots = drink_vision.identify_held_bar_drinks(None, templates=self.templates)
        self._assert_bar_schema(none_slots, 4)
        self.assertTrue(all(not s["occupied"] and not s["confident"] and s["reason"] == "invalid_image" for s in none_slots))
        self.assertEqual(drink_vision.identify_held_bar_drinks(frame_tea, slot_xs=()), [])

        with patch.object(drink_vision, "cv2", None):
            no_cv2 = drink_vision.identify_held_bar_drinks(frame_aojiru, templates=self.templates)
        self._assert_bar_schema(no_cv2, 4)
        self.assertEqual([s["occupied"] for s in no_cv2], [True, True, False, False])
        self.assertTrue(all(not s["confident"] for s in no_cv2))

    def test_zero_maa_import_contract_for_new_apis(self):
        blocked = {k: None for k in ("maa", "maa.context", "maa.custom_action", "maa.agent.agent_server")}
        with patch.dict(sys.modules, blocked):
            mod = importlib.import_module("extensions.hif.drink_vision")
            frame = self._make_supply_frame(["初星水", "初星黒酢", "ビタミンドリンク"])
            supply = mod.identify_supply_drink_slots(frame, catalog=self.catalog, image_root=DRINK_ICON_DIR)
            held = mod.identify_held_bar_drinks(frame, templates=self.templates)
            self.assertEqual(len(supply), 3)
            self.assertEqual(len(held), 4)

    def test_bar_slot_occupancy_all_28_icons_dimmed_055x_guards_and_dark_can_border_norm(self):
        self.assertEqual(drink_vision.BAR_SLOT_CENTERS, ((62, 1213), (146, 1213), (232, 1213), (317, 1213)))
        self.assertEqual(drink_vision.BAR_SLOT_TEMPLATE_MIN_COS, 0.74)

        # 合成 0.65 余弦（高于旧 0.62 阈值、低于新 0.74 阈值）且低梯度空槽必须拒判，防止空蓝底触发模板快通误报
        sky_empty = np.full((64, 64, 3), (235, 195, 130), dtype=np.uint8)
        cv2.rectangle(sky_empty, (20, 14), (44, 50), (248, 248, 248), 1)
        sky_empty[::16, :] = (210, 175, 120)
        with patch.object(drink_vision, "_slot_template_score", return_value=0.65):
            self.assertFalse(drink_vision._slot_crop_has_drink(sky_empty, templates=self.templates))
        with patch.object(drink_vision, "_slot_template_score", return_value=0.74):
            # 高于 0.74 且具备真实瓶身梯度（gm>=7.5, p90>=20）时快通放行
            textured = sky_empty.copy()
            textured[18:46, 22:42] = (60, 110, 160)
            self.assertTrue(drink_vision._slot_crop_has_drink(textured, templates=self.templates))

        # 全部 28 瓶在 0.55x 压暗下均被模板余弦快通识别为占用，且边框归一化防止轻暗误判为深色罐
        dark_count_10 = 0
        dark_count_55 = 0
        for drink in self.catalog:
            c64 = self._bar_crop_64(drink["name"])
            c55 = np.clip(c64.astype(np.float32) * 0.55, 0, 255).astype(np.uint8)
            self.assertTrue(drink_vision._slot_crop_has_drink(c64, templates=self.templates), drink["name"])
            self.assertTrue(drink_vision._slot_crop_has_drink(c55, templates=self.templates), drink["name"])
            if drink_vision._is_dark_can(c64):
                dark_count_10 += 1
            if drink_vision._is_dark_can(c55):
                dark_count_55 += 1
        self.assertLessEqual(dark_count_55, dark_count_10 + 2)

        # 负半径 / 零半径边界、int32 负值防绕回、平坦近零梯度防假高余弦
        sample = self._bar_crop_64("初星黒酢")
        self.assertFalse(drink_vision._slot_crop_has_drink(sample, radius=0, templates=self.templates))
        self.assertFalse(drink_vision._slot_crop_has_drink(sample, radius=-10, templates=self.templates))
        self.assertFalse(drink_vision._slot_crop_has_drink(sample, grad_radius=0, templates=self.templates))
        self.assertFalse(drink_vision._slot_crop_has_drink(sample, grad_radius=-5, templates=self.templates))
        flat_orange = np.full((64, 64, 3), (45, 140, 250), dtype=np.uint8)
        self.assertFalse(drink_vision._slot_crop_has_drink(flat_orange, templates=self.templates))
        neg_i16 = np.full((64, 64, 3), -20000, dtype=np.int16)
        self.assertFalse(drink_vision._slot_crop_has_drink(neg_i16, templates={}))

        # is_drink_use_button_active 委托 ui_vision：接受 720p/1080p 亮橙，拒绝 R=186..219 压暗橙与全屏橙加载
        box = [285, 1075, 150, 40]
        bg = np.full((1280, 720, 3), 245, dtype=np.uint8)
        ready = bg.copy()
        ready[1075:1115, 285:435] = (45, 140, 250)
        self.assertTrue(drink_vision.is_drink_use_button_active(ready, box))
        self.assertTrue(drink_vision.is_drink_use_button_active(cv2.resize(ready, (1080, 1920)), box))
        for dimmed_bgr in ((77, 116, 186), (70, 115, 219)):
            dim_btn = bg.copy()
            dim_btn[1075:1115, 285:435] = dimmed_bgr
            self.assertFalse(drink_vision.is_drink_use_button_active(dim_btn, box))
        self.assertFalse(drink_vision.is_drink_use_button_active(np.full((1280, 720, 3), (45, 140, 250), dtype=np.uint8), box))


if __name__ == "__main__":
    unittest.main()
