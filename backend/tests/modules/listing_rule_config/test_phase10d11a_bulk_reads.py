from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Column, Date, Integer, String, create_engine, event
from sqlalchemy.orm import Session, declarative_base

from app.modules.clearance.repository import available_from_observation
from app.modules.listing_rule_config import batch_read_evidence as evidence

BASE = declarative_base()
A = ("a", "s1", "item")
B = ("a", "s2", "item")
C = ("b", "s1", "item")
DAY = date(2026, 12, 9)


class History(BASE):
    __tablename__ = "history_bulk_test"
    id = Column(Integer, primary_key=True)
    source_account_ref = Column(String)
    store_id = Column(String)
    item_id = Column(String)
    day = Column(Date)
    qty = Column(Integer)
    unused = Column(String)


def test_group_projection_scope_and_exact_window(monkeypatch):
    engine = create_engine("sqlite://")
    BASE.metadata.create_all(engine)
    with Session(engine) as session:
        for key in (A, B, C):
            for day in (DAY - timedelta(days=70), DAY, DAY + timedelta(days=1)):
                session.add(
                    History(
                        source_account_ref=key[0],
                        store_id=key[1],
                        item_id=key[2],
                        day=day,
                        qty=7,
                        unused="not needed",
                    )
                )
        session.commit()
        monkeypatch.setitem(
            evidence._HISTORY_COLUMNS,
            History.__tablename__,
            ("source_account_ref", "store_id", "item_id", "day", "qty"),
        )
        batch = evidence.BatchReads((A, B), allowed={A, B})
        monkeypatch.setattr(evidence, "_batch", lambda _: batch)
        calls = []

        @event.listens_for(engine, "before_cursor_execute")
        def count(conn, cursor, statement, parameters, context, executemany):
            calls.append(statement)

        for key in (A, B):
            rows = evidence.read_history_rows(
                session,
                model=History,
                key=key,
                day_col=History.day,
                start=DAY,
                cutoff=DAY,
                fallback=Mock(side_effect=AssertionError),
            )
            assert [(evidence.identity(r), r.day, r.qty) for r in rows] == [(key, DAY, 7)]
        assert len(calls) == 1
        assert "unused" not in calls[0]
        assert evidence.read_history_rows(
            session,
            model=History,
            key=C,
            day_col=History.day,
            start=DAY,
            cutoff=DAY,
            fallback=lambda: ["fallback"],
        ) == ["fallback"]
        assert len(calls) == 1
    engine.dispose()


def test_workflow_cache_separate_and_scope(monkeypatch):
    rows = [
        SimpleNamespace(id=i, source_account_ref=k[0], store_id=k[1], item_id=k[2])
        for i, k in enumerate((A, B), 1)
    ]
    snap = SimpleNamespace(mart={A: rows[0], B: rows[1]}, account_refs=frozenset({"a"}))
    monkeypatch.setattr(evidence, "_active", lambda _: snap)
    evidence.configure_batch_reads(None, iter(rows))
    assert snap.batch_reads is not snap.workflow_batch_reads
    assert snap.batch_keys_by_id == {1: A, 2: B}
    assert evidence.read_active_clearances(
        None,
        SimpleNamespace(source_account_ref="b", store_id="s1", item_id="item"),
        lambda: ["fallback"],
    ) == ["fallback"]


@pytest.mark.parametrize(
    "value, expected", [("8", 8), ("0", 0), ("-1", None), ("1.2", None), (None, None)]
)
def test_shared_stock_interpreter(value, expected):
    now = datetime(2026, 12, 9, tzinfo=UTC)
    listing = SimpleNamespace(calculated_at=now, wfs_available_quantity=Decimal(4))
    obs = SimpleNamespace(
        captured_at=now, wfs_available_quantity=Decimal(value) if value is not None else None
    )
    assert available_from_observation(listing, obs) == expected
    obs.captured_at = now - timedelta(seconds=1)
    assert available_from_observation(listing, obs) == 4
    assert available_from_observation(listing, None) == 4


def test_writer_uses_original_reads(monkeypatch):
    monkeypatch.setattr(evidence, "_active", lambda _: None)
    row = object()
    assert evidence.read_current_stock(None, row, lambda: 7) == 7
    assert evidence.read_active_clearances(None, row, lambda: ["live"]) == ["live"]
