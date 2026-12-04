"""页面接口：批次、达人、作品，交付表和排障明细，以及原始视频读取。"""

import asyncio
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from vp_center.app.errors import Gone, NotFound
from vp_center.db.base import Database
from vp_center.domain import exports, qr, views
from vp_center.domain.batches import Batches
from vp_center.domain.insights import Insights, insights
from vp_center.domain.periods import Span, period_of
from vp_center.domain.roster import SUBMITTED, RosterRow, read_creators, read_roster
from vp_center.domain.schemas import (
    Affected,
    BatchPage,
    BatchRow,
    BatchView,
    CreateBatchJson,
    CreatorDetail,
    CreatorPage,
    CreatorView,
    RosterPreview,
    WorkDetail,
    WorkView,
)
from vp_center.domain.tables import Batch, Work, require
from vp_center.storage.registry import ObjectRegistry

router = APIRouter(prefix="/api", tags=["业务"])


def _database(request: Request) -> Database:
    return request.app.state.database


def _batches(request: Request) -> Batches:
    return request.app.state.batches


def _objects(request: Request) -> ObjectRegistry:
    return request.app.state.objects


DatabaseDep = Annotated[Database, Depends(_database)]
BatchesDep = Annotated[Batches, Depends(_batches)]
ObjectsDep = Annotated[ObjectRegistry, Depends(_objects)]
Links = Annotated[str | None, Form(description="每行一个账号、@账号或主页链接")]
CallbackUrl = Annotated[
    str | None, Form(description="批次完成或取消时向这个地址 POST 一条 JSON 通知")
]


@router.get("/batches")
async def list_batches(
    database: DatabaseDep,
    status: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> BatchPage:
    async with database.transaction() as session:
        return await views.batch_page(session, status, offset, limit)


@router.post("/batches/preview")
async def preview(file: UploadFile | None = None, links: Links = None) -> RosterPreview:
    """建批次前先看名单能读出什么：每行的账号、oecuid 和有没有二维码。"""
    rows, source = await _read(file, links)
    return views.preview(rows, source)


@router.post("/batches", status_code=201)
async def create_batch(
    batches: BatchesDep,
    name: Annotated[str, Form(min_length=1, max_length=128)],
    file: UploadFile | None = None,
    links: Links = None,
    start: Annotated[bool, Form()] = False,
    callback_url: CallbackUrl = None,
) -> BatchView:
    """上传 Excel 名单或粘贴主页链接建批次；可以同时开始。"""
    rows, source = await _read(file, links)
    batch = await batches.create(
        name.strip(),
        source,
        rows,
        start=start,
        callback_url=callback_url,
    )
    return BatchView.model_validate(batch)


@router.post("/batches/json", status_code=201)
async def create_batch_json(body: CreateBatchJson, batches: BatchesDep) -> BatchView:
    """用 JSON 名单建批次，适合脚本调用；可以同时开始，结束时回调 callback_url。"""
    rows = await asyncio.to_thread(read_creators, body.creators)
    batch = await batches.create(
        body.name.strip(),
        SUBMITTED,
        rows,
        start=body.start,
        callback_url=body.callback_url,
    )
    return BatchView.model_validate(batch)


@router.get("/batches/{batch_id}")
async def get_batch(batch_id: UUID, database: DatabaseDep) -> BatchRow:
    async with database.transaction() as session:
        return await views.batch_row(session, batch_id)


@router.delete("/batches/{batch_id}", status_code=204)
async def delete_batch(batch_id: UUID, batches: BatchesDep) -> None:
    await batches.delete(batch_id)


@router.post("/batches/{batch_id}/start")
async def start_batch(batch_id: UUID, batches: BatchesDep) -> BatchView:
    return BatchView.model_validate(await batches.start(batch_id))


@router.post("/batches/{batch_id}/pause")
async def pause_batch(batch_id: UUID, batches: BatchesDep) -> BatchView:
    """暂停采集；已锁定作品的下载照常。"""
    return BatchView.model_validate(await batches.pause(batch_id))


@router.post("/batches/{batch_id}/resume")
async def resume_batch(batch_id: UUID, batches: BatchesDep) -> BatchView:
    return BatchView.model_validate(await batches.resume(batch_id))


@router.post("/batches/{batch_id}/cancel")
async def cancel_batch(batch_id: UUID, batches: BatchesDep) -> BatchView:
    return BatchView.model_validate(await batches.cancel(batch_id))


@router.post("/batches/{batch_id}/retry-downloads")
async def retry_downloads(batch_id: UUID, batches: BatchesDep) -> Affected:
    """重新下载本批次中下载失败的视频。"""
    return Affected(count=await batches.retry_downloads(batch_id))


@router.post("/batches/{batch_id}/recrawl-failed")
async def recrawl_failed(batch_id: UUID, batches: BatchesDep) -> Affected:
    """重新采集需要重新采集的达人。"""
    return Affected(count=await batches.recrawl_failed(batch_id))


@router.get("/batches/{batch_id}/creators")
async def list_creators(
    batch_id: UUID,
    database: DatabaseDep,
    status: str | None = None,
    work_status: str | None = None,
    q: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> CreatorPage:
    """work_status 只看有这种状态作品的达人，例如 failed。"""
    async with database.transaction() as session:
        return await views.creator_page(session, batch_id, status, work_status, q, offset, limit)


@router.get("/batches/{batch_id}/export.xlsx", response_class=Response)
async def export_results(batch_id: UUID, database: DatabaseDep) -> Response:
    """交付表；批次进行中也可以导出当前结果。"""
    async with database.transaction() as session:
        batch = await require(session, Batch, batch_id)
        results = await exports.load_results(session, batch_id)
    content = await asyncio.to_thread(exports.build_workbook, results)
    return _attachment(content, exports.XLSX, f"{batch.name}-达人下载结果.xlsx")


@router.get("/batches/{batch_id}/diagnostics.csv", response_class=Response)
async def export_diagnostics(batch_id: UUID, database: DatabaseDep) -> Response:
    """排障明细：本批次每一次采集、取链和下载的尝试。"""
    async with database.transaction() as session:
        batch = await require(session, Batch, batch_id)
        rows = await exports.load_attempts(session, batch_id)
    content = await asyncio.to_thread(exports.build_diagnostics, batch, rows)
    return _attachment(content, "text/csv", f"{batch.name}-执行排障明细.csv")


@router.get("/creators/{creator_id}")
async def get_creator(creator_id: UUID, database: DatabaseDep) -> CreatorDetail:
    """达人的作品、下载结果和采集经过。"""
    async with database.transaction() as session:
        return await views.creator_detail(session, creator_id)


@router.get("/creators/{creator_id}/qr", response_class=Response)
async def creator_qr(creator_id: UUID, database: DatabaseDep) -> Response:
    async with database.transaction() as session:
        code = await qr.load(session, creator_id)
    return Response(code.content, media_type=code.media_type)


@router.post("/creators/{creator_id}/recrawl")
async def recrawl_creator(creator_id: UUID, batches: BatchesDep) -> CreatorView:
    return CreatorView.model_validate(await batches.recrawl_creator(creator_id))


@router.get("/works/{work_id}")
async def get_work(work_id: UUID, database: DatabaseDep) -> WorkDetail:
    """作品的各步任务、尝试和事件合成的经过，结果，以及还能查看的文件。"""
    async with database.transaction() as session:
        return await views.work_detail(session, work_id)


@router.post("/works/{work_id}/retry")
async def retry_work(work_id: UUID, batches: BatchesDep) -> WorkView:
    """重新下载已有结论的视频。"""
    return WorkView.model_validate(await batches.retry_work(work_id))


@router.post("/works/{work_id}/abandon")
async def abandon_work(work_id: UUID, batches: BatchesDep) -> WorkView:
    return WorkView.model_validate(await batches.abandon(work_id))


@router.get("/works/{work_id}/raw", response_class=StreamingResponse)
async def work_raw(
    work_id: UUID, request: Request, database: DatabaseDep, objects: ObjectsDep
) -> Response:
    """经中枢读取原始 MP4，支持按字节范围读取。过了保留期回 410。"""
    async with database.transaction() as session:
        work = await require(session, Work, work_id)
    if work.raw_object_key is None:
        raise NotFound("作品还没有原始视频")
    opened = await objects.open(work.raw_object_key, byte_range=request.headers.get("range"))
    if opened is None:
        raise Gone("原始视频已过保留期，需要时请重新下载")
    row, response = opened
    if response.status_code == 416:
        await response.aclose()
        return Response(status_code=416, headers={"Content-Range": f"bytes */{row.size}"})
    headers = {"Accept-Ranges": "bytes", "Content-Length": response.headers["Content-Length"]}
    if content_range := response.headers.get("Content-Range"):
        headers["Content-Range"] = content_range
    return StreamingResponse(
        response.aiter_raw(),
        status_code=response.status_code,
        media_type=row.content_type,
        headers=headers,
        background=BackgroundTask(response.aclose),
    )


@router.get("/insights")
async def get_insights(
    database: DatabaseDep, period: Span = Span.DAY, batch_id: UUID | None = None
) -> Insights:
    """一段时间（或一个批次）里各环节的数量、成功率、用时、失败原因和值得注意的情况。"""
    async with database.transaction() as session:
        return await insights(session, await period_of(session, period, batch_id))


async def _read(file: UploadFile | None, links: str | None) -> tuple[list[RosterRow], str]:
    content = await file.read() if file else None
    filename = file.filename if file else None
    return await asyncio.to_thread(read_roster, filename, content, links)


def _attachment(content: bytes, media_type: str, filename: str) -> Response:
    return Response(
        content,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )
