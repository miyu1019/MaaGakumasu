"""纯视觉辅助 battle_vision、战斗识别稳态/提速与开场等待保护回归测试。"""
import sys
import math
import pathlib
import unittest
import importlib
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

TESTS_DIR = pathlib.Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

_ext_hif = sys.modules.get("extensions.hif")
_pre_hif_attrs = set(vars(_ext_hif)) if _ext_hif is not None else set()
from test_hif_behavior import COMMON, PRODUCE  # noqa: E402

if _ext_hif is not None:
    for _attr in set(vars(_ext_hif)) - _pre_hif_attrs:
        if f"extensions.hif.{_attr}" not in sys.modules:
            delattr(_ext_hif, _attr)

ROOT = pathlib.Path(__file__).resolve().parents[1]


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


def _draw_card_title(image: np.ndarray, roi: list[int], pattern: str, *, bg: int = 235, fg: int = 30) -> None:
    """在标题内区绘制确定性高对比字形条纹，用于测试 NCC 字形对比。"""
    from extensions.hif import battle_vision as bv

    x, y, w, h = roi
    image[y : y + h, x : x + w] = bg
    ix, iy, iw, ih = bv.title_inner_roi(roi)
    if pattern == "alpha":
        for col in range(0, iw, 8):
            image[iy + 2 : iy + ih - 2, ix + col : ix + min(col + 3, iw)] = fg
    elif pattern == "beta":
        for row in range(0, ih, 4):
            image[iy + row : iy + min(row + 2, ih), ix + 4 : ix + iw - 4] = fg
    else:
        for idx in range(min(iw, ih)):
            image[iy + idx, ix + idx] = fg


def _make_exam_ring_image(
    total: int,
    remaining: int,
    remaining_types: list[int],
    *,
    outer_flash: bool = False,
    panel_attr: str | None = None,
) -> np.ndarray:
    """构造 720×1280 试镜回合色环合成图（1=Vo 粉红, 2=Da 蓝, 3=Vi 橙黄）。"""
    from extensions.hif import battle_vision as bv

    # BGR 颜色值（满足 _exam_colors 与 _ring_colors 色域判定）
    bgr_map = {
        0: (180, 180, 180),
        1: (160, 80, 240),   # Vo: R=240, G=80, B=160
        2: (240, 140, 60),   # Da: R=60, G=140, B=240
        3: (40, 170, 245),   # Vi: R=245, G=170, B=40
    }
    light_bgr_map = {
        1: (238, 222, 250),  # 浅粉红（白光扫过时内环淡色相）
        2: (250, 232, 220),  # 浅蓝
        3: (218, 242, 252),  # 浅橙黄
    }
    image = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 180, dtype=np.uint8)
    # 顺时针第 0..remaining-1 扇区对应 remaining_types 的逆序
    clockwise_sectors = list(reversed(remaining_types)) + [0] * (total - remaining)
    width = 360.0 / total
    cx, cy = bv.RING_CENTER
    angles = np.radians(np.arange(360))
    for deg in range(360):
        sector_idx = min(int(deg // width), total - 1)
        dist = min(deg % width, width - (deg % width))
        code = 0 if dist < 4 else clockwise_sectors[sector_idx]
        for radius in range(35, 43):
            x = int(round(cx + radius * math.sin(angles[deg])))
            y = int(round(cy - radius * math.cos(angles[deg])))
            if outer_flash and radius >= 39:
                image[y, x] = (255, 255, 255)
            elif outer_flash and code in light_bgr_map:
                image[y, x] = light_bgr_map[code]
            else:
                image[y, x] = bgr_map[code]
    if panel_attr is not None:
        attr_to_code = {"Vo": 1, "Da": 2, "Vi": 3}
        px, py, pw, ph = bv.ATTRIBUTE_COLOR_ROI
        image[py : py + ph, px : px + pw] = bgr_map[attr_to_code[panel_attr]]
    return image


class BattleVisionPureTest(unittest.TestCase):
    def test_battle_vision_imports_strictly_without_maa(self):
        blocked = {key: None for key in list(sys.modules) if key == "maa" or key.startswith("maa.")}
        sentinel = object()
        hif_pkg = sys.modules.get("extensions.hif")
        orig_attr = getattr(hif_pkg, "battle_vision", sentinel) if hif_pkg is not None else sentinel
        saved_mod = sys.modules.pop("extensions.hif.battle_vision", None)
        try:
            with patch.dict(sys.modules, blocked), \
                    patch.object(sys, "path", [str(ROOT), *sys.path]), \
                    patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
                bv = importlib.import_module("extensions.hif.battle_vision")
            self.assertEqual(bv.extra_turn_badge_state(np.zeros((1280, 720, 3), dtype=np.uint8)), "absent")
        finally:
            if saved_mod is None:
                sys.modules.pop("extensions.hif.battle_vision", None)
            else:
                sys.modules["extensions.hif.battle_vision"] = saved_mod
            pkg = hif_pkg if hif_pkg is not None else sys.modules.get("extensions.hif")
            if pkg is not None:
                if orig_attr is sentinel:
                    if hasattr(pkg, "battle_vision"):
                        delattr(pkg, "battle_vision")
                else:
                    setattr(pkg, "battle_vision", orig_attr)

    def test_extra_turn_badge_three_states_and_occluded_protection(self):
        from extensions.hif import battle_vision as bv

        x, y, w, h = bv.EXTRA_TURN_ROI
        # 1) 明确消失 -> absent / 0（不调用 OCR）
        absent = np.zeros((1280, 720, 3), dtype=np.uint8)
        self.assertEqual(bv.extra_turn_badge_state(absent), "absent")
        self.assertEqual(bv.extra_turn_badge(absent, lambda *_: self.fail("absent不应调用OCR")), 0)

        # 2) 明确存在（白底+蓝字达标）-> present / +N
        present = np.zeros((1280, 720, 3), dtype=np.uint8)
        present[y : y + h, x : x + w] = 255
        present[y + 5 : y + 10, x + 5 : x + 12] = (255, 190, 0)
        self.assertEqual(bv.extra_turn_badge_state(present), "present")
        self.assertEqual(bv.extra_turn_badge(present, lambda *_: "+2"), 2)
        self.assertEqual(bv.extra_turn_badge(present, lambda *_: "＋ 1"), 1)
        self.assertIsNone(bv.extra_turn_badge(present, lambda *_: "0"))

        # 3) 半遮挡 / 白光扫过（全白无蓝字、或中间态蓝白不足）-> None（绝不能误判为 0）
        white_flash = np.zeros((1280, 720, 3), dtype=np.uint8)
        white_flash[y : y + h, x : x + w] = 255
        self.assertIsNone(bv.extra_turn_badge_state(white_flash))
        self.assertIsNone(bv.extra_turn_badge(white_flash, lambda *_: "+1"))

        partial = np.zeros((1280, 720, 3), dtype=np.uint8)
        partial[y : y + h, x : x + 12] = 255  # 约 288 像素白底（介于 200~500）
        partial[y + 5 : y + 7, x + 2 : x + 6] = (255, 190, 0)  # 蓝墨不足 25
        self.assertIsNone(bv.extra_turn_badge_state(partial))
        self.assertIsNone(bv.extra_turn_badge(partial, lambda *_: "+1"))

        # 4) 宽边距 ROI 与色相差蓝墨抗漂移：浅青/灰蓝背景绝不能误判为 present
        self.assertEqual(bv.EXTRA_TURN_ROI, (98, 119, 62, 39))
        self.assertEqual(bv.EXTRA_TURN_PIXEL_ROI, (101, 121, 47, 32))
        px, py, pw, ph = bv.EXTRA_TURN_PIXEL_ROI
        for drift_bgr in ((190, 175, 105), (210, 200, 100)):
            drift = np.zeros((1280, 720, 3), dtype=np.uint8)
            drift[py : py + ph, px : px + pw] = 245
            drift[py + 6 : py + 14, px + 6 : px + 16] = drift_bgr
            self.assertIsNone(bv.extra_turn_badge_state(drift), f"浅青/灰漂移不应判为 present: {drift_bgr}")

        # 真实蓝墨 (B>195, G>R+45, B>G+28) + min>235 白底应判为 present
        true_blue = np.zeros((1280, 720, 3), dtype=np.uint8)
        true_blue[py : py + ph, px : px + pw] = 245
        true_blue[py + 6 : py + 12, px + 6 : px + 14] = (235, 165, 50)
        self.assertEqual(bv.extra_turn_badge_state(true_blue), "present")
        seen_rois = []
        self.assertEqual(bv.extra_turn_badge(true_blue, lambda _img, r: seen_rois.append(r) or "+10"), 10)
        self.assertEqual(seen_rois, [[98, 119, 62, 39]])

    def test_extra_turn_pure_blue_stage_light_without_white_pill_is_absent(self):
        from extensions.hif import battle_vision as bv

        px, py, pw, ph = bv.EXTRA_TURN_PIXEL_ROI
        # 1) 纯蓝舞台光扫过 [103,126,46,28] 与整块像素框（white_count=0, blue_ink≈1132..1504）-> 必须判 absent / 0
        for region in ((103, 126, 46, 28), (px, py, pw, ph)):
            rx, ry, rw, rh = region
            pure_blue = np.zeros((1280, 720, 3), dtype=np.uint8)
            pure_blue[ry : ry + rh, rx : rx + rw] = (235, 165, 50)
            self.assertEqual(bv.extra_turn_badge_state(pure_blue), "absent", region)
            self.assertEqual(bv.extra_turn_badge(pure_blue, lambda *_: self.fail("纯蓝舞台光不应调用OCR")), 0)

        # 2) 边界值：white_count == 199 且满蓝墨 -> absent；white_count == 200（白光护栏）-> None
        def paint_white(img: np.ndarray, count: int) -> None:
            full_rows, rem = divmod(count, pw)
            if full_rows:
                img[py : py + full_rows, px : px + pw] = 250
            if rem:
                img[py + full_rows, px : px + rem] = 250

        at_max = np.zeros((1280, 720, 3), dtype=np.uint8)
        at_max[py : py + ph, px : px + pw] = (235, 165, 50)
        paint_white(at_max, bv.EXTRA_TURN_ABSENT_WHITE_MAX)
        self.assertEqual(bv.extra_turn_badge_state(at_max), "absent")

        over_max_blue = np.zeros((1280, 720, 3), dtype=np.uint8)
        over_max_blue[py : py + ph, px : px + pw] = (235, 165, 50)
        paint_white(over_max_blue, bv.EXTRA_TURN_ABSENT_WHITE_MAX + 1)
        self.assertIsNone(bv.extra_turn_badge_state(over_max_blue))

        over_max_white_only = np.zeros((1280, 720, 3), dtype=np.uint8)
        paint_white(over_max_white_only, bv.EXTRA_TURN_ABSENT_WHITE_MAX + 1)
        self.assertIsNone(bv.extra_turn_badge_state(over_max_white_only))

    def test_hand_flash_detection_threshold_and_border_immunity(self):
        from extensions.hif import battle_vision as bv

        box = [100, 900, 180, 240]
        normal = np.full((1280, 720, 3), 140, dtype=np.uint8)
        self.assertFalse(bv.is_card_flashing(normal, box))
        self.assertFalse(bv.is_hand_flash_frame(normal, [(box, 0.95)]))

        # 仅边缘亮白、中心正常不误判
        border_white = normal.copy()
        border_white[900:920, 100:280] = 255
        self.assertFalse(bv.is_card_flashing(border_white, box))

        # 中央被白光动画覆盖 (> 0.96)
        flashing = normal.copy()
        flashing[900:1140, 100:280] = 245
        self.assertTrue(bv.is_card_flashing(flashing, box))
        self.assertTrue(bv.is_hand_flash_frame(flashing, [(box, 0.95)]))
        self.assertTrue(bv.is_hand_flash_frame(flashing, [box]))

    def test_title_ncc_allows_transparent_bg_shift_and_rejects_swap(self):
        from extensions.hif import battle_vision as bv

        roi = bv.title_strip_roi([80, 900, 180, 230])
        self.assertIsNotNone(roi)
        frame1 = np.full((1280, 720, 3), 120, dtype=np.uint8)
        _draw_card_title(frame1, roi, "alpha", bg=220, fg=30)

        # 透明背景动画造成的整体亮度平移/线性缩放仍应通过 NCC >= 0.99
        frame_shifted = np.full((1280, 720, 3), 120, dtype=np.uint8)
        _draw_card_title(frame_shifted, roi, "alpha", bg=240, fg=50)
        self.assertTrue(bv.title_glyph_unchanged(frame1, frame_shifted, roi))
        self.assertTrue(bv.hand_titles_unchanged(frame1, frame_shifted, [roi]))

        # 卡名字形切换必须判为变化
        frame_swapped = np.full((1280, 720, 3), 120, dtype=np.uint8)
        _draw_card_title(frame_swapped, roi, "beta", bg=220, fg=30)
        self.assertFalse(bv.title_glyph_unchanged(frame1, frame_swapped, roi))
        self.assertFalse(bv.hand_titles_unchanged(frame1, frame_swapped, [roi]))
        self.assertFalse(bv.hand_titles_unchanged(frame1, frame1, []))

    def test_title_inner_roi_preserves_at_least_26px_and_detects_upper_glyph_change(self):
        from extensions.hif import battle_vision as bv

        roi = bv.title_strip_roi([80, 900, 180, 230])
        self.assertEqual(roi[3], 32)
        inner = bv.title_inner_roi(roi)
        self.assertIsNotNone(inner)
        # 严禁对 32px 紧底标题条二次扣 dy=9+4 裁成 19px；须保留 >= 26px 完整日文字形
        self.assertGreaterEqual(inner[3], 26)
        self.assertLessEqual(inner[3], 28)

        # 更宽的底 20% 标题条（h > 36）仍保留 0.3*h 顶部去边
        wide_inner = bv.title_inner_roi([80, 1082, 180, 48])
        self.assertEqual(wide_inner, [84, 1096, 172, 30])

        # 仅在旧 dy=9 裁切掉的上部字形区（y+3..y+8，如日文浊点/上部笔画）发生变化时，NCC 必须能检出
        base = np.full((1280, 720, 3), 230, dtype=np.uint8)
        ix, iy, iw, ih = inner
        base[iy + 10 : iy + 18, ix + 10 : ix + 30] = 30
        upper_changed = base.copy()
        upper_changed[roi[1] + 3 : roi[1] + 8, ix + 12 : ix + iw - 12] = 25
        self.assertFalse(bv.title_glyph_unchanged(base, upper_changed, roi))

    def test_enlarge_roi_crop_and_cv2_none_graceful_degradation(self):
        from extensions.hif import battle_vision as bv

        image = np.arange(1280 * 720 * 3, dtype=np.uint8).reshape((1280, 720, 3))
        roi = [34, 68, 56, 44]
        tile_cv, rect_cv = bv.enlarge_roi_crop(image, roi, scale=3)
        self.assertEqual(tile_cv.shape, (44 * 3, 56 * 3, 3))
        self.assertEqual(rect_cv, [0, 0, 56 * 3, 44 * 3])

        with patch.object(bv, "cv2", None):
            tile_np, rect_np = bv.enlarge_roi_crop(image, roi, scale=3)
            self.assertEqual(tile_np.shape, (44 * 3, 56 * 3, 3))
            self.assertEqual(rect_np, [0, 0, 56 * 3, 44 * 3])
            got = bv.enlarged_number_ocr(image, roi, lambda t, r: (t.shape, r))
            self.assertEqual(got, ((132, 168, 3), [0, 0, 168, 132]))
            # 全量无效输入保护（不抛异常）
            self.assertIsNone(bv.crop_hash(None, roi))
            self.assertIsNone(bv.extra_turn_badge_state(object()))
            self.assertFalse(bv.is_hand_flash_frame(object(), [[0, 0, 100, 100]]))
            self.assertFalse(bv.title_glyph_unchanged(None, image, roi))
            self.assertIsNone(bv.enlarge_roi_crop(image, [-1, 0, 10, 10]))
            self.assertIsNone(bv.battle_slot_crop(object(), 27))
            self.assertIsNone(bv.exam_attribute_color(object()))
            self.assertIsNone(bv.exam_turn_ring(object(), 5, "Vo"))

    def test_exam_attribute_color_and_turn_ring_outer_and_inner_flash(self):
        from extensions.hif import battle_vision as bv

        remaining_types = [1, 2, 3, 1, 2, 3, 1]  # 当前 Vo(1)，剩余 7/12 回合 -> 第 6 回合
        normal = _make_exam_ring_image(12, 7, remaining_types, outer_flash=False, panel_attr="Vo")
        self.assertEqual(bv.exam_attribute_color(normal), "Vo")
        self.assertEqual(
            bv.exam_turn_ring(normal, 7, "Vo"),
            {"turn": 6, "limit": 12, "remaining_types": remaining_types},
        )
        self.assertEqual(
            bv.exam_turn_ring(normal, 7, allow_color_attribute=True),
            {"turn": 6, "limit": 12, "remaining_types": remaining_types},
        )
        # 外环被白色动画扫过时，双内环 r=37/38 保持一致解算
        flashed = _make_exam_ring_image(12, 7, remaining_types, outer_flash=True, panel_attr="Vo")
        self.assertEqual(
            bv.exam_turn_ring(flashed, 7, "Vo"),
            {"turn": 6, "limit": 12, "remaining_types": remaining_types},
        )
        # 属性不匹配或尺寸非法时返回 None
        self.assertIsNone(bv.exam_turn_ring(normal, 7, "Da"))
        self.assertIsNone(bv.exam_turn_ring(np.zeros((100, 100, 3), dtype=np.uint8), 7, "Vo"))

    def test_exam_turn_ring_allowed_totals_and_last_turn_disambiguation(self):
        from extensions.hif import battle_vision as bv

        # 1) 本战1 (9回合) vs 本战2 第4回合 (12回合剩9) 精准区分
        rem9_types = [1, 2, 3, 1, 2, 3, 1, 2, 3]
        ring9 = _make_exam_ring_image(9, 9, rem9_types, panel_attr="Vo")
        ring12_rem9 = _make_exam_ring_image(12, 9, rem9_types, panel_attr="Vo")
        self.assertEqual(
            bv.exam_turn_ring(ring9, 9, "Vo", allowed_totals=(9, 12)),
            {"turn": 1, "limit": 9, "remaining_types": rem9_types},
        )
        self.assertEqual(
            bv.exam_turn_ring(ring9, 9, "Vo", allowed_totals=(9,)),
            {"turn": 1, "limit": 9, "remaining_types": rem9_types},
        )
        self.assertIsNone(bv.exam_turn_ring(ring9, 9, "Vo", allowed_totals=(12,)))

        self.assertEqual(
            bv.exam_turn_ring(ring12_rem9, 9, "Vo", allowed_totals=(9, 12)),
            {"turn": 4, "limit": 12, "remaining_types": rem9_types},
        )
        self.assertEqual(
            bv.exam_turn_ring(ring12_rem9, 9, "Vo", allowed_totals=(12,)),
            {"turn": 4, "limit": 12, "remaining_types": rem9_types},
        )
        self.assertIsNone(bv.exam_turn_ring(ring12_rem9, 9, "Vo", allowed_totals=(9,)))

        # 2) remaining > allowed_totals 最大值或空集合直接返回 None
        rem12_types = [2, 1, 3] * 4
        ring12_start = _make_exam_ring_image(12, 12, rem12_types, panel_attr="Da")
        self.assertIsNone(bv.exam_turn_ring(ring12_start, 12, "Da", allowed_totals=(9,)))
        self.assertIsNone(bv.exam_turn_ring(ring12_start, 12, "Da", allowed_totals=()))
        self.assertEqual(
            bv.exam_turn_ring(ring12_start, 12, allow_color_attribute=True, allowed_totals=(9, 12)),
            {"turn": 1, "limit": 12, "remaining_types": rem12_types},
        )

        # 3) 非 9/12 回合色环：allowed_totals=None 保留原 range(remaining, 31) 行为，限制 (9, 12) 则拒判
        rem7_types = [1, 2, 3, 1, 2, 3, 1]
        ring15 = _make_exam_ring_image(15, 7, rem7_types, panel_attr="Vo")
        self.assertEqual(
            bv.exam_turn_ring(ring15, 7, "Vo"),
            {"turn": 9, "limit": 15, "remaining_types": rem7_types},
        )
        self.assertIsNone(bv.exam_turn_ring(ring15, 7, "Vo", allowed_totals=(9, 12)))

        # 4) 末回合 (remaining=1) 单扇区属性消歧（含外环白光扫过走双内环兜底）
        ring9_last = _make_exam_ring_image(9, 1, [1], outer_flash=False, panel_attr="Vo")
        ring12_last = _make_exam_ring_image(12, 1, [2], outer_flash=True, panel_attr="Da")
        self.assertEqual(
            bv.exam_turn_ring(ring9_last, 1, allow_color_attribute=True, allowed_totals=(9, 12)),
            {"turn": 9, "limit": 9, "remaining_types": [1]},
        )
        self.assertEqual(
            bv.exam_turn_ring(ring9_last, 1, "Vo", allowed_totals=(9,)),
            {"turn": 9, "limit": 9, "remaining_types": [1]},
        )
        self.assertEqual(
            bv.exam_turn_ring(ring12_last, 1, allow_color_attribute=True, allowed_totals=(9, 12)),
            {"turn": 12, "limit": 12, "remaining_types": [2]},
        )
        self.assertEqual(
            bv.exam_turn_ring(ring12_last, 1, "Da", allowed_totals=(12,)),
            {"turn": 12, "limit": 12, "remaining_types": [2]},
        )

    def test_hand_titles_unchanged_multi_slot_and_missing_frames(self):
        from extensions.hif import battle_vision as bv

        rois = [
            bv.title_strip_roi([40, 900, 180, 230]),
            bv.title_strip_roi([260, 900, 180, 230]),
            bv.title_strip_roi([480, 900, 180, 230]),
        ]
        before = np.full((1280, 720, 3), 120, dtype=np.uint8)
        after_same = np.full((1280, 720, 3), 120, dtype=np.uint8)
        for roi, pat in zip(rois, ("alpha", "beta", "gamma")):
            _draw_card_title(before, roi, pat, bg=225, fg=30)
            _draw_card_title(after_same, roi, pat, bg=240, fg=45)

        after_one_swapped = after_same.copy()
        _draw_card_title(after_one_swapped, rois[1], "alpha", bg=240, fg=45)

        with patch.object(bv, "cv2", None):
            self.assertTrue(bv.hand_titles_unchanged(before, after_same, rois))
            self.assertFalse(bv.hand_titles_unchanged(before, after_same, [rois[0], None, rois[2]]))
            self.assertFalse(bv.hand_titles_unchanged(before, after_same, [rois[0], [], rois[2]]))
            self.assertFalse(bv.hand_titles_unchanged(before, after_one_swapped, rois))
            self.assertFalse(bv.hand_titles_unchanged(None, after_same, rois))
            self.assertFalse(bv.hand_titles_unchanged(before, None, rois))
            self.assertFalse(bv.hand_titles_unchanged(before, object(), rois))
            self.assertFalse(bv.hand_titles_unchanged(before, after_same, None))
            self.assertFalse(bv.hand_titles_unchanged(before, after_same, [None]))
            self.assertFalse(bv.hand_titles_unchanged(before, after_same, (r for r in ())))

    def test_title_ncc_aligned_handles_1px_jitter_and_rejects_card_swap(self):
        from extensions.hif import battle_vision as bv

        roi = bv.title_strip_roi([80, 900, 180, 230])
        inner = bv.title_inner_roi(roi)
        ix, iy, iw, ih = inner
        before = np.full((1280, 720, 3), 235, dtype=np.uint8)
        _draw_card_title(before, roi, "alpha", bg=235, fg=30)

        with patch.object(bv, "cv2", None):
            # ±1px 微偏移抖动：未对齐 NCC 会掉出 0.99，微偏移对齐须恢复至 >= 0.99
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (1, -1), (-1, 1)):
                shifted = np.full((1280, 720, 3), 235, dtype=np.uint8)
                shifted[iy + dy : iy + dy + ih, ix + dx : ix + dx + iw] = before[iy : iy + ih, ix : ix + iw]
                score = bv.title_ncc_aligned(before, shifted, roi)
                self.assertIsNotNone(score)
                self.assertGreaterEqual(score, 0.99, f"shift={(dx, dy)} score={score}")
                if dx != 0:
                    self.assertFalse(bv.title_glyph_unchanged(before, shifted, roi))

            # 换卡字形完全变化：即使允许 ±1px 对齐，最高 NCC 也必须远低于 0.90
            swapped = np.full((1280, 720, 3), 235, dtype=np.uint8)
            _draw_card_title(swapped, roi, "beta", bg=235, fg=30)
            swap_score = bv.title_ncc_aligned(before, swapped, roi)
            self.assertIsNotNone(swap_score)
            self.assertLess(swap_score, 0.90)

            # 无效输入安全返回 None
            self.assertIsNone(bv.title_ncc_aligned(None, before, roi))
            self.assertIsNone(bv.title_ncc_aligned(before, object(), roi))
            self.assertIsNone(bv.title_ncc_aligned(before, before, None))
            self.assertIsNone(bv.title_ncc_aligned(before, before, roi, shifts=()))
            self.assertIsNone(bv.title_ncc_aligned(before, np.zeros((100, 100, 3), dtype=np.uint8), roi))


class BattleRecognitionIntegrationTest(unittest.TestCase):
    def test_get_card_info_filters_out_of_range_and_picks_highest_score(self):
        results = [
            SimpleNamespace(label="suggestions", box=[10, 500, 150, 220], score=0.99),  # y 越界应忽略
            SimpleNamespace(label="cards", box=[10, 1050, 150, 220], score=0.99),       # y 越界应忽略
            SimpleNamespace(label="suggestions", box=[50, 880, 150, 220], score=0.72),
            SimpleNamespace(label="suggestions", box=[220, 890, 150, 220], score=0.93),
            SimpleNamespace(label="cards", box=[390, 885, 150, 220], score=0.81),
            SimpleNamespace(label="cards", box=[520, 895, 150, 220], score=0.95),
            SimpleNamespace(label="useless", box=[120, 910, 150, 220], score=0.88),
        ]
        suggestions, useless, cards, suggestions_box, best_box = PRODUCE.ProduceHIF__ProduceCardsAuto._get_card_info(results)
        self.assertEqual((suggestions, useless, cards), (2, 1, 2))
        self.assertEqual(suggestions_box, [220, 890, 150, 220])
        self.assertEqual(best_box, [520, 895, 150, 220])

    def test_occluded_extra_turn_blocks_no_extra_turn_card(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.no_extra_turn_keys = {"脚光+"}
        action.priority_index = {"脚光+": 0, "存在感+": 5}
        action._pending_extra_turns = 0
        action._extra_turn_read_confirmed = True

        # 半遮挡（纯白白光盖住 +N 区域，无蓝字）：必须判 None 而非 0，从而禁用 no_extra_turn_keys
        image = np.zeros((1280, 720, 3), dtype=np.uint8)
        x, y, w, h = action.EXTRA_TURN_ROI
        image[y : y + h, x : x + w] = 255
        context = SimpleNamespace(run_recognition=lambda *_a, **_kw: SimpleNamespace(
            hit=True, filtered_results=[SimpleNamespace(text="5", box=[34, 68, 56, 44])],
        ))
        self.assertEqual(action._read_turn_count(context, image), 5)
        self.assertFalse(action._extra_turn_read_confirmed)
        self.assertFalse(action._allowed_by_use_conditions("脚光+"))

    def test_turn_count_and_full_power_enlarged_3x_fallback(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._read_extra_turn_count = lambda *_: 0
        action._looks_like_turn_seven = lambda *_: False
        image = np.full((1280, 720, 3), 50, dtype=np.uint8)

        # 1) 剩余回合：主读(only_rec=True)与复核(only_rec=False)均未命中 -> 3× 放大 tile 补读命中
        seen_shapes = []

        def turn_reco(_node, img, pipeline_override=None):
            seen_shapes.append(img.shape)
            if img.shape == (44 * 3, 56 * 3, 3):
                return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="8", box=[10, 10, 30, 40])])
            return SimpleNamespace(hit=False, filtered_results=[])

        ctx = SimpleNamespace(run_recognition=turn_reco)
        self.assertEqual(action._read_turn_count(ctx, image), 8)
        self.assertEqual(seen_shapes[-1], (132, 168, 3))

        # 2) 单步跳变保护仍生效：8 -> 12 (diff=4 > 1) 即使来自 3× 放大也必须拒收
        def bad_jump_reco(_node, img, pipeline_override=None):
            if img.shape == (44 * 3, 56 * 3, 3):
                return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="12", box=[10, 10, 30, 40])])
            return SimpleNamespace(hit=False, filtered_results=[])

        self.assertIsNone(action._read_turn_count(SimpleNamespace(run_recognition=bad_jump_reco), image))
        self.assertEqual(action._last_turn_count, 8)

        # 3) 全力值主读 miss -> 3× 放大补读（对齐 FULL_POWER_VALUE_FALLBACK_ROI 宽框 65×46）成功，多数字冲突拒判
        def fp_reco(_node, img, pipeline_override=None):
            if img.shape == (46 * 3, 65 * 3, 3):
                return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="10", box=[5, 5, 30, 30])])
            return SimpleNamespace(hit=False, filtered_results=[])

        self.assertEqual(action._read_full_power_value(SimpleNamespace(run_recognition=fp_reco), image), 10)

        def fp_multi_digit_reco(_node, _img, pipeline_override=None):
            return SimpleNamespace(
                hit=True,
                filtered_results=[
                    SimpleNamespace(text="8", box=[112, 244, 18, 28], score=0.95),
                    SimpleNamespace(text="12", box=[142, 244, 24, 28], score=0.95),
                ],
            )

        self.assertIsNone(action._read_full_power_value(SimpleNamespace(run_recognition=fp_multi_digit_reco), image))

    def test_turn_count_wide_roi_fallback_recovers_edge_digit_before_3x(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._read_extra_turn_count = lambda *_: 0
        action._looks_like_turn_seven = lambda *_: False
        image = np.full((1280, 720, 3), 50, dtype=np.uint8)
        seen_rois = []

        def wide_reco(node, img, pipeline_override=None):
            roi = pipeline_override[node]["roi"]
            seen_rois.append((img.shape, list(roi)))
            if list(roi) == action.TURN_COUNT_WIDE_ROI:
                return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="9", box=[24, 70, 56, 44])])
            return SimpleNamespace(hit=False, filtered_results=[])

        ctx = SimpleNamespace(run_recognition=wide_reco)
        self.assertEqual(action._read_turn_count(ctx, image), 9)
        self.assertEqual(seen_rois[-1], ((1280, 720, 3), [14, 64, 88, 64]))
        self.assertEqual(len(seen_rois), 3)  # primary only_rec -> narrow review -> wide ROI，无需走 3×

        # 单步跳变约束对宽框补读同样生效：9 -> 5 (diff=4 > 1) 拒收
        def wide_bad_jump(node, img, pipeline_override=None):
            if list(pipeline_override[node]["roi"]) == action.TURN_COUNT_WIDE_ROI:
                return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="5", box=[24, 70, 56, 44])])
            return SimpleNamespace(hit=False, filtered_results=[])

        self.assertIsNone(action._read_turn_count(SimpleNamespace(run_recognition=wide_bad_jump), image))
        self.assertEqual(action._last_turn_count, 9)

    def test_identify_card_cached_per_slot_ncc_and_sha256_ocr_cache_and_play_verify(self):
        from extensions.hif import battle_vision as bv

        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._hif_name_index = {
            "脚光": ["脚光+"],
            "存在感": ["存在感+"],
            "国民的アイドル": ["国民的アイドル+"],
        }
        box0 = [40, 900, 180, 230]
        box1 = [260, 900, 180, 230]
        box2 = [480, 900, 180, 230]
        roi0 = bv.title_strip_roi(box0)
        roi1 = bv.title_strip_roi(box1)
        roi2 = bv.title_strip_roi(box2)

        frame1 = np.full((1280, 720, 3), 110, dtype=np.uint8)
        _draw_card_title(frame1, roi0, "alpha")
        _draw_card_title(frame1, roi1, "alpha")
        _draw_card_title(frame1, roi2, "alpha")

        ocr_calls = []

        def fake_ocr(node, img, pipeline_override=None):
            roi = pipeline_override[node]["roi"]
            ocr_calls.append(tuple(roi))
            if roi[0] < 100:
                text = "脚光+" if img[roi[1] + 12, roi[0] + 4, 0] < 100 else "存在感+"
            elif roi[0] < 320:
                text = "脚光+" if img[roi[1] + 12, roi[0] + 4, 0] < 100 else "国民的アイドル+"
            else:
                text = "存在感+"
            return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text=text, box=roi)])

        ctx = SimpleNamespace(run_recognition=fake_ocr)
        action._hif_bind_hand([(box0, 0.9), (box1, 0.9), (box2, 0.9)])
        # Frame 1：三张卡首次 OCR
        self.assertEqual(action._identify_card_cached(ctx, frame1, 0, box0)[0], "脚光+")
        self.assertEqual(action._identify_card_cached(ctx, frame1, 1, box1)[0], "脚光+")
        self.assertEqual(action._identify_card_cached(ctx, frame1, 2, box2)[0], "存在感+")
        self.assertEqual(len(ocr_calls), 3)

        # SHA-256 短期缓存：相同像素直接命中 _hif_run_ocr_cached，不再调用 run_recognition
        action._hif_run_ocr_cached(ctx, "ProduceHIF__ProduceIdentityName", frame1, roi0, r"[^\n]+")
        self.assertEqual(len(ocr_calls), 3)

        # Frame 2：槽 0 与槽 1 字形都换成了 beta，槽 2 保持 alpha（仅亮度微变）
        # 验证槽 0 重扫不会覆盖槽 1 的参考帧！
        frame2 = np.full((1280, 720, 3), 110, dtype=np.uint8)
        _draw_card_title(frame2, roi0, "beta")
        _draw_card_title(frame2, roi1, "beta")
        _draw_card_title(frame2, roi2, "alpha", bg=245, fg=40)
        self.assertEqual(action._identify_card_cached(ctx, frame2, 0, box0)[0], "存在感+")
        self.assertEqual(action._identify_card_cached(ctx, frame2, 1, box1)[0], "国民的アイドル+")
        self.assertEqual(action._identify_card_cached(ctx, frame2, 2, box2)[0], "存在感+")
        # 仅槽 0 与槽 1 触发 OCR，槽 2 直接由 NCC 复用
        self.assertEqual(len(ocr_calls), 5)

        # 出牌前复核：槽 2 字形未变直接放行（不增加 OCR 次数）
        self.assertTrue(action._hif_verify_play_target(ctx, frame2, [(box0, 0.9), (box1, 0.9), (box2, 0.9)], 2))
        self.assertEqual(len(ocr_calls), 5)

        # 出牌前复核：槽 0 突发换卡（字形变回 alpha，OCR 读为 脚光+ != 存在感+）必须中止出牌
        frame3 = frame2.copy()
        _draw_card_title(frame3, roi0, "alpha")
        self.assertFalse(action._hif_verify_play_target(ctx, frame3, [(box0, 0.9), (box1, 0.9), (box2, 0.9)], 0))

        # 出牌前复核：字形变化且复核 OCR 返回 None（如换入未入库卡/遮挡）也必须中止出牌
        empty_ocr_ctx = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False, filtered_results=[]))
        self.assertFalse(action._hif_verify_play_target(empty_ocr_ctx, frame3, [(box0, 0.9), (box1, 0.9), (box2, 0.9)], 0))

    def test_run_battle_skips_white_flash_hand_frame_before_ocr(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        box = [100, 900, 180, 230]
        flash_img = np.full((1280, 720, 3), 245, dtype=np.uint8)
        normal_img = np.full((1280, 720, 3), 120, dtype=np.uint8)
        # 帧序：开场 start_image -> 主循环第 1 帧白光（必须跳过 OCR）-> 第 2 帧正常 -> 第 3 帧停止
        frames = [normal_img, flash_img, normal_img]
        cap = {"idx": 0}
        identify_calls = []

        def screencap(_ctx):
            i = cap["idx"]
            cap["idx"] += 1
            if i >= len(frames):
                ctx.tasker.stopping = True
                return normal_img
            return frames[i]

        def reco(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return SimpleNamespace(hit=True)
            if node == "ProduceHIF__ProduceRecognitionCards":
                return SimpleNamespace(hit=True, all_results=[SimpleNamespace(label="cards", box=box, score=0.95)])
            return SimpleNamespace(hit=False, filtered_results=[], all_results=[], best_result=None)

        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: normal_img)),
            )),
            run_recognition=reco,
            get_node_data=lambda _name: None,
        )
        action._load_config = lambda *_a: None
        action._load_hif_battle_drink_policy = lambda: None
        action._load_hif_sequences = lambda: None
        action._wait_until_playable = lambda *_a, **_k: True
        action._detect_battle_number = lambda *_a: 1
        action._load_hif_battle_skip = lambda *_a: False
        action._read_turn_count = lambda *_a: 9
        action._process_battle_drink_timing = lambda *_a, **_k: False
        def record_identify(_c, img, *_a):
            identify_calls.append(int(img[1000, 180, 0]))
            ctx.tasker.stopping = True
            return "脚光+", 0.0

        action._identify_card_cached = record_identify
        with patch.object(COMMON, "_hif_nonbattle_screencap", screencap), \
                patch.object(COMMON.time, "sleep"):
            action._run_battle(ctx, SimpleNamespace(node_name="ProduceHIF__ProduceCardsAuto"))
        # 白光帧 (245) 绝不能进入 _identify_card_cached，仅正常帧 (120) 进入
        self.assertEqual(identify_calls, [120])

    def test_opening_wait_until_playable_disables_health_flag_early_exit(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.TIME_OUT = 10.0
        # 前 3 帧 SKIP=False 且 HealthFlag=False，后 3 帧 SKIP=True 且 HealthFlag=False
        frames = [False, False, False, True, True, True]
        idx = {"n": -1}

        def screencap():
            idx["n"] += 1
            return frames[min(idx["n"], len(frames) - 1)]

        def reco(node, image, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return SimpleNamespace(hit=bool(image))
            if node == "ProduceHIF__ProduceRecognitionHealthFlag":
                return SimpleNamespace(hit=False)
            if node in ("ProduceHIF__ProduceRecognitionBattleEnd", "ProduceHIF__ProduceRecognitionChooseMoveCards"):
                return SimpleNamespace(hit=False, best_result=None)
            return SimpleNamespace(hit=False)

        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=screencap)),
            )),
            run_recognition=reco,
        )
        with patch.object(COMMON.time, "sleep"):
            # P0-1 已废除脆弱的 HealthFlag 2 帧早退：无论 allow_health_exit 为 False 还是 True，均等待 SKIP 连稳 3 帧。
            self.assertTrue(action._wait_until_playable(ctx, confirmation_count=3, allow_health_exit=False))

        idx["n"] = -1
        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._wait_until_playable(ctx, confirmation_count=3, allow_health_exit=True))
        self.assertEqual(idx["n"], 5)

        # 若已进入结算页（次へ连续 2 帧命中），应安全返回 False
        end_ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())),
            )),
            run_recognition=lambda node, _img, pipeline_override=None: SimpleNamespace(
                hit=(node == "ProduceHIF__ProduceRecognitionBattleEnd"), best_result=None,
            ),
        )
        with patch.object(COMMON.time, "sleep"):
            self.assertFalse(action._wait_until_playable(end_ctx, confirmation_count=3, allow_health_exit=False))

    def test_wait_and_click_running_respect_stopping_and_common_delegation(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        clicks = []
        stop_ctx = SimpleNamespace(tasker=SimpleNamespace(
            stopping=True,
            controller=SimpleNamespace(post_click=lambda x, y: clicks.append((x, y)) or SimpleNamespace(wait=lambda: None)),
        ))
        self.assertFalse(action._wait_running(stop_ctx, 1.0))
        self.assertFalse(action._click_running(stop_ctx, 100, 200))
        self.assertEqual(clicks, [])

        # 当 common.wait_running / click_running 存在时优先委托给 common
        delegated = []
        run_ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        def fake_wait(_c, s, step=0.1):
            delegated.append(("wait", s, step))
            return True

        def fake_click(_c, x, y, delay=0.0, source_size=None):
            delegated.append(("click", x, y, delay))
            return True

        with patch.object(COMMON, "wait_running", fake_wait, create=True), \
                patch.object(COMMON, "click_running", fake_click, create=True):
            self.assertTrue(action._wait_running(run_ctx, 0.5))
            self.assertTrue(action._click_running(run_ctx, 12, 34, delay=0.2))
        self.assertEqual(delegated, [("wait", 0.5, 0.1), ("click", 12, 34, 0.2)])

    def test_detect_battle_number_uses_exam_turn_ring_for_battle2_rem9_and_resume(self):
        # 本战 2 剩 9 回合（12 扇区剩 9）经 exam_turn_ring 解算不得误判为本战 1。
        rem9_types = [1, 2, 3, 1, 2, 3, 1, 2, 3]
        ring12_rem9 = _make_exam_ring_image(12, 9, rem9_types, panel_attr="Vo")
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._read_turn_count = lambda *_a: 9
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        self.assertEqual(action._detect_battle_number(ctx, ring12_rem9), 2)
        self.assertTrue(action._battle_number_from_ring)
        self.assertEqual(action._ring_final_attribute, "visual")

        # 本战 1 开场（9 扇区剩 9）仍精准判本战 1。
        ring9_start = _make_exam_ring_image(9, 9, [2, 1, 3, 1, 2, 3, 1, 2, 1], panel_attr="Da")
        action1 = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action1._read_turn_count = lambda *_a: 9
        self.assertEqual(action1._detect_battle_number(ctx, ring9_start), 1)
        self.assertTrue(action1._battle_number_from_ring)
        self.assertEqual(action1._ring_final_attribute, "vocal")

        # 本战 2 中途剩 5 回合续跑：回合数不在初始表，仍可由色环准确识别为本战 2。
        ring12_rem5 = _make_exam_ring_image(12, 5, [3, 1, 2, 1, 2], panel_attr="Vi")
        action_mid = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action_mid._read_turn_count = lambda *_a: 5
        self.assertEqual(action_mid._detect_battle_number(ctx, ring12_rem5), 2)
        self.assertTrue(action_mid._battle_number_from_ring)
        self.assertEqual(action_mid._ring_final_attribute, "dance")

    def test_rollover_epoch_blocks_ring_detection_and_cross_verifies_extra_turn_attribute(self):
        from extensions.hif import battle_vision as bv

        # 1) rollover_epoch > 0 时禁止用色环推导场次。
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._rollover_epoch = 1
        action._read_turn_count = lambda *_a: 2
        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False, filtered_results=[]),
        )
        img_vo = _make_exam_ring_image(9, 2, [1, 1], panel_attr="Vo")
        with patch.object(bv, "exam_turn_ring", side_effect=AssertionError("rollover_epoch>0 禁止调用色环")), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=img_vo), \
                patch.object(COMMON.time, "sleep"):
            self.assertIsNone(action._detect_battle_number(ctx, img_vo))
        self.assertFalse(action._battle_number_from_ring)

        # 2) 额外回合底色双向印证属性：底色 == 缓存末回合属性才放行，不一致或无缓存均保守返 None。
        action._last_turn_count = 2
        action._ring_final_attribute = "vocal"
        with patch.object(bv, "exam_turn_ring", side_effect=AssertionError("额外回合不应调色环解属性")):
            _, attr_match = action._read_hud_multiplier_and_attribute(
                ctx, img_vo, need_multiplier=False, need_attribute=True,
            )
            self.assertEqual(attr_match, "vocal")
            img_da = _make_exam_ring_image(9, 2, [2, 2], panel_attr="Da")
            _, attr_mismatch = action._read_hud_multiplier_and_attribute(
                ctx, img_da, need_multiplier=False, need_attribute=True,
            )
            self.assertIsNone(attr_mismatch)
            action._ring_final_attribute = None
            _, attr_uncached = action._read_hud_multiplier_and_attribute(
                ctx, img_vo, need_multiplier=False, need_attribute=True,
            )
            self.assertIsNone(attr_uncached)

    def test_turn_count_third_balanced_roi_fallback_and_monotonic_guard(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._read_extra_turn_count = lambda *_: 0
        action._looks_like_turn_seven = lambda *_: False
        image = np.full((1280, 720, 3), 50, dtype=np.uint8)
        seen = []

        def balanced_reco(node, img, pipeline_override=None):
            ov = pipeline_override[node]
            roi = list(ov["roi"])
            seen.append((img.shape, roi, bool(ov.get("only_rec", False)), ov.get("threshold")))
            if roi == [24, 61, 76, 60]:
                return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="7", box=[32, 68, 44, 42])])
            return SimpleNamespace(hit=False, filtered_results=[])

        ctx = SimpleNamespace(run_recognition=balanced_reco)
        self.assertEqual(action._read_turn_count(ctx, image), 7)
        self.assertEqual(
            seen,
            [
                ((1280, 720, 3), [34, 68, 56, 44], True, 0.9),
                ((1280, 720, 3), [34, 68, 56, 44], False, 0.3),
                ((1280, 720, 3), [14, 64, 88, 64], False, 0.3),
                ((1280, 720, 3), [24, 61, 76, 60], False, 0.3),
            ],
        )

        # 第三平衡框命中仍受单调/步长约束：7→8（向上误读）与 7→4（跨步）均拒收。
        for bad_digit in ("8", "4"):
            def bad_balanced(node, _img, pipeline_override=None, d=bad_digit):
                if list(pipeline_override[node]["roi"]) == [24, 61, 76, 60]:
                    return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text=d, box=[32, 68, 44, 42])])
                return SimpleNamespace(hit=False, filtered_results=[])

            self.assertIsNone(action._read_turn_count(SimpleNamespace(run_recognition=bad_balanced), image))
            self.assertEqual(action._last_turn_count, 7)


def _paint_hand_card(
    image: np.ndarray,
    box: list[int],
    *,
    body_bgr: tuple[int, int, int] = (120, 140, 160),
    name_bg_bgr: tuple[int, int, int] = (240, 240, 240),
    ink_bgr: tuple[int, int, int] = (40, 40, 40),
    draw_ink: bool = True,
    ink_span: tuple[int, int] = (10, 100),
) -> None:
    """在合成帧上绘制手牌卡面与名字条（含可选暗字墨水），用于测试亮牌救回护栏。"""
    bx, by, bw, bh = box
    img_h, img_w = image.shape[:2]
    image[max(0, by) : min(img_h, by + bh), max(0, bx) : min(img_w, bx + bw)] = body_bgr
    bot = min(img_h, by + bh, 1134) if img_h >= 1134 else min(img_h, by + bh)
    y0, y1 = max(0, by, bot - 28), max(0, bot - 4)
    image[y0:y1, max(0, bx + 4) : min(img_w, bx + bw - 4)] = name_bg_bgr
    if draw_ink and y1 - y0 >= 12:
        ix0 = max(0, bx + ink_span[0])
        ix1 = min(img_w, bx + min(bw - 6, ink_span[1]))
        for col in range(ix0, ix1, 8):
            image[y0 + 5 : y1 - 5, col : min(col + 2, ix1)] = ink_bgr


class BrightHandCardRescueTest(unittest.TestCase):
    """覆盖 P1 YOLO 亮牌误判 useless 像素救回护栏与对称链路。"""

    def test_is_bright_playable_hand_card_thresholds_and_redteam_guards(self):
        from extensions.hif import battle_vision as bv

        left_box = [18, 883, 193, 249]
        nemuke_box = [147, 884, 185, 249]
        frame = np.full((1280, 720, 3), 60, dtype=np.uint8)
        _paint_hand_card(frame, left_box)
        # 右邻眠気：炭黑底 + 约 10% 白字（可推高 p90 但 p75=78, w215≈0.10）
        _paint_hand_card(
            frame,
            nemuke_box,
            body_bgr=(90, 90, 90),
            name_bg_bgr=(78, 78, 78),
            ink_bgr=(240, 240, 240),
            ink_span=(12, 160),
        )
        # 1) 亮牌 + 右邻眠気遮挡 + 同槽双框(x=18/19) 不自裁，精准救回
        self.assertTrue(bv.is_bright_playable_hand_card(frame, left_box, neighbor_boxes=[left_box, nemuke_box]))
        same_slot_dup = [19, 883, 193, 249]
        self.assertTrue(
            bv.is_bright_playable_hand_card(frame, left_box, neighbor_boxes=[left_box, same_slot_dup, nemuke_box])
        )
        # 2) 眠気本身必须拒救
        self.assertFalse(bv.is_bright_playable_hand_card(frame, nemuke_box, neighbor_boxes=[left_box, nemuke_box]))

        # 3) 浅白卡面（模拟 精神統一+，中心约 76% 亮白 <= 0.90 护栏）仍应救回
        pale_frame = np.full((1280, 720, 3), 60, dtype=np.uint8)
        pale_box = [515, 883, 190, 250]
        _paint_hand_card(pale_frame, pale_box, body_bgr=(245, 245, 245))
        # 中心约 24% 留暗色块 -> center>=230 占比约 0.76 <= 0.90
        pale_frame[925:965, 546:673] = (110, 130, 150)
        self.assertFalse(bv.is_card_flashing(pale_frame, pale_box, ratio=0.90))
        self.assertTrue(bv.is_bright_playable_hand_card(pale_frame, pale_box))

        # 4) 真压暗卡（含右侧亮牌邻槽叠盖）必须拒救，且右邻白底不渗入
        dim_frame = np.full((1280, 720, 3), 60, dtype=np.uint8)
        dim_left = [18, 883, 193, 249]
        bright_right = [147, 883, 193, 249]
        _paint_hand_card(dim_frame, dim_left, body_bgr=(80, 90, 100), name_bg_bgr=(163, 163, 163), ink_bgr=(40, 40, 40))
        _paint_hand_card(dim_frame, bright_right)
        self.assertFalse(bv.is_bright_playable_hand_card(dim_frame, dim_left, neighbor_boxes=[dim_left, bright_right]))

        # 5) 抽牌全白光 / 半白光淡出（无暗字墨水）/ 全白合成单测桩均拒救
        all_white = np.full((1280, 720, 3), 255, dtype=np.uint8)
        self.assertFalse(bv.is_bright_playable_hand_card(all_white, left_box))

        flash_card = np.full((1280, 720, 3), 60, dtype=np.uint8)
        _paint_hand_card(flash_card, left_box, body_bgr=(250, 250, 250))
        self.assertTrue(bv.is_card_flashing(flash_card, left_box, ratio=0.90))
        self.assertFalse(bv.is_bright_playable_hand_card(flash_card, left_box))

        half_flash = np.full((1280, 720, 3), 60, dtype=np.uint8)
        _paint_hand_card(half_flash, left_box, body_bgr=(245, 245, 245), name_bg_bgr=(248, 248, 248), draw_ink=False)
        half_flash[925:958, 50:180] = (180, 180, 180)  # center>=230 约 0.80 <= 0.90，但名字条暗墨=0 < 30
        self.assertFalse(bv.is_card_flashing(half_flash, left_box, ratio=0.90))
        self.assertFalse(bv.is_bright_playable_hand_card(half_flash, left_box))

        # 6) 非 1280 高小图兼容 + 过窄可见区 (vw < 36) / 非法输入安全返 False
        small = np.full((300, 400, 3), 50, dtype=np.uint8)
        small_box = [20, 40, 180, 240]
        _paint_hand_card(small, small_box)
        self.assertTrue(bv.is_bright_playable_hand_card(small, small_box))
        # 右邻 ox=60 < bx+50 属同槽偏移不得自裁；靠图像右缘裁切至 vw=29 < 36 必须拒救
        self.assertTrue(bv.is_bright_playable_hand_card(small, small_box, neighbor_boxes=[[60, 40, 180, 240]]))
        edge_box = [365, 40, 180, 240]
        _paint_hand_card(small, edge_box)
        self.assertFalse(bv.is_bright_playable_hand_card(small, edge_box))
        self.assertFalse(bv.is_bright_playable_hand_card(None, left_box))
        self.assertFalse(bv.is_bright_playable_hand_card(object(), left_box))
        self.assertFalse(bv.is_bright_playable_hand_card(frame, None))
        self.assertFalse(bv.is_bright_playable_hand_card(frame, [18, 883, 0, 249]))

    def test_card_boxes_rescue_dual_box_compat_and_log_dedup(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._last_turn_count = 6
        left_box = [18, 883, 193, 249]
        nemuke_box = [147, 884, 185, 249]
        dim_box = [275, 883, 192, 250]
        frame = np.full((1280, 720, 3), 60, dtype=np.uint8)
        _paint_hand_card(frame, left_box)
        _paint_hand_card(frame, nemuke_box, body_bgr=(90, 90, 90), name_bg_bgr=(78, 78, 78), ink_bgr=(240, 240, 240))
        _paint_hand_card(frame, dim_box, body_bgr=(80, 90, 100), name_bg_bgr=(163, 163, 163), ink_bgr=(40, 40, 40))

        # 1) 默认 image=None 100% 兼容旧行为：不救回 useless
        solo_results = [
            SimpleNamespace(label="useless", box=left_box, score=0.933),
            SimpleNamespace(label="cards", box=nemuke_box, score=0.945),
            SimpleNamespace(label="useless", box=dim_box, score=0.920),
        ]
        self.assertEqual([b for b, _ in action._hif_card_boxes(solo_results)], [nemuke_box])

        # 2) 传入实图：亮牌 useless 救回、真暗卡 useless 拒救、连帧经真实 _hif_log_changed 去重零刷屏
        logged_messages = []
        decision_logger = PRODUCE.ProduceHIF__ProduceCardsAuto._hif_log_changed.__globals__["logger"]
        with patch.object(decision_logger, "info", side_effect=logged_messages.append):
            for score in (0.933, 0.845, 0.938, 0.956, 0.954):
                frame_results = [
                    SimpleNamespace(label="useless", box=left_box, score=score),
                    SimpleNamespace(label="cards", box=nemuke_box, score=0.945),
                    SimpleNamespace(label="useless", box=dim_box, score=0.920),
                ]
                kept = action._hif_card_boxes(frame_results, image=frame)
                self.assertEqual([b for b, _ in kept], [left_box, nemuke_box])
        rescue_logs = [m for m in logged_messages if "HIF手牌救回" in m]
        self.assertEqual(len(rescue_logs), 1)

        # 3) 同槽双框：高分 useless(x=18, 0.95) + 低分 cards(x=19, 0.65) 在亮牌上不压制且 NMS 合并为 1 框
        dual_results = [
            SimpleNamespace(label="useless", box=left_box, score=0.95),
            SimpleNamespace(label="cards", box=[19, 883, 193, 249], score=0.65),
            SimpleNamespace(label="cards", box=nemuke_box, score=0.945),
        ]
        self.assertEqual([b for b, _ in action._hif_card_boxes(dual_results)], [nemuke_box])
        dual_kept = action._hif_card_boxes(dual_results, image=frame)
        self.assertEqual(len(dual_kept), 2)
        self.assertEqual(dual_kept[0][0], left_box)
        self.assertEqual(dual_kept[1][0], nemuke_box)

        # 4) _hif_frame_boxes 与 _run_battle 透传 image=image（单亮牌误判 useless 直接进入识别而非跳过）
        ctx = SimpleNamespace(
            run_recognition=lambda *_a, **_k: SimpleNamespace(hit=True, all_results=solo_results),
        )
        frame_kept = action._hif_frame_boxes(ctx, frame)
        self.assertEqual([b for b, _ in frame_kept], [left_box, nemuke_box])

        battle_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        seen_boxes = []
        battle_ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame)),
            )),
            run_recognition=lambda node, *_a, **_k: SimpleNamespace(
                hit=node in ("ProduceHIF__ProduceRecognitionSkipRound", "ProduceHIF__ProduceRecognitionCards"),
                all_results=[SimpleNamespace(label="useless", box=left_box, score=0.95)],
                filtered_results=[],
                best_result=None,
            ),
            get_node_data=lambda _name: None,
        )
        battle_action._load_config = lambda *_a: None
        battle_action._load_hif_battle_drink_policy = lambda: None
        battle_action._load_hif_sequences = lambda: None
        battle_action._wait_until_playable = lambda *_a, **_k: True
        battle_action._detect_battle_number = lambda *_a: 1
        battle_action._load_hif_battle_skip = lambda *_a: False
        battle_action._read_turn_count = lambda *_a: 6
        battle_action._process_battle_drink_timing = lambda *_a, **_k: False
        battle_action._hif_no_playable_hand = lambda *_a, **_k: self.fail("救回的单亮牌不应进入无手牌跳过分支")

        def record_identify(_c, _img, _idx, box, *_a):
            seen_boxes.append(box)
            battle_ctx.tasker.stopping = True
            return "あなたがくれた夢+", 0.0

        battle_action._identify_card_cached = record_identify
        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=frame), \
                patch.object(COMMON.time, "sleep"):
            battle_action._run_battle(battle_ctx, SimpleNamespace(node_name="ProduceHIF__ProduceCardsAuto"))
        self.assertEqual(seen_boxes, [left_box])

    def test_no_playable_hand_and_fill_occluded_symmetric_with_bright_rescue(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._hif_log_detection = lambda *_a: None
        action._is_drink_detail_open = lambda *_a: False
        bright_box = [18, 883, 193, 249]
        dim_box = [275, 883, 192, 250]
        frame = np.full((1280, 720, 3), 60, dtype=np.uint8)
        _paint_hand_card(frame, bright_box)
        _paint_hand_card(frame, dim_box, body_bgr=(80, 90, 100), name_bg_bgr=(163, 163, 163), ink_bgr=(40, 40, 40))

        ctx = SimpleNamespace(
            run_recognition=lambda name, *_a, **_k: SimpleNamespace(hit=name.endswith("SkipRound")),
        )

        # 1) 单张亮牌误判 useless：连续多帧绝不误判「游戏内不可用」跳过
        bright_only = [SimpleNamespace(label="useless", box=bright_box, score=0.95)]
        for _ in range(3):
            self.assertFalse(action._hif_no_playable_hand(ctx, frame, bright_only, current_turn=6))
        self.assertEqual(action._hif_unusable_count, 0)
        self.assertIsNone(action._hif_skip_reason)

        # 2) 真压暗卡 useless：连续两帧仍准确判「游戏内不可用」
        dim_only = [SimpleNamespace(label="useless", box=dim_box, score=0.95)]
        self.assertFalse(action._hif_no_playable_hand(ctx, frame, dim_only, current_turn=6))
        self.assertTrue(action._hif_no_playable_hand(ctx, frame, dim_only, current_turn=6))
        self.assertEqual(action._hif_skip_reason, "游戏内不可用")

        # 3) _hif_fill_occluded 对称处理：亮牌误判 useless 不阻断遮挡补回，真暗卡仍阻断补回
        hand4 = [
            ([18, 883, 193, 249], 0.95),
            ([190, 883, 185, 249], 0.95),
            ([350, 883, 185, 249], 0.95),
            ([515, 883, 185, 249], 0.95),
        ]
        fill_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        fill_action._hif_bind_hand(hand4)
        fill_action._hif_detail_keys = {0: "あなたがくれた夢+", 1: "眠気", 2: "存在感+", 3: "精神統一+"}
        raised1 = ([190, 855, 185, 249], 0.95)
        kept3 = [raised1, hand4[2], hand4[3]]
        # image=None 保持旧语义：高分 useless 阻断补回
        self.assertEqual(fill_action._hif_fill_occluded(kept3, bright_only), kept3)
        # 传入实图：亮牌误判 useless 允许补回，真暗卡 useless 阻断补回
        filled = fill_action._hif_fill_occluded(kept3, bright_only, image=frame)
        self.assertEqual(len(filled), 4)
        self.assertEqual(filled[0][0], hand4[0][0])

        dim_frame = np.full((1280, 720, 3), 60, dtype=np.uint8)
        _paint_hand_card(dim_frame, bright_box, body_bgr=(80, 90, 100), name_bg_bgr=(163, 163, 163), ink_bgr=(40, 40, 40))
        self.assertEqual(fill_action._hif_fill_occluded(kept3, bright_only, image=dim_frame), kept3)

        # 4) _release_unusable_paired_card 对称处理：前置用饮后配对亮牌连 2 帧误标 useless 不误解锁，真压暗仍解锁
        pair_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        pair_action._paired_card = {"key": "あなたがくれた夢+", "box": bright_box}
        for _ in range(3):
            pair_action._release_unusable_paired_card(bright_only, image=frame)
        self.assertIsNotNone(pair_action._paired_card)
        self.assertEqual(pair_action._paired_unusable_count, 0)
        pair_action._release_unusable_paired_card(bright_only, image=dim_frame)
        pair_action._release_unusable_paired_card(bright_only, image=dim_frame)
        self.assertIsNone(pair_action._paired_card)
        self.assertIn("あなたがくれた夢+", pair_action._sequence_before_failed)


if __name__ == "__main__":
    unittest.main()
