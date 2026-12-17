"""Warehouse-owned projections; approvals, inventory and product masters remain separate."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.modules.pmc_domestic.packing_models import J, now


class PackingBoxSet(Base):
    __tablename__ = "ops_domestic_packing_box_sets"
    __table_args__ = (
        CheckConstraint("version>0", name="warehouse_box_version"),
        CheckConstraint("total_qty BETWEEN 1 AND 1000000", name="warehouse_box_total"),
        CheckConstraint(
            "approved_qty_snapshot BETWEEN 1 AND 1000000", name="warehouse_approved_qty"
        ),
        CheckConstraint(
            "(completed_at IS NULL AND completed_by IS NULL) OR "
            "(completed_at IS NOT NULL AND completed_by IS NOT NULL)",
            name="warehouse_completion",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    total_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    approved_qty_snapshot: Mapped[int] = mapped_column(Integer, nullable=False)
    variance_reason: Mapped[str | None] = mapped_column(String(500))
    package_snapshot: Mapped[dict | None] = mapped_column(J)
    product_snapshot_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("dwd_lingxing_sku_product_info_snapshots.id", ondelete="RESTRICT")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_by: Mapped[str | None] = mapped_column(String(128))
    actor_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )


class PackingBoxLine(Base):
    __tablename__ = "ops_domestic_packing_box_lines"
    __table_args__ = (
        UniqueConstraint("box_set_id", "line_no"),
        CheckConstraint("line_no BETWEEN 1 AND 20", name="warehouse_line_no"),
        # A/B/C are kept for boxes saved before the materials list; new lines are carton/custom.
        CheckConstraint("box_type IN ('A','B','C','carton','custom')", name="warehouse_box_type"),
        CheckConstraint(
            "packaging_mode IS NULL OR packaging_mode IN ('original','replaced')",
            name="warehouse_packaging_mode",
        ),
        CheckConstraint(
            "packaging_mode IS NULL OR ("
            "(packaging_mode='replaced') = (box_type='carton' AND carton_material_id IS NOT NULL)"
            " AND (packaging_mode='original') = (box_type='custom' AND carton_material_id IS NULL)"
            " AND bags_per_box IS NOT NULL"
            " AND (bag_material_id IS NULL) = (bags_per_box=0))",
            name="warehouse_packaging_materials",
        ),
        CheckConstraint(
            "bags_per_box IS NULL OR bags_per_box BETWEEN 0 AND 100000",
            name="warehouse_bags_per_box",
        ),
        CheckConstraint(
            "boxes BETWEEN 1 AND 9999 AND units_per_box BETWEEN 1 AND 100000",
            name="warehouse_line_quantity",
        ),
        CheckConstraint(
            "length_cm BETWEEN 1 AND 300 AND width_cm BETWEEN 1 AND 300 "
            "AND height_cm BETWEEN 1 AND 300",
            name="warehouse_box_dimensions",
        ),
        CheckConstraint("gross_weight_kg BETWEEN 0.01 AND 200", name="warehouse_box_weight"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    box_set_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_box_sets.id", ondelete="RESTRICT"),
        nullable=False,
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    box_type: Mapped[str] = mapped_column(String(16), nullable=False)
    boxes: Mapped[int] = mapped_column(Integer, nullable=False)
    units_per_box: Mapped[int] = mapped_column(Integer, nullable=False)
    length_cm: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    width_cm: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    height_cm: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    gross_weight_kg: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    # Packing fee inputs (migration 0108). NULL on lines saved before the materials list:
    # those orders are not charged (Rocky 2026-11-04 「旧单不处理」).
    packaging_mode: Mapped[str | None] = mapped_column(String(16))
    carton_material_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("ops_domestic_packing_materials.id", ondelete="RESTRICT")
    )
    bag_material_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("ops_domestic_packing_materials.id", ondelete="RESTRICT")
    )
    bags_per_box: Mapped[int | None] = mapped_column(Integer)


class PackingMaterial(Base):
    """耗材清单: cartons and bags. Disabled rows stay for history; nothing is deleted."""

    __tablename__ = "ops_domestic_packing_materials"
    __table_args__ = (
        UniqueConstraint("kind", "spec"),
        CheckConstraint("kind IN ('carton','bag')", name="packing_material_kind"),
        CheckConstraint("source IN ('catalog','warehouse_custom')", name="packing_material_source"),
        CheckConstraint(
            "length_cm BETWEEN 1 AND 300 AND width_cm BETWEEN 1 AND 300 AND "
            "((kind='carton' AND height_cm BETWEEN 1 AND 300) OR "
            "(kind='bag' AND height_cm IS NULL AND width_cm <= length_cm))",
            name="packing_material_dimensions",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    spec: Mapped[str] = mapped_column(String(64), nullable=False)
    length_cm: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    width_cm: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    height_cm: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    color: Mapped[str | None] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 来源（迁移 0110，Rocky 2026-11-05）：catalog = 正式录入（维护人或初始数据），
    # warehouse_custom = 仓库填写装箱时现场新增（不带价格）。
    # created_from_order_id 记来自哪张打包单。
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="catalog")
    created_from_order_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT")
    )
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )
    updated_by: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )


class PackingPrintLog(Base):
    """打印打包单记录（迁移 0110）：只追加，一次多选打印共用一个 batch_id。不改打包单本身。

    ``kind``（迁移 0125）：``packing_slip`` = 打印打包单，``product_label`` = 打开产品标签；
    两种分开计次（Rocky 2026-12-16），0125 之前的行都是 ``packing_slip``。
    """

    __tablename__ = "ops_domestic_packing_print_logs"
    __table_args__ = (
        CheckConstraint("kind IN ('packing_slip','product_label')", name="packing_print_kind"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    batch_id: Mapped[UUID] = mapped_column(nullable=False)
    printed_by: Mapped[str] = mapped_column(String(128), nullable=False)
    printed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="packing_slip", server_default="packing_slip"
    )


class PackingFeeReview(Base):
    """打包费 TAB 的当前审核状态，一张打包单一行（迁移 0110）。

    adjusted_* 为空表示沿用系统金额。approved 时把当时的系统金额写进 snapshot 冻结；
    box_set_version 记审核或修改时的装箱版本，仓库改装箱后版本变了，这一行按「待审核」处理。
    """

    __tablename__ = "ops_domestic_packing_fee_reviews"
    __table_args__ = (
        CheckConstraint("state IN ('pending','approved','returned')", name="packing_fee_state"),
        CheckConstraint(
            "(adjusted_material_fee IS NULL OR adjusted_material_fee BETWEEN 0 AND 10000000) AND "
            "(adjusted_labor_fee IS NULL OR adjusted_labor_fee BETWEEN 0 AND 10000000)",
            name="packing_fee_adjusted",
        ),
        CheckConstraint(
            "(state='approved') = (snapshot IS NOT NULL AND reviewed_by IS NOT NULL "
            "AND reviewed_at IS NOT NULL)",
            name="packing_fee_approved",
        ),
    )
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT"), primary_key=True
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    box_set_version: Mapped[int] = mapped_column(Integer, nullable=False)
    adjusted_material_fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    adjusted_labor_fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    adjust_reason: Mapped[str | None] = mapped_column(String(500))
    note: Mapped[str | None] = mapped_column(String(500))
    snapshot: Mapped[dict | None] = mapped_column(J)
    reviewed_by: Mapped[str | None] = mapped_column(String(128))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )


class PackingFeeReviewEvent(Base):
    """打包费 TAB 的操作留痕：只增不改不删。before / after 是改前改后的值。"""

    __tablename__ = "ops_domestic_packing_fee_review_events"
    __table_args__ = (
        CheckConstraint("action IN ('edit','approve','return')", name="packing_fee_action"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    before: Mapped[dict | None] = mapped_column(J)
    after: Mapped[dict] = mapped_column(J, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500))
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )


class PackingMaterialPrice(Base):
    """Append-only unit prices; the row in effect on the pricing day is used."""

    __tablename__ = "ops_domestic_packing_material_prices"
    __table_args__ = (
        CheckConstraint("unit_price >= 0 AND unit_price <= 10000", name="packing_material_price"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    material_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_materials.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )


class PackingLaborRate(Base):
    """Append-only monthly packing price (元/件); the latest row of a month wins."""

    __tablename__ = "ops_domestic_packing_labor_rates"
    __table_args__ = (
        CheckConstraint(
            "length(month)=7 AND substr(month,5,1)='-' AND substr(month,6,2) BETWEEN '01' AND '12'",
            name="packing_labor_month",
        ),
        CheckConstraint("unit_price >= 0 AND unit_price <= 1000", name="packing_labor_price"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    month: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )


class PackingWarehouseNote(Base):
    __tablename__ = "ops_domestic_packing_notes"
    __table_args__ = (
        CheckConstraint(
            "category IN ('arrival_incomplete','labels','materials','operations',"
            "'schedule','quality','other','resolved')",
            name="warehouse_note_category",
        ),
        CheckConstraint("category<>'other' OR length(trim(text))>=2", name="warehouse_note_text"),
        CheckConstraint("resolved=(category='resolved')", name="warehouse_note_resolution"),
    )
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    text: Mapped[str] = mapped_column(String(500), nullable=False)
    resolved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    last_event_id: Mapped[UUID] = mapped_column(
        ForeignKey("evt_domestic_packing_events.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )


class PackingVarianceCase(Base):
    """Current exception projection; every transition is captured by immutable PK events."""

    __tablename__ = "ops_domestic_packing_variance_cases"
    __table_args__ = (
        CheckConstraint("kind IN ('under','over')", name="packing_variance_kind"),
        CheckConstraint(
            "state IN ('pending','blocked','ready','released','voided','resolved')",
            name="packing_variance_state",
        ),
        CheckConstraint(
            "quantity>0 AND (gap_qty IS NULL OR gap_qty>=0)", name="packing_variance_qty"
        ),
    )
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    gap_qty: Mapped[int | None] = mapped_column(Integer)
    reason_category: Mapped[str | None] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(String(500))
    supplemental_ib: Mapped[str | None] = mapped_column(String(128))
    evidence: Mapped[dict] = mapped_column(J, nullable=False, default=dict)
    actor_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )


class PackingNotificationOutbox(Base):
    """Local durable notification tasks. No delivery worker or external send is enabled."""

    __tablename__ = "ops_domestic_packing_notification_outbox"
    __table_args__ = (
        UniqueConstraint("order_id", "order_version", "kind"),
        CheckConstraint(
            "state IN ('pending_configuration','cancelled','delivered','failed')",
            name="packing_notice_state",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("ops_domestic_packing_orders.id", ondelete="RESTRICT"), nullable=False
    )
    order_version: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_configuration")
    payload: Mapped[dict] = mapped_column(J, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=now
    )
