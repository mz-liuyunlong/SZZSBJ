"""Offline ownership repair. Preview by default. No enqueue, provider or finance writes."""

import argparse
import json
import os
import time
from datetime import date, timedelta

from sqlalchemy import text

from app.db.session import get_session_factory

from .ad_campaign_data import InvalidReport, rollup, transient
from .ad_store import check_history, directory, normalize, resolve, shared_dates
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
        [row.source_seller_name, payload.get("mpSellerName"), *sellers],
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


def bind(db, aid, expected, days=()):
    sid, row = target(db, aid, True)
    if sid != expected:
        raise InvalidReport("target changed")
    p = dict(aid=aid, store=sid)
    impacted = shared_dates(db, aid)
    if days and set(impacted) - set(days):
        raise InvalidReport("shared campaign outside requested dates")
    for day in impacted:
        check_history(db, aid, day, sid, require=True)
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
    if any(r.ad_spend_amount is None or (r.store_id and r.ad_spend_amount != 0) for r in changes):
        raise InvalidReport("paid or unknown cross-store spend")
    check_history(db, aid, day, store)
    if db.scalar(
        text("""
        WITH items AS (
            SELECT ad_type,count(*) AS n,sum(ad_spend_amount) AS spend,
            bool_and(ad_spend_currency_code='USD' AND
               coalesce(attributed_sales_currency_code,'USD')='USD'
               AND nullif(trim(campaign_id),'') IS NOT NULL) AS valid
            FROM fact_walmart_ad_item_sp_daily
            WHERE source_account_ref='primary' AND advertiser_id=:aid
              AND business_date_la=:day GROUP BY 1
        ), coverage AS (
            SELECT ad_type,row_count,ad_spend_amount,currency_code
            FROM gov_walmart_ad_daily_coverage WHERE source_account_ref='primary'
            AND advertiser_id=:aid AND business_date_la=:day AND published_at IS NOT NULL
        )
        SELECT EXISTS(SELECT FROM items i FULL JOIN coverage g USING(ad_type)
          WHERE g.currency_code IS DISTINCT FROM 'USD' OR i.valid IS FALSE
          OR g.row_count IS DISTINCT FROM coalesce(i.n,0)
          OR g.ad_spend_amount IS DISTINCT FROM coalesce(i.spend,0))
    """),
        p,
    ):
        raise InvalidReport("scope, currency, count or spend mismatch")
    pending = db.scalar(
        text(f"""
        SELECT coalesce(sum(ad_spend_amount),0) FROM {FACT}
        WHERE {DAY} AND (store_id IS DISTINCT FROM :store OR nullif(btrim(msku),'') IS NULL)
    """),
        p,
    )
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
    if db.scalar(
        text(f"""
       SELECT EXISTS(SELECT FROM gov_ads_delivery_coverage c WHERE {DAY}
        AND provider='lingxing' AND status='published' AND ad_type='SP'
        AND attribution_days=14 AND dimension IN ('adGroups','keywords','searchTerms','platforms')
        AND (row_count<>expected_rows OR pages<>expected_pages OR row_count<>(
          SELECT count(*) FROM fact_ads_delivery_daily f WHERE
          (c.source_account_ref,c.advertiser_id,c.provider,c.ad_type,c.business_date_la,
           c.dimension,c.run_id,c.attribution_days,c.store_id) IS NOT DISTINCT FROM
          (f.source_account_ref,f.advertiser_id,f.provider,f.ad_type,f.business_date_la,
           f.dimension,f.run_id,f.attribution_days,f.store_id))))
    """),
        p,
    ):
        raise InvalidReport("incomplete delivery publication")
    result = dict(
        advertiser=aid,
        date=day,
        store=store,
        totals=list(before),
        sources=[
            tuple(r)
            for r in db.execute(
                text(f"""
          SELECT ad_type,run_id,published_at,md5(pages::text)
          FROM gov_walmart_ad_daily_coverage WHERE {DAY}
          AND published_at IS NOT NULL ORDER BY ad_type
        """),
                p,
            )
        ],
        published_types=published,
        revisions=sorted(str(r.id) for r in stale),
        keys=sorted((r.source_line_hash, r.store_id, r.msku) for r in changes),
        items=len(changes),
        cross=sum(bool(r.store_id) for r in changes),
        pending_spend=pending,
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
                    db.execute(
                        text(
                            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                            if not db.connection().in_nested_transaction()
                            else "SET TRANSACTION READ ONLY"
                        )
                    )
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
    parser.add_argument("--expected-plan", help="SHA256 printed by read-only preview")
    parser.add_argument(
        "--bind-account",
        action="store_true",
        help="include the global mapping and unowned configuration rows",
    )
    args = parser.parse_args()
    aid = args.advertiser
    if not aid.isascii() or not aid.isdecimal() or args.end < args.start:
        parser.error("invalid scope")
    if args.apply and (
        os.getenv("WALMART_AD_BOOTSTRAP_AUTHORIZED") != "true" or not args.expected_store
    ):
        parser.error("explicit authorization and expected store required")
    factory = get_session_factory()
    days = [args.start + timedelta(days=i) for i in range((args.end - args.start).days + 1)]

    def plan(db, lock=False):
        store, row = target(db, aid, lock)
        if args.expected_store and args.expected_store != store:
            raise InvalidReport("store mismatch")
        impacted = shared_dates(db, aid)
        if set(impacted) - set(days):
            raise InvalidReport("shared campaign outside requested dates")
        configs = db.scalars(
            text(f"""
            SELECT id FROM biz_ads_campaign_config WHERE {SCOPE}
            AND store_id IS NULL ORDER BY id
        """),
            dict(aid=aid),
        ).all()
        prior = dict(
            status=row.mapping_status,
            store=row.store_id,
            seller=row.source_seller_name,
            directory=row.directory_store,
        )
        return dict(
            store=store,
            prior=prior,
            dates=impacted,
            configs=configs,
            days=[repair_day(db, aid, d, store) for d in days],
        )

    import hashlib

    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()

    preview = transaction(factory, False, plan)
    stamp = digest(preview)
    print(
        "GLOBAL_ACCOUNT",
        aid,
        preview["store"],
        "CONFIGS",
        len(preview["configs"]),
        "REFERENCED_DATES",
        preview["dates"],
        "PLAN",
        stamp,
        flush=True,
    )
    for entry in preview["days"]:
        print("PREVIEW", json.dumps({k: v for k, v in entry.items() if k != "keys"}, default=str))
    if not args.apply:
        print("PREVIEW_ONLY")
        return
    if args.expected_plan != stamp:
        parser.error("preview required or plan changed")
    if (preview["prior"]["status"] != "confirmed" or preview["configs"]) and not args.bind_account:
        parser.error("global account binding requires explicit --bind-account")

    def execute(db):
        if not db.connection().in_nested_transaction():
            db.execute(text("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE"))
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('ads:sp:'||:aid,0))"), dict(aid=aid)
        )
        if digest(plan(db, True)) != stamp:
            raise InvalidReport("repair plan changed")
        store = preview["store"]
        bind(db, aid, store, days)
        results = [repair_day(db, aid, d, store, True) for d in days]
        db.execute(
            text("""
           INSERT INTO gov_ads_reconciliation(source_account_ref,purpose,scope_key,details)
           VALUES('primary','repair',:stamp,cast(:receipt AS jsonb))
           ON CONFLICT DO NOTHING
        """),
            dict(stamp=stamp, receipt=json.dumps(dict(before=preview, after=results), default=str)),
        )
        return results

    for result in transaction(factory, True, execute):
        print("APPLIED", result["date"], result["items"])
    print("COMPLETE")


if __name__ == "__main__":
    main()
