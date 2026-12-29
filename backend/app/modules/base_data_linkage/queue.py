"""Transaction-owned queue primitives, not a new worker or scheduler.

Caller commits intent with source changes. Claim in a short transaction;
heartbeat in a separate transaction; publish results and finish atomically.
An expired or replaced token must roll back the caller's result transaction.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import release_policy
from app.modules.base_data_linkage.models import change_intents, recalc_work

QueueKind = Literal["intent", "work"]
TargetKind = Literal["operating_day", "listing_current", "product_current"]
SOURCE_KINDS = frozenset(
    {
        "sku_detail",
        "sku_profile",
        "sku_identity",
        "fx",
        "storage",
        "wfs_standard",
        "wfs_rate",
        "commission",
        "initial",
    }
)
LEASE = timedelta(minutes=10)
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
MAX_ATTEMPTS = 1 + len(RETRY_DELAYS)
ERROR_CODES = frozenset(
    {
        "BASE_LINKAGE_SOURCE_INCOMPLETE",
        "BASE_LINKAGE_STALE_PRICING_MAPPING",
        "BASE_LINKAGE_STALE_PRICING_RULE",
        "BASE_LINKAGE_PRODUCT_IDENTITY_MISSING",
        "BASE_LINKAGE_RECONCILIATION_FAILED",
        "BASE_LINKAGE_EXECUTION_FAILED",
        "BASE_LINKAGE_LEASE_EXPIRED",
    }
)


class LinkageLeaseLostError(RuntimeError):
    """Caller must roll back any uncommitted business results."""


def _key(value: str, length: int) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > length:
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    return value


@dataclass(frozen=True, slots=True)
class ImpactScope:
    """Old/new scopes stay separate; dates are LA business dates, end exclusive."""

    account_wide: bool = False
    sku_aliases: tuple[str, ...] = ()
    identity_ids: tuple[str, ...] = ()
    store_ids: tuple[str, ...] = ()
    item_ids: tuple[str, ...] = ()
    date_from: date | None = None
    date_to_exclusive: date | None = None

    def payload(self) -> dict[str, object]:
        if type(self.account_wide) is not bool:
            raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
        raw = asdict(self)
        for field in ("sku_aliases", "identity_ids", "store_ids", "item_ids"):
            values = getattr(self, field)
            if not isinstance(values, tuple):
                raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
            raw[field] = sorted({_key(value, 255) for value in values})
        for field in ("date_from", "date_to_exclusive"):
            value = getattr(self, field)
            if value is not None and type(value) is not date:
                raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
            raw[field] = value.isoformat() if value is not None else None
        if self.date_from and self.date_to_exclusive and self.date_from >= self.date_to_exclusive:
            raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
        if not self.account_wide and not any(raw[k] for k in raw if k != "account_wide"):
            raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
        return raw


@dataclass(frozen=True, slots=True)
class Claim:
    queue: QueueKind
    row_id: UUID
    source_account_ref: str
    generation: int
    token: UUID
    attempt: int


def _table(kind: QueueKind) -> sa.Table:
    if kind == "intent":
        return change_intents
    if kind == "work":
        return recalc_work
    raise ValueError("BASE_LINKAGE_SCOPE_INVALID")


def _now(session: Session) -> datetime:
    value = session.scalar(sa.select(sa.func.clock_timestamp()))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise RuntimeError("BASE_LINKAGE_CLOCK_INVALID")
    return value


def _initial(now: datetime) -> dict[str, object]:
    return dict(
        status="queued", generation=1, attempts=0, not_before=now, requested_at=now, updated_at=now
    )


def record_intent(
    session: Session,
    *,
    source_account_ref: str,
    source_kind: str,
    source_event_key: str,
    old_scope: ImpactScope | None,
    new_scope: ImpactScope | None,
) -> UUID:
    """An identical event is idempotent; different payload under same key is an error."""
    account = _key(source_account_ref, 128)
    event_key = _key(source_event_key, 255)
    if source_kind not in SOURCE_KINDS or (old_scope is None and new_scope is None):
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    old = old_scope.payload() if old_scope is not None else None
    new = new_scope.payload() if new_scope is not None else None
    digest = hashlib.sha256(
        json.dumps([old, new], sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    table = change_intents
    stmt = insert(table).values(
        id=uuid4(),
        source_account_ref=account,
        source_kind=source_kind,
        source_event_key=event_key,
        payload_hash=digest,
        old_scope=old,
        new_scope=new,
        **_initial(_now(session)),
    )
    created = session.execute(
        stmt.on_conflict_do_nothing(
            index_elements=[
                table.c.source_account_ref,
                table.c.source_kind,
                table.c.source_event_key,
            ]
        ).returning(table.c.id)
    ).scalar_one_or_none()
    if created is not None:
        return created
    existing = session.execute(
        sa.select(table.c.id, table.c.payload_hash).where(
            table.c.source_account_ref == account,
            table.c.source_kind == source_kind,
            table.c.source_event_key == event_key,
        )
    ).one()
    if existing.payload_hash != digest:
        raise ValueError("BASE_LINKAGE_EVENT_KEY_CONFLICT")
    return existing.id


def _utc(value: datetime) -> datetime:
    # SQLite fixtures round-trip timestamps without timezone metadata.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _locked_claim(session: Session, claim: Claim):
    table = _table(claim.queue)
    row = (
        session.execute(
            sa.select(table)
            .where(
                table.c.id == claim.row_id,
                table.c.source_account_ref == claim.source_account_ref,
            )
            .with_for_update()
        )
        .mappings()
        .one_or_none()
    )
    now = _now(session)  # after taking the lock, not before waiting for it
    if (
        row is None
        or row["status"] != "running"
        or row["claim_token"] != claim.token
        or row["claimed_generation"] != claim.generation
        or row["lease_until"] is None
        or _utc(row["lease_until"]) <= now
    ):
        raise LinkageLeaseLostError("BASE_LINKAGE_LEASE_LOST")
    return table, row, now


def enqueue_work(
    session: Session, *, claim: Claim, target_kind: TargetKind, business_date: date | None = None
) -> UUID:
    """Only an owned intent may expand work, in the same transaction as its cursor."""
    if claim.queue != "intent":
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    if target_kind == "operating_day" and type(business_date) is date:
        scope = business_date.isoformat()
    elif target_kind in ("listing_current", "product_current") and business_date is None:
        scope = "current"
    else:
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    _, _, now = _locked_claim(session, claim)
    return _upsert_work_scopes(
        session, claim.source_account_ref, target_kind, [scope], claim.row_id, now
    )[0]


def _upsert_work_scopes(
    session: Session,
    account: str,
    kind: TargetKind,
    scopes: list[str],
    intent_id: UUID,
    now: datetime,
) -> list[UUID]:
    if not scopes:
        return []
    table = recalc_work
    c = table.c
    stmt = insert(table).values(
        [
            dict(
                id=uuid4(),
                source_account_ref=account,
                target_kind=kind,
                scope_key=scope,
                last_intent_id=intent_id,
                **_initial(now),
            )
            for scope in scopes
        ]
    )
    running = c.status == "running"
    stmt = stmt.on_conflict_do_update(
        index_elements=[c.source_account_ref, c.target_kind, c.scope_key],
        set_={
            "generation": c.generation + 1,
            "status": sa.case((running, "running"), else_="queued"),
            "attempts": sa.case((running, c.attempts), else_=0),
            "not_before": now,
            "requested_at": now,
            "updated_at": now,
            "finished_at": None,
            "last_error_code": None,
            "last_intent_id": intent_id,
        },
    ).returning(c.id)
    return list(session.scalars(stmt))


def enqueue_product_identities(session: Session, claim: Claim) -> int:
    """Atomically fan out an owned current projection into independent SKU work.

    The parent only completes planning. Its children are separate durable
    work items. No SKU business writes or commits occur here.
    """
    if claim.queue != "work":
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    _, row, now = _locked_claim(session, claim)
    if row["target_kind"] != "product_current" or row["scope_key"] != "current":
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    # Read all account identities, including inactive mappings with old caches.
    # Never lock source rows during planning or cross account boundaries.
    source = sa.table(
        "dwd_lingxing_sku_identity_index",
        sa.column("id", sa.Uuid()),
        sa.column("source_account_ref", sa.String()),
        sa.column("provider", sa.String()),
    )
    cursor = None
    count = 0
    while True:
        stmt = sa.select(source.c.id).where(
            source.c.source_account_ref == claim.source_account_ref,
            source.c.provider == "lingxing",
        )
        if cursor is not None:
            stmt = stmt.where(source.c.id > cursor)
        ids = list(session.scalars(stmt.order_by(source.c.id).limit(256)))
        if not ids:
            return count
        _upsert_work_scopes(
            session,
            claim.source_account_ref,
            "product_current",
            [str(identity_id) for identity_id in ids],
            row["last_intent_id"],
            now,
        )
        count += len(ids)
        cursor = ids[-1]


def _released(
    status: str,
    now: datetime,
    *,
    attempts: int,
    delay: timedelta = timedelta(),
    error: str | None = None,
) -> dict[str, object]:
    return dict(
        status=status,
        attempts=attempts,
        claimed_generation=None,
        claim_token=None,
        lease_until=None,
        heartbeat_at=None,
        not_before=now + delay,
        updated_at=now,
        finished_at=now if status in ("done", "failed") else None,
        last_error_code=error,
    )


def released_row(table, account):
    """Check the owning intent before locking, expiring or retrying any work."""
    allowed = set()
    if release_policy.allow_operating():
        allowed.update(SOURCE_KINDS - {"wfs_rate"})
    if release_policy.allow_wfs_period_write():
        allowed.add("wfs_rate")
    c = change_intents.c
    permitted = c.source_kind.in_(sorted(allowed))
    if table is change_intents:
        return permitted
    return sa.exists(
        sa.select(c.id).where(
            c.id == table.c.last_intent_id,
            c.source_account_ref == account,
            permitted,
            sa.or_(c.source_kind != "wfs_rate", table.c.target_kind == "operating_day"),
        )
    )


def require_released(kind):
    if kind not in SOURCE_KINDS or not (
        release_policy.allow_wfs_period_write()
        if kind == "wfs_rate"
        else release_policy.allow_operating()
    ):
        raise RuntimeError("BASE_LINKAGE_SOURCE_PAUSED")


def claim_next(
    session: Session, *, queue: QueueKind, source_account_ref: str, wfs_only: bool = False
) -> Claim | None:
    """One account, one row. Expired leases consume the same bounded retry budget."""
    table = _table(queue)
    account = _key(source_account_ref, 128)
    c = table.c
    priority = sa.true()
    if wfs_only:
        priority = (
            c.source_kind == "wfs_rate"
            if queue == "intent"
            else c.last_intent_id.in_(
                sa.select(change_intents.c.id).where(
                    change_intents.c.source_account_ref == account,
                    change_intents.c.source_kind == "wfs_rate",
                )
            )
        )
    for _ in range(32):
        now = _now(session)
        row = (
            session.execute(
                sa.select(table)
                .where(
                    c.source_account_ref == account,
                    released_row(table, account),
                    priority,
                    sa.or_(
                        sa.and_(c.status == "queued", c.not_before <= now),
                        sa.and_(c.status == "running", c.lease_until <= now),
                    ),
                )
                .order_by(c.not_before, c.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        now = _now(session)
        attempts = row["attempts"]
        if row["status"] == "running" and row["generation"] != row["claimed_generation"]:
            attempts = 0
        if attempts >= MAX_ATTEMPTS:
            session.execute(
                table.update()
                .where(c.id == row["id"])
                .values(
                    **_released(
                        "failed",
                        now,
                        attempts=attempts,
                        error="BASE_LINKAGE_LEASE_EXPIRED",
                    )
                )
            )
            continue
        token = uuid4()
        session.execute(
            table.update()
            .where(c.id == row["id"])
            .values(
                status="running",
                claimed_generation=row["generation"],
                claim_token=token,
                attempts=attempts + 1,
                heartbeat_at=now,
                lease_until=now + LEASE,
                updated_at=now,
                finished_at=None,
                last_error_code=None,
            )
        )
        return Claim(queue, row["id"], account, row["generation"], token, attempts + 1)
    return None


def heartbeat(session: Session, claim: Claim) -> None:
    table, _, now = _locked_claim(session, claim)
    session.execute(
        table.update()
        .where(table.c.id == claim.row_id)
        .values(
            heartbeat_at=now,
            lease_until=now + LEASE,
            updated_at=now,
        )
    )


def advance_intent(session: Session, claim: Claim, cursor_date: date) -> None:
    """Commit with all work for this expansion page; never advance on a failed page."""
    if claim.queue != "intent" or type(cursor_date) is not date:
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    table, row, now = _locked_claim(session, claim)
    if row["cursor_date"] is not None and cursor_date <= row["cursor_date"]:
        raise ValueError("BASE_LINKAGE_CURSOR_NOT_ADVANCED")
    session.execute(
        table.update()
        .where(table.c.id == claim.row_id)
        .values(
            cursor_date=cursor_date,
            updated_at=now,
        )
    )


def finish(session: Session, claim: Claim) -> str:
    """Fence the result commit; a newer generation always remains queued."""
    table, row, now = _locked_claim(session, claim)
    newer = row["generation"] != claim.generation
    status = "queued" if newer else "done"
    session.execute(
        table.update()
        .where(table.c.id == claim.row_id)
        .values(
            **_released(
                status,
                now,
                attempts=0 if newer else row["attempts"],
            )
        )
    )
    return status


def fail(session: Session, claim: Claim, *, error_code: str) -> str:
    """Call only after rolling back the failed business transaction."""
    if error_code not in ERROR_CODES:
        raise ValueError("BASE_LINKAGE_ERROR_CODE_INVALID")
    table, row, now = _locked_claim(session, claim)
    newer = row["generation"] != claim.generation
    attempts = 0 if newer else row["attempts"]
    status = "failed" if attempts >= MAX_ATTEMPTS else "queued"
    delay = RETRY_DELAYS[attempts - 1] if 0 < attempts < MAX_ATTEMPTS else timedelta()
    session.execute(
        table.update()
        .where(table.c.id == claim.row_id)
        .values(
            **_released(
                status,
                now,
                attempts=attempts,
                delay=delay,
                error=None if newer else error_code,
            )
        )
    )
    return status


def retry_failed(
    session: Session, *, queue: QueueKind, source_account_ref: str, row_id: UUID
) -> bool:
    """Explicit same-account retry; no deletion or cursor reset."""
    table = _table(queue)
    account = _key(source_account_ref, 128)
    now = _now(session)
    result = session.execute(
        table.update()
        .where(
            table.c.id == row_id,
            table.c.source_account_ref == account,
            released_row(table, account),
            table.c.status == "failed",
        )
        .values(**_released("queued", now, attempts=0))
        .returning(table.c.id)
    )
    return result.scalar_one_or_none() is not None


def read_claim(session: Session, claim: Claim) -> dict[str, object]:
    """Read payload/cursor without holding a lock during calculation.

    This is not a publication fence: call finish in the result transaction.
    """
    table = _table(claim.queue)
    stmt = sa.select(table)
    if table is recalc_work:
        t = change_intents
        stmt = stmt.add_columns(
            sa.select(t.c.source_kind)
            .where(
                t.c.id == table.c.last_intent_id, t.c.source_account_ref == claim.source_account_ref
            )
            .scalar_subquery()
            .label("source_kind")
        )
    row = (
        session.execute(
            stmt.where(
                table.c.id == claim.row_id,
                table.c.source_account_ref == claim.source_account_ref,
                table.c.status == "running",
                table.c.claim_token == claim.token,
                table.c.claimed_generation == claim.generation,
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None or row["lease_until"] is None or _utc(row["lease_until"]) <= _now(session):
        raise LinkageLeaseLostError("BASE_LINKAGE_LEASE_LOST")
    return dict(row)
