"""Join approval catalog and business history without rewriting existing revisions."""

revision = "20261231_0169_approval_merge"
down_revision = ("20261231_0167_sales_spec", "20261231_0168_approval_view")
branch_labels = depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
