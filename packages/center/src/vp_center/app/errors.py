"""业务错误：服务层抛出，统一转成带 detail 的 JSON 响应。"""


class ApiError(Exception):
    status_code = 400


class NotFound(ApiError):
    status_code = 404


class Conflict(ApiError):
    """请求和当前状态冲突，例如尝试已经失效。"""

    status_code = 409


class Gone(ApiError):
    """资源以前有，已经过了保留期被清理。"""

    status_code = 410


class Unprocessable(ApiError):
    status_code = 422


class UpgradeRequired(ApiError):
    """节点协议版本和中枢不一致。"""

    status_code = 426
