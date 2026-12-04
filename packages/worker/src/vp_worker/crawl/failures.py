"""采集线路上的失败怎么记：线路的表现记到租约上（归还时报给中枢），返回交给任务的失败。

限流、代理认证失败、代理连不上是环境问题，等一会儿再来，不算尝试次数；其余避开这条线路重试。
"""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil

from patchright.async_api import Error as BrowserError

from vp_contract import ListingResult, Outcome
from vp_worker.crawl.tiktok.errors import Blocked, ListingError, ProxyUnreachable, SiteError
from vp_worker.job import TaskFailure, TaskRetry, TaskWait
from vp_worker.lines import Line, proxy_reachable

ENVIRONMENT_RETRY = 60
"""代理认证失败、连不上时，过多久再来。"""
MAX_RETRY_AFTER = 86400


def retry_after_seconds(value: str | None) -> int:
    """读 Retry-After 的等待秒数，也认 HTTP 日期；没有或读不懂时等 60 秒，最多等一天。"""
    if value is None:
        return ENVIRONMENT_RETRY
    try:
        seconds = int(value)
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
        except ValueError, TypeError, OverflowError:
            return ENVIRONMENT_RETRY
        if date.tzinfo is None:
            date = date.replace(tzinfo=UTC)
        seconds = ceil((date - datetime.now(UTC)).total_seconds())
    return min(max(seconds, 1), MAX_RETRY_AFTER)


async def line_failure(
    line: Line, error: SiteError | BrowserError, *, listing: bool = False
) -> TaskFailure:
    """把失败记到线路上，返回交给任务的失败。listing 表示读作品列表时出的错。"""
    avoid = line.grant.line
    if isinstance(error, Blocked) and error.kind == "proxy_auth":
        line.report(Outcome.AUTH_FAILED, error.reason)
        return TaskWait(error.reason, retry_after=ENVIRONMENT_RETRY, avoid_line=avoid)
    if isinstance(error, Blocked) and error.kind == "rate_limit":
        seconds = retry_after_seconds(error.retry_after)
        line.report(Outcome.THROTTLED, error.reason, retry_after=seconds)
        return TaskWait(error.reason, retry_after=seconds, avoid_line=avoid)
    if isinstance(error, ProxyUnreachable) and not await proxy_reachable(line.grant.route):
        reason = "代理连不上（复查过端口）"
        line.report(Outcome.PROXY_DOWN, reason)
        return TaskWait(reason, retry_after=ENVIRONMENT_RETRY, avoid_line=avoid)
    if isinstance(error, SiteError):
        reason, transient = error.reason, error.transient
    else:
        reason, transient = f"浏览器出错：{error.message}", False
    result = None
    if isinstance(error, ListingError) and error.empty:
        result = ListingResult.EMPTY_RESPONSE
    elif listing:
        result = ListingResult.READ_FAILED
    line.report(Outcome.TRANSIENT if transient else Outcome.SUSPECT, reason, listing_result=result)
    return TaskRetry(reason, avoid_line=avoid)
