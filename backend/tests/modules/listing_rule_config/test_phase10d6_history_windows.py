from datetime import date
from types import SimpleNamespace

from sqlalchemy import Column, Date, Integer, String, create_engine, event
from sqlalchemy.orm import Session, declarative_base

from app.modules.listing_rule_config import batch_read_evidence as evidence

Base = declarative_base()


class History(Base):
    __tablename__ = "history_window_test"
    id = Column(Integer, primary_key=True)
    source_account_ref = Column(String)
    store_id = Column(String)
    item_id = Column(String)
    day = Column(Date)


def test_bounded_shared_window_preserves_item_and_exact_start(monkeypatch):
    a = ("a", "s1", "i1")
    b = ("a", "s2", "i1")
    outside = ("b", "s1", "i1")
    cutoff = date(2026, 12, 9)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for key in (a, b, outside):
            for day in (
                date(2026, 9, 30),
                date(2026, 10, 1),
                date(2026, 10, 12),
                date(2026, 11, 1),
                cutoff,
                date(2026, 12, 10),
            ):
                session.add(
                    History(source_account_ref=key[0], store_id=key[1], item_id=key[2], day=day)
                )
        session.commit()
        batch = evidence.BatchReads([a, b], allowed={a, b})
        monkeypatch.setattr(evidence, "_batch", lambda _: batch)
        calls = []

        @event.listens_for(engine, "before_cursor_execute")
        def record(conn, cursor, statement, parameters, context, executemany):
            calls.append(statement)

        def read(key, start, fallback=lambda: []):
            return evidence.read_history_rows(
                session,
                model=History,
                key=key,
                day_col=History.day,
                start=start,
                cutoff=cutoff,
                fallback=fallback,
            )

        rows_a = read(a, date(2026, 10, 12))
        rows_b = read(b, date(2026, 11, 1))
        assert [r.day for r in rows_a] == [date(2026, 10, 12), date(2026, 11, 1), cutoff]
        assert [r.day for r in rows_b] == [date(2026, 11, 1), cutoff]
        assert all(evidence.identity(r) == a for r in rows_a)
        assert all(evidence.identity(r) == b for r in rows_b)
        assert len(calls) == 1
        assert [r.day for r in read(a, date(2026, 9, 30))][0] == date(2026, 9, 30)
        assert len(calls) == 2
        sentinel = [SimpleNamespace(day=cutoff)]
        assert read(outside, date(2026, 10, 1), lambda: sentinel) is sentinel
        assert len(calls) == 2
        assert [r.day for r in read(a, None)][0] == date(2026, 9, 30)
        assert len(calls) == 3
        monkeypatch.setattr(evidence, "_batch", lambda _: None)
        assert read(a, date(2026, 10, 1), lambda: sentinel) is sentinel
        assert len(calls) == 3
    engine.dispose()
