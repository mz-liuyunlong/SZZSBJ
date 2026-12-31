"""Synthetic PK → boxes → accepted ticket → SP → two outflows. No provider calls."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import test_packing_approval as approval
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.modules.pmc_domestic import packing_release as service
from app.modules.pmc_domestic import packing_release_repository as repo
from app.modules.pmc_domestic.packing_schemas import PackingQuery
from app.modules.pmc_domestic.packing_service import PackingService
from app.modules.pmc_domestic.packing_stock_repository import PackingStockRepository
from app.modules.pmc_wfs.creation_service import binding

db = approval.db
seeded = approval.seeded
STORE = "1234"
WHEN = datetime(2026, 12, 17, 2, tzinfo=UTC)


@pytest.fixture
def shipment(db, seeded):
    account, board, pub = seeded
    # Temporary replicas isolate the external sync ingestion boundary. All business
    # tables (orders, holds, ticket, release ledger and publication) use real migrations.
    for model in [
        repo.IntegrationSyncRunEvent,
        repo.Run,
        repo.Event,
        repo.Batch,
        repo.Statement,
        repo.Cargo,
        repo.Item,
        repo.Dispatch,
    ]:
        name = model.__tablename__
        db.execute(
            text(f"CREATE TEMP TABLE {name} (LIKE public.{name} INCLUDING ALL) ON COMMIT DROP")
        )
    board.payload_json = {**board.payload_json, "batch_nos": ["BN"]}
    board.store_id = STORE
    for listing in db.scalars(
        select(approval.Listing).where(approval.Listing.source_account_ref == account)
    ):
        listing.store_id = STORE
    db.flush()
    svc = PackingService(db)
    scope = frozenset({account})
    row = svc.pending(PackingQuery(), scope).items[0]
    cmd = approval.command(row)
    cmd.qty = 10
    result = svc.decide(row.id, cmd, "approve", "fixture", scope)
    order = db.get(repo.Order, result.id)
    alloc = db.scalar(select(repo.Allocation).where(repo.Allocation.order_id == order.id))
    assert alloc.reconciled_qty == 0
    order.created_at = WHEN - timedelta(days=1)
    order.business_test = order.is_test = False
    box = repo.Boxes(
        id=uuid4(),
        order_id=order.id,
        total_qty=10,
        approved_qty_snapshot=10,
        completed_at=WHEN - timedelta(hours=1),
        completed_by="fixture",
        actor_uid="fixture",
    )
    line = repo.Line(
        id=uuid4(),
        box_set_id=box.id,
        line_no=1,
        boxes=1,
        units_per_box=10,
        length_cm=20,
        width_cm=20,
        height_cm=20,
        gross_weight_kg=5,
        box_type="custom",
    )
    db.add(box)
    db.flush()
    db.add(line)
    key = uuid4()
    op = repo.Creation(
        id=uuid4(),
        order_id=order.id,
        source_account_ref=account,
        store_id=STORE,
        idempotency_key=key,
        request_hash="a" * 64,
        actor_uid="fixture",
        state="SUCCEEDED",
        snapshot={
            "execution_version": 3,
            "gateway_store": "demo",
            "source_account_ref": account,
            "order": {"store_id": STORE},
            "confirmation": {"approval_ref": f"confirm:{key}", "by": "fixture", "at": "date"},
        },
    )
    db.add(op)
    db.flush()
    ticket = repo.Ticket(
        id=uuid4(),
        operation_id=op.id,
        number=1,
        state="SUCCEEDED",
        inbound_order_id="PMC-" + uuid4().hex,
        allocation={
            "ranges": [
                dict(
                    order_id=str(order.id),
                    sku=order.sku,
                    line_id=str(line.id),
                    box_version=1,
                    units_per_box=10,
                    start=1,
                    end=1,
                )
            ]
        },
    )
    ticket.result = {"binding": binding(op, ticket), "shipments": {"WM": {"status": "SHIPPED"}}}
    db.add(ticket)
    db.flush()
    hold = repo.Hold(
        ticket_id=ticket.id, order_id=order.id, box_line_id=line.id, box_version=1, box_ordinal=1
    )
    db.add(hold)
    pub.is_current = False
    db.flush()
    ids = [uuid4() for _ in range(3)]
    new = repo.Publication(
        id=uuid4(),
        source_account_ref=account,
        source_warehouse_id="16168",
        status="published",
        is_current=True,
        batch_run_id=ids[0],
        statement_run_ids=[str(ids[1])],
        coverage_start=WHEN.date(),
        coverage_end=(WHEN + timedelta(days=1)).date(),
        source_observed_at=WHEN + timedelta(hours=1),
        builder_version="fixture",
        quality_report={},
    )
    db.add(new)
    db.flush()
    current = repo.Board(
        id=board.id,
        publication_id=new.id,
        source_account_ref=account,
        source_warehouse_id="16168",
        inbound_order_sn=board.inbound_order_sn,
        sku=board.sku,
        store_id=STORE,
        attribution_key=STORE,
        balance_num=4,
        payload_json={"batch_nos": ["BN"], "available_good_num": 4},
    )
    db.add(current)
    for ident, k in zip(
        ids,
        ["domesticBatchDetailList", "domesticWarehouseStatement", "domesticBatchStatementList"],
        strict=True,
    ):
        db.add(
            repo.Run(
                id=ident,
                interface_id=uuid4(),
                provider="lingxing",
                interface_key=k,
                source_account_ref=account,
                trigger_type="manual",
                status="succeeded",
                idempotency_key=str(ident),
                queued_at=WHEN,
                started_at=WHEN,
                finished_at=WHEN + timedelta(hours=1),
                window_start=WHEN - timedelta(days=1),
                window_end=WHEN + timedelta(days=1),
            )
        )
    ods = dict(
        source_account_ref=account,
        source_warehouse_id="16168",
        sku=order.sku,
        raw_request_ref_id=uuid4(),
        observed_at=WHEN,
    )
    batch = repo.Batch(
        **ods,
        run_id=ids[0],
        source_item_ordinal=0,
        order_sn=order.inbound_order_sn,
        store_id=STORE,
        batch_no="BN",
        balance_num=4,
        payload_json={},
    )
    tracked = dict(
        first_seen_at=WHEN,
        last_seen_at=WHEN,
        content_changed_at=WHEN,
        row_hash="1" * 64,
        source_account_ref=account,
        payload_json={},
    )
    trace = dict(last_run_id=ids[0], raw_request_ref_id=uuid4())
    store = dict(store_id=STORE, store_mapping_status="mapped")
    cargo = repo.Cargo(
        **tracked,
        **trace,
        **store,
        store_key=STORE,
        shipment_id="WM",
        inbound_order_id=ticket.inbound_order_id,
        shipment_status="SHIPPED",
    )
    db.add_all([cargo, batch])

    def send(n, qty):
        code = f"SP{n}"
        item_header = repo.Dispatch(
            **tracked,
            **trace,
            id=uuid4(),
            shipping_list_code=code,
            shipping_status="已发货",
            warehouse_id="16168",
        )
        item = repo.Item(
            **tracked,
            **store,
            shipping_list_ref_id=item_header.id,
            shipping_list_code=code,
            cargo_code="WM",
            lingxing_store_key=STORE,
            msku=order.snapshot_json["msku"],
            local_sku=order.sku,
            shipped_qty=qty,
        )
        event = repo.Event(
            **ods,
            run_id=ids[2],
            source_item_ordinal=n,
            order_sn=code,
            event_type=6501,
            product_good_num=-qty,
            payload_json={"batch_no": "BN", "store_id": STORE, "batch_time": "2026-12-17 10:00"},
        )
        flow = repo.Statement(
            **ods,
            run_id=ids[1],
            source_item_ordinal=n,
            order_sn=code,
            statement_id=str(n),
            ref_order_sn=f"OB{n}",
            opt_time="2026-12-17 10:00",
            product_total=-qty,
            payload_json={"type_text": "WFS出库"},
        )
        db.add_all([item_header, item, event, flow])
        db.flush()
        return item, event, flow

    item, event, flow = send(1, 6)
    return SimpleNamespace(**locals())


def test_partial_repeat_and_final(db, shipment):
    f = shipment

    def budget():
        return PackingStockRepository(db).budget(f.account, "16168", f.order.sku)

    assert service.reconcile(db, "other") == 0
    assert service.reconcile(db, f.account) == 6
    assert f.alloc.released_at is None and f.alloc.qty == 10
    assert budget().held == 4 and budget().available == 0
    assert service.reconcile(db, f.account) == 0
    f.current.balance_num = f.batch.balance_num = 0
    f.current.payload_json = {"batch_nos": ["BN"], "available_good_num": 0}
    f.send(2, 4)
    service.after_sync(db, f.account, f.ids[2])
    event = db.scalar(
        select(repo.IntegrationSyncRunEvent).where(repo.IntegrationSyncRunEvent.run_id == f.ids[2])
    )
    assert (
        event.message_code == "PACKING_RELEASE_CHECKED" and event.safe_details["released_qty"] == 4
    )
    assert f.alloc.released_at and f.alloc.reconciled_qty == 10
    assert budget().held == 0 and service.reconcile(db, f.account) == 0
    assert sorted(
        db.scalars(
            select(repo.PackingRelease.qty).where(repo.PackingRelease.allocation_id == f.alloc.id)
        )
    ) == [4, 6]


@pytest.mark.parametrize(
    "attr,field,value",
    [
        ("alloc", "reconciled_qty", None),
        ("flow", "product_total", 0),
        ("flow", "product_total", -5),
        ("batch", "balance_num", 10),
        ("batch", "batch_no", "elsewhere"),
        ("cargo", "shipment_status", "CANCELLED"),
        ("ticket", "state", "FAILED"),
        ("item", "shipped_qty", 5),
        ("item", "store_id", "999"),
        ("event", "event_type", 3401),
        ("order", "snapshot_json", {"review_reason": "review"}),
        ("order", "business_test", True),
        ("hold", "box_version", 2),
    ],
)
def test_ineligible_never_mutates(db, shipment, attr, field, value):
    f = shipment
    setattr(getattr(f, attr), field, value)
    db.flush()
    assert service.reconcile(db, f.account) == 0
    assert not f.alloc.reconciled_qty and not f.alloc.released_at
    assert (
        db.scalar(
            select(repo.PackingRelease.id).where(repo.PackingRelease.allocation_id == f.alloc.id)
        )
        is None
    )


def test_sync_failure_does_not_undo_ingestion(monkeypatch):
    session = MagicMock()
    session.scalar.return_value = 0
    monkeypatch.setattr(service, "reconcile", MagicMock(side_effect=RuntimeError))
    service.after_sync(session, "fixture", uuid4())
    session.rollback.assert_called_once()
    session.commit.assert_called_once()


def test_over_release_and_shared_ticket_hold(db, shipment):
    f = shipment
    f.batch.balance_num = 0
    f.send(2, 5)
    assert service.reconcile(db, f.account) == 0
    f.ticket.allocation = {
        "ranges": [*f.ticket.allocation["ranges"], dict(sku=f.order.sku, order_id=str(uuid4()))]
    }
    f.ticket.result = {**f.ticket.result, "binding": binding(f.op, f.ticket)}
    db.flush()
    assert not service._owns_range(f.order, f.hold, f.line, f.ticket)
    assert service.reconcile(db, f.account) == 0


def test_backfill_and_failed_input_excluded(db, shipment):
    run = db.get(repo.Run, shipment.ids[2])
    for field, value in [("trigger_type", "backfill"), ("status", "failed")]:
        run.trigger_type = "manual"
        setattr(run, field, value)
        db.flush()
        assert service.reconcile(db, shipment.account) == 0


def test_atomic_rollback_and_replay(db, shipment):
    with db.begin_nested() as tx:
        assert service.reconcile(db, shipment.account) == 6
        tx.rollback()
    assert shipment.alloc.reconciled_qty == 0
    assert service.reconcile(db, shipment.account) == 6
    assert service.reconcile(db, shipment.account) == 0


def test_ledger_is_immutable(db, shipment):
    assert service.reconcile(db, shipment.account) == 6
    with pytest.raises(DBAPIError, match="DOMESTIC_PACKING_EVENT_IMMUTABLE"), db.begin_nested():
        db.execute(
            text("DELETE FROM evt_domestic_packing_releases WHERE allocation_id=:key"),
            {"key": shipment.alloc.id},
        )


def test_missing_sp_cannot_use_matching_sku(db, shipment):
    shipment.item.missing_since = WHEN
    db.flush()
    assert service.reconcile(db, shipment.account) == 0
    assert shipment.alloc.reconciled_qty == 0


def test_new_stock_budget_recovers_only_confirmed_quantity(db, shipment):
    f = shipment
    db.add(
        repo.Board(
            id=uuid4(),
            publication_id=f.new.id,
            source_account_ref=f.account,
            source_warehouse_id="16168",
            inbound_order_sn="IB_NEW",
            sku=f.board.sku,
            store_id=STORE,
            attribution_key=STORE,
            balance_num=8,
            payload_json={"available_good_num": 8},
        )
    )
    db.flush()
    stock = PackingStockRepository(db)
    assert stock.budget(f.account, "16168", f.order.sku).available == 2
    assert service.reconcile(db, f.account) == 6
    assert stock.budget(f.account, "16168", f.order.sku).available == 8
    candidate = next(r for r in f.svc.all_candidates(f.scope) if r.inbound_order_sn == "IB_NEW")
    assert candidate.available_quantity == 8
