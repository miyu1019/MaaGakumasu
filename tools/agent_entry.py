"""Register daily, IdolRoad, and HIF callbacks in a single Agent process."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def disable_agent_native_log(*, tasker=None) -> None:
    if tasker is None:
        # Must import agent_server before Tasker so MaaGlobalSetOption targets MaaAgentServer.
        import maa.agent.agent_server  # noqa: F401
        from maa.tasker import Tasker

        tasker = Tasker
    if not tasker.set_log_dir(''):
        raise RuntimeError('Failed to disable AgentServer native log dir')


def main(argv=None) -> None:
    args = sys.argv if argv is None else list(argv)
    os.chdir(ROOT)
    for path in (str(ROOT / 'tools'), str(ROOT)):
        if path not in sys.path:
            sys.path.insert(0, path)
    from hif_app import initialize_defaults

    initialize_defaults(ROOT)
    for path in (str(ROOT / 'agent'), str(ROOT / 'extensions/hif/agent')):
        if path not in sys.path:
            sys.path.insert(0, path)
    from maa.agent.agent_server import AgentServer

    disable_agent_native_log()
    import custom  # noqa: F401
    import hif  # noqa: F401
    from utils import logger

    if not AgentServer.start_up(args[-1]):
        raise RuntimeError('AgentServer 启动失败，请检查 MaaFramework 版本和连接标识')
    logger.info('HIF 统一 Agent 已启动')
    try:
        AgentServer.join()
    finally:
        AgentServer.shut_down()


if __name__ == '__main__':
    main()
