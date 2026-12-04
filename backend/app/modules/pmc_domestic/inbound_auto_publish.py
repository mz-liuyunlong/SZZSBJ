"""Publish the batch board after a task-center sync; never call Lingxing.

Called by the governed domestic sync handler when a ``domesticBatchDetailList`` or
``domesticWarehouseStatement`` run succeeds. It pairs the account's latest successful run
of each feed and, for every warehouse both runs collected, publishes one board version
through the existing :class:`InboundPublisher` (same checks: same account, succeeded runs,
zero-stock snapshot, contiguous windows, source evidence). The warehouses are published in
one transaction: if any one fails, none is published and every warehouse keeps its current
version. Each outcome is recorded as an event on the triggering run.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.integration_sync.models import (
    ApiRawRequestRef,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    utc_now,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.pmc_domestic.inbound_builder import InboundDataError
from app.modules.pmc_domestic.inbound_models import DomesticBoardPublication as Pub
from app.modules.pmc_domestic.inbound_publisher import InboundPublisher

logger = logging.getLogger("app.pmc_domestic.inbound_auto_publish")

BATCH_INTERFACE = "domesticBatchDetailList"
STATEMENT_INTERFACE = "domesticWarehouseStatement"
# Both feeds run on the same daily schedule; a pair further apart than this is not a
# consistent snapshot, so the board waits for the other feed's next success.
PAIR_MAX_GAP = timedelta(hours=12)


@dataclass(frozen=True, slots=True)
class AutoPublishOutcome:
    warehouse_id: str
    status: str  # published | unchanged | failed | rolled_back
    code: str
    publication_id: UUID | None = None


def _latest_succeeded(
    session: Session, account: str, interface_key: str
) -> IntegrationSyncRun | None:
    clauses = [
        IntegrationSyncRun.provider == "lingxing",
        IntegrationSyncRun.interface_key == interface_key,
        IntegrationSyncRun.source_account_ref == account,
        IntegrationSyncRun.status == "succeeded",
        IntegrationSyncRun.finished_at.is_not(None),
    ]
    if interface_key == STATEMENT_INTERFACE:
        # A backfill statement run covers an old window; publishing it would replace the
        # board with that window. Only rolling runs (manual / schedule / retry) pair.
        clauses.append(IntegrationSyncRun.trigger_type != "backfill")
    return session.scalars(
        select(IntegrationSyncRun)
        .where(*clauses)
        .order_by(IntegrationSyncRun.finished_at.desc())
        .limit(1)
    ).first()


def _scoped_warehouses(session: Session, run_id: UUID) -> set[str]:
    refs = session.scalars(
        select(ApiRawRequestRef).where(
            ApiRawRequestRef.run_id == run_id, ApiRawRequestRef.is_success.is_(True)
        )
    )
    out: set[str] = set()
    for ref in refs:
        wid = (ref.request_safe_params or {}).get("wids")
        if wid is None or not str(wid).strip():
            # An unscoped page means the run is not a per-warehouse snapshot.
            return set()
        out.add(str(wid).strip())
    return out


def plan_inbound_publication(
    session: Session, account: str
) -> tuple[IntegrationSyncRun, IntegrationSyncRun, list[str]] | None:
    """The run pair and warehouses to publish, or ``None`` when no consistent pair exists."""

    batch = _latest_succeeded(session, account, BATCH_INTERFACE)
    statement = _latest_succeeded(session, account, STATEMENT_INTERFACE)
    if batch is None or statement is None:
        return None
    assert batch.finished_at is not None and statement.finished_at is not None
    if abs(batch.finished_at - statement.finished_at) > PAIR_MAX_GAP:
        return None
    warehouses = _scoped_warehouses(session, batch.id) & _scoped_warehouses(session, statement.id)
    return batch, statement, sorted(warehouses)


def publish_latest_inbound(
    session: Session, trigger_run_id: UUID, account: str, source_timezone: str
) -> list[AutoPublishOutcome]:
    """Publish every changed warehouse together, or none of them.

    All new versions go into one transaction. If any warehouse fails its checks, the whole
    transaction is rolled back and every warehouse keeps its current version, so the board
    never shows some warehouses on new data and others on old data.
    """

    plan = plan_inbound_publication(session, account)
    if plan is None:
        return []
    batch, statement, warehouses = plan
    outcomes: list[AutoPublishOutcome] = []
    pending: list[str] = []
    for warehouse in warehouses:
        current = session.scalars(
            select(Pub).where(
                Pub.source_account_ref == account,
                Pub.source_warehouse_id == warehouse,
                Pub.is_current.is_(True),
            )
        ).first()
        if (
            current is not None
            and current.batch_run_id == batch.id
            and list(current.statement_run_ids) == [str(statement.id)]
        ):
            outcomes.append(AutoPublishOutcome(warehouse, "unchanged", "INBOUND_AUTO_UNCHANGED"))
        else:
            pending.append(warehouse)

    published: list[AutoPublishOutcome] = []
    failure: AutoPublishOutcome | None = None
    for warehouse in pending:
        try:
            identity = InboundPublisher(session).publish(
                account=account,
                warehouse=warehouse,
                batch_run_id=batch.id,
                statement_run_ids=[statement.id],
                source_timezone=source_timezone,
                commit=False,
            )
        except InboundDataError as error:
            failure = AutoPublishOutcome(warehouse, "failed", str(error))
            break
        except Exception:
            failure = AutoPublishOutcome(warehouse, "failed", "INBOUND_PUBLICATION_FAILED")
            break
        published.append(
            AutoPublishOutcome(warehouse, "published", "INBOUND_AUTO_PUBLISHED", identity)
        )

    if failure is None:
        session.commit()
        outcomes.extend(published)
    else:
        session.rollback()
        outcomes.append(failure)
        outcomes.extend(
            AutoPublishOutcome(w, "rolled_back", "INBOUND_AUTO_ROLLED_BACK")
            for w in pending
            if w != failure.warehouse_id
        )
    outcomes.sort(key=lambda o: o.warehouse_id)
    _record(session, trigger_run_id, batch.id, statement.id, outcomes)
    return outcomes


def _record(
    session: Session,
    run_id: UUID,
    batch_run_id: UUID,
    statement_run_id: UUID,
    outcomes: list[AutoPublishOutcome],
) -> None:
    repository = IntegrationSyncRepository(session)
    for outcome in outcomes:
        logger.info(
            "pmc_domestic_inbound_auto_publish run_id=%s warehouse=%s status=%s code=%s",
            run_id,
            outcome.warehouse_id,
            outcome.status,
            outcome.code,
        )
        repository.add_event(
            IntegrationSyncRunEvent(
                run_id=run_id,
                sequence_no=repository.next_event_sequence(run_id),
                event_type="post_publish",
                from_status=None,
                to_status=None,
                message_code=outcome.code,
                safe_details={
                    "warehouse_id": outcome.warehouse_id,
                    "status": outcome.status,
                    "batch_run_id": str(batch_run_id),
                    "statement_run_id": str(statement_run_id),
                    "publication_id": str(outcome.publication_id)
                    if outcome.publication_id
                    else None,
                },
                occurred_at=utc_now(),
                actor_ref="system:pmc-domestic-auto-publish",
            )
        )
        session.flush()
    session.commit()
