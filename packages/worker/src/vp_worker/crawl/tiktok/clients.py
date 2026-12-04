"""TikTok 网页接口的 HTTP 客户端：达人主页、免签名作品列表和签名作品列表。"""

import asyncio
import json
import random
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode, urljoin

from vp_worker.crawl.tiktok import signing
from vp_worker.crawl.tiktok.errors import BrowserFallbackNeeded, ListingError, SiteError
from vp_worker.crawl.tiktok.http import HttpSession, cookie_header, response_block, status_error
from vp_worker.crawl.tiktok.pages import (
    HOME,
    ITEM_LIST,
    PROFILE_URL,
    CreatorProfile,
    Json,
    parse_profile,
)
from vp_worker.crawl.tiktok.signing import SigningParams
from vp_worker.crawl.tiktok.works import CREATOR_BATCH_LIMIT, Listing, Post

CREATOR_ITEM_LIST = "https://www.tiktok.com/api/creator/item_list/"
POST_ITEM_LIST = urljoin(HOME, ITEM_LIST)
DEFAULT_COUNT = 30
MAX_COUNT = 35
MAX_PAGES = 10
LIST_BUDGET_SECONDS = 30.0
BAD_PARAM_STATUS_CODE = 10201

type PageCallback = Callable[[int, int], None]
"""读完一页：已读页数和目前能选出的作品数。"""


def generate_device_id() -> str:
    return str(random.randint(10**18, 10**19 - 1))


@dataclass
class ProfileClient:
    session: HttpSession
    user_agent: str
    cookies: Mapping[str, str] | None = None
    timeout: float = 25.0
    language: str = "en-US"

    async def fetch(self, handle: str) -> CreatorProfile:
        """读达人主页，一般的 HTTP 失败重试一次。"""
        step = "达人主页"
        headers = {
            "user-agent": self.user_agent,
            "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "accept-language": f"{self.language},en;q=0.8",
        }
        if cookie := cookie_header(self.cookies):
            headers["cookie"] = cookie
        retried = False
        while True:
            response = await self.session.get(
                PROFILE_URL.format(handle=handle), headers=headers, timeout=self.timeout, step=step
            )
            body = response.body if response.status != 200 else b""
            if blocked := response_block(response.status, response.headers, step, body):
                raise blocked
            if response.status == 200:
                break
            if retried:
                raise status_error(response.status, step)
            retried = True
        profile = parse_profile(response.text)
        if profile is not None and (profile.unique_id or profile.is_gone or profile.is_private):
            return profile
        if blocked := response_block(response.status, response.headers, step, response.body):
            raise blocked
        if profile is None:
            raise SiteError("达人主页没有页面数据（可能停在挑战页或改版）")
        return profile


@dataclass
class CreatorListingClient:
    """免签名的作品列表接口，一次只回最新的一批。"""

    session: HttpSession
    user_agent: str
    cookies: Mapping[str, str]
    timeout: float = 25.0
    region: str = "US"
    language: str = "en-US"
    empty_delays: tuple[float, ...] = (0.8,)
    """读到空正文后每次重试前等多久。只补试一次，躲开偶发的抖动；还是空就算读空，
    让任务换线路和身份重来，不占着它们干等。"""

    def build_url(self, sec_uid: str, *, count: int = CREATOR_BATCH_LIMIT) -> str:
        query = urlencode(
            {
                "aid": "1988",
                "app_name": "tiktok_web",
                "channel": "tiktok_web",
                "app_language": "en",
                "language": "en",
                "webcast_language": "en",
                "browser_language": self.language,
                "browser_name": "Mozilla",
                "browser_online": "true",
                "cookie_enabled": "true",
                "browser_platform": "Win32",
                "browser_version": "5.0 (Windows)",
                "os": "windows",
                "count": str(min(count, CREATOR_BATCH_LIMIT)),
                "cursor": str(int(time.time() * 1000)),
                "device_id": generate_device_id(),
                "device_platform": "web_pc",
                "focus_state": "true",
                "is_page_visible": "true",
                "from_page": "user",
                "history_len": "2",
                "is_fullscreen": "false",
                "region": self.region,
                "screen_height": "1080",
                "screen_width": "1920",
                "secUid": sec_uid,
                "type": "1",
                "tz_name": "UTC",
            }
        )
        return f"{CREATOR_ITEM_LIST}?{query}"

    async def fetch_page(self, handle: str, sec_uid: str) -> list[object]:
        """读一批作品。500 重试一次；空正文按 empty_delays 稍等再试，还是空就算读空。"""
        step = "作品列表"
        headers = {
            "user-agent": self.user_agent,
            "referer": PROFILE_URL.format(handle=handle),
            "accept": "application/json",
        }
        if cookies := cookie_header(self.cookies):
            headers["cookie"] = cookies
        empty_delays = iter(self.empty_delays)
        retried_500 = False
        while True:
            response = await self.session.get(
                self.build_url(sec_uid), headers=headers, timeout=self.timeout, step=step
            )
            if blocked := response_block(response.status, response.headers, step, response.body):
                raise blocked
            if response.status == 500 and not retried_500:
                retried_500 = True
                continue
            if not response.is_empty_ok:
                break
            delay = next(empty_delays, None)
            if delay is None:
                raise ListingError("免签名作品列表连续返回空正文（HTTP 200）", empty=True)
            await asyncio.sleep(delay)
        if response.status != 200:
            raise status_error(response.status, "免签名作品列表")
        try:
            payload = json.loads(response.body)
        except ValueError as error:
            raise ListingError("免签名作品列表返回非 JSON 正文") from error
        if not isinstance(payload, dict) or payload.get("statusCode", 0) not in (0, "0"):
            raise ListingError("免签名作品列表返回失败状态或非对象")
        items = payload.get("itemList")
        if items is None:
            return []
        if not isinstance(items, list):
            raise ListingError("免签名作品列表缺少有效的 itemList")
        return items


@dataclass(frozen=True)
class ListingTemplate:
    """浏览器发出的作品列表请求：原样查询串和签它时用的身份。"""

    raw_query: str
    user_agent: str
    cookies: dict[str, str]
    signing_params: SigningParams


@dataclass
class PostListingClient:
    """签名的作品列表接口，按模板换游标和 secUid 后重新签名。"""

    session: HttpSession
    template: ListingTemplate
    referer: str
    timeout: float = 30.0
    empty_delays: tuple[float, ...] = (1.0,)
    """补过 device_id 还是空正文时，每次重试前等多久；和免签名接口一样只补试一次。"""

    def build_url(
        self,
        cursor: str,
        *,
        count: int = DEFAULT_COUNT,
        sec_uid: str | None = None,
        device_id: str | None = None,
    ) -> str:
        query = signing.replace_param(self.template.raw_query, "count", str(min(count, MAX_COUNT)))
        query = signing.replace_param(query, "cursor", quote(cursor, safe=""))
        if sec_uid is not None:
            query = signing.replace_param(query, "secUid", quote(sec_uid, safe=""))
        if device_id is not None:
            query = signing.replace_param(query, "device_id", quote(device_id, safe=""))
        signed = signing.sign_query(
            query, self.template.user_agent, params=self.template.signing_params
        )
        return f"{POST_ITEM_LIST}?{signed}"

    async def fetch_page(
        self, cursor: str, *, sec_uid: str | None = None, count: int = DEFAULT_COUNT
    ) -> Json:
        """读一页。空正文先补 device_id，再按 empty_delays 稍等重试，还是空就算读空；
        其他失败重试一次后改用浏览器。"""
        step = "作品列表"
        headers = {
            "user-agent": self.template.user_agent,
            "cookie": cookie_header(self.template.cookies),
            "referer": self.referer,
            "accept": "application/json, text/plain, */*",
        }
        has_device_id = bool(signing.query_param(self.template.raw_query, "device_id"))
        device_id = None
        empty_delays = iter(self.empty_delays)
        retried = False
        while True:
            url = self.build_url(cursor, count=count, sec_uid=sec_uid, device_id=device_id)
            response = await self.session.get(url, headers=headers, timeout=self.timeout, step=step)
            if blocked := response_block(response.status, response.headers, step, response.body):
                raise blocked
            if response.is_empty_ok:
                if not has_device_id and device_id is None:
                    device_id = generate_device_id()
                    continue
                delay = next(empty_delays, None)
                if delay is None:
                    raise ListingError("签名作品列表连续返回空正文（HTTP 200）", empty=True)
                await asyncio.sleep(delay)
                continue
            payload: Any = None
            if response.status in (200, 400):
                with suppress(ValueError):
                    payload = json.loads(response.body)
            if (
                response.status == 400
                and isinstance(payload, dict)
                and payload.get("statusCode") == BAD_PARAM_STATUS_CODE
            ):
                raise ListingError("签名作品列表参数错误（statusCode=10201）")
            if response.status != 200:
                reason = f"签名作品列表 HTTP {response.status}"
            elif not isinstance(payload, dict) or payload.get("statusCode", 0) not in (0, "0"):
                reason = "签名作品列表返回非 JSON 对象或失败状态"
            else:
                return payload
            if retried:
                raise BrowserFallbackNeeded(reason)
            retried = True


def _next_cursor(page: Json, seen: set[str]) -> str:
    """有下一页时返回没读过的游标，末页返回空串；游标缺失、为 0 或读过时格式不对。"""
    if not page.get("hasMore"):
        return ""
    cursor = page.get("cursor")
    if type(cursor) not in (int, str) or str(cursor) in ("", "0") or str(cursor) in seen:
        raise ValueError("作品列表缺少可继续分页的游标")
    return str(cursor)


async def read_post_listing(
    client: PostListingClient,
    listing: Listing,
    *,
    sec_uid: str | None = None,
    max_pages: int = MAX_PAGES,
    budget: float = LIST_BUDGET_SECONDS,
    on_page: PageCallback | None = None,
) -> list[Post]:
    """用签名接口逐页读，直到能确定前 limit 条。
    格式不对的页重读一次，还不对就改用浏览器；坏页不会留在列表里。"""
    deadline = time.monotonic() + budget
    out_of_time = f"{budget:g} 秒内没能确定前 {listing.limit} 条"

    async def fetch(cursor: str) -> Json:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ListingError(out_of_time, transient=True)
        try:
            async with asyncio.timeout(remaining):
                return await client.fetch_page(cursor, sec_uid=sec_uid)
        except TimeoutError:
            raise ListingError(out_of_time, transient=True) from None

    async def read_page(cursor: str) -> str:
        malformed: ValueError | None = None
        for _ in range(2):
            page = await fetch(cursor)
            try:
                next_cursor = _next_cursor(page, listing.cursors)
                listing.add(cursor, page)
                return next_cursor
            except ValueError as error:
                malformed = error
        raise BrowserFallbackNeeded(f"签名作品列表格式不对：{malformed}")

    pages, cursor = 0, "0"
    while not listing.settled:
        if pages == max_pages:
            raise ListingError(f"读了 {max_pages} 页还不能确定前 {listing.limit} 条")
        cursor = await read_page(cursor)
        pages += 1
        if on_page is not None:
            on_page(pages, listing.candidate_count)
    return listing.posts()
