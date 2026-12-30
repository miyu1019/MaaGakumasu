"""HIF 本战离线视觉/OCR/留饮合成压测基准工具（纯 Python + numpy + cv2，严格零 maa 依赖）。

用法：
  python -X utf8 -B tools/hif_vision_bench.py --check
  python -X utf8 -B tools/hif_vision_bench.py --suite all --seed 42 --json
  python -X utf8 -B tools/hif_vision_bench.py --real-manifest path/to/manifest.json --check
"""
from __future__ import annotations

import sys
import json
import math
import time
import argparse
from pathlib import Path
from typing import Any, Optional
from collections import defaultdict

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from extensions.hif import drink_keep as dk  # noqa: E402
from extensions.hif import drink_vision as dv  # noqa: E402
from extensions.hif import battle_vision as bv  # noqa: E402
from extensions.hif import card_fallback as cf  # noqa: E402

SUITE_NAMES: tuple[str, ...] = (
    "extra_turn",
    "hand_panel",
    "drink_vision",
    "drink_keep",
    "card_fallback",
    "custom_badge",
)

# 5×7 纯 numpy 像素字模（用于合成 +1..+12 额外回合胶囊，零字体/cv2 依赖）。
_GLYPH_5X7: dict[str, tuple[str, ...]] = {
    "+": (".....", "..#..", "..#..", "#####", "..#..", "..#..", "....."),
    "0": (".###.", "#..##", "#.#.#", "#.#.#", "##..#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "..##.", ".#...", "#....", "#####"),
    "3": (".###.", "#...#", "....#", "..##.", "....#", "#...#", ".###."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": (".###.", "#....", "####.", "#...#", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##.."),
}

# 与 card_fallback._OCR_CONFUSABLE_TABLE 对齐的 12 类实证 CJK/假名误字 + 多字组合 一人→ーズ。
_CJK_CONFUSABLE_CASES: tuple[tuple[str, str], ...] = (
    ("夕", "タ"), ("一", "ー"), ("爱", "愛"), ("现", "現"),
    ("线", "線"), ("儿", "ル"), ("妇", "好"), ("彼", "線"),
    ("琪", "現"), ("要", "愛"), ("在", "仕"), ("章", "草"),
    ("一人", "ーズ"),
)
_CF_AND_VS_CHARS: tuple[str, ...] = (
    "\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad", "\ufe0e", "\ufe0f", "\U000e0100",
)


def _has_cv2() -> bool:
    return (
        cv2 is not None
        and hasattr(cv2, "imread")
        and hasattr(cv2, "resize")
        and hasattr(cv2, "matchTemplate")
        and hasattr(cv2, "connectedComponentsWithStats")
    )


def _resolve_resource_root(repo_root: Path = REPO_ROOT) -> Path:
    runtime = repo_root / "resource" / "base"
    return runtime if (runtime / "image" / "hif").is_dir() else (repo_root / "assets" / "resource" / "base")


def _rate(numerator: int, denominator: int) -> float:
    return round(float(numerator) / float(denominator), 6) if denominator > 0 else 0.0


class _BinaryCounter:
    __slots__ = ("tp", "fp", "tn", "fn")

    def __init__(self) -> None:
        self.tp = self.fp = self.tn = self.fn = 0

    def record(self, predicted: bool, expected: bool) -> None:
        if expected:
            self.tp += int(bool(predicted))
            self.fn += int(not predicted)
        else:
            self.fp += int(bool(predicted))
            self.tn += int(not predicted)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tp": self.tp,
            "fp": self.fp,
            "tn": self.tn,
            "fn": self.fn,
            "precision": _rate(self.tp, self.tp + self.fp) if (self.tp + self.fp) else 1.0,
            "recall": _rate(self.tp, self.tp + self.fn) if (self.tp + self.fn) else 1.0,
            "accuracy": _rate(self.tp + self.tn, self.tp + self.fp + self.tn + self.fn),
        }


def _evaluate_thresholds(metrics: dict[str, Any], thresholds: dict[str, tuple[str, float]]) -> list[str]:
    failures: list[str] = []
    for key, (op, limit) in thresholds.items():
        val = metrics.get(key)
        if val is None or isinstance(val, bool) or not math.isfinite(float(val)):
            failures.append(f"{key}: invalid value {val!r}")
            continue
        fval = float(val)
        if op == ">=" and fval < limit - 1e-12:
            failures.append(f"{key}={fval:.4f} < {limit:.4f}")
        elif op == "<=" and fval > limit + 1e-12:
            failures.append(f"{key}={fval:.4f} > {limit:.4f}")
    return failures


def _build_suite_result(
    t0: float,
    metrics: dict[str, Any],
    thresholds: dict[str, tuple[str, float]],
    extra_failures: Optional[list[str]] = None,
) -> dict[str, Any]:
    failures = _evaluate_thresholds(metrics, thresholds) + list(extra_failures or ())
    return {
        "passed": not failures,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "metrics": metrics,
        "thresholds": {k: f"{op} {v}" for k, (op, v) in thresholds.items()},
        "failures": failures,
    }


def _apply_photo_jitter(
    patch: np.ndarray,
    rng: np.random.Generator,
    *,
    brightness_range: tuple[float, float] = (-6.0, 6.0),
    gamma_range: tuple[float, float] = (1.0, 1.0),
    noise_sigma: float = 2.0,
) -> np.ndarray:
    arr = patch.astype(np.float32)
    gamma = float(rng.uniform(*gamma_range))
    if abs(gamma - 1.0) > 1e-4:
        arr = 255.0 * np.power(np.clip(arr / 255.0, 0.0, 1.0), gamma)
    bright = float(rng.uniform(*brightness_range))
    if abs(bright) > 1e-4:
        arr += bright
    if noise_sigma > 0.0:
        arr += rng.normal(0.0, noise_sigma, arr.shape).astype(np.float32)
    return np.clip(np.rint(arr), 0, 255).astype(np.uint8)


# ---------------------------------------------------------------------------
# Suite 1: extra_turn
# ---------------------------------------------------------------------------

def _render_extra_turn_text_mask(text: str) -> np.ndarray:
    """将 +1..+12 渲染为高 14px 布尔字模，双位数水平紧凑加粗适配胶囊内区。"""
    gap = 2
    glyphs = []
    compact = len(text) >= 3
    for ch in text:
        mat = np.array([[c == "#" for c in row] for row in _GLYPH_5X7[ch]], dtype=bool)
        if compact:
            scaled = np.repeat(mat, 2, axis=0)
            padded = np.zeros((scaled.shape[0], scaled.shape[1] + 2), dtype=bool)
            padded[:, : scaled.shape[1]] |= scaled
            padded[:, 1 : scaled.shape[1] + 1] |= scaled
            glyphs.append(padded)
        else:
            glyphs.append(np.repeat(np.repeat(mat, 2, axis=0), 2, axis=1))
    canvas = np.zeros((14, sum(g.shape[1] for g in glyphs) + gap * (len(glyphs) - 1)), dtype=bool)
    cursor = 0
    for g in glyphs:
        canvas[:, cursor : cursor + g.shape[1]] = g
        cursor += g.shape[1] + gap
    return canvas


def _make_extra_turn_pill_frame(
    value: int,
    rng: np.random.Generator,
    *,
    dx: int = 0,
    dy: int = 0,
    frame_buf: Optional[np.ndarray] = None,
) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    rx, ry, rw, rh = bv.EXTRA_TURN_ROI
    bg = ((35, 30, 50), (65, 40, 85), (45, 70, 55), (50, 55, 75))[int(rng.integers(0, 4))]
    frame = frame_buf if frame_buf is not None else np.zeros((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.uint8)
    patch = np.empty((rh, rw, 3), dtype=np.uint8)
    patch[:, :] = bg

    # 圆角胶囊覆盖 rel x∈[1+dx, 57+dx), y∈[1+dy, 36+dy)，保证四条内白带在 ±1px 位移下完整落于白底。
    px0, px1 = max(0, 1 + dx), min(rw, 57 + dx)
    py0, py1 = max(0, 1 + dy), min(rh, 36 + dy)
    yy, xx = np.ogrid[:rh, :rw]
    rad = 5
    in_x, in_y = (xx >= px0) & (xx < px1), (yy >= py0) & (yy < py1)
    inner_rect = ((xx >= px0 + rad) & (xx < px1 - rad) & in_y) | (in_x & (yy >= py0 + rad) & (yy < py1 - rad))
    corners = (
        ((xx - (px0 + rad)) ** 2 + (yy - (py0 + rad)) ** 2 <= rad * rad)
        | ((xx - (px1 - 1 - rad)) ** 2 + (yy - (py0 + rad)) ** 2 <= rad * rad)
        | ((xx - (px0 + rad)) ** 2 + (yy - (py1 - 1 - rad)) ** 2 <= rad * rad)
        | ((xx - (px1 - 1 - rad)) ** 2 + (yy - (py1 - 1 - rad)) ** 2 <= rad * rad)
    )
    patch[inner_rect | (in_x & in_y & corners)] = int(rng.integers(248, 256))

    text_mask = _render_extra_turn_text_mask(f"+{value}")
    th, tw = text_mask.shape
    gx = max(8, min(rw - tw - 10, 3 + (47 - tw) // 2 + dx))
    gy = max(8, min(rh - th - 9, 2 + (32 - th) // 2 + dy))
    ink_bgr = (int(rng.integers(230, 255)), int(rng.integers(150, 180)), int(rng.integers(20, 58)))
    patch[gy : gy + th, gx : gx + tw][text_mask] = ink_bgr
    frame[ry : ry + rh, rx : rx + rw] = _apply_photo_jitter(
        patch, rng, brightness_range=(-5.0, 4.0), gamma_range=(0.94, 1.05), noise_sigma=2.0,
    )
    return frame, (rx + gx, ry + gy, rx + gx + tw, ry + gy + th)


def _make_stage_glare_frame(
    glare_kind: str,
    rng: np.random.Generator,
    *,
    frame_buf: Optional[np.ndarray] = None,
) -> np.ndarray:
    rx, ry, rw, rh = bv.EXTRA_TURN_ROI
    frame = frame_buf if frame_buf is not None else np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 30, dtype=np.uint8)
    patch = np.full((rh, rw, 3), 35, dtype=np.uint8)
    blue_ink = (int(rng.integers(228, 255)), int(rng.integers(150, 182)), int(rng.integers(20, 55)))

    if glare_kind == "pure_white_flash":
        patch[:, :] = int(rng.integers(244, 256))
    elif glare_kind == "stage_blue_white_beam":
        patch[:, :] = (250, 250, 250)
        patch[0:18, 0:26] = blue_ink
        patch[0:9, 10:44] = blue_ink
    elif glare_kind == "pale_cyan_drift":
        patch[1:37, 1:58] = (248, 248, 248)
        drift = ((190, 175, 105), (210, 200, 100), (225, 205, 165), (185, 160, 95))[int(rng.integers(0, 4))]
        patch[10:26, 12:38] = drift
    elif glare_kind == "edge_broken_glare":
        # 右外带仅 ~45% 白光（非全黑合成桩），触发四内边门禁拒判。
        patch[1:30, 1:51] = (249, 249, 249)
        patch[10:22, 14:36] = blue_ink
        patch[13:18, 51:55] = (248, 248, 248)
        patch[30:rh, :] = (50, 45, 60)
    elif glare_kind == "blue_border_lens_flare":
        patch[:, :] = blue_ink
        patch[7:31, 8:48] = (252, 252, 252)
    else:
        raise ValueError(f"Unknown glare_kind: {glare_kind}")

    frame[ry : ry + rh, rx : rx + rw] = _apply_photo_jitter(patch, rng, brightness_range=(-3.0, 3.0), noise_sigma=1.5)
    return frame


def run_extra_turn_suite(rng: np.random.Generator, *, full: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    rx, ry, rw, rh = bv.EXTRA_TURN_ROI
    roi_area = rw * rh
    samples_per_val = 12 if full else 5
    glare_per_class = 20 if full else 10
    absent_count = 24 if full else 12

    pos_total = pos_hits = tight_hits = 0
    frame_buf = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 30, dtype=np.uint8)
    for val in range(1, 13):
        for idx in range(samples_per_val):
            dx, dy = (-1, 0, 1)[idx % 3], (-1, 0, 1)[(idx // 3) % 3]
            frame, (gx0, gy0, gx1, gy1) = _make_extra_turn_pill_frame(val, rng, dx=dx, dy=dy, frame_buf=frame_buf)
            pos_total += 1
            pos_hits += int(bv.extra_turn_badge_state(frame) == "present")
            tight = bv.extra_turn_blue_tight_roi(frame)
            if tight is not None:
                tx, ty, tw, th = tight
                if (
                    tx >= rx and ty >= ry and tx + tw <= rx + rw and ty + th <= ry + rh
                    and tx <= gx0 and ty <= gy0 and tx + tw >= gx1 and ty + th >= gy1
                    and (tw * th) < roi_area
                ):
                    tight_hits += 1

    glare_classes = (
        "pure_white_flash", "stage_blue_white_beam", "pale_cyan_drift",
        "edge_broken_glare", "blue_border_lens_flare",
    )
    glare_total = glare_fp = 0
    glare_fp_by_class: dict[str, int] = {}
    for gkind in glare_classes:
        cls_fp = 0
        for _ in range(glare_per_class):
            glare_total += 1
            if bv.extra_turn_badge_state(_make_stage_glare_frame(gkind, rng, frame_buf=frame_buf)) == "present":
                glare_fp += 1
                cls_fp += 1
        glare_fp_by_class[gkind] = cls_fp

    absent_hits = absent_tight_none = 0
    for _ in range(absent_count):
        patch = np.empty((rh, rw, 3), dtype=np.uint8)
        patch[:, :] = rng.integers(15, 110, size=(3,), dtype=np.uint8)
        frame_buf[ry : ry + rh, rx : rx + rw] = _apply_photo_jitter(patch, rng, brightness_range=(-5.0, 5.0), noise_sigma=3.0)
        absent_hits += int(bv.extra_turn_badge_state(frame_buf) == "absent")
        absent_tight_none += int(bv.extra_turn_blue_tight_roi(frame_buf) is None)

    metrics = {
        "positive_samples": pos_total,
        "positive_tpr": _rate(pos_hits, pos_total),
        "tight_roi_accuracy": _rate(tight_hits, pos_total),
        "glare_classes": len(glare_classes),
        "glare_samples": glare_total,
        "glare_fp": glare_fp,
        "glare_fpr": _rate(glare_fp, glare_total),
        "glare_fp_by_class": glare_fp_by_class,
        "absent_samples": absent_count,
        "absent_accuracy": _rate(absent_hits, absent_count),
        "absent_tight_roi_reject_rate": _rate(absent_tight_none, absent_count),
    }
    thresholds = {
        "positive_tpr": (">=", 0.95),
        "tight_roi_accuracy": (">=", 0.95),
        "glare_fpr": ("<=", 0.0),
        "absent_accuracy": (">=", 0.95),
    }
    return _build_suite_result(t0, metrics, thresholds)


# ---------------------------------------------------------------------------
# Suite 2: hand_panel
# ---------------------------------------------------------------------------

def _draw_detail_panel(
    frame: np.ndarray,
    *,
    panel_top: int = 550,
    dx: int = 0,
    title_pattern_id: Optional[int] = None,
    glyph_shift: tuple[int, int] = (0, 0),
    panel_brightness: int = 0,
) -> list[int]:
    """绘制详情白板（满足 panel_title_roi 顶/左右灰边与白底标题区契约）。"""
    left_x, right_x, bottom_y = 90 + dx, 629 + dx, 820
    gray_v = int(np.clip(205 + panel_brightness, 182, 228))
    white_v = int(np.clip(250 + panel_brightness, 243, 255))
    frame[panel_top:bottom_y, left_x:right_x] = white_v
    frame[panel_top : panel_top + 3, left_x:right_x] = gray_v
    frame[panel_top:bottom_y, left_x : left_x + 5] = gray_v
    frame[panel_top:bottom_y, left_x + 534 : left_x + 539] = gray_v
    title_roi = [120 + dx, panel_top + 8, 480, 48]

    if title_pattern_id is not None:
        gdx, gdy = glyph_shift
        tx, ty = title_roi[0] + 18 + gdx, title_roi[1] + 12 + gdy
        ink_v = int(np.clip(45 + panel_brightness, 15, 95))
        pat_rng = np.random.default_rng(10000 + title_pattern_id * 97)
        for ci in range(6 + (title_pattern_id % 4)):
            cx = tx + ci * 28
            bitmap = pat_rng.integers(0, 2, size=(5, 5), dtype=np.uint8)
            bitmap[2, :] = 1
            block = np.repeat(np.repeat(bitmap, 4, axis=0), 4, axis=1)
            sub = frame[ty : ty + 20, cx : cx + 20]
            if sub.shape[:2] == block.shape:
                sub[block > 0] = ink_v
    return title_roi


def _draw_select_badge(frame: np.ndarray, box: list[int], *, orange: bool = True) -> None:
    cx = int(box[0] + box[2] / 2)
    x0, x1 = max(0, cx - 36), min(bv.FRAME_WIDTH, cx + 36)
    frame[1116:1148, x0:x1] = (30, 145, 245) if orange else (210, 225, 235)
    if orange and x1 - x0 >= 30:
        frame[1126:1138, x0 + 12 : x1 - 12 : 3] = (248, 248, 248)


def run_hand_panel_suite(rng: np.random.Generator, *, full: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()

    # 1) trim_overwide_hand_box: 过宽框 221..260 vs 双卡合并框 >=311 及边界负例
    trim_c = _BinaryCounter()
    merged_total = merged_mis_trimmed = 0
    for w in range(221, 261):
        out = bv.trim_overwide_hand_box([80, 890, w, int(rng.integers(235, 261))], score=float(rng.uniform(0.80, 0.99)))
        trim_c.record(out[2] == bv.HAND_CARD_WIDTH, True)
    for w in range(311, 421, 5):
        merged_total += 1
        trimmed = bv.trim_overwide_hand_box([60, 890, w, 248], score=0.95)[2] != w
        merged_mis_trimmed += int(trimmed)
        trim_c.record(trimmed, False)
    for w in (175, 188, 200, 215, 220, 261, 275, 290, 310):
        trim_c.record(bv.trim_overwide_hand_box([80, 890, w, 245], score=0.95)[2] != w, False)
    for bad_score in (0.50, 0.79, None, float("nan"), True, False):
        trim_c.record(bv.trim_overwide_hand_box([80, 890, 240, 245], score=bad_score)[2] != 240, False)
    for bad_h in (210, 234, 261, 290):
        trim_c.record(bv.trim_overwide_hand_box([80, 890, 240, bad_h], score=0.95)[2] != 240, False)
    trim_stats = {
        **trim_c.to_dict(),
        "merged_box_samples": merged_total,
        "merged_box_mis_trim_rate": _rate(merged_mis_trimmed, merged_total),
    }

    # 2) is_detail_panel_false_card: 详情白板左半假飞牌 vs 底栏真手牌 / 右半框 / 无白板
    detail_c = _BinaryCounter()
    work_frame = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 75, dtype=np.uint8)
    for idx in range(16 if full else 6):
        dx, ptop = (-6, -3, 0, 3, 6)[idx % 5], 510 + (idx % 6) * 18
        work_frame[250:860, 80:642] = 75
        _draw_detail_panel(work_frame, panel_top=ptop, dx=dx, title_pattern_id=idx)
        pos_box = [90 + dx + int(rng.integers(-3, 4)), ptop + int(rng.integers(-3, 4)), int(rng.integers(165, 235)), 820 - ptop]
        detail_c.record(bv.is_detail_panel_false_card(work_frame, pos_box), True)
        for neg_box in ([90 + dx, 890, 188, 240], [380, ptop, 190, 820 - ptop], [90 + dx, ptop - 30, 190, 820 - ptop]):
            detail_c.record(bv.is_detail_panel_false_card(work_frame, neg_box), False)
    for idx in range(8 if full else 3):
        work_frame[250:860, 80:642] = 85 + idx * 10
        detail_c.record(bv.is_detail_panel_false_card(work_frame, [90, 550, 190, 270]), False)

    # 3) same_title_panel: 全部 25 组 ±2px 平移 + 光照微变下同卡 vs 异卡标题板
    title_c = _BinaryCounter()
    shifts = [(dx, dy) for dy in (-2, -1, 0, 1, 2) for dx in (-2, -1, 0, 1, 2)]
    auto_roi_shifts = {(0, 0), (2, -2)}
    base_panels: dict[int, np.ndarray] = {}
    base_roi = [120, 558, 480, 48]
    for pid in range(8):
        img = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 70, dtype=np.uint8)
        base_roi = _draw_detail_panel(img, panel_top=550, dx=0, title_pattern_id=pid)
        base_panels[pid] = img
    probe_buf = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 70, dtype=np.uint8)
    for idx, (sdx, sdy) in enumerate(shifts):
        pid, bright = idx % 8, (-1, 0, 1)[idx % 3]
        use_roi = None if (full or (sdx, sdy) in auto_roi_shifts) else base_roi
        probe_buf[548:822, 88:632] = 70
        _draw_detail_panel(probe_buf, panel_top=550, dx=0, title_pattern_id=pid, glyph_shift=(sdx, sdy), panel_brightness=bright)
        title_c.record(bv.same_title_panel(base_panels[pid], probe_buf, roi=use_roi), True)
        if full or idx % 3 == 0:
            other_pid = (pid + 1 + (idx % 5)) % 8
            probe_buf[548:822, 88:632] = 70
            _draw_detail_panel(probe_buf, panel_top=550, dx=0, title_pattern_id=other_pid, glyph_shift=(sdx, sdy), panel_brightness=bright)
            title_c.record(bv.same_title_panel(base_panels[pid], probe_buf, roi=use_roi), False)

    # 4) is_raised_hand_box: 建议卡小抬起 8..17px vs 未选中光晕框 / 无徽标 / 无白板
    raise_c = _BinaryCounter()
    baseline_y = 890
    panel_open = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 70, dtype=np.uint8)
    _draw_detail_panel(panel_open, panel_top=550, dx=0, title_pattern_id=0)
    plain_stage = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 70, dtype=np.uint8)
    pos_frame, glow_frame, orange_only = panel_open.copy(), plain_stage.copy(), plain_stage.copy()
    for rise in range(8, 18):
        box = [260, baseline_y - rise, 188, 240]
        pos_frame[1110:1155, 200:520] = 70
        _draw_select_badge(pos_frame, box, orange=True)
        raise_c.record(bv.is_raised_hand_box(pos_frame, box, baseline_y), True)
        glow_frame[880:1170, 240:470] = 70
        glow_frame[box[1] - 4 : box[1] + box[3] + 4, box[0] - 4 : box[0] + box[2] + 4] = (235, 225, 160)
        raise_c.record(bv.is_raised_hand_box(glow_frame, box, baseline_y), False)
        raise_c.record(bv.is_raised_hand_box(panel_open, box, baseline_y), False)
    for rise in (18, 20, 24, 30, 40):
        raise_c.record(bv.is_raised_hand_box(plain_stage, [260, baseline_y - rise, 188, 240], baseline_y), True)
    for rise in (-2, 0, 4, 7):
        box = [260, baseline_y - rise, 188, 240]
        pos_frame[1110:1155, 200:520] = 70
        _draw_select_badge(pos_frame, box, orange=True)
        raise_c.record(bv.is_raised_hand_box(pos_frame, box, baseline_y), False)
    for rise in (8, 14):
        box = [260, baseline_y - rise, 188, 240]
        orange_only[1110:1155, 200:520] = 70
        _draw_select_badge(orange_only, box, orange=True)
        raise_c.record(bv.is_raised_hand_box(orange_only, box, baseline_y), False)

    all_c = _BinaryCounter()
    for c in (trim_c, detail_c, title_c, raise_c):
        all_c.tp += c.tp
        all_c.fp += c.fp
        all_c.tn += c.tn
        all_c.fn += c.fn
    overall = all_c.to_dict()
    metrics = {
        "overall_precision": overall["precision"],
        "overall_recall": overall["recall"],
        "overall_accuracy": overall["accuracy"],
        "merged_box_mis_trim_rate": trim_stats["merged_box_mis_trim_rate"],
        "trim_overwide": trim_stats,
        "detail_false_card": detail_c.to_dict(),
        "same_title_panel": title_c.to_dict(),
        "raised_hand_box": raise_c.to_dict(),
    }
    thresholds = {
        "overall_precision": (">=", 0.95),
        "overall_recall": (">=", 0.95),
        "merged_box_mis_trim_rate": ("<=", 0.0),
    }
    extra_failures = []
    for sub_name in ("trim_overwide", "detail_false_card", "same_title_panel", "raised_hand_box"):
        sub = metrics[sub_name]
        if sub["precision"] < 0.95:
            extra_failures.append(f"{sub_name}.precision={sub['precision']:.4f} < 0.9500")
        if sub["recall"] < 0.95:
            extra_failures.append(f"{sub_name}.recall={sub['recall']:.4f} < 0.9500")
    return _build_suite_result(t0, metrics, thresholds, extra_failures)


# ---------------------------------------------------------------------------
# Suite 3: drink_vision
# ---------------------------------------------------------------------------

def _make_use_button_frame(
    active: bool,
    rng: np.random.Generator,
    *,
    frame_buf: Optional[np.ndarray] = None,
) -> tuple[np.ndarray, list[int]]:
    frame = frame_buf if frame_buf is not None else np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 245, dtype=np.uint8)
    box = [380, 1120, 220, 68]
    x, y, w, h = box
    patch = np.empty((h, w, 3), dtype=np.uint8)
    if active:
        patch[:, :] = (int(rng.integers(10, 65)), int(rng.integers(110, 168)), int(rng.integers(225, 255)))
    else:
        style = int(rng.integers(0, 4))
        if style == 0:
            patch[:, :] = int(rng.integers(135, 210))
        elif style == 1:
            patch[:, :] = (230, 228, 225)
        elif style == 2:
            patch[:, :] = (int(rng.integers(165, 195)), int(rng.integers(170, 200)), int(rng.integers(172, 204)))
        else:
            patch[:, :] = (115, 220, 232)
    patch[22:46, 70:150:8] = (250, 250, 250)
    frame[y : y + h, x : x + w] = _apply_photo_jitter(patch, rng, brightness_range=(-5.0, 5.0), noise_sigma=2.0)
    return frame, box


def run_drink_vision_suite(
    rng: np.random.Generator,
    *,
    full: bool = False,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    t0 = time.perf_counter()

    # 1) 橙钮 vs 灰钮活性判定（纯 numpy）
    btn_each = 30 if full else 16
    btn_ok = btn_total = 0
    btn_buf = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 245, dtype=np.uint8)
    for active in (True, False):
        for _ in range(btn_each):
            frame, box = _make_use_button_frame(active, rng, frame_buf=btn_buf)
            btn_total += 1
            btn_ok += int(dv.is_drink_use_button_active(frame, box) is active)

    # 2) 圆环稀有度判别（drink_1=R, drink_2=SR, drink_3=SSR）
    ring_cases = (
        ({"R": 0.92, "SR": 0.72, "SSR": 0.65}, "R"),
        ({"R": 0.70, "SR": 0.91, "SSR": 0.68}, "SR"),
        ({"R": 0.66, "SR": 0.73, "SSR": 0.93}, "SSR"),
        ({"R": 0.85, "SR": 0.83, "SSR": 0.60}, None),
        ({"R": 0.75, "SR": 0.70, "SSR": 0.65}, None),
    )
    ring_ok = sum(dv.detect_battle_ring_rarity(scores) == expected for scores, expected in ring_cases)

    if not _has_cv2():
        metrics = {
            "cv2_available": False, "drinks_loaded": 0, "slot_samples": 0, "slot_hit_rate": 0.0,
            "target_false_skip_rate": 0.0, "cross_rarity_samples": 0, "cross_rarity_false_skip_rate": 0.0,
            "collision_pair_false_skip_rate": 0.0, "ring_rarity_accuracy": _rate(ring_ok, len(ring_cases)),
            "use_button_samples": btn_total, "use_button_accuracy": _rate(btn_ok, btn_total),
        }
        return _build_suite_result(t0, metrics, {}, ["cv2 unavailable: drink icon template benchmark skipped"])

    catalog = json.loads((repo_root / "extensions/hif/catalog/hif_drink_catalog.json").read_text(encoding="utf-8"))["drinks"]
    image_root = _resolve_resource_root(repo_root) / "image" / "hif" / "hif_drink_icons"
    templates = dv.load_drink_templates(image_root=image_root, catalog=catalog)

    all_offsets = [(dx, dy) for dy in (-2, -1, 0, 1, 2) for dx in (-2, -1, 0, 1, 2)]
    fast_base_offsets = [(0, 0), (-2, -2), (2, 2)]
    fast_extra_offsets = [(-1, 2), (2, -1), (1, -2), (-2, 1)]
    cross_offsets = all_offsets if full else [(-2, 2)]

    slot_total = slot_hits = target_false_skips = 0
    cross_total = cross_false_skips = 0
    icon96_by_name: dict[str, np.ndarray] = {}

    for d_idx, drink in enumerate(catalog):
        name, rarity = drink["name"], drink["rarity"]
        raw = cv2.imread(str(image_root / f"{drink['id']}.webp"))
        if raw is None:
            continue
        img96 = cv2.resize(raw, (96, 96))
        icon96_by_name[name] = img96
        drink_offsets = all_offsets if full else [*fast_base_offsets, fast_extra_offsets[d_idx % len(fast_extra_offsets)]]
        for dx, dy in drink_offsets:
            crop = cv2.resize(img96[12 + dy : 84 + dy, 12 + dx : 84 + dx], (64, 64))
            pert = _apply_photo_jitter(crop, rng, brightness_range=(-12.0, 12.0), noise_sigma=3.0)
            res = dv.classify_battle_slot_drink(pert, target_names={name}, templates=templates, rarity_hint=rarity)
            slot_total += 1
            slot_hits += int(res["matched_name"] == name)
            target_false_skips += int(bool(res["can_skip"]))
        for dx, dy in cross_offsets:
            crop = cv2.resize(img96[12 + dy : 84 + dy, 12 + dx : 84 + dx], (64, 64))
            pert = _apply_photo_jitter(crop, rng, brightness_range=(-10.0, 10.0), noise_sigma=2.5)
            for wrong_rarity in ("R", "SR", "SSR"):
                if wrong_rarity == rarity:
                    continue
                res = dv.classify_battle_slot_drink(pert, target_names={name}, templates=templates, rarity_hint=wrong_rarity)
                cross_total += 1
                cross_false_skips += int(bool(res["can_skip"]))

    collision_total = collision_false_skips = 0
    for pair in dv.HIGH_COLLISION_PAIRS:
        a_name, b_name = sorted(pair)
        for bottle, target in ((a_name, b_name), (b_name, a_name)):
            img96 = icon96_by_name.get(bottle)
            if img96 is None:
                continue
            crop = cv2.resize(img96[12:84, 12:84], (64, 64))
            res = dv.classify_battle_slot_drink(crop, target_names={target}, templates=templates)
            collision_total += 1
            collision_false_skips += int(bool(res["can_skip"]))

    metrics = {
        "cv2_available": True,
        "drinks_loaded": len(templates),
        "slot_samples": slot_total,
        "slot_hit_rate": _rate(slot_hits, slot_total),
        "target_false_skips": target_false_skips,
        "target_false_skip_rate": _rate(target_false_skips, slot_total),
        "cross_rarity_samples": cross_total,
        "cross_rarity_false_skips": cross_false_skips,
        "cross_rarity_false_skip_rate": _rate(cross_false_skips, cross_total),
        "collision_pair_samples": collision_total,
        "collision_pair_false_skips": collision_false_skips,
        "collision_pair_false_skip_rate": _rate(collision_false_skips, collision_total),
        "ring_rarity_accuracy": _rate(ring_ok, len(ring_cases)),
        "use_button_samples": btn_total,
        "use_button_accuracy": _rate(btn_ok, btn_total),
    }
    thresholds = {
        "drinks_loaded": (">=", 28.0),
        "slot_hit_rate": (">=", 0.95),
        "target_false_skip_rate": ("<=", 0.0),
        "cross_rarity_false_skip_rate": ("<=", 0.0),
        "collision_pair_false_skip_rate": ("<=", 0.0),
        "ring_rarity_accuracy": (">=", 1.0),
        "use_button_accuracy": (">=", 0.98),
    }
    return _build_suite_result(t0, metrics, thresholds)


# ---------------------------------------------------------------------------
# Suite 4: drink_keep
# ---------------------------------------------------------------------------

def _render_keep_canvas(
    rows_spec: list[dict[str, Any]],
    *,
    canvas_height: int,
    duplicate_visual: bool = False,
) -> np.ndarray:
    content = np.full((canvas_height, bv.FRAME_WIDTH, 3), 255, dtype=np.uint8)
    for idx, spec in enumerate(rows_spec):
        top, height, selected = int(spec["top"]), int(spec["height"]), bool(spec["selected"])
        cy = top + height // 2
        cv2.rectangle(content, (53, top), (666, top + height), (185, 237, 255) if selected else (247, 247, 247), -1)
        vis_id = 0 if duplicate_visual else idx
        cv2.rectangle(content, (61, cy - 40), (141, cy + 40), (245, 215, 95), -1)
        bottle_color = (40 + (vis_id * 37) % 180, 75 + (vis_id * 53) % 140, 120 + (vis_id * 29) % 110)
        cv2.rectangle(content, (80, cy - 26), (122, cy + 28), bottle_color, -1)
        if vis_id % 2 == 1:
            cv2.circle(content, (101, cy), 14, (240, 240, 240), 2)
        else:
            cv2.line(content, (82, cy - 12), (120, cy + 12), (240, 240, 240), 2)
        title = "SAME-DRINK-00" if duplicate_visual else f"DRINK-{idx + 1:02d}-FX{(idx * 7) % 19}"
        desc = "EFFECT-IDENTICAL-LINE" if duplicate_visual else f"DESC-ROW-{idx + 1}-VAL-{(idx + 3) * 11}"
        cv2.putText(content, title, (168, top + 42), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (40, 40, 40), 2)
        cv2.putText(content, desc, (168, top + 86), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (70, 70, 70), 2)
        if not duplicate_visual:
            rx = 170 + (idx * 47) % 240
            cv2.rectangle(content, (rx, top + 102), (rx + 65, top + 124), (80, 90, 110), 2)
        box_color = (0, 125, 255) if selected else spec.get("gray_bgr", (200, 200, 200))
        cv2.rectangle(content, (616, cy - 13), (642, cy + 13), box_color, -1)
        if spec.get("split_white_tick", False):
            cv2.line(content, (617, cy - 2), (626, cy + 8), (255, 255, 255), 3)
            cv2.line(content, (626, cy + 8), (641, cy - 9), (255, 255, 255), 3)
        else:
            cv2.line(content, (621, cy), (626, cy + 5), (255, 255, 255), 3)
            cv2.line(content, (626, cy + 5), (637, cy - 6), (255, 255, 255), 3)
    return content


def _compose_keep_frame(
    content: np.ndarray,
    offset: int,
    *,
    with_scrollbar: bool = True,
    track_span: tuple[int, int] = (dk.VIEW[1] + 4, dk.VIEW[3] - 4),
    thumb_compress_px: int = 0,
    noise_sigma: float = 0.0,
    rng: Optional[np.random.Generator] = None,
) -> tuple[np.ndarray, Optional[tuple[int, int, int, int]]]:
    frame = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 255, dtype=np.uint8)
    y0, y1 = dk.VIEW[1], dk.VIEW[3]
    visible = y1 - y0
    frame[y0:y1] = content[offset : offset + visible]

    geom = None
    if with_scrollbar:
        track_start, track_end = track_span
        base_len = max(30, int(round(visible * visible / float(content.shape[0]))))
        thumb_len = max(30, base_len - int(thumb_compress_px))
        thumb_start = max(track_start, min(track_end - thumb_len, track_start + int(round(offset * base_len / float(visible)))))
        thumb_end = thumb_start + thumb_len
        cv2.rectangle(frame, (677, track_start), (683, track_end - 1), (232, 232, 232), -1)
        cv2.rectangle(frame, (677, thumb_start), (683, thumb_end - 1), (145, 140, 135), -1)
        geom = (thumb_start, thumb_end, track_start, track_end)

    if noise_sigma > 0.0 and rng is not None:
        frame[y0:y1, 53:667] = _apply_photo_jitter(frame[y0:y1, 53:667], rng, brightness_range=(0.0, 0.0), noise_sigma=noise_sigma)
    return frame, geom


def run_drink_keep_suite(rng: np.random.Generator, *, full: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()

    # 1) _is_black_transition_frame（纯 numpy，覆盖纯黑/纯灰/纯白闪过渡帧）
    bt_ok = bt_total = 0
    pos_blacks = [
        np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), v, dtype=np.uint8) for v in (0, 12, 80, 205, 220, 245)
    ]
    for _ in range(6 if full else 4):
        base_val = int(rng.integers(5, 245))
        jitter = rng.integers(-4, 5, size=(bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.int16)
        pos_blacks.append(np.clip(base_val + jitter, 0, 255).astype(np.uint8))
    for img in pos_blacks:
        bt_total += 1
        bt_ok += int(dk._is_black_transition_frame(img))

    dark_with_ui = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 18, dtype=np.uint8)
    dark_with_ui[500:560, 200:520] = (60, 150, 240)
    white_with_ui = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 245, dtype=np.uint8)
    white_with_ui[500:560, 200:520] = (40, 120, 240)
    grad = np.repeat(np.linspace(10, 90, bv.FRAME_HEIGHT, dtype=np.uint8)[:, None, None], bv.FRAME_WIDTH, axis=1)
    neg_blacks: list[Any] = [
        white_with_ui,
        None,
        np.zeros((100, 100), dtype=np.uint8),
        dark_with_ui,
        np.repeat(grad, 3, axis=2),
    ]
    for img in neg_blacks:
        bt_total += 1
        bt_ok += int(not dk._is_black_transition_frame(img))

    if not _has_cv2():
        metrics = {
            "cv2_available": False, "page_rows_pass_rate": 0.0, "scrollbar_geometry_pass_rate": 0.0,
            "scroll_delta_pass_rate": 0.0, "black_transition_samples": bt_total,
            "black_transition_pass_rate": _rate(bt_ok, bt_total),
        }
        return _build_suite_result(t0, metrics, {}, ["cv2 unavailable: drink_keep vision benchmark skipped"])

    # 2) page_rows：白勾分裂灰框 / 模拟器色差灰 / 顶底半截行过滤 / 选中长行圆角白边
    rows_ok = rows_total = 0
    row_scenarios = [
        (
            [
                {"top": 35, "height": 140, "selected": False, "gray_bgr": (200, 200, 200), "split_white_tick": True},
                {"top": 195, "height": 150, "selected": False, "gray_bgr": (206, 203, 198), "split_white_tick": True},
                {"top": 365, "height": 155, "selected": True, "split_white_tick": False},
                {"top": 540, "height": 145, "selected": False, "gray_bgr": (192, 200, 208), "split_white_tick": True},
            ],
            0, [False, False, True, False], False,
        ),
        (
            [
                {"top": 20, "height": 140, "selected": True, "split_white_tick": False},
                {"top": 185, "height": 155, "selected": False, "gray_bgr": (204, 202, 196), "split_white_tick": True},
                {"top": 365, "height": 165, "selected": True, "split_white_tick": False},
                {"top": 555, "height": 165, "selected": False, "gray_bgr": (182, 185, 188), "split_white_tick": True},
                {"top": 785, "height": 145, "selected": True, "split_white_tick": False},
            ],
            70, [False, True, False], False,
        ),
        (
            [
                {"top": 30 + i * 165, "height": 140, "selected": False, "gray_bgr": bgr, "split_white_tick": True}
                for i, bgr in enumerate(((150, 154, 158), (222, 218, 214), (198, 203, 206), (210, 200, 196)))
            ],
            0, [False, False, False, False], False,
        ),
        (
            [
                {"top": 40, "height": 195, "selected": True, "split_white_tick": False},
                {"top": 260, "height": 210, "selected": True, "split_white_tick": False},
                {"top": 495, "height": 190, "selected": False, "gray_bgr": (200, 200, 200), "split_white_tick": True},
            ],
            0, [True, True, False], True,
        ),
    ]
    for spec_list, offset, expected_sel, add_white_corners in row_scenarios:
        canvas = _render_keep_canvas(spec_list, canvas_height=1050, duplicate_visual=False)
        frame, _ = _compose_keep_frame(canvas, offset, with_scrollbar=True)
        if add_white_corners:
            for spec in spec_list:
                ry, rh = dk.VIEW[1] + int(spec["top"]) - offset, int(spec["height"])
                frame[ry : ry + 6, 653:658] = 255
                frame[ry + rh - 6 : ry + rh, 653:658] = 255
        detected = dk.page_rows(frame)
        rows_total += 1
        icons_valid = all(r["icon"] is not None and r["icon"].shape == (72, 72, 3) for r in detected)
        rows_ok += int([r["selected"] for r in detected] == expected_sel and icons_valid)

    # 3) scrollbar_geometry：轨道/滑块精准定位 + 无滑块判 None
    geom_ok = geom_total = 0
    distinct_specs = [
        {"top": 25 + i * 150, "height": 132, "selected": (i % 3 == 0), "split_white_tick": (i % 2 == 1)} for i in range(8)
    ]
    distinct_canvas = _render_keep_canvas(distinct_specs, canvas_height=1280, duplicate_visual=False)
    for off, span in ((0, (277, 1063)), (150, (277, 1063)), (320, (285, 1055)), (440, (277, 1063))):
        frame, expected_geom = _compose_keep_frame(distinct_canvas, off, with_scrollbar=True, track_span=span)
        got = dk.scrollbar_geometry(frame)
        geom_total += 1
        geom_ok += int(got is not None and expected_geom is not None and all(abs(a - b) <= 1 for a, b in zip(got, expected_geom)))
    no_bar_frame, _ = _compose_keep_frame(distinct_canvas, 0, with_scrollbar=False)
    geom_total += 1
    geom_ok += int(dk.scrollbar_geometry(no_bar_frame) is None)

    # 4) scroll_delta：不同饮料等距下滚 / 同名 5 瓶配滑块实滚 / 静止帧 / 回弹压缩 >2px 滑块
    delta_ok = delta_total = 0
    scenario_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    def _record(name: str, passed: bool) -> None:
        nonlocal delta_ok, delta_total
        delta_total += 1
        scenario_counts[name][1] += 1
        if passed:
            delta_ok += 1
            scenario_counts[name][0] += 1

    f_start, _ = _compose_keep_frame(distinct_canvas, 0, with_scrollbar=True)
    for step in ((80, 120, 150, 210, 260) if full else (90, 150, 220)):
        f_next, _ = _compose_keep_frame(distinct_canvas, step, with_scrollbar=True)
        got = dk.scroll_delta(f_start, f_next, 1)
        _record("distinct_uniform_scroll", got is not None and abs(got - step) <= 2)
    f_mid, _ = _compose_keep_frame(distinct_canvas, 220, with_scrollbar=True)
    f_up, _ = _compose_keep_frame(distinct_canvas, 70, with_scrollbar=True)
    got_up = dk.scroll_delta(f_mid, f_up, -1)
    _record("distinct_uniform_scroll", got_up is not None and abs(got_up - (-150)) <= 2)

    dup_pitch = 160
    dup_specs = [{"top": 20 + i * dup_pitch, "height": 140, "selected": False, "split_white_tick": True} for i in range(7)]
    dup_canvas = _render_keep_canvas(dup_specs, canvas_height=1280, duplicate_visual=True)
    dup_f0, _ = _compose_keep_frame(dup_canvas, 0, with_scrollbar=True)
    for step in (110, 160, 220):
        dup_f1, _ = _compose_keep_frame(dup_canvas, step, with_scrollbar=True)
        got = dk.scroll_delta(dup_f0, dup_f1, 1)
        _record("duplicate_5_bottles_scrollbar", got is not None and abs(got - step) <= 2)
    # 对照验证：无滑块时同名周期整行滚动必须拒判 None，确保上述通过确由滑块行程仲裁完成。
    dup_nobar0, _ = _compose_keep_frame(dup_canvas, 0, with_scrollbar=False)
    dup_nobar1, _ = _compose_keep_frame(dup_canvas, dup_pitch, with_scrollbar=False)
    _record("duplicate_5_bottles_scrollbar", dk.scroll_delta(dup_nobar0, dup_nobar1, 1) is None)

    f_still_noisy, _ = _compose_keep_frame(distinct_canvas, 0, with_scrollbar=True, noise_sigma=0.8, rng=rng)
    _record("stationary", dk.scroll_delta(f_start, f_start, 1) == 0)
    _record("stationary", dk.scroll_delta(f_start, f_still_noisy, 1) == 0)
    _record("stationary", dk.scroll_delta(dup_f0, dup_f0, 1) == 0)

    for step, comp in ((120, 8), (180, 16)):
        f_comp, _ = _compose_keep_frame(distinct_canvas, step, with_scrollbar=True, thumb_compress_px=comp)
        got = dk.scroll_delta(f_start, f_comp, 1)
        _record("overscroll_compressed_scrollbar", got is not None and abs(got - step) <= 2)
    dup_comp, _ = _compose_keep_frame(dup_canvas, dup_pitch, with_scrollbar=True, thumb_compress_px=10)
    _record("overscroll_compressed_scrollbar", dk.scroll_delta(dup_f0, dup_comp, 1) is None)

    metrics = {
        "cv2_available": True,
        "page_rows_samples": rows_total,
        "page_rows_pass_rate": _rate(rows_ok, rows_total),
        "scrollbar_geometry_samples": geom_total,
        "scrollbar_geometry_pass_rate": _rate(geom_ok, geom_total),
        "scroll_delta_samples": delta_total,
        "scroll_delta_pass_rate": _rate(delta_ok, delta_total),
        "scroll_delta_by_scenario": {
            k: {"passed": v[0], "total": v[1], "rate": _rate(v[0], v[1])} for k, v in scenario_counts.items()
        },
        "black_transition_samples": bt_total,
        "black_transition_pass_rate": _rate(bt_ok, bt_total),
    }
    thresholds = {
        "page_rows_pass_rate": (">=", 0.95),
        "scrollbar_geometry_pass_rate": (">=", 0.95),
        "scroll_delta_pass_rate": (">=", 0.95),
        "black_transition_pass_rate": (">=", 0.95),
    }
    return _build_suite_result(t0, metrics, thresholds)


# ---------------------------------------------------------------------------
# Suite 5: card_fallback
# ---------------------------------------------------------------------------

def _hira_to_kata(text: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "\u3041" <= c <= "\u3096" else c for c in text)


def _kata_to_hira(text: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "\u30a1" <= c <= "\u30f6" else c for c in text)


def run_card_fallback_suite(
    rng: np.random.Generator,
    *,
    full: bool = False,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    catalog_dir = repo_root / "extensions" / "hif" / "catalog"
    target_cards = json.loads((catalog_dir / "hif_target_card_catalog.json").read_text(encoding="utf-8"))
    priority_catalog = json.loads((catalog_dir / "hif_priority_card_catalog.json").read_text(encoding="utf-8"))
    all_keys = tuple(dict.fromkeys([*(c["name"] for c in target_cards), *priority_catalog.keys()]))
    id_to_name = {int(c["id"]): str(c["name"]) for c in target_cards}

    # 1) 全量 489 卡注入 Cf 格式符 + 变体选择符 + 全角加号/空白
    cf_ok = cf_total = 0
    for key in all_keys:
        base = key.rstrip("+")
        pos = int(rng.integers(0, max(1, len(base))))
        c1 = _CF_AND_VS_CHARS[int(rng.integers(0, len(_CF_AND_VS_CHARS)))]
        c2 = _CF_AND_VS_CHARS[int(rng.integers(0, len(_CF_AND_VS_CHARS)))]
        noisy = f" {c1}{base[:pos]}{c2}{base[pos:]}{'＋' if key.endswith('+') else ''}\u200b "
        cf_total += 1
        cf_ok += int(cf.match_card_name_tolerant(noisy, all_keys) == key)

    # 2) 12 类实证 CJK/假名误字 + 多字组合 一人→ーズ
    cjk_ok = cjk_total = 0
    cjk_by_rule: dict[str, dict[str, int]] = {}
    for noisy_tok, clean_tok in _CJK_CONFUSABLE_CASES:
        r_ok = r_tot = 0
        for key in all_keys:
            base = key.rstrip("+")
            if clean_tok in base:
                r_tot += 1
                r_ok += int(cf.match_card_name_tolerant(base.replace(clean_tok, noisy_tok), all_keys) == key)
        cjk_ok += r_ok
        cjk_total += r_tot
        cjk_by_rule[f"{noisy_tok}->{clean_tok}"] = {"ok": r_ok, "total": r_tot}

    # 3) 平假名 <-> 片假名互转恢复
    kana_ok = kana_total = 0
    for key in all_keys:
        base = key.rstrip("+")
        if any("\u3041" <= ch <= "\u3096" for ch in base):
            kana_total += 1
            kana_ok += int(cf.match_card_name_tolerant(_hira_to_kata(base), all_keys) == key)
        if any("\u30a1" <= ch <= "\u30f6" for ch in base):
            kana_total += 1
            kana_ok += int(cf.match_card_name_tolerant(_kata_to_hira(base), all_keys) == key)

    # 4) ♡/♥/() 姐妹卡正例 + 碰撞攻击 + Hamming-1/2 + 前缀截断保护
    sister_pos_ok = sister_pos_total = 0
    sister_attack_total = sister_collisions = 0

    for query, expected in (
        ("微熱ノスタルジー+", id_to_name[607]),
        ("微熱ノスタルジー♡+", id_to_name[833]),
        ("微熱ノスタルジー♡！+", id_to_name[833]),
        ("私を超えて+", id_to_name[756]),
        ("私を超えて（翔）+", id_to_name[758]),
        ("私を超えて(翔)+", id_to_name[758]),
    ):
        sister_pos_total += 1
        sister_pos_ok += int(cf.match_card_name_tolerant(query, all_keys) == expected)

    for attack, clipped in (
        ("微熱ノスタルジー♥+", False), ("微熱ノスタルジー☆+", False), ("微熱ノスタルジー・+", False),
        ("微熱ノスタルジー♪+", False), ("私を超えて翔+", False), ("私を超えて（", False),
        ("私を超えて", True), ("微熱ノスタルジー", True),
    ):
        sister_attack_total += 1
        sister_collisions += int(cf.match_card_name_tolerant(attack, all_keys, clipped=clipped) is not None)

    synth_sisters = ("テスト+", "テスト♡+", "テスト♥+", "テスト(A)+")
    for s_key in synth_sisters:
        sister_pos_total += 1
        sister_pos_ok += int(cf.match_card_name_tolerant(s_key, synth_sisters) == s_key)
    for attack in ("テスト☆+", "テスト・+", "テストA+", "テスト("):
        sister_attack_total += 1
        sister_collisions += int(cf.match_card_name_tolerant(attack, synth_sisters) is not None)

    norms = {key: cf.normalize_card_ocr_punctuation(key) for key in all_keys}
    norm_set = set(norms.values())
    by_len: dict[int, list[str]] = defaultdict(list)
    for norm in norms.values():
        if len(norm) >= 5:
            by_len[len(norm)].append(norm)

    h2_midpoints: list[str] = []
    for group in by_len.values():
        for i, n1 in enumerate(group):
            for n2 in group[i + 1 :]:
                diffs = [pos for pos, (a, b) in enumerate(zip(n1, n2)) if a != b]
                if len(diffs) == 1:
                    d0 = diffs[0]
                    sister_attack_total += 1
                    sister_collisions += int(cf.match_card_name_tolerant(n1[:d0] + "仮" + n1[d0 + 1 :], all_keys) is not None)
                elif len(diffs) == 2:
                    d1 = diffs[1]
                    for mid in (n1[:d1] + n2[d1] + n1[d1 + 1 :], n2[:d1] + n1[d1] + n2[d1 + 1 :]):
                        if mid not in norm_set:
                            h2_midpoints.append(mid)

    chosen_mids = h2_midpoints if full or len(h2_midpoints) <= 40 else [
        h2_midpoints[int(i)] for i in rng.choice(len(h2_midpoints), size=40, replace=False)
    ]
    for mid in chosen_mids:
        sister_attack_total += 1
        sister_collisions += int(cf.match_card_name_tolerant(mid, all_keys) is not None)

    for k1, n1 in norms.items():
        for k2, n2 in norms.items():
            if k1 != k2 and n2.startswith(n1):
                sister_attack_total += 1
                sister_collisions += int(cf.match_card_name_tolerant(k1.rstrip("+"), all_keys, clipped=True) is not None)

    rec_ok = cf_ok + cjk_ok + kana_ok + sister_pos_ok
    rec_total = cf_total + cjk_total + kana_total + sister_pos_total
    metrics = {
        "catalog_size": len(all_keys),
        "target_catalog_size": len(target_cards),
        "cf_vs_samples": cf_total,
        "cf_vs_recovery_rate": _rate(cf_ok, cf_total),
        "cjk_confusable_rules_tested": len(cjk_by_rule),
        "cjk_confusable_samples": cjk_total,
        "cjk_confusable_recovery_rate": _rate(cjk_ok, cjk_total),
        "cjk_confusable_by_rule": cjk_by_rule,
        "kana_samples": kana_total,
        "kana_recovery_rate": _rate(kana_ok, kana_total),
        "overall_recovery_rate": _rate(rec_ok, rec_total),
        "sister_attack_samples": sister_attack_total,
        "sister_collisions": sister_collisions,
        "sister_collision_rate": _rate(sister_collisions, sister_attack_total),
    }
    thresholds = {
        "catalog_size": (">=", 489.0),
        "cf_vs_recovery_rate": (">=", 0.99),
        "cjk_confusable_recovery_rate": (">=", 0.99),
        "kana_recovery_rate": (">=", 0.99),
        "overall_recovery_rate": (">=", 0.95),
        "sister_collision_rate": ("<=", 0.0),
    }
    return _build_suite_result(t0, metrics, thresholds)


def _paint_synthetic_custom_card(
    frame: np.ndarray,
    box: list[int],
    *,
    card_kind: str = "hand",
    custom_count: Optional[int] = None,
    pale_card: bool = False,
    dim_factor: float = 1.0,
    glowstick_hard_neg: bool = False,
    solid_green_no_digit: bool = False,
    green_background: bool = False,
    flash_mode: Optional[str] = None,
    noise_sigma: float = 1.5,
    rng: Optional[np.random.Generator] = None,
) -> None:
    bx, by, bw, bh = box
    spec = bv._CUSTOM_BADGE_SPECS[card_kind]
    if green_background:
        card = np.full((bh, bw, 3), (108, 199, 56), dtype=np.uint8)
    elif pale_card:
        # 浅白正常卡：低饱和且 min_ch>=210，但 >=230 占比 <0.90（走铭牌暗墨护栏放行）。
        card = np.full((bh, bw, 3), (242, 238, 236), dtype=np.uint8)
        cv2.rectangle(card, (0, 0), (bw - 1, bh - 1), (206, 206, 210), 8)
        cv2.rectangle(card, (18, 42), (bw - 18, bh // 2 - 6), (214, 214, 218), -1)
    else:
        card = np.full((bh, bw, 3), (178, 200, 224), dtype=np.uint8)
        cv2.rectangle(card, (0, 0), (bw - 1, bh - 1), (50, 173, 243), 8)

    # 白底卡名条暗墨笔划（正常卡 >=20 暗墨，半白闪洗白后 <20）。
    if card_kind == "hand":
        ny0 = max(0, bh - 34)
        card[ny0:bh, 2 : bw - 2] = (244, 244, 244)
        for idx in range(5):
            gx = 20 + idx * 18
            if gx + 10 < bw - 6:
                card[bh - 22 : bh - 10, gx : gx + 3] = (38, 38, 38)
                card[bh - 18 : bh - 15, gx : gx + 10] = (38, 38, 38)

    cx = int(round(bw * spec["cx_norm"]))
    cy = int(round(bh * spec["cy_norm"]))
    rad_outer = 16 if card_kind == "hand" else 13
    rad_core = 13 if card_kind == "hand" else 11

    if glowstick_hard_neg:
        # 模拟 シュプレヒコール+ 黄绿荧光棒（OpenCV H≈53，R≈B）斜穿底中角标区。
        cv2.line(card, (cx - 10, cy - 34), (cx + 12, cy + 16), (112, 214, 134), 12)
        cv2.line(card, (cx - 10, cy - 34), (cx + 12, cy + 16), (146, 236, 162), 6)

    if custom_count is not None or solid_green_no_digit:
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
            sub = card[cy - gh : cy - gh + gsize, cx - gh : cx - gh + gsize]
            if sub.shape[:2] == glyph.shape:
                sub[glyph > 0] = (232, 255, 226)
        elif custom_count == 3:
            # 未建字模的 '3' 定制，期望降级返回 (True, None)。
            cv2.putText(card, "3", (cx - 6, cy + 7), cv2.FONT_HERSHEY_SIMPLEX, 0.68, (232, 255, 226), 2)

    if flash_mode == "full":
        card[:, :] = (250, 250, 250)
    elif flash_mode == "partial":
        # 半白闪：冲淡绿标并洗白铭牌（暗墨 <20、中区 p25>=205、p75_s<=40）。
        card = np.clip(card.astype(np.float32) * 0.14 + 255.0 * 0.86, 0, 255).astype(np.uint8)
    elif dim_factor < 1.0:
        card = np.clip(card.astype(np.float32) * float(dim_factor), 0, 255).astype(np.uint8)

    if rng is not None and noise_sigma > 0.0 and flash_mode is None:
        card = _apply_photo_jitter(card, rng, brightness_range=(-2.0, 2.0), noise_sigma=noise_sigma)
    frame[by : by + bh, bx : bx + bw] = card


def run_custom_badge_suite(rng: np.random.Generator, *, full: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    frame = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 75, dtype=np.uint8)

    pos_total = pos_hits = count_hits = 0
    hand_box = [18, 884, 188, 250]
    sugg_box = [8, 871, 204, 274]
    grid_box = [219, 777, 132, 132]
    thumb_box = [35, 266, 143, 143]

    for count in (1, 2):
        for kind, box, use_box, ylbl in (
            ("hand", hand_box, hand_box, "cards"),
            ("hand", hand_box, sugg_box, "suggestions"),
            ("grid", grid_box, grid_box, None),
            ("detail_thumb", thumb_box, thumb_box, None),
        ):
            repeats = 4 if full else 2
            for _ in range(repeats):
                _paint_synthetic_custom_card(frame, box, card_kind=kind, custom_count=count, rng=rng)
                det, got_cnt = bv.detect_custom_badge(frame, use_box, card_kind=kind, yolo_label=ylbl)
                pos_total += 1
                pos_hits += int(det is True)
                count_hits += int(got_cnt == count)

    hn_total = hn_fp = 0
    for kind, box in (("hand", hand_box), ("grid", grid_box), ("detail_thumb", thumb_box)):
        for kwargs in (
            {"glowstick_hard_neg": True},
            {"solid_green_no_digit": True},
            {"green_background": True},
            {},
        ):
            for _ in range(3 if full else 2):
                _paint_synthetic_custom_card(frame, box, card_kind=kind, rng=rng, **kwargs)
                det, got_cnt = bv.detect_custom_badge(frame, box, card_kind=kind)
                hn_total += 1
                hn_fp += int(det is not False or got_cnt != 0)

    pale_total = pale_abstain = pale_err = 0
    for count in (None, 1, 2):
        for _ in range(4 if full else 2):
            _paint_synthetic_custom_card(frame, hand_box, card_kind="hand", custom_count=count, pale_card=True, rng=rng)
            det, got_cnt = bv.detect_custom_badge(frame, hand_box, card_kind="hand")
            pale_total += 1
            if det is None:
                pale_abstain += 1
            if count is None:
                pale_err += int(det is not False or got_cnt != 0)
            else:
                pale_err += int(det is not True or got_cnt != count)

    flash_total = flash_ok = 0
    for fmode in ("full", "partial"):
        for count in (None, 1, 2):
            _paint_synthetic_custom_card(frame, hand_box, card_kind="hand", custom_count=count, flash_mode=fmode)
            det, got_cnt = bv.detect_custom_badge(frame, hand_box, card_kind="hand")
            flash_total += 1
            flash_ok += int(det is None and got_cnt is None)

    dim_total = dim_hits = dim_cnt_hits = 0
    for fac in ((0.75, 0.55, 0.40, 0.35, 0.30) if full else (0.65, 0.40, 0.30)):
        for count in (1, 2):
            _paint_synthetic_custom_card(frame, hand_box, card_kind="hand", custom_count=count, dim_factor=fac, rng=rng)
            det, got_cnt = bv.detect_custom_badge(frame, hand_box, card_kind="hand")
            dim_total += 1
            dim_hits += int(det is True)
            dim_cnt_hits += int(got_cnt == count)

    jit_total = jit_hits = 0
    _paint_synthetic_custom_card(frame, [40, 884, 188, 250], card_kind="hand", custom_count=2, noise_sigma=0.0)
    offsets = (-6, -3, 0, 3, 6) if full else (-6, 0, 6)
    for dx in offsets:
        for dy in offsets:
            det, got_cnt = bv.detect_custom_badge(frame, [40 + dx, 884 + dy, 188, 250], card_kind="hand")
            jit_total += 1
            jit_hits += int(det is True and got_cnt == 2)

    _paint_synthetic_custom_card(frame, hand_box, card_kind="hand", noise_sigma=0.0)
    neg_times = []
    for _ in range(80):
        ts = time.perf_counter()
        bv.detect_custom_badge(frame, hand_box, card_kind="hand")
        neg_times.append((time.perf_counter() - ts) * 1000.0)
    neg_p50_ms = round(float(np.percentile(neg_times, 50)), 4)

    metrics = {
        "positive_samples": pos_total,
        "positive_recall": _rate(pos_hits, pos_total),
        "count_accuracy": _rate(count_hits, pos_total),
        "hard_negative_samples": hn_total,
        "hard_negative_fp": hn_fp,
        "hard_negative_fpr": _rate(hn_fp, hn_total),
        "pale_samples": pale_total,
        "pale_false_abstain_rate": _rate(pale_abstain, pale_total),
        "pale_error_rate": _rate(pale_err, pale_total),
        "flash_samples": flash_total,
        "flash_abstain_rate": _rate(flash_ok, flash_total),
        "dimmed_samples": dim_total,
        "dimmed_recall": _rate(dim_hits, dim_total),
        "dimmed_count_accuracy": _rate(dim_cnt_hits, dim_total),
        "jitter_samples": jit_total,
        "jitter_recall": _rate(jit_hits, jit_total),
    }
    thresholds = {
        "positive_recall": (">=", 0.99),
        "count_accuracy": (">=", 0.99),
        "hard_negative_fpr": ("<=", 0.0),
        "pale_false_abstain_rate": ("<=", 0.0),
        "pale_error_rate": ("<=", 0.0),
        "flash_abstain_rate": (">=", 1.0),
        "dimmed_recall": (">=", 0.99),
        "dimmed_count_accuracy": (">=", 0.99),
        "jitter_recall": (">=", 0.99),
    }
    suite_res = _build_suite_result(t0, metrics, thresholds)
    suite_res["neg_p50_ms"] = neg_p50_ms
    return suite_res


def _normalize_real_frame(img: np.ndarray) -> np.ndarray:
    """兼容 MaaFw TemplateMatch 右侧拼接条（1280×(720+tpl)），统一裁回 720×1280 竖屏帧。"""
    if img.ndim == 3 and img.shape[0] == bv.FRAME_HEIGHT and img.shape[1] > bv.FRAME_WIDTH:
        return img[:, : bv.FRAME_WIDTH, :3]
    return img


def run_real_manifest_benchmark(manifest_path: Path) -> dict[str, Any]:
    """按外部 JSON 清单复跑真实截图定制角标回归。"""
    t0 = time.perf_counter()
    resolved = Path(manifest_path).resolve()
    payload = json.loads(resolved.read_text(encoding="utf-8"))
    image_root_raw = payload.get("image_root")
    base_dir = Path(image_root_raw) if image_root_raw else resolved.parent
    cases = list(payload.get("cases", ()))

    frame_cache: dict[str, Optional[np.ndarray]] = {}
    tp = fp = tn = fn = abstain_ok = abstain_err = missing_files = 0
    cnt_ok = cnt_tot = 0
    neg_ms: list[float] = []
    pos_ms: list[float] = []
    mismatches: list[dict[str, Any]] = []

    for idx, case in enumerate(cases):
        raw_img = str(case.get("image", ""))
        img_path = Path(raw_img)
        if not img_path.is_absolute():
            img_path = base_dir / img_path
        key = str(img_path)
        if key not in frame_cache:
            loaded = cv2.imread(key) if img_path.is_file() else None
            frame_cache[key] = _normalize_real_frame(loaded) if loaded is not None else None
        frame = frame_cache[key]
        if frame is None:
            missing_files += 1
            mismatches.append({"index": idx, "reason": "missing_image", "image": raw_img})
            continue
        box = case.get("box")
        kind = str(case.get("card_kind", "hand"))
        ylbl = case.get("yolo_label")
        expected = case.get("expected")
        expected_cnt = case.get("expected_count")

        ts = time.perf_counter()
        det, got_cnt = bv.detect_custom_badge(frame, box, card_kind=kind, yolo_label=ylbl)
        elapsed_ms = (time.perf_counter() - ts) * 1000.0
        if expected is True:
            pos_ms.append(elapsed_ms)
            if det is True:
                tp += 1
            else:
                fn += 1
                mismatches.append({"index": idx, "image": raw_img, "box": box, "expected": True, "got": [det, got_cnt]})
            if expected_cnt is not None:
                cnt_tot += 1
                if got_cnt == expected_cnt:
                    cnt_ok += 1
                else:
                    mismatches.append({"index": idx, "image": raw_img, "expected_count": expected_cnt, "got_count": got_cnt})
        elif expected is False:
            neg_ms.append(elapsed_ms)
            if det is False:
                tn += 1
            else:
                fp += 1
                mismatches.append({"index": idx, "image": raw_img, "box": box, "expected": False, "got": [det, got_cnt]})
        else:
            if det is None and got_cnt is None:
                abstain_ok += 1
            else:
                abstain_err += 1
                mismatches.append({"index": idx, "image": raw_img, "box": box, "expected": None, "got": [det, got_cnt]})

    metrics = {
        "cases_total": len(cases),
        "missing_files": missing_files,
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "abstain_ok": abstain_ok, "abstain_err": abstain_err,
        "precision": _rate(tp, tp + fp) if (tp + fp) else 1.0,
        "recall": _rate(tp, tp + fn) if (tp + fn) else 1.0,
        "fpr": _rate(fp, fp + tn) if (fp + tn) else 0.0,
        "count_accuracy": _rate(cnt_ok, cnt_tot) if cnt_tot else 1.0,
        "neg_p50_ms": round(float(np.percentile(neg_ms, 50)), 4) if neg_ms else 0.0,
        "neg_p95_ms": round(float(np.percentile(neg_ms, 95)), 4) if neg_ms else 0.0,
        "pos_p50_ms": round(float(np.percentile(pos_ms, 50)), 4) if pos_ms else 0.0,
        "pos_p95_ms": round(float(np.percentile(pos_ms, 95)), 4) if pos_ms else 0.0,
        "mismatch_samples": mismatches[:10],
    }
    thresholds = {
        "missing_files": ("<=", 0.0),
        "fpr": ("<=", 0.0),
        "recall": (">=", 1.0),
        "abstain_err": ("<=", 0.0),
        "count_accuracy": (">=", 1.0),
    }
    suite_res = _build_suite_result(t0, metrics, thresholds)
    return {
        "tool": "hif_vision_bench",
        "mode": "real_manifest",
        "manifest": resolved.name,
        "cv2_available": _has_cv2(),
        "elapsed_ms": suite_res["elapsed_ms"],
        "all_passed": suite_res["passed"],
        "gates_failed": [f"real_manifest:{msg}" for msg in suite_res["failures"]],
        "suites": {"real_manifest": suite_res},
    }


# ---------------------------------------------------------------------------
# Runner & CLI
# ---------------------------------------------------------------------------

def run_benchmarks(
    suite: str = "all",
    *,
    seed: int = 42,
    full: bool = False,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    selected = SUITE_NAMES if suite == "all" else (suite,)
    t_start = time.perf_counter()
    results: dict[str, dict[str, Any]] = {}
    gates_failed: list[str] = []
    runners = {
        "extra_turn": lambda r: run_extra_turn_suite(r, full=full),
        "hand_panel": lambda r: run_hand_panel_suite(r, full=full),
        "drink_vision": lambda r: run_drink_vision_suite(r, full=full, repo_root=repo_root),
        "drink_keep": lambda r: run_drink_keep_suite(r, full=full),
        "card_fallback": lambda r: run_card_fallback_suite(r, full=full, repo_root=repo_root),
        "custom_badge": lambda r: run_custom_badge_suite(r, full=full),
    }
    for name in selected:
        if name not in runners:
            raise ValueError(f"Unknown suite: {name}")
        # 各套件独立派生子种子，保证单跑与全跑结果逐指标一致。
        suite_seed = int(seed) * 1009 + SUITE_NAMES.index(name) * 37 + 13
        res = runners[name](np.random.default_rng(suite_seed))
        results[name] = res
        if not res["passed"]:
            gates_failed.extend(f"{name}:{msg}" for msg in res["failures"])

    return {
        "tool": "hif_vision_bench",
        "seed": int(seed),
        "mode": "full" if full else "fast",
        "cv2_available": _has_cv2(),
        "elapsed_ms": round((time.perf_counter() - t_start) * 1000.0, 2),
        "all_passed": not gates_failed,
        "gates_failed": gates_failed,
        "suites": results,
    }


def _format_human_summary(report: dict[str, Any]) -> str:
    seed_str = f" seed={report['seed']}" if "seed" in report else ""
    lines = [
        f"HIF Vision Bench | mode={report['mode']}{seed_str} "
        f"cv2={report['cv2_available']} elapsed={report['elapsed_ms']:.1f}ms "
        f"status={'PASS' if report['all_passed'] else 'FAIL'}",
    ]
    fmt = {
        "extra_turn": lambda m: (
            f"tpr={m['positive_tpr']:.4f} tight={m['tight_roi_accuracy']:.4f} "
            f"glare_fpr={m['glare_fpr']:.4f} absent={m['absent_accuracy']:.4f}"
        ),
        "hand_panel": lambda m: (
            f"P={m['overall_precision']:.4f} R={m['overall_recall']:.4f} "
            f"merged_mistrim={m['merged_box_mis_trim_rate']:.4f}"
        ),
        "drink_vision": lambda m: (
            f"hit={m['slot_hit_rate']:.4f} cross_skip={m['cross_rarity_false_skip_rate']:.4f} "
            f"use_btn={m['use_button_accuracy']:.4f}"
        ),
        "drink_keep": lambda m: (
            f"rows={m['page_rows_pass_rate']:.4f} geom={m['scrollbar_geometry_pass_rate']:.4f} "
            f"delta={m['scroll_delta_pass_rate']:.4f} black={m['black_transition_pass_rate']:.4f}"
        ),
        "card_fallback": lambda m: (
            f"cards={m['catalog_size']} rec={m['overall_recovery_rate']:.4f} "
            f"cf={m['cf_vs_recovery_rate']:.4f} cjk={m['cjk_confusable_recovery_rate']:.4f} "
            f"kana={m['kana_recovery_rate']:.4f} sister_col={m['sister_collision_rate']:.4f}"
        ),
        "custom_badge": lambda m: (
            f"R={m['positive_recall']:.4f} cnt={m['count_accuracy']:.4f} "
            f"hn_fpr={m['hard_negative_fpr']:.4f} pale_abs={m['pale_false_abstain_rate']:.4f} "
            f"flash_abs={m['flash_abstain_rate']:.4f} dim={m['dimmed_recall']:.4f} "
            f"jit={m['jitter_recall']:.4f}"
        ),
        "real_manifest": lambda m: (
            f"n={m['cases_total']} TP={m['tp']} FP={m['fp']} TN={m['tn']} FN={m['fn']} "
            f"abs={m['abstain_ok']}/{m['abstain_ok'] + m['abstain_err']} cnt={m['count_accuracy']:.4f} "
            f"neg_p50={m['neg_p50_ms']:.3f}ms pos_p50={m['pos_p50_ms']:.3f}ms"
        ),
    }
    for name, entry in report["suites"].items():
        tag = "PASS" if entry["passed"] else "FAIL"
        extra = f" neg_p50={entry['neg_p50_ms']:.3f}ms" if "neg_p50_ms" in entry else ""
        lines.append(f"  [{tag}] {name:<13} ({entry['elapsed_ms']:>6.1f}ms) {fmt[name](entry['metrics'])}{extra}")
        for fail in entry["failures"]:
            lines.append(f"         ! {fail}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="HIF 离线视觉/OCR/留饮合成压测基准工具（零 maa 依赖）")
    parser.add_argument("--suite", choices=("all", *SUITE_NAMES), default="all", help="运行指定套件或全部套件")
    parser.add_argument("--seed", type=int, default=42, help="确定性随机种子")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出结构化 JSON 报告")
    parser.add_argument("--check", action="store_true", help="门禁模式：任一关键指标低于安全阈值返回非零退出码")
    parser.add_argument("--full", action="store_true", help="完整扰动采样模式（默认快速模式 <3s）")
    parser.add_argument("--real-manifest", type=Path, default=None, help="可选本地实机样本 JSON 清单路径")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.real_manifest is not None:
        report = run_real_manifest_benchmark(args.real_manifest)
    else:
        report = run_benchmarks(args.suite, seed=args.seed, full=args.full)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.as_json else _format_human_summary(report))
    return 1 if (args.check and not report["all_passed"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
