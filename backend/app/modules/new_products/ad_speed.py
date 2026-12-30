"""Independent, LA-calendar order-speed evidence for the existing scoring workflow."""

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text

from .sale_stat_order_evidence import reconcile_sale_stat_order_evidence

LA = ZoneInfo("America/Los_Angeles")
SPEED_FIELDS = ("speed_start_la", "speed_start_source", "speed_elapsed_days")
_WANTED = """
WITH wanted AS (
 SELECT account,store,item FROM jsonb_to_recordset(CAST(:wanted AS jsonb))
 AS j(account text,store text,item text)
)
"""
# Historical ad catalog rows lack an account key. Reject ambiguous advertiser
# ownership. Never use the campaign schedule, addDate or entity creation time.
_STARTS = text(
    _WANTED
    + """
, observations AS (
 SELECT w.*,h.source_observed_at AS seen,h.payload_json AS payload
 FROM wanted w JOIN biz_walmart_ad_account_store_mapping m
 ON m.source_account_ref=w.account AND m.store_id=w.store AND m.mapping_status='confirmed'
 JOIN biz_walmart_ad_item_history h ON h.advertiser_id=m.advertiser_id AND h.item_id=w.item
 WHERE h.ad_item_id IS NOT NULL AND h.campaign_id IS NOT NULL AND h.ad_group_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM biz_walmart_ad_account_store_mapping other
     WHERE other.advertiser_id=m.advertiser_id AND other.source_account_ref<>w.account)
 UNION ALL
 SELECT w.*,e.source_observed_at,e.payload_json
 FROM wanted w JOIN fact_walmart_ad_item_sp_daily d
 ON d.source_account_ref=w.account AND d.store_id=w.store AND d.item_id=w.item
 JOIN fact_walmart_ad_item_sp_daily_ext e
 USING(source_account_ref,advertiser_id,business_date_la,source_line_hash)
 JOIN biz_walmart_ad_account_store_mapping m ON m.source_account_ref=w.account
 AND m.advertiser_id=d.advertiser_id AND m.store_id=w.store AND m.mapping_status='confirmed'
 WHERE d.business_date_la<=:cutoff
)
SELECT account,store,item,min(seen) FILTER (WHERE enabled) AS seen,
       payload->>'firstEnabledAt' AS exact_time, max(seen) AS reported_at
FROM (
 SELECT *,lower(trim(payload->>'campaignStatus')) IN ('enabled','live')
 AND lower(trim(payload->>'adGroupStatus'))='enabled'
 AND lower(trim(payload->>'adStatus'))='enabled'
 AND lower(trim(payload->>'reviewStatus'))='approved' AS enabled
 FROM observations WHERE seen < :until
) scoped
GROUP BY account,store,item,payload->>'firstEnabledAt'
HAVING bool_or(enabled) OR payload->>'firstEnabledAt' IS NOT NULL
UNION ALL
SELECT w.*,e.seen,NULL,e.seen
FROM wanted w JOIN mart_listing_ad_status_current s
 ON s.source_account_ref=w.account AND s.store_id=w.store AND s.item_id=w.item
CROSS JOIN LATERAL (SELECT coalesce(
 CAST(s.evidence_json->>'first_enabled_seen_at' AS timestamptz),
 CASE WHEN s.ad_enabled IS TRUE THEN s.source_observed_at END) AS seen) e
WHERE e.seen < :until
"""
)

_PREVIOUS = text(
    _WANTED
    + """
SELECT w.*,p.data_coverage_json #>> '{new_products_score_facts_v2,speed_start_la}' AS day,
 p.data_coverage_json #>> '{new_products_score_facts_v2,speed_start_source}' AS origin
FROM wanted w JOIN biz_new_product_registry r
 ON r.source_account_ref=w.account AND r.store_id=w.store AND r.item_id=w.item
JOIN biz_new_product_performance_current p ON p.registry_id=r.id
"""
)

_ORDERS = text("""
WITH wanted AS (
 SELECT * FROM jsonb_to_recordset(CAST(:wanted AS jsonb))
 AS j(account text,store text,item text,start_day date)
)
SELECT w.account,w.store,w.item,d.business_date_la AS day,d.order_count,d.sales_qty
FROM wanted w JOIN mart_daily_sales_item_day d
 ON d.source_account_ref=w.account AND d.store_id=w.store AND d.item_id=w.item
 AND d.business_date_la BETWEEN w.start_day AND least(w.start_day+13,:cutoff)
""")


def _start(seen: datetime | None, exact_time: str | None, reported_at: datetime | None = None):
    if exact_time:
        try:
            exact = datetime.fromisoformat(exact_time)
            if exact.tzinfo and exact <= (seen or reported_at):
                return exact.astimezone(LA).date(), "exact"
        except ValueError:
            pass
    return (seen.astimezone(LA).date(), "observed") if seen else None


def speed_facts(start, cutoff, rows, fresh):
    day, source = start or (None, "pending")
    elapsed = (cutoff - day).days + 1 if day else None
    result = dict(
        speed_start_la=day,
        speed_start_source=source,
        speed_elapsed_days=elapsed,
        first_order_day=None,
        effective_orders_14d=None,
    )
    if not day or not fresh:
        return result
    if not rows:
        # Sparse SaleStat publishes no row for a product without sales.
        result["effective_orders_14d"] = 0
        return result
    evidence = reconcile_sale_stat_order_evidence(
        first_wfs_day=day, daily_rows=rows, canonical_orders=None
    )
    result.update(
        first_order_day=evidence.first_order_day, effective_orders_14d=evidence.effective_orders
    )
    return result


def load_speed(source, target, keys, cutoff, watermarks=None):
    if not keys:
        return {}
    if watermarks is None:
        from .unified_publish import _store_watermarks

        watermarks = _store_watermarks(source, keys, cutoff)
    wanted = [dict(account=a, store=s, item=i) for a, s, i in keys]
    params = dict(
        wanted=json.dumps(wanted),
        cutoff=cutoff,
        until=datetime.combine(cutoff + timedelta(days=1), datetime.min.time(), LA),
    )
    starts = {}
    for row in source.execute(_STARTS, params).mappings():
        key = row["account"], row["store"], row["item"]
        candidate = _start(row["seen"], row["exact_time"], row.get("reported_at"))
        if not candidate:
            continue
        starts[key] = min(starts.get(key, candidate), candidate)
    # Keep the original observation when a later refresh replaces current status.
    for row in target.execute(_PREVIOUS, params).mappings():
        if row["origin"] not in ("exact", "observed"):
            continue
        try:
            day = date.fromisoformat(row["day"])
        except (ValueError, TypeError):
            continue
        if day <= cutoff:
            key = row["account"], row["store"], row["item"]
            candidate = day, row["origin"]
            starts[key] = min(starts.get(key, candidate), candidate)
    daily = defaultdict(list)
    if starts:
        params["wanted"] = json.dumps(
            [
                dict(account=a, store=s, item=i, start_day=day.isoformat())
                for (a, s, i), (day, _) in starts.items()
            ]
        )
        for row in source.execute(_ORDERS, params).mappings():
            daily[row["account"], row["store"], row["item"]].append(row)
    return {
        k: speed_facts(starts.get(k), cutoff, daily[k], watermarks.get(k[:2]) == cutoff)
        for k in keys
    }
