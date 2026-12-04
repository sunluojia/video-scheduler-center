"""线路的借出和归还：节点每次访问外网前借一条线路，用完归还并报告表现和用时。

借出时锁住候选线路的状态行，再数各线路正在借出的租约，多个请求同时借也不会超出上限。
先避开这个任务失败过的线路，都避开就一条不剩时才重用；层内规则之间按权重抽，
规则内部用汤普森抽样挑线路。还没到节奏间隔的线路先不借，都在等节奏时告诉节点等多久。
每条线路同时借出几次按用途分开设：采集保守，下载放宽；代理单独设了上限的以代理为准。
租约随节点心跳续期，没续上的到期作废；节点重启时旧会话的租约立即收回。
加锁顺序一律先线路、后租约、再代理。
"""

import random
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, distinct, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.app.errors import Conflict, NotFound
from vp_center.db.base import Database, utcnow
from vp_center.db.tables import Node
from vp_center.proxies.routing import Candidate, candidates
from vp_center.proxies.tables import (
    MIN_COOLDOWN,
    LineLease,
    LineState,
    Proxy,
    ProxyLine,
    ProxyStatus,
)
from vp_contract import (
    ClaimWaitHint,
    DirectRoute,
    LeaseGrant,
    LeaseRequest,
    LineRoute,
    LineUse,
    ListingResult,
    Outcome,
    ProxyRoute,
    ReleaseRequest,
)

BUSY_RETRY = 5
"""线路都占满时，节点过几秒再来。"""
NO_LINE_RETRY = 60
LISTING_WINDOW = timedelta(minutes=2)
EMPTY_LISTINGS = 3
"""最近 2 分钟有这么多个采集任务读到空正文、期间没有完整列表，线路歇一会儿。"""
USABLE = (LineState.OPEN, LineState.PROBING)
SLOWEST = 0.25
"""线路按相对快慢打折，最慢的也按四分之一算，不至于完全没机会。"""


class Lines:
    def __init__(
        self,
        database: Database,
        *,
        line_limits: Mapping[LineUse, int],
        lease: timedelta,
        history: timedelta,
    ) -> None:
        self._database = database
        self.line_limits = line_limits
        """每种用途下每条线路默认同时借出几次；代理可以单独设。"""
        self._lease = lease
        self._history = history

    async def lease(self, request: LeaseRequest) -> LeaseGrant | ClaimWaitHint:
        """借一条线路；没有能借的就告诉节点多久以后再来。"""
        async with self._database.transaction() as session:
            node = await session.get(Node, request.node_id)
            if node is None or node.withdrawn_at:
                raise Conflict("节点会话已变，请先发心跳")
            tiers = await candidates(session, node.id, request.use, self.line_limits[request.use])
            offered = {found.key: found for tier in tiers for found in tier}
            if not offered:
                return ClaimWaitHint(
                    retry_after=NO_LINE_RETRY, code="no_line", reason="规则里没有可用的线路"
                )
            lines = await self._lock(session, request.use, offered)
            now = utcnow()
            busy = await in_use(session, request.use, offered, now)
            room = {
                key
                for key, found in offered.items()
                if busy.get(key, 0) < lines[key].capacity(found.ceiling, now)
            }
            free = {key for key in room if not lines[key].paced(now)}
            chosen = _pick(tiers, free - set(request.avoid), lines, now) or _pick(
                tiers, free, lines, now
            )
            if chosen is None and request.warm_bootstrap:
                chosen = _early(offered, lines, busy, now)
            if chosen is None:
                return _wait(lines, room, now)
            lines[chosen.key].dispatch(now)
            lease = LineLease(
                node_id=node.id,
                session_id=node.session_id,
                use=request.use,
                line=chosen.key,
                acquired_at=now,
                expires_at=now + self._lease,
                proxy_id=chosen.proxy.id if chosen.proxy else None,
                attempt_id=request.attempt_id,
                probe=lines[chosen.key].state(now) != LineState.OPEN,
            )
            session.add(lease)
        return LeaseGrant(id=lease.id, line=chosen.key, route=route_of(chosen.proxy))

    async def release(self, lease_id: UUID, request: ReleaseRequest) -> None:
        """归还线路并记下表现；重复归还、到期后迟到的归还照常接受。"""
        async with self._database.transaction() as session:
            lease = await session.get(LineLease, lease_id)
            if lease is None:
                raise NotFound("没有这次线路租约")
            line = await session.get_one(ProxyLine, (lease.use, lease.line), with_for_update=True)
            await session.refresh(lease, with_for_update=True)
            if lease.outcome is not None:
                return
            now = utcnow()
            lease.released_at = lease.released_at or now
            lease.outcome, lease.detail = request.outcome, request.detail
            lease.listing_result, lease.latency_ms = request.listing_result, request.latency_ms
            lease.bytes_transferred = request.bytes_transferred
            if request.outcome == Outcome.UNUSED:
                return
            proxy = await session.get(Proxy, lease.proxy_id) if lease.proxy_id else None
            line.report(
                request.outcome,
                now,
                probe=lease.probe,
                ceiling=(proxy.max_leases if proxy else None)
                or self.line_limits[LineUse(lease.use)],
                detail=request.detail,
                retry_after=request.retry_after,
                latency_ms=request.latency_ms,
                size=request.bytes_transferred,
            )
            if (
                request.outcome == Outcome.AUTH_FAILED
                and proxy is not None
                and proxy.status == ProxyStatus.AVAILABLE
                and proxy.tested_at is not None
                and proxy.tested_at <= lease.acquired_at
            ):  # 借出后重新测过的，以测试为准
                proxy.status, proxy.error = ProxyStatus.AUTH_FAILED, request.detail or "认证失败"
            if request.listing_result == ListingResult.EMPTY_RESPONSE:
                await self._empty_listings(session, line, now)

    async def renew(self, session: AsyncSession, node_id: str, lease_ids: Sequence[UUID]) -> None:
        """给节点报上来的租约续期；已经到期的续不上，名额可能已经给了别人。"""
        if not lease_ids:
            return
        now = utcnow()
        await session.execute(
            update(LineLease)
            .where(
                LineLease.id.in_(lease_ids),
                LineLease.node_id == node_id,
                LineLease.released_at.is_(None),
                LineLease.expires_at > now,
            )
            .values(expires_at=now + self._lease)
        )

    async def release_node(
        self, session: AsyncSession, node_id: str, *, keep: UUID | None = None
    ) -> None:
        """收回节点手上的租约（节点重启时只收旧会话的）；不算线路的表现。"""
        conditions = [LineLease.node_id == node_id, LineLease.released_at.is_(None)]
        if keep is not None:
            conditions.append(LineLease.session_id != keep)
        await session.execute(
            update(LineLease)
            .where(*conditions)
            .values(released_at=utcnow(), detail="节点重启或退出，收回")
        )

    async def reap(self) -> int:
        """把到期没续上的租约记为收回。借出时本来就不数到期的，这里只是让记录完整。"""
        async with self._database.transaction() as session:
            reaped = await session.scalars(
                update(LineLease)
                .where(LineLease.released_at.is_(None), LineLease.expires_at < utcnow())
                .values(released_at=LineLease.expires_at, detail="没有续期，到期收回")
                .returning(LineLease.id)
            )
            return len(reaped.all())

    async def sweep(self) -> int:
        """删掉超过保留期的租约记录。"""
        async with self._database.transaction() as session:
            removed = await session.scalars(
                delete(LineLease)
                .where(LineLease.acquired_at < utcnow() - self._history)
                .returning(LineLease.id)
            )
            return len(removed.all())

    async def _lock(
        self, session: AsyncSession, use: LineUse, keys: Collection[str]
    ) -> dict[str, ProxyLine]:
        """按键的顺序补齐并锁住线路的状态行。"""
        ordered = sorted(keys)
        rows = [{"use": use, "key": key, "updated_at": utcnow()} for key in ordered]
        await session.execute(insert(ProxyLine).values(rows).on_conflict_do_nothing())
        locked = await session.scalars(
            select(ProxyLine)
            .where(ProxyLine.use == use, ProxyLine.key.in_(ordered))
            .order_by(ProxyLine.key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return {line.key: line for line in locked}

    async def _empty_listings(self, session: AsyncSession, line: ProxyLine, now: datetime) -> None:
        """几个采集任务接连读到空正文、期间没读到完整列表：线路歇一会儿，到期直接恢复。"""
        if line.state(now) != LineState.OPEN:
            return
        listing = LineLease.listing_result
        complete, empty = (
            await session.execute(
                select(
                    func.count().filter(listing == ListingResult.COMPLETE),
                    func.count(distinct(LineLease.attempt_id)).filter(
                        listing == ListingResult.EMPTY_RESPONSE
                    ),
                ).where(
                    LineLease.use == line.use,
                    LineLease.line == line.key,
                    LineLease.released_at >= now - LISTING_WINDOW,
                )
            )
        ).one()
        if not complete and empty >= EMPTY_LISTINGS:
            line.rest(now, MIN_COOLDOWN, "多个任务的作品列表返回空正文")


async def in_use(
    session: AsyncSession, use: str, keys: Collection[str], now: datetime
) -> dict[str, int]:
    """这些线路正在借出的次数；到期没续上的不算。"""
    rows = await session.execute(
        select(LineLease.line, func.count())
        .where(
            LineLease.use == use,
            LineLease.line.in_(keys),
            LineLease.released_at.is_(None),
            LineLease.expires_at > now,
        )
        .group_by(LineLease.line)
    )
    return dict(rows.all())


def route_of(proxy: Proxy | None) -> LineRoute:
    """节点怎么走这条线路：直连，或者经代理。"""
    return DirectRoute() if proxy is None else proxy_route(proxy)


def proxy_route(proxy: Proxy) -> ProxyRoute:
    """代理的地址和凭据，只在借出和测试时发给节点。"""
    return ProxyRoute.model_validate(
        {
            "kind": proxy.kind,
            "protocol": proxy.protocol,
            "host": proxy.host,
            "port": proxy.port,
            "username": proxy.username,
            "password": proxy.password,
            "dynamic": proxy.dynamic,
        }
    )


def _pick(
    tiers: Sequence[Sequence[Candidate]],
    allowed: Collection[str],
    lines: Mapping[str, ProxyLine],
    now: datetime,
) -> Candidate | None:
    """从优先级最高、有空位的一层里挑：规则之间按权重抽，规则内部用汤普森抽样挑线路。"""
    for tier in tiers:
        if pool := [found for found in tier if found.key in allowed]:
            weights = {found.rule: found.weight for found in pool}
            rule = random.choices(list(weights), list(weights.values()))[0]
            return _sample([found for found in pool if found.rule == rule], lines, now)
    return None


def _sample(pool: Sequence[Candidate], lines: Mapping[str, ProxyLine], now: datetime) -> Candidate:
    """汤普森抽样：按成功、失败次数各抽一个成功率，再乘上相对快慢（它的快慢除以最快的，
    最低四分之一），取最高的。采集比平均用时，下载比平均速度；没测过或很久没用的按最快算，
    好让新线路、恢复了的线路有机会被试到。只有一条线路时就是它。"""
    odds = {found.key: lines[found.key].odds(now) for found in pool}
    fastest = max((speed for _, _, speed in odds.values() if speed), default=None)

    def score(found: Candidate) -> float:
        ok, failed, speed = odds[found.key]
        relative = max(speed / fastest, SLOWEST) if fastest and speed else 1.0
        return random.betavariate(ok, failed) * relative

    return max(pool, key=score)


def _early(
    offered: Mapping[str, Candidate],
    lines: Mapping[str, ProxyLine],
    busy: Mapping[str, int],
    now: datetime,
) -> Candidate | None:
    """预热兜底：线路都在冷却时，身份池空了的节点可以提前试探最早到期的一条冷却线路，
    限流中的和正有人用的不算。免得没有身份就没法采集、不采集就没机会恢复。"""
    cooling = [
        line
        for key, line in lines.items()
        if line.state(now) == LineState.COOLING and not busy.get(key)
    ]
    if not cooling:
        return None
    return offered[min(cooling, key=lambda line: line.cooldown_until or now).key]


def _wait(lines: Mapping[str, ProxyLine], room: Collection[str], now: datetime) -> ClaimWaitHint:
    """借不到时让节点等多久：有空位但还没到节奏间隔的，等到最早那条；占满的过几秒再来；
    都在冷却或限流的，等到最早恢复的那条。"""
    if paced := [at for key in room if (at := lines[key].next_available_at)]:
        seconds = (min(paced) - now).total_seconds()
        return ClaimWaitHint(retry_after=seconds, code="line_pacing", reason="线路节奏控制中")
    if any(line.state(now) in USABLE for line in lines.values()):
        return ClaimWaitHint(retry_after=BUSY_RETRY, code="line_busy", reason="线路都占满了")
    resume = min((line.resume_at() or now for line in lines.values()), default=now)
    seconds = min(max((resume - now).total_seconds(), BUSY_RETRY), NO_LINE_RETRY)
    return ClaimWaitHint(retry_after=seconds, code="line_cooling", reason="线路都在冷却或限流")
