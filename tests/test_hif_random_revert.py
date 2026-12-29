"""HIF 避卡安全点击 (120, 320)、随机强化/换卡右上角「戻す」撤回与授业换卡 20s 护栏全覆盖单测。"""
from __future__ import annotations

import contextlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_hif_mid_events import (  # noqa: E402
    COMMON,
    MID,
    PRODUCE,
    RECO,
    _MODS,
    _make_base_frame,
    _ocr_match_entries,
)

DECK = _MODS["deck"]
ENTRY = _MODS["entry_recovery"]


@contextlib.contextmanager
def _virtual_clock(start: float = 100.0):
    now = [float(start)]

    def fake_monotonic():
        return now[0]

    def fake_sleep(seconds):
        now[0] += max(0.0, float(seconds))

    with (
        patch.object(COMMON.time, "monotonic", side_effect=fake_monotonic),
        patch.object(COMMON.time, "sleep", side_effect=fake_sleep),
        patch.object(MID.time, "monotonic", side_effect=fake_monotonic),
        patch.object(DECK.time, "monotonic", side_effect=fake_monotonic),
        patch.object(ENTRY.time, "monotonic", side_effect=fake_monotonic),
    ):
        yield now


def _make_context(*, screencap_fn, run_rec_fn, clicks: list, stopping_ref=None, prof_hit: int = 2):
    def post_click(x, y):
        clicks.append((x, y))
        return NS(wait=lambda: NS(succeeded=True))

    def post_screencap():
        return NS(wait=lambda: NS(get=screencap_fn))

    class _Tasker:
        @property
        def stopping(self):
            return bool(stopping_ref[0]) if stopping_ref is not None else False

        controller = NS(post_click=post_click, post_screencap=post_screencap)

    def get_node_data(name):
        if name == MID.PROFESSION_NODE:
            return {"max_hit": prof_hit}
        return {}

    return NS(tasker=_Tasker(), run_recognition=run_rec_fn, get_node_data=get_node_data)


def _view_with_schedule(**schedule_fields) -> dict:
    return {"schedule": dict(schedule_fields)}


class RandomRevertPipelineContractTest(unittest.TestCase):
    def test_hif_json_nodes_use_unified_dismiss_action_with_date_on_error_and_leaf_contract(self):
        hif = json.loads((CONTENT_ROOT / "resource/base/pipeline/HIF.json").read_text(encoding="utf-8"))
        for node_name, expected_reco in (
            ("ProduceHIF__ProduceHIFMidOverlayTap", "ProduceHIF__ProduceHIFMidOverlayTapAuto"),
            ("ProduceHIF__ProduceChangeResult", "ProduceHIF__ProduceChangeResultAuto"),
        ):
            with self.subTest(node=node_name):
                node = hif[node_name]
                self.assertEqual(node["on_error"], ["ProduceHIF__DateRequested"])
                self.assertNotIn("next", node)
                self.assertEqual(node["recognition"]["type"], "Custom")
                self.assertEqual(node["recognition"]["param"]["custom_recognition"], expected_reco)
                self.assertEqual(node["action"]["type"], "Custom")
                self.assertEqual(
                    node["action"]["param"]["custom_action"],
                    "ProduceHIF__ProduceHIFCardOverlayDismissAuto",
                )
        self.assertIs(
            PRODUCE.ProduceHIF__ProduceHIFCardOverlayDismissAuto,
            MID.ProduceHIF__ProduceHIFCardOverlayDismissAuto,
        )


class MidOverlayRevertRecognitionTest(unittest.TestCase):
    def setUp(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def tearDown(self):
        RECO.ProduceHIF__ProduceHIFFinalRatingFlagAuto._stable = 0

    def test_mid_overlay_hits_reverted_text_with_safe_box_and_keeps_bottom_left_guard_isolated(self):
        reco = RECO.ProduceHIF__ProduceHIFMidOverlayTapAuto()
        frame = _make_base_frame()
        self.assertEqual(reco.SAFE_TAP_BOX, [120, 320, 1, 1])

        # 1) 撤回后文案「を戻しました」命中并返回 [120, 320, 1, 1]
        for text in ("成就の強化を戻しました", "魅惑のパフォーマンスのチェンジを戻しました"):
            with self.subTest(text=text):
                entries = [(text, [119, 975, 420, 42], 0.97)]
                ctx = NS(
                    run_recognition=lambda _node, _img, pipeline_override=None, e=entries: _ocr_match_entries(
                        e,
                        pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                        pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
                    )
                )
                res = reco.analyze(ctx, NS(image=frame))
                self.assertEqual(res.box, [120, 320, 1, 1])

        # 2) 右上角「戻す」[540, 452, 57, 34] 不在底左禁区 [40, 1040, 340, 180] 内，允许放行交给动作撤回
        top_right_entries = [
            ("成就を強化しました", [119, 975, 340, 40], 0.97),
            ("戻す", [540, 452, 57, 34], 0.98),
        ]
        ctx_top_right = NS(
            run_recognition=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                top_right_entries,
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
            )
        )
        self.assertEqual(reco.analyze(ctx_top_right, NS(image=frame)).box, [120, 320, 1, 1])

        # 3) 底左禁区「戻す」[120, 1120, 90, 40] 仍严格排斥
        bottom_left_entries = [
            ("成就を強化しました", [119, 975, 340, 40], 0.97),
            ("戻す", [120, 1120, 90, 40], 0.98),
        ]
        ctx_bottom_left = NS(
            run_recognition=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                bottom_left_entries,
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"],
            )
        )
        self.assertIsNone(reco.analyze(ctx_bottom_left, NS(image=frame)).box)

        # 4) 空扫帧仍走单次合并 BOTTOM_OVERLAY_ROI（零 OCR 增量）
        seen_rois = []

        def miss_rec(_node, _img, pipeline_override=None):
            seen_rois.append(list(pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"]))
            return NS(hit=False, filtered_results=[])

        self.assertIsNone(reco.analyze(NS(run_recognition=miss_rec), NS(image=frame)).box)
        self.assertEqual(
            seen_rois,
            [
                [80, 320, 560, 170],
                [60, 900, 600, 325],
                list(reco.DIALOGUE_SPEAKER_ROI),
            ],
        )


class ActiveExchangeGuardTest(unittest.TestCase):
    def setUp(self):
        DECK.ProduceHIF__ProduceHIFExchangeAuto._clear_active_exchange_guard()
        DECK.ProduceHIF__ProduceHIFCardSwapAuto.reset_delete_card_state()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        DECK.ProduceHIF__ProduceHIFExchangeAuto._clear_active_exchange_guard()
        DECK.ProduceHIF__ProduceHIFCardSwapAuto.reset_delete_card_state()
        PRODUCE._hif_recovery.reset(None)

    def test_guard_task_id_isolation_zero_bool_none_and_ttl(self):
        cls = DECK.ProduceHIF__ProduceHIFExchangeAuto
        self.assertEqual(cls.ACTIVE_EXCHANGE_GUARD_SECONDS, 20.0)
        with _virtual_clock(100.0) as clock:
            # 1) task_id=0 精确支持，bool/None 严格拒绝
            cls._arm_active_exchange_guard(0)
            self.assertTrue(cls.is_active_exchange_guard_active(0))
            self.assertFalse(cls.is_active_exchange_guard_active(False))
            self.assertFalse(cls.is_active_exchange_guard_active(True))
            self.assertFalse(cls.is_active_exchange_guard_active(None))
            self.assertFalse(cls.is_active_exchange_guard_active(1))

            # 2) 20s TTL 到期后失效
            clock[0] = 119.9
            self.assertTrue(cls.is_active_exchange_guard_active(0))
            clock[0] = 120.0
            self.assertFalse(cls.is_active_exchange_guard_active(0))

            # 3) _arm_active_exchange_guard 拒绝 bool/None，不覆盖已有护栏
            cls._arm_active_exchange_guard(77)
            cls._arm_active_exchange_guard(False)
            cls._arm_active_exchange_guard(True)
            self.assertTrue(cls.is_active_exchange_guard_active(77))
            self.assertFalse(cls.is_active_exchange_guard_active(False))
            self.assertFalse(cls.is_active_exchange_guard_active(True))

            # 4) _clear_active_exchange_guard 立即清空
            cls._clear_active_exchange_guard()
            self.assertFalse(cls.is_active_exchange_guard_active(77))

    def test_confirm_exchange_arms_guard_only_after_leaving_exchange_page(self):
        cls = DECK.ProduceHIF__ProduceHIFExchangeAuto
        action = cls()
        frame = _make_base_frame()
        clicks = []
        ctx = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            clicks=clicks,
        )

        # 1) _wait_exchange_closed 返回 True：成功打标护栏
        with _virtual_clock(200.0), \
                patch.object(action, "_click_text", return_value=True), \
                patch.object(action, "_wait_exchange_closed", return_value=True), \
                patch.object(DECK.ProduceHIF__ProduceHIFCardSwapAuto, "_tracked_swap_enabled", return_value=False):
            action._active_run_task_id = 42
            self.assertTrue(action._confirm_exchange(ctx, frame))
            self.assertTrue(cls.is_active_exchange_guard_active(42))
            self.assertFalse(cls.is_active_exchange_guard_active(43))

        # 2) 未能确认离开交换页（返回 False）：不得打标护栏
        cls._clear_active_exchange_guard()
        with _virtual_clock(300.0), \
                patch.object(action, "_click_text", return_value=True), \
                patch.object(action, "_wait_exchange_closed", return_value=False), \
                patch.object(COMMON, "_hif_observe_result", return_value=False), \
                patch.object(COMMON, "_hif_timeout", return_value=False):
            action._active_run_task_id = 42
            self.assertFalse(action._confirm_exchange(ctx, frame))
            self.assertFalse(cls.is_active_exchange_guard_active(42))

    def test_date_recover_clears_active_exchange_guard(self):
        cls = DECK.ProduceHIF__ProduceHIFExchangeAuto
        login_nodes = json.loads(
            (COMMON.hif_resource_root() / "pipeline/HIFDateLogin.json").read_text(encoding="utf-8")
        )
        scene = ["date"]

        def recognize(name, image):
            hits = {
                "date": {"ProduceHIF__DateChanged"},
                "title": {"ProduceHIF__DateTitle", "ProduceHIF__ClickCenter"},
                "home": {"ProduceHIF__ProduceHomeFlag", "ProduceHIF__ProduceContinue"},
                "choose": {"ProduceHIF__ProduceChooseContinue"},
            }
            return NS(hit=name in hits.get(image, set()), box=[230, 1115, 265, 90])

        def act(name, _box):
            scene[0] = {
                "ProduceHIF__DateChanged": "title",
                "ProduceHIF__ClickCenter": "home",
                "ProduceHIF__ProduceContinue": "choose",
                "ProduceHIF__ProduceChooseContinue": "battle",
            }[name]
            return NS(success=True)

        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: scene[0]))),
            ),
            run_recognition=recognize,
            run_action=act,
            get_node_data=login_nodes.get,
        )
        argv = NS(node_name="ProduceHIF__DateRecover", task_detail=NS(task_id=17))

        with _virtual_clock(500.0):
            cls._arm_active_exchange_guard(17)
            self.assertTrue(cls.is_active_exchange_guard_active(17))
            with (
                patch.object(COMMON, "_hif_network_dialog_possible", side_effect=lambda img: img == "date"),
                patch.object(
                    COMMON,
                    "_hif_safe_scene",
                    side_effect=lambda _ctx, img, **_kw: "ProduceHIF__ProduceHIFCardsFlag" if img == "battle" else None,
                ),
            ):
                self.assertTrue(ENTRY.ProduceHIF__DateRecoverAuto().run(context, argv))
            self.assertFalse(cls.is_active_exchange_guard_active(17))


class CardOverlayDismissAutoTest(unittest.TestCase):
    def setUp(self):
        DECK.ProduceHIF__ProduceHIFExchangeAuto._clear_active_exchange_guard()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        DECK.ProduceHIF__ProduceHIFExchangeAuto._clear_active_exchange_guard()
        PRODUCE._hif_recovery.reset(None)

    def test_switches_off_fast_path_zero_ocr_and_zero_screencap(self):
        action = MID.ProduceHIF__ProduceHIFCardOverlayDismissAuto()
        for node_name in (
            "ProduceHIF__ProduceHIFMidOverlayTap",
            "ProduceHIF__ProduceChangeResult",
            "ProduceHIF__OtherNode",
        ):
            with self.subTest(node_name=node_name):
                clicks = []
                ocr_calls = []
                screencaps = []
                ctx = _make_context(
                    screencap_fn=lambda: screencaps.append(1) or _make_base_frame(),
                    run_rec_fn=lambda node, _img, pipeline_override=None: ocr_calls.append(node) or NS(hit=False),
                    clicks=clicks,
                )
                argv = NS(node_name=node_name, task_detail=NS(task_id=10))
                with _virtual_clock(), patch.object(
                    COMMON,
                    "_safe_profession_view",
                    return_value=_view_with_schedule(),
                ):
                    self.assertTrue(action.run(ctx, argv))
                self.assertEqual(clicks, [(120, 320)])
                self.assertEqual(ocr_calls, [])
                self.assertEqual(screencaps, [])

    def test_random_upgrade_on_with_top_right_revert_clicks_revert_then_safe_dismiss(self):
        action = MID.ProduceHIF__ProduceHIFCardOverlayDismissAuto()
        frame = _make_base_frame()
        clicks = []
        state = {"reverted": False}

        def run_rec(_node, _img, pipeline_override=None):
            param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            entries = (
                [("成就の強化を戻しました", [119, 975, 400, 38], 0.98)]
                if state["reverted"]
                else [
                    ("成就を強化しました", [119, 975, 340, 38], 0.97),
                    ("戻す", [540, 452, 57, 34], 0.96),
                ]
            )
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def post_click(x, y):
            clicks.append((x, y))
            if (x, y) == (568, 469):
                state["reverted"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = post_click
        argv = NS(node_name="ProduceHIF__ProduceHIFMidOverlayTap", task_detail=NS(task_id=11))

        with _virtual_clock(), patch.object(
            COMMON,
            "_safe_profession_view",
            return_value=_view_with_schedule(revert_random_upgrade=True),
        ):
            self.assertTrue(action.run(ctx, argv))
        self.assertEqual(clicks, [(568, 469), (120, 320)])

    def test_random_upgrade_on_ignores_non_upgrade_and_already_reverted_and_sp_passive(self):
        action = MID.ProduceHIF__ProduceHIFCardOverlayDismissAuto()
        frame = _make_base_frame()

        cases = [
            # SP 公开课被动强化：有「を強化しました」但无右上角「戻す」
            ("sp_passive", [("成就を強化しました", [119, 975, 340, 38], 0.97)]),
            # 置信度低于 0.8 的右上角伪命中
            (
                "low_score_revert",
                [
                    ("成就を強化しました", [119, 975, 340, 38], 0.97),
                    ("戻す", [540, 452, 57, 34], 0.72),
                ],
            ),
            # 已撤回后的「を戻しました」浮层：绝不检查右上角
            (
                "already_reverted",
                [
                    ("成就の強化を戻しました", [119, 975, 400, 38], 0.98),
                    ("戻す", [540, 452, 57, 34], 0.98),
                ],
            ),
            # 非强化浮层（获得卡）：绝不检查右上角
            (
                "acquire_overlay",
                [
                    ("ハッピー♪を獲得しました", [140, 960, 420, 46], 0.97),
                    ("戻す", [540, 452, 57, 34], 0.98),
                ],
            ),
        ]
        for label, entries in cases:
            with self.subTest(case=label):
                clicks = []
                seen_rois = []

                def run_rec(_node, _img, pipeline_override=None, e=entries):
                    param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                    seen_rois.append(list(param["roi"]))
                    return _ocr_match_entries(e, param["roi"], param.get("expected"))

                ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks)
                argv = NS(node_name="ProduceHIF__ProduceHIFMidOverlayTap", task_detail=NS(task_id=12))
                with _virtual_clock(), patch.object(
                    COMMON,
                    "_safe_profession_view",
                    return_value=_view_with_schedule(revert_random_upgrade=True),
                ):
                    self.assertTrue(action.run(ctx, argv))
                self.assertEqual(clicks, [(120, 320)])
                if label in ("already_reverted", "acquire_overlay"):
                    self.assertNotIn(action.CARD_OVERLAY_REVERT_ROI, seen_rois)

    def test_random_change_on_without_guard_reverts_and_with_active_guard_suppresses(self):
        action = MID.ProduceHIF__ProduceHIFCardOverlayDismissAuto()
        frame = _make_base_frame()

        # 1) 无主动换卡护栏 + 有右上角「戻す」-> 点击撤回再点 (120, 320)
        clicks = []
        reverted = [False]

        def run_rec(_node, _img, pipeline_override=None):
            param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            entries = (
                [("基本のチェンジを戻しました", [120, 975, 420, 38], 0.97)]
                if reverted[0]
                else [
                    ("基本を魅惑のパフォーマンスにチェンジしました", [120, 975, 460, 42], 0.97),
                    ("戻す", [540, 452, 57, 34], 0.95),
                ]
            )
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def post_click(x, y):
            clicks.append((x, y))
            if (x, y) == (568, 469):
                reverted[0] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = post_click
        argv = NS(node_name="ProduceHIF__ProduceChangeResult", task_detail=NS(task_id=20))

        with _virtual_clock(100.0), patch.object(
            COMMON,
            "_safe_profession_view",
            return_value=_view_with_schedule(revert_random_change=True),
        ):
            self.assertTrue(action.run(ctx, argv))
        self.assertEqual(clicks, [(568, 469), (120, 320)])

        # 2) 授业主动换卡 20s 护栏内（含 task_id=0）：强制抑制绝不撤回，且零额外 OCR / 截屏
        for tid in (0, 20):
            with self.subTest(task_id=tid):
                guard_clicks = []
                guard_ocr = []
                guard_caps = []
                guard_ctx = _make_context(
                    screencap_fn=lambda: guard_caps.append(1) or frame,
                    run_rec_fn=lambda node, *_a, **_k: guard_ocr.append(node) or NS(hit=False),
                    clicks=guard_clicks,
                )
                guard_argv = NS(node_name="ProduceHIF__ProduceChangeResult", task_detail=NS(task_id=tid))
                with _virtual_clock(200.0), patch.object(
                    COMMON,
                    "_safe_profession_view",
                    return_value=_view_with_schedule(revert_random_change=True),
                ):
                    DECK.ProduceHIF__ProduceHIFExchangeAuto._arm_active_exchange_guard(tid)
                    self.assertTrue(action.run(guard_ctx, guard_argv))
                self.assertEqual(guard_clicks, [(120, 320)])
                self.assertEqual(guard_ocr, [])
                self.assertEqual(guard_caps, [])

        # 3) 普通换卡无右上角「戻す」-> 直接点 (120, 320)
        DECK.ProduceHIF__ProduceHIFExchangeAuto._clear_active_exchange_guard()
        no_revert_clicks = []
        ctx_plain = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                [("基本を魅惑のパフォーマンスにチェンジしました", [120, 975, 460, 42], 0.97)],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"].get("expected"),
            ),
            clicks=no_revert_clicks,
        )
        with _virtual_clock(300.0), patch.object(
            COMMON,
            "_safe_profession_view",
            return_value=_view_with_schedule(revert_random_change=True),
        ):
            self.assertTrue(action.run(ctx_plain, argv))
        self.assertEqual(no_revert_clicks, [(120, 320)])

    def test_swallowed_first_revert_click_retries_once_after_1_2s_and_bounded_timeout(self):
        action = MID.ProduceHIF__ProduceHIFCardOverlayDismissAuto()
        frame = _make_base_frame()

        # 1) 首击被吞，1.2s 后补点 1 次生效 -> 随后点 (120, 320) 离场
        clicks = []
        revert_taps = [0]

        def run_rec(_node, _img, pipeline_override=None):
            param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            entries = (
                [("成就の強化を戻しました", [119, 975, 400, 38], 0.98)]
                if revert_taps[0] >= 2
                else [
                    ("成就を強化しました", [119, 975, 340, 38], 0.97),
                    ("戻す", [540, 452, 57, 34], 0.96),
                ]
            )
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def post_click(x, y):
            clicks.append((x, y))
            if (x, y) == (568, 469):
                revert_taps[0] += 1
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = post_click
        argv = NS(node_name="ProduceHIF__ProduceHIFMidOverlayTap", task_detail=NS(task_id=30))

        with _virtual_clock(100.0) as clock, patch.object(
            COMMON,
            "_safe_profession_view",
            return_value=_view_with_schedule(revert_random_upgrade=True),
        ):
            self.assertTrue(action.run(ctx, argv))
            # 首击 delay=0.5s + 轮询 1.2s 触发补点 + 补点 delay=0.5s + 离场 delay=0.4s = 2.6s
            self.assertGreaterEqual(clock[0], 102.5)
            self.assertLessEqual(clock[0], 103.5)
        self.assertEqual(clicks, [(568, 469), (568, 469), (120, 320)])

        # 2) 补点后仍无变化 -> 2.5s 有界超时安全返回 True，至多点 2 次戻す，不盲点 (120, 320)
        stuck_clicks = []
        stuck_entries = [
            ("成就を強化しました", [119, 975, 340, 38], 0.97),
            ("戻す", [540, 452, 57, 34], 0.96),
        ]
        ctx_stuck = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda _node, _img, pipeline_override=None: _ocr_match_entries(
                stuck_entries,
                pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"],
                pipeline_override["ProduceHIF__ProduceRecognitionScore"].get("expected"),
            ),
            clicks=stuck_clicks,
        )
        with _virtual_clock(200.0) as clock, patch.object(
            COMMON,
            "_safe_profession_view",
            return_value=_view_with_schedule(revert_random_upgrade=True),
        ):
            self.assertTrue(action.run(ctx_stuck, argv))
            self.assertGreaterEqual(clock[0], 202.9)
            self.assertLessEqual(clock[0], 203.6)
        self.assertEqual(stuck_clicks, [(568, 469), (568, 469)])

    def test_revert_detects_reverted_text_even_while_top_right_button_fading_and_honors_stop(self):
        action = MID.ProduceHIF__ProduceHIFCardOverlayDismissAuto()
        frame = _make_base_frame()

        # 1) 右上角戻す残留淡出帧时底部已见「を戻しました」-> 立即点 (120, 320) 离场
        clicks = []
        fading_stage = [0]

        def run_rec(_node, _img, pipeline_override=None):
            param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            entries = (
                [
                    ("成就の強化を戻しました", [119, 975, 400, 38], 0.98),
                    ("戻す", [540, 452, 57, 34], 0.90),
                ]
                if fading_stage[0] >= 1
                else [
                    ("成就を強化しました", [119, 975, 340, 38], 0.97),
                    ("戻す", [540, 452, 57, 34], 0.96),
                ]
            )
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        def post_click(x, y):
            clicks.append((x, y))
            if (x, y) == (568, 469):
                fading_stage[0] = 1
            return NS(wait=lambda: NS(succeeded=True))

        ctx = _make_context(screencap_fn=lambda: frame, run_rec_fn=run_rec, clicks=clicks)
        ctx.tasker.controller.post_click = post_click
        argv = NS(node_name="ProduceHIF__ProduceHIFMidOverlayTap", task_detail=NS(task_id=40))

        with _virtual_clock(100.0), patch.object(
            COMMON,
            "_safe_profession_view",
            return_value=_view_with_schedule(revert_random_upgrade=True),
        ):
            self.assertTrue(action.run(ctx, argv))
        self.assertEqual(clicks, [(568, 469), (120, 320)])

        # 2) 任务停止请求立即返回 False 且零点击
        stop_clicks = []
        stop_ctx = _make_context(
            screencap_fn=lambda: frame,
            run_rec_fn=lambda *_a, **_k: NS(hit=False),
            clicks=stop_clicks,
            stopping_ref=[True],
        )
        with _virtual_clock():
            self.assertFalse(action.run(stop_ctx, argv))
        self.assertEqual(stop_clicks, [])


if __name__ == "__main__":
    unittest.main()
