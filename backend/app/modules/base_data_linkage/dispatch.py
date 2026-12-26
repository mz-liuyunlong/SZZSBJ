"""Bounded execution of the durable operating-data queue; no new scheduler."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage.models import change_intents, recalc_work


@dataclass(frozen=True, slots=True)
class BatchOutcome:
    attempted: int
    succeeded: int
    errors: int
    queued: int
    running: int
    failed: int


def queue_counts(session: Session, account: str) -> dict[str, int]:
    counts = dict(queued=0, running=0, done=0, failed=0)
    # A single statement observes both queues in the same database snapshot.
    combined = sa.union_all(
        *(
            sa.select(table.c.status.label("status")).where(
                table.c.source_account_ref == account, q.released_row(table, account)
            )
            for table in (change_intents, recalc_work)
        )
    ).subquery()
    for status, count in session.execute(
        sa.select(combined.c.status, sa.func.count()).group_by(combined.c.status)
    ):
        counts[status] = count
    return counts


def yield_intent(session: Session, claim: q.Claim, previous_cursor: date | None) -> None:
    """Release a committed expansion page without spending another retry attempt."""
    if claim.queue != "intent":
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    table, row, now = q._locked_claim(session, claim)
    cursor = row["cursor_date"]
    if cursor is None or (previous_cursor is not None and cursor <= previous_cursor):
        raise ValueError("BASE_LINKAGE_CURSOR_NOT_ADVANCED")
    session.execute(
        table.update()
        .where(table.c.id == claim.row_id)
        .values(
            **q._released("queued", now, attempts=0),
        )
    )


Processor = Callable[[Session, q.Claim, dict[str, object]], bool]
Progress = Callable[[q.Claim, bool, str], None]


def drain_batch(
    session: Session,
    *,
    account: str,
    process: Processor,
    fence: Callable[[], None],
    progress: Progress,
    limit: int = 4,
) -> BatchOutcome:
    """Claim/commit separately, then publish under both queue and task leases.

    The processor must not commit, and returns False only for an intent page
    that has atomically advanced its cursor. Progress shares the result commit.
    A failed computation is rolled back before recording its retry state.
    """
    if not 1 <= limit <= 20:
        raise ValueError("BASE_LINKAGE_BATCH_LIMIT_INVALID")
    attempted = succeeded = errors = 0
    kinds: tuple[q.QueueKind, q.QueueKind] = ("intent", "work")
    for index in range(limit):
        # Alternation prevents a continuous intent stream starving ready work.
        owned = None
        for kind in (kinds[index % 2], kinds[1 - index % 2]):
            owned = q.claim_next(session, queue=kind, source_account_ref=account)
            fence()
            session.commit()
            if owned is not None:
                break
        if owned is None:
            break
        attempted += 1
        try:
            payload = q.read_claim(session, owned)
            complete = process(session, owned, payload)
            if type(complete) is not bool:
                raise ValueError("BASE_LINKAGE_PROCESSOR_CONTRACT_INVALID")
            if complete:
                status = q.finish(session, owned)
            else:
                cursor = payload.get("cursor_date")
                if cursor is not None and type(cursor) is not date:
                    raise ValueError("BASE_LINKAGE_CURSOR_INVALID")
                yield_intent(session, owned, cursor)
                status = "queued"
            fence()
            progress(owned, True, status)
            session.commit()
            succeeded += 1
        except q.LinkageLeaseLostError:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            # A lost task lease or queue lease must never publish old results.
            code = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else ""
            if code not in q.ERROR_CODES:
                code = "BASE_LINKAGE_EXECUTION_FAILED"
            status = q.fail(session, owned, error_code=code)
            fence()
            progress(owned, False, status)
            session.commit()
            errors += 1
    counts = queue_counts(session, account)
    return BatchOutcome(
        attempted, succeeded, errors, counts["queued"], counts["running"], counts["failed"]
    )
