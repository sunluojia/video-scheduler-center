"""节点内核：心跳、认领、执行尝试、上报结果，以及角色的常驻后台。节点只发请求，不开端口。

心跳上行报告在做的尝试、借着的线路、进度和常驻后台的实时情况，下行拿到设置、要停下的尝试和指令；
认领按“设置的并发减去在做的”向中枢要任务；每个尝试单独跑，做完上报完成或失败。
"""

import asyncio
import contextlib
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any
from uuid import UUID, uuid4

import httpx
import structlog
from tenacity import AsyncRetrying, retry_if_exception, retry_if_exception_type, wait_fixed

from vp_contract import (
    PROTOCOL_VERSION,
    ClaimedTask,
    ClaimRequest,
    CompleteRequest,
    FailClass,
    FailRequest,
    HeartbeatRequest,
    NodeCapabilities,
    NodeCommand,
    TaskKind,
)
from vp_worker.client import CenterClient, StaleAttempt, transient, warn_retry
from vp_worker.job import Job, RoleHandlers, TaskFailure
from vp_worker.lines import Lines
from vp_worker.settings import WorkerSettings

log = structlog.stdlib.get_logger(__name__)

VERSION = version("vp-worker")
RETRY_SECONDS = 5
"""登记失败、上报失败后多久再试。"""


@dataclass
class Running:
    job: Job
    handling: asyncio.Task[dict[str, Any]]
    """处理函数；被中枢撤销时取消它。"""


class WorkerApp:
    def __init__(
        self, settings: WorkerSettings, center: CenterClient, handlers: RoleHandlers
    ) -> None:
        self._settings = settings
        self._center = center
        self._handlers = handlers
        self.session_id = uuid4()
        self.lines = Lines(center)
        self._running: dict[UUID, Running] = {}
        self._slots: dict[TaskKind, int] = {}
        self._paused: dict[TaskKind, float] = {}
        """中枢让暂缓认领的任务类型，到这个时刻（monotonic）为止。"""
        self._acked: set[UUID] = set()
        self._stopping = asyncio.Event()
        self._group = asyncio.TaskGroup()
        self._services: list[asyncio.Task[None]] = []

    async def run(self) -> None:
        """先登记，再一直心跳和认领，直到 stop() 或被取消；
        退出前关掉角色的资源，向中枢撤下本节点。"""
        await self._register()
        try:
            async with self._group:
                self._group.create_task(self._heartbeat_loop())
                self._group.create_task(self._claim_loop())
                if not self._stopping.is_set():  # 登记期间就被要求停止时不再启动
                    self._services = [
                        self._group.create_task(service.run(self.lines))
                        for service in self._handlers.services
                    ]
        finally:
            for close in self._handlers.closers:
                await close()
            with contextlib.suppress(httpx.HTTPError):
                await self._center.withdraw()
            await self._center.aclose()

    def stop(self) -> None:
        """停止认领，停下在做的尝试和常驻后台；中枢会在节点撤下时把尝试重新排队。"""
        self._stopping.set()
        for running in self._running.values():
            running.handling.cancel()
        for service in self._services:
            service.cancel()

    async def _register(self) -> None:
        async for attempt in AsyncRetrying(
            retry=retry_if_exception_type(httpx.HTTPError),
            wait=wait_fixed(RETRY_SECONDS),
            before_sleep=warn_retry("向中枢登记失败，稍后重试"),
        ):
            with attempt:
                await self._beat()

    async def _heartbeat_loop(self) -> None:
        while await self._pause(self._settings.heartbeat_seconds):
            try:
                await self._beat()
            except httpx.HTTPError as error:
                log.warning("心跳失败，稍后重试", error=error)

    async def _beat(self) -> None:
        acked = set(self._acked)
        reply = await self._center.heartbeat(
            HeartbeatRequest(
                protocol=PROTOCOL_VERSION,
                session_id=self.session_id,
                version=VERSION,
                roles=self._settings.roles,
                caps=NodeCapabilities(s3=self._settings.s3_endpoint),
                attempts=list(self._running),
                leases=list(self.lines.held),
                acked=list(acked),
                snapshot=self._snapshot(),
            )
        )
        self._acked -= acked
        self._slots = reply.settings.slots
        for service in self._handlers.services:
            service.configure(reply.settings)
        for attempt_id in reply.revoked:
            if running := self._running.get(attempt_id):
                log.info("中枢撤销了尝试，停下", attempt_id=str(attempt_id))
                running.handling.cancel()
        for command in reply.commands:
            await self._apply(command)

    def _snapshot(self) -> dict[str, Any]:
        snapshot: dict[str, Any] = {
            "progress": {
                str(attempt_id): running.job.progress
                for attempt_id, running in self._running.items()
            }
        }
        for service in self._handlers.services:
            snapshot |= service.snapshot()
        return snapshot

    async def _apply(self, command: NodeCommand) -> None:
        """处理一条指令，处理过就确认（出错也确认，免得反复重发）。"""
        if command.id in self._acked:
            return
        if handler := self._handlers.commands.get(command.type):
            try:
                await handler(command.payload)
            except Exception:
                log.exception("处理指令出错", command=command.type)
        else:
            log.warning("本节点没有开处理这类指令的角色，忽略", command=command.type)
        self._acked.add(command.id)

    async def _claim_loop(self) -> None:
        while await self._pause(self._settings.poll_seconds):
            if want := self._want():
                try:
                    reply = await self._center.claim(
                        ClaimRequest(
                            node_id=self._center.node_id, session_id=self.session_id, want=want
                        )
                    )
                except (httpx.HTTPError, StaleAttempt) as error:
                    log.warning("认领失败，稍后重试", error=error)
                    continue
                for task in reply.tasks:
                    self._start(task)
                now = asyncio.get_running_loop().time()
                for kind, hint in reply.waits.items():
                    self._paused[kind] = now + hint.retry_after

    def _want(self) -> dict[TaskKind, int]:
        """每类任务还能再接几个；被中枢要求暂缓的先不要。"""
        now = asyncio.get_running_loop().time()
        busy = [running.job.task.kind for running in self._running.values()]
        want = {
            kind: self._slots.get(kind, 0) - busy.count(kind)
            for kind in self._handlers.tasks
            if self._paused.get(kind, 0) <= now
        }
        return {kind: free for kind, free in want.items() if free > 0}

    async def _pause(self, seconds: float) -> bool:
        """等一会儿；节点正在停止时立即返回 False。"""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stopping.wait(), seconds)
        return not self._stopping.is_set()

    def _start(self, task: ClaimedTask) -> None:
        work_dir = self._settings.work_dir / str(task.attempt_id)
        work_dir.mkdir(parents=True, exist_ok=True)
        job = Job(task=task, center=self._center, lines=self.lines, work_dir=work_dir)
        # 处理和上报都在新任务里跑，各自复制一份日志上下文：其间的日志都带上这次尝试。
        with structlog.contextvars.bound_contextvars(
            attempt_id=str(task.attempt_id), kind=task.kind
        ):
            handling = asyncio.create_task(self._handlers.tasks[task.kind](job))
            self._running[task.attempt_id] = Running(job, handling)
            self._group.create_task(self._finish(job, handling))

    async def _finish(self, job: Job, handling: asyncio.Task[dict[str, Any]]) -> None:
        """等处理函数结束再上报。被撤销的不报；上报期间收到撤销也照常报完。"""
        try:
            await asyncio.wait([handling])
            if handling.cancelled():
                log.info("尝试已停下")
            else:
                await self._report(job, handling)
        finally:
            handling.cancel()
            del self._running[job.task.attempt_id]
            shutil.rmtree(job.work_dir, ignore_errors=True)

    async def _report(self, job: Job, handling: asyncio.Task[dict[str, Any]]) -> None:
        attempt_id = job.task.attempt_id
        error = handling.exception()
        if isinstance(error, StaleAttempt):
            log.info("尝试已失效，放弃")
        elif error is None:
            body = CompleteRequest(
                result=handling.result(),
                outputs=job.outputs,
            )
            if await self._deliver(self._center.complete, attempt_id, body):
                for after in job.after_complete:
                    try:
                        await after()
                    except Exception:
                        log.warning("完成以后的收尾出错", exc_info=True)
        else:
            if not isinstance(error, TaskFailure):
                log.error("尝试出错", exc_info=error)
            await self._deliver(self._center.fail, attempt_id, _fail_request(error))

    async def _deliver[Body](
        self, send: Callable[[UUID, Body], Awaitable[None]], attempt_id: UUID, body: Body
    ) -> bool:
        """上报结果，返回中枢收下没有。连不上中枢就一直重试（结果可能花了钱）；
        尝试失效或请求被拒就放弃。"""
        try:
            async for attempt in AsyncRetrying(
                retry=retry_if_exception(transient),
                wait=wait_fixed(RETRY_SECONDS),
                before_sleep=warn_retry("上报结果失败，稍后重试"),
            ):
                with attempt:
                    await send(attempt_id, body)
        except StaleAttempt:
            log.info("尝试已失效，结果作废")
            return False
        except httpx.HTTPStatusError as error:
            log.error("中枢拒收结果", detail=error.response.text)
            return False
        return True


def _fail_request(error: BaseException) -> FailRequest:
    if isinstance(error, TaskFailure):
        return error.request
    return FailRequest(fail_class=FailClass.RETRY, reason=f"{type(error).__name__}: {error}")
