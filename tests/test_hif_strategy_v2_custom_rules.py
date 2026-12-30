"""HIF Schema v2 定制卡规则、早中期压缩、扩展 HUD 指标与饮料手牌前提回归测试。"""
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

from extensions.hif import card_semantics, strategy_v2


class TestStrategyV2CustomRulesAndExtensions(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = strategy_v2.load_catalog()
        cls.customizable_cid = 762 if 762 in cls.catalog.custom_options_by_card_id else next(
            iter(cls.catalog.custom_options_by_card_id)
        )
        cls.custom_opts = cls.catalog.custom_options_by_card_id[cls.customizable_cid]
        cls.non_customizable_cid = next(
            cid for cid in sorted(cls.catalog.card_ids) if cid not in cls.catalog.custom_options_by_card_id
        )
        own_opt_ids = {opt["id"] for opt in cls.custom_opts}
        cls.foreign_opt_id = next(
            opt["id"]
            for cid, opts in cls.catalog.custom_options_by_card_id.items()
            if cid != cls.customizable_cid
            for opt in opts
            if opt["id"] not in own_opt_ids
        )

    def test_defaults_and_legacy_configs_load_without_breakage(self) -> None:
        defaults_path = ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json"
        data = json.loads(defaults_path.read_text(encoding="utf-8"))
        self.assertEqual(strategy_v2.validate_strategy_v2(data, catalog=self.catalog), [])

        with tempfile.TemporaryDirectory() as tmp:
            rt_path = Path(tmp) / "defaults_rt.json"
            saved = strategy_v2.save_strategy_v2(tmp, data, path=rt_path, catalog=self.catalog)
            self.assertEqual(saved, data)
            self.assertEqual(strategy_v2.load_strategy_v2(tmp, path=rt_path, catalog=self.catalog), data)

        conc_view = strategy_v2.project_profession_view(data["professions"]["集中"], "集中", catalog=self.catalog)
        self.assertNotIn("decision_mode", conc_view["battle"])
        self.assertIs(conc_view["battle"]["prefer_customized"], True)
        self.assertEqual(
            conc_view["battle"]["early_deck_compression"],
            {"enabled": False, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )
        self.assertEqual(conc_view["battle"]["followup_rules"]["国民的アイドル+"]["source_custom_filter"], "any")
        self.assertEqual(conc_view["battle"]["followup_rules"]["国民的アイドル+"]["target_custom_filter"], "any")
        self.assertEqual(
            conc_view["required_hud_metrics"],
            {"buff:good_condition", "hand_card_count", "remaining_card_uses"},
        )
        self.assertEqual(len(conc_view["battle"]["card_rules"]), 1)
        conc_rule = conc_view["battle"]["card_rules"][0]
        self.assertEqual(conc_rule["card_id"], 163)
        self.assertEqual(conc_rule["card_name"], "国民的アイドル+")
        self.assertIs(conc_rule["gate"], False)
        self.assertEqual(conc_rule["priority_boost"], 20)
        self.assertEqual(conc_rule["hand_contains_card_ids"], [762])
        self.assertEqual(conc_rule["hand_contains_card_names"], ["脚光+"])
        self.assertEqual(conc_rule["hand_excludes_card_ids"], [])
        self.assertEqual(conc_rule["hand_excludes_card_names"], [])
        expected_pull_source = {
            "drink_ids": [22],
            "drink_names": ["初星黒酢"],
            "conditions": [
                {"metric": "buff:good_condition", "op": ">", "value": 3},
                {"metric": "hand_card_count", "op": "<=", "value": 4},
                {"metric": "remaining_card_uses", "op": ">=", "value": 1},
            ],
            "make_hand_room": True,
        }
        self.assertEqual(conc_view["battle"]["play_sequences"][0]["pull_source"], expected_pull_source)
        self.assertEqual(
            conc_view["battle"]["followup_rules"]["国民的アイドル+"]["pull_source"],
            expected_pull_source,
        )

        for prof in strategy_v2.PROFESSIONS:
            if prof == "集中":
                continue
            self.assertNotIn("decision_mode", data["professions"][prof]["battle"])
            self.assertNotIn("prefer_customized", data["professions"][prof]["battle"])
            self.assertNotIn("early_deck_compression", data["professions"][prof]["battle"])
            view = strategy_v2.project_profession_view(data["professions"][prof], prof, catalog=self.catalog)
            self.assertNotIn("decision_mode", view["battle"], msg=prof)
            self.assertIs(view["battle"]["prefer_customized"], True, msg=prof)
            self.assertEqual(
                view["battle"]["early_deck_compression"],
                {"enabled": False, "min_remaining_turns": 4, "scope": "unconfigured_only"},
                msg=prof,
            )

    def test_legacy_decision_mode_stripped_smoothly_without_error(self) -> None:
        self.assertFalse(hasattr(strategy_v2, "VALID_DECISION_MODES"))
        self.assertFalse(hasattr(strategy_v2, "default_decision_mode"))

        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["battle"]["priority_card_ids"] = [816, self.customizable_cid]
        cfg["professions"]["集中"]["battle"]["decision_mode"] = "hybrid"
        cfg["professions"]["好调"]["battle"]["decision_mode"] = "legacy"
        cfg["professions"]["全力"]["battle"]["decision_mode"] = "smart"
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])

        snap = copy.deepcopy(cfg)
        norm = strategy_v2.normalize_strategy_v2(cfg)
        self.assertEqual(cfg, snap)
        for prof in ("集中", "好调", "全力"):
            self.assertNotIn("decision_mode", norm["professions"][prof]["battle"], msg=prof)
            view = strategy_v2.project_profession_view(cfg["professions"][prof], prof, catalog=self.catalog)
            self.assertNotIn("decision_mode", view["battle"], msg=prof)

        with tempfile.TemporaryDirectory() as tmp:
            legacy_path = Path(tmp) / "legacy_decision_mode.json"
            legacy_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

            loaded_all = strategy_v2.load_strategy_v2(tmp, path=legacy_path, catalog=self.catalog)
            self.assertNotIn("decision_mode", loaded_all["professions"]["集中"]["battle"])
            self.assertNotIn("decision_mode", loaded_all["professions"]["好调"]["battle"])
            self.assertNotIn("decision_mode", loaded_all["professions"]["全力"]["battle"])

            loaded_prof = strategy_v2.load_strategy_v2(tmp, profession="集中", path=legacy_path, catalog=self.catalog)
            self.assertNotIn("decision_mode", loaded_prof["battle"])

            loaded_view = strategy_v2.load_profession_view(tmp, "集中", path=legacy_path, catalog=self.catalog)
            self.assertNotIn("decision_mode", loaded_view["battle"])

            saved = strategy_v2.save_strategy_v2(tmp, cfg, path=legacy_path, catalog=self.catalog)
            self.assertNotIn("decision_mode", saved["professions"]["集中"]["battle"])
            disk_raw = json.loads(legacy_path.read_text(encoding="utf-8"))
            self.assertNotIn("decision_mode", disk_raw["professions"]["集中"]["battle"])

    def test_early_deck_compression_and_prefer_customized_validation_and_normalization(self) -> None:
        self.assertEqual(strategy_v2.VALID_COMPRESSION_SCOPES, ("unconfigured_only", "include_configured"))

        cfg = strategy_v2.blank_strategy_v2()
        conc_battle = cfg["professions"]["集中"]["battle"]
        conc_battle["priority_card_ids"] = [816, self.customizable_cid]
        conc_battle["prefer_customized"] = True
        conc_battle["early_deck_compression"] = {
            "enabled": False,
            "min_remaining_turns": 6,
            "scope": "include_configured",
        }
        cfg["professions"]["好调"]["battle"]["early_deck_compression"] = {}
        cfg["professions"]["好印象"]["battle"]["early_deck_compression"] = {"enabled": False}
        cfg["professions"]["元気"]["battle"]["early_deck_compression"] = {"enabled": True}
        cfg["professions"]["全力"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "min_remaining_turns": 2,
        }
        cfg["professions"]["強気"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "min_remaining_turns": 12,
            "scope": "include_configured",
        }
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])

        snap = copy.deepcopy(cfg)
        norm = strategy_v2.normalize_strategy_v2(cfg)
        self.assertEqual(cfg, snap)
        self.assertNotIn("prefer_customized", norm["professions"]["集中"]["battle"])
        for disabled_prof in ("集中", "好调", "好印象"):
            self.assertNotIn("early_deck_compression", norm["professions"][disabled_prof]["battle"], msg=disabled_prof)
            view = strategy_v2.project_profession_view(
                cfg["professions"][disabled_prof], disabled_prof, catalog=self.catalog,
            )
            self.assertEqual(
                view["battle"]["early_deck_compression"],
                {"enabled": False, "min_remaining_turns": 4, "scope": "unconfigured_only"},
                msg=disabled_prof,
            )

        self.assertEqual(
            norm["professions"]["元気"]["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )
        self.assertEqual(
            norm["professions"]["全力"]["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 2, "scope": "unconfigured_only"},
        )
        self.assertEqual(
            norm["professions"]["強気"]["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 12, "scope": "include_configured"},
        )
        self.assertEqual(
            strategy_v2.project_profession_view(norm["professions"]["強気"], "強気", catalog=self.catalog)["battle"][
                "early_deck_compression"
            ],
            {"enabled": True, "min_remaining_turns": 12, "scope": "include_configured"},
        )

        cfg_false = copy.deepcopy(cfg)
        cfg_false["professions"]["集中"]["battle"]["prefer_customized"] = False
        cfg_false["professions"]["集中"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "scope": "include_configured",
        }
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg_false, catalog=self.catalog), [])
        norm_false = strategy_v2.normalize_strategy_v2(cfg_false)
        self.assertIs(norm_false["professions"]["集中"]["battle"]["prefer_customized"], False)
        self.assertEqual(
            norm_false["professions"]["集中"]["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 4, "scope": "include_configured"},
        )
        view_false = strategy_v2.project_profession_view(norm_false["professions"]["集中"], "集中", catalog=self.catalog)
        self.assertIs(view_false["battle"]["prefer_customized"], False)
        self.assertEqual(
            view_false["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 4, "scope": "include_configured"},
        )

        invalid_edc_cases = [
            None,
            True,
            False,
            1,
            "on",
            [],
            {"enabled": True, "extra": 1},
            {"enabled": False, "unknown": True},
            {"enabled": None},
            {"enabled": 1},
            {"enabled": "true"},
            {"enabled": True, "min_remaining_turns": 1},
            {"enabled": True, "min_remaining_turns": 13},
            {"enabled": True, "min_remaining_turns": 0},
            {"enabled": True, "min_remaining_turns": -1},
            {"enabled": True, "min_remaining_turns": True},
            {"enabled": True, "min_remaining_turns": 4.0},
            {"enabled": True, "min_remaining_turns": "4"},
            {"enabled": True, "min_remaining_turns": None},
            {"enabled": False, "min_remaining_turns": 1},
            {"enabled": True, "scope": "all"},
            {"enabled": True, "scope": ""},
            {"enabled": True, "scope": None},
            {"enabled": True, "scope": 1},
            {"enabled": True, "scope": True},
            {"enabled": False, "scope": "invalid"},
        ]
        for bad_edc in invalid_edc_cases:
            with self.subTest(bad_edc=bad_edc):
                bad = strategy_v2.blank_strategy_v2()
                bad["professions"]["集中"]["battle"]["early_deck_compression"] = bad_edc
                errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
                self.assertTrue(any("early_deck_compression" in e for e in errs), msg=f"{bad_edc!r}: {errs}")
                # normalize 不得静默吞掉非法类型
                norm_bad = strategy_v2.normalize_strategy_v2(bad)
                self.assertTrue(
                    any("early_deck_compression" in e for e in strategy_v2.validate_strategy_v2(norm_bad, catalog=self.catalog)),
                    msg=f"normalize 吞掉了非法 early_deck_compression={bad_edc!r}",
                )

        for bad_pref in (None, 0, 1, "true", "false", [], {}):
            bad = strategy_v2.blank_strategy_v2()
            bad["professions"]["集中"]["battle"]["prefer_customized"] = bad_pref
            errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
            self.assertTrue(any("prefer_customized" in e for e in errs), msg=f"{bad_pref!r}: {errs}")

        bad_nested = strategy_v2.blank_strategy_v2()
        bad_nested["professions"]["集中"]["battle"]["unconfigured_card_preference"]["prefer_customized"] = True
        errs = strategy_v2.validate_strategy_v2(bad_nested, catalog=self.catalog)
        self.assertTrue(any("unconfigured_card_preference" in e for e in errs), msg=errs)

    def test_card_rules_custom_filter_count_and_option_ids(self) -> None:
        opt_ids = [opt["id"] for opt in self.custom_opts]
        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["battle"]["priority_card_ids"] = [self.customizable_cid, self.non_customizable_cid]
        cfg["professions"]["集中"]["battle"]["card_rules"] = [
            {
                "card_id": self.customizable_cid,
                "priority_override": 0.5,
                "gate": False,
                "custom_filter": "customized",
                "min_custom_count": 2,
                "custom_option_ids": opt_ids[:2],
                "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 5}],
            },
            {
                "card_id": self.customizable_cid,
                "priority_boost": -2,
                "custom_filter": "uncustomized",
                "conditions": [],
            },
            {
                "card_id": self.non_customizable_cid,
                "gate": True,
                "custom_filter": "any",
                "min_custom_count": None,
                "custom_option_ids": [],
                "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 3}],
            },
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])

        with tempfile.TemporaryDirectory() as tmp:
            saved = strategy_v2.save_strategy_v2(tmp, cfg, catalog=self.catalog)
            rules = saved["professions"]["集中"]["battle"]["card_rules"]
            self.assertEqual(rules[0]["custom_filter"], "customized")
            self.assertEqual(rules[0]["min_custom_count"], 2)
            self.assertEqual(rules[0]["custom_option_ids"], opt_ids[:2])
            self.assertEqual(rules[1]["custom_filter"], "uncustomized")
            self.assertNotIn("custom_filter", rules[2])
            self.assertNotIn("min_custom_count", rules[2])
            self.assertNotIn("custom_option_ids", rules[2])

            view = strategy_v2.load_profession_view(tmp, "集中", catalog=self.catalog)
            v_rules = view["battle"]["card_rules"]
            self.assertEqual(v_rules[0]["custom_filter"], "customized")
            self.assertEqual(v_rules[0]["min_custom_count"], 2)
            self.assertEqual(v_rules[0]["custom_option_ids"], opt_ids[:2])
            self.assertEqual(v_rules[1]["custom_filter"], "uncustomized")
            self.assertIsNone(v_rules[1]["min_custom_count"])
            self.assertEqual(v_rules[1]["custom_option_ids"], [])
            self.assertEqual(v_rules[2]["custom_filter"], "any")
            self.assertIsNone(v_rules[2]["min_custom_count"])
            self.assertEqual(v_rules[2]["custom_option_ids"], [])

        invalid_rule_cases = [
            ("bad_custom_filter_str", {"card_id": self.customizable_cid, "custom_filter": "custom"}, "custom_filter"),
            ("bad_custom_filter_null", {"card_id": self.customizable_cid, "custom_filter": None}, "custom_filter"),
            ("bad_min_count_zero", {"card_id": self.customizable_cid, "min_custom_count": 0}, "min_custom_count"),
            ("bad_min_count_four", {"card_id": self.customizable_cid, "min_custom_count": 4}, "min_custom_count"),
            ("bad_min_count_bool", {"card_id": self.customizable_cid, "min_custom_count": True}, "min_custom_count"),
            ("bad_min_count_float", {"card_id": self.customizable_cid, "min_custom_count": 1.5}, "min_custom_count"),
            ("bad_opts_not_list", {"card_id": self.customizable_cid, "custom_option_ids": opt_ids[0]}, "custom_option_ids"),
            ("bad_opts_none", {"card_id": self.customizable_cid, "custom_option_ids": None}, "custom_option_ids"),
            ("bad_opts_foreign", {"card_id": self.customizable_cid, "custom_option_ids": [self.foreign_opt_id]}, "custom_option_ids"),
            ("bad_opts_unknown", {"card_id": self.customizable_cid, "custom_option_ids": [999999]}, "custom_option_ids"),
            ("bad_opts_dup", {"card_id": self.customizable_cid, "custom_option_ids": [opt_ids[0], opt_ids[0]]}, "重复定制项"),
            ("bad_opts_bool", {"card_id": self.customizable_cid, "custom_option_ids": [True]}, "custom_option_ids"),
            (
                "bad_opts_non_customizable_card",
                {"card_id": self.non_customizable_cid, "custom_option_ids": [opt_ids[0]]},
                "不在可定制卡牌目录中",
            ),
        ]
        for label, bad_rule, keyword in invalid_rule_cases:
            with self.subTest(case=label):
                bad = strategy_v2.blank_strategy_v2()
                bad["professions"]["集中"]["battle"]["card_rules"] = [bad_rule]
                errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
                self.assertTrue(any(keyword in e for e in errs), msg=f"{label}: {errs}")

    def test_play_sequences_custom_filters(self) -> None:
        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["battle"]["play_sequences"] = [
            {
                "id": "seq_custom_1",
                "source_card_id": 163,
                "target_card_ids": [self.customizable_cid],
                "wait_turns": 2,
                "source_custom_filter": "any",
                "target_custom_filter": "customized",
            },
            {
                "id": "seq_custom_2",
                "source_card_id": self.customizable_cid,
                "target_card_ids": [816],
                "wait_turns": 1,
                "source_custom_filter": "uncustomized",
                "target_custom_filter": "any",
            },
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])
        norm = strategy_v2.normalize_strategy_v2(cfg)
        seq0, seq1 = norm["professions"]["集中"]["battle"]["play_sequences"]
        self.assertNotIn("source_custom_filter", seq0)
        self.assertEqual(seq0["target_custom_filter"], "customized")
        self.assertEqual(seq1["source_custom_filter"], "uncustomized")
        self.assertNotIn("target_custom_filter", seq1)

        view = strategy_v2.project_profession_view(norm["professions"]["集中"], "集中", catalog=self.catalog)
        fr = view["battle"]["followup_rules"]
        self.assertEqual(fr["国民的アイドル+"]["source_custom_filter"], "any")
        self.assertEqual(fr["国民的アイドル+"]["target_custom_filter"], "customized")
        self.assertEqual(fr[self.catalog.card_name(self.customizable_cid)]["source_custom_filter"], "uncustomized")
        self.assertEqual(fr[self.catalog.card_name(self.customizable_cid)]["target_custom_filter"], "any")

        for field in ("source_custom_filter", "target_custom_filter"):
            for bad_val in ("invalid", None, True, 1):
                bad = copy.deepcopy(cfg)
                bad["professions"]["集中"]["battle"]["play_sequences"][0][field] = bad_val
                errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
                self.assertTrue(any(field in e for e in errs), msg=f"{field}={bad_val!r}: {errs}")

    def test_extended_hud_metrics_and_drink_hand_preconditions(self) -> None:
        self.assertEqual(len(strategy_v2.FIXED_NUMERIC_METRICS), 8)
        self.assertEqual(len(strategy_v2.KNOWN_BUFF_METRICS), 6)
        self.assertEqual(
            strategy_v2.EXTENDED_NUMERIC_METRICS,
            frozenset({
                "additional_card_uses",
                "double_card_effect",
                "turns_until_last_main_attr",
                "remaining_card_uses",
                "hand_card_count",
            }),
        )
        self.assertEqual(strategy_v2.EXTENDED_BOOL_METRICS, frozenset({"is_final_attr_turn"}))

        valid_conds = [
            {"metric": "additional_card_uses", "op": ">=", "value": 1},
            {"metric": "additional_card_uses", "op": "==", "value": 0},
            {"metric": "remaining_card_uses", "op": ">=", "value": 2},
            {"metric": "remaining_card_uses", "op": "==", "value": 1},
            {"metric": "remaining_card_uses", "op": "<=", "value": 1},
            {"metric": "remaining_card_uses", "op": "!=", "value": 1},
            {"metric": "remaining_card_uses", "op": ">", "value": 0},
            {"metric": "remaining_card_uses", "op": "<", "value": 2},
            {"metric": "hand_card_count", "op": "==", "value": 0},
            {"metric": "hand_card_count", "op": "<=", "value": 4},
            {"metric": "hand_card_count", "op": "==", "value": 5},
            {"metric": "hand_card_count", "op": ">=", "value": 1},
            {"metric": "hand_card_count", "op": ">", "value": 3},
            {"metric": "hand_card_count", "op": "<", "value": 5},
            {"metric": "hand_card_count", "op": "!=", "value": 5},
            {"metric": "double_card_effect", "op": ">=", "value": 1},
            {"metric": "double_card_effect", "op": "==", "value": 0},
            {"metric": "turns_until_last_main_attr", "op": "<=", "value": 2},
            {"metric": "is_final_attr_turn", "op": "==", "value": True},
            {"metric": "is_final_attr_turn", "op": "!=", "value": False},
        ]
        for cond in valid_conds:
            self.assertEqual(strategy_v2.validate_hud_condition(cond), [], msg=cond)

        invalid_conds = [
            {"metric": "additional_card_uses", "op": ">=", "value": -1},
            {"metric": "additional_card_uses", "op": ">=", "value": 1.5},
            {"metric": "additional_card_uses", "op": ">=", "value": True},
            {"metric": "remaining_card_uses", "op": ">=", "value": -1},
            {"metric": "remaining_card_uses", "op": ">=", "value": 1.5},
            {"metric": "remaining_card_uses", "op": ">=", "value": True},
            {"metric": "remaining_card_uses", "op": ">=", "value": "2"},
            {"metric": "remaining_card_uses", "op": "in", "value": [1, 2]},
            {"metric": "hand_card_count", "op": "<=", "value": -1},
            {"metric": "hand_card_count", "op": "<=", "value": 4.5},
            {"metric": "hand_card_count", "op": "<=", "value": True},
            {"metric": "hand_card_count", "op": "<=", "value": "4"},
            {"metric": "hand_card_count", "op": "in", "value": [4, 5]},
            {"metric": "double_card_effect", "op": "in", "value": [1]},
            {"metric": "turns_until_last_main_attr", "op": "<=", "value": "2"},
            {"metric": "is_final_attr_turn", "op": "==", "value": 1},
            {"metric": "is_final_attr_turn", "op": "==", "value": "true"},
            {"metric": "is_final_attr_turn", "op": ">=", "value": True},
        ]
        for cond in invalid_conds:
            self.assertTrue(strategy_v2.validate_hud_condition(cond), msg=f"应拒绝非法条件: {cond}")

        cfg = strategy_v2.blank_strategy_v2()
        prof = cfg["professions"]["集中"]
        prof["battle"]["card_rules"] = [
            {
                "card_id": self.customizable_cid,
                "priority_boost": 4,
                "conditions": [
                    {"metric": "additional_card_uses", "op": ">=", "value": 1},
                    {"metric": "remaining_card_uses", "op": ">=", "value": 2},
                    {"metric": "is_final_attr_turn", "op": "==", "value": True},
                ],
            }
        ]
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_hand_pre_1",
                "drink_id": 18,
                "trigger": "hud_condition",
                "conditions": [
                    {"metric": "double_card_effect", "op": "==", "value": 0},
                    {"metric": "remaining_card_uses", "op": "==", "value": 1},
                    {"metric": "turns_until_last_main_attr", "op": "<=", "value": 2},
                ],
                "hand_contains_card_ids": [self.customizable_cid, 816],
                "min_playable_cards": 2,
                "retrieve_card_ids": [],
            },
            {
                "id": "dr_hand_pre_default",
                "drink_id": 12,
                "trigger": "remaining_turn",
                "turn": 4,
                "hand_contains_card_ids": [],
                "min_playable_cards": None,
                "conditions": [],
                "retrieve_card_ids": [],
            },
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])

        norm = strategy_v2.normalize_strategy_v2(cfg)
        dr0, dr1 = norm["professions"]["集中"]["drinks"]["battle_rules"]
        self.assertEqual(dr0["hand_contains_card_ids"], [self.customizable_cid, 816])
        self.assertEqual(dr0["min_playable_cards"], 2)
        self.assertNotIn("hand_contains_card_ids", dr1)
        self.assertNotIn("min_playable_cards", dr1)

        view = strategy_v2.project_profession_view(norm["professions"]["集中"], "集中", catalog=self.catalog)
        self.assertEqual(
            view["required_hud_metrics"],
            {
                "additional_card_uses",
                "remaining_card_uses",
                "is_final_attr_turn",
                "double_card_effect",
                "turns_until_last_main_attr",
            },
        )
        v_dr0, v_dr1 = view["drinks"]["battle_rules"]
        self.assertEqual(v_dr0["hand_contains_card_ids"], [self.customizable_cid, 816])
        self.assertEqual(
            v_dr0["hand_contains_card_names"],
            [self.catalog.card_name(self.customizable_cid), self.catalog.card_name(816)],
        )
        self.assertEqual(v_dr0["min_playable_cards"], 2)
        self.assertEqual(v_dr1["hand_contains_card_ids"], [])
        self.assertEqual(v_dr1["hand_contains_card_names"], [])
        self.assertIsNone(v_dr1["min_playable_cards"])

        for field, bad_val in (
            ("hand_contains_card_ids", [999999]),
            ("hand_contains_card_ids", [816, 816]),
            ("hand_contains_card_ids", 816),
            ("hand_contains_card_ids", [True]),
            ("min_playable_cards", 0),
            ("min_playable_cards", -1),
            ("min_playable_cards", True),
            ("min_playable_cards", 1.5),
            ("min_playable_cards", "2"),
        ):
            with self.subTest(field=field, bad_val=bad_val):
                bad = copy.deepcopy(cfg)
                bad["professions"]["集中"]["drinks"]["battle_rules"][0][field] = bad_val
                errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
                self.assertEqual(len(errs), 1, msg=errs)
                self.assertTrue(any(field in e for e in errs), msg=errs)

    def test_share_package_roundtrip_and_normalization(self) -> None:
        opt_id = self.custom_opts[0]["id"]
        src = strategy_v2.blank_strategy_v2()
        prof = src["professions"]["集中"]
        prof["battle"]["priority_card_ids"] = [self.customizable_cid, 816]
        prof["battle"]["decision_mode"] = "hybrid"
        prof["battle"]["prefer_customized"] = False
        prof["battle"]["early_deck_compression"] = {
            "enabled": True,
            "min_remaining_turns": 6,
            "scope": "include_configured",
        }
        prof["battle"]["card_rules"] = [
            {
                "card_id": self.customizable_cid,
                "priority_override": 0.5,
                "gate": False,
                "custom_filter": "customized",
                "min_custom_count": 1,
                "custom_option_ids": [opt_id],
                "conditions": [
                    {"metric": "additional_card_uses", "op": ">=", "value": 1},
                    {"metric": "remaining_card_uses", "op": ">=", "value": 2},
                ],
            },
            {
                "card_id": 816,
                "gate": True,
                "custom_filter": "any",
                "min_custom_count": None,
                "custom_option_ids": [],
                "conditions": [{"metric": "is_final_attr_turn", "op": "==", "value": True}],
            },
        ]
        prof["battle"]["play_sequences"] = [
            {
                "id": "seq_share_1",
                "source_card_id": 163,
                "target_card_ids": [self.customizable_cid],
                "wait_turns": 2,
                "source_custom_filter": "any",
                "target_custom_filter": "customized",
            }
        ]
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_share_1",
                "drink_id": 18,
                "trigger": "hud_condition",
                "conditions": [
                    {"metric": "double_card_effect", "op": "==", "value": 0},
                    {"metric": "remaining_card_uses", "op": "==", "value": 1},
                ],
                "hand_contains_card_ids": [self.customizable_cid],
                "min_playable_cards": 2,
                "retrieve_card_ids": [],
            },
            {
                "id": "dr_share_2",
                "drink_id": 12,
                "trigger": "remaining_turn",
                "turn": 4,
                "hand_contains_card_ids": [],
                "min_playable_cards": None,
                "conditions": [],
                "retrieve_card_ids": [],
            },
        ]
        src_snap = copy.deepcopy(src)

        pkg = strategy_v2.export_share_package(src, "集中", modules=strategy_v2.ALL_SHARE_MODULES, catalog=self.catalog)
        self.assertEqual(src, src_snap)
        self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession="集中", catalog=self.catalog), [])

        exp_battle = pkg["data"]["battle"]
        self.assertNotIn("decision_mode", exp_battle)
        self.assertIs(exp_battle["prefer_customized"], False)
        self.assertEqual(
            exp_battle["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 6, "scope": "include_configured"},
        )
        self.assertNotIn("custom_filter", exp_battle["card_rules"][1])
        self.assertNotIn("min_custom_count", exp_battle["card_rules"][1])
        self.assertNotIn("custom_option_ids", exp_battle["card_rules"][1])
        self.assertNotIn("source_custom_filter", pkg["data"]["sequences"][0])
        self.assertEqual(pkg["data"]["sequences"][0]["target_custom_filter"], "customized")
        self.assertNotIn("hand_contains_card_ids", pkg["data"]["drinks"]["battle_rules"][1])
        self.assertNotIn("min_playable_cards", pkg["data"]["drinks"]["battle_rules"][1])

        # 启用态分享包往返保留 early_deck_compression 与 remaining_card_uses
        imported_enabled = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(), pkg, target_profession="集中", catalog=self.catalog,
        )
        self.assertEqual(
            imported_enabled["professions"]["集中"]["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 6, "scope": "include_configured"},
        )
        self.assertEqual(
            imported_enabled["professions"]["集中"]["battle"]["card_rules"][0]["conditions"][1],
            {"metric": "remaining_card_uses", "op": ">=", "value": 2},
        )

        # 启用态仅给 enabled=True 的分享包在导入后补齐默认参数
        partial_pkg = copy.deepcopy(pkg)
        partial_pkg["data"]["battle"]["early_deck_compression"] = {"enabled": True}
        imported_partial = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(), partial_pkg, target_profession="集中", catalog=self.catalog,
        )
        self.assertEqual(
            imported_partial["professions"]["集中"]["battle"]["early_deck_compression"],
            {"enabled": True, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )

        # 旧分享包携带 decision_mode 且关闭 early_deck_compression 时，导入平滑剥离并省略默认键
        raw_pkg = copy.deepcopy(pkg)
        raw_pkg["data"]["battle"]["decision_mode"] = "hybrid"
        raw_pkg["data"]["battle"]["prefer_customized"] = True
        raw_pkg["data"]["battle"]["early_deck_compression"] = {
            "enabled": False,
            "min_remaining_turns": 5,
            "scope": "include_configured",
        }
        raw_pkg["data"]["sequences"][0]["source_custom_filter"] = "any"
        raw_pkg["data"]["drinks"]["battle_rules"][1]["hand_contains_card_ids"] = []
        raw_pkg["data"]["drinks"]["battle_rules"][1]["min_playable_cards"] = None
        imported = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(), raw_pkg, target_profession="集中", catalog=self.catalog,
        )
        imp_battle = imported["professions"]["集中"]["battle"]
        self.assertNotIn("decision_mode", imp_battle)
        self.assertNotIn("prefer_customized", imp_battle)
        self.assertNotIn("early_deck_compression", imp_battle)
        self.assertEqual(imp_battle["card_rules"][0]["custom_option_ids"], [opt_id])
        self.assertNotIn("source_custom_filter", imp_battle["play_sequences"][0])
        self.assertEqual(imp_battle["play_sequences"][0]["target_custom_filter"], "customized")
        self.assertEqual(imported["professions"]["集中"]["drinks"]["battle_rules"][0]["min_playable_cards"], 2)
        self.assertNotIn("hand_contains_card_ids", imported["professions"]["集中"]["drinks"]["battle_rules"][1])
        self.assertNotIn("min_playable_cards", imported["professions"]["集中"]["drinks"]["battle_rules"][1])

        bad_pkg = copy.deepcopy(pkg)
        bad_pkg["data"]["battle"]["card_rules"][0]["custom_option_ids"] = [self.foreign_opt_id]
        self.assertTrue(strategy_v2.validate_share_package(bad_pkg, expected_profession="集中", catalog=self.catalog))
        with self.assertRaises(ValueError):
            strategy_v2.import_share_package(
                strategy_v2.blank_strategy_v2(), bad_pkg, target_profession="集中", catalog=self.catalog,
            )

        bad_edc_pkg = copy.deepcopy(pkg)
        bad_edc_pkg["data"]["battle"]["early_deck_compression"] = {
            "enabled": True,
            "min_remaining_turns": 13,
            "scope": "bad",
        }
        self.assertTrue(strategy_v2.validate_share_package(bad_edc_pkg, expected_profession="集中", catalog=self.catalog))
        with self.assertRaises(ValueError):
            strategy_v2.import_share_package(
                strategy_v2.blank_strategy_v2(), bad_edc_pkg, target_profession="集中", catalog=self.catalog,
            )

    def test_card_rules_hand_filters_and_drink_excludes_make_hand_room(self) -> None:
        cfg = strategy_v2.blank_strategy_v2()
        prof = cfg["professions"]["集中"]
        prof["battle"]["card_rules"] = [
            {
                "card_id": 163,
                "gate": False,
                "priority_boost": 20,
                "hand_contains_card_ids": [762],
                "hand_excludes_card_ids": [816, 117],
                "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 5}],
            },
            {
                "card_id": 762,
                "gate": False,
                "priority_boost": 5,
                "hand_contains_card_ids": [],
                "hand_excludes_card_ids": [],
                "conditions": [],
            },
        ]
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_room_true",
                "drink_id": 22,
                "trigger": "hud_condition",
                "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 4}],
                "hand_contains_card_ids": [762],
                "hand_excludes_card_ids": [163],
                "make_hand_room": True,
                "retrieve_card_ids": [163],
            },
            {
                "id": "dr_room_false",
                "drink_id": 12,
                "trigger": "remaining_turn",
                "turn": 4,
                "hand_excludes_card_ids": [],
                "make_hand_room": False,
                "conditions": [],
                "retrieve_card_ids": [],
            },
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])

        snap = copy.deepcopy(cfg)
        norm = strategy_v2.normalize_strategy_v2(cfg)
        self.assertEqual(cfg, snap)

        cr0, cr1 = norm["professions"]["集中"]["battle"]["card_rules"]
        self.assertEqual(cr0["hand_contains_card_ids"], [762])
        self.assertEqual(cr0["hand_excludes_card_ids"], [816, 117])
        self.assertNotIn("hand_contains_card_ids", cr1)
        self.assertNotIn("hand_excludes_card_ids", cr1)

        dr0, dr1 = norm["professions"]["集中"]["drinks"]["battle_rules"]
        self.assertEqual(dr0["hand_excludes_card_ids"], [163])
        self.assertIs(dr0["make_hand_room"], True)
        self.assertNotIn("hand_excludes_card_ids", dr1)
        self.assertNotIn("make_hand_room", dr1)

        # 直接归一化保序去重，且不吞掉非布尔 make_hand_room
        dedup_cfg = copy.deepcopy(cfg)
        dedup_cfg["professions"]["集中"]["battle"]["card_rules"][0]["hand_excludes_card_ids"] = [816, 117, 816]
        dedup_cfg["professions"]["集中"]["drinks"]["battle_rules"][0]["hand_excludes_card_ids"] = [163, 762, 163]
        dedup_norm = strategy_v2.normalize_strategy_v2(dedup_cfg)
        self.assertEqual(dedup_norm["professions"]["集中"]["battle"]["card_rules"][0]["hand_excludes_card_ids"], [816, 117])
        self.assertEqual(dedup_norm["professions"]["集中"]["drinks"]["battle_rules"][0]["hand_excludes_card_ids"], [163, 762])

        view = strategy_v2.project_profession_view(norm["professions"]["集中"], "集中", catalog=self.catalog)
        self.assertEqual(view["required_hud_metrics"], {"hand_card_count"})
        v_cr0, v_cr1 = view["battle"]["card_rules"]
        self.assertEqual(v_cr0["hand_contains_card_ids"], [762])
        self.assertEqual(v_cr0["hand_contains_card_names"], ["脚光+"])
        self.assertEqual(v_cr0["hand_excludes_card_ids"], [816, 117])
        self.assertEqual(v_cr0["hand_excludes_card_names"], ["わたしだけの思い出+", "存在感+"])
        self.assertEqual(v_cr1["hand_contains_card_names"], [])
        self.assertEqual(v_cr1["hand_excludes_card_names"], [])

        v_dr0, v_dr1 = view["drinks"]["battle_rules"]
        self.assertEqual(v_dr0["hand_excludes_card_ids"], [163])
        self.assertEqual(v_dr0["hand_excludes_card_names"], ["国民的アイドル+"])
        self.assertIs(v_dr0["make_hand_room"], True)
        self.assertEqual(v_dr1["hand_excludes_card_ids"], [])
        self.assertEqual(v_dr1["hand_excludes_card_names"], [])
        self.assertIs(v_dr1["make_hand_room"], False)

        for field in ("hand_contains_card_ids", "hand_excludes_card_ids"):
            for bad_val in ([999999], [762, 762], None, 762, [True]):
                with self.subTest(section="card_rules", field=field, bad_val=bad_val):
                    bad = copy.deepcopy(cfg)
                    bad["professions"]["集中"]["battle"]["card_rules"][0][field] = bad_val
                    errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
                    self.assertTrue(any(field in e for e in errs), msg=errs)

        for field, bad_val in (
            ("hand_excludes_card_ids", [999999]),
            ("hand_excludes_card_ids", [163, 163]),
            ("hand_excludes_card_ids", None),
            ("hand_excludes_card_ids", 163),
            ("hand_excludes_card_ids", [True]),
            ("make_hand_room", None),
            ("make_hand_room", 0),
            ("make_hand_room", 1),
            ("make_hand_room", "true"),
            ("make_hand_room", []),
        ):
            with self.subTest(section="drinks", field=field, bad_val=bad_val):
                bad = copy.deepcopy(cfg)
                bad["professions"]["集中"]["drinks"]["battle_rules"][0][field] = bad_val
                errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
                self.assertEqual(len(errs), 1, msg=errs)
                self.assertTrue(any(field in e for e in errs), msg=errs)
                if field == "make_hand_room":
                    norm_bad = strategy_v2.normalize_strategy_v2(bad)
                    self.assertTrue(
                        any(field in e for e in strategy_v2.validate_strategy_v2(norm_bad, catalog=self.catalog)),
                        msg=f"normalize 吞掉了非法 {field}={bad_val!r}",
                    )

    def test_play_sequences_pull_source_validation_normalization_projection_and_metrics(self) -> None:
        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["battle"]["play_sequences"] = [
            {
                "id": "seq_pull_room",
                "source_card_id": 163,
                "target_card_ids": [762],
                "wait_turns": 3,
                "pull_source": {
                    "drink_ids": [22],
                    "conditions": [
                        {"metric": "buff:good_condition", "op": ">", "value": 3},
                        {"metric": "hand_card_count", "op": "<=", "value": 4},
                        {"metric": "remaining_card_uses", "op": ">=", "value": 1},
                    ],
                    "make_hand_room": True,
                },
            },
            {
                "id": "seq_pull_no_room",
                "steps": [{"kind": "card", "card_id": 117}, {"kind": "card", "card_id": 816}],
                "pull_source": {
                    "drink_ids": [22],
                    "make_hand_room": False,
                },
            },
            {
                "id": "seq_pull_empty_obj",
                "source_card_id": 111,
                "target_card_ids": [87],
                "pull_source": {"drink_ids": [], "conditions": [], "make_hand_room": False},
            },
            {
                "id": "seq_pull_null",
                "source_card_id": 585,
                "target_card_ids": [165],
                "pull_source": None,
            },
            {
                "id": "seq_no_target_empty_ps",
                "source_card_id": 99,
                "target_card_ids": [],
                "drinks": {"before": [3], "after": [], "waiting": [], "targets": {}},
                "pull_source": {},
            },
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])
        self.assertEqual(
            strategy_v2.extract_required_hud_metrics(cfg),
            {"buff:good_condition", "hand_card_count", "remaining_card_uses"},
        )

        snap = copy.deepcopy(cfg)
        norm = strategy_v2.normalize_strategy_v2(cfg)
        self.assertEqual(cfg, snap)
        seqs = norm["professions"]["集中"]["battle"]["play_sequences"]
        self.assertEqual(
            seqs[0]["pull_source"],
            {
                "drink_ids": [22],
                "conditions": [
                    {"metric": "buff:good_condition", "op": ">", "value": 3},
                    {"metric": "hand_card_count", "op": "<=", "value": 4},
                    {"metric": "remaining_card_uses", "op": ">=", "value": 1},
                ],
                "make_hand_room": True,
            },
        )
        self.assertEqual(seqs[1]["pull_source"], {"drink_ids": [22], "conditions": []})
        self.assertNotIn("make_hand_room", seqs[1]["pull_source"])
        self.assertNotIn("pull_source", seqs[2])
        self.assertNotIn("pull_source", seqs[3])
        self.assertNotIn("pull_source", seqs[4])

        view = strategy_v2.project_profession_view(norm["professions"]["集中"], "集中", catalog=self.catalog)
        self.assertEqual(
            view["required_hud_metrics"],
            {"buff:good_condition", "hand_card_count", "remaining_card_uses"},
        )
        self.assertEqual(view["battle"]["play_sequences"][0]["pull_source"]["drink_names"], ["初星黒酢"])
        self.assertIs(view["battle"]["play_sequences"][0]["pull_source"]["make_hand_room"], True)
        self.assertEqual(
            view["battle"]["followup_rules"]["国民的アイドル+"]["pull_source"],
            view["battle"]["play_sequences"][0]["pull_source"],
        )
        self.assertEqual(
            view["battle"]["play_sequences"][1]["pull_source"],
            {"drink_ids": [22], "drink_names": ["初星黒酢"], "conditions": [], "make_hand_room": False},
        )
        self.assertEqual(
            view["battle"]["followup_rules"]["存在感+"]["pull_source"],
            view["battle"]["play_sequences"][1]["pull_source"],
        )
        self.assertIsNone(view["battle"]["play_sequences"][2]["pull_source"])
        self.assertIsNone(view["battle"]["followup_rules"]["静かな意志+"]["pull_source"])
        self.assertIsNone(view["battle"]["play_sequences"][3]["pull_source"])
        self.assertIsNone(view["battle"]["play_sequences"][4]["pull_source"])

        invalid_ps_cases = [
            ("non_dict_list", [762], [22]),
            ("non_dict_bool", [762], True),
            ("non_dict_str", [762], "pull"),
            ("unknown_key", [762], {"drink_ids": [22], "extra": 1}),
            ("invalid_drink_id", [762], {"drink_ids": [999]}),
            ("dup_drink_id", [762], {"drink_ids": [22, 22]}),
            ("null_drink_ids", [762], {"drink_ids": None}),
            ("bool_drink_id", [762], {"drink_ids": [True]}),
            ("null_conditions", [762], {"drink_ids": [22], "conditions": None}),
            ("failsafe_cond", [762], {"drink_ids": [22], "conditions": [{"metric": "buff:good_condition", "op": "==", "value": 0}]}),
            ("bad_hand_count_cond", [762], {"drink_ids": [22], "conditions": [{"metric": "hand_card_count", "op": "<=", "value": -1}]}),
            ("non_bool_make_room", [762], {"drink_ids": [22], "make_hand_room": "true"}),
            ("null_make_room", [762], {"drink_ids": [22], "make_hand_room": None}),
            ("conds_without_drinks", [762], {"drink_ids": [], "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 4}]}),
            ("room_without_drinks", [762], {"drink_ids": [], "make_hand_room": True}),
            ("no_targets_with_drinks", [], {"drink_ids": [22]}),
            ("no_targets_with_conds", [], {"drink_ids": [22], "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 4}]}),
            ("no_targets_with_room", [], {"drink_ids": [22], "make_hand_room": True}),
        ]
        for label, targets, bad_ps in invalid_ps_cases:
            with self.subTest(case=label):
                bad = strategy_v2.blank_strategy_v2()
                seq_entry = {
                    "id": "seq_bad",
                    "source_card_id": 163,
                    "target_card_ids": targets,
                    "drinks": {"before": [3] if not targets else [], "after": [], "waiting": [], "targets": {}},
                    "pull_source": bad_ps,
                }
                bad["professions"]["集中"]["battle"]["play_sequences"] = [seq_entry]
                errs = strategy_v2.validate_strategy_v2(bad, catalog=self.catalog)
                self.assertTrue(any("pull_source" in e for e in errs), msg=f"{label}: {errs}")
                if label != "dup_drink_id":
                    norm_bad = strategy_v2.normalize_strategy_v2(bad)
                    self.assertTrue(
                        any("pull_source" in e for e in strategy_v2.validate_strategy_v2(norm_bad, catalog=self.catalog)),
                        msg=f"normalize 吞掉了非法 pull_source ({label}): {norm_bad}",
                    )

    def test_share_package_roundtrip_with_hand_filters_make_hand_room_and_pull_source(self) -> None:
        src = strategy_v2.blank_strategy_v2()
        prof = src["professions"]["集中"]
        prof["battle"]["priority_card_ids"] = [163, 762, 816]
        prof["battle"]["card_rules"] = [
            {
                "card_id": 163,
                "gate": False,
                "priority_boost": 20,
                "hand_contains_card_ids": [762],
                "hand_excludes_card_ids": [816],
                "conditions": [{"metric": "buff:good_condition", "op": ">", "value": 3}],
            },
            {
                "card_id": 762,
                "gate": False,
                "priority_boost": 1,
                "hand_contains_card_ids": [],
                "hand_excludes_card_ids": [],
                "conditions": [],
            },
        ]
        prof["battle"]["play_sequences"] = [
            {
                "id": "seq_pull_share",
                "source_card_id": 163,
                "target_card_ids": [762],
                "wait_turns": 3,
                "pull_source": {
                    "drink_ids": [22],
                    "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 4}],
                    "make_hand_room": True,
                },
            },
            {
                "id": "seq_pull_default_share",
                "source_card_id": 117,
                "target_card_ids": [816],
                "wait_turns": 2,
                "pull_source": {"drink_ids": [], "conditions": [], "make_hand_room": False},
            },
        ]
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_share_room",
                "drink_id": 22,
                "trigger": "hud_condition",
                "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 4}],
                "hand_contains_card_ids": [762],
                "hand_excludes_card_ids": [163],
                "make_hand_room": True,
                "retrieve_card_ids": [163],
            },
            {
                "id": "dr_share_plain",
                "drink_id": 12,
                "trigger": "remaining_turn",
                "turn": 4,
                "hand_excludes_card_ids": [],
                "make_hand_room": False,
                "conditions": [],
                "retrieve_card_ids": [],
            },
        ]
        pkg = strategy_v2.export_share_package(src, "集中", modules=strategy_v2.ALL_SHARE_MODULES, catalog=self.catalog)
        self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession="集中", catalog=self.catalog), [])
        self.assertEqual(pkg["data"]["battle"]["card_rules"][0]["hand_contains_card_ids"], [762])
        self.assertEqual(pkg["data"]["battle"]["card_rules"][0]["hand_excludes_card_ids"], [816])
        self.assertNotIn("hand_contains_card_ids", pkg["data"]["battle"]["card_rules"][1])
        self.assertNotIn("hand_excludes_card_ids", pkg["data"]["battle"]["card_rules"][1])
        self.assertEqual(
            pkg["data"]["sequences"][0]["pull_source"],
            {
                "drink_ids": [22],
                "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 4}],
                "make_hand_room": True,
            },
        )
        self.assertNotIn("pull_source", pkg["data"]["sequences"][1])
        self.assertEqual(pkg["data"]["drinks"]["battle_rules"][0]["hand_excludes_card_ids"], [163])
        self.assertIs(pkg["data"]["drinks"]["battle_rules"][0]["make_hand_room"], True)
        self.assertNotIn("hand_excludes_card_ids", pkg["data"]["drinks"]["battle_rules"][1])
        self.assertNotIn("make_hand_room", pkg["data"]["drinks"]["battle_rules"][1])

        raw_pkg = copy.deepcopy(pkg)
        raw_pkg["data"]["sequences"][0]["pull_source"]["make_hand_room"] = False
        raw_pkg["data"]["sequences"][1]["pull_source"] = None
        raw_pkg["data"]["drinks"]["battle_rules"][0]["make_hand_room"] = False
        imported = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(), raw_pkg, target_profession="集中", catalog=self.catalog,
        )
        imp_prof = imported["professions"]["集中"]
        self.assertNotIn("make_hand_room", imp_prof["battle"]["play_sequences"][0]["pull_source"])
        self.assertNotIn("pull_source", imp_prof["battle"]["play_sequences"][1])
        self.assertNotIn("make_hand_room", imp_prof["drinks"]["battle_rules"][0])

        bad_pkg = copy.deepcopy(pkg)
        bad_pkg["data"]["sequences"][0]["pull_source"] = {"drink_ids": [], "make_hand_room": True}
        self.assertTrue(strategy_v2.validate_share_package(bad_pkg, expected_profession="集中", catalog=self.catalog))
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
assert 'additional_card_uses' in mod.EXTENDED_NUMERIC_METRICS
assert 'remaining_card_uses' in mod.EXTENDED_NUMERIC_METRICS
assert 'hand_card_count' in mod.EXTENDED_NUMERIC_METRICS
assert 'is_final_attr_turn' in mod.EXTENDED_BOOL_METRICS
assert mod.VALID_COMPRESSION_SCOPES == ('unconfigured_only', 'include_configured')
assert not hasattr(mod, 'VALID_DECISION_MODES')
assert not any(k == 'maa' or k.startswith('maa.') for k in sys.modules)
"""
        proc = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")


class TestCardSemanticsHandRoomPrimitives(unittest.TestCase):
    def test_adds_to_hand_and_opens_modal_immediate(self) -> None:
        for cid_or_name in (816, "わたしだけの思い出+", 99, "アイドル宣言+", 161, 475, 247, 477, 918, 732):
            self.assertTrue(card_semantics.adds_to_hand_immediate(cid_or_name), msg=cid_or_name)
        self.assertTrue(card_semantics.adds_to_hand_immediate(99, upgraded=False))
        self.assertTrue(card_semantics.adds_to_hand_immediate(247, upgraded=False))

        # 245/301/752 抽牌在 at:turn / at:afterStartOfTurn 中，599 仅 moveRandomToTopOfDeck，不可误标
        for cid_or_name in (245, "全力サポート+", 599, "天賦の才+", 117, 762, 301, 752, 818, 999999, "未知卡牌"):
            self.assertFalse(card_semantics.adds_to_hand_immediate(cid_or_name), msg=cid_or_name)
        self.assertFalse(card_semantics.adds_to_hand_immediate(245, upgraded=False))

        for cid_or_name in (790, "先生でアイドル！+", 875, "好きを集める一番星", 830, 727, 417, 754, 701):
            self.assertTrue(card_semantics.opens_card_modal_immediate(cid_or_name), msg=cid_or_name)
        self.assertFalse(card_semantics.opens_card_modal_immediate(555))
        self.assertTrue(card_semantics.opens_card_modal_immediate(555, confirmed_custom_options=[43]))
        self.assertFalse(card_semantics.opens_card_modal_immediate(555, upgraded=False, confirmed_custom_options=[43]))
        for cid_or_name in (245, 117, 599, 816, 762, 373, 999999, "未知卡牌"):
            self.assertFalse(card_semantics.opens_card_modal_immediate(cid_or_name), msg=cid_or_name)

    def test_fixed_resource_costs_hp_cost_and_drink_stamina_cost(self) -> None:
        self.assertEqual(card_semantics.fixed_resource_costs(117), {"buff:good_condition": 1})
        self.assertEqual(card_semantics.fixed_resource_costs("存在感+"), {"buff:good_condition": 1})
        self.assertEqual(card_semantics.fixed_resource_costs(117, upgraded=False), {"buff:good_condition": 2})
        self.assertEqual(card_semantics.fixed_resource_costs(165), {"buff:concentration": 3})
        self.assertEqual(card_semantics.fixed_resource_costs(87), {"buff:concentration": 2})
        self.assertEqual(card_semantics.fixed_resource_costs(139), {"buff:good_impression": 1})
        self.assertEqual(card_semantics.fixed_resource_costs(97), {"buff:enthusiasm": 2})
        self.assertEqual(card_semantics.fixed_resource_costs(441), {"full_power": 3})
        self.assertEqual(card_semantics.fixed_resource_costs(776), {"buff:great_condition": 1})
        self.assertEqual(card_semantics.fixed_resource_costs(245), {})
        self.assertEqual(card_semantics.fixed_resource_costs(999999), {})

        # 全部 8 项已确证减消耗定制精确折减（含多层扣减、下限 0、未强化不生效）
        self.assertEqual(card_semantics.fixed_resource_costs(117, confirmed_custom_options=[31]), {})
        self.assertEqual(card_semantics.fixed_resource_costs(117, confirmed_custom_options={31: 1}), {})
        self.assertEqual(
            card_semantics.fixed_resource_costs(117, upgraded=False, confirmed_custom_options=[31]),
            {"buff:good_condition": 2},
        )
        self.assertEqual(card_semantics.fixed_resource_costs(165, confirmed_custom_options=[32]), {"buff:concentration": 2})
        self.assertEqual(card_semantics.fixed_resource_costs(165, confirmed_custom_options=[32, 32]), {"buff:concentration": 1})
        self.assertEqual(card_semantics.fixed_resource_costs(165, confirmed_custom_options=[32, 32, 32, 32]), {})
        self.assertEqual(card_semantics.fixed_resource_costs(87, confirmed_custom_options=[32]), {"buff:concentration": 1})
        self.assertEqual(card_semantics.fixed_resource_costs(139, confirmed_custom_options=[33]), {})
        self.assertEqual(card_semantics.fixed_resource_costs(97, confirmed_custom_options=[34]), {"buff:enthusiasm": 1})
        self.assertEqual(card_semantics.fixed_resource_costs(441, confirmed_custom_options=[35]), {"full_power": 2})
        self.assertEqual(card_semantics.fixed_resource_costs(776, confirmed_custom_options=[104]), {})

        # 585 夏夜に咲く思い出+: cost-=4（未强化 cost-=7），受元気抵消与定制 29(-2/层) 折减；816 stamina-=3 受定制 30(-1/层) 折减
        self.assertEqual(card_semantics.card_worst_case_hp_cost(585), 4)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(585, genki=0), 4)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(585, genki=2), 2)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(585, genki=10), 0)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(585, confirmed_custom_options=[29]), 2)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(585, confirmed_custom_options=[29, 29]), 0)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(585, genki=1, confirmed_custom_options=[29]), 1)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(585, upgraded=False, confirmed_custom_options=[29]), 7)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(585, upgraded=False, genki=2), 5)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(816, genki=10), 3)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(816, genki=10, confirmed_custom_options=[30]), 2)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(816, confirmed_custom_options=[30, 30]), 1)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(277, confirmed_custom_options=[30]), 0)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(245), 0)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(787, confirmed_custom_options=[30]), 999)
        self.assertEqual(card_semantics.card_worst_case_hp_cost(999999), 0)

        for did in (12, 14, 22, 25, 28):
            self.assertEqual(card_semantics.drink_fixed_stamina_cost(did), 2, msg=did)
        for did in (1, 3, 10, 18, 999):
            self.assertEqual(card_semantics.drink_fixed_stamina_cost(did), 0, msg=did)
        self.assertEqual(card_semantics.drink_fixed_stamina_cost(True), 0)  # type: ignore[arg-type]

    def test_is_safe_hand_room_card_boundaries(self) -> None:
        cond_gc_gt3 = [{"metric": "buff:good_condition", "op": ">", "value": 3}]

        # 锚点卡排除（按 ID / 全名 / 基名）
        self.assertFalse(card_semantics.is_safe_hand_room_card(762, excluded_card_ids=[762]))
        self.assertFalse(card_semantics.is_safe_hand_room_card("脚光+", excluded_card_names=["脚光+"]))
        self.assertFalse(card_semantics.is_safe_hand_room_card(762, excluded_card_names=["脚光"]))

        # 绝对禁止类：trouble / 增手 / 换手 / 弹窗或免费连锁 / 双发 / 全清零 / 加回合 / 加牌库 / 未知卡
        for bad_card in (23, 816, 99, 161, 475, 247, 790, 875, 727, 417, 163, 153, 619, 787, 171, 728, 705, 999999, "未知卡"):
            self.assertFalse(
                card_semantics.is_safe_hand_room_card(bad_card, remaining_card_uses=3),
                msg=f"应禁止腾格卡 {bad_card!r}",
            )
        # 确证定制 94（加回合）与 43（holdSelected[deck] 弹窗）同样排除
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(245, confirmed_custom_options=[94], remaining_card_uses=2),
        )
        self.assertTrue(card_semantics.is_safe_hand_room_card(555, remaining_card_uses=2))
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(555, remaining_card_uses=2, confirmed_custom_options=[43]),
        )

        # 即时再动放行；245 仅下回合抽牌且无好調消耗，好調==4 仍安全
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                245, conditions=cond_gc_gt3, hud_values={"buff:good_condition": 4}, remaining_card_uses=1,
            )
        )
        # 确证定制 38（使用数+1）仅对强化卡生效
        self.assertFalse(card_semantics.is_safe_hand_room_card(111, remaining_card_uses=1))
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(111, remaining_card_uses=1, confirmed_custom_options=[38])
        )
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(
                111, upgraded=False, remaining_card_uses=1, confirmed_custom_options=[38],
            )
        )

        # 延迟/条件再动陷阱（599/818/627）：remaining_card_uses=1 或 None 时拒绝；剩余行动次数 >= 2 时放行
        for trap_cid in (599, 818, 627):
            self.assertFalse(card_semantics.is_safe_hand_room_card(trap_cid, remaining_card_uses=1), msg=trap_cid)
            self.assertFalse(card_semantics.is_safe_hand_room_card(trap_cid, remaining_card_uses=None), msg=trap_cid)
            self.assertTrue(card_semantics.is_safe_hand_room_card(trap_cid, remaining_card_uses=2), msg=trap_cid)

        # 非即时再动卡在剩余行动次数 >= 2 规则下：当前仅 2 次不可腾格（打出后剩 1 次破条件），3 次才可
        cond_uses_ge2 = [{"metric": "remaining_card_uses", "op": ">=", "value": 2}]
        self.assertFalse(card_semantics.is_safe_hand_room_card(599, conditions=cond_uses_ge2, remaining_card_uses=2))
        self.assertTrue(card_semantics.is_safe_hand_room_card(599, conditions=cond_uses_ge2, remaining_card_uses=3))
        self.assertTrue(card_semantics.is_safe_hand_room_card(245, conditions=cond_uses_ge2, remaining_card_uses=2))

        # 条件余量守恒：117 存在感+ 扣 goodConditionTurns-=1（未强化 -=2），确证定制 31 折减后消耗归 0
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(117, conditions=cond_gc_gt3, hud_values={"buff:good_condition": 4})
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                117,
                conditions=cond_gc_gt3,
                hud_values={"buff:good_condition": 4},
                confirmed_custom_options=[31],
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                117,
                conditions=cond_gc_gt3,
                hud_values={"buff:good_condition": 4},
                confirmed_custom_options={31: 1},
            )
        )
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(
                117,
                upgraded=False,
                conditions=cond_gc_gt3,
                hud_values={"buff:good_condition": 4},
                confirmed_custom_options=[31],
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(117, conditions=cond_gc_gt3, hud_values={"buff:good_condition": 5})
        )
        self.assertFalse(card_semantics.is_safe_hand_room_card(117, conditions=cond_gc_gt3, hud_values=None))
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(
                117,
                conditions=[{"metric": "buff:good_condition", "op": "==", "value": 4}],
                hud_values={"buff:good_condition": 4},
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                117,
                conditions=[{"metric": "buff:good_condition", "op": "==", "value": 4}],
                hud_values={"buff:good_condition": 4},
                confirmed_custom_options=[31],
            )
        )
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(
                117,
                conditions=[{"metric": "buff:good_condition", "op": ">=", "value": 5}],
                hud_values={"buff:good_condition": 5},
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                117,
                conditions=[{"metric": "buff:good_condition", "op": ">=", "value": 5}],
                hud_values={"buff:good_condition": 6},
            )
        )
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(
                117, upgraded=False, conditions=cond_gc_gt3, hud_values={"buff:good_condition": 5},
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                117, upgraded=False, conditions=cond_gc_gt3, hud_values={"buff:good_condition": 6},
            )
        )
        # 165 魅惑の視線+ 扣 concentration-=3（确证定制 32 减 1 后为 2）
        cond_conc = [{"metric": "buff:concentration", "op": ">=", "value": 5}]
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(165, conditions=cond_conc, hud_values={"buff:concentration": 7})
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                165, conditions=cond_conc, hud_values={"buff:concentration": 7}, confirmed_custom_options=[32],
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(165, conditions=cond_conc, hud_values={"buff:concentration": 8})
        )

        # pointer_state 受约束时排除切姿态卡（441 切 preservation）
        self.assertTrue(card_semantics.is_safe_hand_room_card(441))
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(
                441,
                conditions=[{"metric": "pointer_state", "op": "==", "value": "strong"}],
                hud_values={"pointer_state": "strong"},
            )
        )

        # 饮料体力预检：仅 hud_values 已有 stamina 且 drink_fixed_stamina_cost > 0 时校验 stamina - hp_cost > cost
        black_vinegar_cost = card_semantics.drink_fixed_stamina_cost(22)
        self.assertEqual(black_vinegar_cost, 2)
        self.assertTrue(card_semantics.is_safe_hand_room_card(245, drink_fixed_stamina_cost=black_vinegar_cost))
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(
                245, hud_values={"stamina": 2}, drink_fixed_stamina_cost=black_vinegar_cost,
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                245, hud_values={"stamina": 3}, drink_fixed_stamina_cost=black_vinegar_cost,
            )
        )
        # 585 cost-=4：无元気按最坏扣 4 体力，有元気 4 或确证定制 29(-2) 时按实际扣减
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(
                585, hud_values={"stamina": 6}, drink_fixed_stamina_cost=black_vinegar_cost,
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                585, hud_values={"stamina": 5}, confirmed_custom_options=[29], drink_fixed_stamina_cost=black_vinegar_cost,
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                585, hud_values={"stamina": 7}, drink_fixed_stamina_cost=black_vinegar_cost,
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                585, hud_values={"stamina": 6, "genki": 4}, drink_fixed_stamina_cost=black_vinegar_cost,
            )
        )
        # 277 stamina-=1 直接扣体力，不吃元気抵消；确证定制 30(-1) 后直扣归 0
        self.assertFalse(
            card_semantics.is_safe_hand_room_card(
                277, hud_values={"stamina": 3, "genki": 10}, drink_fixed_stamina_cost=black_vinegar_cost,
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                277,
                hud_values={"stamina": 3, "genki": 0},
                confirmed_custom_options=[30],
                drink_fixed_stamina_cost=black_vinegar_cost,
            )
        )
        self.assertTrue(
            card_semantics.is_safe_hand_room_card(
                277, hud_values={"stamina": 4, "genki": 0}, drink_fixed_stamina_cost=black_vinegar_cost,
            )
        )

    def test_card_semantics_hand_room_imports_cleanly_without_maa(self) -> None:
        script = """
import importlib, pathlib, sys
sys.path.insert(0, str(pathlib.Path.cwd()))
class _BlockForbidden:
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(p + '.') for p in ('maa', 'cv2', 'numpy')):
            raise ImportError(f'blocked {fullname}')
sys.meta_path.insert(0, _BlockForbidden())
cs = importlib.import_module('extensions.hif.card_semantics')
assert cs.adds_to_hand_immediate(816) is True
assert cs.adds_to_hand_immediate(245) is False
assert cs.opens_card_modal_immediate(790) is True
assert cs.drink_fixed_stamina_cost(22) == 2
cond = [{'metric': 'buff:good_condition', 'op': '>', 'value': 3}]
assert cs.is_safe_hand_room_card(245, conditions=cond, hud_values={'buff:good_condition': 4}) is True
assert cs.is_safe_hand_room_card(117, conditions=cond, hud_values={'buff:good_condition': 4}) is False
"""
        proc = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")


if __name__ == "__main__":
    unittest.main()
