"""Tracking revision DB identity: no real DB or production requests."""

from types import SimpleNamespace

from sqlalchemy.exc import SQLAlchemyError

from app.modules.new_products.service import _same_tracking_database


class ProbeSession:
    def __init__(self, acquired, identity=("app", 10, 11, 12, 13), bind=None, error=False):
        self.bind = (
            bind
            if bind is not None
            else SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
        )
        self.result = (acquired, *identity)
        self.calls = []
        self.error = error

    def get_bind(self):
        return self.bind

    def execute(self, statement, params):
        self.calls.append((str(statement), params))
        if self.error:
            raise SQLAlchemyError("probe unavailable")
        return SimpleNamespace(one=lambda: self.result)


def test_same_engine_needs_no_probe():
    a = ProbeSession(True)
    b = ProbeSession(False, bind=a.bind)
    assert _same_tracking_database(a, b)
    assert not a.calls and not b.calls


def test_distinct_engines_same_database():
    a, b = ProbeSession(True), ProbeSession(False)
    assert _same_tracking_database(a, b)
    assert a.calls[0][1] == b.calls[0][1]
    assert "pg_try_advisory_xact_lock" in a.calls[0][0]


def test_different_database_even_with_matching_names_and_oids():
    assert not _same_tracking_database(ProbeSession(True), ProbeSession(True))


def test_different_business_tables():
    assert not _same_tracking_database(
        ProbeSession(True), ProbeSession(False, identity=("app", 10, 11, 99, 13))
    )


def test_missing_table_and_unavailable_proof_fail_closed():
    assert not _same_tracking_database(
        ProbeSession(True, identity=("app", 10, 11, None, 13)), ProbeSession(False)
    )
    assert not _same_tracking_database(ProbeSession(True), ProbeSession(False, error=True))
    assert not _same_tracking_database(ProbeSession(False), ProbeSession(False))
