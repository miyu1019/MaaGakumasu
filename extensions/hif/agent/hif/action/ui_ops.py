"""HIF 共用 OCR 与可中断点击封装：收口各动作模块中重复的 OCR 读取、定位点击与稳定确认点击。"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable, Optional

from utils import logger

from . import common

if TYPE_CHECKING:
    from maa.context import Context

SCORE_NODE = "ProduceHIF__ProduceRecognitionScore"


def read_ocr_results(
    context: Context,
    image,
    roi: list,
    expected: str = r"[^\n]+",
    *,
    log_label: str = "HIF",
    node: str = SCORE_NODE,
) -> list:
    """运行单次 ROI OCR 并返回 filtered_results；异常或未命中返回空列表。"""
    if common._hif_stopping(context):
        return []
    try:
        reco = context.run_recognition(
            node,
            image,
            pipeline_override={
                node: {
                    "recognition": "OCR",
                    "roi": roi,
                    "expected": expected,
                }
            },
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug(f"{log_label}: OCR异常 roi={roi} exc={exc!r}")
        logger.warning(f"{log_label}: 文字识别异常: {exc}")
        return []
    if not (reco and reco.hit and reco.filtered_results):
        return []
    return list(reco.filtered_results)


def read_ocr(
    context: Context,
    image,
    roi: list,
    expected: str,
    *,
    log_label: str = "HIF",
    node: str = SCORE_NODE,
) -> str:
    """读取 ROI 内全部匹配文字并拼接；未命中或停止时返回空字符串。"""
    results = read_ocr_results(context, image, roi, expected, log_label=log_label, node=node)
    return "".join(getattr(result, "text", "") or "" for result in results)


def _perform_click(context: Context, pos, delay: float, click_fn: Optional[Callable]) -> bool:
    if common._hif_stopping(context):
        return False
    if click_fn is not None:
        result = click_fn(context, pos, delay=delay)
        return not common._hif_stopping(context) if result is None else bool(result)
    return common.click_running(context, int(pos[0]), int(pos[1]), delay=delay)


def click_ocr_or_fallback(
    context: Context,
    image,
    roi: list,
    expected: str,
    fallback,
    label: str,
    *,
    log_label: str = "HIF",
    delay: float = 0.8,
    click_fn: Optional[Callable] = None,
    sort_by_x: bool = False,
) -> bool:
    """优先点击 OCR 命中框中心；未命中回退指定坐标；收到停止请求时直接返回 False。"""
    if common._hif_stopping(context):
        return False
    results = read_ocr_results(context, image, roi, expected, log_label=log_label)
    if common._hif_stopping(context):
        return False
    if results:
        if sort_by_x:
            results.sort(key=lambda item: item.box[0])
        box = results[0].box
        pos = (box[0] + box[2] // 2, box[1] + box[3] // 2)
        logger.debug(f"{log_label}: 点击{label} @ {pos}")
        logger.info(f"{log_label}: 点击{label}")
        return _perform_click(context, pos, delay, click_fn)
    logger.debug(f"{log_label}: 未识别到{label}，回退点击 @ {fallback}")
    logger.info(f"{log_label}: 未识别到{label}按钮，点击默认位置")
    return _perform_click(context, fallback, delay, click_fn)


def click_required_ocr(
    context: Context,
    roi: list,
    expected: str,
    label: str,
    *,
    log_label: str = "HIF",
    timeout: float = 6.0,
    stable_count: int = 2,
    poll_interval: float = 0.25,
    delay: float = 0.8,
    click_fn: Optional[Callable] = None,
    raise_on_stop: bool = False,
) -> bool:
    """连续多帧稳定识别到目标按钮后才点击；用于不可逆操作，不使用坐标兜底。"""
    deadline = time.monotonic() + timeout
    stable = 0
    last_box = None
    while time.monotonic() < deadline:
        if raise_on_stop:
            common.check_stop(context)
        elif common._hif_stopping(context):
            return False
        image = common._hif_nonbattle_screencap(context)
        if raise_on_stop:
            common.check_stop(context)
        elif common._hif_stopping(context):
            return False
        results = read_ocr_results(context, image, roi, expected, log_label=log_label)
        if results:
            last_box = results[0].box
            stable += 1
            if stable >= stable_count:
                if raise_on_stop:
                    common.check_stop(context)
                pos = (last_box[0] + last_box[2] // 2, last_box[1] + last_box[3] // 2)
                logger.debug(f"{log_label}: 点击{label} @ {pos}")
                logger.info(f"{log_label}: 点击{label}")
                return _perform_click(context, pos, delay, click_fn)
        else:
            stable = 0
            last_box = None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if not common.wait_running(context, min(poll_interval, remaining)):
            if raise_on_stop:
                common.check_stop(context)
            return False
    logger.warning(f"{log_label}: 超时未识别到{label}，取消点击")
    return False
