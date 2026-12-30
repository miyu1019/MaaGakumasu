"""HIF 战斗单帧感知引擎（纯 cv2 + numpy，零 maa 导入）。"""
from __future__ import annotations

import json
import time
import unicodedata
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import cv2
import numpy as np

from extensions.hif import battle_vision, card_fallback
from extensions.hif.ui_vision import coerce_box4

from .gallery import (
    LiveDeckArtGallery,
    extract_safe_art_feature,
    get_task_live_gallery,
)
from .hud_fast import FastHudReader
from .models import (
    CardNameRecDecoder,
    CardsYoloDetector,
    resolve_catalog_root,
    resolve_resource_root,
)
from .settle import check_canonical_rest_geometry
from .types import BattleFrameState, BoxXYWH, FastFrameMetrics, HandCardState, HudState

# 720x1280 基准 ROI 与半分辨率模板阈值
SKIP_ROUND_ROI = (590, 720, 130, 120)
SKIP_ROUND_TEMPLATES = (
    "hif/produce/skip_round_3.png",
    "hif/produce/skip_round_2.png",
    "hif/produce/skip_round_1.png",
    "produce/skip_round.png",
)
SKIP_ROUND_HALF_THRESHOLD = 0.72
SKIP_BRIGHT_MIN_P75 = 215.0
SKIP_BRIGHT_MIN_RATIO = 0.45

BATTLE_END_ROI = (180, 1030, 400, 180)
BATTLE_END_TEMPLATE = "hif/produce/hif_result_next.png"
BATTLE_END_HALF_THRESHOLD = 0.72

MOVE_CARDS_ROI = (0, 90, 720, 400)
MOVE_CARDS_TEMPLATE = "produce/choose_move_cards.png"
MOVE_CARDS_HALF_THRESHOLD = 0.62

# 720x1280 饮料详情取消钮与配对亮橙「使う」钮 ROI (x0, y0, x1, y1)
DRINK_DETAIL_CANCEL_BOX = (115, 1145, 315, 1215)
DRINK_DETAIL_USE_BOX = (405, 1145, 605, 1215)
DRINK_DETAIL_WHITE_MIN_CH = 195
DRINK_DETAIL_WHITE_MAX_SAT = 28
DRINK_DETAIL_WHITE_MIN_RATIO = 0.40
DRINK_DETAIL_CANCEL_INK_MAX_CH = 135
DRINK_DETAIL_CANCEL_INK_MIN_PX = 60
DRINK_DETAIL_USE_ORANGE_MIN_RATIO = 0.35
DRINK_DETAIL_USE_WHITE_MIN_PX = 40
DRINK_DETAIL_BORDER_MIN_LUMA_DIFF = 25.0

# 720x1280 切片 (y0, y1, x0, x1)：舞台心跳（中心+顶/右外围避卡详情遮挡）、手牌名条区与白闪检测带
STAGE_HEARTBEAT_SLICE = (220, 700, 150, 580)
STAGE_HEARTBEAT_TOP_SLICE = (155, 245, 150, 580)
STAGE_HEARTBEAT_RIGHT_SLICE = (250, 700, 635, 715)
STAGE_HEARTBEAT_SLICES = (
    STAGE_HEARTBEAT_SLICE,
    STAGE_HEARTBEAT_TOP_SLICE,
    STAGE_HEARTBEAT_RIGHT_SLICE,
)
NAME_BAR_SLICE = (1104, 1130, 20, 700)
FLASH_BAND_SLICE = (930, 1060, 20, 700)
FLASH_BAND_MIN_RATIO = 0.92
FLASH_BAND_MAX_SAT = 25
BAR_PRIMARY_MIN_PX = 1500
BAR_LOW_MASK_MIN_PX = 1000
BAR_SEG_MIN_WIDTH = 85
BAR_SEG_INSET_PX = 8
BAR_SEG_TOP_MIN_FRAC = 0.45
BAR_SEG_MIN_INK_PX = 25
BAR_SEG_INK_MAX_CH = 120
BAR_SEG_REL_INK_CONTRAST = 35
BAR_SEG_SURROUND_CONTRAST = 45
_BAR_DILATE_KERNEL = np.ones((3, 9), dtype=np.uint8)

# 720x1280 链式得分爆发数字区与左侧 Buff 触发浮标区 (y0, y1, x0, x1)
SCORE_BURST_SLICE = (155, 285, 105, 575)
SIDEBAR_POPUP_SLICE = (250, 740, 82, 220)
_SCORE_BURST_DILATE_KERNEL = np.ones((7, 7), dtype=np.uint8)
_POPUP_TEXT_DILATE_KERNEL = np.ones((5, 5), dtype=np.uint8)

CARD_Y_MIN = 840
CARD_Y_MAX = 1000
USELESS_SUPPRESS_MIN_SCORE = 0.80
USELESS_SUPPRESS_MARGIN = 0.15
USELESS_SUPPRESS_MIN_IOU = 0.65
USELESS_SUPPRESS_MAX_DX = 25
HAND_UNCLIPPED_MIN_WIDTH = 175
CLIPPED_NAME_MIN_WIDTH = 36
BLUE_PLUS_MIN_PIXELS = 18
ART_MIN_SPATIAL_STD = 5.0
SHORT_NAME_REC_MIN_CHAR_PROB = 0.80
SHORT_NAME_REC_MIN_MEAN_PROB = 0.90


@dataclass(frozen=True)
class _ExtendedFastFrameMetrics(FastFrameMetrics):
    """兼容 FastFrameMetrics 的扩展快检结果，透传链式得分环/左侧触发浮标状态。"""

    score_animating: bool = False

    def to_dict(self) -> dict[str, Any]:
        out = super().to_dict()
        out["score_animating"] = self.score_animating
        return out


@dataclass(frozen=True)
class ActionGateMetrics:
    """同回合连打输入锁轻量视觉门禁结果（门禁 A 青蓝再动横幅 + 门禁 B 顶分白字跳分/链式触发动画）。"""

    extra_play_banner: bool = False
    extra_play_banner_ratio: float = 0.0
    score_jumping: bool = False
    score_iou: float = 1.0
    score_mad: float = 0.0
    score_animating: bool = False
    elapsed_ms: float = 0.0


def _detect_score_burst_digits(frame: np.ndarray) -> bool:
    """检测中上部爆发得分大白字（粗深描边白字连通域，抗选卡预览彩虹胶囊与白闪误触）。"""
    sy0, sy1, sx0, sx1 = SCORE_BURST_SLICE
    sr = frame[sy0:sy1, sx0:sx1, :3]
    b, g, r = sr[:, :, 0], sr[:, :, 1], sr[:, :, 2]
    mn = np.minimum(np.minimum(b, g), r)
    mx = np.maximum(np.maximum(b, g), r)
    wmask = (mn >= 190) & ((mx - mn) <= 32)
    w_px = int(np.count_nonzero(wmask))
    if w_px < 600 or w_px > int(wmask.size * 0.65):
        return False
    luma = (b.astype(np.uint16) + g.astype(np.uint16) + r.astype(np.uint16)) // 3
    n, labels, stats, _ = cv2.connectedComponentsWithStats(wmask.astype(np.uint8))
    outlined = 0
    semi = 0
    sh, sw = sr.shape[:2]
    for idx in range(1, n):
        cw = int(stats[idx, cv2.CC_STAT_WIDTH])
        ch = int(stats[idx, cv2.CC_STAT_HEIGHT])
        area = int(stats[idx, cv2.CC_STAT_AREA])
        if not (32 <= ch <= 96 and 10 <= cw <= 95 and area >= 260):
            continue
        cx = int(stats[idx, cv2.CC_STAT_LEFT])
        cy = int(stats[idx, cv2.CC_STAT_TOP])
        y0, y1 = max(0, cy - 4), min(sh, cy + ch + 4)
        x0, x1 = max(0, cx - 4), min(sw, cx + cw + 4)
        sub_m = labels[y0:y1, x0:x1] == idx
        sub_dil = cv2.dilate(sub_m.astype(np.uint8), _SCORE_BURST_DILATE_KERNEL) > 0
        sub_bdr = sub_dil & (~sub_m)
        if not sub_bdr.any():
            continue
        sub_luma = luma[y0:y1, x0:x1]
        bdr_vals = sub_luma[sub_bdr]
        dark_frac = float(np.count_nonzero(bdr_vals <= 115)) / float(bdr_vals.size)
        inner_mean = float(sub_luma[sub_m].mean())
        bdr_p25 = float(np.percentile(bdr_vals, 25))
        if dark_frac >= 0.40 and (inner_mean - bdr_p25) >= 85.0:
            outlined += 1
            if outlined >= 2:
                return True
        elif dark_frac >= 0.25 and (inner_mean - bdr_p25) >= 65.0:
            semi += 1
            if outlined >= 1 and semi >= 1:
                return True
    return False


def _detect_sidebar_trigger_popup(frame: np.ndarray) -> bool:
    """检测左侧 Buff 栏右侧弹出的金色光晕触发名（如「脚光+」「好調」「メモリーアビリティ」）。"""
    py0, py1, px0, px1 = SIDEBAR_POPUP_SLICE
    pr = frame[py0:py1, px0:px1, :3]
    b = pr[:, :, 0].astype(np.int16)
    g = pr[:, :, 1].astype(np.int16)
    r = pr[:, :, 2].astype(np.int16)
    gold = (r >= 185) & (g >= 150) & (b <= 155) & ((r - b) >= 48) & ((g - b) >= 32)
    row_gold = gold.sum(axis=1)
    if int(row_gold.sum()) < 180:
        return False
    conv = np.convolve(row_gold, np.ones(42, dtype=np.int32), mode="valid")
    if int(conv.max()) < 180:
        return False

    # 遍历多个局部峰值带，防止金发高光占据单一 argmax 而漏检下方触发浮标。
    cand_ys = np.flatnonzero(conv >= 180)
    last_checked = -99
    w_all = None
    d_all = None
    for y_idx in cand_ys:
        yi = int(y_idx)
        if yi - last_checked < 14:
            continue
        hi = min(len(conv), yi + 22)
        peak = yi + int(np.argmax(conv[yi:hi]))
        last_checked = peak
        if int(gold[peak : peak + 42].any(axis=0).sum()) < 32:
            continue
        if w_all is None:
            mn_all = np.minimum(np.minimum(pr[:, :, 0], pr[:, :, 1]), pr[:, :, 2])
            mx_all = np.maximum(np.maximum(pr[:, :, 0], pr[:, :, 1]), pr[:, :, 2])
            w_all = (mn_all >= 210) & ((mx_all - mn_all) <= 35)
            d_all = mx_all <= 125
        w_txt = w_all[peak : peak + 42]
        if int(np.count_nonzero(w_txt)) < 160:
            continue
        d_ink = d_all[peak : peak + 42]
        wdil = cv2.dilate(w_txt.astype(np.uint8), _POPUP_TEXT_DILATE_KERNEL) > 0
        bdr_dark = d_ink & wdil & (~w_txt)
        # 要求右侧 x>=100（col>=18）仍有描边白字，避免把常规 Buff 左侧数字与金发背景误判。
        if int(np.count_nonzero(bdr_dark)) >= 100 and int(np.count_nonzero(bdr_dark[:, 18:])) >= 65:
            return True
    return False


def detect_post_play_score_animation(frame: np.ndarray) -> bool:
    """单帧检测链式得分爆发大白字或左侧 Buff 触发浮标动画（仅 720x1280 有效）。"""
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[:2] != (1280, 720):
        return False
    return _detect_score_burst_digits(frame) or _detect_sidebar_trigger_popup(frame)


def probe_action_gates(
    frame: np.ndarray,
    prev_frame: Optional[np.ndarray] = None,
) -> ActionGateMetrics:
    """单帧低开销检测青蓝再动横幅（A）、顶部总分白字跳分与链式分环/浮标动画（B）。"""
    t0 = time.perf_counter()
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[:2] != (1280, 720):
        return ActionGateMetrics(elapsed_ms=(time.perf_counter() - t0) * 1000.0)
    banner_ratio = battle_vision.measure_extra_play_banner_ratio(frame)
    banner = banner_ratio >= battle_vision.EXTRA_PLAY_BANNER_MIN_RATIO
    jumping, score_iou, score_mad = battle_vision.measure_top_score_stability(frame, prev_frame)
    score_animating = detect_post_play_score_animation(frame)
    return ActionGateMetrics(
        extra_play_banner=banner,
        extra_play_banner_ratio=banner_ratio,
        score_jumping=jumping,
        score_iou=score_iou,
        score_mad=score_mad,
        score_animating=score_animating,
        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
    )


def _extract_nameplate_bar_mask(
    b_min: np.ndarray,
    b_max: np.ndarray,
    b_sat: np.ndarray,
    *,
    min_ch_thr: int,
    max_sat: int,
    require_ink: bool,
    min_rel_ink_contrast: Optional[int] = None,
    above_luma: Optional[np.ndarray] = None,
    below_luma: Optional[np.ndarray] = None,
    min_surround_contrast: float = BAR_SEG_SURROUND_CONTRAST,
) -> np.ndarray:
    """从 NAME_BAR_SLICE 中仅保留具备真实卡铭牌矩形几何（底/顶白边、宽≥85px 内缩8px、暗墨或上下边界跳变）的水平段。"""
    h, w = b_min.shape
    out = np.zeros((h, w), dtype=bool)
    if h < 6 or w < BAR_SEG_MIN_WIDTH:
        return out
    raw = (b_min >= min_ch_thr) & (b_sat <= max_sat)
    # 铭牌底部白边（y=1126..1129）位于字迹基线下方且不受顶部定制绿光打断，作水平分段主干；再核验顶白边比例与内缩区暗墨。
    bot_ok = raw[-4:, :].sum(axis=0) >= 2
    if not bot_ok.any():
        return out
    top_ok = raw[:2, :].any(axis=0)
    padded = np.empty(w + 2, dtype=np.int8)
    padded[0] = 0
    padded[-1] = 0
    padded[1:-1] = bot_ok
    diffs = np.diff(padded)
    starts = np.flatnonzero(diffs == 1)
    ends = np.flatnonzero(diffs == -1)
    for s, e in zip(starts, ends):
        if int(e - s) < BAR_SEG_MIN_WIDTH:
            continue
        ia = int(s) + BAR_SEG_INSET_PX
        ib = int(e) - BAR_SEG_INSET_PX
        if ib <= ia:
            continue
        if float(top_ok[ia:ib].mean()) < BAR_SEG_TOP_MIN_FRAC:
            continue
        if require_ink:
            if int((b_max[2:-4, ia:ib] < BAR_SEG_INK_MAX_CH).sum()) < BAR_SEG_MIN_INK_PX:
                continue
        elif min_rel_ink_contrast is not None:
            seg_p75 = float(np.percentile(b_min[:, ia:ib], 75))
            rel_ink = (seg_p75 - b_max[2:-4, ia:ib].astype(np.float32)) >= float(min_rel_ink_contrast)
            has_rel_ink = int(np.count_nonzero(rel_ink)) >= BAR_SEG_MIN_INK_PX
            has_bar_step = False
            if (
                not has_rel_ink
                and above_luma is not None
                and below_luma is not None
                and above_luma.shape[1] == w
                and below_luma.shape[1] == w
            ):
                above_med = float(np.median(above_luma[:, ia:ib]))
                below_med = float(np.median(below_luma[:, ia:ib]))
                has_bar_step = (
                    (seg_p75 - above_med) >= float(min_surround_contrast)
                    and (seg_p75 - below_med) >= float(min_surround_contrast)
                )
            if not (has_rel_ink or has_bar_step):
                continue
        out[:, ia:ib] = raw[:, ia:ib]
    return out


def compute_local_card_band_mad(
    frame_bgr: np.ndarray,
    prev_frame_bgr: np.ndarray,
    card_boxes: Sequence[Any],
) -> Optional[float]:
    """计算给定手牌框内名条带（IN_CARDS，内缩避开卡边光晕）的帧间 MAD，供 hand_moving 2.5s 兜底校验。"""
    if (
        not isinstance(frame_bgr, np.ndarray)
        or not isinstance(prev_frame_bgr, np.ndarray)
        or frame_bgr.ndim != 3
        or frame_bgr.shape[2] < 3
        or prev_frame_bgr.shape != frame_bgr.shape
        or not card_boxes
    ):
        return None
    img_h, img_w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
    by0, by1, bx0, bx1 = NAME_BAR_SLICE
    band_y0 = max(0, by0)
    band_y1 = min(img_h, by1)
    if band_y1 - band_y0 < 8:
        return None

    mask = np.zeros((band_y1 - band_y0, img_w), dtype=bool)
    for item in card_boxes:
        label = ""
        if isinstance(item, dict):
            parsed = coerce_box4(item.get("box"), require_positive=True)
            label = str(item.get("yolo_label") or item.get("label") or "")
        elif hasattr(item, "box"):
            parsed = coerce_box4(getattr(item, "box", None), require_positive=True)
            label = str(getattr(item, "yolo_label", None) or getattr(item, "label", None) or "")
        else:
            parsed = coerce_box4(item, require_positive=True)
            if parsed is None and isinstance(item, (tuple, list)) and len(item) == 2:
                parsed = coerce_box4(item[0], require_positive=True)
        if parsed is None:
            continue
        bx, by, bw, bh = parsed
        iy0 = max(band_y0, by)
        iy1 = min(band_y1, by + bh)
        if iy1 - iy0 < 8:
            continue
        # 推荐呼吸框（w>196）回收到规范 188px 卡体内并内缩 8px，避免外圈光晕污染卡内稳态。
        if label == "suggestions" or bw > 196:
            cx = bx + bw * 0.5
            ix0 = int(round(cx - 94.0)) + BAR_SEG_INSET_PX
            ix1 = int(round(cx + 94.0)) - BAR_SEG_INSET_PX
        else:
            ix0 = bx + BAR_SEG_INSET_PX
            ix1 = bx + bw - BAR_SEG_INSET_PX
        ix0 = max(bx0, ix0)
        ix1 = min(min(img_w, bx1), ix1)
        if ix1 - ix0 < 16:
            continue
        mask[iy0 - band_y0 : iy1 - band_y0, ix0:ix1] = True

    if not mask.any():
        return None
    cur_band = frame_bgr[band_y0:band_y1, :, :3]
    prv_band = prev_frame_bgr[band_y0:band_y1, :, :3]
    diff = cv2.absdiff(cur_band, prv_band)
    return float(diff[mask].mean())


def _has_art_spatial_texture(
    frame: np.ndarray,
    box: Sequence[int],
    *,
    yolo_label: Optional[str] = None,
) -> bool:
    # 过滤纯色/淡出帧，避免特征退化污染活卡库。
    parsed = coerce_box4(box, require_positive=True)
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3 or parsed is None:
        return False
    bx, by, bw, bh = parsed
    if yolo_label == "suggestions" or bw > 196 or bh > 258:
        cx, cy = bx + bw * 0.5, by + bh * 0.5
        bx, by, bw, bh = int(round(cx - 94.0)), int(round(cy - 125.0)), 188, 250
    img_h, img_w = int(frame.shape[0]), int(frame.shape[1])
    ax0, ay0 = bx - 1, by + 10
    ix0 = max(0, ax0 + int(round(190 * 0.22)))
    ix1 = min(img_w, ax0 + int(round(190 * 0.60)))
    iy0 = max(0, ay0 + int(round(190 * 0.25)))
    iy1 = min(img_h, ay0 + int(round(190 * 0.66)))
    if ix1 - ix0 < 16 or iy1 - iy0 < 16:
        return False
    patch = frame[iy0:iy1:2, ix0:ix1:2, :3].astype(np.float32)
    return float(patch.mean(axis=2).std()) >= ART_MIN_SPATIAL_STD


@lru_cache(maxsize=4)
def _load_half_templates(image_root_str: str) -> dict[str, tuple[np.ndarray, ...]]:
    root = Path(image_root_str)

    def load_half(rel_paths: Sequence[str]) -> tuple[np.ndarray, ...]:
        loaded: list[np.ndarray] = []
        for rel in rel_paths:
            path = root / rel
            if not path.is_file():
                continue
            im = cv2.imread(str(path))
            if im is None or im.shape[0] < 4 or im.shape[1] < 4:
                continue
            half = cv2.resize(im, (max(1, im.shape[1] // 2), max(1, im.shape[0] // 2)), interpolation=cv2.INTER_AREA)
            loaded.append(half)
        return tuple(loaded)

    return {
        "skip_round": load_half(SKIP_ROUND_TEMPLATES),
        "battle_end": load_half((BATTLE_END_TEMPLATE,)),
        "move_cards": load_half((MOVE_CARDS_TEMPLATE,)),
    }


@lru_cache(maxsize=4)
def _load_customizable_caps(catalog_dir_str: str) -> dict[int, int]:
    path = Path(catalog_dir_str) / "hif_customization_catalog.json"
    caps: dict[int, int] = {}
    if not path.is_file():
        return caps
    raw = json.loads(path.read_text(encoding="utf-8"))
    for card in raw.get("cards", []) if isinstance(raw, dict) else []:
        if not isinstance(card, dict) or card.get("id") is None:
            continue
        cid = int(card["id"])
        explicit = card.get("customizationLimit")
        if isinstance(explicit, int) and explicit > 0:
            caps[cid] = explicit
            continue
        rarity = str(card.get("rarity", "") or "").upper()
        src = str(card.get("sourceType", "") or "")
        if rarity == "SSR" or src == "pIdol":
            caps[cid] = 1
        elif rarity == "SR":
            caps[cid] = 2
        else:
            caps[cid] = 3
    return caps


def _half_res_template_match(
    image: np.ndarray,
    roi: tuple[int, int, int, int],
    templates: Sequence[np.ndarray],
    *,
    early_exit_threshold: Optional[float] = None,
) -> tuple[float, Optional[tuple[int, int, int, int]]]:
    if not templates:
        return 0.0, None
    x, y, w, h = roi
    crop = battle_vision._crop_bgr(image, (x, y, w, h))
    if crop is None:
        return 0.0, None
    half_roi = cv2.resize(crop, (max(1, w // 2), max(1, h // 2)), interpolation=cv2.INTER_AREA)
    best = 0.0
    best_box: Optional[tuple[int, int, int, int]] = None
    for tpl in templates:
        if tpl.shape[0] > half_roi.shape[0] or tpl.shape[1] > half_roi.shape[1]:
            continue
        res = cv2.matchTemplate(half_roi, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        score = float(max_val)
        if score > best:
            best = score
            mx, my = int(max_loc[0]) * 2, int(max_loc[1]) * 2
            mw, mh = int(tpl.shape[1]) * 2, int(tpl.shape[0]) * 2
            best_box = (x + mx, y + my, mw, mh)
            if early_exit_threshold is not None and best >= early_exit_threshold:
                break
    return best, best_box


def _half_res_template_score(
    image: np.ndarray,
    roi: tuple[int, int, int, int],
    templates: Sequence[np.ndarray],
    *,
    early_exit_threshold: Optional[float] = None,
) -> float:
    return _half_res_template_match(
        image,
        roi,
        templates,
        early_exit_threshold=early_exit_threshold,
    )[0]


def _is_matched_skip_patch_bright(
    image: np.ndarray,
    match_box: Optional[tuple[int, int, int, int]],
) -> bool:
    """校验命中的 SKIP 按钮亮度，防止 0.45x-0.85x 弹窗压暗下 TM_CCOEFF_NORMED 仍误报 skip_visible。"""
    if match_box is None:
        return False
    patch = battle_vision._crop_bgr(image, match_box)
    if patch is None or patch.size == 0:
        return False
    min_ch = patch.min(axis=2)
    return (
        float(np.percentile(min_ch, 75)) >= SKIP_BRIGHT_MIN_P75
        and float((min_ch >= 220).mean()) >= SKIP_BRIGHT_MIN_RATIO
    )


def _bright_orange_mask(patch_bgr: np.ndarray) -> np.ndarray:
    bv_fn = getattr(battle_vision, "is_bright_orange_mask", None)
    if callable(bv_fn):
        return bv_fn(patch_bgr)
    b = patch_bgr[:, :, 0].astype(np.int16)
    g = patch_bgr[:, :, 1].astype(np.int16)
    r = patch_bgr[:, :, 2].astype(np.int16)
    return (r >= 220) & (g >= 90) & (g <= 195) & (b <= 110) & ((r - b) >= 120)


def _fast_drink_detail_open(image: np.ndarray) -> bool:
    """结构化校验饮料详情弹窗：左白取消钮（含深色字迹）+ 右亮橙「使う」钮（含白字）+ 按钮外缘对比。"""
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[:2] != (1280, 720):
        return False
    cx0, cy0, cx1, cy1 = DRINK_DETAIL_CANCEL_BOX
    c_patch = image[cy0:cy1, cx0:cx1, :3]
    if c_patch.size == 0:
        return False
    c_min = np.minimum(np.minimum(c_patch[:, :, 0], c_patch[:, :, 1]), c_patch[:, :, 2])
    c_max = np.maximum(np.maximum(c_patch[:, :, 0], c_patch[:, :, 1]), c_patch[:, :, 2])
    white_ratio = float(((c_min >= DRINK_DETAIL_WHITE_MIN_CH) & ((c_max - c_min) <= DRINK_DETAIL_WHITE_MAX_SAT)).mean())
    if white_ratio < DRINK_DETAIL_WHITE_MIN_RATIO:
        return False

    c_in_max = c_max[10:-10, 10:-10]
    if c_in_max.size == 0:
        return False
    dark_px = int((c_in_max <= DRINK_DETAIL_CANCEL_INK_MAX_CH).sum())
    if dark_px < DRINK_DETAIL_CANCEL_INK_MIN_PX or dark_px > int(c_in_max.size * 0.55):
        return False

    ux0, uy0, ux1, uy1 = DRINK_DETAIL_USE_BOX
    u_patch = image[uy0:uy1, ux0:ux1, :3]
    if u_patch.size == 0:
        return False
    if float(_bright_orange_mask(u_patch).mean()) < DRINK_DETAIL_USE_ORANGE_MIN_RATIO:
        return False
    u_min = np.minimum(np.minimum(u_patch[:, :, 0], u_patch[:, :, 1]), u_patch[:, :, 2])
    u_max = np.maximum(np.maximum(u_patch[:, :, 0], u_patch[:, :, 1]), u_patch[:, :, 2])
    if int(((u_min >= 205) & ((u_max - u_min) <= 35)).sum()) < DRINK_DETAIL_USE_WHITE_MIN_PX:
        return False

    c_inner_luma = float(c_patch[10:-10, 10:-10].mean())
    gap_luma = float(image[1160:1200, 345:375, :3].mean())
    bot_luma = float(image[1220:1234, 130:300, :3].mean())
    return (c_inner_luma - min(gap_luma, bot_luma)) >= DRINK_DETAIL_BORDER_MIN_LUMA_DIFF


def _fast_card_detail_open(image: np.ndarray) -> bool:
    return battle_vision.panel_title_roi(image) is not None


def _box_iou(a: Sequence[int], b: Sequence[int]) -> float:
    pa = coerce_box4(a, require_positive=True)
    pb = coerce_box4(b, require_positive=True)
    if pa is None or pb is None:
        return 0.0
    ax0, ay0, aw, ah = pa
    bx0, by0, bw, bh = pb
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax0 + aw, bx0 + bw), min(ay0 + ah, by0 + bh)
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    union = aw * ah + bw * bh - inter
    return float(inter) / float(union) if union > 0 else 0.0


def _duplicate_box(box: Sequence[int], other: Sequence[int]) -> bool:
    pa = coerce_box4(box, require_positive=True)
    pb = coerce_box4(other, require_positive=True)
    if pa is None or pb is None:
        return False
    ax, ay, aw, ah = pa
    bx, by, bw, bh = pb
    area = aw * ah
    other_area = bw * bh
    ix0 = max(ax, bx)
    iy0 = max(ay, by)
    ix1 = min(ax + aw, bx + bw)
    iy1 = min(ay + ah, by + bh)
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    return inter >= min(area, other_area) * 0.50


def _valid_hand_detection(det: dict[str, Any]) -> bool:
    parsed = coerce_box4(det.get("box"), require_positive=True)
    if parsed is None:
        return False
    x, y, w, h = parsed
    return bool(
        float(det.get("score") or 0.0) >= 0.5
        and CARD_Y_MIN <= y <= CARD_Y_MAX
        and 0 <= x < 720
        and w >= 90
        and 180 <= h <= 330
        and y + h <= 1170
    )


def _canonicalize_hand_box(
    box: Sequence[int],
    *,
    yolo_label: Optional[str] = None,
) -> tuple[int, int, int, int]:
    parsed = coerce_box4(box, require_positive=False)
    bx, by, bw, bh = parsed if parsed is not None else (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    # 仅外扩呼吸框（w>196 或 h>258）回收至 188x250，防右截断 suggestions 左偏出卡。
    if bw > 196 or bh > 258:
        return battle_vision._canonical_hand_card_box(bx, by, bw, bh, yolo_label=yolo_label)
    return bx, by, bw, bh


def _detect_temp_support_blue_plus_unified(
    image: np.ndarray,
    box: Sequence[int],
    vis_right: int,
    *,
    yolo_label: Optional[str] = None,
    allow_clipped: bool = False,
) -> Optional[bool]:
    """统一临时支援蓝「+」检测：优先委托 battle_vision.detect_temp_support_blue_plus，否则启用亮度/白闪与垂直内缩兜底。"""
    parsed = coerce_box4(box, require_positive=True)
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3 or parsed is None:
        return None
    cbx, cby, cbw, cbh = _canonicalize_hand_box(parsed, yolo_label=yolo_label)
    if cbw <= 0 or cbh <= 0:
        return None
    eff_vis_right = min(int(vis_right), cbx + cbw)
    if not allow_clipped and eff_vis_right < cbx + cbw - 6:
        return None

    bv_fn = getattr(battle_vision, "detect_temp_support_blue_plus", None)
    if callable(bv_fn) and not allow_clipped:
        try:
            return bv_fn(image, [cbx, cby, cbw, cbh])
        except TypeError:
            pass

    if battle_vision.is_card_flashing(image, [cbx, cby, cbw, cbh], ratio=0.90):
        return None
    img_h, img_w = int(image.shape[0]), int(image.shape[1])
    bot = min(img_h, cby + cbh, 1134) if img_h >= 1134 else min(img_h, cby + cbh)
    x0 = max(0, cbx + 6)
    x1 = min(img_w, eff_vis_right - (4 if allow_clipped else 6))
    y0 = max(0, cby, bot - 24)
    y1 = max(0, bot - 6)
    if x1 - x0 < 30 or y1 - y0 < 8:
        return None
    strip = image[y0:y1, x0:x1, :3]
    if float(np.percentile(strip.min(axis=2), 75)) < 200.0:
        return None
    s16 = strip.astype(np.int16)
    b, g, r = s16[:, :, 0], s16[:, :, 1], s16[:, :, 2]
    blue_mask = (b - r >= 45) & (g - r >= 20) & (b >= 120)
    # 要求蓝像素位于深色卡名右半侧（避开左侧 Da 蓝色卡框渗入）。
    dark_cols = np.flatnonzero((strip.max(axis=2) < 120).any(axis=0))
    if dark_cols.size > 0:
        blue_mask[:, : int(dark_cols[0])] = False
    return int(np.count_nonzero(blue_mask)) >= BLUE_PLUS_MIN_PIXELS


def _detect_temp_support_blue_plus(
    image: np.ndarray,
    box: Sequence[int],
    vis_right: int,
    *,
    allow_clipped: bool = False,
    yolo_label: Optional[str] = None,
) -> Optional[bool]:
    """兼容旧签名的临时支援蓝「+」包装器（已委托至统一守卫实现）。"""
    return _detect_temp_support_blue_plus_unified(
        image,
        box,
        vis_right,
        yolo_label=yolo_label,
        allow_clipped=allow_clipped,
    )


def _nameplate_p75_and_partial_flash(
    image: np.ndarray,
    box: Sequence[int],
    vis_right: int,
    *,
    yolo_label: Optional[str] = None,
) -> tuple[float, bool]:
    cbx, cby, cbw, cbh = _canonicalize_hand_box(box, yolo_label=yolo_label)
    if cbw <= 0 or cbh <= 0:
        return 0.0, False
    img_h, img_w = int(image.shape[0]), int(image.shape[1])
    bot = min(img_h, cby + cbh, 1134) if img_h >= 1134 else min(img_h, cby + cbh)
    eff_vis_right = min(int(vis_right), cbx + cbw)
    x0, x1 = max(0, cbx + 6), min(img_w, eff_vis_right - 4)
    y0, y1 = max(0, cby, bot - 28), max(0, bot - 4)
    if x1 - x0 < 20 or y1 - y0 < 10:
        return 0.0, False
    npatch = image[y0:y1, x0:x1, :3]
    name_p75 = float(np.percentile(npatch.min(axis=2), 75))
    dark_ink = int((npatch.max(axis=2) < 120).sum())
    if dark_ink >= 20:
        return name_p75, False
    return name_p75, bool(
        battle_vision._is_card_flash_or_washed(image, cbx, cby, cbw, cbh, check_nameplate_washout=True)
    )


def _match_ocr_text_to_key(
    raw_text: str,
    *,
    catalog_keys: tuple[str, ...],
    clipped: bool,
    confidence: float,
) -> tuple[Optional[str], bool]:
    if not raw_text or not catalog_keys:
        return None, False
    compact = "".join(unicodedata.normalize("NFKC", raw_text).split())
    if not compact:
        return None, False

    key = card_fallback.match_card_name_tolerant(
        raw_text,
        catalog_keys,
        clipped=clipped,
        confidence=confidence,
        full_catalog_keys=catalog_keys,
    )
    if key is not None:
        return key, False

    # 右截断牌仅唯一前缀兜底，标 is_partial=True 禁入活卡库。
    if clipped and not compact.endswith("+"):
        for candidate_raw in (compact, compact[:-1] if len(compact) >= 4 else ""):
            folded = card_fallback.fold_card_ocr_confusables(candidate_raw)
            if len(folded) < 3:
                continue
            hits = [
                k for k in catalog_keys
                if card_fallback.fold_card_ocr_confusables(k).startswith(folded)
            ]
            if len(hits) == 1:
                return hits[0], True
    return None, False


class BattlePerceptionEngine:
    """单帧战斗感知引擎。"""

    def __init__(
        self,
        *,
        base_dir: Optional[str | Path] = None,
        yolo_detector: Optional[CardsYoloDetector] = None,
        rec_decoder: Optional[CardNameRecDecoder] = None,
        hud_reader: Optional[FastHudReader] = None,
        gallery: Optional[LiveDeckArtGallery] = None,
    ) -> None:
        self._base_dir = base_dir
        self._res_root = resolve_resource_root(base_dir)
        self._cat_root = resolve_catalog_root(base_dir)
        self._half_templates = _load_half_templates(str((self._res_root / "image").resolve()))
        self._custom_caps = _load_customizable_caps(str(self._cat_root.resolve()))
        self.yolo = yolo_detector if yolo_detector is not None else CardsYoloDetector(base_dir=base_dir)
        self.rec = rec_decoder if rec_decoder is not None else CardNameRecDecoder(base_dir=base_dir)
        self.hud_reader = hud_reader if hud_reader is not None else FastHudReader(
            base_dir=base_dir,
            rec_decoder=self.rec,
        )
        self._default_gallery = gallery

    def _resolve_gallery(self, task_id: Any = None, base_dir: Optional[str | Path] = None) -> LiveDeckArtGallery:
        if self._default_gallery is not None and task_id is None and base_dir is None:
            return self._default_gallery
        return get_task_live_gallery(task_id=task_id, base_dir=base_dir or self._base_dir)

    def get_gallery(self, task_id: Any = None, base_dir: Optional[str | Path] = None) -> LiveDeckArtGallery:
        return self._resolve_gallery(task_id=task_id, base_dir=base_dir)

    def has_yolo_model(self) -> bool:
        yolo = getattr(self, "yolo", None)
        if yolo is None or not callable(getattr(yolo, "detect", None)):
            return False
        model_path = getattr(yolo, "model_path", None)
        return True if model_path is None else Path(model_path).is_file()

    def has_rec_model(self) -> bool:
        rec = getattr(self, "rec", None)
        if rec is None or not (callable(getattr(rec, "decode", None)) or callable(getattr(rec, "decode_batch", None))):
            return False
        model_path = getattr(rec, "model_path", None)
        keys_path = getattr(rec, "keys_path", None)
        if model_path is None and keys_path is None:
            return True
        return bool(model_path and Path(model_path).is_file() and keys_path and Path(keys_path).is_file())

    def has_fast_probe_templates(self) -> bool:
        return bool(self._half_templates.get("skip_round"))

    def match_card_art(
        self,
        frame: np.ndarray,
        box: Sequence[int],
        *,
        task_id: Any = None,
        base_dir: Optional[str | Path] = None,
        yolo_label: Optional[str] = None,
        vis_right: Optional[int] = None,
    ) -> dict[str, Any]:
        """检索单张手牌卡图，并返回入库判定所需特征与冲白信息。"""
        empty = {
            "card_id": None,
            "key": None,
            "score": 0.0,
            "margin": 0.0,
            "source": "unknown",
            "reason": "invalid_frame",
            "feature": None,
            "flashing": False,
            "partial_flash": False,
            "name_p75": 0.0,
        }
        parsed = coerce_box4(box, require_positive=True)
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[:2] != (1280, 720) or parsed is None:
            return empty
        bx, by, bw, bh = parsed
        resolved_vis_right = bx + bw if vis_right is None else int(vis_right)
        flashing_card = battle_vision.is_card_flashing(frame, [bx, by, bw, bh], ratio=0.90)
        name_p75, partial_flash = _nameplate_p75_and_partial_flash(
            frame,
            [bx, by, bw, bh],
            resolved_vis_right,
            yolo_label=yolo_label,
        )
        if not _has_art_spatial_texture(frame, [bx, by, bw, bh], yolo_label=yolo_label):
            return {
                **empty,
                "reason": "low_art_texture",
                "feature": None,
                "flashing": flashing_card,
                "partial_flash": partial_flash,
                "name_p75": name_p75,
            }
        feat = extract_safe_art_feature(frame, [bx, by, bw, bh], card_kind="hand", yolo_label=yolo_label)
        if feat is None or flashing_card or partial_flash:
            return {
                **empty,
                "reason": "flash_or_no_feat",
                "feature": feat,
                "flashing": flashing_card,
                "partial_flash": partial_flash,
                "name_p75": name_p75,
            }
        gallery = self._resolve_gallery(task_id=task_id, base_dir=base_dir)
        hit = gallery.match(feat)
        return {
            **hit,
            "feature": feat,
            "flashing": flashing_card,
            "partial_flash": partial_flash,
            "name_p75": name_p75,
        }

    def recognize_title_crop(
        self,
        crop_bgr: np.ndarray,
        *,
        trim_vertical: bool = True,
        pad_w: Optional[int] = None,
    ) -> tuple[str, float, float]:
        """进程内 `rec.onnx` 单行识别，模型不可用时返回空结果。"""
        if not self.has_rec_model() or not isinstance(crop_bgr, np.ndarray) or crop_bgr.size == 0:
            return "", 0.0, 0.0
        decode_fn = getattr(self.rec, "decode", None)
        if callable(decode_fn):
            try:
                return decode_fn(crop_bgr, trim_vertical=trim_vertical, pad_w=pad_w)
            except TypeError:
                return decode_fn(crop_bgr)
        batch_fn = getattr(self.rec, "decode_batch", None)
        if callable(batch_fn):
            try:
                outs = batch_fn([crop_bgr], trim_vertical=trim_vertical)
            except TypeError:
                outs = batch_fn([crop_bgr])
            return outs[0] if outs else ("", 0.0, 0.0)
        return "", 0.0, 0.0

    def recognize_text_crops(
        self,
        crops_bgr: Sequence[np.ndarray],
        *,
        trim_vertical: bool = False,
    ) -> list[tuple[str, float, float]]:
        """批量调用进程内 `rec.onnx` 识别多行文本。"""
        if not crops_bgr or not self.has_rec_model():
            return [("", 0.0, 0.0) for _ in crops_bgr]
        batch_fn = getattr(self.rec, "decode_batch", None)
        if callable(batch_fn):
            try:
                return list(batch_fn(crops_bgr, trim_vertical=trim_vertical))
            except TypeError:
                return list(batch_fn(crops_bgr))
        return [self.recognize_title_crop(c, trim_vertical=trim_vertical) for c in crops_bgr]

    def enroll_hand_card(
        self,
        card_id: int,
        *,
        frame: Optional[np.ndarray] = None,
        box: Optional[Sequence[int]] = None,
        feature: Optional[np.ndarray] = None,
        source: str = "hand",
        clipped: bool = False,
        vis_width: int = 188,
        is_partial: bool = False,
        min_char_prob: float = 1.0,
        mean_char_prob: float = 1.0,
        flashing: Optional[bool] = None,
        partial_flash: Optional[bool] = None,
        name_p75: Optional[float] = None,
        task_id: Any = None,
        base_dir: Optional[str | Path] = None,
        yolo_label: Optional[str] = None,
    ) -> tuple[bool, str]:
        """校验质量并将已确认卡牌写入本局活卡库。"""
        feat = feature
        parsed_box = coerce_box4(box, require_positive=True) if box is not None else None
        if feat is None and frame is not None and parsed_box is not None:
            if not _has_art_spatial_texture(frame, parsed_box, yolo_label=yolo_label):
                return False, "low_art_texture"
            feat = extract_safe_art_feature(frame, parsed_box, card_kind="hand", yolo_label=yolo_label)
        if feat is None:
            return False, "invalid_feature"
        resolved_flash = bool(flashing)
        resolved_pflash = bool(partial_flash)
        resolved_p75 = 240.0 if name_p75 is None else float(name_p75)
        if frame is not None and parsed_box is not None and (flashing is None or partial_flash is None or name_p75 is None):
            bx, by, bw, bh = parsed_box
            if flashing is None:
                resolved_flash = battle_vision.is_card_flashing(frame, [bx, by, bw, bh], ratio=0.90)
            if partial_flash is None or name_p75 is None:
                p75_val, pf_val = _nameplate_p75_and_partial_flash(
                    frame,
                    [bx, by, bw, bh],
                    bx + min(bw, int(vis_width)),
                    yolo_label=yolo_label,
                )
                if partial_flash is None:
                    resolved_pflash = pf_val
                if name_p75 is None:
                    resolved_p75 = p75_val
        gallery = self._resolve_gallery(task_id=task_id, base_dir=base_dir)
        return gallery.observe_for_enrollment(
            card_id=int(card_id),
            feature=feat,
            source=source,
            clipped=clipped,
            vis_width=int(vis_width),
            is_partial=is_partial,
            min_char_prob=float(min_char_prob),
            mean_char_prob=float(mean_char_prob),
            flashing=resolved_flash,
            partial_flash=resolved_pflash,
            name_p75=resolved_p75,
        )

    def probe_action_gates(
        self,
        frame: np.ndarray,
        prev_frame: Optional[np.ndarray] = None,
    ) -> ActionGateMetrics:
        """无 YOLO 检测青蓝再动横幅（门禁 A）与顶部总分白字稳态（门禁 B）。"""
        return probe_action_gates(frame, prev_frame)

    @staticmethod
    def compute_local_card_band_mad(
        frame_bgr: np.ndarray,
        prev_frame_bgr: np.ndarray,
        card_boxes: Sequence[Any],
    ) -> Optional[float]:
        """纯视觉静态辅助：计算给定手牌框内名条带（IN_CARDS）帧间 MAD。"""
        return compute_local_card_band_mad(frame_bgr, prev_frame_bgr, card_boxes)

    def fast_probe(
        self,
        frame: np.ndarray,
        prev_frame: Optional[np.ndarray] = None,
    ) -> FastFrameMetrics:
        """无 YOLO 单帧快检（SkipRound、舞台心跳、名条掩码、白闪与浮层）。"""
        t0 = time.perf_counter()
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[:2] != (1280, 720):
            return _ExtendedFastFrameMetrics(elapsed_ms=(time.perf_counter() - t0) * 1000.0)

        skip_score, skip_match_box = _half_res_template_match(
            frame,
            SKIP_ROUND_ROI,
            self._half_templates["skip_round"],
            early_exit_threshold=SKIP_ROUND_HALF_THRESHOLD,
        )
        skip_visible = skip_score >= SKIP_ROUND_HALF_THRESHOLD and _is_matched_skip_patch_bright(frame, skip_match_box)

        has_prev = isinstance(prev_frame, np.ndarray) and prev_frame.shape == frame.shape
        stage_mad = 0.0
        bar_mad = 0.0
        bar_iou = 0.0
        bar_mask_px = 0
        low_mask = False

        by0, by1, bx0, bx1 = NAME_BAR_SLICE
        b2 = frame[by0:by1, bx0:bx1, :3]
        b2_min = np.minimum(np.minimum(b2[:, :, 0], b2[:, :, 1]), b2[:, :, 2])
        b2_max = np.maximum(np.maximum(b2[:, :, 0], b2[:, :, 1]), b2[:, :, 2])
        b2_sat = b2_max - b2_min
        above2 = frame[max(0, by0 - 8) : max(0, by0 - 2), bx0:bx1, :3].mean(axis=2)
        below2 = frame[min(1280, by1 + 2) : min(1280, by1 + 8), bx0:bx1, :3].mean(axis=2)

        if has_prev and prev_frame is not None:
            # 中心+顶部/右侧外围舞台条带取最大 MAD，避免大卡详情板遮挡中心时误判冻结。
            stage_mad = max(
                float(cv2.absdiff(frame[sy0:sy1:4, sx0:sx1:4, :3], prev_frame[sy0:sy1:4, sx0:sx1:4, :3]).mean())
                for sy0, sy1, sx0, sx1 in STAGE_HEARTBEAT_SLICES
            )

            b1 = prev_frame[by0:by1, bx0:bx1, :3]
            b1_min = np.minimum(np.minimum(b1[:, :, 0], b1[:, :, 1]), b1[:, :, 2])
            b1_max = np.maximum(np.maximum(b1[:, :, 0], b1[:, :, 1]), b1[:, :, 2])
            b1_sat = b1_max - b1_min
            above1 = prev_frame[max(0, by0 - 8) : max(0, by0 - 2), bx0:bx1, :3].mean(axis=2)
            below1 = prev_frame[min(1280, by1 + 2) : min(1280, by1 + 8), bx0:bx1, :3].mean(axis=2)

            def _bar_pair(
                min_ch_thr: int,
                max_sat: int,
                *,
                require_ink: bool,
                min_rel_ink_contrast: Optional[int] = None,
            ) -> tuple[np.ndarray, np.ndarray, int]:
                r1 = _extract_nameplate_bar_mask(
                    b1_min,
                    b1_max,
                    b1_sat,
                    min_ch_thr=min_ch_thr,
                    max_sat=max_sat,
                    require_ink=require_ink,
                    min_rel_ink_contrast=min_rel_ink_contrast,
                    above_luma=above1,
                    below_luma=below1,
                )
                r2 = _extract_nameplate_bar_mask(
                    b2_min,
                    b2_max,
                    b2_sat,
                    min_ch_thr=min_ch_thr,
                    max_sat=max_sat,
                    require_ink=require_ink,
                    min_rel_ink_contrast=min_rel_ink_contrast,
                    above_luma=above2,
                    below_luma=below2,
                )
                raw_px = int((r1 | r2).sum())
                return r1, r2, raw_px

            r1, r2, bar_mask_px = _bar_pair(215, 25, require_ink=True)
            # 暗牌/低亮牌入场期保留 >=130、max_sat=25 及相对墨水对比 >=35（或上下边界阶跃 >=45）兜底，拒无墨中性灰舞台。
            if bar_mask_px < BAR_PRIMARY_MIN_PX:
                r1, r2, bar_mask_px = _bar_pair(
                    130,
                    25,
                    require_ink=False,
                    min_rel_ink_contrast=BAR_SEG_REL_INK_CONTRAST,
                )

            if bar_mask_px < BAR_LOW_MASK_MIN_PX:
                low_mask = True
                bar_mad = 0.0
                bar_iou = 1.0
            else:
                w1 = cv2.dilate(r1.astype(np.uint8), _BAR_DILATE_KERNEL) > 0
                w2 = cv2.dilate(r2.astype(np.uint8), _BAR_DILATE_KERNEL) > 0
                union = w1 | w2
                union_px = int(union.sum())
                bar_iou = float((w1 & w2).sum()) / float(union_px) if union_px > 0 else 1.0
                diff = cv2.absdiff(b1, b2)
                bar_mad = float(diff[union].mean()) if union_px > 0 else 0.0
        else:
            r2 = _extract_nameplate_bar_mask(
                b2_min,
                b2_max,
                b2_sat,
                min_ch_thr=215,
                max_sat=25,
                require_ink=True,
            )
            bar_mask_px = int(r2.sum())
            if bar_mask_px < BAR_PRIMARY_MIN_PX:
                r2 = _extract_nameplate_bar_mask(
                    b2_min,
                    b2_max,
                    b2_sat,
                    min_ch_thr=130,
                    max_sat=25,
                    require_ink=False,
                    min_rel_ink_contrast=BAR_SEG_REL_INK_CONTRAST,
                    above_luma=above2,
                    below_luma=below2,
                )
                bar_mask_px = int(r2.sum())
            low_mask = bar_mask_px < BAR_LOW_MASK_MIN_PX

        # 优先复用 battle_vision.is_hand_band_flashing，未合并时使用收紧低饱和 >=0.92 滑窗兜底。
        bv_flash_fn = getattr(battle_vision, "is_hand_band_flashing", None)
        if callable(bv_flash_fn):
            try:
                flashing = bool(bv_flash_fn(frame, prev_frame if has_prev else None))
            except TypeError:
                flashing = bool(bv_flash_fn(frame))
        else:
            fy0, fy1, fx0, fx1 = FLASH_BAND_SLICE
            fband = frame[fy0:fy1:4, fx0:fx1:4, :3]
            flashing = False
            if fband.shape[1] >= 25:
                fmin = np.minimum(np.minimum(fband[:, :, 0], fband[:, :, 1]), fband[:, :, 2])
                fmax = np.maximum(np.maximum(fband[:, :, 0], fband[:, :, 1]), fband[:, :, 2])
                col_white = ((fmin >= 230) & ((fmax - fmin) <= FLASH_BAND_MAX_SAT)).mean(axis=0)
                win_white = np.convolve(col_white, np.full(25, 1.0 / 25.0, dtype=np.float32), mode="valid")
                best_idx = int(np.argmax(win_white))
                best_val = float(win_white[best_idx])
                if best_val >= FLASH_BAND_MIN_RATIO:
                    if has_prev and prev_frame is not None and best_val < 0.98:
                        pband = prev_frame[fy0:fy1:4, fx0:fx1:4, :3]
                        cur_win = fband[:, best_idx : best_idx + 25, :3]
                        prv_win = pband[:, best_idx : best_idx + 25, :3]
                        flashing = float(cv2.absdiff(cur_win, prv_win).mean()) >= 6.0
                    else:
                        flashing = True
            elif fband.size > 0:
                fmin = fband.min(axis=2)
                fmax = fband.max(axis=2)
                flashing = float(((fmin >= 230) & ((fmax - fmin) <= FLASH_BAND_MAX_SAT)).mean()) >= FLASH_BAND_MIN_RATIO

        battle_end_score = 0.0
        battle_end_visible = False
        move_cards_score = 0.0
        move_cards_open = False
        if not skip_visible:
            battle_end_score = _half_res_template_score(frame, BATTLE_END_ROI, self._half_templates["battle_end"])
            battle_end_visible = battle_end_score >= BATTLE_END_HALF_THRESHOLD
            if not battle_end_visible:
                move_cards_score = _half_res_template_score(frame, MOVE_CARDS_ROI, self._half_templates["move_cards"])
                move_cards_open = move_cards_score >= MOVE_CARDS_HALF_THRESHOLD

        drink_detail_open = _fast_drink_detail_open(frame)
        card_detail_open = _fast_card_detail_open(frame)
        score_animating = (
            detect_post_play_score_animation(frame)
            if (skip_visible or skip_score >= 0.30) and not card_detail_open
            else False
        )

        return _ExtendedFastFrameMetrics(
            skip_visible=skip_visible,
            stage_mad=stage_mad,
            bar_mad=bar_mad,
            bar_iou=bar_iou,
            bar_mask_px=bar_mask_px,
            flashing=flashing,
            move_cards_open=move_cards_open,
            battle_end_visible=battle_end_visible,
            drink_detail_open=drink_detail_open,
            card_detail_open=card_detail_open,
            low_mask=low_mask,
            skip_score=skip_score,
            move_cards_score=move_cards_score,
            battle_end_score=battle_end_score,
            has_prev_frame=has_prev,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            score_animating=score_animating,
        )

    def _partition_yolo_detections(
        self,
        frame: np.ndarray,
        detections: Sequence[dict[str, Any]],
        *,
        card_detail_open: Optional[bool] = None,
    ) -> tuple[list[dict[str, Any]], list[BoxXYWH], list[BoxXYWH]]:
        is_detail = _fast_card_detail_open(frame) if card_detail_open is None else bool(card_detail_open)
        panel_roi = battle_vision.panel_title_roi(frame) if is_detail else None
        flight_boxes: list[BoxXYWH] = []
        valid_hand: list[dict[str, Any]] = []

        for det in detections:
            label = det.get("label")
            if label not in ("cards", "suggestions", "useless"):
                continue
            parsed = coerce_box4(det.get("box"), require_positive=True)
            score = float(det.get("score") or 0.0)
            if parsed is None or score < 0.5:
                continue
            x, y, w, h = parsed
            if 120 <= w <= 260 and 180 <= h <= 350 and 300 <= y < 740:
                cand = [x, y, w, h]
                if not battle_vision.is_detail_panel_false_card(frame, cand):
                    if not (
                        panel_roi is not None
                        and panel_roi[0] - 40 <= x
                        and x + w <= panel_roi[0] + panel_roi[2] + 40
                        and y >= panel_roi[1] - 20
                        and y + h <= 850
                    ):
                        flight_boxes.append((x, y, w, h))
            if _valid_hand_detection(det):
                trimmed = battle_vision.trim_overwide_hand_box([x, y, w, h], score)
                valid_hand.append({"label": label, "box": trimmed, "score": score})

        all_boxes = [item["box"] for item in valid_hand]
        true_useless: list[dict[str, Any]] = []
        rescued: list[dict[str, Any]] = []
        for item in valid_hand:
            if item["label"] != "useless":
                continue
            if battle_vision.is_bright_playable_hand_card(frame, item["box"], neighbor_boxes=all_boxes):
                rescued.append({**item, "rescued": True})
            else:
                true_useless.append(item)

        strong_useless = [u for u in true_useless if u["score"] >= USELESS_SUPPRESS_MIN_SCORE]

        def suppressed_by_useless(box: list[int], score: float) -> bool:
            cx = box[0] + box[2] // 2
            for u in strong_useless:
                if u["score"] < score + USELESS_SUPPRESS_MARGIN:
                    continue
                ub = u["box"]
                ucx = ub[0] + ub[2] // 2
                if abs(cx - ucx) <= USELESS_SUPPRESS_MAX_DX and _box_iou(box, ub) >= USELESS_SUPPRESS_MIN_IOU:
                    return True
            return False

        candidates: list[dict[str, Any]] = []
        for item in valid_hand:
            if item["label"] not in ("cards", "suggestions"):
                continue
            if suppressed_by_useless(item["box"], item["score"]):
                continue
            candidates.append({**item, "rescued": False})
        candidates.extend(rescued)

        kept: list[dict[str, Any]] = []
        for cand in sorted(
            candidates,
            key=lambda it: (it["score"] >= 0.75, it["box"][2] * it["box"][3], it["score"]),
            reverse=True,
        ):
            if not any(_duplicate_box(cand["box"], other["box"]) for other in kept):
                kept.append(cand)
        kept.sort(key=lambda it: it["box"][0] + it["box"][2] // 2)

        useless_boxes: list[BoxXYWH] = [
            (int(u["box"][0]), int(u["box"][1]), int(u["box"][2]), int(u["box"][3]))
            for u in true_useless
        ]
        return kept, flight_boxes, useless_boxes

    def _call_custom_badge(
        self,
        frame: np.ndarray,
        box: Sequence[int],
        *,
        yolo_label: Optional[str],
    ) -> tuple[Optional[bool], Optional[int]]:
        return battle_vision.detect_custom_badge(frame, list(box), card_kind="hand", yolo_label=yolo_label)

    def _call_orange_plus(self, frame: np.ndarray, box: Sequence[int]) -> Optional[bool]:
        return battle_vision.detect_orange_plus_badge(frame, list(box))

    def _call_extra_play_diamond(
        self,
        frame: np.ndarray,
        box: Sequence[int],
        *,
        yolo_label: Optional[str] = None,
    ) -> Optional[bool]:
        return battle_vision.detect_extra_play_diamond(frame, list(box), yolo_label=yolo_label)

    def full_perceive(
        self,
        frame: np.ndarray,
        *,
        prev_frame: Optional[np.ndarray] = None,
        fast_metrics: Optional[FastFrameMetrics] = None,
        task_id: Any = None,
        base_dir: Optional[str | Path] = None,
        ocr_fallback: Optional[Callable[[np.ndarray, list[int]], Optional[tuple[str, float]]]] = None,
        read_hud: bool = True,
        remaining_turns_hint: Optional[int] = None,
        read_drinks: bool = True,
    ) -> BattleFrameState:
        """单帧全量感知（手牌检测与身份、角标属性与 HUD）。"""
        t0 = time.perf_counter()
        now_ts = time.time()
        fast = fast_metrics if fast_metrics is not None else self.fast_probe(frame, prev_frame)
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[:2] != (1280, 720):
            return BattleFrameState(timestamp=now_ts, fast=fast, elapsed_ms=(time.perf_counter() - t0) * 1000.0)

        raw_dets = self.yolo.detect(frame)
        kept, flight_boxes, useless_boxes = self._partition_yolo_detections(
            frame,
            raw_dets,
            card_detail_open=fast.card_detail_open,
        )
        gallery = self._resolve_gallery(task_id=task_id, base_dir=base_dir)
        catalog_keys = tuple(gallery.id_to_name.values())

        neighbor_boxes = [item["box"] for item in kept] + [list(u) for u in useless_boxes]
        per_slot_meta: list[dict[str, Any]] = []
        rec_pending_indices: list[int] = []
        rec_crops: list[np.ndarray] = []
        short_upgrade_indices: list[int] = []
        short_upgrade_crops: list[np.ndarray] = []

        for slot_idx, item in enumerate(kept):
            box = item["box"]
            bx, by, bw, bh = int(box[0]), int(box[1]), int(box[2]), int(box[3])
            vis_right = bx + bw
            for ob in neighbor_boxes:
                ox, oy, ow, oh = int(ob[0]), int(ob[1]), int(ob[2]), int(ob[3])
                if ox >= bx + 50 and oy < by + bh and oy + oh > by and not _duplicate_box(box, ob):
                    vis_right = min(vis_right, ox - 2)
            clipped = vis_right < bx + bw - 4
            vis_w = max(0, vis_right - bx)

            flashing_card = battle_vision.is_card_flashing(frame, box, ratio=0.90)
            name_p75, partial_flash = _nameplate_p75_and_partial_flash(
                frame,
                box,
                vis_right,
                yolo_label=item["label"],
            )
            has_texture = _has_art_spatial_texture(frame, box, yolo_label=item["label"])
            feat = extract_safe_art_feature(frame, box, card_kind="hand", yolo_label=item["label"]) if has_texture else None
            art_match = (
                gallery.match(feat)
                if (feat is not None and not flashing_card and not partial_flash)
                else {
                    "card_id": None,
                    "key": None,
                    "score": 0.0,
                    "source": "unknown",
                    "reason": "low_art_texture" if not has_texture else "flash_or_no_feat",
                }
            )

            meta = {
                "slot": slot_idx,
                "box": (bx, by, bw, bh),
                "conf": float(item["score"]),
                "yolo_label": item["label"],
                "rescued": bool(item.get("rescued", False)),
                "vis_right": vis_right,
                "vis_w": vis_w,
                "clipped": clipped,
                "flashing": flashing_card,
                "partial_flash": partial_flash,
                "name_p75": name_p75,
                "feat": feat,
                "card_id": art_match["card_id"],
                "key": art_match["key"],
                "identity_source": art_match["source"],
                "identity_score": float(art_match["score"]),
                "raw_text": "",
                "is_partial": False,
                "min_char_prob": 0.0,
                "mean_char_prob": 0.0,
            }
            per_slot_meta.append(meta)

            if meta["card_id"] is None and not flashing_card and vis_w >= CLIPPED_NAME_MIN_WIDTH:
                bot = min(1280, by + bh, 1134)
                right_cut = vis_right - 4 if clipped else vis_right
                tw = max(CLIPPED_NAME_MIN_WIDTH, right_cut - bx)
                title_crop = battle_vision._crop_bgr(frame, (max(0, bx), max(0, bot - 32), min(tw, 720 - max(0, bx)), 32))
                if title_crop is not None:
                    rec_pending_indices.append(slot_idx)
                    rec_crops.append(title_crop)
            elif (
                meta["card_id"] is not None
                and clipped
                and not flashing_card
                and self.has_rec_model()
                and battle_vision.has_clipped_title_right_white_margin(frame, box, vis_right)
            ):
                bot = min(1280, by + bh, 1134)
                tw = max(CLIPPED_NAME_MIN_WIDTH, vis_right - 2 - bx)
                title_crop = battle_vision._crop_bgr(frame, (max(0, bx), max(0, bot - 32), min(tw, 720 - max(0, bx)), 32))
                if title_crop is not None:
                    short_upgrade_indices.append(slot_idx)
                    short_upgrade_crops.append(title_crop)

        all_rec_crops = rec_crops + short_upgrade_crops
        if all_rec_crops:
            all_rec_outputs = self.rec.decode_batch(all_rec_crops)
            rec_outputs = all_rec_outputs[: len(rec_crops)]
            short_outputs = all_rec_outputs[len(rec_crops) :]
            for slot_idx, (raw_text, min_p, mean_p) in zip(short_upgrade_indices, short_outputs):
                meta = per_slot_meta[slot_idx]
                if (
                    raw_text
                    and float(min_p) >= SHORT_NAME_REC_MIN_CHAR_PROB
                    and float(mean_p) >= SHORT_NAME_REC_MIN_MEAN_PROB
                ):
                    meta["short_upgrade_text"] = raw_text
            for slot_idx, (raw_text, min_p, mean_p) in zip(rec_pending_indices, rec_outputs):
                meta = per_slot_meta[slot_idx]
                meta["raw_text"] = raw_text
                meta["min_char_prob"] = min_p
                meta["mean_char_prob"] = mean_p
                matched_key, is_partial = _match_ocr_text_to_key(
                    raw_text,
                    catalog_keys=catalog_keys,
                    clipped=meta["clipped"],
                    confidence=mean_p,
                )
                meta["is_partial"] = is_partial
                if matched_key is not None:
                    cid = gallery.card_id_for_name(matched_key)
                    meta["card_id"] = cid
                    meta["key"] = matched_key
                    meta["identity_source"] = "rec_onnx"
                    meta["identity_score"] = mean_p
                    if cid is not None:
                        gallery.observe_for_enrollment(
                            card_id=cid,
                            feature=meta["feat"],
                            source="hand",
                            clipped=meta["clipped"],
                            vis_width=meta["vis_w"],
                            is_partial=is_partial,
                            min_char_prob=min_p,
                            mean_char_prob=mean_p,
                            flashing=meta["flashing"],
                            partial_flash=meta["partial_flash"],
                            name_p75=meta["name_p75"],
                        )
                elif callable(ocr_fallback):
                    bx, by, bw, bh = meta["box"]
                    bot = min(1280, by + bh, 1134)
                    fb = ocr_fallback(frame, [max(0, bx), max(0, bot - 32), max(40, meta["vis_w"]), 32])
                    if fb and fb[0]:
                        fb_key, _ = _match_ocr_text_to_key(
                            fb[0],
                            catalog_keys=catalog_keys,
                            clipped=meta["clipped"],
                            confidence=float(fb[1]),
                        )
                        if fb_key is not None:
                            meta["card_id"] = gallery.card_id_for_name(fb_key)
                            meta["key"] = fb_key
                            meta["identity_source"] = "rec_fallback"
                            meta["identity_score"] = float(fb[1])
                            meta["raw_text"] = fb[0]

        cards_out: list[HandCardState] = []
        for meta in per_slot_meta:
            box = meta["box"]
            cid = meta["card_id"]
            customized, custom_count = self._call_custom_badge(frame, box, yolo_label=meta["yolo_label"])
            # 目录先验过滤非可定制卡假阳性及超上限次数。
            if cid is not None and self._custom_caps:
                max_cap = self._custom_caps.get(cid)
                if max_cap is None:
                    if customized is True:
                        customized, custom_count = False, 0
                elif custom_count is not None and custom_count > max_cap:
                    custom_count = None

            orange_plus = None if meta["clipped"] else self._call_orange_plus(frame, box)
            temp_support = _detect_temp_support_blue_plus_unified(
                frame,
                box,
                meta["vis_right"],
                yolo_label=meta["yolo_label"],
            )
            upgraded: Optional[bool] = orange_plus

            raw_compact = "".join(unicodedata.normalize("NFKC", meta["raw_text"] or "").split())
            trailing_plus = len(raw_compact) - len(raw_compact.rstrip("+"))
            if trailing_plus >= 2:
                temp_support = True
                if upgraded is None:
                    upgraded = True
            elif trailing_plus == 1:
                if orange_plus is False:
                    upgraded = False
                    temp_support = True
                elif orange_plus is True:
                    upgraded = True
            short_text = meta.get("short_upgrade_text")
            if upgraded is None and short_text and meta["key"]:
                short_compact = "".join(unicodedata.normalize("NFKC", short_text).split())
                short_base = card_fallback.fold_card_ocr_confusables(short_compact.rstrip("+"))
                key_base = card_fallback.fold_card_ocr_confusables(str(meta["key"]).rstrip("+"))
                if short_base and short_base == key_base:
                    s_plus = len(short_compact) - len(short_compact.rstrip("+"))
                    blue_flag = _detect_temp_support_blue_plus_unified(
                        frame,
                        box,
                        meta["vis_right"],
                        yolo_label=meta["yolo_label"],
                        allow_clipped=True,
                    )
                    if s_plus >= 2:
                        upgraded = True
                        temp_support = True
                    elif s_plus == 1:
                        if blue_flag is True:
                            upgraded = False
                            temp_support = True
                        elif blue_flag is False:
                            upgraded = True
                            temp_support = False
                    elif s_plus == 0 and blue_flag is False:
                        upgraded = False
                        temp_support = False
            if customized is True:
                # 已定制卡必然已强化。
                upgraded = True

            extra_play_icon = self._call_extra_play_diamond(frame, box, yolo_label=meta["yolo_label"])
            cards_out.append(
                HandCardState(
                    slot=meta["slot"],
                    box=box,
                    card_id=cid,
                    key=meta["key"],
                    conf=meta["conf"],
                    yolo_label=meta["yolo_label"],
                    upgraded=upgraded,
                    customized=customized,
                    custom_count=custom_count,
                    temp_support=temp_support,
                    extra_play_icon=extra_play_icon,
                    identity_source=meta["identity_source"],
                    identity_score=meta["identity_score"],
                    clipped=meta["clipped"],
                    raw_text=meta["raw_text"],
                    rescued_from_useless=meta["rescued"],
                )
            )

        kept_boxes = [item["box"] for item in kept]
        seen_geom_boxes = [tuple(int(v) for v in box[:4]) for box in kept_boxes]
        hand_geom_items: list[dict[str, Any]] = [
            {"box": item["box"], "yolo_label": item["label"]} for item in kept
        ]
        for ub in useless_boxes:
            if not any(battle_vision._is_same_hand_slot(ub, existing) for existing in seen_geom_boxes):
                seen_geom_boxes.append(ub)
                hand_geom_items.append({"box": list(ub), "yolo_label": "useless"})
        rest_geometry_ok = check_canonical_rest_geometry(hand_geom_items).ok
        hand_card_count = battle_vision.infer_hand_card_count(
            kept_boxes,
            useless_boxes,
            card_detail_open=fast.card_detail_open,
            flashing=fast.flashing,
            has_flight_boxes=bool(flight_boxes),
            rest_geometry_ok=rest_geometry_ok,
        )

        hud = (
            self.hud_reader.read_hud(
                frame,
                remaining_turns_hint=remaining_turns_hint,
                read_drinks=read_drinks,
            )
            if read_hud
            else HudState()
        )
        if isinstance(hud, HudState):
            hud = replace(hud, hand_card_count=hand_card_count)
        return BattleFrameState(
            timestamp=now_ts,
            fast=fast,
            cards=tuple(cards_out),
            hud=hud,
            raw_detections=tuple(raw_dets),
            flight_boxes=tuple(flight_boxes),
            useless_boxes=tuple(useless_boxes),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )
