"""节点和中枢之间的 HTTP 接口模型。所有请求都由节点发起，节点不开任何端口。"""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from vp_contract.enums import (
    CommandType,
    FailClass,
    IdentityState,
    LineUse,
    ListingResult,
    Outcome,
    Role,
    TaskKind,
    TicketSignal,
)

type JsonObject = dict[str, Any]

SHA256 = r"^[0-9a-f]{64}$"


class MediaTicket(BaseModel):
    """媒体票据：采集时顺带拿到的视频直链，加上取链身份的凭据。
    下载节点凭它直接拉流，不需要浏览器、身份池和采集线路。"""

    urls: list[str] = Field(min_length=1)
    user_agent: str
    tt_chain_token: str
    identity_id: str
    node_id: str
    """取链的节点；票据被拒时把反馈发回这台节点。"""
    expires_at: datetime


class ArtifactOutput(BaseModel):
    """已上传的产出文件，完成时报给中枢核对。"""

    name: str
    size: int = Field(ge=0)
    sha256: str = Field(pattern=SHA256)


class NodeCapabilities(BaseModel):
    s3: str = "default"
    """节点访问对象存储用的端点名，中枢按它签发地址。"""


class NodeCommand(BaseModel):
    """随心跳回复下发的指令；节点处理后在下一次心跳确认，没确认的会重发。"""

    id: UUID
    type: CommandType
    payload: JsonObject = Field(default_factory=dict)


class NodeSettings(BaseModel):
    """页面上给节点设的参数，随心跳下发，不用重启。"""

    slots: dict[TaskKind, int] = Field(default_factory=dict)
    """每类任务同时做几个。"""
    identity_target: int | None = None
    warm_slots: int | None = None


class IdentityStatus(BaseModel):
    """身份池里的一个身份；不含 Cookie 和 token。"""

    id: str
    state: IdentityState
    strikes: int = 0
    """连续失败次数：下载被拒、作品列表读空；成功一次清零。"""
    line: str | None = None
    """最近一次在哪条线路上预热。"""
    browser: str | None = None
    """预热用的 Chrome 主版本。"""
    warmed_at: datetime | None = None
    expires_at: datetime | None = None
    """token 按多久过期算。"""
    cooldown_until: datetime | None = None
    last_used_at: datetime | None = None
    retired_at: datetime | None = None
    retire_reason: str | None = None


class IdentityPoolStatus(BaseModel):
    """crawl 节点的身份池，随心跳快照的 identities 键上报，中枢只放在内存里。"""

    target: int
    """要保持的可用身份数。"""
    warm_slots: int
    counts: dict[IdentityState, int] = Field(default_factory=dict)
    items: list[IdentityStatus] = Field(default_factory=list)
    """在用的身份，加上最近退休的几个。"""


class HeartbeatRequest(BaseModel):
    protocol: int
    session_id: UUID
    """节点进程每次启动时生成；变了说明节点重启过，旧会话手上的尝试立即收回。"""
    version: str
    roles: list[Role]
    caps: NodeCapabilities = Field(default_factory=NodeCapabilities)
    attempts: list[UUID] = Field(default_factory=list)
    """正在做的尝试，随心跳续租。"""
    leases: list[UUID] = Field(default_factory=list)
    """正在用的线路，随心跳续期。"""
    acked: list[UUID] = Field(default_factory=list)
    """已经处理过的指令。"""
    snapshot: JsonObject = Field(default_factory=dict)
    """身份池、进度、流量等实时情况，中枢只放在内存里。"""


class HeartbeatResponse(BaseModel):
    settings: NodeSettings
    revoked: list[UUID] = Field(default_factory=list)
    """本次上报但已经失效的尝试，节点应停下。"""
    commands: list[NodeCommand] = Field(default_factory=list)


class ClaimRequest(BaseModel):
    node_id: str
    session_id: UUID
    want: dict[TaskKind, int]
    """每类任务还能再接几个。"""


class ClaimedTask(BaseModel):
    attempt_id: UUID
    task_id: UUID
    kind: TaskKind
    run: int
    attempt_no: int
    lease_expires_at: datetime
    payload: JsonObject = Field(default_factory=dict)
    avoid: list[str] = Field(default_factory=list)
    """之前出过问题的线路，借线路时避开。"""


class ClaimWaitHint(BaseModel):
    """中枢让节点暂缓：多久以后再来，以及原因。"""

    retry_after: float
    code: str
    reason: str


class ClaimResponse(BaseModel):
    tasks: list[ClaimedTask] = Field(default_factory=list)
    waits: dict[TaskKind, ClaimWaitHint] = Field(default_factory=dict)


class UploadFileSpec(BaseModel):
    name: str = Field(pattern=r"^[\w.-]+(/[\w.-]+)*$", max_length=256)
    """任务产出的文件名。"""
    size: int = Field(ge=0)
    sha256: str = Field(pattern=SHA256)
    content_type: str


class UploadRequest(BaseModel):
    files: list[UploadFileSpec] = Field(min_length=1)


class PresignedUpload(BaseModel):
    url: str
    headers: dict[str, str]
    """上传时必须原样带上的请求头：签名里包含了长度和类型。"""
    expires_at: datetime


class UploadResponse(BaseModel):
    uploads: dict[str, PresignedUpload]


class CompleteRequest(BaseModel):
    result: JsonObject = Field(default_factory=dict)
    outputs: list[ArtifactOutput] = Field(default_factory=list)


class FailRequest(BaseModel):
    fail_class: FailClass
    reason: str
    code: str | None = None
    retry_after: float | None = Field(default=None, ge=0, le=7 * 86400)
    """节点建议多久后再试，例如对方给的 Retry-After。"""
    avoid_line: str | None = None
    """出问题的线路，重试时避开。"""
    ticket: TicketSignal | None = None


class DirectRoute(BaseModel):
    kind: Literal["direct"] = "direct"


class ProxyRoute(BaseModel):
    """经代理连接；本机端口（例如 VPN 客户端开的端口）没有主机，也不写协议。"""

    kind: Literal["proxy", "local_port"]
    protocol: Literal["auto", "http", "https", "socks5", "ssh"] = "auto"
    host: str | None = None
    port: int = Field(gt=0, lt=65536)
    username: str | None = None
    password: str | None = None
    dynamic: bool = False
    """动态出口：每次连接可能换 IP。"""


type LineRoute = Annotated[DirectRoute | ProxyRoute, Field(discriminator="kind")]


class LeaseRequest(BaseModel):
    node_id: str
    use: LineUse
    attempt_id: UUID | None = None
    avoid: list[str] = Field(default_factory=list)
    warm_bootstrap: bool = False


class LeaseGrant(BaseModel):
    id: UUID
    line: str
    """线路标识；出问题后放进 avoid，重试时避开。"""
    route: LineRoute


type LeaseResponse = LeaseGrant | ClaimWaitHint
"""借到线路，或者让节点过一会儿再来。"""


class ReleaseRequest(BaseModel):
    outcome: Outcome
    detail: str | None = None
    retry_after: float | None = None
    listing_result: ListingResult | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    """从借到线路到归还用了多久；采集的用时判断线路快慢和拥塞，下载的用时和字节数算速度。"""
    bytes_transferred: int | None = Field(default=None, ge=0)
    """下载正常时拉到的视频字节数。"""


class ProxyProbe(BaseModel):
    """proxy.test 任务：经代理请求回显地址，看通不通、出口 IP 是什么。"""

    route: ProxyRoute
    echo_url: str
    refresh_url: str | None = None
    """动态代理换出口的地址，测之前先请求一次。"""


class ProxyProbeResult(BaseModel):
    result: Literal["ok", "unreachable", "auth_failed", "echo_failed"]
    protocol: str | None = None
    exit_ip: str | None = None
    latency_ms: int | None = None
    error: str | None = None


class SpeedProbe(BaseModel):
    """proxy.speed 任务：经代理完整下载测速文件，先单路一次，再多路同时下载。"""

    route: ProxyRoute
    url: str
    size: int = Field(gt=0)
    streams: int = Field(ge=1, le=16)


class SpeedProbeResult(BaseModel):
    single_mbps: float | None = None
    parallel_mbps: float | None = None
    error: str | None = None
