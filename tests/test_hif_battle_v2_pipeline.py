"""统一 L0–L5 战斗决策流水线、双发 P0 修复与单回合用饮上限回归测试。"""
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
    action._rollover_epoch = 0
    action._turn_epoch = 0
    action._hud_snapshot = None
    action._hud_required_metrics = None
    action._remaining_card_uses = None
    action._active_pointer_state = None
    action._full_power_value = None
    action._double_effect_pending_count = 0
    action._force_sample_double_card_effect = False
    action._force_sample_double_next_turn_once = False
    action._hand_settled_for_drink_turn = None
    action._drink_rule_turn_key = None
    action._drink_rule_turn_uses = {}
    action._drink_used_counts = {}
    action._drink_attempted_triggers = set()
    action._drink_hud_attempted = set()
    action._drink_hud_rules = []
    action._drink_absent_names = set()
    action._drinks_unavailable = False
    action._planned_custom_opts = {}
    action.hif_battle_number = 2
    return action


class DoubleWindowP0FixesTest(unittest.TestCase):
    def test_immediate_double_cards_increment_pending_count_without_sequences(self):
        sem = cs.load_card_semantics()
        for cid in (163, 790, 792, 794):
            cname = sem.card_name(cid)
            with self.subTest(card_id=cid, name=cname):
                act = _make_action(
                    profession="強気",
                    early_deck_compression={"enabled": True, "priority": 11.5},
                    turn=6,
                )
                act.priority_index = {"精神統一+": 12}
                act.unknown_priority = 13
                act._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=6, double_card_effect=0)
                played = _card(cname, 10, card_id=cid)
                act._on_card_played_confirmed({"type": "play", "key": cname, "box": played["box"]}, [played])
                self.assertEqual(act._double_effect_pending_count, 1)
                self.assertTrue(act._is_double_window_active())
                # 双发激活期严禁 L2a/L2b 压过 L3 精神統一+
                hand = [_card("精神統一+", 10), _card("アイドル宣言+", 170), _card("衝動+", 330)]
                self.assertEqual(act._decide(None, hand)["key"], "精神統一+")

    def test_delayed_double_card_309_sets_force_sample_without_false_pending_increment(self):
        act = _make_action(profession="好印象", turn=6)
        played = _card("入道雲と、きみ+", 10, card_id=309)
        act._on_card_played_confirmed({"type": "play", "key": "入道雲と、きみ+", "box": played["box"]}, [played])
        self.assertEqual(act._double_effect_pending_count, 0)
        self.assertTrue(act._force_sample_double_card_effect)
        self.assertFalse(act._is_double_window_active())

    def test_run_battle_loop_immediate_163_and_delayed_309_double_sampling_and_settled_drink_delay(self):
        # 端到端 _run_battle 主循环核验：
        # tick 0 (turn=6): 打 #163 国民的アイドル+ -> 先消化旧计数再递增 pending=1（绝不自消）
        # tick 1 (turn=6): sample_double_card_effect=True 校准双发，随后打 #309 入道雲と、きみ+ -> 置 _force_sample_double_card_effect=True
        # tick 2 (turn=6): sample_double_card_effect=True 仍开启，且此时手牌已稳态 -> _effective_drink_pre_delay() == 0.6s
        # tick 3 (turn=5 首帧): 换回合转存 _force_sample_double_next_turn_once=True -> 首帧采样一次并读到 0 后清零
        # tick 4 (turn=5 次帧): 仅多采 1 帧即止，sample_double_card_effect=False
        b0 = [20, 884, 150, 240]
        ticks = [
            {"turn": 6, "cards": [{"key": "国民的アイドル+", "box": b0}], "obs_double": 0},
            {"turn": 6, "cards": [{"key": "入道雲と、きみ+", "box": b0}], "obs_double": 1},
            {"turn": 6, "cards": [{"key": "存在感+", "box": b0}], "obs_double": 0},
            {"turn": 5, "cards": [{"key": "存在感+", "box": b0}], "obs_double": 0},
            {"turn": 5, "cards": [{"key": "存在感+", "box": b0}], "obs_double": 0},
        ]
        state = {"tick": 0, "sample_double_flags": [], "settled_delays": []}
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)

        act = _make_action(profession="好印象", turn=6)
        act._load_config = lambda *_a, **_k: None
        act._load_hif_battle_drink_policy = lambda *_a, **_k: None
        act._load_hif_sequences = lambda *_a, **_k: None
        act._load_hif_debug = lambda *_a, **_k: False
        act._load_hif_battle_skip = lambda *_a, **_k: False
        act._wait_until_playable = lambda *_a, **_k: True
        act._detect_battle_number = lambda *_a, **_k: (setattr(act, "_last_turn_count", 6) or 2)
        act._process_battle_drink_timing = lambda *_a, **_k: False
        act._process_sequence_after = lambda *_a, **_k: False
        act._process_hud_drink_rules = lambda *_a, **_k: False
        act._prepare_sequence_before = lambda *_a, **_k: False
        act._handle_move_cards = lambda *_a, **_k: False
        act._is_drink_detail_open = lambda *_a, **_k: False
        act._is_hand_flashing = lambda *_a, **_k: False
        act._hif_probe_unknowns = lambda *_a, **_k: False
        act._confirm_card_hand = lambda *_a, **_k: "stable"
        act._wait_running = lambda *_a, **_k: True
        act._check_battle_progress = lambda *_a, **_k: False
        act._is_battle_end = lambda *_a, **_k: state["tick"] >= len(ticks)
        act._read_turn_count = lambda *_a, **_k: (
            setattr(act, "_last_turn_count", ticks[state["tick"]]["turn"]) or ticks[state["tick"]]["turn"]
        )
        act._hif_card_boxes = lambda *_a, **_k: [(c["box"], 0.95) for c in ticks[state["tick"]]["cards"]]
        act._hif_fill_occluded = lambda boxes, *_a, **_k: list(boxes)
        act._release_unusable_paired_card = lambda *_a, **_k: None
        act._get_card_info = lambda *_a, **_k: (0, 0, 1, [0, 0, 1, 1], b0)
        act._identify_card_cached = lambda _c, _i, idx, *_a, **_k: (ticks[state["tick"]]["cards"][idx]["key"], 0.99)

        def fake_sample_hud(_c, _i, **kwargs):
            cur = ticks[state["tick"]]
            state["sample_double_flags"].append(bool(kwargs.get("sample_double_card_effect")))
            state["settled_delays"].append(act._effective_drink_pre_delay())
            return hv.BattleHudSnapshot(
                remaining_turns=cur["turn"],
                double_card_effect=cur["obs_double"] if kwargs.get("sample_double_card_effect") else None,
            )

        act._sample_hud_snapshot = fake_sample_hud
        act._decide = lambda _c, hand, **_k: {"type": "play", "box": hand[0]["box"], "key": hand[0]["key"]}

        def fake_play(_c, _box):
            state["tick"] += 1
            return True

        act._play_a_card = fake_play

        def fake_reco(node, _img, **_kw):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=state["tick"] < len(ticks))
            if node == "ProduceHIF__ProduceRecognitionCards":
                return NS(all_results=[])
            return NS(hit=False, all_results=[], filtered_results=[])

        ctx = NS(tasker=NS(stopping=False), run_recognition=fake_reco)
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame):
            self.assertTrue(act._run_battle(ctx, NS(node_name="ProduceHIF__ProduceCardsAuto")))

        self.assertEqual(state["sample_double_flags"], [False, True, True, True, False])
        self.assertEqual(state["settled_delays"], [0.6, 0.6, 0.6, 0.6, 0.6])

    def test_delayed_309_cross_turn_double_window_blocks_l2_on_next_turn(self):
        # 回合 6 先打 #309 再以最后一动打出非 L 行动卡触发跨回合双发（无 ttl）；
        # 回合 5 首帧采样读到 double_card_effect=1，阻断 L2 压缩并让 L3 精神統一+ 胜出，消耗后回合 4 停止采样。
        b0 = [20, 884, 150, 240]
        b1 = [180, 884, 150, 240]
        ticks = [
            {"turn": 6, "cards": [{"key": "入道雲と、きみ+", "box": b0}], "obs_double": 0},
            {"turn": 6, "cards": [{"key": "存在感+", "box": b0}], "obs_double": 0},
            {
                "turn": 5,
                "cards": [{"key": "精神統一+", "box": b0}, {"key": "衝動+", "box": b1}],
                "obs_double": 1,
            },
            {"turn": 4, "cards": [{"key": "精神統一+", "box": b0}, {"key": "衝動+", "box": b1}], "obs_double": 0},
        ]
        state = {"tick": 0, "sample_double_flags": [], "played_keys": []}
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)

        act = _make_action(
            profession="好印象",
            early_deck_compression={"enabled": True, "priority": 11.5, "min_remaining_turns": 4},
            turn=6,
        )
        act.priority_index = {"入道雲と、きみ+": 1, "存在感+": 2, "精神統一+": 12}
        act.unknown_priority = 13
        act._load_config = lambda *_a, **_k: None
        act._load_hif_battle_drink_policy = lambda *_a, **_k: None
        act._load_hif_sequences = lambda *_a, **_k: None
        act._load_hif_debug = lambda *_a, **_k: False
        act._load_hif_battle_skip = lambda *_a, **_k: False
        act._wait_until_playable = lambda *_a, **_k: True
        act._detect_battle_number = lambda *_a, **_k: (setattr(act, "_last_turn_count", 6) or 2)
        act._process_battle_drink_timing = lambda *_a, **_k: False
        act._process_sequence_after = lambda *_a, **_k: False
        act._process_hud_drink_rules = lambda *_a, **_k: False
        act._prepare_sequence_before = lambda *_a, **_k: False
        act._handle_move_cards = lambda *_a, **_k: False
        act._is_drink_detail_open = lambda *_a, **_k: False
        act._is_hand_flashing = lambda *_a, **_k: False
        act._hif_probe_unknowns = lambda *_a, **_k: False
        act._confirm_card_hand = lambda *_a, **_k: "stable"
        act._wait_running = lambda *_a, **_k: True
        act._check_battle_progress = lambda *_a, **_k: False
        act._is_battle_end = lambda *_a, **_k: state["tick"] >= len(ticks)
        act._read_turn_count = lambda *_a, **_k: (
            setattr(act, "_last_turn_count", ticks[state["tick"]]["turn"]) or ticks[state["tick"]]["turn"]
        )
        act._hif_card_boxes = lambda *_a, **_k: [(c["box"], 0.95) for c in ticks[state["tick"]]["cards"]]
        act._hif_fill_occluded = lambda boxes, *_a, **_k: list(boxes)
        act._release_unusable_paired_card = lambda *_a, **_k: None
        act._get_card_info = lambda *_a, **_k: (0, 0, len(ticks[state["tick"]]["cards"]), [0, 0, 1, 1], b0)

        def fake_ident(_c, _i, idx, *_a, **_k):
            act._hif_last_upgraded = True
            act._hif_last_customized = False
            act._hif_last_custom_count = 0
            return ticks[state["tick"]]["cards"][idx]["key"], 0.99

        act._identify_card_cached = fake_ident

        def fake_sample_hud(_c, _i, **kwargs):
            cur = ticks[state["tick"]]
            state["sample_double_flags"].append(bool(kwargs.get("sample_double_card_effect")))
            return hv.BattleHudSnapshot(
                remaining_turns=cur["turn"],
                double_card_effect=cur["obs_double"] if kwargs.get("sample_double_card_effect") else None,
            )

        act._sample_hud_snapshot = fake_sample_hud

        def fake_play(_c, box):
            cur_cards = ticks[state["tick"]]["cards"]
            key = next((c["key"] for c in cur_cards if c["box"] == box), None)
            state["played_keys"].append(key)
            state["tick"] += 1
            return True

        act._play_a_card = fake_play

        def fake_reco(node, _img, **_kw):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=state["tick"] < len(ticks))
            if node == "ProduceHIF__ProduceRecognitionCards":
                return NS(all_results=[])
            return NS(hit=False, all_results=[], filtered_results=[])

        ctx = NS(tasker=NS(stopping=False), run_recognition=fake_reco)
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame):
            self.assertTrue(act._run_battle(ctx, NS(node_name="ProduceHIF__ProduceCardsAuto")))

        self.assertEqual(state["sample_double_flags"], [False, True, True, False])
        # 回合 5 双发激活期内阻断 L2 衝動+，改为 L3 精神統一+；回合 4 双发已耗尽恢复 L2 衝動+
        self.assertEqual(state["played_keys"], ["入道雲と、きみ+", "存在感+", "精神統一+", "衝動+"])

    def test_make_hand_room_blocked_in_double_window_and_conservative_upgraded_none(self):
        act = _make_action(profession="集中", turn=6)
        act.priority_index = {"脚光+": 1, "静かな意志+": 2, "全力サポート+": 3}
        act._drink_hud_rules = [
            {
                "id": "dr_kurozu",
                "name": "初星黒酢",
                "drink_id": 22,
                "trigger": "hud_condition",
                "turn": None,
                "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 4}],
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
                "max_uses_per_turn": None,
            }
        ]
        hand5 = [
            _card("脚光+", 10),
            _card("静かな意志+", 130),
            _card("全力サポート+", 250),
            _card("わたしだけの思い出+", 370),
            _card("アイドル宣言+", 490),
        ]
        snap5_double = {"remaining_turns": 6, "hand_card_count": 5, "remaining_card_uses": 2, "double_card_effect": 1}
        # 双发激活（通过 hud_snapshot 或 _double_effect_pending_count）均立即返回 None
        self.assertIsNone(
            act._select_hand_room_action(hand5, hud_snapshot=snap5_double, drink_held_checker=lambda *_a, **_k: True)
        )
        act._double_effect_pending_count = 1
        self.assertIsNone(
            act._select_hand_room_action(
                hand5,
                hud_snapshot={"remaining_turns": 6, "hand_card_count": 5, "remaining_card_uses": 2},
                drink_held_checker=lambda *_a, **_k: True,
            )
        )
        act._double_effect_pending_count = 0

        # remaining_card_uses >= 2 时优先选 immediate_extra_play=True（全力サポート+），即使 静かな意志+ 优先级更高
        picked = act._select_hand_room_action(
            hand5,
            hud_snapshot={"remaining_turns": 6, "hand_card_count": 5, "remaining_card_uses": 2},
            drink_held_checker=lambda *_a, **_k: True,
        )
        self.assertIsNotNone(picked)
        self.assertEqual(picked["card"]["key"], "全力サポート+")

        # upgraded=None 保守交集：#505 おてつき注意！ 未强化无再动，rem=1 下严禁放行
        hand5_505 = [
            _card("脚光+", 10),
            _card("おてつき注意！+", 130, upgraded=None, card_id=505),
            _card("わたしだけの思い出+", 250),
            _card("アイドル宣言+", 370),
            _card("仕切り直し+", 490),
        ]
        self.assertIsNone(
            act._select_hand_room_action(
                hand5_505,
                hud_snapshot={"remaining_turns": 6, "hand_card_count": 5, "remaining_card_uses": 1},
                drink_held_checker=lambda *_a, **_k: True,
            )
        )

        # 高危定制歧义 {43}：#547/#553/#555/#880 customized=True 未确证时在 make_hand_room(rem=2) 被拦截
        sem = cs.load_card_semantics()
        for cid in (547, 553, 555, 880):
            cname = sem.card_name(cid)
            with self.subTest(card_id=cid, name=cname):
                hand5_haz = [
                    _card("脚光+", 10),
                    _card(cname, 130, customized=True, custom_count=1, card_id=cid),
                    _card("わたしだけの思い出+", 250),
                    _card("アイドル宣言+", 370),
                    _card("仕切り直し+", 490),
                ]
                with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
                    self.assertIsNone(
                        act._select_hand_room_action(
                            hand5_haz,
                            hud_snapshot={"remaining_turns": 6, "hand_card_count": 5, "remaining_card_uses": 2},
                            drink_held_checker=lambda *_a, **_k: True,
                        )
                    )


class UnifiedL0ToL5PipelineTest(unittest.TestCase):
    def test_l1_core_l2a_l2b_l3_l4_l5_unified_across_professions(self):
        act = _make_action(
            profession="集中",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 11.5},
            turn=8,
        )
        act.priority_index = {
            "わたしだけの思い出+": 0,
            "脚光+": 1,
            "あなたがくれた夢+": 2,
            "羽ばたけ！+": 10,
            "精神統一+": 12,
            "アピールの基本+": 16,  # base > unknown_priority(13) 压底卡
        }
        act.unknown_priority = 13

        # L1 严守：羽ばたけ！+(10) < 11.5，L2a アイドル宣言+ 与 L2b 衝動+ 绝不越线
        self.assertEqual(
            act._decide(None, [_card("羽ばたけ！+", 10), _card("アイドル宣言+", 170), _card("衝動+", 330)])["key"],
            "羽ばたけ！+",
        )

        # L2b 废除旧暗墙：压缩插入位=11.5 时，未配置限1回 衝動+/パフォーマンスの基本+ 压过 精神統一+(12)
        self.assertEqual(
            act._decide(None, [_card("精神統一+", 10), _card("パフォーマンスの基本+", 170)])["key"],
            "パフォーマンスの基本+",
        )
        self.assertEqual(
            act._decide(None, [_card("精神統一+", 10), _card("衝動+", 170), _card("パフォーマンスの基本+", 330)])["key"],
            "衝動+",
        )

        # L2b 线下已配置限1回优先于未配置限1回
        act.priority_index["飛躍+"] = 12.5
        self.assertEqual(
            act._decide(
                None,
                [_card("精神統一+", 10), _card("飛躍+", 170, customized=False), _card("衝動+", 330)],
            )["key"],
            "飛躍+",
        )

        # exclude_card_ids 精确排除单卡不参与自动压缩
        act._apply_strategy_v2_battle(
            {"early_deck_compression": {"enabled": True, "min_remaining_turns": 4, "priority": 11.5, "exclude_card_ids": [79, 896]}}
        )
        self.assertEqual(
            act._decide(None, [_card("精神統一+", 10), _card("飛躍+", 170, customized=False), _card("衝動+", 330)])["key"],
            "精神統一+",
        )

        # L3 收尾自动恢复：rem=3 < 4 时 精神統一+(12) 重新压过未配置限1回 衝動+
        act._apply_strategy_v2_battle(
            {"early_deck_compression": {"enabled": True, "min_remaining_turns": 4, "priority": 11.5}}
        )
        act._last_turn_count = 3
        self.assertEqual(
            act._decide(None, [_card("精神統一+", 10), _card("衝動+", 170)])["key"],
            "精神統一+",
        )

        # L4 vs L5：base > unknown_priority(13) 的压底已配置卡排在 L4 未配置之后、L5 烦恼卡之前
        act._last_turn_count = 3
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("衝動+", 170), _card("眠気", 330)])["key"],
            "衝動+",
        )
        self.assertEqual(
            act._decide(None, [_card("アピールの基本+", 10), _card("眠気", 170)])["key"],
            "アピールの基本+",
        )

    def test_l2_never_pulls_up_bottom_configured_or_delayed_card_rules(self):
        # 1) 全力压底限1回卡（base > unknown_priority）绝不被 L2 拉起
        fp = _make_action(
            profession="全力",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 10.5},
            turn=8,
        )
        fp.priority_index = {"精神統一+": 12, "飛躍+": 16}
        fp.unknown_priority = 15.5
        self.assertEqual(
            fp._decide(None, [_card("精神統一+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "精神統一+",
        )

        # 2) 強気命中延后型 card_rules（eff > base 或 priority_override >= compression_priority）绝不被 L2 拉起
        st = _make_action(
            profession="強気",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 11.5},
            turn=8,
        )
        st.priority_index = {"精神統一+": 12, "飛躍+": 12.2}
        st.unknown_priority = 13
        st._apply_strategy_v2_battle(
            {
                "card_rules": [
                    {
                        "card_id": 79,
                        "priority_override": 99.0,
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 4}],
                    }
                ]
            }
        )
        st._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=8)
        self.assertEqual(
            st._decide(None, [_card("精神統一+", 10), _card("飛躍+", 170, customized=False)])["key"],
            "精神統一+",
        )

    def test_l2a_safe_extra_play_overflow_formula_and_toggle(self):
        act = _make_action(
            profession="集中",
            early_deck_compression={
                "enabled": True,
                "min_remaining_turns": 4,
                "priority": 11.5,
                "prioritize_safe_extra_play": True,
            },
            turn=8,
        )
        act.priority_index = {"精神統一+": 12}
        act.unknown_priority = 13
        logs: list[str] = []
        act._hif_log_changed = lambda slot, msg, *a, **k: logs.append(msg)

        # L2a 可循环安全再动 #479 夢はまだ続く+ 与 归0定制 #117[31] 存在感+ 均前置并记纯中文日志
        act._hud_snapshot = {"remaining_turns": 8, "hand_card_count": 3, "remaining_card_uses": 2}
        self.assertEqual(
            act._decide(None, [_card("精神統一+", 10), _card("衝動+", 170), _card("夢はまだ続く+", 330)])["key"],
            "夢はまだ続く+",
        )
        self.assertTrue(any(m.startswith("HIF再动前置:") for m in logs))

        # 存在感+[31] 确证减耗归 0 后成为安全再动进入 L2a；未减耗则留在时机敏感不进 L2a
        self.assertEqual(
            act._decide(
                None,
                [_card("精神統一+", 10), _card("存在感+", 170, customized=True, custom_option_ids=[31])],
            )["key"],
            "存在感+",
        )
        self.assertEqual(
            act._decide(None, [_card("精神統一+", 10), _card("存在感+", 170, customized=False)])["key"],
            "精神統一+",
        )

        # 3 张手牌 + rem=2 + アイドル宣言+(draw=2): 3 - 1 + 2 = 4 <= 5 不爆牌 -> 直接打 L2a
        self.assertEqual(
            act._decide(None, [_card("衝動+", 10), _card("アイドル宣言+", 170)])["key"],
            "アイドル宣言+",
        )

        # 5 张满手 + rem=2 + L2a 仅有爆牌 draw(2) + L2b 有不抽牌 衝動+ -> 先打 L2b 騰 1 格
        act._hud_snapshot = {"remaining_turns": 8, "hand_card_count": 5, "remaining_card_uses": 2}
        self.assertEqual(
            act._decide(None, [_card("衝動+", 10), _card("アイドル宣言+", 170)])["key"],
            "衝動+",
        )

        # 5 张满手 + rem=2 + L2a 同时有不爆牌 夢はまだ続く+(draw=0) 与爆牌 アイドル宣言+(draw=2) -> L2a 内不爆牌优先
        self.assertEqual(
            act._decide(None, [_card("衝動+", 10), _card("アイドル宣言+", 170), _card("夢はまだ続く+", 330)])["key"],
            "夢はまだ続く+",
        )

        # 5 张满手 + rem=1 + 爆牌 L2a + L2b -> 保回合优先仍打 L2a
        act._hud_snapshot = {"remaining_turns": 8, "hand_card_count": 5, "remaining_card_uses": 1}
        self.assertEqual(
            act._decide(None, [_card("衝動+", 10), _card("アイドル宣言+", 170)])["key"],
            "アイドル宣言+",
        )

        # 关闭 prioritize_safe_extra_play=False 后，可循环 #479 不再走 L2a 压过 L2b 衝動+
        act._apply_strategy_v2_battle(
            {
                "early_deck_compression": {
                    "enabled": True,
                    "min_remaining_turns": 4,
                    "priority": 11.5,
                    "prioritize_safe_extra_play": False,
                }
            }
        )
        act._hud_snapshot = {"remaining_turns": 8, "hand_card_count": 3, "remaining_card_uses": 2}
        self.assertEqual(
            act._decide(None, [_card("衝動+", 10), _card("夢はまだ続く+", 170)])["key"],
            "衝動+",
        )

    def test_l2a_and_l2b_reject_timing_sensitive_traps_and_hazard_customs(self):
        act = _make_action(
            profession="集中",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 11.5},
            turn=8,
        )
        act.priority_index = {"精神統一+": 12}
        act.unknown_priority = 13
        sem = cs.load_card_semantics()

        # 时机敏感 / 副作用 / 弹窗 / 塞牌陷阱卡绝不进 L2a/L2b 压过 精神統一+(12)
        for cid in (833, 910, 941, 730, 247, 830, 875, 831, 171, 469, 844, 313, 213, 489, 535, 523, 631, 826):
            cname = sem.card_name(cid)
            with self.subTest(trap_cid=cid, name=cname):
                self.assertEqual(
                    act._decide(None, [_card("精神統一+", 10), _card(cname, 170, card_id=cid)])["key"],
                    "精神統一+",
                )

        # #317[38] (goodConditionTurns*3) 与 #171[33] (extra_turn) 均保持拦截
        self.assertEqual(
            act._decide(
                None,
                [_card("精神統一+", 10), _card(sem.card_name(317), 170, card_id=317, customized=True, custom_option_ids=[38])],
            )["key"],
            "精神統一+",
        )
        self.assertEqual(
            act._decide(
                None,
                [_card("精神統一+", 10), _card(sem.card_name(171), 170, card_id=171, customized=True, custom_option_ids=[33])],
            )["key"],
            "精神統一+",
        )

        # 高危定制歧义 {42, 43, 93, 94}：#557/#547/#553/#555/#880/#405/#407/#219 未确证均拦截
        with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
            for cid in (557, 547, 553, 555, 880, 405, 407, 219):
                cname = sem.card_name(cid)
                with self.subTest(hazard_cid=cid, name=cname):
                    self.assertEqual(
                        act._decide(
                            None,
                            [_card("精神統一+", 10), _card(cname, 170, card_id=cid, customized=True, custom_count=1)],
                        )["key"],
                        "精神統一+",
                    )

        # upgraded=None 保守交集：#840 弱気じゃいられない！(未强化 cost-=8 risky) 必须拦下
        self.assertEqual(
            act._decide(
                None,
                [_card("精神統一+", 10), _card(sem.card_name(840), 170, card_id=840, upgraded=None)],
            )["key"],
            "精神統一+",
        )

    def test_l4_unconfigured_ranking_double_legend_u4_guard_and_cross_card_upgraded(self):
        act = _make_action(profession="集中", turn=8)
        act.priority_index = {}
        act.unconfigured_card_preference = {"mode": "none", "prefer_upgraded": False}

        # 1) B1 T8 / B2 T11：SR 衝動+ 稳定战胜 N リアクションの基本+（无视 YOLO 置信度波动）
        self.assertEqual(
            act._decide(
                None,
                [_card("リアクションの基本+", 10, conf=0.99), _card("衝動+", 170, conf=0.60)],
            )["key"],
            "衝動+",
        )

        # 2) L4 双发窗 L 卡避让（未配置池）
        act._double_effect_pending_count = 1
        self.assertEqual(
            act._decide(
                None,
                [_card("最高傑作", 10, conf=0.99), _card("衝動+", 170, conf=0.60)],
            )["key"],
            "衝動+",
        )
        act._double_effect_pending_count = 0

        # 3) U4 资源清零卡（#153/#619/#787）守卫：非末回合拦截；末回合 rem_uses=2 且有他牌拦截；末回合 rem_uses=1 解禁
        for wipe_name in ("届いて！+", "世界一の勇気+", "グランドフィナーレ"):
            with self.subTest(wipe_name=wipe_name):
                act._last_turn_count = 4
                act._hud_snapshot = {"remaining_turns": 4, "remaining_card_uses": 1}
                self.assertEqual(
                    act._decide(None, [_card(wipe_name, 10, conf=0.99), _card("アピールの基本+", 170, conf=0.60)])["key"],
                    "アピールの基本+",
                )
                act._last_turn_count = 1
                act._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 2}
                self.assertEqual(
                    act._decide(None, [_card(wipe_name, 10, conf=0.99), _card("アピールの基本+", 170, conf=0.60)])["key"],
                    "アピールの基本+",
                )
                act._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 1}
                self.assertEqual(
                    act._decide(None, [_card(wipe_name, 10, conf=0.60), _card("アピールの基本+", 170, conf=0.99)])["key"],
                    wipe_name,
                )
                # 无其他 U1–U3 可打牌（仅余 眠気）即使 rem_uses=2 也解禁
                act._hud_snapshot = {"remaining_turns": 1, "remaining_card_uses": 2}
                self.assertEqual(
                    act._decide(None, [_card(wipe_name, 10, conf=0.60), _card("眠気", 170, conf=0.99)])["key"],
                    wipe_name,
                )

        # 4) 跨卡比较仅加权 upgraded is True（None 与 False 平权）；同名副本仍保 True > None > False
        act._last_turn_count = 5
        act._hud_snapshot = None
        act.unconfigured_card_preference = {"mode": "none", "prefer_upgraded": True}
        self.assertEqual(
            act._decide(
                None,
                [
                    _card("アピールの基本+", 10, conf=0.70, upgraded=None),
                    _card("ステージングの基本+", 170, conf=0.95, upgraded=False),
                ],
            )["key"],
            "ステージングの基本+",
        )
        copy_none = _card("アピールの基本+", 10, conf=0.95, upgraded=None)
        copy_false = _card("アピールの基本+", 170, conf=0.99, upgraded=False)
        copy_true = _card("アピールの基本+", 330, conf=0.60, upgraded=True)
        self.assertEqual(act._pick_best_same_key_copy([copy_none, copy_false])["box"], copy_none["box"])
        self.assertEqual(act._pick_best_same_key_copy([copy_none, copy_false, copy_true])["box"], copy_true["box"])

    def test_six_professions_l0_stance_and_unified_pipeline_parity(self):
        # 1) 全力：L0 显式手牌规则（本領発揮+/アイドルになります+）与统一 L2 共享同一流水线，且全力态切指针受罚
        fp = _make_action(
            profession="全力",
            early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 10.5},
            turn=8,
        )
        fp.priority_index = {"本領発揮+": 0, "アイドルになります+": 1, "精神統一+": 12}
        fp.unknown_priority = 13
        # 同手含 羽ばたけ！+ 与 わたしは、風！+ -> L0 禁用 本領発揮+，选中 アイドルになります+
        hand_fp_l0 = [
            _card("本領発揮+", 10),
            _card("アイドルになります+", 130),
            _card("羽ばたけ！+", 250),
            _card("わたしは、風！+", 370),
        ]
        self.assertEqual(fp._decide_full_power(hand_fp_l0)["key"], "アイドルになります+")
        self.assertEqual(fp._decide_legacy(None, hand_fp_l0)["key"], "アイドルになります+")
        # 仅含 精神統一+(12) 与未配置 衝動+ -> 统一 L2b 压过 精神統一+（全力与非全力无双路径漂移）
        self.assertEqual(fp._decide_full_power([_card("精神統一+", 10), _card("衝動+", 170)])["key"], "衝動+")
        self.assertEqual(fp._decide_legacy(None, [_card("精神統一+", 10), _card("衝動+", 170)])["key"], "衝動+")

        # 2) 全力态下 L4 惩罚切指针卡（自己管理の基本+ 为切温存），普通卡优先
        fp_l4 = _make_action(profession="全力", turn=5)
        fp_l4.priority_index = {}
        fp_l4._active_pointer_state = "全力"
        self.assertEqual(
            fp_l4._decide(None, [_card("自己管理の基本+", 10, conf=0.99), _card("アピールの基本+", 170, conf=0.60)])["key"],
            "アピールの基本+",
        )

        # 3) 強気：非強気态下纯切 strong 的 SR 卡在 L4 不受时机敏感惩罚，可正常压过 N 基本卡
        sem = cs.load_card_semantics()
        pure_strong_sr = next(
            c["name"]
            for c in sem._cards.values()
            if c.get("rarity") in ("SR", "SSR")
            and c["traits"].get("stance_change") == "strong"
            and not c["traits"].get("double_next_card")
            and not c["traits"].get("extra_turn")
            and not c["traits"].get("retain_hold")
            and not c["traits"].get("resource_buff_cost")
            and not c["traits"].get("adds_deck_cards")
            and not c["traits"].get("consumes_all_resource")
        )
        str_act = _make_action(profession="強気", turn=6)
        str_act.priority_index = {}
        str_act._active_pointer_state = "温存"
        self.assertEqual(
            str_act._decide(None, [_card("アピールの基本+", 10, conf=0.99), _card(pure_strong_sr, 170, conf=0.60)])["key"],
            pure_strong_sr,
        )

        # 4) 好调 / 好印象 / 元気：统一 L1 -> L2 -> L3 -> L4 行为完全一致
        for prof in ("好调", "好印象", "元気"):
            with self.subTest(profession=prof):
                p_act = _make_action(
                    profession=prof,
                    early_deck_compression={"enabled": True, "min_remaining_turns": 4, "priority": 11.5},
                    turn=8,
                )
                p_act.priority_index = {"脚光+": 1, "精神統一+": 12}
                p_act.unknown_priority = 13
                self.assertEqual(p_act._decide(None, [_card("脚光+", 10), _card("衝動+", 170)])["key"], "脚光+")
                self.assertEqual(p_act._decide(None, [_card("精神統一+", 10), _card("衝動+", 170)])["key"], "衝動+")
                p_act._last_turn_count = 3
                self.assertEqual(p_act._decide(None, [_card("精神統一+", 10), _card("衝動+", 170)])["key"], "精神統一+")


class BattleDrinkV2UpgradesTest(unittest.TestCase):
    def test_max_uses_per_turn_for_timing_and_hud_rules_resets_on_new_turn(self):
        cat = strategy_v2.load_catalog()
        senburi_id = next(did for did, name in cat.drink_id_to_name.items() if name == "センブリソーダ")

        # 1) 定时规则 max_uses_per_turn=1：同回合 2 瓶 センブリソーダ 仅喝 1 瓶，绝不连喝 2 瓶；下回合清零可再喝
        act = _make_action(turn=6)
        act._drink_catalog_by_key = {COMMON._hif_drink_name_key("センブリソーダ"): "センブリソーダ"}
        act._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [senburi_id],
                "battle_rules": [
                    {
                        "id": "r_senburi_t6",
                        "drink_id": senburi_id,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "max_uses_per_turn": 1,
                    },
                    {
                        "id": "r_senburi_t5",
                        "drink_id": senburi_id,
                        "trigger": "remaining_turn",
                        "turn": 5,
                        "max_uses_per_turn": 1,
                    },
                ],
            },
            cat.drink_id_to_name,
            cat.card_id_to_name,
        )
        bottles = ["センブリソーダ", "センブリソーダ"]
        act._wait_for_drink_list_stable = lambda *_a, **_k: True
        act._wait_for_battle_drink_return = lambda _c: True
        act._open_drink_detail = lambda *_a: True
        act._read_battle_drink_identity = lambda _c: (bottles[0], bottles[0])
        act._use_drink = lambda _c, **_k: (bottles.pop(0), True)[1]
        act._battle_drink_boxes = lambda _c, *_a: [[27 + i * 84, 1165, 70, 70] for i in range(len(bottles))]
        act._drink_prescreen_image = lambda _c: None
        ctx = NS(tasker=NS(stopping=False))

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act._process_battle_drink_timing(ctx, 6))
        self.assertEqual(act._drink_used_counts.get("センブリソーダ", 0), 1)
        self.assertEqual(len(bottles), 1)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act._process_battle_drink_timing(ctx, 5))
        self.assertEqual(act._drink_used_counts.get("センブリソーダ", 0), 2)
        self.assertEqual(len(bottles), 0)
        # 1 -> 0 后自动置空栏跳过标记
        self.assertTrue(act._drinks_unavailable)

        # 2) 未设 max_uses_per_turn 的规则绝不隐式限流（零黑箱：2 瓶照常全喝）
        act_uncapped = _make_action(turn=6)
        act_uncapped._drink_catalog_by_key = {COMMON._hif_drink_name_key("センブリソーダ"): "センブリソーダ"}
        act_uncapped._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [senburi_id],
                "battle_rules": [
                    {"id": "r_uncapped", "drink_id": senburi_id, "trigger": "remaining_turn", "turn": 6},
                ],
            },
            cat.drink_id_to_name,
            cat.card_id_to_name,
        )
        bottles2 = ["センブリソーダ", "センブリソーダ"]
        act_uncapped._wait_for_drink_list_stable = lambda *_a, **_k: True
        act_uncapped._wait_for_battle_drink_return = lambda _c: True
        act_uncapped._open_drink_detail = lambda *_a: True
        act_uncapped._read_battle_drink_identity = lambda _c: (bottles2[0], bottles2[0])
        act_uncapped._use_drink = lambda _c, **_k: (bottles2.pop(0), True)[1]
        act_uncapped._battle_drink_boxes = lambda _c, *_a: [[27 + i * 84, 1165, 70, 70] for i in range(len(bottles2))]
        act_uncapped._drink_prescreen_image = lambda _c: None
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_uncapped._process_battle_drink_timing(ctx, 6))
        self.assertEqual(act_uncapped._drink_used_counts.get("センブリソーダ", 0), 2)
        self.assertTrue(act_uncapped._drinks_unavailable)

        # 3) HUD 条件规则 max_uses_per_turn=2：同回合可触发 2 次、第 3 次拦截，下回合清零重放行
        act_hud = _make_action(turn=6)
        act_hud._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [senburi_id],
                "battle_rules": [
                    {
                        "id": "r_hud_2",
                        "drink_id": senburi_id,
                        "trigger": "hud_condition",
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                        "max_uses_per_turn": 2,
                    }
                ],
            },
            cat.drink_id_to_name,
            cat.card_id_to_name,
        )
        drunk = []
        act_hud._consume_battle_drinks = lambda _c, names, *_a, **_k: (drunk.append(list(names)) or True)
        self.assertTrue(act_hud._process_hud_drink_rules(ctx, {"remaining_turns": 6}))
        self.assertTrue(act_hud._process_hud_drink_rules(ctx, {"remaining_turns": 6}))
        self.assertFalse(act_hud._process_hud_drink_rules(ctx, {"remaining_turns": 6}))
        self.assertEqual(len(drunk), 2)
        # 回合切换至 5：计数清零重新放行
        self.assertTrue(act_hud._process_hud_drink_rules(ctx, {"remaining_turns": 5}))
        self.assertEqual(len(drunk), 3)

    def test_dynamic_drink_pre_delay_shortens_to_0_6s_only_when_hand_settled_this_turn(self):
        act = _make_action(turn=6)
        act._drink_prescreen_image = lambda _c: None
        act._wait_for_drink_list_stable = lambda *_a, **_k: True
        act._battle_drink_boxes = lambda _c, *_a: []
        ctx = NS(tasker=NS(stopping=False))

        waits: list[float] = []
        act._wait_running = lambda _c, sec, **_k: (waits.append(sec) or True)

        # 未完成手牌稳态等待 -> 保守等待 3.0s
        act._hand_settled_for_drink_turn = None
        act._consume_battle_drinks(ctx, ["初星黒酢"], "unsettled")
        self.assertEqual(waits[-1], 3.0)

        # 本回合已完成手牌稳态等待 -> 动态缩短至 0.6s
        act._hand_settled_for_drink_turn = (0, 6)
        act._consume_battle_drinks(ctx, ["初星黒酢"], "settled")
        self.assertEqual(waits[-1], 0.6)

        # 回合推进至 5 后旧稳态失效 -> 恢复保守 3.0s
        act._last_turn_count = 5
        act._consume_battle_drinks(ctx, ["初星黒酢"], "next_turn")
        self.assertEqual(waits[-1], 3.0)

    def test_hud_drink_rules_reset_empty_bar_flag_on_battle_change_and_fail_closed_on_config_error(self):
        cat = strategy_v2.load_catalog()
        senburi_id = next(did for did, name in cat.drink_id_to_name.items() if name == "センブリソーダ")
        act = _make_action(turn=6)
        act.hif_battle_number = 1
        act._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [senburi_id],
                "battle_rules": [
                    {
                        "id": "r_hud_cross_battle",
                        "drink_id": senburi_id,
                        "trigger": "hud_condition",
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                    }
                ],
            },
            cat.drink_id_to_name,
            cat.card_id_to_name,
        )
        ctx = NS(tasker=NS(stopping=False))
        consumed_battles = []
        act._consume_battle_drinks = lambda _c, names, *_a, **_k: (consumed_battles.append(act.hif_battle_number) or True)

        # 本战 1 饮料栏 1 -> 0 清空后，同场跳过
        act._drinks_unavailable = True
        act._drinks_empty_battle_number = 1
        self.assertFalse(act._process_hud_drink_rules(ctx, {"remaining_turns": 6}))
        self.assertEqual(consumed_battles, [])

        # 同实例切换至本战 2：_process_hud_drink_rules 须与 _consume_battle_drinks 对称自动解除空栏标记
        act.hif_battle_number = 2
        self.assertTrue(act._process_hud_drink_rules(ctx, {"remaining_turns": 6}))
        self.assertFalse(act._drinks_unavailable)
        self.assertIsNone(act._drinks_empty_battle_number)
        self.assertEqual(consumed_battles, [2])

        # 配置损坏置位（_drinks_empty_battle_number is None）：即使切换场次也保持 Fail-Closed
        act._drinks_unavailable = True
        act._drinks_empty_battle_number = None
        act.hif_battle_number = 1
        self.assertFalse(act._process_hud_drink_rules(ctx, {"remaining_turns": 5}))
        act.hif_battle_number = 2
        self.assertFalse(act._process_hud_drink_rules(ctx, {"remaining_turns": 4}))
        self.assertTrue(act._drinks_unavailable)
        self.assertEqual(consumed_battles, [2])

    def test_hazard_card_219_extra_play_icon_blocked_in_both_live_and_local_fallback(self):
        sem = cs.load_card_semantics()
        cname_219 = sem.card_name(219)
        act = _make_action(profession="集中", turn=6)

        def _assert_219_matrix():
            with patch.object(COMMON, "get_task_custom_registry", return_value={}, create=True):
                # (upgraded=True/None, customized=True/None) + extra_play_icon=True 全 4 种未确证组合必须拦截
                for upg in (True, None):
                    for cust in (True, None):
                        card_obj = _card(
                            cname_219,
                            10,
                            upgraded=upg,
                            customized=cust,
                            extra_play_icon=True,
                            card_id=219,
                        )
                        self.assertFalse(
                            act._is_safe_extra_play_card(card_obj),
                            f"#219 ({upg=}, {cust=}, extra_play_icon=True) 必须拦截",
                        )
                # custom_count=2 仅确证 [38]：第 2 项可能是高危 #94，必须拦截
                self.assertFalse(
                    act._is_safe_extra_play_card(
                        _card(
                            cname_219,
                            10,
                            upgraded=True,
                            customized=None,
                            custom_count=2,
                            custom_option_ids=[38],
                            extra_play_icon=True,
                            card_id=219,
                        )
                    )
                )
                # custom_count=1 且唯一项确证 [38]：安全放行
                self.assertTrue(
                    act._is_safe_extra_play_card(
                        _card(
                            cname_219,
                            10,
                            upgraded=True,
                            customized=None,
                            custom_count=1,
                            custom_option_ids=[38],
                            extra_play_icon=True,
                            card_id=219,
                        )
                    )
                )

        # 1) 当前运行环境（含或不含 card_semantics v2）
        _assert_219_matrix()

        # 2) 强制走 battle_decision 本地兜底（模拟 card_semantics 尚未包含 v2 新函数）
        class _LegacySemProxy:
            def __init__(self, inner):
                self._inner = inner

            def get_card(self, cid):
                return self._inner.get_card(cid)

            def get_customization(self, oid):
                return self._inner.get_customization(oid)

            def resolve_effective_traits(self, *args, **kwargs):
                return self._inner.resolve_effective_traits(*args, **kwargs)

        with patch.object(act, "_get_card_semantics", return_value=_LegacySemProxy(sem)), \
                patch.object(act, "_card_semantics_module", return_value=None):
            _assert_219_matrix()


class BattleDecisionV2ZeroMaaImportTest(unittest.TestCase):
    def test_unified_l0_to_l5_pipeline_runs_without_maa(self):
        class _BlockMaa:
            def find_spec(self, name, path=None, target=None):
                if name == "maa" or name.startswith("maa."):
                    raise ImportError(f"maa blocked: {name}")
                return None

        utils = types.ModuleType("utils")
        utils.logger = NS(**{lvl: lambda *_a, **_k: None for lvl in ("debug", "info", "warning", "error")})
        pkg_name = "hif_v2_no_maa"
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
                self.early_deck_compression = {
                    "enabled": True,
                    "min_remaining_turns": 4,
                    "scope": "unconfigured_only",
                    "priority": 11.5,
                }
                self._last_turn_count = 8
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
                self.priority_index = {"精神統一+": 12}
                self.unknown_priority = 13

        probe = Probe()
        self.assertEqual(probe._decide(None, [_card("精神統一+", 10), _card("衝動+", 170)])["key"], "衝動+")
        probe._double_effect_pending_count = 1
        self.assertEqual(probe._decide(None, [_card("精神統一+", 10), _card("衝動+", 170)])["key"], "精神統一+")


if __name__ == "__main__":
    unittest.main()
