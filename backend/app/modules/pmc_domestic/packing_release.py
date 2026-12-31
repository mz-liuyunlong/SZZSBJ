"""Release only newly opted-in holds with independently matched WFS deductions."""

import logging
from collections import Counter, defaultdict
from datetime import datetime

from app.modules.pmc_domestic import packing_release_repository as repo
from app.modules.pmc_domestic.inbound_builder import arrival
from app.modules.pmc_domestic.packing_models import PackingRelease, now
from app.modules.pmc_domestic.packing_service import PackingService, require_writable_database
from app.modules.pmc_wfs.board_rules import dispatch_shipped, is_test_order
from app.modules.pmc_wfs.creation_service import bound, delivery_state
from app.modules.pmc_wfs.holds import domestic_packing_lock_key
from app.modules.pmc_wfs.shipment_status import cancelled

logger = logging.getLogger(__name__)


def _time(raw):
    if not isinstance(raw, str):
        return None
    stamp, _ = arrival(raw, "Asia/Shanghai")
    return datetime.fromisoformat(stamp) if stamp else None


def _owns_range(order, hold, line, ticket):
    # Frozen, bound ticket ranges also include other PKs in a combined shipment.
    # The SP SKU line cannot disambiguate two PKs for the same SKU.
    ranges = [r for r in ticket.allocation.get("ranges", []) if r.get("sku") == order.sku]
    return {r.get("order_id") for r in ranges} == {str(order.id)} and any(
        r.get("line_id") == str(line.id)
        and r.get("box_version") == hold.box_version
        and r.get("units_per_box") == line.units_per_box
        and r.get("start", 0) <= hold.box_ordinal <= r.get("end", 0)
        for r in ranges
    )


def _eligible(order, boxes, row):
    hold, line, ticket, op, cargo, item, dispatch = row
    result = ticket.result or {}
    record = (result.get("shipments") or {}).get(cargo.shipment_id)
    return (
        hold.box_version == boxes.version
        and line.box_set_id == boxes.id
        and hold.box_ordinal <= line.boxes
        and op.store_id == order.store_id
        and item.local_sku == order.sku
        and item.msku == order.snapshot_json.get("msku")
        and bool(item.msku)
        and (not item.gtin or item.gtin == order.snapshot_json.get("gtin"))
        and item.shipped_qty
        and item.shipped_qty > 0
        and ticket.inbound_order_id
        and not is_test_order(ticket.inbound_order_id)
        and bound(op, ticket)
        and _owns_range(order, hold, line, ticket)
        and delivery_state(ticket) == "ACCEPTED"
        and isinstance(record, dict)
        and not any(result.get(k) for k in ("cancelled_at", "cancel_pending", "cancel_blocked"))
        and not any(
            cancelled(s)
            for s in (record.get("status"), cargo.shipment_status, cargo.lingxing_status_name)
        )
        and not cargo.to_cancelled_at
        and dispatch.warehouse_id == order.warehouse_id
        and dispatch_shipped(dispatch.shipping_status, dispatch.actual_delivery_at)
    )


def _proof(order, boxes, source, pub, stock, row):
    _, _, ticket, _, cargo, item, dispatch = row
    batches, details, statements, _ = stock
    key = (order.sku, dispatch.shipping_list_code)
    batch_ids = source.payload_json.get("batch_nos")
    if (
        not isinstance(batch_ids, list)
        or len(batch_ids) != 1
        or not isinstance(batch_ids[0], str)
        or not batch_ids[0]
    ):
        return None
    batch_key = (order.sku, batch_ids[0])
    events = details.get(key, [])
    flows = [r for r in statements.get(key, []) if r.product_total != 0]
    # An SP may carry several batches. Never attribute an aggregate to one of them.
    if len(events) != 1 or len(flows) != 1 or len(batches.get(batch_key, [])) != 1:
        return None
    event, flow, batch = events[0], flows[0], batches[batch_key][0]
    raw = event.payload_json
    qty = item.shipped_qty
    event_time = _time(raw.get("batch_time"))
    flow_time = _time(flow.opt_time)
    if not (
        source.store_id == order.store_id
        and batch.order_sn == order.inbound_order_sn
        and batch.store_id == order.store_id
        and raw.get("batch_no") == batch.batch_no
        and str(raw.get("store_id")) == order.store_id
        and event.event_type == 6501
        and event.product_good_num == -qty
        and flow.payload_json.get("type_text") == "WFS出库"
        and flow.product_total == -qty
        and flow.ref_order_sn
        and event_time
        and flow_time
        and event_time == flow_time
        and order.created_at <= boxes.completed_at <= event_time <= pub.source_observed_at
        and batch.balance_num is not None
        and batch.balance_num >= 0
        and source.balance_num is not None
    ):
        return None
    return dict(
        ticket=str(ticket.id),
        shipment=cargo.shipment_id,
        batch=batch.batch_no,
        dispatch_item=str(item.id),
        statement=flow.statement_id,
        ob=flow.ref_order_sn,
        event=str(event.id),
        publication=str(pub.id),
        batch_run=str(pub.batch_run_id),
        statement_run=str(flow.run_id),
        event_run=str(event.run_id),
        balance=batch.balance_num,
        occurred_at=event_time.isoformat(),
        rule=1,
    )


def _plan(reservation, rows, pub, stock):
    order, allocation, source, boxes = reservation
    if allocation.reconciled_qty is None or order.snapshot_json.get("review_reason") or not rows:
        return []
    prior = stock[-1]
    used = prior.by_allocation.get(allocation.id, [])
    if sum(r.qty for r in used) != allocation.reconciled_qty:
        return []
    # A box appears once per dispatch line in the join. Count its capacity only once.
    capacities = defaultdict(dict)
    totals = Counter()
    for r in used:
        totals[r.evidence["ticket"]] += r.qty
    proposals = {}
    for row in rows:
        hold, line, ticket, _, _, item, dispatch = row
        if item.local_sku != order.sku or not _eligible(order, boxes, row):
            continue
        ticket_id = str(ticket.id)
        capacities[ticket_id][hold.id] = line.units_per_box
        key = (order.sku, dispatch.shipping_list_code)
        proof = _proof(order, boxes, source, pub, stock, row)
        if not proof or key in prior.consumed:
            continue
        if key in proposals and proposals[key][0] != proof:
            return []
        proposals[key] = (proof, item.shipped_qty)
    total = allocation.reconciled_qty + sum(q for _, q in proposals.values())
    if total > allocation.qty:
        return []
    for proof, qty in proposals.values():
        tid = proof["ticket"]
        totals[tid] += qty
        if (
            totals[tid] > sum(capacities[tid].values())
            or proof["balance"] + total > source.balance_num
        ):
            return []
    return [
        PackingRelease(
            allocation_id=allocation.id,
            source_account_ref=order.source_account_ref,
            warehouse_id=order.warehouse_id,
            sku=sku,
            dispatch=code,
            qty=qty,
            evidence=proof,
        )
        for (sku, code), (proof, qty) in proposals.items()
    ]


def reconcile(session, account, *, stats=None):
    """Caller owns the transaction. Serialize against approval, publication and WFS changes."""
    require_writable_database(session)
    PackingService(session).lock(domestic_packing_lock_key(account))
    sources = repo.current_sources(session, account)
    if not sources:
        if stats is not None:
            stats["waiting_for_sources"] = True
        return 0
    reservations = repo.reservations(session, account)
    if not reservations:
        return 0
    stock = repo.stock_evidence(session, account, sources, {r[0].sku for r in reservations})
    links = repo.dispatches(session, account, [r[0].id for r in reservations])
    plans = [_plan(r, links.get(r[0].id), sources[0], stock) for r in reservations]
    counts = Counter((e.sku, e.dispatch) for plan in plans for e in plan)
    released = 0
    for (_, allocation, _, _), plan in zip(reservations, plans, strict=True):
        if not plan or any(counts[e.sku, e.dispatch] != 1 for e in plan):
            continue
        session.add_all(plan)
        qty = sum(e.qty for e in plan)
        allocation.reconciled_qty += qty
        if allocation.reconciled_qty == allocation.qty:
            allocation.released_at = now()
        released += qty
    if stats is not None:
        stats.update(
            checked=len(reservations),
            remaining=sum(a.released_at is None for _, a, _, _ in reservations),
        )
    session.flush()
    return released


def after_sync(session, account, run_id):
    # ODS and publication have committed. A failed reconciliation cannot undo either.
    try:
        stats = {}
        qty = reconcile(session, account, stats=stats)
        repo.record_result(
            session, run_id, "PACKING_RELEASE_CHECKED", dict(stats, released_qty=qty)
        )
        session.commit()
        logger.info("packing_release run=%s released_qty=%d", run_id, qty)
    except Exception as error:
        session.rollback()
        logger.error("packing_release_failed run=%s kind=%s", run_id, type(error).__name__)
        try:
            repo.record_result(session, run_id, "PACKING_RELEASE_FAILED", {})
            session.commit()
        except Exception:
            session.rollback()
            logger.error("packing_release_event_failed run=%s", run_id)
