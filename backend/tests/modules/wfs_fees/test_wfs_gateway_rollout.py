from datetime import timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import sessionmaker

from app.db import session as database
from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.gateway import GatewayError
from app.integrations.walmart.unified_api import reviewed_registry
from app.modules.walmart_scf import persistence
from app.modules.wfs_fees.report_sync import receipt, review_accelerator, store_route
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    T0,
    Clock,
    _ctx,
    _job,
    _requested,
    _Result,
    _tick,
)
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    session as session,
)
from tests.modules.wfs_fees.test_report_sync_postgresql import (
    settings as settings,
)

CODE = "CN9901"


@pytest.mark.parametrize("strict", [True, False])
def test_wfs_selected_store_does_not_require_ssh_or_legacy_allowlist(monkeypatch, strict):
    monkeypatch.setattr(
        store_route, "reviewed_store_id_map", lambda env: {"1": CODE, "2": "CN9902"}
    )
    env = {
        "SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE": "protected-shared"
        if strict
        else "protected-shared-coexist",
        "SZZSBJ_WALMART_GATEWAY_AUTHORIZATION": "all-authorized-v3",
        "SZZSBJ_WALMART_AUTO_APPROVAL_STORES": CODE,
        "SZZSBJ_FINANCE_WALMART_GATEWAY_WFS": "" if strict else CODE,
    }
    assert store_route.runnable_stores(env) == ({"1": CODE}, None)
    env["SZZSBJ_WALMART_AUTO_APPROVAL_STORES"] = "CN9902"
    assert "1" not in store_route.eligible_stores(env)


@pytest.fixture
def shared(monkeypatch):
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared-coexist")
    monkeypatch.setenv("SZZSBJ_FINANCE_WALMART_GATEWAY_WFS", CODE)
    assert not hasattr(store_route, "_gateway")
    monkeypatch.setattr(database, "get_session_factory", lambda: Mock())
    gateway = Mock(stores=frozenset({CODE}))
    monkeypatch.setattr(persistence, "build_production_gateway", lambda factory: gateway)
    return gateway


def test_shared_wfs_receipt_and_replay(session, settings, shared):  # noqa: F811
    clock = Clock(T0)
    ctx = _ctx(settings, store_route.production_call(), clock)
    job = _job(session, store_code=CODE)
    ledger = persistence.DbWriteLedger(
        sessionmaker(bind=session.get_bind(), join_transaction_mode="create_savepoint")
    )
    key = receipt.reference(job)

    def invoke(code, op, *, params, body, actor, **kwargs):
        assert actor.uid == "walmart-finance-wfs" and code == CODE
        if op == "report_requests_list":
            assert params == {"reportType": job.report_type}
            return _Result(200, {"requests": []})
        if op == "report_request_status_get":
            return _Result(200, {"requestId": "test-id", "requestStatus": "READY"})
        assert op == "report_request_create"
        assert key == kwargs["approval_ref"] == kwargs["idempotency_key"] == job.submission_ref
        req = reviewed_registry().prepare(op, params=params, body=body, allow_writes=True)
        digest = sha256_hex(
            {
                "method": req.method,
                "path": req.path,
                "params": dict(req.params or {}),
                "body": req.body,
            }
        )
        ledger.begin(
            key,
            store_code=code,
            operation_key=op,
            actor_uid=actor.uid,
            approval_ref=key,
            request_sha256=digest,
        )
        ledger.finish(
            key, outcome="unknown", status_code=200, error_code="WALMART_REPORT_RECEIPT_PENDING"
        )
        return _Result(200, {"requestId": "test-id", "requestStatus": "READY"})

    shared.call.side_effect = invoke
    assert _tick(session, ctx, clock) == ["submitted"]
    assert ledger.status(key) == "unknown"
    clock.now += timedelta(minutes=6)
    assert _tick(session, ctx, clock) == ["ready"]
    assert ledger.status(key) == "ok"
    assert [call.args[1] for call in shared.call.call_args_list] == [
        "report_requests_list",
        "report_request_create",
        "report_request_status_get",
    ]


def test_pre_migration_request_only_polls(session, settings, shared):  # noqa: F811
    job = _job(session, store_code=CODE, status="submitted", request_id="prior", submitted_at=T0)
    shared.call.return_value = _Result(200, {"requestId": "prior", "requestStatus": "READY"})
    clock = Clock(T0)
    assert _tick(session, _ctx(settings, store_route.production_call(), clock), clock) == ["ready"]
    assert job.submission_ref is None
    assert (
        shared.call.call_count == 1 and shared.call.call_args.args[1] == "report_request_status_get"
    )


@pytest.mark.parametrize(
    "error,outcome",
    [
        ("WALMART_WRITE_PENDING_REVIEW", "pending_review"),
        ("WALMART_WRITE_ALREADY_DONE", "pending_review"),
        ("WALMART_WRITE_PAYLOAD_CHANGED", "failed"),
        ("WALMART_LEDGER_KEY_REUSED", "failed"),
    ],
)
def test_gateway_conflicts(session, settings, shared, error, outcome):  # noqa: F811
    clock = Clock(T0)
    job = _job(session, store_code=CODE)
    shared.call.side_effect = [_Result(200, {"requests": []}), GatewayError(error)]
    assert _tick(session, _ctx(settings, store_route.production_call(), clock), clock) == [outcome]
    assert shared.call.call_count == 2
    if error == "WALMART_WRITE_PENDING_REVIEW":
        assert job.submit_attempts == 0 and job.submission_ref is None


def test_review_payload_cursor():
    page = Mock(
        side_effect=[
            _Result(200, {"payload": {"items": [{"itemId": "a"}], "nextScrollId": "next"}}),
            _Result(200, {"payload": {"items": [{"itemId": "b"}]}}),
        ]
    )
    rows = review_accelerator.collect(page, ["ENROLLED"], max_pages=3)
    assert [row["itemId"] for row in rows] == ["a", "b"]
    assert page.call_args.args == ("ENROLLED", "next")


def test_shared_unknown_never_resubmits_or_returns_to_ssh(session, settings, shared, monkeypatch):  # noqa: F811
    clock = Clock(T0)
    job = _job(session, store_code=CODE)
    ctx = _ctx(settings, store_route.production_call(), clock)
    shared.call.side_effect = [
        _Result(200, {"requests": []}),
        GatewayError("WALMART_GATEWAY_UNAVAILABLE"),
        _Result(200, {"requests": [], "nextCursor": "more"}),
    ]
    _tick(session, ctx, clock)
    assert job.submission_ref == receipt.reference(job)
    assert job.walmart_status == "SUBMIT_UNKNOWN"
    clock.now += timedelta(hours=2)
    monkeypatch.delenv("SZZSBJ_FINANCE_WALMART_GATEWAY_WFS")
    assert _tick(session, ctx, clock) == ["paused"]
    monkeypatch.setenv("SZZSBJ_FINANCE_WALMART_GATEWAY_WFS", CODE)
    clock.now += timedelta(minutes=10)
    assert _tick(session, ctx, clock) == ["failed"]
    assert job.error_code == "WFS_REPORT_LIST_INCOMPLETE"
    assert [c.args[1] for c in shared.call.call_args_list].count("report_request_create") == 1


def test_shared_review_and_download_use_gateway(shared):
    call = store_route.production_call()
    call(CODE, "report_download", params={"requestId": "previous"})
    call(
        CODE,
        "review_accelerator_items",
        params={"scrollId": "*"},
        body={"filter": {"itemStatus": "ENROLLED", "dateRange": "7DAYS"}},
    )
    assert [c.args[1] for c in shared.call.call_args_list] == [
        "report_download",
        "review_accelerator_items",
    ]
    shared.call.side_effect = GatewayError("WALMART_PERMISSION_DENIED")
    with pytest.raises(GatewayError, match="WALMART_PERMISSION_DENIED"):
        call(CODE, "report_download", params={"requestId": "previous"})


@pytest.mark.parametrize("kind", ["SETTLEMENT", "WFS_STORAGE_FEE"])
def test_list_400_retry_uses_default_window_and_reuses_without_post(
    session, settings, shared, kind
):  # noqa: F811
    from datetime import date, datetime, timezone

    period = (date(2026, 11, 1), date(2026, 11, 30))
    clock = Clock(datetime(2026, 12, 22, 14, 6, 34, 123456, tzinfo=timezone(timedelta(hours=8))))
    job = _job(session, report_type=kind, period=period, store_code=CODE)
    context = _ctx(settings, store_route.production_call(), clock)
    existing = _requested("existing-id", period, "READY", clock.now - timedelta(hours=1))
    shared.call.side_effect = [_Result(400, {}), _Result(200, {"requests": [existing]})]
    assert _tick(session, context, clock) == ["remote_failure"]
    assert job.error_code == "WFS_REPORT_HTTP_400" and job.submit_attempts == 0
    assert shared.call.call_args.kwargs["params"] == {"reportType": kind}
    clock.now += timedelta(minutes=6)
    assert _tick(session, context, clock) == ["reused"]
    assert job.request_id == "existing-id" and job.error_code is None
    assert [c.args[1] for c in shared.call.call_args_list] == ["report_requests_list"] * 2


@pytest.mark.parametrize("total", [1, "1", None, "invalid"])
def test_shared_partial_list_blocks_submission(session, settings, shared, total):  # noqa: F811
    clock = Clock(T0)
    job = _job(session, store_code=CODE)
    shared.call.return_value = _Result(200, {"requests": [], "totalCount": total})
    assert _tick(session, _ctx(settings, store_route.production_call(), clock), clock) == ["failed"]
    assert job.error_code == "WFS_REPORT_LIST_INCOMPLETE"
    assert job.submit_attempts == 0 and job.submission_ref is None
    assert [c.args[1] for c in shared.call.call_args_list] == ["report_requests_list"]


@pytest.mark.parametrize("count", [1, 2])
def test_shared_storage_retry_checks_list_before_new_post(session, settings, shared, count):  # noqa: F811
    from datetime import date

    clock = Clock(T0)
    ctx = _ctx(settings, store_route.production_call(), clock)
    period = (date(2026, 11, 1), date(2026, 11, 30))
    submitted = T0 - timedelta(hours=1)
    job = _job(
        session,
        "WFS_STORAGE_FEE",
        period,
        store_code=CODE,
        status="submitted",
        request_id="expired",
        submitted_at=submitted,
        last_post_at=submitted,
        submit_attempts=1,
    )
    old_key = receipt.reference(job)
    old = _requested("expired", period, "READY", submitted)
    shared.call.side_effect = [
        _Result(200, {"requestId": "expired", "requestStatus": "RECEIVED"}),
        _Result(200, {"requests": [old], "totalCount": count}),
        _Result(200, {"requestId": "replacement", "requestStatus": "RECEIVED"}),
    ]
    assert _tick(session, ctx, clock) == ["generation_retry"]
    outcome = _tick(session, ctx, clock)
    calls = shared.call.call_args_list
    assert calls[1].args[1] == "report_requests_list"
    assert calls[1].kwargs["params"] == {"reportType": "WFS_STORAGE_FEE"}
    if count == 2:
        assert outcome == ["failed"] and job.error_code == "WFS_REPORT_LIST_INCOMPLETE"
        assert len(calls) == 2 and job.submit_attempts == 1
    else:
        assert outcome == ["submitted"] and job.request_id == "replacement"
        assert len(calls) == 3 and calls[2].args[1] == "report_request_create"
        assert calls[2].kwargs["idempotency_key"] == job.submission_ref != old_key
        assert job.submit_attempts == 2


def test_no_route_never_invokes_gateway(shared, monkeypatch):
    monkeypatch.delenv("SZZSBJ_FINANCE_WALMART_GATEWAY_WFS")
    with pytest.raises(GatewayError):
        store_route.production_call()(CODE, "report_requests_list")
    shared.call.assert_not_called()


@pytest.mark.parametrize("old", [True, False])
def test_unresolved_intent_never_reposts(session, settings, shared, old):  # noqa: F811
    clock = Clock(T0)
    job = _job(session, store_code=CODE)
    job.last_post_at = T0 - timedelta(hours=3)
    job.walmart_status = "SUBMIT_UNKNOWN"
    if not old:
        job.submission_ref = receipt.reference(job)
    session.commit()
    shared.call.return_value = _Result(200, {"requests": []})
    assert _tick(session, _ctx(settings, store_route.production_call(), clock), clock) == [
        "pending_review"
    ]
    assert [c.args[1] for c in shared.call.call_args_list] == ["report_requests_list"]


@pytest.mark.parametrize("marker", ["intent", "request", "cross_store", "broken", "throttle"])
def test_migration_fences(session, settings, shared, marker):  # noqa: F811
    clock = Clock(T0)
    job = _job(session, store_code=CODE)
    ctx = _ctx(settings, store_route.production_call(), clock)
    shared.call.return_value = _Result(200, {"requests": []})
    if marker == "intent":
        job.last_post_at = T0 - timedelta(hours=3)
        job.submit_attempts = 1
        assert _tick(session, ctx, clock) == ["pending_review"]
    elif marker == "request":
        job.request_id = "prior"
        assert _tick(session, ctx, clock) == ["reused"]
        assert job.status == "submitted" and job.request_id == "prior"
        shared.call.assert_not_called()
    elif marker == "throttle":
        shared.call.side_effect = [
            _Result(200, {"requests": []}),
            _Result(429),
            _Result(200, {"requests": []}),
        ]
        assert _tick(session, ctx, clock) == ["rate_limited"]
        clock.now += timedelta(hours=2)
        assert _tick(session, ctx, clock) == ["pending_review"]
        assert [c.args[1] for c in shared.call.call_args_list].count("report_request_create") == 1
        return
    else:
        bad = {"storeCode": "HK0000", "requestId": "other"} if marker == "cross_store" else {}
        shared.call.return_value = _Result(200, {"requests": [bad]})
        assert _tick(session, ctx, clock) == ["remote_failure"]
    assert all(c.args[1] != "report_request_create" for c in shared.call.call_args_list)


@pytest.mark.parametrize("status", ["READY", "INPROGRESS"])
def test_storage_timeout_reuses_other_request(session, settings, shared, status):  # noqa: F811
    clock = Clock(T0)
    ctx = _ctx(settings, store_route.production_call(), clock)
    submitted = T0 - timedelta(hours=2)
    job = _job(
        session,
        "WFS_STORAGE_FEE",
        store_code=CODE,
        status="submitted",
        request_id="expired",
        submitted_at=submitted,
        last_post_at=submitted,
        submit_attempts=1,
    )
    period = job.period_start, job.period_end
    requests = [
        _requested("expired", period, "READY", submitted),
        _requested("second", period, status, T0 - timedelta(minutes=40)),
        dict(_requested("wrong-type", period, "READY", T0), reportType="SETTLEMENT"),
        _requested("wrong-range", (period[0], period[1] - timedelta(days=1)), "READY", T0),
    ]
    shared.call.side_effect = [
        _Result(200, {"requestId": "expired", "requestStatus": "INPROGRESS"}),
        _Result(200, {"requests": requests, "totalCount": len(requests)}),
    ]
    assert _tick(session, ctx, clock) == ["generation_retry"]
    assert _tick(session, ctx, clock) == ["reused"]
    assert job.request_id == "second" and job.submit_attempts == 1
    assert [c.args[1] for c in shared.call.call_args_list] == [
        "report_request_status_get",
        "report_requests_list",
    ]


@pytest.mark.parametrize("outcome", ["provider_error", "failed", "unknown", "attempting", None])
def test_deferral_preserves_ledger_evidence(session, settings, shared, outcome):  # noqa: F811
    clock = Clock(T0)
    ctx = _ctx(settings, store_route.production_call(), clock)
    job = _job(
        session,
        store_code=CODE,
        last_post_at=T0 - timedelta(minutes=5),
        submit_attempts=1,
        walmart_status="SUBMIT_UNKNOWN",
    )
    key = job.submission_ref = receipt.reference(job)
    if outcome:
        session.add(
            persistence.WalmartWriteLedgerEntry(
                idempotency_key=key,
                approval_ref=key,
                store_code=CODE,
                operation_key="report_request_create",
                actor_uid=store_route.GATEWAY_ACTOR,
                request_sha256="0" * 64,
                outcome=outcome,
            )
        )
    session.commit()
    shared.call.side_effect = [
        _Result(200, {"requests": []}),
        _Result(200, {"requests": []}),
        _Result(200, {"requestId": "retry", "requestStatus": "RECEIVED"}),
    ]
    assert _tick(session, ctx, clock) == ["deferred_rate_window"]
    session.expire_all()
    assert job.submission_ref == key
    clock.now = job.next_action_at
    if outcome in {"failed", "provider_error"}:
        assert _tick(session, ctx, clock) == ["submitted"]
        assert job.request_id == "retry" and job.submit_attempts == 2
        assert shared.call.call_args.kwargs["idempotency_key"] == key
        assert ctx.calls.count("report_request_create") == 1
    else:
        assert _tick(session, ctx, clock) == ["pending_review"]
        assert job.submit_attempts == 1 and "report_request_create" not in ctx.calls


def test_settlement_waits_for_complete_utc_day(session, settings, shared):  # noqa: F811
    midnight = (T0 + timedelta(days=1)).replace(hour=0)
    clock = Clock(midnight - timedelta(seconds=1))
    ctx = _ctx(settings, store_route.production_call(), clock)
    job = _job(session, store_code=CODE, period=(T0.date() - timedelta(days=44), T0.date()))
    assert _tick(session, ctx, clock) == ["deferred_utc_window"]
    assert job.next_action_at == midnight and job.submit_attempts == 0
    assert job.submission_ref is None and not shared.call.called
    clock.now = midnight
    shared.call.side_effect = [
        _Result(200, {"requests": []}),
        _Result(200, {"requestId": "new1", "requestStatus": "RECEIVED"}),
    ]
    assert _tick(session, ctx, clock) == ["submitted"]
    assert job.submit_attempts == 1 and job.request_id == "new1"


@pytest.mark.parametrize("http_status", [400, 429])
def test_unproven_rejection_only_reads_back(session, settings, shared, http_status):  # noqa: F811
    clock = Clock(T0)
    ctx = _ctx(settings, store_route.production_call(), clock)
    job = _job(session, store_code=CODE, last_post_at=T0 - timedelta(hours=2), submit_attempts=1)
    key = job.submission_ref = receipt.reference(job)
    session.add(
        persistence.WalmartWriteLedgerEntry(
            idempotency_key=key,
            approval_ref=key,
            store_code=CODE,
            operation_key="report_request_create",
            actor_uid=store_route.GATEWAY_ACTOR,
            request_sha256="0" * 64,
            outcome="unknown",
            status_code=http_status,
        )
    )
    session.commit()
    shared.call.return_value = _Result(200, {"requests": []})
    assert _tick(session, ctx, clock) == ["pending_review"]
    assert job.next_action_at == T0 + timedelta(hours=1)
    assert job.submission_ref == key and job.submit_attempts == 1
    clock.now = job.next_action_at
    shared.call.return_value = _Result(
        200, {"requests": [_requested("found1", (job.period_start, job.period_end), "READY", T0)]}
    )
    assert _tick(session, ctx, clock) == ["reused"]
    assert job.request_id == "found1" and job.error_code is None
    assert ctx.calls == ["report_requests_list", "report_requests_list"]


@pytest.mark.parametrize("provider_delay", [0, 9])
def test_settlement_rate_uses_later_provider_submission(session, settings, shared, provider_delay):  # noqa: F811
    clock = Clock(T0)
    ctx = _ctx(settings, store_route.production_call(), clock)
    previous = (T0.date() - timedelta(days=12), T0.date() - timedelta(days=2))
    intent = T0 - timedelta(hours=1)
    _job(session, store_code=CODE, period=previous, status="imported", last_post_at=intent)
    job = _job(session, store_code=CODE)
    accepted = intent + timedelta(seconds=provider_delay)
    listed = _Result(200, {"requests": [_requested("prior", previous, "READY", accepted)]})
    shared.call.side_effect = [
        listed,
        listed,
        _Result(200, {"requestId": "next1", "requestStatus": "RECEIVED"}),
    ]
    assert _tick(session, ctx, clock) == ["deferred_rate_window"]
    assert job.next_action_at == accepted + timedelta(minutes=61)
    assert job.submit_attempts == 0 and ctx.calls == ["report_requests_list"]
    clock.now = job.next_action_at
    assert _tick(session, ctx, clock) == ["submitted"]
    assert job.request_id == "next1" and job.submit_attempts == 1


@pytest.mark.parametrize(
    "case", ["match", "empty", "wrong_store", "partial", "changed", "duplicate", "wrong_count"]
)
@pytest.mark.parametrize("kind", ["SETTLEMENT", "WFS_STORAGE_FEE"])
def test_recovers_bounded_history_only_when_complete(session, settings, shared, case, kind):
    from tests.modules.wfs_fees.test_report_sync_postgresql import OCT

    clock = Clock(T0)
    job = _job(session, store_code=CODE, report_type=kind)
    first = _requested("failed", OCT, "ERROR", T0 - timedelta(days=1))
    older = _requested("previous", OCT, "READY", T0 - timedelta(days=2))
    if case == "wrong_store":
        older["storeCode"] = "CN9902"
    if case == "empty":
        older["requestStatus"] = "ERROR"
    head = {"requests": [first], "totalCount": 2, "nextCursor": "more"}
    page = {"requests": [dict(first), older], "totalCount": 2}
    if case == "duplicate":
        page["requests"].append(older)
        page["totalCount"] = 3
    if case == "wrong_count":
        head["totalRecords"] = 3
    if case == "changed":
        page["requests"][0]["requestStatus"] = "READY"
    if case == "partial":
        page["nextCursor"] = "more"
    shared.call.side_effect = [
        _Result(200, head),
        _Result(200, page),
        _Result(200, {"requestId": "fresh", "requestStatus": "RECEIVED"}),
    ]
    outcome = _tick(session, _ctx(settings, store_route.production_call(), clock), clock)
    calls = shared.call.call_args_list
    if case == "wrong_count":
        assert outcome == ["failed"] and len(calls) == 1
        return
    assert calls[1].kwargs["params"] == {
        "reportType": kind,
        "requestSubmissionStartDate": "2026-12-04T02:00:00Z",
        "requestSubmissionEndDate": "2026-12-11T02:00:00Z",
    }
    if case == "match":
        assert outcome == ["reused"] and job.request_id == "previous"
        assert len(calls) == 2
    elif case == "empty":
        assert outcome == ["submitted"] and calls[2].args[1] == "report_request_create"
    else:
        assert outcome == ["failed"] and job.error_code == "WFS_REPORT_LIST_INCOMPLETE"
        assert len(calls) == 2


@pytest.mark.parametrize(
    "state,ledger,allowed",
    [("covered", None, True), ("missing", None, False), ("covered", "unknown", False)],
)
def test_prior_import_does_not_block_distinct_storage_period(
    session, settings, shared, monkeypatch, state, ledger, allowed
):
    from app.modules.wfs_fees.report_sync import storage_periods
    from tests.modules.wfs_fees.test_report_sync_postgresql import OCT

    clock = Clock(T0)
    prior = _job(
        session,
        report_type="WFS_STORAGE_FEE",
        store_code=CODE,
        status="imported",
        walmart_status="SUBMIT_UNKNOWN",
        last_post_at=T0 - timedelta(days=2),
        submit_attempts=1,
    )
    prior.submission_ref = receipt.reference(prior)
    _job(
        session,
        report_type="WFS_STORAGE_FEE",
        store_code=CODE,
        period=(OCT[1] + timedelta(days=1), OCT[1] + timedelta(days=14)),
    )
    session.commit()
    monkeypatch.setattr(
        storage_periods, "loaded_state", lambda db, sid, a, b: state if b == OCT[1] else "missing"
    )
    monkeypatch.setattr(receipt, "ledger_status", lambda db, j: ledger)
    shared.call.side_effect = [
        _Result(200, {"requests": []}),
        _Result(200, {"requestId": "later", "requestStatus": "RECEIVED"}),
    ]
    assert _tick(session, _ctx(settings, store_route.production_call(), clock), clock) == [
        "submitted" if allowed else "pending_review"
    ]
    assert prior.walmart_status == "SUBMIT_UNKNOWN"
    assert shared.call.call_count == (2 if allowed else 1)


@pytest.mark.parametrize(
    "case",
    [
        "separate",
        "overlap",
        "bad_hash",
        "recent",
        "same",
        "bad_new",
        "other_open",
        "covered",
        "unverified",
        "covered_overlap",
        "changed_files",
        "storage_after_import",
        "storage_without_import",
    ],
)
def test_pending_settlement_isolation(session, settings, shared, monkeypatch, case):  # noqa: F811
    from app.modules.wfs_fees.report_sync import schedule
    from app.modules.wfs_fees.report_sync.planner import settlement_window

    clock = Clock(T0)
    monkeypatch.setattr(persistence, "_now", clock)
    start, end = settlement_window(T0.date())
    period = (start - timedelta(days=31), start - timedelta(days=1))
    if case in {"overlap", "covered_overlap"}:
        period = (start - timedelta(days=30), start)
    if case == "same":
        period = (start, end)
    old = _job(
        session,
        store_code=CODE,
        period=period,
        walmart_status="SUBMIT_UNKNOWN",
        error_code="WFS_REPORT_SUBMIT_PENDING_REVIEW",
        last_post_at=T0 - timedelta(days=2),
        next_action_at=T0 + timedelta(hours=1),
        submit_attempts=1,
    )
    old.submission_ref = receipt.reference(old)
    old_key = old.submission_ref
    if case in {
        "covered",
        "unverified",
        "covered_overlap",
        "changed_files",
        "storage_after_import",
    }:
        old.status = "imported"
        old.error_code = None
        old.finished_at = T0
        old.file_ids = ["file1"]
        old.warnings = (
            []
            if case == "unverified"
            else [
                {
                    "code": "WFS_SETTLEMENT_SOURCE_VERIFIED",
                    "submission_ref": old_key,
                    "source_sha256": "a" * 64,
                    "files": ["other" if case == "changed_files" else "file1"],
                }
            ]
        )
    entry = persistence.WalmartWriteLedgerEntry(
        idempotency_key=old_key,
        store_code=CODE,
        operation_key="report_request_create",
        actor_uid=store_route.GATEWAY_ACTOR,
        approval_ref=old_key,
        outcome="unknown",
        request_sha256="0" * 64 if case == "bad_hash" else receipt.settlement_digest(old),
        updated_at=T0 - timedelta(minutes=30 if case == "recent" else 150),
    )
    session.add(entry)
    session.commit()
    from tests.modules.wfs_fees.test_scoped_backfill import _storage_file

    if case.startswith("storage_"):
        _job(session, store_code=CODE, period=(start, end), status="imported")
        _storage_file(session, old.store_id, "2026-10-01", "2026-11-27")
    else:
        _storage_file(session, old.store_id, "2026-10-01", "2026-12-11")
    stores = {old.store_id: CODE}
    planned = schedule.schedule(session, T0, stores)
    if case in {"same", "overlap", "bad_hash", "recent"}:
        assert not planned
        return
    assert len(planned) == 1
    if case.startswith("storage_"):
        assert planned[0].report_type == "WFS_STORAGE_FEE"
    else:
        assert planned[0].period_start == start
    assert not schedule.preview(session, T0, stores)
    if case in {"unverified", "covered_overlap", "changed_files"}:
        shared.call.return_value = _Result(200, {"requests": []})
        assert _tick(session, _ctx(settings, store_route.production_call(), clock), clock) == [
            "pending_review"
        ]
        assert shared.call.call_count == 1
        return
    if case == "other_open":
        session.add(
            persistence.WalmartWriteLedgerEntry(
                idempotency_key="unrelated",
                store_code=CODE,
                operation_key="report_request_create",
                actor_uid="other",
                approval_ref="other",
                outcome="attempting",
                request_sha256="a" * 64,
            )
        )
    session.commit()
    ledger = persistence.DbWriteLedger(
        sessionmaker(bind=session.get_bind(), join_transaction_mode="create_savepoint")
    )

    def invoke(code, op, *, params, body, actor, **kw):
        if op == "report_requests_list":
            return _Result(200, {"requests": []})
        assert op == "report_request_create"
        key = kw["idempotency_key"]
        assert key != old_key
        digest = sha256_hex(
            dict(
                method="POST",
                path=reviewed_registry().prepare(op, params=params, body=body).path,
                params=params,
                body=body,
            )
        )
        ledger.begin(
            key,
            store_code=code,
            operation_key=op,
            actor_uid=actor.uid,
            approval_ref=key,
            request_sha256="f" * 64 if case == "bad_new" else digest,
        )
        ledger.finish(
            key, outcome="unknown", status_code=200, error_code="WALMART_REPORT_RECEIPT_PENDING"
        )
        return _Result(200, {"requestId": "new-id", "requestStatus": "RECEIVED"})

    shared.call.side_effect = invoke
    result = _tick(session, _ctx(settings, store_route.production_call(), clock), clock)
    assert result == (
        ["submitted"]
        if case in {"separate", "covered", "storage_after_import"}
        else ["pending_review"]
    )
    assert ledger.status(old_key) == "unknown"
    assert old.request_id is None and old.submit_attempts == 1
