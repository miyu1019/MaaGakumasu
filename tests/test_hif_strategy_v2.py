"""HIF Schema v2 核心配置、校验、旧 v1 自动归档、分享包与全动作后端适配回归测试。"""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import card_fallback, drink_policy, followups, strategy_v2
from tests.test_hif_behavior import COMMON, MODULES, PRODUCE, hif_patch

DECK = MODULES["deck"]
DRINKS = MODULES["drinks"]
SHOP = MODULES["shop"]
SCHEDULE = MODULES["schedule"]


class _DummyContext:
    def __init__(self, profession="集中", nodes=None):
        self._nodes = dict(nodes or {})
        self._nodes.setdefault("ProduceHIF__ProduceHIFProfession", {"custom_action_param": profession})
        self.tasker = SimpleNamespace(stopping=False)

    def get_node_data(self, name):
        return self._nodes.get(name)


class TestStrategyV2CatalogAndDefaults(unittest.TestCase):
    def test_catalog_489_cards_and_28_drinks_bidirectional_zero_renames(self):
        cat = strategy_v2.load_catalog()
        self.assertEqual(len(cat.card_ids), 490)
        self.assertEqual(len(cat.drink_ids), 28)
        self.assertEqual(len(cat.custom_options_by_card_id), 249)
        self.assertTrue(all(type(cid) is int and cid > 0 for cid in cat.card_ids))
        self.assertTrue(all(type(did) is int and did > 0 for did in cat.drink_ids))

        # 眠気（障碍卡）必须以整数 ID 23 完整纳入双向映射
        self.assertEqual(cat.card_name(23), "眠気")
        self.assertEqual(cat.card_id("眠気"), 23)
        self.assertEqual(cat.card_meta(23)["type"], "trouble")

        # 489 张卡与 28 瓶饮料全部可无损双向解析且 OCR 词非空
        for cid in cat.card_ids:
            name = cat.card_name(cid)
            ocr = cat.card_ocr_term(cid)
            self.assertTrue(isinstance(name, str) and name)
            self.assertTrue(isinstance(ocr, str) and ocr)
            self.assertEqual(cat.card_id(name), cid)
            self.assertEqual(cat.card_id(strategy_v2.canonical_card_base_name(name)), cid)

        for did in cat.drink_ids:
            dname = cat.drink_name(did)
            self.assertTrue(isinstance(dname, str) and dname)
            self.assertEqual(cat.drink_id(dname), did)
            self.assertIsNotNone(cat.drink_actions(did))

    def test_catalog_and_projection_have_zero_runtime_dependency_on_card_renames(self):
        with tempfile.TemporaryDirectory() as tmp:
            cat_dir = Path(tmp) / "catalog"
            cat_dir.mkdir()
            src_cat = ROOT / "extensions" / "hif" / "catalog"
            # 刻意不复制 hif_card_renames.json，验证 Schema v2 全链路不触碰更名表
            for filename in (
                "hif_priority_card_images.json",
                "hif_priority_card_catalog.json",
                "hif_target_card_catalog.json",
                "hif_customization_catalog.json",
                "hif_drink_catalog.json",
            ):
                shutil.copy2(src_cat / filename, cat_dir / filename)
            self.assertFalse((cat_dir / "hif_card_renames.json").exists())

            cat = strategy_v2.load_catalog(cat_dir)
            self.assertEqual(len(cat.card_ids), 490)
            self.assertEqual(len(cat.drink_ids), 28)

            default_data = json.loads(
                (ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json").read_text(encoding="utf-8")
            )
            self.assertEqual(strategy_v2.validate_strategy_v2(default_data, catalog=cat), [])
            view = strategy_v2.project_profession_view(default_data["professions"]["集中"], "集中", catalog=cat)
            self.assertEqual(view["battle"]["priority_card_names"][0], "わたしだけの思い出+")
            self.assertEqual(view["drinks"]["preferred_drink_names"][0], "初星黒酢")

    def test_defaults_strategy_v2_valid_and_concentration_only(self):
        defaults_path = ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json"
        data = json.loads(defaults_path.read_text(encoding="utf-8"))
        self.assertEqual(strategy_v2.validate_strategy_v2(data), [])
        self.assertEqual(tuple(data["professions"].keys()), strategy_v2.PROFESSIONS)

        # 核对公开默认「集中」策略内容完整，且 defaults/ 下不再残留旧 v1 模板
        defaults_dir = ROOT / "extensions" / "hif" / "defaults"
        self.assertEqual(sorted(p.name for p in defaults_dir.glob("*.json")), ["strategy_v2.json"])

        view = strategy_v2.project_profession_view(data["professions"]["集中"], "集中")
        expected_prio = [
            "わたしだけの思い出+",
            "脚光+",
            "あなたがくれた夢+",
            "存在感+",
            "夏夜に咲く思い出+",
            "魅惑の視線+",
            "シュプレヒコール+",
            "アイドル宣言+",
            "国民的アイドル+",
            "天賦の才+",
            "至高のエンタメ+",
            "静かな意志+",
            "精神統一+",
        ]
        self.assertEqual(view["battle"]["priority_card_names"], expected_prio)
        self.assertEqual(view["acquisition"]["preferred_card_names"], ["静かな意志+"])
        self.assertEqual(view["acquisition"]["swap_out_card_names"], ["思考の基本+"])
        self.assertIn("国民的アイドル+", view["battle"]["followup_rules"])
        seq_rule = view["battle"]["followup_rules"]["国民的アイドル+"]
        self.assertEqual(seq_rule["targets"], ["脚光+"])
        self.assertEqual(seq_rule["wait_turns"], 3)
        self.assertEqual(seq_rule["target_policy"], "reserve_first")
        self.assertEqual(seq_rule["drinks"]["waiting"], ["初星黒酢"])

        cat = strategy_v2.load_catalog()
        self.assertEqual(data["professions"]["集中"]["drinks"]["preferred_drink_ids"], [22, 12, 14, 3, 4])
        self.assertEqual(data["professions"]["集中"]["drinks"]["disabled_drink_ids"], [19])
        self.assertEqual(cat.drink_name(19), "初星スペシャル青汁")

        # 其余 5 职业遵守公开默认模板原则：必须为空白配置
        for prof in strategy_v2.PROFESSIONS:
            if prof == "集中":
                continue
            cfg = data["professions"][prof]
            self.assertEqual(cfg["battle"]["priority_card_ids"], [], msg=prof)
            self.assertEqual(cfg["battle"]["card_rules"], [], msg=prof)
            self.assertEqual(cfg["battle"]["play_sequences"], [], msg=prof)
            self.assertEqual(cfg["acquisition"]["preferred_card_ids"], [], msg=prof)
            self.assertEqual(cfg["acquisition"]["swap_out_card_ids"], [], msg=prof)
            self.assertEqual(cfg["acquisition"]["customizations"], [], msg=prof)
            self.assertEqual(cfg["drinks"]["preferred_drink_ids"], [], msg=prof)
            self.assertEqual(cfg["drinks"]["battle_rules"], [], msg=prof)

        # 默认集中策略含国民手牌条件与反向检索条件，静态声明 3 项指标（无关手牌运行时仍惰性 0 扫描）
        self.assertEqual(
            strategy_v2.extract_required_hud_metrics(data),
            {"buff:good_condition", "hand_card_count", "remaining_card_uses"},
        )


class TestStrategyV2ValidationAndFailSafe(unittest.TestCase):
    def test_rejects_schema_version_professions_and_invalid_ids(self):
        base = strategy_v2.blank_strategy_v2()
        self.assertEqual(strategy_v2.validate_strategy_v2(base), [])

        bad_ver = copy.deepcopy(base)
        bad_ver["schema_version"] = 1
        self.assertTrue(any("schema_version" in e for e in strategy_v2.validate_strategy_v2(bad_ver)))

        bool_ver = copy.deepcopy(base)
        bool_ver["schema_version"] = True
        self.assertTrue(any("schema_version" in e for e in strategy_v2.validate_strategy_v2(bool_ver)))

        missing_prof = copy.deepcopy(base)
        del missing_prof["professions"]["強気"]
        self.assertTrue(any("缺少必需职业" in e for e in strategy_v2.validate_strategy_v2(missing_prof)))

        extra_prof = copy.deepcopy(base)
        extra_prof["professions"]["未知"] = strategy_v2.blank_profession_strategy()
        self.assertTrue(any("未知职业" in e for e in strategy_v2.validate_strategy_v2(extra_prof)))

        bad_ids = copy.deepcopy(base)
        bad_ids["professions"]["集中"]["battle"]["priority_card_ids"] = [999999, True, 816, 816]
        bad_ids["professions"]["集中"]["drinks"]["preferred_drink_ids"] = [0, 999, "22"]
        errs = strategy_v2.validate_strategy_v2(bad_ids)
        self.assertTrue(any("999999" in e for e in errs))
        self.assertTrue(any("重复 card_id 816" in e for e in errs))
        self.assertTrue(any("drink_id" in e for e in errs))

    def test_failsafe_iron_law_rejects_zero_semantics_on_left_buffs(self):
        # KNOWN_BUFF_METRICS 必须与 #121 / hud_vision.BUFF_METRICS 的 6 个实图键严格一致
        self.assertEqual(
            strategy_v2.KNOWN_BUFF_METRICS,
            frozenset({
                "buff:good_condition",
                "buff:great_condition",
                "buff:concentration",
                "buff:good_impression",
                "buff:enthusiasm",
                "buff:enthusiastic",
            }),
        )
        for ghost_key in ("buff:perfect_condition", "buff:motivation"):
            self.assertTrue(
                strategy_v2.validate_hud_condition({"metric": ghost_key, "op": ">=", "value": 1}),
                msg=f"幽灵键 {ghost_key} 必须被拒绝",
            )

        # 左侧可滚出 Buff 栏严禁 == 0 / != 0 / <= 0 / < 1 / >= 0 / 负数
        forbidden_cases = [
            ("==", 0),
            ("!=", 0),
            ("<=", 0),
            ("<", 1),
            ("<", 0.5),
            (">=", 0),
            (">=", -1),
        ]
        for buff_metric in sorted(strategy_v2.KNOWN_BUFF_METRICS):
            for op, val in forbidden_cases:
                cond = {"metric": buff_metric, "op": op, "value": val}
                errs = strategy_v2.validate_hud_condition(cond)
                self.assertTrue(errs, msg=f"应拒绝不安全 Buff 条件: {cond}")

        # 合法正向检出 / 正值比较必须放行
        allowed_cases = [
            {"metric": "buff:concentration", "op": ">=", "value": 10},
            {"metric": "buff:concentration", "op": ">", "value": 0},
            {"metric": "buff:good_condition", "op": "<=", "value": 3},
            {"metric": "buff:great_condition", "op": "<", "value": 2},
            {"metric": "buff:good_impression", "op": "==", "value": 5},
            {"metric": "buff:enthusiasm", "op": "!=", "value": 2},
            # 固定仪表允许 == 0 与全比较符
            {"metric": "remaining_turns", "op": "==", "value": 0},
            {"metric": "genki", "op": "==", "value": 0},
            {"metric": "stamina_pct", "op": "<=", "value": 40},
            {"metric": "multiplier_pct", "op": ">=", "value": 200},
            {"metric": "pointer_state", "op": "==", "value": "full_power"},
            {"metric": "attribute", "op": "in", "value": ["vocal", "dance"]},
        ]
        for cond in allowed_cases:
            self.assertEqual(strategy_v2.validate_hud_condition(cond), [], msg=f"应放行合法条件: {cond}")

        # 在 card_rules / play_sequences / drinks.battle_rules 中嵌套违规条件必须全部拦下
        for section in ("card_rules", "play_sequences", "drink_rules"):
            cfg = strategy_v2.blank_strategy_v2()
            prof = cfg["professions"]["集中"]
            bad_cond = {"metric": "buff:concentration", "op": "==", "value": 0}
            if section == "card_rules":
                prof["battle"]["card_rules"] = [{"card_id": 816, "priority_boost": 2, "conditions": [bad_cond]}]
            elif section == "play_sequences":
                prof["battle"]["play_sequences"] = [{
                    "id": "s1",
                    "steps": [{"kind": "card", "card_id": 163}, {"kind": "card", "card_id": 762}],
                    "conditions": [bad_cond],
                }]
            else:
                prof["drinks"]["battle_rules"] = [{
                    "id": "d1",
                    "drink_id": 22,
                    "trigger": "hud_condition",
                    "conditions": [bad_cond],
                }]
            errs = strategy_v2.validate_strategy_v2(cfg)
            self.assertTrue(any("Fail-Safe" in e for e in errs), msg=f"{section} 应拦截 Fail-Safe 违规: {errs}")

    def test_rejects_customization_over_max_and_sequence_cycles(self):
        cat = strategy_v2.load_catalog()
        sample_cid = next(iter(cat.custom_options_by_card_id))
        sample_opt = cat.custom_options_by_card_id[sample_cid][0]

        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["acquisition"]["customizations"] = [
            {"card_id": sample_cid, "options": [sample_opt["name"]] * (sample_opt["max"] + 1)},
        ]
        errs = strategy_v2.validate_strategy_v2(cfg, catalog=cat)
        self.assertTrue(any("超过上限" in e for e in errs))

        # 合法定制（按名称、按 ID、按字典均可）
        cfg["professions"]["集中"]["acquisition"]["customizations"] = [
            {"card_id": sample_cid, "options": [sample_opt["name"]], "protect_from_swap_out": True},
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=cat), [])

        # 循环编排必须被拒绝
        cyc = strategy_v2.blank_strategy_v2()
        cyc["professions"]["集中"]["battle"]["play_sequences"] = [
            {"id": "s1", "source_card_id": 163, "target_card_ids": [762], "wait_turns": 2},
            {"id": "s2", "source_card_id": 762, "target_card_ids": [163], "wait_turns": 2},
        ]
        errs = strategy_v2.validate_strategy_v2(cyc, catalog=cat)
        self.assertTrue(any("循环" in e for e in errs))

        # 重复 source_card_id 必须被拒绝（防止投影静默覆盖）
        dup_src = strategy_v2.blank_strategy_v2()
        dup_src["professions"]["集中"]["battle"]["play_sequences"] = [
            {"id": "s1", "source_card_id": 163, "target_card_ids": [762]},
            {"id": "s2", "steps": [{"kind": "card", "card_id": 163}, {"kind": "card", "card_id": 816}]},
        ]
        errs = strategy_v2.validate_strategy_v2(dup_src, catalog=cat)
        self.assertTrue(any("重复起始卡" in e for e in errs), msg=errs)

        # 无卡牌步骤的纯饮料编排必须被拒绝
        drink_only = strategy_v2.blank_strategy_v2()
        drink_only["professions"]["集中"]["battle"]["play_sequences"] = [
            {"id": "s1", "steps": [{"kind": "drink", "drink_id": 22}]},
        ]
        errs = strategy_v2.validate_strategy_v2(drink_only, catalog=cat)
        self.assertTrue(any("纯饮料编排" in e or "起始卡" in e for e in errs), msg=errs)

        # steps 自环 [card A, card A] 必须被拒绝
        self_loop = strategy_v2.blank_strategy_v2()
        self_loop["professions"]["集中"]["battle"]["play_sequences"] = [
            {"id": "s1", "steps": [{"kind": "card", "card_id": 163}, {"kind": "card", "card_id": 163}]},
        ]
        errs = strategy_v2.validate_strategy_v2(self_loop, catalog=cat)
        self.assertTrue(any("与起始卡相同" in e for e in errs), msg=errs)

        # 空单卡编排与无目标等待用饮必须被拒绝
        empty_seq = strategy_v2.blank_strategy_v2()
        empty_seq["professions"]["集中"]["battle"]["play_sequences"] = [
            {"id": "s1", "steps": [{"kind": "card", "card_id": 163}]},
        ]
        self.assertTrue(any("空的出牌编排" in e for e in strategy_v2.validate_strategy_v2(empty_seq, catalog=cat)))

        # schedule 枚举对齐 w3-history-recall（retry / first / always）
        aligned = strategy_v2.blank_strategy_v2()
        aligned["professions"]["集中"]["schedule"]["exam2_fail_policy"] = "retry"
        aligned["professions"]["集中"]["schedule"]["recall_swap_mode"] = "first"
        self.assertEqual(strategy_v2.validate_strategy_v2(aligned, catalog=cat), [])
        aligned["professions"]["集中"]["schedule"]["recall_swap_mode"] = "always"
        self.assertEqual(strategy_v2.validate_strategy_v2(aligned, catalog=cat), [])

    def test_day3_go_out_validation_sync_rest_days_and_invalid_rejection(self):
        self.assertEqual(strategy_v2.VALID_DAY3_ACTIONS, frozenset({"rest", "supply", "go_out"}))

        cfg = strategy_v2.blank_strategy_v2()
        self.assertEqual(cfg["professions"]["集中"]["schedule"]["day3_action"], "rest")
        cfg["professions"]["集中"]["schedule"]["day3_action"] = "go_out"
        cfg["professions"]["集中"]["schedule"]["rest_days"] = [2, 3, 5, 6]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg), [])

        # sync_schedule_rest_days：选 go_out 剔除第 3 天并保留自定义休息日与第 6 天
        sched = {"day3_action": "go_out", "day6_action": "rest", "rest_days": [2, 3, 5, 6]}
        self.assertEqual(strategy_v2.sync_schedule_rest_days(sched), [2, 5, 6])
        self.assertEqual(sched["rest_days"], [2, 5, 6])

        # 切回 rest 恢复第 3 天并保持其余自定义休息日
        sched["day3_action"] = "rest"
        self.assertEqual(strategy_v2.sync_schedule_rest_days(sched), [2, 3, 5, 6])
        self.assertEqual(sched["rest_days"], [2, 3, 5, 6])

        # 第 3 天外出且第 6 天相谈时，3 与 6 均剔除，仅保留其余自定义休息日且过滤非法元素
        sched_both = {"day3_action": "go_out", "day6_action": "consult", "rest_days": [True, 0, 7, "2", 2, 3, 4, 6]}
        self.assertEqual(strategy_v2.sync_schedule_rest_days(sched_both), [2, 4])
        self.assertEqual(sched_both["rest_days"], [2, 4])

        # project_profession_view 同步投影 rest_days
        view_go_out = strategy_v2.project_profession_view(cfg["professions"]["集中"], "集中")
        self.assertEqual(view_go_out["schedule"]["day3_action"], "go_out")
        self.assertEqual(view_go_out["schedule"]["rest_days"], [2, 5, 6])

        cfg["professions"]["集中"]["schedule"]["day3_action"] = "rest"
        view_rest = strategy_v2.project_profession_view(cfg["professions"]["集中"], "集中")
        self.assertEqual(view_rest["schedule"]["day3_action"], "rest")
        self.assertEqual(view_rest["schedule"]["rest_days"], [2, 3, 5, 6])

        # 分享包携带 schedule 模块往返无损保留 day3_action="go_out"
        cfg["professions"]["集中"]["schedule"]["day3_action"] = "go_out"
        pkg = strategy_v2.export_share_package(cfg, "集中", modules=("battle", "sequences", "schedule"))
        self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession="集中"), [])
        imported = strategy_v2.import_share_package(strategy_v2.blank_strategy_v2(), pkg, target_profession="集中")
        self.assertEqual(imported["professions"]["集中"]["schedule"]["day3_action"], "go_out")

        # 非法 day3_action（含非字符串与未定义枚举）一律拒收
        for bad_action in ("consult", "train", "", 123, None, True, ["go_out"]):
            bad_cfg = strategy_v2.blank_strategy_v2()
            bad_cfg["professions"]["集中"]["schedule"]["day3_action"] = bad_action
            errs = strategy_v2.validate_strategy_v2(bad_cfg)
            self.assertTrue(any("day3_action" in e for e in errs), msg=f"应拒绝非法 day3_action={bad_action!r}: {errs}")


class TestLegacyV1AutoArchive(unittest.TestCase):
    def test_fresh_root_initializes_without_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = strategy_v2.ensure_strategy_v2(tmp)
            self.assertEqual(res["status"], "initialized")
            self.assertFalse(res["archived"])
            installed = Path(tmp) / "config" / "hif" / "strategy_v2.json"
            self.assertTrue(installed.is_file())
            self.assertEqual(
                installed.read_bytes(),
                (ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json").read_bytes(),
            )
            self.assertIsNone(strategy_v2.read_legacy_archive_marker(tmp))
            self.assertFalse((Path(tmp) / "backup").exists())
            loaded = strategy_v2.load_strategy_v2(tmp)
            self.assertEqual(loaded["schema_version"], 2)

    def test_legacy_v1_files_archived_verbatim_with_banner_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "config" / "hif"
            cfg_dir.mkdir(parents=True)
            payloads = {
                "cards_priority.json": '{"priority_profiles": {"集中": [{"key": "脚光+"}]}}\n',
                "hif_drink_profiles.json": '{"profiles": {"集中": [{"id": 22}]}}\n',
                "hif_custom_card_selection.json": '{"profiles": {"集中": {}}}\n',
                "custom_cards.json": '{"legacy": true}\n',
                "play_sequences.json": '{"legacy_seq": true}\n',
                "swap_out_priority.json": '{"legacy_swap": true}\n',
            }
            for name, content in payloads.items():
                (cfg_dir / name).write_text(content, encoding="utf-8")

            fixed_now = datetime(2026, 12, 28, 16, 30, 0)
            res = strategy_v2.ensure_strategy_v2(root, now=fixed_now)
            self.assertEqual(res["status"], "archived_and_initialized")
            self.assertTrue(res["archived"])

            archive_dir = root / "backup" / "legacy_v1_20261228_163000"
            self.assertTrue(archive_dir.is_dir())
            for name, content in payloads.items():
                # 原样归档字节一致且旧目录已清空
                self.assertEqual((archive_dir / name).read_text(encoding="utf-8"), content)
                self.assertFalse((cfg_dir / name).exists())

            # 生成了合法的 strategy_v2.json 与归档横幅元数据
            self.assertTrue((cfg_dir / "strategy_v2.json").is_file())
            marker = strategy_v2.read_legacy_archive_marker(root)
            self.assertIsNotNone(marker)
            self.assertEqual(marker["schema_version"], 2)
            self.assertEqual(marker["archived_at"], "2026-12-28T16:30:00")
            self.assertEqual(marker["archive_rel_dir"], "backup/legacy_v1_20261228_163000")
            self.assertEqual(set(marker["legacy_files"]), set(payloads))

            # 再次调用幂等，不重复归档
            second = strategy_v2.ensure_strategy_v2(root, now=fixed_now)
            self.assertEqual(second["status"], "existing")
            self.assertFalse(second["archived"])

    def test_archive_dir_collision_adds_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "config" / "hif"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "cards_priority.json").write_text("{}", encoding="utf-8")
            (root / "backup" / "legacy_v1_20261228_163000").mkdir(parents=True)

            res = strategy_v2.ensure_strategy_v2(root, now=datetime(2026, 12, 28, 16, 30, 0))
            self.assertEqual(res["metadata"]["archive_rel_dir"], "backup/legacy_v1_20261228_163000_1")

    def test_legacy_v1_files_archived_when_strategy_v2_already_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "config" / "hif"
            cfg_dir.mkdir(parents=True)

            # 模拟全新解压已有 strategy_v2.json（甚至含用户自定义修改）后，再用 import_settings.ps1 导回旧 v1 文件。
            custom_v2 = strategy_v2.blank_strategy_v2()
            custom_v2["professions"]["集中"]["battle"]["unknown_priority"] = 7.5
            v2_raw = json.dumps(custom_v2, ensure_ascii=False, indent=2) + "\n"
            v2_path = cfg_dir / "strategy_v2.json"
            v2_path.write_text(v2_raw, encoding="utf-8")

            payloads = {
                "cards_priority.json": '{"priority_profiles": {"集中": [{"key": "脚光+"}]}}\n',
                "cards_priority.before_visual_editor.json": '{"snapshot": true}\n',
                "hif_custom_card_selection.json": '{"profiles": {"集中": {"547": {"73": 2}}}}\n',
                "hif_drink_profiles.json": '{"profiles": {"集中": [{"id": 22}]}}\n',
            }
            for name, content in payloads.items():
                (cfg_dir / name).write_text(content, encoding="utf-8")

            fixed_now = datetime(2026, 12, 28, 17, 15, 0)
            res = strategy_v2.ensure_strategy_v2(root, now=fixed_now)
            self.assertEqual(res["status"], "archived_existing")
            self.assertTrue(res["archived"])

            archive_dir = root / "backup" / "legacy_v1_20261228_171500"
            self.assertTrue(archive_dir.is_dir())
            for name, content in payloads.items():
                self.assertEqual((archive_dir / name).read_text(encoding="utf-8"), content)
                self.assertFalse((cfg_dir / name).exists())

            # 已有 strategy_v2.json 必须逐字节保留，不得被默认模板覆写
            self.assertEqual(v2_path.read_text(encoding="utf-8"), v2_raw)
            marker = strategy_v2.read_legacy_archive_marker(root)
            self.assertIsNotNone(marker)
            self.assertEqual(marker["archive_rel_dir"], "backup/legacy_v1_20261228_171500")
            self.assertEqual(set(marker["legacy_files"]), set(payloads))

            # 再次调用幂等，不重复归档
            second = strategy_v2.ensure_strategy_v2(root, now=fixed_now)
            self.assertEqual(second["status"], "existing")
            self.assertFalse(second["archived"])

            # load_strategy_v2(auto_ensure=True) 同样在已有 strategy_v2.json 时归档补导回的旧 v1
            (cfg_dir / "cards_priority.before_visual_editor.json").write_text('{"reimported": 1}\n', encoding="utf-8")
            loaded = strategy_v2.load_strategy_v2(root, profession="集中", auto_ensure=True)
            self.assertEqual(loaded["battle"]["unknown_priority"], 7.5)
            self.assertFalse((cfg_dir / "cards_priority.before_visual_editor.json").exists())
            marker2 = strategy_v2.read_legacy_archive_marker(root)
            self.assertIsNotNone(marker2)
            self.assertEqual(marker2["legacy_files"], ["cards_priority.before_visual_editor.json"])


class TestModularSharePackage(unittest.TestCase):
    def test_export_and_selective_import_preserves_unselected_modules(self):
        source = json.loads((ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json").read_text(encoding="utf-8"))
        source["professions"]["集中"]["schedule"]["day6_action"] = "consult"
        source["professions"]["集中"]["battle"]["card_rules"] = [
            {
                "card_id": 762,
                "priority_boost": 5,
                "conditions": [{"metric": "buff:concentration", "op": ">=", "value": 8}],
            }
        ]

        # 默认仅导出 battle + sequences
        pkg = strategy_v2.export_share_package(source, "集中")
        self.assertEqual(pkg["format"], strategy_v2.SHARE_FORMAT)
        self.assertEqual(pkg["version"], 2)
        self.assertEqual(pkg["modules"], ["battle", "sequences"])
        self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession="集中"), [])

        # 导入到有独立 schedule / acquisition / drinks 的目标配置中，未选模块必须保持原样
        dest = strategy_v2.blank_strategy_v2()
        dest["professions"]["集中"]["schedule"]["day3_action"] = "supply"
        dest["professions"]["集中"]["acquisition"]["preferred_card_ids"] = [816]
        dest["professions"]["集中"]["drinks"]["preferred_drink_ids"] = [3]

        merged = strategy_v2.import_share_package(dest, pkg, target_profession="集中")
        self.assertEqual(
            merged["professions"]["集中"]["battle"]["priority_card_ids"],
            source["professions"]["集中"]["battle"]["priority_card_ids"],
        )
        self.assertEqual(len(merged["professions"]["集中"]["battle"]["play_sequences"]), 1)
        self.assertEqual(merged["professions"]["集中"]["schedule"]["day3_action"], "supply")
        self.assertEqual(merged["professions"]["集中"]["acquisition"]["preferred_card_ids"], [816])
        self.assertEqual(merged["professions"]["集中"]["drinks"]["preferred_drink_ids"], [3])

        # 全模块导出后可只勾选导入 battle+sequences+drinks
        full_pkg = strategy_v2.export_share_package(source, "集中", modules=strategy_v2.ALL_SHARE_MODULES)
        merged_partial = strategy_v2.import_share_package(
            dest, full_pkg, target_profession="集中", modules=("battle", "sequences", "drinks"),
        )
        self.assertEqual(
            merged_partial["professions"]["集中"]["drinks"]["preferred_drink_ids"],
            source["professions"]["集中"]["drinks"]["preferred_drink_ids"],
        )
        self.assertEqual(merged_partial["professions"]["集中"]["schedule"]["day3_action"], "supply")

    def test_share_package_rejects_missing_required_modules_and_failsafe_violations(self):
        source = strategy_v2.blank_strategy_v2()
        with self.assertRaises(ValueError):
            strategy_v2.export_share_package(source, "集中", modules=("battle",))

        pkg = strategy_v2.export_share_package(source, "集中")
        self.assertTrue(strategy_v2.validate_share_package(pkg, expected_profession="好调"))

        bad_pkg = copy.deepcopy(pkg)
        bad_pkg["data"]["battle"]["card_rules"] = [
            {"card_id": 816, "conditions": [{"metric": "buff:good_condition", "op": "==", "value": 0}]}
        ]
        errs = strategy_v2.validate_share_package(bad_pkg)
        self.assertTrue(any("Fail-Safe" in e for e in errs))


class TestHudMetricExtractionAndZeroMaa(unittest.TestCase):
    def test_extract_required_hud_metrics_across_all_rule_sources(self):
        prof = strategy_v2.blank_profession_strategy("集中")
        self.assertEqual(COMMON.extract_required_hud_metrics(prof), set())

        prof["battle"]["card_rules"] = [
            {
                "card_id": 816,
                "conditions": [
                    {"metric": "remaining_turns", "op": "<=", "value": 3},
                    {"metric": "stamina_pct", "op": ">=", "value": 40},
                ],
            }
        ]
        prof["battle"]["play_sequences"] = [
            {
                "id": "seq_1",
                "steps": [{"kind": "card", "card_id": 163}, {"kind": "card", "card_id": 762}],
                "conditions": [{"metric": "buff:concentration", "op": ">=", "value": 10}],
            }
        ]
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_1",
                "drink_id": 22,
                "trigger": "hud_condition",
                "conditions": [
                    {"metric": "multiplier_pct", "op": ">=", "value": 200},
                    {"metric": "attribute", "op": "in", "value": ["vocal", "dance"]},
                ],
            }
        ]
        expected = {"remaining_turns", "stamina_pct", "buff:concentration", "multiplier_pct", "attribute"}
        self.assertEqual(COMMON.extract_required_hud_metrics(prof), expected)
        view = strategy_v2.project_profession_view(prof, "集中")
        self.assertEqual(view["required_hud_metrics"], expected)
        self.assertEqual(COMMON.extract_required_hud_metrics(view), expected)

    def test_pure_python_modules_import_without_maa(self):
        script = """
import importlib, importlib.util, pathlib, sys, types
sys.path.insert(0, str(pathlib.Path.cwd()))
class _BlockMaa:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'maa' or fullname.startswith('maa.'):
            raise ImportError(f'blocked {fullname}')
sys.meta_path.insert(0, _BlockMaa())
utils = types.ModuleType('utils')
utils.logger = types.SimpleNamespace(**{k: (lambda *_a, **_kw: None) for k in ('debug', 'info', 'warning', 'error')})
sys.modules['utils'] = utils
for mod_name in (
    'extensions.hif.strategy_v2',
    'extensions.hif.followups',
    'extensions.hif.drink_policy',
    'extensions.hif.card_fallback',
):
    mod = importlib.import_module(mod_name)
    assert mod is not None
action_dir = pathlib.Path('extensions/hif/agent/hif/action').resolve()
pkg_name = 'hif_action_standalone_check'
spec = importlib.util.spec_from_file_location(
    pkg_name, action_dir / '__init__.py', submodule_search_locations=[str(action_dir)],
)
pkg = importlib.util.module_from_spec(spec)
sys.modules[pkg_name] = pkg
common_mod = importlib.import_module(f'{pkg_name}.common')
assert hasattr(common_mod, 'load_strategy_v2')
assert hasattr(common_mod, 'extract_required_hud_metrics')
assert not any(k == 'maa' or k.startswith('maa.') for k in sys.modules)
"""
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")


class TestPureHelperV2Bridges(unittest.TestCase):
    def test_followups_from_v2_supports_steps_and_rich_format(self):
        rules, state = followups.followups_from_v2([
            {
                "id": "seq_steps",
                "name": "国民接脚光",
                "steps": [
                    {"kind": "card", "card_id": 163},
                    {"kind": "drink", "drink_id": 22},
                    {"kind": "card", "card_id": 762},
                ],
                "wait_turns": 3,
                "target_policy": "reserve_first",
                "conditions": [],
            }
        ])
        self.assertIn("国民的アイドル+", rules)
        self.assertEqual(rules["国民的アイドル+"]["targets"], ["脚光+"])
        self.assertEqual(rules["国民的アイドル+"]["drinks"]["waiting"], ["初星黒酢"])
        self.assertFalse(state.ordinary_allowed("脚光+"))

    def test_drink_policy_v2_integer_ids_respect_disabled_ban(self):
        by_id = drink_policy.load_drink_catalog_by_id()
        self.assertEqual(len(by_id), 28)
        # 22=初星黒酢(集中), 19=センブリソーダ, 12=初星ブーストエキス
        idx = drink_policy.choose_fallback_drink_id([19, 12, 22], "集中", disabled_ids=[12])
        self.assertIsNotNone(idx)
        self.assertNotEqual([19, 12, 22][idx], 12)

        kept = drink_policy.rank_keep_drinks_v2(
            [
                {"group": "held", "drink_id": 19},
                {"group": "held", "drink_id": 12},
                {"group": "received", "drink_id": 22},
            ],
            capacity=2,
            keep_drink_ids=[22, 12],
            disabled_drink_ids=[19],
            profession="集中",
        )
        self.assertEqual(kept, {1, 2})

    def test_card_fallback_v2_integer_ids(self):
        meta_by_id = card_fallback.load_card_metadata_by_id()
        self.assertEqual(len(meta_by_id), 490)
        choice = card_fallback.choose_removal_candidate_v2(
            ["わたしだけの思い出+", "思考の基本+"],
            profession="集中",
            priority_card_ids=[816],
        )
        self.assertEqual(choice["index"], 1)

        acq = card_fallback.choose_acquisition_candidate_v2(
            ["思考の基本+", "脚光+"],
            profession="集中",
            priority_card_ids=[762],
        )
        self.assertEqual(acq["index"], 1)

        cpy = card_fallback.choose_copy_candidate_v2(
            ["思考の基本+", "脚光+"],
            profession="集中",
            priority_card_ids=[762],
        )
        self.assertEqual(cpy["index"], 1)


class TestActionModulesConsumeStrategyV2(unittest.TestCase):
    def _write_v2(self, tmp: str, data: dict) -> Path:
        path = Path(tmp) / "strategy_v2.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def test_drinks_deck_shop_schedule_consume_strategy_v2(self):
        cat = strategy_v2.load_catalog()
        custom_cid = next(iter(cat.custom_options_by_card_id))
        custom_name = cat.card_name(custom_cid)
        custom_opt = cat.custom_options_by_card_id[custom_cid][0]

        data = strategy_v2.blank_strategy_v2()
        prof = data["professions"]["集中"]
        prof["schedule"].update({
            "lesson1_attr": "Da",
            "lesson1_category": "集中",
            "lesson2_attr": "Vi",
            "lesson2_category": "不限",
            "sp_priority": ["Vi", "Da", "Vo"],
            "day3_action": "supply",
            "day6_action": "consult",
            "teacher_event": True,
            "lesson_redraw": True,
            "supply_redraw": True,
            "second_swap_mode": "consult_delete",
            "exam1_retry_threshold": 880000,
        })
        prof["schedule"]["custom_shop"].update({
            "enabled": False,
            "interval_heal": True,
            "consult_buy_drink": True,
            "custom_end_buy_drink": True,
            "keep_drink_by_priority": True,
        })
        prof["battle"]["priority_card_ids"] = [816, 762]
        prof["acquisition"]["preferred_card_ids"] = [111]
        prof["acquisition"]["swap_out_card_ids"] = [667]
        prof["acquisition"]["customizations"] = [
            {"card_id": custom_cid, "options": [custom_opt["name"]], "protect_from_swap_out": True},
        ]
        prof["drinks"]["preferred_drink_ids"] = [22, 12]
        prof["drinks"]["keep_drink_ids"] = [12, 22]
        prof["drinks"]["shop_buy_drink_ids"] = [22, 19]
        prof["drinks"]["disabled_drink_ids"] = [19]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = self._write_v2(tmp, data)
            ctx = _DummyContext("集中")
            with hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)):
                # common & produce re-exports
                self.assertEqual(PRODUCE.load_strategy_v2("集中")["battle"]["priority_card_ids"], [816, 762])

                # drinks.py
                self.assertEqual(DRINKS._hif_drink_priority_names(ctx), ["初星黒酢", "ブーストエキス"])
                self.assertEqual(DRINKS._hif_drink_priority_names(ctx, purchase_only=True), ["初星黒酢"])
                self.assertEqual(
                    DRINKS._hif_drink_priority_names(ctx, purchase_only=True, include_disabled=True),
                    ["初星黒酢", "初星スペシャル青汁"],
                )
                self.assertEqual(DRINKS._hif_drink_priority_names(ctx, disabled_only=True), ["初星スペシャル青汁"])
                self.assertTrue(DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()._priority_enabled(ctx))

                # deck.py
                p, prio_names, cust_names = DECK._load_card_fallback_context(ctx)
                self.assertEqual(p, "集中")
                self.assertEqual(prio_names, ["わたしだけの思い出+", "脚光+"])
                self.assertEqual(cust_names, [custom_name])

                swap = DECK.ProduceHIF__ProduceHIFCardSwapAuto()
                self.assertEqual(swap._load_swap_want(ctx), [{"name": "静かな意志+", "card_id": 111}])
                self.assertTrue(swap._teacher_event_enabled(ctx))
                self.assertTrue(swap.redraw_switch_enabled(ctx, swap.LESSON_REDRAW_NODE, "授业"))
                self.assertTrue(swap.redraw_switch_enabled(ctx, swap.SUPPLY_REDRAW_NODE, "支给"))
                self.assertTrue(swap._delete_card_enabled(ctx))
                self.assertFalse(swap._wanted_card_swap_enabled(ctx))

                exch = DECK.ProduceHIF__ProduceHIFExchangeAuto()
                self.assertEqual(exch._replacement_targets(ctx, include_recorded_a=False), ["思考の基本+", "基本"])
                swap_opts = exch._swap_out_options(ctx)
                # protect_from_swap_out=True 必须自动转为 allow_customized=False 保护规则
                self.assertEqual(swap_opts[strategy_v2.canonical_card_base_name(custom_name)], (True, False))

                # shop.py
                consult = SHOP.ProduceHIF__ProduceHIFConsultAuto()
                self.assertTrue(consult._buy_drinks_enabled(ctx))
                self.assertTrue(consult._buy_custom_end_drinks_enabled(ctx))

                custom_auto = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
                custom_auto._load_custom_cards("集中")
                self.assertIn(custom_name, custom_auto.custom_cards)
                self.assertEqual(custom_auto.custom_cards[custom_name]["card_id"], custom_cid)
                self.assertEqual(custom_auto.custom_cards[custom_name]["menu"][0]["id"], custom_opt["id"])
                self.assertEqual(custom_auto.custom_cards[custom_name]["menu"][0]["target"], 1)
                self.assertFalse(custom_auto._customization_enabled(ctx))

                # schedule.py
                ev = SCHEDULE.ProduceHIF__ProduceChooseEventBase()
                self.assertEqual(ev._get_preference(ctx), {"first": "Vi", "second": "Da"})

                lesson = SCHEDULE.ProduceHIF__ProduceHIFLessonAuto()
                self.assertEqual(lesson._read_lesson_attr(ctx, lesson.MAXHIT_NODE["lesson1"]), "Da")
                self.assertEqual(lesson._read_lesson_attr(ctx, lesson.MAXHIT_NODE["lesson2"]), "Vi")

                opt = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto()
                SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._lesson_index = 1
                self.assertEqual(opt._read_category(ctx), "集中")
                SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._lesson_index = 2
                self.assertEqual(opt._read_category(ctx), "不限")

                rechal = SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto()
                self.assertEqual(rechal._read_threshold(ctx), 880000)

                rest = SCHEDULE.ProduceHIF__ProduceHIFRestAuto()
                sched_v2 = rest._v2_schedule(ctx)
                self.assertEqual(sched_v2["day3_action"], "supply")
                self.assertEqual(sched_v2["day6_action"], "consult")

    def test_common_load_strategy_v2_auto_ensure_archives_legacy_v1(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "config" / "hif"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "cards_priority.json").write_text('{"legacy": 1}\n', encoding="utf-8")

            prof_cfg = COMMON.load_strategy_v2("集中", root=tmp, auto_ensure=True)
            self.assertIsNotNone(prof_cfg)
            self.assertIn(816, prof_cfg["battle"]["priority_card_ids"])
            marker = COMMON.read_legacy_archive_marker(tmp)
            self.assertIsNotNone(marker)
            self.assertEqual(marker["legacy_files"], ["cards_priority.json"])
            self.assertFalse((cfg_dir / "cards_priority.json").exists())

    def test_strategy_v2_takes_precedence_and_legacy_flag_only_used_when_v2_inactive(self):
        defaults_path = ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json"
        ctx_no = _DummyContext("集中", nodes={DECK.ProduceHIF__ProduceHIFCardSwapAuto.LESSON_REDRAW_NODE: {"enabled": False}})
        ctx_yes = _DummyContext("集中", nodes={DECK.ProduceHIF__ProduceHIFCardSwapAuto.LESSON_REDRAW_NODE: {"enabled": True}})
        swap = DECK.ProduceHIF__ProduceHIFCardSwapAuto()
        # Schema v2 激活时以 strategy_v2.json 为唯一真源（defaults 中 lesson_redraw=False），不再查询已删旧节点
        with hif_patch("STRATEGY_V2_CONFIG_PATH", str(defaults_path)):
            self.assertFalse(swap.redraw_switch_enabled(ctx_no, swap.LESSON_REDRAW_NODE, "授业"))
            self.assertFalse(swap.redraw_switch_enabled(ctx_yes, swap.LESSON_REDRAW_NODE, "授业"))
        # Schema v2 未激活时，保留旧管线 Flag 回退兼容
        self.assertFalse(swap.redraw_switch_enabled(ctx_no, swap.LESSON_REDRAW_NODE, "授业"))
        self.assertTrue(swap.redraw_switch_enabled(ctx_yes, swap.LESSON_REDRAW_NODE, "授业"))

    def test_protect_from_swap_out_overrides_allow_customized_true(self):
        cat = strategy_v2.load_catalog()
        cid = next(iter(cat.custom_options_by_card_id))
        cname = cat.card_name(cid)
        opt = cat.custom_options_by_card_id[cid][0]
        prof = strategy_v2.blank_profession_strategy("集中")
        prof["acquisition"]["swap_out_options"] = {
            str(cid): {"prefer_uncustomized": False, "allow_customized": True},
        }
        prof["acquisition"]["customizations"] = [
            {"card_id": cid, "options": [opt["name"]], "protect_from_swap_out": True},
        ]
        view = strategy_v2.project_profession_view(prof, "集中", catalog=cat)
        base = strategy_v2.canonical_card_base_name(cname)
        # 保留 prefer_uncustomized=False，但强制覆写 allow_customized=False
        self.assertEqual(view["acquisition"]["swap_out_options"][base], (False, False))

    def test_both_battles_disabled_drinks_sync_into_disabled_set(self):
        data = strategy_v2.blank_strategy_v2()
        prof = data["professions"]["集中"]
        prof["drinks"]["preferred_drink_ids"] = [22, 12, 14]
        prof["drinks"]["shop_buy_drink_ids"] = [22, 12, 14]
        prof["drinks"]["disabled_drink_ids"] = [19]
        prof["drinks"]["battle_rules"] = [
            # 22: 双战均关 -> 同步计入禁用集
            {
                "id": "dr_22",
                "drink_id": 22,
                "trigger": "remaining_turn",
                "turn": 4,
                "first_battle_enabled": False,
                "second_battle_enabled": False,
            },
            # 12: 多条规则其中一条开启二战 -> 不得误计入禁用集
            {
                "id": "dr_12_a",
                "drink_id": 12,
                "trigger": "remaining_turn",
                "turn": 4,
                "first_battle_enabled": False,
                "second_battle_enabled": False,
            },
            {
                "id": "dr_12_b",
                "drink_id": 12,
                "trigger": "remaining_turn",
                "turn": 2,
                "first_battle_enabled": False,
                "second_battle_enabled": True,
            },
            # 14: 缺省 first_battle_enabled 按 True 解释，仅关二战 -> 不计入禁用集
            {
                "id": "dr_14",
                "drink_id": 14,
                "trigger": "remaining_turn",
                "turn": 4,
                "second_battle_enabled": False,
            },
            # 19: 已在 disabled_drink_ids 且双战均关 -> 去重不重复
            {
                "id": "dr_19",
                "drink_id": 19,
                "trigger": "never",
                "first_battle_enabled": False,
                "second_battle_enabled": False,
            },
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(data), [])
        view = strategy_v2.project_profession_view(prof, "集中")
        self.assertEqual(view["drinks"]["disabled_drink_ids"], [19, 22])
        self.assertEqual(view["drinks"]["disabled_drink_names"], ["初星スペシャル青汁", "初星黒酢"])
        self.assertNotIn("初星黒酢", view["drinks"]["protected_drink_names"])

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = self._write_v2(tmp, data)
            ctx = _DummyContext("集中")
            with hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)):
                self.assertEqual(DRINKS._hif_drink_priority_names(ctx), ["ブーストエキス", "センブリソーダ"])
                self.assertEqual(DRINKS._hif_drink_priority_names(ctx, purchase_only=True), ["ブーストエキス", "センブリソーダ"])
                self.assertEqual(
                    DRINKS._hif_drink_priority_names(ctx, disabled_only=True),
                    ["初星スペシャル青汁", "初星黒酢"],
                )

    def test_empty_hud_condition_drink_rule_rejected_and_defensively_projected(self):
        for raw_conds in ([], None):
            cfg = strategy_v2.blank_strategy_v2()
            rule = {"id": "dr_empty", "drink_id": 22, "trigger": "hud_condition"}
            if raw_conds is not None:
                rule["conditions"] = raw_conds
            cfg["professions"]["集中"]["drinks"]["battle_rules"] = [rule]
            errs = strategy_v2.validate_strategy_v2(cfg)
            self.assertTrue(any("hud_condition" in e for e in errs), msg=f"应拒绝空 hud_condition: {errs}")

        # 分享包同样拒绝空条件 hud_condition
        base_pkg = strategy_v2.export_share_package(
            strategy_v2.blank_strategy_v2(), "集中", modules=strategy_v2.ALL_SHARE_MODULES,
        )
        bad_pkg = copy.deepcopy(base_pkg)
        bad_pkg["data"]["drinks"]["battle_rules"] = [
            {"id": "dr_empty", "drink_id": 22, "trigger": "hud_condition", "conditions": []},
        ]
        self.assertTrue(any("hud_condition" in e for e in strategy_v2.validate_share_package(bad_pkg)))

        # 绕过校验直接投影时，防御性地按 never 保留一/二战与限次，绝不退回 default_timing
        prof = strategy_v2.blank_profession_strategy("集中")
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_empty",
                "drink_id": 22,
                "trigger": "hud_condition",
                "conditions": [],
                "first_battle_enabled": False,
                "second_battle_enabled": True,
                "first_battle_max_uses": 1,
            }
        ]
        view = strategy_v2.project_profession_view(prof, "集中")
        projected = view["drinks"]["battle_rules"][0]
        self.assertEqual(projected["trigger"], "never")
        self.assertFalse(projected["first_battle_enabled"])
        self.assertTrue(projected["second_battle_enabled"])
        self.assertEqual(projected["first_battle_max_uses"], 1)

    def test_drink_follow_default_validation_and_projection(self):
        cfg = strategy_v2.blank_strategy_v2()
        prof = cfg["professions"]["集中"]
        prof["drinks"]["default_timing"] = {"mode": "remaining_turn", "turn": 2}
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_22",
                "drink_id": 22,
                "trigger": "remaining_turn",
                "turn": 4,
                "follow_default": True,
                "first_battle_enabled": False,
                "second_battle_enabled": True,
            }
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg), [])
        view = strategy_v2.project_profession_view(prof, "集中")
        self.assertEqual(view["drinks"]["battle_rules"][0]["trigger"], "remaining_turn")
        self.assertEqual(view["drinks"]["battle_rules"][0]["turn"], 2)

        prof["drinks"]["default_timing"] = {"mode": "first_turn"}
        view2 = strategy_v2.project_profession_view(prof, "集中")
        self.assertEqual(view2["drinks"]["battle_rules"][0]["trigger"], "first_turn")
        self.assertNotIn("turn", view2["drinks"]["battle_rules"][0])

        bad = copy.deepcopy(cfg)
        bad["professions"]["集中"]["drinks"]["battle_rules"][0]["follow_default"] = "yes"
        self.assertTrue(any("follow_default" in e for e in strategy_v2.validate_strategy_v2(bad)))

    def test_card_rules_gate_three_state_and_max_uses_contract(self):
        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["battle"]["card_rules"] = [
            {"card_id": 816, "priority_boost": 0, "gate": False, "max_uses_per_battle": 1,
             "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 4}]},
            {"card_id": 762, "priority_boost": 0, "gate": True, "max_uses_per_battle": None,
             "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 3}]},
            {"card_id": 163, "priority_boost": 5, "gate": None,
             "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 5}]},
            {"card_id": 111, "priority_boost": 0,
             "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 2}]},
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg), [])
        view = strategy_v2.project_profession_view(cfg["professions"]["集中"], "集中")
        self.assertIs(view["battle"]["card_rules"][0]["gate"], False)
        self.assertIs(view["battle"]["card_rules"][1]["gate"], True)
        self.assertIsNone(view["battle"]["card_rules"][2]["gate"])
        self.assertNotIn("gate", view["battle"]["card_rules"][3])

        bad_gate = copy.deepcopy(cfg)
        bad_gate["professions"]["集中"]["battle"]["card_rules"][0]["gate"] = "false"
        self.assertTrue(any(".gate" in e for e in strategy_v2.validate_strategy_v2(bad_gate)))

        bad_max = copy.deepcopy(cfg)
        bad_max["professions"]["集中"]["battle"]["card_rules"][0]["max_uses_per_battle"] = 0
        self.assertTrue(any("max_uses_per_battle" in e for e in strategy_v2.validate_strategy_v2(bad_max)))

    def test_legacy_smart_unconfigured_policy_backward_compatible_and_normalized(self):
        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["集中"]["battle"]["unconfigured_card_policy"] = "smart"
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg), [])

        view = strategy_v2.project_profession_view(cfg["professions"]["集中"], "集中")
        self.assertEqual(view["battle"]["unconfigured_card_policy"], "default")

        # 导出与导入均自动归一化为 default，且旧分享包仍通过校验
        exported = strategy_v2.export_share_package(cfg, "集中")
        self.assertEqual(exported["data"]["battle"]["unconfigured_card_policy"], "default")

        legacy_pkg = copy.deepcopy(exported)
        legacy_pkg["data"]["battle"]["unconfigured_card_policy"] = "smart"
        self.assertEqual(strategy_v2.validate_share_package(legacy_pkg, expected_profession="集中"), [])
        imported = strategy_v2.import_share_package(strategy_v2.blank_strategy_v2(), legacy_pkg, target_profession="集中")
        self.assertEqual(imported["professions"]["集中"]["battle"]["unconfigured_card_policy"], "default")

    def test_phase1_hud_metric_boundaries_unchanged(self):
        self.assertEqual(len(strategy_v2.KNOWN_BUFF_METRICS), 6)
        self.assertNotIn("buff:double_card_effect", strategy_v2.KNOWN_BUFF_METRICS)
        self.assertNotIn("additional_card_uses", strategy_v2.FIXED_NUMERIC_METRICS)
        self.assertEqual(
            strategy_v2.FIXED_ENUM_METRICS["pointer_state"],
            frozenset({"full_power", "strong", "preserve"}),
        )


class TestScheduleRevertOptionalFlags(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = strategy_v2.load_catalog()

    def test_blank_and_defaults_omit_revert_flags_and_save_roundtrip_unchanged(self):
        for prof in strategy_v2.PROFESSIONS:
            blank_sched = strategy_v2.blank_profession_strategy(prof)["schedule"]
            self.assertNotIn("revert_random_upgrade", blank_sched, msg=prof)
            self.assertNotIn("revert_random_change", blank_sched, msg=prof)

        defaults_path = ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json"
        defaults_data = json.loads(defaults_path.read_text(encoding="utf-8"))
        self.assertEqual(strategy_v2.validate_strategy_v2(defaults_data, catalog=self.catalog), [])
        for prof, prof_cfg in defaults_data["professions"].items():
            self.assertNotIn("revert_random_upgrade", prof_cfg["schedule"], msg=prof)
            self.assertNotIn("revert_random_change", prof_cfg["schedule"], msg=prof)

        with tempfile.TemporaryDirectory() as tmp:
            rt_path = Path(tmp) / "defaults_rt.json"
            saved = strategy_v2.save_strategy_v2(tmp, defaults_data, path=rt_path, catalog=self.catalog)
            self.assertEqual(saved, defaults_data)
            self.assertEqual(strategy_v2.load_strategy_v2(tmp, path=rt_path, catalog=self.catalog), defaults_data)

    def test_valid_combinations_normalization_and_projection(self):
        cases = [
            ("both_omitted", {}, {}, False, False),
            ("upgrade_only_true", {"revert_random_upgrade": True}, {"revert_random_upgrade": True}, True, False),
            (
                "upgrade_true_change_false",
                {"revert_random_upgrade": True, "revert_random_change": False},
                {"revert_random_upgrade": True},
                True,
                False,
            ),
            ("change_only_true", {"revert_random_change": True}, {"revert_random_change": True}, False, True),
            (
                "upgrade_false_change_true",
                {"revert_random_upgrade": False, "revert_random_change": True},
                {"revert_random_change": True},
                False,
                True,
            ),
            (
                "both_true",
                {"revert_random_upgrade": True, "revert_random_change": True},
                {"revert_random_upgrade": True, "revert_random_change": True},
                True,
                True,
            ),
            (
                "both_false",
                {"revert_random_upgrade": False, "revert_random_change": False},
                {},
                False,
                False,
            ),
        ]
        for label, extra_flags, expected_persisted, expected_up, expected_chg in cases:
            with self.subTest(case=label):
                cfg = strategy_v2.blank_strategy_v2()
                cfg["professions"]["集中"]["schedule"].update(extra_flags)
                cfg_snapshot = copy.deepcopy(cfg)

                self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [])

                # normalize_strategy_v2 不污染源配置，仅保留 True 并省略 False
                normalized = strategy_v2.normalize_strategy_v2(cfg)
                self.assertEqual(cfg, cfg_snapshot)
                norm_sched = normalized["professions"]["集中"]["schedule"]
                for key in ("revert_random_upgrade", "revert_random_change"):
                    if key in expected_persisted:
                        self.assertIs(norm_sched[key], True)
                    else:
                        self.assertNotIn(key, norm_sched)

                # project_profession_view 对原始与归一化配置均产出确定性 bool 且不污染入参
                for src_prof in (cfg["professions"]["集中"], normalized["professions"]["集中"]):
                    src_snap = copy.deepcopy(src_prof)
                    view = strategy_v2.project_profession_view(src_prof, "集中", catalog=self.catalog)
                    self.assertEqual(src_prof, src_snap)
                    self.assertIs(view["schedule"]["revert_random_upgrade"], expected_up)
                    self.assertIs(view["schedule"]["revert_random_change"], expected_chg)

        # 空配置/缺 schedule 投影也必须显式补齐 False
        empty_view = strategy_v2.project_profession_view({}, "集中", catalog=self.catalog)
        self.assertIs(empty_view["schedule"]["revert_random_upgrade"], False)
        self.assertIs(empty_view["schedule"]["revert_random_change"], False)

        # normalize_schedule_optional_flags 直接调用绝不吞掉非布尔 falsy 值，并安全处理非字典
        self.assertEqual(strategy_v2.normalize_schedule_optional_flags(None), {})
        raw_non_bool = {"revert_random_upgrade": 0, "revert_random_change": None, "day3_action": "rest"}
        strategy_v2.normalize_schedule_optional_flags(raw_non_bool)
        self.assertEqual(raw_non_bool, {"revert_random_upgrade": 0, "revert_random_change": None, "day3_action": "rest"})

    def test_save_and_share_roundtrip_normalize_without_mutating_inputs(self):
        cfg = strategy_v2.blank_strategy_v2()
        cfg["professions"]["好调"]["schedule"].update({"revert_random_upgrade": True, "revert_random_change": False})
        cfg["professions"]["集中"]["schedule"].update({"revert_random_upgrade": True, "revert_random_change": True})
        cfg["professions"]["全力"]["schedule"].update({"revert_random_upgrade": False, "revert_random_change": True})
        cfg["professions"]["好印象"]["schedule"].update({"revert_random_upgrade": False, "revert_random_change": False})
        cfg_snapshot = copy.deepcopy(cfg)

        with tempfile.TemporaryDirectory() as tmp:
            saved = strategy_v2.save_strategy_v2(tmp, cfg, catalog=self.catalog)
            self.assertEqual(cfg, cfg_snapshot)

            self.assertIs(saved["professions"]["好调"]["schedule"]["revert_random_upgrade"], True)
            self.assertNotIn("revert_random_change", saved["professions"]["好调"]["schedule"])
            self.assertIs(saved["professions"]["集中"]["schedule"]["revert_random_upgrade"], True)
            self.assertIs(saved["professions"]["集中"]["schedule"]["revert_random_change"], True)
            self.assertNotIn("revert_random_upgrade", saved["professions"]["全力"]["schedule"])
            self.assertIs(saved["professions"]["全力"]["schedule"]["revert_random_change"], True)
            self.assertNotIn("revert_random_upgrade", saved["professions"]["好印象"]["schedule"])
            self.assertNotIn("revert_random_change", saved["professions"]["好印象"]["schedule"])

            reloaded = strategy_v2.load_strategy_v2(tmp, catalog=self.catalog)
            self.assertEqual(reloaded, saved)

            view_hi = strategy_v2.load_profession_view(tmp, "好印象", catalog=self.catalog)
            self.assertIs(view_hi["schedule"]["revert_random_upgrade"], False)
            self.assertIs(view_hi["schedule"]["revert_random_change"], False)

            view_kd = strategy_v2.load_profession_view(tmp, "好调", catalog=self.catalog)
            self.assertIs(view_kd["schedule"]["revert_random_upgrade"], True)
            self.assertIs(view_kd["schedule"]["revert_random_change"], False)

        # export_share_package 归一化 schedule 且不污染源配置
        pkg = strategy_v2.export_share_package(
            cfg, "好调", modules=("battle", "sequences", "schedule"), catalog=self.catalog,
        )
        self.assertEqual(cfg, cfg_snapshot)
        self.assertIs(pkg["data"]["schedule"]["revert_random_upgrade"], True)
        self.assertNotIn("revert_random_change", pkg["data"]["schedule"])
        self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession="好调", catalog=self.catalog), [])

        # import_share_package 归一化显式 False 且不污染目标配置与输入分享包
        raw_pkg = copy.deepcopy(pkg)
        raw_pkg["data"]["schedule"]["revert_random_upgrade"] = False
        raw_pkg["data"]["schedule"]["revert_random_change"] = True
        raw_pkg_snapshot = copy.deepcopy(raw_pkg)
        self.assertEqual(strategy_v2.validate_share_package(raw_pkg, expected_profession="好调", catalog=self.catalog), [])

        dest = strategy_v2.blank_strategy_v2()
        dest["professions"]["好调"]["schedule"]["revert_random_upgrade"] = True
        dest_snapshot = copy.deepcopy(dest)

        imported = strategy_v2.import_share_package(dest, raw_pkg, target_profession="好调", catalog=self.catalog)
        self.assertEqual(dest, dest_snapshot)
        self.assertEqual(raw_pkg, raw_pkg_snapshot)
        self.assertNotIn("revert_random_upgrade", imported["professions"]["好调"]["schedule"])
        self.assertIs(imported["professions"]["好调"]["schedule"]["revert_random_change"], True)

        # 仅导入 battle+sequences 时保留目标原 schedule 开关
        imported_no_sched = strategy_v2.import_share_package(
            dest, raw_pkg, target_profession="好调", modules=("battle", "sequences"), catalog=self.catalog,
        )
        self.assertIs(imported_no_sched["professions"]["好调"]["schedule"]["revert_random_upgrade"], True)
        self.assertNotIn("revert_random_change", imported_no_sched["professions"]["好调"]["schedule"])

    def test_rejects_non_boolean_revert_flags_before_normalization(self):
        invalid_values = [0, 1, None, "true", "false", "", 0.0, [], {}]
        base_pkg = strategy_v2.export_share_package(
            strategy_v2.blank_strategy_v2(),
            "集中",
            modules=("battle", "sequences", "schedule"),
            catalog=self.catalog,
        )
        with tempfile.TemporaryDirectory() as tmp:
            for field in ("revert_random_upgrade", "revert_random_change"):
                for idx, bad_val in enumerate(invalid_values):
                    with self.subTest(field=field, bad_val=bad_val):
                        cfg = strategy_v2.blank_strategy_v2()
                        cfg["professions"]["集中"]["schedule"][field] = bad_val

                        errs = strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog)
                        self.assertTrue(errs, msg=f"应拒绝 {field}={bad_val!r}")
                        self.assertTrue(any(field in e and "布尔" in e for e in errs), msg=errs)

                        bad_path = Path(tmp) / f"bad_{field}_{idx}.json"
                        with self.assertRaises(ValueError):
                            strategy_v2.save_strategy_v2(tmp, cfg, path=bad_path, catalog=self.catalog)
                        self.assertFalse(bad_path.exists())

                        with self.assertRaises(ValueError):
                            strategy_v2.export_share_package(
                                cfg, "集中", modules=("battle", "sequences", "schedule"), catalog=self.catalog,
                            )

                        bad_pkg = copy.deepcopy(base_pkg)
                        bad_pkg["data"]["schedule"][field] = bad_val
                        pkg_errs = strategy_v2.validate_share_package(
                            bad_pkg, expected_profession="集中", catalog=self.catalog,
                        )
                        self.assertTrue(any(field in e and "布尔" in e for e in pkg_errs), msg=pkg_errs)
                        with self.assertRaises(ValueError):
                            strategy_v2.import_share_package(
                                strategy_v2.blank_strategy_v2(),
                                bad_pkg,
                                target_profession="集中",
                                catalog=self.catalog,
                            )


class TestPriorityValuesSchemaV2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = strategy_v2.load_catalog()

    def test_defaults_and_blank_omit_priority_values_and_save_roundtrip_unchanged(self):
        for prof in strategy_v2.PROFESSIONS:
            self.assertNotIn("priority_values", strategy_v2.blank_profession_strategy(prof)["battle"], msg=prof)

        defaults_path = ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json"
        defaults_data = json.loads(defaults_path.read_text(encoding="utf-8"))
        self.assertEqual(strategy_v2.validate_strategy_v2(defaults_data, catalog=self.catalog), [])
        for prof, prof_cfg in defaults_data["professions"].items():
            self.assertNotIn("priority_values", prof_cfg["battle"], msg=prof)
            view = strategy_v2.project_profession_view(prof_cfg, prof, catalog=self.catalog)
            self.assertEqual(view["battle"]["priority_values"], {}, msg=prof)
            self.assertEqual(
                [e["priority"] for e in view["battle"]["priority_entries"]],
                list(range(len(view["battle"]["priority_entries"]))),
                msg=prof,
            )

        with tempfile.TemporaryDirectory() as tmp:
            rt_path = Path(tmp) / "defaults_rt.json"
            saved = strategy_v2.save_strategy_v2(tmp, defaults_data, path=rt_path, catalog=self.catalog)
            self.assertEqual(saved, defaults_data)
            self.assertEqual(strategy_v2.load_strategy_v2(tmp, path=rt_path, catalog=self.catalog), defaults_data)

    def test_validate_priority_values_valid_and_exact_error_messages(self):
        cfg = strategy_v2.blank_strategy_v2()
        battle = cfg["professions"]["集中"]["battle"]
        battle["priority_card_ids"] = [816, 762, 163]
        battle["unknown_priority"] = 11.0
        # 支持空对象、跳号、小数、并列、大于 unknown_priority、容差内浮点整数及合法孤儿 card_id
        for valid_pvals in (
            {},
            {"816": 0, "762": 2.5, "163": 2.5},
            {"816": 2.0, "762": 15, "117": 3},
            {"816": 0.0, "762": 1.0, "163": 2.0},
        ):
            battle["priority_values"] = valid_pvals
            self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=self.catalog), [], msg=valid_pvals)

        prefix = "professions.集中.battle"
        # 非对象
        for bad_obj in ([], None, 123, "816", True):
            bad_cfg = copy.deepcopy(cfg)
            bad_cfg["professions"]["集中"]["battle"]["priority_values"] = bad_obj
            errs = strategy_v2.validate_strategy_v2(bad_cfg, catalog=self.catalog)
            self.assertIn(f"{prefix}.priority_values: 必须是对象", errs, msg=bad_obj)

        # 非规范正整数键（含 "0" / 负数 / 前导零 / +号 / 空白 / 全角 / 非数字 / int键 / 超Int32）
        for bad_key in ("0", "00", "-1", "+816", "0816", " 816", "816 ", "８１６", "abc", "", 816, "2147483648", "1" * 5000):
            bad_cfg = copy.deepcopy(cfg)
            bad_cfg["professions"]["集中"]["battle"]["priority_values"] = {bad_key: 1}
            errs = strategy_v2.validate_strategy_v2(bad_cfg, catalog=self.catalog)
            self.assertIn(f"{prefix}.priority_values.{bad_key}: 键必须是整数 card_id", errs, msg=bad_key)

        # 规范正整数但不在目录中
        bad_id_cfg = copy.deepcopy(cfg)
        bad_id_cfg["professions"]["集中"]["battle"]["priority_values"] = {"999999": 1}
        self.assertIn(
            f"{prefix}.priority_values.999999: 无效 card_id",
            strategy_v2.validate_strategy_v2(bad_id_cfg, catalog=self.catalog),
        )

        # 值非有限非负数字
        for bad_val in (-0.1, -1, True, False, None, "1", [], {}, float("nan"), float("inf"), float("-inf")):
            bad_cfg = copy.deepcopy(cfg)
            bad_cfg["professions"]["集中"]["battle"]["priority_values"] = {"816": bad_val}
            errs = strategy_v2.validate_strategy_v2(bad_cfg, catalog=self.catalog)
            self.assertIn(f"{prefix}.priority_values.816: 必须是非负数字", errs, msg=bad_val)

    def test_normalize_and_sort_priority_values_contract(self):
        # 1. 空表与连续 0..N-1（含浮点整数、1e-9 容差与仅孤儿键）均省略 priority_values
        for battle_in in (
            {"priority_card_ids": [], "priority_values": {"816": 5}},
            {"priority_card_ids": [816, 762], "priority_values": {}},
            {"priority_card_ids": [816, 762], "priority_values": {"816": 0.0, "762": 1.0}},
            {"priority_card_ids": [816, 762], "priority_values": {"816": 1e-10, "762": 1.0 + 5e-10}},
            {"priority_card_ids": [816, 762], "priority_values": {"163": 99}},
        ):
            out = strategy_v2.normalize_priority_values(battle_in)
            self.assertEqual(out, {})
            self.assertNotIn("priority_values", battle_in)

        # 2. 任一卡偏离 idx -> 为全部卡写入显式归一化值（2.0->int 2，2.5->float 2.5，孤儿键剥离）
        battle_custom = {
            "priority_card_ids": [816, 762, 163],
            "priority_values": {"762": 2.0, "163": 2.5, "117": 99},
        }
        out_custom = strategy_v2.normalize_priority_values(battle_custom)
        self.assertEqual(out_custom, {"816": 0, "762": 2, "163": 2.5})
        self.assertIs(type(out_custom["816"]), int)
        self.assertIs(type(out_custom["762"]), int)
        self.assertIs(type(out_custom["163"]), float)
        self.assertEqual(battle_custom["priority_values"], {"816": 0, "762": 2, "163": 2.5})

        # 3. 非法非 dict 不在 normalize 中被静默吞掉
        raw_bad = {"priority_card_ids": [816], "priority_values": "not_a_dict"}
        self.assertEqual(strategy_v2.normalize_priority_values(raw_bad), {})
        self.assertEqual(raw_bad["priority_values"], "not_a_dict")

        # 4. sort_priority_cards_by_values：按 (effective, origIdx) 稳定排序，并列保序、局部缺键不漂移、重排后成 0..N-1 则省略
        b_ties = {
            "priority_card_ids": [816, 762, 163, 117],
            "priority_values": {"816": 5, "762": 2.5, "163": 2.5, "117": 0.0},
        }
        sorted_ties = strategy_v2.sort_priority_cards_by_values(b_ties)
        self.assertEqual(b_ties["priority_card_ids"], [117, 762, 163, 816])
        self.assertEqual(sorted_ties, {"117": 0, "762": 2.5, "163": 2.5, "816": 5})
        self.assertEqual(list(b_ties["priority_values"].keys()), ["117", "762", "163", "816"])

        b_partial = {"priority_card_ids": [816, 762], "priority_values": {"816": 5}}
        strategy_v2.sort_priority_cards_by_values(b_partial)
        self.assertEqual(b_partial["priority_card_ids"], [762, 816])
        self.assertEqual(b_partial["priority_values"], {"762": 1, "816": 5})

        b_becomes_seq = {"priority_card_ids": [816, 762], "priority_values": {"816": 1, "762": 0}}
        self.assertEqual(strategy_v2.sort_priority_cards_by_values(b_becomes_seq), {})
        self.assertEqual(b_becomes_seq["priority_card_ids"], [762, 816])
        self.assertNotIn("priority_values", b_becomes_seq)

    def test_project_save_and_share_roundtrip_with_priority_values(self):
        cfg = strategy_v2.blank_strategy_v2()
        battle = cfg["professions"]["集中"]["battle"]
        battle["priority_card_ids"] = [816, 762, 163]
        battle["priority_values"] = {"816": 15.0, "762": 2.5, "163": 2.5, "117": 99}
        battle["unknown_priority"] = 11.0
        cfg_snapshot = copy.deepcopy(cfg)

        # project_profession_view 读取自定义优先级写入 priority_entries 与归一化 priority_values，不污染入参
        view = strategy_v2.project_profession_view(cfg["professions"]["集中"], "集中", catalog=self.catalog)
        self.assertEqual(cfg, cfg_snapshot)
        self.assertEqual(view["battle"]["priority_values"], {"816": 15, "762": 2.5, "163": 2.5})
        self.assertEqual(
            [(e["card_id"], e["priority"]) for e in view["battle"]["priority_entries"]],
            [(816, 15), (762, 2.5), (163, 2.5)],
        )

        # save_strategy_v2 校验通过后排序并归一化，写盘后重载一致且不污染入参
        with tempfile.TemporaryDirectory() as tmp:
            saved = strategy_v2.save_strategy_v2(tmp, cfg, catalog=self.catalog)
            self.assertEqual(cfg, cfg_snapshot)
            self.assertEqual(saved["professions"]["集中"]["battle"]["priority_card_ids"], [762, 163, 816])
            self.assertEqual(
                saved["professions"]["集中"]["battle"]["priority_values"],
                {"762": 2.5, "163": 2.5, "816": 15},
            )
            reloaded = strategy_v2.load_strategy_v2(tmp, catalog=self.catalog)
            self.assertEqual(reloaded, saved)
            reloaded_view = strategy_v2.load_profession_view(tmp, "集中", catalog=self.catalog)
            self.assertEqual(
                [(e["card_id"], e["priority"]) for e in reloaded_view["battle"]["priority_entries"]],
                [(762, 2.5), (163, 2.5), (816, 15)],
            )

            # 非法 priority_values 拒绝落盘
            bad_cfg = copy.deepcopy(cfg)
            bad_cfg["professions"]["集中"]["battle"]["priority_values"] = {"816": -1}
            bad_path = Path(tmp) / "bad.json"
            with self.assertRaises(ValueError):
                strategy_v2.save_strategy_v2(tmp, bad_cfg, path=bad_path, catalog=self.catalog)
            self.assertFalse(bad_path.exists())

        # 分享包导出/校验/导入无损保留并归一化 priority_values，非法分享包被拒收
        pkg = strategy_v2.export_share_package(cfg, "集中", catalog=self.catalog)
        self.assertEqual(cfg, cfg_snapshot)
        self.assertEqual(pkg["data"]["battle"]["priority_values"], {"816": 15, "762": 2.5, "163": 2.5})
        self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession="集中", catalog=self.catalog), [])

        imported = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(), pkg, target_profession="集中", catalog=self.catalog,
        )
        self.assertEqual(
            imported["professions"]["集中"]["battle"]["priority_values"],
            {"816": 15, "762": 2.5, "163": 2.5},
        )

        # 全连号 0..N-1 分享包导入导出自动省略 priority_values
        seq_pkg = copy.deepcopy(pkg)
        seq_pkg["data"]["battle"]["priority_values"] = {"816": 0.0, "762": 1.0, "163": 2.0}
        self.assertEqual(strategy_v2.validate_share_package(seq_pkg, expected_profession="集中", catalog=self.catalog), [])
        imported_seq = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(), seq_pkg, target_profession="集中", catalog=self.catalog,
        )
        self.assertNotIn("priority_values", imported_seq["professions"]["集中"]["battle"])

        bad_pkg = copy.deepcopy(pkg)
        bad_pkg["data"]["battle"]["priority_values"] = {"0": 1}
        self.assertTrue(
            any("priority_values.0: 键必须是整数 card_id" in e for e in strategy_v2.validate_share_package(bad_pkg, catalog=self.catalog))
        )


if __name__ == "__main__":
    unittest.main()
