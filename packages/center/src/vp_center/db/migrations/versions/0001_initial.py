"""公开版初始结构：任务、批次、节点、线路和原始视频对象。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "batches",
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("source", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("max_works", sa.Integer(), nullable=False),
        sa.Column("cutoff", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("callback_url", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_batches")),
    )
    op.create_index(op.f("ix_batches_created_at"), "batches", ["created_at"], unique=False)
    op.create_index(op.f("ix_batches_status"), "batches", ["status"], unique=False)
    op.create_table(
        "nodes",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("roles", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("protocol", sa.Integer(), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("caps", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nodes")),
    )
    op.create_table(
        "objects",
        sa.Column("key", sa.String(length=512), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("content_type", sa.String(length=128), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delete_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_objects")),
    )
    op.create_index("ix_objects_delete_after", "objects", ["delete_after"], unique=False)
    op.create_table(
        "proxy_folders",
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["proxy_folders.id"],
            name=op.f("fk_proxy_folders_parent_id_proxy_folders"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_proxy_folders")),
    )
    op.create_index(
        op.f("ix_proxy_folders_parent_id"), "proxy_folders", ["parent_id"], unique=False
    )
    op.create_table(
        "proxy_leases",
        sa.Column("node_id", sa.String(length=128), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("use", sa.String(length=16), nullable=False),
        sa.Column("line", sa.String(length=160), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("proxy_id", sa.Uuid(), nullable=True),
        sa.Column("attempt_id", sa.Uuid(), nullable=True),
        sa.Column("probe", sa.Boolean(), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("listing_result", sa.String(length=16), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("bytes_transferred", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_proxy_leases")),
    )
    op.create_index("ix_proxy_leases_acquired_at", "proxy_leases", ["acquired_at"], unique=False)
    op.create_index("ix_proxy_leases_attempt_id", "proxy_leases", ["attempt_id"], unique=False)
    op.create_index(
        "ix_proxy_leases_node",
        "proxy_leases",
        ["node_id"],
        unique=False,
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.create_index(
        "ix_proxy_leases_open",
        "proxy_leases",
        ["use", "line"],
        unique=False,
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.create_table(
        "proxy_lines",
        sa.Column("use", sa.String(length=16), nullable=False),
        sa.Column("key", sa.String(length=160), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("score", sa.Double(), nullable=False),
        sa.Column("allowed", sa.Double(), nullable=True),
        sa.Column("backoff", sa.Integer(), nullable=False),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("throttled_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("ewma_latency_ms", sa.Double(), nullable=True),
        sa.Column("baseline_latency_ms", sa.Double(), nullable=True),
        sa.Column("ewma_bps", sa.Double(), nullable=True),
        sa.Column("alpha_ok", sa.Double(), nullable=False),
        sa.Column("beta_fail", sa.Double(), nullable=False),
        sa.Column("pacing_ms", sa.Integer(), nullable=False),
        sa.Column("next_available_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("use", "key", name=op.f("pk_proxy_lines")),
    )
    op.create_table(
        "tasks",
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_eligible_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("node_id", sa.String(length=128), nullable=True),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("creator_id", sa.Uuid(), nullable=True),
        sa.Column("work_id", sa.Uuid(), nullable=True),
        sa.Column("run", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("expiries", sa.Integer(), nullable=False),
        sa.Column("avoid", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("current_attempt_id", sa.Uuid(), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("outputs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tasks")),
    )
    op.create_index(
        "ix_tasks_active_work",
        "tasks",
        ["work_id"],
        unique=False,
        postgresql_where=sa.text("status IN ('pending', 'running') AND work_id IS NOT NULL"),
    )
    op.create_index(op.f("ix_tasks_batch_id"), "tasks", ["batch_id"], unique=False)
    op.create_index(
        "ix_tasks_claim",
        "tasks",
        ["kind", "deadline_at", "next_eligible_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(op.f("ix_tasks_creator_id"), "tasks", ["creator_id"], unique=False)
    op.create_index(op.f("ix_tasks_work_id"), "tasks", ["work_id"], unique=False)
    op.create_table(
        "attempts",
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("run", sa.Integer(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("node_id", sa.String(length=128), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fail_class", sa.String(length=16), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["task_id"], ["tasks.id"], name=op.f("fk_attempts_task_id_tasks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attempts")),
    )
    op.create_index(
        "ix_attempts_completed",
        "attempts",
        ["ended_at"],
        unique=False,
        postgresql_where=sa.text("status = 'completed'"),
    )
    op.create_index(
        "ix_attempts_lease",
        "attempts",
        ["lease_expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "ix_attempts_node",
        "attempts",
        ["node_id"],
        unique=False,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index("ix_attempts_task_id", "attempts", ["task_id"], unique=False)
    op.create_table(
        "creators",
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("row", sa.Integer(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("handle", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("oecuid", sa.String(length=64), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("crawl_conclusion", sa.String(length=16), nullable=True),
        sa.Column("crawled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("platform_user_id", sa.String(length=64), nullable=True),
        sa.Column("nickname", sa.Text(), nullable=True),
        sa.Column("profile_url", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["batch_id"],
            ["batches.id"],
            name=op.f("fk_creators_batch_id_batches"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_creators")),
        sa.UniqueConstraint("batch_id", "position", name=op.f("uq_creators_batch_id_position")),
    )
    op.create_index("ix_creators_batch_status", "creators", ["batch_id", "status"], unique=False)
    op.create_table(
        "events",
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("creator_id", sa.Uuid(), nullable=True),
        sa.Column("work_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["batch_id"],
            ["batches.id"],
            name=op.f("fk_events_batch_id_batches"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_events")),
    )
    op.create_index("ix_events_batch_id", "events", ["batch_id", "occurred_at"], unique=False)
    op.create_index(op.f("ix_events_creator_id"), "events", ["creator_id"], unique=False)
    op.create_index("ix_events_kind", "events", ["kind", "occurred_at"], unique=False)
    op.create_index(op.f("ix_events_work_id"), "events", ["work_id"], unique=False)
    op.create_table(
        "node_commands",
        sa.Column("node_id", sa.String(length=128), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("acked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["node_id"],
            ["nodes.id"],
            name=op.f("fk_node_commands_node_id_nodes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_node_commands")),
    )
    op.create_index(
        "ix_node_commands_pending",
        "node_commands",
        ["node_id"],
        unique=False,
        postgresql_where=sa.text("acked_at IS NULL"),
    )
    op.create_table(
        "proxies",
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("protocol", sa.String(length=8), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=True),
        sa.Column("username", sa.String(length=255), nullable=True),
        sa.Column("password", sa.Text(), nullable=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("dynamic", sa.Boolean(), nullable=False),
        sa.Column("refresh_url", sa.Text(), nullable=True),
        sa.Column("folder_id", sa.Uuid(), nullable=True),
        sa.Column("node_id", sa.String(length=128), nullable=True),
        sa.Column("max_leases", sa.Integer(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("exit_ip", sa.String(length=64), nullable=True),
        sa.Column("line", sa.String(length=160), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tested_by", sa.String(length=128), nullable=True),
        sa.Column("test_task_id", sa.Uuid(), nullable=True),
        sa.Column("single_mbps", sa.Double(), nullable=True),
        sa.Column("parallel_mbps", sa.Double(), nullable=True),
        sa.Column("speed_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("speed_error", sa.Text(), nullable=True),
        sa.Column("speed_task_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["folder_id"], ["proxy_folders.id"], name=op.f("fk_proxies_folder_id_proxy_folders")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_proxies")),
        sa.UniqueConstraint(
            "host",
            "port",
            "username",
            "node_id",
            name=op.f("uq_proxies_host_port_username_node_id"),
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(op.f("ix_proxies_folder_id"), "proxies", ["folder_id"], unique=False)
    op.create_index(op.f("ix_proxies_speed_task_id"), "proxies", ["speed_task_id"], unique=False)
    op.create_index(op.f("ix_proxies_test_task_id"), "proxies", ["test_task_id"], unique=False)
    op.create_table(
        "webhook_deliveries",
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("event", sa.String(length=32), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["batch_id"],
            ["batches.id"],
            name=op.f("fk_webhook_deliveries_batch_id_batches"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_deliveries")),
    )
    op.create_index(
        op.f("ix_webhook_deliveries_batch_id"), "webhook_deliveries", ["batch_id"], unique=False
    )
    op.create_index(
        "ix_webhook_deliveries_due",
        "webhook_deliveries",
        ["next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_table(
        "proxy_rules",
        sa.Column("use", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.String(length=128), nullable=True),
        sa.Column("folder_id", sa.Uuid(), nullable=True),
        sa.Column("proxy_id", sa.Uuid(), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("weight", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["folder_id"], ["proxy_folders.id"], name=op.f("fk_proxy_rules_folder_id_proxy_folders")
        ),
        sa.ForeignKeyConstraint(
            ["proxy_id"], ["proxies.id"], name=op.f("fk_proxy_rules_proxy_id_proxies")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_proxy_rules")),
    )
    op.create_index("ix_proxy_rules_use", "proxy_rules", ["use", "node_id"], unique=False)
    op.create_table(
        "qr_codes",
        sa.Column("creator_id", sa.Uuid(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("media_type", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["creator_id"],
            ["creators.id"],
            name=op.f("fk_qr_codes_creator_id_creators"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("creator_id", name=op.f("pk_qr_codes")),
    )
    op.create_table(
        "works",
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("creator_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("platform_id", sa.String(length=64), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("topics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("ticket", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("resolves", sa.Integer(), nullable=False),
        sa.Column("raw_sha256", sa.String(length=64), nullable=True),
        sa.Column("duration_seconds", sa.Double(), nullable=True),
        sa.Column("raw_size", sa.BigInteger(), nullable=True),
        sa.Column("raw_object_key", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["batches.id"], name=op.f("fk_works_batch_id_batches"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["creator_id"],
            ["creators.id"],
            name=op.f("fk_works_creator_id_creators"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_works")),
        sa.UniqueConstraint("creator_id", "position", name=op.f("uq_works_creator_id_position")),
    )
    op.create_index("ix_works_batch_status", "works", ["batch_id", "status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_works_batch_status", table_name="works")
    op.drop_table("works")
    op.drop_table("qr_codes")
    op.drop_index("ix_proxy_rules_use", table_name="proxy_rules")
    op.drop_table("proxy_rules")
    op.drop_index(
        "ix_webhook_deliveries_due",
        table_name="webhook_deliveries",
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.drop_index(op.f("ix_webhook_deliveries_batch_id"), table_name="webhook_deliveries")
    op.drop_table("webhook_deliveries")
    op.drop_index(op.f("ix_proxies_test_task_id"), table_name="proxies")
    op.drop_index(op.f("ix_proxies_speed_task_id"), table_name="proxies")
    op.drop_index(op.f("ix_proxies_folder_id"), table_name="proxies")
    op.drop_table("proxies")
    op.drop_index(
        "ix_node_commands_pending",
        table_name="node_commands",
        postgresql_where=sa.text("acked_at IS NULL"),
    )
    op.drop_table("node_commands")
    op.drop_index(op.f("ix_events_work_id"), table_name="events")
    op.drop_index("ix_events_kind", table_name="events")
    op.drop_index(op.f("ix_events_creator_id"), table_name="events")
    op.drop_index("ix_events_batch_id", table_name="events")
    op.drop_table("events")
    op.drop_index("ix_creators_batch_status", table_name="creators")
    op.drop_table("creators")
    op.drop_index("ix_attempts_task_id", table_name="attempts")
    op.drop_index(
        "ix_attempts_node", table_name="attempts", postgresql_where=sa.text("status = 'running'")
    )
    op.drop_index(
        "ix_attempts_lease", table_name="attempts", postgresql_where=sa.text("status = 'running'")
    )
    op.drop_index(
        "ix_attempts_completed",
        table_name="attempts",
        postgresql_where=sa.text("status = 'completed'"),
    )
    op.drop_table("attempts")
    op.drop_index(op.f("ix_tasks_work_id"), table_name="tasks")
    op.drop_index(op.f("ix_tasks_creator_id"), table_name="tasks")
    op.drop_index(
        "ix_tasks_claim", table_name="tasks", postgresql_where=sa.text("status = 'pending'")
    )
    op.drop_index(op.f("ix_tasks_batch_id"), table_name="tasks")
    op.drop_index(
        "ix_tasks_active_work",
        table_name="tasks",
        postgresql_where=sa.text("status IN ('pending', 'running') AND work_id IS NOT NULL"),
    )
    op.drop_table("tasks")
    op.drop_table("proxy_lines")
    op.drop_index(
        "ix_proxy_leases_open",
        table_name="proxy_leases",
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.drop_index(
        "ix_proxy_leases_node",
        table_name="proxy_leases",
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.drop_index("ix_proxy_leases_attempt_id", table_name="proxy_leases")
    op.drop_index("ix_proxy_leases_acquired_at", table_name="proxy_leases")
    op.drop_table("proxy_leases")
    op.drop_index(op.f("ix_proxy_folders_parent_id"), table_name="proxy_folders")
    op.drop_table("proxy_folders")
    op.drop_index("ix_objects_delete_after", table_name="objects")
    op.drop_table("objects")
    op.drop_table("nodes")
    op.drop_index(op.f("ix_batches_status"), table_name="batches")
    op.drop_index(op.f("ix_batches_created_at"), table_name="batches")
    op.drop_table("batches")
