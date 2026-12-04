"""页面读数据：批次和达人列表，达人、作品详情（经过时间线和原始视频），名单预览。"""

from collections import defaultdict
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import ColumnElement, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.db.base import utcnow
from vp_center.db.tables import Attempt, StoredObject, Task
from vp_center.domain.roster import RosterRow
from vp_center.domain.schemas import (
    AttemptView,
    BatchPage,
    BatchRow,
    BatchView,
    CreatorDetail,
    CreatorPage,
    CreatorRow,
    CreatorView,
    PreviewRow,
    RawVideo,
    RosterPreview,
    TaskView,
    TimelineItem,
    WorkDetail,
    WorkView,
)
from vp_center.domain.tables import Batch, Creator, Event, Work, require, status_counts


def preview(rows: Sequence[RosterRow], source: str) -> RosterPreview:
    return RosterPreview(
        source=source,
        total=len(rows),
        valid=sum(row.handle is not None for row in rows),
        rows=[
            PreviewRow(
                row=row.row,
                name=row.name,
                handle=row.handle,
                oecuid=row.oecuid,
                has_qr=row.qr is not None,
            )
            for row in rows
        ],
    )


async def batch_page(
    session: AsyncSession, status: str | None, offset: int, limit: int
) -> BatchPage:
    query = select(Batch)
    if status:
        query = query.where(Batch.status == status)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    batches = await session.scalars(
        query.order_by(Batch.created_at.desc()).offset(offset).limit(limit)
    )
    return BatchPage(items=await _batch_rows(session, batches.all()), total=total or 0)


async def batch_row(session: AsyncSession, batch_id: UUID) -> BatchRow:
    [row] = await _batch_rows(session, [await require(session, Batch, batch_id)])
    return row


async def creator_page(
    session: AsyncSession,
    batch_id: UUID,
    status: str | None,
    work_status: str | None,
    q: str | None,
    offset: int,
    limit: int,
) -> CreatorPage:
    """按名单顺序列出达人和作品；q 按名称、账号或 oecuid 查找。"""
    query = select(Creator).where(Creator.batch_id == batch_id)
    if status:
        query = query.where(Creator.status == status)
    if work_status:
        query = query.where(
            exists().where(Work.creator_id == Creator.id, Work.status == work_status)
        )
    if q:
        query = query.where(
            Creator.name.icontains(q, autoescape=True)
            | Creator.handle.icontains(q, autoescape=True)
            | Creator.oecuid.icontains(q, autoescape=True)
        )
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    creators = (
        await session.scalars(query.order_by(Creator.position).offset(offset).limit(limit))
    ).all()
    works = await session.scalars(
        select(Work)
        .where(Work.creator_id.in_([creator.id for creator in creators]))
        .order_by(Work.position)
    )
    works_of: defaultdict[UUID, list[Work]] = defaultdict(list)
    for work in works:
        works_of[work.creator_id].append(work)
    items = [creator_row(creator, works_of[creator.id]) for creator in creators]
    return CreatorPage(items=items, total=total or 0)


def creator_row(creator: Creator, works: Sequence[Work]) -> CreatorRow:
    return CreatorRow(
        **CreatorView.model_validate(creator).model_dump(),
        works=[WorkView.model_validate(work) for work in works],
    )


async def creator_detail(session: AsyncSession, creator_id: UUID) -> CreatorDetail:
    creator = await require(session, Creator, creator_id)
    batch = await require(session, Batch, creator.batch_id)
    works = await session.scalars(
        select(Work).where(Work.creator_id == creator.id).order_by(Work.position)
    )
    tasks = (
        await session.scalars(
            select(Task)
            .where(Task.creator_id == creator.id, Task.work_id.is_(None))
            .order_by(Task.id)
        )
    ).all()
    return CreatorDetail(
        batch=BatchView.model_validate(batch),
        creator=creator_row(creator, works.all()),
        tasks=[TaskView.model_validate(task) for task in tasks],
        timeline=await _timeline(
            session, tasks, (Event.creator_id == creator.id) & Event.work_id.is_(None)
        ),
    )


async def work_detail(session: AsyncSession, work_id: UUID) -> WorkDetail:
    work = await require(session, Work, work_id)
    creator = await require(session, Creator, work.creator_id)
    tasks = (
        await session.scalars(select(Task).where(Task.work_id == work.id).order_by(Task.id))
    ).all()
    raw = await session.get(StoredObject, work.raw_object_key) if work.raw_object_key else None
    return WorkDetail(
        work=WorkView.model_validate(work),
        creator=CreatorView.model_validate(creator),
        tasks=[TaskView.model_validate(task) for task in tasks],
        timeline=await _timeline(session, tasks, Event.work_id == work.id),
        raw=(
            RawVideo(url=f"/api/works/{work.id}/raw", size=raw.size, expires_at=raw.delete_after)
            if raw and raw.confirmed_at and raw.delete_after > utcnow()
            else None
        ),
    )


async def _batch_rows(session: AsyncSession, batches: Sequence[Batch]) -> list[BatchRow]:
    ids = [batch.id for batch in batches]
    creators = await status_counts(session, Creator, ids)
    works = await status_counts(session, Work, ids)
    return [
        BatchRow(
            **BatchView.model_validate(batch).model_dump(),
            creators=creators[batch.id],
            works=works[batch.id],
        )
        for batch in batches
    ]


async def _timeline(
    session: AsyncSession, tasks: Sequence[Task], events: ColumnElement[bool]
) -> list[TimelineItem]:
    """任务的各次尝试和事件合成一条时间线。"""
    kinds = {task.id: task.kind for task in tasks}
    attempts = await session.scalars(select(Attempt).where(Attempt.task_id.in_(kinds)))
    items = [
        TimelineItem(
            at=attempt.claimed_at,
            kind=kinds[attempt.task_id],
            task_id=attempt.task_id,
            attempt=AttemptView.model_validate(attempt),
        )
        for attempt in attempts
    ]
    for event in await session.scalars(select(Event).where(events)):
        items.append(
            TimelineItem(
                at=event.occurred_at, kind=event.kind, task_id=event.task_id, payload=event.payload
            )
        )
    return sorted(items, key=lambda item: item.at)
