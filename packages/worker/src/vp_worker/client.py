"""节点调用中枢的全部接口，以及按预签名地址上传视频。"""

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from uuid import UUID

import httpx
import structlog
from pydantic import BaseModel, TypeAdapter
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from vp_contract import (
    ClaimRequest,
    ClaimResponse,
    CompleteRequest,
    FailRequest,
    HeartbeatRequest,
    HeartbeatResponse,
    LeaseRequest,
    LeaseResponse,
    PresignedUpload,
    ReleaseRequest,
    UploadRequest,
    UploadResponse,
)
from vp_worker.settings import WorkerSettings

log = structlog.stdlib.get_logger(__name__)

CHUNK = 1 << 20
_LEASE: TypeAdapter[LeaseResponse] = TypeAdapter(LeaseResponse)


def transient(error: BaseException) -> bool:
    """连不上，或者对方暂时出错（5xx）：过一会儿重发可能就成了。"""
    return isinstance(error, httpx.TransportError) or (
        isinstance(error, httpx.HTTPStatusError) and error.response.is_server_error
    )


def warn_retry(event: str) -> Callable[[RetryCallState], None]:
    """tenacity 每次重试前记一条警告，带上这次的错误和等待秒数。"""

    def before_sleep(state: RetryCallState) -> None:
        error = state.outcome.exception() if state.outcome else None
        log.warning(event, error=error, wait=state.upcoming_sleep)

    return before_sleep


_transfer = retry(
    retry=retry_if_exception(transient),
    stop=stop_after_attempt(3),
    wait=wait_exponential(max=10),
    before_sleep=warn_retry("传输文件失败，稍后重传"),
    reraise=True,
)
"""按预签名地址传文件：网络抖动、对象存储暂时出错时重传，不为此重做整个尝试。"""


class StaleAttempt(Exception):
    """中枢回 409：这次尝试已经失效（被撤销、被收回或已有新尝试）。"""


class ProtocolMismatch(Exception):
    """中枢回 426：协议版本不同，节点需要升级。"""


class CenterClient:
    def __init__(
        self, settings: WorkerSettings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.node_id = settings.node_id
        self._http = httpx.AsyncClient(
            base_url=settings.center_url,
            headers={"Authorization": f"Bearer {settings.token.get_secret_value()}"},
            transport=transport,
            timeout=30,
            trust_env=False,
        )
        self._files = httpx.AsyncClient(
            timeout=httpx.Timeout(60, connect=15),
            limits=httpx.Limits(max_keepalive_connections=16, keepalive_expiry=30),
            trust_env=False,
        )
        """按预签名地址传文件；连接空闲 30 秒内还能接着用，连续上传不用每次重新握手。"""

    async def heartbeat(self, body: HeartbeatRequest) -> HeartbeatResponse:
        response = await self._http.put(
            f"/v1/nodes/{self.node_id}", json=body.model_dump(mode="json")
        )
        if response.status_code == 426:
            raise ProtocolMismatch(response.json()["detail"])
        return HeartbeatResponse.model_validate_json(response.raise_for_status().content)

    async def withdraw(self) -> None:
        (await self._http.delete(f"/v1/nodes/{self.node_id}")).raise_for_status()

    async def claim(self, body: ClaimRequest) -> ClaimResponse:
        return ClaimResponse.model_validate_json(await self._post("/v1/claims", body))

    async def request_uploads(self, attempt_id: UUID, body: UploadRequest) -> UploadResponse:
        content = await self._post(f"/v1/attempts/{attempt_id}/uploads", body)
        return UploadResponse.model_validate_json(content)

    async def complete(self, attempt_id: UUID, body: CompleteRequest) -> None:
        await self._post(f"/v1/attempts/{attempt_id}/complete", body)

    async def fail(self, attempt_id: UUID, body: FailRequest) -> None:
        await self._post(f"/v1/attempts/{attempt_id}/fail", body)

    async def lease_line(self, body: LeaseRequest) -> LeaseResponse:
        return _LEASE.validate_json(await self._post("/v1/lines/lease", body))

    async def release_line(self, lease_id: UUID, body: ReleaseRequest) -> None:
        await self._post(f"/v1/lines/{lease_id}/release", body)

    @_transfer
    async def put_file(self, upload: PresignedUpload, path: Path) -> None:
        """按预签名地址流式上传；请求头必须和签名时一致。"""

        async def chunks() -> AsyncIterator[bytes]:
            with path.open("rb") as file:
                while chunk := await asyncio.to_thread(file.read, CHUNK):
                    yield chunk

        response = await self._files.put(upload.url, content=chunks(), headers=upload.headers)
        response.raise_for_status()

    async def aclose(self) -> None:
        await self._http.aclose()
        await self._files.aclose()

    async def _post(self, path: str, body: BaseModel) -> bytes:
        response = await self._http.post(path, json=body.model_dump(mode="json"))
        if response.status_code == 409:
            raise StaleAttempt(response.json()["detail"])
        return response.raise_for_status().content
