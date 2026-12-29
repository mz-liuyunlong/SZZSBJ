"""Independent Shopify targets. Existing Woo stores remain unbound."""

import sqlalchemy as sa

from alembic import op
from app.modules.shopify.schema_0160 import TABLES

revision = "20261229_0160_shopify"
down_revision = "20261229_0159_ads_withdraw"
branch_labels = depends_on = None


def upgrade():
    op.add_column("sys_woocommerce_stores", sa.Column("publish_brand", sa.String(64)))
    op.create_unique_constraint("uq_woo_publish_brand", "sys_woocommerce_stores", ["publish_brand"])
    for table in TABLES:
        table.create(op.get_bind())


def downgrade():
    op.execute(
        "LOCK TABLE sys_woocommerce_stores, sys_shopify_stores IN ACCESS EXCLUSIVE MODE NOWAIT"
    )
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT FROM sys_shopify_stores) OR "
            "EXISTS(SELECT FROM sys_woocommerce_stores WHERE publish_brand IS NOT NULL)"
        )
    ):
        raise RuntimeError("Shopify or brand records present")
    for table in reversed(TABLES):
        table.drop(op.get_bind())
    op.drop_column("sys_woocommerce_stores", "publish_brand")
