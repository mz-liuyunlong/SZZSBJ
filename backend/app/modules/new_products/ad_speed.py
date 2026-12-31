"""Independent, LA-calendar order-speed evidence for the existing scoring workflow."""

import json
from collections import defaultdict
from datetime import datetime, timedelta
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
# Use item data only for membership. The latest campaign sync may happen after
# the sales cutoff, so compare the campaign's business date, not its sync time.
_STARTS = text(
    _WANTED
    + """
, links AS (
 SELECT w.*,d.advertiser_id,d.campaign_id
 FROM wanted w JOIN fact_walmart_ad_item_sp_daily d
 ON d.source_account_ref=w.account AND d.store_id=w.store AND d.item_id=w.item
 WHERE d.business_date_la<=:cutoff
 UNION
 SELECT w.*,i.advertiser_id,i.campaign_id
 FROM wanted w JOIN dwd_walmart_ad_item_config_ext i
 ON i.source_account_ref=w.account AND i.item_id=w.item
 WHERE i.source_observed_at < :until
 UNION
 SELECT w.*,h.advertiser_id,h.campaign_id
 FROM wanted w JOIN biz_walmart_ad_item_history h ON h.item_id=w.item
 WHERE h.source_observed_at < :until AND h.ad_item_id IS NOT NULL AND h.ad_group_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM biz_walmart_ad_account_store_mapping other
     WHERE other.advertiser_id=h.advertiser_id AND other.source_account_ref<>w.account)
)
SELECT l.account,l.store,l.item,min(c.start_date_la) AS start_day
FROM links l JOIN biz_walmart_ad_account_store_mapping m
 ON m.source_account_ref=l.account AND m.store_id=l.store
 AND m.advertiser_id=l.advertiser_id AND m.mapping_status='confirmed'
JOIN biz_ads_campaign_config c
 ON c.source_account_ref=l.account AND c.store_id=l.store AND c.advertiser_id=l.advertiser_id
 AND c.campaign_id=l.campaign_id AND c.ad_type='SP' AND c.config_source='queryCampaignSpList'
WHERE c.start_date_la<=:cutoff
GROUP BY l.account,l.store,l.item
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


def speed_facts(day, cutoff, rows, fresh):
    elapsed = (cutoff - day).days + 1 if day else None
    result = dict(
        speed_start_la=day,
        speed_start_source="campaign_start" if day else "pending",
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


def load_speed(source, keys, cutoff, watermarks=None):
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
    starts = {
        (row["account"], row["store"], row["item"]): row["start_day"]
        for row in source.execute(_STARTS, params).mappings()
    }
    daily = defaultdict(list)
    if starts:
        params["wanted"] = json.dumps(
            [
                dict(account=a, store=s, item=i, start_day=day.isoformat())
                for (a, s, i), day in starts.items()
            ]
        )
        for row in source.execute(_ORDERS, params).mappings():
            daily[row["account"], row["store"], row["item"]].append(row)
    return {
        k: speed_facts(starts.get(k), cutoff, daily[k], watermarks.get(k[:2]) == cutoff)
        for k in keys
    }
