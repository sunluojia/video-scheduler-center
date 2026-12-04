"""识别粘贴或导入的代理，每行一条。

认这几种写法：主机:端口、主机:端口:用户名:密码、用户名:密码@主机:端口，以及代理 URL
协议://用户名:密码@主机:端口。IPv6 主机加方括号，例如 [2001:db8::1]:1080。
密码含冒号时第三个冒号之后都算密码；含 @ 时按最后一个 @ 拆分。没写协议的记为自动。
"""

from dataclasses import dataclass
from urllib.parse import unquote

from vp_center.proxies.tables import ProxyProtocol

SCHEMES = {
    "http": ProxyProtocol.HTTP,
    "https": ProxyProtocol.HTTPS,
    "socks5": ProxyProtocol.SOCKS5,
    "socks5h": ProxyProtocol.SOCKS5,
    "ssh": ProxyProtocol.SSH,
}


@dataclass(frozen=True)
class ParsedProxy:
    protocol: ProxyProtocol
    host: str
    port: int
    username: str | None = None
    password: str | None = None


def parse_line(text: str) -> ParsedProxy:
    """识别一行；认不出时抛 ValueError，消息说明原因。"""
    text, protocol, url = text.strip(), ProxyProtocol.AUTO, False
    if "://" in text:
        scheme, _, text = text.partition("://")
        if scheme.lower() not in SCHEMES:
            raise ValueError(f"不认识的协议 {scheme}")
        protocol, url = SCHEMES[scheme.lower()], True
        text = text.rstrip("/")
    username = password = None
    if "@" in text:
        credentials, _, text = text.rpartition("@")
        username, password = _credentials(credentials)
        if url:
            username, password = unquote(username), unquote(password)
    host, port, rest = _address(text)
    if rest is not None:
        if username is not None:
            raise ValueError("账号写了两遍")
        username, password = _credentials(rest)
    return ParsedProxy(protocol, host, port, username, password)


def _credentials(text: str) -> tuple[str, str]:
    username, colon, password = text.partition(":")
    if not colon or not username:
        raise ValueError("用户名和密码要用冒号隔开")
    return username, password


def _address(text: str) -> tuple[str, int, str | None]:
    """主机、端口，以及端口后面剩下的部分（用户名:密码）。"""
    if text.startswith("["):
        host, bracket, rest = text[1:].partition("]")
        if not bracket or not rest.startswith(":"):
            raise ValueError("IPv6 地址要写成 [地址]:端口")
        rest = rest[1:]
    else:
        host, colon, rest = text.partition(":")
        if not colon:
            raise ValueError("缺少端口")
    port, colon, extra = rest.partition(":")
    if not host:
        raise ValueError("缺少主机")
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"端口 {port or '（空）'} 不对")
    return host, int(port), extra if colon else None
