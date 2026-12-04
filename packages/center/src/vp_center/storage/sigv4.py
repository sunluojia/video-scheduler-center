"""最小的 S3 客户端：标准库算 SigV4 签名，httpx 发请求，不依赖 boto3。

节点拿中枢签好的上传地址；中枢核对、读取和清理文件。
每个端点单独写地址、寻址方式和区域，同一套代码能对接 RustFS、MinIO（路径寻址）、
Cloudflare R2（区域 auto）、阿里云 OSS（只认虚拟主机寻址）和 AWS S3。
签名包含主机名，所以给节点签地址时要用节点访问得到的那个端点。
"""

import hashlib
import hmac
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree

import httpx

ALGORITHM = "AWS4-HMAC-SHA256"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"


@dataclass(frozen=True)
class S3Endpoint:
    url: str
    """协议、主机和端口，例如 http://rustfs:9000。"""
    addressing: Literal["path", "virtual"] = "path"
    """path：主机/桶/键；virtual：桶.主机/键（阿里云 OSS 只认这种）。"""
    region: str = "us-east-1"


@dataclass(frozen=True)
class S3Object:
    key: str
    size: int
    last_modified: datetime


def _now() -> datetime:
    return datetime.now(UTC)


def _query(params: dict[str, str]) -> str:
    """规范查询串：按键排序，除不保留字符外全部百分号编码。"""
    return "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in sorted(params.items()))


def signature(secret_key: str, region: str, amz_date: str, canonical_request: str) -> str:
    """按 SigV4 规则从规范请求算出签名。"""
    day = amz_date[:8]
    scope = f"{day}/{region}/s3/aws4_request"
    digest = hashlib.sha256(canonical_request.encode()).hexdigest()
    to_sign = f"{ALGORITHM}\n{amz_date}\n{scope}\n{digest}"
    key = f"AWS4{secret_key}".encode()
    for part in (day, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()


class S3Client:
    def __init__(
        self,
        endpoints: dict[str, S3Endpoint],
        *,
        bucket: str,
        access_key: str,
        secret_key: str,
        internal: str = "default",
    ) -> None:
        self._endpoints = endpoints
        self._bucket = bucket
        self._access_key, self._secret_key = access_key, secret_key
        self._internal = endpoints[internal]
        """中枢自己访问用的端点。"""
        self._http = httpx.AsyncClient(timeout=30, trust_env=False)

    def presign_put(
        self,
        key: str,
        *,
        endpoint_name: str,
        content_length: int,
        content_type: str,
        expires: int = 900,
    ) -> tuple[str, dict[str, str]]:
        """签发上传地址。长度和类型也签进去，上传时必须原样带上返回的请求头。"""
        headers = {"Content-Length": str(content_length), "Content-Type": content_type}
        return self._presign("PUT", key, self._endpoints[endpoint_name], expires, headers), headers

    async def head(self, key: str) -> int | None:
        """文件大小；不存在时返回 None。"""
        response = await self._send("HEAD", key)
        if response.status_code == 404:
            return None
        return int(response.raise_for_status().headers["Content-Length"])

    async def open(self, key: str, *, byte_range: str | None = None) -> httpx.Response | None:
        """流式读取文件；不存在时返回 None。调用方读完后要关闭返回的响应。"""
        response = await self._send("GET", key, stream=True, byte_range=byte_range)
        if response.status_code == 404:
            await response.aclose()
            return None
        if response.is_error and response.status_code != 416:
            await response.aread()
            response.raise_for_status()
        return response

    async def delete(self, key: str) -> None:
        """删除文件；文件不存在也算成功。"""
        (await self._send("DELETE", key)).raise_for_status()

    async def list_prefix(self, prefix: str) -> AsyncIterator[S3Object]:
        """逐页列出某个前缀下的全部文件（ListObjectsV2）。"""
        query = {"list-type": "2", "prefix": prefix}
        while True:
            response = (await self._send("GET", "", query)).raise_for_status()
            page = ElementTree.fromstring(response.content)
            for item in page.iterfind("{*}Contents"):
                yield S3Object(
                    key=item.findtext("{*}Key", ""),
                    size=int(item.findtext("{*}Size", "0")),
                    last_modified=datetime.fromisoformat(item.findtext("{*}LastModified", "")),
                )
            if (token := page.findtext("{*}NextContinuationToken")) is None:
                return
            query["continuation-token"] = token

    async def aclose(self) -> None:
        await self._http.aclose()

    def _locate(self, endpoint: S3Endpoint, key: str) -> tuple[str, str]:
        """请求的主机和规范路径。S3 的路径只编码一次，斜杠保留。"""
        netloc = urlsplit(endpoint.url).netloc
        path = quote(key, safe="/~")
        if endpoint.addressing == "virtual":
            return f"{self._bucket}.{netloc}", f"/{path}"
        return netloc, f"/{self._bucket}/{path}" if key else f"/{self._bucket}"

    def _credential(self, endpoint: S3Endpoint, amz_date: str) -> str:
        return f"{self._access_key}/{amz_date[:8]}/{endpoint.region}/s3/aws4_request"

    def _presign(
        self,
        method: str,
        key: str,
        endpoint: S3Endpoint,
        expires: int,
        headers: dict[str, str],
    ) -> str:
        amz_date = _now().strftime("%Y%m%dT%H%M%SZ")
        host, path = self._locate(endpoint, key)
        signed_headers = {name.lower(): value for name, value in headers.items()} | {"host": host}
        query = {
            "X-Amz-Algorithm": ALGORITHM,
            "X-Amz-Credential": self._credential(endpoint, amz_date),
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(expires),
            "X-Amz-SignedHeaders": ";".join(sorted(signed_headers)),
        }
        canonical, _ = _canonical(method, path, query, signed_headers, UNSIGNED_PAYLOAD)
        sig = signature(self._secret_key, endpoint.region, amz_date, canonical)
        scheme = urlsplit(endpoint.url).scheme
        return f"{scheme}://{host}{path}?{_query(query)}&X-Amz-Signature={sig}"

    async def _send(
        self,
        method: str,
        key: str,
        query: dict[str, str] | None = None,
        *,
        stream: bool = False,
        byte_range: str | None = None,
    ) -> httpx.Response:
        """用请求头签名发一个不带请求体的请求。"""
        endpoint, query = self._internal, query or {}
        amz_date = _now().strftime("%Y%m%dT%H%M%SZ")
        host, path = self._locate(endpoint, key)
        headers = {"host": host, "x-amz-content-sha256": EMPTY_SHA256, "x-amz-date": amz_date}
        if byte_range is not None:
            headers["range"] = byte_range
        canonical, signed = _canonical(method, path, query, headers, EMPTY_SHA256)
        sig = signature(self._secret_key, endpoint.region, amz_date, canonical)
        headers["authorization"] = (
            f"{ALGORITHM} Credential={self._credential(endpoint, amz_date)}, "
            f"SignedHeaders={signed}, Signature={sig}"
        )
        del headers["host"]  # httpx 按地址自己填，和签名时一致
        url = f"{urlsplit(endpoint.url).scheme}://{host}{path}"
        request = self._http.build_request(
            method, f"{url}?{_query(query)}" if query else url, headers=headers
        )
        return await self._http.send(request, stream=stream)


def _canonical(
    method: str, path: str, query: dict[str, str], headers: dict[str, str], payload_hash: str
) -> tuple[str, str]:
    """规范请求，以及参与签名的请求头名单。"""
    names = sorted(headers)
    lines = "".join(f"{name}:{headers[name]}\n" for name in names)
    signed = ";".join(names)
    return f"{method}\n{path}\n{_query(query)}\n{lines}\n{signed}\n{payload_hash}", signed
