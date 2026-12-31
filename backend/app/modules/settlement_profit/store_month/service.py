"""结算利润接口的服务层：汇总（只读）、对平（只读）、手动重算（一次一个店铺 × 月）。

手动重算的边界（导师回复 39）：一次只算一个「店铺 × 月」；拿（店铺, 月）的锁，拿不到 → 409
STORE_MONTH_RECALC_BUSY；单条语句超过 60 秒 → 503 STORE_MONTH_RECALC_TIMEOUT，整次回滚、页面不卡住。
暂停开关不挡手动重算（同订单审核）；每次手动重算在共用的操作记录表记一笔。
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from sqlalchemy import desc, func, or_, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import (
    SettlementProfitItemMonth,
    SettlementReconcileStorePeriod,
    SettlementStoreMonthItem,
)
from app.modules.settlement_profit.order_review.export import EXPORT_MAX_ROWS
from app.modules.settlement_profit.store_month.calc import (
    NOT_IN_BILL,
    PeriodRecalcError,
    StoreMonthBusy,
    recalc_store_month,
)
from app.modules.settlement_profit.store_month.paging import PageRequest, Projection
from app.modules.settlement_profit.store_month.schemas import (
    PeriodOption,
    ProfitRow,
    RecalcData,
    RecalcPeriod,
    RecalcRequest,
    ReconcileData,
    ReconcileRow,
    StoreColumn,
    StoreOption,
    StoreProfit,
    StoresData,
    SummaryData,
)
from app.modules.settlement_profit.store_month.sources import SOURCE_REF
from app.modules.settlement_profit.store_month.wfs_gate import WfsApprovalRequired

ERR_BUSY: Final = "STORE_MONTH_RECALC_BUSY"
ERR_TIMEOUT: Final = "STORE_MONTH_RECALC_TIMEOUT"
ERR_MONTH: Final = "STORE_MONTH_BAD_MONTH"
ERR_IDEMPOTENCY: Final = "IDEMPOTENCY_KEY_CONFLICT"
STORE_ID: Final = re.compile(r"^[0-9]{1,32}$")  # 和重算请求的店铺编号格式一致
RECALC_TIMEOUT_MS: Final = 60_000
MAX_PAGE_SIZE: Final = 2000
STORE_COLUMN_KINDS: Final = (
    "discount_back",
    "mcf",
    "other_wfs_service",
    "unassigned_bill",
    # 主方案的种类（来自 WFS 费用表的待指定）：SP-1 还没有产出它的地方，SP-2 待指定处理接上
    "unassigned_wfs",
)
MONEY_COLUMNS: Final = (
    "quantity",
    "sales_usd",
    "refund_usd",
    "promotion_usd",
    "commission_usd",
    "return_fee_usd",
    "tax_withheld_usd",
    "wfs_fulfillment_fee_usd",
    "mcf_fee_usd",
    "storage_fee_usd",
    "transfer_fee_usd",
    "sample_fee_usd",
    "sample_fee_cny",
    "review_accelerator_usd",
    "other_wfs_service_usd",
    "disposal_loss_usd",
    "ad_sp_usd",
    "ad_sb_usd",
    "ad_sv_usd",
    "sem_usd",
)
NULLABLE_MONEY: Final = (
    "packing_fee_usd",
    "purchase_cny",
    "head_cny",
    "last_leg_cny",
    "cost_total_cny",
    "cost_total_usd",
    "settlement_profit_usd",
    "settlement_profit_cny",
    "company_cost_cny",
    "net_profit_cny",
)


class StoreMonthError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _s(value: Decimal | None) -> str | None:
    return None if value is None else format(Decimal(value).quantize(Decimal("0.0001")), "f")


def _names(session: Session, store_ids: set[str]) -> dict[str, str]:
    from app.modules.data_pages.store_names import store_names

    return store_names(session, store_ids, source_account_ref=SOURCE_REF)


def months(session: Session) -> list[date]:
    """月份下拉也要包含只有店铺单列项的月份，已退出账单的留痕项除外。"""
    item = SettlementStoreMonthItem
    store_months = select(item.bill_month).where(
        item.source_kind.in_(STORE_COLUMN_KINDS),
        ~item.reasons.contains([NOT_IN_BILL]),
    )
    query = select(SettlementProfitItemMonth.bill_month).union(store_months)
    return list(session.scalars(query.order_by(desc("bill_month"))).all())


PeriodIndex = dict[tuple[str, str], tuple[int, Decimal | None, date, date | None, date | None]]
Records = dict[tuple[str, str], SettlementReconcileStorePeriod]


def _snapshots(
    session: Session, bill_month: date, store_ids: list[str] | None, period: str | None
) -> tuple[PeriodIndex, Records]:
    from app.modules.settlement_profit.order_review.calc import load_settings
    from app.modules.settlement_profit.store_month.sources import period_index

    cutoff = load_settings(session, bill_month=bill_month).bill_month_cutoff_day
    index = period_index(session, bill_month, cutoff, store_ids)
    rec = SettlementReconcileStorePeriod
    query = select(rec).where(rec.bill_month == bill_month)
    if store_ids is not None:
        query = query.where(rec.store_id.in_(store_ids))
    if period:
        from sqlalchemy import tuple_

        selected = [key for key, v in index.items() if _period_option(*v[2:]).value == period]
        query = query.where(tuple_(rec.store_id, rec.period_key).in_(selected))
    return index, {(r.store_id, r.period_key): r for r in session.scalars(query)}


def _period_option(day: date, start: date | None, end: date | None) -> PeriodOption:
    if start and end:
        return PeriodOption(value=f"{start}/{end}", label=f"{start} ~ {end}")
    return PeriodOption(value=str(day), label=f"账单日 {day}")


def _period_summary(
    session: Session,
    period: str,
    options: list[PeriodOption],
    index: PeriodIndex,
    records: Records,
    q: str | None,
    page: int,
    page_size: int,
    split_fees: bool = False,
    hide_zero: bool = False,
    income_view: bool = False,
    platform_view: bool = False,
    display: dict | None = None,
    presentation: PageRequest | None = None,
) -> SummaryData:
    selected = {k: v for k, v in index.items() if _period_option(*v[2:]).value == period}
    scoped = {k: records[k] for k in selected if k in records}
    expected = {k: (v[0], v[1]) for k, v in selected.items()}
    names = _names(session, {k[0] for k in selected})
    confirmed = _confirmed_sem_stores(expected, scoped)
    rows: list[ProfitRow] = []
    pending = set()
    seen = set()
    for key, (count, payable, day, start, end) in sorted(selected.items()):
        rec = scoped.get(key)
        detail = rec.detail if rec else {}
        items = detail.get("period_items_v1")
        saved_payable = detail.get("walmart_payable")
        if (
            not isinstance(items, list)
            or detail.get("period_dates")
            != [d.isoformat() if d else None for d in (day, start, end)]
            or (detail.get("store_profit") or {}).get("line_count") != count
            or payable != (None if saved_payable is None else Decimal(saved_payable))
            or key[0] in seen
        ):
            pending.add(names.get(key[0]) or key[0])
            continue
        seen.add(key[0])
        for item in items:
            if q and q.strip() not in (item["item_id"], item["sku"], item["msku"]):
                continue
            values = dict(item)
            values.update(
                period_start=start,
                period_end=end,
                fx_month=day.replace(day=1) if values.get("fx_rate") else None,
            )
            for col in (*MONEY_COLUMNS, *NULLABLE_MONEY, "fx_rate"):
                if values.get(col) is not None:
                    values[col] = Decimal(values[col])
            row = SettlementProfitItemMonth(
                store_id=key[0],
                bill_month=rec.bill_month,
                updated_at=rec.updated_at,
                calc_version=rec.calc_version,
                **values,
            )
            rows.append(_row(row, names, sem_confirmed=key[0] in confirmed))
    if pending:
        platform_view = False
        rows.clear()  # 禁止把部分店铺的结果当作完整账期
    view = _display_page(
        rows,
        scoped,
        set(selected),
        split_fees,
        hide_zero,
        page,
        page_size,
        income_view,
        platform_view,
        display,
        presentation,
    )
    if pending:
        view["totals"] = {}
    paid, reason = (None, "snapshot") if pending else _paid_profit(expected, scoped, None)
    return SummaryData(
        **view,
        page=page,
        page_size=page_size,
        months=months(session),
        store_columns=[],
        store_profit=paid,
        store_profit_pending=reason,
        periods=options,
        period_pending=sorted(pending),
    )


def _confirmed_sem_stores(
    expected: dict[tuple[str, str], tuple[int, Decimal | None]],
    records: dict[tuple[str, str], SettlementReconcileStorePeriod],
) -> set[str]:
    """按店核对整月，分页、搜索和其他店铺不能改变 SEM 零值证据。"""
    confirmed = {store for store, _ in expected}
    for store, _ in expected.keys() ^ records.keys():
        confirmed.discard(store)
    for (store, key), row in records.items():
        if store not in confirmed:
            continue
        detail = row.detail or {}
        snapshot = detail.get("store_profit") or {}
        coverage_gaps = detail.get("ad_period_coverage_gaps")
        # 站外待核扣款也计入广告待核总数。仅排除能明确归属站外的笔数，保留未知异常。
        unresolved = detail.get("ad_unresolved_rows")
        offsite = detail.get("offsite_pending_debits", 0)
        if (
            snapshot.get("line_count") != expected[store, key][0]
            or detail.get("sem_pending_charges") != []
            or not isinstance(coverage_gaps, list)
            or "sem" in coverage_gaps
            or type(unresolved) is not int
            or type(offsite) is not int
            or unresolved < 0
            or unresolved != offsite
        ):
            confirmed.discard(store)
            continue
        try:
            spend = Decimal(str(detail.get("sem_spend")))
            charged = -Decimal(str(detail.get("sem_bill_usd")))
            if not (spend.is_finite() and spend == charged and spend >= 0):
                confirmed.discard(store)
        except InvalidOperation:
            confirmed.discard(store)
    return confirmed


def _paid_profit(
    expected: dict[tuple[str, str], tuple[int, Decimal | None]],
    records: dict[tuple[str, str], SettlementReconcileStorePeriod],
    store_ids: list[str] | None,
) -> tuple[StoreProfit | None, str | None]:
    from app.modules.settlement_profit.store_month.compute import STORE_PROFIT_VERSION

    if not expected and not records:
        return None, "no_periods"
    if expected.keys() != records.keys() or (
        store_ids and set(store_ids) != {store for store, _ in expected}
    ):
        return None, "periods"
    usd = cny = ads = difference = pending = Decimal(0)
    for key, (count, payable) in sorted(expected.items()):
        row = records[key]
        detail = row.detail or {}
        snapshot = detail.get("store_profit") or {}
        if snapshot.get("version") not in {STORE_PROFIT_VERSION, "walmart_paid_v1"}:
            return None, "snapshot"
        if reason := snapshot.get("blocked"):
            return None, reason
        if (
            count != snapshot["line_count"]
            or payable is None
            or payable != Decimal(detail["walmart_payable"])
        ):
            return None, "periods"
        usd += Decimal(snapshot["profit_usd"])
        cny += Decimal(snapshot["profit_cny"])
        ads += Decimal(snapshot["ads_charged_usd"])
        difference += row.ad_vs_bill_usd
        pending += row.pending_usd
    return StoreProfit(
        profit_usd=format(usd, ".4f"),
        profit_cny=format(cny, ".4f"),
        ads_charged_usd=format(ads, ".4f"),
        ads_difference_usd=format(difference, ".4f"),
        pending_bill_usd=format(pending, ".4f"),
        period_count=len(records),
    ), None


def summary(
    session: Session,
    *,
    bill_month: date,
    store_ids: list[str] | None = None,
    period: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 100,
    split_fees: bool = False,
    hide_zero: bool = False,
    income_view: bool = False,
    platform_view: bool = False,
    presentation: PageRequest | None = None,
    export_all: bool = False,
) -> SummaryData:
    if bill_month.day != 1:
        raise StoreMonthError(422, ERR_MONTH, "账单月要用当月 1 号")
    page = max(1, page)
    if export_all:
        # 只允许服务内部导出使用，普通 summary 仍受 2000 行上限保护。
        page, page_size = 1, EXPORT_MAX_ROWS
    else:
        page_size = max(1, min(MAX_PAGE_SIZE, page_size))
    income_view = income_view or platform_view
    split_fees = split_fees or income_view
    index, records = _snapshots(session, bill_month, store_ids, period)
    choices = {o.value: o for o in (_period_option(*v[2:]) for v in index.values())}
    options = [choices[k] for k in sorted(choices)]
    from app.modules.settlement_profit.store_month.sources import Period
    from app.modules.settlement_profit.store_month.wfs_gate import approved_periods
    from app.modules.wfs_fees.period_review import active_rules

    if any(r.profit_enabled for r in active_rules(session)):
        # 撤回、重导或调整后不能继续展示旧的完整利润。只读检查不生成审批事件。
        grouped: dict[str, list[Period]] = {}
        for (sid, key), (count, payable, day, start, end) in index.items():
            if period and _period_option(day, start, end).value != period:
                continue
            grouped.setdefault(sid, []).append(
                Period(key, day, start, end, payable, Decimal(0), count)
            )
        pending = []
        for sid, selected in grouped.items():
            stamps: dict[str, str] = {}
            try:
                approved_periods(
                    session,
                    store_id=sid,
                    bill_month=bill_month,
                    periods=selected,
                    fingerprints=stamps,
                    writing=False,
                )
            except WfsApprovalRequired as exc:
                pending.append(f"{sid} · {exc}")
                continue
            for key, stamp in stamps.items():
                rec = records.get((sid, key))
                if rec is None or (rec.detail or {}).get("wfs_snapshot") != stamp:
                    pending.append(f"{sid} · {key} WFS 费用待重算")
        if pending:
            return SummaryData(
                periods=options,
                period_pending=pending,
                store_profit_pending="wfs_review_pending",
                items=[],
                total=0,
                page=page,
                page_size=page_size,
                store_columns=[],
                totals={},
                months=months(session),
            )
    display = {}
    if split_fees:
        from .display_sources import build

        # 单期展示仍使用整月权重。只在内存中构造附加字段，不修改核算记录。
        all_records = _snapshots(session, bill_month, store_ids, None)[1] if period else records
        for sid in {store for store, _ in records}:
            month_records = {
                key: all_records.get((store, key)) for store, key in index if store == sid
            }
            for key, detail in build(
                session,
                sid,
                bill_month,
                month_records,
                income_view=income_view,
                platform_view=platform_view,
            ).items():
                display[sid, key] = detail
    if period:
        return _period_summary(
            session,
            period,
            options,
            index,
            records,
            q,
            page,
            page_size,
            split_fees,
            hide_zero,
            income_view,
            platform_view,
            display,
            presentation,
        )
    profit = SettlementProfitItemMonth
    query = select(profit).where(profit.bill_month == bill_month)
    if store_ids:
        query = query.where(profit.store_id.in_(store_ids))
    if q:
        term = q.strip()
        query = query.where(
            or_(
                profit.item_id == term, profit.msku == term, profit.sku == term
            )  # 精确搜索（方案 §6）
        )
    expected = {k: (v[0], v[1]) for k, v in index.items()}
    sem_stores = _confirmed_sem_stores(expected, records)
    if split_fees or hide_zero:
        names = _names(
            session,
            {sid for sid, _ in index}
            if platform_view
            else set(session.scalars(query.with_only_columns(profit.store_id).distinct())),
        )
        ordered = query.order_by(
            profit.store_id, profit.item_id.is_(None), profit.item_id, profit.msku
        )
        stream = session.scalars(ordered.execution_options(yield_per=500))
        view = _display_page(
            (_row(r, names, sem_confirmed=r.store_id in sem_stores) for r in stream),
            records,
            set(index),
            split_fees,
            hide_zero,
            page,
            page_size,
            income_view,
            platform_view,
            display,
            presentation,
        )
    else:
        total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = session.scalars(
            query.order_by(profit.store_id, profit.item_id.is_(None), profit.item_id, profit.msku)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        sub = query.subquery()
        agg = session.execute(
            select(
                *(func.coalesce(func.sum(sub.c[c]), 0).label(c) for c in MONEY_COLUMNS),
                func.sum(sub.c.settlement_profit_usd).label("settlement_profit_usd"),
                func.sum(sub.c.cost_total_usd).label("cost_total_usd"),
                func.sum(sub.c.cost_incomplete_lines).label("cost_incomplete_lines"),
            )
        ).one()
        totals: dict[str, str | None] = {c: _s(getattr(agg, c)) for c in MONEY_COLUMNS}
        totals["settlement_profit_usd"] = _s(agg.settlement_profit_usd)
        totals["cost_total_usd"] = _s(agg.cost_total_usd)
        totals["cost_incomplete_lines"] = str(agg.cost_incomplete_lines or 0)
        names = _names(session, {row.store_id for row in rows})
        view = {
            "items": [_row(r, names, sem_confirmed=r.store_id in sem_stores) for r in rows],
            "total": int(total),
            "totals": totals,
        }
    columns_query = select(SettlementStoreMonthItem).where(
        SettlementStoreMonthItem.bill_month == bill_month,
        SettlementStoreMonthItem.source_kind.in_(STORE_COLUMN_KINDS),
    )
    if store_ids:
        columns_query = columns_query.where(SettlementStoreMonthItem.store_id.in_(store_ids))
    store_columns = []
    for item in session.scalars(
        columns_query.order_by(
            SettlementStoreMonthItem.store_id,
            SettlementStoreMonthItem.source_kind,
            SettlementStoreMonthItem.source_ref,
        )
    ).all():
        if NOT_IN_BILL in (item.reasons or []):
            continue
        store_columns.append(
            StoreColumn(
                store_id=item.store_id,
                kind=item.source_kind,
                period_key=item.period_key,
                amount_usd=_s(item.amount_usd) or "0.0000",
                assign_status=item.assign_status,
                notes=list(item.notes or []),
            )
        )
    store_profit, reason = _paid_profit(expected, records, store_ids)
    return SummaryData(
        periods=options,
        store_profit=store_profit,
        store_profit_pending=reason,
        **view,
        page=page,
        page_size=page_size,
        store_columns=store_columns,
        months=months(session),
    )


def _row(
    row: SettlementProfitItemMonth, names: dict[str, str], *, sem_confirmed: bool = False
) -> ProfitRow:
    # 旧快照也可能把无投放标成缺数，只修正响应，保留原始记录和其他缺口。
    gaps = list(row.data_gaps or [])
    if sem_confirmed and row.sem_usd == 0 and "sem" in gaps and "sem_outside_periods" not in gaps:
        gaps.remove("sem")
    values: dict[str, Any] = {c: _s(getattr(row, c)) or "0.0000" for c in MONEY_COLUMNS}
    values.update({c: _s(getattr(row, c)) for c in NULLABLE_MONEY})
    margin = None
    if row.settlement_profit_usd is not None and row.sales_usd:
        margin = _s(Decimal(row.settlement_profit_usd) / Decimal(row.sales_usd))
    return ProfitRow(
        store_id=row.store_id,
        store_name=names.get(row.store_id),
        item_id=row.item_id,
        msku=row.msku,
        sku=row.sku,
        owner_id=row.owner_id,
        bill_month=row.bill_month,
        period_start=row.period_start,
        period_end=row.period_end,
        cost_incomplete_lines=row.cost_incomplete_lines,
        profit_margin=margin,
        fx_status=row.fx_status,
        fx_rate=None if row.fx_rate is None else format(row.fx_rate, "f"),
        data_gaps=gaps,
        flags=list(row.flags or []),
        calc_version=row.calc_version,
        updated_at=row.updated_at,
        **values,
    )


def reconcile(
    session: Session, *, bill_month: date, store_ids: list[str] | None = None
) -> ReconcileData:
    if bill_month.day != 1:
        raise StoreMonthError(422, ERR_MONTH, "账单月要用当月 1 号")
    model = SettlementReconcileStorePeriod
    query = select(model).where(model.bill_month == bill_month)
    if store_ids:
        query = query.where(model.store_id.in_(store_ids))
    rows = session.scalars(query.order_by(model.store_id, model.period_key)).all()
    names = _names(session, {row.store_id for row in rows})
    money = (
        "bill_total_usd",
        "order_lines_usd",
        "item_allocated_usd",
        "store_items_usd",
        "store_columns_usd",
        "pending_usd",
        "diff_usd",
        "wfs_detail_vs_bill_usd",
        "inbound_vs_bill_usd",
        "ad_vs_bill_usd",
        "company_income_usd",
    )
    items = []
    for row in rows:
        detail = dict(row.detail or {})
        detail.pop("period_items_v1", None)
        detail.pop("period_rollup_v1", None)
        detail.pop("fee_parts_v1", None)
        detail.pop("income_v1", None)
        detail.pop("sample_fee_v1", None)
        detail.pop("platform_fees_v1", None)
        detail.pop("offsite_v1", None)
        payable = detail.get("walmart_payable")
        items.append(
            ReconcileRow(
                store_id=row.store_id,
                store_name=names.get(row.store_id),
                period_key=row.period_key,
                bill_month=row.bill_month,
                status=row.status,  # type: ignore[arg-type]
                walmart_payable_usd=None if payable is None else _s(Decimal(str(payable))),
                detail=detail,
                **{c: _s(getattr(row, c)) or "0.0000" for c in money},
            )
        )
    return ReconcileData(items=items)


def stores(session: Session, *, bill_month: date) -> StoresData:
    """重算弹窗的店铺选项（#442 终审 P1-01）：和这个月算没算过无关。

    店铺 = 店铺维表里全部有效的沃尔玛店（店铺名的唯一来源，Rocky 2026-12-01）∪ 这个月有账单期的店
    （维表里没有的照样列出，名字为空）；每家标这个月有没有期。"""
    from app.modules.data_pages.models import LingxingStoreDimension as Dim
    from app.modules.settlement_profit.order_review.calc import load_settings
    from app.modules.settlement_profit.store_month.sources import period_index

    if bill_month.day != 1:
        raise StoreMonthError(422, ERR_MONTH, "账单月要写成该月 1 号")
    cutoff = load_settings(session, bill_month=bill_month).bill_month_cutoff_day
    choices: dict[str, list[RecalcPeriod]] = {}
    for (store, pk), entry in sorted(
        period_index(session, bill_month, cutoff, None).items(), key=lambda pair: pair[1][2]
    ):
        option = _period_option(*entry[2:])
        choices.setdefault(store, []).append(
            RecalcPeriod(period_key=pk, value=option.value, label=option.label)
        )
    with_periods = set(choices)
    listed = set(
        session.scalars(
            select(Dim.store_id).where(
                Dim.source_account_ref == SOURCE_REF,
                Dim.platform_code == "walmart",
                Dim.is_sync.is_not(False),
            )
        ).all()
    )
    ids = {i for i in listed | with_periods if STORE_ID.fullmatch(i or "")}
    names = _names(session, ids)
    items = [
        StoreOption(
            store_id=i,
            store_name=names.get(i),
            has_periods=i in with_periods,
            periods=choices.get(i, []),
        )
        for i in ids
    ]
    items.sort(
        key=lambda o: (not o.has_periods, o.store_name is None, o.store_name or "", o.store_id)
    )
    return StoresData(items=items)


def _replay_recalc(
    session: Session, key: str, actor: str, payload: RecalcRequest
) -> RecalcData | None:
    """同一个 Idempotency-Key 已经用过（终审 P2-04）：
    同一人、同一店铺、同一月 → 按日志里存的结果原样返回；
    别的情况（别的店 / 月、别人、订单审核的暂停恢复用过这个编号）→ 409。没用过 → None。"""
    from app.modules.settlement_profit.models import OpsSettlementRecalcControlLog as Log

    record = session.scalars(select(Log).where(Log.idempotency_key == key)).one_or_none()
    if record is None:
        return None
    details = record.details or {}
    same = (
        record.action == "manual_recalc"
        and record.actor_id == actor
        and details.get("board") == "store_month"
        and details.get("store_id") == payload.store_id
        and details.get("bill_month") == payload.bill_month.isoformat()
        and details.get("period_key") == payload.period_key
        and isinstance(details.get("result"), dict)
    )
    if not same:
        raise StoreMonthError(
            409, ERR_IDEMPOTENCY, "这个请求编号已用于另一次重算；要再算一次请换新的请求编号"
        )
    return RecalcData.model_validate({**details["result"], "replayed": True})


def recalc(
    session: Session,
    payload: RecalcRequest,
    *,
    actor: str,
    request_id: str | None,
    idempotency_key: str,
) -> RecalcData:
    """页面手动重算一个店铺 × 月：同步算完、提交；拿不到锁 / 超时给明确错误码。

    幂等（终审 P2-04）：同一个 Idempotency-Key = 同一次重算。
    日志 ops_settlement_recalc_control_log 的 idempotency_key 唯一，
    details 里存这次的店铺、月份和返回结果；
    同键同参再来直接回放、不重算、不再记日志。
    两个请求同时用同一个键：后写日志的撞唯一索引，整次回滚后按回放处理。"""
    from app.modules.settlement_profit.order_review.recalc_control import log_manual_recalc

    key = idempotency_key.strip()
    replay = _replay_recalc(session, key, actor, payload)
    if replay is not None:
        session.rollback()
        return replay
    started = time.monotonic()
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text(f"SET LOCAL statement_timeout = {RECALC_TIMEOUT_MS}"))
    try:
        result = recalc_store_month(
            session,
            store_id=payload.store_id,
            bill_month=payload.bill_month,
            period_key=payload.period_key,
        )
        data = RecalcData(
            period_key=payload.period_key,
            store_id=payload.store_id,
            bill_month=payload.bill_month,
            status=result.status,
            items_written=result.items_written,
            items_unchanged=result.items_unchanged,
            items_deleted=result.items_deleted,
            store_items_written=result.store_items_written,
            reconcile=result.reconcile,
            warnings=result.warnings[:20],
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
        log_manual_recalc(
            session,
            actor=actor,
            request_id=request_id,
            idempotency_key=key,
            details={
                "board": "store_month",
                "period_key": payload.period_key,
                "store_id": payload.store_id,
                "bill_month": payload.bill_month.isoformat(),
                "status": result.status,
                "result": data.model_dump(mode="json"),
            },
        )
        session.flush()
        session.commit()
    except WfsApprovalRequired as exc:
        session.rollback()
        raise StoreMonthError(409, "WFS_APPROVAL_REQUIRED", str(exc)) from None
    except PeriodRecalcError as exc:
        session.rollback()
        code = str(exc)
        if code == "OFFSITE_SOURCE_INCOMPLETE":
            raise StoreMonthError(
                409, code, "推广费来源缺失或无法匹配，已保留原利润，请补齐后重算"
            ) from None
        message = (
            "账期已变化，请刷新后重新选择"
            if code == "STORE_MONTH_PERIOD_INVALID"
            else "其他账期缺少分期结果或跨期归属已变，请选择全部账期重算"
        )
        raise StoreMonthError(409, code, message) from None
    except StoreMonthBusy:
        session.rollback()
        raise StoreMonthError(409, ERR_BUSY, "这家店这个月正在重算或被修改，稍后再试") from None
    except IntegrityError:
        # 同一个键的另一个请求先记了日志：这次整体回滚，按它的结果回放（或参数不同 → 409）
        session.rollback()
        replay = _replay_recalc(session, key, actor, payload)
        if replay is None:
            raise
        return replay
    except DBAPIError as exc:
        session.rollback()
        if getattr(getattr(exc, "orig", None), "sqlstate", None) == "57014":  # query_canceled
            raise StoreMonthError(
                503, ERR_TIMEOUT, "重算超过 60 秒，已取消；请稍后再试或找管理员"
            ) from None
        raise
    return data


def _display_page(
    rows: Iterable[ProfitRow],
    scoped: Records,
    expected: set[tuple[str, str]],
    split_fees: bool,
    hide_zero: bool,
    page: int,
    page_size: int,
    income_view: bool = False,
    platform_view: bool = False,
    display: dict | None = None,
    presentation: PageRequest | None = None,
) -> dict[str, Any]:
    """月、期使用相同的展示口径。只累计筛选后的合计和当前页。"""
    from . import income, platform_fees
    from .fee_parts import CHANGED, SUBSIDY, merge, project
    from .fee_parts import key as item_key

    display = display or {}
    by_store: dict[str, list[dict[str, Any]]] = {}
    if split_fees:
        for store, key in sorted(expected | set(scoped)):
            by_store.setdefault(store, []).append(display.get((store, key), {}))
    groups = {store: merge(details) for store, details in by_store.items()}
    incomes = {
        store: income.merge(details)
        for store, details in by_store.items()
        if income_view and groups[store] is not None
    }
    platforms = (
        {
            store: platform_fees.merge(details) if incomes.get(store) else None
            for store, details in by_store.items()
        }
        if platform_view
        else {}
    )
    issues = {
        issue
        for snapshot in platforms.values()
        for issue in (snapshot["issues"] if snapshot else ["legacy"])
    }
    rates = {v[0] for v in incomes.values() if v}
    legacy = 0
    projection = Projection(presentation) if presentation else None
    start = (page - 1) * page_size
    items = []
    total = hidden = gaps = unsplit = 0
    amounts = (*MONEY_COLUMNS[1:], *NULLABLE_MONEY)
    # 账期内有金额而整月冲平的商品仍需保留，便于核账。
    period_activity = set()
    if hide_zero:
        for scope, rec in scoped.items():
            if scope not in expected:
                continue
            if platform_view and platforms.get(scope[0]):
                period_activity.update(
                    (scope[0], product)
                    for product in display[scope][platform_fees.VERSION]["items"]
                )
            if income_view and incomes.get(scope[0]):
                for product, parts in display[scope]["income_v1"]["items"].items():
                    if any(Decimal(x) for group in parts.values() for x in group.values()):
                        period_activity.add((scope[0], product))
            for item in (rec.detail or {}).get("period_items_v1") or []:
                if any(Decimal(item.get(col) or 0) for col in amounts):
                    period_activity.add((scope[0], item_key(item["item_id"], item["msku"])))
    sums: dict[str, Decimal] = dict.fromkeys(MONEY_COLUMNS, Decimal(0))
    # 与老接口一致，过滤和分页前累计原表利润，保留 SQL SUM 的空值语义。
    original_totals: dict[str, Decimal] = {}
    for row in rows:
        for field in ("settlement_profit_usd", "settlement_profit_cny", "cost_total_usd"):
            amount = getattr(row, field)
            if amount is not None:
                original_totals[field] = original_totals.get(field, Decimal(0)) + Decimal(amount)
        snapshot = platforms.get(row.store_id)
        product = item_key(row.item_id, row.msku)
        entry = snapshot["items"].get(product) if snapshot else None
        charge = Decimal(entry["parts"].get(platform_fees.PROMO, "0")) if entry else Decimal(0)
        breakdown = income.profit_parts(row, charge) if income_view else {}
        if split_fees:
            project(row, groups.get(row.store_id))
        if platform_view:
            if snapshot and row.fee_parts is not None:
                row.platform_fee_issues = snapshot["issues"]
                if entry:
                    row.offsite_details = entry.get("trace", [])
                    parts = entry["parts"]
                    row.fee_parts[platform_fees.COLUMN] = parts
                    row.other_platform_fees_usd = _s(sum(map(Decimal, parts.values()), Decimal(0)))
            else:
                row.platform_fee_issues = ["legacy"]
                issues.add("legacy")
        if income_view:
            income.project(row, incomes.get(row.store_id))
            if row.fee_parts is not None:
                row.fee_parts.update(breakdown)
        numbers = {k: Decimal(getattr(row, k)) for k in amounts if getattr(row, k) is not None}
        if row.platform_subsidy_usd is not None:
            numbers[SUBSIDY] = Decimal(row.platform_subsidy_usd)
        if income_view:
            numbers.update(
                {c: Decimal(getattr(row, c)) for c in income.NEW if getattr(row, c) is not None}
            )
        if row.other_platform_fees_usd is not None:
            numbers[platform_fees.COLUMN] = Decimal(row.other_platform_fees_usd)
        # 同列不同费用类型也可能相抵，不能只检查净利润。
        if (
            hide_zero
            and not any(numbers.values())
            and not any(
                Decimal(x) for group in (row.fee_parts or {}).values() for x in group.values()
            )
            and (row.store_id, item_key(row.item_id, row.msku)) not in period_activity
        ):
            hidden += 1
            if row.data_gaps or row.cost_incomplete_lines or row.fx_status == "missing":
                gaps += 1
            continue
        if split_fees and row.fee_parts is None:
            unsplit += 1
        if income_view:
            legacy += int(row.income_status == "legacy")
        if page_size == EXPORT_MAX_ROWS and total >= EXPORT_MAX_ROWS:
            raise StoreMonthError(422, "PROFIT_EXPORT_LIMIT", "超过 5 万行，请缩小筛选范围")
        if projection:
            projection.add(row)
        if start <= total < start + page_size:
            items.append(row)
        total += 1
        numbers["quantity"] = Decimal(row.quantity)
        numbers["cost_incomplete_lines"] = Decimal(row.cost_incomplete_lines)
        for name, amount in numbers.items():
            sums[name] = sums.get(name, Decimal(0)) + amount
    totals = {
        k: _s(sums.get(k)) for k in (*MONEY_COLUMNS, "settlement_profit_usd", "cost_total_usd")
    }
    totals["cost_incomplete_lines"] = str(sums.get("cost_incomplete_lines", 0))
    if split_fees:
        totals[SUBSIDY] = _s(sums.get(SUBSIDY)) if not unsplit else None
        if 0 < unsplit < total:
            for col in CHANGED:
                totals[col] = None
    for col in ("settlement_profit_usd", "cost_total_usd"):
        totals[col] = _s(original_totals.get(col))
    extra = {}
    if income_view:
        status = (
            "legacy"
            if not rates
            else "mixed"
            if len(rates) > 1 and None not in rates
            else "missing"
            if None in rates
            else "final"
        )
        extra = dict(
            bill_fx_rate=next(iter(rates)) if status == "final" else None,
            bill_fx_status=status,
            income_pending_rows=sum(v[2] for v in incomes.values() if v),
            income_legacy_rows=legacy,
        )
        for name in (*income.NEW, "settlement_profit_cny", "net_profit_cny", "cost_total_cny"):
            totals[name] = _s(sums.get(name))
        if platform_view:
            extra["platform_fee_issues"] = sorted(issues)
            totals[platform_fees.COLUMN] = (
                None if "legacy" in issues else _s(sums.get(platform_fees.COLUMN))
            )
        totals["settlement_profit_cny"] = _s(original_totals.get("settlement_profit_cny"))
        totals["net_profit_usd"] = totals["settlement_profit_usd"]
        totals["net_profit_cny"] = totals["settlement_profit_cny"]
        if legacy:
            for name in (income.OTHER, income.SHIPPING, income.REVENUE, "refund_usd", SUBSIDY):
                totals[name] = None
        for name, col in [
            ("profit_margin", "settlement_profit_usd"),
            ("net_profit_margin", "net_profit_usd"),
        ]:
            totals[name] = (
                format(Decimal(totals[col]) / sums[income.REVENUE], ".10f")
                if totals[col] and not legacy and sums.get(income.REVENUE)
                else None
            )
    if projection:
        items, extra["stats"] = projection.finish(items, start, page_size, totals, extra)
    return dict(
        **extra,
        items=items,
        total=total,
        totals=totals,
        hidden_zero_rows=hidden,
        hidden_gap_rows=gaps,
        unsplit_rows=unsplit,
    )
