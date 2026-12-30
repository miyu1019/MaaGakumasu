"""Wave 2 战斗动作层（battle_recognition / battle_drink）像素加固与 Run #3 专项回归测试。"""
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

from extensions.hif import battle_vision as bv  # noqa: E402
from extensions.hif import hud_vision as hv  # noqa: E402
from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
RECO = _MODS["battle_recognition"]
DRINK = _MODS["battle_drink"]
PRODUCE = _MODS["produce"]

COMMON.STRATEGY_V2_CONFIG_PATH = str(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json")

SKIP_NODE = "ProduceHIF__ProduceRecognitionSkipRound"
CARDS_NODE = "ProduceHIF__ProduceRecognitionCards"
SCORE_NODE = "ProduceHIF__ProduceRecognitionScore"
DRINK_RING = "ProduceHIF__ProduceCheckDrinkButton"
DRINK_CUP = "ProduceHIF__ProduceDrinkEmptySlot"


class _FakeClock:
    def __init__(self, start: float = 100.0):
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += float(dt)
        return self.t


def _frame(fill: int | tuple[int, int, int] = 60) -> np.ndarray:
    return np.full((bv.FRAME_HEIGHT, bv.FRAME_WIDTH, 3), fill, dtype=np.uint8)


def _draw_detail_panel(img: np.ndarray, *, top: int = 445, bottom: int = 812) -> None:
    left, right = 90, 632
    gray = (205, 205, 205)
    img[top:bottom, left:right] = (248, 248, 248)
    img[top : top + 2, left:right] = gray
    img[top:bottom, left + 1 : left + 5] = gray
    img[top:bottom, left + 534 : left + 538] = gray
    img[top + 20 : top + 38, left + 70 : left + 190] = (30, 30, 30)


def _draw_square_grid_row(img: np.ndarray, cy: int, *, cols=(139, 286, 433, 580), scale: float = 1.0) -> None:
    size = 132
    half = size // 2
    card_bg = tuple(int(round(v * scale)) for v in (230, 225, 220))
    border = tuple(int(round(v * scale)) for v in (50, 55, 65))
    for cx in cols:
        x0, y0 = cx - half, cy - half
        img[y0 : y0 + size, x0 : x0 + size] = border
        img[y0 + 3 : y0 + size - 3, x0 + 3 : x0 + size - 3] = card_bg


def _draw_hand_card(
    img: np.ndarray,
    box: list[int],
    *,
    nameplate_bgr: tuple[int, int, int] = (242, 242, 242),
    ink_x0_off: int = 58,
    ink_w: int = 72,
    blue_plus: bool = False,
) -> None:
    bx, by, bw, bh = box
    rng = np.random.default_rng(7)
    img[by : by + bh, bx : bx + bw] = rng.integers(50, 175, size=(bh, bw, 3), dtype=np.uint8)
    bot = min(bv.FRAME_HEIGHT, by + bh, 1134)
    img[bot - 28 : bot - 4, bx + 4 : bx + bw - 4] = nameplate_bgr
    ix0 = bx + ink_x0_off
    ix1 = min(bx + bw - 6, ix0 + ink_w)
    img[bot - 22 : bot - 10, ix0:ix1:2] = (30, 30, 30)
    if blue_plus:
        px0 = min(bx + bw - 18, ix1 + 2)
        img[bot - 22 : bot - 10, px0 : px0 + 10] = (238, 165, 35)


def _draw_turn_digit(img: np.ndarray, *, kind: str = "seven", x_off: int = 16, width: int = 24) -> None:
    rx, ry, _rw, _rh = RECO.BattleRecognitionMixin.TURN_COUNT_ROI
    x0 = rx + x_off
    y0 = ry + 6
    if kind == "seven":
        img[y0 : y0 + 7, x0 : x0 + width] = (250, 250, 250)
        for row in range(7, 32):
            col = x0 + max(0, width - 6 - int((row - 7) * 0.45))
            img[y0 + row, col : col + 5] = (250, 250, 250)
    elif kind == "one":
        cx = x0 + width // 2
        img[y0 : y0 + 32, cx - 3 : cx + 3] = (250, 250, 250)


def _make_action(profession: str = "集中"):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._load_config(profession)
    action._reset_hif_recognition()
    action._reset_battle_upgrade_memory()
    action._last_turn_count = 7
    action._extra_turn_read_confirmed = True
    action._pending_extra_turns = 0
    action._extra_rollover_reserve = None
    return action


class DetailGreenLineBleedP0Tests(unittest.TestCase):
    """BT-P0-2：详情绿字区严格内缩至白板内部、删除无保护 probe 回退并要求白底+翠绿墨水。"""

    def test_text_region_clamped_to_y812_and_blocks_stage_bleed_and_non_panel(self):
        action = _make_action()
        img = _frame(55)
        _draw_detail_panel(img, top=445, bottom=812)
        # 面板内 2 行真实翠绿定制文字（BGR≈[135, 196, 98]，b-r=37>=15, g=196<=215）
        img[599:615, 180:360:2] = (135, 196, 98)
        img[779:795, 180:380:2] = (135, 196, 98)
        # 面板下缘 y=813..829 舞台绿光渗漏（旧 y1=830 会产生第 3 条幽灵绿带）
        img[813:829, 120:600] = (135, 196, 98)

        region = action._locate_detail_text_region(img)
        self.assertIsNotNone(region)
        x0, y0, x1, y1 = region
        self.assertEqual(x0, 108)
        self.assertEqual(x1, 612)
        self.assertEqual(y1, 812)
        self.assertGreaterEqual(y0, 495)

        rois = action._find_detail_green_line_rois(img, region)
        self.assertEqual(len(rois), 2)
        for rx, ry, rw, rh in rois:
            self.assertLessEqual(ry + rh, 812)
            self.assertGreaterEqual(rx, 108)
            self.assertLessEqual(rx + rw, 612)

        # 删除旧 L507-509 无保护 probe>=0.40 回退：大面积亮白非面板帧必须返回 None
        non_panel = _frame(50)
        non_panel[300:825, 100:620] = (235, 235, 235)
        self.assertIsNone(action._locate_detail_text_region(non_panel))

    def test_green_line_requires_emerald_ink_and_55pct_neutral_white_background(self):
        action = _make_action()
        img = _frame(55)
        _draw_detail_panel(img, top=445, bottom=812)
        region = action._locate_detail_text_region(img)
        self.assertIsNotNone(region)

        # 1) 纯黄绿/荧光棒色 (b=55, g=195, r=55 -> b-r=0 < 15) 与亮荧光绿 (g=230 > 215) 均拒收
        bad_colors = _frame(55)
        _draw_detail_panel(bad_colors, top=445, bottom=812)
        bad_colors[560:576, 180:360:2] = (55, 195, 55)
        bad_colors[640:656, 180:360:2] = (178, 226, 128)
        self.assertEqual(action._find_detail_green_line_rois(bad_colors, region), [])

        # 2) 非白底彩带上的翠绿像素 (<55% 中性白背景) 必须拒收
        dark_band = _frame(55)
        _draw_detail_panel(dark_band, top=445, bottom=812)
        dark_band[550:590, 108:612] = (120, 140, 185)
        dark_band[562:578, 180:360:2] = (135, 196, 98)
        self.assertEqual(action._find_detail_green_line_rois(dark_band, region), [])


class Wave1DelegationAndVisualHardeningTests(unittest.TestCase):
    """Wave 1 去重委托（橙 + / 蓝 + / 完整短名）与 Live P1/P2 像素加固测试。"""

    def test_orange_plus_and_temp_support_blue_plus_delegate_to_battle_vision(self):
        box = [18, 884, 188, 250]
        # 压暗卡名条 (name_p75 < 210) 下橙红 '+' 与蓝 '+' 均保守返回 None（不误判 False）
        dim = _frame(40)
        _draw_hand_card(dim, box, nameplate_bgr=(140, 140, 140))
        self.assertIsNone(RECO.BattleRecognitionMixin._hif_card_orange_plus_badge(dim, box))
        self.assertIsNone(RECO.BattleRecognitionMixin._detect_temp_support_blue_plus(dim, box, box[0] + box[2]))

        # 宽 suggestions 光晕框传递原 box 右缘时自动裁剪到规范卡右缘，隔离卡外青蓝背景
        wide_box = [472, 872, 210, 262]
        frame_halo = _frame(40)
        _draw_hand_card(frame_halo, [483, 878, 188, 250], blue_plus=False)
        # 在卡外光晕带 x=672..681 涂高饱和蓝色，旧未规范化逻辑会误报 True
        frame_halo[1100:1120, 672:682] = (240, 170, 35)
        self.assertIs(
            RECO.BattleRecognitionMixin._detect_temp_support_blue_plus(
                frame_halo, wide_box, wide_box[0] + wide_box[2], allow_clipped=True, yolo_label="suggestions",
            ),
            False,
        )

        # 真实临时支援蓝 '+' 位于暗字右侧 -> 返回 True
        frame_blue = _frame(40)
        _draw_hand_card(frame_blue, box, blue_plus=True)
        self.assertIs(RECO.BattleRecognitionMixin._detect_temp_support_blue_plus(frame_blue, box, box[0] + box[2]), True)

    def test_full_name_visible_blocks_flash_and_trailing_ink_and_accepts_clean_short_name(self):
        box = [100, 884, 188, 250]
        roi = [100, 1102, 188, 32]
        text_box = [156, 1104, 76, 26]
        res = NS(text="アドリブ", box=text_box)

        clean = _frame(50)
        _draw_hand_card(clean, box, ink_x0_off=60, ink_w=68)
        self.assertTrue(RECO.BattleRecognitionMixin._hif_full_name_visible(clean, box, roi, res))

        # 仅在紧右侧 10px 留白处放 12% 蓝/暗 '+' 笔画（旧 cv2.mean > 225 会误放行）-> 必须拦截
        with_plus_ink = clean.copy()
        with_plus_ink[1110:1122, text_box[0] + text_box[2] + 3 : text_box[0] + text_box[2] + 6] = (230, 150, 40)
        self.assertFalse(RECO.BattleRecognitionMixin._hif_full_name_visible(with_plus_ink, box, roi, res))

        # 白光闪屏卡 -> 必须拦截
        flashing = _frame(250)
        self.assertFalse(RECO.BattleRecognitionMixin._hif_full_name_visible(flashing, box, roi, res))

    def test_panel_top_cv2_enforces_rectangularity_above_band_and_title_ink(self):
        # 1) 真实白板（满矩形、上方非白、标题有暗墨）-> 命中
        good = _frame(50)
        good[450:820, 95:625] = (248, 248, 248)
        good[466:490, 160:320] = (30, 30, 30)
        self.assertEqual(RECO.BattleRecognitionMixin._hif_panel_top_cv2(good), 450)

        # BGRA 4 通道输入同样安全
        good_bgra = np.dstack([good, np.full((1280, 720), 255, dtype=np.uint8)])
        self.assertEqual(RECO.BattleRecognitionMixin._hif_panel_top_cv2(good_bgra), 450)

        # 2) 低填充率不规则白光斑 (area/(w*h) < 0.72) -> 拒判
        sparse = _frame(50)
        sparse[450:490, 95:625] = (248, 248, 248)
        sparse[780:820, 95:625] = (248, 248, 248)
        sparse[450:820, 95:160] = (248, 248, 248)
        sparse[466:490, 160:320] = (30, 30, 30)
        self.assertIsNone(RECO.BattleRecognitionMixin._hif_panel_top_cv2(sparse))

        # 3) top 上方紧邻白带 (>60% 白) -> 拒判
        white_above = good.copy()
        white_above[428:446, 140:580] = (245, 245, 245)
        self.assertIsNone(RECO.BattleRecognitionMixin._hif_panel_top_cv2(white_above))

        # 4) 无标题暗墨 (<30px) 的空纯白块 -> 拒判
        no_ink = _frame(50)
        no_ink[450:820, 95:625] = (248, 248, 248)
        self.assertIsNone(RECO.BattleRecognitionMixin._hif_panel_top_cv2(no_ink))

    def test_looks_like_turn_seven_guards_720p_bgra_size_and_centering(self):
        # 1) 居中 7 (w=24<=32, area<=500, cx=28) -> True；BGRA 安全不崩
        seven = _frame(40)
        _draw_turn_digit(seven, kind="seven", x_off=16, width=24)
        self.assertTrue(RECO.BattleRecognitionMixin._looks_like_turn_seven(seven))
        seven_bgra = np.dstack([seven, np.full((1280, 720), 255, dtype=np.uint8)])
        self.assertTrue(RECO.BattleRecognitionMixin._looks_like_turn_seven(seven_bgra))

        # 2) 居中 1 -> False
        one = _frame(40)
        _draw_turn_digit(one, kind="one", x_off=16, width=24)
        self.assertFalse(RECO.BattleRecognitionMixin._looks_like_turn_seven(one))

        # 3) ROI 角落偏心白反光（cx=44, 偏离中心 16px > 10）或大面积白块 (w>32 / area>500) -> False
        off_center = _frame(40)
        _draw_turn_digit(off_center, kind="seven", x_off=34, width=20)
        self.assertFalse(RECO.BattleRecognitionMixin._looks_like_turn_seven(off_center))

        wide_blob = _frame(40)
        rx, ry, rw, rh = RECO.BattleRecognitionMixin.TURN_COUNT_ROI
        wide_blob[ry + 4 : ry + 14, rx + 6 : rx + 46] = (250, 250, 250)  # width=40 > 32
        wide_blob[ry + 14 : ry + 34, rx + 24 : rx + 30] = (250, 250, 250)
        self.assertFalse(RECO.BattleRecognitionMixin._looks_like_turn_seven(wide_blob))

        # 4) 非 720p -> False
        self.assertFalse(RECO.BattleRecognitionMixin._looks_like_turn_seven(np.full((640, 360, 3), 250, dtype=np.uint8)))

    def test_move_has_panel_and_cell_selected_hardening(self):
        action = _make_action()

        # 1) square_outline_boxes 优先判别 457 vs 569 版式，即便 0.80x 压暗且带详情文字也不翻转
        low_dim = _frame(int(232 * 0.80))
        low_dim[442:472, 120:420] = (60, 60, 60)  # 预选详情文字破坏均方差
        _draw_square_grid_row(low_dim, 569, scale=0.80)
        self.assertTrue(action._move_has_panel(low_dim))

        high_457 = _frame(220)
        _draw_square_grid_row(high_457, 457, scale=1.0)
        self.assertFalse(action._move_has_panel(high_457))

        # 2) 纯白淡入 (250/255) 与彩色非中性带拒绝，0.80x 压暗浅灰板 (186) 保持 True
        self.assertFalse(action._move_has_panel(_frame(250)))
        self.assertFalse(action._move_has_panel(_frame((240, 210, 160))))
        self.assertTrue(action._move_has_panel(_frame(186)))

        # 3) _move_cell_selected：±12px 宽角块捕获 10px 偏移橙框，且拒绝纯黄与暗灰，cv2=None 仍可用
        self.assertEqual(action.MOVE_FRAME_PATCH, 12)
        shifted = _frame(50)
        cx, cy, c = 286, 569, action.MOVE_FRAME_CORNER
        for dx in (-c, c):
            for dy in (-c, c):
                # 放在距角心 +10px 处（旧 ±9px 漏检，新 ±12px 覆盖）
                shifted[cy + dy + 8 : cy + dy + 12, cx + dx + 6 : cx + dx + 12] = (35, 140, 250)
        with patch.object(RECO, "cv2", None):
            self.assertTrue(action._move_cell_selected(shifted, (cx, cy)))

        yellow = _frame(50)
        for dx in (-c, c):
            for dy in (-c, c):
                yellow[cy + dy - 10 : cy + dy + 10, cx + dx - 10 : cx + dx + 10] = (20, 235, 240)
        self.assertFalse(action._move_cell_selected(yellow, (cx, cy)))


class Run3BattleFixesTests(unittest.TestCase):
    """Run #3 实机发现 3 项战斗动作修复回归测试。"""

    def test_select_card_early_aborts_on_two_consecutive_true_useless_without_blind_reclick(self):
        box0 = [100, 884, 188, 250]
        box1 = [360, 884, 188, 250]
        dim_img = _frame(45)
        _draw_hand_card(dim_img, box0, nameplate_bgr=(120, 120, 120))  # 真正变暗的 useless 卡
        _draw_hand_card(dim_img, box1, nameplate_bgr=(242, 242, 242))

        bright_img = _frame(45)
        _draw_hand_card(bright_img, box0, nameplate_bgr=(242, 242, 242))
        _draw_hand_card(bright_img, box1, nameplate_bgr=(242, 242, 242))

        # 场景 A：点击后目标卡连 2 帧翻为真实 useless -> ~0.35s 内提前中止，绝不盲目第 2 次点击
        action = _make_action()
        action._hif_bind_hand([(box0, 0.95), (box1, 0.95)])
        clock = _FakeClock(100.0)
        clicks = []
        poll_n = [0]

        def screencap(_c):
            return bright_img if not clicks else dim_img

        def reco(node, _img, **_k):
            if node == SKIP_NODE:
                return NS(hit=True)
            if node == CARDS_NODE:
                if not clicks:
                    return NS(hit=True, all_results=[NS(label="cards", box=box0, score=0.95), NS(label="cards", box=box1, score=0.95)])
                poll_n[0] += 1
                return NS(hit=True, all_results=[NS(label="useless", box=box0, score=0.97), NS(label="cards", box=box1, score=0.95)])
            return NS(hit=False, all_results=[], filtered_results=[])

        action._hif_clock_now = clock.now
        action._hif_screencap = screencap
        action._wait_running = lambda _c, s, **_k: (clock.advance(s), True)[1]
        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_click=lambda x, y: clicks.append((x, y)) or NS(job_id=len(clicks), succeeded=True, wait=lambda: None)),
            ),
            run_recognition=reco,
        )
        warnings = []
        infos = []
        fake_log = NS(info=infos.append, warning=warnings.append, debug=lambda *_: None)
        with patch.object(RECO, "logger", fake_log):
            res = action._hif_select_card(ctx, bright_img, 0)

        self.assertIsNone(res)
        self.assertEqual(len(clicks), 1)
        self.assertEqual(poll_n[0], 2)
        self.assertLess(clock.now() - 100.0, 0.6)
        self.assertIsNone(action._hif_selection_index)
        self.assertEqual(warnings, [])
        self.assertTrue(any("提前中止选卡" in m for m in infos), infos)

        # 场景 B：亮牌误判为 useless 被 is_bright_playable_hand_card 救回 -> 绝不误中止
        action2 = _make_action()
        action2._hif_bind_hand([(box0, 0.95), (box1, 0.95)])
        self.assertTrue(bv.is_bright_playable_hand_card(bright_img, box0, neighbor_boxes=[box0, box1]))
        rescued_results = [NS(label="useless", box=box0, score=0.94), NS(label="cards", box=box1, score=0.95)]
        kept = action2._hif_card_boxes(rescued_results, image=bright_img, update_hand_count=False)
        self.assertEqual(len(kept), 2)
        self.assertFalse(action2._hif_target_slot_turned_useless(bright_img, rescued_results, 0))

    def test_skip_round_verifies_transition_and_performs_bounded_single_retry(self):
        # 1) SKIP 仍亮显且回合未变超过 ~1.0s -> 有界补点 1 次，且不重复记日志/跳过计数
        action = _make_action()
        action._hif_skip_reason = "游戏内不可用"
        action._last_turn_count = 7
        clock = _FakeClock(200.0)
        action._hif_clock_now = clock.now
        action._wait_running = lambda _c, s, **_k: (clock.advance(s), True)[1]
        action._wait_until_playable = lambda *_a, **_k: True
        frame = _frame(60)
        action._hif_screencap = lambda _c: frame
        tasks = []

        def reco_stuck(node, _img, **_k):
            if node == SKIP_NODE:
                return NS(hit=True)
            if node == SCORE_NODE:
                return NS(hit=True, filtered_results=[NS(text="7", box=[40, 74, 24, 30])])
            return NS(hit=False, filtered_results=[])

        ctx_stuck = NS(tasker=NS(stopping=False, controller=NS()), run_recognition=reco_stuck, run_task=tasks.append)
        logs = []
        with patch.object(RECO, "logger", NS(info=logs.append, warning=lambda *_: None, debug=lambda *_: None)), \
                patch.object(hv, "_is_playable_skip_card_bright", return_value=True):
            action._skip_round(ctx_stuck)

        self.assertEqual(tasks, [SKIP_NODE, SKIP_NODE])
        self.assertEqual(action._battle_confirmed_skips, 1)
        self.assertEqual(logs, ["HIF跳过回合: 游戏内不可用"])
        self.assertGreaterEqual(clock.now() - 200.0, 1.0)

        # 2) SKIP 迅速消失 -> 仅点 1 次且快速退出
        action_ok = _make_action()
        action_ok._last_turn_count = 7
        clock2 = _FakeClock(300.0)
        action_ok._hif_clock_now = clock2.now
        action_ok._wait_running = lambda _c, s, **_k: (clock2.advance(s), True)[1]
        action_ok._wait_until_playable = lambda *_a, **_k: True
        action_ok._hif_screencap = lambda _c: frame
        tasks2 = []
        ctx_vanish = NS(
            tasker=NS(stopping=False, controller=NS()),
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            run_task=tasks2.append,
        )
        action_ok._skip_round(ctx_vanish)
        self.assertEqual(tasks2, [SKIP_NODE])
        self.assertLess(clock2.now() - 300.0, 0.5)

        # 3) 回合数已从 7 变为 6 -> 仅点 1 次且立即退出
        action_turn = _make_action()
        action_turn._last_turn_count = 7
        clock3 = _FakeClock(400.0)
        action_turn._hif_clock_now = clock3.now
        action_turn._wait_running = lambda _c, s, **_k: (clock3.advance(s), True)[1]
        action_turn._wait_until_playable = lambda *_a, **_k: True
        action_turn._hif_screencap = lambda _c: frame
        tasks3 = []

        def reco_changed(node, _img, **_k):
            if node == SKIP_NODE:
                return NS(hit=True)
            if node == SCORE_NODE:
                return NS(hit=True, filtered_results=[NS(text="6", box=[40, 74, 24, 30])])
            return NS(hit=False, filtered_results=[])

        ctx_changed = NS(tasker=NS(stopping=False, controller=NS()), run_recognition=reco_changed, run_task=tasks3.append)
        with patch.object(hv, "_is_playable_skip_card_bright", return_value=True):
            action_turn._skip_round(ctx_changed)
        self.assertEqual(tasks3, [SKIP_NODE])
        self.assertEqual(action_turn._last_turn_count, 7)  # 只读探测绝不提前篡改回合状态机

        # 4) SKIP 虽命中模板但已变暗（按下高亮过渡态）-> 严禁补点
        action_dim = _make_action()
        action_dim._last_turn_count = 7
        clock4 = _FakeClock(500.0)
        action_dim._hif_clock_now = clock4.now
        action_dim._wait_running = lambda _c, s, **_k: (clock4.advance(s), True)[1]
        action_dim._wait_until_playable = lambda *_a, **_k: True
        action_dim._hif_screencap = lambda _c: frame
        tasks4 = []
        ctx_dim = NS(tasker=NS(stopping=False, controller=NS()), run_recognition=reco_stuck, run_task=tasks4.append)
        with patch.object(hv, "_is_playable_skip_card_bright", return_value=False):
            action_dim._skip_round(ctx_dim)
        self.assertEqual(tasks4, [SKIP_NODE])

    def test_unique_card_upgrade_memory_ignores_transient_non_detail_false(self):
        action = _make_action()
        self.assertTrue(action._is_card_unique("あなたがくれた夢+"))
        self.assertFalse(action._is_card_unique("思考の基本+"))

        # unique=True 已确证 upgraded=True 后，叠牌非详情瞬时 False 绝不可翻成 mixed
        action._record_battle_upgrade_memory("あなたがくれた夢+", True, from_detail=True)
        action._record_battle_upgrade_memory("あなたがくれた夢+", False, from_detail=False, clipped=True)
        action._record_battle_upgrade_memory("あなたがくれた夢+", False, from_detail=False, clipped=False)
        self.assertIs(action._lookup_battle_upgrade_memory("あなたがくれた夢+"), True)
        self.assertEqual(action._battle_upgrade_memory_map().get("あなたがくれた夢"), True)

        # 非 unique 卡仍正常标 mixed
        action._record_battle_upgrade_memory("思考の基本+", True, from_detail=False)
        action._record_battle_upgrade_memory("思考の基本+", False, from_detail=False)
        self.assertIsNone(action._lookup_battle_upgrade_memory("思考の基本+"))
        self.assertEqual(action._battle_upgrade_memory_map().get("思考の基本"), "mixed")


class BattleDrinkPrescreenAndCancelP0Tests(unittest.TestCase):
    """BT-P0-4（饮料预筛防低分绕过与弱槽占位门禁）与 Live P1（取消白钮抗 0.90x 压暗）。"""

    def test_quick_prescreen_requires_positive_cup_and_bright_skip_before_bypassing_pre_delay(self):
        action = _make_action()
        action.hif_battle_number = 2
        action._drink_catalog_by_key = {COMMON._hif_drink_name_key(n): n for n in ("烏龍茶", "初星黒酢")}
        self.assertEqual(action._merge_slot_evidence({"low"}, require_cup=True), "unknown")
        self.assertEqual(action._merge_slot_evidence({"cup"}, require_cup=True), "empty")
        self.assertEqual(action._merge_slot_evidence({"low"}, require_cup=False), "empty")

        bar = _frame(60)
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {"烏龍茶": True},
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "烏龍茶", "score": 0.96, "margin": 0.25, "can_skip": True,
                "is_aojiru_candidate": False, "reason": "non_target_high_confidence",
            },
        )
        action._detect_battle_ring_rarities = lambda *_a: {27: "R"}

        def make_ctx(rings, cups):
            def reco(node, _img, **_k):
                if node == DRINK_RING:
                    hits = [r for r in rings if r.score >= 0.8]
                    return NS(hit=bool(hits), all_results=rings, filtered_results=hits)
                if node == DRINK_CUP:
                    return NS(hit=bool(cups), all_results=cups, filtered_results=cups)
                return NS(hit=False, all_results=[], filtered_results=[])

            return NS(
                tasker=NS(
                    stopping=False,
                    controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: bar))),
                ),
                run_recognition=reco,
            )

        fake_cv2 = NS(resize=lambda img, *_a, **_k: img)
        ring0 = [NS(box=[27, 1165, 70, 70], score=0.95)]
        cups_123 = [NS(box=[x + 19, 1178, 33, 43], score=0.85) for x in (111, 197, 282)]

        # 1) 尾部槽无正空杯（['drink','low','low','low']）即使 SKIP 亮显也绝不能判 all_skipped
        with patch.object(DRINK, "cv2", fake_cv2), \
                patch.object(DRINK.hud_vision, "_is_playable_skip_card_bright", return_value=True):
            state, boxes, _ = action._quick_prescreen_drink_bar(make_ctx(ring0, []), {"初星黒酢"})
        self.assertEqual((state, boxes), ("need_scan", None))

        # 2) 全低分 ['low']*4 无正空杯 -> 绝不能判 empty 跳过 3.0s 延迟
        with patch.object(DRINK, "cv2", fake_cv2), \
                patch.object(DRINK.hud_vision, "_is_playable_skip_card_bright", return_value=True):
            state_e, boxes_e, _ = action._quick_prescreen_drink_bar(make_ctx([], []), {"初星黒酢"})
        self.assertEqual((state_e, boxes_e), ("need_scan", None))

        # 3) 有正空杯但 SKIP 暗/不可操作 -> 绝不能绕过 pre_delay
        with patch.object(DRINK, "cv2", fake_cv2), \
                patch.object(DRINK.hud_vision, "_is_playable_skip_card_bright", return_value=False):
            state_dim, _, _ = action._quick_prescreen_drink_bar(make_ctx(ring0, cups_123), {"初星黒酢"})
        self.assertEqual(state_dim, "need_scan")

        # 4) 亮 SKIP + 尾部全正空杯 + 槽 0 高置信非目标 -> 允许返回 all_skipped
        with patch.object(DRINK, "cv2", fake_cv2), \
                patch.object(DRINK.hud_vision, "_is_playable_skip_card_bright", return_value=True):
            state_ok, boxes_ok, _ = action._quick_prescreen_drink_bar(make_ctx(ring0, cups_123), {"初星黒酢"})
        self.assertEqual(state_ok, "all_skipped")
        self.assertEqual(len(boxes_ok), 1)

    def test_low_score_skips_weak_confirm_and_weak_confirm_gates_on_slot_crop_has_drink(self):
        action = _make_action()
        bar = _frame(60)
        confirm_calls = []

        # 1) score < DRINK_SLOT_WEAK_SCORE (0.60) 必须直接标 'low'，绝不调用 _confirm_weak_drink_slot
        action._confirm_weak_drink_slot = lambda _c, _img, sx: (confirm_calls.append(sx) or True)
        rings = NS(all_results=[
            NS(box=[27, 1165, 70, 70], score=0.92),
            NS(box=[111, 1165, 70, 70], score=0.55),
            NS(box=[197, 1165, 70, 70], score=0.68),
            NS(box=[282, 1165, 70, 70], score=0.00),
        ])
        cups = NS(hit=False, filtered_results=[])
        states = action._drink_slot_states_from_recos(NS(), bar, rings, cups)
        self.assertEqual(states, ["drink", "low", "drink", "low"])
        self.assertEqual(confirm_calls, [197])

        # 2) _confirm_weak_drink_slot 必须先校验 _slot_crop_has_drink(crop)，为 False 时严禁调 classify
        action2 = _make_action()
        classify_calls = []
        has_drink_flag = [False]
        action2._drink_vision = NS(
            load_drink_templates=lambda *_a: {"烏龍茶": True},
            _slot_crop_has_drink=lambda _crop, **_k: has_drink_flag[0],
            classify_battle_slot_drink=lambda *_a, **_k: (
                classify_calls.append(1)
                or {"matched_name": "烏龍茶", "score": 0.92, "margin": 0.20, "is_aojiru_candidate": False}
            ),
        )
        self.assertFalse(action2._confirm_weak_drink_slot(NS(), bar, 197))
        self.assertEqual(classify_calls, [])

        has_drink_flag[0] = True
        self.assertTrue(action2._confirm_weak_drink_slot(NS(), bar, 197))
        self.assertEqual(len(classify_calls), 1)

    def test_drink_detail_cancel_button_survives_090x_dimming_and_rejects_saturated(self):
        fn = DRINK.BattleDrinkMixin._has_drink_detail_cancel_button
        x0, y0, x1, y1 = DRINK.BattleDrinkMixin.DRINK_DETAIL_CANCEL_BUTTON_BOX

        # 1.0x 白钮与 0.90x / 0.80x 模态压暗 (250*0.90=225, 250*0.80=200 >= 195, sat<=28) 均放行
        for bgr in ((248, 248, 248), (222, 224, 226), (198, 204, 212)):
            img = _frame(40)
            img[y0 + 10 : y1 - 10, x0 + 10 : x1 - 10] = bgr  # ~64% 面积 >= 35%
            self.assertTrue(fn(img), f"expected True for {bgr}")

        # 低于 min_ch=195 或高饱和 sat>28 拒判
        for bad_bgr in ((190, 190, 190), (196, 215, 230)):
            img = _frame(40)
            img[y0:y1, x0:x1] = bad_bgr
            self.assertFalse(fn(img), f"expected False for {bad_bgr}")


if __name__ == "__main__":
    unittest.main()
