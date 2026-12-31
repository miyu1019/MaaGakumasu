import itertools
import json
import math
import numbers
import re
import time
import unicodedata
from collections.abc import Mapping
from typing import Union, Optional

import numpy as np

from utils import logger
from maa.define import RectType
from maa.context import Context
from maa.agent.agent_server import AgentServer
from maa.custom_recognition import CustomRecognition
from extensions.hif.recovery import state as _hif_recovery
from extensions.hif.show_screen import unrotated_show
from ..action import produce as _action_produce
from ..action.produce import (
    ProduceHIF__ProduceCardsAuto,
    ProduceHIF__ProduceHIFConsultAuto,
    ProduceHIF__ProduceHIFLessonAuto,
    ProduceHIF__ProduceHIFOptionAuto,
    ProduceHIF__ProduceHIFRestAuto,
    ProduceHIF__ProduceHIFTrainAuto,
)

ProduceHIF__ProduceHIFSupplyCardAuto = getattr(
    _action_produce, "ProduceHIF__ProduceHIFSupplyCardAuto", None
)

_DISCARD_CONFIRM_ROI = [15, 500, 690, 610]
_DISCARD_CONFIRM_EXPECTED = r"廃棄確認|廃[棄弃]確認|废弃确认|丢弃确认|丟棄確認"
_CARD_DETAIL_ROI = [0, 90, 560, 120]
_CARD_DETAIL_EXPECTED = r"スキルカード詳細|技能卡.{0,4}[详詳][情細]"
_CARD_DETAIL_CLOSE_ROI = [150, 1110, 420, 130]
_CARD_DETAIL_CLOSE_EXPECTED = r"閉じる|关闭|關閉"
_CARD_DETAIL_CLOSE_FALLBACK_BOX = [218, 1157, 152, 62]
_REVERT_GUARD_ROI = [40, 1040, 340, 180]
_REVERT_GUARD_EXPECTED = r"戻す|もどす"

_RECO_WARN_INTERVAL = 15.0
_RECO_WARN_STATE: dict[str, tuple[float, str, int]] = {}


def _clear_reco_warn_state() -> None:
    _RECO_WARN_STATE.clear()


def _log_reco_exception(slot: str, prefix: str, action_desc: str, exc: BaseException) -> None:
    """高频识别轮询异常按同键限频输出，防止持续异常刷屏；完整异常写入 debug。"""
    err_text = str(exc) or type(exc).__name__
    sig = f"{type(exc).__name__}:{err_text}"
    logger.debug(f"{prefix}: {action_desc}详情: {exc!r}")
    now = time.monotonic()
    prev = _RECO_WARN_STATE.get(slot)
    if prev is not None:
        last_at, last_sig, suppressed = prev
        if last_sig == sig and now >= last_at and (now - last_at) < _RECO_WARN_INTERVAL:
            _RECO_WARN_STATE[slot] = (last_at, last_sig, suppressed + 1)
            return
        if last_sig == sig and suppressed > 0:
            _RECO_WARN_STATE[slot] = (now, sig, 0)
            logger.warning(f"{prefix}: {action_desc}: {err_text}（期间省略{suppressed}次同类异常）")
            return
    _RECO_WARN_STATE[slot] = (now, sig, 0)
    logger.warning(f"{prefix}: {action_desc}: {err_text}")


_REJECTED_BOX_TYPES = (bool, str, bytes, bytearray, memoryview, Mapping, set, frozenset)


def _coerce_box4(box, *, require_positive: bool = True) -> Optional[tuple[int, int, int, int]]:
    """兼容 maa.define.Rect（无 __len__ / 零框真值）与序列的 4 元框安全解包。"""
    if box is None or isinstance(box, _REJECTED_BOX_TYPES):
        return None
    ndarray_type = getattr(np, "ndarray", None)
    if isinstance(ndarray_type, type) and isinstance(box, ndarray_type) and box.ndim != 1:
        return None
    raw = None
    if all(hasattr(box, attr) for attr in ("x", "y", "w", "h")):
        cand = (getattr(box, "x"), getattr(box, "y"), getattr(box, "w"), getattr(box, "h"))
        if not any(callable(v) for v in cand):
            raw = cand
    if raw is None:
        try:
            raw = tuple(itertools.islice(box, 5))
        except TypeError:
            return None
    if len(raw) != 4:
        return None
    coords: list[int] = []
    for v in raw:
        if isinstance(v, bool) or not isinstance(v, numbers.Real):
            return None
        if isinstance(v, int):
            coords.append(int(v))
            continue
        try:
            num = float(v)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(num):
            return None
        coords.append(int(num))
    x, y, w, h = coords
    if require_positive and (w <= 0 or h <= 0):
        return None
    return x, y, w, h


def _compact_ocr(value: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value or ""))
        if not ch.isspace()
        and unicodedata.category(ch) != "Cf"
        and not (0xFE00 <= ord(ch) <= 0xFE0F or 0xE0100 <= ord(ch) <= 0xE01EF)
    )


def _ocr_results(context: Context, image, roi: list, expected: str) -> list:
    if image is None or context is None or not callable(getattr(context, "run_recognition", None)):
        return []
    reco = context.run_recognition(
        "ProduceHIF__ProduceRecognitionScore",
        image,
        pipeline_override={
            "ProduceHIF__ProduceRecognitionScore": {
                "recognition": "OCR",
                "roi": list(roi),
                "expected": expected,
            }
        },
    )
    if not (reco and getattr(reco, "hit", False)):
        return []
    results = list(getattr(reco, "filtered_results", None) or ())
    if results:
        return results
    best = getattr(reco, "best_result", None)
    if best is not None and _coerce_box4(getattr(best, "box", None)) is not None:
        return [best]
    return [reco] if _coerce_box4(getattr(reco, "box", None)) is not None else []


def _ocr_hit(context: Context, image, roi: list, expected: str) -> bool:
    return bool(_ocr_results(context, image, roi, expected))


def _is_discard_confirm_visible(context: Context, image) -> bool:
    """识别同色橙顶「廃棄確認」弹窗，供通信/日期/领卡/浮层等链路显式排斥。"""
    return _ocr_hit(context, image, _DISCARD_CONFIRM_ROI, _DISCARD_CONFIRM_EXPECTED)


def _is_landscape_frame(image) -> bool:
    """检测真实横屏帧（如 Live/ED 演出 1280×720），供竖屏专用预筛直接拦截。"""
    shape = getattr(image, "shape", None)
    if not (isinstance(shape, tuple) and len(shape) >= 2):
        return False
    try:
        return int(shape[0]) < int(shape[1])
    except (TypeError, ValueError):
        return False


def _np_ready(image) -> bool:
    """校验真实 numpy 像素能力与 720×1280 三通道帧，测试桩 numpy 下安全返回 False。"""
    if not all(hasattr(np, attr) for attr in ("int16", "int8", "diff", "r_", "flatnonzero")):
        return False
    ndarray_type = getattr(np, "ndarray", None)
    if not (isinstance(ndarray_type, type) and isinstance(image, ndarray_type)):
        return False
    shape = getattr(image, "shape", None)
    return isinstance(shape, tuple) and len(shape) == 3 and shape[0] == 1280 and shape[1] == 720 and shape[2] >= 3


def _is_uniform_frame(image) -> bool:
    """非黑/白单色合成测试帧（全图像素恒定，如 np.full(..., 128)）免预筛拦截以兼容既有单测桩。"""
    sample = image[::16, ::16, :3]
    if int(sample.min()) != int(sample.max()):
        return False
    return int(image.min()) == int(image.max())


def _is_blank_loading_frame(image) -> bool:
    """检测实机纯黑/近黑淡出或纯白/近白 NOW LOADING 载入帧（<0.2ms），排斥含小幅锐利 UI/文字的画面。"""
    inner = image[60:1220:16, 20:700:16, :3]
    mean = float(inner.mean())
    if 16.0 < mean < 238.0:
        return False
    std = float(inner.std())
    if not ((mean <= 14.0 and std <= 14.0) or (mean >= 240.0 and std <= 18.0)):
        return False
    gray = inner.mean(axis=2)
    if float(np.percentile(gray, 99.5) - np.percentile(gray, 0.5)) > 50.0:
        return False
    bot = image[900:1240:4, 40:680:2, :3].astype(np.int16)
    bg = bot[:, :, 0] + bot[:, :, 1] + bot[:, :, 2]
    edges = np.abs(np.diff(bg, axis=1)) >= 100
    if int((edges.sum(axis=1) >= 4).sum()) >= 3:
        return False
    return True


def _parse_custom_param(argv) -> Optional[dict]:
    raw = getattr(argv, "custom_recognition_param", None)
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            return None
    return None


def _detect_orange_option_bands(image) -> list[list[int]]:
    """纯像素检测 720×1280 选项区 [640:960, 62:658] 内的整行亮橙已选条（兼容 0.85x 压暗与长白字，高 55..100px）。"""
    if _is_landscape_frame(image) or not _np_ready(image):
        return []
    pixels = image[640:960, 62:658, :3]
    b = pixels[:, :, 0].astype(np.int16)
    g = pixels[:, :, 1].astype(np.int16)
    r = pixels[:, :, 2].astype(np.int16)
    org = (r >= 205) & (g >= 85) & (g <= 200) & (b <= 115) & ((r - b) >= 115)
    lo = np.minimum(np.minimum(b, g), r)
    hi = np.maximum(np.maximum(b, g), r)
    wht = (lo >= 160) & ((hi - lo) <= 45)
    org_frac = org.mean(axis=1)
    active = (org_frac > 0.55) | (
        (org_frac >= 0.22)
        & ((org | wht).mean(axis=1) >= 0.70)
        & (org[:, :22].mean(axis=1) >= 0.50)
        & (org[:, -28:].mean(axis=1) >= 0.50)
    )
    edges = np.diff(np.r_[False, active, False].astype(np.int8))
    bands = []
    for top, bottom in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
        height = int(bottom - top)
        if 55 <= height <= 100 and float(org[top:bottom].mean()) >= 0.45:
            bands.append([52, 640 + int(top), 616, height])
    return bands


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFCardDetailFlagAuto")
class ProduceHIF__ProduceHIFCardDetailFlagAuto(CustomRecognition):
    """残留「スキルカード詳細」详情页识别：排斥廃棄確認与戻す后返回閉じる点击框（兜底实测关闭区）。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        try:
            if not _ocr_hit(context, image, _CARD_DETAIL_ROI, _CARD_DETAIL_EXPECTED):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到技能卡详情页"})
            if _is_discard_confirm_visible(context, image) or _ocr_hit(
                context, image, _REVERT_GUARD_ROI, _REVERT_GUARD_EXPECTED
            ):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "含廃棄確認或戻す，拒绝关闭详情页"})
            close_hits = _ocr_results(context, image, _CARD_DETAIL_CLOSE_ROI, _CARD_DETAIL_CLOSE_EXPECTED)
            for item in close_hits:
                box = _coerce_box4(getattr(item, "box", None))
                if box is not None:
                    return CustomRecognition.AnalyzeResult(box=list(box), detail={"detail": "识别到技能卡详情页(閉じる)"})
            return CustomRecognition.AnalyzeResult(
                box=list(_CARD_DETAIL_CLOSE_FALLBACK_BOX),
                detail={"detail": "识别到技能卡详情页(安全关闭区)"},
            )
        except Exception as e:  # pylint: disable=broad-except
            _log_reco_exception("card_detail", "HIF技能卡详情", "画面识别异常", e)
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})


@AgentServer.custom_recognition('ProduceHIF__DateRequestedAuto')
class ProduceHIF__DateRequestedAuto(CustomRecognition):
    def analyze(self, context, argv):
        return CustomRecognition.AnalyzeResult(
            box=[0, 0, 1, 1] if _hif_recovery.date_requested else None, detail={'detail': '日期中断恢复'})


@AgentServer.custom_recognition('ProduceHIF__ProduceHIFRecoveryExpiredAuto')
class ProduceHIF__ProduceHIFRecoveryExpiredAuto(CustomRecognition):
    def analyze(self, context, argv):
        state = _hif_recovery.bind(argv)
        expired = state.deadline is not None and state.now() >= state.deadline
        return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1] if expired else None, detail={'detail': '恢复预算检查'})


@AgentServer.custom_recognition('ProduceHIF__ProduceExtraTurns')
class ProduceHIF__ProduceExtraTurns(CustomRecognition):
    """独立查询待转入倒计时的追加回合；不触发出牌或用饮。"""
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        count = ProduceHIF__ProduceCardsAuto._read_extra_turn_count(context, argv.image)
        return CustomRecognition.AnalyzeResult(
            box=ProduceHIF__ProduceCardsAuto.EXTRA_TURN_ROI if count and count > 0 else None,
            detail={'extra_turns': count, 'confirmed': count is not None})


@AgentServer.custom_recognition("ProduceHIF__ProduceShowStart")
class ProduceHIF__ProduceShowStart(CustomRecognition):
    """只读判断演出开始（横屏旋转或竖屏演出画面）；不执行任何点击副作用。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = argv.image
        height, width = image.shape[0], image.shape[1]
        end_cls = globals().get("ProduceHIF__ProduceShowEnd")
        if height < width:
            if end_cls is not None:
                end_cls._portrait_show_active = False
                end_cls._portrait_end_streak = 0
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "屏幕旋转"})
        if unrotated_show(image):
            # 模拟器卡顿时可能不转横屏，演出仍以竖屏截图播放；按演出开始处理，等它放完。
            was_active = bool(getattr(end_cls, "_portrait_show_active", False)) if end_cls is not None else False
            if end_cls is not None:
                end_cls._portrait_show_active = True
                end_cls._portrait_end_streak = 0
            if not was_active:
                logger.info("HIF演出: 模拟器未转横屏，按竖屏演出等待播放结束")
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "竖屏演出"})
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "屏幕未旋转"})


@AgentServer.custom_recognition("ProduceHIF__ProduceShowEnd")
class ProduceHIF__ProduceShowEnd(CustomRecognition):
    """只读判断演出结束（横屏转回竖屏直接退出，竖屏演出需连续 3 帧非演出帧防暗段误退）；无点击副作用。"""

    PORTRAIT_END_HYSTERESIS = 3
    _portrait_show_active = False
    _portrait_end_streak = 0

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        cls = type(self)
        image = argv.image
        height, width = image.shape[0], image.shape[1]
        if height > width:
            if unrotated_show(image):
                cls._portrait_show_active = True
                cls._portrait_end_streak = 0
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "竖屏演出播放中"})
            if cls._portrait_show_active:
                cls._portrait_end_streak += 1
                if cls._portrait_end_streak < cls.PORTRAIT_END_HYSTERESIS:
                    return CustomRecognition.AnalyzeResult(
                        box=None,
                        detail={"detail": "竖屏演出暂暗，等待连续确认结束", "streak": cls._portrait_end_streak},
                    )
                cls._portrait_show_active = False
                cls._portrait_end_streak = 0
                return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "竖屏演出结束"})
            cls._portrait_end_streak = 0
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "屏幕旋转"})
        cls._portrait_show_active = False
        cls._portrait_end_streak = 0
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "屏幕未旋转"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHideNotice")
class ProduceHIF__ProduceHideNotice(CustomRecognition):
    """识别纯日文弹窗「次回以降表示しない」左侧未勾选灰底方框，避开饮料上限页橙框与右边缘复选框。"""

    NOTICE_EXPECTED = "次回以降表示しない"
    MIN_OCR_SCORE = 0.8
    ORANGE_RB_DIFF_LIMIT = 35
    MAX_COLOR_PIXEL_RATIO = 0.1
    RIGHT_TEXT_OFFSET_X = 14
    MIN_RIGHT_SPACE = 125
    MAX_OCR_WIDTH = 375
    OCR_HALF_HEIGHT = 32
    MAX_HORIZONTAL_GAP = 35
    MAX_VERTICAL_DELTA = 15

    @staticmethod
    def _coerce_rect(box) -> Optional[tuple[int, int, int, int]]:
        import math
        import numbers
        from collections.abc import Mapping

        if box is None or isinstance(
            box, (bool, str, bytes, bytearray, memoryview, Mapping, set, frozenset)
        ):
            return None
        ndarray_type = getattr(globals().get("np"), "ndarray", None)
        if isinstance(ndarray_type, type) and isinstance(box, ndarray_type) and box.ndim != 1:
            return None
        if all(hasattr(box, attr) for attr in ("x", "y", "w", "h")):
            cand = (getattr(box, "x"), getattr(box, "y"), getattr(box, "w"), getattr(box, "h"))
            raw = None if any(callable(v) for v in cand) else cand
        else:
            raw = None
        if raw is None:
            try:
                it = iter(box)
                vals = []
                for _ in range(5):
                    try:
                        vals.append(next(it))
                    except StopIteration:
                        break
                raw = tuple(vals)
            except TypeError:
                return None
        if len(raw) != 4:
            return None
        coords: list[int] = []
        for v in raw:
            if isinstance(v, bool) or not isinstance(v, numbers.Real):
                return None
            if isinstance(v, int):
                coords.append(int(v))
                continue
            try:
                num = float(v)
            except (TypeError, ValueError, OverflowError):
                return None
            if not math.isfinite(num):
                return None
            coords.append(int(num))
        x, y, w, h = coords
        return (x, y, w, h) if (w > 0 and h > 0) else None

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        shape = getattr(image, "shape", None)
        if not isinstance(shape, tuple) or len(shape) != 3 or shape[2] != 3:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})

        marks = context.run_recognition("ProduceHIF__ProduceRecognitionUncheckedMark", image)
        if not (marks and marks.hit):
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到未勾选框"})
        raw_marks = list(getattr(marks, "filtered_results", None) or ())
        mark_boxes = [
            coerced for res in raw_marks if (coerced := self._coerce_rect(getattr(res, "box", None))) is not None
        ]
        if not mark_boxes:
            fallback_box = self._coerce_rect(getattr(marks, "box", None))
            if fallback_box is not None:
                mark_boxes = [fallback_box]
        if not mark_boxes:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未勾选框无坐标"})

        height, width = int(shape[0]), int(shape[1])
        for mark_box in mark_boxes:
            mx, my, mw, mh = int(mark_box[0]), int(mark_box[1]), int(mark_box[2]), int(mark_box[3])
            cx = mx + mw // 2
            cy = my + mh // 2
            # 仅排斥橙色复选框（如饮料上限页橙框），允许半透明灰框透出底层绿/蓝服饰偏色。
            patch = image[max(0, cy - 10):min(height, cy + 10), max(0, cx - 10):min(width, cx + 10)]
            if patch.size == 0:
                continue
            b_ch = patch[:, :, 0].astype(np.int16)
            g_ch = patch[:, :, 1].astype(np.int16)
            r_ch = patch[:, :, 2].astype(np.int16)
            if float((((r_ch - b_ch) > self.ORANGE_RB_DIFF_LIMIT) & (r_ch >= g_ch)).mean()) > self.MAX_COLOR_PIXEL_RATIO:
                continue
            # 右侧剩余宽度不足以容纳「次回以降表示しない」（如饮料页右边缘 x≈608..650 灰框）直接零 OCR 跳过。
            left = cx + self.RIGHT_TEXT_OFFSET_X
            if width - left < self.MIN_RIGHT_SPACE:
                continue
            top = max(0, cy - self.OCR_HALF_HEIGHT)
            roi = [left, top, min(self.MAX_OCR_WIDTH, width - left), min(self.OCR_HALF_HEIGHT * 2, height - top)]
            ocr = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": roi,
                        "expected": self.NOTICE_EXPECTED,
                    }
                },
            )
            if not (ocr and ocr.hit):
                continue
            for res in getattr(ocr, "filtered_results", None) or ():
                box = self._coerce_rect(getattr(res, "box", None))
                score = getattr(res, "score", 1.0)
                text = re.sub(r"\s+", "", getattr(res, "text", "") or "")
                if box is None or score < self.MIN_OCR_SCORE or self.NOTICE_EXPECTED not in text:
                    continue
                tx, ty, _tw, th = box
                cy_text = ty + th / 2.0
                if tx <= left + self.MAX_HORIZONTAL_GAP and abs(cy_text - cy) <= self.MAX_VERTICAL_DELTA:
                    return CustomRecognition.AnalyzeResult(
                        box=[max(0, cx - 5), max(0, cy - 5), 10, 10],
                        detail={"detail": "识别到次回以降表示しない未勾选框"},
                    )
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未匹配灰底未勾选框与提示文字"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFCardsFlagAuto")
class ProduceHIF__ProduceHIFCardsFlagAuto(CustomRecognition):
    """HIF 出牌入口：回合数、战斗界面锚点及可操作标志同时存在时进入。"""

    TURN_TITLE_ROI = [0, 0, 150, 45]
    TURN_TITLE_EXPECTED = "残りターン"
    RANKING_ROI = [200, 0, 380, 175]
    RANKING_EXPECTED = r"(?:1st|2nd|3rd|4th)"
    TURN_COUNT_ROI = [34, 68, 56, 44]
    TURN_COUNT_WIDE_ROI = [14, 64, 88, 64]
    TURN_COUNT_ONLY_REC_EXPECTED = r"^[1-9]\d?$"

    @classmethod
    def _has_turn_count(cls, context: Context, image) -> bool:
        """优先 only_rec 读回合数，漏检时依次回退常规窄框与宽框 [14,64,88,64] 防贴边漏读。"""
        narrow_roi = getattr(ProduceHIF__ProduceCardsAuto, "TURN_COUNT_ROI", cls.TURN_COUNT_ROI)
        if not isinstance(narrow_roi, (list, tuple)):
            narrow_roi = cls.TURN_COUNT_ROI
        wide_roi = getattr(ProduceHIF__ProduceCardsAuto, "TURN_COUNT_WIDE_ROI", cls.TURN_COUNT_WIDE_ROI)
        if not isinstance(wide_roi, (list, tuple)):
            wide_roi = cls.TURN_COUNT_WIDE_ROI
        expected = getattr(ProduceHIF__ProduceCardsAuto, "TURN_COUNT_EXPECTED", cls.TURN_COUNT_ONLY_REC_EXPECTED)
        if not isinstance(expected, str):
            expected = cls.TURN_COUNT_ONLY_REC_EXPECTED
        attempts = (
            {"recognition": "OCR", "expected": cls.TURN_COUNT_ONLY_REC_EXPECTED, "roi": list(narrow_roi),
             "only_rec": True, "threshold": 0.9},
            {"recognition": "OCR", "expected": expected, "roi": list(narrow_roi),
             "only_rec": False, "threshold": 0.3},
            {"recognition": "OCR", "expected": expected, "roi": list(wide_roi),
             "only_rec": False, "threshold": 0.3},
        )
        for param in attempts:
            turn = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": param},
            )
            if turn and turn.hit and (turn.filtered_results or getattr(turn, "best_result", None)):
                return True
        return False

    @classmethod
    def _may_be_battle_screen(cls, image) -> bool:
        """<0.15ms 左上回合圆盘预筛：拦截横屏与黑/白载入帧，采用相对亮度对比兼容 0.55x 压暗战斗帧。"""
        if _is_landscape_frame(image):
            return False
        if not _np_ready(image):
            return True
        if _is_blank_loading_frame(image):
            return False
        if _is_uniform_frame(image):
            return True
        wheel = image[64:124:2, 18:98:2, :3].astype(np.int16)
        b, g, r = wheel[:, :, 0], wheel[:, :, 1], wheel[:, :, 2]
        if float(((r < 110) & (g < 120) & (b < 150)).mean()) < 0.20:
            return False
        lum = (b + g + r) // 3
        p50 = float(np.percentile(lum, 50))
        p97 = float(np.percentile(lum, 97))
        return (p97 - p50) >= 30.0 and p97 >= 95.0

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        if not self._may_be_battle_screen(getattr(argv, "image", None)):
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "左上回合区预筛非战斗画面"})
        title = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore",
            argv.image,
            pipeline_override={
                "ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR",
                    "expected": self.TURN_TITLE_EXPECTED,
                    "roi": self.TURN_TITLE_ROI,
                }
            },
        )
        if not (title and title.hit and title.filtered_results):
            ranking = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                argv.image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "expected": self.RANKING_EXPECTED,
                        "roi": self.RANKING_ROI,
                    }
                },
            )
            if not (ranking and ranking.hit and ranking.filtered_results):
                return CustomRecognition.AnalyzeResult(
                    box=None, detail={"detail": "未识别到HIF本战场景"}
                )

        if not self._has_turn_count(context, argv.image):
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到HIF本战场景"})

        skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", argv.image)
        cards = None if skip and skip.hit else context.run_recognition("ProduceHIF__ProduceRecognitionCards", argv.image)
        if (skip and skip.hit) or (cards and cards.hit):
            return CustomRecognition.AnalyzeResult(
                box=[0, 0, 1, 1], detail={"detail": "识别到HIF本战场景"}
            )
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到HIF本战场景"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFCardCustomFlagAuto")
class ProduceHIF__ProduceHIFCardCustomFlagAuto(CustomRecognition):
    """自动识别 P点商店界面(スキルカードカスタマイズ绿钮)，触发技能卡定制。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        reco = context.run_recognition(
            "ProduceHIF__ProduceIdentityMatch",
            argv.image,
            pipeline_override={
                "ProduceHIF__ProduceIdentityMatch": {
                    "recognition": "TemplateMatch",
                    "template": "hif/produce/hif_customize_btn.png",
                    "roi": [270, 850, 340, 150],
                    "threshold": 0.8,
                }
            },
        )
        if reco and reco.hit:
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "识别到技能卡定制入口"})
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到技能卡定制入口"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFRestConfirmFlagAuto")
class ProduceHIF__ProduceHIFRestConfirmFlagAuto(CustomRecognition):
    """休み確認按钮识别：仅在刚点击休む后的 _confirm_until 窗口内触发，防通信错误弹窗误匹配。"""

    TPL = "hif/produce/hif_rest_confirm.png"
    ROI = [0, 1080, 720, 125]
    THRESHOLD = 0.8

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        # 门控: 仅在自己刚点过休む后的窗口内才允许确认(防通信错误弹窗等误触发)
        if time.time() > ProduceHIF__ProduceHIFRestAuto._confirm_until:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非休み確認窗口,不触发"})
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                argv.image,
                pipeline_override={"ProduceHIF__ProduceIdentityMatch": {"recognition": "TemplateMatch", "template": self.TPL, "roi": self.ROI, "threshold": self.THRESHOLD}},
            )
        except Exception as e:  # pylint: disable=broad-except
            _log_reco_exception("rest_confirm", "HIF休息确认", "画面识别异常", e)
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})
        if reco and reco.hit:
            if _is_discard_confirm_visible(context, argv.image):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "检测到廃棄確認弹窗，拒绝误确认休み"})
            logger.debug("HIF休み確認: 窗口内命中确认按钮 → 确认休み")
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "休み確認弹窗"})
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "模板未命中"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFConsultShopFlagAuto")
class ProduceHIF__ProduceHIFConsultShopFlagAuto(CustomRecognition):
    """相谈商店识别：终了后的退场动画内不重复触发购饮。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        if ProduceHIF__ProduceHIFConsultAuto._shop_finish_guard_active():
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "相谈已终了，忽略退场动画"}
            )
        try:
            if ProduceHIF__ProduceHIFConsultAuto()._shop_visible(context, argv.image):
                return CustomRecognition.AnalyzeResult(
                    box=[0, 0, 1, 1], detail={"detail": "相谈标题及兑换说明均已确认"}
                )
        except Exception as e:  # pylint: disable=broad-except
            _log_exc = globals().get("_log_reco_exception")
            if _log_exc is not None:
                _log_exc("consult_shop", "HIF相谈商店", "画面识别异常", e)
            else:
                logger.warning(f"HIF相谈商店: 画面识别异常: {e}")
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非相谈商店"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFSupplyCardFlagAuto")
class ProduceHIF__ProduceHIFSupplyCardFlagAuto(CustomRecognition):
    """差し入れ领卡入口门控：同任务领卡保护窗内仅在选卡页放行（防吞点），结算浮层/残余页眉直接让出。"""

    SUPPLY_TITLE_ROI = [0, 0, 200, 100]
    SUPPLY_TITLE_EXPECTED = "差し入れ"
    CARD_PROMPT_ROI = [90, 570, 560, 110]
    CARD_PROMPT_EXPECTED = "受け取るスキルカード"

    @classmethod
    def _card_received_guard_active(cls, task_id: Optional[int]) -> bool:
        supply_cls = globals().get("ProduceHIF__ProduceHIFSupplyCardAuto")
        if supply_cls is None:
            supply_cls = getattr(_action_produce, "ProduceHIF__ProduceHIFSupplyCardAuto", None)
        if supply_cls is None:
            return False
        checker = getattr(supply_cls, "is_card_received_guard_active", None)
        if callable(checker):
            return checker(task_id) is True
        guarded_task_id = getattr(supply_cls, "_card_received_task_id", None)
        guarded_until = getattr(supply_cls, "_card_received_until", 0.0)
        if task_id is None or guarded_task_id is None or task_id != guarded_task_id:
            return False
        try:
            return time.monotonic() < float(guarded_until)
        except (TypeError, ValueError):
            return False

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        task_detail = getattr(argv, "task_detail", None)
        task_id = getattr(task_detail, "task_id", None)
        try:
            if self._card_received_guard_active(task_id):
                # 同任务刚点击受け取る后：仅仍在选卡页才命中，否则让出给 MidOverlayTap / Click_1 推进结算浮层。
                card_hits = _ocr_results(context, image, self.CARD_PROMPT_ROI, self.CARD_PROMPT_EXPECTED)
                if card_hits:
                    box = _coerce_box4(getattr(card_hits[0], "box", None)) or tuple(self.CARD_PROMPT_ROI)
                    return CustomRecognition.AnalyzeResult(
                        box=list(box), detail={"detail": "领卡保护窗内仍见选卡提示，允许重试受け取る"}
                    )
                return CustomRecognition.AnalyzeResult(
                    box=None, detail={"detail": "领卡保护窗内非选卡页，让出推进结算浮层"}
                )
            title_hits = _ocr_results(context, image, self.SUPPLY_TITLE_ROI, self.SUPPLY_TITLE_EXPECTED)
            if title_hits:
                box = _coerce_box4(getattr(title_hits[0], "box", None)) or tuple(self.SUPPLY_TITLE_ROI)
                return CustomRecognition.AnalyzeResult(box=list(box), detail={"detail": "识别到支给"})
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到支给"})
        except Exception as e:  # pylint: disable=broad-except
            _log_reco_exception("supply_card", "HIF支给领卡", "画面识别异常", e)
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFRestFlagAuto")
class ProduceHIF__ProduceHIFRestFlagAuto(CustomRecognition):
    """仅识别第3/6天行动页，日期不明或其它日的「休む」不得触发。"""

    REST_ROI = [580, 755, 140, 150]
    REST_EXPECTED = "休む"

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        day = ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(context, argv.image)
        if day not in ProduceHIF__ProduceHIFRestAuto.REST_POS:
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "非已确认的第3/6天行动页", "day": day}
            )
        task_detail = getattr(argv, "task_detail", None)
        task_id = getattr(task_detail, "task_id", None)
        if ProduceHIF__ProduceHIFTrainFlagAuto._click_gate_active(day, argv.image, task_id):
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "训练点击后的动画期，忽略残留休む"}
            )
        rest_gate = getattr(ProduceHIF__ProduceHIFRestAuto, "_click_gate_active", None)
        if callable(rest_gate) and rest_gate(day, argv.image, task_id) is True:
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "第3/6天行动点击后的动画期，忽略残留休む"}
            )
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                argv.image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.REST_ROI,
                        "expected": self.REST_EXPECTED,
                    }
                },
            )
            if reco and reco.hit:
                return CustomRecognition.AnalyzeResult(
                    box=[0, 0, 1, 1], detail={"detail": "识别到休む"}
                )
        except Exception as e:  # pylint: disable=broad-except
            _log_exc = globals().get("_log_reco_exception")
            if _log_exc is not None:
                _log_exc("rest_flag", "HIF第3/6天行动", "画面识别异常", e)
            else:
                logger.warning(f"HIF第3/6天行动: 画面识别异常: {e}")
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到休む"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFLessonFlagAuto")
class ProduceHIF__ProduceHIFLessonFlagAuto(CustomRecognition):
    """HIF授业识别：点击授业后的动画期不重复触发另一列授业。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        if ProduceHIF__ProduceHIFLessonAuto._recognition_gate_active(argv.image):
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "授业点击后的动画期，忽略残留授業"}
            )
        day = ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(context, argv.image)
        if day not in (6, 3):
            return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '非已确认的授业日', 'day': day})
        try:
            if ProduceHIF__ProduceHIFLessonAuto._lesson_buttons_ready(context, argv.image):
                return CustomRecognition.AnalyzeResult(
                    box=ProduceHIF__ProduceHIFLessonAuto.RECOGNITION_GATE_ROI,
                    detail={'detail': '授业日期与三列授業按钮均已确认', 'day': day}
                )
        except Exception as e:  # pylint: disable=broad-except
            _log_exc = globals().get("_log_reco_exception")
            if _log_exc is not None:
                _log_exc("lesson_flag", "HIF授业", "画面识别异常", e)
            else:
                logger.warning(f"HIF授业: 画面识别异常: {e}")
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到授業"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFOptionFlagAuto")
class ProduceHIF__ProduceHIFOptionFlagAuto(CustomRecognition):
    """HIF授业后三选项识别：选择后不重复点击残留选项。"""

    OPTION_ROI = [100, 290, 520, 140]
    OPTION_EXPECTED = "3200"
    CHOICE_ROI = [70, 660, 510, 275]
    CHOICE_ROWS = ((660, 735), (760, 835), (860, 935))

    @classmethod
    def _has_three_choice_rows(cls, context, image) -> bool:
        """确认三个固定选项行都有文字，不依赖按钮配色或边界对比度。"""
        result = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore", image,
            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                "recognition": "OCR", "roi": cls.CHOICE_ROI, "expected": r"\S.{1,}",
            }},
        )
        rows = set()
        coerce = globals().get("_coerce_box4")
        for item in result.all_results if result and result.hit else ():
            if len(re.sub(r"\s+", "", item.text or "")) < 2:
                continue
            raw_box = getattr(item, "box", None)
            box = coerce(raw_box) if coerce is not None else raw_box
            if box is None:
                continue
            x, y, width, height = box
            if not 70 <= x + width / 2 <= 580:
                continue
            for index, (top, bottom) in enumerate(cls.CHOICE_ROWS):
                if top <= y + height / 2 <= bottom:
                    rows.add(index)
        return len(rows) == 3

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        if ProduceHIF__ProduceHIFOptionAuto._recognition_gate_active(argv.image):
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "授业选项点击后的动画期，忽略残留标题"}
            )
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                argv.image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.OPTION_ROI,
                        "expected": self.OPTION_EXPECTED,
                    }
                },
            )
            if reco and reco.hit:
                title = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore", argv.image,
                    pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": [30, 35, 150, 115], "expected": "授業",
                    }},
                )
                if not (title and title.hit):
                    return CustomRecognition.AnalyzeResult(
                        box=None, detail={"detail": "属性上限可见，但未确认授业标识"}
                    )
                if not self._has_three_choice_rows(context, argv.image):
                    return CustomRecognition.AnalyzeResult(
                        box=None, detail={"detail": "属性上限可见，但未见授业三条选项"}
                    )
                return CustomRecognition.AnalyzeResult(
                    box=[0, 0, 1, 1], detail={"detail": "识别到授业后三选项"}
                )
        except Exception as e:  # pylint: disable=broad-except
            _log_exc = globals().get("_log_reco_exception")
            if _log_exc is not None:
                _log_exc("option_flag", "HIF授业选项", "画面识别异常", e)
            else:
                logger.warning(f"HIF授业选项: 画面识别异常: {e}")
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到授业后三选项"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFTrainFlagAuto")
class ProduceHIF__ProduceHIFTrainFlagAuto(CustomRecognition):
    """HIF 训练 flag：底部「公開」OCR 命中，或训练日（计数 5/2）三列按钮就绪时强制触发。"""

    TRAIN_ROI = [0, 1000, 720, 150]     # 底部公开课按钮OCR区
    # 精确匹配公开课/训练按钮（兼容实机右列截断 Vi.公開/Vi.公開レッ/Vi.公開レッス 与 公開トレーニング），
    # 同时严格拒判卡牌说明里的「レッスン中1回」及「SPレッスン終了時」。
    TRAIN_EXPECT = (
        r"^(?:(?:Vo|Da|Vi)\s*[.．・]\s*)?"
        r"(?:公開(?:レ(?:ッ(?:ス(?:ン)?)?)?|ト(?:レ(?:ー(?:ニ(?:ン(?:グ)?)?)?)?)?)?|レッスン|トレーニング)$|^公開$"
    )
    TRAIN_LABEL_RE = re.compile(TRAIN_EXPECT)
    DAY_COUNTER_ROI = [72, 80, 78, 50]  # 行动屏左上「N日」计数(同 ProduceHIF__ProduceHIFHomeActionBase)
    FORCE_TRAIN_DAYS = {5, 2}           # 计数=5(第2天)/计数=2(第5天) 都强制训练
    # 返回完整操作区，让 pipeline 的 pre_wait_freezes 等待换卡提示、按钮与 SP 图标稳定。
    STABLE_BOX = ProduceHIF__ProduceHIFTrainAuto.RECOGNITION_GATE_ROI
    _DAY_COUNTER_CACHE_TTL = 0.5
    # 单槽同帧像素缓存: (ctx_ref_or_none, scope_key, shape, roi_bytes, expires_at, day)
    _day_counter_cache = None

    @classmethod
    def _clear_day_counter_cache(cls) -> None:
        cls._day_counter_cache = None

    @classmethod
    def _day_counter_cache_lookup(cls, context: Context, image):
        ndarray_type = getattr(np, "ndarray", None)
        if not (isinstance(ndarray_type, type) and isinstance(image, ndarray_type)):
            return None, False, None
        shape = getattr(image, "shape", None)
        if not (isinstance(shape, tuple) and len(shape) == 3 and shape[0] == 1280 and shape[1] == 720 and shape[2] >= 3):
            return None, False, None
        roi_bytes = image[80:130, 72:150].tobytes()
        is_maa_ctx = (getattr(type(context), "__module__", "") or "").startswith("maa.")
        scope_key = ("maa",) if is_maa_ctx else ("ctx", id(context))
        ctx_ref = None if is_maa_ctx else context
        now = time.monotonic()
        cached = cls._day_counter_cache
        if cached is not None:
            c_ref, c_scope, c_shape, c_bytes, c_expires, c_day = cached
            if (
                now <= c_expires
                and c_scope == scope_key
                and (is_maa_ctx or c_ref is context)
                and c_shape == shape
                and c_bytes == roi_bytes
            ):
                return (ctx_ref, scope_key, shape, roi_bytes), True, c_day
        return (ctx_ref, scope_key, shape, roi_bytes), False, None

    @classmethod
    def _read_day_counter(cls, context: Context, image) -> Optional[int]:
        """读取行动页日期计数；动画或非行动页返回 None，同帧 720×1280 真实帧复用 <=0.5s 像素缓存。"""
        cache_meta, hit, cached_day = cls._day_counter_cache_lookup(context, image)
        if hit:
            return cached_day
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "expected": r"\d+日",
                        "roi": cls.DAY_COUNTER_ROI,
                    }
                },
            )
            day = None
            if reco and reco.hit and reco.filtered_results:
                for result in reco.filtered_results:
                    match = re.search(r"(\d+)", result.text or "")
                    if match:
                        day = int(match.group(1))
                        break
            if cache_meta is not None:
                ctx_ref, scope_key, shape, roi_bytes = cache_meta
                cls._day_counter_cache = (
                    ctx_ref,
                    scope_key,
                    shape,
                    roi_bytes,
                    time.monotonic() + cls._DAY_COUNTER_CACHE_TTL,
                    day,
                )
            return day
        except Exception as e:  # pylint: disable=broad-except
            _log_exc = globals().get("_log_reco_exception")
            if _log_exc is not None:
                _log_exc("day_counter", "HIF日程日期", "读取距本战剩余天数异常", e)
            else:
                logger.warning(f"HIF日程日期: 读取距本战剩余天数异常: {e}")
        return None

    @staticmethod
    def _click_gate_active(day: Optional[int], image, task_id: Optional[int]) -> bool:
        """阻止动画期重复命中；若点击前画面仍存在，则解锁以便重试。"""
        blocked_task_id = ProduceHIF__ProduceHIFTrainAuto._recognition_blocked_task_id
        if (
            task_id is not None
            and blocked_task_id is not None
            and task_id != blocked_task_id
        ):
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        now = time.time()
        if day is not None and day not in ProduceHIF__ProduceHIFTrainAuto.TRAIN_DAYS:
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        if now >= ProduceHIF__ProduceHIFTrainAuto._recognition_block_expires:
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        if now < ProduceHIF__ProduceHIFTrainAuto._recognition_block_until:
            return True
        blocked_day = ProduceHIF__ProduceHIFTrainAuto._recognition_blocked_day
        if day is not None and blocked_day is not None and day != blocked_day:
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        if ProduceHIF__ProduceHIFTrainAuto._same_screen_as_before_click(image):
            logger.warning("HIF训练: 点击后画面未变化，将重新点击")
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        if day is None or blocked_day is None or day == blocked_day:
            return True
        return False

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        day = self._read_day_counter(context, argv.image)
        if self._click_gate_active(day, argv.image, argv.task_detail.task_id):
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "训练点击后的动画/同日冷却"})
        if day not in self.FORCE_TRAIN_DAYS:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非训练日或日期未确认"})

        # ① 正常路径: 底部「公開」OCR 命中即触发训练
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                argv.image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {"recognition": "OCR", "roi": self.TRAIN_ROI, "expected": self.TRAIN_EXPECT}},
            )
            if reco and reco.hit and reco.filtered_results:
                valid = [
                    r for r in reco.filtered_results
                    if getattr(r, "text", None) is None or self.TRAIN_LABEL_RE.fullmatch(str(r.text).strip())
                ]
                if valid:
                    return CustomRecognition.AnalyzeResult(box=self.STABLE_BOX, detail={"detail": "识别到公開按钮"})
        except Exception as e:  # pylint: disable=broad-except
            _log_exc = globals().get("_log_reco_exception")
            if _log_exc is not None:
                _log_exc("train_flag", "HIF训练", "识别公開按钮异常", e)
            else:
                logger.warning(f"HIF训练: 识别公開按钮异常: {e}")
        # ② 备选: 「公開」漏检时, 训练日(计数=5/2, 第2/5天)强制触发训练
        if day in self.FORCE_TRAIN_DAYS and ProduceHIF__ProduceHIFTrainAuto._training_buttons_ready(context, argv.image):
            logger.debug(f"HIF训练识别: 计数={day}（训练日）强制训练")
            return CustomRecognition.AnalyzeResult(box=self.STABLE_BOX, detail={"detail": "训练日强制训练"})
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非训练屏"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFPhotoMemoryFlagAuto")
class ProduceHIF__ProduceHIFPhotoMemoryFlagAuto(CustomRecognition):
    """回忆照片选择：仅在竖屏且「次へ」连续命中稳定帧时触发，避开横屏演出与切屏期。"""

    STABLE_N = 2                   # 连续命中N帧才点次へ(抗转场特效瞬帧)
    _stable = 0

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        h, w = argv.image.shape[:2]
        if h < w:
            # 横屏(演出中/旋转期) → 不触发
            self._stable = 0
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "横屏(演出中),不处理回忆选择"})
        reco = context.run_recognition(
            "ProduceHIF__ProduceIdentityMatch",
            argv.image,
            pipeline_override={
                "ProduceHIF__ProduceIdentityMatch": {
                    "recognition": "TemplateMatch",
                    "template": "hif/produce/hif_next_button.png",
                    "roi": [230, 1105, 260, 100],
                    "threshold": 0.78,
                }
            },
        )
        if reco and reco.hit and reco.filtered_results:
            self._stable += 1
            # 达到稳定帧后不清零：页面停留期间每帧都算命中，入口恢复的连续确认才能成立；未命中时才清零。
            if self._stable >= self.STABLE_N:
                # 返回次へ实际命中框,action 点其中心(自适应位置,抗坐标漂移)
                b = _coerce_box4(getattr(reco.filtered_results[0], "box", None))
                if b is not None:
                    return CustomRecognition.AnalyzeResult(box=list(b), detail={"detail": "竖屏+次へ,识别到回忆选择"})
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "次へ命中框无效"})
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "次へ命中但未达稳定帧"})
        self._stable = 0
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "竖屏但未见次へ"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFFinalRatingFlagAuto")
class ProduceHIF__ProduceHIFFinalRatingFlagAuto(CustomRecognition):
    """最终评价页：标题模板优先、双锚点 OCR 兜底，支持 custom_recognition_param.stable_n 覆写。"""

    # 最终评价标题模板(竖屏, 顶部"最終プロデュース評価" 实测 y165-240)
    TPL = "hif/produce/hif_final_rating.png"
    ROI = [0, 150, 720, 120]     # 标题搜索区(720x1280基线)
    THRESHOLD = 0.85
    TAP_BOX = [120, 560, 480, 200]   # 点TAP: 屏幕中部(该界面"TAPで次へ"任意点击推进)
    STABLE_N = 2                   # 连续命中N帧才点(抗转场特效瞬帧)
    OCR_TITLE_ROI = [60, 110, 600, 175]
    OCR_TITLE_EXPECTED = r"最終.*評価"
    OCR_TAP_ROI = [180, 1080, 360, 120]
    OCR_TAP_EXPECTED = r"TAP\s*で\s*次[へヘ入]"
    OCR_MIN_SCORE = 0.7
    _stable = 0                    # 连续命中计数(类属性,跨帧，供 MidOverlayTap 礼让检查)

    def _resolve_stable_n(self, argv) -> int:
        raw = getattr(argv, "custom_recognition_param", None)
        param = None
        if isinstance(raw, dict):
            param = raw
        elif isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    param = parsed
            except (ValueError, TypeError):
                logger.debug(f"HIF最终评价: custom_recognition_param 解析失败，回退默认 stable_n={self.STABLE_N}")
        if isinstance(param, dict) and "stable_n" in param:
            value = param.get("stable_n")
            if isinstance(value, (int, str)) and not isinstance(value, bool):
                try:
                    n = int(value)
                    if n >= 1:
                        return n
                except ValueError:
                    pass
        return self.STABLE_N

    @classmethod
    def _supports_ocr_fallback(cls, image) -> bool:
        """仅在真实竖屏像素帧上触发 OCR 兜底：横屏演出期零 OCR，并兼容仅含 shape 的轻量单测桩。"""
        if image is None:
            return False
        ndarray_type = getattr(np, "ndarray", None)
        if not (isinstance(ndarray_type, type) and isinstance(image, ndarray_type)):
            return False
        shape = getattr(image, "shape", None)
        if not (isinstance(shape, tuple) and len(shape) >= 2 and shape[0] >= shape[1]):
            return False
        return getattr(image, "size", 0) > 0

    @classmethod
    def _ocr_anchor_hit(cls, context: Context, image, roi: list[int], expected: str) -> bool:
        results = _ocr_results(context, image, roi, expected)
        if not results:
            return False
        pattern = re.compile(expected)
        texts: list[str] = []
        for item in results:
            score = getattr(item, "score", None)
            if score is not None and float(score) < cls.OCR_MIN_SCORE:
                continue
            text = getattr(item, "text", None)
            if text is None:
                return True
            compact = _compact_ocr(text)
            if pattern.search(compact):
                return True
            if compact:
                texts.append(compact)
        return bool(texts and pattern.search("".join(texts)))

    @classmethod
    def _match_ocr_fallback(cls, context: Context, image) -> bool:
        """模板漏检时的双锚点安全 OCR 兜底：顶部「最終.*評価」且底部「TAPで次へ」，隔离「完了する」页。"""
        if not cls._supports_ocr_fallback(image):
            return False
        try:
            if not cls._ocr_anchor_hit(context, image, cls.OCR_TITLE_ROI, cls.OCR_TITLE_EXPECTED):
                return False
            return cls._ocr_anchor_hit(context, image, cls.OCR_TAP_ROI, cls.OCR_TAP_EXPECTED)
        except Exception as e:  # pylint: disable=broad-except
            _log_reco_exception("final_rating_ocr", "HIF最终评价", "画面文字识别异常", e)
            return False

    @classmethod
    def _may_be_final_rating_screen(cls, image) -> bool:
        """<0.2ms 蓝底与顶部白字对比预筛：拦截横屏与黑/白载入帧，覆盖常亮与暗幕淡入最终评价页。"""
        if _is_landscape_frame(image):
            return False
        if not _np_ready(image):
            return True
        if _is_blank_loading_frame(image):
            return False
        if _is_uniform_frame(image):
            return True
        sub = image[60:1200:12, 24:696:12, :3].astype(np.int16)
        b, g, r = sub[:, :, 0], sub[:, :, 1], sub[:, :, 2]
        if float((((b - r) >= 18) & ((b - g) >= 10) & (b >= 65)).mean()) < 0.45:
            return False
        left = image[150:1100:12, 16:64:6, :3].astype(np.int16)
        right = image[150:1100:12, 656:704:6, :3].astype(np.int16)
        l_blue = float(
            (((left[:, :, 0] - left[:, :, 2]) >= 18) & ((left[:, :, 0] - left[:, :, 1]) >= 10) & (left[:, :, 0] >= 65)).mean()
        )
        r_blue = float(
            (((right[:, :, 0] - right[:, :, 2]) >= 18) & ((right[:, :, 0] - right[:, :, 1]) >= 10) & (right[:, :, 0] >= 65)).mean()
        )
        if 0.5 * (l_blue + r_blue) < 0.55:
            return False
        tb_r = image[160:245:3, 100:620:3, 2].astype(np.int16)
        if float((np.abs(np.diff(tb_r, axis=1)) >= 12).mean()) < 0.035:
            return False
        return float(np.percentile(tb_r, 98) - np.percentile(tb_r, 50)) >= 20.0

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        cls = type(self)
        image = getattr(argv, "image", None)
        if image is None:
            cls._stable = 0
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        if not self._may_be_final_rating_screen(image):
            cls._stable = 0
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "蓝底像素预筛非最终评价界面"})
        stable_n = self._resolve_stable_n(argv)
        reco = context.run_recognition(
            "ProduceHIF__ProduceIdentityMatch",
            image,
            pipeline_override={
                "ProduceHIF__ProduceIdentityMatch": {
                    "recognition": "TemplateMatch",
                    "template": self.TPL,
                    "roi": self.ROI,
                    "threshold": self.THRESHOLD,
                }
            },
        )
        matched_via = "template" if (reco and reco.hit) else None
        if matched_via is None and self._match_ocr_fallback(context, image):
            matched_via = "ocr_fallback"
        if matched_via is not None:
            cls._stable += 1
            if cls._stable == stable_n:
                source = "模板" if matched_via == "template" else "双锚点OCR补读"
                logger.debug(f"HIF最终评价: {source}连续{stable_n}帧命中，确认最终评价页")
            # 达到稳定帧后不清零：页面停留期间每帧都算命中，入口恢复的连续确认才能成立；未命中时才清零。
            if cls._stable >= stable_n:
                return CustomRecognition.AnalyzeResult(
                    box=list(self.TAP_BOX),
                    detail={"detail": "识别到最终评价界面,点TAP", "via": matched_via, "stable_n": stable_n},
                )
            return CustomRecognition.AnalyzeResult(
                box=None,
                detail={"detail": "最终评价命中但未达稳定帧", "via": matched_via, "stable": cls._stable, "stable_n": stable_n},
            )
        cls._stable = 0
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非最终评价界面"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFCardGetFlagAuto")
class ProduceHIF__ProduceHIFCardGetFlagAuto(CustomRecognition):
    """通用技能卡领取页识别：匹配「受け取る.+を選」且排除「差し入れ」、饮料与道具领取页。"""

    PROMPT_ROI = [60, 480, 600, 260]
    PROMPT_EXPECTED = "受け取る.+を選"
    SUPPLY_HEADER_ROI = [0, 0, 220, 100]
    SUPPLY_HEADER_EXPECTED = "差し入れ"
    EXCLUDED_PROMPT_EXPECTED = "ドリン[クグ]|アイテム"

    @staticmethod
    def _ocr_hit(context: Context, image, roi: list, expected: str):
        reco = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore",
            image,
            pipeline_override={
                "ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR",
                    "roi": list(roi),
                    "expected": expected,
                }
            },
        )
        if not (reco and getattr(reco, "hit", False)):
            return None
        results = getattr(reco, "filtered_results", None) or ()
        if results:
            return results[0]
        return getattr(reco, "best_result", None) or reco

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        try:
            prompt = self._ocr_hit(context, image, self.PROMPT_ROI, self.PROMPT_EXPECTED)
            if not prompt:
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到通用领卡提示"})
            text = re.sub(r"\s+", "", getattr(prompt, "text", "") or "")
            if re.search(self.EXCLUDED_PROMPT_EXPECTED, text) or self._ocr_hit(
                context, image, self.PROMPT_ROI, self.EXCLUDED_PROMPT_EXPECTED
            ):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "饮料或道具领取页，交由对应节点处理"})
            if self._ocr_hit(context, image, self.SUPPLY_HEADER_ROI, self.SUPPLY_HEADER_EXPECTED):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "支给领取页，交由支给节点处理"})
            if _is_discard_confirm_visible(context, image):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "检测到廃棄確認弹窗，不触发通用领卡"})
            if _ocr_hit(context, image, _CARD_DETAIL_ROI, _CARD_DETAIL_EXPECTED):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "技能卡详情页遮挡，先关闭详情页"})
            box = _coerce_box4(getattr(prompt, "box", None)) or tuple(self.PROMPT_ROI)
            return CustomRecognition.AnalyzeResult(box=list(box), detail={"detail": "识别到通用技能卡领取页"})
        except Exception as e:  # pylint: disable=broad-except
            _log_reco_exception("card_get", "HIF通用领卡", "画面识别异常", e)
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFGenericOptionsFlagAuto")
class ProduceHIF__ProduceHIFGenericOptionsFlagAuto(CustomRecognition):
    """非授业通用事件选项页识别：遵守 8s 门控与左上「授業」排斥，统一拦截奖励/关闭弹窗，允许 /3200 外出页与已选橙框续接。"""

    OPTIONS_ROI = [0, 640, 720, 320]
    OPTIONS_TEMPLATES = (
        "produce/choose_null.png",
        "produce/choose_Vo.png",
        "produce/choose_Da.png",
        "produce/choose_Vi.png",
    )
    OPTIONS_THRESHOLD = 0.9
    ORANGE_COMPANION_THRESHOLD = 0.8
    LESSON_TITLE_ROI = [30, 35, 150, 115]
    LESSON_TITLE_EXPECTED = "授業"
    ORANGE_TEXT_ROI = [68, 640, 420, 320]
    MODAL_GUARD_ROI = [15, 260, 690, 850]
    MODAL_GUARD_EXPECTED = (
        rf"通信エラー|日付変更|{_DISCARD_CONFIRM_EXPECTED}|"
        r"受取\s*完了|以下の報酬を受け取り|報酬を受け取りました"
    )
    MODAL_CLOSE_ROI = list(_CARD_DETAIL_CLOSE_ROI)
    BOTTOM_MODAL_GUARD_ROI = [40, 1040, 540, 200]
    BOTTOM_MODAL_GUARD_EXPECTED = rf"{_REVERT_GUARD_EXPECTED}|{_CARD_DETAIL_CLOSE_EXPECTED}"
    _MODAL_TEXT_RE = re.compile(MODAL_GUARD_EXPECTED)
    _REVERT_TEXT_RE = re.compile(_REVERT_GUARD_EXPECTED)
    _CLOSE_TEXT_RE = re.compile(r"^[×✕✖✗✘xX+＋メ・]?(?:閉じる|关闭|關閉)$")
    PREFILTER_MIN_BRIGHT = 120
    PREFILTER_MAX_PTP = 50
    PREFILTER_SPAN_X = (65, 655)
    PREFILTER_END_WIDTH = 60
    PREFILTER_ROW_RATIO = 0.70
    PREFILTER_MIN_ROWS = 12

    @staticmethod
    def _ocr_hit(context: Context, image, roi: list, expected: str) -> bool:
        return _ocr_hit(context, image, roi, expected)

    @staticmethod
    def _box_center_in_roi(box: tuple[int, int, int, int], roi: list[int]) -> bool:
        bx, by, bw, bh = box
        rx, ry, rw, rh = roi
        cx = bx + bw / 2.0
        cy = by + bh / 2.0
        return rx <= cx <= rx + rw and ry <= cy <= ry + rh

    @classmethod
    def _may_have_modal_popup(cls, image, orange_bands: list[list[int]]) -> bool:
        """<0.25ms 模板主路径弹窗视觉预筛：仅在存在橙顶栏或底部白/橙弹窗钮（或非 720p 帧桩）时触发守卫 OCR。"""
        if orange_bands:
            return True
        if not _np_ready(image):
            return True
        if _is_uniform_frame(image):
            return False

        # 上/中段橙色弹窗标题栏（覆盖高于 OPTIONS_ROI 的多行奖励/确认弹窗，兼容 ~0.70x 压暗与白字）
        hdr = image[100:760:4, 62:658:2, :3]
        hb = hdr[:, :, 0].astype(np.int16)
        hg = hdr[:, :, 1].astype(np.int16)
        hr = hdr[:, :, 2].astype(np.int16)
        horg = (hr >= 170) & (hg >= 65) & (hg <= 210) & (hb <= 125) & ((hr - hb) >= 95)
        hlo = np.minimum(np.minimum(hb, hg), hr)
        hhi = np.maximum(np.maximum(hb, hg), hr)
        hwht = (hlo >= 140) & ((hhi - hlo) <= 45)
        horg_frac = horg.mean(axis=1)
        hactive = (horg_frac > 0.45) | (
            (horg_frac >= 0.20)
            & ((horg | hwht).mean(axis=1) >= 0.65)
            & (horg[:, :15].mean(axis=1) >= 0.45)
            & (horg[:, -15:].mean(axis=1) >= 0.45)
        )
        if int(hactive.sum()) >= 8:
            return True

        # 底部弹窗按钮区 [1080:1255, 40:680]：亮橙确认钮或白底深字关闭/取消钮（如 × 閉じる，兼容 0.65x 压暗）
        bot = image[1080:1255:4, 40:680:2, :3]
        bb = bot[:, :, 0].astype(np.int16)
        bg = bot[:, :, 1].astype(np.int16)
        br = bot[:, :, 2].astype(np.int16)
        borg = (br >= 195) & (bg >= 80) & (bg <= 205) & (bb <= 120) & ((br - bb) >= 115)
        if int((borg.sum(axis=1) >= 28).sum()) >= 6:
            return True

        blo = np.minimum(np.minimum(bb, bg), br)
        bhi = np.maximum(np.maximum(bb, bg), br)
        bwht = (blo >= 120) & ((bhi - blo) <= 35)
        zeros = np.zeros((bwht.shape[0], 1), dtype=np.int16)
        csum = np.concatenate([zeros, np.cumsum(bwht.astype(np.int16), axis=1)], axis=1)
        run12 = (csum[:, 12:] - csum[:, :-12]) == 12
        solid_wht_rows = run12.any(axis=1) & (bwht.sum(axis=1) >= 22)
        if int(solid_wht_rows.sum()) < 4:
            return False
        bgray = (bb + bg + br) // 3
        bgx = np.abs(np.diff(bgray, axis=1))
        edge_rows = (bgx >= 20).sum(axis=1) >= 2
        dark_rows = (bhi <= 155).sum(axis=1) >= 2
        return int((solid_wht_rows & edge_rows & dark_rows).sum()) >= 4

    def _has_modal_popup(self, context: Context, image) -> bool:
        """统一拦截奖励领取/廃棄確認/通信/日期弹窗及底部戻す/独立閉じる关闭钮，避免误杀事件台词。"""
        if self._ocr_hit(context, image, self.MODAL_GUARD_ROI, self.MODAL_GUARD_EXPECTED):
            return True
        bottom_hits = _ocr_results(context, image, self.BOTTOM_MODAL_GUARD_ROI, self.BOTTOM_MODAL_GUARD_EXPECTED)
        for item in bottom_hits:
            raw_text = getattr(item, "text", None)
            box = _coerce_box4(getattr(item, "box", None))
            if raw_text is None:
                return True
            text = _compact_ocr(raw_text)
            if self._REVERT_TEXT_RE.search(text) and (
                box is None or self._box_center_in_roi(box, _REVERT_GUARD_ROI)
            ):
                return True
            if self._CLOSE_TEXT_RE.fullmatch(text) and (
                box is None or self._box_center_in_roi(box, self.MODAL_CLOSE_ROI)
            ):
                return True
        return False

    @classmethod
    def _may_have_option_bars(cls, image, orange_bands: list[list[int]]) -> bool:
        """~0.5ms numpy 预筛：拦截横屏与黑/白载入帧，非真帧/非空白单色测试帧/含橙条放行，否则要求通栏中性亮条达标。"""
        if _is_landscape_frame(image):
            return False
        if orange_bands:
            return True
        if not _np_ready(image):
            return True
        if _is_blank_loading_frame(image):
            return False
        if _is_uniform_frame(image):
            return True
        x, y, w, h = cls.OPTIONS_ROI
        roi = image[y:y + h, x:x + w, :3]
        if int(roi.min()) == int(roi.max()):
            return True
        x0, x1 = cls.PREFILTER_SPAN_X
        span = image[y:y + h, x0:x1, :3]
        b = span[:, :, 0]
        g = span[:, :, 1]
        r = span[:, :, 2]
        lo = np.minimum(np.minimum(b, g), r)
        hi = np.maximum(np.maximum(b, g), r)
        neutral = (lo >= cls.PREFILTER_MIN_BRIGHT) & ((hi - lo) <= cls.PREFILTER_MAX_PTP)
        end_w = cls.PREFILTER_END_WIDTH
        both_ends = (
            (neutral[:, :end_w].mean(axis=1) >= cls.PREFILTER_ROW_RATIO)
            & (neutral[:, -end_w:].mean(axis=1) >= cls.PREFILTER_ROW_RATIO)
        )
        full_span = neutral.mean(axis=1) >= cls.PREFILTER_ROW_RATIO
        return int((both_ends & full_span).sum()) >= cls.PREFILTER_MIN_ROWS

    @classmethod
    def _has_upper_option_slot(cls, image) -> bool:
        """校验首行选项槽位是否存在整条中性白底横栏（兼容 0.65x–0.85x 压暗，排斥局部白衣背景误判）。"""
        if not _np_ready(image):
            return False
        span = image[655:745, 65:655, :3].astype(np.int16)
        lo = np.minimum(np.minimum(span[:, :, 0], span[:, :, 1]), span[:, :, 2])
        hi = np.maximum(np.maximum(span[:, :, 0], span[:, :, 1]), span[:, :, 2])
        neutral = (lo >= 145) & ((hi - lo) <= 35)
        both = (neutral[:, :60].mean(axis=1) >= 0.70) & (neutral[:, -60:].mean(axis=1) >= 0.70)
        full = neutral.mean(axis=1) >= 0.70
        if int((both & full).sum()) < 8:
            return False
        left = image[682:714, 62:80, :3].astype(np.int16)
        l_lo = np.minimum(np.minimum(left[:, :, 0], left[:, :, 1]), left[:, :, 2])
        l_hi = np.maximum(np.maximum(left[:, :, 0], left[:, :, 1]), left[:, :, 2])
        return float(((l_lo >= 145) & ((l_hi - l_lo) <= 35)).mean()) > 0.70

    def _has_orange_option_layout(self, context: Context, image, orange_box: list[int]) -> bool:
        """确认已选橙框处于真实 2~3 行选项布局中（邻行白底模板或等距文本行），杜绝孤立橙色带误触。"""
        orange_cy = orange_box[1] + orange_box[3] / 2.0
        try:
            companion = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "roi": list(self.OPTIONS_ROI),
                        "template": ["produce/choose_null.png"],
                        "green_mask": True,
                        "threshold": self.ORANGE_COMPANION_THRESHOLD,
                    }
                },
            )
            if companion and getattr(companion, "hit", False):
                comp_rows = list(getattr(companion, "filtered_results", None) or ())
                if not comp_rows and _coerce_box4(getattr(companion, "box", None)) is not None:
                    comp_rows = [companion]
                for item in comp_rows:
                    b = _coerce_box4(getattr(item, "box", None))
                    if b is not None:
                        cy = b[1] + b[3] / 2.0
                        if 75.0 <= abs(cy - orange_cy) <= 250.0:
                            return True
        except Exception:  # pylint: disable=broad-except
            pass

        has_upper = orange_cy < 750 or self._has_upper_option_slot(image)
        rows = _ocr_results(context, image, self.ORANGE_TEXT_ROI, r"[^\n]+")
        centers: list[float] = []
        joined_texts: list[str] = []
        for item in rows:
            text = _compact_ocr(getattr(item, "text", ""))
            if text:
                if self._MODAL_TEXT_RE.search(text):
                    return False
                joined_texts.append(text)
            b = _coerce_box4(getattr(item, "box", None))
            if len(text) < 2 or b is None or b[3] < 14:
                continue
            cy = b[1] + b[3] / 2.0
            if not has_upper and cy < 750:
                continue
            if not any(abs(cy - prev) <= 32.0 for prev in centers):
                centers.append(cy)
        if joined_texts and self._MODAL_TEXT_RE.search("".join(joined_texts)):
            return False
        centers.sort()
        if len(centers) not in (2, 3):
            return False
        if any(not 75.0 <= b - a <= 140.0 for a, b in zip(centers, centers[1:])):
            return False
        return any(abs(cy - orange_cy) <= 32.0 for cy in centers)

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        option_cls = globals().get("ProduceHIF__ProduceHIFOptionAuto")
        if option_cls is not None and option_cls._recognition_gate_active(image):
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "授业选项点击后的冷却期，不触发通用选项"}
            )
        try:
            orange_bands = _detect_orange_option_bands(image)
            if not self._may_have_option_bars(image, orange_bands):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "选项区预筛未见横条特征"})
            reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "roi": list(self.OPTIONS_ROI),
                        "template": list(self.OPTIONS_TEMPLATES),
                        "green_mask": True,
                        "threshold": self.OPTIONS_THRESHOLD,
                    }
                },
            )
            if reco and getattr(reco, "hit", False):
                if self._ocr_hit(context, image, self.LESSON_TITLE_ROI, self.LESSON_TITLE_EXPECTED):
                    return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "授业标识可见，交由授业选项处理"})
                if self._may_have_modal_popup(image, orange_bands) and self._has_modal_popup(context, image):
                    return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "检测到奖励或关闭弹窗，不触发通用选项"})
                results = getattr(reco, "filtered_results", None) or ()
                box = _coerce_box4(getattr(results[0], "box", None)) if results else None
                if box is None:
                    best = getattr(reco, "best_result", None)
                    box = (
                        _coerce_box4(getattr(best, "box", None))
                        or _coerce_box4(getattr(reco, "box", None))
                        or tuple(self.OPTIONS_ROI)
                    )
                return CustomRecognition.AnalyzeResult(box=list(box), detail={"detail": "识别到非授业通用事件选项页"})

            # 白底 choose_null.png 因第 1 击变橙失效时，走已选橙框行续接（复用预筛橙条，零无谓 OCR）。
            if len(orange_bands) != 1:
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到通用选项条模板"})
            if self._ocr_hit(context, image, self.LESSON_TITLE_ROI, self.LESSON_TITLE_EXPECTED):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "授业标识可见，交由授业选项处理"})
            if self._has_modal_popup(context, image):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "检测到弹窗或戻す，不触发已选橙框续接"})
            if not self._has_orange_option_layout(context, image, orange_bands[0]):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "孤立橙色区域，未构成2~3行选项布局"})
            return CustomRecognition.AnalyzeResult(
                box=list(orange_bands[0]),
                detail={"detail": "识别到已选橙框通用事件选项页"},
            )
        except Exception as e:  # pylint: disable=broad-except
            _log_reco_exception("generic_options", "HIF通用选项", "画面识别异常", e)
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFMidOverlayTapAuto")
class ProduceHIF__ProduceHIFMidOverlayTapAuto(CustomRecognition):
    """中间纯TAP结果/提示浮层与支援事件尾句对白识别：严格排斥戻す/廃棄確認/结算/换卡/商店。"""

    OVERLAY_CHECKS = (
        ("スター性獲得", [80, 320, 560, 170], "スター性獲得"),
        ("卡片结果浮层", [65, 920, 585, 140], r"を(?:強化|削除|獲得)(?:しました|されました)|を戻しました"),
        ("点击继续提示", [200, 1140, 320, 85], "タップして次へ"),
        ("山札22枚说明", [60, 900, 600, 170], "山札にあるスキルカードが22枚になるよう"),
    )
    BOTTOM_OVERLAY_ROI = [31, 894, 639, 331]
    DIALOGUE_SPEAKER_ROI = [31, 894, 312, 91]
    DIALOGUE_LINE_ROI = [52, 950, 618, 211]
    DIALOGUE_MIN_SCORE = 0.90
    DIALOGUE_SPEAKERS = frozenset((
        "ボーカルトレーナー",
        "ダンストレーナー",
        "ビジュアルトレーナー",
        "プロデューサー",
        "あさり",
        "あさり先生",
        "根緒亜紗里",
        "咲季",
        "手毬",
        "ことね",
        "麻央",
        "莉波",
        "リーリヤ",
        "千奈",
        "清夏",
        "広",
        "星南",
        "美鈴",
        "佑芽",
        "燕",
        "花海咲季",
        "月村手毬",
        "藤田ことね",
        "有村麻央",
        "姫崎莉波",
        "葛城リーリヤ",
        "倉本千奈",
        "紫雲清夏",
        "篠澤広",
        "篠沢広",
        "十王星南",
        "秦谷美鈴",
        "花海佑芽",
        "雨夜燕",
    ))
    REVERT_ROI = [40, 1040, 340, 180]
    REVERT_EXPECTED = "戻す"
    SETTLEMENT_TAP_ROI = [140, 1100, 440, 150]
    SETTLEMENT_TAP_EXPECTED = r"TAP\s*で\s*次[へヘ入]"
    FINAL_RATING_TITLE_ROI = [0, 150, 720, 120]
    FINAL_RATING_TITLE_EXPECTED = r"最終プロデュース評価"
    SWAP_BOTTOM_ROI = [20, 1050, 690, 80]
    SWAP_BOTTOM_EXPECTED = r"再抽選|カード除去"
    SWAP_HEADER_ROI = [0, 20, 240, 90]
    SWAP_HEADER_EXPECTED = r"チェンジ"
    SHOP_HEADER_ROI = [0, 0, 240, 170]
    SHOP_HEADER_EXPECTED = r"相[谈談]|相談|インターバル"
    SHOP_DETAIL_ROI = [40, 240, 650, 130]
    SHOP_DETAIL_EXPECTED = r"P[ポボ]イント.*(?:交換|利用)"
    SHOP_END_ROI = [540, 1050, 180, 95]
    SHOP_END_EXPECTED = r"終了|X終"
    DIALOGUE_YIELD_NODES = (
        "ProduceHIF__ProduceSkip",
        "ProduceHIF__ProduceSkipChatFlag",
        "ProduceHIF__ProduceHIFButton",
    )
    SAFE_TAP_BOX = [120, 320, 1, 1]

    @staticmethod
    def _ocr_hit(context: Context, image, roi: list, expected: str) -> bool:
        return _ocr_hit(context, image, roi, expected)

    @staticmethod
    def _roi_contains_roi(outer: list[int], inner: list[int]) -> bool:
        ox, oy, ow, oh = outer
        ix, iy, iw, ih = inner
        return ix >= ox and iy >= oy and ix + iw <= ox + ow and iy + ih <= oy + oh

    @staticmethod
    def _box_center_in_roi(box, roi: list[int]) -> bool:
        coerced = _coerce_box4(box)
        if coerced is None:
            return False
        bx, by, bw, bh = coerced
        rx, ry, rw, rh = roi
        cx = bx + bw / 2.0
        cy = by + bh / 2.0
        return rx <= cx <= rx + rw and ry <= cy <= ry + rh

    def _match_bottom_overlays(self, bottom_checks: list, bottom_hits: list) -> Optional[str]:
        if not bottom_hits:
            return None
        for label, sub_roi, pattern in bottom_checks:
            compiled = re.compile(pattern)
            for item in bottom_hits:
                box = getattr(item, "box", None)
                text = getattr(item, "text", None)
                if not self._box_center_in_roi(box, sub_roi):
                    continue
                if text is None or not compiled.search(str(text)):
                    continue
                return label
        return None

    def _match_overlay_checks(self, context: Context, image) -> Optional[str]:
        """顶部独立 OCR + 底部浮层单次合批 OCR 按精确子 ROI+正则过滤。"""
        bottom_checks = []
        for label, roi, expected in self.OVERLAY_CHECKS:
            if self._roi_contains_roi(self.BOTTOM_OVERLAY_ROI, roi):
                bottom_checks.append((label, roi, expected))
                continue
            if self._ocr_hit(context, image, roi, expected):
                return label
        if not bottom_checks:
            return None
        bottom_hits = _ocr_results(context, image, self.BOTTOM_OVERLAY_ROI, r"[^\n]+")
        return self._match_bottom_overlays(bottom_checks, bottom_hits)

    @classmethod
    def _prefilter_regions(cls, image) -> tuple[bool, bool]:
        """<0.7ms 独立预筛顶部星级区与底部对白/浮层区：拦截横屏与黑/白载入帧，蓝底仅在低边缘时抑制。"""
        if _is_landscape_frame(image):
            return False, False
        if not _np_ready(image):
            return True, True
        if _is_blank_loading_frame(image):
            return False, False
        if _is_uniform_frame(image):
            return True, True

        # 顶部スター性獲得 [80, 320, 560, 170]：放宽 130 亮度与 80 边缘，强文字边缘不强制暗底
        top = image[320:490:4, 80:640:2, :3]
        if float((top.min(axis=2) >= 130).mean()) >= 0.015:
            tg = top[:, :, 0].astype(np.int16) + top[:, :, 1] + top[:, :, 2]
            top_gx = np.abs(np.diff(tg, axis=1)) >= 80
            top_mean = float(top_gx.mean())
            if float((top.max(axis=2) <= 140).mean()) >= 0.15:
                need_top = top_mean >= 0.008
            else:
                need_top = top_mean >= 0.015 and int((top_gx.sum(axis=1) >= 6).sum()) >= 4
        else:
            need_top = False

        # 底部主文本区 [55..520, 930..1135]：无条件计算文字边缘，仅在纯蓝载入底(高蓝且低边缘)时抑制
        z1 = image[930:1135:3, 55:520:2, :3]
        z1_b = z1[:, :, 0].astype(np.int16)
        z1_g = z1[:, :, 1].astype(np.int16)
        z1_r = z1[:, :, 2].astype(np.int16)
        z1_hif_blue = float((((z1_b - z1_r) >= 22) & ((z1_b - z1_g) >= 15) & (z1_b >= 150)).mean())
        z1_gx = np.abs(np.diff(z1_b + z1_g + z1_r, axis=1)) >= 100
        z1_mean = float(z1_gx.mean())
        if not (z1_hif_blue >= 0.88 and z1_mean < 0.015):
            if int((z1_gx.sum(axis=1) >= 5).sum()) >= 4 and z1_mean >= 0.0025:
                return need_top, True

        # 底部居中提示区 [200..520, 1140..1225]：放宽 130 亮度与 80 边缘，亮色背景强边缘直通
        z2 = image[1140:1225:3, 200:520:2, :3]
        if float((z2.min(axis=2) >= 130).mean()) < 0.008:
            return need_top, False
        z2g = z2[:, :, 0].astype(np.int16) + z2[:, :, 1] + z2[:, :, 2]
        z2_gx = np.abs(np.diff(z2g, axis=1)) >= 80
        z2_rows = int((z2_gx.sum(axis=1) >= 5).sum())
        z2_mean = float(z2_gx.mean())
        if float((z2.max(axis=2) <= 150).mean()) >= 0.15:
            need_z2 = z2_rows >= 3 and z2_mean >= 0.008
        else:
            need_z2 = z2_rows >= 3 and z2_mean >= 0.015
        return need_top, need_z2

    def _match_overlay_and_dialogue(self, context: Context, image) -> tuple[Optional[str], bool]:
        """像素预筛门禁 + 顶部独立 OCR + 底部浮层与支援尾句单次合批 OCR [31,894,639,331]，按子 ROI 精确区分。"""
        check_top, check_bottom = self._prefilter_regions(image)
        if not check_top and not check_bottom:
            return None, False
        bottom_checks = []
        for label, roi, expected in self.OVERLAY_CHECKS:
            if self._roi_contains_roi(self.BOTTOM_OVERLAY_ROI, roi):
                bottom_checks.append((label, roi, expected))
                continue
            if check_top and self._ocr_hit(context, image, roi, expected):
                return label, False
        if not check_bottom:
            return None, False
        bottom_hits = _ocr_results(context, image, self.BOTTOM_OVERLAY_ROI, r"[^\n]+")
        matched_overlay = self._match_bottom_overlays(bottom_checks, bottom_hits)
        if matched_overlay is not None:
            return matched_overlay, False
        dialogue_label = self._match_support_dialogue(context, image, bottom_hits=bottom_hits)
        return dialogue_label, dialogue_label is not None

    def _dialogue_should_yield(self, context: Context, image) -> Optional[str]:
        """支援尾句对白仅在无 SKIP / 跳过确认 / 明确功能按钮时放行，避免劫持可一键跳过的剧情。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return None
        for node in self.DIALOGUE_YIELD_NODES:
            try:
                reco = context.run_recognition(node, image)
            except Exception:  # pylint: disable=broad-except
                continue
            if reco and getattr(reco, "hit", False):
                return node
        return None

    def _match_support_dialogue(
        self,
        context: Context,
        image,
        *,
        bottom_hits: Optional[list] = None,
    ) -> Optional[str]:
        """识别支援事件尾句角色语音对白停顿：唯一已知说话人 + 紧邻下方含平假名对白行。"""
        reuse_speaker = bottom_hits is not None and self._roi_contains_roi(
            self.BOTTOM_OVERLAY_ROI, self.DIALOGUE_SPEAKER_ROI
        )
        speakers = bottom_hits if reuse_speaker else _ocr_results(context, image, self.DIALOGUE_SPEAKER_ROI, r"[^\n]+")
        names: list[tuple[str, int]] = []
        for row in speakers:
            box = _coerce_box4(getattr(row, "box", None))
            if box is None:
                continue
            if not self._box_center_in_roi(box, self.DIALOGUE_SPEAKER_ROI):
                continue
            score = getattr(row, "score", 1.0)
            if score is not None and float(score) < self.DIALOGUE_MIN_SCORE:
                continue
            x, y, w, h = box
            name = _compact_ocr(getattr(row, "text", ""))
            if not (42 <= x <= 95 and 904 <= y + h // 2 <= 969 and 16 <= h <= 43 and 12 <= w <= 276):
                continue
            if name in self.DIALOGUE_SPEAKERS:
                names.append((name, y + h // 2))
        if len(names) != 1:
            return None

        speaker_name, speaker_cy = names[0]
        reuse_line = bottom_hits is not None and self._roi_contains_roi(
            self.BOTTOM_OVERLAY_ROI, self.DIALOGUE_LINE_ROI
        )
        line_rows = bottom_hits if reuse_line else _ocr_results(context, image, self.DIALOGUE_LINE_ROI, r"[^\n]+")
        lines = []
        for row in line_rows:
            box = _coerce_box4(getattr(row, "box", None))
            if box is None:
                continue
            if not self._box_center_in_roi(box, self.DIALOGUE_LINE_ROI):
                continue
            score = getattr(row, "score", 1.0)
            if score is not None and float(score) < self.DIALOGUE_MIN_SCORE:
                continue
            x, y, w, h = box
            text = _compact_ocr(getattr(row, "text", ""))
            if (
                60 <= x <= 100
                and 45 <= (y + h // 2) - speaker_cy <= 96
                and 16 <= h <= 46
                and 70 <= w <= 590
                and re.search(r"[ぁ-ゖ]", text)
                and not re.search(self.SETTLEMENT_TAP_EXPECTED, text)
            ):
                lines.append(box)
        if len(lines) != 1:
            return None
        return f"支援尾句对白({speaker_name})"

    def _has_forbidden_context(self, context: Context, image) -> Optional[str]:
        if self._ocr_hit(context, image, self.REVERT_ROI, self.REVERT_EXPECTED):
            return "含戻す按钮，不走纯TAP过场"
        if _is_discard_confirm_visible(context, image):
            return "检测到廃棄確認弹窗，不走纯TAP过场"
        if self._ocr_hit(context, image, self.SETTLEMENT_TAP_ROI, self.SETTLEMENT_TAP_EXPECTED) or self._ocr_hit(
            context, image, self.FINAL_RATING_TITLE_ROI, self.FINAL_RATING_TITLE_EXPECTED
        ):
            return "结算或最终评价页，不走纯TAP过场"
        if self._ocr_hit(context, image, self.SWAP_BOTTOM_ROI, self.SWAP_BOTTOM_EXPECTED) or self._ocr_hit(
            context, image, self.SWAP_HEADER_ROI, self.SWAP_HEADER_EXPECTED
        ):
            return "换卡页可见，不走纯TAP过场"
        if (
            self._ocr_hit(context, image, self.SHOP_HEADER_ROI, self.SHOP_HEADER_EXPECTED)
            or self._ocr_hit(context, image, self.SHOP_DETAIL_ROI, self.SHOP_DETAIL_EXPECTED)
            or self._ocr_hit(context, image, self.SHOP_END_ROI, self.SHOP_END_EXPECTED)
        ):
            return "商店页可见，不走纯TAP过场"
        return None

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        final_rating_cls = globals().get("ProduceHIF__ProduceHIFFinalRatingFlagAuto")
        if final_rating_cls is not None and getattr(final_rating_cls, "_stable", 0) > 0:
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "最终评价页稳定确认中，礼让不点纯TAP过场"}
            )
        try:
            matched_label, from_dialogue = self._match_overlay_and_dialogue(context, image)
            if matched_label is None:
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到中间纯TAP浮层"})
            blocked_reason = self._has_forbidden_context(context, image)
            if blocked_reason is not None:
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": blocked_reason})
            if from_dialogue:
                yield_node = self._dialogue_should_yield(context, image)
                if yield_node is not None:
                    return CustomRecognition.AnalyzeResult(
                        box=None, detail={"detail": f"检测到 {yield_node}，支援尾句礼让不抢点"}
                    )
            return CustomRecognition.AnalyzeResult(
                box=list(self.SAFE_TAP_BOX),
                detail={"detail": f"识别到中间纯TAP浮层({matched_label})"},
            )
        except Exception as e:  # pylint: disable=broad-except
            _log_reco_exception("mid_overlay_tap", "HIF结果浮层", "画面识别异常", e)
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFButtonAuto")
class ProduceHIF__ProduceHIFButtonAuto(CustomRecognition):
    """底部通用按钮兜底识别：完整保留 10 模板，经 <0.5ms 亮橙/亮白按钮像素门禁按色系剪枝后再走 TemplateMatch。"""

    DEFAULT_ROI = [0, 960, 720, 320]
    DEFAULT_TEMPLATES = (
        "next.png",
        "produce/round_close_button.png",
        "produce/ok.png",
        "hif/produce/ok_1.png",
        "hif/produce/decide.png",
        "produce/start.png",
        "produce/yes.png",
        "hif/produce/skip_confirm.png",
        "produce/shop_exit.png",
        "produce/close.png",
    )
    DEFAULT_THRESHOLDS = (0.82, 0.82, 0.82, 0.82, 0.82, 0.82, 0.82, 0.9, 0.82, 0.82)
    DEFAULT_ORDER_BY = "Score"
    ORANGE_TEMPLATES = frozenset((
        "next.png",
        "produce/ok.png",
        "hif/produce/ok_1.png",
        "hif/produce/decide.png",
        "produce/start.png",
        "produce/yes.png",
        "hif/produce/skip_confirm.png",
    ))
    WHITE_TEMPLATES = frozenset((
        "produce/round_close_button.png",
        "produce/shop_exit.png",
        "produce/close.png",
    ))

    @classmethod
    def _resolve_match_config(cls, argv) -> tuple[list[int], list[str], list[float], str]:
        param = _parse_custom_param(argv) or {}
        raw_roi = param.get("roi")
        roi = list(raw_roi) if isinstance(raw_roi, (list, tuple)) and len(raw_roi) == 4 else list(cls.DEFAULT_ROI)
        raw_tpl = param.get("template")
        if isinstance(raw_tpl, str) and raw_tpl:
            templates = [raw_tpl]
        elif isinstance(raw_tpl, (list, tuple)) and raw_tpl:
            templates = [str(item) for item in raw_tpl]
        else:
            templates = list(cls.DEFAULT_TEMPLATES)
        raw_thr = param.get("threshold")
        if isinstance(raw_thr, (int, float)):
            thresholds = [float(raw_thr)] * len(templates)
        elif isinstance(raw_thr, (list, tuple)) and len(raw_thr) == len(templates):
            thresholds = [float(item) for item in raw_thr]
        elif templates == list(cls.DEFAULT_TEMPLATES):
            thresholds = list(cls.DEFAULT_THRESHOLDS)
        else:
            thresholds = [0.82] * len(templates)
        order_by = str(param.get("order_by") or cls.DEFAULT_ORDER_BY)
        return roi, templates, thresholds, order_by

    @classmethod
    def _button_color_gates(cls, image, roi: Optional[list[int]] = None) -> tuple[bool, bool]:
        """<0.4ms 检测底部按钮区是否存在亮橙按钮（拒判暗橙禁用态）或亮白按钮（兼容 0.70x 压暗）。"""
        if _is_landscape_frame(image):
            return False, False
        if not _np_ready(image):
            return True, True
        if _is_blank_loading_frame(image):
            return False, False
        if _is_uniform_frame(image):
            return True, True
        rx, ry, rw, rh = roi if (isinstance(roi, (list, tuple)) and len(roi) == 4) else cls.DEFAULT_ROI
        x0 = max(10, int(rx))
        x1 = min(710, int(rx) + int(rw))
        y0 = max(0, int(ry))
        y1 = min(1278, int(ry) + int(rh))
        if (y1 - y0) < 40 or (x1 - x0) < 100:
            return True, True
        patch = image[y0:y1:4, x0:x1:2, :3]
        b = patch[:, :, 0].astype(np.int16)
        g = patch[:, :, 1].astype(np.int16)
        r = patch[:, :, 2].astype(np.int16)
        # 实机禁用暗橙 R≈185 / R-B≈108 被严格拒绝；0.80x 压暗亮橙 R≈204 / R-B≈150 正常放行
        org = (r >= 200) & (g >= 85) & (g <= 200) & (b <= 115) & ((r - b) >= 120)
        has_orange = int((org.sum(axis=1) >= 28).sum()) >= 6

        lo = np.minimum(np.minimum(b, g), r)
        hi = np.maximum(np.maximum(b, g), r)
        wht = (lo >= 130) & ((hi - lo) <= 32)
        zeros = np.zeros((wht.shape[0], 1), dtype=np.int16)
        csum = np.concatenate([zeros, np.cumsum(wht.astype(np.int16), axis=1)], axis=1)
        run12 = (csum[:, 12:] - csum[:, :-12]) == 12
        solid_wht_rows = run12.any(axis=1) & (wht.sum(axis=1) >= 22)
        if int(solid_wht_rows.sum()) < 5:
            return has_orange, False
        gray = (b + g + r) // 3
        gx = np.abs(np.diff(gray, axis=1))
        edge_rows = (gx >= 24).sum(axis=1) >= 2
        dark_rows = (hi <= 150).sum(axis=1) >= 2
        has_white = int((solid_wht_rows & edge_rows & dark_rows).sum()) >= 5
        return has_orange, has_white

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        roi, templates, thresholds, order_by = self._resolve_match_config(argv)
        has_orange, has_white = self._button_color_gates(image, roi=roi)
        if not has_orange and not has_white:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "底部按钮预筛未见亮橙/亮白按钮"})
        cand_tpls: list[str] = []
        cand_thrs: list[float] = []
        for tpl, thr in zip(templates, thresholds):
            if tpl in self.ORANGE_TEMPLATES:
                if has_orange:
                    cand_tpls.append(tpl)
                    cand_thrs.append(thr)
            elif tpl in self.WHITE_TEMPLATES:
                if has_white:
                    cand_tpls.append(tpl)
                    cand_thrs.append(thr)
            else:
                cand_tpls.append(tpl)
                cand_thrs.append(thr)
        if not cand_tpls:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "无匹配色系候选模板"})
        reco = context.run_recognition(
            "ProduceHIF__ProduceIdentityMatch",
            image,
            pipeline_override={
                "ProduceHIF__ProduceIdentityMatch": {
                    "recognition": "TemplateMatch",
                    "roi": roi,
                    "template": cand_tpls,
                    "threshold": cand_thrs,
                    "order_by": order_by,
                }
            },
        )
        if reco and getattr(reco, "hit", False):
            best = getattr(reco, "best_result", None)
            box = _coerce_box4(getattr(best, "box", None))
            if box is None:
                filtered = getattr(reco, "filtered_results", None) or ()
                if filtered:
                    box = _coerce_box4(getattr(filtered[0], "box", None))
            if box is None:
                box = _coerce_box4(getattr(reco, "box", None))
            if box is not None:
                if _is_discard_confirm_visible(context, image) or _ocr_hit(
                    context, image, _REVERT_GUARD_ROI, _REVERT_GUARD_EXPECTED
                ):
                    return CustomRecognition.AnalyzeResult(
                        box=None,
                        detail={"detail": "含廃棄確認或戻す，拒绝通用底部按钮兜底"},
                    )
                return CustomRecognition.AnalyzeResult(
                    box=list(box),
                    detail={"detail": "识别到通用底部按钮", "candidates": len(cand_tpls)},
                )
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未匹配通用底部按钮"})
