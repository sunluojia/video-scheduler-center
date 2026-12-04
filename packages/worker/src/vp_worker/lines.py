"""线路：向中枢借代理或直连线路，用完归还并报告表现；以及代理测试、测速两类任务。

HTTP 客户端直接连代理，SOCKS5 让代理解析域名（socks5h）。本机端口（例如 VPN 客户端开的）
不写协议，先发一句 SOCKS5 问候，不回应就按 HTTP。
"""

import asyncio
import contextlib
import socket
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx

from vp_contract import (
    ClaimWaitHint,
    DirectRoute,
    LeaseGrant,
    LeaseRequest,
    LineRoute,
    LineUse,
    ListingResult,
    Outcome,
    ProxyProbe,
    ProxyProbeResult,
    ProxyRoute,
    ReleaseRequest,
    SpeedProbe,
    SpeedProbeResult,
    TaskKind,
)
from vp_worker.client import CenterClient
from vp_worker.job import Job, RoleHandlers, TaskRetry, TaskWait
from vp_worker.settings import WorkerSettings

LOCALHOST = "127.0.0.1"
RELEASE_TIMEOUT = 3
"""归还线路最多等这么久；没归还上的由中枢到期收回。"""
USE_NAMES = {LineUse.CRAWL: "采集", LineUse.DOWNLOAD: "下载"}


@dataclass
class Line:
    """借到的一条线路。用的一方用 report 记下表现，归还时带给中枢。"""

    grant: LeaseGrant
    timed: bool = True
    """归还时报用时；预热是浏览器整页访问，用时和采集请求不可比，不报。"""
    release: ReleaseRequest = field(default_factory=lambda: ReleaseRequest(outcome=Outcome.UNUSED))
    started: float = field(default_factory=time.monotonic)
    """借到的时刻，归还时据此算用时。"""

    @property
    def id(self) -> UUID:
        return self.grant.id

    def reported(self) -> ReleaseRequest:
        """归还时报告的表现：用上了、又没单独报用时的，补上从借到现在的用时。"""
        release = self.release
        if not self.timed or release.outcome == Outcome.UNUSED or release.latency_ms is not None:
            return release
        elapsed = int((time.monotonic() - self.started) * 1000)
        return release.model_copy(update={"latency_ms": elapsed})

    def report(
        self,
        outcome: Outcome,
        detail: str | None = None,
        retry_after: float | None = None,
        listing_result: ListingResult | None = None,
        bytes_transferred: int | None = None,
    ) -> None:
        self.release = ReleaseRequest(
            outcome=outcome,
            detail=detail,
            retry_after=retry_after,
            listing_result=listing_result,
            bytes_transferred=bytes_transferred,
        )

    async def proxy_url(self) -> str | None:
        return await proxy_url(self.grant.route)


class Lines:
    """向中枢借线路；借着的线路随心跳续期。"""

    def __init__(self, center: CenterClient) -> None:
        self._center = center
        self.held: set[UUID] = set()

    @asynccontextmanager
    async def lease(
        self,
        use: LineUse,
        *,
        attempt_id: UUID | None = None,
        avoid: Sequence[str] = (),
        warm_bootstrap: bool = False,
        timed: bool = True,
    ) -> AsyncIterator[Line]:
        """借一条线路，用完自动归还并报告表现和用时；借不到时抛 TaskWait，按中枢给的时间再来。"""
        reply = await self._center.lease_line(
            LeaseRequest(
                node_id=self._center.node_id,
                use=use,
                attempt_id=attempt_id,
                avoid=list(avoid),
                warm_bootstrap=warm_bootstrap,
            )
        )
        if isinstance(reply, ClaimWaitHint):
            raise TaskWait(
                f"没有{USE_NAMES[use]}线路：{reply.reason}",
                retry_after=reply.retry_after,
                code=reply.code,
            )
        line = Line(reply, timed=timed)
        self.held.add(line.id)
        try:
            yield line
        finally:
            self.held.discard(line.id)
            with contextlib.suppress(httpx.HTTPError, TimeoutError):
                async with asyncio.timeout(RELEASE_TIMEOUT):
                    await self._center.release_line(line.id, line.reported())


async def proxy_url(route: LineRoute) -> str | None:
    """HTTP 客户端用的代理地址；直连返回 None。"""
    if isinstance(route, DirectRoute):
        return None
    if route.protocol == "ssh":
        raise TaskRetry("节点暂不支持 SSH 代理")
    if route.protocol != "auto":
        return _address(route, route.protocol)
    socks5 = await asyncio.to_thread(socks5_answers, route.host or LOCALHOST, route.port)
    return _address(route, "socks5" if socks5 else "http")


def socks5_answers(host: str, port: int) -> bool:
    """发 SOCKS5 问候，几秒内按 SOCKS5 回应才算。httpx 的 SOCKS 握手不受超时控制，
    遇到不回应问候的 HTTP 代理会一直等，所以先自己探一下。"""
    try:
        with socket.create_connection((host, port), timeout=5) as conn:
            conn.sendall(b"\x05\x02\x00\x02")
            return conn.recv(2)[:1] == b"\x05"
    except OSError:
        return False


async def proxy_reachable(route: LineRoute) -> bool:
    """复查代理端口能不能连上。直连没有代理端口。"""
    if isinstance(route, DirectRoute):
        return True
    try:
        async with asyncio.timeout(5):
            _, writer = await asyncio.open_connection(route.host or LOCALHOST, route.port)
            writer.close()
    except OSError, TimeoutError:
        return False
    return True


def _address(route: ProxyRoute, protocol: str) -> str:
    """代理地址：本机端口没有主机，IPv6 主机加方括号，口令按 URL 规则转义。"""
    host = route.host or LOCALHOST
    netloc = f"[{host}]" if ":" in host else host
    user, password = quote(route.username or "", safe=""), quote(route.password or "", safe="")
    auth = f"{user}:{password}@" if route.username else ""
    scheme = "socks5h" if protocol == "socks5" else protocol
    return f"{scheme}://{auth}{netloc}:{route.port}"


async def check_proxy(probe: ProxyProbe) -> ProxyProbeResult:
    """经代理请求回显地址。连不上、握手或认证失败才算不通；握手之后失败算回显服务的问题。"""
    route = probe.route
    if route.protocol == "ssh":
        return ProxyProbeResult(result="unreachable", error="节点暂不支持 SSH 代理")
    if probe.refresh_url:
        try:
            async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
                (await client.get(probe.refresh_url)).raise_for_status()
        except httpx.HTTPError as error:
            return ProxyProbeResult(result="unreachable", error=f"刷新出口失败：{error}")
    protocols = ["socks5", "http"] if route.protocol == "auto" else [route.protocol]
    failure = ""
    if "socks5" in protocols and not await asyncio.to_thread(
        socks5_answers, route.host or LOCALHOST, route.port
    ):
        protocols.remove("socks5")
        failure = "SOCKS5 握手没有回应"
    for protocol in protocols:
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(
                proxy=_address(route, protocol), timeout=15, trust_env=False
            ) as client:
                response = await client.get(probe.echo_url)
        except httpx.ProxyError as error:
            if "407" in str(error):  # 回显地址是 https 时，407 出现在建立隧道时
                return ProxyProbeResult(result="auth_failed", protocol=protocol, error=str(error))
            failure = f"{protocol} 握手失败：{error}"
            continue
        except httpx.ConnectError, httpx.ConnectTimeout:
            failure = "连不上代理"
            continue
        except httpx.HTTPError as error:
            return ProxyProbeResult(result="echo_failed", protocol=protocol, error=str(error))
        if response.status_code == 407:  # 回显地址是 http 时，代理直接回 407
            return ProxyProbeResult(
                result="auth_failed", protocol=protocol, error="代理认证失败（407）"
            )
        if response.is_error:
            return ProxyProbeResult(
                result="echo_failed",
                protocol=protocol,
                error=f"回显服务返回 {response.status_code}",
            )
        return ProxyProbeResult(
            result="ok",
            protocol=protocol,
            exit_ip=response.text.strip(),
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    return ProxyProbeResult(result="unreachable", error=failure)


class _Incomplete(Exception):
    """测速文件没下完整：不是 200，或者字节数不对（网页、被截断）。"""


async def measure_speed(probe: SpeedProbe) -> SpeedProbeResult:
    """先单路下载一次，再几路同时下载；速度按总字节数除以从发起到全部下完的时间。"""
    proxy = await proxy_url(probe.route)

    async def once() -> int:
        async with (
            httpx.AsyncClient(
                proxy=proxy, timeout=30, headers={"Accept-Encoding": "identity"}, trust_env=False
            ) as client,
            client.stream("GET", probe.url) as response,
        ):
            if response.status_code != 200:
                raise _Incomplete(f"测速地址返回 {response.status_code}")
            received = sum([len(chunk) async for chunk in response.aiter_raw()])
        if received != probe.size:
            raise _Incomplete(f"收到 {received} 字节，应为 {probe.size} 字节")
        return received

    try:
        started = time.monotonic()
        single = _mbps(await once(), started)
        started = time.monotonic()
        total = sum(await asyncio.gather(*(once() for _ in range(probe.streams))))
        return SpeedProbeResult(single_mbps=single, parallel_mbps=_mbps(total, started))
    except _Incomplete as error:
        return SpeedProbeResult(error=str(error))
    except httpx.HTTPError as error:
        return SpeedProbeResult(error=f"没下完整：{str(error) or type(error).__name__}")


def _mbps(size: int, started: float) -> float:
    return round(size * 8 / (time.monotonic() - started) / 1e6, 1)


async def probe_proxy(job: Job) -> dict[str, Any]:
    result = await check_proxy(ProxyProbe.model_validate(job.payload))
    return result.model_dump(mode="json")


async def probe_speed(job: Job) -> dict[str, Any]:
    result = await measure_speed(SpeedProbe.model_validate(job.payload))
    return result.model_dump(mode="json")


def handlers(_settings: WorkerSettings) -> RoleHandlers:
    """代理测试和测速：采集、下载节点都要从自己的网络测。"""
    return RoleHandlers(tasks={TaskKind.PROXY_TEST: probe_proxy, TaskKind.PROXY_SPEED: probe_speed})
