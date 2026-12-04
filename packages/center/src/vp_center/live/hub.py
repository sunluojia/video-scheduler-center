"""实时通知：数据变化时在同一事务里发 PostgreSQL 通知，提交后送到进程内的各个订阅者
（例如页面的 SSE 连接）。通知只说“哪类数据变了”，页面收到后自己重新读取。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
import structlog
from sqlalchemy import func, make_url, select
from sqlalchemy.ext.asyncio import AsyncSession

log = structlog.stdlib.get_logger(__name__)

CHANNEL = "vp_live"
EVERYTHING = "*"
"""可能漏掉了通知（例如监听刚重连），订阅者应整体刷新。"""


async def notify(session: AsyncSession, topic: str) -> None:
    """在当前事务里登记一条通知；事务提交后才会发出，回滚则不发。
    同一事务里同一话题只发一次（例如开始批次时成千上万次入队）。"""
    sent: set[str] = session.info.setdefault(CHANNEL, set())
    if topic not in sent:
        sent.add(topic)
        await session.execute(select(func.pg_notify(CHANNEL, topic)))


class Subscription:
    """一个订阅者：攒下变化的话题，取的时候合并成一次。"""

    def __init__(self) -> None:
        self._topics: set[str] = set()
        self._ready = asyncio.Event()

    def push(self, topic: str) -> None:
        self._topics.add(topic)
        self._ready.set()

    async def next(self) -> list[str]:
        await self._ready.wait()
        self._ready.clear()
        topics, self._topics = self._topics, set()
        return sorted(topics)


class LiveHub:
    def __init__(self, database_url: str) -> None:
        self._dsn = (
            make_url(database_url)
            .set(drivername="postgresql")
            .render_as_string(hide_password=False)
        )
        self._subscriptions: set[Subscription] = set()

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[Subscription]:
        subscription = Subscription()
        self._subscriptions.add(subscription)
        try:
            yield subscription
        finally:
            self._subscriptions.discard(subscription)

    def publish(self, topic: str) -> None:
        """直接通知本进程的订阅者，用于只在内存里的变化（例如节点进度）。"""
        for subscription in self._subscriptions:
            subscription.push(topic)

    async def run(self) -> None:
        """保持一个监听连接；断开后重连，并让订阅者整体刷新一次。"""
        while True:
            try:
                connection = await asyncpg.connect(self._dsn)
                try:
                    await connection.add_listener(CHANNEL, self._received)
                    self.publish(EVERYTHING)
                    while True:
                        await asyncio.sleep(30)
                        await connection.fetchval("SELECT 1")
                finally:
                    await connection.close(timeout=5)
            except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as error:
                log.warning("实时通知的数据库监听断开，稍后重连", error=error)
            await asyncio.sleep(5)

    def _received(self, _connection: object, _pid: int, _channel: str, payload: str) -> None:
        self.publish(payload)
