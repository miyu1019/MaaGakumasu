"""低帧率安全 P0/P1 修复专项回归：选项预筛升级、底部单次合并 OCR、结算 Click_1 清零与跨 task_id 补录 stopped 战绩。"""
from __future__ import annotations

import importlib.util
import re
import sys
import tempfile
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

from extensions.hif import run_history  # noqa: E402
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
SCHEDULE = _MODS["schedule"]
ENTRY = _MODS["entry_recovery"]
PRODUCE = _MODS["produce"]


def _load_reco_module(*, stub_numpy: bool = False):
    suffix = "stub_np" if stub_numpy else "real_np"
    package = f"hif_reco_settlement_reco_{suffix}"
    action = types.ModuleType(f"{package}.action.produce")
    action.ProduceHIF__ProduceCardsAuto = NS(
        TURN_COUNT_ROI=[34, 68, 56, 44],
        TURN_COUNT_WIDE_ROI=[14, 64, 88, 64],
        TURN_COUNT_EXPECTED=r"\d{1,2}",
    )
    action.ProduceHIF__ProduceHIFConsultAuto = MagicMock(name="ProduceHIF__ProduceHIFConsultAuto")
    action.ProduceHIF__ProduceHIFLessonAuto = SCHEDULE.ProduceHIF__ProduceHIFLessonAuto
    action.ProduceHIF__ProduceHIFOptionAuto = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto
    action.ProduceHIF__ProduceHIFRestAuto = SCHEDULE.ProduceHIF__ProduceHIFRestAuto
    action.ProduceHIF__ProduceHIFTrainAuto = SCHEDULE.ProduceHIF__ProduceHIFTrainAuto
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


def _textured_dark_frame(seed: int = 20261229) -> np.ndarray:
    rng = np.random.default_rng(seed)
    frame = rng.integers(20, 100, size=(1280, 720, 3), dtype=np.uint8)
    frame[:, :, 0] = np.clip(frame[:, :, 0].astype(np.int16) + 45, 0, 255).astype(np.uint8)
    return frame


def _paste_choose_template(tpl_name: str, *, scale: tuple[float, float, float] = (1.0, 1.0, 1.0)) -> np.ndarray:
    frame = _textured_dark_frame()
    raw = cv2.imdecode(
        np.frombuffer((CONTENT_ROOT / "resource/base/image/produce" / tpl_name).read_bytes(), np.uint8),
        cv2.IMREAD_UNCHANGED,
    )
    bgr = raw[:, :, :3]
    h, w = bgr.shape[:2]
    green_mask = (bgr[:, :, 0] == 0) & (bgr[:, :, 1] == 255) & (bgr[:, :, 2] == 0)
    scaled = np.clip(bgr.astype(np.float32) * np.array(scale, dtype=np.float32), 0, 255).astype(np.uint8)
    bg = frame[660:660 + h, 53:53 + w].copy()
    frame[660:660 + h, 53:53 + w] = np.where(green_mask[:, :, None], bg, scaled)
    return frame


def _roi_intersects(box, roi) -> bool:
    bx, by, bw, bh = box
    rx, ry, rw, rh = roi
    return not (bx + bw <= rx or rx + rw <= bx or by + bh <= ry or ry + rh <= by)


def _ocr_match_entries(entries, roi, expected):
    hits = []
    for text, box, score in entries:
        if not _roi_intersects(box, roi):
            continue
        if expected and not re.search(expected, text):
            continue
        hits.append(NS(text=text, box=list(box), score=score))
    return NS(hit=bool(hits), filtered_results=hits, best_result=(hits[0] if hits else None))


class GenericOptionsPrefilterUpgradeTest(unittest.TestCase):
    def setUp(self):
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None

    def tearDown(self):
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None

    def test_prefilter_constants_and_all_four_choose_templates_pass_normal_and_dimmed(self):
        cls = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto
        self.assertEqual(cls.PREFILTER_MIN_BRIGHT, 120)
        self.assertEqual(cls.PREFILTER_MAX_PTP, 50)
        self.assertEqual(cls.PREFILTER_SPAN_X, (65, 655))
        self.assertEqual(cls.PREFILTER_END_WIDTH, 60)
        self.assertAlmostEqual(cls.PREFILTER_ROW_RATIO, 0.70)
        self.assertEqual(cls.PREFILTER_MIN_ROWS, 12)

        reco = cls()
        for tpl_name in ("choose_null.png", "choose_Vo.png", "choose_Da.png", "choose_Vi.png"):
            for label, scale in (
                ("1.0x", (1.0, 1.0, 1.0)),
                ("0.72x_gray", (0.72, 0.72, 0.72)),
                ("0.72x_purple", (0.78, 0.72, 0.76)),
            ):
                with self.subTest(tpl=tpl_name, scale=label):
                    frame = _paste_choose_template(tpl_name, scale=scale)
                    self.assertTrue(cls._may_have_option_bars(frame, []))
                    calls = []

                    def run_rec(node, _img, pipeline_override=None):
                        param = pipeline_override[node]
                        calls.append(param["recognition"])
                        if param["recognition"] == "TemplateMatch":
                            return NS(hit=True, filtered_results=[NS(box=[53, 660, 614, 80], score=0.95)])
                        return NS(hit=False, filtered_results=[])

                    res = reco.analyze(NS(run_recognition=run_rec), NS(image=frame))
                    self.assertEqual(res.box, [53, 660, 614, 80])
                    self.assertIn("TemplateMatch", calls)

    def test_prefilter_rejects_partial_width_and_staggered_non_option_cutscenes(self):
        reco = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto()
        negatives = {}

        # 1) 居中 400px 亮白卡面/浮层（旧 30% 规则会穿透，新双端规则必拦截）
        f_center = _textured_dark_frame(1)
        f_center[660:940, 160:560] = (240, 240, 240)
        negatives["center_400px_card"] = f_center

        # 2) 仅左半亮窗（缺右端 x∈[595:655]）
        f_left = _textured_dark_frame(2)
        f_left[660:940, 50:380] = (240, 240, 240)
        negatives["left_only_330px"] = f_left

        # 3) 仅右半白衣（缺左端 x∈[65:125]）
        f_right = _textured_dark_frame(3)
        f_right[660:940, 340:670] = (240, 240, 240)
        negatives["right_only_330px"] = f_right

        # 4) 两端亮但中段暗（通栏 x∈[65:655] 不足 70%）
        f_ends_only = _textured_dark_frame(4)
        f_ends_only[660:940, 65:125] = (240, 240, 240)
        f_ends_only[660:940, 595:655] = (240, 240, 240)
        negatives["ends_only_dark_middle"] = f_ends_only

        # 5) 错行两端亮（不同横行，不满足“同横行”双端要求）
        f_staggered = _textured_dark_frame(5)
        f_staggered[660:700, 65:580] = (240, 240, 240)
        f_staggered[720:760, 140:655] = (240, 240, 240)
        negatives["staggered_rows"] = f_staggered

        # 6) 亮度 119（低于 120）或色差 ptp=51（高于 50）或仅 11 行（低于 12）
        f_dim = _textured_dark_frame(6)
        f_dim[700:720, 65:655] = (119, 119, 119)
        negatives["below_min_bright_119"] = f_dim

        f_saturated = _textured_dark_frame(7)
        f_saturated[700:720, 65:655] = (120, 140, 171)  # ptp=51 > 50
        negatives["above_max_ptp_51"] = f_saturated

        f_short = _textured_dark_frame(8)
        f_short[700:711, 65:655] = (120, 120, 120)  # 11 rows < 12
        negatives["only_11_rows"] = f_short

        for case_name, frame in negatives.items():
            with self.subTest(case=case_name):
                calls = []
                ctx = NS(run_recognition=lambda node, *_a, **_k: calls.append(node) or NS(hit=True))
                self.assertIsNone(reco.analyze(ctx, NS(image=frame)).box)
                self.assertEqual(calls, [])

        # 精确边界通过：min=120, ptp=50, 恰好 12 行通栏
        f_exact = _textured_dark_frame(9)
        f_exact[700:712, 65:655] = (120, 145, 170)
        self.assertTrue(RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto._may_have_option_bars(f_exact, []))

    def test_prefilter_safe_passthrough_for_non_720p_stub_uniform_and_orange(self):
        cls = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto
        self.assertFalse(cls._may_have_option_bars(np.zeros((720, 1280, 3), dtype=np.uint8), []))
        self.assertFalse(cls._may_have_option_bars(np.zeros((1280, 720, 3), dtype=np.uint8), []))
        self.assertTrue(cls._may_have_option_bars(np.zeros((320, 180, 3), dtype=np.uint8), []))
        self.assertTrue(cls._may_have_option_bars(np.full((1280, 720, 3), 50, dtype=np.uint8), []))
        self.assertTrue(cls._may_have_option_bars(_textured_dark_frame(), [[52, 660, 616, 80]]))
        self.assertTrue(
            STUB_RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto._may_have_option_bars(
                NS(shape=(1280, 720, 3)), []
            )
        )


class MidOverlayMergedBottomOcrTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def tearDown(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def test_merged_bottom_roi_geometry_and_two_ocr_miss_and_dialogue_budget(self):
        reco = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        self.assertEqual(reco.BOTTOM_OVERLAY_ROI, [31, 894, 639, 331])
        self.assertTrue(reco._roi_contains_roi(reco.BOTTOM_OVERLAY_ROI, reco.DIALOGUE_SPEAKER_ROI))
        self.assertTrue(reco._roi_contains_roi(reco.BOTTOM_OVERLAY_ROI, reco.DIALOGUE_LINE_ROI))
        for _label, roi, _pattern in reco.OVERLAY_CHECKS[1:]:
            self.assertTrue(reco._roi_contains_roi(reco.BOTTOM_OVERLAY_ROI, roi))

        frame = np.full((1280, 720, 3), 128, dtype=np.uint8)

        # 1) 空扫帧仅跑 2 次 OCR（顶部スター性獲得 + 合并底部 [31,894,639,331]），不再单独扫 DIALOGUE_SPEAKER_ROI
        miss_rois = []

        def miss_rec(_node, _img, pipeline_override=None):
            miss_rois.append(list(pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"]))
            return NS(hit=False, filtered_results=[])

        self.assertIsNone(reco.analyze(NS(run_recognition=miss_rec), NS(image=frame)).box)
        self.assertEqual(miss_rois, [[80, 320, 560, 170], [31, 894, 639, 331]])

        # 2) 支援尾句命中时，说话人与台词均复用同一次底部合并 OCR（绝不再触发 DIALOGUE_SPEAKER_ROI / DIALOGUE_LINE_ROI 二次 OCR）
        dialogue_rois = []
        dialogue_entries = [
            ("あさり先生", [52, 916, 120, 32], 0.97),
            ("お疲れさま、よく頑張ったわね！", [72, 986, 360, 32], 0.96),
        ]

        def dialogue_rec(node, _img, pipeline_override=None):
            if node in reco.DIALOGUE_YIELD_NODES:
                return NS(hit=False)
            param = pipeline_override[node]
            dialogue_rois.append(list(param["roi"]))
            return _ocr_match_entries(dialogue_entries, param["roi"], param.get("expected"))

        res = reco.analyze(NS(run_recognition=dialogue_rec), NS(image=frame))
        self.assertEqual(res.box, reco.SAFE_TAP_BOX)
        self.assertNotIn(list(reco.DIALOGUE_SPEAKER_ROI), dialogue_rois)
        self.assertNotIn(list(reco.DIALOGUE_LINE_ROI), dialogue_rois)
        self.assertEqual(dialogue_rois[:2], [[80, 320, 560, 170], [31, 894, 639, 331]])

        # 3) 顶部スター性獲得命中时直接短路，不触发底部合并 OCR
        top_rois = []

        def top_rec(_node, _img, pipeline_override=None):
            param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            top_rois.append(list(param["roi"]))
            return _ocr_match_entries([("スター性獲得", [220, 380, 260, 50], 0.98)], param["roi"], param.get("expected"))

        self.assertEqual(reco.analyze(NS(run_recognition=top_rec), NS(image=frame)).box, reco.SAFE_TAP_BOX)
        self.assertNotIn(list(reco.BOTTOM_OVERLAY_ROI), top_rois)

    def test_merged_bottom_ocr_exact_box_disambiguation_guards_and_yield_semantics(self):
        reco = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        frame = np.full((1280, 720, 3), 128, dtype=np.uint8)

        def run_entries(entries, *, yield_node: str | None = None):
            def _fn(node, _img, pipeline_override=None):
                if node in reco.DIALOGUE_YIELD_NODES:
                    return NS(hit=(node == yield_node))
                param = pipeline_override[node]
                return _ocr_match_entries(entries, param["roi"], param.get("expected"))

            return reco.analyze(NS(run_recognition=_fn), NS(image=frame))

        # 1) 偏离各精确子 ROI（含落在左扩 [31..65] 边界内）的浮层文案必须严格拒绝
        self.assertIsNone(run_entries([("タップして次へ", [80, 960, 180, 34], 0.97)]).box)
        self.assertIsNone(run_entries([("静かな意志を強化しました", [240, 1165, 220, 36], 0.97)]).box)
        self.assertIsNone(run_entries([("山札にあるスキルカードが22枚になるよう", [120, 1150, 420, 36], 0.97)]).box)
        self.assertIsNone(run_entries([("を強化しました", [35, 960, 24, 30], 0.97)]).box)

        # 2) 右侧（超出 DIALOGUE_SPEAKER_ROI）的同名干扰不误判为说话人，也不破坏左侧合法说话人唯一性
        self.assertIsNone(
            run_entries([
                ("咲季", [400, 916, 60, 32], 0.97),
                ("お疲れさま、よく頑張ったわね！", [72, 986, 360, 32], 0.96),
            ]).box
        )
        self.assertEqual(
            run_entries([
                ("あさり先生", [52, 916, 120, 32], 0.97),
                ("咲季", [400, 916, 60, 32], 0.97),
                ("お疲れさま、よく頑張ったわね！", [72, 986, 360, 32], 0.96),
            ]).box,
            reco.SAFE_TAP_BOX,
        )

        # 3) 说话人框内出现两个已知角色名 -> 拒判；低置信度 -> 拒判；对白礼让 ProduceSkip 仍生效
        self.assertIsNone(
            run_entries([
                ("咲季", [52, 910, 60, 24], 0.97),
                ("手毬", [52, 945, 60, 24], 0.97),
                ("お疲れさま、よく頑張ったわね！", [72, 986, 360, 32], 0.96),
            ]).box
        )
        self.assertIsNone(
            run_entries([
                ("あさり先生", [52, 916, 120, 32], 0.85),
                ("お疲れさま、よく頑張ったわね！", [72, 986, 360, 32], 0.96),
            ]).box
        )
        self.assertIsNone(
            run_entries(
                [
                    ("あさり先生", [52, 916, 120, 32], 0.97),
                    ("お疲れさま、よく頑張ったわね！", [72, 986, 360, 32], 0.96),
                ],
                yield_node="ProduceHIF__ProduceSkip",
            ).box
        )

        # 4) 所有禁用上下文（戻す/廃棄確認/结算/换卡/商店）继续严格排斥
        base_overlay = ("成就を強化しました", [140, 960, 340, 40], 0.97)
        for guard_name, guard_entry in (
            ("revert_bottom_left", ("戻す", [120, 1120, 90, 40], 0.98)),
            ("discard_confirm", ("廃棄確認", [240, 560, 180, 44], 0.99)),
            ("settlement_tap", ("TAPで次へ", [240, 1160, 200, 40], 0.98)),
            ("final_rating_title", ("最終プロデュース評価", [140, 180, 420, 50], 0.98)),
            ("swap_bottom", ("再抽選", [100, 1070, 120, 40], 0.98)),
            ("swap_header", ("チェンジ", [40, 40, 140, 40], 0.98)),
            ("shop_header", ("相談", [40, 40, 100, 40], 0.98)),
            ("shop_detail", ("Pポイントと交換", [100, 270, 280, 40], 0.98)),
            ("shop_end", ("終了", [580, 1070, 100, 40], 0.98)),
        ):
            with self.subTest(guard=guard_name):
                self.assertIsNone(run_entries([base_overlay, guard_entry]).box)

        # 5) 右上角戻す不触发底左禁区；直接调 _match_support_dialogue 不传 bottom_hits 保持兼容
        self.assertEqual(
            run_entries([base_overlay, ("戻す", [540, 452, 57, 34], 0.98)]).box,
            reco.SAFE_TAP_BOX,
        )
        direct_ctx = NS(
            run_recognition=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                [
                    ("花海咲季", [52, 916, 120, 32], 0.97),
                    ("まだまだいけるわよ！", [72, 986, 300, 32], 0.96),
                ],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
            )
        )
        self.assertEqual(reco._match_support_dialogue(direct_ctx, frame), "支援尾句对白(花海咲季)")


class RecordHistoryClick1RefreshTest(unittest.TestCase):
    def setUp(self):
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        PRODUCE._hif_recovery.reset(None)
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_override = ENTRY._HISTORY_ROOT_OVERRIDE
        ENTRY._HISTORY_ROOT_OVERRIDE = Path(self._tmp.name)

    def tearDown(self):
        ENTRY._HISTORY_ROOT_OVERRIDE = self._orig_override
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        PRODUCE._hif_recovery.reset(None)
        self._tmp.cleanup()

    def test_precapture_and_settlement_paths_clear_click_1_hit_count(self):
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        cleared: list[str] = []
        clicks: list[tuple[int, int]] = []

        def run_rec(node, _img, pipeline_override=None):
            roi = pipeline_override[node]["roi"]
            if roi == ENTRY._FINAL_EVAL_HEADING_ROI:
                return NS(hit=True, filtered_results=[NS(text="最終プロデュース評価", box=[160, 165, 400, 42], score=0.98)])
            if roi == [175, 800, 370, 115]:
                return NS(hit=True, filtered_results=[NS(text="23,319", box=[260, 835, 200, 56], score=0.99)])
            if roi == [165, 310, 390, 420]:
                return NS(hit=True, filtered_results=[NS(text="SSS+", box=[250, 440, 200, 120], score=0.97)])
            return NS(hit=False, filtered_results=[])

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda _n: {},
            run_recognition=run_rec,
            clear_hit_count=cleared.append,
        )
        action = ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto()

        with patch.object(COMMON.time, "sleep", return_value=None):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=9501))
            )

            # 1) 三个终评预采节点全部清零 Click_1
            for rating_node in (
                "ProduceHIF__ProduceHIFFinalRatingFlag",
                "ProduceHIF__ProduceHIFDefeatFinalRatingFlag",
                "ProduceHIF__ProduceHIFEndFinalRatingFlag",
            ):
                with self.subTest(rating_node=rating_node):
                    cleared.clear()
                    self.assertTrue(
                        action.run(
                            ctx,
                            NS(node_name=rating_node, task_detail=NS(task_id=9501), box=[120, 560, 480, 200]),
                        )
                    )
                    self.assertEqual(cleared, ["ProduceHIF__Click_1"])

            # 2) 完结写战绩节点清零 Click_1
            cleared.clear()
            self.assertTrue(
                action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFFinishedFlag", task_detail=NS(task_id=9501)))
            )
            self.assertEqual(cleared, ["ProduceHIF__Click_1"])
            self.assertTrue(ENTRY.get_active_run().finalized)

            # 3) 已 finalized 后经回主页幂等重入同样清零 Click_1，不重复落盘
            cleared.clear()
            self.assertTrue(
                action.run(ctx, NS(node_name="ProduceHIF__ProduceBackHome", task_detail=NS(task_id=9501)))
            )
            self.assertEqual(cleared, ["ProduceHIF__Click_1"])

        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["final_score"], 23319)
        self.assertEqual(loaded[0]["rank"], "SSS+")

    def test_precapture_stopping_during_retry_never_clears_click_1_or_clicks(self):
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        cleared: list[str] = []
        clicks: list[tuple[int, int]] = []
        tasker = NS(
            stopping=False,
            controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
            ),
        )
        ctx = NS(
            tasker=tasker,
            get_node_data=lambda _n: {},
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            clear_hit_count=cleared.append,
        )

        def stop_on_wait(_ctx, _sec, *_a, **_k):
            tasker.stopping = True
            return False

        with patch.object(COMMON, "wait_running", side_effect=stop_on_wait), \
                patch.object(COMMON.time, "sleep", return_value=None):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=9502))
            )
            ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=9502))
            )
            cleared.clear()
            self.assertFalse(
                ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                    ctx,
                    NS(
                        node_name="ProduceHIF__ProduceHIFFinalRatingFlag",
                        task_detail=NS(task_id=9502),
                        box=[120, 560, 480, 200],
                    ),
                )
            )
        self.assertEqual(cleared, [])
        self.assertEqual(clicks, [])


class LoopResetCrossTaskStoppedHistoryTest(unittest.TestCase):
    def setUp(self):
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        PRODUCE._hif_recovery.reset(None)
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_override = ENTRY._HISTORY_ROOT_OVERRIDE
        ENTRY._HISTORY_ROOT_OVERRIDE = Path(self._tmp.name)

    def tearDown(self):
        ENTRY._HISTORY_ROOT_OVERRIDE = self._orig_override
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        PRODUCE._hif_recovery.reset(None)
        self._tmp.cleanup()

    @staticmethod
    def _make_ctx(
        *,
        profession_hit: int = 2,
        loop_max_hit: int = 3,
        defeat_policy: int = 1,
        progress_calls: list | None = None,
        next_overrides: list | None = None,
    ):
        node_map = {
            "ProduceHIF__ProduceHIFProfessionFlag": {"max_hit": profession_hit},
            "ProduceHIF__ProduceLoop": {"max_hit": loop_max_hit},
            "ProduceHIF__ProduceHIFFinalDefeatPolicyFlag": {"max_hit": defeat_policy},
        }
        p_calls = progress_calls if progress_calls is not None else []
        n_overrides = next_overrides if next_overrides is not None else []
        return NS(
            tasker=NS(stopping=False),
            get_node_data=lambda name: node_map.get(name, {}),
            clear_hit_count=lambda _n: None,
            run_task=lambda node, override=None: p_calls.append((node, override)),
            override_next=lambda node, nxt: n_overrides.append((node, nxt)),
        )

    def test_cross_task_id_watchdog_kill_records_stopped_without_decrementing_progress(self):
        progress_calls: list = []
        next_overrides: list = []

        # Session 1 (task_id=200000001, 好调) 进正式培育后在纯管线 Click 节点被看门狗强停（未 finalized）
        ctx1 = self._make_ctx(
            profession_hit=1,
            loop_max_hit=3,
            defeat_policy=1,
            progress_calls=progress_calls,
            next_overrides=next_overrides,
        )
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
            ctx1, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=200000001))
        )
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(
            ctx1, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=200000001))
        )
        run1 = ENTRY.get_active_run()
        run1_id = run1.run_id
        run1.record_exam1_score(712000).increment_exam1_retries(1).record_event("drink_buy", "初星黒酢")
        # 即便旧局曾记过 exam2_fail，跨 task_id 新局也绝不应被旧局败退策略截停
        run1.set_outcome("exam2_fail")

        # Session 2 (task_id=200002003, 集中) 启动
        ctx2 = self._make_ctx(
            profession_hit=2,
            loop_max_hit=3,
            defeat_policy=1,
            progress_calls=progress_calls,
            next_overrides=next_overrides,
        )
        self.assertTrue(
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx2, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=200002003))
            )
        )

        # 1) 旧局以 outcome="stopped" 落盘，完整保留旧局职业与字段
        self.assertTrue(run1.finalized)
        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["run_id"], run1_id)
        self.assertEqual(loaded[0]["profession"], "好调")
        self.assertEqual(loaded[0]["outcome"], "stopped")
        self.assertEqual(loaded[0]["exam1_score"], 712000)
        self.assertEqual(loaded[0]["exam1_retries"], 1)
        self.assertEqual(loaded[0]["events"], [{"kind": "drink_buy", "detail": "初星黒酢"}])

        # 2) 绝不扣减 HIF培育次数 进度，绝不误覆写新任务的 DefeatStop
        self.assertEqual(progress_calls, [])
        self.assertEqual(ENTRY.get_round_progress_state().completed, 0)
        self.assertEqual(next_overrides, [])

        # 3) 新局干净初始化（尚未进入正式培育）
        run2 = ENTRY.get_active_run()
        self.assertIsNot(run2, run1)
        self.assertEqual(run2.task_id, 200002003)
        self.assertEqual(run2.profession, "集中")
        self.assertFalse(run2.finalized)
        self.assertFalse(ENTRY._active_run_entered_gameplay)

        # 4) Session 2 未进培育就被外部中止、Session 3 启动 -> 绝不补录空 stopped 脏记录
        ctx3 = self._make_ctx(profession_hit=5, loop_max_hit=3, progress_calls=progress_calls)
        self.assertTrue(
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx3, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=200002004))
            )
        )
        self.assertEqual(len(run_history.load_run_history(root=Path(self._tmp.name))), 1)
        self.assertEqual(progress_calls, [])

    def test_cross_task_id_preserves_checkpointed_final_eval_and_skips_finalized_run(self):
        progress_calls: list = []
        ctx1 = self._make_ctx(profession_hit=2, loop_max_hit=2, progress_calls=progress_calls)
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
            ctx1, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=200000010))
        )
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(
            ctx1, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=200000010))
        )
        run1 = ENTRY.get_active_run()
        run1_id = run1.run_id
        run1.set_final_evaluation(final_score=23319, rank="SSS+")
        run1.save_checkpoint(outcome="win", root=Path(self._tmp.name))
        self.assertTrue(run1.checkpoint_saved)
        self.assertFalse(run1.finalized)

        # 若在预采终评后、完结落盘前被看门狗中止，新 task_id 启动不得把已预采的 win 覆盖成 stopped，且不扣次
        ctx2 = self._make_ctx(profession_hit=2, loop_max_hit=2, progress_calls=progress_calls)
        self.assertTrue(
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx2, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=200000011))
            )
        )
        self.assertTrue(run1.finalized)
        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["run_id"], run1_id)
        self.assertEqual(loaded[0]["outcome"], "win")
        self.assertEqual(loaded[0]["rank"], "SSS+")
        self.assertEqual(loaded[0]["final_score"], 23319)
        self.assertEqual(progress_calls, [])

        # 已正常 finalized 的旧局切新 task_id 不重复落盘
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(
            ctx2, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=200000011))
        )
        ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
            ctx2, NS(node_name="ProduceHIF__ProduceBackHome", task_detail=NS(task_id=200000011))
        )
        self.assertEqual(len(run_history.load_run_history(root=Path(self._tmp.name))), 2)
        ctx3 = self._make_ctx(profession_hit=2, loop_max_hit=2, progress_calls=progress_calls)
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
            ctx3, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=200000012))
        )
        self.assertEqual(len(run_history.load_run_history(root=Path(self._tmp.name))), 2)

    def test_cross_task_id_flush_failure_does_not_block_new_run_and_same_task_contract_intact(self):
        progress_calls: list = []
        next_overrides: list = []
        ctx = self._make_ctx(
            profession_hit=2,
            loop_max_hit=3,
            defeat_policy=1,
            progress_calls=progress_calls,
            next_overrides=next_overrides,
        )

        # 1) 跨 task_id 落盘抛 I/O 异常时仍安全开新局不阻断启动
        ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
            ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=200000020))
        )
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(
            ctx, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=200000020))
        )
        with patch.object(ENTRY.run_history.RunRecordBuilder, "flush", side_effect=OSError("disk full")):
            self.assertTrue(
                ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                    ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=200000021))
                )
            )
        self.assertEqual(ENTRY.get_active_run().task_id, 200000021)
        self.assertFalse(ENTRY._active_run_entered_gameplay)

        # 2) 同 task_id 兜底收口（含 exam2_fail 停止覆盖与进度上报）契约完全不变
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto().run(
            ctx, NS(node_name="ProduceHIF__ProduceEntryHIF", task_detail=NS(task_id=200000021))
        )
        ENTRY.get_active_run().set_outcome("exam2_fail")
        self.assertTrue(
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=200000021))
            )
        )
        self.assertEqual(next_overrides, [("ProduceHIF__ProduceLoop", ["ProduceHIF__ProduceHIFFinalDefeatStop"])])
        self.assertEqual(len(progress_calls), 1)
        loaded = run_history.load_run_history(root=Path(self._tmp.name))
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["outcome"], "exam2_fail")


if __name__ == "__main__":
    unittest.main()
