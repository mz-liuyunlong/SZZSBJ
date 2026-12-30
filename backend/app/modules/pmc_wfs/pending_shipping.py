"""Read-only shipment evidence, scoped to the authorized creation rows."""

from datetime import datetime
from itertools import batched
from typing import TYPE_CHECKING

from sqlalchemy import and_, select, tuple_
from sqlalchemy.orm import Session

from app.modules.pmc_domestic.warehouse_schemas import Strict
from app.modules.pmc_wfs import board_rules as rules
from app.modules.pmc_wfs.lingxing_models import (
    LingxingShippingList as SP,
)
from app.modules.pmc_wfs.lingxing_models import (
    LingxingShippingListItem as Item,
)
from app.modules.pmc_wfs.lingxing_models import (
    LingxingShippingListLogistics as Logistics,
)
from app.modules.pmc_wfs.lingxing_models import (
    LingxingWfsShipment as Cargo,
)

if TYPE_CHECKING:
    from app.modules.pmc_wfs.board import BoardRow


class Dispatch(Strict):
    code: str
    status: str | None
    shipped_at: datetime | None
    provider_id: str | None
    numbers: list[str]
    last_seen_at: datetime

    @property
    def shipped(self) -> bool:
        return rules.dispatch_shipped(self.status, self.shipped_at)


class Shipping(Strict):
    message: str
    last_seen_at: datetime | None = None
    dispatches: list[Dispatch] = []


def attach_shipping(session: Session, rows: list["BoardRow"]) -> None:
    targets: dict[tuple[str, str, str], list[BoardRow]] = {}
    for row in rows:
        account = row.ticket.source_account_ref if row.ticket else row._history_account
        if account and row.shipment_id and row.store_id:
            key = (account, row.store_id, row.shipment_id)
            targets.setdefault(key, []).append(row)
            row.shipping = Shipping(message="等待领星同步")

    # The SP header can cover several stores. Only its live item can establish the link.
    for chunk in batched(targets, 500, strict=False):
        keys = (Cargo.source_account_ref, Cargo.store_id, Cargo.shipment_id)
        cargos = session.execute(
            select(
                *keys,
                Cargo.last_seen_at,
                Cargo.missing_since,
                Cargo.shipping_list_codes,
                Cargo.shipment_status,
                Cargo.lingxing_status_name,
            ).where(tuple_(*keys).in_(chunk), Cargo.store_mapping_status == "mapped")
        ).all()
        evidence: dict[tuple[str, str, str], dict[str, Dispatch]] = {}
        void_codes: dict[tuple[str, str, str], set[str]] = {}
        stmt = (
            select(
                Item.source_account_ref,
                Item.store_id,
                Item.cargo_code,
                SP.shipping_list_code,
                SP.shipping_status,
                SP.actual_delivery_at,
                SP.delivery_at,
                SP.logistics_provider_id,
                SP.last_seen_at,
                Logistics.logistics_number,
                Logistics.tracking_number,
            )
            .join_from(
                Item,
                SP,
                and_(
                    SP.id == Item.shipping_list_ref_id,
                    SP.source_account_ref == Item.source_account_ref,
                    SP.shipping_list_code == Item.shipping_list_code,
                ),
            )
            .outerjoin(
                Logistics,
                and_(
                    Logistics.shipping_list_ref_id == SP.id,
                    Logistics.source_account_ref == SP.source_account_ref,
                    Logistics.missing_since.is_(None),
                ),
            )
            .where(
                tuple_(Item.source_account_ref, Item.store_id, Item.cargo_code).in_(chunk),
                Item.store_mapping_status == "mapped",
                Item.missing_since.is_(None),
                SP.missing_since.is_(None),
            )
            .distinct()
            .order_by(SP.shipping_list_code, Logistics.logistics_number, Logistics.tracking_number)
        )
        for (
            account,
            store,
            sid,
            code,
            status,
            actual,
            delivery,
            provider,
            seen,
            number,
            track,
        ) in session.execute(stmt):
            key = (account, store, sid)
            if rules.void_dispatch(status):
                # A stale header can still name a void SP. Ignore only proven void links.
                void_codes.setdefault(key, set()).add(code)
                continue
            lists = evidence.setdefault(key, {})
            entry = lists.setdefault(
                code,
                Dispatch(
                    code=code,
                    status=status,
                    shipped_at=rules.dispatch_time(status, actual, delivery),
                    provider_id=provider,
                    last_seen_at=seen,
                    numbers=[],
                ),
            )
            for value in (number, track):
                if value and value not in entry.numbers:
                    entry.numbers.append(value)

        for account, store, sid, seen, missing, expected, status, status_name in cargos:
            key = (account, store, sid)
            lists = evidence.get(key, {})
            info = Shipping(message="领星已关联", last_seen_at=seen)
            complete = False
            if missing:
                info.message = "领星货件本次未返回，待核实"
            else:
                info.dispatches = sorted(
                    lists.values(),
                    key=lambda d: rules.dispatch_order(d.shipped, d.shipped_at, d.code),
                )
                if set(expected) - lists.keys() - void_codes.get(key, set()):
                    info.message = "领星发货单关联不完整，待核实"
                elif not lists and key in void_codes:
                    info.message = "领星已关联，发货单均已作废"
                elif not lists:
                    info.message = "领星已关联，暂无发货单"
                elif all(d.shipped for d in lists.values()):
                    complete = True
                elif any(d.shipped for d in lists.values()):
                    info.message = "部分发货"
            for row in targets[key]:
                from app.modules.pmc_wfs.shipment_status import cancelled

                if not missing and not cancelled(row.platform_status):
                    if cancelled(status) or cancelled(status_name):
                        row.platform_status = "CANCELLED"
                    elif not row.platform_status:
                        row.platform_status = status or status_name
                row.shipping = info
                if complete:
                    row.status = "shipped"
                    row.status_label = "已发货"
                elif missing or not lists or info.message != "领星已关联":
                    row.status_label = "已创建" if not info.dispatches or missing else info.message
