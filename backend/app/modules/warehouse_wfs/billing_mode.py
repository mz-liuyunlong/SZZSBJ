"""Choose a WFS base fee from actual settlement periods. No scheduled work or writes."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from sqlalchemy import text

from app.modules.product_management.calculations import wfs_low_price_surcharge_usd
from app.modules.warehouse_wfs.split_bills import SPLIT_SQL, collapse_votes, read_links

# A collection window can include multiple statements or only half of one.
# Use the current sale lines, never a refund, order date or month as the period.
# Lingxing platform_order_no is Walmart's PO. On settlement sale lines
# platform_order_no is the CUSTOMER number, matched to Lingxing reference_no.
# Aggregate each side separately so split order and sale lines cannot fan out.
_BILL_LINKS = (
    "\n"
    "WITH sale_lines AS MATERIALIZED (\n"
    "    SELECT l.item_id, trim(l.msku) AS sku,\n"
    "           nullif(trim(l.purchase_order_no), '') AS po,\n"
    "           nullif(trim(l.platform_order_no), '') AS customer_no,\n"
    "           nullif(trim(l.period_key), '') AS period_key, l.quantity,\n"
    "           nullif(trim(l.order_line_no),'') AS line_no,\n"
    "           coalesce(trim(l.gtin),'') AS gtin, l.wfs_fulfillment_fee_usd AS signed_fee\n"
    "    FROM fact_settlement_order_lines l\n"
    "    WHERE l.source_account_ref=:a AND l.store_id=:s AND l.is_current\n"
    "      AND l.line_kind='sale' AND l.fulfillment_type='wfs'\n"
    "      AND l.item_id=ANY(:items) AND nullif(trim(l.msku),'') IS NOT NULL\n"
    "), statements AS (\n"
    "    SELECT item_id, sku, po, min(customer_no) AS customer_no,\n"
    "           min(period_key) AS period_key, sum(quantity) AS qty,\n"
    "           count(signed_fee)=count(*) AND bool_and(signed_fee<=0)\n"
    "             AND (count(*)=1 OR (count(line_no)=count(*) AND\n"
    "                 count(DISTINCT (line_no,gtin))=count(*))) AS unambiguous,\n"
    "           bool_and(quantity>0) AS positive, -sum(signed_fee) AS debit,\n"
    "           count(line_no)=count(*) AND count(signed_fee)=count(*)\n"
    "             AND bool_and(signed_fee<=0) AS split_ok\n"
    "    FROM sale_lines\n"
    "    WHERE po IS NOT NULL\n"
    "    GROUP BY item_id, sku, po\n"
    "    HAVING count(customer_no)=count(*) AND count(DISTINCT customer_no)=1\n"
    "       AND count(period_key)=count(*) AND count(DISTINCT period_key)=1\n"
    "       AND count(quantity)=count(*) AND bool_and(quantity>=0 AND "
    "quantity=trunc(quantity))\n"
    "), current_orders AS (\n"
    "    SELECT o.item_id, trim(o.msku) AS sku, trim(o.platform_order_no) AS po,\n"
    "           min(trim(o.reference_no)) AS customer_no, sum(o.quantity) AS qty,\n"
    "           min(o.business_date_la) AS sale_day\n"
    "    FROM fact_walmart_order_items o\n"
    "    WHERE o.source_account_ref=:a AND o.store_id=:s AND o.is_identity_current\n"
    "      AND o.item_id=ANY(:items) AND nullif(trim(o.platform_order_no),'') IS NOT NULL\n"
    "    GROUP BY o.item_id, trim(o.msku), trim(o.platform_order_no)\n"
    "    HAVING count(nullif(trim(o.reference_no),''))=count(*)\n"
    "       AND count(DISTINCT trim(o.reference_no))=1\n"
    "       AND count(nullif(trim(o.source_order_id),''))=count(*)\n"
    "       AND count(DISTINCT o.source_order_id)=1\n"
    "       AND count(o.business_date_la)=count(*) AND count(DISTINCT o.business_date_la)=1\n"
    "       AND count(o.quantity)=count(*) AND bool_and(o.quantity>0 AND "
    "o.quantity=trunc(o.quantity))\n"
    "), paired AS MATERIALIZED (\n"
    "    SELECT b.*, o.qty AS shipped, o.sale_day\n"
    "    FROM statements b\n"
    "    JOIN current_orders o USING (item_id,sku,po,customer_no)\n"
    "    WHERE NOT EXISTS (\n"
    "        SELECT 1 FROM sale_lines u\n"
    "        WHERE u.po IS NULL AND u.item_id=b.item_id\n"
    "          AND u.sku=b.sku AND u.customer_no=b.customer_no\n"
    "    )\n"
    "), refund_candidates AS MATERIALIZED (\n"
    "    -- Only investigate an actual shortfall. Require a recorded WFS debit,\n"
    "    -- identical quantities and amounts across snapshots, and no double entry.\n"
    "    SELECT p.item_id,p.sku,p.po,p.customer_no,p.period_key,p.shipped,p.qty,p.debit\n"
    "    FROM paired p\n"
    "    JOIN fact_walmart_wfs_fee_actual f\n"
    "      ON f.source_account_ref=:a AND f.store_id=:s AND f.item_id=p.item_id\n"
    "     AND trim(f.msku)=p.sku AND trim(f.platform_order_no)=p.po\n"
    "     AND f.source_type='lingxing_profit_order_v2'\n"
    "    WHERE p.qty < p.shipped AND p.debit>0 AND p.split_ok\n"
    "    GROUP BY p.item_id,p.sku,p.po,p.customer_no,p.period_key,p.shipped,p.qty,p.debit\n"
    "    HAVING count(*)=count(DISTINCT f.collection_id)\n"
    "       AND count(DISTINCT f.settlement_date)=1\n"
    "       AND bool_and((f.sales_num=p.shipped AND f.actual_fee_amount=p.debit\n"
    "           AND f.currency_code='USD' AND f.settlement_date>=p.sale_day) IS TRUE)\n"
    "), bill_events AS (\n"
    "    -- Read only active statement detail for the affected account, store and bill.\n"
    "    -- The ledger groups by customer line + GTIN. Do not sum tax or commission units.\n"
    "    SELECT c.item_id,c.sku,c.po,\n"
    "           coalesce(nullif(trim(d.customer_order_line_no),''),\n"
    "                    nullif(trim(d.purchase_order_line_no),''),'1') AS line_no,\n"
    "           coalesce(trim(d.partner_gtin),'') AS gtin,\n"
    "           d.ship_qty, d.amount,\n"
    "           CASE WHEN trim(d.transaction_description)='WFS Fulfillment fee' THEN 'debit'\n"
    "                WHEN trim(d.transaction_description) IN\n"
    "                     ('Customer Return Reversal','CUSTOMER RETURN REFUND REVERSAL-LOST "
    "LATER DELIVERED')\n"
    "                     THEN 'reversal'\n"
    "                ELSE trim(d.transaction_type) END AS event_kind,\n"
    "           lower(trim(d.fulfillment_type)) AS fulfillment,\n"
    "           (trim(d.customer_order_no)=c.customer_no AND trim(d.purchase_order_no)=c.po\n"
    "             AND trim(d.partner_item_id)=c.sku AND d.currency_code='USD'\n"
    "             AND d.raw_request_ref_id IS NOT NULL) IS TRUE AS valid_identity\n"
    "    FROM refund_candidates c\n"
    "    JOIN ods_lingxing_walmart_bill_lines d\n"
    "      ON d.source_account_ref=:a AND d.store_id=:s AND d.report_key=c.period_key\n"
    "     AND d.delete_flag=0 AND d.missing_since IS NULL\n"
    "     AND (trim(d.purchase_order_no)=c.po OR\n"
    "          (trim(d.customer_order_no)=c.customer_no AND\n"
    "           (nullif(trim(d.purchase_order_no),'') IS NULL OR EXISTS (\n"
    "              SELECT 1 FROM sale_lines u\n"
    "              WHERE u.item_id=c.item_id AND u.sku=c.sku AND u.po=c.po\n"
    "                AND u.line_no=coalesce(nullif(trim(d.customer_order_line_no),''),\n"
    "                                       nullif(trim(d.purchase_order_line_no),''),'1')\n"
    "                AND u.gtin=coalesce(trim(d.partner_gtin),'')\n"
    "           ))))\n"
    "     AND (trim(d.partner_item_id)=c.sku OR nullif(trim(d.partner_item_id),'') IS NULL)\n"
    "    WHERE trim(d.transaction_description) IN\n"
    "             ('WFS Fulfillment fee','Customer Return Reversal',\n"
    "              'CUSTOMER RETURN REFUND REVERSAL-LOST LATER DELIVERED')\n"
    "       OR (trim(d.amount_type)='Product Price' AND trim(d.transaction_type) IN ('Sale',"
    "'Refund'))\n"
    "), detail AS (\n"
    "    SELECT item_id,sku,po,line_no,gtin,\n"
    "           sum(ship_qty) FILTER (WHERE event_kind='Sale') AS sold,\n"
    "           coalesce(sum(ship_qty) FILTER (WHERE event_kind='Refund'),0) AS refunded,\n"
    "           coalesce(sum(amount) FILTER (WHERE event_kind='debit'),0) AS signed_fee,\n"
    "           count(*) FILTER (WHERE event_kind='Sale')=1\n"
    "           AND bool_and(valid_identity AND (CASE event_kind\n"
    "                WHEN 'Sale' THEN ship_qty>0 AND amount>0\n"
    "                    AND (fulfillment LIKE '%wfs%' OR fulfillment LIKE "
    "'%walmart-fulfilled%')\n"
    "                WHEN 'Refund' THEN ship_qty>0 AND amount<0\n"
    "                WHEN 'debit' THEN amount<0\n"
    "                ELSE false END) IS TRUE) AS confirmed\n"
    "    FROM bill_events GROUP BY item_id,sku,po,line_no,gtin\n"
    "), recorded AS (\n"
    "    SELECT l.item_id,l.sku,l.po,l.line_no,l.gtin,\n"
    "           min(l.quantity) AS net,min(l.signed_fee) AS signed_fee,count(*) AS copies\n"
    "    FROM sale_lines l JOIN refund_candidates c USING(item_id,sku,po)\n"
    "    GROUP BY l.item_id,l.sku,l.po,l.line_no,l.gtin\n"
    "), reconciled AS (\n"
    "    -- Reject extra, missing, duplicated or offsetting mismatched lines.\n"
    "    SELECT item_id,sku,po,sum(d.sold) AS gross,sum(d.refunded) AS returned\n"
    "    FROM recorded r FULL JOIN detail d USING(item_id,sku,po,line_no,gtin)\n"
    "    GROUP BY item_id,sku,po\n"
    "    HAVING bool_and((d.confirmed AND r.copies=1 AND d.sold>=d.refunded\n"
    "                     AND d.sold-d.refunded=r.net AND d.signed_fee=r.signed_fee) IS "
    "TRUE)\n"
    "), ordinary AS (\n"
    "    SELECT item_id,sku,po,period_key,qty FROM paired WHERE qty=shipped AND positive\n"
    "    UNION ALL\n"
    "    SELECT c.item_id,c.sku,c.po,c.period_key,c.shipped\n"
    "    FROM refund_candidates c JOIN reconciled r USING(item_id,sku,po)\n"
    "    WHERE r.gross=c.shipped AND r.returned>0 AND r.gross-r.returned=c.qty\n"
    ")\n"
)
_BILL_LINKS += SPLIT_SQL
VOTE_LINKS = (
    _BILL_LINKS
    + """
SELECT o.item_id, o.sku, o.po, o.period_key, o.qty, o.allocation,
       CASE WHEN s.unambiguous AND s.debit>0 THEN s.debit END AS statement_debit
FROM linked_orders o LEFT JOIN statements s USING(item_id,sku,po,period_key)
"""
)
BILLS = (
    _BILL_LINKS
    + """
SELECT item_id, sku, po, period_key, qty FROM linked_orders
"""
)
PEERS = (
    _BILL_LINKS
    + """
SELECT DISTINCT f.collection_id
FROM fact_walmart_wfs_fee_actual f
JOIN linked_orders b ON b.item_id=f.item_id AND b.sku=trim(f.msku)
 AND b.po=trim(f.platform_order_no) AND b.qty=f.sales_num
WHERE f.source_account_ref=:a AND f.store_id=:s
  AND f.source_type='lingxing_profit_order_v2' AND f.currency_code='USD'
  AND f.item_id=ANY(:items) AND b.period_key=ANY(:periods)
  AND f.collection_id<>:origin
ORDER BY f.collection_id
"""
)


def ballots(actual, item, standard, standard_item, evidence, orders, as_of):
    """Retain order identity until voting. A snapshot never supplies a second vote."""
    sku = actual.msku.strip()
    if (
        actual.fee_scope_status != "verified_wfs"
        or not sku
        or not item
        or not standard.is_finite()
        or standard <= 0
    ):
        return []
    out = []
    for x in actual.order_samples:
        number = x.platform_order_no
        o = orders.get((item, sku, number))
        price = x.retail_unit_price_usd
        if (
            not number
            or not number.strip()
            or o is None
            or o.day is None
            or not x.settlement_date
            or not o.day <= x.settlement_date <= as_of
            or o.settlement_date != x.settlement_date
            or o.qty != x.sales_units
            or not o.qty
            or o.qty <= 0
            or o.qty % 1
            or price is None
            or not price.is_finite()
            or price <= 0
            or not x.unit_fee.is_finite()
            or not o.actual_fee_amount
            or not o.actual_fee_amount.is_finite()
            or o.actual_fee_amount <= 0
            or (o.actual_fee_amount / o.qty).quantize(D(".01"), rounding=ROUND_HALF_UP)
            != x.unit_fee
        ):
            continue
        extra = wfs_low_price_surcharge_usd(price, standard_item=standard_item is not False)
        if extra is None or (standard_item is None and extra) or x.unit_fee <= extra:
            continue
        out.append(
            dict(
                item=item,
                sku=sku,
                sale_date=o.day.isoformat(),
                value=str(x.unit_fee - extra),
                standard=str(standard),
                evidence=str(evidence),
                low_price_applicable=standard_item,
                _order=number.strip(),
                _qty=str(o.qty),
                _amount=str(o.actual_fee_amount),
                _extra=str(extra),
                _settled=x.settlement_date.isoformat(),
                _account=actual.source_account_ref,
                _store=actual.store_id,
            )
        )
    return out


def identity(r):
    return r["item"], r["sku"], r["_order"]


def debit_matches(debit, amount):
    """Ordinary ballots require exact gross statement money before subtracting any addon."""
    if debit is None or amount is None:
        return False
    fee = D(str(debit))
    return fee.is_finite() and fee > 0 and fee == D(str(amount))


def decide(rows, links, account, store):
    """Return one order ballot per unique identity and the unique plurality per bill."""
    unique = {}
    disputed = set()
    for r in rows:
        if (r["_account"], r["_store"]) != (account, store):
            continue
        k = identity(r)
        if k not in links:
            continue
        period, quantity = links[k]
        if not period or D(r["_qty"]) != quantity:
            continue
        debits = getattr(links, "debits", {})
        if k in debits and not debit_matches(debits[k], r["_amount"]):
            disputed.add(k)
            continue
        # A repeated PO can certify a single base only when its cost basis agrees.
        try:
            standard = D(str(r.get("standard")))
        except ArithmeticError:
            standard = D(0)
        applicable = r.get("low_price_applicable")
        if (
            not standard.is_finite()
            or standard <= 0
            or "low_price_applicable" not in r
            or (applicable is not None and not isinstance(applicable, bool))
        ):
            disputed.add(k)
            continue
        facts = (
            r["sale_date"],
            r["_settled"],
            D(r["_qty"]),
            D(r["_amount"]),
            D(r["value"]),
            D(r["_extra"]),
            standard,
            applicable,
        )
        if k in unique and unique[k][0] != facts:
            disputed.add(k)
        else:
            unique.setdefault(k, (facts, r))
    by_bill = defaultdict(list)
    for k, row in collapse_votes(links, unique, disputed):
        by_bill[k[0], k[1], links[k][0]].append(row)
    result = {}
    for k, group in by_bill.items():
        counts = Counter(D(r["value"]) for r in group)
        top = max(counts.values())
        winners = [fee for fee, votes in counts.items() if votes == top]
        result[k] = (winners[0] if len(winners) == 1 else None, top, group)
    return result


def _siblings(db, account, store, params):
    from app.modules.base_data_linkage.plan import restore_collection
    from app.modules.warehouse_wfs.models import WfsSettlementCollection
    from app.modules.warehouse_wfs.settlement_repository import (
        WfsSettlementPersistenceError,
        rate_batch_candidate,
    )

    out = []
    from uuid import UUID

    from app.modules.warehouse_wfs.history_archive import active

    ids = {cid for (cid,) in db.execute(text(PEERS), params)}
    archive = active(db)
    if archive is not None:
        for (ac, st, it, _, _), (_, proof) in archive.past.items():
            if (
                ac == account
                and st == store
                and it in params["items"]
                and proof["period"] in params["periods"]
            ):
                ids.update(UUID(x) for x in proof["batches"] if x != str(params["origin"]))
    for cid in sorted(ids, key=str):
        c = db.get(WfsSettlementCollection, cid)
        if (
            c is None
            or c.source_account_ref != account
            or c.store_id != store
            or not rate_batch_candidate(c)
        ):
            continue
        # Same snapshot, partial SKU isolation, expiry, price and order checks.
        # This branch only appends in memory. Never calls save_batch or queue.
        one = []
        try:
            restore_collection(db, account, cid, _bill_sink=one)
        except WfsSettlementPersistenceError:
            # A damaged sibling batch cannot certify any peer orders.
            continue
        out.extend(one)
    return out


def load_bill_inputs(db, account, store, seeds, origin):
    """Read official statement membership and other eligible collection votes."""
    params = dict(a=account, s=store, items=sorted({r["item"] for r in seeds}))
    from app.modules.warehouse_wfs.history_archive import active

    links = read_links(db, account, store, db.execute(text(VOTE_LINKS), params))
    archive = active(db)
    if archive is not None:
        for (ac, st, it, sk, n), (_, proof) in archive.past.items():
            if ac == account and st == store and it in params["items"]:
                if (it, sk, n) in links or (it, sk, n) in links.unpriced:
                    raise ValueError("WFS_ARCHIVE_DUPLICATE_BILL")
                links[it, sk, n] = proof["period"], proof["qty"]
                links.debits[it, sk, n] = proof["fee"]
    touched = {
        (r["item"], r["sku"], links[identity(r)][0])
        for r in seeds
        if identity(r) in links and links[identity(r)][1] == D(r["_qty"])
    }
    peers = []
    if origin is not None and touched:
        params.update(origin=origin, periods=sorted({k[2] for k in touched}))
        peers = _siblings(db, account, store, params)
    return links, peers


def resolve(db, account, store, seeds, origin, *, as_of=None):
    if not seeds:
        return {}, {}
    links, peers = load_bill_inputs(db, account, store, seeds, origin)
    touched = {
        (r["item"], r["sku"], links[identity(r)][0])
        for r in seeds
        if identity(r) in links and links[identity(r)][1] == D(r["_qty"])
    }
    rows = [*seeds, *peers]
    if as_of is not None:
        rows = [r for r in rows if r["_settled"] <= as_of.isoformat()]
    decisions = decide(rows, links, account, store)
    return {k: v for k, v in decisions.items() if k in touched}, links


def _sale_day_rates(winner, members):
    """Never extend a winning high fee across a day with only normal debits."""
    from app.modules.warehouse_wfs.settled_basis import period_adjustment

    daily = defaultdict(list)
    for r in members:
        daily[r["sale_date"]].append(r)
    rates = {}
    for day, rows in daily.items():
        rates[day] = winner
        if winner is None:
            continue
        bases = {D(r["standard"]) for r in rows}
        if len(bases) != 1:
            rates[day] = None
            continue
        standard = bases.pop()
        high = {period_adjustment(D(r["value"]), standard) for r in rows}
        if high == {False} and period_adjustment(winner, standard):
            rates[day] = standard
        elif high == {True} and not period_adjustment(winner, standard):
            # A day of high debits alone cannot certify recovery.
            rates[day] = None
    return rates


def observations(decisions, links, seeds):
    """Respect confirmed recovery days inside a statement. Ties add no rate boundary."""
    days = defaultdict(list)
    for (i, sku, _period), (winner, _, members) in decisions.items():
        rates = _sale_day_rates(winner, members)
        for r in members:
            days[i, sku, r["sale_date"]].append((rates[r["sale_date"]], r))
    result = []
    touched = {identity(r) for r in seeds if identity(r) in links}
    for key, group in sorted(days.items()):
        fees = {fee for fee, _ in group}
        if len(fees) != 1 or None in fees:
            continue
        candidates = [
            r for _, r in group if any(k in touched for k in r.get("_split_keys", (identity(r),)))
        ]
        if not candidates:
            continue
        if len({(D(r["standard"]), r["low_price_applicable"]) for r in candidates}) != 1:
            continue
        row = min(candidates, key=lambda r: (r["_order"], r["evidence"]))
        result.append(
            dict(
                item=key[0],
                sku=key[1],
                sale_date=key[2],
                value=str(next(iter(fees))),
                standard=row["standard"],
                low_price_applicable=row["low_price_applicable"],
                evidence=row["evidence"],
            )
        )
    return result


class DailyRows(list):
    """One entry per sale day, with period membership for the locked history check."""

    def __init__(self, decisions, links, seeds):
        super().__init__(observations(decisions, links, seeds))
        self.decisions = decisions
        self.links = links
        self.seeds = seeds


def prepare_days(db, account, store, rows):
    if not any("_order" in r for r in rows):
        return rows
    if not all("_order" in r for r in rows):
        raise ValueError("WFS_MIXED_OBSERVATION_INPUT")
    origins = {r.get("_origin") for r in rows}
    if len(origins) != 1:
        raise ValueError("WFS_MULTIPLE_COLLECTION_INPUT")
    cutoffs = {r.get("_as_of") for r in rows}
    if len(cutoffs) != 1:
        raise ValueError("WFS_MIXED_CUTOFF")
    decisions, links = resolve(db, account, store, rows, origins.pop(), as_of=cutoffs.pop())
    return DailyRows(decisions, links, rows)


def protected_days(db, account, store, days):
    if not isinstance(days, DailyRows) or not days:
        return days
    decisions = dict(days.decisions)
    recorded = check_existing(db, account, store, decisions)
    # ON CONFLICT DO NOTHING also excludes identical days from the insert count.
    return [
        r
        for r in observations(decisions, days.links, days.seeds)
        if (r["item"], r["sku"], r["sale_date"]) not in recorded
    ]


def for_write(db, account, store, rows):
    return protected_days(db, account, store, prepare_days(db, account, store, rows))


def check_existing(db, account, store, decisions):
    dates = {
        (i, m, r["sale_date"]) for (i, m, _), (_, _, members) in decisions.items() for r in members
    }
    if not dates:
        return {}
    from datetime import date

    dates_sorted = sorted({date.fromisoformat(k[2]) for k in dates})
    stmt = text("""
        SELECT item_id, trim(msku), sale_day, charged_base,
               (to_jsonb(r)->>'standard_base')::numeric,
               (to_jsonb(r)->>'low_price_applicable')::boolean
        FROM ops_wfs_operating_rates r
        WHERE source_account_ref=:a AND store_id=:s
        AND item_id=ANY(:items) AND sale_day=ANY(:dates)
    """)
    params = dict(a=account, s=store, items=sorted({i for i, _, _ in dates}), dates=dates_sorted)
    recorded = {
        (i, m, d.isoformat()): (fee, *basis) for i, m, d, fee, *basis in db.execute(stmt, params)
    }
    for (i, m, p), (winner, n, group) in list(decisions.items()):
        rates = _sale_day_rates(winner, group)

        def conflict(row, i=i, m=m, rates=rates):
            prior = recorded.get((i, m, row["sale_date"]))
            if prior is None:
                return False
            selected = rates[row["sale_date"]]
            # Discounts and standard fees both close a period. Only accept
            # an identical verified basis and keep the recorded debit intact.
            if (
                len(prior) == 3
                and prior[1:] == (D(row["standard"]), row["low_price_applicable"])
                and selected is not None
                and prior[0] is not None
                and 0 < prior[0] <= prior[1]
                and 0 < selected <= prior[1]
            ):
                return False
            return prior[0] != selected or (
                len(prior) == 3
                and prior[1] is not None
                and prior[1:] != (D(row["standard"]), row["low_price_applicable"])
            )

        if any(conflict(r) for r in group):
            decisions[i, m, p] = (None, n, group)
    return recorded


def case_for_period(candidate, standard, decisions, item, sku):
    """Keep the persisted raw detector evidence unchanged. Limit new alerts to a winner."""
    options = [
        (max(r["_settled"] for r in rows), fee, count, rows)
        for (i, m, _), (fee, count, rows) in decisions.items()
        if (i, m) == (item, sku.strip())
    ]
    if not options:
        return None
    last = max(x[0] for x in options)
    latest = [x for x in options if x[0] == last]
    if len(latest) != 1:
        return None
    _, fee, count, rows = latest[0]
    if fee is None or fee <= standard.unit_fee:
        return None
    # Display one real gross fee and its corresponding standard with the same add-on.
    rep = max((r for r in rows if D(r["value"]) == fee), key=lambda r: (r["_settled"], r["_order"]))
    add = D(rep["_extra"])
    delta = fee - standard.unit_fee
    # Rows are the deduplicated members of this bill, including collapsed split anchors.
    # Preserve cents before rounding. Never borrow the parent batch's sample totals.
    differences = [
        D(r["_amount"]) - (D(r["standard"]) + D(r["_extra"])) * D(r["_qty"]) for r in rows
    ]
    theoretical = sum((max(x, D(0)) for x in differences), D(0)).quantize(D(".01"), ROUND_HALF_UP)
    net = sum(differences, D(0)).quantize(D(".01"), ROUND_HALF_UP)
    estimate = None
    if candidate.historical_units is not None and candidate.sales_coverage_status == "complete":
        estimate = (delta * candidate.historical_units).quantize(D(".01"), rounding=ROUND_HALF_UP)
    from datetime import date

    return replace(
        candidate,
        rule_version=candidate.rule_version[:56] + ":bill12",
        theoretical_overcharge=theoretical,
        net_sample_difference=net,
        estimated_sample_overcharge=theoretical,
        actual_unit_fee=fee + add,
        standard_unit_fee=standard.unit_fee + add,
        sample_orders=len(rows),
        sample_units=sum(D(r["_qty"]) for r in rows),
        latest_settlement_date=date.fromisoformat(last),
        unit_overcharge=delta,
        mode_count=count,
        legacy_estimated_overcharge=estimate,
    )


def prepare_live(db, collection, account, store, actuals, ids, standards, orders, effective):
    seeds = []
    for actual in actuals:
        items = ids.get(actual.msku, ())
        if len(items) != 1 or actual.unit_fee is None or not actual.order_samples:
            continue
        item = items[0]
        std = standards.get((account, store, item, actual.msku))
        if std is None or std.calculation_status != "ok":
            continue
        seeds.extend(
            ballots(
                actual,
                item,
                std.unit_fee,
                std.low_price_surcharge_applicable,
                None,
                orders,
                effective,
            )
        )
    decisions, _ = resolve(db, account, store, seeds, collection.id, as_of=effective)
    return decisions
