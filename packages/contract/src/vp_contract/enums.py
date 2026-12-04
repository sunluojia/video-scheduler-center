"""中枢和节点共用的协议版本与枚举。"""

from enum import StrEnum

PROTOCOL_VERSION = 1
"""节点协议版本；和中枢不一致时中枢回 426，节点需要升级。"""


class Role(StrEnum):
    """节点角色：决定这台机器认领哪些任务。"""

    CRAWL = "crawl"
    DOWNLOAD = "download"


class TaskKind(StrEnum):
    CRAWL = "crawl"
    """获取达人资料和作品列表。"""
    RESOLVE = "resolve"
    """重新读作品页，换一张新的媒体票据。"""
    DOWNLOAD = "download"
    PROXY_TEST = "proxy.test"
    PROXY_SPEED = "proxy.speed"


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AttemptStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    REVOKED = "revoked"
    """中枢撤销（例如任务被取消），节点在下一次心跳得知后停下。"""
    EXPIRED = "expired"
    """租约到期没续上，任务重新排队。"""


class Outcome(StrEnum):
    """归还线路时报告这条线路的表现。"""

    NORMAL = "normal"
    UNUSED = "unused"
    """借了没用上，不算表现。"""
    SUSPECT = "suspect"
    """疑似被封：挑战页、被拒绝、传输出错。"""
    PROXY_DOWN = "proxy_down"
    """代理连不上（节点已复查过端口）。"""
    AUTH_FAILED = "auth_failed"
    """代理认证失败（407）。"""
    THROTTLED = "throttled"
    """对方明确限流（429），可以附 Retry-After。"""
    TRANSIENT = "transient"
    """超时、太慢这类偶发问题。"""
    RATE_LIMITED = "rate_limited"
    """平台接口的频率限制（例如业务错误码），和 throttled 一样处理。"""


class ListingResult(StrEnum):
    """作品列表这次读得怎么样，归还采集线路时附带。"""

    COMPLETE = "complete"
    EMPTY_RESPONSE = "empty_response"
    READ_FAILED = "read_failed"


class WorkKind(StrEnum):
    VIDEO = "video"
    PHOTO = "photo"
    """图文作品，不下载。"""


class CrawlConclusion(StrEnum):
    OK = "ok"
    PRIVATE = "private"
    NOT_FOUND = "not_found"
    LOGIN_REQUIRED = "login_required"
    FAILED = "failed"


class FailClass(StrEnum):
    """节点只给失败分类，怎么重试由中枢按任务类型决定。"""

    WAIT = "wait"
    """环境问题（没线路、磁盘满……），过一会儿再试，不算尝试次数。"""
    RETRY = "retry"
    """这次没做成，算一次尝试，稍后重试。"""
    GONE = "gone"
    """内容本身的结论（已删除、设为私密），不再重试。"""


class TicketSignal(StrEnum):
    """下载失败时对媒体票据的判断。"""

    STALE = "stale"
    """直链过期，需要重新解析。"""
    BLOCKED = "blocked"
    """票据所属身份被拒，反馈给取链的节点记账。"""


class CommandType(StrEnum):
    IDENTITY_REFRESH = "identity.refresh"
    IDENTITY_RETIRE = "identity.retire"
    IDENTITY_FEEDBACK = "identity.feedback"


class LineUse(StrEnum):
    CRAWL = "crawl"
    DOWNLOAD = "download"


class IdentityState(StrEnum):
    """crawl 节点上一个身份（未登录的浏览器访客）现在的样子。"""

    READY = "ready"
    IN_USE = "in_use"
    WARMING = "warming"
    COOLING = "cooling"
    """被拒或列表读空后歇一会儿，到点再预热。"""
    STALE = "stale"
    """还没有会话或 token 过期，等后台预热。"""
    RETIRED = "retired"
