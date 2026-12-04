"""TikTok 站点和 HTTP 请求的失败类型。只说明站点给了什么结论，线路和身份怎么处理由调用方决定。"""

from typing import Literal

type BlockKind = Literal["rate_limit", "proxy_auth", "waf"]


class SiteError(Exception):
    """站点或 HTTP 请求失败。transient 表示超时、断线或 5xx，同一线路稍后再试多半能好。"""

    def __init__(self, reason: str, *, transient: bool = False) -> None:
        super().__init__(reason)
        self.reason, self.transient = reason, transient


class Blocked(SiteError):
    """被限流（429）、代理认证失败（407），或被 WAF、验证码挡住。"""

    def __init__(
        self, kind: BlockKind, status: int, reason: str, retry_after: str | None = None
    ) -> None:
        super().__init__(reason)
        self.kind, self.status, self.retry_after = kind, status, retry_after


class ProxyUnreachable(SiteError):
    """代理连不上：连接代理、建隧道或 SOCKS 握手失败。"""


class MediaRejected(SiteError):
    """读页面的请求碰到了媒体地址或媒体响应，没有读。"""


class ListingError(SiteError):
    """作品列表没读成。empty 表示连续返回空正文，换个出口或身份通常很快就好。"""

    def __init__(self, reason: str, *, empty: bool = False, transient: bool = False) -> None:
        super().__init__(reason, transient=transient)
        self.empty = empty


class BrowserFallbackNeeded(SiteError):
    """签名作品列表重试后仍失败，改用浏览器读。"""


class VideoUnavailable(SiteError):
    """作品页已经给出明确的不可用结论（删除、私密、要登录）。"""

    code: str | None = None


class NoPlaybackAddress(VideoUnavailable):
    """服务端返回了这条视频，但没给播放地址（挂车或受限视频）。"""

    code = "restricted_no_play_url"


class BlockedVideoPage(SiteError):
    """作品页有验证或访问封锁提示，换线路后可以再试。"""
