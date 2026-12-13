"""Separate explicit Listing recalculations from the automatic daily slot.

Preserve existing run/snapshot/history rows. Same-cutoff lifecycle corrections
are appended under the new evaluation run identity, never overwritten.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261214_0120_listing_rerun"
down_revision: str | Sequence[str] | None = "20261212_0119_wfs_fee_report_sync"
branch_labels = None
depends_on = None

RUNS = "biz_listing_evaluation_runs"
HISTORY = "biz_listing_lifecycle_auto_history"


def upgrade() -> None:
    op.add_column(RUNS, sa.Column("manual_task_id", sa.Uuid(), nullable=True))
    op.drop_constraint("uq_listing_evaluation_run_schedule_date", RUNS, type_="unique")
    op.create_index(
        "uq_listing_evaluation_run_schedule_date",
        RUNS,
        ["schedule_date_cn"],
        unique=True,
        postgresql_where=sa.text("manual_task_id IS NULL"),
    )
    op.create_unique_constraint("uq_listing_evaluation_run_manual_task", RUNS, ["manual_task_id"])

    op.add_column(HISTORY, sa.Column("evaluation_run_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_listing_lifecycle_history_evaluation_run",
        HISTORY,
        RUNS,
        ["evaluation_run_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint("uq_listing_lifecycle_auto_identity_cutoff", HISTORY, type_="unique")
    identity = ["source_account_ref", "store_id", "item_id"]
    op.create_index(
        "uq_listing_lifecycle_auto_legacy_cutoff",
        HISTORY,
        [*identity, "cutoff_date_la"],
        unique=True,
        postgresql_where=sa.text("evaluation_run_id IS NULL"),
    )
    op.create_unique_constraint(
        "uq_listing_lifecycle_auto_run_identity", HISTORY, [*identity, "evaluation_run_id"]
    )


def downgrade() -> None:
    raise RuntimeError("Listing recalculation audit must not be destructively downgraded")
