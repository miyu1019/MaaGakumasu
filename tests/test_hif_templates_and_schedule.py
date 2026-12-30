"""HIF 视觉模板重采、流水线加固、第 3/6 天分天日志与结算复验去重专项单测。"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
SCHEDULE = _MODS["schedule"]


def _load_png(rel_path: str) -> np.ndarray:
    path = CONTENT_ROOT / "resource/base/image" / rel_path
    assert path.is_file(), f"Missing template: {path}"
    img = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
    assert img is not None, f"Unreadable template: {path}"
    return img


def _has_save_draw_lines(bgr: np.ndarray) -> bool:
    pure_g = (bgr[:, :, 1] > 240) & (bgr[:, :, 0] < 20) & (bgr[:, :, 2] < 20)
    pure_r = (bgr[:, :, 2] > 240) & (bgr[:, :, 0] < 20) & (bgr[:, :, 1] < 20)
    pure_b = (bgr[:, :, 0] > 240) & (bgr[:, :, 1] < 20) & (bgr[:, :, 2] < 20)
    return bool(pure_g.any() or pure_r.any() or pure_b.any())


def _roi_intersects(box, roi) -> bool:
    bx, by, bw, bh = box
    rx, ry, rw, rh = roi
    return not (bx + bw <= rx or rx + rw <= bx or by + bh <= ry or ry + rh <= by)


def _ocr_match_entries(entries, roi, expected):
    hits = []
    for text, box, score in entries:
        if not _roi_intersects(box, roi):
            continue
        if expected and not re.search(expected, text):
            continue
        hits.append(NS(text=text, box=list(box), score=score))
    return NS(hit=bool(hits), filtered_results=hits, best_result=(hits[0] if hits else None))


class TemplateAndPipelineContractsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif = json.loads((CONTENT_ROOT / "resource/base/pipeline/HIF.json").read_text(encoding="utf-8"))

    def test_rechallenge_template_is_clean_white_interior_and_matches_under_bright_bg(self):
        tpl = _load_png("hif/produce/hif_rechallenge.png")
        self.assertEqual(tpl.shape, (42, 156, 3))
        self.assertFalse(_has_save_draw_lines(tpl))

        # 整圈外缘均为白底内部像素，彻底无透底偶像背景、无 あと3回 徽章、无橙色 次へ 边
        perimeter = np.concatenate([tpl[0, :], tpl[-1, :], tpl[:, 0], tpl[:, -1]], axis=0)
        self.assertGreaterEqual(int(perimeter.min()), 220)

        # ROI 与匹配位置契约
        rc_cls = SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto
        self.assertEqual(rc_cls.RECHALLENGE_ROI, [10, 1080, 220, 100])
        self.assertEqual(rc_cls.RECHALLENGE_COUNT_ROI, [8, 1060, 182, 50])

        # RECHALLENGE_COUNT_ROI 须同时完整包住 あと3回 徽章与宽免费再挑战徽章，并远离 x=232 橙色 次へ 按钮
        cx, cy, cw, ch = rc_cls.RECHALLENGE_COUNT_ROI
        for badge_box in ([17, 1072, 92, 32], [23, 1075, 156, 25], [23, 1075, 77, 26]):
            bx, by, bw, bh = badge_box
            self.assertGreaterEqual(bx, cx)
            self.assertGreaterEqual(by, cy)
            self.assertLessEqual(bx + bw, cx + cw)
            self.assertLessEqual(by + bh, cy + ch)
        self.assertLess(cx + cw, 232)

        # 在暗底与亮衣合成背景 [210, 200, 220] 下贴入纯白胶囊均 >= 0.99，且 _rechallenge_enabled 区分白/灰钮
        rx, ry, rw, rh = rc_cls.RECHALLENGE_ROI
        for bg_bgr in ((30, 35, 40), (210, 200, 220)):
            frame = np.empty((1280, 720, 3), dtype=np.uint8)
            frame[:, :] = bg_bgr
            frame[1104:1160, 20:204] = (252, 252, 252)
            frame[1112:1154, 32:188] = tpl
            res = cv2.matchTemplate(frame[ry:ry + rh, rx:rx + rw], tpl, cv2.TM_CCOEFF_NORMED)
            _, score, _, loc = cv2.minMaxLoc(res)
            self.assertGreaterEqual(score, 0.99, bg_bgr)
            center = (rx + loc[0] + tpl.shape[1] // 2, ry + loc[1] + tpl.shape[0] // 2)
            self.assertTrue(rc_cls._rechallenge_enabled(frame, center))

            # 模拟次数耗尽置灰（~185）仍可由 _rechallenge_enabled 准确拒判
            disabled = (frame.astype(np.float32) * (185.0 / 252.0)).astype(np.uint8)
            self.assertFalse(rc_cls._rechallenge_enabled(disabled, center))

        # 负样本（无字白胶囊、纯橙按钮区）得分远低于 0.85
        for neg_bgr in ((250, 250, 250), (45, 130, 245)):
            neg_frame = np.full((rh, rw, 3), neg_bgr, dtype=np.uint8)
            neg_frame[20:70, 20:190] = (240, 240, 240) if neg_bgr[0] < 100 else (235, 235, 235)
            score = float(cv2.matchTemplate(neg_frame, tpl, cv2.TM_CCOEFF_NORMED).max())
            self.assertLess(score, 0.50)

    def test_skip_round_templates_align_with_skip_round_3_and_reject_white_top_fadein(self):
        tpl1 = _load_png("hif/produce/skip_round_1.png")
        tpl2 = _load_png("hif/produce/skip_round_2.png")
        tpl3 = _load_png("hif/produce/skip_round_3.png")
        for name, img in (("skip_round_1", tpl1), ("skip_round_2", tpl2), ("skip_round_3", tpl3)):
            self.assertEqual(img.shape, (64, 66, 3), name)
            self.assertFalse(_has_save_draw_lines(img), name)

        # 下半 SKIP 文案与现有 skip_round_3.png 像素级对齐
        for name, img in (("skip_round_1", tpl1), ("skip_round_2", tpl2)):
            skip_ncc = float(cv2.matchTemplate(img[38:, :], tpl3[38:, :], cv2.TM_CCOEFF_NORMED)[0, 0])
            self.assertGreaterEqual(skip_ncc, 0.98, name)

        # 合成 #928 淡入首帧白顶负样本（白框 + SKIP 已绘出、上方心形/箭头尚未出现）均 < 0.70
        white_top = tpl3.copy()
        white_top[:38, :] = (245, 245, 245)
        for name, img in (("skip_round_1", tpl1), ("skip_round_2", tpl2), ("skip_round_3", tpl3)):
            neg_score = float(cv2.matchTemplate(white_top, img, cv2.TM_CCOEFF_NORMED)[0, 0])
            self.assertLess(neg_score, 0.70, f"{name} white-top score={neg_score:.4f}")

        # HIF.json::ProduceRecognitionSkipRound 按 Score 排序，优先新图并置旧兜底于末尾
        param = self.hif["ProduceHIF__ProduceRecognitionSkipRound"]["recognition"]["param"]
        self.assertEqual(param.get("order_by"), "Score")
        self.assertEqual(
            param["template"],
            [
                "hif/produce/skip_round_3.png",
                "hif/produce/skip_round_2.png",
                "hif/produce/skip_round_1.png",
                "produce/skip_round.png",
            ],
        )

    def test_produce_skip_threshold_isolates_orange_active_button(self):
        skip_param = self.hif["ProduceHIF__ProduceSkip"]["recognition"]["param"]
        self.assertAlmostEqual(skip_param["threshold"], 0.86)
        self.assertEqual(skip_param["roi"], [553, 1154, 166, 91])
        self.assertEqual(skip_param["template"], ["hif/produce/skip_chat.png", "hif/produce/skip_chat_1.png"])

        # 校验灰底未开启图在亮度扰动下仍远高于 0.86，而将灰底染为实机橙底 BGR(91,152,246) 低于 0.86
        tpl = _load_png("hif/produce/skip_chat.png")[:, :, :3]
        bright_shift = np.clip(tpl.astype(np.int16) + 15, 0, 255).astype(np.uint8)
        self.assertGreaterEqual(float(cv2.matchTemplate(bright_shift, tpl, cv2.TM_CCOEFF_NORMED)[0, 0]), 0.98)

        orange_btn = tpl.copy()
        gray_bg = (tpl.max(axis=2) < 210) & (tpl.min(axis=2) > 120)
        orange_btn[gray_bg] = (91, 152, 246)
        orange_score = float(cv2.matchTemplate(orange_btn, tpl, cv2.TM_CCOEFF_NORMED)[0, 0])
        self.assertLess(orange_score, skip_param["threshold"])

    def test_sp_reward_flag_removes_pre_wait_freezes_and_rest_flag_removes_generic_focus(self):
        sp_node = self.hif["ProduceHIF__ProduceHIFSPRewardFlag"]
        self.assertEqual(sp_node["recognition"]["type"], "OCR")
        self.assertNotIn("pre_wait_freezes", sp_node)
        self.assertEqual(sp_node["action"]["type"], "Click")

        rest_node = self.hif["ProduceHIF__ProduceHIFRestFlag"]
        self.assertEqual(rest_node["recognition"]["type"], "Custom")
        self.assertNotIn("focus", rest_node)
        self.assertEqual(rest_node["pre_wait_freezes"], 200)

    def test_retry_confirm_ocr_roi_covers_full_title_without_truncation(self):
        node = self.hif["ProduceHIF__ProduceHIFRetryConfirm"]
        rec = node["recognition"]
        self.assertEqual(rec["type"], "And")
        param = rec["param"]
        self.assertEqual(param["box_index"], 1)
        self.assertEqual(param["all_of"][1], "ProduceHIF__ProduceDecide")
        ocr = param["all_of"][0]
        self.assertEqual(ocr["recognition"], "OCR")
        self.assertEqual(ocr["expected"], ["再挑戦確認"])
        self.assertEqual(ocr["roi"], [40, 535, 235, 95])
        self.assertEqual(node["post_delay"], 1000)

        # 实机 400008115 标题框约 [57, 579, 159, 33]（y=[579..612]），ROI 须完整包覆并留 >=18px 下余量
        rx, ry, rw, rh = ocr["roi"]
        tx, ty, tw, th = 57, 579, 159, 33
        self.assertLessEqual(rx, tx)
        self.assertLessEqual(ry, ty)
        self.assertGreaterEqual(rx + rw, tx + tw)
        self.assertGreaterEqual((ry + rh) - (ty + th), 18)

    def test_defeat_settlement_chains_prioritize_close_round_button_and_end_next_with_safe_inset(self):
        # 1) CloseRoundButton 同时覆盖 close_icon 与 round_close_button，按 Score 排序且向内安全缩边点击圆心
        close_node = self.hif["ProduceHIF__CloseRoundButton"]
        self.assertNotIn("next", close_node)
        close_param = close_node["recognition"]["param"]
        self.assertEqual(close_param["roi"], [0, 780, 720, 500])
        self.assertEqual(close_param["template"], ["close_icon.png", "produce/round_close_button.png"])
        self.assertAlmostEqual(close_param["threshold"], 0.8)
        self.assertEqual(close_param["order_by"], "Score")
        close_offset = close_node["action"]["param"]["target_offset"]
        self.assertEqual(close_offset, [20, 20, -40, -40])

        close_icon = _load_png("close_icon.png")[:, :, :3]
        round_close = _load_png("produce/round_close_button.png")[:, :, :3]
        close_pill = _load_png("close.png")[:, :, :3]

        # close_icon 命中圆形 × 与 受取完了「× 閉じる」均稳过 threshold=0.8
        res_rc = cv2.matchTemplate(round_close, close_icon, cv2.TM_CCOEFF_NORMED)
        _, score_rc, _, loc_rc = cv2.minMaxLoc(res_rc)
        self.assertGreaterEqual(score_rc, 0.90)

        pill_canvas = np.full((80, 260, 3), 248, dtype=np.uint8)
        pill_canvas[11:11 + close_pill.shape[0], 17:17 + close_pill.shape[1]] = close_pill
        score_pill = float(cv2.matchTemplate(pill_canvas, close_icon, cv2.TM_CCOEFF_NORMED).max())
        self.assertGreaterEqual(score_pill, close_param["threshold"])

        # 校验 CloseRoundButton 缩边后两个模板全部四角落在圆形白钮内部（远离圆外暗角）
        rc_gray = cv2.cvtColor(round_close, cv2.COLOR_BGR2GRAY)
        dx, dy, dw, dh = close_offset
        for rel_x, rel_y, w, h, max_r in (
            (loc_rc[0], loc_rc[1], close_icon.shape[1], close_icon.shape[0], 20.0),
            (0, 0, round_close.shape[1], round_close.shape[0], 30.0),
        ):
            nw, nh = w + dw, h + dh
            self.assertGreater(nw, 10)
            self.assertGreater(nh, 10)
            x1, y1 = rel_x + dx, rel_y + dy
            x2, y2 = x1 + nw - 1, y1 + nh - 1
            for cx, cy in ((x1, y1), (x2, y1), (x1, y2), (x2, y2)):
                dist = ((cx - 39.5) ** 2 + (cy - 38.0) ** 2) ** 0.5
                self.assertLessEqual(dist, max_r, (cx, cy, dist))
            if rel_x == 0 and rel_y == 0:
                for cx, cy in ((x1, y1), (x2, y1), (x1, y2), (x2, y2)):
                    self.assertGreaterEqual(int(rc_gray[cy, cx]), 245, (cx, cy))

        # 2) ProduceHIFButton 兜底同样具备安全内缩，覆盖全部 10 张模板且 round_close_button 四角全在纯白圆内
        btn_node = self.hif["ProduceHIF__ProduceHIFButton"]
        btn_offset = btn_node["action"]["param"]["target_offset"]
        self.assertEqual(btn_offset, [18, 15, -36, -32])
        bdx, bdy, bdw, bdh = btn_offset
        btn_rec_param = btn_node["recognition"]["param"]
        btn_match_param = btn_rec_param.get("custom_recognition_param", btn_rec_param)
        for tpl_rel in btn_match_param["template"]:
            img = _load_png(tpl_rel)
            th, tw = img.shape[:2]
            nw, nh = tw + bdw, th + bdh
            self.assertGreater(nw, 0, tpl_rel)
            self.assertGreater(nh, 0, tpl_rel)
            self.assertGreaterEqual(bdx, 0, tpl_rel)
            self.assertGreaterEqual(bdy, 0, tpl_rel)
            self.assertLessEqual(bdx + nw, tw, tpl_rel)
            self.assertLessEqual(bdy + nh, th, tpl_rel)
            if tpl_rel == "produce/round_close_button.png":
                for cx, cy in (
                    (bdx, bdy),
                    (bdx + nw - 1, bdy),
                    (bdx, bdy + nh - 1),
                    (bdx + nw - 1, bdy + nh - 1),
                ):
                    dist = ((cx - 39.5) ** 2 + (cy - 38.0) ** 2) ** 0.5
                    self.assertLessEqual(dist, 34.0, (cx, cy, dist))
                    self.assertGreaterEqual(int(rc_gray[cy, cx]), 245, (cx, cy))

        # 3) 败退结算三入口均在 ProduceHIFButton 前挂入 CloseRoundButton -> ProduceEndNext，不干扰高优先级节点
        self.assertNotIn("next", self.hif["ProduceHIF__ProduceHIFDefeatGenerate"])
        for defeat_node, extra_prior in (
            (
                "ProduceHIF__ProduceHIFFinalDefeat",
                ("ProduceHIF__ProduceHIFRetryPrompt", "ProduceHIF__ProduceHIFFinalDefeat"),
            ),
            ("ProduceHIF__ProduceHIFDefeatEnd", ()),
            ("ProduceHIF__ProduceHIFDefeatStop", ()),
        ):
            with self.subTest(node=defeat_node):
                nxt = self.hif[defeat_node]["next"]
                idx_close = nxt.index("[JumpBack]ProduceHIF__CloseRoundButton")
                idx_end_next = nxt.index("[JumpBack]ProduceHIF__ProduceEndNext")
                idx_btn = nxt.index("[JumpBack]ProduceHIF__ProduceHIFButton")
                self.assertLess(idx_close, idx_end_next)
                self.assertLess(idx_end_next, idx_btn)
                for prior in (
                    "[JumpBack]ProduceHIF__ProduceHIFDefeatFinalRatingFlag",
                    "[JumpBack]ProduceHIF__ProduceHIFDefeatPhotoMemoryFlag",
                    "[JumpBack]ProduceHIF__ProduceHIFDefeatGenerate",
                    "ProduceHIF__ProduceHIFDefeatFinishedFlag",
                    "ProduceHIF__ProduceHIFDefeatFinished",
                    "ProduceHIF__ProduceContinue",
                    "ProduceHIF__ProduceHIFFinalDefeatHome",
                    *extra_prior,
                ):
                    self.assertLess(nxt.index(prior), idx_close, (defeat_node, prior))

        # 4) ProduceEndNext 复验与冻结等待未缩短，胜场 ProduceEnd / ProduceGeneration 保持完整
        end_next = self.hif["ProduceHIF__ProduceEndNext"]
        self.assertGreaterEqual(end_next["pre_wait_freezes"]["time"], 400)
        self.assertEqual(end_next["action"]["param"]["custom_action"], "ProduceHIF__ProduceHIFClickRecoBoxAuto")
        for win_node in ("ProduceHIF__ProduceEnd", "ProduceHIF__ProduceGeneration"):
            win_next = self.hif[win_node]["next"]
            self.assertIn("[JumpBack]ProduceHIF__ProduceEndNext", win_next, win_node)
            self.assertIn("[JumpBack]ProduceHIF__CloseRoundButton", win_next, win_node)


class Day3AndDay6SplitLoggingTest(unittest.TestCase):
    def setUp(self):
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._clear_recognition_gate()

    def tearDown(self):
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._confirm_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFRestAuto._clear_recognition_gate()

    def _run_rest(
        self,
        *,
        day_text: str,
        schedule_cfg: dict,
        extra_entries=(),
        go_out_box=None,
    ):
        frame = np.full((1280, 720, 3), 80, dtype=np.uint8)
        clicks = []
        infos = []
        warns = []

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            if param.get("recognition") == "TemplateMatch" and param.get("template") == "produce/NIA/go_out.png":
                if go_out_box is not None:
                    return NS(hit=True, filtered_results=[NS(box=list(go_out_box), score=0.95)])
                return NS(hit=False, filtered_results=[])
            entries = [
                (day_text, [80, 86, 56, 36], 0.98),
                ("休む", [610, 820, 60, 40], 0.98),
                *extra_entries,
            ]
            return _ocr_match_entries(entries, param["roi"], param.get("expected"))

        controller = NS(
            post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
        )
        ctx = NS(
            tasker=NS(stopping=False, controller=controller),
            run_recognition=run_rec,
            get_node_data=lambda _n: {},
        )
        view = {
            "profession": "集中",
            "battle": {"required_hud_metrics": set()},
            "schedule": dict(schedule_cfg),
        }
        consult_calls = []
        fake_consult = NS(run=lambda _ctx, _argv: consult_calls.append(True) or True)

        with patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(COMMON, "_safe_profession_view", return_value=view), \
                patch.object(COMMON, "_hif_defer", return_value=True) as mock_defer, \
                patch.object(SCHEDULE, "ProduceHIF__ProduceHIFConsultAuto", return_value=fake_consult), \
                patch.object(SCHEDULE.logger, "info", side_effect=infos.append), \
                patch.object(SCHEDULE.logger, "warning", side_effect=warns.append):
            ok = SCHEDULE.ProduceHIF__ProduceHIFRestAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFRestFlag", task_detail=NS(task_id=8801))
            )
        return ok, clicks, infos, warns, consult_calls, mock_defer

    def test_day3_supply_go_out_rest_fallback_and_exhausted_logs_use_day3_prefix(self):
        # 1) 第3天 支给
        ok, clicks, infos, warns, _, _ = self._run_rest(
            day_text="4日",
            schedule_cfg={"day3_action": "supply", "day6_action": "rest"},
            extra_entries=[("差し入れ", [300, 1040, 120, 40], 0.98)],
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [(360, 1060)])
        self.assertTrue(any("HIF第3天行动: 选支给" in msg for msg in infos), infos)
        self.assertFalse(any("第3/6天" in msg or "第6天" in msg for msg in infos + warns))

        # 2) 第3天 外出
        ok, clicks, infos, warns, _, _ = self._run_rest(
            day_text="4日",
            schedule_cfg={"day3_action": "go_out", "day6_action": "rest"},
            go_out_box=[220, 950, 100, 100],
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [(270, 1000)])
        self.assertTrue(any("HIF第3天行动: 选外出" in msg for msg in infos), infos)
        self.assertFalse(any("第3/6天" in msg or "第6天" in msg for msg in infos + warns))

        # 3) 第3天 休息
        ok, clicks, infos, warns, _, _ = self._run_rest(
            day_text="4日",
            schedule_cfg={"day3_action": "rest", "day6_action": "rest"},
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [SCHEDULE.ProduceHIF__ProduceHIFRestAuto.REST_POS[4]])
        self.assertTrue(any("HIF第3天行动: 选休息" in msg for msg in infos), infos)
        self.assertFalse(any("第3/6天" in msg or "第6天" in msg for msg in infos + warns))

        # 4) 第3天 支给双槽均未见 -> 回退休息
        ok, clicks, infos, warns, _, _ = self._run_rest(
            day_text="4日",
            schedule_cfg={"day3_action": "supply", "day6_action": "rest"},
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [SCHEDULE.ProduceHIF__ProduceHIFRestAuto.REST_POS[4]])
        self.assertTrue(any("HIF第3天行动: 未找到支给按钮，回退选休息" in msg for msg in infos), infos)
        self.assertFalse(any("第3/6天" in msg or "第6天" in msg for msg in infos + warns))

        # 5) 第3天 休息あと0回
        ok, clicks, infos, warns, _, mock_defer = self._run_rest(
            day_text="4日",
            schedule_cfg={"day3_action": "rest", "day6_action": "rest"},
            extra_entries=[("あと0回", [580, 780, 100, 32], 0.98)],
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [])
        self.assertEqual(mock_defer.call_count, 1)
        self.assertTrue(any("HIF第3天行动:" in msg and "あと0回" in msg for msg in warns), warns)
        self.assertIn("第3天行动", mock_defer.call_args.args[2])
        self.assertNotIn("HIF", mock_defer.call_args.args[2])

    def test_day6_consult_rest_and_exhausted_logs_use_day6_prefix(self):
        # 1) 第6天 相谈
        ok, clicks, infos, warns, consult_calls, _ = self._run_rest(
            day_text="1日",
            schedule_cfg={"day3_action": "rest", "day6_action": "consult"},
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [])
        self.assertEqual(len(consult_calls), 1)
        self.assertTrue(any("HIF第6天行动: 选相谈" in msg for msg in infos), infos)
        self.assertFalse(any("第3/6天" in msg or "第3天" in msg for msg in infos + warns))

        # 2) 第6天 休息
        ok, clicks, infos, warns, consult_calls, _ = self._run_rest(
            day_text="1日",
            schedule_cfg={"day3_action": "rest", "day6_action": "rest"},
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [SCHEDULE.ProduceHIF__ProduceHIFRestAuto.REST_POS[1]])
        self.assertEqual(consult_calls, [])
        self.assertTrue(any("HIF第6天行动: 选休息" in msg for msg in infos), infos)
        self.assertFalse(any("第3/6天" in msg or "第3天" in msg for msg in infos + warns))

        # 3) 第6天 休息あと0回
        ok, clicks, infos, warns, _, mock_defer = self._run_rest(
            day_text="1日",
            schedule_cfg={"day3_action": "rest", "day6_action": "rest"},
            extra_entries=[("あと0回", [580, 780, 100, 32], 0.98)],
        )
        self.assertTrue(ok)
        self.assertEqual(clicks, [])
        self.assertEqual(mock_defer.call_count, 1)
        self.assertTrue(any("HIF第6天行动:" in msg and "あと0回" in msg for msg in warns), warns)
        self.assertIn("第6天行动", mock_defer.call_args.args[2])
        self.assertNotIn("HIF", mock_defer.call_args.args[2])

    def test_click_gate_unlock_warning_uses_split_day_tag(self):
        rest_cls = SCHEDULE.ProduceHIF__ProduceHIFRestAuto
        frame = np.full((1280, 720, 3), 80, dtype=np.uint8)
        frame[820:900, 580:690] = (240, 235, 230)
        for day_counter, expected_tag in ((4, "HIF第3天行动"), (1, "HIF第6天行动")):
            with self.subTest(day_counter=day_counter):
                warns = []
                clock = [2000.0]
                with patch.object(SCHEDULE.time, "time", side_effect=lambda: clock[0]), \
                        patch.object(SCHEDULE.logger, "warning", side_effect=warns.append):
                    rest_cls._arm_recognition_gate(day_counter, frame, 9901)
                    clock[0] = 2004.0
                    self.assertFalse(rest_cls._click_gate_active(day_counter, frame, 9901))
                self.assertEqual(len(warns), 1)
                self.assertTrue(warns[0].startswith(f"{expected_tag}:"), warns)


class ClickRecoBoxFocusAndClick1ClearTest(unittest.TestCase):
    @staticmethod
    def _make_ctx(
        *,
        frame: np.ndarray,
        clicks: list,
        cleared: list,
        rec_calls: list,
        reverify_hit: bool = True,
        fresh_box=None,
        click_ok: bool = True,
        clear_error: Exception | None = None,
        legacy_two_arg_reco: bool = False,
    ):
        def post_click(x, y):
            clicks.append((x, y))
            return NS(wait=lambda: NS(succeeded=click_ok))

        controller = NS(
            post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
            post_click=post_click,
        )

        if legacy_two_arg_reco:
            def run_rec(node, _img):
                rec_calls.append((node, None))
                return NS(hit=reverify_hit, box=fresh_box)
        else:
            def run_rec(node, _img, pipeline_override=None):
                rec_calls.append((node, pipeline_override))
                return NS(hit=reverify_hit, box=fresh_box)

        def clear_hit_count(name):
            if clear_error is not None:
                raise clear_error
            cleared.append(name)

        return NS(
            tasker=NS(stopping=False, controller=controller),
            run_recognition=run_rec,
            clear_hit_count=clear_hit_count,
        )

    def test_reverify_suppresses_focus_and_clears_click_1_after_successful_click(self):
        action = SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto()
        frame = np.full((1280, 720, 3), 40, dtype=np.uint8)
        frame[945:1015, 310:425] = (45, 140, 250)
        for node_name in (
            "ProduceHIF__ProduceGeneration",
            "ProduceHIF__ProduceHIFGenerateFlag",
            "ProduceHIF__ProduceHIFDefeatGenerate",
            "ProduceHIF__ProduceEndNext",
        ):
            with self.subTest(node=node_name):
                clicks, cleared, rec_calls = [], [], []
                ctx = self._make_ctx(
                    frame=frame,
                    clicks=clicks,
                    cleared=cleared,
                    rec_calls=rec_calls,
                    reverify_hit=True,
                    fresh_box=[320, 950, 100, 60],
                )
                with patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertTrue(action.run(ctx, NS(node_name=node_name, box=[310, 945, 100, 60])))
                self.assertEqual(rec_calls, [(node_name, {node_name: {"focus": None}})])
                self.assertEqual(clicks, [(370, 980)])
                self.assertEqual(cleared, ["ProduceHIF__Click_1"])

    def test_reverify_miss_or_click_failure_does_not_clear_click_1(self):
        action = SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto()
        frame = np.full((1280, 720, 3), 40, dtype=np.uint8)
        frame[945:1015, 310:425] = (45, 140, 250)

        # 1) 复验未命中 -> 跳过点击，不清零 Click_1
        clicks, cleared, rec_calls = [], [], []
        ctx_miss = self._make_ctx(
            frame=frame, clicks=clicks, cleared=cleared, rec_calls=rec_calls, reverify_hit=False
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx_miss, NS(node_name="ProduceHIF__ProduceGeneration", box=[310, 945, 100, 60])))
        self.assertEqual(rec_calls, [("ProduceHIF__ProduceGeneration", {"ProduceHIF__ProduceGeneration": {"focus": None}})])
        self.assertEqual(clicks, [])
        self.assertEqual(cleared, [])

        # 2) 点击失败 -> 不清零 Click_1
        clicks, cleared, rec_calls = [], [], []
        ctx_fail = self._make_ctx(
            frame=frame, clicks=clicks, cleared=cleared, rec_calls=rec_calls, reverify_hit=True, click_ok=False
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx_fail, NS(node_name="ProduceHIF__ProduceEndNext", box=[310, 945, 100, 60])))
        self.assertEqual(clicks, [(360, 975)])
        self.assertEqual(cleared, [])

    def test_non_reverify_node_legacy_two_arg_reco_and_clear_error_fail_safe(self):
        action = SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto()
        frame = np.full((1280, 720, 3), 40, dtype=np.uint8)
        frame[945:1015, 310:425] = (45, 140, 250)

        # 1) 非复验节点直接点击前序框并清零 Click_1
        clicks, cleared, rec_calls = [], [], []
        ctx_photo = self._make_ctx(frame=frame, clicks=clicks, cleared=cleared, rec_calls=rec_calls)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(
                action.run(ctx_photo, NS(node_name="ProduceHIF__ProduceHIFPhotoMemoryFlag", box=[240, 1110, 240, 80]))
            )
        self.assertEqual(rec_calls, [])
        self.assertEqual(clicks, [(360, 1150)])
        self.assertEqual(cleared, ["ProduceHIF__Click_1"])

        # 2) 兼容两参测试桩 run_recognition(node, image)
        clicks, cleared, rec_calls = [], [], []
        ctx_legacy = self._make_ctx(
            frame=frame,
            clicks=clicks,
            cleared=cleared,
            rec_calls=rec_calls,
            reverify_hit=True,
            fresh_box=[320, 950, 100, 60],
            legacy_two_arg_reco=True,
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(ctx_legacy, NS(node_name="ProduceHIF__ProduceGeneration", box=[310, 945, 100, 60])))
        self.assertEqual(rec_calls, [("ProduceHIF__ProduceGeneration", None)])
        self.assertEqual(clicks, [(370, 980)])
        self.assertEqual(cleared, ["ProduceHIF__Click_1"])

        # 3) clear_hit_count 抛异常时仅记 debug 不打玩家告警、不中断动作
        clicks, cleared, rec_calls, warns, debugs = [], [], [], [], []
        ctx_err = self._make_ctx(
            frame=frame,
            clicks=clicks,
            cleared=cleared,
            rec_calls=rec_calls,
            clear_error=RuntimeError("ipc error"),
        )
        with patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(SCHEDULE.logger, "warning", side_effect=warns.append), \
                patch.object(SCHEDULE.logger, "debug", side_effect=debugs.append):
            self.assertTrue(action.run(ctx_err, NS(node_name="ProduceHIF__ProduceEndNext", box=[310, 945, 100, 60])))
        self.assertEqual(clicks, [(360, 975)])
        self.assertEqual(warns, [])
        self.assertTrue(any("ProduceHIF__Click_1" in msg for msg in debugs), debugs)

        # 4) run_recognition 内部非 pipeline_override 引起的 TypeError 不被吞掉
        def broken_reco(_node, _img, pipeline_override=None):
            raise TypeError("internal bad operand")

        ctx_bug = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)))),
            run_recognition=broken_reco,
        )
        with self.assertRaisesRegex(TypeError, "internal bad operand"):
            action.run(ctx_bug, NS(node_name="ProduceHIF__ProduceGeneration", box=[310, 945, 100, 60]))

    def test_schedule_rect_zero_box_and_p0_p1_log_hygiene(self):
        class _FakeMaaRect:
            def __init__(self, x: int, y: int, w: int, h: int):
                self.x, self.y, self.w, self.h = x, y, w, h

            def __iter__(self):
                yield self.x
                yield self.y
                yield self.w
                yield self.h

            def __getitem__(self, idx: int):
                return (self.x, self.y, self.w, self.h)[idx]

        # 1) ClickRecoBoxAuto: detail.box=Rect(0,0,0,0) 绝不遮蔽 argv.box；双零框绝不误点 (0,0)
        frame = np.full((1280, 720, 3), 25, dtype=np.uint8)
        frame[945:1005, 310:410] = (30, 135, 248)
        action = SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto()
        clicks, cleared, rec_calls = [], [], []
        ctx_zero_detail = self._make_ctx(
            frame=frame,
            clicks=clicks,
            cleared=cleared,
            rec_calls=rec_calls,
            reverify_hit=True,
            fresh_box=_FakeMaaRect(0, 0, 0, 0),
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(
                action.run(
                    ctx_zero_detail,
                    NS(node_name="ProduceHIF__ProduceEndNext", box=_FakeMaaRect(310, 945, 100, 60)),
                )
            )
        self.assertEqual(clicks, [(360, 975)])

        clicks.clear()
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(
                action.run(
                    ctx_zero_detail,
                    NS(node_name="ProduceHIF__ProduceEndNext", box=_FakeMaaRect(0, 0, 0, 0)),
                )
            )
        self.assertEqual(clicks, [])

        # 2) RestAuto._find_day3_go_out_pos: 模板返回 Rect(0,0,0,0) 时不点 (0,0)，安全回退 OCR
        rest_act = SCHEDULE.ProduceHIF__ProduceHIFRestAuto()
        go_ctx = NS(
            run_recognition=lambda node, _img, pipeline_override=None: (
                NS(hit=True, filtered_results=[], box=_FakeMaaRect(0, 0, 0, 0))
                if node == "ProduceHIF__ProduceIdentityMatch"
                else NS(hit=True, filtered_results=[NS(text="おでかけ", box=_FakeMaaRect(200, 1040, 120, 40))])
            )
        )
        self.assertEqual(rest_act._find_day3_go_out_pos(go_ctx, frame), (260, 1000, "OCR"))

        # 3) OptionAuto: 干劲→元気 且 _detect_ocr_choice_rows 兼容 FakeMaaRect
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFOptionAuto.CATEGORY_LABELS["集中"], "集中/元気/全力")
        ocr_rows_ctx = NS(
            run_recognition=lambda *_a, **_k: NS(
                hit=True,
                all_results=[NS(text="選択肢テスト", score=0.95, box=_FakeMaaRect(80, 680, 220, 34))],
            )
        )
        # 仅 1 行返回空列表但绝不因 len(FakeMaaRect) 抛 TypeError
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._detect_ocr_choice_rows(ocr_rows_ctx, frame), [])

        # 4) ReChallengeAuto: _rechallenge_enabled 兼容 FakeMaaRect + 零框拒绝；_read_my_score 区分 0 分与多分
        white_btn = np.full((1280, 720, 3), 25, dtype=np.uint8)
        white_btn[1080:1122, 10:166] = (240, 240, 240)
        rechal = SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto()
        self.assertTrue(rechal._rechallenge_enabled(white_btn, _FakeMaaRect(10, 1080, 156, 42)))
        self.assertFalse(rechal._rechallenge_enabled(white_btn, _FakeMaaRect(0, 0, 0, 0)))

        warns_0 = []
        ctx_zero_score = NS(
            run_recognition=lambda *_a, **_k: NS(
                hit=True,
                filtered_results=[NS(text="ログ", box=_FakeMaaRect(620, 480, 70, 30))],
            )
        )
        with patch.object(SCHEDULE.logger, "warning", side_effect=warns_0.append):
            self.assertIsNone(rechal._read_my_score(ctx_zero_score, frame))
        self.assertTrue(any("未在玩家行识别到分数" in m for m in warns_0), warns_0)
        self.assertFalse(any("多个候选分数" in m for m in warns_0), warns_0)

        warns_2 = []
        ctx_two_scores = NS(
            run_recognition=lambda *_a, **_k: NS(
                hit=True,
                filtered_results=[
                    NS(text="ログ", box=_FakeMaaRect(620, 480, 70, 30)),
                    NS(text="500,000", box=_FakeMaaRect(300, 480, 100, 30)),
                    NS(text="600,000", box=_FakeMaaRect(450, 480, 100, 30)),
                ],
            )
        )
        with patch.object(SCHEDULE.logger, "warning", side_effect=warns_2.append):
            self.assertIsNone(rechal._read_my_score(ctx_two_scores, frame))
        self.assertTrue(any("识别到多个候选分数" in m for m in warns_2), warns_2)

        # 5) 道具名对齐前台「笔记数量提升 / 支援强化Pt提升」且截图/识别失败降 WARNING 不打 ERROR
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceUseNoteClickAuto.LABEL, "笔记数量提升")
        self.assertEqual(SCHEDULE.ProduceHIF__ProduceUsePtClickAuto.LABEL, "支援强化Pt提升")
        item_warns, item_errors, item_infos, item_clicks = [], [], [], []
        item_ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: (_ for _ in ()).throw(RuntimeError("cap err")),
                    post_click=lambda x, y: NS(wait=lambda: (item_clicks.append((x, y)), NS(succeeded=True))[1]),
                ),
            )
        )
        with patch.object(COMMON.time, "sleep", return_value=None), \
                patch.object(SCHEDULE.logger, "warning", side_effect=item_warns.append), \
                patch.object(SCHEDULE.logger, "error", side_effect=item_errors.append), \
                patch.object(SCHEDULE.logger, "info", side_effect=item_infos.append):
            self.assertTrue(SCHEDULE.ProduceHIF__ProduceUseNoteClickAuto().run(item_ctx, NS(node_name="UseNote")))
        self.assertEqual(item_errors, [])
        self.assertTrue(any("笔记数量提升" in m and "默认位置" in m for m in item_warns), item_warns)
        self.assertTrue(any("使用笔记数量提升" in m for m in item_infos), item_infos)
        self.assertEqual(item_clicks, [SCHEDULE.ProduceHIF__ProduceUseNoteClickAuto.FALLBACK])


if __name__ == "__main__":
    unittest.main()
