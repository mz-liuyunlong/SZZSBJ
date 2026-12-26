"""Unit prices from Lingxing orderV2List. Settlement facts supply fees only."""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from sqlalchemy import text


def _positive(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite() or number <= 0 or number.adjusted() not in range(-30, 15):
        return None
    return number


def from_order(row, item):
    """Extract exactly the per-item USD amount, with no division or cent rounding."""
    info = row.get("platform_info")
    info = info if isinstance(info, dict) else {}
    for source in (row, info, item):
        if str(source.get("cancel_time") or "").strip() not in (
            "",
            "0",
            "0.0",
            "0000-00-00 00:00:00",
        ):
            return None
        if str(source.get("status") or "").strip().lower() in {"7", "cancelled", "canceled"}:
            return None
        if str(source.get("platform_code") or "10008").strip().lower() not in ("10008", "walmart"):
            return None
    currencies = {
        str(x).strip().upper()
        for x in (
            item.get("unit_price_currency_code"),
            item.get("currency"),
            item.get("amount_currency"),
            row.get("amount_currency"),
        )
        if x is not None and str(x).strip()
    }
    if currencies != {"USD"}:
        return None
    return _positive(item.get("unit_price_amount"))


# Join by the immutable provider order and line when testing sample flags.
# Pull each current fact once. A repeated settlement does not create a sale.
_SELECT = """
SELECT x.store_id st, x.item_id it, trim(x.msku) sk, x.business_date_la AS day,
       x.platform_order_no pn, x.source_order_id oid, x.source_order_line_id lid,
       x.quantity qty, x.lingxing_unit_price_usd price, x.source_raw_request_ref_id ref_id
FROM fact_walmart_order_items x
"""
_FILTER = """
WHERE x.source_account_ref=:account AND x.is_identity_current
  AND x.is_sample_order IS FALSE
  AND lower(trim(coalesce(x.order_status_raw,''))) NOT IN ('7','cancelled','canceled')
  AND NOT EXISTS (
      SELECT 1 FROM fact_walmart_sample_order_items s
      WHERE s.source_account_ref=x.source_account_ref AND s.store_id=x.store_id
        AND (s.source_order_id=x.source_order_id OR s.platform_order_no=x.platform_order_no)
        AND s.source_order_line_id=x.source_order_line_id
        AND (s.is_valid_sample IS TRUE OR s.is_cancelled IS TRUE)
  )
"""
DAY_SQL = (
    _SELECT
    + """
JOIN (SELECT DISTINCT * FROM jsonb_to_recordset(CAST(:wanted AS jsonb))
      AS t(st text,it text,sk text)) w
 ON x.store_id=w.st AND x.item_id=w.it AND trim(x.msku)=w.sk
"""
    + _FILTER
    + " AND x.business_date_la=:day"
)

FEE_SQL = (
    """
WITH wanted AS MATERIALIZED (
 SELECT DISTINCT platform_order_no pn,trim(msku) sk
 FROM fact_walmart_wfs_fee_actual
 WHERE source_account_ref=:account AND store_id=:store AND collection_id=:batch
   AND source_type='lingxing_profit_order_v2' AND currency_code='USD'
)
"""
    + _SELECT
    + """
JOIN wanted w ON w.pn=x.platform_order_no AND w.sk=trim(x.msku)
"""
    + _FILTER
    + " AND x.store_id=:store"
)


# Pre-column facts may have an exact request reference. Do not guess by
# received_at, transaction ID or order number alone. No writes or API calls.
_LINKED = """
SELECT r.id, b.payload_json::text
FROM ods_api_raw_request_refs r
JOIN gov_integration_sync_runs run ON run.id=r.run_id AND run.source_account_ref=:account
JOIN ods_api_raw_blobs b ON b.id=r.raw_blob_id AND b.storage_mode='database'
JOIN gov_raw_retention_policies pol ON pol.id=b.retention_policy_id
WHERE pol.policy_key='lingxing-data-pages-order-v2-list-v1' AND r.is_success
  AND r.id=ANY(:ids)
"""


def _value(obj, *names):
    for k in names:
        if obj.get(k) is not None and str(obj[k]).strip():
            return str(obj[k]).strip()
    return ""


def _page_prices(payload):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        data = data.get("list", data.get("dataList"))
    found = defaultdict(set)
    for row in data if isinstance(data, list) else ():
        if not isinstance(row, dict):
            continue
        epoch = _positive(row.get("global_purchase_time"))
        if epoch is None:
            continue
        try:
            day = datetime.fromtimestamp(
                float(epoch / 1000 if epoch >= 10**11 else epoch), ZoneInfo("America/Los_Angeles")
            ).date()
        except (OverflowError, OSError, ValueError):
            continue
        items = row.get("item_info")
        for item in items if isinstance(items, list) else [row]:
            if not isinstance(item, dict):
                continue
            key = (
                _value(row, "store_id"),
                _value(row, "global_order_no", "order_id", "platform_order_no"),
                _value(item, "order_item_no", "global_item_no", "id"),
            )
            found[key].add(
                (
                    _value(item, "platform_order_no") or _value(row, "platform_order_no"),
                    _value(item, "item_id", "platform_product_id"),
                    _value(item, "msku"),
                    day,
                    _positive(item.get("quantity")),
                    from_order(row, item),
                )
            )
    return found


def _read_lines(db, stmt, params):
    from app.modules.warehouse_wfs.history_archive import active

    archive = active(db)
    pending = defaultdict(list)
    for r in db.execute(text(stmt), params).mappings():
        if archive is not None and r["price"] is None and r.get("ref_id") is None:
            r = dict(r, price=archive.price(params["account"], r))
        if r["price"] is None and r.get("ref_id") is not None:
            pending[r["ref_id"]].append(dict(r))
        else:
            yield r
    ids = list(pending)
    for offset in range(0, len(ids), 8):
        batch = ids[offset : offset + 8]
        for ref, raw in db.execute(text(_LINKED), dict(account=params["account"], ids=batch)):
            page = _page_prices(json.loads(raw, parse_float=Decimal) if raw else None)
            for r in pending[ref]:
                matches = page.get((r["st"], r["oid"], r["lid"]), ())
                if len(matches) == 1:
                    pn, it, sk, day, qty, price = next(iter(matches))
                    if (pn, it, sk, day, qty) == (r["pn"], r["it"], r["sk"], r["day"], r["qty"]):
                        r["price"] = price
        for ref in batch:
            yield from pending.pop(ref)


def _paid_lines(rows):
    """Return quantity and original unit price for each unique identity or hold the group."""
    lines = {}
    for r in rows:
        if not all(str(r[k] or "").strip() for k in ("st", "it", "sk", "pn", "oid", "lid", "day")):
            return None
        qty = _positive(r["qty"])
        if qty is None or qty % 1:
            return None
        ident = (r["st"], r["oid"], r["lid"])
        if ident in lines:
            return None
        lines[ident] = qty, _positive(r["price"])
    return list(lines.values())


def day_prices(db, account, day, scope):
    wanted = [dict(st=s, it=i, sk=m) for s, i, m in scope if s and i and m]
    if not wanted:
        return {}
    params = dict(account=account, day=day, wanted=json.dumps(wanted))
    groups = defaultdict(list)
    for r in _read_lines(db, DAY_SQL, params):
        groups[r["st"], r["it"], r["sk"]].append(r)
    from app.modules.warehouse_wfs.history_archive import active

    archive = active(db)
    if archive is not None:
        scope_keys = {(r["st"], r["it"], r["sk"]) for r in wanted}
        for (ac, st, it, sk, _), lines in archive.daily.items():
            if ac == account and (st, it, sk) in scope_keys and lines[0]["day"] == str(day):
                groups[st, it, sk].extend(lines)
    out = {}
    for key, rows in groups.items():
        lines = _paid_lines(rows)
        if not lines:
            out[key] = ([], len(rows))
            continue
        priced = [(q, p) for q, p in lines if p is not None]
        out[key] = (priced, len(lines), sum(q for q, _ in lines))
    return out


def settlement_prices(db, *, facts, collection_id, source_account_ref, store_id):
    """Only use unambiguous one-order prices. Never average several line prices."""
    if not facts:
        return {}
    args = dict(account=source_account_ref, store=store_id, batch=collection_id)
    groups = defaultdict(list)
    for r in _read_lines(db, FEE_SQL, args):
        groups[r["pn"], r["sk"]].append(r)
    from datetime import date

    from app.modules.warehouse_wfs.history_archive import active

    archive = active(db)
    if archive is not None:
        for (ac, st, _item, sk, n), (lines, proof) in archive.past.items():
            if (
                ac == source_account_ref
                and st == store_id
                and str(collection_id) in proof["batches"]
            ):
                groups[n, sk].extend(dict(r, day=date.fromisoformat(r["day"])) for r in lines)
    result = {}
    for f in facts:
        if (
            f.collection_id != collection_id
            or f.store_id != store_id
            or f.source_account_ref != source_account_ref
            or f.source_type != "lingxing_profit_order_v2"
            or f.currency_code != "USD"
            or not f.settlement_date
            or not f.item_id
        ):
            continue
        rows = groups.get((f.platform_order_no, (f.msku or "").strip()))
        if not rows:
            continue
        lines = _paid_lines(rows)
        if (
            not lines
            or len({r["oid"] for r in rows}) != 1
            or len({r["day"] for r in rows}) != 1
            or rows[0]["day"] > f.settlement_date
            or any(r["it"] != f.item_id for r in rows)
            or sum(q for q, _ in lines) != f.sales_num
        ):
            continue
        prices = {p for _, p in lines}
        if None not in prices and len(prices) == 1:
            result[f.id] = prices.pop()
    return result
