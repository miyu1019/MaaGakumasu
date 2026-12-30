"""Wave 2B 切片 2 回归测试：battle_drink 亮橙稳态/安全跳过与 drinks 黑帧零 OCR/稳态守卫。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from extensions.hif import drink_vision  # noqa: E402
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
BATTLE_DRINK = _MODS["battle_drink"]
DRINKS = _MODS["drinks"]
PRODUCE = _MODS["produce"]

_ORANGE_BGR = (30, 140, 245)
_GRAY_BGR = (160, 160, 160)
_COOL_WHITE_BGR = (235, 232, 228)
_USE_BOX = [450, 1140, 100, 50]
_JITTER_BOX = [455, 1140, 100, 50]
_CANCEL_BOX = [150, 1140, 130, 50]
_KEEP_BUTTON_ROI = [260, 1125, 85, 60]


def _make_button_frame(
    box: list[int] = _USE_BOX,
    *,
    orange_pixels: int | None = None,
    inset_orange_pixels: int | None = None,
    fill: tuple[int, int, int] = _GRAY_BGR,
    bg: tuple[int, int, int] = (40, 40, 40),
) -> np.ndarray:
    """构造 720×1280 合成帧，可在指定按钮框或内缩核验区内精确填充亮橙像素数。"""
    frame = np.full((1280, 720, 3), bg, dtype=np.uint8)
    x, y, w, h = box
    patch_buf = np.full((h * w, 3), fill, dtype=np.uint8)
    if orange_pixels is not None and orange_pixels > 0:
        patch_buf[: min(orange_pixels, h * w)] = _ORANGE_BGR
    frame[y : y + h, x : x + w] = patch_buf.reshape(h, w, 3)
    if inset_orange_pixels is not None and inset_orange_pixels > 0:
        ix = min(8, w // 8)
        iy = min(4, h // 6)
        ih, iw = h - iy * 2, w - ix * 2
        ibuf = np.full((ih * iw, 3), fill, dtype=np.uint8)
        ibuf[: min(inset_orange_pixels, ih * iw)] = _ORANGE_BGR
        frame[y + iy : y + h - iy, x + ix : x + w - ix] = ibuf.reshape(ih, iw, 3)
    return frame


def _make_black_frame(*, low: int = 0, high: int = 0, region_span: bool = False) -> np.ndarray:
    """构造 720×1280 过渡帧；region_span=False 仅置单点噪点，True 置顶带非平区域。"""
    frame = np.full((1280, 720, 3), low, dtype=np.uint8)
    if high != low:
        if region_span:
            frame[:128, :] = high
        else:
            frame[0, 0] = high
    return frame


def _silent_logger(warnings: list[str] | None = None) -> NS:
    return NS(
        debug=lambda *_a, **_k: None,
        info=lambda *_a, **_k: None,
        warning=lambda msg, *_a, **_k: warnings.append(str(msg)) if warnings is not None else None,
        error=lambda *_a, **_k: None,
    )


def _new_battle_action():
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._drink_catalog_by_key = {
        COMMON._hif_drink_name_key(name): name
        for name in ("初星水", "初星黒酢", "烏龍茶", "初星スーパーソーダ")
    }
    action._drink_imported_names = list(action._drink_catalog_by_key.values())
    action._drink_disabled_names = set()
    action._drinks_unavailable = False
    action._drink_first_battle_policy = {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1}
    action.hif_battle_number = 2
    action._wait_running = lambda ctx, *_a, **_k: not getattr(ctx.tasker, "stopping", False)
    return action


def _bind_use_gate_mode(action, mode: str) -> list[int]:
    """为 action 绑定持续灰钮(inactive)或持续 >3px 抖动(unstable)的详情帧序列。"""
    gray = _make_button_frame(_USE_BOX, fill=_GRAY_BGR)
    orange_a = _make_button_frame(_USE_BOX, fill=_ORANGE_BGR)
    orange_b = _make_button_frame(_JITTER_BOX, fill=_ORANGE_BGR)
    caps = [0]

    def screencap(_c):
        idx = caps[0]
        caps[0] += 1
        return gray if mode == "inactive" else (orange_a if idx % 2 == 0 else orange_b)

    def find_actions(_c, _img):
        box = _USE_BOX if (mode == "inactive" or (caps[0] - 1) % 2 == 0) else _JITTER_BOX
        return {"use": list(box), "cancel": list(_CANCEL_BOX)}

    action._drink_screencap = screencap
    action._find_drink_detail_actions = find_actions
    return caps


class ConfirmDrinkUseButtonGateTest(unittest.TestCase):
    def setUp(self):
        COMMON._hif_recovery.reset(None)

    def tearDown(self):
        COMMON._hif_recovery.reset(None)

    def test_active_orange_threshold_boundary_and_two_frame_3px_shift_passes(self):
        action = _new_battle_action()
        # 100×50 内缩 8/4 -> 84×42=3528 像素：0.35 边界 1234/3528=0.3498 拒判，1235/3528=0.3501 放行
        frame_below_35 = _make_button_frame(_USE_BOX, inset_orange_pixels=1234)
        frame_above_35 = _make_button_frame(_USE_BOX, inset_orange_pixels=1235)
        self.assertFalse(action._is_drink_use_button_active(frame_below_35, _USE_BOX))
        self.assertTrue(action._is_drink_use_button_active(frame_above_35, _USE_BOX))

        ctx = NS(tasker=NS(stopping=False))
        action._drink_screencap = lambda _c: frame_below_35
        action._find_drink_detail_actions = lambda _c, _img: {"use": list(_USE_BOX), "cancel": list(_CANCEL_BOX)}
        self.assertEqual(action._confirm_drink_use_button(ctx), (None, "inactive"))

        # 亮橙 (>=0.35) 且 2 帧四维偏移均 <=3px（最大值恰为 3）放行，并点击第二帧中心
        box_shifted = [453, 1137, 103, 47]
        frame_shifted = _make_button_frame(box_shifted, inset_orange_pixels=1235)
        seq = [(frame_above_35, list(_USE_BOX)), (frame_shifted, list(box_shifted))]
        caps = [0]

        def screencap(_c):
            idx = caps[0]
            caps[0] += 1
            return seq[min(idx, len(seq) - 1)][0]

        action._drink_screencap = screencap
        action._find_drink_detail_actions = lambda _c, _img: {
            "use": seq[min(caps[0] - 1, len(seq) - 1)][1],
            "cancel": list(_CANCEL_BOX),
        }
        clicks = []
        action._click_running = lambda _c, x, y, **_k: clicks.append((x, y)) or True

        self.assertTrue(action._click_drink_detail_action(ctx, "use"))
        self.assertEqual(caps[0], 2)
        self.assertIsNone(action._last_drink_use_block_reason)
        self.assertEqual(clicks, [(box_shifted[0] + box_shifted[2] // 2, box_shifted[1] + box_shifted[3] // 2)])

    def test_coordinate_jitter_over_3px_returns_unstable_and_never_clicks(self):
        deltas = (("dx", (4, 0, 0, 0)), ("dy", (0, 4, 0, 0)), ("dw", (0, 0, 4, 0)), ("dh", (0, 0, 0, 4)))
        for axis, delta in deltas:
            with self.subTest(axis=axis):
                action = _new_battle_action()
                ctx = NS(tasker=NS(stopping=False))
                box_b = [a + d for a, d in zip(_USE_BOX, delta)]
                frames = (_make_button_frame(_USE_BOX, fill=_ORANGE_BGR), _make_button_frame(box_b, fill=_ORANGE_BGR))
                boxes = (_USE_BOX, box_b)
                turn = [0]

                def screencap(_c, fs=frames, t=turn):
                    img = fs[t[0] % 2]
                    t[0] += 1
                    return img

                action._drink_screencap = screencap
                action._find_drink_detail_actions = lambda _c, _img, bs=boxes, t=turn: {"use": list(bs[(t[0] - 1) % 2])}
                clicks = []
                warnings = []
                action._click_running = lambda _c, x, y, **_k: clicks.append((x, y)) or True

                with patch.object(BATTLE_DRINK, "logger", _silent_logger(warnings)):
                    self.assertFalse(action._click_drink_detail_action(ctx, "use"))

                self.assertEqual(turn[0], action.DRINK_USE_BUTTON_MAX_CHECKS)
                self.assertEqual(action._last_drink_use_block_reason, "unstable")
                self.assertEqual(clicks, [])
                self.assertTrue(any("3px" in msg for msg in warnings), warnings)

    def test_gray_and_cool_white_buttons_return_inactive_and_reset_prev_box(self):
        ctx = NS(tasker=NS(stopping=False))
        for label, color in (("gray", _GRAY_BGR), ("cool_white", _COOL_WHITE_BGR)):
            with self.subTest(label=label):
                action = _new_battle_action()
                frame = _make_button_frame(_USE_BOX, fill=color)
                checks = [0]
                action._drink_screencap = lambda _c, f=frame, ch=checks: ch.__setitem__(0, ch[0] + 1) or f
                action._find_drink_detail_actions = lambda _c, _img: {"use": list(_USE_BOX)}
                clicks = []
                warnings = []
                action._click_running = lambda _c, x, y, **_k: clicks.append((x, y)) or True

                with patch.object(BATTLE_DRINK, "logger", _silent_logger(warnings)):
                    self.assertFalse(action._click_drink_detail_action(ctx, "use"))

                self.assertEqual(checks[0], action.DRINK_USE_BUTTON_MAX_CHECKS)
                self.assertEqual(action._last_drink_use_block_reason, "inactive")
                self.assertEqual(clicks, [])
                self.assertTrue(any("未亮橙" in msg for msg in warnings), warnings)

        # 亮橙 → 灰钮 → 亮橙（同坐标）→ 亮橙：灰钮清空 prev_box，不能跨灰帧配对，第 4 帧才放行
        action = _new_battle_action()
        orange = _make_button_frame(_USE_BOX, fill=_ORANGE_BGR)
        gray = _make_button_frame(_USE_BOX, fill=_GRAY_BGR)
        frames = [orange, gray, orange, orange]
        seen = [0]
        action._drink_screencap = lambda _c: frames[seen.__setitem__(0, seen[0] + 1) or seen[0] - 1]
        action._find_drink_detail_actions = lambda _c, _img: {"use": list(_USE_BOX)}
        self.assertEqual(action._confirm_drink_use_button(ctx), (_USE_BOX, "ready"))
        self.assertEqual(seen[0], 4)

        # 弹窗滑入稳定后放行：灰帧 → 滑入大跳变 → 落位后 <=3px 连续 2 帧
        action2 = _new_battle_action()
        slide = [
            (_make_button_frame([450, 1180, 100, 50], fill=_GRAY_BGR), [450, 1180, 100, 50]),
            (_make_button_frame([450, 1160, 100, 50], fill=_ORANGE_BGR), [450, 1160, 100, 50]),
            (_make_button_frame([450, 1142, 100, 50], fill=_ORANGE_BGR), [450, 1142, 100, 50]),
            (_make_button_frame([451, 1140, 100, 50], fill=_ORANGE_BGR), [451, 1140, 100, 50]),
        ]
        idx = [0]
        action2._drink_screencap = lambda _c: slide[idx.__setitem__(0, idx[0] + 1) or idx[0] - 1][0]
        action2._find_drink_detail_actions = lambda _c, _img: {"use": slide[idx[0] - 1][1]}
        self.assertEqual(action2._confirm_drink_use_button(ctx), ([451, 1140, 100, 50], "ready"))
        self.assertEqual(idx[0], 4)

    def test_non_ndarray_stub_gracefully_compatible_and_preserves_shift_gate(self):
        action = _new_battle_action()
        for stub in (object(), None, "fake_frame", {"tag": "stub"}, np.zeros((20, 20), dtype=np.uint8)):
            with self.subTest(stub=type(stub).__name__):
                self.assertTrue(action._is_drink_use_button_active(stub, _USE_BOX))

        # 非 ndarray 测试桩仍遵守 2 帧 <=3px 稳态门禁
        ctx = NS(tasker=NS(stopping=False))
        it_ok = iter([[450, 1140, 100, 50], [452, 1138, 100, 50]])
        action._drink_screencap = lambda _c: object()
        action._find_drink_detail_actions = lambda _c, _img: {"use": next(it_ok)}
        self.assertEqual(action._confirm_drink_use_button(ctx), ([452, 1138, 100, 50], "ready"))

        turn = [0]
        action._find_drink_detail_actions = lambda _c, _img: {
            "use": [450 if turn.__setitem__(0, turn[0] + 1) or (turn[0] % 2) else 455, 1140, 100, 50]
        }
        self.assertEqual(action._confirm_drink_use_button(ctx), (None, "unstable"))

        # 自定义 _drink_vision 桩缺少 is_drink_use_button_active 时自动回退真实 drink_vision 判色
        action._drink_vision = NS()
        self.assertFalse(action._is_drink_use_button_active(_make_button_frame(_USE_BOX, fill=_GRAY_BGR), _USE_BOX))
        self.assertTrue(action._is_drink_use_button_active(_make_button_frame(_USE_BOX, fill=_ORANGE_BGR), _USE_BOX))

    def test_missing_button_fast_fail_transient_drop_stopping_and_cancel_bypass(self):
        ctx = NS(tasker=NS(stopping=False))
        orange = _make_button_frame(_USE_BOX, fill=_ORANGE_BGR)

        # 首帧缺钮或畸形短框直接 fast-fail（仅截 1 帧）
        for bad_actions in ({}, {"use": [450, 1140, 100]}):
            action = _new_battle_action()
            caps = [0]
            action._drink_screencap = lambda _c, c=caps: c.__setitem__(0, c[0] + 1) or object()
            action._find_drink_detail_actions = lambda _c, _img, ba=bad_actions: ba
            self.assertEqual(action._confirm_drink_use_button(ctx), (None, "missing"))
            self.assertEqual(caps[0], 1)

        # 中途单帧漏检重置 prev_box 后恢复，第 4 帧确认放行
        action = _new_battle_action()
        seq = [{"use": list(_USE_BOX)}, {}, {"use": list(_USE_BOX)}, {"use": list(_USE_BOX)}]
        idx = [0]
        action._drink_screencap = lambda _c: orange
        action._find_drink_detail_actions = lambda _c, _img: seq[idx.__setitem__(0, idx[0] + 1) or idx[0] - 1]
        self.assertEqual(action._confirm_drink_use_button(ctx), (_USE_BOX, "ready"))
        self.assertEqual(idx[0], 4)

        # 连续 2 帧消失提前退出（不耗尽全部 8 次轮询）
        action2 = _new_battle_action()
        seq2 = [{"use": list(_USE_BOX)}, {}, {}, {"use": list(_USE_BOX)}]
        idx2 = [0]
        action2._drink_screencap = lambda _c: orange
        action2._find_drink_detail_actions = lambda _c, _img: seq2[idx2.__setitem__(0, idx2[0] + 1) or idx2[0] - 1]
        self.assertEqual(action2._confirm_drink_use_button(ctx), (None, "missing"))
        self.assertEqual(idx2[0], 3)

        # stopping（循环前 / 截图后 / 等待中）立即返回 stopped 且不打告警、不点击
        action3 = _new_battle_action()
        warnings = []
        clicks = []
        action3._click_running = lambda _c, x, y, **_k: clicks.append((x, y)) or True
        with patch.object(BATTLE_DRINK, "logger", _silent_logger(warnings)):
            self.assertFalse(action3._click_drink_detail_action(NS(tasker=NS(stopping=True)), "use"))
        self.assertEqual(action3._last_drink_use_block_reason, "stopped")
        self.assertEqual(warnings, [])
        self.assertEqual(clicks, [])

        mid_ctx = NS(tasker=NS(stopping=False))
        action3_mid = _new_battle_action()
        action3_mid._drink_screencap = lambda c: setattr(c.tasker, "stopping", True) or orange
        action3_mid._find_drink_detail_actions = lambda *_a: self.fail("截图后已 stopping 不应继续 OCR")
        self.assertEqual(action3_mid._confirm_drink_use_button(mid_ctx), (None, "stopped"))

        action3_wait = _new_battle_action()
        action3_wait._drink_screencap = lambda _c: orange
        action3_wait._find_drink_detail_actions = lambda _c, _img: {"use": list(_USE_BOX)}
        action3_wait._wait_running = lambda *_a, **_k: False
        self.assertEqual(action3_wait._confirm_drink_use_button(ctx), (None, "stopped"))

        # compatibility=True 通过门禁后走兼容坐标；cancel 动作绕过亮橙门禁直接点击
        action4 = _new_battle_action()
        action4._drink_screencap = lambda _c: orange
        action4._find_drink_detail_actions = lambda _c, _img: {"use": list(_USE_BOX), "cancel": list(_CANCEL_BOX)}
        clicks4 = []
        action4._click_running = lambda _c, x, y, **_k: clicks4.append((x, y)) or True
        with patch.object(BATTLE_DRINK, "logger", _silent_logger()):
            self.assertTrue(action4._click_drink_detail_action(ctx, "use", compatibility=True))
        self.assertEqual(clicks4, [action4.BROWN_USE_POS])

        action4._confirm_drink_use_button = lambda *_a: self.fail("cancel 不应走亮橙门禁")
        action4._drink_screencap = lambda _c: _make_button_frame(_CANCEL_BOX, fill=_GRAY_BGR)
        self.assertTrue(action4._click_drink_detail_action(ctx, "cancel"))
        self.assertEqual(clicks4[-1], (_CANCEL_BOX[0] + _CANCEL_BOX[2] // 2, _CANCEL_BOX[1] + _CANCEL_BOX[3] // 2))


class BattleDrinkInactiveAndUnstableSafetyTest(unittest.TestCase):
    def setUp(self):
        COMMON._hif_recovery.reset(None)

    def tearDown(self):
        COMMON._hif_recovery.reset(None)

    def test_use_drink_first_attempt_inactive_or_unstable_returns_false_safely(self):
        for mode in ("inactive", "unstable"):
            with self.subTest(mode=mode):
                action = _new_battle_action()
                ctx = NS(tasker=NS(stopping=False))
                _bind_use_gate_mode(action, mode)
                id_reads = [0]
                action._read_battle_drink_identity = (
                    lambda _c, r=id_reads: (r.__setitem__(0, r[0] + 1), ("初星水", "初星水"))[1]
                )
                action._click_running = lambda *_a, **_k: self.fail("inactive/unstable 严禁触发点击")
                action._wait_for_drink_detail = lambda *_a, **_k: self.fail("首轮门禁拦截后不应再等关闭")
                action._abort_drink_flow = lambda *_a, **_k: self.fail("inactive/unstable 严禁致命停机")

                with patch.object(BATTLE_DRINK, "logger", _silent_logger()):
                    self.assertFalse(action._use_drink(ctx))

                self.assertEqual(id_reads[0], 1)
                self.assertIs(action._last_use_drink_clicked, False)
                self.assertIs(action._last_use_drink_self_closed, False)
                self.assertIs(action._last_use_drink_inactive, mode == "inactive")
                self.assertEqual(action._last_use_drink_block_reason, mode)

    def test_consume_clears_state_marks_uncertain_closes_detail_and_forbids_absent_write(self):
        for mode in ("inactive", "unstable"):
            with self.subTest(mode=mode):
                COMMON._hif_recovery.reset(None)
                action = _new_battle_action()
                ctx = NS(tasker=NS(stopping=False))
                action._wait_for_drink_list_stable = lambda *_a, **_k: True
                action._battle_drink_boxes = lambda _c, _img=None: [[27, 1165, 70, 70]]
                action._drink_prescreen_image = lambda _c: None
                action._open_drink_detail = lambda _c, _pos, _lbl: True
                action._read_battle_drink_identity = lambda _c: ("初星水", "初星水")
                _bind_use_gate_mode(action, mode)

                closed = []

                def close_detail(_c, cl=closed, act=action):
                    # 关闭详情前 pending 与 _move_drink_source 必须已被清除
                    self.assertIsNone(COMMON._hif_recovery.pending)
                    self.assertIsNone(act._move_drink_source)
                    cl.append(True)
                    return True

                action._close_drink_detail = close_detail
                action._click_running = lambda *_a, **_k: self.fail("灰钮/抖动不应产生点击")
                action._abort_drink_flow = lambda *_a, **_k: self.fail("安全跳过绝不触发 _abort_drink_flow")

                warnings = []
                with patch.object(BATTLE_DRINK, "logger", _silent_logger(warnings)):
                    ok = action._consume_battle_drinks(ctx, ["初星水"], "combo", max_uses=1, remember_absent=True)

                self.assertFalse(ok)
                self.assertEqual(closed, [True])
                self.assertIsNone(COMMON._hif_recovery.pending)
                self.assertIsNone(action._move_drink_source)
                self.assertEqual(action._drink_absent_names, set())
                self.assertEqual(action._drink_used_counts, {})
                self.assertTrue(action._last_drink_consume_completed)
                self.assertTrue(any(("坐标抖动" if mode == "unstable" else "未亮橙") in m for m in warnings), warnings)

        # 兜底：inactive 跳过后若 _close_drink_detail 失败仍须触发 _abort_drink_flow
        COMMON._hif_recovery.reset(None)
        action = _new_battle_action()
        ctx = NS(tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: None)))))
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._battle_drink_boxes = lambda _c, _img=None: [[27, 1165, 70, 70]]
        action._drink_prescreen_image = lambda _c: None
        action._open_drink_detail = lambda *_a: True
        action._read_battle_drink_identity = lambda _c: ("初星水", "初星水")
        _bind_use_gate_mode(action, "inactive")
        action._close_drink_detail = lambda _c: False
        with patch.object(BATTLE_DRINK, "logger", _silent_logger()), patch.object(
            COMMON, "save_debug_png", return_value=False
        ):
            with self.assertRaises(COMMON.HifBattleFatalError):
                action._consume_battle_drinks(ctx, ["初星水"], "combo", max_uses=1, remember_absent=True)
        self.assertIsNone(COMMON._hif_recovery.pending)
        self.assertIsNone(action._move_drink_source)
        self.assertEqual(action._drink_absent_names, set())

    def test_slot0_inactive_or_unstable_skips_then_slot1_bright_orange_consumes(self):
        gray = _make_button_frame(_USE_BOX, fill=_GRAY_BGR)
        box_stable = [452, 1141, 100, 50]
        orange_a = _make_button_frame(_USE_BOX, fill=_ORANGE_BGR)
        orange_b = _make_button_frame(_JITTER_BOX, fill=_ORANGE_BGR)
        orange_stable = _make_button_frame(box_stable, fill=_ORANGE_BGR)
        slot1_seq = [(orange_a, _USE_BOX), (orange_a, _USE_BOX), (orange_stable, box_stable)]

        for slot0_mode in ("inactive", "unstable"):
            with self.subTest(slot0_mode=slot0_mode):
                COMMON._hif_recovery.reset(None)
                action = _new_battle_action()
                ctx = NS(tasker=NS(stopping=False))
                inventory = ["初星水", "初星黒酢"]
                current_slot = [None]
                opened, closed, use_clicks = [], [], []
                caps = [0]

                action._wait_for_drink_list_stable = lambda *_a, **_k: True
                action._wait_for_battle_drink_return = lambda _c: True
                action._drink_prescreen_image = lambda _c: None
                action._battle_drink_boxes = lambda _c, _img=None, inv=inventory: [
                    [(27, 111)[i], 1165, 70, 70] for i in range(len(inv))
                ]

                def open_detail(_c, pos, _lbl, op=opened, cur=current_slot, cap=caps):
                    op.append(pos)
                    cur[0] = 0 if pos[0] < 100 else 1
                    cap[0] = 0
                    return True

                def screencap(_c, m=slot0_mode, cur=current_slot, cap=caps):
                    idx = cap[0]
                    cap[0] += 1
                    if cur[0] == 0:
                        return gray if m == "inactive" else (orange_a if idx % 2 == 0 else orange_b)
                    return slot1_seq[min(idx, len(slot1_seq) - 1)][0]

                def find_actions(_c, _img, m=slot0_mode, cur=current_slot, cap=caps):
                    idx = cap[0] - 1
                    if cur[0] == 0:
                        box = _USE_BOX if (m == "inactive" or idx % 2 == 0) else _JITTER_BOX
                    else:
                        box = slot1_seq[min(idx, len(slot1_seq) - 1)][1]
                    return {"use": list(box), "cancel": list(_CANCEL_BOX)}

                def click_running(_c, x, y, **_k):
                    use_clicks.append((current_slot[0], x, y))
                    inventory.pop(current_slot[0])
                    return True

                action._open_drink_detail = open_detail
                action._read_battle_drink_identity = lambda _c, cur=current_slot, inv=inventory: (inv[cur[0]], inv[cur[0]])
                action._drink_screencap = screencap
                action._find_drink_detail_actions = find_actions
                action._click_running = click_running
                action._wait_for_drink_detail = lambda *_a, **_k: True
                action._close_drink_detail = lambda _c, cl=closed, cur=current_slot: cl.append(cur[0]) or True
                action._abort_drink_flow = lambda *_a, **_k: self.fail("不应触发 _abort_drink_flow")

                with patch.object(BATTLE_DRINK, "logger", _silent_logger()):
                    # max_uses=2：槽 0 跳过记入 skipped_boxes，槽 1 消费后重扫不再重开槽 0
                    ok = action._consume_battle_drinks(
                        ctx, ["初星水", "初星黒酢"], "timing", max_uses=2, remember_absent=False,
                    )

                self.assertTrue(ok)
                self.assertEqual(opened, [(62, 1200), (146, 1200)])
                self.assertEqual(closed, [0])
                self.assertEqual(use_clicks, [(1, box_stable[0] + box_stable[2] // 2, box_stable[1] + box_stable[3] // 2)])
                self.assertEqual(inventory, ["初星水"])
                self.assertEqual(action._drink_used_counts, {"初星黒酢": 1})
                self.assertIsNone(COMMON._hif_recovery.pending)
                self.assertIsNone(action._move_drink_source)
                self.assertEqual(action._drink_absent_names, set())

    def test_duplicate_drink_slot0_gray_skips_then_slot1_consumes_without_absent_write(self):
        action = _new_battle_action()
        ctx = NS(tasker=NS(stopping=False))
        inv = ["初星水", "初星水"]
        cur = [None]
        gray = _make_button_frame(_USE_BOX, fill=_GRAY_BGR)
        orange = _make_button_frame(_USE_BOX, fill=_ORANGE_BGR)
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._wait_for_battle_drink_return = lambda _c: True
        action._drink_prescreen_image = lambda _c: None
        action._battle_drink_boxes = lambda _c, _img=None: [[(27, 111)[i], 1165, 70, 70] for i in range(len(inv))]
        action._open_drink_detail = lambda _c, pos, _lbl: (cur.__setitem__(0, 0 if pos[0] < 100 else 1), True)[1]
        action._read_battle_drink_identity = lambda _c: (inv[cur[0]], inv[cur[0]])
        action._drink_screencap = lambda _c: gray if cur[0] == 0 else orange
        action._find_drink_detail_actions = lambda _c, _img: {"use": list(_USE_BOX), "cancel": list(_CANCEL_BOX)}
        action._click_running = lambda _c, *_a, **_k: (inv.pop(cur[0]), True)[1]
        action._wait_for_drink_detail = lambda *_a, **_k: True
        action._close_drink_detail = lambda _c: True
        action._abort_drink_flow = lambda *_a, **_k: self.fail("不应触发 _abort_drink_flow")

        with patch.object(BATTLE_DRINK, "logger", _silent_logger()):
            self.assertTrue(action._consume_battle_drinks(ctx, ["初星水"], "combo", max_uses=1, remember_absent=True))

        self.assertEqual(action._drink_used_counts, {"初星水": 1})
        self.assertEqual(action._drink_absent_names, set())
        self.assertIsNone(COMMON._hif_recovery.pending)
        self.assertIsNone(action._move_drink_source)

    def test_first_click_triggered_then_animation_turns_gray_does_not_reclick(self):
        orange_a = _make_button_frame(_USE_BOX, fill=_ORANGE_BGR)
        orange_b = _make_button_frame(_JITTER_BOX, fill=_ORANGE_BGR)
        gray = _make_button_frame(_USE_BOX, fill=_GRAY_BGR)
        cases = (
            ("second_round_gray_delayed_close_ok", "inactive", True, True),
            ("second_round_jitter_delayed_close_ok", "unstable", True, True),
            ("second_round_gray_never_closes_aborts", "inactive", False, False),
        )
        for name, second_mode, delayed_ok, expect_true in cases:
            with self.subTest(case=name):
                action = _new_battle_action()
                ctx = NS(
                    tasker=NS(
                        stopping=False,
                        controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: None))),
                    )
                )
                phase = ["first"]
                caps = [0]
                clicks, waits = [], []

                def screencap(_c, m=second_mode, p=phase, c=caps):
                    idx = c[0]
                    c[0] += 1
                    if p[0] == "first":
                        return orange_a
                    return gray if m == "inactive" else (orange_a if idx % 2 == 0 else orange_b)

                def find_actions(_c, _img, m=second_mode, p=phase, c=caps):
                    if p[0] == "first" or m == "inactive":
                        return {"use": list(_USE_BOX), "cancel": list(_CANCEL_BOX)}
                    box = _USE_BOX if (c[0] - 1) % 2 == 0 else _JITTER_BOX
                    return {"use": list(box), "cancel": list(_CANCEL_BOX)}

                def click_running(_c, x, y, **_k):
                    clicks.append((x, y))
                    phase[0] = "second"
                    caps[0] = 0
                    return True

                def wait_detail(_c, should_be_open, timeout, confirmation_count=None, ok=delayed_ok):
                    waits.append((should_be_open, timeout, confirmation_count))
                    return ok if timeout >= 10.0 else False

                action._drink_screencap = screencap
                action._find_drink_detail_actions = find_actions
                action._read_battle_drink_identity = lambda _c: ("初星黒酢", "初星黒酢")
                action._click_running = click_running
                action._wait_for_drink_detail = wait_detail

                with patch.object(BATTLE_DRINK, "logger", _silent_logger()), patch.object(
                    COMMON, "save_debug_png", return_value=False
                ):
                    if expect_true:
                        self.assertTrue(action._use_drink(ctx))
                    else:
                        with self.assertRaises(COMMON.HifBattleFatalError):
                            action._use_drink(ctx)

                # 首点后演出变灰/抖动严禁触发第二次点击
                self.assertEqual(clicks, [(_USE_BOX[0] + _USE_BOX[2] // 2, _USE_BOX[1] + _USE_BOX[3] // 2)])
                self.assertIs(action._last_use_drink_clicked, True)
                self.assertIs(action._last_use_drink_inactive, False)
                self.assertIsNone(action._last_use_drink_block_reason)
                self.assertEqual(waits, [(False, action.DRINK_DETAIL_CLOSE_TIMEOUT, None), (False, 10.0, 3)])


class DrinksGuardAndStabilityTest(unittest.TestCase):
    def setUp(self):
        COMMON._hif_recovery.reset(None)

    def tearDown(self):
        COMMON._hif_recovery.reset(None)

    def test_window_open_black_frame_zero_ocr_and_boundary_passthrough(self):
        action = DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()

        # Wave 1 统一平帧判据 (p99 - p01 <= 20)：纯黑、单像素噪点与纯白均匀闪帧均短接零 OCR
        for label, frame in (
            ("pure_black", _make_black_frame(low=0, high=0)),
            ("dark_ptp_20", _make_black_frame(low=0, high=20)),
            ("single_pixel_noise_21", _make_black_frame(low=0, high=21)),
            ("boundary_ptp_20_max_219", _make_black_frame(low=199, high=219)),
            ("bright_uniform_220", _make_black_frame(low=220, high=220)),
        ):
            with self.subTest(short_circuit=label):
                ocr = Mock(side_effect=AssertionError("平帧过渡帧严禁触发 OCR"))
                self.assertFalse(action._window_open(NS(run_recognition=ocr), frame))
                ocr.assert_not_called()

        for label, frame in (
            ("region_span_21", _make_black_frame(low=0, high=21, region_span=True)),
            ("non_ndarray_none", None),
        ):
            with self.subTest(passthrough=label):
                ocr = Mock(return_value=NS(hit=True))
                self.assertTrue(action._window_open(NS(run_recognition=ocr), frame))
                self.assertEqual(ocr.call_count, 1)

    def test_keep_after_submit_state_black_frame_zero_ocr_and_boundary_passthrough(self):
        action = DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()

        for label, frame in (
            ("pure_black", _make_black_frame(low=0, high=0)),
            ("dark_ptp_20", _make_black_frame(low=5, high=25)),
            ("single_pixel_noise_21", _make_black_frame(low=10, high=31)),
            ("boundary_ptp_20_max_219", _make_black_frame(low=199, high=219)),
            ("bright_uniform_220", _make_black_frame(low=220, high=220)),
        ):
            with self.subTest(short_circuit=label):
                ocr = Mock(side_effect=AssertionError("平帧过渡帧严禁触发 OCR"))
                self.assertEqual(action._keep_after_submit_state(NS(run_recognition=ocr), frame), ("unknown", None))
                ocr.assert_not_called()

        cap_rows = [NS(text="Pドリンク所持上限", box=[160, 120, 400, 32])]
        for label, frame in (
            ("region_span_21", _make_black_frame(low=10, high=31, region_span=True)),
            ("non_ndarray_none", None),
        ):
            with self.subTest(passthrough=label):
                ocr = Mock(return_value=NS(hit=True, filtered_results=cap_rows))
                self.assertEqual(action._keep_after_submit_state(NS(run_recognition=ocr), frame), ("cap", None))
                self.assertEqual(ocr.call_count, 1)

    def test_keep_button_enabled_uses_drink_vision_active_check_across_colors_and_resolutions(self):
        fn = DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto._keep_button_enabled

        # 精确委托 drink_vision.is_drink_use_button_active(frame, [260, 1125, 85, 60])
        orange_frame = _make_button_frame(_KEEP_BUTTON_ROI, fill=_ORANGE_BGR, bg=(240, 240, 240))
        with patch.object(
            drink_vision, "is_drink_use_button_active", wraps=drink_vision.is_drink_use_button_active
        ) as wrapped:
            self.assertTrue(fn(orange_frame))
            wrapped.assert_called_once()
            self.assertEqual(wrapped.call_args.args[1], _KEEP_BUTTON_ROI)

        # 85×60 内缩 8/4 -> 69×52=3588 像素，0.35 边界：1255/3588 判 False，1256/3588 判 True
        self.assertFalse(fn(_make_button_frame(_KEEP_BUTTON_ROI, inset_orange_pixels=1255, bg=(240, 240, 240))))
        self.assertTrue(fn(_make_button_frame(_KEEP_BUTTON_ROI, inset_orange_pixels=1256, bg=(240, 240, 240))))

        # 亮橙 vs 灰钮 / 冷白 / 压暗橙 / ui_vision 统一通道边界 (r>=220, 90<=g<=195, b<=110, r-b>=120)
        color_cases = (
            ((0, 130, 255), True),
            ((30, 140, 245), True),
            ((100, 150, 220), True),
            ((100, 150, 210), False),  # 压暗橙 r=210 < 220
            (_GRAY_BGR, False),
            ((80, 80, 80), False),
            (_COOL_WHITE_BGR, False),
            ((255, 250, 240), False),
            ((255, 255, 255), False),
            ((30, 140, 219), False),   # r == 219 < 220
            ((30, 89, 245), False),    # g == 89 < 90
            ((30, 196, 255), False),   # g == 196 > 195
            ((111, 140, 245), False),  # b == 111 > 110
            ((101, 140, 220), False),  # r - b == 119 < 120
        )
        for bgr, expected in color_cases:
            with self.subTest(bgr=bgr):
                self.assertIs(fn(_make_button_frame(_KEEP_BUTTON_ROI, fill=bgr, bg=(240, 240, 240))), expected)

        # ROI 外亮橙而按钮区灰色仍判 False
        self.assertFalse(fn(_make_button_frame(_KEEP_BUTTON_ROI, fill=_GRAY_BGR, bg=_ORANGE_BGR)))

        # 高分 9:16 帧经 normalized_image 归一化后保持准确判别
        hi_orange = np.full((1920, 1080, 3), 240, dtype=np.uint8)
        hi_orange[int(1125 * 1.5) : int(1185 * 1.5), int(260 * 1.5) : int(345 * 1.5)] = _ORANGE_BGR
        hi_cool = np.full((1920, 1080, 3), _COOL_WHITE_BGR, dtype=np.uint8)
        self.assertTrue(fn(hi_orange))
        self.assertFalse(fn(hi_cool))

        # 非法帧不调用 is_drink_use_button_active 直接返回 False
        with patch.object(drink_vision, "is_drink_use_button_active", side_effect=AssertionError("不应调用")):
            self.assertFalse(fn(None))
            self.assertFalse(fn(np.full((720, 1280, 3), _ORANGE_BGR, dtype=np.uint8)))

    def test_wait_for_receive_button_tolerates_3px_jitter_and_blocks_over_3px_drift(self):
        def run_wait(boxes_seq, *, stop_at: int | None = None):
            action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
            clock = [100.0]
            calls = [0]
            ctx = NS(tasker=NS(stopping=False))

            def ocr_btn(_c, _img):
                idx = calls[0]
                calls[0] += 1
                if stop_at is not None and idx >= stop_at:
                    ctx.tasker.stopping = True
                return boxes_seq[min(idx, len(boxes_seq) - 1)]

            def wait_running(c, sec):
                clock[0] += sec
                return not c.tasker.stopping

            action._ocr_receive_button = ocr_btn
            with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), patch.object(
                COMMON, "wait_running", side_effect=wait_running
            ), patch.object(COMMON._hif_recovery, "now", side_effect=lambda: clock[0]):
                return action._wait_for_receive_button(ctx), calls[0]

        # 1) 四维各偏移恰好 <=3px（最大值=3）2 帧即放行并返回最新框
        res, count = run_wait([[300, 1080, 120, 36], [303, 1077, 123, 33]])
        self.assertEqual(res, [303, 1077, 123, 33])
        self.assertEqual(count, 2)

        # 2) 任一维偏移 4px（>3px）持续抖动拦截至超时返回 None
        base = [300, 1080, 120, 36]
        for axis, delta in (("dx", (4, 0, 0, 0)), ("dy", (0, 4, 0, 0)), ("dw", (0, 0, 4, 0)), ("dh", (0, 0, 0, 4))):
            with self.subTest(drift_axis=axis):
                alt = [a + d for a, d in zip(base, delta)]
                res_drift, count_drift = run_wait([base if i % 2 == 0 else alt for i in range(40)])
                self.assertIsNone(res_drift)
                self.assertGreaterEqual(count_drift, 15)

        # 3) 滑入动画逐帧 >3px 被拦截，最终落位 <=3px 时放行
        slide_seq = [
            [300, 1120, 120, 36],
            [300, 1108, 120, 36],
            [300, 1094, 120, 36],
            [300, 1084, 120, 36],
            [301, 1082, 120, 36],
        ]
        res_slide, count_slide = run_wait(slide_seq)
        self.assertEqual(res_slide, [301, 1082, 120, 36])
        self.assertEqual(count_slide, 5)

        # 4) 中间帧 None 必须打断稳态计数；畸形短框 (<4) 不崩溃且超时返回 None
        res_drop, count_drop = run_wait([[300, 1080, 120, 36], None, [300, 1080, 120, 36], [302, 1081, 120, 36]])
        self.assertEqual(res_drop, [302, 1081, 120, 36])
        self.assertEqual(count_drop, 4)
        self.assertIsNone(run_wait([[300, 1080, 120]] * 40)[0])

        # 5) 任务停止抛出 HifTaskStopped
        with self.assertRaises(COMMON.HifTaskStopped):
            run_wait([[300, 1080, 120, 36], [300, 1080, 120, 36]], stop_at=0)


if __name__ == "__main__":
    unittest.main()
