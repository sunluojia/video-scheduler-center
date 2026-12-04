"""凭票据拉视频：带上取链身份的 UA 和 token，依次试票据里的地址，失败按样子分好类。

一个地址不行（404、416、5xx、不是视频）就换下一个，全都不行说明直链过期了。视频服务器拒绝
（401、403）时，票据已经过期就算直链过期，没过期就是身份被拒。传输中途断开的同一地址再连一次，
一共最多传 3 次。连不上视频服务器时复查代理端口，分清是代理坏了还是线路被挡。

同一个代理（或直连）的下载共用一个连接池，下一条视频直接用上热连接；连接池不存 Cookie，
各票据的 token 每次请求自己带，互不串。
"""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any

import httpx
import structlog
from cachetools import LRUCache

from vp_contract import DownloadVideo, LineRoute, MediaTicket, Outcome, TicketSignal
from vp_worker.aio import settle
from vp_worker.download.transfer import Broken, Link, Received, Rejected, Skip, Stop, transfer
from vp_worker.lines import proxy_reachable, proxy_url
from vp_worker.settings import WorkerSettings

log = structlog.stdlib.get_logger(__name__)

MAX_TRANSFERS = 3
CLIENTS = 8
"""最多给几个代理各留一个连接池，最久没用的先关。"""
STALL_SECONDS = 15
"""连接上等这么久收不到响应头或数据就算断了：分片的只续传没收的部分，不分片的换个连接重来。"""


@dataclass(eq=False)
class _Pooled:
    client: httpx.AsyncClient
    users: int = 0


class _Clients(LRUCache[str | None, _Pooled]):
    """按代理留着的连接池；超出容量时把最久没用的挪进 retired，等最后一个使用者归还后再关。"""

    def __init__(self) -> None:
        super().__init__(CLIENTS)
        self.retired: list[_Pooled] = []

    def popitem(self) -> tuple[str | None, _Pooled]:
        key, pooled = super().popitem()
        self.retired.append(pooled)
        return key, pooled


class Fetcher:
    def __init__(self, settings: WorkerSettings) -> None:
        self._hosts = tuple(settings.media_hosts)
        self._slow_bytes, self._slow_window = (
            settings.download_slow_bytes,
            settings.download_slow_window,
        )
        self._parts, self._min_bytes = (
            settings.download_range_parts,
            settings.download_range_min_bytes,
        )
        self._clients = _Clients()

    async def fetch(
        self, route: LineRoute, video: DownloadVideo, path: Path, progress: dict[str, Any]
    ) -> str:
        """经这条线路把视频拉到 path，返回 SHA-256；下不了时抛 Stop。"""
        ticket = video.ticket
        headers = {
            "User-Agent": ticket.user_agent,
            "Referer": video.url,
            "Cookie": f"tt_chain_token={ticket.tt_chain_token}",
            "Accept-Encoding": "identity",
        }
        started = time.monotonic()
        received = Received(progress, self._slow_bytes, self._slow_window)
        reason, outcome, transfers, skipped = "", Outcome.SUSPECT, 0, 0
        async with self._lend(await proxy_url(route)) as client:
            link = Link(client, headers, self._hosts)
            for url in ticket.urls:
                for _ in range(2):
                    if transfers == MAX_TRANSFERS:
                        break
                    transfers += 1
                    try:
                        sha256 = await transfer(
                            link,
                            url,
                            path,
                            received,
                            parts=self._parts,
                            min_bytes=self._min_bytes,
                        )
                    except Skip as error:
                        reason, skipped = str(error), skipped + 1
                        break
                    except Broken as error:
                        reason, outcome = str(error), error.outcome
                    except Rejected as error:
                        raise _rejected(str(error), ticket) from error
                    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError) as error:
                        if _proxy_status(error) == 407:
                            raise Stop("代理认证失败（407）", Outcome.AUTH_FAILED) from error
                        if not await proxy_reachable(route):
                            raise Stop("代理连不上", Outcome.PROXY_DOWN) from error
                        reason = f"连不上视频服务器：{type(error).__name__}"
                        outcome = Outcome.SUSPECT
                    except httpx.HTTPError as error:
                        reason, outcome = f"传输出错：{type(error).__name__}", Outcome.SUSPECT
                    else:
                        log.info(
                            "视频下载完成",
                            bytes=received.size,
                            total_ms=round((time.monotonic() - started) * 1000),
                            transfers=transfers,
                            **asdict(link.stats),
                        )
                        return sha256
        if skipped == len(ticket.urls):
            raise Stop(f"票据里的地址都下不了：{reason}", Outcome.NORMAL, ticket=TicketSignal.STALE)
        raise Stop(reason, outcome)

    async def close(self) -> None:
        """节点停止时关掉所有连接池；还有人在用的等归还时再关。"""
        self._clients.retired += self._clients.values()
        self._clients.clear()
        await self._close_retired()

    @asynccontextmanager
    async def _lend(self, proxy: str | None) -> AsyncIterator[httpx.AsyncClient]:
        """借出这个代理的客户端，没有就新建一个；用完归还。"""
        pooled = self._clients.get(proxy) or _Pooled(_client(proxy))
        self._clients[proxy] = pooled
        pooled.users += 1
        try:
            yield pooled.client
        finally:
            pooled.users -= 1
            await self._close_retired()

    async def _close_retired(self) -> None:
        idle = [pooled for pooled in self._clients.retired if not pooled.users]
        self._clients.retired = [pooled for pooled in self._clients.retired if pooled.users]
        await settle(asyncio.gather(*(pooled.client.aclose() for pooled in idle)))


def _client(proxy: str | None) -> httpx.AsyncClient:
    """走 HTTP/1.1（httpx 默认）：每片各用一条 TCP 连接，丢包时互不拖累；HTTP/2 把所有片挤在
    一条连接上，丢一个包大家都得等。不自动跟随跳转（Link 自己跟），也不存任何 Cookie。"""
    return httpx.AsyncClient(
        proxy=proxy,
        trust_env=False,
        timeout=httpx.Timeout(STALL_SECONDS, connect=10),
        limits=httpx.Limits(max_keepalive_connections=16, keepalive_expiry=30),
        cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
    )


def _rejected(reason: str, ticket: MediaTicket) -> Stop:
    """视频服务器拒绝：票据已经过期就是直链过期，线路没问题；没过期就是身份被拒，线路也记一笔可疑。"""
    if ticket.expires_at <= datetime.now(UTC):
        return Stop(f"{reason}，直链已过期", Outcome.NORMAL, ticket=TicketSignal.STALE)
    return Stop(reason, Outcome.SUSPECT, ticket=TicketSignal.BLOCKED)


def _proxy_status(error: httpx.TransportError) -> int | None:
    """代理拒绝 CONNECT 时回的状态码，httpcore 把它写在消息开头；其他连接失败返回 None。"""
    head = str(error).partition(" ")[0]
    return int(head) if isinstance(error, httpx.ProxyError) and head.isdigit() else None
