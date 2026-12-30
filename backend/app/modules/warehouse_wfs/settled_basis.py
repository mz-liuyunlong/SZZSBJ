"""Independent WFS charge proof, for fee accounting only. No alert mutations."""

import json
from collections import defaultdict
from datetime import UTC
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from app.modules.warehouse_wfs.order_surcharge import audit_extra, order_proof

# CORE START
# One PO, one customer and one sale. Split POs stay in split_bills.
# Refunds affect the net sale line but do not undo a separate shipping debit.
DETAIL_SQL = (
    "\n"
    "WITH wanted AS MATERIALIZED (\n"
    " SELECT DISTINCT * FROM jsonb_to_recordset(CAST(:scope AS jsonb))\n"
    " AS w(ac text,st text,it text,sk text)\n"
    "), blocked_samples AS MATERIALIZED (\n"
    " SELECT m.source_account_ref ac,m.store_id st,m.platform_order_no pn,m.source_order_id "
    "oid\n"
    " FROM fact_walmart_sample_order_items m JOIN (SELECT DISTINCT ac,st FROM wanted) w\n"
    " ON w.ac=m.source_account_ref AND w.st=m.store_id\n"
    " WHERE m.is_valid_sample OR m.is_cancelled\n"
    "), candidates AS MATERIALIZED (\n"
    " SELECT w.*,trim(o.platform_order_no) pn, trim(o.reference_no) customer,\n"
    "        o.business_date_la AS dt,o.quantity AS qty\n"
    " FROM wanted w JOIN fact_walmart_order_items o\n"
    " ON o.source_account_ref=w.ac AND o.store_id=w.st AND trim(o.msku)=w.sk\n"
    " WHERE o.is_identity_current AND o.item_id=w.it AND o.is_sample_order IS FALSE\n"
    " AND o.order_status_raw='9' AND o.quantity>0 AND o.quantity=trunc(o.quantity)\n"
    " AND nullif(trim(o.platform_order_no),'') IS NOT NULL AND nullif(trim(o.reference_no),"
    "'') IS NOT NULL\n"
    " AND o.business_date_la BETWEEN CAST(:since AS date) AND CAST(:until AS date)\n"
    " AND NOT EXISTS (SELECT 1 FROM blocked_samples m WHERE m.ac=w.ac AND m.st=w.st\n"
    "      AND m.pn=o.platform_order_no)\n"
    " AND NOT EXISTS (SELECT 1 FROM blocked_samples m WHERE m.ac=w.ac AND m.st=w.st\n"
    "      AND m.oid=o.source_order_id)\n"
    " UNION ALL\n"
    " SELECT r.ac,r.st,r.it,r.sk,r.pn,r.customer,r.dt,r.qty\n"
    " FROM jsonb_to_recordset(CAST(:retired AS jsonb))\n"
    " AS r(ac text,st text,it text,sk text,pn text,customer text,dt date,qty numeric)\n"
    " JOIN wanted w USING(ac,st,it,sk)\n"
    " WHERE r.dt BETWEEN CAST(:since AS date) AND CAST(:until AS date)\n"
    " AND NOT EXISTS (SELECT 1 FROM fact_walmart_order_items x\n"
    "       WHERE x.source_account_ref=r.ac AND x.store_id=r.st AND x.is_identity_current\n"
    "       AND trim(x.platform_order_no)=r.pn AND trim(x.msku)=r.sk)\n"
    "), one_order AS MATERIALIZED (\n"
    " SELECT * FROM (SELECT c.*,count(*) OVER (PARTITION BY ac,st,sk,pn) hits FROM "
    "candidates c) q\n"
    " WHERE hits=1\n"
    "), ledger AS MATERIALIZED (\n"
    " SELECT ac,st,it,sk,trim(l.purchase_order_no) pn,trim(l.platform_order_no) customer,\n"
    " trim(l.period_key) period,l.quantity net,-l.wfs_fulfillment_fee_usd debit,\n"
    " count(*) OVER (PARTITION BY ac,st,sk,trim(l.purchase_order_no)) po_count,\n"
    " count(*) OVER (PARTITION BY ac,st,sk,trim(l.platform_order_no)) customer_count\n"
    " FROM wanted w JOIN (SELECT DISTINCT ac,st,sk FROM one_order) hit USING(ac,st,sk)\n"
    " JOIN fact_settlement_order_lines l ON l.source_account_ref=ac\n"
    " AND l.store_id=st AND l.item_id=it AND trim(l.msku)=sk\n"
    " WHERE l.is_current AND l.line_kind='sale' AND l.fulfillment_type='wfs'\n"
    "), paired AS MATERIALIZED (\n"
    " SELECT o.*,period,net,debit FROM one_order o JOIN ledger USING(ac,st,it,sk,pn,"
    "customer)\n"
    " WHERE po_count=1 AND customer_count=1 AND period<>'' AND debit>0 AND net>=0 AND "
    "net<=qty\n"
    "), raw_events AS MATERIALIZED (\n"
    " SELECT p.ac,p.st,p.it,p.sk,p.pn,p.customer,p.period,p.dt,p.qty,p.net,p.debit,\n"
    " d.lx_line_id AS uid, d.amount amount,d.ship_qty units,\n"
    " CASE WHEN trim(d.transaction_description)='WFS Fulfillment fee' THEN 'fee'\n"
    "      WHEN trim(d.transaction_description) IN ('Customer Return Reversal',\n"
    "        'CUSTOMER RETURN REFUND REVERSAL-LOST LATER DELIVERED') THEN 'reverse'\n"
    "      ELSE trim(d.transaction_type) END kind,\n"
    " (d.raw_request_ref_id IS NOT NULL AND d.currency_code='USD'\n"
    "  AND trim(d.customer_order_no)=p.customer AND d.report_key=p.period\n"
    "  AND (trim(d.transaction_type)<>'Sale' OR trim(d.amount_type)<>'Product Price'\n"
    "       OR lower(d.fulfillment_type) LIKE '%wfs%' OR lower(d.fulfillment_type) LIKE "
    "'%walmart-fulfilled%')\n"
    "  AND nullif(trim(d.lx_line_id::text),'') IS NOT NULL) IS TRUE ok\n"
    " FROM paired p JOIN ods_lingxing_walmart_bill_lines d ON d.store_id=p.st\n"
    " AND d.source_account_ref=p.ac AND trim(d.purchase_order_no)=p.pn\n"
    " AND trim(d.partner_item_id)=p.sk AND d.delete_flag=0 AND d.missing_since IS NULL\n"
    " WHERE trim(d.transaction_description) IN ('WFS Fulfillment fee','Customer Return "
    "Reversal',\n"
    " 'CUSTOMER RETURN REFUND REVERSAL-LOST LATER DELIVERED')\n"
    " OR (trim(d.amount_type)='Product Price' AND trim(d.transaction_type) IN ('Sale',"
    "'Refund'))\n"
    "), confirmed AS MATERIALIZED (\n"
    " SELECT ac,st,it,sk,pn,customer,period,dt,qty,net,debit,\n"
    "        sum(amount) FILTER (WHERE kind='Sale') AS gross\n"
    " FROM raw_events GROUP BY ac,st,it,sk,pn,customer,period,dt,qty,net,debit\n"
    " HAVING count(*)=count(DISTINCT uid) AND count(*) FILTER (WHERE kind='Sale')=1\n"
    " AND bool_and(ok AND (CASE kind WHEN 'Sale' THEN units>0 AND amount>0\n"
    "     WHEN 'Refund' THEN units>0 AND amount<0 WHEN 'fee' THEN amount<0 ELSE false END) "
    "IS TRUE)\n"
    " AND sum(units) FILTER (WHERE kind='Sale')=qty\n"
    " AND coalesce(sum(units) FILTER (WHERE kind='Refund'),0)=qty-net\n"
    " AND -sum(amount) FILTER (WHERE kind='fee')=debit\n"
    "), snapshots AS MATERIALIZED (\n"
    " SELECT p.*,f.collection_id bid,f.settlement_date sd,\n"
    " (f.currency_code='USD' AND f.sales_num=p.qty AND f.actual_fee_amount=p.debit\n"
    " AND f.item_id=p.it AND f.settlement_date>=p.dt) IS TRUE ok\n"
    " FROM confirmed p JOIN fact_walmart_wfs_fee_actual f ON f.source_account_ref=p.ac\n"
    " AND f.store_id=p.st AND trim(f.msku)=p.sk AND trim(f.platform_order_no)=p.pn\n"
    " WHERE f.source_type='lingxing_profit_order_v2'\n"
    "), batch_scope AS MATERIALIZED (\n"
    " SELECT b.* FROM gov_wfs_settlement_collections b JOIN\n"
    " (SELECT DISTINCT bid FROM snapshots) ids ON b.id=ids.bid\n"
    " WHERE b.finished_at IS NOT NULL AND b.run_id IS NOT NULL AND "
    "b.wfs_scope_status='verified_wfs'\n"
    "), batch_sizes AS MATERIALIZED (\n"
    " SELECT b.id,count(*) n FROM batch_scope b JOIN fact_walmart_wfs_fee_actual f\n"
    " ON f.collection_id=b.id AND f.source_account_ref=b.source_account_ref AND "
    "f.store_id=b.store_id\n"
    " AND f.settlement_date BETWEEN b.window_start AND b.window_end\n"
    " GROUP BY b.id\n"
    "), batches AS MATERIALIZED (\n"
    " SELECT b.* FROM batch_scope b LEFT JOIN batch_sizes n ON n.id=b.id\n"
    " WHERE b.verified_count=coalesce(n.n,0)\n"
    "), quarantine AS MATERIALIZED (\n"
    " SELECT b.id,e.safe_details FROM batches b JOIN gov_integration_sync_run_events e\n"
    " ON e.run_id=b.run_id AND e.event_type='wfs_v2_order_isolation'\n"
    " AND e.safe_details->>'collection_id'=b.id::text\n"
    " WHERE b.collection_status='partial'\n"
    "),\n"
    " approved_items AS MATERIALIZED (\n"
    " SELECT s.bid,s.ac,s.st,s.sk, (b.collection_status='verified' OR "
    "(b.collection_status='partial'\n"
    "    AND b.error_code='SYNC_WFS_V2_ORDER_REVIEW_REQUIRED' AND b.invalid_count>0\n"
    "    AND b.expected_total=b.captured_count AND b.verified_count=b.accepted_count\n"
    "    AND b.accepted_count+b.business_excluded_count+b.invalid_count=b.captured_count\n"
    "    AND b.missing_identity_count=0 AND b.missing_store_count=0 AND b.duplicate_count=0\n"
    "    AND (SELECT count(*)=1 AND bool_and((e.safe_details->>'store_id'=s.st\n"
    "         AND e.safe_details->>'review_count'=b.invalid_count::text\n"
    "         AND jsonb_typeof((e.safe_details->'review_count')::jsonb)='number'\n"
    "         AND (SELECT count(*) BETWEEN 1 AND b.invalid_count AND count(*)=count(DISTINCT "
    "code)\n"
    "              AND bool_and(code<>s.sk AND code<>'' AND trim(code)=code AND "
    "jsonb_typeof(v)='string')\n"
    "              FROM jsonb_array_elements(CASE WHEN "
    "jsonb_typeof((e.safe_details->'isolated_mskus')::jsonb)='array'\n"
    "                THEN (e.safe_details->'isolated_mskus')::jsonb ELSE '[]'::jsonb END) "
    "j(v)\n"
    "              CROSS JOIN LATERAL (SELECT v #>> '{}' AS code) t)) IS TRUE)\n"
    "         FROM quarantine e WHERE e.id=b.id))) approved\n"
    " FROM (SELECT DISTINCT bid,ac,st,sk FROM snapshots) s\n"
    " JOIN batches b ON b.id=s.bid AND b.source_account_ref=s.ac AND b.store_id=s.st\n"
    "), checks AS (\n"
    " SELECT s.*,a.approved AND s.sd BETWEEN b.window_start AND b.window_end AS approved\n"
    " FROM snapshots s LEFT JOIN approved_items a USING(bid,ac,st,sk)\n"
    " LEFT JOIN batches b ON b.id=s.bid\n"
    ")\n"
    "SELECT row_to_json(r) FROM (\n"
    " SELECT ac,st,it,sk,pn,customer,period,dt,qty,net,debit,gross,min(sd) sd,\n"
    " array_agg(bid ORDER BY bid) FILTER (WHERE approved) AS bids\n"
    " FROM checks GROUP BY ac,st,it,sk,pn,customer,period,dt,qty,net,debit,gross\n"
    " HAVING bool_and(ok) AND count(*)=count(DISTINCT bid) AND count(DISTINCT sd)=1 AND "
    "bool_or(approved)\n"
    ") r\n"
)


def retired_sales(index):
    if index is None:
        return []
    return [
        dict(
            ac=a,
            st=s,
            it=i,
            sk=m,
            pn=n,
            customer=proof["customer"],
            dt=rows[0]["day"],
            qty=str(proof["qty"]),
        )
        for (a, s, i, m, n), (rows, proof) in index.past.items()
        if len(rows) == 1 and rows[0]["qty"] == proof["qty"]
    ]


def debit_groups(query, scope, since, until, index=None):
    if not scope:
        return {}
    args = dict(
        scope=json.dumps([dict(ac=a, st=s, it=i, sk=m) for a, s, i, m in sorted(set(scope))]),
        since=str(since),
        until=str(until),
        retired=json.dumps(retired_sales(index)),
    )
    groups = defaultdict(dict)
    for r in query(DETAIL_SQL, args):
        k = r["ac"], r["st"], r["it"], r["sk"], str(r["dt"])
        if r["pn"] in groups[k]:
            raise ValueError("WFS_DUPLICATE_CHARGE_PROOF")
        groups[k][r["pn"]] = r
    return groups


def lower_amount(rate, pieces, qty, addon, sales):
    """Use cents only for full, same-mode coverage. Never export rounding to another day."""
    if (
        not pieces
        or not rate
        or rate <= 0
        or qty is None
        or qty <= 0
        or not sales
        or addon is None
        or not 0 <= addon <= qty
    ):
        return None
    used = extra = paid = gross = D(0)
    customer_ids = set()
    for n, r in pieces.items():
        if n != r["pn"] or r["customer"] in customer_ids or not r["bids"] or not r["period"]:
            return None
        customer_ids.add(r["customer"])
        h = D(r["qty"])
        amt = D(r["debit"])
        if h <= 0 or h % 1 or amt <= 0:
            return None
        diff = (amt / h).quantize(D(".01"), ROUND_HALF_UP) - rate
        if diff not in (0, 1):
            return None
        used += h
        extra += h * diff
        gross += D(r["gross"])
        paid += amt
    if used == qty and extra == addon and abs(gross - sales) <= D(".01") and paid > extra:
        return paid
    return None


def matched_daily_prices(pieces, lines, qty, sales):
    """A PO without a sale cannot displace an independently reconciled shipped line."""
    if not pieces or not lines or not qty or not sales or qty <= 0 or sales <= 0:
        return None
    rows = []
    seen = set()
    for n, r in pieces.items():
        one = lines.get(n, ())
        if len(one) != 1 or r["customer"] in seen:
            return None
        x = one[0]
        h, u = x["qty"], x["price"]
        if (
            not u
            or h <= 0
            or h % 1
            or h != r["qty"]
            or u * h != r["gross"]
            or x["customer"] != r["customer"]
            or str(x["day"]) != str(r["dt"])
        ):
            return None
        seen.add(r["customer"])
        rows.append((h, u))
    if sum(h for h, u in rows) == qty and abs(sum(h * u for h, u in rows) - sales) <= D(".01"):
        return rows
    return None


def supplement(lines, pieces, d, links, known, allowed, taken):
    """Recheck independently confirmed debits. No fallback for denied or conflicting evidence."""
    qty, cost, sales, extra, base = (
        d[k]
        for k in (
            "sales_qty",
            "cost_quantity",
            "sales_amount",
            "wfs_low_price_surcharge_amount",
            "basis",
        )
    )
    extra = audit_extra((d.get("source_lineage_json") or {}).get("wfs_order_surcharge_v1"), extra)
    sample = d.get("sample_qty") or 0
    if (
        not qty
        or qty <= 0
        or not base
        or base <= 0
        or not sales
        or sales <= 0
        or extra is None
        or not 0 <= extra <= qty
        or extra % 1
        or d.get("sales_currency_code") != "USD"
        or d.get("wfs_fee_currency_code") != "USD"
        or d.get("wfs_fee_source") != "product_management"
        or d.get("wfs_fee_actual_total_amount") not in (0, None)
        or order_proof(d).get("state") in ("retained", "partial")
    ):
        return
    if sample:
        if (
            sample < 0
            or sample % 1
            or qty + sample != cost
            or cost != d.get("gross_sales_qty")
            or d.get("sample_amount") is None
            or d["sample_amount"] < 0
            or d.get("gross_sales_amount") is None
            or abs(d["gross_sales_amount"] - sales - d["sample_amount"]) > D(".01")
        ):
            return
    elif cost != qty:
        return
    if not pieces or not lines:
        return
    complete = matched_daily_prices(pieces, lines, qty, sales)
    if not complete:
        # If some debits are missing, require all original paid lines to balance.
        flat = [x for group in lines.values() for x in group]
        if (
            not flat
            or sum(x["qty"] for x in flat) != qty
            or abs(sum(x["price"] * x["qty"] for x in flat) - sales) > D(".01")
        ):
            return
        complete = [(x["qty"], x["price"]) for x in flat]
    if sum(h for h, u in complete if u < 10) != extra:
        return
    for n, r in pieces.items():
        k = r["it"], r["sk"], n
        if (
            k in taken
            or k in getattr(links, "allocations", {})
            or links.get(k) != (r["period"], r["qty"])
        ):
            continue
        items = lines.get(n, ())
        if len(items) != 1:
            continue
        x = items[0]
        u = x["price"]
        if (
            not u
            or (x["qty"], u) not in complete
            or u * x["qty"] != r["gross"]
            or x["qty"] != r["qty"]
            or str(x["day"]) != str(r["dt"])
            or x["customer"] != r["customer"]
        ):
            continue
        fee = (D(r["debit"]) / r["qty"]).quantize(D(".01"), ROUND_HALF_UP)
        add = int(u < 10)
        if fee <= add:
            continue
        for bid in sorted(set(r["bids"]) & allowed):
            status = known.get((bid, r["it"], r["sk"]))
            if status not in (None, "recheck"):
                continue
            yield dict(
                item=k[0],
                sku=k[1],
                sale_date=str(r["dt"]),
                value=str(fee - add),
                standard=str(base),
                low_price_applicable=True if extra else None,
                _account=r["ac"],
                _store=r["st"],
                _order=n,
                _qty=str(r["qty"]),
                _extra=str(add),
                _settled=str(r["sd"]),
                _amount=str(r["debit"]),
                _origin=bid,
                _price=str(u),
                _reason="missing" if status is None else "recheck",
            )
            break


def period_adjustment(charged, standard):
    return (
        charged is not None
        and standard is not None
        and D(charged).is_finite()
        and D(standard).is_finite()
        and charged > 0
        and standard > 0
        and abs(charged - standard) > D(".0001")
    )


def exact_base(rate, pieces, qty, addon, sales):
    paid = lower_amount(rate, pieces, qty, addon, sales)
    if paid is None:
        return None
    base = ((paid - addon) / qty).quantize(D(".0001"), ROUND_HALF_UP)
    if base <= 0 or base * qty + addon != paid or base.quantize(D(".01"), ROUND_HALF_UP) != rate:
        return None
    return base


def index_lines(index):
    groups = defaultdict(lambda: defaultdict(list))
    current = dict(index.checked_prices)
    for key, (rows, _) in index.past.items():
        if key in current:
            raise ValueError("WFS_DUPLICATE_HISTORICAL_SOURCE")
        current[key] = rows
    for key, rows in current.items():
        for r in rows:
            groups[key[:-1] + (str(r["day"]),)][key[-1]].append(r)
    return groups


def valid_cost_day(d):
    return (
        not d.get("sample_qty")
        and d.get("sales_qty") == d.get("cost_quantity")
        and d.get("sales_currency_code") == "USD"
        and d.get("wfs_fee_currency_code") == "USD"
        and d.get("wfs_fee_actual_total_amount") in (None, 0)
        and d.get("wfs_fee_source") in ("product_management", "wfs_anomaly_period")
    )


# CORE END


def read(session, scope, since, until, index=None):
    from sqlalchemy import text

    def query(stmt, args):
        return [
            json.loads(s, parse_float=D)
            for (s,) in session.execute(
                text("SELECT CAST(q.v AS text) FROM (" + stmt + ") q(v)"), args
            )
        ]

    return debit_groups(query, scope, since, until, index)


def books(session, scope, since, until, observed=False):
    from sqlalchemy import text

    from app.modules.warehouse_wfs.history_fee_basis import BASE_UNIT_SQL

    args = dict(
        scope=json.dumps([dict(ac=a, st=s, it=i, sk=m) for a, s, i, m in sorted(set(scope))]),
        since=str(since),
        until=str(until),
    )
    cond = (
        """AND EXISTS (SELECT 1 FROM ops_wfs_operating_rates r
        WHERE r.source_account_ref=ac AND r.store_id=st AND r.item_id=it
        AND r.msku=sk AND r.sale_day=d.business_date_la)"""
        if observed
        else ""
    )
    sql = f"""
    WITH wanted AS (SELECT DISTINCT * FROM jsonb_to_recordset(CAST(:scope AS jsonb))
        AS w(ac text,st text,it text,sk text))
    SELECT ac,st,it,sk,d.business_date_la,d.sales_amount,d.sales_qty,d.cost_quantity,
     d.gross_sales_qty,d.gross_sales_amount,d.sample_qty,d.sample_amount,d.sales_currency_code,
     d.wfs_fee_currency_code,d.wfs_fee_source,d.wfs_fee_actual_total_amount,
     d.wfs_low_price_surcharge_amount,d.source_lineage_json,{BASE_UNIT_SQL} AS basis
     FROM wanted JOIN mart_daily_sales_item_day d ON d.source_account_ref=ac AND d.store_id=st
      AND d.item_id=it AND trim(d.msku)=sk
     WHERE d.business_date_la BETWEEN CAST(:since AS date) AND CAST(:until AS date)
      AND lower(trim(coalesce(d.platform_code,'10008'))) IN ('walmart','10008') {cond}
    """
    result = {}
    for d in session.execute(text(sql), args).mappings():
        k = (d["ac"], d["st"], d["it"], d["sk"], str(d["business_date_la"]))
        result[k] = d if k not in result else None
    return {k: d for k, d in result.items() if d is not None and d["basis"]}


def refine_amounts(session, account, day, rates, rows):
    scope = [
        (account, r.store_id, r.item_id, r.msku)
        for r in rows
        if getattr(r, "observed_today", True)
        and rates.get((r.store_id, r.item_id, r.msku))
        and r.charged_base < r.standard_base
    ]
    if not scope:
        return rates
    daily = books(session, scope, day, day, observed=True)
    daily = {k: d for k, d in daily.items() if valid_cost_day(d)}
    if not daily:
        return rates
    pieces = read(session, [k[:-1] for k in daily], day, day)
    for k, d in daily.items():
        key = k[1:-1]
        if valid_cost_day(d):
            rate = exact_base(
                rates[key],
                pieces.get(k),
                d["cost_quantity"],
                audit_extra(
                    (d.get("source_lineage_json") or {}).get("wfs_order_surcharge_v1"),
                    d["wfs_low_price_surcharge_amount"],
                ),
                d["sales_amount"],
            )
            if rate is not None:
                rates[key] = rate
    return rates


def audit_candidate(entries):
    """Build a cost-only detector snapshot. Never create an alert or an artificial evidence id."""
    from collections import Counter
    from datetime import date

    from app.modules.warehouse_wfs.anomaly_detection import WfsStandardFee, detect_wfs_anomalies
    from app.modules.warehouse_wfs.fee_detection import ResolvedOrderFeeSample, ResolvedWfsFee

    first = entries[0]

    def identity(x):
        return (
            x["_account"],
            x["_store"],
            x["item"],
            x["sku"],
            x["_origin"],
            D(x["standard"]),
        )

    if len({identity(x) for x in entries}) != 1 or len({x["_order"] for x in entries}) != len(
        entries
    ):
        raise ValueError("WFS_INCONSISTENT_PROOF")
    a, s, _, m, _, base = identity(first)
    rows = tuple(
        ResolvedOrderFeeSample(
            r["_order"],
            D(r["value"]) + D(r["_extra"]),
            D(r["_qty"]),
            date.fromisoformat(r["_settled"]),
            D(r["_price"]),
        )
        for r in entries
    )
    top, count = Counter(x.unit_fee for x in rows).most_common(1)[0]
    day = max(x.settlement_date for x in rows)
    actual = ResolvedWfsFee(
        a,
        s,
        m,
        top,
        sum(x.sales_units for x in rows),
        len(rows),
        count,
        0,
        rows,
        day,
        "verified_wfs",
    )
    standard = WfsStandardFee(
        a,
        s,
        m,
        base,
        "product_management_default_unconfirmed",
        "history-bill-v2",
        low_price_surcharge_applicable=True,
    )
    found = detect_wfs_anomalies([actual], [standard], as_of=day, min_sample_units=1)
    hits = (*found.normal_evidence, *found.candidates)
    if len(hits) != 1:
        raise ValueError("WFS_CHARGE_PROOF_DENIED")
    return day, hits[0]


def store_proof(session, entries):
    from datetime import datetime
    from uuid import UUID

    from app.modules.base_data_linkage.release_policy import allow_wfs_period_write

    if not allow_wfs_period_write():
        raise RuntimeError("WFS_PERIOD_PAUSED")
    from app.modules.warehouse_wfs.auto_case_writer import record_wfs_detection_evidence

    day, candidate = audit_candidate(entries)
    now = datetime.now(UTC)
    if day > now.date():
        raise ValueError("WFS_FUTURE_SHIPMENT")
    key = record_wfs_detection_evidence(
        session,
        collection_id=UUID(str(entries[0]["_origin"])),
        item_id=entries[0]["item"],
        candidate=candidate,
        case_id=None,
        business_as_of_date=day,
        detected_at=now,
        persist=True,
        is_backtest=False,
    )
    if not key:
        raise ValueError("WFS_MISSING_PERSISTED_PROOF")
    return str(key)


def archive_run(session, account, collections, scope, until, *, write):
    """Read the requested collections together and reduce to a single vote per order."""
    from sqlalchemy import text

    from app.modules.base_data_linkage.release_policy import allow_wfs_period_write

    if write and not allow_wfs_period_write():
        raise RuntimeError("WFS_PERIOD_PAUSED")
    from app.modules.base_data_linkage.plan import restore_collection
    from app.modules.warehouse_wfs.billing_mode import DailyRows, decide, identity, load_bill_inputs
    from app.modules.warehouse_wfs.history_archive import history_prices
    from app.modules.warehouse_wfs.operating_rates import save_batch

    selected = set(scope)
    keys = [(account, *k) for k in sorted(selected)]
    ids = {str(cid): cid for cid in collections}
    by_store = defaultdict(list)
    results = {}
    preview = {}
    if not ids or not keys:
        return {} if write else ({}, {})
    with history_prices(session, keys, until) as idx:
        for cid in ids.values():
            batch = []
            _, held = restore_collection(session, account, cid, _bill_sink=batch)
            results[cid] = (0, held)
            for v in batch:
                if (
                    (v["_store"], v["item"], v["sku"]) in selected
                    and v["_account"] == account
                    and v["sale_date"] <= str(until)
                ):
                    by_store[v["_store"]].append(v)
        known = {}
        existing = {}
        for bid, it, sk, eid, version, state, fee_scope in session.execute(
            text(
                "\n"
                "          SELECT collection_id::text,item_id,trim(msku),id::text,"
                "rule_version,evidence_status,fee_scope_status\n"
                "          FROM ops_wfs_fee_detection_evidence WHERE source_account_ref=:ac\n"
                "          AND collection_id::text=ANY(:ids) AND NOT is_backtest\n"
                "          ORDER BY collection_id,item_id,msku,id\n"
                "        "
            ),
            dict(ac=account, ids=list(ids)),
        ):
            k = bid, it, sk
            independent = (version or "").endswith(":history-bill-v2")
            safe = k in idx.review_ok or (
                independent and state in ("OVERCHARGE_CANDIDATE", "NO_OVERCHARGE")
            )
            known[k] = (
                "recheck"
                if safe and fee_scope == "verified_wfs" and k not in existing
                else "blocked"
            )
            existing[k] = eid
        lines = index_lines(idx)
        since = min((k[-1] for k in lines), default=str(until))
        data = books(session, keys, since, until)
        pieces = read(session, keys, since, until, idx)
        for st in sorted({k[0] for k in selected}):
            seeds = by_store[st]
            fake = [dict(item=i, sku=m, _order="", _qty="0") for s, i, m in selected if s == st]
            links, _ = load_bill_inputs(session, account, st, [*seeds, *fake], None)
            taken = {identity(r) for r in seeds}
            pending = defaultdict(list)
            for k, d in sorted(data.items()):
                if k[1] != st:
                    continue
                for v in supplement(
                    lines.get(k, {}), pieces.get(k, {}), d, links, known, set(ids), taken
                ):
                    taken.add(identity(v))
                    pending[v["_origin"], v["item"], v["sku"]].append(v)
            for k, entries in pending.items():
                evidence = existing.get(k)
                if not evidence:
                    if len({D(x["standard"]) for x in entries}) != 1:
                        idx.coverage["独立账单基准冲突"] += len(entries)
                        continue
                    if write:
                        evidence = store_proof(session, entries)
                    else:
                        audit_candidate(entries)
                        evidence = "preview:" + k[0]
                for r in entries:
                    r["evidence"] = evidence
                    idx.coverage["独立复核_" + r["_reason"]] += 1
                    seeds.append(r)
            if not seeds:
                continue
            decisions = decide(seeds, links, account, st)
            days = DailyRows(decisions, links, seeds)
            from app.modules.warehouse_wfs.billing_mode import protected_days

            if write:
                from app.modules.integration_sync.data_pages_sem_source import lock_operating_mart

                lock_operating_mart(session, account)
            # A preview is a read-only snapshot. Writers recheck under the account lock.
            eligible = protected_days(session, account, st, days)
            if not write:
                preview[st] = list(eligible)
                continue
            origin = {r["evidence"]: ids[str(r["_origin"])] for r in seeds}
            groups = defaultdict(list)
            for row in eligible:
                groups[origin[row["evidence"]]].append(row)
            for cid, group in groups.items():
                n, held = results[cid]
                results[cid] = (n + save_batch(session, account, st, group), held)
        return results if write else (preview, dict(idx.coverage))
