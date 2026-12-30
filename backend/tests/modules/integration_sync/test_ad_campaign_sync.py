"""Provider-free tests. PostgreSQL tests require an isolated database upgraded to 0158."""

import os
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.modules.integration_sync import ad_campaign_data as data
from app.modules.integration_sync import ad_campaign_job as job
from app.modules.integration_sync import ad_campaign_tasks as tasks
from app.modules.integration_sync.execution_registry import EXECUTION_FAMILIES
from app.modules.integration_sync.scheduler import IntegrationSchedulerService, next_cron_instant

DAY = date(2026, 11, 27)


def sample(aid=888, cid=123):
    return dict(
        campaignId=cid,
        advertiserId=aid,
        campaignType="sponsoredProducts",
        campaignStatus="enabled",
        campaignName="test",
        targetingType="auto",
        startDate="2026-02-01 00:00:00",
        endDate=None,
        dailyBudget=10.5,
        totalBudget=None,
        budgetType="daily",
        biddingStrategy=dict(strategy="dynamic"),
    )


def page(*rows):
    return dict(code=0, data=dict(total=len(rows), list=list(rows)))


def test_contract_and_schedule():
    assert EXECUTION_FAMILIES["lingxing", data.KEY] == "ads_campaign"
    assert all(
        EXECUTION_FAMILIES["lingxing", f"walmartAdItem{x}List"] == "data_pages"
        for x in ("Sp", "Sb", "Sv")
    )
    first = next_cron_instant(job.CRON, datetime(2026, 12, 28, tzinfo=UTC))
    assert (first.hour, first.minute) == (1, 15)
    assert next_cron_instant(job.CRON, first).hour == 16
    assert not job.allowed(SimpleNamespace(lingxing_enable_real_calls=False))
    assert not job.matches(None, "unrelated")


def test_paging():
    def fetch(body):
        n = body["pageNum"]
        assert body["advertiserIds"] == [888]
        return dict(code=0, data=dict(total=3, list=[sample(cid=n)]))

    assert len(data.read_pages(fetch, "888", DAY, 1, 3)[1]) == 3
    with pytest.raises(data.InvalidReport):
        data.read_pages(fetch, "888", DAY, 1, 2)
    for bad in (page(sample(765)), page(sample(), sample()), page(sample() | {"dailyBudget": -1})):
        with pytest.raises(data.InvalidReport):
            data.read_pages(lambda _, result=bad: result, "888", DAY)


@pytest.mark.parametrize("state", ["55P03", "40001", "40P01", "23514"])
def test_retry_filter(state):
    assert data.transient(OperationalError(None, None, SimpleNamespace(sqlstate=state))) == (
        state != "23514"
    )
    assert not data.transient(data.InvalidReport())


@pytest.fixture
def factory():
    url = os.getenv("ADS_CAMPAIGN_TEST_URL")
    if not url:
        pytest.skip("isolated 0159 PostgreSQL required")
    engine = create_engine(url)
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            sessions = sessionmaker(
                conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
            )
            with sessions.begin() as db:
                db.execute(
                    text("""
INSERT INTO gov_raw_retention_policies
(id,policy_key,hot_retention_days,archive_required,legal_hold,is_active,created_at,updated_at)
VALUES(gen_random_uuid(),'lingxing-data-pages-walmart-ad-item-sp-list-v1',30,
false,false,true,now(),now()) ON CONFLICT DO NOTHING;
INSERT INTO dim_walmart_advertisers
(source_account_ref,id,advertiser_id,synced_at,created_at,updated_at,store_id)
VALUES ('primary',gen_random_uuid(),'888',now(),now(),now(),'s');
INSERT INTO biz_walmart_ad_account_store_mapping
(source_account_ref,advertiser_id,store_id,mapping_status,evidence_json,confirmed_at)
VALUES('primary','888','s','confirmed','{}',now());
INSERT INTO gov_walmart_ad_daily_coverage
(source_account_ref,business_date_la,ad_type,advertiser_id,run_id,pages,row_count,
ad_spend_amount,currency_code,fetched_at,published_at)
VALUES ('primary','2026-11-27','sv','888',gen_random_uuid(),'[]',1,0,'USD',now(),now());
INSERT INTO fact_walmart_ad_item_sp_daily
(id,business_date_la,source_account_ref,advertiser_id,store_id,source_line_hash,
ad_type,campaign_id,item_id,ad_spend_amount,ad_spend_currency_code,synced_at,created_at,updated_at)
VALUES(gen_random_uuid(),'2026-11-27','primary','888',NULL,repeat('a',64),
'sv','123','321',0,'USD',now(),now(),now());
""")
                )
                assert job.register(db) == "CREATED"
                assert job.register(db) == "EXISTING_CONFIG_PRESERVED"
            yield sessions
        finally:
            tx.rollback()
    engine.dispose()


def test_recovery_and_store_guard(factory, monkeypatch):
    monkeypatch.setattr(tasks, "get_session_factory", lambda: factory)
    monkeypatch.setattr(
        tasks,
        "get_settings",
        lambda: SimpleNamespace(
            lingxing_allow_structured_write=True,
            lingxing_dry_run=False,
            data_pages_real_sync_authorized=True,
        ),
    )
    calls = []
    monkeypatch.setattr(tasks, "notify_day", lambda source, day: calls.append((source, day)))
    tasks.reconcile.run()
    assert ("primary", DAY) in calls
    tasks.project_day.run(str(DAY))
    tasks.project_day.run(str(DAY))
    with factory.begin() as db:
        assert not tasks.needs_day(db, DAY)
        assert db.execute(
            text("""
        SELECT c.store_id,m.revision FROM mart_ads_campaign_daily m
        JOIN biz_ads_campaign_config c ON m.campaign_ref=c.id
        WHERE c.advertiser_id='888' AND c.ad_type='SV'
        """)
        ).one() == ("s", 1)
        assert (
            db.scalar(
                text("SELECT store_id FROM fact_walmart_ad_item_sp_daily WHERE advertiser_id='888'")
            )
            is None
        )
        db.execute(
            text(
                "UPDATE gov_walmart_ad_daily_coverage SET run_id=gen_random_uuid() "
                "WHERE advertiser_id='888'"
            )
        )
        assert tasks.needs_day(db, DAY)
    tasks.project_day.run(str(DAY))
    with factory.begin() as db:
        assert not tasks.needs_day(db, DAY)
        db.execute(
            text(
                "UPDATE fact_walmart_ad_item_sp_daily SET store_id='other' "
                "WHERE advertiser_id='888'"
            )
        )
        with pytest.raises(data.InvalidReport):
            data.rollup(db, DAY, apply=True)
    with factory.begin() as db:
        cfg = job.active(db)
        cfg.schedule_enabled = False
        db.flush()
        job.register(db)
        assert not tasks.enabled(db)


def test_scheduler_and_publish(factory):
    with factory() as db:
        cfg = job.active(db)
        scheduler = IntegrationSchedulerService(db)
        tick = cfg.next_run_at
        assert len(scheduler.create_due_runs(now=tick)) == 1
        assert scheduler.create_due_runs(now=tick) == []
        pages, rows = data.read_pages(lambda _: page(sample()), "888", DAY)
        for _ in range(2):
            data.publish(db, "888", DAY, datetime.now(UTC), pages, rows)
        assert db.execute(
            text("""SELECT count(*),sum(daily_budget),max(bidding_strategy)
        FROM biz_ads_campaign_config WHERE advertiser_id='888' AND ad_type='SP'""")
        ).one() == (1, 10.5, "dynamic")


def test_manual_account_failure_isolated_and_lock_reuses_pages(factory, monkeypatch):
    from app.modules.integration_sync.execution import SyncRunExecutionService
    from app.modules.integration_sync.models import IntegrationSyncRun
    from app.modules.integration_sync.schemas import TriggerRequest
    from app.modules.integration_sync.service import IntegrationSyncService

    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "false")
    monkeypatch.setattr(
        job,
        "get_settings",
        lambda: SimpleNamespace(
            lingxing_enable_real_calls=True,
            lingxing_dry_run=False,
            data_pages_real_sync_authorized=True,
            lingxing_allow_structured_write=True,
            lingxing_allow_raw_write=True,
            lingxing_enable_token_requests=True,
            lingxing_save_raw=True,
            lingxing_allow_full_sync=False,
            lingxing_app_id="example",
            lingxing_base_url="https://example.invalid",
            lingxing_timeout_ms=1000,
        ),
    )
    monkeypatch.setattr(job, "get_shared_lingxing_token_manager", lambda _: None)
    from contextlib import nullcontext

    monkeypatch.setattr(job, "campaign_client", lambda _: nullcontext(None))
    reads = []

    def fetch(client, manager, settings, body, attempts, heartbeat):
        heartbeat()
        aid = body["advertiserIds"][0]
        reads.append(aid)
        return page(sample(aid)) if aid == 888 else {"code": 400}

    monkeypatch.setattr(job, "request", fetch)
    writes = []

    def store(db, *args):
        writes.append(args[-1])
        data.publish(db, *args)
        if len(writes) == 1:
            raise OperationalError(None, None, SimpleNamespace(sqlstate="55P03"))

    monkeypatch.setattr(job, "publish", store)
    monkeypatch.setattr(job.time, "sleep", lambda _: None)
    with factory() as db:
        db.execute(
            text("""INSERT INTO dim_walmart_advertisers
        (source_account_ref,id,advertiser_id,synced_at,created_at,updated_at)
        VALUES ('primary',gen_random_uuid(),'777',now(),now(),now())""")
        )
        cfg = job.active(db)
        request = IntegrationSyncService(db).create_manual_run(
            cfg.id,
            TriggerRequest(reason="test campaign sync"),
            actor_ref="test",
            request_id="test",
            account_refs=frozenset({"primary"}),
        )
        SyncRunExecutionService(db).execute(request.run_id)
        run = db.get(IntegrationSyncRun, request.run_id)
        assert run.status == "failed" and run.records_written == 1 and run.work_items_failed == 1
        assert reads == [777, 888]
        assert len(writes) == 2 and writes[0] is writes[1]
        assert (
            db.scalar(
                text(
                    "SELECT count(*) FROM gov_ads_delivery_coverage "
                    "WHERE advertiser_id='888' AND dimension='config'"
                )
            )
            == 1
        )


def test_day_routing_and_retry(monkeypatch):
    from contextlib import nullcontext

    from celery.exceptions import Retry

    from app.celery_app import create_celery_app

    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "true")
    monkeypatch.setattr(
        tasks, "get_settings", lambda: SimpleNamespace(lingxing_allow_structured_write=True)
    )
    app = create_celery_app(broker_url="memory://")
    opts = app.conf.beat_schedule["ads-campaign-reconcile"]["options"]
    assert opts["queue"] == opts["routing_key"] == "integration-sync"
    calls = []
    monkeypatch.setattr(tasks.project_day, "apply_async", lambda **kw: calls.append(kw))
    tasks.notify_day("other", DAY)
    tasks.notify_day("primary", DAY)
    assert len(calls) == 1 and calls[0]["queue"] == "integration-sync"
    assert calls[0]["args"] == (DAY.isoformat(),)
    monkeypatch.setattr(tasks, "get_session_factory", lambda: SimpleNamespace(begin=nullcontext))
    monkeypatch.setattr(tasks, "enabled", lambda db: True)
    monkeypatch.setattr(tasks, "needs_day", lambda db, d: True)

    def busy(*args, **kwargs):
        raise data.DayBusy

    def retry(**kw):
        assert kw["countdown"] == 30
        raise Retry()

    monkeypatch.setattr(tasks, "rollup", busy)
    monkeypatch.setattr(tasks.project_day, "retry", retry)
    with pytest.raises(Retry):
        tasks.project_day.run(DAY.isoformat())


def test_held_day_releases_and_replays(factory):
    from sqlalchemy.orm import Session

    with factory() as db:
        engine = db.get_bind().engine
        with Session(engine) as holder:
            holder.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"),
                {"k": f"ad-day:primary:{DAY}"},
            )
            with pytest.raises(data.DayBusy):
                data.rollup(db, DAY, apply=True)
            db.rollback()
        assert data.rollup(db, DAY, apply=True)[0] == 1


def test_bootstrap_is_in_app_and_requires_explicit_authorization(monkeypatch):
    import sys

    from app.modules.integration_sync import bootstrap_ads_campaign_sync as bootstrap

    monkeypatch.delenv("WALMART_AD_BOOTSTRAP_AUTHORIZED", raising=False)
    monkeypatch.setattr(sys, "argv", ["bootstrap"])
    assert bootstrap.main() == 0
    monkeypatch.setattr(sys, "argv", ["bootstrap", "--apply"])
    assert bootstrap.main() == 2


def test_budget_carry_forward_and_real_type_change(factory):
    with factory.begin() as db:

        def send(**changes):
            pages, rows = data.read_pages(lambda _: page(sample() | changes), "888", DAY)
            data.publish(db, "888", DAY, datetime.now(UTC), pages, rows)
            return db.execute(
                text("""
                SELECT daily_budget,total_budget,config_quality
                FROM biz_ads_campaign_config WHERE advertiser_id='888' AND ad_type='SP'
            """)
            ).one()

        assert send() == (10.5, None, "observed")
        assert send(dailyBudget=None) == (10.5, None, "partial")
        assert send(dailyBudget="", budgetType=None) == (10.5, None, "partial")
        assert send(dailyBudget=0) == (0, None, "observed")
        assert send(budgetType="total", dailyBudget=None, totalBudget=99) == (None, 99, "observed")
        assert send(budgetType="total", dailyBudget=None, totalBudget=None) == (None, 99, "partial")
        assert send(budgetType="daily", dailyBudget=None) == (None, None, "partial")


@pytest.mark.parametrize(
    ("field", "metric"),
    [
        ("ad_spend_amount", "spend_amount"),
        ("attributed_sales_amount", "attributed_sales_amount"),
        ("attributed_orders", "attributed_orders"),
        ("attributed_units", "attributed_units"),
        ("num_ads_clicks", "clicks"),
        ("num_ads_shown", "impressions"),
    ],
)
def test_same_run_correction(factory, field, metric):
    with factory.begin() as evidence:
        evidence.execute(text("UPDATE fact_walmart_ad_item_sp_daily SET store_id='s'"))
    with factory.begin() as db:
        data.rollup(db, DAY, apply=True)
        db.execute(
            text(f"UPDATE fact_walmart_ad_item_sp_daily SET {field}=31 WHERE advertiser_id='888'")
        )
        if field == "ad_spend_amount":
            db.execute(
                text(
                    "UPDATE gov_walmart_ad_daily_coverage SET ad_spend_amount=31 "
                    "WHERE advertiser_id='888'"
                )
            )
        assert tasks.needs_day(db, DAY)
        data.rollup(db, DAY, apply=True)
        assert not tasks.needs_day(db, DAY)
        assert db.execute(
            text(f"""SELECT m.{metric},m.revision
          FROM mart_ads_campaign_daily m
           JOIN biz_ads_campaign_config c ON m.campaign_ref=c.id WHERE c.advertiser_id='888'""")
        ).one() == (31, 2)


def test_empty_publish_withdraw_and_restore(factory):
    from sqlalchemy.exc import IntegrityError

    with factory.begin() as db:
        db.execute(text("UPDATE fact_walmart_ad_item_sp_daily SET store_id='s'"))
        read = text("""SELECT m.metric_source,m.spend_amount,m.revision
          FROM mart_ads_campaign_daily m
          JOIN biz_ads_campaign_config c ON m.campaign_ref=c.id WHERE c.advertiser_id='888'
           AND m.attribution_days=14""")
        db.execute(
            text(
                "UPDATE fact_walmart_ad_item_sp_daily SET ad_spend_amount=12 "
                "WHERE advertiser_id='888'"
            )
        )
        db.execute(
            text(
                "UPDATE gov_walmart_ad_daily_coverage SET ad_spend_amount=12 "
                "WHERE advertiser_id='888'"
            )
        )
        data.rollup(db, DAY, apply=True)
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(
                text("""UPDATE mart_ads_campaign_daily SET metric_source='adItemsWithdrawn',
                spend_amount=0,revision=revision+1 WHERE business_date_la=:day"""),
                {"day": DAY},
            )
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(
                text("DELETE FROM mart_ads_campaign_daily WHERE business_date_la=:day"),
                {"day": DAY},
            )
        db.execute(
            text(
                "CREATE TEMP TABLE saved_items ON COMMIT DROP AS "
                "SELECT * FROM fact_walmart_ad_item_sp_daily "
                "WHERE advertiser_id='888'"
            )
        )
        db.execute(text("DELETE FROM fact_walmart_ad_item_sp_daily WHERE advertiser_id='888'"))
        with pytest.raises(data.InvalidReport), db.begin_nested():
            data.rollup(db, DAY, apply=True)
        assert db.execute(read).one() == ("adItems", 12, 1)
        db.execute(
            text("""UPDATE gov_walmart_ad_daily_coverage SET row_count=0,ad_spend_amount=0,
           run_id=gen_random_uuid(),published_at=NULL WHERE advertiser_id='888'""")
        )
        assert not tasks.needs_day(db, DAY)
        data.rollup(db, DAY, apply=True)
        assert db.execute(read).one() == ("adItems", 12, 1)
        db.execute(
            text(
                "UPDATE gov_walmart_ad_daily_coverage SET published_at=now() "
                "WHERE advertiser_id='888'"
            )
        )
        assert tasks.needs_day(db, DAY)
        data.rollup(db, DAY, apply=True)
        assert not tasks.needs_day(db, DAY)
        data.rollup(db, DAY, apply=True)
        assert db.execute(read).one() == ("adItemsWithdrawn", 0, 2)
        db.execute(text("INSERT INTO fact_walmart_ad_item_sp_daily SELECT * FROM saved_items"))
        db.execute(
            text(
                "UPDATE gov_walmart_ad_daily_coverage SET row_count=1,ad_spend_amount=12 "
                "WHERE advertiser_id='888'"
            )
        )
        assert tasks.needs_day(db, DAY)
        data.rollup(db, DAY, apply=True)
        assert db.execute(read).one() == ("adItems", 12, 3)
        assert not tasks.needs_day(db, DAY)


def test_removed_campaign_in_nonempty_same_batch(factory):
    with factory.begin() as db:
        data.rollup(db, DAY, apply=True)
        db.execute(
            text(
                "UPDATE fact_walmart_ad_item_sp_daily SET campaign_id='456' "
                "WHERE advertiser_id='888'"
            )
        )
        assert tasks.needs_day(db, DAY)
        data.rollup(db, DAY, apply=True)
        assert not tasks.needs_day(db, DAY)
        assert db.execute(
            text("""SELECT c.campaign_id,m.metric_source FROM mart_ads_campaign_daily m
           JOIN biz_ads_campaign_config c ON m.campaign_ref=c.id WHERE c.advertiser_id='888'
           ORDER BY 1""")
        ).all() == [("123", "adItemsWithdrawn"), ("456", "adItems")]
