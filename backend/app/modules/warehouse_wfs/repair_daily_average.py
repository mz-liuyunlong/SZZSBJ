"""Explicit single LA day correction. No scheduler, source refresh or queue operations."""

import argparse
import hashlib
import json
from datetime import date
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from sqlalchemy import text

from app.modules.base_data_linkage import release_policy
from app.modules.base_data_linkage.replay_guard import assert_profit_rollup
from app.modules.base_data_linkage.sku_batch import acquire
from app.modules.warehouse_wfs import order_surcharge as lp
from app.modules.warehouse_wfs.history_fee_basis import BASE_UNIT_SQL
from app.modules.warehouse_wfs.operating_rates import period_rates
from app.modules.warehouse_wfs.rate_replay import projection, publish


def correction(row, rates):
    src = row["wfs_fee_source"]
    lineage = dict(row["source_lineage_json"] or {})
    qty = row["cost_quantity"]
    k = lp.key(row)
    if (
        src not in ("product_management", "wfs_anomaly_period")
        or not row["basis"]
        or row["wfs_fee_actual_total_amount"] not in (None, 0)
        or row["sales_currency_code"] != "USD"
        or row["wfs_fee_currency_code"] != "USD"
        or row["sales_qty"] is None
        or row["sales_qty"] < 0
        or row["sales_amount"] is None
        or row["sales_amount"] < 0
        or lp.disputed_sale(row)
    ):
        raise ValueError("WFS_REPAIR_REVIEW_SALE")
    was = src == "wfs_anomaly_period"
    if was != (rates.get(k) is not None) or (
        was and D(str(lineage.get("wfs_protected_base_usd") or 0)) != rates[k]
    ):
        raise ValueError("WFS_REPAIR_REVIEW_PERIOD")
    old = lp.booked_extra(row, row)
    if lp.checked_extra(row) != old:
        raise ValueError("WFS_REPAIR_REVIEW_PROOF")
    extra, proof = lp.operating(row, rates.eligibility.get(k), row)
    if proof["state"] != lp.DAILY:
        raise ValueError("WFS_REPAIR_REVIEW_QUANTITY")
    # Changing operating fees must never fabricate order evidence.
    proof["orders"] = lp.order_proof(row)
    lineage[lp.PROOF] = proof
    total = row["wfs_fee_total_amount"] + extra - old
    unit = (total / qty).quantize(D(".0001"), ROUND_HALF_UP)
    return projection(
        row,
        proof,
        lineage,
        total,
        unit,
        extra,
        src,
        row["basis"],
        row["wfs_fee_expected_total_amount"],
    )


def run_day(db, account, day, *, apply=False, digest=None, approval="", reason=""):
    if not release_policy.allow_wfs_period_write() or release_policy.ACTUAL_WFS_SALES_DATE_RELEASED:
        raise ValueError("WFS_REPAIR_DISABLED")
    if apply:
        if not (digest and approval.strip() and reason.strip()):
            raise ValueError("WFS_REPAIR_APPROVAL_REQUIRED")
        acquire(db, account)
    args = dict(account=account, day=day)
    lock = " FOR UPDATE" if apply else ""
    scope = " WHERE source_account_ref=:account AND business_date_la=:day"
    daily = (
        db.execute(
            text(
                f"SELECT d.*, ({BASE_UNIT_SQL}) AS basis FROM mart_daily_sales_item_day d"
                + scope
                + " ORDER BY id"
                + lock
            ),
            args,
        )
        .mappings()
        .all()
    )
    rows = [
        r
        for r in daily
        if (r["cost_quantity"] or 0) > 0
        and (r["sales_qty"] or 0) > 0
        and str(r["platform_code"] or "10008").strip().lower() in ("walmart", "10008")
        and ((r["source_lineage_json"] or {}).get(lp.PROOF) or {}).get("state")
        in ("partial", "retained", "complete", "exempt")
    ]
    rates = period_rates(db, account, day) if rows else None
    changes = {r["id"]: correction(r, rates) for r in rows}
    keys = {r["local_sku"] or r["item_id"] for r in rows}
    siblings = [r for r in daily if (r["local_sku"] or r["item_id"]) in keys]
    profits = (
        db.execute(
            text(
                "SELECT * FROM mart_order_profit_sku_day"
                + scope
                + " AND local_sku=ANY(:keys) ORDER BY local_sku"
                + lock
            ),
            dict(args, keys=sorted(keys)),
        )
        .mappings()
        .all()
        if keys
        else []
    )
    assert_profit_rollup(siblings, profits)
    payload = [
        lp.DAILY,
        account,
        day,
        list(map(dict, siblings)),
        list(map(dict, profits)),
        list(changes.values()),
    ]
    token = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    delta = sum(
        (changes[r["id"]]["extra"] - r["wfs_low_price_surcharge_amount"] for r in rows), D(0)
    )
    if apply:
        if token != digest:
            raise ValueError("WFS_REPAIR_STALE_PREVIEW")
        if rows:
            publish(db, account, day, rows, rates, changes, refresh_ratios=True)
            # A legacy expected unit could include the old add-on. Verify that
            # the next period replay will still recover the same pure base.
            booked = db.execute(
                text(
                    f"SELECT d.id, ({BASE_UNIT_SQL}) FROM mart_daily_sales_item_day d"
                    + scope
                    + " AND d.id=ANY(:ids)"
                ),
                dict(args, ids=list(changes)),
            )
            if dict(booked.all()) != {r["id"]: r["basis"] for r in rows}:
                raise ValueError("WFS_REPAIR_BASIS_CHANGED")
    return dict(
        account=account,
        day=day,
        rows=len(rows),
        skus=len(keys),
        fee_delta=delta,
        digest=token,
        apply=apply,
        approval=approval,
        reason=reason,
    )


def main():
    from app.db.session import get_session_factory

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--digest")
    parser.add_argument("--approval", default="")
    parser.add_argument("--reason", default="")
    parser.add_argument("--confirmed-open-period", action="store_true")
    args = parser.parse_args()
    if not vars(args).pop("confirmed_open_period") and args.apply:
        parser.error("Confirm an open accounting period before applying")
    with get_session_factory()() as db, db.begin():
        db.execute(
            text(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
                + ("" if args.apply else " READ ONLY")
            )
        )
        db.execute(text("SET LOCAL statement_timeout='20s'"))
        db.execute(text("SET LOCAL lock_timeout='500ms'"))
        result = run_day(db, **vars(args))
    print(json.dumps(result, default=str))


if __name__ == "__main__":
    main()
