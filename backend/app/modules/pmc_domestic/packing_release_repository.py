"""Bulk reads for the current domestic publication and successful WFS dispatches."""

from collections import defaultdict
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import and_, select

from app.modules.integration_sync.models import IntegrationSyncRun as Run
from app.modules.integration_sync.models import IntegrationSyncRunEvent
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.pmc_domestic.inbound_auto_publish import PAIR_MAX_GAP
from app.modules.pmc_domestic.inbound_models import DomesticBoardPublication as Publication
from app.modules.pmc_domestic.inbound_models import DomesticInboundBoard as Board
from app.modules.pmc_domestic.inbound_models import DomesticWarehouseStatement as Statement
from app.modules.pmc_domestic.models import LingxingDomesticBatchOds as Batch
from app.modules.pmc_domestic.models import LingxingDomesticInventoryEventOds as Event
from app.modules.pmc_domestic.packing_models import PackingAllocation as Allocation
from app.modules.pmc_domestic.packing_models import PackingOrder as Order
from app.modules.pmc_domestic.packing_models import PackingRelease
from app.modules.pmc_domestic.packing_stock_models import PackingExtraAllocation as Extra
from app.modules.pmc_domestic.warehouse_models import PackingBoxLine as Line
from app.modules.pmc_domestic.warehouse_models import PackingBoxSet as Boxes
from app.modules.pmc_domestic.warehouse_models import PackingVarianceCase as Variance
from app.modules.pmc_wfs.creation_models import WfsBoxHold as Hold
from app.modules.pmc_wfs.creation_models import WfsCreation as Creation
from app.modules.pmc_wfs.creation_models import WfsCreationTicket as Ticket
from app.modules.pmc_wfs.holds import DOMESTIC_PACKING_WAREHOUSE_ID as WAREHOUSE
from app.modules.pmc_wfs.lingxing_models import LingxingShippingList as Dispatch
from app.modules.pmc_wfs.lingxing_models import LingxingShippingListItem as Item
from app.modules.pmc_wfs.lingxing_models import LingxingWfsShipment as Cargo


def current_sources(session, account):
    pub = session.scalar(
        select(Publication).where(
            Publication.source_account_ref == account,
            Publication.source_warehouse_id == WAREHOUSE,
            Publication.is_current.is_(True),
            Publication.status == "published",
        )
    )
    if not pub or len(pub.statement_run_ids) != 1:
        return None
    runs = []
    for key in (
        "domesticBatchDetailList",
        "domesticWarehouseStatement",
        "domesticBatchStatementList",
    ):
        run = session.scalar(
            select(Run)
            .where(
                Run.provider == "lingxing",
                Run.interface_key == key,
                Run.source_account_ref == account,
                Run.trigger_type != "backfill",
                Run.status == "succeeded",
                Run.finished_at.is_not(None),
            )
            .order_by(Run.finished_at.desc())
            .limit(1)
        )
        if not run or run.work_items_failed:
            return None
        runs.append(run)
    batch, statement, event = runs
    times = [r.finished_at for r in runs]
    if (
        pub.batch_run_id != batch.id
        or UUID(pub.statement_run_ids[0]) != statement.id
        or max(times) - min(times) > PAIR_MAX_GAP
        or not event.window_start
        or not event.window_end
        or (statement.window_start, statement.window_end) != (event.window_start, event.window_end)
    ):
        return None
    return pub, statement.id, event.id


def reservations(session, account):
    # Historical allocations are NULL, including when a later reapproval edits them.
    return session.execute(
        select(Order, Allocation, Board, Boxes)
        .join_from(Order, Allocation, Order.id == Allocation.order_id)
        .join(
            Board,
            and_(
                Board.publication_id == Allocation.source_publication_id,
                Board.id == Allocation.source_board_id,
            ),
        )
        .join(Boxes, Boxes.order_id == Order.id)
        .where(
            Order.source_account_ref == account,
            Order.warehouse_id == WAREHOUSE,
            Order.status == "approved",
            Order.is_test.is_(False),
            Order.business_test.is_(False),
            Allocation.source_account_ref == account,
            Allocation.warehouse_id == WAREHOUSE,
            Allocation.reconciled_qty.is_not(None),
            Allocation.released_at.is_(None),
            Allocation.qty == Order.qty,
            Allocation.source_board_id == Order.source_board_id,
            Allocation.source_publication_id == Order.source_publication_id,
            Boxes.completed_at.is_not(None),
            Boxes.total_qty == Order.qty,
            Board.source_account_ref == account,
            Board.source_warehouse_id == WAREHOUSE,
            Board.sku == Order.sku,
            Board.inbound_order_sn == Order.inbound_order_sn,
            ~select(Extra.id).where(Extra.order_id == Order.id).exists(),
            ~select(Variance.order_id).where(Variance.order_id == Order.id).exists(),
        )
        .order_by(Order.id)
        .with_for_update(of=[Order, Allocation, Boxes])
    ).all()


def grouped(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    return groups


class PreviousReleases(NamedTuple):
    consumed: set
    by_allocation: dict


def record_result(session, run_id, code, details):
    repository = IntegrationSyncRepository(session)
    repository.add_event(
        IntegrationSyncRunEvent(
            run_id=run_id,
            sequence_no=repository.next_event_sequence(run_id),
            event_type="packing_release",
            message_code=code,
            safe_details=details,
            actor_ref="system:pmc-packing-release",
        )
    )


def stock_evidence(session, account, sources, skus):
    pub, statement, event = sources

    def read(model, run):
        return session.scalars(
            select(model).where(
                model.run_id == run,
                model.source_account_ref == account,
                model.source_warehouse_id == WAREHOUSE,
                model.sku.in_(skus),
            )
        )

    batches = grouped(read(Batch, pub.batch_run_id), lambda r: (r.sku, r.batch_no))
    details = grouped(read(Event, event), lambda r: (r.sku, r.order_sn))
    statements = grouped(read(Statement, statement), lambda r: (r.sku, r.order_sn))
    prior = session.scalars(
        select(PackingRelease).where(
            PackingRelease.source_account_ref == account,
            PackingRelease.warehouse_id == WAREHOUSE,
            PackingRelease.sku.in_(skus),
        )
    ).all()
    return (
        batches,
        details,
        statements,
        PreviousReleases(
            {(r.sku, r.dispatch) for r in prior}, grouped(prior, lambda r: r.allocation_id)
        ),
    )


def dispatches(session, account, order_ids):
    # A creation can combine orders. Only the actual boxes establish ticket ownership.
    rows = session.execute(
        select(Hold, Line, Ticket, Creation, Cargo, Item, Dispatch)
        .join_from(Hold, Line, Line.id == Hold.box_line_id)
        .join(Ticket, Ticket.id == Hold.ticket_id)
        .join(Creation, Creation.id == Ticket.operation_id)
        .join(
            Cargo,
            and_(
                Cargo.source_account_ref == account,
                Cargo.store_id == Creation.store_id,
                Cargo.inbound_order_id == Ticket.inbound_order_id,
            ),
        )
        .join(
            Item,
            and_(
                Item.source_account_ref == account,
                Item.cargo_code == Cargo.shipment_id,
                Item.store_id == Cargo.store_id,
            ),
        )
        .join(
            Dispatch,
            and_(
                Dispatch.id == Item.shipping_list_ref_id,
                Dispatch.source_account_ref == account,
                Dispatch.shipping_list_code == Item.shipping_list_code,
            ),
        )
        .where(
            Hold.order_id.in_(order_ids),
            Creation.source_account_ref == account,
            Ticket.state == "SUCCEEDED",
            Cargo.missing_since.is_(None),
            Cargo.store_mapping_status == "mapped",
            Item.missing_since.is_(None),
            Item.store_mapping_status == "mapped",
            Dispatch.missing_since.is_(None),
        )
        .with_for_update(read=True, of=[Ticket, Cargo, Item, Dispatch])
    )
    return grouped(rows, lambda row: row[0].order_id)
