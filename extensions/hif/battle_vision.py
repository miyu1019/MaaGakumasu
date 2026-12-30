"""HIF 本战纯视觉辅助（纯 Python + numpy + cv2，严格零 maa 导入）。"""
from __future__ import annotations

import re
import math
import zlib
import base64
import hashlib
import itertools
import numbers
import unicodedata
from typing import Callable, Optional

import cv2
import numpy as np

from extensions.hif.ui_vision import coerce_box4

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
HAND_CARD_HEIGHT = 250
# 720×1280 基准手牌规范中心格点（L4 内槽 277/442 与 L5 内槽 236/360/483 正交差 41px）
HAND_SLOT_LATTICES: dict[int, tuple[float, ...]] = {
    1: (360.0,),
    2: (252.0, 468.0),
    3: (143.0, 360.0, 577.0),
    4: (113.0, 277.0, 442.0, 606.0),
    5: (113.0, 236.0, 360.0, 483.0, 606.0),
}
HAND_LATTICE_MAX_SLOT_ERR = 15.0
HAND_LATTICE_AMBIGUITY_MARGIN = 4.0
HAND_DEDUP_MAX_DX = 40.0
HAND_DEDUP_MAX_DY = 60.0
HAND_DEDUP_MIN_IOU = 0.45
HAND_DEDUP_MIN_OVERLAP_RATIO = 0.50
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
BRIGHT_HAND_CRISP_INK_MAX_CH = 105
BRIGHT_HAND_CRISP_INK_MIN_PIXELS = 12
BRIGHT_HAND_DARK_INK_MIN_PIXELS = 30
BRIGHT_HAND_MARGIN_WHITE_MIN_CH = 210
BRIGHT_HAND_MARGIN_WHITE_MAX_SAT = 30
BRIGHT_HAND_MARGIN_WHITE_MIN_RATIO = 0.55
HAND_BAND_FLASH_RATIO = 0.92
HAND_BAND_FLASH_MAX_SAT = 25
BLUE_PLUS_MIN_PIXELS = 18
TITLE_NCC_THRESHOLD = 0.99

UNCLIPPED_CARD_MIN_WIDTH = 175
PLUS_BADGE_MIN_PIXELS = 35
PLUS_BADGE_MAX_G = 130
PLUS_BADGE_FLASH_RATIO = 0.80
PLUS_BADGE_NAMEPLATE_P75_MIN = 210.0
PLUS_BADGE_PALE_CORAL_MIN_PIXELS = 20

# 720x1280 基准：同回合再动「もう一枚使用できます」青蓝横幅 ROI (x, y, w, h)
EXTRA_PLAY_BANNER_ROI = (120, 702, 420, 46)
EXTRA_PLAY_BANNER_MIN_RATIO = 0.25
EXTRA_PLAY_BANNER_THIRD_MIN_RATIO = 0.20
EXTRA_PLAY_BANNER_WHITE_TEXT_MIN_PX = 80

# 720x1280 基准：顶部总分白字稳态与跳分扩散 ROI (x, y, w, h)
TOP_SCORE_ROI = (224, 126, 266, 36)
TOP_SCORE_WHITE_MIN_CH = 210
TOP_SCORE_WHITE_MAX_SAT = 35
TOP_SCORE_WHITE_MIN_PX = 120
TOP_SCORE_WHITE_MAX_RATIO = 0.72
TOP_SCORE_DARK_OUTLINE_MAX_LUMA = 125.0
TOP_SCORE_DARK_OUTLINE_MIN_RATIO = 0.12
TOP_SCORE_DARK_OUTLINE_BOTH_MIN_RATIO = 0.08
TOP_SCORE_JUMP_IOU_MAX = 0.85
TOP_SCORE_JUMP_MAD_MIN = 15.0
_TOP_SCORE_BORDER_KERNEL = np.ones((5, 5), dtype=np.uint8)

# 720x1280 基准：4 张叠牌短名条纯白留白判据（用于决定是否补跑轻量 OCR 判强化态）
CLIPPED_SHORT_NAME_MIN_VIS_WIDTH = 145
CLIPPED_SHORT_NAME_MIN_RIGHT_BLANK = 12
CLIPPED_SHORT_NAME_MIN_INK_COLS = 8
CLIPPED_SHORT_NAME_WHITE_RATIO_MIN = 0.85

# 720x1280 基准：选卡等待期手牌顶分/效果数值刷新判据
HAND_CARD_TOP_REFRESH_MAD = 8.0
HAND_CARD_TOP_SETTLED_MAD = 4.5

CUSTOM_BADGE_WASHOUT_INK_MAX_CH = 120
CUSTOM_BADGE_WASHOUT_INK_MIN_PX = 20
CUSTOM_BADGE_WASHOUT_P25_MIN = 205.0
CUSTOM_BADGE_WASHOUT_P75_SAT_MAX = 40.0
CUSTOM_BADGE_RING_MIN_RATIO = 0.70
CUSTOM_BADGE_OCTANT_MIN_RATIO = 0.45
CUSTOM_BADGE_OUTER_MAX_RATIO = 0.55
CUSTOM_BADGE_DIGIT_NCC_MIN = 0.65
CUSTOM_BADGE_DIGIT_NCC_MARGIN = 0.12

# 三类卡面几何规格（720×1280 基准）：hand 188×250、grid 132×132、detail_thumb 143×143。
_CUSTOM_BADGE_SPECS: dict[str, dict[str, float]] = {
    "hand": {
        "cx_norm": 0.505, "cy_norm": 0.724, "half": 26, "max_drift": 8.5,
        "r_in": 8.5, "r_ring_lo": 8.5, "r_ring_hi": 14.5, "r_out_lo": 17.5, "r_out_hi": 20.5,
        "min_em": 200, "min_dig": 25, "max_dig": 170, "digit_crop_half": 9,
    },
    "grid": {
        "cx_norm": 0.515, "cy_norm": 0.708, "half": 20, "max_drift": 7.5,
        "r_in": 6.8, "r_ring_lo": 6.8, "r_ring_hi": 12.0, "r_out_lo": 14.5, "r_out_hi": 17.5,
        "min_em": 130, "min_dig": 16, "max_dig": 120, "digit_crop_half": 7,
    },
    "detail_thumb": {
        "cx_norm": 0.510, "cy_norm": 0.787, "half": 20, "max_drift": 7.5,
        "r_in": 7.0, "r_ring_lo": 7.0, "r_ring_hi": 12.5, "r_out_lo": 15.0, "r_out_hi": 18.0,
        "min_em": 140, "min_dig": 18, "max_dig": 130, "digit_crop_half": 7,
    },
}

# 720×1280 翠绿定制圆标 18×18 二值字模（未收录数字降级返回 None）。
CUSTOM_BADGE_DIGIT_GLYPHS: dict[int, tuple[str, ...]] = {
    1: (
        "..................",
        "..................",
        ".........###......",
        ".......#####......",
        "......######......",
        "......######......",
        "......######......",
        "........####......",
        "........####......",
        "........####......",
        "........####......",
        "........####......",
        "........####......",
        "........####......",
        "........####......",
        "....##########....",
        "....##########....",
        "......#######.....",
    ),
    2: (
        "..................",
        "........####......",
        "......#######.....",
        ".....#########....",
        "....###########...",
        "....####...####...",
        "....###.....###...",
        "............###...",
        "...........####...",
        "..........#####...",
        ".........#####....",
        ".........####.....",
        "........####......",
        ".......####.......",
        "......#####.......",
        ".....#########....",
        ".....#########....",
        "......#######.....",
    ),
}

_CUSTOM_DIGIT_NORM_TEMPLATES: dict[int, np.ndarray] = {}
for _digit_val, _digit_rows in CUSTOM_BADGE_DIGIT_GLYPHS.items():
    _mat = np.array([[1.0 if ch == "#" else 0.0 for ch in row] for row in _digit_rows], dtype=np.float32)
    _mat -= _mat.mean()
    _norm = float(np.sqrt(np.sum(_mat * _mat)))
    _CUSTOM_DIGIT_NORM_TEMPLATES[_digit_val] = _mat / _norm if _norm > 0.0 else _mat

_BADGE_COORD_GRIDS: dict[int, tuple[np.ndarray, np.ndarray]] = {
    half * 2: np.mgrid[0 : half * 2, 0 : half * 2].astype(np.float32)
    for half in {int(spec["half"]) for spec in _CUSTOM_BADGE_SPECS.values()}
}

# 720×1280 手牌左缘 [+1] 再行动菱形 22×22 灰度模板（zlib+base64）。
EXTRA_PLAY_DIAMOND_SLOT_CYS: tuple[int, ...] = (193, 154, 115, 76)
EXTRA_PLAY_DIAMOND_THRESHOLD = 0.80
EXTRA_PLAY_DIAMOND_BLUE_MIN_PX = 100
EXTRA_PLAY_DIAMOND_INNER_STROKE_MIN_PX = 12
_EXTRA_PLAY_DIAMOND_TPL_B64 = (
    "eNodje1vEkEQxv94U25nZmcPqp/9pk1EK1q8ajUCNsYg2CYllmIrB2pigwrc3sve7d0ZF2c+zDOZ3/PMaPjp4hmiImIguOM/"
    "mFxeza5Ho1/WJJHWUaSjrY6MNVdfPp9P8soaYzKT5ybPisLa29n0vJObn4ubeThfLEJXi8LOzm6CZpIFoildKqFPLBPz/sml"
    "wjgJhCKPQYEUvtiYHnVIJGmAHjYBQTUkcpQNlBT7Onnlowfsc/eiA7BN+4ppT8dHXuu5lI3eavW4iZukz+6NTk4Ejo+d7emf"
    "Q7FjSQqM0heKxifkI67abs164CuK0u7w92az+oZq1ZFym/XZc8f4GPzhW5QE687O2iPFuE26Up6+Rn431ev77HKBEHUckNc6"
    "QGxfzWfB3jod0D6wjruqAXcJWgQC1TruMSvU6RETNlACSGDeZqcKgeL0JZPvokBKr+npfMD3pEhKE4bLcLlcLJfh9x9F8YYP"
    "2yqzdWl3bauiKktbfHg0njzMq7oq/9q6qmsnqjr/ejb8OC3KwhHVf9qNsr4dH/wDscRpbQ=="
)
EXTRA_PLAY_DIAMOND_TEMPLATE = np.frombuffer(
    zlib.decompress(base64.b64decode(_EXTRA_PLAY_DIAMOND_TPL_B64)),
    dtype=np.uint8,
).reshape(22, 22).copy()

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
    parsed = coerce_box4(roi, require_positive=True)
    if not _is_bgr_image(image) or parsed is None:
        return None
    x, y, w, h = parsed
    if x < 0 or y < 0:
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
    norm_roi = coerce_box4(edge_roi, require_positive=True)
    if norm_roi is None:
        return False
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
        return False
    for left, top, right, bottom in edges:
        strip = white_mask[top:bottom, left:right]
        if strip.size == 0 or float(strip.mean()) < EXTRA_TURN_INNER_WHITE_MIN_RATIO:
            return False
    return True


def extra_turn_badge_state(image, roi=EXTRA_TURN_ROI) -> Optional[str]:
    """双阈值三态判断额外回合 +N 徽标，叠加胶囊四内边白带门禁抗舞台白蓝强光误触发。"""
    parsed_roi = EXTRA_TURN_ROI if roi is None else coerce_box4(roi, require_positive=True)
    if parsed_roi is None:
        return None
    use_default = parsed_roi == EXTRA_TURN_ROI
    if use_default and not _is_reference_frame(image):
        return None
    sample_roi = EXTRA_TURN_PIXEL_ROI if use_default else parsed_roi
    crop = _crop_bgr(image, sample_roi)
    if crop is None:
        return None
    patch = crop.astype(np.int16)
    min_ch = patch.min(axis=2)
    max_ch = patch.max(axis=2)
    white_count = int((min_ch > 235).sum())
    dim_neutral_white_count = int(((min_ch > 165) & ((max_ch - min_ch) <= 25)).sum())
    # 无中性白/淡灰胶囊底即明确无 +N 徽标，免疫纯蓝舞台光；0.70x..0.92x 压暗白底仍走护栏判 None。
    if dim_neutral_white_count <= EXTRA_TURN_ABSENT_WHITE_MAX:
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
    target_roi = EXTRA_TURN_ROI if roi is None else coerce_box4(roi, require_positive=True)
    if target_roi is None:
        return None
    crop = _crop_bgr(image, target_roi)
    if crop is None:
        return None
    rx, ry, rw, rh = target_roi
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
    parsed = coerce_box4(box, require_positive=False)
    x, y, w, h = parsed if parsed is not None else (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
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


def _panel_above_is_clear(image: np.ndarray, y_abs: int) -> bool:
    """校验候选顶边 y_abs 上方非白底：同时拦截紧邻白带(y-20..y-5)与跨文字白内区(y-55..y-5)。"""
    near = image[max(0, y_abs - 20) : max(1, y_abs - 5), 150:570, :3]
    if near.size and float((near.min(axis=2) > 220).mean()) > 0.60:
        return False
    far = image[max(0, y_abs - 55) : max(1, y_abs - 5), 150:570, :3].astype(np.int16)
    if far.size:
        fmin = far.min(axis=2)
        fmax = far.max(axis=2)
        if float(((fmin > 215) & ((fmax - fmin) < 25)).mean()) > 0.55:
            return False
    return True


def panel_title_roi(image) -> Optional[list[int]]:
    """定位选中卡详情白框的顶灰边与白底标题区，返回 [x, y, w, h]（拒绝白板内分割线及半透明内区误锁）。"""
    if not _is_reference_frame(image):
        return None
    # 5 列中轴预筛顶灰边(y)与白底(y+8)，快速跳过非详情帧。
    w5 = image[258:788, 160:521:90, :3].astype(np.int16)
    w5_min = w5.min(axis=2)
    w5_max = w5.max(axis=2)
    w_rows = np.flatnonzero(((w5_min > 222) & ((w5_max - w5_min) < 22)).sum(axis=1) >= 3)
    if not len(w_rows):
        return None
    g5 = image[250 + w_rows, 160:521:90, :3].astype(np.int16)
    g_min = g5.min(axis=2)
    g_max = g5.max(axis=2)
    cand_rows = w_rows[(((g_max - g_min) < 24) & (g_min > 165) & (g_max < 238)).sum(axis=1) >= 3]
    if not len(cand_rows):
        return None
    full_w = image[258 + cand_rows, 128:552, :3].astype(np.int16)
    fw_min = full_w.min(axis=2)
    fw_max = full_w.max(axis=2)
    w_full_ok = ((fw_min > 222) & ((fw_max - fw_min) < 22)).mean(axis=1) > 0.75
    cand_rows = cand_rows[w_full_ok]
    if not len(cand_rows):
        return None
    full_g = image[250 + cand_rows, 128:552, :3].astype(np.int16)
    fg_min = full_g.min(axis=2)
    fg_max = full_g.max(axis=2)
    g_full_ok = (((fg_max - fg_min) < 24) & (fg_min > 165) & (fg_max < 238)).mean(axis=1) > 0.68
    cand_rows = cand_rows[g_full_ok]
    if not len(cand_rows):
        return None

    # 顶边上方非白底（拦截内分割线与半透明内区文本下沿），且白底相对顶灰边具备 >=24 亮度跃升。
    valid_rows: list[int] = []
    for r in cand_rows:
        y_abs = 250 + int(r)
        if not _panel_above_is_clear(image, y_abs):
            continue
        top_luma = float(image[y_abs, 128:552, :3].mean())
        w8_luma = float(image[y_abs + 8, 128:552, :3].mean())
        if (w8_luma - top_luma) >= 24.0:
            valid_rows.append(int(r))
    if not valid_rows:
        return None

    r_lo = valid_rows[0]
    r_hi = valid_rows[-1]
    patch = image[250 + r_lo : 250 + r_hi + 81, 82:640, :3].astype(np.int16)
    ch_max = patch.max(axis=2)
    ch_min = patch.min(axis=2)
    gray = (ch_max - ch_min < 24) & (ch_min > 165) & (ch_max < 238)
    white = (ch_min > 222) & ((ch_max - ch_min) < 22)
    n_cand = r_hi - r_lo + 1
    row_ok = np.zeros(n_cand, dtype=bool)
    for idx_r in range(n_cand):
        y_abs = 250 + r_lo + idx_r
        if _panel_above_is_clear(image, y_abs):
            top_luma = float(image[y_abs, 128:552, :3].mean())
            w8_luma = float(image[y_abs + 8, 128:552, :3].mean())
            row_ok[idx_r] = (w8_luma - top_luma) >= 24.0

    best_hit: Optional[tuple[float, int, int]] = None
    for dx in (0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5, -6, 6, -7, 7, -8, 8):
        start = 8 + dx
        g = gray[:, start : start + 542]
        v = white[:, start : start + 542]
        # 实机左右灰边为 3~4px 宽（rel 1..4 / 535..538），兼顾内 3px 与 5px 均值抗舞台彩色渗光。
        left3 = np.r_[0.0, np.cumsum(g[:, 1:4].mean(axis=1))]
        right3 = np.r_[0.0, np.cumsum(g[:, 535:538].mean(axis=1))]
        left5 = np.r_[0.0, np.cumsum(g[:, :5].mean(axis=1))]
        right5 = np.r_[0.0, np.cumsum(g[:, 534:539].mean(axis=1))]
        l3_mean = (left3[80 : n_cand + 80] - left3[18 : n_cand + 18]) / 62.0
        r3_mean = (right3[80 : n_cand + 80] - right3[18 : n_cand + 18]) / 62.0
        l5_mean = (left5[80 : n_cand + 80] - left5[18 : n_cand + 18]) / 62.0
        r5_mean = (right5[80 : n_cand + 80] - right5[18 : n_cand + 18]) / 62.0
        left_ok = (l3_mean > 0.55) | (l5_mean > 0.50)
        right_ok = (r3_mean > 0.55) | (r5_mean > 0.50)
        hits = np.flatnonzero(
            row_ok
            & (g[:n_cand, 30:510].mean(axis=1) > 0.72)
            & (v[8 : n_cand + 8, 30:470].mean(axis=1) > 0.80)
            & left_ok
            & right_ok
        )
        if len(hits):
            row_idx = int(hits[0])
            # 选左右灰边对齐度最高的 dx，避免放宽 0.50 后在真偏移前 1px 提前截胡。
            align_score = float(l3_mean[row_idx] + r3_mean[row_idx] + l5_mean[row_idx] + r5_mean[row_idx])
            if best_hit is None or align_score > best_hit[0] + 1e-6:
                best_hit = (align_score, dx, row_idx)
            if l3_mean[row_idx] >= 0.95 and r3_mean[row_idx] >= 0.95 and l5_mean[row_idx] >= 0.78 and r5_mean[row_idx] >= 0.78:
                break
    if best_hit is not None:
        _, best_dx, best_row = best_hit
        return [120 + best_dx, 250 + r_lo + best_row + 8, 480, 48]
    return None


def is_detail_panel_false_card(image, box: list[int]) -> bool:
    """判断卡框是否为详情白板左半被误检为飞牌（结合详情顶框与 x≈90、y+h≈820）。"""
    parsed = coerce_box4(box, require_positive=True)
    if not _is_reference_frame(image) or parsed is None:
        return False
    x, y, w, h = parsed
    if not (100 <= w <= 280 and 150 <= h <= 450 and abs(x - 90) <= 14 and abs(y + h - 820) <= 16):
        return False
    title = panel_title_roi(image)
    return bool(title is not None and abs(x + 30 - title[0]) <= 10 and abs(y + 8 - title[1]) <= 10)


def is_bright_orange_mask(patch_bgr: np.ndarray) -> np.ndarray:
    """统一高亮橙色胶囊/按钮像素掩码（拒纯黄/淡金/暗橙禁用态）。"""
    if not _is_bgr_image(patch_bgr):
        return np.zeros((0, 0), dtype=bool)
    p = patch_bgr[:, :, :3].astype(np.int16, copy=False)
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    return (r >= 220) & (g >= 90) & (g <= 195) & (b <= 110) & ((r - b) >= 120)


def detect_select_badge_orange(image, box: list[int]) -> bool:
    """纯 numpy 检测卡位下方橙色 SELECT 徽标：高亮橙胶囊(>0.12) + 囊内白色字迹(>=40px) + 抬卡位约束。"""
    parsed = coerce_box4(box, require_positive=True)
    if not _is_reference_frame(image) or parsed is None:
        return False
    x, y, w, h = parsed
    if (y + h) > 1125:
        return False
    height, width = image.shape[:2]
    cx = int(x + w / 2)
    x0, x1 = max(0, cx - 48), min(width, cx + 48)
    y0, y1 = max(0, 1110), min(height, 1155)
    if x1 <= x0 or y1 <= y0:
        return False
    badge = image[y0:y1, x0:x1, :3]
    orange = is_bright_orange_mask(badge)
    if not orange.size or float(orange.mean()) <= 0.12:
        return False
    org_cols = np.flatnonzero(orange.any(axis=0))
    org_rows = np.flatnonzero(orange.any(axis=1))
    if org_cols.size < 16 or org_rows.size < 8:
        return False
    pill = badge[int(org_rows[0]) : int(org_rows[-1]) + 1, int(org_cols[0]) : int(org_cols[-1]) + 1, :3].astype(np.int16)
    pmin = pill.min(axis=2)
    pmax = pill.max(axis=2)
    white_ink = int(((pmin >= 220) & ((pmax - pmin) <= 25)).sum())
    return white_ink >= 40


def same_title_panel(first, second, roi=None) -> bool:
    """纯 numpy 比对两帧详情白框标题区：±2px 平移容错 + 必须含暗墨 + 改墨 <=12px 且离群率 <0.06。"""
    if not (_is_bgr_image(first) and _is_bgr_image(second)):
        return False
    if roi is None:
        p = panel_title_roi(first)
        q = panel_title_roi(second)
        if p is None or q is None or max(abs(a - b) for a, b in zip(p, q)) > 8:
            return False
    else:
        parsed_roi = coerce_box4(roi, require_positive=True)
        if parsed_roi is None:
            return False
        p = list(parsed_roi)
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
            ink_count = int(ink.sum())
            if ink_count == 0:
                continue
            changed_ink = int((delta.max(axis=2)[ink] > 24).sum())
            if float(delta.mean()) < 1.5 and changed_ink <= 12 and (float(changed_ink) / float(ink_count)) < 0.06:
                return True
    return False


def is_raised_hand_box(image, box: list[int], baseline_y: int) -> bool:
    """判断手牌框相对基线是否抬起：常规 >=18px；同时命中橙色 SELECT 徽标与详情白框时放宽至 >=8px。"""
    parsed = coerce_box4(box, require_positive=True)
    if (
        parsed is None
        or baseline_y is None
        or isinstance(baseline_y, bool)
        or not math.isfinite(float(baseline_y))
    ):
        return False
    _, y, _w, _h = parsed
    rise = int(baseline_y) - y
    if rise >= 18:
        return True
    if rise < 8 or not _is_bgr_image(image):
        return False
    return detect_select_badge_orange(image, parsed) and panel_title_roi(image) is not None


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
    target_roi = EXTRA_TURN_ROI if roi is None else coerce_box4(roi, require_positive=True)
    if target_roi is None:
        return None
    text = ocr_reader(image, list(target_roi))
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
    parsed = coerce_box4(box, require_positive=True)
    if not _is_bgr_image(image) or parsed is None:
        return False
    x, y, w, h = parsed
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
    return bool(center.size > 0 and float((center.min(axis=2) >= brightness).mean()) >= ratio)


def is_hand_band_flashing(
    image,
    prev_frame=None,
    *,
    brightness: int = HAND_FLASH_BRIGHTNESS,
    max_sat: int = HAND_BAND_FLASH_MAX_SAT,
    ratio: float = HAND_BAND_FLASH_RATIO,
) -> bool:
    """统一手牌区白闪检测：低饱和纯白 100px 滑窗 (>=0.92)，提供 prev_frame 时加时序亮度跃变防静态白舞台。"""
    if not _is_bgr_image(image) or image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH):
        return False
    fband = image[930:1060:4, 20:700:4, :3].astype(np.int16)
    if fband.shape[1] < 25:
        return False
    fmin = fband.min(axis=2)
    fmax = fband.max(axis=2)
    white_px = (fmin >= brightness) & ((fmax - fmin) <= max_sat)
    col_w = white_px.mean(axis=0)
    win_w = np.convolve(col_w, np.full(25, 1.0 / 25.0, dtype=np.float32), mode="valid")
    best_idx = int(np.argmax(win_w))
    if float(win_w[best_idx]) < float(ratio):
        return False
    if _is_bgr_image(prev_frame) and prev_frame.shape[:2] == (FRAME_HEIGHT, FRAME_WIDTH):
        cur_win = fband[:, best_idx : best_idx + 25]
        prev_win = prev_frame[930:1060:4, 20:700:4, :3][:, best_idx : best_idx + 25].astype(np.int16)
        pmin = prev_win.min(axis=2)
        pmax = prev_win.max(axis=2)
        prev_white = float(((pmin >= brightness) & ((pmax - pmin) <= max_sat)).mean())
        bright_jump = float(cur_win.mean() - prev_win.mean())
        if prev_white >= 0.85 and bright_jump < 15.0:
            return False
    return True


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
        box = coerce_box4(item, require_positive=True)
        if box is None and isinstance(item, (tuple, list)) and len(item) == 2:
            box = coerce_box4(item[0], require_positive=True)
        if box is not None and is_card_flashing(image, box, brightness=brightness, ratio=ratio):
            return True
    return False


def is_bright_playable_hand_card(image, box, neighbor_boxes=()) -> bool:
    """判定 YOLO 误判为 useless 的手牌是否实为亮白名字条可出牌，拒救真暗卡/眠気/白光/冲白/边线伪影。"""
    parsed = coerce_box4(box, require_positive=True)
    if not _is_bgr_image(image) or parsed is None:
        return False
    bx, by, bw, bh = parsed
    # 浅白卡面正常可达 0.766、真白光帧 0.987..1.000，白光护栏固定 0.90，并叠加工整铭牌冲白拦截。
    if is_card_flashing(image, [bx, by, bw, bh], ratio=BRIGHT_HAND_FLASH_RATIO):
        return False
    if _is_card_flash_or_washed(image, bx, by, bw, bh, check_nameplate_washout=True):
        return False

    vis_right = bx + bw
    for item in neighbor_boxes or ():
        other = coerce_box4(item, require_positive=True)
        if other is None and isinstance(item, (tuple, list)) and len(item) == 2:
            other = coerce_box4(item[0], require_positive=True)
        if other is None:
            continue
        ox, oy, ow, oh = other
        # 仅右侧邻槽（ox >= bx + 50 且纵向重叠）裁切可见右缘，避免同槽双框自裁。
        if ox >= bx + BRIGHT_HAND_NEIGHBOR_MIN_DX and oy < by + bh and oy + oh > by:
            vis_right = min(vis_right, ox - 2)

    img_h, img_w = int(image.shape[0]), int(image.shape[1])
    x0 = max(0, bx + 6)
    x1 = min(img_w, vis_right - 4)
    bot = min(img_h, by + bh, BRIGHT_HAND_NAME_BOTTOM_CAP) if (img_h, img_w) == (FRAME_HEIGHT, FRAME_WIDTH) else min(img_h, by + bh)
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
    margin_white = (min_ch >= BRIGHT_HAND_MARGIN_WHITE_MIN_CH) & ((max_ch - min_ch) <= BRIGHT_HAND_MARGIN_WHITE_MAX_SAT)
    top_white = float(margin_white[:2].mean())
    bot_white = float(margin_white[-2:].mean())
    if margin_white.shape[0] >= 6:
        bot_white = max(bot_white, float(margin_white[-4:-2].mean()))
    if top_white < BRIGHT_HAND_MARGIN_WHITE_MIN_RATIO or bot_white < BRIGHT_HAND_MARGIN_WHITE_MIN_RATIO:
        return False

    inner = roi[3:-3, 6:-6]
    if inner.shape[0] < 4 or inner.shape[1] < 12:
        return False
    inner_max = inner.max(axis=2)
    ink_mask = inner_max <= BRIGHT_HAND_DARK_INK_MAX_CH
    if int(ink_mask.any(axis=1).sum()) < 2:
        return False
    if int((inner_max <= BRIGHT_HAND_CRISP_INK_MAX_CH).sum()) < BRIGHT_HAND_CRISP_INK_MIN_PIXELS:
        return False
    return int(ink_mask.sum()) >= BRIGHT_HAND_DARK_INK_MIN_PIXELS


def title_strip_roi(
    box,
    label_right: Optional[int] = None,
    *,
    frame_size: tuple[int, int] = (FRAME_WIDTH, FRAME_HEIGHT),
) -> Optional[list[int]]:
    """计算手牌可见卡名条 ROI，避开右侧邻牌遮挡与牌底建议光晕。"""
    parsed = coerce_box4(box, require_positive=True)
    if parsed is None:
        return None
    frame_w, frame_h = frame_size
    x, y, w, h = parsed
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
    parsed = coerce_box4(roi, require_positive=True)
    if parsed is None:
        return None
    x, y, w, h = parsed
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
    target_roi = title_inner_roi(roi) if use_inner else coerce_box4(roi, require_positive=True)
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
    if not _is_reference_frame(image):
        return None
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
        parsed = coerce_box4(item, require_positive=True)
        if parsed is not None:
            ax, ay, aw, ah = parsed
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


def _parse_card_box(box) -> Optional[tuple[int, int, int, int]]:
    return coerce_box4(box, require_positive=True)


def _canonical_hand_card_box(
    x: int,
    y: int,
    w: int,
    h: int,
    yolo_label: Optional[str] = None,
) -> tuple[int, int, int, int]:
    """将带建议光晕外扩的手牌框归一化回 188×250 实体卡中心（仅宽/高真外扩时重居中，不偏移裁切框）。"""
    if w > 196 or h > 258:
        cx = x + w * 0.5
        cy = y + h * 0.5
        return (
            int(round(cx - HAND_CARD_WIDTH * 0.5)),
            int(round(cy - HAND_CARD_HEIGHT * 0.5)),
            HAND_CARD_WIDTH,
            HAND_CARD_HEIGHT,
        )
    return x, y, w, h


def _is_card_flash_or_washed(
    image: np.ndarray,
    bx: int,
    by: int,
    bw: int,
    bh: int,
    *,
    check_nameplate_washout: bool,
) -> bool:
    """判别白闪/冲白帧：铭牌暗墨底线与中区低饱和用于区分半白闪与浅色正常卡。"""
    img_h, img_w = int(image.shape[0]), int(image.shape[1])
    cx0 = max(0, bx + bw // 6)
    cx1 = min(img_w, bx + (bw * 5) // 6)
    cy0 = max(0, by + bh // 6)
    cy1 = min(img_h, by + (bh * 5) // 6)
    if cx1 <= cx0 or cy1 <= cy0:
        return False
    # 步长 8 抽样预筛：90% 全白闪必有 >65% R 通道与 >72% 全通道 >=230。
    sub8 = image[cy0:cy1:8, cx0:cx1:8, :3]
    if sub8.size >= 120:
        if int(np.count_nonzero(sub8[:, :, 2] >= HAND_FLASH_BRIGHTNESS)) > (sub8.shape[0] * sub8.shape[1]) * 0.65:
            if int(np.count_nonzero(sub8 >= HAND_FLASH_BRIGHTNESS)) > sub8.size * 0.72:
                if is_card_flashing(image, [bx, by, bw, bh], ratio=BRIGHT_HAND_FLASH_RATIO):
                    return True
    elif is_card_flashing(image, [bx, by, bw, bh], ratio=BRIGHT_HAND_FLASH_RATIO):
        return True
    if not check_nameplate_washout:
        return False

    bot = min(img_h, by + bh, BRIGHT_HAND_NAME_BOTTOM_CAP) if img_h >= BRIGHT_HAND_NAME_BOTTOM_CAP else min(img_h, by + bh)
    ny0 = max(0, by, bot - 28)
    ny1 = max(ny0, bot - 4)
    nx0 = max(0, bx + 6)
    # 限宽 110px 以留在 5 张叠牌(步距 123px)本卡可见铭牌内，避开邻牌文字。
    nx1 = min(img_w, bx + min(bw - 4, 116))
    if nx1 <= nx0 or ny1 <= ny0:
        return False
    np2 = image[ny0:ny1:2, nx0:nx1:2, :3]
    if int(np.count_nonzero(
        (np2[:, :, 0] < CUSTOM_BADGE_WASHOUT_INK_MAX_CH)
        & (np2[:, :, 1] < CUSTOM_BADGE_WASHOUT_INK_MAX_CH)
        & (np2[:, :, 2] < CUSTOM_BADGE_WASHOUT_INK_MAX_CH)
    )) >= CUSTOM_BADGE_WASHOUT_INK_MIN_PX:
        return False
    npatch = image[ny0:ny1, nx0:nx1, :3]
    if int(np.count_nonzero(npatch.max(axis=2) < CUSTOM_BADGE_WASHOUT_INK_MAX_CH)) >= CUSTOM_BADGE_WASHOUT_INK_MIN_PX:
        return False
    mid = image[cy0:cy1, cx0:cx1, :3]
    if float(np.percentile(mid.min(axis=2), 25)) < CUSTOM_BADGE_WASHOUT_P25_MIN:
        return False
    sat = cv2.cvtColor(mid, cv2.COLOR_BGR2HSV)[:, :, 1]
    return float(np.percentile(sat, 75)) <= CUSTOM_BADGE_WASHOUT_P75_SAT_MAX


def _classify_custom_badge_digit(digit_mask: np.ndarray, cc_cx: float, cc_cy: float, crop_half: int) -> Optional[int]:
    icx, icy = int(round(cc_cx)), int(round(cc_cy))
    size = int(digit_mask.shape[0])
    y0, y1 = icy - crop_half, icy + crop_half
    x0, x1 = icx - crop_half, icx + crop_half
    if y0 < 0 or x0 < 0 or y1 > size or x1 > size:
        return None
    crop = digit_mask[y0:y1, x0:x1].astype(np.float32)
    if crop.shape != (18, 18):
        crop = cv2.resize(crop, (18, 18), interpolation=cv2.INTER_LINEAR)
    centered = crop - float(crop.mean())
    norm = float(np.sqrt(np.sum(centered * centered)))
    if norm <= 1e-6:
        return None
    unit = centered / norm
    scored = sorted(
        ((float(np.sum(unit * tpl)), digit) for digit, tpl in _CUSTOM_DIGIT_NORM_TEMPLATES.items()),
        reverse=True,
    )
    if not scored:
        return None
    best_score, best_digit = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else -1.0
    if best_score >= CUSTOM_BADGE_DIGIT_NCC_MIN and (best_score - second_score) >= CUSTOM_BADGE_DIGIT_NCC_MARGIN:
        return best_digit
    return None


def detect_custom_badge(
    image,
    box,
    *,
    card_kind: str = "hand",
    yolo_label: Optional[str] = None,
) -> tuple[Optional[bool], Optional[int]]:
    """三态识别底中翠绿定制次数圆标：返回 (True, 1|2|3|None) / (False, 0) / (None, None)。"""
    spec = _CUSTOM_BADGE_SPECS.get(card_kind)
    parsed = _parse_card_box(box)
    if spec is None or parsed is None or not _is_bgr_image(image):
        return None, None
    x, y, w, h = parsed
    if card_kind == "hand":
        bx, by, bw, bh = _canonical_hand_card_box(x, y, w, h, yolo_label=yolo_label)
    else:
        bx, by, bw, bh = x, y, w, h

    half = int(spec["half"])
    if card_kind == "hand" and bw < UNCLIPPED_CARD_MIN_WIDTH:
        if bx >= 5 and 122 <= bw < UNCLIPPED_CARD_MIN_WIDTH:
            exp_cx = bx + 95
        else:
            return None, None
    else:
        exp_cx = bx + int(round(bw * spec["cx_norm"]))
    exp_cy = by + int(round(bh * spec["cy_norm"]))
    img_h, img_w = int(image.shape[0]), int(image.shape[1])
    x0, y0, x1, y1 = exp_cx - half, exp_cy - half, exp_cx + half, exp_cy + half
    if x0 < 0 or y0 < 0 or x1 > img_w or y1 > img_h:
        return None, None

    # 翠绿(63<=H<=81)满足 G>B>R 拒黄绿荧光棒，且在 G>=45/B>=5 下 uint8 减法无下溢。
    patch = image[y0:y1, x0:x1, :3]
    min_em = int(spec["min_em"])
    p2 = patch[::2, ::2]
    b2, g2, r2 = p2[:, :, 0], p2[:, :, 1], p2[:, :, 2]
    pre_2x = int(np.count_nonzero(
        (g2 >= 45) & (g2 > b2) & (b2 >= 5) & (g2 - np.uint8(25) >= r2) & (b2 - np.uint8(5) >= r2)
    ))
    if pre_2x < min_em // 6:
        if _is_card_flash_or_washed(image, bx, by, bw, bh, check_nameplate_washout=(card_kind == "hand")):
            return None, None
        return False, 0

    pb, pg, pr = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    rgb_pre = (pg >= 45) & (pg > pb) & (pb >= 5) & (pg - np.uint8(25) >= pr) & (pb - np.uint8(5) >= pr)
    if int(np.count_nonzero(rgb_pre)) < min_em:
        if _is_card_flash_or_washed(image, bx, by, bw, bh, check_nameplate_washout=(card_kind == "hand")):
            return None, None
        return False, 0

    if _is_card_flash_or_washed(image, bx, by, bw, bh, check_nameplate_washout=(card_kind == "hand")):
        return None, None

    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    h_ch, s_ch, v_ch = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    emerald = rgb_pre & (h_ch >= 63) & (h_ch <= 81) & (s_ch >= 80) & (v_ch >= 45)
    if int(np.count_nonzero(emerald)) < min_em:
        return False, 0

    yy, xx = _BADGE_COORD_GRIDS[half * 2]
    r_ring_hi = float(spec["r_ring_hi"])
    max_drift = float(spec["max_drift"])
    init_radius = min(float(half) - 1.0, r_ring_hi + max_drift)
    init_win = emerald & (np.hypot(xx - half, yy - half) <= init_radius)
    if int(np.count_nonzero(init_win)) < min_em:
        return False, 0
    cc_cy = float(yy[init_win].mean())
    cc_cx = float(xx[init_win].mean())
    if abs(cc_cx - half) > max_drift or abs(cc_cy - half) > max_drift:
        return False, 0

    ref_win = emerald & (np.hypot(xx - cc_cx, yy - cc_cy) <= r_ring_hi + 2.0)
    if int(np.count_nonzero(ref_win)) < min_em:
        return False, 0
    cc_cy = float(yy[ref_win].mean())
    cc_cx = float(xx[ref_win].mean())
    if abs(cc_cx - half) > max_drift or abs(cc_cy - half) > max_drift:
        return False, 0

    dist = np.hypot(xx - cc_cx, yy - cc_cy)
    ring_zone = (dist >= float(spec["r_ring_lo"])) & (dist <= r_ring_hi)
    ring_ratio = float(emerald[ring_zone].mean())
    if ring_ratio < CUSTOM_BADGE_RING_MIN_RATIO:
        return False, 0

    outer_zone = (dist >= float(spec["r_out_lo"])) & (dist <= float(spec["r_out_hi"]))
    if float(emerald[outer_zone].mean()) > CUSTOM_BADGE_OUTER_MAX_RATIO:
        return False, 0

    angles = np.arctan2(yy - cc_cy, xx - cc_cx)
    octant_step = math.pi * 0.25
    for k in range(8):
        a0 = -math.pi + k * octant_step
        om = ring_zone & (angles >= a0) & (angles < a0 + octant_step)
        if not om.any() or float(emerald[om].mean()) < CUSTOM_BADGE_OCTANT_MIN_RATIO:
            return False, 0

    ring_em = ring_zone & emerald
    if not ring_em.any():
        return False, 0
    ring_v = float(np.median(v_ch[ring_em]))
    ring_s = float(np.median(s_ch[ring_em]))
    inner_zone = dist <= float(spec["r_in"])
    digit_mask = (
        inner_zone
        & (~emerald)
        & ((v_ch >= ring_v + 6.0) | (v_ch >= 220))
        & (s_ch <= max(85.0, ring_s - 45.0))
    )
    digit_px = int(digit_mask.sum())
    if not (int(spec["min_dig"]) <= digit_px <= int(spec["max_dig"])):
        return False, 0

    count = _classify_custom_badge_digit(digit_mask, cc_cx, cc_cy, int(spec["digit_crop_half"]))
    return True, count


def detect_orange_plus_badge(image, box) -> Optional[bool]:
    """720p 未遮挡整宽卡右下橙红「+」徽标三态检测：有徽标 True、确定无且亮铭牌未冲白 False、其余 None。"""
    parsed = _parse_card_box(box)
    if parsed is None or parsed[2] < UNCLIPPED_CARD_MIN_WIDTH:
        return None
    if not _is_bgr_image(image) or image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH):
        return None
    x, y, w, h = parsed
    bottom = min(y + h, BRIGHT_HAND_NAME_BOTTOM_CAP)
    # 隔离下方珊瑚红耗体心(bottom-68..)、金橙框角(bottom-78..70)及卡图内红橙元素(x_off=-34..-23)。
    card_right = min(x + w, int(round(x + w * 0.5)) + 95) if w > 192 else (x + w)
    x0, x1 = max(0, card_right - 22), min(FRAME_WIDTH, card_right + 2)
    y0, y1 = max(0, bottom - 102), min(FRAME_HEIGHT, bottom - 78)
    if x1 <= x0 or y1 <= y0:
        return None
    patch = image[y0:y1, x0:x1, :3].astype(np.int16)
    b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    orange_plus = (
        (r >= 215) & (g >= 40) & (g <= PLUS_BADGE_MAX_G) & (b <= 115)
        & ((r - g) >= 80) & ((r - b) >= 115)
    )
    count = int(orange_plus.sum())
    if count >= PLUS_BADGE_MIN_PIXELS:
        return True
    if count > 0:
        return None
    bx, by, bw, bh = _canonical_hand_card_box(x, y, w, h)
    if is_card_flashing(image, [bx, by, bw, bh], ratio=PLUS_BADGE_FLASH_RATIO):
        return None
    if _is_card_flash_or_washed(image, bx, by, bw, bh, check_nameplate_washout=True):
        return None
    # 亮白铭牌门禁：按规范化卡底裁取铭牌，压暗卡 / 切入遮挡不可下明确 False（防误写 temp_support）。
    canon_bot = min(FRAME_HEIGHT, by + bh, BRIGHT_HAND_NAME_BOTTOM_CAP)
    ny0, ny1 = max(0, by, canon_bot - 28), max(0, canon_bot - 4)
    nx0, nx1 = max(0, bx + 6), min(FRAME_WIDTH, bx + bw - 4)
    if nx1 - nx0 < 24 or ny1 - ny0 < 10:
        return None
    name_p75 = float(np.percentile(image[ny0:ny1, nx0:nx1, :3].min(axis=2), 75))
    if name_p75 < PLUS_BADGE_NAMEPLATE_P75_MIN:
        return None
    # 抽牌部分冲白把橙红 `+` 冲淡为浅珊瑚色（排除未强化 SR 金橙/金黄边框）-> 保守返 None。
    pale_coral = (r >= 200) & ((r - g) >= 25) & ((r - b) >= 35) & ((r - g) > (g - b)) & ((b >= 90) | (g <= 170))
    if int(pale_coral.sum()) >= PLUS_BADGE_PALE_CORAL_MIN_PIXELS:
        return None
    return False


def detect_temp_support_blue_plus(
    image,
    box,
    vis_right: Optional[int] = None,
    *,
    allow_clipped: bool = False,
    yolo_label: Optional[str] = None,
) -> Optional[bool]:
    """720p 手牌白名条检测临时支援蓝 `+`：规范化框 + 亮铭牌非白闪门禁 + 纵向缩边 + 暗字右侧紧凑蓝连通域。"""
    parsed = _parse_card_box(box)
    if parsed is None or not _is_bgr_image(image) or image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH):
        return None
    bx, by, bw, bh = _canonical_hand_card_box(*parsed, yolo_label=yolo_label)
    vr = min(FRAME_WIDTH, bx + bw if vis_right is None else int(vis_right))
    if not allow_clipped and vr < bx + bw - 6:
        return None
    if is_card_flashing(image, [bx, by, bw, bh], ratio=BRIGHT_HAND_FLASH_RATIO):
        return None
    if _is_card_flash_or_washed(image, bx, by, bw, bh, check_nameplate_washout=True):
        return None
    bot = min(FRAME_HEIGHT, by + bh, BRIGHT_HAND_NAME_BOTTOM_CAP)
    x0 = max(0, bx + 6)
    x1 = min(FRAME_WIDTH, vr - (4 if allow_clipped else 6))
    ny0, ny1 = max(0, by, bot - 28), max(0, bot - 4)
    if x1 - x0 < 30 or ny1 - ny0 < 10:
        return None
    name_p75 = float(np.percentile(image[ny0:ny1, x0:x1, :3].min(axis=2), 75))
    if name_p75 < PLUS_BADGE_NAMEPLATE_P75_MIN:
        return None
    # 纵向缩边 3px（bot-25..bot-7）隔绝 Mental 蓝框上下渗边。
    sy0, sy1 = max(0, by, bot - 25), max(0, bot - 7)
    if sy1 - sy0 < 8:
        return None
    strip = image[sy0:sy1, x0:x1, :3].astype(np.int16)
    b, g, r = strip[:, :, 0], strip[:, :, 1], strip[:, :, 2]
    blue_mask = ((b - r >= 45) & (g - r >= 20) & (b >= 120)).astype(np.uint8)
    if int(blue_mask.sum()) < BLUE_PLUS_MIN_PIXELS:
        return False
    dark_mask = strip.max(axis=2) <= BRIGHT_HAND_DARK_INK_MAX_CH
    if cv2 is not None and callable(getattr(cv2, "connectedComponentsWithStats", None)):
        n_labels, _labels, stats, _ = cv2.connectedComponentsWithStats(blue_mask, connectivity=8)
        for idx in range(1, int(n_labels)):
            cx, _cy, cw, ch, area = (int(stats[idx, k]) for k in range(5))
            if (
                area >= BLUE_PLUS_MIN_PIXELS
                and 4 <= cw <= 24
                and 4 <= ch <= 20
                and cx >= 8
                and int(dark_mask[:, : cx + 2].sum()) >= 12
            ):
                return True
        return False
    # 无 cv2 时纯 numpy 兜底：检验蓝像素落在暗字右侧且紧凑。
    ys, xs = np.nonzero(blue_mask)
    if xs.size < BLUE_PLUS_MIN_PIXELS:
        return False
    min_x, max_x = int(xs.min()), int(xs.max())
    min_y, max_y = int(ys.min()), int(ys.max())
    return bool(
        min_x >= 8
        and (max_x - min_x + 1) <= 24
        and (max_y - min_y + 1) <= 20
        and int(dark_mask[:, : min_x + 2].sum()) >= 12
    )


def detect_extra_play_diamond(
    image,
    box,
    *,
    yolo_label: Optional[str] = None,
) -> Optional[bool]:
    """扫描手牌左缘 4 槽检测 [+1] 再行动菱形图标，返回 True/False/None。"""
    parsed = _parse_card_box(box)
    if parsed is None or not _is_bgr_image(image):
        return None
    bx, by, bw, bh = _canonical_hand_card_box(*parsed, yolo_label=yolo_label)
    img_h, img_w = int(image.shape[0]), int(image.shape[1])
    x0, x1 = max(0, bx), min(img_w, bx + 38)
    if x1 - x0 < 22 or by < 0 or by + 210 > img_h:
        return None
    if _is_card_flash_or_washed(image, bx, by, bw, bh, check_nameplate_washout=False):
        return None

    for cy_off in EXTRA_PLAY_DIAMOND_SLOT_CYS:
        y0, y1 = max(0, by + cy_off - 17), min(img_h, by + cy_off + 17)
        if y1 - y0 < 22:
            continue
        sub = image[y0:y1, x0:x1, :3]
        blue_px = int(((sub[:, :, 0].astype(np.int16) - sub[:, :, 2].astype(np.int16)) >= 45).sum())
        if blue_px < EXTRA_PLAY_DIAMOND_BLUE_MIN_PX:
            continue
        sub_gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
        res = cv2.matchTemplate(sub_gray, EXTRA_PLAY_DIAMOND_TEMPLATE, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if float(max_val) < EXTRA_PLAY_DIAMOND_THRESHOLD:
            continue
        # 复核卡片轮廓内 [+1] 白字笔画像素，彻底区分空心蓝底「抽牌」菱形图标。
        lx, ly = int(max_loc[0]), int(max_loc[1])
        inner = sub_gray[ly + 6 : ly + 16, lx + 5 : lx + 16]
        if inner.size and int((inner >= float(np.percentile(inner, 25)) + 45.0).sum()) >= EXTRA_PLAY_DIAMOND_INNER_STROKE_MIN_PX:
            return True
    return False


def _extract_hand_box(item) -> Optional[tuple[int, int, int, int]]:
    if item is None or isinstance(item, (str, bytes)):
        return None
    if isinstance(item, dict):
        return coerce_box4(item.get("box"), require_positive=True)
    if hasattr(item, "box"):
        return coerce_box4(getattr(item, "box"), require_positive=True)
    parsed = coerce_box4(item, require_positive=True)
    if parsed is not None:
        return parsed
    if isinstance(item, (tuple, list)) and len(item) == 2:
        return coerce_box4(item[0], require_positive=True)
    return None


def _is_same_hand_slot(
    first: tuple[int, int, int, int],
    second: tuple[int, int, int, int],
) -> bool:
    ax, ay, aw, ah = first
    bx, by, bw, bh = second
    acx, acy = ax + aw * 0.5, ay + ah * 0.5
    bcx, bcy = bx + bw * 0.5, by + bh * 0.5
    if abs(acx - bcx) <= HAND_DEDUP_MAX_DX and abs(acy - bcy) <= HAND_DEDUP_MAX_DY:
        return True
    if _box_iou_xywh(list(first), list(second)) >= HAND_DEDUP_MIN_IOU:
        return True
    ix0, iy0 = max(ax, bx), max(ay, by)
    ix1, iy1 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    return inter >= min(aw * ah, bw * bh) * HAND_DEDUP_MIN_OVERLAP_RATIO


def dedup_hand_boxes(
    playable_boxes,
    useless_boxes=(),
) -> list[tuple[int, int, int, int]]:
    """合并可打牌与不可打灰卡框，按同槽中心距/IoU 去除重合框并按中心 x 升序返回。"""
    merged: list[tuple[int, int, int, int]] = []
    for seq in (playable_boxes or (), useless_boxes or ()):
        for item in seq:
            box = _extract_hand_box(item)
            if box is None:
                continue
            if not any(_is_same_hand_slot(box, existing) for existing in merged):
                merged.append(box)
    merged.sort(key=lambda b: (b[0] + b[2] * 0.5, b[0], b[1]))
    return merged


def match_hand_lattice(
    centers_x,
    *,
    max_slot_err: float = HAND_LATTICE_MAX_SLOT_ERR,
) -> Optional[int]:
    """将实测手牌中心 x 唯一映射到 L_1..L_5 规范槽位，返回唯一最佳张数；不拟合或歧义返 None。"""
    if centers_x is None or not _is_finite_real(max_slot_err) or float(max_slot_err) < 0.0:
        return None
    try:
        raw = list(centers_x)
    except TypeError:
        return None
    k = len(raw)
    if k < 1 or k > 5 or any(not _is_finite_real(v) for v in raw):
        return None
    xs = sorted(float(v) for v in raw)
    limit = float(max_slot_err)

    candidates: list[tuple[float, float, int, tuple[float, ...]]] = []
    for n in range(k, 6):
        best: Optional[tuple[float, float, tuple[float, ...]]] = None
        for slots in itertools.combinations(HAND_SLOT_LATTICES[n], k):
            errs = [abs(x - s) for x, s in zip(xs, slots)]
            max_err = max(errs)
            mean_err = sum(errs) / float(k)
            if best is None or (max_err, mean_err) < (best[0], best[1]):
                best = (max_err, mean_err, slots)
        if best is not None and best[0] <= limit:
            candidates.append((best[0], best[1], n, best[2]))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    if len(candidates) == 1:
        return candidates[0][2]

    best_max, _best_mean, best_n, _best_slots = candidates[0]
    # L_1=(360,) 满格命中时忽略共享中心槽 360 的 L_3/L_5 缺牌子集重叠。
    if k == 1 and best_n == 1:
        rivals = [cand for cand in candidates[1:] if cand[3] != HAND_SLOT_LATTICES[1]]
        if not rivals or (rivals[0][0] - best_max) >= HAND_LATTICE_AMBIGUITY_MARGIN:
            return 1
        return None

    if (candidates[1][0] - best_max) < HAND_LATTICE_AMBIGUITY_MARGIN:
        return None
    return best_n


def infer_hand_card_count(
    playable_boxes,
    useless_boxes=(),
    *,
    card_detail_open: bool = False,
    flashing: bool = False,
    has_flight_boxes: bool = False,
    has_relaxed_edge: bool = False,
    rest_geometry_ok: bool = True,
    no_cards_confirmed: bool = False,
    max_slot_err: float = HAND_LATTICE_MAX_SLOT_ERR,
) -> Optional[int]:
    """双校验推断总手牌张数（含灰卡）；任一硬门禁失败或检出数与格点张数不一致时 Fail-Safe 返 None。"""
    if card_detail_open or flashing or has_flight_boxes or has_relaxed_edge or not rest_geometry_ok:
        return None
    all_boxes = dedup_hand_boxes(playable_boxes, useless_boxes)
    count = len(all_boxes)
    if count == 0:
        return 0 if no_cards_confirmed else None
    if count > 5:
        return None
    centers_x = [box[0] + box[2] * 0.5 for box in all_boxes]
    lat_n = match_hand_lattice(centers_x, max_slot_err=max_slot_err)
    return count if lat_n == count else None


def measure_extra_play_banner_ratio(image) -> float:
    """计算 720p 中部青蓝再动横幅「もう一枚使用できます」像素占比（三等分横贯 + 居中白字门禁）。"""
    if not _is_bgr_image(image) or image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH):
        return 0.0
    x, y, w, h = EXTRA_PLAY_BANNER_ROI
    patch = image[y : y + h, x : x + w, :3].astype(np.int16)
    if patch.size == 0:
        return 0.0
    b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    # 实机横幅自左至右呈天蓝(G≈178)→青蓝(G≈214)渐变，G>=155 完整覆盖三等分且拒舞台冷白光。
    cyan = (b >= 210) & (g >= 155) & (r <= 85) & ((b - r) >= 140)
    third = w // 3
    if (
        float(cyan[:, :third].mean()) < EXTRA_PLAY_BANNER_THIRD_MIN_RATIO
        or float(cyan[:, third : third * 2].mean()) < EXTRA_PLAY_BANNER_THIRD_MIN_RATIO
        or float(cyan[:, third * 2 :].mean()) < EXTRA_PLAY_BANNER_THIRD_MIN_RATIO
    ):
        return 0.0
    # 居中白字「もう一枚使用できます」（x=180..480 -> rel 60..360）须 >=80px。
    mid = patch[:, 60:360]
    m_min = mid.min(axis=2)
    m_max = mid.max(axis=2)
    white_text = int(((m_min >= 225) & ((m_max - m_min) <= 25)).sum())
    if white_text < EXTRA_PLAY_BANNER_WHITE_TEXT_MIN_PX:
        return 0.0
    return float(cyan.mean())


def detect_extra_play_banner(
    image,
    *,
    min_ratio: float = EXTRA_PLAY_BANNER_MIN_RATIO,
) -> bool:
    """检测青蓝再动横幅「もう一枚使用できます」是否正在展示。"""
    return measure_extra_play_banner_ratio(image) >= float(min_ratio)


def _top_score_white_and_outline(patch: np.ndarray) -> tuple[np.ndarray, int, float, float]:
    mn = np.minimum(np.minimum(patch[:, :, 0], patch[:, :, 1]), patch[:, :, 2])
    mx = np.maximum(np.maximum(patch[:, :, 0], patch[:, :, 1]), patch[:, :, 2])
    wmask = (mn >= TOP_SCORE_WHITE_MIN_CH) & ((mx - mn) <= TOP_SCORE_WHITE_MAX_SAT)
    w_px = int(wmask.sum())
    w_ratio = float(w_px) / float(wmask.size) if wmask.size > 0 else 0.0
    if w_px < TOP_SCORE_WHITE_MIN_PX or w_ratio > TOP_SCORE_WHITE_MAX_RATIO:
        return wmask, w_px, w_ratio, 0.0
    dil = cv2.dilate(wmask.astype(np.uint8), _TOP_SCORE_BORDER_KERNEL) > 0
    border = dil & (~wmask)
    if not border.any():
        return wmask, w_px, w_ratio, 0.0
    luma = patch.mean(axis=2)
    out_ratio = float((luma[border] <= TOP_SCORE_DARK_OUTLINE_MAX_LUMA).mean())
    return wmask, w_px, w_ratio, out_ratio


def measure_top_score_stability(cur_image, prev_image) -> tuple[bool, float, float]:
    """检测 720p 顶部总分白字跳分/扩散；须同时见深描边/底板以拒 3D 舞台亮光误触。"""
    if (
        not _is_bgr_image(cur_image)
        or not _is_bgr_image(prev_image)
        or cur_image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH)
        or prev_image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH)
    ):
        return False, 1.0, 0.0
    x, y, w, h = TOP_SCORE_ROI
    p1 = prev_image[y : y + h, x : x + w, :3]
    p2 = cur_image[y : y + h, x : x + w, :3]
    if p1.size == 0 or p2.size == 0:
        return False, 1.0, 0.0
    w1, w1_px, w1_ratio, out1 = _top_score_white_and_outline(p1)
    w2, w2_px, w2_ratio, out2 = _top_score_white_and_outline(p2)
    # 防 3D 舞台高光/纯白闪屏误触：两帧均须呈现带深描边/暗底板的白色总分字迹。
    if (
        w1_px < TOP_SCORE_WHITE_MIN_PX
        or w2_px < TOP_SCORE_WHITE_MIN_PX
        or w1_ratio > TOP_SCORE_WHITE_MAX_RATIO
        or w2_ratio > TOP_SCORE_WHITE_MAX_RATIO
        or min(out1, out2) < TOP_SCORE_DARK_OUTLINE_BOTH_MIN_RATIO
        or max(out1, out2) < TOP_SCORE_DARK_OUTLINE_MIN_RATIO
    ):
        return False, 1.0, 0.0
    union = w1 | w2
    union_px = int(union.sum())
    if union_px <= 0:
        return False, 1.0, 0.0
    score_iou = float((w1 & w2).sum()) / float(union_px)
    score_mad = float(cv2.absdiff(p1, p2).mean())
    jumping = score_iou < TOP_SCORE_JUMP_IOU_MAX and score_mad >= TOP_SCORE_JUMP_MAD_MIN
    return jumping, score_iou, score_mad


def is_top_score_jumping(cur_image, prev_image) -> bool:
    """判断两帧间顶部总分白字是否处于跳分/扩散动画期。"""
    return measure_top_score_stability(cur_image, prev_image)[0]


def measure_hand_card_top_mad(cur_image, prev_image, boxes) -> float:
    """计算可见手牌顶部数值预览区（y+4..y+42）最大单卡 MAD，用于捕捉 Buff/指针刷新动画。"""
    if (
        not _is_bgr_image(cur_image)
        or not _is_bgr_image(prev_image)
        or cur_image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH)
        or prev_image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH)
        or not boxes
    ):
        return 0.0
    max_mad = 0.0
    for item in boxes:
        box = _extract_hand_box(item)
        if box is None:
            continue
        bx, by, bw, _bh = box
        y0, y1 = max(0, by + 4), min(FRAME_HEIGHT, by + 42)
        x0, x1 = max(0, bx + 4), min(FRAME_WIDTH, bx + min(bw, 120))
        if x1 - x0 < 16 or y1 - y0 < 12:
            continue
        mad = float(cv2.absdiff(cur_image[y0:y1, x0:x1, :3], prev_image[y0:y1, x0:x1, :3]).mean())
        if mad > max_mad:
            max_mad = mad
    return max_mad


def has_clipped_title_right_white_margin(
    image,
    box,
    vis_right: int,
    *,
    min_vis_width: int = CLIPPED_SHORT_NAME_MIN_VIS_WIDTH,
    min_right_blank: int = CLIPPED_SHORT_NAME_MIN_RIGHT_BLANK,
) -> bool:
    """判断 4 张叠牌可见名条右侧是否留有足够纯白边（未截断短名），供轻量 OCR 判强化态。"""
    parsed = _parse_card_box(box)
    if parsed is None or not _is_bgr_image(image) or image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH):
        return False
    bx, by, bw, bh = parsed
    vr = min(FRAME_WIDTH, int(vis_right))
    if vr - bx < int(min_vis_width):
        return False
    if is_card_flashing(image, [bx, by, bw, bh], ratio=BRIGHT_HAND_FLASH_RATIO):
        return False
    bot = min(FRAME_HEIGHT, by + bh, BRIGHT_HAND_NAME_BOTTOM_CAP)
    x0, x1 = max(0, bx + 4), max(0, vr - 2)
    y0, y1 = max(0, bot - 26), max(0, bot - 6)
    if x1 - x0 < 40 or y1 - y0 < 10:
        return False
    strip = image[y0:y1, x0:x1, :3]
    if float(np.percentile(strip.min(axis=2), 75)) < 215.0:
        return False
    # min(B,G,R)<165 同时覆盖深黑卡名笔画与临时支援蓝 `+`。
    ink_cols = (strip.min(axis=2) < 165).any(axis=0)
    if int(ink_cols.sum()) < CLIPPED_SHORT_NAME_MIN_INK_COLS:
        return False
    last_ink = int(np.where(ink_cols)[0][-1])
    right_blank = strip.shape[1] - 1 - last_ink
    if right_blank < int(min_right_blank):
        return False
    margin = strip[:, last_ink + 2 :]
    if margin.size == 0:
        return False
    mn = margin.min(axis=2)
    mx = margin.max(axis=2)
    white_ratio = float(((mn >= 205) & ((mx - mn) <= 35)).mean())
    return white_ratio >= CLIPPED_SHORT_NAME_WHITE_RATIO_MIN
