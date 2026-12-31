"""结算利润接口模型（SP-1 只读 + 手动重算）。

金额一律字符串（4 位小数），前端不做加减（方案 §5）。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DisplayPart(BaseModel):
    amount: str | None
    percent: str | None


class RowDisplay(BaseModel):
    components: dict[str, dict[str, DisplayPart]]
    cost_difference: bool
    values: dict[str, str | None]
    fields: list[str]
    version: str | None
    split: bool
    ad_count: int


class PageStats(BaseModel):
    item_count: int
    sku_count: int
    missing: dict[str, int]
    values: dict[str, str | None]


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
    other_platform_fees_usd: str | None = None
    platform_fee_issues: list[str] = []
    offsite_details: list[dict[str, str]] = []
    shipping_usd: str | None = None
    other_income_usd: str | None = None
    sales_revenue_usd: str | None = None
    net_profit_usd: str | None = None
    company_cost_usd: str | None = None
    net_profit_margin: str | None = None
    income_status: Literal["legacy", "current"] | None = None
    refund_usd: str
    promotion_usd: str
    platform_subsidy_usd: str | None = None
    display: RowDisplay | None = None
    fee_parts: dict[str, dict[str, str]] | None = None
    commission_usd: str
    return_fee_usd: str
    tax_withheld_usd: str
    wfs_fulfillment_fee_usd: str
    mcf_fee_usd: str
    storage_fee_usd: str
    transfer_fee_usd: str
    sample_fee_usd: str = "0.0000"
    sample_fee_cny: str = "0.0000"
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
    profit_margin: str | None  # 新版分母为销售收益，旧版为销售额
    display_fx_rate: str | None = None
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


class StoreProfit(BaseModel):
    profit_usd: str
    profit_cny: str
    ads_charged_usd: str
    ads_difference_usd: str
    pending_bill_usd: str
    period_count: int


class PeriodOption(BaseModel):
    value: str
    label: str


class SummaryData(BaseModel):
    stats: PageStats | None = None
    platform_fee_issues: list[str] = []
    bill_fx_rate: str | None = None
    bill_fx_status: Literal["final", "missing", "mixed", "legacy"] | None = None
    income_pending_rows: int = 0
    income_legacy_rows: int = 0
    hidden_zero_rows: int = 0
    hidden_gap_rows: int = 0
    unsplit_rows: int = 0
    periods: list[PeriodOption] = []
    period_pending: list[str] = []
    store_profit: StoreProfit | None = None  # 整店金额，筛商品或翻页不变
    store_profit_pending: str | None = None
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


class RecalcPeriod(PeriodOption):
    period_key: str


class StoreOption(BaseModel):
    periods: list[RecalcPeriod] = Field(default_factory=list)
    store_id: str
    store_name: str | None  # 店铺维表没有这家店时为空，页面显示店铺 ID 并标「店铺维表无此店」
    has_periods: bool  # 这个账单月在回款账期表里有没有期；没有也能选，重算返回 no_period


class StoresData(BaseModel):
    items: list[StoreOption]


class RecalcRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store_id: str = Field(pattern=r"^[0-9]{1,32}$")
    bill_month: date
    period_key: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("bill_month")
    @classmethod
    def first_day(cls, value: date) -> date:
        if value.day != 1:
            raise ValueError("bill_month must be the first day of a month")
        return value


class RecalcData(BaseModel):
    period_key: str | None = None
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
