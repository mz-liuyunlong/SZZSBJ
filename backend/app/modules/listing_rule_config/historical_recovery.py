"""Reconstruct historical recovery without creating stock or approval facts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

MARKER = "HISTORICAL_STOCKOUT_RECOVERY_DATE:"
OPERATING = frozenset({"启动期", "上升期", "稳定期", "下滑期", "滞销期", "断货期", "修复期"})


@dataclass(frozen=True)
class Recovery:
    low_start: date
    recovery_date: date
    low_days: int


def recent_long_recovery(days, *, first_positive, cutoff, low, long_days, repair_days):
    """Only a bounded low run followed by a real recovery, still in its calendar window."""
    if first_positive is None or first_positive > cutoff:
        return None
    by_day = {r.day: r for r in days if first_positive <= r.day <= cutoff}
    today = by_day.get(cutoff)
    if (
        today is None
        or today.source != "observed"
        or not isinstance(today.observed_stock, Decimal)
        or not today.observed_stock.is_finite()
        or today.observed_stock <= low
    ):
        return None
    start = None
    count = 0
    latest = None
    previous = None
    for day, row in sorted(by_day.items()):
        if previous is not None and day != previous + timedelta(days=1):
            start, count = None, 0
        qty = row.effective_stock
        valid_low = (
            row.source in {"observed", "bounded_low_gap"}
            and isinstance(qty, Decimal)
            and qty.is_finite()
            and 0 <= qty <= low
        )
        if valid_low:
            start = start or day
            count += 1
        else:
            actual_healthy = (
                row.source == "observed"
                and isinstance(row.observed_stock, Decimal)
                and row.observed_stock.is_finite()
                and row.observed_stock > low
            )
            if actual_healthy and count >= long_days and start is not None:
                latest = Recovery(start, day, count)
            start, count = None, 0
        previous = day
    if latest is None or (cutoff - latest.recovery_date).days + 1 >= repair_days:
        return None
    return latest


def historical_repair_start(
    recovery, *, current_stage, first_positive, cutoff, startup_days, startup_policy
):
    if recovery is None or current_stage not in {
        None,
        "启动期",
        "上升期",
        "稳定期",
        "下滑期",
        "滞销期",
    }:
        return None
    if first_positive is None:
        return None
    # Respect the still-unapproved special startup-long-stockout policy. A
    # known mature current stage alone does not prove age at historical outage.
    if (recovery.low_start - first_positive).days + 1 < startup_days and startup_policy != "repair":
        return None
    return recovery.recovery_date if recovery.recovery_date <= cutoff else None


def recovery_date_from_reason(reason, cutoff):
    for part in str(reason or "").split(";"):
        if part.startswith(MARKER):
            try:
                value = date.fromisoformat(part[len(MARKER) :])
            except ValueError:
                return cutoff
            return value if value <= cutoff else cutoff
    return cutoff


def historical_success_may_operate(decision, *, current_stage, first_stock_mature):
    return (
        decision.event is None
        and decision.active_stage is None
        and decision.reason == "TRACKING_TRANSITION_UNVERIFIED"
        and decision.historical_success_projection
        and (current_stage in OPERATING or (current_stage is None and first_stock_mature))
    )
