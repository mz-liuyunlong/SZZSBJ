"""Type published ad facts and track independently fetched daily reports."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261221_0127_ads_daily"
down_revision = "20261219_0126_notice_main_merge"
branch_labels = None
depends_on = None

FACT = "fact_walmart_ad_item_sp_daily"
OBS = "dwd_walmart_ad_source_observations"
COVERAGE = "gov_walmart_ad_daily_coverage"


def _observations(extra: str) -> None:
    op.drop_constraint("ad_source_obs_interface_ck", OBS, type_="check")
    op.create_check_constraint(
        "ad_source_obs_interface_ck",
        OBS,
        f"source_interface IN ('walmart_ad_item_sp_list','walmart_advertiser_list'{extra})",
    )


def upgrade() -> None:
    # Pre-cutover rows came from a mixed report. Guessing SP would double-count videos.
    op.add_column(FACT, sa.Column("ad_type", sa.String(2)))
    op.create_check_constraint("ad_fact_type_ck", FACT, "ad_type IN ('sp','sb','sv')")
    op.create_table(
        COVERAGE,
        sa.Column("source_account_ref", sa.String(128), primary_key=True),
        sa.Column("business_date_la", sa.Date(), primary_key=True),
        sa.Column("ad_type", sa.String(2), primary_key=True),
        sa.Column("advertiser_id", sa.String(128), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("pages", JSONB(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("ad_spend_amount", sa.Numeric(18, 4), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("ad_type IN ('sp','sb','sv')", name="ad_coverage_type_ck"),
        sa.CheckConstraint(
            "row_count >= 0 AND ad_spend_amount >= 0 AND currency_code='USD'",
            name="ad_coverage_values_ck",
        ),
    )
    _observations(",'walmart_ad_item_sb_list','walmart_ad_item_sv_list'")


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            f"SELECT EXISTS(SELECT 1 FROM {COVERAGE}) OR "
            f"EXISTS(SELECT 1 FROM {FACT} WHERE ad_type IS NOT NULL) OR "
            "EXISTS(SELECT 1 FROM gov_integration_interfaces WHERE provider='lingxing' "
            "AND interface_key IN ('walmartAdItemSbList','walmartAdItemSvList'))"
        )
    ):
        raise RuntimeError("ADS_DAILY_ROLLBACK_REQUIRES_ARCHIVE")
    _observations("")
    op.drop_table(COVERAGE)
    op.drop_column(FACT, "ad_type")
