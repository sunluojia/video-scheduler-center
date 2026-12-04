"""业务推进：采集锁定作品，视频凭媒体票据下载，图文跳过。

票据快过期、直链过期或被视频服务器拒绝时，派 resolve 换票后继续下载；被拒时也通知取链节点。
暂停批次或等下载的作品达到背压上限时停止派发采集，已经锁定的作品照常下载。
下载完成后保留原始视频，按作品结果结算达人和批次。加锁顺序是任务、达人、批次。
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import distinct, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.cluster.service import send_command
from vp_center.db.base import utcnow
from vp_center.db.tables import Attempt, StoredObject, Task
from vp_center.domain import webhooks
from vp_center.domain.events import EventKind, record
from vp_center.domain.tables import (
    CREATOR_FINAL,
    WORK_FINAL,
    Batch,
    BatchStatus,
    Creator,
    CreatorStatus,
    Work,
    WorkStatus,
)
from vp_center.tasks.ledger import ACTIVE, TaskHook, TaskLedger
from vp_contract import (
    RAW_VIDEO,
    AttemptStatus,
    ClaimWaitHint,
    CommandType,
    CrawlConclusion,
    CrawlCreator,
    CrawlResult,
    DownloadVideo,
    FailRequest,
    IdentityFeedback,
    MediaTicket,
    ResolveWork,
    TaskKind,
    TicketSignal,
    WorkKind,
)

LOGIN_REQUIRED_NOTE = "需要登录"
UNREACHABLE = {
    CrawlConclusion.PRIVATE: (CreatorStatus.FAILED, "私密账号"),
    CrawlConclusion.NOT_FOUND: (CreatorStatus.FAILED, "找不到此达人（不存在或已封禁）"),
    CrawlConclusion.LOGIN_REQUIRED: (CreatorStatus.RECRAWL, LOGIN_REQUIRED_NOTE),
}
RESTRICTED_NO_PLAY_URL = "restricted_no_play_url"
"""下载失败的原因代码：服务端没给播放地址（挂车或受限视频）。"""
TICKET_MARGIN = timedelta(minutes=2)
"""票据至少还剩这么久才派下载，免得下到一半直链过期。"""
MAX_RESOLVES = 3
"""一轮下载最多重新取链几次；还是下不下来就按下载失败处理。"""
TICKET_EXHAUSTED = "ticket_exhausted"
"""下载失败的原因代码：重新取链到了上限。"""
DOWNLOAD_STAGE = (TaskKind.DOWNLOAD, TaskKind.RESOLVE)
"""拿着票据等下载的作品在这两类任务上。"""
RATE_WINDOW = timedelta(minutes=5)
"""按最近这么久下完的视频数算下载速度。"""
BACKLOG_RETRY = 15
"""等下载的作品攒够时，节点过多久再来认领采集任务。"""


@dataclass(frozen=True)
class CrawlBacklog:
    """采集的背压：等下载的作品最多攒多少条，跟着最近的下载速度变。"""

    floor: int
    ceiling: int
    safe_minutes: float

    def limit(self, per_minute: float) -> int:
        """按每分钟下完几条算，safe_minutes 分钟内下得完的量，夹在 floor 和 ceiling 之间。"""
        return min(max(int(per_minute * self.safe_minutes), self.floor), self.ceiling)


class Pipeline:
    def __init__(
        self,
        ledger: TaskLedger,
        backlog: CrawlBacklog,
    ) -> None:
        self._ledger = ledger
        self._backlog = backlog
        for kind, done, failed in (
            (TaskKind.CRAWL, self._crawled, self._crawl_failed),
            (TaskKind.RESOLVE, self._resolved, self._work_failed),
            (TaskKind.DOWNLOAD, self._downloaded, self._work_failed),
        ):
            ledger.on_complete(kind, _in_batch(done))
            ledger.on_fail(kind, _in_batch(failed))
        ledger.hold_back(
            TaskKind.CRAWL,
            exists().where(Batch.id == Task.batch_id, Batch.status == BatchStatus.PAUSED),
        )
        ledger.admit(TaskKind.CRAWL, self._admit_crawl)
        ledger.check_claim(TaskKind.DOWNLOAD, self._ticket_fresh)
        ledger.on_failure(TaskKind.DOWNLOAD, self._ticket_rejected)

    async def crawl(self, session: AsyncSession, batch: Batch, creator: Creator) -> None:
        """（重新）采集达人，清掉上一轮的结论。"""
        assert creator.handle is not None and batch.cutoff is not None
        payload = CrawlCreator(
            handle=creator.handle,
            oecuid=creator.oecuid,
            cutoff=batch.cutoff,
            max_works=batch.max_works,
        )
        # 还没采集过的达人一定没有采集任务，开始上万人的批次时不用逐个查找。
        fresh = creator.status == CreatorStatus.PENDING
        await self._submit(session, TaskKind.CRAWL, payload, creator, fresh=fresh)
        settle_creator(creator, CreatorStatus.CRAWLING)

    async def download(self, session: AsyncSession, work: Work, *, fresh: bool = False) -> None:
        """（重新）下载作品：票据还新鲜就直接下载，否则先重新取链。取链次数从零算。"""
        work.resolves = 0
        if usable(work.ticket):
            await self._fetch(session, work, fresh=fresh)
        else:
            await self._resolve(session, work, fresh=fresh)

    async def lock_creators(
        self, session: AsyncSession, creator_ids: Collection[UUID]
    ) -> dict[UUID, Creator]:
        """按 ID 顺序锁住达人，之后才能锁批次。"""
        creators = await session.scalars(
            select(Creator)
            .where(Creator.id.in_(creator_ids))
            .order_by(Creator.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return {creator.id: creator for creator in creators}

    async def settle(self, session: AsyncSession, creator: Creator) -> None:
        """等所有视频结束后结算达人。调用方已锁住达人。"""
        works = (await session.scalars(select(Work).where(Work.creator_id == creator.id))).all()
        videos = [work for work in works if work.kind == WorkKind.VIDEO]
        if any(work.status not in WORK_FINAL for work in videos):
            settle_creator(creator, CreatorStatus.DOWNLOADING)
        elif not videos or any(work.status == WorkStatus.COMPLETED for work in videos):
            settle_creator(creator, CreatorStatus.COMPLETED)
        elif any(
            work.status == WorkStatus.FAILED and work.error_code == RESTRICTED_NO_PLAY_URL
            for work in videos
        ):
            settle_creator(
                creator, CreatorStatus.RECRAWL, "视频全部失败（含受限视频），需要重新采集"
            )
        else:
            settle_creator(creator, CreatorStatus.FAILED, "视频全部下载失败")
        await self.finish_batch(session, creator)

    async def finish_batch(self, session: AsyncSession, creator: Creator) -> None:
        """达人有了结论后，看批次是不是全部完成了（暂停的批次等继续以后再看）。"""
        if creator.status not in CREATOR_FINAL:
            return
        await self.complete_if_done(session, creator.batch_id)

    async def complete_if_done(self, session: AsyncSession, batch_id: UUID) -> None:
        """进行中的批次里，达人都有了结论就完成，填了回调地址的同时写下回调。"""
        batch = await session.get_one(Batch, batch_id, with_for_update=True)
        unfinished = exists().where(
            Creator.batch_id == batch.id, Creator.status.not_in(CREATOR_FINAL)
        )
        if batch.status == BatchStatus.RUNNING and not await session.scalar(select(unfinished)):
            batch.status, batch.finished_at = BatchStatus.COMPLETED, utcnow()
            await record(session, EventKind.BATCH_COMPLETED, batch)
            await webhooks.enqueue(session, batch, EventKind.BATCH_COMPLETED)

    async def _admit_crawl(self, session: AsyncSession, limit: int) -> int | ClaimWaitHint:
        """等下载的作品积压时暂缓派发采集，免得票据在排队时过期。"""
        waiting = (
            await session.execute(
                select(func.count(distinct(Task.work_id))).where(
                    Task.kind.in_(DOWNLOAD_STAGE),
                    Task.status.in_(ACTIVE),
                    Task.work_id.is_not(None),
                )
            )
        ).scalar_one()
        done = (
            await session.execute(
                select(func.count())
                .select_from(Attempt)
                .join(Task, Task.id == Attempt.task_id)
                .where(
                    Attempt.status == AttemptStatus.COMPLETED,
                    Attempt.ended_at >= utcnow() - RATE_WINDOW,
                    Task.kind == TaskKind.DOWNLOAD,
                )
            )
        ).scalar_one()
        cap = self._backlog.limit(done / (RATE_WINDOW / timedelta(minutes=1)))
        if waiting < cap:
            return limit
        return ClaimWaitHint(
            retry_after=BACKLOG_RETRY,
            code="backlog",
            reason=f"还有 {waiting} 条作品等下载（按最近的下载速度最多攒 {cap} 条），先下完再采集",
        )

    async def _crawled(self, session: AsyncSession, task: Task) -> None:
        creator = await self._lock_owner(session, task)
        result = CrawlResult.model_validate(task.result)
        creator.crawl_conclusion, creator.crawled_at = result.conclusion, utcnow()
        if profile := result.profile:
            creator.profile_url, creator.nickname = profile.url, profile.nickname
            creator.platform_user_id = profile.platform_user_id
        if result.conclusion == CrawlConclusion.OK:
            await self._lock_works(session, creator, result)
        elif result.conclusion in UNREACHABLE:
            settle_creator(creator, *UNREACHABLE[result.conclusion])
        else:
            settle_creator(
                creator, CreatorStatus.RECRAWL, f"采集失败：{result.reason or '未说明原因'}"
            )
        await record(
            session,
            EventKind.CREATOR_CRAWLED,
            creator,
            task=task,
            conclusion=result.conclusion,
            reason=result.reason,
            works=len(result.works),
            videos=sum(work.kind == WorkKind.VIDEO for work in result.works),
        )
        if result.conclusion == CrawlConclusion.OK:
            await self.settle(session, creator)
        else:
            await self.finish_batch(session, creator)

    async def _lock_works(
        self, session: AsyncSession, creator: Creator, result: CrawlResult
    ) -> None:
        """登记作品并为视频派发下载或取链任务。"""
        now = utcnow()
        for item in result.works:
            video = item.kind == WorkKind.VIDEO
            work = Work(
                batch_id=creator.batch_id,
                creator_id=creator.id,
                position=item.position,
                platform_id=item.platform_id,
                url=item.url,
                kind=item.kind,
                updated_at=now,
                published_at=item.published_at,
                description=item.description,
                topics=item.topics,
                duration_seconds=item.duration_seconds,
                status=WorkStatus.PENDING if video else WorkStatus.SKIPPED,
                ticket=item.ticket.model_dump(mode="json") if item.ticket else None,
            )
            session.add(work)
            if video:
                await self.download(session, work, fresh=True)

    async def _crawl_failed(self, session: AsyncSession, task: Task) -> None:
        creator = await session.get_one(Creator, task.creator_id, with_for_update=True)
        settle_creator(creator, CreatorStatus.RECRAWL, f"采集失败：{task.error or '未说明原因'}")
        await record(
            session,
            EventKind.CREATOR_CRAWL_FAILED,
            creator,
            task=task,
            reason=task.error,
            code=task.error_code,
        )
        await self.finish_batch(session, creator)

    async def _fetch(self, session: AsyncSession, work: Work, *, fresh: bool = False) -> None:
        """凭作品手上的票据派下载，票据先过期的先下载。"""
        payload = DownloadVideo(
            platform_id=work.platform_id,
            url=work.url,
            ticket=MediaTicket.model_validate(work.ticket),
        )
        task = await self._submit(session, TaskKind.DOWNLOAD, payload, work, fresh=fresh)
        task.deadline_at = payload.ticket.expires_at
        settle_work(work, WorkStatus.DOWNLOADING)

    async def _resolve(self, session: AsyncSession, work: Work, *, fresh: bool = False) -> None:
        """作废手上的票据，派 resolve 重新读作品页换一张。"""
        work.ticket, work.resolves = None, work.resolves + 1
        payload = ResolveWork(platform_id=work.platform_id, url=work.url)
        await self._submit(session, TaskKind.RESOLVE, payload, work, fresh=fresh)
        settle_work(work, WorkStatus.DOWNLOADING)

    async def _resolved(self, session: AsyncSession, task: Task) -> None:
        """换到了新票据，再派下载；票据新不新鲜由认领时核对。"""
        work = await session.get_one(Work, task.work_id)
        work.ticket = MediaTicket.model_validate(task.result).model_dump(mode="json")
        await self._fetch(session, work)

    async def _ticket_fresh(self, session: AsyncSession, task: Task) -> bool:
        """认领下载前核对票据：快过期了就不派出，直接换票据，不白占一次下载尝试。"""
        if task.batch_id is None or usable(task.payload["ticket"]):
            return True
        work = await session.get_one(Work, task.work_id)
        await self._renew(session, task, work, "直链快过期了，重新取链")
        return False

    async def _ticket_rejected(
        self, session: AsyncSession, task: Task, _attempt: Attempt, fail: FailRequest
    ) -> bool:
        """票据下不了：直链过期就换一张；被视频服务器拒绝的，还要告诉取链节点给身份记一笔。"""
        if fail.ticket is None or task.batch_id is None:
            return False
        work = await session.get_one(Work, task.work_id)
        if fail.ticket == TicketSignal.BLOCKED:
            ticket = MediaTicket.model_validate(task.payload["ticket"])
            feedback = IdentityFeedback(
                identity_id=ticket.identity_id, reason=fail.reason, work_id=work.id
            )
            await send_command(
                session,
                ticket.node_id,
                CommandType.IDENTITY_FEEDBACK,
                feedback.model_dump(mode="json"),
            )
        await self._renew(session, task, work, fail.reason)
        return True

    async def _renew(self, session: AsyncSession, task: Task, work: Work, reason: str) -> None:
        """作废这次下载，重新取链；本轮取链次数到了上限就判下载失败（调用方已锁住任务）。"""
        work.ticket = None
        if work.resolves >= MAX_RESOLVES:
            task.error = f"重新取链 {work.resolves} 次仍然下载不了：{reason}"
            task.error_code = TICKET_EXHAUSTED
            await self._ledger.give_up(session, task)
            return
        task.error = reason
        await self._ledger.cancel(session, Task.id == task.id)
        await self._resolve(session, work)

    async def _downloaded(self, session: AsyncSession, task: Task) -> None:
        """保存已确认的原始视频，结算作品和达人。"""
        creator = await self._lock_owner(session, task)
        work = await session.get_one(Work, task.work_id)
        raw = await session.get_one(StoredObject, task.outputs[RAW_VIDEO])
        work.raw_sha256, work.raw_size, work.raw_object_key = raw.sha256, raw.size, raw.key
        settle_work(work, WorkStatus.COMPLETED)
        await record(
            session, EventKind.WORK_DOWNLOADED, work, task=task, sha256=raw.sha256, size=raw.size
        )
        await self.settle(session, creator)

    async def _work_failed(self, session: AsyncSession, task: Task) -> None:
        creator = await self._lock_owner(session, task)
        work = await session.get_one(Work, task.work_id)
        stage = "取链" if task.kind == TaskKind.RESOLVE else "下载"
        reason = f"{stage}失败：{task.error or '未说明原因'}"
        settle_work(work, WorkStatus.FAILED, reason, task.error_code)
        await record(
            session,
            EventKind.WORK_FAILED,
            work,
            task=task,
            stage=task.kind,
            reason=reason,
            code=task.error_code,
        )
        await self.settle(session, creator)

    async def _lock_owner(self, session: AsyncSession, task: Task) -> Creator:
        """按 lock_creators 的顺序锁住任务所属的达人。"""
        assert task.creator_id is not None  # 批次里的任务都属于某个达人
        return (await self.lock_creators(session, [task.creator_id]))[task.creator_id]

    async def _submit(
        self,
        session: AsyncSession,
        kind: TaskKind,
        payload: BaseModel,
        owner: Creator | Work,
        *,
        fresh: bool = False,
    ) -> Task:
        """派任务；达人或作品已有同类任务就重做它，以前各轮的尝试留作经过。
        fresh 表示调用方确定还没有同类任务，省掉查找。"""
        if isinstance(owner, Work):
            creator_id, work_id = owner.creator_id, owner.id
            same = Task.work_id == owner.id
        else:
            creator_id, work_id = owner.id, None
            same = (Task.creator_id == owner.id) & Task.work_id.is_(None)
        data = payload.model_dump(mode="json")
        existing = (
            None if fresh else await session.scalar(select(Task.id).where(Task.kind == kind, same))
        )
        if existing:
            return await self._ledger.redo(session, existing, data)
        return await self._ledger.enqueue(
            session,
            kind,
            data,
            batch_id=owner.batch_id,
            creator_id=creator_id,
            work_id=work_id,
        )


def _in_batch(hook: TaskHook) -> TaskHook:
    """只推进批次里的任务；不属于批次的（例如节点自检）照常结束，不牵动业务。"""

    async def run(session: AsyncSession, task: Task) -> None:
        if task.batch_id is not None:
            await hook(session, task)

    return run


def settle_creator(creator: Creator, status: CreatorStatus, note: str | None = None) -> None:
    creator.status, creator.note, creator.updated_at = status, note, utcnow()


def settle_work(
    work: Work, status: WorkStatus, error: str | None = None, code: str | None = None
) -> None:
    work.status, work.error, work.error_code, work.updated_at = status, error, code, utcnow()


def usable(ticket: dict[str, Any] | None) -> bool:
    """票据还新鲜：离过期至少还有 TICKET_MARGIN。"""
    return ticket is not None and (
        MediaTicket.model_validate(ticket).expires_at > utcnow() + TICKET_MARGIN
    )
