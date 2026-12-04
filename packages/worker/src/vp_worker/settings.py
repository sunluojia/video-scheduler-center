"""节点配置，从 VP_ 开头的环境变量（或 .env）读取，命令行参数优先。"""

import socket
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from vp_contract import Role


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VP_", env_file=".env", extra="ignore")

    center_url: str = "http://127.0.0.1:8000"
    token: SecretStr
    node_id: str = socket.gethostname()
    """节点名，在中枢里唯一；同一台机器重启后沿用同一个名字。"""
    roles: Annotated[list[Role], NoDecode]
    """要开的角色，逗号分隔，例如 crawl,download。必须写明，免得开发机误开浏览器。"""
    s3_endpoint: str = "default"
    """访问对象存储用中枢配置里的哪个端点，例如 lan 或 wan。"""
    log_json: bool = False
    """日志一行一条 JSON，交给日志系统收集；默认输出给人看的文本。"""
    heartbeat_seconds: float = 5.0
    poll_seconds: float = 1.0
    work_dir: Path = Path("data/work")
    """尝试的临时目录，做完就删。"""
    data_dir: Path = Path("data")
    """节点长期保留的数据：crawl 角色的身份池（identities/pool.json）和各身份的浏览器资料目录。
    里面有 Cookie，按密码对待。"""
    chrome_channel: str = "chrome"
    """crawl 角色用本机哪个浏览器：chrome、msedge……"""
    chrome_limit: int = 2
    """crawl 角色同时开着的浏览器最多几个（预热、拦截签名模板和兜底读取共用）。"""
    identity_http_concurrency: int = Field(default=2, ge=1, le=8)
    """crawl 角色一个身份同时借给几个任务做 HTTP 读取：HTTP 只用身份的 Cookie 和 UA，
    不碰浏览器资料目录；开浏览器时仍然一个身份只给一处用。"""
    identity_min_interval_ms: int = Field(default=250, ge=0)
    """同一身份前后两次借出至少隔多少毫秒，同时借它的任务错开发请求。"""
    warm_headless: bool = True
    """预热身份时用无头浏览器：只为拿 Cookie，几秒就好；读作品列表的浏览器总是有界面。"""
    max_video_height: int = 540
    """取视频直链时优先这个清晰度以内的码流，横屏竖屏都按短边算。"""
    skip_empty_profile: bool = True
    """crawl 角色看到主页显示没有作品时，不再读作品列表，直接按没有作品算。
    平台的作品数不准时关掉。"""
    media_hosts: Annotated[list[str], NoDecode] = [
        "tiktok.com",
        "tiktokcdn.com",
        "tiktokcdn-us.com",
        "tiktokcdn-eu.com",
        "tiktokv.com",
        "tiktokv.us",
        "byteoversea.com",
        "ibytedtos.com",
        "muscdn.com",
    ]
    """download 角色只从这些域名（含子域名）拉视频，票据里的地址和每一跳跳转都要在里面，
    免得把身份的 token 发给别人。必须是 https，本机地址除外（测试用）。"""
    download_slow_bytes: int = 20 * 1024
    """下载低于这个速度（字节/秒）就断开重连。"""
    download_slow_window: float = 45
    """低速统计的窗口（秒）。"""
    download_range_parts: int = 4
    """服务器支持 Range 时，开头一段以外的部分最多分几片同时下；1 表示只用单流。"""
    download_range_min_bytes: int = 1024 * 1024
    """开头一段先要这么多字节：视频不比它大就一个请求收完；更大时其余部分每片也至少这么大。"""

    @field_validator("roles", "media_hosts", mode="before")
    @classmethod
    def split_list(cls, value: object) -> object:
        return (
            [part.strip() for part in value.split(",") if part.strip()]
            if isinstance(value, str)
            else value
        )
