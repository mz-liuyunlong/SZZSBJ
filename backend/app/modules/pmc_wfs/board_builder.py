"""WFS 货件看板：读来源 → 算 → 整批发布（PRP PR-4 §2、§3、§9）。

只读来源表（领星货件 / 发货单、成本计价流水、建货件票、Listing 维表，以及 ``board_sources``
里的沃尔玛 / 众壹适配），只写自己的发布表和三张结果表。同一时间只算一份由调用方
（``board_tasks``）用 advisory lock 保证；这里一次 ``build`` = 一个发布事务。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.modules.data_pages.models import WalmartListingDimension
from app.modules.integration_sync.models import IntegrationSyncRun
from app.modules.pmc_domestic.packing_models import PackingOrder
from app.modules.pmc_wfs import board_rules as rules
from app.modules.pmc_wfs.board_models import (
    WfsBoardPublication,
    WfsProductBoardRow,
    WfsShipmentBoardRow,
    WfsShipmentItemBoardRow,
)
from app.modules.pmc_wfs.board_sources import (
    SOURCES,
    BoardSources,
    SourceStatus,
    WalmartShipmentFacts,
    ZhongyiFacts,
)
from app.modules.pmc_wfs.creation_models import WfsCreation, WfsCreationTicket
from app.modules.pmc_wfs.lingxing_models import (
    LingxingShippingList,
    LingxingShippingListItem,
    LingxingWfsShipment,
    LingxingWfsShipmentItem,
)
from app.modules.warehouse_wfs.inventory_flow_models import WfsCostValuationFlowOds

logger = logging.getLogger("szzsbj.pmc_wfs.board")
BEIJING = ZoneInfo("Asia/Shanghai")
KEEP_PUBLISHED = 7
KEEP_FAILED_DAYS = 7
STALE_AFTER = timedelta(hours=48)
LINGXING_INTERFACES = {
    "lingxing_shipments": "wfsShipmentList",
    "lingxing_shipping_lists": "wfsShippingList",
    "cost_valuation_flow": "wfsCostValuationFlow",
}
CHUNK = 500


def beijing_date(value: datetime | None) -> date | None:
    return value.astimezone(BEIJING).date() if value is not None else None


def today_beijing(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(BEIJING).date()


def _chunks(values: list[Any]) -> Iterable[list[Any]]:
    for start in range(0, len(values), CHUNK):
        yield values[start : start + CHUNK]


# --------------------------------------------------------------------------- source status
def lingxing_status(session: Session, interface_key: str, now: datetime) -> SourceStatus:
    """最近一次结束的运行：成功 = ok（超过 48 小时 = stale）；失败 = failed（带最近成功时间）。"""
    last = session.execute(
        select(
            IntegrationSyncRun.status, IntegrationSyncRun.finished_at, IntegrationSyncRun.error_code
        )
        .where(
            IntegrationSyncRun.interface_key == interface_key,
            IntegrationSyncRun.finished_at.is_not(None),
            IntegrationSyncRun.status.in_(("succeeded", "failed")),
        )
        .order_by(IntegrationSyncRun.finished_at.desc())
        .limit(1)
    ).first()
    if last is None:
        return SourceStatus("not_connected")
    success = session.scalar(
        select(func.max(IntegrationSyncRun.finished_at)).where(
            IntegrationSyncRun.interface_key == interface_key,
            IntegrationSyncRun.status == "succeeded",
        )
    )
    if last.status == "failed":
        return SourceStatus("failed", success, last.error_code)
    if success is not None and now - success > STALE_AFTER:
        return SourceStatus("stale", success)
    return SourceStatus("ok", success)


def source_statuses(
    session: Session, now: datetime, sources: BoardSources
) -> dict[str, SourceStatus]:
    result = {name: lingxing_status(session, key, now) for name, key in LINGXING_INTERFACES.items()}
    result["walmart"] = sources.walmart.status(session)
    result["zhongyi"] = sources.zhongyi.status(session)
    return result


def latest_source_change(session: Session, sources: BoardSources) -> datetime | None:
    """看板来源最近一次成功同步的时间（任务据此判断要不要重算）。"""
    values = [
        session.scalar(
            select(func.max(IntegrationSyncRun.finished_at)).where(
                IntegrationSyncRun.interface_key.in_(tuple(LINGXING_INTERFACES.values())),
                IntegrationSyncRun.status == "succeeded",
            )
        ),
        sources.walmart.status(session).last_sync_at,
        sources.zhongyi.status(session).last_sync_at,
    ]
    known = [v for v in values if v is not None]
    return max(known) if known else None


# --------------------------------------------------------------------------- computation
@dataclass(slots=True)
class _ListInfo:
    code: str
    ship_date: date | None
    shipped: bool
    lingxing_eta: date | None


@dataclass(slots=True)
class _ItemCalc:
    row: WfsShipmentItemBoardRow
    basis_qty: int


@dataclass(slots=True)
class BuildResult:
    publication_id: UUID
    shipments: int
    counts: dict[str, int] = field(default_factory=dict)


def _qty(value: int | None) -> int:
    return value if value is not None else 0


def _list_shipped(status: str | None, delivery_at: datetime | None) -> bool:
    if status is not None and status.strip() in rules.SHIPPED_LIST_STATUSES:
        return True
    return status is None and delivery_at is not None


class BoardBuilder:
    def __init__(
        self,
        session: Session,
        *,
        sources: BoardSources = SOURCES,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.session = session
        self.sources = sources
        self.clock = clock

    # ---------------------------------------------------------------- inputs
    def _shipments(self, today: date) -> tuple[list[LingxingWfsShipment], dict[str, int]]:
        rows = self.session.scalars(
            select(LingxingWfsShipment).where(LingxingWfsShipment.missing_since.is_(None))
        ).all()
        counts = {"unmapped": 0, "out_of_range": 0}
        kept: list[LingxingWfsShipment] = []
        horizon = today - timedelta(days=rules.CLOSED_LOOKBACK_DAYS)
        for row in rows:
            if row.store_mapping_status != "mapped" or not row.store_id:
                counts["unmapped"] += 1
                continue
            group = rules.status_group(row.shipment_status)
            if group in ("closed", "cancelled"):
                ended = (row.to_closed_at if group == "closed" else row.to_cancelled_at) or (
                    row.lx_updated_at
                )
                ended_day = beijing_date(ended)
                if ended_day is None or ended_day < horizon:
                    counts["out_of_range"] += 1
                    continue
            kept.append(row)
        return kept, counts

    def _items(
        self, shipments: list[LingxingWfsShipment]
    ) -> dict[UUID, list[LingxingWfsShipmentItem]]:
        result: dict[UUID, list[LingxingWfsShipmentItem]] = defaultdict(list)
        for chunk in _chunks([s.id for s in shipments]):
            for item in self.session.scalars(
                select(LingxingWfsShipmentItem)
                .where(
                    LingxingWfsShipmentItem.shipment_ref_id.in_(chunk),
                    LingxingWfsShipmentItem.missing_since.is_(None),
                )
                .order_by(LingxingWfsShipmentItem.msku, LingxingWfsShipmentItem.gtin)
            ):
                result[item.shipment_ref_id].append(item)
        return result

    def _shipping_lists(
        self, shipments: list[LingxingWfsShipment]
    ) -> dict[tuple[str, str, str], list[_ListInfo]]:
        ids = sorted({s.shipment_id for s in shipments})
        result: dict[tuple[str, str, str], dict[str, _ListInfo]] = defaultdict(dict)
        for chunk in _chunks(ids):
            rows = self.session.execute(
                select(
                    LingxingShippingListItem.source_account_ref,
                    LingxingShippingListItem.store_id,
                    LingxingShippingListItem.cargo_code,
                    LingxingShippingList.shipping_list_code,
                    LingxingShippingList.shipping_status,
                    LingxingShippingList.delivery_at,
                    LingxingShippingList.arrival_at,
                )
                .join(
                    LingxingShippingList,
                    LingxingShippingList.id == LingxingShippingListItem.shipping_list_ref_id,
                )
                .where(
                    LingxingShippingListItem.cargo_code.in_(chunk),
                    LingxingShippingListItem.missing_since.is_(None),
                    LingxingShippingList.missing_since.is_(None),
                )
            ).all()
            for account, store_id, cargo, code, status, delivery_at, arrival_at in rows:
                if not store_id:
                    continue
                result[(account, store_id, cargo)][code] = _ListInfo(
                    code=code,
                    ship_date=beijing_date(delivery_at),
                    shipped=_list_shipped(status, delivery_at),
                    lingxing_eta=beijing_date(arrival_at),
                )
        ordered: dict[tuple[str, str, str], list[_ListInfo]] = {}
        for key, lists in result.items():
            ordered[key] = sorted(
                lists.values(),
                key=lambda li: (li.ship_date is None, li.ship_date or date.max, li.code),
            )
        return ordered

    def _flow(
        self, shipments: list[LingxingWfsShipment]
    ) -> tuple[dict[tuple[str, str, str, str], tuple[date | None, int]], dict[str, date]]:
        """(store_id, 货件号, MSKU 或 GTIN) → (首批上架日, 上架件数合计)；以及流水历史起点。"""
        floors = dict(
            self.session.execute(
                select(
                    WfsCostValuationFlowOds.source_account_ref,
                    func.min(WfsCostValuationFlowOds.business_date),
                )
                .where(WfsCostValuationFlowOds.is_current.is_(True))
                .group_by(WfsCostValuationFlowOds.source_account_ref)
            ).all()
        )
        ids = sorted({s.shipment_id for s in shipments})
        first: dict[tuple[str, str, str, str], date] = {}
        total: dict[tuple[str, str, str, str], int] = defaultdict(int)
        for chunk in _chunks(ids):
            rows = self.session.execute(
                select(
                    WfsCostValuationFlowOds.source_account_ref,
                    WfsCostValuationFlowOds.store_id,
                    WfsCostValuationFlowOds.business_number,
                    WfsCostValuationFlowOds.msku,
                    WfsCostValuationFlowOds.gtin,
                    WfsCostValuationFlowOds.business_type,
                    WfsCostValuationFlowOds.business_name,
                    WfsCostValuationFlowOds.business_date,
                    WfsCostValuationFlowOds.quantity,
                ).where(
                    WfsCostValuationFlowOds.is_current.is_(True),
                    WfsCostValuationFlowOds.business_number.in_(chunk),
                )
            ).all()
            for account, store_id, number, msku, gtin, btype, bname, bdate, qty in rows:
                if (
                    btype not in rules.LISTING_BUSINESS_TYPES
                    and rules.LISTING_BUSINESS_NAME not in (bname or "")
                ):
                    continue
                for part in {p for p in (msku, gtin) if p}:
                    key = (account, store_id or "", number, part)
                    total[key] += qty
                    if qty > 0 and (key not in first or bdate < first[key]):
                        first[key] = bdate
        return {k: (first.get(k), v) for k, v in total.items()}, floors

    def _packing(
        self, shipments: list[LingxingWfsShipment]
    ) -> dict[tuple[str, str, str], tuple[UUID, str, bool]]:
        refs = sorted({s.inbound_order_id for s in shipments if s.inbound_order_id})
        result: dict[tuple[str, str, str], tuple[UUID, str, bool]] = {}
        for chunk in _chunks(refs):
            for account, store, ref, order_id, pk, is_test in self.session.execute(
                select(
                    WfsCreation.source_account_ref,
                    WfsCreation.store_id,
                    WfsCreationTicket.inbound_order_id,
                    PackingOrder.id,
                    PackingOrder.pk,
                    PackingOrder.is_test,
                )
                .join(WfsCreation, WfsCreation.id == WfsCreationTicket.operation_id)
                .join(PackingOrder, PackingOrder.id == WfsCreation.order_id)
                .where(WfsCreationTicket.inbound_order_id.in_(chunk))
            ):
                result[(account, store, ref)] = (order_id, pk, bool(is_test))
        return result

    def _listings(
        self, keys: set[tuple[str, str]]
    ) -> dict[tuple[str, str], list[tuple[str, str | None]]]:
        """(store_id, MSKU) → [(ItemID, GTIN)]。"""
        result: dict[tuple[str, str], list[tuple[str, str | None]]] = defaultdict(list)
        mskus = sorted({m for _, m in keys})
        for chunk in _chunks(mskus):
            for store_id, msku, item_id, gtin in self.session.execute(
                select(
                    WalmartListingDimension.store_id,
                    WalmartListingDimension.msku,
                    WalmartListingDimension.item_id,
                    WalmartListingDimension.gtin,
                )
                .where(WalmartListingDimension.msku.in_(chunk))
                .order_by(WalmartListingDimension.item_id)
            ):
                if (store_id, msku) in keys and (item_id, gtin) not in result[(store_id, msku)]:
                    result[(store_id, msku)].append((item_id, gtin))
        return result

    # ---------------------------------------------------------------- per shipment
    def _item_id(
        self, listings: dict[tuple[str, str], list[tuple[str, str | None]]], store: str, item
    ) -> str | None:
        candidates = listings.get((store, item.msku), [])
        if len(candidates) == 1:
            return candidates[0][0]
        matching = [
            i for i, g in candidates if g and item.gtin and g.lstrip("0") == item.gtin.lstrip("0")
        ]
        return matching[0] if len(matching) == 1 else None

    def build_rows(
        self, publication_id: UUID, today: date
    ) -> tuple[list, list, list, dict[str, Any]]:
        shipments, counts = self._shipments(today)
        items = self._items(shipments)
        lists = self._shipping_lists(shipments)
        flow, floors = self._flow(shipments)
        packing = self._packing(shipments)
        listings = self._listings(
            {(s.store_id, i.msku) for s in shipments for i in items.get(s.id, []) if i.msku}
        )
        walmart = self.sources.walmart.shipments(
            self.session, [(s.store_id, s.shipment_id) for s in shipments]
        )
        codes = sorted({li.code for v in lists.values() for li in v})
        zhongyi = self.sources.zhongyi.shipping_lists(self.session, codes)

        ship_rows: list[WfsShipmentBoardRow] = []
        item_rows: list[WfsShipmentItemBoardRow] = []
        product: dict[tuple[str, str, str], dict[str, Any]] = {}
        counts.update({"listing_unknown": 0, "fc_without_state": 0, "test": 0, "reinbound": 0})
        fc_missing: set[str] = set()

        for ship in sorted(shipments, key=lambda s: (s.store_id, s.shipment_id)):
            store = ship.store_id or ""
            key = (store, ship.shipment_id)
            group = rules.status_group(ship.shipment_status)
            ship_lists = lists.get((ship.source_account_ref, *key), [])
            main = ship_lists[0] if ship_lists else None
            wm = walmart.get(key, WalmartShipmentFacts())
            zy = zhongyi.get(main.code, ZhongyiFacts()) if main else ZhongyiFacts()
            lines = items.get(ship.id, [])
            declared = sum(_qty(i.declared_qty) for i in lines)
            shipped_missing = any(i.shipped_qty is None for i in lines)
            received_missing = any(i.received_qty is None for i in lines)
            shipped_actual = [i.shipped_qty for i in lines]
            shipped_sum = sum(
                (i.shipped_qty if i.shipped_qty is not None else _qty(i.declared_qty))
                for i in lines
            )
            received = sum(_qty(i.received_qty) for i in lines)
            damaged = sum(_qty(i.damaged_qty) for i in lines)
            all_zero_shipped = bool(lines) and all((q or 0) == 0 for q in shipped_actual)
            created = beijing_date(ship.lx_created_at)

            # 类型（§2.5）
            shipment_type = "its" if rules.is_its(ship.fc_code) else "normal"
            basic = (
                not ship_lists
                and all_zero_shipped
                and received > 0
                and group in ("closed", "receiving")
            )
            if basic:
                cond1 = (
                    wm.signed is not None
                    and created is not None
                    and ((wm.signed - created).days <= rules.REINBOUND_SIGN_WITHIN_DAYS)
                )
                cond2 = (
                    wm.declared_qty is not None
                    and wm.item_received_qty is not None
                    and wm.declared_qty == wm.item_received_qty
                    and declared == wm.declared_qty
                )
                shipment_type = "walmart_reinbound" if (cond1 or cond2) else "type_pending"
            if shipment_type == "walmart_reinbound":
                counts["reinbound"] += 1

            # 已发货（上位 §6.4）
            if main is not None:
                shipped = any(li.shipped for li in ship_lists)
            else:
                shipped = group not in ("pending_details", "cancelled") and not (
                    group == "awaiting" and all_zero_shipped
                )
            if group == "pending_details":
                shipped = False
            ship_date = main.ship_date if main else None

            fc_state_missing = bool(ship.fc_code) and rules.fc_region(ship.fc_code) is None
            if fc_state_missing:
                fc_missing.add(ship.fc_code.upper())
            arr = rules.arrival(
                rules.ArrivalInputs(
                    ship_date=ship_date,
                    channel=zy.channel,
                    fc_code=ship.fc_code,
                    zhongyi_signed=zy.signed,
                    walmart_signed=wm.signed,
                    zhongyi_eta=zy.eta_delivery,
                    port_actual=zy.port_actual,
                    sail_actual=zy.sail_actual,
                    port_eta=zy.port_eta,
                    lingxing_eta=main.lingxing_eta if main else None,
                )
            )
            if not shipped and arr.source in (
                "fallback",
                "fallback_unknown_region",
                "lingxing_eta",
            ):
                arr = rules.Arrival(None, "none", arr.region, arr.region_unknown)

            ref = packing.get((ship.source_account_ref, store, ship.inbound_order_id or ""))
            is_test = rules.is_test_order(ship.inbound_order_id) or bool(ref and ref[2])
            if is_test:
                counts["test"] += 1
            is_cancelled = group == "cancelled"
            in_transit = (
                shipped
                and group not in ("closed", "cancelled")
                and shipment_type != "walmart_reinbound"
                and not is_test
            )

            listed_total = 0
            signed_not_listed = 0
            earliest: date | None = None
            ship_listing_unknown = False
            for line in lines:
                basis = (
                    line.shipped_qty if line.shipped_qty is not None else _qty(line.declared_qty)
                )
                floor = floors.get(ship.source_account_ref)
                found = flow.get(
                    (ship.source_account_ref, store, ship.shipment_id, line.msku)
                ) or flow.get((ship.source_account_ref, store, ship.shipment_id, line.gtin))
                first_day, listed = found if found else (None, 0)
                listed = max(listed, 0)
                before_floor = created is not None and floor is not None and created < floor
                listed_date_unknown = False
                if found:
                    state = (
                        "listed"
                        if listed >= basis and group == "closed"
                        else ("receiving" if listed > 0 else "not_listed")
                    )
                    saleable = first_day if listed > 0 else None
                elif before_floor and group == "closed":
                    listed = _qty(line.received_qty)
                    state, saleable, listed_date_unknown = "listed", None, True
                elif before_floor and _qty(line.received_qty) > 0 and group != "cancelled":
                    state, saleable = "unknown", None
                    ship_listing_unknown = True
                else:
                    state, saleable = "not_listed", None
                if state == "not_listed" and arr.date is not None:
                    saleable = arr.date + timedelta(days=rules.SALEABLE_AFTER_ARRIVAL_DAYS)
                signed = basis if (wm.signed is not None and listed == 0) else 0
                listed_total += listed
                signed_not_listed += signed
                if saleable is not None and (earliest is None or saleable < earliest):
                    earliest = saleable
                item_id = self._item_id(listings, store, line)
                row = WfsShipmentItemBoardRow(
                    id=uuid4(),
                    publication_id=publication_id,
                    store_id=store,
                    shipment_id=ship.shipment_id,
                    msku=line.msku,
                    gtin=line.gtin,
                    item_id=item_id,
                    local_sku=line.local_sku,
                    product_name=line.product_name,
                    declared_qty=_qty(line.declared_qty),
                    shipped_qty=basis,
                    received_qty=_qty(line.received_qty),
                    damaged_qty=_qty(line.damaged_qty),
                    listed_qty=listed,
                    first_listed_date=first_day if found else None,
                    listed_date_unknown=listed_date_unknown,
                    listing_state=state,
                    saleable_date=saleable,
                    signed_not_listed_qty=signed,
                    in_transit=in_transit,
                )
                item_rows.append(row)
                if in_transit and not is_cancelled:
                    pkey = (ship.source_account_ref, store, item_id or f"msku:{line.msku}")
                    agg = product.setdefault(
                        pkey,
                        {
                            "item_id": item_id,
                            "msku": line.msku,
                            "local_sku": line.local_sku,
                            "product_name": line.product_name,
                            "segments": dict.fromkeys(rules.SEGMENTS, 0),
                            "shipments": set(),
                            "signed": 0,
                            "earliest": None,
                        },
                    )
                    remaining = max(basis - listed, 0)
                    seg = "no_date" if state == "unknown" else rules.segment(saleable, today)
                    agg["segments"][seg] += remaining
                    agg["shipments"].add(ship.shipment_id)
                    agg["signed"] += signed
                    if saleable is not None and (
                        agg["earliest"] is None or saleable < agg["earliest"]
                    ):
                        agg["earliest"] = saleable
            if ship_listing_unknown:
                counts["listing_unknown"] += 1

            ship_rows.append(
                WfsShipmentBoardRow(
                    id=uuid4(),
                    publication_id=publication_id,
                    source_account_ref=ship.source_account_ref,
                    store_id=store,
                    shipment_id=ship.shipment_id,
                    inbound_order_id=ship.inbound_order_id,
                    shipment_status=ship.shipment_status,
                    status_group=group,
                    shipment_type=shipment_type,
                    fc_code=ship.fc_code,
                    region=arr.region,
                    main_shipping_list_code=main.code if main else None,
                    other_shipping_list_codes=[li.code for li in ship_lists[1:]],
                    ship_date=ship_date,
                    shipped=shipped,
                    arrival_date=arr.date,
                    arrival_source=arr.source,
                    region_unknown=arr.region_unknown,
                    walmart_signed_date=wm.signed,
                    earliest_saleable_date=earliest,
                    declared_qty=declared,
                    shipped_qty=shipped_sum,
                    received_qty=received,
                    damaged_qty=damaged,
                    listed_qty=listed_total,
                    signed_not_listed_qty=signed_not_listed,
                    shipped_qty_missing=shipped_missing,
                    received_qty_missing=received_missing,
                    listing_unknown=ship_listing_unknown,
                    in_transit=in_transit,
                    is_cancelled=is_cancelled,
                    is_test=is_test,
                    packing_order_id=ref[0] if ref else None,
                    packing_order_pk=ref[1] if ref else None,
                    lx_created_at=ship.lx_created_at,
                    closed_at=ship.to_closed_at,
                )
            )

        product_rows = [
            WfsProductBoardRow(
                id=uuid4(),
                publication_id=publication_id,
                store_id=store,
                source_account_ref=account,
                item_key=item_key,
                item_id=agg["item_id"],
                msku=agg["msku"],
                local_sku=agg["local_sku"],
                product_name=agg["product_name"],
                seg_overdue=agg["segments"]["overdue"],
                seg_d0_15=agg["segments"]["d0_15"],
                seg_d16_30=agg["segments"]["d16_30"],
                seg_d31_60=agg["segments"]["d31_60"],
                seg_over_60=agg["segments"]["over_60"],
                seg_no_date=agg["segments"]["no_date"],
                in_transit_shipments=len(agg["shipments"]),
                signed_not_listed_qty=agg["signed"],
                earliest_saleable_date=agg["earliest"],
            )
            for (account, store, item_key), agg in sorted(product.items())
        ]
        counts["shipments"] = len(ship_rows)
        counts["fc_without_state"] = len(fc_missing)
        extra = {
            "counts": counts,
            "flow_history_floor": min(floors.values(), default=None),
            "fc_without_state": sorted(fc_missing),
        }
        return ship_rows, item_rows, product_rows, extra

    # ---------------------------------------------------------------- publish
    def build(self) -> BuildResult:
        now = self.clock()
        today = today_beijing(now)
        statuses = source_statuses(self.session, now, self.sources)
        publication_id = uuid4()
        try:
            ships, items, products, extra = self.build_rows(publication_id, today)
            publication = WfsBoardPublication(
                id=publication_id,
                status="published",
                is_current=False,
                built_at=now,
                as_of_date=today,
                flow_history_floor=extra["flow_history_floor"],
                sources={k: v.as_json() for k, v in statuses.items()},
                counts={**extra["counts"], "fc_without_state_codes": extra["fc_without_state"]},
            )
            self.session.add(publication)
            self.session.flush()
            self.session.add_all(ships)
            self.session.add_all(items)
            self.session.add_all(products)
            self.session.flush()
            self.session.execute(
                update(WfsBoardPublication)
                .where(WfsBoardPublication.is_current.is_(True))
                .values(is_current=False)
            )
            self.session.flush()
            publication.is_current = True
            self.session.commit()
        except Exception as error:  # noqa: BLE001 —— 任何失败都只记失败行、保留上一份
            self.session.rollback()
            code = getattr(error, "code", None) or "WFS_BOARD_BUILD_FAILED"
            logger.exception("wfs_board_build_failed publication=%s", publication_id)
            self.session.add(
                WfsBoardPublication(
                    id=publication_id,
                    status="failed",
                    is_current=False,
                    built_at=now,
                    as_of_date=today,
                    sources={k: v.as_json() for k, v in statuses.items()},
                    counts={},
                    error_code=str(code)[:64],
                )
            )
            self.session.commit()
            raise
        self.prune(now)
        return BuildResult(publication_id, len(ships), extra["counts"])

    def prune(self, now: datetime) -> int:
        """发布之后的独立事务：已发布只留最近 7 份（结果行随外键级联删除），失败行留 7 天。"""
        keep = self.session.scalars(
            select(WfsBoardPublication.id)
            .where(WfsBoardPublication.status == "published")
            .order_by(WfsBoardPublication.is_current.desc(), WfsBoardPublication.built_at.desc())
            .limit(KEEP_PUBLISHED)
        ).all()
        removed = self.session.execute(
            delete(WfsBoardPublication).where(
                WfsBoardPublication.status == "published",
                WfsBoardPublication.id.not_in(keep),
                WfsBoardPublication.is_current.is_(False),
            )
        ).rowcount
        self.session.execute(
            delete(WfsBoardPublication).where(
                WfsBoardPublication.status == "failed",
                WfsBoardPublication.built_at < now - timedelta(days=KEEP_FAILED_DAYS),
            )
        )
        self.session.commit()
        return removed or 0


def current_publication(session: Session) -> WfsBoardPublication | None:
    return session.scalar(
        select(WfsBoardPublication).where(WfsBoardPublication.is_current.is_(True))
    )


def last_failure(session: Session) -> WfsBoardPublication | None:
    return session.scalar(
        select(WfsBoardPublication)
        .where(WfsBoardPublication.status == "failed")
        .order_by(WfsBoardPublication.built_at.desc())
        .limit(1)
    )
