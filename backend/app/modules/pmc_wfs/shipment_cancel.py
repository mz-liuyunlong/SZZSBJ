"""Single approval and one dispatch per locally bound inbound order."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.integrations.walmart.client import WriteLeaseLost
from app.modules.pmc_domestic.packing_service import conflict, require_writable_database
from app.modules.pmc_wfs.creation_models import WfsCreationEvent
from app.modules.pmc_wfs.creation_worker import _held, _snapshot
from app.modules.pmc_wfs.shipment_status import locked_ticket, read_status


class CancelCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    inbound_order_id: str = Field(min_length=1, max_length=128)
    shipment_ids: list[str] = Field(min_length=1, max_length=5000)
    reason: str = Field(min_length=1, max_length=300)
    confirmed: StrictBool


class CancelResult(BaseModel):
    ticket_id: UUID
    state: Literal["requested", "verifying", "cancelled", "blocked"]


def approved_snapshot(op, t, approval):
    return {**_snapshot(op, t), "approval_ref": approval["approval_ref"], "confirmation": approval}


def request_cancel(svc, ident, ticket_id, body, actor):
    s = svc.s
    require_writable_database(s)
    op = svc.operation(ident)
    t = locked_ticket(s, op, ticket_id)
    if (
        not body.confirmed
        or t.inbound_order_id != body.inbound_order_id
        or sorted(body.shipment_ids) != sorted(t.result["shipments"])
    ):
        conflict("WFS_CANCEL_SCOPE_CHANGED")
    if t.result.get("cancelled_at"):
        return CancelResult(ticket_id=t.id, state="cancelled")
    if t.result.get("cancel_pending"):
        return CancelResult(ticket_id=t.id, state=t.result["cancel_pending"])
    if not _held(s, t):
        conflict("WFS_BOXES_CHANGED")
    svc.task_check(s, op.source_account_ref)
    approval = {
        "by": actor,
        "at": datetime.now(UTC).isoformat(),
        "approval_ref": "cancel:" + str(uuid4()),
        "reason": body.reason,
        "order": body.inbound_order_id,
        "shipments": sorted(body.shipment_ids),
        "binding": t.result["binding"],
    }
    snapshot = approved_snapshot(op, t, approval)
    svc.gateway.check(snapshot, "cancel")
    svc.gateway.check(snapshot, "reconcile")
    t.result = {**t.result, "cancel_pending": "requested", "cancel_approval": approval}
    s.add(
        WfsCreationEvent(
            operation_id=op.id,
            actor_uid=actor,
            kind="cancel_approved",
            evidence={"ticket_id": str(t.id), **approval},
        )
    )
    s.commit()
    return CancelResult(ticket_id=t.id, state="requested")


def dispatch_once(session, gateway, op, ticket_id, lease):
    t = locked_ticket(session, op, ticket_id)
    if t.result.get("cancel_pending") != "requested":
        return
    require_writable_database(session)
    a = t.result["cancel_approval"]
    order = t.inbound_order_id
    if (
        a["order"] != order
        or a["binding"] != t.result["binding"]
        or a["shipments"] != sorted(t.result["shipments"])
        or not _held(session, t)
    ):
        conflict("WFS_CANCEL_SCOPE_CHANGED")
    snapshot = approved_snapshot(op, t, a)
    gateway.check(snapshot, "cancel")
    statuses = read_status(gateway, op, t)
    allowed = all(
        v.replace(" ", "_") in {"AWAITING_DELIVERY", "PENDING_SHIPMENT_DETAILS"}
        for v in statuses.values()
    )
    result = {**t.result, "cancel_pending": "verifying" if allowed else "blocked"}
    if not allowed:
        result.pop("cancel_pending")
        result["cancel_blocked"] = True
    t.result = result
    session.add(
        WfsCreationEvent(
            operation_id=op.id,
            actor_uid=a["by"],
            kind="cancel_attempt" if allowed else "cancel_blocked",
            evidence={
                "ticket_id": str(ticket_id),
                "approval_ref": a["approval_ref"],
                "statuses": statuses,
            },
        )
    )
    # Committed before transport. A crash or ambiguous receipt permits reads only.
    lease.guard(session)
    session.commit()
    if allowed:
        try:
            gateway.cancel_order(order, snapshot)
        except WriteLeaseLost:
            raise
        except Exception:
            # The gateway ledger records transport outcomes. Only readback can release holds.
            return
