"""HIF 视觉高精度手牌总张数（hand_card_count 格点双校验）与感知层透出单元测试。"""
from __future__ import annotations

import ast
import importlib
import pathlib
import re
import sys
import unittest
from unittest.mock import patch

import numpy as np

from extensions.hif import battle_vision as bv
from extensions.hif import hud_vision as hv
from extensions.hif.battle_engine import (
    BattlePerceptionEngine,
    FastFrameMetrics,
    HudState,
    clear_task_live_gallery,
    get_task_live_gallery,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


def _box_from_cx(cx: float, *, y: int = 884, w: int = 188, h: int = 250) -> list[int]:
    return [int(round(cx - w * 0.5)), y, w, h]


def _make_hand_frame(boxes: list[tuple[list[int], bool]]) -> np.ndarray:
    """构造 720×1280 测试手牌帧：(box, is_bright_playable)。"""
    frame = np.full((1280, 720, 3), 35, dtype=np.uint8)
    for idx, (box, bright) in enumerate(boxes):
        bx, by, bw, bh = box
        if bright:
            rng = np.random.default_rng(100 + idx)
            frame[by : by + bh, bx : bx + bw] = rng.integers(50, 195, size=(bh, bw, 3), dtype=np.uint8)
            bot = min(1280, by + bh, 1134)
            frame[bot - 32 : bot, bx : bx + bw] = (245, 245, 245)
            frame[bot - 22 : bot - 10, bx + 14 : bx + min(bw - 14, 108) : 4] = (25, 25, 25)
        else:
            frame[by : by + bh, bx : bx + bw] = (65, 65, 65)
    return frame


class HandCountBoundaryTests(unittest.TestCase):
    def test_zero_maa_import_and_zero_drive_paths(self):
        targets = (
            ROOT / "extensions" / "hif" / "battle_vision.py",
            ROOT / "extensions" / "hif" / "hud_vision.py",
            ROOT / "extensions" / "hif" / "battle_engine" / "types.py",
            ROOT / "extensions" / "hif" / "battle_engine" / "perception.py",
            pathlib.Path(__file__).resolve(),
        )
        for path in targets:
            src = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"[A-Za-z]:\\", src), f"hardcoded drive path in {path.name}")
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name == "maa" or alias.name.startswith("maa."), path.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod == "maa" or mod.startswith("maa."), path.name)

        submods = (
            "extensions.hif.battle_vision",
            "extensions.hif.hud_vision",
            "extensions.hif.battle_engine.types",
            "extensions.hif.battle_engine.perception",
        )
        sentinel = object()
        saved_parent_attrs = []
        for m in submods:
            parent_name, attr = m.rsplit(".", 1)
            parent_mod = sys.modules.get(parent_name)
            if parent_mod is not None:
                saved_parent_attrs.append((parent_name, attr, getattr(parent_mod, attr, sentinel)))
        saved = {m: sys.modules.pop(m) for m in list(sys.modules) if m in submods}
        blocked = {k: None for k in list(sys.modules) if k == "maa" or k.startswith("maa.")}
        try:
            with patch.dict(sys.modules, blocked), patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
                for m in submods:
                    self.assertIsNotNone(importlib.import_module(m))
        finally:
            for m in submods:
                sys.modules.pop(m, None)
            sys.modules.update(saved)
            for parent_name, attr, orig in saved_parent_attrs:
                parent_mod = sys.modules.get(parent_name)
                if parent_mod is None:
                    continue
                if orig is sentinel:
                    if hasattr(parent_mod, attr):
                        delattr(parent_mod, attr)
                else:
                    setattr(parent_mod, attr, orig)

        self.assertIs(getattr(sys.modules["extensions.hif"], "battle_vision"), bv)
        self.assertIs(getattr(sys.modules["extensions.hif"], "hud_vision"), hv)


class HandLatticeAndCountTests(unittest.TestCase):
    def test_canonical_lattices_l1_to_l5_exact_and_jitter(self):
        self.assertEqual(
            bv.HAND_SLOT_LATTICES,
            {
                1: (360.0,),
                2: (252.0, 468.0),
                3: (143.0, 360.0, 577.0),
                4: (113.0, 277.0, 442.0, 606.0),
                5: (113.0, 236.0, 360.0, 483.0, 606.0),
            },
        )
        for n, slots in bv.HAND_SLOT_LATTICES.items():
            # 精确匹配与无序输入
            self.assertEqual(bv.match_hand_lattice(slots), n)
            self.assertEqual(bv.match_hand_lattice(list(reversed(slots))), n)
            boxes = [_box_from_cx(cx) for cx in slots]
            self.assertEqual(bv.infer_hand_card_count(boxes), n)

            # 实机范围抖动（±5px）仍稳定命中
            jittered = [cx + (5.0 if i % 2 == 0 else -4.0) for i, cx in enumerate(slots)]
            self.assertEqual(bv.match_hand_lattice(jittered), n)
            jitter_boxes = [_box_from_cx(cx) for cx in jittered]
            self.assertEqual(bv.infer_hand_card_count(jitter_boxes), n)

    def test_orthogonal_4_vs_5_occlusion_interception(self):
        # 5 张手牌任意缺 1 张（共 5 种漏检组合）均锁死在 L_5，绝不误判为 4
        l5 = bv.HAND_SLOT_LATTICES[5]
        for missing_idx in range(5):
            subset = [cx for idx, cx in enumerate(l5) if idx != missing_idx]
            self.assertEqual(bv.match_hand_lattice(subset), 5, f"missing slot {missing_idx}")
            boxes = [_box_from_cx(cx) for cx in subset]
            self.assertIsNone(bv.infer_hand_card_count(boxes), f"must reject 5->4 missing slot {missing_idx}")

        # 实机实证遮挡漏检样本（槽 3 抬起遮挡槽 4）
        real_5_to_4 = [113.5, 238.0, 360.5, 607.0]
        self.assertEqual(bv.match_hand_lattice(real_5_to_4), 5)
        self.assertIsNone(bv.infer_hand_card_count([_box_from_cx(cx) for cx in real_5_to_4]))

        # 4 张缺 1 张（任意 3-of-4）锁死 L_4，绝不误判为 3
        l4 = bv.HAND_SLOT_LATTICES[4]
        for missing_idx in range(4):
            subset = [cx for idx, cx in enumerate(l4) if idx != missing_idx]
            self.assertEqual(bv.match_hand_lattice(subset), 4, f"4->3 missing slot {missing_idx}")
            self.assertIsNone(bv.infer_hand_card_count([_box_from_cx(cx) for cx in subset]))

        # 3 张缺 1 张（如 [143.5, 360.0]）锁死 L_3，绝不误判为 2
        self.assertEqual(bv.match_hand_lattice([143.5, 360.0]), 3)
        self.assertIsNone(bv.infer_hand_card_count([_box_from_cx(143.5), _box_from_cx(360.0)]))

    def test_lattice_ambiguity_and_invalid_inputs_return_none(self):
        # L_4 与 L_5 共享外槽 (113, 606) 误差完全相等 -> 歧义返回 None
        self.assertIsNone(bv.match_hand_lattice([113.0, 606.0]))
        self.assertIsNone(bv.infer_hand_card_count([_box_from_cx(113.0), _box_from_cx(606.0)]))

        # L_2 (252, 468) 与 L_5 内槽 (236, 483) 中点 -> 误差接近判歧义返回 None
        self.assertIsNone(bv.match_hand_lattice([244.0, 475.5]))

        # L_1 偏离超过 max_slot_err、空输入、超 5 张、重复中心、非有限值均返 None
        self.assertIsNone(bv.match_hand_lattice([]))
        self.assertIsNone(bv.match_hand_lattice([113.0, 236.0, 360.0, 483.0, 606.0, 680.0]))
        self.assertIsNone(bv.match_hand_lattice([360.0, 360.0]))
        self.assertIsNone(bv.match_hand_lattice([340.0]))
        self.assertIsNone(bv.match_hand_lattice([float("nan")]))
        self.assertIsNone(bv.match_hand_lattice([True]))
        self.assertIsNone(bv.match_hand_lattice([360.0], max_slot_err=-1.0))

    def test_dedup_hand_boxes_merges_same_slot_and_preserves_5_card_neighbors(self):
        # 4 张手牌：3 张可打 + 1 张真灰卡 + 2 个同槽重合弱 useless（分别重合槽 0 与 suggestions 宽框槽 2）
        playable = [
            _box_from_cx(442.0, y=872, w=204, h=258),  # suggestions 宽框
            _box_from_cx(113.0),
            _box_from_cx(606.0),
        ]
        useless = [
            _box_from_cx(118.0),                       # 与槽 0 同槽重合
            _box_from_cx(438.0, y=884, w=188, h=250),  # 与 suggestions 槽 2 重合
            _box_from_cx(277.0),                       # 真灰卡独立槽 1
        ]
        merged = bv.dedup_hand_boxes(playable, useless)
        self.assertEqual(len(merged), 4)
        self.assertTrue(all(isinstance(b, tuple) and len(b) == 4 for b in merged))
        # 按中心 x 升序排列，且保留 playable 优先框（槽 2 保留 w=204）
        centers = [b[0] + b[2] * 0.5 for b in merged]
        self.assertEqual(centers, sorted(centers))
        self.assertEqual(merged[2][2], 204)
        self.assertEqual(bv.infer_hand_card_count(playable, useless), 4)

        # 5 张相邻卡（步距 123px）绝不被误去重
        five_playable = [_box_from_cx(cx) for cx in (113.0, 360.0, 606.0)]
        five_useless = [_box_from_cx(cx) for cx in (236.0, 483.0)]
        merged_5 = bv.dedup_hand_boxes(five_playable, five_useless)
        self.assertEqual(len(merged_5), 5)
        self.assertEqual(bv.infer_hand_card_count(five_playable, five_useless), 5)

    def test_hard_gates_overflow_and_no_cards_confirmed(self):
        four_boxes = [_box_from_cx(cx) for cx in bv.HAND_SLOT_LATTICES[4]]
        self.assertEqual(bv.infer_hand_card_count(four_boxes), 4)
        self.assertIsNone(bv.infer_hand_card_count(four_boxes, card_detail_open=True))
        self.assertIsNone(bv.infer_hand_card_count(four_boxes, flashing=True))
        self.assertIsNone(bv.infer_hand_card_count(four_boxes, has_flight_boxes=True))
        self.assertIsNone(bv.infer_hand_card_count(four_boxes, has_relaxed_edge=True))
        self.assertIsNone(bv.infer_hand_card_count(four_boxes, rest_geometry_ok=False))

        # 超过 5 框返 None
        six_boxes = [_box_from_cx(x) for x in (60.0, 170.0, 280.0, 390.0, 500.0, 620.0)]
        self.assertIsNone(bv.infer_hand_card_count(six_boxes))

        # 0 张手牌仅当 no_cards_confirmed=True 且硬门禁全过时返 0
        self.assertIsNone(bv.infer_hand_card_count([], ()))
        self.assertEqual(bv.infer_hand_card_count([], (), no_cards_confirmed=True), 0)
        self.assertIsNone(bv.infer_hand_card_count([], (), no_cards_confirmed=True, flashing=True))
        self.assertIsNone(bv.infer_hand_card_count([], (), no_cards_confirmed=True, card_detail_open=True))


class HudSnapshotAndConditionTests(unittest.TestCase):
    def test_snapshot_roundtrip_and_metric_sets_compat(self):
        # 不污染 FIXED NUMERIC_GAUGE_METRICS，独立归入 EXTENDED_NUMERIC_METRICS
        self.assertNotIn("hand_card_count", hv.NUMERIC_GAUGE_METRICS)
        self.assertIn("hand_card_count", hv.EXTENDED_NUMERIC_METRICS)
        self.assertIn("hand_card_count", hv.ALL_HUD_METRICS)
        self.assertNotIn("additional_card_uses", hv.ALL_HUD_METRICS)

        empty = hv.BattleHudSnapshot()
        self.assertIsNone(empty.hand_card_count)
        self.assertIsNone(empty.get_metric("hand_card_count"))
        self.assertIn("hand_card_count", empty.to_dict())
        self.assertIsNone(empty.to_dict()["hand_card_count"])
        self.assertIsNone(hv.BattleHudSnapshot.from_dict({}).hand_card_count)

        # 0..5 合法往返；负数/bool/float 归一为 None
        for val in (0, 4, 5):
            snap = hv.BattleHudSnapshot(hand_card_count=val)
            self.assertEqual(snap.hand_card_count, val)
            self.assertEqual(snap.get_metric("hand_card_count"), val)
            restored = hv.BattleHudSnapshot.from_dict(snap.to_dict())
            self.assertEqual(restored.hand_card_count, val)

        for bad in (-1, True, False, 4.0, "4"):
            self.assertIsNone(hv.BattleHudSnapshot(hand_card_count=bad).hand_card_count)
            self.assertIsNone(hv.BattleHudSnapshot.from_dict({"hand_card_count": bad}).hand_card_count)

    def test_validate_and_evaluate_hud_condition_failsafe(self):
        for op in ("<", "<=", "==", "!=", ">=", ">"):
            cond = {"metric": "hand_card_count", "op": op, "value": 4}
            self.assertEqual(hv.validate_hud_condition(cond), [], f"should accept {cond}")

        self.assertEqual(hv.validate_hud_condition({"metric": "hand_card_count", "op": "==", "value": 0}), [])

        for bad_cond in (
            {"metric": "hand_card_count", "op": "<=", "value": -1},
            {"metric": "hand_card_count", "op": "<=", "value": 4.5},
            {"metric": "hand_card_count", "op": "<=", "value": True},
            {"metric": "hand_card_count", "op": "in", "value": [4]},
        ):
            self.assertTrue(hv.validate_hud_condition(bad_cond), f"should reject {bad_cond}")

        # hand_card_count is None 时全部比较符（含 !=）严格 Fail-Safe 返 False
        snap_none = hv.BattleHudSnapshot()
        for op in ("<", "<=", "==", "!=", ">=", ">"):
            cond = {"metric": "hand_card_count", "op": op, "value": 4}
            self.assertFalse(hv.evaluate_condition(cond, snap_none), f"evaluate_condition None {op}")
            self.assertFalse(hv.evaluate_hud_condition(cond, snap_none), f"evaluate_hud_condition None {op}")

        snap_4 = hv.BattleHudSnapshot(hand_card_count=4)
        self.assertTrue(hv.evaluate_hud_condition({"metric": "hand_card_count", "op": "<=", "value": 4}, snap_4))
        self.assertTrue(hv.evaluate_hud_condition({"metric": "hand_card_count", "op": "<", "value": 5}, snap_4))
        self.assertTrue(hv.evaluate_hud_condition({"metric": "hand_card_count", "op": "==", "value": 4}, snap_4))
        self.assertTrue(hv.evaluate_hud_condition({"metric": "hand_card_count", "op": "!=", "value": 5}, snap_4))
        self.assertFalse(hv.evaluate_hud_condition({"metric": "hand_card_count", "op": "==", "value": 5}, snap_4))

        snap_5 = hv.BattleHudSnapshot(hand_card_count=5)
        self.assertFalse(hv.evaluate_hud_condition({"metric": "hand_card_count", "op": "<=", "value": 4}, snap_5))
        self.assertTrue(hv.evaluate_hud_condition({"metric": "hand_card_count", "op": "==", "value": 5}, snap_5))

        # extract_required_metrics 支持含 play_sequences.pull_source 在内的嵌套提取
        cfg = {
            "battle": {
                "play_sequences": [
                    {
                        "id": "seq_1",
                        "pull_source": {
                            "drink_ids": [22],
                            "conditions": [{"metric": "hand_card_count", "op": "<=", "value": 4}],
                        },
                    }
                ]
            }
        }
        self.assertEqual(hv.extract_required_metrics(cfg), {"hand_card_count"})


class PerceptionHandCountTests(unittest.TestCase):
    def setUp(self):
        clear_task_live_gallery()

    def tearDown(self):
        clear_task_live_gallery()

    def _run_perceive(
        self,
        frame: np.ndarray,
        detections: list[dict],
        *,
        fast_metrics: FastFrameMetrics | None = None,
        read_hud: bool = True,
    ):
        class _MockYolo:
            def detect(self, _img):
                return list(detections)

        class _MockRec:
            def decode_batch(self, crops):
                return [("", 0.0, 0.0) for _ in crops]

        class _MockHud:
            def read_hud(self, _img, **_kwargs):
                return HudState(remaining_turns=6, remaining_card_uses=1)

        eng = BattlePerceptionEngine(
            base_dir=ROOT,
            yolo_detector=_MockYolo(),
            rec_decoder=_MockRec(),
            hud_reader=_MockHud(),
        )
        gal = get_task_live_gallery(task_id="hand_cnt_test", base_dir=ROOT, load_static=False)
        gal.id_to_name = {}
        gal.name_to_id = {}
        return eng.full_perceive(
            frame,
            fast_metrics=fast_metrics if fast_metrics is not None else FastFrameMetrics(skip_visible=True),
            task_id="hand_cnt_test",
            base_dir=ROOT,
            read_hud=read_hud,
        )

    def test_hud_state_compat_and_full_perceive_4_and_5_with_useless_dedup(self):
        default_hud = HudState(remaining_turns=5)
        self.assertIsNone(default_hud.hand_card_count)
        self.assertIn("hand_card_count", default_hud.to_dict())
        self.assertIsNone(default_hud.to_dict()["hand_card_count"])

        # 4 张手牌：3 张可打 + 1 张暗灰卡 + 1 个同槽弱 useless（去重后仍为 4）
        b0, b1, b2, b3 = (_box_from_cx(cx) for cx in bv.HAND_SLOT_LATTICES[4])
        frame_4 = _make_hand_frame([(b0, True), (b1, False), (b2, True), (b3, True)])
        dets_4 = [
            {"label": "cards", "box": b0, "score": 0.95, "class_id": 0},
            {"label": "useless", "box": [b0[0] + 3, b0[1], b0[2], b0[3]], "score": 0.62, "class_id": 2},
            {"label": "useless", "box": b1, "score": 0.93, "class_id": 2},
            {"label": "cards", "box": b2, "score": 0.94, "class_id": 0},
            {"label": "cards", "box": b3, "score": 0.96, "class_id": 0},
        ]
        st_4 = self._run_perceive(frame_4, dets_4)
        self.assertEqual(st_4.hud.hand_card_count, 4)
        self.assertEqual(st_4.hud.remaining_turns, 6)
        self.assertEqual(st_4.hud.remaining_card_uses, 1)
        self.assertEqual(st_4.to_dict()["hud"]["hand_card_count"], 4)

        # read_hud=False 时同样写出 hud.hand_card_count
        st_4_no_hud = self._run_perceive(frame_4, dets_4, read_hud=False)
        self.assertEqual(st_4_no_hud.hud.hand_card_count, 4)

        # 5 张手牌：含 1 张 suggestions（y=868 静息合法）+ 1 张真灰卡
        l5 = bv.HAND_SLOT_LATTICES[5]
        s0 = _box_from_cx(l5[0], y=868, w=196, h=256)
        s1, s2, s3, s4 = (_box_from_cx(cx) for cx in l5[1:])
        frame_5 = _make_hand_frame([(s0, True), (s1, True), (s2, False), (s3, True), (s4, True)])
        dets_5 = [
            {"label": "suggestions", "box": s0, "score": 0.96, "class_id": 1},
            {"label": "cards", "box": s1, "score": 0.95, "class_id": 0},
            {"label": "useless", "box": s2, "score": 0.94, "class_id": 2},
            {"label": "cards", "box": s3, "score": 0.95, "class_id": 0},
            {"label": "cards", "box": s4, "score": 0.96, "class_id": 0},
        ]
        st_5 = self._run_perceive(frame_5, dets_5)
        self.assertEqual(st_5.hud.hand_card_count, 5)

    def test_full_perceive_failsafe_on_occlusion_and_hard_gates(self):
        # 5 缺 1 落 L_5 格点 -> 必返 None 绝不误判为 4
        occluded_boxes = [_box_from_cx(cx) for cx in (113.5, 238.0, 360.5, 607.0)]
        frame_occ = _make_hand_frame([(b, True) for b in occluded_boxes])
        dets_occ = [{"label": "cards", "box": b, "score": 0.94, "class_id": 0} for b in occluded_boxes]
        st_occ = self._run_perceive(frame_occ, dets_occ)
        self.assertIsNone(st_occ.hud.hand_card_count)

        # 硬门禁：card_detail_open / flashing / flight_boxes / 非静息灰卡抬起 -> 均返 None
        four_boxes = [_box_from_cx(cx) for cx in bv.HAND_SLOT_LATTICES[4]]
        frame_4 = _make_hand_frame([(b, True) for b in four_boxes])
        dets_4 = [{"label": "cards", "box": b, "score": 0.95, "class_id": 0} for b in four_boxes]

        self.assertIsNone(
            self._run_perceive(
                frame_4,
                dets_4,
                fast_metrics=FastFrameMetrics(skip_visible=True, card_detail_open=True),
            ).hud.hand_card_count
        )
        self.assertIsNone(
            self._run_perceive(
                frame_4,
                dets_4,
                fast_metrics=FastFrameMetrics(skip_visible=True, flashing=True),
            ).hud.hand_card_count
        )
        dets_flight = dets_4 + [{"label": "cards", "box": [260, 420, 180, 240], "score": 0.90, "class_id": 0}]
        self.assertIsNone(self._run_perceive(frame_4, dets_flight).hud.hand_card_count)

        # 非静息抬起灰卡（y=848 < 874）触发 rest_geometry_ok=False -> None
        raised_boxes = [four_boxes[0], _box_from_cx(277.0, y=848), four_boxes[2], four_boxes[3]]
        frame_raised = _make_hand_frame([(raised_boxes[0], True), (raised_boxes[1], False), (raised_boxes[2], True), (raised_boxes[3], True)])
        dets_raised = [
            {"label": "cards", "box": raised_boxes[0], "score": 0.95, "class_id": 0},
            {"label": "useless", "box": raised_boxes[1], "score": 0.94, "class_id": 2},
            {"label": "cards", "box": raised_boxes[2], "score": 0.95, "class_id": 0},
            {"label": "cards", "box": raised_boxes[3], "score": 0.95, "class_id": 0},
        ]
        self.assertIsNone(self._run_perceive(frame_raised, dets_raised).hud.hand_card_count)


if __name__ == "__main__":
    unittest.main()
