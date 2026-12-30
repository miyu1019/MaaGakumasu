"""本战饮料 max_uses_per_turn 跨回合续喝（Carryover）与补丁 A/B/C 专项回归测试。"""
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

from extensions.hif import hud_vision as hv  # noqa: E402
from extensions.hif import strategy_v2  # noqa: E402
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
PRODUCE = _MODS["produce"]

COMMON.STRATEGY_V2_CONFIG_PATH = str(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json")
_CAT = strategy_v2.load_catalog()
SENBURI_ID = next(did for did, name in _CAT.drink_id_to_name.items() if name == "センブリソーダ")
BOOST_ID = next(did for did, name in _CAT.drink_id_to_name.items() if name == "ブーストエキス")
HATSUBOSHI_YU_ID = next(did for did, name in _CAT.drink_id_to_name.items() if name == "初星湯")


def _make_ctx():
    return NS(
        tasker=NS(
            stopping=False,
            controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
            ),
        ),
        run_recognition=lambda *_a, **_k: NS(hit=False),
    )


def _card(key: str, x: int = 10, *, upgraded: bool = True, customized: bool = False) -> dict:
    return {
        "key": key,
        "box": [x, 884, 150, 240],
        "conf": 0.95,
        "upgraded": upgraded,
        "customized": customized,
        "custom_count": 0,
        "playable": True,
        "yolo_label": "cards",
    }


def _make_action(*, battle_number: int = 2, turn: int = 6):
    act = PRODUCE.ProduceHIF__ProduceCardsAuto()
    act._load_config("集中")
    act._load_hif_battle_drink_policy()
    act._reset_hif_recognition()
    act.hif_battle_number = battle_number
    act._last_turn_count = turn
    act._extra_turn_read_confirmed = True
    act._pending_extra_turns = 0
    act._extra_rollover_reserve = None
    act._extra_rollover_seen = None
    act._rollover_epoch = 0
    act._turn_epoch = 0
    act._pending_drink_turn_delta = 0
    act._battle_confirmed_plays = 0
    act._drink_used_counts = {}
    act._drink_attempted_triggers = set()
    act._drink_hud_attempted = set()
    act._drink_absent_names = set()
    act._drink_imported_names = []
    act._drink_specific_timings = {}
    act._drink_timing_rules = {}
    act._drink_disabled_names = set()
    act._drink_default_timing = {"mode": "never"}
    act._drink_first_battle_policy = {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1}
    act._drink_first_battle_limits = {}
    act._drink_first_battle_enabled = {}
    act._drink_second_battle_disabled = set()
    act._drink_hud_rules = []
    act._drink_rule_turn_key = None
    act._drink_rule_turn_uses = {}
    act._drink_turn_cap_carryover = {}
    act._drink_turn_cap_carryover_rollovers = {}
    act._pending_drink_turn_meta = None
    act._drinks_unavailable = False
    act._drinks_empty_battle_number = None
    act._drink_catalog_by_key = {
        COMMON._hif_drink_name_key(n): n for n in _CAT.drink_id_to_name.values()
    }
    return act


def _wire_drink_bar(act, bottles: list[str], *, open_ok=None, read_override=None):
    """挂载可控模拟饮料栏：支持按槽位点击、开详情、读名、用饮补位与计数追踪。"""
    consumed: list[str] = []
    scan_calls = [0]
    selected = [0]

    def _boxes(_ctx, *_a):
        return [[27 + i * 84, 1165, 70, 70] for i in range(len(bottles))]

    def _stable(*_a, **_k):
        if _k.get("expected_count") is None:
            scan_calls[0] += 1
        return True

    def _open(_ctx, pos, _label):
        idx = max(0, min(len(bottles) - 1, (pos[0] - 27) // 84)) if bottles else 0
        selected[0] = idx
        if callable(open_ok):
            return bool(open_ok(idx, list(bottles)))
        return True

    def _read(_ctx):
        idx = selected[0]
        if callable(read_override):
            return read_override(idx, list(bottles))
        if 0 <= idx < len(bottles):
            return bottles[idx], bottles[idx]
        return None, ""

    def _use(_ctx, **_k):
        idx = selected[0]
        drank = bottles.pop(idx)
        consumed.append(drank)
        return True

    act._wait_for_drink_list_stable = _stable
    act._battle_drink_boxes = _boxes
    act._wait_for_battle_drink_return = lambda _c: True
    act._open_drink_detail = _open
    act._read_battle_drink_identity = _read
    act._use_drink = _use
    act._close_drink_detail = lambda _c: True
    act._drink_prescreen_image = lambda _c: None
    act._is_drink_detail_open = lambda _c, _img: False
    act._drink_screencap = lambda _c: object()
    return consumed, scan_calls


class BattleDrinkTurnCarryoverTest(unittest.TestCase):
    def setUp(self):
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        PRODUCE._hif_recovery.reset(None)

    def test_01_run2_repro_two_senburi_carryover_t6_to_t5_and_clean_closeout_t4(self):
        """场景①：Run #2 实机复现（2 瓶 センブリソーダ，remaining_turn=6 + cap=1），T6→T5 续喝，单瓶+杂瓶 T5 扫空后 T4 零重扫。"""
        ctx = _make_ctx()

        # 1a. 2 瓶 センブリソーダ：T6 喝第 1 瓶，同回合不双喝；T5 续喝第 2 瓶并清 carryover；T4 零扫描
        act = _make_action(battle_number=2, turn=6)
        act._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "dr_14",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "max_uses_per_turn": 1,
                    }
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles = ["センブリソーダ", "センブリソーダ"]
        consumed, scans = _wire_drink_bar(act, bottles)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act._process_battle_drink_timing(ctx, 6))
            self.assertEqual(consumed, ["センブリソーダ"])
            self.assertEqual(act._drink_turn_cap_carryover, {"dr_14": (0, 6)})
            # 同回合 T6 再次检查绝不连喝第 2 瓶
            self.assertFalse(act._process_battle_drink_timing(ctx, 6))
            self.assertEqual(consumed, ["センブリソーダ"])
            # 即使清空同回合去重键，单回合计数与 origin 仍双重拦住 T6 第 2 瓶
            act._drink_attempted_triggers.clear()
            self.assertFalse(act._process_battle_drink_timing(ctx, 6))
            self.assertEqual(consumed, ["センブリソーダ"])

            # T5 续喝第 2 瓶并干净收口（1 -> 0）
            act._last_turn_count = 5
            self.assertTrue(act._process_battle_drink_timing(ctx, 5))
            self.assertEqual(consumed, ["センブリソーダ", "センブリソーダ"])
            self.assertEqual(bottles, [])
            self.assertEqual(act._drink_turn_cap_carryover, {})
            self.assertTrue(act._drinks_unavailable)

            # T4-T1 零扫描
            scans_after_t5 = scans[0]
            for rem in (4, 3, 2, 1):
                act._last_turn_count = rem
                self.assertFalse(act._process_battle_drink_timing(ctx, rem))
            self.assertEqual(scans[0], scans_after_t5)

        # 1b. 仅 1 瓶 センブリソーダ + 1 瓶 ブーストエキス：T6 喝 センブリ(2→1) 挂 carryover，
        # T5 扫完确认无第 2 瓶后干净移除 carryover，T4-T1 不再重扫
        act_one = _make_action(battle_number=2, turn=6)
        act_one._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "dr_14",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "max_uses_per_turn": 1,
                    }
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_one = ["センブリソーダ", "ブーストエキス"]
        consumed_one, scans_one = _wire_drink_bar(act_one, bottles_one)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_one._process_battle_drink_timing(ctx, 6))
            self.assertEqual(consumed_one, ["センブリソーダ"])
            self.assertEqual(act_one._drink_turn_cap_carryover, {"dr_14": (0, 6)})

            act_one._last_turn_count = 5
            self.assertFalse(act_one._process_battle_drink_timing(ctx, 5))
            self.assertEqual(act_one._drink_turn_cap_carryover, {})
            scans_at_t5 = scans_one[0]

            for rem in (4, 3, 2, 1):
                act_one._last_turn_count = rem
                self.assertFalse(act_one._process_battle_drink_timing(ctx, rem))
            self.assertEqual(scans_one[0], scans_at_t5)

    def test_02_uncapped_rules_preserve_exact_legacy_behavior(self):
        """场景②：未设 max_uses_per_turn 的普通规则行为 100% 保持原样，不写入 carryover、不引入多余扫描。"""
        ctx = _make_ctx()
        act = _make_action(battle_number=2, turn=6)
        act._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID, BOOST_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "dr_14_cap",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "max_uses_per_turn": 1,
                    },
                    {
                        "id": "dr_boost_uncapped",
                        "drink_id": BOOST_ID,
                        "trigger": "remaining_turn",
                        "turn": 6,
                    },
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles = ["センブリソーダ", "センブリソーダ"]
        consumed, _ = _wire_drink_bar(act, bottles)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act._process_battle_drink_timing(ctx, 6))
        self.assertEqual(consumed, ["センブリソーダ"])
        # 仅带上限的 dr_14_cap 进 carryover；未设上限的 dr_boost_uncapped 绝不进 carryover
        self.assertEqual(act._drink_turn_cap_carryover, {"dr_14_cap": (0, 6)})
        self.assertEqual(act._due_battle_drink_names(5, allow_catchup=True), ["センブリソーダ"])

        # 纯未设上限规则：T6 连喝 2 瓶，不产生 carryover；即使只剩非目标瓶，T5 也绝不重扫
        act2 = _make_action(battle_number=2, turn=6)
        act2._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [BOOST_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_boost_only", "drink_id": BOOST_ID, "trigger": "remaining_turn", "turn": 6},
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles2 = ["センブリソーダ"]
        _, scans2 = _wire_drink_bar(act2, bottles2)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(act2._process_battle_drink_timing(ctx, 6))
            self.assertEqual(act2._drink_turn_cap_carryover, {})
            scans_after_t6 = scans2[0]
            self.assertFalse(act2._process_battle_drink_timing(ctx, 5))
            self.assertEqual(scans2[0], scans_after_t6)

    def test_03_first_turn_with_max_uses_per_turn_carries_t1_to_t2_without_t1_double_use(self):
        """场景③：first_turn + max_uses_per_turn=1 持 2 瓶跨 T1→T2 续喝，且 T1 主循环首帧绝不二次触发。"""
        ctx = _make_ctx()
        act = _make_action(battle_number=2, turn=12)
        act._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "dr_first_cap1",
                        "drink_id": SENBURI_ID,
                        "trigger": "first_turn",
                        "max_uses_per_turn": 1,
                    }
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles = ["センブリソーダ", "センブリソーダ"]
        consumed, scans = _wire_drink_bar(act, bottles)

        with patch.object(COMMON.time, "sleep", return_value=None):
            # 开场 T1 (first_turn=True) 仅喝第 1 瓶
            self.assertTrue(act._process_battle_drink_timing(ctx, 12, first_turn=True))
            self.assertEqual(consumed, ["センブリソーダ"])
            self.assertEqual(act._drink_turn_cap_carryover, {"dr_first_cap1": (0, 12)})

            # 同回合 T1 主循环 (first_turn=False, turn=12) 绝不喝第 2 瓶、也不扫栏
            scans_t1 = scans[0]
            self.assertFalse(act._process_battle_drink_timing(ctx, 12, first_turn=False))
            self.assertEqual(consumed, ["センブリソーダ"])
            self.assertEqual(scans[0], scans_t1)

            # 同物理回合若因 初星湯 使 turn 12→13 (_turn_epoch=1, _rollover_epoch=0)，仍不得同回合二喝
            act._turn_epoch = 1
            act._last_turn_count = 13
            self.assertFalse(act._process_battle_drink_timing(ctx, 13, first_turn=False))
            self.assertEqual(consumed, ["センブリソーダ"])

            # 切至 T2 (epoch=0, turn=11) 续喝第 2 瓶并清 carryover
            act._turn_epoch = 0
            act._last_turn_count = 11
            self.assertTrue(act._process_battle_drink_timing(ctx, 11, first_turn=False))
            self.assertEqual(consumed, ["センブリソーダ", "センブリソーダ"])
            self.assertEqual(act._drink_turn_cap_carryover, {})

            # T3 零扫描
            scans_t2 = scans[0]
            self.assertFalse(act._process_battle_drink_timing(ctx, 10, first_turn=False))
            self.assertEqual(scans[0], scans_t2)

    def test_04_patch_a_open_failed_and_uncertain_preserve_carryover_while_all_skipped_closes_it(self):
        """场景④（补丁 A）：open_failed / 读名不明保留 carryover 供下回合重试；视觉预筛 all_skipped 安全收口。"""
        ctx = _make_ctx()

        # 4a. T5 弹窗打不开 (open_failed=True) -> 保留 carryover -> T4 补喝第 2 瓶
        act_open = _make_action(battle_number=2, turn=6)
        act_open._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_14", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 1}
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_open = ["センブリソーダ", "センブリソーダ"]
        fail_open = [False]
        consumed_open, _ = _wire_drink_bar(act_open, bottles_open, open_ok=lambda *_a: not fail_open[0])
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_open._process_battle_drink_timing(ctx, 6))
            self.assertEqual(act_open._drink_turn_cap_carryover, {"dr_14": (0, 6)})

            fail_open[0] = True
            act_open._last_turn_count = 5
            self.assertFalse(act_open._process_battle_drink_timing(ctx, 5))
            self.assertTrue(act_open._last_drink_scan_uncertain)
            self.assertEqual(act_open._drink_turn_cap_carryover, {"dr_14": (0, 6)})

            fail_open[0] = False
            act_open._last_turn_count = 4
            self.assertTrue(act_open._process_battle_drink_timing(ctx, 4))
            self.assertEqual(consumed_open, ["センブリソーダ", "センブリソーダ"])
            self.assertEqual(act_open._drink_turn_cap_carryover, {})

        # 4b. T5 读名不明 (uncertain=True) -> 保留 carryover -> T4 补喝第 2 瓶
        act_unc = _make_action(battle_number=2, turn=6)
        act_unc._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_14", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 1}
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_unc = ["センブリソーダ", "センブリソーダ"]
        unknown_read = [False]
        consumed_unc, _ = _wire_drink_bar(
            act_unc,
            bottles_unc,
            read_override=lambda idx, cur: (None, "") if unknown_read[0] else (cur[idx], cur[idx]),
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_unc._process_battle_drink_timing(ctx, 6))
            unknown_read[0] = True
            act_unc._last_turn_count = 5
            self.assertFalse(act_unc._process_battle_drink_timing(ctx, 5))
            self.assertTrue(act_unc._last_drink_scan_uncertain)
            self.assertEqual(act_unc._drink_turn_cap_carryover, {"dr_14": (0, 6)})

            unknown_read[0] = False
            act_unc._last_turn_count = 4
            self.assertTrue(act_unc._process_battle_drink_timing(ctx, 4))
            self.assertEqual(consumed_unc, ["センブリソーダ", "センブリソーダ"])
            self.assertEqual(act_unc._drink_turn_cap_carryover, {})

        # 4c. 轻量视觉预筛 all_skipped -> _last_drink_scan_uncertain=False -> 安全清 carryover，T4-T1 零重扫
        act_skip = _make_action(battle_number=2, turn=5)
        act_skip._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_14", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 1}
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        act_skip._drink_turn_cap_carryover = {"dr_14": (0, 6)}
        act_skip._drink_attempted_triggers.add((0, "remaining_turn", 6))
        quick_calls = [0]
        act_skip._can_merge_drink_bar_scan = lambda: True

        def _fake_quick(_c, _wanted):
            quick_calls[0] += 1
            return "all_skipped", [[27, 1165, 70, 70]], None

        act_skip._quick_prescreen_drink_bar = _fake_quick
        self.assertFalse(act_skip._process_battle_drink_timing(ctx, 5))
        self.assertFalse(act_skip._last_drink_scan_uncertain)
        self.assertEqual(act_skip._drink_turn_cap_carryover, {})
        self.assertEqual(quick_calls[0], 1)
        for rem in (4, 3, 2, 1):
            self.assertFalse(act_skip._process_battle_drink_timing(ctx, rem))
        self.assertEqual(quick_calls[0], 1)

        # 4d. T5 批内先喝 初星湯 触发 _stop_batch_on_turn_delta -> 不得误清 センブリソーダ 的 carryover
        act_yu = _make_action(battle_number=2, turn=5)
        act_yu._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [HATSUBOSHI_YU_ID, SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_yu_t5", "drink_id": HATSUBOSHI_YU_ID, "trigger": "remaining_turn", "turn": 5},
                    {"id": "dr_14", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 7, "max_uses_per_turn": 1},
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        act_yu._drink_attempted_triggers.add((0, "remaining_turn", 7))
        act_yu._drink_turn_cap_carryover = {"dr_14": (0, 7)}
        bottles_yu = ["初星湯", "センブリソーダ"]
        consumed_yu, _ = _wire_drink_bar(act_yu, bottles_yu)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_yu._process_battle_drink_timing(ctx, 5))
            self.assertEqual(consumed_yu, ["初星湯"])
            self.assertTrue(act_yu._last_drink_stopped_by_turn_delta)
            self.assertEqual(act_yu._drink_turn_cap_carryover, {"dr_14": (0, 7)})

            # 初星湯 5->6 (epoch=1)：仍可续喝 センブリソーダ
            act_yu._turn_epoch = 1
            act_yu._last_turn_count = 6
            self.assertTrue(act_yu._process_battle_drink_timing(ctx, 6))
            self.assertEqual(consumed_yu, ["初星湯", "センブリソーダ"])
            self.assertEqual(act_yu._drink_turn_cap_carryover, {})

    def test_05_patch_b_multi_rule_takeover_non_stacking_and_filter_drift_fix(self):
        """场景⑤（补丁 B）：同瓶 r_t6(cap=1)+r_t5(cap=1) 3~4 瓶绝不叠喝为 2；并验证多规则过滤漂移修复。"""
        ctx = _make_ctx()

        # 5a. r_t6(turn=6, cap=1) + r_t5(turn=5, cap=1)，持有 3 瓶 -> T6(1) -> T5(1, 清 r_t6) -> T4(1, 绝不 1+1=2)
        act = _make_action(battle_number=2, turn=6)
        act._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "r_t6", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 1},
                    {"id": "r_t5", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 5, "max_uses_per_turn": 1},
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles = ["センブリソーダ", "センブリソーダ", "センブリソーダ", "センブリソーダ"]
        consumed, _ = _wire_drink_bar(act, bottles)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act._process_battle_drink_timing(ctx, 6))
            self.assertEqual(len(consumed), 1)
            self.assertEqual(act._drink_turn_cap_carryover, {"r_t6": (0, 6)})

            act._last_turn_count = 5
            self.assertTrue(act._process_battle_drink_timing(ctx, 5))
            self.assertEqual(len(consumed), 2)
            # r_t5 接管后必须清除旧 r_t6 carryover
            self.assertEqual(act._drink_turn_cap_carryover, {"r_t5": (0, 5)})

            act._last_turn_count = 4
            self.assertTrue(act._process_battle_drink_timing(ctx, 4))
            self.assertEqual(len(consumed), 3)
            self.assertEqual(act._drink_turn_cap_carryover, {"r_t5": (0, 4)})

            act._last_turn_count = 3
            self.assertTrue(act._process_battle_drink_timing(ctx, 3))
            self.assertEqual(len(consumed), 4)
            self.assertEqual(act._drink_turn_cap_carryover, {})

        # 5b. 对抗注入：手动同时写入 r_t6 与 r_t5 两条 carryover，T4 配额取 max=1 而非求和 2
        act_adv = _make_action(battle_number=2, turn=4)
        act_adv._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "r_t6", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 1},
                    {"id": "r_t5", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 5, "max_uses_per_turn": 1},
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        act_adv._drink_attempted_triggers |= {(0, "remaining_turn", 6), (0, "remaining_turn", 5)}
        act_adv._drink_turn_cap_carryover = {"r_t6": (0, 6), "r_t5": (0, 5)}
        turn_caps, _ = act_adv._timing_batch_turn_limits(["センブリソーダ"], 4, False, allow_catchup=True)
        self.assertEqual(turn_caps, {"センブリソーダ": 1})
        bottles_adv = ["センブリソーダ", "センブリソーダ", "センブリソーダ"]
        consumed_adv, _ = _wire_drink_bar(act_adv, bottles_adv)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_adv._process_battle_drink_timing(ctx, 4))
        self.assertEqual(len(consumed_adv), 1)
        self.assertEqual(len(act_adv._drink_turn_cap_carryover), 1)

        # 5d. 同回合多规则非满额收口：r1(turn=6, cap=1)+r2(turn=6, cap=2) 批次上限 2，
        # 栏内仅 1 目标 + 1 非目标时 T6 完整清扫确认无余瓶，绝不误挂 r1 carryover 导致 T5 多扫
        act_subcap = _make_action(battle_number=2, turn=6)
        act_subcap._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "r_cap1", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 1},
                    {"id": "r_cap2", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 2},
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_subcap = ["センブリソーダ", "ブーストエキス"]
        consumed_subcap, scans_subcap = _wire_drink_bar(act_subcap, bottles_subcap)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_subcap._process_battle_drink_timing(ctx, 6))
            self.assertEqual(consumed_subcap, ["センブリソーダ"])
            self.assertEqual(act_subcap._drink_turn_cap_carryover, {})
            scans_after_t6 = scans_subcap[0]
            act_subcap._last_turn_count = 5
            self.assertFalse(act_subcap._process_battle_drink_timing(ctx, 5))
            self.assertEqual(scans_subcap[0], scans_after_t6)

        # 5c. 过滤漂移修复：本战 1 规则 A(limit=1 已耗尽, uncapped) 不得混入 matched 击穿规则 B(limit=2, cap=1)
        act_drift = _make_action(battle_number=1, turn=6)
        act_drift._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "r_exhausted_uncapped",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "first_battle_max_uses": 1,
                    },
                    {
                        "id": "r_active_capped",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "first_battle_max_uses": 2,
                        "max_uses_per_turn": 1,
                    },
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        act_drift._drink_used_counts = {"センブリソーダ": 1}
        turn_caps_d, _ = act_drift._timing_batch_turn_limits(["センブリソーダ"], 6, False, allow_catchup=True)
        self.assertEqual(turn_caps_d, {"センブリソーダ": 1})
        bottles_d = ["センブリソーダ", "センブリソーダ"]
        consumed_d, _ = _wire_drink_bar(act_drift, bottles_d)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_drift._process_battle_drink_timing(ctx, 6))
        self.assertEqual(len(consumed_d), 1)
        # 达到 first_battle_max_uses=2 上限后不留 carryover
        self.assertEqual(act_drift._drink_turn_cap_carryover, {})

    def test_06_extra_turn_epoch_rollover_carryover_and_hatsuboshi_yu_same_turn_guard(self):
        """场景⑥：追加回合 epoch 跳变跨回合续喝、同回合 初星湯 防二喝，以及会话导出恢复。"""
        ctx = _make_ctx()

        # 6a. remaining_turn=1 + cap=1，在 (0,1) 喝第 1 瓶后转入追加回合 (epoch=1, turn=2) 续喝第 2 瓶
        act = _make_action(battle_number=2, turn=1)
        act._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_t1", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 1, "max_uses_per_turn": 1}
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles = ["センブリソーダ", "センブリソーダ"]
        consumed, _ = _wire_drink_bar(act, bottles)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act._process_battle_drink_timing(ctx, 1))
            self.assertEqual(consumed, ["センブリソーダ"])
            self.assertEqual(act._drink_turn_cap_carryover, {"dr_t1": (0, 1)})

            # 模拟会话导出/恢复跨重入保持 carryover
            session = act._export_battle_drink_session()
            restored = _make_action(battle_number=2, turn=2)
            restored._apply_strategy_v2_drinks(
                {
                    "preferred_drink_ids": [SENBURI_ID],
                    "default_timing": {"mode": "never"},
                    "battle_rules": [
                        {"id": "dr_t1", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 1, "max_uses_per_turn": 1}
                    ],
                },
                _CAT.drink_id_to_name,
                _CAT.card_id_to_name,
            )
            restored._restore_battle_drink_session(session)
            self.assertEqual(restored._drink_turn_cap_carryover, {"dr_t1": (0, 1)})

            # 追加回合转入 1 -> +2 -> 2 (epoch=1)
            restored._rollover_epoch = 1
            restored._turn_epoch = 1
            restored._last_turn_count = 2
            consumed_r, _ = _wire_drink_bar(restored, bottles)
            self.assertTrue(restored._process_battle_drink_timing(ctx, 2))
            self.assertEqual(consumed_r, ["センブリソーダ"])
            self.assertEqual(restored._drink_turn_cap_carryover, {})

        # 6b. 同物理回合内先喝 センブリ(cap=1) 再喝 初星湯 (6->7, turn_epoch=1, rollover_epoch=0)：
        # (1, 7) 绝不同回合连喝第 2 瓶，等到下回合 (1, 6) 才喝第 2 瓶
        act_yu = _make_action(battle_number=2, turn=6)
        act_yu._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID, HATSUBOSHI_YU_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_14", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 1},
                    {"id": "dr_yu", "drink_id": HATSUBOSHI_YU_ID, "trigger": "remaining_turn", "turn": 6},
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_yu = ["センブリソーダ", "初星湯", "センブリソーダ"]
        consumed_yu, _ = _wire_drink_bar(act_yu, bottles_yu)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_yu._process_battle_drink_timing(ctx, 6))
            self.assertEqual(consumed_yu, ["センブリソーダ", "初星湯"])
            self.assertEqual(act_yu._drink_turn_cap_carryover, {"dr_14": (0, 6)})

            act_yu._turn_epoch = 1
            act_yu._last_turn_count = 7
            self.assertFalse(act_yu._process_battle_drink_timing(ctx, 7))
            self.assertEqual(consumed_yu, ["センブリソーダ", "初星湯"])

            act_yu._last_turn_count = 6
            self.assertTrue(act_yu._process_battle_drink_timing(ctx, 6))
            self.assertEqual(consumed_yu, ["センブリソーダ", "初星湯", "センブリソーダ"])
            self.assertEqual(act_yu._drink_turn_cap_carryover, {})

        # 6c. 缺陷 1a 回归：remaining_turn=1 + cap=1 同回合喝 初星湯 (1→2, _turn_epoch=1, _rollover_epoch=0)：
        # 同物理回合 (1, 2) 定时与 HUD 均不得连喝第 2 瓶，下回合 (1, 1) 才喝第 2 瓶
        act_1a = _make_action(battle_number=2, turn=1)
        act_1a._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID, HATSUBOSHI_YU_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_t1_cap1", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 1, "max_uses_per_turn": 1},
                    {"id": "dr_yu_t1", "drink_id": HATSUBOSHI_YU_ID, "trigger": "remaining_turn", "turn": 1},
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_1a = ["センブリソーダ", "初星湯", "センブリソーダ"]
        consumed_1a, _ = _wire_drink_bar(act_1a, bottles_1a)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_1a._process_battle_drink_timing(ctx, 1))
            self.assertEqual(consumed_1a, ["センブリソーダ", "初星湯"])
            self.assertEqual(act_1a._drink_turn_cap_carryover, {"dr_t1_cap1": (0, 1)})
            self.assertEqual(act_1a._drink_turn_cap_carryover_rollovers, {"dr_t1_cap1": 0})

            # 同物理回合 1→2 (turn_epoch=1, rollover_epoch=0) 绝不可连喝第 2 瓶
            act_1a._turn_epoch = 1
            act_1a._rollover_epoch = 0
            act_1a._last_turn_count = 2
            self.assertFalse(act_1a._process_battle_drink_timing(ctx, 2))
            self.assertEqual(consumed_1a, ["センブリソーダ", "初星湯"])

            # 下回合 (1, 1) 才喝第 2 瓶
            act_1a._last_turn_count = 1
            self.assertTrue(act_1a._process_battle_drink_timing(ctx, 1))
            self.assertEqual(consumed_1a, ["センブリソーダ", "初星湯", "センブリソーダ"])
            self.assertEqual(act_1a._drink_turn_cap_carryover, {})

        # 6c-HUD + standalone battle_decision 回退分支同步验证
        act_1a_hud = _make_action(battle_number=2, turn=1)
        act_1a_hud._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "hud_t1_cap1",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 1,
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                        "max_uses_per_turn": 1,
                    }
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_1a_hud = ["センブリソーダ", "センブリソーダ"]
        consumed_1a_hud, _ = _wire_drink_bar(act_1a_hud, bottles_1a_hud)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_1a_hud._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=1)))
            self.assertEqual(consumed_1a_hud, ["センブリソーダ"])
            act_1a_hud._turn_epoch = 1
            act_1a_hud._rollover_epoch = 0
            act_1a_hud._last_turn_count = 2
            self.assertFalse(act_1a_hud._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=2)))
            # 独立验证 BattleDecisionMixin 纯 Python 回退分支同样拒绝 (1, 2)
            dec_mod = _MODS["battle_decision"]
            dec_only = dec_mod.BattleDecisionMixin()
            dec_only._drink_turn_cap_carryover = dict(act_1a_hud._drink_turn_cap_carryover)
            dec_only._drink_turn_cap_carryover_rollovers = dict(act_1a_hud._drink_turn_cap_carryover_rollovers)
            dec_only._rollover_epoch = 0
            self.assertFalse(
                dec_only._hud_drink_rule_carryover_active(act_1a_hud._drink_hud_rules[0], "hud_t1_cap1", 1, 2)
            )
            act_1a_hud._last_turn_count = 1
            self.assertTrue(act_1a_hud._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=1)))
            self.assertEqual(consumed_1a_hud, ["センブリソーダ", "センブリソーダ"])

        # 6d. 缺陷 1b 回归：前期已喝 初星湯 (_turn_epoch=1, _rollover_epoch=0)，dr_t2(turn=2, cap=1) 在 (1,2) 记 carryover，
        # T1 遇 open_failed 保留，转入追加回合 +3 (_rollover_epoch=1, _turn_epoch=2, turn=3) 首帧立即续喝
        act_1b = _make_action(battle_number=2, turn=2)
        act_1b._turn_epoch = 1
        act_1b._rollover_epoch = 0
        act_1b._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_t2", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 2, "max_uses_per_turn": 1}
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_1b = ["センブリソーダ", "センブリソーダ"]
        fail_1b = [False]
        consumed_1b, _ = _wire_drink_bar(act_1b, bottles_1b, open_ok=lambda *_a: not fail_1b[0])
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_1b._process_battle_drink_timing(ctx, 2))
            self.assertEqual(consumed_1b, ["センブリソーダ"])
            self.assertEqual(act_1b._drink_turn_cap_carryover, {"dr_t2": (1, 2)})
            self.assertEqual(act_1b._drink_turn_cap_carryover_rollovers, {"dr_t2": 0})

            # T1 遇 open_failed 保留 carryover 与 rollover 起点
            fail_1b[0] = True
            act_1b._last_turn_count = 1
            self.assertFalse(act_1b._process_battle_drink_timing(ctx, 1))
            self.assertEqual(act_1b._drink_turn_cap_carryover, {"dr_t2": (1, 2)})
            self.assertEqual(act_1b._drink_turn_cap_carryover_rollovers, {"dr_t2": 0})

            # 经会话导出/恢复后进入追加回合 +3 (_rollover_epoch=1, _turn_epoch=2, turn=3) 立即续喝
            sess_1b = act_1b._export_battle_drink_session()
            act_1b_r = _make_action(battle_number=2, turn=3)
            act_1b_r._apply_strategy_v2_drinks(
                {
                    "preferred_drink_ids": [SENBURI_ID],
                    "default_timing": {"mode": "never"},
                    "battle_rules": [
                        {"id": "dr_t2", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 2, "max_uses_per_turn": 1}
                    ],
                },
                _CAT.drink_id_to_name,
                _CAT.card_id_to_name,
            )
            act_1b_r._restore_battle_drink_session(sess_1b)
            self.assertEqual(act_1b_r._drink_turn_cap_carryover_rollovers, {"dr_t2": 0})
            act_1b_r._rollover_epoch = 1
            act_1b_r._turn_epoch = 2
            act_1b_r._last_turn_count = 3
            consumed_1b_r, _ = _wire_drink_bar(act_1b_r, bottles_1b)
            self.assertTrue(act_1b_r._process_battle_drink_timing(ctx, 3))
            self.assertEqual(consumed_1b_r, ["センブリソーダ"])
            self.assertEqual(act_1b_r._drink_turn_cap_carryover, {})
            self.assertEqual(act_1b_r._drink_turn_cap_carryover_rollovers, {})

            # 独立验证 BattleDecisionMixin 纯 Python 回退分支对 1b (+3 追加回合) 放行
            dec_mod = _MODS["battle_decision"]
            dec_1b = dec_mod.BattleDecisionMixin()
            dec_1b._drink_turn_cap_carryover = {"hud_t2": (1, 2)}
            dec_1b._drink_turn_cap_carryover_rollovers = {"hud_t2": 0}
            dec_1b._rollover_epoch = 1
            self.assertTrue(
                dec_1b._hud_drink_rule_carryover_active(
                    {"id": "hud_t2", "trigger": "remaining_turn", "turn": 2, "max_uses_per_turn": 1},
                    "hud_t2",
                    2,
                    3,
                )
            )

    def test_07_patch_c_pending_grace_recovery_and_two_tuple_compat(self):
        """场景⑦（补丁 C）：宽限延迟生效补记 turn_use 与 carryover，同时 100% 兼容 2 元组 _pending_drink_dedup 旧桩。"""
        ctx = _make_ctx()

        # 7a. 定时规则 remaining_turn=6 + cap=1 B 级宽限超时 -> 补记计数/turn_use/carryover -> 重入 T6 不双喝，T5 续喝
        act_t = _make_action(battle_number=2, turn=6)
        act_t._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_14", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 1}
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_t = ["センブリソーダ", "センブリソーダ"]
        _wire_drink_bar(act_t, bottles_t)
        act_t._wait_for_battle_drink_return = lambda _c: False
        with patch.object(COMMON, "_hif_observe_result", return_value=False), \
             patch.object(COMMON, "save_debug_png", return_value=False), \
             patch.object(COMMON.time, "sleep", return_value=None):
            with self.assertRaises(PRODUCE.HifDrinkFlowError) as raised:
                act_t._process_battle_drink_timing(ctx, 6)
        self.assertNotIsInstance(raised.exception, COMMON.HifBattleFatalError)
        self.assertEqual(PRODUCE._hif_recovery.pending, "用饮:センブリソーダ")
        self.assertEqual(act_t._pending_drink_dedup, ("timing", (0, "remaining_turn", 6)))
        PRODUCE._hif_recovery.pending = None

        self.assertTrue(act_t._record_pending_drink_used("用饮:センブリソーダ"))
        self.assertEqual(act_t._drink_used_counts.get("センブリソーダ"), 1)
        self.assertEqual(act_t._drink_rule_turn_uses.get("dr_14"), 1)
        self.assertEqual(act_t._drink_turn_cap_carryover, {"dr_14": (0, 6)})

        session = act_t._export_battle_drink_session()
        reentered = _make_action(battle_number=2, turn=6)
        reentered._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {"id": "dr_14", "drink_id": SENBURI_ID, "trigger": "remaining_turn", "turn": 6, "max_uses_per_turn": 1}
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        reentered._restore_battle_drink_session(session)
        consumed_r, _ = _wire_drink_bar(reentered, bottles_t)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(reentered._process_battle_drink_timing(ctx, 6))
            reentered._last_turn_count = 5
            self.assertTrue(reentered._process_battle_drink_timing(ctx, 5))
        self.assertEqual(consumed_r, ["センブリソーダ"])
        self.assertEqual(reentered._drink_turn_cap_carryover, {})

        # 7b. HUD 规则 max_uses_per_turn=2 宽限超时补记第 1 瓶后不提前封死同回合第 2 瓶
        act_h2 = _make_action(battle_number=2, turn=6)
        act_h2._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "dr_hud_2",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                        "max_uses_per_turn": 2,
                    }
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_h2 = ["センブリソーダ", "センブリソーダ", "センブリソーダ"]
        _wire_drink_bar(act_h2, bottles_h2)
        act_h2._wait_for_battle_drink_return = lambda _c: False
        snap6 = hv.BattleHudSnapshot(remaining_turns=6)
        with patch.object(COMMON, "_hif_observe_result", return_value=False), \
             patch.object(COMMON, "save_debug_png", return_value=False), \
             patch.object(COMMON.time, "sleep", return_value=None):
            with self.assertRaises(PRODUCE.HifDrinkFlowError):
                act_h2._process_hud_drink_rules(ctx, snap6)
        PRODUCE._hif_recovery.pending = None
        self.assertTrue(act_h2._record_pending_drink_used("センブリソーダ"))
        self.assertEqual(act_h2._drink_rule_turn_uses.get("dr_hud_2"), 1)
        self.assertNotIn((0, 6, "dr_hud_2"), act_h2._drink_hud_attempted)
        # 恢复正常后 T6 可喝第 2 瓶并封顶写入 carryover，T6 第 3 瓶被拦，T5 喝第 3 瓶
        act_h2._wait_for_battle_drink_return = lambda _c: True
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_h2._process_hud_drink_rules(ctx, snap6))
            self.assertIn((0, 6, "dr_hud_2"), act_h2._drink_hud_attempted)
            self.assertEqual(act_h2._drink_turn_cap_carryover, {"dr_hud_2": (0, 6)})
            self.assertFalse(act_h2._process_hud_drink_rules(ctx, snap6))
            act_h2._last_turn_count = 5
            self.assertTrue(act_h2._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=5)))
            self.assertEqual(bottles_h2, [])
            self.assertEqual(act_h2._drink_turn_cap_carryover, {})

        # 7c. 2 元组 _pending_drink_dedup = (kind, key) 旧单测桩 100% 向后兼容
        act_legacy = _make_action(battle_number=2, turn=6)
        act_legacy._pending_drink_dedup = ("timing", (0, "remaining_turn", 6))
        act_legacy._pending_drink_turn_meta = None
        self.assertTrue(act_legacy._record_pending_drink_used("センブリソーダ"))
        self.assertIn((0, "remaining_turn", 6), act_legacy._drink_attempted_triggers)

        act_legacy._pending_drink_dedup = ("hud", (0, 5, "dr_legacy_hud"))
        act_legacy._pending_drink_turn_meta = None
        self.assertTrue(act_legacy._record_pending_drink_used("用饮:ブーストエキス"))
        self.assertIn((0, 5, "dr_legacy_hud"), act_legacy._drink_hud_attempted)
        self.assertEqual(act_legacy._drink_used_counts, {"センブリソーダ": 1, "ブーストエキス": 1})

    def test_08_hud_timed_carryover_make_hand_room_and_patch_a_b(self):
        """场景⑧：HUD remaining_turn/first_turn + max_uses_per_turn 跨回合续喝、make_hand_room 联动与补丁 A/B。"""
        ctx = _make_ctx()

        # 8a. HUD remaining_turn=6 + hand_card_count<=4 + make_hand_room=True + cap=1：T6→T5 联动腾格并续喝
        act = _make_action(battle_number=2, turn=6)
        act._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "dr_hud_room",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 4}],
                        "make_hand_room": True,
                        "max_uses_per_turn": 1,
                    }
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles = ["センブリソーダ", "センブリソーダ"]
        consumed, _ = _wire_drink_bar(act, bottles)
        hand5 = [
            _card("あなたがくれた夢+", 10),
            _card("存在感+", 140),
            _card("静かな意志+", 270),
            _card("精神統一+", 400),
            _card("アピールの基本+", 530),
        ]
        snap_t6_5 = {"remaining_turns": 6, "hand_card_count": 5, "remaining_card_uses": 2}
        room_t6 = act._select_hand_room_action(
            hand5,
            hud_snapshot=snap_t6_5,
            drink_held_checker=lambda *_a, **_k: True,
            is_first_battle=False,
        )
        self.assertIsNotNone(room_t6)
        self.assertEqual(room_t6["rule_id"], "dr_hud_room")

        with patch.object(COMMON.time, "sleep", return_value=None):
            # 腾格后手牌 4 张，T6 喝第 1 瓶并写入 carryover
            snap_t6_4 = {"remaining_turns": 6, "hand_card_count": 4, "remaining_card_uses": 1}
            self.assertTrue(act._process_hud_drink_rules(ctx, snap_t6_4, identified=hand5[:4]))
            self.assertEqual(consumed, ["センブリソーダ"])
            self.assertEqual(act._drink_turn_cap_carryover, {"dr_hud_room": (0, 6)})

            # T5 满手 5 张：make_hand_room 须识别 carryover 正常选腾格牌
            act._last_turn_count = 5
            snap_t5_5 = {"remaining_turns": 5, "hand_card_count": 5, "remaining_card_uses": 2}
            # 条件不满足时不触发用饮且保留 carryover
            self.assertFalse(act._process_hud_drink_rules(ctx, snap_t5_5, identified=hand5))
            self.assertEqual(act._drink_turn_cap_carryover, {"dr_hud_room": (0, 6)})

            room_t5 = act._select_hand_room_action(
                hand5,
                hud_snapshot=snap_t5_5,
                drink_held_checker=lambda *_a, **_k: True,
                is_first_battle=False,
            )
            self.assertIsNotNone(room_t5)
            self.assertEqual(room_t5["rule_id"], "dr_hud_room")

            # T5 腾格后手牌 4 张：续喝第 2 瓶并干净收口
            snap_t5_4 = {"remaining_turns": 5, "hand_card_count": 4, "remaining_card_uses": 1}
            self.assertTrue(act._process_hud_drink_rules(ctx, snap_t5_4, identified=hand5[:4]))
            self.assertEqual(consumed, ["センブリソーダ", "センブリソーダ"])
            self.assertEqual(act._drink_turn_cap_carryover, {})

        # 8b. HUD 补丁 B：同瓶 h_t6(turn=6, cap=1) + h_t5(turn=5, cap=1) 持 3 瓶，T5 仅喝 1 瓶、T4 喝第 3 瓶
        act_hb = _make_action(battle_number=2, turn=6)
        act_hb._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "h_t6",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 6,
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                        "max_uses_per_turn": 1,
                    },
                    {
                        "id": "h_t5",
                        "drink_id": SENBURI_ID,
                        "trigger": "remaining_turn",
                        "turn": 5,
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                        "max_uses_per_turn": 1,
                    },
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_hb = ["センブリソーダ", "センブリソーダ", "センブリソーダ"]
        consumed_hb, _ = _wire_drink_bar(act_hb, bottles_hb)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_hb._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=6)))
            self.assertEqual(len(consumed_hb), 1)
            self.assertEqual(act_hb._drink_turn_cap_carryover, {"h_t6": (0, 6)})

            act_hb._last_turn_count = 5
            self.assertTrue(act_hb._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=5)))
            self.assertEqual(len(consumed_hb), 2)
            self.assertEqual(act_hb._drink_turn_cap_carryover, {"h_t5": (0, 5)})
            # T5 二次调用必须被拦（不能由 h_t6 叠喝第 2 瓶）
            self.assertFalse(act_hb._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=5)))
            self.assertEqual(len(consumed_hb), 2)

            act_hb._last_turn_count = 4
            self.assertTrue(act_hb._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=4)))
            self.assertEqual(len(consumed_hb), 3)
            self.assertEqual(act_hb._drink_turn_cap_carryover, {})

        # 8c. HUD first_turn + cap=1 跨 T1→T2，且 T2 open_failed 保留 carryover 至 T3
        act_hf = _make_action(battle_number=2, turn=12)
        act_hf._apply_strategy_v2_drinks(
            {
                "preferred_drink_ids": [SENBURI_ID],
                "default_timing": {"mode": "never"},
                "battle_rules": [
                    {
                        "id": "h_first",
                        "drink_id": SENBURI_ID,
                        "trigger": "first_turn",
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                        "max_uses_per_turn": 1,
                    }
                ],
            },
            _CAT.drink_id_to_name,
            _CAT.card_id_to_name,
        )
        bottles_hf = ["センブリソーダ", "センブリソーダ"]
        fail_hf = [False]
        consumed_hf, _ = _wire_drink_bar(act_hf, bottles_hf, open_ok=lambda *_a: not fail_hf[0])
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act_hf._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=12)))
            self.assertEqual(len(consumed_hf), 1)
            self.assertEqual(act_hf._drink_turn_cap_carryover, {"h_first": (0, 12)})
            # T1 不再喝第 2 瓶
            self.assertFalse(act_hf._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=12)))

            # T2 弹窗失败 -> 保留 carryover
            fail_hf[0] = True
            act_hf._last_turn_count = 11
            self.assertFalse(act_hf._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=11)))
            self.assertEqual(act_hf._drink_turn_cap_carryover, {"h_first": (0, 12)})

            # T3 恢复 -> 补喝第 2 瓶
            fail_hf[0] = False
            act_hf._last_turn_count = 10
            self.assertTrue(act_hf._process_hud_drink_rules(ctx, hv.BattleHudSnapshot(remaining_turns=10)))
            self.assertEqual(len(consumed_hf), 2)
            self.assertEqual(act_hf._drink_turn_cap_carryover, {})


if __name__ == "__main__":
    unittest.main()
