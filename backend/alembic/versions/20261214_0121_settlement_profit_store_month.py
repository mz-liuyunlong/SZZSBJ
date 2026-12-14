"""结算利润（店铺 × 月）SP-1：结果表改列、自己的重算队列、暂停开关一行、页面与重算权限。

方案：features/finance/context/prp-settlement-profit-store-month-draft-20261212.md
v0.8 §3 第 1～6 条（本地草稿）。

- mart_settlement_profit_item_month：
  - 没有 ItemID 的订单行按 MSKU 落一行：item_id 改可空，加 msku；
    约束「item_id、msku 至少一个非空」；
    唯一性改成两条部分唯一索引（有 ItemID 按 店铺 + ItemID + 月，没有的按 店铺 + MSKU + 月）；
  - 汇率状态本表多一种 mixed（一个月里几期汇率不同，fx_rate 留空）；「final ⇔ 汇率非空」照旧；
  - 加 cost_total_cny、cost_incomplete_lines（货本为空没加进来的订单行数）、
    data_gaps（哪几列待数据）。
- settlement_store_month_recalc_queue：新表，键（店铺, 账单月），店铺 '*' 是「全店」行（给层二）。
- ops_settlement_recalc_control：约束改成允许 order_review_recalc、store_month_recalc 两行；种子一行
  store_month_recalc（未暂停）。日志表不动。
- 权限：page:finance:settlement-profit:view、action:finance:settlement-profit:recalc
  （只读页 + 手动重算；
  审核 / 调整 / 结账的动作键在 SP-2 / SP-4 登记）。

降级：结果表有行（层一算过）、队列里有 queued / running / failed、store_month_recalc 处于暂停、
这两个权限已分给角色——任一成立就拒绝，不删数据。

Revision ID: 20261214_0121_settlement_profit_store_month
Revises: 20261214_0120_listing_rerun
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261214_0121_settlement_profit_store_month"
down_revision: str | Sequence[str] | None = "20261214_0120_listing_rerun"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROFIT = "mart_settlement_profit_item_month"
QUEUE = "settlement_store_month_recalc_queue"
CONTROL = "ops_settlement_recalc_control"
OLD_UNIQUE = "uq_mart_settlement_profit_item_month"
ITEM_UNIQUE = "uq_mart_settlement_profit_item_month_item"
MSKU_UNIQUE = "uq_mart_settlement_profit_item_month_msku"
STORE_MONTH_KEY = "store_month_recalc"
PAGE_KEY = "finance_settlement_profit"
PERMISSIONS = (
    ("page:finance:settlement-profit:view", "page", None, "结算利润", 70080),
    ("action:finance:settlement-profit:recalc", "action", "recalc", "结算利润重算", 70081),
)


def upgrade() -> None:
    op.drop_constraint(OLD_UNIQUE, PROFIT, type_="unique")
    op.alter_column(PROFIT, "item_id", existing_type=sa.String(64), nullable=True)
    op.add_column(PROFIT, sa.Column("msku", sa.Text(), nullable=True))
    op.add_column(PROFIT, sa.Column("cost_total_cny", sa.Numeric(18, 4), nullable=True))
    op.add_column(
        PROFIT,
        sa.Column(
            "cost_incomplete_lines", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
    )
    op.add_column(
        PROFIT,
        sa.Column(
            "data_gaps",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.drop_constraint(op.f("fx_status"), PROFIT, type_="check")
    op.create_check_constraint(
        op.f("fx_status"), PROFIT, "fx_status IN ('final', 'missing', 'mixed')"
    )
    op.create_check_constraint(op.f("item_or_msku"), PROFIT, "num_nonnulls(item_id, msku) >= 1")
    op.create_check_constraint(
        op.f("cost_incomplete_lines_nonnegative"), PROFIT, "cost_incomplete_lines >= 0"
    )
    op.create_index(
        ITEM_UNIQUE,
        PROFIT,
        ["store_id", "item_id", "bill_month"],
        unique=True,
        postgresql_where=sa.text("item_id IS NOT NULL"),
    )
    op.create_index(
        MSKU_UNIQUE,
        PROFIT,
        ["store_id", "msku", "bill_month"],
        unique=True,
        postgresql_where=sa.text("item_id IS NULL"),
    )

    op.create_table(
        QUEUE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("store_id", sa.String(32), nullable=False),
        sa.Column("bill_month", sa.Date(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("claimed_generation", sa.Integer(), nullable=True),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("requested_count", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(128), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(64), nullable=True),
        sa.Column("last_input_fingerprint", sa.String(64), nullable=True),
        sa.Column("last_outcome", sa.String(16), nullable=True),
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
        sa.CheckConstraint("EXTRACT(DAY FROM bill_month) = 1", name="bill_month_first_day"),
        sa.CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="status"),
        sa.CheckConstraint("generation >= 1", name="generation_positive"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{QUEUE}")),
        sa.UniqueConstraint(
            "store_id", "bill_month", name="uq_settlement_store_month_recalc_queue"
        ),
    )
    op.create_index(
        "ix_settlement_store_month_recalc_queue_status", QUEUE, ["status", "not_before"]
    )

    op.drop_constraint(op.f("single_row"), CONTROL, type_="check")
    op.create_check_constraint(
        op.f("single_row"),
        CONTROL,
        "control_key IN ('order_review_recalc', 'store_month_recalc')",
    )
    bind = op.get_bind()
    bind.execute(
        sa.text(
            f"INSERT INTO {CONTROL} (control_key, paused, created_at, updated_at) "
            "VALUES (:key, false, now(), now()) ON CONFLICT (control_key) DO NOTHING"
        ),
        {"key": STORE_MONTH_KEY},
    )
    for key, kind, action, name, sort in PERMISSIONS:
        bind.execute(
            sa.text(
                """INSERT INTO app_permissions
         (permission_key,name,group_key,description,permission_type,module_key,page_key,
          action_key,field_key,risk_level,sort_order,is_active,created_at,updated_at)
         VALUES (:key,:name,'finance',:name,:kind,'finance',:page,
          :action,NULL,'normal',:sort,true,now(),now())
         ON CONFLICT(permission_key) DO NOTHING"""
            ),
            {
                "key": key,
                "name": name,
                "kind": kind,
                "action": action,
                "page": PAGE_KEY,
                "sort": sort,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    # 先做完全部检查再动表：任何一条成立都拒绝，不删数据
    keys = [key for key, *_ in PERMISSIONS]
    if bind.scalar(
        sa.text("SELECT count(*) FROM app_role_permissions WHERE permission_key = ANY(:keys)"),
        {"keys": keys},
    ):
        raise RuntimeError("rollback blocked: settlement profit permissions are assigned to roles")
    if bind.execute(sa.text(f"SELECT 1 FROM {PROFIT} LIMIT 1")).first() is not None:
        raise RuntimeError(f"rollback blocked: {PROFIT} has calculated rows")
    pending = bind.scalar(
        sa.text(f"SELECT count(*) FROM {QUEUE} WHERE status IN ('queued', 'running', 'failed')")
    )
    if pending:
        raise RuntimeError(f"rollback blocked: {QUEUE} has {pending} queued/running/failed rows")
    if bind.scalar(
        sa.text(f"SELECT paused FROM {CONTROL} WHERE control_key = :key"), {"key": STORE_MONTH_KEY}
    ):
        raise RuntimeError("rollback blocked: store_month_recalc is paused")

    bind.execute(
        sa.text("DELETE FROM app_permissions WHERE permission_key = ANY(:keys)"), {"keys": keys}
    )
    bind.execute(
        sa.text(f"DELETE FROM {CONTROL} WHERE control_key = :key"), {"key": STORE_MONTH_KEY}
    )
    op.drop_constraint(op.f("single_row"), CONTROL, type_="check")
    op.create_check_constraint(op.f("single_row"), CONTROL, "control_key = 'order_review_recalc'")
    op.drop_index("ix_settlement_store_month_recalc_queue_status", table_name=QUEUE)
    op.drop_table(QUEUE)
    op.drop_index(MSKU_UNIQUE, table_name=PROFIT)
    op.drop_index(ITEM_UNIQUE, table_name=PROFIT)
    op.drop_constraint(op.f("cost_incomplete_lines_nonnegative"), PROFIT, type_="check")
    op.drop_constraint(op.f("item_or_msku"), PROFIT, type_="check")
    op.drop_constraint(op.f("fx_status"), PROFIT, type_="check")
    op.create_check_constraint(op.f("fx_status"), PROFIT, "fx_status IN ('final', 'missing')")
    op.drop_column(PROFIT, "data_gaps")
    op.drop_column(PROFIT, "cost_incomplete_lines")
    op.drop_column(PROFIT, "cost_total_cny")
    op.drop_column(PROFIT, "msku")
    op.alter_column(PROFIT, "item_id", existing_type=sa.String(64), nullable=False)
    op.create_unique_constraint(OLD_UNIQUE, PROFIT, ["store_id", "item_id", "bill_month"])
