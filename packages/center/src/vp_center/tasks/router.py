"""任务接口：认领，以及一次尝试的上传、完成和失败。尝试失效时回 409。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from vp_center.tasks.ledger import TaskLedger
from vp_contract import (
    ClaimRequest,
    ClaimResponse,
    CompleteRequest,
    FailRequest,
    UploadRequest,
    UploadResponse,
)

router = APIRouter(prefix="/v1", tags=["节点协议：任务"])


def _ledger(request: Request) -> TaskLedger:
    return request.app.state.ledger


LedgerDep = Annotated[TaskLedger, Depends(_ledger)]


@router.post("/claims")
async def claim(body: ClaimRequest, ledger: LedgerDep) -> ClaimResponse:
    return await ledger.claim(body)


@router.post("/attempts/{attempt_id}/uploads")
async def request_uploads(
    attempt_id: UUID, body: UploadRequest, ledger: LedgerDep
) -> UploadResponse:
    return await ledger.request_uploads(attempt_id, body)


@router.post("/attempts/{attempt_id}/complete", status_code=204)
async def complete(attempt_id: UUID, body: CompleteRequest, ledger: LedgerDep) -> None:
    """重复上报直接返回 204；产出和对象存储对不上回 422。"""
    await ledger.complete(attempt_id, body)


@router.post("/attempts/{attempt_id}/fail", status_code=204)
async def fail(attempt_id: UUID, body: FailRequest, ledger: LedgerDep) -> None:
    await ledger.fail(attempt_id, body)
