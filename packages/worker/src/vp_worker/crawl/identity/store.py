"""身份和它们的持久化：整个身份池存成一个 JSON 文件，先写临时文件再替换，写到一半断电也不会坏。

文件里有 Cookie 和 token，和浏览器资料目录一样按密码对待。
"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field, TypeAdapter

from vp_contract import IdentityState, IdentityStatus
from vp_worker.crawl.tiktok.session import BrowserSession


def utcnow() -> datetime:
    return datetime.now(UTC)


class Identity(BaseModel):
    id: str
    created_at: datetime
    session: BrowserSession | None = None
    """最近一次在浏览器里拿到的会话；作废或要求重新预热时清掉。"""
    line: str | None = None
    """最近一次在哪条线路上拿到会话。"""
    strikes: int = 0
    """连续失败次数：下载被拒、作品列表读空；成功一次清零。"""
    cooldown_until: datetime | None = None
    last_used_at: datetime | None = None
    retired_at: datetime | None = None
    retire_reason: str | None = None
    inflight: int = Field(default=0, exclude=True)
    """借着它做 HTTP 读取的任务数：HTTP 只用会话里的 Cookie 和 UA，不碰资料目录，可以同时借。"""
    browser_busy: bool = Field(default=False, exclude=True)
    """正开着浏览器（预热或读取时兜底）：资料目录同时只给一处用，会话也可能要换，这时不再借出。"""
    last_dispatched_at: float = Field(default=0.0, exclude=True)
    """最近一次借出排到的时刻（monotonic），同一身份前后两次借出隔开一点。"""
    warming: bool = Field(default=False, exclude=True)

    @property
    def busy(self) -> bool:
        """借出去了，或者正开着浏览器。"""
        return self.inflight > 0 or self.browser_busy

    @property
    def warmed_at(self) -> datetime | None:
        return self.session.obtained_at if self.session else None

    def fresh(self, now: datetime) -> bool:
        """会话有 token 而且没过期。"""
        return (
            self.session is not None and bool(self.session.token) and self.session.expires_at > now
        )

    def cooling(self, now: datetime) -> bool:
        return self.cooldown_until is not None and self.cooldown_until > now

    def ready(self, now: datetime) -> bool:
        """会话能用：没退休、不在冷却、会话没过期（借没借出去不管）。"""
        return self.retired_at is None and not self.cooling(now) and self.fresh(now)

    def state(self, now: datetime) -> IdentityState:
        if self.retired_at is not None:
            return IdentityState.RETIRED
        if self.warming:
            return IdentityState.WARMING
        if self.cooling(now):
            return IdentityState.COOLING
        if not self.fresh(now):
            return IdentityState.STALE
        return IdentityState.IN_USE if self.busy else IdentityState.READY

    def status(self, now: datetime) -> IdentityStatus:
        fresh = self.fresh(now)
        return IdentityStatus(
            id=self.id,
            state=self.state(now),
            strikes=self.strikes,
            line=self.line,
            browser=self.session.browser if self.session else None,
            warmed_at=self.warmed_at,
            expires_at=self.session.expires_at if self.session and fresh else None,
            cooldown_until=self.cooldown_until if self.cooling(now) else None,
            last_used_at=self.last_used_at,
            retired_at=self.retired_at,
            retire_reason=self.retire_reason,
        )


_IDENTITIES = TypeAdapter(list[Identity])


class IdentityStore:
    """整个身份池一个文件；同一时间只有身份池自己在写。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[Identity]:
        if not self.path.exists():
            return []
        return _IDENTITIES.validate_json(self.path.read_bytes())

    async def save(self, identities: list[Identity]) -> None:
        """在事件循环里取好内容，写盘放进线程：先写临时文件、落盘，再原子替换。"""
        await asyncio.to_thread(self._write, _IDENTITIES.dump_json(identities, indent=2))

    def _write(self, data: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f"{self.path.name}.tmp")
        with temporary.open("wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.path)
