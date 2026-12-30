"""入口恢复（ProduceContinue 排除、LoopResetAuto）、HideNotice 识别与 ShowEnd 清理测试。"""
import ast
import re
import typing
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from test_hif_behavior import COMMON, MODULES, PRODUCE, ROOT, hif_patch


def _load_reco_class(class_name: str):
    source = ast.parse((ROOT / "extensions/hif/agent/hif/reco/produce.py").read_text(encoding="utf-8"))
    node = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    node.decorator_list = []
    namespace = {
        "CustomRecognition": type("CustomRecognition", (), {"AnalyzeArg": object, "AnalyzeResult": NS}),
        "Context": object,
        "Union": typing.Union,
        "Optional": typing.Optional,
        "RectType": object,
        "np": np,
        "re": re,
        "logger": COMMON.logger,
        "unrotated_show": lambda _img: False,
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), "<reco>", "exec"), namespace)
    return namespace[class_name]


class EntryRecoveryAndRecoTest(unittest.TestCase):
    def test_produce_continue_is_in_safe_scenes_and_excluded_in_date_recovery(self):
        self.assertIn("ProduceContinue", COMMON._HIF_SAFE_SCENES)

        seen = []

        def run_rec(node, _img):
            seen.append(node)
            return NS(hit=(node == "ProduceHIF__ProduceContinue"))

        ctx = NS(tasker=NS(stopping=False), run_recognition=run_rec, get_node_data=lambda _n: {"enabled": True})
        self.assertEqual(COMMON._hif_safe_scene(ctx, object()), "ProduceHIF__ProduceContinue")
        seen.clear()
        self.assertIsNone(
            COMMON._hif_safe_scene(ctx, object(), exclude=("ProduceHIFMainScreenFlag", "ProduceContinue"))
        )
        self.assertNotIn("ProduceHIF__ProduceContinue", seen)
        # 带前缀排除同样生效
        seen.clear()
        self.assertIsNone(
            COMMON._hif_safe_scene(
                ctx, object(), exclude=("ProduceHIF__ProduceHIFMainScreenFlag", "ProduceHIF__ProduceContinue"),
            )
        )
        self.assertNotIn("ProduceHIF__ProduceContinue", seen)

    def test_date_recovery_passes_produce_continue_in_exclude(self):
        excludes = []
        clock = [0.0]
        scene = ["home"]

        def recognize(name, img):
            hits = {
                "home": {"ProduceHIF__ProduceHomeFlag", "ProduceHIF__ProduceContinue"},
                "still_home": {"ProduceHIF__ProduceContinue"},
                "battle": {"ProduceHIF__ProduceHIFCardsFlag"},
            }
            return NS(hit=name in hits.get(img, set()), box=[200, 1100, 200, 60])

        def act(name, _box):
            if name == "ProduceHIF__ProduceContinue":
                scene[0] = "still_home"
            return NS(success=True)

        def safe_scene(_ctx, img, **kw):
            excludes.append(kw.get("exclude"))
            if img == "still_home":
                scene[0] = "battle"
                return None
            return "ProduceHIF__ProduceHIFCardsFlag" if img == "battle" else None

        context = NS(
            tasker=NS(stopping=False, controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: scene[0])),
            )),
            run_recognition=recognize,
            run_action=act,
        )
        argv = NS(node_name="ProduceHIF__DateRecover", task_detail=NS(task_id=42))
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)), \
                hif_patch("_hif_network_dialog_possible", return_value=False), \
                hif_patch("_hif_safe_scene", side_effect=safe_scene), \
                hif_patch("_hif_failure", return_value=False) as failure:
            self.assertTrue(PRODUCE.ProduceHIF__DateRecoverAuto().run(context, argv))
        failure.assert_not_called()
        self.assertTrue(excludes)
        self.assertTrue(all("ProduceContinue" in (ex or ()) for ex in excludes), excludes)

    def test_loop_reset_action_clears_last_and_next_page_hit_counts(self):
        cleared = []
        context = NS(tasker=NS(stopping=False), clear_hit_count=cleared.append)
        action = PRODUCE.ProduceHIF__ProduceLoopResetAuto()
        self.assertTrue(action.run(context, None))
        self.assertEqual(
            cleared,
            [
                "ProduceHIF__ProduceLastPage",
                "ProduceHIF__ProduceNextPage",
                "ProduceHIF__Click_1",
                "ProduceHIF__ProduceSkipShow",
            ],
        )

        # 无 clear_hit_count 的单测桩也安全通过
        self.assertTrue(action.run(NS(tasker=NS(stopping=False)), None))
        # stopping=True 返回 False 且不清理
        cleared.clear()
        self.assertFalse(action.run(NS(tasker=NS(stopping=True), clear_hit_count=cleared.append), None))
        self.assertEqual(cleared, [])

    def test_entry_observe_defensively_clears_loop_hit_counts_once_per_task(self):
        cleared = []
        obs_cls = PRODUCE.ProduceHIF__ProduceHIFEntryObserveAuto
        obs_cls._cleared_task_id = None
        action = obs_cls()
        context = NS(tasker=NS(stopping=False), clear_hit_count=cleared.append)
        argv = NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=777))
        PRODUCE._hif_recovery.reset(None)
        try:
            # 1) 新 task_id 首进：一次性清 4 个跨局有上限节点（不重复清 Click_1）
            self.assertTrue(action.run(context, argv))
            self.assertEqual(
                cleared,
                [
                    "ProduceHIF__ProduceLastPage",
                    "ProduceHIF__ProduceNextPage",
                    "ProduceHIF__Click_1",
                    "ProduceHIF__ProduceSkipShow",
                ],
            )
            # 2) 同任务正常再进（未处于恢复态）：仅刷新 Click_1 分段预算
            cleared.clear()
            self.assertTrue(action.run(context, argv))
            self.assertEqual(cleared, ["ProduceHIF__Click_1"])
        finally:
            obs_cls._cleared_task_id = None
            PRODUCE._hif_recovery.reset(None)
            MODULES["entry_recovery"].reset_history_session(reset_recall=True)

    def test_entry_observe_click_1_refresh_guards_recovery_pending_and_deadline(self):
        cleared = []
        obs_cls = PRODUCE.ProduceHIF__ProduceHIFEntryObserveAuto
        obs_cls._cleared_task_id = None
        action = obs_cls()
        context = NS(tasker=NS(stopping=False), clear_hit_count=cleared.append)
        argv = NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=778))
        PRODUCE._hif_recovery.reset(None)
        try:
            # 首进建立任务基线
            self.assertTrue(action.run(context, argv))
            cleared.clear()

            # 3) entry_recovered=True 且无进展（同场景）-> 绝不清 Click_1
            PRODUCE._hif_recovery.entry_recovered = True
            PRODUCE._hif_recovery.entry_scene = "ProduceHIF__ProduceHIFLessonFlag"
            with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                    hif_patch("_hif_safe_scene", return_value="ProduceHIF__ProduceHIFLessonFlag"):
                self.assertTrue(action.run(context, argv))
            self.assertEqual(cleared, [])
            self.assertTrue(PRODUCE._hif_recovery.entry_recovered)

            # 3b) entry_recovered=True 且识别到新场景但未通过双帧观察 -> 不清 Click_1
            with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                    hif_patch("_hif_safe_scene", return_value="ProduceHIF__ProduceHIFTrainFlag"), \
                    hif_patch("_hif_observe_result", return_value=False):
                self.assertTrue(action.run(context, argv))
            self.assertEqual(cleared, [])
            self.assertTrue(PRODUCE._hif_recovery.entry_recovered)

            # 4) entry_recovered=True 且确认新安全场景进展 -> progress 复位并刷新 Click_1
            with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                    hif_patch("_hif_safe_scene", return_value="ProduceHIF__ProduceHIFTrainFlag"), \
                    hif_patch("_hif_observe_result", return_value=True):
                self.assertTrue(action.run(context, argv))
            self.assertEqual(cleared, ["ProduceHIF__Click_1"])
            self.assertFalse(PRODUCE._hif_recovery.entry_recovered)
            self.assertEqual(PRODUCE._hif_recovery.entry_scene, "ProduceHIF__ProduceHIFTrainFlag")
            cleared.clear()

            # 4b) 震荡回跳到同一 step 时 progress 拒绝复位 -> entry_recovered 维持 True 且不清 Click_1
            PRODUCE._hif_recovery.entry_recovered = True
            PRODUCE._hif_recovery.entry_scene = "ProduceHIF__ProduceHIFLessonFlag"
            with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                    hif_patch("_hif_safe_scene", return_value="ProduceHIF__ProduceHIFTrainFlag"), \
                    hif_patch("_hif_observe_result", return_value=True):
                self.assertTrue(action.run(context, argv))
            self.assertEqual(cleared, [])
            self.assertTrue(PRODUCE._hif_recovery.entry_recovered)

            # 5) pending 事务中止 -> 绝不清 Click_1
            PRODUCE._hif_recovery.entry_recovered = False
            PRODUCE._hif_recovery.pending = "已提交用饮"
            with hif_patch("_hif_failure", return_value=False) as failure:
                self.assertFalse(action.run(context, argv))
            failure.assert_called_once()
            self.assertEqual(cleared, [])

            # 5b) deadline 已过期 -> 直接交由 RecoveryExpired 终止，不清 Click_1
            PRODUCE._hif_recovery.pending = None
            PRODUCE._hif_recovery.deadline = PRODUCE._hif_recovery.now() - 1.0
            self.assertTrue(action.run(context, argv))
            self.assertEqual(cleared, [])

            # 5c) clear_hit_count 异常降级记日志不崩溃
            PRODUCE._hif_recovery.deadline = None
            broken_ctx = NS(
                tasker=NS(stopping=False),
                clear_hit_count=lambda _n: (_ for _ in ()).throw(RuntimeError("boom")),
            )
            self.assertTrue(action.run(broken_ctx, argv))
        finally:
            obs_cls._cleared_task_id = None
            PRODUCE._hif_recovery.reset(None)
            MODULES["entry_recovery"].reset_history_session(reset_recall=True)

    def test_post_battle_transition_and_settlement_actions_refresh_click_1_budget(self):
        entry_mod = MODULES["entry_recovery"]
        schedule_mod = MODULES["schedule"]
        entry_mod.reset_history_session(reset_recall=True, reset_progress=True)
        frame = np.full((1280, 720, 3), 245, dtype=np.uint8)
        score_text = ["820,000"]
        cleared = []
        clicks = []
        overrides = []

        def run_rec(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentityMatch":
                tpl = pipeline_override[node]["template"]
                if tpl == schedule_mod.ProduceHIF__ProduceHIFReChallengeAuto.NEXT_TPL:
                    return NS(hit=True, filtered_results=[NS(box=[260, 1080, 200, 60])])
                return NS(hit=False, filtered_results=[])
            if node == "ProduceHIF__ProduceRecognitionScore":
                roi = pipeline_override[node]["roi"]
                if roi == schedule_mod.ProduceHIF__ProduceHIFReChallengeAuto.ROUND1_ROI:
                    return NS(hit=True, filtered_results=[NS(text="ラウンド1結果", box=[20, 80, 260, 42], score=0.98)])
                if roi == schedule_mod.ProduceHIF__ProduceHIFReChallengeAuto.SCORE_ROI:
                    return NS(
                        hit=True,
                        filtered_results=[
                            NS(text=score_text[0], box=[360, 480, 140, 36], score=0.98),
                            NS(text="ログ", box=[610, 480, 60, 36], score=0.99),
                        ],
                    )
                if roi == schedule_mod.ProduceHIF__ProduceHIFReChallengeAuto.RECHALLENGE_COUNT_ROI:
                    return NS(hit=True, filtered_results=[NS(text="あと1回", box=[50, 1060, 80, 30], score=0.95)])
            return NS(hit=False, filtered_results=[])

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda name: {"max_hit": 700000} if name == "ProduceHIF__ProduceHIFReChallengeFlag" else {},
            run_recognition=run_rec,
            clear_hit_count=cleared.append,
            override_next=lambda node, nxt: overrides.append((node, nxt)),
        )
        try:
            with patch.object(COMMON.time, "sleep", return_value=None):
                # 1) ProduceHIFNextFlag -> 清 Click_1
                cleared.clear()
                self.assertTrue(
                    entry_mod.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                        ctx,
                        NS(node_name="ProduceHIF__ProduceHIFNextFlag", task_detail=NS(task_id=880), box=[260, 1080, 200, 60]),
                    )
                )
                self.assertEqual(cleared, ["ProduceHIF__Click_1"])

                # 2) ProduceHIFFinalVictory -> 清 Click_1
                cleared.clear()
                self.assertTrue(
                    entry_mod.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                        ctx,
                        NS(node_name="ProduceHIF__ProduceHIFFinalVictory", task_detail=NS(task_id=880), box=[260, 1080, 200, 60]),
                    )
                )
                self.assertEqual(cleared, ["ProduceHIF__Click_1"])

                # 3) ProduceHIFDefeatObserveAuto -> 清 Click_1
                cleared.clear()
                self.assertTrue(
                    entry_mod.ProduceHIF__ProduceHIFDefeatObserveAuto().run(
                        ctx,
                        NS(node_name="ProduceHIF__ProduceHIFFinalDefeat", task_detail=NS(task_id=880), box=[260, 1080, 200, 60]),
                    )
                )
                self.assertEqual(cleared, ["ProduceHIF__Click_1"])

                # 4) ProduceHIFFailedMarkAuto -> 清 Click_1
                cleared.clear()
                self.assertTrue(
                    entry_mod.ProduceHIF__ProduceHIFFailedMarkAuto().run(
                        ctx,
                        NS(node_name="ProduceHIF__ProduceHIFFailedFlag", task_detail=NS(task_id=880)),
                    )
                )
                self.assertEqual(cleared, ["ProduceHIF__Click_1"])

                # 5) ReChallenge 达标点「次へ」进入 ProduceHIFRound1Transition -> 清 Click_1
                cleared.clear()
                score_text[0] = "820,000"
                self.assertTrue(
                    schedule_mod.ProduceHIF__ProduceHIFReChallengeAuto().run(
                        ctx,
                        NS(node_name="ProduceHIF__ProduceHIFReChallengeFlag", task_detail=NS(task_id=880)),
                    )
                )
                self.assertEqual(cleared, ["ProduceHIF__Click_1"])
                self.assertEqual(
                    overrides[-1],
                    ("ProduceHIF__ProduceHIFReChallengeFlag", ["ProduceHIF__ProduceHIFRound1Transition"]),
                )

                # 6) ReChallenge 未达标走再挑战分支 -> 不清 Click_1
                cleared.clear()
                score_text[0] = "520,000"
                self.assertTrue(
                    schedule_mod.ProduceHIF__ProduceHIFReChallengeAuto().run(
                        ctx,
                        NS(node_name="ProduceHIF__ProduceHIFReChallengeFlag", task_detail=NS(task_id=880)),
                    )
                )
                self.assertEqual(cleared, [])
                self.assertIn("ProduceHIF__ProduceHIFRetryBattleReady", overrides[-1][1])
        finally:
            entry_mod.reset_history_session(reset_recall=True, reset_progress=True)

    def test_show_end_has_no_click_1_side_effect(self):
        cls = _load_reco_class("ProduceHIF__ProduceShowEnd")
        actions = []
        context = NS(run_action=actions.append)
        portrait = np.zeros((1280, 720, 3), dtype=np.uint8)
        landscape = np.zeros((720, 1280, 3), dtype=np.uint8)
        res_p = cls().analyze(context, NS(image=portrait))
        res_l = cls().analyze(context, NS(image=landscape))
        self.assertIsNotNone(res_p.box)
        self.assertIsNone(res_l.box)
        self.assertEqual(actions, [])

    def test_hide_notice_matches_grey_checkbox_and_rejects_colored_or_distant(self):
        cls = _load_reco_class("ProduceHIF__ProduceHideNotice")
        reco = cls()

        # 灰底未勾选框 @ (100, 800, 26, 26) -> 中心 (113, 813), left = 127, top = 781
        grey_img = np.full((1280, 720, 3), 210, dtype=np.uint8)
        orange_img = np.full((1280, 720, 3), 210, dtype=np.uint8)
        orange_img[800:826, 100:126] = (20, 130, 245)  # 饮料上限页橙色勾选框 (ptp=225 > 24)

        def make_ctx(ocr_results, mark_boxes=None):
            ocr_rois = []
            boxes = mark_boxes if mark_boxes is not None else [[100, 800, 26, 26]]

            def run_rec(node, _img, pipeline_override=None):
                if node == "ProduceHIF__ProduceRecognitionUncheckedMark":
                    return NS(hit=True, filtered_results=[NS(box=b) for b in boxes])
                ocr_rois.append(pipeline_override[node]["roi"])
                return NS(hit=bool(ocr_results), filtered_results=ocr_results)

            return NS(run_recognition=run_rec), ocr_rois

        good_ocr = [NS(text="次回以降表示しない", box=[138, 801, 220, 24], score=0.95)]
        ctx, rois = make_ctx(good_ocr)
        hit = reco.analyze(ctx, NS(image=grey_img))
        self.assertEqual(hit.box, [108, 808, 10, 10])
        # 有效灰框仅传入右侧窄 ROI [127, 781, 375, 64]，绝不跑全屏 [0, 0, 720, 1280] OCR
        self.assertEqual(rois, [[127, 781, 375, 64]])

        # 彩色复选框前置过滤，触发 0 次 OCR
        ctx_orange, rois_orange = make_ctx(good_ocr)
        self.assertIsNone(reco.analyze(ctx_orange, NS(image=orange_img)).box)
        self.assertEqual(rois_orange, [])

        # 饮料上限页右边缘灰框（x=608..650，右侧剩余 720-643=77 < 125）触发 0 次 OCR
        ctx_edge, rois_edge = make_ctx(good_ocr, mark_boxes=[[616, 400, 26, 26], [616, 560, 26, 26]])
        self.assertIsNone(reco.analyze(ctx_edge, NS(image=grey_img)).box)
        self.assertEqual(rois_edge, [])

        # OCR 置信度不足拒绝
        low_score = [NS(text="次回以降表示しない", box=[138, 801, 220, 24], score=0.65)]
        ctx_low, _ = make_ctx(low_score)
        self.assertIsNone(reco.analyze(ctx_low, NS(image=grey_img)).box)
        # 水平或垂直距离超限拒绝（tx > left + 35 = 162 或 |cy_text - 813| > 15）
        far_x = [NS(text="次回以降表示しない", box=[180, 801, 220, 24], score=0.95)]
        far_y = [NS(text="次回以降表示しない", box=[138, 840, 220, 24], score=0.95)]
        self.assertIsNone(reco.analyze(make_ctx(far_x)[0], NS(image=grey_img)).box)
        self.assertIsNone(reco.analyze(make_ctx(far_y)[0], NS(image=grey_img)).box)
        # 非纯日文/不相关文案拒绝
        other = [NS(text="確認", box=[138, 801, 60, 24], score=0.99)]
        self.assertIsNone(reco.analyze(make_ctx(other)[0], NS(image=grey_img)).box)

    def test_dead_choose_options_auto_is_removed(self):
        self.assertFalse(hasattr(MODULES["schedule"], "ProduceHIF__ProduceChooseOptionsAuto"))
        self.assertFalse(hasattr(PRODUCE, "ProduceHIF__ProduceChooseOptionsAuto"))

    def test_loop_reset_initializes_fresh_run_session_without_disk_writes(self):
        entry_mod = MODULES["entry_recovery"]
        entry_mod.reset_history_session(reset_recall=True)
        try:
            ctx = NS(
                tasker=NS(stopping=False),
                clear_hit_count=lambda _n: None,
                get_node_data=lambda n: {"max_hit": 3} if n == "ProduceHIF__ProduceHIFProfessionFlag" else {},
            )
            argv1 = NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=910))
            self.assertTrue(entry_mod.ProduceHIF__ProduceLoopResetAuto().run(ctx, argv1))
            first = entry_mod.get_active_run()
            self.assertIsNotNone(first)
            self.assertEqual(first.profession, "好印象")
            self.assertEqual(first.task_id, 910)

            self.assertTrue(entry_mod.ProduceHIF__ProduceLoopResetAuto().run(ctx, argv1))
            second = entry_mod.get_active_run()
            self.assertIsNot(first, second)
        finally:
            entry_mod.reset_history_session(reset_recall=True)


class _FakeMaaRect:
    """严格复刻 maafw 5.16.1 Rect：有 .x/.y/.w/.h 与 __iter__/__getitem__，无 __len__、无 __bool__、非 list/tuple。"""

    def __init__(self, x: int, y: int, w: int, h: int):
        self.x = x
        self.y = y
        self.w = w
        self.h = h

    def __iter__(self):
        yield self.x
        yield self.y
        yield self.w
        yield self.h

    def __getitem__(self, idx: int):
        return (self.x, self.y, self.w, self.h)[idx]


class _FakeIterOnlyRect:
    """仅提供 __iter__/__getitem__、无 .x/.y/.w/.h 且无 __len__ 的坐标桩。"""

    def __init__(self, *vals):
        self._vals = vals

    def __iter__(self):
        return iter(self._vals)

    def __getitem__(self, idx: int):
        return self._vals[idx]


class RectAndLogHygieneRegressionTest(unittest.TestCase):
    def test_common_coerce_box4_coerce_coords_and_card_log_label(self):
        import itertools

        self.assertEqual(COMMON.coerce_box4(_FakeMaaRect(10, 20, 30, 40)), (10, 20, 30, 40))
        self.assertEqual(COMMON.coerce_box4(_FakeIterOnlyRect(1, 2, 3, 4)), (1, 2, 3, 4))
        self.assertIsNone(COMMON.coerce_box4(_FakeMaaRect(0, 0, 0, 0), require_positive=True))
        self.assertEqual(COMMON.coerce_box4(_FakeMaaRect(0, 0, 0, 0), require_positive=False), (0, 0, 0, 0))
        self.assertEqual(COMMON.coerce_coords(_FakeIterOnlyRect(120, 340), min_len=2), (120, 340))
        for bad in (
            None,
            "1234",
            b"1234",
            {0: 1, 1: 2, 2: 3, 3: 4},
            True,
            np.zeros((2, 2), dtype=np.int32),
            itertools.count(),
            [1, 2, float("nan"), 4],
            [1, 2, True, 4],
            [1, 2, 3],
        ):
            self.assertIsNone(COMMON.coerce_box4(bad), repr(bad))

        self.assertEqual(COMMON.format_card_log_label(None), "暂未识别")
        self.assertEqual(COMMON.format_card_log_label(""), "暂未识别")
        self.assertEqual(COMMON.format_card_log_label("精神統一+", upgraded=None), "精神統一")
        self.assertEqual(COMMON.format_card_log_label("精神統一+", upgraded=False), "精神統一")
        self.assertEqual(COMMON.format_card_log_label("精神統一+", upgraded=True), "精神統一+")
        self.assertEqual(COMMON.format_card_log_label("眠気", upgraded=None), "眠気")
        self.assertEqual(COMMON.format_card_log_label("眠気", upgraded=True), "眠気")
        self.assertEqual(
            COMMON.format_card_log_label("精神統一+", upgraded=None, customized=True, custom_count=2),
            "精神統一+[定制2]",
        )
        self.assertEqual(
            COMMON.format_card_log_label("精神統一+", upgraded=True, customized=True, custom_count=None),
            "精神統一+[定制]",
        )
        self.assertEqual(
            COMMON.format_card_log_label("精神統一+", upgraded=True, customized=True, custom_count=0),
            "精神統一+[定制]",
        )
        self.assertEqual(
            COMMON.format_card_log_label("精神統一+", upgraded=True, customized=False, custom_count=2),
            "精神統一+",
        )

        self.assertEqual(COMMON.format_fallback_reason("hold_card"), "优先保留卡")
        self.assertEqual(COMMON.format_fallback_reason("catalog_SSR"), "SSR卡")
        self.assertEqual(COMMON.format_fallback_reason("normal_R"), "普通R卡")
        self.assertEqual(COMMON.format_fallback_reason("non_basic_SR"), "非基本SR卡")

    def test_common_failure_single_error_and_timeout_rate_limit(self):
        infos, warns, errors, debugs = [], [], [], []
        fake_logger = NS(info=infos.append, warning=warns.append, error=errors.append, debug=debugs.append)
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: np.zeros((16, 16, 3), dtype=np.uint8)))),
            )
        )
        with patch.object(COMMON, "logger", fake_logger), patch.object(COMMON, "save_debug_png", return_value=True):
            self.assertFalse(COMMON._hif_failure(ctx, "Node", "本战", "通信错误持续超过90秒未恢复"))
        self.assertEqual(len(errors), 1)
        self.assertIn("HIF安全停止: 本战，通信错误持续超过90秒未恢复；已保留当前培育现场", errors[0])
        self.assertTrue(any("已保存现场截图" in msg for msg in warns), warns)

        # _hif_timeout 读图异常限频且不拼出嵌套括号
        warns.clear()
        errors.clear()
        clock = [0.0]

        def fail_cap(_ctx):
            raise RuntimeError("adb disconnected")

        def advance(_ctx, sec, step=0.1):
            clock[0] += float(sec)
            return True

        old_grace = COMMON._hif_recovery.grace
        old_pending = COMMON._hif_recovery.pending
        try:
            COMMON._hif_recovery.grace = 0
            COMMON._hif_recovery.pending = None
            with patch.object(COMMON, "logger", fake_logger), \
                    patch.object(COMMON._hif_recovery, "now", side_effect=lambda: clock[0]), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=fail_cap), \
                    patch.object(COMMON, "wait_running", side_effect=advance), \
                    patch.object(COMMON, "_hif_failure", return_value=False):
                COMMON._hif_timeout(ctx, "Node", "操作前画面确认", "HIF第3天行动: 第3天行动按钮未就绪", timeout=35.0)
        finally:
            COMMON._hif_recovery.grace = old_grace
            COMMON._hif_recovery.pending = old_pending

        read_warns = [m for m in warns if "读取画面失败" in m]
        self.assertLessEqual(len(read_warns), 4, read_warns)
        self.assertTrue(any("期间省略" in m for m in read_warns), read_warns)
        start_warn = next(m for m in warns if "暂不操作，观察画面最多" in m)
        self.assertNotIn("HIF第3天行动", start_warn)
        self.assertNotIn("（（", start_warn)

    def test_entry_recovery_rect_retry_button_zero_box_and_date_act_failure(self):
        entry_mod = MODULES["entry_recovery"]
        clicks = []
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: NS(wait=lambda: (clicks.append((x, y)), NS(succeeded=True))[1])),
            )
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            entry_mod._click_argv_box(ctx, NS(box=_FakeMaaRect(100, 200, 40, 20)), delay=0.0)
            entry_mod._click_argv_box(ctx, NS(box=_FakeMaaRect(0, 0, 0, 0)), delay=0.0)
        self.assertEqual(clicks, [(120, 210)])

        # 本战2败退再挑战：Rect(360,1090,315,155) 经正规化 4 元组后在亮橙按钮帧通过，Rect(0,0,0,0) 拒点转结算
        frame = np.full((1280, 720, 3), 30, dtype=np.uint8)
        frame[1090:1245, 360:675] = (30, 140, 250)  # 亮橙启用态
        entry_mod.reset_history_session(reset_recall=True, reset_progress=True)
        try:
            infos, warns, overrides = [], [], []
            clicks.clear()
            retry_ctx = NS(
                tasker=NS(
                    stopping=False,
                    controller=NS(
                        post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                        post_click=lambda x, y: NS(wait=lambda: (clicks.append((x, y)), NS(succeeded=True))[1]),
                    ),
                ),
                run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
                get_node_data=lambda _n: {},
                override_next=lambda n, nxt: overrides.append((n, list(nxt))),
            )
            with patch.object(COMMON.time, "sleep", return_value=None), \
                    patch.object(entry_mod.ProduceHIF__ProduceCardsAuto, "_load_hif_battle_skip", return_value=False), \
                    patch.object(entry_mod.logger, "info", side_effect=infos.append), \
                    patch.object(entry_mod.logger, "warning", side_effect=warns.append):
                ok = entry_mod.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                    retry_ctx,
                    NS(
                        node_name="ProduceHIF__ProduceHIFDefeatRetry",
                        task_detail=NS(task_id=950),
                        box=_FakeMaaRect(360, 1090, 315, 155),
                    ),
                )
            self.assertTrue(ok)
            self.assertEqual(clicks, [(517, 1167)])
            self.assertTrue(any("已点击「再挑戦」（本局第1次自动再挑战）" in m for m in infos), infos)

            clicks.clear()
            warns.clear()
            overrides.clear()
            with patch.object(COMMON.time, "sleep", return_value=None), \
                    patch.object(entry_mod.ProduceHIF__ProduceCardsAuto, "_load_hif_battle_skip", return_value=False), \
                    patch.object(entry_mod.logger, "warning", side_effect=warns.append):
                ok_zero = entry_mod.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                    retry_ctx,
                    NS(
                        node_name="ProduceHIF__ProduceHIFDefeatRetry",
                        task_detail=NS(task_id=950),
                        box=_FakeMaaRect(0, 0, 0, 0),
                    ),
                )
            self.assertTrue(ok_zero)
            self.assertEqual(clicks, [])
            self.assertTrue(any("已置灰不可用" in m and "「終了」" in m for m in warns), warns)
            self.assertTrue(overrides and "ProduceHIF__ProduceHIFDefeatEnd" in overrides[-1][1])
        finally:
            entry_mod.reset_history_session(reset_recall=True, reset_progress=True)

        # 跨日恢复 act() 失败立即返回步骤失败，不误报 180 秒超时
        date_ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            ),
            run_recognition=lambda node, _img: NS(hit=(node == "ProduceHIF__DateChanged"), box=_FakeMaaRect(10, 20, 30, 40)),
            run_action=lambda _node, _box: NS(success=False),
            get_node_data=lambda _n: {"next": []},
        )
        with hif_patch("_hif_failure", return_value=False) as fail_mock, \
                hif_patch("_hif_network_dialog_possible", return_value=False), \
                hif_patch("_hif_date_screen", return_value=("ProduceHIF__DateChanged", NS(hit=True, box=_FakeMaaRect(10, 20, 30, 40)))):
            res = entry_mod.ProduceHIF__DateRecoverAuto().run(
                date_ctx, NS(node_name="ProduceHIF__DateRecover", task_detail=NS(task_id=951))
            )
        self.assertFalse(res)
        fail_mock.assert_called_once()
        self.assertNotIn("180秒", fail_mock.call_args.args[-1])
        self.assertIn("步骤执行失败", fail_mock.call_args.args[-1])

        # ProduceChangeResultAuto 兼容 FakeMaaRect 且异常日志使用「换卡」
        change_reco = entry_mod.ProduceHIF__ProduceChangeResultAuto()
        hit_ctx = NS(
            run_recognition=lambda *_a, **_k: NS(
                hit=True,
                filtered_results=[NS(text="にチェンジしました", score=0.95, box=_FakeMaaRect(80, 960, 260, 30))],
            )
        )
        self.assertEqual(change_reco.analyze(hit_ctx, NS(image=object())).box, [480, 150, 1, 1])
        change_warns = []
        err_ctx = NS(run_recognition=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("ocr err")))
        with patch.object(entry_mod.logger, "warning", side_effect=change_warns.append):
            self.assertIsNone(change_reco.analyze(err_ctx, NS(image=object())).box)
        self.assertEqual(len(change_warns), 1)
        self.assertIn("HIF换卡结果:", change_warns[0])
        self.assertNotIn("换牌", change_warns[0])
        self.assertNotIn("RuntimeError(", change_warns[0])

    def test_final_polish_rect_parity_and_nonbattle_edge_guards(self):
        import types

        class _FakePoint:
            def __init__(self, x: int, y: int):
                self.x = x
                self.y = y

        class _FakeAttrOnlyRect:
            def __init__(self, x: int, y: int, w: int, h: int):
                self.x = x
                self.y = y
                self.w = w
                self.h = h

        # 1) AST-exec 自包含的 ProduceHideNotice._coerce_rect 与 common.coerce_box4 / coerce_coords 统一拒绝集
        hide_cls = _load_reco_class("ProduceHIF__ProduceHideNotice")
        bad_boxes = (
            None,
            True,
            False,
            "1234",
            b"1234",
            bytearray(b"1234"),
            memoryview(b"1234"),
            types.MappingProxyType({0: 1, 1: 2, 2: 3, 3: 4}),
            {1, 2, 3, 4},
            frozenset({1, 2, 3, 4}),
            ("10", "20", "30", "40"),
            (float("inf"), 20, 30, 40),
            (float("-inf"), 20, 30, 40),
            (float("nan"), 20, 30, 40),
            (np.bool_(True), 20, 30, 40),
            np.zeros((2, 2), dtype=np.int32),
            np.array(42),
            _FakeMaaRect(0, 0, 0, 0),
        )
        for bad in bad_boxes:
            with self.subTest(bad=repr(bad)):
                self.assertIsNone(hide_cls._coerce_rect(bad))
                self.assertIsNone(COMMON.coerce_box4(bad))
        self.assertEqual(hide_cls._coerce_rect(_FakeMaaRect(10, 20, 30, 40)), (10, 20, 30, 40))
        self.assertEqual(hide_cls._coerce_rect(np.array([10, 20, 30, 40], dtype=np.int32)), (10, 20, 30, 40))

        # 2) common.coerce_coords: FakePoint 回退、min_len 边界、cap=max(4, min_len) 与拒绝集
        self.assertEqual(COMMON.coerce_coords(_FakePoint(10, 20)), (10, 20))
        self.assertIsNone(COMMON.coerce_coords(_FakePoint(10, 20), min_len=3))
        self.assertIsNone(COMMON.coerce_coords((10, 20), min_len=0))
        self.assertIsNone(COMMON.coerce_coords((10, 20), min_len=-1))
        self.assertIsNone(COMMON.coerce_coords((10, 20), min_len=True))
        self.assertEqual(COMMON.coerce_coords((1, 2, 3, 4, 5), min_len=5), (1, 2, 3, 4, 5))
        self.assertIsNone(COMMON.coerce_coords((1, 2, 3, 4, 5), min_len=2))
        for bad_c in ({1, 2, 3, 4}, frozenset({1, 2}), memoryview(b"1234"), (float("inf"), 2)):
            self.assertIsNone(COMMON.coerce_coords(bad_c), repr(bad_c))

        # 3) deck/shop/drinks 无重复私有 helper
        for mod_name in ("deck", "shop", "drinks"):
            self.assertFalse(hasattr(MODULES[mod_name], "_coerce_box4"), mod_name)
        for mod_name in ("deck", "shop"):
            self.assertFalse(hasattr(MODULES[mod_name], "_format_custom_card_name"), mod_name)

        # 4) deck._click_box_center 零框/None 安全跳过；mid_events._box_center 兼容纯属性 mock
        clicks = []
        click_ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: NS(wait=lambda: (clicks.append((x, y)), NS(succeeded=True))[1])),
            )
        )
        del_act = MODULES["deck"].ProduceHIF__ProduceHIFCardDeleteAuto()
        with patch.object(COMMON.time, "sleep", return_value=None):
            del_act._click_box_center(click_ctx, _FakeMaaRect(0, 0, 0, 0))
            del_act._click_box_center(click_ctx, None)
            del_act._click_box_center(click_ctx, _FakeAttrOnlyRect(100, 200, 40, 20))
        self.assertEqual(clicks, [(120, 210)])
        self.assertEqual(MODULES["mid_events"]._box_center(_FakeAttrOnlyRect(100, 200, 40, 20)), (120, 210))

        # 5) drinks._page_headers 与 _keep_after_submit_state 拦截零框假命中 b[1] < 180 / 240
        drink_act = MODULES["drinks"].ProduceHIF__ProduceHIFKeepDrinkAuto()
        zero_ocr_ctx = NS(
            run_recognition=lambda *_a, **_k: NS(
                hit=True,
                filtered_results=[
                    NS(text="受け取ったPドリンク", box=_FakeMaaRect(0, 0, 0, 0)),
                    NS(text="Pドリンク所持上限", box=_FakeMaaRect(0, 0, 0, 0)),
                    NS(text="HIF本戦", box=_FakeMaaRect(0, 0, 0, 0)),
                ],
            )
        )
        self.assertEqual(drink_act._page_headers(zero_ocr_ctx, object()), {})
        self.assertEqual(drink_act._keep_after_submit_state(zero_ocr_ctx, object()), ("unknown", None))

        # 6) shop._cur_card_custom_label 空串守卫 + 保留强化卡 + + [定制N]
        custom_act = MODULES["shop"].ProduceHIF__ProduceHIFCardCustomAuto()
        custom_act._cur_card = ""
        custom_act._option_counts = {0: 2}
        self.assertEqual(custom_act._cur_card_custom_label(), "")
        custom_act._cur_card = "精神統一+"
        self.assertEqual(custom_act._cur_card_custom_label(), "精神統一+[定制2]")

        # 7) entry_recovery: 已点击「再挑戦」在 _click_argv_box 成功后输出，失败不输出
        entry_mod = MODULES["entry_recovery"]
        frame = np.full((1280, 720, 3), 30, dtype=np.uint8)
        frame[1090:1245, 360:675] = (30, 140, 250)
        entry_mod.reset_history_session(reset_recall=True, reset_progress=True)
        try:
            order = []
            retry_ctx = NS(
                tasker=NS(
                    stopping=False,
                    controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame))),
                ),
                run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
                get_node_data=lambda _n: {},
                override_next=lambda *_a: None,
            )
            with patch.object(entry_mod.ProduceHIF__ProduceCardsAuto, "_load_hif_battle_skip", return_value=False), \
                    patch.object(entry_mod, "_click_argv_box", side_effect=lambda *_a, **_k: (order.append("click"), True)[1]), \
                    patch.object(entry_mod.logger, "info", side_effect=lambda m: order.append(("log", m))):
                entry_mod.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                    retry_ctx,
                    NS(node_name="ProduceHIF__ProduceHIFDefeatRetry", task_detail=NS(task_id=952), box=_FakeMaaRect(360, 1090, 315, 155)),
                )
            click_idx = order.index("click")
            log_indices = [i for i, item in enumerate(order) if isinstance(item, tuple) and "已点击「再挑戦」" in item[1]]
            self.assertEqual(len(log_indices), 1)
            self.assertGreater(log_indices[0], click_idx)

            fail_logs = []
            with patch.object(entry_mod.ProduceHIF__ProduceCardsAuto, "_load_hif_battle_skip", return_value=False), \
                    patch.object(entry_mod, "_click_argv_box", return_value=False), \
                    patch.object(entry_mod.logger, "info", side_effect=fail_logs.append):
                entry_mod.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                    retry_ctx,
                    NS(node_name="ProduceHIF__ProduceHIFDefeatRetry", task_detail=NS(task_id=952), box=_FakeMaaRect(360, 1090, 315, 155)),
                )
            self.assertFalse(any("已点击「再挑戦」" in m for m in fail_logs), fail_logs)
        finally:
            entry_mod.reset_history_session(reset_recall=True, reset_progress=True)


if __name__ == "__main__":
    unittest.main()
