"""订单审核的单行只读参考。正式算价、审核和导出均不调用。"""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.core.config import get_settings
from app.integrations.lingxing.business_api import LingxingBusinessApiExecutor
from app.integrations.lingxing.openapi import LingxingOpenApiClient, LingxingOpenApiError
from app.integrations.lingxing.token_manager import get_shared_lingxing_token_manager
from app.modules.settlement_profit.models import SettlementOrderLine as Line
from app.modules.settlement_profit.models import SettlementOrderReview as Review
from app.modules.warehouse_wfs.inventory_flow_models import WfsCostValuationFlowOds as Flow

from . import service
from .calc import _segment_of, month_is_closed
from .rules import LAST_RECEIVED_SOURCE, _flow_cost, shipment_code
from .rules import money as round_money
from .schemas import Money, money

INTERFACE = "LX-C4DB859443E2"


class CostReference(BaseModel):
    source: Literal["history", "order", "none", "unavailable"] = "none"
    basis: str = ""
    purchase: Money | None = None
    head: Money | None = None


def eligible(line: Line, review: Review) -> bool:
    return bool(
        review.review_status in {"pending", "rejected"}
        and not (review.frozen_at or line.frozen_at)
        and review.content_hash == line.content_hash
        and line.line_kind == "sale"
        and line.fulfillment_type == "wfs"
        and line.quantity > 0
        and line.msku
        and line.platform_order_no
        and (line.purchase_cny is None or line.head_cny is None)
        and line.cost_sources
        and all(
            (
                s.get("kind") == "missing"
                or (s.get("kind") == "entry" and s.get("source_kind") == "missing")
            )
            and (not s.get("msku") or s["msku"] == line.msku)
            for s in line.cost_sources
        )
    )


def historical(line: Line, rows: list[Flow]) -> CostReference | None:
    # 已按观察时间倒序。同一条出库会出现在多次全窗同步中。
    batches: dict[UUID, list[Flow]] = defaultdict(list)
    for row in rows:
        batches[row.run_id].append(row)
    for batch in batches.values():
        if sum(-r.quantity for r in batch) != line.quantity:
            continue
        purchase = head = Decimal(0)
        refs = []
        for r in batch:
            source = (r.cost_source or "").strip()
            code = shipment_code(source)
            if not code and source != LAST_RECEIVED_SOURCE:
                break
            if r.currency_code not in (None, "CNY"):
                break
            p, h = _flow_cost(_segment_of(r))
            if not p or not h:
                break
            refs.append(f"发货单 {code}" if code else "最近签收")
            purchase += p * abs(r.quantity)
            head += h * abs(r.quantity)
        else:
            return CostReference(
                source="history",
                basis="历史流水 · " + "、".join(dict.fromkeys(refs)),
                purchase=money(round_money(purchase / line.quantity), "CNY"),
                head=money(round_money(head / line.quantity), "CNY"),
            )
    return None


def history_lookup(session: Session, line: Line) -> CostReference | None:
    if not line.gtin:
        return None
    rows = session.scalars(
        select(Flow)
        .options(defer(Flow.payload_json))
        .where(
            Flow.source_account_ref == line.source_account_ref,
            Flow.store_id == line.store_id,
            Flow.msku == line.msku,
            Flow.gtin == line.gtin,
            Flow.order_number == (line.purchase_order_no or line.platform_order_no),
            Flow.quantity < 0,
            Flow.is_current.is_(False),
            Flow.superseded_by_run_id.is_not(None),
        )
        .order_by(Flow.observed_at.desc(), Flow.id)
    ).all()
    return historical(line, list(rows))


def _unit(value: Any) -> Money | None:
    if (
        not isinstance(value, dict)
        or value.get("currency") != "CNY"
        or value.get("permit") is not True
    ):
        return None
    try:
        amount = abs(Decimal(str(value.get("value"))))
    except InvalidOperation:
        return None
    if not amount.is_finite() or not Decimal("0.0001") <= amount < 10**14:
        return None
    return money(round_money(amount), "CNY")


def parse_order(line: Line, response: Any) -> CostReference:
    if not isinstance(response, dict) or str(response.get("code")) != "0":
        return CostReference(source="unavailable")
    data = response.get("data") or {}
    orders = data.get("list") or []
    if str(data.get("total")) != "1" or len(orders) != 1 or line.quantity != 1:
        return CostReference()
    order = orders[0]["order"]
    if (
        str(order.get("storeId")) != line.store_id
        or order.get("platformOrderNo") != line.purchase_order_no
        or order.get("referenceNo") != line.platform_order_no
    ):
        return CostReference()
    items = [item for item in orders[0]["itemList"] if item.get("msku") == line.msku]
    if len(items) != 1 or items[0].get("quantity") != 1:
        return CostReference()
    item = items[0]
    if line.sku and item.get("localSku") != line.sku:
        return CostReference()
    t = item.get("transaction") or {}
    p, h = t.get("cgCost"), t.get("headCost")
    purchase, head = _unit(p), _unit(h)
    if not purchase and not head:
        return CostReference()
    label = (
        "领星订单预估"
        if any(isinstance(x, dict) and x.get("source") == 1 for x in (p, h))
        else "领星订单明细"
    )
    return CostReference(
        source="order", basis=f"{label} · PO {line.purchase_order_no}", purchase=purchase, head=head
    )


def order_lookup(line: Line) -> CostReference:
    if not line.purchase_order_no or not line.posted_date or line.quantity != 1:
        return CostReference()
    settings = get_settings()
    if (
        settings.lingxing_dry_run
        or not settings.lingxing_enable_real_calls
        or not settings.lingxing_enable_token_requests
    ):
        return CostReference(source="unavailable")
    payload: dict[str, Any] = dict(
        storeIdList=[line.store_id],
        searchType=5,
        searchMultiValue=[line.purchase_order_no],
        dateType=1,
        startDate=f"{line.posted_date - timedelta(days=28)} 00:00:00",
        endDate=f"{line.posted_date + timedelta(days=1)} 23:59:59",
        pageNum=1,
        pageSize=10,
        sortField="purchaseTime",
    )
    try:
        executor = LingxingBusinessApiExecutor(
            settings, token_provider=get_shared_lingxing_token_manager(settings)
        )
        try:
            client = LingxingOpenApiClient(
                executor=executor, enabled_interface_ids=frozenset({INTERFACE})
            )
            return parse_order(line, client.call(INTERFACE, payload, dry_run=False))
        finally:
            executor.close()
    except (LingxingOpenApiError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return CostReference(source="unavailable")


def lookup(session: Session, line_id: UUID) -> CostReference:
    pair = session.execute(
        service._line_query(service.LineFilters()).where(Line.id == line_id)
    ).one_or_none()
    if not pair:
        raise service.OrderReviewError(404, service.ERR_NOT_FOUND, "订单行已变化，请刷新")
    line, review = pair
    if not eligible(line, review) or month_is_closed(
        session, store_id=line.store_id, bill_month=line.bill_month
    ):
        return CostReference()
    _, active = service._entry_states(session, [line], [review])
    entry = active.get(line.id)
    want_purchase = line.purchase_cny is None and (not entry or entry.purchase_cny is None)
    want_head = line.head_cny is None and (not entry or entry.head_cny is None)
    if not (want_purchase or want_head):
        return CostReference()
    ref = history_lookup(session, line) or order_lookup(line)
    if not want_purchase:
        ref.purchase = None
    if not want_head:
        ref.head = None
    return ref
