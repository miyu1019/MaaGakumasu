"""HIF 按需惰性 HUD 实时观测与条件策略引擎回归测试。

覆盖范围：
1. hud_vision / battle_vision / battle_decision 严格零 maa 导入；
2. 核心 6 职业绿幕 Buff 模板文件完整性与 SHA-256 核对；
3. 零条件 0 额外 OCR/模板采样开销与按需最小化采样；
4. 固定仪表全比较符 + None 保守 False；
5. 左侧可滚出 Buff 栏 Fail-Safe（拒绝 == 0 / != 0 / <= 0 / < 0 / < 1 / >= 0，未见且 not buffs_complete 一律 False）；
6. 绝对倍率 multiplier_pct 防止首回合 200% 假阳性；
7. 08ca400 宽框数字+状态名粘连检测与窄框 digits_roi_offset 高置信复核 + bc24af9 容错；
8. 左侧栏满格/截断检测与 buffs_complete 正确置位；
9. strategy_v2 card_rules（priority_boost / max_uses_per_battle / gate）与 play_sequences HUD 条件；
10. HUD 条件用饮严格在手牌稳定后执行、(turn, rule_id) 同回合去重、以及 _drink_absent_names 安全红线。
"""
import sys
import json
import hashlib
import pathlib
import tempfile
import unittest
import importlib
import importlib.util
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from test_hif_behavior import COMMON, MODULES, PRODUCE

SHOP = MODULES["shop"]
ENTRY = MODULES["entry_recovery"]
SCHEDULE = MODULES["schedule"]

ROOT = pathlib.Path(__file__).resolve().parents[1]
ACTION_DIR = ROOT / "extensions/hif/agent/hif/action"
RESOURCE_ROOT = ROOT / "assets/resource" if (ROOT / "assets/resource").is_dir() else ROOT / "resource"
HUD_BUFFS_DIR = RESOURCE_ROOT / "base/image/hif/hud_buffs"


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


def _make_reco(results=None, *, hit=None, all_results=None, best_result=None):
    filtered = list(results or [])
    if hit is None:
        hit = bool(filtered or best_result)
    return SimpleNamespace(
        hit=hit,
        filtered_results=filtered,
        all_results=list(all_results) if all_results is not None else filtered,
        best_result=best_result or (filtered[0] if filtered else None),
    )


def _draw_fake_buff_badge(image: np.ndarray, roi: tuple[int, int, int, int]) -> None:
    """在指定槽位绘制高对比度彩色徽标，用于测试左侧 Buff 栏截断/满格检测。"""
    x, y, w, h = roi
    image[y : y + h, x : x + w] = (40, 60, 220)
    image[y + 8 : y + h - 8 : 4, x + 8 : x + w - 8 : 4] = (250, 250, 250)


class HudVisionPureAndFailSafeTest(unittest.TestCase):
    def test_zero_maa_import_for_hud_vision_battle_vision_and_battle_decision(self):
        utils = SimpleNamespace(
            logger=SimpleNamespace(**{lvl: lambda *_a, **_k: None for lvl in ("debug", "info", "warning", "error")})
        )
        utils_mod = type(sys)("utils")
        utils_mod.logger = utils.logger
        pkg_name = "hif_action_hud_no_maa"
        spec = importlib.util.spec_from_file_location(
            pkg_name, ACTION_DIR / "__init__.py", submodule_search_locations=[str(ACTION_DIR)],
        )
        package = importlib.util.module_from_spec(spec)
        blocked = {key: None for key in list(sys.modules) if key == "maa" or key.startswith("maa.")}
        isolated = {
            "utils": utils_mod,
            pkg_name: package,
            **blocked,
        }
        sentinel = object()
        hif_pkg = sys.modules.get("extensions.hif")
        target_attrs = ("hud_vision", "battle_vision")
        orig_attrs = {
            attr: (getattr(hif_pkg, attr, sentinel) if hif_pkg is not None else sentinel)
            for attr in target_attrs
        }
        saved_mods = {
            f"extensions.hif.{attr}": sys.modules.pop(f"extensions.hif.{attr}", None)
            for attr in target_attrs
        }
        try:
            with patch.dict(sys.modules, isolated), \
                    patch.object(sys, "path", [str(ROOT), *sys.path]), \
                    patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
                hv = importlib.import_module("extensions.hif.hud_vision")
                bv = importlib.import_module("extensions.hif.battle_vision")
                bd = importlib.import_module(f"{pkg_name}.battle_decision")
        finally:
            for key, mod in saved_mods.items():
                if mod is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = mod
            pkg = hif_pkg if hif_pkg is not None else sys.modules.get("extensions.hif")
            if pkg is not None:
                for attr, orig in orig_attrs.items():
                    if orig is sentinel:
                        if hasattr(pkg, attr):
                            delattr(pkg, attr)
                    else:
                        setattr(pkg, attr, orig)

        snap = hv.BattleHudSnapshot(remaining_turns=2, stamina=16, stamina_max=40, multiplier_pct=700, buffs={"concentration": 12})
        self.assertEqual(snap.stamina_pct, 40.0)
        self.assertTrue(hv.evaluate_condition({"metric": "stamina_pct", "op": ">=", "value": 40}, snap))
        self.assertTrue(callable(bv.exam_turn_ring))

        class Probe(bd.BattleDecisionMixin):
            _last_turn_count = 2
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
            priority_index = {"A": 5, "B": 2}
            unknown_priority = 11
            profession = "集中"
            _hud_snapshot = snap
            card_hud_rules = {
                "A": [{"priority_boost": 4, "conditions": [{"metric": "buff:concentration", "op": ">=", "value": 10}]}]
            }

        hand = [
            {"key": "A", "box": [0, 884, 180, 250], "conf": 0.9},
            {"key": "B", "box": [190, 884, 180, 250], "conf": 0.95},
        ]
        self.assertEqual(Probe()._decide(None, hand)["key"], "A")

    def test_extracted_buff_templates_exist_with_pinned_sha256_and_provenance(self):
        from extensions.hif import hud_vision as hv

        self.assertEqual(hv.HUD_BUFF_TEMPLATE_SOURCE_COMMIT, "fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d")
        self.assertEqual(len(hv.HUD_BUFF_TEMPLATES), 9)
        for entry in hv.HUD_BUFF_TEMPLATES:
            rel = entry["template"]
            self.assertTrue(rel.startswith("hif/hud_buffs/"))
            path = RESOURCE_ROOT / "base/image" / rel
            self.assertTrue(path.is_file(), f"缺少模板文件: {path}")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(digest, entry["template_sha256"], f"SHA-256 不一致: {rel}")
            self.assertTrue(entry["green_mask"])
            self.assertEqual(entry["method"], 10001)
            self.assertIn("digits_roi_offset", entry)
        readme = (HUD_BUFFS_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d", readme)
        self.assertIn("1280×720 240DPI", readme)
        self.assertIn("concentration_effect.png", readme)

    def test_fixed_gauges_all_operators_and_none_failsafe(self):
        from extensions.hif import hud_vision as hv

        snap = hv.BattleHudSnapshot(
            remaining_turns=3,
            stamina=20,
            stamina_max=50,
            genki=15,
            full_power=7,
            pointer_state="全力",      # 自动归一化为 full_power
            extra_turn=1,
            multiplier_pct=700,
            attribute="Vo",          # 自动归一化为 vocal
        )
        self.assertEqual(snap.stamina_pct, 40.0)
        self.assertEqual(snap.pointer_state, "full_power")
        self.assertEqual(snap.attribute, "vocal")

        numeric_cases = [
            ({"metric": "remaining_turns", "op": "<", "value": 4}, True),
            ({"metric": "remaining_turns", "op": "<", "value": 3}, False),
            ({"metric": "remaining_turns", "op": "<=", "value": 3}, True),
            ({"metric": "stamina", "op": "==", "value": 20}, True),
            ({"metric": "stamina_max", "op": "!=", "value": 40}, True),
            ({"metric": "stamina_pct", "op": ">=", "value": 40}, True),
            ({"metric": "stamina_pct", "op": ">", "value": 40}, False),
            ({"metric": "genki", "op": ">=", "value": 15}, True),
            ({"metric": "full_power", "op": ">", "value": 6}, True),
            ({"metric": "extra_turn", "op": "==", "value": 1}, True),
            ({"metric": "multiplier_pct", "op": ">=", "value": 700}, True),
        ]
        for cond, expected in numeric_cases:
            self.assertEqual(hv.validate_hud_condition(cond), [], f"合法条件误报: {cond}")
            self.assertIs(hv.evaluate_condition(cond, snap), expected, f"求值不符: {cond}")

        enum_cases = [
            ({"metric": "pointer_state", "op": "==", "value": "full_power"}, True),
            ({"metric": "pointer_state", "op": "!=", "value": "preserve"}, True),
            ({"metric": "pointer_state", "op": "in", "value": ["full_power", "strong"]}, True),
            ({"metric": "pointer_state", "op": "not_in", "value": ["strong", "preserve"]}, True),
            ({"metric": "attribute", "op": "==", "value": "vocal"}, True),
            ({"metric": "attribute", "op": "!=", "value": "vocal"}, False),
            ({"metric": "attribute", "op": "in", "value": ["vocal", "dance"]}, True),
            ({"metric": "attribute", "op": "not_in", "value": ["vocal", "visual"]}, False),
        ]
        for cond, expected in enum_cases:
            self.assertEqual(hv.validate_hud_condition(cond), [], f"合法枚举条件误报: {cond}")
            self.assertIs(hv.evaluate_condition(cond, snap), expected, f"枚举求值不符: {cond}")

        # 固定仪表为 None 时，包含 != 与 not_in 在内的所有运算符均必须保守返回 False
        empty = hv.BattleHudSnapshot()
        for op in ("<", "<=", "==", "!=", ">=", ">"):
            self.assertFalse(hv.evaluate_condition({"metric": "stamina", "op": op, "value": 10}, empty))
            self.assertFalse(hv.evaluate_condition({"metric": "multiplier_pct", "op": op, "value": 200}, empty))
        for op, val in (("==", "vocal"), ("!=", "vocal"), ("in", ["vocal"]), ("not_in", ["dance"])):
            self.assertFalse(hv.evaluate_condition({"metric": "attribute", "op": op, "value": val}, empty))
        for op, val in (("==", "full_power"), ("!=", "strong"), ("in", ["preserve"]), ("not_in", ["preserve"])):
            self.assertFalse(hv.evaluate_condition({"metric": "pointer_state", "op": op, "value": val}, empty))

    def test_left_sidebar_buff_failsafe_rejects_zero_and_never_assumes_unseen_is_zero(self):
        from extensions.hif import hud_vision as hv

        # 1) 静态校验必须拒绝所有零值/缺失等价写法
        forbidden = [
            {"metric": "buff:concentration", "op": "==", "value": 0},
            {"metric": "buff:concentration", "op": "!=", "value": 0},
            {"metric": "buff:concentration", "op": "<=", "value": 0},
            {"metric": "buff:concentration", "op": "<", "value": 0},
            {"metric": "buff:concentration", "op": "<", "value": 1},
            {"metric": "buff:concentration", "op": ">=", "value": 0},
            {"metric": "buff:good_condition", "op": ">=", "value": -1},
            {"metric": "buff:concentration", "op": ">=", "value": True},
        ]
        snap_complete = hv.BattleHudSnapshot(buffs={}, buffs_complete=True)
        snap_incomplete = hv.BattleHudSnapshot(buffs={}, buffs_complete=False)
        for cond in forbidden:
            errors = hv.validate_hud_condition(cond)
            self.assertTrue(errors, f"必须拒绝的左侧 Buff 零值条件未报错: {cond}")
            # 即使绕过配置加载直接送入 evaluate_condition，无论 buffs_complete 为何都必须返回 False
            self.assertFalse(hv.evaluate_condition(cond, snap_incomplete), f"非法条件不应触发(incomplete): {cond}")
            self.assertFalse(hv.evaluate_condition(cond, snap_complete), f"非法条件不应触发(complete): {cond}")

        # 2) 未在 snapshot.buffs 中且 buffs_complete=False：无论合法运算符为何一律返回 False
        valid_ops = [
            {"metric": "buff:concentration", "op": "<=", "value": 5},
            {"metric": "buff:concentration", "op": "<", "value": 5},
            {"metric": "buff:concentration", "op": "!=", "value": 3},
            {"metric": "buff:concentration", "op": "==", "value": 3},
            {"metric": "buff:concentration", "op": ">=", "value": 1},
            {"metric": "buff:concentration", "op": ">", "value": 0},
        ]
        for cond in valid_ops:
            self.assertEqual(hv.validate_hud_condition(cond), [], f"合法 Buff 条件误报: {cond}")
            self.assertFalse(
                hv.evaluate_condition(cond, snap_incomplete),
                f"buffs_complete=False 时未见 Buff 绝不能判 0 或触发: {cond}",
            )

        # 3) 确识在屏时（即使 buffs_complete=False），正向检出 >= N 与确识且 <= N 均正常工作
        snap_visible = hv.BattleHudSnapshot(buffs={"concentration": 4}, buffs_complete=False)
        self.assertTrue(hv.evaluate_condition({"metric": "buff:concentration", "op": ">=", "value": 4}, snap_visible))
        self.assertTrue(hv.evaluate_condition({"metric": "buff:concentration", "op": "<=", "value": 5}, snap_visible))
        self.assertTrue(hv.evaluate_condition({"metric": "buff:concentration", "op": "<", "value": 5}, snap_visible))
        self.assertFalse(hv.evaluate_condition({"metric": "buff:concentration", "op": ">=", "value": 5}, snap_visible))

        # 4) 仅当 buffs_complete=True 时，合法上限条件（如 <= 5）可将已证实未在屏的 Buff 按 0 求值
        self.assertTrue(hv.evaluate_condition({"metric": "buff:concentration", "op": "<=", "value": 5}, snap_complete))
        self.assertFalse(hv.evaluate_condition({"metric": "buff:concentration", "op": ">=", "value": 1}, snap_complete))

    def test_absolute_multiplier_pct_prevents_turn1_false_positive(self):
        from extensions.hif import hud_vision as hv

        turn1_tokens = [{"text": "ボーカル", "confidence": 0.96}, {"text": "200%", "confidence": 0.95}]
        turn9_tokens = [{"text": "ボーカル", "confidence": 0.96}, {"text": "750%", "confidence": 0.95}]
        no_percent_tokens = [{"text": "750", "confidence": 0.99}]

        self.assertEqual(hv.parse_multiplier_pct(turn1_tokens), 200)
        self.assertEqual(hv.parse_multiplier_pct(turn9_tokens), 750)
        self.assertIsNone(hv.parse_multiplier_pct(no_percent_tokens))

        rule = {"metric": "multiplier_pct", "op": ">=", "value": 700}
        turn1_snap = hv.BattleHudSnapshot(
            remaining_turns=12,
            multiplier_pct=hv.parse_multiplier_pct(turn1_tokens),
            attribute=hv.parse_attribute_tokens(turn1_tokens),
        )
        turn9_snap = hv.BattleHudSnapshot(
            remaining_turns=4,
            multiplier_pct=hv.parse_multiplier_pct(turn9_tokens),
            attribute=hv.parse_attribute_tokens(turn9_tokens),
        )
        self.assertFalse(hv.evaluate_condition(rule, turn1_snap))
        self.assertTrue(hv.evaluate_condition(rule, turn9_snap))

    def test_08ca400_narrow_box_anti_gluing_and_bc24af9_turns_tolerance(self):
        from extensions.hif import hud_vision as hv

        # 1) 宽框干净时直接采信，不调用窄框
        narrow_calls = []
        clean = hv.resolve_buff_number_views(
            [[{"text": "12", "confidence": 0.94}], [{"text": "12", "confidence": 0.92}]],
            "integer",
            narrow_reader=lambda: narrow_calls.append(1) or [],
        )
        self.assertEqual(clean["value"], 12)
        self.assertFalse(clean["narrow_checked"])
        self.assertEqual(narrow_calls, [])

        # 2) 宽框数字与状态名粘连（如 '12好印象' / '8やる気'），窄框一致且 conf >= 0.90 才采信
        glued_wide = [[{"text": "12好印象", "confidence": 0.85}], [{"text": "12好印象", "confidence": 0.80}]]
        accepted = hv.resolve_buff_number_views(
            glued_wide,
            "integer",
            narrow_reader=lambda: [{"text": "12", "confidence": 0.95}],
        )
        self.assertEqual(accepted["value"], 12)
        self.assertTrue(accepted["narrow_checked"])

        # 窄框置信度低于 0.90 -> 拒绝
        low_conf = hv.resolve_buff_number_views(
            glued_wide,
            "integer",
            narrow_reader=lambda: [{"text": "12", "confidence": 0.88}],
        )
        self.assertIsNone(low_conf["value"])
        self.assertTrue(low_conf["narrow_checked"])

        # 窄框数值与宽框前缀不一致 -> 拒绝
        mismatch = hv.resolve_buff_number_views(
            glued_wide,
            "integer",
            narrow_reader=lambda: [{"text": "15", "confidence": 0.98}],
        )
        self.assertIsNone(mismatch["value"])
        self.assertTrue(mismatch["narrow_checked"])

        # 3) 宽框两视图分歧 -> 触发窄框核验
        conflict_ok = hv.resolve_buff_number_views(
            [[{"text": "12", "confidence": 0.90}], [{"text": "2", "confidence": 0.85}]],
            "integer",
            narrow_reader=lambda: [{"text": "12", "confidence": 0.96}],
        )
        self.assertEqual(conflict_ok["value"], 12)
        self.assertTrue(conflict_ok["narrow_checked"])

        # 4) 冲突单位（如 integer 槽读出 '%' 或 'ターン'）直接拒绝且不走窄框
        unit_conflict_calls = []
        unit_bad = hv.resolve_buff_number_views(
            [[{"text": "20%", "confidence": 0.95}]],
            "integer",
            narrow_reader=lambda: unit_conflict_calls.append(1) or [{"text": "20", "confidence": 0.99}],
        )
        self.assertIsNone(unit_bad["value"])
        self.assertEqual(unit_bad["reason"], "value_unit_conflict")
        self.assertEqual(unit_conflict_calls, [])

        # 5) bc24af9 容错：ターン / ターノ / 夕ーン
        for text in ("3ターン", "3ターノ", "3夕ーン", "3回合"):
            parsed = hv.parse_buff_value_tokens([{"text": text, "confidence": 0.93}], "turns")
            self.assertEqual(parsed["value"], 3, f"bc24af9 容错失败: {text}")

    def test_buff_sidebar_truncation_and_cv2_none_degradation(self):
        from extensions.hif import hud_vision as hv

        clean_frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        top_boxes = [[14, 233, 56, 56], [14, 294, 56, 56]]
        with patch.object(hv, "cv2", None):
            self.assertFalse(hv.detect_buff_sidebar_truncated(clean_frame, top_boxes))
            self.assertTrue(hv.is_buff_sidebar_complete(clean_frame, top_boxes))
            self.assertFalse(hv.is_buff_sidebar_complete(clean_frame, top_boxes, ambiguous=True))
            self.assertFalse(hv.is_buff_sidebar_complete(clean_frame, top_boxes, has_errors=True))
            # 非法图像或非 720×1280 分辨率保守判为不完整
            self.assertFalse(hv.is_buff_sidebar_complete(None, top_boxes))
            self.assertFalse(hv.is_buff_sidebar_complete(np.zeros((100, 100, 3), dtype=np.uint8), top_boxes))

            # 满 6 格（safe_limit=6）或匹配框底边 y+h>=680 -> truncated；槽 5 内框不截断
            six_boxes = [[14, 233 + i * 61, 56, 56] for i in range(6)]
            self.assertTrue(hv.detect_buff_sidebar_truncated(clean_frame, six_boxes))
            self.assertFalse(hv.is_buff_sidebar_complete(clean_frame, six_boxes))
            self.assertFalse(hv.detect_buff_sidebar_truncated(clean_frame, [[14, 542, 56, 56]]))
            self.assertTrue(hv.detect_buff_sidebar_truncated(clean_frame, [[14, 601, 56, 56]]))
            self.assertTrue(hv.detect_buff_sidebar_truncated(clean_frame, [[14, 650, 56, 56]]))
            self.assertTrue(hv.detect_buff_sidebar_truncated(clean_frame, [[14, 730, 56, 56]]))

            # slot 6 / slot 7 有未注册高对比图标 -> 即使 matched_boxes 只有 2 个也判截断
            for slot_roi in ((14, 601, 60, 60), (14, 663, 60, 60)):
                occupied_frame = clean_frame.copy()
                _draw_fake_buff_badge(occupied_frame, slot_roi)
                self.assertTrue(hv.detect_buff_sidebar_truncated(occupied_frame, top_boxes))
                self.assertFalse(hv.is_buff_sidebar_complete(occupied_frame, top_boxes))

            # 方案 C：底两槽为空且前 6 槽非忽略占槽 < 6 时，非目标/未注册图标共存不误判截断
            unmatched_mid = clean_frame.copy()
            _draw_fake_buff_badge(unmatched_mid, (14, 233, 60, 60))   # slot 0：已匹配覆盖
            _draw_fake_buff_badge(unmatched_mid, (14, 356, 60, 60))   # slot 2：非目标 Buff
            self.assertFalse(hv.detect_buff_sidebar_truncated(unmatched_mid, [[14, 233, 56, 56]]))
            self.assertTrue(hv.is_buff_sidebar_complete(unmatched_mid, [[14, 233, 56, 56]]))

            # 方案 C：前 6 槽全满（6 格）判截断；扣除 ignored_boxes 指针槽 0 后仅余 5 格则完整；slot 6 占槽仍截断
            six_slots = clean_frame.copy()
            for slot in range(6):
                cy = round(hv.BUFF_SLOT_BASE_Y + slot * hv.BUFF_SLOT_PITCH_Y)
                _draw_fake_buff_badge(six_slots, (14, cy - 30, 60, 60))
            self.assertTrue(hv.detect_buff_sidebar_truncated(six_slots, [[14, 294, 56, 56]]))
            self.assertFalse(hv.is_buff_sidebar_complete(six_slots, [[14, 294, 56, 56]]))
            self.assertFalse(
                hv.detect_buff_sidebar_truncated(
                    six_slots, [[14, 294, 56, 56]], ignored_boxes=(hv.POINTER_SLOT_ROI,),
                )
            )
            self.assertTrue(
                hv.is_buff_sidebar_complete(
                    six_slots, [[14, 294, 56, 56]], ignored_boxes=(hv.POINTER_SLOT_ROI,),
                )
            )
            _draw_fake_buff_badge(six_slots, (14, 601, 60, 60))       # slot 6：溢入底两槽
            self.assertTrue(
                hv.detect_buff_sidebar_truncated(
                    six_slots, [[14, 294, 56, 56]], ignored_boxes=(hv.POINTER_SLOT_ROI,),
                )
            )
            self.assertFalse(
                hv.is_buff_sidebar_complete(
                    six_slots, [[14, 294, 56, 56]], ignored_boxes=(hv.POINTER_SLOT_ROI,),
                )
            )

    def test_resolve_attribute_and_ring_only_accepts_color_when_ring_succeeds(self):
        from extensions.hif import battle_vision as bv, hud_vision as hv
        from test_hif_battle_vision import _make_exam_ring_image

        # 仅有倍率底色（Vo 粉红）但无有效色环：严禁无色环核验直接采信底色
        color_only = np.full((1280, 720, 3), 180, dtype=np.uint8)
        px, py, pw, ph = bv.ATTRIBUTE_COLOR_ROI
        color_only[py : py + ph, px : px + pw] = (160, 80, 240)
        self.assertEqual(bv.exam_attribute_color(color_only), "Vo")
        self.assertEqual(hv.resolve_attribute_and_ring(color_only, remaining_turns=7, ocr_attribute=None), {
            "attribute": None,
            "ring": None,
        })
        self.assertEqual(hv.resolve_attribute_and_ring(color_only, remaining_turns=None, ocr_attribute=None), {
            "attribute": None,
            "ring": None,
        })
        # OCR 已读出属性时即使色环未解算仍保留 OCR 属性
        self.assertEqual(
            hv.resolve_attribute_and_ring(color_only, remaining_turns=None, ocr_attribute="ボーカル")["attribute"],
            "vocal",
        )
        # 完整色环解算成功时才采信底色对应属性
        ring_img = _make_exam_ring_image(12, 7, [1, 2, 3, 1, 2, 3, 1], panel_attr="Vo")
        res = hv.resolve_attribute_and_ring(ring_img, remaining_turns=7, ocr_attribute=None)
        self.assertEqual(res["attribute"], "vocal")
        self.assertIsNotNone(res["ring"])

    def test_extract_required_metrics_empty_and_v2_nested(self):
        from extensions.hif import hud_vision as hv

        self.assertEqual(hv.extract_required_metrics(None), set())
        self.assertEqual(hv.extract_required_metrics({}), set())
        # 旧版无 HUD 条件配置 -> 空集
        legacy_no_hud = {
            "A+": {"priority": 0, "remaining_turns_lte": 3},
            "B+": [{"remaining_turns_lte": 2}],
        }
        self.assertEqual(hv.extract_required_metrics(legacy_no_hud), set())

        # strategy_v2 嵌套配置（按职业过滤）
        v2_cfg = {
            "schema_version": 2,
            "professions": {
                "集中": {
                    "battle": {
                        "card_rules": [
                            {
                                "card_id": 123,
                                "priority_boost": 2,
                                "conditions": [
                                    {"metric": "stamina_pct", "op": ">=", "value": 40},
                                    {"metric": "buff:concentration", "op": ">=", "value": 10},
                                ],
                            }
                        ],
                        "play_sequences": [
                            {
                                "id": "seq_1",
                                "conditions": [{"metric": "multiplier_pct", "op": ">=", "value": 700}],
                            }
                        ],
                    },
                    "drinks": {
                        "battle_rules": [
                            {
                                "id": "dr_1",
                                "drink_id": 7,
                                "conditions": [{"metric": "attribute", "op": "in", "value": ["vocal", "dance"]}],
                            }
                        ]
                    },
                },
                "好印象": {
                    "battle": {
                        "card_rules": [
                            {"card_id": 456, "conditions": [{"metric": "buff:good_impression", "op": ">=", "value": 20}]}
                        ]
                    }
                },
            },
        }
        self.assertEqual(
            hv.extract_required_metrics(v2_cfg, profession="集中"),
            {"stamina_pct", "buff:concentration", "multiplier_pct", "attribute"},
        )
        self.assertEqual(
            hv.extract_required_metrics(v2_cfg, profession="好印象"),
            {"buff:good_impression"},
        )


class LazyHudSamplerTest(unittest.TestCase):
    def _new_action(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action._last_turn_count = 6
        action._pending_extra_turns = 0
        action._extra_turn_read_confirmed = True
        action._active_pointer_state = None
        action._full_power_value = None
        action.conditional_priority_rules = {}
        action.use_conditions = {}
        action.card_hud_rules = {}
        action._sequence_conditions = {}
        action._drink_hud_rules = []
        action._hud_required_metrics = None
        return action

    def test_zero_conditions_causes_zero_recognition_calls(self):
        action = self._new_action()
        calls = []
        context = SimpleNamespace(
            run_recognition=lambda node, img, pipeline_override=None: calls.append((node, pipeline_override)) or _make_reco()
        )
        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)

        snap = action._sample_hud_snapshot(context, frame)
        self.assertEqual(calls, [])
        self.assertEqual(snap.remaining_turns, 6)
        self.assertEqual(snap.extra_turn, 0)
        self.assertIsNone(snap.stamina)
        self.assertIsNone(snap.genki)
        self.assertIsNone(snap.multiplier_pct)
        self.assertEqual(snap.buffs, {})
        self.assertFalse(snap.buffs_complete)

        # 仅引用已读出的 remaining_turns / extra_turn 也必须保持 0 额外采样
        snap2 = action._sample_hud_snapshot(context, frame, required_metrics={"remaining_turns", "extra_turn"})
        self.assertEqual(calls, [])
        self.assertEqual(snap2.remaining_turns, 6)
        self.assertEqual(snap2.extra_turn, 0)

    def test_lazy_sampling_reads_only_requested_metrics_and_08ca400_buff(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        action.card_hud_rules = {
            "魅惑の視線+": [
                {
                    "priority_boost": 3,
                    "conditions": [
                        {"metric": "stamina_pct", "op": ">=", "value": 40},
                        {"metric": "buff:good_impression", "op": ">=", "value": 10},
                    ],
                }
            ]
        }
        frame = np.full((1280, 720, 3), 125, dtype=np.uint8)
        calls = []

        def fake_reco(node, img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            calls.append((node, spec.get("recognition"), spec.get("template"), tuple(spec.get("roi", ()))))
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/good_impression.png":
                    return _make_reco([SimpleNamespace(box=[14, 233, 56, 56], score=0.97)])
                return _make_reco([])
            roi = tuple(spec.get("roi", ()))
            if roi == hv.STAMINA_ROI:
                return _make_reco([SimpleNamespace(text="20/40", score=0.96, box=[0, 0, 30, 20])])
            if roi == (50, 262, 100, 42):
                # 宽框 1：数字与状态名粘连
                return _make_reco([SimpleNamespace(text="12好印象", score=0.84, box=[0, 0, 80, 20])])
            if roi == (56, 264, 94, 40):
                # 宽框 2：相同粘连前缀
                return _make_reco([SimpleNamespace(text="12好印象", score=0.82, box=[0, 0, 80, 20])])
            if roi == (56, 266, 46, 24):
                # 08ca400 窄框 digits_roi_offset 高置信确认
                return _make_reco([SimpleNamespace(text="12", score=0.96, box=[0, 0, 24, 18])])
            return _make_reco([])

        context = SimpleNamespace(run_recognition=fake_reco)
        snap = action._sample_hud_snapshot(context, frame)

        self.assertEqual(snap.stamina, 20)
        self.assertEqual(snap.stamina_max, 40)
        self.assertEqual(snap.stamina_pct, 50.0)
        self.assertEqual(snap.buffs, {"good_impression": 12})
        self.assertTrue(snap.buffs_complete)
        # 未请求 genki / multiplier_pct / 其他无关 Buff 模板
        scanned_rois = {c[3] for c in calls if c[1] == "OCR"}
        scanned_templates = {c[2] for c in calls if c[1] == "TemplateMatch"}
        self.assertNotIn(hv.GENKI_ROIS[0], scanned_rois)
        self.assertNotIn(hv.MULTIPLIER_ATTR_ROI, scanned_rois)
        self.assertEqual(scanned_templates, {"hif/hud_buffs/good_impression.png"})
        self.assertIn((56, 266, 46, 24), scanned_rois)

    def test_lazy_sampling_genki_conflict_multiplier_ring_and_rival_buff_disambiguation(self):
        from extensions.hif import hud_vision as hv
        from test_hif_battle_vision import _make_exam_ring_image

        action = self._new_action()
        action._last_turn_count = 7
        # 构造 720×1280 试镜色环图（当前属性 Da=2，面板底色 Da，剩余 7/12 回合）
        ring_img = _make_exam_ring_image(12, 7, [2, 1, 3, 2, 1, 3, 2], panel_attr="Da")

        def fake_reco(node, img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                # 模拟好調(0.955) 与 絶好調(0.950) 落在同槽且分差 0.005 < ambiguity_margin(0.015) -> 歧义拒判
                tpl = spec.get("template")
                if tpl == "hif/hud_buffs/good_condition.png":
                    return _make_reco([SimpleNamespace(box=[14, 233, 56, 56], score=0.955)])
                if tpl == "hif/hud_buffs/perfect_condition.png":
                    return _make_reco([SimpleNamespace(box=[14, 233, 56, 56], score=0.950)])
                return _make_reco([])
            roi = tuple(spec.get("roi", ()))
            if roi == hv.GENKI_ROIS[0]:
                return _make_reco([SimpleNamespace(text="18", score=0.92, box=[0, 0, 20, 20])])
            if roi == hv.GENKI_ROIS[1]:
                # 双框冲突：保守返回 None
                return _make_reco([SimpleNamespace(text="88", score=0.91, box=[0, 0, 20, 20])])
            if roi == hv.MULTIPLIER_ATTR_ROI:
                # 仅读出绝对倍率 700%，未读出属性文字 -> 自动回退 exam_attribute_color + exam_turn_ring 判出 dance
                return _make_reco([SimpleNamespace(text="700%", score=0.97, box=[0, 0, 50, 20])])
            return _make_reco([])

        context = SimpleNamespace(run_recognition=fake_reco)
        snap = action._sample_hud_snapshot(
            context,
            ring_img,
            required_metrics={"genki", "multiplier_pct", "attribute", "buff:good_condition"},
        )
        self.assertIsNone(snap.genki)
        self.assertEqual(snap.multiplier_pct, 700)
        self.assertEqual(snap.attribute, "dance")
        # 模板分差不足 ambiguity_margin -> 既不采信好調，也将 buffs_complete 置 False
        self.assertEqual(snap.buffs, {})
        self.assertFalse(snap.buffs_complete)

    def test_matched_buff_ocr_failure_and_non_finite_score_enforce_failsafe(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        frame = np.full((1280, 720, 3), 125, dtype=np.uint8)

        # 漏洞 A 回归：命中集中图标但 OCR 未读出有效值 -> has_errors=True -> buffs_complete=False，
        # 下游 <= 5 条件绝不能把在屏 Buff 判为 0 而误触发！
        def ocr_fail_reco(node, img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/concentration.png":
                    return _make_reco([SimpleNamespace(box=[14, 233, 56, 56], score=0.97)])
                return _make_reco([])
            # 宽框返回低置信乱码导致 OCR 失败
            return _make_reco([SimpleNamespace(text="???", score=0.40, box=[0, 0, 20, 20])])

        snap_ocr_fail = action._sample_hud_snapshot(
            SimpleNamespace(run_recognition=ocr_fail_reco),
            frame,
            required_metrics={"buff:concentration"},
        )
        self.assertEqual(snap_ocr_fail.buffs, {})
        self.assertFalse(snap_ocr_fail.buffs_complete)
        self.assertFalse(
            hv.evaluate_condition({"metric": "buff:concentration", "op": "<=", "value": 5}, snap_ocr_fail)
        )

        # 防呆收紧 1：TemplateMatch method=10001 返回 inf / nan 得分时必须过滤，不得绕过阈值
        def inf_score_reco(node, img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                return _make_reco([
                    SimpleNamespace(box=[14, 233, 56, 56], score=float("inf")),
                    SimpleNamespace(box=[14, 294, 56, 56], score=float("nan")),
                ])
            return _make_reco([])

        snap_inf = action._sample_hud_snapshot(
            SimpleNamespace(run_recognition=inf_score_reco),
            frame,
            required_metrics={"buff:concentration"},
        )
        self.assertEqual(snap_inf.buffs, {})

        # 防呆收紧 2：battle.py 同帧刚检查过 pointer/full_power 且为 None 时，_sample_hud_snapshot 不应重扫
        action.profession = "全力"
        action._active_pointer_state = None
        action._full_power_value = None
        calls = []
        ctx_no_rescan = SimpleNamespace(
            run_recognition=lambda node, img, pipeline_override=None: calls.append(node) or _make_reco([])
        )
        action._sample_hud_snapshot(
            ctx_no_rescan,
            frame,
            required_metrics={"pointer_state", "full_power"},
            pointer_checked=True,
            full_power_checked=True,
        )
        self.assertEqual(calls, [])

    def test_p0_5_wide_genki_rois_4digit_and_dual_3x_conflict_tie_breaker(self):
        from extensions.hif import hud_vision as hv

        self.assertEqual(hv.GENKI_ROIS, ((606, 170, 109, 43), (591, 169, 126, 45)))
        action = self._new_action()
        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)

        # 1) 4 位数元气双宽框一致直接读出
        def genki_4digit(node, img, pipeline_override=None):
            roi = tuple((pipeline_override or {}).get(node, {}).get("roi", ()))
            if roi in hv.GENKI_ROIS:
                return _make_reco([SimpleNamespace(text="1250", score=0.96, box=[0, 0, 60, 24])])
            return _make_reco([])

        snap_4d = action._sample_hud_snapshot(
            SimpleNamespace(run_recognition=genki_4digit), frame, required_metrics={"genki"},
        )
        self.assertEqual(snap_4d.genki, 1250)

        # 2) 双框分歧且 weak<0.85, strong>=0.95 -> 触发双 3× 放大仲裁，双 3× 均 >=0.95 且等于 strong 时采信
        action_tie_ok = self._new_action()
        enlarged_shapes = []

        def genki_tie_win(node, img, pipeline_override=None):
            roi = tuple((pipeline_override or {}).get(node, {}).get("roi", ()))
            if img.shape == (1280, 720, 3):
                if roi == hv.GENKI_ROIS[0]:
                    return _make_reco([SimpleNamespace(text="250", score=0.78, box=[0, 0, 40, 24])])
                if roi == hv.GENKI_ROIS[1]:
                    return _make_reco([SimpleNamespace(text="1250", score=0.97, box=[0, 0, 60, 24])])
            else:
                enlarged_shapes.append(img.shape)
                return _make_reco([SimpleNamespace(text="1250", score=0.96, box=[0, 0, 120, 60])])
            return _make_reco([])

        snap_tie_ok = action_tie_ok._sample_hud_snapshot(
            SimpleNamespace(run_recognition=genki_tie_win), frame, required_metrics={"genki"},
        )
        self.assertEqual(snap_tie_ok.genki, 1250)
        self.assertEqual(set(enlarged_shapes), {(43 * 3, 109 * 3, 3), (45 * 3, 126 * 3, 3)})

        # 3) 双 3× 仲裁中任一视图不符或置信度 < 0.95 -> 仍保守返回 None
        action_tie_no = self._new_action()

        def genki_tie_reject(node, img, pipeline_override=None):
            roi = tuple((pipeline_override or {}).get(node, {}).get("roi", ()))
            if img.shape == (1280, 720, 3):
                if roi == hv.GENKI_ROIS[0]:
                    return _make_reco([SimpleNamespace(text="250", score=0.78, box=[0, 0, 40, 24])])
                if roi == hv.GENKI_ROIS[1]:
                    return _make_reco([SimpleNamespace(text="1250", score=0.97, box=[0, 0, 60, 24])])
            elif img.shape == (43 * 3, 109 * 3, 3):
                return _make_reco([SimpleNamespace(text="1250", score=0.90, box=[0, 0, 120, 60])])
            else:
                return _make_reco([SimpleNamespace(text="1250", score=0.98, box=[0, 0, 120, 60])])
            return _make_reco([])

        snap_tie_no = action_tie_no._sample_hud_snapshot(
            SimpleNamespace(run_recognition=genki_tie_reject), frame, required_metrics={"genki"},
        )
        self.assertIsNone(snap_tie_no.genki)

        # 4) 双宽框均未读出 -> 放大更宽的 GENKI_ROIS[1] (591, 169, 126, 45) 补读
        action_miss = self._new_action()
        miss_enlarged_shapes = []

        def genki_wide_enlarge(node, img, pipeline_override=None):
            if img.shape != (1280, 720, 3):
                miss_enlarged_shapes.append(img.shape)
                return _make_reco([SimpleNamespace(text="1080", score=0.94, box=[0, 0, 120, 60])])
            return _make_reco([])

        snap_miss_ok = action_miss._sample_hud_snapshot(
            SimpleNamespace(run_recognition=genki_wide_enlarge), frame, required_metrics={"genki"},
        )
        self.assertEqual(snap_miss_ok.genki, 1080)
        self.assertEqual(miss_enlarged_shapes, [(45 * 3, 126 * 3, 3)])

    def test_p0_6_concentration_effect_above_real_concentration_never_loses_concentration(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        top_box = [14, 233, 56, 56]     # 槽 0：集中効果上昇 (25%)
        bot_box = [14, 294, 56, 56]     # 槽 1：真实 集中 (14)
        _draw_fake_buff_badge(frame, (14, 233, 60, 60))
        _draw_fake_buff_badge(frame, (14, 294, 60, 60))

        # 场景 A：两模板均同时命中上下两槽且分差极小 -> value_family 用宽框单位 (% vs 整数) 无歧义拆开，
        # 上方由 concentration_effect 吸收，下方精准读出 buff:concentration=14 且 buffs_complete=True！
        def family_reco(node, img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                tpl = spec.get("template")
                if tpl == "hif/hud_buffs/concentration.png":
                    return _make_reco([
                        SimpleNamespace(box=top_box, score=0.975),
                        SimpleNamespace(box=bot_box, score=0.972),
                    ])
                if tpl == "hif/hud_buffs/concentration_effect.png":
                    return _make_reco([
                        SimpleNamespace(box=top_box, score=0.970),
                        SimpleNamespace(box=bot_box, score=0.968),
                    ])
                return _make_reco([])
            roi = tuple(spec.get("roi", ()))
            if roi[1] < 290:
                return _make_reco([SimpleNamespace(text="25%", score=0.96, box=[0, 0, 40, 20])])
            return _make_reco([SimpleNamespace(text="14", score=0.97, box=[0, 0, 30, 20])])

        snap_family = action._sample_hud_snapshot(
            SimpleNamespace(run_recognition=family_reco), frame, required_metrics={"buff:concentration"},
        )
        self.assertEqual(snap_family.buffs, {"concentration": 14})
        self.assertTrue(snap_family.buffs_complete)

        # 场景 B：即使 concentration_effect.png 漏检，仅 concentration.png 命中上下两槽且上方分更高 (0.98 > 0.96)，
        # 上方因 '%' 单位冲突拒收且绝不占用 seen_keys -> 下方真实集中 14 仍精准读出，且 buffs_complete 保守 False！
        action_single = self._new_action()

        def single_tpl_reco(node, img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/concentration.png":
                    return _make_reco([
                        SimpleNamespace(box=top_box, score=0.98),
                        SimpleNamespace(box=bot_box, score=0.96),
                    ])
                return _make_reco([])
            roi = tuple(spec.get("roi", ()))
            if roi[1] < 290:
                return _make_reco([SimpleNamespace(text="25%", score=0.96, box=[0, 0, 40, 20])])
            return _make_reco([SimpleNamespace(text="14", score=0.97, box=[0, 0, 30, 20])])

        snap_single = action_single._sample_hud_snapshot(
            SimpleNamespace(run_recognition=single_tpl_reco), frame, required_metrics={"buff:concentration"},
        )
        self.assertEqual(snap_single.buffs, {"concentration": 14})
        self.assertFalse(snap_single.buffs_complete)

        # 场景 C：resolve_buff_template_groups 按匹配分降序，下方高分真槽胜过上方低分同 key 槽
        conc_def = next(t for t in hv.HUD_BUFF_TEMPLATES if t["id"] == "concentration")
        ordered, dup = hv.resolve_buff_template_groups([
            {"box": top_box, "score": 0.95, "definition": conc_def},
            {"box": bot_box, "score": 0.98, "definition": conc_def},
        ])
        self.assertEqual([item["box"] for item in ordered], [bot_box])
        self.assertTrue(dup)

    def test_p0_7_damaged_hp_battle_start_keeps_stamina_pct_none(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        action._battle_stamina_max = None
        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)

        # 残血开战：战斗 HUD 仅显示纯整数 "15"（无 /max）-> 严禁把 15 充作 stamina_max 虚报 100%
        def plain_stamina_reco(node, img, pipeline_override=None):
            roi = tuple((pipeline_override or {}).get(node, {}).get("roi", ()))
            if roi == hv.STAMINA_ROI:
                return _make_reco([SimpleNamespace(text="15", score=0.97, box=[0, 0, 30, 20])])
            return _make_reco([])

        snap = action._sample_hud_snapshot(
            SimpleNamespace(run_recognition=plain_stamina_reco),
            frame,
            required_metrics={"stamina", "stamina_pct"},
        )
        self.assertEqual(snap.stamina, 15)
        self.assertIsNone(snap.stamina_max)
        self.assertIsNone(snap.stamina_pct)
        self.assertIsNone(action._battle_stamina_max)
        self.assertFalse(hv.evaluate_condition({"metric": "stamina_pct", "op": "<=", "value": 50}, snap))
        self.assertFalse(hv.evaluate_condition({"metric": "stamina_pct", "op": ">=", "value": 50}, snap))

        # 若已有显式真实上限（如读到 cur/max 或战前传入），才允许计算 stamina_pct
        action._battle_stamina_max = 30
        snap_known = action._sample_hud_snapshot(
            SimpleNamespace(run_recognition=plain_stamina_reco),
            frame,
            required_metrics={"stamina_pct"},
        )
        self.assertEqual(snap_known.stamina_max, 30)
        self.assertEqual(snap_known.stamina_pct, 50.0)

    def test_p1_buffs_complete_excludes_recognized_pointer_slot0_in_full_power(self):
        action = self._new_action()
        action.profession = "全力"
        action._active_pointer_state = "全力"
        frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        _draw_fake_buff_badge(frame, (14, 233, 60, 60))   # slot 0：全力指针图标
        _draw_fake_buff_badge(frame, (14, 294, 60, 60))   # slot 1：好調

        def fp_buff_reco(node, img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/good_condition.png":
                    return _make_reco([SimpleNamespace(box=[14, 294, 56, 56], score=0.97)])
                return _make_reco([])
            return _make_reco([SimpleNamespace(text="3ターン", score=0.96, box=[0, 0, 50, 20])])

        snap = action._sample_hud_snapshot(
            SimpleNamespace(run_recognition=fp_buff_reco),
            frame,
            required_metrics={"buff:good_condition"},
            pointer_checked=True,
        )
        self.assertEqual(snap.buffs, {"good_condition": 3})
        self.assertTrue(snap.buffs_complete)

    def test_conditional_priority_and_use_conditions_with_hud_block_and_profile_hud_drink(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        action.priority_index = {"A+": 5, "B+": 2}
        action.conditional_priority_rules = {
            "A+": {
                "priority": 0,
                "conditions": [{"metric": "genki", "op": ">=", "value": 20}],
            }
        }
        action.use_conditions = {
            "B+": [{"conditions": [{"metric": "attribute", "op": "in", "value": ["vocal", "dance"]}]}]
        }
        hand = [
            {"key": "A+", "box": [0, 884, 180, 250], "conf": 0.9},
            {"key": "B+", "box": [200, 884, 180, 250], "conf": 0.95},
        ]
        # attribute=visual 拦截 B+，genki=10 未触发 A+ 提权，仍打出唯一可用牌 A+
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6, genki=10, attribute="visual")
        self.assertEqual(action._decide(None, hand)["key"], "A+")

        # attribute=vocal 放行 B+(优先级2)，genki=10 不提权 A+(优先级5) -> 出 B+
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6, genki=10, attribute="vocal")
        self.assertEqual(action._decide(None, hand)["key"], "B+")

        # genki=25 触发 A+ 提权至 0 -> 压过 B+(优先级2)
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6, genki=25, attribute="vocal")
        self.assertEqual(action._decide(None, hand)["key"], "A+")

        # 校验 hif_drink_profiles.json 中 mode=hud_condition 加载与非法 buff == 0 自动禁用
        with tempfile.TemporaryDirectory() as tmp:
            drink_cfg = pathlib.Path(tmp) / "hif_drink_profiles.json"
            drink_cfg.write_text(
                json.dumps(
                    {
                        "profiles": {
                            "集中": [
                                {
                                    "id": 7,
                                    "first_battle_enabled": True,
                                    "second_battle_enabled": True,
                                    "use_timing": {
                                        "mode": "hud_condition",
                                        "id": "dr_valid",
                                        "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 40}],
                                    },
                                },
                                {
                                    "id": 1,
                                    "first_battle_enabled": True,
                                    "second_battle_enabled": True,
                                    "use_timing": {
                                        "mode": "hud_condition",
                                        "id": "dr_invalid_zero",
                                        "conditions": [{"metric": "buff:concentration", "op": "==", "value": 0}],
                                    },
                                },
                            ]
                        },
                        "default_use_timing_profiles": {"集中": {"mode": "never"}},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with patch.object(COMMON, "HIF_DRINK_PROFILES_PATH", str(drink_cfg)):
                action._load_hif_battle_drink_policy()
        self.assertEqual([r["id"] for r in action._drink_hud_rules], ["dr_valid"])
        self.assertIn("初星水", action._drink_disabled_names)
        # 已登记为 hud_condition 的饮料不会进入普通时机队列
        self.assertEqual(action._due_battle_drink_names(4, first_turn=False), [])


class BattleDecisionHudIntegrationTest(unittest.TestCase):
    def _new_action(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action._last_turn_count = 3
        action._pending_extra_turns = 0
        action._extra_turn_read_confirmed = True
        action._active_pointer_state = None
        action._full_power_value = None
        action._followups = None
        action._paired_card = None
        action.priority_index = {"A+": 5, "B+": 2, "C+": 1}
        action.unknown_priority = 11
        action.conditional_priority_rules = {}
        action.use_conditions = {}
        action.card_hud_rules = {}
        action._sequence_conditions = {}
        action._card_played_counts = {}
        action.no_extra_turn_keys = set()
        action.unconfigured_card_preference = {}
        return action

    def test_strategy_v2_card_rules_priority_boost_gate_and_max_uses(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        action._apply_strategy_v2_battle(
            {
                "priority_card_ids": [101, 102],
                "card_rules": [
                    {
                        "card_id": 102,
                        "priority_boost": 3,
                        "conditions": [{"metric": "multiplier_pct", "op": ">=", "value": 700}],
                    },
                    {
                        "card_id": 101,
                        "priority_boost": 0,
                        "max_uses_per_battle": 1,
                        "conditions": [{"metric": "buff:concentration", "op": ">=", "value": 10}],
                    },
                ],
            },
            card_id_to_key={101: "国民的アイドル+", 102: "魅惑の視線+"},
        )
        hand = [
            {"key": "国民的アイドル+", "box": [0, 884, 180, 250], "conf": 0.95},
            {"key": "魅惑の視線+", "box": [200, 884, 180, 250], "conf": 0.90},
        ]

        # 集中=5 未达 10 -> 101 被 gate 拦截，只能出 102
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=3, multiplier_pct=200, buffs={"concentration": 5})
        self.assertEqual(action._decide(None, hand)["key"], "魅惑の視線+")

        # 集中=12 达标且倍率=200（未达 700）-> 101 放行且优先级 0 胜过 102(优先级 1)
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=3, multiplier_pct=200, buffs={"concentration": 12})
        self.assertEqual(action._decide(None, hand)["key"], "国民的アイドル+")

        # 倍率=750 -> 102 获得 priority_boost=3（1 - 3 = -2），压过 101(优先级 0)
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=3, multiplier_pct=750, buffs={"concentration": 12})
        self.assertEqual(action._decide(None, hand)["key"], "魅惑の視線+")

        # 101 打出 1 次后达到 max_uses_per_battle=1 -> 即使倍率回到 200 也不能再出 101
        action._card_played_counts = {"国民的アイドル+": 1}
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=3, multiplier_pct=200, buffs={"concentration": 12})
        self.assertEqual(action._decide(None, hand)["key"], "魅惑の視線+")

    def test_load_config_and_v2_reject_buff_zero_conditions(self):
        action = self._new_action()
        with self.assertRaises(COMMON.HifConfigError):
            action._apply_strategy_v2_battle(
                {
                    "card_rules": [
                        {
                            "card_id": 101,
                            "priority_boost": 2,
                            "conditions": [{"metric": "buff:concentration", "op": "==", "value": 0}],
                        }
                    ]
                },
                card_id_to_key={101: "国民的アイドル+"},
            )

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "cards_priority.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "priority_profiles": {"集中": [{"key": "国民的アイドル+", "priority": 0}]},
                        "use_condition_profiles": {
                            "集中": {
                                "国民的アイドル+": [
                                    {"conditions": [{"metric": "buff:concentration", "op": "==", "value": 0}]}
                                ]
                            }
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with patch.object(COMMON, "CARDS_PRIORITY_CONFIG_PATH", str(cfg_path)):
                with self.assertRaises(COMMON.HifConfigError):
                    action._load_config("集中")

    def test_play_sequences_hud_condition_gates_start_and_before_drink(self):
        from extensions.hif import hud_vision as hv
        from extensions.hif.followups import Followups

        action = self._new_action()
        action.priority_index = {"起点卡+": 0, "后续卡+": 1}
        rule = {
            "targets": ["后续卡+"],
            "wait_turns": 1,
            "reserve_targets": False,
            "drinks": {"before": ["初星黒酢"], "after": [], "waiting": [], "targets": {}},
        }
        action._sequences = {"起点卡+": rule}
        action._followups = Followups({"起点卡+": rule})
        action._sequence_conditions = {"起点卡+": [{"metric": "multiplier_pct", "op": ">=", "value": 700}]}

        hand = [{"key": "起点卡+", "box": [0, 884, 180, 250], "conf": 0.95}]
        # 未满足 HUD 条件：可以正常出牌，但不开启编排衔接、不触发前置饮料
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=5, multiplier_pct=200)
        dec_unmet = action._decide(None, hand)
        self.assertEqual(dec_unmet["key"], "起点卡+")
        self.assertNotIn("followup_role", dec_unmet)
        self.assertIsNone(action._sequence_play_plan(dec_unmet))

        # 满足 HUD 条件：开启编排衔接并允许前置饮料计划
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=5, multiplier_pct=750)
        dec_met = action._decide(None, hand)
        self.assertEqual(dec_met.get("followup_role"), "start")
        self.assertEqual(action._sequence_play_plan(dec_met)["before"], ["初星黒酢"])

    def test_load_profession_view_end_to_end_v2_projection_alignment(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        projected_view = {
            "profession": "集中",
            "battle": {
                "priority_entries": [
                    {"card_id": 163, "key": "国民的アイドル+", "name": "国民的アイドル", "priority": 0},
                    {"card_id": 165, "key": "魅惑の視線+", "name": "魅惑の視線", "priority": 2},
                ],
                "unknown_priority": 11,
                "unconfigured_card_preference": {
                    "mode": "none", "early": "mental", "late": "active",
                    "remaining_turns_lte": 3, "prefer_upgraded": False,
                },
                "no_extra_turn_names": ["国民的アイドル+"],
                "hold_priority_names": [],
                "hold_priority_ordered": True,
                "card_rules": [
                    # card_name 投影键 + priority_boost=None + priority_override=0（合法条件覆写，非 gate）
                    {
                        "card_id": 165,
                        "card_name": "魅惑の視線+",
                        "priority_boost": None,
                        "priority_override": 0,
                        "max_uses_per_battle": None,
                        "conditions": [{"metric": "multiplier_pct", "op": ">=", "value": 700}],
                    },
                ],
                "followup_rules": {
                    "国民的アイドル+": {
                        "id": "seq_1",
                        "name": "国民→脚光",
                        "targets": ["脚光+"],
                        "wait_turns": 2,
                        "wait_after_success": False,
                        "target_policy": "normal",
                        "conditions": [{"metric": "buff:concentration", "op": ">=", "value": 8}],
                        "drinks": {
                            "before": ["初星黒酢"],
                            "after": [],
                            "waiting": [],
                            "targets": {"脚光+": {"before": [], "after": []}},
                        },
                    }
                },
            },
            "drinks": {
                "preferred_drink_names": ["初星黒酢", "烏龍茶"],
                "disabled_drink_names": ["初星水"],
                "first_battle_policy": {"enabled": True, "max_uses": 2, "unconfigured_max_uses": -1},
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    # drink_name 投影键 + trigger=remaining_turn 且省略 turn（由 conditions 中 remaining_turns 表达）
                    {
                        "id": "dr_rem_cond",
                        "drink_id": 7,
                        "drink_name": "初星黒酢",
                        "trigger": "remaining_turn",
                        "turn": None,
                        "first_battle_enabled": False,
                        "second_battle_enabled": True,
                        "first_battle_max_uses": 1,
                        "conditions": [
                            {"metric": "remaining_turns", "op": "<=", "value": 4},
                            {"metric": "stamina_pct", "op": "<=", "value": 50},
                        ],
                        "retrieve_card_names": ["脚光+"],
                    },
                    # 同饮第二条为非法 buff == 0 规则：仅忽略该条，绝不把 初星黒酢 加入 _drink_disabled_names 误杀第一条！
                    {
                        "id": "dr_bad_zero",
                        "drink_id": 7,
                        "drink_name": "初星黒酢",
                        "trigger": "hud_condition",
                        "conditions": [{"metric": "buff:concentration", "op": "==", "value": 0}],
                    },
                    {
                        "id": "dr_combo",
                        "drink_id": 2,
                        "drink_name": "烏龍茶",
                        "trigger": "combo_only",
                        "conditions": [],
                    },
                ],
            },
        }

        with patch.object(COMMON, "load_profession_view", create=True, return_value=projected_view):
            action._load_config("集中")
            action._load_hif_sequences()
            action._load_hif_battle_drink_policy()

        # 1) battle 投影：490 张卡完整 ID 映射、card_name / priority_boost=None / priority_override=0 / followup_rules
        self.assertEqual(len(action._card_id_to_key), 490)
        self.assertEqual(action._card_id_to_key[163], "国民的アイドル+")
        self.assertEqual(action.priority_index, {"国民的アイドル+": 0, "魅惑の視線+": 2})
        self.assertEqual(action.no_extra_turn_keys, {"国民的アイドル+"})
        hand = [
            {"key": "国民的アイドル+", "box": [0, 884, 180, 250], "conf": 0.90},
            {"key": "魅惑の視線+", "box": [200, 884, 180, 250], "conf": 0.95},
        ]
        # 倍率=200 时 魅惑の視線+ 保持基础优先级 2（不被当成 gate 拦截），出 国民的アイドル+（集中=5 未达编排条件 8，不进 followup）
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=4, multiplier_pct=200, buffs={"concentration": 5})
        dec1 = action._decide(None, hand)
        self.assertEqual(dec1["key"], "国民的アイドル+")
        self.assertNotIn("followup_role", dec1)

        # 集中=10 满足编排条件 -> 开启 followup_role='start'
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=4, multiplier_pct=200, buffs={"concentration": 10})
        dec2 = action._decide(None, hand)
        self.assertEqual(dec2["key"], "国民的アイドル+")
        self.assertEqual(dec2.get("followup_role"), "start")

        # 倍率=750 触发 priority_override=0（同优先级 0 下 魅惑の視線+ conf=0.95 胜出）
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=4, multiplier_pct=750, buffs={"concentration": 10})
        self.assertEqual(action._decide(None, hand)["key"], "魅惑の視線+")

        # 2) drinks 投影：禁用名单、combo_only、非法单条不误杀同饮合法规则且不泄漏 first_battle_enabled、remaining_turn 省略 turn 正常工作
        self.assertIn("初星水", action._drink_disabled_names)
        self.assertNotIn("初星黒酢", action._drink_disabled_names)
        self.assertIs(action._drink_first_battle_enabled["初星黒酢"], False)
        self.assertEqual(action._drink_specific_timings.get("烏龍茶"), {"mode": "combo_only"})
        self.assertEqual([r["id"] for r in action._drink_hud_rules], ["dr_rem_cond"])
        self.assertEqual(action._drink_first_battle_policy["max_uses"], 2)

        consumed = []
        action._consume_battle_drinks = lambda _c, wanted, *_a, **_k: consumed.append(list(wanted)) or True
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        snap = hv.BattleHudSnapshot(remaining_turns=4, stamina=15, stamina_max=40)
        # 本战 1 时该规则 first_battle_enabled=False -> 不触发
        action.hif_battle_number = 1
        self.assertFalse(action._process_hud_drink_rules(ctx, snap))
        self.assertEqual(consumed, [])
        # 本战 2 时放行并按 remaining_turns<=4 且 stamina_pct<=50 触发
        action.hif_battle_number = 2
        self.assertTrue(action._process_hud_drink_rules(ctx, snap))
        self.assertEqual(consumed, [["初星黒酢"]])


class HudConditionedDrinkRulesTest(unittest.TestCase):
    def _new_action(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action.hif_battle_number = 2
        action._drinks_unavailable = False
        action._drink_disabled_names = set()
        action._drink_second_battle_disabled = set()
        action._drink_used_counts = {}
        action._drink_absent_names = set()
        action._drink_hud_rules = []
        action._drink_hud_attempted = set()
        action._last_turn_count = 5
        return action

    def test_hud_drink_dedup_per_turn_and_rule_id_with_retrieve_targets(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        action._apply_strategy_v2_drinks(
            {
                "battle_rules": [
                    {
                        "id": "dr_low_stamina",
                        "drink_id": 7,
                        "trigger": "hud_condition",
                        "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 40}],
                        "retrieve_card_ids": [762],
                        "max_uses_per_turn": 1,
                    }
                ]
            },
            drink_id_to_name={7: "初星黒酢"},
            card_id_to_key={762: "脚光+"},
        )
        # HUD 条件用饮不会在手牌稳定前的普通时机里提前触发
        self.assertEqual(action._due_battle_drink_names(5, first_turn=False), [])
        self.assertEqual(action._due_battle_drink_names(12, first_turn=True), [])

        consumed = []

        def fake_consume(context, wanted, label, max_uses=4, verify_post_use=True, remember_absent=False):
            consumed.append((list(wanted), label, list(action._followup_move_targets or []), remember_absent))
            return True

        action._consume_battle_drinks = fake_consume
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))

        # 1) Turn 5 体力 60% 未满足：不触发，且不写入 (0, 5, 'dr_low_stamina')
        high_snap = hv.BattleHudSnapshot(remaining_turns=5, stamina=30, stamina_max=50)
        self.assertFalse(action._process_hud_drink_rules(ctx, high_snap))
        self.assertEqual(consumed, [])
        self.assertNotIn((0, 5, "dr_low_stamina"), action._drink_hud_attempted)

        # 2) Turn 5 体力 30% 满足：触发一次，传递检索目标 ['脚光+'] 并清理 _followup_move_targets
        low_snap_t5 = hv.BattleHudSnapshot(remaining_turns=5, stamina=15, stamina_max=50)
        self.assertTrue(action._process_hud_drink_rules(ctx, low_snap_t5))
        self.assertEqual(len(consumed), 1)
        self.assertEqual(consumed[0][0], ["初星黒酢"])
        self.assertEqual(consumed[0][2], ["脚光+"])
        self.assertTrue(consumed[0][3])
        self.assertIsNone(action._followup_move_targets)
        self.assertIn((0, 5, "dr_low_stamina"), action._drink_hud_attempted)

        # 3) 同回合（Turn 5）再次求值：被 (0, 5, 'dr_low_stamina') 严格去重，不重复触发
        self.assertFalse(action._process_hud_drink_rules(ctx, low_snap_t5))
        self.assertEqual(len(consumed), 1)

        # 4) 下一回合（Turn 4）条件仍满足：允许再次触发
        low_snap_t4 = hv.BattleHudSnapshot(remaining_turns=4, stamina=15, stamina_max=50)
        self.assertTrue(action._process_hud_drink_rules(ctx, low_snap_t4))
        self.assertEqual(len(consumed), 2)
        self.assertIn((0, 4, "dr_low_stamina"), action._drink_hud_attempted)

    def test_hud_drink_preserves_absent_names_safety_when_prescreen_skips_slot(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        action._register_hud_drink_rule(
            {
                "id": "dr_prescreen",
                "name": "初星黒酢",
                "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
            }
        )
        action._wait_running = lambda *_a, **_k: True
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._battle_drink_boxes = lambda *_a, **_k: [[27, 1165, 70, 70]]
        action._drink_prescreen_image = lambda *_a, **_k: np.zeros((1280, 720, 3), dtype=np.uint8)
        action._prescreen_battle_drink_slot = lambda *_a, **_k: {
            "matched_name": "烏龍茶",
            "score": 0.97,
            "margin": 0.25,
            "reason": "non_target_high_conf",
            "can_skip": True,
        }
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        snap = hv.BattleHudSnapshot(remaining_turns=5, stamina=10, stamina_max=40)

        self.assertFalse(action._process_hud_drink_rules(ctx, snap))
        # 凡有视觉预筛跳过槽位，严禁写入 _drink_absent_names
        self.assertEqual(action._drink_absent_names, set())
        self.assertIn((0, 5, "dr_prescreen"), action._drink_hud_attempted)

    def test_first_turn_hud_drink_does_not_misfire_on_battle2_turn9_or_after_plays(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        action.hif_battle_number = 2
        action._battle_confirmed_plays = 0
        action._register_hud_drink_rule(
            {
                "id": "dr_opening",
                "drink_name": "初星黒酢",
                "trigger": "first_turn",
                "conditions": [{"metric": "stamina_pct", "op": ">=", "value": 50}],
            }
        )
        consumed = []
        action._consume_battle_drinks = lambda _c, wanted, *_a, **_k: consumed.append(list(wanted)) or True
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))

        # 1) 本战 2 剩余 9 回合（中途第 4 回合）绝不得触发 first_turn 规则！
        snap_b2_t9 = hv.BattleHudSnapshot(remaining_turns=9, stamina=30, stamina_max=40)
        self.assertFalse(action._process_hud_drink_rules(ctx, snap_b2_t9))
        self.assertEqual(consumed, [])

        # 2) 本战 2 剩余 12 回合且已确认打出过牌（如额外回合回滚）绝不得触发 first_turn！
        action._battle_confirmed_plays = 1
        snap_b2_t12 = hv.BattleHudSnapshot(remaining_turns=12, stamina=30, stamina_max=40)
        self.assertFalse(action._process_hud_drink_rules(ctx, snap_b2_t12))
        self.assertEqual(consumed, [])

        # 3) 本战 2 剩余 12 回合且尚未出牌 -> 正常触发
        action._battle_confirmed_plays = 0
        self.assertTrue(action._process_hud_drink_rules(ctx, snap_b2_t12))
        self.assertEqual(consumed, [["初星黒酢"]])

        # 4) 本战 1 仅在剩余 9 回合且尚未出牌时触发（12 回合不触发）
        action.hif_battle_number = 1
        action._drink_hud_attempted = set()
        self.assertFalse(action._process_hud_drink_rules(ctx, snap_b2_t12))
        self.assertTrue(action._process_hud_drink_rules(ctx, snap_b2_t9))
        self.assertEqual(len(consumed), 2)

    def test_run_battle_executes_hud_drink_strictly_after_hand_stability(self):
        from extensions.hif import hud_vision as hv

        action = self._new_action()
        events = []
        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)
        stopping = {"flag": False}

        class FakeContext:
            def __init__(self):
                self.tasker = SimpleNamespace(
                    stopping=False,
                    controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame))),
                )

            def get_node_data(self, *_a, **_k):
                return None

            def run_recognition(self, node, _img, pipeline_override=None):
                if node == "ProduceHIF__ProduceRecognitionSkipRound":
                    return _make_reco([SimpleNamespace(box=[600, 1180, 90, 60], score=0.95)])
                if node == "ProduceHIF__ProduceRecognitionCards":
                    return _make_reco([SimpleNamespace(label="cards", box=[100, 884, 180, 250], score=0.95)])
                return _make_reco([])

        ctx = FakeContext()
        stability_returns = iter(["wait", "stable"])

        action._load_hif_debug = lambda _c: False
        action._load_hif_profession = lambda _c: "集中"
        action._load_config = lambda *_a, **_k: None
        action._load_hif_battle_drink_policy = lambda: setattr(
            action,
            "_drink_hud_rules",
            [{"id": "dr_after_hand", "name": "初星黒酢", "trigger": "hud_condition", "turn": None,
              "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 40}], "retrieve_card_names": []}],
        )
        action._load_hif_sequences = lambda: None
        action._wait_until_playable = lambda *_a, **_k: True
        action._wait_running = lambda *_a, **_k: True
        action._detect_battle_number = lambda *_a, **_k: (setattr(action, "_last_turn_count", 12) or 2)
        action._load_hif_battle_skip = lambda *_a, **_k: False
        action._is_battle_end = lambda *_a, **_k: False
        action._check_battle_progress = lambda *_a, **_k: False
        action._handle_move_cards = lambda *_a, **_k: False
        action._is_drink_detail_open = lambda *_a, **_k: False
        action._read_turn_count = lambda *_a, **_k: 12
        action._process_sequence_after = lambda *_a, **_k: False
        action._process_battle_drink_timing = lambda *_a, **_k: (events.append("pre_hand_timing") or False)
        action._is_hand_flashing = lambda *_a, **_k: False
        action._identify_card_cached = lambda *_a, **_k: ("脚光+", 0.0)
        action._hif_probe_unknowns = lambda *_a, **_k: False

        def fake_confirm(_identified):
            res = next(stability_returns, "stable")
            events.append(f"hand:{res}")
            return res

        def fake_sample(_c, _img, required_metrics=None, **_kwargs):
            events.append("sample_hud")
            return hv.BattleHudSnapshot(remaining_turns=12, stamina=10, stamina_max=40)

        def fake_hud_drink(_c, snap):
            events.append(("hud_drink", snap.stamina_pct))
            ctx.tasker.stopping = True
            stopping["flag"] = True
            return True

        action._confirm_card_hand = fake_confirm
        action._sample_hud_snapshot = fake_sample
        action._process_hud_drink_rules = fake_hud_drink

        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c: frame):
            action._run_battle(ctx, SimpleNamespace(node_name="Test"))

        self.assertTrue(stopping["flag"])
        # 必须先经过 hand:wait（期间不采样不喝 HUD 饮料），手牌 stable 后先 sample_hud 再执行 hud_drink
        self.assertIn("hand:wait", events)
        stable_idx = events.index("hand:stable")
        sample_idx = events.index("sample_hud")
        drink_idx = events.index(("hud_drink", 25.0))
        self.assertLess(events.index("hand:wait"), stable_idx)
        self.assertLess(stable_idx, sample_idx)
        self.assertLess(sample_idx, drink_idx)


class PreBattleStaminaMaxEndToEndTest(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)
        ENTRY.reset_history_session()
        SCHEDULE.ProduceHIF__ProduceHIFLessonAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFLessonAuto._recognition_screen_snapshot = None

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)
        ENTRY.reset_history_session()
        SCHEDULE.ProduceHIF__ProduceHIFLessonAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFLessonAuto._recognition_screen_snapshot = None

    @staticmethod
    def _v2_view(metrics):
        return {
            "profession": "集中",
            "schedule": {
                "lesson1_attr": "Vo",
                "lesson2_attr": "Da",
                "custom_shop": {
                    "enabled": False,
                    "interval_heal": False,
                    "consult_buy_drink": False,
                    "custom_end_buy_drink": False,
                },
            },
            "battle": {"required_hud_metrics": set(metrics)},
            "drinks": {"preferred_drink_names": [], "disabled_drink_names": [], "battle_rules": []},
        }

    def test_maybe_sample_stamina_max_zero_overhead_and_validation(self):
        from extensions.hif import hud_vision as hv

        # 纯解析边界：拒绝纯数字、低置信与 cur > max，接受合法 cur/max 与拆框。
        self.assertIsNone(hv.parse_prebattle_stamina_max([{"text": "35", "confidence": 0.99}]))
        self.assertIsNone(hv.parse_prebattle_stamina_max([{"text": "24/48", "confidence": 0.79}]))
        self.assertIsNone(hv.parse_prebattle_stamina_max([{"text": "50/40", "confidence": 0.96}]))
        self.assertEqual(hv.parse_prebattle_stamina_max([{"text": "24/48", "confidence": 0.80}]), 48)
        self.assertEqual(
            hv.parse_prebattle_stamina_max([
                {"text": "24", "confidence": 0.92, "box": [0, 0, 20, 20]},
                {"text": "/", "confidence": 0.91, "box": [22, 0, 10, 20]},
                {"text": "48", "confidence": 0.93, "box": [34, 0, 20, 20]},
            ]),
            48,
        )

        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)
        calls = []

        def make_ctx(ocr_items):
            return SimpleNamespace(
                tasker=SimpleNamespace(stopping=False),
                get_node_data=lambda _n: {"max_hit": 2},
                run_recognition=lambda node, _img, pipeline_override=None: (
                    calls.append((node, (pipeline_override or {}).get(node, {}))) or _make_reco(ocr_items)
                ),
            )

        # 未引用 stamina_max / stamina_pct -> 0 次 OCR 调用
        with COMMON.task_strategy_scope(4100), patch.object(COMMON, "_safe_profession_view", return_value=self._v2_view({"genki"})):
            self.assertIsNone(SHOP.maybe_sample_stamina_max(make_ctx([]), frame, SHOP.STAMINA_DAY_ROI))
        self.assertEqual(calls, [])
        self.assertIsNone(COMMON.get_task_stamina_max(task_id=4100))

        # 引用 stamina_pct -> 过滤低置信/倒挂/纯整数，仅采信合法 cur/max
        with COMMON.task_strategy_scope(4100), patch.object(COMMON, "_safe_profession_view", return_value=self._v2_view({"stamina_pct"})):
            for bad in (
                [SimpleNamespace(text="24/48", score=0.79)],
                [SimpleNamespace(text="50/40", score=0.95)],
                [SimpleNamespace(text="35", score=0.98)],
            ):
                self.assertIsNone(SHOP.maybe_sample_stamina_max(make_ctx(bad), frame, SHOP.STAMINA_DAY_ROI))
                self.assertIsNone(COMMON.get_task_stamina_max(task_id=4100))

            ok = [SimpleNamespace(text="24/48", score=0.85)]
            self.assertEqual(SHOP.maybe_sample_stamina_max(make_ctx(ok), frame, SHOP.STAMINA_DAY_ROI), 48)
            self.assertEqual(COMMON.get_task_stamina_max(task_id=4100), 48)

    def test_prebattle_sites_day_consult_and_interval_shop_sample_stamina_max(self):
        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)
        sampled_rois = []

        def make_ctx(stamina_text):
            def fake_reco(node, _img, pipeline_override=None):
                spec = (pipeline_override or {}).get(node, {})
                roi = list(spec.get("roi", ()))
                expected = spec.get("expected", "")
                if expected == r"\d{1,3}\s*/\s*\d{1,3}":
                    sampled_rois.append(roi)
                    return _make_reco([SimpleNamespace(text=stamina_text, score=0.93, box=[280, 60, 80, 24])])
                if expected == "\\d+日":
                    return _make_reco([SimpleNamespace(text="6日", score=0.96, box=[80, 85, 40, 30])])
                if expected == "授業":
                    return _make_reco([
                        SimpleNamespace(text="授業", score=0.95, box=[180, 1030, 50, 30]),
                        SimpleNamespace(text="授業", score=0.95, box=[355, 1030, 50, 30]),
                        SimpleNamespace(text="授業", score=0.95, box=[510, 1030, 50, 30]),
                    ])
                if node == "ProduceHIF__ProduceHIFCardCustomFlag":
                    return _make_reco([SimpleNamespace(box=[400, 900, 100, 40], score=0.95)])
                return _make_reco([])

            return SimpleNamespace(
                tasker=SimpleNamespace(
                    stopping=False,
                    controller=SimpleNamespace(
                        post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame)),
                        post_click=lambda *_a: SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=True)),
                    ),
                ),
                get_node_data=lambda _n: {"max_hit": 2},
                run_recognition=fake_reco,
            )

        view = self._v2_view({"stamina_pct"})
        with patch.object(COMMON, "_safe_profession_view", return_value=view), \
                patch.object(SCHEDULE, "cv2", None), \
                patch.object(COMMON, "wait_running", return_value=True), \
                patch.object(COMMON, "click_running", return_value=True):
            # 1) 日程（授业）采样 STAMINA_DAY_ROI -> 42
            lesson = SCHEDULE.ProduceHIF__ProduceHIFLessonAuto()
            argv = SimpleNamespace(node_name="ProduceHIF__ProduceHIFLessonFlag", task_detail=SimpleNamespace(task_id=4101))
            self.assertTrue(lesson.run(make_ctx("20/42"), argv))
            self.assertEqual(COMMON.get_task_stamina_max(task_id=4101), 42)
            self.assertEqual(sampled_rois[-1], SHOP.STAMINA_DAY_ROI)

            # 2) 通常商店（相谈直入）采样 STAMINA_SHOP_ROI -> 44
            with COMMON.task_strategy_scope(4101):
                consult = SHOP.ProduceHIF__ProduceHIFConsultAuto()
                consult._shop_finish_guard_active = lambda: False
                consult._delete_card_enabled = lambda _c: False
                consult._finish_consult = lambda _c: None
                self.assertTrue(consult.run_shop(make_ctx("30/44"), wait_for_ready=False))
            self.assertEqual(COMMON.get_task_stamina_max(task_id=4101), 44)
            self.assertEqual(sampled_rois[-1], SHOP.STAMINA_SHOP_ROI)

            # 3) 中场商店（定制主界面）采样 STAMINA_INTERVAL_SHOP_ROI -> 50
            with COMMON.task_strategy_scope(4101):
                custom = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
                custom._done_all = True
                custom._stamina_max_sampled = False
                custom._shop_consumption_stopped = True
                custom._click = lambda *_a, **_k: None
                self.assertEqual(custom._handle_main(make_ctx("35/50"), frame), "exit")
            self.assertEqual(COMMON.get_task_stamina_max(task_id=4101), 50)
            self.assertEqual(sampled_rois[-1], SHOP.STAMINA_INTERVAL_SHOP_ROI)

    def test_p0_11_battle_stamina_pct_b1_to_b2_override_cold_reentry_isolation_and_loop_reset(self):
        from extensions.hif import hud_vision as hv

        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)

        def run_single_battle_snapshot(task_id: int, battle_num: int, turn_num: int, plain_stamina: str):
            captured = {}
            action = PRODUCE.ProduceHIF__ProduceCardsAuto()

            class FakeCtx:
                def __init__(self):
                    self.tasker = SimpleNamespace(
                        stopping=False,
                        controller=SimpleNamespace(
                            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame)),
                        ),
                    )

                def get_node_data(self, _name):
                    return {"max_hit": 2}

                def run_recognition(self, node, _img, pipeline_override=None):
                    if node == "ProduceHIF__ProduceRecognitionSkipRound":
                        return _make_reco([SimpleNamespace(box=[600, 1180, 90, 60], score=0.95)])
                    if node == "ProduceHIF__ProduceRecognitionCards":
                        return _make_reco([SimpleNamespace(label="cards", box=[100, 884, 180, 250], score=0.95)])
                    roi = tuple((pipeline_override or {}).get(node, {}).get("roi", ()))
                    if roi == hv.STAMINA_ROI:
                        return _make_reco([SimpleNamespace(text=plain_stamina, score=0.97, box=[0, 0, 30, 20])])
                    return _make_reco([])

            ctx = FakeCtx()
            action._load_hif_debug = lambda _c: False
            action._load_hif_profession = lambda _c: "集中"
            action._load_config = lambda *_a, **_k: setattr(
                action,
                "card_hud_rules",
                {"脚光+": [{"priority_boost": 2, "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}]}]},
            )
            action._load_hif_battle_drink_policy = lambda: None
            action._load_hif_sequences = lambda: None
            action._wait_until_playable = lambda *_a, **_k: True
            action._wait_running = lambda *_a, **_k: True
            action._detect_battle_number = lambda *_a, **_k: (setattr(action, "_last_turn_count", turn_num) or battle_num)
            action._load_hif_battle_skip = lambda *_a, **_k: False
            action._is_battle_end = lambda *_a, **_k: False
            action._check_battle_progress = lambda *_a, **_k: False
            action._handle_move_cards = lambda *_a, **_k: False
            action._is_drink_detail_open = lambda *_a, **_k: False
            action._read_turn_count = lambda *_a, **_k: turn_num
            action._process_sequence_after = lambda *_a, **_k: False
            action._process_battle_drink_timing = lambda *_a, **_k: False
            action._is_hand_flashing = lambda *_a, **_k: False
            action._identify_card_cached = lambda *_a, **_k: ("脚光+", 0.0)
            action._confirm_card_hand = lambda *_a, **_k: "stable"
            action._hif_probe_unknowns = lambda *_a, **_k: False
            action._process_hud_drink_rules = lambda *_a, **_k: False

            def capture_decide(_c, _hand):
                captured["stamina_max_attr"] = action._battle_stamina_max
                captured["snapshot"] = action._hud_snapshot
                ctx.tasker.stopping = True
                return {"type": "retry"}

            action._decide = capture_decide
            argv = SimpleNamespace(node_name="ProduceHIF__ProduceHIFCardsFlag", task_detail=SimpleNamespace(task_id=task_id))
            with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame):
                self.assertTrue(action.run(ctx, argv))
            return captured

        # 1) 本战 1：战前采到 40 -> 战斗内纯数字 "16" 算出 40.0%
        self.assertTrue(COMMON.record_task_stamina_max(40, task_id=4201))
        b1 = run_single_battle_snapshot(4201, battle_num=1, turn_num=9, plain_stamina="16")
        self.assertEqual(b1["stamina_max_attr"], 40)
        self.assertEqual(b1["snapshot"].stamina, 16)
        self.assertEqual(b1["snapshot"].stamina_max, 40)
        self.assertEqual(b1["snapshot"].stamina_pct, 40.0)

        # 2) 本战 1 -> 本战 2：中场覆写最大体力 40 -> 50 -> 本战 2 纯数字 "25" 按 50 算出 50.0%
        self.assertTrue(COMMON.record_task_stamina_max(50, task_id=4201))
        b2 = run_single_battle_snapshot(4201, battle_num=2, turn_num=12, plain_stamina="25")
        self.assertEqual(b2["stamina_max_attr"], 50)
        self.assertEqual(b2["snapshot"].stamina, 25)
        self.assertEqual(b2["snapshot"].stamina_max, 50)
        self.assertEqual(b2["snapshot"].stamina_pct, 50.0)

        # 3) 崩溃冷重入（新 task_id 无战前缓存）：保守 None，不虚报百分比
        cold = run_single_battle_snapshot(4202, battle_num=2, turn_num=8, plain_stamina="18")
        self.assertIsNone(cold["stamina_max_attr"])
        self.assertEqual(cold["snapshot"].stamina, 18)
        self.assertIsNone(cold["snapshot"].stamina_max)
        self.assertIsNone(cold["snapshot"].stamina_pct)
        self.assertFalse(hv.evaluate_condition({"metric": "stamina_pct", "op": "<=", "value": 50}, cold["snapshot"]))

        # 4) 跨 task_id 隔离 + ProduceLoopResetAuto 仅清理本 task_id 体力与战斗会话缓存
        self.assertTrue(COMMON.record_task_stamina_max(64, task_id=4203))
        COMMON.save_task_battle_session({"battle_number": 1}, task_id=4201)
        COMMON.save_task_battle_session({"battle_number": 2}, task_id=4203)
        self.assertEqual(COMMON.get_task_stamina_max(task_id=4201), 50)
        self.assertIsNone(COMMON.get_task_stamina_max(task_id=4202))
        self.assertEqual(COMMON.get_task_stamina_max(task_id=4203), 64)

        reset_ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            get_node_data=lambda _n: {"max_hit": 2},
            clear_hit_count=lambda _n: None,
        )
        reset_argv = SimpleNamespace(node_name="ProduceHIF__ProduceLoop", task_detail=SimpleNamespace(task_id=4201))
        self.assertTrue(ENTRY.ProduceHIF__ProduceLoopResetAuto().run(reset_ctx, reset_argv))
        self.assertIsNone(COMMON.get_task_stamina_max(task_id=4201))
        self.assertIsNone(COMMON.get_task_battle_session(task_id=4201))
        self.assertEqual(COMMON.get_task_stamina_max(task_id=4203), 64)
        self.assertEqual(COMMON.get_task_battle_session(task_id=4203), {"battle_number": 2})


class GreenMaskPointerAndFullPowerTest(unittest.TestCase):
    def _new_action(self, profession="全力"):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = profession
        action._last_turn_count = 6
        action._pending_extra_turns = 0
        action._extra_turn_read_confirmed = True
        action._active_pointer_state = None
        action._active_pointer_box = None
        action._active_pointer_score = None
        action._active_pointer_neutral = False
        action._active_pointer_result = None
        action._active_pointer_candidates = None
        action._full_power_value = None
        action.conditional_priority_rules = {}
        action.use_conditions = {}
        action.card_hud_rules = {}
        action._sequence_conditions = {}
        action._drink_hud_rules = []
        action._hud_required_metrics = None
        return action

    def test_upstream_pointer_and_internal_templates_exist_with_pinned_sha256(self):
        from extensions.hif import hud_vision as hv

        self.assertEqual(hv.HUD_UPSTREAM_STANCE_SOURCE_COMMIT, "f23ef94465370294e12396abdffaab99e7788744")
        self.assertEqual(len(hv.POINTER_TEMPLATES), 4)
        self.assertEqual(len(hv.HUD_FIXED_BADGE_TEMPLATES), 1)
        self.assertEqual(len(hv.HUD_INTERNAL_BUFF_TEMPLATES), 1)
        for entry in (*hv.POINTER_TEMPLATES, *hv.HUD_FIXED_BADGE_TEMPLATES, *hv.HUD_INTERNAL_BUFF_TEMPLATES):
            rel = entry["template"]
            path = RESOURCE_ROOT / "base/image" / rel
            self.assertTrue(path.is_file(), f"缺少上游绿幕模板: {path}")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), entry["template_sha256"], rel)
            self.assertTrue(entry["green_mask"])
            self.assertEqual(entry["method"], 10001)
        readme = (HUD_BUFFS_DIR / "README.md").read_text(encoding="utf-8")
        for token in (
            "f23ef94465370294e12396abdffaab99e7788744",
            "stance_neutral.png",
            "additional_card_uses.png",
            "double_card_effect_inactive.png",
        ):
            self.assertIn(token, readme)

    def test_four_green_mask_pointer_competition_and_ambiguity_margin(self):
        action = self._new_action("全力")
        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)
        scanned = []

        def run_scan(scores_by_tpl):
            scanned.clear()

            def fake_reco(node, _img, pipeline_override=None):
                spec = (pipeline_override or {}).get(node, {})
                tpl = spec.get("template")
                scanned.append((tpl, spec.get("green_mask"), spec.get("method")))
                if tpl in scores_by_tpl:
                    box, score = scores_by_tpl[tpl]
                    return _make_reco([SimpleNamespace(box=box, score=score)])
                return _make_reco([])

            return action._read_active_pointer_state(SimpleNamespace(run_recognition=fake_reco), frame)

        # 1) 全量扫描 4 张绿幕指针模板，不按首命中短路；最高分 stance_full_power 胜过 stance_strength
        state = run_scan({
            "hif/hud_buffs/stance_strength.png": ([14, 232, 56, 56], 0.945),
            "hif/hud_buffs/stance_full_power.png": ([14, 232, 56, 56], 0.985),
        })
        self.assertEqual(state, "全力")
        self.assertEqual(len(scanned), 4)
        self.assertTrue(all(gm is True and method == 10001 for _, gm, method in scanned))
        self.assertEqual(action._active_pointer_box, [14, 232, 56, 56])
        self.assertFalse(action._active_pointer_neutral)

        # 2) stance_preservation 阈值为 0.98，0.97 未达标返回 None
        self.assertIsNone(run_scan({"hif/hud_buffs/stance_preservation.png": ([14, 232, 56, 56], 0.97)}))
        self.assertFalse(action._active_pointer_result["ambiguous"])

        # 3) 竞争分差 0.015 < POINTER_AMBIGUITY_MARGIN(0.025) -> 歧义拒判
        self.assertIsNone(
            run_scan({
                "hif/hud_buffs/stance_preservation.png": ([14, 232, 56, 56], 0.985),
                "hif/hud_buffs/stance_strength.png": ([14, 232, 56, 56], 0.970),
            })
        )
        self.assertTrue(action._active_pointer_result["ambiguous"])
        self.assertIsNone(action._active_pointer_box)

        # 4) stance_neutral 净胜 -> 对外返回 None，但内部记录 _active_pointer_neutral 与实测 box
        self.assertIsNone(run_scan({"hif/hud_buffs/stance_neutral.png": ([14, 232, 56, 56], 0.965)}))
        self.assertTrue(action._active_pointer_neutral)
        self.assertEqual(action._active_pointer_box, [14, 232, 56, 56])
        self.assertFalse(action._active_pointer_result["ambiguous"])

    def test_stance_neutral_secondary_charge_confirmation_ignores_only_matched_box(self):
        from extensions.hif import hud_vision as hv

        # 构造 6 个可见占槽（slot 0 = stance_neutral，slot 1..5 = 5 个 Buff，slot 6..7 空）
        frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        for slot in range(6):
            cy = round(hv.BUFF_SLOT_BASE_Y + slot * hv.BUFF_SLOT_PITCH_Y)
            _draw_fake_buff_badge(frame, (14, cy - 30, 60, 60))

        neutral_box = [14, 232, 56, 56]
        neutral_def = next(t for t in hv.POINTER_TEMPLATES if t["id"] == "stance_neutral")

        def run_case(charge_text):
            action = self._new_action("全力")
            action._active_pointer_state = None
            action._active_pointer_neutral = True
            action._active_pointer_box = list(neutral_box)
            action._active_pointer_candidates = [
                {
                    "id": "stance_neutral",
                    "state": None,
                    "canonical_state": None,
                    "neutral": True,
                    "box": list(neutral_box),
                    "score": 0.97,
                    "threshold": 0.93,
                    "ambiguity_margin": hv.POINTER_AMBIGUITY_MARGIN,
                    "definition": neutral_def,
                }
            ]
            seen_ignored = []
            orig_complete = hv.is_buff_sidebar_complete

            def spy_complete(*args, **kwargs):
                seen_ignored.append(kwargs.get("ignored_boxes"))
                return orig_complete(*args, **kwargs)

            def fake_reco(node, _img, pipeline_override=None):
                spec = (pipeline_override or {}).get(node, {})
                if spec.get("recognition") == "TemplateMatch":
                    if spec.get("template") == "hif/hud_buffs/good_condition.png":
                        return _make_reco([SimpleNamespace(box=[14, 294, 56, 56], score=0.97)])
                    return _make_reco([])
                roi = tuple(spec.get("roi", ()))
                if roi[0] >= 100 and roi[1] < 290:
                    return _make_reco([SimpleNamespace(text=charge_text, score=0.95, box=[0, 0, 24, 24])]) if charge_text else _make_reco([])
                return _make_reco([SimpleNamespace(text="3ターン", score=0.96, box=[0, 0, 50, 20])])

            with patch.object(hv, "is_buff_sidebar_complete", side_effect=spy_complete):
                snap = action._sample_hud_snapshot(
                    SimpleNamespace(run_recognition=fake_reco),
                    frame,
                    required_metrics={"buff:good_condition"},
                    pointer_checked=True,
                    full_power_checked=False,
                )
            return snap, seen_ignored

        # 蓄力二次确认读出 "4"：仅将实测 neutral_box 入 ignored_boxes -> 余 5 槽 < 6 -> buffs_complete=True
        snap_ok, ignored_ok = run_case("4")
        self.assertEqual(snap_ok.full_power, 4)
        self.assertEqual(snap_ok.buffs, {"good_condition": 3})
        self.assertTrue(snap_ok.buffs_complete)
        self.assertEqual(ignored_ok, [(neutral_box,)])
        self.assertNotEqual(ignored_ok[0][0], hv.POINTER_SLOT_ROI)

        # 蓄力二次确认未读出 -> ignored_boxes 为空 -> 6 槽判截断 buffs_complete=False
        snap_no, ignored_no = run_case(None)
        self.assertIsNone(snap_no.full_power)
        self.assertEqual(snap_no.buffs, {"good_condition": 3})
        self.assertFalse(snap_no.buffs_complete)
        self.assertEqual(ignored_no, [()])

    def test_slot0_buff_iou_arbitration_clears_pointer_and_full_power_on_ambiguity(self):
        from extensions.hif import hud_vision as hv

        frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        ptr_box = [14, 233, 56, 56]
        overlap_buff_box = [16, 235, 56, 56]  # IoU ≈ 0.87 >= 0.45
        slot1_buff_box = [14, 294, 56, 56]    # IoU = 0.0
        self.assertGreaterEqual(hv.box_iou(ptr_box, overlap_buff_box), hv.POINTER_BUFF_OVERLAP_IOU)
        self.assertEqual(hv.box_iou(ptr_box, slot1_buff_box), 0.0)

        strength_def = next(t for t in hv.POINTER_TEMPLATES if t["id"] == "stance_strength")

        def setup_action():
            action = self._new_action("強気")
            action._active_pointer_state = "強気"
            action._active_pointer_box = list(ptr_box)
            action._active_pointer_score = 0.95
            action._active_pointer_neutral = False
            action._active_pointer_candidates = [
                {
                    "id": "stance_strength",
                    "state": "強気",
                    "canonical_state": "strong",
                    "neutral": False,
                    "box": list(ptr_box),
                    "score": 0.95,
                    "threshold": 0.94,
                    "ambiguity_margin": hv.POINTER_AMBIGUITY_MARGIN,
                    "definition": strength_def,
                }
            ]
            action._full_power_value = 7
            return action

        # 1) 槽 0 Buff IoU >= 0.45 且得分 0.94 >= 0.95 - 0.025 -> 仲裁 ambiguous，清空 pointer 与 full_power
        action_conflict = setup_action()

        def conflict_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/concentration.png":
                    return _make_reco([SimpleNamespace(box=overlap_buff_box, score=0.94)])
                return _make_reco([])
            return _make_reco([SimpleNamespace(text="12", score=0.96, box=[0, 0, 30, 20])])

        snap_conflict = action_conflict._sample_hud_snapshot(
            SimpleNamespace(run_recognition=conflict_reco),
            frame,
            required_metrics={"pointer_state", "full_power", "buff:concentration"},
            pointer_checked=True,
            full_power_checked=True,
        )
        self.assertIsNone(snap_conflict.pointer_state)
        self.assertIsNone(snap_conflict.full_power)
        self.assertFalse(snap_conflict.buffs_complete)
        self.assertIsNone(action_conflict._active_pointer_state)
        self.assertIsNone(action_conflict._active_pointer_box)
        self.assertIsNone(action_conflict._full_power_value)
        self.assertTrue(action_conflict._active_pointer_result["ambiguous"])
        self.assertEqual(action_conflict._active_pointer_result["reason"], "conflicts_with_buff_icon")

        # 2) Buff 在槽 1（无重叠）-> 指针与 full_power 均保留，buffs_complete=True
        action_clean = setup_action()

        def clean_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/concentration.png":
                    return _make_reco([SimpleNamespace(box=slot1_buff_box, score=0.97)])
                return _make_reco([])
            return _make_reco([SimpleNamespace(text="12", score=0.96, box=[0, 0, 30, 20])])

        snap_clean = action_clean._sample_hud_snapshot(
            SimpleNamespace(run_recognition=clean_reco),
            frame,
            required_metrics={"pointer_state", "full_power", "buff:concentration"},
            pointer_checked=True,
            full_power_checked=True,
        )
        self.assertEqual(snap_clean.pointer_state, "strong")
        self.assertEqual(snap_clean.full_power, 7)
        self.assertEqual(snap_clean.buffs, {"concentration": 12})
        self.assertTrue(snap_clean.buffs_complete)

    def test_full_power_fallback_wide_roi_anti_bare_max_and_strength_profession_sampling(self):
        from extensions.hif import hud_vision as hv

        self.assertEqual(hv.FULL_POWER_VALUE_FALLBACK_ROI, (108, 238, 65, 46))
        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)

        # 1) 宽回退框内多数字歧义（"8" 与 "12"）拒绝裸 max，保守返回 None
        action_amb = self._new_action("強気")
        seen_rois = []

        def amb_reco(node, _img, pipeline_override=None):
            roi = tuple((pipeline_override or {}).get(node, {}).get("roi", ()))
            seen_rois.append(roi)
            if roi == hv.FULL_POWER_VALUE_FALLBACK_ROI:
                return _make_reco([
                    SimpleNamespace(text="8", score=0.91, box=[0, 0, 20, 20]),
                    SimpleNamespace(text="12", score=0.93, box=[24, 0, 24, 20]),
                ])
            return _make_reco([])

        self.assertIsNone(action_amb._read_full_power_value(SimpleNamespace(run_recognition=amb_reco), frame))
        self.assertIn(hv.FULL_POWER_VALUE_FALLBACK_ROI, seen_rois)

        # 2) 双相对偏移框数值分歧（"5" vs "15"）-> 拒绝并返回 None
        action_div = self._new_action("強気")
        action_div._active_pointer_box = [14, 232, 56, 56]

        def div_reco(node, _img, pipeline_override=None):
            roi = tuple((pipeline_override or {}).get(node, {}).get("roi", ()))
            if roi == (106, 238, 65, 40):
                return _make_reco([SimpleNamespace(text="5", score=0.92, box=[0, 0, 20, 20])])
            if roi == (111, 240, 60, 38):
                return _make_reco([SimpleNamespace(text="15", score=0.93, box=[0, 0, 24, 20])])
            return _make_reco([])

        self.assertIsNone(action_div._read_full_power_value(SimpleNamespace(run_recognition=div_reco), frame))

        # 3) 偏移框均空 -> 回退宽框 + 3× 放大读出两位数 "12"
        action_fb = self._new_action("強気")
        action_fb._active_pointer_box = [14, 232, 56, 56]
        fb_shapes = []

        def fb_reco(node, img, pipeline_override=None):
            if img.shape != (1280, 720, 3):
                fb_shapes.append(img.shape)
                return _make_reco([SimpleNamespace(text="12", score=0.96, box=[0, 0, 60, 40])])
            return _make_reco([])

        self.assertEqual(action_fb._read_full_power_value(SimpleNamespace(run_recognition=fb_reco), frame), 12)
        self.assertEqual(fb_shapes, [(46 * 3, 65 * 3, 3)])

        # 4) 強気职业惰性采样 full_power 与条件优先级联动
        action_str = self._new_action("強気")
        action_str.priority_index = {"A+": 5, "B+": 2}
        action_str.conditional_priority_rules = {"A+": {"priority": 0, "full_power_lt": 10}}

        def strength_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/stance_strength.png":
                    return _make_reco([SimpleNamespace(box=[14, 232, 56, 56], score=0.97)])
                return _make_reco([])
            return _make_reco([SimpleNamespace(text="8", score=0.96, box=[0, 0, 24, 24])])

        snap_str = action_str._sample_hud_snapshot(
            SimpleNamespace(run_recognition=strength_reco),
            frame,
            required_metrics={"pointer_state", "full_power"},
        )
        self.assertEqual(snap_str.pointer_state, "strong")
        self.assertEqual(snap_str.full_power, 8)
        self.assertEqual(action_str._full_power_value, 8)
        action_str._hud_snapshot = snap_str
        hand = [
            {"key": "A+", "box": [0, 884, 180, 250], "conf": 0.90},
            {"key": "B+", "box": [200, 884, 180, 250], "conf": 0.95},
        ]
        self.assertEqual(action_str._decide(None, hand)["key"], "A+")

        # 5) _run_battle 主循环对 強気 同样执行指针与 full_power 采样
        battle_action = self._new_action("強気")
        sampled_flags = {}

        class FakeBattleCtx:
            def __init__(self):
                self.tasker = SimpleNamespace(
                    stopping=False,
                    controller=SimpleNamespace(
                        post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame)),
                    ),
                )

            def get_node_data(self, _n):
                return {"max_hit": 6}

            def run_recognition(self, node, _img, pipeline_override=None):
                if node == "ProduceHIF__ProduceRecognitionSkipRound":
                    return _make_reco([SimpleNamespace(box=[600, 1180, 90, 60], score=0.95)])
                if node == "ProduceHIF__ProduceRecognitionCards":
                    return _make_reco([SimpleNamespace(label="cards", box=[100, 884, 180, 250], score=0.95)])
                return _make_reco([])

        bctx = FakeBattleCtx()
        battle_action._load_hif_debug = lambda _c: False
        battle_action._load_hif_profession = lambda _c: "強気"
        battle_action._load_config = lambda *_a, **_k: setattr(battle_action, "profession", "強気")
        battle_action._load_hif_battle_drink_policy = lambda: None
        battle_action._load_hif_sequences = lambda: None
        battle_action._wait_until_playable = lambda *_a, **_k: True
        battle_action._wait_running = lambda *_a, **_k: True
        battle_action._detect_battle_number = lambda *_a, **_k: (setattr(battle_action, "_last_turn_count", 12) or 2)
        battle_action._load_hif_battle_skip = lambda *_a, **_k: False
        battle_action._is_battle_end = lambda *_a, **_k: False
        battle_action._check_battle_progress = lambda *_a, **_k: False
        battle_action._handle_move_cards = lambda *_a, **_k: False
        battle_action._is_drink_detail_open = lambda *_a, **_k: False
        battle_action._read_turn_count = lambda *_a, **_k: 12
        battle_action._process_sequence_after = lambda *_a, **_k: False
        battle_action._process_battle_drink_timing = lambda *_a, **_k: False
        battle_action._is_hand_flashing = lambda *_a, **_k: False
        battle_action._identify_card_cached = lambda *_a, **_k: ("脚光+", 0.0)
        battle_action._confirm_card_hand = lambda *_a, **_k: "stable"
        battle_action._hif_probe_unknowns = lambda *_a, **_k: False
        battle_action._read_active_pointer_state = lambda *_a, **_k: "強気"
        battle_action._read_full_power_value = lambda *_a, **_k: 9
        battle_action._process_hud_drink_rules = lambda *_a, **_k: False

        orig_sample = battle_action._sample_hud_snapshot

        def capture_sample(_c, _img, **kwargs):
            sampled_flags.update(kwargs)
            snap = orig_sample(_c, _img, **kwargs)
            sampled_flags["full_power"] = snap.full_power
            sampled_flags["pointer_state"] = snap.pointer_state
            bctx.tasker.stopping = True
            return snap

        battle_action._sample_hud_snapshot = capture_sample
        battle_action._decide = lambda *_a, **_k: {"type": "retry"}
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame):
            self.assertTrue(battle_action._run_battle(bctx, SimpleNamespace(node_name="Test")))
        self.assertTrue(sampled_flags.get("pointer_checked"))
        self.assertTrue(sampled_flags.get("full_power_checked"))
        self.assertEqual(sampled_flags.get("pointer_state"), "strong")
        self.assertEqual(sampled_flags.get("full_power"), 9)


class PlanCAndInternalTemplatesTest(unittest.TestCase):
    def _new_action(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action._last_turn_count = 6
        action._pending_extra_turns = 0
        action._extra_turn_read_confirmed = True
        action._active_pointer_state = None
        action._full_power_value = None
        action.conditional_priority_rules = {}
        action.use_conditions = {}
        action.card_hud_rules = {}
        action._sequence_conditions = {}
        action._drink_hud_rules = []
        action._hud_required_metrics = None
        return action

    def test_plan_c_non_target_buffs_coexist_and_target_gray_zone_rejection(self):
        from extensions.hif import hud_vision as hv

        # 灰区边界 [0.85, threshold)
        self.assertFalse(hv.buff_absence_ambiguous(None, 0.94))
        self.assertFalse(hv.buff_absence_ambiguous(0.849, 0.94))
        self.assertTrue(hv.buff_absence_ambiguous(0.85, 0.94))
        self.assertTrue(hv.buff_absence_ambiguous(0.939, 0.94))
        self.assertFalse(hv.buff_absence_ambiguous(0.94, 0.94))

        # 4 个占槽（slot 0 = 集中，slot 1..3 = 3 个非目标 Buff，slot 6..7 空）不误判截断
        frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        for slot in range(4):
            cy = round(hv.BUFF_SLOT_BASE_Y + slot * hv.BUFF_SLOT_PITCH_Y)
            _draw_fake_buff_badge(frame, (14, cy - 30, 60, 60))

        action = self._new_action()

        def coexist_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/concentration.png":
                    return _make_reco([SimpleNamespace(box=[14, 233, 56, 56], score=0.97)])
                return _make_reco([])
            return _make_reco([SimpleNamespace(text="11", score=0.96, box=[0, 0, 30, 20])])

        snap_coexist = action._sample_hud_snapshot(
            SimpleNamespace(run_recognition=coexist_reco), frame, required_metrics={"buff:concentration"},
        )
        self.assertEqual(snap_coexist.buffs, {"concentration": 11})
        self.assertTrue(snap_coexist.buffs_complete)

        # 未命中的目标 Buff 在未认领槽位落入灰区 [0.85, 0.94) -> 拒判 buffs_complete=False
        clean_frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        action_gray = self._new_action()

        def gray_zone_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/good_condition.png":
                    return _make_reco([SimpleNamespace(box=[14, 294, 56, 56], score=0.89)])
            return _make_reco([])

        snap_gray = action_gray._sample_hud_snapshot(
            SimpleNamespace(run_recognition=gray_zone_reco), clean_frame, required_metrics={"buff:good_condition"},
        )
        self.assertEqual(snap_gray.buffs, {})
        self.assertFalse(snap_gray.buffs_complete)
        self.assertFalse(hv.evaluate_condition({"metric": "buff:good_condition", "op": "<=", "value": 3}, snap_gray))

        # 灰区原始分仅落在已认领槽 0（与 concentration 重叠 IoU >= 0.45）-> 不误报缺失歧义
        action_claimed = self._new_action()

        def claimed_overlap_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                tpl = spec.get("template")
                if tpl == "hif/hud_buffs/concentration.png":
                    return _make_reco([SimpleNamespace(box=[14, 233, 56, 56], score=0.97)])
                if tpl == "hif/hud_buffs/good_condition.png":
                    return _make_reco([SimpleNamespace(box=[14, 233, 56, 56], score=0.89)])
                return _make_reco([])
            return _make_reco([SimpleNamespace(text="11", score=0.96, box=[0, 0, 30, 20])])

        snap_claimed = action_claimed._sample_hud_snapshot(
            SimpleNamespace(run_recognition=claimed_overlap_reco),
            clean_frame,
            required_metrics={"buff:concentration", "buff:good_condition"},
        )
        self.assertEqual(snap_claimed.buffs, {"concentration": 11})
        self.assertTrue(snap_claimed.buffs_complete)

    def test_additional_card_uses_y_ge_680_sidebar_false_never_triggers_truncation(self):
        from extensions.hif import hud_vision as hv

        fixed_def = hv.HUD_FIXED_BADGE_TEMPLATES[0]
        self.assertEqual(fixed_def["id"], "additional_card_uses")
        self.assertFalse(fixed_def["sidebar"])
        self.assertEqual(fixed_def["roi"], hv.ADDITIONAL_CARD_USES_ROI)
        self.assertNotIn("additional_card_uses", hv.ALL_HUD_METRICS)
        self.assertNotIn("double_card_effect", hv.ALL_HUD_METRICS)
        self.assertNotIn("buff:double_card_effect", hv.ALL_HUD_METRICS)

        frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        _draw_fake_buff_badge(frame, (14, 233, 60, 60))   # slot 0：集中
        _draw_fake_buff_badge(frame, (14, 740, 60, 60))   # 固定区 y=740 >= 680：追加使用数

        action = self._new_action()

        def fixed_badge_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                tpl = spec.get("template")
                if tpl == "hif/hud_buffs/concentration.png":
                    return _make_reco([SimpleNamespace(box=[14, 233, 56, 56], score=0.97)])
                if tpl == "hif/hud_buffs/additional_card_uses.png":
                    return _make_reco([SimpleNamespace(box=[14, 740, 56, 56], score=0.96)])
                return _make_reco([])
            roi = tuple(spec.get("roi", ()))
            if roi[1] >= 700:
                return _make_reco([SimpleNamespace(text="1", score=0.97, box=[0, 0, 20, 20])])
            return _make_reco([SimpleNamespace(text="10", score=0.97, box=[0, 0, 30, 20])])

        snap = action._sample_hud_snapshot(
            SimpleNamespace(run_recognition=fixed_badge_reco),
            frame,
            required_metrics={"buff:concentration"},
            sample_additional_card_uses=True,
        )
        self.assertEqual(snap.additional_card_uses, 1)
        self.assertEqual(snap.buffs, {"concentration": 10})
        self.assertTrue(snap.buffs_complete)

    def test_double_card_effect_times_parser_suppresses_repeat_and_miss_preserves_default_followup(self):
        from extensions.hif import hud_vision as hv
        from extensions.hif.followups import Followups

        # 1) times 解析：支持 回/次，严格排斥 % / ターン / ターノ / 夕ーン / 回合 与裸数字
        self.assertEqual(hv.parse_buff_value_tokens([{"text": "1回", "confidence": 0.95}], "times")["value"], 1)
        self.assertEqual(hv.parse_buff_value_tokens([{"text": "2次", "confidence": 0.94}], "times")["value"], 2)
        self.assertIsNone(hv.parse_buff_value_tokens([{"text": "1", "confidence": 0.99}], "times")["value"])
        for bad_text in ("20%", "2ターン", "2ターノ", "2夕ーン", "2回合"):
            res = hv.resolve_buff_number_views([[{"text": bad_text, "confidence": 0.96}]], "times")
            self.assertIsNone(res["value"], bad_text)
            self.assertEqual(res["reason"], "value_unit_conflict", bad_text)

        # 2) 默认集中 followups（国民的アイドル+ -> 脚光+，wait_turns=3）：正向检出抑制 repeat，未命中绝不释放
        rule = {
            "targets": ["脚光+"],
            "wait_turns": 3,
            "wait_after_success": False,
            "target_policy": "reserve_first",
            "drinks": {"before": [], "after": [], "waiting": [], "targets": {}},
        }
        frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        hand_repeat = [{"key": "国民的アイドル+", "box": [0, 884, 180, 250], "conf": 0.95}]
        hand_other = [{"key": "魅惑の視線+", "box": [0, 884, 180, 250], "conf": 0.95}]

        def make_followup_action():
            act = self._new_action()
            act.priority_index = {"国民的アイドル+": 0, "脚光+": 1, "魅惑の視線+": 2}
            act._sequences = {"国民的アイドル+": rule}
            act._followups = Followups({"国民的アイドル+": rule})
            act._followups.committed("国民的アイドル+", "start")
            act._followups.waiting_attempted = True
            return act

        # 2a) 正向检出 double_card_effect=1（OCR "1回"）-> 抑制 repeat 改空过，保持 active 不释放
        act_hit = make_followup_action()

        def hit_double_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            if spec.get("recognition") == "TemplateMatch":
                if spec.get("template") == "hif/hud_buffs/double_card_effect_inactive.png":
                    return _make_reco([SimpleNamespace(box=[14, 233, 56, 56], score=0.97)])
                return _make_reco([])
            return _make_reco([SimpleNamespace(text="1回", score=0.96, box=[0, 0, 40, 20])])

        snap_hit = act_hit._sample_hud_snapshot(
            SimpleNamespace(run_recognition=hit_double_reco),
            frame,
            required_metrics=set(),
            sample_double_card_effect=True,
        )
        self.assertEqual(snap_hit.double_card_effect, 1)
        act_hit._hud_snapshot = snap_hit
        dec_hit = act_hit._decide(None, hand_repeat)
        self.assertEqual(dec_hit["type"], "skip")
        self.assertEqual(act_hit._followups.active, "国民的アイドル+")

        # 2b) 未命中（double_card_effect=None）-> 不释放默认集中 followups：手牌有起点卡走 repeat，无起点卡正常等待空过
        act_miss = make_followup_action()
        snap_miss = act_miss._sample_hud_snapshot(
            SimpleNamespace(run_recognition=lambda *_a, **_k: _make_reco([])),
            frame,
            required_metrics=set(),
            sample_double_card_effect=True,
        )
        self.assertIsNone(snap_miss.double_card_effect)
        act_miss._hud_snapshot = snap_miss
        dec_repeat = act_miss._decide(None, hand_repeat)
        self.assertEqual(dec_repeat["type"], "play")
        self.assertEqual(dec_repeat["key"], "国民的アイドル+")
        self.assertEqual(dec_repeat.get("followup_role"), "repeat")
        self.assertEqual(act_miss._followups.active, "国民的アイドル+")

        dec_wait = act_miss._decide(None, hand_other)
        self.assertEqual(dec_wait["type"], "skip")
        self.assertEqual(act_miss._followups.active, "国民的アイドル+")

        # 3) _run_battle 仅当 followups.active 现身手牌时才开启 sample_double_card_effect，否则保持 False
        for card_in_hand, expect_sample in (("国民的アイドル+", True), ("魅惑の視線+", False)):
            b_act = self._new_action()
            flags = {}

            class FakeCtx:
                def __init__(self):
                    self.tasker = SimpleNamespace(
                        stopping=False,
                        controller=SimpleNamespace(
                            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame)),
                        ),
                    )

                def get_node_data(self, _n):
                    return {"max_hit": 2}

                def run_recognition(self, node, _img, pipeline_override=None):
                    if node == "ProduceHIF__ProduceRecognitionSkipRound":
                        return _make_reco([SimpleNamespace(box=[600, 1180, 90, 60], score=0.95)])
                    if node == "ProduceHIF__ProduceRecognitionCards":
                        return _make_reco([SimpleNamespace(label="cards", box=[100, 884, 180, 250], score=0.95)])
                    return _make_reco([])

            fctx = FakeCtx()
            b_act._load_hif_debug = lambda _c: False
            b_act._load_hif_profession = lambda _c: "集中"
            b_act._load_config = lambda *_a, **_k: None
            b_act._load_hif_battle_drink_policy = lambda: None

            def load_seqs(act=b_act):
                act._sequences = {"国民的アイドル+": rule}
                act._followups = Followups({"国民的アイドル+": rule})
                act._followups.committed("国民的アイドル+", "start")
                act._followups.waiting_attempted = True

            b_act._load_hif_sequences = load_seqs
            b_act._wait_until_playable = lambda *_a, **_k: True
            b_act._wait_running = lambda *_a, **_k: True
            b_act._detect_battle_number = lambda *_a, **_k: (setattr(b_act, "_last_turn_count", 6) or 2)
            b_act._load_hif_battle_skip = lambda *_a, **_k: False
            b_act._is_battle_end = lambda *_a, **_k: False
            b_act._check_battle_progress = lambda *_a, **_k: False
            b_act._handle_move_cards = lambda *_a, **_k: False
            b_act._is_drink_detail_open = lambda *_a, **_k: False
            b_act._read_turn_count = lambda *_a, **_k: 6
            b_act._process_sequence_after = lambda *_a, **_k: False
            b_act._process_battle_drink_timing = lambda *_a, **_k: False
            b_act._is_hand_flashing = lambda *_a, **_k: False
            b_act._identify_card_cached = lambda *_a, c=card_in_hand, **_k: (c, 0.0)
            b_act._confirm_card_hand = lambda *_a, **_k: "stable"
            b_act._hif_probe_unknowns = lambda *_a, **_k: False
            b_act._process_hud_drink_rules = lambda *_a, **_k: False

            def cap_sample(_c, _img, f=flags, ctx=fctx, **kwargs):
                f.update(kwargs)
                ctx.tasker.stopping = True
                return hv.BattleHudSnapshot(remaining_turns=6)

            b_act._sample_hud_snapshot = cap_sample
            b_act._decide = lambda *_a, **_k: {"type": "retry"}
            with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame):
                self.assertTrue(b_act._run_battle(fctx, SimpleNamespace(node_name="Test")))
            self.assertIs(flags.get("sample_double_card_effect"), expect_sample, card_in_hand)


class ExtraTurnAndHudDrinkIntegrationTest(unittest.TestCase):
    def _new_action(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action.hif_battle_number = 2
        action._drinks_unavailable = False
        action._drink_disabled_names = set()
        action._drink_second_battle_disabled = set()
        action._drink_used_counts = {}
        action._drink_absent_names = set()
        action._drink_attempted_triggers = set()
        action._drink_hud_rules = []
        action._drink_hud_attempted = set()
        action._last_turn_count = None
        action._rollover_epoch = 0
        action._turn_epoch = 0
        return action

    @staticmethod
    def _turn_ctx(turn_text: str, extra_text: str = ""):
        def fake_reco(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceExtraTurnNumber":
                if extra_text:
                    return _make_reco([SimpleNamespace(text=extra_text, score=0.96, box=[100, 120, 40, 24])])
                return _make_reco([])
            if node == "ProduceHIF__ProduceRecognitionScore" and turn_text:
                return _make_reco([SimpleNamespace(text=turn_text, score=0.97, box=[40, 72, 30, 30])])
            return _make_reco([])

        return SimpleNamespace(tasker=SimpleNamespace(stopping=False), run_recognition=fake_reco)

    def test_rollover_epoch_advance_avoids_hud_drink_dedup_collision_on_turns_2_and_1(self):
        from extensions.hif import battle_vision as bv, hud_vision as hv

        action = self._new_action()
        action._register_hud_drink_rule({
            "id": "dr_rem2",
            "name": "初星黒酢",
            "trigger": "remaining_turn",
            "turn": 2,
            "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
        })
        action._register_hud_drink_rule({
            "id": "dr_rem1",
            "name": "烏龍茶",
            "trigger": "remaining_turn",
            "turn": 1,
            "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
        })
        consumed = []
        stock_by_epoch = {
            (0, "初星黒酢"): 1,
            (0, "烏龍茶"): 1,
            (1, "初星黒酢"): 1,
            (1, "烏龍茶"): 1,
        }

        def fake_consume(_c, wanted, *_a, **_k):
            epoch = action._current_turn_epoch()
            for drink_name in wanted:
                if stock_by_epoch.get((epoch, drink_name), 0) > 0:
                    stock_by_epoch[(epoch, drink_name)] -= 1
                    consumed.append(list(wanted))
                    action._last_drink_consume_completed = True
                    return True
            action._last_drink_consume_completed = True
            return False

        action._consume_battle_drinks = fake_consume
        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)
        badge_state = {"val": "absent"}

        with patch.object(MODULES["battle_recognition"], "cv2", None), \
                patch.object(bv, "extra_turn_badge_state", side_effect=lambda *_a, **_k: badge_state["val"]):
            # 1) 常规段 epoch=0，剩余 2 回合 -> 触发 dr_rem2 并写入 (0, 2, 'dr_rem2')
            self.assertEqual(action._read_turn_count(self._turn_ctx("2"), frame), 2)
            snap_e0_t2 = hv.BattleHudSnapshot(remaining_turns=2, stamina=15, stamina_max=40)
            self.assertTrue(action._process_hud_drink_rules(self._turn_ctx("2"), snap_e0_t2))
            self.assertFalse(action._process_hud_drink_rules(self._turn_ctx("2"), snap_e0_t2))
            self.assertIn((0, 2, "dr_rem2"), action._drink_hud_attempted)

            # 2) 常规段 epoch=0，剩余 1 回合（带 +2 徽标）-> 触发 dr_rem1 并写入 (0, 1, 'dr_rem1')
            badge_state["val"] = "present"
            self.assertEqual(action._read_turn_count(self._turn_ctx("1", "+2"), frame), 1)
            snap_e0_t1 = hv.BattleHudSnapshot(remaining_turns=1, stamina=15, stamina_max=40)
            self.assertTrue(action._process_hud_drink_rules(self._turn_ctx("1", "+2"), snap_e0_t1))
            self.assertFalse(action._process_hud_drink_rules(self._turn_ctx("1", "+2"), snap_e0_t1))
            self.assertIn((0, 1, "dr_rem1"), action._drink_hud_attempted)

            # 3) 额外回合转入（+2 消失，连续两帧读出 2）-> rollover_epoch=1, turn_epoch=1
            badge_state["val"] = "absent"
            self.assertIsNone(action._read_turn_count(self._turn_ctx("2"), frame))
            self.assertEqual(action._read_turn_count(self._turn_ctx("2"), frame), 2)
            self.assertEqual(action._rollover_epoch, 1)
            self.assertEqual(action._turn_epoch, 1)

            # 4) 额外回合段 epoch=1，相同剩余回合数 2 与 1 均不撞键，各自正常触发一次
            snap_e1_t2 = hv.BattleHudSnapshot(remaining_turns=2, stamina=15, stamina_max=40)
            self.assertTrue(action._process_hud_drink_rules(self._turn_ctx("2"), snap_e1_t2))
            self.assertFalse(action._process_hud_drink_rules(self._turn_ctx("2"), snap_e1_t2))
            self.assertIn((1, 2, "dr_rem2"), action._drink_hud_attempted)

            self.assertEqual(action._read_turn_count(self._turn_ctx("1"), frame), 1)
            snap_e1_t1 = hv.BattleHudSnapshot(remaining_turns=1, stamina=15, stamina_max=40)
            self.assertTrue(action._process_hud_drink_rules(self._turn_ctx("1"), snap_e1_t1))
            self.assertFalse(action._process_hud_drink_rules(self._turn_ctx("1"), snap_e1_t1))
            self.assertIn((1, 1, "dr_rem1"), action._drink_hud_attempted)

        self.assertEqual(consumed, [["初星黒酢"], ["烏龍茶"], ["初星黒酢"], ["烏龍茶"]])

    def test_timed_remaining_turn_1_drink_waits_when_extra_turn_reserve_present(self):
        from extensions.hif import battle_vision as bv

        action = self._new_action()
        action._drink_imported_names = ["烏龍茶"]
        action._drink_specific_timings = {"烏龍茶": {"mode": "remaining_turn", "turn": 1}}
        consumed = []
        action._consume_battle_drinks = lambda _c, wanted, *_a, **_k: consumed.append(list(wanted)) or True
        frame = np.full((1280, 720, 3), 120, dtype=np.uint8)
        badge_state = {"val": "present"}

        with patch.object(MODULES["battle_recognition"], "cv2", None), \
                patch.object(bv, "extra_turn_badge_state", side_effect=lambda *_a, **_k: badge_state["val"]):
            # 1) 常规剩余 1 回合但有 +2 储备：不提前喝，也不烧掉去重键
            self.assertEqual(action._read_turn_count(self._turn_ctx("1", "+2"), frame), 1)
            self.assertEqual(action._extra_rollover_reserve, 2)
            self.assertFalse(action._process_battle_drink_timing(self._turn_ctx("1", "+2"), 1))
            self.assertEqual(consumed, [])
            self.assertEqual(action._drink_attempted_triggers, set())

            # 2) +2 徽标闪白未确认（ambiguous -> extra=None）：保留储备，仍不提前喝
            badge_state["val"] = "ambiguous"
            self.assertIsNone(action._read_turn_count(self._turn_ctx("1"), frame))
            self.assertEqual(action._extra_rollover_reserve, 2)
            self.assertFalse(action._process_battle_drink_timing(self._turn_ctx("1"), 1))
            self.assertEqual(consumed, [])
            self.assertEqual(action._drink_attempted_triggers, set())

            # 3) 转入额外回合（1 -> 2, epoch=1），再递减至真正末回合（2 -> 1, 无储备）才喝
            badge_state["val"] = "absent"
            self.assertIsNone(action._read_turn_count(self._turn_ctx("2"), frame))
            self.assertEqual(action._read_turn_count(self._turn_ctx("2"), frame), 2)
            self.assertEqual(action._rollover_epoch, 1)
            self.assertEqual(action._read_turn_count(self._turn_ctx("1"), frame), 1)
            self.assertTrue(action._process_battle_drink_timing(self._turn_ctx("1"), 1))
            self.assertEqual(consumed, [["烏龍茶"]])
            self.assertIn((1, "remaining_turn", 1), action._drink_attempted_triggers)

            # 4) 常规无额外回合储备的末回合（epoch=0, extra=0）照常立即触发
            plain_action = self._new_action()
            plain_action._drink_imported_names = ["烏龍茶"]
            plain_action._drink_specific_timings = {"烏龍茶": {"mode": "remaining_turn", "turn": 1}}
            plain_consumed = []
            plain_action._consume_battle_drinks = lambda _c, wanted, *_a, **_k: plain_consumed.append(list(wanted)) or True
            self.assertEqual(plain_action._read_turn_count(self._turn_ctx("1"), frame), 1)
            self.assertTrue(plain_action._process_battle_drink_timing(self._turn_ctx("1"), 1))
            self.assertEqual(plain_consumed, [["烏龍茶"]])
            self.assertIn((0, "remaining_turn", 1), plain_action._drink_attempted_triggers)


if __name__ == "__main__":
    unittest.main()
