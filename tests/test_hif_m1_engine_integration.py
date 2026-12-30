"""战斗感知引擎、自适应稳态、详情绿字定制学习、扩展 HUD 与追踪接线单元测试。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from extensions.hif import battle_vision as bv  # noqa: E402
from extensions.hif.battle_engine import (  # noqa: E402
    AdaptiveSettleController,
    BattlePerceptionEngine,
    FastFrameMetrics,
    StageMode,
    clear_task_live_gallery,
    get_task_live_gallery,
)
from extensions.hif.battle_engine import perception as perception_mod  # noqa: E402
from test_hif_battle_vision import _make_exam_ring_image  # noqa: E402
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


def _frame(fill: int = 40) -> np.ndarray:
    return np.full((1280, 720, 3), fill, dtype=np.uint8)


def _draw_detail_panel(img: np.ndarray, *, top_y: int = 380, bottom_y: int = 820) -> None:
    left = 90
    right = left + 542
    gray = (205, 205, 205)
    white = (252, 252, 252)
    img[top_y:bottom_y, left:right] = white
    img[top_y : top_y + 2, left:right] = gray
    img[top_y:bottom_y, left + 1 : left + 5] = gray
    img[top_y:bottom_y, left + 534 : left + 538] = gray
    img[top_y + 20 : top_y + 38, left + 70 : left + 220] = (30, 30, 30)


def _draw_detail_green_line(img: np.ndarray, *, y: int = 560, x0: int = 160, x1: int = 420) -> None:
    # 详情定制绿字 #009933 (BGR 51,153,0)
    img[y : y + 16 : 2, x0:x1:3] = (51, 153, 0)


def _draw_select_badge(img: np.ndarray, box: list[int]) -> None:
    cx = int(box[0] + box[2] / 2)
    x0, x1 = max(0, cx - 36), min(img.shape[1], cx + 36)
    img[1116:1148, x0:x1] = (40, 150, 245)
    if x1 - x0 >= 30:
        img[1126:1138, x0 + 12 : x1 - 12 : 3] = (248, 248, 248)


def _draw_textured_card(img: np.ndarray, box: list[int], *, seed: int = 17) -> None:
    x, y, w, h = box
    rng = np.random.default_rng(seed)
    img[y : y + h, x : x + w] = rng.integers(35, 215, size=(h, w, 3), dtype=np.uint8)
    bot = min(1280, y + h, 1134)
    img[bot - 32 : bot, x : x + w] = (245, 245, 245)
    img[bot - 22 : bot - 10, x + 16 : x + min(w - 16, 120) : 3] = (28, 28, 28)


def _make_action(profession: str = "集中"):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._load_config(profession)
    action._reset_hif_recognition()
    action._last_turn_count = 5
    action._extra_turn_read_confirmed = True
    action._pending_extra_turns = 0
    action._extra_rollover_reserve = None
    action._hif_debug_enabled = False
    return action


def _clear_strategy_hud_rules(action) -> None:
    action.conditional_priority_rules = {}
    action.use_conditions = {}
    action.card_hud_rules = {}
    action._sequence_conditions = {}
    action._sequences = {}
    action._sequence_pull_sources = {}
    action._sequence_ids = {}
    action._drink_hud_rules = []
    action._hud_required_metrics = None


class Gate3DetailCustomLazyLearningTest(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_custom_registry()
        clear_task_live_gallery()

    def tearDown(self):
        COMMON.clear_task_custom_registry()
        clear_task_live_gallery()

    def test_green_text_matches_custom_94_via_in_process_rec_and_writes_registry(self):
        action = _make_action()
        img = _frame(50)
        _draw_detail_panel(img)
        _draw_detail_green_line(img, y=560)

        rec_calls = []

        class _FakeEngine:
            def has_rec_model(self):
                return True

            def recognize_text_crops(self, crops, *, trim_vertical=False):
                rec_calls.append(len(crops))
                return [("ターン追加+1", 0.94, 0.96) for _ in crops]

        action._battle_perception_engine = _FakeEngine()
        maafw_calls = []
        ctx = NS(run_recognition=lambda *a, **k: maafw_calls.append(a) or NS(hit=False, filtered_results=[]))

        with COMMON.task_strategy_scope(9001):
            matched = action._extract_detail_custom_options(ctx, img, 219, custom_count=1)
            reg = COMMON.get_task_custom_registry()

        self.assertEqual(matched, {94: 1})
        self.assertEqual(rec_calls, [1])
        self.assertEqual(maafw_calls, [])
        self.assertIn(219, reg)
        self.assertEqual(reg[219]["variants"][0]["options"], {94: 1})
        self.assertEqual(reg[219]["variants"][0]["source"], "detail")
        self.assertEqual(reg[219]["variants"][0]["count"], 1)

    def test_green_text_falls_back_to_context_ocr_and_handles_level_and_held_vs_hand(self):
        action = _make_action()
        action._battle_perception_engine = None
        img = _frame(50)
        _draw_detail_panel(img)
        _draw_detail_green_line(img, y=560)

        ctx_lvl2 = NS(
            run_recognition=lambda node, _img, pipeline_override=None: NS(
                hit=True,
                filtered_results=[NS(text="パラメータ+24", score=0.95, box=[160, 560, 180, 24])],
            )
        )
        with COMMON.task_strategy_scope(9002):
            matched_79 = action._extract_detail_custom_options(ctx_lvl2, img, 79, custom_count=2)
            self.assertEqual(matched_79, {47: 2})

            ctx_held = NS(
                run_recognition=lambda *_a, **_k: NS(
                    hit=True,
                    filtered_results=[NS(text="保留にあるスキルカード成長+5", score=0.95, box=[160, 560, 240, 24])],
                )
            )
            matched_425 = action._extract_detail_custom_options(ctx_held, img, 425, custom_count=1)
            self.assertEqual(matched_425, {44: 1})

            reg = COMMON.get_task_custom_registry()
            self.assertEqual(reg[79]["variants"][0]["options"], {47: 2})
            self.assertEqual(reg[425]["variants"][0]["options"], {44: 1})

    def test_no_green_text_has_zero_ocr_and_zero_registry_side_effects(self):
        action = _make_action()
        action._battle_perception_engine = None
        img = _frame(50)
        _draw_detail_panel(img)
        img[560:578, 160:420:2] = (45, 45, 45)

        ocr_calls = []
        ctx = NS(run_recognition=lambda *a, **k: ocr_calls.append(a) or NS(hit=True, filtered_results=[]))

        with COMMON.task_strategy_scope(9003):
            matched = action._extract_detail_custom_options(ctx, img, 219)
            reg = COMMON.get_task_custom_registry()

        self.assertEqual(matched, {})
        self.assertEqual(ocr_calls, [])
        self.assertEqual(reg, {})
        self.assertEqual(action._extract_detail_custom_options(ctx, None, 219), {})
        self.assertEqual(action._extract_detail_custom_options(ctx, np.zeros((100, 100, 3), dtype=np.uint8), 219), {})

    def test_select_card_triggers_gate3_with_zero_extra_clicks_and_skips_once_learned(self):
        clock = _FakeClock()
        action = _make_action()
        action._hif_recovery = NS(now=clock.now)
        action._battle_perception_engine = None

        box0 = [100, 885, 188, 248]
        box0_raised = [100, 856, 188, 248]
        action._hif_bind_hand([(box0, 0.95)])
        action._hif_detail_keys[0] = "絶対に負けない+"
        action._hif_detail_custom[0] = (True, 1)

        pre_img = _frame(60)
        sel_img = _frame(60)
        _draw_detail_panel(sel_img)
        _draw_detail_green_line(sel_img, y=560)
        _draw_select_badge(sel_img, box0_raised)

        clicks = []
        detail_ocr_calls = []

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
                detail_ocr_calls.append(pipeline_override)
                return NS(hit=True, filtered_results=[NS(text="ターン追加+1", score=0.96, box=[160, 560, 180, 24])])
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

        with COMMON.task_strategy_scope(9004), \
                patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: screencap()), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            res1 = action._hif_select_card(ctx, pre_img, 0)
            self.assertIs(res1, sel_img)
            self.assertEqual(len(clicks), 1)
            self.assertEqual(len(detail_ocr_calls), 1)
            reg = COMMON.get_task_custom_registry()
            self.assertEqual(reg[219]["variants"][0]["options"], {94: 1})

            res2 = action._hif_select_card(ctx, sel_img, 0)
            self.assertIs(res2, sel_img)
            self.assertEqual(len(detail_ocr_calls), 1)


class ExtendedHudMetricsAndExtraTurnSyncTest(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_custom_registry()

    def tearDown(self):
        COMMON.clear_task_custom_registry()

    def test_four_extended_hud_metrics_lazy_sampling_and_zero_overhead_when_unused(self):
        action = _make_action()
        _clear_strategy_hud_rules(action)

        ring_img = _make_exam_ring_image(12, 4, [2, 1, 3, 2], panel_attr="Da")
        calls = []

        def fake_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            calls.append((node, spec.get("recognition"), spec.get("template")))
            if spec.get("recognition") == "TemplateMatch":
                tpl = spec.get("template")
                if tpl == "hif/hud_buffs/additional_card_uses.png":
                    return NS(hit=True, all_results=[NS(box=[14, 740, 56, 56], score=0.97)])
                if tpl == "hif/hud_buffs/double_card_effect_inactive.png":
                    return NS(hit=True, all_results=[NS(box=[14, 233, 56, 56], score=0.96)])
                return NS(hit=False, all_results=[], filtered_results=[])
            roi = tuple(spec.get("roi", ()))
            if roi[1] >= 700:
                return NS(hit=True, filtered_results=[NS(text="2", score=0.97, box=[0, 0, 20, 20])])
            return NS(hit=True, filtered_results=[NS(text="1回", score=0.96, box=[0, 0, 40, 20])])

        ctx = NS(run_recognition=fake_reco)
        action._last_turn_count = 4
        action._pending_extra_turns = 0
        action._extra_turn_read_confirmed = True

        with patch.object(bv, "exam_turn_ring", side_effect=AssertionError("未引用时严禁调用 exam_turn_ring")):
            snap_idle = action._sample_hud_snapshot(ctx, ring_img)
        self.assertEqual(calls, [])
        self.assertIsNone(snap_idle.additional_card_uses)
        self.assertIsNone(getattr(snap_idle, "remaining_card_uses", None))
        self.assertIsNone(snap_idle.double_card_effect)
        self.assertIsNone(snap_idle.is_final_attr_turn)
        self.assertIsNone(snap_idle.turns_until_last_main_attr)

        action.card_hud_rules = {
            "脚光+": [
                {
                    "conditions": [
                        {"metric": "additional_card_uses", "op": ">=", "value": 1},
                        {"metric": "double_card_effect", "op": ">=", "value": 1},
                        {"metric": "is_final_attr_turn", "op": "==", "value": True},
                        {"metric": "turns_until_last_main_attr", "op": "<=", "value": 3},
                    ]
                }
            ]
        }
        self.assertEqual(
            action._required_hud_metrics(),
            {"additional_card_uses", "double_card_effect", "is_final_attr_turn", "turns_until_last_main_attr"},
        )
        snap = action._sample_hud_snapshot(ctx, ring_img)
        self.assertEqual(snap.additional_card_uses, 2)
        self.assertEqual(snap.double_card_effect, 1)
        self.assertIs(snap.is_final_attr_turn, True)
        self.assertEqual(snap.turns_until_last_main_attr, 3)

        ring_other = _make_exam_ring_image(12, 3, [1, 3, 2], panel_attr="Vo")
        action._last_turn_count = 3
        snap_other = action._sample_hud_snapshot(
            ctx, ring_other, required_metrics={"is_final_attr_turn", "turns_until_last_main_attr"},
        )
        self.assertIs(snap_other.is_final_attr_turn, False)
        self.assertEqual(snap_other.turns_until_last_main_attr, 2)

        ring_last = _make_exam_ring_image(12, 1, [2], panel_attr="Da")
        action.hif_battle_number = 2
        action._last_turn_count = 1
        action._pending_extra_turns = 1
        snap_last = action._sample_hud_snapshot(
            ctx, ring_last, required_metrics={"is_final_attr_turn", "turns_until_last_main_attr"},
        )
        self.assertIs(snap_last.is_final_attr_turn, True)
        self.assertEqual(snap_last.turns_until_last_main_attr, 1)

    def test_remaining_card_uses_sampling_detector_fallback_and_fast_hud_reader(self):
        from extensions.hif import hud_vision as hv

        action = _make_action()
        _clear_strategy_hud_rules(action)
        action.card_hud_rules = {
            "脚光+": [{"conditions": [{"metric": "remaining_card_uses", "op": ">=", "value": 2}]}],
        }
        action._hud_required_metrics = None
        self.assertEqual(action._required_hud_metrics(), {"remaining_card_uses"})

        frame = _frame(45)
        maafw_calls = []

        def fake_reco(node, _img, pipeline_override=None):
            spec = (pipeline_override or {}).get(node, {})
            maafw_calls.append(spec.get("recognition"))
            if spec.get("recognition") == "TemplateMatch" and spec.get("template") == "hif/hud_buffs/additional_card_uses.png":
                return NS(hit=True, all_results=[NS(box=[14, 740, 56, 56], score=0.97)])
            return NS(hit=True, filtered_results=[NS(text="1", score=0.97, box=[0, 0, 20, 20])])

        ctx = NS(run_recognition=fake_reco)

        # 优先调用 hud_vision.detect_remaining_card_uses，命中时零 MaaFW 模板开销
        detector_calls = []

        def fake_detector(img, *, ocr_reader=None, extra_uses_hint=None):
            detector_calls.append((img is frame, callable(ocr_reader), extra_uses_hint))
            return 2

        with patch.object(hv, "detect_remaining_card_uses", fake_detector, create=True):
            snap = action._sample_hud_snapshot(ctx, frame)
        self.assertEqual(snap.remaining_card_uses, 2)
        self.assertEqual(action._remaining_card_uses, 2)
        self.assertEqual(detector_calls, [(True, True, None)])
        self.assertEqual(maafw_calls, [])

        # detect_remaining_card_uses 缺失时优雅回退 1 + additional_card_uses
        with patch.object(hv, "detect_remaining_card_uses", None, create=True):
            snap_fb = action._sample_hud_snapshot(ctx, frame)
        self.assertEqual(snap_fb.additional_card_uses, 1)
        self.assertEqual(snap_fb.remaining_card_uses, 2)

        # 实帧上 detect_remaining_card_uses 主动返回 None（如卡详情预览/白闪）须严格 Fail-Safe，不得回退无护栏模板
        maafw_calls.clear()
        with patch.object(hv, "detect_remaining_card_uses", lambda *_a, **_k: None, create=True):
            snap_none = action._sample_hud_snapshot(ctx, frame)
        self.assertIsNone(snap_none.remaining_card_uses)
        self.assertEqual(maafw_calls, [])

        # 直接复用 FastHudReader 已采 remaining_card_uses，不重复调用检测器或 MaaFW
        maafw_calls.clear()
        with patch.object(hv, "detect_remaining_card_uses", side_effect=AssertionError("不应重复检测"), create=True):
            snap_fast = action._sample_hud_snapshot(ctx, frame, fast_hud_state=NS(remaining_card_uses=3))
        self.assertEqual(snap_fast.remaining_card_uses, 3)
        self.assertEqual(maafw_calls, [])

        # 未引用时也可零开销透传 FastHudReader 已采值（支持帧绑定缓存）
        action.card_hud_rules = {}
        action._hud_required_metrics = None
        snap_idle_fast = action._sample_hud_snapshot(ctx, frame, fast_hud_state=NS(remaining_card_uses=2))
        self.assertEqual(snap_idle_fast.remaining_card_uses, 2)
        action._last_fast_hud_state = (id(frame), NS(remaining_card_uses=4))
        self.assertEqual(action._sample_hud_snapshot(ctx, frame).remaining_card_uses, 4)
        self.assertIsNone(action._sample_hud_snapshot(ctx, _frame(46)).remaining_card_uses)
        action._last_fast_hud_state = None
        self.assertEqual(maafw_calls, [])

    def test_zettai_makenai_custom_94_syncs_extra_turn_channel(self):
        action = _make_action()
        action._last_turn_count = 5
        action._pending_drink_turn_delta = 0

        box = [100, 884, 188, 250]
        decision = {"type": "play", "key": "絶対に負けない+", "box": box}

        with COMMON.task_strategy_scope(9010):
            COMMON.record_task_card_custom(219, custom_count=1, option_counts={94: 1}, source="detail")
            identified_94 = [{"key": "絶対に負けない+", "box": box, "upgraded": True, "customized": True, "custom_count": 1}]
            action._on_card_played_confirmed(decision, identified_94)
            self.assertEqual(action._pending_drink_turn_delta, 1)

            ctx_turn6 = NS(
                run_recognition=lambda *_a, **_k: NS(
                    hit=True,
                    filtered_results=[NS(text="6", box=[34, 68, 56, 44], score=0.98)],
                )
            )
            with patch.object(bv, "extra_turn_badge_state", return_value="absent"):
                turn_after = action._read_turn_count(ctx_turn6, _frame(40))
            self.assertEqual(turn_after, 6)
            self.assertEqual(action._pending_drink_turn_delta, 0)

            identified_plain = [{"key": "絶対に負けない+", "box": box, "upgraded": True, "customized": False, "custom_count": None}]
            action._on_card_played_confirmed(decision, identified_plain)
            self.assertEqual(action._pending_drink_turn_delta, 0)

            identified_38 = [{
                "key": "絶対に負けない+",
                "box": box,
                "upgraded": True,
                "customized": True,
                "custom_count": 1,
                "custom_option_ids": [38],
            }]
            action._on_card_played_confirmed(decision, identified_38)
            self.assertEqual(action._pending_drink_turn_delta, 0)


class LiveGalleryAndPerceptionEngineIntegrationTest(unittest.TestCase):
    def setUp(self):
        clear_task_live_gallery()

    def tearDown(self):
        clear_task_live_gallery()

    def test_perception_module_has_no_legacy_fallback_duplicates(self):
        self.assertFalse(hasattr(perception_mod, "_fallback_detect_custom_badge"))
        self.assertFalse(hasattr(perception_mod, "_fallback_detect_orange_plus_badge"))

    def test_live_gallery_hit_skips_maafw_ocr_and_unknown_card_falls_back_safely(self):
        action = _make_action()
        action._hif_name_index = {
            "存在感": ["存在感+"],
            "最高傑作": ["最高傑作"],
        }
        box = [80, 884, 188, 250]
        frame = _frame(35)
        _draw_textured_card(frame, box, seed=101)

        rec_calls = []

        class _MockRec:
            def decode(self, _crop, **_k):
                rec_calls.append(1)
                return ("存在感+", 0.96, 0.98)

        gal = get_task_live_gallery(task_id=9020, base_dir=COMMON.BASE_DIR, load_static=False)
        gal.id_to_name = {117: "存在感+", 759: "最高傑作"}
        gal.name_to_id = {v: k for k, v in gal.id_to_name.items()}
        engine = BattlePerceptionEngine(base_dir=ROOT, rec_decoder=_MockRec(), gallery=gal)
        action._battle_perception_engine = engine

        maafw_calls = []
        ctx = NS(run_recognition=lambda *a, **k: maafw_calls.append(a) or NS(hit=False, filtered_results=[]))

        with COMMON.task_strategy_scope(9020):
            k1 = action._identify_by_name(ctx, frame, box)
            self.assertEqual(k1, "存在感+")
            self.assertEqual(action._hif_last_identity_source, "rec_onnx")
            self.assertEqual(len(rec_calls), 1)
            self.assertEqual(maafw_calls, [])
            self.assertNotIn(117, gal.live_card_ids)

            k2 = action._identify_by_name(ctx, frame, box)
            self.assertEqual(k2, "存在感+")
            self.assertEqual(len(rec_calls), 2)
            self.assertIn(117, gal.live_card_ids)

            action._hif_last_title_cache.clear()
            k3, _ = action._identify_card_cached(ctx, frame, 0, box)
            self.assertEqual(k3, "存在感+")
            self.assertEqual(action._hif_last_identity_source, "live_gallery")
            self.assertEqual(len(rec_calls), 2)
            self.assertEqual(maafw_calls, [])

            unknown_frame = _frame(35)
            _draw_textured_card(unknown_frame, box, seed=202)
            engine.rec = NS(decode=lambda *_a, **_k: ("", 0.0, 0.0))
            ctx_fallback = NS(
                run_recognition=lambda *a, **k: maafw_calls.append(a) or NS(
                    hit=True,
                    filtered_results=[NS(text="最高傑作", box=[100, 1106, 90, 24], score=0.97)],
                )
            )
            k_fb = action._identify_by_name(ctx_fallback, unknown_frame, box)
            self.assertEqual(k_fb, "最高傑作")
            self.assertEqual(action._hif_last_identity_source, "maafw_ocr")
            self.assertEqual(len(maafw_calls), 1)
            self.assertNotIn(759, gal.live_card_ids)

            k_none = action._identify_by_name(ctx_fallback, None, box)
            self.assertEqual(k_none, "最高傑作")


class AdaptiveSettleAndTraceIntegrationTest(unittest.TestCase):
    def test_wait_until_playable_adaptive_settle_geometry_gate_and_low_fps_resilience(self):
        clock = _FakeClock(100.0)
        action = _make_action()
        action._hif_recovery = NS(now=clock.now)
        action._is_battle_end = lambda *_a, **_k: False
        action._handle_move_cards = lambda *_a, **_k: False

        frame = _frame(45)
        # 第 2 帧注入冻结重复帧，首次落定注入中屏飞牌测几何拒入后再落地
        probe_seq = [
            FastFrameMetrics(skip_visible=True, stage_mad=16.0, bar_mad=0.2, bar_iou=0.996, bar_mask_px=12000),
            FastFrameMetrics(skip_visible=True, stage_mad=0.0, bar_mad=0.0, bar_iou=1.0, bar_mask_px=12000),
            FastFrameMetrics(skip_visible=True, stage_mad=14.0, bar_mad=0.3, bar_iou=0.995, bar_mask_px=12000),
        ]
        probe_idx = {"n": 0}
        yolo_calls = {"n": 0}

        class _MockYolo:
            def detect(self, _img):
                yolo_calls["n"] += 1
                if yolo_calls["n"] == 1:
                    return [{"label": "cards", "box": [260, 460, 180, 240], "score": 0.92}]
                return [{"label": "cards", "box": [260, 884, 188, 250], "score": 0.95}]

        class _MockEngine:
            yolo = _MockYolo()

            def has_fast_probe_templates(self):
                return True

            def has_yolo_model(self):
                return True

            def fast_probe(self, _img, _prev=None):
                i = probe_idx["n"]
                probe_idx["n"] += 1
                if i < len(probe_seq):
                    return probe_seq[i]
                return FastFrameMetrics(skip_visible=True, stage_mad=15.0, bar_mad=0.2, bar_iou=0.997, bar_mask_px=12000)

        action._battle_perception_engine = _MockEngine()
        action._battle_settle_controller = AdaptiveSettleController()
        maafw_skip_calls = []

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame))),
            ),
            run_recognition=lambda node, *_a, **_k: maafw_skip_calls.append(node) or NS(hit=False),
        )

        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            ok = action._wait_until_playable(ctx, confirmation_count=3)

        self.assertTrue(ok)
        self.assertEqual(maafw_skip_calls, [])
        self.assertEqual(action._battle_settle_controller.stage_mode, StageMode.DYNAMIC_3D)
        self.assertEqual(yolo_calls["n"], 2)
        self.assertGreater(action._battle_settle_controller.recent_freeze_ms, 0.0)

    def test_wait_until_playable_static_2d_stage_zero_one_second_penalty(self):
        clock = _FakeClock(500.0)
        action = _make_action()
        action._hif_recovery = NS(now=clock.now)
        action._is_battle_end = lambda *_a, **_k: False
        action._handle_move_cards = lambda *_a, **_k: False

        frame = _frame(45)
        ctrl = AdaptiveSettleController()
        ctrl.observe(
            FastFrameMetrics(skip_visible=True, stage_mad=0.0, bar_mad=0.0, bar_iou=1.0, bar_mask_px=12000),
            now_s=498.0,
            screencap_ms=10.0,
            flow_progressed=True,
        )
        ctrl.observe(
            FastFrameMetrics(skip_visible=True, stage_mad=0.0, bar_mad=0.0, bar_iou=1.0, bar_mask_px=12000),
            now_s=499.6,
            screencap_ms=10.0,
        )
        self.assertEqual(ctrl.stage_mode, StageMode.STATIC_2D)

        class _StaticEngine:
            def has_fast_probe_templates(self):
                return True

            def has_yolo_model(self):
                return False

            def fast_probe(self, _img, _prev=None):
                return FastFrameMetrics(skip_visible=True, stage_mad=0.0, bar_mad=0.0, bar_iou=1.0, bar_mask_px=12000)

        action._battle_perception_engine = _StaticEngine()
        action._battle_settle_controller = ctrl
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame))),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False),
        )
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s) or True), create=True):
            ok = action._wait_until_playable(ctx, confirmation_count=3)

        self.assertTrue(ok)
        self.assertLess(clock.now() - 500.0, 0.50)

    def test_wait_until_playable_falls_back_to_m0_on_image_none_and_engine_none(self):
        for case_name, img_val, engine_val in (("image_none", None, "default"), ("engine_none", _frame(50), None)):
            with self.subTest(case=case_name):
                clock = _FakeClock(200.0)
                action = _make_action()
                action._hif_recovery = NS(now=clock.now)
                action._is_battle_end = lambda *_a, **_k: False
                action._handle_move_cards = lambda *_a, **_k: False
                if engine_val is None:
                    action._battle_perception_engine = None

                waits = []
                skip_calls = []
                ctx = NS(
                    tasker=NS(
                        stopping=False,
                        controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: img_val))),
                    ),
                    run_recognition=lambda node, *_a, **_k: skip_calls.append(node) or NS(hit=True),
                )
                with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: img_val), \
                        patch.object(
                            COMMON,
                            "wait_running",
                            lambda _c, s, **_k: (waits.append(float(s)) or clock.advance(s) or True),
                            create=True,
                        ):
                    ok = action._wait_until_playable(ctx, confirmation_count=3)

                self.assertTrue(ok)
                self.assertEqual(len(skip_calls), 3)
                self.assertEqual(waits, [action.SKIP_OK_SLEEP, action.SKIP_OK_SLEEP])

    def test_battle_trace_recorder_respects_debug_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(COMMON, "BASE_DIR", tmp):
                action = _make_action()
                trace_dir = Path(tmp) / "debug" / "custom" / "hif_battle_trace"

                action._hif_debug_enabled = False
                self.assertIsNone(action._trace_battle_event("decision", payload={"type": "play"}))
                self.assertFalse(trace_dir.exists())

                action._hif_debug_enabled = True
                action._battle_trace_recorder = None
                box = [100, 884, 188, 250]
                hand = [{"key": "脚光+", "box": box, "conf": 0.95, "upgraded": True, "customized": False, "custom_count": None}]
                self.assertEqual(action._confirm_card_hand(hand), "wait")
                self.assertEqual(action._confirm_card_hand(hand), "stable")

                ev_dec = action._trace_battle_event("decision", state="DECIDING", reason="play", payload={"key": "脚光+"})
                ev_rej = action._trace_battle_event(
                    "play_rejected",
                    state="CONFIRMING",
                    reason="verify_play_target_failed",
                    payload={"slot": 0},
                    image=_frame(70),
                )
                clock = _FakeClock(1000.0)
                action._battle_progress_at = 1000.0
                action._battle_recovery_deadline = None
                action._battle_progress_signature = (5, 0, 0, 0, 0)
                action._reset_battle_stall_state = lambda *_a, **_k: None
                action._close_stray_card_detail = lambda *_a, **_k: False
                clock.advance(121.0)
                with patch.object(PRODUCE._hif_recovery, "now", clock.now):
                    action._check_battle_progress(
                        NS(tasker=NS(stopping=False)),
                        _frame(70),
                        network_checked=True,
                    )

                self.assertIsNotNone(ev_dec)
                self.assertIsNotNone(ev_rej)
                self.assertIsNotNone(ev_rej["image_file"])

                recorder = action._get_battle_trace_recorder()
                self.assertEqual(recorder.max_files, 200)
                self.assertTrue(recorder.jsonl_path.is_file())
                lines = [json.loads(line) for line in recorder.jsonl_path.read_text(encoding="utf-8").splitlines() if line]
                events = [entry["event"] for entry in lines]
                self.assertEqual(events, ["hand_stable", "decision", "play_rejected", "battle_stall_recovery"])
                self.assertTrue((trace_dir / ev_rej["image_file"]).is_file())


class CrossModuleSynergyTest(unittest.TestCase):
    def test_gate3_registry_to_variant_rule_and_mro_hud(self):
        action = _make_action()
        action.profession = "集中"
        action._card_id_to_key = {762: "脚光+", 780: "羽ばたけ！+"}
        action._last_turn_count = 6
        action._extra_turn_read_confirmed = True
        action._pending_extra_turns = 0
        action._drink_hud_rules = [
            {"id": "d1", "conditions": [{"metric": "is_final_attr_turn", "op": "==", "value": True}]},
        ]
        action.card_hud_rules = {
            "脚光+": [{"conditions": [{"metric": "turns_until_last_main_attr", "op": "<=", "value": 2}]}],
        }
        req = action._required_hud_metrics()
        self.assertIn("is_final_attr_turn", req)
        self.assertIn("turns_until_last_main_attr", req)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(COMMON, "BASE_DIR", tmp), COMMON.task_strategy_scope(404):
                COMMON.clear_task_custom_registry(task_id=404, base_dir=tmp)
                try:
                    COMMON.record_task_card_custom(
                        762, custom_count=1, option_counts={23: 1}, source="detail", task_id=404, base_dir=tmp,
                    )
                    card = {"key": "脚光+", "card_id": 762, "box": [100, 884, 188, 250], "customized": True, "custom_count": 1}
                    rule_hit = {"custom_filter": "customized", "min_custom_count": 1, "custom_option_ids": [23]}
                    rule_miss = {"custom_filter": "customized", "custom_option_ids": [24]}
                    self.assertTrue(action._card_rule_matches_variant(rule_hit, card))
                    self.assertFalse(action._card_rule_matches_variant(rule_miss, card))
                finally:
                    COMMON.clear_task_custom_registry(task_id=404, base_dir=tmp)
        action._hud_snapshot = None
        action._is_final_attr_turn = True
        action._turns_until_last_main_attr = 0
        action._remaining_card_uses = 2
        self.assertTrue(action._evaluate_hud_condition({"metric": "is_final_attr_turn", "op": "==", "value": True}))
        self.assertTrue(action._evaluate_hud_condition({"metric": "turns_until_last_main_attr", "op": "==", "value": 0}))
        self.assertTrue(action._evaluate_hud_condition({"metric": "remaining_card_uses", "op": ">=", "value": 2}))

    def test_hand_aware_drink_receives_identified_without_sequence_conditions_and_rescued_card(self):
        action = _make_action()
        action.profession = "集中"
        action._sequence_conditions = {}
        action._card_id_to_key = {762: "脚光+", 117: "存在感+"}
        action._last_turn_count = 6
        action._drink_hud_rules = [{
            "id": "r_hand",
            "name": "初星ホエイプロテイン",
            "trigger": "hud_condition",
            "conditions": [{"metric": "remaining_card_uses", "op": ">=", "value": 2}],
            "hand_contains_card_ids": [762],
            "min_playable_cards": 2,
        }]
        bright = _frame(220)
        fake_res = NS(label="useless", box=[100, 884, 188, 250], score=0.95)
        with patch.object(action, "_hif_partition_useless", return_value=([], [([100, 884, 188, 250], 0.95)], {id(fake_res)})):
            kept = action._hif_card_boxes([fake_res], image=bright)
        self.assertEqual(len(kept), 1)
        self.assertEqual(action._hif_box_yolo_label(kept[0][0]), "cards")
        from extensions.hif import hud_vision as hv
        consumed = []
        action._consume_battle_drinks = lambda _c, names, *_a, **_k: (consumed.extend(names) or True)
        identified = [
            {"key": "脚光+", "box": [100, 884, 188, 250], "yolo_label": "cards"},
            {"key": "存在感+", "box": [300, 884, 188, 250], "yolo_label": "cards"},
        ]
        action._last_identified_hand = list(identified)
        action._last_identified_hand_turn = (action._current_turn_epoch(), action._last_turn_count)
        snap = hv.BattleHudSnapshot(remaining_turns=6, additional_card_uses=1)
        self.assertTrue(action._process_hud_drink_rules(NS(tasker=NS(stopping=False)), snap))
        self.assertEqual(consumed, ["初星ホエイプロテイン"])


class HandCountStabilityAndResetTest(unittest.TestCase):
    def test_hand_card_count_recording_stability_reset_and_zero_ocr_hud_fill(self):
        action = _make_action()
        frame = _frame(50)
        p1 = NS(label="cards", box=[20, 884, 188, 250], score=0.95)
        p2 = NS(label="cards", box=[183, 884, 188, 250], score=0.94)
        u1 = NS(label="useless", box=[348, 884, 188, 250], score=0.92)
        u1_dup = NS(label="useless", box=[352, 884, 184, 248], score=0.78)
        edge_narrow = NS(label="cards", box=[660, 884, 52, 248], score=0.74)
        flight = NS(label="cards", box=[260, 480, 188, 250], score=0.91)
        results = [p1, p2, u1, u1_dup, edge_narrow, flight]

        infer_calls = []

        def fake_infer(playable_boxes, useless_boxes=(), **kwargs):
            infer_calls.append((list(playable_boxes), list(useless_boxes), dict(kwargs)))
            if kwargs.get("has_flight_boxes") or kwargs.get("has_relaxed_edge"):
                return None
            return len(playable_boxes) + len(useless_boxes)

        with patch.object(bv, "infer_hand_card_count", fake_infer, create=True):
            kept = action._hif_card_boxes(results, image=frame)
            self.assertEqual(len(kept), 2)
            self.assertEqual(action._last_useless_boxes, ((348, 884, 188, 250),))
            self.assertIsNone(action._last_hand_card_count)
            self.assertTrue(infer_calls[-1][2]["has_flight_boxes"])
            self.assertTrue(infer_calls[-1][2]["has_relaxed_edge"])
            self.assertTrue(infer_calls[-1][2]["rest_geometry_ok"])

            clean_results = [p1, p2, u1, u1_dup]
            kept_clean = action._hif_card_boxes(clean_results, image=frame)
            self.assertEqual(len(kept_clean), 2)
            self.assertEqual(action._last_hand_card_count, 3)
            self.assertFalse(infer_calls[-1][2]["has_flight_boxes"])
            self.assertFalse(infer_calls[-1][2]["has_relaxed_edge"])

        # hand_card_count 纳入 2 帧稳态签名：4 -> 5 过渡帧必须 wait，连两帧 5 才 stable
        hand = [
            {"key": "脚光+", "box": [20, 884, 188, 250], "conf": 0.95, "upgraded": True, "customized": False, "custom_count": None},
            {"key": "存在感+", "box": [183, 884, 188, 250], "conf": 0.94, "upgraded": True, "customized": False, "custom_count": None},
        ]
        action._reset_card_hand_stability()
        action._last_hand_card_count = 4
        self.assertEqual(action._confirm_card_hand(hand), "wait")
        action._last_hand_card_count = 5
        self.assertEqual(action._confirm_card_hand(hand), "wait")
        self.assertEqual(action._confirm_card_hand(hand), "stable")

        # HUD 零 OCR 填充：优先 fast_hud_state.hand_card_count，否则回落 _last_hand_card_count
        ocr_calls = []
        ctx = NS(run_recognition=lambda *a, **k: ocr_calls.append(a) or NS(hit=False, filtered_results=[]))
        _clear_strategy_hud_rules(action)

        snap_last = action._sample_hud_snapshot(ctx, frame)
        self.assertEqual(getattr(snap_last, "hand_card_count", None), 5)
        self.assertEqual(ocr_calls, [])

        snap_fast = action._sample_hud_snapshot(ctx, frame, fast_hud_state=NS(hand_card_count=4))
        self.assertEqual(getattr(snap_fast, "hand_card_count", None), 4)
        self.assertEqual(ocr_calls, [])

        snap_zero = action._sample_hud_snapshot(
            ctx,
            frame,
            required_metrics={"hand_card_count"},
            fast_hud_state=NS(hand_card_count=0),
        )
        self.assertEqual(getattr(snap_zero, "hand_card_count", None), 0)
        self.assertEqual(ocr_calls, [])

        # _reset_hif_recognition 清空旧手牌缓存与手牌总张数
        action._last_identified_hand = list(hand)
        action._last_identified_hand_turn = (0, 5)
        action._last_full_hand_keys = {"脚光+", "存在感+"}
        action._last_full_hand_has_unknown = True
        action._reset_hif_recognition()
        self.assertIsNone(action._last_identified_hand)
        self.assertIsNone(action._last_identified_hand_turn)
        self.assertIsNone(action._last_hand_card_count)
        self.assertEqual(action._last_useless_boxes, ())
        self.assertIsNone(action._last_full_hand_keys)
        self.assertFalse(action._last_full_hand_has_unknown)


class FullHandGreyCardAndDrinkExcludesTest(unittest.TestCase):
    def test_identify_full_hand_keys_lazy_zero_click_and_fail_safe(self):
        action = _make_action()
        _clear_strategy_hud_rules(action)
        action._hif_name_index = {"国民的アイドル": ["国民的アイドル+"], "脚光": ["脚光+"], "眠気": ["眠気"]}
        action._card_id_to_key = {163: "国民的アイドル+", 762: "脚光+"}
        frame = _frame(45)
        ubox = (348, 884, 188, 250)
        action._last_useless_boxes = (ubox,)

        art_calls = []
        rec_calls = []
        click_calls = []

        class _FakeEngine:
            def match_card_art(self, *_a, **_k):
                art_calls.append(1)
                return {"card_id": None, "key": None, "flashing": False}

            def has_rec_model(self):
                return True

            def recognize_title_crop(self, _crop):
                rec_calls.append(1)
                return ("国民的アイドル+", 0.92, 0.95)

        action._battle_perception_engine = _FakeEngine()
        ctx = NS(
            run_recognition=lambda *a, **k: self.fail("灰卡补识严禁调用 MaaFW 识别或详情"),
            tasker=NS(controller=NS(post_click=lambda *a: click_calls.append(a))),
        )
        identified = [{"key": "脚光+", "box": [20, 884, 188, 250]}]

        # 策略未配置 hand_excludes/pull_source：零调用图库/rec.onnx，且保守返 has_unknown=True
        keys_lazy, unk_lazy = action._identify_full_hand_keys(ctx, frame, identified)
        self.assertEqual(keys_lazy, {"脚光+"})
        self.assertTrue(unk_lazy)
        self.assertEqual(art_calls, [])
        self.assertEqual(rec_calls, [])

        # 配置 pull_source 后触发零点击 rec.onnx 识别灰卡，且不点击详情
        action._sequences = {
            "国民的アイドル+": {
                "targets": ["脚光+"],
                "pull_source": {"drink_ids": [22], "drink_names": ["初星黒酢"], "conditions": []},
            }
        }
        keys_rec, unk_rec = action._identify_full_hand_keys(ctx, frame, identified)
        self.assertEqual(keys_rec, {"脚光+", "国民的アイドル+"})
        self.assertFalse(unk_rec)
        self.assertEqual(len(art_calls), 1)
        self.assertEqual(len(rec_calls), 1)
        self.assertEqual(click_calls, [])

        # 灰卡无法识出 -> Fail-Safe has_unknown=True
        action._hif_full_hand_cache_key = None
        action._battle_perception_engine = NS(
            match_card_art=lambda *_a, **_k: {"card_id": None, "key": None, "flashing": False},
            has_rec_model=lambda: True,
            recognize_title_crop=lambda _c: ("", 0.0, 0.0),
        )
        keys_fail, unk_fail = action._identify_full_hand_keys(ctx, frame, identified)
        self.assertEqual(keys_fail, {"脚光+"})
        self.assertTrue(unk_fail)

    def test_drink_hand_excludes_rejects_grey_card_and_unknown_without_burning_dedup(self):
        from extensions.hif import hud_vision as hv

        action = _make_action()
        action.hif_battle_number = 2
        action._card_id_to_key = {163: "国民的アイドル+", 762: "脚光+"}
        action._drink_disabled_names = set()
        action._drinks_unavailable = False
        action._apply_strategy_v2_drinks(
            {
                "battle_rules": [
                    {
                        "id": "rule_kurozu_excl",
                        "drink_id": 22,
                        "trigger": "hud_condition",
                        "conditions": [{"metric": "remaining_turns", "op": ">=", "value": 1}],
                        "hand_contains_card_ids": [762],
                        "hand_excludes_card_ids": [163],
                        "make_hand_room": True,
                        "max_uses_per_turn": 1,
                    }
                ]
            },
            {22: "初星黒酢"},
            action._card_id_to_key,
        )
        self.assertEqual(len(action._drink_hud_rules), 1)
        self.assertEqual(action._drink_hud_rules[0]["hand_excludes_card_ids"], [163])
        self.assertTrue(action._drink_hud_rules[0]["make_hand_room"])

        consumed = []
        action._consume_battle_drinks = lambda _c, names, *_a, **_k: consumed.extend(names) or True
        ctx = NS(tasker=NS(stopping=False))
        snap = hv.BattleHudSnapshot(remaining_turns=5)
        frame = _frame(45)
        hand_ok = [{"key": "脚光+", "box": [20, 884, 188, 250]}]
        action._last_useless_boxes = ((348, 884, 188, 250),)

        # 1) 灰卡为被排除的 国民的アイドル+ -> 拒喝且不写 _drink_hud_attempted
        action._battle_perception_engine = NS(
            match_card_art=lambda *_a, **_k: {"card_id": 163, "key": "国民的アイドル+", "flashing": False},
            has_rec_model=lambda: False,
        )
        self.assertFalse(action._process_hud_drink_rules(ctx, snap, identified=hand_ok, image=frame))
        self.assertEqual(consumed, [])
        self.assertEqual(action._drink_hud_attempted, set())

        # 2) 灰卡未知 -> Fail-Safe 拒喝且不写 _drink_hud_attempted
        action._hif_full_hand_cache_key = None
        action._battle_perception_engine = NS(
            match_card_art=lambda *_a, **_k: {"card_id": None, "key": None, "flashing": False},
            has_rec_model=lambda: False,
        )
        self.assertFalse(action._process_hud_drink_rules(ctx, snap, identified=hand_ok, image=frame))
        self.assertEqual(consumed, [])
        self.assertEqual(action._drink_hud_attempted, set())

        # 3) 可打手牌含 key=None -> Fail-Safe 拒喝且不写 _drink_hud_attempted
        action._last_useless_boxes = ()
        hand_with_unknown = [{"key": "脚光+", "box": [20, 884, 188, 250]}, {"key": None, "box": [220, 884, 188, 250]}]
        self.assertFalse(action._process_hud_drink_rules(ctx, snap, identified=hand_with_unknown, image=frame))
        self.assertEqual(consumed, [])
        self.assertEqual(action._drink_hud_attempted, set())

        # 4) 灰卡明确为 眠気（不在排除名单）-> 放行喝饮并写入去重集
        action._last_useless_boxes = ((348, 884, 188, 250),)
        action._hif_full_hand_cache_key = None
        action._battle_perception_engine = NS(
            match_card_art=lambda *_a, **_k: {"card_id": 999, "key": "眠気", "flashing": False},
            has_rec_model=lambda: False,
        )
        self.assertTrue(action._process_hud_drink_rules(ctx, snap, identified=hand_ok, image=frame))
        self.assertEqual(consumed, ["初星黒酢"])
        self.assertEqual(action._drink_hud_attempted, {(0, 5, "rule_kurozu_excl")})


class ZeroClickDrinkHeldAndMoveTargetFoundTest(unittest.TestCase):
    def test_is_any_drink_held_zero_click_cache_collision_and_limits(self):
        import cv2 as real_cv2
        from extensions.hif import drink_vision as real_dv

        action = _make_action()
        action.hif_battle_number = 2
        action._drink_disabled_names = set()
        action._drink_absent_names = set()
        action._drinks_unavailable = False
        action._drink_first_battle_policy = {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1}

        templates = real_dv.load_drink_templates()
        bar_kurozu = np.zeros((1280, 720, 3), dtype=np.uint8)
        icon_k = real_cv2.imread(templates["初星黒酢"]["path"])
        bar_kurozu[1168:1232, 30:94] = real_cv2.resize(real_cv2.resize(icon_k, (96, 96))[12:84, 12:84], (64, 64))

        # 真图确认 初星黒酢 在栏（零点击）
        action._battle_perception_engine = None
        self.assertTrue(action._is_any_drink_held_zero_click(bar_kurozu, ["初星黒酢"]))

        # 一战禁用/限次与 _drink_absent_names 短路返回 False
        action._drink_first_battle_enabled["初星黒酢"] = False
        self.assertFalse(action._is_any_drink_held_zero_click(bar_kurozu, ["初星黒酢"], is_first_battle=True))
        action._drink_first_battle_enabled["初星黒酢"] = True
        action._drink_absent_names.add("初星黒酢")
        self.assertFalse(action._is_any_drink_held_zero_click(bar_kurozu, ["初星黒酢"]))
        action._drink_absent_names.clear()

        # HIGH_COLLISION_PAIRS（ほっと緑茶 / 初星湯）无论走缓存还是 count_held_bar_drinks 均严格 Fail-Safe 返 False
        bar_tea = np.zeros((1280, 720, 3), dtype=np.uint8)
        icon_t = real_cv2.imread(templates["ほっと緑茶"]["path"])
        bar_tea[1168:1232, 30:94] = real_cv2.resize(real_cv2.resize(icon_t, (96, 96))[12:84, 12:84], (64, 64))
        self.assertFalse(action._is_any_drink_held_zero_click(bar_tea, ["ほっと緑茶"]))

        bar_yu = np.zeros((1280, 720, 3), dtype=np.uint8)
        icon_yu = real_cv2.imread(templates["初星湯"]["path"])
        bar_yu[1168:1232, 30:94] = real_cv2.resize(real_cv2.resize(icon_yu, (96, 96))[12:84, 12:84], (64, 64))
        with patch.object(real_dv, "count_held_bar_drinks", side_effect=AssertionError("碰撞对过滤后不应调用")):
            self.assertFalse(action._is_any_drink_held_zero_click(bar_yu, ["初星湯"]))
            self.assertFalse(action._is_any_drink_held_zero_click(bar_tea, ["ほっと緑茶"]))

        # 优先复用 FastHudReader.scan_drink_slots 缓存（命中非碰撞饮料时零次调用 count_held_bar_drinks）
        scan_calls = []
        action._battle_perception_engine = NS(
            hud_reader=NS(
                scan_drink_slots=lambda _img: scan_calls.append(1) or (
                    {"slot": 0, "occupied": True, "matched_name": "初星黒酢", "score": 0.94, "margin": 0.25},
                )
            )
        )
        with patch.object(real_dv, "count_held_bar_drinks", side_effect=AssertionError("命中缓存不应重算")):
            self.assertTrue(action._is_any_drink_held_zero_click(bar_kurozu, ["初星黒酢"]))
        self.assertEqual(len(scan_calls), 1)
        self.assertFalse(action._is_any_drink_held_zero_click(None, ["初星黒酢"]))

    def test_select_move_cards_tri_state_and_consume_pull_source_drink(self):
        action = _make_action()
        frame = _frame(40)
        ctx = NS(tasker=NS(stopping=False))
        action._is_move_discard_modal = lambda *_a: False
        action._move_has_panel = lambda *_a: False
        action._move_ensure_visible = lambda _c, loc: loc[1]
        action._move_tap = lambda *_a: None
        action._read_move_title_stable = lambda _c: "国民的アイドル+"
        action._wait_for_move_enabled = lambda _c: True
        action._wait_running = lambda *_a, **_k: True

        # 1) 命中目标 -> True
        action._scan_move_cards = lambda _c, on_card, _l: (on_card("国民的アイドル+", (0, (139, 457))) or True)
        action._submit_move = lambda *_a: True
        self.assertTrue(action._select_move_cards(ctx, frame, ["国民的アイドル+"], True, "HIF组合选卡"))
        self.assertIs(action._last_move_target_found, True)

        # 2) 未命中兜底选首格 -> False
        action._scan_move_cards = lambda _c, _on_card, _l: True
        self.assertTrue(action._select_move_cards(ctx, frame, ["国民的アイドル+"], True, "HIF组合选卡"))
        self.assertIs(action._last_move_target_found, False)

        # 3) 提交失败 -> None
        action._submit_move = lambda *_a: False
        self.assertFalse(action._select_move_cards(ctx, frame, ["国民的アイドル+"], True, "HIF组合选卡"))
        self.assertIsNone(action._last_move_target_found)

        # _consume_pull_source_drink 设置并还原 _followup_move_targets
        action.hif_battle_number = 2
        action._drink_disabled_names = set()
        action._drink_absent_names = set()
        action._drinks_unavailable = False
        action._followup_move_targets = ["脚光+"]
        seen_targets = []

        def fake_consume(_c, names, _label, **_kw):
            seen_targets.append((list(names), list(action._followup_move_targets or ())))
            action._last_move_target_found = True
            return True

        action._consume_battle_drinks = fake_consume
        consumed, found = action._consume_pull_source_drink(ctx, frame, "seq1", "国民的アイドル+", ["初星黒酢"])
        self.assertEqual((consumed, found), (True, True))
        self.assertEqual(seen_targets, [(["初星黒酢"], ["国民的アイドル+"])])
        self.assertEqual(action._followup_move_targets, ["脚光+"])


class BattleLoopPullSourceAndHandRoomClosedLoopTest(unittest.TestCase):
    def _build_loop_harness(self, tick_hands, *, battle_number=2):
        from extensions.hif import hud_vision as hv

        action = _make_action()
        action._load_config = lambda *_a, **_k: None
        action._load_hif_battle_drink_policy = lambda: None
        action._load_hif_sequences = lambda: None
        action._load_hif_battle_skip = lambda *_a: False
        action._detect_battle_number = lambda *_a, **_k: battle_number
        action._process_battle_drink_timing = lambda *_a, **_k: False
        action._check_battle_progress = lambda *_a, **_k: False
        action._handle_move_cards = lambda *_a, **_k: False
        action._is_drink_detail_open = lambda *_a, **_k: False
        action._hif_probe_unknowns = lambda *_a, **_k: False
        action._confirm_card_hand = lambda *_a, **_k: "stable"
        action._is_hand_flashing = lambda *_a, **_k: False
        action._wait_running = lambda *_a, **_k: True
        action._read_turn_count = lambda *_a, **_k: 5

        state = {"tick": 0, "settle_calls": [], "played": [], "end_hits": 0}
        frame = _frame(45)

        def fake_wait_playable(_ctx, confirmation_count=1, **_kw):
            state["settle_calls"].append(confirmation_count)
            return True

        action._wait_until_playable = fake_wait_playable

        def fake_is_battle_end(_ctx, _img, consecutive=None):
            if state["tick"] >= len(tick_hands):
                if consecutive is not None:
                    consecutive[0] = 2
                return True
            return False

        action._is_battle_end = fake_is_battle_end

        def fake_reco(node, _img, **_kw):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=state["tick"] < len(tick_hands))
            if node == "ProduceHIF__ProduceRecognitionCards":
                cur = tick_hands[state["tick"]]
                return NS(
                    hit=True,
                    all_results=[
                        NS(label="cards", box=card["box"], score=0.95)
                        for card in cur["cards"]
                    ],
                )
            return NS(hit=False, all_results=[], filtered_results=[])

        def fake_identify(_ctx, _img, index, _box, _lr=None):
            cur = tick_hands[state["tick"]]
            return cur["cards"][index]["key"], 0.96

        def fake_sample(_ctx, _img, **_kw):
            cur = tick_hands[state["tick"]]
            snap = hv.BattleHudSnapshot(
                remaining_turns=5,
                buffs=dict(cur.get("buffs") or {}),
                buffs_complete=True,
            )
            object.__setattr__(snap, "hand_card_count", cur["hand_count"])
            object.__setattr__(snap, "remaining_card_uses", cur.get("rem_uses", 1))
            return snap

        action._identify_card_cached = fake_identify
        action._sample_hud_snapshot = fake_sample
        action._update_hand_card_count = lambda *_a, **_k: (
            setattr(action, "_last_hand_card_count", tick_hands[state["tick"]]["hand_count"])
            or tick_hands[state["tick"]]["hand_count"]
        )

        def fake_play(_ctx, box):
            cur = tick_hands[state["tick"]]
            key = next((c["key"] for c in cur["cards"] if c["box"] == box), None)
            state["played"].append(key)
            state["tick"] += 1
            return True

        action._play_a_card = fake_play
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame))),
            ),
            run_recognition=fake_reco,
        )
        return action, ctx, state, frame

    def test_5_to_4_hand_room_then_pull_source_lock_and_settle_loop(self):
        b0 = [20, 884, 188, 250]
        b1 = [143, 884, 188, 250]
        b2 = [266, 884, 188, 250]
        b3 = [389, 884, 188, 250]
        b4 = [512, 884, 188, 250]
        ticks = [
            {
                "hand_count": 5,
                "buffs": {"good_condition": 4},
                "cards": [
                    {"key": "思い出+", "box": b0},
                    {"key": "脚光+", "box": b1},
                    {"key": "存在感+", "box": b2},
                    {"key": "シュプレヒコール+", "box": b3},
                    {"key": "アイドル宣言+", "box": b4},
                ],
            },
            {
                "hand_count": 4,
                "buffs": {"good_condition": 7},
                "cards": [
                    {"key": "思い出+", "box": b0},
                    {"key": "脚光+", "box": b1},
                    {"key": "存在感+", "box": b2},
                    {"key": "アイドル宣言+", "box": b3},
                ],
            },
            {
                "hand_count": 5,
                "buffs": {"good_condition": 7},
                "cards": [
                    {"key": "思い出+", "box": b0},
                    {"key": "脚光+", "box": b1},
                    {"key": "国民的アイドル+", "box": b2},
                    {"key": "存在感+", "box": b3},
                    {"key": "アイドル宣言+", "box": b4},
                ],
            },
        ]
        action, ctx, state, frame = self._build_loop_harness(ticks)
        events = []

        action._mark_hand_room_used = lambda rid: (
            events.append(("room_used", rid))
            or action._make_hand_room_turn_used.add((0, 5, rid))
        )
        action._mark_reverse_retrieve_attempted = lambda sid: (
            events.append(("rev_attempted", sid))
            or action._reverse_retrieve_attempted.add(sid)
        )
        action._arm_pull_source_lock = lambda src, sid: (
            events.append(("arm_lock", src, sid))
            or setattr(action, "_pull_source_locked_card", {"card_name": src, "seq_id": sid, "armed_at": 1.0})
        )
        action._clear_pull_source_lock = lambda: (
            events.append(("clear_lock",))
            or setattr(action, "_pull_source_locked_card", None)
        )

        def fake_select_pull(identified, **kw):
            if kw["hud_snapshot"].hand_card_count <= 4 and "seq_koku" not in action._reverse_retrieve_attempted:
                return {"seq_id": "seq_koku", "source_name": "国民的アイドル+", "drink_names": ["初星黒酢"]}
            return None

        def fake_consume_pull(_ctx, _img, seq_id, source_name, drink_names, *, is_first_battle=False):
            events.append(("consume_pull", seq_id, source_name, list(drink_names), is_first_battle))
            state["tick"] += 1
            return True, True

        def fake_select_room(identified, **kw):
            self.assertEqual(kw["drink_held_checker"], action._is_any_drink_held_zero_click)
            room_card = next(c for c in identified if c["key"] == "シュプレヒコール+")
            return {"card": room_card, "rule_id": "seq_koku", "reason": "make_hand_room", "drink_names": ["初星黒酢"]}

        def fake_decide(_ctx, identified, **_kw):
            if action._pull_source_locked_card:
                koku = next(c for c in identified if c["key"] == "国民的アイドル+")
                return {"type": "play", "box": koku["box"], "key": "国民的アイドル+", "pull_source_lock": True}
            return {"type": "play", "box": identified[0]["box"], "key": identified[0]["key"]}

        action._select_pull_source_plan = fake_select_pull
        action._consume_pull_source_drink = fake_consume_pull
        action._select_hand_room_action = fake_select_room
        action._decide = fake_decide
        before_checked = []
        action._prepare_sequence_before = lambda _c, dec: (before_checked.append(dec.get("key")) or False)

        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame):
            self.assertTrue(action._run_battle(ctx, NS(node_name="ProduceHIF__ProduceCardsAuto")))

        self.assertEqual(state["played"], ["シュプレヒコール+", "国民的アイドル+"])
        self.assertEqual(before_checked, ["国民的アイドル+"])
        self.assertEqual(
            events,
            [
                ("room_used", "seq_koku"),
                ("consume_pull", "seq_koku", "国民的アイドル+", ["初星黒酢"], False),
                ("rev_attempted", "seq_koku"),
                ("arm_lock", "国民的アイドル+", "seq_koku"),
                ("clear_lock",),
            ],
        )
        # 开场 3 帧稳态 + 反向拉取选卡后 2 帧稳态
        self.assertEqual(state["settle_calls"], [action.SKIP_STABLE_COUNT, 2])

    def test_pull_source_target_found_false_no_lock_and_session_roundtrip(self):
        b0 = [20, 884, 188, 250]
        ticks = [
            {"hand_count": 4, "buffs": {"good_condition": 5}, "cards": [{"key": "脚光+", "box": b0}]},
            {"hand_count": 4, "buffs": {"good_condition": 5}, "cards": [{"key": "脚光+", "box": b0}]},
        ]
        action, ctx, state, frame = self._build_loop_harness(ticks)
        events = []
        action._mark_reverse_retrieve_attempted = lambda sid: (
            events.append(("rev", sid)) or action._reverse_retrieve_attempted.add(sid)
        )
        action._mark_pull_source_absent = lambda sid, src: (
            events.append(("absent", sid, src)) or action._pull_source_absent.add(f"{sid}:{src}")
        )
        action._arm_pull_source_lock = lambda *_a: self.fail("target_found=False 严禁挂 15s 锁打")
        action._select_pull_source_plan = lambda *_a, **_k: (
            {"seq_id": "seq_koku", "source_name": "国民的アイドル+", "drink_names": ["初星黒酢"]}
            if "seq_koku" not in action._reverse_retrieve_attempted
            else None
        )

        def fake_consume_miss(*_a, **_k):
            state["tick"] += 1
            return True, False

        action._consume_pull_source_drink = fake_consume_miss
        action._decide = lambda _c, hand, **_k: {"type": "play", "box": hand[0]["box"], "key": hand[0]["key"]}

        saved_sessions = []
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame), \
                patch.object(COMMON, "save_task_battle_session", lambda s: saved_sessions.append(dict(s)), create=True):
            self.assertTrue(action._run_battle(ctx, NS(node_name="ProduceHIF__ProduceCardsAuto")))

        self.assertEqual(events, [("rev", "seq_koku"), ("absent", "seq_koku", "国民的アイドル+")])
        self.assertIsNone(action._pull_source_locked_card)
        self.assertEqual(state["settle_calls"], [action.SKIP_STABLE_COUNT, 2])
        self.assertTrue(any("seq_koku:国民的アイドル+" in s.get("pull_source_absent", []) for s in saved_sessions))

        # 跨宽限重入会话持久化无损往返（含 JSON 序列化字段）
        action._pull_source_absent = {"seq_koku:国民的アイドル+"}
        action._reverse_retrieve_attempted = {"seq_koku"}
        action._make_hand_room_turn_used = {(0, 5, "seq_koku")}
        exported = action._export_battle_session()
        json_subset = json.loads(json.dumps({
            k: exported[k] for k in ("pull_source_absent", "reverse_retrieve_attempted", "make_hand_room_turn_used")
        }))
        restored = _make_action()
        restored._restore_battle_session({**exported, **json_subset})
        self.assertEqual(restored._pull_source_absent, {"seq_koku:国民的アイドル+"})
        self.assertEqual(restored._reverse_retrieve_attempted, {"seq_koku"})
        self.assertEqual(restored._make_hand_room_turn_used, {(0, 5, "seq_koku")})

    def test_hud_drink_rules_runs_post_move_settle_only_when_move_cards_handled(self):
        b0 = [20, 884, 188, 250]
        ticks = [
            {"hand_count": 4, "cards": [{"key": "脚光+", "box": b0}]},
            {"hand_count": 4, "cards": [{"key": "脚光+", "box": b0}]},
            {"hand_count": 4, "cards": [{"key": "脚光+", "box": b0}]},
        ]
        action, ctx, state, frame = self._build_loop_harness(ticks)

        def fake_hud_drink(_ctx, _snap, **_kw):
            if state["tick"] == 0:
                action._last_move_cards_handled = True
                state["tick"] += 1
                return True
            if state["tick"] == 1:
                action._last_move_cards_handled = False
                state["tick"] += 1
                return True
            return False

        action._process_hud_drink_rules = fake_hud_drink
        action._decide = lambda _c, hand, **_k: {"type": "play", "box": hand[0]["box"], "key": hand[0]["key"]}

        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame):
            self.assertTrue(action._run_battle(ctx, NS(node_name="ProduceHIF__ProduceCardsAuto")))

        # 开场 3 帧 + tick0(MoveCards=True) 补 2 帧；tick1(MoveCards=False) 不补稳态等待
        self.assertEqual(state["settle_calls"], [action.SKIP_STABLE_COUNT, 2])

    def test_sequence_pull_sources_wiring_and_lazy_hand_filtering(self):
        action = _make_action()
        _clear_strategy_hud_rules(action)
        action._sequences = {"国民的アイドル+": {"targets": ["脚光+"]}}
        action._sequence_pull_sources = {
            "国民的アイドル+": {
                "seq_id": "seq_koku",
                "drink_ids": [22],
                "drink_names": ["初星黒酢"],
                "conditions": [
                    {"metric": "buff:good_condition", "op": ">", "value": 3},
                    {"metric": "hand_card_count", "op": "<=", "value": 4},
                    {"metric": "remaining_card_uses", "op": ">=", "value": 1},
                ],
                "make_hand_room": True,
            }
        }
        self.assertTrue(action._has_make_hand_room_rules())
        self.assertTrue(action._has_make_hand_room_rules([{"key": "脚光+"}]))
        self.assertFalse(action._has_make_hand_room_rules([{"key": "存在感+"}]))
        self.assertTrue(action._strategy_needs_full_hand_keys())
        self.assertEqual(len(action._pull_source_conditions()), 3)
        self.assertEqual(len(action._pull_source_conditions([{"key": "脚光+"}])), 3)
        # _iter_pull_sources 返回浅拷贝时须按逻辑键去重，绝不与 _sequence_pull_sources 重复收集
        action._iter_pull_sources = lambda: [
            (k, dict(v)) for k, v in action._sequence_pull_sources.items()
        ]
        self.assertEqual(len(action._pull_source_conditions()), 3)
        self.assertEqual(len(action._pull_source_conditions([{"key": "脚光+"}])), 3)
        self.assertEqual(action._pull_source_conditions([{"key": "存在感+"}]), [])
        self.assertEqual(action._pull_source_conditions([{"key": "国民的アイドル+"}, {"key": "脚光+"}]), [])
        self.assertEqual(
            action._required_hud_metrics(),
            {"buff:good_condition", "hand_card_count", "remaining_card_uses"},
        )
        # 仅在 _active_hud_metrics_for_hand 缺失时兜底收集 pull_source 扩展指标；存在时由后者统一做唯一活跃真源
        self.assertEqual(action._extract_extended_metrics_for_hand([{"key": "脚光+"}]), set())
        self.assertEqual(action._extract_extended_metrics_for_hand([{"key": "存在感+"}]), set())

        # _sequence_conditions 为空（默认集中形态：仅 card_hud_rules + _sequence_pull_sources）时主循环也按手牌裁剪 required_metrics
        b0 = [20, 884, 188, 250]
        ticks = [{"hand_count": 5, "cards": [{"key": "存在感+", "box": b0}]}]
        loop_act, loop_ctx, _state, loop_frame = self._build_loop_harness(ticks)
        _clear_strategy_hud_rules(loop_act)
        loop_act._sequences = {"国民的アイドル+": {"targets": ["脚光+"]}}
        loop_act._sequence_pull_sources = dict(action._sequence_pull_sources)
        loop_act.card_hud_rules = {
            "国民的アイドル+": [{"conditions": [{"metric": "buff:good_condition", "op": ">", "value": 3}]}],
        }
        loop_act._active_hud_metrics_for_hand = lambda _hand: set()
        seen_sample_kwargs = []
        orig_sample = loop_act._sample_hud_snapshot

        def record_sample(ctx_arg, img_arg, **kw):
            seen_sample_kwargs.append(dict(kw))
            return orig_sample(ctx_arg, img_arg, **kw)

        loop_act._sample_hud_snapshot = record_sample
        loop_act._decide = lambda _c, hand, **_k: {"type": "play", "box": hand[0]["box"], "key": hand[0]["key"]}
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: loop_frame):
            self.assertTrue(loop_act._run_battle(loop_ctx, NS(node_name="ProduceHIF__ProduceCardsAuto")))
        self.assertEqual(len(seen_sample_kwargs), 1)
        self.assertEqual(seen_sample_kwargs[0].get("required_metrics"), set())
        self.assertNotIn("sample_remaining_card_uses", seen_sample_kwargs[0])

    def test_pull_source_lock_blocks_drink_preemption_clears_on_play_and_turn_change(self):
        b0 = [20, 884, 188, 250]
        b1 = [220, 884, 188, 250]
        ticks = [
            {
                "hand_count": 4,
                "cards": [{"key": "脚光+", "box": b0}],
            },
            {
                "hand_count": 5,
                "cards": [{"key": "国民的アイドル+", "box": b0}, {"key": "脚光+", "box": b1}],
            },
        ]
        action, ctx, state, frame = self._build_loop_harness(ticks)
        timing_calls = []
        hud_drink_calls = []
        cleared = []

        action._process_battle_drink_timing = lambda _c, t, first_turn=False: (
            timing_calls.append((t, first_turn)) or False
        )
        action._process_hud_drink_rules = lambda *_a, **_k: (hud_drink_calls.append(state["tick"]) or False)
        action._mark_reverse_retrieve_attempted = lambda sid: action._reverse_retrieve_attempted.add(sid)
        action._arm_pull_source_lock = lambda src, sid: setattr(
            action, "_pull_source_locked_card", {"card_name": src, "seq_id": sid, "armed_at": 1.0},
        )
        action._clear_pull_source_lock = lambda: (
            cleared.append(1) or setattr(action, "_pull_source_locked_card", None)
        )
        action._select_pull_source_plan = lambda *_a, **_k: (
            {"seq_id": "seq_koku", "source_name": "国民的アイドル+", "drink_names": ["初星黒酢"]}
            if "seq_koku" not in action._reverse_retrieve_attempted
            else None
        )

        def fake_consume_pull(*_a, **_k):
            state["tick"] += 1
            return True, True

        action._consume_pull_source_drink = fake_consume_pull
        # 故意不传 pull_source_lock=True，验证仅凭 played_key == locked_card["card_name"] 也会释锁
        action._decide = lambda _c, hand, **_k: {"type": "play", "box": hand[0]["box"], "key": hand[0]["key"]}

        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame):
            self.assertTrue(action._run_battle(ctx, NS(node_name="ProduceHIF__ProduceCardsAuto")))

        # tick0（无锁）调用一次定时饮与零次后续 HUD 饮；tick1（有锁）期间严禁定时饮和 HUD 饮插队
        self.assertEqual(timing_calls, [(5, False)])
        self.assertEqual(hud_drink_calls, [])
        self.assertEqual(state["played"], ["国民的アイドル+"])
        self.assertEqual(len(cleared), 1)
        self.assertIsNone(action._pull_source_locked_card)

        # 真实换回合（5 -> 4，即使出牌已清 _hif_recognition_turn）仍清理残留锁，防止跨回合泄漏
        turn_ticks = [
            {"hand_count": 4, "cards": [{"key": "脚光+", "box": b0}]},
            {"hand_count": 4, "cards": [{"key": "脚光+", "box": b0}]},
        ]
        action2, ctx2, state2, frame2 = self._build_loop_harness(turn_ticks)
        turn_seq = iter([5, 4])

        def fake_read_turn(*_a, **_k):
            t = next(turn_seq, 4)
            action2._last_turn_count = t
            return t

        action2._read_turn_count = fake_read_turn
        cleared2 = []
        action2._clear_pull_source_lock = lambda: (
            cleared2.append(state2["tick"]) or setattr(action2, "_pull_source_locked_card", None)
        )

        def play_and_arm(_ctx, box):
            if state2["tick"] == 0:
                action2._reset_hif_recognition()
                action2._pull_source_locked_card = {"card_name": "国民的アイドル+", "seq_id": "seq_koku", "armed_at": 1.0}
            state2["played"].append(box)
            state2["tick"] += 1
            return True

        action2._play_a_card = play_and_arm
        action2._decide = lambda _c, hand, **_k: {"type": "play", "box": hand[0]["box"], "key": hand[0]["key"]}
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame2):
            self.assertTrue(action2._run_battle(ctx2, NS(node_name="ProduceHIF__ProduceCardsAuto")))
        self.assertEqual(cleared2, [1])
        self.assertIsNone(action2._pull_source_locked_card)


if __name__ == "__main__":
    unittest.main()
