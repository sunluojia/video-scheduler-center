"""浏览器怎么走借来的线路。

Chrome 不能直接用带口令的代理：带口令的 HTTP 代理报 ERR_INVALID_AUTH_CREDENTIALS，带口令的 SOCKS5
报 ERR_NO_SUPPORTED_PROXIES。所以浏览器每次启动时在本机开一个无口令的转发口（端口由系统分配），
由它向上游代理认证，浏览器关了就关掉。转发 CONNECT 隧道和普通的 HTTP 代理请求。
"""

import asyncio
import contextlib
from base64 import b64encode
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import SplitResult, unquote, urlsplit

from vp_contract import LineRoute
from vp_worker.lines import proxy_url

type Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]


@dataclass
class Relay:
    server: str | None
    """浏览器用的代理地址；直连时为空。"""
    auth_failed: bool = False
    """转发时上游代理回过 407。"""
    connections: set[asyncio.Task[None]] = field(default_factory=set, repr=False)
    """转发中的连接，关转发口时一起断开。"""


class _AuthFailed(ConnectionError):
    pass


@asynccontextmanager
async def relay(route: LineRoute) -> AsyncIterator[Relay]:
    """浏览器用的代理；带口令的代理先在本机开一个无口令的转发口。"""
    url = await proxy_url(route)
    upstream = urlsplit(url or "")
    if not url or not upstream.username:
        yield Relay(url.replace("socks5h://", "socks5://", 1) if url else None)
        return
    opened = Relay(None)

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # 连接的任务自己存着：浏览器先断开后 asyncio 就不再引用它，还在等上游的会被当垃圾回收。
        task = asyncio.create_task(_forward(upstream, reader, writer, opened))
        opened.connections.add(task)
        task.add_done_callback(opened.connections.discard)

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    opened.server = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    try:
        yield opened
    finally:
        server.close()
        for task in opened.connections:
            task.cancel()
        await asyncio.gather(*opened.connections, return_exceptions=True)


async def _forward(
    upstream: SplitResult,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    opened: Relay,
) -> None:
    """转发一条 CONNECT 隧道，或者一次普通的 HTTP 代理请求。"""
    socks = upstream.scheme.startswith("socks5")
    with contextlib.closing(writer), contextlib.suppress(OSError):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            request_line, *headers = head[:-4].split(b"\r\n")
            method, target, version = request_line.split(b" ", 2)
            request = None
            if method == b"CONNECT":
                host, _, port = target.decode().rpartition(":")
                remote = await _dial(upstream, host.strip("[]"), int(port))
            else:
                url = urlsplit(target)
                if url.scheme != b"http" or url.hostname is None:
                    raise ValueError("HTTP 代理请求的目标不是绝对地址")
                if socks:
                    target = (url.path or b"/") + (b"?" + url.query if url.query else b"")
                headers = [
                    header
                    for header in headers
                    if header.partition(b":")[0].strip().lower()
                    not in (b"proxy-authorization", b"proxy-connection", b"connection")
                ]
                headers.append(b"Connection: close")
                if not socks:
                    headers.append(_proxy_authorization(upstream))
                request = b"\r\n".join([b" ".join((method, target, version)), *headers, b"", b""])
                remote = (
                    await _dial(upstream, url.hostname.decode(), url.port or 80)
                    if socks
                    else await _open_upstream(upstream)
                )
        except _AuthFailed:
            opened.auth_failed = True
            writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        except OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError:
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        remote_reader, remote_writer = remote
        with contextlib.closing(remote_writer):
            if request is None:
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                response = _pipe(remote_reader, writer)
            else:
                remote_writer.write(request)
                await remote_writer.drain()
                response = _http_response(remote_reader, writer, opened, proxy=not socks)
            await asyncio.gather(_pipe(reader, remote_writer), response)


async def _open_upstream(upstream: SplitResult) -> Streams:
    return await asyncio.open_connection(
        upstream.hostname, upstream.port, ssl=upstream.scheme == "https" or None
    )


async def _dial(upstream: SplitResult, host: str, port: int) -> Streams:
    """经带口令的上游代理连到目标；握手没成（包括被取消）就关掉这条上游连接。"""
    reader, writer = await _open_upstream(upstream)
    try:
        await _handshake(upstream, host, port, reader, writer)
    except BaseException:
        writer.close()
        raise
    return reader, writer


async def _handshake(
    upstream: SplitResult,
    host: str,
    port: int,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    if upstream.scheme.startswith("socks5"):
        name = unquote(upstream.username or "").encode()
        secret = unquote(upstream.password or "").encode()
        writer.write(b"\x05\x01\x02")
        if (await reader.readexactly(2))[1] != 2:
            raise ConnectionError("SOCKS5 代理不接受口令认证")
        writer.write(bytes([1, len(name)]) + name + bytes([len(secret)]) + secret)
        if (await reader.readexactly(2))[1] != 0:
            raise _AuthFailed
        target = host.encode()
        writer.write(b"\x05\x01\x00\x03" + bytes([len(target)]) + target + port.to_bytes(2, "big"))
        reply = await reader.readexactly(4)
        if reply[1] != 0:
            raise ConnectionError(f"SOCKS5 连接目标失败（{reply[1]}）")
        length = {1: 4, 4: 16}.get(reply[3]) or (await reader.readexactly(1))[0]
        await reader.readexactly(length + 2)
        return
    authority = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    writer.write(
        f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n".encode()
        + _proxy_authorization(upstream)
        + b"\r\n\r\n"
    )
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    status = _http_status(head)
    if status == 407:
        raise _AuthFailed
    if status != 200:
        raise ConnectionError(head.split(b"\r\n", 1)[0].decode(errors="replace"))


def _proxy_authorization(upstream: SplitResult) -> bytes:
    user, password = unquote(upstream.username or ""), unquote(upstream.password or "")
    return b"Proxy-Authorization: Basic " + b64encode(f"{user}:{password}".encode())


def _http_status(head: bytes) -> int:
    _, status, *_ = head.split(b"\r\n", 1)[0].split(maxsplit=2)
    return int(status)


async def _http_response(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, opened: Relay, *, proxy: bool
) -> None:
    """转回上游的 HTTP 响应：跳过 1xx，看到 407 记下认证失败。"""
    with (
        contextlib.closing(writer),
        contextlib.suppress(
            OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError
        ),
    ):
        while True:
            head = await reader.readuntil(b"\r\n\r\n")
            status = _http_status(head)
            if status == 407 and proxy:
                opened.auth_failed = True
            writer.write(head)
            await writer.drain()
            if status >= 200 or status == 101:
                break
        await _pipe(reader, writer)


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.closing(writer), contextlib.suppress(OSError):
        while chunk := await reader.read(65536):
            if writer.is_closing():
                break
            writer.write(chunk)
            await writer.drain()
