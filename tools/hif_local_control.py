"""MaaGakumasu HIF 本地控制 CLI 客户端与可选本地 stdio MCP 封装（纯 Python 3.12 标准库，零第三方依赖）。"""

from __future__ import annotations

import os
import re
import sys
import json
import math
import time
import ctypes
import socket
import argparse
import subprocess
import http.client
from typing import Any, TextIO
from pathlib import Path
from dataclasses import dataclass
from collections.abc import Mapping, Callable

LOOPBACK_HOST = "127.0.0.1"
STATE_REL_PATH = Path("config/hif/.local_control.json")
EXECUTABLE_NAME = "MaaGakumasu.exe"
ENV_RUNTIME_DIR = "HIF_RUNTIME_DIR"
STATE_VERSION = 1

DEFAULT_TIMEOUT_SEC = 10.0
DEFAULT_LAUNCH_WAIT_SEC = 30.0
DEFAULT_POLL_INTERVAL_SEC = 0.2
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

MIN_LOGS_LIMIT = 1
MAX_LOGS_LIMIT = 200
DEFAULT_LOGS_LIMIT = 50

MIN_EXPLICIT_PORT = 1024
MAX_PORT = 65535

MCP_SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
MCP_DEFAULT_PROTOCOL_VERSION = "2024-11-05"
MCP_SERVER_INFO = {"name": "hif-local-control", "version": "1.0.0"}

_BEARER_PATTERN = re.compile(r"(Bearer\s+)([^\s\"',;]+)", re.IGNORECASE)
_REPO_ROOT = Path(__file__).resolve().parents[1]

# Windows OpenProcess / WaitForSingleObject 常量（不依赖 os.kill，避免在 Windows 发送控制台信号）
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x00000102
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_WIN32_KERNEL32: Any = None


class LocalControlError(RuntimeError):
    """本地控制客户端错误基类（消息始终经过令牌脱敏）。"""

    def __init__(self, message: str, *, status_code: int | None = None, code: str = "local_control_error") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class StateFileNotFoundError(LocalControlError):
    """未找到 .local_control.json 状态文件。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="state_not_found")


class InvalidStateError(LocalControlError):
    """状态文件损坏、版本不兼容或主机/端口非法。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="invalid_state")


class StaleStateError(LocalControlError):
    """状态文件记录的进程已退出（陈旧文件）。"""

    def __init__(self, message: str, *, pid: int) -> None:
        super().__init__(message, code="stale_pid")
        self.pid = pid


class UnauthorizedError(LocalControlError):
    """本地控制令牌鉴权失败（HTTP 401）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=401, code="unauthorized")


class ForbiddenError(LocalControlError):
    """请求被服务端安全策略拒绝（HTTP 403）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=403, code="forbidden")


class ConnectionFailedError(LocalControlError):
    """无法连接到本机环回控制服务或请求超时。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="connection_failed")


def redact_token(text: str, token: str | None = None) -> str:
    """从文本中清除 Bearer 令牌与指定 token 明文，防止泄漏到 stdout/stderr。"""
    if not text:
        return text
    cleaned = _BEARER_PATTERN.sub(r"\1<redacted>", text)
    if token:
        candidates = {token}
        if len(token) >= 8:
            candidates.add(token.lower())
            candidates.add(token.upper())
        for secret in sorted(candidates, key=len, reverse=True):
            if secret:
                cleaned = cleaned.replace(secret, "<redacted>")
    return cleaned


def redact_value(value: Any, token: str | None) -> Any:
    """递归脱敏返回数据结构中的 token 明文（不篡改正常业务文本）。"""
    if not token:
        return value
    candidates = {token}
    if len(token) >= 8:
        candidates.add(token.lower())
        candidates.add(token.upper())
    ordered = tuple(sorted((c for c in candidates if c), key=len, reverse=True))
    if not ordered:
        return value

    def _scrub(obj: Any) -> Any:
        if isinstance(obj, str):
            out = obj
            for secret in ordered:
                if secret in out:
                    out = out.replace(secret, "<redacted>")
            return out
        if isinstance(obj, list):
            return [_scrub(item) for item in obj]
        if isinstance(obj, tuple):
            return tuple(_scrub(item) for item in obj)
        if isinstance(obj, dict):
            return {_scrub(k): _scrub(v) for k, v in obj.items()}
        return obj

    return _scrub(value)


def ensure_loopback_host(host: str) -> str:
    """严格只允许连接 127.0.0.1，拒绝任何非环回主机或非常规写法。"""
    if not isinstance(host, str) or host.strip() != LOOPBACK_HOST:
        shown = repr(host) if not isinstance(host, str) else host
        raise InvalidStateError(f"安全策略拒绝连接非本机环回主机：{shown}（仅允许 {LOOPBACK_HOST}）。")
    return LOOPBACK_HOST


def validate_port(port: Any, *, allow_zero: bool = False, min_port: int = 1) -> int:
    """校验端口号合法性（显式拒绝 bool 与越界值）。"""
    if isinstance(port, bool) or not isinstance(port, int):
        raise InvalidStateError(f"端口号必须为整数，当前值非法：{port!r}。")
    if allow_zero and port == 0:
        return 0
    if not (min_port <= port <= MAX_PORT):
        allowed = f"0 或 {min_port}..{MAX_PORT}" if allow_zero else f"{min_port}..{MAX_PORT}"
        raise InvalidStateError(f"端口号超出允许范围（需为 {allowed}）：{port}。")
    return port


def validate_timeout(timeout: Any, *, name: str = "timeout") -> float:
    """校验超时时间为有限正数。"""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise LocalControlError(f"{name} 必须为正数。")
    value = float(timeout)
    if not math.isfinite(value) or value <= 0:
        raise LocalControlError(f"{name} 必须为大于 0 的有限数值。")
    return value


def _validate_request_path(path: str) -> str:
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise LocalControlError(f"非法的请求路径：{path!r}。")
    if any(ch in path for ch in ("\r", "\n", " ", "\t")):
        raise LocalControlError("请求路径包含非法空白或控制字符。")
    return path


def _get_win32_kernel32() -> Any:
    global _WIN32_KERNEL32
    if _WIN32_KERNEL32 is None:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        _WIN32_KERNEL32 = kernel32
    return _WIN32_KERNEL32


def is_pid_alive(pid: int) -> bool:
    """检测目标 PID 是否仍在运行（Windows 走 kernel32，避免 os.kill 副作用）。"""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        from ctypes import wintypes

        kernel32 = _get_win32_kernel32()
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
        if handle:
            try:
                return kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT
            finally:
                kernel32.CloseHandle(handle)
        err = ctypes.get_last_error()
        if err != _ERROR_ACCESS_DENIED:
            return False
        # 目标进程可能以管理员权限运行（如连接 MuMu ADB），降级权限再查退出码。
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            try:
                exit_code = wintypes.DWORD(0)
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                return bool(ok) and exit_code.value == _STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED

    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def state_file_path(runtime_dir: Path) -> Path:
    """返回运行目录下的本地控制状态文件路径。"""
    return Path(runtime_dir) / STATE_REL_PATH


def resolve_runtime_dir(
    runtime: str | Path | None = None,
    *,
    cwd: Path | None = None,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """按 --runtime > HIF_RUNTIME_DIR > 自动探测（当前目录 / ../MaaGakumasu-HIF）顺序解析运行目录。"""
    if runtime is not None and str(runtime).strip():
        return Path(runtime).expanduser().resolve()

    env_map = os.environ if env is None else env
    env_runtime = env_map.get(ENV_RUNTIME_DIR, "").strip()
    if env_runtime:
        return Path(env_runtime).expanduser().resolve()

    base_cwd = (Path.cwd() if cwd is None else Path(cwd)).resolve()
    base_repo = (_REPO_ROOT if repo_root is None else Path(repo_root)).resolve()

    # 去重保序：先看当前目录与同级 ../MaaGakumasu-HIF；仅当位于仓库子目录时才兜底仓库同级目录。
    raw_candidates = [base_cwd, (base_cwd.parent / "MaaGakumasu-HIF").resolve()]
    if base_cwd.is_relative_to(base_repo):
        raw_candidates.append((base_repo.parent / "MaaGakumasu-HIF").resolve())

    ordered_candidates: list[Path] = []
    for candidate in raw_candidates:
        if candidate not in ordered_candidates:
            ordered_candidates.append(candidate)

    for candidate in ordered_candidates:
        if state_file_path(candidate).is_file():
            return candidate
    for candidate in ordered_candidates:
        if (candidate / EXECUTABLE_NAME).is_file():
            return candidate

    for candidate in ordered_candidates[1:]:
        if candidate.is_dir():
            return candidate
    return base_cwd


@dataclass(frozen=True)
class ControlState:
    """解析后的 .local_control.json 运行状态（repr/str 永远隐藏 token）。"""

    version: int
    pid: int
    port: int
    token: str
    started_at: str
    state_path: Path
    host: str = LOOPBACK_HOST

    def __repr__(self) -> str:
        return (
            f"ControlState(version={self.version}, pid={self.pid}, host={self.host!r}, "
            f"port={self.port}, token='<redacted>', started_at={self.started_at!r}, "
            f"state_path={str(self.state_path)!r})"
        )

    __str__ = __repr__


def load_control_state(
    runtime_dir: str | Path,
    *,
    check_pid: bool = True,
    pid_checker: Callable[[int], bool] | None = None,
) -> ControlState:
    """读取并校验 <runtime>/config/hif/.local_control.json，拒绝陈旧死进程与非环回主机。"""
    resolved_runtime = Path(runtime_dir).expanduser().resolve()
    path = state_file_path(resolved_runtime)
    if not path.is_file():
        raise StateFileNotFoundError(
            f"未找到本地控制状态文件：{path}。"
            "请确认已使用 --local-control 启动 MaaGakumasu，或通过 --runtime / HIF_RUNTIME_DIR 指定正确运行目录。"
        )

    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise InvalidStateError(f"无法读取本地控制状态文件 {path}：{exc}") from exc

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        # 绝不把原始文件内容拼进报错，避免泄漏其中的 token。
        raise InvalidStateError(f"本地控制状态文件 JSON 格式损坏：{path}（第 {exc.lineno} 行）。") from exc

    if not isinstance(data, dict):
        raise InvalidStateError(f"本地控制状态文件根节点必须为 JSON 对象：{path}。")

    raw_token = data.get("token")
    secret_for_scrub = raw_token if isinstance(raw_token, str) else None

    version = data.get("version")
    if isinstance(version, bool) or version != STATE_VERSION:
        raise InvalidStateError(f"不支持的本地控制状态文件版本：{version!r}（期望 {STATE_VERSION}）。")

    host_raw = data.get("host", LOOPBACK_HOST)
    try:
        host = ensure_loopback_host(LOOPBACK_HOST if host_raw is None else host_raw)
    except InvalidStateError as exc:
        raise InvalidStateError(redact_token(str(exc), secret_for_scrub)) from exc

    pid = data.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise InvalidStateError(f"本地控制状态文件中的 pid 非法：{pid!r}。")

    port = validate_port(data.get("port"), allow_zero=False, min_port=1)

    if not isinstance(raw_token, str) or not raw_token.strip() or "\r" in raw_token or "\n" in raw_token:
        raise InvalidStateError(f"本地控制状态文件缺少有效的认证令牌：{path}。")

    started_at = data.get("started_at", "")
    if not isinstance(started_at, str):
        raise InvalidStateError(redact_token(f"本地控制状态文件中的 started_at 字段非法：{path}。", secret_for_scrub))

    if check_pid:
        checker = is_pid_alive if pid_checker is None else pid_checker
        if not checker(pid):
            raise StaleStateError(
                f"本地控制状态文件为陈旧文件，对应进程已退出（PID {pid}）：{path}。"
                "程序可能已关闭或异常退出，请重新以 --local-control 启动或执行 launch 命令。",
                pid=pid,
            )

    return ControlState(
        version=version,
        pid=pid,
        port=port,
        token=raw_token,
        started_at=started_at,
        state_path=path,
        host=host,
    )


def _extract_server_error(raw_body: bytes, token: str | None) -> str:
    text = raw_body.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return redact_token(text[:300], token)
    if isinstance(parsed, dict):
        err_val = parsed.get("error")
        msg_val = parsed.get("message")
        err_str = err_val.strip() if isinstance(err_val, str) and err_val.strip() else ""
        msg_str = msg_val.strip() if isinstance(msg_val, str) and msg_val.strip() else ""
        if err_str and msg_str and err_str != msg_str:
            return redact_token(f"{err_str}：{msg_str}", token)
        if err_str:
            return redact_token(err_str, token)
        if msg_str:
            return redact_token(msg_str, token)
        detail_val = parsed.get("detail")
        if isinstance(detail_val, str) and detail_val.strip():
            return redact_token(detail_val.strip(), token)
    return redact_token(text[:300], token)


class LocalControlClient:
    """面向 http://127.0.0.1:<port> 的轻量同步客户端（直连不走代理、不跟随重定向）。"""

    def __init__(self, state: ControlState, *, timeout: float = DEFAULT_TIMEOUT_SEC) -> None:
        self.host = ensure_loopback_host(state.host)
        self.port = validate_port(state.port, allow_zero=False, min_port=1)
        self.pid = state.pid
        self.state_path = state.state_path
        self.timeout = validate_timeout(timeout)
        self._token = state.token

    @classmethod
    def from_runtime(
        cls,
        runtime_dir: str | Path,
        *,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        pid_checker: Callable[[int], bool] | None = None,
    ) -> LocalControlClient:
        state = load_control_state(runtime_dir, check_pid=True, pid_checker=pid_checker)
        return cls(state, timeout=timeout)

    def __repr__(self) -> str:
        return f"LocalControlClient(host={self.host!r}, port={self.port}, pid={self.pid})"

    __str__ = __repr__

    def request_json(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        ensure_loopback_host(self.host)
        safe_path = _validate_request_path(path)
        verb = method.upper()

        headers: dict[str, str] = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "Connection": "close",
        }
        payload_bytes: bytes | None = None
        if body is not None:
            payload_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
            headers["Content-Length"] = str(len(payload_bytes))
        elif verb in ("POST", "PUT", "PATCH"):
            payload_bytes = b""
            headers["Content-Length"] = "0"

        # 使用 http.client.HTTPConnection 直连 127.0.0.1：天然免疫系统代理与 3xx 重定向令牌外泄，且不发送 Origin 头。
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(verb, safe_path, body=payload_bytes, headers=headers)
            response = conn.getresponse()
            status = response.status
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        except (TimeoutError, socket.timeout) as exc:
            raise ConnectionFailedError(
                redact_token(f"连接本地控制接口超时（{self.host}:{self.port}，{self.timeout:.1f}s）。", self._token)
            ) from exc
        except (OSError, http.client.HTTPException) as exc:
            detail = redact_token(str(exc), self._token)
            raise ConnectionFailedError(
                f"无法连接本地控制接口 http://{self.host}:{self.port}（PID {self.pid}）：{detail}"
            ) from exc
        finally:
            conn.close()

        if len(raw) > MAX_RESPONSE_BYTES:
            raise LocalControlError("本地控制接口响应体超过安全上限（4 MiB）。", status_code=status)

        if status == 401:
            raise UnauthorizedError(
                "鉴权失败（HTTP 401）：本地控制令牌无效或已过期，请确认目标实例正在运行并重新读取状态文件。"
            )
        if status == 403:
            detail = _extract_server_error(raw, self._token)
            suffix = f"（{detail}）" if detail else ""
            raise ForbiddenError(f"请求被本地控制接口拒绝（HTTP 403）{suffix}。")
        if not (200 <= status < 300):
            detail = _extract_server_error(raw, self._token)
            suffix = f"：{detail}" if detail else ""
            raise LocalControlError(f"本地控制接口返回错误（HTTP {status}）{suffix}。", status_code=status)

        try:
            parsed = json.loads(raw.decode("utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise LocalControlError(f"本地控制接口返回了非 JSON 响应（HTTP {status}）。", status_code=status) from exc

        if not isinstance(parsed, dict):
            raise LocalControlError(f"本地控制接口返回结构异常（期望 JSON 对象，HTTP {status}）。", status_code=status)
        return redact_value(parsed, self._token)

    def get_status(self) -> dict[str, Any]:
        return self.request_json("GET", "/v1/status")

    def start_task(self, *, resume: bool = False, instance_id: str | None = None) -> dict[str, Any]:
        if not isinstance(resume, bool):
            raise LocalControlError("resume 参数必须为布尔值。")
        normalized_id = _normalize_instance_id(instance_id)
        return self.request_json("POST", "/v1/task/start", {"resume": resume, "instance_id": normalized_id})

    def stop_task(self, *, instance_id: str | None = None) -> dict[str, Any]:
        normalized_id = _normalize_instance_id(instance_id)
        return self.request_json("POST", "/v1/task/stop", {"instance_id": normalized_id})

    def reload_strategy(self) -> dict[str, Any]:
        return self.request_json("POST", "/v1/strategy/reload")

    def get_logs(self, *, limit: int = DEFAULT_LOGS_LIMIT) -> dict[str, Any]:
        clamped = _validate_and_clamp_limit(limit)
        return self.request_json("GET", f"/v1/logs?limit={clamped}")


def _normalize_instance_id(instance_id: Any) -> str | None:
    if instance_id is None:
        return None
    if not isinstance(instance_id, str):
        raise LocalControlError("instance_id 参数必须为字符串或 null。")
    stripped = instance_id.strip()
    return stripped or None


def _validate_and_clamp_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise LocalControlError("limit 参数必须为整数。")
    return max(MIN_LOGS_LIMIT, min(MAX_LOGS_LIMIT, limit))


def _is_status_ready(status: dict[str, Any]) -> bool:
    """仅当服务端返回 ok=True 且已加载有效实例（instance_id 非空）才视为可安全接收 start/stop/logs。"""
    return status.get("ok") is True and bool(str(status.get("instance_id") or "").strip())


def launch_runtime(
    runtime_dir: str | Path,
    *,
    port: int = 0,
    wait_timeout: float = DEFAULT_LAUNCH_WAIT_SEC,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SEC,
    request_timeout: float = DEFAULT_TIMEOUT_SEC,
    pid_checker: Callable[[int], bool] | None = None,
    popen_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """以 detached 方式启动 <runtime>/MaaGakumasu.exe --local-control，并轮询就绪后返回 /v1/status。"""
    resolved_runtime = Path(runtime_dir).expanduser().resolve()
    checked_port = validate_port(port, allow_zero=True, min_port=MIN_EXPLICIT_PORT)
    total_wait = validate_timeout(wait_timeout, name="wait_timeout")
    interval = validate_timeout(poll_interval, name="poll_interval")
    req_timeout = validate_timeout(request_timeout, name="request_timeout")
    checker = is_pid_alive if pid_checker is None else pid_checker

    # 若已有存活且可响应的本地控制实例：已就绪直接复用，仍在初始化则直接轮询等待，绝不重复拉起双实例。
    existing_waiting_pid: int | None = None
    try:
        existing = load_control_state(resolved_runtime, check_pid=True, pid_checker=checker)
    except LocalControlError:
        existing = None
    if existing is not None:
        try:
            existing_status = LocalControlClient(existing, timeout=min(req_timeout, 3.0)).get_status()
        except LocalControlError:
            existing_status = None
        if existing_status is not None:
            if checked_port != 0 and existing.port != checked_port:
                raise LocalControlError(
                    f"运行目录已有活跃的本地控制实例（PID {existing.pid}，端口 {existing.port}），"
                    f"与请求的端口 {checked_port} 不一致。"
                )
            if _is_status_ready(existing_status):
                return existing_status
            existing_waiting_pid = existing.pid

    proc: Any = None
    if existing_waiting_pid is None:
        exe_path = resolved_runtime / EXECUTABLE_NAME
        if not exe_path.is_file():
            raise LocalControlError(f"未找到可执行文件：{exe_path}。请通过 --runtime / HIF_RUNTIME_DIR 指定有效运行目录。")

        cmd = [str(exe_path), "--local-control"]
        if checked_port != 0:
            cmd.append(f"--local-control-port={checked_port}")

        popen_kwargs: dict[str, Any] = {
            "cwd": str(resolved_runtime),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        launcher = subprocess.Popen if popen_factory is None else popen_factory
        try:
            proc = launcher(cmd, **popen_kwargs)
        except OSError as exc:
            raise LocalControlError(f"启动 {exe_path} 失败：{exc}") from exc

    deadline = time.monotonic() + total_wait
    last_error: str | None = (
        "本地控制接口已响应，但主界面或实例列表尚未就绪（instance_id 为空）"
        if existing_waiting_pid is not None
        else None
    )

    def _try_probe(remaining: float) -> dict[str, Any] | None:
        nonlocal last_error
        try:
            state = load_control_state(resolved_runtime, check_pid=True, pid_checker=checker)
            if checked_port != 0 and state.port != checked_port:
                last_error = f"当前状态文件端口为 {state.port}，等待端口 {checked_port} 就绪"
                return None
            probe_timeout = max(0.5, min(req_timeout, remaining))
            status = LocalControlClient(state, timeout=probe_timeout).get_status()
            if not _is_status_ready(status):
                if status.get("ok") is not True:
                    last_error = "本地控制接口已响应，但尚未返回就绪状态（ok 非 true）"
                else:
                    last_error = "本地控制接口已响应，但主界面或实例列表尚未就绪（instance_id 为空）"
                return None
            return status
        except (LocalControlError, PermissionError) as exc:
            last_error = redact_token(str(exc))
            return None

    while True:
        remaining = deadline - time.monotonic()
        status = _try_probe(max(0.5, remaining))
        if status is not None:
            return status

        if proc is not None:
            exit_code = proc.poll() if hasattr(proc, "poll") else None
            if exit_code is not None:
                # 退出后做一次最终探测，兼容短命拉起器移交给已存活子进程的场景。
                final_status = _try_probe(1.0)
                if final_status is not None:
                    return final_status
                raise LocalControlError(
                    f"启动 {EXECUTABLE_NAME} 失败：进程已提前退出（退出码 {exit_code}），未检测到就绪的本地控制接口。"
                )
        elif existing_waiting_pid is not None and not checker(existing_waiting_pid):
            raise LocalControlError(
                f"已有本地控制实例在就绪前已退出（PID {existing_waiting_pid}），请重新启动。"
            )

        if remaining <= 0:
            suffix = f"（最近状态：{last_error}）" if last_error else ""
            raise LocalControlError(
                f"等待本地控制接口就绪超时（{total_wait:.1f}s）：{state_file_path(resolved_runtime)}{suffix}"
            )
        time.sleep(min(interval, remaining))


MCP_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "hif_status",
        "description": "查询当前 MaaGakumasu HIF 本机运行状态（实例信息、任务运行状态、培育计数与策略路径）。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "hif_start_task",
        "description": "启动当前或指定实例的 HIF 任务（幂等，若已在运行则返回 already_running=true）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "resume": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否继续上次中断的任务",
                },
                "instance_id": {
                    "type": ["string", "null"],
                    "description": "目标实例 ID；留空或 null 则使用当前激活实例",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "hif_stop_task",
        "description": "停止当前或指定实例正在运行的 HIF 任务。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "instance_id": {
                    "type": ["string", "null"],
                    "description": "目标实例 ID；留空或 null 则使用当前激活实例",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "hif_reload_strategy",
        "description": "通知前台从磁盘重新读取 strategy_v2.json 并刷新已打开的 HIF 策略页。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "hif_recent_logs",
        "description": "读取当前实例最近 N 条监控面板日志（1..200，默认 50）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": MIN_LOGS_LIMIT,
                    "maximum": MAX_LOGS_LIMIT,
                    "default": DEFAULT_LOGS_LIMIT,
                    "description": "返回日志条数（1..200）",
                },
            },
            "additionalProperties": False,
        },
    },
)


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": redact_token(message)}}


class McpStdioServer:
    """标准极简 JSON-RPC 2.0 MCP stdio 封装，每次工具调用实时读取最新 .local_control.json。"""

    def __init__(
        self,
        runtime_dir: str | Path,
        *,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        pid_checker: Callable[[int], bool] | None = None,
    ) -> None:
        self.runtime_dir = Path(runtime_dir).expanduser().resolve()
        self.timeout = validate_timeout(timeout)
        self.pid_checker = pid_checker
        self.initialized = False

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return _jsonrpc_error(None, -32600, "无效请求：JSON-RPC 消息必须为对象。")

        has_id = "id" in message
        req_id = message.get("id")
        if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return _jsonrpc_error(req_id if has_id else None, -32600, "无效的 JSON-RPC 2.0 请求。")

        method = message["method"]
        params = message.get("params")

        if method == "notifications/initialized":
            self.initialized = True
            return None if not has_id else _jsonrpc_result(req_id, {})

        if not has_id and method.startswith("notifications/"):
            return None

        if method == "initialize":
            if params is not None and not isinstance(params, dict):
                return _jsonrpc_error(req_id, -32602, "initialize 的 params 必须为对象。")
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            negotiated = requested if requested in MCP_SUPPORTED_PROTOCOL_VERSIONS else MCP_DEFAULT_PROTOCOL_VERSION
            result = {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {}},
                "serverInfo": dict(MCP_SERVER_INFO),
            }
            return None if not has_id else _jsonrpc_result(req_id, result)

        if method == "ping":
            return None if not has_id else _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return None if not has_id else _jsonrpc_result(req_id, {"tools": list(MCP_TOOLS)})

        if method == "tools/call":
            if not has_id:
                return None
            return self._handle_tool_call(req_id, params)

        if not has_id:
            return None
        return _jsonrpc_error(req_id, -32601, f"不支持的方法：{method}")

    def _handle_tool_call(self, req_id: Any, params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            return _jsonrpc_error(req_id, -32602, "tools/call 的 params 必须为对象。")
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _jsonrpc_error(req_id, -32602, "tools/call 缺少有效的工具名 name。")
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, -32602, "tools/call 的 arguments 必须为对象。")

        try:
            call = self._prepare_tool_invocation(name, arguments)
        except ValueError as exc:
            return _jsonrpc_error(req_id, -32602, str(exc))

        try:
            client = LocalControlClient.from_runtime(
                self.runtime_dir,
                timeout=self.timeout,
                pid_checker=self.pid_checker,
            )
            payload = call(client)
        except LocalControlError as exc:
            return _jsonrpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": redact_token(str(exc))}],
                    "isError": True,
                },
            )

        text = json.dumps(payload, ensure_ascii=False)
        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": text}],
                "isError": False,
            },
        )

    @staticmethod
    def _prepare_tool_invocation(name: str, arguments: dict[str, Any]) -> Callable[[LocalControlClient], dict[str, Any]]:
        if name == "hif_status":
            _reject_extra_args(name, arguments, frozenset())
            return lambda client: client.get_status()

        if name == "hif_start_task":
            _reject_extra_args(name, arguments, frozenset({"resume", "instance_id"}))
            resume = arguments.get("resume", False)
            if not isinstance(resume, bool):
                raise ValueError("hif_start_task 参数 resume 必须为布尔值。")
            instance_id = arguments.get("instance_id")
            if instance_id is not None and not isinstance(instance_id, str):
                raise ValueError("hif_start_task 参数 instance_id 必须为字符串或 null。")
            return lambda client: client.start_task(resume=resume, instance_id=instance_id)

        if name == "hif_stop_task":
            _reject_extra_args(name, arguments, frozenset({"instance_id"}))
            instance_id = arguments.get("instance_id")
            if instance_id is not None and not isinstance(instance_id, str):
                raise ValueError("hif_stop_task 参数 instance_id 必须为字符串或 null。")
            return lambda client: client.stop_task(instance_id=instance_id)

        if name == "hif_reload_strategy":
            _reject_extra_args(name, arguments, frozenset())
            return lambda client: client.reload_strategy()

        if name == "hif_recent_logs":
            _reject_extra_args(name, arguments, frozenset({"limit"}))
            limit = arguments.get("limit", DEFAULT_LOGS_LIMIT)
            if isinstance(limit, bool) or not isinstance(limit, int):
                raise ValueError("hif_recent_logs 参数 limit 必须为整数。")
            return lambda client: client.get_logs(limit=limit)

        raise ValueError(f"未知的 MCP 工具：{name}")

    def serve(self, in_stream: TextIO, out_stream: TextIO) -> int:
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                response: dict[str, Any] | None = _jsonrpc_error(None, -32700, "JSON 解析失败。")
            else:
                response = self.handle_message(payload)
            if response is not None:
                out_stream.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
                out_stream.flush()
        return 0


def _reject_extra_args(tool_name: str, arguments: dict[str, Any], allowed: frozenset[str]) -> None:
    extra = sorted(set(arguments) - allowed)
    if extra:
        raise ValueError(f"{tool_name} 不接受未知参数：{', '.join(extra)}")


def build_parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--runtime",
        default=argparse.SUPPRESS,
        help="MaaGakumasu 运行目录（默认自动探测当前目录或 ../MaaGakumasu-HIF，亦支持环境变量 HIF_RUNTIME_DIR）",
    )
    shared.add_argument(
        "--timeout",
        type=float,
        default=argparse.SUPPRESS,
        help=f"单次 HTTP 请求超时秒数（默认 {DEFAULT_TIMEOUT_SEC:g}）",
    )

    parser = argparse.ArgumentParser(
        prog="hif_local_control.py",
        description="MaaGakumasu HIF 本地控制 CLI 客户端与本地 MCP stdio 封装（仅连 127.0.0.1）",
    )
    parser.add_argument(
        "--runtime",
        default=None,
        help="MaaGakumasu 运行目录（默认自动探测当前目录或 ../MaaGakumasu-HIF，亦支持环境变量 HIF_RUNTIME_DIR）",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SEC,
        help=f"单次 HTTP 请求超时秒数（默认 {DEFAULT_TIMEOUT_SEC:g}）",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("status", parents=[shared], help="查询当前 HIF 运行状态")

    start_parser = subparsers.add_parser("start", parents=[shared], help="启动 HIF 任务")
    start_parser.add_argument("--resume", action="store_true", help="是否继续上次中断的任务")
    start_parser.add_argument("--instance-id", default=None, help="目标实例 ID（留空使用当前实例）")

    stop_parser = subparsers.add_parser("stop", parents=[shared], help="停止 HIF 任务")
    stop_parser.add_argument("--instance-id", default=None, help="目标实例 ID（留空使用当前实例）")

    subparsers.add_parser("reload", parents=[shared], help="从磁盘重载 HIF 策略页配置")

    logs_parser = subparsers.add_parser("logs", parents=[shared], help="获取最近监控面板日志")
    logs_parser.add_argument("--limit", type=int, default=DEFAULT_LOGS_LIMIT, help="返回日志条数（1..200，默认 50）")

    launch_parser = subparsers.add_parser("launch", parents=[shared], help="以 detached 模式带 --local-control 启动运行包并等待就绪")
    launch_parser.add_argument("--port", type=int, default=0, help="监听端口（0 为自动空闲端口，或 1024..65535）")
    launch_parser.add_argument(
        "--wait-timeout",
        type=float,
        default=DEFAULT_LAUNCH_WAIT_SEC,
        help=f"等待本地控制接口就绪的超时秒数（默认 {DEFAULT_LAUNCH_WAIT_SEC:g}）",
    )

    subparsers.add_parser("mcp-stdio", parents=[shared], help="启动标准 JSON-RPC 2.0 本地 MCP stdio 服务")
    return parser


def run_cli(
    argv: list[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    stdin: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    pid_checker: Callable[[int], bool] | None = None,
    popen_factory: Callable[..., Any] | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    inp = sys.stdin if stdin is None else stdin

    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        timeout = validate_timeout(args.timeout)
        runtime_dir = resolve_runtime_dir(args.runtime, cwd=cwd, env=env)

        if args.command == "mcp-stdio":
            server = McpStdioServer(runtime_dir, timeout=timeout, pid_checker=pid_checker)
            return server.serve(inp, out)

        if args.command == "launch":
            result = launch_runtime(
                runtime_dir,
                port=args.port,
                wait_timeout=args.wait_timeout,
                request_timeout=timeout,
                pid_checker=pid_checker,
                popen_factory=popen_factory,
            )
        else:
            client = LocalControlClient.from_runtime(runtime_dir, timeout=timeout, pid_checker=pid_checker)
            if args.command == "status":
                result = client.get_status()
            elif args.command == "start":
                result = client.start_task(resume=bool(args.resume), instance_id=args.instance_id)
            elif args.command == "stop":
                result = client.stop_task(instance_id=args.instance_id)
            elif args.command == "reload":
                result = client.reload_strategy()
            elif args.command == "logs":
                result = client.get_logs(limit=args.limit)
            else:
                raise LocalControlError(f"不支持的子命令：{args.command}")

        out.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        out.flush()
        return 0
    except LocalControlError as exc:
        err.write(f"错误：{redact_token(str(exc))}\n")
        err.flush()
        return 1


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    return run_cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
