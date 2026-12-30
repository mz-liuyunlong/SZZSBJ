"""Separate operating daily averages from actual order-price evidence."""

from __future__ import annotations

from decimal import Decimal as D
from decimal import InvalidOperation

from sqlalchemy import text

from app.modules.product_management.calculations import (
    WFS_LOW_PRICE_SURCHARGE_USD as ADDON,
)
from app.modules.product_management.calculations import (
    wfs_low_price_surcharge_usd,
)
from app.modules.warehouse_wfs.lingxing_order_price import day_prices

PENDING = "wfs_order_price_pending"
PROOF = "wfs_order_surcharge_v1"


def key(r):
    return (r["store_id"], r["item_id"], (r["msku"] or "").strip())


def previous_day(db, account, day):
    rows = (
        db.execute(
            text("""
        SELECT store_id,item_id,msku,sales_qty,sales_amount,cost_quantity,
               sample_qty,sales_currency_code,wfs_low_price_surcharge_amount,
               wfs_fee_currency_code,wfs_fee_source,wfs_fee_total_amount,
               wfs_fee_expected_total_amount,source_lineage_json
        FROM mart_daily_sales_item_day
        WHERE source_account_ref=:account AND business_date_la=:day
          AND lower(trim(coalesce(platform_code,'walmart'))) IN ('walmart','10008')
    """),
            dict(account=account, day=day),
        )
        .mappings()
        .all()
    )
    old = {}
    for r in rows:
        k = key(r)
        old[k] = r if k not in old else None
    return old


def load_day(db, account, day, rows):
    scope = {key(r) for r in rows if r["sales_qty"] and r["sales_qty"] > 0}
    return day_prices(db, account, day, scope)


def consolidate(by_order, prices):
    evidence = []
    for snapshots in by_order.values():
        if not snapshots or None in snapshots or len({x[0] for x in snapshots}) != len(snapshots):
            continue
        pairs = {(q, prices.get(fid), sd) for _, fid, q, sd in snapshots}
        if len(pairs) == 1:
            q, price, _ = pairs.pop()
            if price is not None:
                evidence.append((q, price))
    return evidence, len(by_order)


def retained(row, old):
    if (
        not old
        or any(
            old.get(k) != row.get(k)
            for k in (
                "sales_qty",
                "sales_amount",
                "cost_quantity",
                "sample_qty",
                "sales_currency_code",
            )
        )
        or old.get("wfs_fee_currency_code") != "USD"
    ):
        return None
    extra = old.get("wfs_low_price_surcharge_amount")
    if extra is None or not 0 <= extra <= row["sales_qty"] * ADDON or extra % ADDON:
        return None
    if old.get("wfs_fee_source") == "product_management":
        base = old.get("wfs_fee_expected_total_amount")
    elif old.get("wfs_fee_source") == "wfs_anomaly_period":
        rate = (old.get("source_lineage_json") or {}).get("wfs_protected_base_usd")
        try:
            base = D(rate) * old["cost_quantity"] if rate else None
        except (InvalidOperation, TypeError):
            return None
    else:
        return None
    total = old.get("wfs_fee_total_amount")
    return (
        extra
        if base is not None and total is not None and abs(total - base - extra) <= D(".0001")
        else None
    )


def disputed_sale(row):
    from app.modules.integration_sync.data_pages_sample_isolation import SAMPLE_CONFLICT_WARNING

    return (
        (row.get("sales_qty") or 0) + (row.get("sample_qty") or 0) != row.get("cost_quantity")
        or (row.get("sample_amount") or 0) > (row.get("gross_sales_amount") or 0)
        or SAMPLE_CONFLICT_WARNING in (row.get("calculation_warnings_json") or [])
    )


def booked_extra(row, old):
    """Only reuse an amount reconciled to the same sale and a known fee basis."""
    value = retained(row, old)
    if value is None:
        raise ValueError("WFS_UNVERIFIED_PREVIOUS_EXTRA")
    return value


def decide(row, evidence, standard, old=None, disputed=False):
    """Return one replacement total. Never add a new amount to a booked amount."""
    qty = D(row["sales_qty"] or 0)
    records, count = (evidence or ([], 0))[:2]
    raw = bool(evidence and len(evidence) == 3)
    excess = raw and evidence[2] > qty
    if excess:
        # More raw units than billed. Never select an arbitrary subset.
        records = []
    if not qty or standard is False:
        return D(0), {"state": "exempt", "units": "0", "covered": "0"}
    if (
        disputed
        or standard is None
        or row.get("sales_currency_code") != "USD"
        or str(row.get("platform_code") or "walmart").strip().lower() not in ("10008", "walmart")
    ):
        records = []
    covered = sum((n for n, _ in records), D(0))
    amount = sum((n * price for n, price in records), D(0))
    low = sum(
        (
            n
            for n, price in records
            if wfs_low_price_surcharge_usd(price, standard_item=True) == ADDON
        ),
        D(0),
    )
    full = (
        len(records) == count
        and covered == qty
        and (
            evidence[2] == qty
            if raw
            else row["sales_amount"] is not None and abs(amount - row["sales_amount"]) <= D(".01")
        )
    )
    state = "complete"
    if not full:
        previous = retained(row, old)
        prior = ((old or {}).get("source_lineage_json") or {}).get(PROOF) or {}
        if prior.get("state") == DAILY:
            if previous is not None:
                previous = audit_extra(prior, previous)
            prior = prior["orders"]
        if covered >= qty:
            # Conflicting matched total. Never treat it as a complete price allocation.
            low = D(0)
        state = "partial"
        if previous is not None:
            if previous > low * ADDON or (
                prior.get("state") != "partial" and previous == low * ADDON
            ):
                low, state = previous / ADDON, "retained"
    proof = {"state": state, "units": str(int(low)), "covered": str(int(covered))}
    if raw:
        proof["observed_units"] = str(evidence[2])
        proof["price_field"] = "orderV2List.item_info.unit_price_amount"
        if excess:
            proof["hold"] = "order_quantity_exceeds_sales"
    return low * ADDON, proof


DAILY = "daily_average_v1"


def average_fee(amount, qty):
    # Compare before rounding. Both values already exclude verified samples.
    return qty * ADDON if qty > 0 and amount < qty * 10 else D(0)


def order_proof(row):
    proof = (row.get("source_lineage_json") or {}).get(PROOF) or {}
    return proof.get("orders", proof)


def audit_extra(proof, booked):
    if proof and proof.get("state") == DAILY:
        return D(proof["orders"]["units"]) * ADDON
    return booked


def operating(row, standard, old=None, disputed=False, evidence=None):
    """Classify orders for statement review only. All paid items use the daily average."""
    qty = D(row["sales_qty"] or 0)
    amount = row.get("sales_amount")
    if not qty:
        return D(0), {"state": "exempt", "units": "0", "covered": "0"}
    if (
        disputed
        or disputed_sale(row)
        or amount is None
        or amount < 0
        or qty < 0
        or qty % 1
        or row.get("sales_currency_code") != "USD"
        or str(row.get("platform_code") or "walmart").strip().lower() not in ("10008", "walmart")
    ):
        return decide(row, None, standard, old, True)
    # Keep the prior order allocation for statement checks only. An operating
    # daily average must never become evidence for an individual order.
    _, orders = decide(row, evidence, standard, old)
    fee = average_fee(amount, qty)
    return fee, {"state": DAILY, "orders": orders, "units": str(int(fee / ADDON)), "covered": "0"}


def uses_daily_average(row):
    return ((row.get("source_lineage_json") or {}).get(PROOF) or {}).get("state") == DAILY


def checked_extra(row):
    data = (row.get("source_lineage_json") or {}).get(PROOF)
    if data is None:
        return None
    qty = D(row["sales_qty"] or 0)
    units, covered = D(data["units"]), D(data["covered"])
    state = data["state"]
    if (
        (state == DAILY and (covered or units * ADDON != average_fee(row["sales_amount"], qty)))
        or state not in {DAILY, "complete", "retained", "partial", "exempt"}
        or units < 0
        or units > qty
        or units % 1
        or covered < 0
        or (state == "complete" and covered != qty)
        or (state == "partial" and units > covered)
        or (state == "exempt" and units)
    ):
        raise ValueError("WFS_SURCHARGE_INCONSISTENT")
    return units * ADDON
