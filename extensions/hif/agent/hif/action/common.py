"""HIF 动作共用：路径常量、错误类型、日期中断装饰器、截图/网络重试/安全场景/安全停止等工具函数（不导入 maa）。"""
from __future__ import annotations

import os
import re
import copy
import json
import math
import stat
import time
import hashlib
import threading
import contextlib
import unicodedata
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass, field

import numpy as np

# cv2 可选，缺失时相关视觉辅助降级。
try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from typing import TYPE_CHECKING, NamedTuple, Optional
from pathlib import Path
from functools import wraps

from utils import logger

if TYPE_CHECKING:
    from maa.context import Context

from extensions.hif import strategy_v2 as _strategy_v2
from extensions.hif.recovery import state as _hif_recovery

BASE_DIR = str(Path(__file__).resolve().parents[5])
EXT_DIR = os.path.join(BASE_DIR, "extensions", "hif")
CARDS_PRIORITY_CONFIG_PATH = os.path.join(BASE_DIR, "config", "hif", "cards_priority.json")
STRATEGY_V2_CONFIG_PATH = os.path.join(BASE_DIR, "config", "hif", "strategy_v2.json")
STRATEGY_SNAPSHOT_NODE = "ProduceHIF__StrategySnapshotFlag"
HIF_PRIORITY_CATALOG_PATH = os.path.join(EXT_DIR, "catalog", "hif_priority_card_catalog.json")
HIF_DRINK_CATALOG_PATH = os.path.join(EXT_DIR, "catalog", "hif_drink_catalog.json")
HIF_DRINK_PROFILES_PATH = os.path.join(BASE_DIR, "config", "hif", "hif_drink_profiles.json")
HIF_CARD_RENAMES_PATH = os.path.join(EXT_DIR, "catalog", "hif_card_renames.json")
PRODUCE_FRAME_SIZE = (720, 1280)

_INITIAL_BASE_DIR = BASE_DIR
_INITIAL_STRATEGY_V2_PATH = STRATEGY_V2_CONFIG_PATH

_TASK_SNAPSHOT_MAX_ENTRIES = 8
_SNAPSHOT_READ_RETRIES = 3
_SNAPSHOT_READ_RETRY_DELAY = 0.03
_LAST_GOOD_STRATEGY_MAX_ENTRIES = 32
# 50ms 覆盖 Windows NTFS 15.6ms 时间戳粒度，防同刻度同字节覆写命中陈旧 mtime 缓存。
_STRATEGY_MTIME_RACY_NS = 50_000_000
_TRANSIENT_STRATEGY_READ_ERRORS = (OSError, json.JSONDecodeError, UnicodeDecodeError)


class _LastGoodStrategyEntry(NamedTuple):
    mtime_ns: int
    size: int
    sha256: str
    doc: dict


_TASK_STRATEGY_LOCK = threading.RLock()
_TASK_STRATEGY_CACHE: "OrderedDict[tuple[int, str], dict]" = OrderedDict()
_TASK_STAMINA_MAX_CACHE: "OrderedDict[tuple[int, str], int]" = OrderedDict()
_TASK_BATTLE_SESSION_CACHE: "OrderedDict[tuple[int, str], dict]" = OrderedDict()
_CURRENT_TASK_ID: ContextVar[Optional[int]] = ContextVar("hif_current_task_id", default=None)

_LAST_GOOD_STRATEGY_LOCK = threading.RLock()
_LAST_GOOD_STRATEGY_CACHE: "OrderedDict[str, _LastGoodStrategyEntry]" = OrderedDict()
_LAST_GOOD_STRATEGY_META: dict[str, int] = {}
_LAST_GOOD_WARNED_FAILURE: dict[str, tuple[Optional[int], Optional[int], str]] = {}
_LAST_GOOD_STRATEGY_CLEAR_GEN = 0


def hif_resource_root() -> Path:
    """解析 HIF 运行时资源目录：运行包优先 resource/base，源码仓用 assets/resource/base。"""
    root = Path(BASE_DIR)
    ext = Path(EXT_DIR)
    runtime = root / "resource" / "base"
    if runtime.is_dir():
        return runtime
    for candidate in (
        root / "assets" / "resource" / "base",
        ext / "resource" / "base",
        ext.parent.parent / "assets" / "resource" / "base",
    ):
        if (candidate / "image" / "hif").is_dir():
            return candidate
    return root / "assets" / "resource" / "base"


def hif_tasks_root() -> Path:
    """解析任务目录：运行包优先 tasks，源码仓用 assets/tasks。"""
    root = Path(BASE_DIR)
    ext = Path(EXT_DIR)
    runtime = root / "tasks"
    if runtime.is_dir():
        return runtime
    for candidate in (
        root / "assets" / "tasks",
        ext / "tasks",
        ext.parent.parent / "assets" / "tasks",
    ):
        if (candidate / "produce_hif.json").is_file():
            return candidate
    return root / "assets" / "tasks"


def hif_lang_root() -> Path:
    """解析语言目录：运行包优先 lang，源码仓用 assets/lang。"""
    root = Path(BASE_DIR)
    ext = Path(EXT_DIR)
    runtime = root / "lang"
    if runtime.is_dir():
        return runtime
    for candidate in (
        root / "assets" / "lang",
        ext / "lang",
        ext.parent.parent / "assets" / "lang",
    ):
        if (candidate / "zh-CN.json").is_file():
            return candidate
    return root / "assets" / "lang"


def hif_catalog_root() -> Path:
    """解析 HIF 静态目录路径（extensions/hif/catalog）。"""
    return Path(EXT_DIR) / "catalog"


def _norm_path(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _same_path(left: str | Path, right: str | Path) -> bool:
    return _norm_path(left) == _norm_path(right)


def _is_valid_task_id(task_id) -> bool:
    return isinstance(task_id, int) and not isinstance(task_id, bool)


def _is_legacy_v1_redirect(
    legacy_path: Optional[str | Path] = None,
    default_legacy_name: Optional[str] = None,
) -> bool:
    if legacy_path is None or default_legacy_name is None:
        return False
    if not _same_path(BASE_DIR, _INITIAL_BASE_DIR):
        return False
    expected_legacy = Path(BASE_DIR) / "config" / "hif" / default_legacy_name
    return not _same_path(legacy_path, expected_legacy)


def _read_bytes_with_retry(
    path: Path,
    *,
    retries: int = _SNAPSHOT_READ_RETRIES,
    delay: float = _SNAPSHOT_READ_RETRY_DELAY,
) -> bytes:
    last_exc: Optional[OSError] = None
    for attempt in range(max(1, retries)):
        try:
            return path.read_bytes()
        except OSError as exc:
            last_exc = exc
            if attempt + 1 < retries:
                time.sleep(delay)
    assert last_exc is not None
    raise last_exc


def _parse_and_validate_strategy_v2_bytes(raw_bytes: bytes, *, catalog=None) -> dict:
    data = json.loads(raw_bytes.decode("utf-8-sig"))
    cat = load_strategy_catalog() if catalog is None else catalog
    errors = _strategy_v2.validate_strategy_v2(data, catalog=cat)
    if errors:
        raise ValueError(f"strategy_v2.json 校验失败: {'; '.join(errors)}")
    return data


def clear_last_good_strategy_cache(path: Optional[str | Path] = None) -> None:
    """清空 strategy_v2 路径级保旧缓存；传 path 仅清该规范化路径，省略时清空全部。"""
    global _LAST_GOOD_STRATEGY_CLEAR_GEN
    with _LAST_GOOD_STRATEGY_LOCK:
        _LAST_GOOD_STRATEGY_CLEAR_GEN += 1
        if path is None:
            _LAST_GOOD_STRATEGY_CACHE.clear()
            _LAST_GOOD_STRATEGY_META.clear()
            _LAST_GOOD_WARNED_FAILURE.clear()
            return
        norm = _norm_path(path)
        _LAST_GOOD_STRATEGY_CACHE.pop(norm, None)
        _LAST_GOOD_STRATEGY_META.pop(norm, None)
        _LAST_GOOD_WARNED_FAILURE.pop(norm, None)


def _has_last_good_strategy(path: str | Path) -> bool:
    norm = _norm_path(path)
    with _LAST_GOOD_STRATEGY_LOCK:
        return norm in _LAST_GOOD_STRATEGY_CACHE


def _store_last_good_strategy(
    norm_path: str,
    *,
    mtime_ns: int,
    size: int,
    sha256: str,
    doc: dict,
    cached_at_ns: int,
    expected_clear_gen: int,
    copy_doc: bool = True,
) -> None:
    doc_copy = copy.deepcopy(doc) if copy_doc else doc
    with _LAST_GOOD_STRATEGY_LOCK:
        if _LAST_GOOD_STRATEGY_CLEAR_GEN != expected_clear_gen:
            return
        _LAST_GOOD_STRATEGY_CACHE[norm_path] = _LastGoodStrategyEntry(
            mtime_ns=mtime_ns,
            size=size,
            sha256=sha256,
            doc=doc_copy,
        )
        _LAST_GOOD_STRATEGY_CACHE.move_to_end(norm_path)
        _LAST_GOOD_STRATEGY_META[norm_path] = cached_at_ns
        _LAST_GOOD_WARNED_FAILURE.pop(norm_path, None)
        while len(_LAST_GOOD_STRATEGY_CACHE) > _LAST_GOOD_STRATEGY_MAX_ENTRIES:
            evicted, _ = _LAST_GOOD_STRATEGY_CACHE.popitem(last=False)
            _LAST_GOOD_STRATEGY_META.pop(evicted, None)
            _LAST_GOOD_WARNED_FAILURE.pop(evicted, None)


def _extract_strategy_v2_result(
    doc: dict,
    profession: Optional[str],
    *,
    copy_result: bool,
) -> dict:
    if profession is not None:
        if profession not in _strategy_v2.PROFESSIONS:
            raise ValueError(f"未知 HIF 职业: {profession!r}")
        section = doc["professions"][profession]
        return copy.deepcopy(section) if copy_result else section
    return copy.deepcopy(doc) if copy_result else doc


def _load_strategy_v2_doc_from_path(
    target_path: Path,
    *,
    catalog=None,
    retain_last_good: bool = True,
    retries: int = _SNAPSHOT_READ_RETRIES,
    delay: float = _SNAPSHOT_READ_RETRY_DELAY,
) -> Optional[tuple[dict, str, bool]]:
    """按 (mtime_ns, size) 缓存读取 strategy_v2.json；仅对瞬态写坏/IO 失败在已有保旧时安全回退，语义校验错误照常抛出。"""
    default_cat = load_strategy_catalog()
    is_default_catalog = catalog is None or catalog is default_cat
    cat = default_cat if catalog is None else catalog
    use_cache = bool(retain_last_good and is_default_catalog)
    norm_path = _norm_path(target_path)

    cached: Optional[_LastGoodStrategyEntry] = None
    cached_at_ns: Optional[int] = None
    prev_warned_sig: Optional[tuple[Optional[int], Optional[int], str]] = None
    with _LAST_GOOD_STRATEGY_LOCK:
        clear_gen = _LAST_GOOD_STRATEGY_CLEAR_GEN
        if use_cache:
            cached = _LAST_GOOD_STRATEGY_CACHE.get(norm_path)
            if cached is not None:
                _LAST_GOOD_STRATEGY_CACHE.move_to_end(norm_path)
                cached_at_ns = _LAST_GOOD_STRATEGY_META.get(norm_path)
                prev_warned_sig = _LAST_GOOD_WARNED_FAILURE.get(norm_path)

    initial_stat = None
    try:
        initial_stat = target_path.stat()
    except FileNotFoundError:
        if not use_cache or cached is None:
            return None
    except OSError:
        initial_stat = None

    if initial_stat is not None:
        if not stat.S_ISREG(initial_stat.st_mode):
            if not use_cache or cached is None:
                return None
        elif (
            use_cache
            and cached is not None
            and (initial_stat.st_mtime_ns, initial_stat.st_size) == (cached.mtime_ns, cached.size)
            and cached_at_ns is not None
            and (cached_at_ns - initial_stat.st_mtime_ns) >= _STRATEGY_MTIME_RACY_NS
        ):
            return cached.doc, cached.sha256, True

    effective_retries = max(1, int(retries))
    if (
        use_cache
        and cached is not None
        and initial_stat is not None
        and prev_warned_sig is not None
        and prev_warned_sig[:2] == (initial_stat.st_mtime_ns, initial_stat.st_size)
        and prev_warned_sig[2] in ("JSONDecodeError", "UnicodeDecodeError")
        and (time.time_ns() - initial_stat.st_mtime_ns) >= _STRATEGY_MTIME_RACY_NS
    ):
        effective_retries = 1

    last_exc: Optional[BaseException] = None
    fail_mtime_ns: Optional[int] = None
    fail_size: Optional[int] = None
    for attempt in range(effective_retries):
        read_started_ns = time.time_ns()
        stat_before = None
        stat_after = None
        try:
            stat_before = target_path.stat()
            raw_bytes = target_path.read_bytes()
            try:
                stat_after = target_path.stat()
            except OSError:
                stat_after = stat_before
                stat_stable = False
            else:
                stat_stable = (
                    stat_after.st_mtime_ns == stat_before.st_mtime_ns
                    and stat_after.st_size == stat_before.st_size
                    and stat_after.st_size == len(raw_bytes)
                )
            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
            effective_cached_at_ns = read_started_ns if stat_stable else stat_after.st_mtime_ns

            if use_cache and cached is not None and actual_sha == cached.sha256:
                _store_last_good_strategy(
                    norm_path,
                    mtime_ns=stat_after.st_mtime_ns,
                    size=stat_after.st_size,
                    sha256=cached.sha256,
                    doc=cached.doc,
                    cached_at_ns=effective_cached_at_ns,
                    expected_clear_gen=clear_gen,
                    copy_doc=False,
                )
                return cached.doc, cached.sha256, True

            data = _parse_and_validate_strategy_v2_bytes(raw_bytes, catalog=cat)
            if use_cache:
                _store_last_good_strategy(
                    norm_path,
                    mtime_ns=stat_after.st_mtime_ns,
                    size=stat_after.st_size,
                    sha256=actual_sha,
                    doc=data,
                    cached_at_ns=effective_cached_at_ns,
                    expected_clear_gen=clear_gen,
                )
            return data, actual_sha, False
        except _TRANSIENT_STRATEGY_READ_ERRORS as exc:
            last_exc = exc
            ref_stat = stat_after if stat_after is not None else stat_before
            fail_mtime_ns = ref_stat.st_mtime_ns if ref_stat is not None else None
            fail_size = ref_stat.st_size if ref_stat is not None else None
            if attempt + 1 < effective_retries:
                time.sleep(delay)

    assert last_exc is not None
    if use_cache:
        should_warn = False
        fallback: Optional[_LastGoodStrategyEntry] = None
        fail_sig = (fail_mtime_ns, fail_size, type(last_exc).__name__)
        with _LAST_GOOD_STRATEGY_LOCK:
            fallback = _LAST_GOOD_STRATEGY_CACHE.get(norm_path)
            if fallback is not None:
                _LAST_GOOD_STRATEGY_CACHE.move_to_end(norm_path)
                if _LAST_GOOD_WARNED_FAILURE.get(norm_path) != fail_sig:
                    _LAST_GOOD_WARNED_FAILURE[norm_path] = fail_sig
                    should_warn = True
        if fallback is not None:
            if should_warn:
                logger.warning(
                    f"HIF策略配置读取失败，沿用上次有效缓存 "
                    f"(file={target_path.name}, sha256={fallback.sha256[:12]}): {last_exc!r}"
                )
            return fallback.doc, fallback.sha256, True
    raise last_exc


def _resolve_task_scope_key(
    *,
    task_id: Optional[int] = None,
    base_dir: Optional[str | Path] = None,
) -> Optional[tuple[int, str]]:
    resolved_tid = _CURRENT_TASK_ID.get() if task_id is None else task_id
    if not _is_valid_task_id(resolved_tid):
        return None
    target_root = BASE_DIR if base_dir is None else base_dir
    return (resolved_tid, _norm_path(target_root))


def _clear_task_cache(
    cache: "OrderedDict[tuple[int, str], object]",
    task_id: Optional[int] = None,
    base_dir: Optional[str | Path] = None,
) -> None:
    if task_id is None:
        if base_dir is None:
            cache.clear()
            return
        norm_root = _norm_path(base_dir)
        for key in [k for k in cache if k[1] == norm_root]:
            cache.pop(key, None)
        return
    if not _is_valid_task_id(task_id):
        return
    if base_dir is not None:
        cache.pop((task_id, _norm_path(base_dir)), None)
        return
    for key in [k for k in cache if k[0] == task_id]:
        cache.pop(key, None)


def clear_task_strategy_snapshot(task_id: Optional[int] = None) -> None:
    """清空任务级策略快照及同作用域状态缓存；传入 task_id 仅清该任务，省略时清空全部（供单测隔离使用）。"""
    with _TASK_STRATEGY_LOCK:
        _clear_task_cache(_TASK_STRATEGY_CACHE, task_id=task_id)
    _clear_task_cache(_TASK_STAMINA_MAX_CACHE, task_id=task_id)
    _clear_task_cache(_TASK_BATTLE_SESSION_CACHE, task_id=task_id)


def record_task_stamina_max(
    value: int,
    *,
    task_id: Optional[int] = None,
    base_dir: Optional[str | Path] = None,
) -> bool:
    """按 (task_id, BASE_DIR) 记录战前采集的最大体力（1..999）；无有效 task_id 或越界时返回 False。"""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        return False
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return False
    if not 0 < parsed <= 999:
        return False
    key = _resolve_task_scope_key(task_id=task_id, base_dir=base_dir)
    if key is None:
        return False
    _TASK_STAMINA_MAX_CACHE[key] = parsed
    _TASK_STAMINA_MAX_CACHE.move_to_end(key)
    while len(_TASK_STAMINA_MAX_CACHE) > _TASK_SNAPSHOT_MAX_ENTRIES:
        _TASK_STAMINA_MAX_CACHE.popitem(last=False)
    return True


def get_task_stamina_max(
    *,
    task_id: Optional[int] = None,
    base_dir: Optional[str | Path] = None,
) -> Optional[int]:
    """读取当前作用域缓存的最大体力；无有效 task_id 或未记录时返回 None。"""
    key = _resolve_task_scope_key(task_id=task_id, base_dir=base_dir)
    if key is None:
        return None
    value = _TASK_STAMINA_MAX_CACHE.get(key)
    if value is not None:
        _TASK_STAMINA_MAX_CACHE.move_to_end(key)
    return value


def clear_task_stamina_max(
    task_id: Optional[int] = None,
    *,
    base_dir: Optional[str | Path] = None,
) -> None:
    """清理最大体力缓存；支持位置/关键字传 task_id，task_id=None 时清空全部（可按 base_dir 限定）。"""
    _clear_task_cache(_TASK_STAMINA_MAX_CACHE, task_id=task_id, base_dir=base_dir)


def _copy_session_dict(state: dict) -> dict:
    try:
        return copy.deepcopy(dict(state))
    except (TypeError, copy.Error):
        return dict(state)


def save_task_battle_session(
    state: dict,
    *,
    task_id: Optional[int] = None,
    base_dir: Optional[str | Path] = None,
) -> None:
    """按 (task_id, BASE_DIR) 持久化本场战斗会话状态，供可恢复宽限/跨日重入保持场次与用饮防重。"""
    if not isinstance(state, dict):
        return
    key = _resolve_task_scope_key(task_id=task_id, base_dir=base_dir)
    if key is None:
        return
    _TASK_BATTLE_SESSION_CACHE[key] = _copy_session_dict(state)
    _TASK_BATTLE_SESSION_CACHE.move_to_end(key)
    while len(_TASK_BATTLE_SESSION_CACHE) > _TASK_SNAPSHOT_MAX_ENTRIES:
        _TASK_BATTLE_SESSION_CACHE.popitem(last=False)


def get_task_battle_session(
    *,
    task_id: Optional[int] = None,
    base_dir: Optional[str | Path] = None,
) -> Optional[dict]:
    """读取当前作用域战斗会话状态副本，防止调用方原地修改污染缓存。"""
    key = _resolve_task_scope_key(task_id=task_id, base_dir=base_dir)
    if key is None:
        return None
    entry = _TASK_BATTLE_SESSION_CACHE.get(key)
    if entry is None:
        return None
    _TASK_BATTLE_SESSION_CACHE.move_to_end(key)
    return _copy_session_dict(entry)


def clear_task_battle_session(
    task_id: Optional[int] = None,
    *,
    base_dir: Optional[str | Path] = None,
) -> None:
    """清理战斗会话状态缓存；支持位置/关键字传 task_id，task_id=None 时清空全部（可按 base_dir 限定）。"""
    _clear_task_cache(_TASK_BATTLE_SESSION_CACHE, task_id=task_id, base_dir=base_dir)


def has_task_strategy_snapshot(task_id: Optional[int]) -> bool:
    """检查当前 BASE_DIR 下指定 task_id 是否已锁定任务级策略快照。"""
    if not _is_valid_task_id(task_id):
        return False
    with _TASK_STRATEGY_LOCK:
        return (task_id, _norm_path(BASE_DIR)) in _TASK_STRATEGY_CACHE


def _store_task_strategy_snapshot(cache_key: tuple[int, str], entry: dict) -> dict:
    with _TASK_STRATEGY_LOCK:
        _TASK_STRATEGY_CACHE[cache_key] = entry
        _TASK_STRATEGY_CACHE.move_to_end(cache_key)
        while len(_TASK_STRATEGY_CACHE) > _TASK_SNAPSHOT_MAX_ENTRIES:
            _TASK_STRATEGY_CACHE.popitem(last=False)
    return entry


def _initialize_task_strategy_snapshot(
    task_id: int,
    snapshot_meta: Optional[dict] = None,
) -> Optional[dict]:
    """首次进入 task_id 时冻结整次运行的 strategy_v2 内存快照；测试显式重定向 STRATEGY_V2_CONFIG_PATH 时绕过。"""
    if not _same_path(STRATEGY_V2_CONFIG_PATH, _INITIAL_STRATEGY_V2_PATH):
        return None
    cache_key = (task_id, _norm_path(BASE_DIR))
    with _TASK_STRATEGY_LOCK:
        cached = _TASK_STRATEGY_CACHE.get(cache_key)
        if cached is not None:
            _TASK_STRATEGY_CACHE.move_to_end(cache_key)
            return cached

    if isinstance(snapshot_meta, dict):
        raw_path = snapshot_meta.get("snapshot_path")
        run_id = snapshot_meta.get("run_id")
        expected_sha = snapshot_meta.get("sha256")
        if isinstance(raw_path, str) and raw_path.strip():
            snap_path = Path(raw_path.strip())
            if snap_path.is_file():
                try:
                    raw_bytes = _read_bytes_with_retry(snap_path)
                    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
                    if isinstance(expected_sha, str) and expected_sha.strip():
                        if actual_sha.lower() != expected_sha.strip().lower():
                            logger.warning(
                                f"HIF策略快照: 快照 sha256 校验不一致 "
                                f"(task_id={task_id}, run_id={run_id or '-'}, "
                                f"expected={expected_sha.strip()[:12]}, actual={actual_sha[:12]})，回退读取主策略文件"
                            )
                        else:
                            data = _parse_and_validate_strategy_v2_bytes(raw_bytes)
                            entry = _store_task_strategy_snapshot(cache_key, {
                                "doc": copy.deepcopy(data),
                                "source": "snapshot",
                                "run_id": run_id,
                                "snapshot_path": str(snap_path),
                                "sha256": actual_sha,
                            })
                            logger.info(
                                f"HIF策略快照: 已锁定任务配置 "
                                f"(task_id={task_id}, source=snapshot, run_id={run_id or '-'}, sha256={actual_sha[:12]})"
                            )
                            return entry
                    else:
                        data = _parse_and_validate_strategy_v2_bytes(raw_bytes)
                        entry = _store_task_strategy_snapshot(cache_key, {
                            "doc": copy.deepcopy(data),
                            "source": "snapshot",
                            "run_id": run_id,
                            "snapshot_path": str(snap_path),
                            "sha256": actual_sha,
                        })
                        logger.info(
                            f"HIF策略快照: 已锁定任务配置 "
                            f"(task_id={task_id}, source=snapshot, run_id={run_id or '-'}, sha256={actual_sha[:12]})"
                        )
                        return entry
                except (OSError, ValueError, TypeError) as exc:
                    logger.warning(
                        f"HIF策略快照: 快照读取或校验失败 (task_id={task_id}, path={snap_path}): {exc!r}，回退读取主策略文件"
                    )
            else:
                logger.warning(
                    f"HIF策略快照: 指定快照文件不存在 (task_id={task_id}, path={snap_path})，回退读取主策略文件"
                )

    candidate = Path(BASE_DIR) / _strategy_v2.STRATEGY_V2_REL_PATH
    try:
        loaded = _load_strategy_v2_doc_from_path(candidate, retain_last_good=True)
    except (OSError, ValueError, TypeError) as exc:
        logger.warning(f"HIF策略快照: 主策略文件读取或校验失败 (task_id={task_id}): {exc!r}")
        return None
    if loaded is None:
        return None
    data, actual_sha, is_cached_ref = loaded
    entry = _store_task_strategy_snapshot(cache_key, {
        "doc": copy.deepcopy(data) if is_cached_ref else data,
        "source": "strategy_v2",
        "run_id": None,
        "snapshot_path": str(candidate),
        "sha256": actual_sha,
    })
    logger.info(
        f"HIF策略快照: 已锁定任务配置 (task_id={task_id}, source=strategy_v2, sha256={actual_sha[:12]})"
    )
    return entry


@contextlib.contextmanager
def task_strategy_scope(task_id: Optional[int], snapshot_meta: Optional[dict] = None):
    """绑定当前动作调用的 task_id 快照作用域；task_id=None 时明确绕过任务级缓存。"""
    if not _is_valid_task_id(task_id):
        token = _CURRENT_TASK_ID.set(None)
        try:
            yield None
        finally:
            _CURRENT_TASK_ID.reset(token)
        return
    entry = _initialize_task_strategy_snapshot(task_id, snapshot_meta=snapshot_meta)
    token = _CURRENT_TASK_ID.set(task_id)
    try:
        yield entry
    finally:
        _CURRENT_TASK_ID.reset(token)


def _read_strategy_snapshot_meta(context) -> Optional[dict]:
    """从 ProduceHIF__StrategySnapshotFlag.attach 安全读取前台注入的 T=0 快照元数据。"""
    getter = getattr(context, "get_node_data", None)
    if not callable(getter):
        return None
    try:
        node = getter(STRATEGY_SNAPSHOT_NODE)
    except Exception:  # pylint: disable=broad-except
        return None
    if not isinstance(node, dict):
        return None
    attach = node.get("attach")
    return attach if isinstance(attach, dict) and attach else None


def _get_frozen_strategy_doc(
    *,
    legacy_path: Optional[str | Path] = None,
    default_legacy_name: Optional[str] = None,
) -> Optional[dict]:
    if not _same_path(STRATEGY_V2_CONFIG_PATH, _INITIAL_STRATEGY_V2_PATH):
        return None
    if _is_legacy_v1_redirect(legacy_path, default_legacy_name):
        return None
    task_id = _CURRENT_TASK_ID.get()
    if not _is_valid_task_id(task_id):
        return None
    with _TASK_STRATEGY_LOCK:
        entry = _TASK_STRATEGY_CACHE.get((task_id, _norm_path(BASE_DIR)))
    if entry is None:
        return None
    doc = entry.get("doc")
    return doc if isinstance(doc, dict) else None


def _active_strategy_v2_path(
    *,
    legacy_path: Optional[str | Path] = None,
    default_legacy_name: Optional[str] = None,
    allow_cached_missing: bool = False,
) -> Optional[Path]:
    """解析当前激活的 strategy_v2.json；若旧单测显式重定向了 v1 路径且未改写 v2 路径，则返回 None 走 v1 兼容。"""
    if not _same_path(STRATEGY_V2_CONFIG_PATH, _INITIAL_STRATEGY_V2_PATH):
        explicit = Path(STRATEGY_V2_CONFIG_PATH)
        if explicit.is_file() or (allow_cached_missing and _has_last_good_strategy(explicit)):
            return explicit
        return None
    if _is_legacy_v1_redirect(legacy_path, default_legacy_name):
        return None
    candidate = Path(BASE_DIR) / _strategy_v2.STRATEGY_V2_REL_PATH
    if candidate.is_file() or (allow_cached_missing and _has_last_good_strategy(candidate)):
        return candidate
    return None


def ensure_strategy_v2(root=None, *, defaults_path=None, now=None) -> dict:
    """确保 config/hif/strategy_v2.json 存在；检测到旧 v1 策略文件时原样归档至 backup/legacy_v1_<ts>/。"""
    target_root = BASE_DIR if root is None else root
    return _strategy_v2.ensure_strategy_v2(target_root, defaults_path=defaults_path, now=now)


def read_legacy_archive_marker(root=None) -> Optional[dict]:
    """读取旧 v1 归档横幅元数据；不存在时返回 None。"""
    return _strategy_v2.read_legacy_archive_marker(BASE_DIR if root is None else root)


def load_strategy_catalog(catalog_root=None):
    """加载 489 卡 / 28 饮整数 ID 双向映射目录。"""
    return _strategy_v2.load_catalog(hif_catalog_root() if catalog_root is None else catalog_root)


def load_strategy_v2(
    profession: Optional[str] = None,
    *,
    root=None,
    path=None,
    auto_ensure: bool = False,
    legacy_path=None,
    default_legacy_name: Optional[str] = None,
    catalog=None,
    retain_last_good: bool = True,
):
    """读取并校验 Schema v2 配置；在有效 task_id 作用域内命中任务级冻结快照，传 profession 时返回该职业策略对象。"""
    if path is None and root is None:
        frozen_doc = _get_frozen_strategy_doc(
            legacy_path=legacy_path,
            default_legacy_name=default_legacy_name,
        )
        if frozen_doc is not None:
            return _extract_strategy_v2_result(frozen_doc, profession, copy_result=True)
    target_root = Path(BASE_DIR if root is None else root)
    if path is not None:
        target_path = Path(path)
    elif root is not None:
        if auto_ensure:
            _strategy_v2.ensure_strategy_v2(target_root)
        target_path = target_root / _strategy_v2.STRATEGY_V2_REL_PATH
    else:
        target_path = _active_strategy_v2_path(
            legacy_path=legacy_path,
            default_legacy_name=default_legacy_name,
            allow_cached_missing=retain_last_good,
        )
        if (
            auto_ensure
            and _same_path(STRATEGY_V2_CONFIG_PATH, _INITIAL_STRATEGY_V2_PATH)
            and not _is_legacy_v1_redirect(legacy_path, default_legacy_name)
            and (target_path is None or not target_path.is_file())
        ):
            _strategy_v2.ensure_strategy_v2(target_root)
            target_path = _active_strategy_v2_path(
                legacy_path=legacy_path,
                default_legacy_name=default_legacy_name,
                allow_cached_missing=retain_last_good,
            )
        if target_path is None:
            return None
    loaded = _load_strategy_v2_doc_from_path(
        target_path,
        catalog=catalog,
        retain_last_good=retain_last_good,
    )
    if loaded is None:
        return None
    doc, _sha, is_cached_ref = loaded
    return _extract_strategy_v2_result(doc, profession, copy_result=is_cached_ref)


def load_profession_view(
    profession: str,
    *,
    root=None,
    path=None,
    auto_ensure: bool = False,
    legacy_path=None,
    default_legacy_name: Optional[str] = None,
    catalog=None,
    retain_last_good: bool = True,
):
    """读取 Schema v2 并投影指定职业的规范化运行视图（整数 ID 已解析为日文正式名/OCR 词）。"""
    cat = load_strategy_catalog() if catalog is None else catalog
    prof_cfg = load_strategy_v2(
        profession,
        root=root,
        path=path,
        auto_ensure=auto_ensure,
        legacy_path=legacy_path,
        default_legacy_name=default_legacy_name,
        catalog=cat,
        retain_last_good=retain_last_good,
    )
    if prof_cfg is None:
        return None
    return _strategy_v2.project_profession_view(prof_cfg, profession, catalog=cat)


def _safe_profession_view(
    profession: str,
    *,
    legacy_path=None,
    default_legacy_name: Optional[str] = None,
) -> Optional[dict]:
    """动作模块容错读取 Schema v2 职业视图；未启用返回 None，配置无效时记日志返回 None。"""
    if not profession or profession not in _strategy_v2.PROFESSIONS:
        return None
    try:
        return load_profession_view(
            profession,
            legacy_path=legacy_path,
            default_legacy_name=default_legacy_name,
        )
    except (OSError, ValueError, TypeError) as exc:
        logger.warning(f"HIF Schema v2 配置读取失败（职业={profession}）: {exc!r}")
        return None


def extract_required_hud_metrics(profession_cfg) -> set[str]:
    """静态扫描 battle.card_rules / battle.play_sequences / drinks.battle_rules 引用的 HUD 指标集合。"""
    return _strategy_v2.extract_required_hud_metrics(profession_cfg)


def _hif_card_renames() -> dict:
    """上游修正卡名时的旧名→正式名；读取失败时不改名，个人配置照旧可读。"""
    try:
        with open(HIF_CARD_RENAMES_PATH, encoding="utf-8") as file:
            renames = json.load(file)
    except (OSError, ValueError) as e:
        logger.warning(f"HIF卡名更名表读取失败: {e}，旧卡名配置不迁移")
        return {}
    if not isinstance(renames, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in renames.items()):
        logger.warning("HIF卡名更名表结构无效，旧卡名配置不迁移")
        return {}
    return renames


def _hif_rename_cards(value, renames: dict):
    """把配置里等于旧卡名的字典键和字符串换成正式名；新旧名并存时保留已有的新名条目。"""
    if isinstance(value, dict):
        return {renames.get(key, key): _hif_rename_cards(item, renames) for key, item in value.items()
                if not (key in renames and renames[key] in value)}
    if isinstance(value, list):
        def identity(item):
            # 优先级条目以 key 区分，优先获取条目以 name 区分；其余列表元素按字符串本身。
            name = item.get("key") or item.get("name") if isinstance(item, dict) else item
            return name if isinstance(name, str) else None
        kept = {identity(item) for item in value if identity(item) not in renames}
        return [_hif_rename_cards(item, renames) for item in value
                if not (identity(item) in renames and renames[identity(item)] in kept)]
    return renames.get(value, value) if isinstance(value, str) else value


_HIF_INCOMPATIBLE_NOTED: set[str] = set()


def _hif_note_incompatible(module: str) -> None:
    """配置含旧版本格式的内容时，只提示是哪个模块，忽略该部分继续运行；同一模块只提示一次。"""
    if module in _HIF_INCOMPATIBLE_NOTED:
        return
    _HIF_INCOMPATIBLE_NOTED.add(module)
    logger.warning(f"HIF配置不兼容: {module}含旧版本格式的内容，已忽略")


def _hif_load_personal_config(path: str):
    """读取 config/hif 下的个人策略，并把旧卡名迁移为目录中的正式名。"""
    with open(path, encoding="utf-8") as file:
        config = json.load(file)
    return _hif_rename_cards(config, _hif_card_renames())


class HifDrinkFlowError(RuntimeError):
    """A drink dialog failed to return safely to the battle."""


class HifConfigError(HifDrinkFlowError):
    """策略或配置无效：不做超时宽限，直接安全停止。"""


class HifBattleFatalError(HifDrinkFlowError):
    """不可恢复的战斗致命故障：不做超时宽限重入，直接安全停止。"""


# 等待超时后的只读宽限观察时长；同一步骤内最多交回入口的次数，防止无进展循环。
HIF_GRACE_SECONDS = 90.0
HIF_GRACE_MAX = 3


class _HifDateChanged(BaseException):
    """Unwind even broad Exception handlers before navigating away from an action."""


class HifTaskStopped(BaseException):
    """用户停止任务时无副作用展开当前动作，不触发故障截图，不覆写待确认提交状态。"""


def _hif_date_interrupt(cls):
    original = cls.run

    @wraps(original)
    def run(self, context, argv):
        _hif_recovery.bind(argv)
        task_id = getattr(getattr(argv, "task_detail", None), "task_id", None)
        snapshot_meta = None
        if (
            _is_valid_task_id(task_id)
            and _same_path(STRATEGY_V2_CONFIG_PATH, _INITIAL_STRATEGY_V2_PATH)
            and not has_task_strategy_snapshot(task_id)
        ):
            snapshot_meta = _read_strategy_snapshot_meta(context)
        with task_strategy_scope(task_id, snapshot_meta=snapshot_meta):
            try:
                return original(self, context, argv)
            except _HifDateChanged:
                _hif_recovery.date_requested = True
                logger.warning('HIF日期变更: 已退出旧动作，交由日期恢复分支处理')
                return False
            except HifTaskStopped:
                logger.info(f'{cls.__name__}: 收到任务停止请求，保留现场退出')
                return False

    cls.run = run
    return cls


def _hif_date_screen(context, image, *, title=True):
    candidates = ['ProduceHIF__DateChanged'] if _hif_network_dialog_possible(image) else []
    if title:
        candidates.append('ProduceHIF__DateTitle')
    for node in candidates:
        result = context.run_recognition(node, image)
        if result and result.hit:
            return node, result
    return None, None


def _hif_stopping(context) -> bool:
    return bool(getattr(getattr(context, 'tasker', None), 'stopping', False))


def check_stop(context) -> None:
    """收到停止请求时立即抛出 HifTaskStopped，防止被底层布尔分支误判为业务未命中。"""
    if _hif_stopping(context):
        raise HifTaskStopped()


def wait_running(context, seconds: float, step: float = 0.1) -> bool:
    """分片等待 seconds 秒；收到停止请求时立即返回 False，不抛异常。"""
    if _hif_stopping(context):
        return False
    total = float(seconds)
    if total <= 0:
        return True
    chunk = max(0.01, float(step))
    start_clock = time.monotonic()
    target_clock = start_clock + total
    elapsed_logical = 0.0
    clock_moved = False
    while True:
        if _hif_stopping(context):
            return False
        before = time.monotonic()
        if elapsed_logical > 0:
            remaining = (target_clock - before) if clock_moved else (total - elapsed_logical)
            if remaining <= 1e-9:
                break
        else:
            remaining = total
        slice_duration = min(remaining, chunk)
        time.sleep(slice_duration)
        after = time.monotonic()
        actual = after - before
        if actual >= slice_duration * 0.5:
            clock_moved = True
        # 实机与虚拟时钟按真实推进递减；测试把 sleep mock 为空操作时按分片推进，绝不空转。
        elapsed_logical += max(slice_duration, actual) if actual >= 0 else slice_duration
        if clock_moved and after >= target_clock - 1e-9:
            break
        if not clock_moved and elapsed_logical + 1e-9 >= total:
            break
    return not _hif_stopping(context)


def normalized_image(image):
    """将 9:16 竖屏截图归一化到 720×1280；已是 720×1280 零拷贝直通，非 9:16 返回 None。"""
    shape = getattr(image, 'shape', None)
    if not isinstance(shape, tuple) or len(shape) != 3 or shape[0] <= 0 or shape[1] <= 0 or shape[2] != 3:
        return None
    height, width = int(shape[0]), int(shape[1])
    target_width, target_height = PRODUCE_FRAME_SIZE
    if width == target_width and height == target_height:
        return image
    if abs(width / height - target_width / target_height) > 0.005:
        return None
    if cv2 is None or not hasattr(cv2, 'resize'):
        return None
    try:
        return cv2.resize(image, PRODUCE_FRAME_SIZE)
    except Exception:  # pylint: disable=broad-except
        return None


def scale_point(x: int, y: int, source_size):
    """将 720×1280 基准坐标换算到实际截图尺寸 (width, height)；基准尺寸或 None 原样返回。"""
    if source_size is None:
        return int(x), int(y)
    try:
        sw, sh = int(source_size[0]), int(source_size[1])
    except (TypeError, ValueError, IndexError):
        return int(x), int(y)
    target_w, target_h = PRODUCE_FRAME_SIZE
    if sw <= 0 or sh <= 0 or (sw == target_w and sh == target_h):
        return int(x), int(y)
    sx = max(0, min(sw - 1, round(x * sw / target_w)))
    sy = max(0, min(sh - 1, round(y * sh / target_h)))
    return int(sx), int(sy)


def click_running(context, x: int, y: int, *, delay: float = 0.0, source_size=None) -> bool:
    """点击前核对 stopping，按 source_size 换算坐标后点击并执行可中断等待。"""
    if _hif_stopping(context):
        return False
    tx, ty = scale_point(x, y, source_size)
    job = context.tasker.controller.post_click(tx, ty).wait()
    if getattr(job, 'succeeded', True) is False:
        return False
    if delay > 0:
        return wait_running(context, delay)
    return not _hif_stopping(context)


def double_click_running(
    context, x: int, y: int, *, interval: float = 0.4, delay: float = 0.0, source_size=None,
) -> bool:
    """两次点击之间和之后均响应停止请求。"""
    return (
        click_running(context, x, y, delay=interval, source_size=source_size)
        and click_running(context, x, y, delay=delay, source_size=source_size)
    )


@dataclass
class _SwipeActionParam:
    """与 maafw 5.16.1 JSwipe 字段逐项对齐的纯 Python 参数，避免 common 导入 maa。"""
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


def swipe_running(
    context,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    duration: int = 650,
    *,
    delay: float = 0.0,
    source_size=None,
    end_hold: int = 0,
) -> bool:
    """滑动前检查 stopping，按 source_size 换算起止点后执行滑动与可中断等待；end_hold>0 优先走抗惯性停顿滑动。"""
    if _hif_stopping(context):
        return False
    sx1, sy1 = scale_point(x1, y1, source_size)
    sx2, sy2 = scale_point(x2, y2, source_size)
    hold_ms = int(end_hold) if isinstance(end_hold, (int, float)) and not isinstance(end_hold, bool) and end_hold > 0 else 0
    if hold_ms > 0:
        run_direct = getattr(context, "run_action_direct", None)
        if callable(run_direct):
            param = _SwipeActionParam(
                begin=[sx1, sy1, 1, 1],
                end=[[sx2, sy2, 1, 1]],
                duration=[max(1, int(duration))],
                end_hold=[hold_ms],
            )
            try:
                detail = run_direct("Swipe", param)
            except TypeError:
                detail = None
            else:
                if not detail or getattr(detail, "success", True) is False:
                    return False
                if delay > 0:
                    return wait_running(context, delay)
                return not _hif_stopping(context)
    controller = getattr(getattr(context, "tasker", None), "controller", None)
    post_swipe = getattr(controller, "post_swipe", None)
    if not callable(post_swipe):
        return False
    job = post_swipe(sx1, sy1, sx2, sy2, duration).wait()
    if getattr(job, 'succeeded', True) is False:
        return False
    if delay > 0:
        return wait_running(context, delay)
    return not _hif_stopping(context)


_POLL_SENTINEL = object()


def poll_stable(
    context, reader, *, required: int = 2, timeout: float = 3.0, interval: float = 0.2, key=None, accept=None,
):
    """通用多帧稳态轮询：连续 required 帧产出相同有效 key 时返回值，停止或超时返回 None。"""
    if _hif_stopping(context):
        return None
    deadline = time.monotonic() + max(0.0, float(timeout))
    stable = 0
    previous_key = _POLL_SENTINEL
    needed = max(1, int(required))
    while not _hif_stopping(context):
        value = reader()
        if _hif_stopping(context):
            return None
        valid = accept(value) if accept is not None else (value is not None)
        if valid:
            current_key = key(value) if key is not None else value
            if stable and current_key == previous_key:
                stable += 1
            else:
                stable = 1
                previous_key = current_key
            if stable >= needed:
                return value
        else:
            stable = 0
            previous_key = _POLL_SENTINEL
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if not wait_running(context, min(interval, remaining), step=min(0.1, interval)):
            return None
    return None


def save_debug_png(path, image, *, max_files: int = 200) -> bool:
    """用 cv2.imencode + Path.write_bytes 落盘调试 PNG（兼容 Windows 中文路径），并按 mtime 做目录 FIFO 裁剪。"""
    if cv2 is None or not hasattr(cv2, "imencode") or image is None:
        return False
    try:
        ok, encoded = cv2.imencode(".png", image)
    except Exception:  # pylint: disable=broad-except
        return False
    if not ok or encoded is None:
        return False
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(encoded.tobytes())
    except (OSError, TypeError, ValueError):
        return False
    if isinstance(max_files, int) and not isinstance(max_files, bool) and max_files > 0:
        try:
            target_norm = _norm_path(target)
            existing = []
            for entry in target.parent.iterdir():
                if entry.suffix.lower() != ".png" or _norm_path(entry) == target_norm:
                    continue
                try:
                    if entry.is_file():
                        existing.append((entry.stat().st_mtime_ns, entry.name, entry))
                except OSError:
                    continue
            limit_others = max_files - 1
            if len(existing) > limit_others:
                existing.sort(key=lambda item: (item[0], item[1]))
                for _, _, stale in existing[:len(existing) - limit_others]:
                    try:
                        stale.unlink()
                    except OSError:
                        continue
        except OSError:
            pass
    return True


def _hif_failure(context, node, stage, reason) -> bool:
    if _hif_stopping(context):
        return False
    logger.error(f'HIF安全停止: 节点={node} 阶段={stage} 原因={reason}；保留当前育成现场')
    try:
        image = context.tasker.controller.post_screencap().wait().get()
        path = os.path.join(BASE_DIR, 'debug', 'custom', 'hif_recovery_failures', f'{time.time_ns()}.png')
        if save_debug_png(path, image):
            logger.error(f'HIF恢复现场截图: {path}')
    except Exception as error:
        logger.warning(f'HIF恢复截图保存失败: {error!r}')
    return False


def _hif_timeout(context, node, stage, reason, still_there=None, timeout=HIF_GRACE_SECONDS) -> bool:
    """超时只读宽限观察：确认其他已知 HIF 场景交回入口（True），有 pending 时须提供 still_there 防重放。"""
    if _hif_stopping(context):
        return False
    if _hif_recovery.pending and still_there is None:
        return _hif_failure(context, node, stage, f'{reason}；「{_hif_recovery.pending}」结果待确认，不交回入口重放')
    if _hif_recovery.grace >= HIF_GRACE_MAX:
        return _hif_failure(context, node, stage, f'{reason}；本步骤已{HIF_GRACE_MAX}次超时交回入口仍无进展')
    logger.warning(f'HIF超时宽限: 节点={node} 阶段={stage} 原因={reason}；不点击，只读观察最多{timeout:.0f}秒')
    deadline, stable, previous = _hif_recovery.now() + timeout, 0, None
    while not _hif_stopping(context) and _hif_recovery.now() < deadline:
        try:
            image = _hif_nonbattle_screencap(context)
            if _hif_stopping(context):
                return False
            original = still_there is not None and still_there(image)
            scene = None if original else _hif_safe_scene(context, image, deadline=deadline)
        except _HifDateChanged:
            raise
        except Exception as error:  # pylint: disable=broad-except
            logger.warning(f'HIF超时宽限: 读取画面失败 {error!r}')
            scene = None
        stable = stable + 1 if scene and scene == previous else (1 if scene else 0)
        previous = scene
        if stable >= 3:
            _hif_recovery.grace += 1
            if _hif_recovery.pending:
                logger.info(f'HIF超时宽限: 原页面已离开，视为「{_hif_recovery.pending}」已生效，不重复提交')
                _hif_recovery.pending = None
            # 交回入口后重新计算点击前重识别与入口恢复预算，次数由 grace 限制。
            _hif_recovery.deadline = None
            _hif_recovery.entry_recovered = False
            logger.warning(f'HIF超时宽限: 已稳定确认 {scene}，交回入口继续（本步骤第{_hif_recovery.grace}/{HIF_GRACE_MAX}次）')
            return True
        if not wait_running(context, 0.5):
            return False
    if _hif_stopping(context):
        return False
    return _hif_failure(context, node, stage, f'{reason}；宽限{timeout:.0f}秒仍未确认可识别页面')


def _hif_defer(context, argv, reason) -> bool:
    recovery = _hif_recovery.bind(argv)
    if _hif_stopping(context):
        return True
    if not recovery.defer():
        return _hif_timeout(context, getattr(argv, 'node_name', '?'), '点击前重识别', reason + '，30秒预算耗尽')
    logger.info(f'HIF重新识别: {reason}；不点击，交回入口')
    wait_running(context, 0.5)
    return True


def _hif_observe_result(context, predicate, timeout=10.0) -> bool:
    """Read-only verification: never replay a submitted operation."""
    deadline, stable = _hif_recovery.now() + timeout, 0
    while not _hif_stopping(context) and _hif_recovery.now() < deadline:
        try:
            image = _hif_nonbattle_screencap(context)
        except Exception as error:
            logger.warning(f'HIF结果复核: 截图失败，不能确认操作结果: {error!r}')
            return False
        if _hif_stopping(context):
            return False
        try:
            confirmed = predicate(image)
        except Exception as error:
            logger.warning(f'HIF结果复核: 状态读取失败，不能确认操作结果: {error!r}')
            return False
        if _hif_recovery.now() >= deadline:
            return False
        stable = stable + 1 if confirmed else 0
        if stable >= 3:
            return True
        if not wait_running(context, 0.25, step=0.25):
            return False
    return False


# Only recognitions without navigation side effects. Generic buttons do not prove a safe scene.
_HIF_SAFE_SCENES = (
    'ProduceHIFCardsFlag', 'ProduceHIFOptionFlag', 'ProduceHIFLessonFlag', 'ProduceHIFTrainFlag',
    'ProduceHIFRestFlag', 'ProduceHIFCardSwapFlag', 'ProduceHIFExchangeFlag', 'ProduceHIFDrinkFlag',
    'ProduceHIFDrinkFullFlag', 'ProduceHIFDrinkFullKeepFlag', 'ProduceHIFConsultShopFlag',
    'ProduceHIFCardCustomFlag', 'ProduceHIFCardDeleteFlag', 'ProduceHIFCardCopyFlag',
    'ProduceHIFSupportOKFlag', 'ProduceChangeDialog', 'ProduceChangeResult',
    'ProduceHIFSPRewardFlag', 'ProduceHIFSupplyCardFlag', 'ProduceHIFStaminaFullPopup',
    'ProduceHIFRevertConfirmFlag', 'ProduceHIFCardStrengthenFlag', 'ProduceHIFCardGetFlag',
    'ProduceHIFGenericOptionsFlag', 'ProduceHIFMidOverlayTap', 'ProduceHIFCloseCardDetail',
    'ProduceHIFReChallengeFlag', 'ProduceHIFFinalRatingFlag', 'ProduceHIFPhotoMemoryFlag', 'ProduceHIFGenerateFlag',
    'ProduceHIFFinishedFlag', 'ProduceHIFNextFlag', 'ProduceContinue', 'ProduceHIFMainScreenFlag',
)


def _hif_safe_scene(context, image, exclude=(), deadline=None):
    for suffix in _HIF_SAFE_SCENES:
        if _hif_stopping(context) or deadline is not None and _hif_recovery.now() >= deadline:
            return None
        name = suffix if suffix.startswith('ProduceHIF__') else 'ProduceHIF__' + suffix
        if suffix in exclude or name in exclude:
            continue
        data = context.get_node_data(name)
        if not data or not data.get('enabled', True):
            continue
        result = context.run_recognition(name, image)
        if result and result.hit:
            return name
    return None


def _hif_network_dialog_possible(image) -> bool:
    """先检查橙色弹窗标题带，普通截图不额外跑网络错误 OCR。"""
    try:
        frame = normalized_image(image)
        if frame is None:
            frame = image
        band = frame[945:1000, 40:660]
        orange = (band[:, :, 2] > 200) & (band[:, :, 1] > 100) & (band[:, :, 0] < 180)
        return orange.size > 0 and int(orange.sum()) / orange.size > 0.6
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return False


def _hif_title_possible(image) -> bool:
    """Cheap prefilter for the title's white data-link button before running OCR."""
    try:
        frame = normalized_image(image)
        if frame is None:
            frame = image
        button = frame[105:135, 40:155]
        white = (button[:, :, 0] > 220) & (button[:, :, 1] > 220) & (button[:, :, 2] > 220)
        return white.size > 0 and int(white.sum()) / white.size > 0.65
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return False


def _hif_retry_network(context: Context, image) -> bool:
    if getattr(context.tasker, 'stopping', False):
        return False
    dialog = _hif_network_dialog_possible(image)
    if not dialog:
        if _hif_title_possible(image):
            title = context.run_recognition('ProduceHIF__DateTitle', image)
            if title and title.hit and not _hif_stopping(context):
                raise _HifDateChanged()
        return False
    retry = context.run_recognition("ProduceHIF__ProduceNetworkRetry", image)
    if not (retry and retry.hit):
        date, _ = _hif_date_screen(context, image, title=False)
        if date and not _hif_stopping(context):
            raise _HifDateChanged()
        return False
    if getattr(context.tasker, 'stopping', False):
        return False
    started = time.monotonic()
    box = retry.box
    logger.warning("HIF通信错误: 点击重试，等待网络恢复后继续当前步骤")
    try:
        if _hif_stopping(context):
            return False
        context.tasker.controller.post_click(box[0] + box[2] // 2, box[1] + box[3] // 2).wait()
        wait_running(context, 3.0)
    finally:
        _hif_recovery.paused += time.monotonic() - started
    return True


def _hif_nonbattle_screencap(
    context: Context,
    *,
    retry_limit=None,
    max_retry_seconds: Optional[float] = None,
):
    """非战斗动作在原步骤内恢复通信，不重放购买、删卡或定制操作；设 max_retry_seconds 时超墙钟上限抛 HifBattleFatalError。"""
    started, paused_before = time.monotonic(), _hif_recovery.paused
    image = context.tasker.controller.post_screencap().wait().get()
    retrying = False
    retries = 0
    try:
        while retry_limit is None or retries < retry_limit:
            over_budget = (
                max_retry_seconds is not None
                and (time.monotonic() - started) >= max_retry_seconds
            )
            if not _hif_retry_network(context, image):
                break
            retrying = True
            retries += 1
            if _hif_stopping(context):
                break
            if over_budget:
                raise HifBattleFatalError(f"HIF通信错误持续超过{max_retry_seconds:.0f}秒未恢复，安全停止")
            image = context.tasker.controller.post_screencap().wait().get()
    finally:
        if retrying:
            _hif_recovery.paused = paused_before + time.monotonic() - started
    return image


def _hif_drink_name_key(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name or "").split())


def _hif_list_still(first, second, view) -> bool:
    """列表区连续两帧几乎不变，视为滚动已停（避开惯性与回弹）。"""
    first_norm = normalized_image(first)
    second_norm = normalized_image(second)
    if first_norm is None or second_norm is None:
        first_norm, second_norm = first, second
    x0, y0, x1, y1 = view
    a, b = first_norm[y0:y1, x0:x1].astype(np.int16), second_norm[y0:y1, x0:x1].astype(np.int16)
    return float(np.abs(a - b).mean()) <= 2.5


def _hif_empty_card_cell(image, pos, std: float = 8, half: int = 40) -> bool:
    """卡格中心只有纯色背景时为空位（实机灰度标准差≤3，灰色眠気≈20）；截图不可用时不判空。"""
    if cv2 is None or not hasattr(cv2, "cvtColor"):
        return False
    frame = normalized_image(image)
    if frame is None:
        return False
    x, y = pos
    patch = cv2.cvtColor(frame[y - half:y + half, x - half:x + half], cv2.COLOR_BGR2GRAY)
    return float(patch.std()) < std


def _array_quantile(values, q: float) -> float:
    if hasattr(np, "quantile"):
        return float(np.quantile(values, q))
    flat = sorted(values.ravel().tolist())
    if not flat:
        return 0.0
    pos = q * (len(flat) - 1)
    lo = int(math.floor(pos))
    hi = min(len(flat) - 1, lo + 1)
    return float(flat[lo] + (flat[hi] - flat[lo]) * (pos - lo))


def deck_card_disabled(image, box) -> bool:
    """纯 numpy 检测卡组方格暗幕（q98∈[45,165] 且 q999≤190 且 std≥8），豁免灰画风眠気并抗暗插画误判。"""
    if image is None or getattr(image, "ndim", None) != 3 or not hasattr(image, "dtype"):
        return False
    shape = getattr(image, "shape", None)
    if not isinstance(shape, tuple) or len(shape) != 3 or shape[2] < 3:
        return False
    try:
        x, y, w, h = map(int, box)
    except (TypeError, ValueError):
        return False
    if min(w, h) < 80 or min(x, y) < 0 or x + w > shape[1] or y + h > shape[0]:
        return False
    inset = max(7, round(min(w, h) * 0.07))
    crop = image[y + inset : y + h - inset, x + inset : x + w - inset, :3]
    if getattr(crop, "size", 0) == 0:
        return False
    value = crop.max(axis=2)
    q98 = _array_quantile(value, 0.98)
    q999 = _array_quantile(value, 0.999)
    return bool(45 <= q98 <= 165 and q999 <= 190 and float(value.std()) >= 8)


_STAMINA_DECORATIONS = "❤♡♥💗💖💓💕💞💟❣🖤🤍💛💚💙💜💔💘💝★☆◆◇●○◎◯※✦✧|()[]{}【】「」『』\ufe0e\ufe0f"


def _clean_stamina_numeric_text(value) -> Optional[str]:
    """清理 NFKC/Cf 格式符与边缘装饰；数字间存在空白或 Cf 分隔时返回 None，防止断数误拼。"""
    text = unicodedata.normalize("NFKC", str(value or ""))
    separated = "".join(" " if unicodedata.category(ch) == "Cf" else ch for ch in text)
    if re.search(r"[0-9]\s+[0-9]", separated):
        return None
    compact = "".join(
        ch for ch in text
        if not ch.isspace()
        and unicodedata.category(ch) != "Cf"
        and not (0xFE00 <= ord(ch) <= 0xFE0F or 0xE0100 <= ord(ch) <= 0xE01EF)
    )
    return compact.strip(_STAMINA_DECORATIONS)


def _extract_ocr_row(item) -> tuple[str, Optional[float], Optional[tuple[int, int, int, int]]]:
    if isinstance(item, dict):
        raw_text = item.get("text", "")
        raw_score = item.get("score") if item.get("score") is not None else item.get("confidence")
        raw_box = item.get("box")
    else:
        raw_text = getattr(item, "text", "")
        raw_score = getattr(item, "score", None)
        if raw_score is None:
            raw_score = getattr(item, "confidence", None)
        raw_box = getattr(item, "box", None)
    score = None
    if raw_score is not None:
        try:
            score = float(raw_score)
        except (TypeError, ValueError):
            score = None
    box = None
    if raw_box is not None:
        try:
            bx, by, bw, bh = map(int, raw_box)
            if bw > 0 and bh > 0:
                box = (bx, by, bw, bh)
        except (TypeError, ValueError):
            box = None
    return str(raw_text or ""), score, box


def parse_stamina_fraction_ocr(
    results, *, min_score: float = 0.80, max_value: int = 999,
) -> Optional[tuple[int, int]]:
    """以 '/' 为锚并按垂直重叠 >=0.6*min_h 剥离下方 P 点残片，解析合法体力分数 (current, maximum)。"""
    if not results:
        return None
    parsed_rows = []
    for item in results:
        raw_text, score, box = _extract_ocr_row(item)
        cleaned = _clean_stamina_numeric_text(raw_text)
        if cleaned == "":
            continue
        parsed_rows.append((cleaned, score, box))
    if not parsed_rows:
        return None

    anchors = [(cleaned, score, box) for cleaned, score, box in parsed_rows if cleaned is not None and "/" in cleaned]
    if len(anchors) != 1 or anchors[0][0].count("/") != 1:
        return None
    anchor_box = anchors[0][2]

    def same_line(other_box) -> bool:
        if anchor_box is None or other_box is None:
            return True
        overlap = min(anchor_box[1] + anchor_box[3], other_box[1] + other_box[3]) - max(anchor_box[1], other_box[1])
        return overlap >= min(anchor_box[3], other_box[3]) * 0.6

    line_rows = [(cleaned, score, box) for cleaned, score, box in parsed_rows if same_line(box)]
    if not line_rows:
        return None
    for cleaned, score, _ in line_rows:
        if cleaned is None:
            return None
        if score is not None and score < min_score:
            return None

    if len(line_rows) == 1:
        joined = line_rows[0][0]
    else:
        if any(box is None for _, _, box in line_rows):
            return None
        line_rows.sort(key=lambda row: row[2][0])
        if any(not re.fullmatch(r"[0-9/]+", text) or re.fullmatch(r"[0-9]+/[0-9]+", text) for text, _, _ in line_rows):
            return None
        first_box = line_rows[0][2]
        for (_, _, left), (_, _, right) in zip(line_rows, line_rows[1:]):
            overlap = min(first_box[1] + first_box[3], right[1] + right[3]) - max(first_box[1], right[1])
            gap = right[0] - left[0] - left[2]
            if overlap < min(first_box[3], right[3]) * 0.6 or not -2 <= gap <= max(3, min(left[3], right[3]) * 0.25):
                return None
        joined = "".join(text for text, _, _ in line_rows)

    match = re.fullmatch(r"([0-9]{1,3})/([0-9]{1,3})", joined or "")
    if not match:
        return None
    current, maximum = int(match.group(1)), int(match.group(2))
    if 0 <= current <= maximum <= max_value and maximum > 0:
        return current, maximum
    return None


def _hif_list_scroll_shift(before, after, direction: int, view, band: int = 120, overlap_score: float = 0.85):
    """测算滑动前后列表内容实际位移（上移为正）；须整段重叠区对齐且峰值唯一，否则返回 None。"""
    if cv2 is None or not hasattr(cv2, "GaussianBlur") or before is None or after is None:
        return None
    before_norm = normalized_image(before)
    after_norm = normalized_image(after)
    if before_norm is None or after_norm is None:
        return None
    x0, y0, x1, y1 = view
    first = cv2.GaussianBlur(cv2.cvtColor(before_norm[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY), (5, 5), 0)
    second = cv2.GaussianBlur(cv2.cvtColor(after_norm[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY), (5, 5), 0)
    start = len(first) - band - 10 if direction > 0 else 10
    template = first[start:start + band]
    if float(template.std()) < 8:
        return None
    scores = cv2.matchTemplate(second, template, cv2.TM_CCOEFF_NORMED).ravel()
    shifts = start - np.arange(len(scores))
    scores[shifts * direction < -3] = -1
    verified = []
    for _ in range(4):
        best = int(np.argmax(scores))
        if float(scores[best]) < 0.80:
            break
        scores[max(0, best - 8):best + 9] = -1
        delta = int(shifts[best])
        overlap = len(first) - abs(delta)
        if overlap < band:
            continue
        a, b = (first[delta:], second[:overlap]) if delta >= 0 else (first[:overlap], second[-delta:])
        verified.append((float(cv2.matchTemplate(b, a, cv2.TM_CCOEFF_NORMED).max()), delta))
    verified.sort(reverse=True)
    if not verified or verified[0][0] < overlap_score:
        return None
    if len(verified) > 1 and verified[0][0] - verified[1][0] < 0.06:
        return None
    delta = verified[0][1]
    return 0 if abs(delta) <= 3 else delta
