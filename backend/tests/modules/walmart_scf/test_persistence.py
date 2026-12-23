"""Persistent Walmart audit + write ledger: lifecycle, process restart, races, PostgreSQL.

SQLite covers lifecycle, the state machine, restart (a second ledger object on the same
file is a "new process"), the file outbox replay into the audit table and the insert race
through the unique constraint. The PostgreSQL section runs when ``SZZSBJ_PG_TEST_URL``
points at a database — in GitHub CI (job "Walmart gateway ledger PostgreSQL") and in Mac
tickets — and exercises ``SELECT ... FOR UPDATE`` with real concurrent connections for
``begin``, ``finish`` and ``resolve``.
"""

from __future__ import annotations

import importlib.util
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import Base
from app.integrations.walmart.gateway import FileOutbox, GatewayError, WalmartGateway
from app.modules.walmart_scf.persistence import (
    DbAuditSink,
    DbWriteLedger,
    WalmartCallAudit,
    WalmartWriteLedgerEntry,
    build_production_gateway,
)

TABLES = [WalmartCallAudit.__table__, WalmartWriteLedgerEntry.__table__]
FIELDS = {
    "store_code": "HK2614",
    "operation_key": "wfs_inbound_shipment_create",
    "actor_uid": "pmc-wfs-creation",
    "approval_ref": "wfs-ticket:1",
    "request_sha256": "b" * 64,
}


@dataclass(frozen=True)
class Record:
    store_code: str = "HK2614"
    operation_key: str = "wfs_inbound_shipment_create"
    risk: str = "write"
    actor_kind: str = "system"
    actor_uid: str = "pmc-wfs-creation"
    approval_ref: str | None = "wfs-ticket:1"
    idempotency_key: str | None = "wfs-create:PMC-TEST-HK2614-ABC"
    contract_sha256: str | None = "a" * 64
    registry_version: str = "0123456789abcdef"
    request_sha256: str | None = "b" * 64
    status_code: int | None = 201
    outcome: str = "ok"
    error_code: str | None = None
    duration_ms: int = 812


@pytest.fixture
def sqlite_factory(tmp_path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'ledger.db'}")

    @event.listens_for(engine, "connect")
    def _busy(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA busy_timeout = 5000")

    Base.metadata.create_all(engine, tables=TABLES)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def test_audit_sink_persists_every_record_without_bodies(sqlite_factory) -> None:
    sink = DbAuditSink(sqlite_factory)
    sink(Record(outcome="attempt", status_code=None))
    sink(Record())
    sink(
        Record(operation_key="wfs_inventory", risk="read", approval_ref=None, idempotency_key=None)
    )
    with sqlite_factory() as s:
        rows = list(s.scalars(select(WalmartCallAudit).order_by(WalmartCallAudit.created_at)))
    assert [r.outcome for r in rows] == ["attempt", "ok", "ok"]
    assert (
        rows[0].idempotency_key == "wfs-create:PMC-TEST-HK2614-ABC" and rows[0].status_code is None
    )
    assert rows[1].status_code == 201 and rows[1].duration_ms == 812
    assert rows[2].approval_ref is None and rows[2].risk == "read"
    assert {c.name for c in WalmartCallAudit.__table__.columns}.isdisjoint({"body", "response"})


def test_ledger_lifecycle_blocks_open_and_done_keys(sqlite_factory) -> None:
    ledger = DbWriteLedger(sqlite_factory)
    key = "wfs-create:PMC-TEST-HK2614-ABC"
    assert ledger.status(key) is None
    ledger.begin(key, **FIELDS)
    assert ledger.status(key) == "attempting"
    with pytest.raises(GatewayError, match="WALMART_WRITE_PENDING_REVIEW"):
        ledger.begin(key, **FIELDS)
    ledger.finish(
        key, outcome="unknown", status_code=None, error_code="WALMART_GATEWAY_UNAVAILABLE"
    )
    with pytest.raises(GatewayError, match="WALMART_WRITE_PENDING_REVIEW"):
        ledger.begin(key, **FIELDS)
    assert ledger.open_keys() == [key]
    with pytest.raises(GatewayError, match="WALMART_LEDGER_RESOLUTION_INVALID"):
        ledger.resolve(key, outcome="attempting", note="x")
    ledger.resolve(key, outcome="failed", note="read-back: nothing at Walmart")
    assert ledger.open_keys() == []
    with pytest.raises(GatewayError, match="WALMART_WRITE_PAYLOAD_CHANGED"):
        ledger.begin(key, **{**FIELDS, "request_sha256": "c" * 64})
    ledger.begin(key, **FIELDS)
    ledger.finish(key, outcome="ok", status_code=201, error_code=None)
    with pytest.raises(GatewayError, match="WALMART_WRITE_ALREADY_DONE"):
        ledger.begin(key, **FIELDS)
    with sqlite_factory() as s:
        entry = s.scalar(select(WalmartWriteLedgerEntry))
    assert entry is not None and entry.attempts == 2 and entry.outcome == "ok"
    assert entry.note == "read-back: nothing at Walmart"
    with pytest.raises(GatewayError, match="WALMART_LEDGER_ENTRY_MISSING"):
        ledger.finish("nope", outcome="ok", status_code=200, error_code=None)


def test_ledger_state_machine_in_the_database(sqlite_factory) -> None:
    """Round 3: legal transitions only; ok is terminal; a key belongs to one write."""
    ledger = DbWriteLedger(sqlite_factory)
    key = "wfs-create:PMC-FSM"
    ledger.begin(key, **FIELDS)
    with pytest.raises(GatewayError, match="WALMART_LEDGER_TRANSITION_INVALID"):
        ledger.finish(key, outcome="done", status_code=200, error_code=None)  # unknown outcome
    ledger.finish(key, outcome="unknown", status_code=503, error_code="WALMART_HTTP_503")
    with pytest.raises(GatewayError, match="WALMART_LEDGER_TRANSITION_INVALID"):
        ledger.finish(
            key, outcome="ok", status_code=200, error_code=None
        )  # finish only from attempting
    assert ledger.status(key) == "unknown"
    # The business key may not be reused for another store / operation, even when retryable.
    ledger.resolve(key, outcome="failed", note="read-back: nothing created")
    with pytest.raises(GatewayError, match="WALMART_LEDGER_KEY_REUSED"):
        ledger.begin(key, **{**FIELDS, "store_code": "HK9999"})
    with pytest.raises(GatewayError, match="WALMART_LEDGER_KEY_REUSED"):
        ledger.begin(key, **{**FIELDS, "operation_key": "wfs_inbound_shipment_cancel"})
    with pytest.raises(GatewayError, match="WALMART_WRITE_PAYLOAD_CHANGED"):
        ledger.begin(key, **{**FIELDS, "request_sha256": "c" * 64})
    assert ledger.status(key) == "failed"  # refusals never mutate the row
    # A closed retryable key is not "open": resolve may not rewrite it, only begin reopens it.
    with pytest.raises(GatewayError, match="WALMART_LEDGER_TRANSITION_INVALID"):
        ledger.resolve(key, outcome="ok", note="failed is closed; retry through begin")
    ledger.begin(key, **FIELDS)
    ledger.finish(key, outcome="ok", status_code=201, error_code=None)
    for outcome in ("failed", "provider_error", "ok"):
        with pytest.raises(GatewayError, match="WALMART_LEDGER_TRANSITION_INVALID"):
            ledger.resolve(key, outcome=outcome, note="ok must never go back")
    with pytest.raises(GatewayError, match="WALMART_LEDGER_RESOLUTION_INVALID"):
        ledger.resolve(key, outcome="unknown", note="not a resolution")
    with pytest.raises(GatewayError, match="WALMART_WRITE_ALREADY_DONE"):
        ledger.begin(key, **FIELDS)
    with sqlite_factory() as s:
        entry = s.scalar(select(WalmartWriteLedgerEntry))
    assert entry is not None and entry.outcome == "ok" and entry.attempts == 2
    assert entry.note == "read-back: nothing created"


def test_open_attempt_survives_a_process_restart(sqlite_factory, tmp_path) -> None:
    """Worker A claims a key and dies mid-call; worker B (new process) must not redo it."""
    worker_a = DbWriteLedger(sqlite_factory)
    worker_a.begin("wfs-create:PMC-RESTART", **FIELDS)
    del worker_a  # the process is gone; only the database remembers
    fresh_engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'ledger.db'}")
    worker_b = DbWriteLedger(sessionmaker(bind=fresh_engine, expire_on_commit=False))
    assert worker_b.status("wfs-create:PMC-RESTART") == "attempting"
    with pytest.raises(GatewayError, match="WALMART_WRITE_PENDING_REVIEW"):
        worker_b.begin("wfs-create:PMC-RESTART", **FIELDS)
    assert worker_b.open_keys() == ["wfs-create:PMC-RESTART"]
    worker_b.resolve("wfs-create:PMC-RESTART", outcome="ok", note="reconcile: shipment found")
    with pytest.raises(GatewayError, match="WALMART_WRITE_ALREADY_DONE"):
        worker_b.begin("wfs-create:PMC-RESTART", **FIELDS)
    fresh_engine.dispose()


def test_insert_race_has_exactly_one_winner(sqlite_factory) -> None:
    ledger = DbWriteLedger(sqlite_factory)
    key = "wfs-create:PMC-RACE"
    results: list[str] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        barrier.wait()
        try:
            ledger.begin(key, **FIELDS)
            results.append("won")
        except GatewayError as error:
            results.append(error.code)
        except Exception as error:  # SQLite lock timeouts surface here, never a 2nd winner
            results.append(type(error).__name__)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("won") == 1, results
    assert ledger.status(key) == "attempting"
    with sqlite_factory() as s:
        assert s.scalar(text("select count(*) from integration_walmart_write_ledger")) == 1


def _production_env(monkeypatch, tmp_path) -> None:
    from app.integrations.walmart.contract_signing import ContractSigner
    from app.integrations.walmart.unified_api import reviewed_registry

    pem = tmp_path / "k.pem"
    pem.write_bytes(
        ContractSigner.generate(kid="szzsbj-2026-10", registry=reviewed_registry()).private_pem()
    )
    # Build the real default gateway; Redis clients are lazy and no calls are sent.
    monkeypatch.delenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("SZZSBJ_WALMART_SCF_PROTOCOL", raising=False)
    approvals = tmp_path / "approvals"
    approvals.mkdir(mode=0o700)
    monkeypatch.setenv("SZZSBJ_WALMART_OWNER_APPROVAL_DIR", str(approvals))
    monkeypatch.setenv("SZZSBJ_WALMART_SCAN_REDIS_URL", "rediss://scan.invalid/0")
    monkeypatch.setenv("SZZSBJ_WALMART_REQUEST_BUDGET_REDIS_URL", "rediss://budget.invalid/0")
    monkeypatch.setenv("SZZSBJ_WALMART_REQUEST_BUDGET_LIMIT", "10")
    monkeypatch.setenv("SZZSBJ_WALMART_REQUEST_BUDGET_WINDOW_MS", "60000")
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_STORE_ID_MAP", '{"110711149920800256": "HK2614"}')
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_CVM_ROLE", "role")
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_TARGET_ROLE_ARN", "qcs::cam::uin/1:roleName/x")
    monkeypatch.setenv("SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_FILE", str(pem))
    monkeypatch.setenv("SZZSBJ_WALMART_CONTRACT_SIGNING_KEY_ID", "szzsbj-2026-10")
    monkeypatch.setenv("SZZSBJ_WALMART_AUDIT_OUTBOX_DIR", str(tmp_path / "outbox"))


class NoNetwork:
    def get_identity(self):  # pragma: no cover
        raise AssertionError("no network in tests")


def test_build_production_gateway_wires_persistence(monkeypatch, sqlite_factory, tmp_path):
    _production_env(monkeypatch, tmp_path)
    gateway = build_production_gateway(sqlite_factory, identity_provider=NoNetwork())
    assert isinstance(gateway, WalmartGateway)
    assert gateway._protected_non_get
    assert isinstance(gateway.ledger, DbWriteLedger)
    assert (tmp_path / "outbox").is_dir() and gateway.pending_audit == 0
    # The default (no ledger passed) is refused by from_env itself.
    with pytest.raises(GatewayError, match="WALMART_LEDGER_REQUIRED"):
        WalmartGateway.from_env(identity_provider=NoNetwork())
    # An outbox directory that cannot be created is a hard refusal, not a silent fallback.
    (tmp_path / "not-a-dir").write_text("x")
    with pytest.raises(GatewayError, match="WALMART_AUDIT_OUTBOX_REQUIRED"):
        build_production_gateway(
            sqlite_factory, identity_provider=NoNetwork(), outbox_dir=str(tmp_path / "not-a-dir")
        )


def test_restarted_production_gateway_replays_the_outbox_into_the_audit_table(
    monkeypatch, sqlite_factory, tmp_path
):
    """Round 3 (reviewer P0): evidence left in the file outbox by a crashed process lands
    in ``integration_walmart_calls`` the moment the next process builds the gateway."""
    _production_env(monkeypatch, tmp_path)
    stranded = FileOutbox(tmp_path / "outbox")  # what the previous process left behind
    from app.integrations.walmart.gateway import CallRecord

    stranded.append(CallRecord(**{**Record().__dict__, "outcome": "attempt", "status_code": None}))
    stranded.append(CallRecord(**Record().__dict__))
    assert stranded.pending() == 2
    gateway = build_production_gateway(sqlite_factory, identity_provider=NoNetwork())
    assert gateway.pending_audit == 0 and stranded.pending() == 0
    with sqlite_factory() as s:
        rows = list(s.scalars(select(WalmartCallAudit).order_by(WalmartCallAudit.created_at)))
    assert [r.outcome for r in rows] == ["attempt", "ok"]
    assert all(r.idempotency_key == "wfs-create:PMC-TEST-HK2614-ABC" for r in rows)


# --- PostgreSQL (opt-in) -------------------------------------------------------------------


def _pg_url() -> str:
    """``SZZSBJ_PG_TEST_URL`` (Mac tickets) or, in CI, ``TEST_DATABASE_URL`` when the job
    opts in with ``WALMART_LEDGER_PG_TESTS=1`` (rule-pack forbids the project prefix in
    ``.github``)."""
    url = os.environ.get("SZZSBJ_PG_TEST_URL", "")
    if not url and os.environ.get("WALMART_LEDGER_PG_TESTS") == "1":
        url = os.environ.get("TEST_DATABASE_URL", "")
    return url


PG_URL = _pg_url()


def _schema_engine(schema: str, **kwargs) -> Engine:
    """A PostgreSQL engine whose connections live in ``schema`` (created by the caller)."""
    engine = create_engine(PG_URL, **kwargs)

    @event.listens_for(engine, "connect")
    def set_path(conn, _):
        with conn.cursor() as cursor:
            cursor.execute(f'SET search_path TO "{schema}"')
        conn.commit()

    return engine


@pytest.fixture
def pg_factory() -> Iterator[sessionmaker[Session]]:
    if not PG_URL:
        pytest.skip("SZZSBJ_PG_TEST_URL not set")
    schema = "walmart_ledger_test_" + uuid4().hex
    admin = create_engine(PG_URL)
    with admin.begin() as c:
        c.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = _schema_engine(schema, pool_size=8, max_overflow=8)
    Base.metadata.create_all(engine, tables=TABLES)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()
        with admin.begin() as c:
            c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_throttle_readback_one_claim_per_window(pg_factory):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime, timedelta

    from app.modules.walmart_scf.report_recovery_repository import claim, complete

    ledger = DbWriteLedger(pg_factory)
    key = "report-429-pg"
    ledger.begin(key, **{**FIELDS, "operation_key": "report_request_create"})
    ledger.finish_report_throttle(
        key, report_type="SETTLEMENT", request_id="a" * 32, provider_error=None
    )
    now = datetime.now(UTC)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for minute, expected in [(20, "first_empty"), (65, "failed")]:
            at = now + timedelta(minutes=minute)
            futures = [pool.submit(claim, pg_factory, FIELDS["store_code"], at) for _ in range(8)]
            wins = [job.result() for job in futures if job.result() is not None]
            assert len(wins) == 1
            assert complete(pg_factory, wins[0], at, "empty", uuid4().hex) == expected
    assert ledger.status(key) == "failed"


def test_postgres_concurrent_claims_serialize_on_the_row(pg_factory) -> None:
    ledger = DbWriteLedger(pg_factory)
    key = "wfs-create:PMC-PG"
    ledger.begin(key, **FIELDS)
    ledger.finish(key, outcome="failed", status_code=None, error_code="WALMART_AUDIT_UNAVAILABLE")
    # Eight workers retry the same failed key at once: FOR UPDATE lets exactly one re-open it.
    results: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)

    def worker() -> None:
        barrier.wait()
        try:
            ledger.begin(key, **FIELDS)
            outcome = "won"
        except GatewayError as error:
            outcome = error.code
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("won") == 1 and set(results) <= {"won", "WALMART_WRITE_PENDING_REVIEW"}
    with pg_factory() as s:
        entry = s.scalar(select(WalmartWriteLedgerEntry))
    assert entry is not None and entry.attempts == 2 and entry.outcome == "attempting"
    # Fresh key, eight inserters: the unique constraint picks one.
    results.clear()
    barrier = threading.Barrier(8)
    key2 = "wfs-create:PMC-PG-NEW"

    def inserter() -> None:
        barrier.wait()
        try:
            ledger.begin(key2, **FIELDS)
            outcome = "won"
        except GatewayError as error:
            outcome = error.code
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=inserter) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("won") == 1 and set(results) <= {"won", "WALMART_WRITE_PENDING_REVIEW"}


def _race(n: int, fn) -> list[str]:
    results: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(n)

    def worker() -> None:
        barrier.wait()
        try:
            fn()
            outcome = "won"
        except GatewayError as error:
            outcome = error.code
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_postgres_concurrent_finish_and_resolve_apply_exactly_once(pg_factory) -> None:
    """Round 3: ``finish`` and ``resolve`` also lock the row, so eight reconcile workers
    closing the same open key produce one transition and seven stable refusals."""
    ledger = DbWriteLedger(pg_factory)
    key = "wfs-create:PMC-PG-RESOLVE"
    ledger.begin(key, **FIELDS)
    results = _race(
        8,
        lambda: ledger.finish(
            key, outcome="unknown", status_code=503, error_code="WALMART_HTTP_503"
        ),
    )
    assert results.count("won") == 1 and set(results) <= {
        "won",
        "WALMART_LEDGER_TRANSITION_INVALID",
    }
    assert ledger.status(key) == "unknown" and ledger.open_keys() == [key]
    results = _race(8, lambda: ledger.resolve(key, outcome="ok", note="read-back: exists"))
    assert results.count("won") == 1 and set(results) <= {
        "won",
        "WALMART_LEDGER_TRANSITION_INVALID",
    }
    assert ledger.status(key) == "ok" and ledger.open_keys() == []
    # ok is terminal under concurrency too: nobody can reopen or re-claim it.
    results = _race(8, lambda: ledger.resolve(key, outcome="failed", note="never"))
    assert set(results) == {"WALMART_LEDGER_TRANSITION_INVALID"}
    results = _race(8, lambda: ledger.begin(key, **FIELDS))
    assert set(results) == {"WALMART_WRITE_ALREADY_DONE"}
    with pg_factory() as s:
        entry = s.scalar(select(WalmartWriteLedgerEntry))
    assert entry is not None and entry.attempts == 1 and entry.outcome == "ok"


# --- migration 0069 vs ORM metadata (reviewer round 4, item 4) ---------------------------

MIGRATION_0069 = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "20261031_0069_walmart_gateway_ledger.py"
)


def _load_migration_0069():
    spec = importlib.util.spec_from_file_location("migration_0069_under_test", MIGRATION_0069)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_migration(engine: Engine, direction: str) -> None:
    module = _load_migration_0069()
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            getattr(module, direction)()


def _describe(engine: Engine) -> dict[str, dict]:
    """Dialect-independent structural fingerprint of the two gateway tables."""
    inspector = sa.inspect(engine)
    out: dict[str, dict] = {}
    for table in TABLES:
        name = table.name
        columns = {
            c["name"]: (c["type"].compile(engine.dialect), bool(c["nullable"]))
            for c in inspector.get_columns(name)
        }
        out[name] = {
            "columns": columns,
            "primary_key": tuple(inspector.get_pk_constraint(name)["constrained_columns"]),
            "unique": {
                u["name"]: tuple(u["column_names"]) for u in inspector.get_unique_constraints(name)
            },
            "indexes": {
                i["name"]: (tuple(i["column_names"]), bool(i["unique"]))
                for i in inspector.get_indexes(name)
                # SQLite reports the UNIQUE constraint as an autoindex; PostgreSQL does not.
                if not str(i["name"]).startswith("sqlite_autoindex")
            },
        }
    return out


@pytest.fixture(params=["sqlite", "postgresql"])
def migration_engines(request, tmp_path) -> Iterator[tuple[Engine, Engine]]:
    """(engine for the migration, engine for ORM create_all), isolated from each other."""
    if request.param == "sqlite":
        mig = create_engine(f"sqlite+pysqlite:///{tmp_path / 'mig.db'}")
        orm = create_engine(f"sqlite+pysqlite:///{tmp_path / 'orm.db'}")
        try:
            yield mig, orm
        finally:
            mig.dispose()
            orm.dispose()
        return
    if not PG_URL:
        pytest.skip("SZZSBJ_PG_TEST_URL / WALMART_LEDGER_PG_TESTS not set")
    token = uuid4().hex
    schemas = (f"walmart_mig_{token}", f"walmart_orm_{token}")
    admin = create_engine(PG_URL)
    with admin.begin() as c:
        for schema in schemas:
            c.execute(text(f'CREATE SCHEMA "{schema}"'))
    mig, orm = (_schema_engine(schema) for schema in schemas)
    try:
        yield mig, orm
    finally:
        mig.dispose()
        orm.dispose()
        with admin.begin() as c:
            for schema in schemas:
                c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_migration_0069_matches_orm_metadata(migration_engines) -> None:
    """The explicit DDL in 0069 must produce exactly what the ORM models describe:
    same columns/types/nullability, primary keys, the unique key and every index."""
    mig, orm = migration_engines
    _run_migration(mig, "upgrade")
    Base.metadata.create_all(orm, tables=TABLES)
    migrated, declared = _describe(mig), _describe(orm)
    assert migrated == declared
    assert set(migrated) == {"integration_walmart_calls", "integration_walmart_write_ledger"}
    assert migrated["integration_walmart_write_ledger"]["unique"] == {
        "uq_walmart_write_ledger_key": ("idempotency_key",)
    }
    assert set(migrated["integration_walmart_calls"]["indexes"]) == {
        f"ix_integration_walmart_calls_{c}"
        for c in ("store_code", "operation_key", "idempotency_key", "outcome", "created_at")
    }
    # Downgrade refuses while evidence exists, and only then drops both tables.
    DbWriteLedger(sessionmaker(bind=mig, expire_on_commit=False)).begin("wfs-create:X", **FIELDS)
    with pytest.raises(RuntimeError, match="refusing to drop evidence"):
        _run_migration(mig, "downgrade")
    assert set(sa.inspect(mig).get_table_names()) >= set(migrated)
    with mig.begin() as c:
        c.execute(text("DELETE FROM integration_walmart_write_ledger"))
    _run_migration(mig, "downgrade")
    assert not set(sa.inspect(mig).get_table_names()) & set(migrated)


def test_checked_recovery_requires_same_unknown_attempt(sqlite_factory):
    from dataclasses import replace

    ledger = DbWriteLedger(sqlite_factory)
    key = "synthetic:recovery:1"
    ledger.begin(key, **FIELDS)
    attempting = ledger.pending_attempt(key)
    assert attempting is not None
    with pytest.raises(GatewayError, match="WALMART_RECONCILE_ATTEMPT_CHANGED"):
        ledger.resolve_checked(attempting, outcome="failed", evidence_ref="test:readback")
    ledger.finish(key, outcome="unknown", status_code=503, error_code="WALMART_HTTP_503")
    unknown = ledger.pending_attempt(key)
    assert unknown is not None
    with pytest.raises(GatewayError, match="WALMART_RECONCILE_ATTEMPT_CHANGED"):
        ledger.resolve_checked(
            replace(unknown, attempts=99), outcome="failed", evidence_ref="test:readback"
        )
    with pytest.raises(GatewayError, match="WALMART_RECONCILE_EVIDENCE_REQUIRED"):
        ledger.resolve_checked(unknown, outcome="failed", evidence_ref="")
    ledger.resolve_checked(unknown, outcome="ok", evidence_ref="test:readback")
    assert ledger.status(key) == "ok"
    with pytest.raises(GatewayError, match="WALMART_RECONCILE_ATTEMPT_CHANGED"):
        ledger.resolve_checked(unknown, outcome="failed", evidence_ref="test:stale")
    with pytest.raises(GatewayError, match="WALMART_WRITE_ALREADY_DONE"):
        ledger.begin(key, **FIELDS)


def test_postgres_checked_resolution_has_one_winner(pg_factory):
    ledger = DbWriteLedger(pg_factory)
    key = "synthetic:checked:pg"
    ledger.begin(key, **FIELDS)
    ledger.finish(key, outcome="unknown", status_code=503, error_code="WALMART_HTTP_503")
    attempt = ledger.pending_attempt(key)
    assert attempt is not None
    results = []
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait()
        try:
            ledger.resolve_checked(attempt, outcome="ok", evidence_ref="test:pg")
            results.append("ok")
        except GatewayError as error:
            results.append(error.code)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("ok") == 1
    assert results.count("WALMART_RECONCILE_ATTEMPT_CHANGED") == 3
    assert ledger.status(key) == "ok"


def test_report_creation_blocks_new_keys_while_store_has_open_attempt(sqlite_factory):
    fields = {**FIELDS, "operation_key": "report_request_create"}
    ledger = DbWriteLedger(sqlite_factory)
    ledger.begin("report:old", **fields)
    ledger.finish(
        "report:old",
        outcome="unknown",
        status_code=200,
        error_code="WALMART_REPORT_RECEIPT_PENDING",
    )
    restarted = DbWriteLedger(sqlite_factory)
    with pytest.raises(GatewayError, match="WALMART_WRITE_PENDING_REVIEW"):
        restarted.begin("report:new-window", **fields)
    restarted.begin("report:other-store", **{**fields, "store_code": "HK2615"})
    restarted.resolve("report:old", outcome="ok", note="verified report receipt")
    restarted.begin("report:new-window", **fields)


@pytest.mark.parametrize(
    "other",
    [
        "report_request_create",
        "report_item_versions",
        "report_item_performance_versions",
        "report_additional_v1",
    ],
)
def test_pg_report_creation_serializes_different_keys_for_same_store(pg_factory, other):
    fields = {**FIELDS, "operation_key": "report_request_create"}
    ledger = DbWriteLedger(pg_factory)
    barrier = threading.Barrier(2)
    results = []

    def submit(key, operation):
        barrier.wait()
        try:
            ledger.begin(key, **{**fields, "operation_key": operation})
            results.append("won")
        except GatewayError as error:
            results.append(error.code)

    threads = [
        threading.Thread(target=submit, args=(f"report:race:{i}", op))
        for i, op in enumerate(("report_request_create", other))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert sorted(results) == ["WALMART_WRITE_PENDING_REVIEW", "won"]


def test_actor_scope_open_attempt_survives_a_new_business_key(sqlite_factory):
    ledger = DbWriteLedger(sqlite_factory)
    fields = {**FIELDS, "operation_key": "report_request_create", "actor_uid": "walmart-sem-sync"}
    scope = {
        "store_code": fields["store_code"],
        "operation_key": fields["operation_key"],
        "actor_uid": fields["actor_uid"],
    }
    assert not ledger.has_open_for_actor(**scope)
    ledger.begin("sem:report:old", **fields)
    assert ledger.has_open_for_actor(**scope)
    assert not ledger.has_open_for_actor(**{**scope, "actor_uid": "other-actor"})
    ledger.finish("sem:report:old", outcome="unknown", status_code=None, error_code="TIMEOUT")
    assert ledger.has_open_for_actor(**scope)
    pending = ledger.pending_attempt("sem:report:old")
    assert pending is not None
    ledger.resolve_checked(pending, outcome="ok", evidence_ref="report-receipt")
    assert not ledger.has_open_for_actor(**scope)


def _protected_reports(factory, reply):
    from app.integrations.walmart.client import WalmartResult
    from app.integrations.walmart.gateway import Actor
    from app.integrations.walmart.unified_api import reviewed_registry

    calls = []

    class Client:
        registry = reviewed_registry()
        allowed_stores = frozenset({"CN2601"})

        def call(self, store, operation, *, params, **kwargs):
            calls.append(params["reportType"])
            if len(calls) == 1:
                if isinstance(reply, Exception):
                    raise reply
                return WalmartResult(**reply)
            return WalmartResult(200, {"requestId": "sem-test"})

    gateway = WalmartGateway(
        Client(),
        ledger=DbWriteLedger(factory),
        audit=DbAuditSink(factory),
        protected_non_get=True,
        delegated_stores=Client.allowed_stores,
    )

    def create(kind):
        key = "report_request_create"
        uid = "walmart-finance-recon" if kind == "SETTLEMENT" else "walmart-sem-sync"
        return gateway.call(
            "CN2601",
            key,
            actor=Actor.system(uid, operations={key}, store_codes=Client.allowed_stores),
            params={"reportType": kind, "reportVersion": "v1"},
            body={},
        )

    return create, calls


@pytest.mark.parametrize("factory_name", ["sqlite_factory", "pg_factory"])
def test_definite_settlement_rejection_does_not_lock_sem(request, factory_name):
    factory = request.getfixturevalue(factory_name)
    code = "MISSING_REQUEST_PARAM"
    request_id = uuid4().hex
    error = {"errors": [{"code": code, "severity": "ERROR", "description": "never persist this"}]}
    create, calls = _protected_reports(
        factory, dict(status_code=400, provider_error=error, data=None, request_id=request_id)
    )
    result = create("SETTLEMENT")
    assert result.provider_error == error and result.request_id == request_id
    assert create("SEM_PERFORMANCE").ok
    assert calls == ["SETTLEMENT", "SEM_PERFORMANCE"]
    with factory() as session:
        entries = {
            entry.actor_uid: entry for entry in session.scalars(select(WalmartWriteLedgerEntry))
        }
        old = entries["walmart-finance-recon"]
        assert (old.outcome, old.status_code, old.error_code) == ("provider_error", 400, code)
        assert old.idempotency_key.startswith("gw:") and old.attempts == 1
        records = session.scalars(
            select(WalmartCallAudit).where(WalmartCallAudit.idempotency_key == old.idempotency_key)
        ).all()
        assert len(records) == 2 and {r.outcome for r in records} == {"attempt", "provider_error"}
        assert {r.error_code for r in records} == {None, f"{code}:{request_id}"}
        assert entries["walmart-sem-sync"].error_code == "WALMART_REPORT_RECEIPT_PENDING"
    with pytest.raises(GatewayError, match="WALMART_WRITE_PENDING_REVIEW"):
        create("SEM_PERFORMANCE")
    assert len(calls) == 2


_MISSING = {"code": "MISSING_REQUEST_PARAM"}


@pytest.mark.parametrize(
    "change",
    [
        TimeoutError(),
        ConnectionError(),
        {"status_code": 429},
        {"status_code": 500},
        {"status_code": 408},
        {"request_id": None},
        {"provider_error": None},
        {"provider_error": {"message": "MISSING_REQUEST_PARAM"}},
        {"provider_error": {"code": "INVALID"}},
        {"provider_error": {"errors": [_MISSING, {"code": "OTHER"}]}},
        {"provider_error": {**_MISSING, "requestId": "issued"}},
        {"data": {"requestId": "issued"}},
        {"report_request_id": "issued"},
        {"verification_required": True},
    ],
)
def test_uncertain_report_still_fences_other_reports(sqlite_factory, change):
    reply = dict(status_code=400, data=None, provider_error=_MISSING, request_id=uuid4().hex)
    create, calls = _protected_reports(
        sqlite_factory, change if isinstance(change, Exception) else {**reply, **change}
    )
    if isinstance(change, Exception):
        with pytest.raises(GatewayError):
            create("SETTLEMENT")
    else:
        assert not create("SETTLEMENT").ok
    with sqlite_factory() as session:
        assert session.scalar(select(WalmartWriteLedgerEntry.outcome)) == "unknown"
    with pytest.raises(GatewayError, match="WALMART_WRITE_PENDING_REVIEW"):
        create("SEM_PERFORMANCE")
    assert calls == ["SETTLEMENT"]
