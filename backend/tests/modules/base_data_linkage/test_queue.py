"""Synthetic persistence tests; no configured database or external API."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage.models import change_intents, recalc_work

DAY = date(2024, 1, 2)


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setattr(q.release_policy, "OPERATING_LINKAGE_RELEASED", True)
    clock = [datetime(2026, 12, 14, tzinfo=UTC)]
    monkeypatch.setattr(q, "_now", lambda session: clock[0])
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        change_intents.create(connection)
        recalc_work.create(connection)
    with Session(engine) as session:
        yield session, clock
    engine.dispose()


def event(session, key="event-1", account="a", old=None, new=None):
    return q.record_intent(
        session,
        source_account_ref=account,
        source_kind="sku_detail",
        source_event_key=key,
        old_scope=old,
        new_scope=new or q.ImpactScope(sku_aliases=("SKU-A",)),
    )


def claim(session, kind="intent", account="a"):
    result = q.claim_next(session, queue=kind, source_account_ref=account)
    session.commit()
    assert result is not None
    return result


def row(session, table, row_id):
    return session.execute(sa.select(table).where(table.c.id == row_id)).mappings().one()


def work(session, key="event-1", day=DAY):
    event(session, key)
    session.commit()
    intent = claim(session)
    work_id = q.enqueue_work(session, claim=intent, target_kind="operating_day", business_date=day)
    q.finish(session, intent)
    session.commit()
    return work_id


def test_intent_atomic_rollback(ctx):
    session, _ = ctx
    event(session)
    session.rollback()
    assert session.scalar(sa.select(sa.func.count()).select_from(change_intents)) == 0


def test_event_idempotent_and_conflicting_payload(ctx):
    session, _ = ctx
    first = event(session, new=q.ImpactScope(sku_aliases=("B", "A", "A")))
    second = event(session, new=q.ImpactScope(sku_aliases=("A", "B")))
    assert first == second
    with pytest.raises(ValueError, match="EVENT_KEY_CONFLICT"):
        event(session, new=q.ImpactScope(sku_aliases=("C",)))
    assert session.scalar(sa.select(sa.func.count()).select_from(change_intents)) == 1


def test_account_isolation_and_separate_old_new_scopes(ctx):
    session, _ = ctx
    old = q.ImpactScope(sku_aliases=("OLD",), store_ids=("store1",))
    new = q.ImpactScope(sku_aliases=("NEW",), store_ids=("store2",))
    first = event(session, old=old, new=new)
    second = event(session, account="b")
    session.commit()
    a = claim(session)
    assert a.row_id == first != second
    payload = q.read_claim(session, a)
    assert payload["old_scope"] == old.payload()
    assert payload["new_scope"] == new.payload()
    assert q.claim_next(session, queue="intent", source_account_ref="a") is None
    assert claim(session, account="b").row_id == second


@pytest.mark.parametrize(
    "scope",
    [
        q.ImpactScope(),
        q.ImpactScope(sku_aliases=(" ",)),
        q.ImpactScope(date_from=DAY, date_to_exclusive=DAY),
    ],
)
def test_invalid_scope(scope):
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        scope.payload()


def test_actual_wfs_is_not_approved_source(ctx):
    session, _ = ctx
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        q.record_intent(
            session,
            source_account_ref="a",
            source_kind="wfs_actual",
            source_event_key="x",
            old_scope=None,
            new_scope=q.ImpactScope(account_wide=True),
        )


def test_expansion_cursor_and_work_rollback_together(ctx):
    session, _ = ctx
    intent_id = event(session)
    session.commit()
    owned = claim(session)
    q.enqueue_work(session, claim=owned, target_kind="operating_day", business_date=DAY)
    q.advance_intent(session, owned, DAY)
    session.rollback()
    assert row(session, change_intents, intent_id)["cursor_date"] is None
    assert session.scalar(sa.select(sa.func.count()).select_from(recalc_work)) == 0
    wid = q.enqueue_work(session, claim=owned, target_kind="operating_day", business_date=DAY)
    q.advance_intent(session, owned, DAY)
    session.commit()
    assert row(session, change_intents, intent_id)["cursor_date"] == DAY
    assert row(session, recalc_work, wid)["status"] == "queued"
    with pytest.raises(ValueError, match="CURSOR_NOT_ADVANCED"):
        q.advance_intent(session, owned, DAY)


def test_generation_arriving_while_running_is_not_lost(ctx):
    session, _ = ctx
    wid = work(session)
    owned = claim(session, "work")
    assert work(session, "event-2") == wid
    assert row(session, recalc_work, wid)["generation"] == 2
    assert q.finish(session, owned) == "queued"
    session.commit()
    next_claim = claim(session, "work")
    assert next_claim.generation == 2
    assert next_claim.attempt == 1
    assert q.finish(session, next_claim) == "done"
    session.commit()
    assert row(session, recalc_work, wid)["status"] == "done"


def test_expired_token_cannot_publish(ctx):
    session, clock = ctx
    wid = work(session)
    owned = claim(session, "work")
    clock[0] += q.LEASE
    with pytest.raises(q.LinkageLeaseLostError):
        q.finish(session, owned)
    session.rollback()
    replacement = claim(session, "work")
    assert replacement.token != owned.token
    assert replacement.row_id == wid
    with pytest.raises(q.LinkageLeaseLostError):
        q.finish(session, owned)
    session.rollback()
    assert q.finish(session, replacement) == "done"


def test_heartbeat_and_forged_account(ctx):
    session, clock = ctx
    work(session)
    owned = claim(session, "work")
    clock[0] += timedelta(minutes=8)
    q.heartbeat(session, owned)
    session.commit()
    clock[0] += timedelta(minutes=3)
    assert q.claim_next(session, queue="work", source_account_ref="a") is None
    with pytest.raises(q.LinkageLeaseLostError):
        q.finish(session, replace(owned, source_account_ref="b"))
    session.rollback()
    assert q.finish(session, owned) == "done"


def test_retry_delay_exhaustion_and_manual_retry(ctx):
    session, clock = ctx
    wid = work(session)
    for attempt in range(1, q.MAX_ATTEMPTS + 1):
        owned = claim(session, "work")
        assert owned.attempt == attempt
        status = q.fail(session, owned, error_code="BASE_LINKAGE_EXECUTION_FAILED")
        session.commit()
        if attempt < q.MAX_ATTEMPTS:
            assert status == "queued"
            assert q.claim_next(session, queue="work", source_account_ref="a") is None
            clock[0] += q.RETRY_DELAYS[attempt - 1]
        else:
            assert status == "failed"
    assert row(session, recalc_work, wid)["last_error_code"] == "BASE_LINKAGE_EXECUTION_FAILED"
    assert not q.retry_failed(session, queue="work", source_account_ref="b", row_id=wid)
    assert q.retry_failed(session, queue="work", source_account_ref="a", row_id=wid)
    session.commit()
    assert claim(session, "work").attempt == 1


def test_expired_leases_cannot_retry_forever(ctx):
    session, clock = ctx
    wid = work(session)
    for _ in range(q.MAX_ATTEMPTS):
        claim(session, "work")
        clock[0] += q.LEASE
    assert q.claim_next(session, queue="work", source_account_ref="a") is None
    session.commit()
    assert row(session, recalc_work, wid)["status"] == "failed"
    assert row(session, recalc_work, wid)["last_error_code"] == "BASE_LINKAGE_LEASE_EXPIRED"


def test_failed_stale_generation_requeues_new_work(ctx):
    session, _ = ctx
    work(session)
    owned = claim(session, "work")
    work(session, "event-2")
    assert q.fail(session, owned, error_code="BASE_LINKAGE_SOURCE_INCOMPLETE") == "queued"
    session.commit()
    assert claim(session, "work").attempt == 1


def test_postgresql_lock_and_table_ddl_compile():
    dialect = postgresql.dialect()
    statement = sa.select(recalc_work).with_for_update(skip_locked=True)
    assert "FOR UPDATE SKIP LOCKED" in str(statement.compile(dialect=dialect))
    ddl = str(sa.schema.CreateTable(change_intents).compile(dialect=dialect))
    assert "JSONB" in ddl
    assert "uq_base_data_intent_event" in ddl
