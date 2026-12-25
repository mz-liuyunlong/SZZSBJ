from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.finance_cashflow import journal as j
from app.modules.finance_cashflow.access import JournalAccess
from app.modules.finance_cashflow.correction_plan import CorrectionManifest, validate_distribution
from app.modules.finance_cashflow.models import FinanceCashLineEvent
from app.modules.finance_cashflow.review_evidence import (
    CORRECT,
    REVERT,
    event_digest,
    replay,
    validate_review,
)
from app.modules.iam.phase1_plan import Blocked


def evt(kind, actor, sequence, **payload):
    return FinanceCashLineEvent(
        id=uuid4(),
        line_uid="test-line",
        kind=kind,
        actor=actor,
        payload=payload,
        request_id="RC511-sample",
        idempotency_key=str(uuid4()),
        created_at=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(seconds=sequence),
    )


def history():
    first = evt("review1_pass", "10", 1)
    event = evt(CORRECT, "20", 2, prior=str(first.id))
    return [evt("set_text", "11", 0), first, event], {event_digest(event)}


@pytest.mark.parametrize("who", ["10", "11"])
def test_correction_preserves_handlers(who):
    events, proof = history()
    handlers, current = replay({"10"}, events, proof)
    assert not current and handlers == {"10", "11"}
    with pytest.raises(ApiError):
        validate_review(who, j.KIND_REVIEW1_PASS, {"10"}, events, proof)


def test_new_round_is_independent():
    events, proof = history()
    validate_review("20", j.KIND_REVIEW1_PASS, {"10"}, events, proof)
    with pytest.raises(ApiError):
        validate_review("30", j.KIND_REVIEW2_PASS, {"10"}, events, proof)
    events.append(evt("review1_pass", "20", 3))
    validate_review("30", j.KIND_REVIEW2_PASS, {"10"}, events, proof)
    with pytest.raises(ApiError):
        validate_review("20", j.KIND_REVIEW2_PASS, {"10"}, events, proof)


def test_compensation_restores_conflict():
    events, proof = history()
    undo = evt(REVERT, "30", 3, undo=str(events[-1].id))
    events.append(undo)
    proof.add(event_digest(undo))
    assert replay({"10"}, events, proof)[1] is events[1]
    with pytest.raises(ApiError):
        validate_review("30", j.KIND_REVIEW2_PASS, {"10"}, events, proof)


@pytest.mark.parametrize(
    "case",
    [
        "receipt",
        "payload",
        "reference",
        "timestamp",
        "actor",
        "unknown",
        "wrong-upload",
        "new-review",
        "twice",
    ],
)
def test_forged_or_ambiguous_correction(case):
    events, proof = history()
    uploaders = {"10"}
    if case == "receipt":
        proof.clear()
    if case == "payload":
        events[2].payload["note"] = "tampered"
    if case == "reference":
        events[2].payload["prior"] = "different"
        proof = {event_digest(events[2])}
    if case == "timestamp":
        events[1].created_at = events[2].created_at
    if case == "actor":
        events[1].actor = "legacy"
    if case == "unknown":
        events.append(evt("unknown", "20", 3))
    if case == "wrong-upload":
        uploaders = {"99"}
    if case == "new-review":
        events.append(evt("review1_pass", "20", 3))
        events.append(evt(REVERT, "30", 4, undo=str(events[2].id)))
        proof.add(event_digest(events[-1]))
    if case == "twice":
        events.append(events[2])
    with pytest.raises(ApiError):
        replay(uploaders, events, proof)


@pytest.mark.parametrize("kind", [CORRECT, REVERT])
@pytest.mark.parametrize("pair", [True, False])
def test_no_public_entry_even_for_admin(kind, pair):
    access = JournalAccess(Principal("90", frozenset({"*"})), frozenset({"*"}))
    with pytest.raises(ApiError):
        access.check_event(kind, pair=pair)


@pytest.mark.parametrize("n", [75, 112, 113, 114])
def test_exact_list_and_disjoint(n):
    args = dict(
        template="review511-v2",
        environment="test",
        database="demo",
        release="a" * 40,
        batch="RC511-test",
        expires=datetime.now(UTC),
        targets=[str(k) for k in range(n)],
        original=[str(k) for k in range(75)],
        protected_digest="a" * 64,
        protected=[str(k) for k in range(200, 580)],
    )
    if n != 113:
        with pytest.raises((ValidationError, Blocked)):
            CorrectionManifest(**args).check()
    else:
        m = CorrectionManifest(**args)
        m.check()
        m.targets[-1] = m.protected[0]
        with pytest.raises(Blocked):
            m.check()


def test_same_count_cannot_replace_period():
    months = [(0, 11)] * 4 + [
        (k, 12) for k, n in enumerate([2, 4, 6, 13, 2, 6, 9, 11, 18, 38]) for _ in range(n)
    ]
    lines = [SimpleNamespace(account_key=k, business_date=date(2026, m, 1)) for k, m in months]
    validate_distribution(lines)
    lines[-1].business_date = date(2026, 11, 1)
    with pytest.raises(Blocked):
        validate_distribution(lines)


@pytest.mark.parametrize(
    "raw", ["legacy:7", "007", "0", "７", "", None, "12345678901234567890", "8"]
)
def test_untrusted_uploaders_fail_closed(raw):
    from app.modules.finance_cashflow.review_evidence import verified_uploaders

    session = SimpleNamespace(scalars=lambda *args: ["7"])
    with pytest.raises(ApiError):
        verified_uploaders(session, [SimpleNamespace(uploader="7"), SimpleNamespace(uploader=raw)])
    assert verified_uploaders(session, [SimpleNamespace(uploader="7")]) == {"7"}


def test_no_production_history_write_even_with_approval(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import pytest

    from app.modules.finance_cashflow import correction_batch
    from app.modules.iam.phase1_plan import Blocked

    monkeypatch.setattr(
        correction_batch,
        "get_settings",
        lambda: SimpleNamespace(app_env=SimpleNamespace(value="production")),
    )
    for mode in ("apply", "rollback"):
        db = Mock()
        with pytest.raises(Blocked, match="historical-writes-disabled"):
            correction_batch.execute(db, mode, Mock(environment="production"), Mock())
        assert not db.mock_calls
