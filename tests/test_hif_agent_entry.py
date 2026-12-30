import sys
import types
import pathlib
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import agent_entry  # noqa: E402


class AgentEntryNativeLogTest(unittest.TestCase):
    def test_disable_agent_native_log_passes_empty_log_dir(self):
        calls = []
        fake_tasker = types.SimpleNamespace(set_log_dir=lambda p: calls.append(p) or True)
        agent_entry.disable_agent_native_log(tasker=fake_tasker)
        self.assertEqual(calls, [""])

    def test_disable_agent_native_log_raises_on_failure(self):
        fake_tasker = types.SimpleNamespace(set_log_dir=lambda _p: False)
        with self.assertRaisesRegex(RuntimeError, "Failed to disable AgentServer native log dir"):
            agent_entry.disable_agent_native_log(tasker=fake_tasker)

    def test_disable_agent_native_log_uses_tasker_after_agent_server_import(self):
        events = []

        class _FakeTasker:
            @staticmethod
            def set_log_dir(path: str) -> bool:
                events.append(("set_log_dir", path))
                return True

        maa_pkg = types.ModuleType("maa")
        maa_agent_pkg = types.ModuleType("maa.agent")
        maa_agent_server = types.ModuleType("maa.agent.agent_server")
        maa_tasker = types.ModuleType("maa.tasker")
        maa_tasker.Tasker = _FakeTasker

        with patch.dict(
            sys.modules,
            {
                "maa": maa_pkg,
                "maa.agent": maa_agent_pkg,
                "maa.agent.agent_server": maa_agent_server,
                "maa.tasker": maa_tasker,
            },
        ):
            agent_entry.disable_agent_native_log()

        self.assertEqual(events, [("set_log_dir", "")])

    def test_main_disables_native_log_before_start_up_without_deprecated_toolkit(self):
        source = (ROOT / "tools" / "agent_entry.py").read_text(encoding="utf-8")
        self.assertNotIn("Toolkit.init_option", source)
        self.assertNotIn("from maa.toolkit import Toolkit", source)
        self.assertIn("disable_agent_native_log", source)

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            events = []

            class _FakeAgentServer:
                @staticmethod
                def start_up(identifier: str) -> bool:
                    events.append(("start_up", identifier))
                    return True

                @staticmethod
                def join() -> None:
                    events.append(("join", None))

                @staticmethod
                def shut_down() -> None:
                    events.append(("shut_down", None))

            class _FakeTasker:
                @staticmethod
                def set_log_dir(path: str) -> bool:
                    events.append(("set_log_dir", path))
                    return True

            fake_hif_app = types.ModuleType("hif_app")
            fake_hif_app.initialize_defaults = lambda r: events.append(("init_defaults", pathlib.Path(r)))
            fake_custom = types.ModuleType("custom")
            fake_hif = types.ModuleType("hif")
            fake_utils = types.ModuleType("utils")
            fake_utils.logger = types.SimpleNamespace(info=lambda msg: events.append(("log", msg)))
            maa_pkg = types.ModuleType("maa")
            maa_agent_pkg = types.ModuleType("maa.agent")
            maa_agent_server = types.ModuleType("maa.agent.agent_server")
            maa_agent_server.AgentServer = _FakeAgentServer
            maa_tasker = types.ModuleType("maa.tasker")
            maa_tasker.Tasker = _FakeTasker

            with patch.object(agent_entry, "ROOT", root), \
                    patch.object(agent_entry.os, "chdir", side_effect=lambda p: events.append(("chdir", pathlib.Path(p)))), \
                    patch.object(sys, "path", list(sys.path)), \
                    patch.dict(
                        sys.modules,
                        {
                            "hif_app": fake_hif_app,
                            "custom": fake_custom,
                            "hif": fake_hif,
                            "utils": fake_utils,
                            "maa": maa_pkg,
                            "maa.agent": maa_agent_pkg,
                            "maa.agent.agent_server": maa_agent_server,
                            "maa.tasker": maa_tasker,
                        },
                    ):
                agent_entry.main(["agent_entry.py", "sock-id-42"])

            self.assertFalse((root / "debug").exists())
            self.assertEqual(
                events,
                [
                    ("chdir", root),
                    ("init_defaults", root),
                    ("set_log_dir", ""),
                    ("start_up", "sock-id-42"),
                    ("log", "HIF 统一 Agent 已启动"),
                    ("join", None),
                    ("shut_down", None),
                ],
            )

    def test_main_raises_when_agent_server_start_up_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            events = []

            class _FailingAgentServer:
                @staticmethod
                def start_up(identifier: str) -> bool:
                    events.append(("start_up", identifier))
                    return False

                @staticmethod
                def join() -> None:
                    events.append(("join", None))

                @staticmethod
                def shut_down() -> None:
                    events.append(("shut_down", None))

            class _FakeTasker:
                @staticmethod
                def set_log_dir(path: str) -> bool:
                    events.append(("set_log_dir", path))
                    return True

            fake_hif_app = types.ModuleType("hif_app")
            fake_hif_app.initialize_defaults = lambda r: events.append(("init_defaults", pathlib.Path(r)))
            fake_custom = types.ModuleType("custom")
            fake_hif = types.ModuleType("hif")
            fake_utils = types.ModuleType("utils")
            fake_utils.logger = types.SimpleNamespace(info=lambda msg: events.append(("log", msg)))
            maa_pkg = types.ModuleType("maa")
            maa_agent_pkg = types.ModuleType("maa.agent")
            maa_agent_server = types.ModuleType("maa.agent.agent_server")
            maa_agent_server.AgentServer = _FailingAgentServer
            maa_tasker = types.ModuleType("maa.tasker")
            maa_tasker.Tasker = _FakeTasker

            with patch.object(agent_entry, "ROOT", root), \
                    patch.object(agent_entry.os, "chdir", side_effect=lambda p: events.append(("chdir", pathlib.Path(p)))), \
                    patch.object(sys, "path", list(sys.path)), \
                    patch.dict(
                        sys.modules,
                        {
                            "hif_app": fake_hif_app,
                            "custom": fake_custom,
                            "hif": fake_hif,
                            "utils": fake_utils,
                            "maa": maa_pkg,
                            "maa.agent": maa_agent_pkg,
                            "maa.agent.agent_server": maa_agent_server,
                            "maa.tasker": maa_tasker,
                        },
                    ):
                with self.assertRaisesRegex(RuntimeError, "AgentServer 启动失败"):
                    agent_entry.main(["agent_entry.py", "sock-id-fail"])

            self.assertEqual(
                events,
                [
                    ("chdir", root),
                    ("init_defaults", root),
                    ("set_log_dir", ""),
                    ("start_up", "sock-id-fail"),
                ],
            )


if __name__ == "__main__":
    unittest.main()
