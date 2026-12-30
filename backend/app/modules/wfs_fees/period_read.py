"""Read-only reconciliation. A classification discrepancy is independent of the period total."""

import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from functools import cache
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.core.auth import Principal
from app.core.permissions import has_permission
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.settlement_profit.order_review.calc import load_settings
from app.modules.settlement_profit.order_review.rules import bill_month_of
from app.modules.walmart_bills.payout_service import store_code
from app.modules.wfs_fees.cross_period import CrossEvidence
from app.modules.wfs_fees.inbound_period import MATCH
from app.modules.wfs_fees.models import SUPERSEDED_BY_KEY
from app.modules.wfs_fees.parsing import INBOUND_FEE, STORAGE_FEE
from app.modules.wfs_fees.service import (
    CHECK_TOLERANCE,
    DELIVERY_DESCRIPTIONS,
    LX_FEE_NAMES,
    RESTOCK_DESCRIPTION,
    RESTOCK_FEE,
    SOURCE_REF,
)

AMOUNTS = "field:finance:wfs-fees:amount"
TABLES = [
    "mart_walmart_bill_periods",
    "cfg_finance_settlement_settings",
    "ods_lingxing_walmart_bill_lines",
    "fact_walmart_wfs_fee_lines",
    "mart_walmart_wfs_fee_checks",
]
type Status = Literal[
    "matched",
    "diff",
    "bill_only",
    "report_only",
    "unassigned",
    "missing_report",
    "currency_error",
    "no_fees",
    "pending_period",
    "edit_conflict",
]


class PeriodMeta(BaseModel):
    source: str = "new_system_postgresql"
    source_tables: list[str] = TABLES


class Comparison(BaseModel):
    bill_amount: Decimal | None
    report_amount: Decimal | None
    delta: Decimal | None
    bill_rows: int
    report_rows: int
    status: Status


class Category(Comparison):
    fee_type: str
    verified_reason: str | None = None


class Period(Comparison):
    store_id: str
    store_code: str
    report_key: str | None
    report_date: date | None
    bill_month: str | None
    period_start_date: date | None
    period_end_date: date | None
    currency_code: str | None
    original_total: Decimal | None
    edited_rows: int
    differences: int
    unresolved: int
    missing_sources: list[str]
    cross_period: list[CrossEvidence] = Field(default_factory=list)
    categories: list[Category]
    confirmation_status: str = "incomplete"
    review_status: str = "disabled"
    review_version: int = 0
    snapshot: str = ""
    rule_version: str | None = None
    first_actor: str | None = None
    final_actor: str | None = None
    review_comment: str = ""
    closed: bool = False
    changed_after_review: bool = False
    blocker: str | None = "REVIEW_DISABLED"
    final_blocker: str | None = None
    can_finalize: bool = False


class PeriodPage(BaseModel):
    items: list[Period]
    total: int
    page: int
    page_size: int
    counts: dict[str, int]
    months: list[str]


def allowed_stores(
    session: Session, principal: Principal, requested: list[str]
) -> list[str] | None:
    if not has_permission(principal, AMOUNTS):
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    if has_permission(principal, "*"):
        return requested or None
    if not principal.user_id.isdecimal():
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
    repo = RbacRepository(session)
    sources = repo.resolve_business_scope(principal, scope_type="source_account")
    if not sources.intersection({"*", SOURCE_REF}):
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
    values = repo.resolve_business_scope(principal, scope_type="finance_store")
    if "*" in values:
        return requested or None
    if not values or set(requested) - values:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
    if not all(value.isdecimal() for value in values):
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
    return requested or sorted(values)


def compare(bill: Decimal | None, report: Decimal | None, nb: int, nr: int) -> Comparison:
    delta = None
    status: Status
    if bill is None:
        status = "report_only" if report is not None else "no_fees"
    elif report is None:
        status = "bill_only"
    else:
        delta = bill - report
        status = "matched" if abs(delta) < CHECK_TOLERANCE else "diff"
    return Comparison(
        bill_amount=bill,
        report_amount=report,
        delta=delta,
        bill_rows=nb,
        report_rows=nr,
        status=status,
    )


# One PostgreSQL snapshot for both sides. Group before joining so that multiple
# fees on each side never multiply. A NULL period is a separate unassigned bucket.
_SQL = text("""
WITH bill AS (
 SELECT store_id, report_key, max(report_date) AS rd,
        CASE WHEN transaction_description = :restock THEN :restock_fee
          ELSE COALESCE(CAST(:names AS jsonb) ->> substr(transaction_description,5),
                 substr(transaction_description,5)) END AS fee,
        sum(amount) AS b, count(*) AS nb, bool_and(currency_code='USD') AS usd
 FROM ods_lingxing_walmart_bill_lines
 WHERE source_account_ref=:src AND delete_flag=0 AND missing_since IS NULL
   AND (transaction_description LIKE 'WFS %' OR transaction_description = :restock)
   AND transaction_description NOT IN (:delivery, :delivery_spaced)
   AND (:all_stores OR store_id=ANY(CAST(:stores AS text[])))
   AND (:all_keys OR report_key=ANY(CAST(:keys AS text[])))
 GROUP BY store_id,report_key,fee
), fees AS (
 SELECT store_id,report_key,max(report_date) AS fd,fee_type AS fee,
        sum(coalesce(override_usd,amount_usd)) AS r,count(*) AS nr,
        sum(amount_usd) AS original, count(override_usd) AS edits,
        bool_or(edit_conflict) AS conflict,
        count(*) FILTER (WHERE
            attribution IN ('unmatched','unallocated','allocated_check')) AS unresolved,
        bool_or(fee_source='storage') AS storage,
        bool_and(fee_source='inbound' AND bill_match=:inbound_match) AS inbound,
        bool_or(fee_source='settlement') AS settlement
 FROM fact_walmart_wfs_fee_lines
 WHERE source_account_ref=:src AND missing_since IS NULL AND parent_line_id IS NULL
   AND NOT jsonb_exists(extra,:superseded)
   AND (:all_stores OR store_id=ANY(CAST(:stores AS text[])))
   AND (:all_keys OR report_key=ANY(CAST(:keys AS text[])))
 GROUP BY store_id,report_key,fee_type
), combined AS (
 SELECT * FROM bill FULL JOIN fees USING(store_id,report_key,fee)
), periods AS (
 SELECT store_id,report_key,store_name,report_date,period_start_date,period_end_date,currency_code
 FROM mart_walmart_bill_periods
 WHERE source_account_ref=:src AND status <> 'voided'
   AND (:all_stores OR store_id=ANY(CAST(:stores AS text[])))
   AND (:all_keys OR report_key=ANY(CAST(:keys AS text[])))
)
SELECT x.*, c.verified_reason
FROM (SELECT * FROM periods FULL JOIN combined USING(store_id,report_key)) x
LEFT JOIN mart_walmart_wfs_fee_checks c
 ON c.source_account_ref=:src AND c.store_id=x.store_id AND c.report_key=x.report_key
 AND c.fee_type=x.fee AND c.lingxing_amount IS NOT DISTINCT FROM x.b
 AND c.report_amount IS NOT DISTINCT FROM x.r
 AND c.lingxing_rows=coalesce(x.nb,0) AND c.report_rows=coalesce(x.nr,0)
ORDER BY coalesce(x.report_date,x.rd,x.fd) DESC NULLS LAST,x.store_id,x.report_key,x.fee
""")


def read_periods(
    session: Session,
    *,
    stores: list[str] | None,
    keys: list[str],
    month: str | None,
    status: Status | None,
    page: int,
    page_size: int,
    pairs: set[tuple[str, str]] | None = None,
) -> PeriodPage:

    rows = session.execute(
        _SQL,
        {
            "src": SOURCE_REF,
            "stores": stores or [],
            "all_stores": stores is None,
            "keys": keys,
            "all_keys": not keys,
            "names": json.dumps(LX_FEE_NAMES),
            "delivery": DELIVERY_DESCRIPTIONS[0],
            "delivery_spaced": DELIVERY_DESCRIPTIONS[1],
            "restock": RESTOCK_DESCRIPTION,
            "restock_fee": RESTOCK_FEE,
            "superseded": SUPERSEDED_BY_KEY,
            "inbound_match": MATCH,
        },
    ).mappings()

    @cache
    def cutoff(first_day: date) -> int:
        return load_settings(session, bill_month=first_day).bill_month_cutoff_day

    months: set[str] = set()
    grouped = defaultdict(list)
    for row in rows:
        if pairs and (row.store_id, row.report_key) not in pairs:
            continue
        rd = row.report_date or row.rd or row.fd
        billing = bill_month_of(rd, cutoff(rd.replace(day=1))).isoformat()[:7] if rd else None
        if billing:
            months.add(billing)
        if month and billing != month:
            continue
        grouped[(row.store_id, row.report_key, billing)].append(row)

    items: list[Period] = []
    counts: dict[str, int] = defaultdict(int)
    total = 0
    for (sid, key, billing), group in grouped.items():
        first = group[0]
        invalid = any(x.usd is False for x in group) or (
            first.report_date is not None and first.currency_code != "USD"
        )
        categories: list[Category] = []
        expected: set[str] = set()
        received: set[str] = set()
        for x in group:
            if x.fee is None:
                continue
            source = {STORAGE_FEE: "storage", INBOUND_FEE: "inbound"}.get(x.fee, "settlement")
            if x.nb or x.nr:
                expected.add(source)
            if x[source]:
                received.add(source)
            cat = compare(x.b, x.r, x.nb or 0, x.nr or 0)
            if invalid:
                cat.status = "currency_error"
                cat.bill_amount = cat.delta = None
            categories.append(
                Category(
                    **cat.model_dump(),
                    fee_type=x.fee,
                    verified_reason=None if invalid else x.verified_reason,
                )
            )
        nb = sum(x.nb or 0 for x in group)
        nr = sum(x.nr or 0 for x in group)
        amounts = compare(
            sum((x.b for x in group if x.nb), Decimal(0)) if nb else None,
            sum((x.r for x in group if x.nr), Decimal(0)) if nr else None,
            nb,
            nr,
        )
        missing = sorted(expected - received)
        if invalid:
            amounts.status = "currency_error"
            amounts.bill_amount = amounts.delta = None
        elif key is None:
            amounts.status = "unassigned"
        elif first.report_date is None and nb:
            amounts.status = "pending_period"
        elif any(x.conflict for x in group):
            amounts.status = "edit_conflict"
        elif nr and nb and missing:
            amounts.status = "missing_report"
        counts[amounts.status] += 1
        if status and status != amounts.status:
            continue
        total += 1
        if not (page - 1) * page_size < total <= page * page_size:
            continue
        items.append(
            Period(
                **amounts.model_dump(),
                store_id=sid,
                store_code=store_code(first.store_name, sid),
                report_key=key,
                bill_month=billing,
                report_date=first.report_date or first.rd or first.fd,
                period_start_date=first.period_start_date,
                period_end_date=first.period_end_date,
                currency_code=None if invalid else "USD",
                original_total=sum((x.original for x in group if x.nr), Decimal(0)) if nr else None,
                edited_rows=sum(x.edits or 0 for x in group),
                differences=sum(c.status != "matched" for c in categories),
                unresolved=sum(x.unresolved or 0 for x in group),
                missing_sources=missing,
                categories=categories,
            )
        )
    return PeriodPage(
        months=sorted(months, reverse=True),
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        counts=counts,
    )
