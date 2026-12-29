"""HIF 旧版配置（v1 策略 + 旧实例选项）向 Schema v2 / 单层架构迁移 CLI 工具（严格零 maa/cv2 依赖）。"""
from __future__ import annotations

import os
import re
import sys
import json
import hashlib
import secrets
import zipfile
import argparse
import threading
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Optional
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import strategy_v2  # noqa: E402

try:
    from extensions.hif import legacy_instance_converter, legacy_strategy_converter  # noqa: E402
except ImportError:  # pragma: no cover - 并行开发合入前的延迟导入兜底
    legacy_instance_converter = None  # type: ignore[assignment]
    legacy_strategy_converter = None  # type: ignore[assignment]


DEFAULT_STRATEGY_MAIN_FILES: tuple[str, ...] = (
    "cards_priority.json",
    "hif_drink_profiles.json",
    "hif_custom_card_selection.json",
)
DEFAULT_IGNORED_BACKUP_FILES: tuple[str, ...] = ("cards_priority.before_visual_editor.json",)
DEFAULT_PLACEHOLDER_FILES: tuple[str, ...] = (
    "custom_cards.json",
    "play_sequences.json",
    "swap_out_priority.json",
)

PASSTHROUGH_CONFIG_FILES: tuple[str, ...] = (
    "config/config.json",
    "config/maa_option.json",
    "appsettings.json",
    "resource/mfa_layout.json",
)

_WINDOWS_RESERVED_RE = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.IGNORECASE)
_ILLEGAL_SEGMENT_RE = re.compile(r'[*?"<>|\x00-\x1f]')
_MAX_CONFIG_FILE_BYTES = 64 * 1024 * 1024

_CARDS_PRIORITY_CONTENT_KEYS: frozenset[str] = frozenset({
    "priority_profiles",
    "unknown_priority_profiles",
    "play_sequence_profiles",
    "conditional_priority_profiles",
    "use_condition_profiles",
    "preferred_acquisition_profiles",
    "swap_out_priority_profiles",
    "swap_out_options_profiles",
    "hold_priority_profiles",
    "no_extra_turn_profiles",
    "unconfigured_card_preference_profiles",
    "followup_profiles",
})
_DRINK_PROFILES_CONTENT_KEYS: frozenset[str] = frozenset({
    "default_use_timing_profiles",
    "first_battle_policy_profiles",
})


class ShareProfessionRequiredError(ValueError):
    """输入为旧版单职业分享 JSON 但未指定目标职业。"""


def _get_strategy_converter() -> Any:
    global legacy_strategy_converter
    if legacy_strategy_converter is None:
        from extensions.hif import legacy_strategy_converter as mod

        legacy_strategy_converter = mod
    return legacy_strategy_converter


def _get_instance_converter() -> Any:
    global legacy_instance_converter
    if legacy_instance_converter is None:
        from extensions.hif import legacy_instance_converter as mod

        legacy_instance_converter = mod
    return legacy_instance_converter


def _strategy_file_sets() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    mod = legacy_strategy_converter
    if mod is None:
        try:
            mod = _get_strategy_converter()
        except ImportError:
            return DEFAULT_STRATEGY_MAIN_FILES, DEFAULT_IGNORED_BACKUP_FILES, DEFAULT_PLACEHOLDER_FILES
    return (
        tuple(getattr(mod, "LEGACY_STRATEGY_MAIN_FILES", DEFAULT_STRATEGY_MAIN_FILES)),
        tuple(getattr(mod, "LEGACY_IGNORED_BACKUP_FILES", DEFAULT_IGNORED_BACKUP_FILES)),
        tuple(getattr(mod, "LEGACY_PLACEHOLDER_FILES", DEFAULT_PLACEHOLDER_FILES)),
    )


def _issue(level: str, category: str, path: str, message: str) -> dict[str, str]:
    return {"level": level, "category": category, "path": path, "message": message}


def _dedupe_issues(issues: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str, str, str]] = set()
    result: list[dict[str, str]] = []
    for item in issues:
        if not isinstance(item, dict):
            continue
        level = str(item.get("level", "info")).lower()
        if level not in ("info", "warning", "error"):
            level = "info"
        normalized = {
            "level": level,
            "category": str(item.get("category", "general")),
            "path": str(item.get("path", "")),
            "message": str(item.get("message", "")),
        }
        key = (normalized["level"], normalized["category"], normalized["path"], normalized["message"])
        if key not in seen:
            seen.add(key)
            result.append(normalized)
    return result


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        st = path.stat(follow_symlinks=False)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _validate_relative_posix_path(raw_name: str, *, allow_dir: bool = False) -> str:
    """校验归档或目标相对路径：禁止绝对路径、上级穿越、冒号盘符、非法字符与保留设备名。"""
    if not isinstance(raw_name, str) or not raw_name:
        raise ValueError("路径不能为空")
    if ":" in raw_name:
        raise ValueError(f"不安全的路径（禁止包含冒号或盘符）: {raw_name}")
    if raw_name.startswith(("/", "\\")):
        raise ValueError(f"不安全的绝对路径: {raw_name}")
    normalized = raw_name.replace("\\", "/")
    is_dir_entry = normalized.endswith("/")
    trimmed = normalized.rstrip("/") if (allow_dir and is_dir_entry) else normalized
    if not trimmed:
        if allow_dir and is_dir_entry:
            return ""
        raise ValueError(f"不安全的空路径: {raw_name}")
    parts = trimmed.split("/")
    for part in parts:
        if (
            not part
            or part in (".", "..")
            or _ILLEGAL_SEGMENT_RE.search(part)
            or part.endswith((".", " "))
            or _WINDOWS_RESERVED_RE.match(part)
        ):
            raise ValueError(f"不安全的相对路径段: {raw_name}")
    return "/".join(parts)


def _safe_target_path(target_root: Path, rel_path: str) -> Path:
    normalized = _validate_relative_posix_path(rel_path)
    root = target_root.resolve()
    if root.exists() and _is_reparse_or_symlink(root):
        raise ValueError(f"目标根目录不能是符号链接或目录联接: {root}")
    current = root
    for part in normalized.split("/"):
        current = current / part
        if current.exists() and _is_reparse_or_symlink(current):
            raise ValueError(f"目标路径不能经过符号链接或目录联接: {rel_path}")
    resolved = current.resolve(strict=False)
    if not resolved.is_relative_to(root):
        raise ValueError(f"目标路径越界: {rel_path}")
    return current


def _read_json_bytes(raw_bytes: bytes, label: str) -> Any:
    try:
        return json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"JSON 解析失败（{label}）: {exc}") from exc


def _read_json_file(path: Path) -> Any:
    return _read_json_bytes(path.read_bytes(), str(path))


def _dump_json_bytes(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _atomic_write_bytes(path: Path, raw_bytes: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    token = f"{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}"
    tmp = path.with_suffix(path.suffix + f".{token}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(raw_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _subprocess_kwargs() -> dict[str, Any]:
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def load_valid_task_entries(
    target_root: Path | str,
    *,
    fallback_root: Optional[Path | str] = None,
) -> set[str]:
    """从目标运行包 interface.json（或仓库 assets/interface.json）及其 import 文件收集全部有效任务 entry。"""
    target = Path(target_root).resolve()
    fb = Path(fallback_root).resolve() if fallback_root is not None else ROOT
    candidates = [
        target / "interface.json",
        target / "assets" / "interface.json",
        fb / "interface.json",
        fb / "assets" / "interface.json",
    ]
    interface_path = next((p for p in candidates if p.is_file()), None)
    if interface_path is None:
        return set()

    base_dir = interface_path.parent.resolve()
    queue: list[Path] = [interface_path.resolve()]
    visited: set[Path] = set()
    entries: set[str] = set()

    while queue:
        current = queue.pop(0)
        if current in visited or not current.is_file():
            continue
        visited.add(current)
        try:
            payload = _read_json_file(current)
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        tasks = payload.get("task")
        if isinstance(tasks, list):
            for task in tasks:
                if isinstance(task, dict):
                    entry = task.get("entry")
                    if isinstance(entry, str) and entry.strip():
                        entries.add(entry.strip())
        imports = payload.get("import")
        if isinstance(imports, list):
            for rel_import in imports:
                if not isinstance(rel_import, str) or not rel_import.strip():
                    continue
                child = (current.parent / rel_import).resolve()
                if child.is_relative_to(base_dir) and child not in visited:
                    queue.append(child)
    return entries


def check_target_processes(target_root: Path | str) -> dict[str, Any]:
    """Windows 下通过 PowerShell Get-CimInstance 检查目标运行包前缀下是否存在存活进程；非 Windows 或失败时安全降级。"""
    if os.name != "nt":
        return {"checked": False, "running": [], "warning": None}
    root_str = str(Path(target_root).resolve()).rstrip("\\/") + os.sep
    ps_script = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "$OutputEncoding = [Console]::OutputEncoding; "
        "$p = $env:HIF_CONVERT_TARGET_PREFIX; "
        "$selfPid = [int]$env:HIF_CONVERT_SELF_PID; "
        "$procs = @(Get-CimInstance Win32_Process "
        "-Filter \"Name='MaaGakumasu.exe' OR Name='MFAAvalonia.exe' OR Name='python.exe'\" "
        "-ErrorAction Stop | Where-Object { "
        "$_.ProcessId -ne $selfPid -and ( "
        "(-not $_.ExecutablePath -and ($_.Name -eq 'MaaGakumasu.exe' -or $_.Name -eq 'MFAAvalonia.exe')) -or "
        "($_.ExecutablePath -and $_.ExecutablePath.StartsWith($p, [System.StringComparison]::OrdinalIgnoreCase) -and "
        "($_.Name -ne 'python.exe' -or ($_.CommandLine -and $_.CommandLine -like '*agent_entry.py*'))) "
        ") "
        "} | Select-Object ProcessId, Name, ExecutablePath); "
        "if ($procs.Count -eq 0) { '[]' } else { $procs | ConvertTo-Json -Compress }"
    )
    env = {
        **os.environ,
        "HIF_CONVERT_TARGET_PREFIX": root_str,
        "HIF_CONVERT_SELF_PID": str(os.getpid()),
    }
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            env=env,
            **_subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "checked": False,
            "running": [],
            "warning": f"进程检测未能完成（{exc}），已降级继续，请自行确认已完全关闭目标目录中的 MaaGakumasu 前台。",
        }
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        hint = detail[0] if detail else f"exit={proc.returncode}"
        return {
            "checked": False,
            "running": [],
            "warning": f"进程检测执行失败（{hint}），已降级继续，请自行确认已完全关闭目标目录中的 MaaGakumasu 前台。",
        }
    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return {"checked": True, "running": [], "warning": None}
    try:
        parsed = json.loads(raw_out)
    except ValueError:
        return {
            "checked": False,
            "running": [],
            "warning": "进程检测输出无法解析，已降级继续，请自行确认已完全关闭目标目录中的 MaaGakumasu 前台。",
        }
    items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
    running: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict):
            running.append({
                "pid": item.get("ProcessId"),
                "name": str(item.get("Name") or ""),
                "executable_path": str(item.get("ExecutablePath") or ""),
            })
    return {"checked": True, "running": running, "warning": None}


def scan_backup_candidates(target_root: Path | str, *, limit: int = 10) -> list[dict[str, Any]]:
    """扫描 <target>/backup/ 下最新 legacy_v1_* 归档目录与 maa-settings-*.zip 备份文件。"""
    root = Path(target_root).resolve()
    backup_dir = root / "backup"
    if not backup_dir.is_dir():
        return []
    candidates: list[dict[str, Any]] = []
    try:
        children = list(backup_dir.iterdir())
    except OSError:
        return []
    for entry in children:
        if _is_reparse_or_symlink(entry):
            continue
        name = entry.name
        if entry.is_dir() and name.startswith("legacy_v1_"):
            kind = "archive_dir"
            label = "自动归档目录"
        elif entry.is_file() and name.lower().startswith("maa-settings-") and name.lower().endswith(".zip"):
            kind = "zip"
            label = "旧版设置备份 ZIP"
        else:
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            mtime = 0.0
        candidates.append({
            "path": str(entry),
            "rel_path": entry.relative_to(root).as_posix(),
            "name": name,
            "kind": kind,
            "label": label,
            "mtime": mtime,
            "mtime_text": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S") if mtime > 0 else "",
        })
    candidates.sort(key=lambda item: (item["mtime"], item["name"]), reverse=True)
    return candidates[:limit]


def _classify_single_legacy_strategy_file(filename: str, payload: dict[str, Any]) -> Optional[str]:
    lower = filename.lower()
    if lower in ("cards_priority.json", "cards_priority.before_visual_editor.json"):
        return "cards_priority.json"
    if lower == "hif_drink_profiles.json":
        return "hif_drink_profiles.json"
    if lower == "hif_custom_card_selection.json":
        return "hif_custom_card_selection.json"

    keys = set(payload.keys())
    if keys & _CARDS_PRIORITY_CONTENT_KEYS:
        return "cards_priority.json"
    if keys & _DRINK_PROFILES_CONTENT_KEYS:
        return "hif_drink_profiles.json"
    if "profiles" in payload and isinstance(payload["profiles"], dict):
        values = list(payload["profiles"].values())
        if payload.get("schema_version") == 1 or (values and all(isinstance(v, list) for v in values)):
            return "hif_drink_profiles.json"
        if "sourceRevision" in payload or payload.get("version") == 2 or (values and all(isinstance(v, dict) for v in values)):
            return "hif_custom_card_selection.json"
    return None


def _collect_legacy_strategy_files_from_mapping(
    raw_files: dict[str, bytes],
    *,
    source_prefix: str,
    issues: list[dict[str, str]],
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """从文件名 -> bytes 映射中解析 3 个旧主策略文件，按规处理备份快照与防御占位文件。"""
    main_files, ignored_backups, placeholders = _strategy_file_sets()
    parsed: dict[str, dict[str, Any]] = {}
    origins: dict[str, str] = {}

    by_lower = {name.lower(): (name, data) for name, data in raw_files.items()}

    for main_name in main_files:
        found = by_lower.get(main_name.lower())
        if found is None:
            continue
        orig_name, raw_bytes = found
        label = f"{source_prefix}{orig_name}"
        obj = _read_json_bytes(raw_bytes, label)
        if not isinstance(obj, dict):
            raise ValueError(f"旧策略文件必须是 JSON 对象: {label}")
        parsed[main_name] = obj
        origins[main_name] = label

    for bak_name in ignored_backups:
        found = by_lower.get(bak_name.lower())
        if found is None:
            continue
        orig_name, raw_bytes = found
        label = f"{source_prefix}{orig_name}"
        if "cards_priority.json" in parsed:
            issues.append(
                _issue(
                    "info",
                    "legacy_backup_ignored",
                    label,
                    f"已存在 cards_priority.json，忽略早期编辑器备份快照 {orig_name}。",
                )
            )
        else:
            obj = _read_json_bytes(raw_bytes, label)
            if not isinstance(obj, dict):
                raise ValueError(f"旧策略备份文件必须是 JSON 对象: {label}")
            parsed["cards_priority.json"] = obj
            origins["cards_priority.json"] = label
            issues.append(
                _issue(
                    "warning",
                    "legacy_backup_fallback",
                    label,
                    f"未找到 cards_priority.json，已回退读取早期快照 {orig_name}，请核对转换结果。",
                )
            )

    for placeholder_name in placeholders:
        found = by_lower.get(placeholder_name.lower())
        if found is None:
            continue
        orig_name, _ = found
        label = f"{source_prefix}{orig_name}"
        issues.append(
            _issue(
                "warning",
                "legacy_placeholder_file",
                label,
                f"检测到历史上未启用的防御占位文件 {orig_name}，已跳过。",
            )
        )

    if "strategy_v2.json" in by_lower and not parsed:
        orig_name, _ = by_lower["strategy_v2.json"]
        issues.append(
            _issue(
                "info",
                "already_v2",
                f"{source_prefix}{orig_name}",
                "来源目录中仅包含 Schema v2 文件 strategy_v2.json，未发现旧版 v1 策略文件。",
            )
        )

    return parsed, origins


def _probe_directory_instances_readonly(
    config_dir: Path,
    *,
    issues: list[dict[str, str]],
    label_prefix: str = "",
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], Optional[dict[str, Any]], Optional[bytes]]:
    """只读读取 config/instances/*.json、*.bak 与 config/config.json。"""
    instance_payloads: dict[str, dict[str, Any]] = {}
    bak_payloads: dict[str, dict[str, Any]] = {}
    config_payload: Optional[dict[str, Any]] = None
    config_raw: Optional[bytes] = None

    instances_dir = config_dir / "instances"
    if instances_dir.is_dir() and not _is_reparse_or_symlink(instances_dir):
        for entry in sorted(instances_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file() or _is_reparse_or_symlink(entry):
                continue
            rel = f"config/instances/{entry.name}"
            lower_name = entry.name.lower()
            if lower_name.endswith(".json"):
                try:
                    data = _read_json_file(entry)
                except (OSError, ValueError) as exc:
                    issues.append(_issue("warning", "instance_parse", f"{label_prefix}{rel}", f"跳过损坏的实例文件: {exc}"))
                    continue
                if isinstance(data, dict):
                    instance_payloads[rel] = data
                else:
                    issues.append(_issue("warning", "instance_parse", f"{label_prefix}{rel}", "实例文件顶层不是 JSON 对象，已跳过。"))
            elif lower_name.endswith(".bak"):
                try:
                    data = _read_json_file(entry)
                except (OSError, ValueError) as exc:
                    issues.append(_issue("warning", "bak_parse", f"{label_prefix}{rel}", f"跳过无法解析的迁移备份文件: {exc}"))
                    continue
                if isinstance(data, dict):
                    bak_payloads[rel] = data

    cfg_path = config_dir / "config.json"
    if cfg_path.is_file() and not _is_reparse_or_symlink(cfg_path):
        try:
            config_raw = cfg_path.read_bytes()
            parsed = _read_json_bytes(config_raw, f"{label_prefix}config/config.json")
            if isinstance(parsed, dict):
                config_payload = parsed
        except (OSError, ValueError) as exc:
            issues.append(_issue("warning", "config_parse", f"{label_prefix}config/config.json", f"读取 config.json 失败: {exc}"))

    return instance_payloads, bak_payloads, config_payload, config_raw


def _discover_zip_source(source: Path, *, target_root: Optional[Path]) -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    zip_infos: dict[str, zipfile.ZipInfo] = {}
    seen_lower: set[str] = set()

    main_files, ignored_backups, placeholders = _strategy_file_sets()
    all_legacy_names = {n.lower() for n in (*main_files, *ignored_backups, *placeholders)}

    with zipfile.ZipFile(source, "r") as archive:
        for info in archive.infolist():
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise ValueError(f"ZIP 包含不允许的符号链接: {info.filename}")
            if unix_mode not in (0, 0o100000, 0o040000):
                raise ValueError(f"ZIP 包含不支持的特殊文件类型: {info.filename}")
            is_dir = info.is_dir() or info.filename.endswith(("/", "\\"))
            norm = _validate_relative_posix_path(info.filename, allow_dir=is_dir)
            if is_dir:
                continue
            low = norm.lower()
            if low in seen_lower:
                raise ValueError(f"ZIP 包含重复路径条目: {info.filename}")
            seen_lower.add(low)
            zip_infos[norm] = info

        # 若全部文件均包在单一顶层文件夹下且其内部存在 config/ 或旧策略文件，自动剥离该外层目录。
        has_root_markers = (
            any(k.lower() == "backup-manifest.json" for k in zip_infos)
            or any(k.lower().startswith("config/") for k in zip_infos)
            or any("/" not in k and k.lower() in all_legacy_names for k in zip_infos)
        )
        if not has_root_markers and zip_infos:
            top_parts = {k.split("/", 1)[0] for k in zip_infos if "/" in k}
            if len(top_parts) == 1 and all("/" in k for k in zip_infos):
                prefix = next(iter(top_parts)) + "/"
                stripped = {k[len(prefix):]: v for k, v in zip_infos.items()}
                if (
                    any(k.lower() == "backup-manifest.json" for k in stripped)
                    or any(k.lower().startswith("config/") for k in stripped)
                    or any("/" not in k and k.lower() in all_legacy_names for k in stripped)
                ):
                    zip_infos = stripped
                    issues.append(
                        _issue("info", "zip_wrapper", prefix.rstrip("/"), f"已自动剥离 ZIP 外层包装目录 {prefix.rstrip('/')}。")
                    )

        def _read_member(rel_name: str) -> Optional[bytes]:
            info = zip_infos[rel_name]
            if info.file_size > _MAX_CONFIG_FILE_BYTES:
                issues.append(_issue("warning", "zip_file_too_large", rel_name, "配置文件体积超过安全上限，已跳过。"))
                return None
            return archive.read(info)

        manifest_files_lower: dict[str, Any] = {}
        manifest_key = next((k for k in zip_infos if k.lower() == "backup-manifest.json"), None)
        has_manifest = manifest_key is not None
        if manifest_key is not None:
            raw_manifest = _read_member(manifest_key)
            if raw_manifest is not None:
                try:
                    manifest = _read_json_bytes(raw_manifest, "zip:backup-manifest.json")
                    if isinstance(manifest, dict) and manifest.get("format") == 1 and isinstance(manifest.get("files"), dict):
                        manifest_files_lower = {str(k).lower(): v for k, v in manifest["files"].items()}
                except ValueError as exc:
                    issues.append(
                        _issue("warning", "zip_manifest", "backup-manifest.json", f"backup-manifest.json 无法解析，已忽略清单校验: {exc}")
                    )

        def _verify_manifest(rel_name: str, data: bytes) -> None:
            spec = manifest_files_lower.get(rel_name.lower())
            if not isinstance(spec, dict):
                return
            exp_bytes = spec.get("bytes")
            exp_sha = spec.get("sha256")
            if isinstance(exp_bytes, int) and len(data) != exp_bytes:
                issues.append(
                    _issue("warning", "zip_manifest", rel_name, f"清单字节数不一致（清单 {exp_bytes}，实际 {len(data)}）。")
                )
            if isinstance(exp_sha, str) and len(exp_sha) == 64:
                actual = hashlib.sha256(data).hexdigest()
                if actual.lower() != exp_sha.lower():
                    issues.append(_issue("warning", "zip_manifest", rel_name, "清单 SHA-256 校验不一致，请核对备份完整性。"))

        hif_raw: dict[str, bytes] = {}
        root_legacy_raw: dict[str, bytes] = {}
        instance_payloads: dict[str, dict[str, Any]] = {}
        bak_payloads: dict[str, dict[str, Any]] = {}
        passthrough_files: dict[str, bytes] = {}
        config_payload: Optional[dict[str, Any]] = None
        maa_option_payload: Optional[dict[str, Any]] = None

        for rel in sorted(zip_infos):
            rel_lower = rel.lower()
            parts = PurePosixPath(rel).parts
            parts_lower = tuple(part.lower() for part in parts)
            if len(parts) == 3 and parts_lower[0] == "config" and parts_lower[1] == "hif" and parts_lower[2].endswith(".json"):
                data = _read_member(rel)
                if data is None:
                    continue
                _verify_manifest(rel, data)
                hif_raw[parts[2]] = data
            elif len(parts) == 1 and parts_lower[0] in all_legacy_names:
                data = _read_member(rel)
                if data is not None:
                    root_legacy_raw[parts[0]] = data
            elif len(parts) == 3 and parts_lower[0] == "config" and parts_lower[1] == "instances":
                lower_name = parts_lower[2]
                if not lower_name.endswith((".json", ".bak")):
                    continue
                data = _read_member(rel)
                if data is None:
                    continue
                _verify_manifest(rel, data)
                canonical_inst_rel = f"config/instances/{parts[2]}"
                if lower_name.endswith(".json"):
                    try:
                        parsed = _read_json_bytes(data, f"zip:{rel}")
                    except ValueError as exc:
                        issues.append(_issue("warning", "instance_parse", canonical_inst_rel, f"跳过损坏的实例文件: {exc}"))
                        continue
                    if isinstance(parsed, dict):
                        instance_payloads[canonical_inst_rel] = parsed
                    else:
                        issues.append(_issue("warning", "instance_parse", canonical_inst_rel, "实例文件顶层不是 JSON 对象，已跳过。"))
                elif lower_name.endswith(".bak"):
                    try:
                        parsed = _read_json_bytes(data, f"zip:{rel}")
                    except ValueError as exc:
                        issues.append(_issue("warning", "bak_parse", canonical_inst_rel, f"跳过无法解析的备份文件: {exc}"))
                        continue
                    if isinstance(parsed, dict):
                        bak_payloads[canonical_inst_rel] = parsed
            elif rel_lower == "config/config.json":
                data = _read_member(rel)
                if data is None:
                    continue
                _verify_manifest(rel, data)
                passthrough_files["config/config.json"] = data
                try:
                    parsed = _read_json_bytes(data, f"zip:{rel}")
                    if isinstance(parsed, dict):
                        config_payload = parsed
                except ValueError as exc:
                    issues.append(_issue("warning", "config_parse", "config/config.json", f"config.json 解析失败: {exc}"))
            elif rel_lower == "config/maa_option.json":
                data = _read_member(rel)
                if data is None:
                    continue
                _verify_manifest(rel, data)
                passthrough_files["config/maa_option.json"] = data
                try:
                    parsed = _read_json_bytes(data, f"zip:{rel}")
                    if isinstance(parsed, dict):
                        maa_option_payload = parsed
                except ValueError as exc:
                    issues.append(_issue("warning", "maa_option_parse", "config/maa_option.json", f"maa_option.json 解析失败: {exc}"))
            elif rel_lower in ("appsettings.json", "resource/mfa_layout.json"):
                data = _read_member(rel)
                if data is None:
                    continue
                _verify_manifest(rel, data)
                passthrough_files[rel_lower] = data

    if hif_raw:
        strategy_files, strategy_origins = _collect_legacy_strategy_files_from_mapping(
            hif_raw, source_prefix="zip:config/hif/", issues=issues
        )
    elif root_legacy_raw:
        strategy_files, strategy_origins = _collect_legacy_strategy_files_from_mapping(
            root_legacy_raw, source_prefix="zip:", issues=issues
        )
    else:
        strategy_files, strategy_origins = {}, {}

    # 若 ZIP 仅包含顶层旧策略文件且不含实例配置，尝试从目标目录只读抢救旧日程选项。
    rescued_from_target = False
    target_instances: dict[str, dict[str, Any]] = {}
    target_baks: dict[str, dict[str, Any]] = {}
    target_config: Optional[dict[str, Any]] = None
    if not instance_payloads and not bak_payloads and config_payload is None and strategy_files and target_root is not None:
        target_cfg_dir = target_root / "config"
        if target_cfg_dir.is_dir():
            target_instances, target_baks, target_config, _ = _probe_directory_instances_readonly(
                target_cfg_dir, issues=issues, label_prefix="target:"
            )
            if target_instances or target_baks or target_config is not None:
                rescued_from_target = True

    if not strategy_files and not instance_payloads and not bak_payloads and not passthrough_files:
        raise ValueError(f"ZIP 中未发现任何可迁移的旧版配置或实例文件: {source}")

    return {
        "source_path": str(source),
        "source_kind": "zip",
        "source_label": "旧版设置备份 ZIP" if has_manifest else "旧版配置 ZIP",
        "is_legacy_share": False,
        "share_payload": None,
        "strategy_files": strategy_files,
        "strategy_file_sources": strategy_origins,
        "instance_payloads": instance_payloads,
        "bak_payloads": bak_payloads,
        "config_payload": config_payload,
        "maa_option_payload": maa_option_payload,
        "passthrough_files": passthrough_files,
        "has_instance_config": bool(instance_payloads),
        "rescued_schedule_from_target": rescued_from_target,
        "target_instance_payloads": target_instances,
        "target_bak_payloads": target_baks,
        "target_config_payload": target_config,
        "source_root_for_same_file_check": None,
        "issues": issues,
    }


def _read_dir_json_raw_map(directory: Path) -> dict[str, bytes]:
    raw_map: dict[str, bytes] = {}
    if not directory.is_dir() or _is_reparse_or_symlink(directory):
        return raw_map
    for entry in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
        if entry.is_file() and not _is_reparse_or_symlink(entry) and entry.suffix.lower() == ".json":
            raw_map[entry.name] = entry.read_bytes()
    return raw_map


def _discover_directory_source(source: Path, *, target_root: Optional[Path]) -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    main_files, ignored_backups, placeholders = _strategy_file_sets()
    all_legacy_names = {n.lower() for n in (*main_files, *ignored_backups, *placeholders)}

    is_runtime_root = (source / "config").is_dir()
    is_config_dir = not is_runtime_root and (
        (source / "hif").is_dir()
        or (source / "instances").is_dir()
        or (source.name.lower() == "config" and ((source / "config.json").is_file() or (source / "maa_option.json").is_file()))
    )

    if is_runtime_root or is_config_dir:
        config_dir = (source / "config") if is_runtime_root else source
        hif_dir = config_dir / "hif"
        hif_raw = _read_dir_json_raw_map(hif_dir)
        strategy_files, strategy_origins = _collect_legacy_strategy_files_from_mapping(
            hif_raw, source_prefix="config/hif/", issues=issues
        )

        # 若旧运行目录曾打开新版前台导致 config/hif/ 已被自动归档，按标记安全回退读取同目录内归档。
        if not strategy_files and is_runtime_root:
            marker_path = hif_dir / ".legacy_v1_archived.json"
            if marker_path.is_file() and not _is_reparse_or_symlink(marker_path):
                try:
                    marker = _read_json_file(marker_path)
                    archive_rel = marker.get("archive_rel_dir") if isinstance(marker, dict) else None
                    if isinstance(archive_rel, str) and archive_rel.strip():
                        archive_dir = _safe_target_path(source, archive_rel)
                        if archive_dir.is_dir():
                            archived_raw = _read_dir_json_raw_map(archive_dir)
                            strategy_files, strategy_origins = _collect_legacy_strategy_files_from_mapping(
                                archived_raw, source_prefix=f"{archive_rel.rstrip('/')}/", issues=issues
                            )
                            if strategy_files:
                                issues.append(
                                    _issue(
                                        "info",
                                        "archive_marker_fallback",
                                        archive_rel,
                                        f"源目录 config/hif/ 已由新版自动归档，已自动从 {archive_rel} 读取旧策略文件。",
                                    )
                                )
                except (OSError, ValueError):
                    pass

        instance_payloads, bak_payloads, config_payload, config_raw = _probe_directory_instances_readonly(
            config_dir, issues=issues
        )
        passthrough_files: dict[str, bytes] = {}
        if config_raw is not None:
            passthrough_files["config/config.json"] = config_raw

        maa_option_payload: Optional[dict[str, Any]] = None
        maa_opt_path = config_dir / "maa_option.json"
        if maa_opt_path.is_file() and not _is_reparse_or_symlink(maa_opt_path):
            try:
                raw = maa_opt_path.read_bytes()
                passthrough_files["config/maa_option.json"] = raw
                parsed = _read_json_bytes(raw, "config/maa_option.json")
                if isinstance(parsed, dict):
                    maa_option_payload = parsed
            except (OSError, ValueError) as exc:
                issues.append(_issue("warning", "maa_option_parse", "config/maa_option.json", f"读取 maa_option.json 失败: {exc}"))

        if is_runtime_root:
            for rel in ("appsettings.json", "resource/mfa_layout.json"):
                candidate = source / rel
                if candidate.is_file() and not _is_reparse_or_symlink(candidate):
                    passthrough_files[rel] = candidate.read_bytes()

        return {
            "source_path": str(source),
            "source_kind": "runtime_dir" if is_runtime_root else "config_dir",
            "source_label": "旧版运行目录" if is_runtime_root else "旧版 config 目录",
            "is_legacy_share": False,
            "share_payload": None,
            "strategy_files": strategy_files,
            "strategy_file_sources": strategy_origins,
            "instance_payloads": instance_payloads,
            "bak_payloads": bak_payloads,
            "config_payload": config_payload,
            "maa_option_payload": maa_option_payload,
            "passthrough_files": passthrough_files,
            "has_instance_config": bool(instance_payloads),
            "rescued_schedule_from_target": False,
            "target_instance_payloads": {},
            "target_bak_payloads": {},
            "target_config_payload": None,
            "source_root_for_same_file_check": str(source if is_runtime_root else source.parent),
            "issues": issues,
        }

    # 类型 C：自动归档目录 backup/legacy_v1_<ts>/ 或直接放有旧策略 JSON 的文件夹
    direct_raw = _read_dir_json_raw_map(source)
    has_any_legacy = any(name.lower() in all_legacy_names for name in direct_raw)
    if has_any_legacy or source.name.startswith("legacy_v1_"):
        strategy_files, strategy_origins = _collect_legacy_strategy_files_from_mapping(
            direct_raw, source_prefix="", issues=issues
        )
        target_instances: dict[str, dict[str, Any]] = {}
        target_baks: dict[str, dict[str, Any]] = {}
        target_config: Optional[dict[str, Any]] = None
        rescued_from_target = False
        if target_root is not None:
            target_cfg_dir = target_root / "config"
            if target_cfg_dir.is_dir():
                target_instances, target_baks, target_config, _ = _probe_directory_instances_readonly(
                    target_cfg_dir, issues=issues, label_prefix="target:"
                )
                if target_instances or target_baks or target_config is not None:
                    rescued_from_target = True
                    issues.append(
                        _issue(
                            "info",
                            "target_schedule_probe",
                            "config/instances/",
                            (
                                f"已只读探测目标目录配置（实例 {len(target_instances)} 份、迁移备份 {len(target_baks)} 份"
                                f"{'、含 config.json' if target_config is not None else ''}）以尝试抢救旧版 16 项日程选项。"
                            ),
                        )
                    )
        return {
            "source_path": str(source),
            "source_kind": "archive_dir",
            "source_label": "自动归档目录 / 旧策略文件夹",
            "is_legacy_share": False,
            "share_payload": None,
            "strategy_files": strategy_files,
            "strategy_file_sources": strategy_origins,
            "instance_payloads": {},
            "bak_payloads": {},
            "config_payload": None,
            "maa_option_payload": None,
            "passthrough_files": {},
            "has_instance_config": False,
            "rescued_schedule_from_target": rescued_from_target,
            "target_instance_payloads": target_instances,
            "target_bak_payloads": target_baks,
            "target_config_payload": target_config,
            "source_root_for_same_file_check": None,
            "issues": issues,
        }

    raise ValueError(
        f"无法识别的来源目录：{source}\n"
        "支持的来源目录包括：旧版运行目录（含 config/）、config/ 目录、backup/legacy_v1_* 归档目录或直接包含旧策略 JSON 的文件夹。"
    )


def _discover_single_file_source(source: Path) -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    if source.suffix.lower() != ".json":
        raise ValueError(f"不支持的单文件类型（仅支持 .zip 或 .json）: {source.name}")

    _, ignored_backups, placeholders = _strategy_file_sets()
    if source.name.lower() in {n.lower() for n in placeholders}:
        issues.append(
            _issue("warning", "legacy_placeholder_file", source.name, f"{source.name} 为历史防御占位文件，无可转换配置。")
        )
        return {
            "source_path": str(source),
            "source_kind": "single_file",
            "source_label": "单个旧版占位文件",
            "is_legacy_share": False,
            "share_payload": None,
            "strategy_files": {},
            "strategy_file_sources": {},
            "instance_payloads": {},
            "bak_payloads": {},
            "config_payload": None,
            "maa_option_payload": None,
            "passthrough_files": {},
            "has_instance_config": False,
            "rescued_schedule_from_target": False,
            "target_instance_payloads": {},
            "target_bak_payloads": {},
            "target_config_payload": None,
            "source_root_for_same_file_check": None,
            "issues": issues,
        }

    payload = _read_json_file(source)
    if not isinstance(payload, dict):
        raise ValueError(f"单文件 JSON 顶层必须是对象: {source}")

    if payload.get("schema_version") == strategy_v2.SCHEMA_VERSION and isinstance(payload.get("professions"), dict):
        raise ValueError(f"文件 {source.name} 已经是新版 Schema v2 策略文件（strategy_v2.json），无需转换。")
    if payload.get("format") == strategy_v2.SHARE_FORMAT:
        raise ValueError(f"文件 {source.name} 已经是新版 Schema v2 分享包，可直接在新版「HIF 策略」页导入，无需转换。")

    strategy_conv = _get_strategy_converter()
    if strategy_conv.detect_legacy_share_payload(payload):
        return {
            "source_path": str(source),
            "source_kind": "single_file",
            "source_label": "旧版单职业分享 JSON",
            "is_legacy_share": True,
            "share_payload": payload,
            "strategy_files": {},
            "strategy_file_sources": {},
            "instance_payloads": {},
            "bak_payloads": {},
            "config_payload": None,
            "maa_option_payload": None,
            "passthrough_files": {},
            "has_instance_config": False,
            "rescued_schedule_from_target": False,
            "target_instance_payloads": {},
            "target_bak_payloads": {},
            "target_config_payload": None,
            "source_root_for_same_file_check": None,
            "issues": issues,
        }

    classified = _classify_single_legacy_strategy_file(source.name, payload)
    if classified is not None:
        if source.name.lower() in {n.lower() for n in ignored_backups}:
            issues.append(
                _issue(
                    "warning",
                    "legacy_backup_single_file",
                    source.name,
                    f"正在直接转换早期编辑器备份快照 {source.name}，若存在更新的 cards_priority.json 建议优先使用后者。",
                )
            )
        return {
            "source_path": str(source),
            "source_kind": "single_file",
            "source_label": f"单个旧版策略文件（{classified}）",
            "is_legacy_share": False,
            "share_payload": None,
            "strategy_files": {classified: payload},
            "strategy_file_sources": {classified: str(source)},
            "instance_payloads": {},
            "bak_payloads": {},
            "config_payload": None,
            "maa_option_payload": None,
            "passthrough_files": {},
            "has_instance_config": False,
            "rescued_schedule_from_target": False,
            "target_instance_payloads": {},
            "target_bak_payloads": {},
            "target_config_payload": None,
            "source_root_for_same_file_check": None,
            "issues": issues,
        }

    if "TaskItems" in payload or "InstanceName" in payload:
        raise ValueError(
            f"文件 {source.name} 是实例配置文件，请直接传入包含它的旧版运行目录、config/ 目录或 maa-settings-*.zip。"
        )
    raise ValueError(
        f"无法识别的单文件 JSON：{source.name}。"
        "支持旧版单职业分享 JSON，或 cards_priority.json / hif_drink_profiles.json / hif_custom_card_selection.json。"
    )


def discover_source(
    source_path: Path | str,
    *,
    target_root: Optional[Path | str] = None,
) -> dict[str, Any]:
    """严格只读地识别 4 种旧版输入形态（ZIP / 运行或 config 目录 / 归档目录 / 单 JSON 文件）。"""
    source = Path(source_path).expanduser().resolve()
    if not source.exists():
        raise FileNotFoundError(f"来源路径不存在: {source}")
    target = Path(target_root).resolve() if target_root is not None else None

    if source.is_dir():
        return _discover_directory_source(source, target_root=target)
    if source.is_file():
        if source.suffix.lower() == ".zip" or zipfile.is_zipfile(source):
            return _discover_zip_source(source, target_root=target)
        return _discover_single_file_source(source)
    raise ValueError(f"不支持的来源路径类型: {source}")


def _resolve_catalog_root(target_root: Path, catalog_root: Optional[Path | str] = None) -> Path:
    if catalog_root is not None:
        return Path(catalog_root).resolve()
    candidate = target_root / "extensions" / "hif" / "catalog"
    if candidate.is_dir():
        return candidate
    return ROOT / "extensions" / "hif" / "catalog"


def _load_base_strategy_for_merge(
    target_root: Path,
    *,
    catalog: strategy_v2.StrategyCatalog,
    issues: list[dict[str, str]],
) -> Optional[dict[str, Any]]:
    target_strategy_path = target_root / strategy_v2.STRATEGY_V2_REL_PATH
    if target_strategy_path.is_file():
        try:
            existing = _read_json_file(target_strategy_path)
            errors = strategy_v2.validate_strategy_v2(existing, catalog=catalog)
            if not errors:
                return existing
            issues.append(
                _issue(
                    "warning",
                    "base_strategy_invalid",
                    strategy_v2.STRATEGY_V2_REL_PATH.as_posix(),
                    f"目标现有 strategy_v2.json 校验未通过，merge 模式已回退使用默认模板：{errors[0]}",
                )
            )
        except (OSError, ValueError) as exc:
            issues.append(
                _issue(
                    "warning",
                    "base_strategy_invalid",
                    strategy_v2.STRATEGY_V2_REL_PATH.as_posix(),
                    f"目标现有 strategy_v2.json 无法读取，merge 模式已回退使用默认模板：{exc}",
                )
            )
    for default_candidate in (
        target_root / strategy_v2.DEFAULT_STRATEGY_V2_REL_PATH,
        ROOT / strategy_v2.DEFAULT_STRATEGY_V2_REL_PATH,
    ):
        if default_candidate.is_file():
            try:
                default_data = _read_json_file(default_candidate)
                if not strategy_v2.validate_strategy_v2(default_data, catalog=catalog):
                    return default_data
            except (OSError, ValueError):
                continue
    return None


def _summarize_profession_cfg(prof_cfg: dict[str, Any], *, schedule_applied: bool) -> dict[str, Any]:
    battle = prof_cfg.get("battle") or {}
    acq = prof_cfg.get("acquisition") or {}
    drinks = prof_cfg.get("drinks") or {}
    sched = prof_cfg.get("schedule") or {}
    custom_shop = sched.get("custom_shop") or {}
    return {
        "priority_cards": len(battle.get("priority_card_ids") or []),
        "card_rules": len(battle.get("card_rules") or []),
        "play_sequences": len(battle.get("play_sequences") or []),
        "hold_priority_cards": len(battle.get("hold_priority_card_ids") or []),
        "no_extra_turn_cards": len(battle.get("no_extra_turn_card_ids") or []),
        "preferred_cards": len(acq.get("preferred_card_ids") or []),
        "swap_out_cards": len(acq.get("swap_out_card_ids") or []),
        "customizations": len(acq.get("customizations") or []),
        "preferred_drinks": len(drinks.get("preferred_drink_ids") or []),
        "shop_buy_drinks": len(drinks.get("shop_buy_drink_ids") or []),
        "disabled_drinks": len(drinks.get("disabled_drink_ids") or []),
        "drink_rules": len(drinks.get("battle_rules") or []),
        "schedule_applied": schedule_applied,
        "schedule_brief": {
            "lesson1": f"{sched.get('lesson1_attr', 'Vo')}/{sched.get('lesson1_category', '好调')}",
            "lesson2": f"{sched.get('lesson2_attr', 'Vo')}/{sched.get('lesson2_category', '好调')}",
            "sp_priority": list(sched.get("sp_priority") or []),
            "day3_action": str(sched.get("day3_action", "rest")),
            "day6_action": str(sched.get("day6_action", "rest")),
            "second_swap_mode": str(sched.get("second_swap_mode", "none")),
            "custom_enabled": bool(custom_shop.get("enabled", True)),
        },
    }


def _summarize_share_payload(share: dict[str, Any]) -> dict[str, Any]:
    data = share.get("data") or {}
    battle = data.get("battle") or {}
    sequences = data.get("sequences") or []
    acq = data.get("acquisition") or {}
    drinks = data.get("drinks") or {}
    return {
        "priority_cards": len(battle.get("priority_card_ids") or []),
        "card_rules": len(battle.get("card_rules") or []),
        "play_sequences": len(sequences),
        "hold_priority_cards": len(battle.get("hold_priority_card_ids") or []),
        "no_extra_turn_cards": len(battle.get("no_extra_turn_card_ids") or []),
        "preferred_cards": len(acq.get("preferred_card_ids") or []),
        "swap_out_cards": len(acq.get("swap_out_card_ids") or []),
        "customizations": len(acq.get("customizations") or []),
        "preferred_drinks": len(drinks.get("preferred_drink_ids") or []),
        "shop_buy_drinks": len(drinks.get("shop_buy_drink_ids") or []),
        "disabled_drinks": len(drinks.get("disabled_drink_ids") or []),
        "drink_rules": len(drinks.get("battle_rules") or []),
        "schedule_applied": "schedule" in data,
        "modules": list(share.get("modules") or []),
    }


def _ensure_output_not_in_source(out_file: Path, source_path: Path) -> None:
    if out_file == source_path:
        raise ValueError("输出路径不能与源文件路径相同（源文件严格只读）。")
    if source_path.is_dir() and out_file.is_relative_to(source_path):
        raise ValueError(f"输出路径不能位于只读源目录内部：{out_file}")


def _create_backup_dir(target_root: Path, *, now: Optional[datetime] = None) -> Path:
    root = target_root.resolve()
    if root.exists() and _is_reparse_or_symlink(root):
        raise ValueError(f"目标根目录不能是符号链接或目录联接: {root}")
    ts = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    backup_root = root / "backup"
    if backup_root.exists() and _is_reparse_or_symlink(backup_root):
        raise ValueError(f"目标备份目录不能是符号链接或目录联接: {backup_root}")
    candidate = backup_root / f"pre_convert_{ts}"
    suffix = 1
    while candidate.exists():
        candidate = backup_root / f"pre_convert_{ts}_{suffix}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def _apply_changes_with_rollback(
    target_root: Path,
    *,
    planned_writes: dict[str, bytes],
    planned_deletes: list[str],
    now: Optional[datetime] = None,
) -> tuple[Path, list[str], list[str], list[str]]:
    """先完整备份既有目标文件，再原子写入与清理；任意步骤失败立即全量回滚并保留备份。"""
    resolved_targets: dict[str, Path] = {}
    all_rels = list(dict.fromkeys([*planned_writes.keys(), *planned_deletes]))
    for rel in all_rels:
        tpath = _safe_target_path(target_root, rel)
        if tpath.is_dir():
            raise IsADirectoryError(f"目标位置存在同名目录，无法写入文件: {rel}")
        resolved_targets[rel] = tpath

    backup_dir = _create_backup_dir(target_root, now=now)
    previous_state: dict[str, Optional[bytes]] = {}
    backed_up_files: list[str] = []

    for rel in all_rels:
        tpath = resolved_targets[rel]
        if tpath.is_file():
            raw = tpath.read_bytes()
            previous_state[rel] = raw
            bak_path = backup_dir / PurePosixPath(rel)
            _atomic_write_bytes(bak_path, raw)
            if bak_path.stat().st_size != len(raw):
                raise OSError(f"备份校验失败: {rel}")
            backed_up_files.append(rel)
        else:
            previous_state[rel] = None

    applied_writes: list[str] = []
    applied_deletes: list[str] = []
    try:
        for rel, new_bytes in planned_writes.items():
            _atomic_write_bytes(resolved_targets[rel], new_bytes)
            applied_writes.append(rel)
        for rel in planned_deletes:
            tpath = resolved_targets[rel]
            if tpath.is_file():
                tpath.unlink()
                applied_deletes.append(rel)
    except Exception as exc:
        rollback_errors: list[str] = []
        for rel in reversed(applied_deletes):
            prev = previous_state.get(rel)
            if prev is not None:
                try:
                    _atomic_write_bytes(resolved_targets[rel], prev)
                except Exception as rb_exc:
                    rollback_errors.append(f"{rel}: {rb_exc}")
        for rel in reversed(applied_writes):
            prev = previous_state.get(rel)
            try:
                if prev is not None:
                    _atomic_write_bytes(resolved_targets[rel], prev)
                elif resolved_targets[rel].exists():
                    resolved_targets[rel].unlink()
            except Exception as rb_exc:
                rollback_errors.append(f"{rel}: {rb_exc}")
        if rollback_errors:
            raise RuntimeError(
                f"写入目标目录失败（{exc}），部分文件回滚失败（{'; '.join(rollback_errors)}），"
                f"请从备份目录手动恢复：{backup_dir}"
            ) from exc
        raise RuntimeError(
            f"写入目标目录失败（{exc}），已自动全量回滚目标文件，备份已保留在：{backup_dir}"
        ) from exc

    return backup_dir, backed_up_files, applied_writes, applied_deletes


def _issue_counts(issues: list[dict[str, str]]) -> dict[str, int]:
    counts = {"error": 0, "warning": 0, "info": 0}
    for item in issues:
        lvl = item.get("level", "info")
        if lvl in counts:
            counts[lvl] += 1
    return counts


def _persist_report_files(
    report: dict[str, Any],
    *,
    backup_dir: Optional[Path] = None,
    report_json_path: Optional[Path | str] = None,
) -> None:
    if backup_dir is not None:
        txt_path = backup_dir / "conversion_report.txt"
        json_path = backup_dir / "conversion_report.json"
        report["report_txt_path"] = str(txt_path)
        report["report_json_path"] = str(json_path)
        _atomic_write_bytes(txt_path, (render_report(report) + "\n").encode("utf-8"))
        _atomic_write_bytes(json_path, _dump_json_bytes(report))
    if report_json_path is not None:
        explicit_path = Path(report_json_path).expanduser().resolve()
        report["report_json_path"] = str(explicit_path)
        _atomic_write_bytes(explicit_path, _dump_json_bytes(report))


def convert_runtime(
    source_path: Path | str,
    *,
    target_root: Optional[Path | str] = None,
    output_path: Optional[Path | str] = None,
    dry_run: bool = False,
    strategy_only: bool = False,
    merge_mode: str = "merge",
    schedule_scope: str = "instance-profession",
    clean_removed_tasks: bool = False,
    share_profession: Optional[str] = None,
    report_json_path: Optional[Path | str] = None,
    skip_process_check: bool = False,
    catalog: Optional[strategy_v2.StrategyCatalog] = None,
    catalog_root: Optional[Path | str] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """执行旧版配置向 Schema v2 / 单层架构的端到端转换（支持预演、独立输出、安全备份与全量回滚）。"""
    if merge_mode not in ("merge", "overwrite"):
        raise ValueError(f"不支持的 merge_mode: {merge_mode!r}")
    if schedule_scope not in ("instance-profession", "all-configured"):
        raise ValueError(f"不支持的 schedule_scope: {schedule_scope!r}")
    if share_profession is not None and share_profession not in strategy_v2.PROFESSIONS:
        raise ValueError(f"不支持的职业名 {share_profession!r}，可选：{', '.join(strategy_v2.PROFESSIONS)}")

    target = Path(target_root).expanduser().resolve() if target_root is not None else ROOT
    resolved_catalog_root = _resolve_catalog_root(target, catalog_root)
    cat = catalog if catalog is not None else strategy_v2.load_catalog(resolved_catalog_root)

    discovered = discover_source(source_path, target_root=target)
    issues: list[dict[str, str]] = list(discovered.get("issues") or [])
    strategy_conv = _get_strategy_converter()
    instance_conv = _get_instance_converter()

    # 分支 1：单个旧版单职业分享 JSON → 新版 v2 分享包
    if discovered["is_legacy_share"]:
        if not share_profession:
            raise ShareProfessionRequiredError(
                "检测到旧版单职业分享文件，请通过 --share-profession 指定目标职业"
                f"（可选：{' / '.join(strategy_v2.PROFESSIONS)}）。"
            )
        src_file = Path(discovered["source_path"]).resolve()
        dest_file = (
            Path(output_path).expanduser().resolve()
            if output_path is not None
            else src_file.with_name(f"{src_file.stem}.v2_share.json")
        )
        _ensure_output_not_in_source(dest_file, src_file)

        share_res = strategy_conv.convert_legacy_share_to_v2(
            discovered["share_payload"],
            profession=share_profession,
            catalog=cat,
            catalog_root=resolved_catalog_root,
        )
        share_pkg = share_res["share"]
        share_errors = strategy_v2.validate_share_package(share_pkg, expected_profession=share_profession, catalog=cat)
        if share_errors:
            raise ValueError(f"转换后的 v2 分享包校验失败: {'; '.join(share_errors)}")
        issues.extend(share_res.get("issues") or [])
        issues = _dedupe_issues(issues)

        written_files: list[str] = []
        if not dry_run:
            _atomic_write_bytes(dest_file, _dump_json_bytes(share_pkg))
            written_files = [str(dest_file)]

        report: dict[str, Any] = {
            "ok": True,
            "mode": "dry_run" if dry_run else "share_output",
            "dry_run": dry_run,
            "source_path": discovered["source_path"],
            "source_kind": discovered["source_kind"],
            "source_label": discovered["source_label"],
            "target_root": str(target),
            "output_path": str(dest_file),
            "merge_mode": merge_mode,
            "schedule_scope": schedule_scope,
            "strategy_only": True,
            "clean_removed_tasks": False,
            "share_profession": share_profession,
            "backup_dir": None,
            "backed_up_files": [],
            "planned_files": [str(dest_file)],
            "written_files": written_files,
            "planned_removals": [],
            "removed_files": [],
            "converted_professions": [share_profession],
            "schedule_professions": [share_profession] if "schedule" in (share_pkg.get("data") or {}) else [],
            "schedule_sources_used": [],
            "enable_save_draw": False,
            "adapted_instances": [],
            "profession_summaries": {share_profession: _summarize_share_payload(share_pkg)},
            "strategy_stats": dict(share_res.get("stats") or {}),
            "issues": issues,
            "issue_counts": _issue_counts(issues),
            "report_txt_path": None,
            "report_json_path": None,
        }
        _persist_report_files(report, report_json_path=report_json_path)
        return report

    # 分支 2：策略 +（可选）实例/配置迁移
    if discovered["instance_payloads"] or discovered["bak_payloads"] or discovered["config_payload"] is not None:
        sched_res = instance_conv.extract_schedule_overrides_from_sources(
            instance_payloads=discovered["instance_payloads"],
            bak_payloads=discovered["bak_payloads"] or None,
            config_payload=discovered["config_payload"],
        )
    elif discovered["rescued_schedule_from_target"]:
        sched_res = instance_conv.extract_schedule_overrides_from_sources(
            instance_payloads=discovered["target_instance_payloads"],
            bak_payloads=discovered["target_bak_payloads"] or None,
            config_payload=discovered["target_config_payload"],
        )
    else:
        sched_res = {
            "schedule_by_profession": {},
            "enable_save_draw": False,
            "sources_used": [],
            "issues": [],
        }

    schedule_by_profession: dict[str, dict[str, Any]] = dict(sched_res.get("schedule_by_profession") or {})
    schedule_sources_used: list[str] = list(sched_res.get("sources_used") or [])
    enable_save_draw = bool(sched_res.get("enable_save_draw", False))
    issues.extend(sched_res.get("issues") or [])

    strategy_files = discovered["strategy_files"]
    has_strategy_work = bool(strategy_files) or bool(schedule_by_profession)

    converted_strategy: Optional[dict[str, Any]] = None
    converted_professions: list[str] = []
    strategy_stats: dict[str, Any] = {}
    profession_summaries: dict[str, dict[str, Any]] = {}

    if has_strategy_work:
        base_strategy = (
            _load_base_strategy_for_merge(target, catalog=cat, issues=issues) if merge_mode == "merge" else None
        )
        conv_res = strategy_conv.convert_legacy_strategy_data(
            cards_priority=strategy_files.get("cards_priority.json"),
            drink_profiles=strategy_files.get("hif_drink_profiles.json"),
            custom_card_selection=strategy_files.get("hif_custom_card_selection.json"),
            schedule_overrides_by_profession=schedule_by_profession or None,
            apply_schedule_to_all_configured=(schedule_scope == "all-configured"),
            base_strategy=base_strategy,
            merge_mode=merge_mode,
            catalog=cat,
            catalog_root=resolved_catalog_root,
        )
        converted_strategy = conv_res["strategy"]
        val_errors = strategy_v2.validate_strategy_v2(converted_strategy, catalog=cat)
        if val_errors:
            raise ValueError(f"转换后的 strategy_v2.json 校验失败: {'; '.join(val_errors)}")
        converted_professions = list(conv_res.get("converted_professions") or [])
        strategy_stats = dict(conv_res.get("stats") or {})
        issues.extend(conv_res.get("issues") or [])

        schedule_applied_set = set(schedule_by_profession.keys())
        if schedule_scope == "all-configured" and len(schedule_applied_set) == 1:
            schedule_applied_set.update(converted_professions)
        profs_dict = converted_strategy.get("professions") or {}
        summary_profs = [p for p in strategy_v2.PROFESSIONS if p in converted_professions or p in schedule_applied_set]
        for prof in summary_profs:
            if prof in profs_dict:
                profession_summaries[prof] = _summarize_profession_cfg(
                    profs_dict[prof],
                    schedule_applied=(prof in schedule_applied_set),
                )
    else:
        if output_path is not None:
            raise ValueError("来源中未发现可转换的旧版策略文件或旧版日程选项，无法输出 strategy_v2.json。")
        issues.append(
            _issue("info", "no_strategy_work", "", "来源中未发现旧版 v1 策略文件或旧版日程选项，保持现有 strategy_v2.json 不变。")
        )

    # 分支 2A：独立 --output 文件输出模式（不触碰目标运行包任何文件）
    if output_path is not None:
        assert converted_strategy is not None
        out_file = Path(output_path).expanduser().resolve()
        _ensure_output_not_in_source(out_file, Path(discovered["source_path"]).resolve())
        issues = _dedupe_issues(issues)
        written_files = []
        if not dry_run:
            _atomic_write_bytes(out_file, _dump_json_bytes(converted_strategy))
            written_files = [str(out_file)]
        report = {
            "ok": True,
            "mode": "dry_run" if dry_run else "standalone_output",
            "dry_run": dry_run,
            "source_path": discovered["source_path"],
            "source_kind": discovered["source_kind"],
            "source_label": discovered["source_label"],
            "target_root": str(target),
            "output_path": str(out_file),
            "merge_mode": merge_mode,
            "schedule_scope": schedule_scope,
            "strategy_only": True,
            "clean_removed_tasks": False,
            "share_profession": None,
            "backup_dir": None,
            "backed_up_files": [],
            "planned_files": [str(out_file)],
            "written_files": written_files,
            "planned_removals": [],
            "removed_files": [],
            "converted_professions": converted_professions,
            "schedule_professions": sorted(schedule_by_profession.keys()),
            "schedule_sources_used": schedule_sources_used,
            "enable_save_draw": enable_save_draw,
            "adapted_instances": [],
            "profession_summaries": profession_summaries,
            "strategy_stats": strategy_stats,
            "issues": issues,
            "issue_counts": _issue_counts(issues),
            "report_txt_path": None,
            "report_json_path": None,
        }
        _persist_report_files(report, report_json_path=report_json_path)
        return report

    # 分支 2B：写入目标运行包模式
    planned_writes: dict[str, bytes] = {}
    planned_deletes: list[str] = []
    adapted_instances: list[dict[str, Any]] = []

    if converted_strategy is not None:
        strategy_rel = strategy_v2.STRATEGY_V2_REL_PATH.as_posix()
        planned_writes[strategy_rel] = _dump_json_bytes(converted_strategy)
        marker_rel = strategy_v2.ARCHIVE_MARKER_REL_PATH.as_posix()
        if (target / marker_rel).is_file():
            planned_deletes.append(marker_rel)

    is_in_place = (
        discovered["source_root_for_same_file_check"] is not None
        and Path(discovered["source_root_for_same_file_check"]).resolve() == target
    )

    migrate_runtime_configs = (
        not strategy_only
        and discovered["source_kind"] in ("zip", "runtime_dir", "config_dir")
    )
    if migrate_runtime_configs:
        valid_entries = load_valid_task_entries(target, fallback_root=ROOT)
        for rel, inst_data in sorted(discovered["instance_payloads"].items()):
            adapted = instance_conv.adapt_instance_payload(
                inst_data,
                valid_task_entries=valid_entries or None,
                clean_removed_tasks=clean_removed_tasks,
                source_label=rel,
            )
            issues.extend(adapted.get("issues") or [])
            if adapted.get("enable_save_draw"):
                enable_save_draw = True
            changed = bool(adapted.get("changed", False))
            adapted_instances.append({
                "path": rel,
                "changed": changed,
                "removed_tasks": list(adapted.get("removed_tasks") or []),
            })
            new_bytes = _dump_json_bytes(adapted["data"])
            target_file = target / PurePosixPath(rel)
            if is_in_place and not changed:
                continue
            if target_file.is_file() and target_file.read_bytes() == new_bytes:
                continue
            planned_writes[rel] = new_bytes

        # 透传 config.json / appsettings.json / resource/mfa_layout.json（仅在内容变化时写入）
        for rel in ("config/config.json", "appsettings.json", "resource/mfa_layout.json"):
            raw = discovered["passthrough_files"].get(rel)
            if raw is None:
                continue
            target_file = target / PurePosixPath(rel)
            if target_file.is_file() and target_file.read_bytes() == raw:
                continue
            planned_writes[rel] = raw

        # 处理 config/maa_option.json 与旧版 HIF.HIF Debug -> save_draw 迁移
        maa_opt_rel = "config/maa_option.json"
        source_maa_opt_raw = discovered["passthrough_files"].get(maa_opt_rel)
        base_maa_opt = discovered["maa_option_payload"]
        if base_maa_opt is None:
            target_maa_opt_path = target / PurePosixPath(maa_opt_rel)
            if target_maa_opt_path.is_file():
                try:
                    parsed_opt = _read_json_file(target_maa_opt_path)
                    if isinstance(parsed_opt, dict):
                        base_maa_opt = parsed_opt
                except (OSError, ValueError):
                    base_maa_opt = None
        if enable_save_draw:
            updated_opt, opt_changed = instance_conv.apply_save_draw_to_maa_option(base_maa_opt)
            new_opt_bytes = _dump_json_bytes(updated_opt)
            target_maa_opt_path = target / PurePosixPath(maa_opt_rel)
            if not (target_maa_opt_path.is_file() and target_maa_opt_path.read_bytes() == new_opt_bytes):
                planned_writes[maa_opt_rel] = new_opt_bytes
            if opt_changed:
                issues.append(
                    _issue(
                        "info",
                        "debug_save_draw",
                        maa_opt_rel,
                        "检测到旧版启用了 HIF.HIF Debug，已迁移为 config/maa_option.json 的 save_draw=true。",
                    )
                )
        elif source_maa_opt_raw is not None:
            target_maa_opt_path = target / PurePosixPath(maa_opt_rel)
            if not (target_maa_opt_path.is_file() and target_maa_opt_path.read_bytes() == source_maa_opt_raw):
                planned_writes[maa_opt_rel] = source_maa_opt_raw
    elif enable_save_draw:
        issues.append(
            _issue(
                "info",
                "debug_save_draw",
                "config/maa_option.json",
                "检测到旧版实例曾启用 HIF.HIF Debug；当前未改写运行配置，如需手牌调试截图请在新版「设置 → 运行设置 → 启用保存截图」开启。",
            )
        )

    # 若目标 config/hif/ 仍留有旧 v1 文件，仅提示而不删除源文件（严格只读源）。
    if converted_strategy is not None:
        leftover_v1 = [
            name for name in strategy_v2.LEGACY_V1_FILENAMES if (target / "config" / "hif" / name).is_file()
        ]
        if leftover_v1:
            issues.append(
                _issue(
                    "info",
                    "target_legacy_v1_present",
                    "config/hif/",
                    f"目标 config/hif/ 仍存在旧版文件 {leftover_v1}，下次启动前台时将自动归档至 backup/legacy_v1_*，不会覆盖本次生成的 strategy_v2.json。",
                )
            )

    if not planned_writes and not planned_deletes:
        issues.append(_issue("info", "no_changes", "", "未检测到需要改写或清理的目标文件。"))

    backup_dir: Optional[Path] = None
    backed_up_files: list[str] = []
    written_files = []
    removed_files: list[str] = []

    if not dry_run and (planned_writes or planned_deletes):
        if not skip_process_check:
            proc_check = check_target_processes(target)
            if proc_check["warning"]:
                issues.append(_issue("warning", "process_check", str(target), proc_check["warning"]))
            if proc_check["running"]:
                proc_desc = ", ".join(f"{p['name']}(PID={p['pid']})" for p in proc_check["running"])
                raise RuntimeError(
                    f"检测到目标目录存在正在运行的程序：{proc_desc}。"
                    "请先完全关闭 MaaGakumasu 后重试（如确需跳过检测可加 --skip-process-check）。"
                )
        backup_dir, backed_up_files, written_files, removed_files = _apply_changes_with_rollback(
            target,
            planned_writes=planned_writes,
            planned_deletes=planned_deletes,
            now=now,
        )

    issues = _dedupe_issues(issues)
    report = {
        "ok": True,
        "mode": "dry_run" if dry_run else "runtime_write",
        "dry_run": dry_run,
        "source_path": discovered["source_path"],
        "source_kind": discovered["source_kind"],
        "source_label": discovered["source_label"],
        "target_root": str(target),
        "output_path": None,
        "merge_mode": merge_mode,
        "schedule_scope": schedule_scope,
        "strategy_only": strategy_only,
        "clean_removed_tasks": clean_removed_tasks,
        "share_profession": None,
        "backup_dir": str(backup_dir) if backup_dir is not None else None,
        "backed_up_files": backed_up_files,
        "planned_files": list(planned_writes.keys()),
        "written_files": written_files,
        "planned_removals": list(planned_deletes),
        "removed_files": removed_files,
        "converted_professions": converted_professions,
        "schedule_professions": sorted(schedule_by_profession.keys()),
        "schedule_sources_used": schedule_sources_used,
        "enable_save_draw": enable_save_draw,
        "adapted_instances": adapted_instances,
        "profession_summaries": profession_summaries,
        "strategy_stats": strategy_stats,
        "issues": issues,
        "issue_counts": _issue_counts(issues),
        "report_txt_path": None,
        "report_json_path": None,
    }
    _persist_report_files(report, backup_dir=backup_dir, report_json_path=report_json_path)
    return report


def render_report(report: dict[str, Any], *, interactive_preview: bool = False) -> str:
    """将 convert_runtime 返回的结果字典渲染为清晰的中文终端摘要报告。"""
    mode_labels = {
        "dry_run": "预演模式（Dry-Run，未写入磁盘）",
        "runtime_write": "运行包迁移（已写入）",
        "standalone_output": "独立文件输出（已写入）",
        "share_output": "单职业分享包转换（已写入）",
    }
    lines: list[str] = [
        "============================================================",
        "  HIF 旧版配置迁移报告",
        "============================================================",
        f"模式：{mode_labels.get(str(report.get('mode')), str(report.get('mode')))}",
        f"来源：{report.get('source_path')}（{report.get('source_label')}）",
    ]
    if report.get("output_path"):
        lines.append(f"输出：{report['output_path']}")
    else:
        lines.append(f"目标：{report.get('target_root')}")
        lines.append(
            f"选项：merge_mode={report.get('merge_mode')} | schedule_scope={report.get('schedule_scope')} | "
            f"strategy_only={'是' if report.get('strategy_only') else '否'}"
        )

    if report.get("backup_dir"):
        lines.append(f"备份：{report['backup_dir']}（已备份 {len(report.get('backed_up_files') or [])} 个既有文件）")

    prof_summaries: dict[str, dict[str, Any]] = report.get("profession_summaries") or {}
    if prof_summaries:
        lines.append("")
        lines.append("[按职业策略转换汇总]")
        ordered_profs = [p for p in strategy_v2.PROFESSIONS if p in prof_summaries]
        for extra_prof in prof_summaries:
            if extra_prof not in ordered_profs:
                ordered_profs.append(extra_prof)
        for prof in ordered_profs:
            item = prof_summaries[prof]
            sched_text = "已迁入" if item.get("schedule_applied") else "保持默认/原有"
            sched_brief = item.get("schedule_brief")
            if item.get("schedule_applied") and isinstance(sched_brief, dict):
                sched_text = (
                    f"已迁入（授业 {sched_brief.get('lesson1')} / {sched_brief.get('lesson2')}, "
                    f"第3/6天 {sched_brief.get('day3_action')}/{sched_brief.get('day6_action')}, "
                    f"二换 {sched_brief.get('second_swap_mode')}）"
                )
            lines.append(
                f"  - {prof}：优先卡 {item.get('priority_cards', 0)} | 规则 {item.get('card_rules', 0)} | "
                f"编排 {item.get('play_sequences', 0)} | 保留/限额外 {item.get('hold_priority_cards', 0)}/{item.get('no_extra_turn_cards', 0)} | "
                f"获取/换出 {item.get('preferred_cards', 0)}/{item.get('swap_out_cards', 0)} | 定制 {item.get('customizations', 0)} | "
                f"饮料(优先/购/禁/规) {item.get('preferred_drinks', 0)}/{item.get('shop_buy_drinks', 0)}/"
                f"{item.get('disabled_drinks', 0)}/{item.get('drink_rules', 0)} | 日程：{sched_text}"
            )

    adapted = report.get("adapted_instances") or []
    if adapted:
        lines.append("")
        lines.append("[实例配置适配汇总]")
        for inst in adapted:
            removed = inst.get("removed_tasks") or []
            removed_hint = f"，已清理废弃任务 {len(removed)} 项（{', '.join(removed)}）" if removed else ""
            state = "已适配更新" if inst.get("changed") else "无需改动"
            lines.append(f"  - {inst.get('path')}：{state}{removed_hint}")

    is_dry = bool(report.get("dry_run"))
    files_list = report.get("planned_files") if is_dry else report.get("written_files")
    removals_list = report.get("planned_removals") if is_dry else report.get("removed_files")
    lines.append("")
    lines.append("[计划文件变更]" if is_dry else "[已执行文件变更]")
    if files_list:
        for rel in files_list:
            lines.append(f"  + {rel}")
    if removals_list:
        for rel in removals_list:
            lines.append(f"  - {rel}（清理旧归档横幅标记）")
    if not files_list and not removals_list:
        lines.append("  （无文件变更）")

    issues: list[dict[str, str]] = report.get("issues") or []
    counts = report.get("issue_counts") or _issue_counts(issues)
    lines.append("")
    lines.append(
        f"[诊断与提示] 错误 {counts.get('error', 0)} 条 | 告警 {counts.get('warning', 0)} 条 | 提示 {counts.get('info', 0)} 条"
    )
    for level, title in (("error", "Error / 错误"), ("warning", "Warning / 告警（建议核对）"), ("info", "Info / 提示")):
        grouped = [it for it in issues if it.get("level") == level]
        if not grouped:
            continue
        lines.append(f"  {title}：")
        for it in grouped:
            path_part = f"({it['path']}) " if it.get("path") else ""
            lines.append(f"    - [{it.get('category', 'general')}] {path_part}{it.get('message', '')}")

    lines.append("")
    if is_dry:
        if interactive_preview:
            lines.append("提示：以上为本次迁移预演摘要，尚未写入任何文件，请在下方确认是否执行。")
        else:
            lines.append("提示：当前为预演模式，未修改任何文件；确认无误后请去掉 --dry-run 执行写入。")
    elif report.get("mode") == "share_output":
        lines.append("提示：新版 v2 分享包已生成，可在新版前台「HIF 策略」页直接导入。")
    elif report.get("mode") == "standalone_output":
        lines.append("提示：独立的 strategy_v2.json 已生成，目标运行包其余文件未被改动。")
    else:
        lines.append("提示：转换已完成，请启动 MaaGakumasu 检查实例连接、任务选项与「HIF 策略」页。")
        if report.get("backup_dir"):
            lines.append(f"如需回退，可从备份目录恢复：{report['backup_dir']}")
    return "\n".join(lines)


def _pick_path_via_windows_dialog(mode: str, initial_dir: Path) -> Optional[Path]:
    """在 Windows 下调用系统文件/文件夹选择框，失败时返回 None 交由手动输入。"""
    if os.name != "nt":
        return None
    if mode == "file":
        ps_script = (
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
            "$OutputEncoding = [Console]::OutputEncoding; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = [System.Windows.Forms.OpenFileDialog]::new(); "
            "$dlg.Title = '选择旧版设置 ZIP 或旧版策略/分享 JSON'; "
            "$dlg.Filter = '旧版配置 (*.zip;*.json)|*.zip;*.json|所有文件 (*.*)|*.*'; "
            "if ($env:HIF_PICKER_INIT -and (Test-Path -LiteralPath $env:HIF_PICKER_INIT)) { "
            "$dlg.InitialDirectory = $env:HIF_PICKER_INIT }; "
            "try { if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { $dlg.FileName } } "
            "finally { $dlg.Dispose() }"
        )
    else:
        ps_script = (
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
            "$OutputEncoding = [Console]::OutputEncoding; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = [System.Windows.Forms.FolderBrowserDialog]::new(); "
            "$dlg.Description = '选择旧版运行目录、config 目录或 backup/legacy_v1_* 归档目录'; "
            "if ($env:HIF_PICKER_INIT -and (Test-Path -LiteralPath $env:HIF_PICKER_INIT)) { "
            "$dlg.SelectedPath = $env:HIF_PICKER_INIT }; "
            "try { if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { $dlg.SelectedPath } } "
            "finally { $dlg.Dispose() }"
        )
    init_str = str(initial_dir) if initial_dir.exists() else ""
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            env={**os.environ, "HIF_PICKER_INIT": init_str},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    selected = (proc.stdout or "").strip()
    return Path(selected) if proc.returncode == 0 and selected else None


def _prompt_source_interactive(
    target_root: Path,
    *,
    input_fn: Callable[[str], str],
    dialog_fn: Callable[[str, Path], Optional[Path]] = _pick_path_via_windows_dialog,
) -> Optional[Path]:
    candidates = scan_backup_candidates(target_root)
    print("============================================================")
    print("  HIF 旧版配置迁移向导（严格只读源，写入前自动备份）")
    print("============================================================")
    if candidates:
        print(f"已在 {target_root / 'backup'} 中发现以下候选项：")
        for idx, item in enumerate(candidates, start=1):
            time_part = f"（{item['mtime_text']}）" if item["mtime_text"] else ""
            print(f"  [{idx}] [{item['label']}] {item['rel_path']}{time_part}")
    else:
        print(f"未在 {target_root / 'backup'} 中发现 legacy_v1_* 或 maa-settings-*.zip 备份。")
    print("  [M] 手动输入路径（支持 ZIP、旧版目录、legacy_v1_* 目录或单个旧 JSON）")
    if os.name == "nt":
        print("  [F] 打开系统选择文件对话框（选择 ZIP 或单个 JSON）")
        print("  [D] 打开系统选择文件夹对话框（选择旧版目录或归档目录）")
    print("  [0] 取消退出")

    while True:
        choice = input_fn("请输入选项编号或直接粘贴路径：").strip()
        if not choice or choice in ("0", "q", "Q"):
            return None
        if choice.isdigit():
            idx = int(choice)
            if 1 <= idx <= len(candidates):
                return Path(candidates[idx - 1]["path"])
            print(f"无效编号：{choice}，请重新输入。")
            continue
        upper = choice.upper()
        if upper == "M":
            raw_path = input_fn("请输入或拖入来源路径：").strip().strip("\"'")
            return Path(raw_path) if raw_path else None
        if upper == "F" and os.name == "nt":
            init_dir = (target_root / "backup") if (target_root / "backup").is_dir() else target_root
            picked = dialog_fn("file", init_dir)
            if picked is not None:
                return picked
            print("未选择文件，可继续选择或输入 0 退出。")
            continue
        if upper == "D" and os.name == "nt":
            init_dir = (target_root / "backup") if (target_root / "backup").is_dir() else target_root
            picked = dialog_fn("folder", init_dir)
            if picked is not None:
                return picked
            print("未选择文件夹，可继续选择或输入 0 退出。")
            continue
        # 允许用户直接粘贴路径
        cleaned = choice.strip("\"'")
        if Path(cleaned).expanduser().exists():
            return Path(cleaned).expanduser()
        print(f"无法识别的选项或路径不存在：{choice}，请重新输入。")


def _prompt_share_profession_interactive(input_fn: Callable[[str], str]) -> Optional[str]:
    print("检测到旧版单职业分享文件，请选择要转换的目标职业：")
    for idx, prof in enumerate(strategy_v2.PROFESSIONS, start=1):
        print(f"  [{idx}] {prof}")
    print("  [0] 取消退出")
    while True:
        choice = input_fn("请输入职业编号（1-6）：").strip()
        if not choice or choice in ("0", "q", "Q"):
            return None
        if choice in strategy_v2.PROFESSIONS:
            return choice
        if choice.isdigit() and 1 <= int(choice) <= len(strategy_v2.PROFESSIONS):
            return strategy_v2.PROFESSIONS[int(choice) - 1]
        print(f"无效选项：{choice}，请输入 1-6 或职业名称。")


def _target_has_instances(target_root: Path) -> bool:
    inst_dir = target_root / "config" / "instances"
    if not inst_dir.is_dir():
        return False
    return any(p.is_file() and p.suffix.lower() == ".json" for p in inst_dir.iterdir())


def _prompt_migration_scope_interactive(input_fn: Callable[[str], str]) -> bool:
    print("")
    print("检测到来源包含实例与任务配置，且目标目录已存在实例配置，请选择迁移范围：")
    print("  [1] 完整迁移（策略 + 实例/配置，先自动备份）")
    print("  [2] 仅迁移 HIF 策略（保留当前模拟器与任务配置）")
    while True:
        choice = input_fn("请选择 [1/2]（默认 1）：").strip()
        if choice in ("", "1"):
            return False
        if choice == "2":
            return True
        print("请输入 1 或 2。")


def _prompt_confirm_write(input_fn: Callable[[str], str]) -> bool:
    answer = input_fn("\n确认按上述预演结果执行写入吗？写入前将自动备份目标既有文件 [Y/n]: ").strip().lower()
    return answer in ("", "y", "yes")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="convert_legacy_config.py",
        description="将 MaaGakumasu-HIF 旧版 v1 策略与旧版实例配置安全迁移至 Schema v2 单层运行包。",
    )
    parser.add_argument(
        "source",
        nargs="?",
        default=None,
        help="旧版配置来源路径（maa-settings-*.zip、旧版运行/config 目录、backup/legacy_v1_* 或单个旧 JSON）",
    )
    parser.add_argument(
        "--source",
        dest="source_opt",
        default=None,
        help="显式指定旧版配置来源路径（与位置参数二选一）",
    )
    parser.add_argument(
        "--target",
        default=str(ROOT),
        help="目标新版运行包根目录（默认为当前脚本所属根目录）",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="独立输出转换后的 strategy_v2.json 或 v2 分享包路径，不改动目标运行包其余文件",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预演转换并打印报告，不写入任何目标文件",
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="跳过交互式菜单与写入前确认提示",
    )
    parser.add_argument(
        "--strategy-only",
        action="store_true",
        help="仅迁移 HIF 策略（仍会只读提取旧日程选项），保留目标现有模拟器与实例配置",
    )
    parser.add_argument(
        "--merge-mode",
        choices=("merge", "overwrite"),
        default="merge",
        help="策略合并模式：merge 仅替换来源涉及的职业（默认），overwrite 按空白骨架重建",
    )
    parser.add_argument(
        "--schedule-scope",
        choices=("instance-profession", "all-configured"),
        default="instance-profession",
        help="旧版 16 项日程选项作用域：仅写入实例当前职业（默认）或广播至全部已配置职业",
    )
    parser.add_argument(
        "--clean-removed-tasks",
        action="store_true",
        help="适配实例时自动清理已移除的上游非 HIF 任务（默认仅告警保留）",
    )
    parser.add_argument(
        "--share-profession",
        choices=strategy_v2.PROFESSIONS,
        default=None,
        help="转换单个旧版单职业分享 JSON 时的目标职业",
    )
    parser.add_argument(
        "--report-json",
        default=None,
        help="额外将 JSON 格式转换报告保存至指定路径",
    )
    parser.add_argument(
        "--skip-process-check",
        action="store_true",
        help="跳过写入前目标目录 MaaGakumasu/MFAAvalonia 存活进程检测",
    )
    parser.add_argument(
        "--no-pause",
        action="store_true",
        help="兼容批处理入口透传参数（脚本本身不暂停）",
    )
    return parser


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(
    argv: Optional[list[str]] = None,
    *,
    input_fn: Callable[[str], str] = input,
    dialog_fn: Callable[[str, Path], Optional[Path]] = _pick_path_via_windows_dialog,
) -> int:
    _configure_stdio_utf8()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.source and args.source_opt and args.source != args.source_opt:
        print("错误：位置参数 source 与 --source 不能同时指定不同路径。", file=sys.stderr)
        return 2

    target_root = Path(args.target).expanduser().resolve()
    raw_source = args.source_opt or args.source
    source_path: Optional[Path] = Path(raw_source.strip("\"'")).expanduser() if raw_source else None

    try:
        if source_path is None:
            if args.yes:
                print("错误：使用 --yes 非交互模式时必须提供来源路径（位置参数或 --source）。", file=sys.stderr)
                return 2
            source_path = _prompt_source_interactive(target_root, input_fn=input_fn, dialog_fn=dialog_fn)
            if source_path is None:
                print("已取消操作。")
                return 0

        discovered = discover_source(source_path, target_root=target_root)
        share_profession = args.share_profession
        if discovered["is_legacy_share"] and not share_profession:
            if args.yes:
                raise ShareProfessionRequiredError(
                    "检测到旧版单职业分享文件，请使用 --share-profession 指定目标职业"
                    f"（可选：{' / '.join(strategy_v2.PROFESSIONS)}）。"
                )
            try:
                share_profession = _prompt_share_profession_interactive(input_fn)
            except EOFError as exc:
                raise ShareProfessionRequiredError(
                    "检测到旧版单职业分享文件，请使用 --share-profession 指定目标职业"
                    f"（可选：{' / '.join(strategy_v2.PROFESSIONS)}）。"
                ) from exc
            if not share_profession:
                print("已取消操作。")
                return 0

        strategy_only = bool(args.strategy_only)
        if (
            not args.yes
            and not args.dry_run
            and not args.output
            and not strategy_only
            and not discovered["is_legacy_share"]
            and discovered["has_instance_config"]
            and _target_has_instances(target_root)
        ):
            strategy_only = _prompt_migration_scope_interactive(input_fn)

        if args.dry_run:
            report = convert_runtime(
                source_path,
                target_root=target_root,
                output_path=args.output,
                dry_run=True,
                strategy_only=strategy_only,
                merge_mode=args.merge_mode,
                schedule_scope=args.schedule_scope,
                clean_removed_tasks=args.clean_removed_tasks,
                share_profession=share_profession,
                report_json_path=args.report_json,
                skip_process_check=args.skip_process_check,
            )
            print(render_report(report))
            return 0

        if not args.yes:
            preview = convert_runtime(
                source_path,
                target_root=target_root,
                output_path=args.output,
                dry_run=True,
                strategy_only=strategy_only,
                merge_mode=args.merge_mode,
                schedule_scope=args.schedule_scope,
                clean_removed_tasks=args.clean_removed_tasks,
                share_profession=share_profession,
                skip_process_check=True,
            )
            print(render_report(preview, interactive_preview=True))
            if not preview["planned_files"] and not preview["planned_removals"]:
                return 0
            if not _prompt_confirm_write(input_fn):
                print("已取消写入，未改动任何文件。")
                return 0

        final_report = convert_runtime(
            source_path,
            target_root=target_root,
            output_path=args.output,
            dry_run=False,
            strategy_only=strategy_only,
            merge_mode=args.merge_mode,
            schedule_scope=args.schedule_scope,
            clean_removed_tasks=args.clean_removed_tasks,
            share_profession=share_profession,
            report_json_path=args.report_json,
            skip_process_check=args.skip_process_check,
        )
        print(render_report(final_report))
        return 0
    except EOFError:
        print("错误：交互输入已结束，未执行任何写入。非交互调用请传入来源路径并附加 --yes 或 --dry-run。", file=sys.stderr)
        return 2
    except ShareProfessionRequiredError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except (FileNotFoundError, ValueError, RuntimeError, OSError, zipfile.BadZipFile) as exc:
        print(f"转换失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
