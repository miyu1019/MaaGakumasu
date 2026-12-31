"""HIF 收尾阶段「受取完了」报酬弹窗关闭节点、流转隔离与安全场景回归测试。"""
from __future__ import annotations

import ast
import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np

_TESTS_DIR = str(Path(__file__).resolve().parent)
_REPO_ROOT = str(Path(__file__).resolve().parents[1])
for _p in (_REPO_ROOT, _TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_hif_behavior import COMMON, ROOT  # noqa: E402

CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
HIF_PIPELINE_PATH = CONTENT_ROOT / "resource/base/pipeline/HIF.json"

_RANKING_POPUP_NODE = "ProduceHIF__ProduceHIFRankingPtPopup"
_RANKING_POPUP_EDGE = f"[JumpBack]{_RANKING_POPUP_NODE}"
_REWARD_POPUP_NODE = "ProduceHIF__ProduceHIFRewardReceivedPopup"
_REWARD_POPUP_EDGE = f"[JumpBack]{_REWARD_POPUP_NODE}"

_EXPECTED_REWARD_RECOGNITION = {
    "type": "And",
    "param": {
        "all_of": [
            {
                "recognition": "OCR",
                "roi": [20, 660, 260, 130],
                "expected": "受取完了",
            },
            {
                "recognition": "OCR",
                "roi": [80, 770, 560, 100],
                "expected": "以下の報酬を受け取り",
            },
            {
                "recognition": "OCR",
                "roi": [200, 1110, 320, 100],
                "expected": "閉じる",
            },
        ],
        "box_index": 2,
    },
}

_EXPECTED_REWARD_PRE_WAIT_FREEZES = {
    "time": 300,
    "target": [200, 1110, 320, 100],
    "threshold": 0.98,
    "rate_limit": 100,
    "timeout": 2000,
}

_EXPECTED_14_PARENTS = frozenset({
    "ProduceHIF__ProduceEnd",
    "ProduceHIF__ProduceGeneration",
    "ProduceHIF__ProduceHIFFinalVictory",
    "ProduceHIF__ProduceHIFFinalDefeat",
    "ProduceHIF__ProduceHIFFailedEnd",
    "ProduceHIF__ProduceHIFFailedStop",
    "ProduceHIF__ProduceHIFDefeatEnd",
    "ProduceHIF__ProduceHIFDefeatStop",
    "ProduceHIF__ProduceEntryHIF",
    "ProduceHIF__ProduceHIFRound1Transition",
    "ProduceHIF__ProduceHIFFinishedFlag",
    "ProduceHIF__ProduceHIFDefeatFinishedFlag",
    "ProduceHIF__ProduceFinished",
    "ProduceHIF__ProduceHIFDefeatFinished",
})


def _box_inside_roi(box: list[int], roi: list[int]) -> bool:
    bx, by, bw, bh = box
    rx, ry, rw, rh = roi
    return rx <= bx and ry <= by and (bx + bw) <= (rx + rw) and (by + bh) <= (ry + rh)


def _strip_prefix(edge: str) -> str:
    return re.sub(r"^(\[[^]]+\])+", "", edge)


def _eval_and_ocr(all_of: list[dict], ocr_entries: list[tuple[str, list[int]]]) -> list[int] | None:
    matched_boxes: list[list[int]] = []
    for clause in all_of:
        roi = clause["roi"]
        pat = re.compile(clause["expected"])
        hit_box = None
        for text, box in ocr_entries:
            if _box_inside_roi(box, roi) and pat.search(text):
                hit_box = box
                break
        if hit_box is None:
            return None
        matched_boxes.append(hit_box)
    return matched_boxes


class RewardReceivedPopupAndEndgameIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif_bytes = HIF_PIPELINE_PATH.read_bytes()
        cls.hif = json.loads(cls.hif_bytes.decode("utf-8"))

    def test_reward_received_popup_schema_and_live_ocr_geometry(self):
        self.assertIn(_REWARD_POPUP_NODE, self.hif)
        node = self.hif[_REWARD_POPUP_NODE]

        self.assertEqual(node["recognition"], _EXPECTED_REWARD_RECOGNITION)
        self.assertEqual(node["pre_wait_freezes"], _EXPECTED_REWARD_PRE_WAIT_FREEZES)
        self.assertEqual(node["action"], {"type": "Click", "param": {}})
        self.assertEqual(node["post_delay"], 800)
        self.assertEqual(
            node["focus"],
            {"Node.Action.Succeeded": "[color:LimeGreen]关闭报酬领取完成弹窗[/color]"},
        )
        self.assertNotIn("next", node)
        self.assertNotIn("max_hit", node)

        all_of = node["recognition"]["param"]["all_of"]
        box_index = node["recognition"]["param"]["box_index"]
        self.assertEqual(all_of[box_index]["expected"], "閉じる")
        self.assertEqual(all_of[box_index]["roi"], [200, 1110, 320, 100])

        # 实机 720x1280 报酬弹窗 OCR 样本（2027-01-01 01:46:38 ~ 01:48:07）必须全锚点命中并返回「閉じる」框
        live_popup_entries = [
            ("受取完了", [54, 716, 132, 39]),
            ("以下の報酬を受け取りました。", [190, 807, 323, 27]),
            ("サポート強化Pt", [167, 917, 204, 35]),
            ("500", [99, 953, 55, 25]),
            ("X", [249, 1143, 44, 38]),
            ("閉じる", [334, 1144, 91, 36]),
        ]
        matched = _eval_and_ocr(all_of, live_popup_entries)
        self.assertIsNotNone(matched)
        self.assertEqual(matched[box_index], [334, 1144, 91, 36])

        # 技能卡详情页、商店/饮料关闭弹窗等仅含「閉じる」或单锚点页面必须严格拒判
        negative_pages = {
            "card_detail_close_only": [
                ("スキルカード詳細", [28, 118, 220, 38]),
                ("閉じる", [334, 1144, 91, 36]),
            ],
            "missing_body_anchor": [
                ("受取完了", [54, 716, 132, 39]),
                ("閉じる", [334, 1144, 91, 36]),
            ],
            "missing_title_anchor": [
                ("以下の報酬を受け取りました。", [190, 807, 323, 27]),
                ("閉じる", [334, 1144, 91, 36]),
            ],
            "wrong_roi_title": [
                ("受取完了", [54, 120, 132, 39]),
                ("以下の報酬を受け取りました。", [190, 807, 323, 27]),
                ("閉じる", [334, 1144, 91, 36]),
            ],
        }
        for label, entries in negative_pages.items():
            with self.subTest(negative=label):
                self.assertIsNone(_eval_and_ocr(all_of, entries))

    def test_reward_received_popup_hooked_on_all_14_ranking_parents_with_strict_priority(self):
        ranking_parents = {
            name for name, node in self.hif.items()
            if isinstance(node, dict) and _RANKING_POPUP_EDGE in (node.get("next") or [])
        }
        reward_parents = {
            name for name, node in self.hif.items()
            if isinstance(node, dict) and _REWARD_POPUP_EDGE in (node.get("next") or [])
        }
        self.assertEqual(ranking_parents, _EXPECTED_14_PARENTS)
        self.assertEqual(reward_parents, _EXPECTED_14_PARENTS)

        for parent in sorted(_EXPECTED_14_PARENTS):
            with self.subTest(parent=parent):
                nxt = self.hif[parent]["next"]
                self.assertEqual(nxt.count(_REWARD_POPUP_EDGE), 1)
                rank_idx = nxt.index(_RANKING_POPUP_EDGE)
                reward_idx = nxt.index(_REWARD_POPUP_EDGE)
                self.assertEqual(reward_idx, rank_idx + 1)

        # ProduceEntryHIF 中必须严格排在中间事件与兜底按钮之前
        entry_bare = [_strip_prefix(edge) for edge in self.hif["ProduceHIF__ProduceEntryHIF"]["next"]]
        reward_entry_idx = entry_bare.index(_REWARD_POPUP_NODE)
        for later_node in (
            "ProduceHIF__ProduceHIFGenericOptionsFlag",
            "ProduceHIF__ProduceHIFCardGetFlag",
            "ProduceHIF__ProduceHIFDrinkFlag",
            "ProduceHIF__ProduceHIFButton",
            "ProduceHIF__Click_1",
        ):
            self.assertLess(reward_entry_idx, entry_bare.index(later_node), later_node)

        # ProduceHIFRound1Transition 中排在收尾与兜底之前，且满足 <= 32 条与无重复约束
        r1_next = self.hif["ProduceHIF__ProduceHIFRound1Transition"]["next"]
        r1_bare = [_strip_prefix(edge) for edge in r1_next]
        self.assertLessEqual(len(r1_next), 32)
        self.assertEqual(len(r1_bare), len(set(r1_bare)))
        reward_r1_idx = r1_bare.index(_REWARD_POPUP_NODE)
        for later_node in (
            "ProduceHIF__ProduceHIFNextFlag",
            "ProduceHIF__ProduceHIFFinishedFlag",
            "ProduceHIF__ProduceHIFButton",
            "ProduceHIF__Click_1",
        ):
            self.assertLess(reward_r1_idx, r1_bare.index(later_node), later_node)

    def test_generate_and_photo_memory_flags_isolated_from_produce_entry_hif(self):
        for flag_name in (
            "ProduceHIF__ProduceHIFPhotoMemoryFlag",
            "ProduceHIF__ProduceHIFGenerateFlag",
        ):
            with self.subTest(node=flag_name):
                node = self.hif[flag_name]
                self.assertEqual(node["next"], ["ProduceHIF__ProduceHIFRound1Transition"])
                self.assertNotIn("ProduceHIF__ProduceEntryHIF", node["next"])
                self.assertEqual(node["on_error"], ["ProduceHIF__DateRequested"])

        # ProduceEntryHIF 命中回忆照片/生成后应直接切入收尾隔离循环，避免 [JumpBack] 栈帧泄漏
        entry_next = self.hif["ProduceHIF__ProduceEntryHIF"]["next"]
        self.assertIn("ProduceHIF__ProduceHIFPhotoMemoryFlag", entry_next)
        self.assertIn("ProduceHIF__ProduceHIFGenerateFlag", entry_next)
        self.assertNotIn("[JumpBack]ProduceHIF__ProduceHIFPhotoMemoryFlag", entry_next)
        self.assertNotIn("[JumpBack]ProduceHIF__ProduceHIFGenerateFlag", entry_next)

        # ProduceHIFRound1Transition 为 DirectHit 隔离枢纽，覆盖全量收尾路径且严禁混入中期事件节点
        r1 = self.hif["ProduceHIF__ProduceHIFRound1Transition"]
        self.assertEqual(r1["recognition"], {"type": "DirectHit", "param": {}})
        r1_bare = [_strip_prefix(edge) for edge in r1["next"]]
        for forbidden_mid_node in (
            "ProduceHIF__ProduceEntryHIF",
            "ProduceHIF__ProduceHIFCardsFlag",
            "ProduceHIF__ProduceHIFGenericOptionsFlag",
            "ProduceHIF__ProduceHIFCardGetFlag",
            "ProduceHIF__ProduceHIFDrinkFlag",
            "ProduceHIF__ProduceHIFCardSwapFlag",
            "ProduceHIF__ProduceHIFExchangeFlag",
            "ProduceHIF__ProduceHIFConsultShopFlag",
            "ProduceHIF__ProduceHIFOptionFlag",
            "ProduceHIF__ProduceHIFLessonFlag",
            "ProduceHIF__ProduceHIFTrainFlag",
            "ProduceHIF__ProduceHIFRestFlag",
        ):
            self.assertNotIn(forbidden_mid_node, r1_bare, forbidden_mid_node)

        for required_endgame_node in (
            "ProduceHIF__ProduceNetworkRetry",
            "ProduceHIF__DateRecover",
            "ProduceHIF__ProduceHIFRankingPtPopup",
            "ProduceHIF__ProduceHIFRewardReceivedPopup",
            "ProduceHIF__ProduceHIFEndFinalRatingFlag",
            "ProduceHIF__ProduceHIFPhotoMemoryFlag",
            "ProduceHIF__ProduceHIFGenerateFlag",
            "ProduceHIF__ProduceHIFFinishedFlag",
            "ProduceHIF__ProduceContinue",
            "ProduceHIF__ProduceHIFMainScreenRecord",
            "ProduceHIF__ProduceHIFButton",
            "ProduceHIF__ProduceSkipChatFlag",
            "ProduceHIF__ProduceSkip",
            "ProduceHIF__Click_1",
        ):
            self.assertIn(required_endgame_node, r1_bare, required_endgame_node)

    def test_pipeline_no_dangling_refs_no_crlf_and_endgame_graph_closed(self):
        self.assertNotIn(b"\r\n", self.hif_bytes, "HIF.json 必须保持 LF 换行")

        all_nodes = set(self.hif.keys())
        for owner, node in self.hif.items():
            if not isinstance(node, dict):
                continue
            for field in ("next", "on_error"):
                targets = node.get(field) or []
                if isinstance(targets, str):
                    targets = [targets]
                for edge in targets:
                    if not isinstance(edge, str):
                        continue
                    target = _strip_prefix(edge)
                    self.assertIn(target, all_nodes, f"{owner}.{field} -> {edge} 指向不存在节点")

            for edge in node.get("next") or []:
                if not isinstance(edge, str) or not edge.startswith("[JumpBack]"):
                    continue
                target_name = _strip_prefix(edge)
                target = self.hif[target_name]
                rec = target.get("recognition")
                is_direct = rec == "DirectHit" or (isinstance(rec, dict) and rec.get("type") == "DirectHit")
                if is_direct:
                    self.assertIsInstance(target.get("max_hit"), int, f"{owner} -> {edge}")
                    self.assertGreater(target["max_hit"], 0, f"{owner} -> {edge}")

        # 收尾节点下的 [JumpBack] 子节点均不得逃逸回 ProduceEntryHIF
        for parent in (
            "ProduceHIF__ProduceHIFRound1Transition",
            "ProduceHIF__ProduceEnd",
            "ProduceHIF__ProduceGeneration",
            "ProduceHIF__ProduceHIFFinalVictory",
            "ProduceHIF__ProduceHIFFinalDefeat",
            "ProduceHIF__ProduceHIFFailedEnd",
            "ProduceHIF__ProduceHIFFailedStop",
            "ProduceHIF__ProduceHIFDefeatEnd",
            "ProduceHIF__ProduceHIFDefeatStop",
            "ProduceHIF__ProduceHIFFinishedFlag",
            "ProduceHIF__ProduceHIFDefeatFinishedFlag",
            "ProduceHIF__ProduceFinished",
            "ProduceHIF__ProduceHIFDefeatFinished",
        ):
            for edge in self.hif[parent]["next"]:
                if isinstance(edge, str) and edge.startswith("[JumpBack]"):
                    target_name = _strip_prefix(edge)
                    target_next = self.hif[target_name].get("next") or []
                    self.assertNotIn("ProduceHIF__ProduceEntryHIF", target_next, f"{parent} -> {edge}")

    def test_safe_scenes_includes_reward_received_popup_and_common_has_zero_maa_runtime_imports(self):
        safe_scenes = COMMON._HIF_SAFE_SCENES
        self.assertIn("ProduceHIFRewardReceivedPopup", safe_scenes)
        self.assertEqual(
            safe_scenes.index("ProduceHIFRewardReceivedPopup"),
            safe_scenes.index("ProduceHIFRankingPtPopup") + 1,
        )
        self.assertLess(
            safe_scenes.index("ProduceHIFRewardReceivedPopup"),
            safe_scenes.index("ProduceHIFFinishedFlag"),
        )

        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        ctx = NS(
            tasker=NS(stopping=False),
            get_node_data=lambda _name: {"enabled": True},
            run_recognition=lambda name, _img: NS(hit=(name == _REWARD_POPUP_NODE)),
        )
        self.assertEqual(COMMON._hif_safe_scene(ctx, frame), _REWARD_POPUP_NODE)

        # 确认 common.py 遵守零运行时 maa 导入约束（TYPE_CHECKING 分支除外）
        common_path = ROOT / "extensions/hif/agent/hif/action/common.py"
        tree = ast.parse(common_path.read_text(encoding="utf-8"))
        for stmt in tree.body:
            if isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Name) and stmt.test.id == "TYPE_CHECKING":
                continue
            for node in ast.walk(stmt):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name == "maa" or alias.name.startswith("maa."), alias.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod == "maa" or mod.startswith("maa."), mod)


if __name__ == "__main__":
    unittest.main()
