"""HIF 战斗进程内 ONNX 推理封装（cv2.dnn + numpy，零 maa 导入）。"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Optional, Sequence

import cv2
import numpy as np

_ENGINE_DIR = Path(__file__).resolve().parent
_EXT_DIR = _ENGINE_DIR.parent
_REPO_ROOT = _EXT_DIR.parent.parent

YOLO_INPUT_SIZE = 640
YOLO_LABELS: tuple[str, ...] = ("cards", "suggestions", "useless")
REC_TARGET_HEIGHT = 48
REC_MIN_PAD_WIDTH = 96
REC_MAX_PAD_WIDTH = 480
REC_WIDTH_STEP = 32
_SOFTMAX_ROW_SUM_TOL = 1e-2


def resolve_resource_root(base_dir: Optional[str | Path] = None) -> Path:
    """定位运行包 `resource/base` 或源码仓 `assets/resource/base`。"""
    root = Path(base_dir).resolve() if base_dir is not None else _REPO_ROOT
    for cand in (
        root / "resource" / "base",
        root / "assets" / "resource" / "base",
        _EXT_DIR / "resource" / "base",
    ):
        if (cand / "model").is_dir() or (cand / "image" / "hif").is_dir():
            return cand
    return root / "assets" / "resource" / "base"


def resolve_catalog_root(base_dir: Optional[str | Path] = None) -> Path:
    if base_dir is not None:
        cand = Path(base_dir).resolve() / "extensions" / "hif" / "catalog"
        if cand.is_dir():
            return cand
    return _EXT_DIR / "catalog"


def _letterbox_640(image: np.ndarray) -> tuple[np.ndarray, float, int, int]:
    h, w = int(image.shape[0]), int(image.shape[1])
    scale = min(float(YOLO_INPUT_SIZE) / float(w), float(YOLO_INPUT_SIZE) / float(h))
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(image[:, :, :3], (nw, nh), interpolation=cv2.INTER_LINEAR)
    pad_w = (YOLO_INPUT_SIZE - nw) // 2
    pad_h = (YOLO_INPUT_SIZE - nh) // 2
    canvas = np.full((YOLO_INPUT_SIZE, YOLO_INPUT_SIZE, 3), 114, dtype=np.uint8)
    canvas[pad_h : pad_h + nh, pad_w : pad_w + nw] = resized
    return canvas, scale, pad_w, pad_h


def decode_yolo_output(
    output: np.ndarray,
    img_shape: tuple[int, int],
    *,
    scale: Optional[float] = None,
    pad_w: Optional[int] = None,
    pad_h: Optional[int] = None,
    conf_threshold: float = 0.45,
    iou_threshold: float = 0.45,
    labels: Sequence[str] = YOLO_LABELS,
) -> list[dict]:
    """解码 cards.onnx `[1, 7, 8400]` 输出并按类别执行 NMS。"""
    arr = np.asarray(output, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.ndim != 2:
        return []
    num_classes = len(labels)
    expected_dim = 4 + num_classes
    if arr.shape[0] == expected_dim and arr.shape[1] != expected_dim:
        preds = arr.T
    elif arr.shape[1] == expected_dim:
        preds = arr
    else:
        return []

    img_h, img_w = int(img_shape[0]), int(img_shape[1])
    if img_h <= 0 or img_w <= 0:
        return []
    if scale is None or pad_w is None or pad_h is None:
        scale = min(float(YOLO_INPUT_SIZE) / float(img_w), float(YOLO_INPUT_SIZE) / float(img_h))
        nw, nh = int(round(img_w * scale)), int(round(img_h * scale))
        pad_w = (YOLO_INPUT_SIZE - nw) // 2
        pad_h = (YOLO_INPUT_SIZE - nh) // 2

    cls_scores = preds[:, 4:]
    max_scores = cls_scores.max(axis=1)
    keep = max_scores >= float(conf_threshold)
    if not bool(keep.any()):
        return []

    kept_preds = preds[keep]
    kept_cls_scores = cls_scores[keep]
    detections: list[dict] = []

    # 按类别 NMS 以保留同槽 useless 与 cards 共存供下游仲裁。
    for cls_id, label in enumerate(labels):
        c_scores = kept_cls_scores[:, cls_id]
        c_mask = c_scores >= float(conf_threshold)
        if not bool(c_mask.any()):
            continue
        c_boxes_raw = kept_preds[c_mask, :4]
        c_sc = c_scores[c_mask]

        nms_boxes: list[list[float]] = []
        nms_scores: list[float] = []
        clipped_boxes: list[list[int]] = []
        for (cx, cy, bw, bh), sc in zip(c_boxes_raw, c_sc):
            x1 = (float(cx) - float(bw) * 0.5 - float(pad_w)) / float(scale)
            y1 = (float(cy) - float(bh) * 0.5 - float(pad_h)) / float(scale)
            x2 = (float(cx) + float(bw) * 0.5 - float(pad_w)) / float(scale)
            y2 = (float(cy) + float(bh) * 0.5 - float(pad_h)) / float(scale)
            ix1 = max(0, min(img_w, int(round(x1))))
            iy1 = max(0, min(img_h, int(round(y1))))
            ix2 = max(0, min(img_w, int(round(x2))))
            iy2 = max(0, min(img_h, int(round(y2))))
            iw, ih = ix2 - ix1, iy2 - iy1
            if iw <= 0 or ih <= 0:
                continue
            nms_boxes.append([float(ix1), float(iy1), float(iw), float(ih)])
            nms_scores.append(float(sc))
            clipped_boxes.append([ix1, iy1, iw, ih])

        if not nms_boxes:
            continue
        indices = cv2.dnn.NMSBoxes(nms_boxes, nms_scores, float(conf_threshold), float(iou_threshold))
        if len(indices) == 0:
            continue
        flat_indices = np.asarray(indices).reshape(-1).tolist()
        for idx in flat_indices:
            detections.append(
                {
                    "label": str(label),
                    "box": clipped_boxes[int(idx)],
                    "score": float(nms_scores[int(idx)]),
                    "class_id": int(cls_id),
                }
            )

    detections.sort(key=lambda item: (-item["score"], item["box"][0], item["box"][1]))
    return detections


class CardsYoloDetector:
    """进程内 `cards.onnx` 检测器（保留 OpenCV 默认线程设置以避免性能回退）。"""

    def __init__(
        self,
        model_path: Optional[str | Path] = None,
        *,
        base_dir: Optional[str | Path] = None,
        conf_threshold: float = 0.45,
        iou_threshold: float = 0.45,
    ) -> None:
        if model_path is None:
            model_path = resolve_resource_root(base_dir) / "model" / "detect" / "cards.onnx"
        self.model_path = Path(model_path)
        self.conf_threshold = float(conf_threshold)
        self.iou_threshold = float(iou_threshold)
        self._net: Optional[cv2.dnn.Net] = None

    def _ensure_loaded(self) -> cv2.dnn.Net:
        if self._net is None:
            if not self.model_path.is_file():
                raise FileNotFoundError(f"cards.onnx not found: {self.model_path}")
            self._net = cv2.dnn.readNetFromONNX(str(self.model_path))
        return self._net

    def detect(
        self,
        image: np.ndarray,
        *,
        conf_threshold: Optional[float] = None,
        iou_threshold: Optional[float] = None,
    ) -> list[dict]:
        if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3 or image.size == 0:
            return []
        net = self._ensure_loaded()
        canvas, scale, pad_w, pad_h = _letterbox_640(image)
        blob = cv2.dnn.blobFromImage(
            canvas,
            scalefactor=1.0 / 255.0,
            size=(YOLO_INPUT_SIZE, YOLO_INPUT_SIZE),
            swapRB=True,
            crop=False,
        )
        net.setInput(blob)
        output = net.forward()
        return decode_yolo_output(
            output,
            (int(image.shape[0]), int(image.shape[1])),
            scale=scale,
            pad_w=pad_w,
            pad_h=pad_h,
            conf_threshold=self.conf_threshold if conf_threshold is None else float(conf_threshold),
            iou_threshold=self.iou_threshold if iou_threshold is None else float(iou_threshold),
        )


def compute_dynamic_rec_pad_width(crop_width: int, crop_height: int) -> int:
    if crop_width <= 0 or crop_height <= 0:
        return REC_MIN_PAD_WIDTH
    scaled_w = float(crop_width) * float(REC_TARGET_HEIGHT) / float(crop_height)
    ceil32 = int(math.ceil(scaled_w / float(REC_WIDTH_STEP))) * REC_WIDTH_STEP
    return max(REC_MIN_PAD_WIDTH, min(REC_MAX_PAD_WIDTH, ceil32))


def ensure_probabilities(seq_output: np.ndarray) -> np.ndarray:
    """rec.onnx 输出已过 Softmax（行和≈1），禁止二次 Softmax；仅非概率输出执行 Softmax。"""
    arr = np.asarray(seq_output, dtype=np.float32)
    if arr.ndim != 2 or arr.size == 0:
        return arr
    row_sums = arr.sum(axis=1)
    is_prob_dist = bool(
        np.all(arr >= -1e-4)
        and np.all(arr <= 1.0 + 1e-4)
        and float(np.max(np.abs(row_sums - 1.0))) <= _SOFTMAX_ROW_SUM_TOL
    )
    if is_prob_dist:
        return arr
    shifted = arr - arr.max(axis=1, keepdims=True)
    exps = np.exp(shifted)
    denom = exps.sum(axis=1, keepdims=True)
    return exps / np.maximum(denom, 1e-12)


def decode_ctc_sequence(seq_output: np.ndarray, keys: Sequence[str]) -> tuple[str, float, float]:
    """对 `[T, C]` CTC 输出贪心解码，返回 `(text, min_char_prob, mean_char_prob)`。"""
    probs = ensure_probabilities(seq_output)
    if probs.ndim != 2 or probs.shape[0] == 0:
        return "", 0.0, 0.0
    indices = probs.argmax(axis=1)
    max_probs = probs[np.arange(probs.shape[0]), indices]
    chars: list[str] = []
    char_probs: list[float] = []
    prev = 0
    key_len = len(keys)
    for raw_idx, raw_prob in zip(indices, max_probs):
        idx = int(raw_idx)
        if idx != 0 and idx != prev and idx < key_len:
            chars.append(keys[idx])
            char_probs.append(float(raw_prob))
        prev = idx
    if not chars:
        return "", 0.0, 0.0
    return "".join(chars), float(min(char_probs)), float(sum(char_probs) / len(char_probs))


def prepare_rec_tensor(
    crop_bgr: np.ndarray,
    *,
    pad_w: Optional[int] = None,
    trim_vertical: bool = True,
) -> Optional[np.ndarray]:
    """将单行 BGR 裁图预处理为 `[3, 48, pad_w]` 归一化张量（[-1, 1]）。"""
    if not isinstance(crop_bgr, np.ndarray) or crop_bgr.ndim != 3 or crop_bgr.shape[2] < 3 or crop_bgr.size == 0:
        return None
    h, w = int(crop_bgr.shape[0]), int(crop_bgr.shape[1])
    if h < 4 or w < 4:
        return None
    strip = crop_bgr[2 : max(4, h - 2), :, :3] if (trim_vertical and h >= 20) else crop_bgr[:, :, :3]
    sh, sw = int(strip.shape[0]), int(strip.shape[1])
    resolved_pad_w = compute_dynamic_rec_pad_width(sw, sh) if pad_w is None else int(pad_w)
    resolved_pad_w = max(REC_MIN_PAD_WIDTH, min(REC_MAX_PAD_WIDTH, resolved_pad_w))
    nw = max(16, min(resolved_pad_w, int(round(sw * float(REC_TARGET_HEIGHT) / float(sh)))))
    resized = cv2.resize(strip, (nw, REC_TARGET_HEIGHT), interpolation=cv2.INTER_CUBIC)
    # 右缘用裁图右列中位背景色填充，兼顾白底亮牌与炭黑底 眠気。
    bg = np.median(strip[:, -min(4, sw) :, :], axis=(0, 1)).astype(np.uint8)
    padded = np.empty((REC_TARGET_HEIGHT, resolved_pad_w, 3), dtype=np.uint8)
    padded[:] = bg
    padded[:, :nw] = resized
    arr = (padded.astype(np.float32) / 127.5) - 1.0
    return np.ascontiguousarray(arr.transpose(2, 0, 1))


class CardNameRecDecoder:
    """进程内 `rec.onnx` 单行 CTC 解码器。"""

    def __init__(
        self,
        model_path: Optional[str | Path] = None,
        keys_path: Optional[str | Path] = None,
        *,
        base_dir: Optional[str | Path] = None,
    ) -> None:
        res_root = resolve_resource_root(base_dir)
        self.model_path = Path(model_path) if model_path is not None else (res_root / "model" / "ocr" / "rec.onnx")
        self.keys_path = Path(keys_path) if keys_path is not None else (res_root / "model" / "ocr" / "keys.txt")
        self._net: Optional[cv2.dnn.Net] = None
        self._keys: Optional[tuple[str, ...]] = None

    def _ensure_loaded(self) -> tuple[cv2.dnn.Net, tuple[str, ...]]:
        if self._keys is None:
            if not self.keys_path.is_file():
                raise FileNotFoundError(f"OCR keys.txt not found: {self.keys_path}")
            lines = self.keys_path.read_text(encoding="utf-8").splitlines()
            self._keys = ("<blank>", *lines, " ")
        if self._net is None:
            if not self.model_path.is_file():
                raise FileNotFoundError(f"rec.onnx not found: {self.model_path}")
            self._net = cv2.dnn.readNetFromONNX(str(self.model_path))
        return self._net, self._keys

    def decode(
        self,
        crop_bgr: np.ndarray,
        *,
        trim_vertical: bool = True,
        pad_w: Optional[int] = None,
    ) -> tuple[str, float, float]:
        """返回 `(text, min_char_prob, mean_char_prob)`。"""
        tensor = prepare_rec_tensor(crop_bgr, pad_w=pad_w, trim_vertical=trim_vertical)
        if tensor is None:
            return "", 0.0, 0.0
        net, keys = self._ensure_loaded()
        net.setInput(tensor[None, ...])
        out = net.forward()
        seq = out[0] if out.ndim == 3 else out
        return decode_ctc_sequence(seq, keys)

    def decode_batch(
        self,
        crops_bgr: Sequence[np.ndarray],
        *,
        trim_vertical: bool = True,
    ) -> list[tuple[str, float, float]]:
        """按批内最大动态宽度对齐，单次 forward 批量解码。"""
        if not crops_bgr:
            return []
        if len(crops_bgr) == 1:
            return [self.decode(crops_bgr[0], trim_vertical=trim_vertical)]

        valid_indices: list[int] = []
        pad_widths: list[int] = []
        for idx, crop in enumerate(crops_bgr):
            if isinstance(crop, np.ndarray) and crop.ndim == 3 and crop.shape[0] >= 4 and crop.shape[1] >= 4:
                sh = max(4, int(crop.shape[0]) - 4) if (trim_vertical and crop.shape[0] >= 20) else int(crop.shape[0])
                pad_widths.append(compute_dynamic_rec_pad_width(int(crop.shape[1]), sh))
                valid_indices.append(idx)

        results: list[tuple[str, float, float]] = [("", 0.0, 0.0)] * len(crops_bgr)
        if not valid_indices:
            return results

        batch_pad_w = max(pad_widths)
        tensors = []
        kept_indices = []
        for idx in valid_indices:
            t = prepare_rec_tensor(crops_bgr[idx], pad_w=batch_pad_w, trim_vertical=trim_vertical)
            if t is not None:
                tensors.append(t)
                kept_indices.append(idx)
        if not tensors:
            return results

        net, keys = self._ensure_loaded()
        net.setInput(np.stack(tensors, axis=0))
        out = net.forward()
        for batch_i, orig_idx in enumerate(kept_indices):
            results[orig_idx] = decode_ctc_sequence(out[batch_i], keys)
        return results
