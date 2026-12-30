"""切片 A 扩展回归单测：card_fallback / battle_vision / drink_keep / drink_vision。"""
from __future__ import annotations

import json
import math
import pathlib
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

from extensions.hif import battle_vision as bv
from extensions.hif import card_fallback as cf
from extensions.hif import drink_keep as dk
from extensions.hif import drink_vision as dv

ROOT = pathlib.Path(__file__).resolve().parents[1]
CATALOG_DIR = ROOT / "extensions/hif/catalog"
_RESOURCE_ROOT = ROOT / "assets/resource" if (ROOT / "assets/resource").is_dir() else ROOT / "resource"
DRINK_ICON_DIR = _RESOURCE_ROOT / "base/image/hif/hif_drink_icons"

# 额外回合蓝字墨水 BGR（满足 blue>195, green>red+45, blue>green+28）
_EXTRA_BLUE_BGR = (245, 175, 40)


def _load_real_card_keys() -> tuple[str, ...]:
    target = json.loads((CATALOG_DIR / "hif_target_card_catalog.json").read_text(encoding="utf-8"))
    priority = json.loads((CATALOG_DIR / "hif_priority_card_catalog.json").read_text(encoding="utf-8"))
    return tuple(dict.fromkeys([*priority.keys(), *(card["name"] for card in target)]))


def _make_extra_turn_pill_frame(variant: str = "+1") -> np.ndarray:
    """构造 720×1280 额外回合白底蓝字胶囊帧（四内边白带完整，避开 +1/+2/+10 蓝字区）。"""
    img = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 25, dtype=np.uint8)
    rx, ry, rw, rh = bv.EXTRA_TURN_ROI
    # 胶囊主体覆盖四条内边白带，四周保持暗背景
    img[ry + 2 : ry + rh - 3, rx + 2 : rx + rw - 4] = (252, 252, 252)
    # '+' 笔画位于左中，数字按 +1 / +2 / +10 逐步展宽但严守四条内边白带
    img[ry + 17 : ry + 21, rx + 11 : rx + 21] = _EXTRA_BLUE_BGR
    img[ry + 13 : ry + 25, rx + 15 : rx + 18] = _EXTRA_BLUE_BGR
    if variant == "+1":
        img[ry + 11 : ry + 27, rx + 26 : rx + 31] = _EXTRA_BLUE_BGR
    elif variant == "+2":
        img[ry + 11 : ry + 15, rx + 24 : rx + 38] = _EXTRA_BLUE_BGR
        img[ry + 15 : ry + 20, rx + 32 : rx + 38] = _EXTRA_BLUE_BGR
        img[ry + 19 : ry + 23, rx + 24 : rx + 38] = _EXTRA_BLUE_BGR
        img[ry + 23 : ry + 27, rx + 24 : rx + 38] = _EXTRA_BLUE_BGR
    elif variant == "+10":
        img[ry + 11 : ry + 27, rx + 23 : rx + 27] = _EXTRA_BLUE_BGR
        img[ry + 11 : ry + 27, rx + 31 : rx + 35] = _EXTRA_BLUE_BGR
        img[ry + 11 : ry + 27, rx + 43 : rx + 47] = _EXTRA_BLUE_BGR
        img[ry + 11 : ry + 15, rx + 31 : rx + 47] = _EXTRA_BLUE_BGR
        img[ry + 23 : ry + 27, rx + 31 : rx + 47] = _EXTRA_BLUE_BGR
    return img


def _draw_detail_panel(img: np.ndarray, *, top_y: int = 380, bottom_y: int = 820, dx: int = 0) -> None:
    """按 battle_vision.panel_title_roi 几何绘制详情白板（灰边 + 白底）。"""
    left = 90 + dx
    right = left + 542
    gray = (205, 205, 205)
    white = (252, 252, 252)
    img[top_y : bottom_y, left:right] = white
    # 顶部灰边与左右 4px 竖灰边（居中落在 5px 采样窗，确保 dx 精确定位不提前 1px 触发）
    img[top_y : top_y + 2, left:right] = gray
    img[top_y : bottom_y, left + 1 : left + 5] = gray
    img[top_y : bottom_y, left + 534 : left + 538] = gray


def _draw_select_badge(img: np.ndarray, box: list[int], *, orange: bool = True) -> None:
    cx = int(box[0] + box[2] / 2)
    color = (40, 150, 245) if orange else (175, 175, 175)
    x0, x1 = max(0, cx - 36), min(img.shape[1], cx + 36)
    img[1116:1148, x0:x1] = color
    if orange and x1 - x0 >= 30:
        # 模拟橙色胶囊内部白色 "SELECT" 字迹 (>=40px)
        img[1126:1138, x0 + 12 : x1 - 12 : 3] = (248, 248, 248)


def _render_drink_list_frame(
    rows_spec: list[tuple[str, tuple[int, int, int], bool]],
    *,
    offset: int = 0,
    pitch: int = 120,
    thumb: tuple[int, int] | None = None,
    track: tuple[int, int] | None = None,
) -> np.ndarray:
    """构造 720×1280 饮料所持上限页合成帧，支持等距多行、同名周期行与滑块/轨道。"""
    img = np.full((1280, 720, 3), 255, dtype=np.uint8)
    vx0, vy0, vx1, vy1 = dk.VIEW
    visible = vy1 - vy0
    total_h = max(visible + offset + pitch, len(rows_spec) * pitch + 80)
    content = np.full((total_h, 720, 3), 255, dtype=np.uint8)
    for idx, (label, accent, selected) in enumerate(rows_spec):
        top = 20 + idx * pitch
        bottom = top + pitch - 16
        cy = (top + bottom) // 2
        row_bg = (195, 238, 255) if selected else (246, 246, 246)
        cv2.rectangle(content, (vx0, top), (vx1 - 1, bottom), row_bg, -1)
        cv2.rectangle(content, (65, cy - 34), (135, cy + 34), accent, -1)
        # 按饮料名确定性生成差异化图标纹样与说明行（同名饮料完全一致，不同饮料边缘可唯一区分）
        sig = sum((pos + 1) * ord(ch) for pos, ch in enumerate(label))
        shape_kind = sig % 4
        if shape_kind == 0:
            cv2.circle(content, (100, cy), 22, (255, 255, 255), 3)
        elif shape_kind == 1:
            cv2.line(content, (74, cy - 24), (126, cy + 24), (255, 255, 255), 3)
            cv2.line(content, (126, cy - 24), (74, cy + 24), (255, 255, 255), 3)
        elif shape_kind == 2:
            cv2.rectangle(content, (78, cy - 20), (122, cy + 20), (255, 255, 255), 3)
        else:
            pts = np.array([[100, cy - 24], [75, cy + 20], [125, cy + 20]], dtype=np.int32)
            cv2.polylines(content, [pts], True, (255, 255, 255), 3)
        title_x = 165 + (sig % 5) * 18
        cv2.putText(content, label, (title_x, top + 44), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (30, 30, 30), 2)
        desc = f"{label}-{sig % 97:02d}" + (" +BUFF" * (1 + sig % 3))
        cv2.putText(content, desc, (165, top + 84), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (40, 40, 40), 2)
        chk_color = (0, 125, 255) if selected else (198, 203, 206)
        cv2.rectangle(content, (616, cy - 13), (642, cy + 13), chk_color, -1)
        cv2.line(content, (621, cy), (627, cy + 6), (255, 255, 255), 2)
        cv2.line(content, (627, cy + 6), (637, cy - 6), (255, 255, 255), 2)
    img[vy0:vy1] = content[offset : offset + visible]
    if track is not None:
        cv2.rectangle(img, (677, track[0]), (683, track[1]), (224, 224, 224), -1)
    if thumb is not None:
        cv2.rectangle(img, (678, thumb[0]), (682, thumb[1]), (145, 145, 145), -1)
    return img


class CardFallbackExTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real_keys = _load_real_card_keys()

    def test_cf_and_variation_selectors_stripped_across_helpers(self):
        noisy = "\ufeff微熱\u200bノスタルジー\u200c♡\ufe0f\U000e0100＋\u2060"
        self.assertEqual(cf.normalize_card_ocr_exact(noisy), "微熱ノスタルジー♡")
        self.assertEqual(cf.match_card_name_tolerant(noisy, self.real_keys), "微熱ノスタルジー♡+")
        self.assertEqual(cf.canonical_card_name("7\u200b脚光\ufe0e-4+"), "脚光")
        self.assertTrue(cf.is_upgraded_card_name("脚光\u200d＋"))
        self.assertFalse(cf.is_upgraded_card_name("脚光\ufe0f-3"))

    def test_empirical_cjk_confusables_and_hitori_before_ichibiki(self):
        # 一人→ーズ 必须早于 一→ー，否则会错折为 ポー人
        self.assertEqual(cf.fold_card_ocr_confusables("決めポ一人+"), "決めポーズ")
        self.assertEqual(cf.fold_card_ocr_confusables("一人一+"), "ーズー")
        self.assertEqual(cf.match_card_name_tolerant("決めポ一人+", self.real_keys), "決めポーズ+")
        self.assertEqual(cf.match_card_name_tolerant("ポ一人の基本+", self.real_keys), "ポーズの基本+")

        # 覆盖全部 12 项实证 CJK/假名形近字映射
        cases = (
            ("夕", "タ"),
            ("一", "ー"),
            ("爱", "愛"),
            ("现", "現"),
            ("线", "線"),
            ("儿", "ル"),
            ("妇", "好"),
            ("彼", "線"),
            ("琪", "現"),
            ("要", "愛"),
            ("在", "仕"),
            ("章", "草"),
        )
        for src, dst in cases:
            self.assertEqual(cf.fold_card_ocr_confusables(src), dst, f"{src}->{dst}")

        self.assertEqual(cf.match_card_name_tolerant("可要い在章+", self.real_keys), "可愛い仕草+")
        self.assertEqual(cf.match_card_name_tolerant("表琪の基本+", self.real_keys), "表現の基本+")
        self.assertEqual(cf.match_card_name_tolerant("魅惑の視彼+", self.real_keys), "魅惑の視線+")
        self.assertEqual(cf.match_card_name_tolerant("みんな大妇き+", self.real_keys), "みんな大好き+")
        self.assertEqual(cf.match_card_name_tolerant("アピ一儿の基本+", self.real_keys), "アピールの基本+")

    def test_kana_fallback_and_sister_card_symbol_collision_guards(self):
        self.assertEqual(cf.normalize_card_ocr_kana("きょくげん♡(てすと)!"), "キョクゲン♡(テスト)")

        # 平假名误读兜底命中真实片假名卡，且前缀截断门禁生效
        self.assertEqual(cf.match_card_name_tolerant("決めぽーず+", self.real_keys), "決めポーズ+")
        self.assertEqual(cf.match_card_name_tolerant("微熱のすたるじー+", self.real_keys), "微熱ノスタルジー+")
        self.assertEqual(cf.match_card_name_tolerant("微熱のすたるじー♡+", self.real_keys), "微熱ノスタルジー♡+")
        self.assertIsNone(cf.match_card_name_tolerant("あいどる", ("アイドル+", "アイドル宣言+"), clipped=True))

        # 精确命中优先于平片假名兜底；双卡同落入 kana_map 歧义拒判
        self.assertEqual(cf.match_card_name_tolerant("てすと+", ("てすと+", "テスト+")), "てすと+")
        self.assertIsNone(cf.match_card_name_tolerant("テスと+", ("てすと+", "テスト+")))

        # ♡ / ♥ / () 姐妹卡防碰撞：剥离非保留标点不得坍缩至无符号姐妹卡（Layer 3 与 Layer 3.5 同守）
        self.assertIsNone(cf.match_card_name_tolerant("微熱のすたるじー☆+", self.real_keys))
        self.assertIsNone(cf.match_card_name_tolerant("微熱ノスタルジー！+", self.real_keys))

        heart_catalog = ("ラブレター+", "ラブレター♥+", "ラブレター♡+")
        self.assertEqual(cf.match_card_name_tolerant("らぶれたー♥+", heart_catalog), "ラブレター♥+")
        self.assertEqual(cf.match_card_name_tolerant("らぶれたー♡+", heart_catalog), "ラブレター♡+")
        self.assertIsNone(cf.match_card_name_tolerant("らぶれたー★+", heart_catalog))

        paren_catalog = ("テスト+", "(テスト)+")
        self.assertEqual(cf.match_card_name_tolerant("（てすと）+", paren_catalog), "(テスト)+")
        self.assertEqual(cf.match_card_name_tolerant("てすと+", paren_catalog), "テスト+")
        self.assertIsNone(cf.match_card_name_tolerant("てすと！+", paren_catalog))
        self.assertEqual(cf.match_card_name_tolerant("私をこえて(翔)+", self.real_keys), "私を超えて（翔）+")
        self.assertIsNone(cf.match_card_name_tolerant("私をこえて翔+", self.real_keys))


class BattleVisionExTest(unittest.TestCase):
    def test_extra_turn_pill_variants_and_four_stage_glare_rejections(self):
        # 实机四内边白带 +1 / +2 / +10 均准确判定 present 并读出正整数
        for label, expected in (("+1", 1), ("+2", 2), ("+10", 10)):
            with self.subTest(variant=label):
                frame = _make_extra_turn_pill_frame(label)
                self.assertEqual(bv.extra_turn_badge_state(frame), "present")
                self.assertEqual(bv.extra_turn_badge(frame, lambda _img, _roi: label), expected)

        # 仅在 EXTRA_TURN_PIXEL_ROI 内画白的旧合成桩（外部右带全黑 <0.10）回退校验内侧右带
        rx, ry, _, _ = bv.EXTRA_TURN_ROI
        px, py, pw, ph = bv.EXTRA_TURN_PIXEL_ROI
        pixel_stub = np.zeros((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.uint8)
        pixel_stub[py : py + ph, px : px + pw] = (250, 250, 250)
        pixel_stub[py + 10 : py + 22, px + 14 : px + 24] = _EXTRA_BLUE_BGR
        self.assertEqual(bv.extra_turn_badge_state(pixel_stub), "present")

        # 4 类舞台白蓝强光：像素总数均达标（blue>=25, white>=500），但各破坏四条内边白带之一，全部拒判 None
        glare_cases = {
            "top_blue_spotlight": (slice(ry + 2, ry + 8), slice(rx + 16, rx + 42), _EXTRA_BLUE_BGR),
            "bottom_dark_cutoff": (slice(ry + 30, ry + 36), slice(rx + 16, rx + 42), (30, 30, 30)),
            "left_stage_shadow": (slice(ry + 12, ry + 26), slice(rx + 2, rx + 9), (40, 40, 40)),
            # 右外带半白半蓝（占比≈0.5，介于 0.10 与 0.90 之间，既不过主右带也不触发 <0.10 回退）
            "right_partial_bleed": (slice(ry + 13, ry + 19), slice(rx + 51, rx + 55), _EXTRA_BLUE_BGR),
        }
        for name, (ys, xs, fill) in glare_cases.items():
            with self.subTest(glare=name):
                glare = _make_extra_turn_pill_frame("+2")
                glare[ys, xs] = fill
                self.assertIsNone(bv.extra_turn_badge_state(glare), name)
                self.assertIsNone(bv.extra_turn_badge(glare, lambda *_: self.fail("拒判强光不应调用OCR")))

    def test_extra_turn_blue_tight_roi(self):
        frame = _make_extra_turn_pill_frame("+10")
        tight = bv.extra_turn_blue_tight_roi(frame)
        self.assertIsNotNone(tight)
        tx, ty, tw, th = tight
        rx, ry, rw, rh = bv.EXTRA_TURN_ROI
        self.assertGreaterEqual(tx, rx)
        self.assertGreaterEqual(ty, ry)
        self.assertLessEqual(tx + tw, rx + rw)
        self.assertLessEqual(ty + th, ry + rh)
        # 紧裁框应精准包住 +10 笔画（minx=11-3=8, maxx=46+4=50 -> w=42; miny=11-3=8, maxy=26+4=30 -> h=22）
        self.assertEqual(tight, [rx + 8, ry + 8, 42, 22])

        # 蓝字像素不足 EXTRA_TURN_TIGHT_INK_MIN (12) -> None
        sparse = np.zeros((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.uint8)
        sparse[ry + 2 : ry + rh - 2, rx + 2 : rx + rw - 2] = 250
        sparse[ry + 15 : ry + 17, rx + 20 : rx + 24] = _EXTRA_BLUE_BGR  # 仅 8 像素
        self.assertIsNone(bv.extra_turn_blue_tight_roi(sparse))

        # 白色连通域面积 < 20% -> None
        tiny_white = np.zeros((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), dtype=np.uint8)
        tiny_white[ry + 10 : ry + 20, rx + 10 : rx + 25] = 250
        tiny_white[ry + 12 : ry + 18, rx + 12 : rx + 20] = _EXTRA_BLUE_BGR
        self.assertIsNone(bv.extra_turn_blue_tight_roi(tiny_white))

    def test_trim_overwide_hand_box_and_double_card_guard(self):
        # 高分且 221<=w<=260, 235<=h<=260 裁回 w=188
        self.assertEqual(bv.trim_overwide_hand_box([100, 884, 221, 235], score=0.80), [100, 884, 188, 235])
        self.assertEqual(bv.trim_overwide_hand_box([100, 884, 260, 260], score=0.95), [100, 884, 188, 260])
        # 未超宽 / 高度越界 / 低分 / 异常分均原样保留
        self.assertEqual(bv.trim_overwide_hand_box([100, 884, 220, 245], score=0.95), [100, 884, 220, 245])
        self.assertEqual(bv.trim_overwide_hand_box([100, 884, 240, 234], score=0.95), [100, 884, 240, 234])
        self.assertEqual(bv.trim_overwide_hand_box([100, 884, 240, 245], score=0.79), [100, 884, 240, 245])
        self.assertEqual(bv.trim_overwide_hand_box([100, 884, 240, 245], score=True), [100, 884, 240, 245])
        self.assertEqual(bv.trim_overwide_hand_box([100, 884, 240, 245], score=math.nan), [100, 884, 240, 245])
        # >=311 双卡合并框严禁误裁
        self.assertEqual(bv.trim_overwide_hand_box([100, 884, 311, 248], score=0.99), [100, 884, 311, 248])
        self.assertEqual(bv.trim_overwide_hand_box([100, 884, 376, 250], score=0.99), [100, 884, 376, 250])

    def test_panel_title_roi_false_card_select_badge_same_title_and_raised(self):
        frame = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 40, dtype=np.uint8)
        self.assertIsNone(bv.panel_title_roi(frame))

        # 1) panel_title_roi（含 dx 偏移）
        _draw_detail_panel(frame, top_y=380, bottom_y=820, dx=0)
        self.assertEqual(bv.panel_title_roi(frame), [120, 388, 480, 48])

        shifted_panel = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 40, dtype=np.uint8)
        _draw_detail_panel(shifted_panel, top_y=350, bottom_y=820, dx=4)
        self.assertEqual(bv.panel_title_roi(shifted_panel), [124, 358, 480, 48])

        # 2) is_detail_panel_false_card
        self.assertTrue(bv.is_detail_panel_false_card(frame, [90, 380, 210, 440]))
        self.assertFalse(bv.is_detail_panel_false_card(frame, [90, 884, 188, 245]))
        self.assertFalse(bv.is_detail_panel_false_card(frame, [130, 380, 210, 440]))
        blank = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 40, dtype=np.uint8)
        self.assertFalse(bv.is_detail_panel_false_card(blank, [90, 380, 210, 440]))

        # 3) detect_select_badge_orange
        card_box = [260, 876, 188, 245]
        self.assertFalse(bv.detect_select_badge_orange(frame, card_box))
        with_gray = frame.copy()
        _draw_select_badge(with_gray, card_box, orange=False)
        self.assertFalse(bv.detect_select_badge_orange(with_gray, card_box))
        with_orange = frame.copy()
        _draw_select_badge(with_orange, card_box, orange=True)
        self.assertTrue(bv.detect_select_badge_orange(with_orange, card_box))

        # 4) same_title_panel：±2px 平移容错 + 异字拒判 + 窄条 <=36px 缩边 2px
        p1 = frame.copy()
        p1[404:418, 180:290] = (30, 30, 30)
        p2_shift2 = frame.copy()
        p2_shift2[406:420, 182:292] = (30, 30, 30)  # (+2, +2)
        p2_shift4 = frame.copy()
        p2_shift4[408:422, 184:294] = (30, 30, 30)  # (+4, +4) 超出 ±2px
        p2_diff = frame.copy()
        p2_diff[404:418, 360:470] = (30, 30, 30)
        self.assertTrue(bv.same_title_panel(p1, p2_shift2))
        self.assertFalse(bv.same_title_panel(p1, p2_shift4))
        self.assertFalse(bv.same_title_panel(p1, p2_diff))

        # 窄条 <=36px（如 h=32）缩边仅 2px：y+3..y+6 处字形改动仍能被敏锐捕获（若缩边 8px 则漏判）
        narrow_roi = [120, 900, 180, 32]
        n1 = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 245, dtype=np.uint8)
        n2 = n1.copy()
        n1[903:907, 130:220] = (20, 20, 20)
        n2[905:909, 132:222] = (20, 20, 20)  # (+2, +2) 窄条内平移
        self.assertTrue(bv.same_title_panel(n1, n2, roi=narrow_roi))
        n3 = np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), 245, dtype=np.uint8)
        n3[903:907, 220:290] = (20, 20, 20)  # 仅边带 y+3..y+7 墨水位置变化
        self.assertFalse(bv.same_title_panel(n1, n3, roi=narrow_roi))

        # 5) is_raised_hand_box：常规 >=18px；橙标 + 详情白框放宽至 >=8px
        baseline = 884
        self.assertTrue(bv.is_raised_hand_box(blank, [260, baseline - 18, 188, 245], baseline))
        self.assertFalse(bv.is_raised_hand_box(blank, [260, baseline - 17, 188, 245], baseline))
        self.assertTrue(bv.is_raised_hand_box(with_orange, [260, baseline - 8, 188, 245], baseline))
        self.assertFalse(bv.is_raised_hand_box(with_orange, [260, baseline - 7, 188, 245], baseline))
        # 仅有橙标无白框 或 仅有白框无橙标，rise=12 均不得放宽
        only_orange = blank.copy()
        _draw_select_badge(only_orange, [260, baseline - 12, 188, 245], orange=True)
        self.assertFalse(bv.is_raised_hand_box(only_orange, [260, baseline - 12, 188, 245], baseline))
        self.assertFalse(bv.is_raised_hand_box(frame, [260, baseline - 12, 188, 245], baseline))


class DrinkKeepExTest(unittest.TestCase):
    def test_page_rows_gap3_resists_white_tick_split(self):
        img = np.full((1280, 720, 3), 255, dtype=np.uint8)
        vy0 = dk.VIEW[1]
        # 行 1：未选灰框（微偏冷灰 RGB 198,203,206）；行 2：已选橙框
        for row_idx, (top, chk_bgr, expect_sel) in enumerate((
            (60, (206, 203, 198), False),
            (210, (0, 130, 250), True),
        )):
            cy = vy0 + top + 55
            img[vy0 + top : vy0 + top + 110, 53:666] = (246, 246, 246)
            img[cy - 34 : cy + 34, 65:135] = (40 + row_idx * 80, 140, 200)
            # 26×26 复选框被 3px 粗纯白十字/斜勾贯穿，若无 gap=3 会分裂为 <14px 碎片
            img[cy - 13 : cy + 13, 616:642] = chk_bgr
            img[cy - 1 : cy + 2, 616:642] = (255, 255, 255)  # 3px 水平白带切断行连续性
            img[cy - 13 : cy + 13, 628:631] = (255, 255, 255)  # 3px 垂直白带切断列连续性

        rows = dk.page_rows(img)
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["selected"] for r in rows], [False, True])
        self.assertTrue(all(20 <= r["box"][2] <= 30 and 20 <= r["box"][3] <= 30 for r in rows))

    def test_scrollbar_geometry_elastic_compression_and_scroll_delta_matrix(self):
        distinct_rows = [
            ("ALPHA", (40, 80, 210), False),
            ("BRAVO", (210, 80, 40), False),
            ("CHARLIE", (40, 190, 90), True),
            ("DELTA", (190, 160, 40), False),
            ("ECHO", (160, 50, 180), True),
            ("FOXTROT", (50, 170, 190), False),
            ("GOLF", (110, 120, 60), False),
            ("HOTEL", (200, 90, 150), False),
        ]
        same_rows = [("MATCHA", (60, 180, 90), False)] * 8

        # 1) 不同饮料等距 +120 无滑块 -> 120
        d0 = _render_drink_list_frame(distinct_rows, offset=0, pitch=120)
        d1 = _render_drink_list_frame(distinct_rows, offset=120, pitch=120)
        self.assertIsNone(dk.scrollbar_geometry(d0))
        self.assertEqual(dk.scroll_delta(d0, d1, 1), 120)

        # 2) scrollbar_geometry 精确解析滑块与轨道；弹性压缩 >2px 时降级 travel_bound=None，不扼杀无歧义视觉匹配
        track = (290, 1050)
        g_frame = _render_drink_list_frame(distinct_rows, offset=0, pitch=120, thumb=(310, 610), track=track)
        geom = dk.scrollbar_geometry(g_frame)
        self.assertIsNotNone(geom)
        self.assertLessEqual(abs(geom[0] - 310), 1)
        self.assertLessEqual(abs(geom[1] - 610), 1)
        self.assertLessEqual(abs(geom[2] - 290), 1)
        self.assertLessEqual(abs(geom[3] - 1050), 1)

        # len1=300 vs len2=294 (差值 6 > 2)，且故意停在顶部（若采信滑块 travel=0 会杀掉真位移 120）
        d1_elastic = _render_drink_list_frame(distinct_rows, offset=120, pitch=120, thumb=(310, 604), track=track)
        self.assertEqual(dk.scroll_delta(g_frame, d1_elastic, 1), 120)

        # 3) 同名 5+ 瓶实滚 +120 配正常滑块（len=397 -> scale=2.0, dthumb=60 -> travel=120）-> 120
        thumb_len = 397
        s0_bar = _render_drink_list_frame(same_rows, offset=0, pitch=120, thumb=(300, 300 + thumb_len), track=track)
        s1_bar = _render_drink_list_frame(same_rows, offset=120, pitch=120, thumb=(360, 360 + thumb_len), track=track)
        self.assertEqual(dk.scroll_delta(s0_bar, s1_bar, 1), 120)
        # 同名周期行遇滑块弹性压缩 >2px 时降级 travel_bound=None，安全拒判为 None
        s1_bar_elastic = _render_drink_list_frame(same_rows, offset=120, pitch=120, thumb=(360, 360 + thumb_len - 5), track=track)
        self.assertIsNone(dk.scroll_delta(s0_bar, s1_bar_elastic, 1))

        # 4) 静止配滑块（同名周期行，滑块未动 travel=0）-> 0
        self.assertEqual(dk.scroll_delta(s0_bar, s0_bar.copy(), 1), 0)

        # 5) 无滑块全屏同名（实滚或静止均存在周期多峰）-> None
        s0_nobar = _render_drink_list_frame(same_rows, offset=0, pitch=120)
        s1_nobar = _render_drink_list_frame(same_rows, offset=120, pitch=120)
        self.assertIsNone(dk.scroll_delta(s0_nobar, s1_nobar, 1))
        self.assertIsNone(dk.scroll_delta(s0_nobar, s0_nobar.copy(), 1))

    def test_cross_zone_counter_match_zero_clicks(self):
        # received 选中「初星黒酢」、held 选中「初星スペシャル青汁」且另有一瓶未选「初星黒酢」；
        # keep_indices 偏好 held 同名({2,3} != {0,2})，但跨区 Counter 相等应零切换直接确认
        entries = [
            {"position": 360, "group": "received", "selected": True, "name": None, "icon": "i0"},
            {"position": 480, "group": "received", "selected": False, "name": None, "icon": "i1"},
            {"position": 700, "group": "held", "selected": True, "name": None, "icon": "i2"},
            {"position": 820, "group": "held", "selected": False, "name": None, "icon": "i3"},
        ]
        names_by_icon = {"i0": "初星黒酢", "i1": "烏龍茶", "i2": "初星スペシャル青汁", "i3": "初星黒酢"}
        toggles = []
        logs = []
        action = NS(
            _keep_icon_name=lambda row: names_by_icon[row["icon"]],
            _log_throttled=lambda msg, *_a: logs.append(msg),
        )
        ctx = NS(tasker=NS(stopping=False))
        flow = dk.KeepDrinkFlow(action, ctx, priority=["初星スペシャル青汁", "初星黒酢"])
        flow.entries = entries
        flow.capacity = 2
        flow.toggle = lambda entry, sel: toggles.append((entry["position"], sel))

        # 确认目标索引确实不同于当前索引（{2,3} vs {0,2}），但跨区 Counter 相同触发零点击短路
        target_idx = dk.keep_indices(
            [{**e, "name": names_by_icon[e["icon"]]} for e in entries],
            2,
            flow.priority,
        )
        self.assertEqual(target_idx, {2, 3})
        self.assertTrue(flow.optimize())
        self.assertEqual(toggles, [])
        self.assertTrue(any("跨区已选组合与目标一致" in msg for msg in logs))

    def test_wait_after_submit_black_transition_frames_prevent_false_exit(self):
        # _is_black_transition_frame 边界校验（委托 ui_vision.is_flat_transition_frame，按 p99-p01 <= 20 判定）
        black = np.zeros((1280, 720, 3), dtype=np.uint8)
        dark_ptp20 = np.full((1280, 720, 3), 15, dtype=np.uint8)
        dark_ptp20[:640, :] = (35, 15, 15)  # span=20 -> True
        dark_ptp21 = dark_ptp20.copy()
        dark_ptp21[:640, :] = (36, 15, 15)  # span=21 -> False
        bright_white = np.full((1280, 720, 3), 255, dtype=np.uint8)  # 纯白过渡帧同样视为平帧 -> True
        self.assertTrue(dk._is_black_transition_frame(black))
        self.assertTrue(dk._is_black_transition_frame(dark_ptp20))
        self.assertFalse(dk._is_black_transition_frame(dark_ptp21))
        self.assertTrue(dk._is_black_transition_frame(bright_white))

        # 提交后先来 4 帧黑帧过渡，再回到原未变化 cap 页：黑帧绝不能累计 departed 导致误判下一页而提前 return True
        cap_frame = _render_drink_list_frame(
            [("ALPHA", (40, 80, 210), True), ("BRAVO", (210, 80, 40), False)],
            offset=0,
            pitch=120,
        )
        frames = [black, dark_ptp20, black, dark_ptp20] + [cap_frame] * 12
        idx = [0]
        clock = [100.0]

        def next_frame(_ctx):
            f = frames[min(idx[0], len(frames) - 1)]
            idx[0] += 1
            return f

        def fake_sleep(sec):
            clock[0] += sec

        action = NS(
            _screencap=next_frame,
            _keep_after_submit_state=lambda _c, img: ("cap", None) if np.array_equal(img, cap_frame) else ("unknown", None),
            _window_open=lambda _c, img: np.array_equal(img, cap_frame),
            _log_throttled=lambda *_a: None,
        )
        ctx = NS(tasker=NS(stopping=False))
        flow = dk.KeepDrinkFlow(action, ctx)
        flow.keep_image = cap_frame.copy()
        flow.keep_clicked_at = 98.0  # 已过 1.5s，确保原 cap 稳定 3 帧后触发未变化判定

        with patch.object(dk.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(dk.time, "sleep", side_effect=fake_sleep):
            # 返回 False（需重扫决定是否补点），绝非 departed=True 误退
            self.assertFalse(flow.wait_after_submit())

        # 纯黑帧直到超时且未离开 -> 抛 KeepPageError，严禁返回 True
        clock[0] = 200.0
        black_action = NS(
            _screencap=lambda _c: black,
            _keep_after_submit_state=lambda *_a: ("unknown", None),
            _window_open=lambda *_a: False,
            _log_throttled=lambda *_a: None,
        )
        flow_black = dk.KeepDrinkFlow(black_action, ctx)
        flow_black.keep_image = cap_frame.copy()
        flow_black.keep_clicked_at = 200.0
        with patch.object(dk.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(dk.time, "sleep", side_effect=fake_sleep):
            with self.assertRaises(dk.KeepPageError):
                flow_black.wait_after_submit()


class DrinkVisionExTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads((CATALOG_DIR / "hif_drink_catalog.json").read_text(encoding="utf-8"))["drinks"]
        cls.by_name = {item["name"]: item for item in cls.catalog}
        cls.templates = dv.load_drink_templates(image_root=DRINK_ICON_DIR, catalog=cls.catalog)

    def _shifted_slot_crop(self, name: str, dx: int, dy: int) -> np.ndarray:
        icon_path = DRINK_ICON_DIR / f"{self.by_name[name]['id']}.webp"
        raw = cv2.imread(str(icon_path))
        self.assertIsNotNone(raw, name)
        canvas = cv2.resize(raw, (96, 96))
        # 原战槽内部裁剪为 [12:84, 12:84] (72×72)，施加 (dx, dy) 像素偏移后缩放至 64×64 槽位
        y0, x0 = 12 + dy, 12 + dx
        shifted = canvas[y0 : y0 + 72, x0 : x0 + 72]
        return cv2.resize(shifted, (64, 64))

    def test_is_drink_use_button_active_orange_vs_gray_and_boundaries(self):
        box = [200, 1000, 200, 60]
        # 亮橙可点态（>0.12）
        active_img = np.full((1280, 720, 3), 240, dtype=np.uint8)
        active_img[1010:1050, 220:380] = (30, 145, 240)
        self.assertTrue(dv.is_drink_use_button_active(active_img, box))

        # 统一亮橙内缩 35% 边界（非平帧背景，box=[200,1000,200,60] 内缩高 52px）：<35% 拒判，>=35% 放行
        low_img = np.full((1280, 720, 3), 180, dtype=np.uint8)
        low_img[:640, :] = 60
        low_img[1004:1020, 200:400] = (30, 145, 240)  # 16/52 = 30.8% < 35%
        self.assertFalse(dv.is_drink_use_button_active(low_img, box))
        high_img = np.full((1280, 720, 3), 180, dtype=np.uint8)
        high_img[:640, :] = 60
        high_img[1004:1026, 200:400] = (30, 145, 240)  # 22/52 = 42.3% >= 35%
        self.assertTrue(dv.is_drink_use_button_active(high_img, box))

        # 置灰禁用态、浅黄（r-g<=25）与异常入参均返回 False
        gray_img = np.full((1280, 720, 3), 160, dtype=np.uint8)
        self.assertFalse(dv.is_drink_use_button_active(gray_img, box))
        yellow_img = np.full((1280, 720, 3), (40, 220, 235), dtype=np.uint8)
        self.assertFalse(dv.is_drink_use_button_active(yellow_img, box))
        self.assertFalse(dv.is_drink_use_button_active(None, box))
        self.assertFalse(dv.is_drink_use_button_active(active_img, [200, 1000, 0, 60]))

    def test_multi_offset_slot_prescreen_preserves_rarity_collision_and_aojiru_ocr(self):
        self.assertEqual(len(dv._BATTLE_SLOT_OFFSETS), 25)
        # 1) ±2px 偏移槽位：多偏移特征得分严格高于单中心采样，且非目标 R 瓶在稀有度分桶下仍可安全跳过
        shifted_r = self._shifted_slot_crop("ビタミンドリンク", dx=2, dy=-2)
        single_vec = dv._circle_feature(shifted_r)
        multi_vecs = dv._circle_offset_features(shifted_r)
        self.assertIsNotNone(single_vec)
        self.assertIsNotNone(multi_vecs)
        self.assertEqual(multi_vecs.shape[0], 26)
        tpl = self.templates["ビタミンドリンク"]
        single_score = float(single_vec @ tpl["battle_vec"])
        multi_score = dv._slot_template_score(multi_vecs, tpl)
        self.assertGreater(multi_score, single_score)

        res_skip = dv.classify_battle_slot_drink(
            shifted_r, target_names={"厳選初星ブレンド"}, templates=self.templates, rarity_hint="R",
        )
        self.assertEqual(res_skip["matched_name"], "ビタミンドリンク")
        self.assertTrue(res_skip["can_skip"], res_skip)

        # 2) 稀有度分桶保护：误传 rarity_hint="R" 但实槽为偏移 SR 目标「ほっと緑茶」，跨稀有度保护严禁跳过
        shifted_sr = self._shifted_slot_crop("ほっと緑茶", dx=-2, dy=2)
        res_cross = dv.classify_battle_slot_drink(
            shifted_sr, target_names={"ほっと緑茶"}, templates=self.templates, rarity_hint="R",
        )
        self.assertFalse(res_cross["can_skip"], res_cross)

        # 3) 碰撞对门禁在 ±2px 偏移下依然严守（ほうじ茶 vs 目标 ほっと緑茶）
        shifted_coll = self._shifted_slot_crop("ほうじ茶", dx=2, dy=-1)
        res_coll = dv.classify_battle_slot_drink(
            shifted_coll, target_names={"ほっと緑茶"}, templates=self.templates,
        )
        self.assertFalse(res_coll["can_skip"], res_coll)

        # 4) 青汁目标守护 + 罐身 OCR（126×126 + AOJIRU_OCR_ROI）
        shifted_aojiru = self._shifted_slot_crop(dv.AOJIRU_NAME, dx=-1, dy=2)
        res_aojiru = dv.classify_battle_slot_drink(
            shifted_aojiru, target_names={dv.AOJIRU_NAME}, templates=self.templates, rarity_hint="SSR",
        )
        self.assertFalse(res_aojiru["can_skip"], res_aojiru)
        self.assertTrue(res_aojiru["is_aojiru_candidate"], res_aojiru)

        seen_ocr = []

        def fake_ocr(resized_img, roi):
            seen_ocr.append((resized_img.shape, list(roi)))
            return [{"text": "青汁", "confidence": 0.94}]

        self.assertEqual(dv.read_juice_label_crop(shifted_aojiru, fake_ocr, catalog=self.catalog), dv.AOJIRU_NAME)
        self.assertEqual(seen_ocr, [((126, 126, 3), list(dv.AOJIRU_OCR_ROI))])
        self.assertIsNone(
            dv.read_juice_label_crop(
                shifted_aojiru, lambda *_: [{"text": "青汁", "confidence": 0.89}], catalog=self.catalog
            )
        )
        self.assertIsNone(
            dv.read_juice_label_crop(
                shifted_aojiru, lambda *_: [{"text": "緑茶", "confidence": 0.99}], catalog=self.catalog
            )
        )


if __name__ == "__main__":
    unittest.main()
