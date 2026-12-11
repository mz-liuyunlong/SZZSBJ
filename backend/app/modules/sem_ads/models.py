"""沃尔玛 SEM（Sponsored Search）广告：扣费记录、每日效果、报表请求（PR-SEM-1）。

数据只由任务中心的 SEM 同步写入（sync.py），页面只读。
- 扣费记录：POST /v3/advertising/sem/billing-history，每店每天一笔扣费；返还是同一接口里的正数行。
  行身份 = 店铺 + 扣费时间（invoiceDate），接口每次返回全部历史，本次没再返回的行记 missing_since。
- 每日效果：SEM_PERFORMANCE 报表，一行 = 日期 × 广告活动 × 商品；每次请求带日期范围，数据晚约 2 天。
  行身份 = 店铺 + 日期 + 广告活动 + 商品 ID；请求的日期范围内本次没再出现的行记 missing_since。
- 报表请求：报表要先提交、等生成（实测约 12 分钟）、再下载；本次同步等不到的留给下次，用这张表
  记状态和请求的日期范围（data_start_date ~ data_end_date，写入时按这个范围覆盖）。
同步批次、各店结果、失败记录用任务中心的运行记录（gov_integration_sync_runs / work_items）。

记账口径（Rocky 2026-12-01）：扣费和返还以沃尔玛账单（ods_lingxing_walmart_bill_lines）为准，
这里的接口数据用于核对和分摊比例；返还是公司收入，不分摊到产品。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

BILLING_KINDS = ("charge", "refund")
REPORT_REQUEST_STATUSES = ("submitted", "downloaded", "failed", "expired")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class WalmartSemBillingRecord(Base):
    """SEM 扣费记录（接口原样字段 + 正负号拆出的 kind）。金额：扣费为负，返还为正。"""

    __tablename__ = "ods_walmart_sem_billing_records"
    __table_args__ = (
        UniqueConstraint(
            "source_account_ref", "store_id", "invoice_at", name="uq_ods_walmart_sem_billing"
        ),
        Index("ix_ods_walmart_sem_billing_store_invoice_date", "store_id", "invoice_date"),
        CheckConstraint("store_id ~ '^[0-9]+$'", name="store_id_digits"),
        CheckConstraint(_in("kind", BILLING_KINDS), name="kind"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    store_code: Mapped[str] = mapped_column(String(16), nullable=False)
    # 接口给的是不带时区的时间（如 2026-11-30T08:28:07.890），原样存
    invoice_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    billing_date_from: Mapped[date] = mapped_column(Date, nullable=False)
    billing_date_to: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    currency_code: Mapped[str | None] = mapped_column(String(8))
    status: Mapped[str | None] = mapped_column(String(32))
    payment_mode: Mapped[str | None] = mapped_column(String(32))
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WalmartSemPerformanceDaily(Base):
    """SEM 效果报表一行：日期 × 广告活动 × 商品。sku 是店铺 SKU（和 Listing 的 msku 同一类）。"""

    __tablename__ = "ods_walmart_sem_performance_daily"
    __table_args__ = (
        UniqueConstraint(
            "source_account_ref",
            "store_id",
            "report_date",
            "campaign_id",
            "item_id",
            name="uq_ods_walmart_sem_performance",
        ),
        Index("ix_ods_walmart_sem_performance_store_date", "store_id", "report_date"),
        CheckConstraint("store_id ~ '^[0-9]+$'", name="store_id_digits"),
        CheckConstraint("item_id ~ '^[0-9]+$'", name="item_id_digits"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    store_code: Mapped[str] = mapped_column(String(16), nullable=False)
    report_date: Mapped[date] = mapped_column(Date, nullable=False)
    campaign_id: Mapped[str] = mapped_column(String(32), nullable=False)
    campaign_name: Mapped[str | None] = mapped_column(Text)
    sku: Mapped[str | None] = mapped_column(String(128))
    item_id: Mapped[str] = mapped_column(String(32), nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, nullable=False)
    ad_spend: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    sales: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    report_request_id: Mapped[str | None] = mapped_column(String(128))
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WalmartSemReportRequest(Base):
    """SEM_PERFORMANCE 报表请求：submitted → downloaded / failed / expired。"""

    __tablename__ = "ods_walmart_sem_report_requests"
    __table_args__ = (
        UniqueConstraint("store_code", "request_id", name="uq_ods_walmart_sem_report_request"),
        Index("ix_ods_walmart_sem_report_requests_store", "store_id", "requested_at"),
        CheckConstraint("store_id ~ '^[0-9]+$'", name="store_id_digits"),
        CheckConstraint(_in("status", REPORT_REQUEST_STATUSES), name="status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_account_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    store_id: Mapped[str] = mapped_column(String(32), nullable=False)
    store_code: Mapped[str] = mapped_column(String(16), nullable=False)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    walmart_status: Mapped[str | None] = mapped_column(String(32))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    data_start_date: Mapped[date | None] = mapped_column(Date)
    data_end_date: Mapped[date | None] = mapped_column(Date)
    row_count: Mapped[int | None] = mapped_column(Integer)
    csv_sha256: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(String(128))


class WalmartSemHistoryDay(Base):
    """Approved, immutable account/day snapshot of allocated historical SEM spend."""

    __tablename__ = "fact_walmart_sem_history_day"
    __table_args__ = (
        CheckConstraint("currency_code = 'USD'", name="currency_usd"),
        CheckConstraint("spend_amount_usd >= 0", name="spend_nonnegative"),
    )

    source_account_ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    business_date_la: Mapped[date] = mapped_column(Date, primary_key=True)
    rows_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    spend_amount_usd: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(8), nullable=False)
    approval_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
