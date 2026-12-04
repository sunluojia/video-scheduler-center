"""中枢入口：一个进程跑接口（REST 和实时更新）和后台循环（回收到期尝试和线路租约、
清理对象存储和线路记录、发送批次回调、实时通知监听）。页面单独部署，中枢不托管。

vp-center migrate   升级数据库结构
vp-center serve     启动服务
"""

import argparse
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta

import structlog
import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from vp_center.app import logs
from vp_center.app.auth import BearerAuth, shared_token
from vp_center.app.errors import ApiError
from vp_center.app.settings import CenterSettings
from vp_center.cluster.router import nodes_router
from vp_center.cluster.router import router as cluster_router
from vp_center.cluster.service import Cluster
from vp_center.db.base import Database, migrate
from vp_center.domain.batches import Batches
from vp_center.domain.pipeline import CrawlBacklog, Pipeline
from vp_center.domain.router import router as domain_router
from vp_center.domain.webhooks import Webhooks
from vp_center.live.hub import LiveHub
from vp_center.live.router import router as live_router
from vp_center.proxies.dispatch import Lines
from vp_center.proxies.pool import Pool
from vp_center.proxies.probes import Probes
from vp_center.proxies.router import lines_router
from vp_center.proxies.router import router as proxies_router
from vp_center.storage.registry import ObjectRegistry
from vp_center.storage.sigv4 import S3Client
from vp_center.tasks.ledger import TaskLedger
from vp_center.tasks.router import router as tasks_router
from vp_contract import LineUse

log = structlog.stdlib.get_logger(__name__)

REAP_SECONDS = 5
WEBHOOK_SECONDS = 5
SWEEP_SECONDS = 3600

API_DESCRIPTION = """`/api` 下是公开接口，页面和脚本都用它；`/v1` 下是节点协议，只给 vp-worker 用。

除健康检查外都要令牌：请求头带 `Authorization: Bearer <VP_CENTER_TOKEN>`，
在这里试用时点 Authorize 填入令牌即可。"""

API_TAGS = [
    {"name": "业务", "description": "批次、达人、作品：导入名单、看进度和结果、导出。"},
    {"name": "集群", "description": "节点、身份池和全站的待处理事项。"},
    {"name": "代理", "description": "代理池、文件夹、路由规则和线路健康。"},
    {"name": "实时", "description": "数据变了就推送话题（SSE），页面收到后自己重新读取。"},
    {"name": "系统", "description": "健康检查，不要令牌。"},
    {"name": "节点协议：接入", "description": "只给 vp-worker 用：心跳兼注册、正常退出。"},
    {"name": "节点协议：任务", "description": "只给 vp-worker 用：认领任务，汇报进展和结果。"},
    {"name": "节点协议：线路", "description": "只给 vp-worker 用：借还线路（直连或代理出口）。"},
]


def create_app(settings: CenterSettings) -> FastAPI:
    database = Database(settings.database_url)
    s3 = S3Client(
        settings.s3_endpoints,
        bucket=settings.s3_bucket,
        access_key=settings.s3_access_key,
        secret_key=settings.s3_secret_key.get_secret_value(),
        internal=settings.s3_internal_endpoint,
    )
    objects = ObjectRegistry(database, s3, timedelta(hours=settings.raw_retention_hours))
    ledger = TaskLedger(
        database,
        objects,
        lease=timedelta(seconds=settings.lease_seconds),
        grace=timedelta(seconds=settings.restart_grace_seconds),
    )
    pipeline = Pipeline(
        ledger,
        CrawlBacklog(
            floor=settings.crawl_backlog_min,
            ceiling=settings.crawl_backlog_max,
            safe_minutes=settings.ticket_safe_minutes,
        ),
    )
    lines = Lines(
        database,
        line_limits={
            LineUse.CRAWL: settings.line_limit,
            LineUse.DOWNLOAD: settings.download_line_limit,
        },
        lease=timedelta(seconds=settings.line_lease_seconds),
        history=timedelta(days=settings.line_history_days),
    )
    probes = Probes(
        ledger,
        echo_url=settings.proxy_echo_url,
        speed_url=settings.proxy_speed_url,
        speed_size=settings.proxy_speed_size,
        speed_streams=settings.proxy_speed_streams,
    )
    webhooks = Webhooks(
        database,
        secret=settings.webhook_secret.get_secret_value(),
        allow_private=settings.webhook_allow_private,
        timeout=settings.webhook_timeout_seconds,
    )
    hub = LiveHub(settings.database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        loops = [
            asyncio.create_task(_every(REAP_SECONDS, ledger.reap_expired)),
            asyncio.create_task(_every(REAP_SECONDS, lines.reap)),
            asyncio.create_task(_every(SWEEP_SECONDS, objects.sweep)),
            asyncio.create_task(_every(SWEEP_SECONDS, lines.sweep)),
            asyncio.create_task(_every(WEBHOOK_SECONDS, webhooks.deliver_due)),
            asyncio.create_task(hub.run()),
        ]
        try:
            yield
        finally:
            for loop in loops:
                loop.cancel()
            await asyncio.gather(*loops, return_exceptions=True)
            await webhooks.aclose()
            await s3.aclose()
            await database.dispose()

    app = FastAPI(
        title="视频平台中枢",
        description=API_DESCRIPTION,
        openapi_tags=API_TAGS,
        lifespan=lifespan,
    )
    if origins := settings.cors_origin_list:
        # 页面和接口不在同一个站点时放行跨域。令牌走 Authorization 头、不用 Cookie，所以不带凭据，
        # 填 * 也安全；导出文件的文件名在 Content-Disposition 里，要放给页面读。
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Range"],
            expose_headers=["Content-Disposition", "Accept-Ranges", "Content-Range"],
        )
    app.state.database, app.state.objects, app.state.hub = database, objects, hub
    app.state.ledger = ledger
    app.state.lines, app.state.pool = lines, Pool(probes)
    app.state.cluster = Cluster(
        database,
        ledger,
        lines,
        settings.s3_endpoints,
        heartbeat_timeout=timedelta(seconds=settings.heartbeat_timeout_seconds),
    )
    app.state.batches = Batches(database, ledger, pipeline, webhooks)

    auth = [Depends(BearerAuth(shared_token(settings.token)))]
    for router in (
        nodes_router,
        tasks_router,
        lines_router,
        domain_router,
        proxies_router,
        cluster_router,
        live_router,
    ):
        app.include_router(router, dependencies=auth)

    @app.exception_handler(ApiError)
    async def api_error(_request: Request, error: ApiError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=error.status_code)

    @app.get("/api/health", tags=["系统"])
    async def health() -> dict[str, str]:
        """容器健康检查：数据库连得上就算正常。"""
        async with database.transaction() as session:
            await session.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app


async def _every(seconds: float, job: Callable[[], Awaitable[object]]) -> None:
    """每隔一段时间做一件事（启动后先等一轮）；出错记日志，下一轮照常。"""
    while True:
        await asyncio.sleep(seconds)
        try:
            await job()
        except Exception:
            log.exception("后台任务出错", job=job.__qualname__)


def main() -> None:
    parser = argparse.ArgumentParser(prog="vp-center", description="视频平台中枢")
    parser.add_argument(
        "command", choices=["serve", "migrate"], help="serve 启动服务，migrate 升级数据库结构"
    )
    command = parser.parse_args().command
    settings = CenterSettings()  # pyright: ignore[reportCallIssue]  令牌等必填项来自环境变量
    logs.setup(json=settings.log_json)
    if command == "migrate":
        asyncio.run(migrate(settings.database_url))
        log.info("数据库结构已是最新")
    else:
        # 节点每秒都来认领，访问日志只会刷屏，出错照常记日志；uvicorn 沿用上面配好的日志格式。
        uvicorn.run(
            create_app(settings),
            host=settings.host,
            port=settings.port,
            access_log=False,
            log_config=None,
        )
