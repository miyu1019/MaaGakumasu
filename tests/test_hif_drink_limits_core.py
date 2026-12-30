"""P1-5 单种饮料持有上限核心回归测试（Schema v2 协议、无 maa 饮料栏识别与超上限副本降权）。"""
from __future__ import annotations

import ast
import copy
import json
import re
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import drink_keep, drink_policy, drink_vision, strategy_v2

CATALOG_DIR = ROOT / "extensions" / "hif" / "catalog"
_RESOURCE_ROOT = ROOT / "assets" / "resource" if (ROOT / "assets" / "resource").is_dir() else ROOT / "resource"
DRINK_ICON_DIR = _RESOURCE_ROOT / "base" / "image" / "hif" / "hif_drink_icons"


class TestDrinkLimitsSchemaV2Validation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = strategy_v2.load_catalog()

    def test_defaults_and_blank_omit_drink_limits_and_empty_map_valid(self):
        blank_prof = strategy_v2.blank_profession_strategy("集中")
        self.assertNotIn("drink_limits", blank_prof["drinks"])

        defaults_path = ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json"
        defaults_data = json.loads(defaults_path.read_text(encoding="utf-8"))
        self.assertEqual(strategy_v2.validate_strategy_v2(defaults_data, catalog=self.catalog), [])
        for prof_cfg in defaults_data["professions"].values():
            self.assertNotIn("drink_limits", prof_cfg["drinks"])

        with_empty = strategy_v2.blank_strategy_v2()
        with_empty["professions"]["集中"]["drinks"]["drink_limits"] = {}
        self.assertEqual(strategy_v2.validate_strategy_v2(with_empty, catalog=self.catalog), [])

    def test_valid_drink_limits_boundaries_and_combinations(self):
        cfg = strategy_v2.blank_strategy_v2()
        # 不要求饮料必在 preferred_drink_ids 内；允许 pre_battle2_max > max、仅设单字段、null 与空条目
        cfg["professions"]["集中"]["drinks"]["preferred_drink_ids"] = []
        cfg["professions"]["集中"]["drinks"]["drink_limits"] = {
            "22": {"max": 2, "pre_battle2_max": 1},
            "28": {"pre_battle2_max": 0},
            "21": {"max": 1, "pre_battle2_max": 4},
            "12": {"max": 4},
            "14": {"max": None, "pre_battle2_max": None},
            "3": {},
        }
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])

    def test_rejects_all_invalid_drink_limits_vectors(self):
        invalid_cases = [
            ("not_object_list", []),
            ("not_object_none", None),
            ("not_object_int", 123),
            ("not_object_str", "22"),
            ("not_object_bool", True),
            ("unknown_drink_id_999", {"999": {"max": 1}}),
            ("unknown_drink_id_29", {"29": {"max": 1}}),
            ("non_canonical_leading_zero", {"022": {"max": 1}}),
            ("non_canonical_plus", {"+22": {"max": 1}}),
            ("non_canonical_leading_space", {" 22": {"max": 1}}),
            ("non_canonical_trailing_space", {"22 ": {"max": 1}}),
            ("non_canonical_zero", {"0": {"max": 1}}),
            ("non_canonical_negative", {"-1": {"max": 1}}),
            ("non_canonical_alpha", {"abc": {"max": 1}}),
            ("non_canonical_fullwidth", {"２２": {"max": 1}}),
            ("non_canonical_int_key", {22: {"max": 1}}),
            ("non_canonical_huge_digits", {"1" * 5000: {"max": 1}}),
            ("entry_not_object_none", {"22": None}),
            ("entry_not_object_list", {"22": [2]}),
            ("entry_not_object_int", {"22": 2}),
            ("unknown_field_value", {"22": {"foo": 1}}),
            ("unknown_field_none", {"22": {"foo": None}}),
            ("unknown_field_mixed", {"22": {"max": 2, "extra": 1}}),
            ("max_zero", {"22": {"max": 0}}),
            ("max_negative", {"22": {"max": -1}}),
            ("max_five", {"22": {"max": 5}}),
            ("max_bool_true", {"22": {"max": True}}),
            ("max_bool_false", {"22": {"max": False}}),
            ("max_float", {"22": {"max": 2.0}}),
            ("max_str", {"22": {"max": "2"}}),
            ("pre_battle2_max_negative", {"22": {"pre_battle2_max": -1}}),
            ("pre_battle2_max_five", {"22": {"pre_battle2_max": 5}}),
            ("pre_battle2_max_bool_true", {"22": {"pre_battle2_max": True}}),
            ("pre_battle2_max_bool_false", {"22": {"pre_battle2_max": False}}),
            ("pre_battle2_max_float", {"22": {"pre_battle2_max": 1.0}}),
            ("pre_battle2_max_str", {"22": {"pre_battle2_max": "0"}}),
        ]
        for label, bad_limits in invalid_cases:
            with self.subTest(case=label):
                cfg = strategy_v2.blank_strategy_v2()
                cfg["professions"]["集中"]["drinks"]["drink_limits"] = bad_limits
                errs = strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog)
                self.assertTrue(errs, msg=f"应拒绝非法 drink_limits ({label}): {bad_limits!r}")
                self.assertTrue(any("drink_limits" in e for e in errs), msg=f"{label}: {errs}")

    def test_share_package_validates_and_normalizes_drink_limits(self):
        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["drinks"]["drink_limits"] = {
            "22": {"max": 2, "pre_battle2_max": None},
            "28": {"pre_battle2_max": 0},
            "21": {"max": None, "pre_battle2_max": None},
            "12": {},
        }
        pkg = strategy_v2.export_share_package(
            cfg, "集中", modules=("battle", "sequences", "drinks"), catalog=self.catalog,
        )
        self.assertEqual(
            pkg["data"]["drinks"]["drink_limits"],
            {"22": {"max": 2}, "28": {"pre_battle2_max": 0}},
        )
        self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession="集中", catalog=self.catalog), [])

        # 全空 drink_limits 导出时省略该键
        empty_cfg = strategy_v2.blank_strategy_v2()
        empty_cfg["professions"]["集中"]["drinks"]["drink_limits"] = {"22": {"max": None}, "28": {}}
        empty_pkg = strategy_v2.export_share_package(
            empty_cfg, "集中", modules=("battle", "sequences", "drinks"), catalog=self.catalog,
        )
        self.assertNotIn("drink_limits", empty_pkg["data"]["drinks"])

        # 非法分享包被 validate_share_package 拦截
        bad_pkg = copy.deepcopy(pkg)
        bad_pkg["data"]["drinks"]["drink_limits"] = {"22": {"max": 0}}
        self.assertTrue(strategy_v2.validate_share_package(bad_pkg, expected_profession="集中", catalog=self.catalog))


class TestDrinkLimitsNormalizationProjectionAndResolve(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = strategy_v2.load_catalog()

    def test_save_strategy_v2_normalizes_and_omits_empty_drink_limits(self):
        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["drinks"]["drink_limits"] = {
            "22": {"max": 2, "pre_battle2_max": None},
            "28": {"max": None, "pre_battle2_max": 0},
            "21": {"max": None, "pre_battle2_max": None},
            "12": {},
        }
        cfg["professions"]["好调"]["drinks"]["drink_limits"] = {
            "21": {"max": None},
            "3": {},
        }
        cfg["professions"]["全力"]["drinks"]["drink_limits"] = {}

        with tempfile.TemporaryDirectory() as tmp:
            saved = strategy_v2.save_strategy_v2(tmp, cfg, catalog=self.catalog)
            self.assertEqual(
                saved["professions"]["集中"]["drinks"]["drink_limits"],
                {"22": {"max": 2}, "28": {"pre_battle2_max": 0}},
            )
            self.assertNotIn("drink_limits", saved["professions"]["好调"]["drinks"])
            self.assertNotIn("drink_limits", saved["professions"]["全力"]["drinks"])

            reloaded = strategy_v2.load_strategy_v2(tmp, catalog=self.catalog)
            self.assertEqual(reloaded, saved)

            # 非法未知键（即使值为 None）必须被 save_strategy_v2 拒绝且不落盘
            bad = strategy_v2.blank_strategy_v2()
            bad["professions"]["集中"]["drinks"]["drink_limits"] = {"22": {"foo": None}}
            bad_path = Path(tmp) / "bad.json"
            with self.assertRaises(ValueError):
                strategy_v2.save_strategy_v2(tmp, bad, path=bad_path, catalog=self.catalog)
            self.assertFalse(bad_path.exists())

            # 默认策略 save round-trip 不写入空 drink_limits，与原文件语义等价
            defaults_data = json.loads(
                (ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json").read_text(encoding="utf-8")
            )
            rt_path = Path(tmp) / "defaults_rt.json"
            strategy_v2.save_strategy_v2(tmp, defaults_data, path=rt_path, catalog=self.catalog)
            self.assertEqual(strategy_v2.load_strategy_v2(tmp, path=rt_path, catalog=self.catalog), defaults_data)

    def test_project_profession_view_and_resolve_drink_owned_limit(self):
        prof = strategy_v2.blank_profession_strategy("集中")
        prof["drinks"]["drink_limits"] = {
            "22": {"max": 2, "pre_battle2_max": 1},
            "28": {"pre_battle2_max": 0},
            "12": {"max": 3},
            "21": {"max": 1, "pre_battle2_max": 3},
            "14": {"max": 2, "pre_battle2_max": 0},
            "3": {"max": None, "pre_battle2_max": None},
            "4": {},
        }
        view = strategy_v2.project_profession_view(prof, "集中", catalog=self.catalog)
        drinks_view = view["drinks"]

        self.assertEqual(
            drinks_view["drink_limits_by_id"],
            {
                22: {"max": 2, "pre_battle2_max": 1},
                28: {"pre_battle2_max": 0},
                12: {"max": 3},
                21: {"max": 1, "pre_battle2_max": 3},
                14: {"max": 2, "pre_battle2_max": 0},
            },
        )
        self.assertEqual(
            drinks_view["drink_limits_by_name"],
            {
                "初星黒酢": {"max": 2, "pre_battle2_max": 1},
                "初星湯": {"pre_battle2_max": 0},
                "ブーストエキス": {"max": 3},
                "初星ブーストエナジー": {"max": 1, "pre_battle2_max": 3},
                "センブリソーダ": {"max": 2, "pre_battle2_max": 0},
            },
        )

        # 同时验证完整 profession view、drinks 子字典、原始 prof_cfg 与 int/str 双键
        for container in (view, drinks_view, prof, prof["drinks"]):
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, 22, is_pre_battle2=False), 2)
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, 22, is_pre_battle2=True), 1)
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, "初星黒酢", is_pre_battle2=False), 2)
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, "初星 黒酢", is_pre_battle2=True), 1)

            # pre_battle2_max=0 单独配置：一战前 None，二战前返回 0（不得误判 falsy）
            self.assertIsNone(strategy_v2.resolve_drink_owned_limit(container, 28, is_pre_battle2=False))
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, 28, is_pre_battle2=True), 0)
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, "初星湯", is_pre_battle2=True), 0)

            # 仅设 max：二战前沿用 max
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, 12, is_pre_battle2=False), 3)
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, 12, is_pre_battle2=True), 3)

            # pre_battle2_max > max 与 pre_battle2_max = 0 覆盖 max
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, 21, is_pre_battle2=False), 1)
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, 21, is_pre_battle2=True), 3)
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, 14, is_pre_battle2=False), 2)
            self.assertEqual(strategy_v2.resolve_drink_owned_limit(container, 14, is_pre_battle2=True), 0)

            # 未配置/空条目/非法键（含 bool）安全返回 None
            self.assertIsNone(strategy_v2.resolve_drink_owned_limit(container, 3, is_pre_battle2=True))
            self.assertIsNone(strategy_v2.resolve_drink_owned_limit(container, 1, is_pre_battle2=False))
            self.assertIsNone(strategy_v2.resolve_drink_owned_limit(container, "初星水", is_pre_battle2=True))
            self.assertIsNone(strategy_v2.resolve_drink_owned_limit(container, True, is_pre_battle2=False))
            self.assertIsNone(strategy_v2.resolve_drink_owned_limit(container, False, is_pre_battle2=True))

        self.assertIsNone(strategy_v2.resolve_drink_owned_limit(None, 22, is_pre_battle2=False))


class TestCountHeldBarDrinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads((CATALOG_DIR / "hif_drink_catalog.json").read_text(encoding="utf-8"))["drinks"]
        cls.by_name = {d["name"]: d for d in cls.catalog}
        cls.templates = drink_vision.load_drink_templates(image_root=DRINK_ICON_DIR, catalog=cls.catalog)

    def _slot_crop_64(self, name: str) -> np.ndarray:
        raw = cv2.imread(str(DRINK_ICON_DIR / f"{self.by_name[name]['id']}.webp"))
        self.assertIsNotNone(raw, name)
        inner = cv2.resize(raw, (96, 96))[12:84, 12:84]
        return cv2.resize(inner, (64, 64))

    def _make_bar_frame(
        self,
        slot_contents: list[str | np.ndarray | None],
        *,
        slot_y: int = drink_vision.NONBATTLE_BAR_SLOT_Y,
        slot_xs: tuple[int, ...] = drink_vision.BAR_SLOT_XS,
    ) -> np.ndarray:
        # 灰底 720×1280 模拟非战斗页左下饮料栏，空槽为低饱和灰杯
        frame = np.full((1280, 720, 3), 132, dtype=np.uint8)
        for sx, item in zip(slot_xs, slot_contents):
            x0 = sx + drink_vision.BAR_SLOT_INSET
            y0 = slot_y + drink_vision.BAR_SLOT_INSET
            if item is None:
                cv2.circle(frame, (x0 + 32, y0 + 32), 24, (148, 148, 148), -1)
            elif isinstance(item, str):
                frame[y0 : y0 + 64, x0 : x0 + 64] = self._slot_crop_64(item)
            else:
                frame[y0 : y0 + 64, x0 : x0 + 64] = item
        return frame

    def test_nonbattle_y1178_counts_held_drinks_and_skips_empty_slots(self):
        # 复现 #863 相谈 3 瓶 + 1 空槽：初星黒酢×2 + ブーストエキス×1 + 空槽
        frame_3 = self._make_bar_frame(["初星黒酢", "ブーストエキス", "初星黒酢", None], slot_y=1178)
        counts, unknown = drink_vision.count_held_bar_drinks(frame_3, templates=self.templates)
        self.assertEqual(counts, Counter({"初星黒酢": 2, "ブーストエキス": 1}))
        self.assertEqual(unknown, 0)

        # 复现 #863 中场 4 瓶黑醋
        frame_4 = self._make_bar_frame(["初星黒酢"] * 4, slot_y=1178)
        counts4, unknown4 = drink_vision.count_held_bar_drinks(frame_4, templates=self.templates)
        self.assertEqual(counts4, Counter({"初星黒酢": 4}))
        self.assertEqual(unknown4, 0)

        # 全空灰槽 -> (Counter(), 0)
        empty_frame = self._make_bar_frame([None, None, None, None], slot_y=1178)
        self.assertEqual(drink_vision.count_held_bar_drinks(empty_frame, templates=self.templates), (Counter(), 0))

        # 清晰 初星湯（28）不与 ほっと緑茶 构成高碰撞歧义，可正常计数
        frame_yu = self._make_bar_frame(["初星湯", None, None, None], slot_y=1178)
        self.assertEqual(
            drink_vision.count_held_bar_drinks(frame_yu, templates=self.templates),
            (Counter({"初星湯": 1}), 0),
        )

    def test_battle_y1165_vs_nonbattle_y1178_coordinate_distinction(self):
        # 瓶身位于战斗 y0=1165 时，使用 slot_y=1165 全部准确识别；错误使用 y0=1178（偏移 13px）则保守降级不误算
        battle_frame = self._make_bar_frame(["初星黒酢", "ブーストエキス", None, None], slot_y=1165)
        counts_ok, unknown_ok = drink_vision.count_held_bar_drinks(
            battle_frame, slot_y=1165, templates=self.templates,
        )
        self.assertEqual(counts_ok, Counter({"初星黒酢": 1, "ブーストエキス": 1}))
        self.assertEqual(unknown_ok, 0)

        counts_wrong_y, unknown_wrong_y = drink_vision.count_held_bar_drinks(
            battle_frame, slot_y=1178, templates=self.templates,
        )
        self.assertEqual(counts_wrong_y, Counter())
        self.assertEqual(unknown_wrong_y, 2)

    def test_conservative_unknown_on_low_score_low_margin_and_collision_pairs(self):
        # 1) 非空低分彩图（非任何已知饮料，具备实瓶级明暗轮廓）仅记 unknown_count，绝不误计入任何饮料
        weird_colored = np.zeros((64, 64, 3), dtype=np.uint8)
        weird_colored[:, :32] = (15, 220, 20)
        weird_colored[:, 32:] = (220, 15, 220)
        weird_colored[::4, :] = (25, 45, 25)
        frame_weird = self._make_bar_frame([weird_colored, "初星黒酢", None, None])
        counts, unknown = drink_vision.count_held_bar_drinks(frame_weird, templates=self.templates)
        self.assertEqual(counts, Counter({"初星黒酢": 1}))
        self.assertEqual(unknown, 1)

        # 1b) 亮色虚化背景透出空杯（高饱和低梯度）必须识别为空槽，不计入 unknown_count
        blurred_bright_empty = np.zeros((64, 64, 3), dtype=np.uint8)
        yy, xx = np.mgrid[:64, :64]
        ramp = ((xx + yy) / 126.0 * 18.0).astype(np.uint8)
        blurred_bright_empty[:, :, 0] = 95 + ramp
        blurred_bright_empty[:, :, 1] = 195 + ramp
        blurred_bright_empty[:, :, 2] = 185 + ramp
        frame_bright_empty = self._make_bar_frame(["初星黒酢", "初星黒酢", "初星黒酢", blurred_bright_empty])
        self.assertEqual(
            drink_vision.count_held_bar_drinks(frame_bright_empty, templates=self.templates),
            (Counter({"初星黒酢": 3}), 0),
        )

        # 2) 高碰撞茶对（ほうじ茶 / ほっと緑茶）因次高分 >= 0.75，保守计入 unknown_count
        frame_tea = self._make_bar_frame(["ほうじ茶", "ほっと緑茶", None, None])
        counts_tea, unknown_tea = drink_vision.count_held_bar_drinks(frame_tea, templates=self.templates)
        self.assertEqual(counts_tea, Counter())
        self.assertEqual(unknown_tea, 2)

        # 3) 边界门槛与碰撞对分差拒判（通过打桩 classify_battle_slot_drink 测精确边界）
        colored_slot = self._slot_crop_64("初星黒酢")
        frame_one = self._make_bar_frame([colored_slot, None, None, None])

        # 分数 < min_score (0.799) -> unknown
        with patch.object(
            drink_vision,
            "classify_battle_slot_drink",
            return_value={
                "matched_name": "初星黒酢",
                "score": 0.799,
                "margin": 0.25,
                "second_name": "初星水",
                "second_score": 0.549,
                "collision_ambiguous": False,
                "can_skip": False,
                "is_aojiru_candidate": False,
                "reason": "no_targets",
            },
        ):
            self.assertEqual(drink_vision.count_held_bar_drinks(frame_one, templates=self.templates), (Counter(), 1))

        # 分差 < min_margin (0.079) -> unknown
        with patch.object(
            drink_vision,
            "classify_battle_slot_drink",
            return_value={
                "matched_name": "初星黒酢",
                "score": 0.88,
                "margin": 0.079,
                "second_name": "初星水",
                "second_score": 0.801,
                "collision_ambiguous": False,
                "can_skip": False,
                "is_aojiru_candidate": False,
                "reason": "no_targets",
            },
        ):
            self.assertEqual(drink_vision.count_held_bar_drinks(frame_one, templates=self.templates), (Counter(), 1))

        # 高碰撞对（初星湯 vs ほっと緑茶）：即便 score=0.86, margin=0.12 >= 0.08 且 second=0.74 < 0.75，
        # 因 margin < 0.14 仍必须拒判进 unknown_count
        with patch.object(
            drink_vision,
            "classify_battle_slot_drink",
            return_value={
                "matched_name": "初星湯",
                "score": 0.86,
                "margin": 0.12,
                "second_name": "ほっと緑茶",
                "second_score": 0.74,
                "collision_ambiguous": False,
                "can_skip": False,
                "is_aojiru_candidate": False,
                "reason": "no_targets",
            },
        ):
            self.assertEqual(drink_vision.count_held_bar_drinks(frame_one, templates=self.templates), (Counter(), 1))

    def test_aojiru_candidate_uses_ocr_fn_and_degrades_conservatively(self):
        # 模拟实机深色青汁罐（模板低分 < 0.80，但 is_aojiru_candidate=True 且具备绿色饱和度与罐身明暗轮廓）
        dark_green_can = np.full((64, 64, 3), (22, 95, 22), dtype=np.uint8)
        dark_green_can[14:50, 18:46] = (18, 125, 28)
        dark_green_can[14:50:4, 18:46] = (10, 45, 12)
        dark_green_can[14:50, 18:46:4] = (32, 160, 40)
        frame = self._make_bar_frame([dark_green_can, "初星黒酢", None, None])

        seen_ocr = []

        def ok_ocr(tile, roi):
            seen_ocr.append((tile.shape, list(roi)))
            return [{"text": "青汁", "confidence": 0.95}]

        counts, unknown = drink_vision.count_held_bar_drinks(frame, templates=self.templates, ocr_fn=ok_ocr)
        self.assertEqual(counts, Counter({drink_vision.AOJIRU_NAME: 1, "初星黒酢": 1}))
        self.assertEqual(unknown, 0)
        # 清晰的初星黒酢（score>=0.84）不触发 OCR，仅青汁候选触发 1 次 126×126 OCR
        self.assertEqual(seen_ocr, [((126, 126, 3), list(drink_vision.AOJIRU_OCR_ROI))])

        # 未提供 ocr_fn 或 OCR 低置信/未命中 -> 保守计入 unknown_count
        counts_no_ocr, unknown_no_ocr = drink_vision.count_held_bar_drinks(frame, templates=self.templates, ocr_fn=None)
        self.assertEqual(counts_no_ocr, Counter({"初星黒酢": 1}))
        self.assertEqual(unknown_no_ocr, 1)

        counts_low_ocr, unknown_low_ocr = drink_vision.count_held_bar_drinks(
            frame,
            templates=self.templates,
            ocr_fn=lambda _t, _r: [{"text": "青汁", "confidence": 0.85}],
        )
        self.assertEqual(counts_low_ocr, Counter({"初星黒酢": 1}))
        self.assertEqual(unknown_low_ocr, 1)

    def test_graceful_degradation_when_cv2_is_none_or_image_invalid(self):
        frame = self._make_bar_frame(["初星黒酢", "ブーストエキス", None, None])
        with patch.object(drink_vision, "cv2", None):
            counts, unknown = drink_vision.count_held_bar_drinks(frame, templates=self.templates)
        self.assertEqual(counts, Counter())
        self.assertEqual(unknown, 2)

        self.assertEqual(drink_vision.count_held_bar_drinks(None, templates=self.templates), (Counter(), 0))
        small = np.zeros((100, 100, 3), dtype=np.uint8)
        self.assertEqual(drink_vision.count_held_bar_drinks(small, templates=self.templates), (Counter(), 0))
        landscape = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.assertEqual(drink_vision.count_held_bar_drinks(landscape, templates=self.templates), (Counter(), 0))

    def test_dimmed_055x_bar_still_counts_held_drinks_without_false_negatives(self):
        frame = self._make_bar_frame(["初星黒酢", "ホットコーヒー", "アイスコーヒー", None], slot_y=1178)
        dim55 = np.clip(frame.astype(np.float32) * 0.55, 0, 255).astype(np.uint8)
        counts, unknown = drink_vision.count_held_bar_drinks(dim55, templates=self.templates)
        self.assertEqual(counts["初星黒酢"], 1)
        self.assertEqual(counts["アイスコーヒー"], 1)
        # ホットコーヒー 与 厳選初星ティー 属于高碰撞对，可能计入 unknown，但绝不可漏判为空槽
        self.assertEqual(sum(counts.values()) + unknown, 3)


class TestRankKeepDrinksAndKeepIndicesMaxCounts(unittest.TestCase):
    def test_backwards_compatibility_without_max_counts(self):
        entries = [
            {"group": "received", "name": "初星黒酢"},
            {"group": "received", "name": "初星水"},
            {"group": "held", "name": "初星黒酢"},
            {"group": "held", "name": "初星黒酢"},
            {"group": "held", "name": "ブーストエキス"},
        ]
        # 未传 max_counts 时，3 瓶初星黒酢 + 1 瓶ブーストエキス 全部按 tier 0 保留
        kept = drink_policy.rank_keep_drinks(entries, 4, ["初星黒酢", "ブーストエキス"], profession="集中")
        self.assertEqual(kept, {0, 2, 3, 4})
        self.assertEqual(
            drink_keep.keep_indices(entries, 4, ["初星黒酢", "ブーストエキス"], profession="集中"),
            {0, 2, 3, 4},
        )

    def test_over_cap_duplicate_demoted_to_tier2_below_tier1_and_above_disabled_tier3(self):
        entries = [
            {"group": "received", "name": "初星黒酢"},  # copy_idx=2 >= 2 -> tier 2（超上限）
            {"group": "received", "name": "初星水"},     # 未配置 -> tier 1
            {"group": "held", "name": "初星黒酢"},      # copy_idx=0 < 2 -> tier 0
            {"group": "held", "name": "初星黒酢"},      # copy_idx=1 < 2 -> tier 0
            {"group": "held", "name": "ブーストエキス"},  # copy_idx=0 -> tier 0
        ]
        # 设 初星黒酢 上限为 2：优先保留 2 瓶 held 初星黒酢 + ブーストエキス + 未超上限 tier 1 初星水，淘汰第 3 瓶超上限初星黒酢
        kept = drink_keep.keep_indices(
            entries,
            4,
            ["初星黒酢", "ブーストエキス"],
            profession="集中",
            max_counts={"初星黒酢": 2},
        )
        self.assertEqual(kept, {1, 2, 3, 4})

        # 当与禁用饮料竞争时，超上限非禁用副本（tier 2）仍高于禁用饮料（tier 3）
        entries_with_disabled = [
            {"group": "received", "name": "初星黒酢"},        # copy_idx=1 >= 1 -> tier 2
            {"group": "held", "name": "初星黒酢"},            # copy_idx=0 < 1 -> tier 0
            {"group": "held", "name": "初星スペシャル青汁"},   # disabled -> tier 3（即便同时在 max_counts 中）
        ]
        kept_vs_disabled = drink_policy.rank_keep_drinks(
            entries_with_disabled,
            2,
            ["初星黒酢"],
            disabled=["初星スペシャル青汁"],
            profession="集中",
            max_counts={"初星黒酢": 1, "初星スペシャル青汁": 1},
        )
        self.assertEqual(kept_vs_disabled, {0, 1})

    def test_unconfigured_drink_cap_zero_cap_and_v2_id_cap(self):
        # 未配置饮料触发 max_counts=1：第 2 瓶从 tier 1 降到 tier 2，让位给未超上限的 tier 1 初星水
        entries = [
            {"group": "held", "name": "初星ホエイプロテイン"},
            {"group": "received", "name": "初星ホエイプロテイン"},
            {"group": "received", "name": "初星水"},
        ]
        kept = drink_policy.rank_keep_drinks(
            entries, 2, priority=[], profession="集中", max_counts={"初星ホエイプロテイン": 1},
        )
        self.assertEqual(kept, {0, 2})

        # cap=0（如二战前上限 0）：全部副本降入 tier 2，优先保留其他未超上限饮料，但仍高于 tier 3 禁用
        entries_zero = [
            {"group": "held", "name": "初星湯"},
            {"group": "received", "name": "初星水"},
            {"group": "received", "name": "初星スペシャル青汁"},
        ]
        self.assertEqual(
            drink_policy.rank_keep_drinks(
                entries_zero,
                1,
                priority=["初星湯"],
                disabled=["初星スペシャル青汁"],
                max_counts={"初星湯": 0},
            ),
            {1},
        )
        self.assertEqual(
            drink_policy.rank_keep_drinks(
                entries_zero,
                2,
                priority=["初星湯"],
                disabled=["初星スペシャル青汁"],
                max_counts={"初星湯": 0},
            ),
            {0, 1},
        )

        # rank_keep_drinks_v2 支持整数 drink_id 键的 max_counts
        v2_entries = [
            {"group": "received", "drink_id": 22},
            {"group": "received", "drink_id": 1},
            {"group": "held", "drink_id": 22},
            {"group": "held", "drink_id": 12},
        ]
        self.assertEqual(
            drink_policy.rank_keep_drinks_v2(
                v2_entries,
                3,
                keep_drink_ids=[22, 12],
                profession="集中",
                max_counts={22: 1},
            ),
            {1, 2, 3},
        )

    def test_keep_drink_flow_forwards_max_counts_and_keeps_zero_click_counter_match(self):
        entries = [
            {"position": 360, "group": "received", "selected": True, "name": None, "icon": "r0"},
            {"position": 480, "group": "received", "selected": False, "name": None, "icon": "r1"},
            {"position": 700, "group": "held", "selected": True, "name": None, "icon": "h0"},
            {"position": 820, "group": "held", "selected": True, "name": None, "icon": "h1"},
        ]
        names_by_icon = {"r0": "初星黒酢", "r1": "初星水", "h0": "初星黒酢", "h1": "ブーストエキス"}
        toggles = []
        action = NS(
            _keep_icon_name=lambda row: names_by_icon[row["icon"]],
            _log_throttled=lambda *_a: None,
        )
        ctx = NS(tasker=NS(stopping=False))
        flow = drink_keep.KeepDrinkFlow(
            action,
            ctx,
            priority=["初星黒酢", "ブーストエキス"],
            profession="集中",
            max_counts={"初星黒酢": 1},
        )
        flow.entries = entries
        flow.capacity = 3
        flow.toggle = lambda entry, sel: toggles.append((entry["position"], sel)) or entry.__setitem__("selected", sel)

        self.assertTrue(flow.optimize())
        # 应取消勾选超上限的 received 初星黒酢(360)，补选未超上限的 received 初星水(480)
        self.assertEqual(toggles, [(360, False), (480, True)])

        # 跨区已选 Counter 已满足带 max_counts 的目标组合时，零点击直接确认
        entries_matched = [
            {"position": 360, "group": "received", "selected": True, "name": None, "icon": "r0"},
            {"position": 480, "group": "received", "selected": True, "name": None, "icon": "r1"},
            {"position": 700, "group": "held", "selected": False, "name": None, "icon": "h0"},
            {"position": 820, "group": "held", "selected": True, "name": None, "icon": "h1"},
        ]
        toggles2 = []
        flow2 = drink_keep.KeepDrinkFlow(
            action,
            ctx,
            priority=["初星黒酢", "ブーストエキス"],
            profession="集中",
            max_counts={"初星黒酢": 1},
        )
        flow2.entries = entries_matched
        flow2.capacity = 3
        flow2.toggle = lambda entry, sel: toggles2.append((entry["position"], sel))
        self.assertTrue(flow2.optimize())
        self.assertEqual(toggles2, [])


class TestPurePythonHygieneConstraints(unittest.TestCase):
    def test_owned_files_have_no_maa_import_no_drive_letter_and_line_width_144(self):
        drive_re = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
        owned = (
            ROOT / "extensions" / "hif" / "ui_vision.py",
            ROOT / "extensions" / "hif" / "strategy_v2.py",
            ROOT / "extensions" / "hif" / "drink_vision.py",
            ROOT / "extensions" / "hif" / "drink_policy.py",
            ROOT / "extensions" / "hif" / "drink_keep.py",
            Path(__file__).resolve(),
        )
        for path in owned:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name == "maa" or alias.name.startswith("maa."),
                            f"{path.name} 严禁导入 {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(
                        mod == "maa" or mod.startswith("maa."),
                        f"{path.name} 严禁从 {mod} 导入",
                    )
            for idx, line in enumerate(text.splitlines(), start=1):
                self.assertLessEqual(len(line), 144, f"{path.name}:{idx} 超过 144 字符")
                self.assertIsNone(drive_re.search(line), f"{path.name}:{idx} 不得含盘符字面量")


if __name__ == "__main__":
    unittest.main()
