"""原始视频登记：按 SHA-256 存放，签发上传地址，确认文件大小，到期清理。"""

from datetime import datetime, timedelta
from enum import StrEnum

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.app.errors import Unprocessable
from vp_center.db.base import Database, utcnow
from vp_center.db.tables import StoredObject
from vp_center.storage.sigv4 import S3Client
from vp_contract import RAW_VIDEO, ArtifactOutput, PresignedUpload, UploadFileSpec

UPLOAD_EXPIRES = 900
UNCONFIRMED_TTL = timedelta(days=1)
"""签发了上传地址、但没有随完成确认的文件，最多留这么久。"""
ORPHAN_AGE = timedelta(days=1)
"""桶里没登记的文件（例如数据库恢复到了旧状态），放这么久以后清掉。"""
RAW_PREFIX = "raw/"


class ObjectKind(StrEnum):
    RAW = "raw"


def _key(sha256: str) -> str:
    return f"{RAW_PREFIX}{sha256}.mp4"


class ObjectRegistry:
    def __init__(self, database: Database, s3: S3Client, retention: timedelta) -> None:
        self._database = database
        self._s3 = s3
        self._retention = retention

    async def mint_upload(
        self, session: AsyncSession, spec: UploadFileSpec, *, endpoint: str
    ) -> PresignedUpload:
        """先登记原始视频，再签发上传地址。"""
        if spec.name != RAW_VIDEO or spec.content_type != "video/mp4" or not spec.size:
            raise Unprocessable("产出必须是非空的原始 MP4 视频")
        now = utcnow()
        key = _key(spec.sha256)
        stmt = insert(StoredObject).values(
            key=key,
            sha256=spec.sha256,
            size=spec.size,
            content_type=spec.content_type,
            kind=ObjectKind.RAW,
            created_at=now,
            delete_after=now + UNCONFIRMED_TTL,
        )
        size = await session.scalar(
            stmt.on_conflict_do_update(
                index_elements=[StoredObject.key],
                set_={
                    "delete_after": func.greatest(
                        StoredObject.delete_after, stmt.excluded.delete_after
                    )
                },
            ).returning(StoredObject.size)
        )
        if size != spec.size:
            raise Unprocessable("原始视频的大小和已登记记录不符")
        url, headers = self._s3.presign_put(
            key,
            endpoint_name=endpoint,
            content_length=spec.size,
            content_type=spec.content_type,
            expires=UPLOAD_EXPIRES,
        )
        return PresignedUpload(
            url=url, headers=headers, expires_at=now + timedelta(seconds=UPLOAD_EXPIRES)
        )

    async def confirm(self, session: AsyncSession, output: ArtifactOutput) -> str:
        """核对已申请的原始视频确实上传，延长保留期并返回对象键。"""
        key = _key(output.sha256)
        row = await session.get(StoredObject, key, with_for_update=True)
        if output.name != RAW_VIDEO or row is None or row.size != output.size:
            raise Unprocessable("原始视频和申请上传的记录不符")
        size = await self._s3.head(key)
        if size is None:
            raise Unprocessable("原始视频还没有上传")
        if size != row.size:
            raise Unprocessable(f"对象存储中的原始视频是 {size} 字节，应为 {row.size}")
        now = utcnow()
        row.confirmed_at = now
        row.delete_after = max(row.delete_after, now + self._retention)
        return row.key

    async def open(
        self, key: str, *, byte_range: str | None = None
    ) -> tuple[StoredObject, httpx.Response] | None:
        """流式读取一个已确认、还没到期的文件；不在了返回 None。调用方读完后关闭响应。"""
        async with self._database.transaction() as session:
            row = await session.get(StoredObject, key)
        if row is None or row.confirmed_at is None or row.delete_after < utcnow():
            return None
        response = await self._s3.open(key, byte_range=byte_range)
        return None if response is None else (row, response)

    async def sweep(self) -> int:
        """删掉到期的文件，以及桶里没有登记的旧文件。返回删了几个。"""
        now = utcnow()
        async with self._database.transaction() as session:
            expired = (
                await session.scalars(
                    select(StoredObject)
                    .where(StoredObject.delete_after < now)
                    .limit(1000)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for row in expired:
                await self._s3.delete(row.key)
                await session.delete(row)
        return len(expired) + await self._sweep_orphans(now - ORPHAN_AGE)

    async def _sweep_orphans(self, before: datetime) -> int:
        removed = 0
        batch: list[str] = []
        async for item in self._s3.list_prefix(RAW_PREFIX):
            if item.last_modified < before:
                batch.append(item.key)
            if len(batch) == 500:
                removed += await self._delete_unknown(batch)
                batch = []
        return removed + await self._delete_unknown(batch)

    async def _delete_unknown(self, keys: list[str]) -> int:
        if not keys:
            return 0
        async with self._database.transaction() as session:
            known = set(
                await session.scalars(select(StoredObject.key).where(StoredObject.key.in_(keys)))
            )
        orphans = [key for key in keys if key not in known]
        for key in orphans:
            await self._s3.delete(key)
        return len(orphans)
