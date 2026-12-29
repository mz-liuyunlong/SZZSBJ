"""Separate SKU publication metadata from operating cost changes.

Keep the seven existing trigger OIDs and enablement states. No queue or source DML.
"""

from pathlib import Path
from runpy import run_path

from sqlalchemy import DDL

from alembic import op

revision = "20261229_0160_sku_capture"
down_revision = "20261229_0159_ads_withdraw"
branch_labels = None
depends_on = None

# Reuse the frozen migration, never the live application. Only the SKU detail
# branch changes. INSERT, DELETE and reassignment retain both full scopes.
ORIGINAL = run_path(str(Path(__file__).with_name("20261226_0157_base_data_capture.py")))[
    "CAPTURE_SQL"
].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
ANCHOR = "kind := 'sku_detail';"
SKU = """
            IF TG_OP = 'UPDATE' AND NOT EXISTS (
                SELECT FROM unnest(ARRAY[
                    'source_account_ref','identity_id','lingxing_sku_code',
                    'purchase_cost_cny','purchase_cost_currency_code',
                    'us_first_leg_cost','us_first_leg_currency','product_gross_weight_g',
                    'package_length_cm','package_width_cm','package_height_cm'
                ]) AS f WHERE before_row->f IS DISTINCT FROM after_row->f
            ) THEN
                IF before_row->>'business_hash' IS NOT NULL
                   AND NOT EXISTS (
                       SELECT FROM unnest(ARRAY[
                           'business_hash','owner_uid','owner_name',
                           'product_developer_uid','product_developer_name'
                       ]) AS f WHERE before_row->f IS DISTINCT FROM after_row->f
                   ) THEN
                    RETURN NULL;
                END IF;
                kind := 'sku_profile';
            END IF;
"""


def upgrade():
    if ORIGINAL.count(ANCHOR) != 1:
        raise RuntimeError("Unexpected 0157 capture definition")
    op.execute(DDL(ORIGINAL.replace(ANCHOR, ANCHOR + SKU)))


def downgrade():
    op.execute(DDL(ORIGINAL))
