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


if __name__ == "__main__":
    unittest.main()
