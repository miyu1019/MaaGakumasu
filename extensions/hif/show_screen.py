"""Screen rules for HIF shows (Live/ED) whose emulator failed to rotate to landscape."""
try:
    import cv2
except Exception:  # pragma: no cover - 兼容 stub_numpy 等轻量测试加载
    cv2 = None
import numpy as np

# 未转横屏时按 9:16 归一到 720x1280：演出横带在 y=487..793，y≈300/960 有控件行；黑区避开控件行，横带取内缩。
BLACK_ROWS = ((0, 280), (345, 470), (810, 940), (990, 1280))
LETTERBOX_OUTER_ROWS = ((474, 484), (796, 806))
LETTERBOX_INNER_TOP = (487, 512)
LETTERBOX_INNER_BOTTOM = (768, 793)
BAND_ROWS = (505, 775)
BLACK_LEVEL = 24
BLACK_RATIO = 0.995
OUTER_BLACK_RATIO = 0.98
BAND_RATIO = 0.25
EDGE_MIN_RATIO = 0.12
EDGE_STRONG_RATIO = 0.20
FLANK_WIDTH = 90
FLANK_RATIO = 0.15
_PORTRAIT_ASPECT = 1280.0 / 720.0
_ASPECT_TOL = 0.03


def _normalize_portrait_720p(image):
    if image is None or getattr(image, "ndim", 0) != 3:
        return None
    height, width = int(image.shape[0]), int(image.shape[1])
    if image.shape[2] < 3 or height <= width or height < 320 or width < 180:
        return None
    if abs((height / float(width)) - _PORTRAIT_ASPECT) > _ASPECT_TOL:
        return None
    bgr = image[:, :, :3]
    if height == 1280 and width == 720:
        return bgr
    if cv2 is None or not hasattr(cv2, "resize"):
        return None
    return cv2.resize(bgr, (720, 1280), interpolation=cv2.INTER_AREA)


def unrotated_show(image) -> bool:
    """竖屏 9:16 截图里出现上下纯黑、y≈487/793 满宽横带边界且中间非黑时，判定为未旋转演出画面。"""
    frame = _normalize_portrait_720p(image)
    if frame is None:
        return False
    lit = frame.max(axis=2) > BLACK_LEVEL
    if any(1.0 - float(lit[top:bottom].mean()) < BLACK_RATIO for top, bottom in BLACK_ROWS):
        return False
    if any(1.0 - float(lit[top:bottom].mean()) < OUTER_BLACK_RATIO for top, bottom in LETTERBOX_OUTER_ROWS):
        return False
    top, bottom = BAND_ROWS
    if float(lit[top:bottom].mean()) < BAND_RATIO:
        return False
    edge_top = float(lit[LETTERBOX_INNER_TOP[0]:LETTERBOX_INNER_TOP[1]].mean())
    edge_bottom = float(lit[LETTERBOX_INNER_BOTTOM[0]:LETTERBOX_INNER_BOTTOM[1]].mean())
    if min(edge_top, edge_bottom) < EDGE_MIN_RATIO or max(edge_top, edge_bottom) < EDGE_STRONG_RATIO:
        return False
    if (
        float(lit[top:bottom, :FLANK_WIDTH].mean()) < FLANK_RATIO
        or float(lit[top:bottom, -FLANK_WIDTH:].mean()) < FLANK_RATIO
    ):
        return False
    return True
