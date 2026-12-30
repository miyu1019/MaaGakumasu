"""HIF 战斗调试追踪记录器（JSONL + 原始 PNG，关闭时零 I/O）。"""
from __future__ import annotations

import enum
import json
import time
import zlib
import struct
from typing import Any, Callable, Optional
from pathlib import Path
from dataclasses import asdict, is_dataclass

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

DEFAULT_TRACE_SUBDIR: tuple[str, ...] = ("debug", "custom", "hif_battle_trace")
DEFAULT_MAX_TRACE_FILES: int = 200
_SAFE_EVENT_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def _sanitize_token(value: str, default: str = "event") -> str:
    cleaned = "".join(ch if ch in _SAFE_EVENT_CHARS else "_" for ch in str(value or "").strip())
    cleaned = cleaned.strip("_")
    return cleaned[:48] or default


def _to_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if np.isfinite(value) else None
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, np.generic):
        return _to_jsonable(value.item())
    if isinstance(value, np.ndarray):
        return {"shape": list(value.shape), "dtype": str(value.dtype)}
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return _to_jsonable(asdict(value))
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_to_jsonable(v) for v in value]
    return str(value)


def _encode_png_pure_python(image: np.ndarray) -> Optional[bytes]:
    if not isinstance(image, np.ndarray) or image.ndim not in (2, 3):
        return None
    if image.ndim == 2:
        h, w = image.shape
        rgb = np.repeat(image[:, :, None], 3, axis=2)
    else:
        h, w, ch = image.shape
        if ch < 3:
            return None
        rgb = image[:, :, 2::-1]
    if h <= 0 or w <= 0:
        return None
    raw = np.ascontiguousarray(rgb, dtype=np.uint8)
    stride = w * 3
    buf = bytearray((stride + 1) * h)
    mv = memoryview(raw).cast("B")
    for row in range(h):
        dst = row * (stride + 1)
        buf[dst] = 0
        src = row * stride
        buf[dst + 1 : dst + 1 + stride] = mv[src : src + stride]

    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(buf), level=1)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _encode_clean_png(image: Any) -> Optional[bytes]:
    if not isinstance(image, np.ndarray) or image.size == 0:
        return None
    if cv2 is not None and callable(getattr(cv2, "imencode", None)):
        try:
            ok, encoded = cv2.imencode(".png", image)
            if ok and encoded is not None:
                return encoded.tobytes()
        except Exception:
            pass
    return _encode_png_pure_python(image)


class BattleTraceRecorder:
    """战斗调试事件落盘器，按 max_files 裁剪 PNG。"""

    def __init__(
        self,
        *,
        debug_enabled: bool = False,
        base_dir: Optional[str | Path] = None,
        trace_dir: Optional[str | Path] = None,
        run_id: Optional[str] = None,
        max_files: int = DEFAULT_MAX_TRACE_FILES,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.debug_enabled: bool = bool(debug_enabled)
        valid_max = isinstance(max_files, int) and not isinstance(max_files, bool)
        self.max_files: int = max(1, int(max_files)) if valid_max else DEFAULT_MAX_TRACE_FILES
        self._clock = clock or time.time
        if trace_dir is not None:
            self.trace_dir = Path(trace_dir)
        else:
            root = Path(base_dir) if base_dir is not None else Path.cwd()
            self.trace_dir = root.joinpath(*DEFAULT_TRACE_SUBDIR)
        raw_id = run_id if run_id is not None else f"battle_{time.time_ns()}"
        self.run_id: str = _sanitize_token(raw_id, default="battle")
        self.jsonl_path: Path = self.trace_dir / f"{self.run_id}.jsonl"
        self._seq: int = 0
        self.written_events: int = 0
        self.written_images: int = 0

    def record(
        self,
        event: str,
        *,
        state: Optional[str] = None,
        prev_state: Optional[str] = None,
        stage_mode: Optional[str] = None,
        reason: Optional[str] = None,
        payload: Optional[dict[str, Any]] = None,
        image: Optional[np.ndarray] = None,
    ) -> Optional[dict[str, Any]]:
        """记录事件；debug_enabled=False 时不写盘。"""
        if not self.debug_enabled:
            return None
        self._seq += 1
        seq = self._seq
        event_tag = _sanitize_token(event, default="event")
        image_name: Optional[str] = None
        if image is not None:
            image_name = self._save_frame_png(seq, event_tag, image)

        entry: dict[str, Any] = {
            "seq": seq,
            "ts": round(float(self._clock()), 6),
            "run_id": self.run_id,
            "event": str(event),
            "state": _to_jsonable(state),
            "prev_state": _to_jsonable(prev_state),
            "stage_mode": _to_jsonable(stage_mode),
            "reason": reason,
            "image_file": image_name,
            "payload": _to_jsonable(payload or {}),
        }
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
            with self.jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
            self.written_events += 1
        except OSError:
            return None
        return entry

    def _save_frame_png(self, seq: int, event_tag: str, image: np.ndarray) -> Optional[str]:
        encoded = _encode_clean_png(image)
        if encoded is None:
            return None
        filename = f"{self.run_id}_{seq:06d}_{event_tag}.png"
        target = self.trace_dir / filename
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            target.write_bytes(encoded)
            self.written_images += 1
        except OSError:
            return None
        self._prune_png_quota(keep_target=target)
        return filename

    def _prune_png_quota(self, *, keep_target: Path) -> None:
        if self.max_files <= 0:
            return
        try:
            keep_norm = str(keep_target.resolve()).lower()
            others: list[tuple[int, str, Path]] = []
            for entry in self.trace_dir.iterdir():
                if entry.suffix.lower() != ".png":
                    continue
                try:
                    if str(entry.resolve()).lower() == keep_norm or not entry.is_file():
                        continue
                    others.append((entry.stat().st_mtime_ns, entry.name, entry))
                except OSError:
                    continue
            limit_others = self.max_files - 1
            if len(others) > limit_others:
                others.sort(key=lambda item: (item[0], item[1]))
                for _, _, stale in others[: len(others) - limit_others]:
                    try:
                        stale.unlink()
                    except OSError:
                        continue
        except OSError:
            pass
