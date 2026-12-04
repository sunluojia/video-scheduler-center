"""媒体票据：采集或重新读作品页时拿到的视频直链，加上取链身份的 UA 和 token。

resolve 任务先等到有身份能借，再借一条采集线路，然后借身份（优先在这条线路上拿到会话的），
带身份的 Cookie 用 HTTP 读作品页，读不出页面数据时再用同一条线路打开 Chrome 读；不顺带拉视频。
"""

from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

from patchright.async_api import Error as BrowserError

from vp_contract import LineUse, MediaTicket, Outcome, ResolveWork
from vp_worker.crawl.browsers.chromium import Browsers
from vp_worker.crawl.failures import line_failure
from vp_worker.crawl.identity.pool import IdentityPool
from vp_worker.crawl.identity.store import Identity
from vp_worker.crawl.tiktok.browser import navigate, read_browser_session, read_page_data
from vp_worker.crawl.tiktok.errors import BlockedVideoPage, SiteError, VideoUnavailable
from vp_worker.crawl.tiktok.http import HttpSessionPool, cookie_header, status_block, status_error
from vp_worker.crawl.tiktok.pages import Json, media_of, scope_in_html, video_access_notice
from vp_worker.crawl.tiktok.session import BrowserSession
from vp_worker.job import Job, TaskGone
from vp_worker.lines import Line

LINK_TTL = timedelta(minutes=10)
"""直链里没写过期时间时，按拿到后 10 分钟算。"""
EXPIRY_PARAMS = ("expire", "x-expires")


def media_ticket(
    urls: list[str], session: BrowserSession, identity_id: str, node_id: str
) -> MediaTicket:
    """票据按直链和会话里先过期的那个算。"""
    stamps = [
        int(value)
        for url in urls
        for name in EXPIRY_PARAMS
        for value in parse_qs(urlsplit(url).query).get(name, [])
        if value.isdigit()
    ]
    links = datetime.fromtimestamp(min(stamps), UTC) if stamps else datetime.now(UTC) + LINK_TTL
    return MediaTicket(
        urls=urls,
        user_agent=session.user_agent,
        tt_chain_token=session.token or "",
        identity_id=identity_id,
        node_id=node_id,
        expires_at=min(links, session.expires_at),
    )


class Resolver:
    def __init__(
        self,
        pool: IdentityPool,
        http: HttpSessionPool,
        browsers: Browsers,
        *,
        node_id: str,
        max_video_height: int,
    ) -> None:
        self._pool, self._http, self._browsers = pool, http, browsers
        self._node_id, self._max_video_height = node_id, max_video_height

    async def resolve(self, job: Job) -> dict[str, Any]:
        """重新读作品页换一张票据。视频已删除、私密或受限时不再重试。"""
        work = ResolveWork.model_validate(job.payload)
        await self._pool.wait_ready()
        async with (
            job.lines.lease(
                LineUse.CRAWL, attempt_id=job.task.attempt_id, avoid=job.task.avoid
            ) as line,
            self._pool.borrow(prefer_line=line.grant.line) as (identity, borrowed),
        ):
            try:
                urls, session = await self._media(line, identity, borrowed, work)
            except VideoUnavailable as error:
                line.report(Outcome.NORMAL)
                raise TaskGone(error.reason, code=error.code) from error
            except (SiteError, BrowserError) as error:
                raise await line_failure(line, error) from error
            line.report(Outcome.NORMAL)
            self._pool.succeeded(identity)
        ticket = media_ticket(urls, session, identity.id, self._node_id)
        return ticket.model_dump(mode="json")

    async def _media(
        self, line: Line, identity: Identity, session: BrowserSession, work: ResolveWork
    ) -> tuple[list[str], BrowserSession]:
        """先用借出时的会话以 HTTP 读作品页，读不出页面数据再开浏览器；返回直链和取链用的会话。"""
        proxy = await line.proxy_url()
        headers = {"user-agent": session.user_agent, "cookie": cookie_header(session.cookies)}
        async with self._http.acquire(proxy, line.grant.line) as http:
            try:
                response = await http.get(
                    work.url, headers=headers, timeout=30, step="作品页", body_status=200
                )
            except SiteError:
                await self._http.discard(proxy, line.grant.line)  # 出过错的连接不再复用
                raise
        if blocked := status_block(response.status, response.headers.get("retry-after"), "作品页"):
            raise blocked
        if response.status == 200:
            with suppress(ValueError, BlockedVideoPage):
                return self._candidates(scope_in_html(response.text), work.platform_id), session
        return await self._browse(line, identity, work)

    async def _browse(
        self, line: Line, identity: Identity, work: ResolveWork
    ) -> tuple[list[str], BrowserSession]:
        """用同一条线路打开 Chrome 读作品页，顺带换上浏览器里的新会话。"""
        async with (
            self._pool.browser(identity) as profile,
            self._browsers.open(profile, line.grant.route) as page,
        ):
            response = await navigate(page.goto(work.url, wait_until="domcontentloaded"), "作品页")
            if response is not None and (response.status == 403 or response.status >= 500):
                raise status_error(response.status, "作品页")
            try:
                urls = self._candidates(await read_page_data(page), work.platform_id)
            except ValueError as error:
                notice = ""
                with suppress(BrowserError):
                    notice = await page.evaluate("document.body?.innerText ?? ''")
                if reason := video_access_notice(notice):
                    raise VideoUnavailable(reason) from error
                raise SiteError(str(error)) from error
            session = await read_browser_session(page)
        self._pool.renew(identity, session, line.grant.line)
        return urls, session

    def _candidates(self, data: Json | None, work_id: str) -> list[str]:
        if data is None:
            raise ValueError("作品页没有页面数据，可能停在了挑战页")
        urls = media_of(data, work_id, self._max_video_height)
        if not urls:
            raise ValueError("作品页里没有媒体地址")
        return urls
