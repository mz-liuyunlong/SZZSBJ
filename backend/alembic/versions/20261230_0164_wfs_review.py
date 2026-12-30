"""Separate non-bookable WFS observations from immutable fee evidence."""

from alembic import op

revision = "20261230_0164_wfs_review"
down_revision = "20261230_0163_ads_progress"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE ops_wfs_fee_review_floors (
            collection_id uuid NOT NULL REFERENCES gov_wfs_settlement_collections(id),
            item_id varchar(128) NOT NULL,
            msku text NOT NULL,
            minimum_usd numeric NOT NULL CHECK (minimum_usd > 0),
            sample_orders integer NOT NULL CHECK (sample_orders > 0),
            sample_units numeric NOT NULL CHECK (sample_units > 0),
            ceiling_usd numeric NOT NULL CHECK (ceiling_usd > 0),
            latest_settlement_date date NOT NULL,
            evidence_status varchar(64) NOT NULL,
            rule_version varchar(64) NOT NULL,
            detected_at timestamptz NOT NULL,
            PRIMARY KEY (collection_id, item_id, msku)
        )
    """)


def downgrade():
    op.execute("DROP TABLE ops_wfs_fee_review_floors")
