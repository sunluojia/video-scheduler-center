"""在调用方打开的 Chrome 页面里读 TikTok：访客会话、页面数据、签名模板和作品列表。"""

import asyncio
import json
import re
from collections.abc import Awaitable
from contextlib import suppress
from datetime import UTC, datetime

from patchright.async_api import Error as BrowserError
from patchright.async_api import Page, Request, Response, Route

from vp_worker.crawl.tiktok.clients import (
    LIST_BUDGET_SECONDS,
    MAX_PAGES,
    ListingTemplate,
    PageCallback,
)
from vp_worker.crawl.tiktok.errors import Blocked, ListingError, ProxyUnreachable, SiteError
from vp_worker.crawl.tiktok.http import status_block, status_error
from vp_worker.crawl.tiktok.pages import (
    DATA_SCRIPT,
    HOME,
    ITEM_LIST,
    PROFILE_URL,
    Json,
    needs_login,
    request_cursor,
    scope,
)
from vp_worker.crawl.tiktok.session import BrowserSession
from vp_worker.crawl.tiktok.signing import extract_signing_params, raw_query
from vp_worker.crawl.tiktok.works import Listing, Post

# 签名里可能有原样的斜杠，所以前后都用 **。
_LISTING_ROUTE = f"**{ITEM_LIST}**"
_SCROLL = 2400
_NET_ERROR = re.compile(r"net::(ERR_[A-Z_]+)")
_PROXY_NET_ERRORS = frozenset(
    {"ERR_PROXY_CONNECTION_FAILED", "ERR_TUNNEL_CONNECTION_FAILED", "ERR_SOCKS_CONNECTION_FAILED"}
)
_TRANSIENT_NET_ERRORS = frozenset(
    {
        "ERR_TIMED_OUT",
        "ERR_CONNECTION_TIMED_OUT",
        "ERR_CONNECTION_RESET",
        "ERR_CONNECTION_CLOSED",
        "ERR_EMPTY_RESPONSE",
        "ERR_NETWORK_CHANGED",
    }
)
LOGIN_REQUIRED = "login_required"


async def page_cookies(page: Page) -> dict[str, str]:
    """TikTok 站点的 Cookie。"""
    cookies = await page.context.cookies(HOME)
    return {cookie.get("name", ""): cookie.get("value", "") for cookie in cookies}


async def read_browser_session(page: Page) -> BrowserSession:
    cookies = await page_cookies(page)
    agent = await page.evaluate("navigator.userAgent")
    version = re.search(r"Chrome/(\d+)", agent)
    return BrowserSession(
        cookies=cookies,
        user_agent=agent,
        browser=version[1] if version else "",
        obtained_at=datetime.now(UTC),
    )


async def read_page_data(page: Page) -> Json | None:
    return scope(await page.evaluate(DATA_SCRIPT))


def net_error(message: str, step: str) -> SiteError | None:
    """Chrome 报的网络错误（net::ERR_*）转成站点错误；不是网络错误时返回 None。"""
    if (match := _NET_ERROR.search(message)) is None:
        return None
    code = match[1]
    if code in _PROXY_NET_ERRORS:
        return ProxyUnreachable(f"{step}连不上代理：{code}")
    return SiteError(f"{step}失败：{code}", transient=code in _TRANSIENT_NET_ERRORS)


async def navigate(navigation: Awaitable[Response | None], step: str) -> Response | None:
    """等导航完成。网络错误转成站点错误，限流和代理认证失败按状态码报告。"""
    try:
        response = await navigation
    except BrowserError as error:
        if (failure := net_error(error.message, step)) is None:
            raise
        raise failure from error
    if response is not None and (
        blocked := status_block(response.status, response.headers.get("retry-after"), step)
    ):
        raise blocked
    return response


async def capture_listing_template(
    page: Page, handle: str, *, timeout: float = 15.0
) -> tuple[ListingTemplate, BrowserSession]:
    """打开达人主页，拦下页面发出的第一个作品列表请求，用它的参数做签名模板。"""
    captured: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def intercept(route: Route) -> None:
        if not captured.done():
            captured.set_result(route.request.url)
        await route.abort()

    await page.route(_LISTING_ROUTE, intercept)
    try:
        url = PROFILE_URL.format(handle=handle)
        await navigate(page.goto(url, wait_until="domcontentloaded"), "达人主页")
        try:
            async with asyncio.timeout(timeout):
                done, _ = await asyncio.wait({captured}, timeout=min(5.0, timeout / 2))
                if not done:
                    await page.mouse.wheel(0, _SCROLL)
                listing_url = await captured
        except TimeoutError:
            raise SiteError("未能拦截到作品列表参数模板") from None
    finally:
        with suppress(BrowserError):
            await page.unroute(_LISTING_ROUTE, intercept)
    query = raw_query(listing_url)
    session = await read_browser_session(page)
    template = ListingTemplate(
        query, session.user_agent, session.cookies, extract_signing_params(query)
    )
    return template, session


async def _response_body(response: Response, wait_page: float) -> bytes:
    """读作品列表正文；非 200 的响应直接报告，不读正文。"""
    if blocked := status_block(response.status, response.headers.get("retry-after"), "作品列表"):
        raise blocked
    if response.status != 200:
        raise status_error(response.status, "作品列表")
    try:
        async with asyncio.timeout(wait_page):
            return await response.body()
    except BrowserError as error:
        raise ListingError("作品列表正文读取失败") from error
    except TimeoutError:
        raise ListingError("作品列表正文读取超时", transient=True) from None


async def _read_pages(
    page: Page,
    replies: asyncio.Queue[Response | SiteError],
    listing: Listing,
    *,
    max_pages: int,
    wait_page: float,
    on_page: PageCallback | None,
) -> list[Post]:
    """边滚动边收页面请求的作品列表，直到能确定前 limit 条。

    第一次空正文时，还没读到第一页就重载主页，否则继续滚动；第二次空正文就报告。
    """
    empty_seen = idle = False
    read = accepted = 0
    while not listing.settled:
        if read == max_pages:
            raise ListingError(f"读了 {max_pages} 页还不能确定前 {listing.limit} 条")
        try:
            reply = await asyncio.wait_for(replies.get(), wait_page)
        except TimeoutError:
            if idle:
                raise ListingError("作品列表等待响应超时", transient=True) from None
            idle = True
            await page.mouse.wheel(0, _SCROLL)
            continue
        idle = False
        if isinstance(reply, SiteError):
            raise reply
        content = await _response_body(reply, wait_page)
        if not content:
            if empty_seen:
                raise ListingError("作品列表两次返回空正文（HTTP 200）", empty=True)
            empty_seen = True
            if listing.started:
                await page.mouse.wheel(0, _SCROLL)
            else:
                await navigate(page.reload(wait_until="domcontentloaded"), "达人主页")
            continue
        read += 1
        try:
            added = listing.add(request_cursor(reply.url), json.loads(content))
        except ValueError as error:
            raise ListingError(f"作品列表格式不对：{error!r}") from error
        if added:
            accepted += 1
            if on_page is not None:
                on_page(accepted, listing.candidate_count)
        if read < max_pages and not listing.settled:
            await page.mouse.wheel(0, _SCROLL)
    return listing.posts()


async def _shows_login_gate(page: Page) -> bool:
    with suppress(BrowserError):
        return needs_login(await page.evaluate("document.body.innerText"))
    return False


async def read_listing_via_browser(
    page: Page,
    handle: str,
    listing: Listing,
    *,
    max_pages: int = MAX_PAGES,
    budget: float = LIST_BUDGET_SECONDS,
    wait_page: float = 5.0,
    on_page: PageCallback | None = None,
) -> tuple[str | None, list[Post], BrowserSession]:
    """打开达人主页，收页面自己请求的作品列表，返回结论、作品和浏览器会话。

    达人要登录才能看作品时结论为 login_required。看到过作品列表 429 时，不论结果都按限流报告。
    """
    replies: asyncio.Queue[Response | SiteError] = asyncio.Queue()
    limited: Blocked | None = None

    def on_response(response: Response) -> None:
        nonlocal limited
        if ITEM_LIST in response.url:
            if response.status == 429 and limited is None:
                limited = status_block(429, response.headers.get("retry-after"), "作品列表")
            replies.put_nowait(response)

    def on_request_failed(request: Request) -> None:
        failure = net_error(request.failure or "", "作品列表请求")
        if ITEM_LIST in request.url and isinstance(failure, ProxyUnreachable):
            replies.put_nowait(failure)

    async def read() -> tuple[str | None, list[Post]]:
        try:
            async with asyncio.timeout(budget):
                url = PROFILE_URL.format(handle=handle)
                await navigate(page.goto(url, wait_until="domcontentloaded"), "达人主页")
                posts = await _read_pages(
                    page,
                    replies,
                    listing,
                    max_pages=max_pages,
                    wait_page=wait_page,
                    on_page=on_page,
                )
                return None, posts
        except Blocked:
            raise
        except (SiteError, TimeoutError) as error:
            if await _shows_login_gate(page):
                return LOGIN_REQUIRED, []
            if isinstance(error, TimeoutError):
                reason = f"{budget:g} 秒内没能确定前 {listing.limit} 条"
                raise ListingError(reason, transient=True) from None
            raise

    page.on("response", on_response)
    page.on("requestfailed", on_request_failed)
    try:
        conclusion, posts = await read()
        session = await read_browser_session(page)
    except (SiteError, BrowserError) as error:
        if limited is not None:
            raise limited from error
        raise
    finally:
        page.remove_listener("response", on_response)
        page.remove_listener("requestfailed", on_request_failed)
    if limited is not None:
        raise limited
    return conclusion, posts, session
