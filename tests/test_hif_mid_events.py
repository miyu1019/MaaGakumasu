"""HIF 中间事件识别器、第3天外出(go_out)、强化候选评分与 mid_events 5 个新动作全覆盖单元测试。"""
from __future__ import annotations

import contextlib
import importlib.util
import re
import sys
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import card_fallback, strategy_v2  # noqa: E402
from tests.test_hif_behavior import PRODUCE as BEHAVIOR_PRODUCE, STUB_MODULES, load_action_package  # noqa: E402

# 保留真实 numpy 与 cv2，完整覆盖像素亮度/饱和度判定、空位检测与门控逻辑。
_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
SCHEDULE = _MODS["schedule"]
PRODUCE = _MODS["produce"]
MID = _PKG.mid_events


def _load_reco_module():
    package = "hif_reco_mid_events_test"
    action = types.ModuleType(f"{package}.action.produce")
    action.ProduceHIF__ProduceCardsAuto = NS(
        TURN_COUNT_ROI=[34, 68, 56, 44],
        TURN_COUNT_WIDE_ROI=[14, 64, 88, 64],
        TURN_COUNT_EXPECTED=r"\d{1,2}",
    )
    action.ProduceHIF__ProduceHIFOptionAuto = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto
    for name in (
        "ProduceHIF__ProduceHIFConsultAuto",
        "ProduceHIF__ProduceHIFLessonAuto",
        "ProduceHIF__ProduceHIFRestAuto",
        "ProduceHIF__ProduceHIFTrainAuto",
    ):
        setattr(action, name, MagicMock(name=name))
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
    reco_path = ROOT / "extensions/hif/agent/hif/reco/produce.py"
    spec = importlib.util.spec_from_file_location(f"{package}.reco.produce", reco_path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


RECO = _load_reco_module()


def _roi_intersects(box, roi) -> bool:
    bx, by, bw, bh = box
    rx, ry, rw, rh = roi
    return not (bx + bw <= rx or rx + rw <= bx or by + bh <= ry or ry + rh <= by)


def _ocr_match_entries(entries, roi, expected):
    """按 ROI 与正则 expected 过滤模拟 OCR 条目，真实校验生产正则与 ROI。"""
    hits = []
    for text, box, score in entries:
        if not _roi_intersects(box, roi):
            continue
        if expected and not re.search(expected, text):
            continue
        hits.append(NS(text=text, box=list(box), score=score))
    return NS(hit=bool(hits), filtered_results=hits, best_result=(hits[0] if hits else None))


@contextlib.contextmanager
def _virtual_clock(start: float = 100.0):
    """可控虚拟单调时钟，零真实 sleep 并驱动超时/重试路径。"""
    clock = [start]

    def fake_monotonic():
        return clock[0]

    def fake_sleep(seconds):
        clock[0] += max(0.0, float(seconds))

    with patch.object(time, "monotonic", side_effect=fake_monotonic), \
            patch.object(time, "sleep", side_effect=fake_sleep):
        yield clock


def _make_base_frame(fill: int = 128) -> np.ndarray:
    return np.full((1280, 720, 3), fill, dtype=np.uint8)


def _paint_card_cell(frame: np.ndarray, pos: tuple[int, int], *, dimmed: bool = False) -> None:
    """在 720×1280 帧卡格内绘制带纹理的卡面（亮卡或压暗卡），满足真实空位/压暗检测。"""
    cx, cy = pos
    y0, y1 = max(0, cy - 38), min(1280, cy + 38)
    x0, x1 = max(0, cx - 38), min(720, cx + 38)
    if dimmed:
        frame[y0:y1, x0:x1] = (70, 70, 70)
        frame[y0:y1:2, x0:x1:2] = (120, 120, 120)
    else:
        frame[y0:y1, x0:x1] = (230, 210, 190)
        frame[y0:y1:2, x0:x1:2] = (140, 170, 240)


def _paint_option_row(frame: np.ndarray, box: tuple[int, int, int, int], *, dimmed: bool = False) -> None:
    """在通用选项行区域绘制亮底或灰态底板（std >= 2.0 触发视觉灰态评估）。"""
    x, y, w, h = box
    x0, x1 = max(0, x + 60), min(720, x + w - 60)
    y0, y1 = max(0, y + 12), min(1280, y + h - 12)
    if dimmed:
        frame[y0:y1, x0:x1] = (110, 110, 110)
        frame[y0:y1:2, x0:x1:2] = (130, 130, 130)
    else:
        frame[y0:y1, x0:x1] = (240, 240, 240)
        frame[y0:y1:4, x0:x1:4] = (210, 210, 210)


def _paste_png_bgr(frame: np.ndarray, rel_path: str, x: int, y: int, *, grayscale: bool = False) -> tuple[int, int, int, int]:
    """将真实模板 PNG（可选去饱和置灰）贴至 720×1280 测试帧并返回 bbox。"""
    raw = cv2.imdecode(np.frombuffer((CONTENT_ROOT / rel_path).read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
    assert raw is not None
    bgr = raw[:, :, :3].copy()
    if grayscale:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    h, w = bgr.shape[:2]
    frame[y:y + h, x:x + w] = bgr
    return (x, y, w, h)


def _make_context(
    *,
    screencap_fn,
    run_rec_fn,
    clicks: list,
    swipes: list | None = None,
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
    return NS(
        tasker=NS(stopping=False, controller=controller),
        run_recognition=run_rec_fn,
        get_node_data=lambda name: node_map.get(name, {}),
    )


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


class MidEventsRecognizerTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None

    def tearDown(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None

    def test_mid_overlay_tap_hits_four_real_overlays_and_rejects_tap_de_tsugi(self):
        reco = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        frame = _make_base_frame()

        # 确认 TAPで次へ 不在任意过场正则中
        for _label, _roi, pattern in reco.OVERLAY_CHECKS:
            self.assertNotIn("TAPで次へ", pattern)

        positive_cases = [
            ("スター性獲得", [220, 380, 260, 50]),
            ("静かな意志を強化しました", [140, 960, 420, 46]),
            ("ハッピー♪を獲得しました", [140, 960, 420, 46]),
            ("タップして次へ", [260, 1165, 200, 36]),
            ("山札にあるスキルカードが22枚になるよう", [100, 950, 520, 48]),
        ]
        for text, box in positive_cases:
            entries = [(text, box, 0.96)]
            ctx = NS(
                run_recognition=lambda _node, _img, pipeline_override=None, e=entries: _ocr_match_entries(
                    e,
                    pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                    pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
                )
            )
            res = reco.analyze(ctx, NS(image=frame))
            self.assertEqual(res.box, [120, 320, 1, 1], f"应命中实机浮层: {text}")

        # 明确拒绝最终评价页的「TAPで次へ」
        tap_entries = [
            ("TAPで次へ", [240, 1160, 220, 40], 0.99),
            ("最終プロデュース評価", [120, 180, 480, 60], 0.99),
        ]
        ctx_tap = NS(
            run_recognition=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                tap_entries,
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
            )
        )
        self.assertIsNone(reco.analyze(ctx_tap, NS(image=frame)).box)
        self.assertIsNone(reco.analyze(ctx_tap, NS(image=None)).box)

    def test_mid_overlay_tap_yields_to_final_rating_and_rejects_revert_button(self):
        reco = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        frame = _make_base_frame()

        # 1) ProduceHIFFinalRatingFlagAuto._stable > 0 时礼让返回 None 且不触发 OCR
        ocr_calls = []
        ctx_guard = NS(
            run_recognition=lambda node, _img, pipeline_override=None: ocr_calls.append(node) or NS(hit=True)
        )
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 1
        self.assertIsNone(reco.analyze(ctx_guard, NS(image=frame)).box)
        self.assertEqual(ocr_calls, [])

        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 2
        self.assertIsNone(reco.analyze(ctx_guard, NS(image=frame)).box)
        self.assertEqual(ocr_calls, [])

        # 2) 底部存在「戻す」时，即使命中「を強化しました」浮层也必须拒绝返回 None
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0
        revert_entries = [
            ("静かな意志を強化しました", [140, 960, 420, 46], 0.96),
            ("戻す", [140, 1120, 90, 40], 0.98),
        ]
        ctx_revert = NS(
            run_recognition=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                revert_entries,
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
            )
        )
        self.assertIsNone(reco.analyze(ctx_revert, NS(image=frame)).box)

    def test_generic_options_flag_honors_8s_gate_rejects_lesson_and_allows_go_out_3200(self):
        reco = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto()
        frame = _make_base_frame()

        # 1) 授业选项 8s 门控期内直接返回 None，不跑模板匹配
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = time.time() + 8.0
        called = []
        ctx_gated = NS(run_recognition=lambda node, *_a, **_k: called.append(node) or NS(hit=True))
        self.assertIsNone(reco.analyze(ctx_gated, NS(image=frame)).box)
        self.assertEqual(called, [])

        # 2) 门控结束后：模板命中但左上含「授業」时拒绝
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        lesson_entries = [("授業", [45, 55, 80, 40], 0.97)]

        def run_lesson(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                self.assertTrue(param.get("green_mask"))
                self.assertEqual(param.get("threshold"), 0.9)
                return NS(hit=True, filtered_results=[NS(box=[53, 660, 614, 80], score=0.95)])
            return _ocr_match_entries(lesson_entries, param["roi"], param["expected"])

        self.assertIsNone(reco.analyze(NS(run_recognition=run_lesson), NS(image=frame)).box)

        # 3) 含「/3200」属性上限栏的「おでかけ」外出选项页（无左上「授業」）正常放行
        go_out_entries = [
            ("おでかけ", [45, 55, 110, 40], 0.96),
            ("Vo 1200/3200", [140, 320, 220, 40], 0.96),
        ]
        seen_expected = []

        def run_go_out(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                return NS(hit=True, filtered_results=[NS(box=[53, 660, 614, 80], score=0.94)])
            seen_expected.append(param["expected"])
            return _ocr_match_entries(go_out_entries, param["roi"], param["expected"])

        res = reco.analyze(NS(run_recognition=run_go_out), NS(image=frame))
        self.assertEqual(res.box, [53, 660, 614, 80])
        self.assertEqual(seen_expected, ["授業"])

    def test_card_get_flag_allows_generic_card_and_rejects_supply_drink_item(self):
        reco = RECO.ProduceHIF__ProduceHIFCardGetFlagAuto()
        frame = _make_base_frame()

        def run_with_entries(entries):
            ctx = NS(
                run_recognition=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                    entries,
                    pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                    pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
                )
            )
            return reco.analyze(ctx, NS(image=frame))

        # 1) 放行通用「受け取るスキルカードを選んでください」
        ok_res = run_with_entries([("受け取るスキルカードを選んでください", [110, 560, 500, 42], 0.96)])
        self.assertEqual(ok_res.box, [110, 560, 500, 42])

        # 2) 拒绝含「差し入れ」顶栏
        self.assertIsNone(
            run_with_entries([
                ("差し入れ", [20, 30, 120, 40], 0.97),
                ("受け取るスキルカードを選んでください", [110, 560, 500, 42], 0.96),
            ]).box
        )

        # 3) 拒绝 Pドリンク / Pドリング（OCR 误字）/ Pアイテム 及拆框同 ROI 命中
        for excluded_entries in (
            [("受け取るPドリンクを選んでください", [110, 560, 500, 42], 0.96)],
            [("受け取るPドリングを選んでください", [110, 560, 500, 42], 0.95)],
            [("受け取るPアイテムを選んでください", [110, 560, 500, 42], 0.96)],
            [
                ("受け取るものを選択してください", [110, 560, 420, 38], 0.95),
                ("Pドリンク", [160, 610, 140, 32], 0.94),
            ],
        ):
            self.assertIsNone(run_with_entries(excluded_entries).box, f"应拒绝: {excluded_entries}")


class ScheduleDay3GoOutTest(unittest.TestCase):
    def setUp(self):
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0

    def tearDown(self):
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0

    def _run_day3_go_out(self, *, tpl_box=None, ocr_box=None, day_text: str = "4日"):
        frame = _make_base_frame()
        clicks = []
        calls = []

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            calls.append((node, param))
            if node == "ProduceHIF__ProduceIdentityMatch" and param.get("template") == "produce/NIA/go_out.png":
                if tpl_box is not None:
                    return NS(hit=True, filtered_results=[NS(box=list(tpl_box), score=0.95)])
                return NS(hit=False, filtered_results=[])
            if node == "ProduceHIF__ProduceRecognitionScore":
                exp = param.get("expected", "")
                if exp == r"\d+日":
                    return NS(hit=True, filtered_results=[NS(text=day_text, box=[80, 86, 56, 36], score=0.96)])
                if exp == "休む":
                    return NS(hit=True, filtered_results=[NS(text="休む", box=[610, 820, 60, 40], score=0.96)])
                if exp == "おでかけ":
                    if ocr_box is not None:
                        return NS(hit=True, filtered_results=[NS(text="おでかけ", box=list(ocr_box), score=0.95)])
                    return NS(hit=False, filtered_results=[])
            return NS(hit=False, filtered_results=[])

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks)
        action = SCHEDULE.ProduceHIF__ProduceHIFRestAuto()
        view = _strategy_view(schedule={"day3_action": "go_out", "day6_action": "rest"})
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            ok = action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFRestFlag", task_detail=NS(task_id=9001)))
        return ok, clicks, calls

    def test_day3_go_out_prefers_template_over_ocr_and_rest(self):
        ok, clicks, calls = self._run_day3_go_out(tpl_box=[230, 950, 100, 100], ocr_box=[220, 1050, 120, 30])
        self.assertTrue(ok)
        self.assertEqual(clicks, [(280, 1000)])
        self.assertFalse(any(p.get("expected") == "おでかけ" for _, p in calls))
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until, 0.0)

    def test_day3_go_out_falls_back_to_ocr_with_y_minus_60(self):
        ok, clicks, calls = self._run_day3_go_out(tpl_box=None, ocr_box=[220, 1050, 120, 30])
        self.assertTrue(ok)
        # OCR 中心 (280, 1065) 上偏 60px -> (280, 1005)
        self.assertEqual(clicks, [(280, 1005)])
        ocr_calls = [p for _, p in calls if p.get("expected") == "おでかけ"]
        self.assertEqual(len(ocr_calls), 1)
        self.assertEqual(ocr_calls[0]["roi"], [160, 1020, 240, 90])
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until, 0.0)

    def test_day3_go_out_falls_back_to_rest_when_both_miss(self):
        ok, clicks, _calls = self._run_day3_go_out(tpl_box=None, ocr_box=None)
        self.assertTrue(ok)
        self.assertEqual(clicks, [SCHEDULE.ProduceHIF__ProduceHIFRestAuto.REST_POS[4]])
        self.assertGreater(SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until, 0.0)


class ChooseStrengthenCandidateTest(unittest.TestCase):
    def test_filters_upgraded_and_trouble_candidates_and_handles_empty(self):
        self.assertIsNone(card_fallback.choose_strengthen_candidate([]))
        self.assertIsNone(card_fallback.choose_strengthen_candidate(None))

        ineligible = [
            "脚光+",
            "静かな意志＋",
            "国民的アイドル+ -3",
            {"index": 3, "name": "精神統一", "upgraded": True},
            {"index": 4, "name": "愛嬌", "disabled": True},
            "眠気",
            "眠気（トラブル）",
            {"index": 7, "name": "カスタム障害", "type": "trouble"},
            {"index": 8, "name": "イベント障害", "sourceType": "trouble"},
            "   ",
            12345,
        ]
        self.assertIsNone(card_fallback.choose_strengthen_candidate(ineligible, profession="集中"))

    def test_ranks_priority_preferred_hold_custom_rarity_non_basic_basic(self):
        meta = {
            "カードA": {"name": "カードA", "rarity": "R", "plan": "sense", "sourceType": "produce"},
            "カードB": {"name": "カードB", "rarity": "R", "plan": "sense", "sourceType": "produce"},
            "カードC": {"name": "カードC", "rarity": "R", "plan": "sense", "sourceType": "produce"},
            "カードD": {"name": "カードD", "rarity": "R", "plan": "sense", "sourceType": "produce"},
            "カードLR": {"name": "カードLR", "rarity": "LR", "plan": "sense", "sourceType": "produce"},
            "カードSSR": {"name": "カードSSR", "rarity": "SSR", "plan": "sense", "sourceType": "produce"},
            "カードSR": {"name": "カードSR", "rarity": "SR", "plan": "sense", "sourceType": "produce"},
            "カードR": {"name": "カードR", "rarity": "R", "plan": "sense", "sourceType": "produce"},
            "表現の基本": {"name": "表現の基本", "rarity": "N", "plan": "free", "sourceType": "default"},
        }
        all_names = [
            "表現の基本",
            "未収録オリジナルカード",
            "カードR",
            "カードSR",
            "カードSSR",
            "カードLR",
            "カードD",
            "カードC",
            "カードB",
            "カードA",
        ]
        # 逐层剔除最高优，验证完整顺序：高优出牌 > 优先获取 > 保留 > 待定制 > 稀有度(LR>SSR>SR>R) > 非基本 > 基本
        expected_order = [
            ("カードA", "priority_card"),
            ("カードB", "preferred_card"),
            ("カードC", "hold_card"),
            ("カードD", "custom_card"),
            ("カードLR", "catalog_LR"),
            ("カードSSR", "catalog_SSR"),
            ("カードSR", "catalog_SR"),
            ("カードR", "catalog_R"),
            ("未収録オリジナルカード", "non_basic_card"),
            ("表現の基本", "basic_card"),
        ]
        remaining = list(all_names)
        for expected_name, expected_reason in expected_order:
            pick = card_fallback.choose_strengthen_candidate(
                remaining,
                priority_card_names=["カードA+"],
                preferred_card_names=["カードB+"],
                hold_card_names=["カードC+"],
                custom_card_names=["カードD+"],
                profession="集中",
                metadata=meta,
            )
            self.assertIsNotNone(pick)
            self.assertEqual(pick["base_name"], expected_name)
            self.assertEqual(pick["reason"], expected_reason)
            remaining.remove(expected_name)

        # 兼容真实 StrategyCatalog
        cat = strategy_v2.load_catalog()
        real_pick = card_fallback.choose_strengthen_candidate(
            ["眠気", "脚光+", "表現の基本", "愛嬌", "国民的アイドル"],
            profession="集中",
            catalog=cat,
        )
        self.assertEqual(real_pick["base_name"], "国民的アイドル")

    def test_index_none_falls_back_to_order_idx_and_preserves_extra_fields(self):
        candidates = [
            {"index": 0, "name": "脚光+", "location": (0, (140, 757))},
            {"index": None, "name": "静かな意志", "location": (0, (287, 757)), "customized": True, "tag": "slot1"},
            {"index": 9, "name": "表現の基本", "location": (0, (434, 757))},
        ]
        pick = card_fallback.choose_strengthen_candidate(
            candidates,
            priority_card_names=["静かな意志+"],
            profession="集中",
        )
        self.assertIsNotNone(pick)
        self.assertEqual(pick["index"], 1)
        self.assertEqual(pick["location"], (0, (287, 757)))
        self.assertEqual(pick["tag"], "slot1")
        self.assertTrue(pick["customized"])


class ProduceHIFCardGetAutoTest(unittest.TestCase):
    def _build_card_get_env(
        self,
        slot_names: list[str],
        *,
        recommend_slot: int | None = None,
        recommend_via_ocr: bool = False,
        confirm_via_ocr: bool = False,
        consecutive_refresh: bool = False,
        extra_confirm_ocr: list[tuple[str, list[int], float]] | None = None,
    ):
        slots = MID.ProduceHIFCardGetAuto.CARD_SLOTS
        state = {"selected": None, "confirmed": False, "frame_idx": 0}
        base_frame = _make_base_frame(100)
        refreshed_frame = _make_base_frame(100)
        refreshed_frame[800:980, 80:640] = 220
        clicks = []

        def screencap():
            state["frame_idx"] += 1
            if state["confirmed"] and consecutive_refresh:
                return refreshed_frame
            return base_frame

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            rec_type = param.get("recognition")
            roi = param.get("roi")
            if rec_type == "TemplateMatch":
                tpl = param.get("template")
                if tpl == MID.RECOMMEND_BADGE_TEMPLATE and recommend_slot is not None and not recommend_via_ocr:
                    sx = slots[recommend_slot][0]
                    return NS(hit=True, filtered_results=[NS(box=[sx - 50, 960, 100, 32], score=0.92)])
                if tpl == MID.ProduceHIFCardGetAuto.CONFIRM_TEMPLATE and not confirm_via_ocr and state["selected"] is not None:
                    return NS(hit=True, filtered_results=[NS(box=[280, 1060, 152, 62], score=0.94)])
                return NS(hit=False, filtered_results=[])

            entries = []
            if not state["confirmed"] or consecutive_refresh:
                entries.append(("受け取るスキルカードを選んでください", [110, 560, 500, 42], 0.96))
            if state["selected"] is not None and not state["confirmed"]:
                entries.append((slot_names[state["selected"]], [140, 498, 280, 34], 0.97))
            if recommend_slot is not None and recommend_via_ocr:
                sx = slots[recommend_slot][0]
                entries.append(("おすすめ", [sx - 40, 965, 80, 28], 0.95))
            if confirm_via_ocr and state["selected"] is not None and not state["confirmed"]:
                entries.append(("受け取る", [295, 1072, 130, 42], 0.96))
            if extra_confirm_ocr:
                entries.extend(extra_confirm_ocr)
            return _ocr_match_entries(entries, roi, param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            for idx, (sx, sy) in enumerate(slots):
                if abs(x - sx) <= 25 and abs(y - sy) <= 25:
                    state["selected"] = idx
                    break
            else:
                if y >= 1040 and 240 <= x <= 480:
                    state["confirmed"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=screencap, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = on_click
        return ctx, clicks, state

    def test_prefers_configured_acquisition_card_and_early_exits_rank0(self):
        ctx, clicks, state = self._build_card_get_env(["表現の基本", "静かな意志+", "国民的アイドル"])
        view = _strategy_view(preferred=["静かな意志+", "国民的アイドル+"], priority=[])
        action = MID.ProduceHIFCardGetAuto()
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardGetFlag")))
        self.assertTrue(state["confirmed"])
        self.assertEqual(state["selected"], 1)
        # 命中第 1 顺位优先卡后提前结束扫描，不点第 3 槽，直接点击 cards_get.png 中心 (356, 1091)
        self.assertEqual(clicks, [(220, 885), (360, 885), (356, 1091)])

    def test_uses_recommended_badge_and_ocr_confirm_when_no_preferred_card(self):
        ctx, clicks, state = self._build_card_get_env(
            ["表現の基本", "愛嬌", "軽い足取り"],
            recommend_slot=1,
            recommend_via_ocr=True,
            confirm_via_ocr=True,
        )
        view = _strategy_view(preferred=[], priority=[])
        action = MID.ProduceHIFCardGetAuto()
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardGetFlag")))
        self.assertTrue(state["confirmed"])
        self.assertEqual(state["selected"], 1)
        # 扫 3 槽 -> 重选第 2 槽 (360, 885) -> OCR 受け取る (360, 1093)
        self.assertEqual(clicks, [(220, 885), (360, 885), (500, 885), (360, 885), (360, 1093)])

    def test_support_delete_then_r_card_get_uses_fallback_and_ignores_cancel_revert(self):
        # 模拟「真夏に咲く太陽 / 好き放題アレンジ♪」删卡后 3 选 1 领 R 卡（优先出牌/卡库兜底）
        ctx, clicks, state = self._build_card_get_env(
            ["表現の基本", "軽い足取り", "ファンサ"],
            recommend_slot=None,
            confirm_via_ocr=True,
            extra_confirm_ocr=[
                ("キャンセル", [80, 1072, 130, 40], 0.98),
                ("戻す", [90, 1130, 90, 40], 0.98),
            ],
        )
        view = _strategy_view(preferred=[], priority=["ファンサ+"])
        action = MID.ProduceHIFCardGetAuto()
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardGetFlag")))
        self.assertTrue(state["confirmed"])
        self.assertEqual(state["selected"], 2)
        # 第 3 槽为最后点击槽位，无需重复点卡，直接点 OCR 受け取る 且绝不误点キャンセル/戻す
        self.assertEqual(clicks, [(220, 885), (360, 885), (500, 885), (360, 1093)])

    def test_go_out_consecutive_card_get_detects_refreshed_cards(self):
        # 模拟「おでかけ」连续领卡：prompt 仍在，候选区均值差 >= 12.0 且连续 2 帧稳定后返回 True 交回下一轮
        ctx, clicks, state = self._build_card_get_env(
            ["軽い足取り", "愛嬌", "準備運動"],
            consecutive_refresh=True,
        )
        view = _strategy_view(preferred=["愛嬌+"], priority=[])
        action = MID.ProduceHIFCardGetAuto()
        with _virtual_clock() as clock, patch.object(COMMON, "_safe_profession_view", return_value=view):
            t0 = clock[0]
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardGetFlag")))
            # 快速检测到新一轮候选刷新并完成 2 帧稳态确认（4.25s << 10s 超时退出）
            self.assertLess(clock[0] - t0, 4.5)
        self.assertTrue(state["confirmed"])
        self.assertEqual(clicks[-1], (356, 1091))

    def test_prompt_visible_excludes_drink_typo_item_and_supply_header(self):
        action = MID.ProduceHIFCardGetAuto()
        frame = _make_base_frame()

        def check_entries(entries):
            ctx = NS(
                tasker=NS(stopping=False),
                run_recognition=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                    entries,
                    pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                    pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
                ),
            )
            return action._is_prompt_visible(ctx, frame)

        self.assertTrue(check_entries([("受け取るスキルカードを選んでください", [110, 560, 500, 42], 0.96)]))
        self.assertFalse(check_entries([("受け取るPドリンクを選んでください", [110, 560, 500, 42], 0.96)]))
        self.assertFalse(check_entries([("受け取るPドリングを選んでください", [110, 560, 500, 42], 0.96)]))
        self.assertFalse(check_entries([("受け取るPアイテムを選んでください", [110, 560, 500, 42], 0.96)]))
        self.assertFalse(
            check_entries([
                ("差し入れ", [20, 30, 120, 40], 0.97),
                ("受け取るスキルカードを選んでください", [110, 560, 500, 42], 0.96),
            ])
        )


class ProduceHIFCardStrengthenAutoTest(unittest.TestCase):
    def _build_grid_frame(self, cell_specs: dict[tuple[int, int], str], *, dimmed_cells: set[tuple[int, int]] | None = None):
        frame = _make_base_frame(40)
        for pos in cell_specs:
            _paint_card_cell(frame, pos, dimmed=(pos in (dimmed_cells or set())))
        return frame

    def test_single_pick_strengthen_skips_upgraded_avoids_deselect_and_closes_without_popup(self):
        # 末格就是目标卡，测试单选 1 张、拆分 + 号识别跳过已强化卡、不重复点击反选、免弹窗直关收口
        cells = {
            (140, 757): ("脚光", True),   # 拆框 + 号已强化卡，必须跳过
            (287, 757): ("表現の基本", False),
            (434, 757): ("静かな意志", False),
        }
        frame = self._build_grid_frame({k: v[0] for k, v in cells.items()})
        btn_box = _paste_png_bgr(frame, "resource/base/image/produce/strengthen.png", 246, 1110, grayscale=False)
        btn_center = (btn_box[0] + btn_box[2] // 2, btn_box[1] + btn_box[3] // 2)

        state = {"selected": None, "submitted": False}
        clicks = []

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            rec_type = param.get("recognition")
            roi = param.get("roi")
            if rec_type == "TemplateMatch":
                tpl = param.get("template")
                if tpl == MID.ProduceHIFCardStrengthenAuto.HEADER_ICON_TEMPLATE and not state["submitted"]:
                    return NS(hit=True, filtered_results=[NS(box=[10, 30, 130, 52], score=0.95)])
                if tpl == MID.ProduceHIFCardStrengthenAuto.STRENGTHEN_BTN_TEMPLATE and state["selected"] is not None and not state["submitted"]:
                    return NS(hit=True, filtered_results=[NS(box=list(btn_box), score=0.95)])
                return NS(hit=False, filtered_results=[])

            entries = []
            if not state["submitted"]:
                entries.append(("強化", [20, 35, 80, 40], 0.96))
                if state["selected"] is not None:
                    name, split_plus = cells[state["selected"]]
                    entries.append((name, [200, 108, 180, 36], 0.97))
                    if split_plus:
                        entries.append(("+", [388, 110, 22, 34], 0.95))
            return _ocr_match_entries(entries, roi, param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            if (x, y) in cells:
                state["selected"] = (x, y)
            elif abs(x - btn_center[0]) <= 20 and abs(y - btn_center[1]) <= 20:
                state["submitted"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks, swipe_ok=False)
        ctx.tasker.controller.post_click = on_click
        view = _strategy_view(priority=["静かな意志+"])
        action = MID.ProduceHIFCardStrengthenAuto()
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardStrengthenFlag")))
        self.assertTrue(state["submitted"])
        # 扫描 3 格后末格即为「静かな意志」且强化钮已激活 -> 绝不重复点 (434, 757) 导致反选，直接点强化钮
        self.assertEqual(clicks, [(140, 757), (287, 757), (434, 757), btn_center])

    def test_multi_pick_delayed_probe_after_plus_card_and_restores_toggle_scan(self):
        # 模拟「つやつやでふさふさ」0~2 多选（1 击即勾选），首格为 + 卡延迟探测，扫描自动还原后选中前 2 优卡
        cells = {
            (140, 757): "国民的アイドル+",  # 首格已强化，不得提前封死 1 击探测
            (287, 757): "表現の基本",
            (434, 757): "静かな意志",
            (581, 757): "精神統一",
        }
        frame = self._build_grid_frame(cells)
        btn_box = _paste_png_bgr(frame, "resource/base/image/produce/strengthen.png", 246, 1110, grayscale=False)
        btn_center = (btn_box[0] + btn_box[2] // 2, btn_box[1] + btn_box[3] // 2)

        state = {"preview": None, "toggled": set(), "submitted": False}
        submitted_snapshot = []
        clicks = []

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            rec_type = param.get("recognition")
            roi = param.get("roi")
            if rec_type == "TemplateMatch":
                tpl = param.get("template")
                if tpl == MID.ProduceHIFCardStrengthenAuto.HEADER_ICON_TEMPLATE and not state["submitted"]:
                    return NS(hit=True, filtered_results=[NS(box=[10, 30, 130, 52], score=0.95)])
                # 0~2 事件即使 0/2 按钮也常亮激活
                if tpl == MID.ProduceHIFCardStrengthenAuto.STRENGTHEN_BTN_TEMPLATE and not state["submitted"]:
                    return NS(hit=True, filtered_results=[NS(box=list(btn_box), score=0.95)])
                return NS(hit=False, filtered_results=[])

            entries = []
            if not state["submitted"]:
                entries.append(("強化", [20, 35, 80, 40], 0.96))
                entries.append((f"2枚まで選択 {len(state['toggled'])}/2", [180, 1035, 320, 38], 0.97))
                if state["preview"] is not None:
                    entries.append((cells[state["preview"]], [200, 108, 240, 36], 0.97))
            return _ocr_match_entries(entries, roi, param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            if (x, y) in cells:
                state["preview"] = (x, y)
                if not cells[(x, y)].endswith("+"):
                    if (x, y) in state["toggled"]:
                        state["toggled"].remove((x, y))
                    else:
                        state["toggled"].add((x, y))
            elif abs(x - btn_center[0]) <= 20 and abs(y - btn_center[1]) <= 20:
                submitted_snapshot.append(set(state["toggled"]))
                state["submitted"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks, swipe_ok=False)
        ctx.tasker.controller.post_click = on_click
        view = _strategy_view(priority=["静かな意志+", "精神統一+"])
        action = MID.ProduceHIFCardStrengthenAuto()
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardStrengthenFlag")))
        self.assertTrue(state["submitted"])
        # 最终强化提交时精准勾选 2 张高优未强化卡，无低优「表現の基本」占位
        self.assertEqual(submitted_snapshot, [{(434, 757), (581, 757)}])

    def test_multi_pick_two_tap_with_active_zero_of_two_button_verifies_count_increment(self):
        # 模拟 0/2 主按钮已激活但需 2 击才勾选的多选页：必须核验计数递增 (0->1->2)，绝不 0/2 空强
        cells = {
            (140, 757): "静かな意志",
            (287, 757): "精神統一",
            (434, 757): "表現の基本",
        }
        frame = self._build_grid_frame(cells)
        btn_box = _paste_png_bgr(frame, "resource/base/image/produce/strengthen.png", 246, 1110, grayscale=False)
        btn_center = (btn_box[0] + btn_box[2] // 2, btn_box[1] + btn_box[3] // 2)

        state = {"preview": None, "selected": set(), "submitted": False}
        submitted_snapshot = []
        clicks = []

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            rec_type = param.get("recognition")
            roi = param.get("roi")
            if rec_type == "TemplateMatch":
                tpl = param.get("template")
                if tpl == MID.ProduceHIFCardStrengthenAuto.HEADER_ICON_TEMPLATE and not state["submitted"]:
                    return NS(hit=True, filtered_results=[NS(box=[10, 30, 130, 52], score=0.95)])
                if tpl == MID.ProduceHIFCardStrengthenAuto.STRENGTHEN_BTN_TEMPLATE and not state["submitted"]:
                    return NS(hit=True, filtered_results=[NS(box=list(btn_box), score=0.95)])
                return NS(hit=False, filtered_results=[])

            entries = []
            if not state["submitted"]:
                entries.append(("強化", [20, 35, 80, 40], 0.96))
                entries.append((f"最大2枚 {len(state['selected'])}/2", [180, 1035, 320, 38], 0.97))
                if state["preview"] is not None:
                    entries.append((cells[state["preview"]], [200, 108, 240, 36], 0.97))
            return _ocr_match_entries(entries, roi, param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            if (x, y) in cells:
                # 首次点击仅预览，连点同一格第 2 次才勾选
                if state["preview"] == (x, y):
                    state["selected"].add((x, y))
                else:
                    state["preview"] = (x, y)
            elif abs(x - btn_center[0]) <= 20 and abs(y - btn_center[1]) <= 20:
                submitted_snapshot.append(set(state["selected"]))
                state["submitted"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks, swipe_ok=False)
        ctx.tasker.controller.post_click = on_click
        view = _strategy_view(priority=["静かな意志+", "精神統一+"])
        action = MID.ProduceHIFCardStrengthenAuto()
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardStrengthenFlag")))
        self.assertTrue(state["submitted"])
        self.assertEqual(submitted_snapshot, [{(140, 757), (287, 757)}])

    def test_desaturated_gray_strengthen_button_rejected_while_colored_accepted(self):
        action = MID.ProduceHIFCardStrengthenAuto()

        # 1) 去饱和置灰真实 produce/strengthen.png -> _is_button_active 为 False，即使模板命中也必须拒判激活
        gray_frame = _make_base_frame(120)
        gray_box = _paste_png_bgr(gray_frame, "resource/base/image/produce/strengthen.png", 246, 1110, grayscale=True)
        self.assertIs(MID._is_button_active(gray_frame, gray_box), False)

        ctx_gray = _make_context(
            screencap_fn=lambda: gray_frame,
            run_rec_fn=lambda node, _img, pipeline_override=None: (
                NS(hit=True, filtered_results=[NS(box=list(gray_box), score=0.74)])
                if pipeline_override[node]["recognition"] == "TemplateMatch"
                else NS(hit=False, filtered_results=[])
            ),
            clicks=[],
        )
        self.assertIsNone(action._find_active_strengthen_button(ctx_gray, gray_frame))

        # 2) 原彩色激活态 produce/strengthen.png -> _is_button_active 为 True，正常返回中心坐标
        color_frame = _make_base_frame(120)
        color_box = _paste_png_bgr(color_frame, "resource/base/image/produce/strengthen.png", 246, 1110, grayscale=False)
        self.assertIs(MID._is_button_active(color_frame, color_box), True)

        ctx_color = _make_context(
            screencap_fn=lambda: color_frame,
            run_rec_fn=lambda node, _img, pipeline_override=None: (
                NS(hit=True, filtered_results=[NS(box=list(color_box), score=0.95)])
                if pipeline_override[node]["recognition"] == "TemplateMatch"
                else NS(hit=False, filtered_results=[])
            ),
            clicks=[],
        )
        expected_center = (color_box[0] + color_box[2] // 2, color_box[1] + color_box[3] // 2)
        self.assertEqual(action._find_active_strengthen_button(ctx_color, color_frame), expected_center)

        # 3) 均匀纯色测试桩帧返回 None（不误杀纯色单测桩）
        self.assertIsNone(MID._is_button_active(_make_base_frame(200), color_box))

    def test_confirm_popup_guards_against_main_page_false_trigger_and_waits_for_real_close(self):
        action = MID.ProduceHIFCardStrengthenAuto()
        main_frame = _make_base_frame(120)
        main_btn_box = _paste_png_bgr(main_frame, "resource/base/image/produce/strengthen.png", 246, 1110, grayscale=False)

        # 1) 主选卡页原「強化」按钮仍激活时，OCR 回退必须返回 None，防把主选卡页当二次确认弹窗误触
        def run_main_page(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                if param["template"] == action.STRENGTHEN_BTN_TEMPLATE:
                    return NS(hit=True, filtered_results=[NS(box=list(main_btn_box), score=0.92)])
                return NS(hit=False, filtered_results=[])
            entries = [
                ("強化確認", [180, 520, 320, 44], 0.96),
                ("強化", [420, 1120, 120, 46], 0.96),
            ]
            return _ocr_match_entries(entries, param["roi"], param["expected"])

        ctx_main = _make_context(screencap_fn=lambda: main_frame, run_rec_fn=run_main_page, clicks=[])
        self.assertIsNone(action._find_confirm_popup_button(ctx_main, main_frame))

        # 1b) 主选卡页强化钮已消失 + 弹窗明确标题「強化確認」与右侧「決定」-> OCR 回退正常定位
        def run_ocr_popup(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                return NS(hit=False, filtered_results=[])
            entries = [
                ("強化確認", [180, 520, 320, 44], 0.96),
                ("決定", [440, 1120, 120, 46], 0.96),
            ]
            return _ocr_match_entries(entries, param["roi"], param["expected"])

        ctx_ocr_popup = _make_context(screencap_fn=lambda: _make_base_frame(120), run_rec_fn=run_ocr_popup, clicks=[])
        self.assertEqual(action._find_confirm_popup_button(ctx_ocr_popup, _make_base_frame(120)), (500, 1143))

        # 2) 真实二次确认弹窗：首帧弹窗可见 -> 点确认 -> 弹窗再停留 1 帧(清零 closed_count) -> 完全消失 2 帧后返回 True
        popup_frame = _make_base_frame(120)
        popup_btn_box = _paste_png_bgr(
            popup_frame, "resource/base/image/produce/strengthen_paid_confirm.png", 380, 1110, grayscale=False
        )
        popup_center = (popup_btn_box[0] + popup_btn_box[2] // 2, popup_btn_box[1] + popup_btn_box[3] // 2)
        phases = ["popup", "popup_lingering", "closed", "closed"]
        phase_idx = [0]
        clicks = []

        def screencap_seq():
            idx = min(phase_idx[0], len(phases) - 1)
            phase_idx[0] += 1
            return (phases[idx], popup_frame)

        def run_popup(node, img_pair, pipeline_override=None):
            phase, real_img = img_pair
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                if param["template"] == action.CONFIRM_POPUP_TEMPLATE and phase in ("popup", "popup_lingering"):
                    return NS(hit=True, filtered_results=[NS(box=list(popup_btn_box), score=0.95)])
                return NS(hit=False, filtered_results=[])
            return NS(hit=False, filtered_results=[])

        ctx_popup = _make_context(screencap_fn=screencap_seq, run_rec_fn=run_popup, clicks=clicks)
        with _virtual_clock(), patch.object(MID, "_is_button_active", return_value=True):
            self.assertTrue(action._confirm_and_wait_closed(ctx_popup, (360, 1138)))
        # 仅点击主强化钮 1 次 + 二次确认弹窗 1 次，且等弹窗与页面真正关闭
        self.assertEqual(clicks, [(360, 1138), popup_center])
        self.assertEqual(phase_idx[0], 4)

    def test_no_candidates_avoids_revert_and_result_overlay_respects_revert(self):
        action = MID.ProduceHIFCardStrengthenAuto()
        frame = _make_base_frame(40)
        clicks = []

        # 1) 无可强化卡且仅有「戻す」（无安全キャンセル、无激活强化钮）-> 拒绝误点戻す返回 False
        revert_only = [("戻す", [120, 1120, 90, 40], 0.98)]
        ctx_revert = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda node, _img, pipeline_override=None: (
                NS(hit=False, filtered_results=[])
                if pipeline_override[node]["recognition"] == "TemplateMatch"
                else _ocr_match_entries(
                    revert_only,
                    pipeline_override[node]["roi"],
                    pipeline_override[node].get("expected"),
                )
            ),
            clicks=clicks,
        )
        with _virtual_clock():
            self.assertFalse(action._safe_cancel_without_revert(ctx_revert, frame))
        self.assertEqual(clicks, [])

        # 2) 结果浮层「強化しました」：含戻す时不点安全空白区，无戻す时点 (120, 320)
        overlay_with_revert = [
            ("静かな意志を強化しました", [140, 960, 420, 46], 0.97),
            ("戻す", [120, 1120, 90, 40], 0.98),
        ]
        clicks.clear()
        ctx_ov_rev = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda node, _img, pipeline_override=None: (
                NS(hit=False, filtered_results=[])
                if pipeline_override[node]["recognition"] == "TemplateMatch"
                else _ocr_match_entries(
                    overlay_with_revert,
                    pipeline_override[node]["roi"],
                    pipeline_override[node].get("expected"),
                )
            ),
            clicks=clicks,
        )
        with _virtual_clock():
            self.assertTrue(action._confirm_and_wait_closed(ctx_ov_rev, (360, 1138)))
        self.assertEqual(clicks, [(360, 1138)])

        overlay_clean = [("静かな意志を強化しました", [140, 960, 420, 46], 0.97)]
        clicks.clear()
        ctx_ov_clean = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda node, _img, pipeline_override=None: (
                NS(hit=False, filtered_results=[])
                if pipeline_override[node]["recognition"] == "TemplateMatch"
                else _ocr_match_entries(
                    overlay_clean,
                    pipeline_override[node]["roi"],
                    pipeline_override[node].get("expected"),
                )
            ),
            clicks=clicks,
        )
        with _virtual_clock():
            self.assertTrue(action._confirm_and_wait_closed(ctx_ov_clean, (360, 1138)))
        self.assertEqual(clicks, [(360, 1138), (120, 320)])


class ProduceHIFGenericOptionsAutoTest(unittest.TestCase):
    ROW_BOXES = (
        (53, 660, 614, 80),
        (53, 760, 614, 80),
        (53, 860, 614, 80),
    )

    def test_day3_go_out_prefers_selectable_opt1_50p(self):
        frame = _make_base_frame(80)
        for box in self.ROW_BOXES:
            _paint_option_row(frame, box, dimmed=False)

        clicks = []
        state = {"taps": 0}
        row_texts = [
            ("50P消費 スキルカード強化", [110, 680, 380, 36], 0.97),
            ("スキルカード獲得 眠気追加", [110, 780, 380, 36], 0.97),
            ("体力回復", [110, 880, 220, 36], 0.97),
        ]

        def run_rec(node, _img, pipeline_override=None):
            if node == MID._STAMINA_FULL_NODE:
                return NS(hit=False)
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                if state["taps"] < 2 and param["template"] == "produce/choose_null.png":
                    return NS(hit=True, filtered_results=[NS(box=list(b), score=0.95) for b in self.ROW_BOXES])
                return NS(hit=False, filtered_results=[])
            entries = row_texts if state["taps"] < 2 else []
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            state["taps"] += 1
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = on_click
        with _virtual_clock():
            self.assertTrue(MID.ProduceHIFGenericOptionsAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag")))
        self.assertEqual(clicks, [(360, 700), (360, 700)])

    def test_dimmed_opt1_and_trouble_opt2_selects_opt3(self):
        frame = _make_base_frame(80)
        _paint_option_row(frame, self.ROW_BOXES[0], dimmed=True)
        _paint_option_row(frame, self.ROW_BOXES[1], dimmed=False)
        _paint_option_row(frame, self.ROW_BOXES[2], dimmed=False)

        clicks = []
        state = {"taps": 0}
        row_texts = [
            ("50P消費 スキルカード強化", [110, 680, 380, 36], 0.97),
            ("スキルカード獲得 眠気", [110, 780, 340, 36], 0.97),
            ("トラブル追加", [470, 748, 160, 26], 0.96),
            ("体力+10", [110, 880, 180, 36], 0.97),
        ]

        def run_rec(node, _img, pipeline_override=None):
            if node == MID._STAMINA_FULL_NODE:
                return NS(hit=False)
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                if state["taps"] < 2 and param["template"] == "produce/choose_null.png":
                    return NS(hit=True, filtered_results=[NS(box=list(b), score=0.95) for b in self.ROW_BOXES])
                return NS(hit=False, filtered_results=[])
            entries = row_texts if state["taps"] < 2 else []
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            state["taps"] += 1
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = on_click
        with _virtual_clock():
            self.assertTrue(MID.ProduceHIFGenericOptionsAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag")))
        # Opt#1 灰态 + Opt#2 含眠気/トラブル追加 -> 选 Opt#3 (360, 900)
        self.assertEqual(clicks, [(360, 900), (360, 900)])

        # 补充：亮底帧但 Opt#1 文案含「Pポイント不足」+ Opt#2 含「眠気」同样选 Opt#3
        bright_frame = _make_base_frame(80)
        for box in self.ROW_BOXES:
            _paint_option_row(bright_frame, box, dimmed=False)
        rows = [{"kind": "null", "box": b} for b in self.ROW_BOXES]
        shortage_texts = [
            ("50P消費 Pポイント不足", [110, 680, 380, 36], 0.97),
            ("スキルカード獲得 眠気", [110, 780, 340, 36], 0.97),
            ("体力回復", [110, 880, 180, 36], 0.97),
        ]
        ctx_short = _make_context(
            screencap_fn=lambda: bright_frame,
            run_rec_fn=lambda node, _img, pipeline_override=None: _ocr_match_entries(
                shortage_texts, pipeline_override[node]["roi"], pipeline_override[node].get("expected")
            ),
            clicks=[],
        )
        annotated, checked = MID.ProduceHIFGenericOptionsAuto()._annotate_rows(ctx_short, bright_frame, rows)
        self.assertTrue(annotated[0]["dimmed"])
        self.assertTrue(annotated[1]["negative"])
        self.assertEqual(MID.ProduceHIFGenericOptionsAuto._pick_row_index(annotated, visual_checked=checked), 2)

    def test_single_template_row_turning_orange_keeps_ocr_anchor_for_second_click(self):
        # 首击后白底模板变橙失效，但 ocr_anchor 仍在页面上 -> 不得早退，必须补完第 2 击并等待锚点消失
        frame = _make_base_frame(80)
        _paint_option_row(frame, self.ROW_BOXES[0], dimmed=False)
        _paint_option_row(frame, self.ROW_BOXES[2], dimmed=False)

        clicks = []
        state = {"taps": 0}
        ocr_entries = [
            ("50P消費 スキルカード強化", [110, 680, 380, 36], 0.97),
            ("体力回復", [110, 880, 200, 36], 0.97),
        ]

        def run_rec(node, _img, pipeline_override=None):
            if node == MID._STAMINA_FULL_NODE:
                return NS(hit=False)
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                # 仅点击前命中 1 行白底模板，首击变橙后模板立即消失
                if state["taps"] == 0 and param["template"] == "produce/choose_null.png":
                    return NS(hit=True, filtered_results=[NS(box=list(self.ROW_BOXES[0]), score=0.95)])
                return NS(hit=False, filtered_results=[])
            entries = ocr_entries if state["taps"] < 2 else []
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click(x, y):
            clicks.append((x, y))
            state["taps"] += 1
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = on_click
        with _virtual_clock():
            self.assertTrue(MID.ProduceHIFGenericOptionsAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag")))
        self.assertEqual(clicks, [(360, 700), (360, 700)])

    def test_handles_stamina_full_popup_between_clicks_and_after_second_click(self):
        frame = _make_base_frame(80)
        for box in self.ROW_BOXES[:2]:
            _paint_option_row(frame, box, dimmed=False)

        # Case 1: 首击与第 2 击之间弹出「体力最大」弹窗（走 ProduceHIFStaminaFullPopup 节点命中）
        clicks = []
        state = {"stage": "options"}
        row_texts = [
            ("体力回復", [110, 680, 200, 36], 0.97),
            ("Pポイント獲得", [110, 780, 220, 36], 0.97),
        ]

        def run_rec_between(node, _img, pipeline_override=None):
            if node == MID._STAMINA_FULL_NODE:
                if state["stage"] == "popup":
                    return NS(hit=True, box=[420, 1120, 215, 47])
                return NS(hit=False)
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                if state["stage"] == "options" and param["template"] == "produce/choose_null.png":
                    return NS(hit=True, filtered_results=[NS(box=list(b), score=0.95) for b in self.ROW_BOXES[:2]])
                return NS(hit=False, filtered_results=[])
            entries = row_texts if state["stage"] == "options" else []
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click_between(x, y):
            clicks.append((x, y))
            if state["stage"] == "options":
                state["stage"] = "popup"
            elif state["stage"] == "popup" and y >= 1100:
                state["stage"] = "closed"
            return NS(wait=lambda: NS(succeeded=True))

        ctx1 = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec_between, clicks=clicks)
        ctx1.tasker.controller.post_click = on_click_between
        with _virtual_clock():
            self.assertTrue(MID.ProduceHIFGenericOptionsAuto().run(ctx1, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag")))
        self.assertEqual(clicks, [(360, 700), (527, 1143)])

        # Case 2: 第 2 击后弹出满体力弹窗，节点未命中时走 OCR「体力最大」+ produce/choose.png 回退确认
        clicks2 = []
        state2 = {"taps": 0, "popup_confirmed": False}

        def run_rec_after2(node, _img, pipeline_override=None):
            if node == MID._STAMINA_FULL_NODE:
                return NS(hit=False)
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                if state2["taps"] < 2 and param["template"] == "produce/choose_null.png":
                    return NS(hit=True, filtered_results=[NS(box=list(b), score=0.95) for b in self.ROW_BOXES[:2]])
                if state2["taps"] == 2 and not state2["popup_confirmed"] and param["template"] == "produce/choose.png":
                    return NS(hit=True, filtered_results=[NS(box=[400, 1120, 215, 47], score=0.94)])
                return NS(hit=False, filtered_results=[])
            entries = []
            if state2["taps"] < 2:
                entries.extend(row_texts)
            elif not state2["popup_confirmed"]:
                entries.append(("体力が最大のため回復しません", [80, 1020, 520, 44], 0.96))
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click_after2(x, y):
            clicks2.append((x, y))
            if y < 1000:
                state2["taps"] += 1
            elif y >= 1100:
                state2["popup_confirmed"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx2 = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec_after2, clicks=clicks2)
        ctx2.tasker.controller.post_click = on_click_after2
        with _virtual_clock():
            self.assertTrue(MID.ProduceHIFGenericOptionsAuto().run(ctx2, NS(node_name="ProduceHIF__ProduceHIFGenericOptionsFlag")))
        self.assertEqual(clicks2, [(360, 700), (360, 700), (507, 1143)])


class ProduceHIFSupportOKAndRevertSafeConfirmTest(unittest.TestCase):
    def test_is_outside_revert_zone_enforces_wide_left_half_exclusion(self):
        # 左半屏戻す (150, 1130, 80, 40) -> rcx=190 < 360 -> min_safe_x = max(360, 290) = 360
        revert_narrow = [(150, 1130, 80, 40)]
        self.assertFalse(MID._is_outside_revert_zone((330, 1130, 60, 40), revert_narrow))  # cx=360 拒绝
        self.assertTrue(MID._is_outside_revert_zone((332, 1130, 60, 40), revert_narrow))   # cx=362 放行

        # 较宽左半屏戻す (240, 1130, 80, 40) -> rcx=280 < 360 -> min_safe_x = max(360, 380) = 380
        revert_wide = [(240, 1130, 80, 40)]
        self.assertFalse(MID._is_outside_revert_zone((350, 1130, 60, 40), revert_wide))    # cx=380 拒绝
        self.assertTrue(MID._is_outside_revert_zone((352, 1130, 60, 40), revert_wide))     # cx=382 放行
        self.assertTrue(MID._is_outside_revert_zone((480, 1130, 120, 40), revert_wide))    # 右侧 OK 放行

    def test_support_ok_locates_real_ok_and_refuses_blind_fallback_with_revert(self):
        action = MID.ProduceHIFSupportOKAuto()
        frame = _make_base_frame()

        # 1) 无戻す且真实 OCR「OK」命中 -> 点 OK 中心
        clicks = []
        entries_ok = [("OK", [310, 1130, 100, 50], 0.98)]
        ctx_ok = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda node, _img, pipeline_override=None: (
                NS(hit=False, filtered_results=[])
                if pipeline_override[node]["recognition"] == "TemplateMatch"
                else _ocr_match_entries(entries_ok, pipeline_override[node]["roi"], pipeline_override[node].get("expected"))
            ),
            clicks=clicks,
        )
        with _virtual_clock():
            self.assertTrue(action.run(ctx_ok, NS(node_name="ProduceHIF__ProduceHIFSupportOKFlag")))
        self.assertEqual(clicks, [(360, 1155)])

        # 2) 存在左半屏戻す + 右侧真实 OK -> 仅点右侧 OK，且只扫 RIGHT_BUTTON_ROI
        clicks.clear()
        seen_rois = []
        entries_dual = [
            ("戻す", [140, 1130, 90, 40], 0.98),
            ("OK", [320, 1130, 80, 40], 0.99),   # cx=360 落在宽禁区内必须拒绝
            ("OK", [480, 1130, 100, 40], 0.96),  # cx=530 右侧安全区
        ]

        def run_dual(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                return NS(hit=False, filtered_results=[])
            seen_rois.append((param["roi"], param.get("expected")))
            return _ocr_match_entries(entries_dual, param["roi"], param.get("expected"))

        ctx_dual = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_dual, clicks=clicks)
        with _virtual_clock():
            self.assertTrue(action.run(ctx_dual, NS(node_name="ProduceHIF__ProduceHIFSupportOKFlag")))
        self.assertEqual(clicks, [(530, 1150)])
        self.assertIn((action.RIGHT_BUTTON_ROI, action.BUTTON_OCR_EXPECTED), seen_rois)

        # 3) 存在戻す且右侧无正向钮（含仅在禁区内假命中）-> 拒绝盲点回退，返回 False
        clicks.clear()
        entries_blocked = [
            ("戻す", [140, 1130, 90, 40], 0.98),
            ("OK", [320, 1130, 80, 40], 0.99),  # cx=360 宽禁区拒绝
        ]
        ctx_blocked = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda node, _img, pipeline_override=None: (
                NS(hit=False, filtered_results=[])
                if pipeline_override[node]["recognition"] == "TemplateMatch"
                else _ocr_match_entries(entries_blocked, pipeline_override[node]["roi"], pipeline_override[node].get("expected"))
            ),
            clicks=clicks,
        )
        with _virtual_clock():
            self.assertFalse(action.run(ctx_blocked, NS(node_name="ProduceHIF__ProduceHIFSupportOKFlag")))
        self.assertEqual(clicks, [])

        # 4) 无戻す且未识别实体按钮时，允许安全回退点击居中 (360, 1160)
        clicks.clear()
        ctx_fallback = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda _n, _i, pipeline_override=None: NS(hit=False, filtered_results=[]),
            clicks=clicks,
        )
        with _virtual_clock():
            self.assertTrue(action.run(ctx_fallback, NS(node_name="ProduceHIF__ProduceHIFSupportOKFlag")))
        self.assertEqual(clicks, [action.FALLBACK_POS])

    def test_revert_safe_confirm_clicks_right_positive_and_refuses_zone_or_missing(self):
        action = MID.ProduceHIFRevertSafeConfirmAuto()
        frame = _make_base_frame()

        # 1) 正常含戻す确认页：忽略禁区内假命中，点击右侧「OK」并等待戻す消失 2 帧后返回 True
        clicks = []
        state = {"confirmed": False}

        def run_ok_close(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                return NS(hit=False, filtered_results=[])
            entries = (
                [
                    ("戻す", [140, 1130, 90, 40], 0.98),
                    ("決定", [310, 1130, 90, 40], 0.99),  # cx=355 <= 360 拒绝
                    ("OK", [470, 1130, 110, 40], 0.97),   # cx=525 右侧安全区
                ]
                if not state["confirmed"]
                else []
            )
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def on_click_ok(x, y):
            clicks.append((x, y))
            if x >= 470:
                state["confirmed"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx_ok = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_ok_close, clicks=clicks)
        ctx_ok.tasker.controller.post_click = on_click_ok
        with _virtual_clock():
            self.assertTrue(action.run(ctx_ok, NS(node_name="ProduceHIF__ProduceHIFRevertConfirmFlag")))
        self.assertEqual(clicks, [(525, 1150)])

        # 2) 仅存在戻す且无右侧正向钮 -> 拒绝盲点返回 False
        clicks.clear()
        only_revert = [("戻す", [140, 1130, 90, 40], 0.98)]
        ctx_no_pos = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda node, _img, pipeline_override=None: (
                NS(hit=False, filtered_results=[])
                if pipeline_override[node]["recognition"] == "TemplateMatch"
                else _ocr_match_entries(only_revert, pipeline_override[node]["roi"], pipeline_override[node].get("expected"))
            ),
            clicks=clicks,
        )
        with _virtual_clock():
            self.assertFalse(action.run(ctx_no_pos, NS(node_name="ProduceHIF__ProduceHIFRevertConfirmFlag")))
        self.assertEqual(clicks, [])

        # 3) 仅宽禁区内有模板命中（cx=360）-> 拒绝点击返回 False
        clicks.clear()

        def run_tpl_in_zone(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                if param["template"] == "produce/ok.png":
                    return NS(hit=True, filtered_results=[NS(box=[320, 1130, 80, 40], score=0.95)])  # cx=360
                return NS(hit=False, filtered_results=[])
            return _ocr_match_entries(only_revert, param["roi"], param.get("expected"))

        ctx_zone = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_tpl_in_zone, clicks=clicks)
        with _virtual_clock():
            self.assertFalse(action.run(ctx_zone, NS(node_name="ProduceHIF__ProduceHIFRevertConfirmFlag")))
        self.assertEqual(clicks, [])

        # 4) OCR 未命中时走模板 hif/produce/decide.png 右侧定位并等待离页
        clicks.clear()
        state_tpl = {"confirmed": False}

        def run_tpl_right(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                if not state_tpl["confirmed"] and param["template"] == "hif/produce/decide.png":
                    return NS(hit=True, filtered_results=[NS(box=[460, 1125, 140, 50], score=0.93)])
                return NS(hit=False, filtered_results=[])
            return _ocr_match_entries([] if state_tpl["confirmed"] else only_revert, param["roi"], param.get("expected"))

        def on_click_tpl(x, y):
            clicks.append((x, y))
            if x >= 460:
                state_tpl["confirmed"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx_tpl = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_tpl_right, clicks=clicks)
        ctx_tpl.tasker.controller.post_click = on_click_tpl
        with _virtual_clock():
            self.assertTrue(action.run(ctx_tpl, NS(node_name="ProduceHIF__ProduceHIFRevertConfirmFlag")))
        self.assertEqual(clicks, [(530, 1150)])

    def test_produce_reexports_all_five_mid_event_actions(self):
        for cls_name in (
            "ProduceHIFCardGetAuto",
            "ProduceHIFCardStrengthenAuto",
            "ProduceHIFGenericOptionsAuto",
            "ProduceHIFSupportOKAuto",
            "ProduceHIFRevertSafeConfirmAuto",
        ):
            self.assertTrue(hasattr(PRODUCE, cls_name), f"produce.py 未导出 {cls_name}")
            self.assertTrue(hasattr(BEHAVIOR_PRODUCE, cls_name), f"test_hif_behavior PRODUCE 未导出 {cls_name}")


class MidEventsLogHygieneRegressionTest(unittest.TestCase):
    def test_outing_terms_unknown_points_and_stamina_popup_prefix(self):
        # 1) OutingOffer 收益文案全量统一用「卡」与「删基本卡」
        self.assertIn("强化已有卡", MID._parse_outing_offer(0, "-50", "スキルカードを強化", 0, (20, 40)).rewards)
        self.assertIn("删基本卡", MID._parse_outing_offer(1, "-50", "基本カードを削除", 0, (20, 40)).rewards)
        self.assertIn("获得已强化卡", MID._parse_outing_offer(2, "-50", "強化済みのスキルカードを獲得", 0, (20, 40)).rewards)
        self.assertIn("获得技能卡", MID._parse_outing_offer(3, "", "スキルカードを獲得", 0, (20, 40)).rewards)
        self.assertIn("替换技能卡", MID._parse_outing_offer(4, "", "カードにチェンジ", 0, (20, 40)).rewards)

        # 2) 外出顶部 P 点 OCR 失败（points=None）不误报「P点不足」
        infos, warns = [], []
        opt = MID.ProduceHIFGenericOptionsAuto()
        frame = np.full((1280, 720, 3), 80, dtype=np.uint8)
        rows = [{"kind": "null", "box": (53, 760, 614, 80), "orange": False}]
        ctx = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)))),
            run_recognition=lambda _node, _img, pipeline_override=None: (
                NS(hit=True, filtered_results=[NS(text="-50", box=[460, 745, 70, 30])])
                if pipeline_override and pipeline_override[MID.SCORE_NODE]["roi"] == opt.OUTING_BADGE_ROI
                else NS(hit=False)
            ),
        )
        with patch.object(MID.logger, "info", side_effect=infos.append), \
                patch.object(MID.logger, "warning", side_effect=warns.append):
            self.assertTrue(opt._run_outing_preview_flow(ctx, frame, rows, already_selected_idx=None))
        self.assertTrue(any("未能识别当前P点，保守跳过" in m for m in infos), infos)
        self.assertFalse(any("P点不足" in m for m in infos), infos)

        # 3) 外出流程内满体力弹窗日志使用 HIF外出 前缀
        popup_infos, clicks = [], []
        popup_ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: NS(wait=lambda: (clicks.append((x, y)), NS(succeeded=True))[1])),
            ),
            run_recognition=lambda node, _img, **_k: (
                NS(hit=True, box=[420, 1120, 160, 60]) if node == MID._STAMINA_FULL_NODE else NS(hit=False)
            ),
        )
        with patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(MID.logger, "info", side_effect=popup_infos.append):
            self.assertTrue(opt._handle_stamina_full_popup(popup_ctx, frame, log_label="HIF外出"))
        self.assertTrue(any(m.startswith("HIF外出:") for m in popup_infos), popup_infos)

    def test_strengthen_scroll_failure_and_second_pick_failure_logging(self):
        # 首卡滚回失败：发 ERROR 明确说明滚回失败并将安全停止，不误报「强化按钮未激活」
        act = MID.ProduceHIFCardStrengthenAuto()
        errors, infos, warns = [], [], []
        frame = np.full((1280, 720, 3), 80, dtype=np.uint8)
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                    post_click=lambda x, y: NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda _n: {"max_hit": 2},
            run_recognition=lambda *_a, **_k: NS(hit=False),
        )
        fake_candidates = [
            {"index": 0, "name": "存在感", "location": (200, (140, 757)), "customized": False},
        ]

        def run_scroll_fail():
            with patch.object(COMMON.time, "sleep", return_value=None), \
                    patch.object(MID.logger, "error", side_effect=errors.append), \
                    patch.object(MID.logger, "info", side_effect=infos.append), \
                    patch.object(MID.logger, "warning", side_effect=warns.append), \
                    patch.object(act, "_detect_max_picks", return_value=1), \
                    patch.object(act, "_detect_useless_boxes", return_value=[]), \
                    patch.object(COMMON, "_hif_empty_card_cell", return_value=True), \
                    patch.object(card_fallback, "choose_strengthen_candidate", return_value={**fake_candidates[0], "reason": "hold_card", "score": 10}), \
                    patch.object(act, "_ensure_visible", return_value=None):
                return act.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardStrengthenFlag"))

        self.assertFalse(run_scroll_fail())
        self.assertTrue(any("优先保留卡" in m for m in infos), infos)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("滚回可见区域", errors[0])
        self.assertIn("安全停止任务", errors[0])
        self.assertNotIn("强化按钮未激活", errors[0])

        # 多选第 2 张卡选中失败：先选卡后记日志，失败记 WARNING 不发 INFO「追加强化」
        errors.clear()
        infos.clear()
        warns.clear()
        act2 = MID.ProduceHIFCardStrengthenAuto()
        c1 = {"index": 0, "name": "存在感", "location": (0, (140, 757)), "customized": False, "reason": "priority_card", "score": 20}
        c2 = {"index": 1, "name": "深呼吸", "location": (200, (287, 757)), "customized": False, "reason": "hold_card", "score": 10}
        picks = iter([c1, c2])
        sel_results = iter([True, False])

        def fake_select(_ctx, _cand, *, is_additional_pick=False, prev_multi_count=None):
            ok = next(sel_results)
            act2._last_select_failure_reason = None if ok else "not_confirmed"
            return ok

        with patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(MID.logger, "error", side_effect=errors.append), \
                patch.object(MID.logger, "info", side_effect=infos.append), \
                patch.object(MID.logger, "warning", side_effect=warns.append), \
                patch.object(act2, "_detect_max_picks", return_value=2), \
                patch.object(act2, "_read_multi_selected_count", return_value=0), \
                patch.object(act2, "_detect_useless_boxes", return_value=[]), \
                patch.object(COMMON, "_hif_empty_card_cell", return_value=True), \
                patch.object(card_fallback, "choose_strengthen_candidate", side_effect=lambda *_a, **_k: next(picks)), \
                patch.object(act2, "_select_candidate_without_deselect", side_effect=fake_select), \
                patch.object(act2, "_find_active_strengthen_button", return_value=(360, 1140)), \
                patch.object(act2, "_confirm_and_wait_closed", return_value=True):
            self.assertTrue(act2.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardStrengthenFlag")))
        self.assertFalse(any("追加强化" in m for m in infos), infos)
        self.assertTrue(any("未能选中第2张强化目标" in m for m in warns), warns)

    def test_stopping_false_paths_emit_error_and_prefixes_and_revert_wording_fixed(self):
        frame = np.full((1280, 720, 3), 80, dtype=np.uint8)
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                    post_click=lambda x, y: NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False),
        )

        # 1) SupportOKAuto & RevertSafeConfirmAuto & CardOverlayDismissAuto LOG_LABEL 清理
        self.assertEqual(MID.ProduceHIFSupportOKAuto.LOG_LABEL, "HIF支援事件")
        self.assertEqual(MID.ProduceHIFRevertSafeConfirmAuto.LOG_LABEL, "HIF事件确认")
        self.assertEqual(MID.ProduceHIF__ProduceHIFCardOverlayDismissAuto.LOG_LABEL, "HIF卡片结果")

        # 2) SupportOKAuto 含戻す且无右侧按钮 -> ERROR + 安全停止
        sup_errors = []
        sup = MID.ProduceHIFSupportOKAuto()
        with patch.object(MID.logger, "error", side_effect=sup_errors.append), \
                patch.object(MID, "_find_revert_boxes", return_value=[(100, 1100, 120, 60)]), \
                patch.object(sup, "_find_safe_button", return_value=None):
            self.assertFalse(sup.run(ctx, NS(node_name="ProduceHIF__ProduceHIFSupportOKFlag")))
        self.assertEqual(len(sup_errors), 1)
        self.assertTrue(sup_errors[0].startswith("HIF支援事件:") and "安全停止任务" in sup_errors[0], sup_errors)

        # 3) RevertSafeConfirmAuto 无安全确认按钮 -> ERROR + 安全停止
        rev_errors = []
        rev = MID.ProduceHIFRevertSafeConfirmAuto()
        with patch.object(MID.logger, "error", side_effect=rev_errors.append), \
                patch.object(MID, "_find_revert_boxes", return_value=[(100, 1100, 120, 60)]), \
                patch.object(rev, "_find_positive_confirm", return_value=None):
            self.assertFalse(rev.run(ctx, NS(node_name="ProduceHIF__ProduceHIFRevertConfirmFlag")))
        self.assertEqual(len(rev_errors), 1)
        self.assertTrue(rev_errors[0].startswith("HIF事件确认:") and "安全停止任务" in rev_errors[0], rev_errors)

        # 4) CardGetAuto 末次重试不称「重试点击」且「实读」改「当前识别为」
        cg = MID.ProduceHIFCardGetAuto()
        cg_warns = []
        with patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(MID.logger, "warning", side_effect=cg_warns.append), \
                patch.object(cg, "_wait_stable_card_name", return_value=(frame, "別カード")), \
                patch.object(cg, "_is_card_detail_open", return_value=False):
            _, _, ok = cg._click_and_verify_slot(
                ctx, 0, (220, 885), [[158, 823, 124, 124]], expected_name="存在感"
            )
        self.assertFalse(ok)
        self.assertEqual(len(cg_warns), cg.SELECTION_VERIFY_RETRIES + 1)
        self.assertIn("将重试选中", cg_warns[0])
        self.assertIn("重试均未确认", cg_warns[-1])
        self.assertNotIn("将重试选中", cg_warns[-1])
        self.assertTrue(all("当前识别为" in m and "实读" not in m for m in cg_warns), cg_warns)

        # 5) CardOverlayDismissAuto 撤回前不抢先宣告「已按策略自动撤回」
        dismiss = MID.ProduceHIF__ProduceHIFCardOverlayDismissAuto()
        dismiss_infos = []
        with patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(MID.logger, "info", side_effect=dismiss_infos.append), \
                patch.object(dismiss, "_find_top_right_revert", return_value=None):
            self.assertTrue(dismiss._execute_revert(ctx, (560, 460), source_label="随机强化"))
        self.assertTrue(any("HIF卡片结果: 按策略撤回随机强化" in m for m in dismiss_infos), dismiss_infos)
        self.assertFalse(any("已按策略自动撤回" in m for m in dismiss_infos), dismiss_infos)


if __name__ == "__main__":
    unittest.main()
