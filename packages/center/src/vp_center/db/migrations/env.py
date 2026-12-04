"""Alembic 入口：只在 vp-center migrate 里用调用方给的连接执行。"""

from alembic import context

import vp_center.db.tables
import vp_center.domain.tables
import vp_center.proxies.tables  # noqa: F401
from vp_center.db.base import Base

context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=Base.metadata,
)
with context.begin_transaction():
    context.run_migrations()
