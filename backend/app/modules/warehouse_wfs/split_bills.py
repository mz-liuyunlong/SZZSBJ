"""Reconcile a consolidated WFS sale line without expanding it into PO charges."""

from collections import defaultdict
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from app.modules.product_management.calculations import wfs_low_price_surcharge_usd

# The enclosing query scopes sales, orders and charges to one account and store.
# A split needs an unambiguous ledger row, not the PO chosen by the rollup.
SPLIT_SQL = (
    "\n"
    ", multi AS MATERIALIZED (\n"
    "    SELECT item_id,sku,customer_no FROM current_orders\n"
    "    GROUP BY item_id,sku,customer_no HAVING count(*)>1\n"
    "), headers AS MATERIALIZED (\n"
    "    SELECT l.*, row_number() OVER () AS gid\n"
    "    FROM sale_lines l JOIN multi USING(item_id,sku,customer_no)\n"
    "    JOIN (SELECT item_id,sku,customer_no FROM sale_lines\n"
    "          GROUP BY 1,2,3 HAVING count(*)=1) one_row USING(item_id,sku,customer_no)\n"
    "    WHERE l.quantity>0 AND l.quantity=trunc(l.quantity) AND l.signed_fee<0\n"
    "      AND l.po IS NOT NULL AND l.period_key IS NOT NULL AND l.line_no IS NOT NULL\n"
    "), events AS MATERIALIZED (\n"
    "    SELECT h.gid, nullif(trim(d.purchase_order_no),'') AS po,\n"
    "        nullif(trim(d.lx_line_id::text),'') AS detail_id,\n"
    "        trim(d.transaction_type) AS kind,\n"
    "        trim(d.transaction_description) AS descr,\n"
    "        d.ship_qty AS units, d.amount,\n"
    "        (trim(d.partner_item_id)=h.sku AND d.currency_code='USD'\n"
    "         AND d.raw_request_ref_id IS NOT NULL AND d.report_key=h.period_key\n"
    "         AND coalesce(nullif(trim(d.customer_order_line_no),''),\n"
    "                      nullif(trim(d.purchase_order_line_no),''))=h.line_no\n"
    "         AND coalesce(trim(d.partner_gtin),'')=h.gtin\n"
    "         AND (CASE WHEN trim(d.transaction_description)='WFS Fulfillment fee'\n"
    "                    THEN d.amount<0 AND coalesce(d.ship_qty,0)=0\n"
    "                   WHEN trim(d.transaction_description) IN\n"
    "                       ('Customer Return Reversal','CUSTOMER RETURN REFUND "
    "REVERSAL-LOST LATER DELIVERED')\n"
    "                    THEN false\n"
    "                   WHEN trim(d.transaction_type)='Sale'\n"
    "                    THEN d.amount>0 AND d.ship_qty>0 AND "
    "d.ship_qty=trunc(d.ship_qty::numeric)\n"
    "                     AND (lower(trim(d.fulfillment_type)) LIKE '%wfs%'\n"
    "                       OR lower(trim(d.fulfillment_type)) LIKE '%walmart-fulfilled%')\n"
    "                   WHEN trim(d.transaction_type)='Refund'\n"
    "                    THEN d.amount<0 AND d.ship_qty>0 AND "
    "d.ship_qty=trunc(d.ship_qty::numeric)\n"
    "                   ELSE false END)) IS TRUE AS ok\n"
    "    FROM headers h JOIN ods_lingxing_walmart_bill_lines d\n"
    "      ON d.source_account_ref=:a AND d.store_id=:s AND d.delete_flag=0\n"
    "     AND d.missing_since IS NULL AND trim(d.customer_order_no)=h.customer_no\n"
    "     AND (trim(d.partner_item_id)=h.sku OR nullif(trim(d.partner_item_id),'') IS NULL)\n"
    "    WHERE trim(d.transaction_description) IN\n"
    "         ('WFS Fulfillment fee','Customer Return Reversal',\n"
    "          'CUSTOMER RETURN REFUND REVERSAL-LOST LATER DELIVERED')\n"
    "       OR (trim(d.amount_type)='Product Price' AND trim(d.transaction_type) IN ('Sale',"
    "'Refund'))\n"
    "), pooled AS MATERIALIZED (\n"
    "    SELECT gid, bool_and(ok) AND count(*)=count(DISTINCT detail_id)\n"
    "           AND count(po)=count(*) AS valid\n"
    "    FROM events GROUP BY gid HAVING count(DISTINCT po)>1\n"
    "), parts AS MATERIALIZED (\n"
    "    SELECT gid,po,\n"
    "        sum(units) FILTER (WHERE kind='Sale' AND descr IS DISTINCT FROM 'WFS "
    "Fulfillment fee') AS sold,\n"
    "        sum(amount) FILTER (WHERE kind='Sale' AND descr IS DISTINCT FROM 'WFS "
    "Fulfillment fee') AS sales,\n"
    "        coalesce(sum(units) FILTER (WHERE kind='Refund'),0) AS returned,\n"
    "        coalesce(-sum(amount) FILTER (WHERE descr='WFS Fulfillment fee'),0) AS debit,\n"
    "        count(*) FILTER (WHERE kind='Sale' AND descr IS DISTINCT FROM 'WFS Fulfillment "
    "fee')=1 AS single_sale\n"
    "    FROM events GROUP BY gid,po\n"
    "), owners AS (\n"
    "    SELECT item_id,sku,p.po FROM headers h JOIN parts p USING(gid)\n"
    "    GROUP BY 1,2,3 HAVING count(*)=1\n"
    "), charged AS MATERIALIZED (\n"
    "    SELECT trim(f.msku) AS sku,trim(f.platform_order_no) AS po,\n"
    "           min(f.item_id) AS item_id, min(f.sales_num) AS units,\n"
    "           min(f.actual_fee_amount) AS amount, min(f.settlement_date) AS settled,\n"
    "           array_agg(f.collection_id ORDER BY f.collection_id) AS batches,\n"
    "           count(*)=count(DISTINCT f.collection_id)\n"
    "           AND count(DISTINCT (f.item_id,f.sales_num,f.actual_fee_amount,"
    "f.settlement_date))=1\n"
    "           AND bool_and((f.currency_code='USD' AND f.item_id IS NOT NULL\n"
    "                   AND f.sales_num>0 AND f.actual_fee_amount>0\n"
    "                   AND f.settlement_date IS NOT NULL) IS TRUE) AS ok\n"
    "    FROM fact_walmart_wfs_fee_actual f\n"
    "    JOIN (SELECT DISTINCT h.sku,p.po FROM headers h JOIN parts p USING(gid)\n"
    "          JOIN pooled USING(gid)) w\n"
    "      ON trim(f.platform_order_no)=w.po AND trim(f.msku)=w.sku\n"
    "    WHERE f.source_account_ref=:a AND f.store_id=:s\n"
    "      AND f.source_type='lingxing_profit_order_v2'\n"
    "    GROUP BY 1,2\n"
    "), pieces AS MATERIALIZED (\n"
    "    SELECT h.gid,h.item_id,h.sku,h.customer_no,h.period_key,h.line_no,h.gtin,\n"
    "           p.po,h.po AS formal_po,h.quantity AS qty,h.signed_fee,p.sold,p.returned,"
    "p.sales,p.debit,\n"
    "           o.sale_day,o.qty AS current_units,f.settled,f.batches,\n"
    "           (g.valid AND p.single_sale AND p.returned BETWEEN 0 AND p.sold\n"
    "            AND x.po IS NOT NULL AND o.qty>=p.sold\n"
    "            AND ((p.debit=0 AND f.po IS NULL) OR\n"
    "                (p.debit>0 AND f.ok AND f.item_id=h.item_id AND f.units=p.sold\n"
    "                 AND f.amount=p.debit AND f.settled>=o.sale_day))\n"
    "            AND NOT EXISTS (\n"
    "               SELECT 1 FROM sale_lines u WHERE u.item_id=h.item_id AND u.sku=h.sku\n"
    "               AND u.po=p.po AND u.customer_no IS DISTINCT FROM h.customer_no)\n"
    "           ) IS TRUE AS valid\n"
    "    FROM headers h JOIN pooled g USING(gid) JOIN parts p USING(gid)\n"
    "    LEFT JOIN owners x ON x.item_id=h.item_id AND x.sku=h.sku AND x.po=p.po\n"
    "    LEFT JOIN current_orders o ON o.item_id=h.item_id AND o.sku=h.sku\n"
    "      AND o.po=p.po AND o.customer_no=h.customer_no\n"
    "    LEFT JOIN charged f ON f.sku=h.sku AND f.po=p.po\n"
    "), balanced AS (\n"
    "    SELECT gid,sum(sold) AS gross,sum(debit) AS amount,\n"
    "           jsonb_object_agg(po,jsonb_build_array(current_units::text,sold::text,"
    "sales::text)) AS members\n"
    "    FROM pieces WHERE gid NOT IN (SELECT gid FROM pieces WHERE po IS NULL)\n"
    "    GROUP BY gid\n"
    "    HAVING bool_and(valid) AND bool_or(po=formal_po)\n"
    "       -- A parent PO can include the units of its fee-free child. Never\n"
    "       -- promote unexplained excess units to further charges or votes.\n"
    "       AND bool_and(current_units=sold OR debit>0)\n"
    "       AND (sum(current_units-sold)=0 OR\n"
    "            (count(*) FILTER (WHERE current_units>sold)=1\n"
    "             AND sum(current_units-sold)=sum(sold) FILTER (WHERE debit=0)))\n"
    "       AND count(DISTINCT sale_day)=1 AND count(DISTINCT settled)=1\n"
    "       AND count(DISTINCT batches)=1\n"
    "       AND sum(sold-returned)=min(qty) AND sum(debit)=-min(signed_fee)\n"
    "), anchors AS (\n"
    "    SELECT p.item_id,p.sku,p.po,p.period_key,p.sold AS qty,\n"
    "           jsonb_build_object('customer',p.customer_no,'line',p.line_no,'gtin',p.gtin,\n"
    "             'gross',b.gross::text,'amount',b.amount::text,'members',b.members,\n"
    "             'day',p.sale_day,'settled',p.settled,'debit',p.debit::text) AS allocation\n"
    "    FROM pieces p JOIN balanced b USING(gid)\n"
    "    WHERE p.current_units=p.sold AND p.debit>0\n"
    "), linked_orders AS (\n"
    "    SELECT o.*,NULL::jsonb AS allocation FROM ordinary o\n"
    "    WHERE NOT EXISTS (\n"
    "      SELECT 1 FROM pieces x WHERE x.item_id=o.item_id AND x.sku=o.sku\n"
    "      AND (x.po=o.po OR x.formal_po=o.po))\n"
    "    UNION ALL\n"
    "    SELECT * FROM anchors\n"
    ")\n"
)


class BillMap(dict):
    """Values keep the existing (period, matched PO quantity) interface."""

    def __init__(self):
        super().__init__()
        self.debits = {}
        self.allocations = {}
        # Exact statement money remains available even if price evidence is absent.
        self.reconciled = {}
        self.unpriced = set()


def read_links(db, account, store, rows):
    links = BillMap()
    candidates = {}
    for item, sku, po, period, qty, *rest in rows:
        key = item, sku, po
        if key in links:
            raise ValueError("WFS_DUPLICATE_BILL_LINK")
        links[key] = period, qty
        if len(rest) == 2 and rest[0] is None:
            links.debits[key] = rest[1]
        if rest and rest[0] is not None:
            candidates[key] = rest[0]
    if not candidates:
        return links

    # Resolve each real PO from its original line price. Neither ledger totals nor
    # the daily average are a substitute for Lingxing unit_price_amount.
    from app.modules.warehouse_wfs.lingxing_order_price import (
        _FILTER,
        _SELECT,
        _paid_lines,
        _read_lines,
    )

    pos = sorted({n for a in candidates.values() for n in a["members"]})
    stmt = _SELECT + _FILTER + " AND x.store_id=:store AND x.platform_order_no=ANY(:pos)"
    source = defaultdict(list)
    for row in _read_lines(db, stmt, dict(account=account, store=store, pos=pos)):
        source[row["sk"], row["pn"]].append(row)
    for key, a in candidates.items():
        it, sk, _ = key
        group = (account, store, it, sk, links[key][0], a["customer"], a["line"], a["gtin"])
        amounts = D(a["gross"]), D(a["amount"])
        if links.reconciled.setdefault(group, amounts) != amounts:
            raise ValueError("WFS_CONFLICTING_SPLIT_AMOUNT")
        prices = set()
        matched = []
        parent = None
        for n, (current, sold, sales) in a["members"].items():
            lines = source[sk, n]
            paid = _paid_lines(lines)
            if (
                not paid
                or len({r["oid"] for r in lines}) != 1
                or any(r["it"] != it or str(r["day"]) != a["day"] for r in lines)
                or sum(q for q, p in paid) != D(current)
                or any(p is None for q, p in paid)
            ):
                break
            # Corroboration only. Never derive the unit price from this amount.
            if any(p * D(sold) != D(sales) for q, p in paid):
                # Only a single expanded parent can carry the fee-free child units.
                # SQL already proved one customer, day, line, bill, exact gross and debit.
                # The provider recorded a six-place price on its larger quantity.
                if parent is not None or len(paid) != 1 or D(current) <= D(sold):
                    break
                q, raw = paid[0]
                if (
                    q != D(current)
                    or raw != raw.quantize(D("0.000001"))
                    or abs(raw * q - D(sales)) > min(D("0.0000005") * q, D("0.0001"))
                ):
                    break
                parent = raw, D(sold), D(sales)
            else:
                prices.update(p for q, p in paid)
            matched.extend(lines)
        else:
            if len(prices) == 1 and _paid_lines(matched):
                unit = prices.pop()
                if parent is not None:
                    raw, sold, sales = parent
                    # Both original prices must produce the same low-price decision.
                    # An independently priced sibling must explain the actual sale.
                    if unit * sold != sales or (raw < 10) != (unit < 10):
                        links.unpriced.add(key)
                        del links[key]
                        continue
                links.allocations[key] = (a, unit)
                continue
        links.unpriced.add(key)
        del links[key]
    return links


def collapse_votes(links, unique, disputed):
    """Combine validated anchors once. Keep the original debit precise to the cent."""
    alloc = getattr(links, "allocations", {})
    buckets = defaultdict(list)
    for key, (_, row) in unique.items():
        if key not in alloc:
            if key not in disputed:
                yield key, row
            continue
        a, price = alloc[key]
        group = (*key[:2], links[key][0], a["customer"], a["line"], a["gtin"])
        buckets[group].append((key, row, a, price))
    for rows in buckets.values():
        key, row, head, price = min(rows, key=lambda v: v[0])
        signatures = set()
        for k, r, a, x in rows:
            applicable = r["low_price_applicable"]
            extra = wfs_low_price_surcharge_usd(x, standard_item=applicable is not False)
            if (
                k in disputed
                or r["sale_date"] != a["day"]
                or r["_settled"] != a["settled"]
                or D(r["_amount"]) != D(a["debit"])
                or D(r["_qty"]) != D(a["members"][k[2]][1])
                or x != price
                or extra is None
                or (extra and applicable is None)
                or D(r["_extra"]) != extra
                or (D(a["debit"]) / D(r["_qty"])).quantize(D(".01"), ROUND_HALF_UP)
                != D(r["value"]) + extra
            ):
                break
            signatures.add((D(r["standard"]), applicable, extra, a["gross"], a["amount"]))
        else:
            if len(signatures) != 1:
                continue
            # This is one per-shipment-line observation, not an additional charge.
            gross, amount = D(head["gross"]), D(head["amount"])
            base = (amount / gross).quantize(D(".01"), ROUND_HALF_UP) - D(row["_extra"])
            if base > 0:
                yield (
                    key,
                    dict(
                        row,
                        value=str(base),
                        _qty=str(gross),
                        _amount=str(amount),
                        _split_keys=tuple(k for k, _, _, _ in rows),
                    ),
                )
