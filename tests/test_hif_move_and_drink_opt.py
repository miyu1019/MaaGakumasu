"""低帧率安全 P0/P1 战斗识别、手札移动与战斗用饮专项回归单测。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
DECK = _MODS["deck"]
PRODUCE = _MODS["produce"]

COMMON.STRATEGY_V2_CONFIG_PATH = str(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json")

CHOOSE = "ProduceHIF__ProduceRecognitionChooseMoveCards"
MOVE = "ProduceHIF__ProduceMoveCards"
SKIP = "ProduceHIF__ProduceRecognitionSkipRound"
BATTLE_END = "ProduceHIF__ProduceRecognitionBattleEnd"
DRINK_RING = "ProduceHIF__ProduceCheckDrinkButton"
DRINK_CUP = "ProduceHIF__ProduceDrinkEmptySlot"
OCR_SCORE = "ProduceHIF__ProduceRecognitionScore"


class _FakeClock:
    def __init__(self, start: float = 0.0):
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += float(dt)
        return self.t


def _blank_720p(fill: int | tuple[int, int, int] = 40) -> np.ndarray:
    return np.full((1280, 720, 3), fill, dtype=np.uint8)


def _drink_bar_frame(ring_xs: tuple[int, ...], cup_xs: tuple[int, ...], *, weak_xs: tuple[tuple[int, float], ...] = ()):
    rings = [NS(box=[x, 1165, 70, 70], score=0.92) for x in ring_xs]
    rings.extend(NS(box=[x, 1165, 70, 70], score=score) for x, score in weak_xs)
    cups = [NS(box=[x + 19, 1178, 33, 43], score=0.80) for x in cup_xs]
    return {"rings": rings, "cups": cups}


class MoveHighLayoutAndDedupTest(unittest.TestCase):
    """P0-2 y0=457 5 行 17+ 卡可滚扫描 & P1 末卡免冗余复点与标题 ROI 哈希去重。"""

    def _make_move_action(self, names, *, low=False, rows_per_scroll=(147,), keys=(), ordered=False, multi=False):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "集中"
        action._followup_move_targets = list(keys) if not multi else None
        if multi:
            action.profession = "全力"
            action.hold_priority_keys = list(keys)
            action.hold_priority_ordered = ordered
            action._hold_source = action.HOLD_MULTI_SOURCE
        clicks, tasks, swipes = [], [], []
        tasker = NS(stopping=False)
        tasker.controller = NS(
            post_click=lambda x, y: clicks.append((x, y)) or NS(job_id=len(clicks), succeeded=True, wait=lambda: None)
        )
        context = NS(
            tasker=tasker,
            run_recognition=lambda name, *_a, **_k: NS(hit=name == CHOOSE),
            run_task=tasks.append,
        )
        action._move_has_panel = lambda _image: low
        downs = iter(rows_per_scroll)

        def scroll(_context, direction):
            delta = next(downs, 0) if direction > 0 else -action._move_offset
            swipes.append(direction)
            action._move_offset += delta
            return delta

        action._move_scroll = scroll
        action._read_move_title_stable = lambda _context: names.get(
            (clicks[-1][0], clicks[-1][1] + action._move_offset), "其他卡+"
        )
        action._wait_for_move_enabled = lambda _context: True
        action._confirm_hold_selection_count = lambda *_a, **_k: True
        action._submit_move = lambda _context, _label: tasks.append(MOVE) is None
        action._move_cell_empty = lambda _context, _pos: False
        return action, context, clicks, tasks, swipes

    def test_high_layout_exposes_5_visible_rows_and_scans_13th_and_17th_cards_without_scrolling(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._move_low_layout = False
        action._move_offset = 0
        self.assertEqual(
            action._move_visible_rows(),
            [(0, 457), (1, 604), (2, 751), (3, 898), (4, 1045)],
        )
        action._move_low_layout = True
        self.assertEqual(
            action._move_visible_rows(),
            [(0, 569), (1, 716), (2, 863), (3, 1010)],
        )

        # 第 13 格（第 4 行第 1 列 y=898）与第 17 格（第 5 行第 1 列 y=1045）均能直接扫到并免复点选中。
        for target_pos, expected_taps in (((139, 898), 13), ((139, 1045), 17)):
            with self.subTest(target_pos=target_pos):
                act, ctx, clicks, tasks, swipes = self._make_move_action(
                    {target_pos: "脚光+"}, low=False, keys=["脚光+"], ordered=True,
                )
                with patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertTrue(act._select_move_cards(ctx, object(), ["脚光+"], True, "HIF组合选卡"))
                self.assertEqual(len(clicks), expected_taps)
                self.assertEqual(clicks[-1], target_pos)
                self.assertEqual(swipes, [])
                self.assertEqual(tasks, [MOVE])

    def test_high_layout_scrolls_beyond_20_cards_and_stops_on_18th_empty_slot(self):
        # 1) 目标位于第 6 行第 2 列（第 22 格，超出首屏 5 行 20 格）→ 正常下滑 147px 并命中。
        target_content = (286, 457 + 5 * 147)
        act, ctx, clicks, tasks, swipes = self._make_move_action(
            {target_content: "脚光+"}, low=False, rows_per_scroll=(147,), keys=["脚光+"], ordered=True,
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act._select_move_cards(ctx, object(), ["脚光+"], True, "HIF组合选卡"))
        self.assertEqual(swipes, [1])
        self.assertEqual(len(clicks), 20 + 2)
        self.assertEqual(clicks[-1], (286, 457 + 5 * 147 - 147))
        self.assertEqual(tasks, [MOVE])

        # 2) 17 张卡末行仅第 1 列有卡、第 18 格为空位 → 停扫不滚并回选首格 (139, 457)。
        cards_17 = {
            (x, 457 + row * 147): f"卡{row}_{col}+"
            for row in range(4)
            for col, x in enumerate(PRODUCE.ProduceHIF__ProduceCardsAuto.MOVE_COLUMN_X)
        }
        cards_17[(139, 1045)] = "眠気"
        act2, ctx2, clicks2, tasks2, swipes2 = self._make_move_action(
            cards_17, low=False, rows_per_scroll=(147,), keys=["脚光+"], ordered=True,
        )
        act2._read_move_title_stable = lambda _c: cards_17.get(clicks2[-1], "眠気")
        act2._move_cell_empty = lambda _c, pos: pos not in cards_17
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act2._select_move_cards(ctx2, object(), ["脚光+"], True, "HIF组合选卡"))
        self.assertEqual(swipes2, [])
        self.assertEqual(len(clicks2), 17 + 1 + 1)  # 17 实卡 + 第 18 格判空 + 回选首格
        self.assertEqual(clicks2[-1], (139, 457))
        self.assertEqual(tasks2, [MOVE])

    def test_high_layout_list_view_scroll_shift_is_measurable(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto
        rng = np.random.default_rng(11)
        canvas = np.full((1280 + 147 * 6, 720, 3), 40, dtype=np.uint8)
        for row in range(8):
            for x in action.MOVE_COLUMN_X:
                face = cv2.resize(
                    rng.integers(0, 255, (6, 6, 3), dtype=np.uint8), (116, 116), interpolation=cv2.INTER_NEAREST,
                )
                top = action.MOVE_HIGH_ROW0_Y + row * action.MOVE_ROW_PITCH - 58
                canvas[top : top + 116, x - 58 : x + 58] = face

        def frame(offset: int):
            image = np.full((1280, 720, 3), 40, dtype=np.uint8)
            _, y0, _, y1 = action.MOVE_HIGH_LIST_VIEW
            image[y0:y1] = canvas[y0 + offset : y1 + offset]
            return image

        self.assertEqual(COMMON._hif_list_scroll_shift(frame(0), frame(147), 1, action.MOVE_HIGH_LIST_VIEW), 147)

    def test_move_scroll_clears_last_tap_even_when_delta_is_zero(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._move_low_layout = False
        action._move_offset = 0
        action._move_last_tap = (0, (580, 1045))
        frame = _blank_720p(80)
        ctx = NS(tasker=NS(stopping=False))
        action._move_list_image = lambda _c: frame
        action._move_swipe = lambda _c, _d: True
        action._move_settled_image = lambda _c: frame
        with patch.object(COMMON, "_hif_list_scroll_shift", return_value=0):
            self.assertEqual(action._move_scroll(ctx, 1), 0)
        self.assertIsNone(action._move_last_tap)

    def test_select_move_cards_skips_redundant_retap_on_last_cell_but_rechecks_on_reselect(self):
        # 1) multi=False 第 9 格刚读稳「脚光+」即停扫 → 不复点、不复读，直接提交。
        read_calls = []
        act, ctx, clicks, tasks, _ = self._make_move_action({(139, 751): "脚光+"}, low=False, keys=["脚光+"])
        act._read_move_title_stable = lambda _c: read_calls.append(clicks[-1]) or (
            "脚光+" if clicks[-1] == (139, 751) else "基本+"
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act._select_move_cards(ctx, object(), ["脚光+"], True, "HIF组合选卡"))
        self.assertEqual(len(clicks), 9)
        self.assertEqual(len(read_calls), 9)
        self.assertEqual(clicks[-1], (139, 751))
        self.assertEqual(tasks, [MOVE])

        # 2) multi=False ordered 回选早先格 (_move_last_tap != location) → 必须重点击并复读校验。
        read_calls2 = []
        act2, ctx2, clicks2, tasks2, swipes2 = self._make_move_action(
            {(286, 457): "脚光+"}, low=False, rows_per_scroll=(), keys=["不存在+", "脚光+"], ordered=True,
        )
        act2._read_move_title_stable = lambda _c: read_calls2.append(clicks2[-1]) or (
            "脚光+" if clicks2[-1] == (286, 457) else "其他+"
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act2._select_move_cards(ctx2, object(), ["不存在+", "脚光+"], True, "HIF组合选卡"))
        self.assertEqual(len(clicks2), 20 + 1)
        self.assertEqual(len(read_calls2), 20 + 1)
        self.assertEqual(clicks2[-1], (286, 457))
        self.assertEqual(swipes2, [1])
        self.assertEqual(tasks2, [MOVE])

        # 3) multi=True 仅找 1 张且刚停在该格 → 省去冗余看详情点击，仍执行 1 次确认选中点击。
        act3, ctx3, clicks3, tasks3, _ = self._make_move_action(
            {(286, 569): "羽ばたけ！+"}, low=True, keys=["羽ばたけ！+"], ordered=False, multi=True,
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(act3._select_move_cards(ctx3, object(), ["羽ばたけ！+"], False, "HIF保留", picks=1, multi=True))
        self.assertEqual(clicks3, [(139, 569), (286, 569), (286, 569)])
        self.assertEqual(tasks3, [MOVE])

    def test_read_move_title_stable_reuses_ocr_on_ink_mask_iou_under_backlight_flicker(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        # 低帧率红线不变：2 帧稳态、0.2s 轮询步长与滑动参数
        self.assertEqual(action.MOVE_NAME_STABLE_COUNT, 2)
        self.assertEqual(action.CARD_HAND_POLL_INTERVAL, 0.2)
        self.assertEqual(action.MOVE_SWIPE_DURATION, 1000)
        self.assertEqual(action.MOVE_SWIPE_END_HOLD, 350)

        def make_title_frame(seed: int, *, bg: int = 235, ink_w: int = 30, shift_x: int = 0) -> np.ndarray:
            frame = _blank_720p(bg)
            x, y, _w, h = action.HIF_MOVE_NAME_ROI
            x0 = x + 10 + seed * 12 + shift_x
            frame[y + 8 : y + h - 8, x0 : x0 + ink_w] = (30, 30, 30)
            return frame

        frame_old = make_title_frame(0, bg=235)
        frame_new = make_title_frame(2, bg=235)
        # 模拟半透明磨砂详情板背后 3D 舞台光闪烁：背景色整体跳变且加噪（精确字节哈希必不相等），但暗字墨水不变
        frame_new_flicker = make_title_frame(2, bg=212)
        rx, ry, rw, rh = action.HIF_MOVE_NAME_ROI
        bg_mask = frame_new_flicker[ry : ry + rh, rx : rx + rw, 0] >= 130
        frame_new_flicker[ry : ry + rh, rx : rx + rw][bg_mask] = (195, 220, 240)
        frame_diff = make_title_frame(4, bg=235)

        # 1) 同卡背景闪烁：精确 crop_hash 不同，但暗字墨水 IoU=1.0>=0.985 且异于上一卡 → 仅调 1 次 OCR，仍守 2 帧×0.2s
        clock = _FakeClock()
        action._hif_recovery = NS(now=clock.now)
        action._move_prev_title = "パフォーマンスの基本"
        action._move_prev_title_mask = action._move_title_ink_mask(frame_old)
        frames = iter([frame_new, frame_new_flicker])
        waits, ocr_calls = [], []
        ctx = NS(tasker=NS(stopping=False))
        action._hif_screencap = lambda _c: next(frames)
        action._read_hif_move_card_title = lambda _c, img: ocr_calls.append(img) or "リアクションの基本"
        with patch.object(COMMON, "wait_running", lambda _c, s, **_k: (waits.append(s), clock.advance(s), True)[2], create=True):
            self.assertEqual(action._read_move_title_stable(ctx), "リアクションの基本")
        self.assertEqual(len(ocr_calls), 1)
        self.assertEqual(waits, [0.2, 0.2])

        # 2) 首帧残留上一卡旧标题 → 第 2 帧切换新标题跑 OCR → 第 3 帧新标题背光闪烁复用第 2 帧 OCR
        clock2 = _FakeClock()
        action._hif_recovery = NS(now=clock2.now)
        action._move_prev_title = "パフォーマンスの基本"
        action._move_prev_title_mask = action._move_title_ink_mask(frame_old)
        frames2 = iter([frame_old, frame_new, frame_new_flicker])
        ocr_calls2 = []
        action._hif_screencap = lambda _c: next(frames2)
        action._read_hif_move_card_title = lambda _c, img: (
            ocr_calls2.append(1) or ("パフォーマンスの基本" if np.array_equal(img, frame_old) else "リアクションの基本")
        )
        with patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock2.advance(s), True)[1], create=True):
            self.assertEqual(action._read_move_title_stable(ctx), "リアクションの基本")
        self.assertEqual(len(ocr_calls2), 2)

        # 3) 拒绝复用的安全护栏：相邻同名、匹配上一卡掩码(IoU>=0.90)、墨水变化(IoU<0.985)、纯白/纯暗、少暗像素(<80)、非720p、桩对象
        frame_sparse = _blank_720p(235)
        frame_sparse[ry + 10 : ry + 11, rx + 10 : rx + 89] = (30, 30, 30)  # 79px < 80
        self.assertIsNone(action._move_title_ink_mask(frame_sparse))
        self.assertIsNone(action._move_title_ink_mask(_blank_720p(235)))
        self.assertIsNone(action._move_title_ink_mask(_blank_720p(40)))
        self.assertIsNone(action._move_title_ink_mask(np.full((640, 360, 3), 235, dtype=np.uint8)))
        self.assertIsNone(action._move_title_ink_mask(object()))

        frame_slight_shift = make_title_frame(2, bg=235, shift_x=1)  # 29/31 ≈ 0.935 < 0.985
        for label, prev_title, prev_mask, seq in (
            ("duplicate_prev_title", "パフォーマンスの基本", None, [frame_old, frame_old.copy()]),
            ("matches_prev_mask_iou_ge_090", "其他卡名", action._move_title_ink_mask(frame_old), [frame_old, frame_old.copy()]),
            ("ink_shifted_below_0985", "其他卡", None, [frame_new, frame_slight_shift]),
            ("pixel_changed", "其他卡", None, [frame_new, frame_diff, frame_diff.copy()]),
            ("pure_bright", "其他卡", None, [_blank_720p(235), _blank_720p(235)]),
            ("pure_dark", "其他卡", None, [_blank_720p(40), _blank_720p(40)]),
            ("sparse_ink_79px", "其他卡", None, [frame_sparse, frame_sparse.copy()]),
            ("stub_non_ndarray", "其他卡", None, [object(), object()]),
        ):
            with self.subTest(case=label):
                c = _FakeClock()
                action._hif_recovery = NS(now=c.now)
                action._move_prev_title = prev_title
                action._move_prev_title_mask = prev_mask
                it = iter(seq)
                calls = []
                action._hif_screencap = lambda _c, it=it: next(it)
                action._read_hif_move_card_title = lambda _c, _img, calls=calls: (
                    calls.append(1) or (prev_title if label == "duplicate_prev_title" else "脚光+")
                )
                with patch.object(COMMON, "wait_running", lambda _c, s, **_k: (c.advance(s), True)[1], create=True):
                    res = action._read_move_title_stable(ctx)
                self.assertTrue(res)
                self.assertEqual(len(calls), 2)


class LongCardNameOrangePlusBadgeTest(unittest.TestCase):
    """P1 长卡名未强化退化为 upgraded=None 修复：未遮挡整宽卡右下橙红「+」徽标检测。"""

    def _make_action(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._hif_name_index = {
            "タイミングの基本": ["タイミングの基本+"],
            "パフォーマンスの基本": ["パフォーマンスの基本+"],
            "国民的アイドル": ["国民的アイドル+"],
        }
        return action

    def _draw_card_frame(
        self,
        box: list[int],
        *,
        plus_mode: str = "none",
        card_fill: tuple[int, int, int] = (235, 235, 235),
        suggestions_glow: bool = False,
    ) -> np.ndarray:
        frame = _blank_720p(40)
        x, y, w, h = box
        frame[y : y + h, x : x + w] = card_fill
        # 卡图中央加紫色图纹模拟真实基础卡（不触发泛白闪烁判定）
        frame[y + 45 : y + 160, x + 45 : x + w - 45] = (210, 170, 180)
        if suggestions_glow:
            # 模拟建议卡金黄色描边光晕 (G>=165)，不应误判为橙红「+」
            frame[y : y + h, max(0, x + w - 6) : min(720, x + w + 2)] = (60, 195, 250)
        if plus_mode == "heart_cost":
            # 普通体力耗卡右下橙红「+」（严格位于 card_right-22..+2, bottom-94..bottom-79）
            bottom = min(y + h, 1134)
            card_right = min(x + w, int(round(x + w / 2.0)) + 95) if w > 192 else (x + w)
            frame[bottom - 94 : bottom - 79, card_right - 16 : card_right - 2] = (80, 95, 250)
        elif plus_mode == "buff_cost":
            # 集中/好调耗卡偏高橙红「+」(bottom-98..bottom-83)
            bottom = min(y + h, 1134)
            card_right = min(x + w, int(round(x + w / 2.0)) + 95) if w > 192 else (x + w)
            frame[bottom - 98 : bottom - 83, card_right - 16 : card_right - 2] = (90, 95, 250)
        elif plus_mode == "coral_heart_only":
            # 未强化直接耗体卡（-3/-4 珊瑚红心 @ bottom-66..bottom-49，BGR≈(110,105,241)），上方无「+」
            bottom = min(y + h, 1134)
            frame[bottom - 66 : bottom - 49, x + 162 : x + 186] = (110, 105, 241)
        elif plus_mode == "gold_corner_only":
            # SR/SSR 金橙边框角 @ bottom-78..bottom-70（如静かな意志），上方无「+」
            bottom = min(y + h, 1134)
            frame[bottom - 78 : bottom - 70, x + w - 32 : x + w - 10] = (15, 143, 236)
        elif plus_mode == "art_left_red_only":
            # 卡图左侧红/橙元素 @ x_off=-34..-23（如シュプレヒコール红荧光棒），右缘无「+」
            bottom = min(y + h, 1134)
            frame[bottom - 102 : bottom - 84, x + w - 34 : x + w - 23] = (55, 85, 245)
        elif plus_mode == "tiny_noise":
            # 灰区 5px（< 12px 门槛）应保守返回 None
            bottom = min(y + h, 1134)
            frame[bottom - 88 : bottom - 87, x + w - 14 : x + w - 9] = (80, 95, 250)
        return frame

    def _run_identify(self, action, image, box: list[int], ocr_text: str, *, label_right=None):
        # 模拟长卡名占满整卡宽度（x 贴左缘、right 贴右缘），使 _hif_full_name_visible 返回 False。
        text_box = [box[0] + 1, min(box[1] + box[3], 1134) - 28, box[2] - 2, 24]
        ctx = NS(
            run_recognition=lambda *_a, **_k: NS(
                hit=True, filtered_results=[NS(text=ocr_text, box=text_box, score=0.99)],
            )
        )
        action._hif_last_upgraded = None
        key = action._identify_by_name(ctx, image, box, label_right=label_right)
        return key, action._hif_last_upgraded

    def test_unclipped_long_unupgraded_card_resolves_false_instead_of_none(self):
        action = self._make_action()
        box = [483, 884, 188, 250]
        frame = self._draw_card_frame(box, plus_mode="none", suggestions_glow=True)
        key, upgraded = self._run_identify(action, frame, box, "タイミングの基本")
        self.assertEqual(key, "タイミングの基本+")
        self.assertIs(upgraded, False)

    def test_unclipped_unupgraded_card_with_coral_heart_gold_corner_or_left_art_resolves_false(self):
        # 未强化卡带珊瑚红耗体心 (bottom-66..49)、SR/SSR 金橙框角 (bottom-78..70) 或卡图左红斑 (x_off=-34..-23) 均必返 False。
        action = self._make_action()
        box = [483, 884, 188, 250]
        for mode in ("coral_heart_only", "gold_corner_only", "art_left_red_only"):
            with self.subTest(mode=mode):
                frame = self._draw_card_frame(box, plus_mode=mode)
                self.assertIs(action._hif_card_orange_plus_badge(frame, box), False)
                key, upgraded = self._run_identify(action, frame, box, "国民的アイドル")
                self.assertEqual(key, "国民的アイドル+")
                self.assertIs(upgraded, False)

    def test_wide_suggestions_box_clamps_card_right_and_detects_orange_plus(self):
        action = self._make_action()
        wide_box = [472, 872, 210, 262]  # suggestions 光晕框 w=210 > 192
        frame = self._draw_card_frame(wide_box, plus_mode="heart_cost")
        self.assertIs(action._hif_card_orange_plus_badge(frame, wide_box), True)
        key, upgraded = self._run_identify(action, frame, wide_box, "国民的アイドル")
        self.assertEqual(key, "国民的アイドル+")
        self.assertIs(upgraded, True)

    def test_unclipped_long_upgraded_card_with_dropped_plus_resolves_true_for_both_cost_layouts(self):
        action = self._make_action()
        box = [483, 884, 188, 250]
        for mode in ("heart_cost", "buff_cost"):
            with self.subTest(mode=mode):
                frame = self._draw_card_frame(box, plus_mode=mode)
                key, upgraded = self._run_identify(action, frame, box, "国民的アイドル")
                self.assertEqual(key, "国民的アイドル+")
                self.assertIs(upgraded, True)

    def test_clipped_narrow_non720p_flashing_and_grayzone_conservatively_fallback_to_none(self):
        action = self._make_action()
        box = [49, 884, 188, 250]
        normal = self._draw_card_frame(box, plus_mode="none")

        # 1) 被右邻牌遮挡 (clipped=True) -> None
        _, up_clipped = self._run_identify(action, normal, box, "パフォーマンスの基本", label_right=box[0] + 160)
        self.assertIsNone(up_clipped)

        # 2) 窄框 (w < 175) -> None
        _, up_narrow = self._run_identify(action, normal, [49, 884, 170, 250], "パフォーマンスの基本")
        self.assertIsNone(up_narrow)

        # 3) 非 720p 与无图桩 -> None
        _, up_non720 = self._run_identify(action, np.full((640, 360, 3), 235, dtype=np.uint8), box, "タイミングの基本")
        self.assertIsNone(up_non720)
        _, up_stub = self._run_identify(action, object(), box, "タイミングの基本")
        self.assertIsNone(up_stub)

        # 4) 白光淡出帧（抽牌泛白）与 5px 灰区 -> 均保守返 None
        flashing = _blank_720p(250)
        _, up_flash = self._run_identify(action, flashing, box, "タイミングの基本")
        self.assertIsNone(up_flash)

        grayzone = self._draw_card_frame(box, plus_mode="tiny_noise")
        _, up_gray = self._run_identify(action, grayzone, box, "タイミングの基本")
        self.assertIsNone(up_gray)

    def test_single_blue_plus_customized_unupgraded_card_rechecked_against_orange_badge(self):
        action = self._make_action()
        box = [265, 884, 188, 250]
        unupgraded_frame = self._draw_card_frame(box, plus_mode="none", suggestions_glow=True)

        # 1) 未强化单蓝 +（含半角 +、全角 ＋ 与空格）：无橙红 + 徽标明确返 False → 纠正为 upgraded=False
        for ocr_text in ("タイミングの基本+", "タイミングの基本＋", "タイミングの基本 + "):
            with self.subTest(ocr_text=ocr_text):
                action = self._make_action()
                key, upgraded = self._run_identify(action, unupgraded_frame, box, ocr_text)
                self.assertEqual(key, "タイミングの基本+")
                self.assertIs(upgraded, False)

        # 2) 多 + 记 temp_support=True，按橙红 + 徽标区分真强化与临时支援（非实图/遮挡保持 True）
        upgraded_frame_multi = self._draw_card_frame(box, plus_mode="heart_cost")
        for multi_plus in ("国民的アイドル++", "国民的アイドル+++", "国民的アイドル＋＋"):
            with self.subTest(multi_plus=multi_plus):
                action = self._make_action()
                key, upgraded = self._run_identify(action, unupgraded_frame, box, multi_plus)
                self.assertEqual(key, "国民的アイドル+")
                self.assertIs(upgraded, False)
                self.assertIs(action._hif_last_temp_support, True)

                action_up = self._make_action()
                key_up, upgraded_up = self._run_identify(action_up, upgraded_frame_multi, box, multi_plus)
                self.assertEqual(key_up, "国民的アイドル+")
                self.assertIs(upgraded_up, True)
                self.assertIs(action_up._hif_last_temp_support, True)

                action_stub = self._make_action()
                _, upgraded_stub = self._run_identify(action_stub, object(), box, multi_plus)
                self.assertIs(upgraded_stub, True)
                self.assertIs(action_stub._hif_last_temp_support, True)

        # 3) 真强化单 + 卡（含橙红徽标）→ 复核返回 True，保持 upgraded=True
        for mode in ("heart_cost", "buff_cost"):
            with self.subTest(mode=mode):
                action = self._make_action()
                upgraded_frame = self._draw_card_frame(box, plus_mode=mode)
                key, upgraded = self._run_identify(action, upgraded_frame, box, "国民的アイドル+")
                self.assertEqual(key, "国民的アイドル+")
                self.assertIs(upgraded, True)

        # 4) 遮挡、窄框、非720p、桩对象、抽牌白光、灰区(5px) → 均保守保留 upgraded=True
        for label, img, target_box, lr in (
            ("clipped", unupgraded_frame, box, box[0] + 150),
            ("narrow", unupgraded_frame, [265, 884, 170, 250], None),
            ("non720p", np.full((640, 360, 3), 235, dtype=np.uint8), box, None),
            ("stub", object(), box, None),
            ("flashing", _blank_720p(250), box, None),
            ("grayzone", self._draw_card_frame(box, plus_mode="tiny_noise"), box, None),
        ):
            with self.subTest(fallback=label):
                action = self._make_action()
                _, upgraded = self._run_identify(action, img, target_box, "タイミングの基本+", label_right=lr)
                self.assertIs(upgraded, True)


class PlayMismatchResetDecideLogTest(unittest.TestCase):
    """P2 _play_hif_card 卡位重认拦截后重置 decide 日志去重槽，避免重复计数延迟串到下一决策。"""

    def test_mismatch_resets_decide_log_slot_without_clearing_other_slots(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._reset_hif_recognition()
        hand = [
            ([18, 884, 188, 250], 0.96),
            ([142, 884, 188, 250], 0.95),
            ([390, 884, 188, 250], 0.94),
            ([513, 884, 188, 250], 0.95),
        ]
        action._hif_bind_hand(hand)

        logged = []
        fake_logger = NS(info=logged.append, debug=lambda *_: None, warning=lambda *_: None)
        ctx = NS(tasker=NS(stopping=False))
        action._hif_screencap = lambda _c: object()
        # 模拟槽 3 漏检引发卡位不一致（_hif_preview_box 返回 None）
        action._hif_frame_boxes = lambda _c, _img: [hand[0], hand[1], hand[3]]

        with patch.object(_MODS["battle_decision"], "logger", fake_logger), \
                patch.object(_MODS["battle_recognition"], "logger", fake_logger):
            action._hif_log_changed("decide", "HIF出牌决策: 选择=あなたがくれた夢+")
            action._hif_log_changed("other", "其他槽")
            self.assertIn("decide", action._hif_log_last)

            self.assertFalse(action._play_hif_card(ctx, hand[2][0]))
            self.assertNotIn("decide", action._hif_log_last)
            self.assertIn("other", action._hif_log_last)

            # 重认恢复同手牌后重新决策应立即打印，下一条新决策不再尾注「（上一条重复1次已省略）」
            action._hif_log_changed("decide", "HIF出牌决策: 选择=あなたがくれた夢+")
            action._hif_log_changed("decide", "HIF出牌决策: 选择=存在感+")

        decide_msgs = [m for m in logged if m.startswith("HIF出牌决策:")]
        self.assertEqual(
            decide_msgs,
            [
                "HIF出牌决策: 选择=あなたがくれた夢+",
                "HIF出牌决策: 选择=あなたがくれた夢+",
                "HIF出牌决策: 选择=存在感+",
            ],
        )


class ExchangeEmpty12SkipAndReuseBeforeTest(unittest.TestCase):
    """P2 交换页 <=11 卡 0ms 免滑 + 满 12 格首次下滑复用 pre_image（零时序/稳态压缩）。"""

    def _make_exchange_frame(self, filled_count: int, *, disabled_indices: set[int] = ()) -> np.ndarray:
        frame = _blank_720p(30)
        rng = np.random.default_rng(17)
        for idx in range(filled_count):
            x, y = DECK.ProduceHIF__ProduceHIFExchangeAuto.CARD_GRID[idx]
            if idx in disabled_indices:
                # 置灰不可选卡（q98∈[45,165], q999<=190, std>=8）
                patch = rng.integers(55, 130, (112, 112, 3), dtype=np.uint8)
            else:
                patch = rng.integers(140, 255, (112, 112, 3), dtype=np.uint8)
            frame[y - 56 : y + 56, x - 56 : x + 56] = patch
        return frame

    def test_exchange_skips_scroll_when_12th_slot_is_empty(self):
        action = DECK.ProduceHIF__ProduceHIFExchangeAuto()
        # 低帧率滑动/稳态参数严禁改动
        self.assertEqual(action.SWIPE_DURATION, 1000)
        self.assertEqual(action.SWIPE_END_HOLD, 350)
        self.assertEqual(action.SCROLL_SETTLE_POLL_INTERVAL, 0.25)

        frame_11 = self._make_exchange_frame(11)
        clicks, swipes = [], []
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: None)),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[]),
        )
        action._has_exchange_icon = lambda _c, _img: True
        action._replacement_targets = lambda _c: ["不存在目标", action.TARGET]
        action._swap_out_options = lambda _c: {}
        action._customized_card = lambda _img: False
        action._list_image = lambda _c: frame_11
        action._wait_stable_name = lambda _c: (frame_11, "思考の基本" if clicks[-1] == action.CARD_GRID[0] else "其他卡+")
        action._swipe_list = lambda _c, d: swipes.append(d) or True
        with patch.object(DECK.ProduceHIF__ProduceHIFCardSwapAuto, "_delete_card_exchange_count", 0), \
                patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(action, "_confirm_exchange", return_value=True) as confirm:
            self.assertTrue(action.run(ctx, None))
        self.assertEqual(swipes, [])
        self.assertEqual(len(clicks), 11 + 1)  # 仅扫前 11 格 + 回选第 1 格，第 12 空位不点、0 下滑
        confirm.assert_called_once()

    def test_exchange_reuses_12th_slot_pre_image_for_disabled_and_enabled_scroll_without_extra_screencap(self):
        # 场景 A：满 12 格且第 12 格置灰（如第 4 天眠気）→ 不点第 12 格，且跳过零位移下滑（省 ~2.4s）
        action = DECK.ProduceHIF__ProduceHIFExchangeAuto()
        frame_12_disabled = self._make_exchange_frame(12, disabled_indices={11})
        clicks, list_img_calls, scroll_before_imgs, swipes = [], [0], [], []
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: None)),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[]),
        )
        action._has_exchange_icon = lambda _c, _img: True
        action._replacement_targets = lambda _c: ["不存在目标", action.TARGET]
        action._swap_out_options = lambda _c: {}
        action._customized_card = lambda _img: False
        action._list_image = lambda _c: (list_img_calls.__setitem__(0, list_img_calls[0] + 1), frame_12_disabled)[1]
        action._wait_stable_name = lambda _c: (
            frame_12_disabled,
            "思考の基本" if clicks[-1] == action.CARD_GRID[0] else "其他卡+",
        )
        action._swipe_list = lambda _c, d: swipes.append(d) or True
        action._settled_list_image = lambda _c: frame_12_disabled
        action._scroll_shift = lambda before, _after, _d: (scroll_before_imgs.append(before), 0)[1]

        with patch.object(DECK.ProduceHIF__ProduceHIFCardSwapAuto, "_delete_card_exchange_count", 0), \
                patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(action, "_confirm_exchange", return_value=True) as confirm:
            self.assertTrue(action.run(ctx, None))
        confirm.assert_called_once()
        self.assertEqual(swipes, [])
        self.assertEqual(scroll_before_imgs, [])
        # 1(入场图标检查) + 12(12 格 pre_image) = 13，0 下滑、0 额外截屏！
        self.assertEqual(list_img_calls[0], 13)
        self.assertIsNone(getattr(action, "_scroll_prefetched_before", None))

        # 场景 B：满 12 格且第 12 格正常可选并有第 4 行 → 首次下滑复用第 12 格点击后稳定帧；次次下滑正常重截
        action2 = DECK.ProduceHIF__ProduceHIFExchangeAuto()
        frame_pre = self._make_exchange_frame(12)
        frame_post12 = self._make_exchange_frame(12)
        frame_row4 = self._make_exchange_frame(12)
        clicks2, list_calls2, before_seen2 = [], [0], []
        ctx2 = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: clicks2.append((x, y)) or NS(wait=lambda: None)),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[]),
        )
        action2._has_exchange_icon = lambda _c, _img: True
        action2._replacement_targets = lambda _c: ["不存在目标", action2.TARGET]
        action2._swap_out_options = lambda _c: {}
        action2._customized_card = lambda _img: False
        action2._list_image = lambda _c: (
            list_calls2.__setitem__(0, list_calls2[0] + 1),
            frame_pre if getattr(action2, "_list_offset", 0) == 0 else frame_row4,
        )[1]
        action2._wait_stable_name = lambda _c: (
            frame_post12 if clicks2[-1] == action2.CARD_GRID[11] else frame_pre,
            "思考の基本" if clicks2[-1] == (139, 1032) else "其他卡+",
        )
        action2._swipe_list = lambda _c, _d: True
        action2._settled_list_image = lambda _c: frame_row4
        deltas = iter([103, 0])
        action2._scroll_shift = lambda before, _after, _d: (before_seen2.append(before), next(deltas, 0))[1]

        with patch.object(DECK.ProduceHIF__ProduceHIFCardSwapAuto, "_delete_card_exchange_count", 0), \
                patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(action2, "_confirm_exchange", return_value=True) as confirm2:
            self.assertTrue(action2.run(ctx2, None))
        confirm2.assert_called_once()
        # 首次下滑复用第 12 格稳定帧 frame_post12，第 2 次下滑重新截 frame_row4
        self.assertEqual(len(before_seen2), 2)
        self.assertIs(before_seen2[0], frame_post12)
        self.assertIs(before_seen2[1], frame_row4)
        # 1(入场) + 12(第0页) + 0(首次下滑复用!) + 4(第4行) + 1(第2次下滑重截) = 18
        self.assertEqual(list_calls2[0], 18)

        # 场景 C：_wait_stable_name 返回非 720p 桩对象时，仍回退复用第 12 格 720p pre_image，且 2 参 _scroll_list 桩兼容
        action3 = DECK.ProduceHIF__ProduceHIFExchangeAuto()
        clicks3, list_calls3, before_seen3 = [], [0], []
        ctx3 = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: clicks3.append((x, y)) or NS(wait=lambda: None)),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[]),
        )
        action3._has_exchange_icon = lambda _c, _img: True
        action3._replacement_targets = lambda _c: ["不存在目标", action3.TARGET]
        action3._swap_out_options = lambda _c: {}
        action3._customized_card = lambda _img: False
        action3._list_image = lambda _c: (list_calls3.__setitem__(0, list_calls3[0] + 1), frame_pre)[1]
        action3._wait_stable_name = lambda _c: (
            object(),
            "思考の基本" if clicks3[-1] == action3.CARD_GRID[0] else "其他卡+",
        )
        action3._swipe_list = lambda _c, _d: True
        action3._settled_list_image = lambda _c: frame_pre
        action3._scroll_shift = lambda before, _after, _d: (before_seen3.append(before), 0)[1]

        with patch.object(DECK.ProduceHIF__ProduceHIFCardSwapAuto, "_delete_card_exchange_count", 0), \
                patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(action3, "_confirm_exchange", return_value=True) as confirm3:
            self.assertTrue(action3.run(ctx3, None))
        confirm3.assert_called_once()
        self.assertEqual(len(before_seen3), 1)
        self.assertIs(before_seen3[0], frame_pre)
        self.assertEqual(list_calls3[0], 13)


class DrinkDetailPrefilterAndMergedScanTest(unittest.TestCase):
    """P1 _is_drink_detail_open 白钮预筛、双 3 帧采样合并与 after_count==0 立即停扫。"""

    def test_drink_detail_white_button_prefilter_blocks_normal_frames_and_passes_open_and_stubs(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()

        # 1) 普通 720p 暗色/彩色舞台帧 → 0 次 OCR 直接返 False
        ocr_calls = []
        ctx = NS(
            run_recognition=lambda *_a, **_k: ocr_calls.append(1) or NS(
                hit=True,
                filtered_results=[
                    NS(text="キャンセル", box=[140, 1160, 140, 40]),
                    NS(text="使う", box=[460, 1160, 80, 40]),
                ],
            )
        )
        dark_frame = _blank_720p(40)
        self.assertFalse(action._is_drink_detail_open(ctx, dark_frame))
        self.assertEqual(ocr_calls, [])

        # 高饱和亮粉/黄光 (max-min > 30) 非白钮 → 0 次 OCR
        bright_pink = _blank_720p((225, 225, 255))
        bright_pink[1145:1215, 115:315] = (180, 225, 255)
        self.assertFalse(action._is_drink_detail_open(ctx, bright_pink))
        self.assertEqual(ocr_calls, [])

        # 2) 精确 0.35 边界（70×200=14000 像素：4899 拦截 / 4900 透传 OCR；且抗 0.90x 压暗）
        x0, y0, x1, y1 = action.DRINK_DETAIL_CANCEL_BUTTON_BOX
        h_box, w_box = y1 - y0, x1 - x0
        below = _blank_720p(40)
        buf_below = np.full((h_box * w_box, 3), 40, dtype=np.uint8)
        buf_below[:4899] = (245, 245, 245)
        below[y0:y1, x0:x1] = buf_below.reshape(h_box, w_box, 3)
        self.assertFalse(action._is_drink_detail_open(ctx, below))
        self.assertEqual(ocr_calls, [])

        at_thresh = _blank_720p(40)
        buf_at = np.full((h_box * w_box, 3), 40, dtype=np.uint8)
        buf_at[:4900] = (205, 208, 210)
        at_thresh[y0:y1, x0:x1] = buf_at.reshape(h_box, w_box, 3)
        self.assertTrue(action._is_drink_detail_open(ctx, at_thresh))
        self.assertEqual(len(ocr_calls), 1)

        # 3) 真实开窗白钮占比 (~0.70) → 透传 OCR 命中返回 True
        open_frame = _blank_720p(40)
        open_frame[1150:1210, 120:305] = (248, 248, 248)
        self.assertTrue(action._is_drink_detail_open(ctx, open_frame))
        self.assertEqual(len(ocr_calls), 2)

        # 4) 非 720p / 无图测试桩 → 透传 OCR 不破坏单测
        for stub in (None, object(), "battle", np.full((640, 360, 3), 20, dtype=np.uint8)):
            before_n = len(ocr_calls)
            self.assertTrue(action._is_drink_detail_open(ctx, stub))
            self.assertEqual(len(ocr_calls), before_n + 1)

    def _setup_merged_drink_action(self, frame_provider, *, max_uses_policy=-1):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.hif_battle_number = 2
        action._drink_disabled_names = set()
        action._drink_imported_names = ["ブーストエキス", "初星黒酢"]
        action._drink_catalog_by_key = {
            COMMON._hif_drink_name_key(n): n for n in ("ブーストエキス", "初星黒酢")
        }
        action._drink_first_battle_policy = {"enabled": True, "max_uses": max_uses_policy, "unconfigured_max_uses": -1}
        action._drinks_unavailable = False
        action._drink_prescreen_image = lambda _c: None

        caps = [0]
        recos = []

        def screencap():
            caps[0] += 1
            return frame_provider()

        def recognize(node, image):
            recos.append(node)
            if node == DRINK_RING:
                hits = [r for r in image["rings"] if r.score >= 0.8]
                return NS(hit=bool(hits), all_results=image["rings"], filtered_results=hits)
            if node == DRINK_CUP:
                return NS(hit=bool(image["cups"]), all_results=image["cups"], filtered_results=image["cups"])
            raise AssertionError(f"unexpected node {node}")

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=screencap))),
            ),
            run_recognition=recognize,
        )
        return action, ctx, caps, recos

    def test_merged_scan_empty_bar_uses_single_3_frames_and_preserves_pre_delay(self):
        empty = _drink_bar_frame((), (27, 111, 197, 282))
        action, ctx, caps, recos = self._setup_merged_drink_action(lambda: empty)
        self.assertEqual(action.DRINK_ACTION_PRE_DELAY, 3.0)
        self.assertEqual(action.DRINK_LIST_INITIAL_STABLE_COUNT, 3)

        waits = []
        clock = _FakeClock()
        action._hif_recovery = NS(now=clock.now)
        with patch.object(COMMON, "wait_running", lambda _c, s, **_k: (waits.append(s), clock.advance(s), True)[2], create=True):
            used = action._consume_battle_drinks(ctx, ["初星黒酢"], "test", max_uses=1, remember_absent=True)
        self.assertFalse(used)
        # 空栏 1 帧预筛跳过 3.0s 延迟，复用首帧共 3 帧稳态确认
        self.assertNotIn(3.0, waits)
        self.assertEqual(caps[0], 3)
        self.assertEqual(recos.count(DRINK_RING), 3)
        self.assertEqual(recos.count(DRINK_CUP), 3)
        self.assertEqual(action._drink_absent_names, {"初星黒酢"})

    def test_merged_scan_1_to_0_stops_immediately_without_extra_empty_bar_rescan(self):
        state = {"bottles": 1}

        def bar_frame():
            if state["bottles"] == 1:
                return _drink_bar_frame((27,), (111, 197, 282))
            return _drink_bar_frame((), (27, 111, 197, 282))

        action, ctx, caps, recos = self._setup_merged_drink_action(bar_frame)
        action._open_drink_detail = lambda *_a: True
        action._read_battle_drink_identity = lambda _c: ("ブーストエキス", "ブーストエキス")
        action._wait_for_battle_drink_return = lambda _c: True

        def use_drink(_c):
            state["bottles"] = 0
            return True

        action._use_drink = use_drink
        clock = _FakeClock()
        action._hif_recovery = NS(now=clock.now)
        with patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s), True)[1], create=True):
            # max_uses=4，喝完后 after_count==0 应立停：1(前置快检) + 3(初扫) + 3(用后校验) = 7 帧！
            used = action._consume_battle_drinks(ctx, ["ブーストエキス"], "test", max_uses=4)
        self.assertTrue(used)
        self.assertEqual(caps[0], 7)
        self.assertEqual(recos.count(DRINK_RING), 7)
        self.assertEqual(action._drink_used_counts, {"ブーストエキス": 1})
        self.assertTrue(action._last_drink_consume_completed)

    def test_merged_scan_2_to_1_to_0_reuses_post_use_boxes_and_stops_on_zero(self):
        inv = ["ブーストエキス", "初星黒酢"]

        def bar_frame():
            xs = (27, 111, 197, 282)
            return _drink_bar_frame(xs[: len(inv)], xs[len(inv) :])

        action, ctx, caps, _recos = self._setup_merged_drink_action(bar_frame)
        action._open_drink_detail = lambda *_a: True
        action._read_battle_drink_identity = lambda _c: (inv[0], inv[0])
        action._wait_for_battle_drink_return = lambda _c: True
        action._use_drink = lambda _c: (inv.pop(0), True)[1]

        clock = _FakeClock()
        action._hif_recovery = NS(now=clock.now)
        with patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s), True)[1], create=True):
            used = action._consume_battle_drinks(ctx, ["ブーストエキス", "初星黒酢"], "test", max_uses=4)
        self.assertTrue(used)
        # 1(前置快检) + 3(初扫2瓶) + 3(2->1校验并复用为第2轮输入) + 3(1->0校验后立即停扫) = 10 帧
        self.assertEqual(caps[0], 10)
        self.assertEqual(action._drink_used_counts, {"ブーストエキス": 1, "初星黒酢": 1})

    def test_merged_scan_uncertain_weak_slot_still_falls_back_and_refuses_to_click(self):
        # 槽 0 弱命中 0.77 且无空杯，槽 1/2 命中，槽 3 空杯 → 3 帧稳态无法确认四槽，须回退 _battle_drink_boxes 拒判。
        uncertain = _drink_bar_frame((111, 197), (282,), weak_xs=((27, 0.77),))
        action, ctx, caps, _ = self._setup_merged_drink_action(lambda: uncertain)
        action._open_drink_detail = lambda *_a: self.fail("不确定槽位严禁点开饮料")

        clock = _FakeClock()
        action._hif_recovery = NS(now=clock.now)
        with patch.object(COMMON, "wait_running", lambda _c, s, **_k: (clock.advance(s), True)[1], create=True):
            used = action._consume_battle_drinks(ctx, ["ブーストエキス"], "test", max_uses=1)
        self.assertFalse(used)
        # 1(前置快检不确定) + 3(稳态返 None) + 10(首次 _battle_drink_boxes) + 10(重试 _battle_drink_boxes) = 24 帧，绝不误计数。
        self.assertEqual(caps[0], 24)

    def test_patched_after_count_zero_also_stops_immediately_without_empty_rescan(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.hif_battle_number = 2
        action._drink_disabled_names = set()
        action._drinks_unavailable = False
        action._drink_prescreen_image = lambda _c: None
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._wait_for_battle_drink_return = lambda _c: True
        action._open_drink_detail = lambda *_a: True
        action._read_battle_drink_identity = lambda _c: ("ブーストエキス", "ブーストエキス")
        action._use_drink = lambda _c: True
        box_calls = []
        seq = iter([[[27, 1165, 70, 70]], []])
        action._battle_drink_boxes = lambda _c: box_calls.append(1) or next(seq)
        ctx = NS(tasker=NS(stopping=False))
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._consume_battle_drinks(ctx, ["ブーストエキス"], "test", max_uses=4))
        self.assertEqual(len(box_calls), 2)  # 仅用前 1 次 + 用后 1 次，不再空扫第 3 次


class WaitUntilPlayableSkipHitOptimizationTest(unittest.TestCase):
    """P1 _wait_until_playable 在 skip_hit 帧跳过 BattleEnd/ChooseMoveCards，且严守 1s 步长与 3 连稳。"""

    def test_skip_hit_frames_skip_battle_end_and_move_cards_and_keep_1s_poll_step(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        self.assertEqual(action.SKIP_STABLE_COUNT, 3)

        frames = ["skip", "skip", "skip"]
        idx = {"n": -1}
        called_nodes = []
        move_calls = []
        waits = []
        clock = _FakeClock(10.0)

        def screencap():
            idx["n"] += 1
            return frames[min(idx["n"], len(frames) - 1)]

        def reco(node, img, pipeline_override=None):
            called_nodes.append(node)
            if node == SKIP:
                return NS(hit=(img == "skip"))
            return NS(hit=False, best_result=None)

        ctx = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=screencap)))),
            run_recognition=reco,
        )
        action._handle_move_cards = lambda _c, _img: move_calls.append(1) or False

        with patch.object(PRODUCE._hif_recovery, "now", clock.now), \
                patch.object(COMMON, "_hif_retry_network", return_value=False), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (waits.append(s), clock.advance(s), True)[2], create=True):
            self.assertTrue(action._wait_until_playable(ctx, confirmation_count=3))

        self.assertEqual(called_nodes, [SKIP, SKIP, SKIP])
        self.assertNotIn(BATTLE_END, called_nodes)
        self.assertNotIn(CHOOSE, called_nodes)
        self.assertEqual(move_calls, [])
        self.assertEqual(waits, [action.SKIP_OK_SLEEP, action.SKIP_OK_SLEEP])

    def test_single_battle_end_before_skip_resets_counter_and_restores_1s_wait(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        frames = ["end1", "skip", "skip", "skip"]
        idx = {"n": -1}
        end_calls = []
        move_calls = []
        waits = []
        clock = _FakeClock(10.0)

        def screencap():
            idx["n"] += 1
            return frames[min(idx["n"], len(frames) - 1)]

        def reco(node, img, pipeline_override=None):
            if node == SKIP:
                return NS(hit=(img == "skip"))
            if node == BATTLE_END:
                end_calls.append(img)
                return NS(hit=(img == "end1"), best_result=None)
            return NS(hit=False, best_result=None)

        ctx = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=screencap)))),
            run_recognition=reco,
        )
        action._handle_move_cards = lambda _c, img: move_calls.append(img) or False

        with patch.object(PRODUCE._hif_recovery, "now", clock.now), \
                patch.object(COMMON, "_hif_retry_network", return_value=False), \
                patch.object(COMMON, "wait_running", lambda _c, s, **_k: (waits.append(s), clock.advance(s), True)[2], create=True):
            self.assertTrue(action._wait_until_playable(ctx, confirmation_count=3))

        # 仅在非 skip 帧调用 BattleEnd 与 _handle_move_cards；skip 帧清零 battle_end_count 并保持 SKIP_OK_SLEEP 步长。
        self.assertEqual(end_calls, ["end1"])
        self.assertEqual(move_calls, ["end1"])
        self.assertEqual(waits, [0.2, action.SKIP_OK_SLEEP, action.SKIP_OK_SLEEP])


if __name__ == "__main__":
    unittest.main()
