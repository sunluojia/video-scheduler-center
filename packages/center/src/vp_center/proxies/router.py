"""线路和代理的接口：节点借还线路（/v1/lines），代理页的代理池、路由规则和线路健康（/api/proxies）。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from vp_center.domain.router import DatabaseDep
from vp_center.domain.schemas import Affected
from vp_center.proxies import views
from vp_center.proxies.dispatch import Lines
from vp_center.proxies.pool import Pool, proxy_view
from vp_center.proxies.schemas import (
    FolderIn,
    FolderPatch,
    FolderView,
    ImportIn,
    ImportResult,
    LineEvent,
    LineView,
    ProxyAction,
    ProxyIn,
    ProxyPage,
    ProxyPatch,
    ProxyView,
    RuleIn,
    RuleView,
)
from vp_contract import ClaimWaitHint, LeaseGrant, LeaseRequest, LineUse, ReleaseRequest

lines_router = APIRouter(prefix="/v1/lines", tags=["节点协议：线路"])
router = APIRouter(prefix="/api/proxies", tags=["代理"])


def _lines(request: Request) -> Lines:
    return request.app.state.lines


def _pool(request: Request) -> Pool:
    return request.app.state.pool


LinesDep = Annotated[Lines, Depends(_lines)]
PoolDep = Annotated[Pool, Depends(_pool)]


@lines_router.post("/lease")
async def lease(body: LeaseRequest, lines: LinesDep) -> LeaseGrant | ClaimWaitHint:
    """借一条线路；没有能借的就回多久以后再来。"""
    return await lines.lease(body)


@lines_router.post("/{lease_id}/release", status_code=204)
async def release(lease_id: UUID, body: ReleaseRequest, lines: LinesDep) -> None:
    """归还线路并报告表现；重复归还直接返回。"""
    await lines.release(lease_id, body)


@router.get("/folders")
async def list_folders(database: DatabaseDep, pool: PoolDep) -> list[FolderView]:
    async with database.transaction() as session:
        return await pool.folders(session)


@router.post("/folders", status_code=201)
async def create_folder(body: FolderIn, database: DatabaseDep, pool: PoolDep) -> FolderView:
    async with database.transaction() as session:
        return FolderView.model_validate(await pool.create_folder(session, body))


@router.patch("/folders/{folder_id}")
async def change_folder(
    folder_id: UUID, body: FolderPatch, database: DatabaseDep, pool: PoolDep
) -> FolderView:
    """改名、移到别的文件夹下，或者调整在同一层的先后。"""
    async with database.transaction() as session:
        return FolderView.model_validate(await pool.change_folder(session, folder_id, body))


@router.delete("/folders/{folder_id}", status_code=204)
async def delete_folder(folder_id: UUID, database: DatabaseDep, pool: PoolDep) -> None:
    """只删文件夹本身，里面的代理和子文件夹移到上一级。"""
    async with database.transaction() as session:
        await pool.delete_folder(session, folder_id)


@router.get("")
async def list_proxies(
    database: DatabaseDep,
    pool: PoolDep,
    folder_id: UUID | None = None,
    unfiled: bool = False,
    q: str | None = None,
    status: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> ProxyPage:
    """代理列表：选中文件夹时含子文件夹，unfiled 只看没放进文件夹的。"""
    async with database.transaction() as session:
        return await pool.proxies(
            session,
            folder_id=folder_id,
            unfiled=unfiled,
            q=q,
            status=status,
            offset=offset,
            limit=limit,
        )


@router.post("", status_code=201)
async def create_proxy(body: ProxyIn, database: DatabaseDep, pool: PoolDep) -> ProxyView:
    """添加一个代理并派测试。"""
    async with database.transaction() as session:
        return proxy_view(await pool.create(session, body))


@router.patch("/{proxy_id}")
async def change_proxy(
    proxy_id: UUID, body: ProxyPatch, database: DatabaseDep, pool: PoolDep
) -> ProxyView:
    """只改提交了的字段；地址、协议或凭据改了会重新测试。"""
    async with database.transaction() as session:
        return proxy_view(await pool.change(session, proxy_id, body))


@router.post("/import")
async def import_proxies(body: ImportIn, database: DatabaseDep, pool: PoolDep) -> ImportResult:
    """批量导入粘贴的文本，每行一个；preview 只识别不导入。"""
    async with database.transaction() as session:
        return await pool.import_text(session, body)


@router.post("/batch")
async def act(body: ProxyAction, database: DatabaseDep, pool: PoolDep) -> Affected:
    """对勾选的代理批量启用、停用、移动、删除、测试或测速。"""
    async with database.transaction() as session:
        return Affected(count=await pool.act(session, body))


@router.get("/rules")
async def list_rules(database: DatabaseDep, pool: PoolDep) -> list[RuleView]:
    async with database.transaction() as session:
        return await pool.rules(session)


@router.post("/rules", status_code=201)
async def create_rule(body: RuleIn, database: DatabaseDep, pool: PoolDep) -> RuleView:
    async with database.transaction() as session:
        return await pool.save_rule(session, body)


@router.put("/rules/{rule_id}")
async def update_rule(
    rule_id: UUID, body: RuleIn, database: DatabaseDep, pool: PoolDep
) -> RuleView:
    async with database.transaction() as session:
        return await pool.save_rule(session, body, rule_id)


@router.delete("/rules/{rule_id}", status_code=204)
async def delete_rule(rule_id: UUID, database: DatabaseDep, pool: PoolDep) -> None:
    async with database.transaction() as session:
        await pool.delete_rule(session, rule_id)


@router.get("/lines")
async def list_lines(
    database: DatabaseDep,
    use: LineUse | None = None,
    hours: Annotated[int, Query(ge=1, le=168)] = 24,
) -> list[LineView]:
    """线路健康：状态、正借出的次数、在上面的代理，以及最近每小时的表现。"""
    async with database.transaction() as session:
        return await views.lines(session, use, hours)


@router.get("/events")
async def list_events(
    database: DatabaseDep,
    use: LineUse | None = None,
    line: str | None = None,
    node_id: str | None = None,
    proxy_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[LineEvent]:
    """最近借出的线路和归还时报告的表现，新的在前。"""
    async with database.transaction() as session:
        return await views.events(
            session, use=use, line=line, node_id=node_id, proxy_id=proxy_id, limit=limit
        )
