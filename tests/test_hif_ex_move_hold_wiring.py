"""Wave 3 切片 G 回归单测：移动/保留页抗惯性滚动、square_outline_boxes 补框与本領発揮+ n/2 双帧计数确认接线。"""
from __future__ import annotations

import pathlib
import sys
import types
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
TESTS_DIR = pathlib.Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from extensions.hif import battle_vision as bv  # noqa: E402
from tests.test_hif_behavior import (  # noqa: E402
    COMMON as STUB_COMMON,
    PRODUCE as STUB_PRODUCE,
    STUB_MODULES,
    load_action_package,
)

# 真实 numpy + cv2 加载动作包，端到端验证实图橙框检测、四边物理轮廓补框与按钮 OCR 接线。
_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_REAL_PKG, _REAL_MODS = load_action_package(_REAL_CV_STUBS)
REAL_COMMON = _REAL_MODS["common"]
REAL_PRODUCE = _REAL_MODS["produce"]

CHOOSE = "ProduceHIF__ProduceRecognitionChooseMoveCards"
MOVE = "ProduceHIF__ProduceMoveCards"
OCR_SCORE = "ProduceHIF__ProduceRecognitionScore"


def _draw_move_card(
    frame: np.ndarray,
    cx: int,
    cy: int,
    *,
    size: int = 132,
    border_bgr: tuple[int, int, int] = (70, 70, 70),
    fill_bgr: tuple[int, int, int] = (115, 120, 130),
    selected: bool = False,
) -> list[int]:
    """在 720×1280 浅灰移动页帧上绘制方形卡格（可选四角橙色选中框）。"""
    x = cx - size // 2
    y = cy - size // 2
    bg = tuple(int(v) for v in frame[max(0, y - 4), max(0, x - 4)])
    frame[y : y + size, x : x + size] = border_bgr
    frame[y + 3 : y + size - 3, x + 3 : x + size - 3] = fill_bgr
    c = 10
    frame[y : y + c, x : x + c] = bg
    frame[y : y + c, x + size - c : x + size] = bg
    frame[y + size - c : y + size, x : x + c] = bg
    frame[y + size - c : y + size, x + size - c : x + size] = bg
    if selected:
        corner = REAL_PRODUCE.ProduceHIF__ProduceCardsAuto.MOVE_FRAME_CORNER
        for dx in (-corner, corner):
            for dy in (-corner, corner):
                frame[cy + dy - 9 : cy + dy + 9, cx + dx - 9 : cx + dx + 9] = (40, 140, 255)
    return [x, y, size, size]


def _make_move_panel_frame() -> np.ndarray:
    """构造带浅灰详情探测带的 720×1280 低版式移动页底图。"""
    return np.full((1280, 720, 3), 232, dtype=np.uint8)


class MoveSwipeEndHoldWiringTest(unittest.TestCase):
    def test_move_swipe_forwards_end_hold_350_both_directions(self):
        action = REAL_PRODUCE.ProduceHIF__ProduceCardsAuto()
        context = NS(tasker=NS(stopping=False, controller=NS()))
        recorded = []
        with patch.object(
            REAL_COMMON,
            "swipe_running",
            side_effect=lambda *args, **kwargs: recorded.append((args, kwargs)) or True,
        ):
            self.assertTrue(action._move_swipe(context, 1))
            self.assertTrue(action._move_swipe(context, -1))

        self.assertEqual(len(recorded), 2)
        down_args, down_kw = recorded[0]
        up_args, up_kw = recorded[1]
        self.assertEqual(down_args, (context, 360, 1000, 360, 860, 1000))
        self.assertEqual(down_kw.get("end_hold"), 350)
        self.assertEqual(up_args, (context, 360, 860, 360, 1000, 1000))
        self.assertEqual(up_kw.get("end_hold"), 350)

    def test_move_swipe_direct_action_and_stub_fallback_and_stopping(self):
        action = REAL_PRODUCE.ProduceHIF__ProduceCardsAuto()

        # 1) 具备 run_action_direct 时直接下发 end_hold=[350]，不重放 post_swipe
        direct_calls = []
        fallback_calls = []
        ctx_direct = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_swipe=lambda *a: fallback_calls.append(a) or NS(wait=lambda: NS(succeeded=True))),
            ),
            run_action_direct=lambda action_type, param: direct_calls.append((action_type, param)) or NS(success=True),
        )
        self.assertTrue(action._move_swipe(ctx_direct, 1))
        self.assertEqual(len(direct_calls), 1)
        self.assertEqual(direct_calls[0][0], "Swipe")
        self.assertEqual(direct_calls[0][1].end_hold, [350])
        self.assertEqual(direct_calls[0][1].duration, [1000])
        self.assertEqual(direct_calls[0][1].begin, [360, 1000, 1, 1])
        self.assertEqual(direct_calls[0][1].end, [[360, 860, 1, 1]])
        self.assertEqual(fallback_calls, [])

        # 2) 旧测试桩无 run_action_direct 时平稳回退 post_swipe
        stub_swipes = []
        ctx_stub = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_swipe=lambda *a: stub_swipes.append(a) or NS(wait=lambda: NS(succeeded=True))),
            )
        )
        self.assertTrue(action._move_swipe(ctx_stub, -1))
        self.assertEqual(stub_swipes, [(360, 860, 360, 1000, 1000)])

        # 3) stopping=True 时立刻返回 False 且不触发滑动
        ctx_stop = NS(
            tasker=NS(stopping=True, controller=NS(post_swipe=lambda *a: self.fail("should not swipe when stopping"))),
            run_action_direct=lambda *_a: self.fail("should not run_action_direct when stopping"),
        )
        self.assertFalse(action._move_swipe(ctx_stop, 1))

    def test_move_scroll_and_recover_top_inherit_end_hold_350(self):
        action = REAL_PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._move_offset = 0
        frame = _make_move_panel_frame()
        direct_calls = []
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame))),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=False),
            run_action_direct=lambda action_type, param: direct_calls.append((action_type, param)) or NS(success=True),
        )
        action._move_settled_image = lambda _ctx: frame
        with patch.object(REAL_COMMON, "_hif_list_scroll_shift", return_value=None), \
                patch.object(REAL_COMMON, "_hif_list_still", return_value=True):
            self.assertIsNone(action._move_scroll(ctx, 1))
        # 第 1 次向下滑动 + 第 2 次 _move_recover_top 向上滑动均应透传 end_hold=[350]
        self.assertEqual(len(direct_calls), 2)
        self.assertEqual(direct_calls[0][1].end_hold, [350])
        self.assertEqual(direct_calls[1][1].end_hold, [350])
        self.assertEqual(direct_calls[0][1].begin, [360, 1000, 1, 1])
        self.assertEqual(direct_calls[1][1].begin, [360, 860, 1, 1])
        self.assertEqual(action._move_offset, 0)


class MoveScanSquareOutlineWiringTest(unittest.TestCase):
    def _make_scan_action(self, frame, names, *, use_stub_pkg: bool = False):
        prod = STUB_PRODUCE if use_stub_pkg else REAL_PRODUCE
        action = prod.ProduceHIF__ProduceCardsAuto()
        action._move_low_layout = True
        action._move_offset = 0
        clicks = []
        controller = NS(
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: None),
            post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
        )
        context = NS(
            tasker=NS(stopping=False, controller=controller),
            run_recognition=lambda name, *_a, **_k: NS(hit=name == CHOOSE),
        )
        action._move_scroll = lambda _ctx, _dir: 0
        action._read_move_title_stable = lambda _ctx: names.get(clicks[-1], names.get("_default", "存在感+"))
        return action, context, clicks

    def test_scan_rescues_low_texture_leftmost_column_via_square_outline_boxes(self):
        # 两行满 4 列：第 2 行最左列 (139, 716) 与上行末格同名且无橙框，真实帧上具备物理四边轮廓且同行右侧 3 列有卡。
        frame = _make_move_panel_frame()
        for cx in REAL_PRODUCE.ProduceHIF__ProduceCardsAuto.MOVE_COLUMN_X:
            _draw_move_card(frame, cx, 569, selected=True)
        _draw_move_card(frame, 139, 716, border_bgr=(90, 90, 90), fill_bgr=(110, 110, 110), selected=False)
        for cx in (286, 433, 580):
            _draw_move_card(frame, cx, 716, selected=False)

        names = {
            (139, 569): "基本+",
            (286, 569): "アピール+",
            (433, 569): "ポーズ+",
            (580, 569): "存在感+",
            (139, 716): "存在感+",
            (286, 716): "羽ばたけ！+",
            (433, 716): "わたしは、風！+",
            (580, 716): "覚悟+",
        }
        action, context, clicks = self._make_scan_action(frame, names)
        seen = []
        spy_calls = []
        real_outline = bv.square_outline_boxes

        def spy_outline(image, anchors, **kwargs):
            spy_calls.append((anchors, kwargs))
            return real_outline(image, anchors, **kwargs)

        with patch.object(bv, "square_outline_boxes", side_effect=spy_outline):
            ok = action._scan_move_cards(
                context,
                lambda title, loc: seen.append((title, loc[1])) or (title == "羽ばたけ！+"),
                "测试补框",
            )

        self.assertTrue(ok)
        # 最左列 (139, 716) 未被误判为空槽截断，已通过 square_outline_boxes 救回并继续扫到 (286, 716) 目标卡。
        self.assertIn(("存在感+", (139, 716)), seen)
        self.assertIn(("羽ばたけ！+", (286, 716)), seen)
        self.assertTrue(spy_calls)
        self.assertEqual(spy_calls[0][1].get("col_xs"), action.MOVE_COLUMN_X)

    def test_scan_rescues_leftmost_when_move_cell_empty_stubbed_true_on_ndarray(self):
        frame = _make_move_panel_frame()
        for cx in REAL_PRODUCE.ProduceHIF__ProduceCardsAuto.MOVE_COLUMN_X:
            _draw_move_card(frame, cx, 569, selected=False)
            _draw_move_card(frame, cx, 716, selected=False)

        names = {
            (139, 569): "基本+",
            (286, 569): "アピール+",
            (433, 569): "ポーズ+",
            (580, 569): "存在感+",
            (139, 716): "存在感+",
            (286, 716): "目標カード+",
        }
        action, context, _clicks = self._make_scan_action(frame, names)
        action._move_cell_empty = lambda _ctx, pos: pos == (139, 716)
        seen = []
        ok = action._scan_move_cards(
            context,
            lambda title, loc: seen.append((title, loc[1])) or (title == "目標カード+"),
            "测试桩补框",
        )
        self.assertTrue(ok)
        self.assertIn(("存在感+", (139, 716)), seen)
        self.assertIn(("目標カード+", (286, 716)), seen)

    def test_scan_rescues_mid_column_using_row_confirmed_anchors(self):
        # 同一行左侧 (139, 569) 已确认时，将已确认卡格作为 anchor 传入 square_outline_boxes 核验 (286, 569)。
        frame = _make_move_panel_frame()
        _draw_move_card(frame, 139, 569, selected=True)
        _draw_move_card(frame, 286, 569, border_bgr=(85, 85, 85), fill_bgr=(120, 120, 120), selected=False)
        _draw_move_card(frame, 433, 569, selected=False)

        names = {
            (139, 569): "存在感+",
            (286, 569): "存在感+",
            (433, 569): "羽ばたけ！+",
        }
        action, context, _clicks = self._make_scan_action(frame, names)
        seen = []
        captured_anchors = []
        real_outline = bv.square_outline_boxes

        def spy_outline(image, anchors, **kwargs):
            captured_anchors.append((anchors, kwargs))
            return real_outline(image, anchors, **kwargs)

        with patch.object(bv, "square_outline_boxes", side_effect=spy_outline):
            ok = action._scan_move_cards(
                context,
                lambda title, loc: seen.append((title, loc[1])) or (title == "羽ばたけ！+"),
                "测试同行锚点",
            )
        self.assertTrue(ok)
        self.assertEqual(seen, [("存在感+", (139, 569)), ("存在感+", (286, 569)), ("羽ばたけ！+", (433, 569))])
        self.assertEqual(len(captured_anchors), 1)
        anchors_arg, kw = captured_anchors[0]
        self.assertEqual(kw.get("col_xs"), action.MOVE_COLUMN_X)
        self.assertEqual(len(anchors_arg), 1)
        self.assertEqual(len(anchors_arg[0]), 4)

    def test_scan_never_invents_cards_on_true_empty_slots_or_trailing_empty_row(self):
        # 1) 末行仅有 (139, 569) 一张卡，右侧 3 列为空白底图 -> 点 (286, 569) 后立停，不造假卡
        frame_single = _make_move_panel_frame()
        _draw_move_card(frame_single, 139, 569, selected=True)
        names_single = {(139, 569): "スポットライト+", "_default": "スポットライト+"}
        action, context, clicks = self._make_scan_action(frame_single, names_single)
        seen = []
        self.assertTrue(action._scan_move_cards(context, lambda title, loc: (seen.append((title, loc[1])) or False), "末行单卡"))
        self.assertEqual(seen, [("スポットライト+", (139, 569))])
        self.assertEqual(clicks, [(139, 569), (286, 569)])

        # 2) 首行 4 卡、第 2 行全空 -> 扫到 (139, 716) 立即判空停止，绝不凭空造槽
        frame_empty_row = _make_move_panel_frame()
        for cx in REAL_PRODUCE.ProduceHIF__ProduceCardsAuto.MOVE_COLUMN_X:
            _draw_move_card(frame_empty_row, cx, 569, selected=True)
        names_4 = {
            (139, 569): "卡1+",
            (286, 569): "卡2+",
            (433, 569): "卡3+",
            (580, 569): "卡4+",
            "_default": "卡4+",
        }
        action2, context2, clicks2 = self._make_scan_action(frame_empty_row, names_4)
        seen2 = []
        self.assertTrue(action2._scan_move_cards(context2, lambda title, loc: (seen2.append((title, loc[1])) or False), "末行全空"))
        self.assertEqual(len(seen2), 4)
        self.assertEqual(clicks2[-1], (139, 716))

        # 3) 第 2 行仅最左列有孤立方框且无橙框（同行无其他已确认卡格）-> 遵循同行锚点约束，不绕过判空
        frame_lone_left = _make_move_panel_frame()
        for cx in REAL_PRODUCE.ProduceHIF__ProduceCardsAuto.MOVE_COLUMN_X:
            _draw_move_card(frame_lone_left, cx, 569, selected=True)
        _draw_move_card(frame_lone_left, 139, 716, selected=False)
        action3, context3, _ = self._make_scan_action(frame_lone_left, names_4)
        self.assertTrue(action3._move_cell_empty(context3, (139, 716)))

    def test_stub_numpy_and_non_ndarray_remain_compatible(self):
        # 1) 非 ndarray 帧与极简桩 numpy 下不抛异常且遵守原判空语义
        names = {(139, 569): "存在感+", "_default": "存在感+"}
        action, context, clicks = self._make_scan_action(object(), names, use_stub_pkg=True)
        action._move_cell_empty = lambda _ctx, pos: pos != (139, 569)
        seen = []
        self.assertTrue(action._scan_move_cards(context, lambda title, loc: (seen.append((title, loc[1])) or False), "非ndarray桩"))
        self.assertEqual(seen, [("存在感+", (139, 569))])
        self.assertEqual(clicks, [(139, 569), (286, 569)])

        # 2) battle_vision.np 被换为极简桩 numpy 时安全降级为 False（不崩溃、不误救空槽）
        frame = _make_move_panel_frame()
        for cx in REAL_PRODUCE.ProduceHIF__ProduceCardsAuto.MOVE_COLUMN_X:
            _draw_move_card(frame, cx, 569, selected=False)
        stub_np = types.ModuleType("numpy")
        stub_np.arange = lambda start, stop, step: [start]
        real_action = REAL_PRODUCE.ProduceHIF__ProduceCardsAuto()
        with patch.object(bv, "np", stub_np):
            self.assertFalse(real_action._move_cell_has_square_outline(frame, (139, 569), anchors=[(286, 569)]))


class HonryouHoldCountWiringTest(unittest.TestCase):
    def _build_honryou_flow(
        self,
        names: dict,
        keys: list[str],
        button_sequence: list[tuple[bool, object]],
        *,
        leave_after_submit: bool = True,
        text_on_button: bool = False,
        use_stub_pkg: bool = False,
    ):
        """构造本領発揮+ 全流程夹具。

        button_sequence 每项为 (button_hit, ocr_payload)：
        - ocr_payload 为 str 时按单条 OCR 结果返回；
        - 为 list[tuple[str, list[int]]] 时按多 token filtered_results 返回；
        - 为 None 时 OCR 未命中。
        """
        prod = STUB_PRODUCE if use_stub_pkg else REAL_PRODUCE
        common_mod = STUB_COMMON if use_stub_pkg else REAL_COMMON
        action = prod.ProduceHIF__ProduceCardsAuto()
        action.profession = "全力"
        action.hold_priority_keys = list(keys)
        action.hold_priority_ordered = False
        action._hold_source = action.HOLD_MULTI_SOURCE
        clicks = []
        tasks = []
        submitted = {"done": False}
        seq_iter = iter(button_sequence)
        last_step = button_sequence[-1] if button_sequence else (False, None)
        current_step = {"value": last_step}

        def post_screencap():
            if not submitted["done"]:
                current_step["value"] = next(seq_iter, last_step)
            frame_tag = "after_submit" if (submitted["done"] and leave_after_submit) else "on_page"
            return NS(wait=lambda: NS(get=lambda: frame_tag))

        def run_recognition(node, image, **_kwargs):
            if node == CHOOSE:
                return NS(hit=(image != "after_submit"))
            btn_hit, payload = current_step["value"]
            if node == MOVE:
                if text_on_button and isinstance(payload, str):
                    return NS(hit=btn_hit, text=payload, best_result=NS(box=[400, 1130, 219, 62]))
                return NS(hit=btn_hit, best_result=NS(box=[400, 1130, 219, 62]))
            if node == OCR_SCORE:
                if payload is None:
                    return NS(hit=False, filtered_results=[])
                if isinstance(payload, str):
                    return NS(hit=True, filtered_results=[NS(text=payload, box=[420, 1150, 120, 32])])
                return NS(hit=True, filtered_results=[NS(text=t, box=b) for t, b in payload])
            return NS(hit=False)

        def run_task(node):
            tasks.append(node)
            if node == MOVE:
                submitted["done"] = True

        controller = NS(
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: None),
            post_screencap=post_screencap,
        )
        context = NS(
            tasker=NS(stopping=False, controller=controller),
            run_recognition=run_recognition,
            run_task=run_task,
        )
        action._move_has_panel = lambda _img: True
        action._move_scroll = lambda _ctx, _dir: 0
        action._move_cell_empty = lambda _ctx, pos: pos not in names
        action._read_move_title_stable = lambda _ctx: names.get(clicks[-1], "其他卡+")
        return action, common_mod, prod, context, clicks, tasks

    def _run_with_fast_clock(self, common_mod, prod, fn):
        ticks = iter(range(1000))
        with patch.object(common_mod.time, "sleep", return_value=None), \
                patch.object(prod._hif_recovery, "now", side_effect=lambda: next(ticks) * 0.2):
            return fn()

    def test_honryou_rejects_early_submit_when_button_shows_1_of_2(self):
        names = {(139, 569): "羽ばたけ！+", (433, 569): "わたしは、風！+"}
        action, common_mod, prod, context, _clicks, tasks = self._build_honryou_flow(
            names,
            ["羽ばたけ！", "わたしは、風！"],
            [(True, "移動 1/2")] * 20,
        )
        ok = self._run_with_fast_clock(common_mod, prod, lambda: action._handle_move_cards(context, "on_page"))
        self.assertFalse(ok)
        self.assertEqual(tasks, [])

    def test_honryou_waits_through_1_to_2_jitter_and_submits_on_two_consecutive_2_of_2(self):
        names = {(139, 569): "羽ばたけ！+", (433, 569): "わたしは、風！+"}
        # 1/2 -> 单帧 2/2 -> 回弹 1/2 -> 连续两帧 2/2（含双行拆 token 与全角变体）才允许提交。
        seq = [
            (True, "移動 1/2"),
            (True, "移動 2/2"),
            (True, "保留（１／２）"),
            (True, [("移動", [445, 1132, 70, 26]), ("2/2", [455, 1164, 52, 24])]),
            (True, "保留（２／２）"),
        ]
        action, common_mod, prod, context, clicks, tasks = self._build_honryou_flow(
            names,
            ["羽ばたけ！", "わたしは、風！"],
            seq,
        )
        is_satisfied_calls = []
        orig_satisfied = bv.is_hold_count_satisfied

        def spy_satisfied(first_text, second_text, *, required=2):
            res = orig_satisfied(first_text, second_text, required=required)
            is_satisfied_calls.append((first_text, second_text, required, res))
            return res

        with patch.object(bv, "is_hold_count_satisfied", side_effect=spy_satisfied):
            ok = self._run_with_fast_clock(common_mod, prod, lambda: action._handle_move_cards(context, "on_page"))

        self.assertTrue(ok)
        self.assertEqual(tasks, [MOVE])
        self.assertEqual(clicks[-4:], [(139, 569), (139, 569), (433, 569), (433, 569)])
        self.assertTrue(any(r[3] is False for r in is_satisfied_calls))
        self.assertEqual(is_satisfied_calls[-1], ("移動 2/2", "保留（２／２）", 2, True))

    def test_honryou_never_falls_back_to_plain_button_after_seeing_count(self):
        # 观测到 1/2 后若后续 OCR 丢字退化为纯「決定」，不得误走纯文案兜底而提前提交。
        names = {(139, 569): "羽ばたけ！+", (433, 569): "わたしは、風！+"}
        seq = [(True, "移動 1/2")] + [(True, "決定")] * 20
        action, common_mod, prod, context, _clicks, tasks = self._build_honryou_flow(
            names,
            ["羽ばたけ！", "わたしは、風！"],
            seq,
        )
        ok = self._run_with_fast_clock(common_mod, prod, lambda: action._handle_move_cards(context, "on_page"))
        self.assertFalse(ok)
        self.assertEqual(tasks, [])

    def test_honryou_plain_decision_button_stub_remains_compatible(self):
        # 1) 按钮 OCR 仅返回「決定」（不含 n/m）且连续两帧激活 -> 兼容放行提交
        names = {(139, 569): "羽ばたけ！+", (433, 569): "わたしは、風！+"}
        action, common_mod, prod, context, _clicks, tasks = self._build_honryou_flow(
            names,
            ["羽ばたけ！", "わたしは、風！"],
            [(True, "決定"), (True, "決定")],
            use_stub_pkg=True,
        )
        ok = self._run_with_fast_clock(common_mod, prod, lambda: action._handle_move_cards(context, "on_page"))
        self.assertTrue(ok)
        self.assertEqual(tasks, [MOVE])

        # 2) 按钮节点直接挂载纯「保留」文本且连续两帧激活 -> 同样兼容提交
        action2, common_mod2, prod2, context2, _clicks2, tasks2 = self._build_honryou_flow(
            names,
            ["羽ばたけ！", "わたしは、風！"],
            [(True, "保留"), (True, "保留")],
            text_on_button=True,
        )
        ok2 = self._run_with_fast_clock(common_mod2, prod2, lambda: action2._handle_move_cards(context2, "on_page"))
        self.assertTrue(ok2)
        self.assertEqual(tasks2, [MOVE])

        # 3) 纯「決定」但按钮未激活 (hit=False) -> 维持原按钮激活约束，不盲目提交
        action3, common_mod3, prod3, context3, _clicks3, tasks3 = self._build_honryou_flow(
            names,
            ["羽ばたけ！", "わたしは、風！"],
            [(False, "決定")] * 20,
        )
        ok3 = self._run_with_fast_clock(common_mod3, prod3, lambda: action3._handle_move_cards(context3, "on_page"))
        self.assertFalse(ok3)
        self.assertEqual(tasks3, [])

    def test_honryou_single_found_card_does_not_block_on_1_of_2(self):
        # 卡组仅找到 1 张名单卡时 required=1，按钮显示 1/2 应正常提交。
        names = {(139, 569): "羽ばたけ！+", (286, 569): "覚悟+"}
        action, common_mod, prod, context, _clicks, tasks = self._build_honryou_flow(
            names,
            ["羽ばたけ！", "積み重ね"],
            [(True, "移動 1/2")] * 5,
        )
        ok = self._run_with_fast_clock(common_mod, prod, lambda: action._handle_move_cards(context, "on_page"))
        self.assertTrue(ok)
        self.assertEqual(tasks, [MOVE])

    def test_submit_move_direct_required_count_and_retry_recheck(self):
        action = REAL_PRODUCE.ProduceHIF__ProduceCardsAuto()

        # 1) 直接调用 _submit_move(..., required_count=2) 在 1/2 下拒绝点击
        tasks_1 = []
        ctx_1 = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: "on_page")))),
            run_recognition=lambda node, _img, **_k: (
                NS(hit=True)
                if node in (CHOOSE, MOVE)
                else NS(hit=True, filtered_results=[NS(text="移動 1/2", box=[420, 1150, 90, 30])])
            ),
            run_task=tasks_1.append,
        )
        ok_1 = self._run_with_fast_clock(
            REAL_COMMON, REAL_PRODUCE, lambda: action._submit_move(ctx_1, "测试直调", required_count=2)
        )
        self.assertFalse(ok_1)
        self.assertEqual(tasks_1, [])

        # 2) 首击前 2/2 稳定放行；点击未离页进入补点前计数回退为 1/2 -> 拒绝二次补点
        tasks_2 = []
        ocr_texts = iter(["移動 2/2", "移動 2/2"] + ["移動 1/2"] * 30)

        def reco_2(node, _img, **_k):
            if node in (CHOOSE, MOVE):
                return NS(hit=True)
            if node == OCR_SCORE:
                return NS(hit=True, filtered_results=[NS(text=next(ocr_texts, "移動 1/2"), box=[420, 1150, 90, 30])])
            return NS(hit=False)

        ctx_2 = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: "on_page")))),
            run_recognition=reco_2,
            run_task=tasks_2.append,
        )
        ok_2 = self._run_with_fast_clock(
            REAL_COMMON, REAL_PRODUCE, lambda: action._submit_move(ctx_2, "测试补点复核", required_count=2)
        )
        self.assertFalse(ok_2)
        self.assertEqual(tasks_2, [MOVE])

    def test_confirm_hold_count_stopping_and_legacy_two_arg_run_recognition(self):
        action = REAL_PRODUCE.ProduceHIF__ProduceCardsAuto()

        # 1) stopping=True 立即中止且不提交
        ctx_stop = NS(
            tasker=NS(stopping=True, controller=NS(post_screencap=lambda: self.fail("should not screencap when stopping"))),
            run_recognition=lambda *_a, **_k: self.fail("should not recognize when stopping"),
        )
        self.assertFalse(action._confirm_hold_selection_count(ctx_stop, "停止测试", required=2))

        # 2) 仅接收 2 个位置参数 (node, image) 的旧桩 run_recognition（无 pipeline_override）平稳降级到原按钮双帧激活
        ctx_legacy = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: "on_page")))),
            run_recognition=lambda node, _image: NS(hit=node == MOVE),
        )
        ok = self._run_with_fast_clock(
            REAL_COMMON, REAL_PRODUCE, lambda: action._confirm_hold_selection_count(ctx_legacy, "旧桩2参", required=2)
        )
        self.assertTrue(ok)

    def test_move_button_ocr_ignores_unhit_best_result_box_and_latches_count(self):
        # 实机 MaaFW 在 TemplateMatch 未命中 (hit=False) 时仍会填充失败最高分 best_result.box（如左侧キャンセル钮）；
        # 未命中时必须回退 MOVE_BUTTON_TEXT_ROI 读右侧计数并锁存 saw_count，防止后续瞬态丢字误走纯文案兜底提前提交 1/2。
        action = REAL_PRODUCE.ProduceHIF__ProduceCardsAuto()
        self.assertEqual(
            action._move_button_ocr_roi(NS(hit=False, best_result=NS(box=[110, 1130, 219, 62]))),
            list(action.MOVE_BUTTON_TEXT_ROI),
        )
        self.assertEqual(
            action._move_button_ocr_roi(NS(hit=True, best_result=NS(box=[400, 1130, 219, 62]))),
            [390, 1122, 239, 98],
        )

        # 帧 0: hit=False 且 best_result.box 指向左侧キャンセル；右侧 ROI 实为 "移動 1/2"
        # 帧 1..N: hit=True 但 OCR 瞬态丢字仅读出 "移動" -> 因帧 0 已正确回退右侧 ROI 锁存 saw_count，严禁提前提交
        frame_idx = {"n": 0}
        seen_rois = []

        def post_screencap():
            idx = frame_idx["n"]
            frame_idx["n"] += 1
            return NS(wait=lambda: NS(get=lambda: idx))

        def run_recognition(node, image, **kwargs):
            if node == MOVE:
                if image == 0:
                    return NS(hit=False, best_result=NS(box=[110, 1130, 219, 62]))
                return NS(hit=True, best_result=NS(box=[400, 1130, 219, 62]))
            if node == OCR_SCORE:
                roi = kwargs["pipeline_override"][OCR_SCORE]["roi"]
                seen_rois.append((image, roi))
                if image == 0:
                    text = "キャンセル" if roi[0] < 300 else "移動 1/2"
                else:
                    text = "移動"
                return NS(hit=True, filtered_results=[NS(text=text, box=[roi[0] + 10, roi[1] + 10, 90, 30])])
            return NS(hit=False)

        ctx = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=post_screencap)),
            run_recognition=run_recognition,
        )
        ok = self._run_with_fast_clock(
            REAL_COMMON, REAL_PRODUCE, lambda: action._confirm_hold_selection_count(ctx, "未命中回退", required=2)
        )
        self.assertFalse(ok)
        self.assertTrue(seen_rois)
        self.assertEqual(seen_rois[0], (0, list(action.MOVE_BUTTON_TEXT_ROI)))


if __name__ == "__main__":
    unittest.main()
