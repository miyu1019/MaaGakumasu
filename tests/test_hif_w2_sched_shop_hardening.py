"""Wave 2 非战斗视觉加固与 Run #3 实机修复专项单测（drinks / schedule / entry_recovery / shop）。"""
from __future__ import annotations

import pathlib
import re
import sys
import unittest
from contextlib import contextmanager
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
TESTS_DIR = ROOT / "tests"
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
for entry in (str(ROOT), str(TESTS_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from extensions.hif import drink_vision, ui_vision  # noqa: E402
from tests.test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
DRINKS = _MODS["drinks"]
SCHEDULE = _MODS["schedule"]
ENTRY = _MODS["entry_recovery"]
SHOP = _MODS["shop"]

DrinkAuto = DRINKS.ProduceHIF__ProduceHIFDrinkAuto
KeepDrinkAuto = DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto
LessonAuto = SCHEDULE.ProduceHIF__ProduceHIFLessonAuto
TrainAuto = SCHEDULE.ProduceHIF__ProduceHIFTrainAuto
RestAuto = SCHEDULE.ProduceHIF__ProduceHIFRestAuto
OptionAuto = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto
ClickRecoAuto = SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto
ReChallengeAuto = SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto
ConsultAuto = SHOP.ProduceHIF__ProduceHIFConsultAuto
CardCustomAuto = SHOP.ProduceHIF__ProduceHIFCardCustomAuto


def _load_template(rel_path: str) -> np.ndarray:
    path = CONTENT_ROOT / "resource/base/image" / rel_path
    assert path.is_file(), f"Missing template: {path}"
    img = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert img is not None, f"Unreadable template: {path}"
    return img


def _textured_bg(val: int = 55) -> np.ndarray:
    frame = np.full((1280, 720, 3), val, dtype=np.uint8)
    delta = -35 if val >= 200 else 30
    frame[:120, :180] = (
        max(0, min(255, val + delta)),
        max(0, min(255, val + (delta * 2) // 3)),
        max(0, min(255, val + delta // 3)),
    )
    frame[200:260, 500:680] = (
        max(0, min(255, val + delta)),
        max(0, min(255, val + delta // 2)),
        max(0, min(255, val + delta)),
    )
    return frame


def _paint_comment_bubble(frame: np.ndarray, *, with_text: bool = True) -> np.ndarray:
    out = frame.copy()
    x, y, w, h = ConsultAuto.COMMENT_BUBBLE_BOX
    out[y : y + h, x : x + w] = (250, 250, 250)
    if with_text:
        # 模拟日文对白深色字迹笔画（两行字符块，暗像素占比约 4%）
        for row_y in (y + 30, y + 62):
            for char_x in range(x + 48, x + 460, 26):
                out[row_y : row_y + 16, char_x : char_x + 4] = (55, 55, 55)
                out[row_y + 6 : row_y + 10, char_x : char_x + 14] = (60, 60, 60)
                out[row_y : row_y + 16, char_x + 12 : char_x + 15] = (55, 55, 55)
    return out


def _paint_shop_slot_borders(
    frame: np.ndarray,
    pos: tuple[int, int],
    bgr: tuple[int, int, int],
    *,
    thickness: int = 4,
    row_span: tuple[int, int] = (-45, 90),
) -> np.ndarray:
    out = frame.copy()
    x, y = pos
    y0, y1 = y + row_span[0], y + row_span[1]
    out[y0:y1, x - 68 : x - 68 + thickness] = bgr
    out[y0:y1, x + 65 : x + 65 + thickness] = bgr
    return out


def _paint_shop_slot_corner_brackets(
    frame: np.ndarray,
    pos: tuple[int, int],
    bgr: tuple[int, int, int],
    *,
    thickness: int = 4,
) -> np.ndarray:
    """模拟实机商店四角橙色选中角框（中场 y=757 落入 [y-50:y+95] 约 50/145 ≈ 0.345 行覆盖率）。"""
    out = frame.copy()
    x, y = pos
    # 实机上角 y=[680..718] 在 [y-50..y-39] 露 11px，下角 y=[790..828] 露 39px -> 共 ~50/145 行
    for ry0, ry1 in ((y - 50, y - 39), (y + 33, y + 72)):
        out[ry0:ry1, x - 68 : x - 68 + thickness] = bgr
        out[ry0:ry1, x + 65 : x + 65 + thickness] = bgr
    return out


def _paint_card_corners(
    frame: np.ndarray,
    pos: tuple[int, int],
    bgr: tuple[int, int, int] = (45, 155, 250),
    *,
    dy_offset: int = 0,
) -> np.ndarray:
    out = frame.copy()
    x, y = pos
    for bx, by in ((x - 66, y - 70), (x + 30, y - 70), (x - 66, y + 63), (x + 30, y + 63)):
        yy = by + dy_offset
        out[yy : yy + 8, bx : bx + 36] = bgr
    return out


@contextmanager
def _virtual_clock(start: float = 100.0):
    now = [float(start)]

    def mono() -> float:
        return now[0]

    def sleep(sec: float) -> None:
        now[0] += max(0.0, float(sec))

    with patch.object(SHOP.time, "monotonic", side_effect=mono), \
            patch.object(SCHEDULE.time, "monotonic", side_effect=mono), \
            patch.object(COMMON.time, "monotonic", side_effect=mono), \
            patch.object(COMMON.time, "sleep", side_effect=sleep):
        yield now


class DrinksHardeningTest(unittest.TestCase):
    def test_bar_slot_centers_derived_from_drink_vision_and_normalizes_1080p_and_rejects_stub(self):
        self.assertEqual(DrinkAuto.BAR_SLOT_X, [c[0] for c in drink_vision.BAR_SLOT_CENTERS])
        self.assertEqual(DrinkAuto.BAR_SLOT_X, [62, 146, 232, 317])
        self.assertEqual(DrinkAuto.BAR_SLOT_Y, drink_vision.BAR_SLOT_CENTERS[0][1])
        self.assertEqual(DrinkAuto.BAR_SLOT_Y, 1213)

        # #460 Nit-1: 含 .shape=(1280,720,3) 但不支持切片的非 ndarray 桩对象必须安全返回 False/0
        fake_stub = NS(shape=(1280, 720, 3))
        self.assertFalse(DrinkAuto._slot_has_drink(fake_stub, 62, 1213))
        self.assertEqual(DrinkAuto._bar_filled_count(fake_stub), 0)
        self.assertFalse(DrinkAuto._bar_full(fake_stub))

        # 1080×1920 9:16 帧贴入真实 0.55x 压暗饮料图标 -> 自动归一化并准确计数
        frame = np.full((1280, 720, 3), 130, dtype=np.uint8)
        raw = cv2.imread(str(drink_vision._default_image_root() / "22.webp"))
        self.assertIsNotNone(raw)
        tile = cv2.resize(cv2.resize(raw, (96, 96))[12:84, 12:84], (64, 64))
        dim55 = np.clip(tile.astype(np.float32) * 0.55, 0, 255).astype(np.uint8)
        for cx in DrinkAuto.BAR_SLOT_X[:3]:
            cy = DrinkAuto.BAR_SLOT_Y
            frame[cy - 32 : cy + 32, cx - 32 : cx + 32] = dim55
        hi_frame = cv2.resize(frame, (1080, 1920))
        self.assertEqual(DrinkAuto._bar_filled_count(frame), 3)
        self.assertEqual(DrinkAuto._bar_filled_count(hi_frame), 3)
        self.assertTrue(DrinkAuto._slot_has_drink(hi_frame, DrinkAuto.BAR_SLOT_X[0], DrinkAuto.BAR_SLOT_Y))
        self.assertFalse(DrinkAuto._slot_has_drink(hi_frame, DrinkAuto.BAR_SLOT_X[3], DrinkAuto.BAR_SLOT_Y))
        # 非 9:16 横屏拒绝
        self.assertEqual(DrinkAuto._bar_filled_count(np.full((720, 1280, 3), 120, dtype=np.uint8)), 0)

    def test_receive_button_color_delegates_to_ui_vision_closing_dead_zone_and_b_floor(self):
        box = [300, 1078, 120, 34]

        def frame_btn(rgb):
            frame = _textured_bg(200)
            x, y, w, h = DrinkAuto.RECEIVE_BUTTON_COLOR_ROI
            frame[y : y + h, x : x + w] = (rgb[2], rgb[1], rgb[0])
            return frame

        # 原 R∈[221,234] 死区现在准确归类为 ready
        for rgb in ((220, 120, 50), (225, 125, 50), (228, 125, 50), (234, 130, 45), (255, 140, 40)):
            with self.subTest(ready_rgb=rgb):
                self.assertEqual(DrinkAuto._classify_receive_button_color(frame_btn(rgb), box), "ready")
                hi = cv2.resize(frame_btn(rgb), (1080, 1920))
                self.assertEqual(DrinkAuto._classify_receive_button_color(hi, box), "ready")

        # 原 b<35 被丢弃为 inactive 的压暗橙 (191,90,15) 与实机禁用 (186,114,76) 均准确归类为 dimmed
        for rgb in ((191, 90, 15), (186, 114, 76), (219, 120, 75), (155, 70, 20)):
            with self.subTest(dimmed_rgb=rgb):
                self.assertEqual(DrinkAuto._classify_receive_button_color(frame_btn(rgb), box), "dimmed")

        # 灰显 / 全屏橙色平帧 / 非数组桩
        self.assertEqual(DrinkAuto._classify_receive_button_color(frame_btn((150, 150, 150)), box), "gray")
        flat_orange = np.full((1280, 720, 3), (45, 140, 250), dtype=np.uint8)
        self.assertEqual(DrinkAuto._classify_receive_button_color(flat_orange, box), "inactive")
        self.assertEqual(DrinkAuto._classify_receive_button_color(object(), box), "unknown")

        # _keep_button_enabled 同样归一化 1080p 且拒绝压暗橙与全橙平帧
        keep_ok = _textured_bg(230)
        keep_ok[1125:1185, 260:345] = (45, 140, 250)
        keep_dim = _textured_bg(230)
        keep_dim[1125:1185, 260:345] = (76, 115, 186)
        self.assertTrue(KeepDrinkAuto._keep_button_enabled(keep_ok))
        self.assertTrue(KeepDrinkAuto._keep_button_enabled(cv2.resize(keep_ok, (1080, 1920))))
        self.assertFalse(KeepDrinkAuto._keep_button_enabled(keep_dim))
        self.assertFalse(KeepDrinkAuto._keep_button_enabled(flat_orange))


class ScheduleAndEntryHardeningTest(unittest.TestCase):
    def setUp(self):
        LessonAuto._recognition_gate_until = 0.0
        LessonAuto._recognition_screen_snapshot = None
        TrainAuto._clear_recognition_gate()
        RestAuto._clear_recognition_gate()
        OptionAuto._recognition_gate_until = 0.0
        OptionAuto._recognition_screen_snapshot = None

    def tearDown(self):
        LessonAuto._recognition_gate_until = 0.0
        LessonAuto._recognition_screen_snapshot = None
        TrainAuto._clear_recognition_gate()
        RestAuto._clear_recognition_gate()
        OptionAuto._recognition_gate_until = 0.0
        OptionAuto._recognition_screen_snapshot = None

    def test_click_reco_box_orange_gate_delegates_to_ui_vision_survives_092x_and_rejects_fades(self):
        tpl = _load_template("next.png")
        th, tw = tpl.shape[:2]
        box = [314, 1129, tw, th]

        def make_frame(scale: float):
            frame = _textured_bg(45)
            frame[1129 : 1129 + th, 314 : 314 + tw] = np.clip(tpl.astype(np.float32) * scale, 0, 255).astype(np.uint8)
            return frame

        # 0.92x 轻暗不再触发 R>=235 悬崖，1080p 帧配 720p box 正常通过
        self.assertTrue(ClickRecoAuto._is_bright_orange_enabled(make_frame(1.0), box))
        self.assertTrue(ClickRecoAuto._is_bright_orange_enabled(make_frame(0.92), box))
        self.assertTrue(ClickRecoAuto._is_bright_orange_enabled(cv2.resize(make_frame(1.0), (1080, 1920)), box))
        self.assertFalse(ClickRecoAuto._is_bright_orange_enabled(make_frame(0.74), box))
        self.assertFalse(ClickRecoAuto._is_bright_orange_enabled(cv2.resize(make_frame(0.74), (1080, 1920)), box))

        # 纯黑/纯白/全橙平帧一律拒判，非数组测试桩仍优雅放行
        for flat_val in ((0, 0, 0), (255, 255, 255), (45, 140, 250)):
            flat = np.full((1280, 720, 3), flat_val, dtype=np.uint8)
            self.assertFalse(ClickRecoAuto._is_bright_orange_enabled(flat, box), flat_val)
        self.assertTrue(ClickRecoAuto._is_bright_orange_enabled(None, box))
        self.assertTrue(ClickRecoAuto._is_bright_orange_enabled(object(), box))

    def test_rechallenge_and_entry_retry_buttons_delegate_to_ui_vision_without_bleed(self):
        tpl = _load_template("hif/produce/hif_rechallenge.png")
        th, tw = tpl.shape[:2]
        x0, y0 = 32, 1112
        center = (x0 + tw // 2, y0 + th // 2)

        # 暗底上 0.90x 轻暗 hif_rechallenge.png：去除了原 35% 框外渗边，仍稳过
        dark_bg = _textured_bg(35)
        dark_bg[y0 : y0 + th, x0 : x0 + tw] = np.clip(tpl.astype(np.float32) * 0.90, 0, 255).astype(np.uint8)
        self.assertTrue(ReChallengeAuto._rechallenge_enabled(dark_bg, center))
        self.assertTrue(ReChallengeAuto._rechallenge_enabled(cv2.resize(dark_bg, (1080, 1920)), center))

        # 白底上置灰按钮：不因框外白背景渗入而误放行
        white_bg = _textured_bg(250)
        white_bg[y0 : y0 + th, x0 : x0 + tw] = (180, 180, 180)
        self.assertFalse(ReChallengeAuto._rechallenge_enabled(white_bg, center))

        # entry_recovery._retry_button_enabled 拒绝米黄/黄绿/暗橙/纯色平帧，接受亮白/亮橙/亮青及 1080p
        retry_box = [400, 1120, 160, 48]
        for bad_bgr in (
            (165, 205, 215),  # 暖米黄
            (150, 230, 220),  # 浅黄
            (95, 215, 215),   # 黄绿队服
            (60, 100, 210),   # 压暗橙
            (76, 115, 186),   # 实机禁用暗橙
            (180, 180, 180),  # 置灰
        ):
            with self.subTest(bad_bgr=bad_bgr):
                frame = _textured_bg(45)
                frame[1120:1168, 400:560] = bad_bgr
                self.assertFalse(ENTRY._retry_button_enabled(frame, retry_box))

        for flat_bgr in ((0, 0, 0), (250, 250, 250), (45, 140, 250)):
            flat = np.full((1280, 720, 3), flat_bgr, dtype=np.uint8)
            self.assertFalse(ENTRY._retry_button_enabled(flat, retry_box))
            self.assertFalse(ReChallengeAuto._rechallenge_enabled(flat, center))

        for good_bgr in ((248, 248, 248), (45, 140, 250), (235, 195, 50)):
            with self.subTest(good_bgr=good_bgr):
                frame = _textured_bg(45)
                frame[1120:1168, 400:560] = good_bgr
                self.assertTrue(ENTRY._retry_button_enabled(frame, retry_box))
                self.assertTrue(ENTRY._retry_button_enabled(cv2.resize(frame, (1080, 1920)), retry_box))

    def test_all_four_recognition_gates_normalize_1080p_frames(self):
        # 构造在 y∈[750..1150] 和 y∈[250..1050] 均有清晰纹理的 720p 帧，并缩放到 1080×1920
        base = _textured_bg(50)
        base[320:420, 100:600] = (230, 190, 90)
        base[880:1100, 80:640] = (240, 230, 220)
        base[920:1040, 200:520] = (60, 140, 240)
        changed = _textured_bg(120)
        changed[320:1050, 80:640] = (40, 180, 70)

        hi_base = cv2.resize(base, (1080, 1920))
        hi_changed = cv2.resize(changed, (1080, 1920))
        landscape = np.full((720, 1280, 3), 100, dtype=np.uint8)

        # 1) TrainAuto
        TrainAuto._arm_recognition_gate(5, hi_base, 101)
        self.assertIsNotNone(TrainAuto._recognition_screen_snapshot)
        self.assertTrue(TrainAuto._same_screen_as_before_click(hi_base))
        self.assertTrue(TrainAuto._same_screen_as_before_click(base))
        self.assertFalse(TrainAuto._same_screen_as_before_click(hi_changed))
        self.assertFalse(TrainAuto._same_screen_as_before_click(landscape))

        # 2) RestAuto
        RestAuto._arm_recognition_gate(4, hi_base, 102)
        self.assertTrue(RestAuto._same_screen_as_before_click(hi_base))
        self.assertFalse(RestAuto._same_screen_as_before_click(hi_changed))
        self.assertFalse(RestAuto._same_screen_as_before_click(landscape))

        # 3) LessonAuto & OptionAuto（超时后比对同屏会打印告警）
        for cls in (LessonAuto, OptionAuto):
            with self.subTest(cls=cls.__name__):
                warns = []
                clock = [1000.0]
                with patch.object(SCHEDULE.time, "time", side_effect=lambda: clock[0]), \
                        patch.object(SCHEDULE.logger, "warning", side_effect=warns.append):
                    cls._arm_recognition_gate(hi_base)
                    clock[0] = 1010.0
                    self.assertFalse(cls._recognition_gate_active(hi_base))
                self.assertEqual(len(warns), 1)
                warns.clear()
                with patch.object(SCHEDULE.time, "time", side_effect=lambda: clock[0]), \
                        patch.object(SCHEDULE.logger, "warning", side_effect=warns.append):
                    cls._arm_recognition_gate(hi_base)
                    clock[0] = 1020.0
                    self.assertFalse(cls._recognition_gate_active(hi_changed))
                self.assertEqual(warns, [])

    def test_option_auto_shaded_preview_relaxed_header_and_click1_refresh_prevent_false_exit(self):
        # 1) 紫幕半透明未选条叠深色服装压暗至 ~148 (BGR=(155, 132, 180))：伴随已选实色条时仍能稳定检出 3 行
        dark_preview = _textured_bg(30)
        dark_preview[665:735, 120:610] = (155, 132, 180)  # min=132>=125, max=180>=175, mean=155.7>=145
        dark_preview[680:720, 85:115] = (120, 80, 235)    # Vo 徽章
        dark_preview[765:835, 120:610] = (235, 135, 65)   # Da 已选实色条
        dark_preview[780:820, 85:115] = (235, 135, 65)
        dark_preview[865:935, 120:610] = (155, 132, 180)
        dark_preview[880:920, 85:115] = (75, 190, 240)    # Vi 徽章
        rows = OptionAuto._detect_choice_rows(dark_preview)
        self.assertEqual([(attr, sel) for attr, _b, sel in rows], [("Vo", False), ("Da", True), ("Vi", False)])

        # 2) _is_lesson_header_present：0.80x 轻暗白底标题通过，且非弹窗纯白亮背景不误拦截
        ctx_hdr = NS(
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[NS(text="授業", box=[45, 55, 80, 40])])
        )
        dim_hdr_white_bg = np.full((1280, 720, 3), 235, dtype=np.uint8)
        dim_hdr_white_bg[40:155, 32:192] = (195, 195, 195)  # 0.80x 轻暗白底标题
        self.assertTrue(OptionAuto._is_lesson_header_present(ctx_hdr, dim_hdr_white_bg))

        # 真正的居中白弹窗（中央白 + 两侧暗幕遮罩）仍被拦截，不触发冗余 OCR
        modal_frame = _textured_bg(60)
        modal_frame[40:155, 32:192] = (235, 235, 235)
        modal_frame[310:420, 180:540] = (248, 248, 248)
        ctx_no_ocr = NS(run_recognition=lambda *_a, **_k: self.fail("居中白弹窗应被前置拦截，不应调 OCR"))
        self.assertFalse(OptionAuto._is_lesson_header_present(ctx_no_ocr, modal_frame))

        # 3) _run_dynamic_option：Click 1 切到预览态后刷新 clicked_image；若 Click 2 漏击且行检偶发空返回，绝不误判离页
        white_opts = _textured_bg(55)
        white_opts[665:735, 120:610] = (238, 238, 238)
        white_opts[680:720, 85:115] = (120, 80, 235)
        white_opts[765:835, 120:610] = (238, 238, 238)
        white_opts[780:820, 85:115] = (235, 135, 65)
        white_opts[865:935, 120:610] = (238, 238, 238)
        white_opts[880:920, 85:115] = (75, 190, 240)

        # 模拟 Click 1 生效后进入极暗预览帧（行检故意返回 []，仅靠饱和条被识别为预览态并刷新 clicked_image）
        extreme_preview = dark_preview.copy()
        extreme_preview[665:735, 120:610] = (95, 90, 110)
        extreme_preview[865:935, 120:610] = (95, 90, 110)
        self.assertEqual(OptionAuto._detect_choice_rows(extreme_preview), [])
        self.assertTrue(OptionAuto._has_choice_or_preview_bars(extreme_preview))
        # 若未刷新 clicked_image，white_opts vs extreme_preview 像素差远大于 8 会导致假离页
        self.assertTrue(OptionAuto._frame_region_changed(white_opts, extreme_preview))
        self.assertFalse(OptionAuto._frame_region_changed(extreme_preview, extreme_preview))

        exit_frame = _textured_bg(170)
        # 帧序：initial -> stable -> post_click1(extreme_preview) -> 2帧仍停在 extreme_preview(不得误判离页) -> 2帧真离页
        frames = [white_opts, white_opts, extreme_preview, extreme_preview, extreme_preview, exit_frame, exit_frame]
        idx = [0]
        clicks = []
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frames[min(idx[0], len(frames) - 1)])),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            get_node_data=lambda _n: {},
        )

        def tracked_cap(_c):
            cur = frames[min(idx[0], len(frames) - 1)]
            idx[0] += 1
            return cur

        with _virtual_clock(100.0), \
                patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=tracked_cap), \
                patch.object(COMMON, "_safe_profession_view", return_value={"schedule": {"lesson1_category": "集中"}}):
            self.assertTrue(OptionAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFOptionFlag")))

        # 确认没有在第 4/5 帧（extreme_preview 滞留）时假离页，而是完整走到第 6/7 帧真离页
        self.assertEqual(idx[0], 7)
        self.assertEqual(clicks, [(360, 800), (360, 800)])


class ShopHardeningTest(unittest.TestCase):
    def test_shop_slot_selected_narrow_strips_zero_overlap_080x_orange_and_yellow_rejection(self):
        slot0, slot1 = ConsultAuto.DRINK_SLOTS[0], ConsultAuto.DRINK_SLOTS[1]
        mid0, mid1 = ConsultAuto.CUSTOM_END_DRINK_SLOTS[0], ConsultAuto.CUSTOM_END_DRINK_SLOTS[1]
        bg = _textured_bg(50)

        # 1) 实机四角橙框几何（行覆盖率 ~0.345，1.0x 与 0.80x 轻暗）-> 精准命中中场与相谈格且零邻格重叠
        for orange_bgr in ((45, 140, 255), (36, 112, 204)):
            with self.subTest(orange_bgr=orange_bgr):
                bracket_mid = _paint_shop_slot_corner_brackets(bg, mid0, orange_bgr)
                self.assertTrue(ConsultAuto._shop_slot_selected(bracket_mid, mid0))
                self.assertFalse(ConsultAuto._shop_slot_selected(bracket_mid, mid1))
                self.assertTrue(ConsultAuto._shop_slot_selected(cv2.resize(bracket_mid, (1080, 1920)), mid0))

                frame = _paint_shop_slot_borders(bg, slot0, orange_bgr)
                self.assertTrue(ConsultAuto._shop_slot_selected(frame, slot0))
                self.assertFalse(ConsultAuto._shop_slot_selected(frame, slot1))
                self.assertTrue(ConsultAuto._shop_slot_selected(cv2.resize(frame, (1080, 1920)), slot0))

        # 2) 纯黄 RGB=(240,200,50) -> BGR=(50,200,240) 必须拒判
        yellow = _paint_shop_slot_borders(bg, slot0, (50, 200, 240), thickness=10)
        self.assertFalse(ConsultAuto._shop_slot_selected(yellow, slot0))

        # 3) 仅占 30/145 ≈ 0.207 (<0.25) 行高的局部橙色斑块必须拒判
        short_blob = _paint_shop_slot_borders(bg, slot0, (45, 140, 255), thickness=8, row_span=(0, 30))
        self.assertFalse(ConsultAuto._shop_slot_selected(short_blob, slot0))

        # 4) 全屏橙色平帧与非 9:16 帧拒判
        self.assertFalse(ConsultAuto._shop_slot_selected(np.full((1280, 720, 3), (45, 140, 250), dtype=np.uint8), slot0))
        self.assertFalse(ConsultAuto._shop_slot_selected(np.full((720, 1280, 3), (45, 140, 250), dtype=np.uint8), slot0))

    def test_comment_bubble_rejects_white_flash_and_never_aborts_finish_consult(self):
        consult = ConsultAuto()
        shop_bg = _textured_bg(55)
        real_bubble = _paint_comment_bubble(shop_bg, with_text=True)
        blank_white_box = _paint_comment_bubble(shop_bg, with_text=False)
        flat_white = np.full((1280, 720, 3), 252, dtype=np.uint8)
        near_white_flash = np.full((1280, 720, 3), 248, dtype=np.uint8)
        near_white_flash[10:30, 10:30] = (120, 120, 120)  # 非严格平帧但全屏白闪

        self.assertTrue(consult._comment_bubble_present(real_bubble))
        self.assertTrue(consult._comment_bubble_present(cv2.resize(real_bubble, (1080, 1920))))
        self.assertFalse(consult._comment_bubble_present(blank_white_box))
        self.assertFalse(consult._comment_bubble_present(flat_white))
        self.assertFalse(consult._comment_bubble_present(near_white_flash))

        # 端到端 _finish_consult：遇全屏白闪时不得误进气泡关闭而提前放弃点击「終了」
        clicks = []
        seq = [flat_white, shop_bg]

        def run_rec(_node, _img, pipeline_override=None):
            roi = (pipeline_override or {}).get("ProduceHIF__ProduceRecognitionScore", {}).get("roi")
            if roi == consult.END_ROI:
                return NS(hit=True, filtered_results=[NS(text="終了", box=[600, 1060, 80, 40])])
            return NS(hit=False, filtered_results=[])

        ctx = NS(tasker=NS(stopping=False), run_recognition=run_rec)
        with patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=lambda _c: seq.pop(0) if seq else shop_bg), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks.append((x, y)) or True):
            consult._finish_consult(ctx)
        self.assertEqual(clicks, [(640, 1080)])

    def test_select_row_click_range_pitch_1465_and_selected_card_pos_drift_tolerance(self):
        self.assertEqual(CardCustomAuto.SELECT_ROW_CLICK_RANGE, (624, 918))
        self.assertAlmostEqual(CardCustomAuto.SELECT_ROW_PITCH, 146.5)

        action = CardCustomAuto()
        action._select_list_offset = 1000
        visible = action._visible_select_rows()
        self.assertTrue(visible)
        for row, y in visible:
            self.assertEqual(y, round(624 + row * 146.5) - 1000)
            self.assertGreaterEqual(y, 624)
            self.assertLessEqual(y, 918)

        # _selected_card_pos 支持 ±3px 纵向偏移、0.80x 轻暗及 1080p，拒绝 ±6px 越偏与全橙平帧
        pos = (140, 917)
        bg = _textured_bg(40)
        for dy in (-3, 0, 3):
            with self.subTest(dy=dy):
                frame = _paint_card_corners(bg, pos, (36, 124, 200), dy_offset=dy)
                self.assertTrue(CardCustomAuto._selected_card_pos(frame, pos))
                self.assertTrue(CardCustomAuto._selected_card_pos(cv2.resize(frame, (1080, 1920)), pos))
        self.assertFalse(CardCustomAuto._selected_card_pos(_paint_card_corners(bg, pos, dy_offset=8), pos))
        self.assertFalse(
            CardCustomAuto._selected_card_pos(np.full((1280, 720, 3), (45, 155, 250), dtype=np.uint8), pos)
        )

    def test_heal_fraction_roi_ignores_low_hp_narrow_green_bar_and_picks_lowest_heart(self):
        hp_roi = [275, 619, 205, 70]
        # 场景 1：低血量窄绿 HP 条（40×12，aspect=3.33）+ 下方绿心（24×22，aspect=1.09）
        frame1 = np.full((1280, 720, 3), 240, dtype=np.uint8)
        frame1[623:635, 285:325] = (70, 210, 70)   # 40×12 低血绿条
        frame1[647:669, 295:319] = (60, 215, 75)   # 24×22 绿心
        self.assertEqual(CardCustomAuto._heal_fraction_roi(frame1, hp_roi), [322, 619, 158, 70])
        self.assertEqual(CardCustomAuto._heal_fraction_roi(cv2.resize(frame1, (1080, 1920)), hp_roi), [322, 619, 158, 70])

        # 场景 2：极低血量短绿条（16×12，aspect=1.33 仍在 0.7..1.5 内）位于上方，仍选取最下方绿心
        frame2 = np.full((1280, 720, 3), 240, dtype=np.uint8)
        frame2[623:635, 285:301] = (70, 210, 70)   # 上方 16×12 极低血绿条
        frame2[647:669, 295:319] = (60, 215, 75)   # 下方 24×22 绿心
        self.assertEqual(CardCustomAuto._heal_fraction_roi(frame2, hp_roi), [322, 619, 158, 70])

        # 非 9:16 帧保守返回 None
        self.assertIsNone(CardCustomAuto._heal_fraction_roi(np.full((720, 1280, 3), 240, dtype=np.uint8), hp_roi))

    def test_select_cell_selectable_and_confirm_completed_normalize_and_guard_nan(self):
        # _select_cell_selectable：非 9:16 帧（normalized_image=None）必须 fail-open 返回 True（交点击+OCR）
        non_9_16 = np.full((1000, 1000, 3), 20, dtype=np.uint8)
        self.assertTrue(CardCustomAuto._select_cell_selectable(non_9_16, (140, 624), []))

        # 1080×1920 帧上空位被准确剔除，非空亮卡放行
        frame_720 = np.full((1280, 720, 3), 25, dtype=np.uint8)
        frame_720[624 - 48 : 624 + 48, 140 - 48 : 140 + 48] = (235, 235, 235)
        frame_720[624 - 24 : 624 + 24, 140 - 24 : 140 + 24] = (50, 120, 240)
        frame_1080 = cv2.resize(frame_720, (1080, 1920))
        self.assertTrue(CardCustomAuto._select_cell_selectable(frame_1080, (140, 624), []))
        self.assertFalse(CardCustomAuto._select_cell_selectable(frame_1080, (286, 624), []))

        # _confirm_completed：540×960 帧不再因空切片产生 NaN 旁路；非 9:16 帧直接返 False；1080p 正常确认
        action = CardCustomAuto()
        action._cur_card = "仕切り直し+"
        ctx_ok = NS(
            run_recognition=lambda *_a, **_k: NS(
                hit=True,
                filtered_results=[NS(text="仕切り直し+をカスタマイズしました", box=[120, 990, 440, 34])],
            )
        )
        ctx_never = NS(run_recognition=lambda *_a, **_k: self.fail("白条门禁未过时不应触发 OCR"))

        dark_540 = np.full((960, 540, 3), 30, dtype=np.uint8)
        self.assertFalse(action._confirm_completed(ctx_never, dark_540))
        self.assertFalse(action._confirm_completed(ctx_never, np.full((720, 1280, 3), 250, dtype=np.uint8)))

        white_band_720 = _textured_bg(40)
        white_band_720[975:1050, 30:690] = (245, 245, 245)
        self.assertTrue(action._confirm_completed(ctx_ok, cv2.resize(white_band_720, (540, 960))))
        self.assertTrue(action._confirm_completed(ctx_ok, cv2.resize(white_band_720, (1080, 1920))))

    def test_shelf_require_lower_for_drinks_and_balance_strip_covers_both_points_rois(self):
        # 1) 上排白遮罩但下排暗态：require_lower=True 必须判 False
        upper_only = _textured_bg(60)
        upper_only[615:675, 60:660] = 240
        self.assertFalse(ConsultAuto._shop_shelf_rendered(upper_only, interval=False, require_lower=True))
        self.assertFalse(ConsultAuto._shop_shelf_rendered(upper_only, interval=True, require_lower=True))
        self.assertTrue(ConsultAuto._shop_shelf_rendered(upper_only, interval=False, require_lower=False))

        lower_consult = _textured_bg(60)
        lower_consult[765:835, 60:660] = 225
        self.assertTrue(ConsultAuto._shop_shelf_rendered(lower_consult, interval=False, require_lower=True))

        # 2) SHOP_BALANCE_STRIP 覆盖中场 y=80..140 与相谈 y=100..154 全区
        self.assertEqual(ConsultAuto.SHOP_BALANCE_STRIP, (80, 154, 320, 450))
        base = _textured_bg(80)
        # 中场顶部 y=82..90 变动（旧 y=92..137 会漏检）
        top_move = base.copy()
        top_move[82:90, 340:440] = 240
        self.assertFalse(ConsultAuto._shop_balance_stable(base, top_move, interval=True))
        self.assertFalse(ConsultAuto._shop_balance_stable(base, top_move))
        # 相谈底部 y=140..152 变动（旧 y=92..137 会漏检）
        bot_move = base.copy()
        bot_move[140:152, 340:440] = 240
        self.assertFalse(ConsultAuto._shop_balance_stable(base, bot_move, interval=False))
        self.assertFalse(ConsultAuto._shop_balance_stable(base, bot_move))

    def test_post_exchange_immediate_tap1_and_clean_points_insufficient_log(self):
        # 1) 奖励浮层稳态达成后立即首击（不加额外盲等），首击关窗且无多余重试，总耗时 < 1.5s
        overlay = _textured_bg(80)
        shop = _textured_bg(160)
        action = ConsultAuto()
        taps = []
        debugs = []

        def fake_click(_c, pos, delay=None):
            taps.append((pos, round(clock[0] - 100.0, 2)))
            COMMON.time.sleep(delay or 0.0)

        action._click = fake_click
        action._shop_main_visible = lambda _c, img: img is shop
        frames = iter([overlay, overlay, shop, shop])
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: next(frames, shop)))),
            )
        )
        with _virtual_clock(100.0) as clock, patch.object(SHOP.logger, "debug", side_effect=debugs.append):
            self.assertTrue(action._wait_after_custom_end_exchange(ctx))
            elapsed = clock[0] - 100.0
        self.assertEqual(len(taps), 1)
        # 0.50(min_wait) + 0.25(poll) = 0.75s 立即首击（零额外预等）
        self.assertAlmostEqual(taps[0][1], 0.75, places=2)
        self.assertLess(elapsed, 1.5)
        self.assertFalse(any("安全区补点继续" in m for m in debugs), debugs)

        # 2) Run #3 Log Nit：清理「P 点=20，不足50 P，停止」→「P点不足（当前 20，低于 50），停止」
        infos = []
        act_pts = ConsultAuto()
        act_pts._buy_custom_end_drinks_enabled = lambda _c: True
        act_pts._drink_fallback_buy_enabled = lambda _c: False
        act_pts._drink_reserve_points = lambda _c: 0
        act_pts._v2_drinks_view = lambda _c: ("集中", None)
        act_pts._wait_shop_points = lambda *_a, **_k: 20
        ctx_pts = NS(tasker=NS(stopping=False))
        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星水"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                patch.object(DrinkAuto, "_bar_full", return_value=False), \
                patch.object(SHOP.logger, "info", side_effect=infos.append):
            act_pts.buy_custom_end_drinks(ctx_pts)
        self.assertTrue(any("P点不足（当前 20，低于 50），停止" in m for m in infos), infos)
        self.assertFalse(any("P 点=" in m for m in infos), infos)


class W2SchedShopHygieneTest(unittest.TestCase):
    def test_owned_files_line_width_and_no_drive_letters(self):
        drive_re = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
        for path in (
            ROOT / "extensions/hif/agent/hif/action/drinks.py",
            ROOT / "extensions/hif/agent/hif/action/schedule.py",
            ROOT / "extensions/hif/agent/hif/action/entry_recovery.py",
            ROOT / "extensions/hif/agent/hif/action/shop.py",
            pathlib.Path(__file__).resolve(),
        ):
            for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                self.assertLessEqual(len(line), 144, f"{path.name}:{idx} 超过 144 字符")
                self.assertIsNone(drive_re.search(line), f"{path.name}:{idx} 不得含盘符字面量")


if __name__ == "__main__":
    unittest.main()
