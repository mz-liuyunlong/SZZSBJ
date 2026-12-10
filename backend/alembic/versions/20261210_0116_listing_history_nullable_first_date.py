"""Allow unknown first WFS sellable date in historical stage evidence.

Startup still requires its real first sellable date. Mature-stage evidence may
be valid without this historical date; never manufacture a date to audit it.
"""

from collections.abc import Sequence

import sqlalchemy as sa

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


def downgrade() -> None:
    # PostgreSQL refuses SET NOT NULL if any audit row contains NULL.
    # Preserve all audit evidence; never delete or fabricate dates to downgrade.
    op.alter_column(
        "biz_listing_lifecycle_auto_history",
        "first_positive_date_la",
        existing_type=sa.Date(),
        nullable=False,
    )
