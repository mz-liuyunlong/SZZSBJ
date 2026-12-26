"""Transactional SEM-only publication into existing Daily Sales and Profit MARTs."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.modules.integration_sync.data_pages_mart_invariants import (
    DAILY_TABLE,
    ORDER_TABLE,
    DataPagesMartInvariantError,
    snapshot_automatic_marts,
)
from app.modules.integration_sync.data_pages_sem_source import (
    SemDaySource,
    assert_sem_bookings,
    assert_sem_profit_rollup,
    persist_sem_reserves,
)

Row = Mapping[str, Any]
DailyKey = tuple[str, str, str]
ZERO = Decimal(0)
RATIO_SCALE = Decimal("0.000001")
DAILY_CHANGES = frozenset(
    {
        "sem_ad_spend_amount",
        "ad_ratio",
        "gross_profit_amount",
        "gross_margin",
        "roi",
        "updated_at",
    }
)
ORDER_CHANGES = frozenset(
    {
        "sem_ad_spend_amount",
        "gross_profit_amount",
        "gross_margin",
        "roi",
        "updated_at",
    }
)
ORDER_MEMBERSHIP = frozenset({"item_ids_json", "store_ids_json", "item_count", "store_count"})
# These are additive facts, not display metadata or cost unit prices.
DAILY_ZERO_FIELDS = (
    "gross_sales_qty",
    "gross_order_count",
    "gross_sales_amount",
    "sample_order_count",
    "sample_qty",
    "sample_amount",
    "cost_quantity",
    "sales_qty",
    "order_count",
    "sales_amount",
    "sales_amount_excluding_sample",
    "return_qty",
    "refund_amount",
    "ad_spend_amount",
    "commission_fee_amount",
    "purchase_cost_total_usd",
    "purchase_cost_estimated_total_usd",
    "purchase_cost_actual_total_usd",
    "first_leg_cost_total_usd",
    "first_leg_cost_estimated_total_usd",
    "first_leg_cost_actual_total_usd",
    "wfs_fee_total_amount",
    "wfs_fee_expected_total_amount",
    "wfs_fee_actual_total_amount",
    "wfs_fee_variance_amount",
    "wfs_low_price_surcharge_amount",
    "storage_fee_total_amount",
    "storage_fee_estimated_total_amount",
    "storage_fee_actual_total_amount",
)
ORDER_ZERO_FIELDS = (
    "sales_qty",
    "order_count",
    "sales_amount",
    "return_qty",
    "refund_amount",
    "refund_loss_amount",
    "ad_spend_amount",
    "commission_fee_amount",
    "purchase_cost_total_usd",
    "first_leg_cost_total_usd",
    "wfs_fee_total_amount",
    "wfs_low_price_surcharge_amount",
    "storage_fee_total_amount",
)


def _money(value: object) -> Decimal:
    return Decimal(str(value)) if value is not None else ZERO


def _ratio(value: Decimal | None, denominator: Decimal) -> Decimal | None:
    if value is None or denominator <= ZERO:
        return None
    return (value / denominator).quantize(RATIO_SCALE, rounding=ROUND_HALF_UP)


def _key(row: Row) -> DailyKey:
    return (str(row["store_id"]), str(row["item_id"]), str(row["msku"] or ""))


def _sku(row: Row) -> str:
    return str(row["local_sku"] or row["item_id"])


def _daily_map(rows: Sequence[Row], day: date) -> dict[DailyKey, Row]:
    result = {_key(row): row for row in rows}
    if len(result) != len(rows):
        raise DataPagesMartInvariantError("DATA_PAGES_SEM_DUPLICATE_DAILY_KEY", business_date=day)
    return result


def _non_sem_equal(before: Row, after: Row, allowed: frozenset[str]) -> bool:
    return {k: v for k, v in before.items() if k not in allowed} == {
        k: v for k, v in after.items() if k not in allowed
    }


def _require_sem_only(row: Row, fields: Sequence[str], day: date) -> None:
    if any(_money(row[field]) != ZERO for field in fields):
        raise DataPagesMartInvariantError("DATA_PAGES_SEM_NEW_ROW_NON_SEM_FACT", business_date=day)
    profit = row["gross_profit_amount"]
    if profit is not None and _money(profit) != -_money(row["sem_ad_spend_amount"]):
        raise DataPagesMartInvariantError(
            "DATA_PAGES_SEM_NEW_ROW_PROFIT_INVALID", business_date=day
        )


def daily_sem_values(row: Row, spend: Decimal, now: datetime) -> dict[str, Any]:
    """Preserve booked profit basis and NULL semantics; only apply the SEM delta."""
    old_spend = _money(row["sem_ad_spend_amount"])
    old_profit = row["gross_profit_amount"]
    profit = None if old_profit is None else _money(old_profit) + old_spend - spend
    sales = _money(row["sales_amount"])
    invested = _money(row["purchase_cost_total_usd"]) + _money(row["first_leg_cost_total_usd"])
    return {
        "sem_ad_spend_amount": spend,
        "ad_ratio": (
            None
            if row["ad_ratio"] is None
            else _ratio(_money(row["ad_spend_amount"]) + spend, sales)
        ),
        "gross_profit_amount": profit,
        "gross_margin": _ratio(profit, sales),
        "roi": (
            _ratio(profit, invested)
            if row["purchase_cost_total_usd"] is not None
            and row["first_leg_cost_total_usd"] is not None
            else None
        ),
        "updated_at": now,
    }


def _preview_new_daily(
    session: Session,
    account: str,
    day: date,
    missing: set[DailyKey],
    heartbeat: Callable[[], None],
) -> list[Row]:
    # Reuse the existing canonical creation logic only inside a rolled-back
    # savepoint. No existing sales, cost, reserve or dispute rows survive it.
    from app.modules.integration_sync.data_pages_business_rules_v2 import DataPagesRealSyncRunner

    runner = DataPagesRealSyncRunner(
        session=session,
        client=None,
        source_account_ref=account,
        business_date=day,
        page_size=100,
        campaign_type="SP",
        max_advertisers=20,
        heartbeat=heartbeat,
    )
    savepoint = session.begin_nested()
    try:
        runner._refresh_daily_sales_mart()
        preview = _daily_map(snapshot_automatic_marts(session, account, day).daily.rows, day)
        if not missing <= preview.keys():
            raise DataPagesMartInvariantError("DATA_PAGES_SEM_NEW_ROW_MISSING", business_date=day)
        rows = [preview[key] for key in sorted(missing)]
        for row in rows:
            _require_sem_only(row, DAILY_ZERO_FIELDS, day)
        return rows
    finally:
        savepoint.rollback()


def _preview_order(
    session: Session, account: str, day: date, heartbeat: Callable[[], None]
) -> dict[str, Row]:
    from app.modules.integration_sync.data_pages_business_rules_v2 import DataPagesRealSyncRunner

    runner = DataPagesRealSyncRunner(
        session=session,
        client=None,
        source_account_ref=account,
        business_date=day,
        page_size=100,
        campaign_type="SP",
        max_advertisers=20,
        heartbeat=heartbeat,
    )
    savepoint = session.begin_nested()
    try:
        runner._refresh_order_profit_mart()
        rows = snapshot_automatic_marts(session, account, day).order_profit.rows
        return {str(row["local_sku"]): row for row in rows}
    finally:
        savepoint.rollback()


def _profit_sum(rows: Sequence[Row]) -> Decimal | None:
    if not rows or any(row["gross_profit_amount"] is None for row in rows):
        return None
    return sum((_money(row["gross_profit_amount"]) for row in rows), ZERO)


def publish_sem_only(
    session: Session,
    account: str,
    day: date,
    source: SemDaySource,
    heartbeat: Callable[[], None],
) -> int:
    """Caller owns transaction and account lock. Any mismatch rolls back the day."""
    from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart

    lock_sem_mart(session, account, day)
    if source.mode != "official":
        raise DataPagesMartInvariantError("DATA_PAGES_SEM_PUBLISH_SCOPE_INVALID", business_date=day)
    before = snapshot_automatic_marts(session, account, day)
    daily_before = _daily_map(before.daily.rows, day)
    order_before = {str(row["local_sku"]): row for row in before.order_profit.rows}
    missing = set(source.booked) - daily_before.keys()
    changed = {
        key
        for key, row in daily_before.items()
        if _money(row["sem_ad_spend_amount"]) != source.booked.get(key, ZERO)
    }
    now = datetime.now(UTC)
    new_rows = _preview_new_daily(session, account, day, missing, heartbeat) if missing else []
    affected = {_sku(daily_before[key]) for key in changed} | {_sku(row) for row in new_rows}
    new_membership = {_sku(row) for row in new_rows}
    # Do not silently repair a previously inconsistent SKU profit as part of SEM.
    for sku in affected:
        existing = [row for row in daily_before.values() if _sku(row) == sku]
        order = order_before.get(sku)
        if existing and (
            order is None
            or order["gross_profit_amount"] != _profit_sum(existing)
            or _money(order["sem_ad_spend_amount"])
            != sum((_money(row["sem_ad_spend_amount"]) for row in existing), ZERO)
        ):
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SEM_PRIOR_PROFIT_MISMATCH", business_date=day
            )
        if not existing and order is not None:
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SEM_PRIOR_PROFIT_ORPHAN", business_date=day
            )
    for key in sorted(changed):
        row = daily_before[key]
        session.execute(
            DAILY_TABLE.update()
            .where(DAILY_TABLE.c.id == row["id"])
            .values(**daily_sem_values(row, source.booked.get(key, ZERO), now))
        )
    for row in new_rows:
        if _money(row["sem_ad_spend_amount"]) != source.booked[_key(row)]:
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SEM_NEW_ROW_AMOUNT_MISMATCH", business_date=day
            )
        session.execute(DAILY_TABLE.insert().values(**dict(row)))
    assert_sem_bookings(session, account, day, source)
    heartbeat()
    if affected:
        # Calculate the canonical SKU rollup from the *persisted* Daily Sales
        # basis, then discard the delete/insert and copy only allowed fields.
        projected = _preview_order(session, account, day, heartbeat)
        for sku in sorted(affected):
            if sku not in projected:
                raise DataPagesMartInvariantError(
                    "DATA_PAGES_SEM_PROFIT_ROW_MISSING", business_date=day
                )
            candidate = projected[sku]
            previous = order_before.get(sku)
            if previous is None:
                _require_sem_only(candidate, ORDER_ZERO_FIELDS, day)
                session.execute(ORDER_TABLE.insert().values(**dict(candidate)))
                continue
            if any(_money(previous[k]) != _money(candidate[k]) for k in ORDER_ZERO_FIELDS):
                raise DataPagesMartInvariantError(
                    "DATA_PAGES_SEM_NON_SEM_ROLLUP_CHANGED", business_date=day
                )
            allowed = ORDER_CHANGES | (ORDER_MEMBERSHIP if sku in new_membership else frozenset())
            values = {k: candidate[k] for k in allowed if k != "updated_at"}
            values["updated_at"] = now
            session.execute(
                ORDER_TABLE.update().where(ORDER_TABLE.c.id == previous["id"]).values(**values)
            )
    reserved = persist_sem_reserves(session, account, day, source)
    if sum(source.booked.values(), ZERO) + reserved != source.expected:
        raise DataPagesMartInvariantError("DATA_PAGES_SEM_SPEND_UNATTRIBUTED", business_date=day)
    assert_sem_profit_rollup(session, account, day)
    after = snapshot_automatic_marts(session, account, day)
    daily_after = _daily_map(after.daily.rows, day)
    order_after = {str(row["local_sku"]): row for row in after.order_profit.rows}
    if daily_after.keys() != daily_before.keys() | missing:
        raise DataPagesMartInvariantError("DATA_PAGES_SEM_DAILY_KEY_DRIFT", business_date=day)
    if order_after.keys() != order_before.keys() | (affected - order_before.keys()):
        raise DataPagesMartInvariantError("DATA_PAGES_SEM_PROFIT_KEY_DRIFT", business_date=day)
    for key, row in daily_before.items():
        allowed = DAILY_CHANGES if key in changed else frozenset()
        if not _non_sem_equal(row, daily_after[key], allowed):
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SEM_NON_SEM_DAILY_CHANGED", business_date=day
            )
    for sku, row in order_before.items():
        allowed = ORDER_CHANGES if sku in affected else frozenset()
        if sku in new_membership:
            allowed |= ORDER_MEMBERSHIP
        if not _non_sem_equal(row, order_after[sku], allowed):
            raise DataPagesMartInvariantError(
                "DATA_PAGES_SEM_NON_SEM_PROFIT_CHANGED", business_date=day
            )
    return len(changed) + len(new_rows)
