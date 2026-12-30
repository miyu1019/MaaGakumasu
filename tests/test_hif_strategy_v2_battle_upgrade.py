"""HIF Schema v2 战斗与换卡升级扩展字段（压缩插入位/安全再动/排除卡、换出强化策略、饮料单回合上限）回归测试。"""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import strategy_v2


class TestStrategyV2BattleUpgradeExtensions(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = strategy_v2.load_catalog()

    def test_exported_constants_and_legacy_defaults_byte_identical(self) -> None:
        self.assertEqual(
            strategy_v2.VALID_SWAP_OUT_UPGRADE_POLICIES,
            ("prefer_unupgraded", "inherit_for_preferred", "prefer_upgraded"),
        )
        self.assertEqual(
            strategy_v2.VALID_SWAP_OUT_CARD_UPGRADE_PREFS,
            ("inherit", "prefer_unupgraded", "prefer_upgraded"),
        )
        self.assertEqual(strategy_v2.DEFAULT_SWAP_OUT_UPGRADE_POLICY, "prefer_unupgraded")
        self.assertEqual(strategy_v2.DEFAULT_SWAP_OUT_CARD_UPGRADE_PREF, "inherit")
        self.assertIs(strategy_v2.DEFAULT_COMPRESSION_PRIORITIZE_SAFE_EXTRA_PLAY, True)

        # 空白骨架与内置默认策略均不写入任何新增可选键，确保老配置归一化字节完全不变
        blank = strategy_v2.blank_strategy_v2()
        self.assertEqual(strategy_v2.validate_strategy_v2(blank, catalog=self.catalog), [])
        self.assertEqual(strategy_v2.normalize_strategy_v2(blank), blank)
        for prof in strategy_v2.PROFESSIONS:
            p = blank["professions"][prof]
            self.assertNotIn("early_deck_compression", p["battle"], msg=prof)
            self.assertNotIn("swap_out_upgrade_policy", p["acquisition"], msg=prof)
            self.assertEqual(p["acquisition"]["swap_out_options"], {}, msg=prof)

        defaults_path = ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json"
        raw_doc = json.loads(defaults_path.read_text(encoding="utf-8"))
        expected_canonical_bytes = (json.dumps(raw_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self.assertEqual(strategy_v2.validate_strategy_v2(raw_doc, catalog=self.catalog), [])
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "defaults_rt.json"
            saved = strategy_v2.save_strategy_v2(tmp, raw_doc, path=out_path, catalog=self.catalog)
            self.assertEqual(saved, raw_doc)
            self.assertEqual(out_path.read_bytes(), expected_canonical_bytes)
            reloaded = strategy_v2.load_strategy_v2(tmp, path=out_path, catalog=self.catalog)
            self.assertEqual(reloaded, raw_doc)

    def test_early_deck_compression_new_fields_validation_normalization_and_projection(self) -> None:
        cfg = strategy_v2.blank_strategy_v2()
        # 1) 完整非默认配置：小数优先级、关闭安全再动、排除 2 张卡 + 保留旧 scope
        cfg["professions"]["集中"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "min_remaining_turns": 5,
            "scope": "include_configured",
            "priority": 11.5,
            "prioritize_safe_extra_play": False,
            "exclude_card_ids": [762, 163],
        }
        # 2) 全部新字段显式填默认值：归一化后全部省略，仅留核心 3 键
        cfg["professions"]["好调"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "min_remaining_turns": 4,
            "scope": "unconfigured_only",
            "priority": None,
            "prioritize_safe_extra_play": True,
            "exclude_card_ids": [],
        }
        # 3) 容差内浮点整数与 0.0 / -0.0 归一化为 int
        cfg["professions"]["好印象"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "priority": 0.0,
        }
        cfg["professions"]["元気"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "priority": 12.0,
            "prioritize_safe_extra_play": True,
            "exclude_card_ids": [816],
        }
        # 4) 关闭态携带合法新字段：归一化整体省略
        cfg["professions"]["全力"]["battle"]["early_deck_compression"] = {
            "enabled": False,
            "min_remaining_turns": 6,
            "scope": "include_configured",
            "priority": 8.5,
            "prioritize_safe_extra_play": False,
            "exclude_card_ids": [762],
        }
        cfg["professions"]["強気"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "priority": -0.0,
        }

        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])
        snap = copy.deepcopy(cfg)
        norm = strategy_v2.normalize_strategy_v2(cfg)
        self.assertEqual(cfg, snap)

        edc_conc = norm["professions"]["集中"]["battle"]["early_deck_compression"]
        self.assertEqual(
            edc_conc,
            {
                "enabled": True,
                "min_remaining_turns": 5,
                "scope": "include_configured",
                "priority": 11.5,
                "prioritize_safe_extra_play": False,
                "exclude_card_ids": [762, 163],
            },
        )
        self.assertEqual(
            norm["professions"]["好调"]["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )
        edc_ki = norm["professions"]["好印象"]["battle"]["early_deck_compression"]
        self.assertEqual(edc_ki["priority"], 0)
        self.assertIs(type(edc_ki["priority"]), int)
        self.assertNotIn("prioritize_safe_extra_play", edc_ki)
        self.assertNotIn("exclude_card_ids", edc_ki)

        edc_gk = norm["professions"]["元気"]["battle"]["early_deck_compression"]
        self.assertEqual(edc_gk["priority"], 12)
        self.assertIs(type(edc_gk["priority"]), int)
        self.assertNotIn("prioritize_safe_extra_play", edc_gk)
        self.assertEqual(edc_gk["exclude_card_ids"], [816])

        self.assertNotIn("early_deck_compression", norm["professions"]["全力"]["battle"])

        edc_tk = norm["professions"]["強気"]["battle"]["early_deck_compression"]
        self.assertEqual(edc_tk["priority"], 0)
        self.assertIs(type(edc_tk["priority"]), int)

        # 直接 normalize 对重复 exclude_card_ids 保序去重
        dup_cfg = strategy_v2.blank_strategy_v2()
        dup_cfg["professions"]["集中"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "exclude_card_ids": [762, 163, 762, 816, 163],
        }
        dup_norm = strategy_v2.normalize_strategy_v2(dup_cfg)
        self.assertEqual(
            dup_norm["professions"]["集中"]["battle"]["early_deck_compression"]["exclude_card_ids"],
            [762, 163, 816],
        )

        # 视图投影校验（含原配置与归一化配置均一致、不污染入参）
        view_conc = strategy_v2.project_profession_view(cfg["professions"]["集中"], "集中", catalog=self.catalog)
        self.assertEqual(cfg, snap)
        self.assertEqual(view_conc["battle"]["early_deck_compression"], edc_conc)
        self.assertEqual(
            view_conc["battle"]["early_deck_compression_exclude_names"],
            ["脚光+", "国民的アイドル+"],
        )

        view_kt = strategy_v2.project_profession_view(cfg["professions"]["好调"], "好调", catalog=self.catalog)
        self.assertEqual(
            view_kt["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )
        self.assertEqual(view_kt["battle"]["early_deck_compression_exclude_names"], [])

        view_zl = strategy_v2.project_profession_view(cfg["professions"]["全力"], "全力", catalog=self.catalog)
        self.assertEqual(
            view_zl["battle"]["early_deck_compression"],
            {"enabled": False, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )
        self.assertEqual(view_zl["battle"]["early_deck_compression_exclude_names"], [])

        # save_strategy_v2 + load_profession_view 落盘往返
        with tempfile.TemporaryDirectory() as tmp:
            saved = strategy_v2.save_strategy_v2(tmp, cfg, catalog=self.catalog)
            self.assertEqual(saved, norm)
            reloaded = strategy_v2.load_strategy_v2(tmp, catalog=self.catalog)
            self.assertEqual(reloaded, norm)
            loaded_view = strategy_v2.load_profession_view(tmp, "集中", catalog=self.catalog)
            self.assertEqual(loaded_view["battle"]["early_deck_compression"], edc_conc)
            self.assertEqual(
                loaded_view["battle"]["early_deck_compression_exclude_names"],
                ["脚光+", "国民的アイドル+"],
            )

    def test_early_deck_compression_invalid_values_rejected_and_not_swallowed(self) -> None:
        invalid_cases = [
            ("priority_neg", {"enabled": True, "priority": -0.1}, "priority", True),
            ("priority_neg_int", {"enabled": True, "priority": -1}, "priority", True),
            ("priority_bool_true", {"enabled": True, "priority": True}, "priority", True),
            ("priority_bool_false", {"enabled": True, "priority": False}, "priority", True),
            ("priority_nan", {"enabled": True, "priority": float("nan")}, "priority", True),
            ("priority_inf", {"enabled": True, "priority": float("inf")}, "priority", True),
            ("priority_ninf", {"enabled": True, "priority": float("-inf")}, "priority", True),
            ("priority_str", {"enabled": True, "priority": "11.5"}, "priority", True),
            ("priority_list", {"enabled": True, "priority": [11]}, "priority", True),
            ("priority_disabled_neg", {"enabled": False, "priority": -1}, "priority", True),
            ("safe_ep_none", {"enabled": True, "prioritize_safe_extra_play": None}, "prioritize_safe_extra_play", True),
            ("safe_ep_int_1", {"enabled": True, "prioritize_safe_extra_play": 1}, "prioritize_safe_extra_play", True),
            ("safe_ep_int_0", {"enabled": True, "prioritize_safe_extra_play": 0}, "prioritize_safe_extra_play", True),
            ("safe_ep_str", {"enabled": True, "prioritize_safe_extra_play": "true"}, "prioritize_safe_extra_play", True),
            ("safe_ep_disabled_bad", {"enabled": False, "prioritize_safe_extra_play": "no"}, "prioritize_safe_extra_play", True),
            ("exclude_none", {"enabled": True, "exclude_card_ids": None}, "exclude_card_ids", True),
            ("exclude_int", {"enabled": True, "exclude_card_ids": 762}, "exclude_card_ids", True),
            ("exclude_str", {"enabled": True, "exclude_card_ids": ["762"]}, "exclude_card_ids", True),
            ("exclude_bool", {"enabled": True, "exclude_card_ids": [True]}, "exclude_card_ids", True),
            ("exclude_zero", {"enabled": True, "exclude_card_ids": [0]}, "exclude_card_ids", True),
            ("exclude_neg", {"enabled": True, "exclude_card_ids": [-5]}, "exclude_card_ids", True),
            ("exclude_unknown", {"enabled": True, "exclude_card_ids": [999999]}, "exclude_card_ids", True),
            ("exclude_dup", {"enabled": True, "exclude_card_ids": [762, 762]}, "重复 card_id 762", False),
            ("exclude_disabled_bad_type", {"enabled": False, "exclude_card_ids": [True]}, "exclude_card_ids", True),
            ("exclude_disabled_unknown", {"enabled": False, "exclude_card_ids": [999999]}, "exclude_card_ids", False),
            ("unknown_key", {"enabled": True, "priority": 10, "bogus": 1}, "含不支持字段", True),
        ]
        for label, bad_edc, keyword, must_survive_normalize in invalid_cases:
            with self.subTest(case=label):
                bad = strategy_v2.blank_strategy_v2()
                bad["professions"]["集中"]["battle"]["early_deck_compression"] = bad_edc
                errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
                self.assertTrue(any(keyword in e for e in errs), msg=f"{label}: {errs}")
                if must_survive_normalize:
                    norm_bad = strategy_v2.normalize_strategy_v2(bad)
                    errs_after = strategy_v2.validate_strategy_v2(norm_bad, catalog=self.catalog)
                    self.assertTrue(
                        any(keyword in e for e in errs_after),
                        msg=f"normalize 吞掉了非法配置 {label}: {norm_bad}",
                    )

    def test_acquisition_swap_out_upgrade_policy_and_per_card_preference(self) -> None:
        cat = self.catalog
        custom_cid = next(iter(cat.custom_options_by_card_id))
        custom_name = cat.card_name(custom_cid)
        custom_base = strategy_v2.canonical_card_base_name(custom_name)
        custom_opt = cat.custom_options_by_card_id[custom_cid][0]

        cfg = strategy_v2.blank_strategy_v2()
        # 集中：显式默认 swap_out_upgrade_policy 落盘省略；保留既有 allow_customized/prefer_uncustomized 条目
        conc_acq = cfg["professions"]["集中"]["acquisition"]
        conc_acq["swap_out_upgrade_policy"] = "prefer_unupgraded"
        conc_acq["swap_out_options"] = {
            # 与 CrossLangVectorsQa 黄金样本一致：无 upgrade_preference 时原样保留
            "667": {"prefer_uncustomized": True, "allow_customized": True},
            # 含默认 upgrade_preference="inherit" 且另有既有键：仅剥离 upgrade_preference
            "111": {"prefer_uncustomized": False, "allow_customized": True, "upgrade_preference": "inherit"},
            # 仅含默认 upgrade_preference="inherit"：精简后整项移除
            "752": {"upgrade_preference": "inherit"},
            # 仅含非默认 upgrade_preference：保留精简项，投影时 allow_customized 保持默认 True
            "762": {"upgrade_preference": "prefer_upgraded"},
            # 同时含定制保护：allow_customized 仍被 protect_from_swap_out 覆写为 False，upgrade_preference 保留
            str(custom_cid): {"prefer_uncustomized": False, "allow_customized": True, "upgrade_preference": "prefer_unupgraded"},
        }
        conc_acq["customizations"] = [
            {"card_id": custom_cid, "options": [custom_opt["name"]], "protect_from_swap_out": True},
        ]

        # 好调 / 全力：测试其余两个合法全局枚举值
        cfg["professions"]["好调"]["acquisition"]["swap_out_upgrade_policy"] = "inherit_for_preferred"
        cfg["professions"]["全力"]["acquisition"]["swap_out_upgrade_policy"] = "prefer_upgraded"

        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=cat), [])
        snap = copy.deepcopy(cfg)
        norm = strategy_v2.normalize_strategy_v2(cfg)
        self.assertEqual(cfg, snap)

        norm_conc = norm["professions"]["集中"]["acquisition"]
        self.assertNotIn("swap_out_upgrade_policy", norm_conc)
        self.assertEqual(
            norm_conc["swap_out_options"],
            {
                "667": {"prefer_uncustomized": True, "allow_customized": True},
                "111": {"prefer_uncustomized": False, "allow_customized": True},
                "762": {"upgrade_preference": "prefer_upgraded"},
                str(custom_cid): {
                    "prefer_uncustomized": False,
                    "allow_customized": True,
                    "upgrade_preference": "prefer_unupgraded",
                },
            },
        )
        self.assertNotIn("752", norm_conc["swap_out_options"])
        self.assertEqual(norm["professions"]["好调"]["acquisition"]["swap_out_upgrade_policy"], "inherit_for_preferred")
        self.assertEqual(norm["professions"]["全力"]["acquisition"]["swap_out_upgrade_policy"], "prefer_upgraded")

        # 投影检查：保留 swap_out_options 二元组 100% 兼容，同时投影策略与逐卡偏好
        view_conc = strategy_v2.project_profession_view(norm["professions"]["集中"], "集中", catalog=cat)
        acq_view = view_conc["acquisition"]
        self.assertEqual(acq_view["swap_out_upgrade_policy"], "prefer_unupgraded")
        self.assertEqual(acq_view["swap_out_options"]["思考の基本"], (True, True))
        self.assertEqual(acq_view["swap_out_options"]["静かな意志"], (False, True))
        self.assertEqual(acq_view["swap_out_options"]["脚光"], (True, True))
        self.assertEqual(acq_view["swap_out_options"][custom_base], (False, False))
        self.assertEqual(
            acq_view["swap_out_upgrade_preferences"],
            {"脚光": "prefer_upgraded", custom_base: "prefer_unupgraded"},
        )
        self.assertEqual(
            acq_view["swap_out_upgrade_preferences_by_id"],
            {762: "prefer_upgraded", custom_cid: "prefer_unupgraded"},
        )

        view_kt = strategy_v2.project_profession_view(norm["professions"]["好调"], "好调", catalog=cat)
        self.assertEqual(view_kt["acquisition"]["swap_out_upgrade_policy"], "inherit_for_preferred")
        self.assertEqual(view_kt["acquisition"]["swap_out_upgrade_preferences"], {})
        self.assertEqual(view_kt["acquisition"]["swap_out_upgrade_preferences_by_id"], {})

        view_zl = strategy_v2.project_profession_view(norm["professions"]["全力"], "全力", catalog=cat)
        self.assertEqual(view_zl["acquisition"]["swap_out_upgrade_policy"], "prefer_upgraded")

        # 非法值校验与 normalize 不吞错检查
        for bad_policy in ("inherit", "", "all", None, True, False, 1, [], {}):
            with self.subTest(bad_policy=bad_policy):
                bad = strategy_v2.blank_strategy_v2()
                bad["professions"]["集中"]["acquisition"]["swap_out_upgrade_policy"] = bad_policy
                errs = strategy_v2.validate_strategy_v2(bad, catalog=cat)
                self.assertTrue(any("swap_out_upgrade_policy" in e for e in errs), msg=errs)
                norm_bad = strategy_v2.normalize_strategy_v2(bad)
                self.assertTrue(
                    any("swap_out_upgrade_policy" in e for e in strategy_v2.validate_strategy_v2(norm_bad, catalog=cat)),
                    msg=f"normalize 吞掉了非法 swap_out_upgrade_policy={bad_policy!r}",
                )

        for bad_pref in ("inherit_for_preferred", "", "default", None, True, False, 1, [], {}):
            with self.subTest(bad_pref=bad_pref):
                bad = strategy_v2.blank_strategy_v2()
                bad["professions"]["集中"]["acquisition"]["swap_out_options"] = {
                    "667": {"upgrade_preference": bad_pref},
                }
                errs = strategy_v2.validate_strategy_v2(bad, catalog=cat)
                self.assertTrue(any("upgrade_preference" in e for e in errs), msg=errs)
                norm_bad = strategy_v2.normalize_strategy_v2(bad)
                self.assertTrue(
                    any("upgrade_preference" in e for e in strategy_v2.validate_strategy_v2(norm_bad, catalog=cat)),
                    msg=f"normalize 吞掉了非法 upgrade_preference={bad_pref!r}",
                )

        # 非法键 + 空/默认项也不得被 normalize 静默吞掉
        bad_key_cfg = strategy_v2.blank_strategy_v2()
        bad_key_cfg["professions"]["集中"]["acquisition"]["swap_out_options"] = {
            "abc": {"upgrade_preference": "inherit"},
        }
        norm_bad_key = strategy_v2.normalize_strategy_v2(bad_key_cfg)
        self.assertTrue(
            any("swap_out_options.abc" in e for e in strategy_v2.validate_strategy_v2(norm_bad_key, catalog=cat)),
        )

    def test_drinks_max_uses_per_turn_validation_normalization_and_projection(self) -> None:
        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["drinks"]["battle_rules"] = [
            {
                "id": "dr_turn_cap_1",
                "drink_id": 14,
                "trigger": "remaining_turn",
                "turn": 6,
                "max_uses_per_turn": 1,
                "conditions": [],
                "retrieve_card_ids": [],
            },
            {
                "id": "dr_turn_cap_none",
                "drink_id": 22,
                "trigger": "combo_only",
                "max_uses_per_turn": None,
                "conditions": [],
                "retrieve_card_ids": [762],
            },
            {
                "id": "dr_turn_cap_omitted",
                "drink_id": 12,
                "trigger": "first_turn",
                "conditions": [],
                "retrieve_card_ids": [],
            },
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])

        snap = copy.deepcopy(cfg)
        norm = strategy_v2.normalize_strategy_v2(cfg)
        self.assertEqual(cfg, snap)
        n0, n1, n2 = norm["professions"]["集中"]["drinks"]["battle_rules"]
        self.assertEqual(n0["max_uses_per_turn"], 1)
        self.assertNotIn("max_uses_per_turn", n1)
        self.assertNotIn("max_uses_per_turn", n2)

        view = strategy_v2.project_profession_view(norm["professions"]["集中"], "集中", catalog=self.catalog)
        v0, v1, v2 = view["drinks"]["battle_rules"]
        self.assertEqual(v0["max_uses_per_turn"], 1)
        self.assertIsNone(v1["max_uses_per_turn"])
        self.assertIsNone(v2["max_uses_per_turn"])

        # save_strategy_v2 往返
        with tempfile.TemporaryDirectory() as tmp:
            saved = strategy_v2.save_strategy_v2(tmp, cfg, catalog=self.catalog)
            self.assertEqual(saved, norm)
            reloaded_view = strategy_v2.load_profession_view(tmp, "集中", catalog=self.catalog)
            self.assertEqual(reloaded_view["drinks"]["battle_rules"][0]["max_uses_per_turn"], 1)
            self.assertIsNone(reloaded_view["drinks"]["battle_rules"][1]["max_uses_per_turn"])

        for bad_val in (0, -1, -99, True, False, 1.0, 1.5, "1", [], {}):
            with self.subTest(bad_max_uses_per_turn=bad_val):
                bad = copy.deepcopy(cfg)
                bad["professions"]["集中"]["drinks"]["battle_rules"][0]["max_uses_per_turn"] = bad_val
                errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
                self.assertTrue(any("max_uses_per_turn" in e for e in errs), msg=errs)
                norm_bad = strategy_v2.normalize_strategy_v2(bad)
                self.assertTrue(
                    any("max_uses_per_turn" in e for e in strategy_v2.validate_strategy_v2(norm_bad, catalog=self.catalog)),
                    msg=f"normalize 吞掉了非法 max_uses_per_turn={bad_val!r}",
                )

    def test_share_package_roundtrip_normalization_and_validation_for_all_five_fields(self) -> None:
        src = strategy_v2.blank_strategy_v2()
        prof = src["professions"]["集中"]
        prof["battle"]["priority_card_ids"] = [816, 762, 163]
        prof["battle"]["early_deck_compression"] = {
            "enabled": True,
            "min_remaining_turns": 5,
            "scope": "include_configured",
            "priority": 11.5,
            "prioritize_safe_extra_play": False,
            "exclude_card_ids": [762, 163],
        }
        prof["acquisition"]["swap_out_upgrade_policy"] = "inherit_for_preferred"
        prof["acquisition"]["swap_out_options"] = {
            "667": {"prefer_uncustomized": True, "allow_customized": True, "upgrade_preference": "inherit"},
            "752": {"upgrade_preference": "inherit"},
            "111": {"upgrade_preference": "prefer_upgraded"},
        }
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_s1",
                "drink_id": 14,
                "trigger": "remaining_turn",
                "turn": 5,
                "max_uses_per_turn": 1,
                "conditions": [],
                "retrieve_card_ids": [],
            },
            {
                "id": "dr_s2",
                "drink_id": 22,
                "trigger": "combo_only",
                "max_uses_per_turn": None,
                "conditions": [],
                "retrieve_card_ids": [],
            },
        ]
        src_snap = copy.deepcopy(src)

        pkg = strategy_v2.export_share_package(src, "集中", modules=strategy_v2.ALL_SHARE_MODULES, catalog=self.catalog)
        self.assertEqual(src, src_snap)
        self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession="集中", catalog=self.catalog), [])

        self.assertEqual(
            pkg["data"]["battle"]["early_deck_compression"],
            {
                "enabled": True,
                "min_remaining_turns": 5,
                "scope": "include_configured",
                "priority": 11.5,
                "prioritize_safe_extra_play": False,
                "exclude_card_ids": [762, 163],
            },
        )
        self.assertEqual(pkg["data"]["acquisition"]["swap_out_upgrade_policy"], "inherit_for_preferred")
        self.assertEqual(
            pkg["data"]["acquisition"]["swap_out_options"],
            {
                "667": {"prefer_uncustomized": True, "allow_customized": True},
                "111": {"upgrade_preference": "prefer_upgraded"},
            },
        )
        self.assertEqual(pkg["data"]["drinks"]["battle_rules"][0]["max_uses_per_turn"], 1)
        self.assertNotIn("max_uses_per_turn", pkg["data"]["drinks"]["battle_rules"][1])

        # 导入含显式默认值的分享包时同样自动归一化省略，且不污染输入包
        raw_pkg = copy.deepcopy(pkg)
        raw_pkg["data"]["battle"]["early_deck_compression"]["priority"] = None
        raw_pkg["data"]["battle"]["early_deck_compression"]["prioritize_safe_extra_play"] = True
        raw_pkg["data"]["battle"]["early_deck_compression"]["exclude_card_ids"] = []
        raw_pkg["data"]["acquisition"]["swap_out_upgrade_policy"] = "prefer_unupgraded"
        raw_pkg["data"]["acquisition"]["swap_out_options"]["111"] = {"upgrade_preference": "inherit"}
        raw_pkg["data"]["drinks"]["battle_rules"][0]["max_uses_per_turn"] = None
        raw_pkg_snap = copy.deepcopy(raw_pkg)

        imported = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(), raw_pkg, target_profession="集中", catalog=self.catalog,
        )
        self.assertEqual(raw_pkg, raw_pkg_snap)
        imp_prof = imported["professions"]["集中"]
        self.assertEqual(
            imp_prof["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 5, "scope": "include_configured"},
        )
        self.assertNotIn("swap_out_upgrade_policy", imp_prof["acquisition"])
        self.assertEqual(
            imp_prof["acquisition"]["swap_out_options"],
            {"667": {"prefer_uncustomized": True, "allow_customized": True}},
        )
        self.assertNotIn("max_uses_per_turn", imp_prof["drinks"]["battle_rules"][0])

        # 分享包校验拦截 5 类非法输入
        bad_mutators = [
            ("edc_priority", lambda p: p["data"]["battle"]["early_deck_compression"].__setitem__("priority", -2)),
            (
                "edc_safe_ep",
                lambda p: p["data"]["battle"]["early_deck_compression"].__setitem__("prioritize_safe_extra_play", "no"),
            ),
            ("edc_exclude", lambda p: p["data"]["battle"]["early_deck_compression"].__setitem__("exclude_card_ids", [999999])),
            ("swap_policy", lambda p: p["data"]["acquisition"].__setitem__("swap_out_upgrade_policy", "invalid")),
            (
                "swap_pref",
                lambda p: p["data"]["acquisition"]["swap_out_options"].__setitem__("111", {"upgrade_preference": "bad"}),
            ),
            ("drink_turn_cap", lambda p: p["data"]["drinks"]["battle_rules"][0].__setitem__("max_uses_per_turn", 0)),
        ]
        for label, mutate in bad_mutators:
            with self.subTest(bad_share=label):
                bad_pkg = copy.deepcopy(pkg)
                mutate(bad_pkg)
                self.assertTrue(
                    strategy_v2.validate_share_package(bad_pkg, expected_profession="集中", catalog=self.catalog),
                    msg=f"分享包应拒绝 {label}",
                )
                with self.assertRaises(ValueError):
                    strategy_v2.import_share_package(
                        strategy_v2.blank_strategy_v2(), bad_pkg, target_profession="集中", catalog=self.catalog,
                    )

    def test_strategy_v2_imports_cleanly_without_maa(self) -> None:
        script = """
import importlib, pathlib, sys
sys.path.insert(0, str(pathlib.Path.cwd()))
class _BlockMaa:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'maa' or fullname.startswith('maa.'):
            raise ImportError(f'blocked {fullname}')
sys.meta_path.insert(0, _BlockMaa())
mod = importlib.import_module('extensions.hif.strategy_v2')
assert mod.VALID_SWAP_OUT_UPGRADE_POLICIES == ('prefer_unupgraded', 'inherit_for_preferred', 'prefer_upgraded')
assert mod.VALID_SWAP_OUT_CARD_UPGRADE_PREFS == ('inherit', 'prefer_unupgraded', 'prefer_upgraded')
assert not any(k == 'maa' or k.startswith('maa.') for k in sys.modules)
"""
        proc = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")


if __name__ == "__main__":
    unittest.main()
