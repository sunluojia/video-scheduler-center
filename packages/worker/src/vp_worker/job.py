"""处理函数看到的一切：一次尝试（Job）、三类失败，以及角色提供的处理函数表和常驻后台。

处理函数收到 Job，做完返回结果字典；没做成就抛 TaskWait、TaskRetry 或 TaskGone，
由节点内核转成失败上报，重试策略归中枢管。
"""

from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from vp_contract import (
    RAW_VIDEO,
    ArtifactOutput,
    ClaimedTask,
    CommandType,
    FailClass,
    FailRequest,
    NodeSettings,
    TaskKind,
    TicketSignal,
    UploadFileSpec,
    UploadRequest,
)
from vp_worker.client import CenterClient

if TYPE_CHECKING:
    from vp_worker.lines import Lines

type Handler = Callable[[Job], Coroutine[Any, Any, dict[str, Any]]]
type CommandHandler = Callable[[dict[str, Any]], Awaitable[None]]


class TaskFailure(Exception):
    fail_class: ClassVar[FailClass]

    def __init__(
        self,
        reason: str,
        *,
        retry_after: float | None = None,
        code: str | None = None,
        avoid_line: str | None = None,
        ticket: TicketSignal | None = None,
    ) -> None:
        super().__init__(reason)
        self.request = FailRequest(
            fail_class=self.fail_class,
            reason=reason,
            code=code,
            retry_after=retry_after,
            avoid_line=avoid_line,
            ticket=ticket,
        )


class TaskWait(TaskFailure):
    """环境问题：申请不到线路、没有可用身份、磁盘满……过一会儿再试，不算尝试次数。"""

    fail_class = FailClass.WAIT


class TaskRetry(TaskFailure):
    """这次没做成：算一次尝试，稍后避开出问题的线路再试。"""

    fail_class = FailClass.RETRY


class TaskGone(TaskFailure):
    """内容本身的结论，例如视频已删除或设为私密：再试也没用。"""

    fail_class = FailClass.GONE


class Service(Protocol):
    """角色常驻的后台部分（例如 crawl 的身份池）：随节点启停，随心跳收设置、报实时情况。"""

    def configure(self, settings: NodeSettings) -> None:
        """收到心跳回复里的设置；节点开始运行前就会收到第一次。"""
        ...

    def snapshot(self) -> dict[str, Any]:
        """并进心跳快照的实时情况。"""
        ...

    async def run(self, lines: Lines) -> None:
        """一直运行，直到节点停止时被取消。"""
        ...


@dataclass
class RoleHandlers:
    """一个或几个角色提供的处理函数（任务按类型，指令按类型）和常驻后台。"""

    tasks: dict[TaskKind, Handler] = field(default_factory=dict)
    commands: dict[CommandType, CommandHandler] = field(default_factory=dict)
    services: list[Service] = field(default_factory=list)
    closers: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    """节点停止时要关的资源（例如 download 的连接池），尝试和常驻后台都停下后依次关掉。"""

    def merge(self, other: RoleHandlers) -> None:
        self.tasks |= other.tasks
        self.commands |= other.commands
        self.services += other.services
        self.closers += other.closers


@dataclass
class Job:
    """一次尝试：任务内容、产出和线路。"""

    task: ClaimedTask
    center: CenterClient
    lines: Lines
    work_dir: Path
    outputs: list[ArtifactOutput] = field(default_factory=list)
    """已上传的产出，完成时一并上报。"""
    progress: dict[str, Any] = field(default_factory=dict)
    """处理函数随时更新的进度，随心跳报给中枢。"""
    after_complete: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    """中枢收下完成结果以后才做的收尾；出错只记警告。"""

    @property
    def payload(self) -> dict[str, Any]:
        return self.task.payload

    async def upload_raw(self, path: Path, sha256: str) -> None:
        """申请上传地址、上传原始视频，再登记实际产出。"""
        size = path.stat().st_size
        spec = UploadFileSpec(name=RAW_VIDEO, size=size, sha256=sha256, content_type="video/mp4")
        grant = await self.center.request_uploads(self.task.attempt_id, UploadRequest(files=[spec]))
        await self.center.put_file(grant.uploads[RAW_VIDEO], path)
        self.outputs.append(ArtifactOutput(name=RAW_VIDEO, size=size, sha256=sha256))
