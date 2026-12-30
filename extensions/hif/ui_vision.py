"""HIF 通用非战斗 UI 纯视觉原语（严格零 maa 导入，720×1280 归一化）。"""
from __future__ import annotations

import itertools
import math
import numbers
import sys
from collections.abc import Mapping
from typing import Optional

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

_IMPORTED_NP = np
_IMPORTED_CV2 = cv2

FRAME_WIDTH = 720
FRAME_HEIGHT = 1280
FRAME_ASPECT = FRAME_WIDTH / float(FRAME_HEIGHT)
FRAME_ASPECT_TOL = 0.005

FLAT_FRAME_MAX_SPAN = 20
ORANGE_BUTTON_MIN_ACTIVE_FRAC = 0.35
ORANGE_BUTTON_MIN_DIMMED_FRAC = 0.30

ORANGE_OPTION_ROI: tuple[int, int, int, int] = (210, 640, 335, 320)
UPPER_OPTION_LEFT_ROI: tuple[int, int, int, int] = (62, 682, 18, 32)

_MISSING = object()
_REJECTED_BOX_TYPES = (str, bytes, bytearray, memoryview, Mapping, set, frozenset)


class _EmptyMask:
    """stub-numpy 缺失 zeros 时的空掩码兜底，对齐 np.zeros((0, 0), dtype=bool) 的最小只读契约。"""

    size = 0
    shape = (0, 0)
    ndim = 2

    def sum(self) -> int:
        return 0

    def mean(self) -> float:
        return 0.0

    def any(self) -> bool:
        return False

    def all(self) -> bool:
        return True


_EMPTY_MASK = _EmptyMask()


def _active_numpy():
    """返回当前可用 numpy；导入期若绑定测试空桩且运行期 sys.modules 已恢复真实 numpy，自动切回真实模块。"""
    if isinstance(getattr(np, "ndarray", None), type):
        return np
    if np is _IMPORTED_NP:
        live = sys.modules.get("numpy")
        if live is not None and isinstance(getattr(live, "ndarray", None), type):
            return live
    return np


def _active_cv2():
    """返回当前可用 cv2；显式置 None 时保持降级，仅导入期绑定空桩且运行期已恢复时切回真实模块。"""
    if cv2 is None:
        return None
    if hasattr(cv2, "resize"):
        return cv2
    if cv2 is _IMPORTED_CV2:
        live = sys.modules.get("cv2")
        if live is not None and hasattr(live, "resize"):
            return live
    return cv2


def _ndarray_type(np_mod=None) -> Optional[type]:
    mod = _active_numpy() if np_mod is None else np_mod
    ndarray_cls = getattr(mod, "ndarray", None)
    return ndarray_cls if isinstance(ndarray_cls, type) else None


def is_ndarray(obj, np_mod=None) -> bool:
    """安全判断对象是否为 numpy.ndarray，兼容无 ndarray 属性的 stub-numpy。"""
    ndarray_cls = _ndarray_type(np_mod)
    return ndarray_cls is not None and isinstance(obj, ndarray_cls)


def _to_finite_int(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    np_bool = getattr(_active_numpy(), "bool_", None)
    if isinstance(np_bool, type) and isinstance(value, np_bool):
        return None
    if not isinstance(value, numbers.Real):
        return None
    if isinstance(value, int):
        return int(value)
    try:
        fval = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(fval):
        return None
    return int(value)


def coerce_box4(box, *, require_positive: bool = True) -> Optional[tuple[int, int, int, int]]:
    """将 Rect/序列/一维 ndarray 规范为 (x, y, w, h) 四元整数元组（兼容无 __len__ 的 maa.define.Rect）。"""
    if box is None or isinstance(box, _REJECTED_BOX_TYPES):
        return None
    if is_ndarray(box) and box.ndim != 1:
        return None

    x_attr = getattr(box, "x", _MISSING)
    y_attr = getattr(box, "y", _MISSING)
    w_attr = getattr(box, "w", _MISSING)
    h_attr = getattr(box, "h", _MISSING)
    if x_attr is not _MISSING and y_attr is not _MISSING and w_attr is not _MISSING and h_attr is not _MISSING:
        raw = (x_attr, y_attr, w_attr, h_attr)
    else:
        try:
            raw = tuple(itertools.islice(box, 5))
        except TypeError:
            return None
        if len(raw) != 4:
            return None

    x = _to_finite_int(raw[0])
    y = _to_finite_int(raw[1])
    w = _to_finite_int(raw[2])
    h = _to_finite_int(raw[3])
    if x is None or y is None or w is None or h is None:
        return None
    if require_positive and (w <= 0 or h <= 0):
        return None
    return (x, y, w, h)


def coerce_coords(box, *, min_len: int = 2) -> Optional[tuple[int, ...]]:
    """将 Rect/点/序列/一维 ndarray 规范为至少 min_len 项的整数坐标元组（兼容无 __len__ 的 Rect）。"""
    if box is None or isinstance(box, _REJECTED_BOX_TYPES):
        return None
    if isinstance(min_len, bool) or not isinstance(min_len, int) or min_len < 1:
        return None
    if is_ndarray(box) and box.ndim != 1:
        return None

    x_attr = getattr(box, "x", _MISSING)
    y_attr = getattr(box, "y", _MISSING)
    w_attr = getattr(box, "w", _MISSING)
    h_attr = getattr(box, "h", _MISSING)
    if x_attr is not _MISSING and y_attr is not _MISSING and w_attr is not _MISSING and h_attr is not _MISSING:
        raw = (x_attr, y_attr, w_attr, h_attr)
    else:
        cap = max(4, min_len)
        try:
            raw = tuple(itertools.islice(box, cap + 1))
        except TypeError:
            if x_attr is not _MISSING and y_attr is not _MISSING:
                raw = (x_attr, y_attr)
            else:
                return None
        if len(raw) > cap:
            return None

    if len(raw) < min_len:
        return None
    out: list[int] = []
    for item in raw:
        val = _to_finite_int(item)
        if val is None:
            return None
        out.append(val)
    return tuple(out)


def normalize_720p(image) -> Optional[np.ndarray]:
    """将 9:16 竖屏图像归一化为 720×1280×3 BGR 数组；已是 720×1280 零拷贝直通，非法/非 9:16 返回 None。"""
    if not is_ndarray(image) or image.ndim != 3 or image.size == 0:
        return None
    height, width, channels = int(image.shape[0]), int(image.shape[1]), int(image.shape[2])
    if height <= 0 or width <= 0 or channels < 3:
        return None
    if width == FRAME_WIDTH and height == FRAME_HEIGHT:
        return image[:, :, :3]
    if abs(width / float(height) - FRAME_ASPECT) > FRAME_ASPECT_TOL:
        return None
    cv2_mod = _active_cv2()
    if cv2_mod is None or not hasattr(cv2_mod, "resize"):
        return None
    try:
        return cv2_mod.resize(image[:, :, :3], (FRAME_WIDTH, FRAME_HEIGHT))
    except Exception:  # pylint: disable=broad-except
        return None


def _subsample_bgr(image: np.ndarray) -> np.ndarray:
    height, width = int(image.shape[0]), int(image.shape[1])
    sy = max(1, height // 160)
    sx = max(1, width // 90)
    return image[::sy, ::sx, :3]


def is_flat_transition_frame(image, *, max_span: int = FLAT_FRAME_MAX_SPAN) -> bool:
    """检测全黑、全白、纯色加载或近均匀淡入淡出过渡帧（子采样逐通道 p99 - p01 <= max_span）。"""
    np_mod = _active_numpy()
    if not is_ndarray(image, np_mod) or image.ndim != 3 or image.shape[2] < 3 or image.size == 0:
        return False
    if max_span < 0:
        return False
    sample = _subsample_bgr(image)
    if sample.size == 0:
        return False
    flat = sample.reshape(-1, 3).astype(np_mod.float32)
    q = np_mod.percentile(flat, (1.0, 99.0), axis=0)
    span = float(np_mod.max(q[1] - q[0]))
    return bool(span <= float(max_span))


def _patch_matches_flat_frame(frame: np.ndarray, patch: np.ndarray, *, max_span: int = FLAT_FRAME_MAX_SPAN) -> bool:
    """区分真正无按钮的纯色过渡帧（含全屏橙色 NOW LOADING）与纯色背景上绘有单个按钮的合成帧。"""
    if not is_flat_transition_frame(frame, max_span=max_span):
        return False
    np_mod = _active_numpy()
    sample = _subsample_bgr(frame).reshape(-1, 3)
    frame_med = np_mod.median(sample, axis=0)
    patch_med = np_mod.median(patch.reshape(-1, 3), axis=0)
    return bool(float(np_mod.max(np_mod.abs(patch_med - frame_med))) <= float(max_span))


def _extract_box_patch(frame: np.ndarray, box, *, inset: bool = True) -> Optional[np.ndarray]:
    parsed = coerce_box4(box, require_positive=True)
    if parsed is None:
        return None
    x, y, w, h = parsed
    ix = min(8, w // 8) if inset else 0
    iy = min(4, h // 6) if inset else 0
    height, width = int(frame.shape[0]), int(frame.shape[1])
    x0 = max(0, x + ix)
    y0 = max(0, y + iy)
    x1 = min(width, x + w - ix)
    y1 = min(height, y + h - iy)
    if x1 <= x0 or y1 <= y0:
        return None
    patch = frame[y0:y1, x0:x1, :3]
    return patch if patch.size > 0 else None


def is_bright_orange_mask(patch_bgr: np.ndarray) -> np.ndarray:
    """亮橙启用态主按钮像素掩码（BGR -> bool 2D 掩码，int32 防无符号下溢）。"""
    np_mod = _active_numpy()
    if not is_ndarray(patch_bgr, np_mod) or patch_bgr.ndim != 3 or patch_bgr.shape[2] < 3 or patch_bgr.size == 0:
        zeros_fn = getattr(np_mod, "zeros", None)
        return zeros_fn((0, 0), dtype=bool) if callable(zeros_fn) else _EMPTY_MASK
    p = patch_bgr[:, :, :3].astype(np_mod.int32)
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    return (r >= 220) & (g >= 90) & (g <= 195) & (b <= 110) & ((r - b) >= 120)


def classify_orange_button_state(
    image,
    box,
    *,
    inset: bool = True,
    min_active_frac: float = ORANGE_BUTTON_MIN_ACTIVE_FRAC,
    min_dimmed_frac: float = ORANGE_BUTTON_MIN_DIMMED_FRAC,
) -> str:
    """统一分类橙色主按钮状态：ready | dimmed | gray | inactive | unknown。"""
    np_mod = _active_numpy()
    if not is_ndarray(image, np_mod):
        return "unknown"
    frame = normalize_720p(image)
    if frame is None:
        return "inactive"
    patch = _extract_box_patch(frame, box, inset=inset)
    if patch is None:
        return "inactive"
    if _patch_matches_flat_frame(frame, patch):
        return "inactive"

    active = is_bright_orange_mask(patch)
    if float(active.mean()) >= float(min_active_frac):
        return "ready"

    p = patch.astype(np_mod.int32)
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    dimmed = (
        (r >= 155)
        & (r < 220)
        & (g >= 65)
        & (g <= 175)
        & (b <= 115)
        & ((r - g) >= 20)
        & ((r - b) >= 45)
    )
    if float(dimmed.mean()) >= float(min_dimmed_frac):
        return "dimmed"

    sat = p.max(axis=2) - p.min(axis=2)
    gray = (
        (r >= 90)
        & (r <= 215)
        & (g >= 90)
        & (g <= 215)
        & (b >= 90)
        & (b <= 215)
        & (sat <= 25)
    )
    if float((dimmed | gray).mean()) >= float(min_dimmed_frac):
        return "gray"
    return "inactive"


def is_bright_orange_button_enabled(
    image,
    box,
    *,
    inset: bool = True,
    min_active_frac: float = ORANGE_BUTTON_MIN_ACTIVE_FRAC,
) -> bool:
    """校验主按钮是否处于亮橙可点击态（拒绝压暗橙、灰显、平帧与非 9:16 截图）。"""
    return classify_orange_button_state(image, box, inset=inset, min_active_frac=min_active_frac) == "ready"


def is_retry_button_enabled(
    image,
    box,
    *,
    inset: bool = True,
    allow_white: bool = True,
    min_color_frac: float = ORANGE_BUTTON_MIN_ACTIVE_FRAC,
    min_white_frac: float = 0.45,
) -> bool:
    """校验再挑战/重试按钮是否处于启用态（接受亮橙、亮青/蓝绿或亮白胶囊，拒绝平帧/暗橙/米黄/黄绿/置灰）。"""
    np_mod = _active_numpy()
    if not is_ndarray(image, np_mod):
        return False
    frame = normalize_720p(image)
    if frame is None:
        return False
    patch = _extract_box_patch(frame, box, inset=inset)
    if patch is None:
        return False
    if _patch_matches_flat_frame(frame, patch):
        return False

    if float(is_bright_orange_mask(patch).mean()) >= float(min_color_frac):
        return True

    p = patch.astype(np_mod.int32)
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    bright_cyan = (b >= 190) & (g >= 165) & (r <= 120) & ((b - r) >= 90) & ((g - r) >= 60)
    if float(bright_cyan.mean()) >= float(min_color_frac):
        return True

    if allow_white:
        sat = p.max(axis=2) - p.min(axis=2)
        bright_white = (r >= 220) & (g >= 220) & (b >= 220) & (sat <= 22)
        if float(bright_white.mean()) >= float(min_white_frac):
            return True

    return False


def _orange_option_row_mask(patch_bgr: np.ndarray) -> np.ndarray:
    """外出/通用选项高亮橙条像素掩码（抗 0.80x 轻暗且排斥纯黄/米白）。"""
    np_mod = _active_numpy()
    p = patch_bgr[:, :, :3].astype(np_mod.int32)
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    return (r >= 200) & (g >= 90) & (g <= 195) & (b <= 110) & ((r - g) >= 35) & ((r - b) >= 100)


def detect_orange_option_bands(
    image,
    *,
    roi: tuple[int, int, int, int] = ORANGE_OPTION_ROI,
    min_row_frac: float = 0.50,
    min_half_frac: float = 0.30,
    min_height: int = 55,
    max_height: int = 100,
) -> list[tuple[int, int, int, int]]:
    """在 720×1280 选项区定位整行橙色已选条（兼容 0.80x 轻暗与长白字，排除单侧误斑与纯色平帧）。"""
    frame = normalize_720p(image)
    if frame is None or is_flat_transition_frame(frame):
        return []
    parsed_roi = coerce_box4(roi, require_positive=True)
    if parsed_roi is None:
        return []
    rx, ry, rw, rh = parsed_roi
    x0, y0 = max(0, rx), max(0, ry)
    x1, y1 = min(FRAME_WIDTH, rx + rw), min(FRAME_HEIGHT, ry + rh)
    if x1 <= x0 or y1 <= y0:
        return []
    np_mod = _active_numpy()
    pixels = frame[y0:y1, x0:x1, :3]
    mask = _orange_option_row_mask(pixels)
    active = mask.mean(axis=1) >= float(min_row_frac)
    edges = np_mod.diff(np_mod.r_[False, active, False].astype(np_mod.int8))
    bands: list[tuple[int, int, int, int]] = []
    mid = max(1, mask.shape[1] // 2)
    for top, bottom in zip(np_mod.flatnonzero(edges == 1), np_mod.flatnonzero(edges == -1)):
        height = int(bottom - top)
        if not (min_height <= height <= max_height):
            continue
        seg = mask[int(top) : int(bottom)]
        if float(seg[:, :mid].mean()) < float(min_half_frac) or float(seg[:, mid:].mean()) < float(min_half_frac):
            continue
        bands.append((52, y0 + int(top), 616, height))
    return bands


def is_row_orange_selected(image, box, *, min_frac: float = 0.50) -> bool:
    """判断单个选项行是否处于整行橙色已选预览态。"""
    frame = normalize_720p(image)
    parsed = coerce_box4(box, require_positive=True)
    if frame is None or is_flat_transition_frame(frame) or parsed is None:
        return False
    _x, y, _w, h = parsed
    if h <= 24:
        return False
    y0, y1 = max(0, y + 12), min(FRAME_HEIGHT, y + h - 12)
    if y1 <= y0:
        return False
    band = frame[y0:y1, 210:545, :3]
    if band.size == 0:
        return False
    mask = _orange_option_row_mask(band)
    mid = max(1, mask.shape[1] // 2)
    return bool(
        float(mask.mean()) >= float(min_frac)
        and float(mask[:, :mid].mean()) >= 0.30
        and float(mask[:, mid:].mean()) >= 0.30
    )


def has_upper_option_slot(
    image,
    *,
    left_roi: tuple[int, int, int, int] = UPPER_OPTION_LEFT_ROI,
    min_bright: int = 165,
    max_sat: int = 30,
) -> bool:
    """检测 3 选项布局顶部行槽位是否存在（抗 0.80x 轻暗，用横条连续性排斥左侧白衣与纯白平帧）。"""
    frame = normalize_720p(image)
    if frame is None or is_flat_transition_frame(frame):
        return False

    if any((b[1] + b[3] / 2.0) < 750.0 for b in detect_orange_option_bands(frame)):
        return True

    parsed_roi = coerce_box4(left_roi, require_positive=True)
    if parsed_roi is None:
        return False
    lx, ly, lw, lh = parsed_roi
    y0, y1 = max(0, ly), min(FRAME_HEIGHT, ly + lh)
    x0, x1 = max(0, lx), min(FRAME_WIDTH, lx + lw)
    if y1 <= y0 or x1 <= x0:
        return False

    np_mod = _active_numpy()

    def _neutral_bright(patch: np.ndarray) -> tuple[float, float]:
        p = patch.astype(np_mod.int32)
        cmin = p.min(axis=2)
        cmax = p.max(axis=2)
        ok = (cmin >= int(min_bright)) & ((cmax - cmin) <= int(max_sat))
        luma = 0.114 * p[:, :, 0] + 0.587 * p[:, :, 1] + 0.299 * p[:, :, 2]
        return float(ok.mean()), float(luma.mean())

    left_frac, left_luma = _neutral_bright(frame[y0:y1, x0:x1, :3])
    if left_frac < 0.80:
        return False

    # 同步校验同行主体跨度 [120:600] 与右侧区 [540:605] 维持同亮度白/浅灰底，防白衣局部透白误判。
    body_frac, _ = _neutral_bright(frame[y0:y1, 120:600, :3])
    right_frac, right_luma = _neutral_bright(frame[y0:y1, 540:605, :3])
    if body_frac < 0.45 or right_frac < 0.65:
        return False
    return bool(abs(left_luma - right_luma) <= 35.0)


def is_card_orange_selected(
    image,
    box,
    *,
    min_corner_pixels: int = 35,
    min_corners: int = 4,
) -> bool:
    """校验卡格四外角是否存在橙色选中框（720p 归一、抗 0.80x 轻暗、排斥卡内图案/纯黄/纯白渗色）。"""
    frame = normalize_720p(image)
    parsed = coerce_box4(box, require_positive=True)
    if frame is None or parsed is None:
        return False
    np_mod = _active_numpy()
    if is_flat_transition_frame(frame):
        # 允许纯色合成底图上仅绘四角橙框的测试帧，同时拦截全屏橙色 NOW LOADING 等真平帧。
        frame_med = np_mod.median(_subsample_bgr(frame).reshape(-1, 3), axis=0).astype(np_mod.int32)
        fb, fg, fr = int(frame_med[0]), int(frame_med[1]), int(frame_med[2])
        if fr >= 195 and 80 <= fg <= 195 and fb <= 125 and (fr - fg) >= 45 and (fr - fb) >= 85 and (fg - fb) >= 20:
            return False
    x, y, width, height = parsed
    if min(width, height) < 30:
        return False

    required = max(1, min(4, int(min_corners)))
    matched_corners = 0
    for corner_x, corner_y in ((x, y), (x + width, y), (x, y + height), (x + width, y + height)):
        left, top = corner_x - 14, corner_y - 14
        right, bottom = corner_x + 20, corner_y + 20
        if left < 0 or top < 0 or right > FRAME_WIDTH or bottom > FRAME_HEIGHT:
            continue
        crop = frame[top:bottom, left:right, :3].astype(np_mod.int32)
        rows, cols = np_mod.ogrid[top:bottom, left:right]
        outside = (cols < x + 2) | (cols >= x + width - 2) | (rows < y + 2) | (rows >= y + height - 2)
        b, g, r = crop[..., 0], crop[..., 1], crop[..., 2]
        orange = (
            (r >= 195)
            & (g >= 80)
            & (g <= 195)
            & (b <= 125)
            & ((r - g) >= 45)
            & ((r - b) >= 85)
            & ((g - b) >= 20)
        )
        if int(np_mod.count_nonzero(orange & outside)) >= int(min_corner_pixels):
            matched_corners += 1
    return matched_corners >= required
