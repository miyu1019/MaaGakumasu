"""HIF 卡图安全内区检索与局内活卡库（零 maa 导入）。"""
from __future__ import annotations

import json
import math
import threading
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional, Sequence

import cv2
import numpy as np

from extensions.hif.ui_vision import coerce_box4

from .models import resolve_catalog_root, resolve_resource_root

ART_RESIZE = 32
HAND_ART_OFFSET_X = -1
HAND_ART_OFFSET_Y = 10
HAND_ART_SIZE = 190

# 32x32 安全内区：避开顶分数、左菱形、右费用/支援缩略图及底中定制标（5 叠牌无遮挡）。
_YY, _XX = np.mgrid[0:ART_RESIZE, 0:ART_RESIZE]
_XN = (_XX + 0.5) / float(ART_RESIZE)
_YN = (_YY + 0.5) / float(ART_RESIZE)
SAFE_ART_MASK: np.ndarray = (_XN >= 0.22) & (_XN <= 0.60) & (_YN >= 0.25) & (_YN <= 0.66)
SAFE_ART_PIXELS: int = int(SAFE_ART_MASK.sum())

LAB_WEIGHT = math.sqrt(0.6)
SOBEL_WEIGHT = math.sqrt(0.4)

STATIC_MIN_SCORE = 0.78
STATIC_MIN_MARGIN = 0.10
LIVE_MIN_SCORE = 0.82
LIVE_SINGLE_ENTRY_MIN_SCORE = 0.88
LIVE_MIN_MARGIN = 0.10
LIVE_STATIC_CROSS_MARGIN = 0.08

MAX_LIVE_ENTRIES = 32
MAX_GALLERY_TASKS = 8

ENROLL_HAND_MIN_VIS_WIDTH = 165
ENROLL_MIN_CHAR_PROB = 0.88
ENROLL_MEAN_CHAR_PROB = 0.93
ENROLL_MIN_NAME_P75 = 200.0
ENROLL_CONSENSUS_MIN_COSINE = 0.95
EVICT_CONFLICT_MIN_SCORE = 0.82

# 同图碰撞基础组；L 卡组在加载目录时动态合入。
BASE_ART_COLLISION_GROUPS: tuple[frozenset[int], ...] = (
    frozenset({790, 792, 794}),
    frozenset({756, 758}),
)
ART_COLLISION_GROUPS = BASE_ART_COLLISION_GROUPS

_GALLERY_LOCK = threading.RLock()
_TASK_GALLERIES: "OrderedDict[tuple[Any, str], LiveDeckArtGallery]" = OrderedDict()


def _norm_base_dir(base_dir: Optional[str | Path]) -> str:
    return str(resolve_resource_root(base_dir)).casefold()


def compute_safe_art_feature_from_crop(art_bgr: np.ndarray) -> Optional[np.ndarray]:
    """计算卡图安全内区归一化 `Lab(0.6)+Sobel(0.4)` 特征向量。"""
    if not isinstance(art_bgr, np.ndarray) or art_bgr.ndim != 3 or art_bgr.shape[2] < 3:
        return None
    if art_bgr.shape[0] < 16 or art_bgr.shape[1] < 16:
        return None
    small = cv2.resize(art_bgr[:, :, :3], (ART_RESIZE, ART_RESIZE), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32)
    cvec = lab[SAFE_ART_MASK].ravel()
    cvec = cvec - float(cvec.mean())
    cnorm = float(np.linalg.norm(cvec))
    if cnorm <= 1e-6:
        return None
    cvec = cvec / cnorm

    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    gvec = np.stack([gx, gy], axis=-1)[SAFE_ART_MASK].ravel()
    gvec = gvec - float(gvec.mean())
    gnorm = float(np.linalg.norm(gvec))
    if gnorm > 1e-6:
        gvec = gvec / gnorm
    else:
        gvec = np.zeros_like(gvec)

    feat = np.concatenate([cvec * LAB_WEIGHT, gvec * SOBEL_WEIGHT]).astype(np.float32)
    fnorm = float(np.linalg.norm(feat))
    if fnorm <= 1e-6:
        return None
    return np.ascontiguousarray(feat / fnorm)


def extract_safe_art_feature(
    image: np.ndarray,
    box: Sequence[int],
    *,
    card_kind: str = "hand",
    yolo_label: Optional[str] = None,
) -> Optional[np.ndarray]:
    parsed = coerce_box4(box, require_positive=True)
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3 or parsed is None:
        return None
    img_h, img_w = int(image.shape[0]), int(image.shape[1])
    bx, by, bw, bh = parsed

    if card_kind == "hand":
        if yolo_label == "suggestions" or bw > 196 or bh > 258:
            cx, cy = bx + bw * 0.5, by + bh * 0.5
            bx, by, bw, bh = int(round(cx - 94.0)), int(round(cy - 125.0)), 188, 250
        ax0 = bx + HAND_ART_OFFSET_X
        ay0 = by + HAND_ART_OFFSET_Y
        aw = ah = HAND_ART_SIZE
    else:
        ax0, ay0, aw, ah = bx, by, bw, bh

    ax1, ay1 = ax0 + aw, ay0 + ah
    sx0, sy0 = max(0, ax0), max(0, ay0)
    sx1, sy1 = min(img_w, ax1), min(img_h, ay1)
    if sx1 <= sx0 or sy1 <= sy0:
        return None
    if sx0 == ax0 and sy0 == ay0 and sx1 == ax1 and sy1 == ay1:
        art_crop = image[sy0:sy1, sx0:sx1, :3]
    else:
        art_crop = np.zeros((ah, aw, 3), dtype=np.uint8)
        art_crop[sy0 - ay0 : sy1 - ay0, sx0 - ax0 : sx1 - ax0] = image[sy0:sy1, sx0:sx1, :3]
    return compute_safe_art_feature_from_crop(art_crop)


@lru_cache(maxsize=4)
def _load_static_gallery_cached(icon_dir_str: str, catalog_dir_str: str) -> dict[str, Any]:
    icon_dir = Path(icon_dir_str)
    catalog_dir = Path(catalog_dir_str)

    id_to_name: dict[int, str] = {}
    name_to_id: dict[str, int] = {}
    images_path = catalog_dir / "hif_priority_card_images.json"
    if images_path.is_file():
        raw_img_map = json.loads(images_path.read_text(encoding="utf-8"))
        if isinstance(raw_img_map, dict):
            for name, cid in raw_img_map.items():
                cid_int = int(cid)
                id_to_name[cid_int] = str(name)
                name_to_id[str(name)] = cid_int

    idol_variant_ids: set[int] = set()
    sources_path = catalog_dir / "hif_card_icon_sources.json"
    if sources_path.is_file():
        raw_sources = json.loads(sources_path.read_text(encoding="utf-8"))
        icons_section = raw_sources.get("icons", raw_sources) if isinstance(raw_sources, dict) else {}
        if isinstance(icons_section, dict):
            for raw_id, meta in icons_section.items():
                try:
                    cid_int = int(raw_id)
                except (TypeError, ValueError):
                    continue
                if isinstance(meta, dict):
                    src_str = str(meta.get("sourcePath") or meta.get("source") or "")
                else:
                    src_str = str(meta or "")
                if "_8.webp" in src_str:
                    idol_variant_ids.add(cid_int)

    legend_ids: set[int] = set()
    rarity_by_id: dict[int, str] = {}
    target_path = catalog_dir / "hif_target_card_catalog.json"
    if target_path.is_file():
        raw_targets = json.loads(target_path.read_text(encoding="utf-8"))
        if isinstance(raw_targets, list):
            for item in raw_targets:
                if not isinstance(item, dict) or item.get("id") is None:
                    continue
                cid_int = int(item["id"])
                rarity = str(item.get("rarity", "") or "").upper()
                rarity_by_id[cid_int] = rarity
                if cid_int not in id_to_name and item.get("name"):
                    id_to_name[cid_int] = str(item["name"])
                    name_to_id[str(item["name"])] = cid_int
                if rarity in ("L", "LR"):
                    legend_ids.add(cid_int)

    collision_groups: list[frozenset[int]] = list(BASE_ART_COLLISION_GROUPS)
    if legend_ids:
        collision_groups.append(frozenset(legend_ids))
    collision_ids: frozenset[int] = frozenset().union(*collision_groups)

    # 排除角色变体 _8 卡图，仅预编译通用静态特征矩阵。
    static_ids: list[int] = []
    static_vecs: list[np.ndarray] = []
    for cid in sorted(id_to_name):
        if cid in idol_variant_ids:
            continue
        icon_path = icon_dir / f"{cid}.webp"
        if not icon_path.is_file():
            continue
        icon_bgr = cv2.imread(str(icon_path))
        if icon_bgr is None:
            continue
        feat = compute_safe_art_feature_from_crop(icon_bgr)
        if feat is not None:
            static_ids.append(cid)
            static_vecs.append(feat)

    matrix = (
        np.ascontiguousarray(np.stack(static_vecs, axis=0), dtype=np.float32)
        if static_vecs
        else np.zeros((0, SAFE_ART_PIXELS * 5), dtype=np.float32)
    )
    return {
        "static_ids": tuple(static_ids),
        "static_matrix": matrix,
        "id_to_name": id_to_name,
        "name_to_id": name_to_id,
        "idol_variant_ids": frozenset(idol_variant_ids),
        "collision_groups": tuple(collision_groups),
        "collision_ids": collision_ids,
        "rarity_by_id": rarity_by_id,
    }


class LiveDeckArtGallery:
    """通用静态卡图库与局内活卡库检索器。"""

    def __init__(
        self,
        *,
        icon_dir: Optional[str | Path] = None,
        catalog_dir: Optional[str | Path] = None,
        base_dir: Optional[str | Path] = None,
        max_live_entries: int = MAX_LIVE_ENTRIES,
        load_static: bool = True,
    ) -> None:
        self.max_live_entries = max(1, int(max_live_entries))
        self._lock = threading.RLock()
        if load_static:
            resolved_icon_dir = Path(icon_dir).resolve() if icon_dir is not None else (
                resolve_resource_root(base_dir) / "image" / "hif" / "hif_card_icons"
            ).resolve()
            resolved_catalog_dir = Path(catalog_dir).resolve() if catalog_dir is not None else resolve_catalog_root(base_dir).resolve()
            bundle = _load_static_gallery_cached(str(resolved_icon_dir), str(resolved_catalog_dir))
            self.static_ids: tuple[int, ...] = bundle["static_ids"]
            self.static_matrix: np.ndarray = bundle["static_matrix"]
            self.id_to_name: dict[int, str] = dict(bundle["id_to_name"])
            self.name_to_id: dict[str, int] = dict(bundle["name_to_id"])
            self.idol_variant_ids: frozenset[int] = bundle["idol_variant_ids"]
            self.collision_groups: tuple[frozenset[int], ...] = bundle["collision_groups"]
            self.collision_ids: frozenset[int] = bundle["collision_ids"]
            self.rarity_by_id: dict[int, str] = dict(bundle["rarity_by_id"])
        else:
            self.static_ids = ()
            self.static_matrix = np.zeros((0, SAFE_ART_PIXELS * 5), dtype=np.float32)
            self.id_to_name = {}
            self.name_to_id = {}
            self.idol_variant_ids = frozenset()
            self.collision_groups = BASE_ART_COLLISION_GROUPS
            self.collision_ids = frozenset().union(*BASE_ART_COLLISION_GROUPS)
            self.rarity_by_id = {}

        # _pending 为手牌 2 帧共识缓冲。
        self._live: "OrderedDict[int, np.ndarray]" = OrderedDict()
        self._pending: dict[int, np.ndarray] = {}
        self._eviction_count: int = 0

    @property
    def live_card_ids(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(self._live.keys())

    @property
    def eviction_count(self) -> int:
        with self._lock:
            return self._eviction_count

    def card_name(self, card_id: int) -> Optional[str]:
        return self.id_to_name.get(int(card_id))

    def card_id_for_name(self, name: str) -> Optional[int]:
        return self.name_to_id.get(name)

    def is_collision_card(self, card_id: int) -> bool:
        return int(card_id) in self.collision_ids

    def clear_live(self) -> None:
        with self._lock:
            self._live.clear()
            self._pending.clear()

    def _top_matches(
        self,
        feature: np.ndarray,
        ids: Sequence[int],
        matrix: np.ndarray,
    ) -> tuple[Optional[int], float, float]:
        if len(ids) == 0 or matrix.shape[0] == 0:
            return None, -1.0, -1.0
        scores = matrix @ feature
        if scores.size == 1:
            return int(ids[0]), float(scores[0]), -1.0
        top2_idx = np.argpartition(-scores, 1)[:2]
        ordered = top2_idx[np.argsort(-scores[top2_idx])]
        return int(ids[int(ordered[0])]), float(scores[int(ordered[0])]), float(scores[int(ordered[1])])

    def match(self, feature: Optional[np.ndarray], *, allow_static: bool = True) -> dict[str, Any]:
        """依次检索局内活卡库与静态库，命中碰撞组时交由 rec.onnx 判定。"""
        miss = {
            "card_id": None,
            "key": None,
            "score": 0.0,
            "margin": 0.0,
            "source": "unknown",
            "reason": "no_feature",
        }
        if feature is None or not isinstance(feature, np.ndarray) or feature.ndim != 1:
            return miss

        static_id, static_top1, static_top2 = (
            self._top_matches(feature, self.static_ids, self.static_matrix)
            if allow_static
            else (None, -1.0, -1.0)
        )

        with self._lock:
            live_ids = list(self._live.keys())
            live_mat = np.stack(list(self._live.values()), axis=0) if live_ids else None

        if live_mat is not None:
            l_id, l_top1, l_top2 = self._top_matches(feature, live_ids, live_mat)
            if l_id is not None:
                if l_id in self.collision_ids and l_top1 >= LIVE_MIN_SCORE:
                    return {**miss, "score": l_top1, "reason": "collision_group"}
                static_rival = (
                    static_top1
                    if (static_id is not None and static_id != l_id)
                    else (static_top2 if static_id == l_id else -1.0)
                )
                effective_second = max(l_top2, static_rival)
                margin = l_top1 - effective_second if effective_second > -0.5 else l_top1
                min_req = LIVE_SINGLE_ENTRY_MIN_SCORE if len(live_ids) == 1 else LIVE_MIN_SCORE
                if (
                    l_top1 >= min_req
                    and (effective_second < -0.5 or margin >= LIVE_MIN_MARGIN)
                    and (static_rival < -0.5 or (l_top1 - static_rival) >= LIVE_STATIC_CROSS_MARGIN)
                ):
                    with self._lock:
                        if l_id in self._live:
                            self._live.move_to_end(l_id)
                    return {
                        "card_id": l_id,
                        "key": self.id_to_name.get(l_id),
                        "score": l_top1,
                        "margin": margin,
                        "source": "live_gallery",
                        "reason": "live_hit",
                    }

        if allow_static and static_id is not None:
            if static_id in self.collision_ids and static_top1 >= STATIC_MIN_SCORE:
                return {**miss, "score": static_top1, "reason": "collision_group"}
            margin = static_top1 - static_top2 if static_top2 > -0.5 else static_top1
            if static_top1 >= STATIC_MIN_SCORE and margin >= STATIC_MIN_MARGIN:
                return {
                    "card_id": static_id,
                    "key": self.id_to_name.get(static_id),
                    "score": static_top1,
                    "margin": margin,
                    "source": "static_gallery",
                    "reason": "static_hit",
                }
            return {**miss, "score": max(0.0, static_top1), "margin": max(0.0, margin), "reason": "low_score_or_margin"}

        return {**miss, "reason": "miss"}

    def _passes_clean_ocr_gates(
        self,
        *,
        card_id: int,
        feature: Optional[np.ndarray],
        source: str,
        clipped: bool,
        vis_width: int,
        is_partial: bool,
        min_char_prob: float,
        mean_char_prob: float,
        flashing: bool,
        partial_flash: bool,
        name_p75: float,
    ) -> tuple[bool, str]:
        if feature is None or not isinstance(feature, np.ndarray) or feature.ndim != 1:
            return False, "invalid_feature"
        if int(card_id) in self.collision_ids:
            return False, "collision_group"
        if source == "hand" and (clipped or int(vis_width) < ENROLL_HAND_MIN_VIS_WIDTH):
            return False, "occluded_or_narrow"
        if is_partial or float(min_char_prob) < ENROLL_MIN_CHAR_PROB or float(mean_char_prob) < ENROLL_MEAN_CHAR_PROB:
            return False, "ocr_quality_low"
        if flashing or partial_flash or float(name_p75) < ENROLL_MIN_NAME_P75:
            return False, "unclean_or_dimmed_frame"
        return True, "ok"

    def _commit_live_entry(self, card_id: int, feat: np.ndarray) -> None:
        cid = int(card_id)
        norm = float(np.linalg.norm(feat))
        if norm <= 1e-6:
            return
        unit = np.ascontiguousarray((feat / norm).astype(np.float32))
        self._live[cid] = unit
        self._live.move_to_end(cid)
        while len(self._live) > self.max_live_entries:
            self._live.popitem(last=False)

    def verify_or_evict(
        self,
        *,
        ocr_card_id: int,
        feature: Optional[np.ndarray],
        source: str = "hand",
        clipped: bool = False,
        vis_width: int = 188,
        is_partial: bool = False,
        min_char_prob: float = 1.0,
        mean_char_prob: float = 1.0,
        flashing: bool = False,
        partial_flash: bool = False,
        name_p75: float = 240.0,
    ) -> list[int]:
        """高质量 OCR 观测与活卡库冲突时驱逐旧条目。"""
        ok, _ = self._passes_clean_ocr_gates(
            card_id=ocr_card_id,
            feature=feature,
            source=source,
            clipped=clipped,
            vis_width=vis_width,
            is_partial=is_partial,
            min_char_prob=min_char_prob,
            mean_char_prob=mean_char_prob,
            flashing=flashing,
            partial_flash=partial_flash,
            name_p75=name_p75,
        )
        if not ok or feature is None:
            return []
        evicted: list[int] = []
        with self._lock:
            for existing_id in list(self._live.keys()):
                if existing_id == int(ocr_card_id):
                    continue
                sim = float(np.dot(self._live[existing_id], feature))
                if sim >= EVICT_CONFLICT_MIN_SCORE:
                    self._live.pop(existing_id, None)
                    self._pending.pop(existing_id, None)
                    self._eviction_count += 1
                    evicted.append(existing_id)
        return evicted

    def observe_for_enrollment(
        self,
        *,
        card_id: int,
        feature: Optional[np.ndarray],
        source: str = "hand",
        clipped: bool = False,
        vis_width: int = 188,
        is_partial: bool = False,
        min_char_prob: float = 1.0,
        mean_char_prob: float = 1.0,
        flashing: bool = False,
        partial_flash: bool = False,
        name_p75: float = 240.0,
    ) -> tuple[bool, str]:
        """校验观测质量、驱逐冲突项后入库（grid/detail 直写，hand 需 2 帧余弦共识）。"""
        ok, reason = self._passes_clean_ocr_gates(
            card_id=card_id,
            feature=feature,
            source=source,
            clipped=clipped,
            vis_width=vis_width,
            is_partial=is_partial,
            min_char_prob=min_char_prob,
            mean_char_prob=mean_char_prob,
            flashing=flashing,
            partial_flash=partial_flash,
            name_p75=name_p75,
        )
        if not ok or feature is None:
            return False, reason

        cid = int(card_id)
        self.verify_or_evict(
            ocr_card_id=cid,
            feature=feature,
            source=source,
            clipped=clipped,
            vis_width=vis_width,
            is_partial=is_partial,
            min_char_prob=min_char_prob,
            mean_char_prob=mean_char_prob,
            flashing=flashing,
            partial_flash=partial_flash,
            name_p75=name_p75,
        )

        with self._lock:
            if source in ("grid", "detail"):
                self._commit_live_entry(cid, feature)
                self._pending.pop(cid, None)
                return True, f"enrolled_{source}"

            prev = self._pending.get(cid)
            if prev is None:
                self._pending[cid] = feature.copy()
                return False, "pending_consensus"
            cos_sim = float(np.dot(prev, feature))
            if cos_sim >= ENROLL_CONSENSUS_MIN_COSINE:
                merged = 0.5 * (prev + feature)
                self._commit_live_entry(cid, merged)
                self._pending.pop(cid, None)
                return True, "enrolled_hand_consensus"
            self._pending[cid] = feature.copy()
            return False, "consensus_cosine_low"


def get_task_live_gallery(
    task_id: Any = None,
    base_dir: Optional[str | Path] = None,
    *,
    load_static: bool = True,
) -> LiveDeckArtGallery:
    """按 `(task_id, base_dir)` 隔离获取局内活卡库（LRU 上限 8 任务）。"""
    key = (task_id, _norm_base_dir(base_dir))
    with _GALLERY_LOCK:
        existing = _TASK_GALLERIES.get(key)
        if existing is not None:
            _TASK_GALLERIES.move_to_end(key)
            return existing
        gallery = LiveDeckArtGallery(base_dir=base_dir, load_static=load_static)
        _TASK_GALLERIES[key] = gallery
        while len(_TASK_GALLERIES) > MAX_GALLERY_TASKS:
            _TASK_GALLERIES.popitem(last=False)
        return gallery


def clear_task_live_gallery(task_id: Any = None, base_dir: Optional[str | Path] = None) -> None:
    with _GALLERY_LOCK:
        if task_id is None and base_dir is None:
            _TASK_GALLERIES.clear()
            return
        if base_dir is not None:
            _TASK_GALLERIES.pop((task_id, _norm_base_dir(base_dir)), None)
            return
        for key in [k for k in _TASK_GALLERIES if k[0] == task_id]:
            _TASK_GALLERIES.pop(key, None)
