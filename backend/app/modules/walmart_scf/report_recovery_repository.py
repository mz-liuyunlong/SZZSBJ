"""Bounded read-back claims and evidence on the existing report ledger row."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.integrations.walmart.gateway import ledger_transition_check
from app.integrations.walmart.reports_catalog import REPORT_TYPES
from app.modules.walmart_scf.persistence import WalmartWriteLedgerEntry as Entry

_PENDING = (
    Entry.operation_key == "report_request_create",
    Entry.outcome == "unknown",
    Entry.status_code == 429,
    Entry.error_code == "WALMART_HTTP_429",
    Entry.note.like("wm429:%"),
)
_ID = re.compile("[0-9a-f]{32}")


@dataclass(frozen=True)
class Claim:
    store: str
    key: str
    report_type: str
    at: datetime
    token: str
    attempts: int
    first: str
    checks: int


def due_stores(factory: Callable[[], Any], now: datetime) -> list[str]:
    with factory() as session:
        return list(
            session.scalars(
                select(Entry.store_code)
                .where(*_PENDING, Entry.updated_at <= now - timedelta(minutes=10))
                .distinct()
                .order_by(Entry.store_code)
            )
        )


def claim(factory: Callable[[], Any], store: str, now: datetime) -> Claim | None:
    with factory() as session:
        row = session.scalar(
            select(Entry)
            .where(*_PENDING, Entry.store_code == store)
            .with_for_update(skip_locked=True)
        )
        if not row or not row.note:
            return None
        parts = row.note.split(":")
        if len(parts) not in (4, 7) or parts[1] not in REPORT_TYPES or not _ID.fullmatch(parts[2]):
            return None
        updated = (
            row.updated_at.astimezone(UTC)
            if row.updated_at.tzinfo
            else row.updated_at.replace(tzinfo=UTC)
        )
        if len(parts) == 4:
            at, first, checks = updated, "", 0
        else:
            if not re.fullmatch("[0-9]{10}", parts[4]) or not re.fullmatch("[1-5]", parts[6]):
                return None
            at, first, checks = datetime.fromtimestamp(int(parts[4]), UTC), parts[5], int(parts[6])
            if first and not _ID.fullmatch(first):
                return None
        if now - updated < timedelta(minutes=10) or now - at < timedelta(
            minutes=60 if first else 15
        ):
            return None
        if now - at > timedelta(hours=24) or checks >= 5:
            row.note = "manual:" + row.note
            session.commit()
            return None
        token = ":".join(parts[:4] + [str(int(at.timestamp())), first, str(checks + 1)])
        work = Claim(
            store, row.idempotency_key, parts[1], at, token, row.attempts, first, checks + 1
        )
        row.note = token
        row.updated_at = now
        session.commit()
        return work


def complete(
    factory: Callable[[], Any], work: Claim, now: datetime, verdict: str, reference: str | None
) -> str:
    with factory() as session:
        row = session.scalar(
            select(Entry)
            .where(
                *_PENDING,
                Entry.store_code == work.store,
                Entry.idempotency_key == work.key,
                Entry.attempts == work.attempts,
                Entry.note == work.token,
            )
            .with_for_update()
        )
        if row is None:
            return "stale"
        state = "retry"
        if (
            verdict == "empty"
            and reference
            and _ID.fullmatch(reference)
            and reference != work.first
        ):
            if work.first and now - work.at >= timedelta(minutes=60):
                ledger_transition_check(row.outcome, to="failed", via="resolve")
                row.outcome = "failed"
                row.note = "readback:" + work.token + ":" + reference
                state = "failed"
            elif not work.first and work.checks < 5:
                row.note = work.token.replace("::", ":" + reference + ":")
                state = "first_empty"
        if state == "retry" and (verdict != "retry" or work.checks >= 5):
            row.note = "manual:" + work.token
            state = "manual"
        row.updated_at = now
        session.commit()
        return state
