"""战斗主链路定制卡三态、同卡决胜、选牌多选、L 卡双发保护与异常恢复单测。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from extensions.hif import battle_vision as bv  # noqa: E402
from extensions.hif import hud_vision as hv  # noqa: E402
from extensions.hif.followups import Followups  # noqa: E402
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
PRODUCE = _MODS["produce"]

COMMON.STRATEGY_V2_CONFIG_PATH = str(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json")

SKIP = "ProduceHIF__ProduceRecognitionSkipRound"
CARDS = "ProduceHIF__ProduceRecognitionCards"
CHOOSE = "ProduceHIF__ProduceRecognitionChooseMoveCards"
MOVE = "ProduceHIF__ProduceMoveCards"
BATTLE_END = "ProduceHIF__ProduceRecognitionBattleEnd"
CLOSE_DETAIL = "ProduceHIF__ProduceHIFCloseCardDetail"
DRINK_RING = "ProduceHIF__ProduceCheckDrinkButton"
DRINK_CUP = "ProduceHIF__ProduceDrinkEmptySlot"


class _FakeClock:
    def __init__(self, start: float = 100.0):
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += float(dt)
        return self.t


def _frame(fill: int | tuple[int, int, int] = 80) -> np.ndarray:
    return np.full((1280, 720, 3), fill, dtype=np.uint8)


def _draw_bright_card(frame: np.ndarray, box: list[int], *, title_ink: bool = True) -> None:
    x, y, w, h = box
    bottom = min(y + h, 1134)
    frame[bottom - 30 : bottom - 2, x + 4 : x + w - 4] = (242, 242, 242)
    if title_ink:
        frame[bottom - 22 : bottom - 10, x + 16 : x + min(w - 16, 90) : 2] = (35, 35, 35)


def _rule(targets=(), wait_turns=3, wait_after_success=False, target_policy="reserve_first"):
    return {
        "targets": list(targets),
        "wait_turns": wait_turns,
        "wait_after_success": wait_after_success,
        "target_policy": target_policy,
        "drinks": {"before": [], "after": [], "waiting": [], "targets": {t: {"before": [], "after": []} for t in targets}},
    }


def _make_action(profession: str = "集中"):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._load_config(profession)
    action._reset_hif_recognition()
    action._last_turn_count = 5
    action._extra_turn_read_confirmed = True
    action._pending_extra_turns = 0
    action._extra_rollover_reserve = None
    return action


class CustomThreeStateAndCatalogGuardTest(unittest.TestCase):
    def test_orthogonal_temp_support_and_catalog_guard(self):
        action = _make_action()
        action._hif_name_index = {
            "脚光": ["脚光+"],
            "軽い足取り": ["軽い足取り+"],
            "アピールの基本": ["アピールの基本+"],
        }
        box = [265, 884, 188, 250]
        img = _frame(90)
        _draw_bright_card(img, box)

        def run_ocr(text: str, *, orange: bool | None, custom: tuple[bool | None, int | None], extra=None, lr=None):
            res = NS(text=text, box=[box[0] + 20, box[1] + 220, 90, 20], score=0.98)
            ctx = NS(run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[res]))
            with patch.object(action, "_hif_full_name_visible", return_value=(lr is None)), \
                    patch.object(bv, "detect_orange_plus_badge", return_value=orange, create=True), \
                    patch.object(bv, "detect_custom_badge", return_value=custom, create=True), \
                    patch.object(bv, "detect_extra_play_diamond", return_value=extra, create=True):
                key = action._identify_by_name(ctx, img, box, label_right=lr)
            return (
                key,
                action._hif_last_upgraded,
                action._hif_last_customized,
                action._hif_last_custom_count,
                action._hif_last_temp_support,
                action._hif_last_extra_play_icon,
            )

        out_blue = run_ocr("脚光+", orange=False, custom=(True, 1), extra=False)
        self.assertEqual(out_blue, ("脚光+", False, False, None, True, False))

        out_ssr_over = run_ocr("脚光++", orange=True, custom=(True, 2), extra=True)
        self.assertEqual(out_ssr_over, ("脚光+", True, True, None, True, True))

        out_r_ok = run_ocr("軽い足取り+", orange=True, custom=(True, 3))
        self.assertEqual(out_r_ok[:4], ("軽い足取り+", True, True, 3))
        out_r_over = run_ocr("軽い足取り+", orange=True, custom=(True, 4))
        self.assertEqual(out_r_over[:4], ("軽い足取り+", True, True, None))

        out_non_custom = run_ocr("アピールの基本+", orange=True, custom=(True, 1))
        self.assertEqual(out_non_custom[:4], ("アピールの基本+", True, False, None))

        out_clipped = run_ocr("脚光", orange=None, custom=(True, 1), lr=box[0] + 120)
        self.assertEqual(out_clipped[:4], ("脚光+", True, True, 1))

    def test_custom_registry_enriches_unknown_custom_and_respects_guard(self):
        action = _make_action()
        action._card_id_to_key = {762: "脚光+", 2: "アピールの基本+"}
        fake_reg = {
            762: {"variants": [{"count": 1, "options": {18: 1}, "source": "interval"}], "uncustomized_possible": False},
            2: {"variants": [{"count": 1, "options": {}, "source": "memory"}], "uncustomized_possible": False},
        }
        with patch.object(COMMON, "get_task_custom_registry", return_value=fake_reg, create=True):
            self.assertEqual(action._enrich_custom_from_registry("脚光+", None, None, upgraded=True), (True, 1))
            self.assertEqual(action._enrich_custom_from_registry("アピールの基本+", None, None, upgraded=True), (False, None))

    def test_probe_unknowns_prefetches_select_reuses_selected_frame_and_reads_badges(self):
        action = _make_action()
        action._hif_name_index = {"脚光": ["脚光+"]}
        box = [100, 884, 188, 250]
        frame = _frame(90)
        _draw_bright_card(frame, box)
        action._hif_bind_hand([(box, 0.95)])

        seen_prefetched = []
        selected_img = frame.copy()

        def fake_select(_ctx, _img, _idx):
            seen_prefetched.append(action._hif_select_prefetched)
            action._hif_last_selected_snapshot = (selected_img, [(box, 0.95)], True)
            return selected_img

        cap_calls = [0]
        detail_res = NS(text="脚光++", box=[180, 500, 120, 30], score=0.98)

        def fake_cap():
            cap_calls[0] += 1
            return selected_img

        def fake_reco(node, _img, **_k):
            if node == "ProduceHIF__ProduceIdentityDetail":
                return NS(hit=True, filtered_results=[detail_res])
            return NS(hit=True, all_results=[NS(label="cards", box=box, score=0.95)])

        ctx = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=fake_cap)))),
            run_recognition=fake_reco,
        )
        action._hif_select_card = fake_select
        action._hif_panel_top = lambda *_a: 500
        action._hif_has_select = lambda *_a, **_k: True
        action._hif_clear_selection = lambda *_a: True
        action._hif_frame_boxes = lambda *_a: [(box, 0.95)]

        cards = [{"key": None, "box": box, "conf": 0.95}]
        with patch.object(bv, "detect_orange_plus_badge", return_value=False, create=True), \
                patch.object(bv, "detect_custom_badge", return_value=(False, None), create=True), \
                patch.object(bv, "detect_extra_play_diamond", return_value=True, create=True), \
                patch.object(COMMON, "wait_running", return_value=True, create=True):
            self.assertTrue(action._hif_probe_unknowns(ctx, frame, cards, detection_results=[]))

        # 第 1 帧复用 selected_img，两帧稳态与清选复核合计额外抓 2 帧
        self.assertIsNotNone(seen_prefetched[0])
        self.assertEqual(cap_calls[0], 2)
        self.assertEqual(action._hif_detail_keys[0], "脚光+")
        self.assertIs(action._hif_detail_upgraded[0], False)
        self.assertEqual(action._hif_detail_custom[0], (False, None))
        self.assertIs(action._hif_detail_temp_support[0], True)
        self.assertIs(action._hif_detail_extra_play[0], True)

    def test_confirm_hand_re_enriches_unclipped_slot_and_verify_rejects_custom_mismatch(self):
        action = _make_action()
        box = [100, 884, 188, 250]
        frame = _frame(90)
        _draw_bright_card(frame, box)
        action._hif_bind_hand([(box, 0.95)])
        action._hif_last_hand_image = frame
        action._hif_last_hand_results = []
        action._hif_detail_keys[0] = "脚光+"

        hand_unknown = [{"box": box, "key": "脚光+", "conf": 0.95, "upgraded": None, "customized": None, "custom_count": None}]
        with patch.object(bv, "detect_orange_plus_badge", return_value=True, create=True), \
                patch.object(bv, "detect_custom_badge", return_value=(True, 1), create=True):
            self.assertEqual(action._confirm_card_hand(hand_unknown, image=frame, results=[]), "wait")
            self.assertEqual(action._confirm_card_hand(hand_unknown, image=frame, results=[]), "stable")

        self.assertIs(hand_unknown[0]["upgraded"], True)
        self.assertIs(hand_unknown[0]["customized"], True)
        self.assertEqual(hand_unknown[0]["custom_count"], 1)
        self.assertEqual(action._hif_detail_custom[0], (True, 1))

        ctx = NS(run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]))
        with patch.object(bv, "detect_custom_badge", return_value=(False, None), create=True):
            self.assertFalse(action._hif_verify_play_target(ctx, frame, [(box, 0.95)], 0))
        with patch.object(bv, "detect_custom_badge", return_value=(True, 1), create=True):
            self.assertTrue(action._hif_verify_play_target(ctx, frame, [(box, 0.95)], 0))

    def test_missing_cards_preserves_6_tuple_and_restores_custom_metadata(self):
        action = _make_action()
        hand3 = [([20 + i * 190, 884, 180, 250], 0.95) for i in range(3)]
        action._hif_bind_hand(hand3)
        action._hif_detail_keys = {0: "A+", 1: "脚光+", 2: "C+"}
        action._hif_detail_custom = {1: (True, 1)}
        action._hif_detail_temp_support = {1: True}
        action._hif_detail_extra_play = {1: True}

        action._hif_bind_hand([hand3[0], hand3[2]])
        self.assertEqual(len(action._hif_missing_cards), 1)
        self.assertEqual(len(action._hif_missing_cards[0]), 6)

        action._hif_bind_hand(hand3)
        self.assertEqual(action._hif_detail_keys[1], "脚光+")
        self.assertEqual(action._hif_detail_custom[1], (True, 1))
        self.assertIs(action._hif_detail_temp_support[1], True)
        self.assertIs(action._hif_detail_extra_play[1], True)


class DecisionTieBreakMoveLegendAndFinalTurnTest(unittest.TestCase):
    def test_same_key_tie_breaking_across_all_decision_paths(self):
        action = _make_action()
        action.priority_index = {"軽い足取り+": 0, "国民的アイドル+": 1}
        hand = [
            {"key": "軽い足取り+", "box": [10, 884, 150, 240], "conf": 0.99, "upgraded": False, "customized": False, "custom_count": None},
            {"key": "軽い足取り+", "box": [170, 884, 150, 240], "conf": 0.90, "upgraded": True, "customized": None, "custom_count": None},
            {"key": "軽い足取り+", "box": [330, 884, 150, 240], "conf": 0.85, "upgraded": True, "customized": True, "custom_count": 1},
            {"key": "軽い足取り+", "box": [490, 884, 150, 240], "conf": 0.60, "upgraded": True, "customized": True, "custom_count": 3},
        ]

        self.assertEqual(action._decide(None, hand)["box"], hand[3]["box"])
        action.priority_index = {}
        self.assertEqual(action._decide(None, hand)["box"], hand[3]["box"])

        action._paired_card = {"type": "play", "key": "軽い足取り+", "box": hand[0]["box"], "combo": None}
        action._paired_deadline = 1e12
        self.assertEqual(action._decide_card(None, hand)["box"], hand[3]["box"])
        action._paired_card = None

        rules = {"国民的アイドル+": _rule(("軽い足取り+",), wait_turns=2)}
        action._sequences = rules
        action._followups = Followups(rules)
        action._followups.committed("国民的アイドル+", "start")
        self.assertEqual(action._decide_followup(None, hand)["box"], hand[3]["box"])

        repeat_hand = [
            {"key": "国民的アイドル+", "box": [10, 884, 150, 240], "conf": 0.99, "upgraded": True, "customized": False, "custom_count": None},
            {"key": "国民的アイドル+", "box": [200, 884, 150, 240], "conf": 0.60, "upgraded": True, "customized": True, "custom_count": 1},
        ]
        action._consume_sequence_drinks = lambda *_a, **_k: False
        self.assertEqual(action._decide_followup(None, repeat_hand)["box"], repeat_hand[1]["box"])

        action._followups = None
        action.priority_index = {"軽い足取り+": 0}
        action._apply_strategy_v2_battle({"prefer_customized": False})
        self.assertEqual(action._decide(None, hand)["box"], hand[1]["box"])

    def test_move_cards_multi_copy_custom_preference_discard_reversal_and_source_retention(self):
        def make_move_harness(cells, *, custom_map=None, discard_prompt=False, keys=(), ordered=False, multi=False,
                              profession="全力", submit_ok=True):
            action = _make_action(profession)
            action.hold_priority_keys = list(keys)
            action.hold_priority_ordered = ordered
            clicks, tasks = [], []
            frame = _frame(80)
            tasker = NS(
                stopping=False,
                controller=NS(
                    post_click=lambda x, y: clicks.append((x, y)) or NS(job_id=len(clicks), succeeded=True, wait=lambda: None),
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                ),
            )

            def reco(node, _img, pipeline_override=None):
                if node == CHOOSE:
                    return NS(hit=True)
                if node == "ProduceHIF__ProduceRecognitionScore" and discard_prompt:
                    cfg = (pipeline_override or {}).get(node, {})
                    if "捨" in str(cfg.get("expected", "")):
                        return NS(hit=True, filtered_results=[NS(text="捨札に送るスキルカードを選択", box=[100, 390, 300, 30])])
                return NS(hit=False, filtered_results=[])

            ctx = NS(tasker=tasker, run_recognition=reco, run_task=tasks.append)
            action._move_has_panel = lambda _img: True
            action._move_scroll = lambda _c, _d: 0
            action._move_cell_empty = lambda _c, pos: pos not in cells
            action._read_move_title_stable = lambda _c: (
                setattr(action, "_move_last_title_image", frame) or cells.get(clicks[-1], "眠気")
            )
            action._wait_for_move_enabled = lambda _c: True
            action._confirm_hold_selection_count = lambda *_a, **_k: True
            action._submit_move = lambda _c, _l: (tasks.append(MOVE) or True) if submit_ok else False

            def fake_badge(_img, cell_box, *, card_kind="hand", yolo_label=None):
                cx = cell_box[0] + cell_box[2] // 2
                cy = cell_box[1] + cell_box[3] // 2
                return (custom_map or {}).get((cx, cy), (None, None))

            return action, ctx, clicks, tasks, frame, fake_badge

        p0, p1, p2 = (139, 569), (286, 569), (433, 569)
        act, ctx, clicks, tasks, frame, badge_fn = make_move_harness(
            {p0: "軽い足取り+", p1: "軽ぃ足取り+", p2: "眠気"},
            custom_map={p0: (True, 1), p1: (True, 2)},
            keys=["軽い足取り+"],
            ordered=True,
            multi=True,
        )
        act._hold_source = act.HOLD_MULTI_SOURCE
        with patch.object(bv, "detect_custom_badge", side_effect=badge_fn, create=True), \
                patch.object(COMMON, "wait_running", return_value=True, create=True):
            self.assertTrue(act._handle_move_cards(ctx, frame))
        self.assertEqual(tasks, [MOVE])
        # 扫完停在 p2 后按定制数依次点选 p1、p0（每张 2 点确认）
        self.assertEqual(clicks[-4:], [p1, p1, p0, p0])
        self.assertIsNone(act._hold_source)

        act_ret, ctx_ret, clicks_ret, tasks_ret, frame_ret, badge_ret = make_move_harness(
            {p0: "精神統一+", p1: "精神統一+"},
            custom_map={p0: (False, None), p1: (True, 1)},
            keys=["精神統一+"],
            ordered=True,
            profession="集中",
        )
        act_ret._followup_move_targets = ["精神統一+"]
        with patch.object(bv, "detect_custom_badge", side_effect=badge_ret, create=True), \
                patch.object(COMMON, "wait_running", return_value=True, create=True):
            self.assertTrue(act_ret._handle_move_cards(ctx_ret, frame_ret))
        self.assertEqual(clicks_ret[-1], p1)
        self.assertEqual(tasks_ret, [MOVE])

        act_dis, ctx_dis, clicks_dis, tasks_dis, frame_dis, badge_dis = make_move_harness(
            {p0: "精神統一+", p1: "精神統一+"},
            custom_map={p0: (True, 1), p1: (False, None)},
            discard_prompt=True,
            keys=["精神統一+"],
            ordered=True,
            profession="集中",
        )
        act_dis._followup_move_targets = ["精神統一+"]
        with patch.object(bv, "detect_custom_badge", side_effect=badge_dis, create=True), \
                patch.object(COMMON, "wait_running", return_value=True, create=True):
            self.assertTrue(act_dis._handle_move_cards(ctx_dis, frame_dis))
        self.assertEqual(clicks_dis[-1], p1)

        act_fb, ctx_fb, clicks_fb, _, frame_fb, _ = make_move_harness(
            {p0: "眠気", p1: "ラブリーウインク+"},
            profession="好印象",
        )
        act_fb.priority_index = {"ラブリーウインク+": 0, "キラメキ+": 1}
        with patch.object(COMMON, "wait_running", return_value=True, create=True):
            self.assertTrue(act_fb._handle_move_cards(ctx_fb, frame_fb))
        self.assertEqual(clicks_fb[-1], p1)

        act_fail, ctx_fail, _, _, frame_fail, _ = make_move_harness(
            {p0: "羽ばたけ！+"}, keys=["羽ばたけ！+"], submit_ok=False,
        )
        act_fail._hold_source = act_fail.HOLD_MULTI_SOURCE
        act_fail._move_drink_source = act_fail.HOLD_GREEN_TEA
        with patch.object(COMMON, "wait_running", return_value=True, create=True):
            self.assertFalse(act_fail._handle_move_cards(ctx_fail, frame_fail))
        self.assertEqual(act_fail._hold_source, act_fail.HOLD_MULTI_SOURCE)
        self.assertEqual(act_fail._move_drink_source, act_fail.HOLD_GREEN_TEA)

    def test_legend_card_double_effect_immunity_and_combo_only_final_turn_unlock(self):
        action = _make_action()
        self.assertTrue(action._is_legend_card("最高傑作"))
        self.assertFalse(action._is_legend_card("脚光+"))

        action._double_effect_pending_count = 1
        self.assertFalse(action._consume_double_card_effect("最高傑作"))
        self.assertEqual(action._double_effect_pending_count, 1)
        self.assertTrue(action._consume_double_card_effect("脚光+"))
        self.assertEqual(action._double_effect_pending_count, 0)

        rules = {"国民的アイドル+": _rule(("最高傑作", "脚光+"), wait_turns=2)}
        action._sequences = rules
        action._followups = Followups(rules)
        action._followups.committed("国民的アイドル+", "start")
        action._hud_snapshot = hv.BattleHudSnapshot(remaining_turns=5, double_card_effect=1)
        hand = [
            {"key": "最高傑作", "box": [10, 884, 150, 240], "conf": 0.99},
            {"key": "脚光+", "box": [200, 884, 150, 240], "conf": 0.80},
        ]
        dec = action._decide(None, hand)
        self.assertEqual((dec["type"], dec["key"], dec.get("followup_role")), ("play", "脚光+", "target"))

        action._followups = None
        action.priority_index = {"最高傑作": 1, "脚光+": 1}
        dec_leg = action._decide(None, hand)
        self.assertEqual(dec_leg["key"], "脚光+")

        fu = Followups({"国民的アイドル+": _rule(("脚光+",), target_policy="combo_only")})
        self.assertFalse(fu.ordinary_allowed("脚光+"))
        self.assertTrue(fu.ordinary_allowed("脚光+", confirmed_final_turn=True))


class P0DeadlockAndUnifiedFilterTest(unittest.TestCase):
    def test_p0_bind_hand_clears_mapping_when_visible_hand_changed(self):
        action = _make_action()
        hand4 = [([20 + i * 165, 884, 150, 250], 0.95) for i in range(4)]
        action._hif_bind_hand(hand4)
        action._hif_detail_keys = {0: "A+", 1: "B+", 2: "C+", 3: "D+"}
        action._hif_detail_custom = {0: (True, 1), 1: (False, None)}
        action._hif_last_title_cache = {0: (95, [20, 1100, 150, 32], "A+", True, object(), False)}

        # 整手平移 25px（>15px 原地容差且在 45px 匹配容差内）
        shifted4 = [([45 + i * 165, 884, 150, 250], 0.95) for i in range(4)]
        action._hif_bind_hand(shifted4)
        self.assertEqual(action._hif_detail_keys, {})
        self.assertEqual(action._hif_detail_custom, {})
        self.assertEqual(action._hif_last_title_cache, {})

    def test_p0_select_card_clears_stray_selection_on_minus_two(self):
        action = _make_action()
        boxes = [([100, 884, 180, 250], 0.95)]
        action._hif_bind_hand(boxes)
        cleared = [False]
        clicks = []
        frame = _frame(90)

        def fake_clear(_ctx):
            cleared[0] = True
            return True

        action._hif_clear_selection = fake_clear
        action._hif_frame_boxes = lambda *_a: boxes
        # 首帧残留面板触发 -2，清选后重新选中 0 号卡展开详情板
        action._hif_panel_top = lambda *_a: 560 if (not cleared[0] or clicks) else None
        action._hif_selected_index = lambda *_a, **_k: -1 if cleared[0] else -2
        action._hif_has_select = lambda *_a, **_k: bool(clicks)

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_click=lambda x, y: clicks.append((x, y)) or NS(job_id=1, succeeded=True, wait=lambda: None),
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                ),
            ),
            run_recognition=lambda node, *_a, **_k: NS(hit=(node == SKIP)),
        )
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame), \
                patch.object(COMMON, "wait_running", return_value=True, create=True):
            res = action._hif_select_card(ctx, frame, 0)
        self.assertTrue(cleared[0])
        self.assertIsNotNone(res)

    def test_p0_stray_card_detail_closed_on_skip_miss_streak_and_stall_recovery(self):
        action = _make_action()
        clicks = []
        frame = _frame(80)
        closed = [False]

        def reco(node, _img, **_k):
            if node == CLOSE_DETAIL and not closed[0]:
                return NS(hit=True, box=[600, 100, 60, 60])
            return NS(hit=False, all_results=[], best_result=None)

        def post_click(x, y):
            clicks.append((x, y))
            closed[0] = True
            return NS(job_id=len(clicks), succeeded=True, wait=lambda: None)

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_click=post_click,
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                ),
            ),
            run_recognition=reco,
        )
        action._hif_selection_index = 1
        clear_called = [0]
        action._hif_clear_selection = lambda _c: (clear_called.__setitem__(0, clear_called[0] + 1) or True)
        action._battle_progress_at = 0.0
        action._battle_progress_signature = None
        action._battle_recovery_deadline = None
        with patch.object(PRODUCE._hif_recovery, "now", return_value=0.0), \
                patch.object(COMMON, "wait_running", return_value=True, create=True):
            self.assertFalse(action._check_battle_progress(ctx, frame, network_checked=True))
        with patch.object(PRODUCE._hif_recovery, "now", return_value=120.0), \
                patch.object(COMMON, "wait_running", return_value=True, create=True):
            action._check_battle_progress(ctx, frame, network_checked=True)
        self.assertEqual(clicks, [(630, 130)])
        self.assertEqual(clear_called[0], 1)

        closed[0] = False
        clicks.clear()
        loop_action = _make_action()
        loop_action._load_config = lambda *_a: None
        loop_action._load_hif_battle_drink_policy = lambda: None
        loop_action._load_hif_sequences = lambda: None
        loop_action._wait_until_playable = lambda *_a, **_k: True
        loop_action._detect_battle_number = lambda *_a, **_k: 1
        loop_action._load_hif_battle_skip = lambda *_a: False
        loop_action._is_battle_end = lambda *_a, **_k: False
        loop_action._handle_move_cards = lambda *_a: False
        loop_action._is_drink_detail_open = lambda *_a: False
        loop_action._skip_battle_end_animation = lambda *_a: None

        cap_count = [0]

        def cap_stop():
            cap_count[0] += 1
            if cap_count[0] > 7:
                ctx.tasker.stopping = True
            return frame

        ctx.tasker.controller.post_screencap = lambda: NS(wait=lambda: NS(get=cap_stop))
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: cap_stop()), \
                patch.object(COMMON, "wait_running", return_value=True, create=True), \
                patch.object(COMMON, "get_task_battle_session", return_value=None):
            loop_action._run_battle(ctx, NS(node_name="Test"))
        self.assertEqual(clicks, [(630, 130)])

    def test_p0_wait_until_playable_uses_hif_screencap_300s_cap(self):
        action = _make_action()
        wall = _FakeClock(0.0)
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: "net"))),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False),
        )

        def retry_net(_c, _img):
            wall.advance(160.0)
            return True

        with patch.object(COMMON.time, "monotonic", wall.now), \
                patch.object(COMMON, "_hif_retry_network", side_effect=retry_net):
            with self.assertRaises(COMMON.HifBattleFatalError):
                action._wait_until_playable(ctx, confirmation_count=3)

    def test_unified_filtering_get_card_info_fallback_paired_and_occluded(self):
        frame = _frame(40)
        bright_box = [20, 885, 188, 250]
        _draw_bright_card(frame, bright_box)
        dark_box = [240, 885, 188, 250]
        results = [
            NS(label="useless", box=bright_box, score=0.90),
            NS(label="useless", box=dark_box, score=0.92),
            NS(label="cards", box=dark_box, score=0.60),
            NS(label="cards", box=[500, 885, 60, 250], score=0.95),
        ]
        sug, useless, cards, _sbox, best = PRODUCE.ProduceHIF__ProduceCardsAuto._get_card_info(results, image=frame)
        self.assertEqual((sug, useless, cards), (0, 1, 1))
        self.assertEqual(best, bright_box)

        action = _make_action()
        seen_lr = []
        action._identify_card = lambda _c, _img, _b, lr=None: (seen_lr.append(lr) or ("脚光+", 0.0))
        played = []
        action._play_a_card = lambda _c, b: (played.append(b) or True)
        action._play_fallback(NS(), frame, results)
        self.assertEqual(len(seen_lr), 1)
        self.assertEqual(played, [bright_box])

        fill_act = _make_action()
        hand3 = [([20, 884, 150, 250], 0.95), ([200, 884, 150, 250], 0.95), ([380, 884, 150, 250], 0.95)]
        fill_act._hif_bind_hand(hand3)
        fill_act._hif_detail_keys = {0: "A+", 1: "脚光+", 2: "C+"}
        raised0 = ([20, 858, 150, 250], 0.95)
        invalid_useless = [NS(label="useless", box=[200, 884, 60, 250], score=0.95)]
        filled = fill_act._hif_fill_occluded([raised0, hand3[2]], invalid_useless)
        self.assertEqual(len(filled), 3)


class SafeSpeedupAndDrinkOptimizationTest(unittest.TestCase):
    def test_drink_quick_prescreen_skips_pre_delay_on_all_skipped_without_absent_pollution(self):
        action = _make_action()
        action.hif_battle_number = 2
        action._drink_catalog_by_key = {COMMON._hif_drink_name_key(n): n for n in ("烏龍茶", "初星黒酢")}
        bar = _frame(60)
        rings = [NS(box=[27, 1165, 70, 70], score=0.95)]
        cups = [NS(box=[x + 19, 1178, 33, 43], score=0.85) for x in (111, 197, 282)]

        def reco(node, _img, **_k):
            if node == DRINK_RING:
                return NS(hit=True, all_results=rings, filtered_results=rings)
            if node == DRINK_CUP:
                return NS(hit=True, all_results=cups, filtered_results=cups)
            return NS(hit=False, all_results=[], filtered_results=[])

        caps = [0]
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: (caps.__setitem__(0, caps[0] + 1) or bar)))),
            ),
            run_recognition=reco,
        )
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {"烏龍茶": True},
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "烏龍茶", "score": 0.96, "margin": 0.25, "can_skip": True,
                "is_aojiru_candidate": False, "reason": "high_conf_other",
            },
        )
        action._detect_battle_ring_rarities = lambda *_a: {27: "R"}
        waits = []
        fake_cv2 = NS(resize=lambda img, *_a, **_k: img)
        with patch.object(COMMON, "wait_running", lambda _c, s, **_k: (waits.append(s) or True), create=True), \
                patch.object(_MODS["battle_drink"], "cv2", fake_cv2), \
                patch.object(_MODS["battle_drink"].hud_vision, "_is_playable_skip_card_bright", return_value=True):
            used = action._consume_battle_drinks(ctx, ["初星黒酢"], "test", max_uses=1, remember_absent=True)
        self.assertFalse(used)
        self.assertEqual(waits, [])
        self.assertEqual(caps[0], 1)
        self.assertEqual(action._drink_absent_names, set())

    def test_timed_drink_catchup_and_use_drink_identity_reuse(self):
        action = _make_action()
        action.hif_battle_number = 2
        action._drink_catalog_by_key = {COMMON._hif_drink_name_key("ブーストエキス"): "ブーストエキス"}
        action._drink_imported_names = ["ブーストエキス"]
        action._drink_default_timing = {"mode": "remaining_turn", "turn": 4}
        consumed = []
        action._consume_battle_drinks = lambda _c, names, *_a, **_k: (consumed.append(list(names)) or True)
        ctx = NS(tasker=NS(stopping=False))

        self.assertTrue(action._process_battle_drink_timing(ctx, 3))
        self.assertEqual(consumed, [["ブーストエキス"]])
        self.assertFalse(action._process_battle_drink_timing(ctx, 2))
        action._turn_epoch = 1
        self.assertFalse(action._process_battle_drink_timing(ctx, 2))

        use_act = _make_action()
        id_calls = [0]
        use_act._read_battle_drink_identity = lambda _c: (id_calls.__setitem__(0, id_calls[0] + 1) or ("ブーストエキス", "ブーストエキス"))
        use_act._find_drink_detail_actions = lambda _c, _img: {"use": [450, 1140, 100, 50]}
        use_act._click_drink_detail_action = lambda *_a, **_k: True
        use_act._wait_for_drink_detail = lambda *_a, **_k: True
        use_ctx = NS(tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())))))
        self.assertTrue(use_act._use_drink(use_ctx, initial_identity="ブーストエキス"))
        self.assertEqual(id_calls[0], 0)

    def test_turn_ocr_cache_frame2_prefetch_and_inactive_sequence_skips_hud(self):
        action = _make_action()
        frame = _frame(40)
        x, y, w, h = action.TURN_COUNT_ROI
        frame[y + 8 : y + h - 8, x + 18 : x + 28] = (250, 250, 250)
        ocr_calls = [0]

        def turn_reco(node, _img, pipeline_override=None):
            ocr_calls[0] += 1
            return NS(hit=True, filtered_results=[NS(text="5", box=[x, y, w, h])])

        ctx = NS(run_recognition=turn_reco)
        with patch.object(bv, "extra_turn_badge_state", return_value="absent"):
            self.assertEqual(action._read_turn_count(ctx, frame), 5)
            self.assertEqual(action._read_turn_count(ctx, frame), 5)
        self.assertEqual(ocr_calls[0], 1)

        play_act = _make_action()
        box = [100, 884, 188, 250]
        play_act._hif_bind_hand([(box, 0.95)])
        yolo_calls = [0]
        play_act._hif_frame_boxes = lambda *_a: (yolo_calls.__setitem__(0, yolo_calls[0] + 1) or [(box, 0.95)])
        play_act._hif_verify_play_target = lambda *_a, **_k: True
        play_act._hif_select_card = lambda *_a: None
        play_act._hif_play_prefetched = (frame, [(box, 0.95)], [])
        play_ctx = NS(tasker=NS(stopping=False))
        self.assertFalse(play_act._play_hif_card(play_ctx, box))
        self.assertEqual(yolo_calls[0], 0)
        self.assertIsNone(play_act._hif_play_prefetched)

        hud_act = _make_action()
        rules = {"国民的アイドル+": _rule(("脚光+",), target_policy="reserve_first")}
        hud_act._sequences = rules
        hud_act._followups = Followups(rules, source_allowed=hud_act._sequence_reserve_allowed)
        hud_act._sequence_conditions = {
            "国民的アイドル+": [{"metric": "buff:good_condition", "op": ">=", "value": 1}],
        }
        self.assertIn("buff:good_condition", hud_act._active_hud_metrics_for_hand([{"key": "国民的アイドル+"}]))
        self.assertIn("buff:good_condition", hud_act._active_hud_metrics_for_hand([{"key": "脚光+"}]))
        self.assertNotIn("buff:good_condition", hud_act._active_hud_metrics_for_hand([{"key": "存在感+"}]))
        hud_act._followups.released.add("国民的アイドル+")
        self.assertNotIn("buff:good_condition", hud_act._active_hud_metrics_for_hand([{"key": "脚光+"}]))

    def test_run_battle_skips_battle_end_on_skip_hit_allows_unknown_battle_first_turn_and_skips_click_delay(self):
        action = _make_action()
        box = [100, 884, 188, 250]
        frame = _frame(80)
        _draw_bright_card(frame, box)
        action._load_config = lambda *_a: None
        action._load_hif_battle_drink_policy = lambda: None
        action._load_hif_sequences = lambda: None
        action._wait_until_playable = lambda *_a, **_k: True
        action._detect_battle_number = lambda *_a, **_k: (setattr(action, "_last_turn_count", 9) or None)
        action._load_hif_battle_skip = lambda *_a: False
        action._read_turn_count = lambda *_a: 9
        action._handle_move_cards = lambda *_a: False
        action._is_drink_detail_open = lambda *_a: False
        action._identify_card_cached = lambda *_a: ("脚光+", 0.0)
        action._confirm_card_hand = lambda *_a, **_k: "stable"
        action._hif_probe_unknowns = lambda *_a, **_k: False

        first_turn_calls = []
        battle_end_calls = [0]
        waits = []
        action._process_battle_drink_timing = lambda _c, turn, first_turn=False: (
            first_turn_calls.append((turn, first_turn)) or False
        )
        action._is_battle_end = lambda *_a, **_k: (battle_end_calls.__setitem__(0, battle_end_calls[0] + 1) or False)

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame))),
            ),
            run_recognition=lambda node, *_a, **_k: (
                NS(hit=True) if node == SKIP else NS(hit=True, all_results=[NS(label="cards", box=box, score=0.95)])
            ),
        )
        action._decide = lambda *_a: {"type": "play", "box": box, "key": "脚光+"}
        action._play_a_card = lambda *_a: (setattr(ctx.tasker, "stopping", True) or True)

        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame), \
                patch.object(COMMON, "get_task_battle_session", return_value=None), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (waits.append(s) or True), create=True):
            self.assertTrue(action._run_battle(ctx, NS(node_name="Test")))

        self.assertIn((9, True), first_turn_calls)
        self.assertEqual(battle_end_calls[0], 0)
        self.assertEqual(waits, [0.2])


if __name__ == "__main__":
    unittest.main()
