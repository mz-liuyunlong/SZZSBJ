"""SEM 页面接口的返回结构。金额币种见 currency（USD / CNY）；换不了的金额为空。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel


class SemBillingRowRead(BaseModel):
    period: date
    store_id: str
    store_name: str | None
    bill_charge: Decimal | None
    bill_refund: Decimal | None
    bill_net: Decimal | None
    api_charge: Decimal | None
    api_refund: Decimal | None
    charge_diff: Decimal | None
    refund_diff: Decimal | None


class SemBillingListData(BaseModel):
    granularity: str
    currency: str
    start: date
    end: date
    rows: list[SemBillingRowRead]
    totals: SemBillingRowRead | None
    fx_missing_months: list[str]


class SemMetricsRead(BaseModel):
    impressions: int
    clicks: int
    ctr: Decimal | None
    ad_spend: Decimal | None
    sales: Decimal | None
    roas: Decimal | None


class SemCampaignItemRead(BaseModel):
    item_id: str
    sku: str | None
    local_sku: str | None
    product_name: str | None
    owner: str | None
    metrics: SemMetricsRead


class SemCampaignRowRead(BaseModel):
    period: date
    store_id: str
    store_name: str | None
    campaign_id: str
    campaign_name: str | None
    metrics: SemMetricsRead
    items: list[SemCampaignItemRead]


class SemCampaignListData(BaseModel):
    granularity: str
    currency: str
    start: date
    end: date
    page: int
    page_size: int
    total: int
    totals: SemMetricsRead
    rows: list[SemCampaignRowRead]
    fx_missing_months: list[str]


class SemFreshnessRead(BaseModel):
    latest_report_date: date | None
    latest_invoice_date: date | None
    last_synced_at: datetime | None


class SemStoreRead(BaseModel):
    store_id: str
    store_name: str | None


class SemStoreListData(BaseModel):
    items: list[SemStoreRead]
