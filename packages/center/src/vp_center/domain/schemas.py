"""页面接口的请求和响应模型。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import AliasChoices, Base64Bytes, BaseModel, ConfigDict, Field


class View(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class BatchView(View):
    id: UUID
    name: str
    source: str
    status: str
    max_works: int
    cutoff: datetime | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    callback_url: str | None


class CreatorInput(BaseModel):
    """名单中的一位达人：和 Excel 名单的一行对应。"""

    model_config = ConfigDict(use_attribute_docstrings=True)

    name: str | None = None
    """达人名称原文，导出时原样写回；不填就用 handle。"""
    handle: str | None = Field(default=None, validation_alias=AliasChoices("handle", "link"))
    """账号、@账号或主页链接，也可以写作 link；不填就从 name 识别。"""
    oecuid: str | None = Field(default=None, max_length=64)
    qr: Base64Bytes | None = None
    """二维码图片（base64），导出时放回“二维码”列。"""


class CreateBatchJson(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    name: str = Field(min_length=1, max_length=128)
    creators: list[CreatorInput | str] = Field(min_length=1)
    """按名单顺序；字符串和粘贴的一行一样，是账号、@账号或主页链接。"""
    start: bool = False
    """建好就开始。"""
    callback_url: str | None = None
    """批次完成或取消时向这个地址 POST 一条 JSON 通知。"""


class BatchRow(BatchView):
    creators: dict[str, int]
    """每种状态的达人数。"""
    works: dict[str, int]
    """每种状态的作品数。"""


class BatchPage(BaseModel):
    items: list[BatchRow]
    total: int


class Affected(BaseModel):
    count: int


class PreviewRow(BaseModel):
    row: int | None
    name: str
    handle: str | None
    oecuid: str | None
    has_qr: bool


class RosterPreview(BaseModel):
    source: str
    total: int
    valid: int
    """能识别出账号的达人数。"""
    rows: list[PreviewRow]


class WorkView(View):
    id: UUID
    batch_id: UUID
    creator_id: UUID
    position: int
    platform_id: str
    url: str
    kind: str
    status: str
    published_at: datetime | None
    description: str
    topics: list[str]
    error: str | None
    error_code: str | None
    raw_sha256: str | None
    duration_seconds: float | None
    raw_size: int | None
    updated_at: datetime


class CreatorView(View):
    id: UUID
    batch_id: UUID
    position: int
    row: int | None
    name: str
    handle: str | None
    oecuid: str | None
    status: str
    note: str | None
    crawl_conclusion: str | None
    crawled_at: datetime | None
    platform_user_id: str | None
    nickname: str | None
    profile_url: str | None
    updated_at: datetime


class CreatorRow(CreatorView):
    works: list[WorkView]


class CreatorPage(BaseModel):
    items: list[CreatorRow]
    total: int


class AttemptView(View):
    id: UUID
    run: int
    attempt_no: int
    node_id: str
    status: str
    claimed_at: datetime
    ended_at: datetime | None
    fail_class: str | None
    error: str | None


class TaskView(View):
    id: UUID
    kind: str
    status: str
    run: int
    attempts: int
    failures: int
    created_at: datetime
    error: str | None
    error_code: str | None
    result: dict[str, Any] | None


class TimelineItem(BaseModel):
    """经过时间线上的一项：一次尝试，或一条事件。"""

    at: datetime
    kind: str
    """尝试所属的任务类型，或事件类型。"""
    task_id: UUID | None
    attempt: AttemptView | None = None
    payload: dict[str, Any] | None = None
    """事件的内容。"""


class RawVideo(BaseModel):
    url: str
    size: int
    expires_at: datetime


class CreatorDetail(BaseModel):
    batch: BatchView
    creator: CreatorRow
    tasks: list[TaskView]
    """采集任务。"""
    timeline: list[TimelineItem]
    """采集的尝试和达人的事件，按时间先后。"""


class WorkDetail(BaseModel):
    work: WorkView
    creator: CreatorView
    tasks: list[TaskView]
    """下载与取链任务的当前状态和结果。"""
    timeline: list[TimelineItem]
    """各任务的尝试和作品的事件，按时间先后。"""
    raw: RawVideo | None
    """还在保留期内的原始视频，经中枢读取。"""
