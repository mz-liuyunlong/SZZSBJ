"""仅在列表请求内拼装核对明细，不改 ORM 对象、重算输入或持久化快照。"""

from dataclasses import dataclass, fields
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.fx_rates.reader import load_usd_cny_rates, usd_cny_rate_for
from app.modules.walmart_bills.models import WalmartBillLine

from ..models import SettlementReconcileStorePeriod
from ..order_review.calc import month_is_closed
from ..order_review.rules import BillRow
from . import sources
from .calc import _wfs_in
from .compute import ORDER_COLUMNS, ReconcileOut, StoreMonthOut, WfsLineIn


@dataclass(frozen=True)
class DisplayLine:
    line_key: str
    period_key: str
    item_id: str | None
    msku: str | None
    sku: str | None
    amounts: dict[str, Decimal]


@dataclass
class DisplayInputs:
    store_id: str
    bill_month: date
    order_lines: list[DisplayLine]
    bill_rows: dict[str, list[BillRow]]
    settlement_wfs: list[WfsLineIn]
    bill_rate: Decimal | None
    settlement_days: dict[date, set[str]]


def settlement_lines(
    session: Session, store: str, keys: list[str], approved: set[str]
) -> list[WfsLineIn]:
    return [
        _wfs_in(w, approved)
        for w in sources.wfs_lines(
            session, store_id=store, period_keys=keys, fee_source="settlement"
        )
    ]


def dates_for(session: Session, store: str, keys: list[str]) -> dict[date, set[str]]:

    from app.modules.walmart_bills.models import WalmartBillPeriod as Period

    from .fee_periods import offsite_days

    windows = session.execute(
        select(
            Period.report_key,
            Period.walmart_period_start_date,
            Period.walmart_period_end_date,
            Period.period_start_date,
            Period.period_end_date,
        ).where(
            Period.source_account_ref == sources.SOURCE_REF,
            Period.store_id == store,
            Period.line_count > 0,
        )
    ).all()
    official = {k for k, a, b, _, _ in windows if a and b and a <= b}
    return offsite_days(
        [(k, a, b) if k in official else (k, start, end) for k, a, b, start, end in windows],
        set(keys),
        platform=official,
    )


def _display_bills(session: Session, store: str, keys: list[str]) -> dict[str, list[BillRow]]:
    """与订单核对的 load_bill_rows 使用相同范围和行序，只取 BillRow 需要的列。"""
    line = WalmartBillLine
    query = (
        select(*(getattr(line, f.name) for f in fields(BillRow)))
        .where(
            line.source_account_ref == sources.SOURCE_REF,
            line.store_id == store,
            line.report_key.in_(keys),
            line.delete_flag == 0,
            line.missing_since.is_(None),
        )
        .order_by(line.report_key, line.posted_at, line.lx_line_id)
    )
    bills: dict[str, list[BillRow]] = {k: [] for k in keys}
    for values in session.execute(query):
        row = BillRow(*values)
        bills[row.report_key].append(row)
    return bills


def build(
    session: Session,
    store: str,
    month: date,
    records: dict[str, SettlementReconcileStorePeriod | None],
    *,
    income_view: bool,
    platform_view: bool,
) -> dict[str, dict[str, Any]]:
    from ..models import SettlementOrderLine
    from . import fee_parts, income, platform_fees

    if not records or any(r is None or r.frozen_at is not None for r in records.values()):
        return {}
    if month_is_closed(session, store_id=store, bill_month=month):
        return {}
    # 仅使用原商品快照中的金额校验明细。构建独立字典，避免修改数据库 JSON。
    details = {
        k: {"period_items_v1": (r.detail or {}).get("period_items_v1")} for k, r in records.items()
    }
    if any(not isinstance(d["period_items_v1"], list) for d in details.values()):
        return {}
    keys = sorted(records)
    approved = {k for k, r in records.items() if r.detail.get("wfs_snapshot")}
    # 展示只用标识和金额，不加载每行的成本来源、审核原因等 JSON。
    line = SettlementOrderLine
    statement = (
        select(
            line.line_key,
            line.period_key,
            line.item_id,
            line.msku,
            line.sku,
            *(getattr(line, c) for c in ORDER_COLUMNS),
        )
        .where(
            line.source_account_ref == sources.SOURCE_REF,
            line.store_id == store,
            line.period_key.in_(keys),
            line.is_current.is_(True),
        )
        .order_by(line.period_key, line.line_key)
    )
    lines = [
        DisplayLine(key, period, item, msku, sku, dict(zip(ORDER_COLUMNS, amounts, strict=True)))
        for key, period, item, msku, sku, *amounts in session.execute(statement)
    ]
    bills = _display_bills(session, store, keys)
    if any(
        not rows or len(rows) != (records[k].detail.get("store_profit") or {}).get("line_count")
        for k, rows in bills.items()
    ):
        return {}
    rate = usd_cny_rate_for(load_usd_cny_rates(session), month) if income_view else None
    inputs = DisplayInputs(
        store,
        month,
        lines,
        bills,
        settlement_lines(session, store, keys, approved),
        rate,
        dates_for(session, store, keys) if platform_view else {},
    )
    scratch = StoreMonthOut(
        [], [], [ReconcileOut(k, {"detail": d}) for k, d in details.items()], []
    )
    fee_parts.attach(inputs, scratch)
    if income_view:
        income.attach_income(inputs, scratch)
    if platform_view:
        platform_fees.attach_platform(
            session,
            inputs,
            scratch,
            booked={k: r.detail.get("offsite_v1") for k, r in records.items() if r is not None},
        )
        for detail in details.values():
            recorded = {fee_parts.key(r["item_id"], r["msku"]) for r in detail["period_items_v1"]}
            reference = detail[platform_fees.VERSION]
            if reference["items"].keys() - recorded:
                reference["issues"].append("unlisted")
    return details
