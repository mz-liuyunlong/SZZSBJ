"""Durable attempt before dispatch. Lost responses may only be recovered by GET."""

import base64
import hashlib
import io
import re
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select

from app.core.api import ApiError
from app.modules.pmc_domestic.packing_service import require_writable_database
from app.modules.pmc_wfs.creation_config import POLL_INTERVAL_SECONDS, POLL_MAX_ATTEMPTS
from app.modules.pmc_wfs.creation_models import (
    WfsBoxHold,
    WfsCreation,
    WfsCreationEvent,
    WfsCreationTicket,
)
from app.modules.pmc_wfs.creation_service import binding, bound, confirmation, delivery_state
from app.modules.pmc_wfs.creation_task import LeaseLost
from app.modules.pmc_wfs.walmart_gateway import DefinitiveRejection, NotSent, ResultUnknown

__all__ = ["DefinitiveRejection", "next_order_id", "order_ref", "run_operation", "shipments_of"]

ORDER_ZONE = ZoneInfo("Asia/Shanghai")
_STORE_CODE = re.compile(r"^[A-Z0-9]{2,12}$")


def order_ref(ticket) -> str:
    """Walmart inboundOrderId of a ticket (assigned before the first submission)."""
    return ticket.inbound_order_id or str(ticket.id)


def next_order_id(session, store_code: str, today: date | None = None) -> str:
    """8088 format ``PMC-<店铺码>-<YYYYMMDD>-<NN>``: next free number for that store and day."""
    code = (store_code or "").strip().upper()
    if not _STORE_CODE.fullmatch(code):
        raise NotSent("WFS_STORE_CODE_INVALID", f"店铺码不合法：{store_code or '空'}")
    day = (today or datetime.now(ORDER_ZONE).date()).strftime("%Y%m%d")
    prefix = f"PMC-{code}-{day}-"
    used = session.scalars(
        select(WfsCreationTicket.inbound_order_id).where(
            WfsCreationTicket.inbound_order_id.like(prefix + "%")
        )
    )
    numbers = [int(v[len(prefix) :]) for v in used if v[len(prefix) :].isdigit()]
    return f"{prefix}{max(numbers, default=0) + 1:02d}"


def _store_code(gateway, snapshot) -> str:
    code_of = getattr(gateway, "store_code", None)
    return code_of(snapshot) if code_of else ""


def shipments_of(values) -> list[dict]:
    """Adapter result -> verified shipment records (ids unique, bounded)."""
    if not isinstance(values, list) or len(values) > 5000:
        raise ValueError("unverified shipment result")
    records = []
    for value in values:
        record = {"shipment_id": value} if isinstance(value, str) else dict(value)
        sid = record.get("shipment_id")
        if not isinstance(sid, str) or not sid.strip() or len(sid) > 128:
            raise ValueError("unverified shipment result")
        records.append(record)
    if len({r["shipment_id"] for r in records}) != len(records):
        raise ValueError("unverified shipment result")
    return records


# Kept for callers that only need ids.
def actual_ids(values):
    records = shipments_of(values)
    if not records:
        raise ValueError("unverified shipment result")
    return [r["shipment_id"] for r in records]


def _event(session, ident, kind, **evidence):
    session.add(
        WfsCreationEvent(operation_id=ident, actor_uid="wfs-worker", kind=kind, evidence=evidence)
    )


def _snapshot(op, ticket):
    return {
        **op.snapshot,
        "submitted_at": ticket.result.get("submitted_at"),
        "approval_ref": (confirmation(op) or {}).get("approval_ref"),
        "ticket_boxes": ticket.allocation.get("boxes"),
    }


def release_holds(session, ident, ticket, reason_code):
    """Release only after verified non-dispatch or whole-order cancellation."""
    count = session.scalar(
        select(func.count()).select_from(WfsBoxHold).where(WfsBoxHold.ticket_id == ticket.id)
    )
    if count:
        session.execute(delete(WfsBoxHold).where(WfsBoxHold.ticket_id == ticket.id))
        _event(
            session,
            ident,
            "holds_released",
            ticket_id=str(ticket.id),
            boxes=count,
            reason=reason_code,
        )
    return count


def _succeed(session, ident, ticket, records):
    shipments = {r["shipment_id"]: r for r in records}
    ticket.state, ticket.error_code = "SUCCEEDED", None
    drop = ("polling", "error_message", FC_CHECK)
    result = {k: v for k, v in ticket.result.items() if k not in drop}
    labels = dict(result.get("labels", {}))
    for sid in shipments:
        labels.setdefault(sid, {"state": "PENDING"})
    if _missing_fc(list(shipments.values())):
        # Read back again on the 3-minute task until Walmart shows the FC (at most 10 times).
        result[FC_CHECK] = _next_check({"count": 0, "max": POLL_MAX_ATTEMPTS})
    ticket.result = {
        **result,
        "delivery_state": "ACCEPTED",
        "shipments": shipments,
        "labels": labels,
        "succeeded_at": datetime.now(UTC).isoformat(),
    }
    _event(session, ident, "succeeded", ticket_id=str(ticket.id), shipments=sorted(shipments))


FC_CHECK = "fc_check"


def _next_check(check):
    at = datetime.now(UTC) + timedelta(seconds=POLL_INTERVAL_SECONDS)
    return {**check, "next_at": at.isoformat()}


def fc_check_due(result, now=None) -> bool:
    """A created ticket whose destination FC is still unknown and due for a read-back."""
    check = result.get(FC_CHECK)
    return bool(check) and poll_due(check, now)


def _start_polling(session, ident, ticket, code):
    now = datetime.now(UTC)
    ticket.state, ticket.error_code = "RUNNING", code[:64] if code else None
    ticket.result = {
        **ticket.result,
        "polling": {
            "count": 0,
            "max": POLL_MAX_ATTEMPTS,
            "next_at": (now + timedelta(seconds=POLL_INTERVAL_SECONDS)).isoformat(),
            "since": now.isoformat(),
        },
    }
    _event(session, ident, "polling_started", ticket_id=str(ticket.id), code=code)
    return True


def _commit(session, lease):
    if lease is None:
        session.commit()
    else:
        lease.commit(session)


def run_operation(factory, gateway, ident, action="execute", *, lease=None) -> bool:
    """Run one action for one operation; returns True while a ticket still waits for a
    read-back. Called by the task-center task (``creation_task``) or an isolated test."""
    if getattr(gateway, "factory", None) and lease is None:
        raise LeaseLost("SYNC_LOCK_LEASE_LOST")
    ident = UUID(str(ident))
    with factory() as session:
        require_writable_database(session)
        op = session.get(WfsCreation, ident)
        if op is None:
            return False
        if confirmation(op) is None:
            # No Walmart call (create, read-back or label) without the 「确认创建」 record.
            # Record the refusal, touch nothing else.
            _event(session, ident, "refused_unapproved", action=action, state=op.state)
            _commit(session, lease)
            return False
        if action in ("execute", "retry", "labels") and getattr(gateway, "code", None):
            gateway.validate(op.snapshot)
        ticket_ids = list(
            session.scalars(
                select(WfsCreationTicket.id)
                .where(WfsCreationTicket.operation_id == ident)
                .order_by(WfsCreationTicket.number)
            )
        )
    poll_again = False
    for ticket_id in ticket_ids:
        poll_again |= execute_ticket(factory, gateway, ident, ticket_id, action, lease=lease)
    with factory() as session:
        op = session.scalar(select(WfsCreation).where(WfsCreation.id == ident).with_for_update())
        states = list(
            session.scalars(
                select(WfsCreationTicket.state).where(WfsCreationTicket.operation_id == ident)
            )
        )
        if states and all(s == "SUCCEEDED" for s in states):
            op.state = "SUCCEEDED"
        elif "RUNNING" in states:
            op.state = "RUNNING"
        elif "UNKNOWN" in states:
            op.state = "UNKNOWN"
        elif "QUEUED" in states:
            op.state = "QUEUED"  # confirmed, not yet executed
        elif "SUCCEEDED" in states:
            op.state = "PARTIAL"
        else:
            op.state = "FAILED"
        _commit(session, lease)
    return poll_again


def poll_due(polling, now=None) -> bool:
    """Never poll before the next eligible instant."""
    next_at = polling.get("next_at")
    if not next_at:
        return True
    return datetime.fromisoformat(next_at) <= (now or datetime.now(UTC))


def _claim(factory, gateway, ident, ticket_id, action, *, lease=None):
    """Decide under the ticket row lock what this run does; returns (mode, snapshot, ...)."""
    with factory() as session:
        op = session.get(WfsCreation, ident, with_for_update=True)
        ticket = session.scalar(
            select(WfsCreationTicket).where(WfsCreationTicket.id == ticket_id).with_for_update()
        )
        if confirmation(op) is None:
            return None
        polling = ticket.result.get("polling")
        mode = None
        if ticket.operation_id != ident:
            return None
        if ticket.state == "QUEUED" and action in ("execute", "retry"):
            if (
                not bound(op, ticket)
                or set(ticket.result) != {"binding", "dispatch"}
                or ticket.result["dispatch"] not in ("initial", "retry")
                or (action == "retry" and ticket.result["dispatch"] != "retry")
                or (ticket.result["dispatch"] == "initial") != (ticket.inbound_order_id is None)
                or not _held(session, ticket)
            ):
                return None
            mode = "create"
        elif ticket.state == "RUNNING" and polling and action == "poll":
            if not poll_due(polling):
                return None  # read back every 3 minutes, not on every task run
            mode = "poll"
        elif ticket.state in ("RUNNING", "UNKNOWN") and action == "reconcile":
            started = ticket.result.get("started_at")
            if ticket.state == "RUNNING" and not polling and started:
                if datetime.now(UTC) - datetime.fromisoformat(started) < timedelta(minutes=10):
                    return None  # a worker is still inside the create call
            mode = "check"
        elif ticket.state == "SUCCEEDED":
            if action == "labels" and bound(op, ticket):
                return ("labels", _snapshot(op, ticket), ticket.allocation, None, order_ref(ticket))
            if action == "reconcile":
                _refresh_fc(
                    session,
                    gateway,
                    ident,
                    ticket,
                    _snapshot(op, ticket),
                    ticket.result.get(FC_CHECK) or {},
                )
                _commit(session, lease)
            return None
        if mode is None:
            return None
        attempt = str(uuid4())
        if mode == "create":
            if ticket.inbound_order_id is None:
                ticket.inbound_order_id = next_order_id(session, op.snapshot["gateway_store"])
            ticket.result = {
                "binding": binding(op, ticket),
                "started_at": datetime.now(UTC).isoformat(),
                "attempt": attempt,
                "submissions": 0,
                "delivery_state": "UNRESOLVED",
            }
            ticket.state = op.state = "RUNNING"
            _event(
                session,
                ident,
                "claimed",
                ticket_id=str(ticket_id),
                attempt=attempt,
                order=ticket.inbound_order_id,
            )
        else:
            if not ticket.inbound_order_id:
                return None
            ticket.result = {**ticket.result, "attempt": attempt}
        _commit(session, lease)
        return (mode, _snapshot(op, ticket), ticket.allocation, attempt, order_ref(ticket))


def _held(session, t):
    expected = {
        (r["order_id"], r["line_id"], r["box_version"], i)
        for r in t.allocation["ranges"]
        for i in range(r["start"], r["end"] + 1)
    }
    actual = {
        (str(h.order_id), str(h.box_line_id), h.box_version, h.box_ordinal)
        for h in session.scalars(
            select(WfsBoxHold).where(WfsBoxHold.ticket_id == t.id).with_for_update()
        )
    }
    return expected == actual and len(actual) == t.allocation["boxes"] > 0


def _prepare(factory, gateway, ident, ticket_id, attempt, *, lease=None):
    with factory() as session:
        t = session.get(WfsCreationTicket, ticket_id, with_for_update=True)
        op = session.get(WfsCreation, ident)
        if not bound(op, t) or t.result.get("attempt") != attempt or t.state != "RUNNING":
            return False
        order = t.inbound_order_id
        snap = _snapshot(op, t)
        if gateway.unused(order):
            checking_order = False
            try:
                gateway.validate(snap)
                if getattr(gateway, "factory", None):
                    from app.modules.pmc_wfs.creation_task import require_task_ready

                    require_task_ready(session, op.source_account_ref)
                checking_order = True
                found = gateway.reconcile(order, snap)
                if lease:
                    lease.guard(session)
            except LeaseLost:
                raise
            except Exception:
                if not checking_order and gateway.unused(order):
                    t.state, t.error_code = "FAILED", "WFS_NOT_SENT"
                    t.result = {
                        **t.result,
                        "delivery_state": "NOT_SENT_PROVEN",
                        "unsent_attempt": attempt,
                    }
                    release_holds(session, ident, t, t.error_code)
                    _event(session, ident, "not_sent", ticket_id=str(t.id), attempt=attempt)
                    _commit(session, lease)
                    return False
            else:
                if not found:
                    t.result = {
                        **t.result,
                        "submitted_at": datetime.now(UTC).isoformat(),
                        "submissions": 1,
                    }
                    _event(session, ident, "dispatch_marked", ticket_id=str(t.id), attempt=attempt)
                    _commit(session, lease)
                    return True
        t.state, t.error_code = "UNKNOWN", "WFS_REVIEW_REQUIRED"
        _event(session, ident, "review_required", ticket_id=str(t.id))
        _commit(session, lease)
        return False


def _merge_readback(records, found):
    """Create response + read-back: FC / address / status from the read-back, cartons kept."""
    if not found:
        return records
    by_id = {r["shipment_id"]: dict(r) for r in records}
    for row in found:
        base = by_id.setdefault(row["shipment_id"], {"shipment_id": row["shipment_id"]})
        for key, value in row.items():
            if value not in (None, {}, "") and (key != "cartons" or not base.get("cartons")):
                base[key] = value
    return list(by_id.values())


def _missing_fc(records) -> bool:
    return any(not (r.get("fc") if isinstance(r, dict) else None) for r in records)


def execute_ticket(factory, gateway, ident, ticket_id, action, *, lease=None) -> bool:
    """Run one ticket; returns True when a later poll must be scheduled."""
    claimed = _claim(factory, gateway, ident, ticket_id, action, lease=lease)
    if claimed is None:
        return False
    mode, snapshot, allocation, attempt, order = claimed
    if mode == "labels":
        _labels(factory, gateway, ident, ticket_id, snapshot, lease=lease)
        return False
    outcome, payload = None, None
    if mode == "create":
        if not _prepare(factory, gateway, ident, ticket_id, attempt, lease=lease):
            return False
        try:
            with factory() as session:
                t = session.get(WfsCreationTicket, ticket_id, with_for_update=True)
                op = session.get(WfsCreation, ident)
                if t.result.get("attempt") != attempt or not bound(op, t) or not _held(session, t):
                    return False
                snapshot = _snapshot(op, t)
                records = shipments_of(gateway.create(order, snapshot, allocation))
                outcome, payload = ("ok", records) if records else ("unknown", "WFS_RESULT_UNKNOWN")
        except DefinitiveRejection as error:
            outcome, payload = "rejected", (error.code, error.reason or "Walmart 拒绝了请求")
        except (NotSent, ResultUnknown):
            outcome, payload = "unknown", "WFS_RESULT_UNKNOWN"
        except LeaseLost:
            raise
        except Exception:
            # No response, malformed result and process/network ambiguity keep all holds.
            outcome, payload = "unknown", "WFS_RESULT_UNKNOWN"
        if outcome == "ok" and (_missing_fc(payload) or any(not r.get("cartons") for r in payload)):
            # 8088: the create answer has no fcName; the read-back right after does.
            try:
                found = shipments_of(gateway.reconcile(order, snapshot) or [])
                payload = _merge_readback(payload, found)
            except LeaseLost:
                raise
            except Exception:
                pass  # created anyway; the 3-minute task fills the FC in later
    if mode in ("poll", "check"):
        # #413 终审 P1-1: only a successful read-back that finds nothing counts as "missing".
        # A read-back that itself failed (timeout, 429, 5xx, network) proves nothing: it never
        # counts toward the 10 tries, never fails the ticket and never frees the boxes.
        try:
            found = gateway.reconcile(order, snapshot)
            outcome, payload = ("ok", shipments_of(found)) if found else ("missing", None)
        except LeaseLost:
            raise
        except Exception as error:
            outcome = "query_error"
            payload = getattr(error, "code", None) or type(error).__name__
    poll_again = False
    with factory() as session:
        ticket = session.scalar(
            select(WfsCreationTicket).where(WfsCreationTicket.id == ticket_id).with_for_update()
        )
        if ticket.result.get("attempt") != attempt:
            return False  # A newer run owns this ticket; do not overwrite it.
        if outcome == "ok" and not bound(session.get(WfsCreation, ident), ticket):
            ticket.state, ticket.error_code = "UNKNOWN", "WFS_REVIEW_REQUIRED"
            _event(session, ident, "binding_conflict", ticket_id=str(ticket.id))
        elif outcome == "ok":
            try:
                if lease:
                    lease.guard(session)
                gateway.resolve(order, snapshot, allocation)
            except LeaseLost:
                raise
            except Exception:
                ticket.state, ticket.error_code = "UNKNOWN", "WFS_REVIEW_REQUIRED"
                _event(session, ident, "ledger_conflict", ticket_id=str(ticket.id))
            else:
                _succeed(session, ident, ticket, payload)
        elif outcome == "rejected":
            ticket.state, ticket.error_code = "FAILED", "WFS_PLATFORM_REJECTED"
            ticket.result = {**ticket.result, "delivery_state": "REJECTED"}
            _event(session, ident, "rejected", ticket_id=str(ticket.id))
        elif outcome == "unknown":
            poll_again = _start_polling(session, ident, ticket, payload)
        elif outcome == "missing" and ticket.state == "RUNNING" and ticket.result.get("polling"):
            polling = dict(ticket.result["polling"])
            polling["count"] += 1
            polling["last_checked_at"] = datetime.now(UTC).isoformat()
            if payload:
                polling["last_error"] = payload
            if polling["count"] >= POLL_MAX_ATTEMPTS:
                ticket.result = {**ticket.result, "polling": polling}
                ticket.state, ticket.error_code = "UNKNOWN", "WFS_REVIEW_REQUIRED"
                _event(session, ident, "review_required", ticket_id=str(ticket.id))
            else:
                polling["next_at"] = (
                    datetime.now(UTC) + timedelta(seconds=POLL_INTERVAL_SECONDS)
                ).isoformat()
                ticket.result = {**ticket.result, "polling": polling}
                _event(session, ident, "polled", ticket_id=str(ticket_id), count=polling["count"])
                poll_again = True
        elif (
            outcome == "query_error" and ticket.state == "RUNNING" and ticket.result.get("polling")
        ):
            now = datetime.now(UTC)
            polling = dict(ticket.result["polling"])
            polling["errors"] = int(polling.get("errors", 0)) + 1
            polling["last_error"] = str(payload)[:64]
            polling["last_checked_at"] = now.isoformat()
            polling["next_at"] = (now + timedelta(seconds=POLL_INTERVAL_SECONDS)).isoformat()
            ticket.result = {**ticket.result, "polling": polling}
            ticket.error_code = str(payload)[:64]
            _event(
                session,
                ident,
                "poll_query_failed",
                ticket_id=str(ticket_id),
                errors=polling["errors"],
                code=str(payload)[:64],
            )
            poll_again = True
        elif mode == "check" and ticket.state == "RUNNING" and not ticket.result.get("polling"):
            poll_again = _start_polling(session, ident, ticket, "WFS_RESULT_UNKNOWN")
        _commit(session, lease)
        succeeded = ticket.state == "SUCCEEDED"
    if succeeded and mode == "create":
        _labels(factory, gateway, ident, ticket_id, snapshot, lease=lease)
    return poll_again


def _refresh_fc(session, gateway, ident, ticket, snapshot, check):
    """Created, but the FC was not in the answers yet: read back by our order id once more."""
    shipments = dict(ticket.result.get("shipments", {}))
    try:
        found = shipments_of(gateway.reconcile(order_ref(ticket), snapshot) or [])
    except LeaseLost:
        raise
    except Exception:
        found = []
    if any(
        shipments.get(r["shipment_id"], {}).get("cartons") not in (None, r.get("cartons"))
        and r.get("cartons")
        for r in found
    ):
        ticket.error_code = "WFS_REVIEW_REQUIRED"
        _event(session, ident, "carton_conflict", ticket_id=str(ticket.id))
        return
    merged = {r["shipment_id"]: r for r in _merge_readback(list(shipments.values()), found)}
    count = int(check.get("count", 0)) + 1
    labels = dict(ticket.result.get("labels", {}))
    for sid in merged:
        labels.setdefault(sid, {"state": "PENDING"})
    result = {**ticket.result, "shipments": merged, "labels": labels}
    if not _missing_fc(list(merged.values())) or count >= int(check.get("max", POLL_MAX_ATTEMPTS)):
        result.pop(FC_CHECK, None)
    else:
        result[FC_CHECK] = _next_check({**check, "count": count})
    ticket.result = result
    _event(
        session,
        ident,
        "fc_read_back",
        ticket_id=str(ticket.id),
        count=count,
        fcs={sid: r.get("fc") for sid, r in merged.items()},
    )


def validate_pdf(pdf, sid, cartons):
    from pypdf import PdfReader

    if (
        not isinstance(pdf, bytes)
        or not pdf.startswith(b"%PDF-")
        or len(pdf) > 6 * 1024 * 1024
        or not pdf.rstrip().endswith(b"%%EOF")
    ):
        raise ValueError
    reader = PdfReader(io.BytesIO(pdf), strict=True)
    if reader.is_encrypted or len(reader.pages) != cartons:
        raise ValueError
    seen = set()
    for page in reader.pages:
        text = page.extract_text()
        if not re.search(rf"(?<![A-Za-z0-9]){re.escape(sid)}(?![A-Za-z0-9])", text):
            raise ValueError
        matches = re.findall(r"(?i)\b(?:box|carton)\s*#?\s*(\d+)\s*(?:of|/)\s*(\d+)\b", text)
        if len(matches) != 1 or int(matches[0][1]) != cartons:
            raise ValueError
        seen.add(int(matches[0][0]))
    if seen != set(range(1, cartons + 1)):
        raise ValueError


def _labels(factory, gateway, ident, ticket_id, snapshot, *, lease=None):
    with factory() as session:
        ticket = session.get(WfsCreationTicket, ticket_id, with_for_update=True)
        op = session.get(WfsCreation, ident)
        if (
            ticket.error_code == "WFS_REVIEW_REQUIRED"
            or ticket.result.get("cancel_pending")
            or delivery_state(ticket) != "ACCEPTED"
            or ticket.result.get("delivery_state") != "ACCEPTED"
            or not bound(op, ticket)
            or not _held(session, ticket)
        ):
            return
        labels = dict(ticket.result.get("labels", {}))
        shipments = ticket.result.get("shipments", {})
        if not shipments or set(labels) != set(shipments):
            return
        counts = {sid: r.get("cartons") for sid, r in shipments.items()}
        mixed = snapshot["creation_defaults"].get("mixed_boxes", 0)
        valid = (
            all(type(c) is int and c > 0 for c in counts.values())
            and sum(counts.values()) == ticket.allocation["boxes"]
            and (not mixed or len(labels) == 1 and 0 < mixed <= ticket.allocation["boxes"])
        )
        for sid, value in labels.items():
            if value.get("state") == "READY":
                continue
            if (
                not valid
                or value.get("state") not in ("PENDING", "FAILED")
                or shipments[sid].get("shipment_id") != sid
            ):
                labels[sid] = {"state": "FAILED", "error_code": "WFS_LABEL_UNAVAILABLE"}
                continue
            try:
                pdf = gateway.label(sid, snapshot, cartons=counts[sid])
            except ApiError as error:
                if error.code == "WFS_WRITE_PAUSED":
                    # No file was requested. Keep PENDING or the previous real failure.
                    break
                labels[sid] = {"state": "FAILED", "error_code": "WFS_LABEL_UNAVAILABLE"}
                continue
            except LeaseLost:
                raise
            except Exception:
                labels[sid] = {"state": "FAILED", "error_code": "WFS_LABEL_UNAVAILABLE"}
                continue
            try:
                validate_pdf(pdf, sid, counts[sid])
            except Exception:
                labels[sid] = {"state": "FAILED", "error_code": "WFS_LABEL_INVALID"}
                continue
            labels[sid] = {
                "state": "READY",
                "pdf": base64.b64encode(pdf).decode("ascii"),
                "sha256": hashlib.sha256(pdf).hexdigest(),
            }
        errors = {v.get("error_code") for v in labels.values() if v.get("state") == "FAILED"}
        if errors:
            ticket.error_code = (
                "WFS_LABEL_INVALID" if "WFS_LABEL_INVALID" in errors else "WFS_LABEL_UNAVAILABLE"
            )
        elif ticket.error_code in ("WFS_LABEL_INVALID", "WFS_LABEL_UNAVAILABLE"):
            ticket.error_code = None
        ticket.result = {**ticket.result, "labels": labels}
        _event(
            session,
            ident,
            "labels",
            ticket_id=str(ticket.id),
            states={sid: v["state"] for sid, v in labels.items()},
        )
        _commit(session, lease)
