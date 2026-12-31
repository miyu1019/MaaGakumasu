"""本战2 败退结果页（含 SKIP 本战2 无ログ行）窄 ROI 重扫与多行排行分兜底回归测试。"""
from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

_TESTS_DIR = str(Path(__file__).resolve().parent)
_REPO_ROOT = str(Path(__file__).resolve().parents[1])
for _p in (_REPO_ROOT, _TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from extensions.hif import run_history  # noqa: E402
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
ENTRY = _MODS["entry_recovery"]
PRODUCE = _MODS["produce"]

# 实机日志 2027-01-01 01:46:23（720x1280）本战2 SKIP 败退精确还原
_LIVE_NEXT_BOX = [232, 1093, 255, 78]
_LIVE_HEADING = [
    NS(text="敗退", box=[21, 91, 91, 53], score=0.999830),
    NS(text="現在順位", box=[18, 170, 102, 29], score=0.999930),
]
_LIVE_SCORE_ALL_RESULTS = [
    NS(text="十王星南", box=[225, 247, 118, 32], score=0.99),
    NS(text="1", box=[37, 260, 94, 93], score=0.99),
    NS(text="1,081,000+599,929", box=[226, 296, 331, 39], score=0.99),
    NS(text="倉本千奈", box=[224, 424, 121, 37], score=0.99),
    NS(text="十", box=[584, 458, 7, 9], score=0.91),
    NS(text="825,220+456,394", box=[226, 478, 295, 37], score=0.99),
    NS(text="篠澤広", box=[224, 607, 93, 33], score=0.99),
    NS(text="+", box=[583, 638, 8, 9], score=0.90),
    NS(text="246,242", box=[224, 655, 166, 42], score=0.99),
]


def _make_final_ctx(
    *,
    has_next: bool = True,
    next_box: list[int] | None = None,
    heading=None,
    wide_items=None,
    narrow_items=None,
    wide_all_only_miss: bool = False,
    filter_by_expected: bool = True,
    seen_rois: list | None = None,
    next_calls: list | None = None,
):
    resolved_next = list(next_box if next_box is not None else _LIVE_NEXT_BOX)

    def _build_ocr_reco(items, expected):
        items_list = list(items or ())
        if filter_by_expected and expected:
            pattern = re.compile(expected)
            filtered = [item for item in items_list if pattern.search(getattr(item, "text", "") or "")]
        else:
            filtered = items_list
        return NS(hit=bool(filtered), filtered_results=filtered, all_results=items_list)

    def run_rec(node, _img, pipeline_override=None):
        if node in ("ProduceHIF__ProduceHIFNextFlag", "ProduceHIF__ProduceNext"):
            if next_calls is not None:
                next_calls.append(node)
            if has_next and node == "ProduceHIF__ProduceHIFNextFlag":
                return NS(hit=True, box=list(resolved_next))
            return NS(hit=False, box=None)
        param = (pipeline_override or {}).get(node, {})
        roi = list(param.get("roi") or [])
        expected = param.get("expected") or ""
        if seen_rois is not None:
            seen_rois.append((roi, expected))
        if roi == ENTRY._DEFEAT_HEADING_ROI:
            return _build_ocr_reco(heading, expected)
        if roi == ENTRY._DEFEAT_SCORE_ROI:
            if wide_all_only_miss:
                return NS(hit=False, filtered_results=[], all_results=list(wide_items or ()))
            return _build_ocr_reco(wide_items, expected)
        if roi == ENTRY._DEFEAT_LOG_ROI:
            return _build_ocr_reco(narrow_items, expected)
        return NS(hit=False, filtered_results=[])

    return NS(tasker=NS(stopping=False), run_recognition=run_rec)


class FinalDefeatRecoFallbackTest(unittest.TestCase):
    def setUp(self):
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        PRODUCE._hif_recovery.reset(None)
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_override = ENTRY._HISTORY_ROOT_OVERRIDE
        ENTRY._HISTORY_ROOT_OVERRIDE = Path(self._tmp.name)

    def tearDown(self):
        ENTRY._HISTORY_ROOT_OVERRIDE = self._orig_override
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        PRODUCE._hif_recovery.reset(None)
        self._tmp.cleanup()

    def test_live_014623_skip_battle2_defeat_hits_defeat_and_misses_victory(self):
        frame = np.full((1280, 720, 3), 64, dtype=np.uint8)
        vic = ENTRY.ProduceHIF__ProduceHIFFinalVictoryAuto()
        defeat = ENTRY.ProduceHIF__ProduceHIFFinalDefeatAuto()

        # 1) 常规正则过滤模式 + 同帧 next_box 缓存复用（先扫 Victory 再扫 Defeat）
        seen_rois: list = []
        next_calls: list = []
        ctx = _make_final_ctx(
            heading=_LIVE_HEADING,
            wide_items=_LIVE_SCORE_ALL_RESULTS,
            narrow_items=[],
            seen_rois=seen_rois,
            next_calls=next_calls,
        )
        argv = NS(image=frame, task_detail=NS(task_id=4623))
        self.assertIsNone(vic.analyze(ctx, argv).box)
        res = defeat.analyze(ctx, argv)
        self.assertEqual(res.box, _LIVE_NEXT_BOX)
        self.assertEqual(res.detail["fallback"], "ranking_scores")
        self.assertEqual(res.detail["score_rows"], [1, 2, 3])
        self.assertIsNone(res.detail["place"])
        # Victory 命中次へ后被 Defeat 零重复模板匹配复用；全宽漏ログ后定向重扫右侧窄 ROI
        self.assertEqual(next_calls, ["ProduceHIF__ProduceHIFNextFlag"])
        self.assertIn(ENTRY._DEFEAT_LOG_ROI, [roi for roi, _ in seen_rois])

        # 2) hit=False 且仅 all_results 携带未过滤分数框（复刻 MaaFramework 未命中 expected 时结构）
        ENTRY._FINAL_NEXT_BOX_CACHE = None
        ctx_all_only = _make_final_ctx(
            heading=_LIVE_HEADING,
            wide_items=_LIVE_SCORE_ALL_RESULTS,
            narrow_items=[],
            wide_all_only_miss=True,
        )
        res_all_only = defeat.analyze(ctx_all_only, argv)
        self.assertEqual(res_all_only.box, _LIVE_NEXT_BOX)
        self.assertEqual(res_all_only.detail["score_rows"], [1, 2, 3])

        # 3) filtered_results-only 简化测试桩（无 all_results 属性）同样命中
        ENTRY._FINAL_NEXT_BOX_CACHE = None

        def filtered_only_rec(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceHIFNextFlag":
                return NS(hit=True, box=list(_LIVE_NEXT_BOX))
            roi = (pipeline_override or {}).get(node, {}).get("roi")
            if roi == ENTRY._DEFEAT_HEADING_ROI:
                return NS(hit=True, filtered_results=_LIVE_HEADING)
            if roi == ENTRY._DEFEAT_SCORE_ROI:
                return NS(hit=True, filtered_results=_LIVE_SCORE_ALL_RESULTS)
            return NS(hit=False, filtered_results=[])

        res_filtered = defeat.analyze(NS(tasker=NS(stopping=False), run_recognition=filtered_only_rec), argv)
        self.assertEqual(res_filtered.box, _LIVE_NEXT_BOX)

        # 4) 优胜侧绝不开无 ログ 兜底（即使标题为 優勝+現在順位 且有多行排行分，无 ログ 仍必须拒判）
        ENTRY._FINAL_NEXT_BOX_CACHE = None
        vic_heading = [
            NS(text="優勝", box=[21, 91, 91, 53], score=0.999),
            NS(text="現在順位", box=[18, 170, 102, 29], score=0.999),
        ]
        ctx_vic_no_log = _make_final_ctx(
            heading=vic_heading,
            wide_items=_LIVE_SCORE_ALL_RESULTS,
            narrow_items=[],
        )
        self.assertIsNone(vic.analyze(ctx_vic_no_log, argv).box)

    def test_narrow_roi_rescan_recovers_place3_defeat_and_place1_victory_and_score(self):
        frame = np.full((1280, 720, 3), 64, dtype=np.uint8)
        defeat = ENTRY.ProduceHIF__ProduceHIFFinalDefeatAuto()
        vic = ENTRY.ProduceHIF__ProduceHIFFinalVictoryAuto()
        argv = NS(image=frame, task_detail=NS(task_id=4624))

        # 全宽漏检 ログ，右侧窄 ROI 检出第 3 名 ログ -> 精准命中 place=3
        seen_rois: list = []
        ctx_defeat = _make_final_ctx(
            heading=_LIVE_HEADING,
            wide_items=_LIVE_SCORE_ALL_RESULTS,
            narrow_items=[NS(text="ログ", box=[590, 660, 60, 36], score=0.97)],
            seen_rois=seen_rois,
        )
        res = defeat.analyze(ctx_defeat, argv)
        self.assertEqual(res.box, _LIVE_NEXT_BOX)
        self.assertEqual(res.detail["place"], 3)
        self.assertEqual(res.detail["log_source"], "narrow")
        self.assertIn(ENTRY._DEFEAT_LOG_ROI, [roi for roi, _ in seen_rois])

        # 全宽漏检 ログ，右侧窄 ROI 检出第 1 名 ログ + 優勝 -> 优胜命中 place=1
        ENTRY._FINAL_NEXT_BOX_CACHE = None
        vic_heading = [
            NS(text="優勝", box=[21, 91, 91, 53], score=0.99),
            NS(text="現在順位", box=[18, 170, 102, 29], score=0.99),
        ]
        ctx_vic = _make_final_ctx(
            heading=vic_heading,
            wide_items=_LIVE_SCORE_ALL_RESULTS,
            narrow_items=[NS(text="ログ", box=[590, 295, 60, 36], score=0.97)],
        )
        res_vic = vic.analyze(ctx_vic, argv)
        self.assertEqual(res_vic.box, _LIVE_NEXT_BOX)
        self.assertEqual(res_vic.detail["place"], 1)
        self.assertEqual(res_vic.detail["log_source"], "narrow")

        # _capture_defeat_exam2_score 在全宽漏检 ログ 时同样借窄 ROI 定位本人行并提取末段得分
        ctx_score = _make_final_ctx(
            heading=_LIVE_HEADING,
            wide_items=_LIVE_SCORE_ALL_RESULTS,
            narrow_items=[NS(text="ログ", box=[590, 480, 60, 36], score=0.97)],
        )
        self.assertEqual(ENTRY._capture_defeat_exam2_score(ctx_score, frame), 456394)

    def test_narrow_roi_place1_or_ambiguous_logs_strictly_rejected_even_with_scores(self):
        frame = np.full((1280, 720, 3), 64, dtype=np.uint8)
        defeat = ENTRY.ProduceHIF__ProduceHIFFinalDefeatAuto()
        argv = NS(image=frame, task_detail=NS(task_id=4625))

        # 窄 ROI 检出第 1 名 ログ 即使标题为 敗退 且存在 3 行排行分 -> 必须拒判
        ctx_p1 = _make_final_ctx(
            heading=_LIVE_HEADING,
            wide_items=_LIVE_SCORE_ALL_RESULTS,
            narrow_items=[NS(text="ログ", box=[590, 295, 60, 36], score=0.98)],
        )
        self.assertIsNone(defeat.analyze(ctx_p1, argv).box)

        # 窄 ROI 检出多个 ログ（count=2）-> 严禁走无ログ兜底，必须拒判
        ENTRY._FINAL_NEXT_BOX_CACHE = None
        ctx_multi = _make_final_ctx(
            heading=_LIVE_HEADING,
            wide_items=_LIVE_SCORE_ALL_RESULTS,
            narrow_items=[
                NS(text="ログ", box=[590, 480, 60, 36], score=0.98),
                NS(text="ログ", box=[590, 660, 60, 36], score=0.98),
            ],
        )
        self.assertIsNone(defeat.analyze(ctx_multi, argv).box)

    def test_heading_only_or_insufficient_score_rows_strictly_rejected_and_split_scores_accepted(self):
        frame = np.full((1280, 720, 3), 64, dtype=np.uint8)
        defeat = ENTRY.ProduceHIF__ProduceHIFFinalDefeatAuto()
        argv = NS(image=frame, task_detail=NS(task_id=4626))

        reject_cases = {
            "empty_score_roi": [],
            "names_and_rank_digits_only": [
                NS(text="十王星南", box=[225, 247, 118, 32], score=0.99),
                NS(text="1", box=[37, 260, 94, 93], score=0.99),
                NS(text="倉本千奈", box=[224, 424, 121, 37], score=0.99),
                NS(text="2", box=[37, 440, 94, 93], score=0.99),
            ],
            "single_row_even_with_split_boxes": [
                NS(text="1,081,000", box=[226, 296, 150, 39], score=0.99),
                NS(text="+599,929", box=[380, 296, 140, 39], score=0.99),
            ],
            "small_numbers_below_10000": [
                NS(text="1,200", box=[226, 296, 100, 39], score=0.99),
                NS(text="9,999", box=[226, 478, 100, 37], score=0.99),
                NS(text="2027", box=[224, 655, 100, 42], score=0.99),
            ],
            "low_confidence_scores": [
                NS(text="1,081,000+599,929", box=[226, 296, 331, 39], score=0.72),
                NS(text="825,220+456,394", box=[226, 478, 295, 37], score=0.75),
            ],
            "wrong_x_or_y_bands": [
                NS(text="1,081,000+599,929", box=[80, 296, 200, 39], score=0.99),
                NS(text="825,220+456,394", box=[226, 390, 295, 37], score=0.99),
            ],
            "invalid_double_plus": [
                NS(text="1,081,000++599,929", box=[226, 296, 331, 39], score=0.99),
                NS(text="825,220++456,394", box=[226, 478, 295, 37], score=0.99),
            ],
        }
        for case_name, wide_items in reject_cases.items():
            with self.subTest(reject=case_name):
                ENTRY._FINAL_NEXT_BOX_CACHE = None
                ctx = _make_final_ctx(heading=_LIVE_HEADING, wide_items=wide_items, narrow_items=[])
                self.assertIsNone(defeat.analyze(ctx, argv).box)

        # 合法变体：拆框逗号/全角分数跨 2 行 -> 通过
        accept_cases = {
            "split_boxes_and_comma_split": [
                NS(text="1,081,", box=[226, 296, 90, 39], score=0.98),
                NS(text="000", box=[320, 296, 70, 39], score=0.98),
                NS(text="825,220", box=[226, 478, 130, 37], score=0.99),
                NS(text="+456,394", box=[360, 478, 130, 37], score=0.99),
            ],
            "fullwidth_scores": [
                NS(text="１，０８１，０００＋５９９，９２９", box=[226, 296, 331, 39], score=0.99),
                NS(text="８２５，２２０＋４５６，３９４", box=[226, 478, 295, 37], score=0.99),
            ],
        }
        for case_name, wide_items in accept_cases.items():
            with self.subTest(accept=case_name):
                ENTRY._FINAL_NEXT_BOX_CACHE = None
                ctx = _make_final_ctx(heading=_LIVE_HEADING, wide_items=wide_items, narrow_items=[])
                res = defeat.analyze(ctx, argv)
                self.assertEqual(res.box, _LIVE_NEXT_BOX)
                self.assertEqual(res.detail["score_rows"], [1, 2])

    def test_defeat_observe_records_exam2_fail_without_log_or_plus_and_never_degrades_to_win(self):
        frame = np.full((1280, 720, 3), 64, dtype=np.uint8)

        # 场景 A：实机 01:46:23 无 ログ / 无 +数字 -> 仍稳定标记 exam2_fail，不报错且终评预采/落盘绝不退化成 win
        clicks: list[tuple[int, int]] = []
        cleared: list[str] = []

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            roi = list(param.get("roi") or [])
            if roi == ENTRY._DEFEAT_SCORE_ROI:
                return NS(hit=False, filtered_results=[], all_results=_LIVE_SCORE_ALL_RESULTS)
            if roi == ENTRY._DEFEAT_LOG_ROI:
                return NS(hit=False, filtered_results=[], all_results=[])
            if roi == ENTRY._FINAL_EVAL_HEADING_ROI:
                return NS(hit=True, filtered_results=[NS(text="最終プロデュース評価", box=[160, 165, 400, 42], score=0.98)])
            if roi == [175, 800, 370, 115]:
                return NS(hit=True, filtered_results=[NS(text="12,340", box=[260, 835, 180, 56], score=0.99)])
            if roi == [165, 310, 390, 420]:
                return NS(hit=True, filtered_results=[NS(text="A+", box=[260, 430, 150, 120], score=0.97)])
            return NS(hit=False, filtered_results=[])

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda name: {"max_hit": 2} if name == "ProduceHIF__ProduceHIFProfessionFlag" else {},
            run_recognition=run_rec,
            clear_hit_count=cleared.append,
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=4627))
            )
            ENTRY.get_active_run().record_exam1_score(246242)
            cleared.clear()
            self.assertTrue(
                ENTRY.ProduceHIF__ProduceHIFDefeatObserveAuto().run(
                    ctx,
                    NS(node_name="ProduceHIF__ProduceHIFFinalDefeat", task_detail=NS(task_id=4627), box=list(_LIVE_NEXT_BOX)),
                )
            )
            run = ENTRY.get_active_run()
            self.assertEqual(run.outcome, "exam2_fail")
            self.assertIsNone(run.exam2_score)
            self.assertEqual(cleared, ["ProduceHIF__Click_1"])
            self.assertEqual(clicks, [(359, 1132)])
            self.assertTrue(any(ev.get("kind") == "exam2_defeat" for ev in run.events))

            # 即便后续进入非 Defeat 命名的终评预采/完结节点，outcome 仍牢牢保持 exam2_fail
            self.assertTrue(
                ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                    ctx,
                    NS(node_name="ProduceHIF__ProduceHIFFinalRatingFlag", task_detail=NS(task_id=4627), box=[120, 560, 480, 200]),
                )
            )
            self.assertTrue(
                ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                    ctx,
                    NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=4627)),
                )
            )

        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["outcome"], "exam2_fail")
        self.assertEqual(loaded[0]["final_score"], 12340)
        self.assertEqual(loaded[0]["rank"], "A+")
        self.assertIsNone(loaded[0]["exam2_score"])

        # 场景 B：存在 ログ 但玩家行分数无 '+' 且疑似合计分（sole > exam1_score）-> 不误记分且仍标 exam2_fail
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        ctx_no_plus = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda _n: {},
            run_recognition=lambda _node, _img, pipeline_override=None: NS(
                hit=True,
                filtered_results=[
                    NS(text="500,000", box=[224, 655, 166, 42], score=0.99),
                    NS(text="ログ", box=[590, 660, 60, 36], score=0.98),
                ],
            ),
            clear_hit_count=lambda _n: None,
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx_no_plus, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=4628))
            )
            ENTRY.get_active_run().record_exam1_score(246242)
            self.assertTrue(
                ENTRY.ProduceHIF__ProduceHIFDefeatObserveAuto().run(
                    ctx_no_plus,
                    NS(node_name="ProduceHIF__ProduceHIFFinalDefeat", task_detail=NS(task_id=4628), box=list(_LIVE_NEXT_BOX)),
                )
            )
        self.assertEqual(ENTRY.get_active_run().outcome, "exam2_fail")
        self.assertIsNone(ENTRY.get_active_run().exam2_score)


if __name__ == "__main__":
    unittest.main()
