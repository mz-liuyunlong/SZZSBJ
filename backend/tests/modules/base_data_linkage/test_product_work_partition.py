"""Independent product work planning and rollback using a synthetic database."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage.consumer import staged_processor
from app.modules.base_data_linkage.dispatch import drain_batch
from app.modules.base_data_linkage.models import change_intents, recalc_work


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setattr(q.release_policy, "OPERATING_LINKAGE_RELEASED", True)
    now = datetime(2026, 12, 14, tzinfo=UTC)
    monkeypatch.setattr(q, "_now", lambda session: now)
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    identity = sa.Table(
        "dwd_lingxing_sku_identity_index",
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_account_ref", sa.String()),
        sa.Column("provider", sa.String()),
    )
    written = sa.Table("synthetic_result", metadata, sa.Column("id", sa.Uuid(), primary_key=True))
    with engine.begin() as conn:
        metadata.create_all(conn)
        change_intents.create(conn)
        recalc_work.create(conn)
    with Session(engine) as session:
        ids = [uuid4(), uuid4()]
        session.execute(
            identity.insert(),
            [dict(id=i, source_account_ref="a", provider="lingxing") for i in ids]
            + [
                dict(id=uuid4(), source_account_ref="b", provider="lingxing"),
                dict(id=uuid4(), source_account_ref="a", provider="other"),
            ],
        )
        q.record_intent(
            session,
            source_account_ref="a",
            source_kind="initial",
            source_event_key="test",
            old_scope=None,
            new_scope=q.ImpactScope(account_wide=True),
        )
        session.commit()
        claim = q.claim_next(session, queue="intent", source_account_ref="a")
        assert claim is not None
        q.enqueue_work(session, claim=claim, target_kind="product_current")
        q.finish(session, claim)
        session.commit()
        yield session, identity, ids, written
    engine.dispose()


def parent(session):
    claim = q.claim_next(session, queue="work", source_account_ref="a")
    assert claim is not None
    assert q.read_claim(session, claim)["scope_key"] == "current"
    session.commit()
    return claim


def children(session):
    return session.execute(
        sa.select(recalc_work.c.scope_key, recalc_work.c.status, recalc_work.c.generation).where(
            recalc_work.c.scope_key != "current"
        )
    ).all()


def test_plan_is_account_and_provider_scoped(ctx):
    session, _, ids, _ = ctx
    claim = parent(session)
    assert q.enqueue_product_identities(session, claim) == 2
    q.finish(session, claim)
    session.commit()
    assert set(children(session)) == {(str(i), "queued", 1) for i in ids}


def test_fanout_crosses_planning_page_boundary(ctx):
    session, identity, ids, _ = ctx
    extra = [uuid4() for _ in range(260)]
    session.execute(
        identity.insert(),
        [dict(id=i, source_account_ref="a", provider="lingxing") for i in extra],
    )
    session.commit()
    claim = parent(session)
    assert q.enqueue_product_identities(session, claim) == len(ids) + len(extra)
    q.finish(session, claim)
    session.commit()
    assert set(children(session)) == {(str(i), "queued", 1) for i in ids + extra}


def test_fanout_rolls_back_with_parent(ctx):
    session, _, _, _ = ctx
    claim = parent(session)
    q.enqueue_product_identities(session, claim)
    session.rollback()
    assert children(session) == []


def test_independent_sku_failure_preserves_other_result(ctx):
    session, _, ids, written = ctx
    bad, good = ids

    def refresh(s, account, identity_id):
        assert account == "a"
        s.execute(written.insert().values(id=identity_id))
        if identity_id == bad:
            raise ValueError("BASE_LINKAGE_SOURCE_INCOMPLETE")

    process = staged_processor(
        operating=lambda *args: None,
        listing=lambda *args: None,
        plan_products=q.enqueue_product_identities,
        product=refresh,
    )
    outcome = drain_batch(
        session,
        account="a",
        process=process,
        fence=lambda: None,
        progress=lambda *args: None,
        limit=6,
    )
    assert outcome.errors == 1
    assert set(children(session)) == {(str(bad), "queued", 1), (str(good), "done", 1)}
    assert list(session.scalars(sa.select(written.c.id))) == [good]


def test_product_child_cannot_fan_out(ctx):
    session, _, _, _ = ctx
    claim = parent(session)
    q.enqueue_product_identities(session, claim)
    q.finish(session, claim)
    session.commit()
    child = q.claim_next(session, queue="work", source_account_ref="a")
    assert child is not None
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        q.enqueue_product_identities(session, child)


def test_new_parent_generation_requeues_existing_children(ctx):
    session, _, ids, _ = ctx
    claim = parent(session)
    q.enqueue_product_identities(session, claim)
    q.finish(session, claim)
    session.commit()
    for _ in ids:
        child = q.claim_next(session, queue="work", source_account_ref="a")
        assert child is not None
        q.finish(session, child)
        session.commit()
    q.record_intent(
        session,
        source_account_ref="a",
        source_kind="initial",
        source_event_key="second",
        old_scope=None,
        new_scope=q.ImpactScope(account_wide=True),
    )
    new = q.claim_next(session, queue="intent", source_account_ref="a")
    assert new is not None
    q.enqueue_work(session, claim=new, target_kind="product_current")
    q.finish(session, new)
    session.commit()
    claim = parent(session)
    q.enqueue_product_identities(session, claim)
    q.finish(session, claim)
    session.commit()
    assert set(children(session)) == {(str(i), "queued", 2) for i in ids}


def test_invalid_product_scope_never_calls_adapter():
    def unexpected(*args):
        pytest.fail("invalid scope reached adapter")

    process = staged_processor(
        operating=unexpected,
        listing=unexpected,
        plan_products=unexpected,
        product=unexpected,
    )
    claim = q.Claim("work", uuid4(), "a", 1, uuid4(), 1)
    for scope in ("bad", UUID(int=0).hex, "CURRENT"):
        with pytest.raises(ValueError, match="SCOPE_INVALID"):
            process(
                None,
                claim,
                {"source_account_ref": "a", "target_kind": "product_current", "scope_key": scope},
            )
