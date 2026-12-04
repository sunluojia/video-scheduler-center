"""身份池：借给 crawl、resolve 任务，记成败，处理页面发来的指令，告诉后台该预热哪个。

旧版的池化身份和静态线路身份在这里合成一种：都放在同一个 JSON 文件里，按同样的规则借还、
冷却和退休。身份记着最近在哪条线路上拿到会话，借的时候优先给同一条线路上的：出口不变，
会话不跨地区跳，签名模板也能接着用；这条线路上没有能借的再借别的。
HTTP 读取只用会话里的 Cookie 和 UA，一个身份可以同时借给几个任务，先借手上没活的；
开浏览器（预热、读取时兜底）要独占资料目录，这时身份不再借出。
失败（下载被拒、作品列表读空）按次数加倍冷却并作废会话，冷却过后重新预热；连续失败到上限就退休，
后台补一个新的。改动先记在内存里，后台每隔一会儿写盘。
"""

import asyncio
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import structlog

from vp_contract import (
    IdentityFeedback,
    IdentityPoolStatus,
    IdentityRefresh,
    IdentityRetire,
    NodeSettings,
)
from vp_worker.crawl.identity.store import Identity, IdentityStore, utcnow
from vp_worker.crawl.tiktok.session import BrowserSession
from vp_worker.job import TaskWait

log = structlog.stdlib.get_logger(__name__)

REFRESH_AFTER = timedelta(minutes=25)
"""会话用了这么久，够数时后台提前刷新。"""
COOLDOWN, MAX_COOLDOWN = timedelta(minutes=1), timedelta(minutes=30)
"""失败后冷却 1 分钟起，每多失败一次翻一倍，最长 30 分钟。"""
RETIRE_STRIKES = 5
WARM_RETRY = timedelta(minutes=1)
"""预热没成的身份过一会儿再试，先让别的身份用预热名额。"""
MAX_FACTOR = 2
"""身份最多建到目标数的两倍，冷却中的也占位置。"""
RETIRED_KEPT = timedelta(days=1)
RETIRED_SHOWN = 20
WAIT_SECONDS = 30
"""任务等可用身份最多这么久。"""
NO_IDENTITY_RETRY = 15
EPOCH = datetime.min.replace(tzinfo=UTC)


class IdentityPool:
    def __init__(
        self, store: IdentityStore, root: Path, *, http_concurrency: int, min_interval: float
    ) -> None:
        self._store = store
        self.root = root
        """各身份的浏览器资料目录放在这下面，目录名就是身份 ID。"""
        self.http_concurrency = http_concurrency
        """一个身份同时借给几个任务做 HTTP 读取。"""
        self.min_interval = min_interval
        """同一身份前后两次借出至少隔多少秒。"""
        self.identities = {identity.id: identity for identity in store.load()}
        self.target = self.warm_slots = 0
        self._changed = asyncio.Event()
        self._dirty = False

    def profile(self, identity: Identity) -> Path:
        return self.root / identity.id

    def configure(self, settings: NodeSettings) -> None:
        """中枢随心跳下发的目标数和预热并发；变了就叫醒后台。"""
        wanted = settings.identity_target or 0, settings.warm_slots or 0
        if wanted != (self.target, self.warm_slots):
            self.target, self.warm_slots = wanted
            self.touch(save=False)

    def watch(self) -> asyncio.Event:
        """下一次身份有变化时置位的事件：先取事件再检查条件，就不会漏掉变化。"""
        return self._changed

    def touch(self, *, save: bool = True) -> None:
        """身份变了：叫醒后台和等身份的任务，需要时记下要写盘。"""
        self._dirty = self._dirty or save
        self._changed.set()
        self._changed = asyncio.Event()

    def active(self) -> list[Identity]:
        return [identity for identity in self.identities.values() if identity.retired_at is None]

    # ---- 借还和成败 ----

    async def wait_ready(self) -> None:
        """等到有身份能借，最多等 WAIT_SECONDS。任务先等身份再借线路，没身份时不白占着线路。"""
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                while True:
                    changed = self.watch()
                    if self._lendable():
                        return
                    await changed.wait()
        except TimeoutError:
            raise _no_identity("没有可用的身份，等后台预热") from None

    @asynccontextmanager
    async def borrow(
        self, prefer_line: str | None = None
    ) -> AsyncIterator[tuple[Identity, BrowserSession]]:
        """借一个身份做 HTTP 读取，用完归还；交出身份和借出时的会话。
        同一条线路上拿到会话的先借，其次手上活少的、失败少的、最久没用的。身份中途记了失败、
        会话作废，借着的任务照常用借出时的会话。先 wait_ready 过，这时还没有能借的，
        是刚被别的任务借走了：让任务稍后再来，不占着线路干等。"""
        lendable = self._lendable()
        if not lendable:
            raise _no_identity("身份刚被别的任务借走，稍后再来")
        identity = min(
            lendable,
            key=lambda item: (
                item.line != prefer_line,
                item.inflight,
                item.strikes,
                item.last_used_at or EPOCH,
            ),
        )
        session = identity.session
        assert session is not None  # 能借的身份一定有会话
        identity.inflight += 1
        try:
            await self._pace(identity)
            yield identity, session
        finally:
            identity.inflight -= 1
            identity.last_used_at = utcnow()
            self.touch()

    @asynccontextmanager
    async def browser(self, identity: Identity) -> AsyncIterator[Path]:
        """借着身份的任务要开浏览器：等同一身份上别的浏览器用完，占住它的资料目录并返回。
        占着时身份不再借给新任务，因为会话可能要换。"""
        while identity.browser_busy:
            await self.watch().wait()
        identity.browser_busy = True
        try:
            yield self.profile(identity)
        finally:
            identity.browser_busy = False
            self.touch(save=False)

    def _lendable(self) -> list[Identity]:
        """现在能借出的身份：会话能用，没开着浏览器，借出去的没到上限。"""
        now = utcnow()
        return [
            identity
            for identity in self.active()
            if identity.ready(now)
            and not identity.browser_busy
            and identity.inflight < self.http_concurrency
        ]

    async def _pace(self, identity: Identity) -> None:
        """同一身份前后两次借出至少隔 min_interval：先排好时刻再等，同时借它的任务依次错开。"""
        now = time.monotonic()
        at = max(now, identity.last_dispatched_at + self.min_interval)
        identity.last_dispatched_at = at
        await asyncio.sleep(at - now)

    def succeeded(self, identity: Identity) -> None:
        """读到了完整的列表或直链：失败次数清零。"""
        if identity.strikes:
            identity.strikes = 0
            self.touch()

    def strike(self, identity: Identity, reason: str) -> None:
        """记一次失败：会话作废（新任务不再借它，借着的任务照常用借出时的会话），
        按次数加倍冷却；连续失败到上限就退休。"""
        if identity.retired_at is not None:
            return
        identity.strikes += 1
        if identity.strikes >= RETIRE_STRIKES:
            self.retire(identity, f"连续 {identity.strikes} 次失败，最近一次：{reason}")
            return
        identity.session = None
        cooldown = min(COOLDOWN * 2 ** (identity.strikes - 1), MAX_COOLDOWN)
        identity.cooldown_until = utcnow() + cooldown
        log.info("身份记一次失败", identity_id=identity.id, strikes=identity.strikes, reason=reason)
        self.touch()

    def renew(self, identity: Identity, session: BrowserSession, line: str) -> bool:
        """换上浏览器里拿到的新会话（预热时，或读取时顺带拿到的）；没有 token 的不换。"""
        if not session.token:
            return False
        identity.session, identity.line = session, line
        identity.cooldown_until = None
        self.touch()
        return True

    def retire(self, identity: Identity, reason: str) -> None:
        """退休：不再借出，后台补一个新的；资料目录等没人用时删掉。"""
        if identity.retired_at is not None:
            return
        identity.retired_at, identity.retire_reason = utcnow(), reason
        log.info("身份退休", identity_id=identity.id, reason=reason)
        self.touch()

    # ---- 页面指令（随心跳下发） ----

    async def feedback(self, payload: dict[str, Any]) -> None:
        """下载节点凭这个身份的票据被视频服务器拒绝了。"""
        feedback = IdentityFeedback.model_validate(payload)
        if identity := self._find(feedback.identity_id):
            self.strike(identity, f"下载被拒：{feedback.reason}")

    async def refresh(self, payload: dict[str, Any]) -> None:
        """重新预热指定的身份，没指定时全部重新预热：作废会话，冷却也不等了。"""
        order = IdentityRefresh.model_validate(payload)
        chosen = [self._find(order.identity_id)] if order.identity_id else self.active()
        for identity in filter(None, chosen):
            identity.session = identity.cooldown_until = None
        self.touch()

    async def dismiss(self, payload: dict[str, Any]) -> None:
        order = IdentityRetire.model_validate(payload)
        if identity := self._find(order.identity_id):
            self.retire(identity, order.reason)

    def _find(self, identity_id: str) -> Identity | None:
        identity = self.identities.get(identity_id)
        return identity if identity is not None and identity.retired_at is None else None

    # ---- 后台预热 ----

    def has_ready(self) -> bool:
        """有没有会话有效、不在冷却的身份（借出去的也算）。"""
        now = utcnow()
        return any(identity.ready(now) for identity in self.active())

    def next_to_warm(self) -> Identity | None:
        """下一个要预热的：可用的不够目标数时先救过期的，没有就新建（最多建到目标的两倍）；
        够数时提前刷新快过期的。"""
        if not self.target:
            return None
        now = utcnow()
        active = self.active()
        idle = [identity for identity in active if not identity.busy and not identity.cooling(now)]
        warming = sum(identity.warming for identity in active)
        ready = sum(
            identity.fresh(now) and not identity.cooling(now) and not identity.warming
            for identity in active
        )
        if ready + warming < self.target:
            if stale := [identity for identity in idle if not identity.fresh(now)]:
                return min(stale, key=lambda item: (item.strikes, item.warmed_at or EPOCH))
            if len(active) < self.target * MAX_FACTOR:
                identity = Identity(id=uuid4().hex[:12], created_at=now)
                self.identities[identity.id] = identity
                return identity
            return None
        due = [
            identity
            for identity in idle
            if identity.fresh(now) and (identity.warmed_at or now) < now - REFRESH_AFTER
        ]
        return min(due, key=lambda item: item.warmed_at or EPOCH, default=None)

    def warm_failed(self, identity: Identity) -> None:
        identity.cooldown_until = utcnow() + WARM_RETRY
        self.touch()

    # ---- 页面和写盘 ----

    def status(self) -> IdentityPoolStatus:
        now = utcnow()
        retired = sorted(
            (identity for identity in self.identities.values() if identity.retired_at),
            key=lambda item: item.retired_at or EPOCH,
            reverse=True,
        )
        items = [identity.status(now) for identity in [*self.active(), *retired[:RETIRED_SHOWN]]]
        return IdentityPoolStatus(
            target=self.target,
            warm_slots=self.warm_slots,
            counts=Counter(item.state for item in items),
            items=items,
        )

    def discarded(self) -> list[Identity]:
        """退休了、没人在用（没借出、没开着浏览器）、资料目录还在的身份。"""
        return [
            identity
            for identity in self.identities.values()
            if identity.retired_at and not identity.busy and self.profile(identity).exists()
        ]

    async def flush(self) -> None:
        """有改动就写盘；退休超过一天的身份不再记着。"""
        horizon = utcnow() - RETIRED_KEPT
        for identity in list(self.identities.values()):
            if identity.retired_at and identity.retired_at < horizon and not identity.busy:
                del self.identities[identity.id]
                self._dirty = True
        if self._dirty:
            self._dirty = False  # 写盘期间的改动下次再写
            try:
                await self._store.save(list(self.identities.values()))
            except BaseException:
                self._dirty = True
                raise


def _no_identity(reason: str) -> TaskWait:
    return TaskWait(reason, retry_after=NO_IDENTITY_RETRY, code="no_identity")
