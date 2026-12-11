"""Protect the approved historical SEM cost basis.

Revision ID: 20261211_0118_sem_history
Revises: 20261211_0117_woo_auto_publish

Schema only. The separately authorized seal command checks the approved
history against both existing MARTs and the official ODS before inserting.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261211_0118_sem_history"
down_revision = "20261211_0117_woo_auto_publish"
branch_labels = None
depends_on = None

TABLE = "fact_walmart_sem_history_day"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("source_account_ref", sa.String(128), primary_key=True),
        sa.Column("business_date_la", sa.Date(), primary_key=True),
        sa.Column("rows_json", postgresql.JSONB(), nullable=False),
        sa.Column("spend_amount_usd", sa.Numeric(18, 4), nullable=False),
        sa.Column("currency_code", sa.String(8), nullable=False),
        sa.Column("approval_ref", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("currency_code = 'USD'", name="currency_usd"),
        sa.CheckConstraint("spend_amount_usd >= 0", name="spend_nonnegative"),
    )


def downgrade() -> None:
    if op.get_bind().execute(sa.text(f"select 1 from {TABLE} limit 1")).first():
        raise RuntimeError("SEM_HISTORY_DOWNGRADE_DENIED")
    op.drop_table(TABLE)
