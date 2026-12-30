"""战斗识别侧 P0-3/P0-4 调用联动、P1-1 绿字定制识别与 P1-2 选牌顺手记强化回归测试。"""
from __future__ import annotations

import pathlib
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

TESTS_DIR = pathlib.Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from extensions.hif import battle_vision as bv  # noqa: E402
from extensions.hif.battle_engine import (  # noqa: E402
    FastFrameMetrics,
    perception as battle_perception,
)
from extensions.hif.battle_engine.settle import (  # noqa: E402
    AdaptiveSettleController,
    GeometryCheckResult,
    SettleDecision,
    StageMode,
)
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
PRODUCE = _MODS["produce"]
COMMON.STRATEGY_V2_CONFIG_PATH = str(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json")


class _FakeClock:
    def __init__(self, start: float = 100.0):
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += float(dt)
        return self.t


def _frame(fill: int = 60) -> np.ndarray:
    return np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), fill, dtype=np.uint8)


def _draw_detail_panel(img: np.ndarray, *, top: int = 445, bottom: int = 812) -> None:
    left, right = 90, 632
    gray = (205, 205, 205)
    img[top:bottom, left:right] = (248, 248, 248)
    img[top : top + 2, left:right] = gray
    img[top:bottom, left + 1 : left + 5] = gray
    img[top:bottom, left + 534 : left + 538] = gray
    img[top + 20 : top + 38, left + 70 : left + 190] = (30, 30, 30)


def _draw_detail_green_line(img: np.ndarray, *, y: int, x0: int = 160, x1: int = 420) -> None:
    img[y : y + 18, x0:x1:2] = (130, 195, 95)


def _draw_select_badge(img: np.ndarray, box: list[int]) -> None:
    cx = box[0] + box[2] // 2
    x0, x1 = max(0, cx - 36), min(bv.FRAME_WIDTH, cx + 36)
    img[1116:1148, x0:x1] = (25, 145, 245)
    if x1 - x0 >= 30:
        img[1126:1138, x0 + 12 : x1 - 12 : 3] = (248, 248, 248)


def _paint_blue_plus_on_nameplate(img: np.ndarray, box: list[int]) -> None:
    bx, by, bw, bh = box
    bot = min(bv.FRAME_HEIGHT, by + bh, 1134)
    img[bot - 26 : bot - 6, bx + 10 : bx + bw - 10] = (242, 242, 242)
    img[bot - 20 : bot - 10, bx + 24 : bx + 96 : 2] = (30, 30, 30)
    img[bot - 20 : bot - 10, bx + bw - 34 : bx + bw - 22] = (235, 165, 35)


def _make_action(profession: str = "集中"):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._load_config(profession)
    action._reset_hif_recognition()
    action._reset_battle_upgrade_memory()
    action._last_turn_count = 5
    action._extra_turn_read_confirmed = True
    action._pending_extra_turns = 0
    action._extra_rollover_reserve = None
    return action


def _decision(
    *,
    settled: bool = False,
    is_live: bool = True,
    is_frozen: bool = False,
    reason: str = "settling",
    min_settle_ms: float = 240.0,
) -> SettleDecision:
    return SettleDecision(
        settled=settled,
        is_live=is_live,
        is_frozen=is_frozen,
        stage_mode=StageMode.DYNAMIC_3D,
        min_settle_ms=min_settle_ms,
        settle_elapsed_ms=0.0,
        stable_live_frames=0,
        reason=reason,
    )


class WaitUntilPlayableLinkageTests(unittest.TestCase):
    """P0-3 / P0-4 `_wait_until_playable` 调用侧联动与向后兼容测试。"""

    def test_expected_sleep_ms_tracks_skip_fail_and_poll_s_and_caps_poll_at_90ms(self):
        clock = _FakeClock(100.0)
        action = _make_action()
        action._hif_recovery = NS(now=clock.now)
        action._is_battle_end = lambda *_a, **_k: False
        action._handle_move_cards = lambda *_a, **_k: False

        frames = [_frame(40), _frame(45), _frame(50)]
        cap_idx = {"n": 0}
        observe_calls: list[dict] = []
        waits: list[float] = []

        probe_seq = [
            FastFrameMetrics(skip_visible=False, stage_mad=15.0, bar_mad=0.2, bar_iou=0.996, bar_mask_px=12000),
            FastFrameMetrics(skip_visible=True, stage_mad=14.0, bar_mad=0.2, bar_iou=0.996, bar_mask_px=12000),
            FastFrameMetrics(skip_visible=True, stage_mad=14.0, bar_mad=0.2, bar_iou=0.996, bar_mask_px=12000),
        ]
        probe_idx = {"n": 0}

        class _MockEngine:
            def has_fast_probe_templates(self):
                return True

            def has_yolo_model(self):
                return False

            def fast_probe(self, _img, _prev=None):
                i = probe_idx["n"]
                probe_idx["n"] += 1
                return probe_seq[min(i, len(probe_seq) - 1)]

        class _SpySettle:
            min_settle_ms = 900.0  # 900/3000 = 0.30 -> 必须被收紧上限截断为 0.09
            config = NS(bar_mad_max=2.2)

            def reset_settle(self, *, arm_post_play_score_gate: bool = False):
                return None

            def observe(
                self,
                metrics,
                *,
                now_s: float,
                screencap_ms: float = 0.0,
                extra_play_banner: bool = False,
                score_jumping: bool = False,
                expected_sleep_ms: float = 0.0,
                hand_box_stable: bool = False,
            ):
                observe_calls.append(
                    {
                        "skip_visible": metrics.skip_visible,
                        "expected_sleep_ms": expected_sleep_ms,
                        "hand_box_stable": hand_box_stable,
                    }
                )
                if len(observe_calls) == 1:
                    return _decision(settled=False, reason="no_skip", min_settle_ms=self.min_settle_ms)
                if len(observe_calls) == 2:
                    return _decision(settled=False, reason="settling", min_settle_ms=self.min_settle_ms)
                return _decision(settled=True, reason="settled", min_settle_ms=self.min_settle_ms)

        action._battle_perception_engine = _MockEngine()
        action._battle_settle_controller = _SpySettle()

        def next_frame(_c, **_k):
            img = frames[min(cap_idx["n"], len(frames) - 1)]
            cap_idx["n"] += 1
            return img

        def track_wait(_c, s, **_k):
            waits.append(round(float(s), 4))
            clock.advance(s)
            return True

        ctx = NS(tasker=NS(stopping=False), run_recognition=lambda *_a, **_k: NS(hit=False))
        with patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=next_frame), \
                patch.object(COMMON, "wait_running", side_effect=track_wait, create=True):
            ok = action._wait_until_playable(ctx, confirmation_count=3)

        self.assertTrue(ok)
        self.assertEqual(waits, [round(action.SKIP_FAIL_SLEEP, 4), 0.09])
        self.assertEqual(
            [c["expected_sleep_ms"] for c in observe_calls],
            [0.0, action.SKIP_FAIL_SLEEP * 1000.0, 90.0],
        )
        self.assertEqual([c["hand_box_stable"] for c in observe_calls], [False, False, False])

    def test_move_cards_reset_clears_last_sleep_ms_for_first_frame_after_reset(self):
        clock = _FakeClock(100.0)
        action = _make_action()
        action._hif_recovery = NS(now=clock.now)
        action._is_battle_end = lambda *_a, **_k: False
        move_calls = {"n": 0}

        def fake_move(_c, _img):
            move_calls["n"] += 1
            return move_calls["n"] == 1

        action._handle_move_cards = fake_move
        observe_sleeps: list[float] = []
        frame = _frame(55)

        class _MockEngine:
            def has_fast_probe_templates(self):
                return True

            def has_yolo_model(self):
                return False

            def fast_probe(self, _img, _prev=None):
                return FastFrameMetrics(
                    skip_visible=(len(observe_sleeps) >= 1),
                    stage_mad=15.0,
                    bar_mad=0.2,
                    bar_iou=0.996,
                    bar_mask_px=12000,
                )

        class _SpySettle:
            min_settle_ms = 240.0
            config = NS(bar_mad_max=2.2)

            def reset_settle(self, *, arm_post_play_score_gate: bool = False):
                return None

            def observe(
                self,
                metrics,
                *,
                now_s: float,
                screencap_ms: float = 0.0,
                extra_play_banner: bool = False,
                score_jumping: bool = False,
                expected_sleep_ms: float = 0.0,
                hand_box_stable: bool = False,
            ):
                observe_sleeps.append(expected_sleep_ms)
                return _decision(settled=bool(metrics.skip_visible), reason="settled" if metrics.skip_visible else "no_skip")

        action._battle_perception_engine = _MockEngine()
        action._battle_settle_controller = _SpySettle()
        ctx = NS(tasker=NS(stopping=False), run_recognition=lambda *_a, **_k: NS(hit=False))
        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=frame), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            self.assertTrue(action._wait_until_playable(ctx, confirmation_count=3))

        # move_cards 触发 reset_settle 后首帧 expected_sleep_ms 必须归 0，不把移卡等待算成帧间隔。
        self.assertEqual(observe_sleeps, [0.0, 0.0])

    def test_hand_moving_computes_current_frame_hand_box_stable_and_preserves_yolo_label(self):
        clock = _FakeClock(200.0)
        action = _make_action()
        action._hif_recovery = NS(now=clock.now)
        action._is_battle_end = lambda *_a, **_k: False
        action._handle_move_cards = lambda *_a, **_k: False

        frames = [_frame(30), _frame(31), _frame(32)]
        cap_idx = {"n": 0}
        mad_calls: list[tuple[np.ndarray, np.ndarray, list[dict]]] = []
        observed_flags: list[bool] = []
        yolo_calls = {"n": 0}

        rest_box = [120, 884, 188, 250]

        class _MockYolo:
            def detect(self, _img):
                yolo_calls["n"] += 1
                return [{"label": "suggestions", "box": list(rest_box), "score": 0.96}]

        class _MockEngine:
            yolo = _MockYolo()

            def has_fast_probe_templates(self):
                return True

            def has_yolo_model(self):
                return True

            def fast_probe(self, _img, _prev=None):
                return FastFrameMetrics(skip_visible=True, stage_mad=16.0, bar_mad=5.0, bar_iou=0.95, bar_mask_px=12000)

        def fake_local_mad(cur_img, prev_img, card_boxes):
            mad_calls.append((cur_img, prev_img, [dict(item) if isinstance(item, dict) else item for item in card_boxes]))
            return 0.85

        class _SpySettle:
            min_settle_ms = 240.0
            stage_mode = StageMode.DYNAMIC_3D
            config = NS(bar_mask_min_px=1000, bar_mad_max=2.2, bar_iou_min=0.990, stage_live_mad=2.0)

            def reset_settle(self, *, arm_post_play_score_gate: bool = False):
                return None

            def verify_rest_geometry(self, cards, *, now_s: float, extra_detections=None):
                return GeometryCheckResult(ok=True, reason="ok")

            def observe(
                self,
                metrics,
                *,
                now_s: float,
                screencap_ms: float = 0.0,
                extra_play_banner: bool = False,
                score_jumping: bool = False,
                expected_sleep_ms: float = 0.0,
                hand_box_stable: bool = False,
            ):
                observed_flags.append(bool(hand_box_stable))
                if len(observed_flags) >= 3 and hand_box_stable:
                    return _decision(settled=True, reason="settled_hand_moving_local_ok")
                return _decision(settled=False, reason="hand_moving")

        action._battle_perception_engine = _MockEngine()
        action._battle_settle_controller = _SpySettle()

        def next_frame(_c, **_k):
            img = frames[min(cap_idx["n"], len(frames) - 1)]
            cap_idx["n"] += 1
            return img

        ctx = NS(tasker=NS(stopping=False), run_recognition=lambda *_a, **_k: NS(hit=False))
        with patch.object(battle_perception, "compute_local_card_band_mad", side_effect=fake_local_mad, create=True), \
                patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=next_frame), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            ok = action._wait_until_playable(ctx, confirmation_count=3)

        self.assertTrue(ok)
        # 第 1 帧 hand_moving 无前帧不跑 YOLO；第 2/3 帧在 observe() 前同步测当帧局部稳态，并原样保留 yolo_label。
        self.assertEqual(observed_flags, [False, True, True])
        self.assertEqual(len(mad_calls), 2)
        self.assertIs(mad_calls[0][0], frames[1])
        self.assertIs(mad_calls[0][1], frames[0])
        self.assertEqual(mad_calls[0][2], [{"box": rest_box, "yolo_label": "suggestions"}])

    def test_hand_moving_2_5s_release_frame_rejects_sudden_flight_and_jitter_for_confirm_1_and_2(self):
        rest_det = [{"label": "cards", "box": [120, 884, 188, 250], "score": 0.96}]
        flight_det = [
            {"label": "cards", "box": [120, 884, 188, 250], "score": 0.96},
            {"label": "cards", "box": [260, 460, 180, 240], "score": 0.92},
        ]

        for confirm_cnt in (1, 2):
            for glitch_kind in ("sudden_flight", "sudden_jitter"):
                with self.subTest(confirmation_count=confirm_cnt, glitch=glitch_kind):
                    clock = _FakeClock(300.0)
                    action = _make_action()
                    action._hif_recovery = NS(now=clock.now)
                    action._is_battle_end = lambda *_a, **_k: False
                    action._handle_move_cards = lambda *_a, **_k: False

                    # 帧序：0(首帧), 1(稳态1), 2(稳态2,<2.5s), 3(2.5s+临界放行帧突现飞牌/抖动!), 4(恢复稳态1), 5(恢复稳态2放行)
                    frames = [_frame(40 + i) for i in range(7)]
                    frame_idx = {"n": -1}
                    observe_log: list[tuple[int, bool, bool]] = []

                    class _GlitchYolo:
                        def detect(self, img):
                            if glitch_kind == "sudden_flight" and img is frames[3]:
                                return flight_det
                            return rest_det

                    class _GlitchEngine:
                        yolo = _GlitchYolo()

                        def has_fast_probe_templates(self):
                            return True

                        def has_yolo_model(self):
                            return True

                        def fast_probe(self, _img, _prev=None):
                            return FastFrameMetrics(
                                skip_visible=True, stage_mad=16.0, bar_mad=5.0, bar_iou=0.95, bar_mask_px=12000,
                            )

                        @staticmethod
                        def compute_local_card_band_mad(cur_img, _prev_img, _card_boxes):
                            if glitch_kind == "sudden_jitter" and cur_img is frames[3]:
                                return 9.5
                            return 0.6

                    class _BoundedSettle:
                        min_settle_ms = 240.0
                        stage_mode = StageMode.DYNAMIC_3D
                        config = NS(bar_mask_min_px=1000, bar_mad_max=2.2, bar_iou_min=0.990, stage_live_mad=2.0)

                        def __init__(self):
                            self._started_at = None
                            self._stable_in_card = 0

                        def reset_settle(self, *, arm_post_play_score_gate: bool = False):
                            self._started_at = None
                            self._stable_in_card = 0

                        def verify_rest_geometry(self, cards, *, now_s: float, extra_detections=None):
                            if extra_detections:
                                return GeometryCheckResult(ok=False, reason="mid_screen_flight")
                            return GeometryCheckResult(ok=True, reason="ok")

                        def observe(
                            self,
                            metrics,
                            *,
                            now_s: float,
                            screencap_ms: float = 0.0,
                            extra_play_banner: bool = False,
                            score_jumping: bool = False,
                            expected_sleep_ms: float = 0.0,
                            hand_box_stable: bool = False,
                        ):
                            if self._started_at is None:
                                self._started_at = now_s
                            elapsed_ms = (now_s - self._started_at) * 1000.0
                            if hand_box_stable:
                                self._stable_in_card += 1
                            else:
                                self._stable_in_card = 0
                            settled = elapsed_ms >= 2500.0 and self._stable_in_card >= 2
                            observe_log.append((frame_idx["n"], bool(hand_box_stable), settled))
                            return _decision(
                                settled=settled,
                                reason="settled_hand_moving_local_ok" if settled else "hand_moving",
                            )

                    action._battle_perception_engine = _GlitchEngine()
                    action._battle_settle_controller = _BoundedSettle()

                    def next_frame(_c, **_k):
                        frame_idx["n"] += 1
                        # 前 2 帧卡框稳态后，在第 3 帧把时钟推至 >=2.5s 并突现飞牌/卡内抖动
                        if frame_idx["n"] == 3:
                            clock.t = 302.6
                        return frames[min(frame_idx["n"], len(frames) - 1)]

                    ctx = NS(tasker=NS(stopping=False), run_recognition=lambda *_a, **_k: NS(hit=False))
                    with patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=next_frame), \
                            patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
                        ok = action._wait_until_playable(ctx, confirmation_count=confirm_cnt)

                    self.assertTrue(ok)
                    # 帧 0: False；帧 1/2: 连续 2 帧稳态；帧 3(2.5s+突现飞牌/抖动): 必须当帧判 False 严拒放行；
                    # 帧 4/5 连续 2 干净活帧才真正放行！
                    self.assertEqual(
                        observe_log,
                        [
                            (0, False, False),
                            (1, True, False),
                            (2, True, False),
                            (3, False, False),
                            (4, True, False),
                            (5, True, True),
                        ],
                    )

    def test_check_hand_moving_box_stable_strictly_rejects_unsafe_cases(self):
        action = _make_action()
        cur = _frame(40)
        prev = _frame(41)
        rest_det = [{"label": "cards", "box": [120, 884, 188, 250], "score": 0.96}]
        flight_det = [
            {"label": "cards", "box": [120, 884, 188, 250], "score": 0.96},
            {"label": "cards", "box": [260, 460, 180, 240], "score": 0.91},
        ]
        non_canon_det = [{"label": "cards", "box": [120, 855, 188, 250], "score": 0.95}]

        def make_engine(dets, *, mad_val=0.8, with_mad_attr=True):
            eng = NS(
                yolo=NS(detect=lambda _img: dets),
                has_yolo_model=lambda: True,
            )
            if with_mad_attr:
                eng.compute_local_card_band_mad = lambda _c, _p, _b: mad_val
            return eng

        # 1) 飞牌严格拒绝，且真实 AdaptiveSettleController 不触发 bump_freeze 自毒
        ctrl = AdaptiveSettleController()
        self.assertFalse(
            action._check_hand_moving_box_stable(
                make_engine(flight_det, mad_val=0.5), ctrl, cur, prev, now_s=10.0, is_live=True,
            )
        )
        self.assertEqual(ctrl.recent_freeze_ms, 0.0)

        # 2) 非静息框严格拒绝
        self.assertFalse(
            action._check_hand_moving_box_stable(
                make_engine(non_canon_det, mad_val=0.5), ctrl, cur, prev, now_s=10.0, is_live=True,
            )
        )

        # 3) verify_rest_geometry 返回 bypassed=True 时依然严格拒绝（绝不盲放）
        bypass_settle = NS(
            config=NS(bar_mad_max=2.2),
            verify_rest_geometry=lambda *_a, **_k: GeometryCheckResult(ok=True, reason="fallback_bypass:mid_screen_flight", bypassed=True),
        )
        self.assertFalse(
            action._check_hand_moving_box_stable(
                make_engine(rest_det, mad_val=0.5), bypass_settle, cur, prev, now_s=10.0, is_live=True,
            )
        )

        # 4) 卡内局部 MAD >= 2.2（卡内抖动）严格拒绝
        self.assertFalse(
            action._check_hand_moving_box_stable(
                make_engine(rest_det, mad_val=2.5), ctrl, cur, prev, now_s=10.0, is_live=True,
            )
        )

        # 5) 冻结重复帧 (is_live=False) 严格拒绝
        self.assertFalse(
            action._check_hand_moving_box_stable(
                make_engine(rest_det, mad_val=0.1), ctrl, cur, prev, now_s=10.0, is_live=False,
            )
        )

        # 6) 空手牌严格拒绝
        self.assertFalse(
            action._check_hand_moving_box_stable(
                make_engine([], mad_val=0.1), ctrl, cur, prev, now_s=10.0, is_live=True,
            )
        )

        # 7) 未合入 compute_local_card_band_mad 时优雅降级返回 False
        with patch.object(battle_perception, "compute_local_card_band_mad", None, create=True):
            self.assertFalse(
                action._check_hand_moving_box_stable(
                    make_engine(rest_det, with_mad_attr=False), ctrl, cur, prev, now_s=10.0, is_live=True,
                )
            )

        # 8) 全部条件满足时返回 True
        self.assertTrue(
            action._check_hand_moving_box_stable(
                make_engine(rest_det, mad_val=0.9), ctrl, cur, prev, now_s=10.0, is_live=True,
            )
        )

    def test_observe_settle_compat_handles_legacy_signatures_and_reraises_internal_typeerror(self):
        action = _make_action()
        metrics = FastFrameMetrics(skip_visible=True, stage_mad=15.0)

        # 1) 旧版仅收 now_s / screencap_ms
        legacy_seen = []

        class _LegacySettle:
            def observe(self, m, *, now_s: float, screencap_ms: float = 0.0):
                legacy_seen.append((now_s, screencap_ms))
                return _decision(settled=True, reason="settled")

        dec = action._observe_settle_compat(
            _LegacySettle(),
            metrics,
            now_s=12.0,
            screencap_ms=8.0,
            extra_play_banner=True,
            score_jumping=False,
            expected_sleep_ms=300.0,
            hand_box_stable=True,
        )
        self.assertTrue(dec.settled)
        self.assertEqual(legacy_seen, [(12.0, 8.0)])

        # 2) 当前分支（未合入新参数前）收 extra_play_banner / score_jumping
        ctrl = AdaptiveSettleController()
        dec2 = action._observe_settle_compat(
            ctrl,
            metrics,
            now_s=12.0,
            screencap_ms=8.0,
            extra_play_banner=False,
            score_jumping=False,
            expected_sleep_ms=300.0,
            hand_box_stable=False,
        )
        self.assertEqual(dec2.stage_mode, StageMode.DYNAMIC_3D)

        # 3) observe 内部真正抛 TypeError 不可被吞掉
        class _BrokenSettle:
            def observe(
                self,
                m,
                *,
                now_s: float,
                screencap_ms: float = 0.0,
                extra_play_banner: bool = False,
                score_jumping: bool = False,
                expected_sleep_ms: float = 0.0,
                hand_box_stable: bool = False,
            ):
                raise TypeError("internal type bug")

        with self.assertRaisesRegex(TypeError, "internal type bug"):
            action._observe_settle_compat(
                _BrokenSettle(),
                metrics,
                now_s=12.0,
                screencap_ms=8.0,
                extra_play_banner=False,
                score_jumping=False,
                expected_sleep_ms=0.0,
                hand_box_stable=False,
            )


class GreenTextCustomRecognitionP1Tests(unittest.TestCase):
    """P1-1 绿字定制识别补 `スコア` 与未匹配行不盲目放大测试。"""

    def setUp(self):
        COMMON.clear_task_custom_registry()

    def tearDown(self):
        COMMON.clear_task_custom_registry()

    def test_card_752_spirit_focus_score_and_concentration_resolve_54_and_3(self):
        action = _make_action()
        sem = action._load_card_semantics_safe()
        self.assertIsNotNone(sem)
        card_752 = sem.get_card(752)
        self.assertIsNotNone(card_752)

        # Run #2 18:18:04.460 精神統一+ 实图绿字两行 -> 精确解出 {54: 1, 3: 1}
        matched = action._match_detail_green_text_to_options(
            ["集中+7", "スコア+6"], card_752, sem, custom_count=2,
        )
        self.assertEqual(matched, {54: 1, 3: 1})

        # 端到端 _extract_detail_custom_options 写入局内定制注册表
        img = _frame(55)
        _draw_detail_panel(img)
        _draw_detail_green_line(img, y=560)
        _draw_detail_green_line(img, y=640)

        class _FakeEngine:
            def has_rec_model(self):
                return True

            def recognize_text_crops(self, crops, *, trim_vertical=False):
                self.assert_len = len(crops)
                return [("集中+7", 0.99, 0.99), ("スコア+6", 0.99, 0.99)]

        action._battle_perception_engine = _FakeEngine()
        with COMMON.task_strategy_scope(9101):
            res = action._extract_detail_custom_options(NS(), img, 752, custom_count=2)
            reg = COMMON.get_task_custom_registry()

        self.assertEqual(res, {54: 1, 3: 1})
        self.assertEqual(reg[752]["variants"][0]["options"], {54: 1, 3: 1})
        self.assertEqual(reg[752]["variants"][0]["count"], 2)

    def test_unmatched_green_line_blocks_single_option_count_amplification(self):
        action = _make_action()
        sem = action._load_card_semantics_safe()
        card_752 = sem.get_card(752)

        # 存在未匹配有效绿字行时，严禁将 {54: 1} 盲目放大成 {54: 2}
        matched = action._match_detail_green_text_to_options(
            ["集中+7", "未知テキスト+6"], card_752, sem, custom_count=2,
        )
        self.assertEqual(matched, {54: 1})

        # 双绿字 ROI 中第 2 行 OCR 置信度不足被丢弃时，同样不得盲目放大成 {54: 2}
        img = _frame(55)
        _draw_detail_panel(img)
        _draw_detail_green_line(img, y=560)
        _draw_detail_green_line(img, y=640)

        class _PartialFailEngine:
            def has_rec_model(self):
                return True

            def recognize_text_crops(self, crops, *, trim_vertical=False):
                return [("集中+7", 0.99, 0.99), ("", 0.10, 0.20)]

        action._battle_perception_engine = _PartialFailEngine()
        with COMMON.task_strategy_scope(9102):
            res = action._extract_detail_custom_options(NS(), img, 752, custom_count=2)
            reg = COMMON.get_task_custom_registry()

        self.assertEqual(res, {54: 1})
        self.assertEqual(reg[752]["variants"][0]["options"], {54: 1})
        self.assertEqual(reg[752]["variants"][0]["count"], 2)

    def test_all_valid_green_lines_matched_preserves_count_fill_and_score_scaling(self):
        action = _make_action()
        sem = action._load_card_semantics_safe()
        card_752 = sem.get_card(752)

        # 仅 1 条有效绿字行（空字符串不计入未匹配行）且全部匹配时，保留按 custom_count 补满
        matched_fill = action._match_detail_green_text_to_options(
            ["集中+1", "   "], card_752, sem, custom_count=2,
        )
        self.assertEqual(matched_fill, {54: 2})

        # 得分定制 opt#47 使用实机「スコア」文案同样精准匹配到 2 级
        card_79 = sem.get_card(79)
        matched_score = action._match_detail_green_text_to_options(
            ["スコア+24"], card_79, sem, custom_count=2,
        )
        self.assertEqual(matched_score, {47: 2})

        # 依赖好印象/元气的スコア定制文案也可匹配
        opt_good_imp = sem.get_customization(5)
        self.assertEqual(
            action._score_detail_line_for_option("好印象の150%分スコア上昇", opt_good_imp),
            80,
        )


class SelectCardUpgradeMemoryP1Tests(unittest.TestCase):
    """P1-2 `_hif_select_card` 展开详情顺手补记强化态（零额外点击 + 多版本冲突安全）。"""

    def _run_select_with_detail_text(
        self,
        action,
        *,
        slot_key: str,
        detail_text: str,
        upgraded=None,
        from_memory: bool = False,
        blue_plus: bool = False,
        use_engine_rec: bool = True,
    ):
        clock = _FakeClock()
        action._hif_recovery = NS(now=clock.now)
        action._hif_selection_index = None
        box0 = [100, 885, 188, 248]
        box0_raised = [100, 856, 188, 248]
        action._hif_bind_hand([(box0, 0.95)])
        action._hif_detail_keys[0] = slot_key
        if upgraded is not None:
            action._hif_detail_upgraded[0] = upgraded
        else:
            action._hif_detail_upgraded.pop(0, None)
        mem_slots = action.__dict__.setdefault("_hif_detail_upgraded_from_memory", set())
        if from_memory:
            mem_slots.add(0)
        else:
            mem_slots.discard(0)

        pre_img = _frame(60)
        sel_img = _frame(60)
        _draw_detail_panel(sel_img)
        _draw_select_badge(sel_img, box0_raised)
        if blue_plus:
            _paint_blue_plus_on_nameplate(sel_img, box0_raised)

        clicks: list[tuple[int, int]] = []
        rec_calls: list[int] = []
        ocr_calls: list[dict] = []
        panel_roi_calls: list[int] = []

        if use_engine_rec:
            class _FakeRecEngine:
                def has_rec_model(self):
                    return True

                def recognize_text_crops(self, crops, *, trim_vertical=False):
                    rec_calls.append(len(crops))
                    return [(detail_text, 0.92, 0.98) for _ in crops]

            action._battle_perception_engine = _FakeRecEngine()
        else:
            action._battle_perception_engine = None

        def post_click(x, y):
            clicks.append((x, y))
            return NS(job_id=len(clicks), succeeded=True, wait=lambda: None)

        def screencap():
            return pre_img if not clicks else sel_img

        def reco(node, img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=True)
            if node == "ProduceHIF__ProduceRecognitionCards":
                cur = box0 if img is pre_img else box0_raised
                return NS(hit=True, all_results=[NS(label="cards", box=cur, score=0.95)])
            if node == "ProduceHIF__ProduceIdentityDetail":
                ocr_calls.append(pipeline_override)
                return NS(hit=True, filtered_results=[NS(text=detail_text, score=0.96, box=[160, 445, 220, 32])])
            return NS(hit=False, filtered_results=[], all_results=[])

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_click=post_click,
                    post_screencap=lambda: NS(wait=lambda: NS(get=screencap)),
                ),
            ),
            run_recognition=reco,
        )

        orig_panel_roi = bv.panel_title_roi

        def spy_panel_roi(img):
            panel_roi_calls.append(1)
            return orig_panel_roi(img)

        with patch.object(bv, "panel_title_roi", side_effect=spy_panel_roi), \
                patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: screencap()), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            selected = action._hif_select_card(ctx, pre_img, 0)

        return selected, clicks, rec_calls, ocr_calls, panel_roi_calls

    def test_select_card_learns_unique_card_upgrade_with_zero_extra_clicks_and_fixes_t4_unknown(self):
        action = _make_action()
        self.assertIsNone(action._lookup_battle_upgrade_memory("あなたがくれた夢+"))

        # Run #2 B1 T1: あなたがくれた夢+ 被邻牌遮挡 (upgraded=None)，选牌展开详情顺手补记 True
        selected, clicks, rec_calls, ocr_calls, panel_roi_calls = self._run_select_with_detail_text(
            action,
            slot_key="あなたがくれた夢+",
            detail_text="あなたがくれた夢+",
            upgraded=None,
            use_engine_rec=True,
        )
        self.assertIsNotNone(selected)
        self.assertEqual(len(clicks), 1)
        self.assertEqual(rec_calls, [1])
        self.assertEqual(ocr_calls, [])
        # panel_title_roi 仅来自选牌前的 1 次 + 确认循环 2 帧，顺手记强化零重复扫描
        self.assertEqual(len(panel_roi_calls), 3)
        self.assertIs(action._lookup_battle_upgrade_memory("あなたがくれた夢+"), True)
        self.assertIs(action._hif_detail_upgraded[0], True)

        # Run #2 B1 T4: 再次抓到遮挡态 あなたがくれた夢+ (upgraded=None)，_confirm_card_hand 自动回填 True
        hand_t4 = [
            {
                "box": [20, 884, 188, 250],
                "key": "あなたがくれた夢+",
                "conf": 0.95,
                "upgraded": None,
                "customized": False,
                "custom_count": None,
            }
        ]
        self.assertEqual(action._confirm_card_hand(hand_t4), "wait")
        self.assertEqual(action._confirm_card_hand(hand_t4), "stable")
        self.assertIs(hand_t4[0]["upgraded"], True)

        # T4 再次选中 unique=True 已记忆卡时，直接复用记忆零 OCR
        selected2, clicks2, rec_calls2, ocr_calls2, _ = self._run_select_with_detail_text(
            action,
            slot_key="あなたがくれた夢+",
            detail_text="あなたがくれた夢+",
            upgraded=None,
            use_engine_rec=True,
        )
        self.assertIsNotNone(selected2)
        self.assertEqual(len(clicks2), 1)
        self.assertEqual(rec_calls2, [])
        self.assertEqual(ocr_calls2, [])

    def test_select_card_learns_unupgraded_via_context_ocr_fallback(self):
        action = _make_action()
        selected, clicks, _rec_calls, ocr_calls, _ = self._run_select_with_detail_text(
            action,
            slot_key="静かな意志+",
            detail_text="静かな意志",
            upgraded=None,
            use_engine_rec=False,
        )
        self.assertIsNotNone(selected)
        self.assertEqual(len(clicks), 1)
        self.assertEqual(len(ocr_calls), 1)
        self.assertIs(action._lookup_battle_upgrade_memory("静かな意志+"), False)
        self.assertIs(action._hif_detail_upgraded[0], False)

    def test_multi_version_same_name_card_flips_to_mixed_without_pollution(self):
        action = _make_action()

        # T1: 卡组含 1 张 思考の基本+ 与 1 张 思考の基本 (unique=False)；T1 先选中强化版
        self._run_select_with_detail_text(
            action,
            slot_key="思考の基本+",
            detail_text="思考の基本+",
            upgraded=None,
            use_engine_rec=True,
        )
        self.assertIs(action._lookup_battle_upgrade_memory("思考の基本+"), True)

        # T2: 抓到未强化版且被遮挡，_confirm_card_hand 暂用记忆回填并标记 _hif_detail_upgraded_from_memory
        hand_t2 = [
            {
                "box": [20, 884, 188, 250],
                "key": "思考の基本+",
                "conf": 0.95,
                "upgraded": None,
                "customized": False,
                "custom_count": None,
            }
        ]
        self.assertEqual(action._confirm_card_hand(hand_t2), "wait")
        self.assertEqual(action._confirm_card_hand(hand_t2), "stable")
        self.assertIs(hand_t2[0]["upgraded"], True)
        self.assertIn(0, action._hif_detail_upgraded_from_memory)

        # T2 选牌展开详情看到「思考の基本」（无 +）-> 立即发现多版本冲突并标 mixed 失效！
        selected_t2, _, rec_calls_t2, _, _ = self._run_select_with_detail_text(
            action,
            slot_key="思考の基本+",
            detail_text="思考の基本",
            upgraded=True,
            from_memory=True,
            use_engine_rec=True,
        )
        self.assertIsNotNone(selected_t2)
        self.assertEqual(rec_calls_t2, [1])
        self.assertIsNone(action._lookup_battle_upgrade_memory("思考の基本+"))
        self.assertEqual(action._battle_upgrade_memory_map().get("思考の基本"), "mixed")

        # T3: 后续回合不再被旧 True 污染，保持保守 None，且选牌不再重复 OCR
        hand_t3 = [
            {
                "box": [20, 884, 188, 250],
                "key": "思考の基本+",
                "conf": 0.95,
                "upgraded": None,
                "customized": False,
                "custom_count": None,
            }
        ]
        self.assertEqual(action._confirm_card_hand(hand_t3), "wait")
        self.assertEqual(action._confirm_card_hand(hand_t3), "stable")
        self.assertIsNone(hand_t3[0]["upgraded"])

        selected_t3, _, rec_calls_t3, _, _ = self._run_select_with_detail_text(
            action,
            slot_key="思考の基本+",
            detail_text="思考の基本+",
            upgraded=None,
            use_engine_rec=True,
        )
        self.assertIsNotNone(selected_t3)
        self.assertEqual(rec_calls_t3, [])
        self.assertEqual(action._battle_upgrade_memory_map().get("思考の基本"), "mixed")

    def test_temp_support_mismatched_title_and_non_upgradable_guards(self):
        # 1) 临时强化 ++ 不污染局内记忆
        act1 = _make_action()
        self._run_select_with_detail_text(
            act1,
            slot_key="シュプレヒコール+",
            detail_text="シュプレヒコール++",
            upgraded=None,
            use_engine_rec=True,
        )
        self.assertIsNone(act1._lookup_battle_upgrade_memory("シュプレヒコール+"))

        # 2) 未强化卡带临时支援蓝 '+' 不污染局内记忆
        act2 = _make_action()
        self._run_select_with_detail_text(
            act2,
            slot_key="思考の基本+",
            detail_text="思考の基本+",
            upgraded=None,
            blue_plus=True,
            use_engine_rec=True,
        )
        self.assertIsNone(act2._lookup_battle_upgrade_memory("思考の基本+"))

        # 3) 动画中间帧误扫到正文/他卡名严格拒记
        act3 = _make_action()
        self._run_select_with_detail_text(
            act3,
            slot_key="あなたがくれた夢+",
            detail_text="体力消費4",
            upgraded=None,
            use_engine_rec=True,
        )
        self._run_select_with_detail_text(
            act3,
            slot_key="あなたがくれた夢+",
            detail_text="脚光+",
            upgraded=None,
            use_engine_rec=True,
        )
        self.assertIsNone(act3._lookup_battle_upgrade_memory("あなたがくれた夢+"))
        self.assertIsNone(act3._lookup_battle_upgrade_memory("脚光+"))

        # 4) 不可强化 LR 卡跳过详情标题 OCR
        act4 = _make_action()
        _, _, rec_calls4, ocr_calls4, _ = self._run_select_with_detail_text(
            act4,
            slot_key="最高傑作",
            detail_text="最高傑作",
            upgraded=None,
            use_engine_rec=True,
        )
        self.assertEqual(rec_calls4, [])
        self.assertEqual(ocr_calls4, [])


class _FakeMaaRect:
    """模拟 maafw 5.16.1 maa.define.Rect：有 x/y/w/h 与 __iter__/__getitem__，无 __len__、无 __bool__。"""

    def __init__(self, x: int, y: int, w: int, h: int):
        self.x = x
        self.y = y
        self.w = w
        self.h = h

    def __iter__(self):
        return iter((self.x, self.y, self.w, self.h))

    def __getitem__(self, idx):
        return (self.x, self.y, self.w, self.h)[idx]


class Run4HotfixAndPlayerLogTests(unittest.TestCase):
    """第 4 局实机热修（#561 a/c/d）与玩家日志优化（#543）专项回归测试。"""

    def test_fake_maa_rect_has_no_len_and_zero_box_is_truthy(self):
        zero = _FakeMaaRect(0, 0, 0, 0)
        self.assertTrue(bool(zero))
        self.assertFalse(isinstance(zero, (list, tuple)))
        with self.assertRaises(TypeError):
            len(zero)  # type: ignore[arg-type]

    def test_rect_compat_tier1_close_stray_detail_move_roi_and_extract_text(self):
        action = _make_action()
        clicks: list[tuple[int, int]] = []
        run_tasks: list[str] = []
        action._click_running = lambda _c, x, y, **_k: (clicks.append((x, y)) or True)

        # 1) _close_stray_card_detail 直接消费 FakeMaaRect
        ctx1 = NS(
            tasker=NS(stopping=False),
            run_recognition=lambda _n, _img: NS(hit=True, box=_FakeMaaRect(310, 1140, 100, 60), best_result=None),
            run_task=run_tasks.append,
        )
        self.assertTrue(action._close_stray_card_detail(ctx1, _frame()))
        self.assertEqual(clicks, [(360, 1170)])
        self.assertEqual(run_tasks, [])

        # 2) _close_stray_card_detail 零框 Rect(0,0,0,0) 回落到 best_result.box，不误点 (0, 0)
        clicks.clear()
        ctx2 = NS(
            tasker=NS(stopping=False),
            run_recognition=lambda _n, _img: NS(
                hit=True,
                box=_FakeMaaRect(0, 0, 0, 0),
                best_result=NS(box=_FakeMaaRect(200, 1100, 80, 40)),
            ),
            run_task=run_tasks.append,
        )
        self.assertTrue(action._close_stray_card_detail(ctx2, _frame()))
        self.assertEqual(clicks, [(240, 1120)])

        # 3) _move_button_ocr_roi 兼容 FakeMaaRect 并跳过 Rect(0,0,0,0)
        roi1 = action._move_button_ocr_roi(NS(hit=True, box=_FakeMaaRect(380, 1160, 200, 60), best_result=None))
        self.assertEqual(roi1, [370, 1152, 220, 96])
        roi2 = action._move_button_ocr_roi(
            NS(hit=True, box=_FakeMaaRect(0, 0, 0, 0), best_result=NS(box=_FakeMaaRect(400, 1170, 180, 50)))
        )
        self.assertEqual(roi2, [390, 1162, 200, 86])

        # 4) _extract_move_reco_text 对 FakeMaaRect 按行/列正确排序
        reco_text = NS(
            hit=True,
            filtered_results=[
                NS(text="2/2", box=_FakeMaaRect(460, 1190, 50, 24)),
                NS(text="保留", box=_FakeMaaRect(420, 1155, 60, 24)),
            ],
        )
        self.assertEqual(action._extract_move_reco_text(reco_text), "保留 2/2")

        # 5) 手牌/飞牌/HUD 模板结果传 FakeMaaRect 零 TypeError
        det_card = NS(label="cards", box=_FakeMaaRect(100, 885, 188, 248), score=0.95)
        self.assertTrue(action._hif_valid_hand_result(det_card))
        det_zero = NS(label="cards", box=_FakeMaaRect(0, 0, 0, 0), score=0.95)
        self.assertFalse(action._hif_valid_hand_result(det_zero))
        det_flight = NS(label="cards", box=_FakeMaaRect(260, 420, 180, 240), score=0.92)
        self.assertEqual(action._hif_flight_boxes([det_flight]), [[260, 420, 180, 240]])

        ptr_ctx = NS(
            run_recognition=lambda *_a, **_k: NS(
                hit=True,
                all_results=[NS(box=_FakeMaaRect(8, 236, 56, 56), score=0.99)],
            )
        )
        cands = action._scan_pointer_candidates(ptr_ctx, _frame(), include_neutral=True)
        self.assertTrue(cands)
        self.assertEqual(cands[0]["box"], [8, 236, 56, 56])

    def test_upgrade_learn_rejects_garbled_suffix_protects_blue_plus_and_uses_trim_vertical(self):
        helper = SelectCardUpgradeMemoryP1Tests()
        trim_flags: list[bool] = []

        # 1) エキサイトナ 容错命中但不等于 base -> 严禁写入 False，且确认开启 trim_vertical=True
        act1 = _make_action()
        box0 = [100, 885, 188, 248]
        box0_raised = [100, 856, 188, 248]
        sel_img = _frame(60)
        _draw_detail_panel(sel_img)
        _draw_select_badge(sel_img, box0_raised)
        act1._hif_detail_keys[0] = "エキサイト+"

        class _SpyRecEngine:
            def has_rec_model(self):
                return True

            def recognize_text_crops(self, crops, *, trim_vertical=False):
                trim_flags.append(bool(trim_vertical))
                return [("エキサイトナ", 0.88, 0.94) for _ in crops]

        act1._battle_perception_engine = _SpyRecEngine()
        res = act1._maybe_learn_selected_card_upgrade(None, sel_img, 0, target_box=box0_raised)
        self.assertIsNone(res)
        self.assertEqual(trim_flags, [True])
        self.assertIsNone(act1._lookup_battle_upgrade_memory("エキサイト+"))
        self.assertNotIn("エキサイト", act1._battle_upgrade_memory_map())

        # 2) 已记忆 True 的非唯一卡复查遇到 エキサイトナ -> 绝不翻 mixed 污染记忆
        act1._record_battle_upgrade_memory("エキサイト+", True, from_detail=True)
        act1._hif_detail_upgraded[0] = True
        act1.__dict__.setdefault("_hif_detail_upgraded_from_memory", set()).add(0)
        self.assertIsNone(act1._maybe_learn_selected_card_upgrade(None, sel_img, 0, target_box=box0_raised))
        self.assertIs(act1._lookup_battle_upgrade_memory("エキサイト+"), True)

        # 3) 蓝 '+' 优先拦截：即使 OCR 漏 '+' 读成无 '+' 基名也绝不写入 False
        act2 = _make_action()
        blue_img = _frame(60)
        _draw_detail_panel(blue_img)
        _draw_select_badge(blue_img, box0_raised)
        _paint_blue_plus_on_nameplate(blue_img, box0_raised)
        act2._hif_detail_keys[0] = "思考の基本+"
        rec_called: list[int] = []

        class _NoCallEngine:
            def has_rec_model(self):
                return True

            def recognize_text_crops(self, crops, *, trim_vertical=False):
                rec_called.append(len(crops))
                return [("思考の基本", 0.95, 0.98) for _ in crops]

        act2._battle_perception_engine = _NoCallEngine()
        self.assertIsNone(act2._maybe_learn_selected_card_upgrade(None, blue_img, 0, target_box=box0_raised))
        self.assertEqual(rec_called, [])
        self.assertIsNone(act2._lookup_battle_upgrade_memory("思考の基本+"))

        # 4) 抬起卡橙 '+' 正向确证 True（防 OCR 漏 '+' 错写 False），但绝不采信橙 '+' False 跳过 OCR
        act3 = _make_action()
        act3._hif_detail_keys[0] = "エキサイト+"
        act3._hif_card_orange_plus_badge = lambda _img, _b: True
        act3._battle_perception_engine = _NoCallEngine()
        self.assertIs(act3._maybe_learn_selected_card_upgrade(None, sel_img, 0, target_box=box0_raised), True)
        self.assertEqual(rec_called, [])
        self.assertIs(act3._lookup_battle_upgrade_memory("エキサイト+"), True)

        act4 = _make_action()
        act4._hif_card_orange_plus_badge = lambda _img, _b: False
        selected4, clicks4, rec_calls4, _, _ = helper._run_select_with_detail_text(
            act4,
            slot_key="あなたがくれた夢+",
            detail_text="あなたがくれた夢+",
            upgraded=None,
            use_engine_rec=True,
        )
        self.assertIsNotNone(selected4)
        self.assertEqual(len(clicks4), 1)
        self.assertEqual(rec_calls4, [1])
        self.assertIs(act4._lookup_battle_upgrade_memory("あなたがくれた夢+"), True)

    def test_wait_until_playable_forwards_score_animating_to_probe_and_settle(self):
        action = _make_action()
        clock = _FakeClock(50.0)
        action._hif_clock_now = clock.now
        action._hif_screencap = lambda _c: _frame(60)
        action._is_battle_end = lambda *_a, **_k: False
        action._handle_move_cards = lambda *_a, **_k: False
        action._wait_running = lambda _c, s, **_k: (clock.advance(s) or True)

        observed_kwargs: list[dict] = []
        local_probe_checked: list[int] = []

        class _FakeSettle:
            min_settle_ms = 180.0
            stage_mode = StageMode.DYNAMIC_3D
            config = NS(bar_mask_min_px=1000, bar_mad_max=2.2, bar_iou_min=0.99, stage_live_mad=2.0)

            def reset_settle(self, **_k):
                return None

            def observe(self, _m, **kwargs):
                observed_kwargs.append(dict(kwargs))
                if len(observed_kwargs) == 1:
                    return _decision(settled=False, reason="hand_moving")
                if len(observed_kwargs) == 2:
                    return _decision(settled=False, reason="score_animating_gate")
                return _decision(settled=True, reason="settled")

        gate_seq = iter([
            NS(extra_play_banner=False, score_jumping=False, score_animating=False),
            NS(extra_play_banner=False, score_jumping=False, score_animating=True),
            NS(extra_play_banner=False, score_jumping=False, score_animating=False),
        ])
        fake_engine = NS(
            has_fast_probe_templates=lambda: True,
            has_yolo_model=lambda: False,
            fast_probe=lambda _img, _prev: FastFrameMetrics(
                skip_visible=True,
                skip_score=0.96,
                stage_mad=12.0,
                bar_mad=6.0,
                bar_iou=0.80,
                bar_mask_px=5000,
            ),
            probe_action_gates=lambda _img, _prev: next(gate_seq),
        )
        action._get_battle_perception_engine = lambda: fake_engine
        action._get_battle_settle_controller = lambda: _FakeSettle()
        action._check_hand_moving_box_stable = lambda *_a, **_k: (local_probe_checked.append(1) or True)

        ctx = NS(tasker=NS(stopping=False))
        self.assertTrue(action._wait_until_playable(ctx, confirmation_count=1, after_card_play=True))
        self.assertEqual([kw.get("score_animating") for kw in observed_kwargs], [False, True, False])
        # 第 2 帧 hand_moving_streak>=1 但 score_animating=True，局部静息框兜底必须被门禁拦截
        self.assertEqual(local_probe_checked, [])

    def test_select_card_score_burst_wait_caps_at_1_2s_releases_and_never_calls_sidebar_popup(self):
        # 1) 爆发得分大字持续超过 1.2s：必须有界放行继续点击，且绝不调用 _detect_sidebar_trigger_popup
        action = _make_action()
        clock = _FakeClock(200.0)
        action._hif_clock_now = clock.now
        action._wait_running = lambda _c, s, **_k: (clock.advance(s) or True)
        box0 = [100, 885, 188, 248]
        box0_raised = [100, 856, 188, 248]
        action._hif_bind_hand([(box0, 0.95)])
        pre_img = _frame(60)
        sel_img = _frame(60)
        _draw_detail_panel(sel_img)
        _draw_select_badge(sel_img, box0_raised)

        clicks: list[tuple[int, int]] = []
        burst_calls: list[int] = []
        sidebar_calls: list[int] = []

        def post_click(x, y):
            clicks.append((x, y))
            return NS(job_id=len(clicks), succeeded=True, wait=lambda: None)

        def screencap():
            return pre_img if not clicks else sel_img

        def reco(node, img, **_k):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=True)
            if node == "ProduceHIF__ProduceRecognitionCards":
                cur = box0 if img is pre_img else box0_raised
                return NS(hit=True, all_results=[NS(label="cards", box=cur, score=0.95)])
            return NS(hit=False, filtered_results=[], all_results=[])

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_click=post_click,
                    post_screencap=lambda: NS(wait=lambda: NS(get=screencap)),
                ),
            ),
            run_recognition=reco,
        )
        action._hif_screencap = lambda _c: screencap()
        with patch.object(
            battle_perception,
            "_detect_score_burst_digits",
            side_effect=lambda _img: (burst_calls.append(1) or True),
        ), patch.object(
            battle_perception,
            "_detect_sidebar_trigger_popup",
            side_effect=lambda _img: (sidebar_calls.append(1) or True),
        ):
            selected = action._hif_select_card(ctx, pre_img, 0)

        self.assertIsNotNone(selected)
        self.assertEqual(len(clicks), 1)
        self.assertEqual(sidebar_calls, [])
        # 首次探测 + 12 步 0.10s 复核（总等待 1.20s 硬上限后必放行点击）
        self.assertEqual(len(burst_calls), 13)
        self.assertGreaterEqual(clock.now() - 200.0, 1.2)
        self.assertLess(clock.now() - 200.0, 1.65)

        # 2) 等待期间 SkipRound 消失 -> 安全中止且 0 点击
        action2 = _make_action()
        clock2 = _FakeClock(300.0)
        action2._hif_clock_now = clock2.now
        action2._wait_running = lambda _c, s, **_k: (clock2.advance(s) or True)
        action2._hif_bind_hand([(box0, 0.95)])
        action2._hif_screencap = lambda _c: pre_img
        clicks2: list[tuple[int, int]] = []
        skip_checks = [0]

        def reco_skip_gone(node, _img, **_k):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                skip_checks[0] += 1
                return NS(hit=(skip_checks[0] == 1))
            if node == "ProduceHIF__ProduceRecognitionCards":
                return NS(hit=True, all_results=[NS(label="cards", box=box0, score=0.95)])
            return NS(hit=False, filtered_results=[], all_results=[])

        ctx2 = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: clicks2.append((x, y)) or NS(job_id=1, succeeded=True, wait=lambda: None)),
            ),
            run_recognition=reco_skip_gone,
        )
        with patch.object(battle_perception, "_detect_score_burst_digits", return_value=True), \
                patch.object(battle_perception, "_detect_sidebar_trigger_popup", side_effect=AssertionError("禁止调用")):
            self.assertIsNone(action2._hif_select_card(ctx2, pre_img, 0))
        self.assertEqual(clicks2, [])

    def test_player_logs_p0_p1_and_custom_badge_formatting(self):
        reco_mod = _MODS["battle_recognition"]

        # 1) _play_fallback 三跳过分支精准设置 _hif_skip_reason，不出现矛盾「策略等待」
        skip_reasons: list[str] = []
        action = _make_action()
        action._skip_round = lambda _c: skip_reasons.append(action._hif_skip_reason or "策略等待")
        action._play_a_card = lambda *_a: True
        box0 = [100, 885, 188, 248]

        # 分支 A：无可用牌
        action._get_card_info = lambda *_a, **_k: (0, 0, 0, None, None)
        action._play_fallback(NS(), _frame(), [])
        self.assertEqual(skip_reasons[-1], "无可出牌")

        # 分支 B：受使用条件限制 + [定制2] 展示
        action._get_card_info = lambda *_a, **_k: (1, 0, 1, box0, box0)
        action._followups = None
        action._allowed_by_use_conditions = lambda _k: False

        def fake_ident(_c, _img, _b, *_a):
            action._hif_last_upgraded = True
            action._hif_last_customized = True
            action._hif_last_custom_count = 2
            return "脚光+", 0.0

        action._identify_card = fake_ident
        action._play_fallback(NS(), _frame(), [])
        self.assertEqual(skip_reasons[-1], "「脚光+[定制2]」未满足使用限制")

        # 分支 C：组合留卡限制（upgraded=None 不带假 '+'）
        action._followups = NS(active=True, ordinary_allowed=lambda *_a, **_k: False)
        action._allowed_by_use_conditions = lambda _k: True

        def fake_ident_unknown_up(_c, _img, _b, *_a):
            action._hif_last_upgraded = None
            action._hif_last_customized = None
            action._hif_last_custom_count = None
            return "精神統一+", 0.0

        action._identify_card = fake_ident_unknown_up
        action._play_fallback(NS(), _frame(), [])
        self.assertEqual(skip_reasons[-1], "出牌编排留卡（不单独打出「精神統一」）")

        # 2) _detect_battle_number 失败合并单条 WARNING 并置 _battle_number_unknown_warned=True
        act_bn = _make_action()
        act_bn._read_turn_count = lambda *_a: None
        act_bn._wait_running = lambda *_a, **_k: True
        warns: list[str] = []
        with patch.object(reco_mod, "logger", NS(warning=warns.append, info=lambda *_: None, debug=lambda *_: None)), \
                patch.object(COMMON, "_hif_nonbattle_screencap", lambda *_a, **_k: _frame()):
            self.assertIsNone(act_bn._detect_battle_number(NS(), _frame()))
        self.assertTrue(act_bn._battle_number_unknown_warned)
        self.assertEqual(len(warns), 1)
        self.assertIn("SKIP", warns[0])
        self.assertIn("饮料", warns[0])

        # 3) _handle_move_cards 区分条件用饮选卡/编排选卡，且保留未知来源省略「未知来源」
        act_mv = _make_action("全力")
        captured_labels: list[str] = []
        act_mv._select_move_cards = lambda _c, _img, _t, _o, lbl, **_k: (captured_labels.append(lbl) or True)
        mv_ctx = NS(run_recognition=lambda *_a, **_k: NS(hit=True))

        act_mv._followup_move_targets = ["脚光+"]
        act_mv._followup_move_label = None
        act_mv._pending_drink_turn_meta = {"kind": "hud"}
        act_mv._handle_move_cards(mv_ctx, _frame())
        self.assertEqual(captured_labels[-1], "HIF条件用饮选卡")

        act_mv._pending_drink_turn_meta = None
        act_mv._followup_move_label = "HIF条件用饮选卡"
        act_mv._handle_move_cards(mv_ctx, _frame())
        self.assertEqual(captured_labels[-1], "HIF条件用饮选卡")

        act_mv._followup_move_label = None
        act_mv._handle_move_cards(mv_ctx, _frame())
        self.assertEqual(captured_labels[-1], "HIF出牌编排选卡")

        act_mv._followup_move_targets = None
        act_mv._move_drink_source = None
        act_mv._hold_source = None
        act_mv.hold_priority_ordered = False
        act_mv._handle_move_cards(mv_ctx, _frame())
        self.assertEqual(captured_labels[-1], "HIF保留（先找到先保留）")
        self.assertNotIn("未知来源", captured_labels[-1])

        # 4) _select_move_cards 超过 5 张截断 + [定制2] 格式 + _submit_move 去「移動/移动页」混用
        act_sel = _make_action()
        infos_mv: list[str] = []
        warns_mv: list[str] = []
        debugs_mv: list[str] = []
        fake_log_mv = NS(info=infos_mv.append, warning=warns_mv.append, debug=debugs_mv.append)
        act_sel._is_move_discard_modal = lambda *_a: False
        act_sel._move_has_panel = lambda *_a: True

        def fake_scan(_c, on_card, _lbl):
            act_sel._move_last_cell_custom = (True, 2)
            on_card("存在感+", (0, (139, 569)))
            return True

        act_sel._scan_move_cards = fake_scan
        act_sel._move_ensure_visible = lambda _c, loc: loc[1]
        act_sel._move_tap = lambda _c, _pos, loc: setattr(act_sel, "_move_last_tap", loc)
        act_sel._read_move_title_stable = lambda _c: "存在感+"
        act_sel._wait_for_move_enabled = lambda _c: True
        act_sel._submit_move = lambda _c, _l: True
        targets7 = ["存在感+", "国民的アイドル+", "脚光+", "精神統一+", "成就+", "魅惑の視線+", "至高のエンタメ+"]
        with patch.object(reco_mod, "logger", fake_log_mv):
            self.assertTrue(act_sel._select_move_cards(NS(), _frame(), targets7, True, "HIF保留（按优先级）"))
        self.assertTrue(any("等共7张" in m for m in infos_mv), infos_mv)
        self.assertTrue(any("完整名单(7张)" in m for m in debugs_mv), debugs_mv)
        self.assertTrue(any("「存在感+[定制2]」" in m for m in infos_mv), infos_mv)
        self.assertTrue(any("选择「存在感+[定制2]」" in m for m in infos_mv), infos_mv)
        self.assertFalse(any("已定制" in m for m in infos_mv), infos_mv)

        # 4b) _confirm_card_hand 超时告警含 [定制2] 且 upgraded=None 不带假 '+'
        act_hand = _make_action()
        hand_clock = _FakeClock(450.0)
        act_hand._hif_clock_now = hand_clock.now
        hand_warns: list[str] = []
        hand_cards = [
            {"key": "国民的アイドル+", "box": [100, 885, 188, 248], "upgraded": True, "customized": True, "custom_count": 2},
            {"key": "精神統一+", "box": [320, 885, 188, 248], "upgraded": None, "customized": False, "custom_count": None},
        ]
        with patch.object(reco_mod, "logger", NS(warning=hand_warns.append, info=lambda *_: None, debug=lambda *_: None)):
            self.assertEqual(act_hand._confirm_card_hand(hand_cards, hand_card_count=2), "wait")
            hand_clock.advance(16.0)
            hand_cards2 = [
                {"key": "国民的アイドル+", "box": [100, 885, 188, 248], "upgraded": True, "customized": True, "custom_count": 2},
                {"key": "精神統一+", "box": [380, 885, 188, 248], "upgraded": None, "customized": False, "custom_count": None},
            ]
            self.assertEqual(act_hand._confirm_card_hand(hand_cards2, hand_card_count=2), "stable")
        self.assertEqual(len(hand_warns), 1)
        self.assertIn("国民的アイドル+[定制2]", hand_warns[0])
        self.assertIn("精神統一", hand_warns[0])
        self.assertNotIn("精神統一+", hand_warns[0])

        # 4c) _play_hif_card 已打出第N张含 [定制2]
        act_play = _make_action()
        play_clock = _FakeClock(470.0)
        act_play._hif_clock_now = play_clock.now
        act_play._wait_running = lambda _c, s, **_k: (play_clock.advance(s) or True)
        act_play._wait_until_playable = lambda *_a, **_k: True
        act_play._hif_bind_hand([(box0, 0.95)])
        act_play._hif_detail_keys[0] = "国民的アイドル+"
        act_play._hif_detail_upgraded[0] = True
        act_play._hif_detail_custom[0] = (True, 2)
        play_img = _frame(60)
        act_play._hif_screencap = lambda _c: play_img
        act_play._hif_frame_boxes = lambda *_a, **_k: [(box0, 0.95)]
        act_play._hif_select_card = lambda *_a, **_k: play_img
        act_play._hif_click_card = lambda *_a, **_k: True
        play_ctx = NS(
            tasker=NS(stopping=False),
            run_recognition=lambda *_a, **_k: NS(hit=False, all_results=[], filtered_results=[]),
        )
        play_infos: list[str] = []
        with patch.object(reco_mod, "logger", NS(info=play_infos.append, warning=lambda *_: None, debug=lambda *_: None)):
            self.assertTrue(act_play._play_hif_card(play_ctx, box0))
        self.assertTrue(any("已打出第1张「国民的アイドル+[定制2]」" in m for m in play_infos), play_infos)

        # _submit_move 告警不含「移動」或「移动页」
        act_sub = _make_action()
        clock_sub = _FakeClock(400.0)
        act_sub._hif_clock_now = clock_sub.now
        act_sub._wait_running = lambda _c, s, **_k: (clock_sub.advance(s) or True)
        act_sub._hif_screencap = lambda _c: _frame()
        sub_ctx = NS(
            run_task=lambda *_a: None,
            run_recognition=lambda node, *_a, **_k: NS(hit=(node == "ProduceHIF__ProduceRecognitionChooseMoveCards")),
        )
        with patch.object(reco_mod, "logger", fake_log_mv):
            self.assertFalse(act_sub._submit_move(sub_ctx, "HIF保留（按优先级）"))
        self.assertTrue(warns_mv)
        self.assertFalse(any("移動" in m or "移动页" in m for m in warns_mv), warns_mv)

        # 5) _hif_click_card 失败告警去 @ point job_id=（沉入 debug）
        click_warns: list[str] = []
        click_debugs: list[str] = []
        bad_ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda _x, _y: NS(job_id=777, succeeded=False, wait=lambda: None)),
            )
        )
        with patch.object(reco_mod, "logger", NS(warning=click_warns.append, debug=click_debugs.append, info=lambda *_: None)):
            self.assertFalse(action._hif_click_card(bad_ctx, box0, 0, "选中", 0))
        self.assertEqual(len(click_warns), 1)
        self.assertNotIn("job_id=", click_warns[0])
        self.assertNotIn("@", click_warns[0])
        self.assertTrue(any("job_id=777" in m for m in click_debugs), click_debugs)

        # 6) HUD 图标异常优先 _BATTLE_METRIC_LABELS 中文名 + 高频异常限频防刷屏
        act_hud = _make_action()
        hud_clock = _FakeClock(500.0)
        act_hud._hif_clock_now = hud_clock.now
        hud_warns: list[str] = []
        hud_debugs: list[str] = []
        boom_ctx = NS(run_recognition=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("ocr boom")))
        with patch.object(reco_mod, "logger", NS(warning=hud_warns.append, debug=hud_debugs.append, info=lambda *_: None)):
            act_hud._read_hud_buffs(boom_ctx, _frame(), {"enthusiasm"})
            act_hud._read_hud_buffs(boom_ctx, _frame(), {"enthusiasm"})
            act_hud._read_turn_count(boom_ctx, _frame())
            act_hud._read_turn_count(boom_ctx, _frame())
        buff_warns = [m for m in hud_warns if "状态图标" in m]
        self.assertEqual(len(buff_warns), 1)
        self.assertIn("HIF战斗状态:", buff_warns[0])
        self.assertIn("左侧状态·干劲", buff_warns[0])
        self.assertNotIn("やる気", buff_warns[0])
        self.assertNotIn("RuntimeError(", buff_warns[0])
        turn_warns = [m for m in hud_warns if "剩余回合数" in m]
        self.assertEqual(len(turn_warns), 1)
        self.assertNotIn("RuntimeError(", turn_warns[0])


if __name__ == "__main__":
    unittest.main()
