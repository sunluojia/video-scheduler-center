"""拉一个媒体地址：先用 Range 请求要开头一段，看服务器怎么回再决定怎么下，边收边核对。

服务器不认 Range（回 200）就单流收完；视频不比开头这段大就一次收完；更大的视频其余部分按大小
分几片同时下：每片断了只续传没收的部分，先收完的连接分走剩得最多那片的后半段（aria2、IDM 的做法）。
分片的规矩对不上时回退成从头单流下。每一跳都自己跟随跳转，核对地址并带上票据的请求头。
整条视频共用一个低速窗口：一段时间里收到的字节太少就断开。写盘和读回算 SHA-256 都放进线程，
事件循环不等磁盘。
"""

import asyncio
import contextlib
import hashlib
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from itertools import pairwise
from math import ceil
from pathlib import Path
from typing import IO, Any

import httpx

from vp_contract import Outcome, TicketSignal
from vp_worker.aio import run_all

MAX_BYTES = 512 * 1024 * 1024
WRITE_BATCH = 1024 * 1024
"""收到的数据攒够这么多再写一次盘。"""
GENERIC_MEDIA = frozenset({"", "application/octet-stream", "binary/octet-stream"})
MAX_RETRY_AFTER = 3600
MAX_REDIRECTS = 3
LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
RESUMES = 2
"""一片中途断开时最多续传几次。"""
RESUMABLE = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
"""连接断开、读超时这类失败：分片的只续传这片还没收的部分。"""
STEAL_MIN_BYTES = 3 * 512 * 1024
"""别的片还剩这么多没收时才分走它的后半段，分开后两半都不小于 768 KiB。"""
_CONTENT_RANGE = re.compile(r"bytes 0-(\d+)/(\d+)", re.IGNORECASE)


class Stop(Exception):
    """这次下不了：带线路的表现、对方给的等待时间，以及对票据的判断（为空是线路或传输的问题）。"""

    def __init__(
        self,
        reason: str,
        outcome: Outcome,
        retry_after: float | None = None,
        *,
        ticket: TicketSignal | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason, self.outcome, self.retry_after = reason, outcome, retry_after
        self.ticket = ticket


class Rejected(Exception):
    """视频服务器拒绝（401、403）：票据过期或身份被拒，由调用方按票据判断。"""

    def __init__(self, status: int) -> None:
        super().__init__(f"视频服务器拒绝（{status}）")


class Skip(Exception):
    """这个地址不行（404、416、5xx、不是视频、不受信任的地址），换下一个，不怪线路。"""


class Broken(Exception):
    """传输中途出问题（断开、太慢、大小对不上），同一地址再连一次。"""

    def __init__(self, reason: str, outcome: Outcome = Outcome.SUSPECT) -> None:
        super().__init__(reason)
        self.outcome = outcome


class TooLarge(Exception):
    """文件超过上限，再试也一样。"""


class _Unranged(Exception):
    """分片响应对不上规矩（不回 206、范围或 ETag 对不上、被压缩）：回退成从头单流下。"""


class Received:
    """整条视频共用的进度和低速窗口；分片收到的字节也算进同一个窗口。"""

    def __init__(self, progress: dict[str, Any], slow_bytes: int, slow_window: float) -> None:
        self._progress = progress
        self._slow_bytes, self._slow_window = slow_bytes, slow_window
        self.reset()

    def reset(self, total: int | None = None) -> None:
        self.size, self._window_bytes, self._window = 0, 0, time.monotonic()
        self._progress.update(stage="downloading", received=0, total=total)

    def record(self, size: int) -> None:
        self.size += size
        self._progress["received"] = self.size
        self._window_bytes += size
        now = time.monotonic()
        if (elapsed := now - self._window) >= self._slow_window:
            if self._window_bytes / elapsed < self._slow_bytes:
                raise Broken("下载太慢", Outcome.TRANSIENT)
            self._window, self._window_bytes = now, 0


@dataclass
class Stats:
    """拉一条视频的表现，下完记进日志，看真实网络里各种手段用上了多少。"""

    mode: str = ""
    """single：服务器不认 Range，单流；whole：一个分片请求就收完；ranges：分片同时下；
    fallback：分片不成，回退成单流。"""
    host: str = ""
    ttfb_ms: int = 0
    """发出第一个请求到收到响应头（含跳转）用了多久。"""
    redirects: int = 0
    resumes: int = 0
    steals: int = 0


@dataclass
class Link:
    """经共用的客户端请求一张票据的媒体地址，记下这一路的表现。"""

    client: httpx.AsyncClient
    headers: dict[str, str]
    """票据的请求头（取链身份的 UA、token 等），每一跳都带上。"""
    hosts: tuple[str, ...]
    stats: Stats = field(default_factory=Stats)

    @contextlib.asynccontextmanager
    async def get(
        self, url: str | httpx.URL, headers: dict[str, str]
    ) -> AsyncIterator[httpx.Response]:
        """GET 一个地址，自己跟随跳转（最多 MAX_REDIRECTS 次）：httpx 跟随跳转时会去掉 Cookie 头，
        token 就带不过去了。每一跳都要是受信任的媒体域名，并且走 https（本机地址除外，测试用），
        免得把身份的 token 发给别人。"""
        url = httpx.URL(url)
        for _ in range(MAX_REDIRECTS + 1):
            host = url.host
            if not any(host == name or host.endswith(f".{name}") for name in self.hosts):
                raise Skip(f"不受信任的媒体地址：{host}")
            if url.scheme != "https" and host not in LOOPBACK:
                raise Skip(f"媒体地址不是 https：{host}")
            async with self.client.stream("GET", url, headers=self.headers | headers) as response:
                if response.next_request is None:
                    yield response
                    return
                url = response.next_request.url
            self.stats.redirects += 1
        raise Skip(f"跳转超过 {MAX_REDIRECTS} 次")


async def transfer(
    link: Link,
    url: str,
    path: Path,
    received: Received,
    *,
    parts: int,
    min_bytes: int,
) -> str:
    """完整下载一次，核对大小和文件头，返回 SHA-256；成功后才把临时文件改名成 path。"""
    part = path.with_suffix(".part")
    try:
        digest = await _download(link, url, part, received, parts, min_bytes)
        part.replace(path)
        return digest
    except httpx.ReadTimeout as error:
        raise Broken("读不到数据，超时", Outcome.TRANSIENT) from error
    except (httpx.RemoteProtocolError, httpx.ReadError) as error:
        raise Broken(f"传输中途断开：{type(error).__name__}") from error
    finally:
        part.unlink(missing_ok=True)


async def _download(
    link: Link, url: str, part: Path, received: Received, parts: int, min_bytes: int
) -> str:
    """开头一段先要 min_bytes 字节，同时看服务器支不支持 Range；只分一片时直接单流下。"""
    started = time.monotonic()
    ask = {"Range": f"bytes=0-{min_bytes - 1}"} if parts > 1 else {}
    async with link.get(url, ask) as response:
        link.stats.ttfb_ms = round((time.monotonic() - started) * 1000)
        link.stats.host = response.url.host
        if response.status_code != 206:
            link.stats.mode = "single"
            return await _single(response, part, received, *_file_info(response))
        if span := _span(response):
            end, total = span
            if total > MAX_BYTES:
                raise TooLarge("文件超过 512 MiB 上限")
            if end + 1 == total:
                link.stats.mode = "whole"
                return await _single(response, part, received, total, _kind(response))
            link.stats.mode = "ranges"
            ranges = _Ranges(link, part, received, response, total)
            with contextlib.suppress(_Unranged):  # 分片不成就回退成单流
                return await ranges.run(end, parts, min_bytes)
    link.stats.mode = "fallback"
    async with link.get(url, {}) as response:
        return await _single(response, part, received, *_file_info(response))


def retry_after_seconds(value: str | None) -> float:
    """读 Retry-After 的等待秒数，也认 HTTP 日期；没有或读不懂时等 60 秒。"""
    if value is None:
        return 60
    try:
        seconds = float(value)
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
        except ValueError, TypeError:
            return 60
        if date.tzinfo is None:
            date = date.replace(tzinfo=UTC)
        seconds = ceil((date - datetime.now(UTC)).total_seconds())
    return min(max(seconds, 1), MAX_RETRY_AFTER)


def _file_info(response: httpx.Response) -> tuple[int | None, str]:
    """按状态码分出各种失败，返回声明的长度和内容类型。"""
    status = response.status_code
    if status in (401, 403):
        raise Rejected(status)
    if status == 407:
        raise Stop("代理认证失败（407）", Outcome.AUTH_FAILED)
    if status == 429:
        retry_after = retry_after_seconds(response.headers.get("Retry-After"))
        raise Stop("视频服务器限流（429）", Outcome.THROTTLED, retry_after)
    if status == 206:
        raise Broken("收到部分内容（206）")
    if status != 200:
        raise Skip(f"视频服务器返回 {status}")
    length = response.headers.get("Content-Length")
    if length is None:
        if "chunked" not in response.headers.get("Transfer-Encoding", ""):
            raise Broken("响应没有可核对的长度")
        total = None
    elif not length.isdigit():
        raise Broken("响应的文件长度无效")
    else:
        total = int(length)
    if total is not None and total > MAX_BYTES:
        raise TooLarge("文件超过 512 MiB 上限")
    return total, _kind(response)


def _span(response: httpx.Response) -> tuple[int, int] | None:
    """开头这段给到第几个字节、文件一共多长；总长未知或响应对不上分片的规矩时返回 None。"""
    match = _CONTENT_RANGE.fullmatch(response.headers.get("Content-Range", "").strip())
    if match is None or not _identity_encoding(response):
        return None
    end, total = int(match[1]), int(match[2])
    if end >= total or response.headers.get("Content-Length", str(end + 1)) != str(end + 1):
        return None
    return end, total


async def _single(
    response: httpx.Response, part: Path, received: Received, total: int | None, kind: str
) -> str:
    received.reset(total)
    digest, head = hashlib.sha256(), bytearray()
    video = _video(kind, head)
    with part.open("wb") as file:
        writer = _Writer(file)
        async for chunk in response.aiter_raw():
            if not video and len(head) < 8:
                head.extend(chunk[: 8 - len(head)])
                if len(head) == 8 and not (video := _video(kind, head)):
                    raise Skip(f"返回的不是视频（{kind or '没有类型'}）")
            if received.size + len(chunk) > MAX_BYTES:
                raise TooLarge("文件超过 512 MiB 上限")
            await writer.write(chunk)
            digest.update(chunk)
            received.record(len(chunk))
        await writer.flush()
    if not received.size or (total is not None and received.size != total):
        declared = total if total is not None else "未知"
        raise Broken(f"收到 {received.size} 字节，声明 {declared}")
    if not video:
        raise Skip(f"返回的不是视频（{kind or '没有类型'}）")
    return digest.hexdigest()


@dataclass
class _Slice:
    """一片字节区间：cursor 是下一个要收的字节，end 是最后一个字节，后半段被分走时缩短。"""

    cursor: int
    end: int

    @property
    def left(self) -> int:
        return self.end - self.cursor + 1


class _Ranges:
    """开头这段接着收，其余部分按字节区间分几片同时下，都写进预先分配好的文件。

    每片断了只续传没收的部分；先收完的连接去分剩得最多那片的后半段，
    那片的连接收到缩短后的片尾就断开，不再多收。
    """

    def __init__(
        self, link: Link, part: Path, received: Received, first: httpx.Response, total: int
    ) -> None:
        self._link, self._part, self._received = link, part, received
        self._first, self._total = first, total
        etag = first.headers.get("ETag", "")
        self._etag = etag if etag.startswith('"') else ""  # 弱校验值不能放进 If-Range
        self._slices: list[_Slice] = []
        self._steals = 0
        """这条视频还能再分几次。"""

    async def run(self, end: int, parts: int, min_bytes: int) -> str:
        """先核对开头的文件头，不是视频就不再开别的连接；
        其余部分每片至少 min_bytes，最多分 parts 片。"""
        self._received.reset(self._total)
        kind, chunks = _kind(self._first), self._first.aiter_raw()
        head = b""
        while len(head) < 8 and (chunk := await anext(chunks, b"")):
            head += chunk
        if not _video(kind, head):
            raise Skip(f"返回的不是视频（{kind or '没有类型'}）")
        await _on_disk(_allocate, self._part, self._total)
        rest = self._total - end - 1
        count = min(parts, ceil(rest / min_bytes))
        cuts = [end + 1 + rest * index // count for index in range(count + 1)]
        first = _Slice(0, end)
        self._slices = [first, *(_Slice(start, stop - 1) for start, stop in pairwise(cuts))]
        self._steals = parts * 2
        await run_all(self._pull(first, _chain(head, chunks)), *map(self._work, self._slices[1:]))
        return await _on_disk(_sha256, self._part)

    async def _work(self, piece: _Slice | None) -> None:
        """收完自己这片，再去分别人剩得最多那片的后半段，直到没得分。"""
        while piece is not None:
            await self._pull(piece)
            piece = self._steal()

    def _steal(self) -> _Slice | None:
        """分走剩得最多那片的后半段；剩得不多或者分够次数了就不分。"""
        victim = max(self._slices, key=lambda piece: piece.left)
        if victim.left < STEAL_MIN_BYTES or not self._steals:
            return None
        middle = victim.cursor + (victim.end - victim.cursor) // 2
        piece = _Slice(middle + 1, victim.end)
        victim.end = middle
        self._slices.append(piece)
        self._steals -= 1
        self._link.stats.steals += 1
        return piece

    async def _pull(self, piece: _Slice, chunks: AsyncIterator[bytes] | None = None) -> None:
        """收完这一片（chunks 是已经在收的响应）：中途断开就只续传还没收的部分，
        最多续 RESUMES 次。"""
        for attempt in range(RESUMES + 1):
            if attempt:
                self._link.stats.resumes += 1
            try:
                if chunks is None:
                    await self._fetch(piece)
                else:
                    await self._pour(piece, chunks, piece.end)
            except RESUMABLE:
                if attempt == RESUMES and piece.left:
                    raise
            if not piece.left:
                return
            chunks = None
        raise Broken("分片没收完整")

    async def _fetch(self, piece: _Slice) -> None:
        """请求这一片还没收的部分；响应对不上分片的规矩就回退成单流。"""
        start, until = piece.cursor, piece.end
        validator = {"If-Range": self._etag} if self._etag else {}
        headers = validator | {"Range": f"bytes={start}-{until}"}
        async with self._link.get(self._first.url, headers) as response:
            length = str(until - start + 1)
            if not (
                response.status_code == 206
                and response.headers.get("Content-Range", "").lower()
                == f"bytes {start}-{until}/{self._total}"
                and response.headers.get("Content-Length", length) == length
                and (not self._etag or response.headers.get("ETag", self._etag) == self._etag)
                and _identity_encoding(response)
            ):
                raise _Unranged(f"分片返回 {response.status_code}，和原文件对不上")
            await self._pour(piece, response.aiter_raw(), until)

    async def _pour(self, piece: _Slice, chunks: AsyncIterator[bytes], until: int) -> None:
        """把收到的数据按位置写进这一片，写到片尾为止（until 是这次请求到的字节）。
        片尾被分走后，后面的数据不再收，提前断开；没被分走就把响应读完，连接还能接着用。"""
        with self._part.open("r+b") as file:
            file.seek(piece.cursor)
            writer = _Writer(file)
            try:
                async for chunk in chunks:
                    data = chunk[: piece.left]
                    piece.cursor += len(data)
                    await writer.write(data)
                    self._received.record(len(data))
                    if not piece.left and piece.cursor <= until:
                        break
            finally:
                await writer.flush()


async def _chain(head: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """先给已经收下的文件头，再接着给响应里剩下的。"""
    yield head
    async for chunk in rest:
        yield chunk


class _Writer:
    """攒够 WRITE_BATCH 再交给线程写盘。"""

    def __init__(self, file: IO[bytes]) -> None:
        self._file, self._buffer = file, bytearray()

    async def write(self, chunk: bytes) -> None:
        self._buffer += chunk
        if len(self._buffer) >= WRITE_BATCH:
            await self.flush()

    async def flush(self) -> None:
        if self._buffer:
            data, self._buffer = self._buffer, bytearray()
            await _on_disk(self._file.write, data)


async def _on_disk[**P, T](call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """磁盘操作放进线程；被取消时也等它做完，免得文件在别的线程还在用时被关掉或删掉。"""
    work = asyncio.ensure_future(asyncio.to_thread(call, *args, **kwargs))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.wait([work])
        raise


def _allocate(part: Path, size: int) -> None:
    with part.open("wb") as file:
        file.truncate(size)


def _sha256(part: Path) -> str:
    """读回拼好的文件算 SHA-256。临时文件传完就删，不刷盘。"""
    with part.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _kind(response: httpx.Response) -> str:
    return response.headers.get("Content-Type", "").split(";")[0].strip().lower()


def _identity_encoding(response: httpx.Response) -> bool:
    return response.headers.get("Content-Encoding", "identity").lower() == "identity"


def _video(kind: str, head: bytes | bytearray) -> bool:
    """视频响应；通用二进制响应看文件头是不是 MP4。"""
    if kind.startswith("video/"):
        return True
    return kind in GENERIC_MEDIA and head[4:8] == b"ftyp"
