"""Wave 3 后端跨模块真实端到端联调测试（不打桩 strategy_v2 / common.load_profession_view / hud_vision / run_history）。"""
from __future__ import annotations

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import hud_vision, run_history, strategy_v2
from tests.test_hif_behavior import COMMON, MODULES, PRODUCE, hif_patch

ENTRY = MODULES["entry_recovery"]


def _make_reco(items=None, *, hit=None):
    results = list(items or [])
    is_hit = bool(results) if hit is None else bool(hit)
    best = results[0] if results else None
    return NS(hit=is_hit, filtered_results=results, all_results=results, best_result=best)


class _RecordingHudContext:
    """最小 MAA 上下文模拟：仅提供截图与按 ROI/模板路由的识别响应，不打桩任何业务模块。"""

    def __init__(self, frame: np.ndarray, *, ocr_by_roi=None, templates=None, nodes=None):
        self.frame = frame
        self.ocr_by_roi = dict(ocr_by_roi or {})
        self.templates = dict(templates or {})
        self.nodes = dict(nodes or {})
        self.calls: list[tuple] = []
        self.clicks: list[tuple[int, int]] = []
        self.overrides: list[dict] = []
        self.tasker = NS(
            stopping=False,
            controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: self.frame)),
                post_click=self._post_click,
            ),
        )

    def _post_click(self, x: int, y: int):
        self.clicks.append((int(x), int(y)))
        return NS(wait=lambda: NS(succeeded=True))

    def get_node_data(self, name: str):
        return self.nodes.get(name)

    def override_pipeline(self, data: dict):
        self.overrides.append(data)

    def clear_hit_count(self, _node: str):
        return None

    def run_recognition(self, node: str, image, pipeline_override=None):
        override = (pipeline_override or {}).get(node, {}) if isinstance(pipeline_override, dict) else {}
        rec_type = override.get("recognition")
        if rec_type == "TemplateMatch":
            tpl = override.get("template")
            self.calls.append(("TemplateMatch", tpl, tuple(override.get("roi") or ())))
            return _make_reco(self.templates.get(tpl, []))
        if rec_type == "OCR":
            roi = tuple(override.get("roi") or ())
            self.calls.append(("OCR", roi, override.get("expected")))
            return _make_reco(self.ocr_by_roi.get(roi, []))
        self.calls.append((node, None, None))
        return _make_reco([])


class Wave3ProduceExportsAndParityTest(unittest.TestCase):
    def test_produce_exports_all_custom_actions_and_wave3_helpers(self):
        action_dir = ROOT / "extensions" / "hif" / "agent" / "hif" / "action"
        discovered: dict[str, list[str]] = {}
        for py_file in sorted(action_dir.glob("*.py")):
            if py_file.name in ("__init__.py", "produce.py"):
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    for dec in node.decorator_list:
                        if isinstance(dec, ast.Call) and getattr(dec.func, "attr", "") == "custom_action":
                            discovered.setdefault(py_file.stem, []).append(node.name)

        self.assertGreaterEqual(sum(len(v) for v in discovered.values()), 30)
        for mod_name, classes in discovered.items():
            module = MODULES[mod_name]
            for cls_name in classes:
                self.assertTrue(hasattr(PRODUCE, cls_name), f"produce.py 缺少动作导出: {cls_name}")
                self.assertIs(getattr(PRODUCE, cls_name), getattr(module, cls_name))

        for helper_name in (
            "STRATEGY_V2_CONFIG_PATH",
            "ensure_strategy_v2",
            "read_legacy_archive_marker",
            "load_strategy_catalog",
            "load_strategy_v2",
            "load_profession_view",
            "extract_required_hud_metrics",
            "get_active_run",
            "get_recall_swap_state",
            "reset_history_session",
            "record_run_event",
        ):
            self.assertTrue(hasattr(PRODUCE, helper_name), f"produce.py 缺少工具导出: {helper_name}")

    def test_strategy_v2_and_hud_vision_validation_parity_and_failsafe(self):
        self.assertEqual(strategy_v2.FIXED_NUMERIC_METRICS, hud_vision.NUMERIC_GAUGE_METRICS)
        self.assertEqual(strategy_v2.FIXED_ENUM_METRICS, hud_vision.ENUM_GAUGE_VALUES)
        self.assertEqual(strategy_v2.KNOWN_BUFF_METRICS, hud_vision.BUFF_METRICS)
        self.assertEqual(strategy_v2.NUMERIC_OPS, hud_vision.NUMERIC_OPS)
        self.assertEqual(strategy_v2.ENUM_OPS, hud_vision.ENUM_OPS)

        matrix = [
            ({"metric": "remaining_turns", "op": "<=", "value": 3}, True),
            ({"metric": "remaining_turns", "op": "<=", "value": 3.5}, False),
            ({"metric": "stamina", "op": "<=", "value": 10}, True),
            ({"metric": "stamina", "op": "<=", "value": 10.5}, False),
            ({"metric": "stamina_pct", "op": "<=", "value": 40.5}, True),
            ({"metric": "stamina_pct", "op": "<=", "value": 101}, False),
            ({"metric": "stamina_pct", "op": ">=", "value": -1}, False),
            ({"metric": "genki", "op": "==", "value": 0}, True),
            ({"metric": "multiplier_pct", "op": ">=", "value": 250}, True),
            ({"metric": "pointer_state", "op": "==", "value": "full_power"}, True),
            ({"metric": "pointer_state", "op": "in", "value": ["strong", "preserve"]}, True),
            ({"metric": "attribute", "op": "not_in", "value": ["vocal"]}, True),
            ({"metric": "buff:concentration", "op": ">=", "value": 1}, True),
            ({"metric": "buff:concentration", "op": ">", "value": 0}, True),
            ({"metric": "buff:concentration", "op": "==", "value": 0}, False),
            ({"metric": "buff:concentration", "op": "!=", "value": 0}, False),
            ({"metric": "buff:concentration", "op": "<=", "value": 0}, False),
            ({"metric": "buff:concentration", "op": "<", "value": 1}, False),
            ({"metric": "buff:concentration", "op": ">=", "value": 0}, False),
            ({"metric": "buff:concentration", "op": ">=", "value": -1}, False),
            ({"metric": "buff:concentration", "op": ">=", "value": 1.5}, False),
            ({"metric": "buff:concentration", "op": "<", "value": 1.5}, False),
            ({"metric": "buff:good_condition", "op": "<=", "value": 3}, True),
            ({"metric": "buff:great_condition", "op": "<", "value": 2}, True),
            ({"metric": "buff:perfect_condition", "op": ">=", "value": 1}, False),
            ({"metric": "buff:motivation", "op": ">=", "value": 1}, False),
        ]
        for cond, expected_valid in matrix:
            v2_ok = not strategy_v2.validate_hud_condition(cond)
            hv_ok = not hud_vision.validate_hud_condition(cond)
            self.assertEqual(v2_ok, expected_valid, msg=f"strategy_v2 校验偏差: {cond}")
            self.assertEqual(hv_ok, expected_valid, msg=f"hud_vision 校验偏差: {cond}")


class Wave3RealBackendIntegrationTest(unittest.TestCase):
    def setUp(self):
        ENTRY.reset_history_session(reset_recall=True)

    def tearDown(self):
        ENTRY.reset_history_session(reset_recall=True)

    def test_real_v1_archive_to_v2_defaults_and_zero_hud_overhead(self):
        """真实 ensure_strategy_v2 归档 v1 后（无任何 v1 文件），ProduceCardsAuto 无桩加载 v2 并保持 0 HUD 开销。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "config" / "hif"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "cards_priority.json").write_text('{"legacy": 1}', encoding="utf-8")
            (cfg_dir / "hif_drink_profiles.json").write_text('{"legacy": 2}', encoding="utf-8")

            status = COMMON.ensure_strategy_v2(root)
            self.assertTrue(status["archived"])
            self.assertEqual(status["status"], "archived_and_initialized")
            self.assertEqual(len(status["metadata"]["legacy_files"]), 2)
            self.assertFalse((cfg_dir / "cards_priority.json").exists())
            self.assertFalse((cfg_dir / "hif_drink_profiles.json").exists())
            self.assertTrue((cfg_dir / "strategy_v2.json").is_file())
            self.assertIsNotNone(COMMON.read_legacy_archive_marker(root))

            with hif_patch("BASE_DIR", str(root)):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._load_config("集中")
                action._load_hif_battle_drink_policy()
                action._load_hif_sequences()

                # 无任何 v1 文件时完整从 strategy_v2.json 投影加载出牌/编排/饮料
                self.assertEqual(action.profession, "集中")
                self.assertEqual(action.priority_index["わたしだけの思い出+"], 0)
                self.assertEqual(action.unknown_priority, 13.0)
                self.assertIn("国民的アイドル+", action._sequences)
                self.assertEqual(action._sequences["国民的アイドル+"]["targets"], ["脚光+"])
                self.assertEqual(action._sequences["国民的アイドル+"]["drinks"]["waiting"], ["初星黒酢"])
                self.assertEqual(action._drink_specific_timings["初星黒酢"], {"mode": "combo_only"})
                self.assertIn("初星スペシャル青汁", action._drink_disabled_names)

                # 默认集中策略含国民/反向检索条件，静态声明 3 项指标，但无关手牌经按手牌过滤后仍保持 0 次识别调用
                v2_prof = COMMON.load_strategy_v2("集中")
                expected_metrics = {"buff:good_condition", "hand_card_count", "remaining_card_uses"}
                self.assertEqual(COMMON.extract_required_hud_metrics(v2_prof), expected_metrics)
                self.assertEqual(action._required_hud_metrics(), expected_metrics)
                unrelated_hand = [{"key": "存在感+", "box": [100, 884, 188, 250]}]
                active_req = action._active_hud_metrics_for_hand(unrelated_hand)
                self.assertEqual(active_req, set())

                ctx = _RecordingHudContext(np.zeros((1280, 720, 3), dtype=np.uint8))
                action._last_turn_count = 6
                action._extra_turn_read_confirmed = True
                action._pending_extra_turns = 0
                snap = action._sample_hud_snapshot(ctx, ctx.frame, required_metrics=active_req)
                self.assertEqual(ctx.calls, [])
                self.assertEqual(snap.remaining_turns, 6)
                self.assertEqual(snap.extra_turn, 0)
                self.assertIsNone(snap.stamina)

    def test_real_strategy_v2_to_produce_cards_auto_lazy_hud_failsafe_and_drinks(self):
        """无桩实测 strategy_v2.json → common.load_profession_view → ProduceCardsAuto 全链路。"""
        cat = strategy_v2.load_catalog()
        cid_kokumin = cat.card_id("国民的アイドル+")
        cid_kyakkou = cat.card_id("脚光+")
        cid_miwaku = cat.card_id("魅惑の視線+")
        cid_omoide = cat.card_id("わたしだけの思い出+")
        did_kurozu = cat.drink_id("初星黒酢")
        did_oolong = cat.drink_id("烏龍茶")
        self.assertTrue(all(isinstance(x, int) for x in (cid_kokumin, cid_kyakkou, cid_miwaku, cid_omoide, did_kurozu, did_oolong)))

        cfg = strategy_v2.blank_strategy_v2()
        prof = cfg["professions"]["集中"]
        prof["battle"]["priority_card_ids"] = [cid_kokumin, cid_kyakkou, cid_miwaku, cid_omoide]
        prof["battle"]["unknown_priority"] = 12
        prof["battle"]["card_rules"] = [
            {
                "card_id": cid_miwaku,
                "priority_boost": None,
                "priority_override": 0,
                "max_uses_per_battle": None,
                "conditions": [{"metric": "multiplier_pct", "op": ">=", "value": 500}],
            },
            {
                "card_id": cid_kyakkou,
                "priority_boost": 5,
                "priority_override": None,
                "max_uses_per_battle": None,
                "conditions": [{"metric": "buff:concentration", "op": ">=", "value": 8}],
            },
            {
                "card_id": cid_omoide,
                "priority_boost": None,
                "priority_override": None,
                "max_uses_per_battle": 1,
                "conditions": [{"metric": "stamina_pct", "op": ">=", "value": 40}],
            },
        ]
        prof["battle"]["play_sequences"] = [
            {
                "id": "seq_hud_combo",
                "name": "高集中衔接",
                "source_card_id": cid_kokumin,
                "target_card_ids": [cid_kyakkou],
                "wait_turns": 2,
                "wait_after_success": False,
                "target_policy": "normal",
                "drinks": {"before": [], "after": [], "waiting": [did_kurozu], "targets": {}},
                "conditions": [{"metric": "buff:concentration", "op": ">=", "value": 6}],
            }
        ]
        prof["drinks"]["preferred_drink_ids"] = [did_kurozu]
        prof["drinks"]["disabled_drink_ids"] = [did_oolong]
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_hud_stamina_conc",
                "drink_id": did_kurozu,
                "trigger": "hud_condition",
                "conditions": [
                    {"metric": "stamina_pct", "op": "<=", "value": 40},
                    {"metric": "buff:concentration", "op": ">=", "value": 5},
                ],
                "retrieve_card_ids": [cid_kyakkou],
                "first_battle_enabled": False,
                "second_battle_enabled": True,
                "max_uses_per_turn": 1,
            }
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=cat), [])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v2_path = root / "config" / "hif" / "strategy_v2.json"
            v2_path.parent.mkdir(parents=True)
            v2_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

            with hif_patch("BASE_DIR", str(root)):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._load_config("集中")
                action._load_hif_battle_drink_policy()
                action._load_hif_sequences()

                expected_metrics = {"multiplier_pct", "buff:concentration", "stamina_pct"}
                self.assertEqual(COMMON.extract_required_hud_metrics(prof), expected_metrics)
                self.assertEqual(action._required_hud_metrics(), expected_metrics)
                action._hud_required_metrics = action._required_hud_metrics()

                # 构造命中 concentration 图标坐标，计算其实际偏移 ROI
                icon_box = [10, 263, 56, 56]
                conc_def = next(t for t in hud_vision.HUD_BUFF_TEMPLATES if t["id"] == "concentration")
                wide_roi_1 = tuple(hud_vision.compute_offset_roi(icon_box, conc_def["roi_offset"]))
                wide_roi_2 = tuple(hud_vision.compute_offset_roi(icon_box, conc_def["second_roi_offset"]))
                frame = np.zeros((1280, 720, 3), dtype=np.uint8)

                # 场景 A（Fail-Safe）：体力未读出且 concentration 图标命中但数值 OCR 全空 -> has_errors=True, buffs_complete=False
                ctx_fail = _RecordingHudContext(
                    frame,
                    ocr_by_roi={
                        tuple(hud_vision.MULTIPLIER_ATTR_ROI): [NS(text="200%", box=[110, 50, 80, 30], score=0.95)],
                    },
                    templates={
                        conc_def["template"]: [NS(box=icon_box, score=0.98)],
                    },
                )
                action._last_turn_count = 6
                action._extra_turn_read_confirmed = True
                action._pending_extra_turns = 0
                snap_fail = action._sample_hud_snapshot(ctx_fail, frame)

                # 惰性采样验证：只查了 concentration 及其 value_family 互斥模板与体力/倍率 ROI，绝不碰元气或其余 7 个无关模板
                conc_eff_def = next(t for t in hud_vision.HUD_BUFF_TEMPLATES if t["id"] == "concentration_effect")
                tpl_calls = [c[1] for c in ctx_fail.calls if c[0] == "TemplateMatch"]
                ocr_rois = {c[1] for c in ctx_fail.calls if c[0] == "OCR"}
                self.assertEqual(tpl_calls, [conc_def["template"], conc_eff_def["template"]])
                self.assertIn(tuple(hud_vision.STAMINA_ROI), ocr_rois)
                self.assertIn(tuple(hud_vision.MULTIPLIER_ATTR_ROI), ocr_rois)
                for genki_roi in hud_vision.GENKI_ROIS:
                    self.assertNotIn(tuple(genki_roi), ocr_rois)

                self.assertIsNone(snap_fail.stamina)
                self.assertIsNone(snap_fail.stamina_pct)
                self.assertEqual(snap_fail.multiplier_pct, 200)
                self.assertEqual(snap_fail.buffs, {})
                self.assertFalse(snap_fail.buffs_complete)

                action._hud_snapshot = snap_fail
                hand_all = [
                    {"key": "国民的アイドル+", "box": [20, 884, 150, 250], "conf": 0.90},
                    {"key": "脚光+", "box": [190, 884, 150, 250], "conf": 0.91},
                    {"key": "魅惑の視線+", "box": [360, 884, 150, 250], "conf": 0.96},
                    {"key": "わたしだけの思い出+", "box": [530, 884, 150, 250], "conf": 0.99},
                ]
                dec_fail = action._decide(ctx_fail, hand_all)
                self.assertEqual(dec_fail["key"], "国民的アイドル+")
                self.assertNotIn("followup_role", dec_fail)
                # 体力未读出时 gate 规则保守拦截 わたしだけの思い出+
                self.assertFalse(action._allowed_by_use_conditions("わたしだけの思い出+"))

                consumed: list[tuple] = []
                action._consume_battle_drinks = lambda _c, wanted, *_a, **_k: (
                    consumed.append((list(wanted), list(action._followup_move_targets or []))) or True
                )
                action.hif_battle_number = 2
                self.assertFalse(action._process_hud_drink_rules(ctx_fail, snap_fail))
                self.assertEqual(consumed, [])

                # 场景 B（正向触发）：体力 15/40 (37.5%)、倍率 200%、集中 10
                frame_b = np.full((1280, 720, 3), 10, dtype=np.uint8)
                ctx_b = _RecordingHudContext(
                    frame_b,
                    ocr_by_roi={
                        tuple(hud_vision.STAMINA_ROI): [NS(text="15/40", box=[582, 210, 54, 30], score=0.98)],
                        tuple(hud_vision.MULTIPLIER_ATTR_ROI): [NS(text="200%", box=[110, 50, 80, 30], score=0.95)],
                        wide_roi_1: [NS(text="10", box=[wide_roi_1[0], wide_roi_1[1], 30, 24], score=0.98)],
                        wide_roi_2: [NS(text="10", box=[wide_roi_2[0], wide_roi_2[1], 30, 24], score=0.98)],
                    },
                    templates={
                        conc_def["template"]: [NS(box=icon_box, score=0.98)],
                    },
                )
                snap_b = action._sample_hud_snapshot(ctx_b, frame_b)
                self.assertEqual(snap_b.stamina, 15)
                self.assertEqual(snap_b.stamina_max, 40)
                self.assertEqual(snap_b.stamina_pct, 37.5)
                self.assertEqual(snap_b.buffs.get("concentration"), 10)
                action._hud_snapshot = snap_b

                # 一战开关关闭 -> 不喝；切到二战 -> 触发并携带 retrieve_card_names=['脚光+']，同回合严格去重
                action.hif_battle_number = 1
                self.assertFalse(action._process_hud_drink_rules(ctx_b, snap_b))
                self.assertEqual(consumed, [])
                action.hif_battle_number = 2
                self.assertTrue(action._process_hud_drink_rules(ctx_b, snap_b))
                self.assertEqual(consumed, [(["初星黒酢"], ["脚光+"])])
                self.assertIsNone(action._followup_move_targets)
                self.assertFalse(action._process_hud_drink_rules(ctx_b, snap_b))

                # 集中=10 触发 脚光+ priority_boost=5（1 - 5 = -4 压过 国民的アイドル+ 0）
                dec_b = action._decide(ctx_b, hand_all)
                self.assertEqual(dec_b["key"], "脚光+")

                # 场景 C：体力 32/40 (80%)、倍率 600%、集中 7
                frame_c = np.full((1280, 720, 3), 20, dtype=np.uint8)
                ctx_c = _RecordingHudContext(
                    frame_c,
                    ocr_by_roi={
                        tuple(hud_vision.STAMINA_ROI): [NS(text="32/40", box=[582, 210, 54, 30], score=0.98)],
                        tuple(hud_vision.MULTIPLIER_ATTR_ROI): [NS(text="600%", box=[110, 50, 80, 30], score=0.95)],
                        wide_roi_1: [NS(text="7", box=[wide_roi_1[0], wide_roi_1[1], 30, 24], score=0.98)],
                        wide_roi_2: [NS(text="7", box=[wide_roi_2[0], wide_roi_2[1], 30, 24], score=0.98)],
                    },
                    templates={
                        conc_def["template"]: [NS(box=icon_box, score=0.98)],
                    },
                )
                snap_c = action._sample_hud_snapshot(ctx_c, frame_c)
                action._hud_snapshot = snap_c
                # 倍率=600% 触发 魅惑の視線+ priority_override=0（置信度 0.96 胜过 国民的アイドル+ 0.90）
                self.assertEqual(action._decide(ctx_c, hand_all)["key"], "魅惑の視線+")
                # 手牌仅剩 国民的アイドル+ 与 脚光+ 时：集中=7 满足编排条件 >=6 但不触发脚光 >=8 提权 -> 开启 followup_role='start'
                dec_combo = action._decide(ctx_c, hand_all[:2])
                self.assertEqual(dec_combo["key"], "国民的アイドル+")
                self.assertEqual(dec_combo.get("followup_role"), "start")
                # 体力 80% >= 40% 放行 わたしだけの思い出+，打出一次后受 max_uses_per_battle=1 限制
                self.assertTrue(action._allowed_by_use_conditions("わたしだけの思い出+"))
                action._card_played_counts["わたしだけの思い出+"] += 1
                self.assertFalse(action._allowed_by_use_conditions("わたしだけの思い出+"))

    def test_real_end_to_end_lifecycle_strategy_v2_battle_and_run_history(self):
        """完整串联 strategy_v2 → LoopReset/RecallSwap/EntryObserve → ProduceCardsAuto → Defeat/Retry/RecordHistory → run_history。"""
        import cv2 as real_cv2

        cat = strategy_v2.load_catalog()
        cid_kyakkou = cat.card_id("脚光+")
        did_kurozu = cat.drink_id("初星黒酢")

        cfg = strategy_v2.blank_strategy_v2()
        prof = cfg["professions"]["集中"]
        prof["battle"]["priority_card_ids"] = [cid_kyakkou]
        prof["drinks"]["preferred_drink_ids"] = [did_kurozu]
        prof["drinks"]["battle_rules"] = [
            {
                "id": "dr_e2e_low_hp",
                "drink_id": did_kurozu,
                "trigger": "hud_condition",
                "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
                "retrieve_card_ids": [cid_kyakkou],
                "first_battle_enabled": True,
                "second_battle_enabled": True,
            }
        ]
        self.assertEqual(strategy_v2.validate_strategy_v2(cfg, catalog=cat), [])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v2_path = root / "config" / "hif" / "strategy_v2.json"
            v2_path.parent.mkdir(parents=True)
            v2_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

            # 深底 + 亮白再挑战按钮胶囊，通过本战2再挑战按钮非置灰亮度检测（拒绝全白平帧）并保存完结截图
            white_frame = np.full((1280, 720, 3), 45, dtype=np.uint8)
            white_frame[1080:1140, 300:420] = 245
            base_nodes = {
                "ProduceHIF__ProduceHIFProfessionFlag": {"max_hit": 2},
                "ProduceHIF__ProduceHIFRecallSwapModeFlag": {"max_hit": 1},
                "ProduceHIF__ProduceHIFFinalDefeatPolicyFlag": {"max_hit": 2},
            }
            argv = NS(task_detail=NS(task_id=901), node_name="ProduceHIF__ProduceLoop", box=[360, 1080, 120, 60])

            with hif_patch("BASE_DIR", str(root)), patch.object(run_history, "cv2", real_cv2):
                # 1) 循环重置开新局 + 选拔回忆首局暂停 + 入口观测进入培育
                ctx_flow = _RecordingHudContext(white_frame, nodes=base_nodes)
                self.assertTrue(PRODUCE.ProduceHIF__ProduceLoopResetAuto().run(ctx_flow, argv))
                self.assertTrue(PRODUCE.ProduceHIF__RecallSwapPauseAuto().run(ctx_flow, argv))
                self.assertIn({"ProduceHIF__RecallSwapPause": {"enabled": False}}, ctx_flow.overrides)
                self.assertTrue(
                    PRODUCE.ProduceHIF__ProduceHIFEntryObserveAuto().run(
                        ctx_flow, NS(task_detail=NS(task_id=901), node_name="ProduceHIF__ProduceHIFEntryObserve")
                    )
                )

                # 2) 本战主循环实跑：真实加载 strategy_v2 → 手牌稳定 → 真实 HUD 采样 → 触发 HUD 用饮 → 出牌 → 结算退出
                battle_frame = np.full((1280, 720, 3), 120, dtype=np.uint8)
                battle_ctx = _RecordingHudContext(
                    battle_frame,
                    ocr_by_roi={
                        tuple(hud_vision.STAMINA_ROI): [NS(text="12/40", box=[582, 210, 54, 30], score=0.98)],
                    },
                    nodes=base_nodes,
                )
                battle_stage = {"played": False, "end_hits": 0}
                original_run_reco = battle_ctx.run_recognition

                def battle_run_reco(node, image, pipeline_override=None):
                    if node == "ProduceHIF__ProduceRecognitionBattleEnd":
                        if battle_stage["played"]:
                            battle_stage["end_hits"] += 1
                            return _make_reco([NS(box=[260, 1100, 200, 80], score=0.99)])
                        return _make_reco([])
                    if node == "ProduceHIF__ProduceRecognitionSkipRound":
                        if battle_stage["played"]:
                            return _make_reco([])
                        return _make_reco([NS(box=[600, 1180, 90, 60], score=0.95)])
                    if node == "ProduceHIF__ProduceRecognitionCards":
                        return _make_reco([NS(label="cards", box=[100, 884, 180, 250], score=0.95)])
                    return original_run_reco(node, image, pipeline_override=pipeline_override)

                battle_ctx.run_recognition = battle_run_reco
                battle_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                hud_drinks_used: list[list[str]] = []
                cards_played: list[list[int]] = []

                battle_action._wait_until_playable = lambda *_a, **_k: True
                battle_action._wait_running = lambda *_a, **_k: True
                battle_action._detect_battle_number = lambda *_a, **_k: (setattr(battle_action, "_last_turn_count", 12) or 2)
                battle_action._read_turn_count = lambda *_a, **_k: 12
                battle_action._handle_move_cards = lambda *_a, **_k: False
                battle_action._is_drink_detail_open = lambda *_a, **_k: False
                battle_action._is_hand_flashing = lambda *_a, **_k: False
                battle_action._identify_card_cached = lambda *_a, **_k: ("脚光+", 0.0)
                battle_action._hif_probe_unknowns = lambda *_a, **_k: False
                e2e_drink_stock = {"初星黒酢": 1}

                def fake_e2e_consume(_c, wanted, *_a, **_k):
                    for drink_name in wanted:
                        if e2e_drink_stock.get(drink_name, 0) > 0:
                            e2e_drink_stock[drink_name] -= 1
                            hud_drinks_used.append(list(wanted))
                            battle_action._last_drink_consume_completed = True
                            if sum(e2e_drink_stock.values()) == 0:
                                battle_action._last_drink_after_count = 0
                                battle_action._drinks_unavailable = True
                                battle_action._drinks_empty_battle_number = battle_action.hif_battle_number
                            return True
                    battle_action._last_drink_consume_completed = True
                    return False

                battle_action._consume_battle_drinks = fake_e2e_consume

                def fake_play(_ctx, box):
                    cards_played.append(list(box))
                    battle_stage["played"] = True
                    battle_action._battle_confirmed_plays += 1
                    return True

                battle_action._play_a_card = fake_play

                with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c: battle_frame):
                    self.assertTrue(
                        battle_action._run_battle(
                            battle_ctx, NS(task_detail=NS(task_id=901), node_name="ProduceHIF__ProduceCards")
                        )
                    )
                self.assertEqual(hud_drinks_used, [["初星黒酢"]])
                self.assertEqual(len(cards_played), 1)
                self.assertEqual(battle_action._card_played_counts["脚光+"], 1)

                # 3) 本战2败退读分 + 自动再挑战 + 最终完结零点击 OCR 采集并原子落盘 run_history.jsonl
                defeat_ctx = _RecordingHudContext(
                    white_frame,
                    ocr_by_roi={
                        tuple(ENTRY._DEFEAT_SCORE_ROI): [
                            NS(text="654,321", box=[260, 500, 140, 32], score=0.97),
                            NS(text="ログ", box=[620, 500, 64, 32], score=0.98),
                        ],
                        tuple(ENTRY._RETRY_COUNT_ROI): [
                            NS(text="あと1回", box=[360, 1060, 120, 40], score=0.97),
                        ],
                    },
                    nodes=base_nodes,
                )
                with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c: white_frame):
                    self.assertTrue(
                        PRODUCE.ProduceHIF__ProduceHIFDefeatObserveAuto().run(
                            defeat_ctx,
                            NS(task_detail=NS(task_id=901), node_name="ProduceHIF__ProduceHIFDefeatObserve", box=[300, 1080, 120, 60]),
                        )
                    )
                    self.assertTrue(
                        PRODUCE.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                            defeat_ctx,
                            NS(task_detail=NS(task_id=901), node_name="ProduceHIF__ProduceHIFDefeatRetry", box=[300, 1080, 120, 60]),
                        )
                    )

                finish_ctx = _RecordingHudContext(
                    white_frame,
                    ocr_by_roi={
                        tuple(ENTRY._SETTLEMENT_OCR_ROI): [
                            NS(text="最終評価", box=[200, 200, 160, 40], score=0.98),
                            NS(text="SS+", box=[300, 260, 90, 60], score=0.99),
                            NS(text="18,450", box=[280, 360, 160, 48], score=0.99),
                        ]
                    },
                    nodes=base_nodes,
                )
                with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c: white_frame):
                    self.assertTrue(
                        PRODUCE.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                            finish_ctx,
                            NS(task_detail=NS(task_id=901), node_name="ProduceHIF__ProduceHIFRecordHistory"),
                        )
                    )

            # 4) 核验原子持久化结果、截图落盘、聚合统计与 CSV 导出
            records = run_history.load_run_history(root=root)
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual(rec["profession"], "集中")
            self.assertEqual(rec["outcome"], "win")
            self.assertEqual(rec["rank"], "SS+")
            self.assertEqual(rec["final_score"], 18450)
            self.assertEqual(rec["exam2_score"], 654321)
            self.assertEqual(rec["exam2_retries"], 1)
            event_kinds = [e["kind"] for e in rec["events"]]
            self.assertEqual(event_kinds, ["recall_swap_pause", "exam2_defeat", "exam2_retry"])
            self.assertIsNotNone(rec["finish_screenshot"])
            self.assertTrue((root / "data" / "hif" / rec["finish_screenshot"]).is_file())
            self.assertEqual(list((root / "data" / "hif").glob("*.tmp")), [])

            summary = run_history.summarize_history(records)
            self.assertEqual(summary["total_runs"], 1)
            self.assertEqual(summary["win_count"], 1)
            self.assertEqual(summary["final_score_max"], 18450)
            self.assertEqual(summary["exam2_score_max"], 654321)
            self.assertEqual(summary["exam2_retry_rate"], 1.0)
            self.assertEqual(summary["rank_distribution"], {"SS+": 1})
            csv_text = run_history.export_history_csv(records)
            self.assertIn("SS+", csv_text)
            self.assertIn("18450", csv_text)


if __name__ == "__main__":
    unittest.main()
