"""旧版 HIF 策略（v1）→ Schema v2 转换核心单元测试矩阵。"""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import followups, legacy_strategy_converter as conv, strategy_v2


def _issues_by_category(issues, category, *, level=None):
    return [
        item
        for item in issues
        if item["category"] == category and (level is None or item["level"] == level)
    ]


class TestCardRenamesPreprocessing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()
        cls.renames = conv.load_card_renames()

    def test_load_card_renames_valid_and_fallback_on_missing_or_corrupt(self):
        self.assertGreaterEqual(len(self.renames), 11)
        for old_name, new_name in (
            ("愛をこめて+", "愛を込めて+"),
            ("月明りに包まれて+", "月明かりに包まれて+"),
            ("夢と現境界線+", "夢と現の境界線+"),
            ("ストレッチ談義+", "ストレッチ談議+"),
        ):
            self.assertEqual(self.renames.get(old_name), new_name)
            # Catalog 直接查旧汉字/假名返回 None，必须经由改名预处理才能命中
            self.assertIsNone(self.cat.card_id(old_name))
            self.assertIsNotNone(self.cat.card_id(new_name))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            self.assertEqual(conv.load_card_renames(tmp_dir), {})
            (tmp_dir / "hif_card_renames.json").write_text("{broken json", encoding="utf-8")
            self.assertEqual(conv.load_card_renames(tmp_dir), {})
            (tmp_dir / "hif_card_renames.json").write_text('["not", "a", "dict"]', encoding="utf-8")
            self.assertEqual(conv.load_card_renames(tmp_dir), {})

    def test_four_kanji_kana_renames_resolve_across_all_sections(self):
        cards_priority = {
            "priority_profiles": {
                "集中": [
                    {"key": "愛をこめて+", "priority": 0},
                    {"key": "月明りに包まれて+", "priority": 1},
                    {"key": "夢と現境界線+", "priority": 2},
                    {"key": "ストレッチ談義+", "priority": 3},
                ]
            },
            "no_extra_turn_profiles": {"集中": ["愛をこめて+", "ストレッチ談義+"]},
            "conditional_priority_profiles": {
                "集中": {
                    "月明りに包まれて+": {"priority": 0, "remaining_turns_lte": 3},
                }
            },
            "use_condition_profiles": {
                "集中": {
                    "夢と現境界線+": [{"remaining_turns_lte": 4}],
                }
            },
            "play_sequence_profiles": {
                "集中": {
                    "愛をこめて+": {
                        "targets": ["月明りに包まれて+"],
                        "wait_turns": 2,
                        "wait_after_success": False,
                        "target_policy": "normal",
                        "drinks": {
                            "before": [],
                            "after": [],
                            "waiting": [],
                            "targets": {"月明りに包まれて+": {"before": ["初星水"], "after": []}},
                        },
                    }
                }
            },
            "preferred_acquisition_profiles": {
                "集中": [{"name": "夢と現境界線+"}, "ストレッチ談義+"],
            },
            "swap_out_priority_profiles": {"集中": ["ストレッチ談義+"]},
            "swap_out_options_profiles": {
                "集中": {
                    "愛をこめて+": {"prefer_uncustomized": True, "allow_customized": False},
                }
            },
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        prof = res["strategy"]["professions"]["集中"]
        self.assertEqual(prof["battle"]["priority_card_ids"], [465, 587, 730, 243])
        self.assertEqual(prof["battle"]["no_extra_turn_card_ids"], [465, 243])
        self.assertEqual([r["card_id"] for r in prof["battle"]["card_rules"]], [587, 730])
        seq = prof["battle"]["play_sequences"][0]
        self.assertEqual(seq["source_card_id"], 465)
        self.assertEqual(seq["target_card_ids"], [587])
        self.assertEqual(seq["drinks"]["targets"]["587"]["before"], [1])
        self.assertEqual(prof["acquisition"]["preferred_card_ids"], [730, 243])
        self.assertEqual(prof["acquisition"]["swap_out_card_ids"], [243])
        self.assertIn("465", prof["acquisition"]["swap_out_options"])
        self.assertTrue(_issues_by_category(res["issues"], "card_rename", level="info"))
        self.assertTrue(_issues_by_category(res["issues"], "legacy_format_compat", level="info"))

    def test_coexisting_old_and_new_names_keep_new_entry_in_dict_and_list(self):
        # 字典：旧名在前与新名在前两种顺序均应保留新名条目
        issues_dict = []
        raw_dict = {
            "愛をこめて+": {"priority": 99},
            "愛を込めて+": {"priority": 1},
            "月明かりに包まれて+": {"priority": 2},
            "月明りに包まれて+": {"priority": 88},
        }
        renamed_dict = conv.apply_card_renames(raw_dict, self.renames, issues=issues_dict, path_prefix="root")
        self.assertEqual(renamed_dict, {"愛を込めて+": {"priority": 1}, "月明かりに包まれて+": {"priority": 2}})
        self.assertEqual(len(_issues_by_category(issues_dict, "card_rename", level="info")), 2)

        # 列表（字符串列表 & dict 条目列表）：新旧并存时保留新名并跳过旧名
        issues_list = []
        raw_str_list = ["夢と現境界線+", "夢と現の境界線+", "ストレッチ談議+", "ストレッチ談義+"]
        renamed_str_list = conv.apply_card_renames(raw_str_list, self.renames, issues=issues_list)
        self.assertEqual(renamed_str_list, ["夢と現の境界線+", "ストレッチ談議+"])
        self.assertEqual(len(_issues_by_category(issues_list, "card_rename", level="info")), 2)

        issues_entries = []
        raw_entries = [
            {"key": "愛をこめて+", "priority": 10},
            {"key": "愛を込めて+", "priority": 0},
        ]
        renamed_entries = conv.apply_card_renames(raw_entries, self.renames, issues=issues_entries)
        self.assertEqual(renamed_entries, [{"key": "愛を込めて+", "priority": 0}])
        self.assertEqual(len(_issues_by_category(issues_entries, "card_rename", level="info")), 1)


class TestPriorityUnknownAndNoExtraTurn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()

    def test_priority_profiles_sorting_tie_dedup_unknown_and_deprecated_meta(self):
        cards_priority = {
            "priority_profiles": {
                "集中": [
                    {"key": "脚光+", "priority": 2, "template": "old.png", "name": "脚光"},
                    {"key": "わたしだけの思い出+", "priority": 0},
                    {"key": "あなたがくれた夢+", "priority": 2},
                    {"key": "脚光+", "priority": 5},
                    {"key": "存在しないカード+", "priority": 1},
                    {"key": "存在感+", "priority": -3},
                    {"key": "夏夜に咲く思い出+"},
                ]
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        # 排序期望：(0, 1) わたしだけの思い出+(816) -> (1, 4) 未知跳过 -> (2, 0) 脚光+(762)
        # -> (2, 2) あなたがくれた夢+(818) -> (5, 3) 脚光+ 去重 -> (5, 5) 存在感+(117, 负值按 idx=5 排)
        # -> (6, 6) 夏夜に咲く思い出+(585, 缺 priority 按 idx=6 排)
        battle = res["strategy"]["professions"]["集中"]["battle"]
        self.assertEqual(battle["priority_card_ids"], [816, 762, 818, 117, 585])
        self.assertEqual(battle["priority_values"], {"816": 0, "762": 2, "818": 2, "117": 5, "585": 6})
        self.assertTrue(all(type(v) is int for v in battle["priority_values"].values()))

        # v2 已原生支持并列优先级，不再产生 priority_tie 降级告警
        self.assertEqual(_issues_by_category(res["issues"], "priority_tie"), [])
        self.assertTrue(_issues_by_category(res["issues"], "unknown_card", level="warning"))
        self.assertTrue(_issues_by_category(res["issues"], "duplicate_card", level="info"))
        self.assertTrue(_issues_by_category(res["issues"], "deprecated_field", level="info"))
        self.assertTrue(_issues_by_category(res["issues"], "invalid_value", level="warning"))

    def test_priority_values_lossless_preservation_and_contiguous_omission(self):
        cards_priority = {
            "unknown_priority_profiles": {"集中": 11, "好调": 11},
            "priority_profiles": {
                # 跳号 + 小数 + 并列 + 大于 unknown_priority（20 > 11）
                "集中": [
                    {"key": "わたしだけの思い出+", "priority": 0.5},
                    {"key": "脚光+", "priority": 2.0},
                    {"key": "あなたがくれた夢+", "priority": 2},
                    {"key": "存在感+", "priority": 20},
                ],
                # 非 0 起步（1, 2）
                "好调": [
                    {"key": "軽い足取り+", "priority": 1},
                    {"key": "愛嬌+", "priority": 2},
                ],
                # 连续 0..N-1（含乱序输入与浮点整数）-> 排序后省略 priority_values
                "好印象": [
                    {"key": "脚光+", "priority": 1.0},
                    {"key": "わたしだけの思い出+", "priority": 0.0},
                ],
                # 空表 -> 省略 priority_values
                "元気": [],
            },
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        self.assertEqual(_issues_by_category(res["issues"], "priority_tie"), [])

        conc_battle = res["strategy"]["professions"]["集中"]["battle"]
        self.assertEqual(conc_battle["priority_card_ids"], [816, 762, 818, 117])
        self.assertEqual(conc_battle["priority_values"], {"816": 0.5, "762": 2, "818": 2, "117": 20})
        self.assertIs(type(conc_battle["priority_values"]["816"]), float)
        self.assertIs(type(conc_battle["priority_values"]["762"]), int)

        kd_battle = res["strategy"]["professions"]["好调"]["battle"]
        self.assertEqual(kd_battle["priority_card_ids"], [25, 27])
        self.assertEqual(kd_battle["priority_values"], {"25": 1, "27": 2})

        hi_battle = res["strategy"]["professions"]["好印象"]["battle"]
        self.assertEqual(hi_battle["priority_card_ids"], [816, 762])
        self.assertNotIn("priority_values", hi_battle)

        self.assertNotIn("priority_values", res["strategy"]["professions"]["元気"]["battle"])

        # 投影视图完整透传无损自定义数值
        conc_view = strategy_v2.project_profession_view(res["strategy"]["professions"]["集中"], "集中", catalog=self.cat)
        self.assertEqual(
            [(e["card_id"], e["priority"]) for e in conc_view["battle"]["priority_entries"]],
            [(816, 0.5), (762, 2), (818, 2), (117, 20)],
        )

        # merge 模式将原本有自定义 priority_values 的职业覆盖为连续 0..N-1 时不得残留旧 priority_values
        merged_reset = conv.convert_legacy_strategy_data(
            cards_priority={
                "priority_profiles": {
                    "集中": [
                        {"key": "わたしだけの思い出+", "priority": 0},
                        {"key": "脚光+", "priority": 1},
                    ]
                }
            },
            base_strategy=res["strategy"],
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(merged_reset["strategy"], catalog=self.cat), [])
        self.assertNotIn("priority_values", merged_reset["strategy"]["professions"]["集中"]["battle"])
        # 未涉及的 好调 保留其原有 priority_values
        self.assertEqual(merged_reset["strategy"]["professions"]["好调"]["battle"]["priority_values"], {"25": 1, "27": 2})

        # 旧版单职业分享 JSON 转换往返无损保留 priority_values（含并列、小数与 > unknown_priority）
        legacy_share = {
            "format": "MaaGakumasu-HIF-priority",
            "version": 1,
            "profession": "集中",
            "unknown_priority": 11,
            "priority": [
                {"key": "わたしだけの思い出+", "priority": 0.5},
                {"key": "脚光+", "priority": 2},
                {"key": "あなたがくれた夢+", "priority": 2},
                {"key": "存在感+", "priority": 15},
            ],
        }
        share_res = conv.convert_legacy_share_to_v2(legacy_share, profession="集中", catalog=self.cat)
        self.assertEqual(_issues_by_category(share_res["issues"], "priority_tie"), [])
        self.assertEqual(
            share_res["share"]["data"]["battle"]["priority_values"],
            {"816": 0.5, "762": 2, "818": 2, "117": 15},
        )
        imported = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(), share_res["share"], target_profession="集中", catalog=self.cat,
        )
        self.assertEqual(
            imported["professions"]["集中"]["battle"]["priority_values"],
            {"816": 0.5, "762": 2, "818": 2, "117": 15},
        )

    def test_unknown_priority_profiles_valid_and_invalid_fallbacks(self):
        cards_priority = {
            "priority_profiles": {
                "集中": [{"key": "脚光+", "priority": 0}],
                "全力": [{"key": "脚光+", "priority": 0}],
                "好调": [{"key": "脚光+", "priority": 0}],
            },
            "unknown_priority_profiles": {
                "集中": 13,
                "全力": -1,
                "好调": True,
            },
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        profs = res["strategy"]["professions"]
        self.assertEqual(profs["集中"]["battle"]["unknown_priority"], 13.0)
        self.assertEqual(profs["全力"]["battle"]["unknown_priority"], 8.0)
        self.assertEqual(profs["好调"]["battle"]["unknown_priority"], 11.0)
        self.assertEqual(len(_issues_by_category(res["issues"], "invalid_value", level="warning")), 2)

    def test_no_extra_turn_profiles_conversion_dedup_and_unknown(self):
        cards_priority = {
            "no_extra_turn_profiles": {
                "集中": ["脚光+", "脚光+", "未知のカード+", "わたしだけの思い出+"],
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(res["strategy"]["professions"]["集中"]["battle"]["no_extra_turn_card_ids"], [762, 816])
        self.assertTrue(_issues_by_category(res["issues"], "duplicate_card", level="info"))
        self.assertTrue(_issues_by_category(res["issues"], "unknown_card", level="warning"))


class TestHoldPriorityAndUnconfiguredPreference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()

    def test_hold_priority_anomaly_defaults_placeholder_and_non_anomaly_warning(self):
        # 全力缺 ordered 时 v1 默认 False；強気显式 ordered=True 保留；非全力/強気非空或 ordered=True 告警并跳过
        cards_priority = {
            "hold_priority_profiles": {
                "全力": {"cards": ["脚光+", "わたしだけの思い出+"]},
                "強気": {"cards": ["存在感+"], "ordered": True},
                "集中": {"cards": ["脚光+"], "ordered": False},
                "好调": {"cards": [], "ordered": True},
                "好印象": {"cards": [], "ordered": False},
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        profs = res["strategy"]["professions"]
        self.assertEqual(profs["全力"]["battle"]["hold_priority_card_ids"], [762, 816])
        self.assertFalse(profs["全力"]["battle"]["hold_priority_ordered"])
        self.assertEqual(profs["強気"]["battle"]["hold_priority_card_ids"], [117])
        self.assertTrue(profs["強気"]["battle"]["hold_priority_ordered"])
        # 非全力/強気均不写入 hold_priority_card_ids，且 集中/好调 触发 unsupported_for_profession 告警，好印象空占位不告警
        self.assertEqual(profs["集中"]["battle"]["hold_priority_card_ids"], [])
        self.assertEqual(profs["好调"]["battle"]["hold_priority_card_ids"], [])
        unsupported = _issues_by_category(res["issues"], "unsupported_for_profession", level="warning")
        self.assertEqual(len(unsupported), 2)
        self.assertTrue(any("集中" in item["path"] for item in unsupported))
        self.assertTrue(any("好调" in item["path"] for item in unsupported))

    def test_hold_priority_empty_placeholder_does_not_overwrite_base_in_merge(self):
        base = strategy_v2.blank_strategy_v2()
        base["professions"]["全力"]["battle"]["priority_card_ids"] = [816]
        base["professions"]["全力"]["battle"]["hold_priority_card_ids"] = [762]
        base["professions"]["全力"]["battle"]["hold_priority_ordered"] = True

        # v1 面板保存常为 6 职业写入空占位 {"ordered": False, "cards": []}
        cards_priority = {
            "priority_profiles": {"集中": [{"key": "脚光+", "priority": 0}]},
            "hold_priority_profiles": {
                prof: {"ordered": False, "cards": []} for prof in strategy_v2.PROFESSIONS
            },
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertEqual(res["converted_professions"], ["集中"])
        fp_battle = res["strategy"]["professions"]["全力"]["battle"]
        self.assertEqual(fp_battle["priority_card_ids"], [816])
        self.assertEqual(fp_battle["hold_priority_card_ids"], [762])
        self.assertTrue(fp_battle["hold_priority_ordered"])
        self.assertEqual(_issues_by_category(res["issues"], "unsupported_for_profession", level="warning"), [])

    def test_unconfigured_card_preference_dual_sync_and_strip_smart(self):
        cards_priority = {
            "unconfigured_card_preference_profiles": {
                "集中": {
                    "mode": "remaining_turns",
                    "early": "mental",
                    "late": "active",
                    "remaining_turns_lte": 5,
                    "prefer_upgraded": True,
                },
                "好调": {
                    "mode": "smart",
                    "early": "active",
                    "late": "mental",
                    "remaining_turns_lte": 4,
                    "prefer_upgraded": True,
                },
                "元気": {
                    "mode": "none",
                    "prefer_upgraded": True,
                },
                "好印象": {
                    "mode": "invalid_mode",
                    "early": "bad",
                    "late": "bad",
                    "remaining_turns_lte": 0,
                    "prefer_upgraded": "yes",
                    "extra_field": 1,
                },
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        profs = res["strategy"]["professions"]

        self.assertEqual(profs["集中"]["battle"]["unconfigured_card_policy"], "remaining_turns")
        self.assertEqual(profs["集中"]["battle"]["unconfigured_card_preference"]["mode"], "remaining_turns")
        self.assertEqual(profs["集中"]["battle"]["unconfigured_card_preference"]["remaining_turns_lte"], 5)
        self.assertTrue(profs["集中"]["battle"]["unconfigured_card_preference"]["prefer_upgraded"])

        # smart 被剥离归一化为 none / default
        self.assertEqual(profs["好调"]["battle"]["unconfigured_card_policy"], "default")
        self.assertEqual(profs["好调"]["battle"]["unconfigured_card_preference"]["mode"], "none")
        self.assertTrue(_issues_by_category(res["issues"], "deprecated_value", level="warning"))

        # mode="none" 对应 policy="default"
        self.assertEqual(profs["元気"]["battle"]["unconfigured_card_policy"], "default")
        self.assertEqual(profs["元気"]["battle"]["unconfigured_card_preference"]["mode"], "none")
        self.assertTrue(profs["元気"]["battle"]["unconfigured_card_preference"]["prefer_upgraded"])

        # 无效字段安全回退
        self.assertEqual(profs["好印象"]["battle"]["unconfigured_card_policy"], "default")
        self.assertEqual(profs["好印象"]["battle"]["unconfigured_card_preference"]["remaining_turns_lte"], 3)


class TestConditionalPriorityAndUseConditions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()

    def test_conditional_priority_any_split_vs_all_single_rule(self):
        cards_priority = {
            "conditional_priority_profiles": {
                "全力": {
                    # mode="any"：回合上下界合为 1 个 AND 组 + full_power_lt + pointer_states -> 拆为 3 条等价规则
                    "脚光+": {
                        "priority": 1,
                        "mode": "any",
                        "remaining_turns_gte": 2,
                        "remaining_turns_lte": 6,
                        "full_power_lt": 10,
                        "pointer_states": ["全力", "強気", "全力"],
                    },
                    # mode="all"：所有条件合并为单条规则，单指针状态用 "=="
                    "わたしだけの思い出+": {
                        "priority": 0.5,
                        "mode": "all",
                        "remaining_turns_gte": 3,
                        "remaining_turns_lte": 8,
                        "full_power_lt": 5,
                        "pointer_states": ["温存"],
                    },
                },
                "集中": {
                    # 非全力/強気：mode="any" 忽略不支持的 full_power_lt / pointer_states，保留合法回合条件
                    "存在感+": {
                        "priority": 2,
                        "mode": "any",
                        "remaining_turns_lte": 4,
                        "full_power_lt": 10,
                        "pointer_states": ["全力"],
                    },
                    # 非全力/強気：mode="all" 含不支持条件时整条跳过
                    "夏夜に咲く思い出+": {
                        "priority": 1,
                        "mode": "all",
                        "remaining_turns_lte": 4,
                        "full_power_lt": 10,
                    },
                    # 回合下限 > 上限 跳过并告警
                    "あなたがくれた夢+": {
                        "priority": 0,
                        "mode": "all",
                        "remaining_turns_gte": 6,
                        "remaining_turns_lte": 2,
                    },
                },
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])

        fp_rules = res["strategy"]["professions"]["全力"]["battle"]["card_rules"]
        kyakkou_rules = [r for r in fp_rules if r["card_id"] == 762]
        self.assertEqual(len(kyakkou_rules), 3)
        for rule in kyakkou_rules:
            self.assertFalse(rule["gate"])
            self.assertEqual(rule["priority_override"], 1)
        self.assertEqual(
            kyakkou_rules[0]["conditions"],
            [
                {"metric": "remaining_turns", "op": ">=", "value": 2},
                {"metric": "remaining_turns", "op": "<=", "value": 6},
            ],
        )
        self.assertEqual(kyakkou_rules[1]["conditions"], [{"metric": "full_power", "op": "<", "value": 10}])
        self.assertEqual(
            kyakkou_rules[2]["conditions"],
            [{"metric": "pointer_state", "op": "in", "value": ["full_power", "strong"]}],
        )
        self.assertTrue(_issues_by_category(res["issues"], "conditional_or_split", level="info"))

        omoide_rules = [r for r in fp_rules if r["card_id"] == 816]
        self.assertEqual(len(omoide_rules), 1)
        self.assertEqual(omoide_rules[0]["priority_override"], 0.5)
        self.assertEqual(
            omoide_rules[0]["conditions"],
            [
                {"metric": "remaining_turns", "op": ">=", "value": 3},
                {"metric": "remaining_turns", "op": "<=", "value": 8},
                {"metric": "full_power", "op": "<", "value": 5},
                {"metric": "pointer_state", "op": "==", "value": "preserve"},
            ],
        )

        conc_rules = res["strategy"]["professions"]["集中"]["battle"]["card_rules"]
        self.assertEqual(len(conc_rules), 1)
        self.assertEqual(conc_rules[0]["card_id"], 117)
        self.assertEqual(conc_rules[0]["conditions"], [{"metric": "remaining_turns", "op": "<=", "value": 4}])
        self.assertGreaterEqual(len(_issues_by_category(res["issues"], "unsupported_for_profession", level="warning")), 3)
        self.assertTrue(_issues_by_category(res["issues"], "invalid_value", level="warning"))

    def test_use_condition_profiles_gate_true_clauses_and_reject_state_on_non_anomaly(self):
        cards_priority = {
            "use_condition_profiles": {
                "強気": {
                    "脚光+": [
                        {"state": "強気", "remaining_turns_lte": 5},
                        {"state": "温存"},
                        {"remaining_turns_lte": 2},
                    ],
                },
                "集中": {
                    "わたしだけの思い出+": [
                        {"state": "全力"},
                        {"remaining_turns_lte": 3},
                        {"remaining_turns_lte": 0},
                        {"extra_key": 1},
                    ],
                },
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])

        strong_rules = res["strategy"]["professions"]["強気"]["battle"]["card_rules"]
        self.assertEqual(len(strong_rules), 3)
        for rule in strong_rules:
            self.assertTrue(rule["gate"])
            self.assertIsNone(rule["priority_override"])
            self.assertEqual(rule["priority_boost"], 0)
            self.assertIsNone(rule["max_uses_per_battle"])
        self.assertEqual(
            strong_rules[0]["conditions"],
            [
                {"metric": "pointer_state", "op": "==", "value": "strong"},
                {"metric": "remaining_turns", "op": "<=", "value": 5},
            ],
        )
        self.assertEqual(strong_rules[1]["conditions"], [{"metric": "pointer_state", "op": "==", "value": "preserve"}])
        self.assertEqual(strong_rules[2]["conditions"], [{"metric": "remaining_turns", "op": "<=", "value": 2}])

        # 集中拒绝含 state 的子句与非法子句，保留合法的 remaining_turns_lte 子句
        conc_rules = res["strategy"]["professions"]["集中"]["battle"]["card_rules"]
        self.assertEqual(len(conc_rules), 1)
        self.assertEqual(conc_rules[0]["card_id"], 816)
        self.assertTrue(conc_rules[0]["gate"])
        self.assertEqual(conc_rules[0]["conditions"], [{"metric": "remaining_turns", "op": "<=", "value": 3}])
        self.assertTrue(_issues_by_category(res["issues"], "unsupported_for_profession", level="warning"))
        self.assertGreaterEqual(len(_issues_by_category(res["issues"], "invalid_value", level="warning")), 2)


class TestPlaySequencesAndFollowupRescue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()

    def test_play_sequence_steps_drinks_and_followups_validate(self):
        # 163=国民的アイドル+, 762=脚光+, 816=わたしだけの思い出+; 1=初星水, 2=烏龍茶, 22=初星黒酢, 3=ビタミンドリンク
        cards_priority = {
            "play_sequence_profiles": {
                "集中": {
                    "国民的アイドル+": {
                        "targets": ["脚光+", "わたしだけの思い出+"],
                        "wait_turns": 3,
                        "wait_after_success": True,
                        "target_policy": "reserve_first",
                        "drinks": {
                            "before": ["初星水"],
                            "after": ["烏龍茶"],
                            "waiting": ["初星黒酢"],
                            "targets": {
                                "脚光+": {"before": ["ビタミンドリンク"], "after": []},
                                "存在感+": {"before": ["初星水"], "after": []},
                            },
                        },
                    },
                    # 无后续卡但有前置用饮 -> 合法保留，自动清 waiting
                    "存在感+": {
                        "targets": [],
                        "drinks": {"before": ["初星水"], "waiting": ["初星黒酢"]},
                    },
                    # 空编排（无目标且无前后饮）-> 过滤丢弃
                    "夏夜に咲く思い出+": {
                        "targets": [],
                        "drinks": {"waiting": ["初星黒酢"]},
                    },
                }
            },
            # 同时存在时以 play_sequence_profiles 为准
            "followup_profiles": {
                "集中": {
                    "国民的アイドル+": {"targets": ["脚光+"], "use_black_vinegar": True},
                }
            },
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        seqs = res["strategy"]["professions"]["集中"]["battle"]["play_sequences"]
        self.assertEqual(len(seqs), 2)

        seq0 = seqs[0]
        self.assertEqual(seq0["id"], "seq_163")
        self.assertEqual(seq0["source_card_id"], 163)
        self.assertEqual(seq0["target_card_ids"], [762, 816])
        self.assertEqual(seq0["wait_turns"], 3)
        self.assertTrue(seq0["wait_after_success"])
        self.assertEqual(seq0["target_policy"], "reserve_first")
        # HifPlaySequenceConfig 风格 steps：before 饮 -> 起始卡 -> waiting 饮 -> 目标卡 -> after 饮
        self.assertEqual(
            seq0["steps"],
            [
                {"kind": "drink", "drink_id": 1},
                {"kind": "card", "card_id": 163},
                {"kind": "drink", "drink_id": 22},
                {"kind": "card", "card_id": 762},
                {"kind": "card", "card_id": 816},
                {"kind": "drink", "drink_id": 2},
            ],
        )
        self.assertEqual(seq0["drinks"]["targets"]["762"], {"before": [3], "after": []})
        self.assertEqual(seq0["drinks"]["targets"]["816"], {"before": [], "after": []})

        seq1 = seqs[1]
        self.assertEqual(seq1["source_card_id"], 117)
        self.assertEqual(seq1["target_card_ids"], [])
        self.assertEqual(seq1["wait_turns"], 0)
        self.assertEqual(seq1["drinks"]["waiting"], [])
        self.assertEqual(seq1["steps"], [{"kind": "drink", "drink_id": 1}, {"kind": "card", "card_id": 117}])

        # 通过 followups.validate_sequences_v2 与 followups.validate_sequences 双重验证
        validated_v2 = followups.validate_sequences_v2(seqs, catalog=self.cat)
        self.assertIn("国民的アイドル+", validated_v2)
        view = strategy_v2.project_profession_view(res["strategy"]["professions"]["集中"], "集中", catalog=self.cat)
        base_rules = {
            src: {k: r[k] for k in ("targets", "wait_turns", "wait_after_success", "target_policy", "drinks")}
            for src, r in view["battle"]["followup_rules"].items()
        }
        validated_raw = followups.validate_sequences(
            base_rules,
            set(self.cat.card_name_to_id),
            set(self.cat.drink_name_to_id),
        )
        self.assertEqual(validated_raw["国民的アイドル+"]["drinks"]["waiting"], ["初星黒酢"])

        self.assertTrue(_issues_by_category(res["issues"], "sequence_orphan_target_drinks", level="warning"))
        self.assertTrue(_issues_by_category(res["issues"], "sequence_invalid_waiting", level="warning"))
        self.assertTrue(_issues_by_category(res["issues"], "empty_sequence_dropped", level="info"))
        self.assertTrue(_issues_by_category(res["issues"], "deprecated_field", level="info"))

    def test_followup_profiles_rescue_with_use_black_vinegar(self):
        cards_priority = {
            "followup_profiles": {
                "集中": {
                    "国民的アイドル+": {
                        "targets": ["脚光+"],
                        "wait_turns": 3,
                        "wait_after_success": False,
                        "target_policy": "combo_only",
                        "use_black_vinegar": True,
                    }
                }
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        seqs = res["strategy"]["professions"]["集中"]["battle"]["play_sequences"]
        self.assertEqual(len(seqs), 1)
        self.assertEqual(seqs[0]["drinks"]["waiting"], [22])
        self.assertEqual(
            seqs[0]["steps"],
            [
                {"kind": "card", "card_id": 163},
                {"kind": "drink", "drink_id": 22},
                {"kind": "card", "card_id": 762},
            ],
        )
        self.assertTrue(_issues_by_category(res["issues"], "legacy_followup_fallback", level="warning"))
        self.assertTrue(_issues_by_category(res["issues"], "legacy_followup_fallback", level="info"))
        followups.validate_sequences_v2(seqs, catalog=self.cat)

    def test_play_sequence_self_reference_and_cycle_interception(self):
        # A=163(国民的アイドル+), B=762(脚光+), C=816(わたしだけの思い出+)
        cards_priority = {
            "play_sequence_profiles": {
                "集中": {
                    "国民的アイドル+": {"targets": ["国民的アイドル+", "脚光+"]},
                    "脚光+": {"targets": ["わたしだけの思い出+"]},
                    "わたしだけの思い出+": {"targets": ["国民的アイドル+"]},
                }
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        seqs = res["strategy"]["professions"]["集中"]["battle"]["play_sequences"]
        # 自引用与形成 3 节点环路的边均被拦截，C 无剩余目标与前后饮被过滤
        self.assertEqual(len(seqs), 2)
        self.assertEqual(seqs[0]["target_card_ids"], [762])
        self.assertEqual(seqs[1]["target_card_ids"], [816])
        self.assertTrue(_issues_by_category(res["issues"], "sequence_self_reference", level="warning"))
        self.assertTrue(_issues_by_category(res["issues"], "sequence_cycle", level="warning"))
        followups.validate_sequences_v2(seqs, catalog=self.cat)

    def test_play_sequence_two_node_cycle_and_invalid_field_fallbacks(self):
        cards_priority = {
            "play_sequence_profiles": {
                "集中": {
                    "国民的アイドル+": {
                        "targets": ["脚光+"],
                        "wait_turns": 99,
                        "wait_after_success": "yes",
                        "target_policy": "invalid_policy",
                    },
                    "脚光+": {
                        "targets": ["国民的アイドル+"],
                        "drinks": {"before": ["初星水"]},
                    },
                }
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        seqs = res["strategy"]["professions"]["集中"]["battle"]["play_sequences"]
        self.assertEqual(len(seqs), 2)
        self.assertEqual(seqs[0]["wait_turns"], 3)
        self.assertFalse(seqs[0]["wait_after_success"])
        self.assertEqual(seqs[0]["target_policy"], "normal")
        # 脚光+ 的回环目标被拦截移除，因仍有前置饮料初星水保留为单卡+前置饮编排
        self.assertEqual(seqs[1]["target_card_ids"], [])
        self.assertEqual(seqs[1]["drinks"]["before"], [1])
        self.assertTrue(_issues_by_category(res["issues"], "sequence_cycle", level="warning"))
        self.assertGreaterEqual(len(_issues_by_category(res["issues"], "invalid_value", level="warning")), 3)
        followups.validate_sequences_v2(seqs, catalog=self.cat)


class TestCustomCardSelectionAndSwapOutLinkage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()

    def test_custom_negative_id_historical_remaps_clamping_empty_and_forward_linkage(self):
        # 25=軽い足取り+ (options: [65(max 3), 68(max 3), 18(max 1)])
        # 35=ハイタッチ+ (options: [65(max 3), 29(max 1), 28(max 1)], remap (35,27)->28)
        # 47=元気な挨拶+ (options: [67(max 3), 9(max 1), 30(max 1)], remap (47,29)->30)
        # 27=愛嬌+ 空 options: {} 保留；2=アピールの基本+ 不可定制跳过
        cards_priority = {
            "swap_out_options_profiles": {
                "集中": {
                    "ハイタッチ+": {"prefer_uncustomized": True, "allow_customized": True},
                    "元気な挨拶+": {"prefer_uncustomized": True, "allow_customized": False},
                }
            }
        }
        custom_selection = {
            "version": 1,
            "sourceRevision": "test-rev",
            "cards": {},
            "profiles": {
                "集中": {
                    "25": {"-251": 2, "-252": 9, "-253": 0},
                    "35": {"27": 2, "65": 5},
                    "47": {"29": 1},
                    "27": {},
                    "29": [70],
                    "2": {"1": 1},
                }
            },
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            custom_card_selection=custom_selection,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])

        custs = {c["card_id"]: c for c in res["strategy"]["professions"]["集中"]["acquisition"]["customizations"]}
        # 25: -251->65(2), -252->68(clamped 9->3), -253->18(0 omitted)
        self.assertEqual(custs[25]["options"], {"65": 2, "68": 3})
        self.assertTrue(custs[25]["protect_from_swap_out"])
        # 35: 27->28(clamped 2->1), 65(clamped 5->3), 显式 allow_customized=True -> protect_from_swap_out=False
        self.assertEqual(custs[35]["options"], {"28": 1, "65": 3})
        self.assertFalse(custs[35]["protect_from_swap_out"])
        # 47: 29->30(1), allow_customized=False -> protect_from_swap_out=True
        self.assertEqual(custs[47]["options"], {"30": 1})
        self.assertTrue(custs[47]["protect_from_swap_out"])
        # 27 空 dict 与 29 旧数组均保留空 options: {}
        self.assertEqual(custs[27]["options"], {})
        self.assertEqual(custs[29]["options"], {})
        # 2 不可定制被跳过
        self.assertNotIn(2, custs)

        self.assertGreaterEqual(len(_issues_by_category(res["issues"], "custom_option_remap", level="info")), 5)
        self.assertGreaterEqual(len(_issues_by_category(res["issues"], "custom_count_clamped", level="warning")), 3)
        self.assertTrue(_issues_by_category(res["issues"], "legacy_custom_array", level="warning"))
        self.assertTrue(_issues_by_category(res["issues"], "non_customizable_card", level="warning"))
        self.assertTrue(_issues_by_category(res["issues"], "swap_out_protection_linkage", level="info"))

        # project_profession_view 校验：35 保持 allow_customized=True，47 保持 False
        view = strategy_v2.project_profession_view(res["strategy"]["professions"]["集中"], "集中", catalog=self.cat)
        self.assertEqual(view["acquisition"]["swap_out_options"]["ハイタッチ"], (True, True))
        self.assertEqual(view["acquisition"]["swap_out_options"]["元気な挨拶"], (True, False))

    def test_reverse_linkage_when_merging_cards_priority_only_over_existing_customizations(self):
        base = strategy_v2.blank_strategy_v2()
        base["professions"]["集中"]["acquisition"]["customizations"] = [
            {"card_id": 35, "options": {"28": 1}, "protect_from_swap_out": True},
            {"card_id": 47, "options": {"30": 1}, "protect_from_swap_out": True},
        ]
        # 仅传 cards_priority（不传 custom_card_selection）合并时，反向将 35 的 protect_from_swap_out 设为 False
        cards_priority = {
            "swap_out_options_profiles": {
                "集中": {
                    "ハイタッチ+": {"prefer_uncustomized": True, "allow_customized": True},
                }
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            custom_card_selection=None,
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        custs = {c["card_id"]: c for c in res["strategy"]["professions"]["集中"]["acquisition"]["customizations"]}
        self.assertFalse(custs[35]["protect_from_swap_out"])
        self.assertTrue(custs[47]["protect_from_swap_out"])
        self.assertTrue(_issues_by_category(res["issues"], "swap_out_protection_linkage", level="info"))

        # project_profession_view 不应把 allow_customized 反覆写回 False
        view = strategy_v2.project_profession_view(res["strategy"]["professions"]["集中"], "集中", catalog=self.cat)
        self.assertEqual(view["acquisition"]["swap_out_options"]["ハイタッチ"], (True, True))
        self.assertEqual(view["acquisition"]["swap_out_options"]["元気な挨拶"], (True, False))

    def test_merge_custom_only_respects_base_allow_customized_and_top_level_cards_warning(self):
        base = strategy_v2.blank_strategy_v2()
        base["professions"]["集中"]["acquisition"]["swap_out_options"] = {
            "35": {"prefer_uncustomized": True, "allow_customized": True},
        }
        # 仅传 custom_card_selection 合并，且同卡 35 同时带历史 ID 27 与正式 ID 28 + 顶层旧 cards 非空告警
        custom_selection = {
            "cards": {"35": {"65": 1}},
            "profiles": {
                "集中": {
                    "35": {"27": 1, "28": 1, "65": 2},
                }
            },
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=None,
            custom_card_selection=custom_selection,
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        cust = res["strategy"]["professions"]["集中"]["acquisition"]["customizations"][0]
        self.assertEqual(cust["card_id"], 35)
        self.assertEqual(cust["options"], {"28": 1, "65": 2})
        self.assertFalse(cust["protect_from_swap_out"])
        self.assertTrue(_issues_by_category(res["issues"], "deprecated_field", level="warning"))
        view = strategy_v2.project_profession_view(res["strategy"]["professions"]["集中"], "集中", catalog=self.cat)
        self.assertEqual(view["acquisition"]["swap_out_options"]["ハイタッチ"], (True, True))


class TestDrinkProfilesConversion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()

    def test_drinks_disabled_variants_keep_sync_default_omission_follow_default_and_explicit(self):
        drink_profiles = {
            "schema_version": 1,
            "default_use_timing_profiles": {
                "集中": {"mode": "remaining_turn", "turn": 5},
                "好调": {"mode": "first_turn"},
            },
            "first_battle_policy_profiles": {
                "集中": {"enabled": True, "max_uses": 2, "unconfigured_max_uses": 1},
            },
            "profiles": {
                "集中": [
                    # 纯默认（无 use_timing 且无场次/限次覆写）-> 不写 battle_rules
                    {"id": 1, "purchase_enabled": True},
                    # 无 use_timing 但带非默认开关 -> follow_default: True 且同步 default_timing (remaining_turn=5)
                    {"id": 2, "first_battle_enabled": False, "first_battle_max_uses": 1},
                    # 显式 use_timing + before_card_targets 告警
                    {
                        "id": 22,
                        "purchase_enabled": True,
                        "use_timing": {"mode": "combo_only"},
                        "before_card_targets": ["愛をこめて+"],
                    },
                    # 双战禁用 + purchase_enabled=True -> 归入 disabled 并报 disabled_drink_purchase_dropped
                    {
                        "id": 3,
                        "purchase_enabled": True,
                        "first_battle_enabled": False,
                        "second_battle_enabled": False,
                    },
                    # 旧版 disabled: True（如 f49dd82 id:19）-> 归入 disabled
                    {"id": 19, "disabled": True},
                    # 同时含 first_battle_enabled=True 与旧 disabled=True -> 以一二战开关为准（不禁用），记录 info
                    {
                        "id": 4,
                        "disabled": True,
                        "first_battle_enabled": True,
                        "second_battle_enabled": False,
                        "use_timing": {"mode": "remaining_turn", "turn": 6},
                    },
                ],
                "好调": [
                    # default_timing 为 first_turn 时 follow_default 不带 turn 字段
                    {"id": 5, "second_battle_enabled": False},
                ],
            },
        }
        res = conv.convert_legacy_strategy_data(
            drink_profiles=drink_profiles,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])

        conc_drinks = res["strategy"]["professions"]["集中"]["drinks"]
        self.assertEqual(conc_drinks["preferred_drink_ids"], [1, 2, 22, 4])
        self.assertEqual(conc_drinks["keep_drink_ids"], conc_drinks["preferred_drink_ids"])
        self.assertEqual(conc_drinks["shop_buy_drink_ids"], [1, 22])
        self.assertEqual(conc_drinks["disabled_drink_ids"], [3, 19])
        self.assertEqual(conc_drinks["default_timing"], {"mode": "remaining_turn", "turn": 5})
        self.assertEqual(conc_drinks["first_battle_policy"], {"enabled": True, "max_uses": 2, "unconfigured_max_uses": 1})

        rules_by_id = {r["drink_id"]: r for r in conc_drinks["battle_rules"]}
        # id=1 纯默认省略，禁用 id=3/19 不入 battle_rules
        self.assertEqual(set(rules_by_id), {2, 22, 4})
        self.assertTrue(rules_by_id[2]["follow_default"])
        self.assertEqual(rules_by_id[2]["trigger"], "remaining_turn")
        self.assertEqual(rules_by_id[2]["turn"], 5)
        self.assertFalse(rules_by_id[2]["first_battle_enabled"])
        self.assertEqual(rules_by_id[2]["first_battle_max_uses"], 1)

        self.assertNotIn("follow_default", rules_by_id[22])
        self.assertEqual(rules_by_id[22]["trigger"], "combo_only")

        self.assertEqual(rules_by_id[4]["trigger"], "remaining_turn")
        self.assertEqual(rules_by_id[4]["turn"], 6)
        self.assertFalse(rules_by_id[4]["second_battle_enabled"])

        # 好调 follow_default 同步 first_turn 且无 turn 键
        kt_rule = res["strategy"]["professions"]["好调"]["drinks"]["battle_rules"][0]
        self.assertTrue(kt_rule["follow_default"])
        self.assertEqual(kt_rule["trigger"], "first_turn")
        self.assertNotIn("turn", kt_rule)

        self.assertTrue(_issues_by_category(res["issues"], "disabled_drink_purchase_dropped", level="warning"))
        bct_warnings = _issues_by_category(res["issues"], "deprecated_before_card_targets", level="warning")
        self.assertEqual(len(bct_warnings), 1)
        self.assertIn("愛を込めて+", bct_warnings[0]["message"])

    def test_drinks_name_lookup_duplicate_unknown_and_invalid_timing_fallback(self):
        drink_profiles = {
            "default_use_timing_profiles": {
                "集中": {"mode": "bad_mode"},
            },
            "first_battle_policy_profiles": {
                "集中": {"enabled": "bad", "max_uses": 99, "unconfigured_max_uses": -5},
            },
            "profiles": {
                "集中": [
                    {"name": "初星水", "use_timing": {"mode": "invalid_timing"}},
                    {"id": 1, "purchase_enabled": True},
                    {"id": 99999},
                    {"id": 2, "use_timing": {"mode": "remaining_turn", "turn": 0}},
                ]
            },
        }
        res = conv.convert_legacy_strategy_data(
            drink_profiles=drink_profiles,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        drinks = res["strategy"]["professions"]["集中"]["drinks"]
        self.assertEqual(drinks["preferred_drink_ids"], [1, 2])
        self.assertEqual(drinks["default_timing"], {"mode": "remaining_turn", "turn": 4})
        self.assertEqual(drinks["first_battle_policy"], {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1})
        # 非法 use_timing 安全落盘为 never
        self.assertEqual([r["trigger"] for r in drinks["battle_rules"]], ["never", "never"])
        self.assertTrue(_issues_by_category(res["issues"], "duplicate_drink", level="info"))
        self.assertTrue(_issues_by_category(res["issues"], "unknown_drink", level="warning"))
        self.assertGreaterEqual(len(_issues_by_category(res["issues"], "invalid_value", level="warning")), 5)


class TestMergeModeSchedulePatchAndBroadcast(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()

    def test_merge_mode_cross_file_per_profession_does_not_wipe_other_sections(self):
        base = strategy_v2.blank_strategy_v2()
        base["professions"]["集中"]["battle"]["priority_card_ids"] = [816, 762]
        base["professions"]["集中"]["acquisition"]["preferred_card_ids"] = [117]
        base["professions"]["集中"]["drinks"]["preferred_drink_ids"] = [1]
        base["professions"]["集中"]["drinks"]["keep_drink_ids"] = [1]
        base["professions"]["全力"]["drinks"]["preferred_drink_ids"] = [2, 3]
        base["professions"]["全力"]["drinks"]["keep_drink_ids"] = [2, 3]

        # cards_priority 仅含 全力（集中为空）；drink_profiles 仅含 集中（全力为空）
        cards_priority = {
            "priority_profiles": {
                "集中": [],
                "全力": [{"key": "存在感+", "priority": 0}],
            }
        }
        drink_profiles = {
            "profiles": {
                "集中": [{"id": 22, "purchase_enabled": True}],
                "全力": [],
            }
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            drink_profiles=drink_profiles,
            schedule_overrides_by_profession={"集中": {"teacher_event": True}},
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        conc = res["strategy"]["professions"]["集中"]
        fp = res["strategy"]["professions"]["全力"]

        # 集中保留原 battle/acquisition，仅更新 drinks 与 schedule
        self.assertEqual(conc["battle"]["priority_card_ids"], [816, 762])
        self.assertEqual(conc["acquisition"]["preferred_card_ids"], [117])
        self.assertEqual(conc["drinks"]["preferred_drink_ids"], [22])
        self.assertTrue(conc["schedule"]["teacher_event"])

        # 全力保留原 drinks，仅更新 battle
        self.assertEqual(fp["battle"]["priority_card_ids"], [117])
        self.assertEqual(fp["drinks"]["preferred_drink_ids"], [2, 3])
        self.assertEqual(fp["drinks"]["keep_drink_ids"], [2, 3])

    def test_merge_cards_plus_schedule_only_for_other_profession_and_deprecated_top_keys(self):
        base = strategy_v2.blank_strategy_v2()
        base["professions"]["集中"]["battle"]["priority_card_ids"] = [816, 762]
        base["professions"]["集中"]["acquisition"]["preferred_card_ids"] = [117]
        base["professions"]["集中"]["drinks"]["preferred_drink_ids"] = [22]
        base["professions"]["集中"]["drinks"]["keep_drink_ids"] = [22]

        # cards_priority 仅配 全力，集中仅走 schedule_overrides -> 集中原 battle/acquisition/drinks 不得被清空
        cards_priority = {
            "fallback": "random_mode",
            "default_no_drink": True,
            "combo": {},
            "skip_limit": 2,
            "use_turn_limit_profiles": {},
            "full_power_state_use_profiles": {},
            "priority_profiles": {
                "全力": [{"key": "存在感+", "priority": 0}],
                "未知职业": [{"key": "脚光+", "priority": 0}],
            },
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            schedule_overrides_by_profession={"集中": {"teacher_event": True}},
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        conc = res["strategy"]["professions"]["集中"]
        self.assertEqual(conc["battle"]["priority_card_ids"], [816, 762])
        self.assertEqual(conc["acquisition"]["preferred_card_ids"], [117])
        self.assertEqual(conc["drinks"]["preferred_drink_ids"], [22])
        self.assertTrue(conc["schedule"]["teacher_event"])
        self.assertGreaterEqual(len(_issues_by_category(res["issues"], "deprecated_field", level="warning")), 6)
        self.assertTrue(_issues_by_category(res["issues"], "unknown_profession", level="warning"))

    def test_schedule_patch_tolerates_single_bad_fields_without_breaking_validation(self):
        base = strategy_v2.blank_strategy_v2()
        bad_and_good_patch = {
            "lesson1_attr": "Da",
            "lesson2_attr": "INVALID_ATTR",
            "lesson1_category": "集中",
            "lesson2_category": "INVALID_CAT",
            "sp_priority": ["Da", "Da", "Vi"],
            "rest_days": [3, 3],
            "day3_action": "supply",
            "day6_action": "bad_action",
            "teacher_event": True,
            "lesson_redraw": "not_bool",
            "second_swap_mode": "bad_mode",
            "exam1_retry_threshold": -5,
            "exam2_fail_policy": "bad_policy",
            "recall_swap_mode": "bad_recall",
            "use_items": {"note": True, "support_point": "bad"},
            "custom_shop": {
                "interval_heal": True,
                "heal_reserve": 120,
                "drink_reserve": -10,
                "enabled": "bad_bool",
                "unknown_shop_key": True,
            },
            "unknown_top_key": 42,
        }
        res = conv.convert_legacy_strategy_data(
            schedule_overrides_by_profession={"集中": bad_and_good_patch},
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        # 绝不抛 ValueError，且整包通过 validate_strategy_v2
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        sched = res["strategy"]["professions"]["集中"]["schedule"]
        # 合法字段生效
        self.assertEqual(sched["lesson1_attr"], "Da")
        self.assertEqual(sched["lesson1_category"], "集中")
        self.assertEqual(sched["day3_action"], "supply")
        self.assertTrue(sched["teacher_event"])
        self.assertTrue(sched["use_items"]["note"])
        self.assertTrue(sched["custom_shop"]["interval_heal"])
        self.assertEqual(sched["custom_shop"]["heal_reserve"], 120)
        # 因 rest_days 非法被忽略且有效写入了 day3_action="supply"，rest_days 自动联动同步为 [6]
        self.assertEqual(sched["rest_days"], [6])
        # 非法字段保留原值
        self.assertEqual(sched["lesson2_attr"], "Vo")
        self.assertEqual(sched["sp_priority"], ["Da", "Vo", "Vi"])
        self.assertEqual(sched["day6_action"], "rest")
        self.assertEqual(sched["custom_shop"]["drink_reserve"], 0)
        self.assertTrue(sched["custom_shop"]["enabled"])
        self.assertGreaterEqual(len(_issues_by_category(res["issues"], "invalid_value", level="warning")), 10)
        self.assertGreaterEqual(len(_issues_by_category(res["issues"], "deprecated_field", level="warning")), 2)

    def test_apply_schedule_to_all_configured_single_vs_multiple_sources(self):
        cards_priority = {
            "priority_profiles": {
                "集中": [{"key": "脚光+", "priority": 0}],
                "全力": [{"key": "存在感+", "priority": 0}],
                "好调": [{"key": "わたしだけの思い出+", "priority": 0}],
            }
        }
        # 单来源广播至所有已转换职业
        res_single = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            schedule_overrides_by_profession={"集中": {"teacher_event": True, "lesson1_attr": "Vi"}},
            apply_schedule_to_all_configured=True,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        for prof in ("集中", "全力", "好调"):
            self.assertTrue(res_single["strategy"]["professions"][prof]["schedule"]["teacher_event"])
            self.assertEqual(res_single["strategy"]["professions"][prof]["schedule"]["lesson1_attr"], "Vi")
        # 未转换职业不受广播影响
        self.assertFalse(res_single["strategy"]["professions"]["元気"]["schedule"]["teacher_event"])
        self.assertTrue(_issues_by_category(res_single["issues"], "schedule_broadcast", level="info"))

        # 多来源各自应用，不跨职业广播
        res_multi = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            schedule_overrides_by_profession={
                "集中": {"lesson1_attr": "Da"},
                "全力": {"lesson1_attr": "Vi"},
            },
            apply_schedule_to_all_configured=True,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(res_multi["strategy"]["professions"]["集中"]["schedule"]["lesson1_attr"], "Da")
        self.assertEqual(res_multi["strategy"]["professions"]["全力"]["schedule"]["lesson1_attr"], "Vi")
        self.assertEqual(res_multi["strategy"]["professions"]["好调"]["schedule"]["lesson1_attr"], "Vo")
        self.assertTrue(_issues_by_category(res_multi["issues"], "schedule_broadcast", level="info"))


class TestLegacyShareRoundTripAndF49dd82FullConversion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()

    def test_detect_legacy_share_payload_positive_negative_and_misplaced_warning(self):
        self.assertTrue(conv.detect_legacy_share_payload({"format": "MaaGakumasu-HIF-priority", "priority": []}))
        self.assertTrue(conv.detect_legacy_share_payload({"profession": "集中", "priority": []}))
        self.assertTrue(conv.detect_legacy_share_payload({"priority": [], "unknown_priority": 11}))

        self.assertFalse(conv.detect_legacy_share_payload({}))
        self.assertFalse(conv.detect_legacy_share_payload(["not", "dict"]))
        self.assertFalse(conv.detect_legacy_share_payload({"format": strategy_v2.SHARE_FORMAT, "priority": []}))
        self.assertFalse(conv.detect_legacy_share_payload(strategy_v2.blank_strategy_v2()))
        self.assertFalse(conv.detect_legacy_share_payload({"priority_profiles": {"集中": []}, "priority": []}))
        self.assertFalse(conv.detect_legacy_share_payload({"profiles": {"集中": []}, "drinks": []}))

        # 误将旧分享 JSON 传给 convert_legacy_strategy_data 时告警而不崩
        misplaced = {"format": "MaaGakumasu-HIF-priority", "profession": "集中", "priority": [{"key": "脚光+", "priority": 0}]}
        res = conv.convert_legacy_strategy_data(cards_priority=misplaced, merge_mode="overwrite", catalog=self.cat)
        self.assertTrue(_issues_by_category(res["issues"], "legacy_share_misplaced", level="warning"))

    def test_convert_legacy_share_to_v2_and_import_share_package_roundtrip(self):
        legacy_share = {
            "format": "MaaGakumasu-HIF-priority",
            "version": 1,
            "profession": "全力",
            "priority": [
                {"key": "愛をこめて+", "priority": 0},
                {"key": "脚光+", "priority": 1},
            ],
            "unknown_priority": 9.5,
            "unconfigured_card_preference": {"mode": "mental", "prefer_upgraded": True},
            "no_extra_turn": ["脚光+"],
            "hold_priority": {"cards": ["愛をこめて+"], "ordered": True},
            "conditional_priorities": {
                "脚光+": {"priority": 0, "mode": "all", "full_power_lt": 8, "pointer_states": ["全力"]},
            },
            "use_conditions": {
                "愛をこめて+": [{"state": "強気", "remaining_turns_lte": 4}],
            },
            "play_sequences": {
                "国民的アイドル+": {
                    "targets": ["脚光+"],
                    "wait_turns": 3,
                    "wait_after_success": False,
                    "target_policy": "reserve_first",
                    "drinks": {"waiting": ["初星黒酢"]},
                }
            },
            "acquisition": [{"name": "静かな意志+"}],
            "swap_out": ["思考の基本+"],
            "swap_out_options": {"ハイタッチ+": {"prefer_uncustomized": True, "allow_customized": True}},
            "customizations": {"35": {"27": 1, "65": 2}},
            "drinks": {
                "entries": [
                    {"id": 22, "purchase_enabled": True, "use_timing": {"mode": "combo_only"}},
                    {"id": 19, "disabled": True},
                ],
                "default_use_timing": {"mode": "remaining_turn", "turn": 3},
                "first_battle_policy": {"enabled": True, "max_uses": 2, "unconfigured_max_uses": -1},
            },
            "recognition": ["脚光+"],
            "unknown_extra_share_key": True,
        }
        converted = conv.convert_legacy_share_to_v2(legacy_share, profession="全力", catalog=self.cat)
        share_pkg = converted["share"]
        self.assertEqual(share_pkg["format"], strategy_v2.SHARE_FORMAT)
        self.assertEqual(share_pkg["profession"], "全力")
        self.assertEqual(share_pkg["modules"], ["battle", "sequences", "acquisition", "drinks"])
        self.assertEqual(strategy_v2.validate_share_package(share_pkg, expected_profession="全力", catalog=self.cat), [])
        self.assertTrue(_issues_by_category(converted["issues"], "deprecated_field", level="info"))
        self.assertTrue(_issues_by_category(converted["issues"], "deprecated_field", level="warning"))

        # 通过 strategy_v2.import_share_package 完整往返导入并投影校验
        imported = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(),
            share_pkg,
            target_profession="全力",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(imported, catalog=self.cat), [])
        view = strategy_v2.project_profession_view(imported["professions"]["全力"], "全力", catalog=self.cat)
        self.assertEqual(view["battle"]["priority_card_names"], ["愛を込めて+", "脚光+"])
        self.assertEqual(view["battle"]["hold_priority_names"], ["愛を込めて+"])
        self.assertTrue(view["battle"]["hold_priority_ordered"])
        self.assertEqual(view["battle"]["followup_rules"]["国民的アイドル+"]["targets"], ["脚光+"])
        self.assertEqual(view["acquisition"]["swap_out_options"]["ハイタッチ"], (True, True))
        self.assertEqual(view["drinks"]["preferred_drink_ids"], [22])
        self.assertEqual(view["drinks"]["disabled_drink_ids"], [19])

        # 异常入参校验
        with self.assertRaises(ValueError):
            conv.convert_legacy_share_to_v2(share_pkg, profession="全力", catalog=self.cat)
        with self.assertRaises(ValueError):
            conv.convert_legacy_share_to_v2(legacy_share, profession="未知职业", catalog=self.cat)

    def test_legacy_share_battle_only_mismatched_profession_list_drinks_and_empty_hold_ordered(self):
        # 仅含战斗模块 + 职业标注不一致告警
        battle_only_share = {
            "format": "MaaGakumasu-HIF-priority",
            "profession": "好调",
            "priority": [{"key": "脚光+", "priority": 0}],
        }
        res_battle = conv.convert_legacy_share_to_v2(battle_only_share, profession="集中", catalog=self.cat)
        self.assertEqual(res_battle["share"]["modules"], ["battle", "sequences"])
        self.assertTrue(_issues_by_category(res_battle["issues"], "share_profession_mismatch", level="warning"))

        # 空卡表全力分享显式携带 hold_priority.ordered=False 仍忠实保留，且支持 list 形式 drinks
        anomaly_share = {
            "format": "MaaGakumasu-HIF-priority",
            "profession": "全力",
            "hold_priority": {"cards": [], "ordered": False},
            "drinks": [{"id": 1, "purchase_enabled": True}],
        }
        res_anom = conv.convert_legacy_share_to_v2(anomaly_share, profession="全力", catalog=self.cat)
        self.assertEqual(res_anom["share"]["modules"], ["battle", "sequences", "drinks"])
        self.assertFalse(res_anom["share"]["data"]["battle"]["hold_priority_ordered"])
        self.assertEqual(res_anom["share"]["data"]["drinks"]["preferred_drink_ids"], [1])

    def test_f49dd82_style_three_file_full_conversion_validates_and_projects(self):
        # 构造贴近 f49dd82 真实结构的 3 份旧策略文件（集中 + 全力双职业）
        cards_priority = {
            "fallback": "suggestion",
            "match_threshold": 0.7,
            "unknown_priority_profiles": {"集中": 13.0, "全力": 8.0},
            "priority_profiles": {
                "好调": [],
                "集中": [
                    {"key": "わたしだけの思い出+", "template": "hif/cards/a.png", "priority": 0, "name": "わたし"},
                    {"key": "脚光+", "template": "hif/cards/b.png", "priority": 1, "name": "脚光"},
                    {"key": "あなたがくれた夢+", "template": "hif/cards/c.png", "priority": 2, "name": "あなた"},
                    {"key": "存在感+", "template": "hif/cards/d.png", "priority": 3, "name": "存在感"},
                ],
                "好印象": [],
                "元気": [],
                "全力": [
                    {"key": "愛をこめて+", "priority": 0},
                    {"key": "月明りに包まれて+", "priority": 1},
                ],
                "強気": [],
            },
            "recognition_profiles": {"集中": ["脚光+"]},
            "use_condition_profiles": {
                "集中": {},
                "全力": {"愛をこめて+": [{"state": "全力"}]},
            },
            "conditional_priority_profiles": {
                "集中": {},
                "全力": {"月明りに包まれて+": {"priority": 0, "mode": "any", "remaining_turns_lte": 3, "full_power_lt": 6}},
            },
            "hold_priority_profiles": {
                "全力": {"cards": ["愛をこめて+"], "ordered": False},
            },
            "swap_out_priority_profiles": {"集中": ["思考の基本+"], "全力": []},
            "preferred_acquisition_profiles": {"集中": [{"name": "静かな意志+"}], "全力": []},
            "play_sequence_profiles": {
                "集中": {
                    "国民的アイドル+": {
                        "targets": ["脚光+"],
                        "wait_turns": 3,
                        "wait_after_success": False,
                        "target_policy": "reserve_first",
                        "drinks": {
                            "before": [],
                            "after": [],
                            "waiting": ["初星黒酢"],
                            "targets": {"脚光+": {"before": [], "after": []}},
                        },
                    }
                },
                "全力": {},
            },
            "no_extra_turn_profiles": {"集中": [], "全力": ["月明りに包まれて+"]},
        }
        drink_profiles = {
            "schema_version": 1,
            "default_use_timing_profiles": {
                "集中": {"mode": "remaining_turn", "turn": 4},
                "全力": {"mode": "remaining_turn", "turn": 3},
            },
            "profiles": {
                "好调": [],
                "集中": [
                    {"id": 22, "purchase_enabled": True, "use_timing": {"mode": "combo_only"}},
                    {"id": 12, "purchase_enabled": True, "use_timing": {"mode": "remaining_turn", "turn": 4}},
                    {"id": 14, "purchase_enabled": True, "use_timing": {"mode": "remaining_turn", "turn": 6}},
                    {"id": 3, "use_timing": {"mode": "first_turn"}},
                    {"id": 19, "disabled": True},
                ],
                "全力": [
                    {"id": 1, "purchase_enabled": True},
                    {"id": 19, "disabled": True},
                ],
            },
        }
        custom_selection = {
            "sourceRevision": "9ff4610011feb395e363d86d7c961e4da68b6deb",
            "cards": {},
            "profiles": {
                "集中": {"35": {"27": 1, "65": 2}},
                "全力": {"47": {"29": 1}},
            },
        }
        res = conv.convert_legacy_strategy_data(
            cards_priority=cards_priority,
            drink_profiles=drink_profiles,
            custom_card_selection=custom_selection,
            schedule_overrides_by_profession={"集中": {"lesson1_attr": "Da", "day3_action": "supply", "day6_action": "rest", "rest_days": [6]}},
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        self.assertEqual(res["converted_professions"], ["集中", "全力"])

        # 逐职业投影与编排校验
        conc_view = strategy_v2.project_profession_view(res["strategy"]["professions"]["集中"], "集中", catalog=self.cat)
        self.assertEqual(
            conc_view["battle"]["priority_card_names"],
            ["わたしだけの思い出+", "脚光+", "あなたがくれた夢+", "存在感+"],
        )
        self.assertEqual(conc_view["battle"]["followup_rules"]["国民的アイドル+"]["drinks"]["waiting"], ["初星黒酢"])
        self.assertEqual(conc_view["drinks"]["preferred_drink_ids"], [22, 12, 14, 3])
        self.assertEqual(conc_view["drinks"]["keep_drink_ids"], [22, 12, 14, 3])
        self.assertEqual(conc_view["drinks"]["shop_buy_drink_ids"], [22, 12, 14])
        self.assertEqual(conc_view["drinks"]["disabled_drink_ids"], [19])
        self.assertEqual(conc_view["schedule"]["rest_days"], [6])
        self.assertEqual(conc_view["schedule"]["day3_action"], "supply")
        followups.validate_sequences_v2(res["strategy"]["professions"]["集中"]["battle"]["play_sequences"], catalog=self.cat)

        fp_view = strategy_v2.project_profession_view(res["strategy"]["professions"]["全力"], "全力", catalog=self.cat)
        self.assertEqual(fp_view["battle"]["priority_card_names"], ["愛を込めて+", "月明かりに包まれて+"])
        self.assertEqual(fp_view["battle"]["hold_priority_names"], ["愛を込めて+"])
        self.assertFalse(fp_view["battle"]["hold_priority_ordered"])
        self.assertEqual(fp_view["drinks"]["preferred_drink_ids"], [1])
        self.assertEqual(fp_view["drinks"]["disabled_drink_ids"], [19])

        # JSON 序列化往返依然通过校验
        roundtrip = json.loads(json.dumps(res["strategy"], ensure_ascii=False))
        self.assertEqual(strategy_v2.validate_strategy_v2(roundtrip, catalog=self.cat), [])

        # recognition_profiles 提示不再硬编码过时卡数 489
        rec_issues = [it for it in res["issues"] if it["path"] == "cards_priority.recognition_profiles"]
        self.assertEqual(len(rec_issues), 1)
        self.assertNotIn("489", rec_issues[0]["message"])
        self.assertIn("全目录卡牌直识", rec_issues[0]["message"])

    def test_merge_preserves_auto_clear_trouble_false_when_not_writing_cards(self):
        base = strategy_v2.blank_strategy_v2()
        base["professions"]["集中"]["acquisition"]["auto_clear_trouble"] = False
        base["professions"]["好调"]["acquisition"]["auto_clear_trouble"] = False

        # merge 仅迁饮料/日程（write_cards=False）时不覆写既有 auto_clear_trouble=False
        res_merge = conv.convert_legacy_strategy_data(
            drink_profiles={"profiles": {"集中": [{"id": 1, "purchase_enabled": True}]}},
            schedule_overrides_by_profession={"好调": {"teacher_event": True}},
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res_merge["strategy"], catalog=self.cat), [])
        self.assertFalse(res_merge["strategy"]["professions"]["集中"]["acquisition"]["auto_clear_trouble"])
        self.assertFalse(res_merge["strategy"]["professions"]["好调"]["acquisition"]["auto_clear_trouble"])

        # merge 写入 cards_priority（write_cards=True）或 overwrite 模式时设为 True
        res_cards = conv.convert_legacy_strategy_data(
            cards_priority={"priority_profiles": {"集中": [{"key": "脚光+", "priority": 0}]}},
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertTrue(res_cards["strategy"]["professions"]["集中"]["acquisition"]["auto_clear_trouble"])
        self.assertFalse(res_cards["strategy"]["professions"]["好调"]["acquisition"]["auto_clear_trouble"])

        res_over = conv.convert_legacy_strategy_data(
            drink_profiles={"profiles": {"集中": [{"id": 1, "purchase_enabled": True}]}},
            base_strategy=base,
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertTrue(res_over["strategy"]["professions"]["集中"]["acquisition"]["auto_clear_trouble"])

    def test_schedule_patch_supports_revert_random_flags_and_omits_false(self):
        base = strategy_v2.blank_strategy_v2()
        base["professions"]["集中"]["schedule"]["revert_random_upgrade"] = True
        base["professions"]["集中"]["schedule"]["revert_random_change"] = True

        # False 省略归一化（同时能把既有 True 关掉），True 保留，非布尔告警保留原值
        res = conv.convert_legacy_strategy_data(
            schedule_overrides_by_profession={
                "集中": {
                    "revert_random_upgrade": False,
                    "revert_random_change": "invalid_bool",
                },
                "好调": {
                    "revert_random_upgrade": True,
                    "revert_random_change": False,
                },
            },
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(res["strategy"], catalog=self.cat), [])
        conc_sched = res["strategy"]["professions"]["集中"]["schedule"]
        kt_sched = res["strategy"]["professions"]["好调"]["schedule"]
        self.assertNotIn("revert_random_upgrade", conc_sched)
        self.assertIs(conc_sched["revert_random_change"], True)
        self.assertIs(kt_sched["revert_random_upgrade"], True)
        self.assertNotIn("revert_random_change", kt_sched)
        self.assertEqual(_issues_by_category(res["issues"], "deprecated_field"), [])
        invalid_issues = _issues_by_category(res["issues"], "invalid_value", level="warning")
        self.assertTrue(any("revert_random_change" in it["path"] for it in invalid_issues))

    def test_sequence_waiting_messages_use_updated_terminology(self):
        res = conv.convert_legacy_strategy_data(
            cards_priority={
                "followup_profiles": {
                    "集中": {
                        "国民的アイドル+": {"targets": ["脚光+"], "use_black_vinegar": True},
                    }
                },
                "play_sequence_profiles": {
                    "好调": {
                        "存在感+": {"targets": [], "drinks": {"before": ["初星水"], "waiting": ["初星黒酢"]}},
                    }
                },
            },
            merge_mode="overwrite",
            catalog=self.cat,
        )
        msgs = [it["message"] for it in res["issues"]]
        self.assertTrue(any("缺后续卡用饮" in m for m in msgs))
        self.assertFalse(any("等待用饮" in m for m in msgs))


if __name__ == "__main__":
    unittest.main()
