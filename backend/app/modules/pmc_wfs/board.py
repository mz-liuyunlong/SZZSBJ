"""待创建货件 · 单列表（Rocky 2026-11-04 第 12–16 条；2026-12-08 第一期）。

一行 = 一个打包单 × 一个货件：
* 还有箱子没建货件的打包单，每单一行（待创建）；被挡住的也列出来，写明原因、不能勾选。
* 已确认创建的，每票一行；建成后一票有几个货件就几行（打包单号在几行里重复）。
发货状态由领星 SP 明细独立判定，不改变创建票或占箱记录。
"""

from __future__ import annotations

import typing
from datetime import UTC, date, datetime
from itertools import groupby
from typing import Literal

from pydantic import Field, PrivateAttr
from sqlalchemy import select

from app.modules.pmc_domestic.packing_users import user_names
from app.modules.pmc_domestic.warehouse_schemas import Strict
from app.modules.pmc_wfs.board_rules import StatusGroup, is_its
from app.modules.pmc_wfs.creation_models import WfsCreation, WfsCreationTicket
from app.modules.pmc_wfs.destination_rules import (
    DestinationInfo,
    RouteStatus,
    WarehouseKind,
    classify,
)
from app.modules.pmc_wfs.history_repository import history_lines
from app.modules.pmc_wfs.pending import BUSINESS_TZ, PendingFilter, PendingReader, PendingRow
from app.modules.pmc_wfs.pending_shipping import Shipping, attach_shipping
from app.modules.pmc_wfs.shipment_tracking import (
    Tracking,
    WarehouseCount,
    attach_tracking,
    distribution,
    matches_tracking,
)

POLL_MAX_ATTEMPTS = 10  # Rocky 2026-11-04: read back every 3 minutes, at most 10 times

RowStatus = Literal["pending", "submitting", "failed", "created", "shipped"]
ROW_STATUSES: tuple[str, ...] = typing.get_args(RowStatus)
STATUS_TEXT = {
    "pending": "待创建",
    "submitting": "提交中",
    "failed": "创建失败",
    "created": "已创建待发货确认",
    "shipped": "已发货",
}
BLOCKED_TEXT = {
    "PACKING_NOT_COMPLETED": "没点打包完成",
    "IDENTITY_MISSING": "缺店铺 / ItemID / MSKU",
    "LISTING_NOT_READY": "请核对目标店铺商品上架状态、WFS 资格、SKU 和 GTIN",
    "GTIN_INVALID": "GTIN 不是 14 位数字",
    "BOXES_REQUIRED": "没有装箱",
}


class ShipmentRead(Strict):
    shipment_id: str
    label_state: Literal["PENDING", "READY", "FAILED"] = "PENDING"
    fc: str | None = None  # Walmart 分配的仓库（回读后才有）


class TicketRow(Strict):
    operation_id: str
    order_id: str
    ticket_id: str
    number: int
    inbound_order_id: str | None = None  # 我方单号 = Walmart inboundOrderId（提交后才有）
    state: str
    status_label: str
    pks: list[str]
    skus: list[str]
    store_id: str | None
    store_name: str | None
    source_account_ref: str
    boxes: int
    units: int
    error_code: str | None = None
    error_message: str | None = None
    polls: int | None = None
    max_polls: int | None = None
    next_poll_at: datetime | None = None
    cancellation: str | None = None
    shipments: list[ShipmentRead] = Field(default_factory=list)
    expected_delivery_at: str | None = None
    created_at: datetime
    created_by: str  # 点「确认创建」的人（账号编号）
    created_by_name: str | None = None  # 显示用姓名（Rocky 2026-11-05：页面显示姓名）


DispatchFilter = Literal["unlinked", "linked", "shipped"]
LabelFilter = Literal["attention", "printed", "ready"]


class HistoryItem(Strict):
    sku: str | None
    msku: str
    gtin: str
    product_name: str | None
    declared_qty: int | None


class BoardRow(Strict):
    tracking: Tracking | None = None
    destination_info: DestinationInfo | None = None
    source: Literal["system", "lingxing"] = "system"
    platform_status: str | None = None
    history_items: list[HistoryItem] = Field(default_factory=list)
    _history_account: str | None = PrivateAttr(default=None)
    shipment_type: Literal["normal", "its"] | None = None
    shipment_boxes: int | None = None
    shipment_units: int | None = None
    group_count: int | None = None
    key: str
    kind: Literal["pending", "shipment"]
    status: RowStatus
    status_label: str
    detail: str | None = None  # 可建箱数、提交中「已查询 x/10 次」、失败原因、被挡原因
    sort_at: datetime | None = None
    order_id: str
    pk: str
    store_id: str | None = None
    store_name: str | None = None
    sku: str | None = None
    product_name: str | None = None
    item_id: str | None = None
    gtin: str | None = None
    msku: str | None = None
    business_test: bool = False
    pending: PendingRow | None = None  # kind = pending
    ticket: TicketRow | None = None  # kind = shipment
    shipment_id: str | None = None
    fc: str | None = None
    label_state: str | None = None
    shipping: Shipping | None = None
    print_count: int = 0
    printed_at: datetime | None = None
    printed_by: str | None = None


class BoardRowCounts(Strict):
    pending: int = 0
    submitting: int = 0
    failed: int = 0
    created: int = 0
    shipped: int = 0
    overdue: int = 0  # 待创建里打包完成满 N 天的


class CreatedCounts(Strict):
    all: int
    linked: int
    unlinked: int
    shipped: int
    attention: int


class BoardRowList(Strict):
    distribution: list[WarehouseCount] = Field(default_factory=list)
    created_counts: CreatedCounts | None = None
    destinations: list[str] = Field(default_factory=list)
    items: list[BoardRow]
    total: int
    counts: BoardRowCounts


class RowQuery(PendingFilter):
    status_group: StatusGroup | None = None
    in_transit: bool = False
    tracking_type: Literal["walmart_reinbound", "type_pending", "normal", "its"] | None = None
    arrival_source: str | None = Field(default=None, max_length=40)
    hide_tests: bool = False
    route_status: RouteStatus | None = None
    warehouse_kind: WarehouseKind | None = None
    created_only: bool = False
    created_from: date | None = None
    created_to: date | None = None
    shipment_type: Literal["normal", "its"] | None = None
    destination: str | None = Field(default=None, max_length=128)
    dispatch_filter: DispatchFilter | None = None
    label_filter: LabelFilter | None = None
    cancelled_only: bool = False
    statuses: list[RowStatus] = Field(default_factory=list)
    only_overdue: bool = False
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)


def shipment_quantities(info: TicketRow, allocation: dict, record: dict, count: int):
    boxes, units = record.get("cartons"), record.get("units")
    if type(boxes) is not int or boxes <= 0:
        boxes = info.boxes if count == 1 and info.boxes > 0 else None
    if type(units) is not int or units <= 0:
        units = info.units if count == 1 and info.units > 0 else None
        packs = {r.get("units_per_box") for r in allocation.get("ranges", [])}
        if not units and boxes and len(packs) == 1:
            pack = packs.pop()
            if type(pack) is int and pack > 0 and info.boxes * pack == info.units:
                units = boxes * pack
    return boxes, units


def dispatch_group(row: BoardRow) -> DispatchFilter:
    if row.status == "shipped":
        return "shipped"
    return "linked" if row.shipping and row.shipping.dispatches else "unlinked"


def label_group(row: BoardRow) -> LabelFilter | None:
    from app.modules.pmc_wfs.shipment_status import cancelled

    if row.source == "lingxing" or cancelled(row.platform_status):
        return None
    if row.label_state != "READY":
        return "attention"
    return "printed" if row.print_count else "ready"


def ticket_label(ticket) -> str:
    polling = ticket.result.get("polling")
    if ticket.state == "QUEUED":
        return "已确认待提交"
    if ticket.state == "RUNNING" and polling:
        count, most = polling.get("count", 0), polling.get("max", POLL_MAX_ATTEMPTS)
        return f"提交中 · 已查询 {count}/{most} 次"
    if ticket.state == "RUNNING":
        return "提交中"
    if ticket.state == "UNKNOWN":
        return "结果待核实"
    if ticket.state == "FAILED":
        return {
            "WFS_RESULT_TIMEOUT": "查询超时",
            "WFS_PLATFORM_REJECTED": "Walmart 拒绝",
        }.get(ticket.error_code or "", "创建失败")
    return STATUS_TEXT["created"]


def ticket_status(ticket) -> RowStatus:
    if ticket.state == "FAILED":
        return "failed"
    if ticket.state == "SUCCEEDED":
        return "created"
    return "submitting"


def ticket_row(op, ticket, names: dict[str, str] | None = None) -> TicketRow:
    ranges = ticket.allocation.get("ranges", [])
    order = op.snapshot.get("order") or {}
    shipments = ticket.result.get("shipments", {})
    polling = ticket.result.get("polling") or {}
    return TicketRow(
        operation_id=str(op.id),
        order_id=str(op.order_id),
        ticket_id=str(ticket.id),
        number=ticket.number,
        inbound_order_id=ticket.inbound_order_id,
        state=ticket.state,
        status_label=ticket_label(ticket),
        pks=list(dict.fromkeys(r.get("pk", "") for r in ranges if r.get("pk"))),
        skus=list(dict.fromkeys(r.get("sku", "") for r in ranges if r.get("sku"))),
        store_id=op.store_id,
        store_name=order.get("store_name"),
        source_account_ref=op.source_account_ref,
        boxes=int(ticket.allocation.get("boxes", 0)),
        units=int(ticket.allocation.get("units", 0)),
        error_code=ticket.error_code,
        error_message=ticket.result.get("error_message"),
        polls=polling.get("count") if polling else None,
        max_polls=polling.get("max", POLL_MAX_ATTEMPTS) if polling else None,
        next_poll_at=polling.get("next_at") if polling else None,
        cancellation="cancelled"
        if ticket.result.get("cancelled_at")
        else ticket.result.get("cancel_pending")
        or ("blocked" if ticket.result.get("cancel_blocked") else None),
        shipments=[
            ShipmentRead(
                shipment_id=sid,
                label_state=value.get("state", "PENDING"),
                fc=(shipments.get(sid) or {}).get("fc"),
            )
            for sid in dict.fromkeys([*shipments, *ticket.result.get("labels", {})])
            for value in [ticket.result.get("labels", {}).get(sid, {})]
        ],
        expected_delivery_at=op.snapshot.get("expected_delivery_at"),
        created_at=op.created_at,
        created_by=op.actor_uid,
        created_by_name=(names or {}).get(op.actor_uid, op.actor_uid),
    )


def _completed_on(snapshot_order: dict) -> date | None:
    value = ((snapshot_order or {}).get("box_set") or {}).get("completed_at")
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    from app.modules.pmc_wfs.pending import BUSINESS_TZ

    aware = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    return aware.astimezone(BUSINESS_TZ).date()


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class CreationRows:
    """``GET /api/pmc/wfs/pending-packing/rows``：待创建行 + 货件行，按时间倒序、分页。"""

    def __init__(self, reader: PendingReader):
        self.reader = reader
        self.s, self.accounts, self.stores = reader.session, reader.accounts, reader.stores

    def _pending(self, query: RowQuery) -> list[BoardRow]:
        rows = []
        for row in self.reader.open_rows(query):
            order = row.order
            detail = (
                "；".join(BLOCKED_TEXT.get(r, r) for r in row.blocked_reasons)
                if row.blocked_reasons
                else f"可建 {row.available_boxes} 箱 / {row.available_units} 件"
            )
            rows.append(
                BoardRow(
                    key=f"pending:{order.id}",
                    kind="pending",
                    status="pending",
                    status_label=STATUS_TEXT["pending"],
                    detail=detail,
                    sort_at=order.box_set.completed_at if order.box_set else None,
                    order_id=str(order.id),
                    pk=order.pk,
                    store_id=order.store_id,
                    store_name=order.store_name,
                    sku=order.sku,
                    product_name=order.product_name,
                    item_id=order.item_id,
                    gtin=order.gtin,
                    msku=order.msku,
                    business_test=row.business_test,
                    pending=row,
                )
            )
        return rows

    def _pairs(self, query: RowQuery, owned: set[tuple[str, str, str]]):
        stmt = (
            select(WfsCreation, WfsCreationTicket)
            .join(WfsCreationTicket, WfsCreationTicket.operation_id == WfsCreation.id)
            .where(WfsCreation.source_account_ref.in_(self.accounts))
            .order_by(WfsCreation.created_at.desc(), WfsCreation.id, WfsCreationTicket.number)
        )
        if query.created_only:
            stmt = stmt.where(WfsCreationTicket.state == "SUCCEEDED")
        if self.stores is not None:
            stmt = stmt.where(WfsCreation.store_id.in_(self.stores))
        if query.store_id:
            stmt = stmt.where(WfsCreation.store_id == query.store_id)
        pairs = []
        for op, ticket in self.s.execute(stmt).all():
            # Reserve successful local keys before filters, even if the historical date differs.
            if query.created_only:
                result = ticket.result or {}
                for field in ("shipments", "labels"):
                    owned.update(
                        (op.source_account_ref, op.store_id, sid) for sid in result.get(field) or {}
                    )
            order = op.snapshot.get("order") or {}
            if query.only_test and not order.get("is_test"):
                continue
            if query.created_only:
                moment = _aware(op.created_at)
                created = moment.astimezone(BUSINESS_TZ).date() if moment else None
                if query.created_from and (not created or created < query.created_from):
                    continue
                if query.created_to and (not created or created > query.created_to):
                    continue
                if query.shipment_type and query.shipment_type != (
                    "its" if op.snapshot.get("its") else "normal"
                ):
                    continue
            day = _completed_on(order)
            if query.completed_from and (day is None or day < query.completed_from):
                continue
            if query.completed_to and (day is None or day > query.completed_to):
                continue
            pairs.append((op, ticket))
        return pairs

    def _shipments(self, query: RowQuery) -> list[BoardRow]:
        rows = []
        owned: set[tuple[str, str, str]] = set()
        pairs = self._pairs(query, owned)
        names = user_names(self.s, (op.actor_uid for op, _ticket in pairs))
        for op, ticket in pairs:
            status = ticket_status(ticket)
            info = ticket_row(op, ticket, names)
            order = op.snapshot.get("order") or {}
            detail = None
            if status == "submitting":
                detail = info.status_label
            elif status == "failed":
                detail = info.error_message or info.error_code
            common = dict(
                kind="shipment",
                sort_at=op.created_at,
                order_id=str(op.order_id),
                pk=info.pks[0] if info.pks else str(order.get("pk") or ""),
                store_id=op.store_id,
                store_name=order.get("store_name"),
                sku=", ".join(info.skus) or order.get("sku"),
                product_name=order.get("product_name"),
                item_id=order.get("item_id"),
                gtin=order.get("gtin"),
                msku=order.get("msku"),
                business_test=bool(order.get("is_test")),
                ticket=info,
                shipment_type="its" if op.snapshot.get("its") else "normal",
            )
            result = ticket.result or {}
            sids = (
                list(
                    dict.fromkeys([*(result.get("shipments") or {}), *(result.get("labels") or {})])
                )
                if status == "created"
                else []
            )
            if not sids:
                rows.append(
                    BoardRow(
                        key=f"ticket:{ticket.id}",
                        status=status,
                        status_label=STATUS_TEXT[status],
                        detail=detail,
                        **common,
                    )
                )
                continue
            shipments = result.get("shipments") or {}
            labels = result.get("labels") or {}
            for sid in sids:
                label = labels.get(sid) or {}
                record = shipments.get(sid) or {}
                fc = record.get("fc")
                boxes, units = shipment_quantities(info, ticket.allocation, record, len(sids))
                rows.append(
                    BoardRow(
                        key=f"ticket:{ticket.id}:{sid}",
                        status="created",
                        status_label=STATUS_TEXT["created"],
                        detail=None if fc else "FC 待返回",
                        shipment_id=sid,
                        platform_status=record.get("status"),
                        shipment_boxes=boxes,
                        shipment_units=units,
                        fc=fc,
                        label_state=label.get("state"),
                        print_count=int(label.get("prints", 0)),
                        printed_at=label.get("printed_at"),
                        printed_by=label.get("printed_by"),
                        **common,
                    )
                )
        if query.created_only and not (
            query.only_test or query.completed_from or query.completed_to
        ):
            rows.extend(self._history(query, owned))
        return rows

    def _history(self, query: RowQuery, owned: set[tuple[str, str, str]]) -> list[BoardRow]:
        names = {opt.value: opt.label for opt in self.reader.options().stores}
        lines = history_lines(self.s, self.accounts, self.stores, query.store_id)
        rows = []
        for ident, group in groupby(lines, key=lambda line: line.id):
            records = list(group)
            cargo = records[0]
            key = (cargo.source_account_ref, cargo.store_id, cargo.shipment_id)
            if key in owned:
                continue
            owned.add(key)
            created = cargo.lx_created_at
            day = created.astimezone(BUSINESS_TZ).date() if created else None
            if query.created_from and (not day or day < query.created_from):
                continue
            if query.created_to and (not day or day > query.created_to):
                continue
            kind = "its" if is_its(cargo.fc_code) else "normal"
            if query.shipment_type and query.shipment_type != kind:
                continue
            items = [
                HistoryItem(
                    sku=r.local_sku,
                    msku=r.msku,
                    gtin=r.gtin,
                    product_name=r.product_name,
                    declared_qty=r.declared_qty,
                )
                for r in records
                if r.line_id
            ]
            units = None
            if items and all(i.declared_qty is not None for i in items):
                units = sum(i.declared_qty for i in items if i.declared_qty is not None)
            row = BoardRow(
                key=f"lingxing:{ident}",
                order_id=f"lingxing:{ident}",
                pk="",
                kind="shipment",
                source="lingxing",
                platform_status=cargo.shipment_status or cargo.lingxing_status_name,
                status="created",
                status_label=STATUS_TEXT["created"],
                sort_at=created,
                store_id=cargo.store_id,
                store_name=names.get(cargo.store_id),
                shipment_id=cargo.shipment_id,
                shipment_type=kind,
                fc=cargo.fc_code,
                shipment_units=units,
                history_items=items,
                sku=", ".join(dict.fromkeys(i.sku or i.msku for i in items)) or None,
                product_name=", ".join(
                    dict.fromkeys(i.product_name for i in items if i.product_name)
                )
                or None,
                msku=", ".join(dict.fromkeys(i.msku for i in items)) or None,
                gtin=", ".join(dict.fromkeys(i.gtin for i in items)) or None,
            )
            row._history_account = cargo.source_account_ref
            rows.append(row)
        return rows

    @staticmethod
    def _matches(row: BoardRow, keyword: str) -> bool:
        if not keyword.strip() or row.kind == "pending":  # pending rows: filtered in SQL
            return True
        needle = keyword.strip().lower()
        ticket = row.ticket
        # 和待创建行（SQL 里搜 PK / SKU / ItemID / GTIN / MSKU）同一套字段，各状态都能搜到。
        values = [
            row.pk,
            (row.tracking.inbound_order_id or "") if row.tracking else "",
            row.sku or "",
            row.item_id or "",
            row.gtin or "",
            row.msku or "",
            row.shipment_id or "",
            *(
                (v for d in row.shipping.dispatches for v in [d.code, *d.numbers])
                if row.shipping
                else ()
            ),
            row.store_name or "",
            *(ticket.pks if ticket else []),
            *(ticket.skus if ticket else []),
            (ticket.inbound_order_id or "") if ticket else "",
            *((s.shipment_id for s in ticket.shipments) if ticket and not row.shipment_id else []),
        ]
        return any(needle in value.lower() for value in values)

    def list(self, query: RowQuery, *, can_track: bool = False) -> BoardRowList:
        rows = self._shipments(query)
        if not query.created_only:
            rows = [*self._pending(query), *rows]
        attach_shipping(self.s, rows)
        destinations = []
        created_counts = None
        if query.created_only:
            from collections import Counter

            from app.modules.pmc_wfs.shipment_status import cancelled

            if can_track:
                attach_tracking(self.s, rows)
                rows = [r for r in rows if matches_tracking(r, query)]
            if query.cancelled_only:
                rows = [row for row in rows if cancelled(row.platform_status)]
            groups = Counter(r.order_id for r in rows)
            for row in rows:
                row.group_count = groups[row.order_id]
            destinations = sorted({r.fc for r in rows if r.fc})
            for row in rows:
                row.destination_info = classify(row.fc)
            if query.route_status:
                rows = [
                    r
                    for r in rows
                    if r.destination_info and r.destination_info.status == query.route_status
                ]
            if query.warehouse_kind:
                rows = [
                    r
                    for r in rows
                    if r.destination_info and r.destination_info.kind == query.warehouse_kind
                ]
            if query.destination:
                rows = [r for r in rows if r.fc == query.destination]
        rows = [r for r in rows if self._matches(r, query.keyword)]
        if query.created_only:
            created_counts = CreatedCounts(
                all=len(rows),
                unlinked=sum(dispatch_group(r) == "unlinked" for r in rows),
                linked=sum(dispatch_group(r) == "linked" for r in rows),
                shipped=sum(r.status == "shipped" for r in rows),
                attention=sum(label_group(r) == "attention" for r in rows),
            )
            if query.dispatch_filter:
                rows = [r for r in rows if dispatch_group(r) == query.dispatch_filter]
            if query.label_filter:
                rows = [r for r in rows if label_group(r) == query.label_filter]
        counts = BoardRowCounts(
            **{k: sum(r.status == k for r in rows) for k in ROW_STATUSES},
            overdue=sum(bool(r.pending and r.pending.overdue) for r in rows),
        )
        wanted = set(query.statuses or ROW_STATUSES)
        rows = [r for r in rows if r.status in wanted]
        if query.only_overdue:
            rows = [r for r in rows if r.pending and r.pending.overdue]
        floor = datetime.min.replace(tzinfo=UTC)
        rows.sort(key=lambda r: _aware(r.sort_at) or floor, reverse=True)
        if query.created_only:
            # Keep each packing order together, newest operation first.
            grouped: dict[str, list[BoardRow]] = {}
            for row in rows:
                grouped.setdefault(row.order_id, []).append(row)
            rows = [r for group in grouped.values() for r in group]
        start = (query.page - 1) * query.page_size
        return BoardRowList(
            distribution=distribution(rows) if query.created_only else [],
            created_counts=created_counts,
            destinations=destinations,
            items=rows[start : start + query.page_size],
            total=len(rows),
            counts=counts,
        )
