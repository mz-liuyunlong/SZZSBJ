"""Synthetic queue/dispatch contracts, no configured database."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage import task_center as tc
from app.modules.base_data_linkage.dispatch import drain_batch, queue_counts
from app.modules.base_data_linkage.models import change_intents, recalc_work

DAY = date(2024, 1, 2)


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setattr(q.release_policy, "OPERATING_LINKAGE_RELEASED", True)
    clock = [datetime(2026, 12, 14, tzinfo=UTC)]
    monkeypatch.setattr(q, "_now", lambda session: clock[0])
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        change_intents.create(conn)
        recalc_work.create(conn)
    with Session(engine) as session:
        yield session, clock
    engine.dispose()


def add(session, key="event", account="a"):
    result = q.record_intent(
        session,
        source_account_ref=account,
        source_kind="initial",
        source_event_key=key,
        old_scope=None,
        new_scope=q.ImpactScope(account_wide=True),
    )
    session.commit()
    return result


def batch(session, process, *, fence=lambda: None, progress=lambda *args: None, limit=4):
    return drain_batch(
        session, account="a", process=process, fence=fence, progress=progress, limit=limit
    )


def test_contract():
    interface = SimpleNamespace(
        provider=tc.PROVIDER,
        interface_key=tc.INTERFACE_KEY,
        method="POST",
        endpoint_path=tc.ENDPOINT,
        request_kind="offset_page",
        handler_key=tc.HANDLER_KEY,
    )
    assert tc.is_linkage_interface(interface)
    interface.provider = "lingxing"
    assert not tc.is_linkage_interface(interface)


def test_staged_gate_never_executes():
    service = MagicMock()
    run = SimpleNamespace()
    tc.execute_linkage(service, run)
    service._fail.assert_called_once_with(run, "BASE_LINKAGE_CONSUMER_NOT_READY")
    service.session.assert_not_called()


def test_drain_intent_then_work(ctx):
    session, _ = ctx
    add(session)
    add(session, account="b")
    seen = []

    def processor(s, claim, payload):
        seen.append(claim.queue)
        if claim.queue == "intent":
            q.enqueue_work(s, claim=claim, target_kind="operating_day", business_date=DAY)
        return True

    result = batch(session, processor)
    assert seen == ["intent", "work"]
    assert result.succeeded == 2 and result.errors == 0
    assert queue_counts(session, "b")["queued"] == 1


def test_partial_intent_keeps_cursor_and_resets_retry_budget(ctx):
    session, _ = ctx
    add(session)

    def processor(s, claim, payload):
        q.enqueue_work(s, claim=claim, target_kind="operating_day", business_date=DAY)
        q.advance_intent(s, claim, DAY)
        return False

    result = batch(session, processor, limit=1)
    assert result.queued == 2 and result.succeeded == 1
    row = session.execute(sa.select(change_intents)).mappings().one()
    assert row["cursor_date"] == DAY and row["attempts"] == 0


def test_no_progress_partial_is_failure(ctx):
    session, _ = ctx
    add(session)
    result = batch(session, lambda *args: False, limit=1)
    assert result.errors == 1 and result.queued == 1


def test_processor_failure_rolls_back_generated_work(ctx):
    session, _ = ctx
    add(session)

    def processor(s, claim, payload):
        q.enqueue_work(s, claim=claim, target_kind="listing_current")
        raise RuntimeError("synthetic")

    result = batch(session, processor, limit=1)
    assert result.errors == 1
    assert session.scalar(sa.select(sa.func.count()).select_from(recalc_work)) == 0
    assert session.execute(sa.select(change_intents.c.status)).scalar_one() == "queued"


def test_result_commit_fenced(ctx):
    session, _ = ctx
    add(session)
    calls = []

    def fence():
        calls.append(1)
        if len(calls) == 2:
            raise q.LinkageLeaseLostError("synthetic")

    def processor(s, claim, payload):
        q.enqueue_work(s, claim=claim, target_kind="listing_current")
        return True

    with pytest.raises(q.LinkageLeaseLostError):
        batch(session, processor, fence=fence, limit=1)
    assert session.scalar(sa.select(sa.func.count()).select_from(recalc_work)) == 0
    assert session.execute(sa.select(change_intents.c.status)).scalar_one() == "running"


def test_expired_claim_recovered(ctx):
    session, clock = ctx
    add(session)
    owned = q.claim_next(session, queue="intent", source_account_ref="a")
    session.commit()
    clock[0] += q.LEASE + timedelta(seconds=1)
    seen = []

    def processor(s, claim, payload):
        seen.append(claim)
        return True

    assert batch(session, processor).succeeded == 1
    assert owned is not None and seen[0].token != owned.token


def test_batch_limit_and_progress(ctx):
    session, _ = ctx
    for index in range(3):
        add(session, str(index))
    progress = MagicMock()
    result = batch(session, lambda *args: True, limit=2, progress=progress)
    assert result.attempted == 2 and result.queued == 1
    assert progress.call_count == 2
