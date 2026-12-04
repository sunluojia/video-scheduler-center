"""页面的实时更新：服务器推送事件（SSE）。"""

import asyncio
from collections.abc import AsyncIterable

from fastapi import APIRouter, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent

from vp_center.live.hub import LiveHub

MERGE_SECONDS = 0.5
"""短时间内的连续变化合并成一次推送。"""

router = APIRouter(prefix="/api/events", tags=["实时"])


@router.get("/stream", response_class=EventSourceResponse)
async def stream(request: Request) -> AsyncIterable[ServerSentEvent]:
    """数据变化时推送变了的话题，例如 batch:{id}、tasks、nodes；页面收到后自己重新读取。
    "*" 表示可能漏了通知，页面应整体刷新。"""
    hub: LiveHub = request.app.state.hub
    async with hub.subscribe() as subscription:
        while True:
            yield ServerSentEvent(event="changed", data=await subscription.next())
            await asyncio.sleep(MERGE_SECONDS)
