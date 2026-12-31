"""Finance-entered sample expenses and signed monthly allocations."""

import sqlalchemy as sa

from alembic import op

revision = "20261231_0168_sample_fees"
down_revision = "20261231_0167_sales_spec"
branch_labels = None
depends_on = None
MART = "mart_settlement_profit_item_month"
TABLE = "manual_settlement_sample_fees"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("store_id", sa.String(32), nullable=False),
        sa.Column("bill_month", sa.Date(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False),
        sa.Column("previous_id", sa.Uuid()),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("store_id", "bill_month", "version", name="uq_sample_fee_version"),
        sa.UniqueConstraint("idempotency_key", name="uq_sample_fee_request"),
        sa.CheckConstraint(
            "amount >= 0 AND currency_code IN ('USD','CNY') AND version > 0 "
            "AND extract(day from bill_month)=1",
            name="ck_sample_fee_input",
        ),
    )
    for col in ("sample_fee_usd", "sample_fee_cny"):
        op.add_column(
            MART, sa.Column(col, sa.Numeric(18, 4), nullable=False, server_default=sa.text("0"))
        )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM {TABLE})")):
        raise RuntimeError("Archive sample fee history and reconcile profit before downgrade")
    for col in ("sample_fee_usd", "sample_fee_cny"):
        op.drop_column(MART, col)
    op.drop_table(TABLE)
