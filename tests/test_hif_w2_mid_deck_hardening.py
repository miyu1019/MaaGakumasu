"""Wave 2 非战斗中段事件、卡组与共用视觉/日志加固专项测试（mid_events / deck / common）。"""
from __future__ import annotations

import ast
import contextlib
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
DECK = _MODS["deck"]
MID = _PKG.mid_events

SWAP_CLS = DECK.ProduceHIF__ProduceHIFCardSwapAuto
EXCHANGE_CLS = DECK.ProduceHIF__ProduceHIFExchangeAuto
DELETE_CLS = DECK.ProduceHIF__ProduceHIFCardDeleteAuto
COPY_CLS = DECK.ProduceHIF__ProduceHIFCardCopyAuto
SUPPLY_CLS = DECK.ProduceHIF__ProduceHIFSupplyCardAuto

CARD_ICON_DIR = CONTENT_ROOT / "resource/base/image/hif/hif_card_icons"
STRENGTHEN_TPL = CONTENT_ROOT / "resource/base/image/produce/strengthen.png"
STRENGTHEN_CONFIRM_TPL = CONTENT_ROOT / "resource/base/image/produce/strengthen_paid_confirm.png"


@contextlib.contextmanager
def _virtual_clock(start: float = 100.0):
    clock = [start]

    def fake_mono():
        return clock[0]

    def fake_sleep(sec):
        clock[0] += max(0.0, float(sec))

    with patch.object(time, "monotonic", side_effect=fake_mono), \
            patch.object(time, "time", side_effect=fake_mono), \
            patch.object(time, "sleep", side_effect=fake_sleep), \
            patch.object(COMMON.time, "monotonic", side_effect=fake_mono), \
            patch.object(COMMON.time, "time", side_effect=fake_mono), \
            patch.object(COMMON.time, "sleep", side_effect=fake_sleep), \
            patch.object(MID.time, "monotonic", side_effect=fake_mono), \
            patch.object(DECK.time, "monotonic", side_effect=fake_mono), \
            patch.object(DECK.time, "time", side_effect=fake_mono):
        yield clock


def _textured_720p(base: int = 80) -> np.ndarray:
    frame = np.full((1280, 720, 3), base, dtype=np.uint8)
    frame[:320, :, 0] = min(255, base + 45)
    frame[320:640, :, 1] = max(0, base - 35)
    frame[640:, ::8, 2] = min(255, base + 55)
    return frame


def _paint_card_corners(
    frame: np.ndarray,
    box: tuple[int, int, int, int] | list[int],
    *,
    bgr: tuple[int, int, int] = (45, 155, 245),
) -> None:
    x, y, w, h = map(int, box)
    for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
        top, bottom = max(0, cy - 12), min(1280, cy + 12)
        left, right = max(0, cx - 12), min(720, cx + 12)
        rows, cols = np.ogrid[top:bottom, left:right]
        outside = (cols < x + 2) | (cols >= x + w - 2) | (rows < y + 2) | (rows >= y + h - 2)
        patch = frame[top:bottom, left:right]
        patch[outside] = bgr


def _make_context(screencap_fn, run_rec_fn=None, clicks=None, swipes=None):
    clicks = clicks if clicks is not None else []
    swipes = swipes if swipes is not None else []

    def post_click(x, y):
        clicks.append((x, y))
        return NS(wait=lambda: NS(succeeded=True))

    def post_swipe(x1, y1, x2, y2, dur):
        swipes.append((x1, y1, x2, y2, dur))
        return NS(wait=lambda: NS(succeeded=True))

    def post_screencap():
        return NS(wait=lambda: NS(get=screencap_fn))

    return NS(
        tasker=NS(
            stopping=False,
            controller=NS(post_click=post_click, post_swipe=post_swipe, post_screencap=post_screencap),
        ),
        run_recognition=run_rec_fn or (lambda *_a, **_k: NS(hit=False, filtered_results=[], all_results=[])),
        get_node_data=lambda _node: None,
    )


class Wave2ButtonActiveAndDisabledTests(unittest.TestCase):
    """NB-P0-2：mid_events._is_button_active 与 deck._is_button_enabled 统一防压暗橙/渗色/平帧误放行。"""

    def test_disabled_dark_orange_and_bleed_rejected_in_mid_and_deck(self):
        box = [246, 1120, 227, 55]

        # 1) 实机压暗禁用橙色按钮 BGR=(76, 115, 186) -> 两侧均严格 False
        disabled_frame = _textured_720p(70)
        disabled_frame[1120:1175, 246:473] = (76, 115, 186)
        self.assertIs(MID._is_button_active(disabled_frame, box), False)
        self.assertFalse(DELETE_CLS._is_button_enabled(disabled_frame, box))
        self.assertFalse(COPY_CLS._is_button_enabled(disabled_frame, box))

        # 2) 实机启用亮橙按钮 BGR=(56, 141, 255) -> 720p 与 1080p 均 True
        enabled_frame = _textured_720p(70)
        enabled_frame[1120:1175, 246:473] = (56, 141, 255)
        self.assertIs(MID._is_button_active(enabled_frame, box), True)
        self.assertTrue(DELETE_CLS._is_button_enabled(enabled_frame, box))
        enabled_1080 = cv2.resize(enabled_frame, (1080, 1920))
        disabled_1080 = cv2.resize(disabled_frame, (1080, 1920))
        self.assertIs(MID._is_button_active(enabled_1080, box), True)
        self.assertTrue(DELETE_CLS._is_button_enabled(enabled_1080, box))
        self.assertIs(MID._is_button_active(disabled_1080, box), False)
        self.assertFalse(DELETE_CLS._is_button_enabled(disabled_1080, box))

        # 3) 框外背景亮橙渗色 + 框内 100% 置灰 -> 内缩判定拒绝渗色，两侧均 False
        bleed_frame = _textured_720p(70)
        bleed_frame[1095:1200, 210:510] = (40, 150, 255)
        bleed_frame[1120:1175, 246:473] = (120, 120, 120)
        self.assertIs(MID._is_button_active(bleed_frame, box), False)
        self.assertFalse(DELETE_CLS._is_button_enabled(bleed_frame, box))

        # 4) 纯黑/纯白/全屏亮橙加载平帧与横屏非 9:16 帧 -> 均 False
        for bad in (
            np.zeros((1280, 720, 3), dtype=np.uint8),
            np.full((1280, 720, 3), 255, dtype=np.uint8),
            np.full((1280, 720, 3), (56, 141, 255), dtype=np.uint8),
            np.full((720, 1280, 3), (56, 141, 255), dtype=np.uint8),
        ):
            self.assertIs(MID._is_button_active(bad, box), False)
            self.assertFalse(DELETE_CLS._is_button_enabled(bad, box))

        # 5) 实装强化模板贴图（原彩=True，置灰=False）及非图像/均匀中灰桩契约
        for tpl_path in (STRENGTHEN_TPL, STRENGTHEN_CONFIRM_TPL):
            tpl = cv2.imread(str(tpl_path))
            self.assertIsNotNone(tpl, str(tpl_path))
            h, w = tpl.shape[:2]
            tbox = [246, 1110, w, h]
            f_color = _textured_720p(90)
            f_color[1110:1110 + h, 246:246 + w] = tpl
            self.assertIs(MID._is_button_active(f_color, tbox), True)
            self.assertTrue(DELETE_CLS._is_button_enabled(f_color, tbox))
        self.assertIsNone(MID._is_button_active(None, box))
        self.assertIsNone(MID._is_button_active(object(), box))
        self.assertIsNone(MID._is_button_active(np.full((1280, 720, 3), 180, dtype=np.uint8), box))
        self.assertTrue(DELETE_CLS._is_button_enabled(None, box))
        self.assertTrue(DELETE_CLS._is_button_enabled(object(), box))

    def test_dimmed_main_strengthen_button_does_not_block_confirm_popup_fallback(self):
        action = MID.ProduceHIFCardStrengthenAuto()
        frame = _textured_720p(60)
        # 背景主「強化」钮已压暗为实机暗橙 (76,115,186)，前景弹窗「決定」钮为亮橙 (56,141,255)
        frame[1110:1165, 246:473] = (76, 115, 186)
        frame[1115:1165, 430:570] = (56, 141, 255)

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            if param.get("recognition") == "TemplateMatch":
                if param.get("template") == action.STRENGTHEN_BTN_TEMPLATE:
                    return NS(hit=True, filtered_results=[NS(box=[246, 1110, 227, 55], score=0.75)])
                return NS(hit=False, filtered_results=[])
            roi = param.get("roi")
            if roi == action.CONFIRM_POPUP_TITLE_ROI:
                return NS(hit=True, filtered_results=[NS(text="強化確認", box=[200, 520, 260, 44], score=0.96)])
            if roi == action.CONFIRM_POPUP_ROI:
                return NS(hit=True, filtered_results=[NS(text="決定", box=[440, 1120, 120, 40], score=0.96)])
            return NS(hit=False, filtered_results=[])

        ctx = _make_context(lambda: frame, run_rec)
        self.assertEqual(action._find_confirm_popup_button(ctx, frame), (500, 1140))


class Wave2CardDisabledAndStrengthenScanTests(unittest.TestCase):
    """NB-P1-2：真实 419/117/748 卡图校验 deck_card_disabled 与强化页末格空位跳过下滑。"""

    def test_real_card_icons_419_not_fp_and_117_748_caught_at_half_dim_and_1080p(self):
        box = [100, 500, 112, 112]
        # 1) 419.webp (カウントダウン+) 原亮与 0.80x 绝不误判灰卡
        raw_419 = cv2.imread(str(CARD_ICON_DIR / "419.webp"))
        self.assertIsNotNone(raw_419)
        icon_419 = cv2.resize(raw_419, (112, 112))
        for scale in (1.0, 0.80):
            frame = np.full((1280, 720, 3), 25, dtype=np.uint8)
            frame[500:612, 100:212] = np.clip(icon_419.astype(np.float32) * scale, 0, 255).astype(np.uint8)
            self.assertFalse(COMMON.deck_card_disabled(frame, box), f"419 FP at {scale}")
            self.assertFalse(MID._is_card_cell_dimmed(frame, (156, 556)), f"mid_events 419 FP at {scale}")

        # 2) 117.webp (存在感+) 与 748.webp (イメチェン+) 在 0.50x 下借 std>=6.0 检出，且支持 1080p 归一与拒判横屏
        for card_id in ("117", "748"):
            raw = cv2.imread(str(CARD_ICON_DIR / f"{card_id}.webp"))
            self.assertIsNotNone(raw)
            icon = cv2.resize(raw, (112, 112))
            dim50 = np.full((1280, 720, 3), 25, dtype=np.uint8)
            dim50[500:612, 100:212] = np.clip(icon.astype(np.float32) * 0.50, 0, 255).astype(np.uint8)
            self.assertTrue(COMMON.deck_card_disabled(dim50, box), f"{card_id} missed at 0.50x")
            dim50_1080 = cv2.resize(dim50, (1080, 1920))
            self.assertTrue(COMMON.deck_card_disabled(dim50_1080, box), f"{card_id} missed at 1080p")

        landscape = np.full((720, 1280, 3), 90, dtype=np.uint8)
        self.assertFalse(COMMON.deck_card_disabled(landscape, box))

    def test_strengthen_scans_dark_art_419_and_skips_scroll_when_last_cell_empty(self):
        raw_419 = cv2.imread(str(CARD_ICON_DIR / "419.webp"))
        self.assertIsNotNone(raw_419)
        icon_419 = cv2.resize(raw_419, (112, 112))

        frame = np.full((1280, 720, 3), 30, dtype=np.uint8)
        pos0 = MID.ProduceHIFCardStrengthenAuto.CARD_GRID[0]
        frame[pos0[1] - 56:pos0[1] + 56, pos0[0] - 56:pos0[0] + 56] = icon_419
        # 末格 CARD_GRID[-1] 留空 -> 不应触发任何下滑
        tpl = cv2.imread(str(STRENGTHEN_TPL))
        bh, bw = tpl.shape[:2]
        btn_box = [246, 1110, bw, bh]
        frame[1110:1110 + bh, 246:246 + bw] = tpl

        state = {"selected": None, "submitted": False}
        clicks, swipes = [], []

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            if param.get("recognition") == "TemplateMatch":
                if param.get("template") == MID.ProduceHIFCardStrengthenAuto.HEADER_ICON_TEMPLATE and not state["submitted"]:
                    return NS(hit=True, filtered_results=[NS(box=[10, 30, 130, 52], score=0.95)])
                if (
                    param.get("template") == MID.ProduceHIFCardStrengthenAuto.STRENGTHEN_BTN_TEMPLATE
                    and state["selected"] is not None
                    and not state["submitted"]
                ):
                    return NS(hit=True, filtered_results=[NS(box=btn_box, score=0.95)])
                return NS(hit=False, filtered_results=[])
            roi = param.get("roi")
            if not state["submitted"] and roi == MID.ProduceHIFCardStrengthenAuto.CARD_NAME_ROI and state["selected"] == pos0:
                return NS(hit=True, filtered_results=[NS(text="カウントダウン", box=[200, 108, 220, 36], score=0.97)])
            return NS(hit=False, filtered_results=[])

        ctx = _make_context(lambda: frame, run_rec, clicks=clicks, swipes=swipes)

        def on_click(x, y):
            clicks.append((x, y))
            if (x, y) == pos0:
                state["selected"] = pos0
            elif y >= 1100:
                state["submitted"] = True
            return NS(wait=lambda: NS(succeeded=True))

        ctx.tasker.controller.post_click = on_click
        view = {"battle": {"priority_card_names": ["カウントダウン+"], "hold_priority_names": []},
                "acquisition": {"preferred_card_names": [], "custom_card_names": []}}
        action = MID.ProduceHIFCardStrengthenAuto()
        with _virtual_clock(), patch.object(COMMON, "_safe_profession_view", return_value=view):
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceHIFCardStrengthenFlag")))
        self.assertTrue(state["submitted"])
        self.assertIn(pos0, clicks)
        self.assertEqual(swipes, [])


class Wave2OptionsAndCardGetHardeningTests(unittest.TestCase):
    """NB-P1-6 & NB-P1-14：选项白衣/橙框预览灰态豁免 + 领卡双帧刷新稳定与平帧拦截。"""

    def test_has_upper_option_slot_rejects_white_clothes_and_orange_preview_skips_luma_dim(self):
        # 1) 2 选项橙框预览 + 左侧白衣 [682:714, 62:80] -> _has_upper_option_slot 为 False
        frame_2opt = _textured_720p(50)
        frame_2opt[682:714, 62:80] = (245, 245, 245)  # 仅左侧白衣透白，无整行白条
        frame_2opt[760:840, 52:668] = (40, 155, 248)  # 第 1 行(2选项中位)已选橙条
        self.assertFalse(MID._has_upper_option_slot(frame_2opt))
        self.assertEqual(len(MID._detect_orange_option_bands(frame_2opt)), 1)

        # 2) 完整 3 选项顶部白条（含 0.80x 轻暗）-> _has_upper_option_slot 为 True
        frame_3opt = _textured_720p(50)
        frame_3opt[670:730, 55:660] = (230, 230, 230)
        self.assertTrue(MID._has_upper_option_slot(frame_3opt))
        dim80 = np.clip(frame_3opt.astype(np.float32) * 0.80, 0, 255).astype(np.uint8)
        self.assertTrue(MID._has_upper_option_slot(dim80))

        # 3) _annotate_rows：存在已选橙行时，未选暗半透明行（mean≈140）不误判 dimmed，文案不可选仍判 dimmed
        preview_frame = _textured_720p(35)
        preview_frame[660:740, 52:668] = (40, 155, 248)  # Row 0 已选橙行
        preview_frame[772:828, 112:608] = (140, 140, 140)
        preview_frame[772:828:3, 112:608:3] = (148, 148, 148)  # Row 1 暗衣半透明，std>=2, mean~141
        preview_frame[872:928, 112:608] = (140, 140, 140)
        preview_frame[872:928:3, 112:608:3] = (148, 148, 148)  # Row 2 文案含 Pポイント不足

        rows = [
            {"kind": "null", "box": (52, 660, 616, 80), "orange": True},
            {"kind": "null", "box": (52, 760, 616, 80), "orange": False},
            {"kind": "null", "box": (52, 860, 616, 80), "orange": False},
        ]
        texts_by_y = {660: "トラブル追加", 760: "体力回復", 860: "Pポイント不足"}

        def run_rec(node, _img, pipeline_override=None):
            roi = (pipeline_override or {}).get(node, {}).get("roi", [0, 0, 0, 0])
            if roi == MID.ProduceHIFGenericOptionsAuto.TROUBLE_BADGE_ROI:
                return NS(hit=False, filtered_results=[])
            txt = texts_by_y.get(roi[1], "")
            return NS(hit=bool(txt), filtered_results=[NS(text=txt, box=list(roi), score=0.97)] if txt else [])

        ctx = _make_context(lambda: preview_frame, run_rec)
        annotated, visual_checked = MID.ProduceHIFGenericOptionsAuto()._annotate_rows(ctx, preview_frame, rows)
        self.assertFalse(visual_checked)
        self.assertFalse(annotated[1]["dimmed"])
        self.assertTrue(annotated[2]["dimmed"])
        self.assertEqual(MID.ProduceHIFGenericOptionsAuto._pick_row_index(annotated, visual_checked=visual_checked), 1)

    def test_wait_prompt_closed_requires_two_settled_frames_and_rejects_flat_fade(self):
        action = MID.ProduceHIFCardGetAuto()
        before = _textured_720p(80)
        glow_frame = before.copy()
        glow_frame[800:980, 80:640] = 200  # 单帧闪光 diff >> 12
        black_fade = np.zeros((1280, 720, 3), dtype=np.uint8)
        white_fade = np.full((1280, 720, 3), 255, dtype=np.uint8)
        new_round = before.copy()
        new_round[800:980, 80:640] = 230
        new_round[820:960:4, 100:620:4] = 150

        # 序列：单帧闪光 -> 恢复原图 -> 全黑平帧 -> 全白平帧 -> 新一轮第1帧 -> 新一轮第2帧(稳态触发)
        seq = [glow_frame, before, black_fade, white_fade, new_round, new_round]
        idx = [0]

        def cap():
            i = min(idx[0], len(seq) - 1)
            idx[0] += 1
            return seq[i]

        action._is_card_detail_open = lambda _c, _img: False
        action._is_prompt_visible = lambda _c, _img: True
        action._find_confirm_button = lambda _c, _img: None
        ctx = _make_context(cap)
        with _virtual_clock():
            self.assertTrue(action._wait_prompt_closed(ctx, before))
        # 必须在第 6 帧（连续第 2 帧稳定新卡面）才返回，绝不在第 1/3/4/5 帧早退
        self.assertEqual(idx[0], 6)

    def test_click_and_verify_slot_does_not_bypass_on_black_or_white_fade(self):
        action = MID.ProduceHIFCardGetAuto()
        slot_boxes = [[158, 823, 124, 124], [298, 823, 124, 124], [438, 823, 124, 124]]
        for fade in (
            np.zeros((1280, 720, 3), dtype=np.uint8),
            np.full((1280, 720, 3), 255, dtype=np.uint8),
            np.full((1280, 720, 3), (56, 141, 255), dtype=np.uint8),
        ):
            action._is_card_detail_open = lambda _c, _img: False
            action._wait_stable_card_name = lambda _c, img=fade: (img, "")
            ctx = _make_context(lambda img=fade: img)
            with _virtual_clock():
                _, name, verified = action._click_and_verify_slot(
                    ctx, 0, (220, 885), slot_boxes, already_clicked=True, last_image=fade
                )
            self.assertEqual(name, "")
            self.assertFalse(verified)


class Wave2DeckNormalizationAndGeometryTests(unittest.TestCase):
    """NB-P1-3 & P2：deck 1080p 归一、CARD_SLOTS 对齐、(360,900) 四角检测与外圈选框统一。"""

    def test_card_slots_aligned_and_slot_orange_selected_1080p_and_dimmed(self):
        self.assertEqual(SWAP_CLS.CARD_SLOTS, [(220, 900), (360, 900), (500, 900)])
        pos = SWAP_CLS.CARD_SLOTS[1]
        box = [pos[0] - 62, pos[1] - 62, 124, 124]
        frame = _textured_720p(80)
        _paint_card_corners(frame, box)
        self.assertTrue(DECK._slot_orange_selected(frame, pos))
        dim80 = np.clip(frame.astype(np.float32) * 0.80, 0, 255).astype(np.uint8)
        self.assertTrue(DECK._slot_orange_selected(dim80, pos))
        frame_1080 = cv2.resize(frame, (1080, 1920))
        self.assertTrue(DECK._slot_orange_selected(frame_1080, pos))
        solid_orange = np.full((1280, 720, 3), (45, 155, 245), dtype=np.uint8)
        self.assertFalse(DECK._slot_orange_selected(solid_orange, pos))

    def test_deck_helpers_normalize_1080p_and_reject_landscape(self):
        base_720 = _textured_720p(80)
        base_1080 = cv2.resize(base_720, (1080, 1920))
        landscape = np.full((720, 1280, 3), 80, dtype=np.uint8)

        # 1) CardSwapAuto._candidate_region
        self.assertEqual(SWAP_CLS._candidate_region(base_1080).shape, (200, 560, 3))
        self.assertIsNone(SWAP_CLS._candidate_region(landscape))

        # 2) ExchangeAuto._list_image & _disabled_cell
        ex = EXCHANGE_CLS()
        ctx_1080 = _make_context(lambda: base_1080)
        ctx_land = _make_context(lambda: landscape)
        self.assertEqual(ex._list_image(ctx_1080).shape, (1280, 720, 3))
        self.assertIsNone(ex._list_image(ctx_land))

        dim_720 = np.full((1280, 720, 3), 25, dtype=np.uint8)
        cx, cy = EXCHANGE_CLS.CARD_GRID[0]
        dim_720[cy - 56:cy + 56, cx - 56:cx + 56] = (75, 78, 82)
        dim_720[cy - 36:cy + 36, cx - 36:cx + 36] = (128, 130, 132)
        dim_1080 = cv2.resize(dim_720, (1080, 1920))
        self.assertTrue(EXCHANGE_CLS._disabled_cell(dim_1080, (cx, cy)))
        self.assertFalse(EXCHANGE_CLS._disabled_cell(landscape, (cx, cy)))

        # 3) CardDeleteAuto._cell_selectable (dead fallback removed + 1080p normalized)
        del_dim_720 = np.full((1280, 720, 3), 25, dtype=np.uint8)
        dx, dy = DELETE_CLS.CARD_GRID[0]
        del_dim_720[dy - 56:dy + 56, dx - 56:dx + 56] = (75, 78, 82)
        del_dim_720[dy - 36:dy + 36, dx - 36:dx + 36] = (128, 130, 132)
        del_dim_1080 = cv2.resize(del_dim_720, (1080, 1920))
        self.assertFalse(DELETE_CLS._cell_selectable(del_dim_1080, (dx, dy)))
        self.assertTrue(DELETE_CLS._cell_selectable(landscape, (dx, dy)))

        # 4) SupplyCardAuto._wait_card_page_ready 在 1080p 下正常稳态返回 True
        supply = SUPPLY_CLS()
        supply._is_card_screen = lambda _c, _img: True
        with _virtual_clock():
            self.assertTrue(supply._wait_card_page_ready(ctx_1080))

        # 5) _visual_selection_changed 使用亮橙掩码检出外圈选中环，且支持 1080p
        pos = DELETE_CLS.CARD_GRID[0]
        ring_720 = base_720.copy()
        x, y = pos
        ring_720[y - 62:y - 56, x - 62:x + 62] = (40, 150, 255)
        ring_720[y + 56:y + 62, x - 62:x + 62] = (40, 150, 255)
        ring_1080 = cv2.resize(ring_720, (1080, 1920))
        self.assertTrue(DELETE_CLS._visual_selection_changed(base_1080, ring_1080, pos))
        self.assertFalse(DELETE_CLS._visual_selection_changed(base_1080, base_1080.copy(), pos))


class Wave2CommonHardeningAndLogNitTests(unittest.TestCase):
    """common.py：滚动平帧拦截、空位边界夹取、网络弹窗亮橙掩码、安全停止去重前缀与零 maa 约束。"""

    def test_hif_list_still_rejects_flat_fades_and_invalid_shapes_accepts_1080p(self):
        view = (75, 624, 645, 1098)
        tex_a = _textured_720p(80)
        tex_b = tex_a.copy()
        self.assertTrue(COMMON._hif_list_still(tex_a, tex_b, view))
        self.assertTrue(COMMON._hif_list_still(cv2.resize(tex_a, (1080, 1920)), cv2.resize(tex_b, (1080, 1920)), view))

        # 纯黑、纯白、纯橙加载、带噪暗过渡帧、横屏/空值均不得判定 still=True
        noisy_dark = np.full((1280, 720, 3), 8, dtype=np.uint8)
        noisy_dark[::2, ::2] = 12
        for bad in (
            np.zeros((1280, 720, 3), dtype=np.uint8),
            np.full((1280, 720, 3), 255, dtype=np.uint8),
            np.full((1280, 720, 3), (138, 167, 254), dtype=np.uint8),
            noisy_dark,
            np.full((720, 1280, 3), 80, dtype=np.uint8),
            None,
        ):
            self.assertFalse(COMMON._hif_list_still(bad, bad, view))
        self.assertFalse(COMMON._hif_list_still(tex_a, np.full((720, 1280, 3), 80, dtype=np.uint8), view))

    def test_hif_empty_card_cell_clamps_near_edges_without_wrap(self):
        frame = _textured_720p(90)
        frame[:80, :80] = 30
        frame[1200:, 640:] = 30
        self.assertTrue(COMMON._hif_empty_card_cell(frame, (5, 5)))
        self.assertTrue(COMMON._hif_empty_card_cell(frame, (715, 1275)))
        self.assertFalse(COMMON._hif_empty_card_cell(frame, (-100, -100)))
        self.assertFalse(COMMON._hif_empty_card_cell(frame, (800, 1400)))

    def test_hif_network_dialog_possible_delegates_bright_orange_and_rejects_run3_fps(self):
        dialog = _textured_720p(245)
        dialog[945:1000, 40:660] = (56, 141, 255)
        self.assertTrue(COMMON._hif_network_dialog_possible(dialog))
        self.assertTrue(COMMON._hif_network_dialog_possible(cv2.resize(dialog, (1080, 1920))))

        # Run #3 误报样本：NOW LOADING 浅桃橙、暖棕地板、黄绿运动服、全屏亮橙平帧、横屏
        for fp_bgr in ((138, 167, 254), (108, 151, 168), (95, 215, 215)):
            fp = _textured_720p(50)
            fp[945:1000, 40:660] = fp_bgr
            self.assertFalse(COMMON._hif_network_dialog_possible(fp), f"FP for {fp_bgr}")
        self.assertFalse(COMMON._hif_network_dialog_possible(np.full((1280, 720, 3), (56, 141, 255), dtype=np.uint8)))
        self.assertFalse(COMMON._hif_network_dialog_possible(np.full((720, 1280, 3), (56, 141, 255), dtype=np.uint8)))

    def test_hif_failure_strips_duplicated_hif_prefix_in_error_log(self):
        errors, debugs = [], []
        ctx = NS(tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: None)))))
        fake_logger = NS(
            error=errors.append,
            debug=debugs.append,
            warning=lambda *_a, **_k: None,
            info=lambda *_a, **_k: None,
        )
        with patch.object(COMMON, "logger", fake_logger), patch.object(COMMON, "save_debug_png", return_value=False):
            self.assertFalse(
                COMMON._hif_failure(
                    ctx,
                    "ProduceHIF__ProduceHIFDrinkFlag",
                    "满栏饮料操作",
                    "HIF满栏换饮料: 舍弃后未确认数量减少；「舍弃饮料:初星ホエイプロテイン」结果待确认",
                )
            )
            self.assertFalse(
                COMMON._hif_failure(
                    ctx,
                    "ProduceHIF__ProduceHIFDrinkFlag",
                    "满栏饮料操作",
                    "HIF满栏换饮料：全角冒号前缀同样剥离",
                )
            )
            self.assertFalse(
                COMMON._hif_failure(
                    ctx,
                    "ProduceHIF__ProduceCardsFlag",
                    "战斗通信",
                    "HIF通信错误持续超过60秒未恢复，安全停止",
                )
            )

        self.assertEqual(
            errors[0],
            "HIF安全停止: 满栏饮料操作，舍弃后未确认数量减少；「舍弃饮料:初星ホエイプロテイン」结果待确认；已保留当前培育现场",
        )
        self.assertNotIn("HIF满栏换饮料", errors[0])
        self.assertIn("HIF满栏换饮料", debugs[0])
        self.assertEqual(errors[1], "HIF安全停止: 满栏饮料操作，全角冒号前缀同样剥离；已保留当前培育现场")
        self.assertEqual(errors[2], "HIF安全停止: 战斗通信，HIF通信错误持续超过60秒未恢复，安全停止；已保留当前培育现场")

    def test_common_py_has_strictly_zero_runtime_maa_imports(self):
        source = (ROOT / "extensions/hif/agent/hif/action/common.py").read_text(encoding="utf-8")
        tree = ast.parse(source)

        def _is_type_checking_if(node: ast.AST) -> bool:
            return isinstance(node, ast.If) and (
                (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
                or (isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING")
            )

        runtime_maa: list[str] = []

        def _walk(node: ast.AST) -> None:
            if _is_type_checking_if(node):
                return
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "maa" or alias.name.startswith("maa."):
                        runtime_maa.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "maa" or mod.startswith("maa."):
                    runtime_maa.append(mod)
            for child in ast.iter_child_nodes(node):
                _walk(child)

        _walk(tree)
        self.assertEqual(runtime_maa, [])


if __name__ == "__main__":
    unittest.main()
