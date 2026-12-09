"""结算利润 V3：订单审核重算治理（重算修复 P0，PRP §4）。

- settlement_recalc_queue 加 4 列：heartbeat_at（租约按心跳判断）、not_before（短时合并，
  到点才领）、last_input_fingerprint（输入摘要，相同就跳过）、last_outcome（最近一次结果）。回填：
  heartbeat_at = started_at，not_before = requested_at（已在队列里的行升级后照常可领）。
- 新表 ops_settlement_recalc_control（单行）：自动重算暂停 / 恢复的当前状态。种子一行
  paused = true：生产升级前处于临时暂停，升级后保持暂停，由部署负责人核对遗留账期后再恢复。
- 新表 ops_settlement_recalc_control_log：暂停 / 恢复 / 手动重算的操作记录，只增不改；
  idempotency_key（暂停 / 恢复请求的 Idempotency-Key）部分唯一，重复请求只回放、不再改状态。

降级：队列里有 running 行（有 worker 正在算）就拒绝；控制日志有记录也拒绝（删了就查不到谁停过、
谁算过）。只删本迁移加的列和表，不动 0105 建的队列表本身和里面的行。

Revision ID: 20261209_0115_settlement_recalc_governance
Revises: 20261208_0114_wfs_pending_creation
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261209_0115_settlement_recalc_governance"
down_revision: str | Sequence[str] | None = "20261208_0114_wfs_pending_creation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

QUEUE = "settlement_recalc_queue"
CONTROL = "ops_settlement_recalc_control"
CONTROL_LOG = "ops_settlement_recalc_control_log"


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.add_column(QUEUE, sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(QUEUE, sa.Column("not_before", sa.DateTime(timezone=True), nullable=True))
    op.add_column(QUEUE, sa.Column("last_input_fingerprint", sa.String(64), nullable=True))
    op.add_column(QUEUE, sa.Column("last_outcome", sa.String(16), nullable=True))
    op.execute(
        f"UPDATE {QUEUE} SET heartbeat_at = started_at, not_before = requested_at "
        "WHERE heartbeat_at IS NULL AND not_before IS NULL"
    )

    op.create_table(
        CONTROL,
        sa.Column("control_key", sa.String(32), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("paused_by", sa.String(255), nullable=True),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("control_key = 'order_review_recalc'", name="single_row"),
        sa.PrimaryKeyConstraint("control_key", name=op.f(f"pk_{CONTROL}")),
    )
    op.execute(
        f"INSERT INTO {CONTROL} (control_key, paused, paused_by, paused_at, reason) "
        "VALUES ('order_review_recalc', true, 'migration_0115', now(), "
        "'升级时保持暂停：部署负责人核对遗留账期后再恢复')"
    )
    op.create_table(
        CONTROL_LOG,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("actor_id", sa.String(255), nullable=False),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("request_id", sa.String(128), nullable=True),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("action IN ('pause', 'resume', 'manual_recalc')", name="action"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{CONTROL_LOG}")),
    )
    op.create_index(f"ix_{CONTROL_LOG}_occurred_at", CONTROL_LOG, ["occurred_at"])
    op.create_index(
        f"uq_{CONTROL_LOG}_idempotency_key",
        CONTROL_LOG,
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    running = bind.execute(
        sa.text(f"select count(*) from {QUEUE} where status = 'running'")
    ).scalar_one()
    if running:
        raise RuntimeError(
            f"ROLLBACK BLOCKED: {QUEUE} has {running} running periods; pause the recalc "
            "(POST /api/finance/order-review/recalc-control) and wait until nothing is running"
        )
    logged = bind.execute(sa.text(f"select count(*) from {CONTROL_LOG}")).scalar_one()
    if logged:
        raise RuntimeError(
            f"ROLLBACK BLOCKED: {CONTROL_LOG} has {logged} records of who paused, resumed or "
            "recalculated; dropping it would lose that audit trail"
        )
    op.drop_index(f"uq_{CONTROL_LOG}_idempotency_key", table_name=CONTROL_LOG)
    op.drop_index(f"ix_{CONTROL_LOG}_occurred_at", table_name=CONTROL_LOG)
    op.drop_table(CONTROL_LOG)
    op.drop_table(CONTROL)
    for column in ("last_outcome", "last_input_fingerprint", "not_before", "heartbeat_at"):
        op.drop_column(QUEUE, column)
