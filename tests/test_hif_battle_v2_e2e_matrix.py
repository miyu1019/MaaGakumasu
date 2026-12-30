"""Battle v2 全 6 职业实机反事实与对抗边界 E2E 测试矩阵。

覆盖两大板块：
1. 2026-12-30 本战 1/2 真实手牌反事实场景：
   - B1 T5/T4 & B2 T9 压缩插入位 priority=11.5 下安全限 1 卡压过 精神統一+(12)，rem<4 收尾恢复优先；
   - B1 T8 / B2 T11 未配置池 衝動+(SR) 确定性战胜 リアクションの基本+(N)，不再受 YOLO 置信度左右；
   - L2a 压缩前先打安全再动卡、5 满手 draw(2) 防爆牌退让 L2b（rem_uses>=2 vs rem_uses==1 vs hand=3）；
   - B2 T6 max_uses_per_turn=1 阻止同回合连喝 2 瓶 センブリソーダ 且跨回合重置、未设时不隐式跳过。
2. 全 6 职业（好调/集中/好印象/元気/全力/強気）20 场景对抗边界矩阵（S01–S20）：
   - 非编排双发计数同步（#163/#790/#792/#794）、条件延后双发 #309 强制采样、make_hand_room 双发阻断与多动 0 动优先；
   - upgraded=None 保守交集拦截（#505/#840 与 43 张不对称卡代表）；
   - {37,42,43,89,93,94} 高危定制歧义拦截（L2 与 make_hand_room 同步拦截）；
   - 压底卡 base>unknown_priority 与延后 card_rules 不拉起、全力单一引擎与 L0 规则保真；
   - U3 负面与 U4 资源清零（#153/#619/#787）确认末回合 rem_uses=2 防自杀 / rem_uses=1 解禁 / 伪末回合锁定；
   - 零黑箱红线验证。
"""
from __future__ import annotations

import sys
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

# 2026-12-30 真实 集中 职业优先级表（0..12，unknown_priority=99.0）
_FOCUS_PRIORITY_IDS = [816, 762, 818, 117, 585, 165, 87, 99, 163, 599, 301, 111, 752]
_FOCUS_PRIORITY_INDEX = {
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


def _card(
    key: str | None,
    x: int = 19,
    *,
    conf: float = 0.90,
    upgraded: bool | None = True,
    customized: bool | None = False,
    custom_count: int | None = None,
    custom_option_ids: list[int] | None = None,
    extra_play_icon: bool | None = None,
    card_id: int | None = None,
    playable: bool = True,
    yolo_label: str = "cards",
) -> dict:
    item = {
        "key": key,
        "box": [x, 884, 188, 249],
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


def _seq_rule(targets=(), *, wait_turns: int = 3, target_policy: str = "reserve_first", waiting=()):
    return {
        "targets": list(targets),
        "wait_turns": wait_turns,
        "wait_after_success": False,
        "target_policy": target_policy,
        "drinks": {
            "before": [],
            "after": [],
            "waiting": list(waiting),
            "targets": {t: {"before": [], "after": []} for t in targets},
        },
    }


def _make_action(
    profession: str = "集中",
    *,
    early_deck_compression: dict | None = None,
    turn: int = 6,
    battle_number: int = 2,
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
    action._last_full_hand_keys = None
    action._last_full_hand_has_unknown = False
    action._last_full_hand_turn = None
    action._last_useless_boxes = ()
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
    action._active_pointer_state = None
    action._full_power_value = None
    action._double_effect_pending_count = 0
    action._card_played_counts = {}
    action._drink_used_counts = {}
    action._drink_attempted_triggers = set()
    action._drink_hud_attempted = set()
    action._drink_hud_rules = []
    action._drink_absent_names = set()
    action._planned_custom_opts = {}
    action._battle_confirmed_plays = 0
    action.hif_battle_number = battle_number
    return action


def _setup_focus_battle(
    *,
    turn: int = 5,
    compression_priority: float | None = 11.5,
    compression_enabled: bool = True,
    min_remaining_turns: int = 4,
    prioritize_safe_extra_play: bool = True,
    exclude_card_ids: list[int] | None = None,
    battle_number: int = 1,
):
    edc: dict = {"enabled": compression_enabled, "min_remaining_turns": min_remaining_turns}
    if compression_enabled:
        if compression_priority is not None:
            edc["priority"] = compression_priority
        if not prioritize_safe_extra_play:
            edc["prioritize_safe_extra_play"] = False
        if exclude_card_ids:
            edc["exclude_card_ids"] = list(exclude_card_ids)
    act = _make_action("集中", early_deck_compression=edc, turn=turn, battle_number=battle_number)
    act.priority_index = dict(_FOCUS_PRIORITY_INDEX)
    act.unknown_priority = 99.0
    act.unconfigured_card_preference = {"mode": "none", "remaining_turns_lte": 3, "prefer_upgraded": False}
    return act


def _setup_pull_source_make_hand_room(action):
    """配置 国民的アイドル+ -> 脚光+ 反向检索与满 5 手安全腾格。"""
    rules = {
        "国民的アイドル+": _seq_rule(("脚光+",), wait_turns=3, target_policy="reserve_first", waiting=("初星黒酢",)),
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
                        "make_hand_room": True,
                    },
                }
            ]
        }
    )


def _wire_fake_drink_bar(action, bar_bottles: list[str]) -> list[str]:
    """挂载真实 _consume_battle_drinks 流程所需的轻桩，返回按序喝掉的饮料名列表。"""
    remaining = list(bar_bottles)
    consumed: list[str] = []
    opened_index = [-1]

    def boxes_for_count(n: int) -> list[list[int]]:
        return [[action.DRINK_SLOT_XS[i], action.DRINK_SLOT_BOX_Y, 70, 70] for i in range(n)]

    action._wait_running = lambda ctx, *_a, **_k: not getattr(ctx.tasker, "stopping", False)
    action._wait_for_drink_list_stable = lambda _c, expected_count=None: True
    action._battle_drink_boxes = lambda _c, _img=None: boxes_for_count(len(remaining))
    action._drink_vision_usable = lambda: False

    def open_detail(_c, pos, _label):
        xs = [action.DRINK_SLOT_XS[i] + 35 for i in range(len(remaining))]
        idx = min(range(len(xs)), key=lambda i: abs(xs[i] - pos[0]))
        opened_index[0] = idx
        return True

    def read_identity(_c):
        idx = opened_index[0]
        if 0 <= idx < len(remaining):
            return remaining[idx], remaining[idx]
        return None, ""

    def use_drink(_c, initial_identity=None):
        idx = opened_index[0]
        name = remaining.pop(idx)
        consumed.append(name)
        return True

    action._open_drink_detail = open_detail
    action._read_battle_drink_identity = read_identity
    action._close_drink_detail = lambda _c: True
    action._use_drink = use_drink
    action._wait_for_battle_drink_return = lambda _c: True
    action._drink_screencap = lambda _c: None
    return consumed


class RealBattle20261230CounterfactualTest(unittest.TestCase):
    """2026-12-30 本战 1/2 真实手牌反事实回归测试（4 大典型场景）。"""

    def setUp(self):
        COMMON._hif_recovery.reset(None)

    def tearDown(self):
        COMMON._hif_recovery.reset(None)

    def test_01_b1_t5_t4_and_b2_t9_compression_11_5_beats_seishintouitsu_and_recovers_endgame(self):
        """场景①：压缩插入位 11.5 时 衝動+/パフォーマンスの基本+ 压过 精神統一+(12)，L1 不越线，rem<4 收尾恢复。"""
        # B1 T5 (seq=33 -> 35 -> 37): 有 L1 核心卡时严格先出 L1，余牌时 衝動+ 经 L2b 压过 精神統一+(12)
        act_b1 = _setup_focus_battle(turn=5, compression_priority=11.5, battle_number=1)
        b1_t5_full = [
            _card("衝動+", 19, upgraded=None, customized=False),
            _card("シュプレヒコール+", 141, upgraded=None, customized=False),
            _card("精神統一+", 264, upgraded=None, customized=True, custom_count=2),
            _card("あなたがくれた夢+", 388, upgraded=None, customized=False),
            _card("眠気", 517, upgraded=False, customized=False),
        ]
        self.assertEqual(act_b1._decide(None, b1_t5_full)["key"], "あなたがくれた夢+")

        b1_t5_after_yume = [
            _card("衝動+", 19, upgraded=None, customized=False),
            _card("シュプレヒコール+", 183, upgraded=None, customized=False),
            _card("精神統一+", 347, upgraded=True, customized=True, custom_count=2),
            _card("眠気", 515, upgraded=False, customized=False),
        ]
        self.assertEqual(act_b1._decide(None, b1_t5_after_yume)["key"], "シュプレヒコール+")

        b1_t5_tail = [
            _card("衝動+", 50, upgraded=False, customized=False),
            _card("精神統一+", 265, upgraded=True, customized=True, custom_count=2),
            _card("眠気", 483, upgraded=False, customized=False),
        ]
        self.assertEqual(act_b1._decide(None, b1_t5_tail)["key"], "衝動+")

        # B1 T4 临界回合 (rem == min_remaining_turns == 4): 衝動+ 仍压过 精神統一+(12)
        act_b1._last_turn_count = 4
        b1_t4_tail = [
            _card("衝動+", 157, upgraded=False, customized=False),
            _card("精神統一+", 374, upgraded=True, customized=True, custom_count=2),
        ]
        self.assertEqual(act_b1._decide(None, b1_t4_tail)["key"], "衝動+")

        # B2 T9 (seq=24 -> 26): シュプレヒコール+(6) 属 L1 优先；余牌 パフォーマンスの基本+ 压过 精神統一+(12)
        act_b2 = _setup_focus_battle(turn=9, compression_priority=11.5, battle_number=2)
        b2_t9_seq24 = [
            _card("パフォーマンスの基本+", 49, upgraded=False, customized=False),
            _card("シュプレヒコール+", 265, upgraded=True, customized=False),
            _card("精神統一+", 483, upgraded=True, customized=True, custom_count=2),
        ]
        self.assertEqual(act_b2._decide(None, b2_t9_seq24)["key"], "シュプレヒコール+")

        b2_t9_seq26 = [
            _card("パフォーマンスの基本+", 157, upgraded=False, customized=False),
            _card("精神統一+", 374, upgraded=True, customized=True, custom_count=2),
        ]
        self.assertEqual(act_b2._decide(None, b2_t9_seq26)["key"], "パフォーマンスの基本+")

        # B2 T3 收尾 (rem=3 < 4): 压缩关闭，精神統一+(12) 恢复压过 パフォーマンスの基本+ 与 衝動+
        act_b2._last_turn_count = 3
        b2_t3_seq50 = [
            _card("精神統一+", 265, upgraded=True, customized=True, custom_count=2),
            _card("パフォーマンスの基本+", 482, upgraded=False, customized=False),
        ]
        self.assertEqual(act_b2._decide(None, b2_t3_seq50)["key"], "精神統一+")
        self.assertEqual(act_b2._decide(None, b1_t4_tail)["key"], "精神統一+")

        # 单卡排除 exclude_card_ids=[896]: 排除 衝動+ 后 T5 恢复由 精神統一+(12) 胜出
        act_excl = _setup_focus_battle(turn=5, compression_priority=11.5, exclude_card_ids=[896], battle_number=1)
        self.assertEqual(act_excl._decide(None, b1_t5_tail)["key"], "精神統一+")

        # 向后兼容：省略 priority 时压缩线默认等于 unknown_priority(99.0)，精神統一+(12) 留在 L1 胜出
        act_compat = _setup_focus_battle(turn=5, compression_priority=None, battle_number=1)
        self.assertEqual(act_compat._decide(None, b1_t5_tail)["key"], "精神統一+")

    def test_02_b1_t8_and_b2_t11_unconfigured_shoudou_sr_beats_reaction_n_regardless_of_conf(self):
        """场景②：B1 T8 / B2 T11 未配置池 衝動+(SR) 稳定战胜 リアクションの基本+(N)，不受 YOLO 置信度左右。"""
        b1_t8_hand = [
            _card("衝動+", 49, conf=0.968270, upgraded=False, customized=False),
            _card("リアクションの基本+", 265, conf=0.971568, upgraded=False, customized=False),
            _card("眠気", 482, conf=0.990000, upgraded=False, customized=False),
        ]
        b2_t11_hand = [
            _card("衝動+", 157, conf=0.970029, upgraded=False, customized=False),
            _card("リアクションの基本+", 374, conf=0.973123, upgraded=False, customized=False),
        ]
        extreme_inverted_hand = [
            _card("衝動+", 157, conf=0.550000, upgraded=False, customized=False),
            _card("リアクションの基本+", 374, conf=0.999000, upgraded=False, customized=False),
        ]

        for comp_enabled in (True, False):
            with self.subTest(compression_enabled=comp_enabled):
                act_b1 = _setup_focus_battle(turn=8, compression_enabled=comp_enabled, battle_number=1)
                self.assertEqual(act_b1._decide(None, b1_t8_hand)["key"], "衝動+")

                act_b2 = _setup_focus_battle(turn=11, compression_enabled=comp_enabled, battle_number=2)
                self.assertEqual(act_b2._decide(None, b2_t11_hand)["key"], "衝動+")
                self.assertEqual(act_b2._decide(None, extreme_inverted_hand)["key"], "衝動+")

    def test_03_l2a_safe_extra_play_lead_and_5_hand_draw2_overflow_yield_l2b(self):
        """场景③：L2a 压缩前先打安全再动卡、prioritize_safe_extra_play=False 关闭前置、5 满手 draw(2) 精准防爆牌。"""
        act = _setup_focus_battle(turn=7, compression_priority=11.5, prioritize_safe_extra_play=True)
        # 将 アイドル宣言+(99) 挪出 L1，放到压缩线下（未配置或 >=11.5），测试 L2a vs L2b
        act.priority_index = {"脚光+": 1, "精神統一+": 12}

        # 3 张手牌 + rem_uses=2: 3 - 1 + 2 = 4 <= 5（不爆牌！），L2a アイドル宣言+(draw=2) 正常前置打在 L2b 静かな意志+ 之前
        act._hud_snapshot = {"remaining_turns": 7, "hand_card_count": 3, "remaining_card_uses": 2}
        act._last_hand_card_count = 3
        hand_3 = [
            _card("精神統一+", 49, upgraded=True, customized=True, custom_count=2),
            _card("静かな意志+", 265, upgraded=True, customized=False),
            _card("アイドル宣言+", 482, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_3)["key"], "アイドル宣言+")

        # 可循环安全再动卡 #479 夢はまだ続く+: 开 prioritize_safe_extra_play 时领跑 L2b，关闭时退让 L2b
        hand_loop = [
            _card("精神統一+", 49, upgraded=True, customized=True, custom_count=2),
            _card("静かな意志+", 265, upgraded=True, customized=False),
            _card("夢はまだ続く+", 482, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_loop)["key"], "夢はまだ続く+")

        act_no_l2a = _setup_focus_battle(turn=7, compression_priority=11.5, prioritize_safe_extra_play=False)
        act_no_l2a.priority_index = {"脚光+": 1, "精神統一+": 12}
        act_no_l2a._hud_snapshot = {"remaining_turns": 7, "hand_card_count": 3, "remaining_card_uses": 2}
        self.assertEqual(act_no_l2a._decide(None, hand_loop)["key"], "静かな意志+")

        # T7: 5 张满手 + 同时有 draw(2) 与 draw(0)/draw(1) 两张 L2a -> L2a 内不爆牌优先
        act._hud_snapshot = {"remaining_turns": 7, "hand_card_count": 5, "remaining_card_uses": 2}
        act._last_hand_card_count = 5
        hand_5_mixed_l2a = [
            _card("アイドル宣言+", 19, upgraded=True, customized=False),       # draw(2) -> 5-1+2=6 爆牌
            _card("アイドル魂+", 141, upgraded=True, customized=False),        # draw(0) -> 5-1+0=4 不爆牌
            _card("静かな意志+", 265, upgraded=True, customized=False),        # L2b
            _card("精神統一+", 388, upgraded=True, customized=True, custom_count=2),
            _card("眠気", 512, upgraded=False, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_5_mixed_l2a)["key"], "アイドル魂+")

        hand_5_draw1_l2a = [
            _card("アイドル宣言+", 19, upgraded=True, customized=False),       # draw(2) -> 6 爆牌
            _card("勝利をつかめ！+", 141, upgraded=True, customized=False),     # draw(1) -> 5-1+1=5 不爆牌
            _card("静かな意志+", 265, upgraded=True, customized=False),
            _card("精神統一+", 388, upgraded=True, customized=True, custom_count=2),
            _card("眠気", 512, upgraded=False, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_5_draw1_l2a)["key"], "勝利をつかめ！+")

        # T5: 5 张满手 + 全部 L2a 均会爆牌 + remaining_card_uses >= 2 + L2b 非空 -> 退让 L2b 先腾 1 格
        hand_5_only_draw2_l2a = [
            _card("アイドル宣言+", 19, upgraded=True, customized=False),       # draw(2) -> 6 爆牌
            _card("静かな意志+", 141, upgraded=True, customized=False),        # L2b
            _card("精神統一+", 265, upgraded=True, customized=True, custom_count=2),
            _card("精神統一+", 388, upgraded=True, customized=True, custom_count=2),
            _card("眠気", 512, upgraded=False, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_5_only_draw2_l2a)["key"], "静かな意志+")

        # T6: 5 张满手 + 全部 L2a 爆牌，但 remaining_card_uses == 1（最后一动！）-> 不得退让 L2b（保住本回合连打！）
        act._hud_snapshot = {"remaining_turns": 7, "hand_card_count": 5, "remaining_card_uses": 1}
        self.assertEqual(act._decide(None, hand_5_only_draw2_l2a)["key"], "アイドル宣言+")

    def test_04_b2_t6_max_uses_per_turn_1_blocks_double_senburi_soda_and_resets_next_turn(self):
        """场景④：B2 T6 max_uses_per_turn=1 阻止同回合连喝 2 瓶 センブリソーダ，下回合重置，未设时不隐式限流。"""
        cat = strategy_v2.load_catalog()
        ctx = NS(tasker=NS(stopping=False))

        # 4a. 定时规则 remaining_turn=6 + max_uses_per_turn=1，饮料栏持有 2 瓶 センブリソーダ -> 本回合只喝 1 瓶
        act_cap = _make_action("集中", turn=6, battle_number=2)
        act_cap._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [14],
                "battle_rules": [
                    {
                        "id": "dr_14_t6",
                        "drink_id": 14,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "max_uses_per_turn": 1,
                    }
                ],
            },
            cat.drink_id_to_name,
            cat.card_id_to_name,
        )
        consumed_cap = _wire_fake_drink_bar(act_cap, ["センブリソーダ", "センブリソーダ"])
        self.assertTrue(act_cap._process_battle_drink_timing(ctx, 6))
        self.assertEqual(consumed_cap, ["センブリソーダ"])

        # 4b. 战斗条件规则 + max_uses_per_turn=1：同回合二次触发被阻断，进入下回合(T5)计数清零恢复可喝
        act_hud = _make_action("集中", turn=6, battle_number=2)
        act_hud._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [14],
                "battle_rules": [
                    {
                        "id": "dr_14_hud",
                        "drink_id": 14,
                        "trigger": "hud_condition",
                        "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 6}],
                        "max_uses_per_turn": 1,
                    }
                ],
            },
            cat.drink_id_to_name,
            cat.card_id_to_name,
        )
        consumed_hud = _wire_fake_drink_bar(act_hud, ["センブリソーダ", "センブリソーダ"])
        snap_t6 = hv.BattleHudSnapshot(remaining_turns=6, stamina=24, stamina_max=30)
        self.assertTrue(act_hud._process_hud_drink_rules(ctx, snap_t6, identified=[_card("あなたがくれた夢+", 19)]))
        self.assertEqual(consumed_hud, ["センブリソーダ"])
        # 即使清理了同帧去重集，max_uses_per_turn=1 仍阻断 T6 第 2 瓶
        act_hud._drink_hud_attempted.clear()
        self.assertFalse(act_hud._process_hud_drink_rules(ctx, snap_t6, identified=[_card("あなたがくれた夢+", 19)]))
        self.assertEqual(consumed_hud, ["センブリソーダ"])
        # 进入下回合 T5：单回合计数自动清零，可喝第 2 瓶
        act_hud._last_turn_count = 5
        snap_t5 = hv.BattleHudSnapshot(remaining_turns=5, stamina=24, stamina_max=30)
        self.assertTrue(act_hud._process_hud_drink_rules(ctx, snap_t5, identified=[_card("あなたがくれた夢+", 19)]))
        self.assertEqual(consumed_hud, ["センブリソーダ", "センブリソーダ"])

        # 4c. 零黑箱对照：未设 max_uses_per_turn 时，同回合 2 瓶 センブリソーダ 照常连喝，绝不隐式限流
        act_uncapped = _make_action("集中", turn=6, battle_number=2)
        act_uncapped._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [14],
                "battle_rules": [
                    {
                        "id": "dr_14_uncapped",
                        "drink_id": 14,
                        "trigger": "remaining_turn",
                        "turn": 6,
                    }
                ],
            },
            cat.drink_id_to_name,
            cat.card_id_to_name,
        )
        consumed_uncapped = _wire_fake_drink_bar(act_uncapped, ["センブリソーダ", "センブリソーダ"])
        self.assertTrue(act_uncapped._process_battle_drink_timing(ctx, 6))
        self.assertEqual(consumed_uncapped, ["センブリソーダ", "センブリソーダ"])


class SixProfessionAdversarialBoundaryMatrixTest(unittest.TestCase):
    """全 6 职业（好调/集中/好印象/元気/全力/強気）20 场景对抗边界矩阵（S01–S20）。"""

    def setUp(self):
        COMMON._hif_recovery.reset(None)

    def tearDown(self):
        COMMON._hif_recovery.reset(None)

    def test_s01_focus_non_sequence_immediate_double_cards_sync_pending_count_and_block_l2(self):
        """S01 [集中]: 无编排下打出立即双发卡 #163/#790/#792/#794 主动递增 _double_effect_pending_count 并阻断 L2。"""
        reg = cs.load_card_semantics()
        for cid in (163, 790, 792, 794):
            cname = reg.get_card(cid)["name"]
            with self.subTest(card_id=cid, card_name=cname):
                act = _setup_focus_battle(turn=7, compression_priority=11.5)
                act.priority_index = {"精神統一+": 12}
                self.assertFalse(act._is_double_window_active())

                played = _card(cname, 19, card_id=cid, upgraded=True, customized=False)
                act._on_card_played_confirmed({"type": "play", "key": cname, "box": played["box"]}, [played])

                self.assertGreaterEqual(act._double_effect_pending_count, 1)
                self.assertTrue(act._is_double_window_active())
                # 双发激活期 L2a(アイドル宣言+) 与 L2b(衝動+) 均被阻断，按 L3 顺位出 精神統一+(12)
                next_hand = [
                    _card("アイドル宣言+", 19, upgraded=True, customized=False),
                    _card("衝動+", 183, upgraded=True, customized=False),
                    _card("精神統一+", 347, upgraded=True, customized=True, custom_count=2),
                ]
                self.assertEqual(act._decide(None, next_hand)["key"], "精神統一+")

    def test_s02_focus_conditional_double_309_forces_hud_sampling_without_false_immediate_pending(self):
        """S02 [集中]: 条件延后双发 #309 入道雲と、きみ+ 不提前误增 pending 计数，仅触发本回合 HUD 强制采样。"""
        act = _setup_focus_battle(turn=7, compression_priority=11.5)
        card_309 = _card("入道雲と、きみ+", 19, card_id=309, upgraded=True, customized=False)
        act._on_card_played_confirmed({"type": "play", "key": "入道雲と、きみ+", "box": card_309["box"]}, [card_309])

        self.assertEqual(act._double_effect_pending_count, 0)
        self.assertFalse(act._is_double_window_active())
        self.assertTrue(
            bool(getattr(act, "_force_sample_double_card_effect", False))
            or bool(getattr(act, "_sample_double_card_effect_turn", None) is not None)
            or ("double_card_effect" in act._required_hud_metrics())
        )

    def test_s03_focus_make_hand_room_blocked_in_double_window_and_prefers_zero_action_when_multi_use(self):
        """S03 [集中]: 双发窗内 _select_hand_room_action 返 None；非双发多动时优先 0 动安全再动腾格。"""
        act = _setup_focus_battle(turn=6, compression_priority=11.5, battle_number=2)
        _setup_pull_source_make_hand_room(act)
        act.priority_index["静かな意志+"] = 4
        act.priority_index["アイドル魂+"] = 11

        hand_5 = [
            _card("静かな意志+", 19, upgraded=True, customized=False),       # 1 动安全腾格，基础优先级更靠前(4)
            _card("アイドル魂+", 141, upgraded=True, customized=False),      # 0 动安全再动腾格(draw=0)，基础优先级靠后(11)
            _card("脚光+", 265, upgraded=True, customized=False),
            _card("脚光+", 388, upgraded=True, customized=False),
            _card("眠気", 512, upgraded=False, customized=False),
        ]

        # 双发窗激活（HUD double_card_effect=1 或未采样时的 _double_effect_pending_count=1）：严禁腾格吃双发
        snap_double = hv.BattleHudSnapshot(
            remaining_turns=6,
            hand_card_count=5,
            additional_card_uses=1,
            double_card_effect=1,
            buffs={"good_condition": 6},
            buffs_complete=True,
        )
        self.assertIsNone(
            act._select_hand_room_action(
                hand_5, hud_snapshot=snap_double, drink_held_checker=lambda *_a, **_k: True,
            )
        )

        act._double_effect_pending_count = 1
        snap_pending_unmeasured = hv.BattleHudSnapshot(
            remaining_turns=6,
            hand_card_count=5,
            additional_card_uses=1,
            double_card_effect=None,
            buffs={"good_condition": 6},
            buffs_complete=True,
        )
        self.assertIsNone(
            act._select_hand_room_action(
                hand_5, hud_snapshot=snap_pending_unmeasured, drink_held_checker=lambda *_a, **_k: True,
            )
        )

        # 非双发 + remaining_card_uses=2：优先 0 动安全腾格 アイドル魂+（优于基础优先级更靠前但耗 1 动的 静かな意志+）
        act._double_effect_pending_count = 0
        snap_normal = hv.BattleHudSnapshot(
            remaining_turns=6,
            hand_card_count=5,
            additional_card_uses=1,
            double_card_effect=0,
            buffs={"good_condition": 6},
            buffs_complete=True,
        )
        room_act = act._select_hand_room_action(
            hand_5, hud_snapshot=snap_normal, drink_held_checker=lambda *_a, **_k: True,
        )
        self.assertIsNotNone(room_act)
        self.assertEqual(room_act["card"]["key"], "アイドル魂+")

    def test_s04_focus_double_window_avoids_legend_card_in_unconfigured_pool(self):
        """S04 [集中]: 双发窗激活时，未配置池避让 L 卡（#722 完全無欠 不触发追加发动）改选非 L 卡。"""
        act = _setup_focus_battle(turn=7, compression_priority=11.5)
        act.priority_index = {}
        act._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=7, double_card_effect=1)
        hand = [
            _card("完全無欠", 19, card_id=722, conf=0.99, upgraded=False, customized=False),
            _card("衝動+", 265, card_id=896, conf=0.70, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand)["key"], "衝動+")

    def test_s05_focus_resource_cost_reduction_31_33_unlocks_l2a_while_partial_and_extra_turn_blocked(self):
        """S05 [集中]: opt#31/#33 减耗归 0 解锁 #117/#139 进 L2a；未减满或 extra_turn(#171[33]) 拦截。"""
        act = _setup_focus_battle(turn=7, compression_priority=11.5)
        act.priority_index = {"精神統一+": 12}

        # 未减耗 #117 存在感+ (goodConditionTurns-=1) 不进 L2a，由 L2b 静かな意志+ 或 精神統一+ 处理
        hand_117_plain = [
            _card("存在感+", 19, card_id=117, upgraded=True, customized=False),
            _card("静かな意志+", 183, card_id=111, upgraded=True, customized=False),
            _card("精神統一+", 347, card_id=752, upgraded=True, customized=True, custom_count=2),
        ]
        self.assertEqual(act._decide(None, hand_117_plain)["key"], "静かな意志+")

        # 确证 opt#31 归 0 后 #117[31] 进 L2a，领跑 L2b 静かな意志+
        hand_117_opt31 = [
            _card("存在感+", 19, card_id=117, upgraded=True, customized=True, custom_count=1, custom_option_ids=[31]),
            _card("静かな意志+", 183, card_id=111, upgraded=True, customized=False),
            _card("精神統一+", 347, card_id=752, upgraded=True, customized=True, custom_count=2),
        ]
        self.assertEqual(act._decide(None, hand_117_opt31)["key"], "存在感+")

        # 确证 opt#33 归 0 后 #139[33] 进 L2a；未减耗 #139、未减满 #87[32]/#165[32]/#762[31] 及 extra_turn #171[33] 均拦截
        hand_139_plain = [
            _card("ゆめみごこち+", 19, card_id=139, upgraded=True, customized=False),
            _card("静かな意志+", 183, card_id=111, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_139_plain)["key"], "静かな意志+")

        hand_139_opt33 = [
            _card("ゆめみごこち+", 19, card_id=139, upgraded=True, customized=True, custom_count=1, custom_option_ids=[33]),
            _card("静かな意志+", 183, card_id=111, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_139_opt33)["key"], "ゆめみごこち+")

        reg = cs.load_card_semantics()
        for blocked_cid, opt_id in ((87, 32), (165, 32), (762, 31), (171, 33)):
            cname = reg.get_card(blocked_cid)["name"]
            with self.subTest(blocked_cid=blocked_cid, opt_id=opt_id, card_name=cname):
                hand_blocked = [
                    _card(cname, 19, card_id=blocked_cid, upgraded=True, customized=True, custom_count=1, custom_option_ids=[opt_id]),
                    _card("静かな意志+", 183, card_id=111, upgraded=True, customized=False),
                ]
                self.assertEqual(act._decide(None, hand_blocked)["key"], "静かな意志+")

    def test_s06_focus_delayed_modal_and_deck_bloat_traps_blocked_from_l2(self):
        """S06 [集中]: 延迟/条件再动(#599/#509/#833/#910/#941/#317[38])拦 L2a，高危/塞牌/弹窗(#247/#830/#875/#831/#705/#161)拦 L2。"""
        reg = cs.load_card_semantics()
        act = _setup_focus_battle(turn=7, compression_priority=11.5)

        # 6a. 6 张延迟/条件/时机敏感再动卡绝不得经 L2a 压过压缩线下的已配置 L2b 卡 静かな意志+(11.8)
        act.priority_index = {"静かな意志+": 11.8, "精神統一+": 12}
        for cid, opt_ids in ((599, None), (509, None), (833, None), (910, None), (941, None), (317, [38])):
            cname = reg.get_card(cid)["name"]
            with self.subTest(l2a_trap_id=cid, trap_name=cname):
                self.assertFalse(
                    cs.is_safe_extra_play_card(
                        reg.get_card(cid),
                        upgraded=True,
                        customized=bool(opt_ids),
                        confirmed_custom_options=opt_ids,
                        extra_play_icon=True,
                    )
                )
                trap_card = _card(
                    cname,
                    19,
                    card_id=cid,
                    upgraded=True,
                    customized=bool(opt_ids),
                    custom_count=len(opt_ids) if opt_ids else None,
                    custom_option_ids=opt_ids,
                    extra_play_icon=True,
                )
                shizuka = _card("静かな意志+", 265, card_id=111, upgraded=True, customized=False)
                self.assertEqual(act._decide(None, [trap_card, shizuka])["key"], "静かな意志+")

        # 6b. 高危时机敏感/弹窗/塞牌/换手陷阱卡不得进入 L2a 或 L2b（绝不压过 L3 精神統一+@12）
        act.priority_index = {"精神統一+": 12}
        trap_specs = [
            (599, None, True),
            (833, None, True),
            (910, None, True),
            (941, None, True),
            (317, [38], True),
            (247, None, True),
            (830, None, True),
            (875, None, True),
            (831, None, True),
            (705, None, True),
            (161, None, True),
        ]
        for cid, opt_ids, ep_icon in trap_specs:
            cname = reg.get_card(cid)["name"]
            with self.subTest(l2_trap_id=cid, trap_name=cname):
                trap_card = _card(
                    cname,
                    19,
                    card_id=cid,
                    upgraded=True,
                    customized=bool(opt_ids),
                    custom_count=len(opt_ids) if opt_ids else None,
                    custom_option_ids=opt_ids,
                    extra_play_icon=ep_icon,
                )
                seishin = _card("精神統一+", 265, card_id=752, upgraded=True, customized=True, custom_count=2)
                self.assertEqual(act._decide(None, [trap_card, seishin])["key"], "精神統一+")

    def test_s07_focus_l2_dynamic_stamina_guardrail_blocks_high_cost_compression(self):
        """S07 [集中]: 低体力无元气时，动态体力护栏阻止高耗 safe_normal 借 L2 压缩压过 精神統一+(12)。"""
        act = _setup_focus_battle(turn=7, compression_priority=11.5)
        act.priority_index = {"精神統一+": 12}
        act._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=7, stamina=5, stamina_max=30, genki=0)
        hand = [
            _card("静かな意志+", 19, card_id=111, upgraded=True, customized=False),   # cost-=4
            _card("精神統一+", 265, card_id=752, upgraded=True, customized=True, custom_count=2),
        ]
        self.assertEqual(act._decide(None, hand)["key"], "精神統一+")

    def test_s08_good_condition_cross_card_upgraded_true_bonus_vs_same_key_copy_order(self):
        """S08 [好调]: 跨卡仅加权 upgraded=True（不借 None 压 False）；同名副本严格保留 True > None > False。"""
        act = _make_action("好调", turn=6)
        act.priority_index = {}
        act.unconfigured_card_preference = {"mode": "none", "remaining_turns_lte": 3, "prefer_upgraded": True}

        # 跨卡（同分层 N 纯伤卡 #2 vs #649）：仅 upgraded=True 加权，upgraded=None 不得借虚假加权压过 upgraded=False
        hand_cross_true = [
            _card("アピールの基本+", 19, card_id=2, conf=0.95, upgraded=False, customized=False),
            _card("リアクションの基本+", 265, card_id=649, conf=0.70, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_cross_true)["key"], "リアクションの基本+")

        hand_cross_none = [
            _card("アピールの基本+", 19, card_id=2, conf=0.95, upgraded=False, customized=False),
            _card("リアクションの基本+", 265, card_id=649, conf=0.70, upgraded=None, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_cross_none)["key"], "アピールの基本+")

        # 同名副本：严格保留 True > None > False
        copy_false = _card("衝動+", 19, conf=0.99, upgraded=False, customized=False)
        copy_none = _card("衝動+", 183, conf=0.80, upgraded=None, customized=False)
        copy_true = _card("衝動+", 347, conf=0.60, upgraded=True, customized=False)
        self.assertEqual(act._decide(None, [copy_false, copy_none])["box"], copy_none["box"])
        self.assertEqual(act._decide(None, [copy_false, copy_none, copy_true])["box"], copy_true["box"])

    def test_s09_good_condition_u4_619_anti_suicide_multi_use_and_final_single_use_unlock(self):
        """S09 [好调]: 未配置 U4 #619 世界一の勇気+ 非末回合压底、末回合 rem_uses=2 防自杀、rem_uses=1 解禁。"""
        act = _make_action("好调", turn=5)
        act.priority_index = {}
        act.unconfigured_card_preference = {"mode": "none", "remaining_turns_lte": 3, "prefer_upgraded": False}
        hand = [
            _card("世界一の勇気+", 19, card_id=619, conf=0.99, upgraded=True, customized=False),
            _card("リアクションの基本+", 265, card_id=649, conf=0.65, upgraded=False, customized=False),
        ]

        # 非末回合 (rem=5): U4 压底
        act._hud_snapshot = {"remaining_turns": 5, "remaining_card_uses": 1}
        self.assertEqual(act._decide(None, hand)["key"], "リアクションの基本+")

        # 确认末回合 (rem=1, extra=0) 但 remaining_card_uses=2 且存在其他 U1-U3 可打牌: 防自杀，先打普通牌
        act._last_turn_count = 1
        act._extra_turn_read_confirmed = True
        act._pending_extra_turns = 0
        act._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 2}
        self.assertEqual(act._decide(None, hand)["key"], "リアクションの基本+")

        # 确认末回合最后一动 (remaining_card_uses=1): U4 解禁至 U1 爆发
        act._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 1}
        self.assertEqual(act._decide(None, hand)["key"], "世界一の勇気+")

    def test_s10_genki_u4_153_anti_suicide_and_sole_playable_unlock(self):
        """S10 [元気]: 未配置 U4 #153 届いて！+ 末回合 rem_uses=2 防自杀、rem_uses=1 解禁、仅剩烦恼牌时解禁。"""
        act = _make_action("元気", turn=4)
        act.priority_index = {}
        act.unconfigured_card_preference = {"mode": "none", "remaining_turns_lte": 3, "prefer_upgraded": False}
        hand = [
            _card("届いて！+", 19, card_id=153, conf=0.99, upgraded=True, customized=False),
            _card("元気な挨拶+", 265, card_id=47, conf=0.65, upgraded=True, customized=False),
        ]

        # 非末回合: U4 抑制
        act._hud_snapshot = {"remaining_turns": 4, "remaining_card_uses": 1}
        self.assertEqual(act._decide(None, hand)["key"], "元気な挨拶+")

        # 确认末回合 rem_uses=2: 防自杀
        act._last_turn_count = 1
        act._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 2}
        self.assertEqual(act._decide(None, hand)["key"], "元気な挨拶+")

        # 确认末回合 rem_uses=1: 解禁
        act._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 1}
        self.assertEqual(act._decide(None, hand)["key"], "届いて！+")

        # 确认末回合 rem_uses=2 但手牌仅剩 #153 + 眠気（无其他 U1-U3 可打牌）: 允许出 #153 而非 眠気
        act._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 2}
        sole_hand = [
            _card("届いて！+", 19, card_id=153, conf=0.80, upgraded=True, customized=False),
            _card("眠気", 265, card_id=23, conf=0.99, upgraded=False, customized=False),
        ]
        self.assertEqual(act._decide(None, sole_hand)["key"], "届いて！+")

    def test_s11_genki_unconfirmed_or_pseudo_final_turn_keeps_u4_locked(self):
        """S11 [元気]: 带追加回合(+1)或未确认追加回合清零的伪末回合，U4 #153 保持锁定不自毁。"""
        act = _make_action("元気", turn=1)
        act.priority_index = {}
        act.unconfigured_card_preference = {"mode": "none", "remaining_turns_lte": 3, "prefer_upgraded": False}
        hand = [
            _card("届いて！+", 19, card_id=153, conf=0.99, upgraded=True, customized=False),
            _card("元気な挨拶+", 265, card_id=47, conf=0.65, upgraded=True, customized=False),
        ]

        # 伪末回合：尚有 +1 追加回合
        act._extra_turn_read_confirmed = True
        act._pending_extra_turns = 1
        act._hud_snapshot = {"remaining_turns": 1, "extra_turn": 1, "remaining_card_uses": 1}
        self.assertEqual(act._decide(None, hand)["key"], "元気な挨拶+")

        # 未确认追加回合状态：保守不解禁
        act._extra_turn_read_confirmed = False
        act._pending_extra_turns = 0
        act._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 1}
        self.assertEqual(act._decide(None, hand)["key"], "元気な挨拶+")

    def test_s12_genki_u3_negative_cards_demoted_early_and_nemuke_adder_relaxes_late(self):
        """S12 [元気]: U3 塞眠気(#711)与重负面(#101/#133)早中期低于 U1 常规卡；rem<=2 时塞眠気放宽。"""
        act = _make_action("元気", turn=6)
        act.priority_index = {}
        act.unconfigured_card_preference = {"mode": "none", "remaining_turns_lte": 3, "prefer_upgraded": False}

        # 早中期(rem=6): U1 元気な挨拶+(R) 胜过 U3 重负面 (#101/#133/#723) 与塞眠気 (#711)
        for neg_cid, neg_name in (
            (101, "ハイテンション+"),
            (133, "ひなたぼっこ+"),
            (723, "王者の風格"),
            (711, "冒険心+"),
        ):
            with self.subTest(u3_card_id=neg_cid, u3_card_name=neg_name):
                self.assertEqual(
                    act._decide(
                        None,
                        [
                            _card(neg_name, 19, card_id=neg_cid, conf=0.99, upgraded=True, customized=False),
                            _card("元気な挨拶+", 265, card_id=47, conf=0.65, upgraded=True, customized=False),
                        ],
                    )["key"],
                    "元気な挨拶+",
                )

        # 终局(rem=2 <= 2): 塞眠気(#711) 从 U3 放宽至 U2，胜过仍留在 U3 的重负面卡(#101/#133)
        act._last_turn_count = 2
        for heavy_cid, heavy_name in ((101, "ハイテンション+"), (133, "ひなたぼっこ+")):
            with self.subTest(late_heavy_cid=heavy_cid, heavy_name=heavy_name):
                self.assertEqual(
                    act._decide(
                        None,
                        [
                            _card("冒険心+", 19, card_id=711, conf=0.70, upgraded=True, customized=False),
                            _card(heavy_name, 265, card_id=heavy_cid, conf=0.99, upgraded=True, customized=False),
                        ],
                    )["key"],
                    "冒険心+",
                )

    def test_s13_good_impression_no_sequence_163_activates_double_window_and_blocks_l2(self):
        """S13 [好印象]: 真实好印象配置 play_sequences=[] 下打出 #163 立即激活双发窗，阻断后续 L2 压缩。"""
        act = _make_action(
            "好印象",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 11.5},
            turn=7,
        )
        act.priority_index = {"国民的アイドル+": 10, "スポットライト+": 12}
        act.unknown_priority = 99.0
        self.assertIsNone(act._followups)

        c163 = _card("国民的アイドル+", 19, card_id=163, upgraded=True, customized=False)
        act._on_card_played_confirmed({"type": "play", "key": "国民的アイドル+", "box": c163["box"]}, [c163])
        self.assertTrue(act._is_double_window_active())

        # 双发窗内不让 L2 压缩卡(アイドル宣言+/静かな意志+) 插队吃掉双发，按 L3 顺位出 スポットライト+(12)
        next_hand = [
            _card("アイドル宣言+", 19, card_id=99, upgraded=True, customized=False),
            _card("静かな意志+", 183, card_id=111, upgraded=True, customized=False),
            _card("スポットライト+", 347, card_id=295, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, next_hand)["key"], "スポットライト+")

    def test_s14_good_impression_upgraded_none_conservative_intersection_blocks_asymmetric_cards(self):
        """S14 [好印象]: upgraded=None 对不对称卡(#147/#12/#47/#151/#317)取 {False,True} 最严交集拦截 L2。"""
        reg = cs.load_card_semantics()
        act = _make_action(
            "好印象",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 11.5},
            turn=7,
        )
        act.priority_index = {"スポットライト+": 12}
        act.unknown_priority = 99.0

        # upgraded=None 时，未强化为 risky 或强化为 timing_sensitive 的不对称卡均被拦截
        for cid in (147, 12, 47, 151, 317):
            cname = reg.get_card(cid)["name"]
            with self.subTest(card_id=cid, card_name=cname):
                hand = [
                    _card(cname, 19, card_id=cid, upgraded=None, customized=False),
                    _card("スポットライト+", 265, card_id=295, upgraded=True, customized=False),
                ]
                self.assertEqual(act._decide(None, hand)["key"], "スポットライト+")

        # 确证 upgraded=True 的 #147 魅惑のパフォーマンス+ 则可正常通过 L2b 压过 スポットライト+(12)
        hand_147_up = [
            _card("魅惑のパフォーマンス+", 19, card_id=147, upgraded=True, customized=False),
            _card("スポットライト+", 265, card_id=295, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_147_up)["key"], "魅惑のパフォーマンス+")

    def test_s15_full_power_unified_pipeline_preserves_l0_hand_rules_and_runs_l2_compression(self):
        """S15 [全力]: 单一决策流水线同时保留 L0 本領発揮+/アイドルになります+ 显式手牌规则与 L2 压缩能力。"""
        act = _make_action(
            "全力",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 10.5},
            turn=7,
        )
        act.priority_index = {
            "アイドルになります+": 1,
            "本領発揮+": 2,
            "羽ばたけ！+": 3,
            "わたしは、風！+": 4,
            "アッチェレランド+": 11,
        }
        act.unknown_priority = 15.5

        # L0 规则 1：同手同时有 羽ばたけ！+ 与 わたしは、風！+ 时禁止打 本領発揮+
        hand_both_finishers = [
            _card("本領発揮+", 19, card_id=754, upgraded=True, customized=False),
            _card("羽ばたけ！+", 183, card_id=780, upgraded=True, customized=False),
            _card("わたしは、風！+", 347, card_id=878, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_both_finishers)["key"], "羽ばたけ！+")

        # L0 规则 2：缺 羽ばたけ！+/わたしは、風！+ 时禁止打 アイドルになります+，且由 L2 压缩卡 静かな意志+ 压过 アッチェレランド+(11)
        hand_no_finisher = [
            _card("アイドルになります+", 19, card_id=441, upgraded=True, customized=False),
            _card("アッチェレランド+", 183, card_id=403, upgraded=True, customized=False),
            _card("静かな意志+", 347, card_id=111, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_no_finisher)["key"], "静かな意志+")

    def test_s16_full_power_buried_cards_base_gt_unknown_never_pulled_up_by_l2(self):
        """S16 [全力]: 压底卡 (base > unknown_priority) 绝不被 L2 拉起，且在 L5 严格排在 L4 未配置卡之后。"""
        act = _make_action(
            "全力",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 10.5},
            turn=7,
        )
        act.priority_index = {
            "アッチェレランド+": 11,
            "眠気": 15,
            "モチベ+": 16,      # safe_normal 但显式埋在 unknown_priority=15.5 之下！
        }
        act.unknown_priority = 15.5

        # L2 绝不拉起压底区(base=16 > unknown=15.5) 的 モチベ+ 压过 L3 アッチェレランド+(11)
        hand_vs_l3 = [
            _card("モチベ+", 19, card_id=553, upgraded=True, customized=False),
            _card("アッチェレランド+", 265, card_id=403, upgraded=True, customized=False),
        ]
        self.assertEqual(act._decide(None, hand_vs_l3)["key"], "アッチェレランド+")

        # L4 未配置卡 (一歩+ @ unknown=15.5) 严格胜过 L5 压底卡 (モチベ+ @ 16)
        act_no_comp = _make_action("全力", early_deck_compression={"enabled": False}, turn=7)
        act_no_comp.priority_index = {"眠気": 15, "モチベ+": 16}
        act_no_comp.unknown_priority = 15.5
        hand_vs_l4 = [
            _card("モチベ+", 19, card_id=553, upgraded=True, customized=False),
            _card("一歩+", 265, card_id=385, upgraded=True, customized=False),
        ]
        self.assertEqual(act_no_comp._decide(None, hand_vs_l4)["key"], "一歩+")

    def test_s17_full_power_upgraded_none_505_840_pointer_u2_and_u4_787(self):
        """S17 [全力]: upgraded=None 拦 #505/#840（含 make_hand_room）、全力态禁切态 U2、U4 #787 防自杀。"""
        act = _make_action(
            "全力",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 10.5},
            turn=7,
        )
        act.priority_index = {"アッチェレランド+": 11}
        act.unknown_priority = 15.5

        # #505 おてつき注意！+ (upgraded=None): 未强化无再动，拦截 L2a
        self.assertEqual(
            act._decide(
                None,
                [
                    _card("おてつき注意！+", 19, card_id=505, upgraded=None, customized=False),
                    _card("アッチェレランド+", 265, card_id=403, upgraded=True, customized=False),
                ],
            )["key"],
            "アッチェレランド+",
        )
        # #840 弱気じゃいられない！+ (upgraded=None): 未强化 cost-=8 risky，拦截 L2a/L2b；确证 upgraded=True 则放行
        self.assertEqual(
            act._decide(
                None,
                [
                    _card("弱気じゃいられない！+", 19, card_id=840, upgraded=None, customized=False),
                    _card("アッチェレランド+", 265, card_id=403, upgraded=True, customized=False),
                ],
            )["key"],
            "アッチェレランド+",
        )
        self.assertEqual(
            act._decide(
                None,
                [
                    _card("弱気じゃいられない！+", 19, card_id=840, upgraded=True, customized=False),
                    _card("アッチェレランド+", 265, card_id=403, upgraded=True, customized=False),
                ],
            )["key"],
            "弱気じゃいられない！+",
        )

        # #505 (upgraded=None) 在 rem_uses=1 的 make_hand_room 中必须被拦截（未强化无再动！）
        act_room = _setup_focus_battle(turn=6, battle_number=2)
        _setup_pull_source_make_hand_room(act_room)
        snap_rem1 = hv.BattleHudSnapshot(
            remaining_turns=6,
            hand_card_count=5,
            additional_card_uses=0,
            double_card_effect=0,
            buffs={"good_condition": 6},
            buffs_complete=True,
        )
        hand_505_only = [
            _card("おてつき注意！+", 19, card_id=505, upgraded=None, customized=False),
            _card("脚光+", 141, upgraded=True, customized=False),
            _card("脚光+", 265, upgraded=True, customized=False),
            _card("脚光+", 388, upgraded=True, customized=False),
            _card("眠気", 512, upgraded=False, customized=False),
        ]
        self.assertIsNone(
            act_room._select_hand_room_action(
                hand_505_only, hud_snapshot=snap_rem1, drink_held_checker=lambda *_a, **_k: True,
            )
        )

        # 全力指针态 U2：处于 全力 态时，非切态 U1 卡(一歩+) 胜过切强气/温存卡(せーのっ！+)
        act_u = _make_action("全力", early_deck_compression={"enabled": False}, turn=6)
        act_u.priority_index = {}
        act_u._active_pointer_state = "全力"
        self.assertEqual(
            act_u._decide(
                None,
                [
                    _card("せーのっ！+", 19, card_id=401, conf=0.99, upgraded=True, customized=False),
                    _card("一歩+", 265, card_id=385, conf=0.65, upgraded=True, customized=False),
                ],
            )["key"],
            "一歩+",
        )

        # U4 #787 グランドフィナーレ: 确认末回合 rem_uses=2 防自杀，rem_uses=1 解禁
        act_u._last_turn_count = 1
        hand_787 = [
            _card("グランドフィナーレ", 19, card_id=787, conf=0.99, upgraded=False, customized=False),
            _card("一歩+", 265, card_id=385, conf=0.65, upgraded=True, customized=False),
        ]
        act_u._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 2}
        self.assertEqual(act_u._decide(None, hand_787)["key"], "一歩+")
        act_u._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 1}
        self.assertEqual(act_u._decide(None, hand_787)["key"], "グランドフィナーレ")

    def test_s18_strong_delayed_card_rules_never_pulled_up_by_l2(self):
        """S18 [強気]: 命中延后型 card_rules (priority_override >= compression_priority 或 eff > base) 绝不被 L2 拉起。"""
        # 18a. priority_override=99.0 显式延后 safe_normal 卡 #405 はじけるパッション+
        act_ovr = _make_action(
            "強気",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 8.5},
            turn=6,
        )
        act_ovr.priority_index = {"はじけるパッション+": 5, "アッチェレランド+": 9}
        act_ovr.unknown_priority = 11.0
        act_ovr._apply_strategy_v2_battle(
            {
                "card_rules": [
                    {
                        "card_id": 405,
                        "gate": False,
                        "priority_override": 99.0,
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 4}],
                    }
                ]
            }
        )
        act_ovr._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6)
        hand = [
            _card("はじけるパッション+", 19, card_id=405, upgraded=True, customized=False),
            _card("アッチェレランド+", 265, card_id=403, upgraded=True, customized=False),
        ]
        self.assertEqual(act_ovr._decide(None, hand)["key"], "アッチェレランド+")

        # 18b. 负向 priority_boost=-10 显式延后 (eff=15 > base=5) 同样绝不被 L2 拉起
        act_delay = _make_action(
            "強気",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 8.5},
            turn=6,
        )
        act_delay.priority_index = {"はじけるパッション+": 5, "アッチェレランド+": 9}
        act_delay.unknown_priority = 11.0
        act_delay._apply_strategy_v2_battle(
            {
                "card_rules": [
                    {
                        "card_id": 405,
                        "gate": False,
                        "priority_boost": -10,
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 4}],
                    }
                ]
            }
        )
        act_delay._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6)
        self.assertEqual(act_delay._decide(None, hand)["key"], "アッチェレランド+")

    def test_s19_strong_hazard_custom_options_37_42_43_89_93_94_and_pointer_awareness(self):
        """S19 [強気]: {37,42,43,89,93,94} 定制歧义拦截 L2 与 make_hand_room；确证 #219[38] 放行；強気指针态感知。"""
        reg = cs.load_card_semantics()
        act = _make_action(
            "強気",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 8.5},
            turn=6,
        )
        act.priority_index = {"アッチェレランド+": 9}
        act.unknown_priority = 11.0

        # 19a. customized=True 且选项未确证：#557(42/93), #547/#553/#555/#880(43), #79(37), #405/#407(42), #219(94) 全拦
        with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
            for cid in (557, 547, 553, 555, 880, 79, 405, 407, 219):
                cname = reg.get_card(cid)["name"]
                with self.subTest(unconfirmed_custom_cid=cid, card_name=cname):
                    hand = [
                        _card(cname, 19, card_id=cid, upgraded=True, customized=True, custom_count=1),
                        _card("アッチェレランド+", 265, card_id=403, upgraded=True, customized=False),
                    ]
                    self.assertEqual(act._decide(None, hand)["key"], "アッチェレランド+")

            # customized=None 且在 _planned_custom_opts 中（如 #557 计划定制 42）同样拦截
            act._planned_custom_opts = {557: {42}}
            self.assertEqual(
                act._decide(
                    None,
                    [
                        _card("インフルエンサー+", 19, card_id=557, upgraded=True, customized=None),
                        _card("アッチェレランド+", 265, card_id=403, upgraded=True, customized=False),
                    ],
                )["key"],
                "アッチェレランド+",
            )
            act._planned_custom_opts = {}

        # 19b. 确证 #219 仅定制 [38]（无 94 extra_turn）：放行 L2a；若叠加 [38, 94] 则拦截
        self.assertEqual(
            act._decide(
                None,
                [
                    _card("絶対に負けない+", 19, card_id=219, upgraded=True, customized=True, custom_count=1, custom_option_ids=[38]),
                    _card("アッチェレランド+", 265, card_id=403, upgraded=True, customized=False),
                ],
            )["key"],
            "絶対に負けない+",
        )
        self.assertEqual(
            act._decide(
                None,
                [
                    _card("絶対に負けない+", 19, card_id=219, upgraded=True, customized=True, custom_count=2, custom_option_ids=[38, 94]),
                    _card("アッチェレランド+", 265, card_id=403, upgraded=True, customized=False),
                ],
            )["key"],
            "アッチェレランド+",
        )

        # 19c. opt#43 holdSelected 未确证同步拦截 make_hand_room（防弹选卡弹窗！）
        act_room = _setup_focus_battle(turn=6, battle_number=2)
        _setup_pull_source_make_hand_room(act_room)
        snap_rem2 = hv.BattleHudSnapshot(
            remaining_turns=6,
            hand_card_count=5,
            additional_card_uses=1,
            double_card_effect=0,
            buffs={"good_condition": 6},
            buffs_complete=True,
        )
        with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
            for cid in (547, 553, 555, 880):
                cname = reg.get_card(cid)["name"]
                with self.subTest(make_hand_room_opt43_cid=cid, card_name=cname):
                    hand_43 = [
                        _card(cname, 19, card_id=cid, upgraded=True, customized=True, custom_count=1),
                        _card("脚光+", 141, upgraded=True, customized=False),
                        _card("脚光+", 265, upgraded=True, customized=False),
                        _card("脚光+", 388, upgraded=True, customized=False),
                        _card("眠気", 512, upgraded=False, customized=False),
                    ]
                    self.assertIsNone(
                        act_room._select_hand_room_action(
                            hand_43, hud_snapshot=snap_rem2, drink_held_checker=lambda *_a, **_k: True,
                        )
                    )

        # 19d. 強気 指针态感知：处于 温存 态时切 strong(#401 SR) 不受罚，胜过 R 卡(#385)
        act_ptr = _make_action("強気", early_deck_compression={"enabled": False}, turn=6)
        act_ptr.priority_index = {}
        act_ptr._active_pointer_state = "温存"
        self.assertEqual(
            act_ptr._decide(
                None,
                [
                    _card("せーのっ！+", 19, card_id=401, conf=0.70, upgraded=True, customized=False),
                    _card("一歩+", 265, card_id=385, conf=0.99, upgraded=True, customized=False),
                ],
            )["key"],
            "せーのっ！+",
        )

    def test_s20_zero_black_box_redline_across_all_six_professions(self):
        """S20 [全 6 职业]: 零黑箱红线 — 不暗箱锁已配置清零卡、不隐式重排 L1 核心卡、关闭压缩全职业零干预。"""
        # 20a. 已配置 U4 资源清零卡(#153/#619/#787) 在非末回合且 rem_uses=2 时 100% 按玩家顺位打出
        for prof, finisher_id, finisher_name in (
            ("元気", 153, "届いて！+"),
            ("好调", 619, "世界一の勇気+"),
            ("全力", 787, "グランドフィナーレ"),
        ):
            with self.subTest(profession=prof, finisher=finisher_name):
                act = _make_action(prof, early_deck_compression={"enabled": True, "priority": 5.5}, turn=8)
                act.priority_index = {finisher_name: 0, "存在感+": 3}
                act._hud_snapshot = {"remaining_turns": 8, "remaining_card_uses": 2}
                hand = [
                    _card(finisher_name, 19, card_id=finisher_id, upgraded=True, customized=False),
                    _card("存在感+", 265, card_id=117, upgraded=True, customized=False),
                ]
                self.assertEqual(act._decide(None, hand)["key"], finisher_name)

        # 20b. L1 核心区绝不因 [+1] 再动隐式调序（あなたがくれた夢+@2 严格胜过 シュプレヒコール+@6 与 アイドル宣言+@7）
        act_focus = _setup_focus_battle(turn=7, compression_priority=11.5)
        self.assertEqual(
            act_focus._decide(
                None,
                [
                    _card("あなたがくれた夢+", 19, card_id=818, upgraded=True, customized=False),
                    _card("シュプレヒコール+", 183, card_id=87, upgraded=True, customized=False, extra_play_icon=True),
                    _card("アイドル宣言+", 347, card_id=99, upgraded=True, customized=False, extra_play_icon=True),
                ],
            )["key"],
            "あなたがくれた夢+",
        )

        # 20c. 全 6 职业关闭压缩时，已配置低优先级限 1 / 再动卡绝不越过靠前的普通循环卡
        for prof in ("好调", "集中", "好印象", "元気", "全力", "強気"):
            with self.subTest(disabled_compression_prof=prof):
                act = _make_action(prof, early_deck_compression={"enabled": False}, turn=8)
                act.priority_index = {"アピールの基本+": 2, "アイドル宣言+": 6, "静かな意志+": 7}
                hand = [
                    _card("アピールの基本+", 19, card_id=2, upgraded=True, customized=False),
                    _card("アイドル宣言+", 183, card_id=99, upgraded=True, customized=False),
                    _card("静かな意志+", 347, card_id=111, upgraded=True, customized=False),
                ]
                self.assertEqual(act._decide(None, hand)["key"], "アピールの基本+")


if __name__ == "__main__":
    unittest.main()
