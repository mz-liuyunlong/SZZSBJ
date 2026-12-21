"""Join the Walmart daily advertising and RBAC migration histories."""

revision = "20261221_0130_ads_rbac_merge"
down_revision = (
    "20261221_0127_ads_daily",
    "20261221_0129_new_product_action_catalog",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
