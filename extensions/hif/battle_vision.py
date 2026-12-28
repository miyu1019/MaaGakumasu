"""HIF 本战纯视觉辅助（纯 Python + numpy / 可选 cv2，严格零 maa 导入）。

提供额外回合三态消歧、手牌白光动画检测、标题内区 NCC 字形对比、
3× 放大数字裁剪预处理、试镜回合色环解算与饮料圆槽裁切等纯函数；
所有函数在 cv2 缺失或传入无效图像对象时优雅降级、不抛异常。
"""
from __future__ import annotations

import re
import math
import hashlib
import unicodedata
from typing import Callable, Optional

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

FRAME_WIDTH = 720
FRAME_HEIGHT = 1280
# 对齐 upstream/gkmsuinet@f23ef94 state.py:107-122：宽边距 OCR 框 + 白底蓝字像素判别框
EXTRA_TURN_ROI = (98, 119, 62, 39)
EXTRA_TURN_PIXEL_ROI = (101, 121, 47, 32)
EXTRA_TURN_ABSENT_BLUE_MAX = 7
EXTRA_TURN_ABSENT_WHITE_MAX = 199
EXTRA_TURN_PRESENT_BLUE_MIN = 25
EXTRA_TURN_PRESENT_WHITE_MIN = 500

HAND_FLASH_BRIGHTNESS = 230
HAND_FLASH_RATIO = 0.96
TITLE_NCC_THRESHOLD = 0.99

ATTRIBUTE_COLOR_ROI = (119, 49, 75, 56)
RING_CENTER = (62, 90)
RING_OUTER_RADIUS = 40
RING_INNER_RADII = (37, 38)
RING_MAX_TOTAL_TURNS = 30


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


def extra_turn_badge_state(image, roi=EXTRA_TURN_ROI) -> Optional[str]:
    """双阈值三态判断额外回合 +N 徽标状态（色相差蓝墨判据，对齐 gkmsuinet state.py:107-117）。

    Returns:
        'absent': 确认无白底且无蓝字，徽标明确不存在（可安全判为 0）；
        'present': 白底与蓝字像素均达标，可进入 OCR 读数；
        None: 半遮挡/闪白/过渡帧或无效截图，无法确认（不可误判为 0）。
    """
    sample_roi = EXTRA_TURN_PIXEL_ROI if roi is None or tuple(roi) == EXTRA_TURN_ROI else roi
    crop = _crop_bgr(image, sample_roi)
    if crop is None:
        return None
    patch = crop.astype(np.int16)
    blue, green, red = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    ink = (blue > 195) & (green > red + 45) & (blue > green + 28)
    white = patch.min(axis=2) > 235
    ink_count = int(ink.sum())
    white_count = int(white.sum())
    if ink_count <= EXTRA_TURN_ABSENT_BLUE_MAX and white_count <= EXTRA_TURN_ABSENT_WHITE_MAX:
        return "absent"
    if ink_count >= EXTRA_TURN_PRESENT_BLUE_MIN and white_count >= EXTRA_TURN_PRESENT_WHITE_MIN:
        return "present"
    return None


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
    """裁取标题内区（避开卡框边界与底部光晕），用于 NCC 字形对比。

    title_strip_roi 已紧裁至卡底 32px（对应整卡 y+0.86*h），仅微收上下 2px/3px 以保留 27px
    完整日文字形（含浊点/上部笔画）；若调用方传入更宽的底 20% 标题条（h > 36），再按 0.3*h 去顶边。
    """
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
    old = old_crop.astype(np.float32).mean(axis=2)
    current = new_crop.astype(np.float32).mean(axis=2)
    left = old - old.mean()
    right = current - current.mean()
    norm = math.sqrt(float(np.sum(left * left)) * float(np.sum(right * right)))
    if norm == 0.0:
        return bool(float(np.max(np.abs(old - current))) <= 8.0)
    return bool(float(np.sum(left * right)) / norm >= threshold)


def hand_titles_unchanged(
    before,
    after,
    rois,
    *,
    threshold: float = TITLE_NCC_THRESHOLD,
    use_inner: bool = True,
) -> bool:
    """确认整手所有卡名区域字形均未变化。"""
    if not rois:
        return False
    return all(title_glyph_unchanged(before, after, roi, threshold=threshold, use_inner=use_inner) for roi in rois)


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


def _ring_schedule(colors: np.ndarray, remaining: int, attribute: str) -> Optional[dict]:
    attr_code = {"Vo": 1, "Da": 2, "Vi": 3}.get(attribute)
    if attr_code is None:
        return None
    matches = []
    angles_deg = np.arange(360)
    for total in range(remaining, RING_MAX_TOTAL_TURNS + 1):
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
) -> Optional[dict]:
    """从 12 点顺时针采样 720×1280 试镜回合色环，解算当前回合、总上限与剩余属性日程。"""
    if not _is_bgr_image(image) or image.shape[:2] != (FRAME_HEIGHT, FRAME_WIDTH):
        return None
    if type(remaining) is not int or remaining < 1 or remaining > RING_MAX_TOTAL_TURNS:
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

    ring = _ring_schedule(_exam_colors(sample(RING_OUTER_RADIUS)), remaining, resolved_attr)
    if ring is not None:
        return ring
    r1, r2 = RING_INNER_RADII
    inner = _ring_schedule(_ring_colors(sample(r1)), remaining, resolved_attr)
    if inner is not None and inner == _ring_schedule(_ring_colors(sample(r2)), remaining, resolved_attr):
        return inner
    return None
