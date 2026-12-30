"""本地控制 CLI 客户端与本地 MCP stdio 封装回归测试（基于真实本地 ThreadingHTTPServer）。"""

from __future__ import annotations

import io
import os
import ast
import sys
import hmac
import json
import time
import pathlib
import tempfile
import unittest
import importlib
import threading
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import hif_local_control as cli  # noqa: E402

SAMPLE_TOKEN = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


class _MockLocalControlServer:
    """严格复刻 MFAAvalonia --local-control 环回服务端安全不变量与 5 个端点的本地 mock 服务。"""

    def __init__(self, token: str = SAMPLE_TOKEN) -> None:
        self.token = token
        self.running = False
        self.instance_id = "default"
        self.instance_name = "HIF默认实例"
        self.reload_count = 0
        self.requests: list[dict] = []
        self.logs: list[dict[str, str]] = [
            {"time": "12:00:01", "content": "HIF任务启动"},
            {"time": "12:00:02", "content": "进入第1天授业"},
            {"time": "12:00:03", "content": "完成本战1，分数 1323033"},
        ]
        self.echo_token_in_status = False
        self.force_500_with_token = False
        self.empty_instance_id_remaining = 0
        self.ui_not_ready_503 = False
        self._lock = threading.Lock()
        self.httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        assert self.httpd is not None
        return int(self.httpd.server_address[1])

    def start(self) -> None:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

            def _send_json(self, status_code: int, payload: dict) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def _authorize_and_record(self, raw_body: bytes) -> bool:
                origin = self.headers.get("Origin")
                host = self.headers.get("Host", "")
                auth = self.headers.get("Authorization", "")
                with parent._lock:
                    parent.requests.append(
                        {
                            "method": self.command,
                            "path": self.path,
                            "host": host,
                            "origin": origin,
                            "auth": auth,
                            "body": raw_body.decode("utf-8", errors="replace"),
                        }
                    )
                if origin:
                    self._send_json(403, {"ok": False, "error": "origin forbidden"})
                    return False
                host_only = host.split(":", 1)[0].lower()
                if host_only not in ("127.0.0.1", "localhost"):
                    self._send_json(403, {"ok": False, "error": "host forbidden"})
                    return False
                expected = f"Bearer {parent.token}"
                if not hmac.compare_digest(auth, expected):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return False
                return True

            def do_GET(self) -> None:  # noqa: N802
                if not self._authorize_and_record(b""):
                    return
                parsed = urlparse(self.path)
                if parent.force_500_with_token:
                    self._send_json(500, {"ok": False, "error": f"boom token={parent.token}"})
                    return
                if parsed.path == "/v1/status":
                    with parent._lock:
                        if parent.empty_instance_id_remaining > 0:
                            parent.empty_instance_id_remaining -= 1
                            inst_id = ""
                            inst_name = ""
                        else:
                            inst_id = parent.instance_id
                            inst_name = parent.instance_name
                        payload = {
                            "ok": True,
                            "pid": os.getpid(),
                            "instance_id": inst_id,
                            "instance_name": inst_name,
                            "running": parent.running,
                            "is_starting": False,
                            "produce_count": {"remaining": 3, "target": 5},
                            "strategy_path": "config/hif/strategy_v2.json",
                            "started_at": "2026-12-30T11:00:00Z",
                        }
                        if parent.echo_token_in_status:
                            payload["debug_echo"] = f"leaked-{parent.token}"
                    self._send_json(200, payload)
                    return
                if parsed.path == "/v1/logs":
                    query = parse_qs(parsed.query)
                    raw_limit = query.get("limit", ["50"])[0]
                    try:
                        limit = max(1, min(200, int(raw_limit)))
                    except ValueError:
                        limit = 50
                    with parent._lock:
                        items = parent.logs[-limit:]
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "instance_id": parent.instance_id,
                            "count": len(items),
                            "items": items,
                        },
                    )
                    return
                self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b""
                if not self._authorize_and_record(raw_body):
                    return
                if parent.force_500_with_token:
                    self._send_json(500, {"ok": False, "error": f"post failed Authorization: Bearer {parent.token}"})
                    return
                if parent.ui_not_ready_503:
                    self._send_json(
                        503,
                        {
                            "ok": False,
                            "error": "ui_not_ready",
                            "message": "主界面或实例列表尚未就绪，请稍后重试。",
                        },
                    )
                    return
                body_obj = json.loads(raw_body.decode("utf-8")) if raw_body.strip() else {}
                parsed = urlparse(self.path)
                if parsed.path == "/v1/task/start":
                    with parent._lock:
                        already = parent.running
                        parent.running = True
                        target_id = body_obj.get("instance_id") or parent.instance_id
                        parent.instance_id = target_id
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "action": "start",
                            "already_running": already,
                            "instance_id": target_id,
                        },
                    )
                    return
                if parsed.path == "/v1/task/stop":
                    with parent._lock:
                        was_running = parent.running
                        parent.running = False
                        target_id = body_obj.get("instance_id") or parent.instance_id
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "action": "stop",
                            "was_running": was_running,
                            "instance_id": target_id,
                        },
                    )
                    return
                if parsed.path == "/v1/strategy/reload":
                    with parent._lock:
                        parent.reload_count += 1
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "action": "reload_strategy",
                            "reloaded": True,
                        },
                    )
                    return
                self._send_json(404, {"ok": False, "error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None


def _write_state(
    runtime_dir: pathlib.Path,
    *,
    pid: int | None = None,
    port: int,
    token: str = SAMPLE_TOKEN,
    version: int = 1,
    started_at: str = "2026-12-30T11:00:00Z",
    extra: dict | None = None,
) -> pathlib.Path:
    state_path = runtime_dir / "config" / "hif" / ".local_control.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict = {
        "version": version,
        "pid": os.getpid() if pid is None else pid,
        "port": port,
        "token": token,
        "started_at": started_at,
    }
    if extra:
        payload.update(extra)
    state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return state_path


class HifLocalControlCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = pathlib.Path(self._tmp.name)
        self.runtime_dir = self.tmp_root / "MaaGakumasu-HIF"
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.server = _MockLocalControlServer()
        self.server.start()
        _write_state(self.runtime_dir, pid=os.getpid(), port=self.server.port, token=self.server.token)

    def tearDown(self) -> None:
        self.server.close()
        self._tmp.cleanup()

    def _run(self, argv: list[str], *, stdin_text: str = "", **kwargs) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        inp = io.StringIO(stdin_text)
        code = cli.run_cli(argv, stdout=out, stderr=err, stdin=inp, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def test_pure_stdlib_and_zero_maa_import(self) -> None:
        source_path = ROOT / "tools" / "hif_local_control.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".", 1)[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".", 1)[0])
        self.assertNotIn("maa", imported_roots)
        non_stdlib = imported_roots - set(sys.stdlib_module_names)
        self.assertEqual(non_stdlib, set(), f"不允许第三方依赖：{non_stdlib}")

        blocked = {k: None for k in list(sys.modules) if k == "maa" or k.startswith("maa.")}
        with patch.dict(sys.modules, blocked), patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
            reloaded = importlib.reload(cli)
            self.assertEqual(reloaded.LOOPBACK_HOST, "127.0.0.1")

    def test_all_five_cli_subcommands_end_to_end(self) -> None:
        # 1. status
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "status"])
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertNotIn(self.server.token, out)
        status_data = json.loads(out)
        self.assertTrue(status_data["ok"])
        self.assertFalse(status_data["running"])
        self.assertEqual(status_data["instance_id"], "default")

        # 校验请求头满足安全契约：Bearer + 无 Origin + 127.0.0.1 Host
        req0 = self.server.requests[-1]
        self.assertEqual(req0["method"], "GET")
        self.assertEqual(req0["path"], "/v1/status")
        self.assertIsNone(req0["origin"])
        self.assertTrue(req0["host"].startswith("127.0.0.1"))
        self.assertEqual(req0["auth"], f"Bearer {self.server.token}")

        # 2. start（带 --resume 与 --instance-id，以及再次启动幂等返回 already_running=True）
        code, out, err = self._run(
            ["--runtime", str(self.runtime_dir), "start", "--resume", "--instance-id", "inst-2"]
        )
        self.assertEqual(code, 0, err)
        self.assertNotIn(self.server.token, out + err)
        start_data = json.loads(out)
        self.assertEqual(start_data, {"ok": True, "action": "start", "already_running": False, "instance_id": "inst-2"})
        self.assertEqual(json.loads(self.server.requests[-1]["body"]), {"resume": True, "instance_id": "inst-2"})

        code, out, err = self._run(["start", "--runtime", str(self.runtime_dir)])
        self.assertEqual(code, 0, err)
        start_again = json.loads(out)
        self.assertTrue(start_again["already_running"])
        self.assertEqual(json.loads(self.server.requests[-1]["body"]), {"resume": False, "instance_id": None})

        # 3. stop
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "stop", "--instance-id", "inst-2"])
        self.assertEqual(code, 0, err)
        self.assertNotIn(self.server.token, out + err)
        stop_data = json.loads(out)
        self.assertEqual(stop_data, {"ok": True, "action": "stop", "was_running": True, "instance_id": "inst-2"})
        self.assertEqual(json.loads(self.server.requests[-1]["body"]), {"instance_id": "inst-2"})

        # 4. reload
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "reload"])
        self.assertEqual(code, 0, err)
        self.assertNotIn(self.server.token, out + err)
        self.assertEqual(json.loads(out), {"ok": True, "action": "reload_strategy", "reloaded": True})
        self.assertEqual(self.server.reload_count, 1)

        # 5. logs（含默认 50、显式 2、越界夹紧到 200 与 1）
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "logs", "--limit", "2"])
        self.assertEqual(code, 0, err)
        self.assertNotIn(self.server.token, out + err)
        logs_data = json.loads(out)
        self.assertEqual(logs_data["count"], 2)
        self.assertEqual(len(logs_data["items"]), 2)
        self.assertEqual(self.server.requests[-1]["path"], "/v1/logs?limit=2")

        code, out, err = self._run(["--runtime", str(self.runtime_dir), "logs", "--limit", "999"])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.server.requests[-1]["path"], "/v1/logs?limit=200")

        code, out, err = self._run(["--runtime", str(self.runtime_dir), "logs", "--limit", "0"])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.server.requests[-1]["path"], "/v1/logs?limit=1")

    def test_token_redaction_and_zero_leakage(self) -> None:
        state = cli.load_control_state(self.runtime_dir)
        self.assertNotIn(self.server.token, repr(state))
        self.assertNotIn(self.server.token, str(state))
        client = cli.LocalControlClient(state)
        self.assertNotIn(self.server.token, repr(client))

        # 即使服务端在 200 响应或 500 错误体中回显 token，CLI 也不得泄漏
        self.server.echo_token_in_status = True
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "status"])
        self.assertEqual(code, 0, err)
        self.assertNotIn(self.server.token, out)
        self.assertNotIn(self.server.token, err)
        self.assertIn("<redacted>", out)

        self.server.echo_token_in_status = False
        self.server.force_500_with_token = True
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "status"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertNotIn(self.server.token, err)
        self.assertIn("500", err)

        # 损坏的状态文件含 token 明文时，错误提示绝不泄漏 token
        bad_runtime = self.tmp_root / "corrupt-rt"
        bad_state = bad_runtime / "config" / "hif" / ".local_control.json"
        bad_state.parent.mkdir(parents=True, exist_ok=True)
        bad_state.write_text('{"token": "' + self.server.token + '", broken', encoding="utf-8")
        code, out, err = self._run(["--runtime", str(bad_runtime), "status"])
        self.assertEqual(code, 1)
        self.assertNotIn(self.server.token, out + err)
        self.assertIn("JSON", err)

    def test_401_unauthorized_error_without_token_leak(self) -> None:
        wrong_token = "ff" * 32
        _write_state(self.runtime_dir, pid=os.getpid(), port=self.server.port, token=wrong_token)
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "status"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("401", err)
        self.assertIn("鉴权失败", err)
        self.assertNotIn(wrong_token, err)
        self.assertNotIn(self.server.token, err)

    def test_stale_dead_pid_state_file_rejected_before_http(self) -> None:
        # 真实启动并等待退出的子进程 PID，确保在 Windows kernel32 检测下确实为已退出状态
        dead_proc = subprocess.Popen(
            [sys.executable, "-c", "pass"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        dead_proc.wait(timeout=10)
        dead_pid = dead_proc.pid
        self.assertFalse(cli.is_pid_alive(dead_pid))
        self.assertTrue(cli.is_pid_alive(os.getpid()))

        _write_state(self.runtime_dir, pid=dead_pid, port=self.server.port, token=self.server.token)
        before_count = len(self.server.requests)
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "status"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("陈旧", err)
        self.assertIn(str(dead_pid), err)
        self.assertNotIn(self.server.token, err)
        # 死 PID 状态文件必须在发 HTTP 请求前就被拦截
        self.assertEqual(len(self.server.requests), before_count)

    def test_loopback_only_and_proxy_bypass(self) -> None:
        for bad_host in ("0.0.0.0", "192.168.1.10", "example.com", "localhost", "::1", "127.0.0.2"):
            with self.assertRaises(cli.InvalidStateError):
                cli.ensure_loopback_host(bad_host)

        # 状态文件被篡改写入非环回 host 必须拒绝
        tampered_rt = self.tmp_root / "tampered-rt"
        _write_state(tampered_rt, pid=os.getpid(), port=self.server.port, extra={"host": "192.168.1.25"})
        code, out, err = self._run(["--runtime", str(tampered_rt), "status"])
        self.assertEqual(code, 1)
        self.assertIn("127.0.0.1", err)
        self.assertNotIn(self.server.token, err)

        # 即使环境配置了失效的 HTTP_PROXY / HTTPS_PROXY，环回直连仍正常工作且不走代理
        with patch.dict(os.environ, {"HTTP_PROXY": "http://192.0.2.1:9", "HTTPS_PROXY": "http://192.0.2.1:9"}):
            code, out, err = self._run(["--runtime", str(self.runtime_dir), "status"])
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["ok"])

    def test_runtime_dir_resolution_priority(self) -> None:
        repo_sim = self.tmp_root / "MaaGakumasu"
        repo_sim.mkdir()
        explicit_rt = self.tmp_root / "explicit-rt"
        env_rt = self.tmp_root / "env-rt"

        self.assertEqual(
            cli.resolve_runtime_dir(str(explicit_rt), cwd=repo_sim, repo_root=repo_sim, env={"HIF_RUNTIME_DIR": str(env_rt)}),
            explicit_rt.resolve(),
        )
        self.assertEqual(
            cli.resolve_runtime_dir(None, cwd=repo_sim, repo_root=repo_sim, env={"HIF_RUNTIME_DIR": str(env_rt)}),
            env_rt.resolve(),
        )
        # 未传 --runtime 与环境变量时，在 repo_sim 目录自动探测同级 ../MaaGakumasu-HIF
        self.assertEqual(
            cli.resolve_runtime_dir(None, cwd=repo_sim, repo_root=repo_sim, env={}),
            self.runtime_dir.resolve(),
        )
        # 若当前目录自身含 .local_control.json，优先选当前目录
        self.assertEqual(
            cli.resolve_runtime_dir(None, cwd=self.runtime_dir, repo_root=repo_sim, env={}),
            self.runtime_dir.resolve(),
        )

    def test_launch_detached_polls_until_ready_without_token_leak(self) -> None:
        launch_rt = self.tmp_root / "launch-rt"
        launch_rt.mkdir()
        fake_exe = launch_rt / "MaaGakumasu.exe"
        fake_exe.write_bytes(b"MZ")
        # 预先写入一个陈旧死 PID 文件，验证 launch 会忽略它并等待新状态文件
        _write_state(launch_rt, pid=999999, port=1, token="dead" * 16)

        captured: dict = {}

        class FakeProc:
            pid = os.getpid()

            def poll(self):
                return None

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs

            def _delayed_ready():
                time.sleep(0.15)
                _write_state(launch_rt, pid=os.getpid(), port=self.server.port, token=self.server.token)

            threading.Thread(target=_delayed_ready, daemon=True).start()
            return FakeProc()

        code, out, err = self._run(
            ["--runtime", str(launch_rt), "launch", "--port", "0", "--wait-timeout", "5"],
            pid_checker=lambda pid: pid == os.getpid(),
            popen_factory=fake_popen,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertNotIn(self.server.token, out)
        self.assertEqual(captured["cmd"], [str(fake_exe.resolve()), "--local-control"])
        self.assertEqual(captured["kwargs"]["cwd"], str(launch_rt.resolve()))
        self.assertEqual(captured["kwargs"]["stdin"], subprocess.DEVNULL)
        self.assertEqual(captured["kwargs"]["stdout"], subprocess.DEVNULL)
        self.assertEqual(captured["kwargs"]["stderr"], subprocess.DEVNULL)
        if sys.platform == "win32":
            flags = captured["kwargs"]["creationflags"]
            self.assertTrue(flags & subprocess.DETACHED_PROCESS)
            self.assertTrue(flags & subprocess.CREATE_NEW_PROCESS_GROUP)
        status_data = json.loads(out)
        self.assertTrue(status_data["ok"])
        self.assertEqual(status_data["instance_id"], "default")

        # 显式端口透传 --local-control-port=<port>，且非法端口被拒绝
        port_rt = self.tmp_root / "launch-port-rt"
        port_rt.mkdir()
        (port_rt / "MaaGakumasu.exe").write_bytes(b"MZ")
        port_captured: dict = {}

        def fake_popen_port(cmd, **kwargs):
            port_captured["cmd"] = cmd
            _write_state(port_rt, pid=os.getpid(), port=self.server.port, token=self.server.token)
            return FakeProc()

        code, out, err = self._run(
            ["--runtime", str(port_rt), "launch", "--port", str(self.server.port), "--wait-timeout", "5"],
            pid_checker=lambda pid: pid == os.getpid(),
            popen_factory=fake_popen_port,
        )
        self.assertEqual(code, 0, err)
        self.assertIn(f"--local-control-port={self.server.port}", port_captured["cmd"])
        self.assertNotIn(self.server.token, out + err)

        code, out, err = self._run(["--runtime", str(port_rt), "launch", "--port", "80"])
        self.assertEqual(code, 1)
        self.assertIn("端口", err)

    def test_launch_early_exit_and_idempotent_reuse(self) -> None:
        # 1. 已活跃运行时 launch 直接复用返回 status，不重复拉起进程
        spawned = False

        def fail_if_called(*_a, **_kw):
            nonlocal spawned
            spawned = True
            raise AssertionError("should not spawn duplicate instance")

        code, out, err = self._run(
            ["--runtime", str(self.runtime_dir), "launch", "--port", "0"],
            popen_factory=fail_if_called,
        )
        self.assertEqual(code, 0, err)
        self.assertFalse(spawned)
        self.assertTrue(json.loads(out)["ok"])
        self.assertNotIn(self.server.token, out)

        # 2. 进程提前退出时立即报清晰中文错误
        crash_rt = self.tmp_root / "crash-rt"
        crash_rt.mkdir()
        (crash_rt / "MaaGakumasu.exe").write_bytes(b"MZ")

        class CrashedProc:
            pid = 424242

            def poll(self):
                return 17

        code, out, err = self._run(
            ["--runtime", str(crash_rt), "launch", "--wait-timeout", "5"],
            popen_factory=lambda *_a, **_kw: CrashedProc(),
        )
        self.assertEqual(code, 1)
        self.assertIn("提前退出", err)
        self.assertIn("17", err)

    def test_mcp_stdio_full_lifecycle_and_all_five_tools(self) -> None:
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "unit-test", "version": "0.1"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 0, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "hif_status", "arguments": {}}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "hif_start_task", "arguments": {"resume": True, "instance_id": "mcp-inst"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "hif_stop_task", "arguments": {"instance_id": "mcp-inst"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "hif_reload_strategy", "arguments": {}},
            },
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "hif_recent_logs", "arguments": {"limit": 2}},
            },
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "unknown_tool", "arguments": {}},
            },
            {"jsonrpc": "2.0", "id": 9, "method": "no/such/method"},
        ]
        stdin_payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in requests) + "\n{bad json\n"

        code, out, err = self._run(["--runtime", str(self.runtime_dir), "mcp-stdio"], stdin_text=stdin_payload)
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertNotIn(self.server.token, out)

        lines = [json.loads(line) for line in out.strip().splitlines()]
        # notifications/initialized 不返回响应，其余 10 个请求 + 1 个坏 JSON = 11 条响应
        self.assertEqual(len(lines), 11)

        # initialize
        init_resp = lines[0]
        self.assertEqual(init_resp["id"], 1)
        self.assertEqual(init_resp["result"]["protocolVersion"], "2024-11-05")
        self.assertIn("tools", init_resp["result"]["capabilities"])
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "hif-local-control")

        # ping with falsy id=0
        self.assertEqual(lines[1], {"jsonrpc": "2.0", "id": 0, "result": {}})

        # tools/list
        tools = lines[2]["result"]["tools"]
        tool_names = [tool["name"] for tool in tools]
        self.assertEqual(
            tool_names,
            ["hif_status", "hif_start_task", "hif_stop_task", "hif_reload_strategy", "hif_recent_logs"],
        )

        # 5 个工具调用结果核对
        status_payload = json.loads(lines[3]["result"]["content"][0]["text"])
        self.assertFalse(lines[3]["result"]["isError"])
        self.assertTrue(status_payload["ok"])

        start_payload = json.loads(lines[4]["result"]["content"][0]["text"])
        self.assertFalse(lines[4]["result"]["isError"])
        self.assertEqual(start_payload["action"], "start")
        self.assertEqual(start_payload["instance_id"], "mcp-inst")

        stop_payload = json.loads(lines[5]["result"]["content"][0]["text"])
        self.assertFalse(lines[5]["result"]["isError"])
        self.assertEqual(stop_payload["action"], "stop")
        self.assertTrue(stop_payload["was_running"])

        reload_payload = json.loads(lines[6]["result"]["content"][0]["text"])
        self.assertFalse(lines[6]["result"]["isError"])
        self.assertTrue(reload_payload["reloaded"])

        logs_payload = json.loads(lines[7]["result"]["content"][0]["text"])
        self.assertFalse(lines[7]["result"]["isError"])
        self.assertEqual(logs_payload["count"], 2)

        # 错误码校验：未知工具 -32602、未知方法 -32601、非法 JSON -32700
        self.assertEqual(lines[8]["error"]["code"], -32602)
        self.assertEqual(lines[9]["error"]["code"], -32601)
        self.assertEqual(lines[10]["error"]["code"], -32700)

    def test_mcp_stdio_tool_error_redacts_token_and_subprocess_e2e(self) -> None:
        # 401 时 MCP 工具返回 isError=True 且绝不泄漏 token
        bad_token = "AA" * 32
        _write_state(self.runtime_dir, pid=os.getpid(), port=self.server.port, token=bad_token)
        req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hif_status"}}) + "\n"
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "mcp-stdio"], stdin_text=req)
        self.assertEqual(code, 0, err)
        resp = json.loads(out.strip())
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("401", resp["result"]["content"][0]["text"])
        self.assertNotIn(bad_token, out + err)

        # 参数类型错误（bool 充当 int、未知多余参数）返回 -32602
        bad_args_lines = "\n".join(
            json.dumps(msg, ensure_ascii=False)
            for msg in (
                {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "hif_recent_logs", "arguments": {"limit": True}}},
                {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "hif_status", "arguments": {"unexpected": 1}}},
            )
        ) + "\n"
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "mcp-stdio"], stdin_text=bad_args_lines)
        self.assertEqual(code, 0, err)
        arg_resps = [json.loads(line) for line in out.strip().splitlines()]
        self.assertEqual([r["error"]["code"] for r in arg_resps], [-32602, -32602])

        # 恢复正确令牌后，以真实子进程方式验证 CLI status 与 mcp-stdio 端到端链路
        _write_state(self.runtime_dir, pid=os.getpid(), port=self.server.port, token=self.server.token)
        cli_proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "hif_local_control.py"), "--runtime", str(self.runtime_dir), "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(cli_proc.returncode, 0, cli_proc.stderr)
        self.assertEqual(cli_proc.stderr, "")
        self.assertNotIn(self.server.token, cli_proc.stdout + cli_proc.stderr)
        self.assertTrue(json.loads(cli_proc.stdout)["ok"])

        mcp_lines = "\n".join(
            json.dumps(msg, ensure_ascii=False)
            for msg in (
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "hif_status"}},
            )
        ) + "\n"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "hif_local_control.py"), "--runtime", str(self.runtime_dir), "mcp-stdio"],
            input=mcp_lines,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertNotIn(self.server.token, proc.stdout + proc.stderr)
        resps = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        self.assertEqual(len(resps), 2)
        self.assertEqual(resps[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertTrue(json.loads(resps[1]["result"]["content"][0]["text"])["ok"])

    def test_uppercase_hex_token_utf8_bom_and_missing_state_file(self) -> None:
        # 兼容 .NET RandomNumberGenerator.GetHexString(64) 大写十六进制令牌与 UTF-8 BOM
        upper_token = "0123456789ABCDEF" * 4
        upper_server = _MockLocalControlServer(token=upper_token)
        upper_server.start()
        try:
            bom_rt = self.tmp_root / "bom-rt"
            state_path = bom_rt / "config" / "hif" / ".local_control.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "pid": os.getpid(),
                "port": upper_server.port,
                "token": upper_token,
                "started_at": "2026-12-30T11:00:00Z",
            }
            state_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8-sig")

            code, out, err = self._run(["--runtime", str(bom_rt), "status"])
            self.assertEqual(code, 0, err)
            self.assertTrue(json.loads(out)["ok"])
            self.assertNotIn(upper_token, out + err)
            self.assertNotIn(upper_token.lower(), out + err)
        finally:
            upper_server.close()

        # 缺失状态文件给出清晰中文报错
        empty_rt = self.tmp_root / "empty-rt"
        empty_rt.mkdir()
        code, out, err = self._run(["--runtime", str(empty_rt), "status"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("未找到本地控制状态文件", err)
        self.assertIn("--local-control", err)

    def test_launch_waits_for_non_empty_instance_id_fresh_and_existing(self) -> None:
        # 1. 新拉起场景：前 2 次 /v1/status 返空 instance_id（UI 尚未加载实例），第 3 次返 "default"
        launch_rt = self.tmp_root / "launch-warmup-rt"
        launch_rt.mkdir()
        (launch_rt / "MaaGakumasu.exe").write_bytes(b"MZ")

        class FakeProc:
            pid = os.getpid()

            def poll(self):
                return None

        def fake_popen(_cmd, **_kwargs):
            _write_state(launch_rt, pid=os.getpid(), port=self.server.port, token=self.server.token)
            return FakeProc()

        self.server.empty_instance_id_remaining = 2
        before_status_calls = sum(1 for r in self.server.requests if r["path"] == "/v1/status")
        result = cli.launch_runtime(
            launch_rt,
            port=0,
            wait_timeout=5.0,
            poll_interval=0.05,
            pid_checker=lambda pid: pid == os.getpid(),
            popen_factory=fake_popen,
        )
        after_status_calls = sum(1 for r in self.server.requests if r["path"] == "/v1/status")
        self.assertTrue(result["ok"])
        self.assertEqual(result["instance_id"], "default")
        self.assertEqual(after_status_calls - before_status_calls, 3)

        # 2. 已有存活监听实例但尚在初始化（instance_id 为空）：不重复拉起进程，直接轮询等就绪
        spawned = False

        def fail_if_spawned(*_a, **_kw):
            nonlocal spawned
            spawned = True
            raise AssertionError("existing listening instance must not be spawned again")

        self.server.empty_instance_id_remaining = 2
        before_existing = sum(1 for r in self.server.requests if r["path"] == "/v1/status")
        result_existing = cli.launch_runtime(
            self.runtime_dir,
            port=0,
            wait_timeout=5.0,
            poll_interval=0.05,
            popen_factory=fail_if_spawned,
        )
        after_existing = sum(1 for r in self.server.requests if r["path"] == "/v1/status")
        self.assertFalse(spawned)
        self.assertTrue(result_existing["ok"])
        self.assertEqual(result_existing["instance_id"], "default")
        self.assertEqual(after_existing - before_existing, 3)

        # 3. 持续空 instance_id 超时时给出明确中文原因
        self.server.empty_instance_id_remaining = 100
        with self.assertRaises(cli.LocalControlError) as ctx:
            cli.launch_runtime(
                self.runtime_dir,
                port=0,
                wait_timeout=0.15,
                poll_interval=0.04,
                popen_factory=fail_if_spawned,
            )
        self.assertIn("instance_id 为空", str(ctx.exception))
        self.assertNotIn(self.server.token, str(ctx.exception))

    def test_extract_server_error_merges_error_and_message_with_redaction(self) -> None:
        # 端到端 503 ui_not_ready：同时保留英文错误码与中文 message
        self.server.ui_not_ready_503 = True
        code, out, err = self._run(["--runtime", str(self.runtime_dir), "start"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("503", err)
        self.assertIn("ui_not_ready：主界面或实例列表尚未就绪，请稍后重试。", err)
        self.assertNotIn(self.server.token, err)

        # 边界：error 与 message 相同不重复拼接，且含 token 明文时彻底脱敏
        same_body = json.dumps({"ok": False, "error": "bad_req", "message": "bad_req"}).encode("utf-8")
        self.assertEqual(cli._extract_server_error(same_body, self.server.token), "bad_req")

        leak_body = json.dumps(
            {"ok": False, "error": "ui_not_ready", "message": f"泄露测试 {self.server.token}"},
            ensure_ascii=False,
        ).encode("utf-8")
        merged = cli._extract_server_error(leak_body, self.server.token)
        self.assertIn("ui_not_ready：泄露测试 <redacted>", merged)
        self.assertNotIn(self.server.token, merged)


if __name__ == "__main__":
    unittest.main()
