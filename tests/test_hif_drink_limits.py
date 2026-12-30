import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_hif_behavior import PRODUCE, ROOT, COMMON, hif_patch


class DrinkLimitsTest(unittest.TestCase):
    def load(self, entries, policy=None):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        config = {"profiles": {"集中": entries}}
        if policy is not None:
            config["first_battle_policy_profiles"] = {"集中": policy}
        with tempfile.TemporaryDirectory(dir=ROOT / "temp") as directory:
            path = Path(directory) / "drinks.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            with hif_patch("HIF_DRINK_PROFILES_PATH", str(path)):
                action._load_hif_battle_drink_policy()
        action.hif_battle_number = 1
        return action

    def consume(self, action, inventory, wanted, fail_use=False, **kwargs):
        selected = [0]
        action._battle_drink_boxes = lambda _: [[i * 40, 0, 20, 20] for i in range(len(inventory))]
        def open_detail(_, position, label):
            selected[0] = position[0] // 40
            return True
        action._open_drink_detail = open_detail
        action._read_battle_drink_identity = lambda _: (inventory[selected[0]], "")
        action._use_drink = lambda _: False if fail_use else inventory.pop(selected[0]) is not None
        action._close_drink_detail = lambda _: True
        action._wait_for_battle_drink_return = lambda _: True
        action._wait_for_drink_list_stable = lambda *args, **kw: True
        with patch.object(COMMON.time, "sleep", return_value=None):
            return action._consume_battle_drinks(
                SimpleNamespace(tasker=SimpleNamespace(stopping=False)), wanted, "test", **kwargs
            )

    def test_single_kind_limit_persists_across_timing_and_combo_batches(self):
        action = self.load([{"id": 28, "first_battle_max_uses": 1}])
        inventory = ["初星湯", "初星湯", "初星水"]
        self.assertTrue(self.consume(action, inventory, ["初星湯"]))
        self.assertEqual(inventory, ["初星湯", "初星水"])
        self.assertFalse(self.consume(action, inventory, ["初星湯"], max_uses=1, verify_post_use=False))
        action.hif_battle_number = 2
        self.assertTrue(self.consume(action, inventory, ["初星湯"]))
        self.assertEqual(inventory, ["初星水"])

    def test_total_limit_sums_different_kinds_across_batches(self):
        action = self.load([], {"max_uses": 2})
        inventory = ["初星湯", "初星水", "初星湯"]
        self.assertTrue(self.consume(action, inventory, ["初星湯"], max_uses=1, verify_post_use=False))
        self.assertTrue(self.consume(action, inventory, ["初星水", "初星湯"]))
        self.assertEqual(inventory, ["初星湯"])
        self.assertEqual(action._drink_used_counts, {"初星湯": 1, "初星水": 1})
        self.assertFalse(self.consume(action, inventory, ["初星湯"]))
        action.hif_battle_number = 2
        self.assertTrue(self.consume(action, inventory, ["初星湯"]))

    def test_unconfigured_limit_is_per_kind_and_does_not_override_imported(self):
        action = self.load([{"id": 28}], {"unconfigured_max_uses": 1})
        inventory = ["初星湯", "初星湯", "初星水", "初星水"]
        self.consume(action, inventory, ["初星湯", "初星水"])
        self.assertEqual(inventory, ["初星水"])
        self.assertEqual(action._drink_used_counts, {"初星湯": 2, "初星水": 1})

    def test_individual_switches_and_unconfigured_switch(self):
        action = self.load([
            {"id": 28, "first_battle_enabled": False, "second_battle_enabled": True},
            {"id": 14, "first_battle_enabled": True, "second_battle_enabled": False},
        ], {"enabled": False})
        inventory = ["初星湯", "初星水", "センブリソーダ"]
        self.consume(action, inventory, list(inventory))
        self.assertEqual(inventory, ["初星湯", "初星水"])
        action.hif_battle_number = 2
        inventory.append("センブリソーダ")
        self.consume(action, inventory, list(inventory))
        self.assertEqual(inventory, ["センブリソーダ"])

    def test_legacy_disabled_is_ignored_and_default_both_enabled(self):
        # 只有旧「不使用」开关、没有一二战开关的条目按默认两战都使用。
        action = self.load([{"id": 28}, {"id": 14, "disabled": True}])
        for battle in (1, 2):
            action.hif_battle_number = battle
            inventory = ["初星湯", "初星湯", "初星水", "センブリソーダ"]
            self.consume(action, inventory, list(inventory))
            self.assertEqual(inventory, [])

    def test_zero_and_unknown_battle_do_not_bypass_limits(self):
        for policy in ({"max_uses": 0}, {"unconfigured_max_uses": 0}):
            action = self.load([], policy)
            action.hif_battle_number = None
            self.assertFalse(self.consume(action, ["初星湯"], ["初星湯"]))
        action = self.load([{"id": 28, "first_battle_max_uses": 0}])
        self.assertFalse(self.consume(action, ["初星湯"], ["初星湯"]))

    def test_sequence_drinks_remember_a_drink_confirmed_missing_from_the_bar(self):
        action = self.load([])
        inventory = ["初星水"]
        self.assertFalse(self.consume(action, inventory, ["初星湯"], max_uses=1, remember_absent=True))
        self.assertEqual(action._drink_absent_names, {"初星湯"})
        action._open_drink_detail = lambda *_: self.fail("已确认饮料栏没有的编排饮料不应再扫描")
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(action._consume_battle_drinks(
                SimpleNamespace(tasker=SimpleNamespace(stopping=False)), ["初星湯"], "test", max_uses=1, remember_absent=True))

    def test_missing_drink_is_not_remembered_for_timed_drinks_or_unreadable_bars(self):
        for remember, inventory in ((False, ["初星水"]), (True, [None])):
            with self.subTest(remember=remember, inventory=inventory):
                action = self.load([])
                self.assertFalse(self.consume(action, list(inventory), ["初星湯"], max_uses=1, remember_absent=remember))
                self.assertEqual(action._drink_absent_names, set())

    def test_failed_use_does_not_count(self):
        action = self.load([])
        with self.assertRaises(PRODUCE.HifDrinkFlowError):
            self.consume(action, ["初星湯"], ["初星湯"], fail_use=True)
        self.assertEqual(action._drink_used_counts, {})

    def test_new_battle_resets_shared_counts(self):
        action = self.load([])
        context = SimpleNamespace(get_node_data=lambda _: {}, tasker=SimpleNamespace(
            stopping=True, controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                wait=lambda: SimpleNamespace(get=lambda: object())))))
        with patch.object(action, "_load_config"), patch.object(action, "_load_hif_battle_drink_policy"), \
             patch.object(action, "_load_hif_sequences"), patch.object(action, "_wait_until_playable"), \
             patch.object(action, "_detect_battle_number", return_value=1), \
             patch.object(COMMON.time, "sleep", return_value=None):
            action._drink_used_counts = {"初星湯": 2, "初星水": 1}
            self.assertTrue(action.run(context, SimpleNamespace(node_name="ProduceHIF__ProduceHIFCardsFlag")))
        self.assertEqual(action._drink_used_counts, {})

    def test_invalid_limits_fail_closed(self):
        for value in (True, 1.5, -2, 5, 100, "1", None):
            with self.subTest(value=value):
                for action in (self.load([{"id": 28, "first_battle_max_uses": value}]),
                               self.load([], {"max_uses": value})):
                    self.assertEqual(action._drink_default_timing, {"mode": "never"})
                    self.assertFalse(action._drink_first_battle_policy["enabled"])
                    action.hif_battle_number = 2
                    self.assertFalse(self.consume(action, ["初星黒酢"], ["初星黒酢"]))

    def test_acquisition_and_purchase_follow_new_switches(self):
        entries = [
            {"id": 28, "disabled": True, "first_battle_enabled": False,
             "second_battle_enabled": True, "purchase_enabled": True},
            {"id": 14, "disabled": False, "first_battle_enabled": False,
             "second_battle_enabled": False, "purchase_enabled": True},
        ]
        with tempfile.TemporaryDirectory(dir=ROOT / "temp") as directory:
            path = Path(directory) / "drinks.json"
            path.write_text(json.dumps({"profiles": {"集中": entries}}), encoding="utf-8")
            context = SimpleNamespace(get_node_data=lambda _: {})
            with hif_patch("HIF_DRINK_PROFILES_PATH", str(path)):
                self.assertEqual(PRODUCE._hif_drink_priority_names(context), ["初星湯"])
                self.assertEqual(PRODUCE._hif_drink_priority_names(context, purchase_only=True), ["初星湯"])
                self.assertEqual(PRODUCE._hif_drink_priority_names(context, disabled_only=True), ["センブリソーダ"])
                self.assertEqual(PRODUCE._hif_drink_priority_names(context, purchase_only=True, include_disabled=True),
                                 ["初星湯", "センブリソーダ"])

    def test_v2_pruned_preferred_drinks_bypass_unconfigured_first_battle_ban(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action._drink_catalog_by_key = {
            COMMON._hif_drink_name_key(n): n for n in ("初星湯", "初星水")
        }
        action._apply_strategy_v2_drinks(
            {
                "preferred_drink_names": ["初星湯"],
                "first_battle_policy": {"enabled": False, "max_uses": -1, "unconfigured_max_uses": 0},
                "default_timing": {"mode": "remaining_turn", "turn": 4},
                "battle_rules": [],
            },
            drink_id_to_name={28: "初星湯", 1: "初星水"},
        )
        self.assertIs(action._drink_first_battle_enabled.get("初星湯"), True)
        self.assertEqual(action._drink_first_battle_limits.get("初星湯"), -1)
        for battle in (1, 2, None):
            action.hif_battle_number = battle
            self.assertFalse(action._battle_drink_limit_reached("初星湯"), battle)
        action.hif_battle_number = 1
        self.assertTrue(action._battle_drink_limit_reached("初星水"))
        action.hif_battle_number = None
        self.assertTrue(action._battle_drink_limit_reached("初星水"))

    def test_v2_empty_hud_condition_maps_to_never_and_preserves_switches_and_limit(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action._drink_catalog_by_key = {COMMON._hif_drink_name_key("初星水"): "初星水"}
        action._apply_strategy_v2_drinks(
            {
                "default_timing": {"mode": "remaining_turn", "turn": 4},
                "battle_rules": [
                    {
                        "id": "empty_hud",
                        "drink_id": 1,
                        "drink_name": "初星水",
                        "trigger": "hud_condition",
                        "conditions": [],
                        "first_battle_enabled": True,
                        "second_battle_enabled": False,
                        "first_battle_max_uses": 1,
                    }
                ],
            },
            drink_id_to_name={1: "初星水"},
        )
        self.assertEqual(action._drink_specific_timings["初星水"], {"mode": "never"})
        self.assertEqual(action._drink_hud_rules, [])
        self.assertIs(action._drink_first_battle_enabled["初星水"], True)
        self.assertEqual(action._drink_first_battle_limits["初星水"], 1)
        self.assertIn("初星水", action._drink_second_battle_disabled)
        action.hif_battle_number = 1
        self.assertEqual(action._due_battle_drink_names(4), [])
        self.assertFalse(action._battle_drink_limit_reached("初星水"))
        action.hif_battle_number = 2
        self.assertTrue(action._battle_drink_limit_reached("初星水"))
        action.hif_battle_number = None
        self.assertTrue(action._battle_drink_limit_reached("初星水"))

    def test_v2_multi_rules_same_drink_keep_independent_battle_switches(self):
        from extensions.hif import hud_vision as hv

        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action._drink_catalog_by_key = {COMMON._hif_drink_name_key("初星黒酢"): "初星黒酢"}
        action._apply_strategy_v2_drinks(
            {
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "r_b1_t6",
                        "drink_id": 7,
                        "drink_name": "初星黒酢",
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "first_battle_enabled": True,
                        "second_battle_enabled": False,
                        "first_battle_max_uses": 1,
                    },
                    {
                        "id": "r_b2_first",
                        "drink_id": 7,
                        "drink_name": "初星黒酢",
                        "trigger": "first_turn",
                        "first_battle_enabled": False,
                        "second_battle_enabled": True,
                    },
                    {
                        "id": "r_b2_hud",
                        "drink_id": 7,
                        "drink_name": "初星黒酢",
                        "trigger": "hud_condition",
                        "conditions": [{"metric": "stamina", "op": "<=", "value": 20}],
                        "first_battle_enabled": False,
                        "second_battle_enabled": True,
                    },
                ],
            },
            drink_id_to_name={7: "初星黒酢"},
        )
        snap = hv.BattleHudSnapshot(remaining_turns=5, stamina=10)
        consumed = []
        action._consume_battle_drinks = lambda _c, wanted, *_a, **_k: consumed.append(list(wanted)) or True
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))

        # 本战 1：仅触发 r_b1_t6，不串用二战的 first_turn 或 HUD 规则
        action.hif_battle_number = 1
        self.assertEqual(action._due_battle_drink_names(6), ["初星黒酢"])
        self.assertEqual(action._due_battle_drink_names(9, first_turn=True), [])
        self.assertFalse(action._process_hud_drink_rules(ctx, snap))

        # 本战 2：r_b1_t6 独立关闭，r_b2_first 与 r_b2_hud 均生效且互不覆盖
        action.hif_battle_number = 2
        self.assertEqual(action._due_battle_drink_names(6), [])
        self.assertEqual(action._due_battle_drink_names(12, first_turn=True), ["初星黒酢"])
        self.assertTrue(action._process_hud_drink_rules(ctx, snap))
        self.assertEqual(consumed, [["初星黒酢"]])

        # 场次未知：双边保守，全部单场规则均拦截
        action.hif_battle_number = None
        action._drink_hud_attempted = set()
        self.assertEqual(action._due_battle_drink_names(6), [])
        self.assertEqual(action._due_battle_drink_names(12, first_turn=True), [])
        self.assertFalse(action._process_hud_drink_rules(ctx, snap))

    def test_unknown_battle_number_is_bilaterally_conservative_for_limits_and_hud(self):
        from extensions.hif import hud_vision as hv

        action = self.load(
            [
                {"id": 28, "first_battle_enabled": True, "second_battle_enabled": False},
                {"id": 14, "first_battle_enabled": False, "second_battle_enabled": True},
            ],
            {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1},
        )
        action.hif_battle_number = None
        self.assertTrue(action._battle_drink_limit_reached("初星湯"))
        self.assertTrue(action._battle_drink_limit_reached("センブリソーダ"))

        action._register_hud_drink_rule({
            "id": "r_first_only",
            "name": "初星水",
            "conditions": [{"metric": "stamina", "op": "<=", "value": 20}],
            "first_battle_enabled": True,
            "second_battle_enabled": False,
        })
        action._consume_battle_drinks = lambda *_a, **_k: self.fail("场次未知时仅一战 HUD 规则不可触发")
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        self.assertFalse(action._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=5, stamina=10)))

    def test_battle_drink_session_export_restore_and_record_pending_used(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._drink_used_counts = {"初星湯": 1}
        action._drink_attempted_triggers = {("first_turn", 9), (0, "remaining_turn", 4)}
        action._drink_hud_attempted = {(0, 5, "dr_1")}
        action._drink_absent_names = {"初星黒酢"}

        exported = action._export_battle_drink_session()
        action._drink_used_counts["初星湯"] = 99
        action._drink_absent_names.add("烏龍茶")

        restored = PRODUCE.ProduceHIF__ProduceCardsAuto()
        restored._restore_battle_drink_session(exported)
        self.assertEqual(restored._drink_used_counts, {"初星湯": 1})
        self.assertEqual(restored._drink_attempted_triggers, {("first_turn", 9), (0, "remaining_turn", 4)})
        self.assertEqual(restored._drink_hud_attempted, {(0, 5, "dr_1")})
        self.assertEqual(restored._drink_absent_names, {"初星黒酢"})

        self.assertTrue(restored._record_pending_drink_used("初星湯"))
        self.assertTrue(restored._record_pending_drink_used("用饮:初星黒酢"))
        self.assertFalse(restored._record_pending_drink_used(""))
        self.assertFalse(restored._record_pending_drink_used("用饮:"))
        self.assertFalse(restored._record_pending_drink_used(None))
        self.assertEqual(restored._drink_used_counts, {"初星湯": 2, "初星黒酢": 1})

    def test_final_turn_timing_defers_until_extra_turn_confirmed_clear(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._drink_catalog_by_key = {COMMON._hif_drink_name_key("ブーストエキス"): "ブーストエキス"}
        action._drink_default_timing = {"mode": "remaining_turn", "turn": 1}
        drank = []
        action._consume_battle_drinks = lambda _c, names, _l: drank.extend(names) or True
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))

        # 1) 有 +1 待兑现额外回合：延迟且不写去重集
        action._last_turn_count = 1
        action._pending_extra_turns = 1
        action._extra_turn_read_confirmed = True
        self.assertFalse(action._process_battle_drink_timing(ctx, 1))
        self.assertEqual(action._drink_attempted_triggers, set())

        # 2) 有转入储备 _extra_rollover_reserve：延迟且不写去重集
        action._pending_extra_turns = 0
        action._extra_rollover_reserve = 2
        action._extra_turn_read_confirmed = False
        self.assertFalse(action._process_battle_drink_timing(ctx, 1))
        self.assertEqual(action._drink_attempted_triggers, set())

        # 3) 已跑回合读取但徽标未确认（extra=None）：延迟且不写去重集
        action._extra_rollover_reserve = None
        action._pending_extra_turns = None
        action._extra_turn_read_confirmed = False
        self.assertFalse(action._process_battle_drink_timing(ctx, 1))
        self.assertEqual(action._drink_attempted_triggers, set())

        # 4) 确认无待兑现额外回合后正常喝饮并写入去重集
        action._pending_extra_turns = 0
        action._extra_turn_read_confirmed = True
        self.assertTrue(action._process_battle_drink_timing(ctx, 1))
        self.assertEqual(drank, ["ブーストエキス"])
        self.assertFalse(action._process_battle_drink_timing(ctx, 1))

        # 5) 兼容旧单测：未运行 _read_turn_count（_last_turn_count=None 等默认态）直接调 turn=1 仍放行
        legacy = PRODUCE.ProduceHIF__ProduceCardsAuto()
        legacy._drink_catalog_by_key = {COMMON._hif_drink_name_key("ブーストエキス"): "ブーストエキス"}
        legacy._drink_default_timing = {"mode": "remaining_turn", "turn": 1}
        legacy_drank = []
        legacy._consume_battle_drinks = lambda _c, names, _l: legacy_drank.extend(names) or True
        self.assertTrue(legacy._process_battle_drink_timing(ctx, 1))
        self.assertEqual(legacy_drank, ["ブーストエキス"])

    def test_hud_dedup_epoch_and_sequence_after_epoch_and_post_write_dedup(self):
        from extensions.hif import hud_vision as hv
        from extensions.hif.followups import Followups

        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.hif_battle_number = 2
        action._drink_catalog_by_key = {COMMON._hif_drink_name_key("初星黒酢"): "初星黒酢"}
        action._drink_default_timing = {"mode": "remaining_turn", "turn": 4}
        action._register_hud_drink_rule({
            "id": "dr_epoch",
            "name": "初星黒酢",
            "conditions": [{"metric": "stamina", "op": "<=", "value": 20}],
            "max_uses_per_turn": 1,
        })
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        snap = hv.BattleHudSnapshot(remaining_turns=1, stamina=10)

        # 去重集后置（P1-2）：boxes is None 瞬时定位失败绝不烧掉定时/HUD/等待用饮去重标记
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._battle_drink_boxes = lambda *_a, **_k: None
        rule = {
            "targets": ["脚光+"], "wait_turns": 2, "wait_after_success": False, "target_policy": "reserve_first",
            "drinks": {"before": [], "after": ["初星黒酢"], "waiting": ["初星黒酢"], "targets": {}},
        }
        action._sequences = {"国民": rule}
        action._followups = Followups({"国民": rule})
        action._followups.committed("国民", "start")
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(action._process_battle_drink_timing(ctx, 4))
            self.assertEqual(action._drink_attempted_triggers, set())
            self.assertFalse(action._process_hud_drink_rules(ctx, snap))
            self.assertEqual(action._drink_hud_attempted, set())
            self.assertFalse(action._sequence_waiting_drinks(ctx))
            self.assertFalse(action._followups.waiting_attempted)

        # HUD 去重键含 epoch：同数字剩余 1 回合跨额外回合（epoch 0 -> 1）允许再次触发
        consumed = []
        action._consume_battle_drinks = lambda _c, wanted, *_a, **_k: consumed.append(list(wanted)) or True
        action._turn_epoch = 0
        self.assertTrue(action._process_hud_drink_rules(ctx, snap))
        self.assertIn((0, 1, "dr_epoch"), action._drink_hud_attempted)
        self.assertFalse(action._process_hud_drink_rules(ctx, snap))
        action._turn_epoch = 1
        self.assertTrue(action._process_hud_drink_rules(ctx, snap))
        self.assertIn((1, 1, "dr_epoch"), action._drink_hud_attempted)
        self.assertEqual(len(consumed), 2)

        # _process_sequence_after 同数字跨 epoch 跳过后置饮料
        action._last_turn_count = 1
        action._turn_epoch = 0
        action._extra_turn_transition = False
        action._schedule_sequence_after({"key": "国民"})
        action._turn_epoch = 1
        self.assertFalse(action._process_sequence_after(ctx, 1))
        self.assertEqual(len(consumed), 2)

    def test_hatsuboshi_yu_increments_turn_delta_and_stops_remaining_turn_batch(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.hif_battle_number = 2
        action._drink_catalog_by_key = {
            COMMON._hif_drink_name_key(n): n for n in ("初星湯", "ブーストエキス")
        }
        action._drink_imported_names = ["初星湯", "ブーストエキス"]
        action._drink_default_timing = {"mode": "remaining_turn", "turn": 4}
        inventory = ["初星湯", "ブーストエキス"]
        selected = [0]
        action._battle_drink_boxes = lambda _c: [[i * 40, 0, 20, 20] for i in range(len(inventory))]
        action._open_drink_detail = lambda _c, pos, _l: (selected.__setitem__(0, pos[0] // 40) or True)
        action._read_battle_drink_identity = lambda _c: (inventory[selected[0]], inventory[selected[0]])
        action._use_drink = lambda _c: inventory.pop(selected[0]) is not None
        action._close_drink_detail = lambda _c: True
        action._wait_for_battle_drink_return = lambda _c: True
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._process_battle_drink_timing(ctx, 4, first_turn=False))
        self.assertEqual(getattr(action, "_pending_drink_turn_delta", 0), 1)
        # 喝下初星湯后立刻中止同批次剩余 remaining_turn 目标，ブーストエキス留待重新回到剩 4 回合使用
        self.assertEqual(inventory, ["ブーストエキス"])
        action._turn_epoch = 1
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._process_battle_drink_timing(ctx, 4, first_turn=False))
        self.assertEqual(inventory, [])

    def test_sequence_waiting_drinks_resets_hif_recognition_only_on_confirmed_use(self):
        from extensions.hif.followups import Followups

        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        rule = {
            "targets": ["脚光+"], "wait_turns": 3, "wait_after_success": False, "target_policy": "reserve_first",
            "drinks": {"before": [], "after": [], "waiting": ["初星黒酢"], "targets": {}},
        }
        action._sequences = {"国民": rule}
        action._followups = Followups({"国民": rule})
        action._followups.committed("国民", "start")
        action._hif_detail_keys = {0: "旧手牌A", 1: "旧手牌B"}
        action._hif_hand_boxes = ([10, 900, 120, 220],)
        action._hif_empty_count = 1
        action._consume_battle_drinks = lambda *_a, **_k: True

        self.assertTrue(action._sequence_waiting_drinks(None))
        self.assertEqual(action._hif_detail_keys, {})
        self.assertEqual(action._hif_hand_boxes, ())
        self.assertEqual(action._hif_empty_count, 0)
        self.assertTrue(action._followups.waiting_attempted)

    def test_fatal_vs_recoverable_drink_flow_error_boundary_and_save_debug_png(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        ctx = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                    wait=lambda: SimpleNamespace(get=lambda: object()))),
            ),
            run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False),
        )
        # A 级致命故障：默认抛 HifBattleFatalError 并走 common.save_debug_png
        saved_paths = []
        with patch.object(COMMON, "save_debug_png", side_effect=lambda p, _img: saved_paths.append(p) or True):
            with self.assertRaises(COMMON.HifBattleFatalError):
                action._abort_drink_flow(ctx, "fatal stop")
        self.assertEqual(len(saved_paths), 1)

        # B 级可恢复超时：用后少一瓶校验失败（带 pending）抛非 Fatal 的 HifDrinkFlowError
        action2 = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action2._wait_for_drink_list_stable = lambda *_a, **_k: True
        action2._battle_drink_boxes = lambda *_a, **_k: [[0, 0, 20, 20], [40, 0, 20, 20]]
        action2._open_drink_detail = lambda *_a, **_k: True
        action2._read_battle_drink_identity = lambda *_a: ("初星水", "初星水")
        action2._use_drink = lambda *_a: True
        action2._wait_for_battle_drink_return = lambda *_a: False
        with patch.object(COMMON, "_hif_observe_result", return_value=False), \
             patch.object(COMMON, "save_debug_png", return_value=False), \
             patch.object(COMMON.time, "sleep", return_value=None):
            with self.assertRaises(PRODUCE.HifDrinkFlowError) as raised:
                action2._consume_battle_drinks(ctx, ["初星水"], "test", max_uses=1)
        self.assertNotIsInstance(raised.exception, COMMON.HifBattleFatalError)
        PRODUCE._hif_recovery.pending = None

    def test_paired_card_shift_guard_and_recover_without_driving_turn_state_machine(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        box0 = [40, 884, 150, 240]
        box1 = [240, 884, 150, 240]
        box2 = [440, 884, 150, 240]
        action._hif_hand_boxes = (box0, box1, box2)
        action._sequences = {
            "A": {
                "targets": [], "wait_turns": 0, "wait_after_success": False, "target_policy": "normal",
                "drinks": {"before": ["センブリソーダ"], "after": [], "waiting": [], "targets": {}},
            }
        }
        action._consume_sequence_drinks = lambda *_a, **_k: True
        self.assertTrue(action._prepare_sequence_before(None, {"type": "play", "key": "A", "box": box1}))

        # 抽牌增至 4 张且旧框落入 useless：绝不误解锁
        shifted = [
            SimpleNamespace(label="cards", box=[20, 884, 140, 240], score=0.95),
            SimpleNamespace(label="useless", box=box1, score=0.95),
            SimpleNamespace(label="cards", box=[400, 884, 140, 240], score=0.95),
            SimpleNamespace(label="cards", box=[560, 884, 140, 240], score=0.95),
        ]
        action._release_unusable_paired_card(shifted)
        action._release_unusable_paired_card(shifted)
        self.assertIsNotNone(action._paired_card)
        self.assertNotIn("A", action._sequence_before_failed)

        # 手牌数量与几何未变，原框连续两帧为 useless：解除锁定并写入 _sequence_before_failed
        intact = [
            SimpleNamespace(label="cards", box=box0, score=0.95),
            SimpleNamespace(label="useless", box=box1, score=0.95),
            SimpleNamespace(label="cards", box=box2, score=0.95),
        ]
        action._release_unusable_paired_card(intact)
        action._release_unusable_paired_card(intact)
        self.assertIsNone(action._paired_card)
        self.assertIn("A", action._sequence_before_failed)

        # _recover_paired_drink 回调绝不直接调 _read_turn_count
        action._paired_card = {"key": "B"}
        action._last_turn_count = 3
        action._is_drink_detail_open = lambda *_: False
        action._is_battle_end = lambda *_a, **_k: False
        action._read_turn_count = lambda *_a: self.fail("_recover_paired_drink 不得驱动 _read_turn_count")
        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            run_recognition=lambda node, *_a, **_k: SimpleNamespace(hit=node.endswith("SkipRound")),
        )
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), patch.object(COMMON.time, "sleep"):
            action._recover_paired_drink(ctx)
        self.assertIsNone(action._paired_card)
        self.assertIn("B", action._sequence_before_failed)

        # 用饮前手牌原本已有 1 张 useless 牌（不在 _hif_hand_boxes 内）：原 3 张可出牌未移位且锁定槽变 useless，2 帧即解锁不拖 15s
        action._sequence_before_failed.clear()
        action._hif_hand_boxes = (box0, box1, box2)
        self.assertTrue(action._prepare_sequence_before(None, {"type": "play", "key": "A", "box": box1}))
        with_preexisting_useless = [
            SimpleNamespace(label="cards", box=box0, score=0.95),
            SimpleNamespace(label="useless", box=box1, score=0.95),
            SimpleNamespace(label="cards", box=box2, score=0.95),
            SimpleNamespace(label="useless", box=[590, 884, 120, 240], score=0.95),
        ]
        action._release_unusable_paired_card(with_preexisting_useless)
        action._release_unusable_paired_card(with_preexisting_useless)
        self.assertIsNone(action._paired_card)
        self.assertIn("A", action._sequence_before_failed)

    def test_grace_reentry_records_pending_timing_and_hud_dedup_preventing_double_drink(self):
        from extensions.hif import hud_vision as hv

        PRODUCE._hif_recovery.reset(None)
        self.addCleanup(PRODUCE._hif_recovery.reset, None)

        def make_b_level_action():
            act = PRODUCE.ProduceHIF__ProduceCardsAuto()
            act.hif_battle_number = 2
            act._drink_catalog_by_key = {
                COMMON._hif_drink_name_key(n): n for n in ("初星水", "初星黒酢")
            }
            act._drink_default_timing = {"mode": "remaining_turn", "turn": 4}
            act._wait_for_drink_list_stable = lambda *_a, **_k: True
            act._battle_drink_boxes = lambda *_a, **_k: [[0, 0, 20, 20], [40, 0, 20, 20]]
            act._open_drink_detail = lambda *_a, **_k: True
            act._use_drink = lambda *_a: True
            act._wait_for_battle_drink_return = lambda *_a: False
            return act

        ctx = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                    wait=lambda: SimpleNamespace(get=lambda: object()))),
            ),
            run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False),
        )

        # 1) 定时用饮 B 级宽限超时 -> _record_pending_drink_used 同步补写计数与 _drink_attempted_triggers，重入绝不双喝
        act1 = make_b_level_action()
        act1._read_battle_drink_identity = lambda *_a: ("初星水", "初星水")
        with patch.object(COMMON, "_hif_observe_result", return_value=False), \
             patch.object(COMMON, "save_debug_png", return_value=False), \
             patch.object(COMMON.time, "sleep", return_value=None):
            with self.assertRaises(PRODUCE.HifDrinkFlowError) as raised:
                act1._process_battle_drink_timing(ctx, 4)
        self.assertNotIsInstance(raised.exception, COMMON.HifBattleFatalError)
        self.assertEqual(PRODUCE._hif_recovery.pending, "用饮:初星水")
        PRODUCE._hif_recovery.pending = None
        self.assertTrue(act1._record_pending_drink_used("初星水"))
        session1 = act1._export_battle_drink_session()
        reentered1 = make_b_level_action()
        reentered1._restore_battle_drink_session(session1)
        reentered1._consume_battle_drinks = lambda *_a, **_k: self.fail("宽限重入同回合定时饮料绝不可双喝")
        self.assertEqual(reentered1._drink_used_counts, {"初星水": 1})
        self.assertFalse(reentered1._process_battle_drink_timing(ctx, 4))

        # 2) HUD 用饮（显式 max_uses_per_turn=1）B 级宽限超时 -> _record_pending_drink_used 同步补写 _drink_hud_attempted，重入绝不双喝
        act2 = make_b_level_action()
        act2._read_battle_drink_identity = lambda *_a: ("初星黒酢", "初星黒酢")
        hud_rule = {
            "id": "dr_grace",
            "name": "初星黒酢",
            "conditions": [{"metric": "stamina", "op": "<=", "value": 20}],
            "max_uses_per_turn": 1,
        }
        act2._register_hud_drink_rule(hud_rule)
        snap = hv.BattleHudSnapshot(remaining_turns=5, stamina=10)
        with patch.object(COMMON, "_hif_observe_result", return_value=False), \
             patch.object(COMMON, "save_debug_png", return_value=False), \
             patch.object(COMMON.time, "sleep", return_value=None):
            with self.assertRaises(PRODUCE.HifDrinkFlowError) as raised2:
                act2._process_hud_drink_rules(ctx, snap)
        self.assertNotIsInstance(raised2.exception, COMMON.HifBattleFatalError)
        PRODUCE._hif_recovery.pending = None
        self.assertTrue(act2._record_pending_drink_used("用饮:初星黒酢"))
        session2 = act2._export_battle_drink_session()
        reentered2 = make_b_level_action()
        reentered2._register_hud_drink_rule(hud_rule)
        reentered2._restore_battle_drink_session(session2)
        reentered2._consume_battle_drinks = lambda *_a, **_k: self.fail("宽限重入同回合 HUD 饮料绝不可双喝")
        self.assertIn((0, 5, "dr_grace"), reentered2._drink_hud_attempted)
        self.assertFalse(reentered2._process_hud_drink_rules(ctx, snap))

        # 3) boxes is None 未挂 pending 退出时清理 _pending_drink_dedup，绝不残留误写去重集
        act3 = make_b_level_action()
        act3._battle_drink_boxes = lambda *_a, **_k: None
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(act3._process_battle_drink_timing(ctx, 4))
        self.assertIsNone(getattr(act3, "_pending_drink_dedup", None))

    def test_v2_multi_first_battle_rules_use_union_limit_and_enforce_each_rule_cap(self):
        from extensions.hif import hud_vision as hv

        # 1) 规则 1(remaining_turn=6, limit=1) + 规则 2(hud_condition, limit=2)：瓶级取 max=2，且各自严守本条限次
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action.hif_battle_number = 1
        action._drink_catalog_by_key = {COMMON._hif_drink_name_key("初星黒酢"): "初星黒酢"}
        action._apply_strategy_v2_drinks(
            {
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "r_t6",
                        "drink_id": 7,
                        "drink_name": "初星黒酢",
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "first_battle_enabled": True,
                        "second_battle_enabled": True,
                        "first_battle_max_uses": 1,
                    },
                    {
                        "id": "r_hud",
                        "drink_id": 7,
                        "drink_name": "初星黒酢",
                        "trigger": "hud_condition",
                        "conditions": [{"metric": "stamina", "op": "<=", "value": 20}],
                        "first_battle_enabled": True,
                        "second_battle_enabled": True,
                        "first_battle_max_uses": 2,
                    },
                ],
            },
            drink_id_to_name={7: "初星黒酢"},
        )
        self.assertEqual(action._drink_first_battle_limits["初星黒酢"], 2)

        inventory = ["初星黒酢", "初星黒酢", "初星黒酢"]
        selected = [0]
        action._battle_drink_boxes = lambda _c: [[i * 40, 0, 20, 20] for i in range(len(inventory))]
        action._open_drink_detail = lambda _c, pos, _l: (selected.__setitem__(0, pos[0] // 40) or True)
        action._read_battle_drink_identity = lambda _c: (inventory[selected[0]], inventory[selected[0]])
        action._use_drink = lambda _c: inventory.pop(selected[0]) is not None
        action._close_drink_detail = lambda _c: True
        action._wait_for_battle_drink_return = lambda _c: True
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))

        # Turn 6 命中 r_t6(limit=1)：持有 3 瓶也只喝 1 瓶
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._process_battle_drink_timing(ctx, 6))
        self.assertEqual(action._drink_used_counts, {"初星黒酢": 1})
        self.assertEqual(len(inventory), 2)

        # Turn 5 命中 r_hud(limit=2)：不被 r_t6 的 limit=1 误杀，允许再喝第 2 瓶
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=5, stamina=10)))
        self.assertEqual(action._drink_used_counts, {"初星黒酢": 2})
        # Turn 4 已达 r_hud limit=2：不再喝第 3 瓶
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(action._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=4, stamina=10)))
        self.assertEqual(len(inventory), 1)

        # 2) 规则 1(limit=0) + 规则 2(limit=-1 无限)：瓶级取并集上界 -1，绝不被 0 误杀
        action2 = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action2.profession = "集中"
        action2.hif_battle_number = 1
        action2._apply_strategy_v2_drinks(
            {
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "r0", "drink_id": 7, "drink_name": "初星黒酢", "trigger": "remaining_turn", "turn": 6,
                     "first_battle_enabled": True, "second_battle_enabled": True, "first_battle_max_uses": 0},
                    {"id": "ru", "drink_id": 7, "drink_name": "初星黒酢", "trigger": "hud_condition",
                     "conditions": [{"metric": "stamina", "op": "<=", "value": 20}],
                     "first_battle_enabled": True, "second_battle_enabled": True, "first_battle_max_uses": -1},
                ],
            },
            drink_id_to_name={7: "初星黒酢"},
        )
        self.assertEqual(action2._drink_first_battle_limits["初星黒酢"], -1)
        self.assertFalse(action2._battle_drink_limit_reached("初星黒酢"))
        self.assertEqual(action2._due_battle_drink_names(6), [])


class HudDrinkUncappedPerTurnTest(unittest.TestCase):
    """回归：条件用饮 max_uses_per_turn 省略（0 = 不限）与显式限次及弹窗恢复链路契约。"""

    @staticmethod
    def _make_hud_action(rule: dict, drink_id_to_name: dict[int, str], card_id_to_key: dict[int, str] | None = None):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action.hif_battle_number = 2
        action._drinks_unavailable = False
        action._drink_disabled_names = set()
        action._drink_second_battle_disabled = set()
        action._drink_used_counts = {}
        action._drink_absent_names = set()
        action._drink_hud_attempted = set()
        action._drink_rule_turn_key = None
        action._drink_rule_turn_uses = {}
        action._drink_turn_cap_carryover = {}
        action._drink_turn_cap_carryover_rollovers = {}
        action._last_turn_count = 5
        action._drink_catalog_by_key = {
            COMMON._hif_drink_name_key(name): name for name in drink_id_to_name.values()
        }
        action._apply_strategy_v2_drinks(
            {"default_timing": {"mode": "never"}, "battle_rules": [rule]},
            drink_id_to_name=drink_id_to_name,
            card_id_to_key=card_id_to_key or {},
        )
        return action

    @staticmethod
    def _wire_bar(action, inventory: list[str]):
        scans = [0]
        selected = [0]
        drank: list[str] = []

        def fake_boxes(_c):
            scans[0] += 1
            return [[i * 40, 0, 20, 20] for i in range(len(inventory))]

        def fake_use(_c, **_k):
            name = inventory.pop(selected[0])
            drank.append(name)
            return True

        action._battle_drink_boxes = fake_boxes
        action._open_drink_detail = lambda _c, pos, _l: (selected.__setitem__(0, pos[0] // 40) or True)
        action._read_battle_drink_identity = lambda _c: (inventory[selected[0]], inventory[selected[0]])
        action._use_drink = fake_use
        action._close_drink_detail = lambda _c: True
        action._wait_for_battle_drink_return = lambda _c: True
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._drink_prescreen_image = lambda _c: None
        return drank, scans

    def test_uncapped_hud_drink_consumes_two_bottles_in_same_turn_then_stops_without_empty_rescan(self):
        from extensions.hif import hud_vision as hv

        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        snap = hv.BattleHudSnapshot(remaining_turns=5, stamina=10, stamina_max=40)

        # 1a) 持 2 瓶目标饮（0 = 不限）且条件持续满足：同回合连喝 2 瓶（2->1->0），第 3 次零空扫
        action = self._make_hud_action(
            {
                "id": "dr_uncapped_2",
                "drink_id": 7,
                "trigger": "hud_condition",
                "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
            },
            {7: "初星黒酢"},
        )
        inventory = ["初星黒酢", "初星黒酢"]
        drank, scans = self._wire_bar(action, inventory)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._process_hud_drink_rules(ctx, snap))
            self.assertEqual(drank, ["初星黒酢"])
            self.assertEqual(action._drink_rule_turn_uses.get("dr_uncapped_2"), 1)
            self.assertNotIn((0, 5, "dr_uncapped_2"), action._drink_hud_attempted)
            self.assertEqual(action._drink_turn_cap_carryover, {})

            self.assertTrue(action._process_hud_drink_rules(ctx, snap))
            self.assertEqual(drank, ["初星黒酢", "初星黒酢"])
            self.assertEqual(action._drink_rule_turn_uses.get("dr_uncapped_2"), 2)
            self.assertTrue(action._drinks_unavailable)
            scans_after_empty = scans[0]

            self.assertFalse(action._process_hud_drink_rules(ctx, snap))
            self.assertEqual(scans[0], scans_after_empty)

        # 1b) 持 2 瓶目标饮 + 1 瓶杂饮（栏不空）：连喝 2 瓶后扫到杂饮确认缺饮并锁本回合，第 4 次零空扫
        action_mix = self._make_hud_action(
            {
                "id": "dr_uncapped_mix",
                "drink_id": 7,
                "trigger": "hud_condition",
                "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
            },
            {7: "初星黒酢", 8: "烏龍茶"},
        )
        inv_mix = ["初星黒酢", "烏龍茶", "初星黒酢"]
        drank_mix, scans_mix = self._wire_bar(action_mix, inv_mix)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action_mix._process_hud_drink_rules(ctx, snap))
            self.assertTrue(action_mix._process_hud_drink_rules(ctx, snap))
            self.assertEqual(drank_mix, ["初星黒酢", "初星黒酢"])
            self.assertEqual(inv_mix, ["烏龍茶"])
            self.assertNotIn((0, 5, "dr_uncapped_mix"), action_mix._drink_hud_attempted)

            # 第 3 次确认剩余仅为杂饮：used=False 且 completed=True -> 写缺饮与 attempted
            self.assertFalse(action_mix._process_hud_drink_rules(ctx, snap))
            self.assertIn("初星黒酢", action_mix._drink_absent_names)
            self.assertIn((0, 5, "dr_uncapped_mix"), action_mix._drink_hud_attempted)
            scans_locked = scans_mix[0]

            # 第 4 次彻底零空扫
            self.assertFalse(action_mix._process_hud_drink_rules(ctx, snap))
            self.assertEqual(scans_mix[0], scans_locked)

        # 1c) 瞬时读栏失败（completed=False）不锁 attempted；视觉预筛跳过杂饮（completed=True）锁 attempted 且不误写缺饮
        action_vis = self._make_hud_action(
            {
                "id": "dr_uncapped_vis",
                "drink_id": 7,
                "trigger": "hud_condition",
                "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
            },
            {7: "初星黒酢", 8: "烏龍茶"},
        )
        action_vis._wait_for_drink_list_stable = lambda *_a, **_k: True
        action_vis._battle_drink_boxes = lambda *_a, **_k: None
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(action_vis._process_hud_drink_rules(ctx, snap))
        self.assertEqual(action_vis._drink_hud_attempted, set())

        action_vis._battle_drink_boxes = lambda *_a, **_k: [[27, 1165, 70, 70]]
        action_vis._drink_prescreen_image = lambda *_a, **_k: object()
        action_vis._prescreen_battle_drink_slot = lambda *_a, **_k: {
            "matched_name": "烏龍茶",
            "score": 0.97,
            "margin": 0.25,
            "reason": "non_target_high_conf",
            "can_skip": True,
        }
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(action_vis._process_hud_drink_rules(ctx, snap))
        self.assertEqual(action_vis._drink_absent_names, set())
        self.assertIn((0, 5, "dr_uncapped_vis"), action_vis._drink_hud_attempted)

    def test_uncapped_hud_drink_stops_when_hud_or_hand_condition_becomes_unmet(self):
        from extensions.hif import hud_vision as hv

        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))

        # 2a) 喝完第 1 瓶后 HUD 条件（手牌张数 <= 3）不再满足 -> 第 2 瓶不喝；同回合重新满足后仍可喝第 2 瓶
        action_hud = self._make_hud_action(
            {
                "id": "dr_hand_count",
                "drink_id": 14,
                "trigger": "hud_condition",
                "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 3}],
            },
            {14: "センブリソーダ"},
        )
        inv_hud = ["センブリソーダ", "センブリソーダ"]
        drank_hud, _ = self._wire_bar(action_hud, inv_hud)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(
                action_hud._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=5, hand_card_count=3))
            )
            self.assertEqual(drank_hud, ["センブリソーダ"])
            self.assertNotIn((0, 5, "dr_hand_count"), action_hud._drink_hud_attempted)

            # 抽牌后手牌涨至 5 张，条件不再满足 -> 不喝第 2 瓶
            self.assertFalse(
                action_hud._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=5, hand_card_count=5))
            )
            self.assertEqual(drank_hud, ["センブリソーダ"])
            self.assertEqual(len(inv_hud), 1)
            self.assertNotIn((0, 5, "dr_hand_count"), action_hud._drink_hud_attempted)

            # 同回合出牌把手牌打回 3 张 -> 未锁 attempted，可继续喝第 2 瓶
            self.assertTrue(
                action_hud._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=5, hand_card_count=3))
            )
            self.assertEqual(drank_hud, ["センブリソーダ", "センブリソーダ"])
            self.assertEqual(inv_hud, [])

        # 2b) 喝完第 1 瓶后手牌条件（hand_excludes_card_ids 不含 脚光+）不再满足 -> 第 2 瓶不喝
        action_hand = self._make_hud_action(
            {
                "id": "dr_kurozu_hand",
                "drink_id": 7,
                "trigger": "hud_condition",
                "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                "hand_excludes_card_ids": [762],
                "retrieve_card_ids": [762],
            },
            {7: "初星黒酢"},
            {762: "脚光+"},
        )
        inv_hand = ["初星黒酢", "初星黒酢"]
        drank_hand, _ = self._wire_bar(action_hand, inv_hand)
        snap5 = hv.BattleHudSnapshot(remaining_turns=5)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(
                action_hand._process_hud_drink_rules(
                    ctx,
                    snap5,
                    identified=[{"key": "存在感+", "box": [20, 884, 150, 240]}],
                    full_hand_info=({"存在感+"}, False),
                )
            )
            self.assertEqual(drank_hand, ["初星黒酢"])
            self.assertNotIn((0, 5, "dr_kurozu_hand"), action_hand._drink_hud_attempted)

            # 取回 脚光+ 入手后手牌条件不再满足 -> 第 2 瓶不喝
            self.assertFalse(
                action_hand._process_hud_drink_rules(
                    ctx,
                    snap5,
                    identified=[{"key": "存在感+", "box": [20, 884, 150, 240]}, {"key": "脚光+", "box": [200, 884, 150, 240]}],
                    full_hand_info=({"存在感+", "脚光+"}, False),
                )
            )
            self.assertEqual(drank_hand, ["初星黒酢"])
            self.assertEqual(len(inv_hand), 1)

    def test_capped_hud_drink_max_uses_per_turn_1_locks_same_turn_strictly(self):
        from extensions.hif import hud_vision as hv

        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        action = self._make_hud_action(
            {
                "id": "dr_cap1",
                "drink_id": 7,
                "trigger": "hud_condition",
                "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
                "max_uses_per_turn": 1,
            },
            {7: "初星黒酢"},
        )
        inv = ["初星黒酢", "初星黒酢"]
        drank, scans = self._wire_bar(action, inv)
        snap5 = hv.BattleHudSnapshot(remaining_turns=5, stamina=10, stamina_max=40)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._process_hud_drink_rules(ctx, snap5))
            self.assertEqual(drank, ["初星黒酢"])
            self.assertEqual(action._drink_rule_turn_uses.get("dr_cap1"), 1)
            self.assertIn((0, 5, "dr_cap1"), action._drink_hud_attempted)
            scans_after_first = scans[0]

            # 同回合严格锁死，不再触碰饮料栏
            self.assertFalse(action._process_hud_drink_rules(ctx, snap5))
            self.assertEqual(drank, ["初星黒酢"])
            self.assertEqual(scans[0], scans_after_first)

            # 换回合 T4 清零计数并解除本回合锁定，喝第 2 瓶
            action._last_turn_count = 4
            snap4 = hv.BattleHudSnapshot(remaining_turns=4, stamina=10, stamina_max=40)
            self.assertTrue(action._process_hud_drink_rules(ctx, snap4))
            self.assertEqual(drank, ["初星黒酢", "初星黒酢"])
            self.assertIn((0, 4, "dr_cap1"), action._drink_hud_attempted)

    def test_pending_drink_dedup_recovery_path_uncapped_vs_capped(self):
        from extensions.hif import hud_vision as hv

        PRODUCE._hif_recovery.reset(None)
        self.addCleanup(PRODUCE._hif_recovery.reset, None)

        ctx = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                    wait=lambda: SimpleNamespace(get=lambda: object()))),
            ),
            run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False),
        )
        snap5 = hv.BattleHudSnapshot(remaining_turns=5, stamina=10, stamina_max=40)

        # 4a) 选卡型条件用饮（初星黒酢）在 0 = 不限下经弹窗 B 级超时恢复提交：绝不误锁 attempted，同回合可喝第 2 瓶
        uncapped_rule = {
            "id": "dr_kurozu_uncapped",
            "drink_id": 7,
            "trigger": "hud_condition",
            "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
            "retrieve_card_ids": [762],
        }
        act_uncap = self._make_hud_action(uncapped_rule, {7: "初星黒酢"}, {762: "脚光+"})
        inv_uncap = ["初星黒酢", "初星黒酢"]
        self._wire_bar(act_uncap, inv_uncap)
        act_uncap._wait_for_battle_drink_return = lambda _c: False

        with patch.object(COMMON, "_hif_observe_result", return_value=False), \
             patch.object(COMMON, "save_debug_png", return_value=False), \
             patch.object(COMMON.time, "sleep", return_value=None):
            with self.assertRaises(PRODUCE.HifDrinkFlowError) as raised_u:
                act_uncap._process_hud_drink_rules(ctx, snap5)
        self.assertNotIsInstance(raised_u.exception, COMMON.HifBattleFatalError)
        self.assertEqual(PRODUCE._hif_recovery.pending, "用饮:初星黒酢")
        self.assertEqual(act_uncap._pending_drink_dedup, ("hud", (0, 5, "dr_kurozu_uncapped")))
        self.assertIsNone(act_uncap._pending_drink_turn_meta["max_uses_per_turn"])
        PRODUCE._hif_recovery.pending = None

        self.assertTrue(act_uncap._record_pending_drink_used("用饮:初星黒酢"))
        self.assertEqual(act_uncap._drink_used_counts.get("初星黒酢"), 1)
        self.assertEqual(act_uncap._drink_rule_turn_uses.get("dr_kurozu_uncapped"), 1)
        self.assertNotIn((0, 5, "dr_kurozu_uncapped"), act_uncap._drink_hud_attempted)
        self.assertIsNone(getattr(act_uncap, "_pending_drink_dedup", None))
        self.assertIsNone(getattr(act_uncap, "_pending_drink_turn_meta", None))

        # 会话导出恢复重入同回合 T5：条件仍满足且余 1 瓶，可继续喝第 2 瓶
        sess_u = act_uncap._export_battle_drink_session()
        reentered_u = self._make_hud_action(uncapped_rule, {7: "初星黒酢"}, {762: "脚光+"})
        reentered_u._restore_battle_drink_session(sess_u)
        drank_u2, scans_u2 = self._wire_bar(reentered_u, inv_uncap)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(reentered_u._process_hud_drink_rules(ctx, snap5))
            self.assertEqual(drank_u2, ["初星黒酢"])
            self.assertEqual(reentered_u._drink_used_counts.get("初星黒酢"), 2)
            self.assertTrue(reentered_u._drinks_unavailable)
            scans_done = scans_u2[0]
            self.assertFalse(reentered_u._process_hud_drink_rules(ctx, snap5))
            self.assertEqual(scans_u2[0], scans_done)

        # 4b) 同上链路设 max_uses_per_turn=1：经恢复提交正确锁死 attempted，同回合重入不再喝第 2 瓶
        cap1_rule = {
            "id": "dr_kurozu_cap1",
            "drink_id": 7,
            "trigger": "hud_condition",
            "conditions": [{"metric": "stamina_pct", "op": "<=", "value": 50}],
            "retrieve_card_ids": [762],
            "max_uses_per_turn": 1,
        }
        act_cap1 = self._make_hud_action(cap1_rule, {7: "初星黒酢"}, {762: "脚光+"})
        inv_cap1 = ["初星黒酢", "初星黒酢"]
        self._wire_bar(act_cap1, inv_cap1)
        act_cap1._wait_for_battle_drink_return = lambda _c: False

        with patch.object(COMMON, "_hif_observe_result", return_value=False), \
             patch.object(COMMON, "save_debug_png", return_value=False), \
             patch.object(COMMON.time, "sleep", return_value=None):
            with self.assertRaises(PRODUCE.HifDrinkFlowError) as raised_c:
                act_cap1._process_hud_drink_rules(ctx, snap5)
        self.assertNotIsInstance(raised_c.exception, COMMON.HifBattleFatalError)
        PRODUCE._hif_recovery.pending = None

        self.assertTrue(act_cap1._record_pending_drink_used("用饮:初星黒酢"))
        self.assertEqual(act_cap1._drink_used_counts.get("初星黒酢"), 1)
        self.assertEqual(act_cap1._drink_rule_turn_uses.get("dr_kurozu_cap1"), 1)
        self.assertIn((0, 5, "dr_kurozu_cap1"), act_cap1._drink_hud_attempted)

        sess_c = act_cap1._export_battle_drink_session()
        reentered_c = self._make_hud_action(cap1_rule, {7: "初星黒酢"}, {762: "脚光+"})
        reentered_c._restore_battle_drink_session(sess_c)
        reentered_c._consume_battle_drinks = lambda *_a, **_k: self.fail("max_uses_per_turn=1 恢复重入同回合不得再喝")
        self.assertIn((0, 5, "dr_kurozu_cap1"), reentered_c._drink_hud_attempted)
        self.assertFalse(reentered_c._process_hud_drink_rules(ctx, snap5))


if __name__ == "__main__":
    unittest.main()
