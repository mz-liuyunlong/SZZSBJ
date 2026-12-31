from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core.api import ApiError
from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.integration_sync import execution, router
from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
    WalmartWfsFeeReportsHandler,
)
from app.modules.integration_sync.models import IntegrationSyncRun
from app.modules.wfs_fees.report_models import WalmartWfsReportJob
from app.modules.wfs_fees.report_sync import backfill as bf
from app.modules.wfs_fees.report_sync import steps
from tests.modules.wfs_fees.synth import storage_bill
from tests.modules.wfs_fees.test_report_page_flow_postgresql import RoutedWalmart, _register
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    A,
    B,
    Clock,
    _ctx,
    _job,
)
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    fake_gateway_receipts as fake_gateway_receipts,
)
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    session as session,
)
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    settings as settings,
)

NOW = datetime(2026, 12, 22, 2, tzinfo=UTC)
EXECUTE = "action:data-center:task-center:execute"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"settlement": {"start": "2026-11-01", "end": "2026-12-16"}},
        {"settlement": {"start": "2026-12-21", "end": "2026-12-21"}},
        {"settlement": {"start": "2026-11-15", "end": "2026-11-14"}},
        {"storage_periods": [{"store_id": A, "start": "2026-12-10", "end": "2026-12-21"}]},
    ],
)
def test_range_limits_use_completed_la_dates(payload):
    with pytest.raises(ApiError):
        bf.ranges(bf.Selection(store_ids=[A], **payload), NOW)


def test_cancelled_storage_can_be_checked_again(session):  # noqa: F811
    job = _job(
        session,
        report_type="WFS_STORAGE_FEE",
        period=(date(2026, 11, 1), date(2026, 11, 30)),
        store_code="CN2501",
        status="failed",
        error_code="WFS_REPORT_CANCELLED_BY_USER",
        walmart_status="RECEIVED",
    )
    target = bf.Target(
        store_id=A,
        store_code=job.store_code,
        report_type="WFS_STORAGE_FEE",
        start=job.period_start,
        end=job.period_end,
    )
    assert bf.decide(session, target)[0].action == "check_provider"


def test_multi_store_follow_up_retries_dispatch_and_respects_scope(session, monkeypatch):  # noqa: F811
    from app.modules.integration_sync.models import IntegrationInterface
    from app.modules.integration_sync.service import IntegrationSyncService

    monkeypatch.setattr("app.modules.integration_sync.service.utc_now", lambda: NOW)
    cfg = _register(session, schedule=False)
    stores = {A: "CN2501", B: "HK2612"}
    monkeypatch.setattr(bf.store_route, "runnable_stores", lambda: (stores, None))
    monkeypatch.setattr(bf, "store_grants", lambda *args: {"*"})
    storage_bill(session, A, B)
    selection = bf.Selection(
        store_ids=[A, B],
        storage_periods=[
            bf.StoragePeriod(store_id=s, start="2026-11-14", end="2026-11-27") for s in (A, B)
        ],
    )
    selected = bf.targets(selection, bf.display_options(session, cfg, "101", NOW), NOW)
    service = IntegrationSyncService(session)
    created = service.create_wfs_backfill(
        cfg.id, selected, "两店仓储核对", "101", "fixture", frozenset({cfg.source_account_ref})
    )
    run = session.get(IntegrationSyncRun, created.run_id)
    run.status = "running"
    sent = []
    handler = WalmartWfsFeeReportsHandler(
        session, store_codes=stores, dispatch=sent.append, clock=Clock(NOW)
    )
    assert handler.execute(run, session.get(IntegrationInterface, cfg.interface_id)) == "succeeded"
    assert len(sent) == 1
    jobs = session.scalars(
        select(WalmartWfsReportJob).where(WalmartWfsReportJob.last_run_id == run.id)
    ).all()
    assert len(jobs) == 2
    waiting = next(j for j in jobs if j.id != sent[0].job_id)
    item = next(
        i
        for i in service.repository.list_work_items_for_run(run.id)
        if i.scope_key == waiting.store_id
    )
    original = dict(item.request_safe_params)
    for change in ({"auto_follow_up": False}, {"start": "2026-10-01"}):
        item.request_safe_params = {**original, **change}
        session.commit()
        assert handler.follow_up() == 0
    item.request_safe_params = original
    waiting.error_code = "WFS_REPORT_SUBMIT_PENDING_REVIEW"
    session.commit()
    assert handler.follow_up() == 0
    waiting.error_code = None
    session.commit()

    def unavailable(_):
        raise RuntimeError

    broken = WalmartWfsFeeReportsHandler(session, dispatch=unavailable, clock=Clock(NOW))
    assert broken.follow_up() == 0
    assert waiting.dispatch_token is None and waiting.remote_failures == 0
    # Exercise the real minute tick without dispatching any other integration or using Redis.
    from contextlib import nullcontext
    from types import SimpleNamespace

    from app.modules.integration_sync import tasks

    scheduler = SimpleNamespace(
        recover_expired_runs=lambda: None,
        create_due_runs=lambda: [],
        recoverable_queued_run_ids=lambda: [],
    )
    monkeypatch.setattr(tasks, "get_session_factory", lambda: lambda: nullcontext(session))
    monkeypatch.setattr(tasks, "IntegrationSchedulerService", lambda db: scheduler)
    monkeypatch.setattr(tasks, "integration_sync_execution_queue_enabled", lambda: False)
    monkeypatch.setattr("app.modules.ads_billing.publish.recover_handoffs", lambda db: None)
    monkeypatch.setattr("app.modules.wfs_fees.tasks.dispatch_step", sent.append)
    monkeypatch.setattr(
        "app.modules.integration_sync.handlers.walmart_wfs_fee_reports.datetime",
        SimpleNamespace(now=lambda tz: NOW),
    )
    tasks.scheduler_tick.run()
    assert {s.job_id for s in sent} == {j.id for j in jobs}
    assert handler.follow_up() == 0


def test_settlement_dst():
    selection = bf.Selection(store_ids=[A], settlement={"start": "2026-03-08", "end": "2026-03-08"})
    with pytest.raises(ApiError):
        bf.ranges(selection, datetime(2026, 3, 9, 6, 59, tzinfo=UTC))
    assert bf.ranges(selection, datetime(2026, 3, 9, 7, tzinfo=UTC))[0][1] == date(2026, 3, 8)


@pytest.mark.parametrize("settlement_end", ["2026-11-14", "2026-11-30"])
def test_cn2501_api_worker_and_revocation(session, settings, monkeypatch, settlement_end):  # noqa: F811
    monkeypatch.setattr(router, "utc_now", lambda: NOW)
    monkeypatch.setattr("app.modules.integration_sync.service.utc_now", lambda: NOW)
    cfg = _register(session, schedule=False)
    storage_bill(session, A)
    user = 79821453
    role = uuid4()
    session.execute(
        text("""insert into app_users(id,username,password_hash,is_active,is_super_admin,
        display_name,created_at,updated_at)
        values (:uid,'wfs-fixture','unused',1,0,'test',now(),now())"""),
        {"uid": user},
    )
    session.execute(
        text("""insert into app_roles(id,role_key,name,is_system,created_at,updated_at)
        values (:id,'test-wfs-scoped','test',0,now(),now())"""),
        {"id": role},
    )
    session.execute(
        text("insert into app_user_roles(user_id,role_id,created_at) values (:uid,:id,now())"),
        {"uid": user, "id": role},
    )
    session.execute(
        text(
            "insert into app_role_permissions(role_id,permission_key,created_at) "
            "values (:id,:permission,now())"
        ),
        {"id": role, "permission": EXECUTE},
    )
    scope_sql = text(
        "insert into app_user_data_scopes (user_id,scope_type,scope_value,created_at) "
        "values (:uid,:kind,:val,now())"
    )
    session.execute(
        scope_sql,
        [
            {"uid": user, "kind": "store", "val": A},
            {"uid": user, "kind": "source_account", "val": cfg.source_account_ref},
        ],
    )
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared-coexist")
    monkeypatch.setenv("FINANCE_WFS_REPORT_STORES", "CN2501,HK2612")
    monkeypatch.setenv("SZZSBJ_FINANCE_WALMART_GATEWAY_WFS", "CN2501,HK2612")
    import json

    monkeypatch.setenv("SZZSBJ_WALMART_SCF_STORE_ID_MAP", json.dumps({A: "CN2501", B: "HK2612"}))
    app = create_app()
    principal = Principal(
        user_id=str(user),
        permissions=frozenset({EXECUTE, "integrations:read", "page:data-center:task-center:view"}),
    )
    app.dependency_overrides[get_optional_principal] = lambda: principal
    app.dependency_overrides[get_db_session] = lambda: session
    dispatched = []
    monkeypatch.setattr(router, "_dispatch", dispatched.append)
    client = TestClient(app)
    base = f"/api/integrations/sync-configs/{cfg.id}/"

    def names(db, ids, *, source_account_ref):
        assert set(ids) == {A} and source_account_ref == "primary"
        return {A: "CN2501-测试店"}

    monkeypatch.setattr(bf, "store_names", names)
    available = client.get(base + "wfs-report-options").json()["data"]
    assert available["stores"] == {A: "CN2501"}
    assert available["store_names"] == {A: "CN2501-测试店"}
    assert available["storage_periods"] == [
        dict(store_id=A, start="2026-11-14", end="2026-11-27", state="missing")
    ]
    request = {
        "store_ids": [A],
        "settlement": {"start": "2026-11-01", "end": settlement_end},
        "storage_periods": [dict(store_id=A, start="2026-11-14", end="2026-11-27")],
    }

    def preview(body):
        return client.post(base + "wfs-report-preview", json=body)

    assert preview({**request, "store_ids": [A, B]}).status_code == 403
    assert (
        preview(
            {**request, "storage_periods": [dict(store_id=A, start="2026-11-01", end="2026-11-30")]}
        ).status_code
        == 422
    )
    assert client.post(base + "run", json={"reason": "test"}).status_code == 409
    rows = preview(request).json()["data"]
    assert [(r["end"], r["action"]) for r in rows] == [
        (settlement_end, "check_provider"),
        ("2026-11-27", "check_provider"),
    ]
    confirmed = [{k: v for k, v in row.items() if k != "action"} for row in rows]
    body = {**request, "reason": "11月费用明细试点", "confirmed": confirmed}

    def submit():
        return client.post(base + "wfs-report-backfill", json=body)

    assert (
        client.post(
            base + "wfs-report-backfill", json={**body, "confirmed": confirmed[:1]}
        ).status_code
        == 409
    )
    other = _job(session, store=B)
    unrelated = _job(session, report_type="REVIEW_ACCELERATOR", store=A, store_code="CN2501")
    clock = Clock(NOW)
    sends = []

    class TestHandler(WalmartWfsFeeReportsHandler):
        def __init__(self, db, *, heartbeat):
            super().__init__(db, dispatch=sends.append, clock=clock)

    monkeypatch.setattr(execution, "WalmartWfsFeeReportsHandler", TestHandler)
    monkeypatch.setattr(execution, "utc_now", clock)
    monkeypatch.setattr(execution, "integration_sync_execution_queue_enabled", lambda: False)

    def execute(run):
        execution.SyncRunExecutionService(session).execute(run.id)
        return run.status

    def get_run(resp):
        assert resp.status_code == 202, resp.text
        return session.get(IntegrationSyncRun, UUID(resp.json()["data"]["run_id"]))

    body["idempotency_key"] = str(uuid4())
    first = get_run(submit())
    assert get_run(submit()).id == first.id
    body.pop("idempotency_key")
    revoke = text("delete from app_user_data_scopes where user_id=:uid and scope_type='store'")
    session.execute(revoke, {"uid": user})
    session.commit()
    assert submit().status_code == 403
    assert execute(first) == "failed" and first.error_code == "DATA_SCOPE_DENIED" and not sends

    def retry():
        return client.post(
            f"/api/integrations/sync-runs/{first.id}/retry", json={"reason": "合成重试"}
        )

    assert retry().status_code == 403
    session.execute(scope_sql, {"uid": user, "kind": "store", "val": A})
    run = get_run(retry())
    assert run.retry_of_run_id == first.id
    assert bf.snapshot(session, run) == bf.snapshot(session, first)
    assert execute(run) == "succeeded"
    assert len(sends) == 1 and sends[0].job_id != other.id
    detail = f"/api/integrations/sync-runs/{run.id}"

    def reports():
        res = client.get(detail)
        assert res.status_code == 200, res.text
        return res.json()["data"]["wfs_reports"]

    assert reports() is None
    session.execute(
        text(
            "insert into app_role_permissions(role_id,permission_key,created_at) "
            "values (:id,'page:data-center:task-center:view',now())"
        ),
        {"id": role},
    )
    session.commit()
    job = session.get(WalmartWfsReportJob, sends[0].job_id)
    job.walmart_status = "READY"
    session.commit()
    assert sum(r["download_ready"] for r in reports()) == 1
    job.walmart_status = None
    job.error_code = "WFS_REPORT_HTTP_400"
    session.commit()
    progress = reports()
    assert len(progress) == 2 and {r["store_code"] for r in progress} == {"CN2501"}
    assert [r["error_code"] for r in progress].count("WFS_REPORT_HTTP_400") == 1
    for url, field in [("sync-runs", "items"), ("sync-tasks/dashboard", "latest_runs")]:
        response = client.get("/api/integrations/" + url)
        assert response.status_code == 200, response.text
        assert (
            next(r for r in response.json()["data"][field] if r["id"] == str(run.id))["wfs_reports"]
            == progress
        )
    job.error_code = None
    session.commit()
    assert set(dispatched) == {first.id, run.id}
    walmart = RoutedWalmart()
    context = _ctx(settings, walmart, clock)
    claim = sends.pop()
    session.execute(revoke, {"uid": user})
    session.commit()
    assert steps.run_step(session, claim.job_id, claim.token, context) == "paused"
    assert not walmart.calls
    assert reports() is None
    session.execute(scope_sql, {"uid": user, "kind": "store", "val": A})
    session.commit()
    follower = WalmartWfsFeeReportsHandler(session, clock=clock, dispatch=sends.append)
    cfg.is_enabled = False
    session.commit()
    clock.now += timedelta(minutes=15)
    assert follower.follow_up() == 0 and not sends
    cfg.is_enabled = True
    session.commit()
    for _ in range(14):
        clock.now += timedelta(minutes=15)
        follower.follow_up()
        for claim in sends:
            assert claim.job_id != other.id
            steps.run_step(session, claim.job_id, claim.token, context)
        sends.clear()
        if all(r["action"] == "imported" for r in preview(request).json()["data"]):
            break
    assert all(r["action"] == "imported" for r in preview(request).json()["data"])
    jobs = session.scalars(
        select(WalmartWfsReportJob).where(WalmartWfsReportJob.store_id == A)
    ).all()
    assert len(jobs) == 3
    assert {job.report_type for job in jobs if job.id != unrelated.id} == {
        "SETTLEMENT",
        "WFS_STORAGE_FEE",
    }
    assert {r["status"] for r in reports()} == {"imported"}
    assert follower.follow_up() == 0 and not sends
    assert set(dispatched) == {first.id, run.id}
    assert all(store == "CN2501" for store, _, _ in walmart.calls)
    assert len([k for _, k, _ in walmart.calls if k == "report_request_create"]) == 2
    assert other.status == "queued" and other.dispatch_token is None
    assert unrelated.status == "queued" and unrelated.dispatch_token is None


@pytest.mark.parametrize("other_is_schedule", [False, True])
def test_simultaneous_planners_share_one_active_report(session, other_is_schedule):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy.orm import Session

    from app.modules.wfs_fees.report_sync.schedule import schedule

    # Each connection needs a committed, independently disposable fixture.
    # No test business rows or locks are shared with the migrated public schema.
    engine = session.get_bind().engine
    schema = "wfs_fixture_" + uuid4().hex
    relation = uuid4()
    with engine.begin() as conn:
        conn.execute(text(f"create schema {schema}"))
        conn.execute(
            text(
                f"create table {schema}.mart_walmart_bill_periods "
                "(like public.mart_walmart_bill_periods)"
            )
        )
        conn.execute(
            text(
                f"create table {schema}.raw_walmart_wfs_fee_files "
                "(like public.raw_walmart_wfs_fee_files)"
            )
        )
        conn.execute(
            text(f"create table {schema}.gov_integration_interfaces (id uuid primary key)")
        )
        conn.execute(
            text(f"insert into {schema}.gov_integration_interfaces values (:id)"), {"id": relation}
        )
        conn.execute(
            text(
                f"create table {schema}.ops_walmart_wfs_report_jobs "
                "(like public.ops_walmart_wfs_report_jobs including all)"
            )
        )
    target = bf.Target(
        store_id=A,
        store_code="CN2501",
        report_type="SETTLEMENT",
        start="2026-11-07",
        end="2026-12-21",
    )
    barrier = Barrier(2)

    def plan_one(automatic):
        with Session(engine) as db, db.begin():
            db.execute(text(f"set local search_path to {schema}"))
            barrier.wait(timeout=10)
            bf.lock_planning(db, relation)
            if automatic:
                schedule(db, NOW, {A: "CN2501"})
            else:
                run = IntegrationSyncRun(id=uuid4(), requested_by="test")
                bf.prepare_jobs(db, run, [target], NOW)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(plan_one, [False, other_is_schedule]))
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text(
                        f"select count(*) from {schema}.ops_walmart_wfs_report_jobs "
                        "where report_type='SETTLEMENT'"
                    )
                )
                == 1
            )
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"drop schema {schema} cascade"))


def test_conflicting_period_stops_the_whole_selection(session):  # noqa: F811
    storage_bill(session, A)
    old = _job(
        session,
        report_type="WFS_STORAGE_FEE",
        store_code="CN2501",
        period=(date(2026, 11, 1), date(2026, 11, 30)),
    )
    selected = [
        bf.Target(
            store_id=A,
            store_code="CN2501",
            report_type="SETTLEMENT",
            start="2026-11-01",
            end="2026-11-30",
        ),
        bf.Target(
            store_id=A,
            store_code="CN2501",
            report_type="WFS_STORAGE_FEE",
            start="2026-11-14",
            end="2026-11-27",
        ),
    ]
    assert bf.decide(session, selected[1])[0].action == "conflict"
    with pytest.raises(ApiError) as caught, session.begin_nested():
        bf.prepare_jobs(session, IntegrationSyncRun(id=uuid4(), requested_by="test"), selected, NOW)
    assert caught.value.code == "WFS_REPORT_PREVIEW_CHANGED"
    assert session.scalars(select(WalmartWfsReportJob)).all() == [old]
    historic = _job(
        session,
        period=(date(2026, 11, 1), date(2026, 11, 30)),
        store_code="CN2501",
        status="imported",
        created_at=NOW - timedelta(days=120),
    )
    row, chosen = bf.decide(session, selected[0])
    assert row.action == "imported" and chosen.id == historic.id


@pytest.mark.parametrize(
    ("env", "error"),
    [
        ({}, "WFS_REPORT_ALLOWLIST_EMPTY"),
        ({"FINANCE_WFS_REPORT_STORES": "CN2501"}, "WFS_REPORT_ALLOWLIST_EMPTY"),
        (
            {
                "FINANCE_WFS_REPORT_STORES": "CN2501",
                "SZZSBJ_FINANCE_WALMART_GATEWAY_WFS": "CN2501",
            },
            "WFS_REPORT_MAPPING_MISSING",
        ),
        (
            {"SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE": "protected-shared"},
            "WFS_REPORT_MAPPING_MISSING",
        ),
    ],
)
def test_route_diagnostics(env, error):
    assert bf.store_route.runnable_stores(env) == ({}, error)


def test_incomplete_provider_listing_never_creates_another_report(session, settings, monkeypatch):  # noqa: F811
    from tests.modules.wfs_fees.test_report_sync_postgresql import _Result

    job = _job(session, store_code="CN2501", last_run_id=uuid4())
    monkeypatch.setattr(bf, "scoped_step_block", lambda _session, _job: None)
    calls = []

    def walmart(store, operation, **kwargs):
        calls.append((store, operation))
        return _Result(200, {"requests": [], "nextCursor": "fixture"})

    [claim] = steps.claim_due(session, NOW, job_ids=[job.id])
    session.commit()
    assert (
        steps.run_step(session, job.id, claim.token, _ctx(settings, walmart, Clock(NOW)))
        == "failed"
    )
    assert job.error_code == "WFS_REPORT_LIST_INCOMPLETE"
    assert calls == [("CN2501", "report_requests_list")]
    target = bf.Target(
        store_id=A,
        store_code="CN2501",
        report_type="SETTLEMENT",
        start=job.period_start,
        end=job.period_end,
    )
    assert bf.decide(session, target)[0].action == "review"


def _storage_file(session, store, start, end, status="parsed"):
    from app.modules.wfs_fees.models import WalmartWfsFeeFile

    session.add(
        WalmartWfsFeeFile(
            source_account_ref="primary",
            store_id=store,
            origin="history",
            fee_source="storage",
            file_name="fixture.csv",
            sha256=uuid4().hex * 2,
            period_start=date.fromisoformat(start),
            period_end=date.fromisoformat(end),
            status=status,
            actor="test",
            created_at=NOW,
            storage_path="synthetic",
        )
    )
    session.flush()


def test_long_and_adjacent_storage_periods(session):  # noqa: F811
    from app.modules.wfs_fees.report_sync.schedule import schedule
    from app.modules.wfs_fees.report_sync.storage_periods import states

    storage_bill(session, A, start="2026-10-03", stop="2026-11-14")
    storage_bill(session, A, B)
    storage_bill(session, A, start="2026-11-28", stop="2026-12-12")
    storage_bill(session, A, start="2026-12-12", stop="2026-12-26")
    _storage_file(session, A, "2026-10-03", "2026-10-16")
    _storage_file(session, A, "2026-10-17", "2026-10-30")
    _storage_file(session, A, "2026-10-31", "2026-11-13")
    _storage_file(session, A, "2026-11-14", "2026-11-27", "rejected")
    _storage_file(session, B, "2026-11-14", "2026-11-20")
    windows = states(session, [A, B], NOW.date())
    assert windows == {
        (A, date(2026, 10, 3), date(2026, 11, 13)): "covered",
        (A, date(2026, 11, 14), date(2026, 11, 27)): "missing",
        (B, date(2026, 11, 14), date(2026, 11, 27)): "partial",
        (A, date(2026, 11, 28), date(2026, 12, 11)): "missing",
    }
    stores = {A: "CN2501", B: "HK2612"}
    # The auto planner uses the remaining dates, including gaps in a partial payout.
    _storage_file(session, B, "2026-10-31", "2026-11-13")
    planned = schedule(session, NOW, stores)
    assert [
        (p.store_id, p.period_start, p.period_end)
        for p in planned
        if p.report_type == "WFS_STORAGE_FEE"
    ] == [(A, date(2026, 11, 14), date(2026, 11, 20)), (B, date(2026, 11, 21), date(2026, 11, 27))]
    assert schedule(session, NOW, stores) == []


def test_upload_before_dispatch_skips_provider(session, settings):  # noqa: F811
    job = _job(session, report_type="WFS_STORAGE_FEE")
    [claim] = steps.claim_due(session, NOW, job_ids=[job.id])
    session.commit()
    _storage_file(session, A, job.period_start.isoformat(), job.period_end.isoformat())
    walmart = RoutedWalmart()
    assert (
        steps.run_step(session, job.id, claim.token, _ctx(settings, walmart, Clock(NOW)))
        == "imported"
    )
    assert not walmart.calls


def test_only_unambiguous_bill_range_can_replace_missing_summary(session):  # noqa: F811
    from app.modules.walmart_bills.models import WalmartBillLine
    from app.modules.wfs_fees.report_sync.storage_periods import actual
    from tests.modules.wfs_fees.test_postgresql import _bill

    _bill(
        session,
        "fixture",
        "2026-12-15",
        "2026-11-26",
        "2026-12-11",
        [("WFS StorageFee", "2026-12-04", "-1"), ("WFS StorageFee", "2026-12-11", "-2")],
    )
    session.flush()
    assert actual(session, [A], NOW.date()) == {}
    lines = session.scalars(
        select(WalmartBillLine).where(WalmartBillLine.report_key == "fixture")
    ).all()
    for line in lines:
        line.extra_fields = {"periodRange": "2026-11-28-2026-12-12"}
    session.flush()
    assert actual(session, [A], NOW.date()) == {A: {(date(2026, 11, 28), date(2026, 12, 11))}}
    lines[0].extra_fields = {"periodRange": "2026-11-27-2026-12-12"}
    session.flush()
    assert actual(session, [A], NOW.date()) == {}


def test_schedule_log_separates_step_from_scoped_batch(session, monkeypatch):  # noqa: F811
    from app.modules.integration_sync.models import IntegrationSyncRunEvent
    from app.modules.integration_sync.service import IntegrationSyncService
    from app.modules.wfs_fees.models import WalmartWfsFeeFile
    from app.modules.wfs_fees.report_sync import progress

    cfg = _register(session, schedule=True)
    run = IntegrationSyncRun(
        config_id=cfg.id,
        interface_id=cfg.interface_id,
        provider="walmart",
        interface_key="walmartWfsFeeReports",
        source_account_ref=cfg.source_account_ref,
        trigger_type="schedule",
        status="queued",
        idempotency_key=f"wfs-{uuid4()}",
        queued_at=NOW,
    )
    session.add(run)
    a = _job(session, store=A, status="imported", finished_at=NOW)
    b = _job(session, store=B, status="submitted", walmart_status="READY")
    _job(session, store=B, status="failed", created_at=NOW - timedelta(days=5))
    _job(session, store=A, status="failed", origin="manual")
    file = WalmartWfsFeeFile(
        source_account_ref=a.source_account_ref,
        store_id=A,
        fee_source="settlement",
        origin="sync",
        file_name="test.csv",
        sha256="1" * 64,
        storage_path="synthetic",
        status="parsed",
        actor="test",
        rows_new=0,
        rows_duplicate=12,
        row_count=12,
    )
    session.add(file)
    session.flush()
    a.file_ids = [str(file.id)]
    session.add(
        IntegrationSyncRunEvent(
            run_id=run.id,
            sequence_no=1,
            event_type="report_jobs_resolved",
            message_code="WFS_REPORT_JOBS_RESOLVED",
            safe_details={"job_ids": [str(a.id)]},
            occurred_at=NOW,
        )
    )
    session.flush()

    def read(scope):
        monkeypatch.setattr(progress, "store_grants", lambda *args: scope)
        return IntegrationSyncService(session)._read_runs([run], "101")[0]

    row = read({"*"})
    assert len(row.wfs_reports) == 1
    assert row.wfs_reports[0].rows_new == 0 and row.wfs_reports[0].rows_duplicate == 12
    assert len(row.wfs_batch_reports) == 2
    assert any(r.store_code == b.store_code and r.download_ready for r in row.wfs_batch_reports)
    assert len(read({A}).wfs_batch_reports) == 1
    assert read({B}).wfs_batch_reports is None
    run.trigger_type = "manual"
    assert read({"*"}).wfs_batch_reports is None
