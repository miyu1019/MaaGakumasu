"""自定义卡角标、橙红 + 徽标、左缘 [+1] 菱形及详情白框快筛单元测试。"""
from __future__ import annotations

import time
import unittest
from typing import Optional

import cv2
import numpy as np

from extensions.hif import battle_vision as bv


def _paint_card(
    frame: np.ndarray,
    box: list[int],
    *,
    card_kind: str = "hand",
    custom_count: Optional[int] = None,
    pale_card: bool = False,
    dim_factor: float = 1.0,
    glowstick: bool = False,
    solid_green: bool = False,
    green_bg: bool = False,
    flash_mode: Optional[str] = None,
    nameplate_ink: bool = True,
) -> None:
    bx, by, bw, bh = box
    spec = bv._CUSTOM_BADGE_SPECS[card_kind]
    if green_bg:
        card = np.full((bh, bw, 3), (108, 199, 56), dtype=np.uint8)
    elif pale_card:
        card = np.full((bh, bw, 3), (242, 238, 236), dtype=np.uint8)
        cv2.rectangle(card, (0, 0), (bw - 1, bh - 1), (206, 206, 210), 8)
        cv2.rectangle(card, (18, 42), (bw - 18, bh // 2 - 6), (214, 214, 218), -1)
    else:
        card = np.full((bh, bw, 3), (226, 204, 178), dtype=np.uint8)
        cv2.rectangle(card, (0, 0), (bw - 1, bh - 1), (50, 173, 243), 8)

    if card_kind == "hand":
        ny0 = max(0, bh - 34)
        card[ny0:bh, 2 : bw - 2] = (244, 244, 244)
        if nameplate_ink:
            for idx in range(5):
                gx = 20 + idx * 18
                if gx + 10 < bw - 6:
                    card[bh - 22 : bh - 10, gx : gx + 3] = (38, 38, 38)
                    card[bh - 18 : bh - 15, gx : gx + 10] = (38, 38, 38)

    cx = int(round(bw * spec["cx_norm"]))
    cy = int(round(bh * spec["cy_norm"]))
    rad_outer = 16 if card_kind == "hand" else 13
    rad_core = 13 if card_kind == "hand" else 11

    if glowstick:
        cv2.line(card, (cx - 10, cy - 34), (cx + 12, cy + 16), (112, 214, 134), 12)
        cv2.line(card, (cx - 10, cy - 34), (cx + 12, cy + 16), (146, 236, 162), 6)

    if custom_count is not None or solid_green:
        cv2.circle(card, (cx, cy), rad_outer, (140, 226, 98), -1)
        cv2.circle(card, (cx, cy), rad_core, (108, 199, 56), -1)
        if custom_count in bv.CUSTOM_BADGE_DIGIT_GLYPHS:
            glyph = np.array(
                [[1 if ch == "#" else 0 for ch in row] for row in bv.CUSTOM_BADGE_DIGIT_GLYPHS[custom_count]],
                dtype=np.uint8,
            )
            gsize = 18 if card_kind == "hand" else 14
            if gsize != 18:
                glyph = cv2.resize(glyph, (gsize, gsize), interpolation=cv2.INTER_NEAREST)
            gh = gsize // 2
            card[cy - gh : cy - gh + gsize, cx - gh : cx - gh + gsize][glyph > 0] = (232, 255, 226)
        elif custom_count == 3:
            # 未入库 3 定制字形（与 1/2 低相关，用于验证降级 (True, None)）
            glyph3 = (
                "..................",
                ".....########.....",
                "....##########....",
                "....##......##....",
                "............##....",
                "............##....",
                ".......######.....",
                ".......######.....",
                "............##....",
                "............##....",
                "............##....",
                "....##......##....",
                "....##########....",
                ".....########.....",
                "..................",
                "..................",
                "..................",
                "..................",
            )
            gmat = np.array([[1 if ch == "#" else 0 for ch in row] for row in glyph3], dtype=np.uint8)
            gsize = 18 if card_kind == "hand" else 14
            if gsize != 18:
                gmat = cv2.resize(gmat, (gsize, gsize), interpolation=cv2.INTER_NEAREST)
            gh = gsize // 2
            card[cy - gh : cy - gh + gsize, cx - gh : cx - gh + gsize][gmat > 0] = (232, 255, 226)

    if flash_mode == "full":
        card[:, :] = (250, 250, 250)
    elif flash_mode == "partial":
        card = np.clip(card.astype(np.float32) * 0.14 + 255.0 * 0.86, 0, 255).astype(np.uint8)
    elif dim_factor < 1.0:
        card = np.clip(card.astype(np.float32) * float(dim_factor), 0, 255).astype(np.uint8)

    frame[by : by + bh, bx : bx + bw] = card


def _paint_detail_panel(frame: np.ndarray, *, top_y: int = 580, dx: int = 0) -> None:
    x0 = 90 + dx
    frame[top_y : top_y + 120, x0 : x0 + 542] = (248, 248, 248)
    frame[top_y : top_y + 2, x0 : x0 + 542] = (205, 205, 205)
    frame[top_y : top_y + 120, x0 : x0 + 5] = (205, 205, 205)
    frame[top_y : top_y + 120, x0 + 534 : x0 + 539] = (205, 205, 205)


def _reference_panel_title_roi(image: np.ndarray) -> Optional[list[int]]:
    """全区参照实现，对照验证快筛等价性。"""
    if not bv._is_reference_frame(image):
        return None
    patch = image[250:860, 82:640, :3].astype(np.int16)
    ch_max = patch.max(axis=2)
    ch_min = patch.min(axis=2)
    gray = (ch_max - ch_min < 12) & (ch_min > 175) & (ch_max < 235)
    white = ch_min > 240
    for dx in (0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5, -6, 6, -7, 7, -8, 8):
        start = 8 + dx
        g = gray[:, start : start + 542]
        v = white[:, start : start + 542]
        left = np.r_[0.0, np.cumsum(g[:, :5].mean(axis=1))]
        right = np.r_[0.0, np.cumsum(g[:, 534:539].mean(axis=1))]
        hits = np.flatnonzero(
            (g[:530, 30:510].mean(axis=1) > 0.80)
            & (v[8:538, 30:470].mean(axis=1) > 0.90)
            & ((left[80:610] - left[18:548]) / 62.0 > 0.65)
            & ((right[80:610] - right[18:548]) / 62.0 > 0.65)
        )
        if len(hits):
            return [120 + dx, 250 + int(hits[0]) + 8, 480, 48]
    return None


def _paint_extra_play_diamond(
    frame: np.ndarray,
    box: list[int],
    slot_cy_off: int,
    *,
    blank_inner: bool = False,
) -> None:
    bx, by, _, _ = box
    tpl = bv.EXTRA_PLAY_DIAMOND_TEMPLATE
    # 模板居中落在 [bx+6, by+slot_cy_off-11] 22×22 蓝菱形槽
    x0 = bx + 6
    y0 = by + slot_cy_off - 11
    patch = np.zeros((22, 22, 3), dtype=np.uint8)
    # 构造满足 B-R>=45 蓝色预筛的像素
    if blank_inner:
        flat = tpl.copy()
        flat[6:16, 5:16] = 115
        gray = flat
    else:
        gray = tpl
    patch[:, :, 0] = np.clip(gray.astype(np.int16) + 55, 0, 255).astype(np.uint8)
    patch[:, :, 1] = gray
    patch[:, :, 2] = np.clip(gray.astype(np.int16) - 40, 0, 255).astype(np.uint8)
    frame[y0 : y0 + 22, x0 : x0 + 22] = patch


class CustomBadgeVisionTest(unittest.TestCase):
    def test_detect_custom_badge_across_surfaces_counts_and_suggestions_recentering(self):
        frame = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 70, dtype=np.uint8)
        hand_box = [18, 884, 188, 250]
        sugg_box = [8, 871, 208, 276]
        grid_box = [219, 777, 132, 132]
        thumb_box = [35, 266, 143, 143]

        for count in (1, 2):
            _paint_card(frame, hand_box, card_kind="hand", custom_count=count)
            self.assertEqual(bv.detect_custom_badge(frame, hand_box, card_kind="hand"), (True, count))
            self.assertEqual(
                bv.detect_custom_badge(frame, sugg_box, card_kind="hand", yolo_label="suggestions"),
                (True, count),
            )
            self.assertEqual(bv.detect_custom_badge(frame, sugg_box, card_kind="hand"), (True, count))

            _paint_card(frame, grid_box, card_kind="grid", custom_count=count)
            self.assertEqual(bv.detect_custom_badge(frame, grid_box, card_kind="grid"), (True, count))

            _paint_card(frame, thumb_box, card_kind="detail_thumb", custom_count=count)
            self.assertEqual(bv.detect_custom_badge(frame, thumb_box, card_kind="detail_thumb"), (True, count))

        _paint_card(frame, hand_box, card_kind="hand", custom_count=3)
        self.assertEqual(bv.detect_custom_badge(frame, hand_box, card_kind="hand"), (True, None))

    def test_detect_custom_badge_hard_negatives_and_invalid_inputs(self):
        frame = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 70, dtype=np.uint8)
        hand_box = [18, 884, 188, 250]
        grid_box = [219, 777, 132, 132]
        thumb_box = [35, 266, 143, 143]

        for kind, box in (("hand", hand_box), ("grid", grid_box), ("detail_thumb", thumb_box)):
            for kwargs in ({"glowstick": True}, {"solid_green": True}, {"green_bg": True}, {}):
                _paint_card(frame, box, card_kind=kind, **kwargs)
                self.assertEqual(bv.detect_custom_badge(frame, box, card_kind=kind), (False, 0), (kind, kwargs))

        self.assertEqual(bv.detect_custom_badge(None, hand_box), (None, None))
        self.assertEqual(bv.detect_custom_badge(frame, None), (None, None))
        self.assertEqual(bv.detect_custom_badge(frame, hand_box, card_kind="unknown"), (None, None))
        self.assertEqual(bv.detect_custom_badge(frame, [-120, 884, 188, 250]), (None, None))

    def test_detect_custom_badge_two_stage_washout_guard_vs_pale_cards(self):
        frame = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 70, dtype=np.uint8)
        hand_box = [18, 884, 188, 250]

        for count, expected in ((None, (False, 0)), (1, (True, 1)), (2, (True, 2))):
            _paint_card(frame, hand_box, card_kind="hand", custom_count=count, pale_card=True)
            self.assertEqual(bv.detect_custom_badge(frame, hand_box, card_kind="hand"), expected)

        for flash_mode in ("full", "partial"):
            for count in (None, 1, 2):
                _paint_card(frame, hand_box, card_kind="hand", custom_count=count, flash_mode=flash_mode)
                self.assertEqual(
                    bv.detect_custom_badge(frame, hand_box, card_kind="hand"),
                    (None, None),
                    (flash_mode, count),
                )

    def test_detect_custom_badge_dimmed_and_jitter_robustness(self):
        frame = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 70, dtype=np.uint8)
        box = [40, 884, 188, 250]

        for dim in (0.75, 0.50, 0.35, 0.30):
            for count in (1, 2):
                _paint_card(frame, box, card_kind="hand", custom_count=count, dim_factor=dim)
                self.assertEqual(bv.detect_custom_badge(frame, box, card_kind="hand"), (True, count), (dim, count))

        _paint_card(frame, box, card_kind="hand", custom_count=2)
        for dx in (-6, -3, 0, 3, 6):
            for dy in (-6, -3, 0, 3, 6):
                self.assertEqual(
                    bv.detect_custom_badge(frame, [box[0] + dx, box[1] + dy, 188, 250], card_kind="hand"),
                    (True, 2),
                    (dx, dy),
                )

    def test_detect_orange_plus_badge_semantics_and_guards(self):
        frame = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 90, dtype=np.uint8)
        box = [18, 884, 188, 250]
        # 暗底无亮白铭牌（压暗卡）必须保守返回 None，绝不下明确 False
        self.assertIsNone(bv.detect_orange_plus_badge(frame, box))

        # 补上亮白未压暗卡名条（模拟正常亮卡），确定无橙红「+」时返回 False
        _paint_card(frame, box, card_kind="hand")
        self.assertIs(bv.detect_orange_plus_badge(frame, box), False)

        # 卡内红橙区与下方耗体心均在徽标 ROI 外，不得误报
        frame[1035:1052, 160:182] = (30, 85, 240)
        frame[1060:1080, 185:205] = (30, 85, 240)
        self.assertIs(bv.detect_orange_plus_badge(frame, box), False)

        # 右下橙红「+」徽标像素（含 suggestions 过宽框重居中）
        frame[1036:1048, 190:202] = (40, 95, 240)
        self.assertIs(bv.detect_orange_plus_badge(frame, box), True)
        self.assertIs(bv.detect_orange_plus_badge(frame, [8, 871, 208, 276]), True)

        self.assertIsNone(bv.detect_orange_plus_badge(frame, [18, 884, 160, 250]))

        flashed = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 248, dtype=np.uint8)
        self.assertIsNone(bv.detect_orange_plus_badge(flashed, box))

        self.assertIsNone(bv.detect_orange_plus_badge(np.zeros((100, 100, 3), dtype=np.uint8), box))
        self.assertIsNone(bv.detect_orange_plus_badge(frame, None))

    def test_detect_extra_play_diamond_four_slots_and_draw_icon_rejection(self):
        box = [40, 884, 188, 250]
        sugg_box = [30, 871, 208, 276]

        clean = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 80, dtype=np.uint8)
        _paint_card(clean, box, card_kind="hand")
        self.assertIs(bv.detect_extra_play_diamond(clean, box), False)

        for slot_cy in bv.EXTRA_PLAY_DIAMOND_SLOT_CYS:
            frame = clean.copy()
            _paint_extra_play_diamond(frame, box, slot_cy)
            self.assertIs(bv.detect_extra_play_diamond(frame, box), True, slot_cy)
            self.assertIs(bv.detect_extra_play_diamond(frame, sugg_box, yolo_label="suggestions"), True, slot_cy)

        draw_like = clean.copy()
        _paint_extra_play_diamond(draw_like, box, bv.EXTRA_PLAY_DIAMOND_SLOT_CYS[0], blank_inner=True)
        self.assertIs(bv.detect_extra_play_diamond(draw_like, box), False)

        flashed = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 250, dtype=np.uint8)
        self.assertIsNone(bv.detect_extra_play_diamond(flashed, box))
        self.assertIsNone(bv.detect_extra_play_diamond(clean, None))
        self.assertIsNone(bv.detect_extra_play_diamond(clean, [40, 1120, 188, 250]))

    def test_panel_title_roi_fast_prescreen_matches_reference_and_accelerates_non_panel(self):
        rng = np.random.default_rng(7)
        no_panel = rng.integers(30, 180, size=(bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.uint8)
        glare = no_panel.copy()
        glare[420:425, 100:620] = (205, 205, 205)
        glare[428:445, 100:620] = (250, 250, 250)  # 仅横条无左右竖边
        for img in (no_panel, glare):
            self.assertEqual(bv.panel_title_roi(img), _reference_panel_title_roi(img))
            self.assertIsNone(bv.panel_title_roi(img))

        for top_y, dx in ((320, 0), (580, -4), (660, 5), (770, 0)):
            panel = no_panel.copy()
            _paint_detail_panel(panel, top_y=top_y, dx=dx)
            got = bv.panel_title_roi(panel)
            ref = _reference_panel_title_roi(panel)
            self.assertIsNotNone(got, (top_y, dx))
            self.assertIsNotNone(ref, (top_y, dx))
            self.assertLessEqual(abs(got[0] - (120 + dx)), 1)
            self.assertEqual(got[1:], ref[1:], (top_y, dx))
            self.assertEqual(got[1:], [top_y + 8, 480, 48])

        # 宽松 2.0ms 上限防止 CI 负载抖动
        times_ms = []
        for _ in range(30):
            t0 = time.perf_counter()
            self.assertIsNone(bv.panel_title_roi(no_panel))
            times_ms.append((time.perf_counter() - t0) * 1000.0)
        self.assertLess(float(np.median(times_ms)), 2.0)


if __name__ == "__main__":
    unittest.main()
