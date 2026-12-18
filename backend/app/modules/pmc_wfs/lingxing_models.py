"""Lingxing WFS shipment / shipping-list ODS (PRPs/pmc-wfs-shipment-board.md §6.7, PR-1).

Current-state tables, overwritten by key on every full-window pull (creation time, 366 days):

* ``ods_lingxing_wfs_shipments`` / ``_items`` — 领星「查询WFS货件列表」(LX-C95DBD64F2A9);
  finance WFS fees reads these later (read-only, never writes).
* ``ods_lingxing_shipping_lists`` / ``_items`` / ``_logistics`` — 领星「查询平台仓发货单列表」
  (LX-C99E2D00C76D). Not the finance ``ods_lingxing_fin_shipping_*`` tables (shippingList v2).

Rules shared by all five tables:

* rows that disappear from a later pull are never deleted: ``missing_since`` is set (and cleared
  when the row comes back); ``last_seen_at`` moves on every pull that returns the row;
* ``content_changed_at`` moves only when ``row_hash`` changes (readers use it as the change
  signal, never ``last_seen_at``);
* quantities the provider leaves empty are stored as NULL, never 0;
* times are UTC ``timestamptz`` (provider Beijing wall-clock values parsed as +08:00);
* no freight / price column; price-bearing provider fields are dropped from ``payload_json``.

Store: ``store_id`` is the Walmart numeric store ID resolved through the Lingxing store
dimension (same directory as the WFS cost valuation flow); ``lingxing_store_id`` keeps the
provider value. ``store_key`` = ``store_id``, or ``lx:<lingxing_store_id>`` while unmapped, so the
shipment key is unique for mapped and unmapped stores alike; a later mapping re-keys the row.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

WFS_SHIPMENTS_TABLE: Final = "ods_lingxing_wfs_shipments"
WFS_SHIPMENT_ITEMS_TABLE: Final = "ods_lingxing_wfs_shipment_items"
SHIPPING_LISTS_TABLE: Final = "ods_lingxing_shipping_lists"
SHIPPING_LIST_ITEMS_TABLE: Final = "ods_lingxing_shipping_list_items"
SHIPPING_LIST_LOGISTICS_TABLE: Final = "ods_lingxing_shipping_list_logistics"
PMC_WFS_LINGXING_TABLES: Final = (
    WFS_SHIPMENTS_TABLE,
    WFS_SHIPMENT_ITEMS_TABLE,
    SHIPPING_LISTS_TABLE,
    SHIPPING_LIST_ITEMS_TABLE,
    SHIPPING_LIST_LOGISTICS_TABLE,
)
UNMAPPED_STORE_KEY_PREFIX: Final = "lx:"
STORE_MAPPING_SQL: Final = "store_mapping_status IN ('mapped', 'unmapped')"
STORE_CONSISTENT_SQL: Final = "(store_mapping_status = 'mapped') = (store_id IS NOT NULL)"
STORE_NUMERIC_SQL: Final = "store_id IS NULL OR store_id ~ '^[0-9]+$'"
TS = DateTime(timezone=True)


def utc_now() -> datetime:
    return datetime.now(UTC)


class _Tracked:
    first_seen_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    missing_since: Mapped[datetime | None] = mapped_column(TS)
    content_changed_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        TS, default=utc_now, onupdate=utc_now, nullable=False
    )


class LingxingWfsShipment(_Tracked, Base):
    __tablename__ = WFS_SHIPMENTS_TABLE
    __table_args__ = (
        UniqueConstraint(
            "source_account_ref", "store_key", "shipment_id", name="uq_ods_lx_wfs_shipment"
        ),
        CheckConstraint("shipment_id <> ''", name="lx_wfs_shipment_id_not_blank"),
        CheckConstraint("store_key <> ''", name="lx_wfs_shipment_store_key_not_blank"),
        CheckConstraint(STORE_MAPPING_SQL, name="lx_wfs_shipment_store_mapping_status"),
        CheckConstraint(STORE_CONSISTENT_SQL, name="lx_wfs_shipment_store_mapping_consistent"),
        CheckConstraint(STORE_NUMERIC_SQL, name="lx_wfs_shipment_store_id_numeric"),
        Index("ix_ods_lx_wfs_shipment_store_shipment", "store_id", "shipment_id"),
        Index("ix_ods_lx_wfs_shipment_changed", "content_changed_at"),
        Index("ix_ods_lx_wfs_shipment_created", "source_account_ref", "lx_created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    store_key: Mapped[str] = mapped_column(String(160), nullable=False)
    store_id: Mapped[str | None] = mapped_column(String(32))
    lingxing_store_id: Mapped[str | None] = mapped_column(String(64))
    store_mapping_status: Mapped[str] = mapped_column(String(16), nullable=False)
    # 沃尔玛 shipmentId（领星 cargo_code）；结算 / 入库运费报表按它挂
    shipment_id: Mapped[str] = mapped_column(String(64), nullable=False)
    lingxing_shipment_ref: Mapped[str | None] = mapped_column(String(64))
    inbound_order_id: Mapped[str | None] = mapped_column(String(64))
    shipment_status: Mapped[str | None] = mapped_column(String(64))
    lingxing_status_code: Mapped[str | None] = mapped_column(String(16))
    lingxing_status_name: Mapped[str | None] = mapped_column(Text)
    sync_status: Mapped[str | None] = mapped_column(String(64))
    fc_code: Mapped[str | None] = mapped_column(String(64))
    distribution_address: Mapped[str | None] = mapped_column(Text)
    return_address: Mapped[str | None] = mapped_column(Text)
    shipping_list_codes: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    creator: Mapped[str | None] = mapped_column(Text)
    lx_created_at: Mapped[datetime | None] = mapped_column(TS)
    lx_updated_at: Mapped[datetime | None] = mapped_column(TS)
    to_pending_at: Mapped[datetime | None] = mapped_column(TS)
    to_await_at: Mapped[datetime | None] = mapped_column(TS)
    to_receive_at: Mapped[datetime | None] = mapped_column(TS)
    to_closed_at: Mapped[datetime | None] = mapped_column(TS)
    to_cancelled_at: Mapped[datetime | None] = mapped_column(TS)
    last_run_id: Mapped[UUID] = mapped_column(
        ForeignKey("gov_integration_sync_runs.id", ondelete="RESTRICT", name="fk_lx_wfs_ship_run"),
        nullable=False,
    )
    raw_request_ref_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "ods_api_raw_request_refs.id", ondelete="RESTRICT", name="fk_lx_wfs_ship_raw_ref"
        ),
        nullable=False,
    )
    payload_json: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class LingxingWfsShipmentItem(_Tracked, Base):
    __tablename__ = WFS_SHIPMENT_ITEMS_TABLE
    __table_args__ = (
        # 货件行本身按 账号 + 店铺键 + 货件号 唯一，所以未映射店也只有一行（PRP §6.7 / #449 P3-1）
        UniqueConstraint("shipment_ref_id", "msku", "gtin", name="uq_ods_lx_wfs_shipment_item"),
        CheckConstraint(STORE_MAPPING_SQL, name="lx_wfs_item_store_mapping_status"),
        CheckConstraint(STORE_CONSISTENT_SQL, name="lx_wfs_item_store_mapping_consistent"),
        CheckConstraint(STORE_NUMERIC_SQL, name="lx_wfs_item_store_id_numeric"),
        CheckConstraint("msku <> '' OR gtin <> ''", name="lx_wfs_item_has_product_key"),
        Index("ix_ods_lx_wfs_item_store_shipment", "store_id", "shipment_id"),
        Index("ix_ods_lx_wfs_item_changed", "content_changed_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    shipment_ref_id: Mapped[UUID] = mapped_column(
        ForeignKey(f"{WFS_SHIPMENTS_TABLE}.id", ondelete="RESTRICT", name="fk_lx_wfs_item_ship"),
        nullable=False,
    )
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    store_id: Mapped[str | None] = mapped_column(String(32))
    lingxing_store_id: Mapped[str | None] = mapped_column(String(64))
    store_mapping_status: Mapped[str] = mapped_column(String(16), nullable=False)
    shipment_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # 没有值时存空串（唯一键要用）；读方按空串当「没有」
    msku: Mapped[str] = mapped_column(Text, nullable=False)
    gtin: Mapped[str] = mapped_column(Text, nullable=False)
    local_sku: Mapped[str | None] = mapped_column(Text)
    product_name: Mapped[str | None] = mapped_column(Text)
    declared_qty: Mapped[int | None] = mapped_column(Integer)
    shipped_qty: Mapped[int | None] = mapped_column(Integer)
    received_qty: Mapped[int | None] = mapped_column(Integer)
    damaged_qty: Mapped[int | None] = mapped_column(Integer)
    payload_json: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class LingxingShippingList(_Tracked, Base):
    __tablename__ = SHIPPING_LISTS_TABLE
    __table_args__ = (
        UniqueConstraint(
            "source_account_ref", "shipping_list_code", name="uq_ods_lx_shipping_list"
        ),
        CheckConstraint("shipping_list_code <> ''", name="lx_shipping_list_code_not_blank"),
        Index("ix_ods_lx_shipping_list_changed", "content_changed_at"),
        Index("ix_ods_lx_shipping_list_created", "source_account_ref", "lx_created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    shipping_list_code: Mapped[str] = mapped_column(String(64), nullable=False)
    shipping_status: Mapped[str | None] = mapped_column(String(64))
    logistics_status: Mapped[str | None] = mapped_column(Text)
    logistics_provider_id: Mapped[str | None] = mapped_column(String(64))
    logistics_channel_id: Mapped[str | None] = mapped_column(String(64))
    logistics_center_code: Mapped[str | None] = mapped_column(String(64))
    warehouse_id: Mapped[str | None] = mapped_column(String(64))
    head_fee_type: Mapped[str | None] = mapped_column(String(64))
    creator: Mapped[str | None] = mapped_column(Text)
    principal_user_name: Mapped[str | None] = mapped_column(Text)
    remark: Mapped[str | None] = mapped_column(Text)
    cargo_codes: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    lx_created_at: Mapped[datetime | None] = mapped_column(TS)
    delivery_at: Mapped[datetime | None] = mapped_column(TS)
    actual_delivery_at: Mapped[datetime | None] = mapped_column(TS)
    sail_at: Mapped[datetime | None] = mapped_column(TS)
    expected_arrival_at: Mapped[datetime | None] = mapped_column(TS)
    arrival_at: Mapped[datetime | None] = mapped_column(TS)
    actual_due_at: Mapped[datetime | None] = mapped_column(TS)
    last_run_id: Mapped[UUID] = mapped_column(
        ForeignKey("gov_integration_sync_runs.id", ondelete="RESTRICT", name="fk_lx_sp_list_run"),
        nullable=False,
    )
    raw_request_ref_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "ods_api_raw_request_refs.id", ondelete="RESTRICT", name="fk_lx_sp_list_raw_ref"
        ),
        nullable=False,
    )
    payload_json: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class LingxingShippingListItem(_Tracked, Base):
    __tablename__ = SHIPPING_LIST_ITEMS_TABLE
    __table_args__ = (
        UniqueConstraint(
            "shipping_list_ref_id",
            "cargo_code",
            "lingxing_store_key",
            "msku",
            "local_sku",
            name="uq_ods_lx_shipping_list_item",
        ),
        CheckConstraint(STORE_MAPPING_SQL, name="lx_sp_item_store_mapping_status"),
        CheckConstraint(STORE_CONSISTENT_SQL, name="lx_sp_item_store_mapping_consistent"),
        CheckConstraint(STORE_NUMERIC_SQL, name="lx_sp_item_store_id_numeric"),
        Index("ix_ods_lx_sp_item_store_cargo", "store_id", "cargo_code"),
        Index("ix_ods_lx_sp_item_cargo", "cargo_code"),
        Index("ix_ods_lx_sp_item_changed", "content_changed_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    shipping_list_ref_id: Mapped[UUID] = mapped_column(
        ForeignKey(f"{SHIPPING_LISTS_TABLE}.id", ondelete="RESTRICT", name="fk_lx_sp_item_list"),
        nullable=False,
    )
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    shipping_list_code: Mapped[str] = mapped_column(String(64), nullable=False)
    # 关联的沃尔玛货件号（= ods_lingxing_wfs_shipments.shipment_id）；没有时为空串
    cargo_code: Mapped[str] = mapped_column(String(64), nullable=False)
    # 领星店铺 ID（没有为空串），只为唯一键：同一发货单里不同店铺的同一 MSKU 分开成行（#452 复审）
    lingxing_store_key: Mapped[str] = mapped_column(String(64), nullable=False)
    store_id: Mapped[str | None] = mapped_column(String(32))
    lingxing_store_id: Mapped[str | None] = mapped_column(String(64))
    store_mapping_status: Mapped[str] = mapped_column(String(16), nullable=False)
    msku: Mapped[str] = mapped_column(Text, nullable=False)
    local_sku: Mapped[str] = mapped_column(Text, nullable=False)
    gtin: Mapped[str | None] = mapped_column(Text)
    product_name: Mapped[str | None] = mapped_column(Text)
    shipped_qty: Mapped[int | None] = mapped_column(Integer)
    applied_qty: Mapped[int | None] = mapped_column(Integer)
    box_count: Mapped[int | None] = mapped_column(Integer)
    quantity_in_case: Mapped[int | None] = mapped_column(Integer)
    payload_json: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class LingxingShippingListLogistics(_Tracked, Base):
    __tablename__ = SHIPPING_LIST_LOGISTICS_TABLE
    __table_args__ = (
        UniqueConstraint(
            "shipping_list_ref_id",
            "logistics_number",
            "tracking_number",
            name="uq_ods_lx_shipping_list_logistics",
        ),
        CheckConstraint(
            "logistics_number <> '' OR tracking_number <> ''",
            name="lx_sp_logistics_has_number",
        ),
        Index("ix_ods_lx_sp_logistics_number", "logistics_number"),
        Index("ix_ods_lx_sp_tracking_number", "tracking_number"),
        Index("ix_ods_lx_sp_logistics_changed", "content_changed_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    shipping_list_ref_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            f"{SHIPPING_LISTS_TABLE}.id", ondelete="RESTRICT", name="fk_lx_sp_logistics_list"
        ),
        nullable=False,
    )
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    shipping_list_code: Mapped[str] = mapped_column(String(64), nullable=False)
    # 货代运单号（众壹按它查）/ 跟踪号；没有时为空串
    logistics_number: Mapped[str] = mapped_column(String(128), nullable=False)
    tracking_number: Mapped[str] = mapped_column(String(128), nullable=False)
