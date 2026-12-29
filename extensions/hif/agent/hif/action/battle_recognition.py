"""HIF 本战识别与操作 mixin。"""
import os
import re
import math
import time
import unicodedata

import numpy as np

# cv2 可选，缺失时相关视觉辅助降级。
try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from typing import Optional

from utils import logger
from maa.context import Context

from extensions.hif.recovery import state as _hif_recovery

from . import common


class BattleRecognitionMixin:
    """HIF 本战识别与操作：手牌检测、卡名识别、选卡出牌、回合数、移动/保留页与结算判定。"""

    CLICK_DELAY = 0.3
    TIME_OUT = 15.0
    # 连续命中 SKIP 按钮 N 次才判定特效结束、可稳定识别手牌。
    SKIP_STABLE_COUNT = 3
    # 结算「次へ」连续命中次数，防单帧动画误判退出。
    BATTLE_END_STABLE = 2
    # 最后一回合过场跳过上限（间隔约 2s，覆盖约 35s 过场；回到可操作 HUD 时清零）。
    BATTLE_TRANSITION_MAX_TAPS = 15
    # 「残りターン」环中心白色数字 ROI（避开彩色刻度与指针）。
    TURN_COUNT_ROI = [34, 68, 56, 44]
    TURN_COUNT_WIDE_ROI = [14, 64, 88, 64]  # 贴边回合数宽框兜底
    TURN_COUNT_EXPECTED = r"\d{1,2}"
    # 普通单回合变化上限（含技能/饮料 +1）；更大跳变视作 OCR 异常。
    TURN_COUNT_MAX_STEP = 1
    EXTRA_TURN_ROI = [98, 119, 62, 39]  # 宽边距 +N 徽标 OCR 框
    # 初始回合数判定本战 1/2（加回合仅发生在后续回合，结果本场缓存）。
    BATTLE_START_TURNS = {9: 1, 12: 2}
    # 本战 2 开场识别延迟时允许 11/10 回退；本战 1 不回退防误判。
    BATTLE_EARLY_TURNS = {11: 2, 10: 2}
    CARD_Y_MIN = 840
    CARD_Y_MAX = 1000
    # 整手可出牌需连续两帧数量、身份及横向位置一致才允许点击。
    CARD_HAND_STABLE_COUNT = 2
    CARD_HAND_X_TOLERANCE = 30
    CARD_HAND_POLL_INTERVAL = 0.2
    HIF_CARD_STATE_TIMEOUT = 3.0
    HIF_CARD_CLICK_ATTEMPTS = 2
    HIF_PREVIEW_X_TOLERANCE = 45
    # 抬起牌遮挡邻牌时其余卡位偏移 ≤3px；换手时邻位偏移约 40px。
    HIF_OCCLUDED_X_TOLERANCE = 15
    # 选中牌抬起约 28px；邻牌高出此值视为抬起。
    HIF_RAISED_Y = 15
    # 取消选中点最左上角（再点已选中卡会直接打出）。
    HIF_DESELECT_POS = (5, 5)
    PROFESSION_POINTER_TEMPLATES = {
        "全力": "hif/produce/hif_full_power_pointer.png",
        "強気": "hif/produce/hif_strong_pointer.png",
        "温存": "hif/produce/hif_conserve_pointer.png",
    }
    # 仅覆盖最左侧当前状态指针，不含右侧全力值与下回合提示图标。
    PROFESSION_POINTER_ROI = [0, 220, 95, 85]
    PROFESSION_POINTER_THRESHOLD = 0.8
    FULL_POWER_VALUE_ROI = [110, 238, 50, 46]  # 指针右侧灰色全力值框
    # 移动/保留页（720x1280）：两种版式均按多行可滚扫描——上方浅灰空详情板达 y≈476 时首行 y≈569，否则（详情板止于 y≈383）首行 y≈457。
    MOVE_PANEL_PROBE = (60, 440, 660, 476)
    MOVE_COLUMN_X = (139, 286, 433, 580)
    MOVE_ROW0_Y = 569
    MOVE_HIGH_ROW0_Y = 457
    MOVE_ROW_PITCH = 147
    MOVE_LIST_VIEW = (75, 500, 645, 1100)       # x0, y0, x1, y1；不含右侧滚动条
    MOVE_HIGH_LIST_VIEW = (75, 395, 645, 1100)  # y0=457 版式视口（详情板止于 y≈383，右侧滚动条在 x≈680..686）
    MOVE_ROW_CLICK_RANGE = (560, 1040)          # 卡中心在此范围内整张卡可见
    MOVE_HIGH_ROW_CLICK_RANGE = (440, 1055)     # y0=457 5 行可见中心 y≈457/604/751/898/1045
    MOVE_MAX_ROWS = 40
    MOVE_SWIPE_X = 360
    MOVE_SWIPE_SPAN = (1000, 860)           # 慢速上滑约一行，控制惯性在可测位移内
    MOVE_SWIPE_DURATION = 1000
    MOVE_SCROLL_SETTLE_TIMEOUT = 2.0
    MOVE_MAX_SCROLLS = 14
    # 选中格四角有橙色框（至少 3 角命中）；点末行空位时框与详情停在上一张。
    MOVE_FRAME_CORNER = 66
    MOVE_FRAME_PATCH = 9
    MOVE_FRAME_MIN_CORNERS = 3
    MOVE_GRID = [(139, 457), (286, 457), (433, 457), (580, 457),
                 (139, 604), (286, 604), (433, 604), (580, 604),
                 (139, 741), (286, 741), (433, 741), (580, 741)]
    # 详情标题位于分隔线上方，避开左侧卡图、右侧消耗和下方效果。
    HIF_MOVE_NAME_ROI = [190, 105, 410, 40]
    MOVE_TARGET_CARD = "脚光"
    MOVE_OCR_ALL = r"[^\n]+"
    MOVE_NAME_STABLE_COUNT = 2
    MOVE_NAME_TIMEOUT = 2.5
    MOVE_TITLE_INK_THRESHOLD = 130
    MOVE_TITLE_INK_MIN_PIXELS = 80
    MOVE_TITLE_INK_MAX_RATIO = 0.60
    MOVE_TITLE_SAME_IOU = 0.985
    MOVE_TITLE_PREV_MAX_IOU = 0.90
    HOLD_GREEN_TEA = "ほっと緑茶"
    HOLD_MULTI_SOURCE = "本領発揮+"          # 可保留两张：首点看详情、次点选中，可取消
    HOLD_CANCEL_POS = (220, 1160)
    MOVE_ENABLED_TIMEOUT = 3.0
    MOVE_ENABLED_STABLE_COUNT = 2
    MOVE_ENABLED_POLL = 0.2
    MOVE_SUBMIT_ATTEMPTS = 3
    MOVE_SUBMIT_CONFIRM_TIMEOUT = 2.0
    MOVE_SUBMIT_POLL = 0.25
    OCR_CACHE_MAX = 256
    # 手牌抬起判据（720x1280）：未选中 suggestions 光晕框 y≈870..874、底边 >=1133，必须排除。
    HIF_HAND_BASELINE_Y = 885
    HIF_RAISED_TOP_MAX = 868
    HIF_RAISED_BOTTOM_MAX = 1118
    HIF_EDGE_CARD_MIN_WIDTH = 20
    HIF_EDGE_CARD_MAX_WIDTH = 220
    HIF_EDGE_CARD_MIN_SCORE = 0.65
    HIF_EDGE_VETO_MAX_SECONDS = 3.0
    HIF_EDGE_VETO_MAX_FRAMES = 5
    HIF_FLIGHT_BLOCK_MAX_SECONDS = 2.5
    HIF_FLIGHT_STATIC_MAX_FRAMES = 5
    EXTRA_TURN_MIN_SCORE = 0.75
    EXTRA_TURN_TIGHT_MIN_SCORE = 0.90
    HIF_SCREENCAP_RETRY_SECONDS = 300.0
    HIF_DETAIL_VERIFY_PASS_NCC = 0.92
    HIF_DETAIL_VERIFY_REJECT_NCC = 0.90
    HIF_DETAIL_VERIFY_RESET_LIMIT = 2
    HIF_MISSING_CARD_TTL = 4
    HIF_PROBE_SKIP_LIMIT = 2
    HIF_USELESS_SUPPRESS_MIN_SCORE = 0.80
    HIF_USELESS_SUPPRESS_MARGIN = 0.15
    HIF_USELESS_SUPPRESS_MIN_IOU = 0.65
    HIF_USELESS_SUPPRESS_MAX_DX = 25
    HIF_CLIPPED_NAME_MIN_WIDTH = 36
    HIF_UNCLIPPED_CARD_MIN_WIDTH = 175
    HIF_PLUS_BADGE_MIN_PIXELS = 12
    HIF_PLUS_BADGE_FLASH_RATIO = 0.80

    @staticmethod
    def _battle_vision():
        from extensions.hif import battle_vision
        return battle_vision

    @staticmethod
    def _hud_vision():
        from extensions.hif import hud_vision
        return hud_vision

    @staticmethod
    def _card_fallback():
        from extensions.hif import card_fallback
        return card_fallback

    @classmethod
    def _is_raised_box(cls, box, *, image=None, baseline_y: Optional[int] = None) -> bool:
        """统一抬起判据：常规几何抬起或实图经 battle_vision.is_raised_hand_box 判定（含建议卡 >=8px 小抬起）。"""
        if not box or len(box) < 4:
            return False
        bottom = box[1] + box[3]
        if box[1] <= cls.HIF_RAISED_TOP_MAX and bottom <= cls.HIF_RAISED_BOTTOM_MAX:
            return True
        if image is None:
            return False
        bv = cls._battle_vision()
        if not bv._is_bgr_image(image):
            return False
        ref_y = cls.HIF_HAND_BASELINE_Y if baseline_y is None else int(baseline_y)
        if not bv.is_raised_hand_box(image, box, ref_y):
            return False
        if bottom <= cls.HIF_RAISED_BOTTOM_MAX:
            return True
        # 底边未离地（如未选中 suggestions 光晕框 y≈870, bottom>=1133）必须见橙标与详情板才算抬起。
        return bv.detect_select_badge_orange(image, box) and bv.panel_title_roi(image) is not None

    def _hif_hand_baseline_y(self, boxes=None) -> int:
        """推算本手未抬起牌的基线纵坐标（取 >=880 的中位数，无有效基线时回退 885）。"""
        ys = [int(b[1]) for b, _ in (boxes or ()) if b and len(b) >= 4]
        ys.extend(int(b[1]) for b in (self._hif_hand_boxes or ()) if b and len(b) >= 4)
        resting = sorted(y for y in ys if y >= 880)
        return resting[len(resting) // 2] if resting else self.HIF_HAND_BASELINE_Y

    @classmethod
    def _hif_flight_boxes(cls, results, image=None) -> list[list[int]]:
        """返回屏幕中部飞行动画牌框（300<=y<740），排斥已展开详情白板全宽区内的误框。"""
        bv = cls._battle_vision()
        panel_roi = bv.panel_title_roi(image) if image is not None else None
        flight: list[list[int]] = []
        for row in results or ():
            if getattr(row, "label", None) not in ("cards", "suggestions", "useless"):
                continue
            box = getattr(row, "box", None)
            if not box or len(box) < 4:
                continue
            try:
                score = float(getattr(row, "score", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            x, y, w, h = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
            if not (score >= 0.5 and 120 <= w <= 260 and 180 <= h <= 350 and 300 <= y < 740):
                continue
            cand = [x, y, w, h]
            if image is not None and bv.is_detail_panel_false_card(image, cand):
                continue
            if (
                panel_roi is not None
                and panel_roi[0] - 40 <= x
                and x + w <= panel_roi[0] + panel_roi[2] + 40
                and y >= panel_roi[1] - 20
                and y + h <= 850
            ):
                continue
            flight.append(cand)
        return flight

    @classmethod
    def _hif_cards_in_flight(cls, results, image=None) -> bool:
        """检出屏幕中部飞行中动画牌（300<=y<740），并排除详情白板误框避免死等。"""
        return bool(cls._hif_flight_boxes(results, image))

    def _hif_flight_blocks_hand(self, results, image=None) -> bool:
        """飞行动画牌有界拦截：静态舞台误框连出 >=5 帧或持续 >2.5s 自动放行防活锁。"""
        boxes = self._hif_flight_boxes(results, image)
        if not boxes:
            self._hif_flight_started_at = None
            self._hif_flight_static_sig = None
            self._hif_flight_static_count = 0
            return False
        sig = tuple(sorted((round(b[0] / 12), round(b[1] / 12), round(b[2] / 12), round(b[3] / 12)) for b in boxes))
        now = self._hif_clock_now()
        started_at = getattr(self, "_hif_flight_started_at", None)
        if started_at is None:
            started_at = now
            self._hif_flight_started_at = started_at
        if sig == getattr(self, "_hif_flight_static_sig", None):
            self._hif_flight_static_count = getattr(self, "_hif_flight_static_count", 0) + 1
        else:
            self._hif_flight_static_sig = sig
            self._hif_flight_static_count = 1
        if (
            self._hif_flight_static_count >= self.HIF_FLIGHT_STATIC_MAX_FRAMES
            or (now - started_at) > self.HIF_FLIGHT_BLOCK_MAX_SECONDS
        ):
            self._hif_log_changed("hand_flight_ignored", "HIF手牌: 中部疑似静态舞台误框持续超限，放行手牌识别")
            return False
        self._hif_log_changed("hand_flight", "HIF手牌: 检测到屏幕中部飞行动画牌，等待手牌落地")
        return True

    @classmethod
    def _hif_strip_unchanged(cls, first, second, roi) -> bool:
        """手牌 32px 标题条判稳：±2px 对齐 NCC>=0.99 抗微抖，仅在含暗字墨水时允许 same_title_panel 补判。"""
        bv = cls._battle_vision()
        if bv.title_glyph_unchanged(first, second, roi):
            return True
        aligned = bv.title_ncc_aligned(first, second, roi, shifts=(-2, -1, 0, 1, 2))
        if aligned is not None and aligned >= bv.TITLE_NCC_THRESHOLD:
            return True
        inner = bv.title_inner_roi(roi)
        crop_a = bv._crop_bgr(first, inner) if inner is not None else None
        crop_b = bv._crop_bgr(second, inner) if inner is not None else None
        if (
            crop_a is not None
            and crop_b is not None
            and (crop_a.min(axis=2) < 180).any()
            and (crop_b.min(axis=2) < 180).any()
        ):
            return bv.same_title_panel(first, second, roi=roi)
        return False

    def _hif_screencap(self, context: Context):
        """统一通过 common._hif_nonbattle_screencap 抓图，自动恢复通信弹窗并受 300s 墙钟上限保护。"""
        try:
            return common._hif_nonbattle_screencap(context, max_retry_seconds=self.HIF_SCREENCAP_RETRY_SECONDS)
        except TypeError:
            return common._hif_nonbattle_screencap(context)

    def _hif_clock_now(self) -> float:
        """统一使用恢复时钟，断网重试期间暂停超时计时。"""
        recovery = self.__dict__.get("_hif_recovery", _hif_recovery)
        return recovery.now()

    @staticmethod
    def _wait_running(context: Context, seconds: float, step: float = 0.1) -> bool:
        """优先调用 common.wait_running；未合并时分片睡眠并随时响应 stopping。"""
        if common._hif_stopping(context):
            return False
        if seconds <= 0:
            return True
        fn = getattr(common, "wait_running", None)
        if callable(fn):
            return bool(fn(context, seconds, step=step))
        remaining = float(seconds)
        while remaining > 1e-9:
            if common._hif_stopping(context):
                return False
            chunk = min(step, remaining)
            common.time.sleep(chunk)
            remaining -= chunk
        return not common._hif_stopping(context)

    @staticmethod
    def _click_running(context: Context, x: int, y: int, *, delay: float = 0.0, source_size=None) -> bool:
        """优先调用 common.click_running；未合并时检查 stopping 后点击并等待。"""
        if common._hif_stopping(context):
            return False
        fn = getattr(common, "click_running", None)
        if callable(fn):
            return bool(fn(context, x, y, delay=delay, source_size=source_size))
        job = context.tasker.controller.post_click(x, y)
        job.wait()
        if getattr(job, "succeeded", True) is False:
            return False
        return BattleRecognitionMixin._wait_running(context, delay) if delay > 0 else True

    def _hif_run_ocr_cached(self, context: Context, node_name: str, image, roi: list, expected: str, **extra):
        """按 ROI 像素 SHA-256 短期缓存 OCR；非 ndarray 测试对象直接透传不缓存。"""
        cache = self.__dict__.setdefault("_hif_ocr_cache", {})
        bv = self._battle_vision()
        digest = bv.crop_hash(image, roi)
        cache_key = None
        if digest is not None:
            cache_key = (node_name, tuple(roi), expected, tuple(sorted(extra.items())), digest)
            if cache_key in cache:
                return cache[cache_key]
        reco = context.run_recognition(
            node_name, image,
            pipeline_override={node_name: {"recognition": "OCR", "roi": roi, "expected": expected, **extra}},
        )
        if cache_key is not None:
            if len(cache) >= self.OCR_CACHE_MAX:
                cache.pop(next(iter(cache)))
            cache[cache_key] = reco
        return reco

    def _is_hand_flashing(self, image, kept: list, results=None) -> bool:
        """检测抽牌/强化白光或屏幕中部飞行动画牌，避免未落地手牌送入 OCR/详情补认；顺带缓存同帧。"""
        self._hif_last_hand_image = image
        if self._battle_vision().is_hand_flash_frame(image, kept):
            return True
        frame_results = self._hif_last_hand_results if results is None else results
        if frame_results and self._hif_flight_blocks_hand(frame_results, image):
            return True
        return False

    @staticmethod
    def _load_hif_battle_skip(context: Context, battle_number: Optional[int]) -> bool:
        """读取前台「SKIP本战1/2」开关；场次未识别时默认不跳过。"""
        if battle_number not in (1, 2):
            return False
        try:
            node = context.get_node_data(f"ProduceHIF__ProduceHIFBattle{battle_number}Skip")
            return bool(node and node.get("enabled", False))
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF战斗: 读取本战{battle_number} SKIP开关异常 {e!r}")
            return False

    def _detect_battle_number(self, context: Context, image, *, allow_ring: bool = True) -> Optional[int]:
        """以战斗开始时的 9/12 回合数与常规色环解算判定本战1/2，兼容续跑并防本战2剩9误判。"""
        self._battle_number_from_ring = False
        bv = self._battle_vision()
        ring_attr_map = {1: "vocal", 2: "dance", 3: "visual"}
        current_image = image
        for attempt in range(3):
            turn = self._read_turn_count(context, current_image)
            # 仅常规段且 remaining >= 2 时用无硬限色环校验 total in (9, 12)，破除本战2剩9误判并补齐续跑。
            if (
                allow_ring
                and turn is not None
                and turn >= 2
                and int(getattr(self, "_rollover_epoch", 0) or 0) == 0
                and not self._extra_turn_transition
            ):
                ring = bv.exam_turn_ring(current_image, turn, allow_color_attribute=True)
                if isinstance(ring, dict) and ring.get("remaining_types"):
                    final_attr = ring_attr_map.get(ring["remaining_types"][-1])
                    if final_attr:
                        self._ring_final_attribute = final_attr
                    ring_battle = self.BATTLE_START_TURNS.get(ring.get("limit"))
                    if ring_battle is not None:
                        self._battle_number_from_ring = True
                        logger.info(
                            f"HIF战斗: 回合色环解算 total={ring.get('limit')}(剩余={turn}) → 判定本战{ring_battle}"
                        )
                        return ring_battle
            battle_number = self.BATTLE_START_TURNS.get(turn)
            if battle_number is not None:
                logger.info(f"HIF战斗: 初始剩余回合数={turn} → 判定本战{battle_number}")
                return battle_number
            battle_number = self.BATTLE_EARLY_TURNS.get(turn)
            if battle_number is not None:
                logger.info(
                    f"HIF战斗: 首次可读剩余回合数={turn}（开场识别延迟）"
                    f"→ 回退判定本战{battle_number}"
                )
                return battle_number
            if attempt < 2:
                if not self._wait_running(context, 0.4):
                    return None
                fn = common._hif_nonbattle_screencap
                try:
                    current_image = fn(context, max_retry_seconds=300.0)
                except TypeError as exc:
                    if "max_retry_seconds" not in str(exc):
                        raise
                    current_image = fn(context)
        logger.warning(
            f"HIF战斗: 初始剩余回合数非9/12（含本战2开场回退11/10）或未读到"
            f"（最后值={self._last_turn_count}）"
        )
        return None

    def _in_range(self, box: list) -> bool:
        """校验卡牌Y轴坐标，超出范围视为识别异常，不点击。"""
        return self.CARD_Y_MIN <= box[1] <= self.CARD_Y_MAX

    def _reset_hif_recognition(self, *, preserve_verify_budget: bool = False) -> None:
        self._hif_hand_geometry = ()
        self._hif_hand_boxes = ()
        self._hif_missing_cards = []
        self._hif_detail_keys = {}
        self._hif_detail_upgraded = {}
        self._hif_detail_attempted = set()
        self._hif_probe_skip_counts = {}
        self._hif_probe_started_at = None
        self._hif_probe_expired = False
        self._hif_empty_started_at = None
        self._hif_empty_count = 0
        self._hif_empty_timeout_reported = False
        self._hif_skip_reason = None
        self._hif_recognition_turn = None
        self._hif_unusable_signature = None
        self._hif_unusable_count = 0
        self._hif_edge_veto_started_at = None
        self._hif_edge_veto_count = 0
        self._hif_edge_veto_turn = None
        self._hif_flight_started_at = None
        self._hif_flight_static_sig = None
        self._hif_flight_static_count = 0
        self._hif_selection_index = None
        self._hif_unselected_count = 0
        self._hif_diagnostic_saved = set()
        self._hif_selection_pair_saved = False
        self._hif_ocr_cache = {}
        self._hif_last_title_cache = {}
        self._hif_title_cache_turns = {}
        self._hif_last_hand_image = None
        self._hif_last_hand_results = None
        self._hif_last_frame_results = None
        self._hif_last_select_acted = False
        self._hif_select_prefetched = None
        self._hif_last_selected_snapshot = None
        if not preserve_verify_budget:
            self._hif_verify_reset_counts = {}
        self._reset_card_hand_stability()

    def _hif_valid_hand_result(self, r) -> bool:
        box = getattr(r, "box", None)
        return bool(
            box and len(box) >= 4
            and getattr(r, "score", 0) >= 0.5
            and self._in_range(box)
            and 0 <= box[0] < 720 and box[2] >= 90
            and 180 <= box[3] <= 330 and box[1] + box[3] <= 1170
        )

    @classmethod
    def _hif_suppressed_by_useless(cls, box: list, score: float, useless_results: list) -> bool:
        bv = cls._battle_vision()
        cx = box[0] + box[2] // 2
        for u in useless_results:
            u_score = getattr(u, "score", 0)
            if u_score < cls.HIF_USELESS_SUPPRESS_MIN_SCORE or u_score < score + cls.HIF_USELESS_SUPPRESS_MARGIN:
                continue
            u_box = bv.trim_overwide_hand_box(u.box, u_score)
            u_cx = u_box[0] + u_box[2] // 2
            if abs(cx - u_cx) <= cls.HIF_USELESS_SUPPRESS_MAX_DX and cls._iou(box, u_box) >= cls.HIF_USELESS_SUPPRESS_MIN_IOU:
                return True
        return False

    def _hif_hand_card_boxes_raw(self, results: list) -> list[list[int]]:
        """提取本帧有效手牌框（cards/suggestions/useless，去过宽裁剪），供亮牌右邻裁切使用。"""
        bv = self._battle_vision()
        return [
            bv.trim_overwide_hand_box(r.box, getattr(r, "score", 0))
            for r in results or ()
            if getattr(r, "label", None) in ("cards", "suggestions", "useless")
            and self._hif_valid_hand_result(r)
        ]

    def _hif_partition_useless(self, results: list, image=None) -> tuple[list, list[tuple[list[int], float]], set[int]]:
        """拆分有效 useless 框为真实不可用与像素救回亮牌；image=None 时不救回以兼容存量单测。"""
        bv = self._battle_vision()
        valid_useless = [
            r for r in results or ()
            if getattr(r, "label", None) == "useless"
            and self._hif_valid_hand_result(r)
        ]
        if image is None or not valid_useless:
            return valid_useless, [], set()
        all_card_boxes = self._hif_hand_card_boxes_raw(results)
        true_useless = []
        rescued_boxes: list[tuple[list[int], float]] = []
        rescued_ids: set[int] = set()
        for r in valid_useless:
            score = getattr(r, "score", 0)
            box = bv.trim_overwide_hand_box(r.box, score)
            if bv.is_bright_playable_hand_card(image, box, neighbor_boxes=all_card_boxes):
                rescued_boxes.append((box, score))
                rescued_ids.add(id(r))
            else:
                true_useless.append(r)
        return true_useless, rescued_boxes, rescued_ids

    def _hif_card_boxes(self, results: list, image=None) -> list:
        """建议是手牌属性；归一化裁剪过宽手牌框，高分 useless 压制同槽低分幽灵框，亮牌误判 useless 经像素复核救回。"""
        bv = self._battle_vision()
        true_useless, rescued_boxes, _ = self._hif_partition_useless(results, image=image)
        useless_results = [
            r for r in true_useless
            if getattr(r, "score", 0) >= self.HIF_USELESS_SUPPRESS_MIN_SCORE
        ]
        candidates = []
        for r in results or ():
            if getattr(r, "label", None) not in ("cards", "suggestions") or not self._hif_valid_hand_result(r):
                continue
            score = getattr(r, "score", 0)
            box = bv.trim_overwide_hand_box(r.box, score)
            if self._hif_suppressed_by_useless(box, score, useless_results):
                continue
            candidates.append((box, score))
        if rescued_boxes:
            logged_rescued = [
                (box, score) for box, score in rescued_boxes
                if not any(self._hif_duplicate_box(box, cbox) for cbox, _ in candidates)
                or any(
                    self._hif_duplicate_box(box, cbox)
                    and score >= self.HIF_USELESS_SUPPRESS_MIN_SCORE
                    and score >= cscore + self.HIF_USELESS_SUPPRESS_MARGIN
                    for cbox, cscore in candidates
                )
            ]
            candidates.extend(rescued_boxes)
            if logged_rescued:
                boxes_text = ", ".join(f"{box}:{score:.2f}" for box, score in logged_rescued)
                sig = (
                    getattr(self, "_last_turn_count", None),
                    tuple(sorted(round((box[0] + box[2] / 2) / 20) for box, _ in logged_rescued)),
                )
                self._hif_log_changed(
                    "hand_useless_rescue",
                    f"HIF手牌救回: YOLO误判useless的亮卡已恢复可用 [{boxes_text}]",
                    signature=sig,
                )
        kept = []
        for box, score in sorted(
            candidates,
            key=lambda item: (item[1] >= 0.75, item[0][2] * item[0][3], item[1]),
            reverse=True,
        ):
            if not any(self._hif_duplicate_box(box, other) for other, _ in kept):
                kept.append((box, score))
        return sorted(kept, key=lambda item: item[0][0] + item[0][2] // 2)

    @classmethod
    def _hif_duplicate_box(cls, box: list, other: list) -> bool:
        # 选中牌抬起后会遮住邻牌；只去掉至少半数落在另一框内的重复框/窄条。
        area, other_area = box[2] * box[3], other[2] * other[3]
        iou = cls._iou(box, other)
        intersection = iou * (area + other_area) / (1 + iou)
        return intersection >= min(area, other_area) * 0.50

    @classmethod
    def _hif_slot_in_place(cls, box: list, old_box: list) -> bool:
        """原地判据：常规中心偏移 <=15px，或左缘不动 (<=8px) 且宽度扩展致中心偏移 <=30px。"""
        cx = box[0] + box[2] // 2
        old_cx = old_box[0] + old_box[2] // 2
        dx = abs(cx - old_cx)
        return dx <= cls.HIF_OCCLUDED_X_TOLERANCE or (abs(box[0] - old_box[0]) <= 8 and dx <= 30)

    @staticmethod
    def _hif_geometry(boxes: list) -> tuple:
        return tuple(box[0] + box[2] // 2 for box, _ in boxes)

    def _hif_same_geometry(self, boxes: list) -> bool:
        current = self._hif_geometry(boxes)
        return len(current) == len(self._hif_hand_geometry) and all(
            abs(old - new) <= self.CARD_HAND_X_TOLERANCE
            for old, new in zip(self._hif_hand_geometry, current))

    def _hif_fill_occluded(self, kept: list, results: list, image=None) -> list:
        """抬起的选中牌遮住已识别邻牌、使其多数帧漏检时，按其原卡位补回本帧手牌。

        仅在其余卡位原地不动、相邻牌明显抬起、该卡位没有高置信度不可用框时补回；
        换手或卡牌变为不可用时不补。补回的牌点选时仍须 SELECT 与详情连续两帧确认。
        """
        self._hif_last_hand_results = results
        previous = self._hif_hand_boxes
        if len(previous) < 3 or len(kept) != len(previous) - 1:
            return kept
        mapping = {}
        for box, _ in kept:
            slots = [old for old, other in enumerate(previous)
                     if self._hif_slot_in_place(box, other) and old not in mapping.values()]
            if len(slots) != 1:
                return kept
            mapping[tuple(box)] = slots[0]
        missing = next(old for old in range(len(previous)) if old not in mapping.values())
        key = self._hif_detail_keys.get(missing)
        slot = list(previous[missing])
        raised = any(old in (missing - 1, missing + 1) and slot[1] - box[1] >= self.HIF_RAISED_Y
                     for box, old in mapping.items())
        bv = self._battle_vision()
        all_card_boxes = self._hif_hand_card_boxes_raw(results)
        if image is not None and kept:
            all_card_boxes.extend(list(box) for box, _ in kept)
        unusable = False
        for r in results or ():
            if getattr(r, "label", None) != "useless" or getattr(r, "score", 0) < 0.8:
                continue
            rbox = getattr(r, "box", None)
            if not rbox or len(rbox) < 4:
                continue
            trimmed = bv.trim_overwide_hand_box(rbox, getattr(r, "score", 0))
            if not self._hif_duplicate_box(trimmed, slot):
                continue
            if image is not None and bv.is_bright_playable_hand_card(image, trimmed, neighbor_boxes=all_card_boxes):
                continue
            unusable = True
            break
        if not key or not raised or unusable:
            return kept
        self._hif_log_changed("hand_occluded", f"HIF手牌: 「{key}」被抬起的邻牌遮挡漏检，按原卡位补回 box={slot}",
                              signature=(self._last_turn_count, key, missing))
        return sorted(kept + [(slot, 0.5)], key=lambda item: item[0][0] + item[0][2] // 2)

    def _hif_match_slots(self, boxes: list, current: tuple, ref_boxes: list, ref_geometry: list,
                         *, allowed_new=None, used_old=None) -> dict:
        mapping = {}
        taken_old = set(used_old or ())
        allowed = set(range(len(boxes))) if allowed_new is None else set(allowed_new)
        pairs = sorted((abs(x - cx), index, old)
                       for index, cx in enumerate(current) if index in allowed
                       for old, x in enumerate(ref_geometry) if old not in taken_old
                       and abs(x - cx) <= self.HIF_PREVIEW_X_TOLERANCE)
        for _, index, old in pairs:
            if index not in mapping and old not in taken_old:
                mapping[index] = old
                taken_old.add(old)
        # 末张牌可能只剩右侧窄条，中心会偏移超过 45px；仅接受一对一的半框重叠。
        overlap = {index: [old for old, previous in enumerate(ref_boxes)
                           if old not in taken_old and self._hif_duplicate_box(box, previous)]
                   for index, (box, _) in enumerate(boxes) if index in allowed and index not in mapping}
        for index, matches in overlap.items():
            if len(matches) == 1 and sum(matches[0] in others for others in overlap.values()) == 1:
                mapping[index] = matches[0]
                taken_old.add(matches[0])
        return mapping

    def _hif_bind_hand(self, boxes: list) -> None:
        current = self._hif_geometry(boxes)
        previous_boxes = list(self._hif_hand_boxes)
        previous_geometry = list(self._hif_hand_geometry)
        previous_keys = dict(self._hif_detail_keys)
        previous_upgraded = dict(self._hif_detail_upgraded)
        previous_attempted = set(self._hif_detail_attempted)
        previous_titles = dict(getattr(self, "_hif_last_title_cache", {}))
        previous_title_turns = dict(getattr(self, "_hif_title_cache_turns", {}))
        previous_probe_skips = dict(getattr(self, "_hif_probe_skip_counts", {}))
        previous_visible_count = len(previous_boxes)

        # 先匹配可见旧槽位以判断是否换手，避免换手后用过期漏框身份污染新卡。
        mapping = self._hif_match_slots(boxes, current, previous_boxes, previous_geometry)
        shifted_visible = sum(
            1 for new, old in mapping.items()
            if not self._hif_slot_in_place(boxes[new][0], previous_boxes[old])
        )
        visible_hand_changed = (
            previous_visible_count > 0
            and (
                len(mapping) == 0
                or shifted_visible >= 2
                or (
                    len(mapping) == 1
                    and shifted_visible == 1
                    and not self._is_raised_box(boxes[next(iter(mapping))][0])
                )
            )
        )

        previous_ttls = {i: self.HIF_MISSING_CARD_TTL for i in range(previous_visible_count)}
        if not visible_hand_changed and self._hif_missing_cards:
            missing_start = len(previous_boxes)
            for item in self._hif_missing_cards:
                if len(item) >= 6:
                    box, key, upgraded, attempted, title_cache, ttl = item[:6]
                else:
                    box, key, attempted = item[:3]
                    upgraded, title_cache, ttl = None, None, self.HIF_MISSING_CARD_TTL
                if ttl <= 0:
                    continue
                old = len(previous_boxes)
                previous_boxes.append(box)
                previous_geometry.append(box[0] + box[2] // 2)
                previous_ttls[old] = ttl
                if key:
                    previous_keys[old] = key
                if upgraded is not None:
                    previous_upgraded[old] = upgraded
                if attempted:
                    previous_attempted.add(old)
                if title_cache is not None:
                    previous_titles[old] = title_cache
            unmatched_new = [i for i in range(len(boxes)) if i not in mapping]
            if unmatched_new and len(previous_boxes) > missing_start:
                restored = self._hif_match_slots(
                    boxes, current, previous_boxes, previous_geometry,
                    allowed_new=unmatched_new, used_old=set(range(missing_start)),
                )
                if previous_visible_count == 0:
                    restored = {
                        new: old for new, old in restored.items()
                        if self._hif_slot_in_place(boxes[new][0], previous_boxes[old])
                    }
                mapping.update(restored)

        shifted_all = sum(
            1 for new, old in mapping.items()
            if not self._hif_slot_in_place(boxes[new][0], previous_boxes[old])
        )
        raised_shift_only = (
            shifted_all == 1
            and any(
                not self._hif_slot_in_place(boxes[new][0], previous_boxes[old])
                and (self._is_raised_box(boxes[new][0]) or self._is_raised_box(previous_boxes[old]))
                for new, old in mapping.items()
            )
        )
        in_place_ok = (
            not visible_hand_changed
            and len(mapping) > 0
            and (shifted_all == 0 or (shifted_all == 1 and (len(mapping) >= 3 or raised_shift_only)))
        )
        if in_place_ok:
            next_missing = []
            for old, box in enumerate(previous_boxes):
                if old in mapping.values():
                    continue
                if old not in previous_keys and old not in previous_attempted:
                    continue
                ttl = self.HIF_MISSING_CARD_TTL if old < previous_visible_count else previous_ttls[old] - 1
                if ttl > 0:
                    next_missing.append((
                        list(box),
                        previous_keys.get(old),
                        previous_upgraded.get(old),
                        old in previous_attempted,
                        previous_titles.get(old),
                        ttl,
                    ))
            self._hif_missing_cards = next_missing
        else:
            self._hif_missing_cards = []

        self._hif_detail_keys = {new: previous_keys[old] for new, old in mapping.items() if old in previous_keys}
        self._hif_detail_upgraded = {new: previous_upgraded[old] for new, old in mapping.items() if old in previous_upgraded}
        self._hif_detail_attempted = {new for new, old in mapping.items() if old in previous_attempted}
        self._hif_last_title_cache = {new: previous_titles[old] for new, old in mapping.items() if old in previous_titles}
        self._hif_title_cache_turns = {new: previous_title_turns[old] for new, old in mapping.items() if old in previous_title_turns}
        self._hif_probe_skip_counts = {new: previous_probe_skips[old] for new, old in mapping.items() if old in previous_probe_skips}
        self._hif_selection_index = next((new for new, old in mapping.items()
                                         if old == self._hif_selection_index), None)
        self._hif_hand_geometry = current
        self._hif_hand_boxes = tuple(list(box) for box, _ in boxes)
        if boxes:
            self._hif_edge_veto_started_at = None
            self._hif_edge_veto_count = 0
            self._hif_edge_veto_turn = None

    @staticmethod
    def _load_hif_debug(context: Context) -> bool:
        """读取内部节点 ProduceHIF__ProduceHIFDebug（由前台「设置 → 启用保存截图 (用于调试)」通过 pipeline_override 联动控制）。"""
        try:
            node = context.get_node_data("ProduceHIF__ProduceHIFDebug")
            return isinstance(node, dict) and node.get("enabled") is True
        except Exception as exc:
            logger.warning(f"HIF诊断截图节点读取失败，关闭诊断截图保存: {exc!r}")
            return False

    def _hif_log_detection(self, image, results: list, reason: str) -> None:
        bucket = (reason or "").split(":", 1)[0]
        saved = getattr(self, "_hif_diagnostic_saved", None)
        if not isinstance(saved, set):
            saved = set()
            self._hif_diagnostic_saved = saved
        if bucket in saved:
            return
        saved.add(bucket)
        detected = ", ".join(f"{r.label}{list(r.box)}:{r.score:.2f}" for r in results or ())
        shot = ""
        if self._hif_debug_enabled and image is not None:
            try:
                folder = os.path.join(common.BASE_DIR, "debug", "custom", "hif_cards")
                path = os.path.join(folder, f"{time.time_ns()}.png")
                if common.save_debug_png(path, image):
                    shot = f"，截图={path}"
            except Exception as exc:  # 诊断失败不能阻止战斗。
                logger.warning(f"HIF手牌诊断截图失败: {exc!r}")
        logger.info(f"HIF手牌诊断: {reason}，检测结果=[{detected}]{shot}")

    def _hif_relaxed_edge_playable_results(self, results: list, useless_strong: list) -> list:
        """放宽宽度边缘牌（20<=w<=220, score>=0.65），用于否决常规宽手牌为空时的全 useless 误跳。"""
        bv = self._battle_vision()
        relaxed = []
        for r in results or ():
            if getattr(r, "label", None) not in ("cards", "suggestions"):
                continue
            raw_box = getattr(r, "box", None)
            if not raw_box or len(raw_box) < 4:
                continue
            try:
                score = float(getattr(r, "score", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if score < self.HIF_EDGE_CARD_MIN_SCORE:
                continue
            box = bv.trim_overwide_hand_box(raw_box, score)
            if not (
                self._in_range(box)
                and 0 <= box[0] < 720
                and self.HIF_EDGE_CARD_MIN_WIDTH <= box[2] <= self.HIF_EDGE_CARD_MAX_WIDTH
                and 180 <= box[3] <= 330
                and box[1] + box[3] <= 1170
            ):
                continue
            if self._hif_suppressed_by_useless(box, score, useless_strong):
                continue
            if any(
                getattr(u, "score", 0) >= score + self.HIF_USELESS_SUPPRESS_MARGIN
                and self._hif_duplicate_box(box, bv.trim_overwide_hand_box(u.box, getattr(u, "score", 0)))
                for u in useless_strong
            ):
                continue
            relaxed.append((box, score))
        return relaxed

    def _hif_no_playable_hand(
        self, context: Context, image, results: list, *, current_turn: Optional[int] = None,
    ) -> bool:
        """仅确认无牌或整手游戏内不可用牌时允许空过；识别不明继续观察，严禁二次驱动回合状态机。"""
        self._hif_skip_reason = None
        if image is not None and self._is_drink_detail_open(context, image):
            self._hif_empty_started_at = None
            self._hif_empty_count = 0
            self._hif_unusable_signature = None
            self._hif_unusable_count = 0
            self._hif_edge_veto_started_at = None
            self._hif_edge_veto_count = 0
            self._hif_edge_veto_turn = None
            return False
        if self._hif_flight_blocks_hand(results, image):
            self._reset_card_hand_stability()
            self._hif_empty_started_at = None
            self._hif_empty_count = 0
            self._hif_unusable_signature = None
            self._hif_unusable_count = 0
            self._hif_edge_veto_started_at = None
            self._hif_edge_veto_count = 0
            self._hif_edge_veto_turn = None
            return False
        self._reset_card_hand_stability()
        now = self._hif_clock_now()
        if self._hif_empty_started_at is None:
            self._hif_empty_started_at = now
        # 任何有效手牌框（含游戏内不可用牌）都否决“无手牌”判断；同步过滤被高分 useless 压制的同槽幽灵框，
        # 并对称排除经像素救回的亮牌误判 useless，防止单牌/整手亮牌误判「游戏内不可用」空过。
        raw_hand = [
            r for r in results or ()
            if getattr(r, "label", None) in ("cards", "suggestions", "useless")
            and self._hif_valid_hand_result(r)
        ]
        true_useless, _, rescued_ids = self._hif_partition_useless(results, image=image)
        useless_strong = [
            r for r in true_useless
            if getattr(r, "score", 0) >= self.HIF_USELESS_SUPPRESS_MIN_SCORE
        ]
        bv = self._battle_vision()
        hand = [
            r for r in raw_hand
            if r.label == "useless"
            or not self._hif_suppressed_by_useless(bv.trim_overwide_hand_box(r.box, r.score), r.score, useless_strong)
        ]
        turn = current_turn if current_turn is not None else self._last_turn_count
        unusable = bool(hand) and all(r.label == "useless" and id(r) not in rescued_ids for r in hand)
        if unusable or not hand:
            relaxed_edge = self._hif_relaxed_edge_playable_results(results, useless_strong)
            if relaxed_edge:
                if (
                    getattr(self, "_hif_edge_veto_started_at", None) is None
                    or getattr(self, "_hif_edge_veto_turn", None) != turn
                ):
                    self._hif_edge_veto_started_at = now
                    self._hif_edge_veto_count = 0
                    self._hif_edge_veto_turn = turn
                if (
                    self._hif_edge_veto_count < self.HIF_EDGE_VETO_MAX_FRAMES
                    and (now - self._hif_edge_veto_started_at) <= self.HIF_EDGE_VETO_MAX_SECONDS
                ):
                    self._hif_edge_veto_count += 1
                    self._hif_unusable_signature = None
                    self._hif_unusable_count = 0
                    self._hif_empty_count = 0
                    self._hif_log_changed("edge_veto", "HIF手牌: 残缺边缘可用卡框否决无可用牌判定，等待手牌完整")
                    if self._hif_edge_veto_count == 1:
                        self._hif_log_detection(image, results, "残缺边缘可用卡框否决无可用牌判定，等待手牌完整")
                    return False
                self._hif_log_changed("edge_veto_expired", "HIF手牌: 残缺边缘框持续超限，放行后续无可用牌复核")
            else:
                self._hif_edge_veto_started_at = None
                self._hif_edge_veto_count = 0
                self._hif_edge_veto_turn = None
        self._hif_log_detection(
            image, results, "检测到游戏内不可用牌，等待复核" if unusable else "尚未确认手牌状态，等待复核")
        empty = context.run_recognition("ProduceHIF__ProduceRecognitionNoCards", image) if not hand else None
        self._hif_empty_count = self._hif_empty_count + 1 if empty and empty.hit else 0
        if self._hif_empty_count >= 2:
            self._hif_skip_reason = "确认无手牌"
            logger.debug("HIF手牌: 连续两次确认无手牌")
            return True
        playable = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image) if unusable else None
        if unusable and playable and playable.hit and turn is not None and not self._is_drink_detail_open(context, image):
            trimmed_hand = sorted(
                ((bv.trim_overwide_hand_box(r.box, r.score), r.label) for r in hand),
                key=lambda item: item[0][0],
            )
            signature = (turn, tuple((round((tb[0] + tb[2] / 2) / 20), label) for tb, label in trimmed_hand))
            self._hif_unusable_count = self._hif_unusable_count + 1 if signature == self._hif_unusable_signature else 1
            self._hif_unusable_signature = signature
            if self._hif_unusable_count >= 2:
                self._hif_skip_reason = "游戏内不可用"
                logger.debug("HIF手牌: 连续两帧确认整手牌游戏内不可用")
                return True
        else:
            self._hif_unusable_signature = None
            self._hif_unusable_count = 0
        if now - self._hif_empty_started_at >= self.TIME_OUT and not self._hif_empty_timeout_reported:
            self._hif_empty_timeout_reported = True
            self._hif_log_detection(image, results, "手牌识别超时不明: 未确认无手牌或游戏内不可用")
            logger.warning("HIF手牌识别不明: 未确认无手牌或游戏内不可用，继续观察；不点击SKIP")
        return False

    def _hif_log_selection_pair(self, before, after, index: int) -> None:
        if not self._hif_debug_enabled or self._hif_selection_pair_saved:
            return
        self._hif_selection_pair_saved = True
        try:
            folder = os.path.join(common.BASE_DIR, "debug", "custom", "hif_cards")
            prefix = f"{time.time_ns()}-select-{index + 1}"
            saved = [
                phase for phase, image in (("before", before), ("after", after))
                if image is not None and common.save_debug_png(os.path.join(folder, f"{prefix}-{phase}.png"), image)
            ]
            if saved:
                logger.info(f"HIF选中点击对照截图: 第{index + 1}张 {os.path.join(folder, prefix)}-{{{','.join(saved)}}}.png")
        except Exception as exc:
            logger.warning(f"HIF选中点击对照截图保存失败: {exc!r}")

    @classmethod
    def _hif_panel_top_cv2(cls, image) -> Optional[int]:
        if (
            cv2 is None
            or not callable(getattr(cv2, "connectedComponentsWithStats", None))
            or getattr(np, "uint8", None) is None
            or image is None
            or getattr(image, "shape", None) is None
            or image.shape[:2] != (1280, 720)
        ):
            return None
        region = image[240:850, 80:640]
        white = ((region.min(axis=2) > 218)
                 & (region.max(axis=2) - region.min(axis=2) < 30)).astype(np.uint8)
        _, _, stats, _ = cv2.connectedComponentsWithStats(white, 8)
        panels = [(int(area), int(y) + 240) for x, y, w, h, area in stats[1:]
                  if 480 <= w <= 560 and h >= 160 and area >= 50000
                  and 0 <= x <= 35 and 810 <= y + h + 240 <= 845]
        return max(panels)[1] if panels else None

    @classmethod
    def _hif_panel_top(cls, image) -> Optional[int]:
        """详情框向上扩展；优先纯 numpy panel_title_roi 定位顶边，未命中时回退连通域。"""
        title_roi = cls._battle_vision().panel_title_roi(image)
        if title_roi is not None:
            return int(title_roi[1]) - 8
        return cls._hif_panel_top_cv2(image)

    _HIF_PANEL_TOP_ORIG = _hif_panel_top.__func__

    def _is_panel_top_unpatched(self) -> bool:
        return (
            getattr(getattr(type(self), "_hif_panel_top", None), "__func__", None)
            is BattleRecognitionMixin._HIF_PANEL_TOP_ORIG
            and "_hif_panel_top" not in self.__dict__
        )

    @classmethod
    def _hif_has_select(cls, context: Context, image, box: list, *, allow_visual_shortcut: bool = True) -> bool:
        bv = cls._battle_vision()
        if (
            allow_visual_shortcut
            and bv._is_bgr_image(image)
            and bv.detect_select_badge_orange(image, box)
            and bv.panel_title_roi(image) is not None
        ):
            return True
        cx = box[0] + box[2] // 2
        # 两个局部裁剪覆盖九张实测样本，避免整条手牌 OCR 与邻卡名字连读。
        for left, top, width, height in ((cx - 70, 1106, 140, 40), (cx - 60, 1110, 120, 35)):
            reco = context.run_recognition("ProduceHIF__ProduceIdentitySelected", image, pipeline_override={
                "ProduceHIF__ProduceIdentitySelected": {"recognition": "OCR", "expected": "SELECT",
                                            "roi": [max(0, left), top, width, height]}})
            if reco and reco.hit:
                return True
        return False

    _HIF_HAS_SELECT_ORIG = _hif_has_select.__func__

    def _can_use_select_shortcut(self, image) -> bool:
        """未对实例或类打桩 _hif_has_select 且为 720x1280 真实帧时启用零 OCR 选牌快路径。"""
        return (
            getattr(getattr(type(self), "_hif_has_select", None), "__func__", None)
            is BattleRecognitionMixin._HIF_HAS_SELECT_ORIG
            and "_hif_has_select" not in self.__dict__
            and self._battle_vision()._is_reference_frame(image)
        )

    def _hif_verify_select_ocr(self, context: Context, image, box: list) -> bool:
        """绕过橙标快路径直接用 SELECT OCR 核验；兼容外部无关键字参数的测试桩。"""
        if self._can_use_select_shortcut(image):
            return self._hif_has_select(context, image, box, allow_visual_shortcut=False)
        return self._hif_has_select(context, image, box)

    def _hif_selected_index(self, context: Context, image, boxes: list, *, pending: bool = True) -> int:
        bv = self._battle_vision()
        baseline_y = self._hif_hand_baseline_y(boxes)
        panel = self._hif_panel_top(image)
        raised_indices = [
            i for i, (box, _) in enumerate(boxes)
            if self._is_raised_box(box, image=image, baseline_y=baseline_y)
        ]
        raised = bool(raised_indices)
        if self._can_use_select_shortcut(image):
            orange_selected = [i for i, (b, _) in enumerate(boxes) if bv.detect_select_badge_orange(image, b)]
            if panel is not None and len(orange_selected) == 1:
                selected = orange_selected
            elif panel is not None and len(orange_selected) > 1:
                disambiguated = [i for i in orange_selected if i in raised_indices]
                if len(disambiguated) == 1:
                    selected = disambiguated
                else:
                    selected = [index for index, (box, _) in enumerate(boxes)
                                if self._hif_verify_select_ocr(context, image, box)]
            elif panel is None and not orange_selected and not raised:
                selected = []
            else:
                selected = [index for index, (box, _) in enumerate(boxes)
                            if self._hif_verify_select_ocr(context, image, box)]
        else:
            selected = [index for index, (box, _) in enumerate(boxes)
                        if self._hif_has_select(context, image, box)]
        if len(selected) == 1:
            # A temporarily missing neighbor must not shift the selected card's identity/index.
            if self._hif_hand_geometry:
                box = boxes[selected[0]][0]
                center = box[0] + box[2] // 2
                positions = [i for i, old in enumerate(self._hif_hand_geometry)
                             if abs(old - center) <= self.HIF_PREVIEW_X_TOLERANCE]
                if not positions and self._hif_hand_boxes:
                    candidates = [
                        i for i, old_box in enumerate(self._hif_hand_boxes)
                        if self._hif_duplicate_box(box, old_box)
                    ]
                    if len(candidates) == 1:
                        target_old = self._hif_hand_boxes[candidates[0]]
                        other_claims = sum(
                            1 for idx, (other_box, _) in enumerate(boxes)
                            if idx != selected[0] and self._hif_duplicate_box(other_box, target_old)
                        )
                        if other_claims == 0:
                            positions = candidates
                if len(positions) != 1:
                    return -2
                selected = positions
            self._hif_unselected_count = 0
            self._hif_selection_index = selected[0]
            return selected[0]
        if selected or panel is not None or raised:
            self._hif_unselected_count = 0
            return -2
        # 延迟选中失败后可能留下旧提示。两帧完整原手牌、无详情/SELECT/抬起牌才清理。
        if (cv2 is not None or bv._is_bgr_image(image)) and self._hif_same_geometry(boxes):
            self._hif_unselected_count += 1
            if pending and self._hif_unselected_count >= 2 and self._hif_selection_index is not None:
                logger.debug("HIF点击前复核: 连续两帧未选中，清理上次选中记录")
                self._hif_selection_index = None
        else:
            self._hif_unselected_count = 0
        return -2 if pending and self._hif_selection_index is not None else -1

    def _hif_frame_boxes(self, context: Context, image) -> list:
        reco = context.run_recognition("ProduceHIF__ProduceRecognitionCards", image)
        results = list(reco.all_results or []) if reco else []
        self._hif_last_frame_results = results
        try:
            return self._hif_card_boxes(results, image=image)
        except TypeError as exc:
            if "unexpected keyword argument" not in str(exc) or "image" not in str(exc):
                raise
            return self._hif_card_boxes(results)

    def _hif_preview_box(self, boxes: list, index: int, *, context=None, image=None):
        """选中期间允许邻牌暂时漏框，但不接受新卡位或跨卡位关联。"""
        if index >= len(self._hif_hand_geometry):
            return None
        matches = {}
        extra = False
        for box, _ in boxes:
            cx = box[0] + box[2] // 2
            nearby = [i for i, x in enumerate(self._hif_hand_geometry)
                      if abs(x - cx) <= self.HIF_PREVIEW_X_TOLERANCE]
            if not nearby:
                nearby = [i for i, previous in enumerate(self._hif_hand_boxes)
                          if self._hif_duplicate_box(box, previous)]
            # 抬起的选中牌会遮住带建议光效的邻牌，使其在两侧卡位之间时有时无；
            # 这种中间漏框不改变已绑定卡位，仅在其余卡位全部可见时忽略；换手时卡位整体移动，仍会被拒绝。
            if not nearby and min(self._hif_hand_geometry) < cx < max(self._hif_hand_geometry):
                extra = True
                continue
            if len(nearby) != 1 or nearby[0] in matches:
                return None
            matches[nearby[0]] = box
        geometry = self._hif_hand_geometry
        steady = all(
            self._hif_slot_in_place(box, self._hif_hand_boxes[i])
            if i < len(self._hif_hand_boxes)
            else abs(box[0] + box[2] // 2 - geometry[i]) <= self.HIF_OCCLUDED_X_TOLERANCE
            for i, box in matches.items()
        )
        if extra and (len(matches) != len(geometry) or not steady):
            return None
        target = matches.get(index)
        # 目标牌本身被抬起的邻牌遮挡漏框：其余卡位原地可见且相邻牌明显抬起时，按记录的卡位点选；
        # 选中后由 SELECT 与详情连续两帧确认，不会盲目出牌。
        if (target is None and not extra and steady and len(geometry) >= 3 and len(matches) == len(geometry) - 1
                and index < len(self._hif_hand_boxes)):
            previous = self._hif_hand_boxes[index]
            if any(
                i in matches
                and (previous[1] - matches[i][1] >= self.HIF_RAISED_Y
                     or self._is_raised_box(matches[i], image=image, baseline_y=previous[1]))
                for i in (index - 1, index + 1)
            ):
                return list(previous)
        # 选中后模型可能只检测到详情面板；必须用当前帧 SELECT 和面板确认原卡位。
        if (target is None and context is not None and self._hif_selection_index == index
                and index < len(self._hif_hand_boxes) and self._hif_panel_top(image) is not None):
            previous = self._hif_hand_boxes[index]
            if self._hif_has_select(context, image, previous):
                return previous
        return target

    @staticmethod
    def _hif_click_card(context: Context, box: list, index: int, phase: str, attempt: int) -> bool:
        if common._hif_stopping(context):
            return False
        point = (box[0] + box[2] // 2, box[1] + box[3] // 2)
        job_id = None
        try:
            job = context.tasker.controller.post_click(*point)
            job_id = job.job_id
            job.wait()
            if not job.succeeded:
                logger.warning(f"HIF{phase}点击执行未成功: 第{index + 1}张 @ {point} job_id={job_id}，重新识别")
                return False
            if attempt:
                logger.info(f"HIF{phase}点击: 第{index + 1}张 @ {point}（第{attempt + 1}次），等待画面确认")
            else:
                logger.debug(f"HIF{phase}点击: 第{index + 1}张 @ {point}")
            return True
        except Exception as exc:
            logger.warning(f"HIF{phase}点击执行异常: 第{index + 1}张 @ {point} job_id={job_id} error={exc!r}，重新识别")
            return False

    def _hif_select_card(self, context: Context, image, index: int):
        self._hif_last_select_acted = False
        self._hif_last_selected_snapshot = None
        prefetched = getattr(self, "_hif_select_prefetched", None)
        self._hif_select_prefetched = None
        if context.tasker.stopping:
            return None
        if prefetched is not None and image is not None and prefetched[0] is image:
            boxes, last_results = prefetched[1], prefetched[2]
            self._hif_last_frame_results = last_results
        else:
            image = self._hif_screencap(context)
            self._hif_last_frame_results = None
            boxes = self._hif_frame_boxes(context, image)
            last_results = self._hif_last_frame_results
        if self._hif_preview_box(boxes, index) is None:
            self._hif_log_changed("select_skip", f"HIF选中: 第{index + 1}张卡位与当前帧不一致，本次不点击; "
                                  f"卡位={self._hif_hand_geometry}，当前={self._hif_geometry(boxes)}", signature=("mismatch", index))
            return None
        skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
        if not (skip and skip.hit):
            self._hif_log_changed("select_skip", f"HIF选中: 第{index + 1}张选中前未见SKIP，本次不点击")
            return None
        selected = self._hif_selected_index(context, image, boxes)
        if selected == -2:
            logger.warning("HIF选中: 已选中卡的位置未确认，本次不点击")
            return None
        for attempt in range(self.HIF_CARD_CLICK_ATTEMPTS):
            clicked = False
            before_image = image.copy() if self._hif_debug_enabled and hasattr(image, "copy") else image
            if selected != index:
                box = self._hif_preview_box(boxes, index)
                if box is None:
                    return None
                self._hif_last_select_acted = True
                if not self._hif_click_card(context, box, index, "选中", attempt):
                    return None
                clicked = True
                self._hif_selection_index = index
                self._hif_unselected_count = 0
                if not self._wait_running(context, 0.4):
                    return None
            else:
                self._hif_last_select_acted = True
                logger.debug(f"HIF选中: 第{index + 1}张已处于选中状态，不再点击")
            deadline = self._hif_clock_now() + self.HIF_CARD_STATE_TIMEOUT
            stable = missed = 0
            while self._hif_clock_now() < deadline and not context.tasker.stopping:
                image = self._hif_screencap(context)
                self._hif_last_frame_results = None
                boxes = self._hif_frame_boxes(context, image)
                last_results = self._hif_last_frame_results
                target = self._hif_preview_box(boxes, index, context=context, image=image)
                if target is None:
                    stable = missed = 0
                    if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                        return None
                    continue
                bv = self._battle_vision()
                if self._is_panel_top_unpatched():
                    has_title_panel = bv.panel_title_roi(image) is not None
                    panel_open = has_title_panel or self._hif_panel_top_cv2(image) is not None
                else:
                    has_title_panel = None
                    panel_open = self._hif_panel_top(image) is not None
                if self._can_use_select_shortcut(image):
                    target_orange = bv.detect_select_badge_orange(image, target)
                    if not panel_open and not target_orange:
                        target_selected = False
                    elif panel_open and target_orange:
                        orange_hits = sum(1 for b, _ in boxes if bv.detect_select_badge_orange(image, b))
                        baseline_y = self._hif_hand_baseline_y(boxes)
                        raised_hits = sum(
                            1 for b, _ in boxes if self._is_raised_box(b, image=image, baseline_y=baseline_y)
                        )
                        if orange_hits <= 1 or (
                            raised_hits == 1 and self._is_raised_box(target, image=image, baseline_y=baseline_y)
                        ):
                            target_selected = True
                        else:
                            target_selected = self._hif_verify_select_ocr(context, image, target)
                    else:
                        target_selected = self._hif_verify_select_ocr(context, image, target)
                else:
                    target_selected = self._hif_has_select(context, image, target)
                panel_ok = panel_open if (cv2 is not None or bv._is_bgr_image(image)) else True
                stable = stable + 1 if target_selected and panel_ok else 0
                if stable >= 2:
                    self._hif_selection_index = index
                    self._hif_last_selected_snapshot = (image, boxes, has_title_panel)
                    if attempt:
                        logger.info(f"HIF选中: 第{index + 1}张第{attempt + 1}次点击后已确认选中")
                    else:
                        logger.debug(f"HIF选中: 第{index + 1}张已确认选中")
                    return image
                # 保留满3秒展开时间；末尾两帧明确仍未选中才允许重试。
                if target_selected:
                    missed = 0
                else:
                    observed = self._hif_selected_index(context, image, boxes, pending=False)
                    playable = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                    missed = missed + 1 if observed != -2 and playable and playable.hit else 0
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return None
            if missed < 2 or context.tasker.stopping:
                break
            self._hif_selection_index = None
            if not clicked:
                logger.info(f"HIF选中: 第{index + 1}张原选中状态已消失（本次未点击），重新识别")
                return None
            selected = -1
            if attempt == 0:
                logger.warning(f"HIF选中: 第{index + 1}张点击已执行但画面仍未选中，重试一次")
                self._hif_log_selection_pair(before_image, image, index)
        if not context.tasker.stopping:
            self._hif_log_detection(image, last_results or [], f"选卡未确认: 第{index + 1}张")
        logger.warning(f"HIF选中: 第{index + 1}张选中未确认，重新识别；状态不明确时不连续点击")
        return None

    def _hif_read_detail(self, context: Context, index: int) -> tuple:
        deadline = self._hif_clock_now() + self.HIF_CARD_STATE_TIMEOUT
        previous = ""
        count = 0
        while self._hif_clock_now() < deadline and not context.tasker.stopping:
            image = self._hif_screencap(context)
            boxes = self._hif_frame_boxes(context, image)
            top = self._hif_panel_top(image)
            target = self._hif_preview_box(boxes, index, context=context, image=image)
            if target is None:
                count = 0
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return None, ""
                continue
            text = ""
            if top is not None and self._hif_has_select(context, image, target):
                title_roi = self._battle_vision().panel_title_roi(image)
                detail_roi = [title_roi[0] + 30, title_roi[1], 410, 40] if title_roi is not None else [150, top + 8, 410, 40]
                reco = context.run_recognition("ProduceHIF__ProduceIdentityDetail", image, pipeline_override={
                    "ProduceHIF__ProduceIdentityDetail": {"recognition": "OCR", "expected": r"[^\n]+",
                                              "roi": detail_roi}})
                if reco and reco.hit:
                    text = "".join(r.text or "" for r in sorted(reco.filtered_results, key=lambda r: r.box[0]))
            # 判稳保留末尾 +，避免帧 1 读 "脚光+"、帧 2 漏 "+" 污染 upgraded。
            stable_text = "".join(unicodedata.normalize("NFKC", text or "").split())
            count = count + 1 if stable_text and stable_text == previous else 1 if stable_text else 0
            previous = stable_text
            if count >= 2:
                key = self._hif_name_key(text) or self._match_detail_name_tolerant(text)
                return key, text
            if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                return None, ""
        return None, ""

    def _hif_probe_unknowns(self, context: Context, image, identified: list, *, detection_results: list) -> bool:
        if self._hif_probe_expired:
            return False
        pending = [index for index, card in enumerate(identified)
                   if not card["key"] and index not in self._hif_detail_attempted]
        if not pending:
            return False
        now = self._hif_clock_now()
        if self._hif_probe_started_at is None:
            self._hif_probe_started_at = now
        if now - self._hif_probe_started_at >= self.TIME_OUT:
            self._hif_probe_expired = True
            self._hif_log_detection(image, detection_results, "详情补认超时: 已达15秒进入出牌决策")
            logger.warning("HIF整手详情补认已达15秒，保留已有识别结果进入出牌决策")
            return False
        if cv2 is None and not self._battle_vision()._is_bgr_image(image):
            self._hif_detail_attempted.update(pending)
            logger.warning("HIF卡牌详情补认需要OpenCV，本次按兜底优先级处理")
            return False
        # 当前帧沿用主循环的检测结果；选中与详情复核仍重新截图、检测。
        self._hif_log_detection(image, detection_results, "暂未识别或存在歧义的卡进入详情补认")
        for index in pending:
            if context.tasker.stopping:
                break
            if self._hif_clock_now() - self._hif_probe_started_at >= self.TIME_OUT:
                self._hif_probe_expired = True
                self._hif_log_detection(image, detection_results, "详情补认超时: 补认循环达15秒结束")
                logger.warning("HIF整手详情补认已达15秒，结束补认后重新截图决策")
                break
            self._hif_last_select_acted = True
            selected = self._hif_select_card(context, image, index)
            if selected is None and not self._hif_last_select_acted:
                if context.tasker.stopping:
                    break
                skips = self._hif_probe_skip_counts.get(index, 0) + 1
                self._hif_probe_skip_counts[index] = skips
                if skips >= self.HIF_PROBE_SKIP_LIMIT:
                    self._hif_detail_attempted.add(index)
                logger.debug(
                    f"HIF手牌详情补认: 第{index + 1}张选卡零点击早退({skips}/{self.HIF_PROBE_SKIP_LIMIT})"
                )
                continue
            self._hif_detail_attempted.add(index)
            key, text = self._hif_read_detail(context, index) if selected is not None else (None, "")
            logger.info(f"HIF手牌详情补认: 第{index + 1}张 原文=[{text}] -> {key or '暂未识别'}")
            if key:
                self._hif_detail_keys[index] = key
                self._hif_detail_upgraded[index] = self._hif_title_upgraded(text, complete=True)
            # 选中牌抬起会遮住邻牌、使其被判为不可用；先取消选中，再按原手牌复核卡位。
            if not self._hif_clear_selection(context):
                break
            image = self._hif_screencap(context)
            fresh = self._hif_frame_boxes(context, image)
            if not self._hif_same_geometry(fresh):
                self._hif_bind_hand(fresh)
                break
        return True

    def _hif_selection_visible(self, context: Context, image, boxes: list) -> bool:
        bv = self._battle_vision()
        baseline_y = self._hif_hand_baseline_y(boxes)
        if any(self._is_raised_box(box, image=image, baseline_y=baseline_y) for box, _ in boxes):
            return True
        if self._hif_panel_top(image) is not None:
            return True
        if self._can_use_select_shortcut(image):
            orange_boxes = [box for box, _ in boxes if bv.detect_select_badge_orange(image, box)]
            return any(self._hif_verify_select_ocr(context, image, box) for box in orange_boxes)
        return any(self._hif_has_select(context, image, box) for box, _ in boxes)

    def _hif_clear_selection(self, context: Context) -> bool:
        """取消选中并确认连续两帧无 SELECT、详情和抬起牌；画面本就未选中时不点击。"""
        # 第0轮只看画面：首帧仍选中才点左上角；之后每次点击等满状态超时再判断。
        last_image = None
        last_results = None
        for attempt in range(self.HIF_CARD_CLICK_ATTEMPTS + 1):
            if attempt:
                if not self._click_running(context, *self.HIF_DESELECT_POS):
                    return False
                retry = f" (第{attempt}次)" if attempt > 1 else ""
                logger.debug(f"HIF取消选中: 点左上角 @ {self.HIF_DESELECT_POS}{retry}")
                if not self._wait_running(context, 0.4):
                    return False
            deadline = self._hif_clock_now() + self.HIF_CARD_STATE_TIMEOUT
            clear = 0
            while self._hif_clock_now() < deadline and not context.tasker.stopping:
                image = self._hif_screencap(context)
                last_image = image
                self._hif_last_frame_results = None
                boxes = self._hif_frame_boxes(context, image)
                last_results = self._hif_last_frame_results
                if boxes:
                    frame_clear = not self._hif_selection_visible(context, image, boxes)
                    clear = clear + 1 if frame_clear else 0
                    if clear >= 2:
                        self._hif_selection_index = None
                        return True
                    if not attempt and not frame_clear:
                        break
                else:
                    # 单张易漏检卡（如眠気）取消选中后可能短暂 boxes==[]；确认无面板/SELECT 时等待重检不误点。
                    skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                    panel_open = self._hif_panel_top(image) is not None
                    bv = self._battle_vision()
                    if self._can_use_select_shortcut(image) and not panel_open:
                        orange_old = [
                            old_box for old_box in self._hif_hand_boxes
                            if bv.detect_select_badge_orange(image, old_box)
                        ]
                        old_selected = any(
                            self._hif_verify_select_ocr(context, image, old_box)
                            for old_box in orange_old
                        )
                    else:
                        old_selected = any(
                            self._hif_has_select(context, image, old_box)
                            for old_box in self._hif_hand_boxes
                        )
                    if skip and skip.hit and not panel_open and not old_selected:
                        clear += 1
                        if clear >= 2:
                            self._hif_selection_index = None
                            return True
                    else:
                        clear = 0
                        if not attempt:
                            break
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return False
            if context.tasker.stopping:
                return False
        self._hif_log_detection(last_image, last_results or [], "取消选中失败: 未确认连续两帧无选中态")
        logger.warning("HIF取消选中未确认，暂不按当前手牌决策，重新识别")
        return False

    def _play_hif_card(self, context: Context, box: list, *, pre_turn: Optional[int] = None) -> bool:
        image = self._hif_screencap(context)
        self._hif_last_frame_results = None
        boxes = self._hif_frame_boxes(context, image)
        frame_results = self._hif_last_frame_results
        cx = box[0] + box[2] // 2
        if not self._hif_hand_geometry:
            self._hif_log_changed("play_skip", "HIF出牌: 尚无已绑定卡位，重新识别")
            return False
        index = min(range(len(self._hif_hand_geometry)), key=lambda i: abs(self._hif_hand_geometry[i] - cx))
        if abs(self._hif_hand_geometry[index] - cx) > self.CARD_HAND_X_TOLERANCE:
            self._hif_log_changed("play_skip", f"HIF出牌: 目标卡位已偏移 cx={cx}，卡位={self._hif_hand_geometry}，重新识别",
                                  signature="offset")
            return False
        if not boxes or self._hif_preview_box(boxes, index) is None:
            self._hif_log_changed("play_skip", f"HIF出牌: 当前帧手牌与已绑定卡位不一致，重新识别; "
                                  f"卡位={self._hif_hand_geometry}，当前={self._hif_geometry(boxes)}", signature="mismatch")
            self._hif_log_reset("decide")
            self._reset_card_hand_stability()
            if boxes:
                self._hif_bind_hand(boxes)
            return False
        baseline_turn = self._last_turn_count if pre_turn is None else pre_turn
        if not self._hif_verify_play_target(
            context, image, boxes, index, results=frame_results, pre_turn=baseline_turn,
        ):
            self._hif_log_detection(image, frame_results or [], f"出牌前复核拒点: 第{index + 1}张")
            if self._consume_verify_reset_budget(index):
                self._reset_hif_recognition(preserve_verify_budget=True)
            else:
                self._reset_card_hand_stability()
            return False
        bv = self._battle_vision()
        pre_select_image = image.copy() if bv._is_bgr_image(image) else image
        pre_flight_boxes = self._hif_flight_boxes(frame_results, pre_select_image)
        pre_rois = []
        if bv._is_bgr_image(pre_select_image):
            for slot_box, _ in boxes:
                lr = (
                    self._hif_label_right(slot_box, frame_results)
                    if frame_results is not None
                    else self._hif_label_right_from_boxes(slot_box, boxes)
                )
                pre_rois.append(bv.title_strip_roi(slot_box, lr))
        # 通过实例属性透传/回传同帧快照，保持 _hif_select_card 位置参数签名以兼容 lambda 单测桩。
        self._hif_select_prefetched = (image, boxes, frame_results)
        self._hif_last_selected_snapshot = None
        try:
            image = self._hif_select_card(context, image, index)
            if image is None:
                return False
            snap = getattr(self, "_hif_last_selected_snapshot", None)
        finally:
            self._hif_select_prefetched = None
            self._hif_last_selected_snapshot = None
        selected_frame = image.copy() if bv._is_bgr_image(image) else image
        if snap is not None and snap[0] is image:
            boxes = snap[1]
            selected_has_panel = (
                bool(snap[2])
                if snap[2] is not None
                else (bv._is_reference_frame(selected_frame) and bv.panel_title_roi(selected_frame) is not None)
            )
        else:
            selected_has_panel = bv._is_reference_frame(selected_frame) and bv.panel_title_roi(selected_frame) is not None
            boxes = self._hif_frame_boxes(context, image)
        target = self._hif_preview_box(boxes, index, context=context, image=image)
        if target is None:
            return False
        last_results = None
        for attempt in range(self.HIF_CARD_CLICK_ATTEMPTS):
            if not self._hif_click_card(context, target, index, "确认出牌", attempt):
                return False
            deadline = self._hif_clock_now() + self.HIF_CARD_STATE_TIMEOUT
            transitioned = still_selected = deselected = 0
            saw_skip_gone = False
            while self._hif_clock_now() < deadline and not context.tasker.stopping:
                image = self._hif_screencap(context)
                skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                skip_hit = bool(skip and skip.hit)
                panel = self._hif_panel_top(image)
                if (
                    self._can_use_select_shortcut(image)
                    and panel is None
                    and not bv.detect_select_badge_orange(image, target)
                ):
                    selected = False
                else:
                    selected = self._hif_has_select(context, image, target)
                if not skip_hit:
                    saw_skip_gone = True
                if not skip_hit or (saw_skip_gone and panel is None and not selected):
                    changed = True
                    deselected = 0
                elif panel is None and not selected:
                    self._hif_last_frame_results = None
                    cur_boxes = self._hif_frame_boxes(context, image)
                    last_results = self._hif_last_frame_results
                    if not self._hif_same_geometry(cur_boxes):
                        # 级 1：几何变化（含 [A,A] 双同名卡打一留一与 cur_boxes==[]）
                        changed = True
                        deselected = 0
                    elif any(
                        not any(max(abs(a - b) for a, b in zip(fb, pb)) <= 12 for pb in pre_flight_boxes)
                        for fb in self._hif_flight_boxes(last_results, image)
                    ):
                        changed = True
                        deselected = 0
                    elif bv._is_bgr_image(image) and (
                        bv.is_hand_flash_frame(image, cur_boxes)
                        or not (
                            bool(pre_rois)
                            and all(
                                r is not None and self._hif_strip_unchanged(pre_select_image, image, r)
                                for r in pre_rois
                            )
                        )
                    ):
                        # 级 2：真实 BGR 帧见白光或标题变化（±2px 对齐 NCC 与含暗墨补判）
                        changed = True
                        deselected = 0
                    else:
                        # 级 3：几何与标题均未变、无白光且无他牌选中 → 连稳 2 帧判误取消选中
                        if self._can_use_select_shortcut(image):
                            orange_cur = [
                                cur_box for cur_box, _ in cur_boxes
                                if bv.detect_select_badge_orange(image, cur_box)
                            ]
                            other_selected = any(
                                self._hif_verify_select_ocr(context, image, cur_box)
                                for cur_box in orange_cur
                            )
                        else:
                            other_selected = any(
                                self._hif_has_select(context, image, cur_box)
                                for cur_box, _ in cur_boxes
                            )
                        changed = False
                        deselected = 0 if other_selected else deselected + 1
                else:
                    changed = False
                    deselected = 0
                transitioned = transitioned + 1 if changed else 0
                panel_ok = (panel is not None) if (cv2 is not None or bv._is_bgr_image(image)) else True
                same_panel = (not selected_has_panel) or bv.same_title_panel(selected_frame, image)
                still_selected = still_selected + 1 if (selected and panel_ok and same_panel) else 0
                if transitioned >= 2:
                    retry = f"（确认点击第{attempt + 1}次）" if attempt else ""
                    logger.info(f"HIF出牌: 第{index + 1}张已打出{retry}")
                    self._hif_log_reset("play_skip", "select_skip")
                    self._reset_hif_recognition()
                    self._wait_until_playable(context, confirmation_count=self.SKIP_STABLE_COUNT)
                    return True
                if deselected >= 2:
                    self._hif_selection_index = None
                    self._hif_log_detection(image, last_results or [], f"出牌确认误取消选中: 第{index + 1}张")
                    logger.warning(f"HIF出牌: 第{index + 1}张确认后手牌未变，判为误取消选中，不盲点并重新识别")
                    return False
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return False
            self._hif_last_frame_results = None
            cur_boxes = self._hif_frame_boxes(context, image)
            last_results = self._hif_last_frame_results
            target = self._hif_preview_box(cur_boxes, index, context=context, image=image)
            baseline_y = self._hif_hand_baseline_y(cur_boxes)
            target_in_cur = target is not None and any(list(b) == list(target) for b, _ in cur_boxes)
            still_raised = target is not None and (
                not bv._is_bgr_image(image)
                or self._is_raised_box(target, image=image, baseline_y=baseline_y)
                or (
                    not target_in_cur
                    and bv.detect_select_badge_orange(image, target)
                    and bv.panel_title_roi(image) is not None
                )
            )
            same_panel_final = (not selected_has_panel) or bv.same_title_panel(selected_frame, image)
            if still_selected < 2 or target is None or not still_raised or not same_panel_final or context.tasker.stopping:
                break
            if attempt == 0:
                logger.warning(f"HIF出牌: 第{index + 1}张确认点击未命中，原卡仍抬起且标题板未变，重试一次")
        if not context.tasker.stopping:
            self._hif_log_detection(image, last_results or [], f"出牌确认失败: 第{index + 1}张")
        logger.warning(f"HIF出牌: 第{index + 1}张确认点击后未见画面转换，重新识别，不盲连点")
        return False

    def _reset_card_hand_stability(self) -> None:
        self._pending_card_hand = None
        self._pending_card_hand_count = 0
        self._pending_card_hand_started_at = None

    @staticmethod
    def _card_hand_snapshot(identified: list) -> tuple:
        """按横向顺序保存整手可出牌的身份、强化状态与中心位置。"""
        return tuple(
            (card.get("key"), card.get("upgraded"), card["box"][0] + card["box"][2] // 2)
            for card in sorted(
                identified,
                key=lambda card: card["box"][0] + card["box"][2] // 2,
            )
        )

    def _same_card_hand(self, previous: tuple, current: tuple) -> bool:
        return len(previous) == len(current) and all(
            old_key == new_key
            and old_upgraded == new_upgraded
            and abs(old_x - new_x) <= self.CARD_HAND_X_TOLERANCE
            for (old_key, old_upgraded, old_x), (new_key, new_upgraded, new_x) in zip(previous, current)
        )

    def _confirm_card_hand(self, identified: list, *, image=None, results: Optional[list] = None) -> str:
        """所有职业共用：整手牌连续稳定后才进入出牌决策，并为详情补认槽回填标题复核基线。"""
        hand = self._card_hand_snapshot(identified)
        now = self._hif_clock_now()
        if self._pending_card_hand_started_at is None:
            self._pending_card_hand_started_at = now

        if self._pending_card_hand is not None and self._same_card_hand(
            self._pending_card_hand, hand
        ):
            self._pending_card_hand_count += 1
        else:
            self._pending_card_hand_count = 1
        self._pending_card_hand = hand

        frame = image if image is not None else getattr(self, "_hif_last_hand_image", None)
        frame_results = results if results is not None else getattr(self, "_hif_last_hand_results", None)
        if self._pending_card_hand_count >= self.CARD_HAND_STABLE_COUNT:
            existing_detail_slots = set(self._hif_detail_keys)
            bv = self._battle_vision()
            if self._hif_selection_index is None and bv._is_bgr_image(frame):
                cache = self.__dict__.setdefault("_hif_last_title_cache", {})
                turn_cache = self.__dict__.setdefault("_hif_title_cache_turns", {})
                fallback_boxes = [(card["box"], card.get("conf", 0.9)) for card in identified if card.get("box")]
                baseline_y = self._hif_hand_baseline_y(fallback_boxes)
                for index, card in enumerate(identified):
                    if index not in existing_detail_slots:
                        continue
                    key = self._hif_detail_keys.get(index) or card.get("key")
                    box = card.get("box")
                    if (
                        not key
                        or not box
                        or self._is_raised_box(box, image=frame, baseline_y=baseline_y)
                        or bv.is_card_flashing(frame, box)
                    ):
                        continue
                    prev_entry = cache.get(index)
                    if prev_entry is not None and not self._unpack_title_cache(prev_entry)[5]:
                        continue
                    lr = (
                        self._hif_label_right(box, frame_results)
                        if frame_results is not None
                        else self._hif_label_right_from_boxes(box, fallback_boxes)
                    )
                    roi = bv.title_strip_roi(box, lr)
                    if roi is not None:
                        upgraded = self._hif_detail_upgraded.get(index, card.get("upgraded"))
                        cache[index] = (box[0] + box[2] // 2, roi, key, upgraded, frame, True)
                        turn_cache[index] = self._last_turn_count
            # 两帧稳定的名字身份与详情身份共用本手缓存，邻牌被遮挡时不重复补认。
            self._hif_detail_keys.update({index: card["key"] for index, card in enumerate(identified)
                                          if card.get("key")})
            self._hif_detail_upgraded.update({index: card["upgraded"] for index, card in enumerate(identified)
                                              if card.get("upgraded") is not None})
            names = [self._card_label(key) for key, _, _ in hand]
            waited = now - self._pending_card_hand_started_at
            note = f"（等待{waited:.1f}秒才稳定）" if waited >= 2 else ""
            self._hif_log_changed(
                "hand", f"HIF手牌: 整手牌识别已稳定 {names}{note}",
                signature=(self._last_turn_count, names), level="debug",
            )
            self._reset_card_hand_stability()
            return "stable"
        if now - self._pending_card_hand_started_at >= self.TIME_OUT:
            self._hif_log_detection(frame, frame_results or [], "整手牌未稳定超时: 采用最后一次识别")
            logger.warning(
                f"HIF手牌: 整手牌连续{self.TIME_OUT:.0f}秒未稳定，"
                f"采用最后一次识别: {[self._card_label(key) for key, _, _ in hand]}"
            )
            self._reset_card_hand_stability()
            return "stable"
        return "wait"

    @staticmethod
    def _iou(a: list, b: list) -> float:
        """两框交集/并集(IOU)。"""
        ax0, ay0, aw, ah = a
        bx0, by0, bw, bh = b
        ax1, ay1 = ax0 + aw, ay0 + ah
        bx1, by1 = bx0 + bw, by0 + bh
        ix0, iy0 = max(ax0, bx0), max(ay0, by0)
        ix1, iy1 = min(ax1, bx1), min(ay1, by1)
        inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
        union = aw * ah + bw * bh - inter
        return inter / union if union > 0 else 0.0

    @staticmethod
    def _unpack_title_cache(entry: tuple) -> tuple:
        if len(entry) >= 6:
            return entry[0], entry[1], entry[2], entry[3], entry[4], bool(entry[5])
        old_cx, old_roi, old_key, old_upgraded, ref_image = entry
        return old_cx, old_roi, old_key, old_upgraded, ref_image, False

    def _consume_verify_reset_budget(self, index: int) -> bool:
        counts = self.__dict__.setdefault("_hif_verify_reset_counts", {})
        key = (self._last_turn_count, self._hif_hand_geometry, index)
        used = counts.get(key, 0)
        if used < self.HIF_DETAIL_VERIFY_RESET_LIMIT:
            counts[key] = used + 1
            return True
        return False

    def _hif_verify_play_target(
        self,
        context: Context,
        image,
        boxes: list,
        index: int,
        *,
        results: Optional[list] = None,
        pre_turn: Optional[int] = None,
    ) -> bool:
        """出牌前用标题内区 NCC 复核目标未换卡/换回合；详情补认槽用对齐 NCC 防光晕死循环。"""
        if pre_turn is not None and pre_turn != self._last_turn_count:
            logger.warning(f"HIF出牌前复核: 回合变化 ({pre_turn}→{self._last_turn_count})，取消本次出牌")
            return False
        cached_turn = getattr(self, "_hif_title_cache_turns", {}).get(index)
        if cached_turn is not None and self._last_turn_count is not None and cached_turn != self._last_turn_count:
            logger.warning(f"HIF出牌前复核: 缓存回合 ({cached_turn}) ≠ 当前回合 ({self._last_turn_count})，取消本次出牌")
            return False
        entry = getattr(self, "_hif_last_title_cache", {}).get(index)
        if not entry:
            return True
        target = self._hif_preview_box(boxes, index)
        if target is None or self._is_raised_box(target, image=image, baseline_y=self._hif_hand_baseline_y(boxes)):
            return True
        _, roi, expected_key, expected_upgraded, ref_image, from_detail = self._unpack_title_cache(entry)
        bv = self._battle_vision()
        if not (bv._is_bgr_image(ref_image) and bv._is_bgr_image(image)):
            return True
        if bv.title_glyph_unchanged(ref_image, image, roi) or (
            not bv.is_card_flashing(image, target) and self._hif_strip_unchanged(ref_image, image, roi)
        ):
            return True
        label_right = (
            self._hif_label_right(target, results)
            if results is not None
            else self._hif_label_right_from_boxes(target, boxes)
        )
        self._hif_last_upgraded = None
        observed_key = self._identify_by_name(context, image, target, label_right=label_right)
        observed_upgraded = self._hif_last_upgraded
        if from_detail:
            if observed_key is not None:
                if observed_key != expected_key:
                    logger.warning(
                        f"HIF出牌前复核: 第{index + 1}张详情槽字形变化且OCR读为「{observed_key}」≠「{expected_key}」，取消本次出牌"
                    )
                    return False
                if expected_upgraded is True and observed_upgraded is False:
                    logger.warning(
                        f"HIF出牌前复核: 第{index + 1}张「{expected_key}」强化标记不符（期望已强化，实测未强化），取消本次出牌"
                    )
                    return False
                return True
            flashing = bv.is_card_flashing(image, target)
            aligned = None if flashing else bv.title_ncc_aligned(ref_image, image, roi)
            if not flashing and aligned is not None and aligned >= self.HIF_DETAIL_VERIFY_PASS_NCC:
                return True
            if not flashing and aligned is not None and aligned >= self.HIF_DETAIL_VERIFY_REJECT_NCC:
                resets = getattr(self, "_hif_verify_reset_counts", {}).get(
                    (self._last_turn_count, self._hif_hand_geometry, index), 0
                )
                if resets >= self.HIF_DETAIL_VERIFY_RESET_LIMIT:
                    logger.warning(
                        f"HIF出牌前复核: 第{index + 1}张详情槽「{expected_key}」已达复核重置上限"
                        f"（aligned_ncc={aligned:.3f}），放行出牌"
                    )
                    return True
            logger.warning(
                f"HIF出牌前复核: 第{index + 1}张详情槽「{expected_key}」未通过对齐NCC"
                f"（flashing={flashing}, aligned={aligned}），取消本次出牌"
            )
            return False
        if observed_key != expected_key:
            logger.warning(
                f"HIF出牌前复核: 第{index + 1}张字形变化且OCR读为「{observed_key or '未识别'}」≠「{expected_key}」，取消本次出牌"
            )
            return False
        if expected_upgraded is True and observed_upgraded is False:
            logger.warning(
                f"HIF出牌前复核: 第{index + 1}张「{expected_key}」强化标记不符（期望已强化，实测未强化），取消本次出牌"
            )
            return False
        return True

    def _identify_card_cached(self, context: Context, image, index: int, box: list, label_right: Optional[int] = None):
        """优先用标题内区 NCC 复用上一帧同槽卡名，字形变化或首次观测再调用 OCR。"""
        self._hif_last_hand_image = image
        bv = self._battle_vision()
        cache = self.__dict__.setdefault("_hif_last_title_cache", {})
        turn_cache = self.__dict__.setdefault("_hif_title_cache_turns", {})
        cx = box[0] + box[2] // 2
        cached = cache.get(index)
        if cached:
            old_cx, old_roi, old_key, old_upgraded, ref_image, _ = self._unpack_title_cache(cached)
            if (
                old_key
                and abs(old_cx - cx) <= self.CARD_HAND_X_TOLERANCE
                and (
                    bv.title_glyph_unchanged(ref_image, image, old_roi)
                    or (not bv.is_card_flashing(image, box) and self._hif_strip_unchanged(ref_image, image, old_roi))
                )
            ):
                self._hif_last_upgraded = old_upgraded
                return old_key, 0.0
        key, score = self._identify_card(context, image, box, label_right)
        if key and bv._is_bgr_image(image):
            roi = bv.title_strip_roi(box, label_right)
            if roi is not None:
                cache[index] = (cx, roi, key, self._hif_last_upgraded, image, False)
                turn_cache[index] = self._last_turn_count
        elif index in cache:
            cache.pop(index, None)
            turn_cache.pop(index, None)
        return key, score

    def _identify_card(self, context: Context, image, box: list, label_right: Optional[int] = None):
        """只读卡名识别单张手牌（禁用卡面模板兜底防串邻牌）；label_right 为右侧邻牌左缘。"""
        if not self._hif_name_index:
            return None, 0.0
        name_key = self._identify_by_name(context, image, box, label_right=label_right)
        return (name_key, 0.0) if name_key else (None, 0.0)

    @classmethod
    def _hif_label_right(cls, box: list, results: list) -> Optional[int]:
        """右侧最近邻牌（含高分不可用牌）的左缘；过滤低分/同槽重叠 useless 防自截断。"""
        bv = cls._battle_vision()
        cx = box[0] + box[2] // 2
        edges = []
        for r in results or []:
            label = getattr(r, "label", None)
            if label not in ("cards", "suggestions", "useless"):
                continue
            score = getattr(r, "score", 0)
            if score < (0.8 if label == "useless" else 0.5):
                continue
            rbox = getattr(r, "box", None)
            if not rbox or len(rbox) < 4:
                continue
            rbox = bv.trim_overwide_hand_box(rbox, score)
            if not (rbox[1] >= 800 and 180 <= rbox[3] <= 330):
                continue
            if not (rbox[0] + rbox[2] // 2 > cx + 40 and box[0] < rbox[0] < box[0] + box[2]):
                continue
            if cls._hif_duplicate_box(box, rbox):
                continue
            edges.append(rbox[0])
        return min(edges) if edges else None

    @classmethod
    def _hif_label_right_from_boxes(cls, box: list, boxes: list) -> Optional[int]:
        """无完整 results 时从已过滤牌框列表推算右侧最近邻牌左缘。"""
        cx = box[0] + box[2] // 2
        edges = [
            other[0] for other, _ in boxes
            if other[0] + other[2] // 2 > cx + 40
            and box[0] < other[0] < box[0] + box[2]
            and not cls._hif_duplicate_box(box, other)
        ]
        return min(edges) if edges else None

    @classmethod
    def _hif_full_catalog_keys(cls) -> tuple[str, ...]:
        cached = getattr(cls, "_hif_cached_full_catalog_keys", None)
        if cached is not None:
            return cached
        try:
            meta = cls._card_fallback().load_card_metadata()
            keys = tuple(dict.fromkeys(
                str(entry["name"]) for entry in meta.values()
                if isinstance(entry, dict) and entry.get("name")
            ))
        except Exception:  # pylint: disable=broad-except
            keys = ()
        cls._hif_cached_full_catalog_keys = keys
        return keys

    @classmethod
    def _hif_prefix_parent_bases(cls, scope_keys: tuple[str, ...]) -> frozenset[str]:
        cache = getattr(cls, "_hif_prefix_parent_cache", None)
        if cache is None:
            cache = {}
            cls._hif_prefix_parent_cache = cache
        if scope_keys in cache:
            return cache[scope_keys]
        cf = cls._card_fallback()
        norm_set = {cf.normalize_card_ocr_punctuation(k) for k in scope_keys if k}
        norm_set.discard("")
        parents = frozenset(
            norm for norm in norm_set
            if any(other != norm and other.startswith(norm) for other in norm_set)
        )
        if len(cache) >= 8:
            cache.clear()
        cache[scope_keys] = parents
        return parents

    def _hif_name_key_folded(self, text: str, *, partial: bool = False) -> Optional[str]:
        """形近字折叠（夕→タ、一→ー）后的精确/前缀唯一匹配，用于截断态安全召回。"""
        cf = self._card_fallback()
        folded = cf.fold_card_ocr_confusables(text)
        if not folded:
            return None
        complete = "".join(unicodedata.normalize("NFKC", text or "").split()).endswith("+")
        exact_keys = []
        prefix_keys = []
        for base, entries in self._hif_name_index.items():
            base_folded = cf.fold_card_ocr_confusables(base)
            if base_folded == folded:
                exact_keys.extend(entries)
            if partial and not complete and base_folded.startswith(folded):
                prefix_keys.extend(entries)
        if partial and not complete and (exact_keys or len(folded) >= 3):
            unique = list(dict.fromkeys(prefix_keys))
            return unique[0] if len(unique) == 1 else None
        unique = list(dict.fromkeys(exact_keys))
        return unique[0] if len(unique) == 1 else None

    def _match_detail_name_tolerant(self, text: str) -> Optional[str]:
        if not text or not self._hif_name_index:
            return None
        catalog_keys = tuple(dict.fromkeys(k for entries in self._hif_name_index.values() for k in entries if k))
        if not catalog_keys:
            return None
        full_keys = self._hif_full_catalog_keys() or catalog_keys
        return self._card_fallback().match_card_name_tolerant(
            text, catalog_keys, clipped=False, full_catalog_keys=full_keys,
        )

    @staticmethod
    def _hif_full_name_visible(image, box: list, roi: list, result) -> bool:
        """无强化符号的短名须居中且末尾留白，避免把截断的长名当成完整短名。"""
        text_box = getattr(result, "box", None)
        if cv2 is None or image is None or getattr(image, "shape", ())[:2] != (1280, 720) or not text_box:
            return False
        x, y, w, h = text_box
        right = x + w
        # 720×1280 下卡面宽190；检测框常只覆盖其左侧可见部分。
        if (x < roi[0] + 4 or right > roi[0] + roi[2] - 12
                or abs(x + w / 2 - (box[0] + 95)) > 12
                or not roi[1] <= y + h / 2 <= roi[1] + roi[3] or w <= 0 or h <= 4):
            return False
        blank = image[y + 2:y + h - 2, right + 2:right + 12]
        return blank.size > 0 and min(cv2.mean(blank)[:3]) > 225

    @classmethod
    def _hif_card_orange_plus_badge(cls, image, box: list) -> Optional[bool]:
        """720p 未遮挡整宽卡右下橙红「+」徽标三态检测：有徽标 True、确定无且未泛白 False、其余 None。"""
        if not box or len(box) < 4 or int(box[2]) < cls.HIF_UNCLIPPED_CARD_MIN_WIDTH:
            return None
        bv = cls._battle_vision()
        if not bv._is_bgr_image(image) or getattr(image, "shape", ())[:2] != (1280, 720):
            return None
        x, y, w, h = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
        bottom = min(y + h, 1134)
        # 收紧至卡右缘 [card_right-22..+2, bottom-102..bottom-78]：覆盖体力/属性耗卡与宽光晕框全部「+」位，
        # 同时隔离下方珊瑚红耗体心 (bottom-68..)、金橙框角 (bottom-78..70) 及卡图内红橙元素 (x_off=-34..-23)。
        card_right = min(x + w, int(round(x + w / 2.0)) + 95) if w > 192 else (x + w)
        x0, x1 = max(0, card_right - 22), min(720, card_right + 2)
        y0, y1 = max(0, bottom - 102), min(1280, bottom - 78)
        if x1 <= x0 or y1 <= y0:
            return None
        patch = image[y0:y1, x0:x1, :3].astype("int16")
        b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        orange_plus = (
            (r >= 215) & (g >= 40) & (g <= 145) & (b <= 115)
            & (r - g >= 80) & (r - b >= 115)
        )
        count = int(orange_plus.sum())
        if count >= cls.HIF_PLUS_BADGE_MIN_PIXELS:
            return True
        if count == 0 and not bv.is_card_flashing(image, box, ratio=cls.HIF_PLUS_BADGE_FLASH_RATIO):
            return False
        return None

    def _identify_by_name(self, context: Context, image, box: list, label_right: Optional[int] = None):
        """OCR 卡名条识别卡牌；结合邻牌限宽与 489 卡安全容错匹配，直接保留命中对以防丢失 +。"""
        try:
            # 名字居中；优先读可见整宽、避开上一行属性。建议框的光晕可延伸到牌底之外。
            # 手牌重叠时首个区域只读到右侧邻牌左缘，避免把邻牌卡名开头连进本牌卡名。
            bottom = min(box[1] + box[3], 1134)
            width = box[2]
            clipped = False
            if label_right is not None and label_right - box[0] - 2 < width:
                vis_w = label_right - box[0] - 2
                if vis_w < self.HIF_CLIPPED_NAME_MIN_WIDTH:
                    return None
                width = vis_w
                clipped = True
            roi0_x = max(0, box[0])
            roi1_y = max(0, box[1] + box[3] - 52)
            roi1_h = min(58, 1280 - roi1_y)
            roi1_w = min(max(int(box[2] * 0.75), 78), width)
            rois = [[roi0_x, bottom - 32, width, 32]]
            if roi1_h > 0 and roi1_w > 0:
                rois.append([roi0_x, roi1_y, roi1_w, roi1_h])
            cf = self._card_fallback()
            catalog_keys = tuple(dict.fromkeys(k for entries in self._hif_name_index.values() for k in entries if k))
            full_catalog_keys = self._hif_full_catalog_keys() or catalog_keys
            prefix_parents = self._hif_prefix_parent_bases(full_catalog_keys)
            for roi in rois:
                reco = self._hif_run_ocr_cached(context, "ProduceHIF__ProduceIdentityName", image, roi, r"[^\n]+")
                raw_results = list(reco.filtered_results if reco and reco.hit else [])
                filtered = (
                    [r for r in raw_results if getattr(r, "box", None) is None or r.box[0] < label_right]
                    if label_right is not None
                    else raw_results
                )
                roi_clipped = clipped if roi is rois[0] else True
                matched_pairs = []  # (result, matched_key, is_partial)
                for result in filtered:
                    text = result.text or ""
                    compact = "".join(unicodedata.normalize("NFKC", text).split())
                    has_plus = compact.endswith("+")
                    full_visible = roi is rois[0] and self._hif_full_name_visible(image, box, roi, result)
                    exact = self._hif_name_key(text)
                    key = self._hif_name_key(text, partial=True)
                    is_partial = key is not None and exact != key
                    if key is None and exact is not None and full_visible:
                        key = exact
                        is_partial = False
                    if key is None and roi_clipped:
                        folded_exact = self._hif_name_key_folded(text, partial=False)
                        folded_key = self._hif_name_key_folded(text, partial=True)
                        if folded_key is not None:
                            key = folded_key
                            is_partial = folded_exact != folded_key
                        elif folded_exact is not None and full_visible:
                            key = folded_exact
                            is_partial = False
                    if key is None and exact is None and catalog_keys:
                        conf = getattr(result, "score", getattr(result, "confidence", None))
                        cand = cf.match_card_name_tolerant(
                            text,
                            catalog_keys,
                            clipped=roi_clipped,
                            confidence=conf,
                            full_catalog_keys=full_catalog_keys,
                        )
                        if cand is not None:
                            if not has_plus and not full_visible and cf.normalize_card_ocr_punctuation(cand) in prefix_parents:
                                cand = None
                            else:
                                key = cand
                                is_partial = False
                    if key is not None:
                        matched_pairs.append((result, key, is_partial))
                if roi is rois[0] and clipped and not matched_pairs:
                    # 邻牌左缘常切掉末字的一部分（如「コ」读成「ニ」）；截断名去掉末字再按前缀唯一匹配。
                    trimmed = set()
                    for result in filtered:
                        text = result.text or ""
                        if (
                            len(self._hif_card_name(text)) >= 4
                            and not "".join(unicodedata.normalize("NFKC", text).split()).endswith("+")
                        ):
                            tkey = self._hif_name_key(text[:-1], partial=True) or self._hif_name_key_folded(text[:-1], partial=True)
                            if tkey:
                                trimmed.add(tkey)
                    if len(trimmed) == 1:
                        self._hif_last_upgraded = None
                        return next(iter(trimmed))
                matched_keys = {key for _, key, _ in matched_pairs}
                if len(matched_keys) == 1:
                    key = next(iter(matched_keys))
                    preferred = sorted(
                        matched_pairs,
                        key=lambda item: (
                            item[2],
                            not "".join(unicodedata.normalize("NFKC", item[0].text or "").split()).endswith("+"),
                        ),
                    )
                    result, _, is_partial = preferred[0]
                    raw_text = result.text or ""
                    complete = (
                        not is_partial
                        and roi is rois[0]
                        and self._hif_full_name_visible(image, box, roi, result)
                    )
                    upgraded = self._hif_title_upgraded(raw_text, complete=complete)
                    if roi is rois[0] and not clipped and not is_partial:
                        if upgraded is None:
                            badge = self._hif_card_orange_plus_badge(image, box)
                            if badge is not None:
                                upgraded = badge
                        elif upgraded is True:
                            compact_title = "".join(unicodedata.normalize("NFKC", raw_text).split())
                            if compact_title.endswith("+") and not compact_title.endswith("++"):
                                if self._hif_card_orange_plus_badge(image, box) is False:
                                    upgraded = False
                    self._hif_last_upgraded = upgraded
                    return key
                if len(matched_keys) > 1:
                    return None
            return None
        except Exception as exc:
            logger.warning(f"HIF手牌名字OCR异常: {exc!r}")
            return None

    def _scan_pointer_candidates(self, context: Context, image, *, include_neutral: bool = True) -> list[dict]:
        """全量扫描 4 张绿幕状态指针模板，收集 >= (threshold - margin) 的候选供竞争与槽 0 重叠仲裁。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return []
        hv = self._hud_vision()
        candidates: list[dict] = []
        for entry in hv.POINTER_TEMPLATES:
            if entry.get("neutral") and not include_neutral:
                continue
            margin = float(entry.get("ambiguity_margin", hv.POINTER_AMBIGUITY_MARGIN))
            search_threshold = max(0.0, float(entry["threshold"]) - margin)
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceIdentityMatch",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceIdentityMatch": {
                            "recognition": "TemplateMatch",
                            "template": entry["template"],
                            "roi": list(entry["roi"]),
                            "threshold": search_threshold,
                            "method": entry["method"],
                            "green_mask": bool(entry.get("green_mask", True)),
                        }
                    },
                )
            except Exception as e:  # pylint: disable=broad-except
                logger.warning(f"HIF{entry.get('name', entry['id'])}指针识别异常: {e!r}")
                continue
            raw_hits = getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None)
            if not raw_hits and getattr(reco, "hit", False) and getattr(reco, "best_result", None) is not None:
                raw_hits = [reco.best_result]
            if not raw_hits and getattr(reco, "hit", False):
                raw_hits = [type("_Hit", (), {"box": list(entry["roi"]), "score": float(entry["threshold"])})()]
            for res in raw_hits or ():
                box = getattr(res, "box", None)
                score = getattr(res, "score", None)
                if score is None:
                    score = float(entry["threshold"])
                score_val = float(score)
                if box and len(box) >= 4 and math.isfinite(score_val) and score_val >= search_threshold:
                    candidates.append({
                        "id": entry["id"],
                        "state": entry["state"],
                        "canonical_state": entry["canonical_state"],
                        "neutral": bool(entry.get("neutral", False)),
                        "box": list(box),
                        "score": score_val,
                        "threshold": float(entry["threshold"]),
                        "ambiguity_margin": margin,
                        "definition": entry,
                    })
        return candidates

    def _read_active_pointer_state(self, context: Context, image, *, buff_hits=()) -> Optional[str]:
        """全量绿幕竞争识别当前状态指针；对外保中文 3 态/None，内部缓存实测 box 与 stance_neutral。"""
        hv = self._hud_vision()
        include_neutral = self.profession in ("全力", "強気")
        candidates = self._scan_pointer_candidates(context, image, include_neutral=include_neutral)
        resolved = hv.resolve_pointer_candidates(candidates, buff_hits=buff_hits)
        self._active_pointer_candidates = candidates
        self._active_pointer_result = resolved
        self._active_pointer_box = resolved.get("box")
        self._active_pointer_score = resolved.get("score")
        self._active_pointer_neutral = bool(resolved.get("neutral", False))
        return resolved.get("state")

    def _read_full_power_value(self, context: Context, image, *, pointer_box=None) -> Optional[int]:
        """锚定当前状态指针相对框（及宽回退框）读取全力值，走 parse_number_tokens + 3× 补读。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return None
        hv = self._hud_vision()
        box = pointer_box if pointer_box is not None else getattr(self, "_active_pointer_box", None)
        rois: list[list[int]] = []
        if box is not None and len(box) >= 4:
            for offset in hv.FULL_POWER_CHARGE_OFFSETS:
                roi = hv.compute_offset_roi(box, offset)
                if roi is not None and roi not in rois:
                    rois.append(roi)
        if not rois:
            rois = [list(hv.FULL_POWER_VALUE_FALLBACK_ROI)]

        def read_views(target_rois: list[list[int]]) -> list[dict]:
            views: list[dict] = []
            for roi in target_rois:
                tokens = self._ocr_hud_tokens(context, image, roi, expected=r"\d+", allow_enlarge=False)
                parsed = hv.parse_number_tokens(tokens, maximum=99, percent=False, min_confidence=0.70)
                parsed["roi"] = tuple(roi)
                views.append(parsed)
            return views

        try:
            views = read_views(rois)
            merged = hv.merge_number_views(views)
            if merged["value"] is not None:
                return int(merged["value"])
            if merged.get("reason") == "conflicting_number_views":
                return None
            fallback_roi = list(hv.FULL_POWER_VALUE_FALLBACK_ROI)
            enlarge_target = rois[0]
            if fallback_roi not in rois:
                fb_merged = hv.merge_number_views(read_views([fallback_roi]))
                if fb_merged["value"] is not None:
                    return int(fb_merged["value"])
                enlarge_target = fallback_roi
            enlarged = self._battle_vision().enlarge_roi_crop(image, enlarge_target, scale=3)
            if enlarged is None:
                return None
            tile, tile_roi = enlarged
            retry = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                tile,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": tile_roi,
                        "expected": r"\d+",
                    }
                },
            )
            parsed_retry = hv.parse_number_tokens(retry, maximum=99, percent=False, min_confidence=0.70)
            return int(parsed_retry["value"]) if parsed_retry["value"] is not None else None
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF全力值识别异常: {e!r}")
            return None

    def _required_hud_metrics(self) -> set[str]:
        """静态汇总当前策略全部 HUD 条件引用的指标集合；未引用时为空集以保持 0 额外开销。"""
        hv = self._hud_vision()
        metrics: set[str] = set()
        for source in (
            getattr(self, "conditional_priority_rules", None),
            getattr(self, "use_conditions", None),
            getattr(self, "card_hud_rules", None),
            getattr(self, "_sequence_conditions", None),
            getattr(self, "_drink_hud_rules", None),
        ):
            if source:
                metrics |= hv.extract_required_metrics(source)
        return metrics

    def _ocr_hud_tokens(
        self,
        context: Context,
        image,
        roi: list[int] | tuple[int, ...],
        *,
        expected: str = r"[^\n]+",
        allow_enlarge: bool = False,
    ) -> list[dict]:
        """单帧读取 HUD 局部 OCR token（复用 ROI 缓存；可选 3× 放大补读）。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return []
        hv = self._hud_vision()
        roi_list = [int(v) for v in roi]
        try:
            reco = self._hif_run_ocr_cached(
                context, "ProduceHIF__ProduceRecognitionScore", image, roi_list, expected,
            )
            tokens = hv.normalize_ocr_tokens(reco)
            if tokens or not allow_enlarge:
                return tokens
            enlarged = self._battle_vision().enlarge_roi_crop(image, roi_list, scale=3)
            if enlarged is None:
                return []
            tile, tile_roi = enlarged
            retry = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                tile,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": tile_roi,
                        "expected": expected,
                    }
                },
            )
            return hv.normalize_ocr_tokens(retry)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF HUD OCR异常(roi={roi_list}): {exc!r}")
            return []

    def _read_hud_stamina(self, context: Context, image) -> tuple[Optional[int], Optional[int]]:
        """避开左侧爱心 ROI 读取体力；无明确 cur/max 时不以当前体力冒充上限。"""
        hv = self._hud_vision()
        tokens = self._ocr_hud_tokens(context, image, hv.STAMINA_ROI, allow_enlarge=False)
        stamina, obs_max = hv.parse_stamina_tokens(tokens)
        if stamina is None and context is not None and callable(getattr(context, "run_recognition", None)):
            enlarged = self._battle_vision().enlarge_roi_crop(image, hv.STAMINA_ROI, scale=3)
            if enlarged is not None:
                tile, tile_roi = enlarged
                try:
                    retry = context.run_recognition(
                        "ProduceHIF__ProduceRecognitionScore",
                        tile,
                        pipeline_override={
                            "ProduceHIF__ProduceRecognitionScore": {
                                "recognition": "OCR",
                                "roi": tile_roi,
                                "expected": r"[^\n]+",
                            }
                        },
                    )
                    stamina, obs_max = hv.parse_stamina_tokens(hv.normalize_ocr_tokens(retry))
                except Exception as exc:  # pylint: disable=broad-except
                    logger.warning(f"HIF HUD体力3×放大补读异常: {exc!r}")
        if obs_max is not None:
            self._battle_stamina_max = obs_max
        return stamina, getattr(self, "_battle_stamina_max", None)

    def _read_hud_genki(self, context: Context, image) -> Optional[int]:
        """双宽框交叉读取元气值；分歧时双 3× 放大仲裁，双空时放大宽框补读。"""
        hv = self._hud_vision()
        views = []
        for roi in hv.GENKI_ROIS:
            tokens = self._ocr_hud_tokens(context, image, roi, allow_enlarge=False)
            parsed = hv.parse_number_tokens(tokens, maximum=99999, percent=False)
            parsed["roi"] = tuple(roi)
            views.append(parsed)

        def enlarged_reader(roi: tuple[int, int, int, int]):
            if context is None or not callable(getattr(context, "run_recognition", None)):
                return []
            enlarged = self._battle_vision().enlarge_roi_crop(image, roi, scale=3)
            if enlarged is None:
                return []
            tile, tile_roi = enlarged
            try:
                return context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore",
                    tile,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR",
                            "roi": tile_roi,
                            "expected": r"[^\n]+",
                        }
                    },
                )
            except Exception as exc:  # pylint: disable=broad-except
                logger.warning(f"HIF HUD元气3×放大补读异常(roi={list(roi)}): {exc!r}")
                return []

        return hv.resolve_genki_views(views, enlarged_reader=enlarged_reader)["value"]

    def _read_hud_multiplier_and_attribute(
        self,
        context: Context,
        image,
        *,
        need_multiplier: bool,
        need_attribute: bool,
    ) -> tuple[Optional[int], Optional[str]]:
        """读取左上倍率/属性区（共享 3× 补读），并按常规/末回合/额外回合分级印证审查属性。"""
        hv = self._hud_vision()
        tokens = self._ocr_hud_tokens(context, image, hv.MULTIPLIER_ATTR_ROI, allow_enlarge=False)
        multiplier_pct = hv.parse_multiplier_pct(tokens) if need_multiplier else None
        ocr_attr = hv.parse_attribute_tokens(tokens) if need_attribute else None
        if (need_multiplier and multiplier_pct is None) or (need_attribute and ocr_attr is None):
            enlarged = self._battle_vision().enlarge_roi_crop(image, hv.MULTIPLIER_ATTR_ROI, scale=3)
            if enlarged is not None and context is not None and callable(getattr(context, "run_recognition", None)):
                tile, tile_roi = enlarged
                try:
                    retry = context.run_recognition(
                        "ProduceHIF__ProduceRecognitionScore",
                        tile,
                        pipeline_override={
                            "ProduceHIF__ProduceRecognitionScore": {
                                "recognition": "OCR",
                                "roi": tile_roi,
                                "expected": r"[^\n]+",
                            }
                        },
                    )
                    enlarged_tokens = hv.normalize_ocr_tokens(retry)
                    if need_multiplier and multiplier_pct is None:
                        multiplier_pct = hv.parse_multiplier_pct(enlarged_tokens)
                    if need_attribute and ocr_attr is None:
                        ocr_attr = hv.parse_attribute_tokens(enlarged_tokens)
                except Exception as exc:  # pylint: disable=broad-except
                    logger.warning(f"HIF HUD倍率/属性3×放大补读异常: {exc!r}")
        attribute = None
        if need_attribute:
            bv = self._battle_vision()
            ring_attr_map = {1: "vocal", 2: "dance", 3: "visual"}
            rollover_epoch = int(getattr(self, "_rollover_epoch", 0) or 0)
            remaining = self._last_turn_count
            if rollover_epoch == 0:
                allowed_totals = None
                if remaining == 1:
                    if self.hif_battle_number == 1:
                        allowed_totals = (9,)
                    elif self.hif_battle_number == 2:
                        allowed_totals = (12,)
                    else:
                        allowed_totals = (9, 12)
                resolved = hv.resolve_attribute_and_ring(
                    image,
                    remaining,
                    ocr_attr,
                    allowed_totals=allowed_totals,
                )
                attribute = resolved["attribute"]
                ring = resolved.get("ring")
                if (
                    isinstance(ring, dict)
                    and ring.get("remaining_types")
                    and remaining is not None
                    and remaining >= 2
                ):
                    final_attr = ring_attr_map.get(ring["remaining_types"][-1])
                    if final_attr:
                        self._ring_final_attribute = final_attr
            else:
                attribute = hv.normalize_attribute(ocr_attr)
            # 常规末回合色环未解或一切额外回合（rollover_epoch >= 1）：用底色 == _ring_final_attribute 双向印证。
            if attribute is None and (rollover_epoch >= 1 or remaining == 1):
                cached_final = getattr(self, "_ring_final_attribute", None)
                if cached_final in ("vocal", "dance", "visual"):
                    color_attr = hv.RING_ATTR_TO_CANONICAL.get(bv.exam_attribute_color(image))
                    if color_attr == cached_final:
                        attribute = cached_final
        return multiplier_pct, attribute

    def _read_hud_buffs(
        self,
        context: Context,
        image,
        required_buff_keys: set[str],
        *,
        ignored_boxes: tuple = (),
        pointer_candidates: Optional[list[dict]] = None,
        pointer_arbitration_out: Optional[dict] = None,
    ) -> tuple[dict[str, int], bool]:
        """按需匹配绿幕 Buff（方案 C：非截断与目标灰区解耦 + 槽 0 指针重叠仲裁 + 窄框复核）。"""
        if not required_buff_keys or context is None or not callable(getattr(context, "run_recognition", None)):
            return {}, False
        hv = self._hud_vision()
        templates = hv.templates_for_buff_keys(required_buff_keys)
        hits: list[dict] = []
        raw_hits_by_entry: dict[str, list[tuple[list[int], float]]] = {}
        has_errors = False
        for entry in templates:
            margin = float(entry.get("ambiguity_margin", hv.BUFF_AMBIGUITY_MARGIN))
            search_threshold = max(0.0, float(entry["threshold"]) - margin)
            query_threshold = min(search_threshold, float(hv.BUFF_ABSENT_MAX_RAW_SCORE))
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceIdentityMatch",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceIdentityMatch": {
                            "recognition": "TemplateMatch",
                            "template": entry["template"],
                            "roi": list(entry["roi"]),
                            "threshold": query_threshold,
                            "method": entry["method"],
                            "green_mask": True,
                        }
                    },
                )
            except Exception as exc:  # pylint: disable=broad-except
                logger.warning(f"HIF HUD Buff模板匹配异常({entry['id']}): {exc!r}")
                has_errors = True
                continue
            raw_hits = getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None)
            if not raw_hits and getattr(reco, "hit", False) and getattr(reco, "best_result", None) is not None:
                raw_hits = [reco.best_result]
            for res in raw_hits or ():
                box = getattr(res, "box", None)
                score = float(getattr(res, "score", 0.0) or 0.0)
                if box and len(box) >= 4 and math.isfinite(score) and score >= query_threshold:
                    box_list = list(box)
                    raw_hits_by_entry.setdefault(entry["id"], []).append((box_list, score))
                    if score >= search_threshold:
                        hits.append({"box": box_list, "score": score, "definition": entry})

        wide_ocr_cache: dict[tuple[int, int, int, int], list[dict]] = {}

        def read_wide_views(box: list[int], entry: dict) -> list[list[dict]]:
            views: list[list[dict]] = []
            for offset_key in ("roi_offset", "second_roi_offset"):
                offset = entry.get(offset_key)
                if not offset:
                    continue
                roi = hv.compute_offset_roi(box, offset)
                if roi is None:
                    continue
                roi_key = tuple(roi)
                if roi_key not in wide_ocr_cache:
                    wide_ocr_cache[roi_key] = self._ocr_hud_tokens(context, image, roi, allow_enlarge=False)
                views.append(wide_ocr_cache[roi_key])
            return views

        accepted, had_ambiguity = hv.resolve_buff_template_groups(
            hits,
            value_reader=read_wide_views,
            deduplicate_keys=False,
        )
        matched_boxes: list[list[int]] = []
        seen_keys: set[str] = set()
        buffs: dict[str, int] = {}
        has_unit_conflict = False
        for item in accepted:
            entry = item["definition"]
            buff_key = entry["buff_key"]
            if buff_key in seen_keys:
                had_ambiguity = True
                continue
            box = item["box"]
            wide_views = read_wide_views(box, entry)
            parsed_wide = [hv.parse_buff_value_tokens(raw, entry["format"]) for raw in wide_views]
            if hv.has_incompatible_buff_unit(parsed_wide, entry["format"]):
                # 单位冲突（如 % 槽误中整数模板）绝不占用 seen_keys，放行后续真实 Buff 槽。
                has_unit_conflict = True
                continue
            seen_keys.add(buff_key)
            if entry.get("sidebar", True):
                matched_boxes.append(box)
            if buff_key not in required_buff_keys:
                continue
            digits_offset = entry.get("digits_roi_offset")
            narrow_reader = None
            if digits_offset:
                digits_roi = hv.compute_offset_roi(box, digits_offset)
                if digits_roi is not None:
                    narrow_reader = lambda r=digits_roi: self._ocr_hud_tokens(  # noqa: E731
                        context, image, r, expected=r"\d+", allow_enlarge=True,
                    )
            resolved = hv.resolve_buff_number_views(wide_views, entry["format"], narrow_reader=narrow_reader)
            if resolved["value"] is not None:
                buffs[buff_key] = int(resolved["value"])
            else:
                # 已命中图标但数值 OCR 失败/冲突时，必须标记 has_errors 置 buffs_complete=False，
                # 防止在屏 Buff 被下游规则误判为 0。
                has_errors = True

        # 槽 0 指针 × Buff 重叠仲裁（IoU >= 0.45）：同槽 Buff 得分逼近/反超时拒判指针并置歧义。
        effective_ignored = ignored_boxes
        if pointer_candidates:
            re_pointer = hv.resolve_pointer_candidates(pointer_candidates, buff_hits=hits)
            if pointer_arbitration_out is not None:
                pointer_arbitration_out.update(re_pointer)
            if re_pointer.get("ambiguous"):
                had_ambiguity = True
                effective_ignored = ()

        # 方案 C 目标级灰区拒判：未命中的必需 Buff 若在未认领槽位最高分落入 [0.85, threshold)，保守置不完整。
        if not had_ambiguity:
            for missed_key in required_buff_keys - seen_keys:
                for entry in templates:
                    if entry["buff_key"] != missed_key or entry.get("auxiliary"):
                        continue
                    unclaimed_scores = [
                        sc for bx, sc in raw_hits_by_entry.get(entry["id"], ())
                        if not any(hv.box_iou(bx, acc_box) >= hv.POINTER_BUFF_OVERLAP_IOU for acc_box in matched_boxes)
                    ]
                    max_raw = max(unclaimed_scores) if unclaimed_scores else None
                    if hv.buff_absence_ambiguous(max_raw, float(entry["threshold"])):
                        had_ambiguity = True
                        break
                if had_ambiguity:
                    break

        buffs_complete = hv.is_buff_sidebar_complete(
            image,
            matched_boxes,
            ambiguous=had_ambiguity,
            has_errors=has_errors or has_unit_conflict,
            ignored_boxes=effective_ignored,
        )
        return buffs, buffs_complete

    def _read_hud_internal_template(self, context: Context, image, entry: dict) -> Optional[int]:
        """按需单次采样内用绿幕模板（double_card_effect / additional_card_uses）；未命中恒返 None。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return None
        hv = self._hud_vision()
        threshold = float(entry["threshold"])
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "template": entry["template"],
                        "roi": list(entry["roi"]),
                        "threshold": threshold,
                        "method": entry["method"],
                        "green_mask": bool(entry.get("green_mask", True)),
                    }
                },
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF内用HUD模板匹配异常({entry['id']}): {exc!r}")
            return None
        raw_hits = getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None)
        if not raw_hits and getattr(reco, "hit", False) and getattr(reco, "best_result", None) is not None:
            raw_hits = [reco.best_result]
        hits = []
        for res in raw_hits or ():
            box = getattr(res, "box", None)
            score = float(getattr(res, "score", 0.0) or 0.0)
            if box and len(box) >= 4 and math.isfinite(score) and score >= threshold:
                hits.append({"box": list(box), "score": score, "definition": entry})
        if not hits:
            return None
        accepted, had_ambiguity = hv.resolve_buff_template_groups(hits, deduplicate_keys=True)
        if had_ambiguity or len(accepted) != 1:
            return None
        box = accepted[0]["box"]
        wide_views: list[list[dict]] = []
        for offset_key in ("roi_offset", "second_roi_offset"):
            offset = entry.get(offset_key)
            if not offset:
                continue
            roi = hv.compute_offset_roi(box, offset)
            if roi is None:
                continue
            wide_views.append(self._ocr_hud_tokens(context, image, roi, allow_enlarge=False))
        resolved = hv.resolve_buff_number_views(wide_views, entry["format"])
        return int(resolved["value"]) if resolved["value"] is not None else None

    def _sample_hud_snapshot(
        self,
        context: Context,
        image,
        required_metrics: Optional[set[str]] = None,
        *,
        pointer_checked: bool = False,
        full_power_checked: bool = False,
        sample_double_card_effect: bool = False,
        sample_additional_card_uses: bool = False,
    ):
        """单帧按需惰性采样 BattleHudSnapshot；未引用任何 HUD/内用指标时 0 额外 OCR/模板调用。"""
        hv = self._hud_vision()
        if required_metrics is not None:
            req = set(required_metrics)
        elif getattr(self, "_hud_required_metrics", None) is not None:
            req = set(self._hud_required_metrics)
        else:
            req = self._required_hud_metrics()

        need_double_card_effect = bool(
            sample_double_card_effect or ("double_card_effect" in req) or ("buff:double_card_effect" in req)
        )
        need_additional_card_uses = bool(sample_additional_card_uses or ("additional_card_uses" in req))

        remaining_turns = self._last_turn_count
        extra_turn = self._pending_extra_turns if self._extra_turn_read_confirmed else None
        pointer_state = hv.normalize_pointer_state(self._active_pointer_state)
        full_power = self._full_power_value
        stamina_max = getattr(self, "_battle_stamina_max", None)

        if not req and not need_double_card_effect and not need_additional_card_uses:
            return hv.BattleHudSnapshot(
                remaining_turns=remaining_turns,
                stamina_max=stamina_max,
                full_power=full_power,
                pointer_state=pointer_state,
                extra_turn=extra_turn,
                buffs={},
                buffs_complete=False,
            )

        req_buffs = {hv.buff_key_from_metric(m) for m in req if hv.is_buff_metric(m)}
        req_buffs.discard(None)

        if (
            self.profession in ("全力", "強気")
            and not pointer_checked
            and pointer_state is None
            and not getattr(self, "_active_pointer_neutral", False)
            and ("pointer_state" in req or bool(req_buffs))
        ):
            raw_pointer = self._read_active_pointer_state(context, image)
            self._active_pointer_state = raw_pointer
            pointer_state = hv.normalize_pointer_state(raw_pointer)

        pointer_box = getattr(self, "_active_pointer_box", None)
        pointer_neutral = bool(getattr(self, "_active_pointer_neutral", False))

        if (
            self.profession in ("全力", "強気")
            and not full_power_checked
            and full_power is None
            and ("full_power" in req or (pointer_neutral and bool(req_buffs)))
        ):
            full_power = self._read_full_power_value(context, image, pointer_box=pointer_box)
            self._full_power_value = full_power

        stamina = None
        if req & {"stamina", "stamina_max", "stamina_pct"}:
            stamina, stamina_max = self._read_hud_stamina(context, image)

        genki = self._read_hud_genki(context, image) if "genki" in req else None

        multiplier_pct = None
        attribute = None
        if req & {"multiplier_pct", "attribute"}:
            multiplier_pct, attribute = self._read_hud_multiplier_and_attribute(
                context,
                image,
                need_multiplier=("multiplier_pct" in req),
                need_attribute=("attribute" in req),
            )

        buffs: dict[str, int] = {}
        buffs_complete = False
        if req_buffs:
            ignored_boxes: tuple = ()
            if self.profession in ("全力", "強気"):
                if pointer_state is not None:
                    ignored_boxes = (pointer_box,) if pointer_box is not None else (hv.POINTER_SLOT_ROI,)
                elif pointer_neutral and pointer_box is not None and full_power is not None:
                    # stance_neutral 经蓄力读数二次确认后，仅将实测 box 写入 ignored_boxes。
                    ignored_boxes = (pointer_box,)
            pointer_arbitration: dict = {}
            buffs, buffs_complete = self._read_hud_buffs(
                context,
                image,
                req_buffs,
                ignored_boxes=ignored_boxes,
                pointer_candidates=getattr(self, "_active_pointer_candidates", None) if self.profession in ("全力", "強気") else None,
                pointer_arbitration_out=pointer_arbitration,
            )
            if pointer_arbitration.get("ambiguous"):
                self._active_pointer_state = None
                self._active_pointer_box = None
                self._active_pointer_neutral = False
                self._active_pointer_result = pointer_arbitration
                self._full_power_value = None
                pointer_state = None
                full_power = None

        double_card_effect = None
        if need_double_card_effect and hv.HUD_INTERNAL_BUFF_TEMPLATES:
            double_card_effect = self._read_hud_internal_template(context, image, hv.HUD_INTERNAL_BUFF_TEMPLATES[0])

        # additional_card_uses 为固定非侧栏徽标（sidebar=False），独立采样，严禁进入侧栏 matched_boxes。
        additional_card_uses = None
        if need_additional_card_uses and hv.HUD_FIXED_BADGE_TEMPLATES:
            additional_card_uses = self._read_hud_internal_template(context, image, hv.HUD_FIXED_BADGE_TEMPLATES[0])

        return hv.BattleHudSnapshot(
            remaining_turns=remaining_turns,
            stamina=stamina,
            stamina_max=stamina_max,
            genki=genki,
            full_power=full_power,
            pointer_state=pointer_state,
            extra_turn=extra_turn,
            multiplier_pct=multiplier_pct,
            attribute=attribute,
            buffs=buffs,
            buffs_complete=buffs_complete,
            additional_card_uses=additional_card_uses,
            double_card_effect=double_card_effect,
        )

    def _play_fallback(self, context: Context, image, results) -> None:
        """兜底出牌：按 fallback 配置跟系统建议或打最高分牌；受组合留卡或使用限制时跳过回合。"""
        suggestions, useless, cards, suggestions_box, best_box = self._get_card_info(results)
        if self.fallback == "suggestion" and suggestions > 0:
            box = suggestions_box
        else:
            box = best_box

        if box and box[2] > 1 and self._in_range(box):
            key, _ = self._identify_card(context, image, box)
            if self._followups is not None and (self._followups.active or not self._followups.ordinary_allowed(key)):
                logger.info('HIF兜底出牌: 候选受组合留卡限制，不单独出牌，跳过回合')
                self._skip_round(context)
                return
            if not self._allowed_by_use_conditions(key):
                logger.info(f"HIF兜底出牌: 候选「{key}」未满足卡牌使用限制，跳过回合")
                self._skip_round(context)
                return
            kind = "系统建议牌" if box is suggestions_box else "最高分牌"
            logger.info(f"HIF兜底出牌: 打出{kind}「{key or '暂未识别'}」")
            self._play_a_card(context, box)
            return

        logger.warning("HIF兜底出牌: 无可用牌，跳过回合")
        self._skip_round(context)

    def _skip_round(self, context: Context) -> None:
        """空过：跳过本回合；组合等待中记录空过前回合，由回合变化确认空过计数。"""
        reason = self._hif_skip_reason or "策略等待"
        turn_before_skip = self._last_turn_count
        self._reset_hif_recognition()
        self._reset_card_hand_stability()
        self._pending_drink_turn_delta = 0
        if turn_before_skip == 1:
            self._turn_end_forced = True
        self._battle_confirmed_skips = getattr(self, "_battle_confirmed_skips", 0) + 1
        logger.info(f"HIF跳过回合: {reason}")
        if self._followups is not None and self._followups.active and turn_before_skip is not None:
            self._followup_skip_turn = turn_before_skip
            self._followup_skip_deadline = self._hif_clock_now() + self.TIME_OUT
        context.run_task("ProduceHIF__ProduceRecognitionSkipRound")
        self._wait_until_playable(context)

    def _play_a_card(self, context: Context, box: list) -> bool:
        """选中并确认打出一张手牌，仅观察到画面转换时返回 True。"""
        played = self._play_hif_card(context, box)
        if played:
            self._pending_drink_turn_delta = 0
            self._battle_confirmed_plays = getattr(self, '_battle_confirmed_plays', 0) + 1
        return played

    MOVE_SWIPE_END_HOLD = 350
    MOVE_BUTTON_TEXT_ROI = [320, 1100, 400, 180]

    def _handle_move_cards(self, context: Context, image=None) -> bool:
        """处理移动/保留技能卡界面：编排按后续候选、全力/強気与绿茶按保留名单、其余找「脚光」。"""
        if image is None:
            image = self._hif_screencap(context)
        reco_detail = context.run_recognition("ProduceHIF__ProduceRecognitionChooseMoveCards", image)
        if not (reco_detail and reco_detail.hit):
            # 出牌后会先经过一两帧非保留页；不能在这里清空来源。
            return False
        drink, self._move_drink_source = self._move_drink_source, None
        try:
            if self._followup_move_targets is not None:
                return self._select_move_cards(context, image, list(self._followup_move_targets), True, "HIF组合检索")
            if drink == self.HOLD_GREEN_TEA or (drink is None and self.profession in ("全力", "強気")):
                source, self._hold_source = drink or self._hold_source or "未知来源", None
                ordered = self.hold_priority_ordered
                label = f"HIF保留({source}，{'按优先级' if ordered else '先找到先保留'})"
                if source == self.HOLD_MULTI_SOURCE:
                    return self._select_move_cards(context, image, self.hold_priority_keys, ordered, label,
                                                   picks=2, multi=True)
                return self._select_move_cards(context, image, self.hold_priority_keys, ordered, label)
            return self._select_move_cards(context, image, [self.MOVE_TARGET_CARD], True, "移动界面")
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF移动界面异常: {e!r}")
            return False

    def _move_name(self, text: Optional[str]) -> str:
        return self._hif_card_name(text).replace("腳", "脚")

    def _select_move_cards(self, context: Context, image, targets: list, ordered: bool, label: str,
                           picks: int = 1, multi: bool = False) -> bool:
        """扫描移动页卡组并选卡后移动。

        ordered=True 时按名单顺序取最靠前的；False 时扫描中先找到的即选，找够即停。
        multi=True（本領発揮）点一次只看详情，再点一次才选中；名单非空但都未找到时点取消。
        """
        keys = []
        for target in targets:
            key = self._move_name(target)
            if key and key not in keys:
                keys.append(key)
        self._move_low_layout = self._move_has_panel(image)
        self._move_offset = 0
        self._move_last_tap = None
        self._move_prev_title = None
        self._move_prev_title_mask = None
        found = {}  # 名单顺位 -> (位置, 标题)；同名只记首次出现

        def on_card(title, location) -> bool:
            rank = keys.index(self._move_name(title)) if self._move_name(title) in keys else None
            if rank is not None and rank not in found:
                found[rank] = (location, title)
                logger.info(f"{label}: 找到名单第{rank + 1}位「{title}」")
            if not ordered:
                return len(found) >= picks
            return all(rank in found for rank in range(min(picks, len(keys))))

        if keys:
            logger.info(f"{label}: 名单={keys}，扫描卡组")
            if not self._scan_move_cards(context, on_card, label):
                return False
        chosen = [found[rank] for rank in (sorted(found) if ordered else found)][:picks]
        if not chosen:
            if multi and keys:
                logger.info(f"{label}: 名单卡都未找到 → 点取消 @ {self.HOLD_CANCEL_POS}")
                if not self._click_running(context, *self.HOLD_CANCEL_POS, delay=0.8):
                    return False
                return True
            first = (0, (self.MOVE_COLUMN_X[0], self._move_row0_y()))
            logger.info(f"{label}: {'名单为空' if not keys else '名单卡都未找到'} → 选首格")
            pos = self._move_ensure_visible(context, first)
            if pos is None:
                return False
            self._move_tap(context, pos, first)
            if multi:
                self._move_tap(context, pos, first)
            if not self._wait_running(context, 0.8):
                return False
            return self._submit_move(context, label)
        for location, title in chosen:
            pos = self._move_ensure_visible(context, location)
            if pos is None:
                logger.warning(f"{label}: 无法把「{title}」滚回可点范围，不移动")
                return False
            if self._move_last_tap != location or location[0] != self._move_offset:
                self._move_prev_title = None
                self._move_prev_title_mask = None
                self._move_tap(context, pos, location)
                read = self._read_move_title_stable(context)
                if self._move_name(read) != self._move_name(title):
                    logger.warning(f"{label}: 再次点选后卡名不符=[{read}]，期望「{title}」，不移动")
                    return False
            if multi:
                self._move_tap(context, pos, None)
                if not self._wait_running(context, 0.8):
                    return False
            logger.info(f"{label}: 选择「{title}」")
        if not multi and not self._wait_for_move_enabled(context):
            return False
        required = len(chosen) if multi else 1
        if required >= 2 and not self._confirm_hold_selection_count(context, label, required=required):
            return False
        self._move_submit_required = required
        try:
            return self._submit_move(context, label)
        finally:
            self._move_submit_required = 1

    def _submit_move(self, context: Context, label: str, *, required_count: int = 1) -> bool:
        """点「移動」并确认离开移动页；多卡保留在计数可解析时须双帧达标，仅在页与按钮均可见时补点。"""
        if required_count >= 2 and not self._confirm_hold_selection_count(context, label, required=required_count):
            return False
        retry_required = max(required_count, int(getattr(self, "_move_submit_required", 1) or 1))
        for attempt in range(1, self.MOVE_SUBMIT_ATTEMPTS + 1):
            if attempt > 1:
                if retry_required >= 2 and not self._confirm_hold_selection_count(
                    context, label, required=retry_required
                ):
                    return False
                logger.warning(f"{label}: 点击「移動」后仍停留在移动页，第{attempt}次点击")
            context.run_task("ProduceHIF__ProduceMoveCards")
            deadline = self._hif_clock_now() + self.MOVE_SUBMIT_CONFIRM_TIMEOUT
            image = None
            while self._hif_clock_now() < deadline:
                if not self._wait_running(context, self.MOVE_SUBMIT_POLL):
                    return False
                image = self._hif_screencap(context)
                page = context.run_recognition("ProduceHIF__ProduceRecognitionChooseMoveCards", image)
                if not (page and page.hit):
                    return True
            button = context.run_recognition("ProduceHIF__ProduceMoveCards", image) if image is not None else None
            if not (button and button.hit):
                logger.warning(f"{label}: 仍停留在移动页但「移動」按钮不可用，不再点击")
                return False
        logger.warning(f"{label}: 点击「移動」{self.MOVE_SUBMIT_ATTEMPTS}次后仍停留在移动页")
        return False

    def _move_button_ocr_roi(self, button_reco) -> list[int]:
        if not (button_reco and getattr(button_reco, "hit", False)):
            return list(self.MOVE_BUTTON_TEXT_ROI)
        box = getattr(button_reco, "box", None)
        if not box:
            best = getattr(button_reco, "best_result", None)
            box = getattr(best, "box", None) if best is not None else None
        if isinstance(box, (list, tuple)) and len(box) >= 4:
            try:
                bx, by, bw, bh = (int(v) for v in box[:4])
                if bw > 0 and bh > 0:
                    left = max(0, bx - 10)
                    top = max(1100, by - 8)
                    right = min(720, bx + bw + 10)
                    bottom = min(1280, by + bh + 28)
                    if right > left and bottom > top:
                        return [left, top, right - left, bottom - top]
            except (TypeError, ValueError):
                pass
        return list(self.MOVE_BUTTON_TEXT_ROI)

    @staticmethod
    def _extract_move_reco_text(reco) -> Optional[str]:
        if not (reco and getattr(reco, "hit", False)):
            return None
        items = getattr(reco, "filtered_results", None)
        if items:
            positioned = []
            for idx, item in enumerate(items):
                text = str(getattr(item, "text", "") or "").strip()
                if not text:
                    continue
                box = getattr(item, "box", None)
                if isinstance(box, (list, tuple)) and len(box) >= 2:
                    try:
                        positioned.append((int(box[1]), int(box[0]), idx, text))
                        continue
                    except (TypeError, ValueError):
                        pass
                positioned.append((0, idx, idx, text))
            if positioned:
                positioned.sort(key=lambda row: (row[0], row[1], row[2]))
                lines: list[list[tuple[int, int, int, str]]] = []
                for row in positioned:
                    if lines and abs(row[0] - lines[-1][0][0]) <= 18:
                        lines[-1].append(row)
                    else:
                        lines.append([row])
                return " ".join(row[3] for line in lines for row in sorted(line, key=lambda r: (r[1], r[2])))
        best = getattr(reco, "best_result", None)
        best_text = str(getattr(best, "text", "") or "").strip() if best is not None else ""
        if best_text:
            return best_text
        direct = str(getattr(reco, "text", "") or "").strip()
        return direct or None

    def _read_move_button_text(self, context: Context, image, button_reco=None) -> Optional[str]:
        """读取移动/保留确认按钮文本；兼容带文本的测试桩与实机 OCR 覆盖节点。"""
        direct = self._extract_move_reco_text(button_reco)
        if direct:
            return direct
        roi = self._move_button_ocr_roi(button_reco)
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": roi,
                        "expected": self.MOVE_OCR_ALL,
                    }
                },
            )
        except TypeError as exc:
            if "pipeline_override" not in str(exc):
                raise
            return None
        return self._extract_move_reco_text(reco)

    def _confirm_hold_selection_count(self, context: Context, label: str, *, required: int = 2) -> bool:
        """多卡保留提交前计数确认：可解析出 n/m 时须连续两帧满足 required/required；纯文案按钮沿用双帧激活。"""
        if required < 2:
            return True
        bv = self._battle_vision()
        deadline = self._hif_clock_now() + self.MOVE_ENABLED_TIMEOUT
        prev_count_text: Optional[str] = None
        saw_count = False
        plain_enabled = 0
        frames_read = 0
        while self._hif_clock_now() < deadline:
            if common._hif_stopping(context):
                return False
            try:
                image = self._hif_screencap(context)
            except AttributeError:
                return frames_read == 0
            except StopIteration:
                break
            frames_read += 1
            if image is None:
                prev_count_text = None
                plain_enabled = 0
                if not self._wait_running(context, self.MOVE_ENABLED_POLL):
                    return False
                continue
            button = context.run_recognition("ProduceHIF__ProduceMoveCards", image)
            button_hit = bool(button and button.hit)
            ocr_failed = False
            try:
                text = self._read_move_button_text(context, image, button)
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(f"{label}: 保留按钮计数OCR异常 {exc!r}")
                text = None
                ocr_failed = True
            parsed = bv.parse_hold_selection_count(text) if text else None
            if parsed is not None:
                saw_count = True
                plain_enabled = 0
                if button_hit:
                    if prev_count_text is not None and bv.is_hold_count_satisfied(
                        prev_count_text, text, required=required
                    ):
                        return True
                    prev_count_text = text
                else:
                    prev_count_text = None
            else:
                prev_count_text = None
                if not saw_count and not ocr_failed and button_hit:
                    plain_enabled += 1
                    if plain_enabled >= self.MOVE_ENABLED_STABLE_COUNT:
                        return True
                else:
                    plain_enabled = 0
            if not self._wait_running(context, self.MOVE_ENABLED_POLL):
                return False
        if saw_count:
            logger.warning(f"{label}: 保留按钮计数未连续两帧达标({required}/{required})，拒绝提前提交")
        else:
            logger.warning(f"{label}: 点选后保留按钮未稳定可用，不执行提交")
        return False

    def _move_tap(self, context: Context, pos, location) -> None:
        if self._click_running(context, *pos):
            self._move_last_tap = location

    def _move_row0_y(self) -> int:
        return self.MOVE_ROW0_Y if getattr(self, "_move_low_layout", True) else self.MOVE_HIGH_ROW0_Y

    def _move_row_click_range(self) -> tuple[int, int]:
        return self.MOVE_ROW_CLICK_RANGE if getattr(self, "_move_low_layout", True) else self.MOVE_HIGH_ROW_CLICK_RANGE

    def _move_list_view(self) -> tuple[int, int, int, int]:
        return self.MOVE_LIST_VIEW if getattr(self, "_move_low_layout", True) else self.MOVE_HIGH_LIST_VIEW

    def _move_has_panel(self, image) -> bool:
        """探测带 y=440..476 为浅灰空详情板时首行在 y≈569，否则（详情板止于 y≈383）首行在 y≈457；两者均可滚动。"""
        if getattr(image, "shape", None) != (1280, 720, 3):
            return True
        x0, y0, x1, y1 = self.MOVE_PANEL_PROBE
        band = image[y0:y1, x0:x1]
        return float(band.mean()) >= 200 and float(band.std()) <= 6

    @classmethod
    def _move_title_ink_mask(cls, image):
        """720p 移动页标题区暗字墨水二值掩码（B,G,R<130）；非720p、纯色或像素不足时返回 None。"""
        bv = cls._battle_vision()
        if not bv._is_bgr_image(image) or getattr(image, "shape", ())[:2] != (1280, 720):
            return None
        crop = bv._crop_bgr(image, cls.HIF_MOVE_NAME_ROI)
        if crop is None:
            return None
        mask = (
            (crop[:, :, 0] < cls.MOVE_TITLE_INK_THRESHOLD)
            & (crop[:, :, 1] < cls.MOVE_TITLE_INK_THRESHOLD)
            & (crop[:, :, 2] < cls.MOVE_TITLE_INK_THRESHOLD)
        )
        ink_pixels = int(mask.sum())
        if ink_pixels < cls.MOVE_TITLE_INK_MIN_PIXELS or ink_pixels > int(mask.size * cls.MOVE_TITLE_INK_MAX_RATIO):
            return None
        return mask

    @staticmethod
    def _move_title_mask_iou(mask_a, mask_b) -> float:
        if mask_a is None or mask_b is None or getattr(mask_a, "shape", None) != getattr(mask_b, "shape", None):
            return 0.0
        union = int((mask_a | mask_b).sum())
        if union <= 0:
            return 0.0
        return float((mask_a & mask_b).sum()) / float(union)

    def _read_move_title_stable(self, context: Context) -> Optional[str]:
        """点卡后等标题连续读到相同卡名；第2帧暗字墨水掩码高IoU且异于上一卡时复用首帧OCR。"""
        prev_title = getattr(self, "_move_prev_title", None)
        prev_norm = self._move_name(prev_title) if prev_title else ""
        prev_mask = getattr(self, "_move_prev_title_mask", None)
        deadline = self._hif_clock_now() + self.MOVE_NAME_TIMEOUT
        last, last_mask, count = None, None, 0
        while self._hif_clock_now() < deadline and not context.tasker.stopping:
            if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                break
            image = self._hif_screencap(context)
            cur_mask = self._move_title_ink_mask(image)
            can_reuse = (
                cur_mask is not None
                and last_mask is not None
                and bool(last)
                and (not prev_norm or self._move_name(last) != prev_norm)
                and self._move_title_mask_iou(cur_mask, last_mask) >= self.MOVE_TITLE_SAME_IOU
                and (
                    prev_mask is None
                    or self._move_title_mask_iou(cur_mask, prev_mask) < self.MOVE_TITLE_PREV_MAX_IOU
                )
            )
            title = last if can_reuse else self._read_hif_move_card_title(context, image)
            if title and title == last:
                count += 1
                if cur_mask is not None:
                    last_mask = cur_mask
            else:
                last = title
                last_mask = cur_mask if title else None
                count = 1 if title else 0
            if count >= self.MOVE_NAME_STABLE_COUNT:
                break
        self._move_prev_title_mask = last_mask if last else None
        return last

    @classmethod
    def _move_cell_selected(cls, image, pos) -> Optional[bool]:
        """卡格四角是否有橙色选中框；截图不可用时返回 None。"""
        if cv2 is None or not hasattr(cv2, "cvtColor") or getattr(image, "shape", None) != (1280, 720, 3):
            return None
        x, y = pos
        c, h = cls.MOVE_FRAME_CORNER, cls.MOVE_FRAME_PATCH
        corners = 0
        for dx in (-c, c):
            for dy in (-c, c):
                patch = cv2.cvtColor(image[y + dy - h:y + dy + h, x + dx - h:x + dx + h], cv2.COLOR_BGR2HSV)
                orange = (patch[..., 0] >= 5) & (patch[..., 0] <= 22) & (patch[..., 1] >= 150) & (patch[..., 2] >= 200)
                corners += int(orange.sum()) > 15
        return corners >= cls.MOVE_FRAME_MIN_CORNERS

    def _move_cell_has_square_outline(self, image, pos, *, anchors=None) -> bool:
        """真实 ndarray 帧上同行存在其他已确认卡格时，用 square_outline_boxes 核验目标格物理四边梯度。"""
        bv = self._battle_vision()
        if not bv._is_bgr_image(image):
            return False
        x, y = int(pos[0]), int(pos[1])
        box_size = int(getattr(bv, "SQUARE_GRID_BOX_SIZE", 132))
        half = box_size // 2
        col_tol = max(16.0, box_size * 0.25)
        row_tol = max(16.0, box_size * 0.25)

        anchor_boxes: list[list[int]] = []
        for item in anchors or ():
            if isinstance(item, (tuple, list)) and len(item) == 2:
                ax, ay = int(item[0]), int(item[1])
                if abs(ax - x) > col_tol and abs(ay - y) <= half:
                    anchor_boxes.append([int(round(ax - box_size / 2.0)), int(round(ay - box_size / 2.0)), box_size, box_size])
            elif isinstance(item, (tuple, list)) and len(item) >= 4:
                ax, ay, aw, ah = (int(v) for v in item[:4])
                if aw > 0 and ah > 0 and abs((ax + aw * 0.5) - x) > col_tol and abs((ay + ah * 0.5) - y) <= half:
                    anchor_boxes.append([ax, ay, aw, ah])

        if anchor_boxes:
            recovered = bv.square_outline_boxes(image, anchor_boxes, col_xs=self.MOVE_COLUMN_X)
            return any(
                abs((bx + bw * 0.5) - x) <= col_tol and abs((by + bh * 0.5) - y) <= row_tol
                for bx, by, bw, bh in recovered
            )

        # 同行尚未扫到其他列（常见最左列 MOVE_COLUMN_X[0]）：仅当同行存在其他物理卡格且本槽四边达标才补回。
        row_boxes = bv.square_outline_boxes(image, [y], col_xs=self.MOVE_COLUMN_X)
        has_self = False
        has_other = False
        for bx, by, bw, bh in row_boxes:
            bcx = bx + bw * 0.5
            bcy = by + bh * 0.5
            if abs(bcy - y) > row_tol:
                continue
            if abs(bcx - x) <= col_tol:
                has_self = True
            else:
                has_other = True
        return has_self and has_other

    def _safe_move_list_image(self, context: Context):
        try:
            return self._move_list_image(context)
        except (AttributeError, StopIteration):
            return None

    def _move_cell_empty(self, context: Context, pos) -> bool:
        """点格后选中框不在该格即为空位；真实帧经四边轮廓复核非空时不判空，截图不可用时不判空。"""
        image = self._move_list_image(context)
        self._move_last_cell_image = image
        if self._move_cell_selected(image, pos) is not False:
            return False
        if self._move_cell_has_square_outline(image, pos, anchors=getattr(self, "_move_row_confirmed", None)):
            return False
        return True

    def _scan_move_cards(self, context: Context, on_card, label: str) -> bool:
        """逐格点卡读标题，交给 on_card(标题, 位置)；返回 True 时停止。被停止任务时返回 False。"""
        previous = []

        def scan(location, pos, row_confirmed=None) -> Optional[bool]:
            if context.tasker.stopping:
                return None
            self._move_tap(context, pos, location)
            title = self._read_move_title_stable(context)
            # 卡组按行排满，末行空位之后不会再有卡；不再下滑防背景动画干扰位移测算。
            if title and previous and title == previous[-1]:
                self._move_row_confirmed = row_confirmed
                self._move_last_cell_image = None
                is_empty = self._move_cell_empty(context, pos)
                if is_empty and self._move_last_cell_image is None:
                    image = self._safe_move_list_image(context)
                    if image is not None and self._move_cell_has_square_outline(image, pos, anchors=row_confirmed):
                        is_empty = False
                if is_empty:
                    logger.debug(f"{label}: 偏移{location[0]} {pos} 为空位，卡组已到底")
                    return True
            previous.append(title)
            self._move_prev_title = title
            if title and row_confirmed is not None:
                row_confirmed.append(pos)
            logger.debug(f"{label}: 偏移{location[0]} {pos} 卡名=[{title or '未读到'}]")
            return bool(title) and on_card(title, location)

        scanned = set()
        self._move_row_confirmed = None
        self._move_last_cell_image = None
        try:
            for _ in range(self.MOVE_MAX_SCROLLS + 1):
                for row, y in self._move_visible_rows():
                    if row in scanned:
                        continue
                    scanned.add(row)
                    row_confirmed: list[tuple[int, int]] = []
                    for x in self.MOVE_COLUMN_X:
                        result = scan((self._move_offset, (x, y)), (x, y), row_confirmed)
                        if result is None:
                            return False
                        if result:
                            return True
                delta = self._move_scroll(context, 1)
                if not delta:
                    break
        finally:
            self._move_row_confirmed = None
            self._move_last_cell_image = None
        return True

    def _move_visible_rows(self) -> list:
        low, high = self._move_row_click_range()
        row0_y = self._move_row0_y()
        rows = []
        for row in range(self.MOVE_MAX_ROWS):
            y = row0_y + row * self.MOVE_ROW_PITCH - self._move_offset
            if low <= y <= high:
                rows.append((row, y))
        return rows

    def _move_list_image(self, context: Context):
        image = self._hif_screencap(context)
        return image if getattr(image, "shape", None) == (1280, 720, 3) else None

    def _move_settled_image(self, context: Context):
        deadline = self._hif_clock_now() + self.MOVE_SCROLL_SETTLE_TIMEOUT
        list_view = self._move_list_view()
        last = None
        while self._hif_clock_now() < deadline:
            if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                return None
            image = self._move_list_image(context)
            if image is None:
                return None
            if last is not None and common._hif_list_still(last, image, list_view):
                return image
            last = image
        return last

    def _move_swipe(self, context: Context, direction: int) -> bool:
        start, end = self.MOVE_SWIPE_SPAN if direction > 0 else self.MOVE_SWIPE_SPAN[::-1]
        return common.swipe_running(
            context,
            self.MOVE_SWIPE_X,
            start,
            self.MOVE_SWIPE_X,
            end,
            self.MOVE_SWIPE_DURATION,
            end_hold=self.MOVE_SWIPE_END_HOLD,
        )

    def _move_scroll(self, context: Context, direction: int) -> Optional[int]:
        """direction=1 看下方、-1 回上方；返回实测位移，0 表示到头，None 表示无法确认（已尝试回到顶部）。"""
        if self._move_offset is None or context.tasker.stopping:
            return None
        before = self._move_list_image(context)
        if before is None or not self._move_swipe(context, direction):
            return None
        self._move_last_tap = None
        after = self._move_settled_image(context)
        delta = common._hif_list_scroll_shift(before, after, direction, self._move_list_view())
        if delta is None:
            logger.warning("HIF移动界面: 无法确认卡组滚动位移，回到顶部重新定位")
            self._move_recover_top(context)
            return None
        self._move_offset = 0 if delta == 0 and direction < 0 else self._move_offset + delta
        logger.debug(f"HIF移动界面: 卡组{'下' if direction > 0 else '上'}滑，实测位移={delta}，当前偏移={self._move_offset}")
        return delta

    def _move_recover_top(self, context: Context) -> None:
        """位移无法确认时上滑到列表不再移动，以顶部为基准；仍无法确认时不再按坐标点卡。"""
        list_view = self._move_list_view()
        for _ in range(self.MOVE_MAX_SCROLLS + 2):
            before = self._move_list_image(context)
            if before is None or context.tasker.stopping or not self._move_swipe(context, -1):
                break
            after = self._move_settled_image(context)
            if after is not None and common._hif_list_still(before, after, list_view):
                self._move_offset = 0
                return
        self._move_offset = None

    def _move_ensure_visible(self, context: Context, location) -> Optional[tuple]:
        """把扫描时记下的卡格滚回可点范围，返回当前坐标；无法确认时返回 None。"""
        offset, (x, y) = location
        low, high = self._move_row_click_range()
        for _ in range(self.MOVE_MAX_SCROLLS + 1):
            if self._move_offset is None:
                return None
            current = y + offset - self._move_offset
            if offset == self._move_offset or (low <= current <= high):
                return x, current
            if not self._move_scroll(context, 1 if current > high else -1):
                if self._move_offset is not None and offset == self._move_offset:
                    return x, y
                return None
        return None

    def _wait_for_move_enabled(self, context: Context) -> bool:
        """等待「移动」按钮连续可用，确认点选已生效。"""
        deadline = self._hif_clock_now() + self.MOVE_ENABLED_TIMEOUT
        stable_count = 0
        while self._hif_clock_now() < deadline:
            if common._hif_stopping(context):
                return False
            image = self._hif_screencap(context)
            reco = context.run_recognition("ProduceHIF__ProduceMoveCards", image)
            if reco and reco.hit:
                stable_count += 1
                if stable_count >= self.MOVE_ENABLED_STABLE_COUNT:
                    return True
            else:
                stable_count = 0
            if not self._wait_running(context, self.MOVE_ENABLED_POLL):
                return False
        logger.warning("HIF移动界面: 点选后移动按钮未稳定可用，不执行移动")
        return False

    def _read_hif_move_card_title(self, context: Context, image) -> Optional[str]:
        """只读取 HIF 移动页标题；非目标卡也返回卡名，None 仅表示未读到。"""
        try:
            left, top, width, height = self.HIF_MOVE_NAME_ROI
            # 只把标题裁图交给 OCR；不回退到宽详情区识别效果文字。
            title_image = image[top:top + height, left:left + width].copy()
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", title_image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": [0, 0, width, height],
                        "expected": self.MOVE_OCR_ALL,
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF移动界面: 标题OCR异常 {e!r}")
            return None
        if not (reco and reco.hit and reco.filtered_results):
            return None
        # 逐帧读名不写日志；调用方在读稳后记录卡名。
        text = "".join(r.text or "" for r in sorted(reco.filtered_results, key=lambda r: r.box[0]))
        return text if text.strip() else None

    def _match_move_card_name(self, context: Context, image) -> Optional[str]:
        """识别移动页是否为脚光；完整匹配标题，不使用效果或相似度兜底。"""
        text = self._read_hif_move_card_title(context, image)
        return self.MOVE_TARGET_CARD if self._is_move_target(text) else None

    def _is_move_target(self, title: Optional[str]) -> bool:
        return self._hif_card_name(title).replace("腳", "脚") == self.MOVE_TARGET_CARD

    BATTLE_END_ROI = [180, 1030, 400, 180]
    TURN_COUNT_BALANCED_ROI = [24, 61, 76, 60]
    MAX_EXTRA_ROLLOVER = 5

    @staticmethod
    def _is_battle_end(context: Context, image=None, consecutive: list = None) -> bool:
        """反向判定战斗结束：结算页「次へ」模板在跨帧 consecutive 计数中连续命中达标才返回 True。"""
        if image is None:
            fn = common._hif_nonbattle_screencap
            try:
                image = fn(context, max_retry_seconds=300.0)
            except TypeError as exc:
                if "max_retry_seconds" not in str(exc):
                    raise
                image = fn(context)

        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionBattleEnd",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionBattleEnd": {
                        "recognition": "TemplateMatch",
                        "template": "hif/produce/hif_result_next.png",
                        "roi": BattleRecognitionMixin.BATTLE_END_ROI,
                        "threshold": 0.7,
                    }
                },
            )
        except TypeError as exc:
            if "pipeline_override" not in str(exc):
                raise
            reco = context.run_recognition("ProduceHIF__ProduceRecognitionBattleEnd", image)
        _score = 0.0
        best_result = getattr(reco, "best_result", None) if reco else None
        if best_result is not None:
            _score = getattr(best_result, "scoring", None)
            if _score is None:
                _score = getattr(best_result, "score", 0.0) or 0.0
            _score = _score or 0.0
        hit = bool(reco and reco.hit)

        # 连续计数：consecutive 为 [n] 形式传入；用尾部计数避免误退出
        need = BattleRecognitionMixin.BATTLE_END_STABLE
        if consecutive is None:
            consecutive = [0]
        if hit:
            consecutive[0] += 1
        else:
            consecutive[0] = 0
        # 只在连续命中达标时记一行；战斗期间每帧 miss 与单帧命中都不记录。
        if hit and consecutive[0] == need:
            logger.info(f"HIF战斗: 结算次へ连续{need}帧命中(score={_score:.3f})，判定战斗结束")
        return consecutive[0] >= need

    def _skip_battle_end_animation(self, context: Context, image) -> None:
        """最后一回合明确无待兑现额外回合且 HUD 稳定消失后，点击可跳过的结算过场。"""
        if self._last_turn_count != 1:
            return
        # 退出战斗的联网阶段可出现通信错误；不重启出牌动作或清空战斗状态。
        if common._hif_retry_network(context, image):
            self._battle_transition_misses = 0
            return
        if not (
            self._extra_turn_read_confirmed
            and self._pending_extra_turns == 0
            and not self._extra_rollover_reserve
        ):
            self._battle_transition_misses = 0
            return
        # 出牌效果与分数结算期间点击无效，可跳过的过场稍后才开始；配额需覆盖整段过场。
        if self._battle_transition_taps >= self.BATTLE_TRANSITION_MAX_TAPS:
            return
        title = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore",
            image,
            pipeline_override={
                "ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR",
                    "expected": "残りターン",
                    "roi": [0, 0, 150, 45],
                }
            },
        )
        self._battle_transition_misses = 0 if title and title.hit else self._battle_transition_misses + 1
        now = time.monotonic()
        if self._battle_transition_misses < 3 or now - self._last_battle_transition_tap < 2:
            return
        self._battle_transition_misses = 0
        self._battle_transition_taps += 1
        self._last_battle_transition_tap = now
        msg = f"HIF最后一回合过场: 战斗HUD已消失，点击跳过 ({self._battle_transition_taps}/{self.BATTLE_TRANSITION_MAX_TAPS})"
        (logger.info if self._battle_transition_taps == 1 else logger.debug)(msg)
        self._click_running(context, 360, 640)

    @classmethod
    def _looks_like_turn_seven(cls, image) -> bool:
        """OCR 返回 1 时按白色笔画上宽下窄形态复核是否实为 7。"""
        if cv2 is None or image is None:
            return False
        x, y, w, h = cls.TURN_COUNT_ROI
        region = image[y:y + h, x:x + w]
        if region.size == 0:
            return False
        white = cv2.inRange(region, np.array([205, 205, 205]), np.array([255, 255, 255]))
        count, labels, stats, _ = cv2.connectedComponentsWithStats(white)
        components = []
        for index in range(1, count):
            left, top, width, height, area = (int(value) for value in stats[index])
            if area >= 40 and height >= 18:
                components.append((area, index, left, top, width, height))
        if not components:
            return False
        _, index, left, top, width, height = max(components)
        component = labels == index
        band = max(1, height // 4)
        top_pixels = int(component[top:top + band, left:left + width].sum())
        bottom_pixels = int(component[top + height - band:top + height, left:left + width].sum())
        return top_pixels > bottom_pixels * 1.35

    @classmethod
    def _parse_extra_turn_reco(cls, reco, *, min_score: float = 0.0) -> Optional[int]:
        if not (reco and getattr(reco, "hit", False) and getattr(reco, "filtered_results", None)):
            return None
        results = sorted(
            reco.filtered_results,
            key=lambda r: r.box[0] if getattr(r, "box", None) else 0,
        )
        if min_score > 0.0:
            for item in results:
                score = getattr(item, "score", getattr(item, "confidence", None))
                if score is not None and not isinstance(score, bool):
                    try:
                        score_val = float(score)
                    except (TypeError, ValueError):
                        return None
                    if not math.isfinite(score_val) or score_val < min_score:
                        return None
        text = "".join(r.text or "" for r in results)
        match = re.fullmatch(r"\s*\+\s*([1-9]\d?)\s*", unicodedata.normalize("NFKC", text))
        return int(match.group(1)) if match else None

    @classmethod
    def _read_extra_turn_count(cls, context: Context, image) -> Optional[int]:
        """双阈值三态读取尚未转入倒计时的 +N：整框失配/低置信时走蓝墨紧裁 only_rec=True 补读。"""
        bv = cls._battle_vision()
        state = bv.extra_turn_badge_state(image, roi=cls.EXTRA_TURN_ROI)
        if state == "absent":
            return 0
        if state != "present":
            return None
        try:
            reco = context.run_recognition(
                'ProduceHIF__ProduceExtraTurnNumber', image,
                pipeline_override={'ProduceHIF__ProduceExtraTurnNumber': {
                    'recognition': 'OCR', 'roi': cls.EXTRA_TURN_ROI,
                    'expected': r'[+＋0-9０-９]+', 'only_rec': False, 'threshold': cls.EXTRA_TURN_MIN_SCORE,
                }},
            )
            value = cls._parse_extra_turn_reco(reco, min_score=cls.EXTRA_TURN_MIN_SCORE)
            if value is not None:
                return value
            tight_roi = bv.extra_turn_blue_tight_roi(image, roi=cls.EXTRA_TURN_ROI)
            if tight_roi is None:
                return None
            retry = context.run_recognition(
                'ProduceHIF__ProduceExtraTurnNumber', image,
                pipeline_override={'ProduceHIF__ProduceExtraTurnNumber': {
                    'recognition': 'OCR', 'roi': tight_roi,
                    'expected': r'[+＋0-9０-９]+', 'only_rec': True, 'threshold': cls.EXTRA_TURN_TIGHT_MIN_SCORE,
                }},
            )
            return cls._parse_extra_turn_reco(retry, min_score=cls.EXTRA_TURN_TIGHT_MIN_SCORE)
        except Exception as error:
            logger.debug(f'HIF额外回合标记未确认: {error!r}')
            return None

    def _read_turn_count(self, context: Context, image) -> Optional[int]:
        """读左上角「残りターン」环中心剩余回合数：严格单调/初星湯显式额度与零漏洞额外回合转入。"""
        self._extra_turn_transition = False
        rollover_seen = self._extra_rollover_seen
        self._extra_rollover_seen = None
        extra = self._read_extra_turn_count(context, image)
        self._extra_turn_ever_checked = True
        known_reserve = self._extra_rollover_reserve
        if known_reserve is None and isinstance(self._pending_extra_turns, int) and self._pending_extra_turns > 0:
            known_reserve = self._pending_extra_turns
        forced_end = bool(getattr(self, "_turn_end_forced", False))
        self._extra_turn_raw = extra
        self._pending_extra_turns = extra
        if extra is not None and extra > 0:
            self._extra_rollover_reserve = extra
            self._extra_turn_read_confirmed = True
        elif extra is None:
            # 遇闪白/半遮挡返回 None 时绝不抹除已确认的 +N 储备记忆（根治新坑 H）。
            if known_reserve is not None and known_reserve > 0:
                self._extra_rollover_reserve = known_reserve
            self._extra_turn_read_confirmed = False
        else:
            if self._last_turn_count == 1 and ((known_reserve is not None and known_reserve > 0) or forced_end):
                if known_reserve is not None and known_reserve > 0:
                    self._extra_rollover_reserve = known_reserve
                self._extra_turn_read_confirmed = False
            else:
                self._extra_rollover_reserve = None
                self._extra_turn_read_confirmed = True

        try:
            # 固定数字区已经定位；省去文字检测，避免4被裁成窄框后识别成X。
            primary = {"recognition": "OCR", "expected": r"^[1-9]\d?$", "roi": self.TURN_COUNT_ROI,
                       "only_rec": True, "threshold": 0.9}
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": primary
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF读残りターン环异常: {e!r}")
            return None
        if not (reco and reco.hit and reco.filtered_results):
            # 主读法失败后，用另一种 OCR 裁剪方式补读；不沿用旧回合数猜测。
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore", image,
                    pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": self.TURN_COUNT_ROI,
                        "expected": r"^[1-9]\d?$", "only_rec": False, "threshold": 0.3,
                    }},
                )
            except Exception as e:  # pylint: disable=broad-except
                logger.warning(f"HIF剩余回合OCR复核异常: {e!r}")
                return None
            if not (reco and reco.hit and reco.filtered_results):
                bv = self._battle_vision()
                if bv._is_bgr_image(image):
                    # 贴边数字在窄框漏读时，依次补扫宽框、上游第三平衡框，最后走 3× 放大。
                    for label, roi in (
                        ("宽框", self.TURN_COUNT_WIDE_ROI),
                        ("平衡框", self.TURN_COUNT_BALANCED_ROI),
                    ):
                        try:
                            reco = context.run_recognition(
                                "ProduceHIF__ProduceRecognitionScore", image,
                                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                                    "recognition": "OCR", "roi": roi,
                                    "expected": r"^[1-9]\d?$", "only_rec": False, "threshold": 0.3,
                                }},
                            )
                        except Exception as e:  # pylint: disable=broad-except
                            logger.warning(f"HIF剩余回合OCR{label}复核异常: {e!r}")
                            return None
                        if reco and reco.hit and reco.filtered_results:
                            logger.info(f"HIF剩余回合OCR{label}补读: {[result.text for result in reco.filtered_results]}")
                            break
                if not (reco and reco.hit and reco.filtered_results):
                    # 常规与扩展框均未读出时，对小号描边数字做 3× 放大补读；仍受 1/7 纠错与单步约束。
                    enlarged = bv.enlarge_roi_crop(image, self.TURN_COUNT_ROI, scale=3)
                    if enlarged is None:
                        return None
                    tile, tile_roi = enlarged
                    try:
                        reco = context.run_recognition(
                            "ProduceHIF__ProduceRecognitionScore", tile,
                            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                                "recognition": "OCR", "roi": tile_roi,
                                "expected": r"^[1-9]\d?$", "only_rec": False, "threshold": 0.5,
                            }},
                        )
                    except Exception as e:  # pylint: disable=broad-except
                        logger.warning(f"HIF剩余回合OCR 3×放大复核异常: {e!r}")
                        return None
                    if not (reco and reco.hit and reco.filtered_results):
                        return None
                    logger.info(f"HIF剩余回合OCR 3×放大补读: {[result.text for result in reco.filtered_results]}")
            else:
                logger.info(f"HIF剩余回合OCR复核: 直接读取为空，文字检测补读={[result.text for result in reco.filtered_results]}")
        candidates = []
        digit_parts = []
        results = sorted(
            reco.filtered_results,
            key=lambda result: result.box[0] if getattr(result, "box", None) else 0,
        )
        for result in results:
            text = result.text or ""
            candidates.extend(int(m.group(0)) for m in re.finditer(r"\d{1,2}", text))
            digit_parts.extend(re.findall(r"\d", text))
        # OCR 偶尔把12/11拆成两个结果；按水平顺序拼回完整两位数。
        if len(digit_parts) == 2:
            candidates.append(int("".join(digit_parts)))
        candidates = [turn for turn in candidates if turn >= 1]
        if not candidates:
            return None

        if set(candidates) == {1} and self._looks_like_turn_seven(image):
            logger.info("HIF剩余回合OCR纠错: OCR=1，白色笔画顶部宽、底部窄 → 7")
            candidates = [7]

        previous = self._last_turn_count
        if previous is None:
            # 若 OCR 将两位数拆成多个候选，首次读取优先采用较大的完整数值。
            turn = max(candidates)
            self._last_turn_count = turn
            self._extra_rollover_seen = None
            self._turn_end_forced = False
            return turn

        drink_delta = max(0, int(getattr(self, "_pending_drink_turn_delta", 0) or 0))
        if drink_delta > 0:
            boosted = [c for c in candidates if previous < c <= previous + drink_delta]
            if boosted:
                target = max(boosted)
                if target - previous >= 2 and rollover_seen != target:
                    self._extra_rollover_seen = target
                    return None
                self._pending_drink_turn_delta = 0
                self._turn_epoch = int(getattr(self, "_turn_epoch", 0) or 0) + 1
                self._last_turn_count = target
                self._extra_rollover_seen = None
                self._turn_end_forced = False
                logger.info(f"HIF剩余回合增加(初星湯): {previous}→{target} (epoch={self._turn_epoch})")
                return target

        if previous >= 2:
            # 常态严格单调递减/保持（0 <= previous - turn <= 1），彻底拒收 5→6 向上误读。
            plausible = [c for c in candidates if 0 <= previous - c <= self.TURN_COUNT_MAX_STEP]
            if not plausible:
                logger.info(
                    f"HIF剩余回合OCR跳变: 上次={previous}, 本次={candidates}，"
                    "超出单回合允许变化范围，忽略本次结果"
                )
                return None
            turn = min(plausible, key=lambda value: abs(value - previous))
            if turn < previous:
                self._pending_drink_turn_delta = 0
            self._last_turn_count = turn
            self._extra_rollover_seen = None
            return turn

        # previous == 1：额外回合转入与半切帧防护状态机
        active_reserve = self._extra_rollover_reserve
        if extra is None:
            # ① 存在待兑现储备或刚强制 SKIP 时绝不落入步长，直接返 None 等徽标清晰（根治 #526 P0-3）。
            if (active_reserve is not None and active_reserve > 0) or forced_end:
                return None
            if 1 in candidates:
                self._last_turn_count = 1
                return 1
            logger.info(f"HIF剩余回合OCR跳变: 上次=1, 本次={candidates}（额外回合标记未确认），忽略本次结果")
            return None

        if extra > 0:
            if 1 in candidates:
                self._last_turn_count = 1
                return 1
            logger.info(f"HIF剩余回合OCR跳变: 上次=1(+{extra}), 本次={candidates}，忽略本次结果")
            return None

        # extra == 0
        # ② 徽标刚消失但数字滞留 1 且储备 >= 2 且非强制 SKIP：半切帧暂缓决策（根治新坑 I）。
        if active_reserve is not None and active_reserve >= 2 and set(candidates) == {1} and not forced_end:
            self._extra_turn_read_confirmed = False
            return None

        rollover_target = None
        if active_reserve is not None and active_reserve > 0 and active_reserve in candidates:
            rollover_target = active_reserve
        else:
            elevated = [
                c for c in candidates
                if 2 <= c <= self.MAX_EXTRA_ROLLOVER and (active_reserve is None or c > active_reserve)
            ]
            if elevated:
                rollover_target = max(elevated)
            elif forced_end:
                min_target = active_reserve if (active_reserve is not None and active_reserve >= 2) else 1
                valid_forced = [c for c in candidates if min_target <= c <= self.MAX_EXTRA_ROLLOVER]
                if valid_forced:
                    rollover_target = min(valid_forced)

        if rollover_target is not None:
            if rollover_seen != rollover_target:
                self._extra_rollover_seen = rollover_target
                self._extra_turn_read_confirmed = False
                return None  # 两帧确认标记消失及新倒计时，避免动画中间帧误判
            turn = rollover_target
            self._last_turn_count = turn
            self._rollover_epoch = int(getattr(self, "_rollover_epoch", 0) or 0) + 1
            self._turn_epoch = int(getattr(self, "_turn_epoch", 0) or 0) + 1
            self._extra_turn_transition = True
            self._extra_turn_read_confirmed = True
            self._extra_rollover_reserve = None
            self._extra_rollover_seen = None
            self._turn_end_forced = False
            self._pending_drink_turn_delta = 0
            logger.info(f'HIF额外回合转入: 剩余1回合结束，+{turn}转为倒计时{turn} (epoch={self._rollover_epoch})')
            return turn

        if 1 in candidates and active_reserve is None and not forced_end:
            self._last_turn_count = 1
            self._extra_rollover_seen = None
            return 1

        logger.info(
            f"HIF剩余回合OCR跳变: 上次=1, 本次={candidates}，"
            "超出单回合允许变化范围，忽略本次结果"
        )
        return None

    def _wait_until_playable(self, context: Context, confirmation_count=1, *, allow_health_exit: bool = True):
        """等待 SKIP 连续命中 confirmation_count 次；仅以结算「次へ」连稳或末回合 HUD 消失交回主循环。"""
        _ = allow_health_exit  # 保留参数签名兼容调用方；已废除脆弱的 HealthFlag 早退。
        count_playable = 0
        battle_end_count = [0]
        hud_missing_count = 0
        deadline = _hif_recovery.now() + self.TIME_OUT
        while True:
            if context.tasker.stopping:
                return False
            if _hif_recovery.now() >= deadline:
                logger.warning("HIF等待可出牌状态超过15秒，结束本次等待，交回状态识别")
                return False
            image = context.tasker.controller.post_screencap().wait().get()
            if common._hif_retry_network(context, image):
                count_playable = 0
                battle_end_count[0] = 0
                hud_missing_count = 0
                continue

            reco_detail = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
            skip_hit = bool(reco_detail and reco_detail.hit)
            if skip_hit:
                count_playable += 1
                battle_end_count[0] = 0
                hud_missing_count = 0
                if count_playable >= confirmation_count:
                    return True
                if context.tasker.stopping:
                    return False
                if not self._wait_running(context, 1):
                    return False
                continue
            count_playable = 0

            if self._is_battle_end(context, image, consecutive=battle_end_count):
                return False

            if context.tasker.stopping:
                return False

            if self._handle_move_cards(context, image):
                count_playable = 0
                battle_end_count[0] = 0
                hud_missing_count = 0
            elif (
                battle_end_count[0] == 0
                and not context.tasker.stopping
                and self._last_turn_count == 1
                and self._extra_turn_read_confirmed
                and self._pending_extra_turns == 0
                and not self._extra_rollover_reserve
            ):
                title = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR",
                            "expected": "残りターン",
                            "roi": [0, 0, 150, 45],
                        }
                    },
                )
                if title and title.hit:
                    hud_missing_count = 0
                else:
                    hud_missing_count += 1
                    if hud_missing_count >= 3:
                        logger.info("HIF等待可出牌: 最后一回合HUD已消失，提前交回主循环处理结算/过场")
                        return False
            else:
                hud_missing_count = 0

            if not self._wait_running(context, 0.2 if battle_end_count[0] else 1):
                return False
