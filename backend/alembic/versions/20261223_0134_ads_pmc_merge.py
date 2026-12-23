"""Join the independently tested ADS billing and PMC WFS migration histories."""

revision = "20261223_0134_ads_pmc_merge"
down_revision = (
    "20261223_0133_ads_billing",
    "20261223_0133_pmc_wfs_shipment_board",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
