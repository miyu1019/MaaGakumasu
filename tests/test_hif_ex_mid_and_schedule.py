"""HIF Wave 2A 切片 2 单测：外出预览比价与非外出隔离、领卡自愈、强化守护、第3天调度、授业三横条与浮层排斥。"""
from __future__ import annotations

import re
import sys
import time
import types
import unittest
import contextlib
import importlib.util
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import numpy as np

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
SCHEDULE = _MODS["schedule"]
MID = _PKG.mid_events

_STUB_PKG, _STUB_MODS = load_action_package(STUB_MODULES)
STUB_SCHEDULE = _STUB_MODS["schedule"]
STUB_MID = _STUB_PKG.mid_events

_VO_BGR = (100, 80, 230)
_DA_BGR = (230, 130, 70)
_VI_BGR = (60, 180, 240)
_TINTED_VO_BGR = (165, 150, 185)
_TINTED_DA_BGR = (205, 165, 140)
_TINTED_VI_BGR = (155, 175, 205)
_ORANGE_ROW_BGR = (40, 160, 250)
_ORANGE_BORDER_BGR = (45, 155, 245)


def _load_reco_module(*, stub_numpy: bool = False):
    suffix = "stub_np" if stub_numpy else "real_np"
    package = f"hif_reco_ex_mid_schedule_{suffix}"
    action = types.ModuleType(f"{package}.action.produce")
    action.ProduceHIF__ProduceCardsAuto = NS(
        TURN_COUNT_ROI=[34, 68, 56, 44],
        TURN_COUNT_WIDE_ROI=[14, 64, 88, 64],
        TURN_COUNT_EXPECTED=r"\d{1,2}",
    )
    sched = STUB_SCHEDULE if stub_numpy else SCHEDULE
    action.ProduceHIF__ProduceHIFOptionAuto = sched.ProduceHIF__ProduceHIFOptionAuto
    action.ProduceHIF__ProduceHIFLessonAuto = sched.ProduceHIF__ProduceHIFLessonAuto
    action.ProduceHIF__ProduceHIFRestAuto = sched.ProduceHIF__ProduceHIFRestAuto
    action.ProduceHIF__ProduceHIFTrainAuto = sched.ProduceHIF__ProduceHIFTrainAuto
    action.ProduceHIF__ProduceHIFConsultAuto = MagicMock(name="ProduceHIF__ProduceHIFConsultAuto")
    recognition = type(
        "CustomRecognition",
        (),
        {
            "AnalyzeArg": object,
            "AnalyzeResult": staticmethod(lambda box=None, detail=None: NS(box=box, detail=detail)),
        },
    )
    server = type("AgentServer", (), {"custom_recognition": staticmethod(lambda _name: lambda cls: cls)})
    recovery_state = NS(date_requested=False, bind=lambda _argv: NS(deadline=None, now=lambda: 0.0))
    stubs = {
        "utils": STUB_MODULES["utils"],
        "maa": types.ModuleType("maa"),
        "maa.define": NS(RectType=list),
        "maa.context": NS(Context=object),
        "maa.agent": types.ModuleType("maa.agent"),
        "maa.agent.agent_server": NS(AgentServer=server),
        "maa.custom_recognition": NS(CustomRecognition=recognition),
        "extensions.hif.recovery": NS(state=recovery_state),
        package: types.ModuleType(package),
        f"{package}.action": types.ModuleType(f"{package}.action"),
        f"{package}.action.produce": action,
        f"{package}.reco": types.ModuleType(f"{package}.reco"),
    }
    if stub_numpy:
        stubs["numpy"] = STUB_MODULES["numpy"]
    reco_path = ROOT / "extensions/hif/agent/hif/reco/produce.py"
    spec = importlib.util.spec_from_file_location(f"{package}.reco.produce", reco_path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


RECO = _load_reco_module(stub_numpy=False)
STUB_RECO = _load_reco_module(stub_numpy=True)


def _roi_intersects(box, roi) -> bool:
    bx, by, bw, bh = box
    rx, ry, rw, rh = roi
    return not (bx + bw <= rx or rx + rw <= bx or by + bh <= ry or ry + rh <= by)


def _ocr_match_entries(entries, roi, expected):
    hits = []
    for text, box, score in entries:
        if not _roi_intersects(box, roi):
            continue
        if expected and not re.search(expected, text):
            continue
        hits.append(NS(text=text, box=list(box), score=score))
    return NS(
        hit=bool(hits),
        filtered_results=hits,
        all_results=hits,
        best_result=(hits[0] if hits else None),
    )


@contextlib.contextmanager
def _virtual_clock(start: float = 200.0):
    clock = [start]

    def fake_monotonic():
        return clock[0]

    def fake_sleep(seconds):
        clock[0] += max(0.0, float(seconds))

    with patch.object(time, "monotonic", side_effect=fake_monotonic), \
            patch.object(time, "sleep", side_effect=fake_sleep):
        yield clock


def _make_base_frame(fill: int = 80) -> np.ndarray:
    return np.full((1280, 720, 3), fill, dtype=np.uint8)


def _paint_option_row(frame: np.ndarray, box: tuple[int, int, int, int], *, orange: bool = False) -> None:
    x, y, w, h = box
    if orange:
        frame[y:y + h, x:x + w] = _ORANGE_ROW_BGR
        return
    x0, x1 = max(0, x + 60), min(720, x + w - 60)
    y0, y1 = max(0, y + 12), min(1280, y + h - 12)
    frame[y0:y1, x0:x1] = (240, 240, 240)
    frame[y0:y1:4, x0:x1:4] = (210, 210, 210)


def _paint_card_cell(frame: np.ndarray, pos: tuple[int, int]) -> None:
    cx, cy = pos
    y0, y1 = max(0, cy - 38), min(1280, cy + 38)
    x0, x1 = max(0, cx - 38), min(720, cx + 38)
    frame[y0:y1, x0:x1] = (230, 210, 190)
    frame[y0:y1:2, x0:x1:2] = (140, 170, 240)


def _paint_card_orange_corners(
    frame: np.ndarray,
    box: list[int] | tuple[int, int, int, int],
    *,
    corners: tuple[int, ...] = (0, 1, 2, 3),
    inside_only: bool = False,
) -> None:
    x, y, w, h = map(int, box)
    if inside_only:
        frame[y + 4:y + h - 4, x + 4:x + w - 4] = _ORANGE_BORDER_BGR
        return
    pts = ((x, y), (x + w, y), (x, y + h), (x + w, y + h))
    for idx in corners:
        cx, cy = pts[idx]
        top, bottom = max(0, cy - 12), min(1280, cy + 12)
        left, right = max(0, cx - 12), min(720, cx + 12)
        rows, cols = np.ogrid[top:bottom, left:right]
        outside = (cols < x + 2) | (cols >= x + w - 2) | (rows < y + 2) | (rows >= y + h - 2)
        patch = frame[top:bottom, left:right]
        patch[outside] = _ORANGE_BORDER_BGR


def _paint_lesson_bars(
    frame: np.ndarray,
    *,
    mode: str = "white",
    selected_idx: int | None = None,
    attrs: tuple[str, str, str] = ("Vo", "Da", "Vi"),
    y_starts: tuple[int, int, int] = (665, 765, 865),
    bar_height: int = 70,
    with_header_panel: bool = False,
) -> None:
    color_map = {"Vo": _VO_BGR, "Da": _DA_BGR, "Vi": _VI_BGR}
    tinted_map = {"Vo": _TINTED_VO_BGR, "Da": _TINTED_DA_BGR, "Vi": _TINTED_VI_BGR}
    if with_header_panel:
        frame[40:155, 32:192] = (240, 240, 240)
        frame[310:420, 180:540] = (90, 90, 110)
    for idx, (attr, top) in enumerate(zip(attrs, y_starts)):
        bottom = top + bar_height
        if mode == "white":
            frame[top:bottom, 120:610] = (235, 235, 235)
            frame[top + 15:bottom - 15, 85:115] = color_map[attr]
        elif mode == "purple":
            if selected_idx == idx:
                frame[top:bottom, 120:610] = color_map[attr]
                frame[top + 15:bottom - 15, 85:115] = color_map[attr]
            else:
                frame[top:bottom, 120:610] = (195, 185, 210)
                frame[top + 15:bottom - 15, 85:115] = tinted_map[attr]
        elif mode == "ocr_broken":
            frame[top:bottom, 120:610] = (70, 70, 90)
            frame[top + 15:bottom - 15, 85:115] = tinted_map[attr]


def _make_context(
    *,
    screencap_fn,
    run_rec_fn,
    clicks: list,
    swipes: list | None = None,
    direct_actions: list | None = None,
    nodes: dict | None = None,
    swipe_ok: bool = True,
):
    swipes_log = swipes if swipes is not None else []
    node_map = dict(nodes or {})
    node_map.setdefault("ProduceHIF__ProduceHIFProfessionFlag", {"max_hit": 2})

    def post_click(x, y):
        clicks.append((x, y))
        return NS(wait=lambda: NS(succeeded=True))

    def post_swipe(x1, y1, x2, y2, dur):
        swipes_log.append((x1, y1, x2, y2, dur))
        return NS(wait=lambda: NS(succeeded=swipe_ok))

    controller = NS(
        post_screencap=lambda: NS(wait=lambda: NS(get=screencap_fn)),
        post_click=post_click,
        post_swipe=post_swipe,
    )
    ctx = NS(
        tasker=NS(stopping=False, controller=controller),
        run_recognition=run_rec_fn,
        get_node_data=lambda name: node_map.get(name, {}),
    )
    if direct_actions is not None:
        def run_action_direct(action_type, param):
            direct_actions.append((action_type, param))
            return NS(success=swipe_ok)

        ctx.run_action_direct = run_action_direct
    return ctx


def _strategy_view(
    *,
    profession: str = "集中",
    preferred: list[str] | None = None,
    priority: list[str] | None = None,
    hold: list[str] | None = None,
    custom: list[str] | None = None,
    schedule: dict | None = None,
) -> dict:
    return {
        "profession": profession,
        "battle": {
            "priority_card_names": list(priority or []),
            "hold_priority_names": list(hold or []),
            "required_hud_metrics": set(),
        },
        "acquisition": {
            "preferred_card_names": list(preferred or []),
            "custom_card_names": list(custom or []),
        },
        "schedule": dict(schedule or {}),
    }


class OutingOfferAndIsolationTest(unittest.TestCase):
    ROW_BOXES_3 = (
        (52, 660, 616, 80),
        (52, 760, 616, 80),
        (52, 860, 616, 80),
    )
    ROW_BOXES_2 = (
        (52, 760, 616, 80),
        (52, 860, 616, 80),
    )

    def _build_outing_env(
        self,
        *,
        row_boxes: tuple[tuple[int, int, int, int], ...],
        labels: list[str],
        badges: list[str],
        previews: list[str],
        health_text: str = "30/40",
        points_text: str = "120",
        header_text: str = "おでかけ",
        initial_selected: int | None = None,
        hud_deltas: dict[int, list[tuple[str, list[int]]]] | None = None,
        preview_hook=None,
        preview_y: int = 440,
    ):
        state = {"selected": initial_selected, "closed": False}
        clicks = []
        preview_reads: dict[int, int] = {}

        def make_frame():
            frame = _make_base_frame(70)
            if state["closed"]:
                return frame
            if len(row_boxes) == 3:
                frame[682:714, 62:80] = (230, 230, 230)
            for idx, box in enumerate(row_boxes):
                _paint_option_row(frame, box, orange=(state["selected"] == idx))
            return frame

        def run_rec(node, _img, pipeline_override=None):
            if node == MID._STAMINA_FULL_NODE:
                return NS(hit=False)
            param = (pipeline_override or {}).get(node, {})
            if param.get("recognition") == "TemplateMatch":
                if state["closed"] or param.get("template") != "produce/choose_null.png":
                    return NS(hit=False, filtered_results=[])
                hits = [
                    NS(box=list(box), score=0.95)
                    for idx, box in enumerate(row_boxes)
                    if state["selected"] != idx
                ]
                return NS(hit=bool(hits), filtered_results=hits, best_result=(hits[0] if hits else None))

            entries = []
            if not state["closed"]:
                if header_text:
                    entries.append((header_text, [30, 45, 140, 40], 0.98))
                entries.append((health_text, [340, 64, 90, 32], 0.97))
                entries.append((points_text, [340, 108, 80, 28], 0.97))
                for idx, box in enumerate(row_boxes):
                    cy = box[1] + box[3] // 2
                    entries.append((labels[idx], [90, cy - 16, 300, 32], 0.97))
                    if badges[idx]:
                        entries.append((badges[idx], [480, box[1] - 12, 120, 24], 0.96))
                sel = state["selected"]
                if sel is not None:
                    roi = param.get("roi") or []
                    if roi[:2] == [36, 385]:
                        preview_reads[sel] = preview_reads.get(sel, 0) + 1
                        text = preview_hook(sel, preview_reads[sel], previews[sel]) if preview_hook else previews[sel]
                        entries.append((text, [60, preview_y, 520, 42], 0.97))
                    else:
                        entries.append((previews[sel], [60, preview_y, 520, 42], 0.97))
                    for d_text, d_box in (hud_deltas or {}).get(sel, ()):
                        entries.append((d_text, d_box, 0.96))
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            for idx, box in enumerate(row_boxes):
                cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
                if abs(x - cx) <= 40 and abs(y - cy) <= 30:
                    if state["selected"] == idx:
                        state["closed"] = True
                    else:
                        state["selected"] = idx
                    break
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=make_frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = on_click
        return ctx, clicks, state

    def test_outing_offer_parse_and_rank_normal_vs_low_health(self):
        self.assertIsNone(MID._parse_outing_offer(0, "Pポイント不足", "スキルカードを強化", 0, (25, 40)))
        self.assertIsNone(MID._parse_outing_offer(0, "-50", "ポイントが足りません", 0, (25, 40)))

        o_str = MID._parse_outing_offer(0, "-50", "スキルカードを強化", 0, (25, 40))
        o_del = MID._parse_outing_offer(1, "-50", "基本カードを削除", 0, (25, 40))
        o_up_get = MID._parse_outing_offer(2, "-50", "強化済みのスキルカードを獲得", 0, (25, 40))
        o_get = MID._parse_outing_offer(3, "50P消費", "スキルカードを獲得", 0, (25, 40))
        o_drink = MID._parse_outing_offer(4, "", "Pドリンクを獲得", 0, (25, 40))
        o_heal = MID._parse_outing_offer(5, "", "最大体力の50%回復", 0, (30, 40))
        o_sleepy = MID._parse_outing_offer(6, "", "スキルカードを強化 眠気追加 体力+25回復", 0, (5, 40))
        o_trouble = MID._parse_outing_offer(7, "トラブル追加", "基本カードを削除", 0, (25, 40))

        self.assertEqual(o_str.cost, 50)
        self.assertEqual(o_get.cost, 50)
        self.assertEqual(o_heal.heal, 10)  # 50% of 40 = 20 clamped to max-cur = 10
        self.assertTrue(o_sleepy.sleepy and o_sleepy.trouble)
        self.assertTrue(o_trouble.trouble)

        ranked_normal = sorted(
            [o_trouble, o_sleepy, o_heal, o_drink, o_get, o_up_get, o_del, o_str],
            key=lambda item: item.rank(low_health=False),
            reverse=True,
        )
        self.assertEqual(
            [o.index for o in ranked_normal],
            [0, 1, 2, 3, 4, 5, 6, 7],
        )

        # 低体力下安全回血高于零回血强化，但眠気/トラブル即便高回血仍排在安全项之后
        o_low_heal = MID._parse_outing_offer(2, "", "体力回復", 12, (5, 40))
        o_low_str = MID._parse_outing_offer(0, "-50", "スキルカードを強化", 0, (5, 40))
        ranked_low = sorted(
            [o_sleepy, o_low_str, o_low_heal],
            key=lambda item: item.rank(low_health=True),
            reverse=True,
        )
        self.assertEqual([o.index for o in ranked_low], [2, 0, 6])

    def test_outing_3row_normal_health_previews_all_and_commits_best(self):
        ctx, clicks, state = self._build_outing_env(
            row_boxes=self.ROW_BOXES_3,
            labels=["ショッピング", "公園を散歩", "カフェに行く"],
            badges=["-50", "-50", ""],
            previews=[
                "Pドリンクを獲得",
                "スキルカードを強化",
                "基本カードを削除 眠気追加",
            ],
            health_text="32/40",
            points_text="120",
        )
        with _virtual_clock():
            self.assertTrue(
                MID.ProduceHIFGenericOptionsAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag"))
            )
        self.assertTrue(state["closed"])
        self.assertEqual(state["selected"], 1)
        # 依次预览 0/1/2 -> 切回最优行 1 -> 二次核验通过后第 2 击提交行 1
        self.assertEqual(clicks, [(360, 700), (360, 800), (360, 900), (360, 800), (360, 800)])

    def test_outing_3row_low_health_prioritizes_safe_heal_over_strengthen_and_trouble(self):
        ctx, clicks, state = self._build_outing_env(
            row_boxes=self.ROW_BOXES_3,
            labels=["レッスン場へ", "仮眠する", "温泉に入る"],
            badges=["-50", "", ""],
            previews=[
                "スキルカードを強化",
                "眠気追加 体力+20回復",
                "体力回復",
            ],
            health_text="5/40",
            points_text="100",
            hud_deltas={2: [("+12", [170, 60, 50, 28])]},
        )
        with _virtual_clock():
            self.assertTrue(
                MID.ProduceHIFGenericOptionsAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag"))
            )
        self.assertTrue(state["closed"])
        self.assertEqual(state["selected"], 2)
        # 预览 0/1/2 后第 2 行已在橙框预览态，二次核验通过直接单点提交第 2 行
        self.assertEqual(clicks, [(360, 700), (360, 800), (360, 900), (360, 900)])

    def test_outing_2row_skips_unaffordable_ignores_upper_panel_and_commits_best(self):
        # 1) 2 行外出（y=760/860）双项均可负担：上槽暗区出现预览文本 y=690 绝不误建第 3 行，比价后删基础牌胜过获得技能牌
        ctx_cmp, clicks_cmp, state_cmp = self._build_outing_env(
            row_boxes=self.ROW_BOXES_2,
            labels=["散歩して整理", "本屋に寄る"],
            badges=["-50", ""],
            previews=["基本カードを削除", "スキルカードを獲得"],
            health_text="30/40",
            points_text="100",
            header_text="お出かけ",
            preview_y=690,
        )
        with _virtual_clock():
            self.assertTrue(
                MID.ProduceHIFGenericOptionsAuto().run(ctx_cmp, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag"))
            )
        self.assertTrue(state_cmp["closed"])
        self.assertEqual(state_cmp["selected"], 0)
        self.assertEqual(clicks_cmp, [(360, 800), (360, 900), (360, 800), (360, 800)])

        # 2) 首行 50P 不足直接跳过不点，仅预览并提交第 2 行
        ctx, clicks, state = self._build_outing_env(
            row_boxes=self.ROW_BOXES_2,
            labels=["高級ランチ", "散歩して整理"],
            badges=["-50", ""],
            previews=["スキルカードを強化", "基本カードを削除"],
            health_text="30/40",
            points_text="30",
            header_text="お出かけ",
            preview_y=690,
        )
        with _virtual_clock():
            self.assertTrue(
                MID.ProduceHIFGenericOptionsAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag"))
            )
        self.assertTrue(state["closed"])
        self.assertEqual(state["selected"], 1)
        self.assertEqual(clicks, [(360, 900), (360, 900)])

    def test_outing_reentry_row0_orange_resumes_comparison_without_premature_commit(self):
        ctx, clicks, state = self._build_outing_env(
            row_boxes=self.ROW_BOXES_3,
            labels=["ショップ巡り", "図書館", "公園"],
            badges=["-50", "-50", ""],
            previews=[
                "スキルカードを強化",
                "スキルカードを獲得",
                "体力+8回復",
            ],
            health_text="30/40",
            points_text="120",
            initial_selected=0,
        )
        with _virtual_clock():
            self.assertTrue(
                MID.ProduceHIFGenericOptionsAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag"))
            )
        self.assertTrue(state["closed"])
        self.assertEqual(state["selected"], 0)
        # 行 0 入场已橙：零点击先读行 0 预览 -> 先点行 1、行 2 比价 -> 切回行 0 -> 核验后第 2 击提交
        self.assertEqual(clicks, [(360, 800), (360, 900), (360, 700), (360, 700)])

    def test_outing_verify_preview_mutation_aborts_without_commit(self):
        def mutate_on_second_read(sel, count, original):
            if sel == 1 and count >= 2:
                return "眠気追加 体力+5回復"
            return original

        ctx, clicks, state = self._build_outing_env(
            row_boxes=self.ROW_BOXES_3,
            labels=["Aプラン", "Bプラン", "Cプラン"],
            badges=["", "", ""],
            previews=["スキルカードを獲得", "スキルカードを強化", "Pドリンクを獲得"],
            health_text="30/40",
            points_text="100",
            preview_hook=mutate_on_second_read,
        )
        with _virtual_clock():
            self.assertTrue(
                MID.ProduceHIFGenericOptionsAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag"))
            )
        # 切回最优行 1 后二次核验文案突变 -> 立即中止，不发出提交点击，页面保持未提交
        self.assertFalse(state["closed"])
        self.assertEqual(clicks, [(360, 700), (360, 800), (360, 900), (360, 800)])

    def test_non_outing_neutral_event_case_c_case_b_and_case_b2_never_enter_outing_flow(self):
        cases = [
            # CASE_C: 新进（无橙框），避开行 0 トラブル追加，双击安全行 1
            ("CASE_C", None, [(360, 800), (360, 800)], 1),
            # CASE_B: 重入安全行 1 已橙，单击直接提交，绝不双击
            ("CASE_B", 1, [(360, 800)], 1),
            # CASE_B2: 重入负面行 0 已橙，改选安全行 1 并双击提交，绝不点行 0 或死循环
            ("CASE_B2", 0, [(360, 800), (360, 800)], 1),
        ]
        for label, init_orange, expected_clicks, expected_selected in cases:
            with self.subTest(case=label):
                state = {"selected": init_orange, "closed": False}
                clicks = []
                row_entries = [
                    ("サポートイベント", [30, 45, 220, 38], 0.98),
                    ("強いカード獲得", [90, 684, 240, 32], 0.97),
                    ("トラブル追加", [470, 652, 160, 24], 0.97),
                    ("スキルカード獲得", [90, 784, 240, 32], 0.97),
                    ("体力回復", [90, 884, 180, 32], 0.97),
                ]

                def make_frame():
                    frame = _make_base_frame(70)
                    if state["closed"]:
                        return frame
                    frame[682:714, 62:80] = (230, 230, 230)
                    for idx, box in enumerate(self.ROW_BOXES_3):
                        _paint_option_row(frame, box, orange=(state["selected"] == idx))
                    return frame

                def run_rec(node, _img, pipeline_override=None):
                    if node == MID._STAMINA_FULL_NODE:
                        return NS(hit=False)
                    param = (pipeline_override or {}).get(node, {})
                    if param.get("recognition") == "TemplateMatch":
                        if state["closed"] or param.get("template") != "produce/choose_null.png":
                            return NS(hit=False, filtered_results=[])
                        hits = [
                            NS(box=list(box), score=0.95)
                            for idx, box in enumerate(self.ROW_BOXES_3)
                            if state["selected"] != idx
                        ]
                        return NS(hit=bool(hits), filtered_results=hits, best_result=(hits[0] if hits else None))
                    entries = [] if state["closed"] else row_entries
                    return _ocr_match_entries(entries, param["roi"], param.get("expected"))

                def on_click(x, y):
                    clicks.append((x, y))
                    for idx, box in enumerate(self.ROW_BOXES_3):
                        cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
                        if abs(x - cx) <= 40 and abs(y - cy) <= 30:
                            if state["selected"] == idx:
                                state["closed"] = True
                            else:
                                state["selected"] = idx
                            break
                    return NS(wait=lambda: NS(succeeded=True))

                ctx = _make_context(screencap_fn=make_frame, run_rec_fn=run_rec, clicks=clicks)
                ctx.tasker.controller.post_click = on_click
                action = MID.ProduceHIFGenericOptionsAuto()
                with _virtual_clock(), patch.object(
                    action, "_run_outing_preview_flow", side_effect=AssertionError("非外出事件不得进入外出比价")
                ):
                    self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag")))
                self.assertTrue(state["closed"])
                self.assertEqual(state["selected"], expected_selected)
                self.assertEqual(clicks, expected_clicks)


class CardGetAndStrengthenHardeningTest(unittest.TestCase):
    def test_reward_card_row_detects_3card_and_4card_trims_badge_and_filters_low_score(self):
        # 3 卡行含顶部事件角标（h=148 > w=124），裁去顶部 24px 保持底边对齐正方形
        cands_3 = [
            {"box": [158, 800, 124, 148], "detector_score": 0.90},
            {"box": [298, 800, 124, 148], "detector_score": 0.91},
            {"box": [438, 800, 124, 148], "detector_score": 0.89},
            {"box": [10, 500, 124, 124], "detector_score": 0.99},  # y 越界噪声
        ]
        row3 = MID._reward_card_row(cands_3)
        self.assertEqual([item["box"] for item in row3], [
            [158, 824, 124, 124],
            [298, 824, 124, 124],
            [438, 824, 124, 124],
        ])

        # 4 卡行 (150, 290, 430, 570)
        cands_4 = [
            {"box": [88, 805, 124, 144], "detector_score": 0.88},
            {"box": [228, 805, 124, 144], "detector_score": 0.87},
            {"box": [368, 805, 124, 144], "detector_score": 0.92},
            {"box": [508, 805, 124, 144], "detector_score": 0.90},
        ]
        row4 = MID._reward_card_row(cands_4)
        self.assertEqual([item["box"] for item in row4], [
            [88, 825, 124, 124],
            [228, 825, 124, 124],
            [368, 825, 124, 124],
            [508, 825, 124, 124],
        ])

        # _detect_card_slots 过滤 score < YOLO_MIN_DETECTION_SCORE（0.35）后回退默认 3 卡槽
        action = MID.ProduceHIFCardGetAuto()
        low_score_items = [
            NS(label="cards", box=[88, 825, 124, 124], score=0.34),
            NS(label="cards", box=[228, 825, 124, 124], score=0.90),
            NS(label="cards", box=[368, 825, 124, 124], score=0.90),
            NS(label="cards", box=[508, 825, 124, 124], score=0.90),
        ]
        ctx = _make_context(
            screencap_fn=lambda: _make_base_frame(),
            run_rec_fn=lambda node, _img, pipeline_override=None: (
                NS(hit=True, all_results=low_score_items)
                if node == action.YOLO_NODE
                else NS(hit=False, filtered_results=[])
            ),
            clicks=[],
        )
        with _virtual_clock():
            centers, _boxes, from_yolo = action._detect_card_slots(ctx, _make_base_frame())
        self.assertFalse(from_yolo)
        self.assertEqual(centers, action.CARD_SLOTS)

    def test_card_get_4card_dynamic_anchors_scan_and_confirm_fourth_slot(self):
        yolo_boxes = [
            [88, 805, 124, 144],
            [228, 805, 124, 144],
            [368, 805, 124, 144],
            [508, 805, 124, 144],
        ]
        trimmed_boxes = [[x, y + h - w, w, w] for x, y, w, h in yolo_boxes]
        slot_centers = [(x + w // 2, y + h // 2) for x, y, w, h in trimmed_boxes]
        slot_names = ["表現の基本", "軽い足取り", "愛嬌", "国民的アイドル"]
        state = {"selected": None, "confirmed": False}
        clicks = []

        def make_frame():
            frame = _make_base_frame(90)
            for cx, cy in slot_centers:
                _paint_card_cell(frame, (cx, cy))
            if state["selected"] is not None and not state["confirmed"]:
                _paint_card_orange_corners(frame, trimmed_boxes[state["selected"]])
            return frame

        def run_rec(node, _img, pipeline_override=None):
            if node == MID.ProduceHIFCardGetAuto.YOLO_NODE:
                items = [NS(label="cards", box=list(b), score=0.92) for b in yolo_boxes]
                return NS(hit=True, all_results=items, filtered_results=items)
            param = (pipeline_override or {}).get(node, {})
            if param.get("recognition") == "TemplateMatch":
                if (
                    param.get("template") == MID.ProduceHIFCardGetAuto.CONFIRM_TEMPLATE
                    and state["selected"] is not None
                    and not state["confirmed"]
                ):
                    return NS(hit=True, filtered_results=[NS(box=[280, 1060, 152, 62], score=0.95)])
                return NS(hit=False, filtered_results=[])
            entries = []
            if not state["confirmed"]:
                entries.append(("受け取るスキルカードを選んでください", [110, 560, 500, 42], 0.96))
                if state["selected"] is not None:
                    entries.append((slot_names[state["selected"]], [140, 498, 280, 34], 0.97))
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            for idx, (cx, cy) in enumerate(slot_centers):
                if abs(x - cx) <= 25 and abs(y - cy) <= 25:
                    state["selected"] = idx
                    break
            else:
                if y >= 1040:
                    state["confirmed"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=make_frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = on_click
        view = _strategy_view(preferred=["国民的アイドル+"])
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(MID.ProduceHIFCardGetAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardGetFlag")))
        self.assertTrue(state["confirmed"])
        self.assertEqual(state["selected"], 3)
        self.assertEqual(clicks, [*slot_centers, (356, 1091)])

    def test_selected_card_box_matches_requires_all_four_outside_orange_corners(self):
        box = [158, 823, 124, 124]
        ok_frame = _make_base_frame(90)
        _paint_card_orange_corners(ok_frame, box, corners=(0, 1, 2, 3))
        self.assertTrue(MID._selected_card_box_matches(ok_frame, box))

        missing_corner = _make_base_frame(90)
        _paint_card_orange_corners(missing_corner, box, corners=(0, 1, 2))
        self.assertFalse(MID._selected_card_box_matches(missing_corner, box))

        inside_only = _make_base_frame(90)
        _paint_card_orange_corners(inside_only, box, inside_only=True)
        self.assertFalse(MID._selected_card_box_matches(inside_only, box))

        self.assertFalse(MID._selected_card_box_matches(ok_frame, [100, 800, 20, 20]))
        self.assertFalse(MID._selected_card_box_matches(ok_frame, [2, 2, 124, 124]))

    def test_card_get_orange_verify_retries_dropped_click_and_avoids_reclicking_selected_slot(self):
        action = MID.ProduceHIFCardGetAuto()
        slot_boxes = [[158, 823, 124, 124], [298, 823, 124, 124], [438, 823, 124, 124]]
        slot_centers = [(220, 885), (360, 885), (500, 885)]
        state = {"orange_idx": 0, "slot1_clicks": 0}
        clicks = []

        def make_frame():
            frame = _make_base_frame(90)
            for pos in slot_centers:
                _paint_card_cell(frame, pos)
            _paint_card_orange_corners(frame, slot_boxes[state["orange_idx"]])
            return frame

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            name = "表現の基本" if state["orange_idx"] == 0 else "静かな意志"
            return _ocr_match_entries([(name, [140, 498, 220, 34], 0.97)], param["roi"], param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            if (x, y) == slot_centers[1]:
                state["slot1_clicks"] += 1
                # 第 1 次点击槽 1 丢包（橙框仍在槽 0），第 2 次点击才成功切到槽 1
                if state["slot1_clicks"] >= 2:
                    state["orange_idx"] = 1
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=make_frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = on_click
        with _virtual_clock():
            img, name, verified = action._click_and_verify_slot(
                ctx, 1, slot_centers[1], slot_boxes, last_image=make_frame()
            )
        self.assertTrue(verified)
        self.assertEqual(name, "静かな意志")
        self.assertEqual(clicks, [(360, 885), (360, 885)])

        # 槽 1 已带四角橙框时再校验绝不重复点击（防止误点开 スキルカード詳細）
        clicks.clear()
        with _virtual_clock():
            _img2, name2, verified2 = action._click_and_verify_slot(
                ctx, 1, slot_centers[1], slot_boxes, expected_name="静かな意志", last_image=img
            )
        self.assertTrue(verified2)
        self.assertEqual(name2, "静かな意志")
        self.assertEqual(clicks, [])

    def test_card_get_closes_card_detail_on_entry_mid_scan_and_respects_revert(self):
        action = MID.ProduceHIFCardGetAuto()
        slot_centers = action.CARD_SLOTS
        slot_boxes = [[cx - 62, cy - 62, 124, 124] for cx, cy in slot_centers]
        slot_names = ["表現の基本", "静かな意志+", "愛嬌"]
        state = {"detail_open": True, "mid_detail_triggered": False, "selected": None, "confirmed": False}
        clicks = []

        def make_frame():
            frame = _make_base_frame(90)
            for pos in slot_centers:
                _paint_card_cell(frame, pos)
            if state["selected"] is not None and not state["detail_open"] and not state["confirmed"]:
                _paint_card_orange_corners(frame, slot_boxes[state["selected"]])
            return frame

        def run_rec(node, _img, pipeline_override=None):
            if node == action.YOLO_NODE:
                return NS(hit=False, all_results=[], filtered_results=[])
            param = (pipeline_override or {}).get(node, {})
            if param.get("recognition") == "TemplateMatch":
                if (
                    param.get("template") == action.CONFIRM_TEMPLATE
                    and not state["detail_open"]
                    and not state["confirmed"]
                    and state["selected"] is not None
                ):
                    return NS(hit=True, filtered_results=[NS(box=[280, 1060, 152, 62], score=0.95)])
                return NS(hit=False, filtered_results=[])
            entries = []
            if state["detail_open"]:
                entries.append(("スキルカード詳細", [140, 110, 260, 42], 0.98))
                entries.append(("閉じる", [260, 1150, 160, 50], 0.98))
            elif not state["confirmed"]:
                entries.append(("受け取るスキルカードを選んでください", [110, 560, 500, 42], 0.96))
                if state["selected"] is not None:
                    entries.append((slot_names[state["selected"]], [140, 498, 220, 34], 0.97))
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            if state["detail_open"] and abs(x - 340) <= 40 and abs(y - 1175) <= 40:
                state["detail_open"] = False
                return NS(wait=lambda: NS(succeeded=True))
            for idx, (cx, cy) in enumerate(slot_centers):
                if abs(x - cx) <= 25 and abs(y - cy) <= 25:
                    if idx == 1 and not state["mid_detail_triggered"]:
                        state["mid_detail_triggered"] = True
                        state["detail_open"] = True
                    else:
                        state["selected"] = idx
                    return NS(wait=lambda: NS(succeeded=True))
            if y >= 1040:
                state["confirmed"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=make_frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = on_click
        view = _strategy_view(preferred=["静かな意志+"])
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardGetFlag")))
        self.assertFalse(state["detail_open"])
        self.assertTrue(state["confirmed"])
        # 入场关详情 -> 点槽0 -> 点槽1误开详情 -> 关详情 -> 重选槽1命中优先0 -> 点受け取る
        self.assertEqual(clicks, [(340, 1175), (220, 885), (360, 885), (340, 1175), (360, 885), (356, 1091)])

        # 若閉じる与兜底关闭点均与戻す重叠，绝不盲点，返回 False
        blocked_clicks = []
        blocked_entries = [
            ("スキルカード詳細", [140, 110, 260, 42], 0.98),
            ("戻す", [200, 1140, 180, 70], 0.98),
            ("閉じる", [220, 1150, 140, 50], 0.98),
        ]
        ctx_blocked = _make_context(
            screencap_fn=lambda: _make_base_frame(),
            run_rec_fn=lambda node, _img, pipeline_override=None: _ocr_match_entries(
                blocked_entries, pipeline_override[node]["roi"], pipeline_override[node].get("expected")
            ),
            clicks=blocked_clicks,
        )
        self.assertFalse(action._close_card_detail(ctx_blocked, _make_base_frame()))
        self.assertEqual(blocked_clicks, [])

    def test_strengthen_useless_not_overridden_by_suggestions_and_filters_low_score(self):
        self.assertEqual(MID.YOLO_MIN_DETECTION_SCORE, 0.35)
        raw_items = [
            NS(label="useless", box=[78, 695, 124, 124], score=0.72),
            NS(label="suggestions", box=[78, 695, 124, 124], score=0.96),  # 同格高分 suggestions 绝不覆盖 useless
            NS(label="useless", box=[225, 695, 124, 124], score=0.34),    # 低于 0.35 阈值必须过滤
            NS(label="useless", box=[372, 695, 124, 124], score=0.35),    # 等于阈值保留
            NS(label="useless", box=[519, 695, 60, 60], score=0.95),      # 非卡面尺寸过滤
        ]
        useless_boxes = MID._extract_useless_boxes(raw_items)
        self.assertEqual(useless_boxes, [(78, 695, 124, 124), (372, 695, 124, 124)])
        self.assertTrue(MID._is_pos_marked_useless((140, 757), useless_boxes))
        self.assertFalse(MID._is_pos_marked_useless((287, 757), useless_boxes))

        # 端到端强化页：格 0 同格叠加 useless + 高分 suggestions -> 绝不点击格 0；仅扫描并强化格 1
        frame = _make_base_frame(40)
        _paint_card_cell(frame, (140, 757))
        _paint_card_cell(frame, (287, 757))
        state = {"selected": None, "submitted": False}
        clicks = []
        yolo_items = [
            NS(label="useless", box=[78, 695, 124, 124], score=0.72),
            NS(label="suggestions", box=[78, 695, 124, 124], score=0.98),
            NS(label="cards", box=[225, 695, 124, 124], score=0.91),
        ]

        def run_rec(node, _img, pipeline_override=None):
            if node == MID.ProduceHIFCardStrengthenAuto.YOLO_NODE:
                return NS(hit=True, all_results=yolo_items, filtered_results=yolo_items)
            param = (pipeline_override or {}).get(node, {})
            if param.get("recognition") == "TemplateMatch":
                tpl = param.get("template")
                if tpl == MID.ProduceHIFCardStrengthenAuto.HEADER_ICON_TEMPLATE and not state["submitted"]:
                    return NS(hit=True, filtered_results=[NS(box=[10, 30, 130, 52], score=0.95)])
                if tpl == MID.ProduceHIFCardStrengthenAuto.STRENGTHEN_BTN_TEMPLATE and state["selected"] is not None and not state["submitted"]:
                    return NS(hit=True, filtered_results=[NS(box=[250, 1110, 220, 60], score=0.95)])
                return NS(hit=False, filtered_results=[])
            entries = []
            if not state["submitted"]:
                entries.append(("強化", [20, 35, 80, 40], 0.96))
                if state["selected"] == (287, 757):
                    entries.append(("静かな意志", [200, 108, 200, 36], 0.97))
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            if (x, y) in ((140, 757), (287, 757)):
                state["selected"] = (x, y)
            elif y >= 1080:
                state["submitted"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks, swipe_ok=False)
        ctx.tasker.controller.post_click = on_click
        view = _strategy_view(priority=["静かな意志+"])
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view), \
                patch.object(MID, "_is_button_active", return_value=True):
            self.assertTrue(MID.ProduceHIFCardStrengthenAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardStrengthenFlag")))
        self.assertNotIn((140, 757), clicks)
        self.assertEqual(clicks, [(287, 757), (360, 1140)])

    def test_strengthen_swipe_end_hold_350_passthrough_in_scroll_and_recover_top(self):
        action = MID.ProduceHIFCardStrengthenAuto()
        self.assertEqual(action.SWIPE_END_HOLD, 350)
        action._list_offset = 0
        frame = _make_base_frame(100)
        direct_actions = []
        ctx = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            clicks=[],
            direct_actions=direct_actions,
        )

        # 1) _scroll_list 正常测距：end_hold=350 透传到 swipe_running -> run_action_direct("Swipe", param)
        with _virtual_clock(), patch.object(COMMON, "_hif_list_scroll_shift", return_value=147):
            delta = action._scroll_list(ctx, 1)
        self.assertEqual(delta, 147)
        self.assertEqual(action._list_offset, 147)
        self.assertEqual(len(direct_actions), 1)
        kind, param = direct_actions[0]
        self.assertEqual(kind, "Swipe")
        self.assertEqual(param.begin, [360, 1000, 1, 1])
        self.assertEqual(param.end, [[360, 860, 1, 1]])
        self.assertEqual(param.duration, [1000])
        self.assertEqual(param.end_hold, [350])

        # 2) 位移无法确认时触发 _recover_top，同样透传 end_hold=350 并反向滑回顶部
        direct_actions.clear()
        with _virtual_clock(), patch.object(COMMON, "_hif_list_scroll_shift", return_value=None):
            delta_none = action._scroll_list(ctx, 1)
        self.assertIsNone(delta_none)
        self.assertEqual(action._list_offset, 0)
        self.assertEqual(len(direct_actions), 2)
        self.assertEqual(direct_actions[0][1].end_hold, [350])
        self.assertEqual(direct_actions[1][1].begin, [360, 860, 1, 1])
        self.assertEqual(direct_actions[1][1].end, [[360, 1000, 1, 1]])
        self.assertEqual(direct_actions[1][1].end_hold, [350])


class ScheduleDay3AndTrainRegexTest(unittest.TestCase):
    def setUp(self):
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()

    def tearDown(self):
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()

    def _run_rest_action(
        self,
        *,
        day_text: str,
        day3_action: str,
        frame_entries_fn,
        go_out_tpl_fn=None,
        task_id: int = 9100,
    ):
        idx = [-1]
        clicks = []
        base = _make_base_frame()

        def screencap():
            idx[0] += 1
            return (idx[0], base)

        def run_rec(node, img_pair, pipeline_override=None):
            frame_i, _raw = img_pair
            param = (pipeline_override or {}).get(node, {})
            if param.get("recognition") == "TemplateMatch" and param.get("template") == "produce/NIA/go_out.png":
                box = go_out_tpl_fn(frame_i) if go_out_tpl_fn else None
                if box is not None:
                    return NS(hit=True, filtered_results=[NS(box=list(box), score=0.95)])
                return NS(hit=False, filtered_results=[])
            entries = [
                (day_text, [80, 86, 56, 36], 0.96),
                ("休む", [610, 820, 60, 40], 0.96),
                *frame_entries_fn(frame_i),
            ]
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        ctx = _make_context(screencap_fn=screencap, run_rec_fn=run_rec, clicks=clicks)
        action = SCHEDULE.ProduceHIF__ProduceHIFRestAuto()
        view = _strategy_view(schedule={"day3_action": day3_action, "day6_action": "rest"})
        with _virtual_clock(), \
                patch.object(COMMON, "_safe_profession_view", return_value=view), \
                patch.object(COMMON, "_hif_defer", return_value=True) as mock_defer:
            ok = action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFRestFlag", task_detail=NS(task_id=task_id)))
        return ok, clicks, mock_defer, idx[0]

    def test_day3_plan_b_multi_frame_retry_hits_target_without_rest(self):
        # 1) go_out: 初始帧与第 1 次重采样漏检，第 2 次重采样（第 3 次截图，index=3）模板命中
        ok, clicks, mock_defer, _ = self._run_rest_action(
            day_text="4日",
            day3_action="go_out",
            frame_entries_fn=lambda _i: [],
            go_out_tpl_fn=lambda i: [230, 950, 100, 100] if i >= 3 else None,
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [(280, 1000)])
        self.assertEqual(mock_defer.call_count, 0)
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until, 0.0)

        # 2) supply: 初始漏检，重采样命中差し入れ
        ok2, clicks2, mock_defer2, _ = self._run_rest_action(
            day_text="4日",
            day3_action="supply",
            frame_entries_fn=lambda i: [("差し入れ", [300, 1040, 120, 40], 0.96)] if i >= 3 else [],
        )
        self.assertTrue(ok2)
        self.assertEqual(clicks2, [(360, 1060)])
        self.assertEqual(mock_defer2.call_count, 0)
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until, 0.0)

    def test_day3_plan_b_sibling_visible_refuses_rest_and_defers(self):
        # 1) 目标 go_out 始终未命中，但兄弟槽 差し入れ 可见 -> 拒休并 _hif_defer
        ok, clicks, mock_defer, _ = self._run_rest_action(
            day_text="4日",
            day3_action="go_out",
            frame_entries_fn=lambda _i: [("差し入れ", [300, 1040, 120, 40], 0.96)],
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [])
        self.assertEqual(mock_defer.call_count, 1)
        self.assertIn("同排其他行动按钮可见", mock_defer.call_args.args[2])
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until, 0.0)

        # 2) 目标 supply 始终未命中，但同排其他行动按钮 おでかけ 可见 -> 拒休并 _hif_defer
        ok2, clicks2, mock_defer2, _ = self._run_rest_action(
            day_text="4日",
            day3_action="supply",
            frame_entries_fn=lambda _i: [("おでかけ", [200, 1050, 120, 34], 0.96)],
        )
        self.assertTrue(ok2)
        self.assertEqual(clicks2, [])
        self.assertEqual(mock_defer2.call_count, 1)
        self.assertIn("同排其他行动按钮可见", mock_defer2.call_args.args[2])

    def test_rest_exhausted_halfwidth_and_fullwidth_zero_refuses_rest_and_defers(self):
        for badge_text in ("あと0回", "あと０回"):
            with self.subTest(badge=badge_text):
                ok, clicks, mock_defer, _ = self._run_rest_action(
                    day_text="4日",
                    day3_action="rest",
                    frame_entries_fn=lambda _i, txt=badge_text: [(txt, [580, 780, 100, 32], 0.97)],
                )
                self.assertTrue(ok)
                self.assertEqual(clicks, [])
                self.assertEqual(mock_defer.call_count, 1)
                self.assertIn("あと0回", mock_defer.call_args.args[2])
                self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until, 0.0)

        # 正向边界：あと10回 / あと1回 不可误判为 0 回
        action = SCHEDULE.ProduceHIF__ProduceHIFRestAuto()
        for valid_text in ("あと10回", "あと1回"):
            ctx = _make_context(
                screencap_fn=lambda: _make_base_frame(),
                run_rec_fn=lambda node, _img, pipeline_override=None, txt=valid_text: _ocr_match_entries(
                    [(txt, [580, 780, 100, 32], 0.97)],
                    pipeline_override[node]["roi"],
                    pipeline_override[node].get("expected"),
                ),
                clicks=[],
            )
            self.assertFalse(action._is_rest_exhausted(ctx, _make_base_frame()), valid_text)

    def test_day3_plan_b_falls_back_to_rest_only_when_both_slots_missing_and_rest_available(self):
        # 1) 双槽不可见且休息可用（あと1回）-> 允许回退点击 REST_POS[4] 并武装 _confirm_until
        ok, clicks, mock_defer, _ = self._run_rest_action(
            day_text="4日",
            day3_action="go_out",
            frame_entries_fn=lambda _i: [("あと1回", [580, 780, 100, 32], 0.97)],
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [SCHEDULE.ProduceHIF__ProduceHIFRestAuto.REST_POS[4]])
        self.assertEqual(mock_defer.call_count, 0)
        self.assertGreater(SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until, 0.0)

        # 2) 双槽不可见但休息显示全角 あと０回 -> 依然拒休并 _hif_defer
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0
        ok2, clicks2, mock_defer2, _ = self._run_rest_action(
            day_text="4日",
            day3_action="go_out",
            frame_entries_fn=lambda _i: [("あと０回", [580, 780, 100, 32], 0.97)],
        )
        self.assertTrue(ok2)
        self.assertEqual(clicks2, [])
        self.assertEqual(mock_defer2.call_count, 1)
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until, 0.0)

    def test_train_truncated_regex_matches_live_labels_and_rejects_card_descriptions(self):
        positives = (
            "Vi.公開",
            "Vi.公開レ",
            "Vi.公開レッ",
            "Vi.公開レッス",
            "公開トレーニング",
            "Vo.公開レッスン",
        )
        negatives = (
            "レッスン中1回",
            "SPレッスン終了時",
            "公開レッスン終了時",
        )
        action_re = SCHEDULE.ProduceHIF__ProduceHIFTrainAuto.COURSE_LABEL_RE
        flag_re = RECO.ProduceHIF__ProduceHIFTrainFlagAuto.TRAIN_LABEL_RE
        for text in positives:
            self.assertIsNotNone(action_re.fullmatch(text), f"action 正则应命中: {text}")
            self.assertIsNotNone(flag_re.fullmatch(text), f"flag 正则应命中: {text}")
        for text in negatives:
            self.assertIsNone(action_re.fullmatch(text), f"action 正则应拒判: {text}")
            self.assertIsNone(flag_re.fullmatch(text), f"flag 正则应拒判: {text}")

        # _training_buttons_ready 三列联调：含截断右列 Vi.公開レッ 放行，含 レッスン中1回 拒绝
        def check_ready(entries):
            ctx = NS(
                run_recognition=lambda node, _img, pipeline_override=None: _ocr_match_entries(
                    entries, pipeline_override[node]["roi"], pipeline_override[node]["expected"]
                )
            )
            return SCHEDULE.ProduceHIF__ProduceHIFTrainAuto._training_buttons_ready(ctx, _make_base_frame())

        self.assertTrue(check_ready([
            ("Vo.公開レッスン", [110, 1070, 130, 34], 0.96),
            ("公開トレーニング", [300, 1070, 130, 34], 0.96),
            ("Vi.公開レッ", [490, 1070, 110, 34], 0.95),
        ]))
        self.assertFalse(check_ready([
            ("Vo.公開レッスン", [110, 1070, 130, 34], 0.96),
            ("公開トレーニング", [300, 1070, 130, 34], 0.96),
            ("レッスン中1回", [490, 1070, 130, 34], 0.96),
        ]))

        # TrainFlagAuto 端到端校验：训练日（5日）仅放行真实截断训练标签，拒判卡牌说明文案
        flag = RECO.ProduceHIF__ProduceHIFTrainFlagAuto()
        for text, should_hit in (("Vi.公開レッス", True), ("SPレッスン終了時", False), ("公開レッスン終了時", False)):
            entries = [("5日", [80, 86, 56, 36], 0.96), (text, [480, 1070, 140, 34], 0.96)]
            ctx = NS(
                run_recognition=lambda node, _img, pipeline_override=None, e=entries: _ocr_match_entries(
                    e, pipeline_override[node]["roi"], pipeline_override[node]["expected"]
                )
            )
            res = flag.analyze(ctx, NS(image=_make_base_frame(), task_detail=NS(task_id=9201)))
            self.assertEqual(res.box is not None, should_hit, text)


class LessonOptionDynamicFlowTest(unittest.TestCase):
    def setUp(self):
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._lesson_index = 1

    def tearDown(self):
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None

    def test_detect_choice_rows_white_bars_and_purple_preview_bars(self):
        opt = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto

        white_frame = _make_base_frame(60)
        _paint_lesson_bars(white_frame, mode="white")
        white_rows = opt._detect_choice_rows(white_frame)
        self.assertEqual([(attr, sel) for attr, _box, sel in white_rows], [("Vo", False), ("Da", False), ("Vi", False)])
        self.assertEqual([box for _a, box, _s in white_rows], [[52, 665, 616, 70], [52, 765, 616, 70], [52, 865, 616, 70]])

        # 紫幕预览态：第 2 行高亮选中 + 其余两行阴影与淡色属性标
        purple_frame = _make_base_frame(60)
        _paint_lesson_bars(purple_frame, mode="purple", selected_idx=1)
        purple_rows = opt._detect_choice_rows(purple_frame)
        self.assertEqual([(attr, sel) for attr, _box, sel in purple_rows], [("Vo", False), ("Da", True), ("Vi", False)])

        # 仅有阴影三行但无任何高亮实色已选行 -> 拒绝
        shaded_no_sel = _make_base_frame(60)
        _paint_lesson_bars(shaded_no_sel, mode="purple", selected_idx=None)
        self.assertEqual(opt._detect_choice_rows(shaded_no_sel), [])

    def test_detect_ocr_choice_rows_fallback_requires_lesson_header_and_icon_colors(self):
        action = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto()
        broken_frame = _make_base_frame(50)
        _paint_lesson_bars(broken_frame, mode="ocr_broken", with_header_panel=True)
        self.assertEqual(action._detect_choice_rows(broken_frame), [])

        entries = [
            ("授業", [45, 55, 80, 40], 0.98),
            ("ボーカルを大きく伸ばす", [80, 684, 340, 32], 0.96),
            ("ダンスを大きく伸ばす", [80, 784, 340, 32], 0.96),
            ("ビジュアルを大きく伸ばす", [80, 884, 360, 32], 0.96),
        ]
        ctx = NS(
            run_recognition=lambda node, _img, pipeline_override=None: _ocr_match_entries(
                entries, pipeline_override[node]["roi"], pipeline_override[node]["expected"]
            )
        )
        rows = action._detect_option_rows(ctx, broken_frame)
        self.assertEqual([(attr, sel) for attr, _box, sel in rows], [("Vo", False), ("Da", False), ("Vi", False)])
        self.assertEqual([box[1] for _a, box, _s in rows], [663, 763, 863])

        # 无左上白底授業标题时拒绝走 OCR 兜底
        no_header_frame = _make_base_frame(50)
        _paint_lesson_bars(no_header_frame, mode="ocr_broken", with_header_panel=False)
        self.assertEqual(action._detect_option_rows(ctx, no_header_frame), [])

    def test_option_auto_dynamic_white_waits_stable_double_clicks_and_confirms_two_frame_exit(self):
        # 帧序列：入场白条 -> 同几何像素跳变帧(不稳定) -> 回稳两帧 -> 双击 -> 区域未变假离页(missing=0) -> 双帧真离页
        f_white = _make_base_frame(60)
        _paint_lesson_bars(f_white, mode="white")
        f_anim = f_white.copy()
        f_anim[665:735, 120:610] = (205, 205, 250)  # 仍满足白条阈值，但内部像素差 > 12，验证 _observations_stable
        f_unchanged_miss = f_white.copy()
        f_unchanged_miss[665:935, 85:115] = (60, 60, 60)  # 缺属性标致行检漏检，但整体均值差 < 8.0 不算离页
        f_exit = _make_base_frame(160)

        self.assertEqual(len(SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._detect_choice_rows(f_anim)), 3)
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._detect_choice_rows(f_unchanged_miss), [])
        self.assertFalse(SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._frame_region_changed(f_white, f_unchanged_miss))

        frames = [f_white, f_anim, f_white, f_white, f_white, f_unchanged_miss, f_exit, f_exit]
        idx = [0]
        clicks = []

        def screencap():
            cur = frames[min(idx[0], len(frames) - 1)]
            idx[0] += 1
            return cur

        ctx = _make_context(
            screencap_fn=screencap,
            run_rec_fn=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            clicks=clicks,
        )
        view = _strategy_view(schedule={"lesson1_category": "集中"})
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(
                SCHEDULE.ProduceHIF__ProduceHIFOptionAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFOptionFlag"))
            )
        # 选中第 2 行（集中 -> center=(360, 800)）双击（含首击后基准刷新截屏），并严格等待 2 帧变化离页
        self.assertEqual(clicks, [(360, 800), (360, 800)])
        self.assertEqual(idx[0], 8)

    def test_option_auto_dynamic_already_selected_single_clicks_and_bounded_retry_on_linger(self):
        # 1) 紫幕预览目标行 1 已选中 -> 首击即提交（仅 1 击），随后双帧离页
        f_purple = _make_base_frame(60)
        _paint_lesson_bars(f_purple, mode="purple", selected_idx=1)
        f_exit = _make_base_frame(170)

        frames1 = [f_purple, f_purple, f_exit, f_exit]
        idx1 = [0]
        clicks1 = []
        ctx1 = _make_context(
            screencap_fn=lambda: frames1[min((idx1.__setitem__(0, idx1[0] + 1) or idx1[0] - 1), len(frames1) - 1)],
            run_rec_fn=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            clicks=clicks1,
        )
        view = _strategy_view(schedule={"lesson1_category": "集中"})
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(
                SCHEDULE.ProduceHIF__ProduceHIFOptionAuto().run(ctx1, NS(node_name="ProduceHIF__ProduceHIFOptionFlag"))
            )
        self.assertEqual(clicks1, [(360, 800)])

        # 2) 白条两击（含首击后基准刷新截屏）后三横条仍稳定滞留 2 帧 -> 有界补点第 3 击后双帧离页
        f_white = _make_base_frame(60)
        _paint_lesson_bars(f_white, mode="white")
        frames2 = [f_white, f_white, f_white, f_white, f_white, f_exit, f_exit]
        idx2 = [0]
        clicks2 = []
        ctx2 = _make_context(
            screencap_fn=lambda: frames2[min((idx2.__setitem__(0, idx2[0] + 1) or idx2[0] - 1), len(frames2) - 1)],
            run_rec_fn=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            clicks=clicks2,
        )
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(
                SCHEDULE.ProduceHIF__ProduceHIFOptionAuto().run(ctx2, NS(node_name="ProduceHIF__ProduceHIFOptionFlag"))
            )
        self.assertEqual(clicks2, [(360, 800), (360, 800), (360, 800)])


class RecoFlagsSupportDialogueAndGuardsTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0

    def tearDown(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0

    def test_generic_options_flag_orange_continuation_honors_gate_lesson_3200_and_layout(self):
        reco = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto()
        orange_frame = _make_base_frame(70)
        orange_frame[682:714, 62:80] = (230, 230, 230)
        _paint_option_row(orange_frame, (52, 660, 616, 80), orange=True)

        # 1) 8s 门控期内直接拒绝，零模板/OCR 调用
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = time.time() + 8.0
        called = []
        ctx_gate = NS(run_recognition=lambda node, *_a, **_k: called.append(node) or NS(hit=False))
        self.assertIsNone(reco.analyze(ctx_gate, NS(image=orange_frame)).box)
        self.assertEqual(called, [])
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0

        # 2) 白底模板失效但邻行伴随模板(0.8)命中 + 含 /3200 外出上限栏（无左上授業）-> 橙框续接命中
        def run_companion(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                if param["threshold"] == reco.ORANGE_COMPANION_THRESHOLD:
                    return NS(hit=True, filtered_results=[NS(box=[52, 760, 616, 80], score=0.84)])
                return NS(hit=False, filtered_results=[])
            return _ocr_match_entries(
                [("Vo 1200/3200", [140, 320, 220, 40], 0.97), ("おでかけ", [40, 45, 110, 40], 0.97)],
                param["roi"],
                param.get("expected"),
            )

        res = reco.analyze(NS(run_recognition=run_companion), NS(image=orange_frame))
        self.assertEqual(res.box, [52, 660, 616, 80])

        # 3) 伴随模板也失效时，靠 OCR 2~3 等距文本行构成真实布局仍放行；但含左上「授業」或孤立橙条均拒绝
        text_layout = [
            ("スキルカード強化", [90, 684, 240, 32], 0.97),
            ("体力回復", [90, 784, 180, 32], 0.97),
            ("Vo 1200/3200", [140, 320, 220, 40], 0.97),
        ]

        def run_ocr_only(entries):
            def _fn(node, _img, pipeline_override=None):
                param = pipeline_override[node]
                if param["recognition"] == "TemplateMatch":
                    return NS(hit=False, filtered_results=[])
                return _ocr_match_entries(entries, param["roi"], param.get("expected"))

            return reco.analyze(NS(run_recognition=_fn), NS(image=orange_frame))

        self.assertEqual(run_ocr_only(text_layout).box, [52, 660, 616, 80])
        self.assertIsNone(run_ocr_only([*text_layout, ("授業", [45, 55, 80, 40], 0.98)]).box)
        self.assertIsNone(run_ocr_only([("孤立标题", [90, 684, 140, 32], 0.97)]).box)

        # 3b) 2 行外出橙框在第 1 行(y=760..840)且上槽暗区含 y=690 预览文案 -> 忽略上槽文案，按 2 行布局命中
        two_row_orange = _make_base_frame(70)
        _paint_option_row(two_row_orange, (52, 760, 616, 80), orange=True)
        two_row_entries = [
            ("効果プレビュー文言", [90, 684, 240, 32], 0.97),
            ("基本カードを削除", [90, 784, 220, 32], 0.97),
            ("体力回復", [90, 884, 180, 32], 0.97),
        ]
        res_2row = reco.analyze(
            NS(
                run_recognition=lambda node, _img, pipeline_override=None: (
                    NS(hit=False, filtered_results=[])
                    if pipeline_override[node]["recognition"] == "TemplateMatch"
                    else _ocr_match_entries(
                        two_row_entries,
                        pipeline_override[node]["roi"],
                        pipeline_override[node].get("expected"),
                    )
                )
            ),
            NS(image=two_row_orange),
        )
        self.assertEqual(res_2row.box, [52, 760, 616, 80])

        # 4) 双行橙框过渡态直接拒绝
        dual_orange = orange_frame.copy()
        _paint_option_row(dual_orange, (52, 760, 616, 80), orange=True)
        self.assertIsNone(
            reco.analyze(NS(run_recognition=run_companion), NS(image=dual_orange)).box
        )

    def test_mid_overlay_tap_support_dialogue_yields_to_buttons_advances_clean_and_preserves_four_overlays(self):
        reco = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        frame = _make_base_frame()
        dialogue_entries = [
            ("あさり先生", [52, 916, 120, 32], 0.97),
            ("お疲れさま、よく頑張ったわね！", [72, 986, 360, 32], 0.96),
        ]

        def run_dialogue_with_yield(hit_yield_node: str | None, entries=dialogue_entries):
            def _fn(node, _img, pipeline_override=None):
                if node in reco.DIALOGUE_YIELD_NODES:
                    return NS(hit=(node == hit_yield_node))
                param = pipeline_override[node]
                return _ocr_match_entries(entries, param["roi"], param.get("expected"))

            return reco.analyze(NS(run_recognition=_fn), NS(image=frame))

        # 1) 对 ProduceSkip / ProduceSkipChatFlag / ProduceHIFButton 全部礼让
        for yield_node in (
            "ProduceHIF__ProduceSkip",
            "ProduceHIF__ProduceSkipChatFlag",
            "ProduceHIF__ProduceHIFButton",
        ):
            with self.subTest(yield_node=yield_node):
                self.assertIsNone(run_dialogue_with_yield(yield_node).box)

        # 2) 无可跳过/功能按钮时正常推进
        self.assertEqual(run_dialogue_with_yield(None).box, [120, 320, 1, 1])

        # 3) 未知说话人或不含平假名的台词拒判
        self.assertIsNone(
            run_dialogue_with_yield(
                None,
                entries=[("モブ観客", [52, 916, 120, 32], 0.97), ("すごいですね！", [72, 986, 220, 32], 0.96)],
            ).box
        )
        self.assertIsNone(
            run_dialogue_with_yield(
                None,
                entries=[("あさり先生", [52, 916, 120, 32], 0.97), ("OK! CLEAR!", [72, 986, 220, 32], 0.96)],
            ).box
        )

        # 4) 原 4 类纯 TAP 浮层不受支援尾句礼让逻辑影响（即使礼让节点命中仍正常返回安全点击框）
        four_overlays = (
            ("スター性獲得", [220, 380, 260, 50]),
            ("静かな意志を強化しました", [140, 960, 420, 46]),
            ("タップして次へ", [260, 1165, 200, 36]),
            ("山札にあるスキルカードが22枚になるよう", [100, 950, 520, 48]),
        )
        for text, box in four_overlays:
            with self.subTest(overlay=text):
                res = run_dialogue_with_yield("ProduceHIF__ProduceSkip", entries=[(text, box, 0.97)])
                self.assertEqual(res.box, [120, 320, 1, 1])

    def test_np_ready_and_pixel_helpers_degrade_safely_under_stub_numpy(self):
        fake_img = NS(shape=(1280, 720, 3))
        dummy_ctx = NS(run_recognition=lambda *_a, **_k: NS(hit=False))

        # mid_events 在桩 numpy 下全部安全降级零异常
        self.assertIsNone(STUB_MID._np_ready(fake_img))
        self.assertEqual(STUB_MID._detect_orange_option_bands(fake_img), [])
        self.assertFalse(STUB_MID._is_row_orange_selected(fake_img, (52, 660, 616, 80)))
        self.assertFalse(STUB_MID._selected_card_box_matches(fake_img, [158, 823, 124, 124]))

        # schedule.ProduceHIFOptionAuto 在桩 numpy 下安全降级零异常
        opt_cls = STUB_SCHEDULE.ProduceHIF__ProduceHIFOptionAuto
        self.assertIsNone(opt_cls._np_ready(fake_img))
        self.assertEqual(opt_cls._detect_choice_rows(fake_img), [])
        self.assertEqual(opt_cls._detect_ocr_choice_rows(dummy_ctx, fake_img), [])
        self.assertFalse(opt_cls._is_lesson_header_present(dummy_ctx, fake_img))
        self.assertTrue(opt_cls._frame_region_changed(fake_img, fake_img))

        # reco/produce.py 在桩 numpy 下安全降级零异常
        self.assertFalse(STUB_RECO._np_ready(fake_img))
        self.assertEqual(STUB_RECO._detect_orange_option_bands(fake_img), [])

        # 真实 numpy 下非 720x1280 截图同样安全返回 False/None
        landscape = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.assertFalse(RECO._np_ready(landscape))
        self.assertIsNone(MID._np_ready(landscape))
        self.assertIsNone(SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._np_ready(landscape))

    def test_recognizers_explicitly_reject_discard_confirm_and_card_detail_registered_safe(self):
        frame = _make_base_frame(70)
        orange_frame = _make_base_frame(70)
        orange_frame[682:714, 62:80] = (230, 230, 230)
        _paint_option_row(orange_frame, (52, 660, 616, 80), orange=True)
        discard_entry = ("廃棄確認", [240, 560, 180, 44], 0.99)

        # 0) _HIF_SAFE_SCENES 已登记 ProduceHIFCloseCardDetail，且各简繁/日文廃棄確認均可命中
        self.assertIn("ProduceHIFCloseCardDetail", COMMON._HIF_SAFE_SCENES)
        for variant in ("廃棄確認", "廃弃確認", "废弃确认", "丢弃确认", "丟棄確認"):
            ctx_var = NS(
                run_recognition=lambda node, _img, pipeline_override=None, v=variant: _ocr_match_entries(
                    [(v, [240, 560, 180, 44], 0.98)],
                    pipeline_override[node]["roi"],
                    pipeline_override[node]["expected"],
                )
            )
            self.assertTrue(RECO._is_discard_confirm_visible(ctx_var, frame), variant)

        def ctx_from(entries, *, tpl_hit_map: dict[str, list[int]] | None = None):
            def _fn(node, _img, pipeline_override=None):
                if node in RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto.DIALOGUE_YIELD_NODES:
                    return NS(hit=False)
                param = (pipeline_override or {}).get(node, {})
                if param.get("recognition") == "TemplateMatch":
                    tpl = param.get("template")
                    key = tpl[0] if isinstance(tpl, list) and tpl else tpl
                    box = (tpl_hit_map or {}).get(key)
                    if box is not None and param.get("threshold", 0.0) <= 0.85:
                        return NS(hit=True, filtered_results=[NS(box=list(box), score=0.95)], box=list(box))
                    return NS(hit=False, filtered_results=[])
                return _ocr_match_entries(entries, param["roi"], param.get("expected"))

            return NS(run_recognition=_fn)

        # 1) ProduceHIFCardDetailFlagAuto：正常命中 閉じる / 安全兜底区；含廃棄確認或戻す一律拒绝
        detail_flag = RECO.ProduceHIF__ProduceHIFCardDetailFlagAuto()
        self.assertEqual(
            detail_flag.analyze(
                ctx_from([("スキルカード詳細", [140, 110, 260, 42], 0.98), ("閉じる", [260, 1150, 160, 50], 0.98)]),
                NS(image=frame),
            ).box,
            [260, 1150, 160, 50],
        )
        self.assertEqual(
            detail_flag.analyze(
                ctx_from([("スキルカード詳細", [140, 110, 260, 42], 0.98)]),
                NS(image=frame),
            ).box,
            RECO._CARD_DETAIL_CLOSE_FALLBACK_BOX,
        )
        self.assertIsNone(
            detail_flag.analyze(
                ctx_from([("スキルカード詳細", [140, 110, 260, 42], 0.98), discard_entry]),
                NS(image=frame),
            ).box
        )
        self.assertIsNone(
            detail_flag.analyze(
                ctx_from([("スキルカード詳細", [140, 110, 260, 42], 0.98), ("戻す", [120, 1130, 90, 40], 0.98)]),
                NS(image=frame),
            ).box
        )

        # 2) ProduceHIFRestConfirmFlagAuto：窗口内模板命中但含廃棄確認时必须拒绝
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = time.time() + 10.0
        rest_confirm = RECO.ProduceHIF__ProduceHIFRestConfirmFlagAuto()
        rest_tpl = {rest_confirm.TPL: [380, 1120, 220, 60]}
        self.assertIsNotNone(rest_confirm.analyze(ctx_from([], tpl_hit_map=rest_tpl), NS(image=frame)).box)
        self.assertIsNone(rest_confirm.analyze(ctx_from([discard_entry], tpl_hit_map=rest_tpl), NS(image=frame)).box)

        # 3) ProduceHIFCardGetFlagAuto：含廃棄確認或スキルカード詳細时必须拒绝
        card_get_flag = RECO.ProduceHIF__ProduceHIFCardGetFlagAuto()
        prompt_entry = ("受け取るスキルカードを選んでください", [110, 560, 500, 42], 0.96)
        self.assertIsNone(card_get_flag.analyze(ctx_from([prompt_entry, discard_entry]), NS(image=frame)).box)
        self.assertIsNone(
            card_get_flag.analyze(
                ctx_from([prompt_entry, ("スキルカード詳細", [140, 110, 260, 42], 0.98)]),
                NS(image=frame),
            ).box
        )

        # 4) ProduceHIFGenericOptionsFlagAuto：已选橙框续接在廃棄確認/通信エラー/戻す下拒绝
        gen_opt_flag = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto()
        comp_tpl = {"produce/choose_null.png": [52, 760, 616, 80]}
        for guard_entry in (
            discard_entry,
            ("通信エラー", [220, 880, 240, 40], 0.98),
            ("戻す", [120, 1130, 90, 40], 0.98),
        ):
            with self.subTest(guard=guard_entry[0]):
                self.assertIsNone(
                    gen_opt_flag.analyze(ctx_from([guard_entry], tpl_hit_map=comp_tpl), NS(image=orange_frame)).box
                )

        # 5) ProduceHIFMidOverlayTapAuto：原浮层与支援尾句在廃棄確認下均必须拒绝
        overlay_flag = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        self.assertIsNone(
            overlay_flag.analyze(
                ctx_from([("スター性獲得", [220, 380, 260, 50], 0.97), discard_entry]),
                NS(image=frame),
            ).box
        )
        self.assertIsNone(
            overlay_flag.analyze(
                ctx_from([
                    ("あさり先生", [52, 916, 120, 32], 0.97),
                    ("お疲れさま、よく頑張ったわね！", [72, 986, 360, 32], 0.96),
                    discard_entry,
                ]),
                NS(image=frame),
            ).box
        )


if __name__ == "__main__":
    unittest.main()
