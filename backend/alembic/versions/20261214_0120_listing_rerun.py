"""Use one authoritative Listing calculation per Los Angeles business cutoff.

Keep all prior rows and references. Old duplicate cutoffs are marked historical;
no grade, lifecycle, financial or workflow data is deleted by this migration.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261214_0120_listing_rerun"
down_revision: str | Sequence[str] | None = "20261212_0119_wfs_fee_report_sync"
branch_labels = None
depends_on = None

RUNS = "biz_listing_evaluation_runs"


def upgrade() -> None:
    op.add_column(
        RUNS, sa.Column("is_canonical", sa.Boolean(), nullable=False, server_default=sa.true())
    )
    # Previous China-day uniqueness allowed two records for the same LA cutoff.
    # Preserve their IDs and snapshots; only the latest is the daily result.
    op.execute(
        sa.text("""
        WITH ranked AS (
            SELECT id, row_number() OVER (
                PARTITION BY cutoff_date_la ORDER BY
                    (status IN ('succeeded', 'partial')) DESC, created_at DESC, id DESC
            ) AS position
            FROM biz_listing_evaluation_runs
        )
        UPDATE biz_listing_evaluation_runs AS r SET is_canonical=false
        FROM ranked WHERE r.id=ranked.id AND ranked.position>1
    """)
    )
    op.drop_constraint("uq_listing_evaluation_run_schedule_date", RUNS, type_="unique")
    op.create_index(
        "uq_listing_evaluation_run_canonical_cutoff",
        RUNS,
        ["cutoff_date_la"],
        unique=True,
        postgresql_where=sa.text("is_canonical"),
    )


def downgrade() -> None:
    raise RuntimeError("Daily LA cutoff governance cannot be destructively downgraded")
