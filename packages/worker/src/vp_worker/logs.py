"""日志：structlog 记带字段的结构化日志，httpx 等标准库 logging 的日志也走这套处理器。

默认输出给人看的文本；设置 VP_LOG_JSON=true 后一行一条 JSON，方便日志系统收集。
处理函数里记的日志自动带上尝试 ID 和任务类型（节点内核启动尝试时绑定）。
"""

import logging

import structlog
from structlog.typing import Processor


def setup(*, json: bool) -> None:
    if json:
        stamp = structlog.processors.TimeStamper(fmt="iso")
        render: list[Processor] = [
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ]
    else:
        stamp = structlog.processors.TimeStamper(fmt="%Y-%m-%d %H:%M:%S", utc=False)
        render = [structlog.dev.ConsoleRenderer()]
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        stamp,
    ]
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    handler = logging.StreamHandler()
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, *render],
        )
    )
    logging.basicConfig(level=logging.INFO, handlers=[handler])
