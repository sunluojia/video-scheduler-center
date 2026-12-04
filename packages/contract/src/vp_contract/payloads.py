"""各类任务的内容（payload）和结果（result）。中枢按这些模型入队和读结果，节点按它们干活。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from vp_contract.enums import CrawlConclusion, WorkKind
from vp_contract.protocol import MediaTicket

RAW_VIDEO = "video.mp4"
"""download 任务的产出名；中枢按内容把它放到 raw/{sha256}.mp4。"""


class CrawlCreator(BaseModel):
    """crawl 任务：读达人主页，锁定截止时间以前发布的最新几条作品。"""

    handle: str
    oecuid: str | None = None
    cutoff: datetime
    max_works: int = Field(ge=1)


class CrawledProfile(BaseModel):
    """核实过的达人资料；读不到的字段为空。"""

    handle: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1)
    nickname: str | None = None
    platform_user_id: str | None = Field(default=None, max_length=64)


class CrawledWork(BaseModel):
    position: int = Field(ge=1)
    """按发布时间从新到旧，从 1 开始。"""
    platform_id: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1)
    kind: WorkKind
    published_at: datetime | None = None
    description: str = ""
    topics: list[str] = Field(default_factory=list)
    duration_seconds: float | None = Field(default=None, gt=0)
    ticket: MediaTicket | None = None
    """顺带拿到的视频直链，下载时直接用。"""


class CrawlResult(BaseModel):
    conclusion: CrawlConclusion
    reason: str | None = None
    profile: CrawledProfile | None = None
    works: list[CrawledWork] = Field(default_factory=list)

    @field_validator("works")
    @classmethod
    def _positions(cls, works: list[CrawledWork]) -> list[CrawledWork]:
        works = sorted(works, key=lambda work: work.position)
        if [work.position for work in works] != list(range(1, len(works) + 1)):
            raise ValueError("作品位置须从 1 开始连续编号")
        return works


class DownloadVideo(BaseModel):
    """download 任务：凭票据下载作品视频，以 RAW_VIDEO 为名上传。"""

    platform_id: str
    url: str
    ticket: MediaTicket


class ResolveWork(BaseModel):
    """resolve 任务：重新读作品页，换一张新的媒体票据；结果是 MediaTicket。"""

    platform_id: str
    url: str


class IdentityFeedback(BaseModel):
    """identity.feedback 指令：票据下载时被视频服务器拒绝，取链的节点给这个身份记一笔。"""

    identity_id: str
    reason: str
    work_id: UUID


class IdentityRefresh(BaseModel):
    """identity.refresh 指令：让身份重新预热；不指定身份时整个身份池都重新预热。"""

    identity_id: str | None = None


class IdentityRetire(BaseModel):
    """identity.retire 指令：立即退休这个身份，节点随后补一个新的。"""

    identity_id: str
    reason: str = "页面上手动退休"
