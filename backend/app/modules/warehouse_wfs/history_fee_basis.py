"""Historical WFS fee bases. Use booked components, never a retail day average."""

from collections import defaultdict
from decimal import Decimal

from sqlalchemy import text

from app.modules.product_management.calculations import wfs_low_price_surcharge_usd

# Both readers bind the same daily sales alias d. For ordinary historical rows,
# require the charged total, expected base and add-on to reconcile independently.
# Protected rows may have a different operating total, but never infer their base
# by subtracting a surcharge from an anomaly rate.
BASE_UNIT_SQL = """
CASE
 WHEN d.cost_quantity > 0 AND d.cost_quantity = trunc(d.cost_quantity)
  AND d.wfs_fee_expected_unit_amount > 0
  AND d.wfs_low_price_surcharge_amount BETWEEN 0 AND d.cost_quantity
  AND d.wfs_low_price_surcharge_amount = trunc(d.wfs_low_price_surcharge_amount)
 THEN CASE
   WHEN d.wfs_fee_expected_total_amount > 0
    AND abs(d.wfs_fee_expected_unit_amount * d.cost_quantity
        - d.wfs_fee_expected_total_amount) <= 0.0001
    AND (d.wfs_fee_source = 'wfs_anomaly_period'
         OR abs(d.wfs_fee_total_amount - d.wfs_fee_expected_total_amount
                - d.wfs_low_price_surcharge_amount) <= 0.0001)
     THEN d.wfs_fee_expected_unit_amount
   WHEN d.wfs_fee_source = 'product_management'
    AND coalesce(d.wfs_fee_actual_total_amount, 0) = 0
    AND d.wfs_low_price_surcharge_amount > 0
    AND d.wfs_fee_expected_total_amount > 0
    AND abs(d.wfs_fee_total_amount - d.wfs_fee_expected_total_amount
            - d.wfs_low_price_surcharge_amount) <= 0.0001
    AND abs(d.wfs_fee_expected_unit_amount * d.cost_quantity
            - d.wfs_fee_total_amount) <= 0.0001
    AND abs(round(d.wfs_fee_expected_total_amount / nullif(d.cost_quantity,0), 4)
            * d.cost_quantity - d.wfs_fee_expected_total_amount) <= 0.0001
     THEN round(d.wfs_fee_expected_total_amount / nullif(d.cost_quantity,0), 4)
 END
END
"""


# Reconcile the ledger with the operating fee above. Compare raw order
# evidence only to the independent order allocation, including on mixed days.
ORDER_EXTRA_SQL = """
CASE WHEN to_jsonb(d)->'source_lineage_json'->'wfs_order_surcharge_v1'->>'state'='daily_average_v1'
 THEN (to_jsonb(d)->'source_lineage_json'->'wfs_order_surcharge_v1'->'orders'->>'units')::numeric
 ELSE d.wfs_low_price_surcharge_amount END
"""


# Include partial and retained bookings in ordinary history only. A pending
# review needs independent, reconciled data from the original sales date.
def review_days(session, account, store, orders):
    days = sorted({o.day for o in orders.values() if o.day is not None})
    if not days:
        return {}
    rows = session.execute(
        text(f"""
        SELECT d.item_id, trim(d.msku), d.business_date_la,
               min({BASE_UNIT_SQL}), min(d.cost_quantity),
               min({ORDER_EXTRA_SQL}), min(d.sales_amount)
        FROM mart_daily_sales_item_day d
        WHERE d.source_account_ref=:ac AND d.store_id=:st
          AND d.business_date_la=ANY(:days)
          AND lower(trim(coalesce(d.platform_code,'walmart'))) IN ('walmart','10008')
        GROUP BY 1,2,3
        HAVING count(*)=1 AND min(d.wfs_fee_currency_code)='USD'
          AND min(d.sales_currency_code)='USD'
          AND min(d.wfs_fee_source)='product_management'
          AND coalesce(min(d.wfs_fee_actual_total_amount),0)=0
          AND min(d.sales_qty)=min(d.cost_quantity)
          AND min(d.sales_amount)>0
          AND coalesce(min(d.source_lineage_json->'wfs_order_surcharge_v1'->'orders'->>'state'),
                   min(d.source_lineage_json->'wfs_order_surcharge_v1'->>'state'),'')
              NOT IN ('partial','retained')
    """),
        dict(ac=account, st=store, days=days),
    )
    return {
        (item, sku, day): (fee, qty, extra, sales)
        for item, sku, day, fee, qty, extra, sales in rows
        if fee is not None
    }


def legacy_review(e):
    return (
        e.evidence_status == "REVIEW_REQUIRED"
        and getattr(e, "is_backtest", True) is False
        and e.fee_scope_status == "verified_wfs"
        and getattr(e, "standard_fee_source", None) == "product_management_default_unconfirmed"
        and getattr(e, "rule_version", None) == "sku-pricing-defaults-v1"
    )


def reviewed_orders(e, actual, eligible, booked, *, bill_vote=False):
    """Keep only unambiguous order-level charges within each matched LA day."""
    groups = defaultdict(list)
    sku = e.msku.strip()
    for sample in actual.order_samples:
        key = (e.item_id, sku, sample.platform_order_no)
        o = eligible.get(key)
        if o is not None:
            groups[o.day].append((key, sample, o))

    valid = {}
    has_low = False
    for day, records in groups.items():
        row = booked.get((e.item_id, sku, day))
        if not row:
            continue
        base, qty, extra, amount = row
        if base != e.standard_unit_fee or qty <= 0 or not 0 <= extra <= qty:
            continue
        units = sales = low = Decimal(0)
        seen = set()
        rates = set()
        for key, x, order in records:
            price = x.retail_unit_price_usd
            add = wfs_low_price_surcharge_usd(price, standard_item=True)
            if (
                key in seen
                or add is None
                or x.unit_fee <= add
                or order.qty != x.sales_units
                or order.qty <= 0
                or order.qty % 1
            ):
                break
            seen.add(key)
            units += order.qty
            sales += price * order.qty
            low += add * order.qty
            rates.add(x.unit_fee - add)
        else:
            if (
                units > qty
                or (not bill_vote and len(rates) != 1)
                or sales > amount + Decimal("0.01")
            ):
                continue
            if units == qty:
                if low != extra or abs(sales - amount) > Decimal("0.01"):
                    continue
            elif (extra, low) not in ((0, 0), (qty, units)):
                # A subset cannot allocate a mixed day's historical surcharge.
                continue
            has_low |= low > 0
            valid.update((key, order) for key, _, order in records)
    return valid, True if has_low else None


# The read-only evidence view can run against older, narrower projections.
# Missing component columns cannot prove a second dollar is due.
_DISPLAY_BASE = BASE_UNIT_SQL
for _name in (
    "wfs_fee_expected_total_amount",
    "wfs_fee_total_amount",
    "wfs_fee_actual_total_amount",
    "wfs_fee_source",
):
    _type = "text" if _name == "wfs_fee_source" else "numeric"
    _DISPLAY_BASE = _DISPLAY_BASE.replace("d." + _name, f"CAST(to_jsonb(d)->>'{_name}' AS {_type})")

DISPLAY_UNIT_SQL = f"""
CASE WHEN to_jsonb(d)->'source_lineage_json'->'wfs_order_surcharge_v1'->>'state'='daily_average_v1'
     THEN CASE WHEN to_jsonb(d)->'source_lineage_json'->'wfs_order_surcharge_v1'->'orders'->>'state'
                 IN ('complete','exempt')
          THEN CASE WHEN ({ORDER_EXTRA_SQL})=0 THEN ({_DISPLAY_BASE})
                    WHEN d.cost_quantity>0 AND ({ORDER_EXTRA_SQL})=d.cost_quantity
                    THEN ({_DISPLAY_BASE}) + 1 END END
     WHEN (to_jsonb(d)->'source_lineage_json'->'wfs_order_surcharge_v1'->>'state')
            IN ('partial','retained') THEN NULL
     WHEN d.wfs_low_price_surcharge_amount=0 THEN d.wfs_fee_expected_unit_amount
     WHEN d.cost_quantity>0 AND d.wfs_low_price_surcharge_amount=d.cost_quantity
          THEN ({_DISPLAY_BASE}) + 1
END
"""
