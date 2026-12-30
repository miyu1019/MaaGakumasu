"""Wave 1 识别器与流水线 P0/P1/P2 像素加固、DateRecover 预筛、on_error 限时与竖屏演出迟滞专项单测。"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from extensions.hif import show_screen  # noqa: E402
from test_hif_behavior import STUB_MODULES  # noqa: E402


def _load_reco_module():
    package = "hif_reco_p0_hardening_real_np"
    action = types.ModuleType(f"{package}.action.produce")
    action.ProduceHIF__ProduceCardsAuto = NS(
        TURN_COUNT_ROI=[34, 68, 56, 44],
        TURN_COUNT_WIDE_ROI=[14, 64, 88, 64],
        TURN_COUNT_EXPECTED=r"\d{1,2}",
    )
    for name in (
        "ProduceHIF__ProduceHIFConsultAuto",
        "ProduceHIF__ProduceHIFLessonAuto",
        "ProduceHIF__ProduceHIFOptionAuto",
        "ProduceHIF__ProduceHIFRestAuto",
        "ProduceHIF__ProduceHIFTrainAuto",
    ):
        setattr(action, name, MagicMock(name=name))
    action.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_active = MagicMock(return_value=False)
    recognition = type(
        "CustomRecognition",
        (),
        {
            "AnalyzeArg": object,
            "AnalyzeResult": staticmethod(lambda box=None, detail=None: NS(box=box, detail=detail)),
        },
    )
    server = type("AgentServer", (), {"custom_recognition": staticmethod(lambda _name: lambda cls: cls)})
    recovery_state = NS(date_requested=False, bind=lambda _argv: NS(deadline=None, now=lambda: 0.0))
    stubs = {
        "utils": STUB_MODULES["utils"],
        "maa": types.ModuleType("maa"),
        "maa.define": NS(RectType=list),
        "maa.context": NS(Context=object),
        "maa.agent": types.ModuleType("maa.agent"),
        "maa.agent.agent_server": NS(AgentServer=server),
        "maa.custom_recognition": NS(CustomRecognition=recognition),
        "extensions.hif.recovery": NS(state=recovery_state),
        package: types.ModuleType(package),
        f"{package}.action": types.ModuleType(f"{package}.action"),
        f"{package}.action.produce": action,
        f"{package}.reco": types.ModuleType(f"{package}.reco"),
    }
    reco_path = ROOT / "extensions/hif/agent/hif/reco/produce.py"
    spec = importlib.util.spec_from_file_location(f"{package}.reco.produce", reco_path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


RECO = _load_reco_module()


def _textured(seed: int = 101, low: int = 25, high: int = 75) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(low, high, size=(1280, 720, 3), dtype=np.uint8)


def _load_template(rel_path: str) -> np.ndarray:
    raw = cv2.imdecode(np.frombuffer((CONTENT_ROOT / "resource/base/image" / rel_path).read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
    assert raw is not None, rel_path
    return raw[:, :, :3]


def _paste_choose(tpl_name: str, scale: float = 1.0, seed: int = 99) -> np.ndarray:
    frame = _textured(seed=seed, low=20, high=85)
    bgr = _load_template(f"produce/{tpl_name}")
    h, w = bgr.shape[:2]
    gm = (bgr[:, :, 0] == 0) & (bgr[:, :, 1] == 255) & (bgr[:, :, 2] == 0)
    scaled = np.clip(bgr.astype(np.float32) * scale, 0, 255).astype(np.uint8)
    frame[660:660 + h, 53:53 + w] = np.where(gm[:, :, None], frame[660:660 + h, 53:53 + w], scaled)
    return frame


def _unrotated_show_frame(height: int = 1280, width: int = 720, *, band_val: int = 160, lit_fraction: float = 1.0) -> np.ndarray:
    base = np.zeros((1280, 720, 3), dtype=np.uint8)
    if lit_fraction >= 1.0:
        base[487:793] = band_val
    else:
        # 保留满宽 487..793 边界与水平交替暗段，模拟暗色舞台演出帧（含 46% 暗段）
        stride = 10
        lit_rows = max(1, int(round(stride * lit_fraction)))
        for y in range(487, 793, stride):
            base[y:min(793, y + lit_rows)] = band_val
    base[300:330, 20:170] = 230
    base[945:975, 30:135] = 230
    if (height, width) == (1280, 720):
        return base
    return cv2.resize(base, (width, height), interpolation=cv2.INTER_LINEAR)


class MidOverlayHardeningTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def test_nb_p0_3_blue_hoodie_dialogue_passes_while_blue_loading_stays_suppressed(self):
        cls = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto

        # 1) 实机复现：蓝卫衣背景透出半透明对白框（z1_blue≈0.86~0.95 且含清晰文字边缘）必须放行 check_bottom=True
        for bg_bgr, label in (((228, 196, 188), "blue_hoodie_86pct"), ((240, 175, 165), "deep_blue_95pct")):
            with self.subTest(case=label):
                frame = _textured(seed=11, low=40, high=80)
                frame[930:1135, 55:520] = bg_bgr
                # 模拟 3 行清晰深色日文对白笔划
                for row_y in (960, 1005, 1050):
                    for x in range(72, 460, 10):
                        frame[row_y:row_y + 22, x:x + 4] = (52, 58, 70)
                _top, bottom = cls._prefilter_regions(frame)
                self.assertTrue(bottom, f"{label} 不得因蓝底阈值误拒对白")

        # 2) 光滑蓝载入屏与含微弱边线的纯蓝载入屏（z1_blue>=0.88 且 z1_mean<0.015）仍被抑制
        smooth_blue = np.full((1280, 720, 3), (242, 108, 100), dtype=np.uint8)
        smooth_blue[1000:1150, 560:670] = (230, 220, 225)
        self.assertEqual(cls._prefilter_regions(smooth_blue), (False, False))

        bordered_blue = np.full((1280, 720, 3), (242, 108, 100), dtype=np.uint8)
        # 仅极稀疏装饰框线（5行×6边，z1_mean < 0.015）
        for y in (945, 948, 1110, 1113, 1116):
            for x in range(80, 200, 24):
                bordered_blue[y:y + 2, x:x + 4] = (250, 245, 245)
        self.assertEqual(cls._prefilter_regions(bordered_blue), (False, False))

    def test_nb_p1_8_dimmed_top_star_and_dimmed_or_pastel_bottom_tap_pass(self):
        cls = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto

        # 1) 0.68x 压暗スター性獲得（亮字 ~168 < 旧 180）放行 check_top=True
        star = _textured(seed=21, low=20, high=50)
        star[365:445, 160:560] = (28, 30, 38)
        for x in range(180, 540, 12):
            star[382:426, x:x + 4] = (165, 165, 168)
        self.assertEqual(cls._prefilter_regions(star), (True, False))

        # 2) 0.65x 呼吸压暗タップして次へ（亮字 ~155 < 旧 180）放行 check_bottom=True
        dim_tap = _textured(seed=22, low=25, high=55)
        dim_tap[1156:1208, 220:500] = (24, 26, 32)
        for x in range(240, 480, 10):
            dim_tap[1168:1196, x:x + 4] = (155, 155, 158)
        self.assertEqual(cls._prefilter_regions(dim_tap), (False, True))

        # 3) 亮粉/浅灰底（无 <=150 暗底）但强文字边缘的タップして次へ 放行 check_bottom=True
        pastel_tap = _textured(seed=23, low=195, high=215)
        for x in range(230, 490, 10):
            pastel_tap[1166:1196, x:x + 4] = (115, 118, 122)
        self.assertEqual(cls._prefilter_regions(pastel_tap), (False, True))


class ButtonAutoHardeningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif = json.loads((CONTENT_ROOT / "resource/base/pipeline/HIF.json").read_text(encoding="utf-8"))
        cls.btn_param = cls.hif["ProduceHIF__ProduceHIFButton"]["recognition"]["param"]["custom_recognition_param"]

    def test_nb_p0_4_threshold_082_disabled_orange_reject_dimmed_white_and_col0(self):
        cls = RECO.ProduceHIF__ProduceHIFButtonAuto
        expected_thresholds = (0.82, 0.82, 0.82, 0.82, 0.82, 0.82, 0.82, 0.9, 0.82, 0.82)
        self.assertEqual(tuple(self.btn_param["threshold"]), expected_thresholds)
        self.assertEqual(cls.DEFAULT_THRESHOLDS, expected_thresholds)

        # 1) 实机禁用暗橙按钮 BGR=(75,113,185) / (76,115,186) 严格拒判 has_orange=False
        for bgr in ((75, 113, 185), (76, 115, 186), (77, 116, 186)):
            frame = _textured(seed=31, low=20, high=65)
            frame[1110:1185, 250:470] = bgr
            has_o, has_w = cls._button_color_gates(frame)
            self.assertFalse(has_o, f"禁用暗橙 {bgr} 不得通过亮橙门禁")
            self.assertFalse(has_w)

        # 2) 白底按钮 0.75x (shop_exit) 与 0.70x (round_close_button / close) 全部通过 has_white=True
        for tpl_rel, scale in (
            ("produce/shop_exit.png", 0.75),
            ("produce/round_close_button.png", 0.70),
            ("produce/close.png", 0.70),
        ):
            with self.subTest(tpl=tpl_rel, scale=scale):
                bgr = _load_template(tpl_rel)
                th, tw = bgr.shape[:2]
                frame = _textured(seed=32, low=20, high=65)
                frame[1100:1100 + th, 260:260 + tw] = np.clip(bgr.astype(np.float32) * scale, 0, 255).astype(np.uint8)
                _has_o, has_w = cls._button_color_gates(frame)
                self.assertTrue(has_w, f"{tpl_rel} @ {scale}x 应通过白按钮门禁")

        # 3) csum 补零列修复：仅 col 0..11 满足连续 12 列白底（右侧白段 < 12 列）时，补零列确保不漏判
        col0_frame = _textured(seed=33, low=20, high=60)
        # 采样 x=10::2 -> col 0..11 对应 x=10..33 全白（12列），col 12..13 为暗字，col 14..23 为 10 列白底（合计 22 列）
        col0_frame[1080:1130, 10:34] = (210, 210, 210)
        col0_frame[1080:1130, 34:38] = (70, 70, 70)
        col0_frame[1080:1130, 38:58] = (210, 210, 210)
        _has_o, has_w = cls._button_color_gates(col0_frame)
        self.assertTrue(has_w)

    def test_nb_p0_4_discard_and_revert_guards_on_tm_hit_and_zero_ocr_on_miss(self):
        reco = RECO.ProduceHIF__ProduceHIFButtonAuto()
        frame = _textured(seed=34, low=20, high=60)
        frame[1110:1175, 260:460] = (55, 138, 252)

        # 1) TM 未命中时严禁触发任何 OCR
        miss_calls = []

        def run_miss(node, _img, pipeline_override=None):
            miss_calls.append(pipeline_override[node]["recognition"])
            return NS(hit=False, filtered_results=[])

        self.assertIsNone(reco.analyze(NS(run_recognition=run_miss), NS(image=frame, custom_recognition_param=self.btn_param)).box)
        self.assertEqual(miss_calls, ["TemplateMatch"])

        # 2) TM 命中但出现 廃棄確認 或 戻す 时一律拒绝点击
        for guard_roi, label in ((RECO._DISCARD_CONFIRM_ROI, "廃棄確認"), (RECO._REVERT_GUARD_ROI, "戻す")):
            with self.subTest(guard=label):
                def run_guarded(node, _img, pipeline_override=None, target_roi=guard_roi):
                    param = pipeline_override[node]
                    if param["recognition"] == "TemplateMatch":
                        return NS(hit=True, best_result=NS(box=[260, 1110, 200, 65]))
                    if param["roi"] == target_roi:
                        return NS(hit=True, filtered_results=[NS(box=target_roi, text=label)])
                    return NS(hit=False, filtered_results=[])

                res = reco.analyze(NS(run_recognition=run_guarded), NS(image=frame, custom_recognition_param=self.btn_param))
                self.assertIsNone(res.box)


class BattleAndBlankHardeningTest(unittest.TestCase):
    def test_nb_p1_4_cards_flag_passes_dimmed_055x_and_shifted_left_turn_dial(self):
        cls = RECO.ProduceHIF__ProduceHIFCardsFlagAuto
        base = _textured(seed=41, low=110, high=190)
        # 深色圆盘覆盖宽 ROI [64:124, 18:98]，亮白数字偏左落在 x=22..36（旧 [34:90] 会漏掉）
        base[64:124, 18:98] = (72, 46, 40)
        base[76:112, 24:34] = (242, 242, 242)
        for scale in (1.0, 0.75, 0.65, 0.55, 0.50):
            with self.subTest(scale=scale):
                dimmed = np.clip(base.astype(np.float32) * scale, 0, 255).astype(np.uint8)
                self.assertTrue(cls._may_be_battle_screen(dimmed))

    def test_nb_p1_8_blank_frame_preserves_small_ui_and_rejects_solid_fades_and_landscape(self):
        # 1) 纯黑 / 纯白淡入淡出均被判为空白载入帧
        self.assertTrue(RECO._is_blank_loading_frame(np.zeros((1280, 720, 3), dtype=np.uint8)))
        self.assertTrue(RECO._is_blank_loading_frame(np.full((1280, 720, 3), 255, dtype=np.uint8)))

        # 2) 暗幕 + 底部锐利白字 "TAP TO NEXT" 不得被误杀为空白帧
        dark_tap = np.full((1280, 720, 3), 8, dtype=np.uint8)
        for x in range(250, 470, 10):
            dark_tap[1168:1192, x:x + 3] = (230, 230, 230)
        self.assertFalse(RECO._is_blank_loading_frame(dark_tap))
        self.assertEqual(RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto._prefilter_regions(dark_tap), (False, True))

        # 3) 白底 + round_close_button.png 不得被误杀为空白帧
        white_rc = np.full((1280, 720, 3), 248, dtype=np.uint8)
        rc = _load_template("produce/round_close_button.png")
        th, tw = rc.shape[:2]
        white_rc[1100:1100 + th, 300:300 + tw] = rc
        self.assertFalse(RECO._is_blank_loading_frame(white_rc))
        self.assertEqual(RECO.ProduceHIF__ProduceHIFButtonAuto._button_color_gates(white_rc), (False, True))

        # 4) 横屏帧 (720,1280,3) 在全部 5 个竖屏预筛中被显式拦截
        landscape = np.full((720, 1280, 3), 128, dtype=np.uint8)
        self.assertFalse(RECO.ProduceHIF__ProduceHIFCardsFlagAuto._may_be_battle_screen(landscape))
        self.assertFalse(RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._may_be_final_rating_screen(landscape))
        self.assertFalse(RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto._may_have_option_bars(landscape, []))
        self.assertEqual(RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto._prefilter_regions(landscape), (False, False))
        self.assertEqual(RECO.ProduceHIF__ProduceHIFButtonAuto._button_color_gates(landscape), (False, False))


class GenericOptionsAndHideNoticeHardeningTest(unittest.TestCase):
    def test_nb_p1_6_option_bars_orange_bands_and_has_upper_hardening(self):
        cls = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto

        # 1) 4 张 choose_* 模板在 0.65x/0.55x 压暗下均通过 _may_have_option_bars，且 0.85x/0.65x 通过 _has_upper_option_slot
        for tpl in ("choose_null.png", "choose_Vo.png", "choose_Da.png", "choose_Vi.png"):
            for scale in (1.0, 0.85, 0.65):
                with self.subTest(tpl=tpl, scale=scale):
                    frame = _paste_choose(tpl, scale=scale)
                    self.assertTrue(cls._may_have_option_bars(frame, []))
                    self.assertTrue(cls._has_upper_option_slot(frame))

        # 2) 偶像局部白衣（左半/居中）不得误判为上槽选项条
        wc_left = _textured(seed=51, low=25, high=70)
        wc_left[660:740, 40:180] = (240, 240, 240)
        wc_center = _textured(seed=52, low=25, high=70)
        wc_center[660:740, 160:560] = (240, 240, 240)
        self.assertFalse(cls._has_upper_option_slot(wc_left))
        self.assertFalse(cls._has_upper_option_slot(wc_center))

        # 3) _detect_orange_option_bands 兼容 0.85x 压暗与跨栏长白字，且拒绝禁用暗橙
        orange = _textured(seed=53, low=25, high=70)
        orange[660:740, 52:668] = (30, 145, 252)
        for x in range(160, 580, 4):
            orange[684:714, x:x + 3] = (252, 252, 252)
        for scale in (1.0, 0.85):
            dim = np.clip(orange.astype(np.float32) * scale, 0, 255).astype(np.uint8)
            self.assertEqual(RECO._detect_orange_option_bands(dim), [[52, 660, 616, 80]])

        disabled = _textured(seed=54, low=25, high=70)
        disabled[660:740, 52:668] = (76, 115, 186)
        self.assertEqual(RECO._detect_orange_option_bands(disabled), [])

    def test_p2_hide_notice_allows_tracksuit_tinted_grey_and_rejects_orange_checkbox(self):
        reco = RECO.ProduceHIF__ProduceHideNotice()
        good_ocr = [NS(text="次回以降表示しない", box=[138, 801, 220, 24], score=0.95)]

        def run_with(img):
            ocr_calls = []

            def run_rec(node, _img, pipeline_override=None):
                if node == "ProduceHIF__ProduceRecognitionUncheckedMark":
                    return NS(hit=True, filtered_results=[NS(box=[100, 800, 26, 26])])
                ocr_calls.append(pipeline_override[node]["roi"])
                return NS(hit=True, filtered_results=good_ocr)

            return reco.analyze(NS(run_recognition=run_rec), NS(image=img)), ocr_calls

        # 黄绿运动服透色灰框（ptp=42 > 旧 24，但非橙色）与蓝调透色灰框均放行
        for bgr, label in (((170, 212, 205), "hiro_tracksuit_bleed"), ((225, 205, 185), "blue_bleed")):
            with self.subTest(tint=label):
                img = np.full((1280, 720, 3), bgr, dtype=np.uint8)
                res, calls = run_with(img)
                self.assertEqual(res.box, [108, 808, 10, 10])
                self.assertEqual(len(calls), 1)

        # 橙色复选框 0 OCR 拒绝
        orange_img = np.full((1280, 720, 3), 210, dtype=np.uint8)
        orange_img[800:826, 100:126] = (20, 130, 245)
        res_o, calls_o = run_with(orange_img)
        self.assertIsNone(res_o.box)
        self.assertEqual(calls_o, [])


class ShowScreenAndHysteresisTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceShowEnd._portrait_show_active = False
        RECO.ProduceHIF__ProduceShowEnd._portrait_end_streak = 0

    def tearDown(self):
        RECO.ProduceHIF__ProduceShowEnd._portrait_show_active = False
        RECO.ProduceHIF__ProduceShowEnd._portrait_end_streak = 0

    def test_nb_p1_14_show_screen_normalization_dim_verse_and_banner_rejection(self):
        self.assertEqual(show_screen.BAND_RATIO, 0.25)

        # 1) 720p / 1080p / 540p 9:16 竖屏演出均命中
        for h, w in ((1280, 720), (1920, 1080), (960, 540)):
            with self.subTest(res=(h, w)):
                self.assertTrue(show_screen.unrotated_show(_unrotated_show_frame(h, w)))

        # 2) 暗段 46% / 30% 亮度的满宽演出帧仍命中
        self.assertTrue(show_screen.unrotated_show(_unrotated_show_frame(band_val=70, lit_fraction=0.46)))
        self.assertTrue(show_screen.unrotated_show(_unrotated_show_frame(band_val=70, lit_fraction=0.30)))

        # 3) 居中横幅黑屏过场（缺 y≈487/793 边界）与窄居中条（缺左右边）必须拒绝
        center_banner = np.zeros((1280, 720, 3), dtype=np.uint8)
        center_banner[540:740, :] = 190  # 占 BAND_ROWS 74%，但 487/793 边界全黑
        self.assertFalse(show_screen.unrotated_show(center_banner))

        narrow_banner = np.zeros((1280, 720, 3), dtype=np.uint8)
        narrow_banner[487:793, 140:580] = 190  # 61% 宽但左右黑边
        self.assertFalse(show_screen.unrotated_show(narrow_banner))

        # 4) 非 9:16 / 横屏 / 过小图安全拒绝
        self.assertFalse(show_screen.unrotated_show(np.zeros((1280, 600, 3), dtype=np.uint8)))
        self.assertFalse(show_screen.unrotated_show(np.zeros((720, 1280, 3), dtype=np.uint8)))
        self.assertFalse(show_screen.unrotated_show(np.zeros((160, 90, 3), dtype=np.uint8)))

    def test_nb_p1_14_produce_show_end_portrait_hysteresis_and_landscape_fast_exit(self):
        start_reco = RECO.ProduceHIF__ProduceShowStart()
        end_reco = RECO.ProduceHIF__ProduceShowEnd()
        ctx = NS()
        show_frame = _unrotated_show_frame()
        dark_frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        landscape = np.zeros((720, 1280, 3), dtype=np.uint8)

        # 1) 竖屏演出启动后，单帧或双帧暗段不误退；一旦恢复亮帧立即清零计数
        self.assertIsNotNone(start_reco.analyze(ctx, NS(image=show_frame)).box)
        self.assertIsNone(end_reco.analyze(ctx, NS(image=dark_frame)).box)
        self.assertIsNone(end_reco.analyze(ctx, NS(image=dark_frame)).box)
        self.assertIsNone(end_reco.analyze(ctx, NS(image=show_frame)).box)
        self.assertEqual(RECO.ProduceHIF__ProduceShowEnd._portrait_end_streak, 0)

        # 2) 连续 3 帧非演出竖屏帧确认结束
        self.assertIsNone(end_reco.analyze(ctx, NS(image=dark_frame)).box)
        self.assertIsNone(end_reco.analyze(ctx, NS(image=dark_frame)).box)
        self.assertEqual(end_reco.analyze(ctx, NS(image=dark_frame)).box, [0, 0, 1, 1])
        self.assertFalse(RECO.ProduceHIF__ProduceShowEnd._portrait_show_active)

        # 3) 横屏演出转回竖屏首帧立即退出（无额外迟滞）
        self.assertIsNotNone(start_reco.analyze(ctx, NS(image=landscape)).box)
        self.assertIsNone(end_reco.analyze(ctx, NS(image=landscape)).box)
        self.assertEqual(end_reco.analyze(ctx, NS(image=dark_frame)).box, [0, 0, 1, 1])


class PipelineHardeningContractsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif = json.loads((CONTENT_ROOT / "resource/base/pipeline/HIF.json").read_text(encoding="utf-8"))

    def test_date_recover_color_match_pregates_and_box_index_preserved(self):
        dr = self.hif["ProduceHIF__DateRecover"]
        self.assertEqual(dr["recognition"], "Or")
        self.assertEqual(dr["any_of"], ["ProduceHIF__DateChanged", "ProduceHIF__DateTitle"])

        dc = self.hif["ProduceHIF__DateChanged"]
        self.assertEqual(dc["recognition"], "And")
        self.assertEqual(dc["all_of"][0]["recognition"], "ColorMatch")
        self.assertEqual(dc["all_of"][0]["method"], 4)
        self.assertEqual(dc["all_of"][0]["roi"], [40, 945, 620, 55])
        self.assertEqual(dc["box_index"], 2)
        self.assertEqual(dc["all_of"][dc["box_index"]]["expected"][0], "タイトルへ")

        dt = self.hif["ProduceHIF__DateTitle"]
        self.assertEqual(dt["recognition"], "And")
        self.assertEqual(dt["all_of"][0]["recognition"], "ColorMatch")
        self.assertEqual(dt["all_of"][1]["recognition"], "ColorMatch")
        self.assertEqual(dt["all_of"][0]["roi"], [40, 105, 115, 30])
        self.assertEqual(dt["all_of"][1]["roi"], [40, 105, 115, 30])
        self.assertEqual(dt["all_of"][2]["recognition"], "OCR")
        self.assertEqual(dt["all_of"][3]["recognition"], "OCR")

    def test_on_error_timeout_eliminates_20s_dead_poll_without_breaking_long_wait_nodes(self):
        for fast_node in (
            "ProduceHIF__ProduceHIFDrinkFlag",
            "ProduceHIF__ProduceHIFDrinkFullFlag",
            "ProduceHIF__ProduceHIFDrinkFullKeepFlag",
            "ProduceHIF__ProduceHIFCardsFlag",
            "ProduceHIF__ProduceHIFCardCustomFlag",
            "ProduceHIF__ProduceHIFEntryRecovery",
        ):
            with self.subTest(node=fast_node):
                node = self.hif[fast_node]
                self.assertEqual(node["on_error"], ["ProduceHIF__DateRequested"])
                self.assertEqual(node["timeout"], 1000)

        # 长等待节点 timeout 不得被误改短
        self.assertEqual(self.hif["ProduceHIF__ProduceEntryHIF"]["timeout"], 120000)
        self.assertEqual(self.hif["ProduceHIF__ProduceHIFRound1Transition"]["timeout"], 60000)
        self.assertEqual(self.hif["ProduceHIF__ProduceHIFReChallengeFlag"]["timeout"], 60000)
        self.assertEqual(self.hif["ProduceHIF__RecallSwapPause"]["timeout"], 120000)

    def test_p2_hygiene_thresholds_and_rois(self):
        empty_slot = self.hif["ProduceHIF__ProduceDrinkEmptySlot"]["recognition"]["param"]
        self.assertAlmostEqual(empty_slot["threshold"], 0.62)

        normal_cm = self.hif["ProduceHIF__ProduceHIFNormalStartPrompt"]["recognition"]["param"]["all_of"][0]
        self.assertEqual(normal_cm["lower"], [200, 130, 25])
        self.assertEqual(normal_cm["upper"], [255, 235, 140])

        for node_name in ("ProduceHIF__ProduceEventResultButton", "ProduceHIF__DecideButton"):
            param = self.hif[node_name]["recognition"]["param"]
            self.assertEqual(param["roi"], [0, 960, 720, 320], node_name)
            self.assertAlmostEqual(param["threshold"], 0.82, msg=node_name)

        idol_next = self.hif["ProduceHIF__ProduceChooseIdolNext"]["recognition"]["param"]
        self.assertEqual(idol_next["roi"], [230, 1020, 260, 130])
        self.assertEqual(idol_next["method"], 10001)
        self.assertAlmostEqual(idol_next["threshold"], 0.97)


class _FakeMaaRect:
    """无 __len__ / 无 __bool__ 的 maa.define.Rect 测试替身。"""

    def __init__(self, x: int, y: int, w: int, h: int):
        self.x = x
        self.y = y
        self.w = w
        self.h = h

    def __iter__(self):
        yield self.x
        yield self.y
        yield self.w
        yield self.h

    def __getitem__(self, idx: int):
        return (self.x, self.y, self.w, self.h)[idx]


class RecoRectAndLogHygieneTest(unittest.TestCase):
    def test_reco_accepts_fake_maa_rect_and_rejects_zero_box(self):
        # 1) CardDetailFlagAuto: _ocr_results 兜底返回 [reco] 且 reco.box 为 FakeMaaRect / 零框
        def detail_reco_fn(_node, _img, pipeline_override=None):
            expected = pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"]
            if "スキルカード詳細" in expected:
                return NS(hit=True, filtered_results=[], best_result=None, box=_FakeMaaRect(20, 100, 200, 40))
            if "閉じる" in expected:
                return NS(hit=True, filtered_results=[], best_result=None, box=_FakeMaaRect(220, 1150, 160, 60))
            return NS(hit=False)

        detail_reco = RECO.ProduceHIF__ProduceHIFCardDetailFlagAuto()
        hit = detail_reco.analyze(NS(run_recognition=detail_reco_fn), NS(image=object()))
        self.assertEqual(hit.box, [220, 1150, 160, 60])

        def detail_zero_close(_node, _img, pipeline_override=None):
            expected = pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"]
            if "スキルカード詳細" in expected:
                return NS(hit=True, filtered_results=[], best_result=None, box=_FakeMaaRect(20, 100, 200, 40))
            if "閉じる" in expected:
                return NS(hit=True, filtered_results=[], best_result=None, box=_FakeMaaRect(0, 0, 0, 0))
            return NS(hit=False)

        hit_fb = detail_reco.analyze(NS(run_recognition=detail_zero_close), NS(image=object()))
        self.assertEqual(hit_fb.box, list(RECO._CARD_DETAIL_CLOSE_FALLBACK_BOX))

        # 2) GenericOptionsFlagAuto: _has_orange_option_layout 与 analyze 兼容 FakeMaaRect 且零框回退 OPTIONS_ROI
        gen_reco = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto()
        comp_ctx = NS(
            run_recognition=lambda _node, _img, pipeline_override=None: NS(
                hit=True,
                filtered_results=[],
                box=_FakeMaaRect(52, 760, 616, 76),
            )
        )
        self.assertTrue(gen_reco._has_orange_option_layout(comp_ctx, np.full((1280, 720, 3), 128, dtype=np.uint8), [52, 660, 616, 76]))

        def zero_box_opt_ctx(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentityMatch":
                return NS(hit=True, filtered_results=[], best_result=NS(box=_FakeMaaRect(0, 0, 0, 0)), box=_FakeMaaRect(0, 0, 0, 0))
            return NS(hit=False)

        opt_hit = gen_reco.analyze(NS(run_recognition=zero_box_opt_ctx), NS(image=np.full((1280, 720, 3), 128, dtype=np.uint8)))
        self.assertEqual(opt_hit.box, list(gen_reco.OPTIONS_ROI))

        # 3) MidOverlayTapAuto: _box_center_in_roi 与 _match_support_dialogue 兼容 FakeMaaRect
        overlay_reco = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        self.assertTrue(overlay_reco._box_center_in_roi(_FakeMaaRect(60, 920, 120, 30), [31, 894, 312, 91]))
        self.assertFalse(overlay_reco._box_center_in_roi(_FakeMaaRect(0, 0, 0, 0), [0, 0, 720, 1280]))
        dialogue_hits = [
            NS(text="咲季", score=0.98, box=_FakeMaaRect(60, 920, 60, 30)),
            NS(text="ありがとう！", score=0.96, box=_FakeMaaRect(70, 990, 200, 32)),
        ]
        self.assertEqual(
            overlay_reco._match_support_dialogue(NS(), object(), bottom_hits=dialogue_hits),
            "支援尾句对白(咲季)",
        )

        # 4) ButtonAuto: best_result.box = FakeMaaRect 通过，零框返回 None
        btn_reco = RECO.ProduceHIF__ProduceHIFButtonAuto()
        uniform = np.full((1280, 720, 3), 128, dtype=np.uint8)
        btn_ok_ctx = NS(
            run_recognition=lambda node, _img, pipeline_override=None: (
                NS(hit=True, best_result=NS(box=_FakeMaaRect(260, 1080, 200, 70)))
                if node == "ProduceHIF__ProduceIdentityMatch"
                else NS(hit=False)
            )
        )
        self.assertEqual(btn_reco.analyze(btn_ok_ctx, NS(image=uniform)).box, [260, 1080, 200, 70])
        btn_zero_ctx = NS(
            run_recognition=lambda node, _img, pipeline_override=None: (
                NS(hit=True, best_result=NS(box=_FakeMaaRect(0, 0, 0, 0)), filtered_results=[], box=_FakeMaaRect(0, 0, 0, 0))
                if node == "ProduceHIF__ProduceIdentityMatch"
                else NS(hit=False)
            )
        )
        self.assertIsNone(btn_reco.analyze(btn_zero_ctx, NS(image=uniform)).box)

    def test_portrait_show_log_is_edge_triggered_and_exceptions_are_rate_limited(self):
        start_reco = RECO.ProduceHIF__ProduceShowStart()
        end_reco = RECO.ProduceHIF__ProduceShowEnd()
        portrait = np.zeros((1280, 720, 3), dtype=np.uint8)
        infos = []
        RECO.ProduceHIF__ProduceShowEnd._portrait_show_active = False
        RECO.ProduceHIF__ProduceShowEnd._portrait_end_streak = 0
        try:
            with patch.object(RECO, "unrotated_show", return_value=True), \
                    patch.object(RECO.logger, "info", side_effect=infos.append):
                for _ in range(5):
                    self.assertIsNotNone(start_reco.analyze(NS(), NS(image=portrait)).box)
            self.assertEqual(len(infos), 1)
            self.assertIn("竖屏演出", infos[0])

            # 演出结束后重置标志，下一次竖屏演出再次边沿触发 1 次
            with patch.object(RECO, "unrotated_show", return_value=False):
                for _ in range(end_reco.PORTRAIT_END_HYSTERESIS):
                    end_reco.analyze(NS(), NS(image=portrait))
            self.assertFalse(RECO.ProduceHIF__ProduceShowEnd._portrait_show_active)
            with patch.object(RECO, "unrotated_show", return_value=True), \
                    patch.object(RECO.logger, "info", side_effect=infos.append):
                start_reco.analyze(NS(), NS(image=portrait))
            self.assertEqual(len(infos), 2)
        finally:
            RECO.ProduceHIF__ProduceShowEnd._portrait_show_active = False
            RECO.ProduceHIF__ProduceShowEnd._portrait_end_streak = 0

        # 高频识别异常限频 + 修正前缀（HIF日程日期 / HIF通用选项）且无 !r 与重复「识别: 识别异常」
        RECO._clear_reco_warn_state()
        warns = []
        clock = [100.0]
        bad_ctx = NS(run_recognition=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("ocr timeout")))
        with patch.object(RECO.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(RECO.logger, "warning", side_effect=warns.append):
            for _ in range(5):
                RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(bad_ctx, object())
                clock[0] += 1.0
            clock[0] += 20.0
            RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(bad_ctx, object())
            RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto().analyze(bad_ctx, NS(image=object()))
        self.assertEqual(len([m for m in warns if m.startswith("HIF日程日期:")]), 2, warns)
        self.assertTrue(any("期间省略4次同类异常" in m for m in warns), warns)
        opt_warns = [m for m in warns if m.startswith("HIF通用选项:")]
        self.assertEqual(len(opt_warns), 1, warns)
        self.assertNotIn("RuntimeError(", opt_warns[0])
        self.assertNotIn("识别: 识别异常", opt_warns[0])

    def test_reco_coerce_box4_and_hide_notice_reject_inf_set_memoryview_and_2d_ndarray(self):
        import types

        hide_coerce = RECO.ProduceHIF__ProduceHideNotice._coerce_rect
        for bad in (
            None,
            True,
            "1234",
            b"1234",
            bytearray(b"1234"),
            memoryview(b"1234"),
            types.MappingProxyType({0: 1, 1: 2, 2: 3, 3: 4}),
            {1, 2, 3, 4},
            frozenset({1, 2, 3, 4}),
            ("10", "20", "30", "40"),
            (float("inf"), 20, 30, 40),
            (float("-inf"), 20, 30, 40),
            (float("nan"), 20, 30, 40),
            (np.bool_(True), 20, 30, 40),
            np.zeros((2, 2), dtype=np.int32),
            np.array(42),
            _FakeMaaRect(0, 0, 0, 0),
        ):
            with self.subTest(bad=repr(bad)):
                self.assertIsNone(RECO._coerce_box4(bad))
                self.assertIsNone(hide_coerce(bad))
        self.assertEqual(RECO._coerce_box4(_FakeMaaRect(10, 20, 30, 40)), (10, 20, 30, 40))
        self.assertEqual(hide_coerce(_FakeMaaRect(10, 20, 30, 40)), (10, 20, 30, 40))


if __name__ == "__main__":
    unittest.main()
