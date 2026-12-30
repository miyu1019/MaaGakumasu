"""手牌张数、手牌含/不含规则、编排反向检索锁打与满 5 张安全腾格回归测试。"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np  # noqa: F401 - 须先于 test_hif_behavior 预加载真实 numpy

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from extensions.hif import card_semantics as cs  # noqa: E402
from extensions.hif import hud_vision as hv  # noqa: E402
from extensions.hif.followups import Followups  # noqa: E402
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
PRODUCE = _MODS["produce"]
DECISION_MOD = _MODS["battle_decision"]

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
    if card_id is not None:
        item["card_id"] = card_id
    return item


def _seq_rule(
    targets=(),
    *,
    wait_turns: int = 3,
    wait_after_success: bool = False,
    target_policy: str = "reserve_first",
    waiting=(),
):
    return {
        "targets": list(targets),
        "wait_turns": wait_turns,
        "wait_after_success": wait_after_success,
        "target_policy": target_policy,
        "drinks": {
            "before": [],
            "after": [],
            "waiting": list(waiting),
            "targets": {t: {"before": [], "after": []} for t in targets},
        },
    }


def _make_action(profession: str = "集中", *, turn: int = 6):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._load_config(profession)
    action._load_hif_battle_drink_policy()
    action._reset_hif_recognition()
    action._followups = None
    action._sequences = {}
    action._sequence_conditions = {}
    action._sequence_custom_filters = {}
    action._sequence_pull_sources = {}
    action._sequence_ids = {}
    action.card_hud_rules = {}
    action.use_conditions = {}
    action.conditional_priority_rules = {}
    action.no_extra_turn_keys = set()
    action._last_turn_count = turn
    action._extra_turn_read_confirmed = True
    action._pending_extra_turns = 0
    action._extra_rollover_reserve = None
    action._extra_rollover_seen = None
    action._rollover_epoch = 0
    action._turn_epoch = 0
    action._hud_snapshot = None
    action._hud_required_metrics = None
    action._remaining_card_uses = None
    action._last_hand_card_count = None
    action._last_full_hand_keys = None
    action._last_full_hand_has_unknown = False
    action._last_full_hand_turn = None
    action._last_useless_boxes = ()
    action._active_pointer_state = None
    action._full_power_value = None
    action._double_effect_pending_count = 0
    action._drink_used_counts = {}
    action._drink_attempted_triggers = set()
    action._drink_hud_attempted = set()
    action._drink_hud_rules = []
    action._drink_absent_names = set()
    action._planned_custom_opts = {}
    action._pull_source_absent = set()
    action._reverse_retrieve_attempted = set()
    action._pull_source_locked_card = None
    action._make_hand_room_turn_used = set()
    action.hif_battle_number = 2
    return action


def _setup_kokuminteki_pull_source(action, *, make_hand_room: bool = True, wait_after_success: bool = False):
    action.priority_index = {
        "わたしだけの思い出+": 0,
        "脚光+": 1,
        "あなたがくれた夢+": 2,
        "存在感+": 3,
        "夏夜に咲く思い出+": 4,
        "魅惑の視線+": 5,
        "シュプレヒコール+": 6,
        "アイドル宣言+": 7,
        "国民的アイドル+": 8,
        "天賦の才+": 9,
        "至高のエンタメ+": 10,
        "静かな意志+": 11,
        "精神統一+": 12,
    }
    action.unknown_priority = 13
    rules = {
        "国民的アイドル+": _seq_rule(
            ("脚光+",),
            wait_turns=3,
            wait_after_success=wait_after_success,
            target_policy="reserve_first",
            waiting=("初星黒酢",),
        )
    }
    action._sequences = rules
    action._followups = Followups(rules, source_allowed=action._sequence_reserve_allowed)
    action._apply_strategy_v2_battle(
        {
            "play_sequences": [
                {
                    "id": "seq_kokuminteki_kyakkou",
                    "source_card_id": 163,
                    "target_card_ids": [762],
                    "pull_source": {
                        "drink_ids": [22],
                        "conditions": [
                            {"metric": "buff:good_condition", "op": ">", "value": 3},
                            {"metric": "hand_card_count", "op": "<=", "value": 4},
                            {"metric": "remaining_card_uses", "op": ">=", "value": 1},
                        ],
                        "make_hand_room": make_hand_room,
                    },
                }
            ]
        }
    )


class HandCardCountMetricTest(unittest.TestCase):
    def test_hand_card_count_validation_required_metrics_and_fail_safe(self):
        act = _make_action(turn=6)
        _setup_kokuminteki_pull_source(act)

        self.assertIn("hand_card_count", DECISION_MOD.BattleDecisionMixin.EXTENDED_NUMERIC_HUD_METRICS)
        self.assertEqual(act._validate_hud_condition({"metric": "hand_card_count", "op": "<=", "value": 4}), [])
        self.assertEqual(act._validate_hud_condition({"metric": "hand_card_count", "op": "==", "value": 0}), [])
        self.assertTrue(act._validate_hud_condition({"metric": "hand_card_count", "op": "<=", "value": -1}))
        self.assertTrue(act._validate_hud_condition({"metric": "hand_card_count", "op": "==", "value": True}))
        self.assertTrue(act._validate_hud_condition({"metric": "hand_card_count", "op": "in", "value": [4]}))

        req = act._required_hud_metrics()
        self.assertTrue({"buff:good_condition", "hand_card_count", "remaining_card_uses"} <= req)

        # 未读出 hand_card_count 时全部 6 种比较符严格 Fail-Safe 返 False
        for op in ("<", "<=", "==", "!=", ">=", ">"):
            self.assertFalse(
                act._evaluate_hud_condition({"metric": "hand_card_count", "op": op, "value": 4}, {"remaining_turns": 6})
            )

        # 优先读 hud_snapshot.hand_card_count，其次 _last_hand_card_count；显式 None 不泄漏旧缓存
        act._last_hand_card_count = 4
        self.assertTrue(
            act._evaluate_hud_condition(
                {"metric": "hand_card_count", "op": "<=", "value": 4},
                hv.BattleHudSnapshot(remaining_turns=6),
            )
        )
        self.assertFalse(
            act._evaluate_hud_condition(
                {"metric": "hand_card_count", "op": "<=", "value": 4},
                {"remaining_turns": 6, "hand_card_count": None},
            )
        )
        self.assertFalse(
            act._evaluate_hud_condition(
                {"metric": "hand_card_count", "op": "<=", "value": 4},
                {"remaining_turns": 6, "hand_card_count": 5},
            )
        )
        self.assertTrue(
            act._evaluate_hud_condition(
                {"metric": "hand_card_count", "op": "==", "value": 5},
                {"remaining_turns": 6, "hand_card_count": 5},
            )
        )

        # _active_hud_metrics_for_hand 按当前手牌惰性裁剪：无目标卡/已有起始卡/已释放/已尝试均不采样
        self.assertIn("hand_card_count", act._active_hud_metrics_for_hand([_card("脚光+")]))
        self.assertNotIn("hand_card_count", act._active_hud_metrics_for_hand([_card("存在感+")]))
        self.assertNotIn("buff:good_condition", act._active_hud_metrics_for_hand([_card("存在感+")]))
        self.assertNotIn(
            "hand_card_count",
            act._active_hud_metrics_for_hand([_card("国民的アイドル+"), _card("脚光+")]),
        )
        act._followups.released.add("国民的アイドル+")
        self.assertNotIn("hand_card_count", act._active_hud_metrics_for_hand([_card("脚光+")]))
        act._followups.released.clear()
        act._card_played_counts["国民的アイドル+"] = 1
        self.assertNotIn("hand_card_count", act._active_hud_metrics_for_hand([_card("脚光+")]))
        act._card_played_counts.clear()
        act._mark_reverse_retrieve_attempted("seq_kokuminteki_kyakkou")
        self.assertNotIn("hand_card_count", act._active_hud_metrics_for_hand([_card("脚光+")]))


class CardRulesHandPreconditionsTest(unittest.TestCase):
    def test_hand_contains_boost_anti_snipe_and_unupgraded_or_match(self):
        act = _make_action(turn=6)
        _setup_kokuminteki_pull_source(act)
        act._apply_strategy_v2_battle(
            {
                "card_rules": [
                    {
                        "card_id": 163,
                        "gate": False,
                        "priority_boost": 20,
                        "priority_override": None,
                        "max_uses_per_battle": None,
                        "hand_contains_card_ids": [762],
                        "conditions": [{"metric": "buff:good_condition", "op": ">", "value": 3}],
                    }
                ]
            }
        )
        act._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6, buffs={"good_condition": 4})

        # 同手 [思い出+(0), 脚光+(1), 国民+(8)] + 好調==4：国民提权至 -12 稳压思い出+
        hand = [_card("わたしだけの思い出+", 10), _card("脚光+", 170), _card("国民的アイドル+", 330)]
        dec = act._decide(None, hand)
        self.assertEqual((dec["key"], dec.get("followup_role")), ("国民的アイドル+", "start"))

        # 兼容无 + 变体匹配
        hand_unupgraded = [
            _card("わたしだけの思い出+", 10),
            _card("脚光", 170, upgraded=False),
            _card("国民的アイドル+", 330),
        ]
        self.assertEqual(act._decide(None, hand_unupgraded)["key"], "国民的アイドル+")

        # 脚光+ 为灰卡不可打时，不触发 hand_contains
        hand_useless = [
            _card("わたしだけの思い出+", 10),
            _card("脚光+", 170, yolo_label="useless"),
            _card("国民的アイドル+", 330),
        ]
        self.assertEqual(act._decide(None, hand_useless)["key"], "わたしだけの思い出+")

        # 好調==3 不满足条件时不提权，但 gate=False 仍可正常出国民
        act._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6, buffs={"good_condition": 3})
        self.assertEqual(act._decide(None, hand)["key"], "わたしだけの思い出+")
        self.assertEqual(act._decide(None, [_card("国民的アイドル+", 10)])["key"], "国民的アイドル+")

        # _active_hud_metrics_for_hand 按手牌惰性裁剪 card_rules：缺卡或缺 hand_contains 不采样，同手或未知槽才采样
        self.assertNotIn("buff:good_condition", act._active_hud_metrics_for_hand([_card("存在感+")]))
        self.assertNotIn(
            "buff:good_condition",
            act._active_hud_metrics_for_hand([_card("国民的アイドル+", 10), _card("存在感+", 170)]),
        )
        self.assertIn(
            "buff:good_condition",
            act._active_hud_metrics_for_hand([_card("国民的アイドル+", 10), _card("脚光+", 170)]),
        )
        self.assertIn(
            "buff:good_condition",
            act._active_hud_metrics_for_hand([_card("国民的アイドル+", 10), _card(None, 170)]),
        )

    def test_hand_excludes_full_hand_gray_cards_and_unknown_fail_safe(self):
        act = _make_action(turn=6)
        act.priority_index = {"存在感+": 2, "脚光+": 5}
        with patch.object(COMMON, "CARD_NAME_BY_ID", {163: "国民的アイドル+", 762: "脚光+"}, create=True):
            act._card_id_to_key = {}
            act._apply_strategy_v2_battle(
                {
                    "card_rules": [
                        {
                            "card_id": 762,
                            "priority_override": 0.5,
                            "hand_excludes_card_ids": [163],
                            "conditions": [],
                        }
                    ]
                }
            )

        hand = [_card("存在感+", 10), _card("脚光+", 170)]

        # 全手牌确认不含国民 -> 规则命中，脚光+ 覆写为 0.5 压过存在感+
        dec_ok = act._decide(None, hand, full_hand_keys={"存在感+", "脚光+"}, full_hand_has_unknown=False)
        self.assertEqual(dec_ok["key"], "脚光+")

        # 国民以灰卡形态在 full_hand_keys 中 -> 排除触发，规则不命中
        dec_gray = act._decide(
            None,
            hand,
            full_hand_keys={"存在感+", "脚光+", "国民的アイドル+"},
            full_hand_has_unknown=False,
        )
        self.assertEqual(dec_gray["key"], "存在感+")

        # full_hand_has_unknown=True 或存在 None 槽 -> 严格 Fail-Safe 判规则不命中
        dec_unk = act._decide(None, hand, full_hand_keys={"存在感+", "脚光+"}, full_hand_has_unknown=True)
        self.assertEqual(dec_unk["key"], "存在感+")
        dec_none_slot = act._decide(None, [*hand, _card(None, 330)], full_hand_keys={"存在感+", "脚光+"})
        self.assertEqual(dec_none_slot["key"], "存在感+")

        # 通过实例属性 _last_full_hand_keys / _last_full_hand_has_unknown 对接
        act._last_full_hand_keys = {"存在感+", "脚光+"}
        act._last_full_hand_has_unknown = False
        self.assertEqual(act._decide(None, hand)["key"], "脚光+")
        act._last_full_hand_has_unknown = True
        self.assertEqual(act._decide(None, hand)["key"], "存在感+")

        # 未提供 full_hand_keys 但存在未识别灰卡框 -> Fail-Safe 判不命中
        act._last_full_hand_keys = None
        act._last_full_hand_has_unknown = False
        act._last_useless_boxes = ([500, 884, 150, 240],)
        self.assertEqual(act._decide(None, hand)["key"], "存在感+")

    def test_gate_only_hand_excludes_and_needs_full_hand_flag(self):
        act = _make_action(turn=6)
        self.assertFalse(act._needs_full_hand_identification())
        act.priority_index = {"脚光+": 0, "存在感+": 1}
        act._apply_strategy_v2_battle(
            {
                "card_rules": [
                    {
                        "card_id": 762,
                        "gate": True,
                        "hand_excludes_card_ids": [163],
                        "conditions": [],
                    }
                ]
            }
        )
        self.assertTrue(act._needs_full_hand_identification())
        hand = [_card("脚光+", 10), _card("存在感+", 170)]
        self.assertEqual(
            act._decide(None, hand, full_hand_keys={"脚光+", "存在感+", "国民的アイドル+"}, full_hand_has_unknown=False)["key"],
            "存在感+",
        )
        self.assertEqual(
            act._decide(None, hand, full_hand_keys={"脚光+", "存在感+"}, full_hand_has_unknown=True)["key"],
            "存在感+",
        )
        self.assertEqual(
            act._decide(None, hand, full_hand_keys={"脚光+", "存在感+"}, full_hand_has_unknown=False)["key"],
            "脚光+",
        )


class PullSourceDecisionAndLockTest(unittest.TestCase):
    def test_pull_source_4_card_trigger_mutual_exclusion_limit1_and_fail_safe(self):
        act = _make_action(turn=6)
        _setup_kokuminteki_pull_source(act)
        hand4 = [
            _card("わたしだけの思い出+", 10),
            _card("脚光+", 170),
            _card("存在感+", 330),
            _card("アイドル宣言+", 490),
        ]
        snap4 = {
            "remaining_turns": 6,
            "buffs": {"good_condition": 4},
            "hand_card_count": 4,
            "remaining_card_uses": 1,
        }

        plan = act._select_pull_source_plan(hand4, hud_snapshot=snap4)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["seq_id"], "seq_kokuminteki_kyakkou")
        self.assertEqual(plan["source_name"], "国民的アイドル+")
        self.assertEqual(plan["drink_ids"], [22])
        self.assertEqual(plan["drink_names"], ["初星黒酢"])
        self.assertTrue(plan["make_hand_room"])

        # 与正向 waiting 严格互斥
        act._followups.active = "国民的アイドル+"
        self.assertIsNone(act._select_pull_source_plan(hand4, hud_snapshot=snap4))
        act._followups.active = None

        # 序列已完成且 wait_after_success=False -> 拒触发
        act._followups.successful.add("国民的アイドル+")
        self.assertIsNone(act._select_pull_source_plan(hand4, hud_snapshot=snap4))
        act._followups.successful.clear()

        # 起始卡限 1 且唯一、无删限定制、本场已打出 1 次 -> 拒触发
        act._card_played_counts["国民的アイドル+"] = 1
        self.assertIsNone(act._select_pull_source_plan(hand4, hud_snapshot=snap4))
        act._card_played_counts.clear()

        # 起始卡以灰卡形态在手牌中 -> 拒触发
        self.assertIsNone(
            act._select_pull_source_plan(
                hand4,
                hud_snapshot=snap4,
                full_hand_keys={"わたしだけの思い出+", "脚光+", "存在感+", "国民的アイドル+"},
                full_hand_has_unknown=False,
            )
        )

        # 全手牌含未知槽位 -> 严格 Fail-Safe 拒触发
        self.assertIsNone(act._select_pull_source_plan(hand4, hud_snapshot=snap4, full_hand_has_unknown=True))
        self.assertIsNone(act._select_pull_source_plan([*hand4[:3], _card(None, 490)], hud_snapshot=snap4))

        # 手牌满 5 张或未读出 -> 拒触发
        self.assertIsNone(act._select_pull_source_plan(hand4, hud_snapshot={**snap4, "hand_card_count": 5}))
        self.assertIsNone(act._select_pull_source_plan(hand4, hud_snapshot={**snap4, "hand_card_count": None}))

        # 本场已尝试或确认缺失 -> 拒触发
        act._mark_pull_source_absent("seq_kokuminteki_kyakkou", "国民的アイドル+")
        self.assertIsNone(act._select_pull_source_plan(hand4, hud_snapshot=snap4))
        act._pull_source_absent.clear()
        act._mark_reverse_retrieve_attempted("seq_kokuminteki_kyakkou")
        self.assertIsNone(act._select_pull_source_plan(hand4, hud_snapshot=snap4))

    def test_pull_source_lock_beats_omoide_chains_kyakkou_and_expires_on_timeout(self):
        act = _make_action(turn=6)
        _setup_kokuminteki_pull_source(act)
        # 故意不配国民提权 card_rules，纯靠单次锁打压过 思い出+(0)
        act.card_hud_rules = {}

        clock = [100.0]
        with patch.object(DECISION_MOD._hif_recovery, "now", side_effect=lambda: clock[0]):
            act._arm_pull_source_lock("国民的アイドル+", "seq_kokuminteki_kyakkou")

            # 低帧尚未见拉回的国民 -> 返回 retry 等待稳定
            hand_before = [_card("わたしだけの思い出+", 10), _card("脚光+", 170)]
            self.assertEqual(act._decide(None, hand_before)["type"], "retry")

            # 国民进手 -> 无条件压过 思い出+(0) 打国民，并附 followup_role="start"
            hand_after = [_card("わたしだけの思い出+", 10), _card("脚光+", 170), _card("国民的アイドル+", 330)]
            dec = act._decide(None, hand_after)
            self.assertEqual(dec["type"], "play")
            self.assertEqual(dec["key"], "国民的アイドル+")
            self.assertEqual(dec.get("followup_role"), "start")
            self.assertTrue(dec.get("pull_source_lock"))

            # 确认打出后清锁并推进 Followups -> 下一拍立即衔接脚光+
            act._clear_pull_source_lock()
            act._followups.committed("国民的アイドル+", "start")
            dec_next = act._decide(None, [_card("わたしだけの思い出+", 10), _card("脚光+", 170)])
            self.assertEqual((dec_next["key"], dec_next.get("followup_role")), ("脚光+", "target"))

            # 超时 >= 15s 自动释锁回退常规优先级
            act._followups.active = None
            act._arm_pull_source_lock("国民的アイドル+", "seq_kokuminteki_kyakkou")
            clock[0] = 115.0
            dec_timeout = act._decide(None, [_card("わたしだけの思い出+", 10), _card("存在感+", 170)])
            self.assertEqual(dec_timeout["key"], "わたしだけの思い出+")
            self.assertIsNone(act._pull_source_locked_card)

            # 优先级层级：_paired_card > 已激活正向 state.active > _pull_source_locked_card；无 followups 时 _decide_legacy 同样生效
            act._arm_pull_source_lock("国民的アイドル+", "seq_kokuminteki_kyakkou")
            act._followups.active = "国民的アイドル+"
            dec_fwd = act._decide(None, [_card("脚光+", 10), _card("国民的アイドル+", 170)])
            self.assertEqual((dec_fwd["key"], dec_fwd.get("followup_role")), ("脚光+", "target"))
            self.assertIsNone(act._pull_source_locked_card)

            act._followups = None
            act._arm_pull_source_lock("国民的アイドル+", "seq_kokuminteki_kyakkou")
            dec_legacy = act._decide_legacy(None, [_card("わたしだけの思い出+", 10), _card("国民的アイドル+", 170)])
            self.assertEqual(dec_legacy["key"], "国民的アイドル+")
            self.assertTrue(dec_legacy.get("pull_source_lock"))

    def test_load_hif_sequences_parses_pull_source_from_projected_view(self):
        act = _make_action(turn=6)
        fake_view = {
            "battle": {
                "followup_rules": {
                    "国民的アイドル+": {
                        "id": "seq_kokuminteki_kyakkou",
                        "name": "国民 -> 脚光",
                        "targets": ["脚光+"],
                        "wait_turns": 3,
                        "wait_after_success": False,
                        "target_policy": "reserve_first",
                        "drinks": {"before": [], "after": [], "waiting": ["初星黒酢"], "targets": {"脚光+": {"before": [], "after": []}}},
                        "conditions": [],
                        "pull_source": {
                            "drink_ids": [22],
                            "drink_names": ["初星黒酢"],
                            "conditions": [
                                {"metric": "buff:good_condition", "op": ">", "value": 3},
                                {"metric": "hand_card_count", "op": "<=", "value": 4},
                            ],
                            "make_hand_room": True,
                        },
                    }
                }
            }
        }
        with patch.object(act, "_load_v2_profession_view", return_value=fake_view):
            act._load_hif_sequences()
        self.assertIn("国民的アイドル+", act._sequence_pull_sources)
        self.assertTrue(act._sequence_pull_sources["国民的アイドル+"]["make_hand_room"])
        self.assertIn("hand_card_count", act._required_hud_metrics())


class MakeHandRoomSafetyAndCustomCostTest(unittest.TestCase):
    def test_full_hand_skips_unsafe_and_resource_breaking_cards_picks_shupurehikoru(self):
        act = _make_action(turn=6)
        _setup_kokuminteki_pull_source(act, make_hand_room=True)
        hand5 = [
            _card("わたしだけの思い出+", 10),
            _card("脚光+", 130),
            _card("存在感+", 250),
            _card("シュプレヒコール+", 370),
            _card("アイドル宣言+", 490),
        ]
        snap_gc4 = {
            "remaining_turns": 6,
            "buffs": {"good_condition": 4},
            "hand_card_count": 5,
            "remaining_card_uses": 1,
        }

        # 好調==4：跳过 思い出+(抽牌)、脚光+(锚点/锁留)、存在感+(扣好調1后=3破>3)、アイドル宣言+(抽2)，选 シュプレヒコール+
        picked = act._select_hand_room_action(
            hand5,
            hud_snapshot=snap_gc4,
            drink_held_checker=lambda *_a, **_k: True,
        )
        self.assertIsNotNone(picked)
        self.assertEqual(picked["card"]["key"], "シュプレヒコール+")
        self.assertEqual(picked["rule_id"], "seq_kokuminteki_kyakkou")
        self.assertEqual(picked["drink_names"], ["初星黒酢"])

        # 编排自身顶层 conditions 的资源阈值也须守恒（如集中 >= 4 时，集中==5 拒选消耗集中2的 シュプレヒコール+）
        act._sequence_conditions["国民的アイドル+"] = [{"metric": "buff:concentration", "op": ">=", "value": 4}]
        snap_conc5 = {**snap_gc4, "buffs": {"good_condition": 4, "concentration": 5}}
        self.assertIsNone(
            act._select_hand_room_action(
                hand5,
                hud_snapshot=snap_conc5,
                drink_held_checker=lambda *_a, **_k: True,
            )
        )
        snap_conc6 = {**snap_gc4, "buffs": {"good_condition": 4, "concentration": 6}}
        picked_conc6 = act._select_hand_room_action(
            hand5,
            hud_snapshot=snap_conc6,
            drink_held_checker=lambda *_a, **_k: True,
        )
        self.assertIsNotNone(picked_conc6)
        self.assertEqual(picked_conc6["card"]["key"], "シュプレヒコール+")

    def test_good_condition_margin_and_confirmed_cost_reduction_31(self):
        act = _make_action(turn=6)
        _setup_kokuminteki_pull_source(act, make_hand_room=True)
        hand5_no_shupu = [
            _card("わたしだけの思い出+", 10),
            _card("脚光+", 130),
            _card("存在感+", 250, customized=True, custom_count=1),
            _card("アイドル宣言+", 370),
            _card("仕切り直し+", 490),
        ]
        snap_gc4 = {
            "remaining_turns": 6,
            "buffs": {"good_condition": 4},
            "hand_card_count": 5,
            "remaining_card_uses": 1,
        }
        snap_gc5 = {**snap_gc4, "buffs": {"good_condition": 5}}

        # 无确证减费定制时（即使计划定制含 31）在好調==4 严格拒选 存在感+
        act._planned_custom_opts = {117: {31}}
        with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
            self.assertIsNone(
                act._select_hand_room_action(
                    hand5_no_shupu,
                    hud_snapshot=snap_gc4,
                    drink_held_checker=lambda *_a, **_k: True,
                )
            )
            # 好調==5 时 5-1=4 > 3 放行 存在感+
            res_gc5 = act._select_hand_room_action(
                hand5_no_shupu,
                hud_snapshot=snap_gc5,
                drink_held_checker=lambda *_a, **_k: True,
            )
            self.assertIsNotNone(res_gc5)
            self.assertEqual(res_gc5["card"]["key"], "存在感+")

        # 注册表确证定制 31（好調コスト値-）使好调消耗 1->0，在好調==4 放行 存在感+
        reg_31 = {
            117: {
                "variants": [{"count": 1, "options": {31: 1}, "source": "detail"}],
                "uncustomized_possible": False,
            }
        }
        with patch.object(COMMON, "get_task_custom_registry", return_value=reg_31, create=True):
            res_31 = act._select_hand_room_action(
                hand5_no_shupu,
                hud_snapshot=snap_gc4,
                drink_held_checker=lambda *_a, **_k: True,
            )
            self.assertIsNotNone(res_31)
            self.assertEqual(res_31["card"]["key"], "存在感+")

        # 变体未确认定制（customized=None 且 uncustomized_possible=True）不得减费
        reg_uncertain = {
            117: {
                "variants": [{"count": 1, "options": {31: 1}, "source": "interval"}],
                "uncustomized_possible": True,
            }
        }
        hand_uncertain = [
            *hand5_no_shupu[:2],
            _card("存在感+", 250, customized=None, custom_count=None),
            *hand5_no_shupu[3:],
        ]
        with patch.object(COMMON, "get_task_custom_registry", return_value=reg_uncertain, create=True):
            self.assertIsNone(
                act._select_hand_room_action(
                    hand_uncertain,
                    hud_snapshot=snap_gc4,
                    drink_held_checker=lambda *_a, **_k: True,
                )
            )

        # 未强化存在感（消耗好調 2）在好調==5 时 5-2=3 不满足 >3，须在好調==6 才放行
        hand_unupgraded = [
            *hand5_no_shupu[:2],
            _card("存在感+", 250, upgraded=False, customized=False),
            *hand5_no_shupu[3:],
        ]
        self.assertIsNone(
            act._select_hand_room_action(
                hand_unupgraded,
                hud_snapshot=snap_gc5,
                drink_held_checker=lambda *_a, **_k: True,
            )
        )
        res_gc6 = act._select_hand_room_action(
            hand_unupgraded,
            hud_snapshot={**snap_gc4, "buffs": {"good_condition": 6}},
            drink_held_checker=lambda *_a, **_k: True,
        )
        self.assertIsNotNone(res_gc6)
        self.assertEqual(res_gc6["card"]["key"], "存在感+")

    def test_spare_card_use_custom_38_exclusions_stamina_unheld_and_turn_cap(self):
        act = _make_action(turn=6)
        _setup_kokuminteki_pull_source(act, make_hand_room=True)
        snap_base = {
            "remaining_turns": 6,
            "buffs": {"good_condition": 4},
            "hand_card_count": 5,
            "remaining_card_uses": 1,
        }

        # 全部高危/抽牌/换手/弹窗/延迟再动/条件再动/障碍卡在剩余行动=1 时一律拒绝
        unsafe_pool = [
            _card("脚光+", 10),
            _card("わたしだけの思い出+", 100),
            _card("アイドル宣言+", 190),
            _card("仕切り直し+", 280),
            _card("練習再開！+", 370),
            _card("花萌ゆ季節+", 460),
            _card("天賦の才+", 550),
            _card("あなたがくれた夢+", 640),
            _card("先生でアイドル！+", 730),
            _card("好きを集める一番星", 820),
            _card("眠気", 910),
        ]
        for start in range(0, len(unsafe_pool) - 4):
            batch = [_card("脚光+", 10), *[c for c in unsafe_pool[start:start + 5] if c["key"] != "脚光+"][:4]]
            self.assertIsNone(
                act._select_hand_room_action(
                    batch,
                    hud_snapshot=snap_base,
                    drink_held_checker=lambda *_a, **_k: True,
                )
            )

        # 下回合抽牌（at:turn）且顶层即时再动的 全力サポート+(245) 允许腾格
        hand_next_turn_draw = [
            _card("わたしだけの思い出+", 10),
            _card("脚光+", 130),
            _card("アイドル宣言+", 250),
            _card("全力サポート+", 370),
            _card("仕切り直し+", 490),
        ]
        res_245 = act._select_hand_room_action(
            hand_next_turn_draw,
            hud_snapshot=snap_base,
            drink_held_checker=lambda *_a, **_k: True,
        )
        self.assertIsNotNone(res_245)
        self.assertEqual(res_245["card"]["key"], "全力サポート+")

        # 普通安全卡 静かな意志+(111)：剩余行动=1 且无定制 38 拒选；确证定制 38 放行；剩余行动=2 放行
        hand_spare = [
            _card("わたしだけの思い出+", 10),
            _card("脚光+", 130),
            _card("アイドル宣言+", 250),
            _card("静かな意志+", 370, customized=True, custom_count=1),
            _card("仕切り直し+", 490),
        ]
        with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
            self.assertIsNone(
                act._select_hand_room_action(
                    hand_spare,
                    hud_snapshot=snap_base,
                    drink_held_checker=lambda *_a, **_k: True,
                )
            )
            res_rem2 = act._select_hand_room_action(
                hand_spare,
                hud_snapshot={**snap_base, "remaining_card_uses": 2},
                drink_held_checker=lambda *_a, **_k: True,
            )
            self.assertIsNotNone(res_rem2)
            self.assertEqual(res_rem2["card"]["key"], "静かな意志+")

        reg_38 = {
            111: {
                "variants": [{"count": 1, "options": {38: 1}, "source": "detail"}],
                "uncustomized_possible": False,
            }
        }
        with patch.object(COMMON, "get_task_custom_registry", return_value=reg_38, create=True):
            res_38 = act._select_hand_room_action(
                hand_spare,
                hud_snapshot=snap_base,
                drink_held_checker=lambda *_a, **_k: True,
            )
            self.assertIsNotNone(res_38)
            self.assertEqual(res_38["card"]["key"], "静かな意志+")

        # 体力边界：stamina=5, genki=0 时 静かな意志+(cost-=4) 扣后余 1 <= 黑醋 2 体力 -> 拒选；确证定制 29(cost-2) 余 3 > 2 -> 放行
        with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
            self.assertIsNone(
                act._select_hand_room_action(
                    hand_spare,
                    hud_snapshot={**snap_base, "remaining_card_uses": 2, "stamina": 5, "genki": 0},
                    drink_held_checker=lambda *_a, **_k: True,
                )
            )
        reg_29 = {
            111: {
                "variants": [{"count": 1, "options": {29: 1}, "source": "detail"}],
                "uncustomized_possible": False,
            }
        }
        with patch.object(COMMON, "get_task_custom_registry", return_value=reg_29, create=True):
            res_29 = act._select_hand_room_action(
                hand_spare,
                hud_snapshot={**snap_base, "remaining_card_uses": 2, "stamina": 5, "genki": 0},
                drink_held_checker=lambda *_a, **_k: True,
            )
            self.assertIsNotNone(res_29)
            self.assertEqual(res_29["card"]["key"], "静かな意志+")

        # 未持饮（checker 返 False 或缺失）或非 5 张手牌 -> 立即返 None
        self.assertIsNone(
            act._select_hand_room_action(
                hand_next_turn_draw,
                hud_snapshot=snap_base,
                drink_held_checker=lambda *_a, **_k: False,
            )
        )
        self.assertIsNone(act._select_hand_room_action(hand_next_turn_draw, hud_snapshot=snap_base))
        self.assertIsNone(
            act._select_hand_room_action(
                hand_next_turn_draw,
                hud_snapshot={**snap_base, "hand_card_count": 4},
                drink_held_checker=lambda *_a, **_k: True,
            )
        )

        # 每回合按 (epoch, turn, rule_id) 最多腾格 1 次（防抽牌 P 道具循环），下回合重置
        act._mark_hand_room_used(res_245["rule_id"])
        self.assertIsNone(
            act._select_hand_room_action(
                hand_next_turn_draw,
                hud_snapshot=snap_base,
                drink_held_checker=lambda *_a, **_k: True,
            )
        )
        act._last_turn_count = 5
        res_next_turn = act._select_hand_room_action(
            hand_next_turn_draw,
            hud_snapshot={**snap_base, "remaining_turns": 5},
            drink_held_checker=lambda *_a, **_k: True,
        )
        self.assertIsNotNone(res_next_turn)

    def test_drink_rule_make_hand_room_and_card_semantics_delegation(self):
        act = _make_action(turn=6)
        act.priority_index = {"脚光+": 0, "シュプレヒコール+": 1, "静かな意志+": 2}
        act._drink_hud_rules = [
            {
                "id": "dr_kurozu_room",
                "name": "初星黒酢",
                "drink_id": 22,
                "trigger": "hud_condition",
                "turn": None,
                "conditions": [
                    {"metric": "buff:good_condition", "op": ">", "value": 3},
                    {"metric": "hand_card_count", "op": "<=", "value": 4},
                ],
                "retrieve_card_ids": [163],
                "retrieve_card_names": ["国民的アイドル+"],
                "hand_contains_card_ids": [762],
                "hand_contains_card_names": ["脚光+"],
                "hand_excludes_card_ids": [163],
                "hand_excludes_card_names": ["国民的アイドル+"],
                "min_playable_cards": None,
                "make_hand_room": True,
                "first_battle_enabled": True,
                "second_battle_enabled": True,
                "first_battle_max_uses": -1,
            }
        ]
        hand5 = [
            _card("脚光+", 10),
            _card("シュプレヒコール+", 130),
            _card("わたしだけの思い出+", 250),
            _card("アイドル宣言+", 370),
            _card("仕切り直し+", 490),
        ]
        snap5 = {"remaining_turns": 6, "buffs": {"good_condition": 4}, "hand_card_count": 5, "remaining_card_uses": 1}

        # 编排已激活（state.active 非空）时，即便饮料规则开启 make_hand_room 也必须严禁抢打吞双发
        act._followups = Followups(
            {"国民的アイドル+": _seq_rule(("脚光+",), target_policy="reserve_first")},
            source_allowed=act._sequence_reserve_allowed,
        )
        act._followups.active = "国民的アイドル+"
        self.assertIsNone(
            act._select_hand_room_action(
                hand5,
                hud_snapshot=snap5,
                drink_held_checker=lambda *_a, **_k: True,
            )
        )
        act._followups = None

        # 全手牌未知时 Fail-Safe 拒触发
        self.assertIsNone(
            act._select_hand_room_action(
                hand5,
                hud_snapshot=snap5,
                full_hand_has_unknown=True,
                drink_held_checker=lambda *_a, **_k: True,
            )
        )

        # 命中饮料规则并透传完整参数给 card_semantics.is_safe_hand_room_card
        calls: list[dict] = []

        def _spy_safe(card_ref, **kwargs):
            calls.append({"card_ref": card_ref, **kwargs})
            return card_ref == 87

        with patch.object(cs, "is_safe_hand_room_card", side_effect=_spy_safe, create=True):
            picked = act._select_hand_room_action(
                hand5,
                hud_snapshot=snap5,
                drink_held_checker=lambda *_a, **_k: True,
            )
        self.assertIsNotNone(picked)
        self.assertEqual(picked["card"]["key"], "シュプレヒコール+")
        self.assertEqual(picked["rule_id"], "dr_kurozu_room")
        self.assertTrue(any(c["card_ref"] == 87 and c["drink_fixed_stamina_cost"] == 2 for c in calls))
        spy_87 = next(c for c in calls if c["card_ref"] == 87)
        self.assertIn(762, spy_87["excluded_card_ids"])
        self.assertIn(163, spy_87["excluded_card_ids"])
        self.assertEqual(spy_87["hud_values"]["buff:good_condition"], 4)

    def test_pointer_state_stance_exclusion_and_remaining_uses_conservation(self):
        act = _make_action(profession="強気", turn=6)
        act.priority_index = {"タフネス+": 0, "静かな意志+": 1, "脚光+": 2}
        act._drink_hud_rules = [
            {
                "id": "dr_stance_guard",
                "name": "初星黒酢",
                "drink_id": 22,
                "trigger": "hud_condition",
                "turn": None,
                "conditions": [
                    {"metric": "pointer_state", "op": "==", "value": "strong"},
                    {"metric": "hand_card_count", "op": "<=", "value": 4},
                    {"metric": "remaining_card_uses", "op": ">=", "value": 2},
                ],
                "retrieve_card_ids": [],
                "retrieve_card_names": [],
                "hand_contains_card_ids": [762],
                "hand_contains_card_names": ["脚光+"],
                "hand_excludes_card_ids": [],
                "hand_excludes_card_names": [],
                "min_playable_cards": None,
                "make_hand_room": True,
                "first_battle_enabled": True,
                "second_battle_enabled": True,
                "first_battle_max_uses": -1,
            }
        ]
        hand5 = [
            _card("タフネス+", 10),
            _card("静かな意志+", 130),
            _card("脚光+", 250),
            _card("わたしだけの思い出+", 370),
            _card("アイドル宣言+", 490),
        ]
        snap_rem2 = {
            "remaining_turns": 6,
            "pointer_state": "strong",
            "hand_card_count": 5,
            "remaining_card_uses": 2,
        }
        # pointer_state 受约束时拒选切温存卡 タフネス+；且 remaining_card_uses==2 时拒选非再动 静かな意志+(扣后=1 破 >=2)
        self.assertIsNone(
            act._select_hand_room_action(hand5, hud_snapshot=snap_rem2, drink_held_checker=lambda *_a, **_k: True)
        )
        # remaining_card_uses==3 时 静かな意志+(扣后=2 仍满足 >=2) 放行，タフネス+ 仍因切姿态被跳过
        res_rem3 = act._select_hand_room_action(
            hand5,
            hud_snapshot={**snap_rem2, "remaining_card_uses": 3},
            drink_held_checker=lambda *_a, **_k: True,
        )
        self.assertIsNotNone(res_rem3)
        self.assertEqual(res_rem3["card"]["key"], "静かな意志+")

        # stamina==2 无法支付黑醋固定体力 2 时连 0 体力消耗卡也拒绝
        act._drink_hud_rules[0]["conditions"] = [{"metric": "hand_card_count", "op": "<=", "value": 4}]
        self.assertIsNone(
            act._select_hand_room_action(
                [_card("シュプレヒコール+", 10), *hand5[1:]],
                hud_snapshot={"remaining_turns": 6, "hand_card_count": 5, "remaining_card_uses": 1, "stamina": 2},
                drink_held_checker=lambda *_a, **_k: True,
            )
        )

        # useAllFree 卡（727 エキスパート）与确证保留追加定制 43 均被兜底安全规则拦截
        unsafe_rest = [_card("脚光+", 130), _card("わたしだけの思い出+", 250), _card("アイドル宣言+", 370), _card("仕切り直し+", 490)]
        self.assertIsNone(
            act._select_hand_room_action(
                [_card("エキスパート", 10), *unsafe_rest],
                hud_snapshot={"remaining_turns": 6, "hand_card_count": 5, "remaining_card_uses": 1},
                drink_held_checker=lambda *_a, **_k: True,
            )
        )
        reg_43 = {
            555: {
                "variants": [{"count": 1, "options": {43: 1}, "source": "detail"}],
                "uncustomized_possible": False,
            }
        }
        card_555 = cs.load_card_semantics().card_name(555)
        with patch.object(COMMON, "get_task_custom_registry", return_value=reg_43, create=True):
            self.assertIsNone(
                act._select_hand_room_action(
                    [_card(card_555, 10, customized=True, custom_count=1), *unsafe_rest],
                    hud_snapshot={"remaining_turns": 6, "hand_card_count": 5, "remaining_card_uses": 2},
                    drink_held_checker=lambda *_a, **_k: True,
                )
            )


class HandRoomComboZeroMaaTest(unittest.TestCase):
    def test_pull_source_and_hand_room_work_standalone_without_maa(self):
        class _BlockMaa:
            def find_spec(self, name, path=None, target=None):
                if name == "maa" or name.startswith("maa."):
                    raise ImportError(f"maa blocked: {name}")
                return None

        utils = types.ModuleType("utils")
        utils.logger = types.SimpleNamespace(
            **{lvl: lambda *_a, **_k: None for lvl in ("debug", "info", "warning", "error")}
        )
        pkg_name = "hif_combo_no_maa"
        action_dir = ROOT / "extensions" / "hif" / "agent" / "hif" / "action"
        spec = importlib.util.spec_from_file_location(
            pkg_name,
            action_dir / "__init__.py",
            submodule_search_locations=[str(action_dir)],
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
                self.early_deck_compression = self._default_early_deck_compression()
                self._last_turn_count = 6
                self._active_pointer_state = None
                self._full_power_value = None
                self._extra_turn_read_confirmed = True
                self._pending_extra_turns = 0
                self._hif_card_types = {}
                self._paired_card = None
                self.unconfigured_card_preference = {}
                self.no_extra_turn_keys = set()
                self.use_conditions = {}
                self.conditional_priority_rules = {}
                self.card_hud_rules = {}
                self._card_played_counts = {}
                self.priority_index = {
                    "わたしだけの思い出+": 0,
                    "脚光+": 1,
                    "存在感+": 3,
                    "シュプレヒコール+": 6,
                    "国民的アイドル+": 8,
                }
                self.unknown_priority = 11
                rules = {
                    "国民的アイドル+": _seq_rule(("脚光+",), target_policy="reserve_first", waiting=("初星黒酢",)),
                }
                self._sequences = rules
                self._followups = Followups(rules, source_allowed=self._sequence_reserve_allowed)
                self._apply_strategy_v2_battle(
                    {
                        "play_sequences": [
                            {
                                "id": "seq_kokuminteki_kyakkou",
                                "source_card_id": 163,
                                "target_card_ids": [762],
                                "pull_source": {
                                    "drink_ids": [22],
                                    "conditions": [
                                        {"metric": "buff:good_condition", "op": ">", "value": 3},
                                        {"metric": "hand_card_count", "op": "<=", "value": 4},
                                        {"metric": "remaining_card_uses", "op": ">=", "value": 1},
                                    ],
                                    "make_hand_room": True,
                                },
                            }
                        ]
                    }
                )

        probe = Probe()
        hand5 = [
            _card("わたしだけの思い出+", 10),
            _card("脚光+", 130),
            _card("存在感+", 250),
            _card("シュプレヒコール+", 370),
            _card("アイドル宣言+", 490),
        ]
        snap5 = {"remaining_turns": 6, "buffs": {"good_condition": 4}, "hand_card_count": 5, "remaining_card_uses": 1}
        picked = probe._select_hand_room_action(hand5, hud_snapshot=snap5, drink_held_checker=lambda *_a, **_k: True)
        self.assertIsNotNone(picked)
        self.assertEqual(picked["card"]["key"], "シュプレヒコール+")

        snap4 = {"remaining_turns": 6, "buffs": {"good_condition": 7}, "hand_card_count": 4, "remaining_card_uses": 1}
        plan = probe._select_pull_source_plan(hand5[:3] + [hand5[4]], hud_snapshot=snap4)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["source_name"], "国民的アイドル+")

        probe._arm_pull_source_lock("国民的アイドル+", "seq_kokuminteki_kyakkou")
        dec = probe._decide(None, [_card("わたしだけの思い出+", 10), _card("脚光+", 170), _card("国民的アイドル+", 330)])
        self.assertEqual((dec["key"], dec.get("followup_role")), ("国民的アイドル+", "start"))


if __name__ == "__main__":
    unittest.main()
