"""非战斗 P0-1 主循环/中场扫表瘦身与 4 大高频识别器轻量像素门禁专项单测（自包含合成帧，零运行包路径依赖）。"""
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

from test_hif_behavior import STUB_MODULES  # noqa: E402


def _load_reco_module(*, stub_numpy: bool = False):
    suffix = "stub_np" if stub_numpy else "real_np"
    package = f"hif_reco_nb_pipeline_fast_{suffix}"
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
    if stub_numpy:
        stubs["numpy"] = STUB_MODULES["numpy"]
    reco_path = ROOT / "extensions/hif/agent/hif/reco/produce.py"
    spec = importlib.util.spec_from_file_location(f"{package}.reco.produce", reco_path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


RECO = _load_reco_module(stub_numpy=False)
STUB_RECO = _load_reco_module(stub_numpy=True)


def _textured_frame(seed: int = 20261230, low: int = 35, high: int = 95) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(low, high, size=(1280, 720, 3), dtype=np.uint8)


def _near_black_loading_frame() -> np.ndarray:
    frame = np.zeros((1280, 720, 3), dtype=np.uint8)
    # 模拟实机黑屏单颗粒子/噪点，非全图常量
    frame[55:59, 60:64] = (200, 200, 200)
    return frame


def _near_white_loading_frame() -> np.ndarray:
    frame = np.full((1280, 720, 3), 248, dtype=np.uint8)
    # 模拟右下角小人 + NOW LOADING 淡灰块
    frame[1040:1200, 580:680] = (210, 210, 215)
    return frame


def _final_rating_frame(*, dimmed: bool = False) -> np.ndarray:
    if dimmed:
        frame = np.full((1280, 720, 3), (120, 82, 72), dtype=np.uint8)
        frame[150:1100, 120:600] = (128, 92, 84)
        text_bgr = (165, 130, 125)
    else:
        frame = np.full((1280, 720, 3), (242, 126, 104), dtype=np.uint8)
        frame[380:640, 210:510] = (245, 220, 235)
        text_bgr = (250, 250, 250)
    # 在顶部标题区 [160:245, 100:620] 绘制模拟白字竖笔划
    for x in range(115, 600, 18):
        frame[172:226, x:x + 6] = text_bgr
    return frame


def _battle_turn_dial_frame() -> np.ndarray:
    frame = _textured_frame(seed=77, low=110, high=210)
    # 左上回合圆盘深色底 [64:114, 34:90] + 中央白色数字笔划
    frame[64:114, 34:90] = (84, 48, 42)
    frame[72:106, 56:66] = (248, 248, 248)
    frame[72:80, 48:66] = (248, 248, 248)
    return frame


def _draw_text_stripes(
    frame: np.ndarray,
    *,
    y0: int,
    y1: int,
    x0: int,
    x1: int,
    bg_bgr: tuple[int, int, int],
    fg_bgr: tuple[int, int, int],
    pitch: int = 12,
    stroke: int = 4,
) -> None:
    frame[y0:y1, x0:x1] = bg_bgr
    for x in range(x0 + 8, x1 - 8, pitch):
        frame[y0 + 4:y1 - 4, x:x + stroke] = fg_bgr


class Round1TransitionSlimmingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif = json.loads((CONTENT_ROOT / "resource/base/pipeline/HIF.json").read_text(encoding="utf-8"))

    def test_round1_transition_prunes_day1_to_6_and_preserves_all_post_r1_safety_nodes(self):
        r1_next = self.hif["ProduceHIF__ProduceHIFRound1Transition"]["next"]
        r1_bare = [edge.split("]", 1)[-1] for edge in r1_next]
        self.assertLessEqual(len(r1_next), 32)
        self.assertEqual(len(r1_bare), len(set(r1_bare)), "Round1Transition.next 不得含重复节点")

        # 严禁残留 Day 1–6 日程/授业/训练/支给/相谈/换卡/交换等不可达前期节点
        pruned_day1_to_6 = (
            "ProduceHIF__ProduceChangeDialog",
            "ProduceHIF__ProduceChangeResult",
            "ProduceHIF__ProduceHIFCardDeleteFlag",
            "ProduceHIF__ProduceHIFCardCopyFlag",
            "ProduceHIF__ProduceHIFCardStrengthenFlag",
            "ProduceHIF__ProduceHIFConsultShopFlag",
            "ProduceHIF__ProduceHIFRevertConfirmFlag",
            "ProduceHIF__ProduceHIFCardSwapFlag",
            "ProduceHIF__ProduceHIFDrinkFlag",
            "ProduceHIF__ProduceHIFDrinkFullFlag",
            "ProduceHIF__ProduceHIFDrinkFullConfirmFlag",
            "ProduceHIF__ProduceHIFDrinkFullKeepFlag",
            "ProduceHIF__ProduceHIFCloseCardDetail",
            "ProduceHIF__ProduceHIFSupplyCardFlag",
            "ProduceHIF__ProduceHIFCardGetFlag",
            "ProduceHIF__ProduceHIFExchangeFlag",
            "ProduceHIF__ProduceHIFOptionFlag",
            "ProduceHIF__ProduceHIFGenericOptionsFlag",
            "ProduceHIF__ProduceHIFLessonFlag",
            "ProduceHIF__ProduceHIFTrainFlag",
            "ProduceHIF__ProduceHIFSPRewardFlag",
            "ProduceHIF__ProduceHIFSupplyFlag",
            "ProduceHIF__ProduceHIFRestFlag",
            "ProduceHIF__ProduceHIFRestConfirmFlag",
            "ProduceHIF__ProduceHIFConsultFlag",
        )
        for node_name in pruned_day1_to_6:
            self.assertNotIn(node_name, r1_bare, f"应从 Round1Transition.next 剔除: {node_name}")

        # 必须完整保留网络/日期/再挑战/败退/中场商店与回体/本战2/过场浮层/弹窗兜底与安全退路
        must_keep = (
            "[JumpBack]ProduceHIF__ProduceNetworkRetry",
            "ProduceHIF__DateRecover",
            "[JumpBack]ProduceHIF__ProduceHIFRecoveryExpired",
            "[JumpBack]ProduceHIF__ProduceHideNotice",
            "[JumpBack]ProduceHIF__ProduceGuideHide",
            "[JumpBack]ProduceHIF__ProduceHIFRankingPtPopup",
            "ProduceHIF__ProduceExit",
            "ProduceHIF__ProduceHIFFinalVictory",
            "ProduceHIF__ProduceHIFFinalDefeat",
            "ProduceHIF__ProduceHIFFailedFlag",
            "[JumpBack]ProduceHIF__ProduceHIFShow",
            "[JumpBack]ProduceHIF__ProduceHIFRetryConfirm",
            "ProduceHIF__ProduceHIFRetryBattleReady",
            "[JumpBack]ProduceHIF__ProduceHIFStaminaFullPopup",
            "[JumpBack]ProduceHIF__ProduceHIFSupportOKFlag",
            "ProduceHIF__ProduceHIFCardCustomFlag",
            "ProduceHIF__ProduceHIFEndFlag",
            "ProduceHIF__ProduceHIFReChallengeFlag",
            "ProduceHIF__ProduceHIFNextFlag",
            "[JumpBack]ProduceHIF__ProduceHIFEndFinalRatingFlag",
            "ProduceHIF__ProduceHIFPhotoMemoryFlag",
            "ProduceHIF__ProduceHIFGenerateFlag",
            "ProduceHIF__ProduceHIFFinishedFlag",
            "ProduceHIF__ProduceContinue",
            "ProduceHIF__ProduceHIFMainScreenRecord",
            "[JumpBack]ProduceHIF__ProduceHIFMidOverlayTap",
            "[JumpBack]ProduceHIF__ProduceHIFButton",
            "[JumpBack]ProduceHIF__ProduceSkipChatFlag",
            "[JumpBack]ProduceHIF__ProduceSkip",
            "[JumpBack]ProduceHIF__Click_1",
        )
        for edge in must_keep:
            self.assertIn(edge, r1_next, f"Round1Transition.next 必须保留: {edge}")
        self.assertNotIn("ProduceHIF__ProduceEntryHIF", r1_bare)
        self.assertNotIn("ProduceHIF__ProduceHIFCardsFlag", r1_bare)
        self.assertEqual(r1_next[-1], "[JumpBack]ProduceHIF__Click_1")
        self.assertLess(
            r1_bare.index("ProduceHIF__ProduceHIFCardCustomFlag"),
            r1_bare.index("ProduceHIF__ProduceHIFEndFlag"),
        )
        self.assertLess(
            r1_bare.index("ProduceHIF__ProduceHIFMidOverlayTap"),
            r1_bare.index("ProduceHIF__ProduceHIFButton"),
        )


class FinalRatingPrefilterTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def tearDown(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def test_passes_bright_and_dimmed_blue_rating_and_skips_non_blue_or_loading_zero_reco(self):
        cls = RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto
        reco = cls()

        # 1) 常亮与暗幕淡入最终评价蓝底帧均放行
        for label, frame in (("bright", _final_rating_frame(dimmed=False)), ("dimmed", _final_rating_frame(dimmed=True))):
            with self.subTest(case=label):
                self.assertTrue(cls._may_be_final_rating_screen(frame))
                cls._stable = 0
                calls = []

                def run_rec(node, _img, pipeline_override=None):
                    calls.append(pipeline_override[node]["recognition"])
                    return NS(hit=True, filtered_results=[NS(box=[120, 175, 480, 60])])

                res = reco.analyze(
                    NS(run_recognition=run_rec),
                    NS(image=frame, custom_recognition_param={"stable_n": 1}),
                )
                self.assertEqual(res.box, cls.TAP_BOX)
                self.assertEqual(calls, ["TemplateMatch"])

        # 2) 非蓝底、黑/白载入、无标题白字纯蓝载入帧均 0 次识别并清零 _stable
        blue_loading_no_title = np.full((1280, 720, 3), (242, 102, 100), dtype=np.uint8)
        blue_loading_no_title[420:760, 180:540] = (250, 250, 250)  # 仅中部 HIF LOGO，顶部无白字
        negatives = (
            ("warm_schedule", _textured_frame(seed=1, low=120, high=220)),
            ("near_black", _near_black_loading_frame()),
            ("near_white", _near_white_loading_frame()),
            ("blue_loading_no_title", blue_loading_no_title),
        )
        for label, frame in negatives:
            with self.subTest(neg=label):
                cls._stable = 1
                calls = []
                res = reco.analyze(
                    NS(run_recognition=lambda node, *_a, **_k: calls.append(node) or NS(hit=True)),
                    NS(image=frame, custom_recognition_param={"stable_n": 1}),
                )
                self.assertIsNone(res.box)
                self.assertEqual(cls._stable, 0)
                self.assertEqual(calls, [])

    def test_passthrough_for_uniform_non_720p_and_stub_numpy(self):
        cls = RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto
        self.assertFalse(cls._may_be_final_rating_screen(np.zeros((1280, 720, 3), dtype=np.uint8)))
        self.assertFalse(cls._may_be_final_rating_screen(np.full((1280, 720, 3), 255, dtype=np.uint8)))
        self.assertFalse(cls._may_be_final_rating_screen(np.zeros((720, 1280, 3), dtype=np.uint8)))
        self.assertTrue(cls._may_be_final_rating_screen(np.full((1280, 720, 3), 128, dtype=np.uint8)))
        self.assertTrue(cls._may_be_final_rating_screen(np.zeros((320, 180, 3), dtype=np.uint8)))
        self.assertTrue(cls._may_be_final_rating_screen(NS(shape=(1280, 720, 3))))
        self.assertTrue(STUB_RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._may_be_final_rating_screen(NS(shape=(1280, 720, 3))))


class CardsFlagPrefilterTest(unittest.TestCase):
    def test_passes_battle_turn_dial_and_skips_non_battle_zero_ocr(self):
        cls = RECO.ProduceHIF__ProduceHIFCardsFlagAuto
        reco = cls()

        battle = _battle_turn_dial_frame()
        self.assertTrue(cls._may_be_battle_screen(battle))
        seen_nodes = []

        def run_rec(node, _img, pipeline_override=None):
            seen_nodes.append(node)
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=True)
            roi = (pipeline_override or {}).get(node, {}).get("roi")
            if roi == cls.TURN_TITLE_ROI:
                return NS(hit=True, filtered_results=[NS(text="残りターン")])
            return NS(hit=True, filtered_results=[NS(text="9")])

        self.assertEqual(reco.analyze(NS(run_recognition=run_rec), NS(image=battle)).box, [0, 0, 1, 1])
        self.assertTrue(seen_nodes)

        # 非战斗帧（亮底日程/黑屏/白屏/纯蓝载入）全部 0 次 OCR 拦截
        blue_loading = np.full((1280, 720, 3), (242, 102, 100), dtype=np.uint8)
        blue_loading[500:700, 200:500] = (250, 250, 250)
        for label, frame in (
            ("bright_schedule", _textured_frame(seed=2, low=150, high=240)),
            ("dark_cutscene", _textured_frame(seed=3, low=20, high=70)),
            ("near_black", _near_black_loading_frame()),
            ("near_white", _near_white_loading_frame()),
            ("blue_loading", blue_loading),
        ):
            with self.subTest(neg=label):
                calls = []
                res = reco.analyze(
                    NS(run_recognition=lambda node, *_a, **_k: calls.append(node) or NS(hit=True)),
                    NS(image=frame),
                )
                self.assertIsNone(res.box)
                self.assertEqual(calls, [])

    def test_passthrough_for_uniform_non_720p_and_stub_numpy(self):
        cls = RECO.ProduceHIF__ProduceHIFCardsFlagAuto
        self.assertFalse(cls._may_be_battle_screen(np.zeros((1280, 720, 3), dtype=np.uint8)))
        self.assertFalse(cls._may_be_battle_screen(np.full((1280, 720, 3), 255, dtype=np.uint8)))
        self.assertFalse(cls._may_be_battle_screen(np.zeros((720, 1280, 3), dtype=np.uint8)))
        self.assertTrue(cls._may_be_battle_screen(np.full((1280, 720, 3), 128, dtype=np.uint8)))
        self.assertTrue(cls._may_be_battle_screen(np.zeros((320, 180, 3), dtype=np.uint8)))
        self.assertTrue(cls._may_be_battle_screen(NS(shape=(1280, 720, 3))))
        self.assertTrue(STUB_RECO.ProduceHIF__ProduceHIFCardsFlagAuto._may_be_battle_screen(NS(shape=(1280, 720, 3))))


class MidOverlayPrefilterTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def tearDown(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def test_blank_loading_and_flat_frames_skip_all_ocr_while_real_overlays_pass_targeted_regions(self):
        cls = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto
        reco = cls()

        # 1) 近黑/近白载入帧与光滑纯蓝载入帧 0 次 OCR 早退
        blue_loading = np.full((1280, 720, 3), (242, 102, 100), dtype=np.uint8)
        blue_loading[1000:1150, 560:670] = (230, 220, 225)
        for label, frame in (
            ("near_black", _near_black_loading_frame()),
            ("near_white", _near_white_loading_frame()),
            ("blue_loading", blue_loading),
        ):
            with self.subTest(blank=label):
                calls = []
                res = reco.analyze(
                    NS(run_recognition=lambda node, *_a, **_k: calls.append(node) or NS(hit=False)),
                    NS(image=frame),
                )
                self.assertIsNone(res.box)
                self.assertEqual(calls, [])

        # 2) 仅顶部スター性獲得特征存在 -> 只跑顶部 OCR，不浪费底部大框 OCR
        star_frame = _textured_frame(seed=10, low=25, high=55)
        _draw_text_stripes(star_frame, y0=375, y1=435, x0=180, x1=540, bg_bgr=(35, 35, 45), fg_bgr=(248, 248, 248))
        self.assertEqual(cls._prefilter_regions(star_frame), (True, False))
        star_rois = []

        def star_rec(_node, _img, pipeline_override=None):
            roi = list(pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"])
            star_rois.append(roi)
            return NS(hit=False, filtered_results=[])

        self.assertIsNone(reco.analyze(NS(run_recognition=star_rec), NS(image=star_frame)).box)
        self.assertEqual(star_rois, [[80, 320, 560, 170]])

        # 3) 仅底部对白框/卡片结果存在 -> 跳过顶部 OCR，直接跑底部合并 OCR
        dlg_frame = _textured_frame(seed=11, low=150, high=180)
        _draw_text_stripes(dlg_frame, y0=965, y1=1025, x0=65, x1=460, bg_bgr=(238, 240, 244), fg_bgr=(55, 60, 72))
        self.assertEqual(cls._prefilter_regions(dlg_frame), (False, True))
        dlg_rois = []

        def dlg_rec(_node, _img, pipeline_override=None):
            roi = list(pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"])
            dlg_rois.append(roi)
            return NS(hit=False, filtered_results=[])

        self.assertIsNone(reco.analyze(NS(run_recognition=dlg_rec), NS(image=dlg_frame)).box)
        self.assertEqual(dlg_rois, [list(cls.BOTTOM_OVERLAY_ROI)])

        # 4) 仅底部「タップして次へ」特征存在 -> 跳过顶部 OCR，直接跑底部合并 OCR
        tap_frame = _textured_frame(seed=12, low=30, high=60)
        _draw_text_stripes(tap_frame, y0=1162, y1=1202, x0=240, x1=480, bg_bgr=(25, 28, 35), fg_bgr=(245, 245, 245))
        self.assertEqual(cls._prefilter_regions(tap_frame), (False, True))

    def test_passthrough_for_uniform_non_720p_and_stub_numpy(self):
        cls = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto
        self.assertEqual(cls._prefilter_regions(np.zeros((1280, 720, 3), dtype=np.uint8)), (False, False))
        self.assertEqual(cls._prefilter_regions(np.full((1280, 720, 3), 255, dtype=np.uint8)), (False, False))
        self.assertEqual(cls._prefilter_regions(np.zeros((720, 1280, 3), dtype=np.uint8)), (False, False))
        self.assertEqual(cls._prefilter_regions(np.full((1280, 720, 3), 128, dtype=np.uint8)), (True, True))
        self.assertEqual(cls._prefilter_regions(np.zeros((320, 180, 3), dtype=np.uint8)), (True, True))
        self.assertEqual(cls._prefilter_regions(NS(shape=(1280, 720, 3))), (True, True))
        self.assertEqual(
            STUB_RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto._prefilter_regions(NS(shape=(1280, 720, 3))),
            (True, True),
        )


class ProduceHIFButtonAutoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif = json.loads((CONTENT_ROOT / "resource/base/pipeline/HIF.json").read_text(encoding="utf-8"))
        cls.btn_node = cls.hif["ProduceHIF__ProduceHIFButton"]
        cls.btn_param = cls.btn_node["recognition"]["param"]["custom_recognition_param"]

    def test_hif_json_preserves_all_10_templates_thresholds_roi_and_target_offset(self):
        self.assertEqual(self.btn_node["recognition"]["type"], "Custom")
        self.assertEqual(self.btn_node["recognition"]["param"]["custom_recognition"], "ProduceHIF__ProduceHIFButtonAuto")
        self.assertEqual(self.btn_param["roi"], [0, 960, 720, 320])
        self.assertEqual(self.btn_param["order_by"], "Score")
        self.assertEqual(len(self.btn_param["template"]), 10)
        self.assertEqual(len(self.btn_param["threshold"]), 10)
        self.assertEqual(
            tuple(self.btn_param["template"]),
            RECO.ProduceHIF__ProduceHIFButtonAuto.DEFAULT_TEMPLATES,
        )
        self.assertEqual(
            tuple(self.btn_param["threshold"]),
            RECO.ProduceHIF__ProduceHIFButtonAuto.DEFAULT_THRESHOLDS,
        )
        self.assertEqual(self.btn_node["action"]["param"]["target_offset"], [18, 15, -36, -32])
        self.assertNotIn("next", self.btn_node)

    def test_all_10_real_templates_pass_color_gate_at_normal_and_dimmed_and_prune_by_family(self):
        cls = RECO.ProduceHIF__ProduceHIFButtonAuto
        reco = cls()
        img_root = CONTENT_ROOT / "resource/base/image"
        dark_bg = _textured_frame(seed=31, low=15, high=65)
        light_bg = _textured_frame(seed=32, low=185, high=230)

        for tpl_rel in self.btn_param["template"]:
            raw = cv2.imdecode(np.frombuffer((img_root / tpl_rel).read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
            self.assertIsNotNone(raw, tpl_rel)
            bgr = raw[:, :, :3]
            th, tw = bgr.shape[:2]
            is_white = tpl_rel in cls.WHITE_TEMPLATES
            for bg_name, bg in (("dark", dark_bg), ("light", light_bg)):
                for scale in (1.0, 0.80):
                    with self.subTest(tpl=tpl_rel, bg=bg_name, scale=scale):
                        frame = bg.copy()
                        patch = np.clip(bgr.astype(np.float32) * scale, 0, 255).astype(np.uint8)
                        frame[1100:1100 + th, 260:260 + tw] = patch
                        seen_params = []

                        def run_rec(node, _img, pipeline_override=None):
                            param = pipeline_override[node]
                            if param.get("recognition") == "TemplateMatch":
                                seen_params.append(param)
                                return NS(hit=True, best_result=NS(box=[260, 1100, tw, th]))
                            return NS(hit=False, filtered_results=[])

                        res = reco.analyze(
                            NS(run_recognition=run_rec),
                            NS(image=frame, custom_recognition_param=self.btn_param),
                        )
                        self.assertEqual(res.box, [260, 1100, tw, th])
                        self.assertEqual(len(seen_params), 1)
                        self.assertIn(tpl_rel, seen_params[0]["template"])
                        self.assertEqual(len(seen_params[0]["template"]), len(seen_params[0]["threshold"]))
                        if bg_name == "dark":
                            # 暗底单色按钮精确剪枝至本色系子集（3 白或 7 橙）
                            self.assertEqual(len(seen_params[0]["template"]), 3 if is_white else 7)

    def test_skips_blank_and_no_button_frames_zero_match_and_keeps_stub_and_unknown_tpl_passthrough(self):
        cls = RECO.ProduceHIF__ProduceHIFButtonAuto
        reco = cls()

        # 1) 黑/白载入帧与无按钮暗/蓝/暖米色底均 0 次 TemplateMatch
        beige_room = np.full((1280, 720, 3), (120, 165, 195), dtype=np.uint8)
        beige_room[960:1240, 100:600] = (128, 172, 200)
        for label, frame in (
            ("near_black", _near_black_loading_frame()),
            ("near_white", _near_white_loading_frame()),
            ("solid_black", np.zeros((1280, 720, 3), dtype=np.uint8)),
            ("solid_white", np.full((1280, 720, 3), 255, dtype=np.uint8)),
            ("landscape", np.zeros((720, 1280, 3), dtype=np.uint8)),
            ("dark_no_btn", _textured_frame(seed=41, low=20, high=70)),
            ("beige_room", beige_room),
        ):
            with self.subTest(neg=label):
                calls = []
                res = reco.analyze(
                    NS(run_recognition=lambda node, *_a, **_k: calls.append(node) or NS(hit=True)),
                    NS(image=frame, custom_recognition_param=self.btn_param),
                )
                self.assertIsNone(res.box)
                self.assertEqual(calls, [])

        # 2) 非黑白单色合成帧、非 720p 竖屏、桩 numpy 全量放行全部 10 模板
        for img, target_reco in (
            (np.full((1280, 720, 3), 128, dtype=np.uint8), reco),
            (np.zeros((320, 180, 3), dtype=np.uint8), reco),
            (NS(shape=(1280, 720, 3)), STUB_RECO.ProduceHIF__ProduceHIFButtonAuto()),
        ):
            seen = []

            def run_rec(node, _img, pipeline_override=None):
                seen.append(pipeline_override[node])
                return NS(hit=False, filtered_results=[])

            self.assertIsNone(target_reco.analyze(NS(run_recognition=run_rec), NS(image=img)).box)
            self.assertEqual(len(seen), 1)
            self.assertEqual(len(seen[0]["template"]), 10)
            self.assertAlmostEqual(seen[0]["threshold"][seen[0]["template"].index("hif/produce/skip_confirm.png")], 0.9)

        # 3) 未知扩展模板在任意亮橙/亮白按钮出现时 fail-open 保留
        custom_param = json.dumps({
            "roi": [0, 960, 720, 320],
            "template": ["next.png", "custom/extra_btn.png"],
            "threshold": [0.82, 0.85],
            "order_by": "Score",
        })
        orange_frame = _textured_frame(seed=42, low=20, high=60)
        orange_frame[1110:1170, 260:460] = (55, 135, 252)
        seen_custom = []

        def run_custom(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param.get("recognition") == "TemplateMatch":
                seen_custom.append(param)
                return NS(hit=True, filtered_results=[NS(box=[260, 1110, 200, 60])])
            return NS(hit=False, filtered_results=[])

        res = reco.analyze(
            NS(run_recognition=run_custom),
            NS(image=orange_frame, custom_recognition_param=custom_param),
        )
        self.assertEqual(res.box, [260, 1110, 200, 60])
        self.assertEqual(seen_custom[0]["template"], ["next.png", "custom/extra_btn.png"])
        self.assertEqual(seen_custom[0]["threshold"], [0.82, 0.85])


if __name__ == "__main__":
    unittest.main()
