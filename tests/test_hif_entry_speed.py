"""HIF 入口扫链提速（P0-A / P0-B Tier-1&2）与 P1-7 调度/ROI 收口专项回归测试。"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from test_hif_behavior import STUB_MODULES, hif_patch, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
SCHEDULE = _MODS["schedule"]
SHOP = _MODS["shop"]
DECK = _MODS["deck"]
ENTRY = _MODS["entry_recovery"]
PRODUCE = _MODS["produce"]


def _load_reco_module(*, stub_numpy: bool = False):
    suffix = "stub_np" if stub_numpy else "real_np"
    package = f"hif_reco_entry_speed_{suffix}"
    action = types.ModuleType(f"{package}.action.produce")
    action.ProduceHIF__ProduceCardsAuto = NS(
        TURN_COUNT_ROI=[34, 68, 56, 44],
        TURN_COUNT_WIDE_ROI=[14, 64, 88, 64],
        TURN_COUNT_EXPECTED=r"\d{1,2}",
    )
    action.ProduceHIF__ProduceHIFConsultAuto = SHOP.ProduceHIF__ProduceHIFConsultAuto
    action.ProduceHIF__ProduceHIFLessonAuto = SCHEDULE.ProduceHIF__ProduceHIFLessonAuto
    action.ProduceHIF__ProduceHIFOptionAuto = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto
    action.ProduceHIF__ProduceHIFRestAuto = SCHEDULE.ProduceHIF__ProduceHIFRestAuto
    action.ProduceHIF__ProduceHIFTrainAuto = SCHEDULE.ProduceHIF__ProduceHIFTrainAuto
    action.ProduceHIF__ProduceHIFSupplyCardAuto = DECK.ProduceHIF__ProduceHIFSupplyCardAuto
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


def _textured_dark_frame() -> np.ndarray:
    """构造非选项页纹理暗色帧（无亮中性水平边框、无橙条、非均匀单色）。"""
    rng = np.random.default_rng(20261229)
    frame = rng.integers(20, 110, size=(1280, 720, 3), dtype=np.uint8)
    frame[:, :, 0] = np.clip(frame[:, :, 0].astype(np.int16) + 55, 0, 255).astype(np.uint8)
    return frame


def _make_fake_maa_context(run_rec_fn):
    """构造 __module__='maa.context' 的轻量上下文桩，模拟 AgentServer 跨回调新包装器。"""
    cls = type(
        "Context",
        (),
        {"__module__": "maa.context", "run_recognition": staticmethod(run_rec_fn)},
    )
    return cls()


class PipelineContractsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif = json.loads((CONTENT_ROOT / "resource/base/pipeline/HIF.json").read_text(encoding="utf-8"))

    def test_tier1_roi_tightening_and_sp_reward_freeze_contracts(self):
        # B2
        self.assertEqual(self.hif["ProduceHIF__ProduceNext"]["recognition"]["param"]["roi"], [0, 960, 720, 320])

        # B5: 收紧 ProduceHIFButton ROI 并保留 10 模板及 skip_confirm.png: 0.9 契约（经自定义轻预筛包装）
        btn_rec = self.hif["ProduceHIF__ProduceHIFButton"]["recognition"]
        self.assertEqual(btn_rec["type"], "Custom")
        self.assertEqual(btn_rec["param"]["custom_recognition"], "ProduceHIF__ProduceHIFButtonAuto")
        btn_param = btn_rec["param"]["custom_recognition_param"]
        self.assertEqual(btn_param["roi"], [0, 960, 720, 320])
        self.assertEqual(len(btn_param["template"]), 10)
        self.assertEqual(len(btn_param["threshold"]), 10)
        skip_idx = btn_param["template"].index("hif/produce/skip_confirm.png")
        self.assertAlmostEqual(btn_param["threshold"][skip_idx], 0.9)

        # B6: 补全 5 处全屏 TemplateMatch ROI
        expected_rois = {
            "ProduceHIF__ProduceHIFMainScreenRecord": [180, 900, 360, 200],
            "ProduceHIF__ProduceHIFMainScreenFlag": [180, 900, 360, 200],
            "ProduceHIF__ProduceContinue": [150, 880, 420, 260],
            "ProduceHIF__ProduceSkipChatFlag": [80, 320, 560, 620],
            "ProduceHIF__ProduceRecognitionUncheckedMark": [0, 260, 720, 900],
        }
        for node_name, roi in expected_rois.items():
            with self.subTest(node=node_name):
                self.assertEqual(self.hif[node_name]["recognition"]["param"]["roi"], roi)

        # 实机粒子闪烁会导致 pre_wait_freezes 空转，保持无 pre_wait_freezes
        sp_node = self.hif["ProduceHIF__ProduceHIFSPRewardFlag"]
        self.assertEqual(sp_node["recognition"]["type"], "OCR")
        self.assertNotIn("pre_wait_freezes", sp_node)

    def test_tier2_and_batch_wrappers_and_forbidden_untouched_nodes(self):
        expected_and_nodes = {
            "ProduceHIF__ProduceHIFSupplyCardFlag": (
                [0, 0, 200, 100],
                "差し入れ",
                "ProduceHIF__ProduceHIFSupplyCardFlagAuto",
            ),
            "ProduceHIF__ProduceHIFCloseCardDetail": (
                RECO._CARD_DETAIL_ROI,
                RECO._CARD_DETAIL_EXPECTED,
                "ProduceHIF__ProduceHIFCardDetailFlagAuto",
            ),
            "ProduceHIF__ProduceHIFConsultShopFlag": (
                SHOP.ProduceHIF__ProduceHIFConsultAuto.SHOP_TITLE_ROI,
                SHOP.ProduceHIF__ProduceHIFConsultAuto.SHOP_TITLE_EXPECTED,
                "ProduceHIF__ProduceHIFConsultShopFlagAuto",
            ),
            "ProduceHIF__ProduceHIFCardGetFlag": (
                RECO.ProduceHIF__ProduceHIFCardGetFlagAuto.PROMPT_ROI,
                RECO.ProduceHIF__ProduceHIFCardGetFlagAuto.PROMPT_EXPECTED,
                "ProduceHIF__ProduceHIFCardGetFlagAuto",
            ),
            "ProduceHIF__ProduceHIFOptionFlag": (
                RECO.ProduceHIF__ProduceHIFOptionFlagAuto.OPTION_ROI,
                RECO.ProduceHIF__ProduceHIFOptionFlagAuto.OPTION_EXPECTED,
                "ProduceHIF__ProduceHIFOptionFlagAuto",
            ),
        }
        for node_name, (roi, expected, custom_name) in expected_and_nodes.items():
            with self.subTest(node=node_name):
                rec = self.hif[node_name]["recognition"]
                self.assertEqual(rec["type"], "And")
                param = rec["param"]
                self.assertEqual(param["box_index"], 1)
                self.assertEqual(len(param["all_of"]), 2)
                self.assertEqual(param["all_of"][0], {"recognition": "OCR", "roi": roi, "expected": expected})
                self.assertEqual(
                    param["all_of"][1],
                    {"recognition": "Custom", "custom_recognition": custom_name},
                )

        # 相谈锚点正则必须命中全部简繁日文标题
        consult_pat = self.hif["ProduceHIF__ProduceHIFConsultShopFlag"]["recognition"]["param"]["all_of"][0]["expected"]
        for sample in ("相談", "相谈", "相談中"):
            self.assertIsNotNone(re.search(consult_pat, sample), sample)

        # 严禁改动的 4 个保命/强契约节点结构保持原样
        self.assertEqual(self.hif["ProduceHIF__ProduceChangeResult"]["recognition"]["type"], "Custom")
        self.assertEqual(self.hif["ProduceHIF__ProduceHIFFinalRatingFlag"]["recognition"]["type"], "Custom")
        self.assertEqual(self.hif["ProduceHIF__ProduceNetworkRetry"]["recognition"], "And")
        self.assertEqual(self.hif["ProduceHIF__DateRecover"]["recognition"], "Or")


class SupplyCardFlagAutoTest(unittest.TestCase):
    def setUp(self):
        DECK.ProduceHIF__ProduceHIFSupplyCardAuto._card_received_task_id = None
        DECK.ProduceHIF__ProduceHIFSupplyCardAuto._card_received_until = 0.0

    def tearDown(self):
        DECK.ProduceHIF__ProduceHIFSupplyCardAuto._card_received_task_id = None
        DECK.ProduceHIF__ProduceHIFSupplyCardAuto._card_received_until = 0.0

    @staticmethod
    def _ctx(entries):
        return NS(
            run_recognition=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                entries,
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
            )
        )

    def test_supply_flag_yields_on_settlement_overlay_during_guard_and_retries_on_swallowed_click(self):
        reco = RECO.ProduceHIF__ProduceHIFSupplyCardFlagAuto()
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        header = ("差し入れ", [18, 22, 120, 42], 0.98)
        card_prompt = ("受け取るスキルカードを選んでください", [110, 595, 480, 40], 0.97)
        argv = NS(image=frame, task_detail=NS(task_id=401))

        # 1) 非保护窗内：仅页眉 差し入れ 即可命中
        self.assertEqual(reco.analyze(self._ctx([header]), argv).box, [18, 22, 120, 42])
        self.assertIsNone(reco.analyze(self._ctx([]), argv).box)
        self.assertIsNone(reco.analyze(self._ctx([header]), NS(image=None, task_detail=NS(task_id=401))).box)

        # 2) 同 task_id 领卡保护窗内：结算浮层仅留 差し入れ 页眉 -> 返回 None 让出推进
        DECK.ProduceHIF__ProduceHIFSupplyCardAuto._card_received_task_id = 401
        DECK.ProduceHIF__ProduceHIFSupplyCardAuto._card_received_until = 200.0
        with patch.object(RECO.time, "monotonic", return_value=150.0):
            self.assertIsNone(reco.analyze(self._ctx([header]), argv).box)
            # 3) 同保护窗内若仍停留在选卡页（受け取る 吞点击）-> 命中允许重试
            self.assertEqual(reco.analyze(self._ctx([header, card_prompt]), argv).box, [110, 595, 480, 40])
            # 4) 不同 task_id 不受保护窗阻挡
            other_argv = NS(image=frame, task_detail=NS(task_id=402))
            self.assertEqual(reco.analyze(self._ctx([header]), other_argv).box, [18, 22, 120, 42])

        # 5) 保护窗过期后恢复正常命中
        with patch.object(RECO.time, "monotonic", return_value=201.0):
            self.assertEqual(reco.analyze(self._ctx([header]), argv).box, [18, 22, 120, 42])

    def test_supply_flag_prefers_explicit_guard_helper_when_available(self):
        reco = RECO.ProduceHIF__ProduceHIFSupplyCardFlagAuto()
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        header = ("差し入れ", [18, 22, 120, 42], 0.98)
        argv = NS(image=frame, task_detail=NS(task_id=501))
        fake_cls = NS(is_card_received_guard_active=lambda tid: tid == 501)
        with patch.object(RECO, "ProduceHIF__ProduceHIFSupplyCardAuto", fake_cls):
            self.assertIsNone(reco.analyze(self._ctx([header]), argv).box)
            self.assertIsNotNone(reco.analyze(self._ctx([header]), NS(image=frame, task_detail=NS(task_id=502))).box)


class MidOverlayBatchOcrTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def test_miss_frame_merges_three_bottom_checks_into_single_ocr(self):
        reco = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        seen_rois = []

        def run_rec(_node, _img, pipeline_override=None):
            param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            seen_rois.append(list(param["roi"]))
            return NS(hit=False, filtered_results=[])

        res = reco.analyze(NS(run_recognition=run_rec), NS(image=np.full((1280, 720, 3), 128, dtype=np.uint8)))
        self.assertIsNone(res.box)
        self.assertEqual(
            seen_rois,
            [
                [80, 320, 560, 170],
                [31, 894, 639, 331],
            ],
        )

    def test_bottom_batch_enforces_exact_sub_roi_filtering(self):
        reco = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        frame = np.full((1280, 720, 3), 128, dtype=np.uint8)

        def run_entries(entries):
            ctx = NS(
                run_recognition=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                    entries,
                    pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                    pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
                )
            )
            return reco.analyze(ctx, NS(image=frame))

        # 落在大 ROI [60,900,600,325] 内但偏离各自精确子 ROI 的误文本必须拒绝
        self.assertIsNone(run_entries([("タップして次へ", [80, 960, 180, 34], 0.97)]).box)
        self.assertIsNone(run_entries([("静かな意志を強化しました", [240, 1165, 220, 36], 0.97)]).box)
        self.assertIsNone(run_entries([("山札にあるスキルカードが22枚になるよう", [120, 1150, 420, 36], 0.97)]).box)

        # 合法精确子 ROI 全部放行
        for text, box in (
            ("静かな意志を強化しました", [140, 960, 420, 46]),
            ("タップして次へ", [260, 1165, 200, 36]),
            ("山札にあるスキルカードが22枚になるよう", [100, 950, 520, 48]),
        ):
            with self.subTest(text=text):
                self.assertEqual(run_entries([(text, box, 0.97)]).box, reco.SAFE_TAP_BOX)


class GenericOptionsPrefilterTest(unittest.TestCase):
    def setUp(self):
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None

    def test_textured_non_option_frame_skips_template_match(self):
        reco = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto()
        frame = _textured_dark_frame()
        calls = []
        ctx = NS(run_recognition=lambda node, *_a, **_k: calls.append(node) or NS(hit=True))
        self.assertIsNone(reco.analyze(ctx, NS(image=frame)).box)
        self.assertEqual(calls, [])

    def test_real_option_templates_purple_tint_orange_uniform_and_stub_all_pass_prefilter(self):
        reco = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto()

        def check_calls_template(img, *, use_stub: bool = False):
            target = STUB_RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto() if use_stub else reco
            calls = []

            def run_rec(node, _img, pipeline_override=None):
                param = pipeline_override[node]
                calls.append(param["recognition"])
                if param["recognition"] == "TemplateMatch":
                    return NS(hit=True, filtered_results=[NS(box=[53, 660, 614, 80], score=0.95)])
                return NS(hit=False, filtered_results=[])

            res = target.analyze(NS(run_recognition=run_rec), NS(image=img))
            self.assertEqual(res.box, [53, 660, 614, 80])
            self.assertIn("TemplateMatch", calls)

        # 1) 4 张真实模板贴到纹理暗背景上全部通过预筛
        for tpl_name in ("choose_null.png", "choose_Vo.png", "choose_Da.png", "choose_Vi.png"):
            with self.subTest(tpl=tpl_name):
                frame = _textured_dark_frame()
                raw = cv2.imdecode(
                    np.frombuffer((CONTENT_ROOT / "resource/base/image/produce" / tpl_name).read_bytes(), np.uint8),
                    cv2.IMREAD_UNCHANGED,
                )
                bgr = raw[:, :, :3]
                h, w = bgr.shape[:2]
                frame[660:660 + h, 53:53 + w] = bgr
                check_calls_template(frame)

        # 2) 压暗紫蒙层选项条（min=185>=175, ptp=25<=50, 16行×600px）放行
        purple_frame = _textured_dark_frame()
        purple_frame[700:716, 60:660] = (210, 185, 195)
        check_calls_template(purple_frame)

        # 3) 含橙色已选条（无白边框）放行
        orange_frame = _textured_dark_frame()
        orange_frame[670:745, 52:668] = (40, 160, 250)
        check_calls_template(orange_frame)

        # 4) 均匀单色测试帧（min == max）放行
        check_calls_template(np.full((1280, 720, 3), 128, dtype=np.uint8))

        # 5) 桩 numpy / 非 720×1280 竖屏放行
        check_calls_template(NS(shape=(1280, 720, 3)), use_stub=True)
        check_calls_template(np.zeros((320, 180, 3), dtype=np.uint8))


class SameFrameCachesTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceHIFTrainFlagAuto._clear_day_counter_cache()
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        SCHEDULE.ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._clear_recognition_gate()
        SCHEDULE.ProduceHIF__ProduceHIFLessonAuto._recognition_gate_until = 0.0

    def tearDown(self):
        RECO.ProduceHIF__ProduceHIFTrainFlagAuto._clear_day_counter_cache()
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        SCHEDULE.ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._clear_recognition_gate()

    def test_day_counter_cache_dedups_lesson_train_rest_and_respects_pixel_ttl_and_context(self):
        frame = _textured_dark_frame()
        day_calls = []

        def make_ctx(day_text: str | None, *, maa_ctx: bool = False):
            def run_rec(_node, _img, pipeline_override=None):
                param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                if param["roi"] == RECO.ProduceHIF__ProduceHIFTrainFlagAuto.DAY_COUNTER_ROI:
                    day_calls.append(day_text)
                    if day_text:
                        return NS(hit=True, filtered_results=[NS(text=day_text, box=[80, 86, 56, 36])])
                return NS(hit=False, filtered_results=[])

            return _make_fake_maa_context(run_rec) if maa_ctx else NS(run_recognition=run_rec)

        clock = [100.0]
        with patch.object(RECO.time, "monotonic", side_effect=lambda: clock[0]):
            # 1) 同帧依次调 LessonFlag / TrainFlag / RestFlag，日期 OCR 仅执行 1 次
            ctx = make_ctx(None)
            argv = NS(image=frame, task_detail=NS(task_id=701))
            self.assertIsNone(RECO.ProduceHIF__ProduceHIFLessonFlagAuto().analyze(ctx, argv).box)
            self.assertIsNone(RECO.ProduceHIF__ProduceHIFTrainFlagAuto().analyze(ctx, argv).box)
            self.assertIsNone(RECO.ProduceHIF__ProduceHIFRestFlagAuto().analyze(ctx, argv).box)
            self.assertEqual(len(day_calls), 1)

            # 2) ROI 外改像素仍命中；ROI [80:130, 72:150] 内改 1px 立即失效重扫
            frame[500, 300] ^= 0xFF
            self.assertIsNone(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(ctx, frame))
            self.assertEqual(len(day_calls), 1)

            frame[90, 90, 0] ^= 0x01
            self.assertIsNone(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(ctx, frame))
            self.assertEqual(len(day_calls), 2)

            # 3) 超过 0.5s TTL 失效重扫
            clock[0] += 0.51
            self.assertIsNone(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(ctx, frame))
            self.assertEqual(len(day_calls), 3)

            # 4) 不同单测 stub context 不串缓存
            ctx_other = make_ctx("4日")
            self.assertEqual(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(ctx_other, frame), 4)
            self.assertEqual(len(day_calls), 4)

            # 5) 模拟 AgentServer 跨回调新 maa.context.Context 包装器仍能复用同帧缓存
            day_calls.clear()
            maa_ctx_1 = make_ctx("5日", maa_ctx=True)
            maa_ctx_2 = make_ctx("5日", maa_ctx=True)
            self.assertIsNot(maa_ctx_1, maa_ctx_2)
            self.assertEqual(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(maa_ctx_1, frame), 5)
            self.assertEqual(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(maa_ctx_2, frame), 5)
            self.assertEqual(len(day_calls), 1)

            # 6) 非 720×1280 或非 ndarray 帧不启用缓存
            day_calls.clear()
            stub_img = NS(shape=(1280, 720, 3))
            self.assertEqual(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(ctx_other, stub_img), 4)
            self.assertEqual(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(ctx_other, stub_img), 4)
            self.assertEqual(len(day_calls), 2)

            # 7) OCR 异常不写入缓存
            day_calls.clear()
            err_once = [True]

            def flaky_rec(_node, _img, pipeline_override=None):
                day_calls.append("call")
                if err_once[0]:
                    err_once[0] = False
                    raise RuntimeError("ipc glitch")
                return NS(hit=True, filtered_results=[NS(text="2日", box=[80, 86, 56, 36])])

            flaky_ctx = NS(run_recognition=flaky_rec)
            self.assertIsNone(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(flaky_ctx, frame))
            self.assertEqual(RECO.ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(flaky_ctx, frame), 2)
            self.assertEqual(len(day_calls), 2)

    def test_final_result_next_box_cache_dedups_victory_and_defeat_with_isolation(self):
        frame = _textured_dark_frame()
        vic = ENTRY.ProduceHIF__ProduceHIFFinalVictoryAuto()
        defeat = ENTRY.ProduceHIF__ProduceHIFFinalDefeatAuto()
        next_calls = []

        def make_ctx(*, next_hit: bool, heading_word: str = "敗退", log_y: int = 480, maa_ctx: bool = False):
            def run_rec(node, _img, pipeline_override=None):
                if node in ("ProduceHIF__ProduceHIFNextFlag", "ProduceHIF__ProduceNext"):
                    next_calls.append(node)
                    if next_hit and node == "ProduceHIF__ProduceHIFNextFlag":
                        return NS(hit=True, box=[240, 1100, 240, 70])
                    return NS(hit=False, box=None)
                roi = pipeline_override[node]["roi"]
                if roi == ENTRY._DEFEAT_HEADING_ROI:
                    return NS(
                        hit=True,
                        filtered_results=[
                            NS(text="現在順位", box=[20, 40, 120, 32], score=0.96),
                            NS(text=heading_word, box=[20, 110, 90, 44], score=0.98),
                        ],
                    )
                if roi == ENTRY._DEFEAT_SCORE_ROI:
                    return NS(hit=True, filtered_results=[NS(text="ログ", box=[560, log_y, 60, 36], score=0.98)])
                return NS(hit=False, filtered_results=[])

            if maa_ctx:
                return _make_fake_maa_context(run_rec)
            return NS(tasker=NS(stopping=False), run_recognition=run_rec)

        clock = [200.0]
        with patch.object(ENTRY.time, "monotonic", side_effect=lambda: clock[0]):
            # 1) 非结果页（next_box=None）：FinalDefeat 零开销复用 FinalVictory 的 None
            ctx_miss = make_ctx(next_hit=False)
            argv = NS(image=frame, task_detail=NS(task_id=801))
            self.assertIsNone(vic.analyze(ctx_miss, argv).box)
            self.assertEqual(next_calls, ["ProduceHIF__ProduceHIFNextFlag", "ProduceHIF__ProduceNext"])
            self.assertIsNone(defeat.analyze(ctx_miss, argv).box)
            self.assertEqual(len(next_calls), 2)

            # 2) 改底部 ROI 1px 或超 0.5s 失效重扫
            frame[1080, 360, 1] ^= 0x01
            self.assertIsNone(defeat.analyze(ctx_miss, argv).box)
            self.assertEqual(len(next_calls), 4)

            clock[0] += 0.51
            self.assertIsNone(defeat.analyze(ctx_miss, argv).box)
            self.assertEqual(len(next_calls), 6)

            # 3) 败退结果页：FinalVictory 命中次へ但标题不符，FinalDefeat 直接复用缓存的 next_box（返回副本）
            next_calls.clear()
            ctx_defeat = make_ctx(next_hit=True, heading_word="敗退", log_y=480)
            self.assertIsNone(vic.analyze(ctx_defeat, argv).box)
            self.assertEqual(next_calls, ["ProduceHIF__ProduceHIFNextFlag"])
            defeat_res = defeat.analyze(ctx_defeat, argv)
            self.assertEqual(defeat_res.box, [240, 1100, 240, 70])
            self.assertEqual(next_calls, ["ProduceHIF__ProduceHIFNextFlag"])
            defeat_res.box[0] = 999
            self.assertEqual(defeat.analyze(ctx_defeat, argv).box, [240, 1100, 240, 70])

            # 4) AgentServer 跨回调新 maa.context.Context：同 task_id 复用，不同 task_id 隔离
            next_calls.clear()
            maa_1 = make_ctx(next_hit=False, maa_ctx=True)
            maa_2 = make_ctx(next_hit=False, maa_ctx=True)
            self.assertIsNone(vic.analyze(maa_1, NS(image=frame, task_detail=NS(task_id=901))).box)
            self.assertIsNone(defeat.analyze(maa_2, NS(image=frame, task_detail=NS(task_id=901))).box)
            self.assertEqual(len(next_calls), 2)
            self.assertIsNone(defeat.analyze(maa_2, NS(image=frame, task_detail=NS(task_id=902))).box)
            self.assertEqual(len(next_calls), 4)

            # 5) 非 ndarray / 非 720×1280 跳过缓存
            next_calls.clear()
            small = np.zeros((720, 1280, 3), dtype=np.uint8)
            self.assertIsNone(vic.analyze(ctx_miss, NS(image=small, task_detail=NS(task_id=801))).box)
            self.assertIsNone(defeat.analyze(ctx_miss, NS(image=small, task_detail=NS(task_id=801))).box)
            self.assertEqual(len(next_calls), 4)


class ScheduleP17FixesTest(unittest.TestCase):
    def setUp(self):
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._clear_recognition_gate()
        SCHEDULE.ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
        RECO.ProduceHIF__ProduceHIFTrainFlagAuto._clear_day_counter_cache()

    def tearDown(self):
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._clear_recognition_gate()
        SCHEDULE.ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
        RECO.ProduceHIF__ProduceHIFTrainFlagAuto._clear_day_counter_cache()

    def test_rechallenge_count_roi_covers_live_free_and_remaining_badges(self):
        roi = SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.RECHALLENGE_COUNT_ROI
        self.assertEqual(roi, [8, 1060, 182, 50])
        rx, ry, rw, rh = roi
        for box in ([23, 1075, 156, 25], [23, 1075, 77, 26]):
            bx, by, bw, bh = box
            self.assertGreaterEqual(bx, rx)
            self.assertGreaterEqual(by, ry)
            self.assertLessEqual(bx + bw, rx + rw)
            self.assertLessEqual(by + bh, ry + rh)

    def test_rest_auto_arms_short_click_gate_for_supply_go_out_and_rest_and_auto_unlocks_on_same_screen(self):
        rest_cls = SCHEDULE.ProduceHIF__ProduceHIFRestAuto
        flag = RECO.ProduceHIF__ProduceHIFRestFlagAuto()
        self.assertAlmostEqual(rest_cls.RECOGNITION_CLICK_GATE_SECONDS, 3.5)
        self.assertAlmostEqual(rest_cls.RECOGNITION_GATE_MAX_SECONDS, 8.0)

        before_frame = _textured_dark_frame()
        # 给底部行动区画唯一纹理，保证 matchTemplate 可区分同屏与切屏
        before_frame[820:900, 580:690] = (240, 235, 230)
        before_frame[950:1080, 240:440] = (180, 220, 245)
        changed_frame = _textured_dark_frame()
        changed_frame[750:1150, :] = (30, 35, 45)
        changed_frame[900:960, 100:250] = (250, 140, 60)

        for action_kind in ("supply", "go_out", "rest"):
            with self.subTest(action_kind=action_kind):
                rest_cls._clear_recognition_gate()
                rest_cls._confirm_until = 0.0
                RECO.ProduceHIF__ProduceHIFTrainFlagAuto._clear_day_counter_cache()
                clicks = []

                def run_rec(node, _img, pipeline_override=None, kind=action_kind):
                    param = (pipeline_override or {}).get(node, {})
                    if param.get("recognition") == "TemplateMatch" and param.get("template") == rest_cls.DAY3_GO_OUT_TPL:
                        if kind == "go_out":
                            return NS(hit=True, filtered_results=[NS(box=[220, 960, 100, 100], score=0.95)])
                        return NS(hit=False, filtered_results=[])
                    entries = [("4日", [80, 86, 56, 36], 0.97), ("休む", [610, 820, 60, 40], 0.97)]
                    if kind == "supply":
                        entries.append(("差し入れ", [300, 1040, 120, 40], 0.97))
                    return _ocr_match_entries(entries, param["roi"], param.get("expected"))

                controller = NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: before_frame)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                )
                ctx = NS(
                    tasker=NS(stopping=False, controller=controller),
                    run_recognition=run_rec,
                    get_node_data=lambda _n: {},
                )
                view = {
                    "profession": "集中",
                    "battle": {"required_hud_metrics": set()},
                    "schedule": {"day3_action": action_kind, "day6_action": "rest"},
                }
                clock = [1000.0]
                with patch.object(SCHEDULE.time, "time", side_effect=lambda: clock[0]), \
                        patch.object(COMMON.time, "sleep", return_value=None), \
                        patch.object(COMMON, "_safe_profession_view", return_value=view):
                    ok = rest_cls().run(ctx, NS(node_name="ProduceHIF__ProduceHIFRestFlag", task_detail=NS(task_id=601)))
                    self.assertTrue(ok)
                    self.assertEqual(len(clicks), 1)
                    self.assertEqual(rest_cls._recognition_blocked_day, 4)

                    # 1) < 3.5s 内：即使画面残留 4日+休む 也严格拦住，不重入
                    clock[0] = 1002.0
                    self.assertIsNone(flag.analyze(ctx, NS(image=before_frame, task_detail=NS(task_id=601))).box)

                    # 2) 3.5s..8.0s 间若画面已切走（非点击前原画面）：仍拦住残影（如实机 3.9s）
                    clock[0] = 1004.0
                    self.assertIsNone(flag.analyze(ctx, NS(image=changed_frame, task_detail=NS(task_id=601))).box)

                    # 3) 3.5s..8.0s 间若仍停留在点击前同一画面（点击失效）：自动解锁并命中休む允许重试
                    self.assertIsNotNone(flag.analyze(ctx, NS(image=before_frame, task_detail=NS(task_id=601))).box)
                    self.assertIsNone(rest_cls._recognition_blocked_day)

                    # 4) 重新武装后超过 8.0s 上限自动释放
                    clock[0] = 1010.0
                    rest_cls._arm_recognition_gate(4, before_frame, 601)
                    clock[0] = 1018.1
                    self.assertIsNotNone(flag.analyze(ctx, NS(image=changed_frame, task_detail=NS(task_id=601))).box)

                    # 5) 切换 task_id 立即释放
                    clock[0] = 1020.0
                    rest_cls._arm_recognition_gate(4, before_frame, 601)
                    clock[0] = 1021.0
                    self.assertIsNotNone(flag.analyze(ctx, NS(image=changed_frame, task_detail=NS(task_id=602))).box)

    def test_date_recover_clears_rest_recognition_gate(self):
        rest_cls = SCHEDULE.ProduceHIF__ProduceHIFRestAuto
        rest_cls._arm_recognition_gate(4, _textured_dark_frame(), 701)
        self.assertEqual(rest_cls._recognition_blocked_day, 4)
        ctx = NS(
            tasker=NS(stopping=True, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: "date")))),
            run_recognition=lambda *_a, **_k: NS(hit=False),
            run_action=lambda *_a, **_k: NS(success=True),
            get_node_data=lambda _n: None,
        )
        with hif_patch("_hif_failure", return_value=False):
            ENTRY.ProduceHIF__DateRecoverAuto().run(ctx, NS(node_name="ProduceHIF__DateRecover", task_detail=NS(task_id=701)))
        self.assertIsNone(rest_cls._recognition_blocked_day)
        self.assertEqual(rest_cls._recognition_block_until, 0.0)
        self.assertEqual(rest_cls._recognition_block_expires, 0.0)
        self.assertIsNone(rest_cls._recognition_screen_snapshot)


if __name__ == "__main__":
    unittest.main()
