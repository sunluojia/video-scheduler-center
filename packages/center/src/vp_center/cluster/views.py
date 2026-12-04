"""集群页读数据：总览、节点、身份，以及全站侧栏的待处理事项。

节点的登记和设置在数据库里，实时情况（进度、身份池）取自心跳快照，只在内存里。
"""

from collections import Counter, defaultdict
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.cluster.schemas import (
    AttentionItem,
    AttentionKind,
    ClusterOverview,
    CommandView,
    IdentityBoard,
    IdentityNode,
    IdentityRow,
    NodeCounts,
    NodeDetail,
    NodeView,
    PoolCounts,
    QueueCounts,
    StorageEndpoint,
)
from vp_center.cluster.service import Cluster, effective
from vp_center.db.base import utcnow
from vp_center.db.tables import Attempt, Command, Node, Task
from vp_center.proxies.tables import Proxy, ProxyStatus
from vp_center.tasks.ledger import ACTIVE
from vp_contract import (
    AttemptStatus,
    IdentityPoolStatus,
    IdentityState,
    NodeSettings,
    Role,
    TaskKind,
    TaskStatus,
)

AVAILABLE = (IdentityState.READY, IdentityState.IN_USE)
"""可用的身份：会话有效、不在冷却，借出去的也算。"""


def pool_of(cluster: Cluster, node_id: str) -> IdentityPoolStatus | None:
    """节点最近一次心跳报来的身份池；没开 crawl 角色的节点没有。"""
    raw = cluster.snapshots.get(node_id, {}).get("identities")
    return None if raw is None else IdentityPoolStatus.model_validate(raw)


async def nodes(session: AsyncSession, cluster: Cluster) -> list[NodeView]:
    rows = (await session.scalars(select(Node).order_by(Node.id))).all()
    running = await _running(session)
    now = utcnow()
    return [_node_view(cluster, node, running[node.id], now) for node in rows]


async def node_detail(session: AsyncSession, cluster: Cluster, node: Node) -> NodeDetail:
    running = await _running(session, node.id)
    commands = await session.scalars(
        select(Command)
        .where(Command.node_id == node.id, Command.acked_at.is_(None))
        .order_by(Command.created_at)
    )
    view = _node_view(cluster, node, running[node.id], utcnow())
    return NodeDetail(
        **view.model_dump(),
        overrides=NodeSettings.model_validate(node.settings),
        snapshot=cluster.snapshots.get(node.id, {}),
        commands=[CommandView.model_validate(command) for command in commands],
    )


def _node_view(
    cluster: Cluster, node: Node, running: dict[TaskKind, int], now: datetime
) -> NodeView:
    pool = pool_of(cluster, node.id)
    return NodeView(
        id=node.id,
        online=cluster.online(node, now),
        roles=[Role(role) for role in node.roles],
        version=node.version,
        s3=node.caps.get("s3", "default"),
        registered_at=node.registered_at,
        last_seen_at=node.last_seen_at,
        heartbeat_age=round((now - node.last_seen_at).total_seconds(), 1),
        withdrawn_at=node.withdrawn_at,
        running=running,
        settings=effective(node.settings),
        identities=None if pool is None else PoolCounts.model_validate(pool.model_dump()),
    )


async def _running(
    session: AsyncSession, node_id: str | None = None
) -> defaultdict[str, dict[TaskKind, int]]:
    """各节点正在做的尝试，按任务类型。"""
    scope = [Attempt.status == AttemptStatus.RUNNING]
    if node_id is not None:
        scope.append(Attempt.node_id == node_id)
    rows = await session.execute(
        select(Attempt.node_id, Task.kind, func.count())
        .join(Task, Task.id == Attempt.task_id)
        .where(*scope)
        .group_by(Attempt.node_id, Task.kind)
    )
    running: defaultdict[str, dict[TaskKind, int]] = defaultdict(dict)
    for holder, kind, count in rows:
        running[holder][TaskKind(kind)] = count
    return running


async def identities(
    session: AsyncSession,
    cluster: Cluster,
    node_id: str | None = None,
    state: IdentityState | None = None,
) -> IdentityBoard:
    """各 crawl 节点报来的身份，可以只看某台节点或某种状态。"""
    now = utcnow()
    board = IdentityBoard(nodes=[], items=[])
    scope = [Node.id == node_id] if node_id else []
    for node in await session.scalars(select(Node).where(*scope).order_by(Node.id)):
        if (pool := pool_of(cluster, node.id)) is None:
            continue
        online = cluster.online(node, now)
        board.nodes.append(
            IdentityNode(
                node_id=node.id,
                online=online,
                target=pool.target,
                warm_slots=pool.warm_slots,
                counts=pool.counts,
            )
        )
        board.items += [
            IdentityRow(**item.model_dump(), node_id=node.id, online=online)
            for item in pool.items
            if state is None or item.state == state
        ]
    return board


async def overview(session: AsyncSession, cluster: Cluster) -> ClusterOverview:
    queues: defaultdict[TaskKind, QueueCounts] = defaultdict(QueueCounts)
    rows = await session.execute(
        select(Task.kind, Task.status, func.count())
        .where(Task.status.in_(ACTIVE))
        .group_by(Task.kind, Task.status)
    )
    for kind, status, count in rows:
        queue = queues[TaskKind(kind)]
        if status == TaskStatus.RUNNING:
            queue.running = count
        else:
            queue.pending = count
    now = utcnow()
    registered = (await session.scalars(select(Node).order_by(Node.id))).all()
    online = [node for node in registered if cluster.online(node, now)]
    pools = [pool for node in online if (pool := pool_of(cluster, node.id))]
    counts: Counter[IdentityState] = Counter()
    for pool in pools:
        counts.update(pool.counts)
    return ClusterOverview(
        queues=queues,
        nodes=NodeCounts(online=len(online), offline=len(registered) - len(online)),
        identities=PoolCounts(
            target=sum(pool.target for pool in pools),
            warm_slots=sum(pool.warm_slots for pool in pools),
            counts=counts,
        ),
        storage=[
            StorageEndpoint(
                name=name, nodes=[node.id for node in online if node.caps.get("s3") == name]
            )
            for name in cluster.s3_endpoints
        ],
        attention=await attention(session, cluster),
    )


async def attention(session: AsyncSession, cluster: Cluster) -> list[AttentionItem]:
    """代理故障、节点失联、指定节点的待办任务和身份不足。"""
    items: list[AttentionItem] = []
    broken = Counter(
        await session.scalars(
            select(Proxy.status).where(
                Proxy.enabled,
                Proxy.status.in_([ProxyStatus.AUTH_FAILED, ProxyStatus.UNREACHABLE]),
            )
        )
    )
    for status, kind, words in (
        (ProxyStatus.AUTH_FAILED, AttentionKind.PROXY_AUTH_FAILED, "认证失败"),
        (ProxyStatus.UNREACHABLE, AttentionKind.PROXY_UNREACHABLE, "连不上"),
    ):
        if count := broken[status]:
            title = f"{count} 个代理{words}"
            items.append(AttentionItem(kind=kind, title=title, count=count, page="proxies"))
    items += await _node_attention(session, cluster)
    return items


async def _node_attention(session: AsyncSession, cluster: Cluster) -> list[AttentionItem]:
    now = utcnow()
    registered = (await session.scalars(select(Node).order_by(Node.id))).all()
    offline = {node.id for node in registered if not cluster.online(node, now)}
    lost = [node.id for node in registered if node.id in offline and node.withdrawn_at is None]
    pinned: Counter[str] = Counter()
    for holder, count in await session.execute(
        select(Node.id, func.count())
        .join(Task, Task.node_id == Node.id)
        .where(Task.status == TaskStatus.PENDING, Node.id.in_(offline))
        .group_by(Node.id)
    ):
        pinned[holder] = count
    short = [
        node.id
        for node in registered
        if node.id not in offline
        and (pool := pool_of(cluster, node.id))
        and sum(pool.counts.get(state, 0) for state in AVAILABLE) < pool.target
    ]
    items = []
    if lost:
        items.append(
            AttentionItem(
                kind=AttentionKind.NODE_LOST,
                title=f"{len(lost)} 台节点失联",
                count=len(lost),
                page="cluster",
                subjects=lost,
            )
        )
    if pinned:
        count = pinned.total()
        items.append(
            AttentionItem(
                kind=AttentionKind.NODE_PINNED,
                title=f"{count} 个任务指定给了离线节点",
                count=count,
                page="cluster",
                subjects=sorted(pinned),
            )
        )
    if short:
        items.append(
            AttentionItem(
                kind=AttentionKind.IDENTITY_SHORT,
                title=f"{len(short)} 台 crawl 节点的可用身份不够",
                count=len(short),
                page="cluster",
                subjects=short,
            )
        )
    return items
