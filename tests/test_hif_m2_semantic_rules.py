"""早中期牌库压缩、定制规则过滤、扩展 HUD（含 remaining_card_uses）与手牌感知饮料回归测试。"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np  # noqa: F401 - 须先于 test_hif_behavior 预加载真实 numpy

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from extensions.hif import card_semantics as cs  # noqa: E402
from extensions.hif import hud_vision as hv  # noqa: E402
from extensions.hif import strategy_v2  # noqa: E402
from extensions.hif.followups import Followups  # noqa: E402
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
PRODUCE = _MODS["produce"]

COMMON.STRATEGY_V2_CONFIG_PATH = str(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json")


def _card(
    key: str | None,
    x: int = 10,
    *,
    conf: float = 0.90,
    upgraded: bool | None = True,
    customized: bool | None = None,
    custom_count: int | None = None,
    custom_option_ids: list[int] | None = None,
    extra_play_icon: bool | None = None,
    card_id: int | None = None,
    playable: bool = True,
    yolo_label: str = "cards",
) -> dict:
    item = {
        "key": key,
        "box": [x, 884, 150, 240],
        "conf": conf,
        "upgraded": upgraded,
        "customized": customized,
        "custom_count": custom_count,
        "playable": playable,
        "yolo_label": yolo_label,
    }
    if custom_option_ids is not None:
        item["custom_option_ids"] = list(custom_option_ids)
    if extra_play_icon is not None:
        item["extra_play_icon"] = extra_play_icon
    if card_id is not None:
        item["card_id"] = card_id
    return item


def _seq_rule(
    targets=(),
    *,
    wait_turns: int = 2,
    wait_after_success: bool = False,
    target_policy: str = "reserve_first",
    before=(),
    after=(),
    waiting=(),
):
    return {
        "targets": list(targets),
        "wait_turns": wait_turns,
        "wait_after_success": wait_after_success,
        "target_policy": target_policy,
        "drinks": {
            "before": list(before),
            "after": list(after),
            "waiting": list(waiting),
            "targets": {t: {"before": [], "after": []} for t in targets},
        },
    }


def _make_action(
    profession: str = "集中",
    *,
    early_deck_compression: dict | None = None,
    turn: int = 6,
):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._load_config(profession)
    action._load_hif_battle_drink_policy()
    action._reset_hif_recognition()
    if early_deck_compression is not None:
        action._apply_strategy_v2_battle({"early_deck_compression": early_deck_compression})
    action._followups = None
    action._sequences = {}
    action._sequence_conditions = {}
    action._sequence_custom_filters = {}
    action._sequence_pull_sources = {}
    action._sequence_ids = {}
    action._pull_source_absent = set()
    action._reverse_retrieve_attempted = set()
    action._pull_source_locked_card = None
    action._make_hand_room_turn_used = set()
    action._last_hand_card_count = None
    action.card_hud_rules = {}
    action.use_conditions = {}
    action.conditional_priority_rules = {}
    action.no_extra_turn_keys = set()
    action._last_turn_count = turn
    action._extra_turn_read_confirmed = True
    action._pending_extra_turns = 0
    action._extra_rollover_reserve = None
    action._extra_rollover_seen = None
    action._hud_snapshot = None
    action._hud_required_metrics = None
    action._remaining_card_uses = None
    action._active_pointer_state = None
    action._full_power_value = None
    action._double_effect_pending_count = 0
    action._drink_used_counts = {}
    action._drink_attempted_triggers = set()
    action._drink_hud_attempted = set()
    action._planned_custom_opts = {}
    action.hif_battle_number = 2
    return action


class EarlyCompressionConfigAndCustomVariantRulesTest(unittest.TestCase):
    def test_early_deck_compression_validation_and_ignores_legacy_decision_mode(self):
        action = _make_action()
        self.assertEqual(
            action.early_deck_compression,
            {"enabled": False, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )
        self.assertFalse(hasattr(action, "decision_mode"))
        self.assertFalse(hasattr(action, "record_card_played"))
        self.assertFalse(hasattr(action, "_held_cards_shadow"))

        # 遗留 decision_mode 键静默忽略不报错
        action._apply_strategy_v2_battle({"decision_mode": "hybrid"})
        action._apply_strategy_v2_battle({"decision_mode": "legacy"})
        self.assertEqual(action.early_deck_compression["enabled"], False)

        action._apply_strategy_v2_battle({"early_deck_compression": {"enabled": True}})
        self.assertEqual(
            action.early_deck_compression,
            {"enabled": True, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )

        action._apply_strategy_v2_battle(
            {
                "early_deck_compression": {
                    "enabled": True,
                    "min_remaining_turns": 2,
                    "scope": "include_configured",
                    "priority": 11.5,
                    "prioritize_safe_extra_play": False,
                    "exclude_card_ids": [79, 79, 99],
                }
            }
        )
        self.assertEqual(
            action.early_deck_compression,
            {
                "enabled": True,
                "min_remaining_turns": 2,
                "scope": "include_configured",
                "priority": 11.5,
                "prioritize_safe_extra_play": False,
                "exclude_card_ids": [79, 99],
            },
        )

        # 默认可选字段（priority=None, prioritize_safe_extra_play=True, exclude_card_ids=[]）归一化省略
        action._apply_strategy_v2_battle(
            {
                "early_deck_compression": {
                    "enabled": True,
                    "min_remaining_turns": 4,
                    "scope": "unconfigured_only",
                    "priority": None,
                    "prioritize_safe_extra_play": True,
                    "exclude_card_ids": [],
                }
            }
        )
        self.assertEqual(
            action.early_deck_compression,
            {"enabled": True, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )

        action._apply_strategy_v2_battle({"early_deck_compression": None})
        self.assertEqual(
            action.early_deck_compression,
            {"enabled": False, "min_remaining_turns": 4, "scope": "unconfigured_only"},
        )

        bad_configs = (
            "enabled",
            True,
            {"enabled": "yes"},
            {"enabled": 1},
            {"enabled": True, "min_remaining_turns": 1},
            {"enabled": True, "min_remaining_turns": 13},
            {"enabled": True, "min_remaining_turns": True},
            {"enabled": True, "scope": "all"},
            {"enabled": True, "scope": None},
            {"enabled": True, "priority": -1},
            {"enabled": True, "priority": True},
            {"enabled": True, "priority": float("nan")},
            {"enabled": True, "priority": "11.5"},
            {"enabled": True, "prioritize_safe_extra_play": 1},
            {"enabled": True, "prioritize_safe_extra_play": None},
            {"enabled": True, "exclude_card_ids": "79"},
            {"enabled": True, "exclude_card_ids": [0]},
            {"enabled": True, "exclude_card_ids": [True]},
            {"enabled": True, "extra_field": 1},
        )
        for bad_cfg in bad_configs:
            with self.subTest(bad_cfg=bad_cfg):
                with self.assertRaises(COMMON.HifConfigError):
                    action._apply_strategy_v2_battle({"early_deck_compression": bad_cfg})

    def test_card_rules_custom_filter_min_count_and_option_ids_with_fail_safe(self):
        action = _make_action()
        action.priority_index = {"脚光+": 5, "存在感+": 2}
        action._apply_strategy_v2_battle(
            {
                "card_rules": [
                    {
                        "card_id": 762,
                        "priority_override": 0.5,
                        "custom_filter": "customized",
                        "min_custom_count": 2,
                        "custom_option_ids": [18],
                        "conditions": [],
                    }
                ]
            }
        )

        reg_18 = {
            762: {
                "variants": [{"count": 2, "options": {18: 1, 2: 1}, "source": "detail"}],
                "uncustomized_possible": True,
            }
        }
        c_none = _card("脚光+", 10, customized=None, custom_count=2)
        c_plain = _card("脚光+", 170, customized=False, custom_count=None)
        c_cnt1 = _card("脚光+", 330, customized=True, custom_count=1)
        c_ok = _card("脚光+", 490, customized=True, custom_count=2)
        c_other = _card("存在感+", 650, customized=False)

        with patch.object(COMMON, "get_task_custom_registry", return_value=reg_18, create=True):
            self.assertEqual(action._decide(None, [c_none, c_plain, c_cnt1, c_other])["key"], "存在感+")
            dec = action._decide(None, [c_plain, c_cnt1, c_ok, c_other])
            self.assertEqual((dec["key"], dec["box"]), ("脚光+", c_ok["box"]))

        with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
            self.assertEqual(action._decide(None, [c_ok, c_other])["key"], "存在感+")
            c_direct = _card("脚光+", 490, customized=True, custom_count=2, custom_option_ids=[18])
            self.assertEqual(action._decide(None, [c_direct, c_other])["key"], "脚光+")

        reg_conflict = {
            762: {
                "variants": [
                    {"count": 2, "options": {18: 1, 2: 1}, "source": "interval"},
                    {"count": 2, "options": {3: 1, 2: 1}, "source": "interval"},
                ],
                "uncustomized_possible": False,
            }
        }
        with patch.object(COMMON, "get_task_custom_registry", return_value=reg_conflict, create=True):
            self.assertEqual(action._decide(None, [c_ok, c_other])["key"], "存在感+")

    def test_uncustomized_filter_and_duplicate_copy_override_not_clobbered(self):
        action = _make_action()
        action.priority_index = {"脚光+": 5, "存在感+": 2}
        action._apply_strategy_v2_battle(
            {
                "card_rules": [
                    {
                        "card_id": 762,
                        "priority_override": 0.5,
                        "custom_filter": "uncustomized",
                        "conditions": [],
                    }
                ]
            }
        )
        c_custom = _card("脚光+", 10, customized=True, custom_count=1, conf=0.99)
        c_unknown = _card("脚光+", 170, customized=None, conf=0.95)
        c_plain = _card("脚光+", 330, customized=False, conf=0.70)
        c_other = _card("存在感+", 490)

        self.assertEqual(action._decide(None, [c_custom, c_unknown, c_other])["key"], "存在感+")
        dec = action._decide(None, [c_custom, c_plain, c_other])
        self.assertEqual((dec["key"], dec["box"]), ("脚光+", c_plain["box"]))

    def test_play_sequences_source_and_target_custom_filters(self):
        action = _make_action()
        action.priority_index = {"国民的アイドル+": 0, "脚光+": 1, "存在感+": 2}
        rules = {"国民的アイドル+": _seq_rule(("脚光+",), wait_turns=2, target_policy="reserve_first", before=("初星黒酢",))}
        action._sequences = rules
        action._followups = Followups(rules, source_allowed=action._sequence_reserve_allowed)
        action._sequence_custom_filters = {
            "国民的アイドル+": {"source": "customized", "target": "customized"},
        }

        idle_plain = _card("国民的アイドル+", 10, customized=False)
        idle_unknown = _card("国民的アイドル+", 170, customized=None)
        other = _card("存在感+", 330)
        dec_plain = action._decide(None, [idle_plain, other])
        self.assertEqual(dec_plain["key"], "国民的アイドル+")
        self.assertNotIn("followup_role", dec_plain)
        self.assertIsNone(action._sequence_play_plan(dec_plain))

        dec_unknown = action._decide(None, [idle_unknown, other])
        self.assertNotIn("followup_role", dec_unknown)
        self.assertIsNone(action._sequence_play_plan(dec_unknown))

        idle_custom = _card("国民的アイドル+", 10, customized=True, custom_count=1)
        dec_start = action._decide(None, [idle_custom, other])
        self.assertEqual(dec_start.get("followup_role"), "start")
        self.assertIsNotNone(action._sequence_play_plan(dec_start))

        spot_plain = _card("脚光+", 10, customized=False)
        spot_unknown = _card("脚光+", 170, customized=None)
        spot_custom = _card("脚光+", 330, customized=True, custom_count=1)
        self.assertEqual(action._decide(None, [spot_plain, other])["key"], "脚光+")
        self.assertEqual(action._decide(None, [spot_custom, other])["key"], "存在感+")

        action._followups.committed("国民的アイドル+", "start")
        action._consume_sequence_drinks = lambda *_a, **_k: False
        self.assertEqual(action._decide(None, [spot_plain, spot_unknown])["type"], "skip")
        dec_tgt = action._decide(None, [spot_plain, spot_custom])
        self.assertEqual((dec_tgt["key"], dec_tgt["box"], dec_tgt.get("followup_role")), ("脚光+", spot_custom["box"], "target"))


class ExtendedHudMetricsAndRemainingUsesTest(unittest.TestCase):
    def test_five_extended_hud_metrics_required_evaluation_and_fail_safe(self):
        action = _make_action(turn=4)
        action.priority_index = {"脚光+": 5, "存在感+": 2}
        action._apply_strategy_v2_battle(
            {
                "card_rules": [
                    {
                        "card_id": 762,
                        "priority_override": 0.5,
                        "conditions": [
                            {"metric": "additional_card_uses", "op": ">=", "value": 1},
                            {"metric": "remaining_card_uses", "op": ">=", "value": 2},
                            {"metric": "double_card_effect", "op": "==", "value": 0},
                            {"metric": "is_final_attr_turn", "op": "==", "value": True},
                            {"metric": "turns_until_last_main_attr", "op": "<=", "value": 2},
                        ],
                    }
                ]
            }
        )
        req = _MODS["battle_decision"].BattleDecisionMixin._required_hud_metrics(action)
        self.assertEqual(
            req,
            {
                "additional_card_uses",
                "remaining_card_uses",
                "double_card_effect",
                "is_final_attr_turn",
                "turns_until_last_main_attr",
            },
        )
        self.assertEqual(action._active_hud_metrics_for_hand([_card("脚光+")]), req)

        hand = [_card("脚光+", 10), _card("存在感+", 170)]

        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=4)
        self.assertEqual(action._decide(None, hand)["key"], "存在感+")

        action._hud_snapshot = {
            "remaining_turns": 3,
            "additional_card_uses": 1,
            "remaining_card_uses": 2,
            "double_card_effect": 0,
            "is_final_attr_turn": True,
            "turns_until_last_main_attr": 2,
        }
        self.assertEqual(action._decide(None, hand)["key"], "脚光+")

        action._hud_snapshot = {
            "remaining_turns": 3,
            "additional_card_uses": 1,
            "remaining_card_uses": 1,
            "double_card_effect": 0,
            "is_final_attr_turn": True,
            "turns_until_last_main_attr": 2,
        }
        self.assertEqual(action._decide(None, hand)["key"], "存在感+")

        # 仅含 additional_card_uses 时回退推算 1 + additional_card_uses
        action._ring_remaining_types = (1, 2, 1)
        action._last_turn_count = 3
        action._hud_snapshot = hv.BattleHudSnapshot(
            remaining_turns=3,
            extra_turn=0,
            additional_card_uses=2,
            double_card_effect=0,
        )
        self.assertTrue(action._evaluate_hud_condition({"metric": "remaining_card_uses", "op": "==", "value": 3}))
        self.assertTrue(action._evaluate_hud_condition({"metric": "is_final_attr_turn", "op": "==", "value": True}))
        self.assertTrue(action._evaluate_hud_condition({"metric": "is_final_attr_turn", "op": "!=", "value": False}))
        self.assertTrue(action._evaluate_hud_condition({"metric": "turns_until_last_main_attr", "op": "==", "value": 2}))
        self.assertEqual(action._decide(None, hand)["key"], "脚光+")

        # 仅标量 _remaining_card_uses 时生效，切换新快照后不泄漏旧值
        action._hud_snapshot = None
        action._remaining_card_uses = 2
        self.assertTrue(action._evaluate_hud_condition({"metric": "remaining_card_uses", "op": ">=", "value": 2}))
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=3)
        self.assertFalse(action._evaluate_hud_condition({"metric": "remaining_card_uses", "op": ">=", "value": 1}))

        action._ring_remaining_types = None
        action._extra_turn_read_confirmed = False
        action._pending_extra_turns = None
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=2)
        self.assertFalse(action._evaluate_hud_condition({"metric": "turns_until_last_main_attr", "op": "<=", "value": 2}))

    def test_remaining_card_uses_logged_only_when_multi_action_or_referenced(self):
        action = _make_action(turn=5)
        action.priority_index = {"脚光+": 0, "存在感+": 1}
        hand = [_card("脚光+", 10), _card("存在感+", 170)]
        logs: list[str] = []
        action._hif_log_changed = lambda slot, msg, *a, **k: logs.append(msg)

        # 未引用且剩余行动=1 不刷屏
        action._hud_snapshot = {"remaining_turns": 5, "remaining_card_uses": 1}
        action._decide(None, hand)
        self.assertTrue(logs and "技能卡使用次数=" not in logs[-1])

        # 剩余行动>=2 简洁输出
        action._hud_snapshot = {"remaining_turns": 5, "remaining_card_uses": 2}
        action._decide(None, hand)
        self.assertIn("技能卡使用次数=2", logs[-1])

        # 策略引用时即使=1 也输出
        action._apply_strategy_v2_battle(
            {"card_rules": [{"card_id": 762, "priority_boost": 1, "conditions": [{"metric": "remaining_card_uses", "op": ">=", "value": 1}]}]}
        )
        action._hud_snapshot = {"remaining_turns": 5, "remaining_card_uses": 1}
        action._decide(None, hand)
        self.assertIn("技能卡使用次数=1", logs[-1])

        # 全力职业分支同样输出
        fp = _make_action("全力", turn=5)
        fp.priority_index = {"存在感+": 0}
        fp_logs: list[str] = []
        fp._hif_log_changed = lambda slot, msg, *a, **k: fp_logs.append(msg)
        fp._hud_snapshot = {"remaining_turns": 5, "remaining_card_uses": 3}
        fp._decide(None, [_card("存在感+", 10)])
        self.assertIn("技能卡使用次数=3", fp_logs[-1])


class NoBlackBoxInterventionTest(unittest.TestCase):
    def test_disabled_compression_and_zero_black_box_interventions(self):
        act = _make_action(turn=10)
        act.priority_index = {}
        act.unconfigured_card_preference = {"mode": "none", "prefer_upgraded": False}
        hand_unconf = [
            _card("アピールの基本+", 10, conf=0.98),
            _card("ステージングの基本+", 170, conf=0.70),
        ]
        self.assertEqual(act._decide(None, hand_unconf)["key"], "アピールの基本+")

        # 未开启压缩时 0 动免费压缩卡绝不擅自插队
        act.priority_index = {
            "脚光+": 0,
            "存在感+": 1,
            "魅惑の視線+": 2,
            "アピールの基本+": 3,
            "飛躍+": 5,
            "アイドル宣言+": 6,
        }
        self.assertEqual(act._decide(None, [_card("脚光+", 10), _card("アイドル宣言+", 170)])["key"], "脚光+")
        self.assertEqual(act._decide(None, [_card("アピールの基本+", 10), _card("アイドル宣言+", 170)])["key"], "アピールの基本+")
        self.assertEqual(act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170)])["key"], "アピールの基本+")

        # 全清零终结技不暗箱锁末回合
        for finisher in ("届いて！+", "世界一の勇気+", "グランドフィナーレ"):
            act.priority_index = {finisher: 0, "存在感+": 3}
            self.assertEqual(act._decide(None, [_card(finisher, 10), _card("存在感+", 170)])["key"], finisher)

        # 保留卡不暗箱降权
        act.priority_index = {"モチベ+": 0, "存在感+": 3}
        self.assertEqual(
            act._decide(None, [_card("モチベ+", 10, customized=True, custom_option_ids=[43]), _card("存在感+", 170)])["key"],
            "モチベ+",
        )

        # 强气姿态不暗箱切态提权
        act_str = _make_action("強気", turn=6)
        reg = cs.load_card_semantics()
        strong_card = next(
            c["name"]
            for c in reg._cards.values()
            if c["traits"]["stance_change"] == "strong" and not c["traits"]["immediate_extra_play"]
        )
        act_str.priority_index = {"アピールの基本+": 4, strong_card: 5}
        act_str._active_pointer_state = "温存"
        self.assertEqual(act_str._decide(None, [_card("アピールの基本+", 10), _card(strong_card, 170)])["key"], "アピールの基本+")

        # 用户 max_uses_per_battle=1 不被定制 37 暗箱放宽
        act.priority_index = {"飛躍+": 0, "存在感+": 3}
        act._card_played_counts["飛躍+"] = 1
        act._apply_strategy_v2_battle({"card_rules": [{"card_id": 79, "max_uses_per_battle": 1, "conditions": []}]})
        self.assertEqual(
            act._decide(None, [_card("飛躍+", 10, customized=True, custom_option_ids=[37]), _card("存在感+", 170)])["key"],
            "存在感+",
        )

        # 饮料不暗箱跳过（无规则约束下按用户配置照常使用）
        act._drink_hud_rules = [
            {
                "id": "r_extract",
                "name": "特製ハツボシエキス",
                "trigger": "hud_condition",
                "turn": None,
                "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                "retrieve_card_names": [],
                "hand_contains_card_ids": [],
                "hand_contains_card_names": [],
                "min_playable_cards": None,
                "first_battle_enabled": True,
                "second_battle_enabled": True,
                "first_battle_max_uses": -1,
            },
            {
                "id": "r_protein",
                "name": "初星ホエイプロテイン",
                "trigger": "hud_condition",
                "turn": None,
                "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                "retrieve_card_names": [],
                "hand_contains_card_ids": [],
                "hand_contains_card_names": [],
                "min_playable_cards": None,
                "first_battle_enabled": True,
                "second_battle_enabled": True,
                "first_battle_max_uses": -1,
            },
            {
                "id": "r_soda",
                "name": "初星スーパーソーダ",
                "trigger": "hud_condition",
                "turn": None,
                "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                "retrieve_card_names": [],
                "hand_contains_card_ids": [],
                "hand_contains_card_names": [],
                "min_playable_cards": None,
                "first_battle_enabled": True,
                "second_battle_enabled": True,
                "first_battle_max_uses": -1,
            },
        ]
        consumed = []
        stock = {"特製ハツボシエキス": 1, "初星ホエイプロテイン": 1, "初星スーパーソーダ": 1}

        def fake_consume(_c, names, *_a, **_k):
            for drink_name in names:
                if stock.get(drink_name, 0) > 0:
                    stock[drink_name] -= 1
                    consumed.append(list(names))
                    act._last_drink_consume_completed = True
                    return True
            act._last_drink_consume_completed = True
            return False

        act._consume_battle_drinks = fake_consume
        ctx = NS(tasker=NS(stopping=False))
        snap_strong2 = {"remaining_turns": 5, "pointer_state": "strong2"}
        self.assertTrue(act._process_hud_drink_rules(ctx, snap_strong2, identified=[_card("最高傑作", 10)]))
        self.assertTrue(act._process_hud_drink_rules(ctx, snap_strong2, identified=[_card("最高傑作", 10)]))
        self.assertTrue(act._process_hud_drink_rules(ctx, snap_strong2, identified=[_card("最高傑作", 10)]))
        self.assertFalse(act._process_hud_drink_rules(ctx, snap_strong2, identified=[_card("最高傑作", 10)]))
        self.assertEqual(
            consumed,
            [["特製ハツボシエキス"], ["初星ホエイプロテイン"], ["初星スーパーソーダ"]],
        )


class EarlyDeckCompressionTest(unittest.TestCase):
    def test_unconfigured_only_compresses_unconfigured_pool_and_never_overrides_configured(self):
        act = _make_action(
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "scope": "unconfigured_only"},
            turn=10,
        )
        act.priority_index = {}
        act.unconfigured_card_preference = {"mode": "none", "remaining_turns_lte": 3, "prefer_upgraded": False}

        hand = [
            _card("アピールの基本+", 10, conf=0.99),
            _card("自己管理の基本+", 170, conf=0.95),
            _card("レスポンスの基本+", 330, conf=0.94),
            _card("ステージングの基本+", 490, conf=0.60),
            _card("眠気", 650, conf=0.99),
        ]
        self.assertEqual(act._decide(None, hand)["key"], "ステージングの基本+")

        # 避开时机敏感卡（自己管理の基本+ 为切温存 timing_sensitive），优先常规卡
        self.assertEqual(
            act._decide(None, [_card("自己管理の基本+", 10, conf=0.99), _card("アピールの基本+", 170, conf=0.60)])["key"],
            "アピールの基本+",
        )

        # 统一压缩契约：早中期安全限 1 回压缩卡（L2b）压过未配置可循环精神卡；同为 L2b 限 1 回卡时尊重 M/A 类型偏好，L2a 安全再动优先
        act.unconfigured_card_preference = {"mode": "mental", "remaining_turns_lte": 3, "prefer_upgraded": False}
        self.assertEqual(
            act._decide(None, [_card("ステージングの基本+", 10, conf=0.99), _card("振る舞いの基本+", 170, conf=0.60)])["key"],
            "ステージングの基本+",
        )
        self.assertEqual(
            act._decide(None, [_card("ステージングの基本+", 10, conf=0.99), _card("表現の基本+", 170, conf=0.60)])["key"],
            "表現の基本+",
        )
        self.assertEqual(
            act._decide(None, [_card("振る舞いの基本+", 10, conf=0.99), _card("表現の基本+", 170, conf=0.60)])["key"],
            "表現の基本+",
        )
        self.assertEqual(
            act._decide(None, [_card("アイドル宣言+", 10, conf=0.60), _card("表現の基本+", 170, conf=0.99)])["key"],
            "アイドル宣言+",
        )

        # unconfigured_only 绝不压过已配置卡（含 safe_free 和 safe_normal）
        act.unconfigured_card_preference = {"mode": "none", "remaining_turns_lte": 3, "prefer_upgraded": False}
        act.priority_index = {
            "脚光+": 0,
            "魅惑の視線+": 1,
            "国民的アイドル+": 2,
            "アピールの基本+": 3,
            "飛躍+": 5,
            "アイドル宣言+": 6,
        }
        self.assertEqual(act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=False)])["key"], "アピールの基本+")
        self.assertEqual(act._decide(None, [_card("アピールの基本+", 10), _card("アイドル宣言+", 170)])["key"], "アピールの基本+")

        # min_remaining_turns 边界与双发窗保护
        act.priority_index = {}
        act._last_turn_count = 4
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10, conf=0.99), _card("ステージングの基本+", 170, conf=0.60)])["key"],
            "ステージングの基本+",
        )
        act._last_turn_count = 3
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10, conf=0.99), _card("ステージングの基本+", 170, conf=0.60)])["key"],
            "アピールの基本+",
        )
        act._last_turn_count = None
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10, conf=0.99), _card("ステージングの基本+", 170, conf=0.60)])["key"],
            "アピールの基本+",
        )
        act._apply_strategy_v2_battle(
            {"early_deck_compression": {"enabled": True, "min_remaining_turns": 2, "scope": "unconfigured_only"}}
        )
        act._last_turn_count = 2
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10, conf=0.99), _card("ステージングの基本+", 170, conf=0.60)])["key"],
            "ステージングの基本+",
        )
        act._last_turn_count = 1
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10, conf=0.99), _card("ステージングの基本+", 170, conf=0.60)])["key"],
            "アピールの基本+",
        )
        act._last_turn_count = 10
        act._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=10, double_card_effect=1)
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10, conf=0.99), _card("ステージングの基本+", 170, conf=0.60)])["key"],
            "アピールの基本+",
        )

    def test_include_configured_compression_safe_free_delayed_traps_and_guardrails(self):
        def make_configured_action(turn: int = 6, min_turns: int = 4):
            act = _make_action(
                early_deck_compression={
                    "enabled": True,
                    "min_remaining_turns": min_turns,
                    "scope": "include_configured",
                },
                turn=turn,
            )
            act.priority_index = {
                "脚光+": 0,
                "魅惑の視線+": 1,
                "国民的アイドル+": 2,
                "アピールの基本+": 3,
                "飛躍+": 5,
                "アイドル宣言+": 6,
            }
            act.unknown_priority = 11
            return act

        # 基础提权：safe_normal 替代非核心不可除外卡；safe_free 优先于 safe_normal
        act = make_configured_action(turn=6)
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "飛躍+",
        )
        self.assertEqual(
            act._decide(
                None,
                [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=False), _card("アイドル宣言+", 330)],
            )["key"],
            "アイドル宣言+",
        )

        # 7 张延迟/条件再行动陷阱卡绝不误判为 safe_free
        reg = cs.load_card_semantics()
        act_trap = make_configured_action(turn=6)
        act_trap.priority_index = {}
        act_trap.unconfigured_card_preference = {"mode": "mental", "prefer_upgraded": False}
        for trap_cid in (599, 581, 525, 349, 413, 509, 627):
            trap_meta = reg.get_card(trap_cid)
            trap_name = trap_meta["name"]
            with self.subTest(trap_cid=trap_cid, trap_name=trap_name):
                self.assertNotEqual(
                    act_trap._effective_compression_tier(
                        _card(trap_name, 170, extra_play_icon=True),
                        act_trap._resolve_card_runtime_traits(_card(trap_name, 170, extra_play_icon=True)),
                    ),
                    "safe_free",
                )

        # 不重排本身限 1 或 0 动卡
        act = make_configured_action(turn=6)
        act.priority_index["本気の趣味+"] = 3
        self.assertEqual(
            act._decide(None, [_card("本気の趣味+", 10, customized=False), _card("飛躍+", 170, customized=False)])["key"],
            "本気の趣味+",
        )
        act = make_configured_action(turn=6)
        act.priority_index["存在感+"] = 3
        self.assertEqual(
            act._decide(None, [_card("存在感+", 10), _card("アイドル宣言+", 170)])["key"],
            "存在感+",
        )

        # 不压过 Top-3 核心卡（safe_normal 与 safe_free 均不越权）
        act = make_configured_action(turn=6)
        act.priority_index["飛躍+"] = 4
        act.priority_index["アイドル宣言+"] = 4
        self.assertEqual(
            act._decide(None, [_card("国民的アイドル+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "国民的アイドル+",
        )
        self.assertEqual(
            act._decide(None, [_card("脚光+", 10), _card("アイドル宣言+", 170)])["key"],
            "脚光+",
        )

        # 不压过命中用户提权规则的卡
        act = make_configured_action(turn=6)
        act.priority_index["アピールの基本+"] = 4
        act.priority_index["飛躍+"] = 5
        act._apply_strategy_v2_battle(
            {"card_rules": [{"card_id": 2, "priority_boost": 1, "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 4}]}]}
        )
        act._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6)
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "アピールの基本+",
        )

        # 旧版未设 priority 的 include_configured 仍不让未配置卡压过已配置卡；全未配置手牌时 L2b 限 1 回压过可循环精神卡
        act = make_configured_action(turn=6)
        act.priority_index["アピールの基本+"] = 9
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("ステージングの基本+", 170, customized=False)])["key"],
            "アピールの基本+",
        )
        act.priority_index = {}
        act.unconfigured_card_preference = {"mode": "mental", "prefer_upgraded": False}
        self.assertEqual(
            act._decide(None, [_card("ステージングの基本+", 10, conf=0.99), _card("振る舞いの基本+", 170, conf=0.60)])["key"],
            "ステージングの基本+",
        )
        self.assertEqual(
            act._decide(None, [_card("ステージングの基本+", 10, conf=0.99), _card("表現の基本+", 170, conf=0.60)])["key"],
            "表現の基本+",
        )

        # COMPRESS_MAX_GAP = 3.0 护栏
        act = make_configured_action(turn=6)
        act.priority_index["飛躍+"] = 6.5
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "アピールの基本+",
        )

        # 双发窗、编排保护、min_remaining_turns 边界
        act = make_configured_action(turn=6)
        act._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6, double_card_effect=1)
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "アピールの基本+",
        )

        act = make_configured_action(turn=6)
        act._sequences = {"アピールの基本+": _seq_rule(("脚光+",))}
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "アピールの基本+",
        )

        act = make_configured_action(turn=5, min_turns=6)
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "アピールの基本+",
        )
        act._last_turn_count = 6
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "飛躍+",
        )

        # 体力安全护栏
        act = make_configured_action(turn=6)
        act._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6, stamina=5, stamina_max=30, genki=0)
        high_cost_safe = next(
            c["name"]
            for c in reg._cards.values()
            if c["traits"]["compression_tier"] == "safe_normal"
            and c["traits"]["base_cost_value"] >= 4
        )
        act.priority_index[high_cost_safe] = 5
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card(high_cost_safe, 170, customized=False)])["key"],
            "アピールの基本+",
        )

        # 定制 37: 制限削除 注册表查验（确证/不确定/计划中均拒压缩，确证非 37 才压缩）
        act = make_configured_action(turn=6)
        reg_37 = {79: {"variants": [{"count": 1, "options": {37: 1}, "source": "detail"}], "uncustomized_possible": False}}
        with patch.object(COMMON, "get_task_custom_registry", return_value=reg_37, create=True):
            self.assertEqual(
                act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=True, custom_count=1)])["key"],
                "アピールの基本+",
            )
        with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
            self.assertEqual(
                act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=True, custom_count=1)])["key"],
                "アピールの基本+",
            )
        act._planned_custom_opts = {79: {37}}
        with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
            self.assertEqual(
                act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=None)])["key"],
                "アピールの基本+",
            )
        act._planned_custom_opts = {}
        reg_non37 = {79: {"variants": [{"count": 1, "options": {1: 1}, "source": "detail"}], "uncustomized_possible": False}}
        with patch.object(COMMON, "get_task_custom_registry", return_value=reg_non37, create=True):
            self.assertEqual(
                act._decide(None, [_card("アピールの基本+", 10), _card("飛躍+", 170, customized=True, custom_count=1)])["key"],
                "飛躍+",
            )


class HandAwareAndRemainingUsesDrinkRulesTest(unittest.TestCase):
    def test_hand_contains_min_playable_and_remaining_card_uses_drink_rules(self):
        cat = strategy_v2.load_catalog()
        act = _make_action(turn=4)
        drinks_cfg = {
            "preferred_drink_ids": [12],
            "battle_rules": [
                {
                    "id": "dr_hand_rem_gate",
                    "drink_id": 12,
                    "trigger": "hud_condition",
                    "conditions": [
                        {"metric": "double_card_effect", "op": "==", "value": 0},
                        {"metric": "turns_until_last_main_attr", "op": "<=", "value": 3},
                        {"metric": "remaining_card_uses", "op": ">=", "value": 2},
                    ],
                    "hand_contains_card_ids": [762],
                    "min_playable_cards": 2,
                }
            ],
        }
        act._apply_strategy_v2_drinks(drinks_cfg, cat.drink_id_to_name, cat.card_id_to_name)
        self.assertIn("remaining_card_uses", act._required_hud_metrics())

        consumed = []
        act._consume_battle_drinks = lambda _c, names, *_a, **_k: (consumed.append(list(names)) or True)
        ctx = NS(tasker=NS(stopping=False))

        # 剩余行动未读出或=1 时 Fail-Safe 拦截
        snap_unknown = hv.BattleHudSnapshot(remaining_turns=4, extra_turn=0, double_card_effect=0)
        self.assertFalse(act._process_hud_drink_rules(ctx, snap_unknown, identified=[_card("脚光+", 10), _card("存在感+", 170)]))
        snap_one = {"remaining_turns": 4, "extra_turn": 0, "double_card_effect": 0, "remaining_card_uses": 1}
        self.assertFalse(act._process_hud_drink_rules(ctx, snap_one, identified=[_card("脚光+", 10), _card("存在感+", 170)]))

        # 剩余行动>=2 但手牌前置未满足时拦截
        snap_two = hv.BattleHudSnapshot(remaining_turns=4, extra_turn=0, double_card_effect=0, additional_card_uses=1)
        self.assertFalse(act._process_hud_drink_rules(ctx, snap_two, identified=None))
        self.assertFalse(act._process_hud_drink_rules(ctx, snap_two, identified=[_card("存在感+", 10), _card("アピールの基本+", 170)]))
        self.assertFalse(
            act._process_hud_drink_rules(
                ctx,
                snap_two,
                identified=[_card("脚光+", 10), _card("存在感+", 170, yolo_label="useless")],
            )
        )

        # 全部显式条件满足时正常使用
        self.assertTrue(act._process_hud_drink_rules(ctx, snap_two, identified=[_card("脚光+", 10), _card("存在感+", 170)]))
        self.assertEqual(consumed, [["ブーストエキス"]])

    def test_disabled_and_combo_only_drinks_strictly_respected(self):
        cat = strategy_v2.load_catalog()
        act_lock = _make_action(turn=4)
        act_lock._drink_catalog_by_key = {
            COMMON._hif_drink_name_key("特製ハツボシエキス"): "特製ハツボシエキス",
            COMMON._hif_drink_name_key("初星ホエイプロテイン"): "初星ホエイプロテイン",
        }
        act_lock._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [18, 25],
                "default_timing": {"mode": "remaining_turn", "turn": 4},
                "disabled_drink_ids": [25],
                "battle_rules": [
                    {"id": "c_only", "drink_id": 18, "trigger": "combo_only"},
                ],
            },
            cat.drink_id_to_name,
            cat.card_id_to_name,
        )
        lock_consumed = []
        act_lock._consume_battle_drinks = lambda _c, names, *_a, **_k: (lock_consumed.append(list(names)) or True)
        ctx = NS(tasker=NS(stopping=False))
        self.assertFalse(
            act_lock._process_battle_drink_timing(ctx, 4, identified=[_card("脚光+", 10), _card("存在感+", 170)])
        )
        self.assertEqual(lock_consumed, [])


class BattleDecisionZeroMaaImportTest(unittest.TestCase):
    def test_early_compression_and_remaining_uses_run_standalone_without_maa(self):
        class _BlockMaa:
            def find_spec(self, name, path=None, target=None):
                if name == "maa" or name.startswith("maa."):
                    raise ImportError(f"maa blocked: {name}")
                return None

        utils = types.ModuleType("utils")
        utils.logger = NS(**{lvl: lambda *_a, **_k: None for lvl in ("debug", "info", "warning", "error")})
        pkg_name = "hif_m2_no_maa"
        action_dir = ROOT / "extensions" / "hif" / "agent" / "hif" / "action"
        spec = importlib.util.spec_from_file_location(
            pkg_name, action_dir / "__init__.py", submodule_search_locations=[str(action_dir)],
        )
        pkg = importlib.util.module_from_spec(spec)
        blocked = {k: None for k in list(sys.modules) if k == "maa" or k.startswith("maa.")}
        with patch.dict(sys.modules, {"utils": utils, pkg_name: pkg, **blocked}), \
                patch.object(sys, "path", [str(ROOT), *sys.path]), \
                patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
            mod = importlib.import_module(f"{pkg_name}.battle_decision")

        class Probe(mod.BattleDecisionMixin):
            def __init__(self):
                self.profession = "集中"
                self.early_deck_compression = {"enabled": True, "min_remaining_turns": 4, "scope": "include_configured"}
                self._last_turn_count = 6
                self._active_pointer_state = None
                self._full_power_value = None
                self._extra_turn_read_confirmed = True
                self._pending_extra_turns = 0
                self._hif_card_types = {}
                self._followups = None
                self._sequences = {}
                self._paired_card = None
                self.unconfigured_card_preference = {}
                self.no_extra_turn_keys = set()
                self.use_conditions = {}
                self.conditional_priority_rules = {}
                self.card_hud_rules = {}
                self.priority_index = {
                    "脚光+": 0,
                    "魅惑の視線+": 1,
                    "国民的アイドル+": 2,
                    "アピールの基本+": 3,
                    "アイドル宣言+": 5,
                }
                self.unknown_priority = 11

        probe = Probe()
        hand = [_card("アピールの基本+", 10), _card("アイドル宣言+", 170)]
        self.assertEqual(probe._decide(None, hand)["key"], "アイドル宣言+")
        probe._hud_snapshot = {"remaining_turns": 6, "remaining_card_uses": 2}
        self.assertTrue(probe._evaluate_hud_condition({"metric": "remaining_card_uses", "op": ">=", "value": 2}))


if __name__ == "__main__":
    unittest.main()
