"""Persist the formal Listing batch cursor without creating new tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261211_0117_listing_batch_checkpoint"
down_revision: str | Sequence[str] | None = "20261210_0116_listing_history_nullable_first_date"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "biz_listing_evaluation_runs",
        sa.Column("batch_checkpoint", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM biz_listing_evaluation_runs "
            "WHERE batch_checkpoint IS NOT NULL)"
        )
    ):
        raise RuntimeError("LISTING_BATCH_CHECKPOINT_HISTORY_REQUIRES_PRESERVATION")
    op.drop_column("biz_listing_evaluation_runs", "batch_checkpoint")
