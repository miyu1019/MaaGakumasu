"""纯视觉辅助 battle_vision、战斗识别稳态/提速与开场等待保护回归测试。"""
import sys
import math
import pathlib
import unittest
import importlib
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from test_hif_behavior import COMMON, PRODUCE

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
        sys.modules.pop("extensions.hif.battle_vision", None)
        with patch.dict(sys.modules, blocked), \
                patch.object(sys, "path", [str(ROOT), *sys.path]), \
                patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
            bv = importlib.import_module("extensions.hif.battle_vision")
        self.assertEqual(bv.extra_turn_badge_state(np.zeros((1280, 720, 3), dtype=np.uint8)), "absent")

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

        # 3) 全力值主读 miss -> 3× 放大补读成功
        def fp_reco(_node, img, pipeline_override=None):
            if img.shape == (46 * 3, 50 * 3, 3):
                return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="10", box=[5, 5, 30, 30])])
            return SimpleNamespace(hit=False, filtered_results=[])

        self.assertEqual(action._read_full_power_value(SimpleNamespace(run_recognition=fp_reco), image), 10)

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
            # 开场 allow_health_exit=False：不会因连续 2 帧 miss HealthFlag 早退，等到 SKIP 稳定 3 帧返回 True
            self.assertTrue(action._wait_until_playable(ctx, confirmation_count=3, allow_health_exit=False))

        # 对照：战斗中 allow_health_exit=True 保持连丢 2 帧 HealthFlag 早退
        idx["n"] = -1
        with patch.object(COMMON.time, "sleep"):
            self.assertFalse(action._wait_until_playable(ctx, confirmation_count=3, allow_health_exit=True))
        self.assertEqual(idx["n"], 1)

        # 开场 allow_health_exit=False 下若已进入结算页（次へ连续 2 帧命中），应安全返回 False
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


if __name__ == "__main__":
    unittest.main()
