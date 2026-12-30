"""HIF 通用非战斗 UI 纯视觉原语（extensions/hif/ui_vision.py）单元测试。"""
from __future__ import annotations

import ast
import importlib
import importlib.util
import itertools
import math
import pathlib
import re
import sys
import types
import unittest
from dataclasses import dataclass
from unittest.mock import patch

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import ui_vision as uv


def _canvas(bg: tuple[int, int, int] = (70, 70, 70), *, size: tuple[int, int] = (720, 1280)) -> np.ndarray:
    w, h = size
    return np.full((h, w, 3), bg, dtype=np.uint8)


def _paint_box(frame: np.ndarray, box: tuple[int, int, int, int], bgr: tuple[int, int, int]) -> np.ndarray:
    out = frame.copy()
    x, y, w, h = box
    out[y : y + h, x : x + w] = bgr
    return out


def _paint_card_corners(
    frame: np.ndarray,
    box: tuple[int, int, int, int],
    bgr: tuple[int, int, int],
    *,
    corners: tuple[int, ...] = (0, 1, 2, 3),
    inside_only: bool = False,
) -> np.ndarray:
    out = frame.copy()
    x, y, w, h = box
    if inside_only:
        out[y + 4 : y + h - 4, x + 4 : x + w - 4] = bgr
        return out
    pts = ((x, y), (x + w, y), (x, y + h), (x + w, y + h))
    for idx in corners:
        cx, cy = pts[idx]
        top, bottom = max(0, cy - 12), min(out.shape[0], cy + 12)
        left, right = max(0, cx - 12), min(out.shape[1], cx + 12)
        rows, cols = np.ogrid[top:bottom, left:right]
        outside = (cols < x + 2) | (cols >= x + w - 2) | (rows < y + 2) | (rows >= y + h - 2)
        patch = out[top:bottom, left:right]
        patch[outside] = bgr
    return out


class TestNormalizeAndFlatTransition(unittest.TestCase):
    def test_normalize_720p_handles_720p_bgra_scaled_and_rejects_invalid(self):
        base = _canvas((10, 20, 30))
        norm = uv.normalize_720p(base)
        self.assertIsNotNone(norm)
        self.assertEqual(norm.shape, (1280, 720, 3))
        self.assertTrue(np.shares_memory(norm, base))

        bgra = np.full((1280, 720, 4), (10, 20, 30, 255), dtype=np.uint8)
        norm_bgra = uv.normalize_720p(bgra)
        self.assertIsNotNone(norm_bgra)
        self.assertEqual(norm_bgra.shape, (1280, 720, 3))

        for size in ((1080, 1920), (540, 960)):
            scaled = _canvas((40, 80, 120), size=size)
            out = uv.normalize_720p(scaled)
            self.assertIsNotNone(out, size)
            self.assertEqual(out.shape, (1280, 720, 3))

        with patch.object(uv, "cv2", None):
            self.assertIsNotNone(uv.normalize_720p(base))
            self.assertIsNone(uv.normalize_720p(_canvas((40, 80, 120), size=(1080, 1920))))

        for bad in (
            None,
            "not-an-image",
            np.zeros((1280, 720), dtype=np.uint8),
            np.zeros((1280, 720, 2), dtype=np.uint8),
            np.zeros((0, 0, 3), dtype=np.uint8),
            np.zeros((720, 1280, 3), dtype=np.uint8),
            np.zeros((720, 720, 3), dtype=np.uint8),
            np.zeros((1280, 1440, 3), dtype=np.uint8),
        ):
            self.assertIsNone(uv.normalize_720p(bad))

    def test_is_flat_transition_frame_detects_black_white_fade_and_single_pixel_noise(self):
        black = np.zeros((1280, 720, 3), dtype=np.uint8)
        white = np.full((1280, 720, 3), 255, dtype=np.uint8)
        orange_loading = np.full((1280, 720, 3), (45, 140, 250), dtype=np.uint8)
        noisy_black = black.copy()
        noisy_black[0, 0] = (255, 255, 255)
        noisy_white = white.copy()
        noisy_white[10, 10] = (0, 0, 0)
        mild_fade = np.full((1280, 720, 3), 10, dtype=np.uint8)
        mild_fade[:640] = 30  # span == 20

        for flat in (black, white, orange_loading, noisy_black, noisy_white, mild_fade):
            self.assertTrue(uv.is_flat_transition_frame(flat))

        non_flat = np.full((1280, 720, 3), 10, dtype=np.uint8)
        non_flat[:640] = 45  # span == 35 > 20
        self.assertFalse(uv.is_flat_transition_frame(non_flat))
        self.assertFalse(uv.is_flat_transition_frame(None))
        self.assertFalse(uv.is_flat_transition_frame(np.zeros((1280, 720), dtype=np.uint8)))
        self.assertFalse(uv.is_flat_transition_frame(black, max_span=-1))


class TestOrangeAndRetryButtons(unittest.TestCase):
    BOX = (285, 1075, 150, 40)

    def test_bright_orange_mask_boundaries_and_uint8_underflow_safety(self):
        def mask_hit(bgr: tuple[int, int, int]) -> bool:
            patch = np.full((4, 4, 3), bgr, dtype=np.uint8)
            return bool(uv.is_bright_orange_mask(patch).all())

        # 正样本：亮橙启用态与实机边界 R=220
        for bgr in ((56, 141, 255), (77, 179, 252), (50, 124, 230), (100, 90, 220), (110, 195, 230)):
            with self.subTest(ok=bgr):
                self.assertTrue(mask_hit(bgr))

        # 负样本：压暗橙 R=219/186、高绿黄、高蓝冷白（防 uint8 下溢）、R-B < 120
        for bgr in (
            (70, 115, 219),
            (77, 116, 186),
            (76, 115, 186),
            (75, 113, 185),
            (40, 196, 240),
            (40, 89, 240),
            (111, 140, 240),
            (101, 140, 220),
            (235, 232, 228),
            (160, 160, 160),
        ):
            with self.subTest(reject=bgr):
                self.assertFalse(mask_hit(bgr))

    def test_classify_orange_button_state_no_dead_zone_inset_and_scaling(self):
        bg = _canvas((245, 245, 245))
        # 实机启用亮橙（含 0.90x 轻暗）-> ready
        for bgr in ((56, 141, 255), (45, 140, 250), (50, 127, 230), (70, 125, 220)):
            with self.subTest(ready=bgr):
                frame = _paint_box(bg, self.BOX, bgr)
                self.assertEqual(uv.classify_orange_button_state(frame, self.BOX), "ready")
                self.assertTrue(uv.is_bright_orange_button_enabled(frame, self.BOX))

                scaled = cv2.resize(frame, (1080, 1920))
                self.assertEqual(uv.classify_orange_button_state(scaled, self.BOX), "ready")
                self.assertTrue(uv.is_bright_orange_button_enabled(scaled, self.BOX))

        # 实机压暗禁用橙（含 B<35 与 R∈[155,219] 无死区）-> dimmed
        for bgr in (
            (77, 116, 186),
            (76, 115, 186),
            (75, 113, 185),
            (15, 90, 191),
            (70, 115, 219),
            (35, 65, 160),
            (40, 80, 155),
        ):
            with self.subTest(dimmed=bgr):
                frame = _paint_box(bg, self.BOX, bgr)
                self.assertEqual(uv.classify_orange_button_state(frame, self.BOX), "dimmed")
                self.assertFalse(uv.is_bright_orange_button_enabled(frame, self.BOX))

        # 灰显禁用 -> gray；冷白/纯黄 -> inactive
        gray_frame = _paint_box(bg, self.BOX, (155, 155, 155))
        self.assertEqual(uv.classify_orange_button_state(gray_frame, self.BOX), "gray")
        self.assertFalse(uv.is_bright_orange_button_enabled(gray_frame, self.BOX))

        for inactive_bgr in ((235, 232, 228), (40, 220, 235), (165, 205, 215)):
            frame = _paint_box(bg, self.BOX, inactive_bgr)
            self.assertEqual(uv.classify_orange_button_state(frame, self.BOX), "inactive")
            self.assertFalse(uv.is_bright_orange_button_enabled(frame, self.BOX))

        # 全屏纯色过渡/加载（黑/白/全屏橙 NOW LOADING）必须判 inactive
        for solid in (
            np.zeros((1280, 720, 3), dtype=np.uint8),
            np.full((1280, 720, 3), 255, dtype=np.uint8),
            np.full((1280, 720, 3), (45, 140, 250), dtype=np.uint8),
        ):
            self.assertEqual(uv.classify_orange_button_state(solid, self.BOX), "inactive")
            self.assertFalse(uv.is_bright_orange_button_enabled(solid, self.BOX))

        # inset=True 防框外/边缘渗色：仅按钮最外 3px 边框带亮橙、内部灰色 -> inset=True 判 gray/False
        bleed = _paint_box(bg, self.BOX, (45, 140, 250))
        x, y, w, h = self.BOX
        bleed[y + 3 : y + h - 3, x + 6 : x + w - 6] = (155, 155, 155)
        self.assertEqual(uv.classify_orange_button_state(bleed, self.BOX, inset=True), "gray")
        self.assertFalse(uv.is_bright_orange_button_enabled(bleed, self.BOX, inset=True))

        # 非数组返回 unknown（is_bright_orange_button_enabled 仍安全返 False）；横屏返 inactive
        self.assertEqual(uv.classify_orange_button_state(None, self.BOX), "unknown")
        self.assertEqual(uv.classify_orange_button_state(object(), self.BOX), "unknown")
        self.assertFalse(uv.is_bright_orange_button_enabled(None, self.BOX))
        landscape = np.full((720, 1280, 3), (45, 140, 250), dtype=np.uint8)
        self.assertEqual(uv.classify_orange_button_state(landscape, self.BOX), "inactive")
        self.assertFalse(uv.is_bright_orange_button_enabled(landscape, self.BOX))

    def test_is_retry_button_enabled_accepts_orange_cyan_white_and_rejects_disabled_and_flat(self):
        bg = _canvas((40, 45, 50))
        box = (32, 1112, 156, 42)
        for ok_bgr in ((45, 140, 250), (235, 205, 40), (220, 195, 65), (248, 249, 249)):
            with self.subTest(ok=ok_bgr):
                frame = _paint_box(bg, box, ok_bgr)
                self.assertTrue(uv.is_retry_button_enabled(frame, box))
                self.assertTrue(uv.is_retry_button_enabled(cv2.resize(frame, (1080, 1920)), box))

        # allow_white=False 时仅接受亮橙/亮青
        white_btn = _paint_box(bg, box, (248, 249, 249))
        self.assertFalse(uv.is_retry_button_enabled(white_btn, box, allow_white=False))

        # 拒绝暗橙/米黄/黄绿/置灰/全屏平帧
        for bad_bgr in ((60, 100, 210), (76, 115, 186), (165, 205, 215), (95, 215, 215), (184, 184, 184)):
            with self.subTest(bad=bad_bgr):
                self.assertFalse(uv.is_retry_button_enabled(_paint_box(bg, box, bad_bgr), box))

        for flat in (
            np.zeros((1280, 720, 3), dtype=np.uint8),
            np.full((1280, 720, 3), 255, dtype=np.uint8),
            np.full((1280, 720, 3), (45, 140, 250), dtype=np.uint8),
            np.full((1280, 720, 3), (235, 205, 40), dtype=np.uint8),
        ):
            self.assertFalse(uv.is_retry_button_enabled(flat, box))


class TestOptionBandsAndCardOrangeSelection(unittest.TestCase):
    def test_detect_orange_option_bands_survives_dimming_and_long_text_rejects_bleed(self):
        frame = _canvas((70, 70, 70))
        # 标准橙条 [52, 750, 616, 76]，中间叠加占宽 38% 的长白字
        frame[750:826, 52:668] = (40, 155, 250)
        frame[774:802, 230:358] = (250, 250, 250)
        bands = uv.detect_orange_option_bands(frame)
        self.assertEqual(bands, [(52, 750, 616, 76)])
        self.assertTrue(uv.is_row_orange_selected(frame, bands[0]))

        # 0.85x 轻暗与 1080p 缩放仍稳定识别
        dim85 = np.clip(frame.astype(np.float32) * 0.85, 0, 255).astype(np.uint8)
        self.assertEqual(uv.detect_orange_option_bands(dim85), [(52, 750, 616, 76)])
        self.assertEqual(len(uv.detect_orange_option_bands(cv2.resize(frame, (1080, 1920)))), 1)

        # 纯黄条、单侧橙斑与全屏橙平帧均拒绝
        yellow = _canvas((70, 70, 70))
        yellow[750:826, 52:668] = (40, 205, 240)
        self.assertEqual(uv.detect_orange_option_bands(yellow), [])

        one_side = _canvas((70, 70, 70))
        one_side[750:826, 210:370] = (40, 155, 250)
        self.assertEqual(uv.detect_orange_option_bands(one_side), [])

        solid_orange = np.full((1280, 720, 3), (40, 155, 250), dtype=np.uint8)
        self.assertEqual(uv.detect_orange_option_bands(solid_orange), [])

    def test_has_upper_option_slot_survives_dim_and_rejects_local_white_clothes(self):
        # 完整上行白选项条（1.0x 与 0.80x 轻暗及 1080p）-> True
        frame = _canvas((70, 70, 70))
        frame[662:726, 58:662] = (242, 242, 242)
        frame[686:706, 160:320] = (45, 45, 45)  # 模拟黑色日语选项文案
        self.assertTrue(uv.has_upper_option_slot(frame))
        dim80 = np.clip(frame.astype(np.float32) * 0.80, 0, 255).astype(np.uint8)
        self.assertTrue(uv.has_upper_option_slot(dim80))
        self.assertTrue(uv.has_upper_option_slot(cv2.resize(frame, (1080, 1920))))

        # 仅左侧白衣贴边（x=62:80 局部纯白，主体为暗色背景）-> False
        white_clothes = _canvas((70, 70, 70))
        white_clothes[682:714, 62:80] = (245, 245, 245)
        self.assertFalse(uv.has_upper_option_slot(white_clothes))

        # 纯白平帧 -> False
        self.assertFalse(uv.has_upper_option_slot(np.full((1280, 720, 3), 255, dtype=np.uint8)))

    def test_is_card_orange_selected_survives_dim_and_rejects_yellow_white_and_inside_bleed(self):
        box = (158, 823, 124, 124)
        base = _canvas((90, 90, 90))
        ok = _paint_card_corners(base, box, (45, 155, 245))
        self.assertTrue(uv.is_card_orange_selected(ok, box))
        dim80 = np.clip(ok.astype(np.float32) * 0.80, 0, 255).astype(np.uint8)
        self.assertTrue(uv.is_card_orange_selected(dim80, box))
        self.assertTrue(uv.is_card_orange_selected(cv2.resize(ok, (1080, 1920)), box))

        # 缺一角、仅卡内橙色、纯黄角、纯白角、全屏橙加载 -> False
        self.assertFalse(uv.is_card_orange_selected(_paint_card_corners(base, box, (45, 155, 245), corners=(0, 1, 2)), box))
        self.assertFalse(uv.is_card_orange_selected(_paint_card_corners(base, box, (45, 155, 245), inside_only=True), box))
        self.assertFalse(uv.is_card_orange_selected(_paint_card_corners(base, box, (50, 200, 240)), box))
        self.assertFalse(uv.is_card_orange_selected(_paint_card_corners(base, box, (250, 250, 250)), box))
        self.assertFalse(uv.is_card_orange_selected(np.full((1280, 720, 3), (45, 155, 245), dtype=np.uint8), box))


class _FakeMaaRect:
    """严格模拟 maafw 5.16.1 Rect：无 __len__、无 __bool__、非 list/tuple 子类。"""

    def __init__(self, x: int, y: int, w: int, h: int) -> None:
        self.x = x
        self.y = y
        self.w = w
        self.h = h

    def __iter__(self):
        return iter((self.x, self.y, self.w, self.h))

    def __getitem__(self, idx: int) -> int:
        return (self.x, self.y, self.w, self.h)[idx]


class _FakeIterOnlyRect:
    def __init__(self, vals):
        self._vals = tuple(vals)

    def __iter__(self):
        return iter(self._vals)


@dataclass
class _FakeAttrOnlyRect:
    x: int
    y: int
    w: int
    h: int


class TestCoerceBoxAndFakeMaaRect(unittest.TestCase):
    def test_fake_maa_rect_contract(self):
        zero = _FakeMaaRect(0, 0, 0, 0)
        self.assertFalse(hasattr(zero, "__len__"))
        self.assertFalse(hasattr(zero, "__bool__"))
        self.assertFalse(isinstance(zero, (list, tuple)))
        self.assertTrue(bool(zero))

    def test_coerce_box4_and_coerce_coords_edge_cases(self):
        rect = _FakeMaaRect(10, 20, 150, 40)
        zero = _FakeMaaRect(0, 0, 0, 0)
        self.assertEqual(uv.coerce_box4(rect), (10, 20, 150, 40))
        self.assertEqual(uv.coerce_box4(_FakeIterOnlyRect((10, 20, 150, 40))), (10, 20, 150, 40))
        self.assertEqual(uv.coerce_box4(_FakeAttrOnlyRect(10, 20, 150, 40)), (10, 20, 150, 40))
        self.assertEqual(uv.coerce_box4(np.array([10, 20, 150, 40], dtype=np.int32)), (10, 20, 150, 40))
        self.assertEqual(uv.coerce_box4((10.0, 20.0, 150.0, 40.0)), (10, 20, 150, 40))
        self.assertIsNone(uv.coerce_box4(zero))
        self.assertEqual(uv.coerce_box4(zero, require_positive=False), (0, 0, 0, 0))
        self.assertIsNone(uv.coerce_box4(_FakeMaaRect(10, 20, 0, 40)))
        self.assertIsNone(uv.coerce_box4(_FakeMaaRect(10, 20, 150, -1)))

        for bad in (
            None,
            "1234",
            b"1234",
            bytearray(b"1234"),
            {"x": 1, "y": 2, "w": 3, "h": 4},
            {1, 2, 3, 4},
            np.zeros((2, 2), dtype=np.int32),
            np.array(42),
            (1, 2, 3),
            (1, 2, 3, 4, 5),
            (1, 2, math.nan, 4),
            (1, 2, math.inf, 4),
            (True, False, 10, 10),
            itertools.count(),
        ):
            with self.subTest(bad=repr(bad)):
                self.assertIsNone(uv.coerce_box4(bad))

        self.assertEqual(uv.coerce_coords((12, 34)), (12, 34))
        self.assertEqual(uv.coerce_coords(rect, min_len=2), (10, 20, 150, 40))
        self.assertEqual(uv.coerce_coords(zero, min_len=2), (0, 0, 0, 0))
        self.assertEqual(uv.coerce_coords(_FakeIterOnlyRect((5, 6)), min_len=2), (5, 6))
        self.assertIsNone(uv.coerce_coords((12,), min_len=2))
        self.assertIsNone(uv.coerce_coords(itertools.count(), min_len=2))
        self.assertIsNone(uv.coerce_coords("12", min_len=2))
        self.assertIsNone(uv.coerce_coords({"x": 1, "y": 2}, min_len=2))
        self.assertIsNone(uv.coerce_coords(np.zeros((2, 2), dtype=np.int32), min_len=2))

    def test_ui_vision_functions_accept_fake_maa_rect_and_reject_zero_rect(self):
        bg = _canvas((70, 70, 70))
        btn_box = (285, 1075, 150, 40)
        btn_rect = _FakeMaaRect(*btn_box)
        zero_rect = _FakeMaaRect(0, 0, 0, 0)

        btn_frame = _paint_box(bg, btn_box, (56, 141, 255))
        self.assertEqual(uv.classify_orange_button_state(btn_frame, btn_rect), "ready")
        self.assertTrue(uv.is_bright_orange_button_enabled(btn_frame, btn_rect))
        self.assertTrue(uv.is_retry_button_enabled(btn_frame, btn_rect))
        self.assertEqual(uv.classify_orange_button_state(btn_frame, zero_rect), "inactive")
        self.assertFalse(uv.is_bright_orange_button_enabled(btn_frame, zero_rect))
        self.assertFalse(uv.is_retry_button_enabled(btn_frame, zero_rect))

        row_frame = _canvas((70, 70, 70))
        row_frame[750:826, 52:668] = (40, 155, 250)
        self.assertEqual(uv.detect_orange_option_bands(row_frame, roi=_FakeMaaRect(*uv.ORANGE_OPTION_ROI)), [(52, 750, 616, 76)])
        self.assertEqual(uv.detect_orange_option_bands(row_frame, roi=zero_rect), [])
        self.assertTrue(uv.is_row_orange_selected(row_frame, _FakeMaaRect(52, 750, 616, 76)))
        self.assertFalse(uv.is_row_orange_selected(row_frame, zero_rect))

        upper_frame = _canvas((70, 70, 70))
        upper_frame[662:726, 58:662] = (242, 242, 242)
        self.assertTrue(uv.has_upper_option_slot(upper_frame, left_roi=_FakeMaaRect(*uv.UPPER_OPTION_LEFT_ROI)))
        self.assertFalse(uv.has_upper_option_slot(upper_frame, left_roi=zero_rect))

        card_box = (158, 823, 124, 124)
        card_frame = _paint_card_corners(_canvas((90, 90, 90)), card_box, (45, 155, 245))
        self.assertTrue(uv.is_card_orange_selected(card_frame, _FakeMaaRect(*card_box)))
        self.assertFalse(uv.is_card_orange_selected(card_frame, zero_rect))


class TestUiVisionPurityHygiene(unittest.TestCase):
    def test_zero_maa_import_line_width_and_no_drive_letters(self):
        drive_re = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
        files = (
            ROOT / "extensions" / "hif" / "ui_vision.py",
            ROOT / "extensions" / "hif" / "drink_vision.py",
            ROOT / "extensions" / "hif" / "drink_keep.py",
            pathlib.Path(__file__).resolve(),
        )
        for path in files:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name == "maa" or alias.name.startswith("maa."), f"{path.name}: {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod == "maa" or mod.startswith("maa."), f"{path.name}: {mod}")
            for idx, line in enumerate(text.splitlines(), start=1):
                self.assertLessEqual(len(line), 144, f"{path.name}:{idx} 超过 144 字符")
                self.assertIsNone(drive_re.search(line), f"{path.name}:{idx} 不得含盘符字面量")

        blocked = {k: None for k in ("maa", "maa.context", "maa.custom_action", "maa.agent.agent_server")}
        with patch.dict(sys.modules, blocked):
            mod = importlib.import_module("extensions.hif.ui_vision")
            self.assertIsNotNone(mod)

    def test_stub_numpy_safety_and_recovery_after_transient_stub_import(self):
        stub_np = types.ModuleType("numpy")
        stub_cv2 = types.ModuleType("cv2")
        box = (285, 1075, 150, 40)
        rect = _FakeMaaRect(*box)
        frame = _paint_box(_canvas((70, 70, 70)), box, (56, 141, 255))

        # 1) 真实 stub-numpy 下全部公开入口零 AttributeError
        with patch.object(uv, "np", stub_np):
            self.assertFalse(uv.is_ndarray(frame))
            self.assertEqual(uv.coerce_box4(rect), box)
            self.assertEqual(uv.coerce_coords(rect, min_len=2), box)
            self.assertIsNone(uv.normalize_720p(frame))
            self.assertFalse(uv.is_flat_transition_frame(frame))
            empty_mask = uv.is_bright_orange_mask(frame)
            self.assertEqual(empty_mask.size, 0)
            self.assertEqual(float(empty_mask.sum()), 0.0)
            self.assertEqual(uv.classify_orange_button_state(frame, rect), "unknown")
            self.assertFalse(uv.is_bright_orange_button_enabled(frame, rect))
            self.assertFalse(uv.is_retry_button_enabled(frame, rect))
            self.assertEqual(uv.detect_orange_option_bands(frame), [])
            self.assertFalse(uv.is_row_orange_selected(frame, rect))
            self.assertFalse(uv.has_upper_option_slot(frame))
            self.assertFalse(uv.is_card_orange_selected(frame, rect))

        # 2) 模拟隔离测试中导入期命中空桩 numpy/cv2 后，sys.modules 恢复真实模块时自动切回真实视觉判定
        mod_path = ROOT / "extensions" / "hif" / "ui_vision.py"
        spec = importlib.util.spec_from_file_location("_test_ui_vision_stub_loaded", mod_path)
        assert spec is not None and spec.loader is not None
        stale_uv = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"numpy": stub_np, "cv2": stub_cv2}):
            spec.loader.exec_module(stale_uv)
            self.assertFalse(stale_uv.is_ndarray(frame))
            self.assertIsNone(stale_uv.normalize_720p(frame))
            self.assertEqual(stale_uv.classify_orange_button_state(frame, rect), "unknown")

        # 退出 stub 上下文后 sys.modules 恢复真实 numpy/cv2：720p 与 1080p 视觉原语完整生效
        self.assertTrue(stale_uv.is_ndarray(frame))
        self.assertEqual(stale_uv.classify_orange_button_state(frame, rect), "ready")
        scaled = cv2.resize(frame, (1080, 1920))
        self.assertEqual(stale_uv.classify_orange_button_state(scaled, rect), "ready")
        card_box = (158, 823, 124, 124)
        card_frame = _paint_card_corners(_canvas((90, 90, 90)), card_box, (45, 155, 245))
        self.assertTrue(stale_uv.is_card_orange_selected(card_frame, card_box))
        self.assertTrue(stale_uv.is_flat_transition_frame(np.zeros((1280, 720, 3), dtype=np.uint8)))


if __name__ == "__main__":
    unittest.main()
