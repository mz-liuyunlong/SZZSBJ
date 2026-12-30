"""Read-only current publication attached to the authorized shipment rows."""

from datetime import date
from itertools import batched

from pydantic import BaseModel
from sqlalchemy import select, tuple_

from app.modules.pmc_wfs.board_models import WfsShipmentBoardRow as Shipment
from app.modules.pmc_wfs.board_rules import status_group
from app.modules.pmc_wfs.destination_rules import DestinationInfo


class Tracking(BaseModel):
    inbound_order_id: str | None
    status_group: str
    shipment_type: str
    arrival_date: date | None
    arrival_source: str
    earliest_saleable_date: date | None
    ship_date: date | None
    walmart_signed_date: date | None
    received_qty: int
    listed_qty: int
    shipped_qty: int
    damaged_qty: int
    declared_qty: int
    received_qty_missing: bool
    shipped_qty_missing: bool
    listing_unknown: bool
    in_transit: bool
    is_test: bool


class WarehouseCount(BaseModel):
    fc: str
    destination_info: DestinationInfo
    total: int = 0
    active: int = 0


def attach_tracking(session, rows):
    from app.modules.pmc_wfs.board_builder import current_publication

    pub = current_publication(session)
    if not pub:
        return
    targets = {}
    for row in rows:
        account = row.ticket.source_account_ref if row.ticket else row._history_account
        if account and row.store_id and row.shipment_id:
            targets.setdefault((account, row.store_id, row.shipment_id), []).append(row)
    keys = (Shipment.source_account_ref, Shipment.store_id, Shipment.shipment_id)
    for chunk in batched(targets, 500, strict=False):
        matches = session.scalars(
            select(Shipment).where(Shipment.publication_id == pub.id, tuple_(*keys).in_(chunk))
        )
        for match in matches:
            for row in targets[match.source_account_ref, match.store_id, match.shipment_id]:
                row.tracking = Tracking.model_validate(match, from_attributes=True)
                row.fc = row.fc or match.fc_code
                row.platform_status = row.platform_status or match.shipment_status
                if row.source == "lingxing" and match.packing_order_pk:
                    row.pk = match.packing_order_pk


def matches_tracking(row, q):
    t = row.tracking
    if q.hide_tests and (row.business_test or (t and t.is_test)):
        return False
    if q.status_group and group(row) != q.status_group:
        return False
    if q.tracking_type and (not t or t.shipment_type != q.tracking_type):
        return False
    if q.in_transit and (not t or not t.in_transit or group(row) in {"closed", "cancelled"}):
        return False
    if q.arrival_source and (not t or t.arrival_source != q.arrival_source):
        return False
    return True


def group(row):
    if row.platform_status == "已取消":
        return "cancelled"
    current = status_group(row.platform_status)
    return row.tracking.status_group if row.tracking and current == "other" else current


def distribution(rows):
    buckets = {}
    for row in rows:
        code = (row.fc or "").strip().upper()
        if code not in buckets:
            buckets[code] = WarehouseCount(fc=code, destination_info=row.destination_info)
        bucket = buckets[code]
        bucket.total += 1
        if group(row) not in {"closed", "cancelled"}:
            bucket.active += 1
    return list(buckets.values())
