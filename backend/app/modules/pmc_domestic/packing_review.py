"""Reopen one PK without releasing stock to another approval or losing its box history."""

from datetime import UTC, datetime

from sqlalchemy import select

from app.modules.pmc_domestic.packing_models import PackingAllocation, PackingEvent, PackingOrder
from app.modules.pmc_domestic.packing_repository import order_read
from app.modules.pmc_domestic.packing_rules import fingerprint, listing_blocked_reasons
from app.modules.pmc_domestic.packing_schemas import OrderRead
from app.modules.pmc_domestic.packing_service import (
    PackingService,
    conflict,
    listing_choice,
    listing_sku_mismatch,
)
from app.modules.pmc_domestic.packing_stock_repository import PackingStockRepository
from app.modules.pmc_domestic.warehouse_models import PackingBoxSet, PackingVarianceCase
from app.modules.pmc_wfs.holds import assert_not_held, domestic_packing_lock_key


def targets(service, order):
    candidate = order_read(order).snapshot
    names = service._store_names(order.source_account_ref)
    return [
        listing_choice(row, candidate, names)
        for row in service.listing_rows(candidate)
        if not listing_blocked_reasons(row)
        and not listing_sku_mismatch(row, order.sku)
        and (
            row.local_sku == order.sku
            or (row.store_id, row.item_id) == (order.store_id, order.item_id)
        )
    ]


def review(session, ident, cmd, actor, accounts, action):
    svc = PackingService(session)
    svc.guard_local()
    try:
        account = svc.order(ident, accounts).source_account_ref
        svc.lock(domestic_packing_lock_key(account))
        row = session.scalar(
            select(PackingOrder)
            .where(PackingOrder.id == ident)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        req = dict(cmd.model_dump(mode="json"), action=action, order=str(ident), note=cmd.reason)
        digest = fingerprint(req)
        prior = session.scalar(
            select(PackingEvent).where(
                PackingEvent.source_account_ref == account,
                PackingEvent.idempotency_key == cmd.idempotency_key,
            )
        )
        if prior:
            if prior.request_hash != digest or prior.actor_uid != actor:
                conflict("IDEMPOTENCY_KEY_REUSED")
            result = OrderRead.model_validate(prior.response_json)
            session.commit()
            return result
        if row.version != cmd.version or row.status != "approved" or not cmd.reason.strip():
            conflict("ORDER_VERSION_CHANGED")
        assert_not_held(session, ident)
        if session.scalar(
            select(PackingAllocation.reconciled_qty).where(PackingAllocation.order_id == ident)
        ):
            conflict("ORDER_STATE_CHANGED")
        snapshot = order_read(row).snapshot
        if bool(snapshot.review_reason) != (action == "reapprove"):
            conflict("ORDER_STATE_CHANGED")
        box = session.scalar(
            select(PackingBoxSet).where(PackingBoxSet.order_id == ident).with_for_update()
        )
        if box:
            from app.modules.pmc_domestic.packing_fee_review import frozen_fees

            if frozen_fees(session, {ident: box}).get(ident, {}).get("state") == "approved":
                conflict("FEE_APPROVED_LOCKED")
        before = dict(store=row.store_id, item=row.item_id, gtin=snapshot.gtin, qty=row.qty)
        if action == "return":
            row.snapshot_json = {**row.snapshot_json, "review_reason": cmd.reason.strip()}
        else:
            listing, blocked = svc._resolve_line(
                snapshot, cmd.store_id, cmd.item_id, cmd.listing_version, svc._store_names(account)
            )
            if blocked:
                conflict(blocked[0])
            if listing.local_sku != row.sku and (row.store_id, row.item_id) != (
                cmd.store_id,
                cmd.item_id,
            ):
                conflict("SKU_MISMATCH")
            if row.final_identity_key and session.scalar(
                select(PackingOrder.id).where(
                    PackingOrder.id != ident,
                    PackingOrder.source_account_ref == account,
                    PackingOrder.source_board_id == row.source_board_id,
                    PackingOrder.store_id == cmd.store_id,
                    PackingOrder.item_id == cmd.item_id,
                    PackingOrder.status != "voided",
                )
            ):
                conflict("FINAL_IDENTITY_ALREADY_DECIDED")
            if cmd.qty != row.qty:
                if action != "reapprove":
                    conflict("ORDER_STATE_CHANGED")
                allocation = session.scalar(
                    select(PackingAllocation)
                    .where(PackingAllocation.order_id == ident)
                    .with_for_update()
                )
                if not allocation or allocation.released_at or allocation.qty != row.qty:
                    conflict("ORDER_STATE_CHANGED")
                stock = PackingStockRepository(session)
                budget = stock.budget(
                    account, row.warehouse_id, row.sku, excluding_extra_order=ident
                )
                extra = next(
                    (n for source, n in budget.sources if source.id == row.source_board_id), 0
                )
                if cmd.qty > row.qty + extra:
                    conflict("INSUFFICIENT_STOCK")
                if box:
                    variance = session.get(PackingVarianceCase, ident)
                    if variance and variance.state in {"released", "voided"}:
                        conflict("ORDER_STATE_CHANGED")
                    if variance:
                        variance.state = "resolved"
                    stock.replace_extra(row, 0, budget)
                    box.approved_qty_snapshot = cmd.qty
                    box.completed_at = box.completed_by = None
                    box.version += 1
                allocation.qty = row.qty = cmd.qty
            row.store_id, row.item_id = cmd.store_id, cmd.item_id
            if row.final_identity_key:
                row.final_identity_key = fingerprint(
                    [str(row.source_board_id), cmd.store_id, cmd.item_id]
                )
            current = svc._with_target(snapshot, listing, svc._store_names(account), [])
            row.snapshot_json = {
                **current.model_dump(mode="json"),
                "check_listing": True,
                "review_reason": None,
                "default_quantity": row.qty,
            }
        row.updated_at = datetime.now(UTC)
        row.version += 1
        result = order_read(row)
        session.add(
            PackingEvent(
                order_id=ident,
                source_account_ref=account,
                idempotency_key=cmd.idempotency_key,
                actor_uid=actor,
                event_kind={"return": "void", "reapprove": "approve", "switch": "link"}[action],
                order_version=row.version,
                request_hash=digest,
                request_json={**req, "before": before},
                response_json=result.model_dump(mode="json"),
            )
        )
        session.commit()
        return result
    except Exception:
        session.rollback()
        raise
