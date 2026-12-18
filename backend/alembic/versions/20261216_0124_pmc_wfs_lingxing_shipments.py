"""PMC WFS shipment board PR-1: Lingxing WFS shipment and shipping-list ODS.

PRPs/pmc-wfs-shipment-board.md §6.7. Creates five current-state ODS tables and nothing else:

* ods_lingxing_wfs_shipments / ods_lingxing_wfs_shipment_items (LX-C95DBD64F2A9);
* ods_lingxing_shipping_lists / ods_lingxing_shipping_list_items /
  ods_lingxing_shipping_list_logistics (LX-C99E2D00C76D).

No data is written, no existing table is altered and no sync is enabled (the task-center rows
are created disabled by scripts/bootstrap_pmc_wfs_shipment_governance.py). Downgrade refuses
while any of the five tables has a row; it never deletes data.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261216_0124_pmc_wfs_lingxing_shipments"
down_revision: str | Sequence[str] | None = "20261215_0123_settlement_profit_review_permissions"
branch_labels = None
depends_on = None

SHIPMENTS = "ods_lingxing_wfs_shipments"
SHIPMENT_ITEMS = "ods_lingxing_wfs_shipment_items"
SHIPPING_LISTS = "ods_lingxing_shipping_lists"
SHIPPING_LIST_ITEMS = "ods_lingxing_shipping_list_items"
SHIPPING_LIST_LOGISTICS = "ods_lingxing_shipping_list_logistics"
# children first: downgrade drops in this order
TABLES = (SHIPMENT_ITEMS, SHIPMENTS, SHIPPING_LIST_LOGISTICS, SHIPPING_LIST_ITEMS, SHIPPING_LISTS)

TS = sa.DateTime(timezone=True)
STORE_MAPPING_SQL = "store_mapping_status IN ('mapped', 'unmapped')"
STORE_CONSISTENT_SQL = "(store_mapping_status = 'mapped') = (store_id IS NOT NULL)"
STORE_NUMERIC_SQL = "store_id IS NULL OR store_id ~ '^[0-9]+$'"


def _tracked() -> list[sa.Column]:
    return [
        sa.Column("first_seen_at", TS, nullable=False),
        sa.Column("last_seen_at", TS, nullable=False),
        sa.Column("missing_since", TS, nullable=True),
        sa.Column("content_changed_at", TS, nullable=False),
        sa.Column("row_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
    ]


def _json_list(name: str) -> sa.Column:
    return sa.Column(
        name,
        postgresql.JSONB(astext_type=sa.Text()),
        server_default=sa.text("'[]'::jsonb"),
        nullable=False,
    )


def _payload() -> sa.Column:
    return sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False)


def _store(prefix: str) -> list[sa.Column | sa.CheckConstraint]:
    return [
        sa.Column("store_id", sa.String(length=32), nullable=True),
        sa.Column("lingxing_store_id", sa.String(length=64), nullable=True),
        sa.Column("store_mapping_status", sa.String(length=16), nullable=False),
        sa.CheckConstraint(STORE_MAPPING_SQL, name=f"{prefix}_store_mapping_status"),
        sa.CheckConstraint(STORE_CONSISTENT_SQL, name=f"{prefix}_store_mapping_consistent"),
        sa.CheckConstraint(STORE_NUMERIC_SQL, name=f"{prefix}_store_id_numeric"),
    ]


def upgrade() -> None:
    op.create_table(
        SHIPMENTS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_account_ref", sa.String(length=128), nullable=False),
        sa.Column("store_key", sa.String(length=160), nullable=False),
        *_store("lx_wfs_shipment"),
        sa.Column("shipment_id", sa.String(length=64), nullable=False),
        sa.Column("lingxing_shipment_ref", sa.String(length=64), nullable=True),
        sa.Column("inbound_order_id", sa.String(length=64), nullable=True),
        sa.Column("shipment_status", sa.String(length=64), nullable=True),
        sa.Column("lingxing_status_code", sa.String(length=16), nullable=True),
        sa.Column("lingxing_status_name", sa.Text(), nullable=True),
        sa.Column("sync_status", sa.String(length=64), nullable=True),
        sa.Column("fc_code", sa.String(length=64), nullable=True),
        sa.Column("distribution_address", sa.Text(), nullable=True),
        sa.Column("return_address", sa.Text(), nullable=True),
        _json_list("shipping_list_codes"),
        sa.Column("creator", sa.Text(), nullable=True),
        sa.Column("lx_created_at", TS, nullable=True),
        sa.Column("lx_updated_at", TS, nullable=True),
        sa.Column("to_pending_at", TS, nullable=True),
        sa.Column("to_await_at", TS, nullable=True),
        sa.Column("to_receive_at", TS, nullable=True),
        sa.Column("to_closed_at", TS, nullable=True),
        sa.Column("to_cancelled_at", TS, nullable=True),
        sa.Column("last_run_id", sa.Uuid(), nullable=False),
        sa.Column("raw_request_ref_id", sa.Uuid(), nullable=False),
        _payload(),
        *_tracked(),
        sa.CheckConstraint("shipment_id <> ''", name="lx_wfs_shipment_id_not_blank"),
        sa.CheckConstraint("store_key <> ''", name="lx_wfs_shipment_store_key_not_blank"),
        sa.ForeignKeyConstraint(
            ["last_run_id"],
            ["gov_integration_sync_runs.id"],
            name="fk_lx_wfs_ship_run",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["raw_request_ref_id"],
            ["ods_api_raw_request_refs.id"],
            name="fk_lx_wfs_ship_raw_ref",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ods_lingxing_wfs_shipments"),
        sa.UniqueConstraint(
            "source_account_ref", "store_key", "shipment_id", name="uq_ods_lx_wfs_shipment"
        ),
    )
    op.create_index("ix_ods_lx_wfs_shipment_store_shipment", SHIPMENTS, ["store_id", "shipment_id"])
    op.create_index("ix_ods_lx_wfs_shipment_changed", SHIPMENTS, ["content_changed_at"])
    op.create_index(
        "ix_ods_lx_wfs_shipment_created", SHIPMENTS, ["source_account_ref", "lx_created_at"]
    )

    op.create_table(
        SHIPMENT_ITEMS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("shipment_ref_id", sa.Uuid(), nullable=False),
        sa.Column("source_account_ref", sa.String(length=128), nullable=False),
        *_store("lx_wfs_item"),
        sa.Column("shipment_id", sa.String(length=64), nullable=False),
        sa.Column("msku", sa.Text(), nullable=False),
        sa.Column("gtin", sa.Text(), nullable=False),
        sa.Column("local_sku", sa.Text(), nullable=True),
        sa.Column("product_name", sa.Text(), nullable=True),
        sa.Column("declared_qty", sa.Integer(), nullable=True),
        sa.Column("shipped_qty", sa.Integer(), nullable=True),
        sa.Column("received_qty", sa.Integer(), nullable=True),
        sa.Column("damaged_qty", sa.Integer(), nullable=True),
        _payload(),
        *_tracked(),
        sa.CheckConstraint("msku <> '' OR gtin <> ''", name="lx_wfs_item_has_product_key"),
        sa.ForeignKeyConstraint(
            ["shipment_ref_id"],
            [f"{SHIPMENTS}.id"],
            name="fk_lx_wfs_item_ship",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ods_lingxing_wfs_shipment_items"),
        sa.UniqueConstraint("shipment_ref_id", "msku", "gtin", name="uq_ods_lx_wfs_shipment_item"),
    )
    op.create_index(
        "ix_ods_lx_wfs_item_store_shipment", SHIPMENT_ITEMS, ["store_id", "shipment_id"]
    )
    op.create_index("ix_ods_lx_wfs_item_changed", SHIPMENT_ITEMS, ["content_changed_at"])

    op.create_table(
        SHIPPING_LISTS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source_account_ref", sa.String(length=128), nullable=False),
        sa.Column("shipping_list_code", sa.String(length=64), nullable=False),
        sa.Column("shipping_status", sa.String(length=64), nullable=True),
        sa.Column("logistics_status", sa.Text(), nullable=True),
        sa.Column("logistics_provider_id", sa.String(length=64), nullable=True),
        sa.Column("logistics_channel_id", sa.String(length=64), nullable=True),
        sa.Column("logistics_center_code", sa.String(length=64), nullable=True),
        sa.Column("warehouse_id", sa.String(length=64), nullable=True),
        sa.Column("head_fee_type", sa.String(length=64), nullable=True),
        sa.Column("creator", sa.Text(), nullable=True),
        sa.Column("principal_user_name", sa.Text(), nullable=True),
        sa.Column("remark", sa.Text(), nullable=True),
        _json_list("cargo_codes"),
        sa.Column("lx_created_at", TS, nullable=True),
        sa.Column("delivery_at", TS, nullable=True),
        sa.Column("actual_delivery_at", TS, nullable=True),
        sa.Column("sail_at", TS, nullable=True),
        sa.Column("expected_arrival_at", TS, nullable=True),
        sa.Column("arrival_at", TS, nullable=True),
        sa.Column("actual_due_at", TS, nullable=True),
        sa.Column("last_run_id", sa.Uuid(), nullable=False),
        sa.Column("raw_request_ref_id", sa.Uuid(), nullable=False),
        _payload(),
        *_tracked(),
        sa.CheckConstraint("shipping_list_code <> ''", name="lx_shipping_list_code_not_blank"),
        sa.ForeignKeyConstraint(
            ["last_run_id"],
            ["gov_integration_sync_runs.id"],
            name="fk_lx_sp_list_run",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["raw_request_ref_id"],
            ["ods_api_raw_request_refs.id"],
            name="fk_lx_sp_list_raw_ref",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ods_lingxing_shipping_lists"),
        sa.UniqueConstraint(
            "source_account_ref", "shipping_list_code", name="uq_ods_lx_shipping_list"
        ),
    )
    op.create_index("ix_ods_lx_shipping_list_changed", SHIPPING_LISTS, ["content_changed_at"])
    op.create_index(
        "ix_ods_lx_shipping_list_created", SHIPPING_LISTS, ["source_account_ref", "lx_created_at"]
    )

    op.create_table(
        SHIPPING_LIST_ITEMS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("shipping_list_ref_id", sa.Uuid(), nullable=False),
        sa.Column("source_account_ref", sa.String(length=128), nullable=False),
        sa.Column("shipping_list_code", sa.String(length=64), nullable=False),
        sa.Column("cargo_code", sa.String(length=64), nullable=False),
        # 领星店铺 ID（没有为空串）：同一发货单里不同店铺的同一 MSKU 分开成行（#452 复审）
        sa.Column("lingxing_store_key", sa.String(length=64), nullable=False),
        *_store("lx_sp_item"),
        sa.Column("msku", sa.Text(), nullable=False),
        sa.Column("local_sku", sa.Text(), nullable=False),
        sa.Column("gtin", sa.Text(), nullable=True),
        sa.Column("product_name", sa.Text(), nullable=True),
        sa.Column("shipped_qty", sa.Integer(), nullable=True),
        sa.Column("applied_qty", sa.Integer(), nullable=True),
        sa.Column("box_count", sa.Integer(), nullable=True),
        sa.Column("quantity_in_case", sa.Integer(), nullable=True),
        _payload(),
        *_tracked(),
        sa.ForeignKeyConstraint(
            ["shipping_list_ref_id"],
            [f"{SHIPPING_LISTS}.id"],
            name="fk_lx_sp_item_list",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ods_lingxing_shipping_list_items"),
        sa.UniqueConstraint(
            "shipping_list_ref_id",
            "cargo_code",
            "lingxing_store_key",
            "msku",
            "local_sku",
            name="uq_ods_lx_shipping_list_item",
        ),
    )
    op.create_index(
        "ix_ods_lx_sp_item_store_cargo", SHIPPING_LIST_ITEMS, ["store_id", "cargo_code"]
    )
    op.create_index("ix_ods_lx_sp_item_cargo", SHIPPING_LIST_ITEMS, ["cargo_code"])
    op.create_index("ix_ods_lx_sp_item_changed", SHIPPING_LIST_ITEMS, ["content_changed_at"])

    op.create_table(
        SHIPPING_LIST_LOGISTICS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("shipping_list_ref_id", sa.Uuid(), nullable=False),
        sa.Column("source_account_ref", sa.String(length=128), nullable=False),
        sa.Column("shipping_list_code", sa.String(length=64), nullable=False),
        sa.Column("logistics_number", sa.String(length=128), nullable=False),
        sa.Column("tracking_number", sa.String(length=128), nullable=False),
        *_tracked(),
        sa.CheckConstraint(
            "logistics_number <> '' OR tracking_number <> ''",
            name="lx_sp_logistics_has_number",
        ),
        sa.ForeignKeyConstraint(
            ["shipping_list_ref_id"],
            [f"{SHIPPING_LISTS}.id"],
            name="fk_lx_sp_logistics_list",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ods_lingxing_shipping_list_logistics"),
        sa.UniqueConstraint(
            "shipping_list_ref_id",
            "logistics_number",
            "tracking_number",
            name="uq_ods_lx_shipping_list_logistics",
        ),
    )
    op.create_index("ix_ods_lx_sp_logistics_number", SHIPPING_LIST_LOGISTICS, ["logistics_number"])
    op.create_index("ix_ods_lx_sp_tracking_number", SHIPPING_LIST_LOGISTICS, ["tracking_number"])
    op.create_index(
        "ix_ods_lx_sp_logistics_changed", SHIPPING_LIST_LOGISTICS, ["content_changed_at"]
    )


def downgrade() -> None:
    # 任何一张表有数据就拒绝回滚、不删数据（同 0098）；生产要改结构一律写新的前向迁移。
    bind = op.get_bind()
    for table in TABLES:
        if bind.execute(sa.text(f"select 1 from {table} limit 1")).first() is not None:
            raise RuntimeError(f"rollback blocked: {table} has data")
    for table in TABLES:
        op.drop_table(table)
