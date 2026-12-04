"""批次回调：建批次时填了 callback_url 的，批次完成或取消后向它 POST 一条 JSON。

改批次状态的同一个事务里写一条待发记录（发件箱），提交了才会发，中枢重启也不会漏；
后台循环每隔几秒取出到期的记录发送，发送时不占着数据库事务。重做让批次再次完成时会再发一次。
不让回调被拿来探测内网：建批次时拒绝写成 localhost 或内网 IP 的地址；发送前解析域名，
解析出的地址都得是公网的，并直接连检查过的地址（连接时不会再被解析到内网），也不跟随跳转。
VP_CENTER_WEBHOOK_ALLOW_PRIVATE=true 时这些都不限制。
接收方回 2xx 算送达；其他状态码或连不上时隔 10 秒、30 秒、2 分钟、10 分钟再发，一共 5 次，
地址被拦下的不再发。设了 VP_CENTER_WEBHOOK_SECRET 时，X-VP-Signature 是 sha256= 加
请求体原文的 HMAC-SHA256（十六进制）。
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import re
import socket
from datetime import timedelta
from ipaddress import IPv4Address, IPv6Address
from typing import Any
from uuid import uuid7

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.app.errors import Unprocessable
from vp_center.db.base import Database, utcnow
from vp_center.domain.events import EventKind
from vp_center.domain.schemas import BatchView
from vp_center.domain.tables import (
    Batch,
    Creator,
    DeliveryStatus,
    WebhookDelivery,
    Work,
    status_counts,
)

MAX_URL = 2048
DOMAIN = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*\.?")
"""域名（中文域名已转成 xn-- 形式）。"""
BACKOFF = (
    timedelta(seconds=10),
    timedelta(seconds=30),
    timedelta(minutes=2),
    timedelta(minutes=10),
)
"""第几次没发成功后隔多久再发；用完就记为失败，所以一共发 len(BACKOFF) + 1 次。"""
CLAIM = 10
"""每轮最多取出几条同时发送。"""
LEASE = timedelta(minutes=5)
"""取出时先把发送时间推后这么久，发送期间不会被再次取出；中枢中途退出的，过后照常重发。"""
MAX_ERROR = 500
BATCH_FIELDS = {"id", "name", "status", "created_at", "finished_at"}
"""通知里带的批次字段，格式和 GET /api/batches/{id} 一样。"""
INVALID_URL = "回调地址要是 http:// 或 https:// 开头的完整地址，不超过 2048 个字符"
PRIVATE_URL = "回调地址不能是本机或内网地址；确实需要时设 VP_CENTER_WEBHOOK_ALLOW_PRIVATE=true"


class Blocked(Exception):
    """回调地址解析到了本机或内网。"""


async def enqueue(session: AsyncSession, batch: Batch, event: EventKind) -> None:
    """批次刚完成或取消（调用方已改好状态）：填了回调地址的写一条待发记录，和改状态同一个事务。"""
    if batch.callback_url is None:
        return
    delivery_id, now = uuid7(), utcnow()
    view = BatchView.model_validate(batch).model_dump(mode="json", include=BATCH_FIELDS)
    base = f"/api/batches/{batch.id}"
    payload = {
        "event": event.value,
        "delivery_id": str(delivery_id),
        "occurred_at": view["finished_at"],
        "batch": view,
        "counts": {
            "creators": (await status_counts(session, Creator, [batch.id]))[batch.id],
            "works": (await status_counts(session, Work, [batch.id]))[batch.id],
        },
        "endpoints": {
            "batch": base,
            "creators": f"{base}/creators",
            "export_xlsx": f"{base}/export.xlsx",
            "export_diagnostics_csv": f"{base}/diagnostics.csv",
        },
    }
    session.add(
        WebhookDelivery(
            batch_id=batch.id,
            event=event,
            url=batch.callback_url,
            payload=payload,
            created_at=now,
            next_attempt_at=now,
            id=delivery_id,
        )
    )


class Webhooks:
    def __init__(
        self, database: Database, *, secret: str, allow_private: bool, timeout: float
    ) -> None:
        self._database = database
        self._secret = secret.encode()
        self._allow_private = allow_private
        self._timeout = timeout
        self._http = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": "video-platform-center"},
        )

    def check(self, url: str) -> str:
        """建批次时检查回调地址：http(s) 开头、主机名合法、不超过 2048 个字符。不放行内网时，
        写成 localhost 或内网 IP 的直接拒绝；域名到发送时再解析检查。"""
        try:
            parsed = httpx.URL(url)
        except httpx.InvalidURL:
            raise Unprocessable(INVALID_URL) from None
        host = parsed.raw_host.decode()
        address = _ip(host)
        if (
            len(url) > MAX_URL
            or parsed.scheme not in ("http", "https")
            or not (address is not None or DOMAIN.fullmatch(host))
            or not 0 < (parsed.port or 80) < 65536
        ):
            raise Unprocessable(INVALID_URL)
        name = host.rstrip(".")
        local = name == "localhost" or name.endswith(".localhost")
        if not self._allow_private and (local or (address is not None and not _public(address))):
            raise Unprocessable(PRIVATE_URL)
        return url

    async def deliver_due(self) -> None:
        """取出到期的待发记录同时发送，各自记下结果。"""
        async with self._database.transaction() as session:
            now = utcnow()
            due = (
                await session.scalars(
                    select(WebhookDelivery)
                    .where(
                        WebhookDelivery.status == DeliveryStatus.PENDING,
                        WebhookDelivery.next_attempt_at <= now,
                    )
                    .order_by(WebhookDelivery.next_attempt_at)
                    .limit(CLAIM)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for delivery in due:
                delivery.next_attempt_at = now + LEASE
        await asyncio.gather(*(self._deliver(delivery) for delivery in due))

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _deliver(self, delivery: WebhookDelivery) -> None:
        """发一次并记下结果：2xx 算送达，地址被拦下的直接失败，其他的按退避再发。"""
        attempts = delivery.attempts + 1
        values: dict[str, Any] = {"attempts": attempts, "last_status_code": None}
        try:
            values["last_status_code"] = code = await self._post(delivery)
        except Blocked as error:
            values |= {"status": DeliveryStatus.FAILED, "last_error": str(error)}
        except (httpx.HTTPError, OSError) as error:
            values |= _retry(attempts, f"{type(error).__name__}: {error}")
        else:
            if 200 <= code < 300:
                values |= {
                    "status": DeliveryStatus.DELIVERED,
                    "delivered_at": utcnow(),
                    "last_error": None,
                }
            else:
                values |= _retry(attempts, f"接收方返回 HTTP {code}")
        async with self._database.transaction() as session:
            await session.execute(
                update(WebhookDelivery).where(WebhookDelivery.id == delivery.id).values(values)
            )

    async def _post(self, delivery: WebhookDelivery) -> int:
        """签好名发一次，返回状态码；不读响应体。"""
        body = json.dumps(delivery.payload, ensure_ascii=False).encode()
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "X-VP-Event": delivery.event,
            "X-VP-Delivery": str(delivery.id),
        }
        if self._secret:
            digest = hmac.new(self._secret, body, hashlib.sha256).hexdigest()
            headers["X-VP-Signature"] = f"sha256={digest}"
        url, extensions = httpx.URL(delivery.url), {}
        if not self._allow_private:
            # 直接连检查过的地址；Host 和 TLS 校验证书用的主机名不变。
            headers["Host"] = url.netloc.decode()
            extensions["sni_hostname"] = url.raw_host.decode()
            url = url.copy_with(host=await self._public_address(url))
        async with self._http.stream(
            "POST", url, content=body, headers=headers, extensions=extensions
        ) as response:
            return response.status_code

    async def _public_address(self, url: httpx.URL) -> str:
        """解析主机名，解析出的地址都是公网的才返回第一个，否则拦下。"""
        async with asyncio.timeout(self._timeout):
            infos = await asyncio.get_running_loop().getaddrinfo(
                url.raw_host.decode(), url.port, type=socket.SOCK_STREAM
            )
        addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
        if private := [str(address) for address in addresses if not _public(address)]:
            raise Blocked(f"回调地址 {url.host} 解析到本机或内网地址 {', '.join(private)}，不发送")
        return str(addresses[0])


def _retry(attempts: int, error: str) -> dict[str, Any]:
    """没发成功：还有次数就按退避等下一次，用完了记为失败。"""
    values: dict[str, Any] = {"last_error": error[:MAX_ERROR]}
    if attempts > len(BACKOFF):
        return values | {"status": DeliveryStatus.FAILED}
    return values | {"next_attempt_at": utcnow() + BACKOFF[attempts - 1]}


def _ip(host: str) -> IPv4Address | IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _public(address: IPv4Address | IPv6Address) -> bool:
    """公网地址：不是本机、内网、链路本地、保留或组播地址。"""
    return address.is_global and not address.is_multicast
