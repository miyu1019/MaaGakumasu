"""低帧率安全 P0/P1 修复回归：纯蓝舞台光额外回合、眠気障碍卡沉底、末回合解锁编排与日志去歧义。"""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from extensions.hif import battle_vision as bv
from extensions.hif.followups import Followups
from test_hif_followups import rule
from test_hif_behavior import COMMON, ROOT, PRODUCE, hif_patch, default_v1_cards_config
from test_hif_decision_standalone import DecisionStandaloneTest


def _card(key, idx=0, *, conf=0.9, upgraded=None):
    return {
        "key": key,
        "box": [100 + idx * 190, 884, 180, 240],
        "conf": conf,
        "score": 1.0,
        "upgraded": upgraded,
    }


class P01ExtraTurnBlueStageLightTests(unittest.TestCase):
    def test_pure_blue_stage_light_returns_absent_and_confirms_zero_extra_turns(self):
        # 复现 [103, 126, 46, 28] 被纯蓝舞台光覆盖（white_count=0, blue_ink≈1132）
        frame = np.zeros((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.uint8)
        frame[126 : 126 + 28, 103 : 103 + 46] = (238, 168, 45)
        self.assertEqual(bv.extra_turn_badge_state(frame), "absent")
        self.assertEqual(bv.extra_turn_badge(frame, lambda *_: self.fail("absent不应调用OCR")), 0)

        # 接入 _read_turn_count：纯蓝舞台光下必须确认无额外回合，不再误锁 no_extra_turn_keys
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.no_extra_turn_keys = {"脚光+"}
        ctx = SimpleNamespace(
            run_recognition=lambda *_a, **_kw: SimpleNamespace(
                hit=True,
                filtered_results=[SimpleNamespace(text="3", box=[34, 68, 56, 44])],
            )
        )
        self.assertEqual(action._read_turn_count(ctx, frame), 3)
        self.assertTrue(action._extra_turn_read_confirmed)
        self.assertEqual(action._pending_extra_turns, 0)
        self.assertTrue(action._allowed_by_use_conditions("脚光+"))

    def test_white_and_mixed_glare_still_return_none_and_pill_stays_present(self):
        px, py, pw, ph = bv.EXTRA_TURN_PIXEL_ROI

        def paint_white(img: np.ndarray, count: int) -> None:
            full_rows, rem = divmod(count, pw)
            if full_rows:
                img[py : py + full_rows, px : px + pw] = 250
            if rem:
                img[py + full_rows, px : px + rem] = 250

        # 1) 纯白眩光（white_count > 199, ink=0）-> None
        white_glare = np.zeros((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.uint8)
        paint_white(white_glare, bv.EXTRA_TURN_ABSENT_WHITE_MAX + 1)
        self.assertIsNone(bv.extra_turn_badge_state(white_glare))

        # 2) 白蓝混合眩光（white_count=300 介于 200~499，大量蓝墨）-> None
        mixed_glare = np.zeros((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.uint8)
        mixed_glare[py : py + ph, px : px + pw] = (238, 168, 45)
        paint_white(mixed_glare, 300)
        self.assertIsNone(bv.extra_turn_badge_state(mixed_glare))

        # 3) 合法白底蓝字胶囊（含四内边白带）-> present
        pill = np.zeros((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.uint8)
        rx, ry, rw, rh = bv.EXTRA_TURN_ROI
        pill[ry : ry + rh, rx : rx + rw] = 250
        pill[ry + 10 : ry + 24, rx + 18 : rx + 36] = (238, 168, 45)
        self.assertEqual(bv.extra_turn_badge_state(pill), "present")
        self.assertEqual(bv.extra_turn_badge(pill, lambda *_: "+2"), 2)


class P03TroubleCardBottomSinkTests(unittest.TestCase):
    def test_load_config_merges_trouble_type_from_priority_catalog_in_v2_and_v1(self):
        # v2 路径（默认 strategy_v2）
        action_v2 = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action_v2._load_config("集中")
        self.assertEqual(action_v2._hif_card_types.get("眠気"), "trouble")
        self.assertEqual(action_v2._hif_card_types.get("思考の基本"), "mental")

        # v1 路径（显式重定向旧 cards_priority.json 绕过 strategy_v2）
        config = default_v1_cards_config()
        with tempfile.TemporaryDirectory(dir=ROOT / "temp") as directory:
            path = pathlib.Path(directory) / "cards_priority.json"
            path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            with hif_patch("CARDS_PRIORITY_CONFIG_PATH", str(path)):
                action_v1 = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action_v1._load_config("全力")
        self.assertEqual(action_v1._hif_card_types.get("眠気"), "trouble")
        self.assertIn("active", action_v1._hif_card_types.values())

    def test_unconfigured_trouble_sinks_below_low_configured_unconfigured_and_unknown_cards(self):
        for profession in ("集中", "全力"):
            with self.subTest(profession=profession):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._load_config(profession)
                action.priority_index = {"低位卡+": 17}
                action.unknown_priority = 8 if profession == "全力" else 11
                action.conditional_priority_rules = {}
                action.use_conditions = {}
                action._followups = Followups({})
                action._last_turn_count = 5
                action.unconfigured_card_preference = {"mode": "mental", "prefer_upgraded": True}

                sleepy = _card("眠気", 0, conf=0.99, upgraded=None)

                # 1) 压不过第 17 位已配置低位卡（即便 unknown_priority=8 < 17）
                low_cfg = _card("低位卡+", 1, conf=0.50, upgraded=False)
                self.assertEqual(action._decide(None, [sleepy, low_cfg])["key"], "低位卡+")

                # 2) 压不过未配置真实未强化卡（即便 眠気 upgraded=None(rank=1) 且实卡 upgraded=False(rank=2) 且卡种不符偏好）
                real_active = _card("アピールの基本+", 1, conf=0.50, upgraded=False)
                self.assertEqual(action._hif_card_types.get("アピールの基本"), "active")
                self.assertEqual(action._decide(None, [sleepy, real_active])["key"], "アピールの基本+")

                # 3) 压不过未配置 mental 未强化卡
                real_mental = _card("思考の基本+", 1, conf=0.50, upgraded=False)
                self.assertEqual(action._decide(None, [sleepy, real_mental])["key"], "思考の基本+")

                # 4) 压不过暂未识别卡（key=None）
                unknown_card = _card(None, 1, conf=0.50, upgraded=None)
                self.assertIsNone(action._decide(None, [sleepy, unknown_card])["key"])

                # 5) 即使 _full_power_priority 被外部打平，_prefer_unconfigured_card 仍把 trouble 沉底
                with patch.object(action, "_full_power_priority", return_value=(11, 11, "未设置")):
                    picked = action._prefer_unconfigured_card(real_active, [sleepy, real_active], 5)
                self.assertEqual(picked["key"], "アピールの基本+")

    def test_all_trouble_hand_plays_trouble_and_explicit_priority_is_respected(self):
        for profession in ("集中", "全力"):
            with self.subTest(profession=profession):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._load_config(profession)
                action.priority_index = {"受限卡+": 0, "低位卡+": 17}
                action.conditional_priority_rules = {}
                action.use_conditions = {"受限卡+": [{"remaining_turns_lte": 1}]}
                action._followups = Followups({})
                action._last_turn_count = 5

                # 1) 整手仅有 眠気 -> 允许打出最高置信度的一张
                s_low = _card("眠気", 0, conf=0.70, upgraded=None)
                s_high = _card("眠気", 1, conf=0.95, upgraded=None)
                dec = action._decide(None, [s_low, s_high])
                self.assertEqual((dec["type"], dec["key"], dec["box"]), ("play", "眠気", s_high["box"]))

                # 2) 真实卡因使用条件不可用、剩余可用卡全是 眠気 -> 允许打出 眠気
                blocked_real = _card("受限卡+", 0, conf=0.99, upgraded=True)
                dec_blocked = action._decide(None, [blocked_real, s_high])
                self.assertEqual((dec_blocked["type"], dec_blocked["key"]), ("play", "眠気"))

                # 3) 用户显式把 眠気 配进 priority_index -> 严格尊重用户配置
                action.priority_index["眠気"] = 2
                low_cfg = _card("低位卡+", 2, conf=0.99, upgraded=True)
                dec_explicit = action._decide(None, [low_cfg, s_low])
                self.assertEqual((dec_explicit["type"], dec_explicit["key"]), ("play", "眠気"))


class P04FinalTurnFollowupUnlockTests(unittest.TestCase):
    def _make_action(self, rules, *, profession="集中"):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = profession
        action.priority_index = {"国民的アイドル+": 0, "脚光+": 1, "存在感+": 2, "B": 1, "D": 3}
        action.conditional_priority_rules = {}
        action.use_conditions = {}
        action.no_extra_turn_keys = set()
        action._sequences = rules
        action._followups = Followups({k: v for k, v in rules.items() if v["targets"]})
        action._consume_sequence_drinks = lambda *_a, **_k: False
        return action

    def _confirm_final_turn(self, action):
        action._last_turn_count = 1
        action._extra_turn_read_confirmed = True
        action._pending_extra_turns = 0
        action._extra_rollover_reserve = None
        action._extra_rollover_seen = None

    def test_confirmed_final_turn_unlocks_wait_turns_and_reserve_first(self):
        rules = {"国民的アイドル+": rule(("脚光+",), wait_turns=3, target_policy="reserve_first")}

        # 1) 激活组合等待中，末回合无额外回合且手牌无 脚光+ -> 不执行 wait_turns skip，解除衔接并打 存在感+
        action = self._make_action(rules)
        self._confirm_final_turn(action)
        action._followups.committed("国民的アイドル+", "start")
        dec = action._decide(None, [_card("存在感+", 0)])
        self.assertEqual((dec["type"], dec["key"]), ("play", "存在感+"))
        self.assertIsNone(action._followups.active)

        # 2) 激活组合等待中，末回合手牌已有目标卡 脚光+ -> 仍优先衔接打出 脚光+
        action_hit = self._make_action(rules)
        self._confirm_final_turn(action_hit)
        action_hit._followups.committed("国民的アイドル+", "start")
        dec_hit = action_hit._decide(None, [_card("脚光+", 0), _card("存在感+", 1)])
        self.assertEqual((dec_hit["type"], dec_hit["key"], dec_hit.get("followup_role")), ("play", "脚光+", "target"))

        # 3) 激活组合等待中，末回合存在等待饮料（如 初星黒酢）-> 先尝试喝饮料抽目标，喝不到才解除并出牌
        action_drink = self._make_action({"国民的アイドル+": rule(("脚光+",), wait_turns=3, waiting=("初星黒酢",))})
        self._confirm_final_turn(action_drink)
        action_drink._followups.committed("国民的アイドル+", "start")
        action_drink._consume_sequence_drinks = lambda *_a, **_k: True
        self.assertEqual(action_drink._decide(None, [_card("存在感+", 0)])["type"], "retry")
        action_drink._consume_sequence_drinks = lambda *_a, **_k: False
        dec_after = action_drink._decide(None, [_card("存在感+", 0)])
        self.assertEqual((dec_after["type"], dec_after["key"]), ("play", "存在感+"))

        # 4) 未触发起始卡时，末回合无额外回合 -> reserve_first 不再锁死 脚光+ 与暂未识别卡(None)
        action_res = self._make_action(rules)
        self._confirm_final_turn(action_res)
        self.assertEqual(action_res._decide(None, [_card("脚光+", 0)])["key"], "脚光+")
        self.assertEqual(action_res._decide(None, [_card(None, 0)])["type"], "play")

        # 5) combo_only 在确认末回合（无额外回合）同样解锁，避免末回合强行空过；非末回合或有额外回合仍锁定
        action_only = self._make_action({"国民的アイドル+": rule(("脚光+",), wait_turns=3, target_policy="combo_only")})
        action_only._last_turn_count = 2
        action_only._extra_turn_read_confirmed = True
        action_only._pending_extra_turns = 0
        self.assertEqual(action_only._decide(None, [_card("脚光+", 0)])["type"], "skip")
        self._confirm_final_turn(action_only)
        dec_only = action_only._decide(None, [_card("脚光+", 0)])
        self.assertEqual((dec_only["type"], dec_only["key"]), ("play", "脚光+"))

    def test_regular_turns_and_unconfirmed_or_pending_extra_turns_keep_contract(self):
        rules = {"国民的アイドル+": rule(("脚光+",), wait_turns=3, target_policy="reserve_first")}
        cases = (
            ("turn_2_confirmed_clear", 2, True, 0, None, None),
            ("turn_6_confirmed_clear", 6, True, 0, None, None),
            ("turn_1_unconfirmed", 1, False, None, None, None),
            ("turn_1_pending_extra_1", 1, True, 1, None, None),
            ("turn_1_rollover_reserve", 1, True, 0, 2, None),
            ("turn_1_rollover_seen", 1, True, 0, None, 1),
        )
        for name, turn, confirmed, pending, reserve, seen in cases:
            with self.subTest(case=name):
                # 1) wait_turns 仍强制 skip
                action_wait = self._make_action(rules)
                action_wait._last_turn_count = turn
                action_wait._extra_turn_read_confirmed = confirmed
                action_wait._pending_extra_turns = pending
                action_wait._extra_rollover_reserve = reserve
                action_wait._extra_rollover_seen = seen
                action_wait._followups.committed("国民的アイドル+", "start")
                self.assertEqual(action_wait._decide(None, [_card("存在感+", 0)])["type"], "skip")
                self.assertEqual(action_wait._followups.active, "国民的アイドル+")

                # 2) reserve_first 仍锁留 脚光+
                action_lock = self._make_action(rules)
                action_lock._last_turn_count = turn
                action_lock._extra_turn_read_confirmed = confirmed
                action_lock._pending_extra_turns = pending
                action_lock._extra_rollover_reserve = reserve
                action_lock._extra_rollover_seen = seen
                self.assertEqual(action_lock._decide(None, [_card("脚光+", 0)])["type"], "skip")

    def test_standalone_decision_mixin_handles_final_turn_without_maa(self):
        decision_mod = DecisionStandaloneTest().load()

        class Probe(decision_mod.BattleDecisionMixin):
            _last_turn_count = 1
            _active_pointer_state = None
            _full_power_value = None
            _extra_turn_read_confirmed = True
            _pending_extra_turns = 0
            _hif_card_types = {"眠気": "trouble"}
            _paired_card = None
            _followup_skip_turn = None
            _followup_skip_deadline = None
            unconfigured_card_preference = {}
            no_extra_turn_keys = set()
            use_conditions = {}
            conditional_priority_rules = {}
            priority_index = {"脚光+": 1, "存在感+": 2}
            unknown_priority = 11
            profession = "集中"

            def _sequence_waiting_drinks(self, _ctx):
                return False

        probe = Probe()
        probe._followups = Followups({"国民的アイドル+": rule(("脚光+",), wait_turns=3, target_policy="reserve_first")})
        # reserve_first 末回合确认无额外回合时解除锁定
        self.assertEqual(probe._decide(None, [_card("脚光+", 0)])["key"], "脚光+")
        # wait_turns 末回合解除并打出存在感+，且眠気沉底不抢打
        probe._followups.committed("国民的アイドル+", "start")
        dec = probe._decide(None, [_card("眠気", 0, conf=0.99), _card("存在感+", 1, conf=0.5)])
        self.assertEqual((dec["type"], dec["key"]), ("play", "存在感+"))


class P2LogDisambiguationTests(unittest.TestCase):
    def test_unconfigured_and_decision_logs_format_upgraded_states_unambiguously(self):
        for profession in ("集中", "全力"):
            for upgraded, expected_name, expect_debug_tag in (
                (False, "思考の基本", "选择=思考の基本, 亚军=アピールの基本+, 强化=未强化"),
                (True, "思考の基本+", "选择=思考の基本+, 亚军=アピールの基本+, 强化=已强化"),
                (None, "思考の基本", "选择=思考の基本, 亚军=アピールの基本+, 强化=未知"),
            ):
                with self.subTest(profession=profession, upgraded=upgraded):
                    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                    action._load_config(profession)
                    action.priority_index = {}
                    action.conditional_priority_rules = {}
                    action.use_conditions = {}
                    action._followups = Followups({})
                    action._last_turn_count = 5
                    action.unconfigured_card_preference = {"mode": "mental", "prefer_upgraded": True}

                    # 单张未配置卡无竞争时省略「HIF未配置卡决策:」日志
                    single_infos, single_debugs = [], []
                    with hif_patch("logger", SimpleNamespace(info=single_infos.append, debug=single_debugs.append)):
                        dec_single = action._decide(None, [_card("思考の基本+", 0, conf=0.9, upgraded=upgraded)])
                    self.assertEqual(dec_single["key"], "思考の基本+")
                    self.assertEqual([m for m in single_infos if "HIF未配置卡决策:" in m], [])

                    # 多张未配置卡竞争时输出 1 行纯中文因果日志（无 True/False/None、无自相矛盾强化标记）
                    action._hif_log_reset()
                    info_logs, debug_logs = [], []
                    hand = [
                        _card("思考の基本+", 0, conf=0.9, upgraded=upgraded),
                        _card("アピールの基本+", 1, conf=0.8, upgraded=True),
                    ]
                    with hif_patch("logger", SimpleNamespace(info=info_logs.append, debug=debug_logs.append)):
                        dec = action._decide(None, hand)
                    self.assertEqual(dec["key"], "思考の基本+")

                    unconf_info = [m for m in info_logs if "HIF未配置卡决策:" in m]
                    unconf_debug = [m for m in debug_logs if "HIF未配置卡决策详情:" in m]
                    decide_info = [m for m in info_logs if "HIF出牌决策:" in m]
                    decide_debug = [m for m in debug_logs if "HIF出牌决策详情:" in m]
                    self.assertEqual(len(unconf_info), 1)
                    self.assertEqual(len(unconf_debug), 1)
                    self.assertEqual(len(decide_info), 1)
                    self.assertEqual(len(decide_debug), 1)

                    # 严禁出现 Python 布尔/None 或「思考の基本+, 强化=False/未强化」自相矛盾日志
                    for msg in info_logs:
                        self.assertNotIn("True", msg)
                        self.assertNotIn("False", msg)
                        self.assertNotIn("None", msg)
                        self.assertNotIn("强化=未知", msg)
                    self.assertFalse(any("思考の基本+, 强化=未强化" in m for m in debug_logs))
                    self.assertIn("剩余5回合(前期·优先精神卡)", unconf_info[0])
                    self.assertIn(f"选择「{expected_name}」(精神卡)", unconf_info[0])
                    self.assertIn("原因：按偏好优先精神卡，优先于「アピールの基本+」(行动卡)", unconf_info[0])
                    self.assertIn("策略=优先精神卡", unconf_debug[0])
                    self.assertIn("早中期优先出限1回卡=", unconf_debug[0])
                    self.assertNotIn("早中期压缩=", unconf_debug[0])
                    self.assertIn(expect_debug_tag, unconf_debug[0])
                    self.assertIn(f"拟出牌「{expected_name}」", decide_info[0])
                    self.assertIn(f"拟出牌={expected_name}(", decide_debug[0])
                    self.assertIn(
                        f"强化={'已强化' if upgraded is True else ('未强化' if upgraded is False else '未知')}",
                        decide_debug[0],
                    )
                    if upgraded is False:
                        self.assertNotIn("思考の基本+", decide_info[0])
                        self.assertNotIn("思考の基本+", unconf_info[0])

    def test_l2_override_decision_log_has_no_priority_contradiction_or_inf_tuples(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config("集中")
        action.priority_index = {"精神統一+": 12}
        action.unknown_priority = 99
        action.conditional_priority_rules = {}
        action.use_conditions = {}
        action._followups = Followups({})
        action._last_turn_count = 4
        action.early_deck_compression = {
            "enabled": True,
            "remaining_turns_gte": 4,
            "scope": "include_configured",
            "priority": 10,
            "prioritize_safe_extra_play": True,
            "exclude_card_ids": [],
        }

        info_logs, debug_logs = [], []
        hand = [_card("精神統一+", 0, upgraded=True), _card("衝動+", 1, upgraded=True), _card("眠気", 2)]
        with hif_patch("logger", SimpleNamespace(info=info_logs.append, debug=debug_logs.append)):
            dec = action._decide(None, hand)
        self.assertEqual(dec["key"], "衝動+")
        decide_info = [m for m in info_logs if m.startswith("HIF出牌决策:")]
        decide_debug = [m for m in debug_logs if m.startswith("HIF出牌决策详情:")]
        self.assertEqual(len(decide_info), 1)
        self.assertEqual(len(decide_debug), 1)
        self.assertIn("拟出牌「衝動+」", decide_info[0])
        self.assertIn("早中期优先出限1回卡", decide_info[0])
        self.assertNotIn("按优先级", decide_info[0])
        self.assertNotIn("inf", decide_info[0])
        self.assertNotIn("[(", decide_info[0])
        self.assertIn("依据=早中期优先出限1回卡", decide_debug[0])
        self.assertIn("优先级来源=未配置默认", decide_debug[0])

        # 安全再动前置同样显式标注来源
        action._hif_log_reset()
        action._last_turn_count = 8
        action._hud_snapshot = {"remaining_turns": 8, "hand_card_count": 3, "remaining_card_uses": 2}
        info_logs.clear()
        debug_logs.clear()
        with hif_patch("logger", SimpleNamespace(info=info_logs.append, debug=debug_logs.append)):
            dec2 = action._decide(None, [_card("精神統一+", 0), _card("衝動+", 1), _card("夢はまだ続く+", 2)])
        self.assertEqual(dec2["key"], "夢はまだ続く+")
        decide_info2 = [m for m in info_logs if m.startswith("HIF出牌决策:")]
        self.assertEqual(len(decide_info2), 1)
        self.assertIn("安全再动前置", decide_info2[0])
        self.assertNotIn("按优先级", decide_info2[0])

    def test_double_effect_pending_count_repeat_log_omits_none(self):
        rules = {"国民的アイドル+": rule(("脚光+",), wait_turns=3)}
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config("集中")
        action._sequences = rules
        action._followups = Followups(rules)
        action._followups.committed("国民的アイドル+", "start")
        action._last_turn_count = 6
        action._double_effect_pending_count = 1
        action._hud_snapshot = None
        action._sequence_waiting_drinks = lambda _ctx: False

        info_logs, debug_logs = [], []
        with hif_patch("logger", SimpleNamespace(info=info_logs.append, debug=debug_logs.append)):
            dec = action._decide(None, [_card("国民的アイドル+", 0)])
        self.assertEqual(dec["type"], "skip")
        repeat_info = [m for m in info_logs if "避免重复打出" in m]
        self.assertEqual(len(repeat_info), 1)
        self.assertIn("HIF出牌编排: 当前已有追加发动效果，避免重复打出「国民的アイドル+」", repeat_info[0])
        self.assertNotIn("None", repeat_info[0])
        self.assertTrue(any("pending=1" in m for m in debug_logs), debug_logs)

    def test_use_condition_log_omits_pointer_state_for_non_pointer_profession_and_uses_debug(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config("好印象")
        action._last_turn_count = 6
        action.use_conditions = {"アドリブ+": [{"remaining_turns_lte": 2}]}
        info_logs, debug_logs = [], []
        with hif_patch("logger", SimpleNamespace(info=info_logs.append, debug=debug_logs.append)):
            self.assertFalse(action._allowed_by_use_conditions("アドリブ+", _card("アドリブ+", 0)))
        self.assertEqual(info_logs, [])
        self.assertEqual(len(debug_logs), 1)
        self.assertIn("HIF卡牌使用限制:", debug_logs[0])
        self.assertNotIn("当前状态=未识别", debug_logs[0])

    def test_pull_source_drink_and_lock_logs_hide_internal_seq_id(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config("集中")
        captured_labels = []
        def _fake_consume(_ctx, _drinks, label, **_kw):
            captured_labels.append(label)
            action._last_move_target_found = True
            return True

        action._consume_battle_drinks = _fake_consume

        info_logs, debug_logs = [], []
        with hif_patch("logger", SimpleNamespace(info=info_logs.append, debug=debug_logs.append)):
            ok, found = action._consume_pull_source_drink(
                SimpleNamespace(tasker=SimpleNamespace(stopping=False)),
                None,
                "seq_kokuminteki_kyakkou",
                "国民的アイドル+",
                ["初星水"],
            )
        self.assertTrue((ok, found) == (True, True))
        self.assertEqual(captured_labels, ["HIF出牌编排「国民的アイドル+」缺起始卡用饮"])
        self.assertNotIn("seq_kokuminteki_kyakkou", captured_labels[0])
        self.assertTrue(any("seq=seq_kokuminteki_kyakkou" in m for m in debug_logs), debug_logs)

        action._pull_source_locked_card = {
            "card_name": "国民的アイドル+",
            "seq_id": "seq_kokuminteki_kyakkou",
            "armed_at": 100.0,
        }
        info_logs.clear()
        debug_logs.clear()
        with patch.object(PRODUCE._hif_recovery, "now", return_value=101.0), \
                hif_patch("logger", SimpleNamespace(info=info_logs.append, debug=debug_logs.append, warning=lambda *_: None)):
            dec = action._decide_pull_source_lock([_card("国民的アイドル+", 0, upgraded=True)])
        self.assertEqual((dec["type"], dec["key"]), ("play", "国民的アイドル+"))
        self.assertEqual(len(info_logs), 1)
        self.assertNotIn("seq=", info_logs[0])
        self.assertNotIn("seq_kokuminteki_kyakkou", info_logs[0])
        self.assertTrue(any("seq=seq_kokuminteki_kyakkou" in m for m in debug_logs), debug_logs)

    def test_wait_until_playable_timeout_logs_last_decision_reason_in_debug(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        action._hif_screencap = lambda _ctx: frame
        action._is_battle_end = lambda *_a, **_kw: False
        action._handle_move_cards = lambda *_a, **_kw: False
        action._wait_running = lambda *_a, **_kw: True
        fake_engine = SimpleNamespace(
            has_fast_probe_templates=lambda: True,
            fast_probe=lambda _img, _prev: SimpleNamespace(skip_visible=True, skip_score=0.95),
            probe_action_gates=lambda _img, _prev: SimpleNamespace(extra_play_banner=False, score_jumping=False),
            has_yolo_model=lambda: False,
        )
        fake_settle = SimpleNamespace(
            min_settle_ms=150.0,
            reset_settle=lambda **_kw: None,
            observe=lambda *_a, **_kw: SimpleNamespace(settled=False, reason="score_jumping_gate"),
        )
        action._get_battle_perception_engine = lambda: fake_engine
        action._get_battle_settle_controller = lambda: fake_settle
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        ticks = iter([0.0, 0.1, 0.2, 20.0])
        warnings, debug_logs = [], []
        with patch.object(PRODUCE._hif_recovery, "now", side_effect=lambda: next(ticks)), \
                hif_patch("logger", SimpleNamespace(warning=warnings.append, debug=debug_logs.append, info=lambda *_: None)):
            self.assertFalse(action._wait_until_playable(ctx))
        self.assertTrue(any("等待可出牌状态超过15秒" in m for m in warnings), warnings)
        self.assertTrue(any("decision_reason=score_jumping_gate" in m for m in debug_logs), debug_logs)

    def test_followup_target_log_formats_upgraded_states(self):
        rules = {"国民的アイドル+": rule(("脚光+",), wait_turns=3)}
        for upgraded, customized, custom_count, expected_fragment, expect_debug_upg in (
            (False, False, None, "HIF出牌编排: 「国民的アイドル+」→「脚光」，按候选顺序衔接", "强化=未强化"),
            (True, False, None, "HIF出牌编排: 「国民的アイドル+」→「脚光+」，按候选顺序衔接", "强化=已强化"),
            (None, None, None, "HIF出牌编排: 「国民的アイドル+」→「脚光」，按候选顺序衔接", "强化=未知"),
            (None, True, 2, "HIF出牌编排: 「国民的アイドル+」→「脚光+[定制2]」，按候选顺序衔接", "强化=未知"),
            (True, True, None, "HIF出牌编排: 「国民的アイドル+」→「脚光+[定制]」，按候选顺序衔接", "强化=已强化"),
        ):
            with self.subTest(upgraded=upgraded, customized=customized, custom_count=custom_count):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._sequences = rules
                action._followups = Followups(rules)
                action._followups.committed("国民的アイドル+", "start")
                logs, debug_logs = [], []
                card = _card("脚光+", 0, upgraded=upgraded)
                card["customized"] = customized
                card["custom_count"] = custom_count
                with hif_patch("logger", SimpleNamespace(info=logs.append, debug=debug_logs.append)):
                    dec = action._decide(None, [card])
                self.assertEqual(dec["key"], "脚光+")
                self.assertTrue(any(expected_fragment in m for m in logs), logs)
                self.assertFalse(any("强化=未知" in m for m in logs), logs)
                self.assertTrue(any(expect_debug_upg in m for m in debug_logs), debug_logs)

    def test_card_label_and_custom_badge_across_battle_logs(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        self.assertEqual(action._card_label(None), "暂未识别")
        self.assertEqual(action._card_label("精神統一+", None), "精神統一")
        self.assertEqual(action._card_label("精神統一+", False), "精神統一")
        self.assertEqual(action._card_label("精神統一+", True), "精神統一+")
        self.assertEqual(action._card_label("精神統一+", None, True, 2), "精神統一+[定制2]")
        self.assertEqual(action._card_label("精神統一+", None, True, None), "精神統一+[定制]")
        self.assertEqual(action._card_label("精神統一+", True, True, 0), "精神統一+[定制]")
        self.assertEqual(action._card_label("精神統一+", False, True, 1), "精神統一+[定制1]")
        self.assertEqual(action._card_label("精神統一+", True, False, 2), "精神統一+")
        self.assertEqual(action._card_label("完全無欠", None), "完全無欠")
        self.assertEqual(action._card_label("完全無欠", True), "完全無欠")

        # 决策日志与前置锁定卡日志均展示 [定制N]，且未知强化不误带 '+'
        action._load_config("集中")
        action.priority_index = {"精神統一+": 1, "存在感+": 2}
        action._followups = Followups({})
        action._last_turn_count = 7
        c1 = {**_card("精神統一+", 0, upgraded=True), "customized": True, "custom_count": 2}
        c2 = {**_card("存在感+", 1, upgraded=None), "customized": None, "custom_count": None}
        infos, debugs = [], []
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=debugs.append)):
            dec = action._decide(None, [c1, c2])
        self.assertEqual(dec["key"], "精神統一+")
        self.assertTrue(any("拟出牌「精神統一+[定制2]」" in m and "存在感" in m and "存在感+" not in m for m in infos), infos)

        # 前置用饮锁定卡日志走 _card_label
        action._sequences = {"精神統一+": rule((), before=("初星水",))}
        action._consume_sequence_drinks = lambda *_a, **_k: True
        infos.clear()
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=debugs.append)):
            self.assertTrue(action._prepare_sequence_before(None, dec))
        self.assertTrue(any("锁定「精神統一+[定制2]」" in m for m in infos), infos)

    def test_p0_battle_decision_logs_and_skip_reasons(self):
        # 1) 编排等待空过写明目标与第N/M回合
        rules = {"国民的アイドル+": rule(("脚光+",), wait_turns=3)}
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config("集中")
        action._sequences = rules
        action._followups = Followups(rules)
        action._followups.committed("国民的アイドル+", "start")
        action._last_turn_count = 6
        action._sequence_waiting_drinks = lambda _ctx: False
        dec = action._decide(None, [_card("存在感+", 0, upgraded=True)])
        self.assertEqual(dec["type"], "skip")
        self.assertIn("国民的アイドル+", action._hif_skip_reason)
        self.assertIn("脚光+", action._hif_skip_reason)
        self.assertIn("第1/3回合", action._hif_skip_reason)

        # 2) 全力仅剩 アイドルになります+ 不误报使用条件限制
        fp = PRODUCE.ProduceHIF__ProduceCardsAuto()
        fp._load_config("全力")
        fp._followups = Followups({})
        fp._last_turn_count = 6
        fp.use_conditions = {}
        dec_fp = fp._decide(None, [_card("アイドルになります+", 0, upgraded=True)])
        self.assertEqual(dec_fp["type"], "skip")
        self.assertIn("全力内置规则", fp._hif_skip_reason)
        self.assertNotIn("使用条件限制", fp._hif_skip_reason)

        # 3) 全力/強気无指针常态不报「未识别」
        fp._active_pointer_state = None
        fp._active_pointer_neutral = True
        fp.priority_index = {"存在感+": 1}
        infos = []
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=lambda *_: None)):
            fp._decide(None, [_card("存在感+", 0, upgraded=True)])
        self.assertTrue(any("指针状态=无（常态）" in m and "未识别" not in m for m in infos), infos)

        # 4) 编排留卡与受限混合过滤在候选与跳过原因中均如实展示
        mix = PRODUCE.ProduceHIF__ProduceCardsAuto()
        mix._load_config("集中")
        mix._sequences = {"国民的アイドル+": rule(("脚光+",), wait_turns=3, target_policy="reserve_first")}
        mix._followups = Followups(mix._sequences)
        mix.use_conditions = {"アドリブ+": [{"remaining_turns_lte": 2}]}
        mix._last_turn_count = 6
        mix.priority_index = {"存在感+": 1}
        infos.clear()
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=lambda *_: None)):
            mix._decide(
                None,
                [
                    _card("存在感+", 0, upgraded=True),
                    _card("脚光+", 1, upgraded=True),
                    _card("アドリブ+", 2, upgraded=True),
                ],
            )
        self.assertTrue(any("候选：存在感+（另有2张受限/留卡）" in m for m in infos), infos)

        dec_mix_skip = mix._decide(
            None,
            [_card("脚光+", 0, upgraded=True), _card("アドリブ+", 1, upgraded=True)],
        )
        self.assertEqual(dec_mix_skip["type"], "skip")
        self.assertIn("使用限制未满足", mix._hif_skip_reason)
        self.assertIn("出牌编排留卡", mix._hif_skip_reason)

        # 5) card_rules 提权改写优先级时 INFO 明示规则变化
        boosted = PRODUCE.ProduceHIF__ProduceCardsAuto()
        boosted._load_config("集中")
        boosted.priority_index = {"存在感+": 15}
        boosted.card_hud_rules = {
            "存在感+": [{"key": "存在感+", "priority_override": 0, "priority_boost": 0, "conditions": []}],
        }
        boosted._followups = Followups({})
        boosted._last_turn_count = 6
        infos.clear()
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=lambda *_: None)):
            boosted._decide(None, [_card("存在感+", 0, upgraded=True)])
        self.assertTrue(any("条件规则提前（优先级15→0）" in m for m in infos), infos)

        # 6) 旧版 include_configured（无 priority）全未配置走 L2 压缩时不提前输出矛盾未配置日志
        inc = PRODUCE.ProduceHIF__ProduceCardsAuto()
        inc._load_config("集中")
        inc.priority_index = {}
        inc.unknown_priority = 11
        inc._followups = Followups({})
        inc._last_turn_count = 8
        inc._hud_snapshot = {"remaining_turns": 8, "hand_card_count": 2, "remaining_card_uses": 2}
        inc.early_deck_compression = {
            "enabled": True,
            "min_remaining_turns": 4,
            "scope": "include_configured",
            "prioritize_safe_extra_play": True,
            "exclude_card_ids": [],
        }
        infos.clear()
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=lambda *_: None)):
            dec_inc = inc._decide(None, [_card("エキサイト+", 0, upgraded=True), _card("衝動+", 1, upgraded=True)])
        self.assertEqual(dec_inc["key"], "衝動+")
        self.assertFalse(any(m.startswith("HIF未配置卡决策:") for m in infos), infos)

        # 7) 可循环安全再动卡在旧版 include_configured 中不误标「限1回」
        inc2 = PRODUCE.ProduceHIF__ProduceCardsAuto()
        inc2._load_config("集中")
        inc2.priority_index = {"A": 0, "B": 1, "C": 2, "精神統一+": 5, "夢はまだ続く+": 6}
        inc2.unknown_priority = 11
        inc2._followups = Followups({})
        inc2._last_turn_count = 8
        inc2._hud_snapshot = {"remaining_turns": 8, "hand_card_count": 2, "remaining_card_uses": 2}
        inc2.early_deck_compression = {
            "enabled": True,
            "min_remaining_turns": 4,
            "scope": "include_configured",
            "prioritize_safe_extra_play": True,
            "exclude_card_ids": [],
        }
        infos.clear()
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=lambda *_: None)):
            dec_cyc = inc2._decide(None, [_card("精神統一+", 0, upgraded=True), _card("夢はまだ続く+", 1, upgraded=True)])
        self.assertEqual(dec_cyc["key"], "夢はまだ続く+")
        self.assertTrue(any("可循环" in m and "使用数+1且限1回" not in m for m in infos), infos)

        # 8) 追加发动跳过 L 卡目标时在 INFO 给出明确解除原因
        leg = PRODUCE.ProduceHIF__ProduceCardsAuto()
        leg._load_config("集中")
        leg._sequences = {"国民的アイドル+": rule(("完全無欠",), wait_turns=0)}
        leg._followups = Followups(leg._sequences)
        leg._followups.committed("国民的アイドル+", "start")
        leg._double_effect_pending_count = 1
        leg._last_turn_count = 6
        infos.clear()
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=lambda *_: None)):
            leg._decide(None, [_card("完全無欠", 0, upgraded=False), _card("存在感+", 1, upgraded=True)])
        self.assertTrue(any("不触发追加发动" in m for m in infos), infos)
        self.assertTrue(any("解除衔接" in m and "完全無欠" in m for m in infos), infos)

    def test_p0_battle_and_drink_logs(self):
        # 1) _BATTLE_METRIC_LABELS["is_final_attr_turn"] 对齐「是否与末回合同属性」
        self.assertEqual(
            PRODUCE.ProduceHIF__ProduceCardsAuto._BATTLE_METRIC_LABELS["is_final_attr_turn"],
            "是否与末回合同属性",
        )

        # 2) 条件用饮未持有时不打「准备使用」INFO
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._drink_hud_rules = [{
            "id": "r1",
            "name": "初星黒酢",
            "trigger": "hud_condition",
            "turn": None,
            "conditions": [],
            "retrieve_card_names": ["脚光+"],
            "first_battle_enabled": True,
            "second_battle_enabled": True,
            "first_battle_max_uses": -1,
            "max_uses_per_turn": None,
        }]
        action._consume_battle_drinks = lambda *_a, **_k: False
        infos = []
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=lambda *_: None, warning=lambda *_: None)):
            action._process_hud_drink_rules(ctx, {"remaining_turns": 5})
        self.assertEqual(infos, [])

        # 3) _abort_drink_flow(fatal=False) 截图日志为 WARNING 而非 ERROR
        errs, warns = [], []
        fake_ctx = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))),
            )
        )
        with hif_patch("logger", SimpleNamespace(error=errs.append, warning=warns.append, debug=lambda *_: None)), \
                patch.object(COMMON, "save_debug_png", return_value=True):
            with self.assertRaises(PRODUCE.HifDrinkFlowError):
                action._abort_drink_flow(fake_ctx, "待确认", fatal=False)
        self.assertEqual(errs, [])
        self.assertTrue(any("诊断截图" in m for m in warns), warns)

        # 4) _recover_paired_drink(reason="battle_end") 确认安全页后不误报 WARNING
        action._paired_card = {"key": "国民的アイドル+"}
        action._paired_deadline = 999.0
        warns.clear()
        with hif_patch("logger", SimpleNamespace(warning=warns.append, debug=lambda *_: None)), \
                patch.object(COMMON, "_hif_observe_result", return_value=True):
            action._recover_paired_drink(fake_ctx, reason="battle_end")
        self.assertEqual(warns, [])
        self.assertIsNone(action._paired_card)
        self.assertNotIn("国民的アイドル+", action._sequence_before_failed)

        # 5) _battle_drink_limit_reason 区分单回合最多与本战2禁用
        action.hif_battle_number = 2
        action._drink_second_battle_disabled = {"初星水"}
        self.assertIn("本战2", action._battle_drink_limit_reason("初星水"))
        action._active_drink_turn_limits = {"初星黒酢": 0}
        self.assertIn("单回合最多", action._battle_drink_limit_reason("初星黒酢"))

        # 6) expected_count 用后复核超时不谎称「结束本轮饮料检查」
        warns.clear()
        action._drink_now = lambda: 100.0
        with patch.object(action, "DRINK_LIST_STABLE_TIMEOUT", 0.0), \
                hif_patch("logger", SimpleNamespace(warning=warns.append, debug=lambda *_: None)):
            self.assertFalse(action._wait_for_drink_list_stable(ctx, expected_count=1))
        self.assertTrue(any("转为延长观察确认" in m and "结束本轮饮料检查" not in m for m in warns), warns)

        # 7) 未点「使う」返回 False 时不误报「使用后未恢复」
        unclicked = PRODUCE.ProduceHIF__ProduceCardsAuto()
        unclicked._wait_running = lambda *_a, **_k: True
        unclicked._wait_for_drink_list_stable = lambda *_a, **_k: True
        unclicked._battle_drink_boxes = lambda *_a, **_k: [[27, 1165, 70, 70]]
        unclicked._drink_prescreen_image = lambda *_a, **_k: None
        unclicked._open_drink_detail = lambda *_a, **_k: True
        unclicked._read_battle_drink_identity = lambda *_a, **_k: ("初星水", "初星水")

        def _fake_unclicked_use(_ctx, **_kw):
            unclicked._last_use_drink_clicked = False
            return False

        unclicked._use_drink = _fake_unclicked_use
        abort_msgs = []
        unclicked._abort_drink_flow = lambda _c, msg, **_k: (
            abort_msgs.append(msg) or (_ for _ in ()).throw(PRODUCE.HifDrinkFlowError(msg))
        )
        with self.assertRaises(PRODUCE.HifDrinkFlowError):
            unclicked._consume_battle_drinks(ctx, ["初星水"], "HIF本战饮料", max_uses=1)
        self.assertEqual(len(abort_msgs), 1)
        self.assertIn("未执行使用", abort_msgs[0])
        self.assertNotIn("使用后未恢复", abort_msgs[0])

        # 8) 定时用饮 INFO 带触发原因，且不重复输出「使用/已使用」两条 INFO
        timed = PRODUCE.ProduceHIF__ProduceCardsAuto()
        timed._drink_catalog_by_key = {"初星水": "初星水"}
        timed._drink_imported_names = ["初星水"]
        timed._drink_timing_rules = {
            "初星水": [{
                "id": "r_t5",
                "mode": "remaining_turn",
                "turn": 5,
                "first_battle_enabled": True,
                "second_battle_enabled": True,
                "first_battle_max_uses": -1,
                "max_uses_per_turn": None,
            }],
        }
        timed._wait_running = lambda *_a, **_k: True
        timed._wait_for_drink_list_stable = lambda *_a, **_k: True
        timed._wait_for_battle_drink_return = lambda *_a, **_k: True
        timed._drink_prescreen_image = lambda *_a, **_k: None
        timed._open_drink_detail = lambda *_a, **_k: True
        timed._read_battle_drink_identity = lambda *_a, **_k: ("初星水", "初星水")
        timed._use_drink = lambda *_a, **_k: True
        bar_seq = iter([[[27, 1165, 70, 70]], []])
        timed._battle_drink_boxes = lambda *_a, **_k: next(bar_seq, [])
        infos.clear()
        with hif_patch("logger", SimpleNamespace(info=infos.append, debug=lambda *_: None, warning=lambda *_: None)):
            self.assertTrue(timed._process_battle_drink_timing(ctx, 4, first_turn=False))
        self.assertEqual(len(infos), 1, infos)
        self.assertIn("延迟补喝", infos[0])
        self.assertIn("饮料栏1→0瓶", infos[0])

        # 9) _abort_battle_fatal 不重复拍图写 hif_drink_failures
        with patch.object(COMMON, "save_debug_png", side_effect=AssertionError("不应在 _abort_battle_fatal 重复拍图")):
            with self.assertRaises(COMMON.HifBattleFatalError):
                action._abort_battle_fatal(fake_ctx, "测试停机")

        # 10) 语义库加载失败哨兵仅告警 1 次
        orig_cache = PRODUCE.ProduceHIF__ProduceCardsAuto._HIF_CARD_SEMANTICS_CACHE
        PRODUCE.ProduceHIF__ProduceCardsAuto._HIF_CARD_SEMANTICS_CACHE = None
        warns.clear()
        try:
            with patch("extensions.hif.card_semantics.load_card_semantics", side_effect=OSError("missing")), \
                    hif_patch("logger", SimpleNamespace(warning=warns.append, debug=lambda *_: None)):
                self.assertIsNone(action._get_card_semantics())
                self.assertIsNone(action._get_card_semantics())
            self.assertEqual(len(warns), 1)
            self.assertNotIn("OSError(", warns[0])
        finally:
            PRODUCE.ProduceHIF__ProduceCardsAuto._HIF_CARD_SEMANTICS_CACHE = orig_cache


if __name__ == "__main__":
    unittest.main()
