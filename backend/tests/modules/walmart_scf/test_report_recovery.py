"""Real gateway and ledger, isolated SQL and scripted provider. No live dispatch."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.integrations.walmart.client import WalmartClient, WalmartResult
from app.integrations.walmart.gateway import Actor, GatewayError, WalmartGateway
from app.integrations.walmart.unified_api import reviewed_registry
from app.modules.walmart_scf import persistence as db
from app.modules.walmart_scf import report_recovery as recovery
from app.modules.walmart_scf.report_recovery_repository import claim, complete

START = datetime(2026, 12, 17, 14, 11, 17, tzinfo=UTC)
S = "CN2601"
KEY = "settlement:CN2601:SETTLEMENT:2026-11:trial-20261217"
OP = "report_request_create"
ERR = {"errors": [{"code": "RATE_LIMIT_EXCEEDED"}]}


@pytest.fixture
def case(monkeypatch):
    engine = create_engine("sqlite://")
    db.WalmartWriteLedgerEntry.__table__.create(engine)
    factory = sessionmaker(engine)
    transport = Mock()
    transport.execute.return_value = WalmartResult(
        429, None, provider_error=ERR, request_id="a" * 32
    )
    stores = frozenset({S})
    client = WalmartClient(
        reviewed_registry(), allowed_stores=stores, configured_stores=stores, gateway=transport
    )
    ledger = db.DbWriteLedger(factory)
    records = []
    gw = WalmartGateway(
        client, ledger=ledger, audit=records.append, protected_non_get=True, delegated_stores=stores
    )
    monkeypatch.setattr(db, "_now", lambda: START)
    monkeypatch.setattr(recovery, "build_production_gateway", lambda factory: gw)

    def submit(key=KEY):
        return gw.call(
            S,
            OP,
            actor=Actor.system("finance", operations={OP}, store_codes=stores),
            params={"reportType": "SETTLEMENT", "reportVersion": "v1"},
            body={},
            idempotency_key=key,
        )

    def tick(minutes, data=None, status=200, ref=None):
        transport.execute.return_value = WalmartResult(
            status, data, request_id=ref or f"{minutes:032x}"
        )
        recovery.reconcile_due(factory, clock=lambda: START + timedelta(minutes=minutes))

    def row():
        with factory() as session:
            return session.scalar(select(db.WalmartWriteLedgerEntry))

    yield SimpleNamespace(**locals())
    engine.dispose()


def test_two_distinct_empty_checks_then_same_key_can_be_retried(case):
    c = case
    assert c.submit().status_code == 429
    assert c.row().outcome == "unknown"
    c.tick(14, [])
    assert c.transport.execute.call_count == 1
    c.tick(15, {"requests": [], "totalCount": 0})
    read = c.transport.execute.call_args.kwargs
    assert read["store_code"] == S and read["request"].key == "report_requests_list"
    assert read["request"].query == {
        "reportType": "SETTLEMENT",
        "requestSubmissionStartDate": "2026-12-17T14:01:17Z",
        "requestSubmissionEndDate": "2026-12-17T14:21:17Z",
    }
    c.tick(59, [])
    assert c.transport.execute.call_count == 2
    with pytest.raises(GatewayError, match="PENDING_REVIEW"):
        c.submit("different")
    c.tick(60, [])
    c.tick(90, [])
    assert c.transport.execute.call_count == 3
    row = c.row()
    assert row.outcome == "failed" and row.status_code == 429 and row.attempts == 1
    assert row.note.startswith("readback:") and "a" * 32 in row.note
    c.transport.execute.return_value = WalmartResult(200, {"requestId": "ok"})
    assert c.submit().ok
    assert c.row().attempts == 2 and c.row().outcome == "unknown"


@pytest.mark.parametrize(
    "payload",
    [
        [{"requestId": "existing"}],
        None,
        {},
        {"requests": [], "nextCursor": "x"},
        {"requests": [], "totalCount": 1},
        {"requests": [], "errors": []},
        {"data": []},
    ],
)
def test_uncertain_or_present_never_unlocks(case, payload):
    case.submit()
    case.tick(15, [])
    case.tick(60, payload)
    case.tick(80, [])
    assert case.row().outcome == "unknown" and case.row().note.startswith("manual:")
    assert case.transport.execute.call_count == 3


def test_repeated_429_on_readback_is_bounded(case):
    case.submit()
    for t in range(15, 120, 10):
        case.tick(t, [], 429)
    assert case.transport.execute.call_count == 6 and case.row().outcome == "unknown"


def test_replayed_readback_not_accepted(case):
    case.submit()
    case.tick(15, [], ref="b" * 32)
    case.tick(60, [], ref="b" * 32)
    assert case.row().outcome == "unknown"


def test_stale_and_duplicate_jobs_never_override_manual_resolution(case):
    case.submit()
    at = START + timedelta(minutes=20)
    first = claim(case.factory, S, at)
    assert first and not claim(case.factory, S, at)
    second = claim(case.factory, S, at + timedelta(minutes=11))
    assert second and complete(case.factory, first, at, "empty", "c" * 32) == "stale"
    case.ledger.resolve(KEY, outcome="ok", note="manual")
    assert complete(case.factory, second, at, "empty", "d" * 32) == "stale"
    assert case.row().outcome == "ok"


@pytest.mark.parametrize(
    "status,err",
    [
        (400, ERR),
        (503, ERR),
        (429, {"requestId": "created"}),
        (429, {"errors": [{"code": "THROTTLED"}, {"code": "OTHER"}]}),
    ],
)
def test_other_or_conflicting_failures_stay_open(case, status, err):
    case.transport.execute.return_value = WalmartResult(
        status, None, provider_error=err, request_id="a" * 32
    )
    case.submit()
    case.tick(70, [])
    assert case.transport.execute.call_count == 1 and case.row().outcome == "unknown"


def test_unknown_transport_and_empty_result_can_recover(case):
    case.submit()
    case.transport.execute.side_effect = TimeoutError()
    case.tick(20, [])
    case.transport.execute.side_effect = None
    case.tick(35, [])
    case.tick(65, [])
    assert case.row().outcome == "failed"


def test_no_retroactive_closure_or_store_expansion(case):
    case.submit()
    case.gw._delegated_stores = frozenset({"HK2615"})
    case.tick(30, [])
    assert case.transport.execute.call_count == 1
    case.gw._delegated_stores = frozenset({S})
    with case.factory.begin() as session:
        session.scalar(select(db.WalmartWriteLedgerEntry)).note = None
    case.tick(65, [])
    assert case.transport.execute.call_count == 1 and case.row().outcome == "unknown"
