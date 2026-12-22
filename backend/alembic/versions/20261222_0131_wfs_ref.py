"""Persist the business reference of a WFS report request."""

import sqlalchemy as sa

from alembic import op

revision = "20261222_0131_wfs_ref"
down_revision = "20261221_0130_ads_rbac_merge"
branch_labels = None
depends_on = None

TABLE = "ops_walmart_wfs_report_jobs"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("submission_ref", sa.String(160), nullable=True))


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM ops_walmart_wfs_report_jobs "
            "WHERE submission_ref IS NOT NULL)"
        )
    ):
        raise RuntimeError("WFS_SUBMISSION_REFERENCES_IN_USE")
    op.drop_column(TABLE, "submission_ref")
