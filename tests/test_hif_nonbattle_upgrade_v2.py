"""非战斗 + 号修复、拿卡三页全扫回点复核、换卡继承强化 +、删卡/复制排序与中场商店动态门禁/等待回归测试。"""
from __future__ import annotations

import contextlib
import pathlib
import sys
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import strategy_v2  # noqa: E402
from tests.test_hif_behavior import STUB_MODULES, _ABSENT_V2_PATH, _Context, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
DECK = _MODS["deck"]
DRINKS = _MODS["drinks"]
MID = _MODS["mid_events"]
SHOP = _MODS["shop"]

SWAP_CLS = DECK.ProduceHIF__ProduceHIFCardSwapAuto
EXCHANGE_CLS = DECK.ProduceHIF__ProduceHIFExchangeAuto
DELETE_CLS = DECK.ProduceHIF__ProduceHIFCardDeleteAuto
COPY_CLS = DECK.ProduceHIF__ProduceHIFCardCopyAuto
SUPPLY_CLS = DECK.ProduceHIF__ProduceHIFSupplyCardAuto
CARD_GET_CLS = MID.ProduceHIFCardGetAuto
CONSULT_CLS = SHOP.ProduceHIF__ProduceHIFConsultAuto


@contextlib.contextmanager
def _virtual_clock(start: float = 100.0):
    clock = [float(start)]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        clock[0] += max(0.0, float(seconds))

    with patch.object(time, "monotonic", side_effect=fake_monotonic), \
            patch.object(time, "sleep", side_effect=fake_sleep), \
            patch.object(DECK.time, "monotonic", side_effect=fake_monotonic), \
            patch.object(SHOP.time, "monotonic", side_effect=fake_monotonic), \
            patch.object(COMMON.time, "monotonic", side_effect=fake_monotonic), \
            patch.object(COMMON.time, "sleep", side_effect=fake_sleep):
        yield clock


def _blank_720p(fill: int = 35) -> np.ndarray:
    return np.full((1280, 720, 3), fill, dtype=np.uint8)


def _paint_orange_corners(frame: np.ndarray, pos: tuple[int, int], half: int = 62) -> None:
    x, y, w, h = pos[0] - half, pos[1] - half, half * 2, half * 2
    for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
        left, top = max(0, cx - 12), max(0, cy - 12)
        right, bottom = min(720, cx + 16), min(1280, cy + 16)
        rows, cols = np.ogrid[top:bottom, left:right]
        outside = (cols < x + 2) | (cols >= x + w - 2) | (rows < y + 2) | (rows >= y + h - 2)
        region = frame[top:bottom, left:right]
        region[outside] = (30, 150, 250)


def _make_exchange_deck_frame(filled_count: int, *, disabled_indices: set[int] = ()) -> np.ndarray:
    frame = _blank_720p(30)
    rng = np.random.default_rng(42)
    for idx in range(filled_count):
        x, y = EXCHANGE_CLS.CARD_GRID[idx]
        if idx in disabled_indices:
            patch_img = rng.integers(55, 130, (112, 112, 3), dtype=np.uint8)
        else:
            patch_img = rng.integers(140, 255, (112, 112, 3), dtype=np.uint8)
        frame[y - 56 : y + 56, x - 56 : x + 56] = patch_img
    return frame


def _v2_view(
    *,
    profession: str = "集中",
    preferred_ids: list[int] | None = None,
    preferred_names: list[str] | None = None,
    swap_out_names: list[str] | None = None,
    swap_out_options: dict | None = None,
    swap_out_upgrade_policy: str = "prefer_unupgraded",
    swap_out_upgrade_preferences: dict[str, str] | None = None,
    priority_names: list[str] | None = None,
    custom_names: list[str] | None = None,
    second_swap_mode: str = "none",
) -> dict:
    return {
        "profession": profession,
        "schedule": {
            "second_swap_mode": second_swap_mode,
            "teacher_event": False,
            "lesson_redraw": False,
            "supply_redraw": False,
        },
        "battle": {
            "priority_card_names": list(priority_names or []),
            "hold_priority_names": [],
            "required_hud_metrics": set(),
        },
        "acquisition": {
            "preferred_card_ids": list(preferred_ids or []),
            "preferred_card_names": list(preferred_names or []),
            "swap_out_card_names": list(swap_out_names or []),
            "swap_out_options": dict(swap_out_options or {}),
            "swap_out_upgrade_policy": swap_out_upgrade_policy,
            "swap_out_upgrade_preferences": dict(swap_out_upgrade_preferences or {}),
            "custom_card_names": list(custom_names or []),
        },
    }


class _NonbattleBase(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        COMMON.clear_last_good_strategy_cache()
        SWAP_CLS.reset_delete_card_state()
        SWAP_CLS.reset_redraw_state()
        SUPPLY_CLS._card_received_task_id = None
        SUPPLY_CLS._card_received_until = 0.0
        self.addCleanup(SWAP_CLS.reset_delete_card_state)
        self.addCleanup(SWAP_CLS.reset_redraw_state)
        self.addCleanup(COMMON.clear_task_strategy_snapshot)


class SupplyNamePreservePlusAndLogCleanupTests(_NonbattleBase):
    def test_supply_name_from_results_preserves_trailing_plus_and_split_plus_token(self):
        res = lambda text, x, y=495, w=180, h=30: NS(text=text, box=[x, y, w, h])
        parse = SUPPLY_CLS._supply_name_from_results

        self.assertEqual(parse([res("私がスター+", 210)]), "私がスター+")
        self.assertEqual(parse([res("私がスター＋", 210)]), "私がスター+")
        self.assertEqual(parse([res("D", 130, 495, 20), res("私がスター+", 210)]), "私がスター+")
        self.assertEqual(parse([res("D私がスター+", 125)]), "私がスター+")
        self.assertEqual(parse([res("D私がスター", 125)]), "私がスター")
        self.assertEqual(parse([res("脚光-2+", 210)]), "脚光+")
        self.assertEqual(parse([res("私がスター", 210, 495, 160), res("+", 372, 495, 22)]), "私がスター+")
        self.assertEqual(parse([res("私がスター", 210, 495, 160), res("＋", 374, 496, 22)]), "私がスター+")
        # 左侧孤立 + 不拼接，下方效果文字与右侧费用继续排除
        self.assertEqual(parse([res("+", 130, 495, 22), res("私がスター", 210, 495, 160)]), "私がスター")
        self.assertEqual(parse([res("+", 210, 495, 22)]), "")
        self.assertEqual(parse([res("体力消費4", 128, 553, 146, 30)]), "")

    def test_supply_fallback_uses_preserved_plus_to_prefer_upgraded_card(self):
        supply = SUPPLY_CLS()
        slots = supply.SUPPLY_CARD_SLOTS
        supply._last_scanned_candidates = [
            (slots[0], "軽い足取り"),
            (slots[1], "軽い足取り+"),
            (slots[2], "表現の基本"),
        ]
        ctx = _Context({DECK.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
        with patch.object(COMMON, "_safe_profession_view", return_value=_v2_view()), \
                patch.object(DECK, "_detect_recommended_slot", return_value=None):
            chosen = supply._choose_fallback_slot(ctx)
        self.assertEqual(chosen, slots[1])

    def test_nonbattle_logs_strip_pseudo_plus_and_print_real_ocr_name(self):
        ctx = _Context({DECK.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
        view = _v2_view(
            preferred_ids=[419, 720],
            preferred_names=["静かな意志+", "最高傑作"],
            swap_out_names=["スポットライト+", "思考の基本+"],
        )
        with patch.object(COMMON, "_safe_profession_view", return_value=view), \
                patch.object(DECK.logger, "debug") as debug_log, \
                patch.object(DECK.logger, "info") as info_log:
            SWAP_CLS()._load_swap_want(ctx)
            EXCHANGE_CLS()._replacement_targets(ctx, include_recorded_a=False)
        msgs = [str(call.args[0]) for call in debug_log.call_args_list]
        self.assertTrue(any("优先获取卡名单=['静かな意志', '最高傑作']" in m for m in msgs), msgs)
        self.assertTrue(any("优先换出名单=['スポットライト', '思考の基本']" in m for m in msgs), msgs)
        self.assertEqual(info_log.call_args_list, [])

        # HIF交换 回退基本卡日志必须打印实机 OCR 卡名（含/不含 +）而非剥离后的泛称
        clicks = []
        ctx_ex = _Context({DECK.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
        ctx_ex.tasker = NS(
            stopping=False,
            controller=NS(post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: None)),
        )
        action = EXCHANGE_CLS()
        action.CARD_GRID = [(10, 10), (20, 20)]
        names = {(10, 10): "パフォーマンスの基本+", (20, 20): "達成感"}
        action._wait_stable_name = lambda _c: (object(), names[clicks[-1]])
        action._customized_card = lambda _img: False
        action._confirm_exchange = lambda *_a: True
        with patch.object(COMMON, "_safe_profession_view", return_value=view), \
                patch.object(COMMON.time, "sleep"), \
                patch.object(DECK.logger, "info") as ex_log:
            self.assertTrue(action.run(ctx_ex, None))
        ex_msgs = [str(call.args[0]) for call in ex_log.call_args_list]
        self.assertTrue(any("改换出基本卡「パフォーマンスの基本+」" in m for m in ex_msgs), ex_msgs)
        self.assertFalse(any("思考の基本+" in m for m in ex_msgs), ex_msgs)


class AcquisitionFullScanReverifyAndLrEarlyStopTests(_NonbattleBase):
    def test_card_swap_full_scan_rank_plus_lr_early_stop_and_reverify(self):
        slots = SWAP_CLS.CARD_SLOTS

        # 1) [rank0未强化, rank1+, rank0+] -> 不在槽0早停，扫到槽2选 rank0+，无需回点
        action = SWAP_CLS()
        clicks = []
        next_clicks = []
        card_map = {slots[0]: "静かな意志", slots[1]: "国民的アイドル+", slots[2]: "静かな意志+"}
        action._click = lambda _c, pos: clicks.append(pos)
        action._wait_stable_card_name = lambda _c: (object(), card_map[clicks[-1]])
        action._click_next = lambda _c: next_clicks.append(True)
        specs = [{"name": "静かな意志+", "card_id": 419}, {"name": "国民的アイドル+", "card_id": 163}]
        self.assertTrue(action._scan(_Context({}), specs, None))
        self.assertEqual(clicks, list(slots))
        self.assertEqual(next_clicks, [True])
        self.assertEqual(SWAP_CLS._last_incoming_swap_card[1:5], ("静かな意志+", True, True, True))

        # 2) [rank0未强化, 非目标, 非目标] -> 全扫3格后回点槽0并复核未强化态再点次へ
        action2 = SWAP_CLS()
        clicks2 = []
        next2 = []
        card_map2 = {slots[0]: "静かな意志", slots[1]: "表現の基本", slots[2]: "準備運動"}
        action2._click = lambda _c, pos: clicks2.append(pos)
        action2._wait_stable_card_name = lambda _c: (object(), card_map2[clicks2[-1]])
        action2._click_next = lambda _c: next2.append(True)
        self.assertTrue(action2._scan(_Context({}), specs, None))
        self.assertEqual(clicks2, [slots[0], slots[1], slots[2], slots[0]])
        self.assertEqual(next2, [True])
        self.assertEqual(SWAP_CLS._last_incoming_swap_card[1:5], ("静かな意志", True, False, True))

        # 3) rank0 已强化 -> 槽0立即早停（1 次点击）
        action3 = SWAP_CLS()
        clicks3 = []
        action3._click = lambda _c, pos: clicks3.append(pos)
        action3._wait_stable_card_name = lambda _c: (object(), "静かな意志+")
        action3._click_next = lambda _c: None
        self.assertTrue(action3._scan(_Context({}), specs, None))
        self.assertEqual(clicks3, [slots[0]])

        # 4) rank0 不可强化 LR（最高傑作 id=720）-> 槽0立即早停（1 次点击）
        action4 = SWAP_CLS()
        clicks4 = []
        action4._click = lambda _c, pos: clicks4.append(pos)
        action4._wait_stable_card_name = lambda _c: (object(), "最高傑作")
        action4._click_next = lambda _c: None
        self.assertTrue(action4._scan(_Context({}), [{"name": "最高傑作", "card_id": 720}], None))
        self.assertEqual(clicks4, [slots[0]])
        self.assertEqual(SWAP_CLS._last_incoming_swap_card[1:5], ("最高傑作", True, False, False))

        # 5) 回点复核时 + 状态变化（初扫 静かな意志+，回点误读 静かな意志）-> 重试失败后绝不点次へ
        action5 = SWAP_CLS()
        clicks5 = []
        reads5 = iter(["静かな意志+", "表現の基本", "準備運動", "静かな意志", "静かな意志", "静かな意志"])
        action5._click = lambda _c, pos: clicks5.append(pos)
        action5._wait_stable_card_name = lambda _c: (object(), next(reads5))
        action5._click_next = Mock(side_effect=AssertionError("复核失败时严禁点次へ"))
        specs_rank1 = [{"name": "国民的アイドル+", "card_id": 163}, {"name": "静かな意志+", "card_id": 419}]
        self.assertFalse(action5._scan(_Context({}), specs_rank1, None))
        self.assertTrue(action5._last_scan_verify_failed)

    def test_supply_card_full_scan_reverify_and_lr_early_stop(self):
        swap = SWAP_CLS()
        slots = SUPPLY_CLS.SUPPLY_CARD_SLOTS
        specs = [{"name": "静かな意志+", "card_id": 419}, {"name": "国民的アイドル+", "card_id": 163}]

        # 1) [rank0未强化, rank0+, 非目标] -> 槽1命中 rank0+ 早停，不扫槽2
        supply1 = SUPPLY_CLS()
        clicks1 = []
        map1 = {slots[0]: "静かな意志", slots[1]: "静かな意志+", slots[2]: "表現の基本"}
        supply1._click = lambda _c, pos: clicks1.append(pos)
        supply1._wait_supply_card_name = lambda _c: map1[clicks1[-1]]
        self.assertTrue(supply1._scan_wanted_card(_Context({}), swap, specs))
        self.assertEqual(clicks1, [slots[0], slots[1]])

        # 2) [rank0未强化, 非目标, 非目标] -> 全扫后回点槽0复核
        supply2 = SUPPLY_CLS()
        clicks2 = []
        map2 = {slots[0]: "静かな意志", slots[1]: "表現の基本", slots[2]: "準備運動"}
        supply2._click = lambda _c, pos: clicks2.append(pos)
        supply2._wait_supply_card_name = lambda _c: map2[clicks2[-1]]
        self.assertTrue(supply2._scan_wanted_card(_Context({}), swap, specs))
        self.assertEqual(clicks2, [slots[0], slots[1], slots[2], slots[0]])

        # 3) rank0 不可强化 LR（最高傑作）-> 槽0早停
        supply3 = SUPPLY_CLS()
        clicks3 = []
        supply3._click = lambda _c, pos: clicks3.append(pos)
        supply3._wait_supply_card_name = lambda _c: "最高傑作"
        self.assertTrue(supply3._scan_wanted_card(_Context({}), swap, [{"name": "最高傑作", "card_id": 720}]))
        self.assertEqual(clicks3, [slots[0]])

        # 4) 回点复核失败 -> run() 中止返回 False，绝不点受け取る
        supply4 = SUPPLY_CLS()
        clicks4 = []
        reads4 = iter(["静かな意志+", "表現の基本", "準備運動", "表現の基本", "表現の基本", "表現の基本"])
        supply4._is_card_screen = lambda *_a: True
        supply4._click = lambda _c, pos: clicks4.append(pos)
        supply4._wait_supply_card_name = lambda _c: next(reads4)
        ctx4 = _Context({DECK.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
        ctx4.tasker = NS(
            stopping=False,
            controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
        )
        with patch.object(SWAP_CLS, "_load_swap_want", return_value=[{"name": "国民的アイドル+"}, {"name": "静かな意志+"}]):
            self.assertFalse(supply4.run(ctx4, NS(task_detail=NS(task_id=55))))
        self.assertNotIn(SUPPLY_CLS.RECEIVE_POS, clicks4)

    def test_mid_events_card_get_full_scan_plus_preference_lr_early_stop_and_plus_reverify(self):
        def run_card_get(slot_names, preferred, *, reverify_override=None):
            slots = CARD_GET_CLS.CARD_SLOTS
            state = {"selected": None, "confirmed": False, "scan_done": False}
            clicks = []
            frame = _blank_720p(100)

            def run_rec(node, _img, pipeline_override=None):
                param = (pipeline_override or {}).get(node, {})
                if param.get("recognition") == "TemplateMatch":
                    if param.get("template") == CARD_GET_CLS.CONFIRM_TEMPLATE and state["selected"] is not None:
                        return NS(hit=True, filtered_results=[NS(box=[280, 1060, 152, 62], score=0.95)])
                    return NS(hit=False, filtered_results=[])
                roi = param.get("roi")
                if roi == CARD_GET_CLS.PROMPT_ROI and not state["confirmed"]:
                    return NS(hit=True, filtered_results=[NS(text="受け取るスキルカードを選んでください", box=[110, 560, 500, 42])])
                if roi == CARD_GET_CLS.CARD_NAME_ROI and state["selected"] is not None and not state["confirmed"]:
                    nm = (
                        reverify_override
                        if (reverify_override is not None and state["scan_done"])
                        else slot_names[state["selected"]]
                    )
                    return NS(hit=True, filtered_results=[NS(text=nm, box=[140, 498, 280, 34])])
                return NS(hit=False, filtered_results=[])

            def on_click(x, y):
                clicks.append((x, y))
                for idx, (sx, sy) in enumerate(slots):
                    if abs(x - sx) <= 25 and abs(y - sy) <= 25:
                        if state["selected"] == len(slots) - 1:
                            state["scan_done"] = True
                        state["selected"] = idx
                        break
                else:
                    if y >= 1040:
                        state["confirmed"] = True
                return NS(wait=lambda: NS(succeeded=True))

            ctx = NS(
                tasker=NS(
                    stopping=False,
                    controller=NS(
                        post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                        post_click=on_click,
                    ),
                ),
                run_recognition=run_rec,
                get_node_data=lambda name: {"max_hit": 2} if name == "ProduceHIF__ProduceHIFProfessionFlag" else {},
            )
            action = CARD_GET_CLS()
            with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=_v2_view(preferred_names=preferred)):
                ok = action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardGetFlag"))
            return ok, clicks, state

        # 1) [静かな意志, 表現の基本, 静かな意志+] -> 不在槽0早停，扫描选槽2的 + 版
        ok1, clicks1, state1 = run_card_get(["静かな意志", "表現の基本", "静かな意志+"], ["静かな意志+"])
        self.assertTrue(ok1)
        self.assertEqual(state1["selected"], 2)
        self.assertEqual(clicks1, [(220, 885), (360, 885), (500, 885), (356, 1091)])

        # 2) rank0 不可强化 LR（最高傑作）在槽0 -> 立即早停（1 槽 + 确认）
        ok2, clicks2, state2 = run_card_get(["最高傑作", "表現の基本", "愛嬌"], ["最高傑作"])
        self.assertTrue(ok2)
        self.assertEqual(state2["selected"], 0)
        self.assertEqual(clicks2, [(220, 885), (356, 1091)])

        # 3) 回点复核时 + 状态不一致 -> 放弃盲领返回 False
        ok3, clicks3, state3 = run_card_get(
            ["静かな意志+", "表現の基本", "愛嬌"],
            ["国民的アイドル+", "静かな意志+"],
            reverify_override="静かな意志",
        )
        self.assertFalse(ok3)
        self.assertFalse(state3["confirmed"])
        self.assertNotIn((356, 1091), clicks3)

    def test_card_swap_reverify_skips_reclick_when_orange_selected_and_closes_detail_safely(self):
        slots = SWAP_CLS.CARD_SLOTS
        # 1) 目标槽已带橙框 -> 回点复核不重复点槽，直接校验稳态卡名 + 强化态
        frame_orange = _blank_720p(80)
        _paint_orange_corners(frame_orange, slots[0])
        action = SWAP_CLS()
        clicks = []
        action._click = lambda _c, pos: clicks.append(pos)
        action._wait_stable_card_name = lambda _c: (frame_orange, "静かな意志+")
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame_orange))),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
        )
        verified = action._reselect_and_verify_candidate(
            ctx, slots[0], list(slots), expected_name="静かな意志+", expected_upgraded=True
        )
        self.assertEqual(verified, "静かな意志+")
        self.assertEqual(clicks, [])

        # 2) 回点时误开スキルカード詳細 -> 自动点击閉じる（避开戻す）后重选并复核通过
        detail_open = [True]
        close_clicks = []
        plain_frame = _blank_720p(80)
        action2 = SWAP_CLS()
        slot_clicks = []
        action2._click = lambda _c, pos: slot_clicks.append(pos)
        action2._wait_stable_card_name = lambda _c: (frame_orange, "静かな意志")

        def run_rec(_node, _img, pipeline_override=None):
            cfg = (pipeline_override or {}).get("ProduceHIF__ProduceRecognitionScore", {})
            roi = cfg.get("roi")
            if detail_open[0] and roi == DECK._CANDIDATE_DETAIL_TITLE_ROI:
                return NS(hit=True, filtered_results=[NS(text="スキルカード詳細", box=[140, 110, 260, 42])])
            if detail_open[0] and roi == DECK._CANDIDATE_DETAIL_CLOSE_ROI:
                return NS(hit=True, filtered_results=[NS(text="閉じる", box=[260, 1150, 160, 50])])
            return NS(hit=False, filtered_results=[])

        def post_click(x, y):
            close_clicks.append((x, y))
            if abs(x - 340) <= 30 and abs(y - 1175) <= 30:
                detail_open[0] = False
            return NS(wait=lambda: None)

        ctx2 = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: plain_frame)),
                    post_click=post_click,
                ),
            ),
            run_recognition=run_rec,
        )
        with patch.object(COMMON.time, "sleep"):
            verified2 = action2._reselect_and_verify_candidate(
                ctx2, slots[0], list(slots), expected_name="静かな意志", expected_upgraded=False
            )
        self.assertEqual(verified2, "静かな意志")
        self.assertEqual(close_clicks, [(340, 1175)])
        self.assertEqual(slot_clicks, [slots[0]])


class SwapOutInheritUpgradeAndGridRulesTests(_NonbattleBase):
    def _run_exchange_scenario(
        self,
        deck_cards: list[tuple[str, bool]],
        *,
        swap_out_names: list[str] | None = None,
        swap_out_options: dict | None = None,
        swap_out_upgrade_policy: str = "prefer_unupgraded",
        swap_out_upgrade_preferences: dict[str, str] | None = None,
        second_swap_mode: str = "none",
        incoming: tuple | None = None,
        exchange_count: int = 0,
        recorded_a: str | None = None,
        swap_active: bool = False,
        priority_names: list[str] | None = None,
        custom_names: list[str] | None = None,
    ) -> tuple[bool, tuple[int, int] | None, list[str]]:
        clicks: list[tuple[int, int]] = []
        chosen_slot: list[tuple[int, int]] = []
        grid = [(100 + i * 50, 700) for i in range(len(deck_cards))]
        ctx = _Context({DECK.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
        ctx.tasker = NS(
            stopping=False,
            controller=NS(post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: None)),
        )
        action = EXCHANGE_CLS()
        action.CARD_GRID = grid
        action._wait_stable_name = lambda _c: (clicks[-1], deck_cards[grid.index(clicks[-1])][0])
        action._customized_card = lambda img: deck_cards[grid.index(img)][1]

        def fake_confirm(_c, img):
            chosen_slot.append(img)
            return True

        action._confirm_exchange = fake_confirm
        view = _v2_view(
            swap_out_names=swap_out_names or [],
            swap_out_options=swap_out_options or {},
            swap_out_upgrade_policy=swap_out_upgrade_policy,
            swap_out_upgrade_preferences=swap_out_upgrade_preferences or {},
            second_swap_mode=second_swap_mode,
            priority_names=priority_names or [],
            custom_names=custom_names or [],
        )
        SWAP_CLS._delete_card_exchange_count = exchange_count
        SWAP_CLS._delete_card_a = recorded_a
        SWAP_CLS._delete_card_swap_active = swap_active
        SWAP_CLS._delete_card_swap_task_id = None
        SWAP_CLS._last_incoming_swap_card = incoming
        with patch.object(COMMON, "_safe_profession_view", return_value=view), \
                patch.object(COMMON.time, "sleep"), \
                patch.object(DECK.logger, "info") as info_log:
            ok = action.run(ctx, None)
        logs = [str(call.args[0]) for call in info_log.call_args_list]
        return ok, (chosen_slot[-1] if chosen_slot else None), logs

    def test_incoming_swap_context_task_id_isolation_and_consumption(self):
        tok1 = COMMON._CURRENT_TASK_ID.set(1001)
        try:
            SWAP_CLS._record_incoming_swap_card("魅惑のパフォーマンス", is_preferred_hit=True)
            self.assertEqual(
                SWAP_CLS._get_incoming_swap_card_for_task(),
                (1001, "魅惑のパフォーマンス", True, False, True),
            )
        finally:
            COMMON._CURRENT_TASK_ID.reset(tok1)

        tok2 = COMMON._CURRENT_TASK_ID.set(2002)
        try:
            self.assertIsNone(SWAP_CLS._get_incoming_swap_card_for_task())
        finally:
            COMMON._CURRENT_TASK_ID.reset(tok2)

        # _confirm_exchange 完成后清空上下文，防后续随机换卡误继承
        tok1b = COMMON._CURRENT_TASK_ID.set(1001)
        try:
            ex = EXCHANGE_CLS()
            ex._click_text = lambda *_a: True
            ex._wait_exchange_closed = lambda _c: True
            ctx = _Context({})
            ctx.tasker = NS(stopping=False)
            with patch.object(COMMON.time, "sleep"):
                self.assertTrue(ex._confirm_exchange(ctx, object()))
            self.assertIsNone(SWAP_CLS._last_incoming_swap_card)
        finally:
            COMMON._CURRENT_TASK_ID.reset(tok1b)

    def test_exchange_upgrade_policy_and_second_swap_modes_matrix(self):
        # 格0 为 + 版，格1 为未强化版
        deck_basic = [("パフォーマンスの基本+", False), ("パフォーマンスの基本", False)]

        # 1) prefer_unupgraded：即便是优先获取未强化新卡，仍优先换出未强化版
        ok, pos, _ = self._run_exchange_scenario(
            deck_basic,
            swap_out_upgrade_policy="prefer_unupgraded",
            incoming=(None, "魅惑のパフォーマンス", True, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))

        # 2) inherit_for_preferred + 优先获取未强化可强化新卡 -> 优先换出 + 版以继承强化，日志明示
        ok, pos, logs = self._run_exchange_scenario(
            deck_basic,
            swap_out_upgrade_policy="inherit_for_preferred",
            incoming=(None, "魅惑のパフォーマンス", True, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (100, 700))
        self.assertTrue(any("触发继承强化+" in m for m in logs), logs)

        # 3) inherit_for_preferred + 非优先兜底 SSR（is_preferred=False）-> 绝不烧 +，且日志写明未触发原因
        ok, pos, logs_np = self._run_exchange_scenario(
            deck_basic,
            swap_out_upgrade_policy="inherit_for_preferred",
            incoming=(None, "魅惑のパフォーマンス", False, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))
        self.assertTrue(any("不在优先获取名单，未触发继承 +" in m for m in logs_np), logs_np)

        # 4) inherit_for_preferred + 新卡已带 + -> 绝不白烧 +，且日志写明已是强化版
        ok, pos, logs_up = self._run_exchange_scenario(
            deck_basic,
            swap_out_upgrade_policy="inherit_for_preferred",
            incoming=(None, "魅惑のパフォーマンス+", True, True, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))
        self.assertTrue(any("已是强化版，无需继承 +" in m for m in logs_up), logs_up)

        # 5) inherit_for_preferred + 不可强化 LR（最高傑作）-> 绝不白烧 +，且日志写明不可强化
        ok, pos, logs_lr = self._run_exchange_scenario(
            deck_basic,
            swap_out_upgrade_policy="inherit_for_preferred",
            incoming=(None, "最高傑作", True, False, False),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))
        self.assertTrue(any("不可强化，无需继承 +" in m for m in logs_lr), logs_lr)

        # 6) prefer_upgraded + 非优先未强化可强化卡 -> 换出 + 版；新卡已 + 或 LR -> 回落未强化
        ok, pos, _ = self._run_exchange_scenario(
            deck_basic,
            swap_out_upgrade_policy="prefer_upgraded",
            incoming=(None, "衝動", False, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (100, 700))

        ok, pos, _ = self._run_exchange_scenario(
            deck_basic,
            swap_out_upgrade_policy="prefer_upgraded",
            incoming=(None, "最高傑作", False, False, False),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))

        # 7) consult_delete 下 Swap#1 与 Swap#2 均绝不烧 +（即便策略为 prefer_upgraded 或单卡覆写 prefer_upgraded）
        for ex_count in (0, 1):
            with self.subTest(consult_delete_swap=ex_count):
                ok, pos, logs = self._run_exchange_scenario(
                    deck_basic,
                    swap_out_upgrade_policy="prefer_upgraded",
                    swap_out_upgrade_preferences={"パフォーマンスの基本": "prefer_upgraded"},
                    second_swap_mode="consult_delete",
                    incoming=(None, "衝動", True, False, True),
                    exchange_count=ex_count,
                    swap_active=True,
                )
                self.assertTrue(ok)
                self.assertEqual(pos, (150, 700))
                self.assertTrue(any("相谈删卡模式不触发继承强化+" in m for m in logs), logs)

        # 8) prefer_first_out Swap#1：未强化可强化 a 视作强化中转载体，触发继承 +；若 a 已强化或 LR 则保 +
        ok, pos, logs = self._run_exchange_scenario(
            deck_basic,
            swap_out_upgrade_policy="inherit_for_preferred",
            second_swap_mode="prefer_first_out",
            incoming=(None, "軽い足取り", False, False, True),
            exchange_count=0,
            swap_active=True,
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (100, 700))
        self.assertTrue(any("首次换入中转卡" in m and "触发继承强化+" in m for m in logs), logs)

        ok, pos, _ = self._run_exchange_scenario(
            deck_basic,
            swap_out_upgrade_policy="inherit_for_preferred",
            second_swap_mode="prefer_first_out",
            incoming=(None, "軽い足取り+", False, True, True),
            exchange_count=0,
            swap_active=True,
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))

        # 9) prefer_first_out Swap#2：targets[0]=a，卡组同时有 a+ 和 a -> 按本次换入卡决定换出 a+ 还是 a
        deck_a = [("軽い足取り+", False), ("軽い足取り", False), ("パフォーマンスの基本", False)]
        ok, pos, _ = self._run_exchange_scenario(
            deck_a,
            swap_out_upgrade_policy="inherit_for_preferred",
            second_swap_mode="prefer_first_out",
            incoming=(None, "静かな意志", True, False, True),
            exchange_count=1,
            recorded_a="軽い足取り",
            swap_active=True,
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (100, 700))  # 换出 a+ 让 静かな意志 继承 +

        ok, pos, _ = self._run_exchange_scenario(
            deck_a,
            swap_out_upgrade_policy="inherit_for_preferred",
            second_swap_mode="prefer_first_out",
            incoming=(None, "静かな意志+", True, True, True),
            exchange_count=1,
            recorded_a="軽い足取り",
            swap_active=True,
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))  # 新卡已带 +，换出未强化 a 保留 a+

    def test_exchange_hard_weight_order_and_per_card_override(self):
        # 1) 绝不为继承 + 牺牲定制卡：格0 定制+ vs 格1 未定制未强化 -> 必须换出格1
        ok, pos, _ = self._run_exchange_scenario(
            [("スポットライト+", True), ("スポットライト", False)],
            swap_out_names=["スポットライト+"],
            swap_out_options={"スポットライト": (True, True)},
            swap_out_upgrade_policy="inherit_for_preferred",
            incoming=(None, "魅惑のパフォーマンス", True, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))

        # 2) protect_from_swap_out(allow_customized=False) 最高优先：格0 定制受保护 -> 绝不换出，换格1
        ok, pos, _ = self._run_exchange_scenario(
            [("スポットライト+", True), ("思考の基本", False)],
            swap_out_names=["スポットライト+", "思考の基本+"],
            swap_out_options={"スポットライト": (True, False)},
            swap_out_upgrade_policy="prefer_upgraded",
            incoming=(None, "魅惑のパフォーマンス", True, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))

        # 3) 换出名单顺位高于 upgrade_rank：顺位1 未强化 必须胜过 顺位2 已强化+
        ok, pos, _ = self._run_exchange_scenario(
            [("思考の基本+", False), ("スポットライト", False)],
            swap_out_names=["スポットライト+", "思考の基本+"],
            swap_out_upgrade_policy="inherit_for_preferred",
            incoming=(None, "魅惑のパフォーマンス", True, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))

        # 4) 逐卡覆写：全局 prefer_upgraded 下单卡设 prefer_unupgraded -> 该卡仍保留 +
        ok, pos, _ = self._run_exchange_scenario(
            [("思考の基本+", False), ("思考の基本", False)],
            swap_out_names=["思考の基本+"],
            swap_out_upgrade_policy="prefer_upgraded",
            swap_out_upgrade_preferences={"思考の基本": "prefer_unupgraded"},
            incoming=(None, "魅惑のパフォーマンス", True, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))

        # 5) 逐卡覆写：全局 prefer_unupgraded 下单卡设 prefer_upgraded -> 换出该卡 + 版
        ok, pos, _ = self._run_exchange_scenario(
            [("思考の基本+", False), ("思考の基本", False)],
            swap_out_names=["思考の基本+"],
            swap_out_upgrade_policy="prefer_unupgraded",
            swap_out_upgrade_preferences={"思考の基本": "prefer_upgraded"},
            incoming=(None, "魅惑のパフォーマンス", False, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (100, 700))

        # 6) 无基本卡 safe 兜底：定制 + 卡绝不被优先于未定制卡换出，且优先级/高稀有保护线不被 + 击穿
        ok, pos, _ = self._run_exchange_scenario(
            [("軽い足取り+", True), ("軽い足取り", False)],
            swap_out_names=[],
            swap_out_upgrade_policy="prefer_upgraded",
            incoming=(None, "魅惑のパフォーマンス", True, False, True),
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))

        # safe 兜底：priority 卡（即使带 +）绝不越过普通 R 卡换出
        ok, pos, _ = self._run_exchange_scenario(
            [("静かな意志+", False), ("軽い足取り", False)],
            swap_out_names=[],
            swap_out_upgrade_policy="prefer_upgraded",
            incoming=(None, "魅惑のパフォーマンス", True, False, True),
            priority_names=["静かな意志+"],
        )
        self.assertTrue(ok)
        self.assertEqual(pos, (150, 700))

    def test_exchange_skips_scroll_when_12th_slot_is_disabled(self):
        frame_12_disabled = _make_exchange_deck_frame(12, disabled_indices={11})
        clicks, swipes = [], []
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: None)),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[]),
        )
        action = EXCHANGE_CLS()
        action._has_exchange_icon = lambda _c, _img: True
        action._replacement_targets = lambda _c: ["不存在目标", action.TARGET]
        action._swap_out_options = lambda _c: {}
        action._swap_out_upgrade_settings = lambda _c: ("prefer_unupgraded", {})
        action._customized_card = lambda _img: False
        action._list_image = lambda _c: frame_12_disabled
        action._wait_stable_name = lambda _c: (
            frame_12_disabled,
            "思考の基本" if clicks[-1] == action.CARD_GRID[0] else "其他卡+",
        )
        action._swipe_list = lambda _c, d: swipes.append(d) or True
        with patch.object(COMMON.time, "sleep"), \
                patch.object(action, "_confirm_exchange", return_value=True) as confirm:
            self.assertTrue(action.run(ctx, None))
        self.assertEqual(swipes, [])
        self.assertEqual(len(clicks), 11 + 1)
        confirm.assert_called_once()

    def test_delete_card_prefers_unupgraded_and_copy_card_prefers_upgraded(self):
        def run_grid_action(cls, names, targets, *, custom_flags=None):
            action = cls()
            action.CARD_GRID = [(100 + i * 50, 457) for i in range(len(names))]
            clicks = []
            confirmed = []
            ctx = NS(
                tasker=NS(
                    stopping=False,
                    controller=NS(
                        post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: None),
                        post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
                    ),
                )
            )
            action.wait_for_delete_page = lambda _c: True
            action._load_swap_out_options = lambda _c: {}
            action._wait_stable_card_name = lambda _c: (
                clicks[-1],
                names[action.CARD_GRID.index(clicks[-1])],
            )
            if custom_flags is not None:
                action._customized_card_info = lambda img: custom_flags[action.CARD_GRID.index(img)]
            action._primary_button_enabled = lambda *_a: True
            action._click_required_ocr = lambda *_a: confirmed.append(names[action.CARD_GRID.index(clicks[-1])]) or True
            action._wait_for_text = lambda *_a: object()
            action._wait_event_closed = lambda _c: True
            with patch.object(COMMON.time, "sleep"):
                ok = action._delete_matching_card(ctx, targets, allow_basic=True, from_consult=False)
            return ok, clicks, confirmed

        # 删卡：格0 思考の基本+ vs 格1 思考の基本 -> 不在格0早停，删除格1未强化版
        ok, clicks, confirmed = run_grid_action(DELETE_CLS, ["思考の基本+", "思考の基本"], ["思考の基本"])
        self.assertTrue(ok)
        self.assertEqual(clicks, [(100, 457), (150, 457)])
        self.assertEqual(confirmed, ["思考の基本", "思考の基本"])

        # 删卡：未定制+ 仍优于 已定制未强化
        ok, _, confirmed = run_grid_action(
            DELETE_CLS,
            ["思考の基本", "思考の基本+"],
            ["思考の基本"],
            custom_flags=[(True, 1), (False, 0)],
        )
        self.assertTrue(ok)
        self.assertEqual(confirmed, ["思考の基本+", "思考の基本+"])

        # 复制卡：格0 未强化 vs 格1 已强化+（均未定制）-> 显式优先复制 + 版
        ok, _, confirmed = run_grid_action(
            COPY_CLS,
            ["脚光", "脚光+"],
            ["脚光"],
            custom_flags=[(False, 0), (False, 0)],
        )
        self.assertTrue(ok)
        self.assertEqual(confirmed, ["脚光+", "脚光+"])

        # 复制卡：定制副本仍高于未定制 + 版
        ok, _, confirmed = run_grid_action(
            COPY_CLS,
            ["脚光+", "脚光+"],
            ["脚光"],
            custom_flags=[(False, 0), (True, 1)],
        )
        self.assertTrue(ok)
        self.assertEqual(confirmed, ["脚光+", "脚光+"])
        self.assertEqual(COPY_CLS._copy_version_rank(True, 1, "脚光+"), (-2, 0))
        self.assertLess(
            COPY_CLS._copy_version_rank(False, 0, "脚光+"),
            COPY_CLS._copy_version_rank(False, 0, "脚光"),
        )


class IntervalShopDynamicMinPriceAndWaitTests(_NonbattleBase):
    def test_min_target_drink_points_dynamic_and_blocks_120_to_70_below_75(self):
        drinks_view = {
            "drink_limits_by_name": {
                "初星黒酢": {"max": 1, "pre_battle2_max": 1},
                "初星水": {"max": 1, "pre_battle2_max": 1},
            }
        }
        # 初星黒酢已满 1/1，仅剩 SR 饮（ブーストエキス/センブリソーダ）-> 最低饮价 75P
        self.assertEqual(
            CONSULT_CLS._min_target_drink_points(
                ["初星黒酢", "ブーストエキス", "センブリソーダ"],
                {"初星黒酢": 1},
                drinks_view,
                is_pre_battle2=True,
                fallback_buy=False,
            ),
            75,
        )
        # 仅剩 SSR 饮 -> 100P
        self.assertEqual(
            CONSULT_CLS._min_target_drink_points(
                ["初星黒酢"],
                {},
                drinks_view,
                is_pre_battle2=True,
                fallback_buy=False,
            ),
            100,
        )
        # 含未满 R 饮 -> 50P；该 R 饮满上限后自动升至 75P
        self.assertEqual(
            CONSULT_CLS._min_target_drink_points(
                ["初星水", "ブーストエキス"],
                {},
                drinks_view,
                is_pre_battle2=True,
                fallback_buy=False,
            ),
            50,
        )
        self.assertEqual(
            CONSULT_CLS._min_target_drink_points(
                ["初星水", "ブーストエキス"],
                {"初星水": 1},
                drinks_view,
                is_pre_battle2=True,
                fallback_buy=False,
            ),
            75,
        )
        # fallback_buy=True 或未知饮料 -> 保守回落 50P
        self.assertEqual(
            CONSULT_CLS._min_target_drink_points(
                ["初星黒酢"], {}, None, is_pre_battle2=True, fallback_buy=True
            ),
            50,
        )
        self.assertEqual(
            CONSULT_CLS._min_target_drink_points(
                ["不存在的测试饮"], {}, None, is_pre_battle2=True, fallback_buy=False
            ),
            50,
        )

        # 实机复现：120P、刷新费 50P、剩余目标仅 SR(75P) -> 120 - 50 = 70 < 75 -> 停刷（0 次刷新）
        action = CONSULT_CLS()
        action._buy_custom_end_drinks_enabled = lambda _c: True
        action._drink_fallback_buy_enabled = lambda _c: False
        action._drink_reserve_points = lambda _c: 0
        action._v2_drinks_view = lambda _c: ("集中", drinks_view)
        action._count_held_shop_drinks = lambda _c, _img: ({"初星黒酢": 1}, 0)
        action._wait_shop_points = lambda _c, _img, interval=False: 120
        action._select_priority_shop_drink = lambda *_a, **_kw: None
        action._click = Mock(side_effect=AssertionError("120P - 50P = 70P < 75P 不应执行无效刷新"))

        def fake_rec(_node, _img, pipeline_override=None):
            cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if cfg["roi"] == action.CUSTOM_END_REFRESH_COST_ROI:
                return NS(hit=True, filtered_results=[NS(text="50", score=1.0, box=[103, 1095, 37, 28])])
            return NS(hit=False, filtered_results=[])

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            ),
            run_recognition=fake_rec,
        )
        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星黒酢", "ブーストエキス", "センブリソーダ"]), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                patch.object(SHOP.logger, "info") as info_log:
            action.buy_custom_end_drinks(ctx)
        msgs = [str(call.args[0]) for call in info_log.call_args_list]
        self.assertTrue(
            any("当前P点=120P - 刷新费=50P = 70P < 最低购饮需求=75P" in m for m in msgs),
            msgs,
        )

    def test_dynamic_refresh_wait_exits_early_and_caps_at_timeout(self):
        before = _blank_720p(40)
        after = _blank_720p(40)
        after[700:815, 380:650] = 200  # 货架区显著变化且稳态

        # 1) 货架变化 + 2 帧稳态 -> 远早于 2.0s 返回
        action = CONSULT_CLS()
        frames = iter([after, after, after])
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: next(frames, after)))),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
        )
        with _virtual_clock(100.0) as clock:
            self.assertTrue(action._wait_after_custom_end_refresh(ctx, before, 300))
            self.assertLess(clock[0] - 100.0, 0.8)

        # 2) 无货架变化与无 P 点变化 -> 2.0s 上限保底退出不死等
        action_timeout = CONSULT_CLS()
        ctx_same = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: before))),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
        )
        with _virtual_clock(200.0) as clock:
            self.assertTrue(action_timeout._wait_after_custom_end_refresh(ctx_same, before, 300))
            self.assertAlmostEqual(clock[0] - 200.0, 1.75, delta=0.2)

    def test_dynamic_post_exchange_wait_exits_early_retries_tap_and_respects_timeout(self):
        overlay_frame = _blank_720p(90)
        shop_frame = _blank_720p(150)

        # 1) 动画稳态达成 -> 早于 3.0s 点继续 -> 商店 2 帧稳态恢复，总耗时远小于旧 4.0s+
        action = CONSULT_CLS()
        tapped = []
        action._click = lambda _c, pos, delay=None: (tapped.append((pos, delay)), time.sleep(delay or 0.0))
        action._shop_main_visible = lambda _c, img: img is shop_frame
        frames = iter([overlay_frame, overlay_frame, shop_frame, shop_frame])
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: next(frames, shop_frame)))),
            )
        )
        with _virtual_clock(300.0) as clock:
            self.assertTrue(action._wait_after_custom_end_exchange(ctx))
            self.assertLess(clock[0] - 300.0, 2.0)
        self.assertEqual(tapped, [(action.CUSTOM_END_CONTINUE_POS, action.CUSTOM_END_POST_EXCHANGE_CONTINUE_DELAY)])

        # 2) 首次点继续被慢机吞掉 -> 1.5s 后自动补点一次并成功恢复
        action_retry = CONSULT_CLS()
        taps_retry = []
        recovered = [False]

        def click_retry(_c, pos, delay=None):
            taps_retry.append(pos)
            if len(taps_retry) >= 2:
                recovered[0] = True
            time.sleep(delay or 0.0)

        action_retry._click = click_retry
        action_retry._shop_main_visible = lambda _c, _img: recovered[0]
        ctx_retry = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(
                        wait=lambda: NS(get=lambda: shop_frame if recovered[0] else overlay_frame)
                    )
                ),
            )
        )
        with _virtual_clock(400.0) as clock:
            self.assertTrue(action_retry._wait_after_custom_end_exchange(ctx_retry))
            self.assertLess(clock[0] - 400.0, 4.0)
        self.assertEqual(len(taps_retry), 2)

        # 3) 商店始终未恢复 -> 5.0s 上限保底返回 False
        action_fail = CONSULT_CLS()
        action_fail._click = lambda _c, pos, delay=None: time.sleep(delay or 0.0)
        action_fail._shop_main_visible = lambda *_a: False
        ctx_fail = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: overlay_frame))),
            )
        )
        with _virtual_clock(500.0):
            self.assertFalse(action_fail._wait_after_custom_end_exchange(ctx_fail))


if __name__ == "__main__":
    unittest.main()
