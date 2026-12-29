"""Failure and deduplication tests. Never use configured DB, broker or Feishu."""

import os
import shutil
import socket
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.modules.alert_scripts import service, tasks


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


def test_partial_failure_retry_and_duplicate(db, sender):
    sender.send_notice_text.side_effect = ["ok", TimeoutError(), "ok"]
    with pytest.raises(RuntimeError, match="alert_script_failed"):
        tasks.wfs_no_ads.run()
    state, summary = status(db)
    assert state == "failed" and summary["failed"] == 1 and summary["delivered"] == 1
    assert marks(db) == ["ARR-05-ACK"]
    assert tasks.wfs_no_ads.run()["status"] == "succeeded"
    assert marks(db) == ["ARR-05", "ARR-05-ACK", "ARR-05-ACK"]
    assert tasks.wfs_no_ads.run()["status"] == "already_ran"
    calls = sender.send_notice_text.call_args_list
    assert [c.kwargs["chat_id"] for c in calls] == ["A", "B", "B"]
    assert calls[1].kwargs["delivery_id"] == calls[2].kwargs["delivery_id"]


@pytest.mark.parametrize("case", ["disabled", "unconfigured", "rejected", "preview"])
def test_no_false_escalation(db, sender, monkeypatch, case):
    if case == "disabled":
        sender.enabled = False
    elif case == "unconfigured":
        monkeypatch.setattr(tasks.recipients, "targets_for_rule", lambda *args: [])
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
        assert summary["failed"] == 2 or summary["broadcast_unconfigured"] == ["ARR-05"]
    assert marks(db) == []
    if case != "rejected":
        sender.send_notice_text.assert_not_called()


def test_cross_day_only_new_items_for_successful_target(db, sender):
    sender.send_notice_text.side_effect = ["ok", TimeoutError(), "ok", "ok"]
    with pytest.raises(RuntimeError):
        tasks.wfs_no_ads.run()
    db.execute(text("UPDATE ops_alert_script_runs SET run_date='2026-01-01'"))
    db.execute(text("INSERT INTO listing_wfs_first_stock VALUES ('a','s','j','n','2026-11-01')"))
    db.execute(
        text("""INSERT INTO mart_listing_management_current
        (source_account_ref, store_id, item_id, store_name, local_sku, local_name)
        VALUES ('a','s','j','store','sku2','name')""")
    )
    db.commit()
    assert tasks.wfs_no_ads.run()["status"] == "succeeded"
    a, b = sender.send_notice_text.call_args_list[-2:]
    assert "sku1" not in a.kwargs["message"] and "sku2" in a.kwargs["message"]
    assert "sku1" in b.kwargs["message"] and "sku2" in b.kwargs["message"]
    assert marks(db).count("ARR-05") == 2


def test_daily_digest_retries_only_failed_target(db, sender, monkeypatch):
    monkeypatch.setattr(
        service,
        "evaluate_prod_09",
        lambda *_: service.Evaluation("PROD-09", broadcasts={"PROD-09": "example"}),
    )
    sender.send_group_interactive_card.side_effect = ["ok", TimeoutError(), "ok"]
    with pytest.raises(RuntimeError):
        tasks.prod_09.run()
    assert tasks.prod_09.run()["deduplicated"] == 1
    assert [c.kwargs["chat_id"] for c in sender.send_group_interactive_card.call_args_list] == [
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
    assert len({c.kwargs["delivery_id"] for c in sender.send_notice_text.call_args_list}) == 2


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


def test_missing_owner_is_not_success(db, sender, monkeypatch):
    monkeypatch.setattr(
        service,
        "evaluate_sale_low_margin",
        lambda *_: service.Evaluation("SALE-04", stats={"owner_unmatched_skipped": 1}),
    )
    with pytest.raises(RuntimeError):
        tasks.sale_low_margin.run()
    state, summary = status(db)
    assert state == "failed" and summary["missing_owners"] == 1
    sender.send_notice_text.assert_not_called()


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
    assert [c.kwargs["chat_id"] for c in sender.send_notice_text.call_args_list] == ["A", "B"]
    assert marks(db) == ["ARR-05", "ARR-05-ACK", "ARR-05-ACK"]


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


def test_wfs_no_ads_excludes_listing_abnormal_status(db, sender):
    db.execute(
        text(
            "UPDATE mart_listing_management_current SET listing_status='SYSTEM PROBLEM' "
            "WHERE item_id='i'"
        )
    )
    db.commit()
    summary = tasks.wfs_no_ads.run()
    assert summary["stats"]["listing_abnormal_skipped"] == 1
    assert summary["messages"] == 0
    sender.send_notice_text.assert_not_called()
