"""路由：按规则算出一台节点在一个用途上可以借哪些线路，按优先级分层。

节点在这个用途上有自己的规则时只用它自己的，否则用全集群的；一条规则都没有就直连。
只有启用、测试通过、有线路的代理参与分配；绑定了节点的代理只给那台节点。
同一出口只算一条线路，由排在前面的代理代表：先按规则的优先级，再按文件夹的先后和添加顺序。
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.proxies.tables import (
    Proxy,
    ProxyFolder,
    ProxyRule,
    ProxyStatus,
    RuleKind,
    direct_line,
)
from vp_contract import LineUse


@dataclass(frozen=True)
class Candidate:
    key: str
    proxy: Proxy | None
    """为空是直连。"""
    ceiling: int
    """同时借出的上限。"""
    rule: UUID | None
    """来自哪条规则；同一条规则的权重由它有空位的线路均分。"""
    weight: int = 1


def tree_order(folders: Sequence[ProxyFolder]) -> list[ProxyFolder]:
    """按树的先后排列：先父后子，同级按位置。"""
    children: defaultdict[UUID | None, list[ProxyFolder]] = defaultdict(list)
    for folder in sorted(folders, key=lambda item: item.position):
        children[folder.parent_id].append(folder)
    ordered: list[ProxyFolder] = []

    def walk(parent: UUID | None) -> None:
        for folder in children[parent]:
            ordered.append(folder)
            walk(folder.id)

    walk(None)
    return ordered


def subtree(folders: Sequence[ProxyFolder], root: UUID) -> set[UUID]:
    """这个文件夹和它下面的所有文件夹。"""
    found = {root}
    for folder in tree_order(folders):
        if folder.parent_id in found:
            found.add(folder.id)
    return found


async def candidates(
    session: AsyncSession, node_id: str, use: LineUse, line_limit: int
) -> list[list[Candidate]]:
    """这台节点在这个用途上能借的线路，按优先级分层，层内按先后排。
    line_limit 是这个用途下每条线路默认同时借出几次，代理单独设了上限的以代理为准。"""
    rules = await effective_rules(session, node_id, use)
    if not rules:
        return [[Candidate(direct_line(node_id), None, line_limit, None)]]
    folders = (await session.scalars(select(ProxyFolder))).all()
    rank: dict[UUID | None, int] = {
        folder.id: index for index, folder in enumerate(tree_order(folders))
    }
    usable = await session.scalars(
        select(Proxy).where(
            Proxy.enabled,
            Proxy.status == ProxyStatus.AVAILABLE,
            Proxy.line.is_not(None),
            or_(Proxy.node_id.is_(None), Proxy.node_id == node_id),
        )
    )
    proxies = sorted(
        usable, key=lambda proxy: (rank.get(proxy.folder_id, len(rank)), proxy.created_at)
    )
    tiers: defaultdict[int, list[Candidate]] = defaultdict(list)
    seen: set[str] = set()
    for rule in rules:
        for found in _targets(rule, node_id, proxies, folders, line_limit):
            if found.key not in seen:
                seen.add(found.key)
                tiers[rule.priority].append(found)
    return [tiers[priority] for priority in sorted(tiers)]


async def effective_rules(session: AsyncSession, node_id: str, use: LineUse) -> list[ProxyRule]:
    """节点自己的规则优先，没有就用全集群的。"""
    rules = (
        await session.scalars(
            select(ProxyRule)
            .where(
                ProxyRule.use == use,
                ProxyRule.enabled,
                or_(ProxyRule.node_id.is_(None), ProxyRule.node_id == node_id),
            )
            .order_by(ProxyRule.priority, ProxyRule.created_at)
        )
    ).all()
    own = [rule for rule in rules if rule.node_id is not None]
    return own or list(rules)


def _targets(
    rule: ProxyRule,
    node_id: str,
    proxies: Sequence[Proxy],
    folders: Sequence[ProxyFolder],
    line_limit: int,
) -> list[Candidate]:
    match rule.kind:
        case RuleKind.DIRECT:
            return [Candidate(direct_line(node_id), None, line_limit, rule.id, rule.weight)]
        case RuleKind.POOL:
            chosen = list(proxies)
        case RuleKind.FOLDER:
            scope = subtree(folders, rule.folder_id) if rule.folder_id else set()
            chosen = [proxy for proxy in proxies if proxy.folder_id in scope]
        case _:
            chosen = [proxy for proxy in proxies if proxy.id == rule.proxy_id]
    return [
        Candidate(proxy.line, proxy, proxy.max_leases or line_limit, rule.id, rule.weight)
        for proxy in chosen
        if proxy.line is not None
    ]
