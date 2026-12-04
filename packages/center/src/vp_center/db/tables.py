"""中枢核心表：节点、节点指令、任务、尝试和对象存储登记。

一个任务（tasks）每被认领一次就生成一次尝试（attempts）。不变式：尝试处于 running
当且仅当它是任务的当前尝试（tasks.current_attempt_id）。
"""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from sqlalchemy import BigInteger, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from vp_center.db.base import Base
from vp_contract import AttemptStatus, TaskStatus


class Node(Base):
    __tablename__ = "nodes"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    session_id: Mapped[UUID]
    """节点进程这次启动的会话。"""
    roles: Mapped[list[str]]
    protocol: Mapped[int]
    version: Mapped[str] = mapped_column(String(64))
    caps: Mapped[dict[str, Any]]
    registered_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    settings: Mapped[dict[str, Any]] = mapped_column(default_factory=dict)
    """页面上给节点设的参数（并发等），随心跳下发。"""
    withdrawn_at: Mapped[datetime | None] = mapped_column(default=None)
    """节点正常退出的时间；再次心跳时清空。"""


class Command(Base):
    """发给节点的指令，随心跳回复下发，直到节点确认。"""

    __tablename__ = "node_commands"
    __table_args__ = (
        Index("ix_node_commands_pending", "node_id", postgresql_where=text("acked_at IS NULL")),
    )

    node_id: Mapped[str] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]]
    created_at: Mapped[datetime]
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    acked_at: Mapped[datetime | None] = mapped_column(default=None)


class Task(Base):
    """任务。业务任务记着所属的批次、达人和作品，方便按批次暂停、取消和查看经过；
    这三列不设外键，作品重新抓取后旧任务留作历史。"""

    __tablename__ = "tasks"
    __table_args__ = (
        Index(
            "ix_tasks_claim",
            "kind",
            "deadline_at",
            "next_eligible_at",
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "ix_tasks_active_work",
            "work_id",
            postgresql_where=text("status IN ('pending', 'running') AND work_id IS NOT NULL"),
        ),
    )

    kind: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict[str, Any]]
    created_at: Mapped[datetime]
    next_eligible_at: Mapped[datetime]
    """不早于这个时间才能被认领（失败后的退避）。"""
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    status: Mapped[str] = mapped_column(String(16), default=TaskStatus.PENDING)
    deadline_at: Mapped[datetime | None] = mapped_column(default=None)
    """要赶在这之前做，例如下载要赶在票据过期前。同类任务认领时截止早的先派，
    没有截止的排在最后。"""
    node_id: Mapped[str | None] = mapped_column(String(128), default=None)
    """只让这台节点认领，例如代理测试要从节点自己的网络发出。"""
    batch_id: Mapped[UUID | None] = mapped_column(default=None, index=True)
    creator_id: Mapped[UUID | None] = mapped_column(default=None, index=True)
    work_id: Mapped[UUID | None] = mapped_column(default=None, index=True)
    run: Mapped[int] = mapped_column(default=1)
    """第几轮；页面上“重做”时加一，尝试次数重新算。"""
    attempts: Mapped[int] = mapped_column(default=0)
    """本轮认领过几次，也就是最新一次尝试的编号。"""
    failures: Mapped[int] = mapped_column(default=0)
    """本轮算次数的失败（retry）有几次。"""
    expiries: Mapped[int] = mapped_column(default=0)
    """本轮连续失联几次：尝试租约到期或节点崩溃重启，中间节点没正常报过结果。"""
    avoid: Mapped[list[str]] = mapped_column(default_factory=list)
    current_attempt_id: Mapped[UUID | None] = mapped_column(default=None)
    result: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    outputs: Mapped[dict[str, str]] = mapped_column(default_factory=dict)
    """产出文件：名字 → 对象存储的键。"""
    error: Mapped[str | None] = mapped_column(Text, default=None)
    error_code: Mapped[str | None] = mapped_column(String(64), default=None)


class Attempt(Base):
    __tablename__ = "attempts"
    __table_args__ = (
        Index("ix_attempts_task_id", "task_id"),
        Index(
            "ix_attempts_lease",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
        ),
        Index("ix_attempts_node", "node_id", postgresql_where=text("status = 'running'")),
        Index("ix_attempts_completed", "ended_at", postgresql_where=text("status = 'completed'")),
    )

    task_id: Mapped[UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    run: Mapped[int]
    attempt_no: Mapped[int]
    node_id: Mapped[str] = mapped_column(String(128))
    session_id: Mapped[UUID]
    claimed_at: Mapped[datetime]
    lease_expires_at: Mapped[datetime]
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    status: Mapped[str] = mapped_column(String(16), default=AttemptStatus.RUNNING)
    ended_at: Mapped[datetime | None] = mapped_column(default=None)
    fail_class: Mapped[str | None] = mapped_column(String(16), default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)


class StoredObject(Base):
    """对象存储里的一个文件。签发上传地址时先登记，完成时核对后转正。"""

    __tablename__ = "objects"
    __table_args__ = (Index("ix_objects_delete_after", "delete_after"),)

    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(BigInteger)
    content_type: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime]
    delete_after: Mapped[datetime]
    confirmed_at: Mapped[datetime | None] = mapped_column(default=None)
