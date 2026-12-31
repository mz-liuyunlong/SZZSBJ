"""Independent, LA-calendar order-speed evidence for the existing scoring workflow."""

import json
import re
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
 SELECT w.*,h.advertiser_id,h.campaign_id,h.source_observed_at AS seen,h.payload_json AS payload
 FROM wanted w JOIN biz_walmart_ad_account_store_mapping m
 ON m.source_account_ref=w.account AND m.store_id=w.store AND m.mapping_status='confirmed'
 JOIN biz_walmart_ad_item_history h ON h.advertiser_id=m.advertiser_id AND h.item_id=w.item
 WHERE h.ad_item_id IS NOT NULL AND h.campaign_id IS NOT NULL AND h.ad_group_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM biz_walmart_ad_account_store_mapping other
     WHERE other.advertiser_id=m.advertiser_id AND other.source_account_ref<>w.account)
 UNION ALL
 SELECT w.*,d.advertiser_id,d.campaign_id,e.source_observed_at,e.payload_json
 FROM wanted w JOIN fact_walmart_ad_item_sp_daily d
 ON d.source_account_ref=w.account AND d.store_id=w.store AND d.item_id=w.item
 JOIN fact_walmart_ad_item_sp_daily_ext e
 USING(source_account_ref,advertiser_id,business_date_la,source_line_hash)
 JOIN biz_walmart_ad_account_store_mapping m ON m.source_account_ref=w.account
 AND m.advertiser_id=d.advertiser_id AND m.store_id=w.store AND m.mapping_status='confirmed'
 WHERE d.business_date_la<=:cutoff
)
SELECT account,store,item,min(seen) FILTER (WHERE enabled) AS seen,
       payload->>'firstEnabledAt' AS exact_time, max(seen) AS reported_at,
       campaign_name, start_date_la, payload->>'campaignName' AS item_campaign_name
FROM (
 SELECT o.*,c.campaign_name,c.start_date_la,
 lower(trim(payload->>'campaignStatus')) IN ('enabled','live')
 AND lower(trim(payload->>'adGroupStatus'))='enabled'
 AND lower(trim(payload->>'adStatus'))='enabled'
 AND lower(trim(payload->>'reviewStatus'))='approved' AS enabled
 FROM observations o LEFT JOIN biz_ads_campaign_config c
 ON c.source_account_ref=o.account AND c.store_id=o.store AND c.advertiser_id=o.advertiser_id
 AND c.campaign_id=o.campaign_id AND c.ad_type='SP' AND c.observed_at < :until
 WHERE seen < :until
) scoped
GROUP BY account,store,item,advertiser_id,campaign_id,payload->>'firstEnabledAt',
         campaign_name,start_date_la,payload->>'campaignName'
HAVING bool_or(enabled) OR payload->>'firstEnabledAt' IS NOT NULL
UNION ALL
SELECT w.*,e.seen,NULL,e.seen,NULL,NULL,NULL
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


_NAME_DATE = re.compile(r"(?<![\d.])(?:(20\d{2})\.)?(\d{1,2})\.(\d{1,2})$")


def campaign_day(name, anchor: date, cutoff: date) -> date | None:
    """Names encode a business date, not a UTC timestamp. Resolve Dec/Jan near launch."""
    match = _NAME_DATE.search((name or "").strip())
    if not match:
        return None
    year, month, day = match.groups()
    if not year:
        # Choose the year before calendar validation so an invalid Feb 29
        # cannot silently jump to a nearby leap year.
        try:
            reference = date(2000, int(month), int(day))
        except ValueError:
            return None
        gap = (reference - anchor.replace(year=2000)).days
        year = anchor.year + (gap < -183) - (gap > 183)
    try:
        start = date(int(year), int(month), int(day))
    except ValueError:
        return None
    return start if start <= cutoff else None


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
    named = {}
    for row in source.execute(_STARTS, params).mappings():
        key = row["account"], row["store"], row["item"]
        candidate = _start(row["seen"], row["exact_time"], row.get("reported_at"))
        if not candidate:
            continue
        starts[key] = min(starts.get(key, candidate), candidate)
        anchor = row.get("start_date_la") or candidate[0]
        for field in ("campaign_name", "item_campaign_name"):
            day = campaign_day(row.get(field), anchor, cutoff)
            if day:
                named[key] = min(named.get(key, day), day)
                break
    # Keep the original observation when a later refresh replaces current status.
    for row in target.execute(_PREVIOUS, params).mappings():
        if row["origin"] not in ("exact", "observed", "campaign_name"):
            continue
        try:
            day = date.fromisoformat(row["day"])
        except (ValueError, TypeError):
            continue
        if day <= cutoff:
            key = row["account"], row["store"], row["item"]
            if row["origin"] == "campaign_name":
                named[key] = min(named.get(key, day), day)
                continue
            candidate = day, row["origin"]
            starts[key] = min(starts.get(key, candidate), candidate)
    starts.update({key: (day, "campaign_name") for key, day in named.items()})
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
