"""Keep the original USD per-unit price on each Lingxing order line."""

import sqlalchemy as sa

from alembic import op

revision = "20261225_0151_wfs_order_unit"
down_revision = "20261225_0150_wfs_operating_rates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nullable by design. No revenue-derived or settlement-derived backfill.
    op.add_column(
        "fact_walmart_order_items",
        sa.Column("lingxing_unit_price_usd", sa.Numeric(), nullable=True),
    )


def downgrade() -> None:
    raise RuntimeError("Preserve original Lingxing order prices. Forward-only migration.")
