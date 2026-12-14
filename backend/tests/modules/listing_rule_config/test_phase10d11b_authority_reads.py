from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Column, ForeignKey, Integer, String, create_engine, event
from sqlalchemy.orm import Session, declarative_base

from app.modules.listing_rule_config import batch_read_evidence as e

Base = declarative_base()
A = ("a", "s1", "item")
B = ("a", "s2", "item")
C = ("b", "s1", "item")


class Registry(Base):
    __tablename__ = "authority_registry_test"
    id = Column(Integer, primary_key=True)
    source_account_ref = Column(String)
    store_id = Column(String)
    item_id = Column(String)


class Evidence(Base):
    __tablename__ = "authority_event_test"
    id = Column(Integer, primary_key=True)
    source_account_ref = Column(String)
    store_id = Column(String)
    item_id = Column(String)
    kind = Column(String)


class Performance(Base):
    __tablename__ = "authority_performance_test"
    registry_id = Column(Integer, ForeignKey(Registry.id), primary_key=True)
    score = Column(Integer)


@pytest.fixture
def scoped(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for i, key in enumerate((A, B, C), 1):
            fields = dict(zip(("source_account_ref", "store_id", "item_id"), key, strict=True))
            session.add(Registry(id=i, **fields))
            session.add(Performance(registry_id=i, score=i))
            session.add_all(
                [
                    Evidence(id=i * 10 + j, kind=kind, **fields)
                    for j, kind in enumerate(("wanted", "other", "wanted"))
                ]
            )
        session.commit()
        snapshot = SimpleNamespace(
            account_refs=frozenset({"a"}), registry={A: None, B: None, C: None}, manual_keys=set()
        )
        monkeypatch.setattr(e, "_active", lambda _: snapshot)
        calls = []
        event.listen(engine, "before_cursor_execute", lambda *args: calls.append(args[2]))
        yield session, calls
    engine.dispose()


def test_registry_and_performance_shared_group(scoped):
    session, calls = scoped
    for key, score in ((A, 1), (B, 2)):
        reg = e.read_authority_item(session, key, Registry, Mock(side_effect=AssertionError))
        assert e.identity(reg) == key
        perf = e.read_authority_registry(
            session, key, Performance, Registry, reg, Mock(side_effect=AssertionError)
        )
        assert perf.score == score
    assert len(calls) == 2


def test_filtered_events_and_latest_order(scoped):
    session, calls = scoped
    for key, expected in ((A, [10, 12]), (B, [20, 22])):
        rows = e.read_authority_item(
            session,
            key,
            Evidence,
            Mock(side_effect=AssertionError),
            filters=(Evidence.kind == "wanted",),
            many=True,
        )
        assert sorted(row.id for row in rows) == expected
        latest = e.read_authority_item(
            session,
            key,
            Evidence,
            Mock(side_effect=AssertionError),
            order_by=(Evidence.id.desc(),),
            latest=True,
        )
        assert latest.id == expected[-1]
    assert len(calls) == 2


def test_outside_scope_falls_back_and_duplicates_fail(scoped):
    session, calls = scoped
    assert e.read_authority_item(session, C, Registry, lambda: "live") == "live"
    assert len(calls) == 0
    with pytest.raises(ValueError, match="DUPLICATE_LISTING_AUTHORITY"):
        e.read_authority_item(session, A, Evidence, Mock(side_effect=AssertionError))


def test_writer_reads_unchanged(monkeypatch):
    monkeypatch.setattr(e, "_active", lambda _: None)
    assert e.read_authority_item(None, A, Registry, lambda: 7) == 7
    assert e.read_authority_registry(None, A, Performance, Registry, object(), lambda: 8) == 8
    assert (
        e.read_authority_registry(
            None, A, Performance, Registry, None, Mock(side_effect=AssertionError)
        )
        is None
    )
