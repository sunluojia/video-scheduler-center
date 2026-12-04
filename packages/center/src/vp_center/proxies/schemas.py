"""代理页接口的请求和响应模型。页面分两栏：代理池（文件夹和代理）、路由（规则和线路）。

凭据只在借出线路和测试时发给节点；页面接口不返回密码，只说有没有设。
"""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from vp_center.domain.schemas import View
from vp_center.proxies.tables import LineState, ProxyKind, ProxyProtocol, RuleKind
from vp_contract import LineUse

type NodeId = Annotated[str, Field(max_length=128, pattern=r"^[\w.-]+$")]


class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    parent_id: UUID | None = None


class FolderPatch(BaseModel):
    """只改提交了的字段：parent_id 为空表示移到最上层；position 是在同一层里的序号，从 0 起。"""

    name: str | None = Field(default=None, min_length=1, max_length=64)
    parent_id: UUID | None = None
    position: int | None = Field(default=None, ge=0)


class FolderView(View):
    id: UUID
    name: str
    parent_id: UUID | None
    position: int
    proxies: int = 0
    """直接放在这个文件夹里的代理数。"""


class ProxyIn(BaseModel):
    kind: ProxyKind = ProxyKind.PROXY
    protocol: ProxyProtocol = ProxyProtocol.AUTO
    host: str | None = Field(default=None, min_length=1, max_length=255)
    port: int = Field(gt=0, lt=65536)
    username: str | None = Field(default=None, max_length=255)
    password: str | None = None
    name: str = Field(default="", max_length=128)
    dynamic: bool = False
    refresh_url: str | None = None
    folder_id: UUID | None = None
    node_id: NodeId | None = None
    """只给这台节点用；本机端口必填。"""
    max_leases: int | None = Field(default=None, ge=1, le=64)
    enabled: bool = True

    @model_validator(mode="after")
    def _address(self) -> Self:
        if self.kind == ProxyKind.LOCAL_PORT:
            if self.node_id is None or self.host is not None:
                raise ValueError("本机端口要绑定节点，不写主机")
        elif self.host is None:
            raise ValueError("代理要写主机")
        return self


class ProxyPatch(BaseModel):
    """只改提交了的字段；地址、协议或凭据改了要重新测试，通过之前不分配。"""

    protocol: ProxyProtocol | None = None
    host: str | None = Field(default=None, min_length=1, max_length=255)
    port: int | None = Field(default=None, gt=0, lt=65536)
    username: str | None = Field(default=None, max_length=255)
    password: str | None = None
    name: str | None = Field(default=None, max_length=128)
    dynamic: bool | None = None
    refresh_url: str | None = None
    folder_id: UUID | None = None
    node_id: NodeId | None = None
    max_leases: int | None = Field(default=None, ge=1, le=64)
    enabled: bool | None = None


class ProxyView(View):
    id: UUID
    kind: str
    protocol: str
    host: str | None
    port: int
    username: str | None
    has_password: bool
    name: str
    label: str
    dynamic: bool
    refresh_url: str | None
    folder_id: UUID | None
    node_id: str | None
    max_leases: int | None
    enabled: bool
    status: str
    error: str | None
    exit_ip: str | None
    line: str | None
    latency_ms: int | None
    tested_at: datetime | None
    tested_by: str | None
    testing: bool
    single_mbps: float | None
    parallel_mbps: float | None
    speed_tested_at: datetime | None
    speed_error: str | None
    measuring: bool
    created_at: datetime
    in_use: int = 0
    """集群里正借着它的租约数。"""


class ProxyPage(BaseModel):
    items: list[ProxyView]
    total: int


class ImportIn(BaseModel):
    text: str = Field(min_length=1, description="每行一个代理")
    folder_id: UUID | None = None
    node_id: NodeId | None = None
    preview: bool = False
    """只识别、不导入。"""


class ImportRow(BaseModel):
    line: int
    """第几行，从 1 起。"""
    result: Literal["new", "duplicate", "invalid"]
    reason: str | None = None
    protocol: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    has_password: bool = False


class ImportResult(BaseModel):
    rows: list[ImportRow]
    created: int


class ProxyAction(BaseModel):
    """对勾选的代理批量操作：启用、停用、移到文件夹（folder_id 为空是移出）、删除、测试、测速。
    测试和测速可以指定从哪台节点做；绑定了节点的代理只从那台做。"""

    action: Literal["enable", "disable", "move", "delete", "test", "speed"]
    ids: list[UUID] = Field(min_length=1, max_length=1000)
    folder_id: UUID | None = None
    node_id: NodeId | None = None


class RuleIn(BaseModel):
    use: LineUse
    kind: RuleKind
    node_id: NodeId | None = None
    """只对这台节点生效；为空对全部节点。节点在一个用途上有自己的规则时只用自己的。"""
    folder_id: UUID | None = None
    proxy_id: UUID | None = None
    priority: int = Field(default=0, description="数小的先用；同一级都满了或在冷却才用下一级")
    weight: int = Field(default=1, ge=1, le=1000, description="同一级里按权重抽")
    enabled: bool = True

    @model_validator(mode="after")
    def _target(self) -> Self:
        if (self.kind == RuleKind.FOLDER) != (self.folder_id is not None):
            raise ValueError("文件夹规则要选文件夹，其他规则不选")
        if (self.kind == RuleKind.PROXY) != (self.proxy_id is not None):
            raise ValueError("单个代理的规则要选代理，其他规则不选")
        return self


class RuleView(RuleIn, View):
    id: UUID
    created_at: datetime
    target: str = ""
    """规则指向哪里，给页面显示：直连、整个代理池、文件夹名或代理名。"""


class LineProxy(BaseModel):
    id: UUID
    label: str


class HourCell(BaseModel):
    at: datetime
    """整点。"""
    normal: int
    failed: int
    """疑似被封、限流、连不上、超时等。"""


class LineTelemetry(BaseModel):
    """线路的自适应调度状态：挑线路用的成功率、采集用时、下载速度和节奏间隔。"""

    success_rate: float
    """成功 ÷（成功 + 失败）：新线路从三分之二起，旧表现慢慢淡出。"""
    ewma_latency_ms: float | None
    """采集的平均用时（毫秒）；下载用时取决于视频大小，不记。"""
    baseline_latency_ms: float | None
    """采集健康时的用时底线；平均用时涨到它的两倍就开始放慢。"""
    ewma_bps: float | None
    """下载的平均速度（字节每秒），只按 2 MiB 以上的视频算；采集不记。"""
    pacing_ms: int
    """两次借出之间至少隔多久（毫秒）；0 表示不限。"""
    next_available_at: datetime | None
    """按节奏间隔，下一次最早能借出的时间。"""


class LineView(LineTelemetry):
    """一条线路在一个用途上的健康状况，附最近每小时的表现（热力图）。"""

    use: str
    key: str
    state: LineState
    score: float
    allowed: float | None
    """AIMD 调整后的同时借出上限；为空表示满额。"""
    backoff: int
    cooldown_until: datetime | None
    throttled_until: datetime | None
    reason: str | None
    in_use: int
    proxies: list[LineProxy]
    """在这条线路上的代理；直连没有。"""
    hours: list[HourCell]


class LineEvent(View):
    """一次借线路的经过。"""

    id: UUID
    use: str
    line: str
    node_id: str
    proxy_id: UUID | None
    attempt_id: UUID | None
    probe: bool
    acquired_at: datetime
    released_at: datetime | None
    outcome: str | None
    detail: str | None
    listing_result: str | None
    latency_ms: int | None
    """从借到到归还用了多久（毫秒）。"""
    bytes_transferred: int | None
    """下载正常时拉到的视频字节数。"""
