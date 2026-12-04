"""节点接口（/v1/nodes：心跳兼注册、正常退出）和集群页接口（/api/cluster：总览、节点、身份），
以及全站侧栏的待处理事项（/api/attention）。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request

from vp_center.cluster import views
from vp_center.cluster.schemas import (
    AttentionItem,
    ClusterOverview,
    CommandView,
    IdentityBoard,
    NodeDetail,
    NodeView,
    SettingsPatch,
)
from vp_center.cluster.service import Cluster, require_node
from vp_center.db.base import Database
from vp_center.domain.router import DatabaseDep
from vp_contract import (
    CommandType,
    HeartbeatRequest,
    HeartbeatResponse,
    IdentityRefresh,
    IdentityRetire,
    IdentityState,
)

nodes_router = APIRouter(prefix="/v1/nodes", tags=["节点协议：接入"])
router = APIRouter(prefix="/api", tags=["集群"])

NodeId = Annotated[str, Path(pattern=r"^[\w.-]+$", max_length=128)]
IdentityId = Annotated[str, Path(pattern=r"^[\w-]+$", max_length=64)]


def _cluster(request: Request) -> Cluster:
    return request.app.state.cluster


ClusterDep = Annotated[Cluster, Depends(_cluster)]


@nodes_router.put("/{node_id}")
async def heartbeat(
    node_id: NodeId, body: HeartbeatRequest, cluster: ClusterDep
) -> HeartbeatResponse:
    """心跳兼注册。协议版本不一致回 426。"""
    return await cluster.heartbeat(node_id, body)


@nodes_router.delete("/{node_id}", status_code=204)
async def withdraw(node_id: NodeId, cluster: ClusterDep) -> None:
    await cluster.withdraw(node_id)


@router.get("/cluster/overview")
async def overview(database: DatabaseDep, cluster: ClusterDep) -> ClusterOverview:
    """集群现在的样子：各类任务的排队和在做、节点在线情况、身份池合计、对象存储端点和待处理事项。"""
    async with database.transaction() as session:
        return await views.overview(session, cluster)


@router.get("/cluster/nodes")
async def list_nodes(database: DatabaseDep, cluster: ClusterDep) -> list[NodeView]:
    async with database.transaction() as session:
        return await views.nodes(session, cluster)


@router.get("/cluster/nodes/{node_id}")
async def get_node(node_id: NodeId, database: DatabaseDep, cluster: ClusterDep) -> NodeDetail:
    """节点详情：生效的设置和单独设过的项、实时快照、还没确认的指令。"""
    async with database.transaction() as session:
        node = await require_node(session, node_id)
        return await views.node_detail(session, cluster, node)


@router.patch("/cluster/nodes/{node_id}/settings")
async def change_settings(
    node_id: NodeId, body: SettingsPatch, database: DatabaseDep, cluster: ClusterDep
) -> NodeDetail:
    """改并发、身份目标数和预热并发，下一次心跳就带给节点，不用重启。"""
    async with database.transaction() as session:
        node = await cluster.change_settings(session, node_id, body)
        return await views.node_detail(session, cluster, node)


@router.delete("/cluster/nodes/{node_id}", status_code=204)
async def remove_node(node_id: NodeId, cluster: ClusterDep) -> None:
    """删掉离线节点的登记；在线的回 409。"""
    await cluster.remove(node_id)


@router.get("/cluster/identities")
async def list_identities(
    database: DatabaseDep,
    cluster: ClusterDep,
    node_id: str | None = None,
    state: IdentityState | None = None,
) -> IdentityBoard:
    """各 crawl 节点心跳报来的身份，可以只看某台节点或某种状态。"""
    async with database.transaction() as session:
        return await views.identities(session, cluster, node_id, state)


@router.post("/cluster/nodes/{node_id}/identities/refresh", status_code=202)
async def refresh_pool(node_id: NodeId, database: DatabaseDep, cluster: ClusterDep) -> CommandView:
    """让节点的身份全部重新预热。"""
    return await _send(database, cluster, node_id, CommandType.IDENTITY_REFRESH, IdentityRefresh())


@router.post("/cluster/nodes/{node_id}/identities/{identity_id}/refresh", status_code=202)
async def refresh_identity(
    node_id: NodeId, identity_id: IdentityId, database: DatabaseDep, cluster: ClusterDep
) -> CommandView:
    """让这个身份重新预热，冷却也不等了。"""
    order = IdentityRefresh(identity_id=identity_id)
    return await _send(database, cluster, node_id, CommandType.IDENTITY_REFRESH, order)


@router.post("/cluster/nodes/{node_id}/identities/{identity_id}/retire", status_code=202)
async def retire_identity(
    node_id: NodeId, identity_id: IdentityId, database: DatabaseDep, cluster: ClusterDep
) -> CommandView:
    """退休这个身份，节点随后补一个新的。"""
    order = IdentityRetire(identity_id=identity_id)
    return await _send(database, cluster, node_id, CommandType.IDENTITY_RETIRE, order)


@router.get("/attention")
async def attention(database: DatabaseDep, cluster: ClusterDep) -> list[AttentionItem]:
    """侧栏的待处理事项。"""
    async with database.transaction() as session:
        return await views.attention(session, cluster)


async def _send(
    database: Database,
    cluster: Cluster,
    node_id: str,
    command: CommandType,
    order: IdentityRefresh | IdentityRetire,
) -> CommandView:
    """指令随节点下一次心跳下发，节点处理后在再下一次心跳确认。"""
    async with database.transaction() as session:
        row = await cluster.command(session, node_id, command, order.model_dump(mode="json"))
        return CommandView.model_validate(row)
