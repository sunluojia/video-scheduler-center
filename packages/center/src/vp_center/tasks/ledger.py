"""统一任务账本：入队、认领、续租、上传、完成、失败、回收、取消和重做，全部在 PostgreSQL 里。

租约只由回收器判定到期，其他接口只看尝试的状态。所以中枢重启后的宽限期里，
节点照常续租、上传和上报，不会因为中枢停过一会儿就白做。
加锁顺序一律先任务、后尝试，避免互相等待；完成、失败回调在锁住任务之后执行。
认领时有截止时间的先派，截止早的在前，其余按可认领的先后。
认领前按任务类型检查准入规则，作品积压时暂缓采集。派出下载前核对票据，节点报告票据失效时
由业务换票重派，不走普通重试策略。
"""

from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.app.errors import Conflict, NotFound, Unprocessable
from vp_center.db.base import Database, utcnow
from vp_center.db.tables import Attempt, Node, Task
from vp_center.live.hub import notify
from vp_center.storage.registry import ObjectRegistry
from vp_center.tasks.policy import DEFAULT_POLICY, LOST, POLICIES, RetryPolicy
from vp_contract import (
    RAW_VIDEO,
    AttemptStatus,
    ClaimedTask,
    ClaimRequest,
    ClaimResponse,
    ClaimWaitHint,
    CompleteRequest,
    FailClass,
    FailRequest,
    TaskKind,
    TaskStatus,
    UploadRequest,
    UploadResponse,
)

type TaskHook = Callable[[AsyncSession, Task], Awaitable[None]]
type ClaimCheck = Callable[[AsyncSession, Task], Awaitable[bool]]
type FailHook = Callable[[AsyncSession, Task, Attempt, FailRequest], Awaitable[bool]]
TOPIC = "tasks"
ACTIVE = (TaskStatus.PENDING, TaskStatus.RUNNING)


type Gate = Callable[[AsyncSession, int], Awaitable[int | ClaimWaitHint]]


class TaskLedger:
    def __init__(
        self,
        database: Database,
        objects: ObjectRegistry,
        *,
        lease: timedelta,
        grace: timedelta,
    ) -> None:
        self._database = database
        self._objects = objects
        self._lease = lease
        self._reap_after = utcnow() + grace
        self._on_complete: dict[TaskKind, TaskHook] = {}
        self._on_fail: dict[TaskKind, TaskHook] = {}
        self._on_failure: dict[TaskKind, FailHook] = {}
        self._checks: dict[TaskKind, ClaimCheck] = {}
        self._holds: defaultdict[TaskKind, list[ColumnElement[bool]]] = defaultdict(list)
        self._gates: dict[TaskKind, Gate] = {}

    def on_complete(self, kind: TaskKind, hook: TaskHook) -> None:
        """登记某类任务完成后要做的事（例如派下一步），和完成在同一个事务里执行。"""
        self._on_complete[kind] = hook

    def on_fail(self, kind: TaskKind, hook: TaskHook) -> None:
        """登记某类任务最终失败（不再重试）后要做的事，和失败在同一个事务里执行。"""
        self._on_fail[kind] = hook

    def on_failure(self, kind: TaskKind, hook: FailHook) -> None:
        """登记节点报失败时先问的回调：返回 True 表示业务已经接手（例如作废这次下载、换票据重下），
        回调自己结束任务，不再按重试策略排队。
        和失败在同一个事务里执行。"""
        self._on_failure[kind] = hook

    def check_claim(self, kind: TaskKind, check: ClaimCheck) -> None:
        """登记派出前的最后核对：返回 False 时这个任务这次不派出，回调要自己改派或结束它，
        否则下次认领还会挑到它。"""
        self._checks[kind] = check

    def hold_back(self, kind: TaskKind, when: ColumnElement[bool]) -> None:
        """认领时跳过符合条件的任务，例如已暂停批次的采集任务。"""
        self._holds[kind].append(when)

    def admit(self, kind: TaskKind, gate: Gate) -> None:
        """登记某类任务的准入规则，每次认领这类任务前先问它。"""
        self._gates[kind] = gate

    def claimable(self, kind: TaskKind) -> list[ColumnElement[bool]]:
        """现在可以认领的这类任务（不含准入规则和指定节点的条件）。"""
        return [
            Task.kind == kind,
            Task.status == TaskStatus.PENDING,
            Task.next_eligible_at <= utcnow(),
            *(~held for held in self._holds[kind]),
        ]

    async def enqueue(
        self,
        session: AsyncSession,
        kind: TaskKind,
        payload: dict[str, Any],
        *,
        node_id: str | None = None,
        batch_id: UUID | None = None,
        creator_id: UUID | None = None,
        work_id: UUID | None = None,
    ) -> Task:
        now = utcnow()
        task = Task(
            kind=kind,
            payload=payload,
            created_at=now,
            next_eligible_at=now,
            node_id=node_id,
            batch_id=batch_id,
            creator_id=creator_id,
            work_id=work_id,
        )
        session.add(task)
        await notify(session, TOPIC)
        return task

    async def redo(
        self,
        session: AsyncSession,
        task_id: UUID,
        payload: dict[str, Any] | None = None,
    ) -> Task:
        """重做：开新一轮，尝试、失败和失联次数重新算；正在做的尝试撤销，以前各轮的尝试保留。
        内容不给就沿用。"""
        task = await session.get_one(Task, task_id, with_for_update=True)
        await self._revoke(session, [task])
        task.run += 1
        task.attempts = task.failures = task.expiries = 0
        task.status, task.next_eligible_at = TaskStatus.PENDING, utcnow()
        task.avoid, task.result, task.outputs = [], None, {}
        task.error = task.error_code = None
        if payload is not None:
            task.payload = payload
        await notify(session, TOPIC)
        return task

    async def cancel(self, session: AsyncSession, *conditions: ColumnElement[bool]) -> int:
        """取消符合条件、还没结束的任务；正在做的尝试标为撤销，节点在下一次心跳得知后停下。"""
        tasks = (
            await session.scalars(
                select(Task)
                .where(Task.status.in_(ACTIVE), *conditions)
                .order_by(Task.id)  # 按创建先后加锁，和“先上一步、后下一步”的回调一致
                .with_for_update()
            )
        ).all()
        await self._revoke(session, tasks)
        for task in tasks:
            task.status = TaskStatus.CANCELLED
        if tasks:
            await notify(session, TOPIC)
        return len(tasks)

    async def requeue(self, session: AsyncSession, *conditions: ColumnElement[bool]) -> int:
        """撤销符合条件、正在做的尝试，任务立即重新排队，不算失联。"""
        return await self._take_back(session, AttemptStatus.REVOKED, conditions, lost=False)

    async def claim(self, request: ClaimRequest) -> ClaimResponse:
        async with self._database.transaction() as session:
            node = await session.get(Node, request.node_id)
            if node is None or node.session_id != request.session_id or node.withdrawn_at:
                raise Conflict("节点会话已变，请先发心跳")
            claimed, waits = [], {}
            for kind, wanted in request.want.items():
                if wanted <= 0:
                    continue
                limit = wanted
                if gate := self._gates.get(kind):
                    answer = await gate(session, limit)
                    if isinstance(answer, ClaimWaitHint):
                        waits[kind] = answer
                        continue
                    limit = answer
                claimed += await self._claim_kind(session, node, kind, limit)
            if claimed:
                await notify(session, TOPIC)
        return ClaimResponse(tasks=claimed, waits=waits)

    async def renew(
        self, session: AsyncSession, node_id: str, session_id: UUID, attempt_ids: Sequence[UUID]
    ) -> list[UUID]:
        """给节点报上来的尝试续租，返回其中已经失效的。"""
        if not attempt_ids:
            return []
        renewed = set(
            await session.scalars(
                update(Attempt)
                .where(
                    Attempt.id.in_(attempt_ids),
                    Attempt.node_id == node_id,
                    Attempt.session_id == session_id,
                    Attempt.status == AttemptStatus.RUNNING,
                )
                .values(lease_expires_at=utcnow() + self._lease)
                .returning(Attempt.id)
            )
        )
        return [attempt_id for attempt_id in attempt_ids if attempt_id not in renewed]

    async def release_node(
        self, session: AsyncSession, node_id: str, *, keep: UUID | None = None, lost: bool
    ) -> int:
        """收回节点手上的尝试（节点重启时只收旧会话的），任务立即重新排队。
        节点崩溃重启算失联，正常退出不算。"""
        conditions = [Attempt.node_id == node_id]
        if keep is not None:
            conditions.append(Attempt.session_id != keep)
        return await self._take_back(session, AttemptStatus.EXPIRED, conditions, lost=lost)

    async def reap_expired(self) -> int:
        """回收租约到期的尝试；中枢刚启动的宽限期内不收，等节点心跳续上。"""
        if utcnow() < self._reap_after:
            return 0
        async with self._database.transaction() as session:
            return await self._take_back(
                session, AttemptStatus.EXPIRED, [Attempt.lease_expires_at < utcnow()], lost=True
            )

    async def request_uploads(self, attempt_id: UUID, request: UploadRequest) -> UploadResponse:
        """先确认尝试还有效再签发上传地址，免得失效的尝试白传一个大文件。"""
        async with self._database.transaction() as session:
            attempt = await self._running(session, attempt_id)
            task = await session.get_one(Task, attempt.task_id)
            if task.kind != TaskKind.DOWNLOAD or len(request.files) != 1:
                raise Unprocessable("只有下载任务可上传一个原始视频")
            node = await session.get_one(Node, attempt.node_id)
            upload = await self._objects.mint_upload(
                session, request.files[0], endpoint=node.caps["s3"]
            )
        return UploadResponse(uploads={RAW_VIDEO: upload})

    async def complete(self, attempt_id: UUID, request: CompleteRequest) -> None:
        """完成一次尝试；重复上报直接返回。"""
        async with self._database.transaction() as session:
            await self._complete(session, attempt_id, request)

    async def _complete(
        self, session: AsyncSession, attempt_id: UUID, request: CompleteRequest
    ) -> None:
        task, attempt = await self._lock(session, attempt_id)
        if attempt.status == AttemptStatus.COMPLETED:
            return
        if not _may_complete(task, attempt):
            raise Conflict("尝试已失效")
        if task.kind == TaskKind.DOWNLOAD:
            if len(request.outputs) != 1:
                raise Unprocessable("下载任务须上传一个原始视频")
            task.outputs = {RAW_VIDEO: await self._objects.confirm(session, request.outputs[0])}
        elif request.outputs:
            raise Unprocessable("只有下载任务可上传原始视频")
        attempt.status, attempt.ended_at = AttemptStatus.COMPLETED, utcnow()
        task.status, task.result, task.current_attempt_id = (
            TaskStatus.COMPLETED,
            request.result,
            None,
        )
        task.error = task.error_code = None
        if hook := self._on_complete.get(TaskKind(task.kind)):
            await hook(session, task)
        await notify(session, TOPIC)

    async def fail(self, attempt_id: UUID, request: FailRequest) -> None:
        async with self._database.transaction() as session:
            await self._fail(session, attempt_id, request)

    async def _fail(self, session: AsyncSession, attempt_id: UUID, request: FailRequest) -> None:
        """在调用方的事务里报一次尝试失败。"""
        task, attempt = await self._lock(session, attempt_id)
        if attempt.status != AttemptStatus.RUNNING:
            raise Conflict("尝试已失效")
        now = utcnow()
        attempt.status, attempt.ended_at = AttemptStatus.FAILED, now
        attempt.fail_class, attempt.error = request.fail_class, request.reason
        task.current_attempt_id, task.error, task.error_code = (
            None,
            request.reason,
            request.code,
        )
        task.expiries = 0  # 节点正常报了结果，失联不再算连续
        if request.avoid_line and request.avoid_line not in task.avoid:
            task.avoid = [*task.avoid, request.avoid_line]
        if request.fail_class == FailClass.RETRY:
            task.failures += 1
        if (hook := self._on_failure.get(TaskKind(task.kind))) and await hook(
            session, task, attempt, request
        ):
            await notify(session, TOPIC)
            return
        delay = _policy(task).delay(request, task.failures)
        if delay is None:
            await self.give_up(session, task)
        else:
            task.status, task.next_eligible_at = (
                TaskStatus.PENDING,
                now + timedelta(seconds=delay),
            )
        await notify(session, TOPIC)

    async def _claim_kind(
        self, session: AsyncSession, node: Node, kind: TaskKind, limit: int
    ) -> list[ClaimedTask]:
        tasks = await session.scalars(
            select(Task)
            .where(
                *self.claimable(kind),
                or_(Task.node_id.is_(None), Task.node_id == node.id),
            )
            .order_by(Task.deadline_at.asc().nulls_last(), Task.next_eligible_at, Task.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        claimed = []
        for task in tasks.all():
            if (check := self._checks.get(kind)) and not await check(session, task):
                continue
            attempt = self._start(task, node.id, node.session_id, self._lease)
            session.add(attempt)
            claimed.append(
                ClaimedTask(
                    attempt_id=attempt.id,
                    task_id=task.id,
                    kind=kind,
                    run=task.run,
                    attempt_no=attempt.attempt_no,
                    lease_expires_at=attempt.lease_expires_at,
                    payload=task.payload,
                    avoid=task.avoid,
                )
            )
        return claimed

    def _start(self, task: Task, holder: str, holder_session: UUID, lease: timedelta) -> Attempt:
        """开一次新尝试，任务转为进行中。"""
        now = utcnow()
        task.attempts += 1
        attempt = Attempt(
            task_id=task.id,
            run=task.run,
            attempt_no=task.attempts,
            node_id=holder,
            session_id=holder_session,
            claimed_at=now,
            lease_expires_at=now + lease,
        )
        task.status, task.current_attempt_id = TaskStatus.RUNNING, attempt.id
        return attempt

    async def _take_back(
        self,
        session: AsyncSession,
        status: AttemptStatus,
        conditions: Sequence[ColumnElement[bool]],
        *,
        lost: bool,
    ) -> int:
        """收回正在做的尝试，任务重新排队；失联次数到顶的任务结束，免得反复弄崩节点。"""
        result = await session.execute(
            select(Task, Attempt)
            .join(Attempt, Attempt.id == Task.current_attempt_id)
            .where(Attempt.status == AttemptStatus.RUNNING, *conditions)
            .with_for_update(of=Task, skip_locked=True)
        )
        rows = result.all()
        now = utcnow()
        for task, attempt in rows:
            attempt.status, attempt.ended_at = status, now
            task.current_attempt_id = None
        for task, _ in rows:
            if lost:
                task.expiries += 1
            if task.expiries >= _policy(task).max_lost:
                task.error, task.error_code = (
                    f"连续 {task.expiries} 次做到一半就和节点失联（租约到期或节点崩溃重启），"
                    "可能是这个任务让节点崩溃",
                    LOST,
                )
                await self.give_up(session, task)
            else:
                task.status, task.next_eligible_at = TaskStatus.PENDING, now
        if rows:
            await notify(session, TOPIC)
        return len(rows)

    async def give_up(self, session: AsyncSession, task: Task) -> None:
        """任务不再重试，记为失败（调用方已锁住任务、写好失败原因），照常执行失败回调。"""
        await self._revoke(session, [task])
        task.status = TaskStatus.FAILED
        if hook := self._on_fail.get(TaskKind(task.kind)):
            await hook(session, task)
        await notify(session, TOPIC)

    async def _revoke(self, session: AsyncSession, tasks: Sequence[Task]) -> None:
        """撤销这些任务正在做的尝试（调用方已锁住任务）。"""
        running = [(task, task.current_attempt_id) for task in tasks if task.current_attempt_id]
        if running:
            await session.execute(
                update(Attempt)
                .where(
                    Attempt.id.in_([attempt_id for _, attempt_id in running]),
                    Attempt.status == AttemptStatus.RUNNING,
                )
                .values(status=AttemptStatus.REVOKED, ended_at=utcnow())
            )
        for task in tasks:
            task.current_attempt_id = None

    async def _running(self, session: AsyncSession, attempt_id: UUID) -> Attempt:
        attempt = await session.get(Attempt, attempt_id)
        if attempt is None:
            raise NotFound("没有这次尝试")
        if attempt.status != AttemptStatus.RUNNING:
            raise Conflict("尝试已失效")
        return attempt

    async def _lock(self, session: AsyncSession, attempt_id: UUID) -> tuple[Task, Attempt]:
        """按先任务、后尝试的顺序锁住一次尝试和它的任务。"""
        attempt = await session.get(Attempt, attempt_id)
        if attempt is None:
            raise NotFound("没有这次尝试")
        task = await session.get_one(Task, attempt.task_id, with_for_update=True)
        await session.refresh(attempt, with_for_update=True)
        return task, attempt


def _policy(task: Task) -> RetryPolicy:
    return POLICIES.get(TaskKind(task.kind), DEFAULT_POLICY)


def _may_complete(task: Task, attempt: Attempt) -> bool:
    """当前尝试可以完成。租约到期被收回、但之后还没有新尝试认领的，也接受迟到的完成，
    免得中枢或网络中断一会儿就得重新下载。"""
    if attempt.status == AttemptStatus.RUNNING:
        return True
    return (
        attempt.status == AttemptStatus.EXPIRED
        and task.status == TaskStatus.PENDING
        and task.run == attempt.run
        and task.attempts == attempt.attempt_no
    )
