"""Scoped WFS history replay. The archive is read once, never by scheduled sync."""

import json
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import UTC, date
from decimal import Decimal
from types import SimpleNamespace

from app.modules.warehouse_wfs.history_fee_basis import ORDER_EXTRA_SQL
from app.modules.warehouse_wfs.lingxing_order_price import _positive, _value, from_order

# BEGIN SHARED
SCOPE_SQL = (
    "\n"
    "WITH wanted AS MATERIALIZED (\n"
    " SELECT DISTINCT * FROM jsonb_to_recordset(CAST(:scope AS jsonb))\n"
    " AS t(ac text, st text, it text, sk text)\n"
    "), stores AS MATERIALIZED (\n"
    " SELECT DISTINCT ac,st FROM wanted\n"
    "), src AS MATERIALIZED (\n"
    " SELECT x.source_account_ref,x.store_id,x.item_id,trim(x.msku) sku,\n"
    " x.platform_order_no,x.source_order_id,x.source_order_line_id,x.business_date_la,\n"
    " x.quantity,x.is_identity_current,x.reference_no,x.local_sku,x.provider_item_id,\n"
    " x.item_id_resolution_source,x.source_purchase_at_raw,x.order_status_raw,"
    "x.is_sample_order,\n"
    " to_jsonb(x)->>'source_raw_request_ref_id' archive_ref,\n"
    " to_jsonb(x)->>'lingxing_unit_price_usd' archive_unit\n"
    " FROM fact_walmart_order_items x\n"
    " JOIN stores w ON w.st=x.store_id AND w.ac=x.source_account_ref\n"
    " WHERE trim(x.msku) IN (SELECT sk FROM wanted)\n"
    "), live AS MATERIALIZED (\n"
    " SELECT DISTINCT x.source_account_ref ac,x.store_id st,x.source_order_id oid,\n"
    " x.source_order_line_id lid,trim(x.platform_order_no) po,trim(x.msku) sku\n"
    " FROM fact_walmart_order_items x JOIN stores w ON w.st=x.store_id AND "
    "w.ac=x.source_account_ref\n"
    " WHERE x.is_identity_current\n"
    "), active_ids AS MATERIALIZED (\n"
    " SELECT DISTINCT ac,st,oid FROM live\n"
    "), blocked_ids AS MATERIALIZED (\n"
    " SELECT DISTINCT m.source_account_ref ac, m.store_id st, m.source_order_id oid\n"
    " FROM fact_walmart_sample_order_items m JOIN stores w\n"
    " ON w.ac=m.source_account_ref AND w.st=m.store_id\n"
    " WHERE m.is_valid_sample OR m.is_cancelled\n"
    "), blocked_pos AS MATERIALIZED (\n"
    " SELECT DISTINCT m.source_account_ref ac, m.store_id st, trim(m.platform_order_no) po\n"
    " FROM fact_walmart_sample_order_items m JOIN stores w\n"
    " ON w.ac=m.source_account_ref AND w.st=m.store_id\n"
    " WHERE m.is_valid_sample OR m.is_cancelled\n"
    "), sample_lines AS MATERIALIZED (\n"
    " SELECT DISTINCT m.source_account_ref ac,m.store_id st,m.source_order_line_id lid,\n"
    " m.source_order_id oid,m.platform_order_no pn\n"
    " FROM fact_walmart_sample_order_items m JOIN stores w ON w.ac=m.source_account_ref AND "
    "w.st=m.store_id\n"
    " WHERE m.is_valid_sample OR m.is_cancelled\n"
    "), identified AS MATERIALIZED (\n"
    " SELECT s.source_account_ref ac,s.store_id st,w.it it,s.sku sk,\n"
    " s.platform_order_no pn,s.source_order_id oid,s.source_order_line_id lid,\n"
    " s.business_date_la AS day,s.quantity qty,s.is_identity_current cur,\n"
    " trim(s.reference_no) customer,trim(s.local_sku) ls,\n"
    " trim(s.provider_item_id) provider,CASE WHEN nullif(trim(s.item_id),'') IS NULL THEN "
    "'retired_unresolved'\n"
    "      ELSE s.item_id_resolution_source END AS mode,\n"
    " s.source_purchase_at_raw epoch,s.order_status_raw os,\n"
    " s.archive_ref ref_id,s.archive_unit price,s.item_id stored_item,\n"
    " (s.is_identity_current IS FALSE AND NOT EXISTS (\n"
    "    SELECT 1 FROM wanted k WHERE k.ac=w.ac AND k.st=w.st AND k.sk=w.sk AND k.it<>w.it\n"
    " )) unique_scope,\n"
    " (s.is_identity_current IS FALSE AND u.oid IS NULL AND bi.oid IS NULL\n"
    "    AND bp.po IS NULL) AS can_relink,\n"
    " (s.is_sample_order IS FALSE AND sm1.lid IS NULL AND sm2.lid IS NULL) clean\n"
    " FROM src s JOIN wanted w ON w.ac=s.source_account_ref AND w.st=s.store_id\n"
    " AND w.sk=s.sku AND (w.it=s.item_id OR\n"
    "  (s.is_identity_current IS FALSE AND nullif(trim(s.item_id),'') IS NULL\n"
    "   AND NOT EXISTS (\n"
    "      SELECT 1 FROM wanted z WHERE z.ac=w.ac AND z.st=w.st AND z.sk=w.sk AND "
    "z.it<>w.it)))\n"
    " LEFT JOIN (SELECT DISTINCT ac,st,lid,oid FROM sample_lines) sm1 ON "
    "sm1.ac=s.source_account_ref\n"
    " AND sm1.st=s.store_id AND sm1.lid=s.source_order_line_id AND sm1.oid=s.source_order_id\n"
    " LEFT JOIN (SELECT DISTINCT ac,st,lid,pn FROM sample_lines) sm2 ON "
    "sm2.ac=s.source_account_ref\n"
    " AND sm2.st=s.store_id AND sm2.lid=s.source_order_line_id AND "
    "sm2.pn=s.platform_order_no\n"
    " LEFT JOIN active_ids u ON u.ac=w.ac AND u.st=w.st AND u.oid=s.source_order_id\n"
    " LEFT JOIN blocked_ids bi ON bi.ac=w.ac AND bi.st=w.st AND bi.oid=s.source_order_id\n"
    " LEFT JOIN blocked_pos bp ON bp.ac=w.ac AND bp.st=w.st AND "
    "bp.po=trim(s.platform_order_no)\n"
    " WHERE s.business_date_la<=CAST(:until AS date)\n"
    "), gone AS MATERIALIZED (\n"
    " SELECT a.* FROM identified a WHERE NOT cur\n"
    " AND NOT EXISTS (SELECT 1 FROM live l WHERE l.ac=a.ac AND l.st=a.st\n"
    "   AND l.oid=a.oid AND l.lid=a.lid)\n"
    " AND NOT EXISTS (SELECT 1 FROM live l WHERE l.ac=a.ac AND l.st=a.st\n"
    "   AND l.po=trim(a.pn) AND l.sku=a.sk)\n"
    ")\n"
    "SELECT row_to_json(r) FROM (\n"
    " SELECT * FROM identified WHERE cur UNION ALL SELECT * FROM gone\n"
    ") r\n"
)
# Only a single positive sale with an exact WFS debit can corroborate a retired
# line. Split shipments and refunds stay on the separate current-order route.
PROOF_SQL = """
WITH wanted AS MATERIALIZED (
 SELECT DISTINCT * FROM jsonb_to_recordset(CAST(:scope AS jsonb))
 AS t(ac text, st text, it text, sk text)
), charges AS (
 SELECT ac,st,it,sk,trim(f.platform_order_no) pn,
 min(f.sales_num) qty,min(f.actual_fee_amount) fee,min(f.settlement_date) sd,
 array_agg(f.collection_id) batches
 FROM wanted JOIN fact_walmart_wfs_fee_actual f ON f.source_account_ref=ac
 AND f.store_id=st AND trim(f.msku)=sk
 WHERE f.source_type='lingxing_profit_order_v2'
 GROUP BY 1,2,3,4,5
 HAVING count(*)=count(DISTINCT f.collection_id)
 AND count(DISTINCT (f.sales_num,f.actual_fee_amount,f.settlement_date))=1
 AND bool_and((f.item_id=it AND f.currency_code='USD' AND f.sales_num>0
  AND f.actual_fee_amount>0 AND f.settlement_date IS NOT NULL) IS TRUE)
), sales AS (
 SELECT ac,st,it,sk,trim(l.purchase_order_no) pn,trim(l.platform_order_no) customer,
 trim(l.period_key) period,l.quantity qty,-l.wfs_fulfillment_fee_usd fee,
 count(*) OVER (PARTITION BY ac,st,sk,trim(l.purchase_order_no)) per_po,
 count(*) OVER (PARTITION BY ac,st,sk,trim(l.platform_order_no)) per_customer
 FROM wanted JOIN fact_settlement_order_lines l ON l.source_account_ref=ac
 AND l.store_id=st AND l.item_id=it AND trim(l.msku)=sk
 WHERE l.is_current AND l.line_kind='sale' AND l.fulfillment_type='wfs'
)
SELECT row_to_json(r) FROM (SELECT * FROM sales JOIN charges USING(ac,st,it,sk,pn,qty,fee)
 WHERE per_po=1 AND per_customer=1 AND customer<>'' AND period<>'') r
"""
DAILY_SQL = f"""
WITH wanted AS (SELECT DISTINCT * FROM jsonb_to_recordset(CAST(:scope AS jsonb))
 AS t(ac text, st text, it text, sk text))
SELECT json_build_array(ac,st,it,sk,d.business_date_la,min(d.sales_qty),
 min(d.sales_amount),min({ORDER_EXTRA_SQL}),trim(min(d.local_sku)))
FROM wanted JOIN mart_daily_sales_item_day d ON d.source_account_ref=ac AND d.store_id=st
 AND d.item_id=it AND trim(d.msku)=sk
WHERE d.business_date_la<=CAST(:until AS date)
 AND lower(trim(coalesce(d.platform_code,'10008'))) IN ('walmart','10008')
GROUP BY ac,st,it,sk,d.business_date_la
HAVING count(*)=1 AND min(d.sales_currency_code)='USD' AND min(d.wfs_fee_currency_code)='USD'
 AND min(d.sales_qty)=min(d.cost_quantity) AND min(d.sales_qty)>0 AND min(d.sales_amount)>0
 AND min(d.wfs_fee_source)='product_management' AND coalesce(min(d.wfs_fee_actual_total_amount),0)=0
 AND coalesce(min(d.sample_qty),0)=0 AND min(d.wfs_fee_expected_total_amount)>0
 AND abs(min(d.wfs_fee_total_amount)-min(d.wfs_fee_expected_total_amount)
 -min(d.wfs_low_price_surcharge_amount))<=0.0001
"""
STORES_SQL = """
WITH wanted AS (SELECT DISTINCT st FROM jsonb_to_recordset(CAST(:scope AS jsonb)) AS t(st text))
SELECT DISTINCT jsonb_build_array(x.store_id,x.source_account_ref)
FROM fact_walmart_order_items x JOIN wanted ON x.store_id=st
"""
DIRECTORY_SQL = """
SELECT json_build_array(b.id,array_remove(array_agg(DISTINCT run.source_account_ref),NULL))
FROM ods_api_raw_blobs b JOIN gov_raw_retention_policies pol ON pol.id=b.retention_policy_id
LEFT JOIN ods_api_raw_request_refs rr ON rr.raw_blob_id=b.id AND rr.is_success
LEFT JOIN gov_integration_sync_runs run ON run.id=rr.run_id
WHERE b.storage_mode='database' AND pol.policy_key='lingxing-data-pages-order-v2-list-v1'
GROUP BY b.id
"""
# Match immutable order IDs before transferring JSON. Do not select by proximity.
PAGE_SQL = (
    "\n"
    "WITH pages AS MATERIALIZED (\n"
    " SELECT b.id,b.payload_json->'data' body FROM ods_api_raw_blobs b\n"
    " WHERE b.id IN (PAGE_KEYS) AND b.storage_mode='database'\n"
    "), arr AS MATERIALIZED (\n"
    " SELECT id,CASE WHEN jsonb_typeof(body)='array' THEN body ELSE coalesce(body->'list',"
    "body->'dataList') END ar FROM pages\n"
    ")\n"
    "SELECT json_build_array(id,jsonb_typeof(ar),(\n"
    " SELECT json_agg(o) FROM jsonb_array_elements(CASE WHEN jsonb_typeof(ar)='array'\n"
    " THEN ar ELSE '[]'::jsonb END) v(o)\n"
    " WHERE coalesce(nullif(trim(o->>'global_order_no'),''),nullif(trim(o->>'order_id'),''),"
    "trim(o->>'platform_order_no'))\n"
    " IN (SELECT jsonb_array_elements_text(CAST(:oids AS jsonb))))) FROM arr\n"
)


def epoch_seconds(v):
    v = _positive(v)
    if v is None:
        return None
    return v / 1000 if v >= 10**11 else v


def fingerprint(r):
    return tuple(str(r[k] or "").strip() for k in ("st", "oid", "lid", "pn", "it", "sk", "day")) + (
        _positive(r["qty"]),
    )


def raw_key(r):
    return fingerprint(r)[:3]


def physical(r):
    return (r["ac"], r["st"], r["it"], r["sk"])


def verified_price(r, versions, owners, stores):
    """A matching timestamp or an equal daily total alone proves nothing."""
    key = fingerprint(r)
    if (
        not all(key)
        or any(str(r[k]) != str(r[k]).strip() for k in ("st", "oid", "lid", "pn", "it"))
        or key[-1] % 1
        or not r["clean"]
        or len(versions) != 1
    ):
        return None
    if stores != {r["ac"]} or owners - {r["ac"]}:
        return None
    if str(r["os"]).strip().lower() in ("7", "cancelled", "canceled"):
        return None
    po, sku, day, qty, ts, local, provider, unit = next(iter(versions))
    if not unit or not ts or ts != epoch_seconds(r["epoch"]):
        return None
    if (po, sku, day, qty) != (r["pn"], r["sk"], str(r["day"]), key[-1]):
        return None
    if local and r["ls"] and local != r["ls"]:
        return None
    if not r["cur"] and r.get("archive_checked") and r.get("can_relink") and r.get("unique_scope"):
        if any(x and x != r["it"] for x in (provider, r["provider"])):
            return None
    elif r["mode"] == "retired_unresolved":
        if (
            r["cur"]
            or not local
            or local != r["ls"]
            or (provider and provider != r["it"])
            or (r["provider"] and r["provider"] != r["it"])
        ):
            return None
    elif provider or r["provider"]:
        if provider != r["it"] or provider != r["provider"]:
            return None
    elif (
        r["mode"] not in ("listing_local_sku_unique", "listing_local_sku_msku_unique")
        or not r["ls"]
    ):
        return None
    if r["price"] is not None and _positive(r["price"]) != unit:
        return None
    return unit


class Archive:
    def __init__(self):
        self.prices = {}
        self.past = {}
        self.daily = {}
        self.reasons = Counter()
        self.order_holds = {}
        self.coverage = Counter()
        self.confirmed_days = {}
        self.checked_prices = {}
        self.review_ok = set()

    def price(self, account, r):
        if r.get("ref_id") is not None or r["price"] is not None:
            return r["price"]
        return self.prices.get((account, fingerprint(r)))

    def append_matches(self, result, account, store, batch):
        for (ac, st, it, sk, n), (rows, proof) in self.past.items():
            k = it, sk, n
            if ac == account and st == store and str(batch) in proof["batches"] and k not in result:
                result[k] = SimpleNamespace(
                    item=it,
                    sku=sk,
                    platform_order_no=n,
                    day=date.fromisoformat(rows[0]["day"]),
                    qty=proof["qty"],
                    actual_fee_amount=proof["fee"],
                    settlement_date=date.fromisoformat(proof["sd"]),
                )


def add_page(data, owners, wanted, versions, seen, alternate=None):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    for row in data or ():
        if not isinstance(row, dict):
            continue
        st = _value(row, "store_id")
        oid = _value(row, "global_order_no", "order_id", "platform_order_no")
        epoch = epoch_seconds(row.get("global_purchase_time"))
        try:
            day = (
                datetime.fromtimestamp(float(epoch), ZoneInfo("America/Los_Angeles"))
                .date()
                .isoformat()
            )
        except (TypeError, ValueError, OverflowError, OSError):
            day = None
        for item in row["item_info"] if isinstance(row.get("item_info"), list) else [row]:
            if not isinstance(item, dict):
                continue
            k = st, oid, _value(item, "order_item_no", "global_item_no", "id")
            if k not in wanted and (alternate is None or (st, oid) not in alternate):
                continue
            value = (
                _value(item, "platform_order_no") or _value(row, "platform_order_no"),
                _value(item, "msku"),
                day,
                _positive(item.get("quantity")),
                epoch,
                _value(item, "local_sku", "sku"),
                _value(item, "item_id", "platform_product_id"),
                from_order(row, item),
            )
            if k in wanted:
                seen[k].update(owners)
                versions[k].add(value)
            if alternate is not None and (st, oid) in alternate:
                customer = _value(row, "reference_no", "referenceNo")
                alternate[st, oid].add((k[2], value, customer, frozenset(owners)))


def historical_identity(r, v, owners, accounts, days, proofs):
    """Old rows predate the current lineage constraint. Require independent item proof."""
    if accounts != {r["ac"]} or owners - {r["ac"]}:
        return None, "店铺账号不唯一或原始请求越界"
    if verified_price(r, {v}, owners, accounts) is not None:
        return r, None
    if r["cur"] or not r.get("can_relink") or not r.get("unique_scope"):
        return None, "商品归属不唯一"
    po, sku, day, qty, stamp, local, provider, unit = v
    if any(x and x != r["it"] for x in (provider, r["provider"])):
        return None, "原始Item与历史商品冲突"
    if local and r["ls"] and local != r["ls"]:
        return None, "原始SKU与历史SKU冲突"
    booked = days.get(physical(r) + (day,))
    proof = proofs.get(physical(r) + (po,))
    via_po = bool(
        proof and proof["customer"] == r["customer"] and proof["qty"] == qty and day <= proof["sd"]
    )
    mapped = booked[3] if booked and len(booked) > 3 else None
    if mapped and any(x and x != mapped for x in (local, r["ls"])):
        return None, "销售日SKU不符"
    if not (
        (
            mapped
            and r.get("stored_item") == r["it"]
            and (local == mapped or r["ls"] == mapped or r.get("raw_customer_ok"))
        )
        or (via_po and mapped and not r["ls"] and not local)
        or provider == r["it"]
        or (mapped and mapped == r["ls"] and not local)
        or (mapped and local == mapped and (r["ls"] == mapped or via_po))
        or (
            via_po
            and (local or r["ls"])
            and (r["ls"] == local or mapped in (local, r["ls"]) and mapped)
        )
    ):
        return None, "缺独立商品映射"
    # Do not label a historical row as a listing decision or change any source fact.
    trial = dict(r, mode="archive_checked", archive_checked=True)
    if verified_price(trial, {v}, owners, accounts) is None:
        return None, "原始订单行校验未通过"
    return trial, None


def relink_retired(rows, alternate, versions, seen, stores, until, days=None, proofs=None):
    """Replace a retired line key in memory only. Keep daily and ledger gates downstream."""
    stats = Counter()
    output = []
    counts = defaultdict(set)
    for r in rows:
        counts[r["st"], r["oid"]].add(
            (
                fingerprint(r),
                r["ac"],
                r["customer"],
                r["clean"],
                r["os"],
                r["epoch"],
                r["ls"],
                r["provider"],
                r["mode"],
                r["ref_id"],
                r["price"],
            )
        )
    for r in rows:
        output.append(r)
        k = raw_key(r)
        if (
            r["cur"]
            or not r.get("can_relink")
            or not all(k)
            or r["ref_id"] is not None
            or r["price"] is not None
            or not r["customer"]
            or str(r["os"]).strip() != "9"
            or not r["clean"]
        ):
            continue
        if versions.get(k):
            if len(versions[k]) == 1 and r.get("unique_scope"):
                version = next(iter(versions[k]))
                fixed, _ = historical_identity(
                    r,
                    version,
                    seen.get(k, set()),
                    stores.get(r["st"], set()),
                    days or {},
                    proofs or {},
                )
                if fixed:
                    output[-1] = fixed
            continue
        pair = k[:2]
        if len(counts[pair]) != 1:
            stats["多行旧单"] += 1
            continue
        candidates = alternate.get(pair, ())
        observed = {(lid, v) for lid, v, _cu, _owners in candidates}
        if len(observed) != 1:
            output[-1] = dict(r, archive_hold="多行或多版本" if observed else "无对应原单")
            stats["多行或多版本" if observed else "无对应原单"] += 1
            continue
        lid, v = next(iter(observed))
        po, sku, day, qty, stamp, local, provider, unit = v
        owners = {a for _, _, _, owner in candidates for a in owner}
        if (
            not lid
            or not day
            or not stamp
            or not unit
            or not qty
            or po != r["pn"]
            or sku != r["sk"]
            or qty != r["qty"]
            or stamp != epoch_seconds(r["epoch"])
            or day > str(until)
            or any(cu and cu != r["customer"] for _, _, cu, _ in candidates)
        ):
            output[-1] = dict(r, archive_hold="身份时间或售价不符")
            stats["身份时间或售价不符"] += 1
            continue
        # The purchase epoch is immutable. Require a recognized calendar projection
        # for any old date disagreement. Never shift a current order to another day.
        if day != str(r["day"]):
            from datetime import datetime, timedelta, timezone
            from zoneinfo import ZoneInfo

            try:
                dt = datetime.fromtimestamp(float(stamp), UTC)
                possible = {
                    dt.astimezone(tz).date().isoformat()
                    for tz in (
                        UTC,
                        ZoneInfo("Asia/Shanghai"),
                        timezone(timedelta(hours=-7)),
                        timezone(timedelta(hours=-8)),
                    )
                }
                if (
                    dt.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat() != day
                    or str(r["day"]) not in possible
                ):
                    stats["旧日期来源不明"] += 1
                    continue
            except (TypeError, ValueError, OverflowError, OSError):
                stats["旧日期不可解析"] += 1
                continue
        candidate = dict(
            r,
            lid=lid,
            day=day,
            raw_customer_ok=all(cu and cu == r["customer"] for _, _, cu, _ in candidates),
        )
        checked, error = historical_identity(
            candidate, v, owners, stores.get(r["st"], set()), days or {}, proofs or {}
        )
        if error:
            output[-1] = dict(r, archive_hold=error)
            stats[error] += 1
            continue
        # Preserve the retired key during grouping, including identical duplicate rows.
        output[-1] = dict(checked, lid=r["lid"], archive_lid=lid)
        stats["同日行号候选" if day == str(r["day"]) else "按原时间还原洛杉矶日候选"] += 1
    for r in output:
        if "archive_lid" not in r:
            continue
        k = raw_key(r)
        for lid, v, _currency, owners in alternate[k[:2]]:
            if lid == r["archive_lid"]:
                versions[k].add(v)
                seen[k].update(owners)
    return output, stats


def reconcile(rows, proofs, days, stores, versions, seen):
    index = Archive()
    past = defaultdict(list)
    current = defaultdict(list)
    grouped = defaultdict(list)
    for r in rows:
        grouped[r["ac"], raw_key(r)].append(r)
    invalid = set()
    for (ac, k), seq in grouped.items():
        r = seq[0]
        po = physical(r) + (r["pn"],)
        day = physical(r) + (str(r["day"]),)
        cur = r["cur"]
        reason = r.get("archive_hold")
        if not cur and (r.get("can_relink") is False or not r["clean"]):
            reason = "同单有效行、样品或取消冲突"
        elif not cur and (str(r["os"]).strip() != "9" or r["ref_id"] is not None):
            reason = "历史状态或来源待核"
        elif len(seq) > 1 and (cur or any(x != r for x in seq)):
            reason = "重复行或不同版本"
        elif len(versions.get(k, ())) > 1:
            reason = "原始版本冲突"
        price = verified_price(
            r, versions.get(k, ()), seen.get(k, set()), stores.get(r["st"], set())
        )
        if not price:
            reason = reason or ("缺原始行" if not versions.get(k) else "样品、身份或原价不符")
        if reason:
            index.reasons[reason] += 1
            invalid.update(physical(x) + (str(x["day"]),) for x in seq)
            index.order_holds[po] = reason
            continue
        row = dict(r, price=price, day=str(r["day"]))
        if cur:
            if r["ref_id"] is None or _positive(r["price"]) == price:
                index.checked_prices.setdefault(po, []).append(row)
            if r["ref_id"] is None and r["price"] is None:
                index.prices[ac, fingerprint(r)] = price
            current[day].append(row)
        else:
            past[po].append(row)
    for po in index.order_holds:
        index.checked_prices.pop(po, None)
    for po, lines in past.items():
        days0 = {physical(r) + (r["day"],) for r in lines}
        if (
            len(days0) != 1
            or len({r["oid"] for r in lines}) != 1
            or not lines[0]["customer"]
            or len({r["customer"] for r in lines}) != 1
        ):
            index.order_holds[po] = "历史订单行身份或日期冲突"
            invalid.update(days0)
            continue
        current[next(iter(days0))].extend(lines)
    for day, paid in current.items():
        booked = days.get(day)
        if day in invalid or not booked:
            continue
        if len({(r["oid"], r.get("archive_lid", r["lid"])) for r in paid}) != len(paid):
            invalid.add(day)
            continue
        if any(
            r["mode"] == "retired_unresolved"
            and (len(booked) < 4 or not booked[3] or r["ls"] != booked[3])
            for r in paid
        ):
            invalid.add(day)
            continue
        if sum(r["qty"] for r in paid) == booked[0] and abs(
            sum(r["qty"] * r["price"] for r in paid) - booked[1]
        ) <= Decimal(".01"):
            index.confirmed_days[day] = tuple(paid)
    for po, lines in past.items():
        if po in index.order_holds:
            continue
        day = physical(lines[0]) + (lines[0]["day"],)
        all_lines = current[day]
        qty = sum(r["qty"] for r in all_lines)
        sales = sum(r["qty"] * r["price"] for r in all_lines)
        low = sum(r["qty"] for r in all_lines if r["price"] < 10)
        proof = proofs.get(po)
        # A partial day cannot confirm the whole day's add-on. It can support
        # a single retired PO if the independent statement matches exactly.
        booked = days.get(day)
        if (
            day not in invalid
            and po not in index.order_holds
            and booked
            and len(booked) >= 4
            and booked[3]
            and len(lines) == 1
            and lines[0].get("unique_scope")
            and lines[0].get("can_relink")
            and lines[0].get("archive_lid")
            and proof
            and proof.get("batches")
            and proof.get("period")
            and proof.get("fee", 0) > 0
            and proof["qty"] == lines[0]["qty"]
            and proof["customer"] == lines[0]["customer"]
            and day[-1] <= proof["sd"]
            and lines[0]["ls"] == booked[3]
            and qty <= booked[0]
            and sales <= booked[1] + Decimal(".01")
            and booked[0] > qty > 0
            and 0 <= booked[2] <= booked[0]
            and (booked[2], low) in ((0, 0), (booked[0], qty))
        ):
            index.past[po] = lines, proof
            index.coverage["整日不全但单独核准账单与原价"] += 1
            continue
        if (
            day in invalid
            or not days.get(day)
            or days[day][0] != qty
            or days[day][2] != low
            or any(
                r["mode"] == "retired_unresolved"
                and (len(days[day]) < 4 or r["ls"] != days[day][3])
                for r in lines
            )
            or abs(days[day][1] - sales) > Decimal("0.01")
        ):
            index.order_holds[po] = "历史整日件数、金额或附加费未对平"
            continue
        # A complete sale-day check can corroborate an existing add-on even
        # before any bill was retained. It does not create a fee or vote.
        index.daily[po] = lines
        proof = proofs.get(po)
        if (
            not proof
            or any(r["customer"] != proof["customer"] or r["day"] > proof["sd"] for r in lines)
            or sum(r["qty"] for r in lines) != proof["qty"]
            or len({r["price"] for r in lines}) != 1
        ):
            index.order_holds[po] = "仅售价通过，缺双号、账单或准确实扣"
            continue
        index.past[po] = lines, proof
    return index


def build_index(query, scope, until, progress=None):
    import re

    args = {
        "scope": json.dumps([dict(ac=a, st=s, it=i, sk=m) for a, s, i, m in sorted(set(scope))]),
        "until": str(until),
    }
    stores = defaultdict(set)
    for st, ac in query(STORES_SQL, args):
        stores[st].add(ac)
    rows = query(SCOPE_SQL, args)
    if not rows:
        return Archive()
    days = {tuple(r[:5]): r[5:] for r in query(DAILY_SQL, args)}
    proofs = {physical(r) + (r["pn"],): r for r in query(PROOF_SQL, args)}
    wanted = {raw_key(r) for r in rows}
    alternate = {(r["st"], r["oid"]): set() for r in rows if not r["cur"] and r.get("can_relink")}
    versions = defaultdict(set)
    seen = defaultdict(set)
    pages = dict(query(DIRECTORY_SQL, {}))
    page_ids = sorted(pages)
    if any(not re.fullmatch("[a-zA-Z0-9_-]+", x) for x in page_ids):
        raise ValueError("WFS_INVALID_PAGE_KEY")
    ids = json.dumps(sorted({k[1] for k in wanted if all(k)}))
    unknown = 0
    for j in range(0, len(page_ids), 48):
        batch = page_ids[j : j + 48]
        stmt = PAGE_SQL.replace("PAGE_KEYS", ",".join("'" + x + "'" for x in batch))
        hits = query(stmt, {"oids": ids})
        if sorted(x[0] for x in hits) != batch:
            raise ValueError("WFS_INCOMPLETE_ARCHIVE")
        for bid, kind, data in hits:
            if kind != "array":
                unknown += 1
            else:
                add_page(data, pages[bid], wanted, versions, seen, alternate)
        if progress:
            progress(j + len(batch), len(page_ids), len(versions))
    direct_hits = sum(bool(v) for v in versions.values())
    conflicts = sum(len(v) > 1 for v in versions.values())
    if unknown:
        raise ValueError("WFS_ARCHIVE_UNREADABLE_PAGES")
    rows, stats = relink_retired(rows, alternate, versions, seen, stores, until, days, proofs)
    out = reconcile(rows, proofs, days, stores, versions, seen)
    out.coverage.update(stats)
    out.coverage["日金额与原始售价完整匹配"] = len(out.confirmed_days)
    out.coverage["行号重联后整日通过订单组"] = sum(
        any("archive_lid" in r for r in lines) for lines in out.daily.values()
    )
    out.coverage["行号重联后账单通过订单组"] = sum(
        any("archive_lid" in r for r in lines) for lines, _ in out.past.values()
    )
    out.coverage.update(
        pages=len(page_ids),
        unreadable=unknown,
        lines=len(rows),
        matched=direct_hits,
        ambiguous=conflicts,
    )
    return out


# END SHARED


def active(session):
    info = getattr(session, "info", None)
    if not isinstance(info, dict) or "_wfs_archive" not in info:
        return None
    txn, idx = info["_wfs_archive"]
    if session.get_transaction() is not txn:
        raise RuntimeError("WFS_ARCHIVE_SNAPSHOT_CHANGED")
    return idx


@contextmanager
def history_prices(session, scope, until):
    """Only for an explicit history job, inside a single repeatable-read snapshot."""
    from sqlalchemy import text

    if active(session) is not None:
        raise RuntimeError("WFS_ARCHIVE_ALREADY_ACTIVE")
    if session.execute(text("SHOW transaction_isolation")).scalar_one() not in (
        "repeatable read",
        "serializable",
    ):
        raise RuntimeError("WFS_ARCHIVE_NEEDS_STABLE_SNAPSHOT")
    bound_ids = None

    def query(stmt, args):
        nonlocal bound_ids
        if "oids" in args:
            ids = args["oids"]
            if bound_ids is None:
                session.execute(
                    text("SELECT set_config('wfs_history.order_keys', :keys, true)"),
                    {"keys": ids},
                ).scalar_one()
                bound_ids = ids
            if ids != bound_ids:
                raise ValueError("WFS_ARCHIVE_KEYS_CHANGED")
            stmt = stmt.replace(":oids", "current_setting('wfs_history.order_keys')")
            args = {k: v for k, v in args.items() if k != "oids"}
        # Preserve decimal precision instead of using the driver's JSON floats.
        return [
            json.loads(s, parse_float=Decimal)
            for (s,) in session.execute(
                text("SELECT CAST(q.v AS text) FROM (" + stmt + ") q(v)"), args
            )
        ]

    idx = build_index(query, scope, until)
    session.info["_wfs_archive"] = (session.get_transaction(), idx)
    try:
        yield idx
    finally:
        session.info.pop("_wfs_archive", None)
