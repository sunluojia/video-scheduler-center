"""集群页接口的请求和响应模型。页面分三栏：总览、节点、身份；侧栏的待处理事项全站通用。

节点的实时情况（进度、身份池）来自心跳快照，只在中枢内存里；节点离线后仍显示它最后报来的样子。
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field

from vp_center.domain.schemas import View
from vp_contract import (
    CommandType,
    IdentityState,
    IdentityStatus,
    JsonObject,
    NodeSettings,
    Role,
    TaskKind,
)


class PoolCounts(BaseModel):
    """身份池的概况：目标数、预热并发和各状态的身份数。"""

    target: int = 0
    warm_slots: int = 0
    counts: dict[IdentityState, int] = Field(default_factory=dict)


class NodeView(BaseModel):
    id: str
    online: bool
    """最近一次心跳没超时，而且没有正常退出。"""
    roles: list[Role]
    version: str
    s3: str
    """节点访问对象存储用的端点名。"""
    """本机配了哪些 AI 密钥（只有环境变量名）。"""
    registered_at: datetime
    last_seen_at: datetime
    heartbeat_age: float
    """离最近一次心跳过了几秒。"""
    withdrawn_at: datetime | None
    running: dict[TaskKind, int]
    """正在做的尝试，按任务类型。"""
    settings: NodeSettings
    """生效的设置：页面上设过的，加上没设的默认值。"""
    identities: PoolCounts | None = None
    """开了 crawl 角色的节点报来的身份池概况。"""


class CommandView(View):
    id: UUID
    node_id: str
    type: CommandType
    payload: JsonObject
    created_at: datetime
    acked_at: datetime | None


class NodeDetail(NodeView):
    overrides: NodeSettings
    """页面上单独设过的；没设的项用默认值。"""
    snapshot: JsonObject
    """最近一次心跳带的实时快照。"""
    commands: list[CommandView]
    """还没确认的指令。"""


type Slots = Annotated[int, Field(ge=0, le=64)]


class SettingsPatch(BaseModel):
    """只改提交了的项，不用重启节点，下一次心跳就生效。slots 里某类写 null 表示回到默认；
    identity_target、warm_slots 写 null 同样回到默认。"""

    slots: dict[TaskKind, Slots | None] = Field(default_factory=dict)
    identity_target: int | None = Field(default=None, ge=0, le=200)
    """这台节点要保持几个可用身份。"""
    warm_slots: int | None = Field(default=None, ge=0, le=16)
    """同时预热几个身份。"""


class IdentityRow(IdentityStatus):
    node_id: str
    online: bool


class IdentityNode(PoolCounts):
    node_id: str
    online: bool


class IdentityBoard(BaseModel):
    nodes: list[IdentityNode]
    items: list[IdentityRow]


class QueueCounts(BaseModel):
    pending: int = 0
    running: int = 0


class NodeCounts(BaseModel):
    online: int = 0
    offline: int = 0


class StorageEndpoint(BaseModel):
    name: str
    nodes: list[str]
    """在线节点里用这个端点的。"""


class AttentionKind(StrEnum):
    PROXY_AUTH_FAILED = "proxy_auth_failed"
    PROXY_UNREACHABLE = "proxy_unreachable"
    NODE_LOST = "node_lost"
    NODE_PINNED = "node_pinned"
    IDENTITY_SHORT = "identity_short"


class AttentionItem(BaseModel):
    """一件需要人处理的事。"""

    kind: AttentionKind
    title: str
    count: int
    page: str
    """去哪个页面处理：proxies 或 cluster。"""
    subjects: list[str] = Field(default_factory=list)
    """涉及的节点。"""


class ClusterOverview(BaseModel):
    queues: dict[TaskKind, QueueCounts]
    """还没结束的任务，按类型。"""
    nodes: NodeCounts
    identities: PoolCounts
    """在线 crawl 节点的身份池合计。"""
    storage: list[StorageEndpoint]
    attention: list[AttentionItem]
