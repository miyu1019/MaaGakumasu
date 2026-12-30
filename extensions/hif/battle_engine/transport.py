"""HIF 战斗引擎传输层抽象与 MaaFW 薄适配（零 maa 导入）。"""
from __future__ import annotations

import time
from typing import Any, Callable, Optional, Protocol, Sequence, runtime_checkable
from dataclasses import field, dataclass

import numpy as np

from extensions.hif.ui_vision import coerce_box4, coerce_coords

PRODUCE_FRAME_SIZE: tuple[int, int] = (720, 1280)
DEFAULT_NETWORK_RETRY_MAX_SECONDS: float = 300.0
DEFAULT_NETWORK_RETRY_SLEEP_SECONDS: float = 3.0
DEFAULT_SLEEP_STEP_SECONDS: float = 0.05


class BattleTransportError(RuntimeError):
    """传输层不可恢复错误。"""


class NetworkRetryTimeoutError(BattleTransportError):
    """通信重试超过墙钟上限。"""


@runtime_checkable
class BattleTransport(Protocol):
    """战斗引擎传输协议（720x1280 基准坐标）。"""

    def screencap(self) -> np.ndarray:
        ...

    def click(self, x: int, y: int) -> bool:
        ...

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration: int = 650,
        *,
        end_hold: int = 0,
    ) -> bool:
        ...

    def is_stopping(self) -> bool:
        ...

    def run_ocr_fallback(
        self,
        image: np.ndarray,
        roi: Sequence[int],
        expected: str = r"[^\n]+",
        *,
        node_name: str = "ProduceHIF__ProduceIdentityName",
        **extra: Any,
    ) -> Any:
        ...

    def now(self) -> float:
        ...

    def sleep(self, seconds: float) -> Any:
        ...


@dataclass
class _SwipeActionParam:
    """字段对齐 maafw 5.16.1 JSwipe，避免导入 maa。"""

    starting: int = 0
    begin: list[int] = field(default_factory=lambda: [0, 0, 1, 1])
    begin_offset: tuple[int, int, int, int] = (0, 0, 0, 0)
    end: list[list[int]] = field(default_factory=lambda: [[0, 0, 1, 1]])
    end_offset: list[tuple[int, int, int, int]] = field(default_factory=lambda: [(0, 0, 0, 0)])
    end_hold: list[int] = field(default_factory=lambda: [0])
    duration: list[int] = field(default_factory=lambda: [200])
    only_hover: bool = False
    contact: int = 0
    pressure: int = 1


def scale_point(
    x: int,
    y: int,
    source_size: Optional[tuple[int, int]] = None,
    *,
    base_size: tuple[int, int] = PRODUCE_FRAME_SIZE,
) -> tuple[int, int]:
    """将 720x1280 基准坐标按 source_size 等比换算。"""
    size = coerce_coords(source_size, min_len=2)
    if size is None:
        return int(x), int(y)
    src_w, src_h = size[0], size[1]
    base_w, base_h = int(base_size[0]), int(base_size[1])
    if src_w <= 0 or src_h <= 0 or (src_w == base_w and src_h == base_h):
        return int(x), int(y)
    return int(round(x * src_w / base_w)), int(round(y * src_h / base_h))


def network_dialog_possible(image: Any) -> bool:
    """预筛 720x1280 橙色网络弹窗标题带，避免常规帧触发识别。"""
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3:
        return False
    h, w = image.shape[:2]
    if h < 1000 or w < 660:
        return False
    band = image[945:1000, 40:660, :3]
    orange = (band[:, :, 2] > 200) & (band[:, :, 1] > 100) & (band[:, :, 0] < 180)
    return bool(orange.size > 0 and float(orange.mean()) > 0.6)


class MaaBattleTransport:
    """以 duck-typing 适配 MaaFW context/controller（零 maa 导入）。"""

    def __init__(
        self,
        context: Any = None,
        controller: Any = None,
        *,
        clock: Optional[Callable[[], float]] = None,
        sleeper: Optional[Callable[[float], Any]] = None,
        stopping_fn: Optional[Callable[[], bool]] = None,
        network_retry_handler: Optional[Callable[[Any, np.ndarray], bool]] = None,
        source_size: Optional[tuple[int, int]] = None,
        max_retry_seconds: float = DEFAULT_NETWORK_RETRY_MAX_SECONDS,
        retry_sleep_seconds: float = DEFAULT_NETWORK_RETRY_SLEEP_SECONDS,
        sleep_step_seconds: float = DEFAULT_SLEEP_STEP_SECONDS,
    ) -> None:
        self._context = context
        self._controller = controller
        self._clock = clock or time.monotonic
        self._sleeper = sleeper
        self._stopping_fn = stopping_fn
        self._network_retry_handler = network_retry_handler
        self._source_size = source_size
        self._max_retry_seconds = max(0.0, float(max_retry_seconds))
        self._retry_sleep_seconds = max(0.0, float(retry_sleep_seconds))
        self._sleep_step_seconds = max(0.005, float(sleep_step_seconds))
        self.network_paused_seconds: float = 0.0
        self.last_screencap_ms: float = 0.0

    @property
    def controller(self) -> Any:
        if self._controller is not None:
            return self._controller
        tasker = getattr(self._context, "tasker", None)
        return getattr(tasker, "controller", None)

    def now(self) -> float:
        return float(self._clock())

    def is_stopping(self) -> bool:
        if self._stopping_fn is not None:
            return bool(self._stopping_fn())
        tasker = getattr(self._context, "tasker", None)
        return bool(getattr(tasker, "stopping", False))

    def sleep(self, seconds: float) -> bool:
        if self.is_stopping():
            return False
        duration = float(seconds)
        if duration <= 0.0:
            return True
        if self._sleeper is not None:
            self._sleeper(duration)
            return not self.is_stopping()
        remaining = duration
        step = self._sleep_step_seconds
        while remaining > 1e-9:
            if self.is_stopping():
                return False
            chunk = min(step, remaining)
            time.sleep(chunk)
            remaining -= chunk
        return not self.is_stopping()

    def _raw_screencap(self) -> np.ndarray:
        ctrl = self.controller
        post_screencap = getattr(ctrl, "post_screencap", None)
        if not callable(post_screencap):
            raise BattleTransportError("MaaBattleTransport 缺少可用 controller.post_screencap()")
        t0 = self.now()
        job = post_screencap()
        wait = getattr(job, "wait", None)
        if callable(wait):
            job = wait()
        getter = getattr(job, "get", None)
        image = getter() if callable(getter) else job
        self.last_screencap_ms = max(0.0, (self.now() - t0) * 1000.0)
        return image

    def _try_handle_network_dialog(self, image: Any) -> bool:
        if self.is_stopping():
            return False
        if self._network_retry_handler is not None:
            return bool(self._network_retry_handler(self._context, image))
        if not network_dialog_possible(image):
            return False
        run_reco = getattr(self._context, "run_recognition", None)
        if not callable(run_reco):
            return False
        reco = run_reco("ProduceHIF__ProduceNetworkRetry", image)
        if not (reco and getattr(reco, "hit", False)):
            return False
        box = coerce_box4(getattr(reco, "box", None), require_positive=True)
        if box is None:
            return False
        if not self.click(box[0] + box[2] // 2, box[1] + box[3] // 2):
            return False
        self.sleep(self._retry_sleep_seconds)
        return True

    def screencap(self, *, max_retry_seconds: Optional[float] = None) -> np.ndarray:
        limit = self._max_retry_seconds if max_retry_seconds is None else max(0.0, float(max_retry_seconds))
        started = self.now()
        image = self._raw_screencap()
        retrying = False
        try:
            while not self.is_stopping():
                over_budget = limit > 0.0 and (self.now() - started) >= limit
                if not self._try_handle_network_dialog(image):
                    break
                retrying = True
                if self.is_stopping():
                    break
                if over_budget or (limit > 0.0 and (self.now() - started) >= limit):
                    raise NetworkRetryTimeoutError(f"HIF通信错误持续超过{limit:.0f}秒未恢复，安全停止")
                image = self._raw_screencap()
        finally:
            if retrying:
                self.network_paused_seconds += max(0.0, self.now() - started)
        return image

    def click(self, x: int, y: int) -> bool:
        if self.is_stopping():
            return False
        ctrl = self.controller
        post_click = getattr(ctrl, "post_click", None)
        if not callable(post_click):
            return False
        sx, sy = scale_point(int(x), int(y), self._source_size)
        job = post_click(sx, sy)
        wait = getattr(job, "wait", None)
        if callable(wait):
            job = wait()
        return getattr(job, "succeeded", True) is not False

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration: int = 650,
        *,
        end_hold: int = 0,
    ) -> bool:
        if self.is_stopping():
            return False
        sx1, sy1 = scale_point(int(x1), int(y1), self._source_size)
        sx2, sy2 = scale_point(int(x2), int(y2), self._source_size)
        dur = max(1, int(duration))
        hold_ms = int(end_hold) if isinstance(end_hold, (int, float)) and not isinstance(end_hold, bool) and end_hold > 0 else 0
        if hold_ms > 0:
            run_direct = getattr(self._context, "run_action_direct", None)
            if callable(run_direct):
                param = _SwipeActionParam(
                    begin=[sx1, sy1, 1, 1],
                    end=[[sx2, sy2, 1, 1]],
                    duration=[dur],
                    end_hold=[hold_ms],
                )
                try:
                    detail = run_direct("Swipe", param)
                except TypeError:
                    detail = None
                else:
                    return bool(detail) and getattr(detail, "success", True) is not False
        ctrl = self.controller
        post_swipe = getattr(ctrl, "post_swipe", None)
        if not callable(post_swipe):
            return False
        job = post_swipe(sx1, sy1, sx2, sy2, dur)
        wait = getattr(job, "wait", None)
        if callable(wait):
            job = wait()
        return getattr(job, "succeeded", True) is not False

    def run_ocr_fallback(
        self,
        image: np.ndarray,
        roi: Sequence[int],
        expected: str = r"[^\n]+",
        *,
        node_name: str = "ProduceHIF__ProduceIdentityName",
        **extra: Any,
    ) -> Any:
        if self.is_stopping():
            return None
        run_reco = getattr(self._context, "run_recognition", None)
        if not callable(run_reco):
            return None
        parsed_roi = coerce_box4(roi, require_positive=False)
        if parsed_roi is None:
            return None
        roi_list = list(parsed_roi)
        return run_reco(
            node_name,
            image,
            pipeline_override={
                node_name: {
                    "recognition": "OCR",
                    "roi": roi_list,
                    "expected": expected,
                    **extra,
                }
            },
        )
