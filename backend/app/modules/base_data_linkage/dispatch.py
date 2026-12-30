"""Bounded execution of the durable operating-data queue; no new scheduler."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from time import monotonic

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
    sku_progress: bool = False
    lock_wait: bool = False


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
    from app.modules.base_data_linkage import scoped, sku_batch

    batched = (
        process is scoped.process
        and q.release_policy.allow_operating()
        and session.get_bind().dialect.name == "postgresql"
    )
    deadline = monotonic() + 15
    priority = batched and q.release_policy.allow_wfs_period_write()
    sku_progress = False
    lock_wait = False
    attempted = succeeded = errors = 0
    kinds: tuple[q.QueueKind, q.QueueKind] = ("intent", "work")
    for index in range(limit):
        # Alternation prevents a continuous intent stream starving ready work.
        if batched and index and monotonic() >= deadline:
            break
        owned = None
        order = (kinds[index % 2], kinds[1 - index % 2])
        if priority and index < 2:
            for kind in order:
                owned = q.claim_next(session, queue=kind, source_account_ref=account, wfs_only=True)
                if owned is not None:
                    break
        for kind in order:
            if owned is None:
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
            group = None
            if (
                batched
                and owned.queue == "work"
                and payload["target_kind"] == "operating_day"
                and payload["source_kind"] == "sku_detail"
            ):
                group = sku_batch.replay_group(session, owned, payload)
            if batched and owned.queue == "intent" and payload["source_kind"] == "sku_profile":
                sku_batch.acquire(session, account)
            try:
                complete = True if group else process(session, owned, payload)
            except sa.exc.OperationalError as exc:
                if (
                    batched
                    and payload["source_kind"] in ("sku_detail", "sku_profile")
                    and sku_batch.lock_timeout(exc)
                ):
                    raise sku_batch.AccountBusy from exc
                raise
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
            for peer in group or ():
                progress(peer, True, "done")
            session.commit()
            if batched and payload.get("source_kind") in sku_batch.SKU_KINDS:
                sku_progress = True
            extras = len(group or ())
            attempted += extras
            succeeded += 1 + extras
        except sku_batch.AccountBusy:
            session.rollback()
            sku_batch.defer(session, owned)
            fence()
            session.commit()
            attempted -= 1
            lock_wait = owned.attempt == 1 and not attempted
            break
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
    if sku_progress and (counts["queued"] or counts["running"]):
        sku_progress = not sku_batch.has_blockers(session, account)
    if lock_wait and counts["queued"]:
        lock_wait = not sku_batch.has_blockers(session, account)
    return BatchOutcome(
        attempted,
        succeeded,
        errors,
        counts["queued"],
        counts["running"],
        counts["failed"],
        sku_progress,
        lock_wait,
    )
