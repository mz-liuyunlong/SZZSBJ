"""Reconstruct lifecycle evidence from existing LA-day facts only."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.modules.listing_rule_config.evaluation import BusinessDay
    from app.modules.listing_rule_config.schemas import InventoryRepairRuleConfig

REPAIR_RESUME_PREFIX = "短期补货后继续原修复验收"


def repair_cause_labels(reasons: Sequence[str]) -> list[str]:
    return [
        label
        for key, label in (
            ("stockout", "断货"),
            ("strike_price_abnormal", "划线价"),
            ("buybox_abnormal", "购物车"),
        )
        if key in reasons
    ]


def stockout_recovery_days(
    days: Sequence[BusinessDay],
    *,
    cutoff: date,
    entered_at: date | None,
    rule: InventoryRepairRuleConfig,
) -> int | None:
    """Recover a missed transition from the recorded episode, never guess short duration.

    Short recovery requires a proven low-stock run and healthy observations
    that bound its maximum possible duration below the long-stockout threshold.
    A proven long streak needs no earlier healthy boundary.
    A later short or ambiguous run cannot erase an unaccepted long stockout.
    """
    if entered_at is None or entered_at > cutoff:
        return None
    by_day = {row.day: row for row in days if row.day <= cutoff}
    today = by_day.get(cutoff)
    low = rule.low_stock_max_units
    if today is None or today.wfs_qty is None or today.wfs_qty <= low:
        return None
    result = None
    longest_proven = None
    streak = 0
    healthy_before = False
    previous_healthy = False
    last_healthy = None
    prior_healthy = None
    cursor = min(by_day)
    while cursor <= cutoff:
        row = by_day.get(cursor)
        qty = row.wfs_qty if row is not None else None
        healthy = qty is not None and qty > low
        if qty is not None and qty <= low:
            if streak == 0:
                healthy_before = previous_healthy
                prior_healthy = last_healthy
            streak += 1
        elif streak:
            last_low = cursor - timedelta(days=1)
            if last_low >= entered_at:
                if streak >= rule.long_stockout_days:
                    longest_proven = max(longest_proven or 0, streak)
                elif healthy and (
                    healthy_before
                    or (
                        prior_healthy is not None
                        and (cursor - prior_healthy).days - 1 < rule.long_stockout_days
                    )
                ):
                    if streak >= rule.stockout_consecutive_days:
                        result = streak
                    elif last_low - timedelta(days=streak - 1) <= entered_at:
                        result = None
                else:
                    result = None
            streak = 0
        if healthy:
            last_healthy = cursor
        previous_healthy = healthy
        cursor += timedelta(days=1)
    return longest_proven if longest_proven is not None else result


def monitor_repair_reasons_since(
    days: Sequence[BusinessDay],
    *,
    entered_at: date,
    cutoff: date,
    rule: InventoryRepairRuleConfig,
) -> tuple[str, ...]:
    """Keep all monitor causes that reached their threshold during this repair.

    A missing calendar day breaks the abnormal streak. Once a cause is proven,
    a later unknown or briefly healthy day does not erase its acceptance gate.
    """
    ordered = sorted((row for row in days if row.day <= cutoff), key=lambda row: row.day)
    found = []
    for field, threshold in (
        ("strike_price_abnormal", rule.strike_price_abnormal_days),
        ("buybox_abnormal", rule.buybox_abnormal_days),
    ):
        count = 0
        previous = None
        for row in ordered:
            if previous is None or row.day != previous + timedelta(days=1):
                count = 0
            count = count + 1 if getattr(row, field) is True else 0
            if row.day >= entered_at and count > threshold:
                found.append(field)
                break
            previous = row.day
    return tuple(found)
