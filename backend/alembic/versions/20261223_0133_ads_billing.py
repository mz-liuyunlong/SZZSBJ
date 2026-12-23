"""ADS billing pilot. Task configuration remains opt-in."""

from alembic import op

revision = "20261223_0133_ads_billing"
down_revision = "20261223_0132_domestic_packing_print_kind"
branch_labels = depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE gov_ads_billing_attempts (
        run_id uuid PRIMARY KEY REFERENCES gov_integration_sync_runs(id),
        stage text NOT NULL
            CHECK(stage IN ('waiting','collecting','received','published','failed')),
        lease_hash text, payload jsonb, digest text, receipt jsonb,
        expires_at timestamptz NOT NULL
    )
    """)
    op.execute("""
    CREATE TABLE fact_ads_billing_invoices (
        id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES gov_ads_billing_attempts(run_id),
        source_account_ref text NOT NULL, store_id text NOT NULL, advertiser_id text NOT NULL,
        invoice_id text NOT NULL, transaction_date date NOT NULL, period_start date NOT NULL,
        period_end date NOT NULL CHECK(period_end >= period_start),
        currency_code varchar(3) NOT NULL, amount numeric(18,4) NOT NULL,
        total_delivery_amount numeric(18,4) NOT NULL, net_billable_amount numeric(18,4) NOT NULL,
        credit_amount numeric(18,4) NOT NULL, tax_amount numeric(18,4) NOT NULL,
        payment_method text NOT NULL, payment_status text NOT NULL, bill_type text NOT NULL,
        captured_at timestamptz NOT NULL, published_at timestamptz NOT NULL DEFAULT now(),
        content_hash text NOT NULL, version_no integer NOT NULL, is_current boolean NOT NULL,
        UNIQUE(source_account_ref,advertiser_id,invoice_id,version_no)
    )
    """)
    op.execute("""CREATE UNIQUE INDEX uq_ads_invoice_current ON fact_ads_billing_invoices
        (source_account_ref,advertiser_id,invoice_id) WHERE is_current""")
    op.execute("""CREATE INDEX ix_ads_store_date ON fact_ads_billing_invoices
        (store_id,transaction_date DESC) WHERE is_current""")
    op.execute("""
    CREATE TABLE fact_ads_billing_invoice_items (
        invoice_version_id uuid REFERENCES fact_ads_billing_invoices(id),
        source_row_no integer NOT NULL, campaign_id text NOT NULL, campaign_name text NOT NULL,
        source_system text NOT NULL, source_system_id text NOT NULL,
        charge numeric(18,4) NOT NULL, ad_spend numeric(18,4) NOT NULL,
        currency_code varchar(3) NOT NULL, PRIMARY KEY(invoice_version_id,source_row_no)
    )
    """)


def downgrade() -> None:
    op.drop_table("fact_ads_billing_invoice_items")
    op.drop_table("fact_ads_billing_invoices")
    op.drop_table("gov_ads_billing_attempts")
