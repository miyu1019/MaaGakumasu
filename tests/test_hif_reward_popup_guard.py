"""「受取完了」奖励弹窗与通用关闭弹窗守卫回归单测（覆盖 ProduceHIFGenericOptionsFlagAuto 双路径与布局兜底）。"""
from __future__ import annotations

import importlib.util
import re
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


def _load_reco_module(package: str, *, stub_numpy: bool = False):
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
    if stub_numpy:
        stubs["numpy"] = STUB_MODULES["numpy"]
    reco_path = ROOT / "extensions/hif/agent/hif/reco/produce.py"
    spec = importlib.util.spec_from_file_location(f"{package}.reco.produce", reco_path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


RECO = _load_reco_module("hif_reco_reward_popup_guard_real")
STUB_RECO = _load_reco_module("hif_reco_reward_popup_guard_stub", stub_numpy=True)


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


def _textured_dark(seed: int = 73) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(20, 70, size=(1280, 720, 3), dtype=np.uint8)


def _load_tpl_bgr(rel_path: str) -> np.ndarray:
    raw = cv2.imdecode(
        np.frombuffer((CONTENT_ROOT / "resource/base/image" / rel_path).read_bytes(), np.uint8),
        cv2.IMREAD_UNCHANGED,
    )
    assert raw is not None, rel_path
    return raw[:, :, :3]


def _paste_choose_null(frame: np.ndarray, *, x: int = 53, y: int = 660, scale: float = 1.0) -> None:
    bgr = _load_tpl_bgr("produce/choose_null.png")
    h, w = bgr.shape[:2]
    gm = (bgr[:, :, 0] == 0) & (bgr[:, :, 1] == 255) & (bgr[:, :, 2] == 0)
    scaled = np.clip(bgr.astype(np.float32) * scale, 0, 255).astype(np.uint8)
    frame[y:y + h, x:x + w] = np.where(gm[:, :, None], frame[y:y + h, x:x + w], scaled)


def _paint_orange_bar(frame: np.ndarray, box: tuple[int, int, int, int], *, scale: float = 1.0) -> None:
    x, y, w, h = box
    color = np.clip(np.array([30, 145, 252], dtype=np.float32) * scale, 0, 255).astype(np.uint8)
    frame[y:y + h, x:x + w] = color


def _paint_bottom_close_pill(frame: np.ndarray, *, scale: float = 1.0) -> None:
    """绘制 720×1280 实机底部白底「X 閉じる」关闭按钮。"""
    white = np.clip(np.array([245, 245, 245], dtype=np.float32) * scale, 0, 255).astype(np.uint8)
    ink = np.clip(np.array([65, 65, 65], dtype=np.float32) * scale, 0, 255).astype(np.uint8)
    frame[1126:1198, 170:550] = white
    for x in range(252, 290, 6):
        frame[1143:1181, x:x + 3] = ink
    for x in range(336, 422, 8):
        frame[1144:1180, x:x + 4] = ink


def _make_reward_popup_frame(*, header_y: int = 688, scale: float = 1.0, with_header: bool = True, with_close: bool = True) -> np.ndarray:
    frame = _textured_dark(seed=108)
    if with_header:
        _paint_orange_bar(frame, (52, header_y, 616, 80), scale=scale)
        # 模拟左侧白字「受取完了」
        white = np.clip(np.array([250, 250, 250], dtype=np.float32) * scale, 0, 255).astype(np.uint8)
        for x in range(58, 182, 8):
            frame[header_y + 28:header_y + 64, x:x + 4] = white
    # 中部白底区域（实机 choose_null.png 在 [68, 790, 614, 80] 命中 0.906027）
    _paste_choose_null(frame, x=68, y=790, scale=scale)
    if with_close:
        _paint_bottom_close_pill(frame, scale=scale)
    return frame


_REAL_REWARD_ENTRIES = (
    ("受取完了", [54, 716, 132, 39], 0.999),
    ("以下の報酬を受け取りました。", [190, 807, 323, 27], 0.9999),
    ("サポート強化Pt", [167, 917, 204, 35], 0.99),
    ("500", [99, 953, 55, 25], 0.99),
    ("X", [249, 1143, 44, 38], 0.99),
    ("閉じる", [334, 1144, 91, 36], 0.9996),
)


class RewardPopupGenericOptionsGuardTest(unittest.TestCase):
    def setUp(self):
        self.reco = RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto()

    def test_branch_a_real_reward_popup_choose_null_0906_is_rejected(self):
        # 实机还原用例 1：choose_null.png 在 [68, 790, 614, 80] 以 0.906027 命中 + 实机 OCR 全条目 -> box=None
        for scale in (1.0, 0.85):
            with self.subTest(scale=scale):
                frame = _make_reward_popup_frame(scale=scale)
                ocr_calls = []

                def run_rec(node, _img, pipeline_override=None):
                    param = pipeline_override[node]
                    if param["recognition"] == "TemplateMatch":
                        return NS(hit=True, filtered_results=[NS(box=[68, 790, 614, 80], score=0.906027)])
                    ocr_calls.append((list(param["roi"]), param["expected"]))
                    return _ocr_match_entries(_REAL_REWARD_ENTRIES, param["roi"], param["expected"])

                res = self.reco.analyze(NS(run_recognition=run_rec), NS(image=frame))
                self.assertIsNone(res.box)
                # 1 次授業排斥 + 1 次弹窗主守卫命中即短路返回，不再触发底部二次 OCR
                self.assertEqual(len(ocr_calls), 2)

    def test_branch_a_blocks_single_anchor_tall_modal_close_only_and_stub_frames(self):
        # 1) 单锚点（仅标题 / 仅正文 / 高弹窗橙顶 y=360 + 仅正文或关闭钮）全部拦截
        single_anchor_cases = (
            ("title_only", _make_reward_popup_frame(), [("受取完了", [54, 716, 132, 39], 0.99)]),
            ("body_clipped_right", _make_reward_popup_frame(), [("以下の報酬を受け取りまし", [190, 807, 298, 27], 0.99)]),
            ("body_clipped_left", _make_reward_popup_frame(), [("報酬を受け取りました。", [230, 807, 283, 27], 0.99)]),
            ("tall_popup_header", _make_reward_popup_frame(header_y=360, with_close=False), [("受取完了", [54, 388, 132, 39], 0.99)]),
            ("close_only_no_header", _make_reward_popup_frame(with_header=False, with_close=True), [("閉じる", [334, 1144, 91, 36], 0.99)]),
            ("x_close_merged", _make_reward_popup_frame(with_header=False, with_close=True), [("× 閉じる", [249, 1143, 176, 38], 0.99)]),
            ("ascii_x_close_merged", _make_reward_popup_frame(with_header=False, with_close=True), [("X 閉じる", [249, 1143, 176, 38], 0.99)]),
            ("discard_confirm_on_branch_a", _make_reward_popup_frame(header_y=520, with_close=False), [("廃棄確認", [240, 560, 180, 44], 0.99)]),
        )
        for label, frame, entries in single_anchor_cases:
            with self.subTest(case=label):
                def run_rec(node, _img, pipeline_override=None, e=entries):
                    param = pipeline_override[node]
                    if param["recognition"] == "TemplateMatch":
                        return NS(hit=True, filtered_results=[NS(box=[68, 790, 614, 80], score=0.906)])
                    return _ocr_match_entries(e, param["roi"], param["expected"])

                self.assertIsNone(self.reco.analyze(NS(run_recognition=run_rec), NS(image=frame)).box)

        # 2) 真实 produce/close.png 与 produce/round_close_button.png（含 0.70x 压暗）均触发底部弹窗视觉预筛
        for tpl_rel in ("produce/close.png", "produce/round_close_button.png"):
            tpl = _load_tpl_bgr(tpl_rel)
            th, tw = tpl.shape[:2]
            for scale in (1.0, 0.70):
                with self.subTest(tpl=tpl_rel, scale=scale):
                    frame = _textured_dark(seed=109)
                    _paste_choose_null(frame, x=68, y=790, scale=scale)
                    frame[1130:1130 + th, 280:280 + tw] = np.clip(tpl.astype(np.float32) * scale, 0, 255).astype(np.uint8)
                    self.assertTrue(self.reco._may_have_modal_popup(frame, []))

        # 3) 桩 numpy / 非 720p 帧下保持 fail-safe，同样拦截「受取完了」与「閉じる」
        stub_reco = STUB_RECO.ProduceHIF__ProduceHIFGenericOptionsFlagAuto()
        stub_img = NS(shape=(1280, 720, 3))
        for entries in (
            [("受取完了", [54, 716, 132, 39], 0.99)],
            [("閉じる", [334, 1144, 91, 36], 0.99)],
        ):
            def run_stub(node, _img, pipeline_override=None, e=entries):
                param = pipeline_override[node]
                if param["recognition"] == "TemplateMatch":
                    return NS(hit=True, filtered_results=[NS(box=[68, 790, 614, 80], score=0.906)])
                return _ocr_match_entries(e, param["roi"], param["expected"])

            self.assertIsNone(stub_reco.analyze(NS(run_recognition=run_stub), NS(image=stub_img)).box)

    def test_branch_b_orange_reward_header_and_three_text_rows_are_rejected(self):
        # 实机还原用例 2：橙框 [52, 688, 616, 80] + 3 行等距文本（受取完了 / 以下の報酬を受け取りまし / サポート強化Pt）-> box=None
        frame = _textured_dark(seed=110)
        _paint_orange_bar(frame, (52, 688, 616, 80))
        self.assertEqual(RECO._detect_orange_option_bands(frame), [[52, 688, 616, 80]])

        three_row_entries = (
            ("受取完了", [54, 716, 132, 39], 0.999),
            ("以下の報酬を受け取りまし", [190, 807, 298, 27], 0.9999),
            ("サポート強化Pt", [167, 917, 204, 35], 0.99),
        )

        def run_branch_b(node, _img, pipeline_override=None, entries=three_row_entries):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                return NS(hit=False, filtered_results=[])
            return _ocr_match_entries(entries, param["roi"], param["expected"])

        self.assertIsNone(self.reco.analyze(NS(run_recognition=run_branch_b), NS(image=frame)).box)

        # 即使主守卫未命中（例如标题/正文漏识），底部「閉じる」仍可在分支 B 独立拦截
        close_only_entries = (
            ("報酬詳細", [54, 716, 132, 39], 0.99),
            ("獲得アイテム一覧", [190, 807, 260, 27], 0.99),
            ("サポート強化Pt", [167, 917, 204, 35], 0.99),
            ("閉じる", [334, 1144, 91, 36], 0.9996),
        )
        self.assertIsNone(
            self.reco.analyze(
                NS(run_recognition=lambda n, i, pipeline_override=None: run_branch_b(n, i, pipeline_override, close_only_entries)),
                NS(image=frame),
            ).box
        )

    def test_has_orange_option_layout_directly_rejects_reward_and_split_modal_texts(self):
        frame = _textured_dark(seed=111)
        _paint_orange_bar(frame, (52, 688, 616, 80))

        def run_layout(entries):
            def _fn(node, _img, pipeline_override=None):
                param = pipeline_override[node]
                if param["recognition"] == "TemplateMatch":
                    return NS(hit=False, filtered_results=[])
                return _ocr_match_entries(entries, param["roi"], param["expected"])

            return self.reco._has_orange_option_layout(NS(run_recognition=_fn), frame, [52, 688, 616, 80])

        # 1) 实机 3 行文本（cy≈735 / 820 / 934，行距 85 / 114 落在 75..140 区间）必须因含弹窗文本被拒
        self.assertFalse(
            run_layout([
                ("受取完了", [54, 716, 132, 39], 0.999),
                ("以下の報酬を受け取りまし", [190, 807, 298, 27], 0.9999),
                ("サポート強化Pt", [167, 917, 204, 35], 0.99),
            ])
        )
        # 2) 拆框 OCR（受取 + 完了 / 以下の報酬 + を受け取りました）拼接检测仍拒绝
        self.assertFalse(
            run_layout([
                ("受取", [54, 716, 60, 39], 0.99),
                ("完了", [120, 716, 60, 39], 0.99),
                ("アイテム確認", [190, 807, 220, 27], 0.99),
                ("サポート強化Pt", [167, 917, 204, 35], 0.99),
            ])
        )
        self.assertFalse(
            run_layout([
                ("お知らせ", [54, 716, 132, 39], 0.99),
                ("以下の報酬", [190, 807, 140, 27], 0.99),
                ("を受け取りまし", [332, 807, 150, 27], 0.99),
                ("サポート強化Pt", [167, 917, 204, 35], 0.99),
            ])
        )
        # 3) 正常 3 行事件选项文本仍放行
        self.assertTrue(
            run_layout([
                ("スキルカード強化", [90, 712, 240, 32], 0.98),
                ("スキルカード獲得", [90, 812, 240, 32], 0.98),
                ("体力回復", [90, 912, 180, 32], 0.98),
            ])
        )

    def test_negative_regression_normal_event_go_out_orange_and_dialogue_still_hit(self):
        # 1) 正常 3 行白底非授业事件选项：零额外弹窗 OCR，正常命中
        event_frame = _textured_dark(seed=112)
        for y in (660, 760, 860):
            _paste_choose_null(event_frame, x=53, y=y)
        self.assertFalse(self.reco._may_have_modal_popup(event_frame, []))

        event_ocr = []
        event_entries = (
            ("スキルカード強化", [110, 680, 260, 36], 0.97),
            ("体力回復", [110, 780, 180, 36], 0.97),
            ("Pポイント獲得", [110, 880, 220, 36], 0.97),
        )

        def run_event(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                return NS(hit=True, filtered_results=[NS(box=[53, 660, 614, 80], score=0.96)])
            event_ocr.append(param["expected"])
            return _ocr_match_entries(event_entries, param["roi"], param["expected"])

        res_event = self.reco.analyze(NS(run_recognition=run_event), NS(image=event_frame))
        self.assertEqual(res_event.box, [53, 660, 614, 80])
        self.assertEqual(event_ocr, ["授業"])

        # 2) 外出选项页（含 おでかけ + Vo 1200/3200，无授業与关闭弹窗）：正常命中且零额外弹窗 OCR
        go_out_ocr = []
        go_out_entries = (
            ("おでかけ", [45, 55, 110, 40], 0.97),
            ("Vo 1200/3200", [140, 320, 220, 40], 0.97),
            ("50P消費 スキルカード強化", [110, 680, 360, 36], 0.97),
            ("体力回復", [110, 780, 180, 36], 0.97),
        )

        def run_go_out(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                return NS(hit=True, filtered_results=[NS(box=[53, 660, 614, 80], score=0.95)])
            go_out_ocr.append(param["expected"])
            return _ocr_match_entries(go_out_entries, param["roi"], param["expected"])

        res_go = self.reco.analyze(NS(run_recognition=run_go_out), NS(image=event_frame))
        self.assertEqual(res_go.box, [53, 660, 614, 80])
        self.assertEqual(go_out_ocr, ["授業"])

        # 3) 已选橙框续接（分支 A 第1行橙+第2行白，以及分支 B 仅单橙条）：正常事件与外出选项均命中，且不误杀台词「目を閉じるね」
        mixed_frame = _textured_dark(seed=113)
        _paint_orange_bar(mixed_frame, (52, 660, 616, 80))
        _paste_choose_null(mixed_frame, x=53, y=760)
        dialogue_entries = (
            ("おでかけ", [45, 55, 110, 40], 0.97),
            ("スキルカード強化", [90, 684, 240, 32], 0.97),
            ("体力回復", [90, 784, 180, 32], 0.97),
            ("目を閉じるね", [180, 1120, 180, 32], 0.96),
        )

        # 3a) 分支 A（首行橙 + 次行白模板命中）
        def run_mixed_a(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                return NS(hit=True, filtered_results=[NS(box=[53, 760, 614, 80], score=0.94)])
            return _ocr_match_entries(dialogue_entries, param["roi"], param["expected"])

        self.assertEqual(self.reco.analyze(NS(run_recognition=run_mixed_a), NS(image=mixed_frame)).box, [53, 760, 614, 80])

        # 3b) 分支 B（白模板失效，走已选橙框续接）
        def run_mixed_b(node, _img, pipeline_override=None):
            param = pipeline_override[node]
            if param["recognition"] == "TemplateMatch":
                return NS(hit=False, filtered_results=[])
            return _ocr_match_entries(dialogue_entries, param["roi"], param["expected"])

        self.assertEqual(self.reco.analyze(NS(run_recognition=run_mixed_b), NS(image=mixed_frame)).box, [52, 660, 616, 80])


if __name__ == "__main__":
    unittest.main()
