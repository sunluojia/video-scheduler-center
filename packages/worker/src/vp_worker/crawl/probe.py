"""video-probe：离线核对 TikTok 签名，或实地探测达人主页和作品列表能不能读。

    video-probe --signature-check               离线核对 X-Gnarly 签名，不联网、不用 crawl 依赖
    video-probe --handle tiktok                 用 HTTP 读主页和免签名作品列表
    video-probe --handle tiktok --listing api   先在浏览器里拦签名模板，再用签名接口读一页
    video-probe --handle tiktok --proxy socks5://user:pass@host:1080 --rounds 3

实地探测要装 crawl 可选依赖（uv sync --package vp-worker --extra crawl），签名核对不用。
"""

import argparse
import asyncio
import hashlib
import json
import tempfile
import time
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from vp_contract import DirectRoute, LineRoute, ProxyRoute
from vp_worker.crawl.tiktok import signing

SAMPLE_QUERY = (
    "aid=1988&app_name=tiktok_web&channel=tiktok_web&device_id=7714134513244227086"
    "&count=30&cursor=0&secUid=MS4wLjABAAAA&X-Dynosaur=probe&msToken=probe"
)
SAMPLE_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
)


def signature_check(
    template_url: str | None = None, user_agent: str = SAMPLE_AGENT
) -> dict[str, Any]:
    """按模板（默认用一段样例查询串）签一次名，再解开签名核对封装和查询串的摘要。"""
    if template_url is None:
        query, params = SAMPLE_QUERY, signing.SigningParams()
    else:
        query = signing.raw_query(template_url)
        params = signing.extract_signing_params(query)
    signed = signing.sign_query(query, user_agent, params=params)
    token = signing.query_param(signed, "X-Gnarly") or ""
    fields: dict[int, int | str] = {}
    magic_ok = False
    with suppress(ValueError, IndexError):
        magic_ok = signing.raw_bytes(token)[0] == 0x4B
        fields = signing.decode_gnarly(token)
    query_md5 = hashlib.md5(signing.signing_text(query).encode()).hexdigest()
    matches = fields.get(3) == query_md5
    return {
        "ok": magic_ok and matches,
        "magic_ok": magic_ok,
        "query_md5_matches": matches,
        "version": fields.get(9),
        "ubcode": fields.get(2),
        "sdk": fields.get(10),
    }


def route_of(proxy: str | None) -> LineRoute:
    """--proxy 写的代理地址转成线路；不写就是直连。"""
    if proxy is None:
        return DirectRoute()
    url = urlsplit(proxy)
    if url.scheme not in ("http", "https", "socks5", "socks5h") or not url.hostname or not url.port:
        raise ValueError(f"代理地址要写协议、主机和端口：{proxy}")
    return ProxyRoute.model_validate(
        {
            "kind": "proxy",
            "protocol": "socks5" if url.scheme.startswith("socks5") else url.scheme,
            "host": url.hostname,
            "port": url.port,
            "username": unquote(url.username) if url.username else None,
            "password": unquote(url.password) if url.password else None,
        }
    )


async def probe(
    handle: str, *, listing: str, proxy: str | None, rounds: int, channel: str
) -> list[dict[str, Any]]:
    """实地读几轮：主页，加上免签名或签名作品列表的第一页。"""
    from vp_worker.crawl.tiktok.clients import (
        CreatorListingClient,
        ListingTemplate,
        PostListingClient,
        ProfileClient,
    )
    from vp_worker.crawl.tiktok.errors import SiteError
    from vp_worker.crawl.tiktok.http import HttpSession, default_user_agent
    from vp_worker.crawl.tiktok.pages import PROFILE_URL
    from vp_worker.lines import proxy_url

    route = route_of(proxy)
    user_agent, cookies = default_user_agent(channel), {}
    template: ListingTemplate | None = None
    if listing == "api":
        from vp_worker.crawl.browsers.chromium import Browsers
        from vp_worker.crawl.tiktok.browser import capture_listing_template

        browsers = Browsers(channel, limit=1, warm_headless=False)
        try:
            with tempfile.TemporaryDirectory() as profile:
                async with browsers.open(Path(profile), route) as page:
                    template, visitor = await capture_listing_template(page, handle)
            user_agent, cookies = visitor.user_agent, visitor.cookies
        finally:
            await browsers.stop()
    http = HttpSession(await proxy_url(route))
    results = []
    try:
        for round_no in range(1, rounds + 1):
            started, result = time.monotonic(), {"round": round_no, "handle": handle}
            try:
                creator = await ProfileClient(http, user_agent, cookies).fetch(handle)
                result |= {"status_code": creator.status_code, "sec_uid": creator.sec_uid}
                result |= {"followers": creator.follower_count, "videos": creator.video_count}
                if template is not None:
                    referer = PROFILE_URL.format(handle=handle)
                    client = PostListingClient(http, template, referer=referer)
                    page = await client.fetch_page("0", sec_uid=creator.sec_uid)
                    result["items"] = len(page.get("itemList") or [])
                elif creator.sec_uid:
                    lister = CreatorListingClient(http, user_agent, cookies)
                    result["items"] = len(await lister.fetch_page(handle, creator.sec_uid))
                result["ok"] = "items" in result
            except SiteError as error:
                result |= {"ok": False, "error": error.reason}
            result["seconds"] = round(time.monotonic() - started, 2)
            results.append(result)
    finally:
        await http.close()
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="video-probe", description="离线核对 TikTok 签名，或实地探测达人主页和作品列表"
    )
    parser.add_argument("--signature-check", action="store_true", help="离线核对 X-Gnarly 签名")
    parser.add_argument("--template-url", help="核对签名时用这个作品列表地址做模板")
    parser.add_argument("--handle", default="tiktok")
    parser.add_argument("--listing", choices=("creator", "api"), default="creator")
    parser.add_argument("--proxy", help="经这个代理读，例如 socks5://user:pass@host:1080")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--chrome-channel", default="chrome")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    if args.rounds < 1:
        parser.error("--rounds 至少为 1")
    if args.signature_check:
        results: list[dict[str, Any]] = [signature_check(args.template_url)]
    else:
        try:
            results = asyncio.run(
                probe(
                    args.handle,
                    listing=args.listing,
                    proxy=args.proxy,
                    rounds=args.rounds,
                    channel=args.chrome_channel,
                )
            )
        except ModuleNotFoundError as error:
            parser.exit(1, f"实地探测要装 crawl 可选依赖（缺少 {error.name}）\n")
        except (OSError, ValueError) as error:
            results = [{"ok": False, "error": str(error)}]
    for result in results:
        print(
            json.dumps(result, ensure_ascii=False)
            if args.json
            else " ".join(f"{key}={value}" for key, value in result.items())
        )
    return 0 if all(result["ok"] for result in results) else 1
