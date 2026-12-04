"""本机 Chrome：用 patchright（去掉自动化痕迹的 Playwright）按它推荐的方式启动——本机 Chrome、
有界面、不改窗口大小、不改 UA，指纹就是一台普通电脑上的 Chrome。每个身份一个资料目录，
Cookie 跟着资料目录走。

同一资料目录同时只开一个 Chrome，同时开着的 Chrome 不超过 limit 个。读页面时挡掉图片、字体和
媒体，不顺带拉视频；预热只为拿 Cookie，可以用无头（UA 换回正常写法，和有界面时一致）。
"""

import asyncio
import shutil
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from patchright.async_api import BrowserType, Page, Playwright, Route, async_playwright
from patchright.async_api import Error as BrowserError

from vp_contract import LineRoute, ProxyRoute
from vp_worker.aio import settle
from vp_worker.crawl.browsers.relay import relay
from vp_worker.crawl.tiktok.browser import navigate, read_browser_session
from vp_worker.crawl.tiktok.errors import Blocked, SiteError
from vp_worker.crawl.tiktok.pages import DATA_ID, HOME, is_media_url
from vp_worker.crawl.tiktok.session import BrowserSession

BLOCKED_RESOURCES = frozenset({"image", "media", "font"})
"""读页面时不加载的资源。"""
FETCHES = frozenset({"document", "fetch", "xhr"})
WARM_TIMEOUT_MS = 45_000


class Browsers:
    def __init__(self, channel: str, *, limit: int, warm_headless: bool) -> None:
        self._channel = channel
        self._slots = asyncio.Semaphore(limit)
        self._profiles: defaultdict[Path, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._warm_headless = warm_headless
        self._starting = asyncio.Lock()
        self._playwright: Playwright | None = None
        self._headless_agent: str | None = None

    @asynccontextmanager
    async def open(
        self, profile: Path, route: LineRoute, *, headless: bool = False, lean: bool = True
    ) -> AsyncIterator[Page]:
        """在这条线路上用身份的资料目录开一个 Chrome，退出即关浏览器和转发口。
        lean 时挡掉图片、字体和媒体。转发口看到上游代理 407 时，页面上的失败按代理认证失败报告。"""
        async with self._profiles[profile], self._slots, relay(route) as relayed:
            chromium = await self._chromium()
            options: dict[str, Any] = {}
            if relayed.server is None:
                options["args"] = ["--no-proxy-server"]  # 直连也不走系统代理和 PAC
            else:
                options["proxy"] = {"server": relayed.server}
            if isinstance(route, ProxyRoute) and route.dynamic:
                options["service_workers"] = "block"
            if headless:
                options["user_agent"] = await self._agent()
            context = await chromium.launch_persistent_context(
                profile, channel=self._channel, headless=headless, no_viewport=True, **options
            )
            try:
                if lean:
                    await context.route("**/*", _lean)
                page = context.pages[0] if context.pages else await context.new_page()
                yield page
            except (SiteError, BrowserError) as error:
                if relayed.auth_failed:
                    raise Blocked("proxy_auth", 407, "浏览器经代理认证失败（407）") from error
                raise
            finally:
                await settle(context.close())

    async def warm(self, profile: Path, route: LineRoute) -> BrowserSession:
        """打开首页等页面数据出现，读出访客会话；拿没拿到 token 由调用方判断。"""
        async with self.open(profile, route, headless=self._warm_headless, lean=False) as page:
            await navigate(
                page.goto(HOME, wait_until="domcontentloaded", timeout=WARM_TIMEOUT_MS), "首页"
            )
            await page.wait_for_selector(f"#{DATA_ID}", state="attached", timeout=WARM_TIMEOUT_MS)
            return await read_browser_session(page)

    async def remove_profile(self, profile: Path) -> None:
        """等用着这个资料目录的 Chrome 关掉，再删掉目录。"""
        async with self._profiles[profile]:
            await asyncio.to_thread(shutil.rmtree, profile, ignore_errors=True)
        self._profiles.pop(profile, None)

    async def stop(self) -> None:
        if self._playwright is not None:
            playwright, self._playwright = self._playwright, None
            await playwright.stop()

    async def _chromium(self) -> BrowserType:
        async with self._starting:
            if self._playwright is None:
                self._playwright = await async_playwright().start()
        return self._playwright.chromium

    async def _agent(self) -> str:
        """无头 Chrome 的 UA 带 HeadlessChrome，换回正常写法；版本和系统取本机 Chrome 的。"""
        if self._headless_agent is None:
            browser = await (await self._chromium()).launch(channel=self._channel, headless=True)
            try:
                page = await browser.new_page()
                agent: str = await page.evaluate("navigator.userAgent")
            finally:
                await browser.close()
            self._headless_agent = agent.replace("HeadlessChrome", "Chrome")
        return self._headless_agent


async def _lean(route: Route) -> None:
    """挡掉图片、字体和媒体，以及直接请求媒体地址的页面和接口请求；
    脚本也放在 CDN 上，照常加载。"""
    request = route.request
    kind = request.resource_type
    blocked = kind in BLOCKED_RESOURCES or (kind in FETCHES and is_media_url(request.url))
    with suppress(BrowserError):  # 标签页关闭时，挂着的请求也已经结束
        await (route.abort() if blocked else route.continue_())
