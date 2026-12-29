"""旧版 HIF 实例选项提取、多层级抢救与幂等适配单元测试矩阵。"""
import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import (
    legacy_instance_converter as inst_conv,
    legacy_strategy_converter as strat_conv,
    strategy_v2,
)


def _issues_by_category(issues, category, *, level=None):
    return [
        item
        for item in issues
        if item["category"] == category and (level is None or item["level"] == level)
    ]


def _make_hif_task(options, *, name="HIF培育", default_check=True, extra=None):
    task = {
        "name": name,
        "label": "$HIF培育" if name == "HIF培育" else "$HIF本战",
        "entry": "ProduceHIF",
        "default_check": default_check,
        "resource": ["官服", "DMM"],
        "doc": ["$HIF培育说明"] if name == "HIF培育" else ["$HIF本战说明"],
        "option": list(options),
    }
    if extra:
        task.update(extra)
    return task


def _make_instance(options, *, task_name="HIF培育", extra_tasks=None, extra_top=None):
    tasks = [_make_hif_task(options, name=task_name)]
    if extra_tasks:
        tasks.extend(extra_tasks)
    payload = {
        "InstanceName": "一键培育",
        "CurrentControllerName": "模拟器",
        "Resource": "官服",
        "CurrentTasks": [f"{task_name}<|||>ProduceHIF"],
        "TaskItems": tasks,
        "ResourceOptionItems": {"官服": []},
    }
    if extra_top:
        payload.update(extra_top)
    return payload


class TestLegacyOptionExtractionAll20AndEdgeCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = strategy_v2.load_catalog()

    def test_all_20_legacy_options_parsed_including_inverted_keep_drink_switch(self):
        # 完整覆盖 20 项旧选项：全部通过旧版 index 解析，重点核对唯一反转开关 HIF.所持上限页按优先级保留 (0=No, 1=Yes)
        options_set_a = [
            {"name": "HIF.角色职业", "index": 4},  # 全力
            {"name": "HIF.老师活动", "index": 0},  # Yes -> True
            {"name": "HIF.第1次授业属性", "index": 1},  # Da
            {"name": "HIF.第1次授业卡类别", "index": 1},  # 集中/干劲/全力 -> 集中
            {"name": "HIF.第2次授业属性", "index": 2},  # Vi
            {"name": "HIF.第2次授业卡类别", "index": 2},  # 不限 -> 不限
            {"name": "HIF.SP第一优先级", "index": 2},  # Vi
            {"name": "HIF.SP第二优先级", "index": 0},  # Vo -> ["Vi", "Vo", "Da"]
            {"name": "HIF.第3天行动", "index": 1},  # supply
            {"name": "HIF.第6天行动", "index": 1},  # consult -> rest_days=[]
            {"name": "HIF.第二次授业：优先换出首次换入卡", "index": 0},  # Yes
            {"name": "HIF.第二次授业：相谈删除本次换入卡", "index": 1},  # No -> prefer_first_out
            {"name": "HIF.授业再抽选", "index": 0},  # Yes -> True
            {"name": "HIF.支给再抽选", "index": 0},  # Yes -> True
            {"name": "HIF.所持上限页按优先级保留", "index": 1},  # ⚠️ 1=Yes -> True
            {"name": "HIF.相谈购买饮料", "index": 0},  # 0=Yes -> True
            {"name": "HIF.自定义卡后购买饮料", "index": 0},  # 0=Yes -> True
            {"name": "HIF.HIF中场休息回血", "index": 0},  # 0=Yes -> True
            {"name": "HIF.HIF技能卡定制", "index": 1},  # 1=No -> False
            {"name": "HIF.HIF Debug", "index": 0},  # 0=Yes -> enable_save_draw=True
        ]
        res_a = inst_conv.extract_legacy_hif_options_from_instance(_make_instance(options_set_a), source_label="a.json")
        self.assertTrue(res_a["found_hif_task"])
        self.assertTrue(res_a["has_legacy_schedule_options"])
        self.assertEqual(res_a["profession"], "全力")
        self.assertTrue(res_a["enable_save_draw"])
        self.assertEqual(len(res_a["extracted_option_names"]), 19)  # 18 项日程选项 + HIF Debug

        patch = res_a["schedule_patch"]
        self.assertTrue(patch["teacher_event"])
        self.assertEqual(patch["lesson1_attr"], "Da")
        self.assertEqual(patch["lesson1_category"], "集中")
        self.assertEqual(patch["lesson2_attr"], "Vi")
        self.assertEqual(patch["lesson2_category"], "不限")
        self.assertEqual(patch["sp_priority"], ["Vi", "Vo", "Da"])
        self.assertEqual(patch["day3_action"], "supply")
        self.assertEqual(patch["day6_action"], "consult")
        self.assertEqual(patch["rest_days"], [])
        self.assertEqual(patch["second_swap_mode"], "prefer_first_out")
        self.assertTrue(patch["lesson_redraw"])
        self.assertTrue(patch["supply_redraw"])
        self.assertEqual(
            patch["custom_shop"],
            {
                "keep_drink_by_priority": True,
                "consult_buy_drink": True,
                "custom_end_buy_drink": True,
                "interval_heal": True,
                "enabled": False,
            },
        )
        self.assertTrue(_issues_by_category(res_a["issues"], "legacy_debug_option", level="info"))

        # 反向核验：HIF.所持上限页按优先级保留 index=0 -> False（而其余 11 个 switch index=0 均为 True）
        options_inverted_zero = [
            {"name": "HIF.所持上限页按优先级保留", "index": 0},
            {"name": "HIF.相谈购买饮料", "index": 0},
            {"name": "HIF.授业再抽选", "index": 1},
            {"name": "HIF.HIF技能卡定制", "index": 0},
            {"name": "HIF.HIF Debug", "index": 1},
        ]
        res_b = inst_conv.extract_legacy_hif_options_from_instance(_make_instance(options_inverted_zero), source_label="b.json")
        self.assertFalse(res_b["schedule_patch"]["custom_shop"]["keep_drink_by_priority"])
        self.assertTrue(res_b["schedule_patch"]["custom_shop"]["consult_buy_drink"])
        self.assertTrue(res_b["schedule_patch"]["custom_shop"]["enabled"])
        self.assertFalse(res_b["schedule_patch"]["lesson_redraw"])
        self.assertFalse(res_b["enable_save_draw"])

        # 与 strategy_v2 联合验证完全合法
        conv_res = strat_conv.convert_legacy_strategy_data(
            schedule_overrides_by_profession={res_a["profession"]: res_a["schedule_patch"]},
            merge_mode="overwrite",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(conv_res["strategy"], catalog=self.cat), [])

    def test_selected_case_precedence_index_fallback_and_bool_index_rejection(self):
        options = [
            # selected_case 优先于冲突的 index
            {"name": "HIF.老师活动", "selected_case": "No", "index": 0},
            {"name": "HIF.所持上限页按优先级保留", "selected_case": "Yes", "index": 0},
            # selected_case 非法 -> warning 并回退合法 index
            {"name": "HIF.第1次授业属性", "selected_case": "INVALID", "index": 2},
            # 空白 selected_case -> 回退 index
            {"name": "HIF.第2次授业属性", "selected_case": "  ", "index": 1},
            # 布尔型非法 index（True/False 在 Python 中 isinstance(..., int) 为 True，必须拦截并回退默认）
            {"name": "HIF.相谈购买饮料", "index": True},
            {"name": "HIF.HIF技能卡定制", "index": False},
            # 越界整数 index -> warning 并回退默认 (Yes -> True)
            {"name": "HIF.授业再抽选", "index": 99},
            # 简写别名 selected_case 支持
            {"name": "HIF.第1次授业卡类别", "selected_case": "好调"},
            {"name": "HIF.第2次授业卡类别", "selected_case": "集中"},
        ]
        res = inst_conv.extract_legacy_hif_options_from_instance(_make_instance(options), source_label="edge.json")
        patch = res["schedule_patch"]
        self.assertFalse(patch["teacher_event"])
        self.assertTrue(patch["custom_shop"]["keep_drink_by_priority"])
        self.assertEqual(patch["lesson1_attr"], "Vi")
        self.assertEqual(patch["lesson2_attr"], "Da")
        # 布尔 index 均被拦截并回退各自默认（相谈购买饮料默认 No->False，技能卡定制默认 Yes->True）
        self.assertFalse(patch["custom_shop"]["consult_buy_drink"])
        self.assertTrue(patch["custom_shop"]["enabled"])
        self.assertTrue(patch["lesson_redraw"])
        self.assertEqual(patch["lesson1_category"], "好调")
        self.assertEqual(patch["lesson2_category"], "集中")
        self.assertEqual(len(_issues_by_category(res["issues"], "invalid_option_value", level="warning")), 4)

    def test_sp_conflict_second_swap_conflict_missing_redraw_and_retired_combo_wait(self):
        options = [
            {"name": "HIF.SP第一优先级", "selected_case": "Da"},
            {"name": "HIF.SP第二优先级", "selected_case": "Da"},
            {"name": "HIF.第二次授业：优先换出首次换入卡", "selected_case": "Yes"},
            {"name": "HIF.第二次授业：相谈删除本次换入卡", "selected_case": "Yes"},
            {"name": "HIF.国民脚光等待回合", "data": {"combo_wait_turns": "5"}},
            # 刻意不提供 HIF.授业再抽选（模拟早于 v261105.2 旧实例）
        ]
        res = inst_conv.extract_legacy_hif_options_from_instance(_make_instance(options), source_label="legacy.json")
        patch = res["schedule_patch"]
        self.assertEqual(patch["sp_priority"], ["Da", "Vo", "Vi"])
        self.assertEqual(patch["second_swap_mode"], "consult_delete")
        self.assertNotIn("lesson_redraw", patch)

        self.assertEqual(len(_issues_by_category(res["issues"], "sp_priority_conflict", level="warning")), 1)
        self.assertEqual(len(_issues_by_category(res["issues"], "second_swap_mode_conflict", level="warning")), 1)
        self.assertEqual(len(_issues_by_category(res["issues"], "missing_lesson_redraw", level="info")), 1)
        combo_warns = _issues_by_category(res["issues"], "retired_combo_wait_option", level="warning")
        self.assertEqual(len(combo_warns), 1)
        self.assertIn("5", combo_warns[0]["message"])

        # 同属性 SP 冲突（Vi/Vi）按 ["Da", "Vo", "Vi"] 补齐 -> ["Vi", "Da", "Vo"]
        res_vi = inst_conv.extract_legacy_hif_options_from_instance(
            _make_instance([
                {"name": "HIF.SP第一优先级", "selected_case": "Vi"},
                {"name": "HIF.SP第二优先级", "selected_case": "Vi"},
            ])
        )
        self.assertEqual(res_vi["schedule_patch"]["sp_priority"], ["Vi", "Da", "Vo"])

        # 单项 SP 碰撞默认值（仅第一=Vo 与默认第二=Vo 撞车）-> sp_priority_fallback info
        res_single_sp = inst_conv.extract_legacy_hif_options_from_instance(
            _make_instance([{"name": "HIF.SP第一优先级", "selected_case": "Vo"}])
        )
        self.assertEqual(res_single_sp["schedule_patch"]["sp_priority"], ["Vo", "Da", "Vi"])
        self.assertTrue(_issues_by_category(res_single_sp["issues"], "sp_priority_fallback", level="info"))

    def test_single_day3_or_day6_writes_full_triplet_and_merges_without_contradiction(self):
        # 仅含第 3 天行动=supply -> 同步写入 day3_action="supply", day6_action="rest", rest_days=[6]
        res_d3 = inst_conv.extract_legacy_hif_options_from_instance(
            _make_instance([{"name": "HIF.第3天行动", "selected_case": "supply"}])
        )
        self.assertEqual(res_d3["schedule_patch"]["day3_action"], "supply")
        self.assertEqual(res_d3["schedule_patch"]["day6_action"], "rest")
        self.assertEqual(res_d3["schedule_patch"]["rest_days"], [6])

        # 与原有 day6_action="consult" / rest_days=[3] 的 base_strategy 合并后零矛盾
        base = strategy_v2.blank_strategy_v2()
        base["professions"]["集中"]["schedule"]["day6_action"] = "consult"
        base["professions"]["集中"]["schedule"]["rest_days"] = [3]
        merged = strat_conv.convert_legacy_strategy_data(
            schedule_overrides_by_profession={"集中": res_d3["schedule_patch"]},
            base_strategy=base,
            merge_mode="merge",
            catalog=self.cat,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(merged["strategy"], catalog=self.cat), [])
        sched = merged["strategy"]["professions"]["集中"]["schedule"]
        self.assertEqual(sched["day3_action"], "supply")
        self.assertEqual(sched["day6_action"], "rest")
        self.assertEqual(sched["rest_days"], [6])

        # 仅含第 6 天行动=consult -> 同步写入 day3_action="rest", day6_action="consult", rest_days=[3]
        res_d6 = inst_conv.extract_legacy_hif_options_from_instance(
            _make_instance([{"name": "HIF.第6天行动", "selected_case": "consult"}])
        )
        self.assertEqual(res_d6["schedule_patch"]["day3_action"], "rest")
        self.assertEqual(res_d6["schedule_patch"]["day6_action"], "consult")
        self.assertEqual(res_d6["schedule_patch"]["rest_days"], [3])

    def test_all_6_professions_category_zero_second_swap_modes_nulls_and_multi_hif_tasks(self):
        # 6 职业索引 0..5 全映射 + 第 1 类别 0="好调/好印象/強気" -> "好调"
        for idx, expected_prof in enumerate(strategy_v2.PROFESSIONS):
            res_p = inst_conv.extract_legacy_hif_options_from_instance(
                _make_instance([
                    {"name": "HIF.角色职业", "index": idx},
                    {"name": "HIF.第1次授业卡类别", "index": 0},
                ])
            )
            self.assertEqual(res_p["profession"], expected_prof)
            self.assertEqual(res_p["schedule_patch"]["lesson1_category"], "好调")

        # second_swap_mode 全部 4 种组合（No/No, Yes/No, No/Yes, Yes/Yes）
        for prefer, delete, expected_mode in [
            ("No", "No", "none"),
            ("Yes", "No", "prefer_first_out"),
            ("No", "Yes", "consult_delete"),
            ("Yes", "Yes", "consult_delete"),
        ]:
            res_s = inst_conv.extract_legacy_hif_options_from_instance(
                _make_instance([
                    {"name": "HIF.第二次授业：优先换出首次换入卡", "selected_case": prefer},
                    {"name": "HIF.第二次授业：相谈删除本次换入卡", "selected_case": delete},
                ])
            )
            self.assertEqual(res_s["schedule_patch"]["second_swap_mode"], expected_mode)

        # TaskItems 含 null + 多个 HIF 任务：优先含旧日程选项项为主项，且仍扫描全 HIF 任务的 HIF Debug
        multi_payload = {
            "TaskItems": [
                None,
                _make_hif_task(
                    [{"name": "HIF.角色职业", "selected_case": "好调"}, {"name": "HIF.HIF Debug", "selected_case": "Yes"}],
                    default_check=True,
                ),
                _make_hif_task(
                    [{"name": "HIF.角色职业", "selected_case": "強気"}, {"name": "HIF.老师活动", "selected_case": "Yes"}],
                    default_check=False,
                ),
            ]
        }
        res_m = inst_conv.extract_legacy_hif_options_from_instance(multi_payload, source_label="multi.json")
        self.assertEqual(res_m["profession"], "強気")
        self.assertTrue(res_m["schedule_patch"]["teacher_event"])
        self.assertTrue(res_m["enable_save_draw"])
        self.assertTrue(_issues_by_category(res_m["issues"], "null_task_item", level="info"))
        self.assertTrue(_issues_by_category(res_m["issues"], "multiple_hif_tasks", level="warning"))


class TestExtractScheduleOverridesHierarchyAndMasking(unittest.TestCase):
    def test_uncleaned_live_masks_same_id_bak_and_config_preventing_debug_and_profession_resurrection(self):
        live = _make_instance([
            {"name": "HIF.角色职业", "selected_case": "集中"},
            {"name": "HIF.老师活动", "selected_case": "Yes"},
            {"name": "HIF.HIF Debug", "selected_case": "No"},
        ])
        same_id_bak = _make_instance([
            {"name": "HIF.角色职业", "selected_case": "好调"},
            {"name": "HIF.老师活动", "selected_case": "No"},
            {"name": "HIF.HIF Debug", "selected_case": "Yes"},
        ])
        cfg = {
            "Instance.hif.TaskItems": [
                _make_hif_task([
                    {"name": "HIF.角色职业", "selected_case": "全力"},
                    {"name": "HIF.老师活动", "selected_case": "No"},
                    {"name": "HIF.HIF Debug", "selected_case": "Yes"},
                ])
            ],
            "TaskItems": [
                _make_hif_task([
                    {"name": "HIF.角色职业", "selected_case": "元気"},
                    {"name": "HIF.老师活动", "selected_case": "No"},
                    {"name": "HIF.HIF Debug", "selected_case": "Yes"},
                ])
            ],
        }
        res = inst_conv.extract_schedule_overrides_from_sources(
            instance_payloads={"config/instances/hif.json": live},
            bak_payloads={"config/instances/hif.json.before-task-state-v1.bak": same_id_bak},
            config_payload=cfg,
        )
        self.assertEqual(list(res["schedule_by_profession"].keys()), ["集中"])
        self.assertTrue(res["schedule_by_profession"]["集中"]["teacher_event"])
        self.assertFalse(res["enable_save_draw"])
        self.assertEqual(res["sources_used"], ["config/instances/hif.json"])
        self.assertEqual(_issues_by_category(res["issues"], "schedule_profession_conflict", level="warning"), [])

    def test_cleaned_live_rescued_by_bak_and_masks_same_id_config_json(self):
        cleaned_live = _make_instance(
            [{"name": "HIF.角色职业", "selected_case": "集中"}],
            task_name="HIF本战",
        )
        same_id_bak = _make_instance([
            {"name": "HIF.角色职业", "selected_case": "集中"},
            {"name": "HIF.第1次授业属性", "selected_case": "Da"},
            {"name": "HIF.HIF Debug", "selected_case": "Yes"},
        ])
        cfg = {
            "Instance.hif.TaskItems": [
                _make_hif_task([
                    {"name": "HIF.角色职业", "selected_case": "好调"},
                    {"name": "HIF.第1次授业属性", "selected_case": "Vi"},
                ])
            ],
            "TaskItems": [
                _make_hif_task([
                    {"name": "HIF.角色职业", "selected_case": "元気"},
                    {"name": "HIF.第1次授业属性", "selected_case": "Vi"},
                ])
            ],
        }
        res = inst_conv.extract_schedule_overrides_from_sources(
            instance_payloads={"config/instances/hif.json": cleaned_live},
            bak_payloads={"config/instances/hif.json.before-task-state-v1.bak": same_id_bak},
            config_payload=cfg,
        )
        self.assertEqual(list(res["schedule_by_profession"].keys()), ["集中"])
        self.assertEqual(res["schedule_by_profession"]["集中"]["lesson1_attr"], "Da")
        self.assertTrue(res["enable_save_draw"])
        self.assertTrue(_issues_by_category(res["issues"], "legacy_option_rescue", level="info"))
        self.assertEqual(_issues_by_category(res["issues"], "schedule_profession_conflict", level="warning"), [])

    def test_pure_config_json_fallback_and_cleaned_live_without_bak(self):
        # 纯早期单文件 config.json 环境（无活实例、无 bak）
        cfg_only = {
            "TaskItems": [
                _make_hif_task([
                    {"name": "HIF.角色职业", "selected_case": "好印象"},
                    {"name": "HIF.支给再抽选", "selected_case": "Yes"},
                    {"name": "HIF.HIF Debug", "selected_case": "Yes"},
                ])
            ]
        }
        res_only = inst_conv.extract_schedule_overrides_from_sources(
            instance_payloads={},
            bak_payloads=None,
            config_payload=cfg_only,
        )
        self.assertEqual(list(res_only["schedule_by_profession"].keys()), ["好印象"])
        self.assertTrue(res_only["schedule_by_profession"]["好印象"]["supply_redraw"])
        self.assertTrue(res_only["enable_save_draw"])

        # 已清洗活实例但无 .bak -> 优先命中 config.json 中匹配的 Instance.<id>.TaskItems
        cleaned_live = _make_instance([{"name": "HIF.角色职业", "selected_case": "集中"}], task_name="HIF本战")
        cfg_rescue = {
            "TaskItems": [
                _make_hif_task([
                    {"name": "HIF.角色职业", "selected_case": "集中"},
                    {"name": "HIF.第1次授业属性", "selected_case": "Vi"},
                ])
            ],
            "Instance.hif.TaskItems": [
                _make_hif_task([
                    {"name": "HIF.角色职业", "selected_case": "集中"},
                    {"name": "HIF.第1次授业属性", "selected_case": "Da"},
                ])
            ],
        }
        res_rescue = inst_conv.extract_schedule_overrides_from_sources(
            instance_payloads={"config/instances/hif.json": cleaned_live},
            bak_payloads={},
            config_payload=cfg_rescue,
        )
        self.assertEqual(res_rescue["schedule_by_profession"]["集中"]["lesson1_attr"], "Da")
        self.assertTrue(_issues_by_category(res_rescue["issues"], "legacy_option_rescue", level="info"))

    def test_multi_instance_cross_profession_merge_and_same_profession_conflict_priority(self):
        live_conc = _make_instance([
            {"name": "HIF.角色职业", "selected_case": "集中"},
            {"name": "HIF.第1次授业属性", "selected_case": "Da"},
        ])
        live_fp = _make_instance([
            {"name": "HIF.角色职业", "selected_case": "全力"},
            {"name": "HIF.第1次授业属性", "selected_case": "Vi"},
        ])
        # 另一不同 ID 的 .bak 与 live_conc 同为 集中 -> 活实例胜出，bak 报冲突
        bak_conflict = _make_instance([
            {"name": "HIF.角色职业", "selected_case": "集中"},
            {"name": "HIF.第1次授业属性", "selected_case": "Vo"},
        ])
        # 另一不同 ID 的 .bak 为 好调，config.json 也有 好调 -> .bak 胜出，config 报冲突
        bak_kt = _make_instance([
            {"name": "HIF.角色职业", "selected_case": "好调"},
            {"name": "HIF.第2次授业属性", "selected_case": "Da"},
        ])
        cfg = {
            "Instance.other_cfg.TaskItems": [
                _make_hif_task([
                    {"name": "HIF.角色职业", "selected_case": "好调"},
                    {"name": "HIF.第2次授业属性", "selected_case": "Vi"},
                ])
            ]
        }
        res = inst_conv.extract_schedule_overrides_from_sources(
            instance_payloads={
                "config/instances/live1.json": live_conc,
                "config/instances/live2.json": live_fp,
            },
            bak_payloads={
                "config/instances/old_conc.json.before-task-state-v1.bak": bak_conflict,
                "config/instances/old_kt.json.before-task-state-v1.bak": bak_kt,
            },
            config_payload=cfg,
        )
        self.assertEqual(set(res["schedule_by_profession"]), {"集中", "全力", "好调"})
        self.assertEqual(res["schedule_by_profession"]["集中"]["lesson1_attr"], "Da")
        self.assertEqual(res["schedule_by_profession"]["全力"]["lesson1_attr"], "Vi")
        self.assertEqual(res["schedule_by_profession"]["好调"]["lesson2_attr"], "Da")
        conflicts = _issues_by_category(res["issues"], "schedule_profession_conflict", level="warning")
        self.assertEqual(len(conflicts), 2)

    def test_losing_bak_still_masks_same_id_config_json(self):
        # 活实例 hif1 未清洗（集中），活实例 hif2 已清洗；hif2 的 .bak 也是集中（同职业输给 hif1），
        # 但 hif2 的 .bak 已接管 hif2，须阻止 Tier 3 重读 config.json 中历史 Instance.hif2.TaskItems
        live1 = _make_instance([
            {"name": "HIF.角色职业", "selected_case": "集中"},
            {"name": "HIF.第1次授业属性", "selected_case": "Da"},
        ])
        cleaned_live2 = _make_instance([{"name": "HIF.角色职业", "selected_case": "集中"}], task_name="HIF本战")
        bak2 = _make_instance([
            {"name": "HIF.角色职业", "selected_case": "集中"},
            {"name": "HIF.第1次授业属性", "selected_case": "Vo"},
        ])
        cfg = {
            "Instance.hif2.TaskItems": [
                _make_hif_task([
                    {"name": "HIF.角色职业", "selected_case": "全力"},
                    {"name": "HIF.HIF Debug", "selected_case": "Yes"},
                    {"name": "HIF.第1次授业属性", "selected_case": "Vi"},
                ])
            ]
        }
        res = inst_conv.extract_schedule_overrides_from_sources(
            instance_payloads={
                "config/instances/hif1.json": live1,
                "config/instances/hif2.json": cleaned_live2,
            },
            bak_payloads={
                "config/instances/hif2.json.before-task-state-v1.bak": bak2,
            },
            config_payload=cfg,
        )
        self.assertEqual(list(res["schedule_by_profession"].keys()), ["集中"])
        self.assertEqual(res["schedule_by_profession"]["集中"]["lesson1_attr"], "Da")
        self.assertFalse(res["enable_save_draw"])
        self.assertEqual(len(_issues_by_category(res["issues"], "schedule_profession_conflict", level="warning")), 1)


class TestAdaptInstancePayloadAndMaaOption(unittest.TestCase):
    def test_adapt_idempotency_no_mutation_and_private_fields_preserved(self):
        original = {
            "InstanceName": "我的主号",
            "CurrentControllerName": "PlayCover",
            "Resource": "插件版汉化",
            "AdbDevice": {"Name": "MuMuPlayer", "Address": "127.0.0.1:16384", "AdbPath": "adb_bin/adb"},
            "AdbConfig": {"Input": "MiniTouch", "Screencap": "RawByNetcat"},
            "Win32Config": {"WindowName": "gakumas"},
            "Timer.Timer1": True,
            "Timer.Timer1Time": "04:00",
            "UI.CustomAccent": "#123456",
            "CurrentTasks": [
                "HIF培育<|||>ProduceHIF",
                "HIF培育:ProduceHIF",
                "启动游戏<|||>StartUp",
                "开始培育:ProduceStart",
            ],
            "DeletedTaskNames": ["HIF培育", "其他任务"],
            "MissingTaskSessions": {"HIF培育": "s1", "开始培育": "s2"},
            "ResourceOptionItems": {
                "插件版汉化": [{"name": "OptA", "index": 0}, {"name": "OptB", "index": 1}],
                "官服": [{"name": "OptA", "index": 2}],
            },
            "TaskItems": [
                None,
                {
                    "name": "HIF培育",
                    "label": "$HIF培育",
                    "entry": "ProduceHIF",
                    "default_check": True,
                    "resource": ["插件版汉化", "官服", "DMM插件汉化版"],
                    "doc": ["$HIF培育说明", "extra_doc"],
                    "pipeline_override": {"OldNode": {"expected": "本"}},
                    "option": [
                        None,
                        {"name": "HIF.培育次数", "index": 7},
                        {"name": "HIF.手动输入培育次数", "data": {"produce_times": "12"}},
                        {"name": "HIF.角色职业", "index": 1},
                        {"name": "HIF.使用体力药", "index": 1},
                        {"name": "HIF.老师活动", "index": 0},
                        {"name": "HIF.HIF饮料配置", "index": 0},
                        {"name": "HIF.HIF Debug", "index": 0},
                        {"name": "HIF.国民脚光等待回合", "data": {"combo_wait_turns": "4"}},
                    ],
                },
                {
                    "name": "启动游戏",
                    "entry": "StartUp",
                    "pipeline_override": {"KeepMe": {"timeout": 1000}},
                },
                {
                    "name": "开始培育",
                    "entry": "ProduceStart",
                },
                {
                    "name": "自定义分隔符任务",
                    "default_check": False,
                },
            ],
        }
        snapshot = copy.deepcopy(original)
        valid_entries = {"StartUp", "ProduceHIF", "ActivityFee"}

        res1 = inst_conv.adapt_instance_payload(
            original,
            valid_task_entries=valid_entries,
            clean_removed_tasks=True,
            source_label="hif.json",
        )
        # 绝不原地修改入参
        self.assertEqual(original, snapshot)
        self.assertTrue(res1["changed"])
        self.assertTrue(res1["enable_save_draw"])
        self.assertEqual(res1["removed_tasks"], ["开始培育"])

        data = res1["data"]
        # 设备/连接/定时器/私有字段零改动
        for key in ("InstanceName", "AdbDevice", "AdbConfig", "Win32Config", "Timer.Timer1", "Timer.Timer1Time", "UI.CustomAccent"):
            self.assertEqual(data[key], snapshot[key])

        # 资源迁移与冲突合并（官服已有 OptA 保留 index=2，新增 OptB）
        self.assertEqual(data["Resource"], "官服")
        self.assertNotIn("插件版汉化", data["ResourceOptionItems"])
        self.assertEqual(data["ResourceOptionItems"]["官服"], [{"name": "OptA", "index": 2}, {"name": "OptB", "index": 1}])
        self.assertTrue(_issues_by_category(res1["issues"], "unsupported_controller", level="warning"))

        # TaskItems：跳过 null，移除 ProduceStart，保留无 entry 特殊任务，保留非 HIF 任务 pipeline_override
        names = [t["name"] for t in data["TaskItems"]]
        self.assertEqual(names, ["HIF本战", "启动游戏", "自定义分隔符任务"])
        self.assertEqual(data["TaskItems"][1]["pipeline_override"], {"KeepMe": {"timeout": 1000}})

        hif_task = data["TaskItems"][0]
        self.assertEqual(hif_task["label"], "$HIF本战")
        self.assertEqual(hif_task["doc"], ["$HIF本战说明", "extra_doc"])
        self.assertEqual(hif_task["resource"], ["官服", "DMM"])
        self.assertNotIn("pipeline_override", hif_task)
        opt_names = [o["name"] for o in hif_task["option"]]
        self.assertEqual(opt_names, ["HIF.培育次数", "HIF.角色职业", "HIF.使用体力药"])
        self.assertEqual(hif_task["option"][0], {"name": "HIF.培育次数", "data": {"produce_times": "12"}})

        # CurrentTasks / DeletedTaskNames / MissingTaskSessions
        self.assertEqual(data["CurrentTasks"], ["HIF本战<|||>ProduceHIF", "启动游戏<|||>StartUp"])
        self.assertEqual(data["DeletedTaskNames"], ["其他任务"])
        self.assertEqual(data["MissingTaskSessions"], {"HIF本战": "s1"})

        # 幂等性：对结果二次运行严格 changed=False
        res2 = inst_conv.adapt_instance_payload(
            data,
            valid_task_entries=valid_entries,
            clean_removed_tasks=True,
            source_label="hif.json",
        )
        self.assertFalse(res2["changed"])
        self.assertEqual(res2["data"], data)
        self.assertEqual(res2["removed_tasks"], [])
        self.assertFalse(res2["enable_save_draw"])

    def test_produce_count_migration_indices_0_to_7_sub_options_clamping_and_cleanup(self):
        # index 0..5 -> "1".."6"，index 6 -> "∞"
        for idx, expected in [(0, "1"), (1, "2"), (2, "3"), (3, "4"), (4, "5"), (5, "6"), (6, "∞")]:
            res = inst_conv.adapt_instance_payload(_make_instance([{"name": "HIF.培育次数", "index": idx}]))
            self.assertTrue(res["changed"])
            opt = res["data"]["TaskItems"][0]["option"][0]
            self.assertEqual(opt["data"]["produce_times"], expected)
            self.assertNotIn("index", opt)
            self.assertNotIn("selected_case", opt)

        # index=7 + sub_options 内嵌套手动输入次数：超上限夹紧 999、非正数/非法字符串回退 1，空 sub_options 移除
        for raw_manual, expected in [("2500", "999"), ("0", "1"), ("-8", "1"), ("abc", "1"), (" 42 ", "42")]:
            payload = _make_instance([
                {
                    "name": "HIF.培育次数",
                    "index": 7,
                    "sub_options": [
                        {"name": "HIF.手动输入培育次数", "data": {"produce_times": raw_manual}},
                    ],
                }
            ])
            res = inst_conv.adapt_instance_payload(payload)
            opt = res["data"]["TaskItems"][0]["option"][0]
            self.assertEqual(opt["data"]["produce_times"], expected)
            self.assertNotIn("sub_options", opt)

        # selected_case 回退（无 index）
        for sel_case, manual, expected in [
            ("∞", None, "∞"),
            ("5", None, "5"),
            ("1200", None, "999"),
            ("手动输入次数", "88", "88"),
        ]:
            opts = [{"name": "HIF.培育次数", "selected_case": sel_case}]
            if manual is not None:
                opts.append({"name": "HIF.手动输入培育次数", "data": {"produce_times": manual}})
            res = inst_conv.adapt_instance_payload(_make_instance(opts))
            self.assertEqual(res["data"]["TaskItems"][0]["option"][0]["data"]["produce_times"], expected)
            self.assertEqual(len(res["data"]["TaskItems"][0]["option"]), 1)

        # 已有规范 data + 残留 index/手动子项 -> 保留原值并清理残留
        res_keep = inst_conv.adapt_instance_payload(
            _make_instance([
                {"name": "HIF.培育次数", "index": 0, "data": {"produce_times": "7"}},
                {"name": "HIF.手动输入培育次数", "data": {"produce_times": "99"}},
            ])
        )
        self.assertTrue(res_keep["changed"])
        self.assertEqual(res_keep["data"]["TaskItems"][0]["option"], [{"name": "HIF.培育次数", "data": {"produce_times": "7"}}])

        # 无 data/无 index（跟随默认 "1"）但残留手动输入子项 -> 清理冗余且文案不打印 None
        res_clean_only = inst_conv.adapt_instance_payload(
            _make_instance([
                {"name": "HIF.培育次数"},
                {"name": "HIF.手动输入培育次数", "data": {"produce_times": "10"}},
            ])
        )
        self.assertTrue(res_clean_only["changed"])
        self.assertEqual(res_clean_only["data"]["TaskItems"][0]["option"], [{"name": "HIF.培育次数"}])
        msgs = [i["message"] for i in _issues_by_category(res_clean_only["issues"], "produce_count_migrated", level="info")]
        self.assertEqual(len(msgs), 1)
        self.assertNotIn("None", msgs[0])
        self.assertIn("默认值", msgs[0])

    def test_removed_tasks_warn_only_dmm_resource_and_deleted_task_names_without_hif(self):
        payload = {
            "Resource": "DMM插件汉化版",
            "ResourceOptionItems": {"DMM插件汉化版": [{"name": "DmmOpt", "index": 0}]},
            "DeletedTaskNames": ["HIF培育"],
            "MissingTaskSessions": {"HIF培育": "old_s", "HIF本战": "new_s"},
            "CurrentTasks": ["支援卡识别<|||>SupportCardDetect"],
            "TaskItems": [
                {"name": "支援卡识别", "entry": "SupportCardDetect"},
                {"name": "无Entry特殊任务"},
            ],
        }
        # clean_removed_tasks=False 时仅告警不删除
        res = inst_conv.adapt_instance_payload(
            payload,
            valid_task_entries={"StartUp", "ProduceHIF"},
            clean_removed_tasks=False,
        )
        self.assertEqual(res["data"]["Resource"], "DMM")
        self.assertEqual(res["data"]["ResourceOptionItems"], {"DMM": [{"name": "DmmOpt", "index": 0}]})
        # 实例无 ProduceHIF 任务时，DeletedTaskNames 中的 HIF培育 改为 HIF本战
        self.assertEqual(res["data"]["DeletedTaskNames"], ["HIF本战"])
        # MissingTaskSessions 已有 HIF本战 时保留新值 new_s
        self.assertEqual(res["data"]["MissingTaskSessions"], {"HIF本战": "new_s"})
        self.assertEqual(len(res["data"]["TaskItems"]), 2)
        self.assertEqual(res["removed_tasks"], [])
        self.assertTrue(_issues_by_category(res["issues"], "removed_upstream_task", level="warning"))

    def test_all_25_removed_hif_options_cleaned_while_current_options_kept(self):
        all_removed = sorted(
            inst_conv.MIGRATED_SCHEDULE_OPTION_NAMES
            | inst_conv.RETIRED_BUTTON_OPTION_NAMES
            | inst_conv.RETIRED_LEGACY_OPTION_NAMES
        )
        self.assertEqual(len(all_removed), 25)
        kept_names = ["HIF.角色职业", "HIF.使用体力药", "HIF.使用道具", "HIF.跳过准备阶段", "HIF.HIF战斗出牌优先级配置"]
        opts = [{"name": name, "index": 0} for name in [*kept_names, *all_removed]]
        res = inst_conv.adapt_instance_payload(_make_instance(opts))
        remaining = [o["name"] for o in res["data"]["TaskItems"][0]["option"]]
        self.assertEqual(remaining, kept_names)
        self.assertTrue(_issues_by_category(res["issues"], "legacy_hif_options_cleaned", level="info"))

    def test_string_doc_migration_and_orphan_manual_count_without_count_option(self):
        payload = {
            "TaskItems": [
                {
                    "name": "HIF培育",
                    "label": "$HIF培育",
                    "entry": "ProduceHIF",
                    "doc": "$HIF培育说明",
                    "option": [
                        {"name": "HIF.手动输入培育次数", "data": {"produce_times": "7"}},
                        {"name": "HIF.角色职业", "index": 1},
                    ],
                }
            ]
        }
        res = inst_conv.adapt_instance_payload(payload)
        self.assertTrue(res["changed"])
        task = res["data"]["TaskItems"][0]
        self.assertEqual(task["name"], "HIF本战")
        self.assertEqual(task["doc"], "$HIF本战说明")
        self.assertEqual(task["option"], [{"name": "HIF.角色职业", "index": 1}])
        msgs = [i["message"] for i in _issues_by_category(res["issues"], "produce_count_migrated", level="info")]
        self.assertEqual(len(msgs), 1)
        self.assertIn("默认值", msgs[0])
        # 二次幂等
        res2 = inst_conv.adapt_instance_payload(res["data"])
        self.assertFalse(res2["changed"])

    def test_apply_save_draw_to_maa_option(self):
        updated_none, changed_none = inst_conv.apply_save_draw_to_maa_option(None)
        self.assertEqual(updated_none, {"save_draw": True})
        self.assertTrue(changed_none)

        orig_false = {"save_draw": False, "logging": True}
        updated_false, changed_false = inst_conv.apply_save_draw_to_maa_option(orig_false)
        self.assertEqual(orig_false, {"save_draw": False, "logging": True})
        self.assertEqual(updated_false, {"save_draw": True, "logging": True})
        self.assertTrue(changed_false)

        orig_true = {"save_draw": True, "logging": True}
        updated_true, changed_true = inst_conv.apply_save_draw_to_maa_option(orig_true)
        self.assertEqual(updated_true, {"save_draw": True, "logging": True})
        self.assertFalse(changed_true)
        self.assertIsNot(updated_true, orig_true)


if __name__ == "__main__":
    unittest.main()
