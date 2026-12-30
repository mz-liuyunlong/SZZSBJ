"""Offline ownership repair. Preview by default. No enqueue, provider or finance writes."""

import argparse
import json
import os
import time
from datetime import date, timedelta

from sqlalchemy import text

from app.db.session import get_session_factory

from .ad_campaign_data import InvalidReport, rollup, transient
from .ad_store import directory, normalize, resolve
from .ad_store_revisions import PENDING, revise

SCOPE = "source_account_ref='primary' AND advertiser_id=:aid"
DAY = SCOPE + " AND business_date_la=:day"
FACT = "fact_walmart_ad_item_sp_daily"
TOTALS = f"""
 SELECT count(*),sum(ad_spend_amount),sum(attributed_sales_amount),
 sum(attributed_orders),sum(attributed_units),sum(num_ads_clicks),sum(num_ads_shown)
 FROM {FACT} WHERE {DAY}
"""


def target(db, aid, lock=False):
    row = db.execute(
        text(
            """
        SELECT m.store_id,m.mapping_status,m.source_seller_name,m.evidence_json,
        a.store_id AS directory_store
        FROM biz_walmart_ad_account_store_mapping m
        JOIN dim_walmart_advertisers a USING(source_account_ref,advertiser_id)
        WHERE m.source_account_ref='primary' AND m.advertiser_id=:aid
    """
            + (" FOR UPDATE OF m FOR SHARE OF a" if lock else "")
        ),
        dict(aid=aid),
    ).one()
    names, _ = directory(db, "primary")
    evidence = row.evidence_json or {}
    sellers = evidence.get("sellers", [])
    payload = evidence.get("advertiser_payload") or {}
    sid, state = resolve(
        names,
        [row.source_seller_name, *sellers],
        [row.store_id, row.directory_store, payload.get("storeId"), payload.get("store_id")],
    )
    if (
        not normalize(row.source_seller_name)
        or state != "confirmed"
        or row.mapping_status not in {"confirmed", "ambiguous", "unmapped"}
    ):
        raise InvalidReport("no unique seller or protected decision")
    if db.scalar(
        text(f"""
        SELECT EXISTS(SELECT 1 FROM biz_ads_campaign_config WHERE {SCOPE}
           AND store_id<>:store) OR EXISTS(SELECT 1 FROM gov_ads_delivery_coverage
           WHERE {SCOPE} AND provider='lingxing' AND status='published' AND store_id<>:store)
    """),
        dict(aid=aid, store=sid),
    ):
        raise InvalidReport("existing publication belongs to another store")
    return sid, row


def bind(db, aid, expected):
    sid, row = target(db, aid, True)
    if sid != expected:
        raise InvalidReport("target changed")
    p = dict(aid=aid, store=sid)
    if row.mapping_status != "confirmed":
        db.execute(
            text(f"""
            UPDATE biz_walmart_ad_account_store_mapping SET store_id=:store,
            mapping_status='confirmed',confirmed_at=now(),confirmed_by='seller_repair',
            updated_at=now(),evidence_json=coalesce(evidence_json,'{{}}'::jsonb) ||
              jsonb_build_object('repair','unique_walmart_seller','prior_status',mapping_status)
            WHERE {SCOPE}
        """),
            p,
        )
    return db.execute(
        text(f"""
        UPDATE biz_ads_campaign_config SET store_id=:store WHERE {SCOPE} AND store_id IS NULL
    """),
        p,
    ).rowcount


def repair_day(db, aid, day, store, apply=False):
    p = dict(aid=aid, day=day, store=store)
    if apply:
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"),
            dict(k=f"ad-day:primary:{day}"),
        )
        if not db.scalar(
            text("""SELECT 1 FROM biz_walmart_ad_account_store_mapping m
             JOIN dim_walmart_advertisers a USING(source_account_ref,advertiser_id)
             WHERE m.source_account_ref='primary' AND m.advertiser_id=:aid
             AND m.mapping_status='confirmed' AND m.store_id=:store
             AND (a.store_id IS NULL OR a.store_id=m.store_id) FOR SHARE"""),
            p,
        ):
            raise InvalidReport("mapping changed")
    before = db.execute(text(TOTALS), p).one()
    if not apply:
        sid, _ = target(db, aid)
        if sid != store:
            raise InvalidReport("preview target changed")
    # A paid transfer needs an independent financial review. Never guess a SKU
    # for an old charge from today's listing directory.
    changes = db.execute(
        text(
            f"""
        SELECT id,store_id,msku,ad_spend_amount,source_line_hash FROM {FACT}
        WHERE {DAY} AND store_id IS DISTINCT FROM :store
        ORDER BY id
    """
            + (" FOR UPDATE" if apply else "")
        ),
        p,
    ).all()
    if any(r.store_id and r.ad_spend_amount != 0 for r in changes):
        raise InvalidReport("paid or unknown cross-store spend")
    if changes:
        # Reject contradictory source evidence even if an old fallback row cost zero.
        evidence = db.execute(
            text("""
           SELECT DISTINCT payload_json->>'mpSellerName',payload_json->>'storeId',
                           payload_json->>'store_id'
           FROM dwd_walmart_ad_source_observations
           WHERE source_account_ref='primary' AND business_date_la=:day
             AND payload_json->>'advertiserId'=:aid
        """),
            p,
        ).all()
        names, _ = directory(db, "primary")
        for seller, first, second in evidence:
            if resolve(names, [seller], [store, first, second]) != (store, "confirmed"):
                raise InvalidReport("historical seller conflict")
    published = db.scalar(
        text(f"""
        SELECT count(*) FROM gov_walmart_ad_daily_coverage
        WHERE {DAY} AND published_at IS NOT NULL AND currency_code='USD'
        AND ad_type IN ('sp','sb','sv')
    """),
        p,
    )
    stale = db.execute(
        text(f"""SELECT id,dimension,row_count FROM gov_ads_delivery_coverage
         WHERE {DAY} AND provider='lingxing' AND ad_type='SP' AND attribution_days=14
         AND status='published' AND store_id IS NULL
         AND dimension IN ('config','adGroups','keywords','searchTerms','platforms')
    """),
        p,
    ).all()
    result = dict(
        advertiser=aid,
        date=day,
        store=store,
        totals=list(before),
        published_types=published,
        revisions=[str(r.id) for r in stale],
        items=len(changes),
        cross=sum(bool(r.store_id) for r in changes),
        pending_spend=sum(r.ad_spend_amount or 0 for r in changes),
    )
    if not apply:
        return result
    if changes:
        # Keep provider identity, all money, and raw pages intact. Null MSKU prevents
        # reusing an old cross-store SKU in the sales and profit joins.
        result["prior_keys"] = [(r.source_line_hash, r.store_id, r.msku) for r in changes]
        count = db.execute(
            text(f"""
            UPDATE {FACT} SET store_id=:store,msku=NULL,updated_at=now()
            WHERE {DAY} AND store_id IS DISTINCT FROM :store
        """),
            p,
        ).rowcount
        if count != len(changes) or db.execute(text(TOTALS), p).one() != before:
            raise InvalidReport("source reconciliation failed")
    if published:
        rollup(db, day, aid, apply=True)
        missing = db.scalar(
            text(f"""
            WITH expected AS (
             SELECT upper(f.ad_type),f.campaign_id,
             CASE WHEN count(f.ad_spend_amount)=count(*) THEN sum(f.ad_spend_amount) END,
             CASE WHEN count(f.attributed_sales_amount)=count(*)
               THEN sum(f.attributed_sales_amount) END,
             CASE WHEN count(f.attributed_orders)=count(*) THEN sum(f.attributed_orders) END,
             CASE WHEN count(f.attributed_units)=count(*) THEN sum(f.attributed_units) END,
             CASE WHEN count(f.num_ads_clicks)=count(*) THEN sum(f.num_ads_clicks) END,
             CASE WHEN count(f.num_ads_shown)=count(*) THEN sum(f.num_ads_shown) END
             FROM {FACT} f JOIN gov_walmart_ad_daily_coverage g
             USING(source_account_ref,advertiser_id,ad_type,business_date_la)
             WHERE {DAY} AND g.published_at IS NOT NULL AND g.currency_code='USD'
             AND g.ad_type IN ('sp','sb','sv') GROUP BY 1,2
            ), actual AS (
             SELECT c.ad_type,c.campaign_id,m.spend_amount,m.attributed_sales_amount,
                    m.attributed_orders,m.attributed_units,m.clicks,m.impressions
             FROM mart_ads_campaign_daily m JOIN biz_ads_campaign_config c ON m.campaign_ref=c.id
             JOIN gov_walmart_ad_daily_coverage g ON g.source_account_ref=c.source_account_ref
              AND g.business_date_la=m.business_date_la AND g.advertiser_id=c.advertiser_id
              AND upper(g.ad_type)=c.ad_type AND g.published_at IS NOT NULL
              AND g.currency_code='USD' AND g.ad_type IN ('sp','sb','sv')
             WHERE c.source_account_ref='primary' AND c.advertiser_id=:aid
             AND c.store_id=:store AND m.business_date_la=:day AND m.attribution_days=14
             AND m.metric_source='adItems' AND m.currency_code='USD'
            ) SELECT EXISTS(SELECT * FROM expected EXCEPT SELECT * FROM actual)
              OR EXISTS(SELECT * FROM actual EXCEPT SELECT * FROM expected)
        """),
            p,
        )
        if missing:
            raise InvalidReport("mart reconciliation failed")
    for candidate in db.execute(
        text(
            PENDING
            + """
        AND c.advertiser_id=:aid AND c.business_date_la=:day ORDER BY c.dimension
    """
        ),
        p,
    ).all():
        revise(db, candidate)
    return result


def transaction(factory, apply, operation):
    for attempt in range(4):
        try:
            with factory.begin() as db:
                if not apply:
                    db.execute(text("SET TRANSACTION READ ONLY"))
                db.execute(text("SET LOCAL lock_timeout='2s'"))
                db.execute(text("SET LOCAL statement_timeout='60s'"))
                return operation(db)
        except Exception as exc:
            if not transient(exc) or attempt == 3:
                raise
            time.sleep(2**attempt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--advertiser", required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-store")
    args = parser.parse_args()
    aid = args.advertiser
    if not aid.isascii() or not aid.isdecimal() or args.end < args.start:
        parser.error("invalid scope")
    if args.apply and (
        os.getenv("WALMART_AD_BOOTSTRAP_AUTHORIZED") != "true" or not args.expected_store
    ):
        parser.error("explicit authorization and expected store required")
    factory = get_session_factory()
    store, row = transaction(factory, False, lambda db: target(db, aid))
    if args.expected_store and args.expected_store != store:
        parser.error("store mismatch")
    print("ACCOUNT", aid, row.mapping_status, store, flush=True)
    days = [args.start + timedelta(days=i) for i in range((args.end - args.start).days + 1)]
    for apply in [False, True] if args.apply else [False]:
        if apply:
            print(
                "CONFIG_FILLED",
                transaction(factory, True, lambda db: bind(db, aid, store)),
                flush=True,
            )
        for day in days:

            def work(db, d=day, write=apply):
                return repair_day(db, aid, d, store, write)

            print(
                "APPLIED" if apply else "PREVIEW",
                json.dumps(transaction(factory, apply, work), default=str),
                flush=True,
            )
    print("COMPLETE" if args.apply else "PREVIEW_ONLY")


if __name__ == "__main__":
    main()
