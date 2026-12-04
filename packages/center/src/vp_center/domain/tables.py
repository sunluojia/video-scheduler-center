"""业务表：批次、达人、二维码、作品、事件和批次回调。

删除批次时，达人、二维码、作品、事件和回调随外键一起删掉。
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from vp_center.app.errors import NotFound
from vp_center.db.base import Base

MAX_WORKS = 5
"""每位达人默认锁定的最新作品数。"""


class BatchStatus(StrEnum):
    DRAFT = "draft"
    RUNNING = "running"
    PAUSED = "paused"
    """暂停采集；已锁定作品的下载照常。"""
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class CreatorStatus(StrEnum):
    PENDING = "pending"
    CRAWLING = "crawling"
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    FAILED = "failed"
    """私密账号、找不到此达人或视频全部下载失败。"""
    RECRAWL = "recrawl"
    """需要登录、采集失败或视频全部失败且含受限视频，需要重新采集。"""
    INVALID = "invalid"
    """名单中的达人名称无法识别为账号。"""


CREATOR_FINAL = frozenset(
    {CreatorStatus.COMPLETED, CreatorStatus.FAILED, CreatorStatus.RECRAWL, CreatorStatus.INVALID}
)


class WorkStatus(StrEnum):
    PENDING = "pending"
    SKIPPED = "skipped"
    """图文作品，不下载。"""
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    FAILED = "failed"
    ABANDONED = "abandoned"


WORK_FINAL = frozenset(
    {WorkStatus.SKIPPED, WorkStatus.COMPLETED, WorkStatus.FAILED, WorkStatus.ABANDONED}
)
REDO = (WorkStatus.COMPLETED, WorkStatus.FAILED, WorkStatus.ABANDONED)


class Batch(Base):
    __tablename__ = "batches"

    name: Mapped[str] = mapped_column(String(128))
    source: Mapped[str] = mapped_column(String(255))
    """来源：上传的文件名，或“粘贴链接”。"""
    created_at: Mapped[datetime] = mapped_column(index=True)
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    status: Mapped[str] = mapped_column(String(16), default=BatchStatus.DRAFT, index=True)
    max_works: Mapped[int] = mapped_column(default=MAX_WORKS)
    cutoff: Mapped[datetime | None] = mapped_column(default=None)
    """只取此前发布的作品；开始时定下。"""
    started_at: Mapped[datetime | None] = mapped_column(default=None)
    finished_at: Mapped[datetime | None] = mapped_column(default=None)
    callback_url: Mapped[str | None] = mapped_column(Text, default=None)
    """批次完成或取消时回调的地址。"""


class Creator(Base):
    __tablename__ = "creators"
    __table_args__ = (
        UniqueConstraint("batch_id", "position"),
        Index("ix_creators_batch_status", "batch_id", "status"),
    )

    batch_id: Mapped[UUID] = mapped_column(ForeignKey("batches.id", ondelete="CASCADE"))
    position: Mapped[int]
    """名单中的顺序，从 1 开始；导出时按它排列。"""
    row: Mapped[int | None]
    """原表格的行号；粘贴链接时为空。"""
    name: Mapped[str] = mapped_column(Text)
    """名单中的达人名称原文。"""
    handle: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime]
    """最近活动时间，即导出的“最新时间”。"""
    oecuid: Mapped[str | None] = mapped_column(String(64), default=None)
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    status: Mapped[str] = mapped_column(String(16), default=CreatorStatus.PENDING)
    note: Mapped[str | None] = mapped_column(Text, default=None)
    """结论或原因，例如私密账号、采集失败的原因。"""
    crawl_conclusion: Mapped[str | None] = mapped_column(String(16), default=None)
    crawled_at: Mapped[datetime | None] = mapped_column(default=None)
    """最近一次采集完成的时间。"""
    platform_user_id: Mapped[str | None] = mapped_column(String(64), default=None)
    nickname: Mapped[str | None] = mapped_column(Text, default=None)
    profile_url: Mapped[str | None] = mapped_column(Text, default=None)


class QrCode(Base):
    """名单中的二维码图片，导出时放回原位置；单独存放，查询达人时不加载。"""

    __tablename__ = "qr_codes"

    creator_id: Mapped[UUID] = mapped_column(
        ForeignKey("creators.id", ondelete="CASCADE"), primary_key=True
    )
    content: Mapped[bytes]
    media_type: Mapped[str] = mapped_column(String(32))


class Work(Base):
    """采集锁定的一条作品。视频下载后保留供播放和下载。"""

    __tablename__ = "works"
    __table_args__ = (
        UniqueConstraint("creator_id", "position"),
        Index("ix_works_batch_status", "batch_id", "status"),
    )

    batch_id: Mapped[UUID] = mapped_column(ForeignKey("batches.id", ondelete="CASCADE"))
    creator_id: Mapped[UUID] = mapped_column(ForeignKey("creators.id", ondelete="CASCADE"))
    position: Mapped[int]
    """1 起，按发布时间从新到旧。"""
    platform_id: Mapped[str] = mapped_column(String(64))
    url: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(8))
    updated_at: Mapped[datetime]
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    status: Mapped[str] = mapped_column(String(16), default=WorkStatus.PENDING)
    published_at: Mapped[datetime | None] = mapped_column(default=None)
    description: Mapped[str] = mapped_column(Text, default="")
    topics: Mapped[list[str]] = mapped_column(default_factory=list)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    error_code: Mapped[str | None] = mapped_column(String(64), default=None)
    ticket: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    """当前的媒体票据（MediaTicket）：采集时顺带拿到，过期或被拒后由 resolve 换新的。"""
    resolves: Mapped[int] = mapped_column(default=0)
    """本轮下载已经重新取链几次；到上限就按下载失败处理，重新下载时清零。"""
    raw_sha256: Mapped[str | None] = mapped_column(String(64), default=None)
    """原始视频的 SHA-256。"""
    duration_seconds: Mapped[float | None] = mapped_column(default=None)
    raw_size: Mapped[int | None] = mapped_column(BigInteger, default=None)
    raw_object_key: Mapped[str | None] = mapped_column(Text, default=None)


class Event(Base):
    """发生过的事：批次开始暂停、作品下载、人工操作……用于经过时间线和历史统计。
    作品和达人只记 ID、不设外键，重新采集删掉旧作品后事件照样留着。"""

    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_batch_id", "batch_id", "occurred_at"),
        Index("ix_events_kind", "kind", "occurred_at"),
    )

    kind: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]]
    occurred_at: Mapped[datetime]
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    batch_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("batches.id", ondelete="CASCADE"), default=None
    )
    creator_id: Mapped[UUID | None] = mapped_column(default=None, index=True)
    work_id: Mapped[UUID | None] = mapped_column(default=None, index=True)
    task_id: Mapped[UUID | None] = mapped_column(default=None)


class DeliveryStatus(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


class WebhookDelivery(Base):
    """批次回调的待发记录（发件箱）：和批次改状态写在同一个事务里，由后台循环取出发送。"""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        Index(
            "ix_webhook_deliveries_due",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    batch_id: Mapped[UUID] = mapped_column(ForeignKey("batches.id", ondelete="CASCADE"), index=True)
    event: Mapped[str] = mapped_column(String(32))
    url: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]]
    created_at: Mapped[datetime]
    next_attempt_at: Mapped[datetime]
    """不早于这个时间发送；发送期间先推后一段，失败后按退避推后。"""
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    status: Mapped[str] = mapped_column(String(16), default=DeliveryStatus.PENDING)
    attempts: Mapped[int] = mapped_column(default=0)
    last_status_code: Mapped[int | None] = mapped_column(default=None)
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    delivered_at: Mapped[datetime | None] = mapped_column(default=None)


LABELS: dict[type[Base], str] = {Batch: "批次", Creator: "达人", Work: "作品"}


async def require[T: Base](
    session: AsyncSession, model: type[T], key: UUID, *, lock: bool = False
) -> T:
    """按主键取一行，没有就回 404。"""
    if (row := await session.get(model, key, with_for_update=lock)) is None:
        raise NotFound(f"没有这个{LABELS[model]}")
    return row


async def status_counts(
    session: AsyncSession, model: type[Creator] | type[Work], batch_ids: Sequence[UUID]
) -> defaultdict[UUID, dict[str, int]]:
    """各批次里每种状态的达人数或作品数。"""
    rows = await session.execute(
        select(model.batch_id, model.status, func.count())
        .where(model.batch_id.in_(batch_ids))
        .group_by(model.batch_id, model.status)
    )
    counts: defaultdict[UUID, dict[str, int]] = defaultdict(dict)
    for batch_id, status, count in rows:
        counts[batch_id][status] = count
    return counts
