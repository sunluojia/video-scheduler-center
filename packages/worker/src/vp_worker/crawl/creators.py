"""crawl 任务：读达人资料和截止时间前最新的几条作品，视频顺带开好媒体票据。

先等到有身份能借，再借一条采集线路，然后借身份（优先在这条线路上拿到会话的），逐级读取，
读到结论就停：
1. HTTP 读服务端渲染的达人主页：资料、账号状态（不存在或封禁、私密）和 secUid；
   主页显示没有作品时不再读列表（可以关掉）；
2. 免签名的作品列表接口：只回最新一批，够确定前几条就直接用；接口读不出时转下一级，
   近来多半读不出时直接跳过（见 unsigned.py）；
3. 签名的作品列表接口：用浏览器里拦下的请求做模板，换游标重新签名后逐页读（模板按身份和线路缓存）；
4. 都不行才在浏览器里打开主页，收页面自己请求的作品列表。
线路的表现和作品列表读得怎么样记在租约上，归还时报给中枢；列表连续读空算身份的一次失败。
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from cachetools import LRUCache
from patchright.async_api import Error as BrowserError
from patchright.async_api import Page

from vp_contract import (
    CrawlConclusion,
    CrawlCreator,
    CrawledProfile,
    CrawledWork,
    CrawlResult,
    LineUse,
    ListingResult,
    Outcome,
    WorkKind,
)
from vp_worker.crawl.browsers.chromium import Browsers
from vp_worker.crawl.failures import line_failure
from vp_worker.crawl.identity.pool import IdentityPool
from vp_worker.crawl.identity.store import Identity
from vp_worker.crawl.tickets import media_ticket
from vp_worker.crawl.tiktok.browser import (
    LOGIN_REQUIRED,
    capture_listing_template,
    read_listing_via_browser,
)
from vp_worker.crawl.tiktok.clients import (
    CreatorListingClient,
    ListingTemplate,
    PostListingClient,
    ProfileClient,
    read_post_listing,
)
from vp_worker.crawl.tiktok.errors import BrowserFallbackNeeded, ListingError, SiteError
from vp_worker.crawl.tiktok.http import HttpSession, HttpSessionPool
from vp_worker.crawl.tiktok.pages import PROFILE_URL, CreatorProfile
from vp_worker.crawl.tiktok.session import BrowserSession
from vp_worker.crawl.tiktok.works import CREATOR_BATCH_LIMIT, Listing, Post, select_creator_works
from vp_worker.crawl.unsigned import UnsignedGate
from vp_worker.job import Job
from vp_worker.lines import Line

log = structlog.stdlib.get_logger(__name__)

TEMPLATE_LIMIT = 64
"""签名模板最多缓存这么多个（按身份、线路和会话），超出时淘汰最久没用的。"""

type TemplateKey = tuple[str, str, str | None]


class CreatorCrawler:
    def __init__(
        self,
        pool: IdentityPool,
        http: HttpSessionPool,
        browsers: Browsers,
        *,
        node_id: str,
        max_video_height: int,
        skip_empty_profile: bool,
    ) -> None:
        self.pool, self.http, self.browsers = pool, http, browsers
        self.node_id, self.max_video_height = node_id, max_video_height
        self.skip_empty_profile = skip_empty_profile
        self.templates: LRUCache[TemplateKey, ListingTemplate] = LRUCache(TEMPLATE_LIMIT)
        self.unsigned = UnsignedGate()

    async def crawl(self, job: Job) -> dict[str, Any]:
        order = CrawlCreator.model_validate(job.payload)
        await self.pool.wait_ready()
        async with (
            job.lines.lease(
                LineUse.CRAWL, attempt_id=job.task.attempt_id, avoid=job.task.avoid
            ) as line,
            self.pool.borrow(prefer_line=line.grant.line) as (identity, session),
        ):
            reading = _Reading(self, job, order, identity, session, line)
            proxy = await line.proxy_url()
            try:
                async with self.http.acquire(proxy, line.grant.line) as http:
                    result = await reading.run(http)
            except (SiteError, BrowserError) as error:
                await self.http.discard(proxy, line.grant.line)  # 出过错的连接不再复用
                failure = await line_failure(line, error, listing=reading.listing)
                if line.release.listing_result == ListingResult.EMPTY_RESPONSE:
                    self.pool.strike(identity, "作品列表连续返回空正文")
                raise failure from error
            reading.settle(result)
        return result.model_dump(mode="json")


class _Reading:
    """一次采集的读取过程：每一级是一个方法，读到结论就返回，读不出再往下一级。"""

    def __init__(
        self,
        crawler: CreatorCrawler,
        job: Job,
        order: CrawlCreator,
        identity: Identity,
        session: BrowserSession,
        line: Line,
    ) -> None:
        self._crawler, self._job, self._identity, self._line = crawler, job, identity, line
        self._handle, self._cutoff, self._limit = order.handle, order.cutoff, order.max_works
        self._session = session
        """读列表用的会话：借出时的那个，浏览器里拿到新会话时换上，票据用它。"""
        self.listing = False
        """已经在读作品列表了：这时出的错算列表读取失败。"""

    async def run(self, http: HttpSession) -> CrawlResult:
        creator = await self._profile(http)
        if creator.is_gone:
            return CrawlResult(conclusion=CrawlConclusion.NOT_FOUND, reason="账号不存在或已封禁")
        if creator.unique_id is None:
            raise SiteError(f"主页没有账号资料（statusCode={creator.status_code}）")
        if creator.unique_id.casefold() != self._handle.casefold():
            raise SiteError(f"主页账号是 {creator.unique_id}，不是 {self._handle}")
        profile = CrawledProfile(
            handle=creator.unique_id,
            url=PROFILE_URL.format(handle=creator.unique_id),
            nickname=creator.nickname or None,
            platform_user_id=creator.user_id,
        )
        if creator.is_private:
            return CrawlResult(conclusion=CrawlConclusion.PRIVATE, profile=profile)
        if creator.video_count == 0 and self._crawler.skip_empty_profile:
            return CrawlResult(conclusion=CrawlConclusion.OK, profile=profile)
        self.listing = True
        self._job.progress["stage"] = "listing"
        posts = await self._unsigned(http, creator)
        if posts is None:
            try:
                posts = await self._signed(http, creator)
            except BrowserFallbackNeeded:
                posts = await self._browser()
        if posts is None:
            return CrawlResult(conclusion=CrawlConclusion.LOGIN_REQUIRED, profile=profile)
        return CrawlResult(conclusion=CrawlConclusion.OK, profile=profile, works=self._works(posts))

    def settle(self, result: CrawlResult) -> None:
        """读出了结论：记线路的表现；列表读全了，身份的失败次数清零。"""
        line = self._line
        match result.conclusion:
            case CrawlConclusion.OK if self.listing:
                detail = None if result.works else "作品列表完整，没有符合条件的作品"
                line.report(Outcome.NORMAL, detail, listing_result=ListingResult.COMPLETE)
                self._crawler.pool.succeeded(self._identity)
            case CrawlConclusion.OK:
                line.report(Outcome.NORMAL, "主页显示没有作品")
            case CrawlConclusion.LOGIN_REQUIRED:
                line.report(
                    Outcome.SUSPECT, "作品列表需要登录", listing_result=ListingResult.READ_FAILED
                )
            case _:
                line.report(Outcome.NORMAL)

    async def _profile(self, http: HttpSession) -> CreatorProfile:
        """第一级：服务端渲染的达人主页。"""
        self._job.progress["stage"] = "profile"
        client = ProfileClient(http, self._session.user_agent, cookies=self._session.cookies)
        return await client.fetch(self._handle)

    async def _unsigned(self, http: HttpSession, creator: CreatorProfile) -> list[Post] | None:
        """第二级：免签名接口只回一批，够确定前几条时直接用；不够或拿不准时返回 None。
        接口本身读不出（空正文、非 JSON、失败状态、格式不对）也返回 None，转签名接口：
        签名接口读成了，说明线路和身份没事，只是这个接口在收紧。成败记到熔断上。"""
        gate = self._crawler.unsigned
        if self._limit > CREATOR_BATCH_LIMIT or not creator.sec_uid or not gate.admit():
            return None
        client = CreatorListingClient(http, self._session.user_agent, self._session.cookies)
        try:
            items = await client.fetch_page(self._handle, creator.sec_uid)
            posts = select_creator_works(
                items,
                cutoff=self._cutoff,
                limit=self._limit,
                max_video_height=self._crawler.max_video_height,
            )
        except (ListingError, ValueError) as error:
            log.info("免签名作品列表没读成，改用签名接口", handle=self._handle, reason=str(error))
            gate.record(ok=False)
            return None
        gate.record(ok=True)
        if posts is not None:
            self._progress(1, len(posts))
        return posts

    async def _signed(self, http: HttpSession, creator: CreatorProfile) -> list[Post]:
        """第三级：签名接口逐页读。没有缓存的模板（或没有 secUid 可替换）时先在浏览器里拦一个。"""
        templates = self._crawler.templates
        key = (self._identity.id, self._line.grant.line, self._session.token)
        template = templates.get(key) if creator.sec_uid else None
        if template is None:
            async with self._page() as page:
                template, session = await capture_listing_template(page, self._handle)
            self._renew(session)
            templates[self._identity.id, self._line.grant.line, session.token] = template
        client = PostListingClient(http, template, referer=PROFILE_URL.format(handle=self._handle))
        return await read_post_listing(
            client, self._listing(), sec_uid=creator.sec_uid, on_page=self._progress
        )

    async def _browser(self) -> list[Post] | None:
        """最后一级：浏览器里打开主页，收页面自己请求的作品列表；要登录才能看时返回 None。"""
        async with self._page() as page:
            conclusion, posts, session = await read_listing_via_browser(
                page, self._handle, self._listing(), on_page=self._progress
            )
        self._renew(session)
        return None if conclusion == LOGIN_REQUIRED else posts

    @asynccontextmanager
    async def _page(self) -> AsyncIterator[Page]:
        """在借来的线路上用身份的资料目录开浏览器，开着时占住这个资料目录。"""
        crawler = self._crawler
        async with (
            crawler.pool.browser(self._identity) as profile,
            crawler.browsers.open(profile, self._line.grant.route) as page,
        ):
            yield page

    def _renew(self, session: BrowserSession) -> None:
        if self._crawler.pool.renew(self._identity, session, self._line.grant.line):
            self._session = session

    def _listing(self) -> Listing:
        self._progress(0, 0)
        return Listing(self._cutoff, self._limit, self._crawler.max_video_height)

    def _progress(self, pages: int, works: int) -> None:
        self._job.progress.update(pages=pages, works=works)

    def _works(self, posts: list[Post]) -> list[CrawledWork]:
        return [
            CrawledWork(
                position=position,
                platform_id=post.id,
                url=post.url,
                kind=WorkKind.PHOTO if post.photo else WorkKind.VIDEO,
                published_at=post.published_at,
                description=post.description,
                topics=post.topics,
                duration_seconds=post.duration_seconds,
                ticket=media_ticket(
                    post.media, self._session, self._identity.id, self._crawler.node_id
                )
                if post.media
                else None,
            )
            for position, post in enumerate(posts, 1)
        ]
