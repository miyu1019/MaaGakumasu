"""Wave 3 切片 F 回归单测：4 列方框四边梯度补框 square_outline_boxes 与双卡保留 n/m 计数解析。"""
from __future__ import annotations

import importlib
import math
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

import numpy as np

from extensions.hif import battle_vision as bv

ROOT = pathlib.Path(__file__).resolve().parents[1]


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


class _BlockCv2:
    def find_spec(self, name, path=None, target=None):
        if name == "cv2" or name.startswith("cv2."):
            raise ImportError(f"cv2 blocked: {name}")
        return None


def _draw_square_card(
    image: np.ndarray,
    cx: int,
    cy: int,
    *,
    size: int = 132,
    border_bgr: tuple[int, int, int] = (75, 75, 75),
    fill_bgr: tuple[int, int, int] = (145, 165, 195),
    border_px: int = 3,
    corner_cut: int = 10,
) -> list[int]:
    """在 720×1280 浅底合成帧上绘制带圆角缺口的方形卡格并返回 [x, y, size, size]。"""
    x = cx - size // 2
    y = cy - size // 2
    bg = tuple(int(v) for v in image[max(0, y - 4), max(0, x - 4)])
    image[y : y + size, x : x + size] = border_bgr
    inner = max(1, border_px)
    image[y + inner : y + size - inner, x + inner : x + size - inner] = fill_bgr
    if corner_cut > 0:
        c = corner_cut
        image[y : y + c, x : x + c] = bg
        image[y : y + c, x + size - c : x + size] = bg
        image[y + size - c : y + size, x : x + c] = bg
        image[y + size - c : y + size, x + size - c : x + size] = bg
    return [x, y, size, size]


class SquareOutlineBoxesTest(unittest.TestCase):
    def test_recovers_missing_leftmost_and_multiple_columns_without_duplicating_anchors(self):
        frame = np.full((1280, 720, 3), 238, dtype=np.uint8)
        row0 = [_draw_square_card(frame, cx, 569) for cx in bv.SQUARE_GRID_COL_XS]
        row1 = [_draw_square_card(frame, cx, 716) for cx in bv.SQUARE_GRID_COL_XS]

        # 1) 4 列缺最左列 -> 精确补回最左列，不重复已锚定的右侧 3 列
        missing_left = bv.square_outline_boxes(frame, row0[1:])
        self.assertEqual(missing_left, [row0[0]])

        # 2) 已锚定列即使存在轻微检测抖动，也不重复补框
        jittered_anchors = [
            [row0[1][0] + 4, row0[1][1] - 3, row0[1][2] - 4, row0[1][3] + 2],
            [row0[2][0] - 3, row0[2][1] + 2, row0[2][2], row0[2][3]],
            [row0[3][0] + 2, row0[3][1], row0[3][2] - 2, row0[3][3]],
        ]
        self.assertEqual(bv.square_outline_boxes(frame, jittered_anchors), [row0[0]])

        # 3) 4 列全部已锚定时返回空列表
        self.assertEqual(bv.square_outline_boxes(frame, row0), [])

        # 4) 两行分别漏掉不同列（行 0 缺第 0/2 列，行 1 缺第 0/3 列）-> 按从上到下、从左到右补齐
        multi_missing = bv.square_outline_boxes(frame, [row0[1], row0[3], row1[1], row1[2]])
        self.assertEqual(multi_missing, [row0[0], row0[2], row1[0], row1[3]])

        # 5) 支持 EX 风格 118×118 内边框卡格（相对 132px 槽位内缩 7px）
        ex_frame = np.full((1280, 720, 3), 240, dtype=np.uint8)
        ex_row = [_draw_square_card(ex_frame, cx, 569, size=118) for cx in bv.SQUARE_GRID_COL_XS]
        self.assertEqual(bv.square_outline_boxes(ex_frame, ex_row[1:]), [ex_row[0]])

        # 6) 支持直接以行 cy 锚定（无已检测框时扫全行真实方框）与混合 [box, cy] 锚定
        self.assertEqual(bv.square_outline_boxes(frame, [569]), row0)
        self.assertEqual(bv.square_outline_boxes(frame, [row0[1], 716]), [row0[0], row0[2], row0[3], *row1])

        # 7) 同行轻微 y 抖动不因分桶边界颠倒左右顺序
        jitter_row = np.full((1280, 720, 3), 238, dtype=np.uint8)
        b0 = _draw_square_card(jitter_row, 140, 562)  # y=496
        b2 = _draw_square_card(jitter_row, 432, 560)  # y=494 (跨 33px 整除边界)
        self.assertEqual(bv.square_outline_boxes(jitter_row, [561]), [b0, b2])

        # 8) 自定义 col_xs 与 box_size（非 720×1280 固定坐标）
        small = np.full((400, 500, 3), 240, dtype=np.uint8)
        custom_cols = (80, 180, 280, 380)
        c_boxes = [_draw_square_card(small, cx, 200, size=80, corner_cut=6) for cx in custom_cols]
        self.assertEqual(
            bv.square_outline_boxes(small, c_boxes[1:], col_xs=custom_cols, box_size=80),
            [c_boxes[0]],
        )

    def test_single_card_last_row_never_invents_empty_slots(self):
        frame = np.full((1280, 720, 3), 236, dtype=np.uint8)
        row0 = [_draw_square_card(frame, cx, 569) for cx in bv.SQUARE_GRID_COL_XS]
        last_card = _draw_square_card(frame, bv.SQUARE_GRID_COL_XS[0], 716)

        # 末行仅第 0 列有卡且已锚定 -> 右侧 3 个空位严禁造槽
        self.assertEqual(bv.square_outline_boxes(frame, [last_card]), [])

        # 末行仅通过行 cy 锚定 -> 仅返回真实存在的第 0 列单卡，绝不造右侧 3 槽
        self.assertEqual(bv.square_outline_boxes(frame, [716]), [last_card])

        # 首行满 4 列（缺最左列）+ 末行单卡（已锚定）-> 仅补回首行最左列
        self.assertEqual(bv.square_outline_boxes(frame, [*row0[1:], last_card]), [row0[0]])

        # 即使第 0 列与第 2 列均有卡且上下两行均有卡，中间夹着的空第 1 列也不能借邻卡外边误补
        ring_hole = np.full((1280, 720, 3), 236, dtype=np.uint8)
        _draw_square_card(ring_hole, bv.SQUARE_GRID_COL_XS[1], 422)  # 上方邻卡
        left_c = _draw_square_card(ring_hole, bv.SQUARE_GRID_COL_XS[0], 569)
        right_c = _draw_square_card(ring_hole, bv.SQUARE_GRID_COL_XS[2], 569)
        _draw_square_card(ring_hole, bv.SQUARE_GRID_COL_XS[1], 716)  # 下方邻卡
        self.assertEqual(bv.square_outline_boxes(ring_hole, [left_c, right_c]), [])

    def test_rejects_blank_gradient_weak_noise_and_incomplete_edges(self):
        # 1) 纯白/纯灰/纯黑空白背景
        for fill in (0, 128, 240):
            blank = np.full((1280, 720, 3), fill, dtype=np.uint8)
            self.assertEqual(bv.square_outline_boxes(blank, [569]), [])

        # 2) 平滑水平/垂直/双向渐变背景
        yy, xx = np.mgrid[0:1280, 0:720]
        grad = np.stack(
            [
                ((xx * 255) // 719).astype(np.uint8),
                ((yy * 255) // 1279).astype(np.uint8),
                (((xx + yy) * 255) // 1998).astype(np.uint8),
            ],
            axis=2,
        )
        self.assertEqual(bv.square_outline_boxes(grad, [569, 716]), [])

        # 3) 弱对比度方框（边缘跳变 18 < 22.0）必须拒绝
        weak_box = np.full((1280, 720, 3), 200, dtype=np.uint8)
        _draw_square_card(weak_box, 140, 569, border_bgr=(182, 182, 182), fill_bgr=(190, 190, 190))
        self.assertEqual(bv.square_outline_boxes(weak_box, [569]), [])
        # 降低阈值至 18.0 时同一弱框可被检出，验证 edge_threshold 精确生效
        self.assertEqual(len(bv.square_outline_boxes(weak_box, [569], edge_threshold=18.0)), 1)

        # 4) 弱噪点背景（±10 均匀噪声）不得误补
        rng = np.random.default_rng(20261229)
        noisy = np.clip(180 + rng.integers(-10, 11, size=(1280, 720, 3)), 0, 255).astype(np.uint8)
        self.assertEqual(bv.square_outline_boxes(noisy, [569, 716]), [])

        # 5) 底部被截断（高度不足 80%）与缺一条边（仅 3 条直边）的残缺框均必须拒绝
        missing_bottom = np.full((1280, 720, 3), 238, dtype=np.uint8)
        box = _draw_square_card(missing_bottom, 140, 569)
        x, y, w, h = box
        missing_bottom[y + h - 30 : y + h + 5, x - 5 : x + w + 5] = 238
        self.assertEqual(bv.square_outline_boxes(missing_bottom, [569]), [])

        three_edge = np.full((1280, 720, 3), 238, dtype=np.uint8)
        three_edge[y : y + 3, x : x + w] = 60
        three_edge[y : y + h, x : x + 3] = 60
        three_edge[y : y + h, x + w - 3 : x + w] = 60
        self.assertEqual(bv.square_outline_boxes(three_edge, [569]), [])

        # 6) 单条水平/垂直分隔线不得误补
        divider = np.full((1280, 720, 3), 238, dtype=np.uint8)
        divider[503:506, 40:680] = 60
        divider[632:635, 40:680] = 60
        self.assertEqual(bv.square_outline_boxes(divider, [569]), [])

    def test_stub_numpy_and_invalid_inputs_degrade_gracefully_to_empty(self):
        frame = np.full((1280, 720, 3), 238, dtype=np.uint8)
        row0 = [_draw_square_card(frame, cx, 569) for cx in bv.SQUARE_GRID_COL_XS]

        # 1) 类似 test_hif_behavior.py 的极简桩 numpy（无 ndarray/diff/abs/int16）
        stub_np = types.ModuleType("numpy")
        stub_np.arange = lambda start, stop, step: [start]
        with patch.object(bv, "np", stub_np):
            self.assertEqual(bv.square_outline_boxes(frame, row0[1:]), [])
            self.assertEqual(bv.square_outline_boxes(object(), [569]), [])

        # 2) 仅挂了 ndarray 但缺失 diff/int16 的半残桩 numpy
        partial_stub = types.ModuleType("numpy")
        partial_stub.ndarray = np.ndarray
        with patch.object(bv, "np", partial_stub):
            self.assertEqual(bv.square_outline_boxes(frame, row0[1:]), [])

        # 3) 各类非法输入与边界参数不抛异常且返回 []
        self.assertEqual(bv.square_outline_boxes(None, [569]), [])
        self.assertEqual(bv.square_outline_boxes(object(), [569]), [])
        self.assertEqual(bv.square_outline_boxes(np.zeros((1280, 720), dtype=np.uint8), [569]), [])
        self.assertEqual(bv.square_outline_boxes(frame, None), [])
        self.assertEqual(bv.square_outline_boxes(frame, []), [])
        self.assertEqual(bv.square_outline_boxes(frame, [True, "bad", None, [1, 2], [0, 0, -5, 10]]), [])
        self.assertEqual(bv.square_outline_boxes(frame, [569], col_xs=()), [])
        self.assertEqual(bv.square_outline_boxes(frame, [569], box_size=0), [])
        self.assertEqual(bv.square_outline_boxes(frame, [569], edge_threshold=0.0), [])
        self.assertEqual(bv.square_outline_boxes(frame, [569], edge_threshold=math.nan), [])
        self.assertEqual(bv.square_outline_boxes(frame, [569], min_edge_ratio=0.0), [])
        self.assertEqual(bv.square_outline_boxes(frame, [569], min_edge_ratio=1.2), [])


class HoldSelectionCountTest(unittest.TestCase):
    def test_parse_hold_selection_count_valid_variants(self):
        cases = (
            ("0/2", (0, 2)),
            ("1/2", (1, 2)),
            ("2/2", (2, 2)),
            ("０／２", (0, 2)),
            ("１／２", (1, 2)),
            ("２／２", (2, 2)),
            ("保留(1/2)", (1, 2)),
            ("保留（１／２）", (1, 2)),
            ("決定 2/2", (2, 2)),
            ("移動 0/2", (0, 2)),
            ("移动1/2", (1, 2)),
            (" 1 / 2 ", (1, 2)),
            ("決定\n２／２", (2, 2)),
            ("選択中　2/3", (2, 3)),
            ("0/1", (0, 1)),
            ("1/1", (1, 1)),
            ("4/4", (4, 4)),
            ("1／2", (1, 2)),
            ("１/2", (1, 2)),
            ("本領発揮+(2/2)", (2, 2)),
            ("選択 1/2枚", (1, 2)),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(bv.parse_hold_selection_count(text), expected)

    def test_parse_hold_selection_count_rejects_invalid_and_contradictory(self):
        invalid = (
            None,
            12,
            "",
            "   ",
            "保留",
            "決定 2",
            "3/2",
            "３／２",
            "1/0",
            "0/0",
            "2/5",
            "0/5",
            "4/5",
            "1/10",
            "12/2",
            "01/02",
            "00/2",
            "-1/2",
            "－１／２",
            "+1/2",
            "1.5/2",
            "1/2.5",
            "１．１／２",
            "１／２．５",
            "1/2/3",
            "1 / 2 / 3",
            "2026/01/02",
            "0/2 1/2",
            "保留(1/2) 決定(2/2)",
            "保留 3/2 1/2",
            "①/②",
            "²/₂",
        )
        for text in invalid:
            with self.subTest(text=text):
                self.assertIsNone(bv.parse_hold_selection_count(text))

    def test_is_hold_count_satisfied_double_frame_confirmation(self):
        # 双帧一致达标（含半角/全角与前缀混搭）-> 放行
        self.assertTrue(bv.is_hold_count_satisfied("決定 2/2", "決定 2/2"))
        self.assertTrue(bv.is_hold_count_satisfied("保留(2/2)", "２／２"))
        self.assertTrue(bv.is_hold_count_satisfied("移動 1/1", "１／１", required=1))
        self.assertTrue(bv.is_hold_count_satisfied("決定 3/3", "3/3", required=3))
        self.assertTrue(bv.is_hold_count_satisfied("決定 4/4", "4/4", required=4))

        # 动画过渡帧波动 / 少选 / 任一帧不可解析 / 目标数不符 -> 全部拒绝
        self.assertFalse(bv.is_hold_count_satisfied("1/2", "2/2"))
        self.assertFalse(bv.is_hold_count_satisfied("2/2", "1/2"))
        self.assertFalse(bv.is_hold_count_satisfied("1/2", "1/2"))
        self.assertFalse(bv.is_hold_count_satisfied("0/2", "0/2"))
        self.assertFalse(bv.is_hold_count_satisfied("2/2", ""))
        self.assertFalse(bv.is_hold_count_satisfied("", "2/2"))
        self.assertFalse(bv.is_hold_count_satisfied("2/2", None))
        self.assertFalse(bv.is_hold_count_satisfied("3/2", "3/2"))
        self.assertFalse(bv.is_hold_count_satisfied("1/1", "1/1", required=2))
        self.assertFalse(bv.is_hold_count_satisfied("2/2", "2/2", required=1))
        self.assertFalse(bv.is_hold_count_satisfied("2/2", "2/2", required=3))
        self.assertFalse(bv.is_hold_count_satisfied("2/2", "2/2", required=0))
        self.assertFalse(bv.is_hold_count_satisfied("2/2", "2/2", required=5))
        self.assertFalse(bv.is_hold_count_satisfied("1/1", "1/1", required=True))

    def test_new_exports_work_strictly_without_maa_or_cv2(self):
        blocked = {
            key: None
            for key in list(sys.modules)
            if key == "maa" or key.startswith("maa.") or key == "cv2" or key.startswith("cv2.")
        }
        sentinel = object()
        hif_pkg = sys.modules.get("extensions.hif")
        orig_attr = getattr(hif_pkg, "battle_vision", sentinel) if hif_pkg is not None else sentinel
        saved = sys.modules.pop("extensions.hif.battle_vision", None)
        try:
            with patch.dict(sys.modules, blocked), \
                    patch.object(sys, "path", [str(ROOT), *sys.path]), \
                    patch.object(sys, "meta_path", [_BlockMaa(), _BlockCv2(), *sys.meta_path]):
                mod = importlib.import_module("extensions.hif.battle_vision")
            self.assertIsNone(mod.cv2)
            frame = np.full((1280, 720, 3), 238, dtype=np.uint8)
            row0 = [_draw_square_card(frame, cx, 569) for cx in mod.SQUARE_GRID_COL_XS]
            self.assertEqual(mod.square_outline_boxes(frame, row0[1:]), [row0[0]])
            self.assertEqual(mod.parse_hold_selection_count("０／２"), (0, 2))
            self.assertTrue(mod.is_hold_count_satisfied("決定 2/2", "保留（２／２）"))
        finally:
            if saved is None:
                sys.modules.pop("extensions.hif.battle_vision", None)
            else:
                sys.modules["extensions.hif.battle_vision"] = saved
            pkg = hif_pkg if hif_pkg is not None else sys.modules.get("extensions.hif")
            if pkg is not None:
                if orig_attr is sentinel:
                    if hasattr(pkg, "battle_vision"):
                        delattr(pkg, "battle_vision")
                else:
                    setattr(pkg, "battle_vision", orig_attr)


if __name__ == "__main__":
    unittest.main()
