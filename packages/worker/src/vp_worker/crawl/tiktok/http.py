"""TikTok 的 HTTP 传输：按代理和线路复用的 Chrome TLS 会话、HTTP 失败的归类和本机浏览器的 UA。

请求用 curl_cffi 扮成 Chrome 的 TLS 和 HTTP/2 指纹，不存 Cookie（每次请求自己带）。
逐跳跟随重定向，看过响应头再决定读不读正文，碰到媒体地址或媒体响应就停：读页面不顺带拉视频。
"""

import asyncio
import re
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from functools import cache
from urllib.parse import urljoin, urlsplit

from cachetools import TTLCache
from curl_cffi import AsyncSession, CurlECode
from curl_cffi.requests.exceptions import RequestException

from vp_worker.aio import settle
from vp_worker.crawl.tiktok.errors import Blocked, MediaRejected, ProxyUnreachable, SiteError
from vp_worker.crawl.tiktok.pages import is_media_content_type, is_media_url

# 明确的封锁页；一般的验证提示、脚本和资源名不算。
_HARD_BLOCK = re.compile(
    rb"<(?:title|h[1-3])\b[^>]*>\s*(?:captcha\b|access (?:denied|blocked)\b"
    rb'|request blocked\b)|\bid=["\'](?:captcha-verify-container|cf-challenge-running)["\']',
    re.IGNORECASE,
)
_TUNNEL_STATUS = re.compile(r"CONNECT tunnel failed, response (\d{3})")
_PROXY_FAILURES = {CurlECode.COULDNT_CONNECT, CurlECode.COULDNT_RESOLVE_PROXY, CurlECode.PROXY}
_TRANSIENT_FAILURES = {
    CurlECode.COULDNT_CONNECT,
    CurlECode.OPERATION_TIMEDOUT,
    CurlECode.GOT_NOTHING,
    CurlECode.RECV_ERROR,
    CurlECode.SEND_ERROR,
    CurlECode.PARTIAL_FILE,
    CurlECode.HTTP2,
    CurlECode.HTTP2_STREAM,
}
_MAX_REDIRECTS = 3
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_ORIGIN_HEADERS = {"authorization", "cookie", "host", "proxy-authorization"}
"""跳到别的站点时不再带的请求头。"""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes
    headers: dict[str, str]

    @property
    def is_empty_ok(self) -> bool:
        return self.status == 200 and not self.body

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


def cookie_header(cookies: Mapping[str, str] | None) -> str:
    return "; ".join(f"{name}={value}" for name, value in cookies.items()) if cookies else ""


def status_block(status: int, retry_after: str | None, step: str) -> Blocked | None:
    """限流（429）和代理认证失败（407）。"""
    if status == 429:
        return Blocked("rate_limit", status, f"{step}限流（429）", retry_after)
    if status == 407:
        return Blocked("proxy_auth", status, f"{step}代理认证失败（407）", retry_after)
    return None


def response_block(
    status: int, headers: Mapping[str, str], step: str, body: bytes = b""
) -> Blocked | None:
    """限流、代理认证失败，或者明确的 WAF、验证码封锁页。"""
    retry_after = headers.get("retry-after")
    if blocked := status_block(status, retry_after, step):
        return blocked
    if headers.get("cf-mitigated") == "challenge" or (
        body.lstrip().startswith(b"<") and _HARD_BLOCK.search(body)
    ):
        return Blocked("waf", status, f"{step}触发 WAF 或验证码封锁", retry_after)
    return None


def status_error(status: int, step: str) -> SiteError:
    """其他意外的状态码：403 当作封锁，5xx 稍后再试多半能好。"""
    if status == 403:
        return Blocked("waf", status, f"{step} HTTP 403")
    return SiteError(f"{step} HTTP {status}", transient=status >= 500)


def _failure(error: RequestException, step: str, proxied: bool) -> SiteError:
    """curl 的失败转成站点错误。代理 CONNECT 回的状态码只写在消息里，从消息里取。"""
    reply = error.response
    tunnel = _TUNNEL_STATUS.search(str(error))
    status = int(tunnel[1]) if tunnel else reply.status_code if reply is not None else 0
    retry_after = reply.headers.get("retry-after") if reply is not None else None
    if blocked := status_block(status, retry_after, step):
        return blocked
    if proxied and (tunnel or error.code in _PROXY_FAILURES):
        return ProxyUnreachable(f"{step}连不上代理：{error}")
    reason = f"{step}失败：{type(error).__name__}: {error}"
    return SiteError(reason, transient=error.code in _TRANSIENT_FAILURES)


def _origin(url: str) -> tuple[str, str, int]:
    address = urlsplit(url)
    if address.scheme not in {"http", "https"} or not address.hostname:
        raise ValueError("不是 HTTP 地址")
    port = address.port or (443 if address.scheme == "https" else 80)
    return address.scheme, address.hostname, port


def _follow(url: str, location: str) -> str:
    """重定向的目标地址。Location 写了协议却没有主机时不跟。"""
    target = urlsplit(location)
    if (target.scheme or location.startswith("//")) and not target.netloc:
        raise ValueError("重定向地址没有主机")
    return urljoin(url, location)


class HttpSession:
    """绑定一个代理、可复用的 Chrome TLS HTTP/2 会话，不保存 Cookie。"""

    def __init__(self, proxy: str | None = None) -> None:
        self.proxy = proxy
        self._session: AsyncSession | None = None

    def _client(self) -> AsyncSession:
        if self._session is None:
            self._session = AsyncSession(
                impersonate="chrome", proxy=self.proxy, trust_env=False, discard_cookies=True
            )
        return self._session

    async def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        timeout: float = 25.0,
        step: str = "请求",
        body_status: int | None = None,
    ) -> HttpResponse:
        """逐跳检查地址和响应头，不读媒体。body_status 不为空时，只读这个状态码的正文。"""
        try:
            origin = _origin(url)
        except ValueError as error:
            raise SiteError(f"{step}地址无效") from error
        request_headers = dict(headers)
        deadline = time.monotonic() + timeout
        for _ in range(_MAX_REDIRECTS + 1):
            if is_media_url(url):
                raise MediaRejected(f"{step}不读取媒体地址")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SiteError(f"{step}超时", transient=True)
            response, location = await self._hop(url, request_headers, remaining, body_status, step)
            if location is None:
                return response
            try:
                url = _follow(url, location)
                target = _origin(url)
            except ValueError as error:
                raise SiteError(f"{step}重定向地址无效") from error
            if target != origin:
                request_headers = {
                    name: value
                    for name, value in request_headers.items()
                    if name.lower() not in _ORIGIN_HEADERS
                }
                origin = target
        raise SiteError(f"{step}重定向超过 {_MAX_REDIRECTS} 次")

    async def _hop(
        self,
        url: str,
        headers: dict[str, str],
        timeout: float,
        body_status: int | None,
        step: str,
    ) -> tuple[HttpResponse, str | None]:
        """请求一跳，返回响应和要跟随的地址。看过响应头再决定读不读正文。"""
        proxied = self.proxy is not None
        try:
            response = await self._client().get(
                url,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
                quote=False,
                stream=True,
            )
        except RequestException as error:
            raise _failure(error, step, proxied) from error
        try:
            fields = response.headers
            if any(is_media_content_type(kind or "") for kind in fields.get_list("content-type")):
                raise MediaRejected(f"{step}不读取媒体响应")
            status = response.status_code
            location = fields.get("location") if status in _REDIRECT_STATUSES else None
            body = b""
            if location is None and body_status in (None, status):
                try:
                    body = await response.acontent()
                except RequestException as error:
                    raise _failure(error, step, proxied) from error
            headers = {key: value for key, value in fields.items() if value is not None}
            return HttpResponse(status, body, headers), location
        finally:
            # 不读的正文立即断开，不再接收。
            if response.quit_now is not None:
                response.quit_now.set()
            await response.aclose()

    async def close(self) -> None:
        if self._session is not None:
            session, self._session = self._session, None
            await settle(session.close())


@dataclass(eq=False)
class _Entry:
    session: HttpSession
    users: int = 0


class _Sessions(TTLCache[tuple[str | None, str | None], _Entry]):
    """空闲过久（从最后一次归还算起）或超出容量时移出缓存，记进 retired 等着关。"""

    def __init__(self, maxsize: int, ttl: float, timer: Callable[[], float]) -> None:
        super().__init__(maxsize, ttl, timer)
        self.retired: list[_Entry] = []

    def popitem(self) -> tuple[tuple[str | None, str | None], _Entry]:
        key, entry = super().popitem()
        self.retired.append(entry)
        return key, entry

    def expire(
        self, time: float | None = None
    ) -> list[tuple[tuple[str | None, str | None], _Entry]]:
        expired = list(super().expire(time))
        self.retired.extend(entry for _, entry in expired)
        return expired


class HttpSessionPool:
    """按代理和线路保持连接的会话池：同一出口复用 keep-alive 连接。

    借出的会话不会被关掉：空闲过久、超出容量或被丢弃时，等最后一个使用者归还后再关。
    """

    def __init__(
        self,
        *,
        max_size: int = 16,
        idle_ttl: float = 120.0,
        timer: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sessions = _Sessions(max_size, idle_ttl, timer)

    @asynccontextmanager
    async def acquire(
        self, proxy: str | None, line: str | None = None
    ) -> AsyncIterator[HttpSession]:
        """借出这条代理和线路的会话，用完归还。"""
        key = proxy, line
        self._sessions.expire()
        entry = self._sessions.get(key) or _Entry(HttpSession(proxy))
        self._sessions[key] = entry
        entry.users += 1
        try:
            await self._close_retired()
            yield entry.session
        finally:
            entry.users -= 1
            if self._sessions.get(key) is entry:
                self._sessions[key] = entry  # 空闲时间从这次归还算起
            await self._close_retired()

    async def discard(self, proxy: str | None, line: str | None = None) -> None:
        """丢掉出过问题的会话，下次借时重新建连接。"""
        if (entry := self._sessions.pop((proxy, line), None)) is not None:
            self._sessions.retired.append(entry)
        await self._close_retired()

    async def close(self) -> None:
        """节点停止时关掉所有会话；还有人在用的等归还时再关。
        TTLCache.clear() 不经过 popitem，所以先自己把会话挪进 retired。"""
        self._sessions.retired += self._sessions.values()
        self._sessions.clear()
        await self._close_retired()

    async def _close_retired(self) -> None:
        idle = [entry for entry in self._sessions.retired if not entry.users]
        self._sessions.retired = [entry for entry in self._sessions.retired if entry.users]
        await settle(asyncio.gather(*(entry.session.close() for entry in idle)))


_FALLBACK_MAJOR = "146"
"""本机找不到浏览器版本时用的主版本。"""
_BROWSERS = {
    # 渠道：Windows 注册表里的产品路径、Linux 命令、macOS 程序名
    "chrome": ("Google\\Chrome", ("google-chrome", "google-chrome-stable"), "Google Chrome"),
    "chrome-beta": ("Google\\Chrome Beta", ("google-chrome-beta",), "Google Chrome Beta"),
    "msedge": ("Microsoft\\Edge", ("microsoft-edge", "microsoft-edge-stable"), "Microsoft Edge"),
    "msedge-beta": ("Microsoft\\Edge Beta", ("microsoft-edge-beta",), "Microsoft Edge Beta"),
}
_VERSION = re.compile(r"\b(\d+)\.\d+\.\d+\.\d+\b")


def _installed_version(channel: str) -> str:
    """本机浏览器的版本文本：Windows 读注册表，其他系统运行浏览器的 --version。"""
    if channel not in _BROWSERS:
        return ""
    product, commands, app = _BROWSERS[channel]
    if sys.platform == "win32":
        import winreg

        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            with suppress(OSError), winreg.OpenKey(root, rf"Software\{product}\BLBeacon") as key:
                return str(winreg.QueryValueEx(key, "version")[0])
        return ""
    if sys.platform == "darwin":
        commands = (f"/Applications/{app}.app/Contents/MacOS/{app}",)
    for command in commands:
        with suppress(OSError, subprocess.SubprocessError):
            return subprocess.run(
                [command, "--version"], capture_output=True, text=True, timeout=10, check=True
            ).stdout
    return ""


@cache
def default_user_agent(channel: str = "chrome") -> str:
    """还没有浏览器会话时 HTTP 请求用的 UA：主版本取本机安装的浏览器，找不到时用保底版本。
    平台固定写 Windows，和免签名作品列表参数里的 Win32 一致。"""
    match = _VERSION.search(_installed_version(channel))
    major = match[1] if match else _FALLBACK_MAJOR
    agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )
    return f"{agent} Edg/{major}.0.0.0" if channel.startswith("msedge") else agent
