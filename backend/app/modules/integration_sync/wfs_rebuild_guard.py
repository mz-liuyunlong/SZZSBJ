"""Existing anomaly rows must survive a daily refresh until a normal observation."""

from sqlalchemy import text

from app.modules.base_data_linkage.replay_guard import check_wfs
from app.modules.warehouse_wfs.operating_rates import period_rates


def booked(db, account, day):
    return (
        db.execute(
            text("""
        SELECT source_account_ref,business_date_la,store_id,item_id,msku,
               wfs_fee_source,source_lineage_json
        FROM mart_daily_sales_item_day
        WHERE source_account_ref=:account AND business_date_la=:day
          AND wfs_fee_source='wfs_anomaly_period'
        FOR UPDATE
    """),
            dict(account=account, day=day),
        )
        .mappings()
        .all()
    )


def identity(row):
    return row["store_id"], row["item_id"], (row["msku"] or "").strip()


def frozen_rates(rows):
    """Paused periods never consult queued observations or roll a booking forward."""
    from decimal import Decimal

    from app.modules.warehouse_wfs.operating_rates import PeriodRates

    rates = PeriodRates([])
    for row in rows:
        if row.get("wfs_fee_source") != "wfs_anomaly_period":
            continue
        k = identity(row)
        src = row.get("source_lineage_json") or {}
        amount = Decimal(str(src.get("wfs_protected_base_usd") or 0))
        if k in rates or not amount.is_finite() or amount <= 0:
            raise ValueError("WFS_HISTORY_MISSING_OR_AMBIGUOUS")
        rates[k] = amount
        if src.get("wfs_period_nonstandard") is True:
            rates.nonstandard.add(k)
    return rates


def snapshot(db, account, day):
    old = booked(db, account, day)
    if not old:
        return {}, {}
    from app.modules.base_data_linkage import release_policy

    rates = (
        period_rates(db, account, day, True)
        if release_policy.allow_wfs_period_write()
        else frozen_rates(old)
    )
    previous = {identity(r): r for r in old}
    if len(previous) != len(old) or previous.keys() - rates.keys():
        raise ValueError("WFS_HISTORY_MISSING_OR_AMBIGUOUS")
    return previous, rates


def verify(db, account, day, previous, rates):
    if not previous and not rates:
        return
    rows = (
        db.execute(
            text("""
        SELECT source_account_ref,business_date_la,store_id,item_id,msku,
               wfs_fee_source,wfs_fee_currency_code,wfs_fee_expected_unit_amount,
               wfs_fee_total_amount,wfs_fee_unit_amount,wfs_low_price_surcharge_amount,
               cost_quantity,sales_amount,sales_qty,source_lineage_json
        FROM mart_daily_sales_item_day
        WHERE source_account_ref=:account AND business_date_la=:day
    """),
            dict(account=account, day=day),
        )
        .mappings()
        .all()
    )
    seen = set()
    for r in rows:
        k = identity(r)
        if (
            k not in previous
            and rates.get(k) is None
            and r["wfs_fee_source"] != "wfs_anomaly_period"
        ):
            continue
        if k in seen:
            raise ValueError("WFS_DUPLICATE_IDENTITY")
        seen.add(k)
        old_source = previous[k]["wfs_fee_source"] if k in previous else None
        check_wfs([dict(r, wfs_fee_source=old_source)], [r], rates)
    if previous.keys() - seen:
        raise ValueError("WFS_PROTECTED_ROW_LOST")
