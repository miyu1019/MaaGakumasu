"""Slice B（删卡/复制/换卡加固）专项回归与全覆盖单测。"""
import copy
import json
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from extensions.hif import battle_vision, strategy_v2
from tests.test_hif_behavior import (
    COMMON,
    MODULES,
    PRODUCE,
    ROOT,
    _ABSENT_V2_PATH,
    _Context,
    hif_patch,
)

DECK = MODULES["deck"]
SWAP_CLS = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
EXCHANGE_CLS = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto
DELETE_CLS = PRODUCE.ProduceHIF__ProduceHIFCardDeleteAuto
COPY_CLS = PRODUCE.ProduceHIF__ProduceHIFCardCopyAuto
SCORE_NODE = "ProduceHIF__ProduceRecognitionScore"


class _StepClock:
    """确定性推进时钟，避免超时路径单测真实等待。"""

    def __init__(self, step: float = 0.25):
        self._now = 1000.0
        self._step = step

    def time(self) -> float:
        self._now += self._step
        return self._now


def _blank_frame(fill: int = 30) -> np.ndarray:
    return np.full((1280, 720, 3), fill, dtype=np.uint8)


def _paint_button(frame: np.ndarray, box: list[int], bgr: tuple[int, int, int]) -> None:
    x, y, w, h = box
    frame[max(0, y - 16):min(1280, y + h + 16), max(0, x - 20):min(720, x + w + 20)] = bgr


def _paint_card_cell(frame: np.ndarray, pos: tuple[int, int], *, bright: bool = True, seed: int = 1) -> None:
    rng = np.random.default_rng(seed)
    x, y = pos
    if bright:
        face = cv2.resize(rng.integers(120, 255, (6, 6, 3), dtype=np.uint8), (104, 104), interpolation=cv2.INTER_NEAREST)
    else:
        # 纹理标准差 > EMPTY_CELL_STD(8)，但无亮像素(>180)且均值 < DISABLED_CARD_MEAN(155)。
        face = cv2.resize(rng.integers(45, 110, (6, 6, 3), dtype=np.uint8), (104, 104), interpolation=cv2.INTER_NEAREST)
    frame[y - 52:y + 52, x - 52:x + 52] = face


def _paint_orange_ring(frame: np.ndarray, pos: tuple[int, int], bgr: tuple[int, int, int] = (30, 150, 255)) -> None:
    x, y = pos
    # 仅在外圈环带(52..72px)绘制细选框，保持内芯(pos ± 52)逐像素不变。
    frame[y - 62:y - 56, x - 62:x + 62] = bgr
    frame[y + 56:y + 62, x - 62:x + 62] = bgr
    frame[y - 56:y + 56, x - 62:x - 56] = bgr
    frame[y - 56:y + 56, x + 56:x + 62] = bgr


def _paint_custom_badge(frame: np.ndarray, roi: tuple[int, int, int, int], digit: str = "1") -> None:
    """绘制 detail_thumb 翠绿同心圆（BGR 108,199,56）与居中白字。"""
    x0, y0, x1, y1 = roi
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    cv2.circle(frame, (cx, cy), 13, (136, 218, 86), -1)
    cv2.circle(frame, (cx, cy), 12, (108, 199, 56), -1)
    cv2.putText(
        frame,
        str(digit),
        (cx - 5, cy + 5),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.5,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )


def _fallback_detect_custom_badge(image, box, *, card_kind: str = "hand", yolo_label=None):
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3 or box is None or len(box) < 4:
        return None, None
    bx, by, bw, bh = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    if bw <= 0 or bh <= 0:
        return None, None
    if battle_vision.is_card_flashing(image, [bx, by, bw, bh], ratio=0.90):
        return None, None
    if card_kind == "detail_thumb":
        rx, ry, half, r_in, r_lo, r_hi, o_lo, o_hi, min_em, d_lo, d_hi = (
            0.510, 0.787, 20, 7.0, 7.0, 12.5, 15.0, 18.0, 140, 18, 130
        )
    elif card_kind == "grid":
        rx, ry, half, r_in, r_lo, r_hi, o_lo, o_hi, min_em, d_lo, d_hi = (
            0.515, 0.708, 20, 6.8, 6.8, 12.0, 14.5, 17.5, 130, 16, 120
        )
    else:
        rx, ry, half, r_in, r_lo, r_hi, o_lo, o_hi, min_em, d_lo, d_hi = (
            0.505, 0.724, 24, 8.5, 8.5, 14.5, 17.5, 20.5, 200, 25, 170
        )
    h_img, w_img = image.shape[:2]
    cx_e, cy_e = int(round(bx + rx * bw)), int(round(by + ry * bh))
    x0, y0, x1, y1 = cx_e - half, cy_e - half, cx_e + half, cy_e + half
    if x0 < 0 or y0 < 0 or x1 > w_img or y1 > h_img:
        return None, None
    patch = image[y0:y1, x0:x1, :3]
    b_ch, g_ch, r_ch = patch[:, :, 0].astype(np.int16), patch[:, :, 1].astype(np.int16), patch[:, :, 2].astype(np.int16)
    pre = ((g_ch - r_ch) >= 25) & ((b_ch - r_ch) >= 5) & (g_ch >= 45)
    if int(pre.sum()) < min_em:
        return False, 0
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    h_ch, s_ch, v_ch = hsv[:, :, 0].astype(np.int16), hsv[:, :, 1].astype(np.int16), hsv[:, :, 2].astype(np.int16)
    em = pre & (h_ch >= 63) & (h_ch <= 81) & (s_ch >= 80) & (v_ch >= 45)
    ys, xs = np.indices(em.shape)
    m1 = em & (np.hypot(xs - half, ys - half) <= r_hi + 4.5)
    if int(m1.sum()) < min_em:
        return False, 0
    cx, cy = float(xs[m1].mean()), float(ys[m1].mean())
    if abs(cx - half) > 7.5 or abs(cy - half) > 7.5:
        return False, 0
    m2 = em & (np.hypot(xs - cx, ys - cy) <= r_hi + 2.0)
    if int(m2.sum()) < min_em:
        return False, 0
    cx, cy = float(xs[m2].mean()), float(ys[m2].mean())
    dist = np.hypot(xs - cx, ys - cy)
    ring = (dist >= r_lo) & (dist <= r_hi)
    outer = (dist >= o_lo) & (dist <= o_hi)
    if float(em[ring].mean()) < 0.70 or float(em[outer].mean()) > 0.55:
        return False, 0
    angles = np.arctan2(ys - cy, xs - cx)
    for k in range(8):
        lo_a = -np.pi + k * np.pi / 4.0
        hi_a = lo_a + np.pi / 4.0
        oct_mask = ring & (angles >= lo_a) & (angles < hi_a)
        if oct_mask.any() and float(em[oct_mask].mean()) < 0.45:
            return False, 0
    ring_em = ring & em
    ring_v = float(np.median(v_ch[ring_em]))
    ring_s = float(np.median(s_ch[ring_em]))
    digit_mask = (dist <= r_in) & (~em) & ((v_ch >= ring_v + 6) | (v_ch >= 220)) & (s_ch <= max(85.0, ring_s - 45.0))
    digit_px = int(digit_mask.sum())
    if not (d_lo <= digit_px <= d_hi):
        return False, 0
    return True, 1


def _delete_deck_image(offset: int, rows: int = 6, seed: int = 11) -> np.ndarray:
    """按 4x4 删卡页滚动几何绘制多行卡组截图。"""
    rng = np.random.default_rng(seed)
    canvas = np.full((1280 + DELETE_CLS.ROW_PITCH * rows, 720, 3), 35, dtype=np.uint8)
    for row in range(rows):
        for x in DELETE_CLS.COLUMN_X:
            face = cv2.resize(
                rng.integers(90, 255, (6, 6, 3), dtype=np.uint8),
                (112, 112),
                interpolation=cv2.INTER_NEAREST,
            )
            top = DELETE_CLS.ROW_CENTER_Y0 + row * DELETE_CLS.ROW_PITCH - 56
            canvas[top:top + 112, x - 56:x + 56] = face
    image = np.full((1280, 720, 3), 35, dtype=np.uint8)
    _, y0, _, y1 = DELETE_CLS.LIST_VIEW
    image[y0:y1] = canvas[y0 + offset:y1 + offset]
    return image


def _make_controller(frames, clicks: list):
    frame_iter = iter(frames) if isinstance(frames, list) else None
    last = frames[-1] if isinstance(frames, list) and frames else frames

    def post_screencap():
        img = next(frame_iter, last) if frame_iter is not None else frames
        return SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: img))

    def post_click(x, y):
        clicks.append((x, y))
        return SimpleNamespace(wait=lambda: None)

    return SimpleNamespace(post_screencap=post_screencap, post_click=post_click)


def _ocr_result(text: str, box: list[int]):
    return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text=text, box=box)])


def _ocr_miss():
    return SimpleNamespace(hit=False, filtered_results=[])


class _HardeningBase(unittest.TestCase):
    def setUp(self):
        self.enterContext(hif_patch("STRATEGY_V2_CONFIG_PATH", str(_ABSENT_V2_PATH)))
        if not hasattr(battle_vision, "detect_custom_badge"):
            self.enterContext(
                patch.object(battle_vision, "detect_custom_badge", _fallback_detect_custom_badge, create=True)
            )
        SWAP_CLS.reset_delete_card_state()
        self.addCleanup(SWAP_CLS.reset_delete_card_state)


class CardDeleteButtonAndCancelHardeningTest(_HardeningBase):
    def test_roi_boundaries_cover_center_and_bottom_right_avoiding_hint_line(self):
        self.assertEqual(DELETE_CLS.DELETE_ROI, [180, 1095, 520, 155])
        self.assertGreaterEqual(DELETE_CLS.DELETE_ROI[1], 1095)
        self.assertLessEqual(DELETE_CLS.DELETE_ROI[0], 232)
        self.assertGreaterEqual(DELETE_CLS.DELETE_ROI[0] + DELETE_CLS.DELETE_ROI[2], 640)
        self.assertEqual(DELETE_CLS.CANCEL_ROI, [40, 1095, 320, 155])
        self.assertEqual(DELETE_CLS.REVERT_ROI, [40, 1040, 340, 210])
        self.assertEqual(DELETE_CLS.REVERT_ROI[1] + DELETE_CLS.REVERT_ROI[3], 1250)
        self.assertEqual(DELETE_CLS.CONFIRM_TITLE_ROI, [25, 180, 670, 540])
        self.assertFalse(hasattr(DELETE_CLS, "CANCEL_FALLBACK_POS"))

    def test_is_button_enabled_accepts_orange_and_rejects_white_and_gray(self):
        box = [280, 1135, 160, 50]
        orange = _blank_frame()
        _paint_button(orange, box, (30, 140, 255))
        white = _blank_frame()
        _paint_button(white, box, (245, 245, 245))
        gray = _blank_frame()
        _paint_button(gray, box, (125, 125, 125))
        dark = _blank_frame()
        _paint_button(dark, box, (60, 60, 60))

        with hif_patch("cv2", cv2), hif_patch("np", np):
            self.assertTrue(DELETE_CLS._is_button_enabled(orange, box))
            self.assertFalse(DELETE_CLS._is_button_enabled(white, box))
            self.assertFalse(DELETE_CLS._is_button_enabled(gray, box))
            self.assertFalse(DELETE_CLS._is_button_enabled(dark, box))
            self.assertTrue(DELETE_CLS._is_button_enabled(object(), box))
            self.assertTrue(DELETE_CLS._is_button_enabled(None, box))

    def test_click_required_ocr_accepts_centered_and_consult_orange_buttons(self):
        cases = (
            ("event_center", [280, 1135, 160, 50], (360, 1160)),
            ("consult_right", [460, 1135, 180, 50], (550, 1160)),
        )
        for label, btn_box, expected_click in cases:
            with self.subTest(label=label):
                frame = _blank_frame()
                _paint_button(frame, btn_box, (25, 145, 255))
                clicks = []
                controller = _make_controller(frame, clicks)

                def recognize(_node, _image, pipeline_override=None):
                    cfg = (pipeline_override or {}).get(SCORE_NODE, {})
                    self.assertEqual(cfg.get("roi"), DELETE_CLS.DELETE_ROI)
                    # 同时混入戻す与キャンセル，验证自动排除且只点亮橙主钮。
                    return SimpleNamespace(
                        hit=True,
                        filtered_results=[
                            SimpleNamespace(text="戻す", box=[190, 1135, 80, 50]),
                            SimpleNamespace(text="キャンセル", box=[190, 1135, 90, 50]),
                            SimpleNamespace(text="削除", box=btn_box),
                        ],
                    )

                context = SimpleNamespace(
                    tasker=SimpleNamespace(stopping=False, controller=controller),
                    run_recognition=recognize,
                )
                action = DELETE_CLS()
                with hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
                    self.assertTrue(
                        action._click_required_ocr(context, action.DELETE_ROI, action.DELETE_EXPECTED, "确认按钮")
                    )
                self.assertEqual(clicks, [expected_click])

    def test_click_required_ocr_rejects_gray_and_white_buttons_until_lit(self):
        btn_box = [280, 1135, 160, 50]
        white_frame = _blank_frame()
        _paint_button(white_frame, btn_box, (245, 245, 245))
        gray_frame = _blank_frame()
        _paint_button(gray_frame, btn_box, (120, 120, 120))
        orange_frame = _blank_frame()
        _paint_button(orange_frame, btn_box, (20, 140, 255))

        for name, frame in (("white", white_frame), ("gray", gray_frame)):
            with self.subTest(disabled_style=name):
                clicks = []
                context = SimpleNamespace(
                    tasker=SimpleNamespace(stopping=False, controller=_make_controller(frame, clicks)),
                    run_recognition=lambda *_a, **_kw: _ocr_result("削除", btn_box),
                )
                action = DELETE_CLS()
                action.STATE_TIMEOUT = 1.0
                clock = _StepClock(0.3)
                with hif_patch("cv2", cv2), hif_patch("np", np), \
                        patch.object(DECK.time, "time", side_effect=clock.time), \
                        patch.object(COMMON.time, "sleep"):
                    self.assertFalse(
                        action._click_required_ocr(context, action.DELETE_ROI, action.DELETE_EXPECTED, "确认按钮")
                    )
                self.assertEqual(clicks, [])

        # 前两帧置灰/白底，后两帧变亮橙激活后稳定点击。
        clicks = []
        context = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=_make_controller([gray_frame, white_frame, orange_frame, orange_frame], clicks),
            ),
            run_recognition=lambda *_a, **_kw: _ocr_result("削除", btn_box),
        )
        action = DELETE_CLS()
        with hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._click_required_ocr(context, action.DELETE_ROI, action.DELETE_EXPECTED, "确认按钮"))
        self.assertEqual(clicks, [(360, 1160)])

    def test_primary_button_enabled_checks_color_and_excludes_revert_cancel(self):
        box = [280, 1135, 160, 50]
        orange = _blank_frame()
        _paint_button(orange, box, (30, 145, 255))
        white = _blank_frame()
        _paint_button(white, box, (250, 250, 250))

        action = DELETE_CLS()
        with hif_patch("cv2", cv2), hif_patch("np", np):
            ctx_ok = SimpleNamespace(
                tasker=SimpleNamespace(stopping=False),
                run_recognition=lambda *_a, **_kw: _ocr_result("削除", box),
            )
            self.assertTrue(action._primary_button_enabled(ctx_ok, orange))
            self.assertFalse(action._primary_button_enabled(ctx_ok, white))

            ctx_revert = SimpleNamespace(
                tasker=SimpleNamespace(stopping=False),
                run_recognition=lambda *_a, **_kw: _ocr_result("戻す", box),
            )
            self.assertFalse(action._primary_button_enabled(ctx_revert, orange))
            self.assertIsNone(action._primary_button_enabled(SimpleNamespace(), orange))

    def test_click_cancel_never_clicks_revert_or_blind_fallback(self):
        action = DELETE_CLS()
        cases = (
            ("revert_only", [SimpleNamespace(text="戻す", box=[140, 1125, 140, 60])], [], False, []),
            ("none_visible", [], [], False, []),
            (
                "overlapping_cancel_and_revert",
                [SimpleNamespace(text="戻す", box=[140, 1125, 140, 60])],
                [SimpleNamespace(text="キャンセル", box=[145, 1130, 140, 55])],
                False,
                [],
            ),
            (
                "revert_text_in_cancel_roi",
                [],
                [SimpleNamespace(text="戻す", box=[140, 1125, 140, 60])],
                False,
                [],
            ),
            (
                "clean_cancel",
                [],
                [SimpleNamespace(text="キャンセル", box=[100, 1120, 160, 60])],
                True,
                [(180, 1150)],
            ),
            (
                "clean_cancel_separate_from_revert",
                [SimpleNamespace(text="もどす", box=[45, 1050, 90, 40])],
                [SimpleNamespace(text="キヤンセル", box=[160, 1130, 150, 50])],
                True,
                [(235, 1155)],
            ),
        )
        for name, revert_items, cancel_items, expected_ok, expected_clicks in cases:
            with self.subTest(case=name):
                clicks = []
                controller = _make_controller(object(), clicks)

                def recognize(_node, _image, pipeline_override=None):
                    cfg = (pipeline_override or {}).get(SCORE_NODE, {})
                    if cfg.get("roi") == action.REVERT_ROI:
                        return SimpleNamespace(hit=bool(revert_items), filtered_results=revert_items)
                    if cfg.get("roi") == action.CANCEL_ROI:
                        return SimpleNamespace(hit=bool(cancel_items), filtered_results=cancel_items)
                    return _ocr_miss()

                context = SimpleNamespace(
                    tasker=SimpleNamespace(stopping=False, controller=controller),
                    run_recognition=recognize,
                )
                with patch.object(COMMON.time, "sleep"):
                    self.assertEqual(action._click_cancel(context, object()), expected_ok)
                self.assertEqual(clicks, expected_clicks)

        # 无 run_recognition 时不得盲点 (210, 1160)。
        clicks = []
        ctx_no_reco = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks)))
        self.assertFalse(action._click_cancel(ctx_no_reco, object()))
        self.assertEqual(clicks, [])

        # _cancel_to_consult 遇到只有戻す时直接安全中止返回 False。
        clicks = []
        ctx_revert_only = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks)),
            run_recognition=lambda _n, _i, pipeline_override=None: (
                _ocr_result("戻す", [140, 1125, 140, 60])
                if (pipeline_override or {}).get(SCORE_NODE, {}).get("roi") == action.REVERT_ROI
                else _ocr_miss()
            ),
        )
        with patch.object(action, "_wait_for_state", return_value="delete"):
            self.assertFalse(action._cancel_to_consult(ctx_revert_only))
        self.assertEqual(clicks, [])


class CardDeleteFullDeckScrollTest(_HardeningBase):
    def test_swipe_span_and_scroll_shift_measurement_for_4x4_grid(self):
        self.assertEqual(len(DELETE_CLS.CARD_GRID), 16)
        start, end = DELETE_CLS.SWIPE_SPAN
        _, y0, _, y1 = DELETE_CLS.LIST_VIEW
        measurable = (y1 - y0) - DELETE_CLS.SHIFT_TEMPLATE_HEIGHT - 10
        self.assertLessEqual(2 * (start - end), measurable)

        with hif_patch("cv2", cv2), hif_patch("np", np):
            before = _delete_deck_image(0)
            after = _delete_deck_image(147)
            self.assertEqual(DELETE_CLS._scroll_shift(before, after, 1), 147)
            self.assertEqual(DELETE_CLS._scroll_shift(after, before, -1), -147)
            self.assertEqual(DELETE_CLS._scroll_shift(after, after.copy(), 1), 0)
            blank = _blank_frame(35)
            self.assertIsNone(DELETE_CLS._scroll_shift(blank, blank.copy(), 1))

    def _run_row5_delete_scenario(self, *, from_consult: bool):
        action = DELETE_CLS()
        row5_y = action.ROW_CENTER_Y0 + 4 * action.ROW_PITCH - 147  # 898
        target_pos = (action.COLUMN_X[1], row5_y) if from_consult else (action.COLUMN_X[2], row5_y)
        btn_box = [460, 1135, 180, 50] if from_consult else [280, 1135, 160, 50]

        page0 = _delete_deck_image(0)
        page1 = _delete_deck_image(147)
        _paint_button(page0, btn_box, (25, 145, 255))
        _paint_button(page1, btn_box, (25, 145, 255))

        clicks = []
        swipes = []
        confirm_clicks = []
        current_frame = [page0]

        def post_click(x, y):
            clicks.append((x, y))
            return SimpleNamespace(wait=lambda: None)

        def post_screencap():
            return SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: current_frame[0]))

        def recognize(_node, _image, pipeline_override=None):
            cfg = (pipeline_override or {}).get(SCORE_NODE, {})
            if cfg.get("roi") == action.DELETE_ROI:
                return _ocr_result("削除", btn_box)
            return _ocr_miss()

        context = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(post_click=post_click, post_screencap=post_screencap),
            ),
            run_recognition=recognize,
        )

        # 为每格分配不同卡名，目标卡仅位于第 5 行（第 18 / 19 格）。
        names_offset0 = {pos: f"一页卡{idx}" for idx, pos in enumerate(action.CARD_GRID)}
        names_offset147 = {(x, row5_y): f"二页卡{col}" for col, x in enumerate(action.COLUMN_X)}
        names_offset147[target_pos] = "記録カードB" if from_consult else "優先削除卡"

        def read_name(_ctx):
            pos = clicks[-1]
            table = names_offset0 if action._list_offset == 0 else names_offset147
            return current_frame[0], table[pos]

        def scroll(_ctx, direction):
            swipes.append(direction)
            if direction > 0 and action._list_offset == 0:
                action._list_offset = 147
                current_frame[0] = page1
                return 147
            return 0

        action.wait_for_delete_page = lambda _ctx: True
        action._wait_stable_card_name = read_name
        action._scroll_list = scroll
        action._load_swap_out_options = lambda _ctx: {}
        action._click_required_ocr = lambda _ctx, _roi, _exp, label: confirm_clicks.append(label) or True
        action._wait_for_text = lambda _ctx, _roi, _exp: current_frame[0]
        action._wait_for_state = lambda _ctx, _states: "consult"
        action._wait_event_closed = lambda _ctx: True

        with hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
            if from_consult:
                ok = action.delete_remembered_card(context, "記録カードB")
            else:
                ok = action._delete_matching_card(context, ["優先削除卡"], allow_basic=True, from_consult=False)
        return ok, clicks, swipes, confirm_clicks, target_pos

    def test_consult_delete_remembered_card_finds_row5_target_without_toggle_reclick(self):
        ok, clicks, swipes, confirm_clicks, target_pos = self._run_row5_delete_scenario(from_consult=True)
        self.assertTrue(ok)
        self.assertEqual(swipes, [1])
        self.assertEqual(clicks[:16], DELETE_CLS.CARD_GRID)
        self.assertEqual(clicks[16:], [(DELETE_CLS.COLUMN_X[0], target_pos[1]), target_pos])
        # 目标即为最后点击格且主钮高亮，不二次点卡防 toggle 反选。
        self.assertEqual(clicks.count(target_pos), 1)
        self.assertEqual(confirm_clicks, ["确认按钮", "最终确认按钮"])

    def test_event_mandatory_delete_finds_row5_target(self):
        ok, clicks, swipes, confirm_clicks, target_pos = self._run_row5_delete_scenario(from_consult=False)
        self.assertTrue(ok)
        self.assertEqual(swipes, [1])
        self.assertEqual(clicks[:16], DELETE_CLS.CARD_GRID)
        self.assertEqual(clicks[-1], target_pos)
        self.assertEqual(clicks.count(target_pos), 1)
        self.assertEqual(confirm_clicks, ["确认按钮", "最终确认按钮"])

    def test_ensure_visible_handles_top_clamp_delta_zero_without_aborting(self):
        action = DELETE_CLS()
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        # 场景 1：累计偏移略大，上滑触顶 _scroll_list 重置 _list_offset=0 并返回 delta=0，须成功返回坐标。
        action._list_offset = 100
        frame = _delete_deck_image(0)
        action._list_image = lambda _ctx: frame
        action._settled_list_image = lambda _ctx: frame
        action._swipe_list = lambda _ctx, _dir: True
        with hif_patch("cv2", cv2), hif_patch("np", np):
            pos = action._ensure_visible(context, (0, (139, 457)))
        self.assertEqual(pos, (139, 457))
        self.assertEqual(action._list_offset, 0)

        # 场景 2：delta==0 且 _list_offset != offset（无法到达目标偏移）时返回 None。
        action._list_offset = 0
        action._scroll_list = lambda _ctx, _dir: 0
        self.assertIsNone(action._ensure_visible(context, (294, (139, 750))))

        # 场景 3：delta is None 时返回 None。
        action._list_offset = 294
        action._scroll_list = lambda _ctx, _dir: None
        self.assertIsNone(action._ensure_visible(context, (0, (139, 457))))


class CardDeleteSelectionGuardAndCustomizationTest(_HardeningBase):
    def test_cell_selectable_skips_dimmed_gray_and_empty_cells(self):
        frame = _blank_frame(30)
        _paint_card_cell(frame, DELETE_CLS.CARD_GRID[0], bright=True, seed=1)
        _paint_card_cell(frame, DELETE_CLS.CARD_GRID[1], bright=False, seed=2)
        # Slot 2 保持纯暗色空位(std=0)。
        # Slot 3 为高均值浅色卡（无 >180 像素，但有纹理 std>=8 且 mean>=155），应保留。
        x3, y3 = DELETE_CLS.CARD_GRID[3]
        patch3 = np.full((90, 90, 3), 140, dtype=np.uint8)
        patch3[::2, :] = 175
        frame[y3 - 45:y3 + 45, x3 - 45:x3 + 45] = patch3

        action = DELETE_CLS()
        with hif_patch("cv2", cv2), hif_patch("np", np):
            self.assertTrue(action._cell_selectable(frame, DELETE_CLS.CARD_GRID[0]))
            self.assertFalse(action._cell_selectable(frame, DELETE_CLS.CARD_GRID[1]))
            self.assertFalse(action._cell_selectable(frame, DELETE_CLS.CARD_GRID[2]))
            self.assertTrue(action._cell_selectable(frame, DELETE_CLS.CARD_GRID[3]))
            self.assertEqual(action._selectable_slots(frame), [0, 3])

    def test_dimmed_gray_slot_is_not_clicked_during_delete_scan(self):
        frame = _blank_frame(30)
        _paint_card_cell(frame, DELETE_CLS.CARD_GRID[0], bright=False, seed=3)
        _paint_card_cell(frame, DELETE_CLS.CARD_GRID[1], bright=True, seed=4)
        action = DELETE_CLS()
        action.CARD_GRID = DELETE_CLS.CARD_GRID[:2]
        clicks = []
        confirmed = []
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=_make_controller(frame, clicks)))
        action.wait_for_delete_page = lambda _ctx: True
        action._load_swap_out_options = lambda _ctx: {}
        action._wait_stable_card_name = lambda _ctx: (frame, "可选卡+")
        action._primary_button_enabled = lambda *_a: True
        action._click_required_ocr = lambda _ctx, _roi, _exp, label: confirmed.append((clicks[-1], label)) or True
        action._wait_for_text = lambda *_a: frame
        action._wait_event_closed = lambda _ctx: True

        with hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._delete_matching_card(ctx, ["可选卡"], allow_basic=True, from_consult=False))
        self.assertEqual(clicks, [action.CARD_GRID[1]])
        self.assertEqual(confirmed, [(action.CARD_GRID[1], "确认按钮"), (action.CARD_GRID[1], "最终确认按钮")])

    def test_visual_selection_changed_outer_ring_and_thumbnail_detect_adjacent_same_name(self):
        pos = DELETE_CLS.CARD_GRID[1]
        base = _blank_frame(40)
        _paint_card_cell(base, pos, bright=True, seed=7)

        orange_ring = base.copy()
        _paint_orange_ring(orange_ring, pos, (30, 150, 255))

        bright_ring = base.copy()
        _paint_orange_ring(bright_ring, pos, (230, 230, 230))

        # 仅在缩略图区 [100:245, 50:180] 变化（thumb_diff>4.0，整体 detail_diff<=3.0），验证缩略图分支。
        thumb_changed = base.copy()
        thumb_changed[140:180, 90:130] = 140

        inner_only = base.copy()
        x, y = pos
        inner_only[y - 30:y + 30, x - 30:x + 30] = 250

        with hif_patch("cv2", cv2), hif_patch("np", np):
            self.assertFalse(DELETE_CLS._visual_selection_changed(base, base.copy(), pos))
            self.assertTrue(DELETE_CLS._visual_selection_changed(base, orange_ring, pos))
            self.assertTrue(DELETE_CLS._visual_selection_changed(base, bright_ring, pos))
            self.assertTrue(DELETE_CLS._visual_selection_changed(base, thumb_changed, pos))
            self.assertFalse(DELETE_CLS._visual_selection_changed(base, inner_only, pos))
            self.assertIsNone(DELETE_CLS._visual_selection_changed(object(), base, pos))

    def test_adjacent_same_name_customized_and_plain_not_dropped_by_stale_read_guard(self):
        # 相邻两格同名卡：格 0 已定制受保护(version=None)，格 1 未定制(version=0)。
        # 即使两帧视觉一致，version 变化即证明详情刷新，绝不可误杀格 1。
        action = DELETE_CLS()
        action.CARD_GRID = DELETE_CLS.CARD_GRID[:2]
        base = _blank_frame(40)
        for idx, pos in enumerate(action.CARD_GRID):
            _paint_card_cell(base, pos, bright=True, seed=idx + 10)
        frame_custom = base.copy()
        _paint_custom_badge(frame_custom, action.CUSTOM_BADGE_ROI)
        frame_plain = base.copy()

        clicks = []
        confirmed = []
        context = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(base, clicks)),
        )
        action.wait_for_delete_page = lambda _ctx: True
        action._load_swap_out_options = lambda _ctx: {"スポットライト": (True, False)}
        action._wait_stable_card_name = lambda _ctx: (
            (frame_custom if clicks[-1] == action.CARD_GRID[0] else frame_plain),
            "スポットライト+",
        )
        action._visual_selection_changed = lambda *_a: False
        action._primary_button_enabled = lambda *_a: True
        action._click_required_ocr = lambda _ctx, _roi, _exp, label: confirmed.append((clicks[-1], label)) or True
        action._wait_for_text = lambda *_a: frame_plain
        action._wait_event_closed = lambda _ctx: True

        with hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._delete_matching_card(context, ["スポットライト"], allow_basic=True, from_consult=False))
        self.assertEqual(clicks, [action.CARD_GRID[0], action.CARD_GRID[1]])
        self.assertEqual(confirmed, [(action.CARD_GRID[1], "确认按钮"), (action.CARD_GRID[1], "最终确认按钮")])

        # 相邻两格同为未定制同名卡：外圈选框环带点亮时，_visual_selection_changed 放行格 1。
        action2 = DELETE_CLS()
        action2.CARD_GRID = DELETE_CLS.CARD_GRID[:2]
        ring0 = base.copy()
        _paint_orange_ring(ring0, action2.CARD_GRID[0])
        ring1 = base.copy()
        _paint_orange_ring(ring1, action2.CARD_GRID[1])
        clicks2 = []
        confirmed2 = []
        context2 = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(base, clicks2)),
        )
        action2.wait_for_delete_page = lambda _ctx: True
        action2._load_swap_out_options = lambda _ctx: {}
        action2._wait_stable_card_name = lambda _ctx: (
            (ring0 if clicks2[-1] == action2.CARD_GRID[0] else ring1),
            "アピールの基本+",
        )
        action2._primary_button_enabled = lambda *_a: True
        action2._click_required_ocr = lambda _ctx, _roi, _exp, label: confirmed2.append((clicks2[-1], label)) or True
        action2._wait_for_text = lambda *_a: ring1
        action2._wait_event_closed = lambda _ctx: True

        with hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action2._delete_matching_card(context2, ["不存在"], allow_basic=True, from_consult=False))
        # 两格均合法记录，格 0 按 index 优先被重选删除。
        self.assertEqual(clicks2, [action2.CARD_GRID[0], action2.CARD_GRID[1], action2.CARD_GRID[0]])
        self.assertEqual(confirmed2[0][0], action2.CARD_GRID[0])

    def test_stale_detail_unchanged_frame_skips_unselectable_card(self):
        # 格 0 有效，格 1 点后画面与外圈环带完全不变但详情仍残留格 0 卡名 -> 防串读跳过格 1。
        action = DELETE_CLS()
        action.CARD_GRID = DELETE_CLS.CARD_GRID[:2]
        frame = _blank_frame(40)
        for idx, pos in enumerate(action.CARD_GRID):
            _paint_card_cell(frame, pos, bright=True, seed=idx + 30)

        clicks = []
        recorded = []
        context = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(frame, clicks)),
        )
        action.wait_for_delete_page = lambda _ctx: True
        action._load_swap_out_options = lambda _ctx: {}
        action._wait_stable_card_name = lambda _ctx: (frame, "其他卡+")
        orig_select = action._select_fallback_candidate

        def spy_fallback(ctx, entries, versions=None):
            recorded.extend(entries)
            return orig_select(ctx, entries, versions=versions)

        action._select_fallback_candidate = spy_fallback
        action._primary_button_enabled = lambda *_a: True
        action._click_required_ocr = lambda *_a: True
        action._wait_for_text = lambda *_a: frame
        action._wait_event_closed = lambda _ctx: True

        with hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._delete_matching_card(context, ["不存在"], allow_basic=True, from_consult=False))
        # 仅格 0 被记录；格 1 点击清零了 last_selected_location，因此回点格 0 确认。
        self.assertEqual([loc[1] for loc, _ in recorded], [action.CARD_GRID[0]])
        self.assertEqual(clicks, [action.CARD_GRID[0], action.CARD_GRID[1], action.CARD_GRID[0]])

    def test_scan_pos_early_return_clears_last_selected_location(self):
        # P1-2: 格 0 命中低优目标，点击格 1 后 OCR 返回空串早退 -> last_selected_location 须已清零，回点格 0 完成。
        action = DELETE_CLS()
        action.CARD_GRID = DELETE_CLS.CARD_GRID[:2]
        clicks = []
        confirmed = []
        context = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks)),
        )
        reads = iter(["低优先卡+", "", "低优先卡+"])
        action.wait_for_delete_page = lambda _ctx: True
        action._load_swap_out_options = lambda _ctx: {}
        action._wait_stable_card_name = lambda _ctx: (object(), next(reads))
        action._primary_button_enabled = lambda *_a: True
        action._click_required_ocr = lambda _ctx, _roi, _exp, label: confirmed.append((clicks[-1], label)) or True
        action._wait_for_text = lambda *_a: object()
        action._wait_event_closed = lambda _ctx: True

        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(
                action._delete_matching_card(context, ["首选卡", "低优先卡"], allow_basic=True, from_consult=False)
            )
        self.assertEqual(clicks, [action.CARD_GRID[0], action.CARD_GRID[1], action.CARD_GRID[0]])
        self.assertEqual(confirmed, [(action.CARD_GRID[0], "确认按钮"), (action.CARD_GRID[0], "最终确认按钮")])

    def test_recheck_mismatch_falls_back_to_reclick_instead_of_aborting(self):
        # P1-2 场景 1：last_selected_location == best_location 时首次复核偶发不符 -> 回落重选并成功。
        action = DELETE_CLS()
        action.CARD_GRID = DELETE_CLS.CARD_GRID[:1]
        clicks = []
        recovered = []
        confirmed = []
        context = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks)),
        )
        reads = iter(["首选卡+", "偶发误读卡+", "首选卡+"])
        action.wait_for_delete_page = lambda _ctx: True
        action._load_swap_out_options = lambda _ctx: {}
        action._wait_stable_card_name = lambda _ctx: (object(), next(reads))
        action._primary_button_enabled = lambda *_a: True
        action._recover_delete = lambda *_a: recovered.append(True) or False
        action._click_required_ocr = lambda _ctx, _roi, _exp, label: confirmed.append(label) or True
        action._wait_for_text = lambda *_a: object()
        action._wait_event_closed = lambda _ctx: True

        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._delete_matching_card(context, ["首选卡"], allow_basic=True, from_consult=False))
        self.assertEqual(clicks, [action.CARD_GRID[0], action.CARD_GRID[0]])
        self.assertEqual(recovered, [])
        self.assertEqual(confirmed, ["确认按钮", "最终确认按钮"])

        # P1-2 场景 2：回落重选后仍不符 -> 安全取消返回 False。
        action2 = DELETE_CLS()
        action2.CARD_GRID = DELETE_CLS.CARD_GRID[:1]
        clicks2 = []
        recovered2 = []
        context2 = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks2)),
        )
        reads2 = iter(["首选卡+", "错误卡+", "错误卡+"])
        action2.wait_for_delete_page = lambda _ctx: True
        action2._load_swap_out_options = lambda _ctx: {}
        action2._wait_stable_card_name = lambda _ctx: (object(), next(reads2))
        action2._primary_button_enabled = lambda *_a: True
        action2._recover_delete = lambda *_a: recovered2.append(True) or False
        action2._click_required_ocr = lambda *_a: self.fail("复核持续不符时严禁点击确认")

        with patch.object(COMMON.time, "sleep"):
            self.assertFalse(action2._delete_matching_card(context2, ["首选卡"], allow_basic=True, from_consult=False))
        self.assertEqual(clicks2, [action2.CARD_GRID[0], action2.CARD_GRID[0]])
        self.assertEqual(recovered2, [True])

        # 场景 3：卡名相符但主按钮置灰(_primary_button_enabled=False) -> 回落重选一次再确认。
        action3 = DELETE_CLS()
        action3.CARD_GRID = DELETE_CLS.CARD_GRID[:1]
        clicks3 = []
        context3 = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks3)),
        )
        action3.wait_for_delete_page = lambda _ctx: True
        action3._load_swap_out_options = lambda _ctx: {}
        action3._wait_stable_card_name = lambda _ctx: (object(), "首选卡+")
        action3._primary_button_enabled = lambda *_a: False
        action3._click_required_ocr = lambda *_a: True
        action3._wait_for_text = lambda *_a: object()
        action3._wait_event_closed = lambda _ctx: True

        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action3._delete_matching_card(context3, ["首选卡"], allow_basic=True, from_consult=False))
        self.assertEqual(clicks3, [action3.CARD_GRID[0], action3.CARD_GRID[0]])

    def test_event_delete_custom_badge_and_protect_from_swap_out_blocks_rank0(self):
        # 1) 验证删卡页绿点 ROI=(92,207,124,239) 与换卡页 ROI 隔离。
        clean = _blank_frame(30)
        marked = clean.copy()
        _paint_custom_badge(marked, DELETE_CLS.CUSTOM_BADGE_ROI)
        exchange_only = clean.copy()
        _paint_custom_badge(exchange_only, EXCHANGE_CLS.CUSTOM_BADGE_ROI)
        with hif_patch("cv2", cv2), hif_patch("np", np):
            self.assertFalse(DELETE_CLS._customized_card(clean))
            self.assertTrue(DELETE_CLS._customized_card(marked))
            self.assertFalse(DELETE_CLS._customized_card(exchange_only))
            self.assertIsNone(DELETE_CLS._customized_card(None))

        # 2) 端到端 Schema v2：rank==0 卡设 protect_from_swap_out=True，事件删卡必须跳过定制版转删 rank==1。
        cat = strategy_v2.load_catalog()
        cid0, cid1 = sorted(cat.custom_options_by_card_id)[:2]
        name0, name1 = cat.card_name(cid0), cat.card_name(cid1)
        v2 = copy.deepcopy(json.loads((ROOT / "extensions/hif/defaults/strategy_v2.json").read_text(encoding="utf-8")))
        acq = v2["professions"]["集中"]["acquisition"]
        acq["swap_out_card_ids"] = [cid0, cid1]
        acq["customizations"] = [{"card_id": cid0, "options": [], "protect_from_swap_out": True}]
        self.assertEqual(strategy_v2.validate_strategy_v2(v2, catalog=cat), [])

        with tempfile.TemporaryDirectory(dir=ROOT / "temp") as directory:
            v2_path = pathlib.Path(directory) / "strategy_v2.json"
            v2_path.write_text(json.dumps(v2, ensure_ascii=False), encoding="utf-8")

            base = _blank_frame(35)
            for idx, pos in enumerate(DELETE_CLS.CARD_GRID[:2]):
                _paint_card_cell(base, pos, bright=True, seed=idx + 50)
            frame0 = base.copy()
            _paint_custom_badge(frame0, DELETE_CLS.CUSTOM_BADGE_ROI)
            frame1 = base.copy()

            action = DELETE_CLS()
            action.CARD_GRID = DELETE_CLS.CARD_GRID[:2]
            clicks = []
            deleted = []
            context = _Context({PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
            context.tasker = SimpleNamespace(stopping=False, controller=_make_controller(base, clicks))
            action.wait_for_delete_page = lambda _ctx: True
            action._wait_stable_card_name = lambda _ctx: (
                (frame0, name0) if clicks[-1] == action.CARD_GRID[0] else (frame1, name1)
            )
            action._primary_button_enabled = lambda *_a: True
            action._click_required_ocr = lambda _ctx, _roi, _exp, label: deleted.append((clicks[-1], label)) or True
            action._wait_for_text = lambda *_a: frame1
            action._wait_event_closed = lambda _ctx: True

            with hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
                self.assertTrue(action.run(context, None))
            self.assertEqual(deleted, [(action.CARD_GRID[1], "确认按钮"), (action.CARD_GRID[1], "最终确认按钮")])

            # 3) 全场仅剩受保护定制版时不得借兜底误删，应取消并返回 False。
            action_only = DELETE_CLS()
            action_only.CARD_GRID = DELETE_CLS.CARD_GRID[:1]
            clicks_only = []
            recovered = []
            ctx_only = _Context({PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
            ctx_only.tasker = SimpleNamespace(stopping=False, controller=_make_controller(frame0, clicks_only))
            action_only.wait_for_delete_page = lambda _ctx: True
            action_only._wait_stable_card_name = lambda _ctx: (frame0, name0)
            action_only._recover_delete = lambda *_a: recovered.append(True) or False
            action_only._click_required_ocr = lambda *_a: self.fail("受保护定制卡严禁删除")

            with hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
                self.assertFalse(action_only.run(ctx_only, None))
            self.assertEqual(recovered, [True])

            # 4) 相谈删卡(from_consult=True)不套用 swap_out_options 保护，仍正常删除记录卡 b。
            action_consult = DELETE_CLS()
            action_consult.CARD_GRID = DELETE_CLS.CARD_GRID[:1]
            clicks_c = []
            ctx_c = _Context({PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
            ctx_c.tasker = SimpleNamespace(stopping=False, controller=_make_controller(frame0, clicks_c))
            action_consult.wait_for_delete_page = lambda _ctx: True
            action_consult._wait_stable_card_name = lambda _ctx: (frame0, name0)
            action_consult._primary_button_enabled = lambda *_a: True
            action_consult._click_required_ocr = lambda *_a: True
            action_consult._wait_for_text = lambda *_a: frame0
            action_consult._wait_for_state = lambda *_a: "consult"

            with hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
                self.assertTrue(action_consult.delete_remembered_card(ctx_c, name0))

    def test_custom_badge_rejects_sprechchor_glowstick_and_catalog_hard_negatives(self):
        # H≈53 黄绿荧光棒斜条（旧宽阈值误报 >150px）
        yg_bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[[53, 180, 220]]]), cv2.COLOR_HSV2BGR)[0, 0])
        for cls in (EXCHANGE_CLS, DELETE_CLS):
            with self.subTest(surface=cls.__name__, kind="sprechchor_glowstick"):
                x0, y0, x1, y1 = cls.CUSTOM_BADGE_ROI
                frame = _blank_frame(30)
                cv2.line(frame, (x0 - 8, y1 + 6), (x1 + 8, y0 - 6), yg_bgr, 12)
                roi_hsv = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
                legacy_hits = cv2.countNonZero(cv2.inRange(roi_hsv, np.array([35, 100, 100]), np.array([90, 255, 255])))
                self.assertGreater(legacy_hits, 150)
                with hif_patch("cv2", cv2), hif_patch("np", np):
                    self.assertFalse(cls._customized_card(frame))

            with self.subTest(surface=cls.__name__, kind="solid_emerald_and_digitless"):
                x0, y0, x1, y1 = cls.CUSTOM_BADGE_ROI
                cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
                solid = _blank_frame(30)
                solid[y0 - 40 : y1 + 40, x0 - 40 : x1 + 40] = (108, 199, 56)
                no_digit = _blank_frame(30)
                cv2.circle(no_digit, (cx, cy), 13, (108, 199, 56), -1)
                with hif_patch("cv2", cv2), hif_patch("np", np):
                    self.assertFalse(cls._customized_card(solid))
                    self.assertFalse(cls._customized_card(no_digit))

        icons_dir = ROOT / "assets" / "resource" / "base" / "image" / "hif" / "hif_card_icons"
        for cid, thumb_box, cls in (
            (87, (35, 266, 143, 143), EXCHANGE_CLS),
            (419, (35, 266, 143, 143), EXCHANGE_CLS),
            (788, (35, 266, 143, 143), EXCHANGE_CLS),
            (926, (35, 266, 143, 143), EXCHANGE_CLS),
            (87, (35, 111, 143, 143), DELETE_CLS),
            (419, (35, 111, 143, 143), DELETE_CLS),
        ):
            icon_path = icons_dir / f"{cid}.webp"
            if not icon_path.is_file():
                continue
            icon = cv2.imdecode(np.frombuffer(icon_path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
            self.assertIsNotNone(icon, str(icon_path))
            resized = cv2.resize(icon, (143, 143), interpolation=cv2.INTER_AREA)
            frame = _blank_frame(30)
            tx, ty, tw, th = thumb_box
            frame[ty : ty + th, tx : tx + tw] = resized
            with self.subTest(card_id=cid, surface=cls.__name__), hif_patch("cv2", cv2), hif_patch("np", np):
                self.assertFalse(cls._customized_card(frame))

    def test_event_delete_prefers_uncustomized_version_in_target_and_fallback(self):
        base = _blank_frame(35)
        for idx, pos in enumerate(DELETE_CLS.CARD_GRID[:2]):
            _paint_card_cell(base, pos, bright=True, seed=idx + 60)
        frame_custom = base.copy()
        _paint_custom_badge(frame_custom, DELETE_CLS.CUSTOM_BADGE_ROI)
        frame_plain = base.copy()

        for targets in (["スポットライト"], ["不存在卡"]):
            with self.subTest(targets=targets):
                action = DELETE_CLS()
                action.CARD_GRID = DELETE_CLS.CARD_GRID[:2]
                clicks = []
                deleted = []
                ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=_make_controller(base, clicks)))
                action.wait_for_delete_page = lambda _ctx: True
                action._load_swap_out_options = lambda _ctx: {"スポットライト": (True, True)}
                action._wait_stable_card_name = lambda _ctx: (
                    (frame_custom if clicks[-1] == action.CARD_GRID[0] else frame_plain),
                    "スポットライト+",
                )
                action._primary_button_enabled = lambda *_a: True
                action._click_required_ocr = lambda _ctx, _roi, _exp, label: deleted.append((clicks[-1], label)) or True
                action._wait_for_text = lambda *_a: frame_plain
                action._wait_event_closed = lambda _ctx: True

                with hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
                    self.assertTrue(action._delete_matching_card(ctx, targets, allow_basic=True, from_consult=False))
                self.assertEqual(deleted, [(action.CARD_GRID[1], "确认按钮"), (action.CARD_GRID[1], "最终确认按钮")])

    def test_toggle_guard_skips_double_click_when_target_already_selected(self):
        # 情况 A：末格命中目标且主钮亮橙 -> 仅点一次该格，不双击反选。
        action_a = DELETE_CLS()
        action_a.CARD_GRID = DELETE_CLS.CARD_GRID[:2]
        clicks_a = []
        ctx_a = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks_a)))
        action_a.wait_for_delete_page = lambda _ctx: True
        action_a._load_swap_out_options = lambda _ctx: {}
        action_a._wait_stable_card_name = lambda _ctx: (
            object(),
            "其他卡+" if clicks_a[-1] == action_a.CARD_GRID[0] else "目标卡+",
        )
        action_a._primary_button_enabled = lambda *_a: True
        action_a._click_required_ocr = lambda *_a: True
        action_a._wait_for_text = lambda *_a: object()
        action_a._wait_event_closed = lambda _ctx: True

        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action_a._delete_matching_card(ctx_a, ["目标卡"], allow_basic=True, from_consult=False))
        self.assertEqual(clicks_a, [action_a.CARD_GRID[0], action_a.CARD_GRID[1]])

        # 情况 B：格 0 命中次优目标，继续扫格 1 后须回点格 0 重新选中。
        action_b = DELETE_CLS()
        action_b.CARD_GRID = DELETE_CLS.CARD_GRID[:2]
        clicks_b = []
        ctx_b = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks_b)))
        action_b.wait_for_delete_page = lambda _ctx: True
        action_b._load_swap_out_options = lambda _ctx: {}
        action_b._wait_stable_card_name = lambda _ctx: (
            object(),
            "次选卡+" if clicks_b[-1] == action_b.CARD_GRID[0] else "其他卡+",
        )
        action_b._primary_button_enabled = lambda *_a: True
        action_b._click_required_ocr = lambda *_a: True
        action_b._wait_for_text = lambda *_a: object()
        action_b._wait_event_closed = lambda _ctx: True

        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(
                action_b._delete_matching_card(ctx_b, ["首选卡", "次选卡"], allow_basic=True, from_consult=False)
            )
        self.assertEqual(clicks_b, [action_b.CARD_GRID[0], action_b.CARD_GRID[1], action_b.CARD_GRID[0]])


class CardDeleteDialogAndOverlayHardeningTest(_HardeningBase):
    def test_high_dual_card_confirm_dialog_and_decision_buttons(self):
        for title_text, confirm_text in (("スキルカード削除", "決定"), ("削除確認", "はい")):
            with self.subTest(title=title_text, confirm=confirm_text):
                btn_box = [440, 1135, 180, 50]
                frame = _blank_frame(30)
                _paint_button(frame, btn_box, (25, 145, 255))
                clicks = []
                phase = ["select"]

                def post_click(x, y):
                    clicks.append((x, y))
                    if (x, y) == (530, 1160):
                        phase[0] = "confirm" if phase[0] == "select" else "done"
                    return SimpleNamespace(wait=lambda: None)

                def recognize(node, _image, pipeline_override=None):
                    if node == DELETE_CLS.EVENT_FLAG_NODE:
                        return SimpleNamespace(hit=phase[0] != "done")
                    cfg = (pipeline_override or {}).get(SCORE_NODE, {})
                    roi = cfg.get("roi")
                    if roi == DELETE_CLS.DELETE_TITLE_ROI:
                        return _ocr_result("削除", [20, 20, 80, 40]) if phase[0] == "select" else _ocr_miss()
                    if roi == DELETE_CLS.CONFIRM_TITLE_ROI:
                        # 高双卡预览弹窗标题位于 y=200（180..720 范围内）。
                        return _ocr_result(title_text, [140, 200, 400, 48]) if phase[0] == "confirm" else _ocr_miss()
                    if roi == DELETE_CLS.DELETE_ROI:
                        if phase[0] == "select":
                            return _ocr_result("削除", btn_box)
                        if phase[0] == "confirm":
                            return _ocr_result(confirm_text, btn_box)
                    return _ocr_miss()

                context = SimpleNamespace(
                    tasker=SimpleNamespace(
                        stopping=False,
                        controller=SimpleNamespace(
                            post_click=post_click,
                            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame)),
                        ),
                    ),
                    run_recognition=recognize,
                )
                action = DELETE_CLS()
                action.CARD_GRID = DELETE_CLS.CARD_GRID[:1]
                action._selectable_slots = lambda _img: [0]
                action._cell_selectable = lambda _img, _pos: True
                action._load_swap_out_options = lambda _ctx: {}
                action._wait_stable_card_name = lambda _ctx: (frame, "基本卡+")

                with hif_patch("cv2", cv2), hif_patch("np", np), patch.object(COMMON.time, "sleep"):
                    self.assertTrue(action._delete_matching_card(context, ["基本卡"], allow_basic=True, from_consult=False))
                self.assertEqual(clicks.count((530, 1160)), 2)

    def test_no_confirm_dialog_jumps_directly_to_card_get_or_result_overlay(self):
        cases = (
            ("card_get_prompt", DELETE_CLS.CARD_GET_PROMPT_ROI, "受け取るスキルカードを選んでください"),
            ("result_acquired", DELETE_CLS.RESULT_OVERLAY_ROI, "アピールの基本を獲得しました"),
            ("result_deleted", DELETE_CLS.RESULT_OVERLAY_ROI, "アピールの基本を削除しました"),
        )
        for name, hit_roi, hit_text in cases:
            with self.subTest(case=name):
                clicks = []
                ocr_calls = []
                phase = ["select"]

                def post_click(x, y):
                    clicks.append((x, y))
                    if (x, y) == (360, 1160):
                        phase[0] = "after"
                    return SimpleNamespace(wait=lambda: None)

                def recognize(_node, _image, pipeline_override=None):
                    cfg = (pipeline_override or {}).get(SCORE_NODE, {})
                    roi = cfg.get("roi")
                    ocr_calls.append(roi)
                    if roi == DELETE_CLS.DELETE_TITLE_ROI:
                        return _ocr_result("削除", [20, 20, 80, 40]) if phase[0] == "select" else _ocr_miss()
                    if roi == DELETE_CLS.DELETE_ROI:
                        return _ocr_result("削除", [280, 1135, 160, 50]) if phase[0] == "select" else _ocr_miss()
                    if roi == hit_roi and phase[0] == "after":
                        return _ocr_result(hit_text, [120, hit_roi[1] + 20, 420, 45])
                    return _ocr_miss()

                context = SimpleNamespace(
                    tasker=SimpleNamespace(
                        stopping=False,
                        controller=SimpleNamespace(
                            post_click=post_click,
                            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())),
                        ),
                    ),
                    run_recognition=recognize,
                )
                action = DELETE_CLS()
                action.CARD_GRID = DELETE_CLS.CARD_GRID[:1]
                action._load_swap_out_options = lambda _ctx: {}
                action._wait_stable_card_name = lambda _ctx: (object(), "目标卡+")

                with patch.object(COMMON.time, "sleep"):
                    self.assertTrue(action._delete_matching_card(context, ["目标卡"], allow_basic=True, from_consult=False))
                # 仅点击一次削除，无二次确认弹窗即早退返回 True。
                self.assertEqual(clicks.count((360, 1160)), 1)
                self.assertLess(ocr_calls.count(DELETE_CLS.CONFIRM_TITLE_ROI), 6)

    def test_consult_no_confirm_dialog_direct_return_to_consult_exits_early(self):
        clicks = []
        phase = ["select"]

        def post_click(x, y):
            clicks.append((x, y))
            if (x, y) == (550, 1160):
                phase[0] = "consult"
            return SimpleNamespace(wait=lambda: None)

        def recognize(_node, _image, pipeline_override=None):
            cfg = (pipeline_override or {}).get(SCORE_NODE, {})
            roi = cfg.get("roi")
            if phase[0] == "select":
                if roi == DELETE_CLS.DELETE_TITLE_ROI:
                    return _ocr_result("削除", [20, 20, 80, 40])
                if roi == DELETE_CLS.DELETE_ROI:
                    return _ocr_result("削除", [460, 1135, 180, 50])
            else:
                if roi == DELETE_CLS.CONSULT_TITLE_ROI:
                    return _ocr_result("相談", [20, 20, 90, 50])
                if roi == DELETE_CLS.CONSULT_DETAIL_ROI:
                    return _ocr_result("Pポイント交換するものを選んでください", [60, 260, 500, 60])
            return _ocr_miss()

        ctx = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(
                    post_click=post_click,
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())),
                ),
            ),
            run_recognition=recognize,
        )
        action = DELETE_CLS()
        action.CARD_GRID = DELETE_CLS.CARD_GRID[:1]
        action._wait_stable_card_name = lambda _ctx: (object(), "記録カードB+")

        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action.delete_remembered_card(ctx, "記録カードB"))
        self.assertEqual(clicks.count((550, 1160)), 1)

    def test_wait_event_closed_handles_translucent_result_overlay_over_delete_icon(self):
        # P1-4: 背景 delete_icon 仍命中(hit=True)，但半透明结果浮层或领卡提示已出现 -> 正常收口返回 True。
        overlays = (
            (DELETE_CLS.RESULT_OVERLAY_ROI, "アピールの基本を削除しました"),
            (DELETE_CLS.RESULT_OVERLAY_ROI, "脚光をコピーしました"),
            (DELETE_CLS.RESULT_OVERLAY_ROI, "国民的アイドルを獲得しました"),
            (DELETE_CLS.RESULT_OVERLAY_ROI, "脚光を強化しました"),
            (DELETE_CLS.CARD_GET_PROMPT_ROI, "受け取るスキルカードを選んでください"),
        )
        for hit_roi, text in overlays:
            with self.subTest(text=text):
                action = DELETE_CLS()

                def recognize(node, _image, pipeline_override=None):
                    if node == action.EVENT_FLAG_NODE:
                        return SimpleNamespace(hit=True)
                    cfg = (pipeline_override or {}).get(SCORE_NODE, {})
                    if cfg.get("roi") == hit_roi:
                        return _ocr_result(text, [100, hit_roi[1] + 20, 400, 40])
                    return _ocr_miss()

                context = SimpleNamespace(
                    tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), [])),
                    run_recognition=recognize,
                )
                with patch.object(COMMON.time, "sleep"):
                    self.assertTrue(action._wait_event_closed(context))

        # 负向校验：delete_icon 仍在且无结果浮层时不应误收口。
        action_stuck = DELETE_CLS()
        action_stuck.STATE_TIMEOUT = 1.0
        clock = _StepClock(0.3)
        ctx_stuck = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), [])),
            run_recognition=lambda node, _img, **_kw: (
                SimpleNamespace(hit=True) if node == action_stuck.EVENT_FLAG_NODE else _ocr_miss()
            ),
        )
        with patch.object(DECK.time, "time", side_effect=clock.time), patch.object(COMMON.time, "sleep"):
            self.assertFalse(action_stuck._wait_event_closed(ctx_stuck))


class CardCopyAutoInheritanceHardeningTest(_HardeningBase):
    def test_copy_inherits_4x4_scroll_no_swap_out_protection_and_overlay_close(self):
        self.assertIs(COPY_CLS.RESPECT_SWAP_OUT_OPTIONS, False)
        self.assertEqual(COPY_CLS.CONFIRM_BUTTON_EXPECTED, "コピー|复制|複製|決定|はい")
        self.assertEqual(len(COPY_CLS.CARD_GRID), 16)

        # 1) 即使存在 swap_out_options 保护，复制卡事件仍允许复制已定制卡，且支持第 5 行滚动 + 防 toggle 双击。
        action = COPY_CLS()
        row5_y = action.ROW_CENTER_Y0 + 4 * action.ROW_PITCH - 147
        target_pos = (action.COLUMN_X[3], row5_y)
        btn_box = [280, 1135, 160, 50]
        page0 = _delete_deck_image(0, seed=21)
        page1 = _delete_deck_image(147, seed=21)
        _paint_button(page0, btn_box, (25, 145, 255))
        _paint_button(page1, btn_box, (25, 145, 255))
        _paint_custom_badge(page1, action.CUSTOM_BADGE_ROI)

        clicks = []
        swipes = []
        current_frame = [page0]
        phase = ["select"]

        def post_click(x, y):
            clicks.append((x, y))
            if (x, y) == (360, 1160):
                phase[0] = "confirm" if phase[0] == "select" else "overlay"
            return SimpleNamespace(wait=lambda: None)

        def recognize(node, _image, pipeline_override=None):
            if node == action.EVENT_FLAG_NODE:
                # 模拟复制完成后半透明浮层叠在背景 copy_flag 上。
                return SimpleNamespace(hit=True)
            cfg = (pipeline_override or {}).get(SCORE_NODE, {})
            roi = cfg.get("roi")
            if roi == action.DELETE_TITLE_ROI:
                return _ocr_result("コピー", [20, 20, 80, 40]) if phase[0] == "select" else _ocr_miss()
            if roi == action.CONFIRM_TITLE_ROI:
                return _ocr_result("スキルカードコピー", [140, 220, 400, 48]) if phase[0] == "confirm" else _ocr_miss()
            if roi == action.DELETE_ROI:
                if phase[0] == "select":
                    return _ocr_result("コピー", btn_box)
                if phase[0] == "confirm":
                    return _ocr_result("決定", btn_box)
            if roi == action.RESULT_OVERLAY_ROI and phase[0] == "overlay":
                return _ocr_result("脚光+をコピーしました", [100, 930, 420, 45])
            return _ocr_miss()

        context = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(
                    post_click=post_click,
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: current_frame[0])),
                ),
            ),
            run_recognition=recognize,
        )

        names_p0 = {pos: f"一页卡{i}" for i, pos in enumerate(action.CARD_GRID)}
        names_p1 = {(x, row5_y): f"二页卡{c}" for c, x in enumerate(action.COLUMN_X)}
        names_p1[target_pos] = "脚光+"

        def scroll(_ctx, direction):
            swipes.append(direction)
            if direction > 0 and action._list_offset == 0:
                action._list_offset = 147
                current_frame[0] = page1
                return 147
            return 0

        action._scroll_list = scroll
        action._load_swap_out_options = lambda _ctx: {"脚光": (True, False)}
        action._wait_stable_card_name = lambda _ctx: (
            current_frame[0],
            (names_p0 if action._list_offset == 0 else names_p1)[clicks[-1]],
        )

        with hif_patch("cv2", cv2), hif_patch("np", np), \
                patch.object(SWAP_CLS, "_load_swap_want", return_value=[{"name": "脚光+"}]), \
                patch.object(COMMON.time, "sleep"):
            self.assertTrue(action.run(context, None))
        # 非最高 3 次定制须滑至列表底确认无更高副本，末格命中仍防 toggle 双击
        self.assertEqual(swipes, [1, 1])
        self.assertEqual(clicks.count(target_pos), 1)
        self.assertEqual(clicks.count((360, 1160)), 2)

        # 2) 验证复制卡继承避戻す逻辑。
        cancel_clicks = []
        ctx_revert = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=_make_controller(object(), cancel_clicks)),
            run_recognition=lambda _n, _i, pipeline_override=None: (
                _ocr_result("戻す", [140, 1125, 140, 60])
                if (pipeline_override or {}).get(SCORE_NODE, {}).get("roi") == action.REVERT_ROI
                else _ocr_miss()
            ),
        )
        self.assertFalse(action._click_cancel(ctx_revert, object()))
        self.assertEqual(cancel_clicks, [])

    def test_copy_no_confirm_dialog_and_disabled_button_inherited(self):
        box = [280, 1135, 160, 50]
        white = _blank_frame(30)
        _paint_button(white, box, (245, 245, 245))
        orange = _blank_frame(30)
        _paint_button(orange, box, (25, 145, 255))
        with hif_patch("cv2", cv2), hif_patch("np", np):
            self.assertFalse(COPY_CLS._is_button_enabled(white, box))
            self.assertTrue(COPY_CLS._is_button_enabled(orange, box))

        clicks = []
        phase = ["select"]

        def post_click(x, y):
            clicks.append((x, y))
            if (x, y) == (360, 1160):
                phase[0] = "card_get"
            return SimpleNamespace(wait=lambda: None)

        def recognize(_node, _image, pipeline_override=None):
            cfg = (pipeline_override or {}).get(SCORE_NODE, {})
            roi = cfg.get("roi")
            if phase[0] == "select":
                if roi == COPY_CLS.DELETE_TITLE_ROI:
                    return _ocr_result("コピー", [20, 20, 80, 40])
                if roi == COPY_CLS.DELETE_ROI:
                    return _ocr_result("コピー", box)
            elif roi == COPY_CLS.CARD_GET_PROMPT_ROI:
                return _ocr_result("受け取るスキルカードを選んでください", [80, 520, 500, 50])
            return _ocr_miss()

        ctx = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(
                    post_click=post_click,
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())),
                ),
            ),
            run_recognition=recognize,
        )
        action = COPY_CLS()
        action.CARD_GRID = COPY_CLS.CARD_GRID[:1]
        action._wait_stable_card_name = lambda _ctx: (object(), "脚光+")
        with patch.object(SWAP_CLS, "_load_swap_want", return_value=[{"name": "脚光+"}]), \
                patch.object(COMMON.time, "sleep"):
            self.assertTrue(action.run(ctx, None))
        self.assertEqual(clicks.count((360, 1160)), 1)


class ExchangeAutoHardeningAndIsolationTest(_HardeningBase):
    def test_exchange_page_visible_prevents_false_close_while_exchange_icon_present(self):
        # exchange_icon 仍在且无弹窗/浮层时，即使 ExchangeFlag(choose_move_cards) 为 False 也不得假关闭。
        def reco_still_open(node, _image, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentityMatch":
                return SimpleNamespace(hit=True)
            if node == "ProduceHIF__ProduceHIFExchangeFlag":
                return SimpleNamespace(hit=False)
            return _ocr_miss()

        ctx_open = _Context({n: {"enabled": True} for n in EXCHANGE_CLS.CHANGE_DIALOG_NODES})
        ctx_open.tasker = SimpleNamespace(stopping=False, controller=_make_controller(object(), []))
        ctx_open.run_recognition = reco_still_open

        self.assertTrue(EXCHANGE_CLS._exchange_page_visible(ctx_open, object()))
        action = EXCHANGE_CLS()
        action.PAGE_CLOSE_TIMEOUT = 1.0
        clock = _StepClock(0.3)
        with patch.object(DECK.time, "time", side_effect=clock.time), patch.object(COMMON.time, "sleep"):
            self.assertFalse(action._wait_exchange_closed(ctx_open))

        # 各种合法离开信号均能正常结束 _wait_exchange_closed：
        # (a) exchange_icon 消失；(b) CHANGE_DIALOG_NODES 命中；(c) 确认标题/结果 OCR 命中。
        for mode in ("icon_gone", "dialog_node", "title_ocr", "result_ocr"):
            with self.subTest(close_signal=mode):
                def recognize(node, _image, pipeline_override=None, _mode=mode):
                    if node == "ProduceHIF__ProduceIdentityMatch":
                        return SimpleNamespace(hit=_mode != "icon_gone")
                    if node == "ProduceHIF__ProduceChangeDialog" and _mode == "dialog_node":
                        return SimpleNamespace(hit=True)
                    cfg = (pipeline_override or {}).get(SCORE_NODE, {})
                    roi = cfg.get("roi")
                    if _mode == "title_ocr" and roi == EXCHANGE_CLS.CHANGE_DIALOG_TITLE_ROI:
                        return _ocr_result("スキルカードチェンジ確認", [100, 220, 380, 45])
                    if _mode == "result_ocr" and roi == EXCHANGE_CLS.CHANGE_RESULT_ROI:
                        return _ocr_result("脚光+にチェンジしました", [100, 950, 420, 45])
                    return _ocr_miss()

                ctx = _Context({n: {"enabled": True} for n in EXCHANGE_CLS.CHANGE_DIALOG_NODES})
                ctx.tasker = SimpleNamespace(stopping=False, controller=_make_controller(object(), []))
                ctx.run_recognition = recognize
                with patch.object(COMMON.time, "sleep"):
                    self.assertTrue(EXCHANGE_CLS()._wait_exchange_closed(ctx))

    def test_select_change_card_get_prompt_closes_exchange_even_with_exchange_icon(self):
        # P1-5: セレクトチェンジ点选后跳 3 选 1 领卡页(受け取る.+を選)，即便顶部 exchange_icon 仍可见也须正常收口。
        def recognize(node, _image, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentityMatch":
                return SimpleNamespace(hit=True)
            cfg = (pipeline_override or {}).get(SCORE_NODE, {})
            if cfg.get("roi") == EXCHANGE_CLS.CHANGE_CARD_GET_ROI:
                return _ocr_result("受け取るスキルカードを選んでください", [80, 520, 500, 50])
            return _ocr_miss()

        ctx = _Context({n: {"enabled": True} for n in EXCHANGE_CLS.CHANGE_DIALOG_NODES})
        ctx.tasker = SimpleNamespace(stopping=False, controller=_make_controller(object(), []))
        ctx.run_recognition = recognize

        self.assertTrue(EXCHANGE_CLS._exchange_transition_visible(ctx, object()))
        self.assertFalse(EXCHANGE_CLS._exchange_page_visible(ctx, object()))
        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(EXCHANGE_CLS()._wait_exchange_closed(ctx))

    def test_random_event_exchange_does_not_pollute_lesson_ab_or_count(self):
        # 随机事件独立进入 ExchangeAuto（未经过 CardSwapAuto，_delete_card_swap_active=False）：
        # 不查 a、不触发两轮扫描、不推进 _delete_card_exchange_count、不修改 a/b。
        SWAP_CLS._delete_card_exchange_count = 1
        SWAP_CLS._delete_card_a = "脚光"
        SWAP_CLS._delete_card_b = "魅惑の視線"
        SWAP_CLS._delete_card_swap_active = False

        clicks = []
        ctx = _Context({
            SWAP_CLS.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE: {"enabled": True},
            PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2},
        })
        ctx.tasker = SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks))

        action = EXCHANGE_CLS()
        action.CARD_GRID = [(10, 10), (20, 20)]
        names = {(10, 10): "脚光+", (20, 20): "パフォーマンスの基本"}
        action._wait_stable_name = lambda _ctx: (object(), names[clicks[-1]])
        action._customized_card = lambda _img: False
        action._click_text = lambda *_a: True
        action._wait_exchange_closed = lambda _ctx: True

        with patch.object(COMMON, "_hif_load_personal_config", return_value={"swap_out_priority_profiles": {"集中": []}}), \
                patch.object(COMMON.time, "sleep"):
            targets = action._replacement_targets(ctx)
            self.assertEqual(targets, [action.TARGET])
            self.assertTrue(action.run(ctx, None))

        # 命中基本卡直换(20,20)，未动 a/b 且计数保持为 1。
        self.assertEqual(clicks, [(10, 10), (20, 20)])
        self.assertEqual(SWAP_CLS._delete_card_exchange_count, 1)
        self.assertEqual(SWAP_CLS._delete_card_a, "脚光")
        self.assertEqual(SWAP_CLS._delete_card_b, "魅惑の視線")
        self.assertFalse(SWAP_CLS._delete_card_swap_active)

    def test_lesson_swap_arms_on_exit_and_advances_once_in_same_task(self):
        argv = SimpleNamespace(task_detail=SimpleNamespace(task_id=101))
        ctx = _Context({SWAP_CLS.SECOND_SWAP_CONSULT_DELETE_NODE: {"enabled": True}})
        ctx.tasker = SimpleNamespace(stopping=False, controller=_make_controller(object(), []))

        swap_action = SWAP_CLS()
        swap_action._candidate_slots = lambda _ctx: [(224, 902)]
        swap_action._read_candidate_card = lambda _ctx, _pos: "脚光+"
        swap_action._click_next = lambda _ctx: None

        self.assertTrue(swap_action.run(ctx, argv))
        self.assertEqual(SWAP_CLS._delete_card_a, "脚光")
        self.assertTrue(SWAP_CLS._delete_card_swap_active)
        self.assertEqual(SWAP_CLS._delete_card_swap_task_id, 101)

        token = COMMON._CURRENT_TASK_ID.set(101)
        try:
            exchange = EXCHANGE_CLS()
            exchange._click_text = lambda *_a: True
            exchange._wait_exchange_closed = lambda _ctx: True
            with patch.object(COMMON.time, "sleep"):
                self.assertTrue(exchange._confirm_exchange(ctx, object()))
            self.assertEqual(SWAP_CLS._delete_card_exchange_count, 1)
            self.assertFalse(SWAP_CLS._delete_card_swap_active)
            self.assertIsNone(SWAP_CLS._delete_card_swap_task_id)

            # 同任务紧接着再发生随机换卡，不再推进计数。
            with patch.object(COMMON.time, "sleep"):
                self.assertTrue(exchange._confirm_exchange(ctx, object()))
            self.assertEqual(SWAP_CLS._delete_card_exchange_count, 1)
        finally:
            COMMON._CURRENT_TASK_ID.reset(token)

    def test_cross_task_id_exchange_does_not_consume_or_pollute_previous_task_state(self):
        # P1-5: 任务 101 激活换卡标记后，新任务 202 触发 ExchangeAuto 既不匹配旧 a 也不递增计数。
        argv1 = SimpleNamespace(task_detail=SimpleNamespace(task_id=101))
        argv2 = SimpleNamespace(task_detail=SimpleNamespace(task_id=202))
        ctx_swap = _Context({SWAP_CLS.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE: {"enabled": True}})
        ctx_swap.tasker = SimpleNamespace(stopping=False, controller=_make_controller(object(), []))

        swap_action = SWAP_CLS()
        swap_action._candidate_slots = lambda _ctx: [(224, 902)]
        swap_action._read_candidate_card = lambda _ctx, _pos: "脚光+"
        swap_action._click_next = lambda _ctx: None
        self.assertTrue(swap_action.run(ctx_swap, argv1))
        SWAP_CLS._delete_card_exchange_count = 1
        self.assertEqual(SWAP_CLS._delete_card_swap_task_id, 101)

        clicks = []
        ctx_ex = _Context({
            SWAP_CLS.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE: {"enabled": True},
            PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2},
        })
        ctx_ex.tasker = SimpleNamespace(stopping=False, controller=_make_controller(object(), clicks))
        exchange = EXCHANGE_CLS()
        exchange.CARD_GRID = [(10, 10), (20, 20)]
        names = {(10, 10): "脚光+", (20, 20): "パフォーマンスの基本"}
        exchange._wait_stable_name = lambda _ctx: (object(), names[clicks[-1]])
        exchange._customized_card = lambda _img: False
        exchange._click_text = lambda *_a: True
        exchange._wait_exchange_closed = lambda _ctx: True

        with patch.object(COMMON, "_hif_load_personal_config", return_value={"swap_out_priority_profiles": {"集中": []}}), \
                patch.object(COMMON.time, "sleep"):
            self.assertTrue(exchange.run(ctx_ex, argv2))

        # 跨任务不查旧 a="脚光"，直接命中基本卡且不递增计数，并顺带清空陈旧标记。
        self.assertEqual(clicks, [(10, 10), (20, 20)])
        self.assertEqual(SWAP_CLS._delete_card_exchange_count, 1)
        self.assertEqual(SWAP_CLS._delete_card_a, "脚光")
        self.assertFalse(SWAP_CLS._delete_card_swap_active)
        self.assertIsNone(SWAP_CLS._delete_card_swap_task_id)

    def test_card_swap_stop_mid_scan_does_not_arm_or_leak_active_flag(self):
        # 即使之前遗留 True，CardSwapAuto 入口先清零，扫描中途停止后返回 False 且绝不重新置位。
        argv = SimpleNamespace(task_detail=SimpleNamespace(task_id=303))
        SWAP_CLS._delete_card_swap_active = True
        SWAP_CLS._delete_card_swap_task_id = 303
        tasker = SimpleNamespace(stopping=False, controller=_make_controller(object(), []))
        ctx = _Context({SWAP_CLS.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE: {"enabled": True}})
        ctx.tasker = tasker

        swap_action = SWAP_CLS()
        swap_action._candidate_slots = lambda _ctx: [(224, 902)]

        def stop_on_read(_ctx, _pos):
            tasker.stopping = True
            return "脚光+"

        swap_action._read_candidate_card = stop_on_read
        swap_action._click_next = lambda _ctx: self.fail("停止后不应点次へ")

        self.assertFalse(swap_action.run(ctx, argv))
        self.assertFalse(SWAP_CLS._delete_card_swap_active)
        self.assertIsNone(SWAP_CLS._delete_card_swap_task_id)

    def test_reset_delete_card_state_clears_active_flag_and_task_id(self):
        SWAP_CLS._delete_card_exchange_count = 2
        SWAP_CLS._delete_card_a = "脚光"
        SWAP_CLS._delete_card_b = "魅惑の視線"
        SWAP_CLS._delete_card_delete_attempted = True
        SWAP_CLS._delete_card_swap_active = True
        SWAP_CLS._delete_card_swap_task_id = 999

        SWAP_CLS.reset_delete_card_state()
        self.assertEqual(SWAP_CLS._delete_card_exchange_count, 0)
        self.assertIsNone(SWAP_CLS._delete_card_a)
        self.assertIsNone(SWAP_CLS._delete_card_b)
        self.assertFalse(SWAP_CLS._delete_card_delete_attempted)
        self.assertFalse(SWAP_CLS._delete_card_swap_active)
        self.assertIsNone(SWAP_CLS._delete_card_swap_task_id)


if __name__ == "__main__":
    unittest.main()
