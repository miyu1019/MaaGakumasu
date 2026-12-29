"""HIF 日程倒计时 only_rec 兜底与结算生成跨页防误点回归测试。"""
from __future__ import annotations

import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from test_hif_behavior import COMMON, MODULES, PRODUCE

SCHEDULE = MODULES["schedule"]


class ScheduleDayCounterAndSettlementClickTest(unittest.TestCase):
    def test_read_day_counter_uses_primary_and_falls_back_to_only_rec(self):
        action = SCHEDULE.ProduceHIF__ProduceHIFLessonAuto()
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)

        # 1) 主匹配 \d+日 命中时不触发 only_rec 兜底
        calls = []

        def primary_rec(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            calls.append(param)
            return NS(hit=True, filtered_results=[NS(text="3日", box=[80, 86, 56, 36], score=0.95)])

        self.assertEqual(action._read_day_counter(NS(run_recognition=primary_rec), frame), 3)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("only_rec", calls[0])

        # 2) 主匹配漏检时，触发 only_rec=True 紧贴 [75, 79, 38, 50] ^[1-6]$ 且 score>=0.9 命中
        calls.clear()

        def fallback_rec(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            calls.append(param)
            if param.get("only_rec"):
                return NS(hit=True, best_result=NS(text="1", score=0.95), filtered_results=[])
            return NS(hit=False, filtered_results=[])

        self.assertEqual(action._read_day_counter(NS(run_recognition=fallback_rec), frame), 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["roi"], [75, 79, 38, 50])
        self.assertEqual(calls[1]["expected"], "^[1-6]$")
        self.assertTrue(calls[1]["only_rec"])

        # 3) only_rec 置信度不足 (<0.9) 或数字越界 ("7") 均拒绝，返回 None
        for bad_text, bad_score in (("1", 0.85), ("7", 0.99), ("0", 0.99)):
            def bad_rec(node, _img, pipeline_override=None, t=bad_text, s=bad_score):
                param = pipeline_override[node]
                if param.get("only_rec"):
                    return NS(hit=True, best_result=NS(text=t, score=s), filtered_results=[NS(text=t, score=s)])
                return NS(hit=False, filtered_results=[])

            self.assertIsNone(action._read_day_counter(NS(run_recognition=bad_rec), frame), (bad_text, bad_score))

    def test_click_reco_box_re_verifies_generation_nodes_before_clicking(self):
        action = PRODUCE.ProduceHIF__ProduceHIFClickRecoBoxAuto()
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)

        # 1) ProduceGeneration 在 pre_wait_freezes 后画面已切走（重识别不命中）-> 跳过点击不误点
        clicks = []
        rec_nodes = []

        def ctx_for(hit: bool, fresh_box=None):
            return NS(
                tasker=NS(
                    stopping=False,
                    controller=NS(
                        post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                        post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                    ),
                ),
                run_recognition=lambda node, _img: rec_nodes.append(node) or NS(hit=hit, box=fresh_box),
            )

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(
                action.run(
                    ctx_for(False),
                    NS(node_name="ProduceHIF__ProduceGeneration", box=[310, 945, 100, 60]),
                )
            )
            self.assertEqual(rec_nodes, ["ProduceHIF__ProduceGeneration"])
            self.assertEqual(clicks, [])

            # 2) 重识别仍命中且返回新坐标 -> 点击最新识别框中心
            rec_nodes.clear()
            self.assertTrue(
                action.run(
                    ctx_for(True, fresh_box=[320, 950, 100, 60]),
                    NS(node_name="ProduceHIF__ProduceHIFDefeatGenerate", box=[310, 945, 100, 60]),
                )
            )
            self.assertEqual(rec_nodes, ["ProduceHIF__ProduceHIFDefeatGenerate"])
            self.assertEqual(clicks, [(370, 980)])

            # 3) 非生成节点（如 ProduceHIFPhotoMemoryFlag）直接点前序框，不额外重截重认
            rec_nodes.clear()
            clicks.clear()
            self.assertTrue(
                action.run(
                    ctx_for(False),
                    NS(node_name="ProduceHIF__ProduceHIFPhotoMemoryFlag", box=[240, 1110, 240, 80]),
                )
            )
            self.assertEqual(rec_nodes, [])
            self.assertEqual(clicks, [(360, 1150)])


if __name__ == "__main__":
    unittest.main()
