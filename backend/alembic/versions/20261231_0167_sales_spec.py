"""Independent SKU sales specs. No catalog or automatic task activation."""

from alembic import op

revision = "20261231_0167_sales_spec"
down_revision = "20261230_0166_listing_match"
branch_labels = depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE manual_product_sales_specs (
        identity_id uuid PRIMARY KEY REFERENCES dwd_lingxing_sku_identity_index(id),
        source_account_ref varchar(128) NOT NULL, sku text NOT NULL,
        value text, original_value text, origin varchar(16) NOT NULL DEFAULT 'manual',
        evidence varchar(64) NOT NULL, batch_id uuid NOT NULL, actor text NOT NULL,
        reason text NOT NULL, created_at timestamptz NOT NULL,
        revoked_at timestamptz, revoked_by text
    )""")
    op.create_index(
        "ix_manual_product_sales_specs_batch_id", "manual_product_sales_specs", ["batch_id"]
    )


def downgrade() -> None:
    op.execute("LOCK TABLE manual_product_sales_specs IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM manual_product_sales_specs)
      THEN RAISE EXCEPTION 'Sales spec audit records retained'; END IF; END $$""")
    op.drop_table("manual_product_sales_specs")
