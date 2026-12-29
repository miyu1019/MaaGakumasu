"""切片 D 扩展回归单测：common / deck / shop 滚动、确认弹窗、体力/回血核验与定制收尾。"""
from __future__ import annotations

import pathlib
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

# 保留真实 numpy 与 cv2，完整覆盖暗幕像素统计、绿心/黄带定位、列表滚动与气泡检测。
_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
DECK = _MODS["deck"]
SHOP = _MODS["shop"]


def _make_heal_dialog_frame(
    *,
    banner_top: int = 400,
    banner_bottom: int = 444,
    include_hp_bar: bool = True,
    heart_rel_x: tuple[int, int] = (20, 44),
    coin_y: tuple[int, int] = (760, 800),
) -> np.ndarray:
    """构造 720×1280 体力回復確認 弹窗帧（黄标题带 + 可选绿进度条 + 绿心 + 黄 P 币行）。"""
    frame = np.full((1280, 720, 3), 240, dtype=np.uint8)
    # 黄色标题带（y∈[180,950], x∈[35,670], 宽>300px）
    frame[banner_top:banner_bottom, 50:650] = (45, 195, 245)
    # hp_roi = [275, bottom+175, 205, 70]
    hp_x, hp_y = 275, banner_bottom + 175
    if include_hp_bar:
        # 顶缘 160px 宽绿色进度条（宽>55，须被 _heal_fraction_roi 剔除，不与绿心混淆）
        frame[hp_y + 4 : hp_y + 10, hp_x + 10 : hp_x + 170] = (70, 210, 70)
    # 24×22 绿心（宽 24∈[15,55], 高 22∈[10,50]）
    hx0, hx1 = hp_x + heart_rel_x[0], hp_x + heart_rel_x[1]
    frame[hp_y + 28 : hp_y + 50, hx0:hx1] = (60, 215, 75)
    # 黄色 P 币图标（x∈[60,175], 宽高∈[25,80]）
    frame[coin_y[0] : coin_y[1], 90:130] = (40, 200, 235)
    return frame


def _fill_nonempty_grid(frame: np.ndarray, centers: list[tuple[int, int]]) -> None:
    """给卡格铺上亮纹理避免被判为空位或暗幕置灰卡。"""
    for idx, (x, y) in enumerate(centers):
        frame[y - 48 : y + 48, x - 48 : x + 48] = (235, 235, 235)
        frame[y - 30 : y + 30, x - 30 : x + 30] = (40 + (idx * 17) % 160, 120, 240)


class CommonExTest(unittest.TestCase):
    def test_swipe_running_end_hold_direct_fallback_and_no_duplicate_on_failure(self):
        direct_calls = []
        post_calls = []

        def fake_post_swipe(*args):
            post_calls.append(args)
            return NS(wait=lambda: NS(succeeded=True))

        # 1) end_hold=350 且存在 run_action_direct -> 走 Swipe 直调，不调 post_swipe
        ctx_direct = NS(
            tasker=NS(stopping=False, controller=NS(post_swipe=fake_post_swipe)),
            run_action_direct=lambda action, param: direct_calls.append((action, param)) or NS(success=True),
        )
        ok = COMMON.swipe_running(
            ctx_direct, 360, 1000, 360, 860, 900, end_hold=350, source_size=(1080, 1920)
        )
        self.assertTrue(ok)
        self.assertEqual(len(direct_calls), 1)
        self.assertEqual(post_calls, [])
        action_name, param = direct_calls[0]
        self.assertEqual(action_name, "Swipe")
        self.assertEqual(param.begin, [540, 1500, 1, 1])
        self.assertEqual(param.end, [[540, 1290, 1, 1]])
        self.assertEqual(param.duration, [900])
        self.assertEqual(param.end_hold, [350])

        # 2) 无 run_action_direct -> 降级 controller.post_swipe
        ctx_no_direct = NS(tasker=NS(stopping=False, controller=NS(post_swipe=fake_post_swipe)))
        self.assertTrue(COMMON.swipe_running(ctx_no_direct, 360, 1000, 360, 860, 900, end_hold=350))
        self.assertEqual(post_calls, [(360, 1000, 360, 860, 900)])

        # 3) run_action_direct 失败（success=False 或 None）-> 返回 False 且严禁重复走 post_swipe
        for bad_ret in (NS(success=False), None):
            post_calls.clear()
            ctx_fail = NS(
                tasker=NS(stopping=False, controller=NS(post_swipe=fake_post_swipe)),
                run_action_direct=lambda *_a: bad_ret,
            )
            self.assertFalse(COMMON.swipe_running(ctx_fail, 360, 1000, 360, 860, 900, end_hold=350))
            self.assertEqual(post_calls, [])

        # 4) run_action_direct 抛 TypeError（旧签名不兼容）-> 安全降级 post_swipe
        post_calls.clear()
        ctx_typeerr = NS(
            tasker=NS(stopping=False, controller=NS(post_swipe=fake_post_swipe)),
            run_action_direct=lambda *_a: (_ for _ in ()).throw(TypeError("unsupported")),
        )
        self.assertTrue(COMMON.swipe_running(ctx_typeerr, 360, 1000, 360, 860, 900, end_hold=350))
        self.assertEqual(len(post_calls), 1)

    def test_deck_card_disabled_dark_veil_vs_sleep_gray_art_vs_bright_card(self):
        box = [100, 500, 112, 112]
        frame = np.full((1280, 720, 3), 25, dtype=np.uint8)

        # 1) 暗幕置灰卡：有纹理(std>=8)，但亮度整体被暗幕压制至 q98∈[45,165], q999<=190 -> True
        disabled = frame.copy()
        disabled[500:612, 100:212] = (75, 78, 82)
        disabled[520:592, 120:192] = (128, 130, 132)
        self.assertTrue(COMMON.deck_card_disabled(disabled, box))

        # 2) 灰画风「眠気」卡：主体低饱和偏灰，但带高光白框/费用亮字（q98>165 且 q999>190）-> False
        nemuke = frame.copy()
        nemuke[500:612, 100:212] = (125, 125, 125)
        nemuke[512:528, 112:200] = (232, 232, 232)  # 顶缘亮框/标题条
        self.assertFalse(COMMON.deck_card_disabled(nemuke, box))

        # 3) 暗插画但含局部高光（q98=140 仍在区间，q999=225 > 190）-> False
        dark_art_glint = frame.copy()
        dark_art_glint[500:612, 100:212] = (60, 65, 70)
        dark_art_glint[520:590, 120:190] = (135, 140, 142)
        dark_art_glint[540:546, 150:158] = (225, 225, 225)
        self.assertFalse(COMMON.deck_card_disabled(dark_art_glint, box))

        # 4) 正常亮卡 -> False
        bright = frame.copy()
        bright[500:612, 100:212] = (240, 220, 190)
        bright[520:590, 120:190] = (60, 150, 245)
        self.assertFalse(COMMON.deck_card_disabled(bright, box))

        # 5) 纯色空位(std=0 < 8)与过小框(<80) -> False
        empty = frame.copy()
        empty[500:612, 100:212] = (90, 90, 90)
        self.assertFalse(COMMON.deck_card_disabled(empty, box))
        self.assertFalse(COMMON.deck_card_disabled(disabled, [100, 500, 60, 60]))

    def test_parse_stamina_fraction_ocr_anchoring_and_rejections(self):
        # 1) 以 '/' 行锚定，剥离下方无垂直重叠的 P 点残片
        with_p_below = [
            {"text": "❤28/35", "score": 0.96, "box": [330, 50, 90, 26]},
            {"text": "420", "score": 0.99, "box": [345, 88, 60, 24]},
        ]
        self.assertEqual(COMMON.parse_stamina_fraction_ocr(with_p_below), (28, 35))

        # 同行拆分框 + 下方 P 点行
        split_same_line = [
            {"text": "２８", "score": 0.92, "box": [330, 50, 32, 26]},
            {"text": "／３５", "score": 0.94, "box": [363, 50, 48, 26]},
            {"text": "180", "score": 0.98, "box": [350, 90, 50, 24]},
        ]
        self.assertEqual(COMMON.parse_stamina_fraction_ocr(split_same_line), (28, 35))

        # 2) 拒绝双斜杠（单框与双框）
        self.assertIsNone(COMMON.parse_stamina_fraction_ocr([{"text": "10/20/30", "score": 0.98}]))
        self.assertIsNone(
            COMMON.parse_stamina_fraction_ocr([
                {"text": "10/20", "score": 0.98, "box": [330, 50, 60, 26]},
                {"text": "20/30", "score": 0.98, "box": [330, 86, 60, 26]},
            ])
        )

        # 3) 拒绝数字间空格与 Cf 格式符断数；非数字间 Cf/变体选择符正常剥离
        self.assertIsNone(COMMON.parse_stamina_fraction_ocr([{"text": "2 8/35", "score": 0.98}]))
        self.assertIsNone(COMMON.parse_stamina_fraction_ocr([{"text": "2\u200b8/35", "score": 0.98}]))
        self.assertIsNone(COMMON.parse_stamina_fraction_ocr([{"text": "28/3\ufeff5", "score": 0.98}]))
        self.assertEqual(
            COMMON.parse_stamina_fraction_ocr([{"text": "❤\ufe0f\u200b28 / 35\u200c", "score": 0.95}]),
            (28, 35),
        )


class DeckExTest(unittest.TestCase):
    def test_confirm_dialog_same_line_x_ascending_and_low_title_overlap_anchor(self):
        frame = np.full((1280, 720, 3), 240, dtype=np.uint8)
        for cls, title_text, question_text in (
            (DECK.ProduceHIF__ProduceHIFCardDeleteAuto, "スキルカード削除", "このスキルカードを削除しますか？"),
            (DECK.ProduceHIF__ProduceHIFCardCopyAuto, "スキルカードコピー", "このスキルカードをコピーしますか？"),
        ):
            action = cls()
            # 场景 A：同行多框且右框 y 略小于左框（abs(dy)=8<=14），必须按 x 升序拼出「国民的アイドル+」
            with self.subTest(cls=cls.__name__, mode="same_line_x_sort"):
                def rec_same_line(_node, _img, pipeline_override=None):
                    param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                    roi, exp = param["roi"], param["expected"]
                    if roi == action.CONFIRM_TITLE_ROI and exp == action.CONFIRM_TITLE_EXPECTED:
                        return NS(hit=True, filtered_results=[NS(text=title_text, box=[160, 260, 300, 36])])
                    if exp == action.CONFIRM_QUESTION_EXPECTED:
                        return NS(hit=True, filtered_results=[NS(text=question_text, box=[80, 330, 500, 32])])
                    if exp == action.OCR_ALL:
                        return NS(
                            hit=True,
                            filtered_results=[
                                NS(text="アイドル+", box=[335, 430, 140, 30]),  # x 大但 y 更小
                                NS(text="国民的", box=[210, 438, 120, 30]),      # x 小且 dy=8<=14
                            ],
                        )
                    return NS(hit=False, filtered_results=[])

                ctx = NS(tasker=NS(stopping=False), run_recognition=rec_same_line)
                self.assertTrue(action._verify_confirm_dialog(ctx, frame, "国民的アイドル+"))
                self.assertFalse(action._verify_confirm_dialog(ctx, frame, "脚光+"))

            # 场景 B：短卡低位标题带（主 ROI 漏检，CONFIRM_TITLE_LOW_ROI 重叠区/低位 y=735 命中并动态计算 card_roi）
            with self.subTest(cls=cls.__name__, mode="low_title_anchor"):
                seen_rois = []

                def rec_low_title(_node, _img, pipeline_override=None):
                    param = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                    roi, exp = param["roi"], param["expected"]
                    seen_rois.append((list(roi), exp))
                    if roi == action.CONFIRM_TITLE_ROI and exp == action.CONFIRM_TITLE_EXPECTED:
                        return NS(hit=False, filtered_results=[])
                    if roi == action.CONFIRM_TITLE_LOW_ROI and exp == action.CONFIRM_TITLE_EXPECTED:
                        return NS(hit=True, filtered_results=[NS(text=title_text, box=[150, 735, 320, 38])])
                    if exp == action.CONFIRM_QUESTION_EXPECTED:
                        return NS(hit=True, filtered_results=[NS(text=question_text, box=[80, 810, 480, 30])])
                    if exp == action.OCR_ALL:
                        return NS(
                            hit=True,
                            filtered_results=[
                                NS(text="の基本+", box=[350, 895, 110, 28]),
                                NS(text="表現", box=[260, 902, 85, 28]),
                            ],
                        )
                    return NS(hit=False, filtered_results=[])

                ctx = NS(tasker=NS(stopping=False), run_recognition=rec_low_title)
                self.assertEqual(action.CONFIRM_TITLE_ROI[1] + action.CONFIRM_TITLE_ROI[3], 720)
                self.assertEqual(action.CONFIRM_TITLE_LOW_ROI[1], 650)  # 70px 重叠区 [650..720]
                self.assertTrue(action._verify_confirm_dialog(ctx, frame, "表現の基本+"))
                # title_bottom = 773 -> question_roi=[30,788,660,115] -> card_top=max(873,865)=873 -> card_roi=[175,873,500,122]
                self.assertIn(([30, 788, 660, 115], action.CONFIRM_QUESTION_EXPECTED), seen_rois)
                self.assertIn(([175, 873, 500, 122], action.OCR_ALL), seen_rois)
                self.assertFalse(action._verify_confirm_dialog(ctx, frame, "脚光+"))

    def test_deck_swipe_list_forwards_end_hold_350(self):
        ctx = NS(tasker=NS(stopping=False))
        for cls in (
            DECK.ProduceHIF__ProduceHIFExchangeAuto,
            DECK.ProduceHIF__ProduceHIFCardDeleteAuto,
            DECK.ProduceHIF__ProduceHIFCardCopyAuto,
        ):
            action = cls()
            recorded = []
            with patch.object(COMMON, "swipe_running", side_effect=lambda *a, **kw: recorded.append((a, kw)) or True):
                self.assertTrue(action._swipe_list(ctx, 1))
                self.assertTrue(action._swipe_list(ctx, -1))
            self.assertEqual(len(recorded), 2, cls.__name__)
            self.assertEqual(recorded[0][1].get("end_hold"), 350, cls.__name__)
            self.assertEqual(recorded[1][1].get("end_hold"), 350, cls.__name__)
            self.assertEqual(recorded[0][0][2], cls.SWIPE_SPAN[0])
            self.assertEqual(recorded[0][0][4], cls.SWIPE_SPAN[1])
            self.assertEqual(recorded[1][0][2], cls.SWIPE_SPAN[1])
            self.assertEqual(recorded[1][0][4], cls.SWIPE_SPAN[0])


class ShopExTest(unittest.TestCase):
    def setUp(self):
        SHOP._hif_recovery.pending = None
        SHOP.ProduceHIF__ProduceHIFConsultAuto._shop_finished_until = 0.0
        SHOP.ProduceHIF__ProduceHIFCardCustomAuto._skip_heal_until = 0.0

    def tearDown(self):
        SHOP._hif_recovery.pending = None
        SHOP.ProduceHIF__ProduceHIFConsultAuto._shop_finished_until = 0.0
        SHOP.ProduceHIF__ProduceHIFCardCustomAuto._skip_heal_until = 0.0

    def test_stamina_day_vs_shop_roi_split_and_all_results_fallback(self):
        self.assertEqual(SHOP.STAMINA_DAY_ROI, [328, 56, 122, 50])
        self.assertEqual(SHOP.STAMINA_SHOP_ROI, [328, 48, 122, 42])
        self.assertEqual(SHOP.STAMINA_INTERVAL_SHOP_ROI, [328, 48, 122, 42])
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        seen_rois = []

        def rec_fallback(_node, _img, pipeline_override=None):
            seen_rois.append(list(pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"]))
            return NS(
                hit=False,
                filtered_results=[],
                all_results=[
                    NS(text="31", score=0.92, box=[336, 52, 28, 26]),
                    NS(text="/35", score=0.93, box=[365, 52, 42, 26]),
                    NS(text="260", score=0.99, box=[350, 92, 52, 24]),
                ],
            )

        ctx = NS(tasker=NS(stopping=False), run_recognition=rec_fallback)
        self.assertEqual(SHOP.read_hud_stamina(ctx, frame, SHOP.STAMINA_DAY_ROI), (31, 35))
        self.assertEqual(SHOP.read_hud_stamina(ctx, frame, SHOP.STAMINA_SHOP_ROI), (31, 35))
        self.assertEqual(seen_rois, [SHOP.STAMINA_DAY_ROI, SHOP.STAMINA_SHOP_ROI])

    def test_heal_green_heart_crop_and_algebraic_cross_check_cases(self):
        action = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
        frame = _make_heal_dialog_frame(banner_top=400, banner_bottom=444, include_hp_bar=True)
        hp_roi = [275, 444 + 175, 205, 70]
        # 1) 绿心切框：忽略上方 160px 宽绿进度条，精准切至绿心右缘 +3px (275 + 44 + 3 = 322)
        cropped = action._heal_fraction_roi(frame, hp_roi)
        self.assertEqual(cropped, [322, 619, 158, 70])

        def make_quote_ctx(hp_text: str, amount_text: str, q_text: str, before_text: str, after_text: str):
            def run_rec(_node, _img, pipeline_override=None):
                p = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                roi = p["roi"]
                if roi == [35, 400, 340, 44]:
                    return NS(hit=True, filtered_results=[NS(text="体力回復確認", score=0.98, box=[40, 405, 180, 32])])
                if roi == cropped:
                    return NS(hit=True, filtered_results=[NS(text=hp_text, score=0.96, box=[330, 635, 90, 28])])
                if roi == [295, 444 + 80, 140, 80]:
                    return NS(hit=True, filtered_results=[NS(text=amount_text, score=0.97, box=[320, 540, 60, 34])])
                if roi == [45, 444 + 16, 620, 70]:
                    return NS(hit=True, filtered_results=[NS(text=q_text, score=0.97, box=[70, 470, 420, 32])])
                if roi == [285, 750, 115, 60]:
                    return NS(hit=True, filtered_results=[NS(text=before_text, score=0.97, box=[300, 766, 70, 28])])
                if roi == [455, 750, 130, 60]:
                    return NS(hit=True, filtered_results=[NS(text=after_text, score=0.97, box=[470, 768, 70, 28])])
                return NS(hit=False, filtered_results=[])

            return NS(tasker=NS(stopping=False), run_recognition=run_rec)

        # 2) 正常扣款：20/35 -> +10 -> 30/35，扣 50P (300 -> 250)
        res_ok = action._read_heal_dialog_quote(
            make_quote_ctx("30/35", "+10", "体力を10回復しますか？", "300", "250"),
            frame,
            expected_health=(20, 35),
        )
        self.assertTrue(res_ok["ok"], res_ok)
        self.assertEqual(res_ok["quote"], {"amount": 10, "projected": 30, "maximum": 35, "before": 300, "after": 250, "cost": 50})

        # 3) 满血截断末步 10P：20/33 -> +13 -> 33/33，费用 70P（拒绝 65P，通过 70P）
        res_full_ok = action._read_heal_dialog_quote(
            make_quote_ctx("33/33", "+13", "体力を13回復しますか？", "200", "130"),
            frame,
            expected_health=(20, 33),
        )
        self.assertTrue(res_full_ok["ok"], res_full_ok)
        self.assertEqual(res_full_ok["quote"]["cost"], 70)

        res_full_bad = action._read_heal_dialog_quote(
            make_quote_ctx("33/33", "+13", "体力を13回復しますか？", "200", "135"),
            frame,
            expected_health=(20, 33),
        )
        self.assertFalse(res_full_bad["ok"])
        self.assertEqual(res_full_bad["reason"], "cross_check")

    def test_heal_before_customization_anomaly_cancel_and_retry_frame_passthrough(self):
        # 场景 A：余额异常（expected_points=300 但弹窗读出 before=280 -> points_mismatch）连续 3 帧不通过，安全取消不点回復する
        frame_a = _make_heal_dialog_frame()
        action_a = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
        action_a._heal_entry_health = (20, 35)
        action_a._heal_entry_points = 300
        clicks_a = []
        plus_calls = [0]

        def rec_a(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceHIFCardCustomFlag":
                return NS(hit=True)
            p = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            exp, roi = p.get("expected"), p.get("roi")
            if exp == "体力回復確認":
                return NS(hit=True)
            if p.get("template") == "shopping_plus.png":
                plus_calls[0] += 1
                return NS(hit=True, box=[570, 920, 48, 48]) if plus_calls[0] == 1 else NS(hit=False)
            if exp == "キャンセル":
                return NS(hit=True, box=[160, 1130, 120, 50])
            if exp == "回復する":
                return NS(hit=True, box=[460, 1130, 120, 50])
            if roi == [35, 400, 340, 44]:
                return NS(hit=True, filtered_results=[NS(text="体力回復確認", score=0.98, box=[40, 405, 180, 32])])
            if roi == [322, 619, 158, 70]:
                return NS(hit=True, filtered_results=[NS(text="30/35", score=0.96, box=[330, 635, 90, 28])])
            if roi == [295, 524, 140, 80]:
                return NS(hit=True, filtered_results=[NS(text="+10", score=0.97, box=[320, 540, 60, 34])])
            if roi == [45, 460, 620, 70]:
                return NS(hit=True, filtered_results=[NS(text="体力を10回復しますか？", score=0.97, box=[70, 470, 420, 32])])
            if roi == [285, 750, 115, 60]:
                return NS(hit=True, filtered_results=[NS(text="280", score=0.97, box=[300, 766, 70, 28])])  # 与 300 不符
            if roi == [455, 750, 130, 60]:
                return NS(hit=True, filtered_results=[NS(text="230", score=0.97, box=[470, 768, 70, 28])])
            return NS(hit=False, filtered_results=[])

        ctx_a = NS(
            tasker=NS(stopping=False),
            run_recognition=rec_a,
            get_node_data=lambda n: {"enabled": True} if n == action_a.HEAL_NODE else {},
        )
        with patch.object(SHOP.ProduceHIF__ProduceHIFConsultAuto, "_v2_custom_shop", return_value=None), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=frame_a), \
                patch.object(COMMON, "wait_running", return_value=True), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks_a.append((x, y)) or True):
            self.assertTrue(action_a._heal_before_customization(ctx_a))

        # 确认点过打开(622,930)、+1次(594,944)、最终点了キャンセル(220,1155)，绝未点回復する(520,1155)
        self.assertIn((220, 1155), clicks_a)
        self.assertNotIn((520, 1155), clicks_a)
        self.assertIsNone(SHOP._hif_recovery.pending)

        # 场景 B：首帧动画未稳 OCR 缺字段 -> 第 2 帧核验通过，必须把第 2 帧透传给 _heal_button_pos 并点击第 2 帧按钮坐标
        frame_stale = _make_heal_dialog_frame()
        frame_fresh = _make_heal_dialog_frame()
        frame_fresh[0, 0] = (1, 2, 3)  # 区分两帧对象与内容
        action_b = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
        action_b._heal_entry_health = (20, 35)
        action_b._heal_entry_points = 300
        clicks_b = []
        button_frames = []
        # 截图序：开弹窗检测(stale) -> plus#1(stale) -> plus#2无(stale) -> 初次校验(stale) -> 重试校验第2帧(fresh) -> 等待回商店×4
        cap_seq = [frame_stale, frame_stale, frame_stale, frame_stale, frame_fresh] + [frame_fresh] * 6
        cap_idx = [0]
        plus_b = [0]

        def next_cap(_ctx):
            img = cap_seq[min(cap_idx[0], len(cap_seq) - 1)]
            cap_idx[0] += 1
            return img

        def rec_b(node, img, pipeline_override=None):
            if node == "ProduceHIF__ProduceHIFCardCustomFlag":
                return NS(hit=True)
            p = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            exp, roi = p.get("expected"), p.get("roi")
            if exp == "体力回復確認":
                return NS(hit=True)
            if p.get("template") == "shopping_plus.png":
                plus_b[0] += 1
                return NS(hit=True, box=[570, 920, 48, 48]) if plus_b[0] == 1 else NS(hit=False)
            if exp == "回復する":
                button_frames.append(img)
                # 仅 fresh 帧能读出回復する按钮，证明透传了核验成功的第 2 帧
                return NS(hit=True, box=[480, 1140, 100, 40]) if img is frame_fresh else NS(hit=False)
            if roi == [35, 400, 340, 44]:
                return NS(hit=True, filtered_results=[NS(text="体力回復確認", score=0.98, box=[40, 405, 180, 32])])
            if roi == [322, 619, 158, 70]:
                return NS(hit=True, filtered_results=[NS(text="30/35", score=0.96, box=[330, 635, 90, 28])])
            if roi == [295, 524, 140, 80]:
                return NS(hit=True, filtered_results=[NS(text="+10", score=0.97, box=[320, 540, 60, 34])])
            if roi == [45, 460, 620, 70]:
                return NS(hit=True, filtered_results=[NS(text="体力を10回復しますか？", score=0.97, box=[70, 470, 420, 32])])
            if roi == [285, 750, 115, 60]:
                return NS(hit=True, filtered_results=[NS(text="300", score=0.97, box=[300, 766, 70, 28])])
            if roi == [455, 750, 130, 60]:
                # 首帧(frame_stale)缺 after，第 2 帧(frame_fresh)读出 250
                if img is frame_fresh:
                    return NS(hit=True, filtered_results=[NS(text="250", score=0.97, box=[470, 768, 70, 28])])
                return NS(hit=False, filtered_results=[])
            return NS(hit=False, filtered_results=[])

        ctx_b = NS(
            tasker=NS(stopping=False),
            run_recognition=rec_b,
            get_node_data=lambda n: {"enabled": True} if n == action_b.HEAL_NODE else {},
        )
        with patch.object(SHOP.ProduceHIF__ProduceHIFConsultAuto, "_v2_custom_shop", return_value=None), \
                patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=next_cap), \
                patch.object(COMMON, "wait_running", return_value=True), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks_b.append((x, y)) or True):
            self.assertTrue(action_b._heal_before_customization(ctx_b))

        self.assertEqual(button_frames, [frame_fresh])
        self.assertIn((530, 1160), clicks_b)
        self.assertIsNone(SHOP._hif_recovery.pending)

    def test_card_custom_scroll_over_12_cards_and_rewind_after_back_to_list(self):
        action = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
        action._queue = ["目標A+", "目標B+"]
        action._queue_idx = 0
        action._cur_card = "目標A+"

        page0 = np.full((1280, 720, 3), 25, dtype=np.uint8)
        _fill_nonempty_grid(page0, action.CARD_GRID)
        page1 = np.full((1280, 720, 3), 25, dtype=np.uint8)
        # 下滑 147px 后第 4 行 (row=3) 落在 y=918，可点范围 [624, 965]
        scrolled_centers = [(x, y) for y in (624, 771, 918) for x in action.SELECT_COLUMN_X]
        _fill_nonempty_grid(page1, scrolled_centers)

        clicks = []
        swipes = []
        ctx = NS(tasker=NS(stopping=False), run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]))

        # 1) 首屏第 12 格（index=11）非目标 -> 向下滚动 >12 张卡，定位第 13 格（row=3, col=0 @ (140,918)）并透传 end_hold=350
        action._card_selected = True
        action._try_idx = 11
        action._select_active_pos = action.CARD_GRID[11]
        scroll_caps = [page0, page1, page1]

        with patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=lambda _c: scroll_caps.pop(0) if scroll_caps else page1), \
                patch.object(COMMON, "wait_running", return_value=True), \
                patch.object(COMMON, "swipe_running", side_effect=lambda *a, **kw: swipes.append((a, kw)) or True), \
                patch.object(COMMON, "_hif_list_scroll_shift", return_value=147), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks.append((x, y)) or True):
            act = action._advance_select_candidate(ctx, page0, "首屏第12格非目标")

        self.assertEqual(act, "pick")
        self.assertEqual(action._select_list_offset, 147)
        self.assertEqual(action._try_idx, 12)
        self.assertEqual(action._select_active_pos, (140, 918))
        self.assertEqual(swipes[-1][1].get("end_hold"), 350)
        self.assertEqual(clicks[-1], (140, 918))

        # 2) 在滚动偏移>0 命中「目標A+」进详情，自动打标 _select_needs_rewind=True
        with patch.object(action, "_wait_selected_card", return_value=("ready", "目標A+")), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks.append((x, y)) or True):
            self.assertEqual(action._handle_select(ctx, page1), "detail")
        self.assertTrue(action._select_needs_rewind)

        # 3) 「一覧に戻る」返回选卡页后（队列尚余 目標B+），先上滑回顶至列表静止，再从首屏第 1 格重新扫描
        action._advance_queue(completed=True)
        clicks.clear()
        swipes.clear()
        rewind_caps = [page1, page0, page0, page0, page0, page0, page0]

        def rec_select_left(_node, _img, pipeline_override=None):
            roi = pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"]
            if roi == action.SELECT_LEFT_ROI:
                return NS(hit=True, filtered_results=[NS(text="あと1枚", box=[250, 1078, 80, 18])])
            return NS(hit=False, filtered_results=[])

        ctx_rewind = NS(tasker=NS(stopping=False), run_recognition=rec_select_left)
        with patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=lambda _c: rewind_caps.pop(0) if rewind_caps else page0), \
                patch.object(COMMON, "wait_running", return_value=True), \
                patch.object(COMMON, "swipe_running", side_effect=lambda *a, **kw: swipes.append((a, kw)) or True), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks.append((x, y)) or True):
            act_after_return = action._handle_select(ctx_rewind, page1)

        self.assertEqual(act_after_return, "pick")
        self.assertFalse(action._select_needs_rewind)
        self.assertEqual(action._select_list_offset, 0)
        self.assertEqual(action._try_idx, 0)
        self.assertEqual(clicks[-1], action.CARD_GRID[0])
        # 上滑方向 y1=790 -> y2=940，且透传 end_hold=350
        self.assertTrue(len(swipes) >= 1)
        self.assertEqual((swipes[0][0][2], swipes[0][0][4]), (790, 940))
        self.assertEqual(swipes[0][1].get("end_hold"), 350)

    def test_customized_badge_cache_skips_completed_cells_without_repeat_ocr(self):
        action = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
        frame = np.full((1280, 720, 3), 25, dtype=np.uint8)
        _fill_nonempty_grid(frame, action.CARD_GRID)
        badge_ocr_calls = [0]

        def rec_badges(_node, _img, pipeline_override=None):
            p = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if p["roi"] == action.SELECT_CUSTOMIZED_BADGE_ROI and p["expected"] == action.SELECT_CUSTOMIZED_BADGE_EXPECTED:
                badge_ocr_calls[0] += 1
                # 第 1 格 (140,624) 与第 3 格 (433,624) 高分命中 カスタマイズ済；第 2 格低分 (0.80) 忽略
                return NS(
                    hit=True,
                    filtered_results=[
                        NS(text="カスタマイズ済", score=0.95, box=[100, 610, 80, 28]),
                        NS(text="カスタマイズ済", score=0.80, box=[246, 610, 80, 28]),
                        NS(text="カスタマイズ済", score=0.92, box=[393, 610, 80, 28]),
                    ],
                )
            return NS(hit=False, filtered_results=[])

        ctx = NS(tasker=NS(stopping=False), run_recognition=rec_badges)
        # 首次调用：跳第 1 格，命中第 2 格 (index=1)，触发 1 次徽标 OCR
        self.assertEqual(action._next_selectable_card(frame, 0, context=ctx), 1)
        self.assertEqual(badge_ocr_calls[0], 1)
        # 同页复用缓存：从 index=2 续扫，跳第 3 格，命中第 4 格 (index=3)，不重复 OCR
        self.assertEqual(action._next_selectable_card(frame, 2, context=ctx), 3)
        self.assertEqual(badge_ocr_calls[0], 1)
        # 重置滚动缓存后才再次触发 OCR
        action._reset_select_scroll()
        self.assertEqual(action._next_selectable_card(frame, 0, context=ctx), 1)
        self.assertEqual(badge_ocr_calls[0], 2)

    def test_last_customization_all_options_cap_exact_receipt(self):
        action = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
        action.custom_cards = {
            "国民的アイドル+": {
                "card_id": 100,
                "option_count": 3,
                "menu": [
                    {"id": 1001, "name": "消费-1", "pos": action.MENU_ITEMS[0], "index": 0, "max": 1, "target": 1},
                    {"id": 1002, "name": "追加+1", "pos": action.MENU_ITEMS[1], "index": 1, "max": 1, "target": 1},
                ],
            }
        }
        action._queue = ["国民的アイドル+"]
        action._queue_idx = 0
        action._cur_card = "国民的アイドル+"
        action._last_total = 1
        action._option_counts = {1001: 1, 1002: 0}
        action._pending_option = 1002
        SHOP._hif_recovery.pending = "定制:国民的アイドル+:1002"

        dark_frame = np.full((1280, 720, 3), 40, dtype=np.uint8)
        clicks = []
        # 仅 2/3 项显示上限时，_all_options_at_custom_limit 必须判 False
        def rec_partial(_node, _img, pipeline_override=None):
            p = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if p["expected"] == "カスタマイズ上限" and p["roi"] in action.MENU_LIMIT_ROIS[:2]:
                return NS(hit=True, filtered_results=[NS(text="カスタマイズ上限")])
            return NS(hit=False, filtered_results=[])

        self.assertFalse(action._all_options_at_custom_limit(NS(run_recognition=rec_partial), dark_frame))

        # 全部 3 项齐变 カスタマイズ上限、合計标签消失且气泡未捕获 -> 精确成功回执，保留 1001=1 并将 1002 推进至 1
        def rec_all_capped(_node, _img, pipeline_override=None):
            p = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if p["expected"] == "カスタマイズ上限" and p["roi"] in action.MENU_LIMIT_ROIS:
                return NS(hit=True, filtered_results=[NS(text="カスタマイズ上限")])
            return NS(hit=False, filtered_results=[])

        ctx = NS(tasker=NS(stopping=False), run_recognition=rec_all_capped)
        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=dark_frame), \
                patch.object(COMMON, "wait_running", return_value=True), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks.append((x, y)) or True):
            res = action._handle_execution_confirmation(ctx, dark_frame)

        self.assertEqual(res, "list")
        self.assertIn("国民的アイドル+", action.done_cards)
        self.assertEqual(action.skipped_cards, {})
        self.assertIsNone(SHOP._hif_recovery.pending)
        self.assertEqual(clicks, [action.BACK_TO_LIST_POS])

    def test_dismiss_comment_bubble_success_and_failure_no_blind_end_click(self):
        bubble_frame = np.full((1280, 720, 3), 60, dtype=np.uint8)
        bubble_frame[975:1085, 60:660] = (250, 250, 250)  # 纯白偶像评论气泡遮挡底栏
        clean_frame = np.full((1280, 720, 3), 60, dtype=np.uint8)

        consult = SHOP.ProduceHIF__ProduceHIFConsultAuto()
        self.assertTrue(consult._comment_bubble_present(bubble_frame))
        self.assertFalse(consult._comment_bubble_present(clean_frame))

        def rec_consult_header(_node, _img, pipeline_override=None):
            p = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if p["roi"] == consult.SHOP_TITLE_ROI:
                return NS(hit=True, filtered_results=[NS(text="相談")])
            if p["roi"] == consult.END_ROI:
                return NS(hit=True, filtered_results=[NS(text="終了", box=[600, 1060, 80, 40])])
            return NS(hit=False, filtered_results=[])

        # 1) 成功关闭气泡 -> 点一次 (360,1020) 后清屏，随后正常点击 終了
        clicks_ok = []
        seq_ok = [bubble_frame, clean_frame, clean_frame]
        ctx_ok = NS(tasker=NS(stopping=False), run_recognition=rec_consult_header)
        with patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=lambda _c: seq_ok.pop(0) if seq_ok else clean_frame), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks_ok.append((x, y)) or True):
            consult._finish_consult(ctx_ok)
        self.assertEqual(clicks_ok, [consult.COMMENT_BUBBLE_TAP_POINT, (640, 1080)])

        # 2) 三次点击仍未关闭 -> 相谈退出拒绝盲点 終了，且不开启结束门控
        consult._shop_finished_until = 0.0
        clicks_fail = []
        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=bubble_frame), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks_fail.append((x, y)) or True):
            consult._finish_consult(ctx_ok)
        self.assertEqual(clicks_fail, [consult.COMMENT_BUBBLE_TAP_POINT] * 3)
        self.assertEqual(consult._shop_finished_until, 0.0)

        # 3) 顶部非商店标题时，零点击直接返回 False
        clicks_wrong = []
        ctx_no_header = NS(tasker=NS(stopping=False), run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]))
        with patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks_wrong.append((x, y)) or True):
            self.assertFalse(consult._dismiss_comment_bubble(ctx_no_header, image=bubble_frame, interval=False))
        self.assertEqual(clicks_wrong, [])

        # 4) CardCustomAuto._skip_customization 气泡未关闭 -> 严禁盲点 TERMINATE_POS，走 _hand_back 安全交回
        custom = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
        custom_clicks = []
        hand_backs = []
        ctx_interval = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: bubble_frame)))),
            run_recognition=lambda node, _img, pipeline_override=None: (
                NS(hit=True) if node == "ProduceHIF__ProduceHIFCardCustomFlag" else NS(hit=False, filtered_results=[])
            ),
        )
        with patch.object(COMMON, "_hif_observe_result", return_value=True), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=bubble_frame), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: custom_clicks.append((x, y)) or True), \
                patch.object(custom, "_hand_back", side_effect=lambda *a, **kw: hand_backs.append((a, kw)) or True):
            self.assertTrue(custom._skip_customization(ctx_interval, "测试气泡阻挡"))

        self.assertNotIn(custom.TERMINATE_POS, custom_clicks)
        self.assertEqual(custom_clicks, [consult.COMMENT_BUBBLE_TAP_POINT] * 3)
        self.assertEqual(len(hand_backs), 1)
        self.assertIn("评论气泡未关闭", hand_backs[0][0][2])

        # 5) CardCustomAuto._handle_main (_done_all=True) 气泡未关闭 -> 返回 unknown 且不盲点 TERMINATE_POS
        custom_main = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
        custom_main._done_all = True
        custom_main._shop_consumption_stopped = True
        custom_main._stamina_max_sampled = True
        main_clicks = []
        with patch.object(custom_main, "_customization_enabled", return_value=False), \
                patch.object(SHOP.ProduceHIF__ProduceHIFConsultAuto, "_buy_custom_end_drinks_enabled", return_value=False), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=bubble_frame), \
                patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: main_clicks.append((x, y)) or True):
            self.assertEqual(custom_main._handle_main(ctx_interval, bubble_frame), "unknown")
        self.assertNotIn(custom_main.TERMINATE_POS, main_clicks)
        self.assertEqual(main_clicks, [consult.COMMENT_BUBBLE_TAP_POINT] * 3)


if __name__ == "__main__":
    unittest.main()
