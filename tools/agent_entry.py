"""Register daily, IdolRoad, and HIF callbacks in a single Agent process."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT))
from hif_app import initialize_defaults  # noqa: E402

initialize_defaults(ROOT)
sys.path.insert(0, str(ROOT / 'agent'))
sys.path.insert(0, str(ROOT / 'extensions/hif/agent'))
import custom  # noqa: E402, F401
import hif  # noqa: E402, F401
from maa.toolkit import Toolkit  # noqa: E402
from maa.agent.agent_server import AgentServer  # noqa: E402
from utils import logger  # noqa: E402

if __name__ == '__main__':
    Toolkit.init_option(str(ROOT))
    AgentServer.start_up(sys.argv[-1])
    logger.info('HIF 统一 Agent 已启动')
    try:
        AgentServer.join()
    finally:
        AgentServer.shut_down()
