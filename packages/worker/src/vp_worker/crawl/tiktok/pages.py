"""TikTok 页面数据的解析：达人资料、作品页的媒体地址，以及登录、私密和封锁提示。

主页和作品页的数据在 __UNIVERSAL_DATA_FOR_REHYDRATION__ 脚本里；作品列表由页面自己请求
/api/post/item_list/。2026-11-19 实测：第一页的请求游标是 0，之后每页的请求游标等于上一页
返回的 cursor；普通作品严格按发布时间倒序，置顶作品只在第一页出现、带 isPinnedItem，
不会在后面按时间再出现一次。
"""

import json
import re
from dataclasses import dataclass, field
from math import inf
from operator import itemgetter
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from vp_worker.crawl.tiktok.errors import BlockedVideoPage, NoPlaybackAddress, VideoUnavailable

HOME = "https://www.tiktok.com/"
PROFILE_URL = "https://www.tiktok.com/@{handle}"
DATA_ID = "__UNIVERSAL_DATA_FOR_REHYDRATION__"
DATA_SCRIPT = f"document.getElementById('{DATA_ID}')?.textContent"
ITEM_LIST = "/api/post/item_list/"
DEFAULT_MAX_VIDEO_HEIGHT = 540
MEDIA_CDN_HOSTS = (
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokcdn-eu.com",
    "tiktokv.com",
    "tiktokv.us",
    "byteoversea.com",
    "ibytedtos.com",
    "muscdn.com",
)
_MEDIA_EXTENSIONS = (".mp4", ".m4v", ".webm", ".m3u8", ".mpd", ".m4s", ".ts")
_MEDIA_PATHS = ("/video/tos/", "/aweme/v1/play/", "/aweme/v1/playwm/")
USER_GONE = 10221
"""账号不存在或已封禁（statusMsg 为 user banned），两者分不开。"""
GONE_STATUS_CODES = (USER_GONE, 209002)
"""主页缺少账号资料时直接按不可用账号处理的状态码，不误判成线路风控。"""
USER_PRIVATE = 10222
ITEM_GONE = 10204
"""作品不存在（item doesn't exist）。"""
ITEM_PRIVATE = (10216, USER_PRIVATE)
"""私密作品、私密账号。"""
VIDEO_LOGIN_REQUIRED = "视频需登录查看"
VIDEO_PRIVATE = "视频需关注或为私密视频"
AUDIENCE_CONTROLS = "this creator turned on audience controls"
"""达人开启受众控制时主页上的提示；这类达人要登录才能看作品。"""

_DATA = re.compile(rf'<script id="{DATA_ID}"[^>]*>(.*?)</script>', re.S)
_RESOLUTION_LABEL = re.compile(r"(?:^|[_-])([1-9][0-9]{2,3})p?(?=$|[_-])", re.IGNORECASE)
_PROFILE_LOGIN_PROMPT = re.compile(
    r"\b(?:log ?in|sign ?in) to (?:watch|view|see) this creator's (?:videos|posts)\b"
)
_VIDEO_LOGIN_PROMPT = re.compile(
    r"\b(?:log ?in|sign ?in) to (?:watch|view|see) this (?:video|post|content)\b"
    r"|\bthis (?:video|post|content) is age[- ]restricted\b"
)
_VIDEO_PRIVATE_PROMPT = re.compile(
    r"\bthis (?:account|video|post) is private\b"
    r"|\bfollow this (?:creator|account) to (?:watch|view|see) "
    r"(?:this (?:video|post)|their (?:videos|posts|contents))\b"
)
_VIDEO_PAGE_BLOCKED = re.compile(
    r"\bcaptcha\b|\bverify (?:to continue|you(?: are|'re) human)\b"
    r"|\b(?:ip address|access) (?:is|has been) blocked\b"
)

type Json = dict[str, Any]


def is_media_url(url: str) -> bool:
    address = urlsplit(url)
    host = (address.hostname or "").rstrip(".")
    path = unquote(address.path).lower()
    return (
        any(host == domain or host.endswith(f".{domain}") for domain in MEDIA_CDN_HOSTS)
        or path.endswith(_MEDIA_EXTENSIONS)
        or path.startswith(_MEDIA_PATHS)
    )


def is_media_content_type(value: str) -> bool:
    kind = value.partition(";")[0].strip().lower()
    return kind.startswith(("video/", "audio/")) or kind == "application/octet-stream"


def request_cursor(url: str) -> str:
    return parse_qs(urlsplit(url).query).get("cursor", ["0"])[0]


def scope(raw: str | None) -> Json | None:
    """页面数据里的 __DEFAULT_SCOPE__；没有或解析不了时返回 None，多半是停在了挑战页。"""
    if raw is None:
        return None
    try:
        data = json.loads(raw)["__DEFAULT_SCOPE__"]
    except TypeError, ValueError, KeyError:
        return None
    return data if isinstance(data, dict) else None


def scope_in_html(html: str) -> Json | None:
    match = _DATA.search(html)
    return scope(match and match[1])


@dataclass(frozen=True)
class CreatorProfile:
    unique_id: str | None
    nickname: str | None
    sec_uid: str | None
    user_id: str | None
    private: bool
    follower_count: int | None
    video_count: int | None
    status_code: int | None
    has_user: bool = field(default=False, kw_only=True)

    @property
    def is_gone(self) -> bool:
        return self.status_code == USER_GONE or (
            not self.has_user and self.status_code in GONE_STATUS_CODES
        )

    @property
    def is_private(self) -> bool:
        return self.status_code == USER_PRIVATE or self.private


def _object(value: object) -> Json:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _integer(value: object) -> int | None:
    return value if type(value) is int else None


def parse_profile(html: str) -> CreatorProfile | None:
    """从主页的页面数据读达人资料或账号状态；没有页面数据时返回 None。"""
    data = scope_in_html(html)
    if data is None:
        return None
    detail = _object(data.get("webapp.user-detail"))
    if not detail:
        return None
    info = _object(detail.get("userInfo"))
    user, stats = _object(info.get("user")), _object(info.get("stats"))
    user_id = user.get("id")
    return CreatorProfile(
        unique_id=_text(user.get("uniqueId")),
        nickname=_text(user.get("nickname")),
        sec_uid=_text(user.get("secUid")),
        user_id=str(user_id) if type(user_id) is int else (_text(user_id) or None),
        private=user.get("privateAccount") is True,
        follower_count=_integer(stats.get("followerCount")),
        video_count=_integer(stats.get("videoCount")),
        status_code=_integer(detail.get("statusCode")),
        has_user=bool(user),
    )


def _notice_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.casefold().replace("’", "'").split())


def needs_login(page_text: str) -> bool:
    notice = _notice_text(page_text)
    return AUDIENCE_CONTROLS in notice or bool(_PROFILE_LOGIN_PROMPT.search(notice))


def video_access_notice(page_text: str) -> str | None:
    """识别要求登录观看或关注的提示。导航栏的登录按钮本身不足以判断。"""
    notice = _notice_text(page_text)
    if _VIDEO_PAGE_BLOCKED.search(notice):
        raise BlockedVideoPage("作品页出现验证或访问封锁提示")
    if _VIDEO_PRIVATE_PROMPT.search(notice):
        return VIDEO_PRIVATE
    if AUDIENCE_CONTROLS in notice or _VIDEO_LOGIN_PROMPT.search(notice):
        return VIDEO_LOGIN_REQUIRED
    return None


def media_of(
    data: Json, work_id: str, max_video_height: int = DEFAULT_MAX_VIDEO_HEIGHT
) -> list[str]:
    """作品页里这条视频的媒体候选，按短边限制选流。明确不可用时抛 VideoUnavailable，
    页面不对（不是这条作品、格式坏了）时抛 ValueError。"""
    detail = data.get("webapp.video-detail") or {}
    if not isinstance(detail, dict):
        raise ValueError("作品页的详情格式无效")
    status = detail.get("statusCode")
    info = detail.get("itemInfo")
    item = info.get("itemStruct") if isinstance(info, dict) else None
    if not isinstance(item, dict) or str(item.get("id")) != work_id:
        if not item:
            _check_video_access(status, detail.get("statusMsg"), {})
        raise ValueError(f"作品页没有这条视频（{status} {detail.get('statusMsg')}）")
    _check_video_access(status, detail.get("statusMsg"), item)
    candidates = media_candidates(item, max_video_height)
    if not candidates and status == 0 and _playback_withheld(item):
        kind = "挂车/受限视频" if item.get("anchors") or item.get("AnchorTypes") else "受限视频"
        raise NoPlaybackAddress(f"{kind}（服务端未返回播放地址）")
    return candidates


def _check_video_access(status: object, message: object, item: Json) -> None:
    notice = _notice_text(message).rstrip(".!。！")
    reason = video_access_notice(notice)
    if status == ITEM_GONE:
        raise VideoUnavailable("视频已删除或不存在")
    if (
        status in ITEM_PRIVATE
        or item.get("privateItem") is True
        or notice in {"private item", "item is private", "user is private", "private account"}
    ):
        raise VideoUnavailable(VIDEO_PRIVATE)
    if notice in {"login required", "login_required", "not logged in", "age restricted"}:
        raise VideoUnavailable(VIDEO_LOGIN_REQUIRED)
    if reason:
        raise VideoUnavailable(reason)


def _playback_withheld(item: Json) -> bool:
    if item.get("imagePost") is not None:
        return False
    video = item.get("video")
    if video is None:
        return True
    return (
        isinstance(video, dict)
        and video.get("playAddr") in (None, "")
        and video.get("downloadAddr") in (None, "")
        and video.get("bitrateInfo") in (None, [])
    )


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | str):
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number > 0 else None


def _short_edge(address: Json) -> int | None:
    width = _positive_int(address.get("Width") or address.get("width"))
    height = _positive_int(address.get("Height") or address.get("height"))
    return min(width, height) if width and height else None


def _label_height(value: object) -> int | None:
    if isinstance(value, str) and (match := _RESOLUTION_LABEL.search(value.strip())):
        return int(match[1])
    return None


def _codec_rank(codec_type: object) -> int:
    codec = codec_type.casefold().strip() if isinstance(codec_type, str) else ""
    if codec.startswith(("h264", "avc")):
        return 0
    if not codec or codec.startswith(("h265", "hevc", "hvc1", "hev1", "bytevc1", "av1", "av01")):
        return 1
    return 2


def _urls(values: object) -> list[str]:
    """看着像网址的地址；协议和域名由下载时逐跳核对。"""
    if not isinstance(values, list):
        return []
    return [
        url for url in values if isinstance(url, str) and url.startswith(("https://", "http://"))
    ]


def media_candidates(item: Json, max_video_height: int = DEFAULT_MAX_VIDEO_HEIGHT) -> list[str]:
    """最多三个播放地址：优先短边不超过上限、清晰度最高的码流（同清晰度先 H.264、再小文件）；
    没有合规的码流时按页面给的顺序回退。"""
    video = item.get("video")
    if not isinstance(video, dict):
        return []
    play_url = video.get("playAddr")
    fallback = _urls([play_url])
    eligible: list[tuple[tuple[float, ...], list[str]]] = []
    rates = video.get("bitrateInfo")
    for rate in rates if isinstance(rates, list) else []:
        if not isinstance(rate, dict):
            continue
        address = rate.get("PlayAddr") or rate.get("playAddr")
        if not isinstance(address, dict):
            continue
        urls = _urls(address.get("UrlList") or address.get("urlList"))
        if not urls:
            continue
        fallback.extend(urls)
        height = (
            _short_edge(address)
            or _label_height(rate.get("GearName") or rate.get("gearName"))
            or _label_height(rate.get("Ratio") or rate.get("ratio"))
        )
        # 整条作品的宽高和 ratio 只能用来补足主播放地址对应的码流。
        if height is None and play_url in urls:
            height = _short_edge(video) or _label_height(video.get("ratio"))
        if height is not None and height <= max_video_height:
            rank = (
                -height,
                _codec_rank(rate.get("CodecType") or rate.get("codecType")),
                _positive_int(address.get("DataSize") or address.get("dataSize")) or inf,
                _positive_int(rate.get("Bitrate") or rate.get("bitrate")) or inf,
            )
            eligible.append((rank, urls))
    if eligible:
        ordered = (url for _, urls in sorted(eligible, key=itemgetter(0)) for url in urls)
        return list(dict.fromkeys(ordered))[:3]
    fallback.extend(_urls([video.get("downloadAddr")]))
    return list(dict.fromkeys(fallback))[:3]
