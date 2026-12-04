"""访客会话：浏览器里拿到的 Cookie（含 tt_chain_token）和 UA，HTTP 请求凭它扮成同一个访客。"""

from datetime import datetime, timedelta

from pydantic import BaseModel

TOKEN_TTL = timedelta(minutes=30)
"""token 按 30 分钟过期算。"""


class BrowserSession(BaseModel, frozen=True):
    cookies: dict[str, str]
    user_agent: str
    browser: str
    """Chrome 主版本。token 只对签发它的浏览器有效。"""
    obtained_at: datetime

    @property
    def token(self) -> str | None:
        return self.cookies.get("tt_chain_token")

    @property
    def expires_at(self) -> datetime:
        return self.obtained_at + TOKEN_TTL
