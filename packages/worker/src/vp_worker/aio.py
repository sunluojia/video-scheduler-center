"""asyncio 的小工具。"""

import asyncio
from collections.abc import Awaitable


async def settle[T](job: Awaitable[T]) -> T:
    """跑完再响应取消：关浏览器、关连接这类收尾被取消时也先等它做完，再把取消抛出去，
    免得留下没关的 Chrome 或 curl 句柄。"""
    task = asyncio.ensure_future(job)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait([task])
        raise


async def run_all[T](*jobs: Awaitable[T]) -> list[T]:
    """一起跑完，按顺序返回各自的结果；有一个出错就取消其余的，等它们都停下再把这个错误
    原样抛出去，免得还有任务在用文件时文件就被删掉。"""
    tasks = [asyncio.ensure_future(job) for job in jobs]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
