"""WFS 货件看板的发布与结果表（PR-4，迁移 0126）。结果表可重算，不是业务数据。

一次发布 = ``gov_wfs_board_publications`` 一行 + 三张结果表一整套行；``is_current`` 全表只有一行
（部分唯一索引），切换在同一事务里；保留最近 7 份已发布的，更早的连同结果行删除（外键级联）。
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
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

TS = DateTime(timezone=True)
PUBLICATIONS_TABLE = "gov_wfs_board_publications"
SHIPMENT_BOARD_TABLE = "mart_wfs_shipment_board"
ITEM_BOARD_TABLE = "mart_wfs_shipment_item_board"
PRODUCT_BOARD_TABLE = "mart_wfs_product_board"
BOARD_TABLES = (PUBLICATIONS_TABLE, SHIPMENT_BOARD_TABLE, ITEM_BOARD_TABLE, PRODUCT_BOARD_TABLE)


def _publication_fk(name: str) -> ForeignKey:
    return ForeignKey(f"{PUBLICATIONS_TABLE}.id", ondelete="CASCADE", name=name)


class WfsBoardPublication(Base):
    __tablename__ = PUBLICATIONS_TABLE
    __table_args__ = (
        CheckConstraint("status IN ('published','failed')", name="wfs_board_publication_status"),
        CheckConstraint(
            "NOT is_current OR status = 'published'", name="wfs_board_current_published"
        ),
        Index(
            "uq_wfs_board_current",
            "is_current",
            unique=True,
            postgresql_where=text("is_current"),
            sqlite_where=text("is_current = 1"),
        ),
        Index("ix_wfs_board_publication_built", "built_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    built_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    flow_history_floor: Mapped[date | None] = mapped_column(Date)
    sources: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    counts: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))


class WfsShipmentBoardRow(Base):
    __tablename__ = SHIPMENT_BOARD_TABLE
    __table_args__ = (
        UniqueConstraint("publication_id", "store_id", "shipment_id", name="uq_wfs_board_shipment"),
        Index("ix_wfs_board_shipment_arrival", "publication_id", "arrival_date"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    publication_id: Mapped[UUID] = mapped_column(
        _publication_fk("fk_wfs_board_shipment_publication"), nullable=False
    )
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    shipment_id: Mapped[str] = mapped_column(String(64), nullable=False)
    inbound_order_id: Mapped[str | None] = mapped_column(String(64))
    shipment_status: Mapped[str | None] = mapped_column(String(64))
    status_group: Mapped[str] = mapped_column(String(24), nullable=False)
    shipment_type: Mapped[str] = mapped_column(String(24), nullable=False)
    fc_code: Mapped[str | None] = mapped_column(String(64))
    region: Mapped[str | None] = mapped_column(String(16))
    main_shipping_list_code: Mapped[str | None] = mapped_column(String(64))
    other_shipping_list_codes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    ship_date: Mapped[date | None] = mapped_column(Date)
    shipped: Mapped[bool] = mapped_column(Boolean, nullable=False)
    arrival_date: Mapped[date | None] = mapped_column(Date)
    arrival_source: Mapped[str] = mapped_column(String(40), nullable=False)
    region_unknown: Mapped[bool] = mapped_column(Boolean, nullable=False)
    walmart_signed_date: Mapped[date | None] = mapped_column(Date)
    earliest_saleable_date: Mapped[date | None] = mapped_column(Date)
    declared_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    shipped_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    received_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    damaged_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    listed_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    signed_not_listed_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    shipped_qty_missing: Mapped[bool] = mapped_column(Boolean, nullable=False)
    received_qty_missing: Mapped[bool] = mapped_column(Boolean, nullable=False)
    listing_unknown: Mapped[bool] = mapped_column(Boolean, nullable=False)
    in_transit: Mapped[bool] = mapped_column(Boolean, nullable=False)
    is_cancelled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    is_test: Mapped[bool] = mapped_column(Boolean, nullable=False)
    packing_order_id: Mapped[UUID | None] = mapped_column()
    packing_order_pk: Mapped[str | None] = mapped_column(String(64))
    lx_created_at: Mapped[datetime | None] = mapped_column(TS)
    closed_at: Mapped[datetime | None] = mapped_column(TS)


class WfsShipmentItemBoardRow(Base):
    __tablename__ = ITEM_BOARD_TABLE
    __table_args__ = (
        UniqueConstraint(
            "publication_id", "store_id", "shipment_id", "msku", "gtin", name="uq_wfs_board_item"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    publication_id: Mapped[UUID] = mapped_column(
        _publication_fk("fk_wfs_board_item_publication"), nullable=False
    )
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    shipment_id: Mapped[str] = mapped_column(String(64), nullable=False)
    msku: Mapped[str] = mapped_column(Text, nullable=False)
    gtin: Mapped[str] = mapped_column(Text, nullable=False)
    item_id: Mapped[str | None] = mapped_column(String(128))
    local_sku: Mapped[str | None] = mapped_column(Text)
    product_name: Mapped[str | None] = mapped_column(Text)
    declared_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    shipped_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    received_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    damaged_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    listed_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    first_listed_date: Mapped[date | None] = mapped_column(Date)
    listed_date_unknown: Mapped[bool] = mapped_column(Boolean, nullable=False)
    listing_state: Mapped[str] = mapped_column(String(16), nullable=False)
    saleable_date: Mapped[date | None] = mapped_column(Date)
    signed_not_listed_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    in_transit: Mapped[bool] = mapped_column(Boolean, nullable=False)


class WfsProductBoardRow(Base):
    __tablename__ = PRODUCT_BOARD_TABLE
    __table_args__ = (
        UniqueConstraint(
            "publication_id",
            "source_account_ref",
            "store_id",
            "item_key",
            name="uq_wfs_board_product",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    publication_id: Mapped[UUID] = mapped_column(
        _publication_fk("fk_wfs_board_product_publication"), nullable=False
    )
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    # ItemID，对不上时为 "msku:<MSKU>"（「ItemID 未知」行）
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    item_key: Mapped[str] = mapped_column(Text, nullable=False)
    item_id: Mapped[str | None] = mapped_column(String(128))
    msku: Mapped[str | None] = mapped_column(Text)
    local_sku: Mapped[str | None] = mapped_column(Text)
    product_name: Mapped[str | None] = mapped_column(Text)
    seg_overdue: Mapped[int] = mapped_column(Integer, nullable=False)
    seg_d0_15: Mapped[int] = mapped_column(Integer, nullable=False)
    seg_d16_30: Mapped[int] = mapped_column(Integer, nullable=False)
    seg_d31_60: Mapped[int] = mapped_column(Integer, nullable=False)
    seg_over_60: Mapped[int] = mapped_column(Integer, nullable=False)
    seg_no_date: Mapped[int] = mapped_column(Integer, nullable=False)
    in_transit_shipments: Mapped[int] = mapped_column(Integer, nullable=False)
    signed_not_listed_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    earliest_saleable_date: Mapped[date | None] = mapped_column(Date)
