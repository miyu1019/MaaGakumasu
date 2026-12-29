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
from test_hif_behavior import ROOT, PRODUCE, hif_patch, default_v1_cards_config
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

        # 5) combo_only 严格专属约束在末回合仍保持锁定，不误解禁
        action_only = self._make_action({"国民的アイドル+": rule(("脚光+",), wait_turns=3, target_policy="combo_only")})
        self._confirm_final_turn(action_only)
        self.assertEqual(action_only._decide(None, [_card("脚光+", 0)])["type"], "skip")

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
            for upgraded, expected_name, expect_unconf_tag, expect_unknown_detail in (
                (False, "思考の基本", "选择=思考の基本, 强化=False", False),
                (True, "思考の基本+", "选择=思考の基本+, 强化=True", False),
                (None, "思考の基本+", "选择=思考の基本+, 强化=未知", True),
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

                    logs = []
                    with hif_patch("logger", SimpleNamespace(info=logs.append)):
                        dec = action._decide(None, [_card("思考の基本+", 0, conf=0.9, upgraded=upgraded)])
                    self.assertEqual(dec["key"], "思考の基本+")

                    unconf_logs = [m for m in logs if "HIF未配置卡偏好:" in m]
                    decide_logs = [m for m in logs if "HIF出牌决策:" in m]
                    self.assertEqual(len(unconf_logs), 1)
                    self.assertEqual(len(decide_logs), 1)

                    # 严禁出现「思考の基本+, 强化=False」自相矛盾日志
                    self.assertFalse(any("思考の基本+, 强化=False" in m for m in logs))
                    self.assertIn(expected_name, unconf_logs[0])
                    self.assertIn(expect_unconf_tag, unconf_logs[0])
                    self.assertIn(f"按优先级拟出牌={expected_name}(", decide_logs[0])
                    if expect_unknown_detail:
                        self.assertIn("强化=未知", decide_logs[0])
                    else:
                        self.assertNotIn("强化=未知", decide_logs[0])
                    if upgraded is False:
                        self.assertNotIn("思考の基本+", decide_logs[0])
                        self.assertNotIn("思考の基本+", unconf_logs[0])

    def test_followup_target_log_formats_upgraded_states(self):
        rules = {"国民的アイドル+": rule(("脚光+",), wait_turns=3)}
        for upgraded, expected_fragment in (
            (False, "国民的アイドル+ → 脚光，按候选顺序衔接"),
            (True, "国民的アイドル+ → 脚光+，按候选顺序衔接"),
            (None, "国民的アイドル+ → 脚光+（强化=未知），按候选顺序衔接"),
        ):
            with self.subTest(upgraded=upgraded):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._sequences = rules
                action._followups = Followups(rules)
                action._followups.committed("国民的アイドル+", "start")
                logs = []
                with hif_patch("logger", SimpleNamespace(info=logs.append)):
                    dec = action._decide(None, [_card("脚光+", 0, upgraded=upgraded)])
                self.assertEqual(dec["key"], "脚光+")
                self.assertTrue(any(expected_fragment in m for m in logs), logs)


if __name__ == "__main__":
    unittest.main()
