"""crawl 角色的组装：crawl、resolve 两类任务，代理测试和测速，三条身份指令，
以及身份池的常驻后台。
"""

import asyncio
from typing import Any

import structlog

from vp_contract import CommandType, NodeSettings, TaskKind
from vp_worker import lines as line_tasks
from vp_worker.aio import settle
from vp_worker.crawl.browsers.chromium import Browsers
from vp_worker.crawl.creators import CreatorCrawler
from vp_worker.crawl.identity.pool import IdentityPool
from vp_worker.crawl.identity.store import IdentityStore
from vp_worker.crawl.identity.warmer import Warmer
from vp_worker.crawl.tickets import Resolver
from vp_worker.crawl.tiktok.http import HttpSessionPool
from vp_worker.job import RoleHandlers
from vp_worker.lines import Lines
from vp_worker.settings import WorkerSettings

log = structlog.stdlib.get_logger(__name__)

FLUSH_SECONDS = 2
"""身份池的改动多久写一次盘。"""


def handlers(settings: WorkerSettings) -> RoleHandlers:
    root = settings.data_dir / "identities"
    pool = IdentityPool(
        IdentityStore(root / "pool.json"),
        root,
        http_concurrency=settings.identity_http_concurrency,
        min_interval=settings.identity_min_interval_ms / 1000,
    )
    browsers = Browsers(
        settings.chrome_channel, limit=settings.chrome_limit, warm_headless=settings.warm_headless
    )
    http = HttpSessionPool()
    options = {"node_id": settings.node_id, "max_video_height": settings.max_video_height}
    crawler = CreatorCrawler(
        pool, http, browsers, skip_empty_profile=settings.skip_empty_profile, **options
    )
    resolver = Resolver(pool, http, browsers, **options)
    roles = line_tasks.handlers(settings)
    roles.tasks |= {TaskKind.CRAWL: crawler.crawl, TaskKind.RESOLVE: resolver.resolve}
    roles.commands |= {
        CommandType.IDENTITY_FEEDBACK: pool.feedback,
        CommandType.IDENTITY_REFRESH: pool.refresh,
        CommandType.IDENTITY_RETIRE: pool.dismiss,
    }
    roles.services.append(IdentityService(pool, browsers, http))
    return roles


class IdentityService:
    """身份池的常驻后台：预热、补充和刷新身份，定期写盘，删掉退休身份的资料目录；
    随心跳收目标数和预热并发，报身份池的实时情况。节点停止时写完盘、关掉浏览器和连接。"""

    def __init__(self, pool: IdentityPool, browsers: Browsers, http: HttpSessionPool) -> None:
        self._pool, self._browsers, self._http = pool, browsers, http

    def configure(self, settings: NodeSettings) -> None:
        self._pool.configure(settings)

    def snapshot(self) -> dict[str, Any]:
        return {"identities": self._pool.status().model_dump(mode="json")}

    async def run(self, lines: Lines) -> None:
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(Warmer(self._pool, self._browsers).run(lines))
                while True:
                    await self._tidy()
                    await asyncio.sleep(FLUSH_SECONDS)
        finally:
            await settle(self._close())

    async def _tidy(self) -> None:
        try:
            for identity in self._pool.discarded():
                await self._browsers.remove_profile(self._pool.profile(identity))
            await self._pool.flush()
        except OSError:
            log.exception("身份池写盘或清理资料目录失败，稍后重试")

    async def _close(self) -> None:
        await self._pool.flush()
        await self._browsers.stop()
        await self._http.close()
