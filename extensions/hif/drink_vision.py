"""HIF 饮料纯视觉识别层（严格零 maa 导入，cv2 缺失优雅降级；覆盖战斗预筛与方形图标匹配）。"""
from __future__ import annotations

import json
import math
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

_EXT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _EXT_DIR.parent.parent

AOJIRU_NAME = "初星スペシャル青汁"
AOJIRU_ACTION = "addRandomUpgradedSSRCardToHand"
AOJIRU_OCR_ROI = [38, 43, 49, 47]
AOJIRU_OCR_SIZE = (126, 126)

# 本地 28 瓶图库实测的高相似碰撞对（跨稀有度与同稀有度均纳入互斥门禁）。
HIGH_COLLISION_PAIRS: tuple[frozenset[str], ...] = (
    frozenset({"ほうじ茶", "ほっと緑茶"}),
    frozenset({"烏龍茶", "ほうじ茶"}),
    frozenset({"ほっと緑茶", "初星湯"}),
    frozenset({"ホットコーヒー", "厳選初星ティー"}),
    frozenset({"ルイボスティー", "おしゃれハーブティー"}),
)

# 战斗 4 槽快筛安全门槛（高分 + 大分差，确保零误跳）。
BATTLE_SKIP_MIN_SCORE = 0.84
BATTLE_SKIP_MIN_MARGIN = 0.08
BATTLE_TARGET_SCORE_GAP = 0.12
BATTLE_TARGET_ABS_CEIL = 0.72
AOJIRU_SKIP_MIN_SCORE = 0.90
AOJIRU_SKIP_MIN_MARGIN = 0.12

# 左下饮料栏 4 槽几何（720×1280 基准：战斗页 y0=1165，非战斗相谈/中场/支给页 y0=1178）。
BATTLE_BAR_SLOT_Y = 1165
NONBATTLE_BAR_SLOT_Y = 1178
BAR_SLOT_XS: tuple[int, ...] = (27, 111, 197, 282)
BAR_SLOT_SIZE = 70
BAR_SLOT_INSET = 3
BAR_COUNT_MIN_SCORE = 0.80
BAR_COUNT_MIN_MARGIN = 0.08
BAR_COLLISION_MIN_MARGIN = 0.14
BAR_COLLISION_SECOND_CEIL = 0.75
BAR_SLOT_SAT_RADIUS = 20
BAR_SLOT_SAT_THRESH = 60
BAR_SLOT_SAT_FRAC = 0.10

_CIRCLE_MASK_CACHE = None
_CIRCLE_COORDS_CACHE = None
_BATTLE_SLOT_OFFSETS = np.array(
    [(dx, dy) for dy in (-2, -1, 0, 1, 2) for dx in (-2, -1, 0, 1, 2)],
    dtype=np.float32,
)


def _get_circle_mask():
    global _CIRCLE_MASK_CACHE
    if _CIRCLE_MASK_CACHE is None and hasattr(np, "ogrid"):
        y, x = np.ogrid[:32, :32]
        _CIRCLE_MASK_CACHE = (x - 15.5) ** 2 + (y - 15.5) ** 2 < 14 ** 2
    return _CIRCLE_MASK_CACHE


def _get_circle_coords():
    global _CIRCLE_COORDS_CACHE
    if _CIRCLE_COORDS_CACHE is None:
        mask = _get_circle_mask()
        if mask is not None:
            my, mx = np.nonzero(mask)
            _CIRCLE_COORDS_CACHE = (my.astype(np.float32), mx.astype(np.float32))
    return _CIRCLE_COORDS_CACHE


def is_drink_use_button_active(image, box: list[int]) -> bool:
    """校验饮料详情「使う」按钮是否为亮橙可点击态（纯 numpy，亮橙像素占比 > 0.12）。"""
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3 or image.size == 0:
        return False
    if box is None or len(box) < 4:
        return False
    x, y, w, h = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    if w <= 0 or h <= 0:
        return False
    height, width = image.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(width, x + w), min(height, y + h)
    if x1 <= x0 or y1 <= y0:
        return False
    patch = image[y0:y1, x0:x1, :3].astype(np.int16)
    b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    active = (r > 190) & (g > 75) & (g < 225) & (b < 140) & (r - g > 25)
    return bool(float(active.mean()) > 0.12)


def _has_cv2() -> bool:
    return (
        cv2 is not None
        and hasattr(cv2, "imread")
        and hasattr(cv2, "resize")
        and hasattr(cv2, "matchTemplate")
        and hasattr(np, "ogrid")
    )


def _resolve_resource_root() -> Path:
    runtime = _REPO_ROOT / "resource" / "base"
    if runtime.is_dir():
        return runtime
    single = _REPO_ROOT / "assets" / "resource" / "base"
    legacy = _EXT_DIR / "resource" / "base"
    if (single / "image" / "hif").is_dir() or not legacy.is_dir():
        return single
    return legacy


def _default_catalog_path() -> Path:
    return _EXT_DIR / "catalog" / "hif_drink_catalog.json"


def _default_image_root() -> Path:
    return _resolve_resource_root() / "image" / "hif" / "hif_drink_icons"


def _load_catalog_drinks(catalog=None) -> list[dict]:
    if catalog is not None:
        return list(catalog)
    try:
        with open(_default_catalog_path(), encoding="utf-8") as file:
            data = json.load(file)
        drinks = data.get("drinks", []) if isinstance(data, dict) else []
        return [item for item in drinks if isinstance(item, dict) and item.get("id") is not None and item.get("name")]
    except (OSError, ValueError, TypeError):
        return []


def _circle_feature(bgr_image) -> Optional[np.ndarray]:
    if not _has_cv2() or bgr_image is None:
        return None
    shape = getattr(bgr_image, "shape", None)
    if not isinstance(shape, tuple) or len(shape) != 3 or min(shape[0], shape[1]) < 16 or shape[2] != 3:
        return None
    mask = _get_circle_mask()
    if mask is None:
        return None
    resized = cv2.resize(bgr_image, (32, 32))
    values = resized[mask].astype(np.float32).ravel()
    values -= float(values.mean())
    norm = float(np.linalg.norm(values))
    if norm <= 1e-6:
        return None
    return values / norm


@lru_cache(maxsize=128)
def _cached_square_templates(path_str: str) -> tuple:
    if not _has_cv2():
        return ()
    template = cv2.imread(path_str)
    if template is None:
        return ()
    cropped = cv2.resize(template, (96, 96))[20:80, 25:71]
    return tuple(cv2.resize(cropped, None, fx=scale, fy=scale) for scale in np.arange(0.65, 1.06, 0.05))


@lru_cache(maxsize=16)
def _load_templates_cached(image_root_str: str, catalog_key: tuple) -> dict[str, dict]:
    if not _has_cv2():
        return {}
    image_root = Path(image_root_str)
    templates: dict[str, dict] = {}
    for drink_id, name, rarity, plan, actions in catalog_key:
        path = image_root / f"{drink_id}.webp"
        icon = cv2.imread(str(path))
        if icon is None:
            continue
        inner = cv2.resize(icon, (96, 96))[12:84, 12:84]
        inner_vec = _circle_feature(inner)
        full_vec = _circle_feature(icon)
        if inner_vec is None or full_vec is None:
            continue
        templates[name] = {
            "id": drink_id,
            "name": name,
            "rarity": rarity,
            "plan": plan,
            "actions": actions,
            "battle_vec": inner_vec,
            "battle_full_vec": full_vec,
            "path": str(path),
        }
    return templates


def load_drink_templates(image_root=None, catalog=None) -> dict[str, dict]:
    """加载 28 瓶饮料图库（hif_drink_icons/*.webp）；cv2 缺失时返回空字典。"""
    if not _has_cv2():
        return {}
    drinks = _load_catalog_drinks(catalog)
    if not drinks:
        return {}
    root = Path(image_root).resolve() if image_root is not None else _default_image_root().resolve()
    if (root / "hif" / "hif_drink_icons").is_dir():
        root = (root / "hif" / "hif_drink_icons").resolve()
    elif (root / "hif_drink_icons").is_dir():
        root = (root / "hif_drink_icons").resolve()
    catalog_key = tuple(
        (int(d["id"]), str(d["name"]), str(d.get("rarity", "")), str(d.get("plan", "")), str(d.get("actions", "")))
        for d in drinks
    )
    return dict(_load_templates_cached(str(root), catalog_key))


def detect_battle_ring_rarity(ring_scores: dict[str, float], threshold: float = 0.80, margin: float = 0.04) -> Optional[str]:
    """根据战斗圆环模板得分（R=drink_1, SR=drink_2, SSR=drink_3）返回明确稀有度，模糊时返回 None。"""
    ranked = sorted(
        ((float(score), rarity) for rarity, score in (ring_scores or {}).items() if rarity in ("R", "SR", "SSR")),
        reverse=True,
    )
    if not ranked or ranked[0][0] < threshold:
        return None
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < margin:
        return None
    return ranked[0][1]


def _in_collision_pair(name_a: str, name_b: str) -> bool:
    if name_a == name_b:
        return False
    pair = frozenset((name_a, name_b))
    return any(pair == blocked for blocked in HIGH_COLLISION_PAIRS)


def _collision_partners(name: str) -> set[str]:
    partners: set[str] = set()
    for pair in HIGH_COLLISION_PAIRS:
        if name in pair:
            partners.update(pair)
    partners.discard(name)
    return partners


def _is_dark_can(crop_bgr) -> bool:
    try:
        h, w = crop_bgr.shape[:2]
        center = crop_bgr[h // 5: h - h // 5, w // 5: w - w // 5]
        if center.size == 0:
            return True
        return float(center.mean()) < 145.0
    except (AttributeError, IndexError, TypeError, ValueError):
        return True


def _circle_offset_features(bgr_image, offsets: np.ndarray = _BATTLE_SLOT_OFFSETS) -> Optional[np.ndarray]:
    """纯 numpy 双线性采样 ±2px 多偏移圆形特征矩阵，缓解战斗槽位微小偏移降分。"""
    if bgr_image is None:
        return None
    shape = getattr(bgr_image, "shape", None)
    if not isinstance(shape, tuple) or len(shape) != 3 or min(shape[0], shape[1]) < 16 or shape[2] != 3:
        return None
    coords = _get_circle_coords()
    if coords is None:
        return None
    my, mx = coords
    h, w = int(shape[0]), int(shape[1])
    base_y = (my + 0.5) * (h / 32.0) - 0.5
    base_x = (mx + 0.5) * (w / 32.0) - 0.5
    sy = np.clip(base_y[None, :] + offsets[:, 1:2], 0.0, float(h - 1))
    sx = np.clip(base_x[None, :] + offsets[:, 0:1], 0.0, float(w - 1))
    iy = np.minimum(sy.astype(np.int32), h - 2)
    ix = np.minimum(sx.astype(np.int32), w - 2)
    ay = (sy - iy)[:, :, None]
    ax = (sx - ix)[:, :, None]
    img = bgr_image[:, :, :3].astype(np.float32)
    pixels = (
        img[iy, ix] * (1.0 - ax) * (1.0 - ay)
        + img[iy, ix + 1] * ax * (1.0 - ay)
        + img[iy + 1, ix] * (1.0 - ax) * ay
        + img[iy + 1, ix + 1] * ax * ay
    )
    vecs = pixels.reshape(len(offsets), -1)
    vecs -= vecs.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    valid = norms[:, 0] > 1e-6
    kept = [vecs[valid] / norms[valid]] if bool(valid.any()) else []
    base = _circle_feature(bgr_image)
    if base is not None:
        kept.insert(0, base[None, :])
    if not kept:
        return None
    return np.vstack(kept)


def _slot_template_score(query_vecs: np.ndarray, entry: dict) -> float:
    scores = []
    for key in ("battle_vec", "battle_full_vec"):
        vec = entry.get(key)
        if vec is not None:
            dots = query_vecs @ vec
            scores.append(float(np.max(dots)) if np.ndim(dots) else float(dots))
    return max(scores) if scores else -1.0


def classify_battle_slot_drink(
    slot_crop_bgr,
    *,
    target_names: set[str],
    templates=None,
    rarity_hint: Optional[str] = None,
) -> dict:
    """对战斗 4 槽圆环内单个瓶身做安全预筛，返回 matched_name/score/margin/can_skip 等字段。"""
    base_result = {
        "matched_name": None,
        "score": 0.0,
        "margin": 0.0,
        "second_name": None,
        "second_score": 0.0,
        "collision_ambiguous": False,
        "can_skip": False,
        "is_aojiru_candidate": False,
        "reason": "unavailable",
    }
    if not _has_cv2() or slot_crop_bgr is None:
        base_result["reason"] = "cv2_or_crop_unavailable"
        return base_result
    query_vecs = _circle_offset_features(slot_crop_bgr)
    if query_vecs is None:
        base_result["reason"] = "invalid_crop"
        return base_result
    loaded = templates if templates is not None else load_drink_templates()
    if not loaded:
        base_result["reason"] = "templates_unavailable"
        return base_result

    targets = set(target_names or ())
    valid_rarity = rarity_hint if rarity_hint in ("R", "SR", "SSR") else None
    pool = [entry for entry in loaded.values() if valid_rarity is None or entry.get("rarity") == valid_rarity]
    if not pool:
        base_result["reason"] = "empty_rarity_pool"
        return base_result

    all_scores = {entry["name"]: _slot_template_score(query_vecs, entry) for entry in loaded.values()}
    ranked = sorted(((all_scores[entry["name"]], entry["name"]) for entry in pool), reverse=True)
    top_score, top_name = ranked[0]
    second_score = ranked[1][0] if len(ranked) > 1 else -1.0
    second_name = ranked[1][1] if len(ranked) > 1 else None
    margin = float(top_score - second_score) if len(ranked) > 1 else float(top_score)

    partners = _collision_partners(top_name)
    partner_scores = [all_scores[p] for p in partners if p in all_scores]
    max_partner_score = max(partner_scores) if partner_scores else -1.0
    collision_ambiguous = bool(
        partner_scores
        and (
            top_score - max_partner_score < BAR_COLLISION_MIN_MARGIN
            or max_partner_score >= BAR_COLLISION_SECOND_CEIL
        )
    )

    matched_name = top_name if top_score >= 0.75 else None
    dark_can = _is_dark_can(slot_crop_bgr)
    wants_aojiru = AOJIRU_NAME in targets
    aojiru_possible = valid_rarity in (None, "SSR")
    is_aojiru_candidate = bool(
        top_name == AOJIRU_NAME
        or (aojiru_possible and (top_score < 0.84 or (wants_aojiru and (dark_can or top_score < AOJIRU_SKIP_MIN_SCORE))))
    )

    result = {
        "matched_name": matched_name,
        "score": round(float(top_score), 4),
        "margin": round(float(margin), 4),
        "second_name": second_name,
        "second_score": round(float(second_score), 4) if second_name is not None else 0.0,
        "collision_ambiguous": collision_ambiguous,
        "can_skip": False,
        "is_aojiru_candidate": is_aojiru_candidate,
        "reason": "unconfirmed",
    }

    if not targets:
        result["reason"] = "no_targets"
        return result
    if top_name in targets:
        result["reason"] = "target_matched"
        return result
    if top_score < BATTLE_SKIP_MIN_SCORE or margin < BATTLE_SKIP_MIN_MARGIN:
        result["reason"] = "low_confidence_or_margin"
        return result

    # 仅允许与当前稀有度分桶相容（或无稀有度分桶时全部）的目标参与碰撞和近分拦截。
    active_targets = [
        name for name in targets
        if valid_rarity is None or loaded.get(name, {}).get("rarity") in (None, "", valid_rarity)
    ]

    for target in active_targets:
        if _in_collision_pair(top_name, target):
            result["reason"] = f"collision_pair_with_target:{target}"
            return result

    for target in active_targets:
        target_score = all_scores.get(target)
        if target_score is None:
            result["reason"] = f"unknown_target_template:{target}"
            return result
        if target_score >= min(top_score - BATTLE_TARGET_SCORE_GAP, BATTLE_TARGET_ABS_CEIL):
            result["reason"] = f"target_score_too_close:{target}"
            return result

    # 跨稀有度兜底：即便启用圆环分桶，若全库中任一目标得分不低于桶内冠军，仍严禁判跳过（防圆环稀有度误判）。
    if valid_rarity is not None:
        active_set = set(active_targets)
        for target in sorted(targets):
            if target in active_set:
                continue
            if all_scores.get(target, -1.0) >= top_score:
                result["reason"] = f"cross_rarity_target_higher:{target}"
                return result

    if wants_aojiru and aojiru_possible:
        if dark_can or top_score < AOJIRU_SKIP_MIN_SCORE or margin < AOJIRU_SKIP_MIN_MARGIN:
            result["reason"] = "aojiru_target_guard"
            return result

    result["can_skip"] = True
    result["reason"] = "non_target_high_confidence"
    return result


def square_icon_scores(icon_bgr, catalog=None, image_root=None) -> list[tuple[float, str]]:
    """方形饮料图标多尺度模板匹配（96×96），供 drink_keep.py 共用。"""
    if not _has_cv2() or icon_bgr is None:
        return []
    shape = getattr(icon_bgr, "shape", None)
    if not isinstance(shape, tuple) or len(shape) < 2 or min(shape[0], shape[1]) < 40:
        return []
    drinks = _load_catalog_drinks(catalog)
    if not drinks:
        return []
    crop = cv2.resize(icon_bgr, (96, 96))[10:88, 10:83]
    root = Path(image_root).resolve() if image_root is not None else _default_image_root().resolve()
    if (root / "hif" / "hif_drink_icons").is_dir():
        root = (root / "hif" / "hif_drink_icons").resolve()
    elif (root / "hif_drink_icons").is_dir():
        root = (root / "hif_drink_icons").resolve()
    scores = []
    for drink in drinks:
        templates = _cached_square_templates(str(root / f"{drink['id']}.webp"))
        if not templates:
            continue
        score = max(float(cv2.minMaxLoc(cv2.matchTemplate(crop, tpl, cv2.TM_CCOEFF_NORMED))[1]) for tpl in templates)
        scores.append((score, drink["name"]))
    scores.sort(reverse=True)
    return scores


def match_square_drink_icon(
    icon_bgr,
    catalog=None,
    image_root=None,
    *,
    scores: Optional[list[tuple[float, str]]] = None,
) -> tuple[Optional[str], list[tuple[float, str]]]:
    """方形饮料图标判定（兼容白色 i 角标压低得分的场景，并拦截高相似碰撞对）。"""
    resolved_scores = (
        list(scores)
        if scores is not None
        else square_icon_scores(icon_bgr, catalog=catalog, image_root=image_root)
    )
    if len(resolved_scores) < 2:
        return None, resolved_scores
    (top, name), (second, second_name) = resolved_scores[0], resolved_scores[1]
    if _in_collision_pair(name, second_name) and (top - second < 0.14 or second >= 0.75):
        return None, resolved_scores
    if (top >= 0.82 and top - second >= 0.04) or (top >= 0.72 and top - second >= 0.20):
        return name, resolved_scores
    return None, resolved_scores


def read_juice_label_crop(slot_crop_bgr, ocr_fn: Callable, catalog=None) -> Optional[str]:
    """深色青汁罐身局部 OCR 兜底；ocr_fn 接收 (resized_126_bgr, roi)。"""
    if not _has_cv2() or slot_crop_bgr is None or ocr_fn is None:
        return None
    shape = getattr(slot_crop_bgr, "shape", None)
    if not isinstance(shape, tuple) or len(shape) < 2 or min(shape[0], shape[1]) < 24:
        return None
    interpolation = getattr(cv2, "INTER_CUBIC", getattr(cv2, "INTER_LINEAR", 1))
    resized = cv2.resize(slot_crop_bgr, AOJIRU_OCR_SIZE, interpolation=interpolation)
    try:
        tokens = ocr_fn(resized, list(AOJIRU_OCR_ROI)) or []
    except Exception:  # pylint: disable=broad-except
        return None

    hit = False
    for token in tokens:
        if isinstance(token, dict):
            text = str(token.get("text", "") or "").strip()
            confidence = float(token.get("confidence", token.get("score", 1.0)))
        elif isinstance(token, (tuple, list)) and len(token) >= 2:
            text = str(token[0] or "").strip()
            confidence = float(token[1])
        else:
            text = str(getattr(token, "text", "") or "").strip()
            confidence = float(getattr(token, "score", getattr(token, "confidence", 1.0)))
        if text == "青汁" and confidence >= 0.9:
            hit = True
            break
    if not hit:
        return None

    drinks = _load_catalog_drinks(catalog)
    matches = [d for d in drinks if "青汁" in str(d.get("name", ""))]
    if len(matches) != 1 or matches[0].get("actions") != AOJIRU_ACTION:
        return None
    return str(matches[0]["name"])


def _bar_slot_crop(
    image,
    slot_x: int,
    slot_y: int,
    *,
    size: int = BAR_SLOT_SIZE,
    inset: int = BAR_SLOT_INSET,
) -> Optional[np.ndarray]:
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3 or image.size == 0:
        return None
    inner = int(size) - int(inset) * 2
    if inner <= 0:
        return None
    x0 = int(slot_x) + int(inset)
    y0 = int(slot_y) + int(inset)
    x1 = x0 + inner
    y1 = y0 + inner
    height, width = int(image.shape[0]), int(image.shape[1])
    if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
        return None
    crop = image[y0:y1, x0:x1, :3]
    return crop if crop.shape[:2] == (inner, inner) else None


def _slot_crop_has_drink(
    crop_bgr: np.ndarray,
    *,
    radius: int = BAR_SLOT_SAT_RADIUS,
    sat_thresh: int = BAR_SLOT_SAT_THRESH,
    frac_thresh: float = BAR_SLOT_SAT_FRAC,
) -> bool:
    """用内碟彩色饱和像素占比区分实瓶与空灰杯占位（纯 numpy，避开外圈光环）。"""
    if not isinstance(crop_bgr, np.ndarray) or crop_bgr.ndim != 3 or crop_bgr.shape[2] < 3 or crop_bgr.size == 0:
        return False
    h, w = int(crop_bgr.shape[0]), int(crop_bgr.shape[1])
    yy, xx = np.ogrid[:h, :w]
    disc = (xx - w / 2.0) ** 2 + (yy - h / 2.0) ** 2 <= float(radius) ** 2
    if not bool(disc.any()):
        return False
    pixels = crop_bgr[disc, :3].astype(np.int16)
    sat = pixels.max(axis=1) - pixels.min(axis=1)
    return bool(float((sat > sat_thresh).mean()) > frac_thresh)


def _is_bar_collision_ambiguous(verdict: dict, matched_name: str, score: float, margin: float) -> bool:
    if verdict.get("collision_ambiguous"):
        return True
    second_name = verdict.get("second_name")
    if isinstance(second_name, str) and second_name and _in_collision_pair(matched_name, second_name):
        raw_second = verdict.get("second_score")
        second_score = float(raw_second) if raw_second is not None else float(score - margin)
        if margin < BAR_COLLISION_MIN_MARGIN or second_score >= BAR_COLLISION_SECOND_CEIL:
            return True
    return False


def count_held_bar_drinks(
    image,
    *,
    slot_y: int = NONBATTLE_BAR_SLOT_Y,
    slot_xs: tuple[int, ...] = BAR_SLOT_XS,
    templates=None,
    ocr_fn: Optional[Callable] = None,
    min_score: float = BAR_COUNT_MIN_SCORE,
    min_margin: float = BAR_COUNT_MIN_MARGIN,
) -> tuple[Counter[str], int]:
    """零点击统计左下饮料栏各槽持有的明确饮料计数与未知非空槽数（严格保守，宁计未知绝不误判满上限）。"""
    counts: Counter[str] = Counter()
    unknown_count = 0
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3 or image.size == 0:
        return counts, unknown_count

    frame = image
    height, width = int(frame.shape[0]), int(frame.shape[1])
    xs = tuple(int(x) for x in slot_xs)
    target_y = int(slot_y)
    if (
        (width, height) != (720, 1280)
        and target_y in (NONBATTLE_BAR_SLOT_Y, BATTLE_BAR_SLOT_Y)
        and xs == BAR_SLOT_XS
        and abs(width / height - 720.0 / 1280.0) <= 0.005
        and _has_cv2()
    ):
        frame = cv2.resize(frame[:, :, :3], (720, 1280))

    loaded = templates if templates is not None else load_drink_templates()
    for sx in xs:
        crop = _bar_slot_crop(frame, sx, target_y)
        if crop is None or not _slot_crop_has_drink(crop):
            continue
        verdict = classify_battle_slot_drink(
            crop,
            target_names=set(),
            templates=loaded,
        )
        if isinstance(verdict, dict) and verdict.get("is_aojiru_candidate") and ocr_fn is not None:
            juice = read_juice_label_crop(crop, ocr_fn)
            if juice:
                counts[juice] += 1
                continue
        if not isinstance(verdict, dict):
            unknown_count += 1
            continue
        matched_name = verdict.get("matched_name")
        try:
            score = float(verdict.get("score") or 0.0)
            margin = float(verdict.get("margin") or 0.0)
        except (TypeError, ValueError):
            unknown_count += 1
            continue
        if (
            not isinstance(matched_name, str)
            or not matched_name
            or not math.isfinite(score)
            or not math.isfinite(margin)
            or score < min_score
            or margin < min_margin
            or _is_bar_collision_ambiguous(verdict, matched_name, score, margin)
        ):
            unknown_count += 1
            continue
        counts[matched_name] += 1

    return counts, unknown_count
