"""名单里的二维码图片：导入时用 Pillow 认出真实格式，Excel 放不进的格式转成 PNG；页面按达人取图。"""

from dataclasses import dataclass
from io import BytesIO
from uuid import UUID

from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.app.errors import NotFound
from vp_center.domain.tables import QrCode

EXCEL_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif"}
"""Excel 能直接放的格式，原样保存。"""


@dataclass(frozen=True)
class QrImage:
    content: bytes
    media_type: str


def normalize(content: bytes) -> QrImage | None:
    """认出图片的真实格式（不信扩展名）；其他格式转成 PNG，读不出来的返回 None。"""
    try:
        with Image.open(BytesIO(content)) as image:
            image.load()
            if media_type := EXCEL_FORMATS.get(image.format or ""):
                return QrImage(content, media_type)
            output = BytesIO()
            image.convert("RGBA").save(output, "PNG")
    except OSError:
        return None
    return QrImage(output.getvalue(), "image/png")


async def load(session: AsyncSession, creator_id: UUID) -> QrCode:
    if (qr := await session.get(QrCode, creator_id)) is None:
        raise NotFound("没有二维码图片")
    return qr
