"""HIF 本战纯视觉辅助（纯 Python + numpy / 可选 cv2，严格零 maa 导入）。"""
from __future__ import annotations

import re
import math
import hashlib
import numbers
import unicodedata
from typing import Callable, Optional

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

FRAME_WIDTH = 720
FRAME_HEIGHT = 1280
# 额外回合 +N 徽标：宽边距 OCR 框 + 白底蓝字像素判别框与四内边白带门禁
EXTRA_TURN_ROI = (98, 119, 62, 39)
EXTRA_TURN_PIXEL_ROI = (101, 121, 47, 32)
EXTRA_TURN_ABSENT_BLUE_MAX = 7
EXTRA_TURN_ABSENT_WHITE_MAX = 199
EXTRA_TURN_PRESENT_BLUE_MIN = 25
EXTRA_TURN_PRESENT_WHITE_MIN = 500
# 胶囊四内边相对 EXTRA_TURN_ROI=(98,119,62,39) 的白带区域（对齐 EX 86c1074，避开 +2/+10 蓝字区）。
EXTRA_TURN_INNER_WHITE_EDGES = (
    (16, 3, 40, 7),
    (16, 31, 40, 34),
    (3, 13, 7, 24),
    (51, 13, 54, 24),
)
# 仅当外部右带为全黑合成桩（像素局限在 EXTRA_TURN_PIXEL_ROI）时回退校验内侧右带。
EXTRA_TURN_RIGHT_EDGE_FALLBACK = (46, 13, 50, 24)
EXTRA_TURN_PIXEL_INNER_EDGES = (
    (13, 1, 37, 5),
    (13, 29, 37, 32),
    (0, 11, 4, 22),
    (43, 11, 47, 22),
)
EXTRA_TURN_INNER_WHITE_MIN_RATIO = 0.90
EXTRA_TURN_TIGHT_INK_MIN = 12

HAND_CARD_WIDTH = 188
HAND_FLASH_BRIGHTNESS = 230
HAND_FLASH_RATIO = 0.96
BRIGHT_HAND_FLASH_RATIO = 0.90
BRIGHT_HAND_NEIGHBOR_MIN_DX = 50
BRIGHT_HAND_NAME_BOTTOM_CAP = 1134
BRIGHT_HAND_MIN_WIDTH = 36
BRIGHT_HAND_MIN_HEIGHT = 12
BRIGHT_HAND_P75_MIN = 220.0
BRIGHT_HAND_WHITE_MIN_CH = 215
BRIGHT_HAND_WHITE_MAX_SAT = 25
BRIGHT_HAND_WHITE_MIN_RATIO = 0.45
BRIGHT_HAND_DARK_INK_MAX_CH = 140
BRIGHT_HAND_DARK_INK_MIN_PIXELS = 30
TITLE_NCC_THRESHOLD = 0.99

ATTRIBUTE_COLOR_ROI = (119, 49, 75, 56)
RING_CENTER = (62, 90)
RING_OUTER_RADIUS = 40
RING_INNER_RADII = (37, 38)
RING_MAX_TOTAL_TURNS = 30

SQUARE_GRID_COL_XS = (140, 286, 432, 578)
SQUARE_GRID_BOX_SIZE = 132
SQUARE_GRID_EDGE_THRESHOLD = 22.0
SQUARE_GRID_MIN_EDGE_RATIO = 0.65

_HOLD_COUNT_TRANS = str.maketrans("０１２３４５６７８９／．（）－−＋　", "0123456789/.()--+ ")
_HOLD_COUNT_RE = re.compile(r"(?<![0-9./+\-])([0-9]+)\s*/\s*([0-9]+)(?![0-9./])")


def _has_cv2_resize() -> bool:
    return cv2 is not None and callable(getattr(cv2, "resize", None))


def _is_bgr_image(image) -> bool:
    ndarray = getattr(np, "ndarray", None)
    return (
        ndarray is not None
        and isinstance(image, ndarray)
        and image.ndim == 3
        and image.shape[0] > 0
        and image.shape[1] > 0
        and image.shape[2] >= 3
    )


def _crop_bgr(image, roi) -> Optional[np.ndarray]:
    """按 [x, y, w, h] 安全裁切 BGR 子图；坐标非法或非 ndarray 返回 None。"""
    if not _is_bgr_image(image) or roi is None or len(roi) < 4:
        return None
    x, y, w, h = (int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3]))
    if w <= 0 or h <= 0 or x < 0 or y < 0:
        return None
    height, width = image.shape[:2]
    if x + w > width or y + h > height:
        return None
    crop = image[y : y + h, x : x + w, :3]
    return crop if crop.shape[:2] == (h, w) else None


def crop_hash(image, roi) -> Optional[tuple[int, int, str]]:
    """计算 ROI 区域内容摘要 (width, height, sha256)，用于短期 OCR 缓存。"""
    crop = _crop_bgr(image, roi)
    if crop is None:
        return None
    h, w = crop.shape[:2]
    return w, h, hashlib.sha256(np.ascontiguousarray(crop).tobytes()).hexdigest()


def _is_reference_frame(image) -> bool:
    return (
        _is_bgr_image(image)
        and abs(int(image.shape[1]) - FRAME_WIDTH) <= 8
        and abs(int(image.shape[0]) - FRAME_HEIGHT) <= 12
    )


def _extra_turn_ink_mask(patch: np.ndarray) -> np.ndarray:
    blue, green, red = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    return (blue > 195) & (green > red + 45) & (blue > green + 28)


def _extra_turn_inner_white_edges_ok(white_mask: np.ndarray, edge_roi) -> bool:
    h, w = white_mask.shape[:2]
    norm_roi = tuple(int(v) for v in edge_roi[:4])
    if norm_roi == EXTRA_TURN_ROI and (w, h) == (62, 39):
        top_e, bot_e, left_e, right_e = EXTRA_TURN_INNER_WHITE_EDGES
        for left, top, right, bottom in (top_e, bot_e, left_e):
            strip = white_mask[top:bottom, left:right]
            if strip.size == 0 or float(strip.mean()) < EXTRA_TURN_INNER_WHITE_MIN_RATIO:
                return False
        rl, rt, rr, rb = right_e
        right_strip = white_mask[rt:rb, rl:rr]
        right_ratio = float(right_strip.mean()) if right_strip.size else 0.0
        if right_ratio >= EXTRA_TURN_INNER_WHITE_MIN_RATIO:
            return True
        if right_ratio < 0.10:
            fl, ft, fr, fb = EXTRA_TURN_RIGHT_EDGE_FALLBACK
            fb_strip = white_mask[ft:fb, fl:fr]
            return bool(fb_strip.size and float(fb_strip.mean()) >= EXTRA_TURN_INNER_WHITE_MIN_RATIO)
        return False
    if norm_roi == EXTRA_TURN_PIXEL_ROI and (w, h) == (47, 32):
        edges = EXTRA_TURN_PIXEL_INNER_EDGES
    elif w >= 16 and h >= 16:
        band_y = max(2, h // 8)
        band_x = max(2, w // 10)
        edges = (
            (w // 4, 1, (w * 3) // 4, 1 + band_y),
            (w // 4, h - band_y, (w * 3) // 4, h),
            (0, h // 3, band_x, (h * 3) // 4),
            (w - band_x, h // 3, w, (h * 3) // 4),
        )
    else:
        return True
    for left, top, right, bottom in edges:
        strip = white_mask[top:bottom, left:right]
        if strip.size == 0 or float(strip.mean()) < EXTRA_TURN_INNER_WHITE_MIN_RATIO:
            return False
    return True


def extra_turn_badge_state(image, roi=EXTRA_TURN_ROI) -> Optional[str]:
    """双阈值三态判断额外回合 +N 徽标，叠加胶囊四内边白带门禁抗舞台白蓝强光误触发。"""
    use_default = roi is None or tuple(roi) == EXTRA_TURN_ROI
    sample_roi = EXTRA_TURN_PIXEL_ROI if use_default else roi
    crop = _crop_bgr(image, sample_roi)
    if crop is None:
        return None
    patch = crop.astype(np.int16)
    min_ch = patch.min(axis=2)
    white_count = int((min_ch > 235).sum())
    # 无白色胶囊底即明确无 +N 徽标，免疫纯蓝舞台光扫过 ROI；白光/半遮挡 (>199) 仍走护栏判 None。
    if white_count <= EXTRA_TURN_ABSENT_WHITE_MAX:
        return "absent"
    ink_count = int(_extra_turn_ink_mask(patch).sum())
    if ink_count >= EXTRA_TURN_PRESENT_BLUE_MIN and white_count >= EXTRA_TURN_PRESENT_WHITE_MIN:
        if use_default:
            outer_crop = _crop_bgr(image, EXTRA_TURN_ROI)
            if outer_crop is None:
                return None
            edge_white = outer_crop.astype(np.int16).min(axis=2) > 225
            edge_roi = EXTRA_TURN_ROI
        else:
            edge_white = min_ch > 225
            edge_roi = sample_roi
        if _extra_turn_inner_white_edges_ok(edge_white, edge_roi):
            return "present"
    return None


def extra_turn_blue_tight_roi(image, roi=EXTRA_TURN_ROI) -> Optional[list[int]]:
    """在胶囊 ROI 内定位最大白色连通域并按青蓝字墨水紧裁（外扩 ±3..4px），供 only_rec=True 补读。"""
    target_roi = EXTRA_TURN_ROI if roi is None else roi
    crop = _crop_bgr(image, target_roi)
    if crop is None:
        return None
    rx, ry, rw, rh = (int(target_roi[0]), int(target_roi[1]), int(target_roi[2]), int(target_roi[3]))
    patch = crop.astype(np.int16)
    white = patch.min(axis=2) > 225
    if not white.any():
        return None
    if white.all():
        top, left, bottom, right = 0, 0, rh, rw
        largest_area = rw * rh
    else:
        visited = np.zeros_like(white)
        largest: list[tuple[int, int]] = []
        for sy, sx in zip(*np.nonzero(white)):
            sy_i, sx_i = int(sy), int(sx)
            if visited[sy_i, sx_i]:
                continue
            stack = [(sy_i, sx_i)]
            component: list[tuple[int, int]] = []
            visited[sy_i, sx_i] = True
            while stack:
                cy, cx = stack.pop()
                component.append((cy, cx))
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < rh and 0 <= nx < rw and white[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
            if len(component) > len(largest):
                largest = component
        largest_area = len(largest)
        if largest_area < rw * rh * 0.20:
            return None
        bounds = np.asarray(largest)
        top, left = int(bounds[:, 0].min()), int(bounds[:, 1].min())
        bottom, right = int(bounds[:, 0].max()) + 1, int(bounds[:, 1].max()) + 1
    if largest_area < rw * rh * 0.20:
        return None
    ink = _extra_turn_ink_mask(patch)
    glyphs = ink[top:bottom, left:right]
    if int(glyphs.sum()) < EXTRA_TURN_TIGHT_INK_MIN:
        return None
    ys, xs = np.nonzero(glyphs)
    minx, miny = left + int(xs.min()), top + int(ys.min())
    maxx, maxy = left + int(xs.max()), top + int(ys.max())
    pad_left, pad_top = max(0, minx - 3), max(0, miny - 3)
    pad_right, pad_bottom = min(rw, maxx + 4), min(rh, maxy + 4)
    if pad_right <= pad_left or pad_bottom <= pad_top:
        return None
    return [rx + pad_left, ry + pad_top, pad_right - pad_left, pad_bottom - pad_top]


def trim_overwide_hand_box(box: list[int], score: float = 1.0) -> list[int]:
    """裁去 YOLO 右缘过宽拉伸伪影：仅高分且 221<=w<=260, 235<=h<=260 时裁回 w=188，不误伤双卡合并框。"""
    x, y, w, h = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    valid_score = False
    if score is not None and not isinstance(score, bool):
        try:
            score_val = float(score)
            valid_score = math.isfinite(score_val) and score_val >= 0.8
        except (TypeError, ValueError):
            valid_score = False
    if 221 <= w <= 260 and 235 <= h <= 260 and valid_score:
        return [x, y, HAND_CARD_WIDTH, h]
    return [x, y, w, h]


def panel_title_roi(image) -> Optional[list[int]]:
    """纯 numpy 矢量化定位选中卡详情白框的顶灰边与白底标题区，返回 [x, y, w, h]。"""
    if not _is_reference_frame(image):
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


def is_detail_panel_false_card(image, box: list[int]) -> bool:
    """判断卡框是否为详情白板左半被误检为飞牌（结合详情顶框与 x≈90、y+h≈820）。"""
    if not _is_reference_frame(image) or box is None or len(box) < 4:
        return False
    x, y, w, h = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    if not (100 <= w <= 280 and 150 <= h <= 450 and abs(x - 90) <= 14 and abs(y + h - 820) <= 16):
        return False
    title = panel_title_roi(image)
    return bool(title is not None and abs(x + 30 - title[0]) <= 10 and abs(y + 8 - title[1]) <= 10)


def detect_select_badge_orange(image, box: list[int]) -> bool:
    """纯 numpy 检测卡位下方橙色 SELECT 徽标（y=1110..1155，cx±48，占比 > 0.12）。"""
    if not _is_bgr_image(image) or box is None or len(box) < 4:
        return False
    x, _, w, h = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    if w <= 0 or h <= 0:
        return False
    height, width = image.shape[:2]
    cx = int(x + w / 2)
    x0, x1 = max(0, cx - 48), min(width, cx + 48)
    y0, y1 = max(0, 1110), min(height, 1155)
    if x1 <= x0 or y1 <= y0:
        return False
    badge = image[y0:y1, x0:x1, :3].astype(np.int16)
    orange = (badge[:, :, 2] > 210) & (badge[:, :, 1] > 100) & (badge[:, :, 1] < 235) & (badge[:, :, 0] < 125)
    return bool(badge.size and float(orange.mean()) > 0.12)


def same_title_panel(first, second, roi=None) -> bool:
    """纯 numpy 比对两帧详情白框标题区：±2px 平移容错 + 均值差 <1.5 且墨水像素(min<180)离群率 <0.06。"""
    if not (_is_bgr_image(first) and _is_bgr_image(second)):
        return False
    if roi is None:
        p = panel_title_roi(first)
        q = panel_title_roi(second)
        if p is None or q is None or max(abs(a - b) for a, b in zip(p, q)) > 8:
            return False
    else:
        if len(roi) < 4:
            return False
        p = [int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3])]
        q = p
    px, py, pw, ph = p
    qx, qy, qw, qh = q
    pad = 2 if roi is not None and min(pw, ph) <= 36 else 8
    if pw <= pad * 2 or ph <= pad * 2 or qw <= pad * 2 or qh <= pad * 2:
        return False
    ax0, ay0, ax1, ay1 = px + pad, py + pad, px + pw - pad, py + ph - pad
    if ax0 < 0 or ay0 < 0 or ax1 > first.shape[1] or ay1 > first.shape[0] or ax1 <= ax0 or ay1 <= ay0:
        return False
    a = first[ay0:ay1, ax0:ax1, :3].astype(np.int16)
    h2, w2 = second.shape[:2]
    for dy in (0, -1, 1, -2, 2):
        for dx in (0, -1, 1, -2, 2):
            bx0, by0, bx1, by1 = qx + pad + dx, qy + pad + dy, qx + qw - pad + dx, qy + qh - pad + dy
            if bx0 < 0 or by0 < 0 or bx1 > w2 or by1 > h2:
                continue
            b = second[by0:by1, bx0:bx1, :3].astype(np.int16)
            if a.shape != b.shape or not a.size:
                continue
            delta = np.abs(a - b)
            ink = (a.min(axis=2) < 180) | (b.min(axis=2) < 180)
            if float(delta.mean()) < 1.5 and (not ink.any() or float((delta.max(axis=2)[ink] > 24).mean()) < 0.06):
                return True
    return False


def is_raised_hand_box(image, box: list[int], baseline_y: int) -> bool:
    """判断手牌框相对基线是否抬起：常规 >=18px；同时命中橙色 SELECT 徽标与详情白框时放宽至 >=8px。"""
    if (
        box is None
        or len(box) < 4
        or baseline_y is None
        or isinstance(baseline_y, bool)
        or not math.isfinite(float(baseline_y))
    ):
        return False
    _, y, w, h = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    if w <= 0 or h <= 0:
        return False
    rise = int(baseline_y) - y
    if rise >= 18:
        return True
    if rise < 8 or not _is_bgr_image(image):
        return False
    return detect_select_badge_orange(image, box) and panel_title_roi(image) is not None


def extra_turn_badge(
    image,
    ocr_reader: Optional[Callable[[np.ndarray, list[int]], Optional[str]]] = None,
    roi=EXTRA_TURN_ROI,
) -> Optional[int]:
    """三态解析额外回合 +N：明确消失返回 0，明确读到返回正整数，其余返回 None。"""
    state = extra_turn_badge_state(image, roi=roi)
    if state == "absent":
        return 0
    if state != "present" or ocr_reader is None:
        return None
    text = ocr_reader(image, [int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3])])
    if not text:
        return None
    normalized = unicodedata.normalize("NFKC", str(text))
    match = re.fullmatch(r"\s*\+\s*([1-9]\d?)\s*", normalized)
    return int(match.group(1)) if match else None


def is_card_flashing(
    image,
    box,
    *,
    brightness: int = HAND_FLASH_BRIGHTNESS,
    ratio: float = HAND_FLASH_RATIO,
) -> bool:
    """判断单张手牌中央区域是否被抽牌/强化白光动画覆盖。"""
    if not _is_bgr_image(image) or box is None or len(box) < 4:
        return False
    x, y, w, h = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    if w < 12 or h < 12:
        return False
    height, width = image.shape[:2]
    x0 = max(0, x + w // 6)
    x1 = min(width, x + (w * 5) // 6)
    y0 = max(0, y + h // 6)
    y1 = min(height, y + (h * 5) // 6)
    if x1 <= x0 or y1 <= y0:
        return False
    center = image[y0:y1, x0:x1, :3]
    return bool(center.size > 0 and float((center >= brightness).mean()) > ratio)


def is_hand_flash_frame(
    image,
    boxes,
    *,
    brightness: int = HAND_FLASH_BRIGHTNESS,
    ratio: float = HAND_FLASH_RATIO,
) -> bool:
    """判断本帧手牌中是否存在白光抽牌/强化动画帧。"""
    if not _is_bgr_image(image) or not boxes:
        return False
    for item in boxes:
        box = item[0] if isinstance(item, tuple) else item
        if is_card_flashing(image, box, brightness=brightness, ratio=ratio):
            return True
    return False


def is_bright_playable_hand_card(image, box, neighbor_boxes=()) -> bool:
    """判定 YOLO 误判为 useless 的手牌是否实为亮白名字条可出牌，拒救真暗卡/眠気/白光帧。"""
    if not _is_bgr_image(image) or box is None or isinstance(box, (str, bytes, dict)):
        return False
    try:
        bx, by, bw, bh = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    except (TypeError, ValueError, IndexError):
        return False
    if bw <= 0 or bh <= 0:
        return False
    # 浅白卡面正常可达 0.766、真白光帧 0.987..1.000，白光护栏固定 0.90。
    if is_card_flashing(image, [bx, by, bw, bh], ratio=BRIGHT_HAND_FLASH_RATIO):
        return False

    vis_right = bx + bw
    for item in neighbor_boxes or ():
        other = item[0] if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], (list, tuple)) else item
        if other is None or isinstance(other, (str, bytes, dict)):
            continue
        try:
            ox, oy, ow, oh = (int(other[0]), int(other[1]), int(other[2]), int(other[3]))
        except (TypeError, ValueError, IndexError):
            continue
        if ow <= 0 or oh <= 0:
            continue
        # 仅右侧邻槽（ox >= bx + 50 且纵向重叠）裁切可见右缘，避免同槽双框自裁。
        if ox >= bx + BRIGHT_HAND_NEIGHBOR_MIN_DX and oy < by + bh and oy + oh > by:
            vis_right = min(vis_right, ox - 2)

    img_h, img_w = int(image.shape[0]), int(image.shape[1])
    x0 = max(0, bx + 6)
    x1 = min(img_w, vis_right - 4)
    bot = min(img_h, by + bh, BRIGHT_HAND_NAME_BOTTOM_CAP) if img_h >= BRIGHT_HAND_NAME_BOTTOM_CAP else min(img_h, by + bh)
    y0 = max(0, by, bot - 28)
    y1 = max(y0, bot - 4)
    if x1 - x0 < BRIGHT_HAND_MIN_WIDTH or y1 - y0 < BRIGHT_HAND_MIN_HEIGHT:
        return False

    roi = image[y0:y1, x0:x1, :3].astype(np.int16, copy=False)
    min_ch = roi.min(axis=2)
    max_ch = roi.max(axis=2)
    p75 = float(np.percentile(min_ch, 75))
    if p75 < BRIGHT_HAND_P75_MIN:
        return False
    w215 = float(np.mean((min_ch >= BRIGHT_HAND_WHITE_MIN_CH) & ((max_ch - min_ch) <= BRIGHT_HAND_WHITE_MAX_SAT)))
    if w215 < BRIGHT_HAND_WHITE_MIN_RATIO:
        return False
    dark_ink = int(np.sum(max_ch <= BRIGHT_HAND_DARK_INK_MAX_CH))
    return dark_ink >= BRIGHT_HAND_DARK_INK_MIN_PIXELS


def title_strip_roi(
    box,
    label_right: Optional[int] = None,
    *,
    frame_size: tuple[int, int] = (FRAME_WIDTH, FRAME_HEIGHT),
) -> Optional[list[int]]:
    """计算手牌可见卡名条 ROI，避开右侧邻牌遮挡与牌底建议光晕。"""
    if box is None or len(box) < 4:
        return None
    frame_w, frame_h = frame_size
    x, y, w, h = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    if w <= 0 or h <= 0:
        return None
    left = max(0, x)
    bottom = min(y + h, 1134, frame_h)
    top = max(0, bottom - 32)
    width = w
    if label_right is not None and int(label_right) - x - 2 < width:
        width = max(int(label_right) - x - 2, 40)
    width = min(width, frame_w - left)
    height = bottom - top
    if width < 12 or height < 10:
        return None
    return [left, top, width, height]


def title_inner_roi(roi) -> Optional[list[int]]:
    """裁取标题内区供 NCC 对比：32px 紧条微收 2/3px 保字形，宽条（h>36）按 0.3h 去顶边。"""
    if roi is None or len(roi) < 4:
        return None
    x, y, w, h = (int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3]))
    if h <= 36:
        dy_top = 2
        dy_bottom = 3
    else:
        dy_top = int(h * 0.3)
        dy_bottom = 4
    ix, iy = x + 4, y + dy_top
    iw, ih = w - 8, h - dy_top - dy_bottom
    if iw < 2 or ih < 2 or ix < 0 or iy < 0:
        return None
    return [ix, iy, iw, ih]


def _patch_ncc(old_crop: np.ndarray, new_crop: np.ndarray) -> float:
    old = old_crop.astype(np.float32).mean(axis=2)
    current = new_crop.astype(np.float32).mean(axis=2)
    left = old - old.mean()
    right = current - current.mean()
    norm = math.sqrt(float(np.sum(left * left)) * float(np.sum(right * right)))
    if norm == 0.0:
        return 1.0 if float(np.max(np.abs(old - current))) <= 8.0 else 0.0
    return max(-1.0, min(1.0, float(np.sum(left * right)) / norm))


def title_glyph_unchanged(
    before,
    after,
    roi,
    *,
    threshold: float = TITLE_NCC_THRESHOLD,
    use_inner: bool = True,
) -> bool:
    """用标题内区归一化互相关（NCC）判断两帧卡名字形未变，允许透明背景动画。"""
    if not (_is_bgr_image(before) and _is_bgr_image(after)):
        return False
    if before.shape != after.shape:
        return False
    target_roi = title_inner_roi(roi) if use_inner else roi
    old_crop = _crop_bgr(before, target_roi)
    new_crop = _crop_bgr(after, target_roi)
    if old_crop is None or new_crop is None:
        return False
    return _patch_ncc(old_crop, new_crop) >= threshold


def title_ncc_aligned(
    before_image,
    after_image,
    roi,
    *,
    shifts: tuple[int, ...] = (-1, 0, 1),
    use_inner: bool = True,
) -> Optional[float]:
    """对标题内区做微偏移对齐并返回最高 NCC，抑制 1px 抖动误拒。"""
    if not (_is_bgr_image(before_image) and _is_bgr_image(after_image)):
        return None
    if before_image.shape != after_image.shape or not shifts:
        return None
    shift_values = tuple(int(s) for s in shifts)
    if not shift_values:
        return None
    target_roi = title_inner_roi(roi) if use_inner else roi
    old_crop = _crop_bgr(before_image, target_roi)
    if old_crop is None:
        return None
    tx, ty, tw, th = (int(target_roi[0]), int(target_roi[1]), int(target_roi[2]), int(target_roi[3]))
    best: Optional[float] = None
    for dy in shift_values:
        for dx in shift_values:
            shifted = _crop_bgr(after_image, [tx + dx, ty + dy, tw, th])
            if shifted is None:
                continue
            score = _patch_ncc(old_crop, shifted)
            if best is None or score > best:
                best = score
    return best


def hand_titles_unchanged(
    before_image,
    after_image,
    rois,
    *,
    threshold: float = TITLE_NCC_THRESHOLD,
    use_inner: bool = True,
) -> bool:
    """确认整手所有卡名区域字形均未变化；任一有效 BGR 帧缺失、rois 为空或含 None/空项均返 False。"""
    if not (_is_bgr_image(before_image) and _is_bgr_image(after_image)):
        return False
    if before_image.shape != after_image.shape or rois is None:
        return False
    roi_list = list(rois)
    if not roi_list or any(not roi for roi in roi_list):
        return False
    return all(
        title_glyph_unchanged(before_image, after_image, roi, threshold=threshold, use_inner=use_inner)
        for roi in roi_list
    )


def enlarge_roi_crop(image, roi, *, scale: int = 3) -> Optional[tuple[np.ndarray, list[int]]]:
    """将小号描边数字 ROI 放大 scale 倍；优先 cv2.INTER_CUBIC，缺失 cv2 时用纯 numpy 兜底。"""
    if scale < 1:
        return None
    crop = _crop_bgr(image, roi)
    if crop is None:
        return None
    h, w = crop.shape[:2]
    target_w, target_h = w * scale, h * scale
    if _has_cv2_resize():
        interpolation = getattr(cv2, "INTER_CUBIC", getattr(cv2, "INTER_LINEAR", 1))
        tile = cv2.resize(crop, (target_w, target_h), interpolation=interpolation)
    else:
        tile = np.repeat(np.repeat(crop, scale, axis=0), scale, axis=1)
    return np.ascontiguousarray(tile), [0, 0, target_w, target_h]


def enlarged_number_ocr(image, roi, ocr_reader: Callable[[np.ndarray, list[int]], object], *, scale: int = 3):
    """对数字区域做 3× 放大裁剪并交给回调执行 OCR，无效图像安全返回 None。"""
    enlarged = enlarge_roi_crop(image, roi, scale=scale)
    if enlarged is None:
        return None
    tile, tile_roi = enlarged
    return ocr_reader(tile, tile_roi)


def battle_slot_crop(
    image,
    slot_x: int,
    box_y: int = 1165,
    size: int = 70,
    inset: int = 3,
) -> Optional[np.ndarray]:
    """裁取战斗饮料栏单个圆形槽的内部瓶身区域（默认 64×64 BGR）。"""
    inner = size - inset * 2
    if inner <= 0:
        return None
    return _crop_bgr(image, [int(slot_x) + inset, int(box_y) + inset, inner, inner])


def _exam_colors(rgb_pixels: np.ndarray) -> np.ndarray:
    """声乐(1/粉红)、舞蹈(2/蓝)、形象(3/橙黄)共用 RGB 色域分类。"""
    red, green, blue = rgb_pixels.reshape(-1, 3).astype(np.int32).T
    colors = np.zeros(red.size, dtype=np.int32)
    colors[(red > green + 90) & (red > blue + 50) & (blue > green + 30)] = 1
    colors[(blue > red + 100) & (blue > green + 55)] = 2
    colors[(red > blue + 100) & (green > blue + 60) & (red > green + 30)] = 3
    return colors


def _ring_colors(rgb_pixels: np.ndarray) -> np.ndarray:
    """白色动画扫过回合环时保留扇区淡色相，灰白间隔与指针保持 0。"""
    colors = _exam_colors(rgb_pixels)
    red, green, blue = rgb_pixels.astype(np.int32).T
    light = (colors == 0) & (rgb_pixels.max(axis=1) >= 225)
    colors[light & (red - green >= 18) & (red - blue >= 10) & (blue - green >= 4)] = 1
    colors[light & (blue - red >= 18) & (blue - green >= 10) & (green - red >= 4)] = 2
    colors[light & (red - blue >= 18) & (green - blue >= 10) & (red - green >= 3)] = 3
    return colors


def exam_attribute_color(image, roi=ATTRIBUTE_COLOR_ROI) -> Optional[str]:
    """按倍率栏底色辅助识别当前审查属性（Vo/Da/Vi）；混色或占比不足返回 None。"""
    crop = _crop_bgr(image, roi)
    if crop is None:
        return None
    rgb = crop[..., ::-1]
    colors = _exam_colors(rgb)
    counts = np.bincount(colors, minlength=4)[1:]
    best = int(counts.argmax())
    if counts[best] > colors.size * 0.40 and counts.sum() - counts[best] < colors.size * 0.05:
        return ("Vo", "Da", "Vi")[best]
    return None


def _resolve_ring_totals(
    remaining: int,
    allowed_totals: Optional[tuple[int, ...]] = None,
) -> list[int]:
    if allowed_totals is None:
        return list(range(remaining, RING_MAX_TOTAL_TURNS + 1))
    return sorted(
        {
            total
            for total in allowed_totals
            if type(total) is int and remaining <= total <= RING_MAX_TOTAL_TURNS
        }
    )


def _ring_schedule(
    colors: np.ndarray,
    remaining: int,
    attribute: str,
    allowed_totals: Optional[tuple[int, ...]] = None,
) -> Optional[dict]:
    attr_code = {"Vo": 1, "Da": 2, "Vi": 3}.get(attribute)
    if attr_code is None:
        return None
    totals = _resolve_ring_totals(remaining, allowed_totals)
    if not totals:
        return None
    matches = []
    angles_deg = np.arange(360)
    for total in totals:
        width = 360.0 / total
        starts = np.arange(total) * width
        sample_angles = np.rint(starts[:, None] + width * np.array([0.25, 0.4, 0.5, 0.6, 0.75])).astype(np.int32) % 360
        samples = colors[sample_angles]
        sectors = np.array([int(np.bincount(row, minlength=4).argmax()) for row in samples], dtype=np.int32)
        if np.any((samples == sectors[:, None]).sum(axis=1) < 3):
            continue
        if not np.all(sectors[:remaining] > 0) or np.any(sectors[remaining:] > 0):
            continue
        sequence = sectors[:remaining][::-1].tolist()
        if sequence[0] != attr_code:
            continue
        sector_at = np.floor(angles_deg / width).astype(np.int32).clip(0, total - 1)
        predicted = sectors[sector_at].copy()
        distance = np.minimum(angles_deg % width, width - angles_deg % width)
        predicted[distance < 4] = 0
        mismatch = int(np.count_nonzero(predicted != colors))
        matches.append((mismatch, total, sequence))
    matches.sort()
    if not matches or matches[0][0] > 30 or (len(matches) > 1 and matches[1][0] - matches[0][0] < 2):
        return None
    _, total, sequence = matches[0]
    return {"turn": total - remaining + 1, "limit": total, "remaining_types": sequence}


def exam_turn_ring(
    image,
    remaining: int,
    attribute: Optional[str] = None,
    *,
    allow_color_attribute: bool = False,
    allowed_totals: Optional[tuple[int, ...]] = None,
) -> Optional[dict]:
    """从 12 点顺时针采样 720×1280 试镜回合色环，解算当前回合、总上限与剩余属性日程。"""
    if not _is_bgr_image(image) or image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH):
        return None
    if type(remaining) is not int or remaining < 1 or remaining > RING_MAX_TOTAL_TURNS:
        return None
    if not _resolve_ring_totals(remaining, allowed_totals):
        return None
    resolved_attr = attribute
    if resolved_attr is None and allow_color_attribute:
        resolved_attr = exam_attribute_color(image)
    if resolved_attr not in ("Vo", "Da", "Vi"):
        return None

    rgb = image[..., ::-1]
    angles = np.radians(np.arange(360))
    cx, cy = RING_CENTER

    def sample(radius: int) -> np.ndarray:
        xs = np.rint(cx + radius * np.sin(angles)).astype(np.int32)
        ys = np.rint(cy - radius * np.cos(angles)).astype(np.int32)
        return rgb[ys, xs, :3]

    ring = _ring_schedule(_exam_colors(sample(RING_OUTER_RADIUS)), remaining, resolved_attr, allowed_totals=allowed_totals)
    if ring is not None:
        return ring
    r1, r2 = RING_INNER_RADII
    inner = _ring_schedule(_ring_colors(sample(r1)), remaining, resolved_attr, allowed_totals=allowed_totals)
    if inner is not None and inner == _ring_schedule(
        _ring_colors(sample(r2)), remaining, resolved_attr, allowed_totals=allowed_totals
    ):
        return inner
    return None


def _has_numpy_array_ops() -> bool:
    return (
        getattr(np, "ndarray", None) is not None
        and getattr(np, "int16", None) is not None
        and callable(getattr(np, "diff", None))
        and callable(getattr(np, "abs", None))
    )


def _is_finite_real(value) -> bool:
    return isinstance(value, numbers.Real) and not isinstance(value, bool) and math.isfinite(float(value))


def _box_iou_xywh(first: list[int], second: list[int]) -> float:
    ax1, ay1, aw, ah = first
    bx1, by1, bw, bh = second
    if aw <= 0 or ah <= 0 or bw <= 0 or bh <= 0:
        return 0.0
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax1 + aw, bx1 + bw), min(ay1 + ah, by1 + bh)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = float((ix2 - ix1) * (iy2 - iy1))
    union = float(aw * ah + bw * bh) - inter
    return inter / union if union > 0.0 else 0.0


def _edge_line_ratio(
    pixels: np.ndarray,
    *,
    vertical: bool,
    pos: int,
    span_start: int,
    span_end: int,
    edge_threshold: float,
) -> float:
    if span_end <= span_start or pos < 1:
        return 0.0
    if vertical:
        if pos >= pixels.shape[1]:
            return 0.0
        delta = np.abs(pixels[span_start:span_end, pos] - pixels[span_start:span_end, pos - 1]).max(axis=1)
    else:
        if pos >= pixels.shape[0]:
            return 0.0
        delta = np.abs(pixels[pos, span_start:span_end] - pixels[pos - 1, span_start:span_end]).max(axis=1)
    return float((delta >= edge_threshold).mean()) if delta.size else 0.0


def _square_outline_at(
    pixels: np.ndarray,
    cx: float,
    cy: float,
    *,
    box_size: int,
    outward: int,
    inward: int,
    edge_threshold: float,
    min_edge_ratio: float,
) -> Optional[list[int]]:
    height, width = pixels.shape[:2]
    exp_left = int(round(cx - box_size / 2.0))
    exp_right = exp_left + box_size
    exp_top = int(round(cy - box_size / 2.0))
    exp_bottom = exp_top + box_size
    inset = max(2, int(round(box_size * 0.18)))
    sy0, sy1 = exp_top + inset, exp_bottom - inset
    sx0, sx1 = exp_left + inset, exp_right - inset
    if sy0 < 0 or sy1 > height or sy1 <= sy0 or sx0 < 0 or sx1 > width or sx1 <= sx0:
        return None

    def scan_edges(vertical: bool, low: int, high: int) -> list[tuple[int, float]]:
        limit = width - 1 if vertical else height - 1
        lo = max(1, low)
        hi = min(limit, high)
        if hi < lo:
            return []
        if vertical:
            strip = pixels[sy0:sy1, lo - 1 : hi + 1]
            scores = (np.abs(np.diff(strip, axis=1)).max(axis=2) >= edge_threshold).mean(axis=0)
        else:
            strip = pixels[lo - 1 : hi + 1, sx0:sx1]
            scores = (np.abs(np.diff(strip, axis=0)).max(axis=2) >= edge_threshold).mean(axis=1)
        return [(lo + idx, float(score)) for idx, score in enumerate(scores) if float(score) >= min_edge_ratio]

    min_side = max(8, int(round(box_size * 0.80)))
    max_side = int(round(box_size * 1.08))
    max_center_drift = max(6.0, box_size * 0.12)

    def best_pair(
        first: list[tuple[int, float]],
        second: list[tuple[int, float]],
        expected_center: float,
    ) -> Optional[tuple[int, int]]:
        best = None
        best_rank = None
        for a, sa in first:
            for b, sb in second:
                span = b - a
                if not (min_side <= span <= max_side):
                    continue
                drift = abs((a + b) * 0.5 - expected_center)
                if drift > max_center_drift:
                    continue
                rank = (sa + sb) - 0.005 * abs(span - box_size) - 0.002 * drift
                if best_rank is None or rank > best_rank:
                    best_rank = rank
                    best = (a, b)
        return best

    left_edges = scan_edges(True, exp_left - outward, exp_left + inward)
    right_edges = scan_edges(True, exp_right - inward, exp_right + outward)
    top_edges = scan_edges(False, exp_top - outward, exp_top + inward)
    bottom_edges = scan_edges(False, exp_bottom - inward, exp_bottom + outward)
    horizontal = best_pair(left_edges, right_edges, cx)
    vertical = best_pair(top_edges, bottom_edges, cy)
    if horizontal is None or vertical is None:
        return None

    left, right = horizontal
    top, bottom = vertical
    bw, bh = right - left, bottom - top
    if abs(bw - bh) > max(4, min(10, int(round(box_size * 0.08)))):
        return None

    # 二次核验四条边在实测方框中段均达标，避免孤立线段误拼成框。
    v_inset = max(2, int(round(bh * 0.16)))
    h_inset = max(2, int(round(bw * 0.16)))
    if (
        _edge_line_ratio(
            pixels, vertical=True, pos=left, span_start=top + v_inset, span_end=bottom - v_inset,
            edge_threshold=edge_threshold,
        ) < min_edge_ratio
        or _edge_line_ratio(
            pixels, vertical=True, pos=right, span_start=top + v_inset, span_end=bottom - v_inset,
            edge_threshold=edge_threshold,
        ) < min_edge_ratio
        or _edge_line_ratio(
            pixels, vertical=False, pos=top, span_start=left + h_inset, span_end=right - h_inset,
            edge_threshold=edge_threshold,
        ) < min_edge_ratio
        or _edge_line_ratio(
            pixels, vertical=False, pos=bottom, span_start=left + h_inset, span_end=right - h_inset,
            edge_threshold=edge_threshold,
        ) < min_edge_ratio
    ):
        return None
    return [int(left), int(top), int(bw), int(bh)]


def square_outline_boxes(
    image,
    anchors,
    *,
    col_xs: tuple[int, ...] = SQUARE_GRID_COL_XS,
    box_size: int = SQUARE_GRID_BOX_SIZE,
    edge_threshold: float = SQUARE_GRID_EDGE_THRESHOLD,
    min_edge_ratio: float = SQUARE_GRID_MIN_EDGE_RATIO,
) -> list[list[int]]:
    """4 列方形卡格页纯 numpy 四边梯度补框：仅候选格四条物理直边均达标时补出漏检卡框，绝不造空槽。"""
    if not _has_numpy_array_ops() or not _is_bgr_image(image) or anchors is None or col_xs is None:
        return []
    if not _is_finite_real(box_size) or int(round(float(box_size))) < 12:
        return []
    if not _is_finite_real(edge_threshold) or float(edge_threshold) <= 0.0:
        return []
    if not _is_finite_real(min_edge_ratio) or not (0.0 < float(min_edge_ratio) <= 1.0):
        return []

    size = int(round(float(box_size)))
    threshold = float(edge_threshold)
    min_ratio = float(min_edge_ratio)
    try:
        cols = sorted({int(round(float(x))) for x in col_xs if _is_finite_real(x)})
    except TypeError:
        return []
    if not cols:
        return []

    anchor_boxes: list[list[int]] = []
    anchor_rows: list[float] = []
    try:
        anchor_items = list(anchors)
    except TypeError:
        return []
    for item in anchor_items:
        if _is_finite_real(item):
            cy = float(item)
            if 0.0 <= cy < float(image.shape[0]):
                anchor_rows.append(cy)
            continue
        if isinstance(item, (str, bytes, dict)):
            continue
        try:
            seq = list(item)
        except TypeError:
            continue
        if len(seq) >= 4 and all(_is_finite_real(v) for v in seq[:4]):
            ax, ay, aw, ah = (int(round(float(v))) for v in seq[:4])
            if aw > 0 and ah > 0:
                anchor_boxes.append([ax, ay, aw, ah])
                cy = ay + ah * 0.5
                if 0.0 <= cy < float(image.shape[0]):
                    anchor_rows.append(cy)

    if not anchor_rows:
        return []

    try:
        pixels = image[:, :, :3].astype(np.int16)
    except Exception:
        return []

    row_tol = max(8.0, size * 0.25)
    row_clusters: list[list[float]] = []
    for cy in sorted(anchor_rows):
        matched = next((c for c in row_clusters if abs(c[len(c) // 2] - cy) <= row_tol), None)
        if matched is None:
            row_clusters.append([cy])
        else:
            matched.append(cy)

    def _median(vals: list[float]) -> float:
        mid = len(vals) // 2
        return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) * 0.5

    row_cys = [_median(cluster) for cluster in row_clusters]

    if len(cols) >= 2:
        min_pitch = min(b - a for a, b in zip(cols, cols[1:]))
        gap = min_pitch - size
        outward = min(8, max(1, int(gap // 2) - 1)) if gap > 2 else min(2, max(0, int(gap // 2)))
        col_tol = min(size * 0.45, min_pitch * 0.45)
    else:
        outward = min(8, max(2, int(round(size * 0.06))))
        col_tol = size * 0.45
    inward = min(max(4, min(16, int(round(size * 0.12)))), max(2, size // 5))

    def _overlaps_existing(cand: list[int], existing: list[list[int]]) -> bool:
        ccx = cand[0] + cand[2] * 0.5
        ccy = cand[1] + cand[3] * 0.5
        for other in existing:
            if _box_iou_xywh(cand, other) >= 0.30:
                return True
            ocx = other[0] + other[2] * 0.5
            ocy = other[1] + other[3] * 0.5
            if abs(ccx - ocx) <= col_tol and abs(ccy - ocy) <= row_tol:
                return True
        return False

    recovered_tagged: list[tuple[int, list[int]]] = []
    recovered: list[list[int]] = []
    for row_idx, cy in enumerate(row_cys):
        for cx in cols:
            if any(
                abs((ab[0] + ab[2] * 0.5) - cx) <= col_tol and abs((ab[1] + ab[3] * 0.5) - cy) <= row_tol
                for ab in anchor_boxes
            ):
                continue
            box = _square_outline_at(
                pixels,
                float(cx),
                cy,
                box_size=size,
                outward=outward,
                inward=inward,
                edge_threshold=threshold,
                min_edge_ratio=min_ratio,
            )
            if box is None:
                continue
            if _overlaps_existing(box, anchor_boxes) or _overlaps_existing(box, recovered):
                continue
            recovered.append(box)
            recovered_tagged.append((row_idx, box))

    recovered_tagged.sort(key=lambda item: (item[0], item[1][0], item[1][1]))
    return [box for _, box in recovered_tagged]


def parse_hold_selection_count(text: str) -> Optional[tuple[int, int]]:
    """解析保留页提交按钮上的 n/m 计数（支持半角/全角数字与斜杠，要求 0<=n<=m 且 1<=m<=4）。"""
    if not isinstance(text, str):
        return None
    cleaned = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    normalized = cleaned.translate(_HOLD_COUNT_TRANS).strip()
    if not normalized:
        return None
    matches = list(_HOLD_COUNT_RE.finditer(normalized))
    if len(matches) != 1:
        return None
    match = matches[0]
    before = normalized[: match.start()].rstrip()
    after = normalized[match.end() :].lstrip()
    if before.endswith("/") or after.startswith("/"):
        return None
    sel_str, req_str = match.group(1), match.group(2)
    if len(sel_str) != 1 or len(req_str) != 1:
        return None
    selected, required = int(sel_str), int(req_str)
    if 0 <= selected <= required and 1 <= required <= 4:
        return selected, required
    return None


def is_hold_count_satisfied(first_text: str, second_text: str, *, required: int = 2) -> bool:
    """双帧确认保留数量已达标且两帧一致，防止动画过渡帧少选误提交。"""
    if type(required) is not int or not (1 <= required <= 4):
        return False
    first = parse_hold_selection_count(first_text)
    if first is None or first != (required, required):
        return False
    second = parse_hold_selection_count(second_text)
    return second == first
