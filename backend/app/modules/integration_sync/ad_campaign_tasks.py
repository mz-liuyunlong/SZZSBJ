"""Independent post-commit work. Published coverage is the durable recovery source."""

import logging
from datetime import date

from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy import text

from app.celery_app import celery_app, integration_sync_execution_queue
from app.core.config import get_settings
from app.db.session import get_session_factory
from app.modules.integration_sync.ad_campaign_data import (
    MAX_ATTEMPTS,
    METRICS,
    RETRY_SECONDS,
    SOURCE,
    InvalidReport,
    rollup,
    transient,
)
from app.modules.integration_sync.ad_campaign_job import active
from app.modules.integration_sync.models import utc_now

logger = logging.getLogger(__name__)

# Compare campaign identities, not just dollar totals: a lost zero-spend row matters.
MISSING = f"""
WITH published AS MATERIALIZED (
  SELECT source_account_ref,advertiser_id,ad_type,business_date_la,run_id
  FROM gov_walmart_ad_daily_coverage
  WHERE source_account_ref=:source AND business_date_la=:day
    AND ad_type IN ('sp','sb','sv') AND currency_code='USD' AND published_at IS NOT NULL
), expected AS (
  SELECT g.advertiser_id,upper(g.ad_type),f.campaign_id,g.run_id, {METRICS},
    m.store_id
  FROM published g JOIN fact_walmart_ad_item_sp_daily f
    USING(source_account_ref,advertiser_id,ad_type,business_date_la)
  LEFT JOIN biz_walmart_ad_account_store_mapping m
    ON m.source_account_ref=f.source_account_ref AND m.advertiser_id=f.advertiser_id
    AND m.mapping_status='confirmed'
  WHERE f.business_date_la=:day AND f.source_account_ref=:source
  GROUP BY 1,2,3,4,m.store_id
), actual AS (
  SELECT c.advertiser_id,c.ad_type,c.campaign_id,m.run_id,m.spend_amount,
    m.attributed_sales_amount,m.attributed_orders,m.attributed_units,m.clicks,m.impressions,c.store_id
  FROM mart_ads_campaign_daily m JOIN biz_ads_campaign_config c
    ON c.id=m.campaign_ref AND c.source_account_ref=m.source_account_ref
  JOIN published g ON g.source_account_ref=c.source_account_ref
    AND g.advertiser_id=c.advertiser_id AND upper(g.ad_type)=c.ad_type
  WHERE m.source_account_ref=:source AND m.business_date_la=:day
    AND m.attribution_days=14 AND m.currency_code='USD' AND m.metric_source='adItems'
)
SELECT EXISTS(SELECT * FROM expected EXCEPT SELECT * FROM actual)
    OR EXISTS(SELECT * FROM actual EXCEPT SELECT * FROM expected)
"""


def notify_day(source, day):
    if source == SOURCE and get_settings().lingxing_allow_structured_write:
        project_day.apply_async(
            args=(day.isoformat(),),
            queue=integration_sync_execution_queue("lingxing"),
            routing_key=integration_sync_execution_queue("lingxing"),
            retry=False,
            expires=1800,
        )


def enabled(db):
    s = get_settings()
    if (
        not s.lingxing_allow_structured_write
        or s.lingxing_dry_run
        or not s.data_pages_real_sync_authorized
    ):
        return False
    cfg = active(db)
    return cfg is not None and cfg.schedule_enabled


def needs_day(db, day):
    db.execute(text("SET LOCAL statement_timeout='25s'"))
    db.execute(text("SET LOCAL lock_timeout='3s'"))
    from .ad_store import validate_day

    try:
        validate_day(db, day)
    except InvalidReport:
        return True
    return db.scalar(text(MISSING), dict(source=SOURCE, day=day))


def isolated_days(factory, day):
    """A bad scope cannot release incomplete data or starve other advertisers."""
    with factory() as db:
        ids = db.scalars(
            text("""
            SELECT DISTINCT advertiser_id FROM gov_walmart_ad_daily_coverage
            WHERE source_account_ref=:source AND business_date_la=:day
              AND published_at IS NOT NULL AND currency_code='USD'
              AND ad_type IN ('sp','sb','sv') ORDER BY 1
        """),
            dict(source=SOURCE, day=day),
        ).all()
    failed = []
    for aid in ids:
        try:
            with factory.begin() as db:
                if not enabled(db):
                    return
                rollup(db, day, aid=aid, apply=True)
        except InvalidReport:
            failed.append(aid)
            logger.warning("ads_scope_deferred day=%s advertiser=%s", day, aid)
    if failed or not ids:
        raise InvalidReport("incomplete advertiser scopes")


def project(factory, day):
    try:
        with factory.begin() as db:
            if not enabled(db) or not needs_day(db, day):
                return
            counts = rollup(db, day, apply=True)
        logger.info("ads_campaign_projected day=%s campaigns=%s", day, counts[0])
    except InvalidReport:
        isolated_days(factory, day)


@celery_app.task(
    name="integration_sync.ads_campaign_day",
    bind=True,
    ignore_result=True,
    max_retries=MAX_ATTEMPTS - 1,
    soft_time_limit=150,
    time_limit=180,
)
def project_day(self, business_date):
    day = date.fromisoformat(business_date)
    try:
        project(get_session_factory(), day)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        if transient(exc):
            # Roll back and release the worker instead of sleeping inside a lease.
            raise self.retry(countdown=RETRY_SECONDS, expires=1800) from None
        logger.error("ads_campaign_failed day=%s error_type=%s", day, type(exc).__name__)
        raise RuntimeError("ADS_CAMPAIGN_DAY_FAILED") from None


@celery_app.task(
    name="integration_sync.ads_campaign_reconcile",
    ignore_result=True,
    soft_time_limit=90,
    time_limit=110,
)
def reconcile():
    # Latest three dates each tick plus a rotating historical slice. No watermark to lose.
    slot = int(utc_now().timestamp()) // 900 % 96
    factory = get_session_factory()
    with factory() as db:
        if not enabled(db):
            return
        days = db.scalars(
            text("""
            SELECT DISTINCT business_date_la FROM gov_walmart_ad_daily_coverage
            WHERE source_account_ref=:source AND published_at IS NOT NULL
             AND currency_code='USD' AND ad_type IN ('sp','sv','sb')
            ORDER BY 1 DESC
        """),
            dict(source=SOURCE),
        ).all()
    for day in dict.fromkeys([*days[:3], *(d for d in days if d.toordinal() % 96 == slot)]):
        try:
            with factory() as db:
                missing = needs_day(db, day)
            if missing:
                notify_day(SOURCE, day)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.warning("ads_campaign_deferred day=%s error_type=%s", day, type(exc).__name__)
    try:
        from .ad_store_revisions import catch_up

        with factory.begin() as db:
            catch_up(db, int(utc_now().timestamp()) // 900)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning("ad_store_catchup_deferred error_type=%s", type(exc).__name__)
