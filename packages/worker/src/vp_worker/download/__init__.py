"""download 角色：凭媒体票据借下载线路拉视频，核对后上传原始视频。"""

import errno
from pathlib import Path
from typing import Any

from vp_contract import RAW_VIDEO, DownloadVideo, LineUse, Outcome, TaskKind
from vp_worker import lines
from vp_worker.download.media import Fetcher
from vp_worker.download.transfer import Stop, TooLarge
from vp_worker.job import Job, RoleHandlers, TaskFailure, TaskGone, TaskRetry, TaskWait
from vp_worker.settings import WorkerSettings

WAITING = frozenset({Outcome.PROXY_DOWN, Outcome.AUTH_FAILED, Outcome.THROTTLED})
"""线路的这几种问题属于环境问题：换条线路、等环境恢复，不算尝试次数。"""


def handlers(settings: WorkerSettings) -> RoleHandlers:
    fetcher = Fetcher(settings)

    async def download(job: Job) -> dict[str, Any]:
        video = DownloadVideo.model_validate(job.payload)
        path = job.work_dir / RAW_VIDEO
        sha256 = await fetch(job, fetcher, video, path)
        job.progress["stage"] = "uploading"
        await job.upload_raw(path, sha256)
        return {}

    roles = lines.handlers(settings)
    roles.tasks[TaskKind.DOWNLOAD] = download
    roles.closers.append(fetcher.close)
    return roles


async def fetch(job: Job, fetcher: Fetcher, video: DownloadVideo, path: Path) -> str:
    """借一条下载线路把视频拉到 path，归还时报告线路的表现；没下成就转成任务的失败。"""
    async with job.lines.lease(
        LineUse.DOWNLOAD, attempt_id=job.task.attempt_id, avoid=job.task.avoid
    ) as line:
        try:
            sha256 = await fetcher.fetch(line.grant.route, video, path, job.progress)
        except Stop as stop:
            line.report(stop.outcome, stop.reason, stop.retry_after)
            raise _failure(stop, line.grant.line) from None
        except TooLarge as error:
            line.report(Outcome.NORMAL)
            raise TaskGone(str(error), code="too_large") from None
        except OSError as error:
            if error.errno != errno.ENOSPC:
                raise
            line.report(Outcome.NORMAL)
            raise TaskWait("磁盘空间不足", retry_after=60, code="disk_full") from None
        line.report(Outcome.NORMAL, bytes_transferred=path.stat().st_size)
        return sha256


def _failure(stop: Stop, line: str) -> TaskFailure:
    """票据的问题交给中枢换票据；线路的问题避开这条线路再试，环境问题不算尝试次数。"""
    if stop.ticket is not None:
        return TaskRetry(stop.reason, ticket=stop.ticket)
    if stop.outcome in WAITING:
        return TaskWait(stop.reason, retry_after=stop.retry_after, avoid_line=line)
    return TaskRetry(stop.reason, retry_after=stop.retry_after, avoid_line=line)
