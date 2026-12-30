"""「プロデューサーランキングPt更新」结算弹窗流水线挂接、安全场景与战绩防投毒回归测试。"""
from __future__ import annotations

import json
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
from test_hif_behavior import COMMON, MODULES, PRODUCE, ROOT  # noqa: E402

ENTRY = MODULES["entry_recovery"]
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"

_HIF_POPUP_NODE = "ProduceHIF__ProduceHIFRankingPtPopup"
_HIF_POPUP_EDGE = f"[JumpBack]{_HIF_POPUP_NODE}"
_IDOL_ROAD_POPUP_NODE = "IdolRoadRankingPtPopup"
_IDOL_ROAD_POPUP_EDGE = f"[JumpBack]{_IDOL_ROAD_POPUP_NODE}"

_EXPECTED_POPUP_RECOGNITION = {
    "type": "And",
    "param": {
        "all_of": [
            {
                "recognition": "TemplateMatch",
                "roi": [200, 1100, 320, 120],
                "template": ["hif/produce/ok_1.png"],
                "threshold": 0.85,
            },
            {
                "recognition": "Or",
                "any_of": [
                    {
                        "recognition": "OCR",
                        "roi": [120, 570, 480, 60],
                        "expected": "合計プロデューサーランキング",
                    },
                    {
                        "recognition": "OCR",
                        "roi": [100, 230, 520, 85],
                        "expected": r"ランキング\s*Pt\s*更新",
                    },
                ],
            },
        ],
        "box_index": 0,
    },
}

_EXPECTED_PRE_WAIT_FREEZES = {
    "time": 300,
    "target": [220, 1110, 280, 100],
    "threshold": 0.98,
    "rate_limit": 100,
    "timeout": 2000,
}


def _read_pipeline(name: str) -> dict:
    return json.loads((CONTENT_ROOT / "resource/base/pipeline" / name).read_text(encoding="utf-8"))


class RankingPtPopupPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif = _read_pipeline("HIF.json")
        cls.idol_road = _read_pipeline("IdolRoad.json")

    def _assert_popup_leaf_spec(self, node: dict, label: str, *, expected_focus: str) -> None:
        self.assertEqual(node["recognition"], _EXPECTED_POPUP_RECOGNITION, label)
        self.assertEqual(node["pre_wait_freezes"], _EXPECTED_PRE_WAIT_FREEZES, label)
        self.assertEqual(node["action"], {"type": "Click", "param": {}}, label)
        self.assertEqual(node["post_delay"], 800, label)
        self.assertEqual(
            node["focus"],
            {"Node.Action.Succeeded": expected_focus},
            label,
        )
        self.assertNotIn("next", node, label)
        self.assertNotIn("max_hit", node, label)

    def test_hif_and_idol_road_popup_leaf_definitions(self):
        self.assertIn(_HIF_POPUP_NODE, self.hif)
        self._assert_popup_leaf_spec(
            self.hif[_HIF_POPUP_NODE],
            _HIF_POPUP_NODE,
            expected_focus="[color:LimeGreen]关闭制作人排名 Pt 更新弹窗[/color]",
        )

        self.assertIn(_IDOL_ROAD_POPUP_NODE, self.idol_road)
        self._assert_popup_leaf_spec(
            self.idol_road[_IDOL_ROAD_POPUP_NODE],
            _IDOL_ROAD_POPUP_NODE,
            expected_focus="[color:LimeGreen]事件: 制作人排名Pt更新弹窗-点击OK[/color]",
        )

        self.assertAlmostEqual(
            self.hif["ProduceHIF__ProduceHIFNextFlag"]["recognition"]["param"]["threshold"],
            0.85,
        )

    def test_hif_all_14_parent_jumpback_hooks_and_ordering(self):
        pre_record_constraints = {
            "ProduceHIF__ProduceEnd": ("ProduceHIF__ProduceHIFFinishedFlag",),
            "ProduceHIF__ProduceGeneration": ("ProduceHIF__ProduceHIFFinishedFlag",),
            "ProduceHIF__ProduceHIFFinalVictory": ("ProduceHIF__ProduceHIFFinishedFlag",),
            "ProduceHIF__ProduceHIFFinalDefeat": ("ProduceHIF__ProduceHIFDefeatFinishedFlag",),
            "ProduceHIF__ProduceHIFFailedEnd": ("ProduceHIF__ProduceHIFFinishedFlag",),
            "ProduceHIF__ProduceHIFFailedStop": ("ProduceHIF__ProduceHIFFinishedFlag",),
            "ProduceHIF__ProduceHIFDefeatEnd": ("ProduceHIF__ProduceHIFDefeatFinishedFlag",),
            "ProduceHIF__ProduceHIFDefeatStop": ("ProduceHIF__ProduceHIFDefeatFinishedFlag",),
            "ProduceHIF__ProduceEntryHIF": (
                "ProduceHIF__ProduceHIFNextFlag",
                "ProduceHIF__ProduceHIFFinishedFlag",
            ),
            "ProduceHIF__ProduceHIFRound1Transition": (
                "ProduceHIF__ProduceHIFNextFlag",
                "ProduceHIF__ProduceHIFFinishedFlag",
            ),
        }
        post_record_constraints = {
            "ProduceHIF__ProduceHIFFinishedFlag": ("ProduceHIF__ProduceFinished",),
            "ProduceHIF__ProduceHIFDefeatFinishedFlag": ("ProduceHIF__ProduceHIFDefeatFinished",),
            "ProduceHIF__ProduceFinished": ("ProduceHIF__ProduceFinished",),
            "ProduceHIF__ProduceHIFDefeatFinished": ("ProduceHIF__ProduceHIFDefeatFinished",),
        }
        all_constraints = {**pre_record_constraints, **post_record_constraints}
        self.assertEqual(len(pre_record_constraints), 10)
        self.assertEqual(len(post_record_constraints), 4)
        self.assertEqual(len(all_constraints), 14)

        for parent, must_follow_list in all_constraints.items():
            with self.subTest(parent=parent):
                nxt = self.hif[parent]["next"]
                self.assertIn(_HIF_POPUP_EDGE, nxt)
                self.assertEqual(nxt.count(_HIF_POPUP_EDGE), 1)
                popup_idx = nxt.index(_HIF_POPUP_EDGE)
                self.assertEqual(nxt[0], "[JumpBack]ProduceHIF__ProduceNetworkRetry")
                self.assertLess(nxt.index("ProduceHIF__DateRecover"), popup_idx)
                for target in must_follow_list:
                    self.assertLess(popup_idx, nxt.index(target), (parent, target))

        hooked_parents = {
            name for name, node in self.hif.items()
            if _HIF_POPUP_EDGE in (node.get("next") or [])
        }
        self.assertEqual(hooked_parents, set(all_constraints.keys()))

    def test_idol_road_all_3_parent_jumpback_hooks(self):
        expected_following = {
            "IdolRoadAutoNext": ("IdolRoadBackToList",),
            "IdolRoadBackToList": ("IdolRoadStartNextFlag",),
            "IdolRoadStartNextFlag": ("IdolRoadStartNext", "IdolRoadStartNextNo"),
        }
        for parent, following in expected_following.items():
            with self.subTest(parent=parent):
                nxt = self.idol_road[parent]["next"]
                self.assertEqual(nxt[0], _IDOL_ROAD_POPUP_EDGE)
                for target in following:
                    self.assertLess(0, nxt.index(target), (parent, target))

        hooked = {
            name for name, node in self.idol_road.items()
            if _IDOL_ROAD_POPUP_EDGE in (node.get("next") or [])
        }
        self.assertEqual(hooked, set(expected_following.keys()))

    def test_safe_scenes_includes_ranking_pt_popup(self):
        self.assertIn("ProduceHIFRankingPtPopup", COMMON._HIF_SAFE_SCENES)
        self.assertLess(
            COMMON._HIF_SAFE_SCENES.index("ProduceHIFRankingPtPopup"),
            COMMON._HIF_SAFE_SCENES.index("ProduceHIFFinishedFlag"),
        )

        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        ctx = NS(
            tasker=NS(stopping=False),
            get_node_data=lambda _name: {"enabled": True},
            run_recognition=lambda name, _img: NS(hit=(name == _HIF_POPUP_NODE)),
        )
        self.assertEqual(COMMON._hif_safe_scene(ctx, frame), _HIF_POPUP_NODE)


class RankingPtPopupHistoryGuardTests(unittest.TestCase):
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

    def _make_context(self, *, frame: np.ndarray, run_recognition, loop_max_hit: int = 3):
        progress_calls: list[tuple[str, dict]] = []
        cleared_nodes: list[str] = []

        def get_node_data(name: str):
            if name == "ProduceHIF__ProduceLoop":
                return {"max_hit": loop_max_hit}
            if name == "ProduceHIF__ProduceHIFProfessionFlag":
                return {"max_hit": 2}
            return {}

        def run_task(entry: str, pipeline_override=None):
            progress_calls.append((entry, pipeline_override))
            return NS(status=NS(succeeded=True))

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                    post_click=lambda *_a: NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=get_node_data,
            run_task=run_task,
            run_recognition=run_recognition,
            clear_hit_count=cleared_nodes.append,
            override_next=lambda *_a: None,
        )
        return ctx, progress_calls, cleared_nodes

    def test_finished_flag_skips_dirty_screenshot_and_ocr_when_popup_hits_while_flushing_and_counting(self):
        import cv2 as real_cv2

        frame = np.full((1280, 720, 3), 90, dtype=np.uint8)
        for node_name, expected_outcome, task_id in (
            ("ProduceHIF__ProduceHIFFinishedFlag", "win", 7101),
            ("ProduceHIF__ProduceHIFDefeatFinishedFlag", "exam2_fail", 7102),
        ):
            with self.subTest(node=node_name):
                ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
                with tempfile.TemporaryDirectory() as sub_tmp:
                    ENTRY._HISTORY_ROOT_OVERRIDE = Path(sub_tmp)
                    reco_calls: list[str] = []

                    def run_rec(node, _img, pipeline_override=None):
                        reco_calls.append(node)
                        if node == _HIF_POPUP_NODE:
                            return NS(hit=True, box=[253, 1142, 160, 39])
                        return NS(
                            hit=True,
                            filtered_results=[
                                NS(text="6,597 Pt", box=[265, 640, 192, 41], score=0.99),
                                NS(text="SSS+", box=[260, 420, 120, 60], score=0.98),
                            ],
                        )

                    ctx, progress_calls, cleared = self._make_context(frame=frame, run_recognition=run_rec)
                    with patch.object(run_history, "cv2", real_cv2), \
                            patch.object(ENTRY.run_history, "cv2", real_cv2):
                        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                            ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=task_id))
                        )
                        cleared.clear()
                        ok = ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                            ctx, NS(node_name=node_name, task_detail=NS(task_id=task_id))
                        )

                    self.assertTrue(ok)
                    self.assertEqual(reco_calls, [_HIF_POPUP_NODE])
                    self.assertEqual(cleared, ["ProduceHIF__Click_1"])
                    self.assertTrue(ENTRY.get_active_run().finalized)

                    loaded = run_history.load_run_history(root=Path(sub_tmp))
                    self.assertEqual(len(loaded), 1)
                    self.assertEqual(loaded[0]["outcome"], expected_outcome)
                    self.assertIsNone(loaded[0]["final_score"])
                    self.assertIsNone(loaded[0]["rank"])
                    self.assertIsNone(loaded[0]["finish_screenshot"])
                    shots_dir = run_history.resolve_screenshots_dir(root=Path(sub_tmp))
                    self.assertFalse(shots_dir.exists() and any(shots_dir.iterdir()))

                    self.assertEqual(len(progress_calls), 1)
                    payload = progress_calls[0][1]["ProduceHIF__ProduceRoundProgress"]["focus"]["hif_round_progress"]
                    self.assertEqual(payload["completed"], 1)
                    self.assertEqual(payload["total"], 3)
                    self.assertEqual(payload["remaining"], 2)
                    self.assertEqual(payload["outcome"], expected_outcome)

    def test_finished_flag_clean_frame_backfills_normally_and_precaptured_skips_popup_check(self):
        import cv2 as real_cv2

        frame = np.full((1280, 720, 3), 160, dtype=np.uint8)
        reco_calls: list[str] = []

        def run_rec(node, _img, pipeline_override=None):
            reco_calls.append(node)
            if node == _HIF_POPUP_NODE:
                return NS(hit=False)
            return NS(
                hit=True,
                filtered_results=[
                    NS(text="プロデュース評価", box=[160, 630, 300, 40], score=0.99),
                    NS(text="SS+", box=[260, 460, 120, 80], score=0.98),
                    NS(text="18,450", box=[260, 780, 160, 44], score=0.99),
                ],
            )

        ctx, progress_calls, _ = self._make_context(frame=frame, run_recognition=run_rec)
        with patch.object(run_history, "cv2", real_cv2), \
                patch.object(ENTRY.run_history, "cv2", real_cv2):
            # 未预采 + 干净帧：复核弹窗未命中后正常补采截图与分数/评级
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=7201))
            )
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=7201))
            )
            self.assertEqual(reco_calls, [_HIF_POPUP_NODE, "ProduceHIF__ProduceRecognitionScore"])
            loaded = run_history.load_run_history(root=Path(self._tmp.name))
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["final_score"], 18450)
            self.assertEqual(loaded[0]["rank"], "SS+")
            self.assertIsNotNone(loaded[0]["finish_screenshot"])
            self.assertEqual(len(progress_calls), 1)

            # 已在画面 A 完成全字段预采：FinishedFlag 不触发弹窗复核也不重采
            reco_calls.clear()
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=7201))
            )
            run2 = ENTRY.get_active_run()
            run2.set_final_evaluation(
                final_score=23985,
                rank="SSS+",
                finish_screenshot="screenshots/precaptured.png",
            )
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=7201))
            )
            self.assertEqual(reco_calls, [])
            loaded2 = run_history.load_run_history(root=Path(self._tmp.name))
            self.assertEqual(len(loaded2), 2)
            self.assertEqual(loaded2[1]["final_score"], 23985)
            self.assertEqual(loaded2[1]["rank"], "SSS+")
            self.assertEqual(loaded2[1]["finish_screenshot"], "screenshots/precaptured.png")
            self.assertEqual(len(progress_calls), 2)

    def test_parse_settlement_ocr_rejects_ranking_popup_without_breaking_parse_score_text(self):
        # 实机弹窗 OCR 典型样本：含 6,597 Pt 与背景 SSS+，必须整页拒判，绝不篡改 rank="B"
        self.assertEqual(
            run_history.parse_settlement_ocr([
                "キプロデューサー",
                "ランキングPt更新",
                "合計プロデューサーランキングPt",
                "6,597 Pt",
                "+19",
                "プロデュース",
                "更新!",
                "アイドルへの道 ステージ24",
                "SSS+",
            ]),
            {"final_score": None, "rank": None},
        )

        # 四类页面级语义标记及 NFKC / 空格 / 跨 token 拆分变体均拒判
        popup_samples = [
            ["プロデューサーランキング", "6,597 Pt", "SSS+"],
            ["プロデューサー", "ランキング", "6,597Pt", "SSS+"],
            ["ﾌﾟﾛﾃﾞｭｰｻｰﾗﾝｷﾝｸﾞ", "6,597Pt"],
            ["合計 プロデューサーランキングPt", "6,597pt", "SS+"],
            ["ランキング Ｐｔ 更新", "6,597 Pt", "SSS"],
            ["ランキングpt更新", "6,597"],
            ["アイドルへの道 ステージ24", "6,597 Pt", "SSS+"],
        ]
        for tokens in popup_samples:
            with self.subTest(tokens=tokens):
                self.assertEqual(
                    run_history.parse_settlement_ocr(tokens),
                    {"final_score": None, "rank": None},
                )

        # 严禁破坏 parse_score_text 对 "最終評価 16,420 pt" 的既有解析，也不影响正常结算页 OCR
        self.assertEqual(run_history.parse_score_text("最終評価 16,420 pt"), 16420)
        self.assertEqual(run_history.parse_score_text("最終評価16,420pt"), 16420)
        self.assertEqual(
            run_history.parse_settlement_ocr(["最終評価 16,420 pt"]),
            {"final_score": 16420, "rank": "SS"},
        )
        self.assertEqual(
            run_history.parse_settlement_ocr(["プロデュース評価", "SSS+", "スター性 1,210★", "23,985"]),
            {"final_score": 23985, "rank": "SSS+"},
        )


if __name__ == "__main__":
    unittest.main()
