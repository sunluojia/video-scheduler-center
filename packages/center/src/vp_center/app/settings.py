"""中枢配置，全部从 VP_CENTER_ 开头的环境变量（或 .env）读取。"""

from pydantic import PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from vp_center.storage.sigv4 import S3Endpoint


class CenterSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VP_CENTER_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://video:video@localhost:5432/vp"
    token: SecretStr
    """全集群一个令牌（授权码）：节点以 Bearer 方式携带，第一次打开页面时也要输入它。"""
    host: str = "0.0.0.0"
    port: int = 8000
    cors_origins: str = ""
    """允许跨域访问接口的页面地址，逗号分隔，例如 https://web.example.com，* 表示任意站点。
    页面和接口不在同一个站点时才要填（页面单独托管、或在页面上填了自定义中枢地址）；
    留空不开跨域，经 Nginx 或 Vite 转发 /api 时用不着。"""
    log_json: bool = False
    """日志一行一条 JSON，交给日志系统收集；默认输出给人看的文本。"""
    webhook_secret: SecretStr = SecretStr("")
    """批次回调的签名密钥：设了就在 X-VP-Signature 里带请求体的 HMAC-SHA256，接收方据此核对来源。"""
    webhook_allow_private: bool = False
    """允许回调本机和内网地址；默认只发往公网地址，免得回调被拿来探测内网。"""
    webhook_timeout_seconds: float = 15.0
    """回调请求的超时。"""

    s3_endpoints: dict[str, S3Endpoint] = {"default": S3Endpoint("http://localhost:9000")}
    """命名端点，例如 {"lan": {...}, "wan": {...}}；节点声明自己用哪个，中枢按它签地址。"""
    s3_internal_endpoint: str = "default"
    """中枢自己核对、清理文件时用的端点名。"""
    s3_bucket: str = "vp-media"
    s3_access_key: str = ""
    s3_secret_key: SecretStr = SecretStr("")
    raw_retention_hours: int = 720
    """已下载的原始视频保留时长（小时）。"""

    lease_seconds: int = 90
    """尝试的租约；节点每次心跳续上。"""
    restart_grace_seconds: int = 30
    """中枢启动后先等这么久再回收到期的尝试，让节点有机会续上租约。"""
    heartbeat_timeout_seconds: int = 30
    """多久没心跳算节点离线。"""
    crawl_backlog_min: int = 40
    """等下载的作品少于这么多时总是放采集：刚启动、还没下完几条时也能先采起来。"""
    crawl_backlog_max: int = 400
    """等下载的作品最多攒这么多，下载再快也不多派采集。"""
    ticket_safe_minutes: float = 15.0
    """按最近的下载速度，等下载的作品要能在这么多分钟内下完，票据才不会在排队时过期；
    大约取票据寿命的一半。两者之间按这个算出最多攒多少条，下载节点多了、下得快了就跟着变大。"""

    line_limit: PositiveInt = 2
    """采集时每条线路同时借出几次，保守些免得被平台风控；代理可以单独设，直连也按这个算。"""
    download_line_limit: PositiveInt = 4
    """下载时每条线路同时借出几次：视频服务器不像采集那样敏感，放宽些多路同时下；
    代理单独设了上限的以代理为准。"""
    line_lease_seconds: int = 60
    """线路租约随节点心跳续期，这么久没续上就作废。"""
    line_history_days: int = 30
    """线路租约（也是线路表现的记录）留多久，健康页和数据看板要用。"""
    proxy_echo_url: str = "https://api64.ipify.org"
    """测试代理时经代理请求的回显地址，返回出口 IP。"""
    proxy_speed_url: str = "https://speed.cloudflare.com/__down?bytes=10000000"
    proxy_speed_size: int = 10_000_000
    """测速文件的字节数，换测速地址时一起改。"""
    proxy_speed_streams: int = 4
    """测速时先单路下载一次，再这么多路同时下载。"""

    @property
    def cors_origin_list(self) -> list[str]:
        """拆开 cors_origins，去掉空白和末尾的斜杠：浏览器发来的 Origin 不带斜杠。"""
        return [
            origin for item in self.cors_origins.split(",") if (origin := item.strip().rstrip("/"))
        ]
