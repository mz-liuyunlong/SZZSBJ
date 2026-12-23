"""PMC WFS shipment board PR-4: publication + three result tables + one page permission.

PRPs/pmc-wfs-shipment-board-pr4.md §3, §5, §10. Creates ``gov_wfs_board_publications`` and the
result tables ``mart_wfs_shipment_board`` / ``mart_wfs_shipment_item_board`` /
``mart_wfs_product_board`` (rebuildable, not business data). Registers
``page:pmc:wfs-shipment-board:view`` in ``app_permissions`` only: **no role or user grant is
inserted** (Rocky 2026-12-18, hard requirements §7 #22). No existing table is altered.

Downgrade drops the four tables (results can be rebuilt). It refuses while any role has been
granted the new permission, so a grant made by an administrator is never removed silently;
without grants it removes the permission key too.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "20261223_0133_pmc_wfs_shipment_board"
down_revision: str | Sequence[str] | None = "20261223_0132_domestic_packing_print_kind"
branch_labels = None
depends_on = None

PUBLICATIONS = "gov_wfs_board_publications"
SHIPMENTS = "mart_wfs_shipment_board"
ITEMS = "mart_wfs_shipment_item_board"
PRODUCTS = "mart_wfs_product_board"
TS = sa.DateTime(timezone=True)
PERMISSION = "page:pmc:wfs-shipment-board:view"


def _publication_fk(prefix: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["publication_id"],
        [f"{PUBLICATIONS}.id"],
        name=f"fk_{prefix}_publication",
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.create_table(
        PUBLICATIONS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("built_at", TS, nullable=False),
        sa.Column("as_of_date", sa.Date(), nullable=False),
        sa.Column("flow_history_floor", sa.Date(), nullable=True),
        sa.Column("sources", JSONB(), nullable=False),
        sa.Column("counts", JSONB(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.CheckConstraint("status IN ('published','failed')", name="wfs_board_publication_status"),
        sa.CheckConstraint(
            "NOT is_current OR status = 'published'",
            name="wfs_board_current_published",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_gov_wfs_board_publications"),
    )
    op.create_index(
        "uq_wfs_board_current",
        PUBLICATIONS,
        ["is_current"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )
    op.create_index("ix_wfs_board_publication_built", PUBLICATIONS, ["built_at"])

    op.create_table(
        SHIPMENTS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("publication_id", sa.Uuid(), nullable=False),
        sa.Column("source_account_ref", sa.String(length=128), nullable=False),
        sa.Column("store_id", sa.String(length=32), nullable=False),
        sa.Column("shipment_id", sa.String(length=64), nullable=False),
        sa.Column("inbound_order_id", sa.String(length=64), nullable=True),
        sa.Column("shipment_status", sa.String(length=64), nullable=True),
        sa.Column("status_group", sa.String(length=24), nullable=False),
        sa.Column("shipment_type", sa.String(length=24), nullable=False),
        sa.Column("fc_code", sa.String(length=64), nullable=True),
        sa.Column("region", sa.String(length=16), nullable=True),
        sa.Column("main_shipping_list_code", sa.String(length=64), nullable=True),
        sa.Column("other_shipping_list_codes", JSONB(), nullable=False),
        sa.Column("ship_date", sa.Date(), nullable=True),
        sa.Column("shipped", sa.Boolean(), nullable=False),
        sa.Column("arrival_date", sa.Date(), nullable=True),
        sa.Column("arrival_source", sa.String(length=40), nullable=False),
        sa.Column("region_unknown", sa.Boolean(), nullable=False),
        sa.Column("walmart_signed_date", sa.Date(), nullable=True),
        sa.Column("earliest_saleable_date", sa.Date(), nullable=True),
        sa.Column("declared_qty", sa.Integer(), nullable=False),
        sa.Column("shipped_qty", sa.Integer(), nullable=False),
        sa.Column("received_qty", sa.Integer(), nullable=False),
        sa.Column("damaged_qty", sa.Integer(), nullable=False),
        sa.Column("listed_qty", sa.Integer(), nullable=False),
        sa.Column("signed_not_listed_qty", sa.Integer(), nullable=False),
        sa.Column("shipped_qty_missing", sa.Boolean(), nullable=False),
        sa.Column("received_qty_missing", sa.Boolean(), nullable=False),
        sa.Column("listing_unknown", sa.Boolean(), nullable=False),
        sa.Column("in_transit", sa.Boolean(), nullable=False),
        sa.Column("is_cancelled", sa.Boolean(), nullable=False),
        sa.Column("is_test", sa.Boolean(), nullable=False),
        sa.Column("packing_order_id", sa.Uuid(), nullable=True),
        sa.Column("packing_order_pk", sa.String(length=64), nullable=True),
        sa.Column("lx_created_at", TS, nullable=True),
        sa.Column("closed_at", TS, nullable=True),
        _publication_fk("wfs_board_shipment"),
        sa.PrimaryKeyConstraint("id", name="pk_mart_wfs_shipment_board"),
        sa.UniqueConstraint(
            "publication_id", "store_id", "shipment_id", name="uq_wfs_board_shipment"
        ),
    )
    op.create_index("ix_wfs_board_shipment_arrival", SHIPMENTS, ["publication_id", "arrival_date"])

    op.create_table(
        ITEMS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("publication_id", sa.Uuid(), nullable=False),
        sa.Column("store_id", sa.String(length=32), nullable=False),
        sa.Column("shipment_id", sa.String(length=64), nullable=False),
        sa.Column("msku", sa.Text(), nullable=False),
        sa.Column("gtin", sa.Text(), nullable=False),
        sa.Column("item_id", sa.String(length=128), nullable=True),
        sa.Column("local_sku", sa.Text(), nullable=True),
        sa.Column("product_name", sa.Text(), nullable=True),
        sa.Column("declared_qty", sa.Integer(), nullable=False),
        sa.Column("shipped_qty", sa.Integer(), nullable=False),
        sa.Column("received_qty", sa.Integer(), nullable=False),
        sa.Column("damaged_qty", sa.Integer(), nullable=False),
        sa.Column("listed_qty", sa.Integer(), nullable=False),
        sa.Column("first_listed_date", sa.Date(), nullable=True),
        sa.Column("listed_date_unknown", sa.Boolean(), nullable=False),
        sa.Column("listing_state", sa.String(length=16), nullable=False),
        sa.Column("saleable_date", sa.Date(), nullable=True),
        sa.Column("signed_not_listed_qty", sa.Integer(), nullable=False),
        sa.Column("in_transit", sa.Boolean(), nullable=False),
        _publication_fk("wfs_board_item"),
        sa.PrimaryKeyConstraint("id", name="pk_mart_wfs_shipment_item_board"),
        sa.UniqueConstraint(
            "publication_id", "store_id", "shipment_id", "msku", "gtin", name="uq_wfs_board_item"
        ),
    )

    op.create_table(
        PRODUCTS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("publication_id", sa.Uuid(), nullable=False),
        sa.Column("store_id", sa.String(length=32), nullable=False),
        sa.Column("source_account_ref", sa.String(length=128), nullable=False),
        sa.Column("item_key", sa.Text(), nullable=False),
        sa.Column("item_id", sa.String(length=128), nullable=True),
        sa.Column("msku", sa.Text(), nullable=True),
        sa.Column("local_sku", sa.Text(), nullable=True),
        sa.Column("product_name", sa.Text(), nullable=True),
        sa.Column("seg_overdue", sa.Integer(), nullable=False),
        sa.Column("seg_d0_15", sa.Integer(), nullable=False),
        sa.Column("seg_d16_30", sa.Integer(), nullable=False),
        sa.Column("seg_d31_60", sa.Integer(), nullable=False),
        sa.Column("seg_over_60", sa.Integer(), nullable=False),
        sa.Column("seg_no_date", sa.Integer(), nullable=False),
        sa.Column("in_transit_shipments", sa.Integer(), nullable=False),
        sa.Column("signed_not_listed_qty", sa.Integer(), nullable=False),
        sa.Column("earliest_saleable_date", sa.Date(), nullable=True),
        _publication_fk("wfs_board_product"),
        sa.PrimaryKeyConstraint("id", name="pk_mart_wfs_product_board"),
        sa.UniqueConstraint(
            "publication_id",
            "source_account_ref",
            "store_id",
            "item_key",
            name="uq_wfs_board_product",
        ),
    )

    op.get_bind().execute(
        text(
            """
            insert into app_permissions (
                permission_key, name, group_key, description, permission_type,
                module_key, page_key, action_key, field_key, risk_level,
                sort_order, is_active, created_at, updated_at
            )
            values (
                :key, 'WFS 货件看板', 'pmc',
                '允许进入并查看「WFS 货件看板」页面（货件 / 产品两个视角）',
                'page', 'pmc', 'pmc_wfs_shipment_board', null, null, 'normal',
                100045, true, now(), now()
            )
            on conflict (permission_key) do nothing
            """
        ),
        {"key": PERMISSION},
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.execute(
        text("SELECT EXISTS (SELECT 1 FROM app_role_permissions WHERE permission_key = :key)"),
        {"key": PERMISSION},
    ).scalar():
        raise RuntimeError(
            f"{PERMISSION} has been granted to a role after 0124; refusing to remove it"
        )
    bind.execute(
        text("delete from app_permissions where permission_key = :key"), {"key": PERMISSION}
    )
    for table in (PRODUCTS, ITEMS, SHIPMENTS):
        op.drop_table(table)
    op.drop_index("ix_wfs_board_publication_built", table_name=PUBLICATIONS)
    op.drop_index("uq_wfs_board_current", table_name=PUBLICATIONS)
    op.drop_table(PUBLICATIONS)
