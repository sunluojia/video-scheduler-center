"""后台预热：按中枢下发的目标数补足可用身份，并在会话过期前刷新。

每次预热借一条采集线路、开一次 Chrome 打开首页，拿到 tt_chain_token 才算成。一个可用身份都没有时
按“预热兜底”借线路：线路都在冷却时中枢也放一条最早到期的出来试，免得没身份就没法采集、
不采集线路就没机会恢复。借不到线路就按中枢说的时间歇一会儿；上次预热失败的线路下次避开。
"""

import asyncio
import time
from contextlib import suppress

import httpx
import structlog
from patchright.async_api import Error as BrowserError

from vp_contract import LineUse, Outcome
from vp_worker.client import StaleAttempt
from vp_worker.crawl.browsers.chromium import Browsers
from vp_worker.crawl.failures import line_failure
from vp_worker.crawl.identity.pool import IdentityPool
from vp_worker.crawl.identity.store import Identity
from vp_worker.crawl.tiktok.errors import SiteError
from vp_worker.job import TaskWait
from vp_worker.lines import Line, Lines

log = structlog.stdlib.get_logger(__name__)

CHECK_EVERY = 12
"""没有变化时也每隔这么久看一眼（会话到点要刷新）。"""


class Warmer:
    def __init__(self, pool: IdentityPool, browsers: Browsers) -> None:
        self._pool, self._browsers = pool, browsers
        self._avoid: list[str] = []
        self._paused_until = 0.0

    async def run(self, lines: Lines) -> None:
        async with asyncio.TaskGroup() as group:
            while True:
                changed = self._pool.watch()
                pause = self._paused_until - time.monotonic()
                if pause <= 0:
                    self._start(group, lines)
                with suppress(TimeoutError):
                    await asyncio.wait_for(changed.wait(), pause if pause > 0 else CHECK_EVERY)

    def _start(self, group: asyncio.TaskGroup, lines: Lines) -> None:
        """按空着的预热名额开始预热。"""
        warming = sum(identity.warming for identity in self._pool.active())
        for _ in range(self._pool.warm_slots - warming):
            identity = self._pool.next_to_warm()
            if identity is None:
                return
            identity.browser_busy = identity.warming = True
            group.create_task(self._warm(identity, lines))

    async def _warm(self, identity: Identity, lines: Lines) -> None:
        try:
            bootstrap = not self._pool.has_ready()
            async with lines.lease(
                LineUse.CRAWL, avoid=self._avoid, warm_bootstrap=bootstrap, timed=False
            ) as line:
                await self._visit(identity, line)
        except TaskWait as wait:
            self._pause(wait.request.retry_after or CHECK_EVERY, wait.request.reason)
        except (httpx.HTTPError, StaleAttempt) as error:
            self._pause(CHECK_EVERY, f"连不上中枢：{error}")
        except Exception:
            log.exception("预热出错", identity_id=identity.id)
            self._pool.warm_failed(identity)
        finally:
            identity.browser_busy = identity.warming = False
            self._pool.touch(save=False)

    async def _visit(self, identity: Identity, line: Line) -> None:
        """在借来的线路上打开首页读会话，把线路表现记到租约上。"""
        try:
            session = await self._browsers.warm(self._pool.profile(identity), line.grant.route)
        except (SiteError, BrowserError) as error:
            failure = await line_failure(line, error)
            self._failed(identity, line, failure.request.reason)
            return
        if not self._pool.renew(identity, session, line.grant.line):
            line.report(Outcome.SUSPECT, "预热没拿到 tt_chain_token")
            self._failed(identity, line, "没拿到 tt_chain_token")
            return
        line.report(Outcome.NORMAL)
        self._avoid = []
        log.info("身份预热好了", identity_id=identity.id, line=line.grant.line)

    def _pause(self, seconds: float, reason: str) -> None:
        """借不到线路或连不上中枢：先不预热，过一会儿再来；这不怪身份。"""
        self._paused_until = time.monotonic() + seconds
        log.info("预热先歇一会儿", reason=reason, seconds=seconds)

    def _failed(self, identity: Identity, line: Line, reason: str) -> None:
        self._avoid = [line.grant.line]
        self._pool.warm_failed(identity)
        log.info("身份预热没成", identity_id=identity.id, line=line.grant.line, reason=reason)
