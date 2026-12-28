"""HIF 轻量战绩采集引擎、容量滚动裁剪、统计聚合、三态选拔回忆与本战2败退联动测试。"""
from __future__ import annotations

import ast
import csv
import io
import json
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


def _make_record(
    index: int,
    *,
    profession: str = "集中",
    outcome: str = "win",
    rank: str | None = "SS+",
    final_score: int | None = 15000,
    exam1_score: int | None = 720000,
    exam1_retries: int = 0,
    exam2_score: int | None = 980000,
    exam2_retries: int = 0,
    duration_sec: float = 420.5,
    events: list | None = None,
    finish_screenshot: str | None = None,
) -> dict:
    return {
        "run_id": f"2026-12-28T08:00:{index % 60:02d}Z-{index:08x}",
        "started_at": "2026-12-28T08:00:00Z",
        "finished_at": "2026-12-28T08:07:00Z",
        "duration_sec": duration_sec,
        "profession": profession,
        "outcome": outcome,
        "rank": rank,
        "final_score": final_score,
        "exam1_score": exam1_score,
        "exam1_retries": exam1_retries,
        "exam2_score": exam2_score,
        "exam2_retries": exam2_retries,
        "events": events if events is not None else [{"kind": "card_swap", "detail": f"swap-{index}"}],
        "finish_screenshot": finish_screenshot,
    }


class RunHistoryStandaloneAndStorageTest(unittest.TestCase):
    def test_run_history_has_zero_maa_imports(self):
        source = (ROOT / "extensions/hif/run_history.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name == "maa" or alias.name.startswith("maa."), alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                self.assertFalse(module == "maa" or module.startswith("maa."), module)

        # 子进程隔离验证：完全屏蔽 maa 模块仍可正常导入并执行读写/聚合
        code = (
            "import sys; sys.modules['maa'] = None; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            "from extensions.hif import run_history; "
            "assert run_history.parse_rank_text('評価 SS＋') == 'SS+'; "
            "assert run_history.summarize_history([])['total_runs'] == 0"
        )
        subprocess.run([sys.executable, "-B", "-c", code], check=True)

    def test_atomic_write_read_and_corrupt_line_skipping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = run_history.resolve_history_path(root=root)
            self.assertEqual(path, root / "data" / "hif" / "run_history.jsonl")

            r1 = run_history.append_run_record(_make_record(1, final_score=14800, rank="SS"), root=root)
            self.assertTrue(path.is_file())
            self.assertEqual(r1["outcome"], "win")
            self.assertEqual(r1["rank"], "SS")
            # 目录内不应残留 .tmp 文件
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

            # 注入空行、损坏 JSON、非对象 JSON，验证只读容错跳过
            with open(path, "a", encoding="utf-8") as handle:
                handle.write("\n{corrupt json line\n[1, 2, 3]\n\"just-a-string\"\n")
            records, corrupt = run_history.load_run_history_with_stats(root=root)
            self.assertEqual(len(records), 1)
            self.assertEqual(corrupt, 3)
            self.assertEqual(records[0]["run_id"], r1["run_id"])

            # 再次追加时自动净化并保留有效记录
            r2 = run_history.append_run_record(_make_record(2, outcome="exam2_fail", rank="S+"), root=root)
            records2, corrupt2 = run_history.load_run_history_with_stats(root=root)
            self.assertEqual(corrupt2, 0)
            self.assertEqual([item["run_id"] for item in records2], [r1["run_id"], r2["run_id"]])
            self.assertEqual(len(run_history.load_run_history(root=root, limit=1)), 1)
            self.assertEqual(run_history.load_run_history(root=root, limit=1)[0]["run_id"], r2["run_id"])

    def test_fifo_pruning_by_record_limit_and_screenshot_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shots_dir = run_history.resolve_screenshots_dir(root=root)
            shots_dir.mkdir(parents=True, exist_ok=True)
            outside_file = root / "data" / "hif" / "keep_me.txt"
            outside_file.write_text("do-not-delete", encoding="utf-8")

            # 创建 5 条记录（上限 3 条），其中前 2 条将被 FIFO 淘汰并清理截图
            for idx in range(5):
                shot = shots_dir / f"run_{idx}.png"
                shot.write_bytes(b"png-bytes")
                run_history.append_run_record(
                    _make_record(idx, finish_screenshot=f"screenshots/run_{idx}.png"),
                    root=root,
                    max_records=3,
                )

            loaded = run_history.load_run_history(root=root)
            self.assertEqual(len(loaded), 3)
            self.assertEqual([r["finish_screenshot"] for r in loaded], [
                "screenshots/run_2.png",
                "screenshots/run_3.png",
                "screenshots/run_4.png",
            ])
            # 被淘汰的旧截图必须清理，保留记录的截图与越界文件完好
            self.assertFalse((shots_dir / "run_0.png").exists())
            self.assertFalse((shots_dir / "run_1.png").exists())
            self.assertTrue((shots_dir / "run_2.png").exists())
            self.assertTrue((shots_dir / "run_3.png").exists())
            self.assertTrue((shots_dir / "run_4.png").exists())
            self.assertTrue(outside_file.exists())

    def test_default_1000_record_and_2mib_byte_caps(self):
        self.assertEqual(run_history.MAX_RECORDS, 1000)
        self.assertEqual(run_history.MAX_FILE_BYTES, 2 * 1024 * 1024)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = run_history.resolve_history_path(root=root)
            path.parent.mkdir(parents=True, exist_ok=True)
            # 先预置 1000 条记录，验证追加第 1001 条后严格保持 1000 条且最旧的 index=0 被淘汰
            seed_lines = [
                json.dumps(run_history.normalize_record(_make_record(i)), ensure_ascii=False, separators=(",", ":"))
                for i in range(1000)
            ]
            path.write_text("\n".join(seed_lines) + "\n", encoding="utf-8")
            newest = run_history.append_run_record(_make_record(1000), root=root)
            loaded = run_history.load_run_history(root=root)
            self.assertEqual(len(loaded), 1000)
            self.assertEqual(loaded[0]["run_id"], _make_record(1)["run_id"])
            self.assertEqual(loaded[-1]["run_id"], newest["run_id"])

        # 字节数硬上限裁剪（触发字节上限而非条数上限，并清理淘汰截图）
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shots_dir = run_history.resolve_screenshots_dir(root=root)
            shots_dir.mkdir(parents=True, exist_ok=True)
            byte_cap = 2048
            for idx in range(10):
                shot = shots_dir / f"big_{idx}.png"
                shot.write_bytes(b"x")
                big_events = [{"kind": "card_swap", "detail": "X" * 120} for _ in range(3)]
                run_history.append_run_record(
                    _make_record(idx, events=big_events, finish_screenshot=f"screenshots/big_{idx}.png"),
                    root=root,
                    max_records=1000,
                    max_bytes=byte_cap,
                )
            path = run_history.resolve_history_path(root=root)
            self.assertLessEqual(path.stat().st_size, byte_cap)
            loaded = run_history.load_run_history(root=root)
            self.assertGreaterEqual(len(loaded), 1)
            self.assertLess(len(loaded), 10)
            self.assertFalse((shots_dir / "big_0.png").exists())
            self.assertTrue((shots_dir / "big_9.png").exists())

    def test_save_finish_screenshot_and_cv2_none_fallback(self):
        import cv2 as real_cv2

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "中文目录"
            frame = np.zeros((16, 16, 3), dtype=np.uint8)
            with patch.object(run_history, "cv2", real_cv2):
                rel = run_history.save_finish_screenshot(frame, "2026-12-28T08:00:00Z-abcd1234", root=root)
            self.assertIsNotNone(rel)
            self.assertTrue(rel.startswith("screenshots/"))
            saved = root / "data" / "hif" / rel
            self.assertTrue(saved.is_file())
            self.assertGreater(saved.stat().st_size, 0)
            with patch.object(run_history, "cv2", None):
                self.assertIsNone(run_history.save_finish_screenshot(frame, "id-no-cv2", root=root))

    def test_ocr_parsers_and_summarize_and_exports(self):
        self.assertEqual(run_history.parse_rank_text("評価 SS＋"), "SS+")
        self.assertEqual(run_history.parse_rank_text("SSS"), "SSS")
        self.assertEqual(run_history.parse_rank_text("S +"), "S+")
        self.assertIsNone(run_history.parse_rank_text("SCORE MEMORY TAP"))
        self.assertEqual(run_history.parse_score_text("最終評価 16,420 pt"), 16420)
        self.assertEqual(run_history.parse_score_text("最終評価16,420pt"), 16420)
        self.assertEqual(run_history.parse_score_text("2026/12/28 ７２５，０００"), 725000)

        parsed = run_history.parse_settlement_ocr(["プロデュース評価", "SS＋", "16,850", "完了する"])
        self.assertEqual(parsed, {"final_score": 16850, "rank": "SS+"})
        # 1 字符低评/噪点不得压过更高独立评级 SS+/SSS
        self.assertEqual(run_history.parse_settlement_ocr(["C", "SS+", "16,850"])["rank"], "SS+")
        self.assertEqual(run_history.parse_settlement_ocr(["S", "SS+", "16,850"])["rank"], "SS+")
        self.assertEqual(run_history.parse_settlement_ocr(["D", "SSS", "18,900"])["rank"], "SSS")
        # 无独立评级词时回退子串匹配，仍按最高评级优先
        self.assertEqual(run_history.parse_settlement_ocr(["ランクC", "最終評価 SS＋", "16,850"])["rank"], "SS+")

        records = [
            _make_record(1, profession="集中", outcome="win", rank="SS+", final_score=16500,
                         exam1_score=740000, exam1_retries=0, exam2_score=1020000, exam2_retries=0, duration_sec=400),
            _make_record(2, profession="集中", outcome="win", rank="SS", final_score=15500,
                         exam1_score=710000, exam1_retries=1, exam2_score=960000, exam2_retries=1, duration_sec=500),
            _make_record(3, profession="全力", outcome="exam2_fail", rank="S+", final_score=13000,
                         exam1_score=690000, exam1_retries=0, exam2_score=800000, exam2_retries=1, duration_sec=300),
            _make_record(4, profession="全力", outcome="stopped", rank=None, final_score=None,
                         exam1_score=None, exam1_retries=0, exam2_score=None, exam2_retries=0, duration_sec=100),
        ]
        summary = run_history.summarize_history(records)
        self.assertEqual(summary["total_runs"], 4)
        self.assertEqual(summary["win_count"], 2)
        self.assertAlmostEqual(summary["win_rate"], 0.5)
        self.assertEqual(summary["exam2_fail_count"], 1)
        self.assertEqual(summary["stopped_count"], 1)
        self.assertEqual(summary["final_score_max"], 16500)
        self.assertAlmostEqual(summary["final_score_avg"], 15000.0)
        self.assertEqual(summary["exam1_score_max"], 740000)
        self.assertEqual(summary["exam2_score_max"], 1020000)
        self.assertEqual(summary["rank_distribution"], {"SS+": 1, "SS": 1, "S+": 1})
        self.assertAlmostEqual(summary["retry_rate"], 0.5)
        self.assertEqual(summary["total_retries"], 3)
        self.assertAlmostEqual(summary["avg_duration_sec"], 325.0)
        self.assertEqual(summary["by_profession"]["集中"]["win_count"], 2)
        self.assertEqual(summary["by_profession"]["全力"]["win_count"], 0)

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "out.csv"
            json_path = Path(tmp) / "out.json"
            csv_text = run_history.export_history_csv(records, dest_path=csv_path)
            json_text = run_history.export_history_json(records, dest_path=json_path)
            self.assertTrue(csv_path.is_file())
            self.assertTrue(json_path.is_file())
            rows = list(csv.DictReader(io.StringIO(csv_text)))
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]["rank"], "SS+")
            exported = json.loads(json_text)
            self.assertEqual(exported["summary"]["total_runs"], 4)
            self.assertEqual(len(exported["records"]), 4)

    def test_builder_is_idempotent_on_double_flush(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            builder = run_history.RunRecordBuilder(profession="好调", task_id=88, started_monotonic=10.0)
            builder.record_exam1_score(715000).increment_exam1_retries().record_event("drink_buy", "初星湯")
            builder.set_final_evaluation(final_score=15800, rank="SS")
            first = builder.flush(outcome="win", duration_sec=360.0, root=root)
            second = builder.flush(outcome="win", duration_sec=365.0, root=root)
            self.assertIsNotNone(first)
            self.assertIsNone(second)
            loaded = run_history.load_run_history(root=root)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["profession"], "好调")
            self.assertEqual(loaded[0]["exam1_retries"], 1)


class RecallSwapAndZeroClickSettlementTest(unittest.TestCase):
    def setUp(self):
        ENTRY.reset_history_session(reset_recall=True)
        PRODUCE._hif_recovery.reset(None)
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_override = ENTRY._HISTORY_ROOT_OVERRIDE
        ENTRY._HISTORY_ROOT_OVERRIDE = Path(self._tmp.name)

    def tearDown(self):
        ENTRY._HISTORY_ROOT_OVERRIDE = self._orig_override
        ENTRY.reset_history_session(reset_recall=True)
        PRODUCE._hif_recovery.reset(None)
        self._tmp.cleanup()

    def test_recall_swap_state_machine_three_modes(self):
        state = run_history.RecallSwapState()
        # 不更换：任何局均不暂停
        self.assertFalse(state.should_pause("不更换", 101))
        self.assertFalse(state.should_pause("skip", 101))

        # 首局暂停手动更换：同任务首局 True，标记后后续局 False，新任务再次 True
        self.assertTrue(state.should_pause("首局暂停手动更换", 101))
        self.assertEqual(state.mark_paused(101), 1)
        self.assertFalse(state.should_pause("首局暂停手动更换", 101))
        self.assertTrue(state.should_pause("first", 102))

        # 每次暂停手动更换：任意次均为 True
        self.assertTrue(state.should_pause("每次暂停手动更换", 101))
        self.assertEqual(state.mark_paused(101), 2)
        self.assertTrue(state.should_pause("always", 101))

    def test_recall_swap_pause_action_disables_node_after_first_run_only(self):
        action = ENTRY.ProduceHIF__RecallSwapPauseAuto()
        overrides = []
        clicks = []
        argv = NS(node_name="ProduceHIF__RecallSwapPause", task_detail=NS(task_id=501))

        def make_ctx(mode_max_hit: int, stopping: bool = False):
            return NS(
                tasker=NS(
                    stopping=stopping,
                    controller=NS(post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True))),
                ),
                get_node_data=lambda name: {"max_hit": mode_max_hit} if name == "ProduceHIF__ProduceHIFRecallSwapModeFlag" else {},
                override_pipeline=overrides.append,
            )

        # 首局模式：执行一次后标记已暂停并禁用 RecallSwapPause，全程零游戏点击
        self.assertTrue(action.run(make_ctx(1), argv))
        self.assertEqual(clicks, [])
        self.assertEqual(overrides, [{"ProduceHIF__RecallSwapPause": {"enabled": False}}])
        self.assertFalse(ENTRY.get_recall_swap_state().should_pause("first", 501))

        # 每次模式：不禁用 RecallSwapPause
        overrides.clear()
        argv2 = NS(node_name="ProduceHIF__RecallSwapPause", task_detail=NS(task_id=502))
        self.assertTrue(action.run(make_ctx(2), argv2))
        self.assertEqual(overrides, [])
        self.assertTrue(ENTRY.get_recall_swap_state().should_pause("always", 502))

        # 弹窗阻塞期间点击停止：无副作用展开返回 False，不写脏覆写
        self.assertFalse(action.run(make_ctx(1, stopping=True), argv2))
        self.assertEqual(clicks, [])

    def test_zero_click_settlement_capture_never_clicks_anything(self):
        clicks = []
        ocr_rois = []
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)

        def run_rec(node, _img, pipeline_override=None):
            roi = pipeline_override[node]["roi"]
            ocr_rois.append(roi)
            return NS(
                hit=True,
                filtered_results=[
                    NS(text="プロデュース評価", box=[200, 640, 260, 40]),
                    NS(text="SS+", box=[310, 420, 100, 60]),
                    NS(text="16,240", box=[280, 520, 160, 44]),
                ],
            )

        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda name: {"max_hit": 5} if name == "ProduceHIF__ProduceHIFProfessionFlag" else {},
            run_recognition=run_rec,
            clear_hit_count=lambda _n: None,
        )
        loop_argv = NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=601))
        finish_argv = NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=601))
        home_argv = NS(node_name="ProduceHIF__ProduceBackHome", task_detail=NS(task_id=601))

        self.assertTrue(ENTRY.ProduceHIF__ProduceLoopResetAuto().run(context, loop_argv))
        ENTRY.record_run_event("card_custom", "魅惑のパフォーマンス")
        self.assertTrue(ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(context, finish_argv))
        # ProduceBackHome 再次进入时必须幂等，绝不重复落盘
        self.assertTrue(ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(context, home_argv))

        # 严格零点击（绝不点击 プロデュース履歴 或任何按钮）
        self.assertEqual(clicks, [])
        self.assertEqual(len(ocr_rois), 1)
        # OCR 区域位于底部按钮之上
        self.assertLessEqual(ocr_rois[0][1] + ocr_rois[0][3], 1000)

        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 1)
        rec = loaded[0]
        self.assertEqual(rec["profession"], "全力")
        self.assertEqual(rec["outcome"], "win")
        self.assertEqual(rec["rank"], "SS+")
        self.assertEqual(rec["final_score"], 16240)
        self.assertEqual(rec["events"], [{"kind": "card_custom", "detail": "魅惑のパフォーマンス"}])

    def test_defeat_retry_then_win_and_defeat_stop_override(self):
        clicks = []
        next_overrides = []
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)

        def defeat_rec(node, _img, pipeline_override=None):
            if node != "ProduceHIF__ProduceRecognitionScore":
                return NS(hit=False, filtered_results=[])
            roi = pipeline_override[node]["roi"]
            if roi == ENTRY._DEFEAT_SCORE_ROI:
                return NS(
                    hit=True,
                    filtered_results=[
                        NS(text="845,200", box=[360, 520, 140, 36]),
                        NS(text="ログ", box=[620, 520, 60, 36]),
                    ],
                )
            if roi == ENTRY._RETRY_COUNT_ROI:
                return NS(hit=True, filtered_results=[NS(text="あと1回", box=[350, 1055, 90, 30])])
            return NS(
                hit=True,
                filtered_results=[NS(text="S+", box=[310, 420, 80, 50]), NS(text="13,900", box=[280, 520, 140, 40])],
            )

        def make_ctx(policy_max_hit: int):
            return NS(
                tasker=NS(
                    stopping=False,
                    controller=NS(
                        post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                        post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                    ),
                ),
                get_node_data=lambda name: (
                    {"max_hit": policy_max_hit} if name == "ProduceHIF__ProduceHIFFinalDefeatPolicyFlag" else {}
                ),
                run_recognition=defeat_rec,
                clear_hit_count=lambda _n: None,
                override_next=lambda node, nxt: next_overrides.append((node, nxt)),
            )

        # 场景 1：本战2败退 -> 自动再挑战（亮白可点击按钮）-> 最终优胜，记录 exam2_retries=1 且 outcome="win"
        active_retry_frame = np.full((1280, 720, 3), 40, dtype=np.uint8)
        active_retry_frame[1120:1170, 400:540] = 245
        ctx_retry = make_ctx(2)
        ctx_retry.tasker.controller.post_screencap = lambda: NS(wait=lambda: NS(get=lambda: active_retry_frame))
        with patch.object(COMMON.time, "sleep", return_value=None):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(ctx_retry, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=701)))
            ENTRY.ProduceHIF__ProduceHIFDefeatObserveAuto().run(
                ctx_retry, NS(node_name="ProduceHIF__ProduceHIFFinalDefeat", task_detail=NS(task_id=701), box=[300, 1100, 120, 40])
            )
            self.assertEqual(ENTRY.get_active_run().outcome, "exam2_fail")
            self.assertEqual(ENTRY.get_active_run().exam2_score, 845200)
            ENTRY.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                ctx_retry, NS(node_name="ProduceHIF__ProduceHIFDefeatRetry", task_detail=NS(task_id=701), box=[400, 1120, 140, 50])
            )
            self.assertIsNone(ENTRY.get_active_run().outcome)
            self.assertEqual(ENTRY.get_active_run().exam2_retries, 1)
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx_retry, NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=701))
            )

        # 场景 2：本战2败退（停止任务模式），若经 ProduceBackHome 返回则强制改写后继为停止节点
        ctx_stop = make_ctx(1)
        with patch.object(COMMON.time, "sleep", return_value=None):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(ctx_stop, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=702)))
            ENTRY.ProduceHIF__ProduceHIFDefeatObserveAuto().run(
                ctx_stop, NS(node_name="ProduceHIF__ProduceHIFFinalDefeat", task_detail=NS(task_id=702), box=[300, 1100, 120, 40])
            )
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx_stop, NS(node_name="ProduceHIF__ProduceHIFDefeatFinishedFlag", task_detail=NS(task_id=702))
            )
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx_stop, NS(node_name="ProduceHIF__ProduceBackHome", task_detail=NS(task_id=702))
            )

        self.assertEqual(next_overrides, [("ProduceHIF__ProduceBackHome", ["ProduceHIF__ProduceHIFFinalDefeatStop"])])
        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[0]["outcome"], "win")
        self.assertEqual(loaded[0]["exam2_retries"], 1)
        self.assertEqual(loaded[0]["exam2_score"], 845200)
        self.assertEqual(loaded[1]["outcome"], "exam2_fail")
        self.assertEqual(loaded[1]["final_score"], 13900)
        self.assertEqual(loaded[1]["rank"], "S+")

    def test_manual_stop_mid_run_records_stopped_without_dirty_data(self):
        tasker = NS(stopping=False)
        context = NS(tasker=tasker, clear_hit_count=lambda _n: None, get_node_data=lambda _n: {})
        argv = NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=801))

        # 正常进入培育主循环，标记已进入培育
        self.assertTrue(ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(context, argv))
        ENTRY.record_run_event("drink_use", "初星スペシャル青汁")

        # 用户中途点停止 -> EntryObserveAuto 安全落盘 outcome="stopped"，无报错不重复写
        tasker.stopping = True
        self.assertTrue(ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(context, argv))
        self.assertTrue(ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(context, argv))

        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["outcome"], "stopped")
        self.assertEqual(loaded[0]["events"], [{"kind": "drink_use", "detail": "初星スペシャル青汁"}])

    def test_exam1_fail_is_isolated_from_exam2_retry_and_stop_policy(self):
        clicks = []
        overrides = []
        bright_frame = np.full((1280, 720, 3), 40, dtype=np.uint8)
        bright_frame[1120:1170, 400:540] = 245
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: bright_frame)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda name: {"max_hit": 1} if name == "ProduceHIF__ProduceHIFFinalDefeatPolicyFlag" else {},
            clear_hit_count=lambda _n: None,
            override_next=lambda node, nxt: overrides.append((node, nxt)),
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=810)))
            ENTRY.ProduceHIF__ProduceHIFFailedMarkAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFFailedFlag", task_detail=NS(task_id=810)))
            self.assertEqual(ENTRY.get_active_run().outcome, "exam1_fail")
            # 即使意外进入 DefeatRetry，也绝不点再挑戦、不增 exam2_retries、保留 exam1_fail 并改写转本战1结算
            ENTRY.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFDefeatRetry", task_detail=NS(task_id=810), box=[400, 1120, 140, 50])
            )
            # 回到 ProduceBackHome 时本战1失败不得被本战2「停止任务」策略截停
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceBackHome", task_detail=NS(task_id=810))
            )
        self.assertEqual(clicks, [])
        self.assertEqual(len(overrides), 1)
        self.assertEqual(overrides[0][0], "ProduceHIF__ProduceHIFDefeatRetry")
        self.assertIn("ProduceHIF__ProduceHIFFailedEnd", overrides[0][1])
        self.assertNotIn("ProduceHIF__ProduceHIFFinalDefeatStop", overrides[0][1])
        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["outcome"], "exam1_fail")
        self.assertEqual(loaded[0]["exam2_retries"], 0)

    def test_greyed_out_or_zero_count_retry_button_preserves_exam2_fail_and_falls_back_to_end(self):
        for case_name, frame_val, count_text in (
            ("greyed_out_button", 180, None),
            ("zero_remaining_count", 245, "あと0回"),
        ):
            with self.subTest(case=case_name):
                ENTRY.reset_history_session(reset_recall=True)
                clicks = []
                overrides = []
                frame = np.full((1280, 720, 3), 40, dtype=np.uint8)
                frame[1120:1170, 400:540] = frame_val

                def run_rec(node, _img, pipeline_override=None):
                    if node != "ProduceHIF__ProduceRecognitionScore" or count_text is None:
                        return NS(hit=False, filtered_results=[])
                    return NS(hit=True, filtered_results=[NS(text=count_text, box=[350, 1055, 90, 30])])

                ctx = NS(
                    tasker=NS(
                        stopping=False,
                        controller=NS(
                            post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                        ),
                    ),
                    get_node_data=lambda _n: {},
                    run_recognition=run_rec,
                    clear_hit_count=lambda _n: None,
                    override_next=lambda node, nxt: overrides.append((node, nxt)),
                )
                ENTRY.ProduceHIF__ProduceLoopResetAuto().run(ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=815)))
                ENTRY.get_active_run().set_outcome("exam2_fail")
                ENTRY.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                    ctx, NS(node_name="ProduceHIF__ProduceHIFDefeatRetry", task_detail=NS(task_id=815), box=[400, 1120, 140, 50])
                )
                run = ENTRY.get_active_run()
                self.assertEqual(clicks, [])
                self.assertEqual(run.exam2_retries, 0)
                self.assertEqual(run.outcome, "exam2_fail")
                self.assertEqual(len(overrides), 1)
                self.assertIn("ProduceHIF__ProduceHIFDefeatEnd", overrides[0][1])

    def test_main_screen_record_and_loop_fallback_flush_history_and_enforce_defeat_stop(self):
        overrides = []
        ctx_stop = NS(
            tasker=NS(stopping=False),
            get_node_data=lambda name: {"max_hit": 1} if name == "ProduceHIF__ProduceHIFFinalDefeatPolicyFlag" else {},
            clear_hit_count=lambda _n: None,
            override_next=lambda node, nxt: overrides.append((node, nxt)),
        )
        # 1) ProduceHIFMainScreenRecord 兜底落盘并执行 exam2_fail 停止覆写
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(ctx_stop, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=820)))
        ENTRY.get_active_run().set_outcome("exam2_fail")
        ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
            ctx_stop, NS(node_name="ProduceHIF__ProduceHIFMainScreenRecord", task_detail=NS(task_id=820))
        )
        self.assertEqual(overrides, [("ProduceHIF__ProduceHIFMainScreenRecord", ["ProduceHIF__ProduceHIFFinalDefeatStop"])])

        # 2) 防御性兜底：若绕过 MainScreenRecord 直接经 ProduceHIFMainScreenFlag 回到 ProduceLoop，仍落盘并拦截续跑
        overrides.clear()
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(ctx_stop, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=821)))
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(ctx_stop, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=821)))
        ENTRY.get_active_run().set_outcome("exam2_fail")
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(ctx_stop, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=821)))
        self.assertEqual(overrides, [("ProduceHIF__ProduceLoop", ["ProduceHIF__ProduceHIFFinalDefeatStop"])])

        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 2)
        self.assertEqual([item["outcome"] for item in loaded], ["exam2_fail", "exam2_fail"])


class PipelineTasksAndLangContractTest(unittest.TestCase):
    @staticmethod
    def _asset_path(rel: str) -> pathlib.Path:
        source_path = ROOT / "assets" / rel
        return source_path if source_path.exists() else ROOT / rel

    def test_pipeline_has_recall_modal_defeat_policy_and_never_clicks_history_page(self):
        hif_text = self._asset_path("resource/base/pipeline/HIF.json").read_text(encoding="utf-8")
        # 红线：绝不引用或点击「プロデュース履歴」
        self.assertNotIn("プロデュース履歴", hif_text)
        hif = json.loads(hif_text)

        # 三态选拔回忆 modal 暂停节点契约
        recall = hif["ProduceHIF__RecallSwapPause"]
        self.assertFalse(recall["enabled"])
        self.assertEqual(recall["on_error"], ["ProduceHIF__DateRequested"])
        self.assertEqual(recall["action"]["param"]["custom_action"], "ProduceHIF__RecallSwapPauseAuto")
        focus_starting = recall["focus"]["Node.Action.Starting"]
        self.assertIn("modal", focus_starting["display"])
        self.assertEqual(focus_starting["content"], "$选拔回忆手动更换提示")
        self.assertIn("ProduceHIF__RecallSwapPause", hif["ProduceHIF__ProduceChooseDifficulty"]["next"])

        # 零点击完结页记录节点
        self.assertEqual(
            hif["ProduceHIF__ProduceHIFFinishedFlag"]["action"]["param"]["custom_action"],
            "ProduceHIF__ProduceHIFRecordHistoryAuto",
        )
        self.assertEqual(
            hif["ProduceHIF__ProduceHIFDefeatFinishedFlag"]["action"]["param"]["custom_action"],
            "ProduceHIF__ProduceHIFRecordHistoryAuto",
        )
        self.assertEqual(
            hif["ProduceHIF__ProduceHIFFinalDefeat"]["action"]["param"]["custom_action"],
            "ProduceHIF__ProduceHIFDefeatObserveAuto",
        )
        self.assertEqual(
            hif["ProduceHIF__ProduceHIFDefeatRetry"]["action"]["param"]["custom_action"],
            "ProduceHIF__ProduceHIFRetryRecordAuto",
        )
        # 自动再挑战等待链路绝不含 DefeatEnd/DefeatHome，避免弹窗淡出窗口内误点「終了」
        retry_next = hif["ProduceHIF__ProduceHIFDefeatRetry"]["next"]
        self.assertNotIn("ProduceHIF__ProduceHIFDefeatEnd", retry_next)
        self.assertNotIn("ProduceHIF__ProduceHIFFinalDefeatHome", retry_next)
        self.assertIn("[JumpBack]ProduceHIF__ProduceHIFRetryConfirm", retry_next)
        self.assertIn("ProduceHIF__ProduceHIFRetryBattleReady", retry_next)
        self.assertEqual(hif["ProduceHIF__ProduceHIFDefeatRetry"]["focus"]["Node.PipelineNode.Failed"], "$本战2再挑战超时提示")
        self.assertGreaterEqual(hif["ProduceHIF__ProduceHIFDefeatRetry"]["recognition"]["param"]["threshold"], 0.9)

        # 本战1失败（ProduceHIFFailedFlag / ProduceHIFFailedStop）与本战2败退链路彻底隔离
        self.assertNotIn("ProduceHIF__ProduceHIFRetryPrompt", hif["ProduceHIF__ProduceHIFFailedFlag"]["next"])
        self.assertNotIn("ProduceHIF__ProduceHIFDefeatEnd", hif["ProduceHIF__ProduceHIFFailedFlag"]["next"])
        self.assertIn("ProduceHIF__ProduceHIFFailedEnd", hif["ProduceHIF__ProduceHIFFailedFlag"]["next"])
        self.assertNotIn("ProduceHIF__ProduceHIFFinalBonus", hif["ProduceHIF__ProduceHIFFailedStop"]["next"])
        self.assertIn("ProduceHIF__ProduceBackHome", hif["ProduceHIF__ProduceHIFFailedEnd"]["next"])
        self.assertNotIn("ProduceHIF__ProduceHIFFinalDefeatHome", hif["ProduceHIF__ProduceHIFFailedEnd"]["next"])

        # ProduceEntryHIF 末位在 ProduceHIFMainScreenFlag 前挂入 ProduceHIFMainScreenRecord，
        # 同时保持 ProduceHIFMainScreenFlag 为 DoNothing（不破坏既有行为单测）
        entry_next = hif["ProduceHIF__ProduceEntryHIF"]["next"]
        self.assertIn("ProduceHIF__ProduceHIFMainScreenRecord", entry_next)
        self.assertLess(
            entry_next.index("ProduceHIF__ProduceHIFMainScreenRecord"),
            entry_next.index("ProduceHIF__ProduceHIFMainScreenFlag"),
        )
        self.assertEqual(
            hif["ProduceHIF__ProduceHIFMainScreenRecord"]["action"]["param"]["custom_action"],
            "ProduceHIF__ProduceHIFRecordHistoryAuto",
        )
        self.assertEqual(hif["ProduceHIF__ProduceHIFMainScreenFlag"]["action"]["type"], "DoNothing")
        self.assertEqual(hif["ProduceHIF__ProduceHIFFinalDefeatHome"]["next"], ["ProduceHIF__ProduceHIFFinalDefeatStop"])
        self.assertEqual(hif["ProduceHIF__ProduceHIFFinalDefeatStop"]["action"]["type"], "StopTask")

    def test_produce_hif_options_and_bilingual_lang_keys_match(self):
        tasks_doc = json.loads(self._asset_path("tasks/produce_hif.json").read_text(encoding="utf-8"))
        zh_cn = json.loads(self._asset_path("lang/zh-CN.json").read_text(encoding="utf-8"))
        zh_hant = json.loads(self._asset_path("lang/zh-Hant.json").read_text(encoding="utf-8"))
        self.assertEqual(set(zh_cn.keys()), set(zh_hant.keys()))

        task_options = tasks_doc["task"][0]["option"]
        self.assertIn("HIF.选拔回忆", task_options)
        self.assertIn("HIF.本战2败退处理", task_options)

        task_choose_next = tasks_doc["task"][0]["pipeline_override"]["ProduceHIF__ProduceChooseDifficulty"]["next"]
        self.assertIn("ProduceHIF__RecallSwapPause", task_choose_next)
        self.assertIn("ProduceHIF__ProduceChooseIdolNext", task_choose_next)
        self.assertLess(
            task_choose_next.index("ProduceHIF__RecallSwapPause"),
            task_choose_next.index("ProduceHIF__ProduceChooseIdolNext"),
        )

        recall_opt = tasks_doc["option"]["HIF.选拔回忆"]
        self.assertEqual(recall_opt["default_case"], "不更换")
        self.assertEqual([c["name"] for c in recall_opt["cases"]], ["不更换", "首局暂停手动更换", "每次暂停手动更换"])
        self.assertFalse(recall_opt["cases"][0]["pipeline_override"]["ProduceHIF__RecallSwapPause"]["enabled"])
        self.assertTrue(recall_opt["cases"][1]["pipeline_override"]["ProduceHIF__RecallSwapPause"]["enabled"])
        self.assertEqual(recall_opt["cases"][1]["pipeline_override"]["ProduceHIF__RecallSwapPause"]["max_hit"], 1)
        self.assertTrue(recall_opt["cases"][2]["pipeline_override"]["ProduceHIF__RecallSwapPause"]["enabled"])
        self.assertNotIn("max_hit", recall_opt["cases"][2]["pipeline_override"]["ProduceHIF__RecallSwapPause"])
        # 每次暂停手动更换不得在 ChooseDifficulty.next 中附带 ProduceChooseIdolNext，防首帧 OCR 漏检跳过暂停
        self.assertNotIn(
            "ProduceHIF__ProduceChooseIdolNext",
            recall_opt["cases"][2]["pipeline_override"]["ProduceHIF__ProduceChooseDifficulty"]["next"],
        )

        defeat_opt = tasks_doc["option"]["HIF.本战2败退处理"]
        self.assertEqual(defeat_opt["default_case"], "停止任务")
        self.assertEqual([c["name"] for c in defeat_opt["cases"]], ["停止任务", "自动再挑战", "继续下一局"])
        self.assertFalse(defeat_opt["cases"][0]["pipeline_override"]["ProduceHIF__ProduceHIFDefeatRetry"]["enabled"])
        self.assertEqual(
            defeat_opt["cases"][0]["pipeline_override"]["ProduceHIF__ProduceHIFFinalDefeatHome"]["next"],
            ["ProduceHIF__ProduceHIFFinalDefeatStop"],
        )
        self.assertTrue(defeat_opt["cases"][1]["pipeline_override"]["ProduceHIF__ProduceHIFDefeatRetry"]["enabled"])
        self.assertEqual(
            defeat_opt["cases"][2]["pipeline_override"]["ProduceHIF__ProduceHIFFinalDefeatHome"]["next"],
            ["ProduceHIF__ProduceLoop", "ProduceHIF__TaskFinished"],
        )

        # 所有新引入的 $文案键均在简繁双语文件中存在且非空
        expected_lang_keys = (
            "选拔回忆",
            "选拔回忆说明",
            "选拔回忆_不更换",
            "选拔回忆_首局暂停手动更换",
            "选拔回忆_每次暂停手动更换",
            "选拔回忆手动更换提示",
            "本战2败退处理",
            "本战2败退处理说明",
            "本战2败退处理_停止任务",
            "本战2败退处理_自动再挑战",
            "本战2败退处理_继续下一局",
            "本战2败退自动再挑战",
            "本战2再挑战超时提示",
            "本战2败退返回主页",
            "本战2败退已停止任务",
        )
        for key in expected_lang_keys:
            self.assertTrue(zh_cn.get(key), f"zh-CN missing {key}")
            self.assertTrue(zh_hant.get(key), f"zh-Hant missing {key}")


if __name__ == "__main__":
    unittest.main()
