"""订单审核接口的请求 / 响应模型（PRP §7）。金额一律字符串小数 + 币种。"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ReviewStage = Literal["first", "final"]
ReviewDecision = Literal["pass", "reject", "revert"]
SortOrder = Literal["asc", "desc"]


class Money(BaseModel):
    amount: str
    currency_code: str


def money(value: Decimal | None, currency: str) -> Money | None:
    return None if value is None else Money(amount=f"{value:.4f}", currency_code=currency)


class PeriodRead(BaseModel):
    store_id: str
    store_name: str | None
    period_key: str
    report_date: date
    period_start_date: date | None
    period_end_date: date | None
    bill_month: date | None
    line_count: int
    pending_count: int
    auto_count: int
    first_passed_count: int
    final_passed_count: int
    rejected_count: int
    calc_version: int | None
    calculated_at: datetime | None


class PeriodListData(BaseModel):
    items: list[PeriodRead]


class CostSourceRead(BaseModel):
    model_config = ConfigDict(extra="allow")

    kind: str
    quantity: str | None = None
    msku: str | None = None
    scope_ref: str | None = None
    purchase_cny: str | None = None
    head_cny: str | None = None
    last_leg_cny: str | None = None
    reasons: list[str] = Field(default_factory=list)
    entry_id: str | None = None


class ReviewActionRead(BaseModel):
    """这一行最近一次审核动作（初审 / 终审的通过、退回、撤销）和备注。"""

    stage: str
    decision: str
    comment: str | None
    actor_id: str
    actor_name: str | None
    acted_at: datetime


class CellEntryRead(BaseModel):
    """这一行当前生效的订单范围录入（成本格旁的「录」标记，PR-B §4）：录了哪几项、谁、什么时候、
    改之前格子里是多少（before：采购价 / 头程 / 尾程，没有为 null）。"""

    id: UUID
    purchase_cny: str | None
    head_cny: str | None
    last_leg_cny: str | None
    actor_id: str
    actor_name: str | None = None
    created_at: datetime
    field: str | None = None
    before: dict[str, str | None] = Field(default_factory=dict)


class AverageAmount(BaseModel):
    unit: Money | None
    total: Money | None
    sample_quantity: str
    applicable_quantity: str
    can_prefill: bool
    reason: str | None


class FixedValueSuggestion(BaseModel):
    start: date
    end: date
    amounts: dict[str, AverageAmount]


class LineRead(BaseModel):
    fixed_value_suggestion: FixedValueSuggestion | None = None
    id: UUID
    review_id: UUID
    store_id: str
    period_key: str
    bill_month: date
    line_key: str
    line_kind: str
    fulfillment_type: str
    platform_order_no: str
    order_line_no: str
    # 采购订单号（沃尔玛 PO 号）；platform_order_no 是客户订单号（Rocky 2026-12-07：两个号都要显示）
    purchase_order_no: str | None
    gtin: str | None
    item_id: str | None
    sku: str | None
    msku: str | None
    owner_id: str | None
    posted_date: date | None
    # 订单时间：领星订单明细按店铺 + 客户订单号对上的最早下单时间，只留北京日期；
    # 对不上为空（Rocky 2026-12-07）
    order_date: date | None
    quantity: str
    transaction_types: list[str]
    sales: Money
    refund: Money
    promotion: Money
    commission: Money
    return_fee: Money
    tax_withheld: Money
    wfs_fulfillment_fee: Money
    mcf_fee: Money
    settlement_amount: Money
    purchase: Money | None
    head: Money | None
    last_leg: Money | None
    cost_total: Money | None
    cost_total_usd: Money | None
    profit_usd: Money | None
    fx_rate: str | None
    fx_status: str
    cost_sources: list[CostSourceRead]
    cost_entry_ids: list[str]
    reasons: list[str]
    auto_passed: bool
    review_status: str
    review_reasons: list[str] = Field(default_factory=list)
    first_reviewed_by: str | None
    first_reviewed_by_name: str | None = None
    first_reviewed_at: datetime | None
    final_reviewed_by: str | None
    final_reviewed_by_name: str | None = None
    final_reviewed_at: datetime | None
    # 最近一次审核动作和备注（订单审核第二批）；没审过为空
    last_action: ReviewActionRead | None = None
    version: int
    calc_version: int
    # 这一期在等后台重算（排队时间晚于这行的计算时间）：成本可能还是旧的，页面标「重算中」
    recalc_pending: bool = False
    # 这一行录过成本（或撤销过录入）、还没按它重算（PR-B §2，行级）：初审 / 终审 409
    # RECALC_PENDING；采购价 / 头程 / 尾程格先显示录入的值
    pending_entry: bool = False
    # 当前生效的订单范围录入（成本格「录」标记和悬停内容）；没有为 null
    cost_entry: CellEntryRead | None = None


class LineListMeta(BaseModel):
    source: str = "finance_settlement_profit_v3"
    source_tables: list[str] = Field(
        default_factory=lambda: ["fact_settlement_order_lines", "mart_settlement_order_review"]
    )
    total: int
    page: int
    page_size: int


class LineListData(BaseModel):
    items: list[LineRead]


class LookupData(BaseModel):
    kind: str
    items: list[str]
    truncated: bool


class TransactionTypeRead(BaseModel):
    code: str
    name_zh: str | None
    name_en: str
    category: str
    translated: bool


class TransactionTypeListData(BaseModel):
    items: list[TransactionTypeRead]


class CostEntryScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    msku: str = Field(min_length=1, max_length=320)
    shipping_list_code: str | None = Field(default=None, max_length=64)
    outbound_order_no: str | None = Field(default=None, max_length=64)
    # 自发货订单 / 流水没覆盖的差额段：范围 MSKU × 平台订单号（#373 P1）
    platform_order_no: str | None = Field(default=None, max_length=64)

    @field_validator("msku", "shipping_list_code", "outbound_order_no", "platform_order_no")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("platform_order_no")
    @classmethod
    def _order_no_text(cls, value: str | None) -> str | None:
        # 长订单号被 Excel 当数字改成科学计数（1.29E+17）或带小数点就丢了精度（Rocky 2026-12-11）
        if value is not None and not re.fullmatch(r"[0-9A-Za-z-]+", value):
            raise ValueError("platform_order_no must be letters / digits / '-' only")
        return value

    @model_validator(mode="after")
    def _exactly_one(self) -> CostEntryScope:
        given = [self.shipping_list_code, self.outbound_order_no, self.platform_order_no]
        if sum(1 for value in given if value) != 1:
            raise ValueError(
                "scope needs exactly one of shipping_list_code / outbound_order_no / "
                "platform_order_no"
            )
        return self

    def scope_ref(self) -> str:
        if self.shipping_list_code:
            return f"shipping:{self.shipping_list_code}"
        if self.outbound_order_no:
            return f"outbound:{self.outbound_order_no}"
        return f"order:{self.platform_order_no}"


class CostEntryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store_id: str = Field(pattern=r"^[0-9]{1,32}$")
    scope: CostEntryScope
    entry_kind: Literal["confirm", "override"]
    purchase_cny: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    head_cny: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    last_leg_cny: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    reason: str | None = Field(default=None, max_length=2000)


class CostEntryRead(BaseModel):
    id: UUID
    store_id: str
    msku: str
    scope_ref: str
    shipping_list_code: str | None
    outbound_order_no: str | None
    platform_order_no: str | None = None
    entry_kind: str
    purchase_cny: str | None
    head_cny: str | None
    last_leg_cny: str | None
    reason: str | None
    status: str
    version: int
    actor_id: str
    created_at: datetime


class CostEntryResult(BaseModel):
    entry: CostEntryRead
    affected_lines: int
    recalculated_periods: int
    # 全局锁 10 秒内没拿到、写进重算队列由任务算的期数（评审 P1-2）
    queued_periods: int = 0
    # 排队时自动重算正暂停：这几期要等恢复后才算（评审 P3-3）
    queued_until_resume: bool = False
    replayed: bool = False


class CostHistoryItem(BaseModel):
    """一行的成本修改历史里的一条（PR-B，Rocky 2026-12-11：财务要看完整历史，不只最后一次）：
    一条录入就是一次修改；按 replaces_entry_id 串起来，被替换 / 撤销的也列出。"""

    id: UUID
    scope_ref: str
    scope_kind: str
    purchase_cny: str | None
    head_cny: str | None
    last_leg_cny: str | None
    field: str | None = None
    before: dict[str, str | None] = Field(default_factory=dict)
    reason: str | None
    status: str
    actor_id: str
    actor_name: str | None = None
    created_at: datetime
    replaces_entry_id: UUID | None = None
    revoked_by: str | None = None
    revoked_by_name: str | None = None
    revoked_at: datetime | None = None
    revoke_reason: str | None = None


class CostHistoryData(BaseModel):
    items: list[CostHistoryItem]


class LineCostUpdate(BaseModel):
    """成本格直接录入（PR-B §3-1）：一次改一项。expected_entry_id = 页面看到的当前生效订单录入
    （没有为 null），对不上说明别人改过，409 STALE_ENTRY。"""

    model_config = ConfigDict(extra="forbid")

    field: Literal["purchase", "head", "last_leg"]
    value: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    expected_entry_id: UUID | None = None


class LineCostResult(BaseModel):
    entry: CellEntryRead
    review_status: str
    version: int
    queued_periods: int = 0
    queued_until_resume: bool = False
    replayed: bool = False


class CostEntryBatchItem(BaseModel):
    """批量 / 导入录成本的一条：店铺 + 范围 + 三项成本；原因可单独给，不给用批次的。"""

    model_config = ConfigDict(extra="forbid")

    store_id: str = Field(pattern=r"^[0-9]{1,32}$")
    scope: CostEntryScope
    purchase_cny: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    head_cny: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    last_leg_cny: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    reason: str | None = Field(default=None, max_length=2000)


class CostEntryBatchRequest(BaseModel):
    """批量 / 导入录成本（订单审核第三批）：一律按修正处理；原因可不填（Rocky 2026-12-08，
    不填记默认原因）；dry_run 只校验不写。"""

    model_config = ConfigDict(extra="forbid")

    items: list[CostEntryBatchItem] = Field(min_length=1, max_length=500)
    entry_kind: Literal["override"] = "override"
    reason: str | None = Field(default=None, max_length=2000)
    dry_run: bool = False


class CostEntryBatchItemResult(BaseModel):
    index: int
    ok: bool
    replayed: bool = False
    scope_ref: str | None = None
    entry: CostEntryRead | None = None
    affected_lines: int = 0
    error_code: str | None = None
    message: str | None = None


class CostEntryBatchResult(BaseModel):
    items: list[CostEntryBatchItemResult]
    succeeded: int
    failed: int
    recalculated_periods: int
    queued_periods: int = 0
    queued_until_resume: bool = False
    dry_run: bool


class CostEntryRevoke(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=2000)
    expected_version: int = Field(ge=1)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_ids: list[UUID] = Field(min_length=1, max_length=500)
    stage: ReviewStage
    decision: ReviewDecision
    comment: str | None = Field(default=None, max_length=2000)
    # ≥ 20 行时必填（PRP §5），值固定为 CONFIRM_BATCH_REVIEW，前端二次确认后带上
    confirm_token: str | None = Field(default=None, max_length=64)


class ReviewLineResult(BaseModel):
    review_id: UUID
    line_key: str
    ok: bool
    review_status: str
    version: int
    error_code: str | None = None
    message: str | None = None


class ReviewResultData(BaseModel):
    items: list[ReviewLineResult]
    succeeded: int
    failed: int


class PeriodRef(BaseModel):
    """期 = 店铺 × 期编号（期编号只在店铺内唯一）。"""

    model_config = ConfigDict(extra="forbid")

    store_id: str = Field(min_length=1, max_length=32)
    period_key: str = Field(min_length=1, max_length=64)


class LineFilterBody(BaseModel):
    """订单行筛选 + 排序（查询和导出共用）：批量搜索的值放请求体，不受查询串长度限制。"""

    model_config = ConfigDict(extra="forbid")

    periods: list[PeriodRef] = Field(default_factory=list, max_length=500)
    store_ids: list[str] = Field(default_factory=list, max_length=100)
    statuses: list[str] = Field(default_factory=list, max_length=10)
    reasons: list[str] = Field(default_factory=list, max_length=20)
    transaction_types: list[str] = Field(default_factory=list, max_length=200)
    line_kinds: list[str] = Field(default_factory=list, max_length=5)
    fulfillment_types: list[str] = Field(default_factory=list, max_length=5)
    source_kinds: list[str] = Field(default_factory=list, max_length=10)
    has_source: Literal["yes", "no"] | None = None
    search_field: str | None = Field(default=None, max_length=20)
    search_values: list[str] = Field(default_factory=list)
    search_exact: bool = False
    sort_by: str = Field(default="posted_date", max_length=40)
    sort_order: SortOrder = "desc"


class LineQueryRequest(LineFilterBody):
    """订单行查询（POST，只读）。"""

    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)


class LineExportRequest(LineFilterBody):
    """订单行导出 Excel（POST，只读）：同查询的筛选和排序，不分页，最多 5 万行。

    columns = 页面列设置里选中的列键（按页面顺序，Rocky 2026-12-08）；不给或为空导出全部列，
    不认识的键跳过。
    """

    columns: list[str] | None = Field(default=None, max_length=100)

    @field_validator("columns")
    @classmethod
    def _short_keys(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and any(len(key) > 40 for key in value):
            raise ValueError("列键太长")
        return value


class RecalcRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store_ids: list[str] = Field(default_factory=list, max_length=50)
    period_keys: list[str] = Field(default_factory=list, max_length=200)
    report_date_from: date | None = None


class RecalcPeriodResult(BaseModel):
    store_id: str
    period_key: str
    status: str
    lines_total: int
    lines_new_version: int
    lines_unchanged: int
    lines_retired: int
    lines_kept_for_audit: int = 0
    auto_passed: int
    pending: int
    calc_version: int


class RecalcResultData(BaseModel):
    items: list[RecalcPeriodResult]
    periods_total: int


class RecalcControlRead(BaseModel):
    """自动重算暂停 / 恢复状态 + 队列统计（重算修复 P0-08；任务中心展示用同一份）。"""

    paused: bool
    paused_by: str | None
    paused_at: datetime | None
    reason: str | None
    queued: int
    running: int
    failed: int
    oldest_requested_at: datetime | None
    # 暂停 / 恢复：同一个 Idempotency-Key 的重复请求只回放当前状态，不再改状态
    replayed: bool = False


class RecalcControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["pause", "resume"]
    reason: str | None = Field(default=None, max_length=500)
