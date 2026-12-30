"""HIF 自选饮料页满栏与压暗橙按钮活锁修复单测（借鉴上游 3342aca + 独立亮橙 R>=235 门禁）。"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = ROOT / "tests"
for entry in (str(ROOT), str(TESTS_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from extensions.hif import drink_vision
from test_hif_behavior import COMMON, MODULES, PRODUCE, hif_patch

DRINKS = MODULES["drinks"]
DrinkAuto = DRINKS.ProduceHIF__ProduceHIFDrinkAuto


def _frame_with_button(rgb: tuple[int, int, int], *, size: tuple[int, int] = (720, 1280), roi=None) -> np.ndarray:
    w, h = size
    frame = np.full((h, w, 3), (245, 245, 245), dtype=np.uint8)
    x, y, rw, rh = roi or DrinkAuto.RECEIVE_BUTTON_COLOR_ROI
    sx = w / 720.0
    sy = h / 1280.0
    x0, y0 = int(round(x * sx)), int(round(y * sy))
    x1, y1 = int(round((x + rw) * sx)), int(round((y + rh) * sy))
    r, g, b = rgb
    frame[y0:y1, x0:x1] = (b, g, r)
    return frame


def _paint_bar_slots(frame: np.ndarray, slot_rgb_list: list[tuple[int, int, int] | None]) -> np.ndarray:
    out = frame.copy()
    cy = DrinkAuto.BAR_SLOT_Y
    for cx, rgb in zip(DrinkAuto.BAR_SLOT_X, slot_rgb_list):
        if rgb is None:
            out[cy - 18 : cy + 19, cx - 18 : cx + 19] = (145, 145, 145)
        else:
            r, g, b = rgb
            # 模拟实瓶明暗条纹（上下平移亮度，保持每像素 max-min 饱和差严格不变）。
            bright = (min(255, b + 30), min(255, g + 30), min(255, r + 30))
            dark = (max(0, b - 30), max(0, g - 30), max(0, r - 30))
            patch = out[cy - 18 : cy + 19, cx - 18 : cx + 19]
            patch[:] = bright
            patch[::4, :] = dark
            patch[:, ::4] = dark
    return out


class _FakeLogger:
    def __init__(self):
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def debug(self, *_args, **_kwargs):
        pass

    def info(self, msg, *_args, **_kwargs):
        self.infos.append(str(msg))

    def warning(self, msg, *_args, **_kwargs):
        self.warnings.append(str(msg))

    def error(self, msg, *_args, **_kwargs):
        self.errors.append(str(msg))


class TestSlotSaturationAndCapBannerRecheck(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def test_slot_has_drink_aligns_saturation_threshold_to_60(self):
        frame = np.full((1280, 720, 3), 140, dtype=np.uint8)
        # 饱和差 = 65（原 80 会漏判，现对齐 60 必须识别为有饮料）
        muted_bottle = (165, 130, 100)  # RGB -> max-min = 65
        # 饱和差 = 60（严格 > 60，边界不算有饮料）
        boundary_gray = (160, 130, 100)  # RGB -> max-min = 60
        frame_muted = _paint_bar_slots(frame, [muted_bottle, muted_bottle, muted_bottle, muted_bottle])
        self.assertTrue(DrinkAuto._slot_has_drink(frame_muted, DrinkAuto.BAR_SLOT_X[0], DrinkAuto.BAR_SLOT_Y))
        self.assertEqual(DrinkAuto._bar_filled_count(frame_muted), 4)
        self.assertTrue(DrinkAuto._bar_full(frame_muted))

        frame_boundary = _paint_bar_slots(frame, [boundary_gray, None, None, None])
        self.assertFalse(DrinkAuto._slot_has_drink(frame_boundary, DrinkAuto.BAR_SLOT_X[0], DrinkAuto.BAR_SLOT_Y))
        self.assertEqual(DrinkAuto._bar_filled_count(frame_boundary), 0)

    def test_empty_translucent_slot_over_bright_blurred_background_not_counted_as_drink(self):
        # 复现实机 4→3 舍弃卡死：第 4 格空杯叠在虚化亮黄绿队服上，饱和度 >60 占 100%，但无实瓶锐利明暗轮廓。
        frame = np.full((1280, 720, 3), 140, dtype=np.uint8)
        frame = _paint_bar_slots(frame, [(185, 120, 90), (185, 120, 90), (185, 120, 90), None])
        cx, cy = DrinkAuto.BAR_SLOT_X[3], DrinkAuto.BAR_SLOT_Y
        patch = np.zeros((64, 64, 3), dtype=np.uint8)
        # 构造带平滑斜向渐变的亮黄绿背景（BGR: B=95..115, G=195..215, R=185..205 -> sat≈100，g1≈2）
        yy, xx = np.mgrid[:64, :64]
        ramp = ((xx + yy) / 126.0 * 20.0).astype(np.uint8)
        patch[:, :, 0] = 95 + ramp
        patch[:, :, 1] = 195 + ramp
        patch[:, :, 2] = 185 + ramp
        # 叠一层淡半透明空杯微弱轮廓（亮度微升 +10）
        cv2.rectangle(patch, (22, 18), (42, 46), (110, 208, 198), 2)
        frame[cy - 32 : cy + 32, cx - 32 : cx + 32] = patch

        self.assertFalse(DrinkAuto._slot_has_drink(frame, cx, cy))
        self.assertEqual(DrinkAuto._bar_filled_count(frame), 3)
        self.assertFalse(DrinkAuto._bar_full(frame))

    def test_bar_slot_centers_and_sharp_dark_empty_slot_rejection(self):
        self.assertEqual(drink_vision.BAR_SLOT_CENTERS, ((62, 1213), (146, 1213), (232, 1213), (317, 1213)))

        # 复现 #460/#463 暗蓝卫衣空杯（gm≈15.2, p90≈57.8）与锐利条纹空杯（gm≈13.3, p90≈24.7）-> 拒判空槽
        dark_hoodie_empty = np.full((64, 64, 3), (125, 45, 25), dtype=np.uint8)
        dark_hoodie_empty[:, :24] = (105, 38, 22)
        cv2.rectangle(dark_hoodie_empty, (21, 14), (43, 50), (195, 195, 195), 1)
        self.assertFalse(drink_vision._slot_crop_has_drink(dark_hoodie_empty))

        sharp_stripe_empty = np.full((64, 64, 3), (135, 195, 185), dtype=np.uint8)
        sharp_stripe_empty[:, 24:44] = (145, 165, 85)
        cv2.rectangle(sharp_stripe_empty, (21, 14), (43, 50), (215, 230, 225), 2)
        self.assertFalse(drink_vision._slot_crop_has_drink(sharp_stripe_empty))

        # 1080p 缩放帧经 drink_vision.slot_has_drink 归一化后正常识别实瓶与空槽
        frame = np.full((1280, 720, 3), 132, dtype=np.uint8)
        cx, cy = drink_vision.BAR_SLOT_CENTERS[0]
        templates = drink_vision.load_drink_templates()
        icon_root = drink_vision._default_image_root()
        raw = cv2.imread(str(icon_root / "22.webp"))
        self.assertIsNotNone(raw)
        c64 = cv2.resize(cv2.resize(raw, (96, 96))[12:84, 12:84], (64, 64))
        dim55 = np.clip(c64.astype(np.float32) * 0.55, 0, 255).astype(np.uint8)
        frame[cy - 32 : cy + 32, cx - 32 : cx + 32] = dim55
        self.assertTrue(drink_vision.slot_has_drink(frame, cx, cy, templates=templates))
        self.assertTrue(drink_vision.slot_has_drink(cv2.resize(frame, (1080, 1920)), cx, cy, templates=templates))
        self.assertFalse(drink_vision.slot_has_drink(frame, *drink_vision.BAR_SLOT_CENTERS[3], templates=templates))

    def test_receive_cap_banner_roi_covers_1020_to_1190_and_rechecks_after_bottle_select(self):
        self.assertEqual(DrinkAuto.RECEIVE_CAP_BANNER_ROI, [200, 1020, 320, 170])
        self.assertEqual(DrinkAuto.RECEIVE_CAP_BANNER_ROI[1], 1020)
        self.assertEqual(DrinkAuto.RECEIVE_CAP_BANNER_ROI[1] + DrinkAuto.RECEIVE_CAP_BANNER_ROI[3], 1190)

        # 场景 1：进页时栏位暂显 3 瓶且未出上限横幅；选瓶后复查命中「Pドリンク所持上限」-> 转满栏拒领（无面板目标）
        seen_rois = []
        cap_on = [False]
        clicks = []
        declined = []

        def run_reco(_node, _img, pipeline_override=None):
            if not pipeline_override:
                return NS(hit=False, filtered_results=[])
            param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if param.get("expected") == DrinkAuto.RECEIVE_CAP_BANNER_EXPECTED:
                seen_rois.append(list(param["roi"]))
                return NS(hit=cap_on[0], filtered_results=[])
            return NS(hit=False, filtered_results=[])

        ctx = NS(
            run_recognition=run_reco,
            get_node_data=lambda _n: None,
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
        )
        action = DrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 3)

        read_count = [0]

        def read_name(*_a):
            read_count[0] += 1
            if read_count[0] == 3:
                cap_on[0] = True
            return ["初星水", "烏龍茶", "初星ホエイプロテイン"][min(read_count[0] - 1, 2)]

        action._read_supply_drink_ocr = read_name
        action._wait_for_receive_button = lambda *_: self.fail("选瓶后复查已命中所持上限，不得等待或点击受け取る")
        action._try_decline = lambda _c: declined.append(True) or True
        with hif_patch("_hif_drink_priority_names", side_effect=[[], []]), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        self.assertEqual(declined, [True])
        self.assertTrue(all(roi == [200, 1020, 320, 170] for roi in seen_rois))
        self.assertGreaterEqual(len(seen_rois), 2)
        self.assertNotIn(DrinkAuto.RECEIVE_POS, clicks)

        # 场景 2：选瓶后复查命中所持上限且有面板目标 -> 转入 _make_inventory_room 后复选并点亮橙领取
        cap_on2 = [False]
        made_room = []
        clicks2 = []
        bright_frame = _frame_with_button((250, 140, 45))

        def run_reco2(_node, _img, pipeline_override=None):
            if not pipeline_override:
                return NS(hit=False, filtered_results=[])
            param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if param.get("expected") == DrinkAuto.RECEIVE_CAP_BANNER_EXPECTED:
                return NS(hit=cap_on2[0], filtered_results=[])
            return NS(hit=False, filtered_results=[])

        ctx2 = NS(
            run_recognition=run_reco2,
            get_node_data=lambda _n: None,
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: bright_frame)),
                    post_click=lambda x, y: clicks2.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
        )
        action2 = DrinkAuto()
        action2._is_receive_drink_screen = lambda *_: True
        action2._wait_for_bar_stable = lambda _c, img: (img, 3)
        seq2 = iter(["初星水", "初星黒酢", "烏龍茶", "初星黒酢", "初星黒酢"])

        def read_name2(*_a):
            val = next(seq2)
            if val == "初星黒酢":
                cap_on2[0] = True
            return val

        action2._read_supply_drink_ocr = read_name2
        action2._make_inventory_room = lambda _c, incoming, *_a: made_room.append(incoming) or True
        action2._ocr_receive_button = lambda *_: [300, 1080, 120, 36]
        with hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢"], []]), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action2.run(ctx2, None))

        self.assertEqual(made_room, ["初星黒酢"])
        self.assertEqual(clicks2[-1], (360, 1098))


class TestReceiveButtonBrightnessGate(unittest.TestCase):
    def setUp(self):
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        PRODUCE._hif_recovery.reset(None)

    def test_unified_orange_gate_rejects_dimmed_and_eliminates_r221_dead_zone(self):
        box = [300, 1078, 120, 34]
        # 统一委托 ui_vision.classify_orange_button_state：压暗橙 R∈[155,219]（含 b<35）判 dimmed，
        # R>=220（消除 R∈[221,234] 死区）判 ready。
        for dimmed_rgb in ((195, 105, 65), (205, 110, 70), (219, 120, 75), (191, 90, 15), (160, 65, 35)):
            with self.subTest(dimmed_rgb=dimmed_rgb):
                frame = _frame_with_button(dimmed_rgb)
                self.assertFalse(drink_vision.is_drink_use_button_active(frame, box))
                self.assertEqual(DrinkAuto._classify_receive_button_color(frame, box), "dimmed")
                self.assertFalse(DrinkAuto._is_receive_button_ready(frame, box))

        # 全屏橙色 NOW LOADING 过渡帧必须被 drink_vision 与 DrinkAuto 同步拒判
        loading_orange = np.full((1280, 720, 3), (45, 140, 250), dtype=np.uint8)
        self.assertFalse(drink_vision.is_drink_use_button_active(loading_orange, box))
        self.assertEqual(DrinkAuto._classify_receive_button_color(loading_orange, box), "inactive")
        self.assertFalse(DrinkAuto._is_receive_button_ready(loading_orange, box))

        # 纯灰显禁用态 -> gray 且不可用
        gray_frame = _frame_with_button((155, 155, 155))
        self.assertEqual(DrinkAuto._classify_receive_button_color(gray_frame, box), "gray")
        self.assertFalse(DrinkAuto._is_receive_button_ready(gray_frame, box))

        # 亮橙可用态（统一 R>=220，含 R∈[221,234] 及 720p/1080p 归一化）-> ready 且可用
        with patch.object(COMMON, "cv2", cv2):
            for bright_rgb in ((220, 120, 75), (228, 125, 50), (235, 120, 40), (250, 145, 45), (255, 130, 0)):
                with self.subTest(bright_rgb=bright_rgb):
                    frame_720 = _frame_with_button(bright_rgb)
                    self.assertTrue(drink_vision.is_drink_use_button_active(frame_720, box))
                    self.assertEqual(DrinkAuto._classify_receive_button_color(frame_720, box), "ready")
                    self.assertTrue(DrinkAuto._is_receive_button_ready(frame_720, box))
                    frame_1080 = _frame_with_button(bright_rgb, size=(1080, 1920))
                    self.assertEqual(DrinkAuto._classify_receive_button_color(frame_1080, box), "ready")
                    self.assertTrue(DrinkAuto._is_receive_button_ready(frame_1080, box))

        # 非法横屏数组不放行；非数组测试桩兼容回退 unknown
        landscape = np.full((720, 1280, 3), (40, 140, 250), dtype=np.uint8)
        self.assertEqual(DrinkAuto._classify_receive_button_color(landscape, box), "inactive")
        self.assertFalse(DrinkAuto._is_receive_button_ready(landscape, box))
        self.assertEqual(DrinkAuto._classify_receive_button_color(object(), box), "unknown")
        self.assertTrue(DrinkAuto._is_receive_button_ready(object(), box))

    def test_wait_for_receive_button_blocks_dimmed_orange_and_accepts_recovery_to_bright(self):
        dimmed = _frame_with_button((210, 115, 70))
        bright = _frame_with_button((250, 140, 45))

        # 1) 全程压暗橙 -> 即使 OCR 持续命中「受け取る」，也超时返回 None
        action1 = DrinkAuto()
        clock1 = [0.0]
        ctx1 = NS(tasker=NS(stopping=False))
        action1._ocr_receive_button = lambda *_: [300, 1080, 120, 34]
        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=dimmed), \
                patch.object(COMMON, "wait_running", side_effect=lambda _c, s: clock1.__setitem__(0, clock1[0] + s) or True), \
                patch.object(COMMON._hif_recovery, "now", side_effect=lambda: clock1[0]):
            self.assertIsNone(action1._wait_for_receive_button(ctx1))
        self.assertGreaterEqual(clock1[0], DrinkAuto.RECEIVE_BUTTON_TIMEOUT)

        # 2) 前 3 帧压暗橙、随后转亮橙 2 帧 -> 压暗帧不累计稳定次数，亮橙连稳 2 帧后返回坐标
        action2 = DrinkAuto()
        clock2 = [0.0]
        frames = iter([dimmed, dimmed, dimmed, bright, bright])
        ctx2 = NS(tasker=NS(stopping=False))
        action2._ocr_receive_button = lambda *_: [300, 1080, 120, 34]
        with patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=lambda _c: next(frames)), \
                patch.object(COMMON, "wait_running", side_effect=lambda _c, s: clock2.__setitem__(0, clock2[0] + s) or True), \
                patch.object(COMMON._hif_recovery, "now", side_effect=lambda: clock2[0]):
            self.assertEqual(action2._wait_for_receive_button(ctx2), [300, 1080, 120, 34])

        # 3) 压暗橙等待期间出现所持上限横幅 -> 提前结束等待返回 None，不等满 5 秒
        action3 = DrinkAuto()
        clock3 = [0.0]
        ctx3 = NS(
            tasker=NS(stopping=False),
            run_recognition=lambda _n, _i, pipeline_override=None: NS(
                hit=pipeline_override["ProduceHIF__ProduceRecognitionScore"].get("expected")
                == DrinkAuto.RECEIVE_CAP_BANNER_EXPECTED,
                filtered_results=[],
            ),
        )
        action3._ocr_receive_button = lambda *_: [300, 1080, 120, 34]
        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=dimmed), \
                patch.object(COMMON, "wait_running", side_effect=lambda _c, s: clock3.__setitem__(0, clock3[0] + s) or True), \
                patch.object(COMMON._hif_recovery, "now", side_effect=lambda: clock3[0]):
            self.assertIsNone(action3._wait_for_receive_button(ctx3))
        self.assertEqual(clock3[0], 0.0)


class TestReceiveTimeoutNoBlindClickRecovery(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def _make_ctx(self, frame_provider, clicks, *, decline_visible: bool = False, cap_visible: bool = False):
        def run_reco(_node, _img, pipeline_override=None):
            if not pipeline_override:
                return NS(hit=False, filtered_results=[])
            param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            exp = param.get("expected")
            if exp == DrinkAuto.RECEIVE_CAP_BANNER_EXPECTED:
                return NS(hit=cap_visible, filtered_results=[])
            if exp == "受け取らない":
                return NS(
                    hit=decline_visible,
                    filtered_results=[NS(text="受け取らない", box=[285, 993, 147, 25])] if decline_visible else [],
                )
            if exp == DrinkAuto.BUTTON_EXPECTED:
                return NS(hit=True, filtered_results=[NS(text="受け取る", box=[300, 1080, 120, 34])])
            return NS(hit=False, filtered_results=[])

        return NS(
            run_recognition=run_reco,
            get_node_data=lambda _n: None,
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=frame_provider)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
        )

    def test_timeout_dimmed_with_decline_visible_and_no_target_declines_without_blind_receive(self):
        dimmed = _frame_with_button((205, 110, 70))
        clicks = []
        declined = []
        fake_log = _FakeLogger()
        ctx = self._make_ctx(lambda: dimmed, clicks, decline_visible=True)

        action = DrinkAuto()
        action.RECEIVE_BUTTON_TIMEOUT = 0.4
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 3)
        names = iter(["初星水", "烏龍茶", "初星ホエイプロテイン", "初星ホエイプロテイン"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._try_decline = lambda _c: declined.append(True) or True

        with hif_patch("_hif_drink_priority_names", side_effect=[[], []]), \
                hif_patch("logger", fake_log), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        self.assertEqual(declined, [True])
        self.assertNotIn(DrinkAuto.RECEIVE_POS, clicks)
        self.assertTrue(any("暗橙不可用" in msg and "改为拒领" in msg for msg in fake_log.infos), fake_log.infos)
        self.assertFalse(any("dimmed" in msg for msg in fake_log.infos + fake_log.warnings))

    def test_timeout_dimmed_with_panel_target_enters_make_inventory_room_then_receives(self):
        dimmed = _frame_with_button((205, 110, 70))
        bright = _frame_with_button((250, 140, 45))
        state = {"frame": dimmed}
        clicks = []
        made_room = []
        ctx = self._make_ctx(lambda: state["frame"], clicks, decline_visible=True)

        action = DrinkAuto()
        action.RECEIVE_BUTTON_TIMEOUT = 0.4
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 3)
        names = iter(["初星水", "初星黒酢", "烏龍茶", "初星黒酢", "初星黒酢"])
        action._read_supply_drink_ocr = lambda *_: next(names)

        def fake_make_room(_c, incoming, *_a):
            made_room.append(incoming)
            state["frame"] = bright
            return True

        action._make_inventory_room = fake_make_room
        action._try_decline = lambda *_: self.fail("腾空位成功且亮橙可用时不应拒领")

        with hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢"], []]), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        self.assertEqual(made_room, ["初星黒酢"])
        self.assertNotIn(DrinkAuto.RECEIVE_POS, clicks)
        self.assertEqual(clicks[-1], (360, 1097))

    def test_timeout_dimmed_with_panel_target_declines_when_make_inventory_room_refuses(self):
        dimmed = _frame_with_button((205, 110, 70))
        clicks = []
        declined = []
        ctx = self._make_ctx(lambda: dimmed, clicks, decline_visible=True)

        action = DrinkAuto()
        action.RECEIVE_BUTTON_TIMEOUT = 0.4
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 3)
        names = iter(["初星水", "初星黒酢", "烏龍茶", "初星黒酢"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._make_inventory_room = lambda *_: False
        action._try_decline = lambda _c: declined.append(True) or True

        with hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢"], []]), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        self.assertEqual(declined, [True])
        self.assertNotIn(DrinkAuto.RECEIVE_POS, clicks)

    def test_timeout_after_already_made_room_does_not_discard_twice_and_declines(self):
        dimmed = _frame_with_button((165, 165, 165))
        clicks = []
        declined = []
        room_calls = []
        ctx = self._make_ctx(lambda: dimmed, clicks, decline_visible=True)

        action = DrinkAuto()
        action.RECEIVE_BUTTON_TIMEOUT = 0.4
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 4)
        names = iter(["初星水", "初星黒酢", "烏龍茶", "初星黒酢", "初星黒酢"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._make_inventory_room = lambda *_: room_calls.append(1) or True
        action._try_decline = lambda _c: declined.append(True) or True

        with hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢"], []]), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        self.assertEqual(len(room_calls), 1)
        self.assertEqual(declined, [True])
        self.assertNotIn(DrinkAuto.RECEIVE_POS, clicks)

    def test_timeout_unknown_state_never_blind_clicks_receive_pos_and_stops(self):
        inactive = _frame_with_button((245, 245, 245))
        clicks = []
        fake_log = _FakeLogger()
        ctx = self._make_ctx(lambda: inactive, clicks, decline_visible=False, cap_visible=False)

        action = DrinkAuto()
        action.RECEIVE_BUTTON_TIMEOUT = 0.4
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 2)
        names = iter(["初星水", "烏龍茶", "初星ホエイプロテイン", "初星ホエイプロテイン"])
        action._read_supply_drink_ocr = lambda *_: next(names)

        with hif_patch("_hif_drink_priority_names", side_effect=[[], []]), \
                hif_patch("_hif_timeout", return_value=False) as timeout_mock, \
                hif_patch("logger", fake_log), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(action.run(ctx, None))

        self.assertNotIn(DrinkAuto.RECEIVE_POS, clicks)
        timeout_mock.assert_called_once()
        self.assertIn("不盲点领取", timeout_mock.call_args.args[3])
        self.assertTrue(any("不盲点领取" in msg for msg in fake_log.errors), fake_log.errors)

    def test_timeout_recheck_recovers_when_button_becomes_bright_orange(self):
        bright = _frame_with_button((248, 138, 42))
        clicks = []
        ctx = self._make_ctx(lambda: bright, clicks, decline_visible=False)

        action = DrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 2)
        names = iter(["初星水", "烏龍茶", "初星ホエイプロテイン", "初星ホエイプロテイン"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._wait_for_receive_button = lambda _c: None

        with hif_patch("_hif_drink_priority_names", side_effect=[[], []]), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        self.assertNotIn(DrinkAuto.RECEIVE_POS, clicks)
        self.assertEqual(clicks[-1], (360, 1097))

    def test_timeout_dimmed_detected_by_default_roi_even_when_button_ocr_misses(self):
        dimmed = _frame_with_button((200, 108, 68))
        clicks = []
        declined = []

        def run_reco(_node, _img, pipeline_override=None):
            if not pipeline_override:
                return NS(hit=False, filtered_results=[])
            exp = pipeline_override["ProduceHIF__ProduceRecognitionScore"].get("expected")
            if exp == "受け取らない":
                return NS(hit=True, filtered_results=[NS(text="受け取らない", box=[285, 993, 147, 25])])
            return NS(hit=False, filtered_results=[])

        ctx = NS(
            run_recognition=run_reco,
            get_node_data=lambda _n: None,
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: dimmed)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
        )
        action = DrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 3)
        names = iter(["初星水", "烏龍茶", "初星ホエイプロテイン", "初星ホエイプロテイン"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._wait_for_receive_button = lambda _c: None
        action._try_decline = lambda _c: declined.append(True) or True

        with hif_patch("_hif_drink_priority_names", side_effect=[[], []]), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        self.assertEqual(declined, [True])
        self.assertNotIn(DrinkAuto.RECEIVE_POS, clicks)


class TestFullBarFixHygiene(unittest.TestCase):
    def test_line_width_and_no_drive_letters(self):
        drive_re = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
        for path in (
            ROOT / "extensions" / "hif" / "agent" / "hif" / "action" / "drinks.py",
            Path(__file__).resolve(),
        ):
            for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                self.assertLessEqual(len(line), 144, f"{path.name}:{idx} 超过 144 字符")
                self.assertIsNone(drive_re.search(line), f"{path.name}:{idx} 不得含盘符字面量")


if __name__ == "__main__":
    unittest.main()
