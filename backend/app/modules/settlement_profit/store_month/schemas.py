"""结算利润接口模型（SP-1 只读 + 手动重算）。

金额一律字符串（4 位小数），前端不做加减（方案 §5）。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ProfitRow(BaseModel):
    """一行 = 店铺 × ItemID（或没有 ItemID 时的 MSKU）× 账单月。"""

    store_id: str
    store_name: str | None
    item_id: str | None
    msku: str | None
    sku: str | None
    owner_id: str | None
    bill_month: date
    period_start: date | None
    period_end: date | None
    quantity: str
    sales_usd: str
    refund_usd: str
    promotion_usd: str
    commission_usd: str
    return_fee_usd: str
    tax_withheld_usd: str
    wfs_fulfillment_fee_usd: str
    mcf_fee_usd: str
    storage_fee_usd: str
    transfer_fee_usd: str
    review_accelerator_usd: str
    other_wfs_service_usd: str
    disposal_loss_usd: str
    packing_fee_usd: str | None
    ad_sp_usd: str
    ad_sb_usd: str
    ad_sv_usd: str
    sem_usd: str
    purchase_cny: str | None
    head_cny: str | None
    last_leg_cny: str | None
    cost_total_cny: str | None
    cost_total_usd: str | None
    cost_incomplete_lines: int
    settlement_profit_usd: str | None
    settlement_profit_cny: str | None
    company_cost_cny: str | None
    net_profit_cny: str | None
    profit_margin: str | None  # 结算利润 / 销售额（美元），后端算好
    fx_status: str
    fx_rate: str | None
    data_gaps: list[str]
    flags: list[str]
    calc_version: int
    updated_at: datetime


class StoreColumn(BaseModel):
    """店铺合计单列项：WFS 费用返还、其他 WFS 服务费（未分到商品）、待指定。"""

    store_id: str
    kind: str
    period_key: str | None
    amount_usd: str
    assign_status: str
    notes: list[str]


class SummaryData(BaseModel):
    items: list[ProfitRow]
    total: int
    page: int
    page_size: int
    store_columns: list[StoreColumn]
    totals: dict[str, str | None]  # 当前筛选范围合计（后端算）
    months: list[date]  # 有结果的账单月（筛选下拉用）


class ReconcileRow(BaseModel):
    store_id: str
    store_name: str | None
    period_key: str
    bill_month: date
    bill_total_usd: str
    order_lines_usd: str
    item_allocated_usd: str
    store_items_usd: str
    store_columns_usd: str
    pending_usd: str
    diff_usd: str
    wfs_detail_vs_bill_usd: str
    inbound_vs_bill_usd: str
    ad_vs_bill_usd: str
    company_income_usd: str
    status: Literal["ok", "reconcile_failed", "unassigned_pending"]
    walmart_payable_usd: str | None
    detail: dict[str, object]


class ReconcileData(BaseModel):
    items: list[ReconcileRow]


class StoreOption(BaseModel):
    store_id: str
    store_name: str | None  # 店铺维表没有这家店时为空，页面显示店铺 ID 并标「店铺维表无此店」
    has_periods: bool  # 这个账单月在回款账期表里有没有期；没有也能选，重算返回 no_period


class StoresData(BaseModel):
    items: list[StoreOption]


class RecalcRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store_id: str = Field(pattern=r"^[0-9]{1,32}$")
    bill_month: date

    @field_validator("bill_month")
    @classmethod
    def first_day(cls, value: date) -> date:
        if value.day != 1:
            raise ValueError("bill_month must be the first day of a month")
        return value


class RecalcData(BaseModel):
    store_id: str
    bill_month: date
    status: str
    items_written: int
    items_unchanged: int
    items_deleted: int
    store_items_written: int
    reconcile: list[dict[str, str]]
    warnings: list[str]
    elapsed_ms: int
    # 同一个 Idempotency-Key 再来：按第一次的结果原样返回、不重算（终审 P2-04）
    replayed: bool = False


# ------------------------------------------------------------------ SP-3a：公司级费用（层二）


class CompanyCostGroup(BaseModel):
    owner_id: str | None  # None = 没有负责人的商品（不分公司级费用）
    excluded: bool
    fixed_cny: str
    sales_usd: str
    allocated_cny: str


class CompanyCostMonthData(BaseModel):
    bill_month: date
    calculated: bool  # 这个月的层二还没跑过 → False，其余字段为空
    status: str | None  # provisional（暂算）/ final（终版，SP-4）
    total_cny: str | None
    g_cny: str | None
    f_cny: str | None
    fixed_cny: str | None
    owner_count: int
    remainder_cny: str | None
    groups: list[CompanyCostGroup]
    provisional_reasons: list[str]  # journal_not_final / journal_cny_missing / calendar_month_open
    gaps: list[str]  # company_cost_settings_missing / _invalid / company_cost_no_sales
    journal_not_final: int
    journal_cny_missing: int
    calculated_at: datetime | None


class CompanyCostRecalcRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bill_month: date

    @field_validator("bill_month")
    @classmethod
    def first_day(cls, value: date) -> date:
        if value.day != 1:
            raise ValueError("bill_month must be the first day of a month")
        return value


class CompanyCostRecalcData(BaseModel):
    bill_month: date
    status: str  # calculated / unchanged
    rows_written: int
    rows_unchanged: int
    stores_skipped: list[str]
    month: CompanyCostMonthData
    elapsed_ms: int
    replayed: bool = False
