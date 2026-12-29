from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from extensions.hif import run_history
from test_hif_behavior import COMMON, MODULES, PRODUCE, ROOT

ENTRY = MODULES["entry_recovery"]
SCHEDULE = MODULES["schedule"]
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"


def _read_content_json(rel: str) -> dict:
    return json.loads((CONTENT_ROOT / rel).read_text(encoding="utf-8"))


class HifRunCountProgressAndUpsertTests(unittest.TestCase):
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

    def _make_context(
        self,
        *,
        loop_max_hit: int | None = 3,
        defeat_policy: int = 3,
        profession_hit: int = 2,
        rechallenge_threshold: int = 700000,
        frame: np.ndarray | None = None,
        run_recognition=None,
        stopping: bool = False,
    ):
        progress_calls: list[tuple[str, dict]] = []
        clicks: list[tuple[int, int]] = []
        overrides: list[tuple[str, list[str]]] = []
        img = frame if frame is not None else np.zeros((1280, 720, 3), dtype=np.uint8)

        def get_node_data(name: str):
            if name == "ProduceHIF__ProduceLoop":
                return {} if loop_max_hit is None else {"max_hit": loop_max_hit}
            if name == "ProduceHIF__ProduceHIFProfessionFlag":
                return {"max_hit": profession_hit}
            if name == "ProduceHIF__ProduceHIFFinalDefeatPolicyFlag":
                return {"max_hit": defeat_policy}
            if name == "ProduceHIF__ProduceHIFReChallengeFlag":
                return {"max_hit": rechallenge_threshold}
            return {}

        def run_task(entry: str, pipeline_override=None):
            progress_calls.append((entry, pipeline_override))
            return NS(status=NS(succeeded=True))

        tasker = NS(
            stopping=stopping,
            controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: img)),
                post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
            ),
        )
        ctx = NS(
            tasker=tasker,
            get_node_data=get_node_data,
            run_task=run_task,
            run_recognition=run_recognition or (lambda *_a, **_k: NS(hit=False, filtered_results=[])),
            clear_hit_count=lambda _n: None,
            override_next=lambda node, nxt: overrides.append((node, nxt)),
        )
        return ctx, progress_calls, clicks, overrides

    def test_finite_three_rounds_countdown_3_2_1_0_and_cross_task_reset(self):
        ctx, progress_calls, _, _ = self._make_context(loop_max_hit=3, defeat_policy=3)
        info_logs: list[str] = []
        debug_logs: list[str] = []

        with patch.object(ENTRY.logger, "info", side_effect=info_logs.append), \
                patch.object(ENTRY.logger, "debug", side_effect=debug_logs.append):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3001))
            )
            run1_id = ENTRY.get_active_run().run_id
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=3001))
            )

            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3001))
            )
            run2_id = ENTRY.get_active_run().run_id
            ENTRY.ProduceHIF__ProduceHIFFailedMarkAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFFailedFlag", task_detail=NS(task_id=3001))
            )
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceBackHome", task_detail=NS(task_id=3001))
            )

            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3001))
            )
            run3_id = ENTRY.get_active_run().run_id
            ENTRY.get_active_run().set_outcome("exam2_fail")
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFMainScreenFlag", task_detail=NS(task_id=3001))
            )

        self.assertEqual(len(progress_calls), 3)
        expected = [
            (run1_id, 1, 3, 2, "win"),
            (run2_id, 2, 3, 1, "exam1_fail"),
            (run3_id, 3, 3, 0, "exam2_fail"),
        ]
        for (node, override), (rid, completed, total, remaining, outcome) in zip(progress_calls, expected):
            self.assertEqual(node, "ProduceHIF__ProduceRoundProgress")
            focus = override["ProduceHIF__ProduceRoundProgress"]["focus"]
            self.assertEqual(
                focus["Node.Action.Succeeded"],
                f"[color:LimeGreen]HIF本战进度：已完成第 {completed}/{total} 局，剩余 {remaining} 局[/color]",
            )
            self.assertEqual(
                focus["hif_round_progress"],
                {
                    "run_id": rid,
                    "completed": completed,
                    "total": total,
                    "remaining": remaining,
                    "infinite": False,
                    "outcome": outcome,
                },
            )
            progress_text = f"HIF培育次数: 已完成第 {completed}/{total} 局，剩余 {remaining} 局"
            self.assertIn(progress_text, debug_logs)
            self.assertNotIn(progress_text, info_logs)

        ctx2, progress_calls2, _, _ = self._make_context(loop_max_hit=2)
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
            ctx2, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3002))
        )
        self.assertEqual(ENTRY.get_round_progress_state().completed, 0)
        ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
            ctx2, NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=3002))
        )
        self.assertEqual(len(progress_calls2), 1)
        payload2 = progress_calls2[0][1]["ProduceHIF__ProduceRoundProgress"]["focus"]["hif_round_progress"]
        self.assertEqual(payload2["completed"], 1)
        self.assertEqual(payload2["total"], 2)
        self.assertEqual(payload2["remaining"], 1)

    def test_infinite_uint32_max_and_omitted_max_hit(self):
        for case_name, max_hit_val in (("uint32_max", 4294967295), ("omitted_none", None), ("zero", 0)):
            with self.subTest(case=case_name):
                ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
                ctx, progress_calls, _, _ = self._make_context(loop_max_hit=max_hit_val)
                info_logs: list[str] = []
                debug_logs: list[str] = []
                with patch.object(ENTRY.logger, "info", side_effect=info_logs.append), \
                        patch.object(ENTRY.logger, "debug", side_effect=debug_logs.append):
                    for round_idx in (1, 2):
                        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                            ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3100))
                        )
                        ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                            ctx, NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=3100))
                        )
                        progress_text = f"HIF培育次数: 已完成第 {round_idx} 局（无限循环）"
                        self.assertIn(progress_text, debug_logs)
                        self.assertNotIn(progress_text, info_logs)

                self.assertEqual(len(progress_calls), 2)
                for idx, (node, override) in enumerate(progress_calls, 1):
                    self.assertEqual(node, "ProduceHIF__ProduceRoundProgress")
                    focus = override["ProduceHIF__ProduceRoundProgress"]["focus"]
                    self.assertEqual(
                        focus["Node.Action.Succeeded"],
                        f"[color:LimeGreen]HIF本战进度：已完成第 {idx} 局（无限循环）[/color]",
                    )
                    payload = focus["hif_round_progress"]
                    self.assertEqual(payload["completed"], idx)
                    self.assertEqual(payload["total"], 0)
                    self.assertEqual(payload["remaining"], -1)
                    self.assertTrue(payload["infinite"])
                    self.assertEqual(payload["outcome"], "win")

    def test_exam1_and_exam2_rechallenge_retries_do_not_decrement(self):
        bright_frame = np.full((1280, 720, 3), 40, dtype=np.uint8)
        bright_frame[1120:1170, 400:540] = 245

        def run_rec(node, _img, pipeline_override=None):
            if node != "ProduceHIF__ProduceRecognitionScore" or not pipeline_override:
                return NS(hit=False, filtered_results=[])
            roi = pipeline_override[node]["roi"]
            if roi == SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.ROUND1_ROI:
                return NS(hit=True, filtered_results=[NS(text="ラウンド1結果", box=[20, 80, 260, 42], score=0.98)])
            if roi == [0, 240, 720, 710]:
                return NS(
                    hit=True,
                    filtered_results=[
                        NS(text="520,000", box=[360, 480, 140, 36], score=0.98),
                        NS(text="ログ", box=[610, 480, 60, 36], score=0.99),
                    ],
                )
            if roi == SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.RECHALLENGE_COUNT_ROI:
                return NS(hit=True, filtered_results=[NS(text="あと1回", box=[50, 1060, 80, 30], score=0.95)])
            if roi == ENTRY._RETRY_COUNT_ROI:
                return NS(hit=True, filtered_results=[NS(text="あと1回", box=[350, 1055, 90, 30], score=0.95)])
            return NS(hit=False, filtered_results=[])

        ctx, progress_calls, clicks, _ = self._make_context(
            loop_max_hit=3,
            defeat_policy=2,
            rechallenge_threshold=700000,
            frame=bright_frame,
            run_recognition=run_rec,
        )

        with patch.object(COMMON.time, "sleep", return_value=None):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3200))
            )
            SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFReChallengeFlag", task_detail=NS(task_id=3200))
            )
            self.assertEqual(clicks, [SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.RE_CHALLENGE_POS])
            self.assertFalse(ENTRY.get_active_run().finalized)
            self.assertEqual(progress_calls, [])
            self.assertEqual(ENTRY.get_round_progress_state().completed, 0)

            ENTRY.ProduceHIF__ProduceHIFDefeatObserveAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFFinalDefeat", task_detail=NS(task_id=3200), box=[300, 1100, 120, 40])
            )
            ENTRY.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFDefeatRetry", task_detail=NS(task_id=3200), box=[400, 1120, 140, 50])
            )
            self.assertEqual(ENTRY.get_active_run().exam2_retries, 1)
            self.assertIsNone(ENTRY.get_active_run().outcome)
            self.assertEqual(progress_calls, [])
            self.assertEqual(ENTRY.get_round_progress_state().completed, 0)

            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=3200))
            )

        self.assertEqual(len(progress_calls), 1)
        payload = progress_calls[0][1]["ProduceHIF__ProduceRoundProgress"]["focus"]["hif_round_progress"]
        self.assertEqual(payload["completed"], 1)
        self.assertEqual(payload["total"], 3)
        self.assertEqual(payload["remaining"], 2)
        self.assertEqual(payload["outcome"], "win")

    def test_manual_stop_never_decrements_progress(self):
        ctx, progress_calls, _, _ = self._make_context(loop_max_hit=3)
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
            ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3300))
        )
        entry_argv = NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=3300))
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(ctx, entry_argv)

        ctx.tasker.stopping = True
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(ctx, entry_argv)
        self.assertEqual(progress_calls, [])
        self.assertEqual(ENTRY.get_round_progress_state().completed, 0)

        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["outcome"], "stopped")

        tracker = run_history.RoundProgressTracker()
        self.assertIsNone(tracker.record_completion(task_id=1, run_id="r-stop", outcome="stopped", max_hit=3))
        self.assertIsNone(tracker.record_completion(task_id=1, run_id="r-err", outcome="error", max_hit=3))
        self.assertEqual(tracker.completed, 0)

    def test_duplicate_flush_and_same_run_id_never_double_decrement(self):
        ctx, progress_calls, _, _ = self._make_context(loop_max_hit=4)
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
            ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3400))
        )
        run_id = ENTRY.get_active_run().run_id

        for node in (
            "ProduceHIF__ProduceHIFFinishedFlag",
            "ProduceHIF__ProduceBackHome",
            "ProduceHIF__ProduceHIFMainScreenRecord",
            "ProduceHIF__ProduceHIFMainScreenFlag",
        ):
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name=node, task_detail=NS(task_id=3400))
            )

        self.assertEqual(len(progress_calls), 1)
        self.assertEqual(ENTRY.get_round_progress_state().completed, 1)

        self.assertIsNone(
            ENTRY._emit_round_progress(
                ctx,
                NS(node_name="ProduceHIF__ProduceBackHome", task_detail=NS(task_id=3400)),
                {"run_id": run_id, "outcome": "win"},
            )
        )
        self.assertEqual(len(progress_calls), 1)
        self.assertEqual(ENTRY.get_round_progress_state().completed, 1)

    def test_final_rating_precapture_upserts_immediately_and_final_flush_updates_in_place_without_double_count(self):
        import cv2 as real_cv2

        eval_frame = np.full((1280, 720, 3), 180, dtype=np.uint8)
        home_or_finish_frame = np.full((1280, 720, 3), 25, dtype=np.uint8)
        current_frame = {"img": eval_frame}

        def run_rec(node, _img, pipeline_override=None):
            if node != "ProduceHIF__ProduceRecognitionScore" or not pipeline_override:
                return NS(hit=False, filtered_results=[])
            roi = pipeline_override[node]["roi"]
            if roi == ENTRY._FINAL_EVAL_HEADING_ROI:
                return NS(hit=True, filtered_results=[NS(text="最終プロデュース評価", box=[160, 165, 400, 42], score=0.98)])
            if roi == [175, 800, 370, 115]:
                return NS(hit=True, filtered_results=[NS(text="21,206", box=[260, 840, 180, 50], score=0.99)])
            if roi == [165, 310, 390, 420]:
                return NS(hit=True, filtered_results=[NS(text="SSS", box=[250, 460, 140, 140], score=0.97)])
            return NS(hit=False, filtered_results=[])

        ctx, progress_calls, clicks, _ = self._make_context(
            loop_max_hit=3,
            defeat_policy=3,
            frame=eval_frame,
            run_recognition=run_rec,
        )
        ctx.tasker.controller.post_screencap = lambda: NS(wait=lambda: NS(get=lambda: current_frame["img"]))

        with patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(run_history, "cv2", real_cv2), \
                patch.object(ENTRY.run_history, "cv2", real_cv2):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3500))
            )
            ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=3500))
            )
            ENTRY.get_active_run().set_outcome("exam2_fail")
            run_id = ENTRY.get_active_run().run_id

            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx,
                NS(
                    node_name="ProduceHIF__ProduceHIFDefeatFinalRatingFlag",
                    task_detail=NS(task_id=3500),
                    box=[120, 560, 480, 200],
                ),
            )
            run = ENTRY.get_active_run()
            self.assertFalse(run.finalized)
            self.assertTrue(run.checkpoint_saved)
            self.assertEqual(progress_calls, [])
            self.assertEqual(clicks, [(360, 660)])

            mid_loaded = run_history.load_run_history(root=Path(self._tmp.name))
            self.assertEqual(len(mid_loaded), 1)
            self.assertEqual(mid_loaded[0]["run_id"], run_id)
            self.assertEqual(mid_loaded[0]["outcome"], "exam2_fail")
            self.assertEqual(mid_loaded[0]["rank"], "SSS")
            self.assertEqual(mid_loaded[0]["final_score"], 21206)
            shot_rel = mid_loaded[0]["finish_screenshot"]
            self.assertIsNotNone(shot_rel)
            shot_path = Path(self._tmp.name) / "data" / "hif" / shot_rel
            self.assertTrue(shot_path.is_file())
            eval_shot_bytes = shot_path.read_bytes()

            current_frame["img"] = home_or_finish_frame
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx,
                NS(node_name="ProduceHIF__ProduceHIFFinalDefeatHome", task_detail=NS(task_id=3500)),
            )

            self.assertTrue(run.finalized)
            self.assertEqual(len(progress_calls), 1)
            payload = progress_calls[0][1]["ProduceHIF__ProduceRoundProgress"]["focus"]["hif_round_progress"]
            self.assertEqual(payload["run_id"], run_id)
            self.assertEqual(payload["completed"], 1)
            self.assertEqual(payload["total"], 3)
            self.assertEqual(payload["remaining"], 2)
            self.assertEqual(payload["outcome"], "exam2_fail")

            final_loaded = run_history.load_run_history(root=Path(self._tmp.name))
            self.assertEqual(len(final_loaded), 1)
            self.assertEqual(final_loaded[0]["run_id"], run_id)
            self.assertEqual(final_loaded[0]["rank"], "SSS")
            self.assertEqual(final_loaded[0]["final_score"], 21206)
            self.assertEqual(final_loaded[0]["finish_screenshot"], shot_rel)
            self.assertEqual(shot_path.read_bytes(), eval_shot_bytes)

            current_frame["img"] = eval_frame
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3500))
            )
            ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=3500))
            )
            run2_id = ENTRY.get_active_run().run_id
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx,
                NS(
                    node_name="ProduceHIF__ProduceHIFFinalRatingFlag",
                    task_detail=NS(task_id=3500),
                    box=[120, 560, 480, 200],
                ),
            )
            ctx.tasker.stopping = True
            ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=3500))
            )

        after_stop_loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(after_stop_loaded), 2)
        self.assertEqual(after_stop_loaded[1]["run_id"], run2_id)
        self.assertEqual(after_stop_loaded[1]["outcome"], "win")
        self.assertEqual(after_stop_loaded[1]["rank"], "SSS")
        self.assertEqual(after_stop_loaded[1]["final_score"], 21206)
        self.assertIsNotNone(after_stop_loaded[1]["finish_screenshot"])
        self.assertEqual(len(progress_calls), 1)
        self.assertEqual(ENTRY.get_round_progress_state().completed, 1)

        ctx.tasker.stopping = False
        current_frame["img"] = eval_frame
        with patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(run_history, "cv2", real_cv2), \
                patch.object(ENTRY.run_history, "cv2", real_cv2):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=3500))
            )
            run3_id = ENTRY.get_active_run().run_id
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx,
                NS(
                    node_name="ProduceHIF__ProduceHIFFinalRatingFlag",
                    task_detail=NS(task_id=3500),
                    box=[120, 560, 480, 200],
                ),
            )
            shot3_rel = run_history.load_run_history(root=Path(self._tmp.name))[-1]["finish_screenshot"]
            shot3_path = Path(self._tmp.name) / "data" / "hif" / shot3_rel
            shot3_bytes = shot3_path.read_bytes()

            current_frame["img"] = home_or_finish_frame
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=3500))
            )
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceBackHome", task_detail=NS(task_id=3500))
            )

        loaded3 = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded3), 3)
        self.assertEqual(loaded3[2]["run_id"], run3_id)
        self.assertEqual(loaded3[2]["outcome"], "win")
        self.assertEqual(loaded3[2]["rank"], "SSS")
        self.assertEqual(loaded3[2]["final_score"], 21206)
        self.assertEqual(loaded3[2]["finish_screenshot"], shot3_rel)
        self.assertEqual(shot3_path.read_bytes(), shot3_bytes)
        self.assertEqual(len(progress_calls), 2)
        self.assertEqual(ENTRY.get_round_progress_state().completed, 2)

    def test_defeat_subgraph_jumpback_leaves_never_escape_to_entry(self):
        hif = _read_content_json("resource/base/pipeline/HIF.json")

        for leaf in (
            "ProduceHIF__ProduceHIFDefeatFinalRatingFlag",
            "ProduceHIF__ProduceHIFDefeatPhotoMemoryFlag",
            "ProduceHIF__ProduceHIFDefeatGenerate",
        ):
            self.assertIn(leaf, hif)
            self.assertNotIn("next", hif[leaf], leaf)
            self.assertEqual(hif[leaf]["on_error"], ["ProduceHIF__DateRequested"], leaf)

        self.assertEqual(
            hif["ProduceHIF__ProduceHIFDefeatFinalRatingFlag"]["recognition"]["param"]["custom_recognition"],
            "ProduceHIF__ProduceHIFFinalRatingFlagAuto",
        )
        self.assertEqual(
            hif["ProduceHIF__ProduceHIFDefeatFinalRatingFlag"]["action"]["param"]["custom_action"],
            "ProduceHIF__ProduceHIFRecordHistoryAuto",
        )
        self.assertEqual(
            hif["ProduceHIF__ProduceHIFDefeatPhotoMemoryFlag"]["recognition"]["param"]["custom_recognition"],
            "ProduceHIF__ProduceHIFPhotoMemoryFlagAuto",
        )
        self.assertEqual(
            hif["ProduceHIF__ProduceHIFDefeatPhotoMemoryFlag"]["action"]["param"]["custom_action"],
            "ProduceHIF__ProduceHIFClickRecoBoxAuto",
        )

        self.assertNotIn("ProduceHIF__ProduceHIFFinalBonus", hif)
        self.assertNotIn("スター性獲得", json.dumps(hif, ensure_ascii=False))
        retry_prompt_next = hif["ProduceHIF__ProduceHIFRetryPrompt"]["next"]
        self.assertIn("ProduceHIF__ProduceHIFDefeatRetry", retry_prompt_next)
        self.assertIn("ProduceHIF__ProduceHIFDefeatEnd", retry_prompt_next)
        self.assertIn("ProduceHIF__ProduceHIFDefeatStop", retry_prompt_next)
        self.assertNotIn("ProduceHIF__ProduceHIFFailedStop", retry_prompt_next)

        for parent in (
            "ProduceHIF__ProduceHIFFinalDefeat",
            "ProduceHIF__ProduceHIFDefeatEnd",
            "ProduceHIF__ProduceHIFDefeatStop",
        ):
            nxt = hif[parent]["next"]
            self.assertIn("[JumpBack]ProduceHIF__ProduceHIFDefeatFinalRatingFlag", nxt, parent)
            self.assertIn("[JumpBack]ProduceHIF__ProduceHIFDefeatPhotoMemoryFlag", nxt, parent)
            self.assertIn("[JumpBack]ProduceHIF__ProduceHIFDefeatGenerate", nxt, parent)
            self.assertIn("ProduceHIF__ProduceHIFDefeatFinishedFlag", nxt, parent)
            self.assertIn("ProduceHIF__ProduceHIFDefeatFinished", nxt, parent)
            self.assertIn("ProduceHIF__ProduceHIFFinalDefeatHome", nxt, parent)
            self.assertNotIn("ProduceHIF__ProduceHIFFinalBonus", nxt, parent)
            self.assertNotIn("[JumpBack]ProduceHIF__ProduceHIFFinalRatingFlag", nxt, parent)
            self.assertNotIn("[JumpBack]ProduceHIF__ProduceHIFPhotoMemoryFlag", nxt, parent)
            self.assertNotIn("ProduceHIF__ProduceEntryHIF", nxt, parent)
            self.assertNotIn("ProduceHIF__ProduceBackHome", nxt, parent)
            self.assertNotIn("ProduceHIF__ProduceLoop", nxt, parent)

            for edge in nxt:
                if not isinstance(edge, str) or not edge.startswith("[JumpBack]"):
                    continue
                target_name = edge[len("[JumpBack]"):]
                target_next = hif[target_name].get("next") or []
                self.assertNotIn("ProduceHIF__ProduceEntryHIF", target_next, f"{parent} -> {edge}")

        self.assertIn("ProduceHIF__ProduceHIFDefeatFinished", hif["ProduceHIF__ProduceHIFDefeatFinishedFlag"]["next"])
        defeat_finished_next = hif["ProduceHIF__ProduceHIFDefeatFinished"]["next"]
        self.assertIn("ProduceHIF__ProduceHIFFinalDefeatHome", defeat_finished_next)
        self.assertNotIn("ProduceHIF__ProduceEntryHIF", defeat_finished_next)
        self.assertNotIn("ProduceHIF__ProduceBackHome", defeat_finished_next)
        self.assertNotIn("ProduceHIF__ProduceLoop", defeat_finished_next)
        self.assertEqual(hif["ProduceHIF__ProduceHIFFinalDefeatHome"]["next"], ["ProduceHIF__ProduceHIFFinalDefeatStop"])
        self.assertEqual(hif["ProduceHIF__ProduceHIFFinalDefeatStop"]["action"]["type"], "StopTask")

    def test_count_schema_regex_sentinel_and_standalone_run_history_upsert(self):
        produce_hif = _read_content_json("tasks/produce_hif.json")
        self.assertEqual(len(produce_hif["task"][0]["option"]), 12)
        count_opt = produce_hif["option"]["HIF.培育次数"]
        pattern = re.compile(count_opt["inputs"][0]["verify"])
        for valid in ("1", "6", "10", "999", "∞"):
            self.assertRegex(valid, pattern, valid)
        for invalid in ("", "0", "-1", "01", "1000", "abc", "∞1"):
            self.assertNotRegex(invalid, pattern, invalid)

        hif = _read_content_json("resource/base/pipeline/HIF.json")
        self.assertNotIn("max_hit", hif["ProduceHIF__ProduceLoop"])
        sentinel = hif["ProduceHIF__ProduceRoundProgress"]
        self.assertEqual(sentinel["recognition"], "DirectHit")
        self.assertEqual(sentinel["action"], "DoNothing")
        self.assertNotIn("enabled", sentinel)

        code = (
            "import sys, tempfile; from pathlib import Path; sys.modules['maa'] = None; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            "from extensions.hif import run_history; "
            "t = run_history.RoundProgressTracker(); "
            "ev = t.record_completion(task_id=1, run_id='r1', outcome='win', max_hit=4294967295); "
            "assert ev['payload']['infinite'] is True and ev['payload']['remaining'] == -1; "
            "assert t.record_completion(task_id=1, run_id='r1', outcome='win', max_hit=4294967295) is None; "
            "d = tempfile.TemporaryDirectory(); root = Path(d.name); "
            "run_history.upsert_run_record({'run_id': 'u1', 'outcome': 'win', 'rank': 'SSS', "
            "'final_score': 21206, 'finish_screenshot': 'screenshots/u1.png'}, root=root); "
            "run_history.upsert_run_record({'run_id': 'u1', 'outcome': 'exam2_fail', 'duration_sec': 123.4}, root=root); "
            "rows = run_history.load_run_history(root=root); "
            "assert len(rows) == 1 and rows[0]['rank'] == 'SSS' and rows[0]['final_score'] == 21206 "
            "and rows[0]['finish_screenshot'] == 'screenshots/u1.png' and rows[0]['outcome'] == 'exam2_fail'; "
            "d.cleanup()"
        )
        subprocess.run([sys.executable, "-B", "-c", code], check=True)

    def test_headless_round_progress_logs_info_without_run_task(self):
        ctx = NS(get_node_data=lambda name: {"max_hit": 2} if name == "ProduceHIF__ProduceLoop" else {})
        info_logs: list[str] = []
        debug_logs: list[str] = []

        with patch.object(ENTRY.logger, "info", side_effect=info_logs.append), \
                patch.object(ENTRY.logger, "debug", side_effect=debug_logs.append):
            payload = ENTRY._emit_round_progress(
                ctx,
                NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=3600)),
                {"run_id": "headless-1", "outcome": "win"},
            )

        self.assertIsNotNone(payload)
        self.assertEqual(info_logs, ["HIF培育次数: 已完成第 1/2 局，剩余 1 局"])
        self.assertEqual(debug_logs, [])

    def test_skip_preparation_requires_not_on_home_screen(self):
        hif = _read_content_json("resource/base/pipeline/HIF.json")
        skip = hif["ProduceHIF__ProduceSkipPreparation"]
        home = hif["ProduceHIF__ProduceHomeFlag"]

        self.assertIs(skip["enabled"], False)
        self.assertEqual(skip["max_hit"], 1)
        self.assertIs(skip["inverse"], True)
        self.assertEqual(skip["recognition"], home["recognition"])
        self.assertEqual(skip["recognition"]["type"], "TemplateMatch")
        self.assertIn("home.png", skip["recognition"]["param"]["template"])
        self.assertEqual(skip["action"], {"type": "DoNothing", "param": {}})
        self.assertEqual(skip["next"], ["ProduceHIF__ProduceEntryFlag"])


if __name__ == "__main__":
    unittest.main()
