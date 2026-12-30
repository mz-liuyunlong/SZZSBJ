"""Correct ownership by publishing a new slice. Never modify historical delivery rows."""

from uuid import uuid4

from sqlalchemy import text

from app.modules.ads_foundation.schema_0158 import metadata

from .ad_campaign_data import InvalidReport
from .ad_store import check_history

# Only our five publication dimensions. No transfer of a non-null store.
PENDING_QUERY = """
SELECT c.id,c.run_id,c.dimension,c.advertiser_id,c.business_date_la,c.row_count,m.store_id
FROM gov_ads_delivery_coverage c
JOIN biz_walmart_ad_account_store_mapping m USING(source_account_ref,advertiser_id)
JOIN dim_walmart_advertisers a USING(source_account_ref,advertiser_id)
{journal}
WHERE {ready} c.source_account_ref='primary' AND c.provider='lingxing' AND c.ad_type='SP'
AND c.dimension IN ('config','adGroups','keywords','searchTerms','platforms')
AND c.attribution_days=14 AND c.status='published' AND c.store_id IS NULL
AND m.mapping_status='confirmed' AND nullif(trim(m.store_id),'') IS NOT NULL
AND (a.store_id IS NULL OR a.store_id=m.store_id)
"""


PENDING = PENDING_QUERY.format(journal="", ready="")
READY = PENDING_QUERY.format(
    journal="""
    LEFT JOIN gov_ads_reconciliation j ON j.source_account_ref=c.source_account_ref
     AND j.purpose='revision' AND j.scope_key=c.id::text
""",
    ready="(j.retry_at IS NULL OR j.retry_at<=now()) AND ",
)


def revise(db, candidate):
    kind, aid = candidate.dimension, candidate.advertiser_id
    key = f"ads:sp:{aid}" if kind == "config" else f"ads:delivery:{kind}:{aid}"
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"), dict(k=key))
    old = db.execute(
        text(PENDING + " AND c.id=:id FOR UPDATE OF c FOR SHARE OF m,a"), dict(id=candidate.id)
    ).one_or_none()
    if not old:
        return False
    if old.store_id != candidate.store_id:
        raise InvalidReport("mapping changed")
    check_history(db, aid, old.business_date_la, old.store_id)
    args = dict(id=old.id, store=old.store_id, new=uuid4(), aid=aid, prior=old.run_id)
    db.execute(
        text("""
        INSERT INTO gov_ads_delivery_coverage
        (source_account_ref,provider,advertiser_id,ad_type,business_date_la,dimension,
         attribution_days,observed_at,store_id,run_id,row_count,expected_rows,pages,
         expected_pages,maturity)
        SELECT source_account_ref,provider,advertiser_id,ad_type,business_date_la,dimension,
         attribution_days,observed_at,:store,:new,row_count,expected_rows,pages,
         expected_pages,maturity FROM gov_ads_delivery_coverage WHERE id=:id
    """),
        args,
    )
    if kind == "config":
        from .ad_store import check_shared

        check_shared(db, aid, old.store_id)
        # Only relink live rows owned by this snapshot. Later configurations win.
        configs = db.scalars(
            text("""
            SELECT store_id FROM biz_ads_campaign_config
            WHERE source_account_ref='primary' AND advertiser_id=:aid
            AND ad_type='SP' AND last_complete_run_id=:prior FOR UPDATE
        """),
            args,
        ).all()
        if any(s is not None and s != old.store_id for s in configs):
            raise InvalidReport("config ownership conflict")
        changed = db.execute(
            text("""
            UPDATE biz_ads_campaign_config SET store_id=:store,last_complete_run_id=:new
            WHERE source_account_ref='primary' AND advertiser_id=:aid
            AND ad_type='SP' AND last_complete_run_id=:prior
            AND (store_id IS NULL OR store_id=:store)
        """),
            args,
        )
        if changed.rowcount != len(configs):
            raise InvalidReport("config ownership copy mismatch")
    else:
        cols = [
            c.name
            for c in metadata.tables["fact_ads_delivery_daily"].columns
            if c.name not in {"id", "created_at", "store_id", "run_id"}
        ]
        names = ",".join(cols)
        selected = ",".join("f." + k for k in cols)
        copied = db.execute(
            text(f"""
           INSERT INTO fact_ads_delivery_daily ({names},store_id,run_id)
           SELECT {selected},:store,:new FROM fact_ads_delivery_daily f
           JOIN gov_ads_delivery_coverage c USING(source_account_ref,provider,advertiser_id,
             ad_type,business_date_la,dimension,attribution_days,run_id)
           WHERE c.id=:id AND f.store_id IS NULL
        """),
            args,
        )
        if copied.rowcount != old.row_count:
            raise InvalidReport("ownership copy mismatch")
    db.execute(text("UPDATE gov_ads_delivery_coverage SET status='superseded' WHERE id=:id"), args)
    published = db.execute(
        text("""
        UPDATE gov_ads_delivery_coverage SET status='published',published_at=now()
        WHERE run_id=:new AND status='pending' AND source_account_ref='primary'
    """),
        args,
    )
    if published.rowcount != 1:
        raise InvalidReport("ownership publication mismatch")
    return True


def catch_up(db, slot):
    # One local revision per existing sweep, separate transaction from campaign jobs.
    db.execute(text("SET LOCAL lock_timeout='1s'"))
    db.execute(text("SET LOCAL statement_timeout='20s'"))
    # Durable least-recently-attempted order. Failed scopes leave the ready set.
    candidate = db.execute(
        text(
            READY
            + """
        ORDER BY coalesce(j.retry_at,c.published_at),c.business_date_la,c.id
        LIMIT 1 FOR UPDATE OF c SKIP LOCKED"""
        )
    ).first()
    if not candidate:
        return
    try:
        with db.begin_nested():
            revise(db, candidate)
    except Exception as exc:
        from .ad_campaign_data import transient

        if not isinstance(exc, InvalidReport) and not transient(exc):
            raise
        db.execute(
            text("""
            INSERT INTO gov_ads_reconciliation(source_account_ref,purpose,scope_key,
               retry_at,details) VALUES('primary','revision',:id,now()+interval '6 hours',
              jsonb_build_object('error',CAST(:error AS text)))
            ON CONFLICT(source_account_ref,purpose,scope_key)
            DO UPDATE SET updated_at=now(), retry_at=excluded.retry_at,details=excluded.details
        """),
            dict(id=str(candidate.id), error=type(exc).__name__),
        )
