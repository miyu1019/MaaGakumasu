"""纯 Python 饮料视觉识别（drink_vision）与效果评分策略（drink_policy）单元测试。"""
import importlib
import json
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

from test_hif_behavior import COMMON, PRODUCE, ROOT, hif_patch
from extensions.hif import drink_keep, drink_policy, drink_vision


class DrinkVisionAndPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads(
            (ROOT / "extensions/hif/catalog/hif_drink_catalog.json").read_text(encoding="utf-8")
        )["drinks"]
        cls.image_root = COMMON.hif_resource_root() / "image" / "hif" / "hif_drink_icons"
        cls.templates = drink_vision.load_drink_templates(image_root=cls.image_root, catalog=cls.catalog)
        cls.by_name = {d["name"]: d for d in cls.catalog}

    def _icon_crop(self, name: str):
        drink_id = self.by_name[name]["id"]
        img = cv2.imread(str(self.image_root / f"{drink_id}.webp"))
        self.assertIsNotNone(img, name)
        return cv2.resize(img, (96, 96))[12:84, 12:84]

    def test_pure_python_modules_import_without_maa(self):
        blocked = {k: None for k in ("maa", "maa.context", "maa.custom_action", "maa.agent.agent_server")}
        with patch.dict(sys.modules, blocked):
            for mod_name in ("extensions.hif.drink_vision", "extensions.hif.drink_policy"):
                mod = importlib.import_module(mod_name)
                self.assertIsNotNone(mod)

    def test_loads_all_28_drink_templates(self):
        self.assertEqual(len(self.templates), 28)
        self.assertIn(drink_vision.AOJIRU_NAME, self.templates)

    def test_all_five_high_collision_pairs_never_allow_unsafe_skip(self):
        expected_pairs = [
            ("ほうじ茶", "ほっと緑茶"),
            ("烏龍茶", "ほうじ茶"),
            ("ほっと緑茶", "初星湯"),
            ("ホットコーヒー", "厳選初星ティー"),
            ("ルイボスティー", "おしゃれハーブティー"),
        ]
        self.assertEqual(len(drink_vision.HIGH_COLLISION_PAIRS), 5)
        for bottle, target in expected_pairs:
            with self.subTest(bottle=bottle, target=target):
                crop = self._icon_crop(bottle)
                res = drink_vision.classify_battle_slot_drink(
                    crop, target_names={target}, templates=self.templates,
                )
                self.assertFalse(res["can_skip"], res)
                self.assertTrue(
                    res["reason"].startswith("collision_pair_with_target:")
                    or res["reason"] in ("low_confidence_or_margin", "target_matched")
                    or res["reason"].startswith("target_score_too_close:"),
                    res,
                )

    def test_battle_rarity_bucketing_separates_cross_rarity_pairs(self):
        self.assertEqual(drink_vision.detect_battle_ring_rarity({"R": 0.91, "SR": 0.72, "SSR": 0.68}), "R")
        self.assertIsNone(drink_vision.detect_battle_ring_rarity({"R": 0.85, "SR": 0.83, "SSR": 0.60}))
        self.assertIsNone(drink_vision.detect_battle_ring_rarity({"R": 0.70, "SR": 0.60, "SSR": 0.50}))

        # ほうじ茶 (R) vs ほっと緑茶 (SR)：按 R 稀有度分桶时，SR 目标不在当前桶中且非同稀有度目标可安全跳过
        crop = self._icon_crop("ビタミンドリンク")  # R 级，与 SSR 级目标区分明显
        res = drink_vision.classify_battle_slot_drink(
            crop, target_names={"厳選初星ブレンド"}, templates=self.templates, rarity_hint="R",
        )
        self.assertEqual(res["matched_name"], "ビタミンドリンク")
        self.assertTrue(res["can_skip"], res)

        # 命中目标自身绝不跳过
        hit = drink_vision.classify_battle_slot_drink(
            crop, target_names={"ビタミンドリンク"}, templates=self.templates, rarity_hint="R",
        )
        self.assertFalse(hit["can_skip"])
        self.assertEqual(hit["reason"], "target_matched")

    def test_cross_rarity_higher_target_score_forbids_skip(self):
        # P1-6 回归：即便圆环稀有度误判为 R，若全库中 SR/SSR 目标得分 >= 桶内冠军，严禁判 can_skip=True
        for bottle_name in ("ほっと緑茶", "初星黒酢"):
            with self.subTest(bottle=bottle_name):
                crop = self._icon_crop(bottle_name)
                res = drink_vision.classify_battle_slot_drink(
                    crop, target_names={bottle_name}, templates=self.templates, rarity_hint="R",
                )
                self.assertFalse(res["can_skip"], res)
                self.assertTrue(
                    res["reason"].startswith("cross_rarity_target_higher:")
                    or res["reason"] in ("low_confidence_or_margin", "target_matched"),
                    res,
                )

        # 精确边界：异稀有度目标全库得分 == top_score 时禁跳，严格 < top_score 时才允许跳过
        query = np.zeros((64, 64, 3), dtype=np.uint8)
        query[:, :32] = (20, 120, 220)
        query[:, 32:] = (220, 120, 20)
        qvec = drink_vision._circle_feature(query)
        self.assertIsNotNone(qvec)
        ortho = np.zeros_like(qvec)
        ortho[0] = 1.0
        ortho = ortho - float(np.dot(ortho, qvec)) * qvec
        ortho /= float(np.linalg.norm(ortho))

        def make_vec(cos_val: float) -> np.ndarray:
            return (cos_val * qvec + float(np.sqrt(max(0.0, 1.0 - cos_val * cos_val))) * ortho).astype(np.float32)

        synth_templates = {
            "R瓶A": {"id": 1, "name": "R瓶A", "rarity": "R", "battle_vec": make_vec(0.90), "battle_full_vec": make_vec(0.90)},
            "R瓶B": {"id": 2, "name": "R瓶B", "rarity": "R", "battle_vec": make_vec(0.60), "battle_full_vec": make_vec(0.60)},
            "SR目标同分": {"id": 3, "name": "SR目标同分", "rarity": "SR", "battle_vec": make_vec(0.90), "battle_full_vec": make_vec(0.90)},
            "SR目标低分": {"id": 4, "name": "SR目标低分", "rarity": "SR", "battle_vec": make_vec(0.89), "battle_full_vec": make_vec(0.89)},
        }
        tied = drink_vision.classify_battle_slot_drink(
            query, target_names={"SR目标同分"}, templates=synth_templates, rarity_hint="R",
        )
        self.assertFalse(tied["can_skip"], tied)
        self.assertEqual(tied["reason"], "cross_rarity_target_higher:SR目标同分")

        lower = drink_vision.classify_battle_slot_drink(
            query, target_names={"SR目标低分"}, templates=synth_templates, rarity_hint="R",
        )
        self.assertTrue(lower["can_skip"], lower)

    def test_drink_keep_info_none_still_runs_zero_click_aojiru_ocr(self):
        # L398 回归：i 角标漏检（info is None）时仍须调用 _resolve_keep_name 走无点击青汁 OCR
        aojiru_icon = self._icon_crop(drink_vision.AOJIRU_NAME)
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        clicks = []
        ocr_calls = []
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True))),
            ),
            run_recognition=lambda _node, img, pipeline_override=None: (
                ocr_calls.append(img.shape)
                or NS(hit=True, filtered_results=[NS(text="青汁", score=0.96, box=[0, 0, 20, 20])])
            ),
        )
        action._keep_icon_name = lambda row: "初星水" if row.get("tag") == "water" else None
        flow = drink_keep.KeepDrinkFlow(action, context, priority=[drink_vision.AOJIRU_NAME], disabled=(), profession="集中")
        flow.capacity = 1
        flow.entries = [
            {"position": 350, "group": "received", "selected": False, "icon": aojiru_icon, "info": None, "tag": "aojiru"},
            {"position": 500, "group": "held", "selected": True, "icon": None, "info": None, "tag": "water"},
        ]
        toggled = []
        tops = []
        flow.locate = lambda entry: (None, {"y": entry["position"], "icon": entry["icon"], "info": None, "tag": entry["tag"]})
        flow.top = lambda: tops.append(1)
        flow.toggle = lambda entry, desired: toggled.append((entry["name"], desired)) or entry.__setitem__("selected", desired)

        self.assertTrue(flow.optimize())
        self.assertEqual(flow.entries[0]["name"], drink_vision.AOJIRU_NAME)
        self.assertEqual(clicks, [])
        self.assertEqual(tops, [])
        self.assertEqual(ocr_calls, [(126, 126, 3)])
        self.assertEqual(toggled, [("初星水", False), (drink_vision.AOJIRU_NAME, True)])

        # 非青汁且 info is None：无点击 OCR 返空后安全返回 False 退回基础补选
        ctx_miss = NS(
            tasker=NS(stopping=False, controller=NS(post_click=lambda *_a: self.fail("info=None 不应点击"))),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
        )
        flow_miss = drink_keep.KeepDrinkFlow(action, ctx_miss, priority=[drink_vision.AOJIRU_NAME], disabled=(), profession="集中")
        flow_miss.capacity = 1
        flow_miss.entries = [
            {"position": 350, "group": "received", "selected": False, "icon": aojiru_icon, "info": None, "tag": "aojiru"},
        ]
        flow_miss.locate = lambda entry: (None, {"y": entry["position"], "icon": entry["icon"], "info": None, "tag": entry["tag"]})
        flow_miss.top = lambda: self.fail("info=None 不应触发 top 重置")
        self.assertFalse(flow_miss.optimize())

    def test_drink_keep_delegates_to_drink_vision_and_degrades_when_cv2_is_none(self):
        crop = self._icon_crop("ビタミンドリンク")
        expected_name, expected_scores = drink_vision.match_square_drink_icon(
            crop, catalog=self.catalog, image_root=self.image_root,
        )
        self.assertEqual(drink_keep.icon_name(crop, self.catalog, self.image_root), expected_name)
        self.assertEqual(drink_keep.icon_scores(crop, self.catalog, self.image_root), expected_scores)
        self.assertIs(drink_keep._icon_templates, drink_vision._cached_square_templates)

        frame = np.full((1280, 720, 3), 240, dtype=np.uint8)
        with patch.object(drink_keep, "cv2", None):
            self.assertEqual(drink_keep.page_rows(frame), [])
            self.assertIsNone(drink_keep.scrollbar(frame))
            self.assertIsNone(drink_keep.scroll_delta(frame, frame, 1))
            self.assertEqual(drink_keep.icon_scores(crop, self.catalog, self.image_root), [])
            self.assertIsNone(drink_keep.icon_name(crop, self.catalog, self.image_root))

    def test_aojiru_dark_can_protection_and_juice_label_ocr(self):
        aojiru_crop = self._icon_crop(drink_vision.AOJIRU_NAME)
        res = drink_vision.classify_battle_slot_drink(
            aojiru_crop, target_names={drink_vision.AOJIRU_NAME}, templates=self.templates,
        )
        self.assertFalse(res["can_skip"])
        self.assertTrue(res["is_aojiru_candidate"])

        # 深色非目标罐在目标含青汁且未提供非 SSR 稀有度分桶时也必须保守不跳
        dark_crop = np.full((64, 64, 3), 40, dtype=np.uint8)
        dark_res = drink_vision.classify_battle_slot_drink(
            dark_crop, target_names={drink_vision.AOJIRU_NAME}, templates=self.templates,
        )
        self.assertFalse(dark_res["can_skip"])

        # 青汁罐身 126x126 OCR 兜底
        seen = []

        def ok_ocr(resized, roi):
            seen.append((resized.shape, roi))
            return [NS(text="青汁", score=0.95)]

        self.assertEqual(
            drink_vision.read_juice_label_crop(aojiru_crop, ok_ocr, catalog=self.catalog),
            drink_vision.AOJIRU_NAME,
        )
        self.assertEqual(seen, [((126, 126, 3), [38, 43, 49, 47])])

        # 低置信度或无关文本不命中
        self.assertIsNone(
            drink_vision.read_juice_label_crop(aojiru_crop, lambda _i, _r: [NS(text="青汁", score=0.85)], catalog=self.catalog)
        )
        self.assertIsNone(
            drink_vision.read_juice_label_crop(aojiru_crop, lambda _i, _r: [NS(text="緑茶", score=0.99)], catalog=self.catalog)
        )

    def test_graceful_degradation_when_cv2_is_none(self):
        crop = np.full((64, 64, 3), 120, dtype=np.uint8)
        with patch.object(drink_vision, "cv2", None):
            self.assertEqual(drink_vision.load_drink_templates(image_root=self.image_root, catalog=self.catalog), {})
            res = drink_vision.classify_battle_slot_drink(crop, target_names={"初星水"}, templates=self.templates)
            self.assertFalse(res["can_skip"])
            self.assertEqual(res["reason"], "cv2_or_crop_unavailable")
            self.assertEqual(drink_vision.match_square_drink_icon(crop, catalog=self.catalog), (None, []))
            self.assertIsNone(drink_vision.read_juice_label_crop(crop, lambda *_: [NS(text="青汁", score=0.99)]))

    def test_drink_policy_effect_scoring_and_disabled_protection(self):
        # 青汁全 6 职业默认 -10 垫底，严格输给干净的 初星水 / 烏龍茶，仅高于禁用饮料
        all_professions = ("好调", "集中", "好印象", "元気", "全力", "強気")
        for prof in all_professions:
            with self.subTest(profession=prof):
                aojiru_score = drink_policy.score_drink("初星スペシャル青汁", prof)
                self.assertEqual(aojiru_score[0], -10)
                self.assertLess(aojiru_score, drink_policy.score_drink("初星水", prof))
                self.assertLess(aojiru_score, drink_policy.score_drink("烏龍茶", prof))
                pick_clean = drink_policy.choose_fallback_drink(
                    ["初星スペシャル青汁", "初星水", "烏龍茶"], profession=prof,
                )
                self.assertEqual(pick_clean, 1)
                # 其余候选均禁用时，未禁用的青汁仍高于禁用饮料
                pick_only_enabled = drink_policy.choose_fallback_drink(
                    ["初星水", "初星スペシャル青汁"],
                    profession=prof,
                    disabled_names=["初星水"],
                )
                self.assertEqual(pick_only_enabled, 1)

        # 流派专属效果：好印象喝おしゃれハーブティー(85分) > 非本流派 初星スーパーソーダ(0分)
        self.assertGreater(
            drink_policy.score_drink("おしゃれハーブティー", "好印象")[0],
            drink_policy.score_drink("初星スーパーソーダ", "好印象")[0],
        )
        # 禁用饮料绝不复活，即使效果评分最高
        idx = drink_policy.choose_fallback_drink(
            ["初星スペシャル青汁", "初星水", "初星ホエイプロテイン"],
            profession="集中",
            disabled_names=["初星スペシャル青汁"],
        )
        self.assertEqual(idx, 2)  # 初星ホエイプロテイン (cardUsesRemaining+=1, 81分) 胜过 初星水

        # 满栏保留：用户显式名单绝对优先（含显式配置青汁），未配置按流派效果评分，disabled 垫底
        entries = [
            {"name": "初星水", "group": "received"},
            {"name": "初星スペシャル青汁", "group": "received"},
            {"name": "烏龍茶", "group": "held"},
            {"name": "初星ホエイプロテイン", "group": "held"},
        ]
        # 用户显式配置 烏龍茶 第一，但禁用 青汁；容量 2 -> 必保 烏龍茶，第 2 瓶按效果兜底选 初星ホエイプロテイン
        kept = drink_keep.keep_indices(
            entries, 2, priority=["烏龍茶"], disabled=["初星スペシャル青汁"], profession="集中",
        )
        self.assertEqual(kept, {2, 3})

        # 用户显式名单配置青汁时仍最高优先，不受 -10 默认分影响
        kept_explicit_aojiru = drink_keep.keep_indices(
            entries, 2, priority=["初星スペシャル青汁"], disabled=(), profession="集中",
        )
        self.assertEqual(kept_explicit_aojiru, {1, 3})

    def test_default_drink_profiles_has_no_legacy_disabled_field(self):
        raw = json.loads((ROOT / "extensions/hif/defaults/strategy_v2.json").read_text(encoding="utf-8"))
        for prof, cfg in raw.get("professions", {}).items():
            drinks_cfg = cfg.get("drinks", {})
            for entry in drinks_cfg.get("battle_rules", []):
                self.assertNotIn("disabled", entry, f"{prof} 含遗留 disabled 字段: {entry}")
        self.assertEqual(raw["professions"]["集中"]["drinks"]["disabled_drink_ids"], [19])

    def test_supply_drink_receive_uses_effect_fallback_without_reviving_disabled(self):
        action = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        clicks = []
        context = NS(
            tasker=NS(stopping=False, controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
                post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
            )),
            get_node_data=lambda _n: {},
        )
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 2)
        names = iter(["初星水", "初星スペシャル青汁", "初星ホエイプロテイン", "初星ホエイプロテイン"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]
        with hif_patch("_hif_drink_priority_names", side_effect=[[], ["初星スペシャル青汁"]]), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(context, None))
        # 前3次扫三瓶，第4次复选兜底第3瓶 初星ホエイプロテイン（跳过禁用的青汁且胜过第1瓶初星水），第5次点受け取る
        self.assertEqual(clicks[3], action.SUPPLY_DRINK_SLOTS[2])
        self.assertEqual(clicks[4], (360, 1090))


if __name__ == "__main__":
    unittest.main()
