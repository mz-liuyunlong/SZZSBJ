"""Real DB tests share the rollback-only 0159 fixture with the SP publisher."""

import gzip
import hashlib
import json
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.modules.integration_sync import ad_delivery_job as job
from app.modules.integration_sync.ad_campaign_data import InvalidReport
from app.modules.integration_sync.ad_delivery_archive import restore
from app.modules.integration_sync.ad_delivery_contract import SPECS, Batch, body_for, valid_window
from app.modules.integration_sync.ad_delivery_register import register
from app.modules.integration_sync.ad_delivery_store import publish
from tests.modules.integration_sync.test_ad_campaign_sync import factory as db_factory  # noqa: F401

DAY = date(2026, 12, 5)
TS = datetime(2026, 12, 10, tzinfo=UTC)
KEY = "walmartKeywordSpList"
SEARCH = "walmartSearchImpressionSpList"


@pytest.fixture
def db(db_factory):  # noqa: F811
    with db_factory() as session:
        register(session)
        session.commit()
        yield session


def row(**kw):
    return dict(
        dict(
            advertiserId=888,
            campaignId="111",
            adGroupId=222,
            keywordId=333,
            keywordName="case",
            keywordBid="0.41",
            keywordState="enabled",
            keywordStatus="approved",
            matchType="exact",
            numAdsShown=0,
            adSpend="0.00",
        ),
        **kw,
    )


def page(*rows, total=None):
    return {"code": 0, "data": {"total": len(rows) if total is None else total, "list": list(rows)}}


def batch(*rows, key=KEY, ts=TS):
    b = Batch(SPECS[key], "888", DAY, ts)
    b.append(body_for(b.spec, b.aid, DAY, 1, 200), page(*rows))
    return b


def test_pagination():
    calls = []

    def read(body):
        calls.append(body["pageNum"])
        return page(row(keywordId=len(calls)), total=2)

    b = job.collect(SPECS[KEY], "888", DAY, SimpleNamespace(page_size=1, max_pages=2), read)
    assert b.complete and len(b.rows) == 2 and calls == [1, 2]
    with pytest.raises(InvalidReport):
        batch(row(), row())
    with pytest.raises(InvalidReport):
        batch(row(advertiserId=999))
    with pytest.raises(InvalidReport):
        batch(row(numAdsShown=-1))
    with pytest.raises(InvalidReport):
        batch(row(keywordName=" "))
    with pytest.raises(InvalidReport):
        job.collect(SPECS[KEY], "888", DAY, SimpleNamespace(page_size=1, max_pages=1), read)
    assert not valid_window(SPECS[KEY], "backfill", TS, TS + timedelta(days=8))


def test_search():
    b = Batch(SPECS[SEARCH], "888", DAY, TS)
    r = dict(
        advertiserId=888,
        campaignId=1,
        searchedKeyword="red",
        adSpend=1,
        advertisedSkuSales="2.25",
        otherSkuSales="0.30",
    )
    b.append(body_for(b.spec, b.aid, DAY, 1, 200), page({}, r, total=1))
    f = next(iter(b.rows.values()))[1]
    assert f["ad_group_id"] is None and str(f["attributed_sales_amount"]) == "2.55"
    assert f["attributes"]["spend_quality"] == "provider_reported_unverified"


def test_versioning_and_replay(db):
    register(db)
    for i, bid in enumerate(("0.41", "0.410", "0.52", None)):
        b = batch(row(keywordBid=bid), ts=TS + timedelta(hours=i))
        assert publish(db, KEY, b)
        assert not publish(db, KEY, b)
    assert not publish(db, KEY, batch(row(), ts=TS + timedelta(days=1)), archive=True)
    assert publish(db, KEY, batch(row(keywordBid="8"), ts=TS + timedelta(days=2)), historical=True)
    with pytest.raises(InvalidReport):
        publish(db, KEY, batch(ts=TS + timedelta(days=3)))
    rows = db.execute(
        text("""
        SELECT version,valid_until,snapshot,changes FROM hist_ads_config_version
        WHERE object_key='888/111/222/333' ORDER BY version
    """)
    ).all()
    assert len(rows) == 2 and rows[0].valid_until == TS + timedelta(hours=2)
    assert rows[1].changes["bid"] == {"from": "0.41", "to": "0.52"}
    assert (
        db.scalar(
            text("""
       SELECT count(*) FROM fact_ads_delivery_daily f JOIN gov_ads_delivery_coverage c
       USING(run_id) WHERE c.status='published' AND f.advertiser_id='888'
       AND f.store_id='s' AND f.impressions=0
    """)
        )
        == 1
    )


def test_archive(tmp_path, db):
    root = tmp_path / "keywords" / str(DAY)
    root.mkdir(parents=True)
    file = root / "888.jsonl.gz"
    marker = root / "888.done.json"
    spec = SPECS[KEY]
    data = dict(
        provider="lingxing",
        api=spec.api,
        report="keywords",
        business_date_la=str(DAY),
        advertiser_id="888",
        page=1,
        total=1,
        detail_count=1,
        received_at=TS.isoformat(),
        request=body_for(spec, "888", DAY, 1, 200),
        response=page(row()),
    )

    def write():
        file.write_bytes(gzip.compress(json.dumps(data).encode()))
        marker.write_text(
            json.dumps(
                dict(
                    status="complete",
                    kind="keywords",
                    date=str(DAY),
                    advertiser="888",
                    rows=1,
                    pages=1,
                    sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
                )
            )
        )

    write()
    assert publish(db, *restore(marker), archive=True)
    assert not publish(db, *restore(marker), archive=True)
    assert db.scalar(text("SELECT count(*) FROM hist_ads_config_version")) == 0
    file.write_bytes(b"bad")
    with pytest.raises(InvalidReport):
        restore(marker)
    data["request"]["reportFieldFilter"] = ["adSpend"]
    write()
    with pytest.raises(InvalidReport):
        restore(marker)


@pytest.mark.parametrize("key", list(SPECS))
def test_dispatch(db, monkeypatch, key):
    from app.modules.integration_sync.execution import SyncRunExecutionService
    from app.modules.integration_sync.models import IntegrationSyncRun
    from app.modules.integration_sync.repository import IntegrationSyncRepository
    from app.modules.integration_sync.schemas import TriggerRequest
    from app.modules.integration_sync.service import IntegrationSyncService

    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "false")
    monkeypatch.setattr(job, "get_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(job, "allowed", lambda s: True)
    monkeypatch.setattr(job, "get_shared_lingxing_token_manager", lambda s: None)
    monkeypatch.setattr(job, "campaign_client", lambda s: nullcontext(None))

    def read(client, manager, s, spec, body, attempts, heartbeat):
        heartbeat()
        assert spec == SPECS[key] and body["paging"]
        return page(
            row(
                advertiserName="Account",
                platform="app",
                searchedKeyword="case",
                adGroupName="A",
                adGroupStatus="enabled",
            )
        )

    monkeypatch.setattr(job, "fetch", read)
    repo = IntegrationSyncRepository(db)
    cfg = repo.get_config_by_scope(repo.get_interface_by_key("lingxing", key).id, "primary")
    req = IntegrationSyncService(db).create_manual_run(
        cfg.id,
        TriggerRequest(reason="read test"),
        actor_ref="test",
        request_id="test",
        account_refs=frozenset({"primary"}),
    )
    SyncRunExecutionService(db).execute(req.run_id)
    r = db.get(IntegrationSyncRun, req.run_id)
    assert r.status == "succeeded" and r.records_written == 1, r.error_code
    assert (
        db.scalar(
            text("SELECT count(*) FROM ods_api_raw_request_refs WHERE run_id=:id"),
            dict(id=req.run_id),
        )
        == 1
    )


def test_gap_and_recheck(db, monkeypatch):
    monkeypatch.setattr(job, "utc_now", lambda: TS + timedelta(hours=12))
    run = SimpleNamespace(trigger_type="schedule", window_start=None, interface_key=KEY)
    first = job.plan(db, SPECS[KEY], run)
    assert len(first) == 3 and first[0] == ("888", date(2026, 12, 8))
    assert first[1] == ("888", date(2026, 12, 7))
    b = batch(row())
    b.day = date(2026, 12, 7)
    b.seen = job.utc_now()
    publish(db, KEY, b)
    assert first[1] not in job.plan(db, SPECS[KEY], run)
    b.seen += timedelta(seconds=1)
    assert not publish(db, KEY, b)
    run.window_start = run.window_end = TS
    assert job.plan(db, SPECS[KEY], run) == [("888", date(2026, 12, 9))]


def test_auto_product_grain(db):
    from app.modules.integration_sync.ad_delivery_history import remember

    obs = {
        "888/1/2/3/4": (TS, None, dict(bid="0.1", suggested_bid="0.35")),
        "888/1/2/3/5": (TS, None, dict(bid="0.2")),
    }
    remember(db, "sp_auto_item", obs)
    remember(
        db,
        "sp_auto_item",
        {"888/1/2/3/4": (TS + timedelta(seconds=1), None, dict(bid="0.15", suggested_bid=None))},
    )
    assert (
        db.scalar(
            text("""
        SELECT count(*) FROM hist_ads_config_version WHERE object_type='sp_auto_item'
        AND valid_until IS NULL
    """)
        )
        == 2
    )
    assert (
        db.scalar(
            text("""
        SELECT snapshot->>'suggested_bid' FROM hist_ads_config_version
        WHERE object_key='888/1/2/3/4' AND version=2
    """)
        )
        == "0.35"
    )


def test_bootstrap_keeps_directory_and_upstream(db_factory):  # noqa: F811
    from app.modules.integration_sync.catalog import IntegrationCatalogService
    from app.modules.integration_sync.repository import IntegrationSyncRepository

    with db_factory() as session:
        svc = IntegrationCatalogService(session)
        svc.bootstrap_data_pages_governance("primary", ads_only=True)
        repo = IntegrationSyncRepository(session)
        directory = repo.get_interface_by_key("lingxing", "walmartAdvertiserList")
        item = repo.get_interface_by_key("lingxing", "walmartAdItemSpList")
        old = repo.get_config_by_scope(item.id, "primary")
        assert not directory.outbound_enabled
        register(session, enable_directory=True)
        svc.bootstrap_data_pages_governance("primary")
        session.expire_all()
        cfg = repo.get_config_by_scope(directory.id, "primary")
        assert directory.outbound_enabled and cfg.schedule_enabled and cfg.is_enabled
        assert not old.is_enabled and not old.schedule_enabled
        cfg.is_enabled = False
        session.flush()
        register(session)
        assert not cfg.is_enabled


def test_partial_retry_stays_on_original_day(db, monkeypatch):
    from app.modules.integration_sync.execution import SyncRunExecutionService
    from app.modules.integration_sync.models import IntegrationSyncRun
    from app.modules.integration_sync.repository import IntegrationSyncRepository
    from app.modules.integration_sync.schemas import TriggerRequest
    from app.modules.integration_sync.service import IntegrationSyncService

    monkeypatch.setenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED", "false")
    monkeypatch.setattr(job, "get_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(job, "allowed", lambda s: True)
    monkeypatch.setattr(job, "get_shared_lingxing_token_manager", lambda s: None)
    monkeypatch.setattr(job, "campaign_client", lambda s: nullcontext(None))
    db.execute(
        text("""
       INSERT INTO dim_walmart_advertisers
       (source_account_ref,id,advertiser_id,synced_at,created_at,updated_at)
       VALUES ('primary',gen_random_uuid(),'999',now(),now(),now())
    """)
    )
    calls = []

    def read(client, manager, s, spec, body, attempts, heartbeat):
        heartbeat()
        aid = body["advertiserIds"][0]
        calls.append((aid, body["startDate"]))
        if len(calls) == 2:
            return {"code": 400}
        return page(row(advertiserId=aid))

    monkeypatch.setattr(job, "fetch", read)
    repo = IntegrationSyncRepository(db)
    cfg = repo.get_config_by_scope(repo.get_interface_by_key("lingxing", KEY).id, "primary")
    svc = IntegrationSyncService(db)
    actor = dict(actor_ref="test", account_refs=frozenset({"primary"}))
    first = svc.create_manual_run(
        cfg.id, TriggerRequest(reason="two accounts"), request_id="one", **actor
    )
    worker = SyncRunExecutionService(db)
    worker.execute(first.run_id)
    assert db.get(IntegrationSyncRun, first.run_id).status == "failed"
    stamp = job.utc_now() + timedelta(days=1)
    monkeypatch.setattr(job, "utc_now", lambda: stamp)
    again = svc.create_retry_run(
        first.run_id, TriggerRequest(reason="retry"), request_id="two", **actor
    )
    worker.execute(again.run_id)
    assert db.get(IntegrationSyncRun, again.run_id).status == "succeeded"
    assert [a for a, _ in calls] == [888, 999, 999] and calls[1] == calls[2]
