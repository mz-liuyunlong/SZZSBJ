"""Owner-approved short interruption evidence; never an inventory fact.

Only an account-wide missing snapshot day bounded by two actual low-stock
observations is eligible. No leading/trailing gap, no partial-item gap, no
invalid actual observation and no inferred-to-inferred chaining.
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
    # Dated nonzero WFS valuation flows are a conservative veto only; they
    # are NOT receipts or proof that a missing day's inventory was positive.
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
    from sqlalchemy import select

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
    # Only completed, bounded gaps in the actual source history. Longer gaps
    # stay unknown even when some of their missing days are otherwise eligible.
    missing = set()
    ordered = sorted(dates)
    for left, right in zip(ordered, ordered[1:], strict=False):
        count = (right - left).days - 1
        if 0 < count <= MAX_MISSING_DAYS:
            missing.update(left + timedelta(days=i) for i in range(1, count + 1))
    if not missing:
        return GapEvidence()
    rows = session.execute(
        select(F.store_id, F.msku, F.business_date)
        .where(
            F.source_account_ref == account,
            F.is_current.is_(True),
            F.business_date.in_(missing | {day + timedelta(days=1) for day in missing}),
            F.quantity != 0,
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
        if start == 0 or stop == len(original) or stop - start > MAX_MISSING_DAYS:
            continue
        left, right = original[start - 1], original[stop]
        if left.day < first_positive or not real_low(left) or not real_low(right):
            continue
        run = original[start - 1 : stop + 1]
        if any(b.day != a.day + timedelta(days=1) for a, b in zip(run, run[1:], strict=False)):
            continue
        # Check the right-boundary day as well: a recorded movement at the
        # return observation cannot prove uninterrupted prior low inventory.
        if any(row.day in veto_days for row in original[start : stop + 1]):
            continue
        for j in range(start, stop):
            row = original[j]
            result[j] = replace(
                row,
                effective_stock=max(left.observed_stock, right.observed_stock),
                source=GAP_SOURCE,
                note="BOUNDED_LOW_STOCK_CONTINUITY",
            )
            inferred.append(row.day)
    return tuple(result), tuple(inferred)
