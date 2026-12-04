"""批次和人工操作：建批次、开始、暂停、继续、取消、删除，以及对达人、作品的重做。

加锁顺序和完成回调一致：先任务、再达人、后批次。要看批次状态的重做，先改任务和达人，
最后锁住批次复核（已完成的批次回到进行中），不对就整个事务回滚。
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.app.errors import Conflict
from vp_center.db.base import Database, utcnow
from vp_center.db.tables import Task
from vp_center.domain import webhooks
from vp_center.domain.events import EventKind, record, topic
from vp_center.domain.pipeline import Pipeline, settle_work
from vp_center.domain.roster import RosterRow
from vp_center.domain.tables import (
    REDO,
    Batch,
    BatchStatus,
    Creator,
    CreatorStatus,
    QrCode,
    Work,
    WorkStatus,
    require,
)
from vp_center.live.hub import notify
from vp_center.tasks.ledger import ACTIVE, TaskLedger
from vp_contract import TaskKind

INVALID_NOTE = "名单中的达人名称无法识别为 TikTok 账号"
DELETABLE = (BatchStatus.DRAFT, BatchStatus.COMPLETED, BatchStatus.CANCELLED)
RECRAWLABLE = (CreatorStatus.COMPLETED, CreatorStatus.FAILED, CreatorStatus.RECRAWL)


class Batches:
    def __init__(
        self, database: Database, ledger: TaskLedger, pipeline: Pipeline, hooks: webhooks.Webhooks
    ) -> None:
        self._database = database
        self._ledger = ledger
        self._pipeline = pipeline
        self._hooks = hooks

    async def create(
        self,
        name: str,
        source: str,
        rows: Sequence[RosterRow],
        *,
        start: bool,
        callback_url: str | None = None,
    ) -> Batch:
        """按名单顺序建批次和达人；同一账号重复出现时各行都保留。
        callback_url 是批次完成或取消时回调的地址，见 webhooks。"""
        callback_url = self._hooks.check(callback_url) if callback_url else None
        async with self._database.transaction() as session:
            now = utcnow()
            batch = Batch(
                name=name,
                source=source,
                created_at=now,
                callback_url=callback_url,
            )
            session.add(batch)
            for position, row in enumerate(rows, 1):
                creator = Creator(
                    batch_id=batch.id,
                    position=position,
                    row=row.row,
                    name=row.name,
                    handle=row.handle,
                    updated_at=now,
                    oecuid=row.oecuid,
                )
                if row.handle is None:
                    creator.status, creator.note = CreatorStatus.INVALID, INVALID_NOTE
                session.add(creator)
                if row.qr:
                    session.add(
                        QrCode(
                            creator_id=creator.id,
                            content=row.qr.content,
                            media_type=row.qr.media_type,
                        )
                    )
            await record(session, EventKind.BATCH_CREATED, batch, source=source, creators=len(rows))
            if start:
                await self._start(session, batch)
        return batch

    async def start(self, batch_id: UUID) -> Batch:
        async with self._database.transaction() as session:
            batch = await require(session, Batch, batch_id, lock=True)
            await self._start(session, batch)
        return batch

    async def pause(self, batch_id: UUID) -> Batch:
        """暂停采集：正在做的采集撤回重新排队，继续之前不再派出；下载照常。"""
        async with self._database.transaction() as session:
            batch = await require(session, Batch, batch_id)
            revoked = await self._ledger.requeue(
                session, Task.batch_id == batch.id, Task.kind == TaskKind.CRAWL
            )
            await session.refresh(batch, with_for_update=True)
            if batch.status != BatchStatus.RUNNING:
                raise Conflict("只有进行中的批次可以暂停")
            batch.status = BatchStatus.PAUSED
            await record(session, EventKind.BATCH_PAUSED, batch, revoked=revoked)
        return batch

    async def resume(self, batch_id: UUID) -> Batch:
        async with self._database.transaction() as session:
            batch = await require(session, Batch, batch_id, lock=True)
            if batch.status != BatchStatus.PAUSED:
                raise Conflict("只有已暂停的批次可以继续")
            batch.status = BatchStatus.RUNNING
            await record(session, EventKind.BATCH_RESUMED, batch)
            await self._pipeline.complete_if_done(session, batch.id)
        return batch

    async def cancel(self, batch_id: UUID) -> Batch:
        """取消批次：还没结束的任务全部取消，正在做的尝试撤销；填了回调地址的同时写下回调。"""
        async with self._database.transaction() as session:
            batch = await require(session, Batch, batch_id)
            cancelled = await self._ledger.cancel(session, Task.batch_id == batch.id)
            await session.refresh(batch, with_for_update=True)
            if batch.status in (BatchStatus.COMPLETED, BatchStatus.CANCELLED):
                raise Conflict("批次已经结束")
            batch.status, batch.finished_at = BatchStatus.CANCELLED, utcnow()
            await record(session, EventKind.BATCH_CANCELLED, batch, tasks=cancelled)
            await webhooks.enqueue(session, batch, EventKind.BATCH_CANCELLED)
        return batch

    async def delete(self, batch_id: UUID) -> None:
        """删除批次和它的全部数据；对象存储里的文件到期后由清理任务删掉。"""
        async with self._database.transaction() as session:
            batch = await require(session, Batch, batch_id)
            if batch.status not in DELETABLE:
                raise Conflict("进行中或已暂停的批次需要先取消")
            await session.execute(
                select(Task.id).where(Task.batch_id == batch.id).order_by(Task.id).with_for_update()
            )
            await session.refresh(batch, with_for_update=True)
            if batch.status not in DELETABLE:
                raise Conflict("进行中或已暂停的批次需要先取消")
            await session.execute(delete(Task).where(Task.batch_id == batch.id))
            await session.delete(batch)
            await notify(session, topic(batch.id))

    async def retry_downloads(self, batch_id: UUID) -> int:
        """重新下载批次里失败的作品；票据过期时先重新取链。"""
        async with self._database.transaction() as session:
            await require(session, Batch, batch_id)
            failed = (
                await session.scalars(
                    select(Work)
                    .where(Work.batch_id == batch_id, Work.status == WorkStatus.FAILED)
                    .order_by(Work.id)
                )
            ).all()
            await self._lock_work_tasks(session, [work.id for work in failed])
            creators = await self._pipeline.lock_creators(
                session, {work.creator_id for work in failed}
            )
            current = (
                await session.scalars(
                    select(Work)
                    .where(
                        Work.id.in_([work.id for work in failed]), Work.status == WorkStatus.FAILED
                    )
                    .order_by(Work.id)
                    .execution_options(populate_existing=True)
                )
            ).all()
            for work in current:
                await self._retry(session, work)
            for creator_id in sorted({work.creator_id for work in current}):
                await self._pipeline.settle(session, creators[creator_id])
            if current:
                await self._reopen(session, batch_id)
        return len(current)

    async def recrawl_failed(self, batch_id: UUID) -> int:
        """重新采集批次里需要重新采集的达人。"""
        async with self._database.transaction() as session:
            batch = await require(session, Batch, batch_id)
            creators = (
                await session.scalars(
                    select(Creator)
                    .where(Creator.batch_id == batch.id, Creator.status == CreatorStatus.RECRAWL)
                    .order_by(Creator.id)
                )
            ).all()
            for creator in creators:
                await self._recrawl(session, batch, creator)
            if creators:
                await self._reopen(session, batch.id)
        return len(creators)

    async def recrawl_creator(self, creator_id: UUID) -> Creator:
        async with self._database.transaction() as session:
            creator = await require(session, Creator, creator_id)
            batch = await require(session, Batch, creator.batch_id)
            await self._recrawl(session, batch, creator)
            await self._reopen(session, batch.id)
        return creator

    async def retry_work(self, work_id: UUID) -> Work:
        """重新下载已有结论的视频。"""
        async with self._database.transaction() as session:
            await self._lock_work_tasks(session, [work_id])
            work = await require(session, Work, work_id)
            creator = await require(session, Creator, work.creator_id, lock=True)
            work = await require(session, Work, work_id, lock=True)
            if work.status not in REDO:
                raise Conflict("只有已有结论的视频可以重新下载")
            await self._retry(session, work)
            await self._pipeline.settle(session, creator)
            await self._reopen(session, work.batch_id)
        return work

    async def abandon(self, work_id: UUID) -> Work:
        """放弃下载失败的作品，达人按其余作品得出结论。"""
        async with self._database.transaction() as session:
            await self._lock_work_tasks(session, [work_id])
            work = await require(session, Work, work_id)
            creator = await require(session, Creator, work.creator_id, lock=True)
            work = await require(session, Work, work_id, lock=True)
            if work.status != WorkStatus.FAILED:
                raise Conflict("只有下载失败的作品可以放弃")
            settle_work(work, WorkStatus.ABANDONED, work.error, work.error_code)
            await record(session, EventKind.WORK_ABANDONED, work)
            await self._pipeline.settle(session, creator)
        return work

    async def _start(self, session: AsyncSession, batch: Batch) -> None:
        """开始批次：定下截止时间，每位能识别出账号的达人派一个采集任务。"""
        if batch.status != BatchStatus.DRAFT:
            raise Conflict("只有草稿批次可以开始")
        now = utcnow()
        batch.status, batch.started_at, batch.cutoff = BatchStatus.RUNNING, now, now
        creators = await session.scalars(
            select(Creator)
            .where(Creator.batch_id == batch.id, Creator.handle.is_not(None))
            .order_by(Creator.position)
        )
        for creator in creators.all():
            await self._pipeline.crawl(session, batch, creator)
        await record(session, EventKind.BATCH_STARTED, batch)
        await self._pipeline.complete_if_done(session, batch.id)

    async def _recrawl(self, session: AsyncSession, batch: Batch, creator: Creator) -> None:
        """重新采集，以新锁定的作品为准。"""
        await session.execute(
            select(Task.id)
            .where(Task.creator_id == creator.id, Task.kind == TaskKind.CRAWL)
            .with_for_update()
        )
        await session.refresh(creator, with_for_update=True)
        if creator.status not in RECRAWLABLE:
            raise Conflict("达人正在处理中，不能重新采集")
        await session.execute(delete(Work).where(Work.creator_id == creator.id))
        await self._pipeline.crawl(session, batch, creator)
        await record(session, EventKind.CREATOR_RECRAWL, creator)

    async def _retry(self, session: AsyncSession, work: Work) -> None:
        await self._pipeline.download(session, work)
        await record(session, EventKind.WORK_RETRY, work)

    @staticmethod
    async def _lock_work_tasks(session: AsyncSession, work_ids: Sequence[UUID]) -> None:
        """先锁已结束的任务，再锁达人并复查作品状态。"""
        await session.execute(
            select(Task.id)
            .where(Task.work_id.in_(work_ids), Task.status.not_in(ACTIVE))
            .order_by(Task.id)
            .with_for_update()
        )

    async def _reopen(self, session: AsyncSession, batch_id: UUID) -> None:
        """对已开始的批次重做：已完成的批次回到进行中。"""
        batch = await require(session, Batch, batch_id, lock=True)
        if batch.status in (BatchStatus.DRAFT, BatchStatus.CANCELLED):
            raise Conflict("批次未开始或已取消")
        if batch.status == BatchStatus.COMPLETED:
            batch.status, batch.finished_at = BatchStatus.RUNNING, None
