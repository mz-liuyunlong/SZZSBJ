"""Join sample fees and approval history without changing schema or data."""

revision = "20261231_0170_finance_merge"
down_revision = ("20261231_0168_sample_fees", "20261231_0169_approval_merge")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
