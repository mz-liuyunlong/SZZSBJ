"""Refresh shipment evidence. Only a complete Walmart read can return cartons to packing."""

from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select

from app.core.api import ApiError
from app.modules.pmc_domestic.packing_service import (
    PackingService,
    conflict,
    require_writable_database,
)
from app.modules.pmc_wfs.creation_models import WfsCreation, WfsCreationEvent, WfsCreationTicket
from app.modules.pmc_wfs.creation_service import bound, delivery_state
from app.modules.pmc_wfs.creation_worker import _held, _snapshot, release_holds, shipments_of
from app.modules.pmc_wfs.holds import domestic_packing_lock_key

CANCELLED = {"CANCELLED", "CANCELED", "已取消"}


def cancelled(value):
    return str(value or "").strip().upper() in CANCELLED


class StatusResult(BaseModel):
    ticket_id: UUID
    statuses: dict[str, str]
    released_boxes: int
    cancelled: bool


def locked_ticket(session, op, ticket_id):
    PackingService(session).lock(domestic_packing_lock_key(op.source_account_ref))
    t = session.scalar(
        select(WfsCreationTicket)
        .where(WfsCreationTicket.id == ticket_id, WfsCreationTicket.operation_id == op.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        not t
        or not bound(op, t)
        or delivery_state(t) != "ACCEPTED"
        or not t.inbound_order_id
        or t.state != "SUCCEEDED"
    ):
        conflict("WFS_RESULT_UNKNOWN")
    return t


def read_status(gateway, op, t):
    try:
        values = shipments_of(gateway.reconcile(t.inbound_order_id, _snapshot(op, t)))
    except (TypeError, ValueError):
        conflict("WFS_RESULT_UNKNOWN")
    except Exception as exc:
        from app.modules.pmc_wfs.creation_task import LeaseLost

        if isinstance(exc, LeaseLost):
            raise
        raise ApiError(code="WFS_READBACK_UNAVAILABLE", status_code=502) from None
    statuses = {r["shipment_id"]: str(r.get("status") or "").strip().upper() for r in values}
    if not statuses or set(statuses) != set(t.result["shipments"]) or not all(statuses.values()):
        conflict("WFS_RESULT_UNKNOWN")
    return statuses


def refresh_ticket(session, gateway, op, ticket_id, actor):
    require_writable_database(session)
    t = locked_ticket(session, op, ticket_id)
    records = t.result["shipments"]
    if t.result.get("cancelled_at"):
        return StatusResult(
            ticket_id=t.id,
            statuses={k: r["status"] for k, r in records.items()},
            released_boxes=0,
            cancelled=True,
        )
    statuses = read_status(gateway, op, t)
    released = 0
    stamp = datetime.now(UTC).isoformat()
    result = {
        **t.result,
        "platform_checked_at": stamp,
        "status_attempted_at": stamp,
        "shipments": {k: {**r, "status": statuses[k]} for k, r in records.items()},
    }
    complete = all(cancelled(v) for v in statuses.values())
    if complete:
        if not _held(session, t):
            conflict("WFS_BOXES_CHANGED")
        released = release_holds(session, op.id, t, "WALMART_CANCELLED")
        result["cancelled_at"] = stamp
        result.pop("fc_check", None)
        result.pop("cancel_pending", None)
    t.result = result
    session.add(
        WfsCreationEvent(
            operation_id=op.id,
            actor_uid=actor,
            kind="shipment_status",
            evidence={"ticket_id": str(t.id), "statuses": statuses, "released_boxes": released},
        )
    )
    return StatusResult(
        ticket_id=t.id, statuses=statuses, released_boxes=released, cancelled=complete
    )


def refresh_due(factory, gateway, account, lease):
    """Bound scheduled traffic to tickets with cancellation evidence or an open request."""
    import logging

    from sqlalchemy import func, or_

    from app.modules.pmc_wfs.creation_task import LeaseLost
    from app.modules.pmc_wfs.lingxing_models import LingxingWfsShipment as Cargo

    with factory() as session:
        hint = (
            select(Cargo.id)
            .where(
                Cargo.source_account_ref == account,
                Cargo.store_mapping_status == "mapped",
                Cargo.store_id == WfsCreation.store_id,
                Cargo.missing_since.is_(None),
                or_(
                    func.upper(Cargo.shipment_status).in_(CANCELLED),
                    Cargo.lingxing_status_name == "已取消",
                ),
                WfsCreationTicket.result["shipments"].op("?")(Cargo.shipment_id),
            )
            .exists()
        )
        due = session.execute(
            select(WfsCreation.id, WfsCreationTicket.id)
            .join(WfsCreationTicket, WfsCreationTicket.operation_id == WfsCreation.id)
            .where(
                WfsCreation.source_account_ref == account,
                WfsCreationTicket.state == "SUCCEEDED",
                WfsCreationTicket.result["cancelled_at"].as_string().is_(None),
                or_(WfsCreationTicket.result["cancel_pending"].as_string().is_not(None), hint),
            )
            .order_by(
                func.coalesce(
                    WfsCreationTicket.result["status_attempted_at"].as_string(),
                    WfsCreationTicket.result["platform_checked_at"].as_string(),
                )
                .asc()
                .nulls_first(),
                WfsCreationTicket.id,
            )
            .limit(10)
        ).all()
    for ident, ticket_id in due:
        lease.beat()
        with factory() as session:
            try:
                op = session.get(WfsCreation, ident)
                from app.modules.pmc_wfs.shipment_cancel import dispatch_once

                dispatch_once(session, gateway, op, ticket_id, lease)
                refresh_ticket(session, gateway, op, ticket_id, "wfs-worker")
                lease.guard(session)
                session.commit()
            except LeaseLost:
                raise
            except ApiError as exc:
                session.rollback()
                # Unavailable stores must not occupy every slot on the next cycle.
                failed = session.get(WfsCreationTicket, ticket_id, with_for_update=True)
                if failed is not None:
                    require_writable_database(session)
                    failed.result = {
                        **failed.result,
                        "status_attempted_at": datetime.now(UTC).isoformat(),
                    }
                    lease.guard(session)
                    session.commit()
                logging.getLogger(__name__).warning(
                    "wfs_status_pending ticket=%s code=%s", ticket_id, exc.code
                )
