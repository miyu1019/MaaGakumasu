"""HIF 原生轻量战绩采集与 JSONL 持久化引擎（纯 Python，严格零 maa 导入）。

数据契约（供前台 HifHistoryView.cs 与诊断脚本消费）：
- 默认路径：<ROOT>/data/hif/run_history.jsonl（受更新器 PRIVATE_DIRS 保护，不随设置备份导出）；
- 完结截图：<ROOT>/data/hif/screenshots/<safe_run_id>.png（相对路径记为 screenshots/<name>.png）；
- 容量硬上限：最多 1000 条记录且文件大小 <= 2 MiB，超限时按最旧 FIFO 原子滚动裁剪并清理已淘汰记录的截图；
- 读取容错：自动跳过空行、损坏 JSON 或非对象行，不崩溃不中断任务。
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import secrets
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

HISTORY_REL_PATH = Path("data") / "hif" / "run_history.jsonl"
SCREENSHOTS_REL_DIR = Path("data") / "hif" / "screenshots"

MAX_RECORDS = 1000
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_EVENTS_PER_RUN = 128

VALID_OUTCOMES = ("win", "exam1_fail", "exam2_fail", "stopped", "error")
COMPLETION_PROGRESS_OUTCOMES = frozenset({"win", "exam1_fail", "exam2_fail"})
INFINITE_MAX_HIT_THRESHOLD = 0x7FFFFFFF  # maafw 省略 max_hit 时返回 UINT32_MAX
PROFESSIONS = ("好调", "集中", "好印象", "元気", "全力", "強気")
VALID_RANKS = (
    "S5", "S4+", "S4", "SSS+", "SSS", "SS+", "SS",
    "S+", "S", "A+", "A", "B+", "B", "C+", "C", "D", "F",
)
RANK_THRESHOLDS = (
    ("S5", 35000),
    ("S4+", 30000),
    ("S4", 26000),
    ("SSS+", 23000),
    ("SSS", 20000),
    ("SS+", 18000),
    ("SS", 16000),
    ("S+", 14500),
    ("S", 13000),
    ("A+", 11500),
    ("A", 10000),
    ("B+", 8000),
    ("B", 6000),
    ("C+", 4500),
    ("C", 3000),
    ("F", 0),
)
MAX_EVALUATION_SCORE = 99_999
RECALL_SWAP_MODES = ("skip", "first", "always")
DEFEAT_POLICIES = ("stop", "retry", "continue")

_RANK_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(S5|S4\+|S4|SSS\+|SSS|SS\+|SS|S\+|S|A\+|A|B\+|B|C\+|C|D|F)(?![A-Za-z0-9])"
)
_RANK_GLYPH_PATTERN = re.compile(r"^[SABCD45F+]+$")
_PLUS_BASE_RANKS = frozenset({"S4", "SSS", "SS", "S", "A", "B", "C"})
_VALID_RANK_SET = frozenset(VALID_RANKS)
_RANK_ORDER = {rank: idx for idx, rank in enumerate(VALID_RANKS)}
_DATE_LIKE_PATTERN = re.compile(r"(?<!\d)\d{4}[/-]\d{1,2}[/-]\d{1,2}(?!\d)")
_SCORE_TOKEN_PATTERN = re.compile(r"(?<!\d)(?:\d{1,3}(?:,\d{3})+|\d{4,8})(?!\d)")
_SAFE_FILENAME_PATTERN = re.compile(r"[^A-Za-z0-9_.-]+")

_HISTORY_LOCK = threading.RLock()


def default_repo_root() -> Path:
    """解析仓库根或运行包根目录（extensions/hif/run_history.py 向上两级）。"""
    return Path(__file__).resolve().parents[2]


def resolve_history_path(
    *,
    root: Optional[os.PathLike[str] | str] = None,
    history_path: Optional[os.PathLike[str] | str] = None,
) -> Path:
    if history_path is not None:
        return Path(history_path)
    base = Path(root) if root is not None else default_repo_root()
    return base / HISTORY_REL_PATH


def resolve_screenshots_dir(
    *,
    root: Optional[os.PathLike[str] | str] = None,
    history_path: Optional[os.PathLike[str] | str] = None,
    screenshots_dir: Optional[os.PathLike[str] | str] = None,
) -> Path:
    if screenshots_dir is not None:
        return Path(screenshots_dir)
    if history_path is not None:
        return Path(history_path).parent / "screenshots"
    base = Path(root) if root is not None else default_repo_root()
    return base / SCREENSHOTS_REL_DIR


def utc_iso_now(dt: Optional[datetime] = None) -> str:
    current = dt if dt is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    return current.strftime("%Y-%m-%dT%H:%M:%SZ")


def generate_run_id(now_utc: Optional[datetime] = None) -> str:
    return f"{utc_iso_now(now_utc)}-{secrets.token_hex(4)}"


def normalize_outcome(outcome: Optional[str], *, default: str = "error") -> str:
    if isinstance(outcome, str) and outcome in VALID_OUTCOMES:
        return outcome
    return default if default in VALID_OUTCOMES else "error"


def _coerce_optional_int(value: Any, *, min_value: Optional[int] = None) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    if min_value is not None and result < min_value:
        return min_value
    return result


def _coerce_nonneg_int(value: Any, default: int = 0) -> int:
    coerced = _coerce_optional_int(value, min_value=0)
    return coerced if coerced is not None else default


def _coerce_duration(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    if result < 0.0 or result != result:  # NaN check
        return 0.0
    return round(result, 2)


def _normalize_rank_raw(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).upper().replace("＋", "+")
    return re.sub(r"(S4|S{1,3}|[ABC])\s*\+", r"\1+", normalized)


def rank_for_score(score: Optional[int]) -> Optional[str]:
    """按官方评价分阈值表推算培育评级（0~99,999），供 OCR 缺字/残字交叉校验与兜底。"""
    if score is None or isinstance(score, bool) or score < 0 or score > MAX_EVALUATION_SCORE:
        return None
    for rank, threshold in RANK_THRESHOLDS:
        if score >= threshold:
            return rank
    return None


def parse_rank_text(text: str) -> Optional[str]:
    """从 OCR 文本中提取规范化培育评价等级（S5 到 F），避免误匹配英文单词或数字串中的单字母。"""
    if not isinstance(text, str) or not text.strip():
        return None
    normalized = _normalize_rank_raw(text)
    matches = _RANK_PATTERN.findall(normalized)
    if not matches:
        return None
    matches.sort(key=lambda item: _RANK_ORDER.get(item, len(VALID_RANKS)))
    return matches[0]


def _extract_ocr_item_fields(item: Any) -> tuple[str, Optional[list[float]], float]:
    if isinstance(item, dict):
        text = str(item.get("text") or "")
        box = item.get("box")
        score = item.get("score", item.get("confidence", 1.0))
    else:
        text = str(getattr(item, "text", "") or "")
        box = getattr(item, "box", None)
        score = getattr(item, "score", getattr(item, "confidence", 1.0))
    valid_box = [float(v) for v in box[:4]] if isinstance(box, (list, tuple)) and len(box) >= 4 else None
    try:
        conf = float(score)
    except (TypeError, ValueError):
        conf = 1.0
    return text, valid_box, conf


def combine_rank(tokens: Iterable[Any], *, min_confidence: float = 0.8) -> Optional[str]:
    """合并独立评级区域内被 OCR 拆分的字形（如 ['SS', '+'] -> 'SS+'、['S4', '+'] -> 'S4+'、['S', '5'] -> 'S5'）。

    支持两种输入：
    - 字符串序列（无框模式）：按顺序剥离空白并拼接纯评级字形串；
    - 带 box/score 的 OCR 结果序列：按 x 升序校验相邻字形间距与纵向对齐（对齐上游 settlement.py:262-274）。
    """
    raw_items = list(tokens or ())
    if not raw_items:
        return None

    if all(isinstance(item, str) for item in raw_items):
        parts = [re.sub(r"\s+", "", _normalize_rank_raw(item)) for item in raw_items if item and item.strip()]
        if not parts or not all(_RANK_GLYPH_PATTERN.fullmatch(part) for part in parts):
            return None
        joined = "".join(parts)
        return joined if joined in _VALID_RANK_SET else None

    boxed_parts: list[tuple[str, list[float]]] = []
    for item in raw_items:
        text, box, conf = _extract_ocr_item_fields(item)
        if box is None or conf < min_confidence:
            continue
        compact = re.sub(r"\s+", "", _normalize_rank_raw(text))
        if compact and _RANK_GLYPH_PATTERN.fullmatch(compact):
            boxed_parts.append((compact, box))
    if not boxed_parts:
        return None
    boxed_parts.sort(key=lambda pair: (pair[1][0], pair[1][1]))
    for (_, left_box), (_, right_box) in zip(boxed_parts, boxed_parts[1:]):
        lx, ly, lw, lh = left_box
        rx, ry, _rw, rh = right_box
        if rx - (lx + lw) > max(24.0, min(lh, rh) * 0.65):
            return None
        if abs((ly + lh / 2.0) - (ry + rh / 2.0)) > max(lh, rh) * 0.55:
            return None
    joined = "".join(part for part, _ in boxed_parts)
    return joined if joined in _VALID_RANK_SET else None


def _merge_adjacent_rank_tokens(tokens: list[str]) -> list[str]:
    """合并整页 OCR 文本列表中相邻的拆字评级（如 ['SS', '+'] -> ['SS+']、['S4', '+'] -> ['S4+']、['S', '4', '+'] -> ['S4+']）。"""
    merged: list[str] = []
    idx = 0
    total = len(tokens)
    while idx < total:
        cur_compact = re.sub(r"\s+", "", _normalize_rank_raw(tokens[idx]))
        if cur_compact == "S" and idx + 1 < total:
            nxt = re.sub(r"\s+", "", _normalize_rank_raw(tokens[idx + 1]))
            if nxt in ("4", "4+", "5"):
                combined = f"S{nxt}"
                if combined == "S4" and idx + 2 < total:
                    nxt2 = re.sub(r"\s+", "", _normalize_rank_raw(tokens[idx + 2]))
                    if nxt2 == "+":
                        merged.append("S4+")
                        idx += 3
                        continue
                merged.append(combined)
                idx += 2
                continue
        if cur_compact in _PLUS_BASE_RANKS and idx + 1 < total:
            nxt = re.sub(r"\s+", "", _normalize_rank_raw(tokens[idx + 1]))
            if nxt == "+":
                merged.append(f"{cur_compact}+")
                idx += 2
                continue
        merged.append(tokens[idx])
        idx += 1
    return merged


def parse_score_text(text: str, *, min_score: int = 100, max_score: int = 99_999_999) -> Optional[int]:
    """从 OCR 文本中提取分数值（支持全角数字、千分位逗号与紧邻中日文字符），排除日期串与过短噪点。"""
    if not isinstance(text, str) or not text.strip():
        return None
    normalized = unicodedata.normalize("NFKC", text)
    normalized = re.sub(r"\s*[,，]\s*", ",", normalized)
    cleaned = _DATE_LIKE_PATTERN.sub(" ", normalized)
    candidates: list[int] = []
    for raw in _SCORE_TOKEN_PATTERN.findall(cleaned):
        try:
            val = int(raw.replace(",", ""))
        except ValueError:
            continue
        if min_score <= val <= max_score:
            candidates.append(val)
    if not candidates:
        return None
    return max(candidates)


def _parse_final_eval_score_items(score_items: Iterable[Any], *, min_confidence: float = 0.8) -> Optional[int]:
    """解析「最終プロデュース評価」专用评分框 OCR，兼容逗号拆框（如 ['18,', '200'] -> 18200）。"""
    raw_items = list(score_items or ())
    if not raw_items:
        return None
    if all(isinstance(item, str) for item in raw_items):
        joined = "".join(re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)) for s in raw_items)
        val = parse_score_text(joined, min_score=100, max_score=MAX_EVALUATION_SCORE)
        if val is not None:
            return val
        candidates = [
            v for v in (parse_score_text(s, min_score=100, max_score=MAX_EVALUATION_SCORE) for s in raw_items)
            if v is not None
        ]
        return max(candidates) if candidates else None

    eligible_rows: list[tuple[str, Optional[list[float]]]] = []
    for item in raw_items:
        text, box, conf = _extract_ocr_item_fields(item)
        if conf < min_confidence or not text.strip():
            continue
        eligible_rows.append((text, box))
    if not eligible_rows:
        return None

    # 先按同排拼接纯数字/逗号拆框（避免 ['18,', '200'] 被误读为 200）
    numeric_boxed: list[tuple[str, list[float]]] = []
    for text, box in eligible_rows:
        compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).replace("，", ",")
        if box is not None and re.fullmatch(r"[0-9,]+", compact):
            numeric_boxed.append((compact, box))
    if len(numeric_boxed) >= 2:
        numeric_boxed.sort(key=lambda pair: (pair[1][0], pair[1][1]))
        same_row = True
        for (_, lb), (_, rb) in zip(numeric_boxed, numeric_boxed[1:]):
            lcy = lb[1] + lb[3] / 2.0
            rcy = rb[1] + rb[3] / 2.0
            if abs(lcy - rcy) > max(lb[3], rb[3], 40.0) * 0.75:
                same_row = False
                break
        if same_row:
            joined_val = parse_score_text("".join(tok for tok, _ in numeric_boxed), min_score=100, max_score=MAX_EVALUATION_SCORE)
            if joined_val is not None:
                return joined_val

    candidates = []
    for text, _box in eligible_rows:
        parsed = parse_score_text(text, min_score=100, max_score=MAX_EVALUATION_SCORE)
        if parsed is not None:
            candidates.append(parsed)
    return candidates[0] if len(candidates) == 1 else (max(candidates) if candidates else None)


def parse_final_evaluation_ocr(
    score_items: Iterable[Any],
    rank_items: Iterable[Any],
    *,
    min_confidence: float = 0.8,
) -> dict[str, Any]:
    """解析「最終プロデュース評価」专用分区 OCR（评分框 + 评级框）并按官方阈值表交叉校验。

    对齐上游 settlement.py:356-361：若评分尚未读到，评级可能仍在翻牌动画中途，
    不提前固化中途评级（返回 None 交由后续完了页补全）。
    """
    final_score = _parse_final_eval_score_items(score_items, min_confidence=min_confidence)
    if final_score is None:
        return {"final_score": None, "rank": None, "ocr_rank": None}

    rank_list = list(rank_items or ())
    ocr_rank = combine_rank(rank_list, min_confidence=min_confidence)
    if ocr_rank is None and rank_list:
        eligible_texts = []
        for item in rank_list:
            if isinstance(item, str):
                eligible_texts.append(item)
            else:
                text, _box, conf = _extract_ocr_item_fields(item)
                if conf >= min_confidence and text.strip():
                    eligible_texts.append(text)
        merged = _merge_adjacent_rank_tokens(eligible_texts)
        standalone = [
            re.sub(r"\s+", "", _normalize_rank_raw(tok))
            for tok in merged
            if re.sub(r"\s+", "", _normalize_rank_raw(tok)) in _VALID_RANK_SET
        ]
        if standalone:
            standalone.sort(key=lambda item: _RANK_ORDER.get(item, len(VALID_RANKS)))
            ocr_rank = standalone[0]
        else:
            parsed_ranks = [r for r in (parse_rank_text(tok) for tok in merged) if r is not None]
            if parsed_ranks:
                parsed_ranks.sort(key=lambda item: _RANK_ORDER.get(item, len(VALID_RANKS)))
                ocr_rank = parsed_ranks[0]

    expected_rank = rank_for_score(final_score)
    rank = expected_rank if expected_rank is not None else ocr_rank
    return {"final_score": final_score, "rank": rank, "ocr_rank": ocr_rank}


def parse_settlement_ocr(texts: Iterable[str]) -> dict[str, Any]:
    """从完结/评价页零点击 OCR 文本列表提取 final_score 与 rank。

    - 先合并相邻拆字评级（如 ["SS", "+"] -> "SS+"、["S4", "+"] -> "S4+"）；
    - 评级优先匹配整段即属于 VALID_RANKS 的独立徽章，并按 VALID_RANKS 优先级取最高评级，
      防止 1 字符噪点或子项低评压过更高评级；无独立词时回退子串匹配；
    - 评价分上限锁定 MAX_EVALUATION_SCORE（99,999），杜绝 10 万+ 考试分/粉丝票污染；
    - 结合 rank_for_score(final_score) 在缺失评级或显著残字偏差（>=2 档）时进行交叉校验修正。
    """
    cleaned_tokens = [str(item).strip() for item in (texts or ()) if item is not None and str(item).strip()]
    merged_tokens = _merge_adjacent_rank_tokens(cleaned_tokens)

    standalone_ranks: list[str] = []
    for token in merged_tokens:
        compact = re.sub(r"\s+", "", _normalize_rank_raw(token))
        if compact in _VALID_RANK_SET:
            standalone_ranks.append(compact)

    rank: Optional[str] = None
    if standalone_ranks:
        standalone_ranks.sort(key=lambda item: _RANK_ORDER.get(item, len(VALID_RANKS)))
        rank = standalone_ranks[0]
    else:
        fallback_ranks: list[str] = []
        for token in merged_tokens:
            parsed = parse_rank_text(token)
            if parsed is not None:
                fallback_ranks.append(parsed)
        if fallback_ranks:
            fallback_ranks.sort(key=lambda item: _RANK_ORDER.get(item, len(VALID_RANKS)))
            rank = fallback_ranks[0]

    scores: list[int] = []
    for token in cleaned_tokens:
        parsed_score = parse_score_text(token, min_score=1000, max_score=MAX_EVALUATION_SCORE)
        if parsed_score is not None:
            scores.append(parsed_score)
    final_score = max(scores) if scores else None

    expected_rank = rank_for_score(final_score)
    if expected_rank is not None:
        if rank is None:
            rank = expected_rank
        elif abs(_RANK_ORDER.get(rank, len(VALID_RANKS)) - _RANK_ORDER.get(expected_rank, len(VALID_RANKS))) >= 2:
            rank = expected_rank

    return {"final_score": final_score, "rank": rank}


def _compact_event(event: Any) -> Optional[dict[str, Any]]:
    if isinstance(event, dict):
        kind = str(event.get("kind") or "event").strip() or "event"
        compact: dict[str, Any] = {"kind": kind}
        for key, value in event.items():
            if key == "kind" or value is None or value == "":
                continue
            if isinstance(value, (str, int, float, bool)):
                compact[str(key)] = value
            else:
                compact[str(key)] = str(value)
        return compact
    if isinstance(event, str) and event.strip():
        return {"kind": "note", "detail": event.strip()}
    return None


def _normalize_screenshot_relpath(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().replace("\\", "/")
    if not cleaned:
        return None
    # 拒绝绝对路径或越界相对路径
    if cleaned.startswith("/") or ":" in cleaned or ".." in Path(cleaned).parts:
        return None
    return cleaned


def normalize_record(raw: dict[str, Any]) -> dict[str, Any]:
    """按 #121 契约规范化单条战绩记录，确保字段完整且类型稳定。"""
    if not isinstance(raw, dict):
        raise ValueError("战绩记录必须是 JSON 对象")
    now_iso = utc_iso_now()
    run_id = str(raw.get("run_id") or "").strip() or generate_run_id()
    started_at = str(raw.get("started_at") or "").strip() or now_iso
    finished_at = str(raw.get("finished_at") or "").strip() or now_iso
    profession = str(raw.get("profession") or "集中").strip() or "集中"
    outcome = normalize_outcome(raw.get("outcome"), default="error")
    rank_raw = raw.get("rank")
    rank = parse_rank_text(rank_raw) if isinstance(rank_raw, str) else None

    raw_events = raw.get("events")
    events: list[dict[str, Any]] = []
    if isinstance(raw_events, list):
        for item in raw_events[-MAX_EVENTS_PER_RUN:]:
            compact = _compact_event(item)
            if compact is not None:
                events.append(compact)

    return {
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_sec": _coerce_duration(raw.get("duration_sec")),
        "profession": profession,
        "outcome": outcome,
        "rank": rank,
        "final_score": _coerce_optional_int(raw.get("final_score"), min_value=0),
        "exam1_score": _coerce_optional_int(raw.get("exam1_score"), min_value=0),
        "exam1_retries": _coerce_nonneg_int(raw.get("exam1_retries"), 0),
        "exam2_score": _coerce_optional_int(raw.get("exam2_score"), min_value=0),
        "exam2_retries": _coerce_nonneg_int(raw.get("exam2_retries"), 0),
        "events": events,
        "finish_screenshot": _normalize_screenshot_relpath(raw.get("finish_screenshot")),
    }


def _serialize_line(record: dict[str, Any]) -> bytes:
    return (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _atomic_write_bytes(target_path: Path, payload: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{target_path.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp"
    tmp_path = target_path.parent / tmp_name
    try:
        with open(tmp_path, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def save_finish_screenshot(
    image: Any,
    run_id: str,
    *,
    root: Optional[os.PathLike[str] | str] = None,
    history_path: Optional[os.PathLike[str] | str] = None,
    screenshots_dir: Optional[os.PathLike[str] | str] = None,
) -> Optional[str]:
    """将完结/结算截图原子保存至 data/hif/screenshots/ 并返回相对 data/hif/ 的路径（兼容含中文路径）。"""
    if cv2 is None or image is None:
        return None
    has_imencode = hasattr(cv2, "imencode")
    has_imwrite = hasattr(cv2, "imwrite")
    if not (has_imencode or has_imwrite):
        return None
    shape = getattr(image, "shape", None)
    if not isinstance(shape, tuple) or len(shape) < 2 or shape[0] <= 0 or shape[1] <= 0:
        return None
    target_dir = resolve_screenshots_dir(root=root, history_path=history_path, screenshots_dir=screenshots_dir)
    safe_id = _SAFE_FILENAME_PATTERN.sub("_", str(run_id or "").strip()).strip("._") or generate_run_id()
    safe_id = _SAFE_FILENAME_PATTERN.sub("_", safe_id)
    filename = f"{safe_id}.png"
    target_path = target_dir / filename
    try:
        if has_imencode:
            ok, encoded = cv2.imencode(".png", image)
            if not ok or encoded is None:
                return None
            _atomic_write_bytes(target_path, encoded.tobytes())
            return f"screenshots/{filename}"
        tmp_path = target_dir / f".{safe_id}.{secrets.token_hex(4)}.tmp.png"
        target_dir.mkdir(parents=True, exist_ok=True)
        ok = cv2.imwrite(str(tmp_path), image)
        if not ok or not tmp_path.is_file():
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            return None
        os.replace(tmp_path, target_path)
        return f"screenshots/{filename}"
    except Exception:
        return None


def _cleanup_evicted_screenshots(
    data_hif_dir: Path,
    evicted_paths: Iterable[Optional[str]],
    retained_paths: set[str],
) -> int:
    screenshots_root = (data_hif_dir / "screenshots").resolve()
    removed = 0
    for rel in evicted_paths:
        if not rel or rel in retained_paths:
            continue
        normalized = _normalize_screenshot_relpath(rel)
        if not normalized:
            continue
        candidate = (data_hif_dir / normalized).resolve()
        try:
            if not candidate.is_relative_to(screenshots_root):
                continue
            if candidate.is_file():
                candidate.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def load_run_history_with_stats(
    *,
    history_path: Optional[os.PathLike[str] | str] = None,
    root: Optional[os.PathLike[str] | str] = None,
    limit: Optional[int] = None,
) -> tuple[list[dict[str, Any]], int]:
    """只读加载战绩 JSONL，自动跳过损坏行并返回 (records, corrupt_line_count)。"""
    path = resolve_history_path(root=root, history_path=history_path)
    if not path.is_file():
        return [], 0
    records: list[dict[str, Any]] = []
    corrupt = 0
    try:
        raw_text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], 0
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except ValueError:
            corrupt += 1
            continue
        if not isinstance(parsed, dict):
            corrupt += 1
            continue
        try:
            records.append(normalize_record(parsed))
        except ValueError:
            corrupt += 1
    if limit is not None:
        if limit <= 0:
            return [], corrupt
        records = records[-int(limit):]
    return records, corrupt


def load_run_history(
    *,
    history_path: Optional[os.PathLike[str] | str] = None,
    root: Optional[os.PathLike[str] | str] = None,
    limit: Optional[int] = None,
) -> list[dict[str, Any]]:
    records, _ = load_run_history_with_stats(history_path=history_path, root=root, limit=limit)
    return records


def _merge_upserted_record(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(incoming)
    if not merged.get("started_at") and existing.get("started_at"):
        merged["started_at"] = existing["started_at"]
    for key in ("rank", "final_score", "finish_screenshot", "exam1_score", "exam2_score"):
        if merged.get(key) is None and existing.get(key) is not None:
            merged[key] = existing[key]
    merged["exam1_retries"] = max(
        _coerce_nonneg_int(existing.get("exam1_retries"), 0),
        _coerce_nonneg_int(merged.get("exam1_retries"), 0),
    )
    merged["exam2_retries"] = max(
        _coerce_nonneg_int(existing.get("exam2_retries"), 0),
        _coerce_nonneg_int(merged.get("exam2_retries"), 0),
    )
    if not merged.get("events") and existing.get("events"):
        merged["events"] = list(existing["events"])
    return normalize_record(merged)


def _write_pruned_records(
    all_records: list[dict[str, Any]],
    *,
    path: Path,
    target_id: str,
    fallback_record: dict[str, Any],
    evicted_screenshots: list[Optional[str]],
    cap_records: int,
    cap_bytes: int,
) -> dict[str, Any]:
    normalized = fallback_record

    while len(all_records) > cap_records:
        dropped = all_records.pop(0)
        evicted_screenshots.append(dropped.get("finish_screenshot"))

    encoded_lines = [_serialize_line(item) for item in all_records]
    total_bytes = sum(len(line) for line in encoded_lines)
    while total_bytes > cap_bytes and len(all_records) > 1:
        dropped = all_records.pop(0)
        dropped_line = encoded_lines.pop(0)
        total_bytes -= len(dropped_line)
        evicted_screenshots.append(dropped.get("finish_screenshot"))

    if total_bytes > cap_bytes and len(all_records) == 1:
        sole = dict(all_records[0])
        events = list(sole.get("events") or [])
        while total_bytes > cap_bytes and events:
            events.pop(0)
            sole["events"] = events
            encoded_lines[0] = _serialize_line(sole)
            total_bytes = len(encoded_lines[0])
        all_records[0] = sole
        if sole.get("run_id") == target_id:
            normalized = sole

    _atomic_write_bytes(path, b"".join(encoded_lines))

    if evicted_screenshots:
        retained = {
            str(item["finish_screenshot"])
            for item in all_records
            if item.get("finish_screenshot")
        }
        _cleanup_evicted_screenshots(path.parent, evicted_screenshots, retained)

    return normalized


def append_run_record(
    record: dict[str, Any],
    *,
    history_path: Optional[os.PathLike[str] | str] = None,
    root: Optional[os.PathLike[str] | str] = None,
    max_records: int = MAX_RECORDS,
    max_bytes: int = MAX_FILE_BYTES,
) -> dict[str, Any]:
    """原子追加单条战绩记录，执行 FIFO 记录条数与字节数双上限滚动裁剪并清理已淘汰截图。"""
    normalized = normalize_record(record)
    path = resolve_history_path(root=root, history_path=history_path)
    cap_records = max(1, int(max_records))
    cap_bytes = max(256, int(max_bytes))

    with _HISTORY_LOCK:
        existing, _ = load_run_history_with_stats(history_path=path)
        all_records = [*existing, normalized]
        return _write_pruned_records(
            all_records,
            path=path,
            target_id=normalized["run_id"],
            fallback_record=normalized,
            evicted_screenshots=[],
            cap_records=cap_records,
            cap_bytes=cap_bytes,
        )


def upsert_run_record(
    record: dict[str, Any],
    *,
    history_path: Optional[os.PathLike[str] | str] = None,
    root: Optional[os.PathLike[str] | str] = None,
    max_records: int = MAX_RECORDS,
    max_bytes: int = MAX_FILE_BYTES,
) -> dict[str, Any]:
    """按 run_id 原地更新或追加战绩并执行 FIFO 裁剪。"""
    normalized = normalize_record(record)
    path = resolve_history_path(root=root, history_path=history_path)
    cap_records = max(1, int(max_records))
    cap_bytes = max(256, int(max_bytes))

    with _HISTORY_LOCK:
        existing, _ = load_run_history_with_stats(history_path=path)
        target_id = normalized["run_id"]
        matched_indices = [idx for idx, item in enumerate(existing) if item.get("run_id") == target_id]
        evicted_screenshots: list[Optional[str]] = []

        if matched_indices:
            last_idx = matched_indices[-1]
            merged = _merge_upserted_record(existing[last_idx], normalized)
            for idx in matched_indices:
                old_shot = existing[idx].get("finish_screenshot")
                if old_shot and old_shot != merged.get("finish_screenshot"):
                    evicted_screenshots.append(old_shot)
            all_records = [
                merged if idx == last_idx else item
                for idx, item in enumerate(existing)
                if idx == last_idx or idx not in matched_indices
            ]
            normalized = merged
        else:
            all_records = [*existing, normalized]

        return _write_pruned_records(
            all_records,
            path=path,
            target_id=target_id,
            fallback_record=normalized,
            evicted_screenshots=evicted_screenshots,
            cap_records=cap_records,
            cap_bytes=cap_bytes,
        )


class RunRecordBuilder:
    """跟踪单局 HIF 培育生命周期并原子落盘为一条 run_history.jsonl 记录。"""

    def __init__(
        self,
        *,
        profession: str = "集中",
        task_id: Optional[int] = None,
        run_id: Optional[str] = None,
        started_at: Optional[str] = None,
        started_monotonic: Optional[float] = None,
    ) -> None:
        self.run_id: str = run_id or generate_run_id()
        self.started_at: str = started_at or utc_iso_now()
        self._started_monotonic: float = (
            float(started_monotonic) if started_monotonic is not None else time.monotonic()
        )
        self.task_id: Optional[int] = task_id
        self.profession: str = str(profession or "集中").strip() or "集中"
        self.outcome: Optional[str] = None
        self.rank: Optional[str] = None
        self.final_score: Optional[int] = None
        self.exam1_score: Optional[int] = None
        self.exam1_retries: int = 0
        self.exam2_score: Optional[int] = None
        self.exam2_retries: int = 0
        self.events: list[dict[str, Any]] = []
        self.finish_screenshot: Optional[str] = None
        self.checkpoint_saved: bool = False
        self.finalized: bool = False

    def set_profession(self, profession: Optional[str]) -> "RunRecordBuilder":
        if isinstance(profession, str) and profession.strip():
            self.profession = profession.strip()
        return self

    def set_outcome(self, outcome: Optional[str]) -> "RunRecordBuilder":
        if outcome is None:
            self.outcome = None
        elif outcome in VALID_OUTCOMES:
            self.outcome = outcome
        return self

    def record_exam1_score(self, score: Optional[int]) -> "RunRecordBuilder":
        parsed = _coerce_optional_int(score, min_value=0)
        if parsed is not None:
            self.exam1_score = parsed
        return self

    def increment_exam1_retries(self, delta: int = 1) -> "RunRecordBuilder":
        if delta > 0:
            self.exam1_retries += int(delta)
        return self

    def record_exam2_score(self, score: Optional[int]) -> "RunRecordBuilder":
        parsed = _coerce_optional_int(score, min_value=0)
        if parsed is not None:
            self.exam2_score = parsed
        return self

    def increment_exam2_retries(self, delta: int = 1) -> "RunRecordBuilder":
        if delta > 0:
            self.exam2_retries += int(delta)
        return self

    def record_event(self, kind: str, detail: Any = "", **extra: Any) -> "RunRecordBuilder":
        entry: dict[str, Any] = {"kind": str(kind or "event").strip() or "event"}
        if detail not in (None, ""):
            entry["detail"] = detail
        for key, value in extra.items():
            if value not in (None, ""):
                entry[key] = value
        compact = _compact_event(entry)
        if compact is not None:
            self.events.append(compact)
            if len(self.events) > MAX_EVENTS_PER_RUN:
                self.events = self.events[-MAX_EVENTS_PER_RUN:]
        return self

    def set_final_evaluation(
        self,
        *,
        final_score: Optional[int] = None,
        rank: Optional[str] = None,
        finish_screenshot: Optional[str] = None,
    ) -> "RunRecordBuilder":
        parsed_score = _coerce_optional_int(final_score, min_value=0)
        if parsed_score is not None:
            self.final_score = parsed_score
        if isinstance(rank, str):
            parsed_rank = parse_rank_text(rank)
            if parsed_rank is not None:
                self.rank = parsed_rank
        rel = _normalize_screenshot_relpath(finish_screenshot)
        if rel is not None:
            self.finish_screenshot = rel
        return self

    def build(
        self,
        *,
        outcome: Optional[str] = None,
        finished_at: Optional[str] = None,
        duration_sec: Optional[float] = None,
    ) -> dict[str, Any]:
        resolved_outcome = normalize_outcome(outcome or self.outcome or "win", default="win")
        resolved_finished = finished_at or utc_iso_now()
        if duration_sec is not None:
            resolved_duration = _coerce_duration(duration_sec)
        else:
            resolved_duration = _coerce_duration(max(0.0, time.monotonic() - self._started_monotonic))
        return normalize_record(
            {
                "run_id": self.run_id,
                "started_at": self.started_at,
                "finished_at": resolved_finished,
                "duration_sec": resolved_duration,
                "profession": self.profession,
                "outcome": resolved_outcome,
                "rank": self.rank,
                "final_score": self.final_score,
                "exam1_score": self.exam1_score,
                "exam1_retries": self.exam1_retries,
                "exam2_score": self.exam2_score,
                "exam2_retries": self.exam2_retries,
                "events": list(self.events),
                "finish_screenshot": self.finish_screenshot,
            }
        )

    def save_checkpoint(
        self,
        *,
        outcome: Optional[str] = None,
        finished_at: Optional[str] = None,
        duration_sec: Optional[float] = None,
        history_path: Optional[os.PathLike[str] | str] = None,
        root: Optional[os.PathLike[str] | str] = None,
        max_records: int = MAX_RECORDS,
        max_bytes: int = MAX_FILE_BYTES,
    ) -> Optional[dict[str, Any]]:
        if self.finalized:
            return None
        record = self.build(outcome=outcome, finished_at=finished_at, duration_sec=duration_sec)
        written = upsert_run_record(
            record,
            history_path=history_path,
            root=root,
            max_records=max_records,
            max_bytes=max_bytes,
        )
        self.checkpoint_saved = True
        return written

    def flush(
        self,
        *,
        outcome: Optional[str] = None,
        finished_at: Optional[str] = None,
        duration_sec: Optional[float] = None,
        history_path: Optional[os.PathLike[str] | str] = None,
        root: Optional[os.PathLike[str] | str] = None,
        max_records: int = MAX_RECORDS,
        max_bytes: int = MAX_FILE_BYTES,
    ) -> Optional[dict[str, Any]]:
        if self.finalized:
            return None
        record = self.build(outcome=outcome, finished_at=finished_at, duration_sec=duration_sec)
        written = upsert_run_record(
            record,
            history_path=history_path,
            root=root,
            max_records=max_records,
            max_bytes=max_bytes,
        )
        self.finalized = True
        return written


class RoundProgressTracker:
    """按 task_id 隔离、run_id 幂等的单局完成计数。"""

    def __init__(self) -> None:
        self._active_task_key: Any = None
        self._completed: int = 0
        self._reported_run_ids: set[str] = set()

    @staticmethod
    def _normalize_task_key(task_id: Any) -> Any:
        return "__default__" if task_id is None else task_id

    @staticmethod
    def is_infinite_max_hit(max_hit: Optional[int]) -> bool:
        if max_hit is None or isinstance(max_hit, bool):
            return True
        return int(max_hit) <= 0 or int(max_hit) >= INFINITE_MAX_HIT_THRESHOLD

    def ensure_task(self, task_id: Any) -> bool:
        key = self._normalize_task_key(task_id)
        if self._active_task_key != key:
            self._active_task_key = key
            self._completed = 0
            self._reported_run_ids.clear()
            return True
        return False

    def reset(self) -> None:
        self._active_task_key = None
        self._completed = 0
        self._reported_run_ids.clear()

    @property
    def completed(self) -> int:
        return self._completed

    @property
    def active_task_key(self) -> Any:
        return self._active_task_key

    @property
    def reported_run_ids(self) -> frozenset[str]:
        return frozenset(self._reported_run_ids)

    def record_completion(
        self,
        *,
        task_id: Any,
        run_id: str,
        outcome: Optional[str],
        max_hit: Optional[int],
    ) -> Optional[dict[str, Any]]:
        if outcome not in COMPLETION_PROGRESS_OUTCOMES:
            return None
        clean_run_id = str(run_id or "").strip()
        if not clean_run_id:
            return None
        self.ensure_task(task_id)
        if clean_run_id in self._reported_run_ids:
            return None
        self._reported_run_ids.add(clean_run_id)
        self._completed += 1
        completed = self._completed
        is_infinite = self.is_infinite_max_hit(max_hit)
        if is_infinite:
            total = 0
            remaining = -1
            log_text = f"HIF培育次数: 已完成第 {completed} 局（无限循环）"
            focus_text = f"[color:LimeGreen]HIF本战进度：已完成第 {completed} 局（无限循环）[/color]"
        else:
            total = int(max_hit)  # type: ignore[arg-type]
            remaining = max(0, total - completed)
            log_text = f"HIF培育次数: 已完成第 {completed}/{total} 局，剩余 {remaining} 局"
            focus_text = (
                f"[color:LimeGreen]HIF本战进度：已完成第 {completed}/{total} 局，剩余 {remaining} 局[/color]"
            )
        return {
            "log_text": log_text,
            "focus_text": focus_text,
            "payload": {
                "run_id": clean_run_id,
                "completed": completed,
                "total": total,
                "remaining": remaining,
                "infinite": is_infinite,
                "outcome": outcome,
            },
        }


class RecallSwapState:
    """三态「HIF.选拔回忆」状态机（skip=不更换 / first=首局暂停手动更换 / always=每次暂停手动更换）。"""

    def __init__(self) -> None:
        self._paused_tasks: set[Any] = set()
        self._pause_counts: dict[Any, int] = {}

    @staticmethod
    def normalize_mode(mode: Optional[str]) -> str:
        mapping = {
            "skip": "skip",
            "不更换": "skip",
            "first": "first",
            "首局暂停手动更换": "first",
            "always": "always",
            "每次暂停手动更换": "always",
        }
        if isinstance(mode, str):
            return mapping.get(mode.strip(), "skip")
        return "skip"

    def should_pause(self, mode: Optional[str], task_id: Any = None) -> bool:
        normalized = self.normalize_mode(mode)
        if normalized == "skip":
            return False
        if normalized == "always":
            return True
        key = "__default__" if task_id is None else task_id
        return key not in self._paused_tasks

    def mark_paused(self, task_id: Any = None) -> int:
        key = "__default__" if task_id is None else task_id
        self._paused_tasks.add(key)
        count = self._pause_counts.get(key, 0) + 1
        self._pause_counts[key] = count
        return count

    def pause_count(self, task_id: Any = None) -> int:
        key = "__default__" if task_id is None else task_id
        return self._pause_counts.get(key, 0)

    def has_paused(self, task_id: Any = None) -> bool:
        key = "__default__" if task_id is None else task_id
        return key in self._paused_tasks

    def reset(self, task_id: Any = None) -> None:
        if task_id is None:
            self._paused_tasks.clear()
            self._pause_counts.clear()
        else:
            self._paused_tasks.discard(task_id)
            self._pause_counts.pop(task_id, None)


def _avg_and_max(values: list[int]) -> tuple[Optional[float], Optional[int]]:
    if not values:
        return None, None
    return round(sum(values) / len(values), 2), max(values)


def summarize_history(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """纯函数战绩统计聚合：局数、优胜率、本战 1/2 均分与最高分、评价分布、重开率、均耗时与分职业汇总。"""
    items = [normalize_record(rec) for rec in (records or ()) if isinstance(rec, dict)]
    total = len(items)
    outcome_counts = {outcome: 0 for outcome in VALID_OUTCOMES}
    rank_distribution: dict[str, int] = {}
    final_scores: list[int] = []
    exam1_scores: list[int] = []
    exam2_scores: list[int] = []
    durations: list[float] = []
    runs_with_retry = 0
    runs_with_exam1_retry = 0
    runs_with_exam2_retry = 0
    total_retries = 0
    by_prof_raw: dict[str, list[dict[str, Any]]] = {}

    for rec in items:
        outcome = rec["outcome"]
        outcome_counts[outcome] = outcome_counts.get(outcome, 0) + 1
        if rec["rank"]:
            rank_distribution[rec["rank"]] = rank_distribution.get(rec["rank"], 0) + 1
        if rec["final_score"] is not None:
            final_scores.append(rec["final_score"])
        if rec["exam1_score"] is not None:
            exam1_scores.append(rec["exam1_score"])
        if rec["exam2_score"] is not None:
            exam2_scores.append(rec["exam2_score"])
        durations.append(rec["duration_sec"])
        e1r = rec["exam1_retries"]
        e2r = rec["exam2_retries"]
        total_retries += e1r + e2r
        if e1r > 0:
            runs_with_exam1_retry += 1
        if e2r > 0:
            runs_with_exam2_retry += 1
        if e1r + e2r > 0:
            runs_with_retry += 1
        by_prof_raw.setdefault(rec["profession"], []).append(rec)

    final_avg, final_max = _avg_and_max(final_scores)
    exam1_avg, exam1_max = _avg_and_max(exam1_scores)
    exam2_avg, exam2_max = _avg_and_max(exam2_scores)
    avg_duration = round(sum(durations) / len(durations), 2) if durations else None

    by_profession: dict[str, dict[str, Any]] = {}
    for prof, prof_items in by_prof_raw.items():
        prof_total = len(prof_items)
        prof_wins = sum(1 for item in prof_items if item["outcome"] == "win")
        prof_scores = [item["final_score"] for item in prof_items if item["final_score"] is not None]
        p_avg, p_max = _avg_and_max(prof_scores)
        by_profession[prof] = {
            "total_runs": prof_total,
            "win_count": prof_wins,
            "win_rate": round(prof_wins / prof_total, 4) if prof_total else 0.0,
            "final_score_avg": p_avg,
            "final_score_max": p_max,
        }

    # 按评价等级从高到低排好序，方便 UI 和诊断阅读
    rank_order = {rank: idx for idx, rank in enumerate(VALID_RANKS)}
    ordered_ranks = dict(sorted(rank_distribution.items(), key=lambda pair: rank_order.get(pair[0], len(VALID_RANKS))))

    win_count = outcome_counts["win"]
    return {
        "total_runs": total,
        "win_count": win_count,
        "win_rate": round(win_count / total, 4) if total else 0.0,
        "exam1_fail_count": outcome_counts["exam1_fail"],
        "exam2_fail_count": outcome_counts["exam2_fail"],
        "stopped_count": outcome_counts["stopped"],
        "error_count": outcome_counts["error"],
        "outcome_counts": outcome_counts,
        "rank_distribution": ordered_ranks,
        "final_score_avg": final_avg,
        "final_score_max": final_max,
        "exam1_score_avg": exam1_avg,
        "exam1_score_max": exam1_max,
        "exam2_score_avg": exam2_avg,
        "exam2_score_max": exam2_max,
        "retry_rate": round(runs_with_retry / total, 4) if total else 0.0,
        "exam1_retry_rate": round(runs_with_exam1_retry / total, 4) if total else 0.0,
        "exam2_retry_rate": round(runs_with_exam2_retry / total, 4) if total else 0.0,
        "total_retries": total_retries,
        "avg_duration_sec": avg_duration,
        "by_profession": by_profession,
    }


CSV_COLUMNS = (
    "run_id",
    "started_at",
    "finished_at",
    "duration_sec",
    "profession",
    "outcome",
    "rank",
    "final_score",
    "exam1_score",
    "exam1_retries",
    "exam2_score",
    "exam2_retries",
    "events_count",
    "events",
    "finish_screenshot",
)


def export_history_csv(
    records: Iterable[dict[str, Any]],
    dest_path: Optional[os.PathLike[str] | str] = None,
) -> str:
    """导出战绩记录为 UTF-8 CSV 字符串，可选原子写入目标路径。"""
    items = [normalize_record(rec) for rec in (records or ()) if isinstance(rec, dict)]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for rec in items:
        writer.writerow(
            {
                "run_id": rec["run_id"],
                "started_at": rec["started_at"],
                "finished_at": rec["finished_at"],
                "duration_sec": rec["duration_sec"],
                "profession": rec["profession"],
                "outcome": rec["outcome"],
                "rank": rec["rank"] or "",
                "final_score": "" if rec["final_score"] is None else rec["final_score"],
                "exam1_score": "" if rec["exam1_score"] is None else rec["exam1_score"],
                "exam1_retries": rec["exam1_retries"],
                "exam2_score": "" if rec["exam2_score"] is None else rec["exam2_score"],
                "exam2_retries": rec["exam2_retries"],
                "events_count": len(rec["events"]),
                "events": json.dumps(rec["events"], ensure_ascii=False, separators=(",", ":")),
                "finish_screenshot": rec["finish_screenshot"] or "",
            }
        )
    content = buffer.getvalue()
    if dest_path is not None:
        _atomic_write_bytes(Path(dest_path), content.encode("utf-8"))
    return content


def export_history_json(
    records: Iterable[dict[str, Any]],
    dest_path: Optional[os.PathLike[str] | str] = None,
    *,
    include_summary: bool = True,
) -> str:
    """导出战绩记录为结构化 JSON 字符串，可选原子写入目标路径。"""
    items = [normalize_record(rec) for rec in (records or ()) if isinstance(rec, dict)]
    payload: dict[str, Any] = {"schema_version": 1, "records": items}
    if include_summary:
        payload["summary"] = summarize_history(items)
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if dest_path is not None:
        _atomic_write_bytes(Path(dest_path), content.encode("utf-8"))
    return content
