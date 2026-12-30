"""HIF 当前回合剩余行动次数（remaining_card_uses）视觉识别与缓存单元测试。"""
from __future__ import annotations

import ast
import importlib
import pathlib
import re
import sys
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from extensions.hif import hud_vision as hv
from extensions.hif.battle_engine import FastHudReader, HudState, resolve_resource_root

ROOT = pathlib.Path(__file__).resolve().parents[1]
RES_ROOT = resolve_resource_root(ROOT)


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


def _draw_skip_button(frame: np.ndarray, *, brightness_scale: float = 1.0) -> None:
    """在 720×1280 基准位置绘制真实 SKIP 文本卡片（支持缩放模拟变暗帧）。"""
    _, _, skip_tpl, _, _ = hv._remaining_action_assets()
    frame[742:820, 624:702] = int(round(240 * brightness_scale))
    scaled = np.clip(np.round(skip_tpl.astype(np.float32) * brightness_scale), 0, 255).astype(np.uint8)
    frame[792:812, 634:692] = np.repeat(scaled[:, :, None], 3, axis=2)


def _draw_additional_badge(
    frame: np.ndarray,
    *,
    dx: int = 0,
    dy: int = 0,
    use_disk_template: bool = False,
) -> None:
    """在 (16+dx, 752+dy) 绘制左下 `[+1]` 徽标。"""
    bx = hv.ADDITIONAL_USES_BADGE_POS[0] + dx
    by = hv.ADDITIONAL_USES_BADGE_POS[1] + dy
    if use_disk_template:
        tpl_path = RES_ROOT / "image" / "hif" / "hud_buffs" / "additional_card_uses.png"
        tpl = cv2.imread(str(tpl_path))
        assert tpl is not None, f"missing template: {tpl_path}"
        fg = ~((tpl[:, :, 0] < 15) & (tpl[:, :, 1] > 240) & (tpl[:, :, 2] < 15))
        roi = frame[by : by + 56, bx : bx + 56]
        roi[fg] = tpl[fg]
        return
    badge_bgr, badge_mask_u8, _, _, _ = hv._remaining_action_assets()
    ox, oy, cw, ch = hv.ADDITIONAL_USES_BADGE_INNER_OFFSET
    fg = badge_mask_u8[:, :, 0] > 0
    roi = frame[by + oy : by + oy + ch, bx + ox : bx + ox + cw]
    roi[fg] = badge_bgr[fg]


def _draw_outlined_digits(
    frame: np.ndarray,
    value: int,
    *,
    bx: int = hv.ADDITIONAL_USES_BADGE_POS[0],
    by: int = hv.ADDITIONAL_USES_BADGE_POS[1],
) -> None:
    """按 720×1280 实机字模在 `[+1]` 徽标右下绘制白底黑边数字（支持 1~2 位）。"""
    text = str(int(value))
    cur_x = bx + 38
    y0 = by + 39
    k3 = np.ones((3, 3), dtype=np.uint8)
    for ch in text:
        rows = hv.ADDITIONAL_USES_DIGIT_GLYPHS[int(ch)]
        fg = np.array([[1 if px == "#" else 0 for px in row] for row in rows], dtype=np.uint8)
        padded = np.pad(fg, ((2, 2), (2, 2)), mode="constant", constant_values=0)
        outline = (cv2.dilate(padded, k3) > 0) & (padded == 0)
        ph, pw = padded.shape
        patch = frame[y0 - 2 : y0 - 2 + ph, cur_x - 2 : cur_x - 2 + pw]
        patch[outline] = (18, 18, 18)
        patch[padded > 0] = (248, 248, 248)
        cur_x += 18


def _make_battle_frame(
    *,
    bg_bgr: tuple[int, int, int] = (70, 50, 40),
    with_skip: bool = True,
    skip_scale: float = 1.0,
    extra_uses: int | None = None,
    with_badge: bool = False,
    use_disk_template: bool = False,
    bright_spotlight_behind_badge: bool = False,
) -> np.ndarray:
    frame = np.empty((1280, 720, 3), dtype=np.uint8)
    frame[:, :] = bg_bgr
    if bright_spotlight_behind_badge:
        # 模拟舞台强白光扫过徽标右侧背景（实机 13.42.04.247 场景）。
        frame[760:820, 62:115] = (246, 246, 246)
    if with_skip:
        _draw_skip_button(frame, brightness_scale=skip_scale)
    if with_badge or extra_uses is not None:
        _draw_additional_badge(frame, use_disk_template=use_disk_template)
    if extra_uses is not None:
        _draw_outlined_digits(frame, extra_uses)
    return frame


def _draw_card_detail_panel(frame: np.ndarray) -> None:
    """绘制符合 panel_title_roi 几何约束的选中卡详情白板。"""
    top_y = 320
    frame[top_y : top_y + 82, 90:632] = (205, 205, 205)
    frame[top_y + 8 : top_y + 82, 96:624] = (248, 248, 248)
    frame[top_y + 82 : top_y + 420, 96:624] = (248, 248, 248)


class RemainingCardUsesVisionTests(unittest.TestCase):
    def test_zero_maa_import_and_zero_drive_paths(self):
        targets = (
            ROOT / "extensions" / "hif" / "hud_vision.py",
            ROOT / "extensions" / "hif" / "battle_engine" / "types.py",
            ROOT / "extensions" / "hif" / "battle_engine" / "hud_fast.py",
            pathlib.Path(__file__).resolve(),
        )
        for path in targets:
            src = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"[A-Za-z]:\\", src), f"hardcoded drive path in {path.name}")
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name == "maa" or alias.name.startswith("maa."), path.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod == "maa" or mod.startswith("maa."), path.name)

        submods = (
            "extensions.hif.hud_vision",
            "extensions.hif.battle_engine.types",
            "extensions.hif.battle_engine.hud_fast",
        )
        saved_attrs = {}
        for m in submods:
            parent_name, attr_name = m.rsplit(".", 1)
            parent_mod = sys.modules.get(parent_name)
            if parent_mod is not None:
                saved_attrs[(parent_name, attr_name)] = (
                    hasattr(parent_mod, attr_name),
                    getattr(parent_mod, attr_name, None),
                )
        saved = {m: sys.modules.pop(m) for m in list(sys.modules) if m in submods}
        blocked = {k: None for k in list(sys.modules) if k == "maa" or k.startswith("maa.")}
        try:
            with patch.dict(sys.modules, blocked), patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
                for m in submods:
                    mod = importlib.import_module(m)
                    self.assertIsNotNone(mod)
        finally:
            for m in submods:
                sys.modules.pop(m, None)
            sys.modules.update(saved)
            for m in submods:
                parent_name, attr_name = m.rsplit(".", 1)
                parent_mod = sys.modules.get(parent_name)
                if parent_mod is None:
                    continue
                if (parent_name, attr_name) in saved_attrs:
                    existed, old_val = saved_attrs[(parent_name, attr_name)]
                    if existed:
                        setattr(parent_mod, attr_name, old_val)
                    elif hasattr(parent_mod, attr_name):
                        delattr(parent_mod, attr_name)
                elif m in saved:
                    setattr(parent_mod, attr_name, saved[m])
                elif hasattr(parent_mod, attr_name):
                    delattr(parent_mod, attr_name)

    def test_remaining_card_uses_one_two_three_and_all_digits(self):
        # 普通回合（无 [+1] 徽标）-> 总剩余行动次数 = 1
        normal = _make_battle_frame(extra_uses=None)
        self.assertEqual(hv.detect_remaining_card_uses(normal), 1)

        # +1 / +2 / +3 / +10 均返回 1 + extra_uses
        for extra in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10):
            frame = _make_battle_frame(extra_uses=extra)
            self.assertEqual(hv.detect_remaining_card_uses(frame), 1 + extra, f"extra={extra}")

        # 实机模板 additional_card_uses.png 贴图与强白舞台光背景均能稳定识别
        tpl_path = RES_ROOT / "image" / "hif" / "hud_buffs" / "additional_card_uses.png"
        if tpl_path.is_file():
            f_disk_1 = _make_battle_frame(extra_uses=1, use_disk_template=True, bright_spotlight_behind_badge=True)
            f_disk_2 = _make_battle_frame(extra_uses=2, use_disk_template=True, bright_spotlight_behind_badge=True)
            self.assertEqual(hv.detect_remaining_card_uses(f_disk_1), 2)
            self.assertEqual(hv.detect_remaining_card_uses(f_disk_2), 3)

        # ±2px 抖动容错
        shifted = _make_battle_frame(with_skip=True)
        _draw_additional_badge(shifted, dx=1, dy=-1)
        _draw_outlined_digits(shifted, 2, bx=hv.ADDITIONAL_USES_BADGE_POS[0] + 1, by=hv.ADDITIONAL_USES_BADGE_POS[1] - 1)
        self.assertEqual(hv.detect_remaining_card_uses(shifted), 3)

    def test_failsafe_none_on_invalid_dimmed_flash_nonbattle_preview_and_zero(self):
        # 非法输入与分辨率
        self.assertIsNone(hv.detect_remaining_card_uses(None))
        self.assertIsNone(hv.detect_remaining_card_uses(np.zeros((720, 1280, 3), dtype=np.uint8)))

        # 非战斗帧（无 SKIP 按钮）
        non_battle = _make_battle_frame(with_skip=False)
        self.assertIsNone(hv.detect_remaining_card_uses(non_battle))
        non_battle_with_badge = _make_battle_frame(with_skip=False, extra_uses=2)
        self.assertIsNone(hv.detect_remaining_card_uses(non_battle_with_badge))

        # 切入/弹窗变暗帧（SKIP 卡片亮度降为 0.72× -> p75≈173 < 225）
        dimmed_normal = _make_battle_frame(skip_scale=0.72)
        dimmed_multi = _make_battle_frame(skip_scale=0.72, extra_uses=1)
        self.assertIsNone(hv.detect_remaining_card_uses(dimmed_normal))
        self.assertIsNone(hv.detect_remaining_card_uses(dimmed_multi))

        # 白闪帧：徽标区白闪 & 手牌带白闪
        badge_flash = _make_battle_frame(extra_uses=1)
        bx, by, bw, bh = hv.ADDITIONAL_USES_BADGE_FLASH_ROI
        badge_flash[by : by + bh, bx : bx + bw] = (248, 248, 248)
        self.assertIsNone(hv.detect_remaining_card_uses(badge_flash))

        hand_flash = _make_battle_frame(extra_uses=None)
        hand_flash[930:1060, 100:260] = (246, 246, 246)
        self.assertIsNone(hv.detect_remaining_card_uses(hand_flash))

        # 选中卡详情预览（白板弹出改写左下 `[+1]` 为出牌后预览）-> 必须 Fail-Safe 返回 None
        preview_frame = _make_battle_frame(extra_uses=1)
        _draw_card_detail_panel(preview_frame)
        self.assertIsNone(hv.detect_remaining_card_uses(preview_frame))

        # 徽标显示数字 0（预览/过场残留）-> Fail-Safe 返回 None
        zero_badge = _make_battle_frame(extra_uses=0)
        self.assertEqual(hv.detect_additional_card_uses_badge(zero_badge)["value"], 0)
        self.assertIsNone(hv.detect_remaining_card_uses(zero_badge))

        # cv2=None 降级安全返回 None
        normal = _make_battle_frame(extra_uses=1)
        with patch.object(hv, "cv2", None):
            self.assertIsNone(hv.detect_remaining_card_uses(normal))

    def test_ocr_reader_and_extra_uses_hint_fallbacks(self):
        # 徽标存在但数字被遮挡：依次走 ocr_reader 兜底、extra_uses_hint 兜底，均无则返 None
        occluded = _make_battle_frame(with_badge=True, extra_uses=None)
        self.assertIsNone(hv.detect_remaining_card_uses(occluded))

        seen_rois: list[list[int]] = []

        def fake_ocr(_img, roi):
            seen_rois.append(roi)
            return ("2", 0.96)

        self.assertEqual(hv.detect_remaining_card_uses(occluded, ocr_reader=fake_ocr), 3)
        self.assertEqual(len(seen_rois), 1)
        self.assertEqual(seen_rois[0], [52, 788, 48, 30])

        # 纯 cv2 已清晰读出时不调用 ocr_reader
        clean_2 = _make_battle_frame(extra_uses=2)
        self.assertEqual(
            hv.detect_remaining_card_uses(
                clean_2,
                ocr_reader=lambda _img, _roi: (_ for _ in ()).throw(AssertionError("should not call ocr")),
            ),
            3,
        )

        # ocr_reader 返回冲突单位或低置信时拒收；传入合法 extra_uses_hint 时可兜底
        self.assertIsNone(hv.detect_remaining_card_uses(occluded, ocr_reader=lambda _i, _r: "20%"))
        self.assertIsNone(hv.detect_remaining_card_uses(occluded, ocr_reader=lambda _i, _r: ("2", 0.40)))
        self.assertEqual(hv.detect_remaining_card_uses(occluded, extra_uses_hint=2), 3)
        self.assertIsNone(hv.detect_remaining_card_uses(occluded, extra_uses_hint=0))
        self.assertIsNone(hv.detect_remaining_card_uses(occluded, extra_uses_hint=True))

        # 徽标明确缺失的洁净战斗帧上视觉优先，不被陈旧 extra_uses_hint 污染
        normal = _make_battle_frame(extra_uses=None)
        self.assertEqual(hv.detect_remaining_card_uses(normal, extra_uses_hint=2), 1)

    def test_hud_state_compat_and_fast_hud_reader_hash_cache(self):
        # HudState 向后兼容：省略 remaining_card_uses 默认 None
        default_hud = HudState(remaining_turns=5)
        self.assertIsNone(default_hud.remaining_card_uses)
        self.assertIn("remaining_card_uses", default_hud.to_dict())
        self.assertIsNone(default_hud.to_dict()["remaining_card_uses"])

        explicit_hud = HudState(remaining_turns=5, remaining_card_uses=3)
        self.assertEqual(explicit_hud.remaining_card_uses, 3)
        self.assertEqual(explicit_hud.to_dict()["remaining_card_uses"], 3)

        reader = FastHudReader(base_dir=ROOT, drink_templates={})
        f_one = _make_battle_frame(extra_uses=None)
        f_two = _make_battle_frame(extra_uses=1)
        f_three = _make_battle_frame(extra_uses=2)

        calls = {"n": 0}
        orig_detect = hv.detect_remaining_card_uses

        def counting_detect(image, **kwargs):
            calls["n"] += 1
            return orig_detect(image, **kwargs)

        with patch.object(hv, "detect_remaining_card_uses", side_effect=counting_detect):
            hud1 = reader.read_hud(f_one, remaining_turns_hint=6, read_drinks=False)
            hud1_again = reader.read_hud(f_one, remaining_turns_hint=6, read_drinks=False)
            self.assertEqual(hud1.remaining_card_uses, 1)
            self.assertEqual(hud1_again.remaining_card_uses, 1)
            self.assertEqual(calls["n"], 1)

            # 徽标变化触发缓存失效
            hud2 = reader.read_hud(f_two, remaining_turns_hint=6, read_drinks=False)
            self.assertEqual(hud2.remaining_card_uses, 2)
            self.assertEqual(calls["n"], 2)

            # 数字 1 -> 2 触发缓存失效
            hud3 = reader.read_hud(f_three, remaining_turns_hint=6, read_drinks=False)
            self.assertEqual(hud3.remaining_card_uses, 3)
            self.assertEqual(calls["n"], 3)

            # reset_caches 清空缓存
            reader.reset_caches()
            self.assertEqual(reader.read_remaining_card_uses(f_three), 3)
            self.assertEqual(calls["n"], 4)

        # 未变帧缓存命中耗时 < 0.5 ms（实机典型 < 0.05 ms）
        reader.read_remaining_card_uses(f_two)
        t0 = time.perf_counter()
        for _ in range(200):
            self.assertEqual(reader.read_remaining_card_uses(f_two), 2)
        avg_ms = (time.perf_counter() - t0) * 1000.0 / 200.0
        self.assertLess(avg_ms, 0.5)


if __name__ == "__main__":
    unittest.main()
