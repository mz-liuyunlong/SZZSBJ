"""One source per grain, never add campaign totals and product totals together."""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.sku_detail.alias_resolution import PEOPLE_SQL

SCOPE = """
SELECT m.source_account_ref,m.store_id,m.advertiser_id,false AS unresolved,
       m.store_id AS owner_store,
       coalesce(st.shop, nullif(trim(m.source_seller_name),''),'店铺 '||m.store_id) AS account
FROM biz_walmart_ad_account_store_mapping m
JOIN dim_walmart_advertisers a USING (source_account_ref,advertiser_id)
LEFT JOIN LATERAL (
 SELECT min(nullif(trim(d.store_name),'')) AS shop
 FROM dim_lingxing_stores d
 WHERE d.source_account_ref=m.source_account_ref AND d.store_id=m.store_id
 AND (d.platform_code_raw='10008' OR lower(d.platform_code) IN ('10008','walmart'))
) st ON true
WHERE m.mapping_status='confirmed' AND m.store_id IS NOT NULL
AND (a.store_id IS NULL OR a.store_id=m.store_id)
"""
# No store inference. Only business super admins may query by advertiser alone.
# Preserve the synthetic identity. A name match never grants access or inventory.
# Resolve SKU owner only when a unique exact name and the daily store ID agree.
UNMAPPED_SCOPE = """
SELECT m.source_account_ref,'@unmapped' AS store_id,m.advertiser_id,true AS unresolved,
       st.owner_store,
       coalesce(nullif(trim(m.source_seller_name),''),'店铺待确认 ' || m.advertiser_id) AS account
FROM biz_walmart_ad_account_store_mapping m
JOIN dim_walmart_advertisers a USING (source_account_ref,advertiser_id)
LEFT JOIN LATERAL (
 SELECT CASE WHEN count(distinct d.store_id)=1 THEN min(d.store_id) END AS owner_store
 FROM dim_lingxing_stores d
 WHERE d.source_account_ref=m.source_account_ref
 AND (d.platform_code_raw='10008' OR lower(d.platform_code) IN ('10008','walmart'))
 AND lower(trim(d.store_name))=lower(nullif(trim(m.source_seller_name),''))
) st ON true
WHERE m.mapping_status='ambiguous' AND m.store_id IS NULL AND a.store_id IS NULL
"""

METRICS = {
    "spend": "adSpend",
    "sales": "attributedSales",
    "units": "attributedUnits",
    "orders": "attributedOrders",
    "impressions": "numAdsShown",
    "clicks": "numAdsClicks",
    "directSales": "advertisedSkuSales",
    "associatedSales": "otherSkuSales",
}


# Collapse days before joining current settings. Never sum a budget or unit bid.
# A missing measure stays unknown if even one contributing row lacks it.
def product_sql(detail: bool) -> str:
    fields = {
        "spend": "f.ad_spend_amount",
        "sales": "f.attributed_sales_amount",
        "orders": "f.attributed_orders",
        "units": "f.attributed_units",
        "clicks": "f.num_ads_clicks",
        "impressions": "f.num_ads_shown",
        "directSales": "f.advertised_sku_sales_amount",
        "associatedSales": "e.other_sku_sales_amount",
    }
    measures_sql = ",".join(
        f"'{k}',CASE WHEN count({v})=count(*) THEN sum({v})::text END" for k, v in fields.items()
    )
    restrict = "AND f.campaign_id=:cid AND f.ad_type=lower(:kind)" if detail else ""
    return f"""
, daily AS (
SELECT f.source_account_ref,s.store_id,f.advertiser_id,upper(f.ad_type) AS ad_type,
 f.campaign_id,f.ad_group_id,f.ad_item_id,f.item_id,s.account,
 max(f.synced_at) AS observed_at,jsonb_build_object({measures_sql}) AS metrics
FROM fact_walmart_ad_item_sp_daily f
JOIN scope s ON s.source_account_ref=f.source_account_ref
 AND (s.unresolved OR s.store_id=f.store_id) AND s.advertiser_id=f.advertiser_id
JOIN gov_walmart_ad_daily_coverage g ON g.source_account_ref=f.source_account_ref
 AND g.advertiser_id=f.advertiser_id AND g.business_date_la=f.business_date_la
 AND g.ad_type=f.ad_type AND g.published_at IS NOT NULL
LEFT JOIN fact_walmart_ad_item_sp_daily_ext e ON e.source_account_ref=f.source_account_ref
 AND e.advertiser_id=f.advertiser_id AND e.source_line_hash=f.source_line_hash
 AND e.business_date_la=f.business_date_la
WHERE f.business_date_la BETWEEN :start AND :end AND f.campaign_id IS NOT NULL
 AND f.ad_spend_currency_code='USD'
 AND coalesce(f.attributed_sales_currency_code,'USD')='USD'
 AND coalesce(f.advertised_sku_sales_currency_code,'USD')='USD'

 AND btrim(f.campaign_id)<>'' AND f.ad_type IN ('sp','sb','sv') {restrict}
 GROUP BY f.source_account_ref,s.store_id,f.advertiser_id,f.ad_type,
 f.campaign_id,f.ad_group_id,f.ad_item_id,f.item_id,s.account
)
SELECT f.source_account_ref,f.store_id,f.advertiser_id,f.ad_type,
 f.campaign_id,jsonb_build_array(f.ad_group_id,f.ad_item_id,f.item_id)::text AS entity_key,
 jsonb_build_object('campaignName',c.campaign_name,'campaignStatus',c.campaign_status_raw,
 'targetingType',c.campaign_and_targeting_type,'adGroupName',c.ad_group_name,
 'adGroupId',f.ad_group_id,'adGroupStatus',c.ad_group_status_raw,
 'adStatus',c.ad_status_raw,'adItemId',f.ad_item_id,'itemId',f.item_id,
 'adName',c.ad_name,'productName',l.title,'availableQuantity',l.wfs_available_quantity,
 'bid',c.bid_amount,'suggestedBid',c.suggested_bid_amount,
 'reviewStatus',c.review_status_raw,'entityCreateAt',c.entity_created_at_raw) AS attributes,

 f.metrics,f.observed_at,f.account
FROM daily f
LEFT JOIN dwd_walmart_ad_item_config_ext c ON c.source_account_ref=f.source_account_ref
 AND c.advertiser_id=f.advertiser_id AND c.campaign_id=f.campaign_id
 AND c.ad_group_id=f.ad_group_id AND c.ad_item_id=f.ad_item_id AND c.item_id=f.item_id
LEFT JOIN dim_walmart_listings l ON f.store_id<>'@unmapped'
 AND l.source_account_ref=f.source_account_ref
 AND l.store_id=f.store_id AND l.item_id=f.item_id

LIMIT 100001
"""


Row = dict[str, Any]


def ratio(a: Decimal | None, b: Decimal | None, scale: int = 1) -> Decimal | None:
    return a * scale / b if a is not None and b else None


def measures(rows: list[Row]) -> Row:
    result: Row = {}
    for name in METRICS:
        values = [r.get(name) for r in rows]
        result[name] = sum(Decimal(str(v)) for v in values) if rows and None not in values else None
    spend, clicks, sales, orders = (result[k] for k in ("spend", "clicks", "sales", "orders"))
    result.update(
        ctr=ratio(clicks, result["impressions"], 100),
        cpc=ratio(spend, clicks),
        acos=ratio(spend, sales, 100),
        roas=ratio(sales, spend),
        cvr=ratio(orders, clicks, 100),
        aov=ratio(sales, orders),
        cpa=ratio(spend, orders),
    )
    return result


def status(raw: Any) -> str | None:
    return {
        "enabled": "enabled",
        "live": "enabled",
        "paused": "paused",
        "disabled": "paused",
        "completed": "ended",
        "ended": "ended",
    }.get(str(raw).strip().lower())


def display(dim: str, r: Row) -> Row:
    a = r["attributes"]
    cid = r["campaign_id"]
    identity = [
        r[k] for k in ("source_account_ref", "store_id", "advertiser_id", "ad_type", "campaign_id")
    ]
    if dim != "campaigns":
        identity.append(r["entity_key"])
    entity = {
        "campaigns": cid,
        "adGroups": a.get("adGroupId"),
        "adItems": a.get("adItemId"),
        "keywords": a.get("keywordId") or a.get("keywordName"),
        "pageTypes": a.get("pageType"),
        "platforms": a.get("platform"),
        "searchTerms": a.get("searchedKeyword") or a.get("searchTerm"),
    }[dim]
    name = {
        "campaigns": a.get("campaignName"),
        "adGroups": a.get("adGroupName"),
        "adItems": a.get("adName") or a.get("productName") or a.get("itemId"),
        "keywords": a.get("keywordName") or a.get("keyword"),
    }.get(dim) or entity
    field = {"adItems": "adStatus", "adGroups": "adGroupStatus", "keywords": "keywordStatus"}.get(
        dim, "campaignStatus"
    )
    target = a.get("targetingType") or a.get("campaignAndTargetingType")
    if target:
        target = {"auto": "自动", "manual": "手动"}.get(
            re.split(r"[-+]", str(target).lower().strip())[-1], target
        )
    result = dict(
        id=json.dumps(identity, ensure_ascii=False, separators=(",", ":")),
        entityId=entity,
        campaignId=cid,
        sourceAccount=r["source_account_ref"],
        storeId=r["store_id"],
        advertiserId=r["advertiser_id"],
        account=r["account"],
        name=name or "--",
        type=r["ad_type"],
        target=target or "--",
        status=status(a.get(field) or a.get("keywordState")),
        rawStatus=a.get(field),
        budgetType={"daily": "每日预算", "total": "总预算", "both": "每日及总预算"}.get(
            a.get("budgetType"), a.get("budgetType") or "--"
        ),
        totalBudget=a.get("totalBudget") or "--",
        startDate=a.get("startDate") or "--",
        endDate=a.get("endDate") or "--",
        createdAt=a.get("entityCreateAt"),
        productId=a.get("itemId"),
        campaignName=a.get("campaignName") or cid,
    )
    for k in (
        "adGroupName",
        "itemId",
        "productName",
        "matchType",
        "reviewStatus",
        "biddingStrategy",
    ):
        result[k] = a.get(k)
    for k in ("dailyBudget", "bid", "suggestedBid", "availableQuantity"):
        result[k] = Decimal(str(a[k])) if a.get(k) is not None else None
    return result


def aggregate(records: list[Row], dim: str) -> list[Row]:
    grouped: dict[str, list[Row]] = defaultdict(list)
    latest: dict[str, Row] = {}
    for r in records:
        row = display(dim, r)
        key = row["id"]
        grouped[key].append(r["metrics"])
        if key not in latest or r["observed_at"] > latest[key]["observed_at"]:
            latest[key] = r
    return [{**display(dim, latest[key]), **measures(grouped[key])} for key in sorted(grouped)]


def finish(rows: list[Row], q: Row) -> Row:
    counts = {k: Counter(r[k] for r in rows if r[k]) for k in ("account", "type", "status")}
    words = [x.strip().casefold() for x in q["keyword"].splitlines() if x.strip()]
    selected = [
        r
        for r in rows
        if all(not q[k] or r[k] in q[k] for k in counts)
        and (not words or any(w in str(r.get(q["search"]) or "").casefold() for w in words))
    ]
    summary = measures(selected)
    budgets = [r.get("dailyBudget") for r in selected]
    summary["dailyBudget"] = sum(budgets) if budgets and None not in budgets else None
    for r in [*selected, summary]:
        for key, share in (
            ("spend", "spend"),
            ("impressions", "impression"),
            ("clicks", "click"),
            ("units", "unit"),
            ("sales", "sales"),
            ("orders", "order"),
        ):
            r[share + "Share"] = ratio(r[key], summary[key], 100)
    offset = (q["page"] - 1) * q["page_size"]
    return {
        "items": selected[offset : offset + q["page_size"]],
        "total": len(selected),
        "summary": summary,
        "facets": counts,
    }


def query(db: Session, grants: list[tuple[list[str], list[str]]], q: Row) -> tuple[Row, Row]:
    params = dict(q)
    conditions = []
    for i, (sources, stores) in enumerate(grants):
        if not sources or not stores:
            continue
        params[f"src{i}"] = sources
        params[f"store{i}"] = stores
        conditions.append(f"""(('*'=ANY(:src{i}) OR m.source_account_ref=ANY(:src{i}))
            AND ('*'=ANY(:store{i}) OR m.store_id=ANY(:store{i})))""")
    if not conditions:
        raise PermissionError
    scope = SCOPE + " AND (" + " OR ".join(conditions) + ")"
    if q.get("allow_unmapped") and grants == [(["*"], ["*"])]:
        scope += " UNION ALL " + UNMAPPED_SCOPE
    dim = q["dim"]
    detail = dim != "campaigns"
    if detail:
        scope = (
            "SELECT * FROM (" + scope + ") allowed WHERE source_account_ref=:source "
            "AND store_id=:store AND advertiser_id=:aid"
        )
    if not detail:
        return campaign_page(db, "WITH scope AS (" + scope + ") ", params)
    if not db.execute(text(scope), params).first():
        raise PermissionError
    prefix = "WITH scope AS (" + scope + ") "

    supported = dim in ("campaigns", "adGroups", "adItems")
    if not supported:
        return finish([], q), {
            "source_tables": [],
            "coverage": "unavailable",
            "itemRollup": False,
            "asOf": None,
        }
    records = db.execute(text(prefix + product_sql(detail)), params).mappings().all()
    if len(records) > 100000:
        raise OverflowError
    rows = []
    for record in records:
        x = dict(record)
        if dim == "adGroups":
            group = x["attributes"].get("adGroupId")
            if not group:
                continue
            x["entity_key"] = group
        rows.append(x)
    data = finish(aggregate(rows, dim), q)
    return data, {
        "source": "published_item_daily",
        "source_tables": [
            "fact_walmart_ad_item_sp_daily",
            "dwd_walmart_ad_item_config_ext",
            "fact_walmart_ad_item_sp_daily_ext",
            "gov_walmart_ad_daily_coverage",
            "dim_lingxing_stores",
        ],
        "coverage": "partial",
        "itemRollup": dim != "adItems",
        "asOf": max((r["observed_at"] for r in rows), default=None),
        "currency": "USD",
        "timezone": "America/Los_Angeles",
        "start": q["start"],
        "end": q["end"],
    }


# Select a single source per advertiser/type/day. The offline publisher commits a full
# slice in one transaction. A newly replaced item report invalidates the previous run.
def overview_sql(owners: bool) -> str:
    owner_links = (
        """
, products_by_item AS (
 SELECT DISTINCT source_account_ref,store_id,advertiser_id,campaign_id,type,
   link.item AS item_id, link.store AS listing_store
 FROM grouped g CROSS JOIN LATERAL jsonb_to_recordset(g.links) link(item text,store text)
 WHERE link.store=g.owner_store
)
"""
        if owners
        else ""
    )
    return (
        """
, coverage AS MATERIALIZED (
 SELECT g.source_account_ref,g.advertiser_id,g.business_date_la,g.ad_type,g.run_id,
        g.published_at,s.store_id,s.unresolved,s.account,s.owner_store
 FROM gov_walmart_ad_daily_coverage g JOIN scope s USING(source_account_ref,advertiser_id)
 WHERE g.business_date_la BETWEEN :start AND :end AND g.published_at IS NOT NULL
  AND g.currency_code='USD' AND g.row_count>0 AND g.ad_type IN ('sp','sv','sb')
), configs AS MATERIALIZED (
 SELECT c.source_account_ref,c.advertiser_id,c.ad_type,c.campaign_id,c.id,
   c.campaign_name,c.campaign_status,c.targeting_type,c.settings->'item_links' AS links,
   s.store_id,s.account,s.owner_store,c.config_source
 FROM biz_ads_campaign_config c JOIN scope s USING(source_account_ref,advertiser_id)
 WHERE (s.unresolved OR c.store_id=s.store_id)
   AND c.currency_code='USD' AND c.archived_at IS NULL
), ready AS MATERIALIZED (
 SELECT c.source_account_ref,c.advertiser_id,c.ad_type,c.campaign_id,
        m.business_date_la,m.run_id,m.spend_amount AS spend,
        m.attributed_sales_amount AS sales,m.attributed_orders AS orders,
        m.attributed_units AS units,m.clicks,m.impressions,g.published_at AS seen
 FROM mart_ads_campaign_daily m JOIN configs c
   ON c.source_account_ref=m.source_account_ref AND c.id=m.campaign_ref
 JOIN coverage g ON g.source_account_ref=c.source_account_ref AND g.advertiser_id=c.advertiser_id
   AND upper(g.ad_type)=c.ad_type AND g.business_date_la=m.business_date_la AND g.run_id=m.run_id
 WHERE m.business_date_la BETWEEN :start AND :end AND m.attribution_days=14
   AND m.currency_code='USD' AND m.metric_source='adItems'
), missing AS MATERIALIZED (
 SELECT g.* FROM coverage g WHERE NOT EXISTS (
   SELECT 1 FROM ready r WHERE r.source_account_ref=g.source_account_ref
    AND r.advertiser_id=g.advertiser_id AND r.ad_type=upper(g.ad_type)
    AND r.business_date_la=g.business_date_la AND r.run_id=g.run_id)
 UNION ALL
 SELECT g.source_account_ref,g.advertiser_id,g.business_date_la,g.ad_type,g.run_id,
   NULL::timestamptz,s.store_id,s.unresolved,s.account,s.owner_store
 FROM (SELECT DISTINCT ON (d.source_account_ref,d.advertiser_id,d.ad_type) d.*
       FROM gov_walmart_ad_daily_coverage d WHERE d.published_at IS NOT NULL AND d.row_count>0
         AND d.currency_code='USD' AND d.business_date_la<:start
       ORDER BY d.source_account_ref,d.advertiser_id,d.ad_type,d.business_date_la DESC) g
 JOIN scope s USING(source_account_ref,advertiser_id)
 WHERE :roster AND NOT EXISTS (SELECT 1 FROM configs c
   WHERE c.source_account_ref=g.source_account_ref AND c.advertiser_id=g.advertiser_id
     AND c.ad_type=upper(g.ad_type) AND c.links IS NOT NULL)
 AND NOT EXISTS (SELECT 1 FROM coverage r WHERE r.source_account_ref=g.source_account_ref
     AND r.advertiser_id=g.advertiser_id AND r.ad_type=g.ad_type)
), fallback AS MATERIALIZED (
 SELECT g.source_account_ref,g.advertiser_id,upper(g.ad_type) AS ad_type,f.campaign_id,
        g.business_date_la,g.run_id,f.ad_spend_amount AS spend,f.attributed_sales_amount AS sales,
        f.attributed_orders AS orders,f.attributed_units AS units,f.num_ads_clicks AS clicks,
        f.num_ads_shown AS impressions,g.published_at AS seen,
        f.item_id,f.ad_group_id,f.ad_item_id,f.store_id AS actual_store
 FROM missing g CROSS JOIN LATERAL (
    SELECT campaign_id,ad_spend_amount,attributed_sales_amount,attributed_orders,attributed_units,
        num_ads_clicks,num_ads_shown,item_id,ad_group_id,ad_item_id,store_id
    FROM fact_walmart_ad_item_sp_daily f
    WHERE f.source_account_ref=g.source_account_ref AND f.advertiser_id=g.advertiser_id
      AND f.business_date_la=g.business_date_la AND f.ad_type=g.ad_type
      AND (g.unresolved OR f.store_id=g.store_id) AND btrim(f.campaign_id)<>''
      AND f.ad_spend_currency_code='USD' AND coalesce(f.attributed_sales_currency_code,'USD')='USD'
    OFFSET 0
 ) f
), metrics AS (
 SELECT source_account_ref,advertiser_id,ad_type,campaign_id,max(seen) AS seen,
   CASE WHEN count(spend)=count(*) THEN sum(spend) END AS spend,
   CASE WHEN count(sales)=count(*) THEN sum(sales) END AS sales,
   CASE WHEN count(orders)=count(*) THEN sum(orders) END AS orders,
   CASE WHEN count(units)=count(*) THEN sum(units) END AS units,
   CASE WHEN count(clicks)=count(*) THEN sum(clicks) END AS clicks,
   CASE WHEN count(impressions)=count(*) THEN sum(impressions) END AS impressions
 FROM (SELECT * FROM ready UNION ALL
       SELECT source_account_ref,advertiser_id,ad_type,campaign_id,business_date_la,run_id,
              spend,sales,orders,units,clicks,impressions,seen FROM fallback
               WHERE seen IS NOT NULL) data
 GROUP BY 1,2,3,4
), fallback_info AS (
 SELECT f.source_account_ref,f.advertiser_id,f.ad_type,f.campaign_id,
    (array_agg(c.campaign_name ORDER BY c.source_observed_at DESC NULLS LAST))[1] AS name,
    (array_agg(c.campaign_status_raw ORDER BY c.source_observed_at DESC NULLS LAST))[1] AS raw,
    (array_agg(c.campaign_and_targeting_type ORDER BY
                c.source_observed_at DESC NULLS LAST))[1] AS target,
    jsonb_agg(DISTINCT jsonb_build_object('item',f.item_id,'store',f.actual_store)) AS links
 FROM fallback f LEFT JOIN dwd_walmart_ad_item_config_ext c
 USING(source_account_ref,advertiser_id,campaign_id,ad_group_id,ad_item_id,item_id)
 GROUP BY 1,2,3,4
), grouped AS MATERIALIZED (
 SELECT source_account_ref,advertiser_id,ad_type AS type,campaign_id,s.store_id,s.account,
        s.owner_store,coalesce(i.links,c.links) AS links,c.id AS config_id,
        coalesce(c.campaign_name,i.name,campaign_id) AS name,
        coalesce(c.campaign_status,i.raw) AS raw,coalesce(c.targeting_type,i.target) AS target,
        m.seen,m.spend,m.sales,m.orders,m.units,m.clicks,m.impressions
 FROM configs c FULL JOIN metrics m USING(source_account_ref,advertiser_id,ad_type,campaign_id)
 FULL JOIN fallback_info i USING(source_account_ref,advertiser_id,ad_type,campaign_id)
 JOIN scope s USING(source_account_ref,advertiser_id)
)
"""
        + owner_links
    )


CONFIG_SQL = """
 SELECT jsonb_agg((to_jsonb(p)-'links'-'config_id'-'owner_store') ||
   CASE WHEN cfg.config_source='queryCampaignSpList' THEN
     jsonb_build_object('startDate',cfg.start_date_la,'endDate',cfg.end_date_la,
        'budgetType',cfg.budget_type,'totalBudget',cfg.total_budget::text,
        'dailyBudget',cfg.daily_budget::text,'strategy',cfg.bidding_strategy,
        'configAt',cfg.observed_at)
   WHEN sp.campaign_id IS NOT NULL THEN jsonb_build_object(
        'startDate',sp.payload_json->>'startDate','endDate',sp.payload_json->>'endDate',
        'budgetType',sp.payload_json->>'budgetType','totalBudget',sp.payload_json->>'totalBudget',
        'dailyBudget',sp.payload_json->>'dailyBudget',
        'strategy',sp.payload_json#>>'{biddingStrategy,strategy}','configAt',sp.last_seen_at)
   ELSE '{}'::jsonb END
   ORDER BY p.SORT_KEY SORT_DIRECTION NULLS LAST,p.source_account_ref,p.store_id,
            p.advertiser_id,p.type,p.campaign_id)
 FROM page_rows p LEFT JOIN biz_ads_campaign_config cfg
   ON cfg.id=p.config_id AND cfg.source_account_ref=p.source_account_ref
 LEFT JOIN biz_walmart_ad_campaign_catalog sp ON p.type='SP' AND sp.campaign_kind='SP'
   AND sp.advertiser_id=p.advertiser_id AND sp.campaign_id=p.campaign_id
   AND NOT sp.classification_conflict AND sp.payload_json->>'_origin'='queryCampaignSpList'
   AND sp.payload_json->>'_source'=p.source_account_ref
"""


def campaign_page(db: Session, prefix: str, params: Row) -> tuple[Row, Row]:
    """One statement for scoped facets, totals, sorting and the visible page."""
    sort = {"spend": "spend", "impressions": "impressions", "clicks": "clicks"}[params["sort"]]
    direction = "ASC" if params["order"] == "asc" else "DESC"
    column = {
        "name": "name",
        "campaignId": "campaign_id",
        "account": "account",
        "entityId": "campaign_id",
    }[params["search"]]
    params["words"] = [w.strip().lower() for w in params["keyword"].splitlines() if w.strip()]
    params["offset"] = (params["page"] - 1) * params["page_size"]
    predicates = [f"{key}=ANY(:{key})" for key in ("account", "status", "type") if params[key]]
    if params["owner"]:
        predicates.append("b.owners && CAST(:owner AS text[])")
    if params["words"]:
        predicates.append(f"""EXISTS (SELECT 1 FROM unnest(CAST(:words AS text[])) w
                              WHERE strpos(lower(b.{column}),w)>0)""")
    match = " AND ".join(predicates) or "TRUE"
    fields = {
        "spend": "ad_spend_amount",
        "sales": "attributed_sales_amount",
        "orders": "attributed_orders",
        "units": "attributed_units",
        "clicks": "num_ads_clicks",
        "impressions": "num_ads_shown",
    }

    def sums(source: bool) -> str:
        return ",".join(
            f"CASE WHEN count({v})=count(*) THEN sum({v}) END AS {k}"
            for k, v in (fields.items() if source else [(key, key) for key in fields])
        )

    facets = ",".join(
        f"'{k}',coalesce((SELECT jsonb_object_agg({k},n) FROM "
        f"(SELECT {k},count(*) n FROM base WHERE {k} IS NOT NULL GROUP BY {k}) z),'{{}}')"
        for k in ("type", "status")
    )
    facets += """,'account', coalesce((SELECT jsonb_object_agg(account,n) FROM
        (SELECT a.account,count(b.campaign_id) n FROM (SELECT DISTINCT account FROM scope) a
        LEFT JOIN base b USING(account) GROUP BY a.account) z),'{}')"""
    facets += """,'owner', coalesce((SELECT jsonb_object_agg(person,n) FROM
        (SELECT person,count(*) n FROM base CROSS JOIN LATERAL unnest(owners) AS u(person)
        GROUP BY person) z),'{}')"""
    # Keep the SKU alias graph off the critical path. Materialize once for the
    # follow-up request so it cannot be evaluated once for each advertised item.
    owners = params.get("include_owners", True) or bool(params["owner"])
    people_cte = f", people AS MATERIALIZED ({PEOPLE_SQL})" if owners else ""
    # Keep one-to-many listing matches out of the metric aggregation.
    owner_cte = (
        """
, campaign_owners AS (
 SELECT p.source_account_ref,p.store_id,p.advertiser_id,p.campaign_id,p.type,
        array_agg(DISTINCT person.owner_name ORDER BY person.owner_name) AS matched
 FROM products_by_item p
 JOIN dim_walmart_listings l
   ON l.source_account_ref=p.source_account_ref
   AND l.store_id=p.listing_store AND l.item_id=p.item_id
 JOIN people person ON person.source_account_ref=l.source_account_ref
   AND person.lingxing_sku_code=lower(trim(l.local_sku))
 WHERE nullif(person.owner_name,'未匹配') IS NOT NULL
 GROUP BY 1,2,3,4,5
)
"""
        if owners
        else ""
    )
    owner_join = (
        "LEFT JOIN campaign_owners "
        "USING(source_account_ref,store_id,advertiser_id,campaign_id,type)"
        if owners
        else ""
    )
    owner_column = "coalesce(matched,ARRAY['未匹配']::text[])" if owners else "NULL::text[]"
    # With a single source the planner may match on source alone, then discard
    # millions of candidate SKU pairs. Prefer full-key hash joins in this read tx.
    params["roster"] = (
        params["start"] == params["end"] == datetime.now(ZoneInfo("America/Los_Angeles")).date()
    )
    modern = db.scalar(
        text("""
      SELECT to_regclass('biz_ads_campaign_config') IS NOT NULL
        AND to_regclass('mart_ads_campaign_daily') IS NOT NULL,
        set_config('statement_timeout','9s',true),set_config('jit','off',true),
        set_config('enable_nestloop','off',true),set_config('enable_mergejoin','off',true)
    """)
    )
    if modern:
        source_sql = overview_sql(owners)
        item_sql = CONFIG_SQL.replace("SORT_KEY", sort).replace("SORT_DIRECTION", direction)
    else:
        legacy_from = "fact_walmart_ad_item_sp_daily f"
        legacy_days = "f.business_date_la BETWEEN :start AND :end"
        legacy_values = "max(f.synced_at) AS seen," + sums(True)
        if params["roster"]:
            legacy_days = "TRUE"
            legacy_from = """(
              SELECT g.source_account_ref,g.advertiser_id,g.ad_type,max(g.business_date_la) AS day
              FROM gov_walmart_ad_daily_coverage g JOIN scope
                  USING(source_account_ref,advertiser_id)
              WHERE g.published_at IS NOT NULL AND g.business_date_la<=:end
              GROUP BY 1,2,3
            ) last_day CROSS JOIN LATERAL (
              SELECT * FROM fact_walmart_ad_item_sp_daily r
              WHERE r.business_date_la=last_day.day AND r.advertiser_id=last_day.advertiser_id
              AND r.source_account_ref=last_day.source_account_ref AND r.ad_type=last_day.ad_type
              OFFSET 0
            ) f"""
            legacy_values = (
                "max(f.synced_at) FILTER (WHERE f.business_date_la=:start) AS seen,"
                + ",".join(
                    f"CASE WHEN max(f.business_date_la)=:start AND count({v})=count(*) "
                    f"THEN sum({v}) END AS {k}"
                    for k, v in fields.items()
                )
            )
        source_sql = f""", products_by_item AS MATERIALIZED (
 SELECT f.source_account_ref,s.store_id,f.advertiser_id,f.campaign_id,
        f.ad_group_id,f.ad_item_id,f.item_id,upper(f.ad_type) AS type,s.account,
        CASE WHEN bool_and(coalesce(s.owner_store=f.store_id,false))
             THEN min(f.store_id) END AS listing_store,
        {legacy_values}
 FROM {legacy_from}
 JOIN scope s ON s.source_account_ref=f.source_account_ref
 AND s.advertiser_id=f.advertiser_id AND (s.unresolved OR s.store_id=f.store_id)
 WHERE {legacy_days}
   AND f.ad_type IN ('sp','sb','sv') AND btrim(f.campaign_id)<>''
   AND f.ad_spend_currency_code='USD' AND coalesce(f.attributed_sales_currency_code,'USD')='USD'
   AND EXISTS (SELECT 1 FROM gov_walmart_ad_daily_coverage g
      WHERE g.source_account_ref=f.source_account_ref AND g.advertiser_id=f.advertiser_id
      AND g.business_date_la=f.business_date_la AND g.ad_type=f.ad_type
      AND g.published_at IS NOT NULL)
 GROUP BY 1,2,3,4,5,6,7,8,9
), ranked AS (
 SELECT p.*,
        c.campaign_name,c.campaign_status_raw,c.campaign_and_targeting_type,
        row_number() OVER (PARTITION BY p.source_account_ref,p.store_id,p.advertiser_id,
              p.type,p.campaign_id ORDER BY c.source_observed_at DESC NULLS LAST,
              p.ad_group_id,p.ad_item_id,p.item_id) AS rn
 FROM products_by_item p LEFT JOIN dwd_walmart_ad_item_config_ext c
 USING(source_account_ref,advertiser_id,campaign_id,ad_group_id,ad_item_id,item_id)
), grouped AS (
 SELECT source_account_ref,store_id,advertiser_id,campaign_id,type,account,
   coalesce(max(campaign_name) FILTER (WHERE rn=1),campaign_id) AS name,
   max(campaign_status_raw) FILTER (WHERE rn=1) AS raw,
   max(campaign_and_targeting_type) FILTER (WHERE rn=1) AS target,
   max(ad_group_id) FILTER (WHERE rn=1) AS ad_group_id,
   max(ad_item_id) FILTER (WHERE rn=1) AS ad_item_id,
   max(item_id) FILTER (WHERE rn=1) AS item_id,max(seen) AS seen,{sums(False)}
 FROM ranked GROUP BY 1,2,3,4,5,6
)"""
        item_sql = f"""SELECT jsonb_agg(to_jsonb(p) || CASE WHEN sp.campaign_id IS NOT NULL THEN
    jsonb_build_object('startDate',sp.payload_json->>'startDate',
                       'endDate',sp.payload_json->>'endDate',
                       'budgetType',sp.payload_json->>'budgetType',
                       'totalBudget',sp.payload_json->>'totalBudget',
                       'dailyBudget',sp.payload_json->>'dailyBudget',
                       'strategy',sp.payload_json#>>'{{biddingStrategy,strategy}}',
                       'configAt',sp.last_seen_at)
    ELSE jsonb_build_object(
   'startDate',coalesce(c.payload_json->>'campaignStartDate',c.payload_json#>>'{{campaign,startDate}}'),
   'endDate',coalesce(c.payload_json->>'campaignEndDate',c.payload_json#>>'{{campaign,endDate}}'),
   'budgetType',coalesce(c.payload_json->>'campaignBudgetType',c.payload_json#>>'{{campaign,budgetType}}'),
   'dailyBudget',coalesce(c.payload_json->>'campaignDailyBudget',c.payload_json#>>'{{campaign,dailyBudget}}'),
   'totalBudget',
      coalesce(c.payload_json->>'campaignTotalBudget',c.payload_json#>>'{{campaign,totalBudget}}'))
       END
   ORDER BY p.{sort} {direction} NULLS LAST,p.source_account_ref,p.store_id,p.advertiser_id,
            p.type,p.campaign_id)
   FROM page_rows p LEFT JOIN dwd_walmart_ad_item_config_ext c
   USING(source_account_ref,advertiser_id,campaign_id,ad_group_id,ad_item_id,item_id)
   LEFT JOIN biz_walmart_ad_campaign_catalog sp ON p.type='SP'
     AND sp.advertiser_id=p.advertiser_id AND sp.campaign_id=p.campaign_id
     AND NOT sp.classification_conflict AND sp.campaign_kind='SP'
     AND sp.payload_json->>'_origin'='queryCampaignSpList'
     AND sp.payload_json->>'_source'=p.source_account_ref"""
    summary_sql = ",".join(
        f"CASE WHEN count({key})=count(seen) THEN sum({key}) END AS {key}" for key in fields
    )
    sql = (
        prefix
        + people_cte
        + source_sql
        + owner_cte
        + f""", base AS MATERIALIZED (
 SELECT grouped.*,{owner_column} AS owners,
        CASE WHEN lower(trim(raw)) IN ('enabled','live') THEN 'enabled'
               WHEN lower(trim(raw)) IN ('paused','disabled') THEN 'paused'
               WHEN lower(trim(raw)) IN ('completed','ended') THEN 'ended' END AS status
 FROM grouped {owner_join}
), filtered AS MATERIALIZED (SELECT * FROM base b WHERE {match}),
page_rows AS (
 SELECT * FROM filtered ORDER BY {sort} {direction} NULLS LAST,
 source_account_ref,store_id,advertiser_id,type,campaign_id LIMIT :page_size OFFSET :offset
), totals AS (SELECT count(*) AS n,max(seen) AS seen,{summary_sql} FROM filtered)
SELECT n,seen,to_jsonb(totals) AS summary,jsonb_build_object({facets}) AS facets,
  ({item_sql}) AS items
FROM totals
"""
    )
    row = db.execute(text(sql), params).mappings().one()
    total = measures([row["summary"]])
    total["dailyBudget"] = None
    items = []
    for raw in row["items"] or []:
        attrs = {
            "campaignName": raw["name"],
            "campaignStatus": raw["raw"],
            "targetingType": raw["target"],
        }
        for key in ("startDate", "endDate"):
            value = raw.get(key)
            if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ].*)?", value):
                attrs[key] = value[:10]
        for key in ("dailyBudget", "totalBudget"):
            value = raw.get(key)
            if isinstance(value, str) and re.fullmatch(r"\d{1,15}(\.\d{1,8})?", value):
                attrs[key] = value
        kind = raw.get("budgetType")
        if isinstance(kind, str) and kind.strip():
            attrs["budgetType"] = kind.strip().lower()
        if isinstance(raw.get("strategy"), str) and raw["strategy"].strip():
            attrs["biddingStrategy"] = raw["strategy"].strip()
        item = display("campaigns", {**raw, "ad_type": raw["type"], "attributes": attrs})
        item["owner"] = "、".join(raw["owners"] or []) or "--"
        item["configAt"] = raw.get("configAt")
        items.append({**item, **measures([raw])})
    for item in [*items, total]:
        for key, share in (("spend", "spend"), ("clicks", "click"), ("impressions", "impression")):
            item[share + "Share"] = ratio(item[key], total[key], 100)
    return {"items": items, "summary": total, "total": row["n"], "facets": row["facets"]}, {
        "source": "campaign_daily_with_item_fallback" if modern else "published_item_daily",
        "coverage": "partial",
        "itemRollup": True,
        "source_tables": [
            "fact_walmart_ad_item_sp_daily",
            "dwd_walmart_ad_item_config_ext",
            "gov_walmart_ad_daily_coverage",
            "dim_lingxing_stores",
            "dim_walmart_listings",
            "dwd_lingxing_sku_product_info_current",
            "biz_walmart_ad_campaign_catalog",
            *(["biz_ads_campaign_config", "mart_ads_campaign_daily"] if modern else []),
        ],
        "currency": "USD",
        "asOf": row["seen"],
        "timezone": "America/Los_Angeles",
        "start": params["start"],
        "end": params["end"],
    }
