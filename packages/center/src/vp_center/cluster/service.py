"""节点登记、心跳、设置和指令。

心跳兼注册：节点每几秒报一次自己在做的尝试、借着的线路和实时快照，
中枢回复设置、需要停下的尝试和待处理的指令，同时给尝试续租、给线路续期。
节点重启过（会话变了）时，旧会话手上的尝试和线路立即收回。快照（身份池、进度）只放内存。
设置在页面上改，下一次心跳就带给节点，不用重启。
"""

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.app.errors import Conflict, NotFound, Unprocessable, UpgradeRequired
from vp_center.cluster.schemas import SettingsPatch
from vp_center.db.base import Database, utcnow
from vp_center.db.tables import Command, Node, Task
from vp_center.live.hub import notify
from vp_center.proxies.dispatch import Lines
from vp_center.tasks.ledger import TaskLedger
from vp_contract import (
    PROTOCOL_VERSION,
    CommandType,
    HeartbeatRequest,
    HeartbeatResponse,
    NodeCommand,
    NodeSettings,
    TaskKind,
)

TOPIC = "nodes"
DEFAULT_SLOTS: dict[TaskKind, int] = {
    TaskKind.CRAWL: 2,
    TaskKind.RESOLVE: 2,
    TaskKind.DOWNLOAD: 4,
    TaskKind.PROXY_TEST: 8,
    TaskKind.PROXY_SPEED: 1,
}
"""节点没有单独设置时，每类任务同时做几个。"""
DEFAULT_IDENTITY_TARGET = 3
"""crawl 节点没有单独设置时，保持几个可用身份。"""
DEFAULT_WARM_SLOTS = 1


def effective(stored: dict[str, Any]) -> NodeSettings:
    """节点生效的设置：页面上设过的，加上没设的默认值。"""
    settings = NodeSettings.model_validate(stored)
    return NodeSettings(
        slots=DEFAULT_SLOTS | settings.slots,
        identity_target=(
            DEFAULT_IDENTITY_TARGET
            if settings.identity_target is None
            else settings.identity_target
        ),
        warm_slots=DEFAULT_WARM_SLOTS if settings.warm_slots is None else settings.warm_slots,
    )


class Cluster:
    def __init__(
        self,
        database: Database,
        ledger: TaskLedger,
        lines: Lines,
        s3_endpoints: Collection[str],
        *,
        heartbeat_timeout: timedelta,
    ) -> None:
        self._database = database
        self._ledger = ledger
        self._lines = lines
        self.s3_endpoints = s3_endpoints
        self.heartbeat_timeout = heartbeat_timeout
        self.snapshots: dict[str, dict[str, Any]] = {}
        """各节点最近一次心跳带的实时快照。"""

    def online(self, node: Node, now: datetime) -> bool:
        """最近一次心跳没超时，而且没有正常退出。"""
        return node.withdrawn_at is None and node.last_seen_at >= now - self.heartbeat_timeout

    async def heartbeat(self, node_id: str, request: HeartbeatRequest) -> HeartbeatResponse:
        if request.protocol != PROTOCOL_VERSION:
            raise UpgradeRequired(
                f"中枢的协议版本是 {PROTOCOL_VERSION}，节点是 {request.protocol}，请升级到同一版本"
            )
        if request.caps.s3 not in self.s3_endpoints:
            raise Unprocessable(f"中枢没有名为 {request.caps.s3} 的对象存储端点")
        now = utcnow()
        roles, caps = [role.value for role in request.roles], request.caps.model_dump()
        async with self._database.transaction() as session:
            node = await session.get(Node, node_id, with_for_update=True)
            if node is None:
                node = Node(
                    id=node_id,
                    session_id=request.session_id,
                    roles=roles,
                    protocol=request.protocol,
                    version=request.version,
                    caps=caps,
                    registered_at=now,
                    last_seen_at=now,
                )
                session.add(node)
                await notify(session, TOPIC)
            elif node.session_id != request.session_id or node.withdrawn_at:
                # 节点重启过（多半是崩溃了）：旧进程手上的尝试不会再有结果，立即重新排队并计入失联。
                await self._ledger.release_node(
                    session, node_id, keep=request.session_id, lost=True
                )
                await self._lines.release_node(session, node_id, keep=request.session_id)
                await notify(session, TOPIC)
            node.session_id, node.roles, node.caps = request.session_id, roles, caps
            node.protocol, node.version = request.protocol, request.version
            node.last_seen_at, node.withdrawn_at = now, None
            revoked = await self._ledger.renew(
                session, node_id, request.session_id, request.attempts
            )
            await self._lines.renew(session, node_id, request.leases)
            commands = await self._commands(session, node_id, request)
            settings = effective(node.settings)
        self.snapshots[node_id] = request.snapshot
        return HeartbeatResponse(settings=settings, revoked=revoked, commands=commands)

    async def withdraw(self, node_id: str) -> None:
        """节点正常退出：收回它手上的尝试，任务立即重新排队。"""
        async with self._database.transaction() as session:
            node = await require_node(session, node_id, lock=True)
            node.withdrawn_at = utcnow()
            await self._ledger.release_node(session, node_id, lost=False)
            await self._lines.release_node(session, node_id)
            await notify(session, TOPIC)
        self.snapshots.pop(node_id, None)

    async def change_settings(
        self, session: AsyncSession, node_id: str, patch: SettingsPatch
    ) -> Node:
        """改节点的设置，只改提交了的项；下一次心跳带给节点。"""
        node = await require_node(session, node_id, lock=True)
        stored = NodeSettings.model_validate(node.settings)
        slots = stored.slots | patch.slots
        updates = {
            name: getattr(patch, name)
            for name in ("identity_target", "warm_slots")
            if name in patch.model_fields_set
        }
        changed = stored.model_copy(
            update={
                "slots": {kind: count for kind, count in slots.items() if count is not None},
                **updates,
            }
        )
        node.settings = changed.model_dump(mode="json", exclude_none=True)
        await notify(session, TOPIC)
        return node

    async def remove(self, node_id: str) -> None:
        """删掉离线节点的登记：收回它残留的尝试和线路，取消只给它做的任务。
        在线的不能删，先停掉节点；它以后再连上来会重新登记。"""
        async with self._database.transaction() as session:
            node = await require_node(session, node_id, lock=True)
            if self.online(node, utcnow()):
                raise Conflict("节点还在线，先停掉它再删除")
            await self._ledger.release_node(session, node_id, lost=False)
            await self._lines.release_node(session, node_id)
            await self._ledger.cancel(session, Task.node_id == node_id)
            await session.delete(node)
            await notify(session, TOPIC)
        self.snapshots.pop(node_id, None)

    async def command(
        self, session: AsyncSession, node_id: str, command: CommandType, payload: dict[str, Any]
    ) -> Command:
        """页面发给节点的指令，随它下一次心跳下发。"""
        row = await send_command(session, node_id, command, payload)
        if row is None:
            raise NotFound("没有这个节点")
        await session.flush()
        return row

    async def _commands(
        self, session: AsyncSession, node_id: str, request: HeartbeatRequest
    ) -> list[NodeCommand]:
        """记下节点确认过的指令，返回还没确认的。"""
        if request.acked:
            await session.execute(
                update(Command)
                .where(Command.id.in_(request.acked), Command.node_id == node_id)
                .values(acked_at=utcnow())
            )
        rows = await session.scalars(
            select(Command)
            .where(Command.node_id == node_id, Command.acked_at.is_(None))
            .order_by(Command.created_at)
        )
        return [
            NodeCommand(id=row.id, type=CommandType(row.type), payload=row.payload) for row in rows
        ]


async def require_node(session: AsyncSession, node_id: str, *, lock: bool = False) -> Node:
    node = await session.get(Node, node_id, with_for_update=lock)
    if node is None:
        raise NotFound("没有这个节点")
    return node


async def send_command(
    session: AsyncSession, node_id: str, command: CommandType, payload: dict[str, Any]
) -> Command | None:
    """给节点发一条指令，随它下一次心跳的回复下发；没有这台节点就不发。"""
    if await session.get(Node, node_id) is None:
        return None
    row = Command(node_id=node_id, type=command, payload=payload, created_at=utcnow())
    session.add(row)
    return row
