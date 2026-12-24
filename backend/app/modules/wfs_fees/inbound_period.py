"""Assign inbound reports using the underlying settlement shipment, never the month end."""

from collections import defaultdict
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from functools import cache
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.wfs_fees.models import SUPERSEDED_BY_KEY
from app.modules.wfs_fees.models import WalmartWfsFeeLine as Line
from app.modules.wfs_fees.parsing import FEE_SOURCE_INBOUND, FEE_SOURCE_SETTLEMENT, INBOUND_FEE

MATCH = "按同货件结算明细归期"
PENDING = "入库货件待核对"


def reconcile_inbound(
    session: Session,
    store_id: str,
    affected: set[str],
    *,
    shipments: set[str] | None = None,
    eligible: Callable[[date | None], bool] | None = None,
) -> None:
    """Caller holds the store lock. Include previous and destination keys in refresh."""
    from app.modules.settlement_profit.order_review.calc import load_settings, month_is_closed
    from app.modules.settlement_profit.order_review.rules import bill_month_of
    from app.modules.walmart_bills.models import WalmartBillPeriod
    from app.modules.wfs_fees.service import SOURCE_REF, utc_now

    @cache
    def writable(day: date | None) -> bool:
        if not day:
            return False
        if eligible:
            return eligible(day)
        cutoff = load_settings(session, bill_month=day).bill_month_cutoff_day
        return not month_is_closed(
            session, store_id=store_id, bill_month=bill_month_of(day, cutoff)
        )

    # Include suppressed rows: they are the evidence on repeat imports and must
    # become visible again if a shipment is withdrawn.
    rows = list(
        session.scalars(
            select(Line).where(
                Line.source_account_ref == SOURCE_REF,
                Line.store_id == store_id,
                Line.parent_line_id.is_(None),
                Line.missing_since.is_(None),
                Line.fee_type == INBOUND_FEE,
                Line.fee_source.in_((FEE_SOURCE_SETTLEMENT, FEE_SOURCE_INBOUND)),
            )
        )
    )
    scope = set(affected)
    valid = dict(
        session.execute(
            select(WalmartBillPeriod.report_key, WalmartBillPeriod.report_date).where(
                WalmartBillPeriod.source_account_ref == SOURCE_REF,
                WalmartBillPeriod.store_id == store_id,
                WalmartBillPeriod.status != "voided",
            )
        )
        .tuples()
        .all()
    )
    groups: dict[str, list[Line]] = defaultdict(list)
    for row in rows:
        groups[row.po_number.strip().upper()].append(row)
    covered: dict[UUID, str] = {}
    for cargo, group in groups.items():
        selected = (
            cargo in (shipments or set())
            if shipments is not None
            else any(r.report_key in scope for r in group)
        )
        summaries = [r for r in group if r.fee_source == FEE_SOURCE_SETTLEMENT]
        details = [r for r in group if r.fee_source == FEE_SOURCE_INBOUND]
        candidates = {
            d.id: [
                r
                for r in summaries
                if cargo
                and d.period_start
                and d.period_end
                and d.period_start <= r.transaction_date <= d.period_end
            ]
            for d in details
        }
        owners: dict[UUID, int] = defaultdict(int)
        for matches in candidates.values():
            for r in matches:
                owners[r.id] += 1
        for detail in details:
            matches = candidates[detail.id]
            key = matches[0].report_key if matches else None
            day = valid.get(key) if key else None
            if not (
                key
                and day
                and all(
                    r.report_key == key
                    and r.report_date == day
                    and "待核" not in r.bill_match
                    and owners[r.id] == 1
                    and r.override_usd is None
                    for r in matches
                )
                and sum((r.amount_usd for r in matches), Decimal(0)) == detail.amount_usd
            ):
                key, day = None, None
            if not selected:
                # A moved detail may expose previously hidden fees from other shipments.
                if key and detail.report_key == key and detail.bill_match == MATCH:
                    for summary in matches:
                        covered[summary.id] = str(detail.last_file_id)
                continue
            if detail.report_key and not writable(detail.report_date):
                continue
            if key and not writable(day):
                continue
            reason = MATCH if key else PENDING
            if key:
                affected.add(key)
                for summary in matches:
                    covered[summary.id] = str(detail.last_file_id)
            if detail.report_key:
                affected.add(detail.report_key)
            if (detail.report_key, detail.report_date, detail.bill_match) == (key, day, reason):
                continue
            if detail.override_usd is not None and detail.report_key != key:
                detail.edit_conflict = True
            children = session.scalars(select(Line).where(Line.parent_line_id == detail.id))
            for part in [detail, *children]:
                part.report_key, part.report_date, part.bill_match = key, day, reason
                part.updated_at = utc_now()
    for summary in rows:
        if summary.fee_source != FEE_SOURCE_SETTLEMENT or summary.report_key not in affected:
            continue
        if not summary.report_key or not writable(summary.report_date):
            continue
        file_id = covered.get(summary.id)
        if summary.extra.get(SUPERSEDED_BY_KEY) == file_id:
            continue
        extra = dict(summary.extra)
        if file_id:
            extra[SUPERSEDED_BY_KEY] = file_id
        else:
            extra.pop(SUPERSEDED_BY_KEY, None)
        summary.extra = extra
    session.flush()
