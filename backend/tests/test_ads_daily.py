"""Real Redis + PostgreSQL, opt-in loopback lab only. No external account or browser."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess
from uuid import UUID, uuid4

import pytest
from redis import Redis
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.ads_billing import daily
from app.modules.ads_billing.schemas import ADVERTISERS, KEY
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
    utc_now,
)
from app.modules.integration_sync.scheduler import IntegrationSchedulerService, next_cron_instant
from app.modules.integration_sync.service import ApiError, IntegrationSyncService


def test_beat_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.celery_app import create_celery_app

    monkeypatch.delenv("ADS_QUEUE_ENABLED", raising=False)
    assert "ads-device-transfer" not in create_celery_app(broker_url="memory://").conf.beat_schedule
    monkeypatch.setenv("ADS_QUEUE_ENABLED", "1")
    entry = create_celery_app(broker_url="memory://").conf.beat_schedule["ads-device-transfer"]
    assert entry["task"] == "ads_billing.transfer" and entry["options"]["queue"] == "integration"


def test_step_whitelist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts/ads_billing"))
    import listener

    row = {
        "run": "x",
        "stage": "查询账单列表",
        "action": "接口响应",
        "status": 200,
        "elapsed_s": 2,
        "invoice_tail": "1234",
        "url": "redacted",
        "pid": 1,
    }
    assert listener.safe_step(row) == {"label": "list", "http": 200, "elapsed": 2000, "count": 0}
    assert listener.safe_step(dict(row, action="untrusted")) is None


def test_taipei_slot() -> None:
    assert next_cron_instant(daily.CRON, datetime(2026, 12, 27, 21, 59, tzinfo=UTC)) == datetime(
        2026, 12, 27, 22, tzinfo=UTC
    )


@pytest.mark.skipif(os.getenv("ADS_LOCAL_LAB") != "1", reason="requires dedicated local services")
def test_daily(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts/ads_billing"))
    import listener

    monkeypatch.setattr(listener, "protect", lambda data, **kw: data)
    assert os.environ["APP_ENV"] == "test"
    assert os.environ["ADS_QUEUE_URL"] == "redis://127.0.0.1:56592/0"
    r = Redis.from_url(os.environ["ADS_QUEUE_URL"])
    device = uuid4().hex
    bridge = daily.Bridge(r, device)
    worker = listener.Listener(r, device, tmp_path, tmp_path, tmp_path)
    (tmp_path / "data").mkdir()
    with get_session_factory()() as base, base.get_bind().connect() as conn, conn.begin() as outer:
        assert conn.engine.url.host == "127.0.0.1" and conn.engine.url.database == "ads_daily_test"
        with Session(conn, join_transaction_mode="create_savepoint") as db:
            try:
                exercise(db, bridge, worker)
            finally:
                db.close()
                outer.rollback()
                for key in r.scan_iter(match=bridge.prefix + "*"):
                    r.delete(key)


def exercise(db: Session, bridge: daily.Bridge, worker) -> None:
    r = bridge.redis
    interface = IntegrationInterface(
        id=uuid4(),
        provider="walmart",
        interface_key=KEY,
        method="POST",
        display_name="ADS",
        endpoint_path=daily.PATH,
        request_kind="offset_page",
        handler_key=daily.HANDLER,
        contract_version="v1",
        outbound_enabled=False,
    )
    db.add(interface)
    db.flush()
    for n, c in enumerate(ADVERTISERS):
        db.execute(
            text("""insert into dim_lingxing_stores
          (id,source_account_ref,platform_code_raw,store_id,store_name,currency_code,synced_at,created_at,updated_at)
          values(:id,'primary','Walmart',:sid,:name,'CNY',now(),now(),now())"""),
            dict(id=uuid4(), sid=str(n + 101), name=c + "-测试"),
        )
        db.execute(
            text("""INSERT INTO dim_walmart_advertisers
              (id, source_account_ref, advertiser_id, store_id, synced_at, created_at, updated_at)
              VALUES (:id, 'primary', :adv, :sid, now(), now(), now())"""),
            dict(id=uuid4(), adv=ADVERTISERS[c], sid=str(n + 101)),
        )
        db.execute(
            text("""INSERT INTO biz_walmart_ad_account_store_mapping
              (source_account_ref, advertiser_id, store_id, mapping_status,
               evidence_json, confirmed_at)
              VALUES ('primary', :adv, :sid, 'confirmed', '{}', now())"""),
            dict(adv=ADVERTISERS[c], sid=str(n + 101)),
        )
        db.add(
            IntegrationSyncConfig(
                interface_id=interface.id, source_account_ref="ads:" + c, page_size=500, max_pages=1
            )
        )
    db.flush()
    # The existing directory alone cannot authorize an unconfirmed billing account.
    code = next(iter(ADVERTISERS))
    for status in ("unmapped", "ambiguous", "rejected"):
        with db.begin_nested() as savepoint:
            db.execute(
                text("""UPDATE biz_walmart_ad_account_store_mapping SET mapping_status=:status
                        WHERE source_account_ref='primary' AND advertiser_id=:adv"""),
                dict(status=status, adv=ADVERTISERS[code]),
            )
            with pytest.raises(ValueError, match="store mapping"):
                daily.official_store(db, code)
            savepoint.rollback()
    daily.configure(db, list(ADVERTISERS), True)
    db.flush()
    now = utc_now()
    db.execute(
        text("update gov_integration_sync_configs set next_run_at=:t where interface_id=:i"),
        dict(t=now, i=interface.id),
    )
    db.commit()
    scheduler = IntegrationSchedulerService(db)
    assert len(scheduler.create_due_runs(now=now)) == 8
    assert not scheduler.create_due_runs(now=now)
    bridge.pump(db)
    assert r.xlen(bridge.jobs) == 8
    r.delete(bridge.jobs)
    bridge.pump(db)
    assert r.xlen(bridge.jobs) == 8
    for idx in range(8):
        assert not worker.once()
        bridge.pump(db)
        job = json.loads(worker.pending.read_bytes())
        assert worker.answer(job) == "granted"
        code = job["code"]
        worker.send(job, "step", seq=1, label="login")
        worker.send(job, "step", seq=1, label="login")
        worker.send(job, "step", seq=2, label="unknown")
        if idx == 0:
            other = r.xrange(bridge.jobs, count=2)[1][1]
            claim = daily.Message(
                v=1,
                kind="claim",
                run=UUID(other[b"run"].decode()),
                code=other[b"code"].decode(),
                lease=job["lease"],
            )
            assert bridge.handle(db, claim) == "wait"
            db.rollback()
            assert bridge.handle(db, claim.model_copy(update={"code": code})) == "rejected"
            db.rollback()
            worker.send(job, "failed", label="blocked")
        elif idx == 1:
            worker.send(job, "failed", label="busy")
        else:
            data = dict(
                store_code=code,
                advertiser_id=ADVERTISERS[code],
                currency_code="USD",
                captured_at=utc_now().isoformat(),
                invoices=[
                    dict(
                        invoice_id="100",
                        transaction_date=utc_now().date().isoformat(),
                        period_start="2026-01-01",
                        period_end="2026-01-11",
                        payment_status="PAID",
                        payment_method="SELLER_CENTER_DEDUCTION",
                        bill_type="1000",
                        amount="10" if idx != 2 else "9",
                        total_delivery_amount="10",
                        tax_amount="0",
                        net_billable_amount="10",
                        credit_amount="0",
                        lines=[
                            dict(
                                campaign_id="1",
                                campaign_name="a" * 400,
                                source_system="sp",
                                source_system_id="2",
                                charge="0.05",
                                ad_spend="0.05",
                            )
                        ]
                        * 200,
                    )
                ],
            )
            job.update(batch=json.dumps(data), started=True)
            worker.save(job)
            if idx == 3:
                import listener

                packets = list(listener.packets(job["batch"].encode()))
                worker.send(job, **packets[-1])
                bridge.pump(db)
                assert worker.answer(job) == "resend"
                for packet in reversed(packets[:-1]):
                    worker.send(job, **packet)
            assert not worker.once()
        bridge.pump(db)
        assert worker.answer(job) == ("failed" if idx < 3 else "published")
        if idx > 2:
            worker.send(job, "result", parts=2, sha=daily.digest(job["batch"]))
            bridge.pump(db)
            assert worker.answer(job) == "published"
        service = IntegrationSyncService(db)
        rid = UUID(job["run"])
        with pytest.raises(ApiError):
            service.get_run(rid, frozenset({"ads:other"}))
        detail = service.get_run(rid, frozenset({"ads:" + code})).ads_execution
        assert detail and detail.store == code + "-测试" and detail.steps and len(detail.steps) == 1
        assert detail.inserted == (1 if idx > 2 else None)
        assert worker.once()
        bridge.pump(db)
    assert db.scalar(text("select count(*) from fact_ads_billing_invoices")) == 5
    assert db.scalar(text("select count(*) from fact_ads_billing_invoice_items")) == 1000
    assert (
        db.scalar(
            text("select count(*) from gov_integration_sync_run_events where event_type='ads_step'")
        )
        == 8
    )
    assert not r.xlen(bridge.jobs) and not r.xlen(bridge.inbox)

    def enqueue(hours: int = 0):
        run = IntegrationSyncRun(
            id=uuid4(),
            interface_id=interface.id,
            provider="walmart",
            interface_key=KEY,
            source_account_ref="ads:" + code,
            trigger_type="manual",
            status="queued",
            idempotency_key=uuid4().hex,
            queued_at=utc_now() - timedelta(hours=hours),
        )
        db.add(run)
        db.commit()
        bridge.pump(db)
        return run

    offline = enqueue(7)
    assert offline.error_code == "ADS_OFFLINE"
    expired = enqueue()
    assert not worker.once()
    bridge.pump(db)
    pending = json.loads(worker.pending.read_bytes())
    assert worker.answer(pending) == "granted"
    db.execute(
        text("UPDATE gov_ads_billing_attempts SET expires_at=now() WHERE run_id=:id"),
        dict(id=expired.id),
    )
    db.commit()
    worker.send(pending, "claim")
    bridge.pump(db)
    assert worker.answer(pending) == "failed"
    assert expired.error_code == "ADS_TIMEOUT" and worker.once()
    bridge.pump(db)
    repeat = enqueue()
    assert not worker.once()
    bridge.pump(db)
    data["captured_at"] = utc_now().isoformat()
    worker.capture = lambda _: CompletedProcess([], 0, stdout=json.dumps(data).encode())
    assert not worker.once()
    repeated = json.loads(worker.pending.read_bytes())
    bridge.pump(db)
    assert worker.answer(repeated) == "published"
    assert worker.once()
    result = service.get_run(repeat.id, frozenset({"ads:" + code})).ads_execution
    assert (
        result and result.captured_at and result.unchanged == 1 and result.progress == "核对无变化"
    )
    assert db.scalar(text("select count(*) from fact_ads_billing_invoices")) == 5
    assert db.scalar(text("select count(*) from fact_ads_billing_invoice_items")) == 1000


def test_history_includes_period_start_before_first_transaction():
    from datetime import date

    from sqlalchemy import create_engine

    from app.core.config import Settings, get_test_database_url

    if os.getenv("APP_ENV") != "test" or not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("requires isolated PostgreSQL")
    engine = create_engine(get_test_database_url(Settings()))
    try:
        with Session(engine) as db:
            db.execute(
                text("""
                CREATE TEMP TABLE fact_ads_billing_invoices (
                  source_account_ref text, is_current boolean,
                  period_start date, transaction_date date
                ) ON COMMIT DROP
            """)
            )
            db.execute(
                text("""
                INSERT INTO fact_ads_billing_invoices VALUES
                ('ads:test',true,'2025-12-26','2026-01-03'),
                ('ads:test',false,'2024-01-01','2024-01-02'),
                ('ads:other',true,'2023-01-01','2023-01-02')
            """)
            )
            assert daily._oldest_billing_date(db, "ads:test") == date(2025, 12, 26)
            assert daily._oldest_billing_date(db, "ads:none") is None
    finally:
        engine.dispose()
