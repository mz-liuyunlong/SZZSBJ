"""订单审核服务层（PRP §7、§8.4）：期列表、订单行、精确搜索、交易类型、录成本、审核、重算。

写操作留痕（actor_id / actor_role / request_id），审核记录只增不改；普通用户不可对同一行既初审
又终审；已结账的月拒绝写。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Date,
    Text,
    and_,
    bindparam,
    case,
    cast,
    column,
    func,
    literal,
    not_,
    or_,
    select,
    table,
    text,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.data_pages.models import LingxingStoreDimension
from app.modules.data_pages.store_names import store_names
from app.modules.settlement_profit.models import (
    REVIEW_STATUSES,
    SettlementCostEntry,
    SettlementOrderLine,
    SettlementOrderReview,
    SettlementRecalcQueue,
    SettlementReviewAction,
    SettlementReviewRequest,
)
from app.modules.settlement_profit.order_review.calc import (
    CHANGED_AFTER_REVIEW,
    LINE_NOT_IN_BILL,
    OrderReviewCalculator,
    RecalcResult,
    month_is_closed,
    periods_for_recalc,
)
from app.modules.settlement_profit.order_review.export import (
    EXPORT_MAX_ROWS,
    ExportRow,
    LastAction,
    export_columns,
    write_xlsx,
)
from app.modules.settlement_profit.order_review.fixed_average import suggestions
from app.modules.settlement_profit.order_review.recalc_control import is_paused, log_manual_recalc
from app.modules.settlement_profit.order_review.recalc_lock import try_xact_lock
from app.modules.settlement_profit.order_review.recalc_queue import enqueue, resolve_failed
from app.modules.settlement_profit.order_review.recalc_scope import AffectedKeys, affected_periods
from app.modules.settlement_profit.order_review.rules import ORDER_SCOPE_PREFIX
from app.modules.settlement_profit.order_review.schemas import (
    CellEntryRead,
    CostEntryBatchItem,
    CostEntryBatchItemResult,
    CostEntryBatchRequest,
    CostEntryBatchResult,
    CostEntryCreate,
    CostEntryRead,
    CostEntryResult,
    CostEntryRevoke,
    CostEntryScope,
    CostHistoryData,
    CostHistoryItem,
    CostSourceRead,
    FixedValueSuggestion,
    LineCostResult,
    LineCostUpdate,
    LineRead,
    LookupData,
    PeriodRead,
    RecalcPeriodResult,
    RecalcRequest,
    RecalcResultData,
    ReviewActionRead,
    ReviewLineResult,
    ReviewRequest,
    ReviewResultData,
    TransactionTypeRead,
    money,
)
from app.modules.settlement_profit.transaction_types import describe, english_name
from app.modules.walmart_bills.models import WalmartBillPeriod

SOURCE_REF: Final = "primary"
DISPLAY_FROM: Final = date(2026, 10, 1)
MAX_PAGE_SIZE: Final = 200
LOOKUP_LIMIT: Final = 1000
# 修正没填原因时记的原因（Rocky 2026-12-08：原因一律不必填；库里约束修正必须有原因）
DEFAULT_OVERRIDE_REASON: Final = "人工修正（未填原因）"

ERR_NOT_FOUND: Final = "NOT_FOUND"
ERR_VALIDATION: Final = "VALIDATION_ERROR"
ERR_MONTH_CLOSED: Final = "MONTH_CLOSED"
ERR_STALE_VERSION: Final = "STALE_VERSION"
ERR_STAGE_ORDER: Final = "STAGE_ORDER"
ERR_SAME_REVIEWER: Final = "SAME_REVIEWER"
ERR_ALREADY_REVOKED: Final = "ALREADY_REVOKED"
ERR_ENTRY_EXISTS: Final = "COST_ENTRY_EXISTS"
ERR_COST_MISSING: Final = "COST_MISSING"
ERR_ALREADY_PASSED: Final = "ALREADY_PASSED"
ERR_CONFIRM_REQUIRED: Final = "CONFIRM_REQUIRED"
ERR_IDEMPOTENCY_REUSED: Final = "IDEMPOTENCY_KEY_REUSED"
ERR_LINE_NOT_IN_BILL: Final = "LINE_NOT_IN_BILL"
ERR_EXPORT_TOO_LARGE: Final = "EXPORT_TOO_LARGE"
ERR_SCOPE_UNUSED: Final = "SCOPE_UNUSED"
# PR-B：已初审 / 终审的行先退回再改；成本格被别人改过；行没有 MSKU；成本为 0 / 没有成本不能审；
# 录过成本还没按它重算不能审
ERR_REVIEWED_LOCKED: Final = "REVIEWED_LOCKED"
ERR_STALE_ENTRY: Final = "STALE_ENTRY"
ERR_MSKU_MISSING: Final = "MSKU_MISSING"
ERR_COST_ZERO: Final = "COST_ZERO"
ERR_RECALC_PENDING: Final = "RECALC_PENDING"
# 批量 / 导入录成本一次最多多少条（导入模板一行一条）
COST_ENTRY_BATCH_MAX: Final = 500
# 导出时每批取多少行（流式读，边读边写 Excel）；查最近审核动作也按这一批
EXPORT_BATCH: Final = 2000

# PRP §5：批量审核 ≥ 20 行要前端二次确认 + 后端 confirm_token（沿用仓库固定令牌写法）
BATCH_CONFIRM_THRESHOLD: Final = 20
BATCH_CONFIRM_TOKEN: Final = "CONFIRM_BATCH_REVIEW"

# 领星订单明细（fact_walmart_order_items，每日销售同步写入）：账单上的订单号是沃尔玛客户订单号，
# 对应这张表的 reference_no 列（迁移 0013 加的，ORM 模型里没有）；下单时间 source_purchase_at_raw
# 是 10 位秒级时间戳。只读取这几列，用轻量表定义（Rocky 2026-12-07 要加「订单时间」列）
ORDER_ITEMS: Final = table(
    "fact_walmart_order_items",
    column("source_account_ref"),
    column("store_id"),
    column("reference_no"),
    column("source_purchase_at_raw"),
    column("is_identity_current"),
)


def _order_date_expr() -> Any:
    """订单行的订单时间：同账号 + 店铺 + 客户订单号的最早下单时间，只留北京日期。

    相关标量子查询，每行走 (source_account_ref, reference_no) 索引点查，不对整张订单表聚合
    （#397 审核 P2-2）；时间戳写法不对的当没有。
    """
    raw = ORDER_ITEMS.c.source_purchase_at_raw
    purchase_at = case(
        (raw.op("~")(r"^\d{10}$"), func.to_timestamp(cast(raw, BigInteger))), else_=None
    )
    return (
        select(cast(func.timezone("Asia/Shanghai", func.min(purchase_at)), Date))
        .where(
            ORDER_ITEMS.c.source_account_ref == SOURCE_REF,
            ORDER_ITEMS.c.reference_no == SettlementOrderLine.platform_order_no,
            ORDER_ITEMS.c.store_id == SettlementOrderLine.store_id,
            ORDER_ITEMS.c.is_identity_current.is_(True),
        )
        .scalar_subquery()
    )


# 取行时带上的列；排序用同一个 label，SQL 里按别名排，不把子查询再算一遍
ORDER_DATE: Final = _order_date_expr().label("order_date")

SORTABLE: Final[dict[str, Any]] = {
    "posted_date": SettlementOrderLine.posted_date,
    "order_date": ORDER_DATE,
    "platform_order_no": SettlementOrderLine.platform_order_no,
    "purchase_order_no": SettlementOrderLine.purchase_order_no,
    "item_id": SettlementOrderLine.item_id,
    "msku": SettlementOrderLine.msku,
    "sales_usd": SettlementOrderLine.sales_usd,
    "settlement_amount_usd": SettlementOrderLine.settlement_amount_usd,
    "cost_total_cny": SettlementOrderLine.cost_total_cny,
    "quantity": SettlementOrderLine.quantity,
    "review_status": SettlementOrderReview.review_status,
    "updated_at": SettlementOrderReview.updated_at,
    "store_id": SettlementOrderLine.store_id,
    "period_key": SettlementOrderLine.period_key,
    "fulfillment_type": SettlementOrderLine.fulfillment_type,
    "line_kind": SettlementOrderLine.line_kind,
    "sku": SettlementOrderLine.sku,
    # 按店铺名排（店铺维表），见 list_lines；维表没有的店按店铺 ID 排在一起
    "store_name": SettlementOrderLine.store_id,
}

# 成本来源类型（cost_sources[].kind）。有源单 = 每段都来自单据 / 录入；
# 无源单 = 有一段是配置值或没有来源（Rocky 2026-12-03）
# 自发货的出库单信息挂在段的 outbound_order_nos 上，段 kind 不会是 outbound，所以不列
SOURCE_KINDS: Final = ("shipment", "entry", "fixed_value", "last_received", "missing")
DOCUMENT_KINDS: Final = ("shipment", "entry")
NO_DOCUMENT_KINDS: Final = ("fixed_value", "last_received", "missing")
FULFILLMENT_TYPES: Final = ("wfs", "seller")
# 搜索框可选字段；document_no = 发货单号 / 出库单号 / 平台订单号（录入范围里的单据号）
SEARCH_FIELDS: Final = ("order_no", "item_id", "msku", "sku", "document_no")
# 批量搜索走 POST 请求体（POST /lines/query），不受查询串长度限制；单个值最长 128
SEARCH_MAX_VALUES: Final = 1000
SEARCH_VALUE_MAX_LENGTH: Final = 128


class OrderReviewError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def utc_now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- 期


def list_periods(session: Session, *, store_ids: Sequence[str] = ()) -> list[PeriodRead]:
    statement = select(WalmartBillPeriod).where(
        WalmartBillPeriod.source_account_ref == SOURCE_REF,
        WalmartBillPeriod.report_date >= DISPLAY_FROM,
        WalmartBillPeriod.line_count > 0,
    )
    if store_ids:
        statement = statement.where(WalmartBillPeriod.store_id.in_(list(store_ids)))
    periods = session.scalars(
        statement.order_by(WalmartBillPeriod.report_date.desc(), WalmartBillPeriod.store_id)
    ).all()
    if not periods:
        return []
    counts: dict[tuple[str, str], dict[str, int]] = {}
    for store, key, status, count in session.execute(
        select(
            SettlementOrderReview.store_id,
            SettlementOrderReview.period_key,
            SettlementOrderReview.review_status,
            func.count(),
        )
        .where(
            SettlementOrderReview.store_id.in_(store_ids) if store_ids else true(),
            SettlementOrderReview.row_kind == "order",
            # 已不在账单里、只为保留审核结果的行不计数
            ~SettlementOrderReview.reasons.contains([LINE_NOT_IN_BILL]),
        )
        .group_by(
            SettlementOrderReview.store_id,
            SettlementOrderReview.period_key,
            SettlementOrderReview.review_status,
        )
    ).all():
        counts.setdefault((store, key), {})[status] = count
    # 同一批计算的明细共享版本和时间。用局部索引逐组取完整非空键，
    # 跳过相同批次，避免读取整张明细表。必须先上线 0153 索引。
    line = SettlementOrderLine
    fields = (
        line.store_id,
        line.period_key,
        line.source_account_ref,
        line.calc_version,
        line.bill_month,
        line.created_at,
    )
    step = select(*fields).where(line.is_current.is_(True)).order_by(*fields).limit(1)
    if store_ids:
        step = step.where(line.store_id.in_(store_ids))
    first = step.subquery()
    batches = select(first).cte("period_batches", recursive=True)
    following = step.where(tuple_(*fields) > tuple_(*batches.c)).correlate(batches).lateral()
    batches = batches.union_all(select(following).select_from(batches).join(following, true()))
    # 月份沿用所有来源；版本和计算时间仅取主来源，且各自独立求最大值。
    batch = batches.c
    primary = batch.source_account_ref == SOURCE_REF
    stats = {
        (store, key): (version, calculated, month)
        for store, key, version, calculated, month in session.execute(
            select(
                batch.store_id,
                batch.period_key,
                func.max(batch.calc_version).filter(primary),
                func.max(batch.created_at).filter(primary),
                func.max(batch.bill_month),
            ).group_by(batch.store_id, batch.period_key)
        )
    }
    # 店铺名只从店铺维表取（Rocky 2026-12-01）；维表没有的店铺返回空，页面显示店铺 ID
    names = store_names(session, (p.store_id for p in periods), source_account_ref=SOURCE_REF)
    out: list[PeriodRead] = []
    for period in periods:
        key = (period.store_id, period.report_key)
        by_status = counts.get(key, {})
        version, calculated, month = stats.get(key, (None, None, None))
        out.append(
            PeriodRead(
                store_id=period.store_id,
                store_name=names.get(period.store_id),
                period_key=period.report_key,
                report_date=period.report_date,
                period_start_date=period.period_start_date,
                period_end_date=period.period_end_date,
                bill_month=month,
                line_count=sum(by_status.values()),
                pending_count=by_status.get("pending", 0),
                auto_count=by_status.get("auto", 0),
                first_passed_count=by_status.get("first_passed", 0),
                final_passed_count=by_status.get("final_passed", 0),
                rejected_count=by_status.get("rejected", 0),
                calc_version=version,
                calculated_at=calculated,
            )
        )
    return out


# --------------------------------------------------------------------------- 订单行


@dataclass(frozen=True, slots=True)
class LineFilters:
    period_keys: Sequence[str] = ()
    store_ids: Sequence[str] = ()
    statuses: Sequence[str] = ()
    reasons: Sequence[str] = ()
    item_ids: Sequence[str] = ()
    skus: Sequence[str] = ()
    mskus: Sequence[str] = ()
    transaction_types: Sequence[str] = ()
    line_kinds: Sequence[str] = ()
    keyword: str | None = None
    owner_ids: Sequence[str] = ()
    fulfillment_types: Sequence[str] = ()
    source_kinds: Sequence[str] = ()
    has_source: Literal["yes", "no"] | None = None
    search_field: str | None = None
    search_values: Sequence[str] = ()
    search_exact: bool = False
    # 期 = (店铺, 期编号)：期编号只在店铺内唯一，按这一对筛（PR #387 终审 P2）
    periods: Sequence[tuple[str, str]] = ()


def _kind_is(kind: str) -> Any:
    return SettlementOrderLine.cost_sources.contains([{"kind": kind}])


def _like(value: str) -> str:
    """模糊搜索的值：转义 %、_ 和反斜杠，按字面包含匹配。"""
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _search_condition(field: str, values: Sequence[str], exact: bool) -> Any:
    """搜索框：选一个字段，一个值模糊匹配，多个值（批量粘贴）精确匹配。"""
    columns = {
        "item_id": [SettlementOrderLine.item_id],
        "msku": [SettlementOrderLine.msku],
        "sku": [SettlementOrderLine.sku],
        # 订单号：客户订单号、采购订单号哪个对上都算（Rocky 2026-12-07）
        "order_no": [SettlementOrderLine.platform_order_no, SettlementOrderLine.purchase_order_no],
    }
    if field in columns:
        if exact:
            return or_(*[column.in_(list(values)) for column in columns[field]])
        return or_(
            *[column.ilike(_like(v), escape="\\") for column in columns[field] for v in values]
        )
    # 单据号 = 成本来源各段录入范围 scope_ref（前缀:单号）里的单号；只比单号本身，
    # 不碰 MSKU、物流商名等其他字段（PR #387 终审 P2）
    segment = (
        func.jsonb_array_elements(SettlementOrderLine.cost_sources)
        .table_valued("value")
        .alias("doc_segment")
    )
    document = func.split_part(segment.c.value.op("->>")("scope_ref"), ":", 2)
    matched: Any
    if exact:
        matched = document.in_(list(values))
    else:
        matched = or_(*[document.ilike(_like(v), escape="\\") for v in values])
    return select(1).select_from(segment).where(matched).exists()


def _check_choices(values: Sequence[str], allowed: Sequence[str], label: str) -> None:
    if set(values) - set(allowed):
        raise OrderReviewError(422, ERR_VALIDATION, f"{label}不合法")


def _line_query(filters: LineFilters) -> Any:
    statement = (
        select(SettlementOrderLine, SettlementOrderReview)
        .join(
            SettlementOrderReview,
            (SettlementOrderReview.store_id == SettlementOrderLine.store_id)
            & (SettlementOrderReview.period_key == SettlementOrderLine.period_key)
            & (SettlementOrderReview.line_key == SettlementOrderLine.line_key)
            & (SettlementOrderReview.row_kind == "order"),
        )
        .where(
            SettlementOrderLine.source_account_ref == SOURCE_REF,
            SettlementOrderLine.is_current.is_(True),
        )
    )
    if filters.period_keys:
        statement = statement.where(SettlementOrderLine.period_key.in_(list(filters.period_keys)))
    if filters.periods:
        statement = statement.where(
            tuple_(SettlementOrderLine.store_id, SettlementOrderLine.period_key).in_(
                list(filters.periods)
            )
        )
    if filters.store_ids:
        statement = statement.where(SettlementOrderLine.store_id.in_(list(filters.store_ids)))
    if filters.statuses:
        bad = set(filters.statuses) - set(REVIEW_STATUSES)
        if bad:
            raise OrderReviewError(422, ERR_VALIDATION, "审核状态不合法")
        statement = statement.where(SettlementOrderReview.review_status.in_(list(filters.statuses)))
    if filters.reasons:
        # changed_after_review 在审核行上，其余原因在订单行上（#373 复审第 2 轮 P3-2）
        statement = statement.where(
            or_(
                *[
                    SettlementOrderReview.reasons.contains([r])
                    if r == CHANGED_AFTER_REVIEW
                    else SettlementOrderLine.reasons.contains([r])
                    for r in filters.reasons
                ]
            )
        )
    if filters.transaction_types:
        statement = statement.where(
            or_(
                *[
                    SettlementOrderLine.transaction_types.contains([t])
                    for t in filters.transaction_types
                ]
            )
        )
    if filters.item_ids:
        statement = statement.where(SettlementOrderLine.item_id.in_(list(filters.item_ids)))
    if filters.skus:
        statement = statement.where(SettlementOrderLine.sku.in_(list(filters.skus)))
    if filters.mskus:
        statement = statement.where(SettlementOrderLine.msku.in_(list(filters.mskus)))
    if filters.line_kinds:
        statement = statement.where(SettlementOrderLine.line_kind.in_(list(filters.line_kinds)))
    if filters.owner_ids:
        statement = statement.where(SettlementOrderLine.owner_id.in_(list(filters.owner_ids)))
    if filters.fulfillment_types:
        _check_choices(filters.fulfillment_types, FULFILLMENT_TYPES, "发货类型")
        statement = statement.where(
            SettlementOrderLine.fulfillment_type.in_(list(filters.fulfillment_types))
        )
    if filters.source_kinds:
        _check_choices(filters.source_kinds, SOURCE_KINDS, "成本来源类型")
        statement = statement.where(or_(*[_kind_is(k) for k in filters.source_kinds]))
    if filters.has_source is not None:
        no_document = or_(*[_kind_is(k) for k in NO_DOCUMENT_KINDS])
        if filters.has_source == "no":
            statement = statement.where(no_document)
        else:
            statement = statement.where(
                and_(not_(no_document), or_(*[_kind_is(k) for k in DOCUMENT_KINDS]))
            )
    values = [v.strip() for v in filters.search_values if v and v.strip()]
    field = filters.search_field or ""
    if field or values:
        if field not in SEARCH_FIELDS:
            raise OrderReviewError(422, ERR_VALIDATION, "搜索字段不支持")
        if len(values) > SEARCH_MAX_VALUES:
            raise OrderReviewError(422, ERR_VALIDATION, f"一次最多搜 {SEARCH_MAX_VALUES} 个值")
        if any(len(v) > SEARCH_VALUE_MAX_LENGTH for v in values):
            raise OrderReviewError(422, ERR_VALIDATION, "搜索的值太长")
        if values:
            statement = statement.where(_search_condition(field, values, filters.search_exact))
    keyword = (filters.keyword or "").strip()
    if keyword:
        pattern = f"%{keyword}%"
        statement = statement.where(
            or_(
                SettlementOrderLine.platform_order_no.ilike(pattern),
                SettlementOrderLine.purchase_order_no.ilike(pattern),
                SettlementOrderLine.item_id.ilike(pattern),
                SettlementOrderLine.msku.ilike(pattern),
                SettlementOrderLine.sku.ilike(pattern),
                SettlementOrderLine.gtin.ilike(pattern),
            )
        )
    return statement


def _ordered(statement: Any, sort_by: str, sort_order: Literal["asc", "desc"]) -> Any:
    """排序：白名单字段，空值排最后，同值按 line_key 保证稳定；店铺按店铺名排。"""
    if sort_by not in SORTABLE:
        raise OrderReviewError(422, ERR_VALIDATION, "排序字段不支持")
    column = SORTABLE[sort_by]
    if sort_by == "store_name":
        dim = LingxingStoreDimension
        names = (
            select(
                dim.store_id.label("store_id"),
                func.max(func.nullif(func.btrim(dim.store_name), "")).label("store_name"),
            )
            .where(dim.source_account_ref == SOURCE_REF)
            .group_by(dim.store_id)
            .subquery()
        )
        statement = statement.outerjoin(names, names.c.store_id == SettlementOrderLine.store_id)
        column = func.coalesce(names.c.store_name, SettlementOrderLine.store_id)
    ordering = column.desc().nulls_last() if sort_order == "desc" else column.asc().nulls_last()
    return statement.order_by(ordering, SettlementOrderLine.line_key)


def list_lines(
    session: Session,
    *,
    filters: LineFilters,
    page: int,
    page_size: int,
    sort_by: str = "posted_date",
    sort_order: Literal["asc", "desc"] = "desc",
) -> tuple[list[LineRead], int]:
    if sort_by not in SORTABLE:
        raise OrderReviewError(422, ERR_VALIDATION, "排序字段不支持")
    if page < 1 or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise OrderReviewError(422, ERR_VALIDATION, "分页参数不合法")
    statement = _line_query(filters)
    total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    # 订单时间只在取行时带上（计数不用算它）
    rows = session.execute(
        _ordered(statement.add_columns(ORDER_DATE), sort_by, sort_order)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    reviews = [review for _, review, _ in rows]
    page_lines = [line for line, _, _ in rows]
    last = _last_actions(session, reviews)
    pending_entry, active = _entry_states(session, page_lines, reviews)
    names = _actor_names(
        session, reviews, last.values(), extra=(e.actor_id for e in active.values())
    )
    pending = _recalc_pending(session, page_lines)
    averages = suggestions(
        session,
        SOURCE_REF,
        [(line, review) for line, review, _ in rows if line.id not in pending_entry],
    )
    return [
        line_read(
            line,
            review,
            order_date=order_date,
            last=last.get(review.id),
            names=names,
            recalc_pending=line.id in pending,
            pending_entry=line.id in pending_entry,
            cost_entry=active.get(line.id),
            suggestion=averages.get(line.id),
        )
        for line, review, order_date in rows
    ], int(total)


def _recalc_pending(session: Session, lines: Sequence[SettlementOrderLine]) -> set[UUID]:
    """这一期在重算队列里排着或正在算，且排队时间晚于这行的计算时间 → 这行可能还是旧成本
    （录成本后只入队、不当场算；同步后同理）。页面标「重算中」，批量审核确认框提示（#415 审核
    P2-2）。按页内的 (店铺, 期) 一次查。"""
    pairs = sorted({(line.store_id, line.period_key) for line in lines})
    if not pairs:
        return set()
    queue = SettlementRecalcQueue
    rows = session.execute(
        select(queue.store_id, queue.period_key, queue.requested_at).where(
            queue.source_account_ref == SOURCE_REF,
            queue.status.in_(("queued", "running")),
            tuple_(queue.store_id, queue.period_key).in_(pairs),
        )
    ).all()
    latest = {(store, period): at for store, period, at in rows}
    return {
        line.id
        for line in lines
        if (at := latest.get((line.store_id, line.period_key))) is not None and at > line.created_at
    }


def _last_actions(
    session: Session, reviews: Sequence[SettlementOrderReview]
) -> dict[UUID, SettlementReviewAction]:
    """每行最近一次审核动作（初审 / 终审 / 退回 / 撤销，带备注）；按 1000 行一批查。"""
    out: dict[UUID, SettlementReviewAction] = {}
    for start in range(0, len(reviews), 1000):
        chunk = reviews[start : start + 1000]
        action = SettlementReviewAction
        rows = session.scalars(
            select(action)
            .where(
                action.target_kind == "order_line",
                # line_key 走已有索引，target_id 精确到审核行
                action.line_key.in_({review.line_key for review in chunk}),
                action.target_id.in_([review.id for review in chunk]),
            )
            .order_by(action.target_id, action.acted_at.desc(), action.id.desc())
            .distinct(action.target_id)
        ).all()
        out.update({row.target_id: row for row in rows if row.target_id is not None})
    return out


def _actor_names(
    session: Session,
    reviews: Iterable[SettlementOrderReview],
    actions: Iterable[SettlementReviewAction],
    extra: Iterable[str] = (),
) -> dict[str, str | None]:
    """审核人、成本录入人（extra）的显示名（用户表的显示名 / 用户名）；取不到时页面和导出显示
    原编号。"""
    ids: set[str] = {x for x in extra if x}
    for review in reviews:
        ids.update(x for x in (review.first_reviewed_by, review.final_reviewed_by) if x)
    ids.update(a.actor_id for a in actions if a.actor_id)
    # 用户编号是正整数字符串（同审批模块的取名方式）；本地预览身份等非数字编号不查
    numbers = sorted({int(i) for i in ids if i.isascii() and i.isdecimal() and len(i) <= 18})
    if not numbers:
        return {}
    rows = session.execute(
        text("SELECT id, display_name, username FROM app_users WHERE id IN :ids").bindparams(
            bindparam("ids", expanding=True)
        ),
        {"ids": numbers},
    ).all()
    return {
        str(row.id): (
            str(row.display_name or "").strip() or str(row.username or "").strip() or None
        )
        for row in rows
    }


def _action_read(
    action: SettlementReviewAction | None, names: dict[str, str | None]
) -> ReviewActionRead | None:
    if action is None:
        return None
    return ReviewActionRead(
        stage=action.stage,
        decision=action.decision,
        comment=action.comment,
        actor_id=action.actor_id,
        actor_name=names.get(action.actor_id),
        acted_at=action.acted_at,
    )


def line_read(
    line: SettlementOrderLine,
    review: SettlementOrderReview,
    *,
    order_date: date | None = None,
    last: SettlementReviewAction | None = None,
    names: dict[str, str | None] | None = None,
    recalc_pending: bool = False,
    pending_entry: bool = False,
    cost_entry: SettlementCostEntry | None = None,
    suggestion: FixedValueSuggestion | None = None,
) -> LineRead:
    names = names or {}
    profit = None
    if line.cost_total_usd is not None:
        profit = line.settlement_amount_usd - line.cost_total_usd
    cells = {name: getattr(line, name) for name in CELL_FIELDS.values()}
    if pending_entry and cost_entry is not None:
        # 录了还没重算：格子先显示录入的值（刷新页面不会打回原形，PR-B §3-1）；
        # 货本合计、利润等重算完再变
        cells.update(
            {
                name: getattr(cost_entry, name)
                for name in CELL_FIELDS.values()
                if getattr(cost_entry, name) is not None
            }
        )
    return LineRead(
        fixed_value_suggestion=suggestion,
        id=line.id,
        review_id=review.id,
        store_id=line.store_id,
        period_key=line.period_key,
        bill_month=line.bill_month,
        line_key=line.line_key,
        line_kind=line.line_kind,
        fulfillment_type=line.fulfillment_type,
        platform_order_no=line.platform_order_no,
        order_line_no=line.order_line_no,
        purchase_order_no=line.purchase_order_no,
        gtin=line.gtin,
        item_id=line.item_id,
        sku=line.sku,
        msku=line.msku,
        owner_id=line.owner_id,
        posted_date=line.posted_date,
        order_date=order_date,
        quantity=f"{line.quantity:.4f}",
        transaction_types=list(line.transaction_types),
        sales=money(line.sales_usd, "USD") or _zero("USD"),
        refund=money(line.refund_usd, "USD") or _zero("USD"),
        promotion=money(line.promotion_usd, "USD") or _zero("USD"),
        commission=money(line.commission_usd, "USD") or _zero("USD"),
        return_fee=money(line.return_fee_usd, "USD") or _zero("USD"),
        tax_withheld=money(line.tax_withheld_usd, "USD") or _zero("USD"),
        wfs_fulfillment_fee=money(line.wfs_fulfillment_fee_usd, "USD") or _zero("USD"),
        mcf_fee=money(line.mcf_fee_usd, "USD") or _zero("USD"),
        settlement_amount=money(line.settlement_amount_usd, "USD") or _zero("USD"),
        purchase=money(cells["purchase_cny"], "CNY"),
        head=money(cells["head_cny"], "CNY"),
        last_leg=money(cells["last_leg_cny"], "CNY"),
        cost_total=money(line.cost_total_cny, "CNY"),
        cost_total_usd=money(line.cost_total_usd, "USD"),
        profit_usd=money(profit, "USD"),
        fx_rate=None if line.fx_rate is None else str(line.fx_rate),
        fx_status=line.fx_status,
        cost_sources=[CostSourceRead.model_validate(s) for s in line.cost_sources],
        cost_entry_ids=list(line.cost_entry_ids),
        reasons=list(line.reasons),
        auto_passed=line.auto_passed,
        review_status=review.review_status,
        review_reasons=list(review.reasons or []),
        first_reviewed_by=review.first_reviewed_by,
        first_reviewed_by_name=names.get(review.first_reviewed_by or ""),
        first_reviewed_at=review.first_reviewed_at,
        final_reviewed_by=review.final_reviewed_by,
        final_reviewed_by_name=names.get(review.final_reviewed_by or ""),
        final_reviewed_at=review.final_reviewed_at,
        last_action=_action_read(last, names),
        version=review.version,
        calc_version=line.calc_version,
        recalc_pending=recalc_pending,
        pending_entry=pending_entry,
        cost_entry=None if cost_entry is None else cell_entry_read(cost_entry, names),
    )


# --------------------------------------------------------------------------- 导出


def export_lines(
    session: Session,
    *,
    filters: LineFilters,
    sort_by: str = "posted_date",
    sort_order: Literal["asc", "desc"] = "desc",
    columns: Sequence[str] | None = None,
) -> tuple[bytes, int]:
    """按当前筛选和排序导出 Excel（只读）；超过 5 万行拒绝，请先缩小筛选（Rocky 2026-12-03）。
    columns = 页面选中的列键，只导这些列、按这个顺序；不给导出全部列（Rocky 2026-12-08）。"""
    statement = _line_query(filters)
    ordered = _ordered(statement.add_columns(ORDER_DATE), sort_by, sort_order)
    total = int(session.scalar(select(func.count()).select_from(statement.subquery())) or 0)
    if total > EXPORT_MAX_ROWS:
        raise OrderReviewError(
            422,
            ERR_EXPORT_TOO_LARGE,
            f"符合条件的有 {total} 行，超过 {EXPORT_MAX_ROWS} 行，请先缩小筛选再导出",
        )
    # 计数和读之间可能又有新行：读的时候再封顶一次，超出同样拒绝（审核 P3）
    rows = _export_rows(session, ordered.limit(EXPORT_MAX_ROWS + 1))
    content = write_xlsx("订单审核", export_columns(columns), _capped(rows))
    return content, total


def _capped(rows: Iterator[ExportRow]) -> Iterator[ExportRow]:
    for index, row in enumerate(rows):
        if index >= EXPORT_MAX_ROWS:
            raise OrderReviewError(
                422, ERR_EXPORT_TOO_LARGE, f"超过 {EXPORT_MAX_ROWS} 行，请先缩小筛选再导出"
            )
        yield row


def _export_rows(session: Session, ordered: Any) -> Iterator[ExportRow]:
    """流式读订单行：每批补店铺名、回款日、交易类型中文名、审核人名和最近一次审核动作。"""
    type_names = {t.code: t.name_zh or t.code for t in transaction_types(session)}
    shops: dict[str, str | None] = {}
    dates: dict[tuple[str, str], date] = {}
    result = session.execute(ordered.execution_options(yield_per=EXPORT_BATCH))
    for partition in result.partitions():
        pairs: list[tuple[SettlementOrderLine, SettlementOrderReview, date | None]] = [
            (line, review, order_date) for line, review, order_date in partition
        ]
        new_stores = {line.store_id for line, _, _ in pairs} - shops.keys()
        if new_stores:
            found = store_names(session, new_stores, source_account_ref=SOURCE_REF)
            shops.update({store: found.get(store) for store in new_stores})
        new_periods = {(line.store_id, line.period_key) for line, _, _ in pairs} - dates.keys()
        if new_periods:
            period = WalmartBillPeriod
            for store, key, report_date in session.execute(
                select(period.store_id, period.report_key, period.report_date).where(
                    period.source_account_ref == SOURCE_REF,
                    tuple_(period.store_id, period.report_key).in_(list(new_periods)),
                )
            ).all():
                dates[(store, key)] = report_date
        reviews = [review for _, review, _ in pairs]
        last = _last_actions(session, reviews)
        entries = _export_entries(session, [line for line, _, _ in pairs])
        names = _actor_names(
            session, reviews, last.values(), extra=(e.actor_id for e in entries.values())
        )
        for line, review, order_date in pairs:
            action = last.get(review.id)
            entry = entries.get(line.id)
            yield ExportRow(
                line=line,
                review=review,
                store_name=shops.get(line.store_id),
                report_date=dates.get((line.store_id, line.period_key)),
                type_names=[type_names.get(t, t) for t in line.transaction_types],
                order_date=order_date,
                first_name=names.get(review.first_reviewed_by or ""),
                final_name=names.get(review.final_reviewed_by or ""),
                last=None
                if action is None
                else LastAction(
                    stage=action.stage,
                    decision=action.decision,
                    comment=action.comment,
                    actor=names.get(action.actor_id) or action.actor_id,
                    acted_at=action.acted_at,
                ),
                entry_actor=None if entry is None else names.get(entry.actor_id) or entry.actor_id,
                entry_at=None if entry is None else entry.created_at,
            )
        # 只读导出：写完一批就移出会话，5 万行时内存只留当前这一批
        for obj in [*(line for line, _, _ in pairs), *reviews, *last.values(), *entries.values()]:
            if obj in session:
                session.expunge(obj)


def _export_entries(
    session: Session, lines: Sequence[SettlementOrderLine]
) -> dict[UUID, SettlementCostEntry]:
    """导出「成本录入人 / 时间」取哪条录入（PR-B §10-4）：当前生效的订单范围录入优先；没有就取这行
    套用的旧范围录入（cost_entry_ids）里最新的一条。"""
    _, chosen = _entry_states(session, lines)
    wanted = {
        line.id: [UUID(i) for i in line.cost_entry_ids or []]
        for line in lines
        if line.id not in chosen and line.cost_entry_ids
    }
    ids = sorted({i for found in wanted.values() for i in found})
    if ids:
        by_id = {
            e.id: e
            for e in session.scalars(
                select(SettlementCostEntry).where(SettlementCostEntry.id.in_(ids))
            ).all()
        }
        for line_id, found in wanted.items():
            candidates = [by_id[i] for i in found if i in by_id]
            if candidates:
                chosen[line_id] = max(candidates, key=lambda e: e.created_at)
    return chosen


def _zero(currency: str) -> Any:
    return money(Decimal("0"), currency)


def lookup(session: Session, *, kind: str, q: str, limit: int) -> LookupData:
    columns = {
        "item_id": SettlementOrderLine.item_id,
        "sku": SettlementOrderLine.sku,
        "msku": SettlementOrderLine.msku,
        "order_no": SettlementOrderLine.platform_order_no,
    }
    if kind not in columns:
        raise OrderReviewError(422, ERR_VALIDATION, "kind 只能是 item_id / sku / msku / order_no")
    limit = max(1, min(limit, LOOKUP_LIMIT))
    column = columns[kind]
    statement = (
        select(column)
        .where(
            SettlementOrderLine.source_account_ref == SOURCE_REF,
            SettlementOrderLine.is_current.is_(True),
            column.is_not(None),
        )
        .distinct()
        .order_by(column)
        .limit(limit + 1)
    )
    text = (q or "").strip()
    if text:
        statement = statement.where(column.ilike(f"%{text}%"))
    values = [v for v in session.scalars(statement).all() if v]
    return LookupData(kind=kind, items=values[:limit], truncated=len(values) > limit)


def transaction_types(session: Session) -> list[TransactionTypeRead]:
    """当前订单行里实际出现过的交易类型，附中文名；没翻译的 translated=false。"""
    # 与两个局部索引的分界保持一致。超长数组仍查原行，避免宽索引键阻断重算写入。
    line = SettlementOrderLine
    current = select(line.transaction_types).where(
        line.source_account_ref == SOURCE_REF, line.is_current.is_(True)
    )
    size = func.octet_length(cast(line.transaction_types, Text))
    limit = literal(768, literal_execute=True)
    # 短数组重复率高。沿 (来源, 数组) 索引每次只取严格大于上一组的首行，
    # 避免 PostgreSQL 14 对所有当前行回表并将宽数组排序落盘。
    small = current.where(size <= limit).order_by(line.transaction_types).limit(1)
    first = small.subquery()
    groups = select(first.c.transaction_types).cte("type_groups", recursive=True)
    following = (
        small.where(line.transaction_types > groups.c.transaction_types).correlate(groups).lateral()
    )
    groups = groups.union_all(
        select(following.c.transaction_types).select_from(groups).join(following, true())
    )
    # 长数组仍全量保留，展开后按原规则去重，跨组共享的类型只返回一次。
    arrays = select(groups.c.transaction_types).union_all(current.where(size > limit)).subquery()
    element = (
        func.jsonb_array_elements_text(arrays.c.transaction_types)
        .table_valued("value")
        .lateral("tx")
    )
    rows = session.execute(
        select(element.c.value).select_from(arrays).join(element, true()).distinct()
    ).scalars()
    out: list[TransactionTypeRead] = []
    # 只排序去重后的选项，避免数据库区域设置改变大小写及标点的顺序。
    for code in sorted(rows):
        parts = (str(code).split("|") + ["", "", ""])[:3]
        info = describe(*parts)
        out.append(
            TransactionTypeRead(
                code=str(code),
                name_zh=info.name_zh if info else None,
                name_en=english_name(*parts),
                category=info.category if info else "store",
                translated=info is not None,
            )
        )
    return out


# --------------------------------------------------------------------------- 录成本


def _affected_lines(
    session: Session, *, store_id: str, msku: str, scope_ref: str
) -> list[SettlementOrderLine]:
    """一条录入覆盖的当前版本订单行。订单范围（PR-B）：这家店这个客户订单号、计算规则会用这个
    MSKU 套用录入的行（全部段，不看段自己的范围）；发货单 / 出库单范围：某段的 MSKU + 范围对上。"""
    if scope_ref.startswith(ORDER_SCOPE_PREFIX):
        order_no = scope_ref[len(ORDER_SCOPE_PREFIX) :]
        return [
            line
            for line in session.scalars(
                select(SettlementOrderLine).where(
                    SettlementOrderLine.source_account_ref == SOURCE_REF,
                    SettlementOrderLine.store_id == store_id,
                    SettlementOrderLine.is_current.is_(True),
                    SettlementOrderLine.platform_order_no == order_no,
                )
            ).all()
            if msku in _line_entry_mskus(line)
        ]
    probe = [{"msku": msku, "scope_ref": scope_ref}]
    return list(
        session.scalars(
            select(SettlementOrderLine).where(
                SettlementOrderLine.source_account_ref == SOURCE_REF,
                SettlementOrderLine.store_id == store_id,
                SettlementOrderLine.is_current.is_(True),
                cast(SettlementOrderLine.cost_sources, JSONB).contains(probe),
            )
        ).all()
    )


# 录成本 / 批量录入 / 撤销后排进重算队列时记的原因
COST_ENTRY_REASON: Final = "cost_entry"


@dataclass(frozen=True)
class _Recalc:
    queued: int = 0
    # 排队时自动重算正暂停：要等恢复才算（页面提示据此改说法）
    paused: bool = False


def _recalc_lines(
    session: Session, lines: Iterable[SettlementOrderLine], *, reason: str
) -> _Recalc:
    """录成本 / 批量录入 / 撤销后：受影响的期只写进重算队列（马上可领），和录入同一事务提交，
    由后台任务一期一期算，不当场重算。

    生产 2026-12-09：一个发货单跨 5 期，当场重算超过网关 60 秒，页面报「操作失败」（实际已录上）。
    期按订单号跨期求（affected_periods，和同步路径同一函数）：后面期里冲回原行成本的退款行也一起
    重算；再并上这些行自己的期。调用方提交后调 _kick_queued。"""
    lines = list(lines)
    own = {(line.store_id, line.period_key) for line in lines}
    if not own:
        return _Recalc()
    keys = AffectedKeys()
    for line in lines:
        keys.add(line.store_id, orders=[line.platform_order_no])
    # affected_periods 按 (店铺, 订单号) 找，正常已含这些行自己的期；并上 own 是给订单号为空的行
    # 兜底，不是重复（审核 P3-3）
    pairs = own | set(affected_periods(session, source_account_ref=SOURCE_REF, keys=keys))
    queued = enqueue(
        session, source_account_ref=SOURCE_REF, pairs=pairs, reason=reason, due_now=True
    )
    return _Recalc(queued=queued, paused=is_paused(session))


def _kick_queued(recalc: _Recalc, *, reason: str) -> None:
    """提交之后踢一次任务；踢失败队列行已提交，sweep 最迟 10 分钟补上。暂停期间任务不领，
    恢复后接着算。"""
    if recalc.queued:
        from app.modules.settlement_profit.tasks import kick_order_review_recalc

        kick_order_review_recalc(reason=reason)


def entry_read(entry: SettlementCostEntry) -> CostEntryRead:
    return CostEntryRead(
        id=entry.id,
        store_id=entry.store_id,
        msku=entry.msku,
        scope_ref=entry.scope_ref,
        shipping_list_code=entry.shipping_list_code,
        outbound_order_no=entry.outbound_order_no,
        platform_order_no=entry.platform_order_no,
        entry_kind=entry.entry_kind,
        purchase_cny=None if entry.purchase_cny is None else f"{entry.purchase_cny:.4f}",
        head_cny=None if entry.head_cny is None else f"{entry.head_cny:.4f}",
        last_leg_cny=None if entry.last_leg_cny is None else f"{entry.last_leg_cny:.4f}",
        reason=entry.reason,
        status=entry.status,
        version=entry.version,
        actor_id=entry.actor_id,
        created_at=entry.created_at,
    )


def create_cost_entry(
    session: Session,
    payload: CostEntryCreate,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
    idempotency_key: str | None,
) -> CostEntryResult:
    key = (idempotency_key or "").strip() or None
    # 先补默认原因再比对重放：不填原因的重试和第一次记的是同一个原因
    payload = _with_default_reason(payload)
    replay = _replay_cost_entry(session, key, payload)
    if replay is not None:
        return replay
    try:
        entry, lines = _prepare_cost_entry(
            session, payload, actor=actor, actor_role=actor_role, request_id=request_id, key=key
        )
    except OrderReviewError as exc:
        # 只有写库撞唯一索引（flush 失败）才要回滚，和第三批之前一样；
        # 校验不过时什么都没写，不回滚，免得把同一事务里调用方之前的改动一起撤掉
        if isinstance(exc.__cause__, IntegrityError):
            session.rollback()
        raise
    recalc = _recalc_lines(session, lines, reason=COST_ENTRY_REASON)
    session.commit()
    _kick_queued(recalc, reason=COST_ENTRY_REASON)
    return CostEntryResult(
        entry=entry_read(entry),
        affected_lines=len(lines),
        # 录成本后不再当场重算（只入队），这个字段恒为 0，留着兼容旧页面
        recalculated_periods=0,
        queued_periods=recalc.queued,
        queued_until_resume=recalc.paused,
    )


def _with_default_reason(payload: CostEntryCreate) -> CostEntryCreate:
    """修正没填原因：记「人工修正（未填原因）」（Rocky 2026-12-08：原因一律不必填）。"""
    if payload.entry_kind == "override" and not (payload.reason or "").strip():
        return payload.model_copy(update={"reason": DEFAULT_OVERRIDE_REASON})
    return payload


def _replay_cost_entry(
    session: Session, key: str | None, payload: CostEntryCreate
) -> CostEntryResult | None:
    """同一请求编号重放：内容和上次录的一样才原样返回；不一样报 409（#399 复审），
    不能拿上次的结果冒充这次录成功。单条和批量共用。"""
    if not key:
        return None
    existing = session.scalars(
        select(SettlementCostEntry).where(SettlementCostEntry.idempotency_key == key)
    ).one_or_none()
    if existing is None:
        return None
    if not _same_content(existing, payload):
        raise OrderReviewError(
            409,
            ERR_IDEMPOTENCY_REUSED,
            "这个请求编号上次录的内容（范围、价格或原因）和这次不一样，请重新提交（会换新编号）",
        )
    return CostEntryResult(
        entry=entry_read(existing), affected_lines=0, recalculated_periods=0, replayed=True
    )


def _prepare_cost_entry(
    session: Session,
    payload: CostEntryCreate,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
    key: str | None,
    persist: bool = True,
    require_lines: bool = False,
) -> tuple[SettlementCostEntry, list[SettlementOrderLine]]:
    """校验 + 建一条录入并 flush（不 commit、不重算、不回滚）；persist=False 只校验不写。

    校验顺序：范围合法 →（修正没填原因补默认原因）→ 至少一项成本 → 范围没有未撤销的录入
    →（批量 / 导入）范围有订单行用到 → 所在月没结账。任何一条不过就抛 OrderReviewError，
    由调用方决定回滚到哪（单条回滚整个事务，批量只回滚本条的保存点）。
    """
    try:
        scope_ref = payload.scope.scope_ref()
    except ValueError as exc:
        raise OrderReviewError(422, ERR_VALIDATION, "录入范围要给发货单号或出库单号") from exc
    payload = _with_default_reason(payload)
    if payload.purchase_cny is None and payload.head_cny is None and payload.last_leg_cny is None:
        raise OrderReviewError(422, ERR_VALIDATION, "至少录一项成本")
    if payload.scope.platform_order_no:
        return _prepare_order_entry(
            session,
            payload,
            actor=actor,
            actor_role=actor_role,
            request_id=request_id,
            key=key,
            persist=persist,
            require_lines=require_lines,
        )
    active = session.scalars(
        select(SettlementCostEntry).where(
            SettlementCostEntry.store_id == payload.store_id,
            SettlementCostEntry.msku == payload.scope.msku,
            SettlementCostEntry.scope_ref == scope_ref,
            SettlementCostEntry.status != "revoked",
        )
    ).one_or_none()
    if active is not None:
        raise OrderReviewError(409, ERR_ENTRY_EXISTS, "这个范围已有未撤销的录入，先撤销再录")
    lines = _affected_lines(
        session, store_id=payload.store_id, msku=payload.scope.msku, scope_ref=scope_ref
    )
    if require_lines and not lines:
        raise OrderReviewError(
            404, ERR_SCOPE_UNUSED, "没有订单行用到这个范围，请核对店铺、MSKU 和单号"
        )
    for line in lines:
        if month_is_closed(session, store_id=line.store_id, bill_month=line.bill_month):
            raise OrderReviewError(409, ERR_MONTH_CLOSED, "该月已结账，先解锁")
    prefilled: dict[str, Any] = {}
    for line in lines:
        for source in line.cost_sources:
            if source.get("scope_ref") == scope_ref and source.get("msku") == payload.scope.msku:
                prefilled = {
                    k: source.get(k)
                    for k in ("purchase_cny", "head_cny", "last_leg_cny", "prefill", "kind")
                }
                break
        if prefilled:
            break
    entry = SettlementCostEntry(
        id=uuid4(),
        store_id=payload.store_id,
        msku=payload.scope.msku,
        shipping_list_code=payload.scope.shipping_list_code,
        outbound_order_no=payload.scope.outbound_order_no,
        platform_order_no=payload.scope.platform_order_no,
        scope_ref=scope_ref,
        purchase_cny=payload.purchase_cny,
        head_cny=payload.head_cny,
        last_leg_cny=payload.last_leg_cny,
        entry_kind=payload.entry_kind,
        reason=(payload.reason or "").strip() or None,
        prefilled=prefilled,
        status="pending_first",
        idempotency_key=key,
        actor_id=actor,
        actor_role=actor_role,
        request_id=request_id,
    )
    if not persist:
        return entry, lines
    session.add(entry)
    try:
        session.flush()
    except IntegrityError as exc:
        # 两个请求同时通过了上面的检查：撞部分唯一索引的那个转成 409（#373 复审 P3-7）
        raise OrderReviewError(
            409, ERR_ENTRY_EXISTS, "这个范围已有未撤销的录入，先撤销再录"
        ) from exc
    return entry, lines


# --------------------------------------------------------------------------- 成本格直接录入（PR-B）

# 成本格一项 → 录入表 / 订单行的列
CELL_FIELDS: Final = {"purchase": "purchase_cny", "head": "head_cny", "last_leg": "last_leg_cny"}
# 被成本格新录入替换掉的旧录入，撤销原因记这个
REPLACED_REASON: Final = "被新录入替换"
# 这几个原因挂着就不能审（PR-B §2）：成本为 0 / 没有成本 / 固定值待录
COST_GATE_REASONS: Final = frozenset(
    {"cost_zero", "cost_missing", "fixed_value_manual", "refund_original_missing"}
)
# 一行全部段的 MSKU 不止一个：一条订单录入盖不全，成本格不支持（生产没见过，兜底）
ERR_MULTI_MSKU: Final = "MULTI_MSKU"


def _amount_or_none(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.4f}"


def _line_entry_mskus(line: SettlementOrderLine) -> set[str]:
    """计算规则套用订单录入时按哪个 MSKU 查（rules._sale_cost：段的 MSKU，段没有就用行的 MSKU、
    再没有用第一个有 MSKU 的段）。单格录入按同一规则取，保证录进去的那条一定被套用。"""
    sources = [s for s in line.cost_sources or [] if isinstance(s, dict)]
    fallback = line.msku or next((s.get("msku") for s in sources if s.get("msku")), None)
    if not sources:
        return {line.msku} if line.msku else set()
    return {m for m in (s.get("msku") or fallback for s in sources) if m}


def _only_cancelled(line: SettlementOrderLine) -> bool:
    """同期卖出又取消：成本段只有 cancelled_refund（规则早退，录入永远套不上）。"""
    kinds = {s.get("kind") for s in line.cost_sources or [] if isinstance(s, dict)}
    return kinds == {"cancelled_refund"}


def _order_scope(line: SettlementOrderLine) -> str:
    return f"{ORDER_SCOPE_PREFIX}{line.platform_order_no}"


def _line_scopes(line: SettlementOrderLine) -> set[str]:
    """这一行会套用的录入范围：订单范围 + 各段自己的发货单 / 出库单范围。"""
    scopes = {_order_scope(line)}
    scopes.update(
        s["scope_ref"]
        for s in line.cost_sources or []
        if isinstance(s, dict) and s.get("scope_ref")
    )
    return scopes


def _entries_touching(
    session: Session, lines: Sequence[SettlementOrderLine]
) -> list[SettlementCostEntry]:
    """页内这些行可能套用的录入（含已撤销的），按 (店铺, 范围) 一次查，之后在内存里按 MSKU 对。"""
    pairs = sorted({(line.store_id, scope) for line in lines for scope in _line_scopes(line)})
    if not pairs:
        return []
    return list(
        session.scalars(
            select(SettlementCostEntry).where(
                tuple_(SettlementCostEntry.store_id, SettlementCostEntry.scope_ref).in_(pairs)
            )
        ).all()
    )


def _touches(entry: SettlementCostEntry, line: SettlementOrderLine) -> bool:
    return (
        entry.store_id == line.store_id
        and entry.scope_ref in _line_scopes(line)
        and entry.msku in _line_entry_mskus(line)
    )


def _entry_states(
    session: Session,
    lines: Sequence[SettlementOrderLine],
    reviews: Iterable[SettlementOrderReview] = (),
) -> tuple[set[UUID], dict[UUID, SettlementCostEntry]]:
    """行级两件事（PR-B §2、§4）：
    - pending_entry：有晚于这行最近一次重算的录入或撤销（录了 / 撤了还没按它重算）→ 不能审；
    - 当前生效的订单范围录入（成本格「录」标记）。

    「最近一次重算」= 审核行 calculated_at（每轮重算都写，内容没变、没出新版本也写；审核AI
    P1-1），为空（补齐前）回落到订单行 created_at。时间都是数据库 now()（各自事务开始时刻）：
    录入事务比重算事务开始得晚 → 重算可能没看到它。录入事务开始得早、提交得晚的少见情况这里看不出，
    但录入时已把这一期入队（排队时间取执行时刻），期级「重算中」会标出来，下一轮重算补上。"""
    calculated = {
        (r.store_id, r.period_key, r.line_key): r.calculated_at
        for r in reviews
        if r.calculated_at is not None
    }
    entries = _entries_touching(session, lines)
    pending: set[UUID] = set()
    active: dict[UUID, SettlementCostEntry] = {}
    for line in lines:
        anchor = calculated.get((line.store_id, line.period_key, line.line_key), line.created_at)
        for entry in entries:
            if not _touches(entry, line):
                continue
            if entry.created_at > anchor or (
                entry.revoked_at is not None and entry.revoked_at > anchor
            ):
                pending.add(line.id)
            if entry.status != "revoked" and entry.scope_ref == _order_scope(line):
                active[line.id] = entry
    return pending, active


def cell_entry_read(
    entry: SettlementCostEntry, names: dict[str, str | None] | None = None
) -> CellEntryRead:
    prefilled = entry.prefilled or {}
    before = raw if isinstance(raw := prefilled.get("before"), dict) else {}
    return CellEntryRead(
        id=entry.id,
        purchase_cny=_amount_or_none(entry.purchase_cny),
        head_cny=_amount_or_none(entry.head_cny),
        last_leg_cny=_amount_or_none(entry.last_leg_cny),
        actor_id=entry.actor_id,
        actor_name=(names or {}).get(entry.actor_id),
        created_at=entry.created_at,
        field=prefilled.get("field") if isinstance(prefilled.get("field"), str) else None,
        before={k: v if isinstance(v, str) else None for k, v in before.items()},
    )


def set_line_cost(
    session: Session,
    line_key: str,
    payload: LineCostUpdate,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
    idempotency_key: str,
) -> LineCostResult:
    """成本格直接录入（PR-B §3-1）：改一行的采购价 / 头程 / 尾程中的一项。

    一个事务：校验 → 按 (店铺, MSKU, 订单范围) 拿事务级咨询锁 → FOR UPDATE 当前生效的订单录入，
    和 expected_entry_id 比 → 旧录入置撤销（「被新录入替换」）→ 新录入 = 旧录入三项 + 这次改的一项
    （没有旧录入时只写这一项，其余为空 = 回落到来源值）→ 审核行直接置待审、加 manual_entry、
    版本 +1 → 受影响的期入队（不当场重算）→ 提交后踢任务。
    审核历史：每次修改是一条录入（操作人、时间、改前三项 before、替换了哪条 replaces_entry_id），
    按范围查录入即历史；不另写审核动作（审核动作表只记初审 / 终审 / 退回 / 撤销）。"""
    key = idempotency_key.strip()
    column_name = CELL_FIELDS[payload.field]
    line = session.scalars(
        select(SettlementOrderLine).where(
            SettlementOrderLine.source_account_ref == SOURCE_REF,
            SettlementOrderLine.line_key == line_key,
            SettlementOrderLine.is_current.is_(True),
        )
    ).one_or_none()
    if line is None:
        raise OrderReviewError(404, ERR_NOT_FOUND, "没有这一行（可能已重算出新版本，请刷新）")
    # 退款行按原订单冲回、同期卖出又取消的行确认无成本：订单录入套不到它们身上，和页面口径一致
    # 直接拒绝（审核AI P3-1），免得建一条套到原销售行上的录入
    if not _takes_entry(line):
        raise OrderReviewError(
            422, ERR_VALIDATION, "退款 / 取消的行不用录成本，要改请改原订单的销售行"
        )
    mskus = _line_entry_mskus(line)
    if not mskus:
        raise OrderReviewError(422, ERR_MSKU_MISSING, "这一行没有 MSKU，先补 Listing 映射")
    if len(mskus) > 1:
        raise OrderReviewError(422, ERR_MULTI_MSKU, "这一行有多个 MSKU，不能在成本格里录")
    if not line.platform_order_no:
        raise OrderReviewError(422, ERR_VALIDATION, "这一行没有客户订单号，不能按订单录")
    (msku,) = mskus
    scope_ref = _order_scope(line)
    replay = _replay_line_cost(session, key, line, msku, scope_ref, payload)
    if replay is not None:
        return replay
    if payload.field == "last_leg" and line.fulfillment_type != "seller":
        raise OrderReviewError(422, ERR_VALIDATION, "尾程只有自发货的行能录")
    # 锁顺序统一「咨询锁 → 审核行 → 录入行」，和批量 / 导入一致，交叉也不死锁（审核AI P2-1）
    _lock_entry_scope(session, line.store_id, msku, scope_ref)
    # 和批量 / 导入同一套保护（Rocky 2026-12-11）：一条订单录入影响这一单用这个 MSKU 的全部行，
    # 含其他期冲回原行成本的退款行——任一行已审核或所在月已结账都不能改
    affected = _affected_lines(session, store_id=line.store_id, msku=msku, scope_ref=scope_ref)
    if line.id not in {a.id for a in affected}:
        affected.append(line)
    reviews = _order_entry_guard(session, affected)
    review = next(
        (
            r
            for r in reviews
            if (r.store_id, r.period_key, r.line_key)
            == (line.store_id, line.period_key, line.line_key)
        ),
        None,
    )
    if review is None:
        raise OrderReviewError(404, ERR_NOT_FOUND, "没有这一行的审核记录，请刷新")
    if LINE_NOT_IN_BILL in (review.reasons or []):
        raise OrderReviewError(409, ERR_LINE_NOT_IN_BILL, "这一行已不在账单里，不能再改")
    active = session.scalars(
        select(SettlementCostEntry)
        .where(
            SettlementCostEntry.store_id == line.store_id,
            SettlementCostEntry.msku == msku,
            SettlementCostEntry.scope_ref == scope_ref,
            SettlementCostEntry.status != "revoked",
        )
        .with_for_update()
    ).one_or_none()
    if (active.id if active is not None else None) != payload.expected_entry_id:
        raise OrderReviewError(409, ERR_STALE_ENTRY, "这一格已被别人改过，请刷新后再改")
    values = {
        name: (getattr(active, name) if active is not None else None)
        for name in CELL_FIELDS.values()
    }
    values[column_name] = payload.value
    now = utc_now()
    if active is not None:
        active.status = "revoked"
        active.revoked_by = actor
        # 数据库时钟：和订单行 created_at 比「改了还没重算」（pending_entry）
        active.revoked_at = func.now()
        active.revoke_reason = REPLACED_REASON
        active.version += 1
    entry = SettlementCostEntry(
        id=uuid4(),
        store_id=line.store_id,
        msku=msku,
        platform_order_no=line.platform_order_no,
        scope_ref=scope_ref,
        entry_kind="override",
        reason=DEFAULT_OVERRIDE_REASON,
        prefilled={
            "field": payload.field,
            "before": {name: _amount_or_none(getattr(line, name)) for name in CELL_FIELDS.values()},
        },
        status="pending_first",
        idempotency_key=key,
        replaces_entry_id=active.id if active is not None else None,
        actor_id=actor,
        actor_role=actor_role,
        request_id=request_id,
        **values,
    )
    try:
        # 先落旧录入的撤销，再插新录入（「同一范围只一条未撤销」是部分唯一索引）
        session.flush()
        session.add(entry)
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise OrderReviewError(409, ERR_STALE_ENTRY, "这一格刚被别人改过，请刷新后再改") from exc
    # 录入保存的同一事务里，受影响的审核行直接置待审（不等重算）：自动通过的行不会被勾进批量终审
    _mark_entry_pending(reviews, now, affected)
    recalc = _recalc_lines(session, affected, reason=COST_ENTRY_REASON)
    session.flush()
    data = LineCostResult(
        entry=cell_entry_read(entry),
        review_status=review.review_status,
        version=review.version,
        queued_periods=recalc.queued,
        queued_until_resume=recalc.paused,
    )
    session.commit()
    _kick_queued(recalc, reason=COST_ENTRY_REASON)
    return data


def line_cost_history(session: Session, line_key: str) -> CostHistoryData:
    """这一行的完整成本修改历史（Rocky 2026-12-11）：会套到这一行的录入——订单范围和旧的发货单 /
    出库单范围——全部列出（含被新录入替换、被撤销的），新的在前。不另建日志表：一条录入就是一次修改，
    replaces_entry_id 串起前后两次，prefilled.before 是改之前格子里的值。"""
    line = session.scalars(
        select(SettlementOrderLine).where(
            SettlementOrderLine.source_account_ref == SOURCE_REF,
            SettlementOrderLine.line_key == line_key,
            SettlementOrderLine.is_current.is_(True),
        )
    ).one_or_none()
    if line is None:
        raise OrderReviewError(404, ERR_NOT_FOUND, "没有这一行（可能已重算出新版本，请刷新）")
    touching = [e for e in _entries_touching(session, [line]) if _touches(e, line)]
    # 新的在前；同一时刻录的（同一事务、或时钟相同）按替换链的深度排：替换了几次就排多前
    # （审核AI P3-1：A→B→C 三连改时只分「被替换 / 没被替换」两档，A、B 先后不定）
    by_id = {e.id: e for e in touching}

    def depth(entry: SettlementCostEntry) -> int:
        hops, seen = 0, {entry.id}
        while entry.replaces_entry_id in by_id and entry.replaces_entry_id not in seen:
            entry = by_id[entry.replaces_entry_id]
            seen.add(entry.id)
            hops += 1
        return hops

    entries = sorted(touching, key=lambda e: (e.created_at, depth(e)), reverse=True)
    names = _actor_names(
        session,
        [],
        [],
        extra=[x for e in entries for x in (e.actor_id, e.revoked_by) if x],
    )
    items = []
    for entry in entries:
        prefilled = entry.prefilled or {}
        before = raw if isinstance(raw := prefilled.get("before"), dict) else {}
        items.append(
            CostHistoryItem(
                id=entry.id,
                scope_ref=entry.scope_ref,
                scope_kind=entry.scope_ref.split(":", 1)[0],
                purchase_cny=_amount_or_none(entry.purchase_cny),
                head_cny=_amount_or_none(entry.head_cny),
                last_leg_cny=_amount_or_none(entry.last_leg_cny),
                field=prefilled.get("field") if isinstance(prefilled.get("field"), str) else None,
                before={k: v if isinstance(v, str) else None for k, v in before.items()},
                reason=entry.reason,
                status=entry.status,
                actor_id=entry.actor_id,
                actor_name=names.get(entry.actor_id),
                created_at=entry.created_at,
                replaces_entry_id=entry.replaces_entry_id,
                revoked_by=entry.revoked_by,
                revoked_by_name=names.get(entry.revoked_by or ""),
                revoked_at=entry.revoked_at,
                revoke_reason=entry.revoke_reason,
            )
        )
    return CostHistoryData(items=items)


def _lock_entry_scope(session: Session, store_id: str, msku: str, scope_ref: str) -> None:
    """按 (店铺, MSKU, 范围) 拿事务级咨询锁：没有旧录入可 FOR UPDATE 时，两个请求也排队。"""
    digest = hashlib.sha256(f"order-review-entry|{store_id}|{msku}|{scope_ref}".encode()).digest()
    session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": int.from_bytes(digest[:8], "big", signed=True)},
    )


def _replay_line_cost(
    session: Session,
    key: str,
    line: SettlementOrderLine,
    msku: str,
    scope_ref: str,
    payload: LineCostUpdate,
) -> LineCostResult | None:
    """同一个请求编号重放：同一行、同一项、同一个值、同一个 expected_entry_id → 原样返回；
    不一样 → 409。"""
    existing = session.scalars(
        select(SettlementCostEntry).where(SettlementCostEntry.idempotency_key == key)
    ).one_or_none()
    if existing is None:
        return None
    same = (
        existing.store_id == line.store_id
        and existing.msku == msku
        and existing.scope_ref == scope_ref
        and (existing.prefilled or {}).get("field") == payload.field
        and getattr(existing, CELL_FIELDS[payload.field]) == payload.value
        and existing.replaces_entry_id == payload.expected_entry_id
    )
    if not same:
        raise OrderReviewError(
            409, ERR_IDEMPOTENCY_REUSED, "这个请求编号上次改的内容和这次不一样，请重新提交"
        )
    review = session.scalars(
        select(SettlementOrderReview).where(
            SettlementOrderReview.store_id == line.store_id,
            SettlementOrderReview.period_key == line.period_key,
            SettlementOrderReview.line_key == line.line_key,
            SettlementOrderReview.row_kind == "order",
        )
    ).one_or_none()
    return LineCostResult(
        entry=cell_entry_read(existing),
        review_status=review.review_status if review is not None else "",
        version=review.version if review is not None else 0,
        replayed=True,
    )


def resolve_order_no(session: Session, store_id: str, number: str) -> str:
    """订单范围录入的单号：客户订单号原样；给的是采购订单号（沃尔玛 PO）就按当前版本订单行换成
    同店的客户订单号（PR-B §3-2：导入模板两种号都收）。对不上任何行原样返回（由调用方报
    SCOPE_UNUSED）；一个采购订单号对上多个客户订单号 → 422。"""
    found = set(
        session.scalars(
            select(SettlementOrderLine.platform_order_no)
            .where(
                SettlementOrderLine.source_account_ref == SOURCE_REF,
                SettlementOrderLine.store_id == store_id,
                SettlementOrderLine.is_current.is_(True),
                or_(
                    SettlementOrderLine.platform_order_no == number,
                    SettlementOrderLine.purchase_order_no == number,
                ),
            )
            .distinct()
        ).all()
    )
    if number in found or not found:
        return number
    if len(found) > 1:
        raise OrderReviewError(
            422, ERR_VALIDATION, "这个采购订单号对应多个客户订单号，请改填客户订单号"
        )
    return found.pop()


def _prepare_order_entry(
    session: Session,
    payload: CostEntryCreate,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
    key: str | None,
    persist: bool,
    require_lines: bool,
) -> tuple[SettlementCostEntry, list[SettlementOrderLine]]:
    """订单范围录入（PR-B §3-2，批量 / 导入 / 旧的单条录入共用）：店铺 + MSKU + order:客户订单号。

    和成本格同一语义：已有生效的订单录入 → 替换（旧录入撤销「被新录入替换」，新录入 = 旧录入
    三项再用这次给了值的项覆盖），不再 409；这一单有初审 / 终审通过的行 → 409 REVIEWED_LOCKED；
    受影响行的审核行当场置待审、加 manual_entry。persist=False 只校验（导入预览），不锁不写。"""
    submitted = payload.scope.platform_order_no or ""
    order_no = resolve_order_no(session, payload.store_id, submitted)
    msku = payload.scope.msku
    scope_ref = f"{ORDER_SCOPE_PREFIX}{order_no}"
    lines = _affected_lines(session, store_id=payload.store_id, msku=msku, scope_ref=scope_ref)
    if require_lines and not lines:
        raise OrderReviewError(
            404, ERR_SCOPE_UNUSED, "没有订单行用到这个范围，请核对店铺、MSKU 和订单号"
        )
    if lines and not any(_takes_entry(line) for line in lines):
        raise OrderReviewError(
            422, ERR_VALIDATION, "这一单只有退款 / 取消的行，不用录成本（改原订单的销售行）"
        )
    if persist:
        # 锁顺序「咨询锁 → 审核行 → 录入行」，和成本格一致（审核AI P2-1）
        _lock_entry_scope(session, payload.store_id, msku, scope_ref)
    reviews = _order_entry_guard(session, lines)
    statement = select(SettlementCostEntry).where(
        SettlementCostEntry.store_id == payload.store_id,
        SettlementCostEntry.msku == msku,
        SettlementCostEntry.scope_ref == scope_ref,
        SettlementCostEntry.status != "revoked",
    )
    active = session.scalars(statement.with_for_update() if persist else statement).one_or_none()
    values = {
        name: (getattr(active, name) if active is not None else None)
        for name in CELL_FIELDS.values()
    }
    for name in CELL_FIELDS.values():
        if getattr(payload, name) is not None:
            values[name] = getattr(payload, name)
    entry = SettlementCostEntry(
        id=uuid4(),
        store_id=payload.store_id,
        msku=msku,
        platform_order_no=order_no,
        scope_ref=scope_ref,
        entry_kind=payload.entry_kind,
        reason=(payload.reason or "").strip() or None,
        prefilled={
            "submitted_order_no": submitted,
            "before": {
                name: _amount_or_none(getattr(lines[0], name)) if lines else None
                for name in CELL_FIELDS.values()
            },
        },
        status="pending_first",
        idempotency_key=key,
        replaces_entry_id=active.id if active is not None else None,
        actor_id=actor,
        actor_role=actor_role,
        request_id=request_id,
        **values,
    )
    if not persist:
        return entry, lines
    if active is not None:
        active.status = "revoked"
        active.revoked_by = actor
        active.revoked_at = func.now()
        active.revoke_reason = REPLACED_REASON
        active.version += 1
    try:
        session.flush()
        session.add(entry)
        session.flush()
    except IntegrityError as exc:
        raise OrderReviewError(409, ERR_ENTRY_EXISTS, "这一单刚被别人录过，请刷新后再录") from exc
    _mark_entry_pending(reviews, utc_now(), lines)
    return entry, lines


def _takes_entry(line: SettlementOrderLine) -> bool:
    """订单录入会套到这一行上：销售 / MCF 行。退款行按原行冲回、同期卖出又取消的行无成本，
    都套不上。"""
    return line.line_kind != "refund" and not _only_cancelled(line)


def _order_entry_guard(
    session: Session, lines: Sequence[SettlementOrderLine]
) -> list[SettlementOrderReview]:
    """成本格、单条、批量 / 导入共用的保护（Rocky 2026-12-11：两个入口必须同一规则）。

    一条订单录入影响这一单用这个 MSKU 的全部行，含其他期冲回原行成本的退款行：任一行所在月已结账 →
    MONTH_CLOSED；任一行已初审 / 终审 → REVIEWED_LOCKED（先退回再改）。返回锁住的审核行。"""
    for line in lines:
        if month_is_closed(session, store_id=line.store_id, bill_month=line.bill_month):
            raise OrderReviewError(
                409,
                ERR_MONTH_CLOSED,
                f"这一单有行在已结账的 {line.bill_month:%Y-%m}（含其他期的退款行），先解锁",
            )
    reviews = _order_reviews(session, lines)
    locked = [r for r in reviews if r.review_status in {"first_passed", "final_passed"}]
    if locked:
        raise OrderReviewError(
            409,
            ERR_REVIEWED_LOCKED,
            f"这一单有 {len(locked)} 行已审核（含其他期的退款行），先退回再改",
        )
    return reviews


def _mark_entry_pending(
    reviews: Iterable[SettlementOrderReview],
    now: datetime,
    lines: Iterable[SettlementOrderLine],
) -> None:
    """受影响的审核行置待审（重算前不能按旧成本终审）。只有录入会套上的行加「人工录成本，待审」；
    同单的退款 / 取消行只置待审，不加这个原因（审核AI P3-2：免得以为退款行被录了成本），
    重算后按计算结果回到原来的状态和原因。"""
    takes = {
        (line.store_id, line.period_key, line.line_key) for line in lines if _takes_entry(line)
    }
    for review in reviews:
        review.review_status = "pending"
        key = (review.store_id, review.period_key, review.line_key)
        if key in takes and "manual_entry" not in (review.reasons or []):
            review.reasons = [*(review.reasons or []), "manual_entry"]
        review.version += 1
        review.updated_at = now


def _order_reviews(
    session: Session, lines: Sequence[SettlementOrderLine]
) -> list[SettlementOrderReview]:
    keys = sorted({(line.store_id, line.period_key, line.line_key) for line in lines})
    if not keys:
        return []
    review = SettlementOrderReview
    return list(
        session.scalars(
            select(review)
            .where(
                review.row_kind == "order",
                tuple_(review.store_id, review.period_key, review.line_key).in_(keys),
            )
            .with_for_update()
        ).all()
    )


# --------------------------------------------------------------------------- 批量 / 导入录成本


def _batch_prefix(batch_key: str) -> str:
    """同一个批次请求编号下所有条目键的共同前缀。"""
    return f"batch:{hashlib.sha256(batch_key.encode('utf-8')).hexdigest()[:32]}:"


def _amount_text(value: Decimal | None) -> str | None:
    """金额按数值写进签名：29 和 29.0000 写法一样。"""
    return None if value is None else str(value.normalize())


def _batch_signature(items: Sequence[CostEntryBatchItem], reason: str) -> str:
    """整批内容签名（#399 复审第 2 项）：每条的店铺、MSKU、范围（带单据类型）、三项成本、
    实际用的原因，按提交顺序；同一个批次请求编号，签名变了就是内容变了。"""
    rows = [
        {
            "store_id": item.store_id,
            "msku": item.scope.msku,
            "scope_ref": _scope_ref_or_none(item.scope) or f"i{index}",
            "purchase_cny": _amount_text(item.purchase_cny),
            "head_cny": _amount_text(item.head_cny),
            "last_leg_cny": _amount_text(item.last_leg_cny),
            "reason": (item.reason or "").strip() or reason,
        }
        for index, item in enumerate(items)
    ]
    body = json.dumps(rows, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:32]


def _batch_item_key(batch_key: str, item: CostEntryBatchItem, index: int, signature: str) -> str:
    """每条录入自己的幂等键：批次编号摘要 + 整批签名 + 内容摘要（店铺 / MSKU / 范围）；
    录入表该列唯一，长 88 ≤ 128。范围写法不合法的条没法算内容，用序号占位，它过不了校验、不落库。
    """
    scope_ref = _scope_ref_or_none(item.scope)
    if scope_ref is None:
        return f"{_batch_prefix(batch_key)}{signature}:i{index}"
    content = hashlib.sha256(f"{item.store_id}|{item.scope.msku}|{scope_ref}".encode()).hexdigest()[
        :16
    ]
    return f"{_batch_prefix(batch_key)}{signature}:{content}"


def create_cost_entries(
    session: Session,
    payload: CostEntryBatchRequest,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
    idempotency_key: str,
) -> CostEntryBatchResult:
    """批量 / 导入录成本（订单审核第三批，Rocky 2026-12-06）：每条各自校验、各自成败。

    - 一律按「修正」处理；原因可不填，整批和这条都没填记「人工修正（未填原因）」
      （Rocky 2026-12-08）；一条失败不影响其他条；
    - dry_run=True 只校验不写（导入预览），把每条的结果和影响行数返回；
    - 幂等：每条用「批次编号摘要 + 整批签名 + 内容摘要」做自己的键；同一个批次编号整批原样重发，
      已成功的条原样返回 replayed、上次失败的照常再试；整批内容有任何变化（店铺、MSKU、范围、
      金额、原因、条数）整批 409、一条都不写（#399 复审第 2 项）；
    - 受影响的期在最后合并重算一次；全部处理完一次 commit。
    """
    batch_key = idempotency_key.strip()
    if not batch_key:
        raise OrderReviewError(422, ERR_VALIDATION, "批量录入必须带请求编号")
    if payload.entry_kind != "override":
        raise OrderReviewError(422, ERR_VALIDATION, "批量 / 导入录入一律按修正处理")
    reason = (payload.reason or "").strip() or DEFAULT_OVERRIDE_REASON
    signature = _batch_signature(payload.items, reason)
    if not payload.dry_run:
        # 这个批次编号以前录成功过、但签名不同：内容变了，整批拒收（预览每次新编号，不查）
        prefix = _batch_prefix(batch_key)
        used = session.scalars(
            select(SettlementCostEntry.idempotency_key)
            .where(SettlementCostEntry.idempotency_key.startswith(prefix, autoescape=True))
            .limit(1)
        ).first()
        if used is not None and not used.startswith(f"{prefix}{signature}:"):
            raise OrderReviewError(
                409,
                ERR_IDEMPOTENCY_REUSED,
                "这个批次请求编号上次提交的内容和这次不一样，请重新提交（会换新编号）",
            )
    items: list[CostEntryBatchItemResult] = []
    touched: list[SettlementOrderLine] = []
    seen: set[str] = set()
    # 订单范围（PR-B）：采购订单号先换成客户订单号；同一批里同一单同一 MSKU 只留第一条
    resolved = _resolved_order_scopes(session, payload.items)
    if not payload.dry_run:
        # 锁顺序（PRP §3-2，审核 P2-5）：按 (店铺, MSKU, 范围) 排好一次拿齐，两个批量交叉也不死锁
        for store_id, msku, order_scope in sorted(set(resolved.values())):
            _lock_entry_scope(session, store_id, msku, order_scope)
    seen_orders: set[tuple[str, str, str]] = set()
    for index, item in enumerate(payload.items):
        key = _batch_item_key(batch_key, item, index, signature)
        scope_ref = _scope_ref_or_none(item.scope)
        order_key = resolved.get(index)
        if order_key is not None and order_key in seen_orders:
            items.append(
                CostEntryBatchItemResult(
                    index=index,
                    ok=False,
                    error_code=ERR_ENTRY_EXISTS,
                    message="同一批里这一单这个 MSKU 已经有一条，去掉重复的再提交",
                    scope_ref=order_key[2],
                )
            )
            continue
        if order_key is not None:
            seen_orders.add(order_key)
        # 同一批里同一范围出现两次：第二条直接报已存在，预览和提交看到的一样（#397 审核 P3-2）
        if key in seen:
            items.append(
                CostEntryBatchItemResult(
                    index=index,
                    ok=False,
                    error_code=ERR_ENTRY_EXISTS,
                    message="同一批里这个范围已经有一条，去掉重复的再提交",
                    scope_ref=scope_ref,
                )
            )
            continue
        seen.add(key)
        create = CostEntryCreate(
            store_id=item.store_id,
            scope=item.scope,
            entry_kind="override",
            purchase_cny=item.purchase_cny,
            head_cny=item.head_cny,
            last_leg_cny=item.last_leg_cny,
            reason=(item.reason or "").strip() or reason,
        )
        if not payload.dry_run:
            try:
                replay = _replay_cost_entry(session, key, create)
            except OrderReviewError as exc:
                # 同一请求编号但内容和上次不一样：这一条失败，不影响其他条（#399 复审）
                items.append(
                    CostEntryBatchItemResult(
                        index=index,
                        ok=False,
                        error_code=exc.code,
                        message=exc.message,
                        scope_ref=scope_ref,
                    )
                )
                continue
            if replay is not None:
                items.append(
                    CostEntryBatchItemResult(
                        index=index,
                        ok=True,
                        replayed=True,
                        entry=replay.entry,
                        affected_lines=0,
                        scope_ref=replay.entry.scope_ref,
                    )
                )
                continue
        try:
            with session.begin_nested():
                entry, lines = _prepare_cost_entry(
                    session,
                    create,
                    actor=actor,
                    actor_role=actor_role,
                    request_id=request_id,
                    key=key,
                    persist=not payload.dry_run,
                    require_lines=True,
                )
                if payload.dry_run:
                    # 只校验：撤掉这一层保存点里可能的改动
                    raise _DryRun(entry, lines)
        except _DryRun as probe:
            items.append(
                CostEntryBatchItemResult(
                    index=index,
                    ok=True,
                    affected_lines=len(probe.lines),
                    scope_ref=probe.entry.scope_ref,
                )
            )
            continue
        except OrderReviewError as exc:
            items.append(
                CostEntryBatchItemResult(
                    index=index,
                    ok=False,
                    error_code=exc.code,
                    message=exc.message,
                    scope_ref=_scope_ref_or_none(item.scope),
                )
            )
            continue
        touched.extend(lines)
        items.append(
            CostEntryBatchItemResult(
                index=index,
                ok=True,
                entry=entry_read(entry),
                affected_lines=len(lines),
                scope_ref=entry.scope_ref,
            )
        )
    recalc = _Recalc()
    if not payload.dry_run:
        if touched:
            recalc = _recalc_lines(session, touched, reason=COST_ENTRY_REASON)
        session.commit()
        _kick_queued(recalc, reason=COST_ENTRY_REASON)
    succeeded = sum(1 for i in items if i.ok)
    return CostEntryBatchResult(
        items=items,
        succeeded=succeeded,
        failed=len(items) - succeeded,
        # 录成本后不再当场重算（只入队），这个字段恒为 0，留着兼容旧页面
        recalculated_periods=0,
        queued_periods=recalc.queued,
        queued_until_resume=recalc.paused,
        dry_run=payload.dry_run,
    )


def _resolved_order_scopes(
    session: Session, items: Sequence[CostEntryBatchItem]
) -> dict[int, tuple[str, str, str]]:
    """批量里订单范围的条目 → (店铺, MSKU, order:客户订单号)；采购订单号换不了的（对上多个客户
    订单号）不放进来，那一条照常走校验报错。"""
    out: dict[int, tuple[str, str, str]] = {}
    for index, item in enumerate(items):
        number = item.scope.platform_order_no
        if not number:
            continue
        try:
            order_no = resolve_order_no(session, item.store_id, number)
        except OrderReviewError:
            continue
        out[index] = (item.store_id, item.scope.msku, f"{ORDER_SCOPE_PREFIX}{order_no}")
    return out


def _same_content(existing: SettlementCostEntry, payload: CostEntryCreate) -> bool:
    """重放前核对：店铺、范围、MSKU、类型、三项成本、原因都和上次录的一样才算同一笔。
    金额按数值比（29 和 29.0000 相同）；原因两边去掉首尾空格比，空和没填相同。"""
    if payload.scope.platform_order_no:
        # 订单范围（PR-B）：采购订单号已换成客户订单号；没给值的项沿用了旧录入，只比给了值的项
        return (
            existing.store_id == payload.store_id
            and existing.msku == payload.scope.msku
            and (existing.prefilled or {}).get("submitted_order_no")
            == payload.scope.platform_order_no
            and existing.entry_kind == payload.entry_kind
            and all(
                getattr(payload, name) is None or getattr(existing, name) == getattr(payload, name)
                for name in CELL_FIELDS.values()
            )
            and (existing.reason or "").strip() == (payload.reason or "").strip()
        )
    return (
        existing.store_id == payload.store_id
        and existing.scope_ref == _scope_ref_or_none(payload.scope)
        and existing.msku == payload.scope.msku
        and existing.entry_kind == payload.entry_kind
        and existing.purchase_cny == payload.purchase_cny
        and existing.head_cny == payload.head_cny
        and existing.last_leg_cny == payload.last_leg_cny
        and (existing.reason or "").strip() == (payload.reason or "").strip()
    )


class _DryRun(Exception):
    """导入预览：带着校验结果穿过保存点，让 begin_nested 回滚。"""

    def __init__(self, entry: SettlementCostEntry, lines: list[SettlementOrderLine]) -> None:
        self.entry = entry
        self.lines = lines


def _scope_ref_or_none(scope: CostEntryScope) -> str | None:
    try:
        return scope.scope_ref()
    except ValueError:
        return None


def get_cost_entry(session: Session, entry_id: UUID) -> CostEntryRead:
    entry = session.get(SettlementCostEntry, entry_id)
    if entry is None:
        raise OrderReviewError(404, ERR_NOT_FOUND, "没有这条录入")
    return entry_read(entry)


def revoke_cost_entry(
    session: Session,
    entry_id: UUID,
    payload: CostEntryRevoke,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
    idempotency_key: str | None = None,
) -> CostEntryResult:
    del actor_role, request_id
    entry = session.get(SettlementCostEntry, entry_id)
    if entry is None:
        raise OrderReviewError(404, ERR_NOT_FOUND, "没有这条录入")
    key = (idempotency_key or "").strip() or None
    if entry.status == "revoked":
        if key and entry.revoke_idempotency_key == key:
            return CostEntryResult(
                entry=entry_read(entry), affected_lines=0, recalculated_periods=0, replayed=True
            )
        raise OrderReviewError(409, ERR_ALREADY_REVOKED, "这条录入已经撤销")
    if entry.version != payload.expected_version:
        raise OrderReviewError(409, ERR_STALE_VERSION, "数据已被他人修改，请刷新")
    lines = _affected_lines(
        session, store_id=entry.store_id, msku=entry.msku, scope_ref=entry.scope_ref
    )
    for line in lines:
        if month_is_closed(session, store_id=line.store_id, bill_month=line.bill_month):
            raise OrderReviewError(409, ERR_MONTH_CLOSED, "该月已结账，先解锁")
    entry.status = "revoked"
    entry.revoked_by = actor
    # 数据库时钟（PR-B）：和订单行 created_at 比「撤销后还没重算」
    entry.revoked_at = func.now()
    entry.revoke_reason = payload.reason.strip()
    entry.revoke_idempotency_key = key
    entry.version += 1
    session.flush()
    # 撤销后订单行回到待审：已初审 / 终审的行也退回（§8.4 撤销回到待审）
    for line in lines:
        review = session.scalars(
            select(SettlementOrderReview).where(
                SettlementOrderReview.store_id == line.store_id,
                SettlementOrderReview.period_key == line.period_key,
                SettlementOrderReview.line_key == line.line_key,
            )
        ).one_or_none()
        if review is not None and review.review_status in {"first_passed", "final_passed"}:
            review.review_status = "pending"
            review.first_reviewed_by = review.first_reviewed_at = None
            review.final_reviewed_by = review.final_reviewed_at = None
            review.reasons = [r for r in review.reasons if r != CHANGED_AFTER_REVIEW]
            review.version += 1
    recalc = _recalc_lines(session, lines, reason=COST_ENTRY_REASON)
    session.commit()
    _kick_queued(recalc, reason=COST_ENTRY_REASON)
    return CostEntryResult(
        entry=entry_read(entry),
        affected_lines=len(lines),
        # 录成本后不再当场重算（只入队），这个字段恒为 0，留着兼容旧页面
        recalculated_periods=0,
        queued_periods=recalc.queued,
        queued_until_resume=recalc.paused,
    )


# --------------------------------------------------------------------------- 审核


def review_lines(
    session: Session,
    payload: ReviewRequest,
    *,
    actor: str,
    actor_role: str,
    request_id: str | None,
    idempotency_key: str | None = None,
    allow_same_reviewer: bool = False,
) -> ReviewResultData:
    if payload.decision in {"reject"} and not (payload.comment or "").strip():
        raise OrderReviewError(422, ERR_VALIDATION, "退回必须填原因")
    if (
        len(payload.review_ids) >= BATCH_CONFIRM_THRESHOLD
        and payload.confirm_token != BATCH_CONFIRM_TOKEN
    ):
        raise OrderReviewError(
            409, ERR_CONFIRM_REQUIRED, f"批量审核 {BATCH_CONFIRM_THRESHOLD} 行以上要二次确认"
        )
    key = (idempotency_key or "").strip() or None
    request_hash = _review_request_hash(payload)
    if key:
        replay = _replay_review(session, key, actor, request_hash)
        if replay is not None:
            return replay
    reviews = {
        row.id: row
        for row in session.scalars(
            select(SettlementOrderReview)
            .where(SettlementOrderReview.id.in_(list(payload.review_ids)))
            .with_for_update()
        ).all()
    }
    lines = {
        (line.store_id, line.period_key, line.line_key): line
        for line in session.scalars(
            select(SettlementOrderLine).where(
                SettlementOrderLine.is_current.is_(True),
                SettlementOrderLine.line_key.in_([r.line_key for r in reviews.values()]),
            )
        ).all()
    }
    # 录过成本、还没按它重算的行（行级，PR-B §2）：通过要等重算完
    pending_entry, _ = _entry_states(session, list(lines.values()), reviews.values())
    items: list[ReviewLineResult] = []
    for review_id in payload.review_ids:
        review = reviews.get(review_id)
        if review is None:
            items.append(
                ReviewLineResult(
                    review_id=review_id,
                    line_key="",
                    ok=False,
                    review_status="",
                    version=0,
                    error_code=ERR_NOT_FOUND,
                    message="没有这一行",
                )
            )
            continue
        line = lines.get((review.store_id, review.period_key, review.line_key))
        if line is None or LINE_NOT_IN_BILL in (review.reasons or []):
            items.append(
                ReviewLineResult(
                    review_id=review.id,
                    line_key=review.line_key,
                    ok=False,
                    review_status=review.review_status,
                    version=review.version,
                    error_code=ERR_LINE_NOT_IN_BILL,
                    message="这一行已不在账单里，审核结果已保留，不能再审",
                )
            )
            continue
        try:
            _apply_review(
                session,
                review,
                line,
                payload,
                actor,
                actor_role,
                request_id,
                key,
                entry_pending=line.id in pending_entry,
                allow_same_reviewer=allow_same_reviewer,
            )
        except OrderReviewError as exc:
            items.append(
                ReviewLineResult(
                    review_id=review.id,
                    line_key=review.line_key,
                    ok=False,
                    review_status=review.review_status,
                    version=review.version,
                    error_code=exc.code,
                    message=exc.message,
                )
            )
            continue
        items.append(
            ReviewLineResult(
                review_id=review.id,
                line_key=review.line_key,
                ok=True,
                review_status=review.review_status,
                version=review.version,
            )
        )
    succeeded = sum(1 for i in items if i.ok)
    result = ReviewResultData(items=items, succeeded=succeeded, failed=len(items) - succeeded)
    if key:
        # 第一次的完整结果（成功、失败都在）和请求摘要一起存，重试原样返回（刘云龙终审）
        session.add(
            SettlementReviewRequest(
                id=uuid4(),
                actor_id=actor,
                idempotency_key=key,
                request_hash=request_hash,
                response=result.model_dump(mode="json"),
            )
        )
        try:
            session.flush()
        except IntegrityError:
            # 同一个 key 的另一个请求刚好同时在处理：这次整体回滚，让调用方刷新后看结果
            session.rollback()
            raise OrderReviewError(
                409, ERR_IDEMPOTENCY_REUSED, "同一个请求正在处理或已处理，请刷新后查看结果"
            ) from None
    session.commit()
    return result


def _review_request_hash(payload: ReviewRequest) -> str:
    """请求摘要：哪些行（排序后）、哪一道、什么结论、什么意见。confirm_token 不算。"""
    body = {
        "review_ids": sorted(str(review_id) for review_id in payload.review_ids),
        "stage": payload.stage,
        "decision": payload.decision,
        "comment": (payload.comment or "").strip(),
    }
    return hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _replay_review(
    session: Session, key: str, actor: str, request_hash: str
) -> ReviewResultData | None:
    """同一人同一个 Idempotency-Key 已经处理过：原样返回第一次的完整结果，不再改任何状态。

    同一个 key 换了一批订单、换了动作或意见 → 拒绝，不能借旧编号执行另一批（刘云龙终审）。
    """
    record = session.scalars(
        select(SettlementReviewRequest).where(
            SettlementReviewRequest.actor_id == actor,
            SettlementReviewRequest.idempotency_key == key,
        )
    ).one_or_none()
    if record is None:
        return None
    if record.request_hash != request_hash:
        raise OrderReviewError(
            409, ERR_IDEMPOTENCY_REUSED, "这个请求编号已用于另一批订单或另一种审核动作"
        )
    return ReviewResultData.model_validate(record.response)


def _sync_entry_status(session: Session, line: SettlementOrderLine | None, status: str) -> None:
    """审核结论同步到这一行用到的录入记录（§8.4 录入后进初审 / 终审；撤销回到待初审）。"""
    if line is None or not line.cost_entry_ids:
        return
    ids: list[UUID] = []
    for raw in line.cost_entry_ids:
        try:
            ids.append(UUID(str(raw)))
        except ValueError:
            continue
    if not ids:
        return
    for entry in session.scalars(
        select(SettlementCostEntry).where(
            SettlementCostEntry.id.in_(ids), SettlementCostEntry.status != "revoked"
        )
    ).all():
        entry.status = status


_ENTRY_STATUS_BY_REVIEW: Final[dict[str, str]] = {
    "pending": "pending_first",
    "first_passed": "first_passed",
    "final_passed": "final_passed",
    "rejected": "rejected",
}


def _apply_review(
    session: Session,
    review: SettlementOrderReview,
    line: SettlementOrderLine | None,
    payload: ReviewRequest,
    actor: str,
    actor_role: str,
    request_id: str | None,
    idempotency_key: str | None = None,
    *,
    entry_pending: bool = False,
    allow_same_reviewer: bool = False,
) -> None:
    if month_is_closed(session, store_id=review.store_id, bill_month=review.bill_month):
        raise OrderReviewError(409, ERR_MONTH_CLOSED, "该月已结账，先解锁")
    status = review.review_status
    before = {"review_status": status, "version": review.version}
    if payload.decision == "revert":
        if status not in {"first_passed", "final_passed", "rejected"}:
            raise OrderReviewError(409, ERR_STAGE_ORDER, "这一行没有可撤销的审核")
        if payload.stage == "final" and status != "final_passed":
            raise OrderReviewError(409, ERR_STAGE_ORDER, "这一行没有终审可撤销")
        if payload.stage == "first" and status == "final_passed":
            raise OrderReviewError(409, ERR_STAGE_ORDER, "先撤销终审再撤销初审")
        if payload.stage == "final" and status == "final_passed":
            new_status = "first_passed"
        else:
            new_status = "pending"
        if payload.stage == "final":
            review.final_reviewed_by = None
            review.final_reviewed_at = None
        else:
            review.first_reviewed_by = None
            review.first_reviewed_at = None
    elif payload.decision == "reject":
        if status == "auto":
            raise OrderReviewError(409, ERR_ALREADY_PASSED, "自动通过的行不需要审核")
        if status == "final_passed":
            raise OrderReviewError(409, ERR_STAGE_ORDER, "已终审的行先撤销终审")
        if payload.stage == "final" and status != "first_passed":
            raise OrderReviewError(409, ERR_STAGE_ORDER, "终审前须初审")
        new_status = "rejected"
    else:
        if status == "auto":
            raise OrderReviewError(409, ERR_ALREADY_PASSED, "自动通过的行不需要审核")
        if line is not None and line.reasons and line.cost_total_cny is None:
            raise OrderReviewError(409, ERR_COST_MISSING, "先录成本再审核")
        # PR-B §2：采购价 / 头程为 0、没有成本、固定值待录的行不能通过；录过成本还没重算的行
        # 等重算完（期级「重算中」只提示、不挡）
        if line is not None and COST_GATE_REASONS & set(line.reasons or []):
            raise OrderReviewError(409, ERR_COST_ZERO, "采购价 / 头程为 0 或没有成本，先录成本")
        if entry_pending:
            raise OrderReviewError(409, ERR_RECALC_PENDING, "录过成本、还没重算，稍后再审")
        if payload.stage == "first":
            if status not in {"pending", "rejected"}:
                raise OrderReviewError(409, ERR_STAGE_ORDER, "这一行不在待初审状态")
            review.first_reviewed_by = actor
            review.first_reviewed_at = utc_now()
            new_status = "first_passed"
        else:
            if status != "first_passed":
                raise OrderReviewError(409, ERR_STAGE_ORDER, "终审前须初审")
            if review.first_reviewed_by == actor and not allow_same_reviewer:
                raise OrderReviewError(409, ERR_SAME_REVIEWER, "同一人不能既初审又终审")
            review.final_reviewed_by = actor
            review.final_reviewed_at = utc_now()
            new_status = "final_passed"
    review.review_status = new_status
    review.version += 1
    review.updated_at = utc_now()
    # 任何一次审核动作都算「财务看过了」：清掉差异提示
    review.reasons = [r for r in review.reasons if r != CHANGED_AFTER_REVIEW]
    _sync_entry_status(session, line, _ENTRY_STATUS_BY_REVIEW[new_status])
    session.add(
        SettlementReviewAction(
            id=uuid4(),
            store_id=review.store_id,
            bill_month=review.bill_month,
            period_key=review.period_key,
            idempotency_key=idempotency_key,
            target_kind="order_line",
            target_id=review.id,
            line_key=review.line_key,
            stage=payload.stage,
            decision=payload.decision,
            comment=(payload.comment or "").strip() or None,
            before=before,
            after={"review_status": new_status, "version": review.version},
            acted_at=utc_now(),
            actor_id=actor,
            actor_role=actor_role,
            request_id=request_id,
        )
    )
    session.flush()


# --------------------------------------------------------------------------- 重算


def recalc(
    session: Session,
    payload: RecalcRequest,
    *,
    actor: str = "system",
    request_id: str | None = None,
) -> RecalcResultData:
    """页面手动重算：只算所选的期、当场算完；暂停期间也允许（刘云龙 2026-12-08 定）。

    重算修复 §6-3：每期先在本期事务上拿和自动重算同一把锁（xact 级，提交即释放）；拿不到说明
    自动重算正在算，这一期记 skipped_busy 不算、不排队，页面提示稍后再试。最后记一笔操作日志。
    """
    pairs = periods_for_recalc(
        session,
        source_account_ref=SOURCE_REF,
        store_ids=payload.store_ids,
        report_date_from=payload.report_date_from,
    )
    if payload.period_keys:
        wanted = set(payload.period_keys)
        pairs = [(s, k) for s, k in pairs if k in wanted]
    calculator = OrderReviewCalculator(session, source_account_ref=SOURCE_REF)
    results: list[RecalcResult] = []
    for store_id, period_key in pairs:
        if not try_xact_lock(session):
            results.append(
                RecalcResult(store_id=store_id, period_key=period_key, status="skipped_busy")
            )
            continue
        result = calculator.recalc_period(store_id, period_key)
        results.append(result)
        # 只有真的算成功，才把队列里这一期算失败的行标成已完成（迁移 0105 回滚保护靠它解开）；
        # 已结账跳过 / 没有这一期不算成功，failed 和失败原因原样保留
        if result.status == "calculated":
            resolve_failed(
                session, source_account_ref=SOURCE_REF, store_id=store_id, period_key=period_key
            )
        session.commit()
    statuses = [r.status for r in results]
    log_manual_recalc(
        session,
        actor=actor,
        request_id=request_id,
        details={
            "periods_total": len(results),
            **{status: statuses.count(status) for status in sorted(set(statuses))},
        },
    )
    session.commit()
    return RecalcResultData(
        items=[
            RecalcPeriodResult(
                store_id=r.store_id,
                period_key=r.period_key,
                status=r.status,
                lines_total=r.lines_total,
                lines_new_version=r.lines_new_version,
                lines_unchanged=r.lines_unchanged,
                lines_retired=r.lines_retired,
                lines_kept_for_audit=r.lines_kept_for_audit,
                auto_passed=r.auto_passed,
                pending=r.pending,
                calc_version=r.calc_version,
            )
            for r in results
        ],
        periods_total=len(results),
    )
