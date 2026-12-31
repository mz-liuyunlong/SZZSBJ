"""Failure and deduplication tests. Never use configured DB, broker or Feishu."""

import os
import shutil
import socket
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.modules.alert_scripts import service, tasks

FALLBACK = "ou_b0c2dbb328bcc985cbe206ab5b89a255"


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    if (
        not shutil.which("initdb")
        or not shutil.which("pg_ctl")
        or (hasattr(os, "geteuid") and os.geteuid() == 0)
    ):
        pytest.skip("Requires local PostgreSQL binaries and an unprivileged user")
    root = tmp_path_factory.mktemp("alerts_pg")
    data = str(root / "data")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    subprocess.run(
        ["initdb", "-D", data, "-U", "alert_test", "-A", "trust", "-E", "UTF8", "--no-locale"],
        check=True,
    )
    ctl = ["pg_ctl", "-D", data, "-w"]
    subprocess.run(
        [*ctl, "-l", str(root / "pg.log"), "-o", f"-h 127.0.0.1 -p {port}", "start"], check=True
    )
    try:
        engine = create_engine(f"postgresql+psycopg://alert_test@127.0.0.1:{port}/postgres")
        try:
            yield engine
        finally:
            engine.dispose()
    finally:
        subprocess.run([*ctl, "-m", "fast", "stop"], check=True)


@pytest.fixture
def db(pg, monkeypatch):
    # Each test owns a new schema on the disposable loopback-only cluster.
    import runpy
    from uuid import uuid4

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    schema = "test_" + uuid4().hex
    with pg.connect() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
        conn.execute(text(f"SET search_path TO {schema}"))
        migration = (
            Path(__file__).resolve().parents[3]
            / "alembic/versions/20261225_0132_alert_script_state.py"
        )
        with Operations.context(MigrationContext.configure(conn)):
            runpy.run_path(str(migration))["upgrade"]()
        conn.execute(
            text("""
            CREATE TABLE fact_walmart_ad_item_sp_daily (
              id int, source_account_ref text, store_id text, item_id text,
              ad_spend_amount numeric, num_ads_shown int, business_date_la date);
            INSERT INTO fact_walmart_ad_item_sp_daily(business_date_la) VALUES ('2026-12-25');
            CREATE TABLE listing_wfs_first_stock (
              source_account_ref text, store_id text, item_id text, msku text, launch_date_cn date);
            CREATE TABLE mart_listing_management_current (
              source_account_ref text, store_id text, item_id text, store_name text,
              local_sku text, local_name text,
              product_tags_json jsonb, listing_status text, product_tags_match_status text);
            INSERT INTO listing_wfs_first_stock VALUES ('a','s','i','m','2026-11-01');
            INSERT INTO mart_listing_management_current
              (source_account_ref, store_id, item_id, store_name, local_sku, local_name)
              VALUES ('a','s','i','store','sku1','name')
        """)
        )
        conn.commit()
        factory = sessionmaker(bind=conn)
        monkeypatch.setattr(tasks, "get_session_factory", lambda: factory)
        monkeypatch.setattr(service, "_owner_index", lambda db: {})
        monkeypatch.setattr(service, "_owner_open_ids", lambda db: {})
        yield conn


@pytest.fixture
def sender(monkeypatch):
    client = Mock(enabled=True)
    monkeypatch.setattr(tasks.FeishuService, "from_settings", lambda: client)
    monkeypatch.setattr(tasks, "_outbound_enabled", lambda: True)
    monkeypatch.setattr(tasks.recipients, "targets_for_rule", lambda *args: ["A", "B", "A"])
    return client


def status(db):
    row = db.execute(text("SELECT status,summary FROM ops_alert_script_runs")).one()
    db.commit()
    return row


def marks(db):
    result = (
        db.execute(text("SELECT rule_code FROM ops_alert_script_marks ORDER BY rule_code"))
        .scalars()
        .all()
    )
    db.commit()
    return result


def test_partial_failure_retry_and_duplicate(db, sender, monkeypatch):
    monkeypatch.setenv("SZZSBJ_ALERT_SCRIPTS_WEB_BASE_URL", "https://szzsbj.test")
    sender.send_notice_text.side_effect = [TimeoutError(), "ok"]
    with pytest.raises(RuntimeError, match="alert_script_failed"):
        tasks.wfs_no_ads.run()
    state, summary = status(db)
    assert state == "failed" and summary["failed"] == 1 and summary["delivered"] == 0
    assert marks(db) == []
    assert tasks.wfs_no_ads.run()["status"] == "succeeded"
    assert marks(db) == ["ARR-05", "ARR-05-ACK"]
    assert tasks.wfs_no_ads.run()["status"] == "already_ran"
    calls = sender.send_notice_text.call_args_list
    assert [c.kwargs["chat_id"] for c in calls] == [FALLBACK, FALLBACK]
    assert calls[0].kwargs["delivery_id"] == calls[1].kwargs["delivery_id"]
    assert calls[1].kwargs["card"]["header"]["template"] == "red"
    assert calls[1].kwargs["card"]["elements"][-1]["tag"] == "action"


@pytest.mark.parametrize("case", ["disabled", "rejected", "preview"])
def test_no_false_escalation(db, sender, monkeypatch, case):
    if case == "disabled":
        sender.enabled = False
    elif case == "rejected":
        sender.send_notice_text.side_effect = tasks.FeishuDeliveryError("provider_rejected")
    else:
        monkeypatch.setattr(tasks, "_outbound_enabled", lambda: False)
    if case == "preview":
        assert tasks.wfs_no_ads.run()["status"] == "dry_run"
    else:
        with pytest.raises(RuntimeError, match="alert_script_failed"):
            tasks.wfs_no_ads.run()
        state, summary = status(db)
        assert state == "failed"
        assert summary["failed"] == 1
    assert marks(db) == []
    if case != "rejected":
        sender.send_notice_text.assert_not_called()


def test_cross_day_only_new_items_for_successful_target(db, sender):
    sender.send_notice_text.side_effect = ["ok", "ok"]
    assert tasks.wfs_no_ads.run()["status"] == "succeeded"
    db.execute(text("UPDATE ops_alert_script_runs SET run_date='2026-01-01'"))
    db.execute(text("INSERT INTO listing_wfs_first_stock VALUES ('a','s','j','n','2026-11-01')"))
    db.execute(
        text("""INSERT INTO mart_listing_management_current
        (source_account_ref, store_id, item_id, store_name, local_sku, local_name)
        VALUES ('a','s','j','store','sku2','name')""")
    )
    db.commit()
    assert tasks.wfs_no_ads.run()["status"] == "succeeded"
    latest = sender.send_notice_text.call_args_list[-1]
    assert "sku1" not in latest.kwargs["message"] and "sku2" in latest.kwargs["message"]
    assert marks(db).count("ARR-05") == 2


def test_daily_digest_retries_only_failed_target(db, sender, monkeypatch):
    monkeypatch.setattr(
        service,
        "evaluate_prod_09",
        lambda *_: service.Evaluation("PROD-09", broadcasts={"PROD-09": "example"}),
    )
    sender.send_notice_text.side_effect = ["ok", TimeoutError(), "ok"]
    with pytest.raises(RuntimeError):
        tasks.prod_09.run()
    assert tasks.prod_09.run()["deduplicated"] == 1
    assert [c.kwargs["chat_id"] for c in sender.send_notice_text.call_args_list] == [
        "A",
        "B",
        "B",
    ]


def test_running_cannot_be_claimed_twice(db, sender):
    with tasks.get_session_factory()() as session:
        assert tasks._claim(session, "ARR-04/05", "2026-12-20") == {}
        assert tasks._claim(session, "ARR-04/05", "2026-12-20") is None
    sender.send_notice_text.assert_not_called()


def test_stale_retry_does_not_claim_today(sender):
    assert tasks.wfs_no_ads.run(retry_day="2000-01-01")["status"] == "expired"
    sender.send_notice_text.assert_not_called()


def test_default_outbound_off(monkeypatch):
    monkeypatch.delenv("SZZSBJ_ALERT_SCRIPTS_OUTBOUND_ENABLED", raising=False)
    assert not tasks._outbound_enabled()


def test_retry_exhaustion_keeps_failed_state(db, sender, monkeypatch):
    sender.send_notice_text.side_effect = TimeoutError()
    task = tasks.wfs_no_ads._get_current_object()
    retry = Mock(wraps=task.retry)
    monkeypatch.setattr(task, "retry", retry)
    result = task.apply(throw=False)
    assert result.failed()
    assert [c.kwargs["countdown"] for c in retry.call_args_list[:3]] == [30, 60, 120]
    state, summary = status(db)
    assert state == "failed" and summary["attempt"] == 4
    assert marks(db) == []
    assert len({c.kwargs["delivery_id"] for c in sender.send_notice_text.call_args_list}) == 1


def test_two_workers_only_one_claim(db, pg, sender):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    schema = db.scalar(text("SELECT current_schema()"))
    db.commit()
    barrier = Barrier(2)

    def claim():
        with sessionmaker(bind=pg)() as session:
            session.execute(text(f"SET search_path TO {schema}"))
            barrier.wait(timeout=10)
            return tasks._claim(session, "PROD-09", "2026-12-20")

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim) for _ in range(2)]
        results = [f.result() for f in futures]
    assert results.count({}) == 1 and results.count(None) == 1


def test_missing_owner_falls_back_to_zhang(db, sender, monkeypatch):
    monkeypatch.setattr(
        service,
        "evaluate_sale_low_margin",
        lambda *_: service.Evaluation(
            "SALE-04",
            messages=[
                service.AlertMessage("SALE-04", FALLBACK, "item", "fallback body")
            ],
            stats={"owner_unmatched_skipped": 1},
        ),
    )
    sender.send_notice_text.side_effect = ["ok"]
    result = tasks.sale_low_margin.run()
    assert result["status"] == "succeeded"
    state, summary = status(db)
    assert state == "succeeded" and summary["missing_owners"] == 1
    assert sender.send_notice_text.call_args.kwargs["chat_id"] == FALLBACK


def test_daily_retry_without_postgres(sender, monkeypatch):
    from unittest.mock import MagicMock

    monkeypatch.setattr(tasks, "_save", Mock())
    messages = [service.AlertMessage("SALE-04", t, "item", "sample") for t in ("a", "b")]
    result = service.Evaluation("SALE-04", messages=messages)
    sender.send_notice_text.side_effect = ["ok", TimeoutError(), "ok"]
    confirmed = []
    for attempt in range(2):
        summary = dict(
            confirmed=confirmed, delivered=0, failed=0, deduplicated=0, broadcast_unconfigured=[]
        )
        tasks._deliver(MagicMock(), result, "2026-12-20", summary)
        assert summary["failed"] == 1 - attempt
        assert summary["deduplicated"] == attempt
    assert [c.kwargs["chat_id"] for c in sender.send_notice_text.call_args_list] == ["a", "b", "b"]


@pytest.mark.parametrize("fault", ["mark", "checkpoint", "finish"])
def test_recover_after_ack_write_failure(db, sender, monkeypatch, fault):
    original = tasks._mark if fault == "mark" else tasks._save
    failed = False

    def fail_once(*args):
        nonlocal failed
        if not failed and (fault != "finish" or args[3] == "succeeded"):
            failed = True
            raise RuntimeError("simulated acknowledgement write failure")
        return original(*args)

    monkeypatch.setattr(tasks, "_mark" if fault == "mark" else "_save", fail_once)
    with pytest.raises(RuntimeError, match="alert_script_failed"):
        tasks.wfs_no_ads.run()
    assert status(db)[0] == "failed"
    assert tasks.wfs_no_ads.run()["status"] == "succeeded"
    assert [c.kwargs["chat_id"] for c in sender.send_notice_text.call_args_list] == [FALLBACK]
    assert marks(db) == ["ARR-05", "ARR-05-ACK"]


def test_wfs_no_ads_excludes_variant_product_tag(db, sender):
    db.execute(
        text(
            """UPDATE mart_listing_management_current
               SET product_tags_json = '[{"label":"变体产品"}]'::jsonb
               WHERE item_id='i'"""
        )
    )
    db.commit()
    summary = tasks.wfs_no_ads.run()
    assert summary["stats"]["variant_skipped"] == 1
    assert summary["messages"] == 0
    sender.send_notice_text.assert_not_called()


def test_wfs_no_ads_no_longer_excludes_listing_abnormal_status(db, sender):
    db.execute(
        text(
            "UPDATE mart_listing_management_current SET listing_status='SYSTEM PROBLEM' "
            "WHERE item_id='i'"
        )
    )
    db.commit()
    summary = tasks.wfs_no_ads.run()
    assert summary["stats"].get("listing_abnormal_skipped", 0) == 0
    assert summary["messages"] == 1
    sender.send_notice_text.assert_called_once()


def test_sale04_follows_actual_approval_not_plan_status(db):
    db.execute(
        text("""
        CREATE TABLE app_approval_requests (
          id int, source_account_ref text, approval_type text, status text);
        CREATE TABLE biz_clearance_applications (
          approval_id int, source_account_ref text, store_id text, item_id text, status text);
        INSERT INTO app_approval_requests VALUES
          (1,'a','clearance_request','approved'), (2,'a','clearance_request','rejected'),
          (3,'a','purchase_exception','approved'),(4,'b','clearance_request','approved');
        INSERT INTO biz_clearance_applications VALUES
          (1,'a','s','expired-approved','expired'), (2,'a','s','rejected','running'),
          (3,'a','s','other-rule','done'),(4,'a','s','other-account','running');
    """)
    )
    assert service._clearance_excluded_keys(db) == {("a", "s", "expired-approved")}


def test_incident_scan_window_recovery_and_recurrence(db, sender, monkeypatch):
    from app.modules.alert_scripts import ads_04

    clock = Mock()
    monkeypatch.setattr(tasks, "datetime", clock)
    violations = {"first"}

    def evaluate(session, now, *, marked):
        pending = tuple(sorted(violations - marked))
        result = service.Evaluation("ADS-04", now.date(), resolved_keys=tuple(marked - violations))
        if pending:
            result.messages.append(
                service.AlertMessage(
                    "ADS-04",
                    FALLBACK,
                    "batch",
                    "test",
                    mark_keys=pending,
                )
            )
        return result

    monkeypatch.setattr(ads_04, "evaluate_ads_04", evaluate)

    def scan(hour, minute=0):
        clock.now.return_value = datetime(
            2026, 12, 30, hour, minute, tzinfo=service.SHANGHAI
        ).astimezone(UTC)
        return tasks.ads_04.run()

    assert scan(7, 59)["status"] == "outside_window"
    assert scan(8)["delivered"] == 1
    assert scan(8)["status"] == "already_ran"
    assert scan(9)["messages"] == 0
    violations.add("second")
    assert scan(10)["delivered"] == 1
    assert marks(db) == ["ADS-04", "ADS-04"]
    violations.clear()
    monkeypatch.setattr(tasks, "_outbound_enabled", lambda: False)
    assert scan(11)["status"] == "dry_run"
    assert len(marks(db)) == 2
    monkeypatch.setattr(tasks, "_outbound_enabled", lambda: True)
    assert scan(12)["resolved"] == 2
    assert marks(db) == []
    violations.add("first")
    assert scan(22)["delivered"] == 1
    assert scan(22, 1)["status"] == "outside_window"
    assert len({c.kwargs["delivery_id"] for c in sender.send_notice_text.call_args_list}) == 3


def test_ads_delivery_crossing_window_is_deferred(db, sender, monkeypatch):
    from app.modules.alert_scripts import ads_04

    clock = Mock()
    clock.now.side_effect = [datetime(2026, 12, 31, 14, m, tzinfo=UTC) for m in (0, 1)]
    monkeypatch.setattr(tasks, "datetime", clock)
    message = service.AlertMessage("ADS-04", FALLBACK, "a", "test", mark_keys=("a",))
    result = service.Evaluation("ADS-04", datetime(2026, 12, 31).date(), [message])
    monkeypatch.setattr(ads_04, "evaluate_ads_04", Mock(return_value=result))
    assert tasks.ads_04.run()["skipped"] == "ADS_WINDOW_CLOSED"
    sender.send_notice_text.assert_not_called()
    assert marks(db) == []


def test_sale11_failed_delivery_does_not_suppress_retry(db, sender, monkeypatch):
    from app.modules.alert_scripts import sale_11_alert

    def evaluate(session, now, *, marked):
        assert not marked
        message = service.AlertMessage("SALE-11", FALLBACK, "item", "test", mark_keys=("item",))
        return service.Evaluation("SALE-11", now.date(), [message])

    monkeypatch.setattr(sale_11_alert, "evaluate_sale_11", evaluate)
    sender.send_notice_text.side_effect = [TimeoutError(), "ok"]
    with pytest.raises(RuntimeError, match="alert_script_failed"):
        tasks.sale_11.run()
    assert marks(db) == []
    assert tasks.sale_11.run()["delivered"] == 1
    assert marks(db) == ["SALE-11"]
    assert tasks.sale_11.run()["status"] == "already_ran"
    assert len({c.kwargs["delivery_id"] for c in sender.send_notice_text.call_args_list}) == 1


def test_incident_schedule_utc():
    schedule = tasks.celery_app.conf.beat_schedule
    for key, hours, minute in [("sale-11", {1}, 30), ("ads-04", set(range(15)), 0)]:
        entry = schedule[f"alert-scripts-{key}"]
        assert entry["task"] in tasks.celery_app.tasks
        assert entry["schedule"].hour == hours and entry["schedule"].minute == {minute}


def test_complete_alert_scans_without_outbound(db, monkeypatch):
    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 31, 1, 30, tzinfo=UTC)
    monkeypatch.setattr(tasks, "datetime", clock)
    monkeypatch.delenv("SZZSBJ_ALERT_SCRIPTS_OUTBOUND_ENABLED", raising=False)
    client = Mock(side_effect=AssertionError("dry runs cannot create a sender"))
    monkeypatch.setattr(tasks.FeishuService, "from_settings", client)
    db.execute(
        text("""
        ALTER TABLE mart_listing_management_current ADD msku text DEFAULT 'sku1-1A',
            ADD product_grade text DEFAULT 'D', ADD wfs_available_quantity int DEFAULT 1,
            ADD lifecycle_status text DEFAULT '正常';
        CREATE TABLE listing_archive_states (source_account_ref text, store_id text,
            item_id text, is_archived boolean);
        CREATE TABLE app_approval_requests (id int, source_account_ref text,
            approval_type text, status text);
        CREATE TABLE biz_clearance_applications (approval_id int, source_account_ref text,
            store_id text, item_id text);
        CREATE TABLE mart_daily_sales_item_day AS SELECT 'a'::text AS source_account_ref,
            's'::text AS store_id, 'i'::text AS item_id, 100::numeric AS sales_amount,
            7::numeric AS gross_profit_amount, date '2026-12-29' AS business_date_la;
        CREATE TABLE ops_manual_operation_logs (source_account_ref text, store_id text,
            item_id text, log_date date, log_content text);
        CREATE TABLE ops_system_operation_events AS SELECT 'a'::text AS source_account_ref,
            's'::text AS store_id, 'i'::text AS item_id, date '2026-12-30' - n*2 AS event_date
            FROM generate_series(0,4) AS n;
        CREATE TABLE ods_walmart_sem_performance_daily (source_account_ref text,
            store_id text, campaign_id text, item_id text, campaign_name text,
            report_date date, sku text, store_code text, missing_since timestamptz);
        INSERT INTO ods_walmart_sem_performance_daily VALUES
            ('a','s','1','i','bad','2026-12-29','sku1','s',null);
    """)
    )
    db.commit()
    for task in (tasks.sale_low_margin, tasks.ads_04, tasks.sale_11):
        result = task.run()
        assert result["status"] == "dry_run" and result["dry_run"] == 1
        assert result["delivered"] == 0 and result["missing_owners"] == 1
    client.assert_not_called()
    assert marks(db) == []


def test_large_incident_digest_keeps_receipts_with_their_card():
    rows = [dict(source_account_ref="a", mark_key=str(i)) for i in range(5)]
    messages, _ = service._group_messages(
        "ADS-04",
        rows,
        {},
        {},
        "活动检查",
        lambda row: row["mark_key"] + "字" * 1800,
    )
    assert [m.mark_keys for m in messages] == [("0", "1"), ("2", "3"), ("4",)]
    for message in messages:
        assert all(key + "字" in message.body for key in message.mark_keys)
