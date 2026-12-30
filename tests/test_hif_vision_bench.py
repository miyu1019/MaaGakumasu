"""离线视觉/OCR/留饮合成压测工具 tools/hif_vision_bench.py 独立回归测试（零 maa 依赖）。"""
from __future__ import annotations

import io
import os
import re
import sys
import json
import time
import tempfile
import unittest
import subprocess
import importlib.util
from pathlib import Path
from unittest.mock import patch
from contextlib import contextmanager, redirect_stdout

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def _resolve_bench_path() -> tuple[Path, Path]:
    """定位 hif_vision_bench.py 与对应仓库根（兼容 hif_verify build/verification-runtime 夹具）。"""
    direct = ROOT / "tools" / "hif_vision_bench.py"
    if direct.is_file():
        return direct, ROOT
    if ROOT.parent.name == "build":
        repo_fallback = ROOT.parents[1] / "tools" / "hif_vision_bench.py"
        if repo_fallback.is_file():
            return repo_fallback, ROOT
    return direct, ROOT


BENCH_PATH, DATA_ROOT = _resolve_bench_path()


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


@contextmanager
def _block_maa_imports():
    """仅临时屏蔽 maa/maa.* 与挂入 _BlockMaa，不卸载期间新加载的 numpy/cv2 等 C 扩展。"""
    saved_maa = {
        key: sys.modules[key]
        for key in list(sys.modules)
        if key == "maa" or key.startswith("maa.")
    }
    blocker = _BlockMaa()
    for key in saved_maa:
        sys.modules[key] = None
    sys.meta_path.insert(0, blocker)
    try:
        yield
    finally:
        try:
            sys.meta_path.remove(blocker)
        except ValueError:
            pass
        for key in [k for k in list(sys.modules) if k == "maa" or k.startswith("maa.")]:
            sys.modules.pop(key, None)
        sys.modules.update(saved_maa)


def _load_bench_module_without_maa(module_name: str = "hif_vision_bench_isolated"):
    spec = importlib.util.spec_from_file_location(module_name, BENCH_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with _block_maa_imports(), patch.object(sys, "path", [str(DATA_ROOT), *sys.path]):
        spec.loader.exec_module(module)
    return module


class HifVisionBenchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bench = _load_bench_module_without_maa()

    def test_imports_and_runs_all_six_suites_strictly_without_maa(self):
        t0 = time.perf_counter()
        with _block_maa_imports():
            report = self.bench.run_benchmarks("all", seed=42, full=False, repo_root=DATA_ROOT)
        elapsed = time.perf_counter() - t0

        self.assertTrue(report["all_passed"], report["gates_failed"])
        self.assertEqual(report["gates_failed"], [])
        self.assertEqual(tuple(report["suites"].keys()), self.bench.SUITE_NAMES)
        self.assertIn("custom_badge", self.bench.SUITE_NAMES)
        # CI 共享 runner 并发执行 hif_verify 时存在明显 CPU 抖动，放宽墙钟上限避免假红
        self.assertLess(elapsed, 20.0)

        # 关键零容忍安全不变量断言
        self.assertEqual(report["suites"]["extra_turn"]["metrics"]["glare_fpr"], 0.0)
        self.assertEqual(report["suites"]["extra_turn"]["metrics"]["glare_classes"], 5)
        self.assertEqual(report["suites"]["hand_panel"]["metrics"]["merged_box_mis_trim_rate"], 0.0)
        self.assertEqual(report["suites"]["drink_vision"]["metrics"]["cross_rarity_false_skip_rate"], 0.0)
        self.assertEqual(report["suites"]["drink_vision"]["metrics"]["drinks_loaded"], 28)
        self.assertEqual(report["suites"]["card_fallback"]["metrics"]["catalog_size"], 490)
        self.assertEqual(report["suites"]["card_fallback"]["metrics"]["sister_collision_rate"], 0.0)
        self.assertGreaterEqual(report["suites"]["drink_keep"]["metrics"]["scroll_delta_pass_rate"], 0.95)
        cb_metrics = report["suites"]["custom_badge"]["metrics"]
        self.assertEqual(cb_metrics["hard_negative_fpr"], 0.0)
        self.assertEqual(cb_metrics["pale_false_abstain_rate"], 0.0)
        self.assertEqual(cb_metrics["flash_abstain_rate"], 1.0)
        self.assertGreaterEqual(cb_metrics["positive_recall"], 0.99)
        self.assertGreaterEqual(cb_metrics["count_accuracy"], 0.99)

    def test_seed_determinism_and_single_suite_consistency(self):
        r1 = self.bench.run_benchmarks("all", seed=123, full=False, repo_root=DATA_ROOT)
        r2 = self.bench.run_benchmarks("all", seed=123, full=False, repo_root=DATA_ROOT)
        for name in self.bench.SUITE_NAMES:
            self.assertEqual(r1["suites"][name]["metrics"], r2["suites"][name]["metrics"], name)

        single = self.bench.run_benchmarks("card_fallback", seed=123, full=False, repo_root=DATA_ROOT)
        self.assertEqual(list(single["suites"].keys()), ["card_fallback"])
        self.assertEqual(single["suites"]["card_fallback"]["metrics"], r1["suites"]["card_fallback"]["metrics"])

    def test_cli_json_and_check_mode_subprocess_passes_quickly(self):
        env = {**os.environ, "PYTHONUTF8": "1"}
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", str(BENCH_PATH), "--suite", "all", "--seed", "42", "--json", "--check"],
            cwd=DATA_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        elapsed = time.perf_counter() - t0
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # 子进程冷启动叠加 CI 共享 runner 并发抖动可能超过 5s（AutoBuild #61 实测 4650ms）
        self.assertLess(elapsed, 25.0)
        payload = json.loads(proc.stdout)
        self.assertLess(payload["elapsed_ms"], 20000.0)
        self.assertEqual(payload["tool"], "hif_vision_bench")
        self.assertEqual(payload["seed"], 42)
        self.assertTrue(payload["all_passed"])
        self.assertEqual(set(payload["suites"].keys()), set(self.bench.SUITE_NAMES))

    def test_check_gate_returns_nonzero_when_threshold_violated(self):
        fake_fail = {
            "tool": "hif_vision_bench",
            "seed": 42,
            "mode": "fast",
            "cv2_available": True,
            "elapsed_ms": 1.0,
            "all_passed": False,
            "gates_failed": ["extra_turn:glare_fpr=0.0500 > 0.0000"],
            "suites": {
                "extra_turn": {
                    "passed": False,
                    "elapsed_ms": 1.0,
                    "metrics": {"positive_tpr": 1.0, "tight_roi_accuracy": 1.0, "glare_fpr": 0.05, "absent_accuracy": 1.0},
                    "thresholds": {"glare_fpr": "<= 0.0"},
                    "failures": ["glare_fpr=0.0500 > 0.0000"],
                }
            },
        }
        buf_check = io.StringIO()
        buf_nocheck = io.StringIO()
        with patch.object(self.bench, "run_benchmarks", return_value=fake_fail):
            with redirect_stdout(buf_check):
                rc_check = self.bench.main(["--suite", "extra_turn", "--check", "--json"])
            with redirect_stdout(buf_nocheck):
                rc_nocheck = self.bench.main(["--suite", "extra_turn", "--json"])
        self.assertEqual(rc_check, 1)
        self.assertEqual(rc_nocheck, 0)
        self.assertFalse(json.loads(buf_check.getvalue())["all_passed"])
        self.assertFalse(json.loads(buf_nocheck.getvalue())["all_passed"])

    def test_real_manifest_cli_mode_supports_composite_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # 模拟带右侧模板拼接条的 786×1280 图像，验证 --real-manifest 自动裁切 [:, :720]。
            frame = np.full((1280, 786, 3), 60, dtype=np.uint8)
            self.bench._paint_synthetic_custom_card(frame, [18, 884, 188, 250], card_kind="hand", custom_count=1, noise_sigma=0.0)
            self.bench._paint_synthetic_custom_card(frame, [265, 884, 188, 250], card_kind="hand", glowstick_hard_neg=True, noise_sigma=0.0)
            self.bench._paint_synthetic_custom_card(frame, [483, 884, 188, 250], card_kind="hand", custom_count=2, flash_mode="partial")
            img_path = tmp_dir / "sample_frame.png"
            self.assertTrue(cv2.imwrite(str(img_path), frame))
            manifest_path = tmp_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps({
                    "cases": [
                        {"image": "sample_frame.png", "box": [18, 884, 188, 250], "expected": True, "expected_count": 1},
                        {"image": "sample_frame.png", "box": [265, 884, 188, 250], "expected": False, "expected_count": 0},
                        {"image": "sample_frame.png", "box": [483, 884, 188, 250], "expected": None, "expected_count": None},
                    ]
                }),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = self.bench.main(["--real-manifest", str(manifest_path), "--check", "--json"])
            self.assertEqual(rc, 0, buf.getvalue())
            out = json.loads(buf.getvalue())
            self.assertTrue(out["all_passed"])
            m = out["suites"]["real_manifest"]["metrics"]
            self.assertEqual((m["tp"], m["fp"], m["tn"], m["fn"], m["abstain_ok"]), (1, 0, 1, 0, 1))
            self.assertEqual(m["count_accuracy"], 1.0)

    def test_no_maa_import_no_drive_letter_and_line_length_constraint(self):
        drive_re = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]")
        for path in (BENCH_PATH, Path(__file__).resolve()):
            text = path.read_text(encoding="utf-8")
            for idx, line in enumerate(text.splitlines(), start=1):
                self.assertLessEqual(len(line), 144, f"{path.name}:{idx} 超过 144 字符")
                self.assertIsNone(drive_re.search(line), f"{path.name}:{idx} 不得含盘符字面量")
        bench_text = BENCH_PATH.read_text(encoding="utf-8")
        self.assertNotIn("import maa", bench_text)
        self.assertNotIn("from maa", bench_text)


if __name__ == "__main__":
    unittest.main()
