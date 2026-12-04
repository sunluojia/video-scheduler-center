"""代理测试和测速：派给节点从它自己的网络做，结果写回代理。

测试经代理请求回显地址，得出通不通、协议和出口；测速完整下载一个测速文件，只记录速度，
不改代理状态（测速地址自己也可能拒绝请求）。重新测或改过配置时，之前没出结果的测试作废，
迟到的旧结果不算。加锁顺序和账本一致：先任务、后代理。
"""

from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from vp_center.db.base import utcnow
from vp_center.db.tables import Attempt, Task
from vp_center.proxies.dispatch import proxy_route
from vp_center.proxies.tables import Proxy, ProxyStatus
from vp_center.tasks.ledger import TaskLedger
from vp_contract import (
    AttemptStatus,
    ProxyProbe,
    ProxyProbeResult,
    SpeedProbe,
    SpeedProbeResult,
    TaskKind,
)


class Probes:
    def __init__(
        self,
        ledger: TaskLedger,
        *,
        echo_url: str,
        speed_url: str,
        speed_size: int,
        speed_streams: int,
    ) -> None:
        self._ledger = ledger
        self._echo_url = echo_url
        self._speed_url, self._speed_size, self._speed_streams = (
            speed_url,
            speed_size,
            speed_streams,
        )
        ledger.on_complete(TaskKind.PROXY_TEST, self._tested)
        ledger.on_fail(TaskKind.PROXY_TEST, self._test_failed)
        ledger.on_complete(TaskKind.PROXY_SPEED, self._measured)
        ledger.on_fail(TaskKind.PROXY_SPEED, self._speed_failed)

    async def test(
        self, session: AsyncSession, proxy_ids: Collection[UUID], node_id: str | None = None
    ) -> list[Proxy]:
        """派测试：绑定了节点的代理只从那台测，其余从指定的节点测，不指定时哪台先认领哪台测。"""
        proxies = await self._lock(session, proxy_ids, Proxy.test_task_id)
        for proxy in proxies:
            probe = ProxyProbe(
                route=proxy_route(proxy), echo_url=self._echo_url, refresh_url=proxy.refresh_url
            )
            proxy.test_task_id = await self._enqueue(
                session, TaskKind.PROXY_TEST, probe.model_dump(mode="json"), proxy, node_id
            )
        return proxies

    async def measure(
        self, session: AsyncSession, proxy_ids: Collection[UUID], node_id: str | None = None
    ) -> list[Proxy]:
        """派测速，只测测试通过的代理；每台节点同时只测一个，互相不抢带宽。"""
        proxies = await self._lock(session, proxy_ids, Proxy.speed_task_id)
        measured = [proxy for proxy in proxies if proxy.status == ProxyStatus.AVAILABLE]
        for proxy in measured:
            probe = SpeedProbe(
                route=proxy_route(proxy),
                url=self._speed_url,
                size=self._speed_size,
                streams=self._speed_streams,
            )
            proxy.speed_task_id = await self._enqueue(
                session, TaskKind.PROXY_SPEED, probe.model_dump(mode="json"), proxy, node_id
            )
        return measured

    async def forget(self, session: AsyncSession, proxy_ids: Collection[UUID]) -> list[Proxy]:
        """作废这些代理没出结果的测试和测速，锁住并返回代理（删除、改配置之前用）。"""
        return await self._lock(session, proxy_ids, Proxy.test_task_id, Proxy.speed_task_id)

    async def _lock(
        self,
        session: AsyncSession,
        proxy_ids: Collection[UUID],
        *pending: InstrumentedAttribute[UUID | None],
    ) -> list[Proxy]:
        """先作废还没出结果的任务（先锁任务），再按 ID 顺序锁代理。"""
        stale: list[UUID] = []
        for column in pending:
            found = await session.scalars(
                select(column).where(Proxy.id.in_(proxy_ids), column.is_not(None))
            )
            stale += [task_id for task_id in found if task_id is not None]
        await self._ledger.cancel(session, Task.id.in_(stale))
        locked = list(
            await session.scalars(
                select(Proxy)
                .where(Proxy.id.in_(proxy_ids))
                .order_by(Proxy.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        for proxy in locked:
            for column in pending:
                setattr(proxy, column.key, None)
        return locked

    async def _enqueue(
        self,
        session: AsyncSession,
        kind: TaskKind,
        payload: dict[str, Any],
        proxy: Proxy,
        node_id: str | None,
    ) -> UUID:
        task = await self._ledger.enqueue(session, kind, payload, node_id=proxy.node_id or node_id)
        return task.id

    async def _tested(self, session: AsyncSession, task: Task) -> None:
        if (proxy := await _owner(session, Proxy.test_task_id, task)) is None:
            return
        node_id = await session.scalar(
            select(Attempt.node_id).where(
                Attempt.task_id == task.id, Attempt.status == AttemptStatus.COMPLETED
            )
        )
        proxy.tested(ProxyProbeResult.model_validate(task.result), utcnow(), node_id)

    async def _test_failed(self, session: AsyncSession, task: Task) -> None:
        if (proxy := await _owner(session, Proxy.test_task_id, task)) is None:
            return
        proxy.test_task_id, proxy.error = None, f"测试没做成：{task.error or '未说明原因'}"

    async def _measured(self, session: AsyncSession, task: Task) -> None:
        if (proxy := await _owner(session, Proxy.speed_task_id, task)) is None:
            return
        result = SpeedProbeResult.model_validate(task.result)
        proxy.single_mbps, proxy.parallel_mbps = result.single_mbps, result.parallel_mbps
        proxy.speed_error, proxy.speed_tested_at = result.error, utcnow()
        proxy.speed_task_id = None

    async def _speed_failed(self, session: AsyncSession, task: Task) -> None:
        if (proxy := await _owner(session, Proxy.speed_task_id, task)) is None:
            return
        proxy.speed_task_id = None
        proxy.speed_error = f"测速没做成：{task.error or '未说明原因'}"


async def _owner(
    session: AsyncSession, pending: InstrumentedAttribute[UUID | None], task: Task
) -> Proxy | None:
    """等着这个任务结果的代理；作废了的任务没有。"""
    return await session.scalar(select(Proxy).where(pending == task.id).with_for_update())
