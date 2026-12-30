"""普通「受け取るPドリンク」领取页 3 选 1 与满栏 4 瓶零点击视觉提速专项单测。"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = ROOT / "tests"
for entry in (str(ROOT), str(TESTS_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from extensions.hif import drink_vision
from test_hif_behavior import COMMON, MODULES, PRODUCE, hif_patch

DRINKS = MODULES["drinks"]
DrinkAuto = DRINKS.ProduceHIF__ProduceHIFDrinkAuto


class _FakeLogger:
    def __init__(self):
        self.debugs: list[str] = []
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def debug(self, msg, *_args, **_kwargs):
        self.debugs.append(str(msg))

    def info(self, msg, *_args, **_kwargs):
        self.infos.append(str(msg))

    def warning(self, msg, *_args, **_kwargs):
        self.warnings.append(str(msg))

    def error(self, msg, *_args, **_kwargs):
        self.errors.append(str(msg))


def _supply_slot(
    index: int,
    name: str | None,
    *,
    confident: bool = True,
    occupied: bool = True,
    score: float = 0.91,
    margin: float = 0.32,
    second_name: str | None = "初星水",
    second_score: float = 0.59,
    collision_ambiguous: bool = False,
    reason: str = "confident_match",
) -> dict:
    return {
        "index": index,
        "occupied": occupied,
        "matched_name": name,
        "score": score,
        "margin": margin,
        "second_name": second_name,
        "second_score": second_score,
        "collision_ambiguous": collision_ambiguous,
        "confident": confident,
        "reason": reason,
    }


def _bar_slot(
    slot: int,
    name: str | None,
    *,
    confident: bool = True,
    occupied: bool = True,
    score: float = 0.92,
    margin: float = 0.30,
    second_name: str | None = "初星水",
    second_score: float = 0.62,
    collision_ambiguous: bool = False,
    reason: str = "confident_match",
) -> dict:
    return {
        "slot": slot,
        "occupied": occupied,
        "matched_name": name,
        "score": score,
        "margin": margin,
        "second_name": second_name,
        "second_score": second_score,
        "collision_ambiguous": collision_ambiguous,
        "confident": confident,
        "reason": reason,
    }


def _row(text: str, x: int, y: int, w: int = 100, h: int = 30):
    return NS(text=text, box=[x, y, w, h])


def _confirm_popup(name: str, y: int = 1145):
    return [
        _row(f"本当に{name}を捨てますか？", 60, y - 100, 450),
        _row("はい", 493, y, 60),
        _row("いいえ", 194, y, 85),
    ]


def _make_receive_context(frame_provider, clicks: list, *, run_reco=None):
    return NS(
        get_node_data=lambda _n: None,
        run_recognition=run_reco or (lambda *_a, **_k: NS(hit=False, filtered_results=[])),
        tasker=NS(
            stopping=False,
            controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=frame_provider)),
                post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
            ),
        ),
    )


class TestSupplyDrinkPrescreenOpt(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def test_all_three_confident_priority_wins_with_single_confirm_click(self):
        first_frame = np.full((1280, 720, 3), 240, dtype=np.uint8)
        post_frame = np.full((1280, 720, 3), 241, dtype=np.uint8)
        frames = iter([first_frame, post_frame])
        clicks: list[tuple[int, int]] = []
        fake_log = _FakeLogger()
        seen_identify = []

        def fake_identify(image, *, ocr_fn=None):
            seen_identify.append((image is first_frame, callable(ocr_fn)))
            return [
                _supply_slot(0, "初星水"),
                _supply_slot(1, "初星黒酢"),
                _supply_slot(2, "烏龍茶"),
            ]

        ctx = _make_receive_context(lambda: next(frames, post_frame), clicks)
        action = DrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 2)
        ocr_calls = []

        def fake_ocr(_c, img, _roi):
            ocr_calls.append(img is post_frame)
            return "初星黒酢"

        action._read_supply_drink_ocr = fake_ocr
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        with patch.object(drink_vision, "identify_supply_drink_slots", side_effect=fake_identify, create=True), \
                hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢", "初星水"], []]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                hif_patch("logger", fake_log), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        self.assertEqual(seen_identify, [(True, True)])
        self.assertEqual(ocr_calls, [True])
        # 仅点 1 次胜出槽位 + 1 次受け取る（从 5 次点击压到 2 次）
        self.assertEqual(clicks, [action.SUPPLY_DRINK_SLOTS[1], (360, 1090)])
        self.assertEqual(action._supply_target_name, "初星黒酢")
        self.assertTrue(
            any("识别3瓶" in m and "选择第2瓶「初星黒酢」（名单第1位）" in m for m in fake_log.infos),
            fake_log.infos,
        )
        # score/margin 仅打 DEBUG，不刷 INFO
        self.assertFalse(any("score=" in m or "margin=" in m for m in fake_log.infos), fake_log.infos)
        self.assertTrue(any("score=" in m and "margin=" in m for m in fake_log.debugs), fake_log.debugs)

    def test_partial_confident_ocr_winner_is_last_clicked_skips_redundant_reclick(self):
        first_frame = object()
        post_frame = object()
        frames = iter([first_frame, post_frame])
        clicks: list[tuple[int, int]] = []
        ctx = _make_receive_context(lambda: next(frames, post_frame), clicks)
        action = DrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 1)
        ocr_reads = []
        action._read_supply_drink_ocr = lambda *_a: ocr_reads.append(1) or "初星黒酢"
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        slots = [
            _supply_slot(0, "初星水", confident=True),
            _supply_slot(1, "烏龍茶", confident=True),
            _supply_slot(2, None, confident=False, reason="collision_ambiguous"),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=slots, create=True), \
                hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢", "初星水"], []]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        # 仅点击未置信的第 3 槽 1 次即直接确认（跳过冗余复选点击）+ 1 次受け取る
        self.assertEqual(clicks, [action.SUPPLY_DRINK_SLOTS[2], (360, 1090)])
        self.assertEqual(len(ocr_reads), 1)
        self.assertEqual(action._supply_target_name, "初星黒酢")

    def test_partial_confident_ocr_winner_not_last_clicked_reclicks_to_select(self):
        first_frame = object()
        clicks: list[tuple[int, int]] = []
        ctx = _make_receive_context(lambda: first_frame, clicks)
        action = DrinkAuto()
        ocr_seq = iter(["初星黒酢", "烏龍茶", "初星黒酢"])
        action._read_supply_drink_ocr = lambda *_a: next(ocr_seq)
        slots = [
            _supply_slot(0, None, confident=False, reason="low_score"),
            _supply_slot(1, None, confident=False, reason="low_margin"),
            _supply_slot(2, "初星水", confident=True),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=slots, create=True), \
                patch.object(COMMON.time, "sleep", return_value=None):
            picked = action._select_priority_supply_drink(
                ctx, ["初星黒酢", "初星水"], first_image=first_frame,
            )

        self.assertEqual(picked, action.SUPPLY_DRINK_SLOTS[0])
        self.assertEqual(action._supply_target_name, "初星黒酢")
        # 仅点 0、1 槽做 OCR，再复选 0 槽；第 3 槽 0 点击跳过
        self.assertEqual(
            clicks,
            [action.SUPPLY_DRINK_SLOTS[0], action.SUPPLY_DRINK_SLOTS[1], action.SUPPLY_DRINK_SLOTS[0]],
        )

    def test_visual_priority_ocr_mismatch_completes_remaining_ocr_and_redecides(self):
        # 场景 A：视觉误把第 1 瓶认成「初星黒酢」，实测 OCR 为「初星水」-> 补齐第 2、3 槽 OCR 后改选真实目标「ブーストエキス」
        first_frame = object()
        clicks: list[tuple[int, int]] = []
        fake_log = _FakeLogger()
        ctx = _make_receive_context(lambda: first_frame, clicks)
        action = DrinkAuto()
        # 点击顺序：先核对 slot0 -> 实测「初星水」(失配)，再补扫 slot1「ブーストエキス」、slot2「烏龍茶」，最后复选 slot1 确认
        ocr_seq = iter(["初星水", "ブーストエキス", "烏龍茶", "ブーストエキス"])
        action._read_supply_drink_ocr = lambda *_a: next(ocr_seq)
        slots = [
            _supply_slot(0, "初星黒酢"),
            _supply_slot(1, "初星水"),
            _supply_slot(2, "烏龍茶"),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=slots, create=True) as mock_id, \
                hif_patch("logger", fake_log), \
                patch.object(COMMON.time, "sleep", return_value=None):
            picked = action._select_priority_supply_drink(
                ctx, ["初星黒酢", "ブーストエキス"], first_image=first_frame,
            )

        self.assertEqual(mock_id.call_count, 1)
        self.assertEqual(picked, action.SUPPLY_DRINK_SLOTS[1])
        self.assertEqual(action._supply_target_name, "ブーストエキス")
        self.assertEqual(
            clicks,
            [
                action.SUPPLY_DRINK_SLOTS[0],
                action.SUPPLY_DRINK_SLOTS[1],
                action.SUPPLY_DRINK_SLOTS[2],
                action.SUPPLY_DRINK_SLOTS[1],
            ],
        )
        self.assertTrue(
            any("图标识别为「初星黒酢」，点开核对实际为「初星水」" in m for m in fake_log.warnings),
            fake_log.warnings,
        )

        # 场景 B：视觉目标核对 OCR 为空 -> 补扫其余两槽，若第 3 槽恰为真实目标且是最后点击槽，直接免复选确认
        clicks_b: list[tuple[int, int]] = []
        ctx_b = _make_receive_context(lambda: first_frame, clicks_b)
        action_b = DrinkAuto()
        ocr_seq_b = iter(["", "初星水", "初星黒酢"])
        action_b._read_supply_drink_ocr = lambda *_a: next(ocr_seq_b)
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=slots, create=True), \
                patch.object(COMMON.time, "sleep", return_value=None):
            picked_b = action_b._select_priority_supply_drink(
                ctx_b, ["初星黒酢"], first_image=first_frame,
            )

        self.assertEqual(picked_b, action_b.SUPPLY_DRINK_SLOTS[2])
        self.assertEqual(action_b._supply_target_name, "初星黒酢")
        self.assertEqual(clicks_b, list(action_b.SUPPLY_DRINK_SLOTS))

    def test_fallback_all_vision_confirms_once_and_skips_redundant_receive_click(self):
        first_frame = object()
        post_frame = object()
        frames = iter([first_frame, post_frame])
        clicks: list[tuple[int, int]] = []
        ctx = _make_receive_context(lambda: next(frames, post_frame), clicks)
        action = DrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 2)
        ocr_calls = []
        action._read_supply_drink_ocr = lambda *_a: ocr_calls.append(1) or "初星ホエイプロテイン"
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        slots = [
            _supply_slot(0, "初星水"),
            _supply_slot(1, "初星ホエイプロテイン"),
            _supply_slot(2, "烏龍茶"),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=slots, create=True), \
                hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢"], ["初星スペシャル青汁"]]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        # 备选分支由视觉直接定位第 2 瓶，仅点 1 次确认非禁用并跳过 _run_receive 冗余复选
        self.assertEqual(clicks, [action.SUPPLY_DRINK_SLOTS[1], (360, 1090)])
        self.assertEqual(len(ocr_calls), 1)

    def test_fallback_visual_mismatch_avoids_disabled_and_rescues_priority(self):
        first_frame = object()
        # 1) 视觉备选实测为禁用「初星スペシャル青汁」-> 绝不盲领，补齐其余槽位后改选未禁用「初星水」
        clicks_a: list[tuple[int, int]] = []
        ctx_a = _make_receive_context(lambda: first_frame, clicks_a)
        action_a = DrinkAuto()
        action_a._is_receive_drink_screen = lambda *_: True
        action_a._wait_for_bar_stable = lambda _c, img: (img, 2)
        # 依次：确认 slot1(实为禁用青汁) -> 补扫 slot0(初星水)、slot2(烏龍茶) -> _run_receive 复选 slot0(初星水)
        ocr_a = iter(["初星スペシャル青汁", "初星水", "烏龍茶", "初星水"])
        action_a._read_supply_drink_ocr = lambda *_a: next(ocr_a)
        action_a._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]
        slots = [
            _supply_slot(0, "初星水"),
            _supply_slot(1, "初星ホエイプロテイン"),
            _supply_slot(2, "烏龍茶"),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=slots, create=True), \
                hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢"], ["初星スペシャル青汁"]]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action_a.run(ctx_a, None))
        self.assertEqual(clicks_a[-2:], [action_a.SUPPLY_DRINK_SLOTS[0], (360, 1090)])

        # 2) 视觉备选实测恰为面板第 1 优先「初星黒酢」-> 补齐其余两槽后成功升格为优先目标领取
        clicks_b: list[tuple[int, int]] = []
        ctx_b = _make_receive_context(lambda: first_frame, clicks_b)
        action_b = DrinkAuto()
        action_b._is_receive_drink_screen = lambda *_: True
        action_b._wait_for_bar_stable = lambda _c, img: (img, 2)
        ocr_b = iter(["初星黒酢", "初星水", "烏龍茶", "初星黒酢"])
        action_b._read_supply_drink_ocr = lambda *_a: next(ocr_b)
        action_b._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=slots, create=True), \
                hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢"], []]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action_b.run(ctx_b, None))
        self.assertEqual(action_b._supply_target_name, "初星黒酢")
        self.assertEqual(clicks_b[-2:], [action_b.SUPPLY_DRINK_SLOTS[1], (360, 1090)])

        # 3) 半视觉场景：第 3 槽未置信，点击 OCR 得「初星ホエイプロテイン」为备选胜者且恰是 last_clicked_index -> 跳过 _run_receive 复选
        clicks_c: list[tuple[int, int]] = []
        ctx_c = _make_receive_context(lambda: first_frame, clicks_c)
        action_c = DrinkAuto()
        action_c._is_receive_drink_screen = lambda *_: True
        action_c._wait_for_bar_stable = lambda _c, img: (img, 2)
        action_c._read_supply_drink_ocr = lambda *_a: "初星ホエイプロテイン"
        action_c._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]
        partial_slots = [
            _supply_slot(0, "初星水", confident=True),
            _supply_slot(1, "初星スペシャル青汁", confident=True),
            _supply_slot(2, None, confident=False),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=partial_slots, create=True), \
                hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢"], ["初星スペシャル青汁"]]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action_c.run(ctx_c, None))
        self.assertEqual(clicks_c, [action_c.SUPPLY_DRINK_SLOTS[2], (360, 1090)])

    def test_zero_click_path_preserves_post_select_bar_full_recheck(self):
        first_frame = object()
        post_frame = object()
        frames = iter([first_frame, post_frame])
        clicks: list[tuple[int, int]] = []
        declined = []
        recheck_images = []

        def run_reco(_node, img, pipeline_override=None):
            if not pipeline_override:
                return NS(hit=False, filtered_results=[])
            exp = pipeline_override["ProduceHIF__ProduceRecognitionScore"].get("expected")
            if exp == DrinkAuto.RECEIVE_CAP_BANNER_EXPECTED:
                recheck_images.append(img)
                return NS(hit=(img is post_frame), filtered_results=[])
            return NS(hit=False, filtered_results=[])

        ctx = _make_receive_context(lambda: next(frames, post_frame), clicks, run_reco=run_reco)
        action = DrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 3)
        action._read_supply_drink_ocr = lambda *_a: "初星ホエイプロテイン"
        action._wait_for_receive_button = lambda *_: self.fail("复查命中上限提示后不得点击受け取る")
        action._try_decline = lambda _c: declined.append(True) or True
        slots = [
            _supply_slot(0, "初星水"),
            _supply_slot(1, "初星ホエイプロテイン"),
            _supply_slot(2, "烏龍茶"),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=slots, create=True), \
                hif_patch("_hif_drink_priority_names", side_effect=[[], []]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx, None))

        self.assertEqual(declined, [True])
        self.assertIn(post_frame, recheck_images)
        self.assertEqual(clicks, [action.SUPPLY_DRINK_SLOTS[1]])

        # 全 3 槽视觉识别均为禁用：0 次点击槽位直接拒领，且 _last_supply_select_image 不为 None
        clicks_dis: list[tuple[int, int]] = []
        declined_dis = []
        ctx_dis = _make_receive_context(lambda: first_frame, clicks_dis)
        action_dis = DrinkAuto()
        action_dis._is_receive_drink_screen = lambda *_: True
        action_dis._wait_for_bar_stable = lambda _c, img: (img, 1)
        action_dis._try_decline = lambda _c: declined_dis.append(True) or True
        disabled_slots = [
            _supply_slot(0, "初星スペシャル青汁"),
            _supply_slot(1, "初星スペシャル青汁"),
            _supply_slot(2, "初星スペシャル青汁"),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=disabled_slots, create=True), \
                hif_patch("_hif_drink_priority_names", side_effect=[[], ["初星スペシャル青汁"]]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action_dis.run(ctx_dis, None))
        self.assertEqual(clicks_dis, [])
        self.assertEqual(declined_dis, [True])

    def test_supply_prescreen_respects_drink_limits_and_degrades_safely(self):
        # 1) 视觉预筛与持有上限降权配合：1 瓶点击确认降权后的第 2 位优先目标
        first_frame = object()
        clicks: list[tuple[int, int]] = []
        ctx = _make_receive_context(lambda: first_frame, clicks)
        action = DrinkAuto()
        action._read_supply_drink_ocr = lambda *_a: "ブーストエキス"
        slots = [
            _supply_slot(0, "初星黒酢"),
            _supply_slot(1, "ブーストエキス"),
            _supply_slot(2, "初星水"),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=slots, create=True), \
                patch.object(COMMON.time, "sleep", return_value=None):
            picked = action._select_priority_supply_drink(
                ctx,
                ["初星黒酢", "ブーストエキス"],
                held_counts={"初星黒酢": 2},
                max_counts={"初星黒酢": 2},
                first_image=first_frame,
            )
        self.assertEqual(picked, action.SUPPLY_DRINK_SLOTS[1])
        self.assertEqual(clicks, [action.SUPPLY_DRINK_SLOTS[1]])

        # 2) 视觉函数缺失 / 抛异常 / 全低置信 / first_image=None 全部优雅退化为传统 3 槽点击 + 复选
        for case_name, patch_spec, img_arg in (
            ("missing_api", {"new": None}, first_frame),
            ("exception", {"side_effect": RuntimeError("vision boom")}, first_frame),
            (
                "all_unconfident",
                {"return_value": [_supply_slot(i, None, confident=False) for i in range(3)]},
                first_frame,
            ),
            ("no_first_image", {"side_effect": AssertionError("first_image=None 不应调用视觉")}, None),
        ):
            with self.subTest(case=case_name):
                c_case: list[tuple[int, int]] = []
                ctx_case = _make_receive_context(lambda: first_frame, c_case)
                act = DrinkAuto()
                seq = iter(["センブリソーダ", "初星水", "初星湯", "初星湯"])
                act._read_supply_drink_ocr = lambda *_a: next(seq)
                with patch.object(drink_vision, "identify_supply_drink_slots", create=True, **patch_spec), \
                        patch.object(COMMON.time, "sleep", return_value=None):
                    res = act._select_priority_supply_drink(
                        ctx_case, ["初星湯", "センブリソーダ"], first_image=img_arg,
                    )
                self.assertEqual(res, act.SUPPLY_DRINK_SLOTS[2])
                self.assertEqual(c_case, [*act.SUPPLY_DRINK_SLOTS, act.SUPPLY_DRINK_SLOTS[2]])


class TestFullBarMakeInventoryRoomOpt(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def _setup_real_discard_action(self, *, detail_handler, confirm_name_provider, cancel_calls: list):
        action = DrinkAuto()
        state = {"clock": 10.0, "clicks": [], "confirm_stage": 0}

        def screen():
            state["confirm_stage"] += 1
            return state["confirm_stage"]

        ctx = NS(
            get_node_data=lambda _n: None,
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=screen)),
                ),
            ),
        )
        action._inventory_detail = detail_handler
        action._cancel_inventory_detail = lambda _c: cancel_calls.append(1) or True
        action._is_receive_drink_screen = lambda *_: True

        def fake_click(_c, pos, **_kw):
            state["clicks"].append(pos)
            # 点完「はい」(x≈523) 切到 3 瓶返回页
            if pos[0] == 523:
                state["discarded_confirmed"] = True

        action._click = fake_click

        def popup_results(_c, _img):
            if state.get("discarded_confirmed"):
                return []
            return _confirm_popup(confirm_name_provider())

        action._inventory_popup_results = popup_results
        action._bar_filled_count = lambda _img: 3 if state.get("discarded_confirmed") else 4
        return action, ctx, state

    def test_all_four_confident_skips_bar_scans_and_discards_in_one_open(self):
        opened_positions = []
        cancel_calls = []
        fake_log = _FakeLogger()
        seen_identify = []
        bar_frame = object()

        def detail_handler(_c, pos):
            opened_positions.append(pos)
            return {"name": "烏龍茶", "discard": [572, 923, 66, 27]}

        action, ctx, state = self._setup_real_discard_action(
            detail_handler=detail_handler,
            confirm_name_provider=lambda: "烏龍茶",
            cancel_calls=cancel_calls,
        )

        def fake_identify(image, *, slot_y=1178, ocr_fn=None):
            seen_identify.append((image is bar_frame, slot_y, callable(ocr_fn)))
            return [
                _bar_slot(0, "初星黒酢"),
                _bar_slot(1, "初星黒酢"),
                _bar_slot(2, "初星水"),
                _bar_slot(3, "烏龍茶"),
            ]

        with patch.object(drink_vision, "identify_held_bar_drinks", side_effect=fake_identify, create=True), \
                hif_patch("_hif_drink_priority_names", return_value=["初星黒酢"]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                hif_patch("logger", fake_log), \
                patch.multiple(
                    COMMON.time,
                    monotonic=lambda: state["clock"],
                    sleep=lambda sec: state.__setitem__("clock", state["clock"] + sec),
                ):
            ok = action._make_inventory_room(
                ctx, "ブーストエキス", ["初星黒酢", "ブーストエキス"], bar_image=bar_frame,
            )

        self.assertTrue(ok)
        self.assertEqual(seen_identify, [(True, getattr(drink_vision, "NONBATTLE_BAR_SLOT_Y", 1178), True)])
        # 跳过前 4 次扫描点开：仅在 _discard_inventory_drink 打开 1 次目标槽 4
        self.assertEqual(opened_positions, [(action.BAR_SLOT_X[3], action.BAR_SLOT_Y)])
        self.assertEqual(cancel_calls, [])
        self.assertFalse(any("图标识别持有=" in m for m in fake_log.infos), fake_log.infos)
        self.assertTrue(any("当前持有" in m and "准备舍弃" in m for m in fake_log.infos), fake_log.infos)
        self.assertTrue(any("图标识别持有=" in m and "跳过逐瓶点开" in m for m in fake_log.debugs), fake_log.debugs)
        self.assertFalse(any("score=" in m or "margin=" in m for m in fake_log.infos), fake_log.infos)
        self.assertTrue(any("score=" in m and "margin=" in m for m in fake_log.debugs), fake_log.debugs)

    def test_partial_confident_bar_only_opens_unconfident_slot(self):
        opened_positions = []
        cancel_calls = []
        discard_calls = []
        bar_frame = object()
        ctx = NS(get_node_data=lambda _n: None, tasker=NS(stopping=False))
        action = DrinkAuto()
        action._inventory_detail = lambda _c, pos: opened_positions.append(pos) or {"name": "センブリソーダ"}
        action._cancel_inventory_detail = lambda _c: cancel_calls.append(1) or True

        def fake_discard(_c, pos, name, *, allow_mismatch_fallback=False):
            discard_calls.append((pos, name, allow_mismatch_fallback))
            return True

        action._discard_inventory_drink = fake_discard
        slots = [
            _bar_slot(0, "初星黒酢", confident=True),
            _bar_slot(1, "初星黒酢", confident=True),
            _bar_slot(2, None, confident=False, reason="collision_ambiguous"),
            _bar_slot(3, "初星水", confident=True),
        ]
        with patch.object(drink_vision, "identify_held_bar_drinks", return_value=slots, create=True), \
                hif_patch("_hif_drink_priority_names", return_value=["初星黒酢"]), \
                hif_patch("_hif_drink_max_counts", return_value=None):
            # 槽 2 经 OCR 识别为禁用「センブリソーダ」，最高优先淘汰且已 OCR 过 -> allow_mismatch_fallback=False
            ok = action._make_inventory_room(
                ctx,
                "ブーストエキス",
                ["初星黒酢", "ブーストエキス"],
                disabled_names=["センブリソーダ"],
                bar_image=bar_frame,
            )

        self.assertTrue(ok)
        self.assertEqual(opened_positions, [(action.BAR_SLOT_X[2], action.BAR_SLOT_Y)])
        self.assertEqual(len(cancel_calls), 1)
        self.assertEqual(discard_calls, [((action.BAR_SLOT_X[2], action.BAR_SLOT_Y), "センブリソーダ", False)])

    def test_visual_discard_mismatch_cancels_and_falls_back_to_full_4slot_ocr_once(self):
        # 极端视觉误判：视觉认为槽 4 是「烏龍茶」，点开弹窗后实测是受保护「初星黒酢」
        # 必须：绝不点捨てる、绝不抛 HifDrinkFlowError 停机、先关闭弹窗、透明回退全 4 槽 OCR 后改舍弃真实槽 3「初星水」！
        opened_positions = []
        cancel_calls = []
        fake_log = _FakeLogger()
        bar_frame = object()
        true_bar = ["初星黒酢", "初星黒酢", "初星水", "初星黒酢"]

        def detail_handler(_c, pos):
            opened_positions.append(pos)
            slot_idx = DrinkAuto.BAR_SLOT_X.index(pos[0])
            return {"name": true_bar[slot_idx], "discard": [572, 923, 66, 27]}

        action, ctx, state = self._setup_real_discard_action(
            detail_handler=detail_handler,
            confirm_name_provider=lambda: "初星水",
            cancel_calls=cancel_calls,
        )
        wrong_slots = [
            _bar_slot(0, "初星黒酢"),
            _bar_slot(1, "初星黒酢"),
            _bar_slot(2, "初星水"),
            _bar_slot(3, "烏龍茶"),
        ]
        with patch.object(drink_vision, "identify_held_bar_drinks", return_value=wrong_slots, create=True) as mock_id, \
                hif_patch("_hif_drink_priority_names", return_value=["初星黒酢"]) as mock_prot, \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                hif_patch("logger", fake_log), \
                patch.multiple(
                    COMMON.time,
                    monotonic=lambda: state["clock"],
                    sleep=lambda sec: state.__setitem__("clock", state["clock"] + sec),
                ):
            ok = action._make_inventory_room(
                ctx, "ブーストエキス", ["初星黒酢", "ブーストエキス"], bar_image=bar_frame,
            )

        self.assertTrue(ok)
        self.assertEqual(mock_id.call_count, 1)
        mock_prot.assert_called_once_with(ctx, purchase_only=True, include_disabled=False)
        # 点开顺序：先尝试舍弃视觉槽 4 -> 失配取消 -> 全 4 槽 OCR (0,1,2,3) -> 真正舍弃槽 3「初星水」
        expected_opens = [
            (action.BAR_SLOT_X[3], action.BAR_SLOT_Y),
            *[(x, action.BAR_SLOT_Y) for x in action.BAR_SLOT_X],
            (action.BAR_SLOT_X[2], action.BAR_SLOT_Y),
        ]
        self.assertEqual(opened_positions, expected_opens)
        # 取消次数：1 次失配弹窗关闭 + 4 次全槽扫描关闭 = 5 次
        self.assertEqual(len(cancel_calls), 5)
        self.assertTrue(any("实测详情「初星黒酢」不符" in m for m in fake_log.warnings), fake_log.warnings)
        # 仅点击过 1 次「捨てる」(605, 936) 且对象是最终槽 3 的「初星水」，绝未对槽 4 点「捨てる」
        discard_btn_clicks = [p for p in state["clicks"] if p == (605, 936)]
        self.assertEqual(len(discard_btn_clicks), 1)

    def test_visual_mismatch_fallback_rechecks_cap_and_stops_on_second_mismatch(self):
        bar_frame = object()
        # 1) 失配回退全 4 槽 OCR 后发现待领「初星黒酢」实际已达持有上限 2/2 -> 直接拒领不舍弃
        ctx = NS(get_node_data=lambda _n: None, tasker=NS(stopping=False))
        action = DrinkAuto()
        true_bar = ["初星黒酢", "初星水", "初星水", "初星黒酢"]
        action._inventory_detail = lambda _c, pos: {
            "name": true_bar[DrinkAuto.BAR_SLOT_X.index(pos[0])],
            "discard": [572, 923, 66, 27],
        }
        action._cancel_inventory_detail = lambda _c: True
        action._click = lambda *_a, **_k: self.fail("回退复核达上限后不得点击捨てる")
        wrong_slots = [
            _bar_slot(0, "初星黒酢"),
            _bar_slot(1, "初星水"),
            _bar_slot(2, "初星水"),
            _bar_slot(3, "烏龍茶"),
        ]
        with patch.object(drink_vision, "identify_held_bar_drinks", return_value=wrong_slots, create=True), \
                hif_patch("_hif_drink_priority_names", return_value=[]):
            ok = action._make_inventory_room(
                ctx,
                "初星黒酢",
                ["初星黒酢"],
                max_counts={"初星黒酢": 2},
                bar_image=bar_frame,
            )
        self.assertFalse(ok)

        # 2) 二次（非视觉）复核若再遇名称漂移，绝不循环，走原有安全停止保护
        action2 = DrinkAuto()
        seq = iter([
            {"name": "初星黒酢", "discard": [572, 923, 66, 27]},  # 首次视觉槽 4 失配
            {"name": "初星黒酢", "discard": [572, 923, 66, 27]},  # 全槽 0
            {"name": "初星黒酢", "discard": [572, 923, 66, 27]},  # 全槽 1
            {"name": "初星水", "discard": [572, 923, 66, 27]},    # 全槽 2
            {"name": "初星黒酢", "discard": [572, 923, 66, 27]},  # 全槽 3
            {"name": "烏龍茶", "discard": [572, 923, 66, 27]},    # 二次舍弃槽 2 竟又漂移 -> 必停，不可循环
        ])
        action2._inventory_detail = lambda *_a: next(seq)
        action2._cancel_inventory_detail = lambda _c: True
        with patch.object(drink_vision, "identify_held_bar_drinks", return_value=wrong_slots, create=True), \
                hif_patch("_hif_drink_priority_names", return_value=["初星黒酢"]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                hif_patch("_hif_timeout", return_value=False) as mock_timeout:
            with self.assertRaises(PRODUCE.HifDrinkFlowError):
                action2._make_inventory_room(
                    ctx, "ブーストエキス", ["初星黒酢", "ブーストエキス"], bar_image=bar_frame,
                )
        mock_timeout.assert_called_once()

    def test_unoccupied_bar_slot_falls_back_to_traditional_4slot_ocr(self):
        bar_frame = object()
        opened_positions = []
        discarded = []
        ctx = NS(get_node_data=lambda _n: None, tasker=NS(stopping=False))
        action = DrinkAuto()
        held_iter = iter(["初星黒酢", "初星黒酢", "初星水", "烏龍茶"])
        action._inventory_detail = lambda _c, pos: opened_positions.append(pos) or {"name": next(held_iter)}
        action._cancel_inventory_detail = lambda _c: True
        action._discard_inventory_drink = lambda _c, pos, name, **_k: discarded.append((pos, name)) or True

        # 槽 4 occupied=False（画面/阈值异常，视觉未见满 4 瓶）-> 必须完整回退传统 4 槽 OCR
        partial_occupied = [
            _bar_slot(0, "初星黒酢", occupied=True, confident=True),
            _bar_slot(1, "初星黒酢", occupied=True, confident=True),
            _bar_slot(2, "初星水", occupied=True, confident=True),
            _bar_slot(3, None, occupied=False, confident=False, reason="empty_slot"),
        ]
        with patch.object(drink_vision, "identify_held_bar_drinks", return_value=partial_occupied, create=True), \
                hif_patch("_hif_drink_priority_names", return_value=["初星黒酢"]), \
                hif_patch("_hif_drink_max_counts", return_value=None):
            ok = action._make_inventory_room(
                ctx, "ブーストエキス", ["初星黒酢", "ブーストエキス"], bar_image=bar_frame,
            )

        self.assertTrue(ok)
        self.assertEqual(opened_positions, [(x, action.BAR_SLOT_Y) for x in action.BAR_SLOT_X])
        self.assertEqual(discarded, [((action.BAR_SLOT_X[3], action.BAR_SLOT_Y), "烏龍茶")])

    def test_visual_all_protected_or_incoming_at_cap_declines_with_zero_clicks(self):
        bar_frame = object()
        ctx = NS(get_node_data=lambda _n: None, tasker=NS(stopping=False))

        # 1) 待领饮料已达上限 -> 0 次弹窗点击直接拒领
        action_cap = DrinkAuto()
        action_cap._inventory_detail = lambda *_a: self.fail("视觉已确认达上限时不应点开详情")
        action_cap._discard_inventory_drink = lambda *_a, **_k: self.fail("不应舍弃")
        slots_cap = [
            _bar_slot(0, "初星黒酢"),
            _bar_slot(1, "初星黒酢"),
            _bar_slot(2, "初星水"),
            _bar_slot(3, "烏龍茶"),
        ]
        with patch.object(drink_vision, "identify_held_bar_drinks", return_value=slots_cap, create=True):
            self.assertFalse(
                action_cap._make_inventory_room(
                    ctx, "初星黒酢", ["初星黒酢"], max_counts={"初星黒酢": 2}, bar_image=bar_frame,
                )
            )

        # 2) 全 4 瓶均为购买保护 -> 0 次弹窗点击直接拒领
        action_prot = DrinkAuto()
        action_prot._inventory_detail = lambda *_a: self.fail("视觉已确认全保护时不应点开详情")
        action_prot._discard_inventory_drink = lambda *_a, **_k: self.fail("不应舍弃")
        slots_prot = [
            _bar_slot(0, "初星黒酢"),
            _bar_slot(1, "初星黒酢"),
            _bar_slot(2, "ブーストエキス"),
            _bar_slot(3, "ブーストエキス"),
        ]
        with patch.object(drink_vision, "identify_held_bar_drinks", return_value=slots_prot, create=True), \
                hif_patch("_hif_drink_priority_names", return_value=["初星黒酢", "ブーストエキス"]), \
                hif_patch("_hif_drink_max_counts", return_value=None):
            self.assertFalse(
                action_prot._make_inventory_room(
                    ctx, "初星湯", ["初星黒酢", "ブーストエキス", "初星湯"], bar_image=bar_frame,
                )
            )

    def test_bar_vision_missing_or_exception_degrades_cleanly(self):
        bar_frame = object()
        ctx = NS(get_node_data=lambda _n: None, tasker=NS(stopping=False))
        for case_name, patch_spec, img_arg in (
            ("missing_api", {"new": None}, bar_frame),
            ("exception", {"side_effect": RuntimeError("bar vision err")}, bar_frame),
            ("none_image", {"side_effect": AssertionError("bar_image=None 不应调视觉")}, None),
        ):
            with self.subTest(case=case_name):
                opened = []
                discarded = []
                act = DrinkAuto()
                held_iter = iter(["初星黒酢", "初星黒酢", "初星水", "烏龍茶"])
                act._inventory_detail = lambda _c, pos: opened.append(pos) or {"name": next(held_iter)}
                act._cancel_inventory_detail = lambda _c: True
                act._discard_inventory_drink = lambda _c, pos, name, **_k: discarded.append((pos, name)) or True
                with patch.object(drink_vision, "identify_held_bar_drinks", create=True, **patch_spec), \
                        hif_patch("_hif_drink_priority_names", return_value=["初星黒酢"]), \
                        hif_patch("_hif_drink_max_counts", return_value=None):
                    self.assertTrue(
                        act._make_inventory_room(
                            ctx, "ブーストエキス", ["初星黒酢", "ブーストエキス"], bar_image=img_arg,
                        )
                    )
                self.assertEqual(len(opened), 4)
                self.assertEqual(discarded, [((act.BAR_SLOT_X[3], act.BAR_SLOT_Y), "烏龍茶")])

    def test_end_to_end_full_bar_receive_combines_both_optimizations(self):
        first_frame = object()
        clicks: list[tuple[int, int]] = []
        opened_bar = []
        ctx = _make_receive_context(lambda: first_frame, clicks)
        action = DrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 4)
        # 仅需 2 次供给名称 OCR：1) 确认选中「ブーストエキス」；2) 舍弃后复选确认「ブーストエキス」
        supply_ocr = iter(["ブーストエキス", "ブーストエキス"])
        action._read_supply_drink_ocr = lambda *_a: next(supply_ocr)
        action._inventory_detail = lambda _c, pos: opened_bar.append(pos) or {
            "name": "烏龍茶",
            "discard": [572, 923, 66, 27],
        }
        action._cancel_inventory_detail = lambda _c: self.fail("全 4 槽视觉命中且核对一致，不应调用取消")
        state = {"clock": 10.0, "discarded": False}
        orig_click = action._click

        def tracked_click(c, pos, delay=None):
            orig_click(c, pos, delay=delay)
            if pos == (523, 1160):
                state["discarded"] = True

        action._click = tracked_click
        action._inventory_popup_results = lambda *_a: [] if state["discarded"] else _confirm_popup("烏龍茶")
        action._bar_filled_count = lambda _img: 3 if state["discarded"] else 4
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        supply_slots = [
            _supply_slot(0, "初星水"),
            _supply_slot(1, "ブーストエキス"),
            _supply_slot(2, "烏龍茶"),
        ]
        bar_slots = [
            _bar_slot(0, "初星黒酢"),
            _bar_slot(1, "初星黒酢"),
            _bar_slot(2, "初星水"),
            _bar_slot(3, "烏龍茶"),
        ]
        with patch.object(drink_vision, "identify_supply_drink_slots", return_value=supply_slots, create=True), \
                patch.object(drink_vision, "identify_held_bar_drinks", return_value=bar_slots, create=True), \
                hif_patch("_hif_drink_priority_names", side_effect=[["初星黒酢", "ブーストエキス"], [], ["初星黒酢"]]), \
                hif_patch("_hif_drink_max_counts", return_value=None), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.multiple(
                    COMMON.time,
                    monotonic=lambda: state["clock"],
                    sleep=lambda sec: state.__setitem__("clock", state["clock"] + sec),
                ):
            self.assertTrue(action.run(ctx, None))

        # 左下栏仅点开 1 次槽 4 舍弃；供给仅确认 1 次 + 舍弃后复选 1 次 + 点受け取る 1 次
        self.assertEqual(opened_bar, [(action.BAR_SLOT_X[3], action.BAR_SLOT_Y)])
        self.assertEqual(
            clicks,
            [
                action.SUPPLY_DRINK_SLOTS[1],  # 确认目标「ブーストエキス」
                (605, 936),                    # 点「捨てる」
                (523, 1160),                   # 点「はい」
                action.SUPPLY_DRINK_SLOTS[1],  # 舍弃后复选「ブーストエキス」
                (360, 1090),                   # 点「受け取る」
            ],
        )


class TestDrinkReceiveOptHygiene(unittest.TestCase):
    def test_line_width_144_and_no_drive_letters(self):
        drive_re = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
        for path in (
            ROOT / "extensions" / "hif" / "agent" / "hif" / "action" / "drinks.py",
            Path(__file__).resolve(),
        ):
            for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                self.assertLessEqual(len(line), 144, f"{path.name}:{idx} 超过 144 字符")
                self.assertIsNone(drive_re.search(line), f"{path.name}:{idx} 不得含盘符字面量")


if __name__ == "__main__":
    unittest.main()
