"""Wave 1 战斗纯视觉 P0/P1/P2 加固专项回归测试（严格零 maa 导入）。"""
from __future__ import annotations

import ast
import pathlib
import subprocess
import sys
import unittest
from unittest.mock import patch

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import battle_vision as bv  # noqa: E402
from extensions.hif import drink_vision as dv  # noqa: E402
from extensions.hif import hud_vision as hv  # noqa: E402
from extensions.hif.battle_engine import hud_fast as hf  # noqa: E402
from extensions.hif.battle_engine import resolve_resource_root  # noqa: E402

RES_ROOT = resolve_resource_root(ROOT)


def _blank_720p(fill: int | tuple[int, int, int] = 45) -> np.ndarray:
    return np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), fill, dtype=np.uint8)


def _paint_hand_card(
    frame: np.ndarray,
    box: list[int],
    *,
    body_bgr: tuple[int, int, int] = (110, 130, 150),
    name_bg: tuple[int, int, int] = (244, 244, 244),
    ink_bgr: tuple[int, int, int] = (32, 32, 32),
    draw_ink: bool = True,
    custom_count: int | None = None,
) -> None:
    bx, by, bw, bh = box
    frame[by : by + bh, bx : bx + bw] = body_bgr
    bot = min(frame.shape[0], by + bh, 1134) if frame.shape[:2] == (1280, 720) else min(frame.shape[0], by + bh)
    ny0, ny1 = max(0, by, bot - 28), max(0, bot - 4)
    frame[ny0:ny1, bx + 4 : min(frame.shape[1], bx + bw - 4)] = name_bg
    if draw_ink and ny1 - ny0 >= 12:
        ix0 = bx + 16
        ix1 = min(frame.shape[1], bx + min(bw - 12, 112))
        for col in range(ix0, ix1, 6):
            frame[ny0 + 5 : ny1 - 5, col : min(col + 2, ix1)] = ink_bgr
    if custom_count is not None:
        cx = bx + 95
        cy = by + int(round(bh * bv._CUSTOM_BADGE_SPECS["hand"]["cy_norm"]))
        cv2.circle(frame, (cx, cy), 16, (140, 226, 98), -1)
        cv2.circle(frame, (cx, cy), 13, (108, 199, 56), -1)
        if custom_count in bv.CUSTOM_BADGE_DIGIT_GLYPHS:
            glyph = np.array(
                [[1 if ch == "#" else 0 for ch in row] for row in bv.CUSTOM_BADGE_DIGIT_GLYPHS[custom_count]],
                dtype=np.uint8,
            )
            frame[cy - 9 : cy + 9, cx - 9 : cx + 9][glyph > 0] = (232, 255, 226)


def _paint_select_pill(frame: np.ndarray, cx: int, *, bgr: tuple[int, int, int] = (40, 145, 245), white_text: bool = True) -> None:
    x0, x1 = max(0, cx - 36), min(frame.shape[1], cx + 36)
    frame[1116:1148, x0:x1] = bgr
    if white_text:
        frame[1126:1138, x0 + 12 : x1 - 12 : 3] = (248, 248, 248)


class ZeroMaaGuardTests(unittest.TestCase):
    def test_owned_modules_have_strictly_zero_maa_imports(self):
        targets = (
            ROOT / "extensions" / "hif" / "battle_vision.py",
            ROOT / "extensions" / "hif" / "hud_vision.py",
            ROOT / "extensions" / "hif" / "battle_engine" / "hud_fast.py",
        )
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name == "maa" or alias.name.startswith("maa."), path.name)
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod == "maa" or mod.startswith("maa."), path.name)

        probe = (
            "import importlib, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "class _BlockMaa:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'maa' or name.startswith('maa.'):\n"
            "            raise ImportError(name)\n"
            "        return None\n"
            "sys.meta_path.insert(0, _BlockMaa())\n"
            "for m in ('extensions.hif.battle_vision', 'extensions.hif.hud_vision', "
            "'extensions.hif.battle_engine.hud_fast'):\n"
            "    importlib.import_module(m)\n"
        )
        proc = subprocess.run([sys.executable, "-c", probe], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)


class BattleVisionP0P1Tests(unittest.TestCase):
    def test_bt_p0_1_panel_title_roi_rejects_inner_divider_and_survives_stage_bleed(self):
        # 1) 顶灰边略受蓝色舞台渗光（ch_max-ch_min=20，仅 3px 宽）且内部含 y=top+58 水平灰分割线：
        #    必须精准锁在顶边 top+8，绝不下移锁到内分割线 top+66！
        frame = _blank_720p(45)
        top_y = 540
        frame[top_y:820, 90:630] = (232, 232, 232)  # 淡入期稍低白底 (>222)
        frame[top_y : top_y + 2, 90:630] = (214, 200, 194)  # 舞台冷光渗色顶灰边 (sat=20)
        frame[top_y:820, 91:94] = (214, 200, 194)  # 3px 宽左灰边
        frame[top_y:820, 625:628] = (214, 200, 194)  # 3px 宽右灰边
        # 面板内部 y=top+58 处的清晰灰分割线
        frame[top_y + 58 : top_y + 60, 96:624] = (205, 205, 205)
        self.assertEqual(bv.panel_title_roi(frame), [120, top_y + 8, 480, 48])

        # 2) 仅存在「白底下方分割线」（上方 y-20..y-5 >60% 白底）：必须返回 None，绝不锁内分割线！
        divider_only = _blank_720p(45)
        divider_only[500:820, 90:630] = (248, 248, 248)  # 顶边无灰框
        divider_only[558:560, 90:630] = (205, 205, 205)  # 仅内分割线
        divider_only[558:820, 91:95] = (205, 205, 205)
        divider_only[558:820, 625:629] = (205, 205, 205)
        self.assertIsNone(bv.panel_title_roi(divider_only))

        # 3) 半透明 228 白板内区 + y-10 暗字行（复现 Run #3 400004680 误锁 +215px）：
        #    far band (y-55..y-5) >55% 中性白且无 >=24 亮度跃升 -> 严禁锁内区！
        translucent = _blank_720p(45)
        translucent[440:820, 90:630] = (228, 228, 228)
        translucent[440:820, 91:95] = (205, 205, 205)
        translucent[440:820, 625:629] = (205, 205, 205)
        # 在 y=644 (候选 y=654 上方 10px) 绘制深色文字行，使近带 y-20..y-5 白率降到 ~50%，但远带 y-55..y-5 仍 >75% 白
        translucent[640:648, 150:570] = (40, 40, 40)
        translucent[654:656, 96:624] = (225, 225, 225)
        self.assertIsNone(bv.panel_title_roi(translucent))

    def test_bt_p0_3_is_card_flashing_min_channel_and_orange_plus_dim_coral_guards(self):
        box = [18, 884, 188, 250]

        # 1) 浅黄奶油卡 (180, 242, 250) + 45% 纯白：逐通道均值会误触 0.80，按 min(axis=2) 严禁误判白闪
        cream = _blank_720p(60)
        cream[884:1134, 18:206] = (180, 242, 250)
        cream[884:996, 18:206] = (250, 250, 250)
        self.assertFalse(bv.is_card_flashing(cream, box, ratio=0.80))

        # 真实全白闪仍准确命中
        white_flash = _blank_720p(60)
        white_flash[884:1134, 18:206] = (245, 245, 245)
        self.assertTrue(bv.is_card_flashing(white_flash, box, ratio=0.96))

        # 2) detect_orange_plus_badge: 压暗卡 (name_p75=150 < 210) 保守返 None，绝不下明确 False
        dimmed = _blank_720p(50)
        _paint_hand_card(dimmed, box, body_bgr=(70, 80, 90), name_bg=(150, 150, 150), ink_bgr=(25, 25, 25))
        self.assertIsNone(bv.detect_orange_plus_badge(dimmed, box))

        # 3) 抽牌冲白将橙红 `+` 冲淡为浅珊瑚色 (150, 175, 248) -> 保守返 None
        bloom_coral = _blank_720p(50)
        _paint_hand_card(bloom_coral, box)
        bloom_coral[1036:1048, 190:202] = (150, 175, 248)
        self.assertIsNone(bv.detect_orange_plus_badge(bloom_coral, box))

        # 4) 亮铭牌冲白无暗墨（部分白闪）-> 保守返 None
        washed = _blank_720p(50)
        _paint_hand_card(washed, box, body_bgr=(225, 225, 225), name_bg=(248, 248, 248), draw_ink=False)
        self.assertIsNone(bv.detect_orange_plus_badge(washed, box))

        # 5) 正常亮铭牌 + 未强化 Active/SR Mental 金黄/金橙边框 -> 明确返回 False（含抬起 suggestions 框规范底边）
        for border_bgr in (
            (45, 195, 245),   # Active 金黄边框
            (95, 200, 245),   # SR Mental 高亮金黄边框 (R=245, G=200, B=95)
            (8, 151, 239),    # SR Mental 实机中位金橙边框 (R=239, G=151, B=8)
            (30, 165, 245),   # SR Active 金橙边框 (R=245, G=165, B=30)
        ):
            with self.subTest(unupgraded_sr_border=border_bgr):
                clean_border = _blank_720p(50)
                _paint_hand_card(clean_border, box)
                clean_border[1036:1048, 190:202] = border_bgr
                self.assertIs(bv.detect_orange_plus_badge(clean_border, box), False)

        # 5b) 合成白闪已强化卡：真橙红 `+` (B=96, G=94, R=251) 按物理线性混白 alpha=0.25..0.70 仍保守返 None
        base_plus = np.array([96.0, 94.0, 251.0], dtype=np.float32)
        for alpha in (0.25, 0.45, 0.70):
            with self.subTest(white_flash_alpha=alpha):
                blended = tuple(int(round((1.0 - alpha) * c + alpha * 255.0)) for c in base_plus)
                flashed_plus = _blank_720p(50)
                _paint_hand_card(flashed_plus, box)
                flashed_plus[1036:1048, 190:202] = blended
                self.assertIsNone(bv.detect_orange_plus_badge(flashed_plus, box))

        raised_card = [18, 856, 188, 250]
        raised_sugg = [8, 843, 208, 276]  # raw bottom=1119 vs canonical bottom=1106
        raised_frame = _blank_720p(50)
        _paint_hand_card(raised_frame, raised_card)
        self.assertIs(bv.detect_orange_plus_badge(raised_frame, raised_sugg), False)

        # 6) 清晰橙红 `+` -> True
        plus_card = _blank_720p(50)
        _paint_hand_card(plus_card, box)
        plus_card[1036:1048, 190:202] = (40, 95, 242)
        self.assertIs(bv.detect_orange_plus_badge(plus_card, box), True)

    def test_bright_orange_mask_and_hardened_select_badge_orange(self):
        patch = np.array(
            [
                [[40, 145, 245], [20, 230, 230], [40, 234, 215]],  # bright orange / pure yellow / yellow-green
                [[60, 210, 245], [76, 115, 186], [100, 150, 225]],  # gold glow / disabled dark orange / border orange
            ],
            dtype=np.uint8,
        )
        mask = bv.is_bright_orange_mask(patch)
        self.assertEqual(mask.tolist(), [[True, False, False], [False, False, True]])

        raised_box = [260, 860, 188, 248]  # y+h=1108 <= 1125
        unraised_box = [260, 886, 188, 248]  # y+h=1134 > 1125
        sliding_box = [483, 947, 176, 233]  # y+h=1180 > 1125 (Run #3 400003036)

        good = _blank_720p(40)
        _paint_select_pill(good, 354, bgr=(40, 145, 245), white_text=True)
        self.assertTrue(bv.detect_select_badge_orange(good, raised_box))
        # 未抬起 / 滑牌重叠徽标 -> False
        self.assertFalse(bv.detect_select_badge_orange(good, unraised_box))
        self.assertFalse(bv.detect_select_badge_orange(good, sliding_box))

        # 实心橙块无白色 "SELECT" 字迹 -> False
        no_text = _blank_720p(40)
        _paint_select_pill(no_text, 354, bgr=(40, 145, 245), white_text=False)
        self.assertFalse(bv.detect_select_badge_orange(no_text, raised_box))

        # 纯黄/淡金 suggestions 光晕（即便带白字）-> False
        yellow_glow = _blank_720p(40)
        _paint_select_pill(yellow_glow, 354, bgr=(60, 210, 245), white_text=True)
        self.assertFalse(bv.detect_select_badge_orange(yellow_glow, raised_box))

        # 非 720p -> False
        self.assertFalse(bv.detect_select_badge_orange(np.zeros((720, 1280, 3), dtype=np.uint8), raised_box))

    def test_detect_temp_support_blue_plus_guards(self):
        box = [267, 885, 188, 249]
        sugg_box = [257, 872, 208, 275]

        # 1) 正常亮铭牌 + 暗字右侧紧凑蓝 `+` -> True（含 suggestions 规范化）
        pos = _blank_720p(50)
        _paint_hand_card(pos, box)
        pos[1111:1121, 395:406] = (245, 165, 35)
        self.assertIs(bv.detect_temp_support_blue_plus(pos, box), True)
        self.assertIs(bv.detect_temp_support_blue_plus(pos, sugg_box, yolo_label="suggestions"), True)

        # 2) 无蓝 `+` 正常亮卡 -> False
        neg = _blank_720p(50)
        _paint_hand_card(neg, box)
        self.assertIs(bv.detect_temp_support_blue_plus(neg, box), False)

        # 3) Mental 蓝框左缘渗色 (x=0..4) 与顶边 2px 蓝线 (bot-28..bot-26) -> False
        bleed = _blank_720p(50)
        _paint_hand_card(bleed, box)
        bleed[1110:1122, 273:277] = (245, 165, 35)  # 左缘 4x12 蓝条 (cx=0 < 8)
        bleed[1106:1109, 300:360] = (245, 165, 35)  # 顶边 3x60 蓝线（在 bot-25 上方被纵向缩边裁掉）
        self.assertIs(bv.detect_temp_support_blue_plus(bleed, box), False)

        # 4) 压暗卡 / 白闪卡 / 被遮挡且 allow_clipped=False / 非 720p -> 保守返 None
        dimmed = _blank_720p(50)
        _paint_hand_card(dimmed, box, body_bgr=(70, 70, 70), name_bg=(160, 160, 160))
        self.assertIsNone(bv.detect_temp_support_blue_plus(dimmed, box))

        flashed = _blank_720p(250)
        self.assertIsNone(bv.detect_temp_support_blue_plus(flashed, box))
        self.assertIsNone(bv.detect_temp_support_blue_plus(pos, box, vis_right=box[0] + 140, allow_clipped=False))
        self.assertIsNone(bv.detect_temp_support_blue_plus(np.zeros((720, 1280, 3), dtype=np.uint8), box))

    def test_is_hand_band_flashing_low_sat_and_temporal_static_guard(self):
        dark = _blank_720p(45)
        flash = dark.copy()
        flash[930:1060, 120:280] = (246, 246, 246)
        self.assertFalse(bv.is_hand_band_flashing(dark))
        self.assertTrue(bv.is_hand_band_flashing(flash))
        # 从暗帧跳白 -> True
        self.assertTrue(bv.is_hand_band_flashing(flash, prev_frame=dark))
        # 静态高亮白色 3D 舞台服装跨帧不变 -> False
        self.assertFalse(bv.is_hand_band_flashing(flash, prev_frame=flash.copy()))
        # 高饱和彩色舞台亮光 (sat > 25) -> False
        colored = dark.copy()
        colored[930:1060, 120:280] = (232, 232, 255)  # min=232, sat=23 -> ok; test sat=40 -> False
        colored_high_sat = dark.copy()
        colored_high_sat[930:1060, 120:280] = (232, 210, 255)
        self.assertFalse(bv.is_hand_band_flashing(colored_high_sat))

    def test_detect_custom_badge_clipped_hand_box_anchoring_and_suggestions_box(self):
        # 1) 裁切 suggestions 框 (w=160<=196, h=250<=258) 不得向左重居中偏离实体卡
        self.assertEqual(bv._canonical_hand_card_box(100, 884, 160, 250, yolo_label="suggestions"), (100, 884, 160, 250))
        # 真外扩 suggestions 框 (w=208>196) 仍正常重居中到 188x250
        self.assertEqual(bv._canonical_hand_card_box(90, 871, 208, 276, yolo_label="suggestions"), (100, 884, 188, 250))

        # 2) 被邻牌裁切的 122<=bw<175 手牌（bx>=5）：锚定 exp_cx=bx+95 准确检出定制圆标 (True, 2)
        frame = _blank_720p(60)
        full_box = [40, 884, 188, 250]
        _paint_hand_card(frame, full_box, custom_count=2)
        for clipped_w in (168, 160, 145, 122):
            self.assertEqual(
                bv.detect_custom_badge(frame, [40, 884, clipped_w, 250], card_kind="hand"),
                (True, 2),
                f"clipped_w={clipped_w}",
            )
            self.assertEqual(
                bv.detect_custom_badge(frame, [40, 884, clipped_w, 250], card_kind="hand", yolo_label="suggestions"),
                (True, 2),
                f"sugg clipped_w={clipped_w}",
            )

        # 3) 过窄 (bw<122) 或贴左缘 (bx<5) 裁切框保守返回 (None, None)，绝不误报 (False, 0)
        self.assertEqual(bv.detect_custom_badge(frame, [40, 884, 118, 250], card_kind="hand"), (None, None))
        self.assertEqual(bv.detect_custom_badge(frame, [2, 884, 150, 250], card_kind="hand"), (None, None))

    def test_extra_turn_badge_state_dimming_reference_and_small_roi_guards(self):
        rx, ry, rw, rh = bv.EXTRA_TURN_ROI
        pill = _blank_720p(25)
        pill[ry + 2 : ry + rh - 3, rx + 2 : rx + rw - 4] = (252, 252, 252)
        pill[ry + 11 : ry + 26, rx + 14 : rx + 32] = (245, 175, 40)
        self.assertEqual(bv.extra_turn_badge_state(pill), "present")

        # 0.92x 与 0.72x 压暗白胶囊绝不可误判 "absent"（避免清空 _extra_rollover_reserve）
        for scale in (0.92, 0.80, 0.72):
            dim = np.clip(pill.astype(np.float32) * scale, 0, 255).astype(np.uint8)
            self.assertIsNone(bv.extra_turn_badge_state(dim), f"scale={scale}")

        # 纯蓝舞台光仍安全返回 "absent"
        blue_stage = _blank_720p(25)
        blue_stage[ry : ry + rh, rx : rx + rw] = (238, 168, 45)
        self.assertEqual(bv.extra_turn_badge_state(blue_stage), "absent")

        # 非 720p 默认 ROI 返回 None；_extra_turn_inner_white_edges_ok 超小 ROI 返回 False
        self.assertIsNone(bv.extra_turn_badge_state(np.zeros((720, 1280, 3), dtype=np.uint8)))
        self.assertFalse(bv._extra_turn_inner_white_edges_ok(np.ones((10, 10), dtype=bool), (0, 0, 10, 10)))

    def test_is_bright_playable_hand_card_redteam_and_resolution_guards(self):
        box = [18, 883, 193, 249]

        # 1) 真实亮牌 -> True
        good = _blank_720p(50)
        _paint_hand_card(good, box)
        self.assertTrue(bv.is_bright_playable_hand_card(good, box))

        # 2) 压暗 useless (bg=140, ink=25) + "+85" 叠加白光 (name=225, ink=110) -> False
        bloom_useless = _blank_720p(50)
        _paint_hand_card(bloom_useless, box, body_bgr=(165, 175, 185), name_bg=(225, 225, 225), ink_bgr=(110, 110, 110))
        self.assertFalse(bv.is_bright_playable_hand_card(bloom_useless, box))

        # 3) 半白光空白卡 + 仅顶部 1px 暗边框线（零内部文字行）-> False
        border_only = _blank_720p(50)
        _paint_hand_card(border_only, box, body_bgr=(120, 140, 160), name_bg=(245, 245, 245), draw_ink=False)
        border_only[1106:1107, 24:205] = (30, 30, 30)  # 仅 1px 顶边暗线（181px >= 30），但内缩区 0 墨水
        self.assertFalse(bv.is_bright_playable_hand_card(border_only, box))

        # 4) 1080x1920 高分屏（非 720p）不误套 1134 截断上限
        hi = np.full((1920, 1080, 3), 50, dtype=np.uint8)
        hi_box = [100, 1400, 220, 280]
        _paint_hand_card(hi, hi_box)
        self.assertTrue(bv.is_bright_playable_hand_card(hi, hi_box))

    def test_extra_play_banner_thirds_gradient_and_white_text_guard(self):
        x, y, w, h = bv.EXTRA_PLAY_BANNER_ROI
        # 1) 实机天蓝(G=178)->青蓝(G=214)三等分横贯 + 居中白字 (>=80px) -> True
        real_banner = _blank_720p(55)
        real_banner[y : y + h, x : x + w // 3] = (250, 180, 25)
        real_banner[y : y + h, x + w // 3 : x + (w * 2) // 3] = (246, 200, 35)
        real_banner[y : y + h, x + (w * 2) // 3 : x + w] = (242, 214, 40)
        real_banner[y + 14 : y + 32, x + 90 : x + 330 : 4] = (250, 250, 250)
        self.assertTrue(bv.detect_extra_play_banner(real_banner))
        self.assertGreaterEqual(bv.measure_extra_play_banner_ratio(real_banner), 0.70)

        # 2) 单侧青蓝舞台光斑（仅左 1/3 有青色，中右不足 0.20）-> 0.0 / False
        left_blob = _blank_720p(55)
        left_blob[y : y + h, x : x + 100] = (245, 210, 40)
        self.assertEqual(bv.measure_extra_play_banner_ratio(left_blob), 0.0)
        self.assertFalse(bv.detect_extra_play_banner(left_blob))

        # 3) 全宽青蓝带但无居中白字 -> 0.0 / False
        no_text = real_banner.copy()
        no_text[y : y + h, x : x + w] = (245, 205, 35)
        self.assertEqual(bv.measure_extra_play_banner_ratio(no_text), 0.0)
        self.assertFalse(bv.detect_extra_play_banner(no_text))

    def test_same_title_panel_plus_diff_and_exam_attribute_color_720p_guard(self):
        roi = [120, 400, 480, 48]
        # 1) 两帧纯白空白板 (not ink.any()) -> 严返 False
        white1 = _blank_720p(248)
        white2 = _blank_720p(248)
        self.assertFalse(bv.same_title_panel(white1, white2, roi=roi))

        # 2) 长标题 (~720 ink px) 末尾多出一个 '+' (~30 changed ink px，占比 4.1% < 6%，但 >12px 上限) -> False
        t1 = _blank_720p(248)
        t1[416:432, 160:250:2] = (30, 30, 30)  # 16 * 45 = 720 ink px
        t2 = t1.copy()
        t2[420:426, 260:265] = (30, 30, 30)  # +30 changed ink px
        self.assertTrue(bv.same_title_panel(t1, t1.copy(), roi=roi))
        self.assertFalse(bv.same_title_panel(t1, t2, roi=roi))

        # 3) exam_attribute_color 拒绝非 720p 帧
        small = np.full((300, 300, 3), (160, 80, 240), dtype=np.uint8)
        self.assertIsNone(bv.exam_attribute_color(small))


class HudVisionAndHudFastP0P1Tests(unittest.TestCase):
    def test_bt_p0_5_slot_looks_occupied_rejects_smooth_chroma_and_single_edge(self):
        # 1) 平滑高彩舞台聚光灯 (chroma>100, std>35, 无环状边界) -> False
        smooth_spotlight = _blank_720p(80)
        cy6 = round(hv.BUFF_SLOT_BASE_Y + 6 * hv.BUFF_SLOT_PITCH_Y)
        roi6 = (14, cy6 - 30, 60, 60)
        for r in range(60):
            smooth_spotlight[cy6 - 30 + r, 14:74] = (20, int(60 + r * 3), int(240 - r * 2))
        self.assertFalse(hv._slot_looks_occupied(smooth_spotlight, roi6))
        self.assertFalse(hv.detect_buff_sidebar_truncated(smooth_spotlight, [[14, 233, 56, 56]]))

        # 2) 单边 3D 舞台硬剪影（仅 1 条竖边，非闭合 56×56 图标环）-> False
        silhouette = _blank_720p(80)
        silhouette[cy6 - 30 : cy6 + 30, 14:44] = (20, 20, 20)
        silhouette[cy6 - 30 : cy6 + 30, 44:74] = (230, 230, 230)
        self.assertFalse(hv._slot_looks_occupied(silhouette, roi6))

        # 3) 真实 56×56 Buff 图标模板贴图 -> True
        tpl_path = RES_ROOT / "image" / "hif" / "hud_buffs" / "concentration.png"
        if tpl_path.is_file():
            tpl = cv2.imread(str(tpl_path))
            fg = ~((tpl[:, :, 0] < 15) & (tpl[:, :, 1] > 240) & (tpl[:, :, 2] < 15))
            real_icon = _blank_720p(45)
            real_icon[cy6 - 28 : cy6 + 28, 16:72][fg] = tpl[fg]
            self.assertTrue(hv._slot_looks_occupied(real_icon, roi6))
            self.assertTrue(hv.detect_buff_sidebar_truncated(real_icon, [[14, 233, 56, 56]]))

    def test_promoted_overflow_dots_rejects_white_band_and_survives_dim_and_jitter(self):
        # 1) 实心水平白带 y=730..746（旧 mean_diff>=45 会误报 True！）-> 严返 False
        white_band = _blank_720p(40)
        white_band[730:747, 20:70] = (242, 242, 242)
        self.assertFalse(hv.detect_sidebar_overflow_dots(white_band))
        self.assertFalse(hf.detect_sidebar_overflow_dots(white_band))

        # 2) 合法 ⋮ 三联黑边白点：支持 0.72x 压暗与 ±2px 横向 / ±1px 纵向抖动，且驱动 detect_buff_sidebar_truncated
        for dx, dy_off, scale in ((0, 0, 1.0), (2, -1, 1.0), (-2, 1, 0.72)):
            dots = _blank_720p(40)
            cx = hv.OVERFLOW_DOT_X + dx
            for dy_base in hv.OVERFLOW_DOT_YS:
                dy = dy_base + dy_off
                dots[dy - 1 : dy + 2, cx - 1 : cx + 2] = int(round(248 * scale))
            self.assertTrue(hv.detect_sidebar_overflow_dots(dots), (dx, dy_off, scale))
            self.assertTrue(hf.detect_sidebar_overflow_dots(dots), (dx, dy_off, scale))
            self.assertTrue(hv.detect_buff_sidebar_truncated(dots, [[14, 233, 56, 56]]))

        # 3) 独立像素拼凑（3×3 内高饱和色块 + 暗灰低饱和像素分离）-> False
        split_px = _blank_720p(40)
        for dy in hv.OVERFLOW_DOT_YS:
            split_px[dy - 1 : dy + 2, hv.OVERFLOW_DOT_X - 1 : hv.OVERFLOW_DOT_X + 2] = (50, 50, 50)
            split_px[dy, hv.OVERFLOW_DOT_X] = (250, 250, 195)  # min=195, sat=55 > 45
        self.assertFalse(hv.detect_sidebar_overflow_dots(split_px))

    def test_hud_vision_compact_detail_panel_and_offset_alignment(self):
        # 1) 紧凑多字详情白板（h=90，文字盖住 stride-16 行，旧预筛会误返 False）：现直调 panel_title_roi 准确拦住！
        compact = _blank_720p(45)
        top_y = 580
        compact[top_y : top_y + 92, 90:630] = (248, 248, 248)
        compact[top_y : top_y + 2, 90:630] = (205, 205, 205)
        compact[top_y : top_y + 92, 91:95] = (205, 205, 205)
        compact[top_y : top_y + 92, 625:629] = (205, 205, 205)
        # 在 title 下方密布深色文字行，使 stride-16 抽样行白率 <0.85
        for row in range(top_y + 18, top_y + 88, 4):
            compact[row : row + 2, 140:580] = (40, 40, 40)
        self.assertTrue(hv._is_card_detail_preview_open(compact))

        # 2) ADDITIONAL_USES_DIGIT_ROI_OFFSET 与 HUD_FIXED_BADGE_TEMPLATES[0]["digits_roi_offset"] 对齐
        self.assertEqual(hv.HUD_FIXED_BADGE_TEMPLATES[0]["digits_roi_offset"], hv.ADDITIONAL_USES_DIGIT_ROI_OFFSET)
        self.assertEqual(hv.ADDITIONAL_USES_DIGIT_ROI_OFFSET, (36, 36, 48, 30))

    def test_hud_fast_stamina_hardening_drink_collision_badge_crc_and_batch_rival_preservation(self):
        x, y, w, h = hf.STAMINA_BAR_ROI
        # 1) read_stamina_bar_ratio：亮色非槽框背景返 None；暗色无反差非战斗块返 None；低体红/黄正常读；断续噪点仅取最长连续段
        bright_stage = _blank_720p(210)
        bright_stage[y : y + h, x : x + w] = (120, 220, 70)
        self.assertIsNone(hf.read_stamina_bar_ratio(bright_stage))

        low_red = _blank_720p(30)
        low_red[y : y + h, x : x + 34] = (35, 45, 230)
        self.assertAlmostEqual(hf.read_stamina_bar_ratio(low_red), 34 / float(w), places=2)

        # 低体鲜红条配实机较深边框 (border=80 / 90)：HSV V 对比 (210-90=120 >= 25) 不得误返 None
        for border_v, red_bgr in ((80, (25, 30, 210)), (90, (20, 25, 190))):
            red_b = _blank_720p(border_v)
            red_b[y : y + h, x : x + 22] = red_bgr
            self.assertAlmostEqual(hf.read_stamina_bar_ratio(red_b), 22 / float(w), places=2, msg=(border_v, red_bgr))

        low_yellow = _blank_720p(30)
        low_yellow[y : y + h, x : x + 46] = (35, 210, 235)
        self.assertAlmostEqual(hf.read_stamina_bar_ratio(low_yellow), 46 / float(w), places=2)

        scattered = _blank_720p(30)
        for sx in range(0, w - 5, 10):
            scattered[y : y + h, x + sx : x + sx + 4] = (120, 220, 70)
        self.assertAlmostEqual(hf.read_stamina_bar_ratio(scattered), 4 / float(w), places=2)

        # 2) scan_drink_slots 保留 collision_ambiguous 与 second_name（含缓存命中）
        reader = hf.FastHudReader(base_dir=ROOT, drink_templates={"dummy": {}})
        frame = _blank_720p(35)
        fake_verdict = {
            "matched_name": "初星黒酢",
            "score": 0.91,
            "margin": 0.01,
            "collision_ambiguous": True,
            "second_name": "烏龍茶",
        }
        with patch.object(dv, "_slot_crop_has_drink", side_effect=[True, False, False, False]), \
                patch.object(dv, "classify_battle_slot_drink", return_value=fake_verdict):
            slots1 = reader.scan_drink_slots(frame)
            slots2 = reader.scan_drink_slots(frame)
        self.assertTrue(slots1[0]["collision_ambiguous"])
        self.assertEqual(slots1[0]["second_name"], "烏龍茶")
        self.assertFalse(slots1[0]["cached"])
        self.assertTrue(slots2[0]["cached"])
        self.assertTrue(slots2[0]["collision_ambiguous"])
        self.assertEqual(slots2[0]["second_name"], "烏龍茶")
        self.assertFalse(slots1[1]["collision_ambiguous"])
        self.assertIsNone(slots1[1]["second_name"])

        # 3) _remaining_actions_sig 覆盖 x=12..104（修改 x=101 必须触发签名失效）
        sig_a = reader._remaining_actions_sig(frame, None)
        frame_right_digit = frame.copy()
        frame_right_digit[790:810, 100:103] = (245, 245, 245)
        sig_b = reader._remaining_actions_sig(frame_right_digit, None)
        self.assertNotEqual(sig_a[0], sig_b[0])

        # 4) _scan_slots_batch 同键 active/inactive 双模板不挤掉异键竞争 Buff（#462-13）
        gc_tpl = RES_ROOT / "image" / "hif" / "hud_buffs" / "good_condition.png"
        pc_tpl = RES_ROOT / "image" / "hif" / "hud_buffs" / "perfect_condition.png"
        if gc_tpl.is_file() and pc_tpl.is_file():
            tpl = cv2.imread(str(gc_tpl))
            fg = ~((tpl[:, :, 0] < 15) & (tpl[:, :, 1] > 240) & (tpl[:, :, 2] < 15))
            slot_img = _blank_720p(40)
            sy0 = hf.HUD_SIDEBAR_SLOTS[0]
            slot_img[sy0 : sy0 + 56, hf.HUD_SLOT_X : hf.HUD_SLOT_X + 56][fg] = tpl[fg]
            seen_ids: list[str] = []
            orig_fine = hf._fine_sqdiff_sim_56

            def spy_fine(img, sx, sy, entry):
                seen_ids.append(entry["spec"]["id"])
                return orig_fine(img, sx, sy, entry)

            with patch.object(hf, "_fine_sqdiff_sim_56", side_effect=spy_fine):
                reader._scan_slots_batch(slot_img, ((hf.HUD_SLOT_X, sy0),), reader._bank["sidebar"], top_k=2)
            distinct_keys = {
                next(e["spec"]["buff_key"] for e in reader._bank["sidebar"]["entries"] if e["spec"]["id"] == sid)
                for sid in seen_ids
            }
            self.assertGreaterEqual(len(distinct_keys), 2, f"same-key pair evicted rival buff_key: {seen_ids}")

        # 5) _read_cached_number 在指定 format_name='integer' 时拒收单位冲突 '50%'
        class _PctRec:
            def decode(self, *_a, **_k):
                return ("50%", 0.96, 0.98)

        reader_pct = hf.FastHudReader(base_dir=ROOT, rec_decoder=_PctRec(), drink_templates={})
        self.assertIsNone(reader_pct._read_cached_number("conc", frame, (50, 260, 100, 42), format_name="integer"))


if __name__ == "__main__":
    unittest.main()
