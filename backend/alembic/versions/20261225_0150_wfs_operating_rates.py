"""Independent, append-only LA sale-day WFS observations. No historical writes."""

from alembic import op

revision = "20261225_0150_wfs_operating_rates"
down_revision = "20261225_0149_base_data_linkage"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE ops_wfs_operating_rates (
    source_account_ref varchar(128) NOT NULL,
    store_id varchar(128) NOT NULL,
    item_id varchar(128) NOT NULL,
    msku text NOT NULL CHECK (msku <> '' AND msku=btrim(msku)),
    sale_day date NOT NULL,
    charged_base numeric(18,4) NOT NULL CHECK (charged_base>0 AND charged_base<'Infinity'),
    standard_base numeric(18,4) NOT NULL CHECK (standard_base>0 AND standard_base<'Infinity'),
    evidence_id uuid NOT NULL REFERENCES ops_wfs_fee_detection_evidence(id) ON DELETE RESTRICT,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    low_price_applicable boolean,
    PRIMARY KEY (source_account_ref, store_id, item_id, msku, sale_day)
)
"""


def upgrade() -> None:
    op.execute(DDL)
    op.execute("""
    CREATE FUNCTION reject_wfs_rate_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'WFS_RATE_HISTORY_IMMUTABLE';
    END $$""")
    op.execute("""CREATE TRIGGER protect_wfs_rate_history
        BEFORE UPDATE OR DELETE OR TRUNCATE ON ops_wfs_operating_rates
        FOR EACH STATEMENT EXECUTE FUNCTION reject_wfs_rate_mutation()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM ops_wfs_operating_rates) THEN
            RAISE EXCEPTION 'WFS_RATE_HISTORY_NOT_EMPTY';
        END IF;
    END $$""")
    op.drop_table("ops_wfs_operating_rates")
    op.execute("DROP FUNCTION reject_wfs_rate_mutation()")
