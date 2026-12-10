"""Allow unknown historical first sellable dates and persist Listing batch progress.

Startup still requires its real first sellable date. Preserve historical evidence
and committed batch checkpoints on downgrade.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261210_0116_listing_history_nullable_first_date"
down_revision: str | Sequence[str] | None = "20261209_0115_settlement_recalc_governance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "biz_listing_lifecycle_auto_history",
        "first_positive_date_la",
        existing_type=sa.Date(),
        nullable=True,
    )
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
    # PostgreSQL refuses SET NOT NULL if any audit row contains NULL.
    # Never delete or fabricate dates to downgrade.
    op.alter_column(
        "biz_listing_lifecycle_auto_history",
        "first_positive_date_la",
        existing_type=sa.Date(),
        nullable=False,
    )
    op.drop_column("biz_listing_evaluation_runs", "batch_checkpoint")
