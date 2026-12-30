"""SP configuration snapshots and published item-report rollups (0159)."""

import hashlib
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.integrations.lingxing.security import canonical_json, redact_json

KEY = "walmartCampaignSpList"
HANDLER = "lingxing.walmart_campaign_sp.v1"
PATH = "/basicOpen/multiplatform/ads/queryCampaignSpList"
SOURCE = "primary"
POLICY = "lingxing-data-pages-walmart-campaign-sp-list-v1"
SIZE = 50


MAX_ATTEMPTS = 20
RETRY_SECONDS = 30


class DayBusy(Exception):
    """Another publisher owns this business date."""


class InvalidReport(Exception):
    pass


def read_pages(fetch, aid, day, size=SIZE, limit=200):
    campaigns = {}
    pages = []
    total = None
    for n in range(1, limit + 1):
        body = dict(
            advertiserIds=[int(aid)],
            campaignType=["sponsoredProducts-manual", "sponsoredProducts-auto"],
            startDate=day.isoformat(),
            endDate=day.isoformat(),
            pageNum=n,
            pageSize=size,
            paging=True,
            day=14,
            operationSourceType="gateway",
        )
        payload = fetch(body)
        if str(payload.get("code")) not in ("0", "200"):
            raise InvalidReport("provider error")
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("list"), list):
            raise InvalidReport("invalid page")
        count = str(data.get("total"))
        if not count.isdecimal() or (total is not None and int(count) != total):
            raise InvalidReport("missing or changed total")
        total = int(count)
        rows = data["list"]
        if len(rows) > size or len(rows) != min(size, total - len(campaigns)):
            raise InvalidReport("truncated page")
        pages.append(payload)
        for row in rows:
            cid = str(row.get("campaignId") or "")
            if (
                not cid.isdecimal()
                or len(cid) > 128
                or str(row.get("advertiserId")) != aid
                or cid in campaigns
            ):
                raise InvalidReport("scope or duplicate")
            if any(row.get(k) not in (None, "", "USD") for k in ("currency", "currencyCode")):
                raise InvalidReport("unexpected currency")
            if row.get("campaignType") not in (
                "SP",
                "sp",
                None,
                "sponsoredProducts",
                "sponsoredProducts-auto",
                "sponsoredProducts-manual",
            ):
                raise InvalidReport("unexpected campaign type")
            if not all(
                k in row
                for k in (
                    "startDate",
                    "endDate",
                    "budgetType",
                    "dailyBudget",
                    "totalBudget",
                    "biddingStrategy",
                )
            ):
                raise InvalidReport("missing config keys")
            for field in ("startDate", "endDate"):
                if row[field] not in ("", None):
                    date.fromisoformat(str(row[field])[:10])
            for field in ("dailyBudget", "totalBudget"):
                if row[field] not in (None, ""):
                    amount = Decimal(str(row[field]))
                    if not amount.is_finite() or amount < 0:
                        raise InvalidReport("invalid budget")
            if row["biddingStrategy"] is not None and not isinstance(row["biddingStrategy"], dict):
                raise InvalidReport("invalid strategy")
            campaigns[cid] = (n - 1, row)
        if len(campaigns) == total:
            return pages, campaigns
    raise InvalidReport("page limit")


def publish(db, aid, day, seen, pages, campaigns):
    if not pages:
        raise InvalidReport("empty campaign response")
    if not campaigns and db.scalar(
        text("""
        SELECT EXISTS(SELECT FROM biz_ads_campaign_config WHERE source_account_ref='primary'
        AND advertiser_id=:aid AND ad_type='SP' AND config_source='queryCampaignSpList')
    """),
        dict(aid=aid),
    ):
        raise InvalidReport("unexpected empty campaign snapshot")
    db.execute(text("SET LOCAL lock_timeout='2s'"))
    db.execute(text("SET LOCAL statement_timeout='20s'"))
    policy = db.execute(
        text("""
       SELECT id FROM gov_raw_retention_policies WHERE policy_key=:key AND is_active
        AND provider='lingxing' AND interface_key='walmartCampaignSpList'
    """),
        {"key": POLICY},
    ).scalar_one()
    ids = []
    for n, page in enumerate(pages, 1):
        raw = canonical_json(
            {
                "source": SOURCE,
                "interface": "queryCampaignSpList",
                "advertiser": aid,
                "day": day.isoformat(),
                "page": n,
                "response": redact_json(page),
            }
        )
        encoded = raw.encode()
        ids.append(
            db.execute(
                text("""
          INSERT INTO ods_api_raw_blobs (id,response_hash,payload_json,payload_bytes,
              content_type,storage_mode,retention_policy_id,received_at,created_at)
          VALUES (:id,:hash,cast(:raw AS jsonb),:size,'application/json','database',
                  :policy,:ts,now())
          ON CONFLICT (response_hash) DO UPDATE SET received_at=greatest(
            ods_api_raw_blobs.received_at,excluded.received_at)
          WHERE ods_api_raw_blobs.retention_policy_id=:policy
            AND ods_api_raw_blobs.payload_json IS NOT NULL
          RETURNING id
        """),
                dict(
                    id=uuid4(),
                    hash=hashlib.sha256(encoded).hexdigest(),
                    size=len(encoded),
                    policy=policy,
                    ts=seen,
                    raw=raw,
                ),
            ).scalar_one()
        )
    run = uuid4()
    params = dict(
        source=SOURCE, aid=aid, day=day, ts=seen, run=run, count=len(campaigns), pages=len(pages)
    )
    # Serialize publication, not the outbound HTTP calls.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('ads:sp:'||:aid,0))"), params)
    store = db.execute(
        text("""
        SELECT m.store_id FROM biz_walmart_ad_account_store_mapping m
        JOIN dim_walmart_advertisers a USING(source_account_ref,advertiser_id)
        WHERE m.source_account_ref=:source AND m.advertiser_id=:aid
        AND m.mapping_status='confirmed' AND (a.store_id IS NULL OR a.store_id=m.store_id)
    """),
        params,
    ).scalar_one_or_none()
    from .ad_store import check_history, check_shared

    if store:
        check_history(db, aid, day, store)
        check_shared(db, aid, store)
    previous = {
        record.campaign_id: record
        for record in db.execute(
            text("""
            SELECT campaign_id,budget_type,daily_budget,total_budget,start_date_la,end_date_la,
                   bidding_strategy,target_roas,settings->'sp_config' AS prior_config,rollover,
                   is_apply_time,targeting_type
            FROM biz_ads_campaign_config
            WHERE source_account_ref=:source AND advertiser_id=:aid AND ad_type='SP'
              AND currency_code='USD' AND config_source='queryCampaignSpList'
              AND campaign_id = ANY(cast(:ids AS text[]))
            ORDER BY campaign_id FOR UPDATE
            """),
            {**params, "ids": list(campaigns)},
        )
    }
    values = []
    for cid, (index, row) in campaigns.items():
        strategy = row.get("biddingStrategy") or {}
        config = {
            k: row.get(k)
            for k in (
                "campaignName",
                "campaignStatus",
                "targetingType",
                "startDate",
                "endDate",
                "budgetType",
                "dailyBudget",
                "totalBudget",
                "biddingStrategy",
                "isApplyTime",
                "rollover",
            )
        }
        if not all(str(config[k] or "").strip() for k in ("campaignName", "campaignStatus")):
            raise InvalidReport("missing campaign identity")
        # Keep the raw response unchanged. Only carry forward compatible limits.
        old = previous.get(cid)
        old_type, daily, total = old[1:4] if old else (None, None, None)
        kind = str(config["budgetType"] or "").strip().lower()
        partial = not kind
        prior_config = (old.prior_config or {}) if old else {}
        if not config["startDate"]:
            partial = True
            if old and old.start_date_la:
                config["startDate"] = old.start_date_la.isoformat()
        if not str(strategy.get("strategy") or "").strip():
            partial = True
            strategy = dict(prior_config.get("biddingStrategy") or {})
            if old and old.bidding_strategy:
                strategy["strategy"] = old.bidding_strategy
        if old and strategy.get("strategy") == old.bidding_strategy:
            if "troas" not in strategy and old.target_roas is not None:
                strategy["troas"] = str(old.target_roas)
                partial = True
            strategy = {**(prior_config.get("biddingStrategy") or {}), **strategy}
        config["biddingStrategy"] = strategy
        for key in ("rollover", "isApplyTime", "targetingType"):
            if config[key] in (None, "") and prior_config.get(key) not in (None, ""):
                config[key] = prior_config[key]
                partial = True
        for key in (
            "bidMultipliers",
            "placementMultipliers",
            "platformMultipliers",
            "campaignPlacements",
            "timeSettings",
            "placements",
        ):
            if key in row and row[key] is not None:
                config[key] = row[key]
            elif key in prior_config:
                config[key] = prior_config[key]
                partial = True
        if not kind:
            kind = old_type or ""
        config["budgetType"] = kind or None
        for field, prior, modes in (
            ("dailyBudget", daily, {"daily", "both"}),
            ("totalBudget", total, {"total", "lifetime", "both"}),
        ):
            if config[field] in ("", None) and (
                kind in modes
                or (
                    prior is not None
                    and kind == old_type
                    and kind not in {"daily", "total", "lifetime"}
                )
            ):
                partial = True
                if prior is not None and (old_type == kind or old_type in modes):
                    config[field] = format(prior, "f")
        # A complete snapshot can explicitly remove a deadline. A partial
        # response with no deadline cannot distinguish removal from omission.
        if partial and not config["endDate"] and old and old.end_date_la:
            config["endDate"] = old.end_date_la.isoformat()
        values.append(
            dict(
                cid=cid,
                blob=str(ids[index]),
                data=config,
                digest=hashlib.sha256(canonical_json(config).encode()).hexdigest(),
                quality="partial" if partial else "observed",
                strategy=strategy.get("strategy"),
                troas=strategy.get("troas"),
            )
        )
    for i in range(0, len(values), 500):
        batch = values[i : i + 500]
        result = db.execute(
            text("""
          INSERT INTO biz_ads_campaign_config AS old
           (source_account_ref,advertiser_id,ad_type,campaign_id,store_id,campaign_name,
            campaign_status,targeting_type,start_date_la,end_date_la,budget_type,daily_budget,
            total_budget,currency_code,bidding_strategy,target_roas,rollover,is_apply_time,
            settings,config_source,observed_at,config_hash,config_quality,source_blob_id,
            last_complete_run_id)
          SELECT :source,:aid,'SP',cid,:store,data->>'campaignName',data->>'campaignStatus',
            data->>'targetingType',nullif(left(data->>'startDate',10),'')::date,
            nullif(left(data->>'endDate',10),'')::date,lower(data->>'budgetType'),
            nullif(data->>'dailyBudget','')::numeric,nullif(data->>'totalBudget','')::numeric,
            'USD',strategy,nullif(troas,'')::numeric,(data->>'rollover')::boolean,
            (data->>'isApplyTime')::boolean,jsonb_build_object('sp_day',cast(:day AS date),
            'sp_config',data),'queryCampaignSpList',:ts,digest,quality,blob,:run
          FROM jsonb_to_recordset(cast(:batch AS jsonb)) x(cid text,blob uuid,data jsonb,
               digest text,quality text,strategy text,troas text)
          ORDER BY cid
          ON CONFLICT(source_account_ref,advertiser_id,ad_type,campaign_id) DO UPDATE SET
           store_id=coalesce(old.store_id,excluded.store_id),
           campaign_name=excluded.campaign_name,campaign_status=excluded.campaign_status,
           targeting_type=excluded.targeting_type,start_date_la=excluded.start_date_la,
           end_date_la=excluded.end_date_la,budget_type=excluded.budget_type,
           daily_budget=excluded.daily_budget,total_budget=excluded.total_budget,
           bidding_strategy=excluded.bidding_strategy,target_roas=excluded.target_roas,
           rollover=excluded.rollover,is_apply_time=excluded.is_apply_time,
           settings=old.settings||excluded.settings,config_source=excluded.config_source,
           observed_at=excluded.observed_at,config_hash=excluded.config_hash,
           config_quality=excluded.config_quality,source_blob_id=excluded.source_blob_id,
           last_complete_run_id=excluded.last_complete_run_id,missing_since=NULL
          WHERE old.currency_code='USD'
            AND (old.store_id IS NULL OR old.store_id=excluded.store_id)
            AND (old.config_source='item_daily' OR
                (old.config_source='queryCampaignSpList' AND old.observed_at<=excluded.observed_at
                 AND coalesce(old.settings->>'sp_day','')<=excluded.settings->>'sp_day'))
          RETURNING campaign_id
        """),
            {**params, "batch": canonical_json(batch), "store": store},
        ).all()
        if len(result) != len(batch):
            raise InvalidReport("conflicting source, store or newer snapshot")
    db.execute(
        text("""
      UPDATE gov_ads_delivery_coverage SET status='superseded'
      WHERE source_account_ref=:source AND advertiser_id=:aid AND ad_type='SP'
       AND provider='lingxing' AND business_date_la=:day AND dimension='config'
       AND attribution_days=14 AND status='published'
    """),
        params,
    )
    db.execute(
        text("""
      INSERT INTO gov_ads_delivery_coverage
        (source_account_ref,advertiser_id,store_id,ad_type,business_date_la,dimension,
        observed_at,run_id,row_count,expected_rows,pages,expected_pages,status,published_at)
      VALUES (:source,:aid,:store,'SP',:day,'config',:ts,:run,:count,:count,:pages,:pages,
              'published',now())
    """),
        {**params, "store": store},
    )
    from .ad_delivery_history import link_groups

    link_groups(db, aid)


# Materialize one LA business day per transaction. Never call Lingxing for history.
METRICS = """
 CASE WHEN count(ad_spend_amount)=count(*) THEN sum(ad_spend_amount) END AS spend,
 CASE WHEN count(attributed_sales_amount)=count(*) THEN sum(attributed_sales_amount) END AS sales,
 CASE WHEN count(attributed_orders)=count(*) THEN sum(attributed_orders) END AS orders,
 CASE WHEN count(attributed_units)=count(*) THEN sum(attributed_units) END AS units,
 CASE WHEN count(num_ads_clicks)=count(*) THEN sum(num_ads_clicks) END AS clicks,
 CASE WHEN count(num_ads_shown)=count(*) THEN sum(num_ads_shown) END AS impressions
"""

DAY_SQL = f"""
WITH published AS MATERIALIZED (
 SELECT g.*,m.store_id AS mapped_store,
   (nullif(btrim(m.store_id),'') IS NOT NULL
    AND (g.pages#>>'{{0,store_conflict}}') IS DISTINCT FROM 'true' AND NOT EXISTS (
      SELECT 1 FROM dim_walmart_advertisers a
      WHERE a.source_account_ref=g.source_account_ref AND a.advertiser_id=g.advertiser_id
        AND nullif(btrim(a.store_id),'') IS NOT NULL AND a.store_id<>m.store_id
   )) AS can_infer
 FROM gov_walmart_ad_daily_coverage g
 LEFT JOIN biz_walmart_ad_account_store_mapping m
  ON m.source_account_ref=g.source_account_ref AND m.advertiser_id=g.advertiser_id
  AND m.mapping_status='confirmed'
 WHERE g.source_account_ref=:source AND g.business_date_la=:day AND g.published_at IS NOT NULL
  AND g.currency_code='USD' AND g.ad_type IN ('sp','sb','sv')
  AND (cast(:aid AS text) IS NULL OR g.advertiser_id=:aid)
), items AS (
 SELECT f.*,g.run_id,g.mapped_store,g.can_infer,g.row_count,g.ad_spend_amount AS expected_spend,
        c.campaign_name,c.campaign_status_raw,c.campaign_and_targeting_type,c.source_observed_at
 FROM published g JOIN fact_walmart_ad_item_sp_daily f
 USING(source_account_ref,advertiser_id,business_date_la,ad_type)
 LEFT JOIN dwd_walmart_ad_item_config_ext c
 USING(source_account_ref,advertiser_id,campaign_id,ad_group_id,ad_item_id,item_id)
 WHERE f.business_date_la=:day AND f.source_account_ref=:source
)
SELECT source_account_ref,advertiser_id,upper(ad_type) AS kind,campaign_id,run_id,
 mapped_store AS store_id,row_count,expected_spend,count(*) AS lines,max(synced_at) AS seen,
 bool_and(coalesce(ad_spend_currency_code='USD',false)
   AND coalesce(attributed_sales_currency_code,'USD')='USD'
   -- Only the campaign inherits the confirmed mapping. Keep item links as observed.
   AND (mapped_store IS NULL OR (can_infer AND
        (store_id=mapped_store OR nullif(btrim(store_id),'') IS NULL)))
   AND coalesce(btrim(campaign_id)<>'',false)) AS valid,
 (array_agg(campaign_name ORDER BY source_observed_at DESC NULLS LAST,item_id))[1] AS name,
 (array_agg(campaign_status_raw ORDER BY source_observed_at DESC NULLS LAST,item_id))[1] AS status,
 (array_agg(campaign_and_targeting_type ORDER BY
             source_observed_at DESC NULLS LAST,item_id))[1] AS target,
 jsonb_agg(DISTINCT jsonb_build_object('store',store_id,'item',item_id)) AS links,
 {METRICS}
FROM items GROUP BY 1,2,3,4,5,6,7,8
"""

SEED_SQL = """
INSERT INTO biz_ads_campaign_config AS old
 (source_account_ref,advertiser_id,ad_type,campaign_id,store_id,campaign_name,campaign_status,
 targeting_type,currency_code,settings,config_source,observed_at,config_hash,config_quality)
SELECT source_account_ref,advertiser_id,kind,campaign_id,store_id,coalesce(name,campaign_id),
 coalesce(status,'unknown'),target,'USD',jsonb_build_object('item_day',cast(:day AS date),
 'item_links',links),'item_daily',seen,
 md5(jsonb_build_array(name,status,target)::text),'item_only'
FROM pg_temp.ads_day ORDER BY advertiser_id,kind,campaign_id
ON CONFLICT(source_account_ref,advertiser_id,ad_type,campaign_id) DO UPDATE SET
 store_id=coalesce(old.store_id,excluded.store_id),
 settings=old.settings || excluded.settings,
 campaign_name=CASE WHEN old.config_source='item_daily' THEN excluded.campaign_name
                    ELSE old.campaign_name END,
 campaign_status=CASE WHEN old.config_source='item_daily' THEN excluded.campaign_status
                      ELSE old.campaign_status END,
 targeting_type=CASE WHEN old.config_source='item_daily' THEN excluded.targeting_type
                     ELSE old.targeting_type END,
 config_hash=CASE WHEN old.config_source='item_daily' THEN excluded.config_hash
                   ELSE old.config_hash END,
 observed_at=CASE WHEN old.config_source='item_daily' THEN excluded.observed_at
                  ELSE old.observed_at END
WHERE coalesce(old.settings->>'item_day','')<=excluded.settings->>'item_day'
 AND (old.settings || excluded.settings IS DISTINCT FROM old.settings
      OR old.store_id IS DISTINCT FROM excluded.store_id OR
      (old.config_source='item_daily' AND old.config_hash<>excluded.config_hash))
"""

MART_SQL = """
INSERT INTO mart_ads_campaign_daily AS old
 (source_account_ref,campaign_ref,business_date_la,attribution_days,currency_code,
 spend_amount,attributed_sales_amount,attributed_orders,attributed_units,clicks,impressions,
 metric_source,published_at,run_id)
SELECT d.source_account_ref,c.id,:day,14,'USD',spend,sales,orders,units,clicks,impressions,
 'adItems',now(),run_id
FROM pg_temp.ads_day d JOIN biz_ads_campaign_config c
 USING(source_account_ref,advertiser_id,campaign_id)
WHERE c.ad_type=d.kind AND c.store_id IS NOT DISTINCT FROM d.store_id AND c.currency_code='USD'
ON CONFLICT(source_account_ref,campaign_ref,business_date_la,attribution_days,currency_code)
DO UPDATE SET metric_source=excluded.metric_source,spend_amount=excluded.spend_amount,
 attributed_sales_amount=excluded.attributed_sales_amount,attributed_orders=excluded.attributed_orders,
 attributed_units=excluded.attributed_units,clicks=excluded.clicks,impressions=excluded.impressions,
 run_id=excluded.run_id,published_at=excluded.published_at,revision=old.revision+1
WHERE old.metric_source IN ('adItems','adItemsWithdrawn') AND
 (old.metric_source,old.run_id,old.spend_amount,old.attributed_sales_amount,old.attributed_orders,
 old.attributed_units,old.clicks,old.impressions) IS DISTINCT FROM
 (excluded.metric_source,excluded.run_id,excluded.spend_amount,excluded.attributed_sales_amount,excluded.attributed_orders,
 excluded.attributed_units,excluded.clicks,excluded.impressions)
"""


# Only a validated, published slice may retire its own missing activities.
WITHDRAW_SQL = """
UPDATE mart_ads_campaign_daily m SET metric_source='adItemsWithdrawn',
 spend_amount=0,attributed_sales_amount=NULL,attributed_orders=NULL,attributed_units=NULL,
 clicks=NULL,impressions=NULL,revision=m.revision+1,published_at=now(),run_id=g.run_id
FROM biz_ads_campaign_config c JOIN gov_walmart_ad_daily_coverage g
 ON g.source_account_ref=c.source_account_ref AND g.advertiser_id=c.advertiser_id
 AND upper(g.ad_type)=c.ad_type AND g.currency_code=c.currency_code
WHERE m.source_account_ref=:source AND m.campaign_ref=c.id
 AND m.source_account_ref=c.source_account_ref AND m.business_date_la=:day
 AND g.business_date_la=:day AND g.published_at IS NOT NULL AND g.currency_code='USD'
 AND g.ad_type IN ('sp','sv','sb') AND (cast(:aid AS text) IS NULL OR g.advertiser_id=:aid)
 AND m.attribution_days=14 AND m.currency_code='USD' AND m.metric_source='adItems'
 AND NOT EXISTS (SELECT 1 FROM pg_temp.ads_day d
  WHERE d.advertiser_id=c.advertiser_id AND d.kind=c.ad_type AND d.campaign_id=c.campaign_id)
"""


def rollup(db, day, aid=None, apply=False):
    p = dict(source=SOURCE, day=day, aid=aid, lock_key=f"ad-day:{SOURCE}:{day}")
    db.execute(text("SET LOCAL statement_timeout='90s'"))
    db.execute(text("SET LOCAL lock_timeout='3s'"))
    db.execute(text("SET LOCAL jit=off"))
    from .ad_store import validate_day

    if not apply:
        validate_day(db, day, aid)
        return db.execute(
            text("SELECT count(*),sum(lines),sum(spend) FROM (" + DAY_SQL + ") preview"), p
        ).one()
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:lock_key,0))"), p):
        raise DayBusy
    db.execute(
        text("""
        SELECT 1 FROM gov_walmart_ad_daily_coverage WHERE source_account_ref=:source
        AND business_date_la=:day AND (cast(:aid AS text) IS NULL OR advertiser_id=:aid)
        FOR SHARE
    """),
        p,
    )
    validate_day(db, day, aid)
    db.execute(text("CREATE TEMP TABLE ads_day ON COMMIT DROP AS " + DAY_SQL), p)
    invalid = db.scalar(
        text("""
      SELECT EXISTS (SELECT 1 FROM pg_temp.ads_day
        WHERE NOT valid OR orders<>trunc(orders) OR units<>trunc(units)
          OR num_nonnulls(spend,sales,orders,units,clicks,impressions)=0)
      OR EXISTS (
        SELECT 1 FROM gov_walmart_ad_daily_coverage g
        LEFT JOIN (SELECT advertiser_id,kind,run_id,sum(lines) n,sum(spend) amount
                   FROM pg_temp.ads_day GROUP BY 1,2,3) d
         ON d.advertiser_id=g.advertiser_id AND d.kind=upper(g.ad_type) AND d.run_id=g.run_id
        WHERE g.source_account_ref=:source AND g.business_date_la=:day
          AND g.published_at IS NOT NULL AND g.currency_code='USD'
          AND (cast(:aid AS text) IS NULL OR g.advertiser_id=:aid)
          AND (g.row_count<>coalesce(d.n,0) OR g.ad_spend_amount<>coalesce(d.amount,0)))
    """),
        p,
    )
    if invalid:
        raise InvalidReport("scope, currency, count or spend mismatch")
    from .ad_store import check_shared

    for advertiser, sid in db.execute(
        text("""
        SELECT DISTINCT d.advertiser_id,d.store_id FROM pg_temp.ads_day d
        JOIN biz_ads_campaign_config c USING(source_account_ref,advertiser_id,campaign_id)
        WHERE c.store_id IS NULL AND d.store_id IS NOT NULL
    """)
    ):
        check_shared(db, advertiser, sid)
    # Ownership is independent of the most recent item_day. Replaying an older
    # day may fill a missing store, never replace newer settings or move an account.
    db.execute(
        text("""
        UPDATE biz_ads_campaign_config c SET store_id=d.store_id
        FROM pg_temp.ads_day d WHERE c.source_account_ref=d.source_account_ref
        AND c.advertiser_id=d.advertiser_id AND c.ad_type=d.kind
        AND c.campaign_id=d.campaign_id AND c.store_id IS NULL AND d.store_id IS NOT NULL
    """),
        p,
    )
    db.execute(text(SEED_SQL), p)
    if db.scalar(
        text("""
      SELECT EXISTS(SELECT 1 FROM pg_temp.ads_day d JOIN biz_ads_campaign_config c
       USING(source_account_ref,advertiser_id,campaign_id)
       WHERE c.ad_type=d.kind AND (c.store_id IS DISTINCT FROM d.store_id
             OR c.currency_code<>'USD'))
    """)
    ):
        raise InvalidReport("campaign scope mismatch")
    db.execute(text(MART_SQL), p)
    db.execute(text(WITHDRAW_SQL), p)
    # Verify the complete slice before commit; never silently accept a competing source.
    if db.scalar(
        text("""
      SELECT EXISTS(SELECT 1 FROM pg_temp.ads_day d JOIN biz_ads_campaign_config c
        ON c.source_account_ref=d.source_account_ref AND c.advertiser_id=d.advertiser_id
        AND c.campaign_id=d.campaign_id AND c.ad_type=d.kind
        LEFT JOIN mart_ads_campaign_daily m ON m.source_account_ref=c.source_account_ref
          AND m.campaign_ref=c.id AND m.business_date_la=:day AND m.attribution_days=14
          AND m.currency_code='USD' AND m.metric_source='adItems' AND m.run_id=d.run_id
        WHERE m.id IS NULL)
    """),
        p,
    ):
        raise InvalidReport("incomplete or competing summary")
    result = db.execute(text("SELECT count(*),sum(lines),sum(spend) FROM pg_temp.ads_day")).one()
    db.execute(text("DROP TABLE pg_temp.ads_day"))
    return result


def transient(exc):
    if isinstance(exc, DayBusy):
        return True
    return isinstance(exc, DBAPIError) and (
        getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    ) in {"55P03", "40P01", "40001"}
