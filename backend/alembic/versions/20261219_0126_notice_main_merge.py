"""Join the notification studio and PMC WFS shipment migration histories."""

revision = "20261219_0126_notice_main_merge"
down_revision = (
    "20261218_0125_notice_studio",
    "20261216_0124_pmc_wfs_lingxing_shipments",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
