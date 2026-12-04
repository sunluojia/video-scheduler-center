"""事件：发生过的事，用于作品、达人的经过时间线和历史统计。记事件的同时通知页面刷新。"""

from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.db.base import utcnow
from vp_center.db.tables import Task
from vp_center.domain.tables import Batch, Creator, Event, Work
from vp_center.live.hub import notify


class EventKind(StrEnum):
    BATCH_CREATED = "batch.created"
    BATCH_STARTED = "batch.started"
    BATCH_PAUSED = "batch.paused"
    BATCH_RESUMED = "batch.resumed"
    BATCH_CANCELLED = "batch.cancelled"
    BATCH_COMPLETED = "batch.completed"
    CREATOR_CRAWLED = "creator.crawled"
    CREATOR_CRAWL_FAILED = "creator.crawl_failed"
    CREATOR_RECRAWL = "creator.recrawl"
    WORK_DOWNLOADED = "work.downloaded"
    WORK_FAILED = "work.failed"
    WORK_RETRY = "work.retry"
    WORK_ABANDONED = "work.abandoned"


def topic(batch_id: UUID) -> str:
    """页面订阅的话题：某个批次的数据变了。"""
    return f"batch:{batch_id}"


async def record(
    session: AsyncSession,
    kind: EventKind,
    owner: Batch | Creator | Work,
    *,
    task: Task | None = None,
    **payload: Any,
) -> None:
    """记一条事件并通知页面；所属的批次、达人和作品由 owner 推出。"""
    match owner:
        case Batch():
            batch_id, creator_id, work_id = owner.id, None, None
        case Creator():
            batch_id, creator_id, work_id = owner.batch_id, owner.id, None
        case Work():
            batch_id, creator_id, work_id = owner.batch_id, owner.creator_id, owner.id
    session.add(
        Event(
            kind=kind,
            payload=payload,
            occurred_at=utcnow(),
            batch_id=batch_id,
            creator_id=creator_id,
            work_id=work_id,
            task_id=task.id if task else None,
        )
    )
    await notify(session, topic(batch_id))
