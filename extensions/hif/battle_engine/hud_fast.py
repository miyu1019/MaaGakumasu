"""HIF 单帧 HUD 读取器（纯 cv2 + numpy，零 maa 导入）。"""
from __future__ import annotations

import re
import unicodedata
import zlib
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional

import cv2
import numpy as np

from extensions.hif import battle_vision, drink_vision, hud_vision

from .models import CardNameRecDecoder, resolve_resource_root
from .types import BoxXYWH, HudState

HUD_SLOT_X = 16
HUD_SLOT_SIZE = 56
HUD_COARSE_SIZE = 28
HUD_SIDEBAR_SLOTS: tuple[int, ...] = tuple(int(round(235.0 + 61.4 * k)) for k in range(8))
HUD_ADDITIONAL_USES_Y = 752
HUD_COARSE_FLOOR = 0.50
HUD_FINE_DX = (-1, 0, 1)
HUD_FINE_DY = (-2, -1, 0, 1, 2)

# 720x1280 基准：槽 7 下方 ⋮ 溢出三联白点坐标（统一透传自 hud_vision）。
OVERFLOW_DOT_X = hud_vision.OVERFLOW_DOT_X
OVERFLOW_DOT_YS = hud_vision.OVERFLOW_DOT_YS
OVERFLOW_GAP_YS = hud_vision.OVERFLOW_GAP_YS

# 720x1280 基准 ROI (x, y, w, h)
STAMINA_BAR_ROI = (513, 182, 113, 12)
TURN_COUNT_ROI = (34, 68, 56, 44)
RING_ATTR_MAP = {1: "vocal", 2: "dance", 3: "visual"}


def _fast_crop_crc(crop: np.ndarray) -> tuple[int, int, int]:
    contiguous = np.ascontiguousarray(crop)
    return int(crop.shape[1]), int(crop.shape[0]), int(zlib.crc32(memoryview(contiguous)) & 0xFFFFFFFF)


def _green_screen_mask(bgr: np.ndarray) -> np.ndarray:
    return ~((bgr[:, :, 0] < 15) & (bgr[:, :, 1] > 240) & (bgr[:, :, 2] < 15))


@lru_cache(maxsize=4)
def _load_hud_template_bank(image_root_str: str) -> dict[str, Any]:
    image_root = Path(image_root_str)
    all_specs = (
        *hud_vision.HUD_BUFF_TEMPLATES,
        *hud_vision.POINTER_TEMPLATES,
        *hud_vision.HUD_INTERNAL_BUFF_TEMPLATES,
        *hud_vision.HUD_FIXED_BADGE_TEMPLATES,
    )
    pointer_ids = {entry["id"] for entry in hud_vision.POINTER_TEMPLATES}
    fixed_ids = {entry["id"] for entry in hud_vision.HUD_FIXED_BADGE_TEMPLATES}

    entries: list[dict[str, Any]] = []
    for spec in all_specs:
        path = image_root / spec["template"]
        if not path.is_file():
            continue
        tpl = cv2.imread(str(path))
        if tpl is None or tpl.shape[:2] != (HUD_SLOT_SIZE, HUD_SLOT_SIZE):
            continue
        mask56 = _green_screen_mask(tpl)
        if int(mask56.sum()) < 100:
            continue
        # 最近邻降采样掩码并剔除降采样绿边。
        tpl28 = cv2.resize(tpl, (HUD_COARSE_SIZE, HUD_COARSE_SIZE), interpolation=cv2.INTER_AREA)
        mask28 = cv2.resize(mask56.astype(np.uint8), (HUD_COARSE_SIZE, HUD_COARSE_SIZE), interpolation=cv2.INTER_NEAREST) > 0
        mask28 &= ~((tpl28[:, :, 0] < 25) & (tpl28[:, :, 1] > 210) & (tpl28[:, :, 2] < 25))
        if int(mask28.sum()) < 30:
            continue
        vec28 = tpl28[mask28].astype(np.float32).ravel()
        vec28 = vec28 - float(vec28.mean())
        norm28 = float(np.linalg.norm(vec28))
        if norm28 <= 1e-6:
            continue
        vec28 = vec28 / norm28

        mask28_3 = np.repeat(mask28[:, :, None], 3, axis=2).ravel()
        t_dense = np.zeros(HUD_COARSE_SIZE * HUD_COARSE_SIZE * 3, dtype=np.float32)
        t_dense[mask28_3] = vec28
        m_dense = mask28_3.astype(np.float32)
        m_count = float(mask28_3.sum())

        tpl56_mask_u8 = np.repeat(mask56[:, :, None].astype(np.uint8) * 255, 3, axis=2)
        role = "pointer" if spec["id"] in pointer_ids else ("fixed_bottom" if spec["id"] in fixed_ids else "sidebar")
        entries.append(
            {
                "spec": spec,
                "role": role,
                "t_dense": t_dense,
                "m_dense": m_dense,
                "m_count": m_count,
                "tpl56": np.ascontiguousarray(tpl, dtype=np.uint8),
                "mask56_u8": np.ascontiguousarray(tpl56_mask_u8, dtype=np.uint8),
            }
        )

    def _pack_role(role_name: str) -> dict[str, Any]:
        group = tuple(e for e in entries if e["role"] == role_name)
        if not group:
            return {"entries": (), "T": None, "M": None, "counts": None}
        return {
            "entries": group,
            "T": np.ascontiguousarray(np.stack([e["t_dense"] for e in group], axis=1), dtype=np.float32),
            "M": np.ascontiguousarray(np.stack([e["m_dense"] for e in group], axis=1), dtype=np.float32),
            "counts": np.ascontiguousarray(np.array([e["m_count"] for e in group], dtype=np.float32)),
        }

    return {
        "pointer": _pack_role("pointer"),
        "sidebar": _pack_role("sidebar"),
        "fixed_bottom": _pack_role("fixed_bottom"),
    }


def detect_sidebar_overflow_dots(image: np.ndarray) -> bool:
    """检测 720x1280 槽 7 下方 ⋮ 溢出三点标记（统一委托给 hud_vision）。"""
    return bool(hud_vision.detect_sidebar_overflow_dots(image))


def read_stamina_bar_ratio(image: np.ndarray) -> Optional[float]:
    """按 720x1280 体力胶囊条读取填充比例：校验暗色槽框、兼容低体黄橙红，取最长连续填充段。"""
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[:2] != (1280, 720):
        return None
    x, y, w, h = STAMINA_BAR_ROI
    # 检验胶囊上下暗框（<=130），拒高光/非战斗背景；保留暗底合成单测与实机暗框兼容。
    top_band = image[y - 1 : y + 1, x + 4 : x + w - 4, :3].mean(axis=2)
    bot_band = image[y + h : y + h + 6, x + 4 : x + w - 4, :3].mean(axis=2)
    top_min = top_band.min(axis=0)
    bot_min = bot_band.min(axis=0)
    if float((top_min <= 130.0).mean()) < 0.70 or float((bot_min <= 130.0).mean()) < 0.70:
        return None

    bar = image[y : y + h, x : x + w, :3]
    hsv = cv2.cvtColor(bar, cv2.COLOR_BGR2HSV)
    h_ch, s_ch, v_ch = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    # 常规绿/青体力 + 低体力黄/橙/红（H<35 或 H>=165）。
    filled_px = (
        (((h_ch >= 35) & (h_ch <= 98) & (s_ch >= 55)) | (((h_ch < 35) | (h_ch >= 165)) & (s_ch >= 80)))
        & (v_ch >= 75)
    )
    col_filled = filled_px.mean(axis=0) >= 0.40
    best_run = cur_run = best_start = cur_start = 0
    for idx, is_filled in enumerate(col_filled):
        if is_filled:
            if cur_run == 0:
                cur_start = idx
            cur_run += 1
            if cur_run > best_run:
                best_run = cur_run
                best_start = cur_start
        else:
            cur_run = 0
    if best_run > 0:
        # 用同口径 HSV V（max(axis=2)）校验填充段相对上下暗框具备 >=25 亮度反差，兼容低体鲜红条并拒暗色非战斗块。
        sub_s = max(0, best_start - 4)
        sub_e = min(top_min.size, best_start + best_run - 4)
        if sub_e > sub_s:
            top_v_min = image[y - 1 : y + 1, x + 4 + sub_s : x + 4 + sub_e, :3].max(axis=2).min(axis=0).astype(np.float32)
            bot_v_min = image[y + h : y + h + 6, x + 4 + sub_s : x + 4 + sub_e, :3].max(axis=2).min(axis=0).astype(np.float32)
            int_v = bar[2:, sub_s + 4 : sub_e + 4].max(axis=2).mean(axis=0).astype(np.float32)
            if float((int_v - top_v_min).mean()) < 25.0 or float((int_v - bot_v_min).mean()) < 25.0:
                return None
    return round(max(0.0, min(1.0, float(best_run) / float(w))), 4)


def _fine_sqdiff_sim_56(image: np.ndarray, slot_x: int, slot_y: int, tpl_entry: dict[str, Any]) -> tuple[float, BoxXYWH]:
    img_h, img_w = int(image.shape[0]), int(image.shape[1])
    pad_x = max(abs(d) for d in HUD_FINE_DX)
    pad_y = max(abs(d) for d in HUD_FINE_DY)
    x0 = max(0, slot_x - pad_x)
    y0 = max(0, slot_y - pad_y)
    x1 = min(img_w, slot_x + HUD_SLOT_SIZE + pad_x)
    y1 = min(img_h, slot_y + HUD_SLOT_SIZE + pad_y)
    if (x1 - x0) < HUD_SLOT_SIZE or (y1 - y0) < HUD_SLOT_SIZE:
        return -1.0, (slot_x, slot_y, HUD_SLOT_SIZE, HUD_SLOT_SIZE)
    region = image[y0:y1, x0:x1, :3]
    # TM_SQDIFF_NORMED + mask 对齐 MaaFW method=10001。
    res = cv2.matchTemplate(region, tpl_entry["tpl56"], cv2.TM_SQDIFF_NORMED, mask=tpl_entry["mask56_u8"])
    min_val, _, min_loc, _ = cv2.minMaxLoc(res)
    if not np.isfinite(min_val):
        return -1.0, (slot_x, slot_y, HUD_SLOT_SIZE, HUD_SLOT_SIZE)
    sim = float(1.0 - min_val)
    return sim, (x0 + int(min_loc[0]), y0 + int(min_loc[1]), HUD_SLOT_SIZE, HUD_SLOT_SIZE)


def _parse_int_from_text(text: str, *, maximum: int = 9999) -> Optional[int]:
    if not text:
        return None
    norm = unicodedata.normalize("NFKC", text).strip()
    m = re.search(r"\d{1,4}", norm)
    if not m:
        return None
    val = int(m.group(0))
    return val if 0 <= val <= maximum else None


class FastHudReader:
    """单帧 HUD 读取器（侧栏 Buff/姿态、溢出、体力条、回合环与饮料槽缓存）。"""

    def __init__(
        self,
        *,
        base_dir: Optional[str | Path] = None,
        rec_decoder: Optional[CardNameRecDecoder] = None,
        drink_templates: Optional[dict] = None,
    ) -> None:
        self._res_root = resolve_resource_root(base_dir)
        self._bank = _load_hud_template_bank(str((self._res_root / "image").resolve()))
        self._rec_decoder = rec_decoder
        self._drink_templates = drink_templates
        self._drink_slot_cache: dict[int, tuple[tuple[int, int, int], dict[str, Any]]] = {}
        self._numeric_roi_cache: dict[str, tuple[tuple[int, int, int], Optional[int]]] = {}
        self._text_roi_cache: dict[str, tuple[tuple[int, int, int], tuple[str, float]]] = {}
        self._remaining_actions_cache: Optional[tuple[tuple[int, ...], Optional[int]]] = None

    def reset_caches(self) -> None:
        self._drink_slot_cache.clear()
        self._numeric_roi_cache.clear()
        self._text_roi_cache.clear()
        self._remaining_actions_cache = None

    def _read_cached_text_token(
        self,
        cache_key: str,
        image: np.ndarray,
        roi: tuple[int, int, int, int],
    ) -> list[dict[str, Any]]:
        if self._rec_decoder is None:
            return []
        crop = battle_vision._crop_bgr(image, roi)
        if crop is None:
            return []
        sig = _fast_crop_crc(crop)
        cached = self._text_roi_cache.get(cache_key)
        if cached is not None and cached[0] == sig:
            text, conf = cached[1]
        else:
            text, _, conf = self._rec_decoder.decode(crop, trim_vertical=False, pad_w=128)
            self._text_roi_cache[cache_key] = (sig, (text, conf))
        return [{"text": text, "confidence": conf, "box": list(roi)}] if text else []

    def _get_drink_templates(self) -> dict:
        if self._drink_templates is None:
            icon_root = self._res_root / "image" / "hif" / "hif_drink_icons"
            self._drink_templates = drink_vision.load_drink_templates(icon_root) if icon_root.is_dir() else {}
        return self._drink_templates

    def _read_cached_number(
        self,
        cache_key: str,
        image: np.ndarray,
        roi: tuple[int, int, int, int],
        *,
        maximum: int = 9999,
        format_name: Optional[str] = None,
        number_reader: Optional[Callable[[np.ndarray, tuple[int, int, int, int]], Optional[int]]] = None,
    ) -> Optional[int]:
        crop = battle_vision._crop_bgr(image, roi)
        if crop is None:
            return None
        sig = _fast_crop_crc(crop)
        cached = self._numeric_roi_cache.get(cache_key)
        if cached is not None and cached[0] == sig:
            return cached[1]
        val: Optional[int] = None
        if callable(number_reader):
            val = number_reader(image, roi)
        elif self._rec_decoder is not None:
            text, min_p, _ = self._rec_decoder.decode(crop, trim_vertical=False, pad_w=96)
            if min_p >= 0.55:
                if format_name is not None:
                    parsed = hud_vision.parse_buff_value_tokens(
                        [{"text": text, "confidence": float(min_p)}],
                        format_name,
                        min_confidence=0.55,
                    )
                    if not hud_vision.has_incompatible_buff_unit([parsed], format_name):
                        pval = parsed.get("value")
                        if isinstance(pval, int) and 0 <= pval <= maximum:
                            val = pval
                else:
                    val = _parse_int_from_text(text, maximum=maximum)
        self._numeric_roi_cache[cache_key] = (sig, val)
        return val

    def _remaining_actions_sig(self, image: np.ndarray, extra_uses_hint: Optional[int]) -> tuple[int, ...]:
        bx, by, bw, bh = hud_vision.ADDITIONAL_USES_BADGE_FLASH_ROI
        sx, sy, sw, sh = hud_vision.SKIP_WORD_SEARCH_ROI
        # 哈希覆盖徽标与完整右移数字区(x=12..104)、SKIP、手牌白闪带与详情预筛行，未变帧直接复用缓存。
        badge_x1 = min(int(image.shape[1]), max(bx + bw, 104))
        badge_crc = _fast_crop_crc(image[by : by + bh, bx : badge_x1, :3])[2]
        skip_crc = _fast_crop_crc(image[sy : sy + sh, sx : sx + sw, :3])[2]
        flash_crc = _fast_crop_crc(image[930:1060:4, 20:700:4, :3])[2]
        detail_crc = _fast_crop_crc(image[260:820:16, 160:560:8, :3])[2]
        hint_key = int(extra_uses_hint) if isinstance(extra_uses_hint, int) and not isinstance(extra_uses_hint, bool) else -1
        return (badge_crc, skip_crc, flash_crc, detail_crc, hint_key)

    def read_remaining_card_uses(
        self,
        image: np.ndarray,
        *,
        extra_uses_hint: Optional[int] = None,
        number_reader: Optional[Callable[[np.ndarray, tuple[int, int, int, int]], Optional[int]]] = None,
    ) -> Optional[int]:
        """读取当前回合剩余行动次数（含像素哈希缓存，未变帧 <0.05 ms 复用）。"""
        if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[:2] != (1280, 720):
            return None
        sig = self._remaining_actions_sig(image, extra_uses_hint)
        cached = self._remaining_actions_cache
        if cached is not None and cached[0] == sig:
            return cached[1]

        ocr_fallback: Optional[Callable[[np.ndarray, list[int]], Any]] = None
        if callable(number_reader):
            def _read_digit_roi(img: np.ndarray, roi: list[int]) -> Optional[int]:
                return number_reader(img, (int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3])))

            ocr_fallback = _read_digit_roi
        elif self._rec_decoder is not None:
            def _decode_digit_roi(img: np.ndarray, roi: list[int]) -> tuple[str, float]:
                crop = battle_vision._crop_bgr(img, roi)
                if crop is None:
                    return "", 0.0
                text, min_p, _ = self._rec_decoder.decode(crop, trim_vertical=False, pad_w=96)
                return text, min_p

            ocr_fallback = _decode_digit_roi

        val = hud_vision.detect_remaining_card_uses(
            image,
            ocr_reader=ocr_fallback,
            extra_uses_hint=extra_uses_hint,
        )
        self._remaining_actions_cache = (sig, val)
        return val

    def scan_drink_slots(self, image: np.ndarray) -> tuple[dict[str, Any], ...]:
        """扫描 4 槽饮料栏（按像素摘要缓存未变动槽位）。"""
        slots_out: list[dict[str, Any]] = []
        templates = None
        for idx, slot_x in enumerate(drink_vision.BAR_SLOT_XS):
            crop = battle_vision.battle_slot_crop(
                image,
                slot_x,
                box_y=drink_vision.BATTLE_BAR_SLOT_Y,
                size=drink_vision.BAR_SLOT_SIZE,
                inset=drink_vision.BAR_SLOT_INSET,
            )
            if crop is None:
                slots_out.append(
                    {
                        "slot": idx,
                        "occupied": False,
                        "matched_name": None,
                        "score": 0.0,
                        "collision_ambiguous": False,
                        "second_name": None,
                        "cached": False,
                    }
                )
                continue
            sig = _fast_crop_crc(crop)
            cached = self._drink_slot_cache.get(idx)
            if cached is not None and cached[0] == sig:
                slots_out.append({**cached[1], "cached": True})
                continue
            occupied = drink_vision._slot_crop_has_drink(crop)
            if not occupied:
                entry = {
                    "slot": idx,
                    "occupied": False,
                    "matched_name": None,
                    "score": 0.0,
                    "margin": 0.0,
                    "collision_ambiguous": False,
                    "second_name": None,
                }
            else:
                if templates is None:
                    templates = self._get_drink_templates()
                verdict = drink_vision.classify_battle_slot_drink(crop, target_names=set(), templates=templates)
                entry = {
                    "slot": idx,
                    "occupied": True,
                    "matched_name": verdict.get("matched_name"),
                    "score": float(verdict.get("score") or 0.0),
                    "margin": float(verdict.get("margin") or 0.0),
                    "collision_ambiguous": bool(verdict.get("collision_ambiguous", False)),
                    "second_name": verdict.get("second_name"),
                }
            self._drink_slot_cache[idx] = (sig, entry)
            slots_out.append({**entry, "cached": False})
        return tuple(slots_out)

    def _scan_slots_batch(
        self,
        image: np.ndarray,
        slot_coords: tuple[tuple[int, int], ...],
        pack: dict[str, Any],
        *,
        top_k: int = 2,
    ) -> list[dict[str, Any]]:
        entries: tuple[dict[str, Any], ...] = pack["entries"]
        if not entries or not slot_coords:
            return []
        T = pack["T"]
        M = pack["M"]
        counts = pack["counts"]

        valid_coords: list[tuple[int, int]] = []
        vecs: list[np.ndarray] = []
        for sx, sy in slot_coords:
            crop56 = battle_vision._crop_bgr(image, (sx, sy, HUD_SLOT_SIZE, HUD_SLOT_SIZE))
            if crop56 is None:
                continue
            slot28 = cv2.resize(crop56, (HUD_COARSE_SIZE, HUD_COARSE_SIZE), interpolation=cv2.INTER_AREA)
            vecs.append(slot28.astype(np.float32).ravel())
            valid_coords.append((sx, sy))
        if not vecs:
            return []

        # 批量计算掩码内零均值余弦相似度。
        Q = np.stack(vecs, axis=0)
        num = Q @ T
        sum_q = Q @ M
        sum_q2 = (Q * Q) @ M
        var_q = np.maximum(0.0, sum_q2 - (sum_q * sum_q) / counts[None, :])
        denom = np.sqrt(var_q)
        scores = np.where(denom > 1e-6, num / np.maximum(denom, 1e-6), -1.0)

        hits: list[dict[str, Any]] = []
        max_candidates = max(top_k, min(len(entries), top_k * 2))
        for row_idx, (sx, sy) in enumerate(valid_coords):
            row = scores[row_idx]
            order = np.argsort(-row)
            selected_indices: list[int] = []
            seen_keys: set[str] = set()
            # 保留至少 top_k 个不同 buff_key/id 候选，防止同键亮/暗双模板占满 top-2 挤出竞争 Buff。
            for raw_idx in order:
                tpl_idx = int(raw_idx)
                if float(row[tpl_idx]) < HUD_COARSE_FLOOR:
                    break
                spec = entries[tpl_idx]["spec"]
                key_id = str(spec.get("buff_key") or spec.get("id") or tpl_idx)
                if len(selected_indices) < max_candidates and (len(seen_keys) < top_k or key_id in seen_keys):
                    selected_indices.append(tpl_idx)
                    seen_keys.add(key_id)
                if len(seen_keys) >= top_k and len(selected_indices) >= max_candidates:
                    break
            for tpl_idx in selected_indices:
                entry = entries[tpl_idx]
                sim, box = _fine_sqdiff_sim_56(image, sx, sy, entry)
                spec = entry["spec"]
                margin = float(spec.get("ambiguity_margin", hud_vision.BUFF_AMBIGUITY_MARGIN))
                if sim >= float(spec["threshold"]) - margin:
                    hits.append(
                        {
                            "id": spec["id"],
                            "box": list(box),
                            "score": sim,
                            "definition": spec,
                            "threshold": float(spec["threshold"]),
                            "ambiguity_margin": margin,
                        }
                    )
        return hits

    def read_hud(
        self,
        image: np.ndarray,
        *,
        remaining_turns_hint: Optional[int] = None,
        allowed_ring_totals: Optional[tuple[int, ...]] = (9, 12),
        read_drinks: bool = True,
        read_buff_values: bool = False,
        number_reader: Optional[Callable[[np.ndarray, tuple[int, int, int, int]], Optional[int]]] = None,
        extra_uses_hint: Optional[int] = None,
    ) -> HudState:
        if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[:2] != (1280, 720):
            return HudState()

        pointer_candidates = self._scan_slots_batch(
            image,
            ((HUD_SLOT_X, HUD_SIDEBAR_SLOTS[0]),),
            self._bank["pointer"],
            top_k=2,
        )
        # stance_neutral 实机 ROI 纵向范围更宽 (y=210..300)，若主槽未命中补扫上方偏移位。
        if not pointer_candidates:
            neutral_entries = tuple(
                e for e in self._bank["pointer"]["entries"] if e["spec"].get("id") == "stance_neutral"
            )
            if neutral_entries:
                neutral_entry = neutral_entries[0]
                spec = neutral_entry["spec"]
                margin = float(spec.get("ambiguity_margin", hud_vision.POINTER_AMBIGUITY_MARGIN))
                for ny in (214, 224, 242):
                    sim, box = _fine_sqdiff_sim_56(image, HUD_SLOT_X, ny, neutral_entry)
                    if sim >= float(spec["threshold"]) - margin:
                        pointer_candidates.append(
                            {
                                "id": spec["id"],
                                "box": list(box),
                                "score": sim,
                                "definition": spec,
                                "threshold": float(spec["threshold"]),
                                "ambiguity_margin": margin,
                            }
                        )
                        break
        sidebar_hits = self._scan_slots_batch(
            image,
            tuple((HUD_SLOT_X, sy) for sy in HUD_SIDEBAR_SLOTS),
            self._bank["sidebar"],
            top_k=2,
        )
        additional_hits = self._scan_slots_batch(
            image,
            ((HUD_SLOT_X, HUD_ADDITIONAL_USES_Y),),
            self._bank["fixed_bottom"],
            top_k=1,
        )

        pointer_res = hud_vision.resolve_pointer_candidates(pointer_candidates, buff_hits=sidebar_hits)
        pointer_state = pointer_res.get("canonical_state")
        pointer_neutral = bool(pointer_res.get("neutral", False))
        raw_pbox = pointer_res.get("box")
        pointer_box: Optional[BoxXYWH] = (
            (int(raw_pbox[0]), int(raw_pbox[1]), int(raw_pbox[2]), int(raw_pbox[3]))
            if raw_pbox is not None
            else None
        )

        def _family_value_reader(box: list[int], spec: dict[str, Any]) -> list[list[dict[str, Any]]]:
            offset = spec.get("roi_offset")
            if not offset or self._rec_decoder is None:
                return []
            roi = hud_vision.compute_offset_roi(box, offset)
            if roi is None:
                return []
            toks = self._read_cached_text_token(
                f"fam:{spec['id']}:{roi[0]}:{roi[1]}",
                image,
                (roi[0], roi[1], roi[2], roi[3]),
            )
            return [toks] if toks else []

        accepted_buffs, had_ambiguity = hud_vision.resolve_buff_template_groups(
            sidebar_hits,
            value_reader=_family_value_reader if self._rec_decoder is not None else None,
            deduplicate_keys=True,
        )
        buffs: dict[str, int] = {}
        buff_boxes: dict[str, BoxXYWH] = {}
        buff_scores: dict[str, float] = {}
        for item in accepted_buffs:
            spec = item["definition"]
            bkey = str(spec["buff_key"])
            bbox = item["box"]
            box_tuple: BoxXYWH = (int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3]))
            buff_boxes[bkey] = box_tuple
            buff_scores[bkey] = float(item["score"])
            if read_buff_values and spec.get("roi_offset"):
                val_roi = hud_vision.compute_offset_roi(box_tuple, spec["roi_offset"])
                val = (
                    self._read_cached_number(
                        f"buff:{bkey}:{box_tuple[1]}",
                        image,
                        (val_roi[0], val_roi[1], val_roi[2], val_roi[3]),
                        format_name=str(spec.get("format") or "integer"),
                        number_reader=number_reader,
                    )
                    if val_roi is not None
                    else None
                )
                buffs[bkey] = int(val) if val is not None else 1
            else:
                # 未读数值时以 1 占位表示图标在屏。
                buffs[bkey] = 1

        additional_detected = any(
            float(h["score"]) >= float(h["threshold"]) for h in additional_hits
        )

        overflow_dots = detect_sidebar_overflow_dots(image)
        ignored_boxes = (pointer_box,) if pointer_box is not None else ()
        sidebar_truncated = (
            False
            if (overflow_dots or had_ambiguity)
            else hud_vision.detect_buff_sidebar_truncated(
                image,
                list(buff_boxes.values()),
                ignored_boxes=ignored_boxes,
            )
        )
        buff_overflow = bool(overflow_dots or sidebar_truncated or had_ambiguity)

        stamina_ratio = read_stamina_bar_ratio(image)
        extra_state = battle_vision.extra_turn_badge_state(image)
        if extra_state == "absent":
            extra_turns: Optional[int] = 0
        elif extra_state == "present":
            tight = battle_vision.extra_turn_blue_tight_roi(image)
            target_roi = (tight[0], tight[1], tight[2], tight[3]) if tight else battle_vision.EXTRA_TURN_ROI
            extra_turns = self._read_cached_number(
                "extra_turns",
                image,
                target_roi,
                maximum=20,
                number_reader=number_reader,
            )
        else:
            extra_turns = None

        remaining_turns = remaining_turns_hint
        if remaining_turns is None and (self._rec_decoder is not None or callable(number_reader)):
            remaining_turns = self._read_cached_number(
                "remaining_turns",
                image,
                TURN_COUNT_ROI,
                maximum=30,
                number_reader=number_reader,
            )

        color_attr_code = battle_vision.exam_attribute_color(image)
        attribute = hud_vision.RING_ATTR_TO_CANONICAL.get(color_attr_code) if color_attr_code else None
        remaining_types: tuple[int, ...] = ()
        ring_final_attr: Optional[str] = None
        if isinstance(remaining_turns, int) and remaining_turns >= 1:
            ring = battle_vision.exam_turn_ring(
                image,
                remaining_turns,
                color_attr_code,
                allow_color_attribute=(color_attr_code is None),
                allowed_totals=allowed_ring_totals,
            )
            if isinstance(ring, dict) and ring.get("remaining_types"):
                remaining_types = tuple(int(v) for v in ring["remaining_types"])
                ring_final_attr = RING_ATTR_MAP.get(remaining_types[-1])
                if attribute is None:
                    attribute = RING_ATTR_MAP.get(remaining_types[0])

        drink_slots = self.scan_drink_slots(image) if read_drinks else ()
        remaining_card_uses = self.read_remaining_card_uses(
            image,
            extra_uses_hint=extra_uses_hint,
            number_reader=number_reader,
        )

        return HudState(
            remaining_turns=remaining_turns,
            extra_turns=extra_turns,
            stamina_ratio=stamina_ratio,
            buffs=buffs,
            buff_overflow=buff_overflow,
            pointer_state=pointer_state,
            ring_final_attr=ring_final_attr,
            remaining_types=remaining_types,
            drink_slots=drink_slots,
            buff_boxes=buff_boxes,
            buff_scores=buff_scores,
            additional_card_uses_detected=additional_detected,
            pointer_neutral=pointer_neutral,
            pointer_box=pointer_box,
            attribute=attribute,
            remaining_card_uses=remaining_card_uses,
        )
