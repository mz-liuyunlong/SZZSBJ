"""Keep settled inputs authoritative during the operating cost replay only."""

import json
from decimal import Decimal

from sqlalchemy import text

from app.modules.base_data_linkage.replay_guard import ERROR
from app.modules.integration_sync import data_pages_business_rules_v2 as v
from app.modules.warehouse_wfs.order_surcharge import key
from app.modules.warehouse_wfs.settled_basis import period_adjustment

ZERO = Decimal(0)


def recovery_bases(db, account, day, rows, rates):
    """Require the same transition evidence before and after #534 restores a row."""
    today = getattr(rates, "normal_today", {})
    if not today:
        return {}
    candidates = {
        key(row)
        for row in rows
        if key(row) in today
        # Match #534's positive-quantity scope. A zero-quantity row follows
        # ordinary pricing and still goes through the shared WFS ledger guard.
        and (row["cost_quantity"] or ZERO) > 0
        and (
            row["wfs_fee_source"] == "wfs_anomaly_period"
            or (
                row["wfs_fee_source"] == "product_management"
                and row["wfs_fee_expected_unit_amount"] == today[key(row)]
            )
        )
    }
    # A stale anomaly label alone cannot prove a transition. Otherwise the
    # first replay clears the label and the second can choose a different fee.
    recovered = {}
    if not candidates:
        return recovered
    # One lookup per batch. Select the latest observation BEFORE testing for
    # abnormality, otherwise an older closed period could pin every normal day.
    prior = db.execute(
        text("""
        SELECT k.store_id,k.item_id,k.msku,p.charged_base,p.standard_base
        FROM jsonb_to_recordset(CAST(:keys AS jsonb)) AS k(store_id text,item_id text,msku text)
        CROSS JOIN LATERAL (
            SELECT r.charged_base,r.standard_base FROM ops_wfs_operating_rates r
            WHERE r.source_account_ref=:account AND r.store_id=k.store_id
              AND r.item_id=k.item_id AND r.msku=k.msku AND r.sale_day<:day
            ORDER BY r.sale_day DESC LIMIT 1
        ) p
        """),
        dict(
            account=account,
            day=day,
            keys=json.dumps([dict(store_id=s, item_id=i, msku=m) for s, i, m in candidates]),
        ),
    )
    for store, item, msku, charged, standard in prior:
        if period_adjustment(charged, standard):
            identity = store, item, msku
            recovered[identity] = today[identity]
    return recovered


def preserve_bookings(row, values, recoveries):
    """Use the original ledger inputs without editing the live sync calculator."""
    normal = recoveries.get(key(row))
    recovery = normal is not None
    if recovery:
        # A recovery and an immediately following SKU refresh must agree even
        # when today's catalog uses a different standard. Keep the new evidence
        # for the surcharge and never extend the recovery to a different day.
        qty = row["cost_quantity"]
        if normal <= 0 or not qty or qty < 0 or values["wfs_source"] != "product_management":
            raise ValueError(ERROR)
        expected = normal * qty
        total = expected + values["wfs_low_price_surcharge"]
        values.update(
            wfs_expected_unit=normal,
            wfs_expected_total=expected,
            wfs_unit=total / qty,
            wfs_total=total,
        )

    sales = row["sales_amount"] or ZERO
    refund = row["refund_amount"]
    if refund is not None and row["refund_currency_code"] != "USD":
        raise ValueError(ERROR)
    commission = row["commission_fee_amount"]
    if (
        not recovery
        and refund is not None
        and refund == values["refund_amount"]
        and commission == values["commission"]
    ):
        # No protected input differs. Keep the shared result verbatim.
        return
    missing = json.loads(values["missing_codes"])
    warnings = json.loads(values["warnings"])
    disputed = any(
        code in missing
        for code in (v.SAMPLE_CONFLICT_WARNING, "sample_exceeds_salestat_pending_review")
    )
    # NULL stays NULL on disk. Only an explicitly zero return count with
    # no outstanding refund issue can use zero for the profit calculation.
    flag = "refund_amount_missing"
    if (
        refund is None
        and row["return_qty"] == 0
        and flag not in (row["missing_cost_codes_json"] or [])
        and flag not in (row["calculation_warnings_json"] or [])
    ):
        refund = ZERO
    for codes in (missing, warnings):
        if refund is None or disputed:
            if flag not in codes:
                codes.append(flag)
        elif flag in codes:
            codes.remove(flag)
    over = "refund_amount_exceeds_paid_sales_amount"
    warnings = [c for c in warnings if c != over]
    if refund is not None and not disputed and refund > sales:
        warnings.append(over)
    # The commission replay has its own entry point. Never re-estimate an
    # existing booking from the average selling price in a cost-only replay.
    if commission is None and refund is not None and not disputed:
        commission = v._net_commission_after_refund(sales, refund, row["commission_rate"] or ZERO)
    values.update(
        commission=commission, missing_codes=json.dumps(missing), warnings=json.dumps(warnings)
    )
    costs = (
        values["purchase_total"],
        values["first_leg_total"],
        values["wfs_total"],
        values["storage_total"],
    )
    complete = all(x is not None for x in costs)
    if complete and not missing:
        values["cost_status"] = "complete"
    elif values["cost_status"] == "complete" or refund is None:
        values["cost_status"] = "partial"
    profit = capital = None
    if complete and refund is not None and commission is not None and not disputed:
        capital = costs[0] + costs[1]
        profit = (
            sales
            - (row["ad_spend_amount"] or ZERO)
            - (row["sem_ad_spend_amount"] or ZERO)
            - refund
            - commission
            - sum(costs)
        )
    values.update(
        gross_profit=profit,
        gross_margin=profit / sales if profit is not None and sales > 0 else None,
        roi=profit / capital if profit is not None and capital > 0 else None,
    )
