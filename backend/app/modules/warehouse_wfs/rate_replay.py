"""Sale-day WFS adjustments. The caller holds the account lock and transaction."""

import json
from collections import defaultdict
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from sqlalchemy import text

from app.modules.base_data_linkage.replay_guard import (
    assert_profit_rollup,
    assert_protected_daily,
    check_wfs,
)
from app.modules.warehouse_wfs import order_surcharge as lp
from app.modules.warehouse_wfs.history_fee_basis import BASE_UNIT_SQL
from app.modules.warehouse_wfs.settled_basis import exact_base, read

# Look at the complete latest observation, including normal and unchanged prices.
# Re-evaluate observed days even if their rounded base happens to be unchanged.
DAY_FILTER = """
 AND k.cost_quantity>0 AND lower(trim(coalesce(k.platform_code,'10008'))) IN ('walmart','10008')
 AND (SELECT abs(r.charged_base-r.standard_base)>:eps
             OR k.wfs_fee_source='wfs_anomaly_period'
             OR (k.wfs_fee_source='product_management'
                 AND coalesce(k.source_lineage_json->'wfs_order_surcharge_v1'->>'state','')
                     IN ('','retained','partial'))
      FROM ops_wfs_operating_rates r
      WHERE r.source_account_ref=k.source_account_ref
        AND r.store_id=k.store_id AND r.item_id=k.item_id
        AND r.msku=trim(k.msku) AND r.sale_day<=k.business_date_la
      ORDER BY r.sale_day DESC LIMIT 1)
"""


def raw_amounts(db, account, day, rates, observations):
    """Read exact amounts without consulting a deleted or partially rebuilt daily row."""
    scope = [
        (account, r.store_id, r.item_id, r.msku)
        for r in observations
        if r.observed_today
        and r.charged_base < r.standard_base
        and rates.get((r.store_id, r.item_id, r.msku)) is not None
    ]
    rates.day_debits = {}
    if scope:
        pieces = read(db, scope, day, day)
        rates.day_debits = {
            k[1:4]: v for k, v in pieces.items() if k[0] == account and str(k[4]) == str(day)
        }
    return rates


def refine_row(rates, row, extra, disputed=False):
    """Both refresh passes use the same fresh sales facts and the same final surcharge."""
    key = lp.key(row)
    fee = rates.get(key)
    pieces = getattr(rates, "day_debits", {}).get(key)
    if (
        fee is not None
        and pieces
        and not disputed
        and not row.get("sample_qty")
        and row["sales_qty"] == row["cost_quantity"]
        and row["sales_currency_code"] == "USD"
        and str(row.get("platform_code") or "10008").strip().lower() in ("walmart", "10008")
    ):
        precise = exact_base(fee, pieces, row["cost_quantity"], extra, row["sales_amount"])
        if precise is not None:
            rates[key] = fee = precise
    return fee


def amounts(old_fee, new_fee, old_profit, sales, purchase, freight):
    if old_profit is None:
        return None, None, None
    profit = old_profit - (new_fee - old_fee)
    capital = purchase + freight if purchase is not None and freight is not None else None
    return (
        profit,
        profit / sales if sales and sales > 0 else None,
        profit / capital if capital and capital > 0 else None,
    )


def adjust(row, rates, evidence):
    k = lp.key(row)
    was = row["wfs_fee_source"] == "wfs_anomaly_period"
    if k not in rates:
        if was:
            raise ValueError("WFS_MISSING_RATE_HISTORY")
        return
    normal = rates[k] is None
    if normal and not was and row["wfs_fee_source"] != "product_management":
        return
    qty = row["cost_quantity"]
    old = row["wfs_fee_total_amount"]
    if (
        not row["basis"]
        or not qty
        or qty <= 0
        or old is None
        or row["wfs_fee_source"] not in ("product_management", "wfs_anomaly_period")
        or row["wfs_fee_actual_total_amount"] not in (None, 0)
        or row["sales_currency_code"] != "USD"
        or row["wfs_fee_currency_code"] != "USD"
        or row["sales_qty"] is None
        or row["sales_qty"] < 0
    ):
        raise ValueError("WFS_BOOK_REQUIRES_REVIEW")
    eligible = rates.eligibility[k]
    old_extra = row["wfs_low_price_surcharge_amount"]
    disputed = lp.disputed_sale(row)
    extra, proof = lp.decide(row, evidence, eligible, row, disputed)
    if proof["state"] in ("partial", "retained"):
        # Reject corrupt books, but never override a newly verified partial amount.
        lp.booked_extra(row, row)
    rate = refine_row(rates, row, extra, disputed)
    basis = (
        getattr(rates, "normal_today", {}).get(k, row["basis"]) if normal and was else row["basis"]
    )
    charge = basis if normal else rate
    total = (charge * qty + extra).quantize(D("0.0001"), ROUND_HALF_UP)
    unit = (total / qty).quantize(D("0.0001"), ROUND_HALF_UP)
    source = "product_management" if normal else "wfs_anomaly_period"
    lineage = dict(row["source_lineage_json"] or {})
    for field in ("wfs_period_nonstandard", "wfs_protected_base_usd"):
        lineage.pop(field, None)
    lineage[lp.PROOF] = proof
    lineage["wfs_cost_basis"] = source
    if not normal:
        lineage.update(wfs_protected_base_usd=str(rate), wfs_period_nonstandard=eligible is False)
    if (total, unit, extra, source, lineage) == (
        old,
        row["wfs_fee_unit_amount"],
        old_extra,
        row["wfs_fee_source"],
        row["source_lineage_json"],
    ):
        return
    gross, margin, roi = amounts(
        old,
        total,
        row["gross_profit_amount"],
        row["sales_amount"],
        row["purchase_cost_total_usd"],
        row["first_leg_cost_total_usd"],
    )
    return dict(
        basis=basis,
        expected=basis * qty,
        total=total,
        unit=unit,
        extra=extra,
        source=source,
        profit=gross,
        margin=margin,
        roi=roi,
        lineage=json.dumps(lineage, default=str),
        id=row["id"],
    )


_DAY = """
UPDATE mart_daily_sales_item_day SET
 wfs_fee_expected_unit_amount=:basis, wfs_fee_expected_total_amount=:expected,
 wfs_fee_source=:source,wfs_fee_unit_amount=:unit,wfs_fee_total_amount=:total,
 wfs_low_price_surcharge_amount=:extra,source_lineage_json=CAST(:lineage AS jsonb),
 gross_profit_amount=:profit,gross_margin=:margin,roi=:roi,updated_at=now()
 WHERE source_account_ref=:account AND business_date_la=:day AND id=:id
"""
_PROFIT = """
UPDATE mart_order_profit_sku_day SET
 wfs_fee_total_amount=:total,wfs_low_price_surcharge_amount=:extra,
 gross_profit_amount=:profit,gross_margin=:margin,roi=:roi,updated_at=now()
 WHERE source_account_ref=:account AND business_date_la=:day AND local_sku=:sku
"""


def replay_wfs(db, account, day, where, args, rates):
    from app.modules.base_data_linkage import release_policy

    if not release_policy.allow_wfs_period_write():
        raise RuntimeError("WFS_PERIOD_PAUSED")
    query = f"""SELECT k.*, ({BASE_UNIT_SQL.replace("d.", "k.")}) AS basis
        FROM mart_daily_sales_item_day k WHERE ({where})
        AND k.cost_quantity>0
        AND lower(trim(coalesce(k.platform_code,'10008'))) IN ('walmart','10008')
        ORDER BY k.id FOR UPDATE OF k"""
    rows = db.execute(text(query), args).mappings().all()
    if not rows:
        return
    evidence = lp.load_day(db, account, day, rows)
    updates, changed = [], []
    deltas = defaultdict(lambda: [D(0), D(0)])
    for r in rows:
        v = adjust(r, rates, evidence.get(lp.key(r)))
        if not v:
            continue
        changed.append(r)
        updates.append(dict(v, account=account, day=day))
        pair = deltas[r["local_sku"] or r["item_id"]]
        pair[0] += v["total"] - r["wfs_fee_total_amount"]
        pair[1] += v["extra"] - r["wfs_low_price_surcharge_amount"]
    if not updates:
        return
    bind = dict(account=account, day=day, keys=sorted(deltas))
    suffix = " WHERE source_account_ref=:account AND business_date_la=:day AND "
    details = text(
        "SELECT * FROM mart_daily_sales_item_day"
        + suffix
        + "coalesce(nullif(local_sku,''),item_id)=ANY(:keys)"
    )
    profits = text(
        "SELECT * FROM mart_order_profit_sku_day"
        + suffix
        + "local_sku=ANY(:keys) ORDER BY local_sku FOR UPDATE"
    )
    old = db.execute(profits, bind).mappings().all()
    assert_profit_rollup(db.execute(details, bind).mappings().all(), old)
    for v in updates:
        if db.execute(text(_DAY), v).rowcount != 1:
            raise ValueError("WFS_DAILY_COUNT")
    for r in old:
        delta, addon = deltas[r["local_sku"]]
        if not delta and not addon:
            continue
        value = r["wfs_fee_total_amount"] + delta
        gp, margin, roi = amounts(
            r["wfs_fee_total_amount"],
            value,
            r["gross_profit_amount"],
            r["sales_amount"],
            r["purchase_cost_total_usd"],
            r["first_leg_cost_total_usd"],
        )
        params = dict(
            account=account,
            day=day,
            sku=r["local_sku"],
            total=value,
            extra=r["wfs_low_price_surcharge_amount"] + addon,
            profit=gp,
            margin=margin,
            roi=roi,
        )
        if db.execute(text(_PROFIT), params).rowcount != 1:
            raise ValueError("WFS_PROFIT_COUNT")
    after = db.execute(details, bind).mappings().all()
    ids = {r["id"] for r in changed}
    selected = [r for r in after if r["id"] in ids]
    assert_protected_daily(changed, selected)
    check_wfs(changed, selected, rates)
    assert_profit_rollup(after, db.execute(profits, bind).mappings().all())
