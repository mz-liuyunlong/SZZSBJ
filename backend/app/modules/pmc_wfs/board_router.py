"""WFS 货件看板只读接口（PRP PR-4 §4、§5）。

权限只看权限点 ``page:pmc:wfs-shipment-board:view``（硬要求第七节：不判断角色 / 用户）；数据再按
来源账号范围和店铺数据范围过滤，看不到的店铺不出现在列表、汇总里，详情直接 404。
接口先读当前发布 id，再按 id 读结果行；两步之间切换了发布也读不到半份（旧份在保留的 7 份里）。
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Select, func, or_, select, tuple_
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import require_permission
from app.db.session import get_db_session
from app.modules.data_pages.models import LingxingStoreDimension
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.pmc_wfs import board_rules
from app.modules.pmc_wfs.board_builder import current_publication, last_failure
from app.modules.pmc_wfs.board_models import (
    WfsProductBoardRow,
    WfsShipmentBoardRow,
    WfsShipmentItemBoardRow,
)
from app.modules.pmc_wfs.destination_rules import RouteStatus, WarehouseKind, classify
from app.modules.pmc_wfs.lingxing_models import LingxingWfsShipment
from app.modules.pmc_wfs.store_defaults_router import store_scope

VIEW = "page:pmc:wfs-shipment-board:view"
router = APIRouter(prefix="/api/pmc/wfs", tags=["PMC WFS Shipment Board"])
DB = Annotated[Session, Depends(get_db_session)]
Viewer = Annotated[Principal, Depends(require_permission(VIEW))]
Accounts = Annotated[frozenset[str], Depends(require_source_account_scope)]
ERRORS = {code: {"model": ErrorEnvelope} for code in (401, 403, 404, 422, 500)}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ShipmentQuery(Strict):
    route_status: RouteStatus | None = None
    warehouse_kind: WarehouseKind | None = None
    store_id: str | None = Field(default=None, max_length=64)
    status_group: (
        Literal["pending_details", "awaiting", "receiving", "closed", "cancelled", "other"] | None
    ) = None
    shipment_type: Literal["normal", "its", "walmart_reinbound", "type_pending"] | None = None
    in_transit: bool | None = None
    arrival_from: date | None = None
    arrival_to: date | None = None
    arrival_source: str | None = Field(default=None, max_length=40)
    keyword: str = Field(default="", max_length=200)
    show_cancelled: bool = False
    show_test: bool = False
    sort: Literal["arrival_asc", "arrival_desc", "created_desc", "created_asc"] = "arrival_asc"
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)


class ProductQuery(Strict):
    store_id: str | None = Field(default=None, max_length=64)
    segment: Literal["overdue", "d0_15", "d16_30", "d31_60", "over_60", "no_date"] | None = None
    keyword: str = Field(default="", max_length=200)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)


def _scope(session: Session, actor: Principal) -> frozenset[str] | None:
    return store_scope(session, actor)


def _limit(stmt: Select, column, accounts: frozenset[str] | None, stores, account_column=None):
    if stores is not None:
        stmt = stmt.where(column.in_(stores))
    if account_column is not None and accounts is not None:
        stmt = stmt.where(account_column.in_(accounts))
    return stmt


def _row(model, value) -> dict:
    return {
        c.name: getattr(value, c.name)
        for c in model.__table__.columns
        if c.name != "publication_id"
    }


def _names(session, pairs):
    """Lookup only authorized identities. Conflicting aliases must not pick a random name."""
    if not pairs:
        return {}
    d = LingxingStoreDimension
    names = {pair: set() for pair in pairs}
    stmt = select(d.source_account_ref, d.store_id, d.store_name).where(
        tuple_(d.source_account_ref, d.store_id).in_(pairs),
        or_(d.platform_code == "walmart", d.platform_code_raw == "10008"),
    )
    for account, store, name in session.execute(stmt):
        if name and name.strip():
            names[account, store].add(name.strip())
    return {k: next(iter(v)) if len(v) == 1 else None for k, v in names.items()}


def _labeled(session, model, rows):
    names = _names(session, {(r.source_account_ref, r.store_id) for r in rows})
    result = [
        {**_row(model, r), "store_name": names[r.source_account_ref, r.store_id]} for r in rows
    ]
    if model is WfsShipmentBoardRow:
        for item in result:
            item["destination_info"] = classify(item["fc_code"]).model_dump()
    return result


def _store_options(session, publication_id, accounts, stores):
    def scoped(m):
        stmt = select(m.source_account_ref, m.store_id).where(m.publication_id == publication_id)
        return _limit(stmt, m.store_id, accounts, stores, m.source_account_ref)

    pairs = set(
        session.execute(scoped(WfsShipmentBoardRow).union(scoped(WfsProductBoardRow))).tuples()
    )
    labels: dict[str, set[str | None]] = {}
    for (_, store), name in _names(session, pairs).items():
        labels.setdefault(store, set()).add(name)
    return [
        {"store_id": k, "store_name": next(iter(v)) if len(v) == 1 else None}
        for k, v in sorted(labels.items())
    ]


def _empty(request: Request, query) -> dict:
    return success_response(
        request,
        data={"items": [], "total": 0},
        meta={"published": False, "page": query.page, "page_size": query.page_size},
    )


@router.get("/shipments", response_model=SuccessEnvelope[dict, dict], responses=ERRORS)
def shipments(
    request: Request,
    q: Annotated[ShipmentQuery, Query()],
    session: DB,
    actor: Viewer,
    accounts: Accounts,
):
    stores = _scope(session, actor)
    current = current_publication(session)
    if current is None:
        return _empty(request, q)
    m = WfsShipmentBoardRow
    stmt = select(m).where(m.publication_id == current.id)
    stmt = _limit(stmt, m.store_id, accounts, stores, m.source_account_ref)
    if q.store_id:
        stmt = stmt.where(m.store_id == q.store_id)
    if q.status_group:
        stmt = stmt.where(m.status_group == q.status_group)
    if q.shipment_type:
        stmt = stmt.where(m.shipment_type == q.shipment_type)
    if q.in_transit is not None:
        stmt = stmt.where(m.in_transit.is_(q.in_transit))
    if q.arrival_from:
        stmt = stmt.where(m.arrival_date >= q.arrival_from)
    if q.arrival_to:
        stmt = stmt.where(m.arrival_date <= q.arrival_to)
    if q.arrival_source:
        stmt = stmt.where(m.arrival_source == q.arrival_source)
    if not q.show_cancelled:
        stmt = stmt.where(m.is_cancelled.is_(False))
    if not q.show_test:
        stmt = stmt.where(m.is_test.is_(False))
    keyword = q.keyword.strip()
    if keyword:
        like = f"%{keyword}%"
        item_match = select(WfsShipmentItemBoardRow.shipment_id).where(
            WfsShipmentItemBoardRow.publication_id == current.id,
            or_(
                WfsShipmentItemBoardRow.msku.ilike(like),
                WfsShipmentItemBoardRow.local_sku.ilike(like),
                WfsShipmentItemBoardRow.item_id.ilike(like),
            ),
        )
        stmt = stmt.where(
            or_(
                m.shipment_id.ilike(like),
                m.inbound_order_id.ilike(like),
                m.main_shipping_list_code.ilike(like),
                m.shipment_id.in_(item_match),
            )
        )
    # Aggregate only scoped rows matching the current business filters, before pagination.
    scoped = stmt.subquery()
    fc = scoped.c.fc_code
    stats = session.execute(
        select(
            fc,
            func.count(),
            func.count().filter(scoped.c.status_group.not_in(("closed", "cancelled"))),
        ).group_by(fc)
    )
    distribution = {}
    chosen = []
    for raw, count, active in stats:
        info = classify(raw)
        if q.route_status and q.route_status != info.status:
            continue
        if q.warehouse_kind and q.warehouse_kind != info.kind:
            continue
        chosen.append(raw)
        code = (raw or "").strip().upper()
        bucket = distribution.setdefault(
            code, dict(fc=code, destination_info=info.model_dump(), total=0, active=0)
        )
        bucket["total"] += count
        bucket["active"] += active
    if q.route_status or q.warehouse_kind:
        matching = m.fc_code.in_([code for code in chosen if code is not None])
        stmt = stmt.where(or_(matching, m.fc_code.is_(None)) if None in chosen else matching)
    total = sum(row["total"] for row in distribution.values())
    order = {
        "arrival_asc": (m.arrival_date.asc().nulls_last(), m.shipment_id),
        "arrival_desc": (m.arrival_date.desc().nulls_last(), m.shipment_id),
        "created_desc": (m.lx_created_at.desc().nulls_last(), m.shipment_id),
        "created_asc": (m.lx_created_at.asc().nulls_last(), m.shipment_id),
    }[q.sort]
    rows = session.scalars(
        stmt.order_by(*order).offset((q.page - 1) * q.page_size).limit(q.page_size)
    ).all()
    return success_response(
        request,
        data={
            "items": _labeled(session, m, rows),
            "total": total,
            "distribution": list(distribution.values()),
        },
        meta={
            "published": True,
            "publication_id": str(current.id),
            "page": q.page,
            "page_size": q.page_size,
        },
    )


@router.get(
    "/shipments/{store_id}/{shipment_id}",
    response_model=SuccessEnvelope[dict, dict],
    responses=ERRORS,
)
def shipment_detail(
    request: Request,
    store_id: str,
    shipment_id: str,
    session: DB,
    actor: Viewer,
    accounts: Accounts,
):
    stores = _scope(session, actor)
    current = current_publication(session)
    if current is None or (stores is not None and store_id not in stores):
        raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
    m = WfsShipmentBoardRow
    row = session.scalar(
        select(m).where(
            m.publication_id == current.id,
            m.store_id == store_id,
            m.shipment_id == shipment_id,
            m.source_account_ref.in_(accounts),
        )
    )
    if row is None:
        raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
    items = session.scalars(
        select(WfsShipmentItemBoardRow)
        .where(
            WfsShipmentItemBoardRow.publication_id == current.id,
            WfsShipmentItemBoardRow.store_id == store_id,
            WfsShipmentItemBoardRow.shipment_id == shipment_id,
        )
        .order_by(WfsShipmentItemBoardRow.msku, WfsShipmentItemBoardRow.gtin)
    ).all()
    return success_response(
        request,
        data={
            "shipment": _labeled(session, m, [row])[0],
            "items": [_row(WfsShipmentItemBoardRow, i) for i in items],
        },
        meta={"publication_id": str(current.id)},
    )


@router.get("/products", response_model=SuccessEnvelope[dict, dict], responses=ERRORS)
def products(
    request: Request,
    q: Annotated[ProductQuery, Query()],
    session: DB,
    actor: Viewer,
    accounts: Accounts,
):
    stores = _scope(session, actor)
    current = current_publication(session)
    if current is None:
        return _empty(request, q)
    m = WfsProductBoardRow
    stmt = select(m).where(m.publication_id == current.id)
    stmt = _limit(stmt, m.store_id, accounts, stores, m.source_account_ref)
    if q.store_id:
        stmt = stmt.where(m.store_id == q.store_id)
    if q.segment:
        stmt = stmt.where(getattr(m, f"seg_{q.segment}") > 0)
    keyword = q.keyword.strip()
    if keyword:
        like = f"%{keyword}%"
        stmt = stmt.where(or_(m.item_id.ilike(like), m.msku.ilike(like), m.local_sku.ilike(like)))
    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = session.scalars(
        stmt.order_by(m.item_id.is_(None), m.store_id, m.item_key)
        .offset((q.page - 1) * q.page_size)
        .limit(q.page_size)
    ).all()
    return success_response(
        request,
        data={"items": _labeled(session, m, rows), "total": total},
        meta={
            "published": True,
            "publication_id": str(current.id),
            "page": q.page,
            "page_size": q.page_size,
        },
    )


@router.get("/board/meta", response_model=SuccessEnvelope[dict, dict], responses=ERRORS)
def board_meta(request: Request, session: DB, actor: Viewer, accounts: Accounts):
    current = current_publication(session)
    counts = {}
    if current:
        # Publication diagnostics cover every account. Compute visible totals independently.
        m = WfsShipmentBoardRow
        stmt = select(
            func.count().label("shipments"),
            func.count().filter(m.listing_unknown).label("listing_unknown"),
            func.count(func.distinct(m.fc_code)).filter(m.region_unknown).label("fc_without_state"),
        ).where(m.publication_id == current.id, m.is_test.is_(False), m.is_cancelled.is_(False))
        stores = _scope(session, actor)
        stmt = _limit(stmt, m.store_id, accounts, stores, m.source_account_ref)
        counts = dict(session.execute(stmt).mappings().one())
        if stores is None:
            counts["unmapped"] = session.scalar(
                select(func.count())
                .select_from(LingxingWfsShipment)
                .where(
                    LingxingWfsShipment.source_account_ref.in_(accounts),
                    LingxingWfsShipment.store_mapping_status == "unmapped",
                    LingxingWfsShipment.missing_since.is_(None),
                )
            )
    failure = last_failure(session)
    if failure is not None and current is not None and failure.built_at < current.built_at:
        failure = None
    return success_response(
        request,
        data={
            "published": current is not None,
            "built_at": current.built_at.isoformat() if current else None,
            "as_of_date": current.as_of_date.isoformat() if current else None,
            "flow_history_floor": current.flow_history_floor.isoformat()
            if current and current.flow_history_floor
            else None,
            "sources": current.sources if current else {},
            "counts": counts,
            "stores": _store_options(session, current.id, accounts, stores) if current else [],
            "last_failure": {
                "built_at": failure.built_at.isoformat(),
                "error_code": failure.error_code,
            }
            if failure
            else None,
            "rules": board_rules.rules_snapshot(),
        },
        meta={},
    )
