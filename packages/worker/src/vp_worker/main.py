"""节点入口：

    vp-worker --center http://center:8000 --token ... --roles crawl,download

参数都可以改用 VP_ 开头的环境变量（VP_CENTER_URL、VP_TOKEN、VP_ROLES……）。
"""

import argparse
import asyncio
import logging
import signal
import sys

from vp_worker import logs, registry
from vp_worker.client import CenterClient, ProtocolMismatch
from vp_worker.runner import WorkerApp
from vp_worker.settings import WorkerSettings


def main() -> None:
    parser = argparse.ArgumentParser(prog="vp-worker", description="视频平台节点：向中枢拉任务来做")
    parser.add_argument("--center", dest="center_url", help="中枢地址（VP_CENTER_URL）")
    parser.add_argument("--token", help="节点令牌（VP_TOKEN）")
    parser.add_argument("--node-id", help="节点名（VP_NODE_ID），默认主机名")
    parser.add_argument("--roles", help="逗号分隔的角色（VP_ROLES），例如 crawl,download")
    overrides = {key: value for key, value in vars(parser.parse_args()).items() if value}
    settings = WorkerSettings(**overrides)
    logs.setup(json=settings.log_json)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 每秒的认领请求不逐条记
    try:
        handlers = registry.load(settings.roles, settings)
    except registry.RoleUnavailable as error:
        sys.exit(str(error))
    app = WorkerApp(settings, CenterClient(settings), handlers)
    try:
        asyncio.run(_serve(app))
    except* ProtocolMismatch as group:  # 运行中途中枢升级时，错误会裹在任务组里
        sys.exit(str(group.exceptions[0]))
    except* KeyboardInterrupt:
        pass


async def _serve(app: WorkerApp) -> None:
    if sys.platform != "win32":  # 容器停止时发 SIGTERM：和 Ctrl+C 一样先撤下节点再退出
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, app.stop)
    await app.run()
