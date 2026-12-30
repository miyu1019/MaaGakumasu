"""出牌决策与全部纯 Python 辅助/战斗引擎模块严禁依赖 maa（允许直接依赖已锁入运行包的 cv2）。"""
import sys
import types
import pathlib
import unittest
import importlib
import importlib.util
from unittest.mock import patch

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
HIF_HELPERS_DIR = ROOT / "extensions/hif"
BATTLE_ENGINE_DIR = HIF_HELPERS_DIR / "battle_engine"
ACTION_DIR = ROOT / "extensions/hif/agent/hif/action"

CORE_PURE_HELPER_MODULES: frozenset[str] = frozenset({
    "battle_vision",
    "card_fallback",
    "drink_keep",
    "drink_policy",
    "drink_vision",
    "followups",
    "hud_vision",
    "legacy_instance_converter",
    "legacy_strategy_converter",
    "recovery",
    "run_history",
    "show_screen",
    "strategy_v2",
})


def _discover_zero_maa_module_names() -> tuple[str, ...]:
    names: list[str] = []
    for path in sorted(HIF_HELPERS_DIR.glob("*.py")):
        if path.stem != "__init__":
            names.append(f"extensions.hif.{path.stem}")
    if BATTLE_ENGINE_DIR.is_dir():
        for path in sorted(BATTLE_ENGINE_DIR.rglob("*.py")):
            if path.stem == "__init__":
                continue
            rel = path.relative_to(ROOT).with_suffix("")
            names.append(".".join(rel.parts))
    return tuple(names)


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


def _draw_badge(frame: np.ndarray, roi: tuple[int, int, int, int]) -> None:
    x, y, w, h = roi
    frame[y : y + h, x : x + w] = (40, 60, 220)
    frame[y + 8 : y + h - 8 : 4, x + 8 : x + w - 8 : 4] = (250, 250, 250)


class DecisionStandaloneTest(unittest.TestCase):
    def _fake_utils(self):
        utils = types.ModuleType("utils")
        utils.logger = types.SimpleNamespace(
            **{level: lambda *_a, **_k: None for level in ("debug", "info", "warning", "error")}
        )
        return utils

    def load(self):
        utils = self._fake_utils()
        name = "hif_action_without_maa"
        spec = importlib.util.spec_from_file_location(
            name, ACTION_DIR / "__init__.py", submodule_search_locations=[str(ACTION_DIR)])
        package = importlib.util.module_from_spec(spec)
        blocked = {key: None for key in list(sys.modules) if key == "maa" or key.startswith("maa.")}
        with patch.dict(sys.modules, {"utils": utils, name: package, **blocked}), \
                patch.object(sys, "path", [str(ROOT), *sys.path]), \
                patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
            # Only the package object is registered; __init__ (which registers every action) is not executed.
            return importlib.import_module(f"{name}.battle_decision")

    def test_decision_imports_and_decides_without_maa(self):
        decision = self.load()

        class Probe(decision.BattleDecisionMixin):
            _last_turn_count = 5
            _active_pointer_state = None
            _full_power_value = None
            _extra_turn_read_confirmed = True
            _pending_extra_turns = 0
            _hif_card_types = {}
            _followups = None
            _paired_card = None
            unconfigured_card_preference = {}
            no_extra_turn_keys = set()
            use_conditions = {}
            conditional_priority_rules = {}
            priority_index = {"A": 2, "B": 1}
            unknown_priority = 11
            profession = "集中"

        hand = [{"key": "A", "box": [0, 884, 180, 250], "conf": 0.9},
                {"key": "B", "box": [190, 884, 180, 250], "conf": 0.8},
                {"key": None, "box": [380, 884, 180, 250], "conf": 0.99}]
        self.assertEqual(Probe()._decide(None, hand), {"type": "play", "box": [190, 884, 180, 250], "combo": None, "key": "B"})

    def test_priority_values_gaps_decimals_ties_and_above_unknown_without_maa(self):
        from extensions.hif import hud_vision as hv, strategy_v2

        decision = self.load()

        class Probe(decision.BattleDecisionMixin):
            def __init__(self, profession="集中"):
                self.profession = profession
                self._last_turn_count = 5
                self._active_pointer_state = None
                self._full_power_value = None
                self._extra_turn_read_confirmed = True
                self._pending_extra_turns = 0
                self._hif_card_types = {"眠気": "trouble"}
                self._followups = None
                self._paired_card = None
                self.unconfigured_card_preference = {}
                self.no_extra_turn_keys = set()
                self.use_conditions = {}
                self.conditional_priority_rules = {}
                self.card_hud_rules = {}
                self._sequence_conditions = {}
                self._hud_snapshot = None
                self.priority_index = {}
                self.unknown_priority = 8 if profession == "全力" else 11

        id_map = {1: "A+", 2: "B+", 3: "C+", 4: "D+"}
        # 1. priority_card_ids + priority_values 分支：跳号、小数、并列、> unknown_priority、非法值安全回退 idx
        probe = Probe("集中")
        probe._apply_strategy_v2_battle(
            {
                "priority_card_ids": [1, 2, 3, 4],
                "priority_values": {"1": 2.0, "2": 2.5, "3": 15, "4": float("nan")},
                "unknown_priority": 11,
            },
            card_id_to_key=id_map,
        )
        self.assertEqual(probe.priority_index, {"A+": 2, "B+": 2.5, "C+": 15, "D+": 3})
        self.assertIs(type(probe.priority_index["A+"]), int)

        # 小数排序：A+(2) < B+(2.5) < D+(3)
        hand_frac = [
            {"key": "D+", "box": [0, 884, 160, 240], "conf": 0.99},
            {"key": "B+", "box": [170, 884, 160, 240], "conf": 0.90},
        ]
        self.assertEqual(probe._decide(None, hand_frac)["key"], "B+")

        # > unknown_priority：未配置普通卡(11)与未识别卡(11)均先于 C+(15) 出牌；未配置障碍卡 眠気 仍严格沉底
        hand_vs_unconf = [
            {"key": "C+", "box": [0, 884, 160, 240], "conf": 0.99},
            {"key": "Unconf+", "box": [170, 884, 160, 240], "conf": 0.70},
        ]
        self.assertEqual(probe._decide(None, hand_vs_unconf)["key"], "Unconf+")

        hand_vs_unknown = [
            {"key": "C+", "box": [0, 884, 160, 240], "conf": 0.99},
            {"key": None, "box": [170, 884, 160, 240], "conf": 0.60},
        ]
        self.assertIsNone(probe._decide(None, hand_vs_unknown)["key"])

        hand_vs_trouble = [
            {"key": "C+", "box": [0, 884, 160, 240], "conf": 0.70},
            {"key": "眠気", "box": [170, 884, 160, 240], "conf": 0.99},
        ]
        self.assertEqual(probe._decide(None, hand_vs_trouble)["key"], "C+")

        # 2. 并列优先级在普通职业与全力职业中均为确定性选牌（高 conf 胜出，同 conf 保持手牌先出现者）
        for prof in ("集中", "全力"):
            tie_probe = Probe(prof)
            tie_probe._apply_strategy_v2_battle(
                {
                    "priority_card_ids": [1, 2],
                    "priority_values": {"1": 2.5, "2": 2.5},
                    "unknown_priority": 8 if prof == "全力" else 11,
                },
                card_id_to_key=id_map,
            )
            hand_diff_conf = [
                {"key": "A+", "box": [0, 884, 160, 240], "conf": 0.85},
                {"key": "B+", "box": [170, 884, 160, 240], "conf": 0.95},
            ]
            self.assertEqual(tie_probe._decide(None, hand_diff_conf)["key"], "B+", msg=prof)

            hand_same_conf = [
                {"key": "A+", "box": [0, 884, 160, 240], "conf": 0.90},
                {"key": "B+", "box": [170, 884, 160, 240], "conf": 0.90},
            ]
            self.assertEqual(tie_probe._decide(None, hand_same_conf)["key"], "A+", msg=prof)

        # 3. 经 project_profession_view(priority_entries) 联调与 HUD card_rules 叠加
        cat = strategy_v2.load_catalog()
        prof_cfg = strategy_v2.blank_profession_strategy("集中")
        prof_cfg["battle"]["priority_card_ids"] = [816, 762, 163]
        prof_cfg["battle"]["priority_values"] = {"816": 2, "762": 2.5, "163": 15}
        prof_cfg["battle"]["unknown_priority"] = 11
        prof_cfg["battle"]["card_rules"] = [
            {
                "card_id": 163,
                "gate": False,
                "priority_override": 0.5,
                "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 2}],
            }
        ]
        view = strategy_v2.project_profession_view(prof_cfg, "集中", catalog=cat)
        e2e = Probe("集中")
        e2e._apply_strategy_v2_battle(view["battle"], card_id_to_key=cat.card_id_to_name)
        self.assertEqual(
            e2e.priority_index,
            {"わたしだけの思い出+": 2, "脚光+": 2.5, "国民的アイドル+": 15},
        )
        hand_e2e = [
            {"key": "国民的アイドル+", "box": [0, 884, 160, 240], "conf": 0.98},
            {"key": "Unconf+", "box": [170, 884, 160, 240], "conf": 0.80},
        ]
        e2e._last_turn_count = 5
        e2e._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=5)
        self.assertEqual(e2e._decide(None, hand_e2e)["key"], "Unconf+")
        e2e._last_turn_count = 2
        e2e._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=2)
        self.assertEqual(e2e._decide(None, hand_e2e)["key"], "国民的アイドル+")

    def test_all_pure_python_hif_helpers_import_without_maa(self):
        discovered = _discover_zero_maa_module_names()
        discovered_top = {name.removeprefix("extensions.hif.") for name in discovered if name.count(".") == 2}
        self.assertTrue(CORE_PURE_HELPER_MODULES.issubset(discovered_top), discovered_top)

        utils = self._fake_utils()
        saved_maa = {
            key: sys.modules[key]
            for key in list(sys.modules)
            if key == "maa" or key.startswith("maa.")
        }
        sentinel = object()
        ext_pkg = sys.modules.get("extensions")
        orig_ext_hif = getattr(ext_pkg, "hif", sentinel) if ext_pkg is not None else sentinel
        hif_keys = [k for k in list(sys.modules) if k == "extensions.hif" or k.startswith("extensions.hif.")]
        saved_hif = {k: sys.modules.pop(k) for k in hif_keys}
        try:
            with patch.dict(sys.modules, {"utils": utils, **{k: None for k in saved_maa}}), \
                    patch.object(sys, "path", [str(ROOT), *sys.path]), \
                    patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
                imported = {}
                for mod_name in discovered:
                    mod = importlib.import_module(mod_name)
                    self.assertIsNotNone(mod, mod_name)
                    imported[mod_name] = mod

                frame = np.zeros((1280, 720, 3), dtype=np.uint8)
                self.assertEqual(imported["extensions.hif.drink_keep"].page_rows(frame), [])
                self.assertIsNone(imported["extensions.hif.drink_keep"].scrollbar(frame))
                self.assertFalse(imported["extensions.hif.show_screen"].unrotated_show(frame))
                self.assertEqual(
                    imported["extensions.hif.battle_vision"].detect_custom_badge(frame, [18, 884, 188, 250]),
                    (False, 0),
                )
        finally:
            for k in [k for k in list(sys.modules) if k == "extensions.hif" or k.startswith("extensions.hif.")]:
                sys.modules.pop(k, None)
            sys.modules.update(saved_hif)
            for k in [k for k in list(sys.modules) if k == "maa" or k.startswith("maa.")]:
                sys.modules.pop(k, None)
            sys.modules.update(saved_maa)
            if ext_pkg is not None:
                if orig_ext_hif is sentinel:
                    if hasattr(ext_pkg, "hif"):
                        delattr(ext_pkg, "hif")
                else:
                    setattr(ext_pkg, "hif", orig_ext_hif)

    def test_hud_vision_wave_a_contracts_without_maa(self):
        from extensions.hif import hud_vision as hv

        # 1) 战前 stamina_max 解析（NFKC、三位数、拆框、置信度与非法拦截）
        self.assertEqual(hv.parse_prebattle_stamina_max([{"text": "２８／３５", "confidence": 0.90}]), 35)
        self.assertEqual(hv.parse_prebattle_stamina_max([{"text": "0 / 120", "confidence": 0.80}]), 120)
        self.assertEqual(hv.parse_prebattle_stamina_max([{"text": "♡105/120", "confidence": 0.88}]), 120)
        self.assertEqual(
            hv.parse_prebattle_stamina_max([
                {"text": "28", "confidence": 0.92, "box": [10, 10, 20, 20]},
                {"text": "/40", "confidence": 0.91, "box": [32, 10, 30, 20]},
            ]),
            40,
        )
        self.assertIsNone(hv.parse_prebattle_stamina_max([{"text": "28/35", "confidence": 0.79}]))
        self.assertIsNone(hv.parse_prebattle_stamina_max([{"text": "40/35", "confidence": 0.95}]))
        self.assertIsNone(hv.parse_prebattle_stamina_max([{"text": "0/0", "confidence": 0.95}]))
        self.assertIsNone(hv.parse_prebattle_stamina_max([{"text": "100/1000", "confidence": 0.95}]))
        self.assertIsNone(hv.parse_prebattle_stamina_max([{"text": "35", "confidence": 0.99}]))
        self.assertIsNone(
            hv.parse_prebattle_stamina_max([
                {"text": "28/35", "confidence": 0.95},
                {"text": "28/40", "confidence": 0.95},
            ])
        )

        # 2) 方案 C：buff_absence_ambiguous 与纯侧栏溢出检测
        self.assertEqual(hv.BUFF_ABSENT_MAX_RAW_SCORE, 0.85)
        self.assertFalse(hv.buff_absence_ambiguous(None, 0.94))
        self.assertFalse(hv.buff_absence_ambiguous(0.849, 0.94))
        self.assertTrue(hv.buff_absence_ambiguous(0.85, 0.94))
        self.assertTrue(hv.buff_absence_ambiguous(0.92, 0.94))
        self.assertFalse(hv.buff_absence_ambiguous(0.94, 0.94))
        self.assertTrue(hv.buff_absence_ambiguous(float("nan"), 0.94))

        clean = np.full((1280, 720, 3), 130, dtype=np.uint8)
        # 场上存在无关 Buff（slot 2）但总占槽 < 6 且 slot 6/7 空 -> 未截断
        mid_unmatched = clean.copy()
        _draw_badge(mid_unmatched, (14, 233, 60, 60))
        _draw_badge(mid_unmatched, (14, 356, 60, 60))
        self.assertFalse(hv.detect_buff_sidebar_truncated(mid_unmatched, [[14, 233, 56, 56]]))
        self.assertTrue(hv.is_buff_sidebar_complete(mid_unmatched, [[14, 233, 56, 56]]))

        # 槽 0 指针 + 槽 1..5 共 5 个 Buff：扣除 ignored_boxes 后占槽=5 < 6 且底两槽空 -> 未截断；
        # 若不传 ignored_boxes 则 6 槽全占 -> 截断；槽 6 再占 -> 截断
        six_slots = clean.copy()
        for slot in range(6):
            cy = round(hv.BUFF_SLOT_BASE_Y + slot * hv.BUFF_SLOT_PITCH_Y)
            _draw_badge(six_slots, (14, cy - 30, 60, 60))
        self.assertTrue(hv.detect_buff_sidebar_truncated(six_slots, [[14, 294, 56, 56]]))
        self.assertFalse(
            hv.detect_buff_sidebar_truncated(six_slots, [[14, 294, 56, 56]], ignored_boxes=(hv.POINTER_SLOT_ROI,))
        )
        seven_slots = six_slots.copy()
        cy6 = round(hv.BUFF_SLOT_BASE_Y + 6 * hv.BUFF_SLOT_PITCH_Y)
        _draw_badge(seven_slots, (14, cy6 - 30, 60, 60))
        self.assertTrue(
            hv.detect_buff_sidebar_truncated(seven_slots, [[14, 294, 56, 56]], ignored_boxes=(hv.POINTER_SLOT_ROI,))
        )

        # 3) 4 张 56x56 绿幕指针规格 + box_iou + resolve_pointer_candidates 仲裁
        self.assertEqual(len(hv.POINTER_TEMPLATES), 4)
        self.assertEqual(
            [(t["id"], t["threshold"], t["roi"]) for t in hv.POINTER_TEMPLATES],
            [
                ("stance_strength", 0.94, [0, 232, 84, 68]),
                ("stance_preservation", 0.98, [0, 232, 84, 68]),
                ("stance_full_power", 0.94, [0, 232, 84, 68]),
                ("stance_neutral", 0.93, [0, 210, 84, 90]),
            ],
        )
        self.assertEqual(hv.FULL_POWER_CHARGE_OFFSETS, ((92, 6, 65, 40), (97, 8, 60, 38)))
        self.assertEqual(hv.FULL_POWER_VALUE_FALLBACK_ROI, (108, 238, 65, 46))
        self.assertAlmostEqual(hv.box_iou([16, 235, 56, 56], [16, 235, 56, 56]), 1.0)
        self.assertEqual(hv.box_iou([16, 235, 56, 56], [16, 295, 56, 56]), 0.0)
        self.assertEqual(hv.box_iou(None, [16, 235, 56, 56]), 0.0)

        p_win = hv.resolve_pointer_candidates([
            {"definition": hv.POINTER_TEMPLATES[0], "box": [16, 235, 56, 56], "score": 0.97},
            {"definition": hv.POINTER_TEMPLATES[2], "box": [16, 235, 56, 56], "score": 0.94},
        ])
        self.assertEqual(p_win["state"], "強気")
        self.assertEqual(p_win["canonical_state"], "strong")
        self.assertEqual(p_win["box"], [16, 235, 56, 56])
        self.assertFalse(p_win["ambiguous"])

        # 分差 < 0.025 -> 歧义拒判
        p_amb = hv.resolve_pointer_candidates([
            {"definition": hv.POINTER_TEMPLATES[0], "box": [16, 235, 56, 56], "score": 0.96},
            {"definition": hv.POINTER_TEMPLATES[2], "box": [16, 235, 56, 56], "score": 0.94},
        ])
        self.assertIsNone(p_amb["state"])
        self.assertTrue(p_amb["ambiguous"])

        # stance_neutral：返回 neutral=True 与实测 box，对外 state 保持 None
        p_neutral = hv.resolve_pointer_candidates([
            {"definition": hv.POINTER_TEMPLATES[3], "box": [16, 235, 56, 56], "score": 0.95},
        ])
        self.assertIsNone(p_neutral["state"])
        self.assertTrue(p_neutral["neutral"])
        self.assertEqual(p_neutral["box"], [16, 235, 56, 56])

        # 槽 0 Buff 重叠仲裁：IoU >= 0.45 且 buff_score >= stance_score - 0.025 -> 拒判指针
        p_conflict = hv.resolve_pointer_candidates(
            [{"definition": hv.POINTER_TEMPLATES[0], "box": [16, 235, 56, 56], "score": 0.97}],
            buff_hits=[{"box": [14, 233, 56, 56], "score": 0.945}],
        )
        self.assertIsNone(p_conflict["state"])
        self.assertTrue(p_conflict["ambiguous"])
        self.assertEqual(p_conflict["reason"], "conflicts_with_buff_icon")

        # 槽 0 Buff 分低于 stance_score - 0.025 -> 指针胜出
        p_clear = hv.resolve_pointer_candidates(
            [{"definition": hv.POINTER_TEMPLATES[0], "box": [16, 235, 56, 56], "score": 0.97}],
            buff_hits=[{"box": [14, 233, 56, 56], "score": 0.94}],
        )
        self.assertEqual(p_clear["state"], "強気")
        self.assertFalse(p_clear["ambiguous"])

        # 4) 2 张高价值内用模板 + times 解析 + BattleHudSnapshot 透传（不破 Phase 1 6 项 Buff 契约）
        self.assertEqual(len(hv.SUPPORTED_BUFF_KEYS), 6)
        self.assertEqual(len(hv.HUD_BUFF_TEMPLATES), 9)
        self.assertEqual(hv.HUD_FIXED_BADGE_TEMPLATES[0]["id"], "additional_card_uses")
        self.assertFalse(hv.HUD_FIXED_BADGE_TEMPLATES[0]["sidebar"])
        self.assertEqual(tuple(hv.HUD_FIXED_BADGE_TEMPLATES[0]["roi"]), (0, 720, 95, 130))
        self.assertEqual(hv.HUD_INTERNAL_BUFF_TEMPLATES[0]["id"], "double_card_effect")
        self.assertEqual(hv.HUD_INTERNAL_BUFF_TEMPLATES[0]["format"], "times")

        self.assertEqual(hv.parse_buff_value_tokens([{"text": "1回", "confidence": 0.95}], "times")["value"], 1)
        self.assertEqual(hv.parse_buff_value_tokens([{"text": "2次", "confidence": 0.92}], "times")["value"], 2)
        self.assertIsNone(hv.parse_buff_value_tokens([{"text": "2ターン", "confidence": 0.95}], "times")["value"])
        self.assertTrue(hv.has_incompatible_buff_unit([{"raw_ocr": [{"text": "20%"}]}], "times"))
        self.assertTrue(hv.has_incompatible_buff_unit([{"raw_ocr": [{"text": "2ターン"}]}], "times"))
        self.assertTrue(hv.has_incompatible_buff_unit([{"raw_ocr": [{"text": "2回合"}]}], "times"))
        self.assertFalse(hv.has_incompatible_buff_unit([{"raw_ocr": [{"text": "1回"}]}], "times"))

        snap = hv.BattleHudSnapshot(additional_card_uses=1, double_card_effect=2)
        self.assertEqual(snap.to_dict()["additional_card_uses"], 1)
        self.assertEqual(snap.to_dict()["double_card_effect"], 2)
        restored = hv.BattleHudSnapshot.from_dict(snap.to_dict())
        self.assertEqual(restored.additional_card_uses, 1)
        self.assertEqual(restored.double_card_effect, 2)
        self.assertTrue(hv.validate_hud_condition({"metric": "additional_card_uses", "op": ">=", "value": 1}))
        self.assertTrue(hv.validate_hud_condition({"metric": "buff:double_card_effect", "op": ">=", "value": 1}))

        # 5) 3 个未标定 turns 模板 digits_roi_offset 置 None，5 个 integer 模板保持不变
        by_id = {entry["id"]: entry for entry in hv.HUD_BUFF_TEMPLATES}
        for tid in ("good_condition", "good_condition_inactive", "perfect_condition"):
            self.assertIsNone(by_id[tid]["digits_roi_offset"], tid)
        for tid in ("good_impression", "concentration", "motivation", "enthusiasm", "enthusiasm_inactive"):
            self.assertEqual(by_id[tid]["digits_roi_offset"], (42, 33, 46, 24), tid)

        # 6) resolve_attribute_and_ring 透传 allowed_totals
        seen_kwargs = []

        def fake_ring(_img, _rem, _attr, **kwargs):
            seen_kwargs.append(kwargs)
            return {"remaining_types": [1]}

        with patch.object(hv, "_battle_vision", return_value=types.SimpleNamespace(exam_turn_ring=fake_ring)):
            out = hv.resolve_attribute_and_ring(clean, remaining_turns=9, ocr_attribute=None, allowed_totals=(9, 12))
        self.assertEqual(out["attribute"], "vocal")
        self.assertEqual(seen_kwargs, [{"allow_color_attribute": True, "allowed_totals": (9, 12)}])


if __name__ == "__main__":
    unittest.main()
