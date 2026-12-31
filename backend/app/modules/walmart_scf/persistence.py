"""PostgreSQL persistence for the unified Walmart gateway: audit rows + write ledger.

Reviewer requirements (handover 76.13, round 2):

* ``integration_walmart_calls`` — one row per gateway call, including refused ones and
  the ``attempt`` row persisted *before* a write leaves the server. Never bodies.
* ``integration_walmart_write_ledger`` — one row per business write key. ``begin`` is an
  atomic claim (row lock + unique constraint), so two workers cannot both open the same
  key; ``finish`` records the outcome; an ``attempting`` or ``unknown`` entry survives a
  process restart and blocks the key until ``resolve`` closes it after a read-back.

``build_production_gateway`` is the only supported way to construct the gateway for
production: it always wires these two tables in. The in-memory ledger is test-only.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Integer, String, UniqueConstraint, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.integrations.walmart.gateway import (
    LEDGER_OPEN,
    FileOutbox,
    GatewayError,
    WalmartGateway,
    ledger_begin_check,
    ledger_transition_check,
)
from app.integrations.walmart.request_semantics import REPORT_CREATES, WIRE_KEY_PREFIX
from app.integrations.walmart.scf_bridge import OwnerApproval

OPEN_OUTCOMES = LEDGER_OPEN
DEFAULT_OUTBOX_DIR = "/var/lib/szzsbj/walmart-audit-outbox"
OUTBOX_DIR_ENV = "SZZSBJ_WALMART_AUDIT_OUTBOX_DIR"


def _now() -> datetime:
    return datetime.now(UTC)


class WalmartCallAudit(Base):
    __tablename__ = "integration_walmart_calls"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    store_code: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    operation_key: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    risk: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    approval_ref: Mapped[str | None] = mapped_column(String(128))
    idempotency_key: Mapped[str | None] = mapped_column(String(160), index=True)
    contract_sha256: Mapped[str | None] = mapped_column(String(64))
    registry_version: Mapped[str] = mapped_column(String(32), nullable=False)
    request_sha256: Mapped[str | None] = mapped_column(String(64))
    status_code: Mapped[int | None] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    error_code: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, index=True
    )


class WalmartWriteLedgerEntry(Base):
    __tablename__ = "integration_walmart_write_ledger"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_walmart_write_ledger_key"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    store_code: Mapped[str] = mapped_column(String(16), nullable=False)
    operation_key: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    approval_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    request_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    status_code: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )


class DbAuditSink:
    """``AuditSink``: one committed row per ``CallRecord`` in its own short session.

    Any failure propagates: the gateway keeps the record in its outbox, refuses further
    writes until it is flushed, and never pretends the evidence was stored.
    """

    def __init__(self, session_factory: Callable[[], Any]) -> None:
        self._factory = session_factory

    def __call__(self, record: Any) -> None:
        with self._factory() as session:
            session.add(
                WalmartCallAudit(
                    store_code=record.store_code,
                    operation_key=record.operation_key,
                    risk=record.risk,
                    actor_kind=record.actor_kind,
                    actor_uid=record.actor_uid,
                    approval_ref=record.approval_ref,
                    idempotency_key=record.idempotency_key,
                    contract_sha256=record.contract_sha256,
                    registry_version=record.registry_version,
                    request_sha256=record.request_sha256,
                    status_code=record.status_code,
                    outcome=record.outcome,
                    error_code=record.error_code,
                    duration_ms=int(record.duration_ms),
                )
            )
            session.commit()


@dataclass(frozen=True, slots=True)
class PendingWriteAttempt:
    key: str
    store_code: str
    operation_key: str
    request_sha256: str
    attempts: int
    outcome: str
    updated_at: datetime


class DbWriteLedger:
    """``WriteLedger`` on ``integration_walmart_write_ledger``.

    Claim semantics: the row is read ``FOR UPDATE`` (PostgreSQL) so concurrent workers
    serialize on the key; a brand-new key is inserted under the unique constraint and a
    losing inserter sees ``IntegrityError`` -> ``WALMART_WRITE_PENDING_REVIEW``. Nothing
    here is cached in memory, so a restarted process sees exactly the persisted state.

    State machine (``gateway.ledger_transition_check``): ``finish`` only from
    ``attempting``; ``resolve`` only from an open key (attempting / unknown), never from
    ``ok``; a re-claim must match store, operation
    and request digest of the earlier attempt (``WALMART_LEDGER_KEY_REUSED`` /
    ``WALMART_WRITE_PAYLOAD_CHANGED``). ``finish`` and ``resolve`` also lock the row.
    """

    def __init__(self, session_factory: Callable[[], Any]) -> None:
        self._factory = session_factory

    @staticmethod
    def _locked(session: Any, key: str):
        stmt = select(WalmartWriteLedgerEntry).where(WalmartWriteLedgerEntry.idempotency_key == key)
        if session.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        return session.scalar(stmt)

    def begin(
        self,
        key: str,
        *,
        store_code: str,
        operation_key: str,
        actor_uid: str,
        approval_ref: str,
        request_sha256: str,
    ) -> None:
        with self._factory() as session:
            if operation_key in REPORT_CREATES:
                # Serialize report creation by store even across different
                # business keys, workers and date windows.
                if session.get_bind().dialect.name == "postgresql":
                    session.execute(
                        text("SELECT pg_advisory_xact_lock(hashtext(:scope))"),
                        {"scope": f"walmart:report:create:{store_code}"},
                    )
                pending = session.scalars(
                    select(WalmartWriteLedgerEntry).where(
                        WalmartWriteLedgerEntry.store_code == store_code,
                        WalmartWriteLedgerEntry.operation_key.in_(REPORT_CREATES),
                        WalmartWriteLedgerEntry.outcome.in_(OPEN_OUTCOMES),
                    )
                ).all()
                for entry in pending:
                    if (
                        operation_key == "report_request_create"
                        and actor_uid == "walmart-finance-wfs"
                        and approval_ref == key
                        and key.startswith("wfs:report:")
                    ):
                        from app.modules.wfs_fees.report_sync.receipt import independent_settlement

                        if independent_settlement(session, entry, key, request_sha256, _now()):
                            continue
                    raise GatewayError("WALMART_WRITE_PENDING_REVIEW")
            elif key.startswith(WIRE_KEY_PREFIX) and operation_key.startswith("feed_submit_"):
                # Pre-upgrade Feed keys hashed the entire registry. Their payload
                # cannot be inferred from the digest. Drain open legacy keys for
                # this store and feed type before admitting a new automatic key.
                legacy = session.scalar(
                    select(WalmartWriteLedgerEntry.idempotency_key)
                    .where(
                        WalmartWriteLedgerEntry.store_code == store_code,
                        WalmartWriteLedgerEntry.operation_key == operation_key,
                        WalmartWriteLedgerEntry.outcome.in_(OPEN_OUTCOMES),
                        WalmartWriteLedgerEntry.idempotency_key.like("gw:%"),
                        ~WalmartWriteLedgerEntry.idempotency_key.like(WIRE_KEY_PREFIX + "%"),
                    )
                    .limit(1)
                )
                if legacy is not None:
                    raise GatewayError("WALMART_WRITE_PENDING_REVIEW")
            entry = self._locked(session, key)
            if entry is None:
                session.add(
                    WalmartWriteLedgerEntry(
                        idempotency_key=key,
                        store_code=store_code,
                        operation_key=operation_key,
                        actor_uid=actor_uid,
                        approval_ref=approval_ref,
                        request_sha256=request_sha256,
                        outcome="attempting",
                        updated_at=_now(),
                    )
                )
                try:
                    session.commit()
                except IntegrityError:
                    # Lost the race to another worker that inserted the same key first.
                    session.rollback()
                    raise GatewayError("WALMART_WRITE_PENDING_REVIEW") from None
                return
            ledger_begin_check(
                {
                    "outcome": entry.outcome,
                    "store_code": entry.store_code,
                    "operation_key": entry.operation_key,
                    "request_sha256": entry.request_sha256,
                },
                store_code=store_code,
                operation_key=operation_key,
                request_sha256=request_sha256,
            )
            entry.outcome = "attempting"
            entry.actor_uid = actor_uid
            entry.approval_ref = approval_ref
            entry.attempts += 1
            if entry.note and entry.note.startswith("wm429:"):
                entry.note = None
            entry.status_code = None
            entry.error_code = None
            entry.updated_at = _now()
            session.commit()

    def finish_report_throttle(
        self, key: str, *, report_type: str, request_id: str, provider_error: Any
    ) -> None:
        from app.modules.walmart_scf.report_recovery import throttle_note

        self.finish(
            key,
            outcome="unknown",
            status_code=429,
            error_code="WALMART_HTTP_429",
            throttle_note=throttle_note(report_type, request_id, provider_error),
        )

    def finish(
        self,
        key: str,
        *,
        outcome: str,
        status_code: int | None,
        error_code: str | None,
        throttle_note: str | None = None,
    ) -> None:
        with self._factory() as session:
            entry = self._locked(session, key)
            if entry is None:
                raise GatewayError("WALMART_LEDGER_ENTRY_MISSING")
            ledger_transition_check(entry.outcome, to=outcome, via="finish")
            entry.outcome = outcome
            entry.status_code = status_code
            entry.error_code = error_code
            finished = _now()
            if throttle_note is not None:
                started = entry.updated_at
                if started.tzinfo is None:
                    started = started.replace(tzinfo=UTC)
                # Keep both submission and reply inside the read-back window.
                if timedelta(0) <= finished - started < timedelta(minutes=9):
                    entry.note = throttle_note
            entry.updated_at = finished
            session.commit()

    def status(self, key: str) -> str | None:
        with self._factory() as session:
            return session.scalar(
                select(WalmartWriteLedgerEntry.outcome).where(
                    WalmartWriteLedgerEntry.idempotency_key == key
                )
            )

    def resolve(self, key: str, *, outcome: str, note: str) -> None:
        """Reconcile hook: close an open (attempting / unknown) key after a Walmart read-back.

        Targets: ok / failed / provider_error. ``ok`` is terminal; a closed retryable key is
        reopened only through ``begin``.
        """
        with self._factory() as session:
            entry = self._locked(session, key)
            if entry is None:
                raise GatewayError("WALMART_LEDGER_ENTRY_MISSING")
            ledger_transition_check(entry.outcome, to=outcome, via="resolve")
            entry.outcome = outcome
            entry.note = note[:500]
            entry.updated_at = _now()
            session.commit()

    def pending_attempt(self, key: str) -> PendingWriteAttempt | None:
        """Read only; no body, token, credentials, or approval contents."""
        with self._factory() as session:
            entry = self._locked(session, key)
            if entry is None or entry.outcome not in OPEN_OUTCOMES:
                return None
            return PendingWriteAttempt(
                key,
                entry.store_code,
                entry.operation_key,
                entry.request_sha256,
                entry.attempts,
                entry.outcome,
                entry.updated_at,
            )

    def resolve_checked(
        self, attempt: PendingWriteAttempt, *, outcome: str, evidence_ref: str
    ) -> None:
        """Trusted reconciler only, after authoritative read-back; never resubmits.

        The caller must already verify the provider result, its account scope,
        finality, and the absence of any deferred/in-flight remote execution.
        A reference is audit metadata, not proof on its own.
        """
        if (
            outcome not in ("ok", "failed")
            or not isinstance(evidence_ref, str)
            or not re.fullmatch(r"[A-Za-z0-9:._-]{1,128}", evidence_ref)
        ):
            raise GatewayError("WALMART_RECONCILE_EVIDENCE_REQUIRED")
        with self._factory() as session:
            entry = self._locked(session, attempt.key)
            if entry is None:
                raise GatewayError("WALMART_LEDGER_ENTRY_MISSING")
            current = PendingWriteAttempt(
                attempt.key,
                entry.store_code,
                entry.operation_key,
                entry.request_sha256,
                entry.attempts,
                entry.outcome,
                entry.updated_at,
            )
            if current != attempt or current.outcome != "unknown":
                raise GatewayError("WALMART_RECONCILE_ATTEMPT_CHANGED")
            ledger_transition_check(entry.outcome, to=outcome, via="resolve")
            entry.outcome = outcome
            entry.note = "readback:" + evidence_ref
            entry.updated_at = _now()
            session.commit()

    def has_open_for_actor(self, *, store_code: str, operation_key: str, actor_uid: str) -> bool:
        """Prevent a new business key from bypassing an unresolved earlier attempt."""
        with self._factory() as session:
            return (
                session.scalar(
                    select(WalmartWriteLedgerEntry.id)
                    .where(
                        WalmartWriteLedgerEntry.store_code == store_code,
                        WalmartWriteLedgerEntry.operation_key == operation_key,
                        WalmartWriteLedgerEntry.actor_uid == actor_uid,
                        WalmartWriteLedgerEntry.outcome.in_(OPEN_OUTCOMES),
                    )
                    .limit(1)
                )
                is not None
            )

    def open_keys(self, *, limit: int = 200) -> list[str]:
        """Keys a reconcile job must look at (attempting / unknown), oldest first."""
        with self._factory() as session:
            return list(
                session.scalars(
                    select(WalmartWriteLedgerEntry.idempotency_key)
                    .where(WalmartWriteLedgerEntry.outcome.in_(OPEN_OUTCOMES))
                    .order_by(WalmartWriteLedgerEntry.updated_at)
                    .limit(limit)
                )
            )


def build_production_gateway(
    session_factory: Callable[[], Any],
    *,
    identity_provider: Any = None,
    outbox_dir: str | None = None,
    owner_approval: OwnerApproval | None = None,
) -> WalmartGateway:
    """Canonical production entry point: durable audit, ledger and outbox.

    All new business modules use this factory and WalmartGateway.call/pages/call_many.
    The environment selects the independent protected alias during owner-approved
    rollout; no business caller chooses a protocol or route.
    """
    import os

    directory = outbox_dir or os.environ.get(OUTBOX_DIR_ENV, "").strip() or DEFAULT_OUTBOX_DIR
    try:
        outbox = FileOutbox(directory)
    except OSError:
        raise GatewayError("WALMART_AUDIT_OUTBOX_REQUIRED") from None
    return WalmartGateway.from_env(
        audit=DbAuditSink(session_factory),
        ledger=DbWriteLedger(session_factory),
        outbox=outbox,
        identity_provider=identity_provider,
        owner_approval=owner_approval,
    )
