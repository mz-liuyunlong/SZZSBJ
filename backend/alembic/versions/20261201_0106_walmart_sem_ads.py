"""沃尔玛 SEM 广告（PR-SEM-1）：扣费记录、每日效果、报表请求三张表。

只新建这三张表和它们的索引，不碰 0105 及以前的任何对象。数据只由 SEM 同步任务写入。
回滚前检查：任何一张表里有数据就拒绝回滚（数据是从沃尔玛接口拉来的，删表就丢了；
确实要回滚，先导出备份并经负责人确认后再处理），不做 DELETE / TRUNCATE。

Revision ID: 20261201_0106_walmart_sem_ads
Revises: 20261128_0105_settlement_recalc_queue
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261201_0106_walmart_sem_ads"
down_revision: str | Sequence[str] | None = "20261128_0105_settlement_recalc_queue"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BILLING = "ods_walmart_sem_billing_records"
PERFORMANCE = "ods_walmart_sem_performance_daily"
REQUESTS = "ods_walmart_sem_report_requests"
TABLES = (BILLING, PERFORMANCE, REQUESTS)


def _seen_columns() -> list[sa.Column]:
    return [
        sa.Column("row_hash", sa.String(64), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("missing_since", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        BILLING,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_account_ref", sa.String(128), nullable=False),
        sa.Column("store_id", sa.String(32), nullable=False),
        sa.Column("store_code", sa.String(16), nullable=False),
        sa.Column("invoice_at", sa.DateTime(timezone=False), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("billing_date_from", sa.Date(), nullable=False),
        sa.Column("billing_date_to", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("currency_code", sa.String(8), nullable=True),
        sa.Column("status", sa.String(32), nullable=True),
        sa.Column("payment_mode", sa.String(32), nullable=True),
        *_seen_columns(),
        sa.CheckConstraint("store_id ~ '^[0-9]+$'", name="store_id_digits"),
        sa.CheckConstraint("kind IN ('charge', 'refund')", name="kind"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{BILLING}")),
        sa.UniqueConstraint(
            "source_account_ref", "store_id", "invoice_at", name="uq_ods_walmart_sem_billing"
        ),
    )
    op.create_index(
        "ix_ods_walmart_sem_billing_store_invoice_date", BILLING, ["store_id", "invoice_date"]
    )

    op.create_table(
        PERFORMANCE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_account_ref", sa.String(128), nullable=False),
        sa.Column("store_id", sa.String(32), nullable=False),
        sa.Column("store_code", sa.String(16), nullable=False),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("campaign_id", sa.String(32), nullable=False),
        sa.Column("campaign_name", sa.Text(), nullable=True),
        sa.Column("sku", sa.String(128), nullable=True),
        sa.Column("item_id", sa.String(32), nullable=False),
        sa.Column("impressions", sa.Integer(), nullable=False),
        sa.Column("clicks", sa.Integer(), nullable=False),
        sa.Column("ad_spend", sa.Numeric(18, 4), nullable=False),
        sa.Column("sales", sa.Numeric(18, 4), nullable=False),
        sa.Column("report_request_id", sa.String(128), nullable=True),
        *_seen_columns(),
        sa.CheckConstraint("store_id ~ '^[0-9]+$'", name="store_id_digits"),
        sa.CheckConstraint("item_id ~ '^[0-9]+$'", name="item_id_digits"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{PERFORMANCE}")),
        sa.UniqueConstraint(
            "source_account_ref",
            "store_id",
            "report_date",
            "campaign_id",
            "item_id",
            name="uq_ods_walmart_sem_performance",
        ),
    )
    op.create_index(
        "ix_ods_walmart_sem_performance_store_date", PERFORMANCE, ["store_id", "report_date"]
    )

    op.create_table(
        REQUESTS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_account_ref", sa.String(128), nullable=False),
        sa.Column("store_id", sa.String(32), nullable=False),
        sa.Column("store_code", sa.String(16), nullable=False),
        sa.Column("request_id", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("walmart_status", sa.String(32), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("data_start_date", sa.Date(), nullable=True),
        sa.Column("data_end_date", sa.Date(), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=True),
        sa.Column("csv_sha256", sa.String(64), nullable=True),
        sa.Column("error", sa.String(128), nullable=True),
        sa.CheckConstraint("store_id ~ '^[0-9]+$'", name="store_id_digits"),
        sa.CheckConstraint(
            "status IN ('submitted', 'downloaded', 'failed', 'expired')", name="status"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{REQUESTS}")),
        sa.UniqueConstraint("store_code", "request_id", name="uq_ods_walmart_sem_report_request"),
    )
    op.create_index(
        "ix_ods_walmart_sem_report_requests_store", REQUESTS, ["store_id", "requested_at"]
    )


def downgrade() -> None:
    # 有数据就拒绝回滚：这些是从沃尔玛接口拉来的（扣费历史、效果报表），删表就丢了。
    bind = op.get_bind()
    counts = {
        table: bind.execute(sa.text(f"select count(*) from {table}")).scalar_one()
        for table in TABLES
    }
    filled = {table: count for table, count in counts.items() if count}
    if filled:
        detail = ", ".join(f"{table}={count}" for table, count in sorted(filled.items()))
        raise RuntimeError(
            f"ROLLBACK BLOCKED: SEM tables are not empty ({detail}); turn the SEM sync off, "
            "export the data and get owner approval before downgrading"
        )
    op.drop_index("ix_ods_walmart_sem_report_requests_store", table_name=REQUESTS)
    op.drop_table(REQUESTS)
    op.drop_index("ix_ods_walmart_sem_performance_store_date", table_name=PERFORMANCE)
    op.drop_table(PERFORMANCE)
    op.drop_index("ix_ods_walmart_sem_billing_store_invoice_date", table_name=BILLING)
    op.drop_table(BILLING)
