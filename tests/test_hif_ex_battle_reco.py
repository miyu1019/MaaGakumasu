"""Wave 2B 切片 1 回归单测：battle_recognition.py 全部新加固路径与精审边界。"""
from __future__ import annotations

import sys
import math
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from extensions.hif import battle_vision as bv

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

# 保留真实 numpy 与 cv2，按生产运行时语义完整覆盖视觉快捷路径、面板定位、NCC 与紧裁补读。
_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
RECO = _MODS["battle_recognition"]
PRODUCE = _MODS["produce"]

# 隔离仓库公共默认策略，避免依赖本机私有 config/hif/strategy_v2.json。
COMMON.STRATEGY_V2_CONFIG_PATH = str(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json")

_EXTRA_BLUE_BGR = (245, 175, 40)


class _FakeClock:
    def __init__(self, start: float = 0.0):
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += float(dt)
        return self.t


def _blank_frame(fill: int = 40) -> np.ndarray:
    return np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), fill, dtype=np.uint8)


def _det(label: str, box: list[int], score: float = 0.92) -> NS:
    return NS(label=label, box=list(box), score=score)


def _ocr_item(text: str, box: list[int] | None = None, **extra) -> NS:
    data = {"text": text, "box": [0, 0, 30, 20] if box is None else list(box)}
    data.update(extra)
    return NS(**data)


def _make_extra_turn_pill_frame(variant: str = "+2") -> np.ndarray:
    """构造 720×1280 额外回合白底蓝字胶囊帧（四内边白带完整，供紧裁与三态判别）。"""
    img = _blank_frame(25)
    rx, ry, rw, rh = bv.EXTRA_TURN_ROI
    img[ry + 2 : ry + rh - 3, rx + 2 : rx + rw - 4] = (252, 252, 252)
    img[ry + 17 : ry + 21, rx + 11 : rx + 21] = _EXTRA_BLUE_BGR
    img[ry + 13 : ry + 25, rx + 15 : rx + 18] = _EXTRA_BLUE_BGR
    if variant == "+2":
        img[ry + 11 : ry + 15, rx + 24 : rx + 38] = _EXTRA_BLUE_BGR
        img[ry + 15 : ry + 20, rx + 32 : rx + 38] = _EXTRA_BLUE_BGR
        img[ry + 19 : ry + 23, rx + 24 : rx + 38] = _EXTRA_BLUE_BGR
        img[ry + 23 : ry + 27, rx + 24 : rx + 38] = _EXTRA_BLUE_BGR
    else:
        img[ry + 11 : ry + 27, rx + 26 : rx + 31] = _EXTRA_BLUE_BGR
    return img


def _draw_detail_panel(
    img: np.ndarray,
    *,
    top_y: int = 380,
    bottom_y: int = 820,
    dx: int = 0,
    title_pattern: str | None = None,
) -> None:
    """按 battle_vision.panel_title_roi 几何绘制详情白板及可选暗字标题纹样。"""
    left = 90 + dx
    right = left + 542
    gray = (205, 205, 205)
    white = (252, 252, 252)
    img[top_y:bottom_y, left:right] = white
    img[top_y : top_y + 2, left:right] = gray
    img[top_y:bottom_y, left + 1 : left + 5] = gray
    img[top_y:bottom_y, left + 534 : left + 538] = gray
    if title_pattern == "A":
        img[top_y + 20 : top_y + 38, left + 70 : left + 190] = (30, 30, 30)
    elif title_pattern == "B":
        img[top_y + 20 : top_y + 38, left + 310 : left + 430] = (30, 30, 30)


def _draw_select_badge(img: np.ndarray, box: list[int], *, orange: bool = True) -> None:
    cx = int(box[0] + box[2] / 2)
    color = (40, 150, 245) if orange else (175, 175, 175)
    x0, x1 = max(0, cx - 36), min(img.shape[1], cx + 36)
    img[1116:1148, x0:x1] = color
    if orange and x1 - x0 >= 30:
        img[1126:1138, x0 + 12 : x1 - 12 : 3] = (248, 248, 248)


def _draw_strip_glyphs(
    img: np.ndarray,
    roi: list[int],
    pattern: str,
    *,
    bg: int = 235,
    fg: int = 30,
    dx: int = 0,
    dy: int = 0,
) -> None:
    """在 32px 手牌标题条内区绘制确定性高对比字形（支持暗字与浅底白字及 ±2px 平移）。"""
    x, y, w, h = roi
    img[y : y + h, x : x + w] = bg
    ix, iy, iw, ih = bv.title_inner_roi(roi)
    if pattern == "alpha":
        for col in range(6, iw - 10, 10):
            x0, x1 = ix + col + dx, ix + col + 3 + dx
            y0, y1 = iy + 4 + dy, iy + ih - 4 + dy
            img[y0:y1, x0:x1] = fg
    elif pattern == "beta":
        for row in range(4, ih - 4, 6):
            x0, x1 = ix + 8 + dx, ix + iw - 8 + dx
            y0, y1 = iy + row + dy, iy + row + 2 + dy
            img[y0:y1, x0:x1] = fg
    elif pattern == "sparse_left":
        img[iy + 6 + dy : iy + 18 + dy, ix + 14 + dx : ix + 24 + dx] = fg
    elif pattern == "sparse_right":
        img[iy + 6 + dy : iy + 18 + dy, ix + iw - 28 + dx : ix + iw - 18 + dx] = fg


def _make_action(clock: _FakeClock | None = None):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._hif_debug_enabled = False
    action._is_drink_detail_open = lambda *_a: False
    action._wait_until_playable = lambda *_a, **_k: True
    if clock is not None:
        action._hif_recovery = NS(now=clock.now)
    return action


def _make_ctx(screencap_fn, reco_fn, clicks: list[tuple[int, int]] | None = None):
    click_log = clicks if clicks is not None else []

    def post_click(x: int, y: int):
        click_log.append((x, y))
        return NS(job_id=len(click_log), succeeded=True, wait=lambda: None)

    controller = NS(
        post_click=post_click,
        post_screencap=lambda: NS(wait=lambda: NS(get=screencap_fn)),
    )
    return NS(
        tasker=NS(stopping=False, controller=controller),
        run_recognition=reco_fn,
    )


class OverwideHandBoxTrimTest(unittest.TestCase):
    """覆盖需求 1：YOLO 过宽框裁剪、跨帧 useless 2 帧签名稳定与双卡合并框保护。"""

    def test_card_boxes_trims_high_score_overwide_and_keeps_double_card_merged_box(self):
        action = _make_action()

        # 高分过宽手牌 w=245/255 均裁回 188；低分过宽与双卡合并框 w=320 严禁误裁。
        results = [
            _det("cards", [60, 884, 245, 248], 0.92),
            _det("suggestions", [360, 884, 255, 250], 0.85),
        ]
        kept = action._hif_card_boxes(results)
        self.assertEqual([box for box, _ in kept], [[60, 884, 188, 248], [360, 884, 188, 250]])

        # 低分过宽 (0.72 < 0.80) 与双卡合并框 w=320 原样保留。
        preserved = action._hif_card_boxes([
            _det("cards", [40, 884, 245, 248], 0.72),
            _det("cards", [340, 884, 320, 248], 0.98),
        ])
        self.assertEqual([box for box, _ in preserved], [[40, 884, 245, 248], [340, 884, 320, 248]])

        # 高分过宽 useless(w=245) 经裁剪至 188 后与同槽低分幽灵 cards(w=188) 中心重合(dx=0)并精准压制，
        # 且不误伤右侧独立可用牌。
        suppressed = action._hif_card_boxes([
            _det("useless", [100, 884, 245, 248], 0.95),
            _det("cards", [100, 884, 188, 248], 0.65),
            _det("cards", [320, 884, 188, 248], 0.75),
        ])
        self.assertEqual([box for box, _ in suppressed], [[320, 884, 188, 248]])

        # _hif_label_right 同样对右侧过宽邻牌先裁剪再计算：返回右侧邻牌左缘，忽略同槽过宽 useless。
        lr = action._hif_label_right(
            [100, 884, 188, 248],
            [
                _det("useless", [106, 884, 245, 248], 0.95),
                _det("cards", [240, 884, 245, 248], 0.92),
            ],
        )
        self.assertEqual(lr, 240)

    def test_no_playable_hand_cross_frame_245_to_188_useless_signature_stable(self):
        clock = _FakeClock()
        action = _make_action(clock)
        action._last_turn_count = 6
        img = _blank_frame()
        ctx = _make_ctx(
            lambda: img,
            lambda node, _img, **_k: NS(hit=(node == "ProduceHIF__ProduceRecognitionSkipRound")),
        )

        # 帧 1 为过宽 useless(w=245) + 同槽正常宽低分幽灵 cards(w=188)，帧 2 恢复正常 useless(w=188)：
        # 裁剪后两帧中心均为 194(bucket=10)，2 帧直接稳定放行「游戏内不可用」。
        f1 = [
            _det("useless", [100, 884, 245, 248], 0.92),
            _det("cards", [100, 884, 188, 248], 0.65),
        ]
        f2 = [_det("useless", [100, 884, 188, 248], 0.92)]
        self.assertFalse(action._hif_no_playable_hand(ctx, img, f1, current_turn=6))
        self.assertEqual(action._hif_unusable_count, 1)
        clock.advance(0.2)
        self.assertTrue(action._hif_no_playable_hand(ctx, img, f2, current_turn=6))
        self.assertEqual(action._hif_unusable_count, 2)
        self.assertEqual(action._hif_skip_reason, "游戏内不可用")

        # 双卡合并框 w=320 不误裁：中心 260(bucket=13) 与 w=188 中心 194(bucket=10) 签名不同，不误判连续 2 帧。
        action._reset_hif_recognition()
        self.assertFalse(action._hif_no_playable_hand(ctx, img, [_det("useless", [100, 884, 320, 248], 0.95)], current_turn=6))
        self.assertEqual(action._hif_unusable_count, 1)
        self.assertFalse(action._hif_no_playable_hand(ctx, img, f2, current_turn=6))
        self.assertEqual(action._hif_unusable_count, 1)


class ExtraTurnTightOcrTest(unittest.TestCase):
    """覆盖需求 2：额外回合 +N 蓝墨紧裁 only_rec=True 补读、低分/NaN 拒收、旧桩与全角兼容。"""

    def test_primary_miss_and_low_confidence_fallback_to_tight_roi_only_rec(self):
        frame = _make_extra_turn_pill_frame("+2")
        expected_tight = bv.extra_turn_blue_tight_roi(frame, roi=RECO.BattleRecognitionMixin.EXTRA_TURN_ROI)
        self.assertIsNotNone(expected_tight)

        for label, primary_reco in (
            ("primary_miss", NS(hit=False, filtered_results=[])),
            ("primary_low_score", NS(hit=True, filtered_results=[_ocr_item("+2", score=0.74)])),
            ("primary_low_confidence", NS(hit=True, filtered_results=[_ocr_item("+2", confidence=0.60)])),
        ):
            with self.subTest(case=label):
                calls = []

                def reco(node, _img, pipeline_override=None):
                    ov = pipeline_override[node]
                    calls.append((list(ov["roi"]), ov["only_rec"], ov["threshold"]))
                    if len(calls) == 1:
                        return primary_reco
                    return NS(hit=True, filtered_results=[_ocr_item("+2", score=0.95)])

                ctx = NS(run_recognition=reco)
                self.assertEqual(RECO.BattleRecognitionMixin._read_extra_turn_count(ctx, frame), 2)
                self.assertEqual(
                    calls,
                    [
                        (list(RECO.BattleRecognitionMixin.EXTRA_TURN_ROI), False, 0.75),
                        (expected_tight, True, 0.90),
                    ],
                )

        # 主读 >=0.75 命中时直接返回，不再调用紧裁二次 OCR。
        single_calls = []
        ctx_fast = NS(
            run_recognition=lambda node, _img, pipeline_override=None: (
                single_calls.append(pipeline_override[node]["only_rec"])
                or NS(hit=True, filtered_results=[_ocr_item("+2", score=0.80)])
            )
        )
        self.assertEqual(RECO.BattleRecognitionMixin._read_extra_turn_count(ctx_fast, frame), 2)
        self.assertEqual(single_calls, [False])

        # tight_roi 缺失时安全返 None，不发二次 OCR。
        no_tight_calls = []
        ctx_miss = NS(
            run_recognition=lambda node, _img, pipeline_override=None: (
                no_tight_calls.append(pipeline_override[node]["only_rec"])
                or NS(hit=False, filtered_results=[])
            )
        )
        with patch.object(bv, "extra_turn_blue_tight_roi", return_value=None):
            self.assertIsNone(RECO.BattleRecognitionMixin._read_extra_turn_count(ctx_miss, frame))
        self.assertEqual(no_tight_calls, [False])

    def test_tight_ocr_rejects_low_score_and_nan_and_accepts_legacy_stub_and_fullwidth(self):
        frame = _make_extra_turn_pill_frame("+2")

        # 紧裁补读遇到 0.85(<0.90)、confidence=0.85、NaN、inf 或非法字符串分数全部拒收。
        for bad_kwargs in (
            {"score": 0.85},
            {"confidence": 0.85},
            {"score": math.nan},
            {"score": math.inf},
            {"score": "not-a-float"},
        ):
            with self.subTest(bad=bad_kwargs):
                step = {"n": 0}

                def reco_bad(_node, _img, pipeline_override=None):
                    step["n"] += 1
                    if step["n"] == 1:
                        return NS(hit=False, filtered_results=[])
                    return NS(hit=True, filtered_results=[_ocr_item("+2", **bad_kwargs)])

                self.assertIsNone(RECO.BattleRecognitionMixin._read_extra_turn_count(NS(run_recognition=reco_bad), frame))
                self.assertEqual(step["n"], 2)

        # 主读返回 NaN 时不得误放行，回退紧裁；紧裁若成功(>=0.90)则返回正整数。
        nan_step = {"n": 0}

        def reco_nan_primary(_node, _img, pipeline_override=None):
            nan_step["n"] += 1
            if nan_step["n"] == 1:
                return NS(hit=True, filtered_results=[_ocr_item("+2", score=math.nan)])
            return NS(hit=True, filtered_results=[_ocr_item("＋３", score=0.94)])

        self.assertEqual(RECO.BattleRecognitionMixin._read_extra_turn_count(NS(run_recognition=reco_nan_primary), frame), 3)
        self.assertEqual(nan_step["n"], 2)

        # 兼容无 score/confidence 旧桩（含无 box 与全角 ＋３）以及拆字按 box[0] 排序拼接。
        legacy_primary = NS(
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[NS(text="＋３")])
        )
        self.assertEqual(RECO.BattleRecognitionMixin._read_extra_turn_count(legacy_primary, frame), 3)

        split_step = {"n": 0}

        def reco_split_fullwidth(_node, _img, pipeline_override=None):
            split_step["n"] += 1
            if split_step["n"] == 1:
                return NS(hit=False, filtered_results=[])
            return NS(
                hit=True,
                filtered_results=[
                    _ocr_item("３", box=[25, 0, 15, 20], score=0.95),
                    _ocr_item("＋", box=[5, 0, 15, 20], score=0.96),
                ],
            )

        self.assertEqual(RECO.BattleRecognitionMixin._read_extra_turn_count(NS(run_recognition=reco_split_fullwidth), frame), 3)

        # 拆字任一 token 低于阈值 0.90 即整条拒收。
        bad_split = NS(
            hit=True,
            filtered_results=[
                _ocr_item("＋", box=[5, 0, 15, 20], score=0.96),
                _ocr_item("３", box=[25, 0, 15, 20], score=0.85),
            ],
        )
        self.assertIsNone(RECO.BattleRecognitionMixin._parse_extra_turn_reco(bad_split, min_score=0.90))
        self.assertEqual(
            RECO.BattleRecognitionMixin._parse_extra_turn_reco(
                NS(hit=True, filtered_results=[NS(text=" ＋ ３ ")]),
                min_score=0.90,
            ),
            3,
        )


class FlightInterceptionAndPanelRejectTest(unittest.TestCase):
    """覆盖需求 3：详情白板左右半误框排斥、飞牌 5 帧 / 2.5s 有界放行与出牌级 2 静态误框忽略。"""

    def test_flight_boxes_rejects_both_left_and_right_halves_of_detail_panel(self):
        panel_img = _blank_frame()
        _draw_detail_panel(panel_img, top_y=480, bottom_y=820, dx=0)
        self.assertEqual(bv.panel_title_roi(panel_img), [120, 488, 480, 48])

        left_false_exact = _det("cards", [90, 480, 210, 340], 0.92)   # 命中 is_detail_panel_false_card
        left_false_band = _det("suggestions", [95, 500, 200, 300], 0.88)
        right_false_band = _det("cards", [390, 500, 210, 310], 0.91)  # 详情白板右半误框
        true_above = _det("cards", [240, 310, 180, 220], 0.85)        # y=310 < 488-20，真实飞牌
        true_outside_left = _det("cards", [10, 500, 150, 220], 0.84)  # x=10 < 120-40，真实飞牌

        # 仅含详情白板左半与右半误框时全部排斥。
        self.assertEqual(
            RECO.BattleRecognitionMixin._hif_flight_boxes(
                [left_false_exact, left_false_band, right_false_band], panel_img
            ),
            [],
        )
        self.assertFalse(
            RECO.BattleRecognitionMixin._hif_cards_in_flight(
                [left_false_exact, left_false_band, right_false_band], panel_img
            )
        )

        # 混入白板外真实飞牌时，仅保留真实飞牌。
        kept = RECO.BattleRecognitionMixin._hif_flight_boxes(
            [left_false_exact, right_false_band, true_above, true_outside_left], panel_img
        )
        self.assertEqual(kept, [[240, 310, 180, 220], [10, 500, 150, 220]])

        # 无详情白板时，同坐标左右框均作为正常飞行牌框检出。
        blank = _blank_frame()
        self.assertEqual(
            RECO.BattleRecognitionMixin._hif_flight_boxes([left_false_exact, right_false_band], blank),
            [[90, 480, 210, 340], [390, 500, 210, 310]],
        )

    def test_flight_blocks_hand_releases_static_after_5_frames_and_jitter_after_2_5s(self):
        # 1) 静态舞台误框：前 4 帧拦截，第 5 帧自动放行；同时验证 _is_hand_flashing 与清空重置。
        clock = _FakeClock()
        action = _make_action(clock)
        blank = _blank_frame()
        static_res = [_det("cards", [260, 420, 180, 240], 0.88)]
        hand_box = [100, 885, 188, 248]

        for frame_idx in range(1, 5):
            self.assertTrue(action._is_hand_flashing(blank, [(hand_box, 0.95)], results=static_res))
            self.assertEqual(action._hif_flight_static_count, frame_idx)
            clock.advance(0.2)
        self.assertFalse(action._is_hand_flashing(blank, [(hand_box, 0.95)], results=static_res))
        self.assertEqual(action._hif_flight_static_count, 5)

        # 误框消失后计时与计数清零，后续新飞牌重新开始拦截。
        self.assertFalse(action._hif_flight_blocks_hand([], blank))
        self.assertIsNone(action._hif_flight_started_at)
        self.assertEqual(action._hif_flight_static_count, 0)
        self.assertTrue(action._hif_flight_blocks_hand(static_res, blank))

        # 2) 抖动舞台误框（每帧签名变化，static_count 始终为 1）：<=2.5s 持续拦截，>2.5s 自动放行。
        jitter_clock = _FakeClock()
        jitter_action = _make_action(jitter_clock)
        box_a = [_det("cards", [180, 400, 180, 240], 0.86)]
        box_b = [_det("cards", [340, 520, 180, 240], 0.86)]
        for step, ts in enumerate((0.0, 0.6, 1.2, 1.8, 2.5)):
            jitter_clock.t = ts
            self.assertTrue(jitter_action._hif_flight_blocks_hand(box_a if step % 2 == 0 else box_b, blank))
            self.assertEqual(jitter_action._hif_flight_static_count, 1)
        jitter_clock.t = 2.51
        self.assertFalse(jitter_action._hif_flight_blocks_hand(box_b, blank))

    def test_play_hif_card_level2_ignores_pre_existing_static_stage_box_within_12px_and_detects_new_flight(self):
        box0 = [40, 885, 188, 248]
        box1 = [260, 885, 188, 248]
        box2 = [480, 885, 188, 248]
        box1_raised = [260, 856, 188, 248]

        pre_frame = _blank_frame(110)
        for box, pat in ((box0, "alpha"), (box1, "beta"), (box2, "alpha")):
            _draw_strip_glyphs(pre_frame, bv.title_strip_roi(box), pat)

        selected_frame = pre_frame.copy()
        _draw_detail_panel(selected_frame, top_y=380, bottom_y=820, title_pattern="A")
        _draw_select_badge(selected_frame, box1_raised, orange=True)

        static_pre = _det("cards", [260, 420, 180, 240], 0.88)
        static_within_12 = _det("cards", [272, 432, 192, 252], 0.88)  # max abs diff == 12 -> 必须忽略
        moved_over_12 = _det("cards", [273, 420, 180, 240], 0.88)     # diff == 13 > 12 -> 视为新飞牌

        for case_name, post_flight, expected_played in (
            ("static_within_12px_ignored_as_deselect", static_within_12, False),
            ("moved_over_12px_triggers_level2_played", moved_over_12, True),
        ):
            with self.subTest(case=case_name):
                clock = _FakeClock()
                action = _make_action(clock)
                action._hif_bind_hand([(box0, 0.95), (box1, 0.95), (box2, 0.95)])

                frames = [pre_frame, pre_frame.copy(), pre_frame.copy(), pre_frame.copy()]
                cap_idx = {"n": 0}

                def screencap():
                    i = cap_idx["n"]
                    cap_idx["n"] += 1
                    return frames[min(i, len(frames) - 1)]

                def reco(node, img, pipeline_override=None):
                    if node == "ProduceHIF__ProduceRecognitionSkipRound":
                        return NS(hit=True)
                    if node == "ProduceHIF__ProduceRecognitionCards":
                        if bv.panel_title_roi(img) is not None:
                            return NS(
                                hit=True,
                                all_results=[_det("cards", box0), _det("cards", box1_raised), _det("cards", box2)],
                            )
                        stage = static_pre if cap_idx["n"] <= 1 else post_flight
                        return NS(
                            hit=True,
                            all_results=[_det("cards", box0), _det("cards", box1), _det("cards", box2), stage],
                        )
                    return NS(hit=False, filtered_results=[], all_results=[])

                clicks: list[tuple[int, int]] = []
                ctx = _make_ctx(screencap, reco, clicks)
                action._hif_select_card = lambda _c, _img, idx: (
                    setattr(action, "_hif_selection_index", idx) or selected_frame
                )

                with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: screencap()), \
                        patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
                    played = action._play_hif_card(ctx, box1)

                self.assertEqual(played, expected_played)
                self.assertEqual(len(clicks), 1)
                if not expected_played:
                    self.assertIsNone(action._hif_selection_index)


class ZeroOcrSelectAndPanelNoneGuardTest(unittest.TestCase):
    """覆盖需求 4：零 OCR 选卡补丁兼容、panel is None 橙光 OCR 否决、多橙消歧与小抬起判据。"""

    def test_can_use_select_shortcut_respects_instance_and_class_patches(self):
        action = _make_action()
        frame = _blank_frame()
        self.assertTrue(action._can_use_select_shortcut(frame))
        self.assertFalse(action._can_use_select_shortcut(object()))
        self.assertFalse(action._can_use_select_shortcut(np.zeros((100, 100, 3), dtype=np.uint8)))

        # 实例级 mock.patch.object(..., "_hif_has_select") 关闭快捷路径，且 _hif_verify_select_ocr 不传关键字参数。
        seen_instance = []
        with patch.object(action, "_hif_has_select", side_effect=lambda c, img, box: seen_instance.append(box) or True):
            self.assertFalse(action._can_use_select_shortcut(frame))
            self.assertTrue(action._hif_verify_select_ocr(NS(), frame, [40, 885, 188, 248]))
        self.assertEqual(seen_instance, [[40, 885, 188, 248]])
        self.assertTrue(action._can_use_select_shortcut(frame))

        # 子类级与 Mixin 类级 mock.patch.object(..., "_hif_has_select") 同样关闭快捷路径。
        with patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_hif_has_select", return_value=False):
            self.assertFalse(action._can_use_select_shortcut(frame))
        self.assertTrue(action._can_use_select_shortcut(frame))

        with patch.object(RECO.BattleRecognitionMixin, "_hif_has_select", return_value=False):
            self.assertFalse(action._can_use_select_shortcut(frame))
        self.assertTrue(action._can_use_select_shortcut(frame))

    def test_panel_none_stage_orange_vetoed_by_ocr_keeps_selected_minus1_visible_false_and_clear_unblocked(self):
        clock = _FakeClock()
        action = _make_action(clock)
        box0 = [40, 875, 188, 248]
        box1 = [260, 885, 188, 248]
        box2 = [480, 885, 188, 248]
        boxes = [(box0, 0.95), (box1, 0.95), (box2, 0.95)]
        action._hif_bind_hand(boxes)

        # 无详情白板，但卡 0 下方有橙白伪影命中 detect_select_badge_orange 时仍须由 SELECT OCR 否决。
        stage_orange = _blank_frame()
        _draw_select_badge(stage_orange, box0, orange=True)
        self.assertIsNone(bv.panel_title_roi(stage_orange))
        self.assertTrue(bv.detect_select_badge_orange(stage_orange, box0))

        select_ocr_calls = []

        def reco_veto(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentitySelected":
                select_ocr_calls.append(pipeline_override[node]["roi"])
                return NS(hit=False)
            if node == "ProduceHIF__ProduceRecognitionCards":
                return NS(hit=True, all_results=[_det("cards", box0), _det("cards", box1), _det("cards", box2)])
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=True)
            return NS(hit=False, all_results=[])

        clicks: list[tuple[int, int]] = []
        ctx = _make_ctx(lambda: stage_orange, reco_veto, clicks)

        self.assertEqual(action._hif_selected_index(ctx, stage_orange, boxes, pending=False), -1)
        self.assertEqual(action._hif_selected_index(ctx, stage_orange, boxes, pending=True), -1)
        self.assertFalse(action._hif_selection_visible(ctx, stage_orange, boxes))
        self.assertGreater(len(select_ocr_calls), 0)

        # _hif_clear_selection 连续 2 帧经 OCR 否决后立即成功返回，零点击不卡死。
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: stage_orange), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            self.assertTrue(action._hif_clear_selection(ctx))
        self.assertEqual(clicks, [])

        # 单张漏检(boxes==[])分支同样经 OCR 否决旧卡位舞台橙光并 2 帧放行。
        empty_ctx = _make_ctx(
            lambda: stage_orange,
            lambda node, _img, pipeline_override=None: (
                NS(hit=True) if node == "ProduceHIF__ProduceRecognitionSkipRound" else NS(hit=False, all_results=[])
            ),
            clicks,
        )
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: stage_orange), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            self.assertTrue(action._hif_clear_selection(empty_ctx))
        self.assertEqual(clicks, [])

        # 对照 1：无面板且无橙光无抬起 -> 0 次 SELECT OCR 调用即返回 -1 / False。
        clean = _blank_frame()
        zero_ocr_ctx = NS(
            run_recognition=lambda node, *_a, **_k: self.fail(f"不应调用OCR: {node}")
        )
        self.assertEqual(action._hif_selected_index(zero_ocr_ctx, clean, boxes, pending=False), -1)
        self.assertFalse(action._hif_selection_visible(zero_ocr_ctx, clean, boxes))

        # 对照 2：无面板但 SELECT OCR 真实命中 -> 正常判为已选 index=0 / True。
        hit_ctx = NS(
            run_recognition=lambda node, _img, pipeline_override=None: NS(
                hit=(node == "ProduceHIF__ProduceIdentitySelected" and pipeline_override[node]["roi"][0] < 150)
            )
        )
        self.assertEqual(action._hif_selected_index(hit_ctx, stage_orange, boxes, pending=False), 0)
        self.assertTrue(action._hif_selection_visible(hit_ctx, stage_orange, boxes))

    def test_panel_present_single_orange_and_multi_orange_raised_disambiguation_vs_tie_ocr_fallback(self):
        box0 = [40, 882, 188, 242]
        box1 = [260, 882, 188, 242]
        box1_small_raised = [260, 874, 188, 240]  # 建议卡 >=8px 小抬起
        box2 = [480, 882, 188, 242]

        # 1) panel 非空 + 单橙命中 -> 0 次 OCR 命中索引 1。
        action = _make_action()
        action._hif_bind_hand([(box0, 0.95), (box1, 0.95), (box2, 0.95)])
        single_img = _blank_frame()
        _draw_detail_panel(single_img)
        _draw_select_badge(single_img, box1, orange=True)
        forbid_ocr = NS(run_recognition=lambda node, *_a, **_k: self.fail(f"不应触发OCR: {node}"))
        self.assertEqual(action._hif_selected_index(forbid_ocr, single_img, [(box0, 0.95), (box1, 0.95), (box2, 0.95)]), 1)

        # 2) panel 非空 + 多橙命中(卡 0 & 卡 1) + 唯一抬起(卡 1 小抬起 8px) -> 0 次 OCR 精准消歧为 1。
        multi_img = _blank_frame()
        _draw_detail_panel(multi_img)
        _draw_select_badge(multi_img, box0, orange=True)
        _draw_select_badge(multi_img, box1_small_raised, orange=True)
        raised_boxes = [(box0, 0.95), (box1_small_raised, 0.95), (box2, 0.95)]
        self.assertEqual(action._hif_selected_index(forbid_ocr, multi_img, raised_boxes), 1)

        # _hif_select_card 确认循环在多橙+唯一抬起时同样免 SELECT OCR 2 帧确认。
        clock = _FakeClock()
        sel_action = _make_action(clock)
        sel_action._hif_bind_hand([(box0, 0.95), (box1, 0.95), (box2, 0.95)])
        sel_ocr_calls = []

        def reco_select_unique(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentitySelected":
                sel_ocr_calls.append(pipeline_override[node]["roi"])
                return NS(hit=False)
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=True)
            if node == "ProduceHIF__ProduceRecognitionCards":
                return NS(hit=True, all_results=[_det("cards", box0), _det("cards", box1_small_raised), _det("cards", box2)])
            return NS(hit=False, all_results=[])

        sel_ctx = _make_ctx(lambda: multi_img, reco_select_unique)
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: multi_img), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            confirmed = sel_action._hif_select_card(sel_ctx, multi_img, 1)
        self.assertIsNotNone(confirmed)
        self.assertEqual(sel_ocr_calls, [])

        # 3) panel 非空 + 多橙命中 + 双平(均未抬起) -> 必须回退 SELECT OCR 裁决。
        tie_flat_boxes = [(box0, 0.95), (box1, 0.95), (box2, 0.95)]
        tie_ocr_calls = []

        def reco_tie(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentitySelected":
                roi = pipeline_override[node]["roi"]
                tie_ocr_calls.append(roi)
                return NS(hit=(roi[0] < 150))  # 仅卡 0 真实命中 SELECT
            return NS(hit=False)

        self.assertEqual(action._hif_selected_index(NS(run_recognition=reco_tie), multi_img, tie_flat_boxes), 0)
        self.assertGreater(len(tie_ocr_calls), 0)

        # _hif_select_card 在多橙 + 双平时同样回退 SELECT OCR 确认，不误放行。
        tie_sel_clock = _FakeClock()
        tie_sel_action = _make_action(tie_sel_clock)
        tie_sel_action._hif_bind_hand(tie_flat_boxes)
        tie_sel_ocr_calls = []

        def reco_select_tie(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentitySelected":
                roi = pipeline_override[node]["roi"]
                tie_sel_ocr_calls.append(roi)
                return NS(hit=(roi[0] < 150))  # 仅卡 0 真实命中 SELECT
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=True)
            if node == "ProduceHIF__ProduceRecognitionCards":
                return NS(hit=True, all_results=[_det("cards", box0), _det("cards", box1), _det("cards", box2)])
            return NS(hit=False, all_results=[])

        tie_sel_ctx = _make_ctx(lambda: multi_img, reco_select_tie)
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: multi_img), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (tie_sel_clock.advance(s) or True), create=True):
            self.assertIsNotNone(tie_sel_action._hif_select_card(tie_sel_ctx, multi_img, 0))
        self.assertGreater(len(tie_sel_ocr_calls), 0)

        # 4) panel 非空 + 多橙命中 + 双抬起 -> 同样无唯一抬起，回退 SELECT OCR。
        tie_raised_calls = []
        box0_raised = [40, 856, 188, 248]
        box1_raised = [260, 856, 188, 248]

        def reco_both_raised(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentitySelected":
                roi = pipeline_override[node]["roi"]
                tie_raised_calls.append(roi)
                return NS(hit=(200 <= roi[0] <= 360))  # 仅卡 1 命中 SELECT
            return NS(hit=False)

        self.assertEqual(
            action._hif_selected_index(
                NS(run_recognition=reco_both_raised),
                multi_img,
                [(box0_raised, 0.95), (box1_raised, 0.95), (box2, 0.95)],
            ),
            1,
        )
        self.assertGreater(len(tie_raised_calls), 0)

    def test_is_raised_box_rejects_unselected_glow_and_supports_small_8px_suggestion_raise(self):
        cls = RECO.BattleRecognitionMixin
        blank = _blank_frame()
        panel_only = _blank_frame()
        _draw_detail_panel(panel_only)
        orange_only = _blank_frame()
        _draw_select_badge(orange_only, [260, 870, 188, 265], orange=True)
        panel_and_orange = panel_only.copy()
        _draw_select_badge(panel_and_orange, [260, 870, 188, 265], orange=True)

        # 未选中 suggestions 光晕框（bottom=1135 > 1118）：即使相对 baseline_y=888 有 18px 差值或 y=865<=868，
        # 无「橙标 + 详情白板」双重证据时必须排斥。
        glow_box = [260, 870, 188, 265]
        self.assertFalse(cls._is_raised_box(glow_box, image=blank, baseline_y=888))
        self.assertFalse(cls._is_raised_box(glow_box, image=panel_only, baseline_y=888))
        self.assertFalse(cls._is_raised_box(glow_box, image=orange_only, baseline_y=888))
        self.assertFalse(cls._is_raised_box([260, 865, 188, 270], image=blank, baseline_y=888))

        # 建议卡 >=8px 小抬起：需同时见橙标与详情白板（底边未压住 SELECT 徽标 y+h<=1125），7px 仍拒绝。
        self.assertTrue(cls._is_raised_box([260, 877, 188, 240], image=panel_and_orange, baseline_y=885))
        self.assertTrue(cls._is_raised_box([260, 875, 188, 248], image=panel_and_orange, baseline_y=885))
        self.assertFalse(cls._is_raised_box([260, 878, 188, 240], image=panel_and_orange, baseline_y=885))
        self.assertFalse(cls._is_raised_box([260, 875, 188, 240], image=panel_only, baseline_y=885))
        self.assertFalse(cls._is_raised_box([260, 875, 188, 240], image=orange_only, baseline_y=885))

        # 常规几何抬起（y<=868 且 bottom<=1118）无需实图即可判定 True。
        self.assertTrue(cls._is_raised_box([260, 856, 188, 248], image=None))

        # _hif_preview_box 被邻牌遮挡补回同样兼容建议卡 >=8px 小抬起。
        action = _make_action()
        b0, b1, b2 = [40, 885, 188, 248], [260, 885, 188, 248], [480, 885, 188, 248]
        action._hif_bind_hand([(b0, 0.95), (b1, 0.95), (b2, 0.95)])
        recovered = action._hif_preview_box(
            [(b0, 0.95), ([260, 877, 188, 240], 0.95)],
            2,
            image=panel_and_orange,
        )
        self.assertEqual(recovered, b2)


class EdgePartialCardVetoAndUselessSplitTest(unittest.TestCase):
    """覆盖需求 5：高分 useless 拆条零延迟过滤与真独立静态边缘窄框 5 帧 / 3.0s 有界放行。"""

    def test_useless_split_narrow_strip_filtered_with_zero_delay(self):
        clock = _FakeClock()
        action = _make_action(clock)
        action._last_turn_count = 5
        img = _blank_frame()
        ctx = _make_ctx(
            lambda: img,
            lambda node, _img, **_k: NS(hit=(node == "ProduceHIF__ProduceRecognitionSkipRound")),
        )

        # 高分 useless(0.92) 拆出的 50px 窄条(0.70, 20<=w<90)：虽 IoU<0.65 且 dx>25，
        # 但半框重叠且分数差 >=0.15，须零延迟过滤，2 帧直接放行 unusable。
        split_frame = [
            _det("useless", [100, 884, 188, 248], 0.92),
            _det("cards", [105, 884, 50, 248], 0.70),
        ]
        self.assertEqual(action._hif_relaxed_edge_playable_results(split_frame, [split_frame[0]]), [])
        self.assertFalse(action._hif_no_playable_hand(ctx, img, split_frame, current_turn=5))
        self.assertEqual(action._hif_edge_veto_count, 0)
        self.assertEqual(action._hif_unusable_count, 1)
        clock.advance(0.2)
        self.assertTrue(action._hif_no_playable_hand(ctx, img, split_frame, current_turn=5))
        self.assertEqual(action._hif_edge_veto_count, 0)
        self.assertEqual(action._hif_skip_reason, "游戏内不可用")

        # 过宽 useless(w=245 -> 188) 内侧拆条同样零延迟过滤。
        overwide_useless = _det("useless", [100, 884, 245, 248], 0.92)
        inner_strip = _det("cards", [112, 884, 48, 248], 0.70)
        self.assertEqual(action._hif_relaxed_edge_playable_results([overwide_useless, inner_strip], [overwide_useless]), [])

        # 若窄条分数逼近 useless（分差 0.12 < 0.15），不得误过滤，仍保留为边缘候选。
        high_strip = _det("cards", [105, 884, 50, 248], 0.80)
        self.assertEqual(
            action._hif_relaxed_edge_playable_results([split_frame[0], high_strip], [split_frame[0]]),
            [([105, 884, 50, 248], 0.80)],
        )

    def test_independent_edge_narrow_box_bounded_by_5_frames_and_3s_to_unusable_or_timeout(self):
        img = _blank_frame()
        edge_strip = _det("cards", [660, 884, 48, 248], 0.75)
        useless_card = _det("useless", [100, 884, 188, 248], 0.92)

        # 1) 5 帧上限：前 5 次调用否决 unusable，第 6、7 次放行正常 2 帧 unusable 确认。
        clock_f = _FakeClock()
        act_f = _make_action(clock_f)
        act_f._last_turn_count = 4
        ctx_skip = _make_ctx(
            lambda: img,
            lambda node, _img, **_k: NS(hit=(node == "ProduceHIF__ProduceRecognitionSkipRound")),
        )
        results = [useless_card, edge_strip]
        for expected_count in range(1, 6):
            self.assertFalse(act_f._hif_no_playable_hand(ctx_skip, img, results, current_turn=4))
            self.assertEqual(act_f._hif_edge_veto_count, expected_count)
            self.assertEqual(act_f._hif_unusable_count, 0)
            clock_f.advance(0.2)
        self.assertFalse(act_f._hif_no_playable_hand(ctx_skip, img, results, current_turn=4))
        self.assertEqual(act_f._hif_unusable_count, 1)
        clock_f.advance(0.2)
        self.assertTrue(act_f._hif_no_playable_hand(ctx_skip, img, results, current_turn=4))
        self.assertEqual(act_f._hif_skip_reason, "游戏内不可用")

        # 2) 3.0s 时间窗上限（即使帧数 < 5）：超过 3.0s 立即放行正常 unusable 复核。
        clock_t = _FakeClock()
        act_t = _make_action(clock_t)
        act_t._last_turn_count = 4
        self.assertFalse(act_t._hif_no_playable_hand(ctx_skip, img, results, current_turn=4))
        self.assertEqual(act_t._hif_edge_veto_count, 1)
        clock_t.advance(3.1)
        self.assertFalse(act_t._hif_no_playable_hand(ctx_skip, img, results, current_turn=4))
        self.assertEqual(act_t._hif_unusable_count, 1)
        clock_t.advance(0.2)
        self.assertTrue(act_t._hif_no_playable_hand(ctx_skip, img, results, current_turn=4))
        self.assertEqual(act_t._hif_skip_reason, "游戏内不可用")

        # 3) 仅剩独立静态边缘窄框且 NoCards 未命中：3.0s 放行后到达 TIME_OUT 正常上报超时且不盲跳。
        clock_to = _FakeClock()
        act_to = _make_action(clock_to)
        act_to._last_turn_count = 4
        ctx_miss = _make_ctx(lambda: img, lambda *_a, **_k: NS(hit=False))
        self.assertFalse(act_to._hif_no_playable_hand(ctx_miss, img, [edge_strip], current_turn=4))
        self.assertEqual(act_to._hif_edge_veto_count, 1)
        self.assertFalse(act_to._hif_empty_timeout_reported)
        clock_to.advance(15.5)
        self.assertFalse(act_to._hif_no_playable_hand(ctx_miss, img, [edge_strip], current_turn=4))
        self.assertTrue(act_to._hif_empty_timeout_reported)

        # 仅剩独立静态边缘窄框且 NoCards 命中：超过 3.0s 后 2 帧放行「确认无手牌」。
        clock_nc = _FakeClock()
        act_nc = _make_action(clock_nc)
        act_nc._last_turn_count = 4
        ctx_nc = _make_ctx(
            lambda: img,
            lambda node, _img, **_k: NS(hit=(node == "ProduceHIF__ProduceRecognitionNoCards")),
        )
        self.assertFalse(act_nc._hif_no_playable_hand(ctx_nc, img, [edge_strip], current_turn=4))
        clock_nc.advance(3.1)
        self.assertFalse(act_nc._hif_no_playable_hand(ctx_nc, img, [edge_strip], current_turn=4))
        clock_nc.advance(0.2)
        self.assertTrue(act_nc._hif_no_playable_hand(ctx_nc, img, [edge_strip], current_turn=4))
        self.assertEqual(act_nc._hif_skip_reason, "确认无手牌")

        # 4) 宽度 <20 或分数 <0.65 不构成边缘否决；_hif_bind_hand 见到正常手牌时清空否决计数。
        self.assertEqual(
            act_to._hif_relaxed_edge_playable_results(
                [_det("cards", [660, 884, 19, 248], 0.90), _det("cards", [660, 884, 48, 248], 0.64)],
                [],
            ),
            [],
        )
        act_to._hif_bind_hand([([100, 884, 188, 248], 0.95)])
        self.assertEqual(act_to._hif_edge_veto_count, 0)
        self.assertIsNone(act_to._hif_edge_veto_started_at)


class DetailWindowStripNccAndPlayRetryGuardTest(unittest.TestCase):
    """覆盖需求 6：详情 410×40 裁窗、32px 底条浅底白字 NCC 守护与出牌 A→B 防重补点。"""

    def test_read_detail_preserves_dynamic_dx_and_top_with_fixed_410x40_window(self):
        box1 = [260, 856, 188, 248]

        for dx, top_y, expected_roi in (
            (5, 350, [155, 358, 410, 40]),
            (-4, 412, [146, 420, 410, 40]),
        ):
            with self.subTest(dx=dx, top_y=top_y):
                clock = _FakeClock()
                action = _make_action(clock)
                action._hif_name_index = {"脚光": ["脚光+"]}
                action._hif_bind_hand([(box1, 0.95)])

                frame = _blank_frame()
                _draw_detail_panel(frame, top_y=top_y, bottom_y=820, dx=dx)
                _draw_select_badge(frame, box1, orange=True)

                seen_rois = []
                # 验证连续两帧须含相同末尾 + 才判稳，且始终维持 410×40 裁窗。
                detail_texts = iter(["脚光+", "脚光", "脚光+", "脚光+"])

                def reco(node, _img, pipeline_override=None):
                    if node == "ProduceHIF__ProduceRecognitionCards":
                        return NS(hit=True, all_results=[_det("cards", box1)])
                    if node == "ProduceHIF__ProduceIdentityDetail":
                        seen_rois.append(list(pipeline_override[node]["roi"]))
                        return NS(hit=True, filtered_results=[_ocr_item(next(detail_texts))])
                    return NS(hit=False, all_results=[])

                ctx = _make_ctx(lambda: frame, reco)
                with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame), \
                        patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
                    key, text = action._hif_read_detail(ctx, 0)
                self.assertEqual((key, text), ("脚光+", "脚光+"))
                self.assertEqual(seen_rois, [expected_roi] * 4)

        # panel_title_roi 未命中、回退 _hif_panel_top(top=392) 时仍采用 [150, top + 8, 410, 40]。
        clock_fb = _FakeClock()
        act_fb = _make_action(clock_fb)
        act_fb._hif_name_index = {"脚光": ["脚光+"]}
        act_fb._hif_bind_hand([(box1, 0.95)])
        blank = _blank_frame()
        fb_rois = []

        def reco_fb(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionCards":
                return NS(hit=True, all_results=[_det("cards", box1)])
            if node == "ProduceHIF__ProduceIdentityDetail":
                fb_rois.append(list(pipeline_override[node]["roi"]))
                return NS(hit=True, filtered_results=[_ocr_item("脚光+")])
            return NS(hit=False, all_results=[])

        ctx_fb = _make_ctx(lambda: blank, reco_fb)
        with patch.object(act_fb, "_hif_panel_top", return_value=392), \
                patch.object(act_fb, "_hif_has_select", return_value=True), \
                patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: blank), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock_fb.advance(s) or True), create=True):
            key_fb, text_fb = act_fb._hif_read_detail(ctx_fb, 0)
        self.assertEqual((key_fb, text_fb), ("脚光+", "脚光+"))
        self.assertEqual(fb_rois, [[150, 400, 410, 40], [150, 400, 410, 40]])

    def test_strip_unchanged_rejects_light_bg_white_text_swap_and_accepts_2px_jitter(self):
        cls = RECO.BattleRecognitionMixin
        box = [80, 884, 188, 248]
        roi = bv.title_strip_roi(box)
        self.assertEqual(roi[3], 32)

        # 1) 浅底白字换牌（全部像素 >= 230 >= 180，无暗字墨水）：
        # same_title_panel 现已拒判无暗墨白板，与 _hif_strip_unchanged 均严返 False！
        light_a = _blank_frame(110)
        light_b = _blank_frame(110)
        _draw_strip_glyphs(light_a, roi, "sparse_left", bg=230, fg=255)
        _draw_strip_glyphs(light_b, roi, "sparse_right", bg=230, fg=255)
        self.assertFalse(bv.same_title_panel(light_a, light_b, roi=roi))
        self.assertFalse(cls._hif_strip_unchanged(light_a, light_b, roi))

        # 2) ±2px 平移同卡（暗字与浅底白字均覆盖）：未对齐 title_glyph_unchanged 为 False，_hif_strip_unchanged 返 True。
        for bg, fg, pat in ((235, 30, "alpha"), (222, 255, "sparse_left")):
            base = _blank_frame(110)
            _draw_strip_glyphs(base, roi, pat, bg=bg, fg=fg, dx=0, dy=0)
            for dx, dy in ((2, 0), (-2, 0), (0, 2), (-2, 2)):
                with self.subTest(bg=bg, fg=fg, shift=(dx, dy)):
                    shifted = _blank_frame(110)
                    _draw_strip_glyphs(shifted, roi, pat, bg=bg, fg=fg, dx=dx, dy=dy)
                    self.assertFalse(bv.title_glyph_unchanged(base, shifted, roi))
                    self.assertTrue(cls._hif_strip_unchanged(base, shifted, roi))

        # 3) 暗字换牌严返 False；联动 _hif_verify_play_target 确认浅底白字换牌会触发复核拒点。
        dark_a = _blank_frame(110)
        dark_b = _blank_frame(110)
        _draw_strip_glyphs(dark_a, roi, "alpha", bg=235, fg=30)
        _draw_strip_glyphs(dark_b, roi, "beta", bg=235, fg=30)
        self.assertFalse(cls._hif_strip_unchanged(dark_a, dark_b, roi))

        action = _make_action()
        action._hif_name_index = {"脚光": ["脚光+"], "存在感": ["存在感+"]}
        action._hif_bind_hand([(box, 0.95)])
        action._hif_last_title_cache[0] = (box[0] + box[2] // 2, roi, "脚光+", True, light_a, False)
        swap_ctx = NS(
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[_ocr_item("存在感+", box=roi)])
        )
        self.assertFalse(action._hif_verify_play_target(swap_ctx, light_b, [(box, 0.95)], 0))

    def test_play_hif_card_blocks_retry_on_card_a_to_b_and_allows_retry_when_same_card_still_raised(self):
        box0 = [40, 885, 188, 248]
        box1 = [260, 885, 188, 248]
        box1_raised = [260, 856, 188, 248]
        box1_small_raised = [260, 877, 188, 240]
        box2 = [480, 885, 188, 248]

        pre_frame = _blank_frame(110)
        for box, pat in ((box0, "alpha"), (box1, "beta"), (box2, "alpha")):
            _draw_strip_glyphs(pre_frame, bv.title_strip_roi(box), pat)

        def make_selected(title_pattern: str, target_box: list[int]) -> np.ndarray:
            img = pre_frame.copy()
            _draw_detail_panel(img, top_y=380, bottom_y=820, title_pattern=title_pattern)
            _draw_select_badge(img, target_box, orange=True)
            return img

        card_a_raised = make_selected("A", box1_raised)
        card_a_small = make_selected("A", box1_small_raised)
        card_b_raised = make_selected("B", box1_raised)
        card_a_dropped = make_selected("A", box1)
        played_frame = _blank_frame(60)  # 无 SKIP / 无面板 -> 已出牌转换

        self.assertTrue(bv.same_title_panel(card_a_raised, card_a_raised))
        self.assertFalse(bv.same_title_panel(card_a_raised, card_b_raised))

        def run_play(selected_img, attempt0_img, attempt0_box, attempt1_img=None):
            clock = _FakeClock()
            action = _make_action(clock)
            action._hif_bind_hand([(box0, 0.95), (box1, 0.95), (box2, 0.95)])
            clicks: list[tuple[int, int]] = []
            phase = {"select_done": False}

            def screencap():
                if not phase["select_done"]:
                    return pre_frame
                if len(clicks) <= 1:
                    return attempt0_img
                return attempt1_img if attempt1_img is not None else attempt0_img

            def reco(node, img, pipeline_override=None):
                if node == "ProduceHIF__ProduceRecognitionSkipRound":
                    return NS(hit=(img is not played_frame))
                if node == "ProduceHIF__ProduceRecognitionCards":
                    if img is pre_frame:
                        cur = box1
                    elif img is selected_img:
                        cur = box1_small_raised if selected_img is card_a_small else box1_raised
                    elif img is attempt0_img:
                        cur = attempt0_box
                    else:
                        return NS(hit=True, all_results=[])
                    return NS(hit=True, all_results=[_det("cards", box0), _det("cards", cur), _det("cards", box2)])
                return NS(hit=False, filtered_results=[], all_results=[])

            ctx = _make_ctx(screencap, reco, clicks)

            def fake_select(_c, _img, idx):
                phase["select_done"] = True
                action._hif_selection_index = idx
                return selected_img

            action._hif_select_card = fake_select
            with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: screencap()), \
                    patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
                result = action._play_hif_card(ctx, box1)
            return result, clicks

        # 1) Card A → Card B：详情标题面板已换卡，严禁补点第 2 次确认点击。
        res_ab, clicks_ab = run_play(card_a_raised, card_b_raised, box1_raised)
        self.assertFalse(res_ab)
        self.assertEqual(len(clicks_ab), 1)

        # 2) Card A 已回落未抬起（y=885）：即使标题未变，也阻断第 2 次补点。
        res_drop, clicks_drop = run_play(card_a_raised, card_a_dropped, box1)
        self.assertFalse(res_drop)
        self.assertEqual(len(clicks_drop), 1)

        # 3) 同卡 A 仍抬起且标题板未变（常规抬起 & 建议卡 8px 小抬起）：允许第 2 次补点并最终出牌成功。
        for label, sel_img, cur_box in (
            ("standard_raised", card_a_raised, box1_raised),
            ("small_8px_raised", card_a_small, box1_small_raised),
        ):
            with self.subTest(retry_case=label):
                res_ok, clicks_ok = run_play(sel_img, sel_img, cur_box, attempt1_img=played_frame)
                self.assertTrue(res_ok)
                self.assertEqual(len(clicks_ok), 2)


if __name__ == "__main__":
    unittest.main()
