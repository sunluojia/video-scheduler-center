"""数据看板：一段时间（或一个批次）里各环节做了多少、成功率、用时、失败原因，以及值得注意的情况。

计数来自事件，重新采集、重新下载都会再算一次，反映实际做了多少；
用时来自尝试从认领到结束的时间；采集线路看板来自线路租约归还时报告的表现，
另附线路现在的调度情况（成功率、平均用时、节奏间隔）；
“值得注意”由这些数字和达人、作品现在的状态得出。
"""

from collections import defaultdict
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import ColumnElement, Float, and_, case, cast, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.db.tables import Attempt, Task
from vp_center.domain.events import EventKind
from vp_center.domain.periods import Period
from vp_center.domain.tables import Creator, CreatorStatus, Event, Work, WorkStatus
from vp_center.proxies.schemas import LineTelemetry
from vp_center.proxies.tables import LineLease, Proxy, ProxyLine
from vp_center.proxies.views import telemetry
from vp_contract import (
    AttemptStatus,
    CrawlConclusion,
    FailClass,
    LineUse,
    ListingResult,
    Outcome,
    TaskKind,
)

MIN_COUNT = 5
"""次数太少时成功率说明不了问题，不提示。"""
LOW_RATE = 0.9
UNREACHABLE_SHARE = 0.2
REASON_LENGTH = 120
TOP_REASONS = 8
UNREACHABLE = (CrawlConclusion.PRIVATE, CrawlConclusion.NOT_FOUND, CrawlConclusion.LOGIN_REQUIRED)
RISKY = (Outcome.SUSPECT, Outcome.THROTTLED, Outcome.RATE_LIMITED)
BROKEN = (Outcome.PROXY_DOWN, Outcome.AUTH_FAILED, Outcome.TRANSIENT)
RISKY_SHARE = 0.2
"""采集线路有这么大比例的使用疑似被封或被限流时提示。"""
STAGES = (TaskKind.CRAWL, TaskKind.DOWNLOAD)


class Counts(BaseModel):
    """各环节做完了多少；重新采集、重新下载都会再算一次。"""

    crawled: int = 0
    """采集有了结论，包括失败。"""
    listed: int = 0
    """拿到了作品清单。"""
    unreachable: int = 0
    """私密账号、找不到或需要登录。"""
    crawl_failed: int = 0
    videos_found: int = 0
    """锁定的视频作品（不含图文）。"""
    downloaded: int = 0
    download_failed: int = 0


class TrendRow(Counts):
    at: datetime
    """时段开始：北京时间的整点或零点。"""


class FunnelStep(BaseModel):
    step: str
    label: str
    succeeded: int
    failed: int
    rate: float | None
    """成功率：成功 ÷（成功 + 失败）；无法访问的达人不算采集失败。"""


class Duration(BaseModel):
    """这段时间里成功的尝试从认领到结束用了多久（秒）。"""

    stage: str
    count: int
    average: float
    median: float
    p90: float


class FailureRow(BaseModel):
    stage: str
    reason: str
    count: int


class Finding(BaseModel):
    level: Literal["warning", "info"]
    text: str


class CrawlLine(LineTelemetry):
    """一条采集线路（出口）在这段时间里的表现，来自借线路归还时报告的结果；
    成功率、平均用时和节奏间隔是线路现在的调度情况。"""

    line: str
    proxy: str | None
    """在这条线路上的代理；直连为空。"""
    leases: int
    """用了几次，不含借了没用上的。"""
    normal: int
    risky: int
    """疑似被封或被限流。"""
    failed: int
    """代理连不上、认证失败或超时。"""
    complete: int
    """读到完整作品列表的次数。"""
    empty: int
    """作品列表空正文的次数。"""
    creators: int
    """经它采集出结论的达人数。"""
    share: float
    """占全部采集使用的比例。"""


class Standing(BaseModel):
    """达人、作品现在各状态的数量：这段时间里有变化的，或者这个批次的。"""

    creators: dict[str, int]
    works: dict[str, int]


class Insights(BaseModel):
    since: datetime
    until: datetime
    bucket: str
    batch_id: UUID | None
    totals: Counts
    funnel: list[FunnelStep]
    trend: list[TrendRow]
    findings: list[Finding]
    conclusions: dict[str, int]
    """采集结论的次数。"""
    durations: list[Duration]
    failures: list[FailureRow]
    """各环节最常见的失败原因，每个环节最多 8 条。"""
    lines: list[CrawlLine]
    """采集线路看板：按用的次数从多到少。"""
    standing: Standing


async def insights(session: AsyncSession, period: Period) -> Insights:
    trend = await _trend(session, period)
    totals = Counts(
        **{name: sum(getattr(row, name) for row in trend) for name in Counts.model_fields}
    )
    funnel = _funnel(totals)
    failures = await _failures(session, period)
    lines = await _crawl_lines(session, period)
    return Insights(
        since=period.since,
        until=period.until,
        bucket=period.bucket,
        batch_id=period.batch_id,
        totals=totals,
        funnel=funnel,
        trend=trend,
        findings=await _findings(session, period, totals, funnel, failures) + _risky(lines),
        conclusions=await _conclusions(session, period),
        durations=await _durations(session, period),
        failures=failures,
        lines=lines,
        standing=Standing(
            creators=await _statuses(session, Creator, period),
            works=await _statuses(session, Work, period),
        ),
    )


def _counted() -> dict[str, ColumnElement[bool]]:
    payload, kind = Event.payload, Event.kind
    crawled, conclusion = kind == EventKind.CREATOR_CRAWLED, payload["conclusion"].astext
    failed_at = payload["stage"].astext
    return {
        "crawled": kind.in_([EventKind.CREATOR_CRAWLED, EventKind.CREATOR_CRAWL_FAILED]),
        "listed": crawled & (conclusion == CrawlConclusion.OK),
        "unreachable": crawled & conclusion.in_(UNREACHABLE),
        "crawl_failed": (kind == EventKind.CREATOR_CRAWL_FAILED)
        | (crawled & (conclusion == CrawlConclusion.FAILED)),
        "downloaded": kind == EventKind.WORK_DOWNLOADED,
        "download_failed": (kind == EventKind.WORK_FAILED)
        & failed_at.in_([TaskKind.DOWNLOAD, TaskKind.RESOLVE]),
    }


async def _trend(session: AsyncSession, period: Period) -> list[TrendRow]:
    at = period.slot(Event.occurred_at).label("at")
    videos = Event.payload["videos"].as_integer()
    listed = _counted()["listed"]
    rows = await session.execute(
        select(
            at,
            *(func.count().filter(condition).label(name) for name, condition in _counted().items()),
            func.coalesce(func.sum(videos).filter(listed), 0).label("videos_found"),
        )
        .where(*period.covers(Event.occurred_at, Event.batch_id))
        .group_by(at)
    )
    found: dict[datetime, Any] = {row["at"]: row for row in rows.mappings()}
    return [TrendRow.model_validate({**found.get(at, {}), "at": at}) for at in period.slots()]


def _funnel(totals: Counts) -> list[FunnelStep]:
    steps = [
        ("crawl", "采集", totals.listed, totals.crawl_failed),
        ("download", "下载", totals.downloaded, totals.download_failed),
    ]
    return [
        FunnelStep(
            step=step,
            label=label,
            succeeded=ok,
            failed=failed,
            rate=ok / (ok + failed) if ok + failed else None,
        )
        for step, label, ok, failed in steps
    ]


async def _conclusions(session: AsyncSession, period: Period) -> dict[str, int]:
    conclusion = Event.payload["conclusion"].astext
    rows = await session.execute(
        select(conclusion, func.count())
        .where(
            Event.kind == EventKind.CREATOR_CRAWLED,
            *period.covers(Event.occurred_at, Event.batch_id),
        )
        .group_by(conclusion)
    )
    return dict(rows.all())


async def _durations(session: AsyncSession, period: Period) -> list[Duration]:
    seconds = func.extract("epoch", Attempt.ended_at - Attempt.claimed_at)
    rows = await session.execute(
        select(
            Task.kind.label("stage"),
            func.count().label("count"),
            cast(func.avg(seconds), Float).label("average"),
            func.percentile_cont(0.5).within_group(seconds).label("median"),
            func.percentile_cont(0.9).within_group(seconds).label("p90"),
        )
        .join(Task, Task.id == Attempt.task_id)
        .where(
            Attempt.status == AttemptStatus.COMPLETED,
            Task.kind.in_(STAGES),
            *period.covers(Attempt.ended_at, Task.batch_id),
        )
        .group_by(Task.kind)
    )
    durations = [Duration.model_validate(row) for row in rows.mappings()]
    return sorted(durations, key=lambda row: STAGES.index(TaskKind(row.stage)))


async def _failures(session: AsyncSession, period: Period) -> list[FailureRow]:
    payload, kind = Event.payload, Event.kind
    stage = case((kind == EventKind.WORK_FAILED, "download"), else_="crawl").label("stage")
    reason = func.left(func.coalesce(payload["reason"].astext, "未说明原因"), REASON_LENGTH)
    counted = _counted()
    failed = counted["crawl_failed"] | counted["download_failed"]
    rows = await session.execute(
        select(stage, reason.label("reason"), func.count().label("count"))
        .where(failed, *period.covers(Event.occurred_at, Event.batch_id))
        .group_by(stage, reason)
        .order_by(func.count().desc())
    )
    kept: defaultdict[str, list[FailureRow]] = defaultdict(list)
    for row in rows.mappings():
        if len(kept[row["stage"]]) < TOP_REASONS:
            kept[row["stage"]].append(FailureRow.model_validate(row))
    return [row for name in STAGES for row in kept[name]]


async def _findings(
    session: AsyncSession,
    period: Period,
    totals: Counts,
    funnel: list[FunnelStep],
    failures: list[FailureRow],
) -> list[Finding]:
    found = []
    top = {}
    for row in failures:
        top.setdefault(row.stage, row.reason)
    for step in funnel:
        attempts = step.succeeded + step.failed
        if step.rate is not None and attempts >= MIN_COUNT and step.rate < LOW_RATE:
            reason = top.get(step.step)
            hint = f"，最常见的原因：{reason}" if reason else ""
            text = f"{step.label}成功率 {step.rate:.0%}（失败 {step.failed} 次）{hint}"
            found.append(Finding(level="warning", text=text))
    if totals.crawled >= MIN_COUNT and totals.unreachable >= UNREACHABLE_SHARE * totals.crawled:
        share = totals.unreachable / totals.crawled
        text = f"{share:.0%} 的达人无法访问（私密、找不到或需要登录），名单可能需要核对"
        found.append(Finding(level="info", text=text))
    retried = await session.scalar(
        select(func.count())
        .select_from(Attempt)
        .join(Task, Task.id == Attempt.task_id)
        .where(
            Attempt.status == AttemptStatus.FAILED,
            Attempt.fail_class == FailClass.RETRY,
            *period.covers(Attempt.ended_at, Task.batch_id),
        )
    )
    if retried:
        found.append(Finding(level="info", text=f"有 {retried} 次尝试失败后自动重试"))
    found += await _standing(session, period)
    return found


async def _standing(session: AsyncSession, period: Period) -> list[Finding]:
    """达人需要重新采集或作品下载失败时提醒。"""
    recrawl = await _count(session, Creator, period, Creator.status == CreatorStatus.RECRAWL)
    failed = await _count(session, Work, period, Work.status == WorkStatus.FAILED)
    found = []
    if recrawl:
        found.append(Finding(level="warning", text=f"{recrawl} 位达人需要重新采集"))
    if failed:
        found.append(Finding(level="info", text=f"{failed} 条作品失败，可以重试或放弃"))
    return found


async def _statuses(
    session: AsyncSession, table: type[Creator] | type[Work], period: Period
) -> dict[str, int]:
    rows = await session.execute(
        select(table.status, func.count())
        .where(*period.covers(table.updated_at, table.batch_id))
        .group_by(table.status)
    )
    return dict(rows.all())


async def _count(
    session: AsyncSession, table: type[Creator] | type[Work], period: Period, *conditions: Any
) -> int:
    scope = period.covers(table.updated_at, table.batch_id)
    return await session.scalar(select(func.count()).where(and_(*conditions, *scope))) or 0


async def _crawl_lines(session: AsyncSession, period: Period) -> list[CrawlLine]:
    """采集线路的使用和表现；看一个批次时只算这个批次的任务借的。"""
    outcome, listing = LineLease.outcome, LineLease.listing_result
    collected = (outcome == Outcome.NORMAL) & (Task.kind == TaskKind.CRAWL)
    rows = (
        await session.execute(
            select(
                LineLease.line,
                func.count().label("leases"),
                func.count().filter(outcome == Outcome.NORMAL).label("normal"),
                func.count().filter(outcome.in_(RISKY)).label("risky"),
                func.count().filter(outcome.in_(BROKEN)).label("failed"),
                func.count().filter(listing == ListingResult.COMPLETE).label("complete"),
                func.count().filter(listing == ListingResult.EMPTY_RESPONSE).label("empty"),
                func.count(distinct(Task.creator_id)).filter(collected).label("creators"),
            )
            .outerjoin(Attempt, Attempt.id == LineLease.attempt_id)
            .outerjoin(Task, Task.id == Attempt.task_id)
            .where(
                LineLease.use == LineUse.CRAWL,
                outcome.is_not(None),
                outcome != Outcome.UNUSED,
                *period.covers(LineLease.acquired_at, Task.batch_id),
            )
            .group_by(LineLease.line)
            .order_by(func.count().desc(), LineLease.line)
        )
    ).mappings()
    rows = list(rows)
    keys = [row["line"] for row in rows]
    names: dict[str, str] = {}
    for proxy in await session.scalars(
        select(Proxy).where(Proxy.line.in_(keys)).order_by(Proxy.created_at)
    ):
        names.setdefault(proxy.line or "", proxy.label)
    states = {
        line.key: line
        for line in await session.scalars(
            select(ProxyLine).where(ProxyLine.use == LineUse.CRAWL, ProxyLine.key.in_(keys))
        )
    }
    total = sum(row["leases"] for row in rows)
    return [
        CrawlLine(
            **row,
            **telemetry(states[row["line"]]),
            proxy=names.get(row["line"]),
            share=row["leases"] / total,
        )
        for row in rows
    ]


def _risky(lines: list[CrawlLine]) -> list[Finding]:
    """疑似被封或被限流比例高的采集线路。"""
    return [
        Finding(
            level="warning",
            text=f"采集线路 {line.proxy or line.line} 有 {line.risky / line.leases:.0%} 的使用"
            "疑似被封或被限流",
        )
        for line in lines
        if line.leases >= MIN_COUNT and line.risky >= RISKY_SHARE * line.leases
    ]
