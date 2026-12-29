"""Immutable definitions shared by migration 0161 and the Shopify repository."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

metadata = sa.MetaData()


def timestamp(name):
    return sa.Column(name, sa.DateTime(timezone=True))


stores = sa.Table(
    "sys_shopify_stores",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("brand", sa.String(64), nullable=False, unique=True),
    sa.Column("host", sa.String(255), nullable=False, unique=True),
    sa.Column("client_cipher", sa.Text, nullable=False),
    sa.Column("secret_cipher", sa.Text, nullable=False),
    sa.Column("shop_gid", sa.Text, unique=True),
    sa.Column("domain", sa.Text),
    sa.Column("publication", sa.Text),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("last_test_code", sa.String(80)),
    timestamp("tested_at"),
    timestamp("synced_at"),
    timestamp("updated_at"),
    sa.Column("updated_by", sa.String(128), nullable=False),
)


def store_key():
    return sa.Column("store_id", sa.ForeignKey(stores.c.id), primary_key=True)


catalog = sa.Table(
    "dim_shopify_products",
    metadata,
    store_key(),
    sa.Column("gid", sa.Text, primary_key=True),
    sa.Column("snapshot", JSONB, nullable=False),
    timestamp("seen_at"),
)
claims = sa.Table(
    "biz_shopify_publish_items",
    metadata,
    store_key(),
    sa.Column("item_id", sa.Text, primary_key=True),
    sa.Column("gid", sa.Text),
    sa.Column("marker", sa.Text, unique=True),
    sa.Column("sku", sa.Text),
    sa.Column("price", sa.Numeric(18, 2)),
    sa.Column("state", sa.String(80), nullable=False),
    sa.Column("run_id", sa.Uuid, nullable=False),
    timestamp("updated_at"),
    sa.UniqueConstraint("store_id", "gid"),
)
TABLES = (stores, catalog, claims)
