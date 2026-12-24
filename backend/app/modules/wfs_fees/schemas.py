"""WFS 费用明细接口模型。金额用字符串（4 位小数），我方视角：正 = Walmart 付我们，负 = 扣费。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class WfsFeeLineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    store_id: str
    fee_source: str
    fee_type: str
    reason_code: str
    detail: str
    source_ref: str
    transaction_date: date
    date_charged: date
    period_start: date | None
    period_end: date | None
    report_key: str | None
    report_date: date | None
    bill_match: str
    po_number: str
    # 客户订单号：按 店铺 + PO 号 从账单明细（没有再从领星订单明细）反查；入库类的货件号对不上为空
    # （Rocky 2026-12-07：财务有订单维度的页面都要两个单号）
    customer_order_no: str | None = None
    partner_id: str
    gtin: str
    item_id: str
    msku: str
    local_sku: str
    quantity: str | None
    amount_usd: str
    report_amount_usd: str
    edit_version: int
    edit_conflict: bool
    edited: bool
    original_amount: str | None
    discount_savings: str | None
    attribution: str
    allocation_basis: str
    parent_line_id: UUID | None
    missing_since: datetime | None
    # 结算单店铺周汇总行被同期按商品报表顶掉：记顶掉它的文件 id（列表默认不显示这类行）
    superseded_by_file_id: UUID | None = None
    raw_file_id: UUID
    adjusted: bool = False
    children: list[WfsFeeLineRead] = Field(default_factory=list)


class WfsFeeLineListData(BaseModel):
    items: list[WfsFeeLineRead]
    total: int
    page: int
    page_size: int


class WfsFeeSummaryRow(BaseModel):
    store_id: str
    report_key: str | None
    report_date: date | None
    fee_type: str
    rows: int
    amount_usd: str


class WfsFeeAttributionTotal(BaseModel):
    """按归属（细分）合计，页面统计卡片用。"""

    attribution: str
    rows: int
    amount_usd: str


class WfsFeeSummaryData(BaseModel):
    items: list[WfsFeeSummaryRow]
    total_amount_usd: str
    total_quantity: str = "0"
    by_attribution: list[WfsFeeAttributionTotal] = Field(default_factory=list)


class WfsFeeCheckRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    store_id: str
    report_key: str
    fee_type: str
    report_date: date | None
    lingxing_amount: str | None
    lingxing_rows: int
    report_amount: str | None
    report_rows: int
    status: str
    verified_reason: str | None
    verified_by: str | None
    verified_at: datetime | None
    refreshed_at: datetime


class WfsFeeCheckListData(BaseModel):
    items: list[WfsFeeCheckRead]


class WfsFeeFileRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    store_id: str
    fee_source: str
    origin: str
    file_name: str
    period_start: date | None
    period_end: date | None
    declared_total: str | None
    row_count: int
    rows_new: int
    rows_duplicate: int
    status: str
    reject_reason: str | None
    actor: str
    created_at: datetime


class WfsFeeFileListData(BaseModel):
    items: list[WfsFeeFileRead]


class WfsFeeImportData(BaseModel):
    file_id: UUID
    file_name: str
    store_id: str
    fee_source: str
    period_start: date | None
    period_end: date | None
    status: str
    rows_parsed: int
    rows_new: int
    rows_duplicate: int
    duplicate_of_file: bool
    reject_reason: str | None
    warnings: list[str]
    needs_store: bool = False


class WfsFeeImportListData(BaseModel):
    """一次上传的结果：CSV 一条；ZIP 按里面每个 CSV 各一条。"""

    items: list[WfsFeeImportData]


class WfsFeeAdjustRequest(BaseModel):
    kind: Literal["realloc", "company"]
    reason: str = Field(min_length=1, max_length=500)
    payload: dict[str, Any] = Field(default_factory=dict)


class WfsFeeVerifyRequest(BaseModel):
    store_id: str = Field(pattern=r"^[0-9]+$")
    report_key: str = Field(min_length=1, max_length=64)
    fee_type: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=500)


class WfsFeeTypeRead(BaseModel):
    code: str
    name: str
    source: str


class WfsFeePeriodRead(BaseModel):
    """店铺 × 沃尔玛账单期（来自领星账单），给页面做店铺 / 账单期筛选。

    店铺代码 = 店铺名横杠前的编号。
    """

    store_id: str
    store_code: str
    store_name: str | None
    report_key: str | None
    report_date: date | None
    period_start_date: date | None
    period_end_date: date | None
    storage_start_date: date | None = None
    storage_end_date: date | None = None


class WfsFeePeriodListData(BaseModel):
    items: list[WfsFeePeriodRead]


# ---------------------------------------------------------------- 自动拉取页面（WF-2）


class WfsReportTypeCount(BaseModel):
    report_type: str
    count: int


class WfsReportNotReadyStore(BaseModel):
    store_code: str
    error_code: str
    since: datetime


class WfsReportSyncRun(BaseModel):
    run_id: UUID
    status: str
    trigger_type: str
    queued_at: datetime | None
    finished_at: datetime | None
    error_code: str | None
    error_message: str | None


class WfsReportSyncStatus(BaseModel):
    """「立即拉取」确认框和页面提示条用：店数、这次会拉哪些、今天拉过跳过的、线路和失败提示。"""

    enabled: bool
    schedule_enabled: bool = False  # 任务中心定时开没开（没开时点一次只推进一步，终审 P1）
    stores: list[str]
    planned: list[WfsReportTypeCount]
    unfinished: int = 0  # 能跑的店里还没完成的任务（queued / submitted）
    skipped_today: list[WfsReportTypeCount]
    running: bool
    last_run: WfsReportSyncRun | None
    active_jobs: int
    failed_7d: int
    not_ready: list[WfsReportNotReadyStore]
    started: bool = False


class WfsReportJobRead(BaseModel):
    id: UUID
    store_code: str
    report_type: str
    period_start: date
    period_end: date
    origin: str
    requested_by: str
    requested_by_name: str | None = None
    status: str
    walmart_status: str | None
    error_code: str | None
    warnings: list[str]
    file_count: int
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class WfsReportJobListData(BaseModel):
    items: list[WfsReportJobRead]
    total: int
    page: int
    page_size: int
