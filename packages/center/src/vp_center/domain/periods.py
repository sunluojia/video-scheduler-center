"""统计的时间范围：最近 24 小时、7 天、30 天，或者一个批次从建立到现在。
按北京时间的整点或零点分时段，没有数据的时段也列出来，图表的横轴连续。"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from sqlalchemy import ColumnElement, SQLColumnExpression, func
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.db.base import utcnow
from vp_center.domain.exports import BEIJING
from vp_center.domain.tables import Batch, require

TIME_ZONE = "Asia/Shanghai"
HOURLY_SPAN = timedelta(hours=48)
"""批次跨度不超过这么久时按小时分时段，否则按天。"""


class Span(StrEnum):
    DAY = "24h"
    WEEK = "7d"
    MONTH = "30d"


SPANS = {Span.DAY: timedelta(days=1), Span.WEEK: timedelta(days=7), Span.MONTH: timedelta(days=30)}


@dataclass(frozen=True)
class Period:
    since: datetime
    until: datetime
    bucket: str
    """hour 或 day。"""
    batch_id: UUID | None = None

    def covers(
        self, at: SQLColumnExpression[datetime | None], batch: SQLColumnExpression[UUID | None]
    ) -> list[ColumnElement[bool]]:
        """看一个批次时不限时间，否则限在时间范围内。"""
        if self.batch_id is not None:
            return [batch == self.batch_id]
        return [at >= self.since, at < self.until]

    def slot(self, at: SQLColumnExpression[datetime]) -> ColumnElement[datetime]:
        """时间所在时段的开始。"""
        return func.date_trunc(self.bucket, at, TIME_ZONE)

    def slots(self) -> list[datetime]:
        local = self.since.astimezone(BEIJING)
        if self.bucket == "hour":
            start, step = local.replace(minute=0, second=0, microsecond=0), timedelta(hours=1)
        else:
            start, step = (
                local.replace(hour=0, minute=0, second=0, microsecond=0),
                timedelta(days=1),
            )
        slots = []
        while start < self.until:
            slots.append(start)
            start += step
        return slots


async def period_of(session: AsyncSession, span: Span, batch_id: UUID | None) -> Period:
    now = utcnow()
    if batch_id is None:
        return Period(now - SPANS[span], now, "hour" if span == Span.DAY else "day")
    batch = await require(session, Batch, batch_id)
    bucket = "hour" if now - batch.created_at <= HOURLY_SPAN else "day"
    return Period(batch.created_at, now, bucket, batch_id)
