"""Lifecycle-only low-stock continuity; never synthesize an inventory fact.

Account-wide gaps between actual low-stock observations can be bridged.
Longer gaps and an open zero-stock tail additionally require zero daily sales.
Do not bridge partial-item gaps, invalid observations or contrary movements.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal

MAX_MISSING_DAYS = 2
GAP_SOURCE = "bounded_low_gap"
GAP_NOTE = "LOW_STOCK_GAP_INFERRED:"


@dataclass(frozen=True)
class GapEvidence:
    missing_days: frozenset = frozenset()
    # Dated movements other than exact-scope outbound order shipments veto
    # continuity. A shipment deduction alone cannot establish a replenishment.
    flow_vetoes: frozenset = frozenset()

    def veto_days(self, store, msku):
        if not msku:
            return self.missing_days
        return frozenset(
            day
            for row_store, row_msku, day in self.flow_vetoes
            if row_store in (None, "", store) and row_msku in (None, "", msku)
        )


def load_gap_evidence(session, account, cutoff):
    from sqlalchemy import and_, func, select

    from app.modules.data_pages.models import WalmartListingInventoryDailyFact as I
    from app.modules.warehouse_wfs.inventory_flow_models import WfsCostValuationFlowOds as F

    dates = frozenset(
        session.scalars(
            select(I.snapshot_date_la)
            .where(I.source_account_ref == account, I.snapshot_date_la <= cutoff)
            .distinct()
        ).all()
    )
    if not dates:
        return GapEvidence()
    # Do not manufacture Item-specific gaps. A longer account outage or a
    # trailing outage is eligible only with the stricter zero-sales rule below.
    missing = set()
    ordered = sorted(dates)
    for left, right in zip(ordered, ordered[1:], strict=False):
        count = (right - left).days - 1
        missing.update(left + timedelta(days=i) for i in range(1, count + 1))
    missing.update(
        ordered[-1] + timedelta(days=i) for i in range(1, (cutoff - ordered[-1]).days + 1)
    )
    if not missing:
        return GapEvidence()
    rows = session.execute(
        select(F.store_id, F.msku, F.business_date)
        .where(
            F.source_account_ref == account,
            F.is_current.is_(True),
            F.business_date <= cutoff,
            F.business_date.in_(missing | {day + timedelta(days=1) for day in missing}),
            F.quantity != 0,
            ~func.coalesce(
                and_(
                    F.business_type == "SIP",
                    F.quantity < 0,
                    F.store_mapping_status == "mapped",
                    F.store_id.is_not(None),
                    F.store_id != "",
                    F.msku.is_not(None),
                    F.msku != "",
                ),
                False,
            ),
        )
        .distinct()
    ).all()
    return GapEvidence(frozenset(missing), frozenset(tuple(row) for row in rows))


def bridge_low_stock_gaps(days, *, low, missing_days, veto_days, first_positive):
    """Return a separate lifecycle-only view and exact inferred LA dates.

    The original EffectiveDay objects remain intact. Synthetic evidence has
    observed_stock=None and cannot be used as a real quantity by other callers.
    """
    original = tuple(days)
    if not missing_days or first_positive is None:
        return original, ()
    result = list(original)
    inferred = []

    def real_low(row):
        stock = row.observed_stock
        return (
            row.source == "observed"
            and isinstance(stock, Decimal)
            and stock.is_finite()
            and 0 <= stock <= low
        )

    def missing(row):
        return (
            row.day in missing_days
            and row.observed_stock is None
            and row.effective_stock is None
            and row.source == "unknown"
            and row.note == "WFS_ONLY_SALES_NOT_VERIFIED"
        )

    i = 0
    while i < len(original):
        if not missing(original[i]):
            i += 1
            continue
        start = i
        while i < len(original) and missing(original[i]):
            i += 1
        stop = i
        if start == 0:
            continue
        left = original[start - 1]
        if left.day < first_positive or not real_low(left):
            continue
        right = original[stop] if stop < len(original) else None
        if right is not None and not real_low(right):
            continue
        # Open-ended continuation needs an actual zero anchor; no-sales
        # alone does not prove that a positive-stock Item became unavailable.
        if right is None and left.observed_stock != 0:
            continue
        if right is None or stop - start > MAX_MISSING_DAYS:
            if any(row.sales_qty != Decimal(0) for row in original[start:stop]):
                continue
        run = original[start - 1 : stop + 1]
        if any(b.day != a.day + timedelta(days=1) for a, b in zip(run, run[1:], strict=False)):
            continue
        # Check the right boundary too; a receipt there may break continuity.
        if any(row.day in veto_days for row in original[start : stop + 1]):
            continue
        estimate = (
            max(left.observed_stock, right.observed_stock) if right is not None else Decimal(0)
        )
        for j in range(start, stop):
            row = original[j]
            result[j] = replace(
                row,
                effective_stock=estimate,
                source=GAP_SOURCE,
                note="BOUNDED_LOW_STOCK_CONTINUITY" if right else "ZERO_STOCK_CONTINUATION",
            )
            inferred.append(row.day)
    return tuple(result), tuple(inferred)
