"""HIF 战斗引擎自适应稳态、状态机执行器、战报追踪与传输适配测试。"""
from __future__ import annotations

import sys
import json
import types
import pathlib
import tempfile
import unittest
import importlib
from dataclasses import field, dataclass
from unittest.mock import patch

import numpy as np

from extensions.hif.battle_engine.trace import BattleTraceRecorder
from extensions.hif.battle_engine.settle import (
    StageMode,
    AdaptiveSettleController,
    check_canonical_rest_geometry,
)
from extensions.hif.battle_engine.transport import (
    BattleTransport,
    MaaBattleTransport,
    NetworkRetryTimeoutError,
    scale_point,
    network_dialog_possible,
)
from extensions.hif.battle_engine.state_machine import (
    BattleState,
    BattleFatalError,
    BattleStateMachine,
    compute_card_interior_mad,
    default_probe_selection,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]


@dataclass
class FakeMetrics:
    skip_visible: bool = True
    stage_mad: float = 48.0
    bar_mad: float = 0.5
    bar_iou: float = 0.996
    bar_mask_px: int = 4200
    flashing: bool = False
    move_cards_open: bool = False
    battle_end_visible: bool = False
    drink_detail_open: bool = False
    card_detail_open: bool = False
    panel_open: bool = False
    target_orange_badge: bool = False
    any_orange_badge: bool = False
    same_title_panel: bool = True
    max_card_rise_px: float = 0.0
    baseline_inner_mad: float = 0.3
    selected_index: int = -1
    network_error_visible: bool = False


@dataclass
class FakeHandCard:
    slot: int
    box: list[int]
    card_id: int | None = 816
    key: str | None = "脚光+"
    conf: float = 0.95
    yolo_label: str = "cards"


@dataclass
class FakeHud:
    remaining_turns: int | None = 9


@dataclass
class FakeFrameState:
    cards: list[FakeHandCard]
    hud: FakeHud = field(default_factory=FakeHud)
    raw_detections: list[dict] | None = None


class VirtualClock:
    def __init__(self, start: float = 100.0) -> None:
        self.t: float = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += max(0.0, float(dt))


class VirtualBattleTransport:
    def __init__(
        self,
        clock: VirtualClock,
        *,
        screencap_cost_ms: float = 5.5,
        frame_factory=None,
    ) -> None:
        self.clock = clock
        self.screencap_cost_ms = screencap_cost_ms
        self._frame_factory = frame_factory
        self.stopping = False
        self.clicks: list[tuple[float, int, int]] = []
        self.swipes: list[tuple[float, int, int, int, int, int, int]] = []
        self.last_screencap_ms: float = screencap_cost_ms
        self._on_click = None

    def screencap(self) -> np.ndarray:
        self.last_screencap_ms = self.screencap_cost_ms
        if self._frame_factory is not None:
            return self._frame_factory(self.clock.now())
        return np.zeros((16, 16, 3), dtype=np.uint8)

    def click(self, x: int, y: int) -> bool:
        if self.stopping:
            return False
        now = self.clock.now()
        self.clicks.append((now, int(x), int(y)))
        if self._on_click is not None:
            self._on_click(now, int(x), int(y))
        return True

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int = 650, *, end_hold: int = 0) -> bool:
        if self.stopping:
            return False
        self.swipes.append((self.clock.now(), int(x1), int(y1), int(x2), int(y2), int(duration), int(end_hold)))
        return True

    def is_stopping(self) -> bool:
        return self.stopping

    def run_ocr_fallback(self, image, roi, expected=r"[^\n]+", *, node_name="ProduceHIF__ProduceIdentityName", **extra):
        return None

    def now(self) -> float:
        return self.clock.now()

    def sleep(self, seconds: float) -> bool:
        if self.stopping:
            return False
        self.clock.advance(seconds)
        return not self.stopping


class ScriptedPerception:
    def __init__(self, probe_fn, perceive_fn) -> None:
        self._probe_fn = probe_fn
        self._perceive_fn = perceive_fn
        self.fast_probe_calls: int = 0
        self.full_perceive_calls: int = 0

    def fast_probe(self, frame: np.ndarray, prev_frame=None) -> FakeMetrics:
        self.fast_probe_calls += 1
        return self._probe_fn(frame, prev_frame)

    def full_perceive(self, frame: np.ndarray, **kwargs) -> FakeFrameState:
        self.full_perceive_calls += 1
        return self._perceive_fn(frame)


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


class _BlockCv2:
    def find_spec(self, name, path=None, target=None):
        if name == "cv2" or name.startswith("cv2."):
            raise ImportError(f"cv2 blocked: {name}")
        return None


class BattleEngineFsmTests(unittest.TestCase):
    def test_01_smooth_60fps_fast_settle_and_zero_yolo_select_confirm(self):
        clock = VirtualClock(0.0)
        transport = VirtualBattleTransport(clock, screencap_cost_ms=5.5)
        card_box = [120, 884, 188, 250]
        state_box = {"phase": "hand", "select_at": None, "confirm_at": None}

        def on_click(now: float, _x: int, _y: int) -> None:
            if state_box["phase"] == "hand":
                state_box["phase"] = "selected"
                state_box["select_at"] = now
            elif state_box["phase"] == "selected":
                state_box["phase"] = "playing"
                state_box["confirm_at"] = now

        transport._on_click = on_click

        def probe(_frame, _prev):
            phase = state_box["phase"]
            if phase == "hand":
                return FakeMetrics(skip_visible=True, stage_mad=48.0, bar_mad=0.5, bar_iou=0.996, bar_mask_px=4200)
            if phase == "selected":
                return FakeMetrics(
                    skip_visible=True,
                    stage_mad=45.0,
                    bar_mad=0.4,
                    bar_iou=0.997,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    same_title_panel=True,
                    selected_index=0,
                )
            return FakeMetrics(skip_visible=False, stage_mad=55.0, bar_mad=28.0, bar_iou=0.55)

        def perceive(_frame):
            return FakeFrameState(cards=[FakeHandCard(slot=0, box=list(card_box), key="脚光+")])

        perception = ScriptedPerception(probe, perceive)
        played_events: list[dict] = []

        def decide(fs):
            if played_events:
                return {"type": "stop"}
            return {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": fs.cards[0].key}

        fsm = BattleStateMachine(
            transport,
            perception,
            decide,
            on_play_confirmed=lambda dec: played_events.append(dec),
        )
        while fsm.confirmed_plays < 1:
            out = fsm.step()
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)

        self.assertEqual(fsm.settle.stage_mode, StageMode.DYNAMIC_3D)
        self.assertEqual(fsm.confirmed_plays, 1)
        self.assertEqual(fsm.state, BattleState.WAIT_ANIMATION)
        self.assertEqual(perception.full_perceive_calls, 1)
        self.assertEqual(len(transport.clicks), 2)
        first_click_t, second_click_t = transport.clicks[0][0], transport.clicks[1][0]
        self.assertGreaterEqual(first_click_t * 1000.0, 240.0)
        self.assertLessEqual(first_click_t * 1000.0, 320.0)
        select_confirm_ms = (second_click_t - first_click_t) * 1000.0
        self.assertGreaterEqual(select_confirm_ms, 240.0)
        self.assertLessEqual(select_confirm_ms, 320.0)

    def test_02_10fps_moderate_low_fps_expands_settle_window(self):
        clock = VirtualClock(0.0)
        transport = VirtualBattleTransport(clock, screencap_cost_ms=12.0)
        render_period = 0.115
        last_render_id = [-1]
        phase = ["hand"]

        def on_click(_now: float, _x: int, _y: int) -> None:
            if phase[0] == "hand":
                phase[0] = "selected"
            elif phase[0] == "selected":
                phase[0] = "playing"

        transport._on_click = on_click

        def probe(_frame, _prev):
            render_id = int(clock.now() / render_period)
            is_new_render = render_id != last_render_id[0]
            last_render_id[0] = render_id
            stage_mad = 42.0 if is_new_render else 0.0
            if phase[0] == "hand":
                return FakeMetrics(skip_visible=True, stage_mad=stage_mad, bar_mad=0.5 if is_new_render else 0.0, bar_iou=0.996)
            if phase[0] == "selected":
                return FakeMetrics(
                    skip_visible=True,
                    stage_mad=stage_mad,
                    bar_mad=0.4 if is_new_render else 0.0,
                    bar_iou=0.997,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return FakeMetrics(skip_visible=False, stage_mad=stage_mad, bar_mad=20.0, bar_iou=0.6)

        perception = ScriptedPerception(
            probe,
            lambda _f: FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])]),
        )
        fsm = BattleStateMachine(
            transport,
            perception,
            lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "脚光+"},
        )
        while fsm.confirmed_plays < 1:
            out = fsm.step()
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)

        self.assertEqual(fsm.settle.stage_mode, StageMode.DYNAMIC_3D)
        self.assertGreater(fsm.settle.ema_frame_period_ms, 100.0)
        self.assertGreater(fsm.settle.min_settle_ms, 260.0)
        self.assertEqual(len(transport.clicks), 2)
        self.assertGreater(transport.clicks[0][0] * 1000.0, 280.0)

    def test_03_5fps_mid_animation_500ms_freeze_zero_false_settle_and_geometry_gate(self):
        clock = VirtualClock(0.0)
        transport = VirtualBattleTransport(clock, screencap_cost_ms=15.0)
        # 0-0.45s 动画, 0.45-1.02s 冻结, >=1.02s 恢复 5 FPS（首帧注入异常几何）
        render_period = 0.200
        last_render = [-1]
        phase = ["hand"]
        geometry_injected = [False]

        def on_click(_now: float, _x: int, _y: int) -> None:
            if phase[0] == "hand":
                phase[0] = "selected"
            elif phase[0] == "selected":
                phase[0] = "playing"

        transport._on_click = on_click

        def probe(_frame, _prev):
            t = clock.now()
            if 0.45 <= t < 1.02:
                return FakeMetrics(skip_visible=True, stage_mad=0.0, bar_mad=0.0, bar_iou=1.0, bar_mask_px=4200)
            render_id = int(t / render_period)
            is_new = render_id != last_render[0]
            last_render[0] = render_id
            stage_mad = 45.0 if is_new else 0.0
            if t < 0.45:
                return FakeMetrics(skip_visible=True, stage_mad=stage_mad, bar_mad=24.0 if is_new else 0.0, bar_iou=0.72)
            if phase[0] == "hand":
                return FakeMetrics(skip_visible=True, stage_mad=stage_mad, bar_mad=0.6 if is_new else 0.0, bar_iou=0.996)
            if phase[0] == "selected":
                return FakeMetrics(
                    skip_visible=True,
                    stage_mad=stage_mad,
                    bar_mad=0.5 if is_new else 0.0,
                    bar_iou=0.997,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return FakeMetrics(skip_visible=False, stage_mad=stage_mad, bar_mad=25.0, bar_iou=0.5)

        def perceive(_frame):
            if not geometry_injected[0]:
                geometry_injected[0] = True
                return FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 896, 188, 223])])
            return FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])])

        perception = ScriptedPerception(probe, perceive)
        fsm = BattleStateMachine(
            transport,
            perception,
            lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "脚光+"},
        )

        while clock.now() < 1.00:
            out = fsm.step()
            self.assertNotEqual(fsm.state, BattleState.READY_TO_ACT)
            self.assertEqual(len(transport.clicks), 0)
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)

        self.assertEqual(fsm.settle.stage_mode, StageMode.DYNAMIC_3D)
        self.assertGreaterEqual(fsm.settle.observed_freeze_ms, 500.0)
        self.assertGreaterEqual(fsm.settle.recent_freeze_ms, 500.0)
        self.assertGreaterEqual(fsm.settle.min_settle_ms, 850.0)
        self.assertGreaterEqual(fsm.settle.select_retry_wait_s, 4.0)

        while fsm.confirmed_plays < 1:
            out = fsm.step()
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)

        self.assertEqual(fsm.confirmed_plays, 1)
        self.assertEqual(len(transport.clicks), 2)
        self.assertGreaterEqual(perception.full_perceive_calls, 2)

        ctrl = AdaptiveSettleController()
        ctrl.observe(FakeMetrics(stage_mad=45.0), now_s=0.0, screencap_ms=5.0)
        for i in range(1, 9):
            ctrl.observe(FakeMetrics(stage_mad=0.0), now_s=i * 0.07, screencap_ms=5.0)
        peak_freeze = ctrl.recent_freeze_ms
        self.assertGreaterEqual(peak_freeze, 490.0)
        t = 0.63
        for _ in range(250):
            ctrl.observe(FakeMetrics(stage_mad=45.0), now_s=t, screencap_ms=5.0)
            t += 0.07
        self.assertLess(ctrl.recent_freeze_ms, peak_freeze * 0.5)

    def test_04_static_2d_stage_auto_switch_no_1s_penalty_and_hot_return_3d(self):
        clock = VirtualClock(0.0)
        transport = VirtualBattleTransport(clock, screencap_cost_ms=6.0)
        stage_3d_resumed = [False]
        card_phase = ["hand"]
        card_spawn_at = [0.0]

        def on_click(_now: float, _x: int, _y: int) -> None:
            if card_phase[0] == "hand":
                card_phase[0] = "selected"
            elif card_phase[0] == "selected":
                card_phase[0] = "playing"

        transport._on_click = on_click
        play_done_times: list[float] = []

        def on_play_confirmed(_dec):
            play_done_times.append(clock.now())
            card_phase[0] = "anim"
            card_spawn_at[0] = clock.now() + 0.21

        def probe(_frame, _prev):
            t = clock.now()
            stage_mad = 35.0 if stage_3d_resumed[0] else 0.0
            if card_phase[0] == "anim" and t >= card_spawn_at[0]:
                card_phase[0] = "hand"
            if card_phase[0] == "hand":
                return FakeMetrics(skip_visible=True, stage_mad=stage_mad, bar_mad=0.2, bar_iou=0.999)
            if card_phase[0] == "selected":
                return FakeMetrics(
                    skip_visible=True,
                    stage_mad=stage_mad,
                    bar_mad=0.2,
                    bar_iou=0.999,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return FakeMetrics(skip_visible=False, stage_mad=stage_mad, bar_mad=22.0, bar_iou=0.5)

        perception = ScriptedPerception(
            probe,
            lambda _f: FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])]),
        )
        fsm = BattleStateMachine(
            transport,
            perception,
            lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "脚光+"},
            on_play_confirmed=on_play_confirmed,
        )

        while fsm.confirmed_plays < 1:
            out = fsm.step()
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)

        self.assertEqual(fsm.settle.stage_mode, StageMode.STATIC_2D)
        self.assertEqual(fsm.settle.recent_freeze_ms, 0.0)

        clicks_before_card2 = len(transport.clicks)
        card2_appear_t = card_spawn_at[0]
        while fsm.confirmed_plays < 2:
            out = fsm.step()
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)

        card2_select_t = transport.clicks[clicks_before_card2][0]
        card2_confirm_t = transport.clicks[clicks_before_card2 + 1][0]
        self.assertLess(card2_select_t - card2_appear_t, 0.45)
        self.assertGreaterEqual((card2_confirm_t - card2_select_t) * 1000.0, 260.0)
        self.assertLess((card2_confirm_t - card2_select_t) * 1000.0, 420.0)
        self.assertEqual(fsm.settle.recent_freeze_ms, 0.0)

        stage_3d_resumed[0] = True
        fsm.step()
        self.assertEqual(fsm.settle.stage_mode, StageMode.DYNAMIC_3D)

        slow_ctrl = AdaptiveSettleController()
        for idx in range(35):
            slow_ctrl.observe(FakeMetrics(stage_mad=0.0, skip_visible=True), now_s=idx * 0.07, screencap_ms=65.0)
        self.assertEqual(slow_ctrl.stage_mode, StageMode.PROBING)

    def test_05_dark_nemuke_empty_hand_and_dimmed_cutin_low_mask_bypass(self):
        clock = VirtualClock(0.0)
        transport = VirtualBattleTransport(clock)
        phase = ["hand"]

        def on_click(_now, _x, _y):
            phase[0] = "selected" if phase[0] == "hand" else "playing"

        transport._on_click = on_click

        def probe_nemuke(_f, _p):
            if phase[0] == "hand":
                return FakeMetrics(skip_visible=True, stage_mad=44.0, bar_mad=19.5, bar_iou=0.18, bar_mask_px=260)
            if phase[0] == "selected":
                return FakeMetrics(
                    skip_visible=True,
                    stage_mad=44.0,
                    bar_mad=15.0,
                    bar_iou=0.15,
                    bar_mask_px=260,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return FakeMetrics(skip_visible=False, stage_mad=50.0, bar_mask_px=0)

        nemuke_card = FakeHandCard(slot=0, box=[266, 884, 188, 250], card_id=999, key="眠気")
        perception = ScriptedPerception(probe_nemuke, lambda _f: FakeFrameState(cards=[nemuke_card]))
        fsm = BattleStateMachine(
            transport,
            perception,
            lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "眠気"},
        )
        while fsm.confirmed_plays < 1:
            out = fsm.step()
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)
        self.assertEqual(fsm.confirmed_plays, 1)
        self.assertEqual(perception.full_perceive_calls, 1)

        clock2 = VirtualClock(0.0)
        transport2 = VirtualBattleTransport(clock2)
        perception2 = ScriptedPerception(
            lambda _f, _p: FakeMetrics(skip_visible=True, stage_mad=46.0, bar_mad=0.0, bar_iou=0.0, bar_mask_px=0),
            lambda _f: FakeFrameState(cards=[]),
        )
        fsm2 = BattleStateMachine(transport2, perception2, lambda _fs: {"type": "skip"})
        while fsm2.confirmed_skips < 1:
            out = fsm2.step()
            if out.sleep_s > 0:
                transport2.sleep(out.sleep_s)
        self.assertEqual(fsm2.confirmed_skips, 1)
        self.assertEqual(perception2.full_perceive_calls, 1)

        ctrl = AdaptiveSettleController()
        dec = None
        for i in range(6):
            dec = ctrl.observe(
                FakeMetrics(skip_visible=True, stage_mad=40.0, bar_mad=12.0, bar_iou=0.35, bar_mask_px=620),
                now_s=i * 0.07,
                screencap_ms=5.0,
            )
        assert dec is not None
        self.assertTrue(dec.settled)
        self.assertTrue(dec.low_mask_bypass)

    def test_06_slow_click_response_2_2s_never_double_clicks_and_six_gate_retry(self):
        clock = VirtualClock(0.0)
        transport = VirtualBattleTransport(clock)
        first_click_t = [None]
        confirmed_click_t = [None]

        def on_click(now: float, _x: int, _y: int) -> None:
            if first_click_t[0] is None:
                first_click_t[0] = now
            elif confirmed_click_t[0] is None:
                confirmed_click_t[0] = now

        transport._on_click = on_click

        def probe(_f, _p):
            t = clock.now()
            if confirmed_click_t[0] is not None:
                return FakeMetrics(skip_visible=False, stage_mad=48.0, bar_mad=20.0, bar_iou=0.5)
            if first_click_t[0] is not None and (t - first_click_t[0]) >= 2.2:
                return FakeMetrics(
                    skip_visible=True,
                    stage_mad=46.0,
                    bar_mad=0.4,
                    bar_iou=0.997,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return FakeMetrics(skip_visible=True, stage_mad=46.0, bar_mad=0.4, bar_iou=0.997, baseline_inner_mad=0.3)

        perception = ScriptedPerception(
            probe,
            lambda _f: FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])]),
        )
        fsm = BattleStateMachine(
            transport,
            perception,
            lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "脚光+"},
        )
        while fsm.confirmed_plays < 1:
            out = fsm.step()
            if first_click_t[0] is not None and (clock.now() - first_click_t[0]) < 2.2:
                self.assertEqual(len(transport.clicks), 1)
            if out.sleep_s > 0:
                transport.sleep(out.sleep_s)
        self.assertEqual(len(transport.clicks), 2)
        self.assertGreaterEqual(transport.clicks[1][0] - transport.clicks[0][0], 2.2)

        clock_ok = VirtualClock(0.0)
        transport_ok = VirtualBattleTransport(clock_ok)
        select_clicks_ok = [0]

        def on_click_ok(_now, _x, _y):
            select_clicks_ok[0] += 1

        transport_ok._on_click = on_click_ok

        def probe_ok(_f, _p):
            if select_clicks_ok[0] >= 2:
                return FakeMetrics(
                    skip_visible=True,
                    stage_mad=45.0,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return FakeMetrics(
                skip_visible=True,
                stage_mad=45.0,
                bar_mad=0.4,
                bar_iou=0.997,
                panel_open=False,
                target_orange_badge=False,
                any_orange_badge=False,
                max_card_rise_px=0.0,
                baseline_inner_mad=0.4,
            )

        fsm_ok = BattleStateMachine(
            transport_ok,
            ScriptedPerception(probe_ok, lambda _f: FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])])),
            lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "脚光+"},
        )
        while fsm_ok.state != BattleState.CONFIRMING:
            out = fsm_ok.step()
            if out.sleep_s > 0:
                transport_ok.sleep(out.sleep_s)
        self.assertEqual(len(transport_ok.clicks), 3)
        self.assertGreaterEqual(transport_ok.clicks[1][0] - transport_ok.clicks[0][0], 3.0)

        gate_breakers = {
            "a_frozen": {"stage_mad": 0.0},
            "b_panel_open": {"panel_open": True},
            "c_orange_badge": {"any_orange_badge": True},
            "d_card_raised": {"max_card_rise_px": 10.0},
            "e_no_skip": {"skip_visible": False},
            "f_baseline_mad_high": {"baseline_inner_mad": 3.5},
        }
        for case_name, overrides in gate_breakers.items():
            with self.subTest(gate=case_name):
                c = VirtualClock(0.0)
                tr = VirtualBattleTransport(c)
                clicked = [False]
                tr._on_click = lambda _n, _x, _y, flag=clicked: flag.__setitem__(0, True)

                def probe_fail(_f, _p, ov=overrides, flag=clicked):
                    if not flag[0]:
                        return FakeMetrics(skip_visible=True, stage_mad=48.0, bar_mad=0.4, bar_iou=0.997)
                    return FakeMetrics(
                        skip_visible=ov.get("skip_visible", True),
                        stage_mad=ov.get("stage_mad", 48.0),
                        bar_mad=0.4,
                        bar_iou=0.997,
                        panel_open=ov.get("panel_open", False),
                        target_orange_badge=False,
                        any_orange_badge=ov.get("any_orange_badge", False),
                        max_card_rise_px=ov.get("max_card_rise_px", 0.0),
                        baseline_inner_mad=ov.get("baseline_inner_mad", 0.3),
                        selected_index=-1,
                    )

                machine = BattleStateMachine(
                    tr,
                    ScriptedPerception(
                        probe_fail,
                        lambda _f: FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])]),
                    ),
                    lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "脚光+"},
                )
                while machine.state != BattleState.SELECTING:
                    o = machine.step()
                    if o.sleep_s > 0:
                        tr.sleep(o.sleep_s)
                while machine.state == BattleState.SELECTING:
                    o = machine.step()
                    if o.sleep_s > 0:
                        tr.sleep(o.sleep_s)
                self.assertEqual(len(tr.clicks), 1, case_name)
                self.assertEqual(machine.state, BattleState.READY_TO_ACT, case_name)

    def test_07_confirm_400ms_stutter_not_misclassified_as_deselect(self):
        for mode in ("frozen_400ms", "live_400ms"):
            with self.subTest(mode=mode):
                clock = VirtualClock(0.0)
                transport = VirtualBattleTransport(clock)
                clicks_t: list[float] = []
                transport._on_click = lambda now, _x, _y, lst=clicks_t: lst.append(now)

                def probe(_f, _p, m=mode, lst=clicks_t):
                    t = clock.now()
                    if len(lst) == 0:
                        return FakeMetrics(skip_visible=True, stage_mad=48.0, bar_mad=0.4, bar_iou=0.997)
                    if len(lst) == 1:
                        return FakeMetrics(
                            skip_visible=True,
                            stage_mad=46.0,
                            panel_open=True,
                            target_orange_badge=True,
                            any_orange_badge=True,
                            selected_index=0,
                        )
                    dt_after_confirm = t - lst[1]
                    if dt_after_confirm <= 0.40:
                        stage_mad = 0.0 if m == "frozen_400ms" else 46.0
                        return FakeMetrics(
                            skip_visible=True,
                            stage_mad=stage_mad,
                            panel_open=False,
                            target_orange_badge=False,
                            any_orange_badge=False,
                            baseline_inner_mad=0.3,
                        )
                    return FakeMetrics(skip_visible=False, stage_mad=52.0, bar_mad=25.0, bar_iou=0.5)

                fsm = BattleStateMachine(
                    transport,
                    ScriptedPerception(
                        probe,
                        lambda _f: FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])]),
                    ),
                    lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "脚光+"},
                )
                while fsm.confirmed_plays < 1:
                    out = fsm.step()
                    self.assertNotEqual(out.action, "accidental_deselect")
                    if out.sleep_s > 0:
                        transport.sleep(out.sleep_s)
                self.assertEqual(fsm.confirmed_plays, 1)
                self.assertEqual(len(transport.clicks), 2)

        clock_d = VirtualClock(0.0)
        transport_d = VirtualBattleTransport(clock_d)
        clicks_d: list[float] = []
        transport_d._on_click = lambda now, _x, _y: clicks_d.append(now)

        def probe_deselect(_f, _p):
            if len(clicks_d) == 0:
                return FakeMetrics(skip_visible=True, stage_mad=48.0, bar_mad=0.4, bar_iou=0.997)
            if len(clicks_d) == 1:
                return FakeMetrics(
                    skip_visible=True,
                    stage_mad=46.0,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return FakeMetrics(
                skip_visible=True,
                stage_mad=46.0,
                panel_open=False,
                target_orange_badge=False,
                any_orange_badge=False,
                baseline_inner_mad=0.4,
            )

        fsm_d = BattleStateMachine(
            transport_d,
            ScriptedPerception(
                probe_deselect,
                lambda _f: FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])]),
            ),
            lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "脚光+"},
        )
        while fsm_d.state != BattleState.CONFIRMING:
            o = fsm_d.step()
            if o.sleep_s > 0:
                transport_d.sleep(o.sleep_s)
        deselect_action = None
        while fsm_d.state == BattleState.CONFIRMING:
            o = fsm_d.step()
            deselect_action = o.action
            if o.sleep_s > 0:
                transport_d.sleep(o.sleep_s)
        self.assertEqual(deselect_action, "accidental_deselect")
        self.assertEqual(fsm_d.state, BattleState.READY_TO_ACT)
        self.assertEqual(fsm_d.confirmed_plays, 0)
        self.assertGreaterEqual((clock_d.now() - clicks_d[1]) * 1000.0, 450.0)

    def test_08_trace_recorder_jsonl_and_max_files_rolling_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            disabled = BattleTraceRecorder(debug_enabled=False, base_dir=base, run_id="off_run", max_files=5)
            img = np.full((32, 24, 3), 180, dtype=np.uint8)
            self.assertIsNone(disabled.record("decision", state="READY_TO_ACT", image=img))
            self.assertFalse(disabled.trace_dir.exists())

            t_seq = iter(range(1, 50))
            rec = BattleTraceRecorder(
                debug_enabled=True,
                base_dir=base,
                run_id="run_test",
                max_files=5,
                clock=lambda: float(next(t_seq)),
            )
            for idx in range(12):
                frame = np.full((24, 16, 3), idx * 15, dtype=np.uint8)
                entry = rec.record(
                    "decision" if idx % 2 == 0 else "reject_click",
                    state=BattleState.READY_TO_ACT,
                    prev_state=BattleState.HAND_SETTLING,
                    stage_mode=StageMode.DYNAMIC_3D,
                    reason=f"step_{idx}",
                    payload={"idx": idx, "score": np.float32(0.95)},
                    image=frame,
                )
                self.assertIsNotNone(entry)

            self.assertTrue(rec.jsonl_path.is_file())
            lines = rec.jsonl_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 12)
            parsed = [json.loads(line) for line in lines]
            self.assertEqual(parsed[0]["seq"], 1)
            self.assertEqual(parsed[-1]["seq"], 12)
            self.assertEqual(parsed[-1]["stage_mode"], "dynamic_3d")

            pngs = sorted(p.name for p in rec.trace_dir.glob("*.png"))
            self.assertEqual(len(pngs), 5)
            self.assertEqual(pngs[0], "run_test_000008_reject_click.png")
            self.assertEqual(pngs[-1], "run_test_000012_reject_click.png")
            self.assertTrue((rec.trace_dir / pngs[-1]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

            import extensions.hif.battle_engine.trace as trace_mod

            with patch.object(trace_mod, "cv2", None):
                rec_nocv = BattleTraceRecorder(debug_enabled=True, base_dir=base, run_id="nocv", max_files=2)
                entry_nocv = rec_nocv.record("unknown_card", image=img)
                assert entry_nocv is not None and entry_nocv["image_file"] is not None
                raw_bytes = (rec_nocv.trace_dir / entry_nocv["image_file"]).read_bytes()
                self.assertTrue(raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_09_external_selection_minus_2_bounded_deselect_and_geometry_fallback(self):
        clock = VirtualClock(0.0)
        transport = VirtualBattleTransport(clock)
        cleared = [False]

        def on_click(_now, x, y):
            if (x, y) == (5, 5):
                cleared[0] = True

        transport._on_click = on_click

        def probe(_f, _p):
            return FakeMetrics(
                skip_visible=True,
                stage_mad=45.0,
                bar_mad=0.3,
                bar_iou=0.998,
                selected_index=-1 if cleared[0] else -2,
                panel_open=not cleared[0],
            )

        fsm = BattleStateMachine(
            transport,
            ScriptedPerception(probe, lambda _f: FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])])),
            lambda _fs: {"type": "stop"},
        )
        summary = fsm.run(max_ticks=40)
        self.assertEqual(summary.status, "decision_stop")
        self.assertTrue(cleared[0])
        self.assertEqual([(x, y) for _, x, y in transport.clicks], [(5, 5)])

        self.assertTrue(check_canonical_rest_geometry([{"box": [120, 868, 188, 250], "yolo_label": "suggestions"}]).ok)
        self.assertFalse(check_canonical_rest_geometry([{"box": [120, 870, 188, 250], "yolo_label": "cards"}]).ok)
        self.assertFalse(
            check_canonical_rest_geometry(
                [{"box": [120, 884, 188, 250], "yolo_label": "cards"}],
                extra_detections=[{"box": [250, 480, 160, 220], "label": "cards"}],
            ).ok
        )
        ctrl = AdaptiveSettleController()
        bad = [{"box": [120, 898, 188, 236], "yolo_label": "cards"}]
        self.assertFalse(ctrl.verify_rest_geometry(bad, now_s=10.0).ok)
        self.assertFalse(ctrl.verify_rest_geometry(bad, now_s=11.0).ok)
        bypass = ctrl.verify_rest_geometry(bad, now_s=11.6)
        self.assertTrue(bypass.ok)
        self.assertTrue(bypass.bypassed)

    def test_10_global_guards_stall_120s_30s_and_network_300s_cap(self):
        clock = VirtualClock(0.0)
        transport = VirtualBattleTransport(clock)
        fsm = BattleStateMachine(
            transport,
            ScriptedPerception(
                lambda _f, _p: FakeMetrics(skip_visible=False, stage_mad=45.0, card_detail_open=False),
                lambda _f: FakeFrameState(cards=[]),
            ),
            lambda _fs: {"type": "wait"},
        )
        fsm.step()
        clock.advance(120.5)
        out_soft = fsm.step()
        self.assertEqual(out_soft.action, "soft_reset")
        self.assertEqual(fsm.soft_resets, 1)
        self.assertIn((5, 5), [(x, y) for _, x, y in transport.clicks])

        clock.advance(30.1)
        with self.assertRaises(BattleFatalError):
            fsm.step()

        net_clock = VirtualClock(0.0)

        class _Job:
            succeeded = True

            def __init__(self, img=None):
                self._img = img

            def wait(self):
                return self

            def get(self):
                return self._img

        class _FakeController:
            def __init__(self):
                self.clicks = []
                self.swipes = []

            def post_screencap(self):
                img = np.zeros((1280, 720, 3), dtype=np.uint8)
                # 橙色通信错误标题带 [945:1000, 40:660]
                img[945:1000, 40:660] = (40, 150, 240)
                return _Job(img)

            def post_click(self, x, y):
                self.clicks.append((x, y))
                return _Job()

            def post_swipe(self, x1, y1, x2, y2, dur):
                self.swipes.append((x1, y1, x2, y2, dur))
                return _Job()

        class _FakeContext:
            def __init__(self, ctrl):
                self.tasker = types.SimpleNamespace(controller=ctrl, stopping=False)
                self.direct_calls = []
                self.ocr_calls = []

            def run_recognition(self, node_name, image, pipeline_override=None):
                if node_name == "ProduceHIF__ProduceNetworkRetry":
                    return types.SimpleNamespace(hit=True, box=[300, 950, 120, 50])
                self.ocr_calls.append((node_name, pipeline_override))
                return types.SimpleNamespace(hit=True, filtered_results=[])

            def run_action_direct(self, name, param):
                self.direct_calls.append((name, param))
                return types.SimpleNamespace(success=True)

        ctrl = _FakeController()
        ctx = _FakeContext(ctrl)
        maa_tr = MaaBattleTransport(
            ctx,
            clock=net_clock.now,
            sleeper=net_clock.advance,
            source_size=(1440, 2560),
            max_retry_seconds=300.0,
            retry_sleep_seconds=30.0,
        )
        self.assertIsInstance(maa_tr, BattleTransport)
        self.assertEqual(scale_point(100, 200, (1440, 2560)), (200, 400))
        self.assertTrue(maa_tr.swipe(100, 900, 100, 600, 500, end_hold=180))
        self.assertEqual(len(ctx.direct_calls), 1)
        self.assertEqual(ctx.direct_calls[0][1].end_hold, [180])
        self.assertIsNotNone(maa_tr.run_ocr_fallback(np.zeros((32, 32, 3), dtype=np.uint8), [1, 2, 10, 10]))
        self.assertTrue(network_dialog_possible(ctrl.post_screencap().get()))

        with self.assertRaises(NetworkRetryTimeoutError):
            maa_tr.screencap()
        self.assertGreaterEqual(net_clock.now(), 300.0)

    def test_11_pure_numpy_card_interior_mad_and_zero_maa_import_guard(self):
        base = np.full((1280, 720, 3), 240, dtype=np.uint8)
        cur = base.copy()
        # 变动舞台与卡缝像素，保持卡内名字条不变
        cur[200:850, :] = 10
        cur[884:1134, 300:400] = 20
        boxes = [[80, 884, 188, 250], [450, 884, 188, 250]]
        self.assertLess(compute_card_interior_mad(base, cur, boxes), 0.1)
        snap = default_probe_selection(cur, target_box=boxes[0], card_boxes=boxes, baseline_frame=base)
        self.assertFalse(snap.panel_open)
        self.assertFalse(snap.target_orange_badge)
        self.assertLess(snap.baseline_inner_mad, 0.1)
        self.assertEqual(snap.selected_index, -1)

        mod_names = (
            "extensions.hif.battle_engine.transport",
            "extensions.hif.battle_engine.trace",
            "extensions.hif.battle_engine.settle",
            "extensions.hif.battle_engine.state_machine",
        )
        blocked = {
            k: None
            for k in list(sys.modules)
            if k == "maa" or k.startswith("maa.") or k == "cv2" or k.startswith("cv2.")
        }
        saved = {k: sys.modules.pop(k) for k in mod_names if k in sys.modules}
        try:
            with patch.dict(sys.modules, blocked), patch.object(sys, "meta_path", [_BlockMaa(), _BlockCv2(), *sys.meta_path]):
                for name in mod_names:
                    imported = importlib.import_module(name)
                    self.assertIsNotNone(imported, name)
        finally:
            for k in mod_names:
                sys.modules.pop(k, None)
            sys.modules.update(saved)

    def test_12_move_cards_confirm_overlays_battle_end_and_stopping(self):
        clock = VirtualClock(0.0)
        transport = VirtualBattleTransport(clock)
        clicks = [0]
        transport._on_click = lambda _n, _x, _y: clicks.__setitem__(0, clicks[0] + 1)
        move_handled = [0]
        card_closed = [0]
        drink_closed = [0]
        phase = ["card_detail"]

        def on_move(_frame):
            move_handled[0] += 1
            phase[0] = "battle_end"
            return True

        def on_close_card(_frame):
            card_closed[0] += 1
            phase[0] = "drink_detail"

        def on_close_drink(_frame):
            drink_closed[0] += 1
            phase[0] = "hand"

        def probe(_f, _p):
            if phase[0] == "card_detail":
                return FakeMetrics(skip_visible=False, stage_mad=45.0, card_detail_open=True)
            if phase[0] == "drink_detail":
                return FakeMetrics(skip_visible=False, stage_mad=45.0, drink_detail_open=True)
            if phase[0] == "battle_end":
                return FakeMetrics(skip_visible=False, stage_mad=45.0, battle_end_visible=True)
            if clicks[0] == 0:
                return FakeMetrics(skip_visible=True, stage_mad=45.0, bar_mad=0.3, bar_iou=0.998)
            if clicks[0] == 1:
                return FakeMetrics(
                    skip_visible=True,
                    stage_mad=45.0,
                    panel_open=True,
                    target_orange_badge=True,
                    any_orange_badge=True,
                    selected_index=0,
                )
            return FakeMetrics(skip_visible=False, stage_mad=45.0, move_cards_open=True)

        fsm = BattleStateMachine(
            transport,
            ScriptedPerception(probe, lambda _f: FakeFrameState(cards=[FakeHandCard(slot=0, box=[120, 884, 188, 250])])),
            lambda fs: {"type": "play", "slot": 0, "box": fs.cards[0].box, "key": "脚光+"},
            on_move_cards=on_move,
            on_close_card_detail=on_close_card,
            on_close_drink_detail=on_close_drink,
        )
        summary = fsm.run(max_ticks=80)
        self.assertEqual(summary.status, "battle_end")
        self.assertEqual(summary.confirmed_plays, 1)
        self.assertEqual(card_closed[0], 1)
        self.assertEqual(drink_closed[0], 1)
        self.assertEqual(move_handled[0], 1)

        transport_stop = VirtualBattleTransport(VirtualClock(0.0))
        transport_stop.stopping = True
        fsm_stop = BattleStateMachine(
            transport_stop,
            ScriptedPerception(lambda _f, _p: FakeMetrics(), lambda _f: FakeFrameState(cards=[])),
            lambda _fs: {"type": "wait"},
        )
        stop_summary = fsm_stop.run(max_ticks=10)
        self.assertEqual(stop_summary.status, "stopping")
        self.assertEqual(stop_summary.ticks, 1)
        self.assertEqual(len(transport_stop.clicks), 0)


if __name__ == "__main__":
    unittest.main()
