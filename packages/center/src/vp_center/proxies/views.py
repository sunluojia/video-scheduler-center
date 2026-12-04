"""线路的健康页：各线路现在的状态、调度情况、正借出的次数、在上面的代理，以及最近每小时的表现。"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.db.base import utcnow
from vp_center.proxies.schemas import HourCell, LineEvent, LineProxy, LineTelemetry, LineView
from vp_center.proxies.tables import LineLease, LineState, Proxy, ProxyLine
from vp_contract import LineUse, Outcome

FAILED = (
    Outcome.SUSPECT,
    Outcome.PROXY_DOWN,
    Outcome.AUTH_FAILED,
    Outcome.THROTTLED,
    Outcome.TRANSIENT,
    Outcome.RATE_LIMITED,
)
"""算作失败的表现。"""


async def lines(session: AsyncSession, use: LineUse | None, hours: int) -> list[LineView]:
    """最近 hours 小时里用过、正在借出或不在正常状态的线路，按用途和键排列。"""
    now = utcnow()
    first = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=hours - 1)
    scope = [ProxyLine.use == use] if use else []
    leased = [LineLease.use == use] if use else []
    hour = func.date_trunc("hour", LineLease.acquired_at)
    used = LineLease.outcome.is_not(None) & (LineLease.outcome != Outcome.UNUSED)
    history = await session.execute(
        select(
            LineLease.use,
            LineLease.line,
            hour,
            func.count().filter(LineLease.outcome == Outcome.NORMAL),
            func.count().filter(LineLease.outcome.in_(FAILED)),
        )
        .where(LineLease.acquired_at >= first, used, *leased)
        .group_by(LineLease.use, LineLease.line, hour)
    )
    cells: defaultdict[tuple[str, str], dict[datetime, HourCell]] = defaultdict(dict)
    for line_use, key, at, normal, failed in history:
        cells[line_use, key][at] = HourCell(at=at, normal=normal, failed=failed)
    busy = await _busy(session, use, now)
    rows = [
        line
        for line in await session.scalars(
            select(ProxyLine).where(*scope).order_by(ProxyLine.use, ProxyLine.key)
        )
        if (line.use, line.key) in cells
        or busy.get((line.use, line.key))
        or line.state(now) != LineState.OPEN
    ]
    owners = await _proxies(session, [line.key for line in rows])
    slots = [first + timedelta(hours=step) for step in range(hours)]
    return [
        LineView(
            **telemetry(line),
            use=line.use,
            key=line.key,
            state=line.state(now),
            score=line.score,
            allowed=line.allowed,
            backoff=line.backoff,
            cooldown_until=line.cooldown_until,
            throttled_until=line.throttled_until,
            reason=line.reason,
            in_use=busy.get((line.use, line.key), 0),
            proxies=owners.get(line.key, []),
            hours=[
                cells[line.use, line.key].get(at, HourCell(at=at, normal=0, failed=0))
                for at in slots
            ],
        )
        for line in rows
    ]


def telemetry(line: ProxyLine) -> dict[str, Any]:
    """线路的自适应调度状态，字段和线路上的同名。"""
    return {name: getattr(line, name) for name in LineTelemetry.model_fields}


async def events(
    session: AsyncSession,
    *,
    use: LineUse | None,
    line: str | None,
    node_id: str | None,
    proxy_id: UUID | None,
    limit: int,
) -> list[LineEvent]:
    """最近借出的线路和归还时报告的表现，新的在前。"""
    conditions: list[ColumnElement[bool]] = [LineLease.use == use] if use else []
    if line:
        conditions.append(LineLease.line == line)
    if node_id:
        conditions.append(LineLease.node_id == node_id)
    if proxy_id:
        conditions.append(LineLease.proxy_id == proxy_id)
    rows = await session.scalars(
        select(LineLease)
        .where(*conditions)
        .order_by(LineLease.acquired_at.desc(), LineLease.id.desc())
        .limit(limit)
    )
    return [LineEvent.model_validate(row) for row in rows]


async def _busy(
    session: AsyncSession, use: LineUse | None, now: datetime
) -> dict[tuple[str, str], int]:
    rows = await session.execute(
        select(LineLease.use, LineLease.line, func.count())
        .where(
            LineLease.released_at.is_(None),
            LineLease.expires_at > now,
            *([LineLease.use == use] if use else []),
        )
        .group_by(LineLease.use, LineLease.line)
    )
    return {(row_use, key): count for row_use, key, count in rows}


async def _proxies(session: AsyncSession, keys: list[str]) -> dict[str, list[LineProxy]]:
    found: defaultdict[str, list[LineProxy]] = defaultdict(list)
    for proxy in await session.scalars(
        select(Proxy).where(Proxy.line.in_(keys)).order_by(Proxy.created_at)
    ):
        if proxy.line is not None:
            found[proxy.line].append(LineProxy(id=proxy.id, label=proxy.label))
    return found
