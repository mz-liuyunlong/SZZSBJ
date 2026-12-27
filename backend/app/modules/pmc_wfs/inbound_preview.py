"""Walmart routing estimates. Never reserve cartons or dispatch a creation job."""

from collections import Counter
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.core.api import ApiError
from app.modules.pmc_domestic.packing_service import conflict
from app.modules.pmc_wfs.creation_schemas import AllocationCommand
from app.modules.pmc_wfs.shipping_addresses import Address, verify_selection
from app.modules.pmc_wfs.walmart_gateway import NotSent, inbound_order


class PreviewCommand(AllocationCommand):
    source_account_ref: str = Field(min_length=1, max_length=128)
    preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    ticket_number: int = Field(strict=True, ge=1)
    address_id: UUID
    return_address: Address
    expected_delivery_at: AwareDatetime
    idempotency_key: UUID

    @model_validator(mode="after")
    def check_ticket(self):
        if self.ticket_number > self.shipment_count:
            raise ValueError("Unknown ticket")
        return self


class Charge(BaseModel):
    currency_code: str = Field(pattern=r"^[A-Z]{3}$")
    amount: Decimal = Field(allow_inf_nan=False, max_digits=18, decimal_places=4, ge=0)


class Product(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    gtin: str
    units: int = Field(strict=True, ge=1, le=1000000)
    fee: Charge | None


class Destination(BaseModel):
    node: str = Field(min_length=1, max_length=64)
    fc: str = Field(min_length=1, max_length=100)
    address: str
    items: list[Product] = Field(min_length=1)
    fee: Charge | None


class Option(BaseModel):
    status: Literal["available", "unavailable"]
    destinations: list[Destination]
    total_fee: Charge | None


class PreviewResult(BaseModel):
    ticket_number: int
    units: int
    ordinary: Option
    its: Option


def charge(record, field):
    value = record.get(field)
    if value is None or not record.get("currencyUnit"):
        return None
    return Charge(currency_code=record["currencyUnit"], amount=value)


def destination(row):
    a = row["shipToAddress"]
    address = ", ".join(
        a[k]
        for k in ("addressLine1", "addressLine2", "city", "stateCode", "postalCode", "countryCode")
        if a.get(k)
    )
    items = [
        Product(
            sku=i["vendorSku"],
            gtin=i["productId"],
            units=i["itemQty"],
            fee=charge(i, "netTransferCharge"),
        )
        for i in row["shipmentItems"]
    ]
    total = charge(row, "totalNetTransferCharge")
    fees = [i.fee for i in items if i.fee is not None]
    if total is None and len(fees) == len(items) and len({f.currency_code for f in fees}) == 1:
        total = Charge(currency_code=fees[0].currency_code, amount=sum(f.amount for f in fees))
    return Destination(
        node=row["shipNode"], fc=a["fcName"], address=address, items=items, fee=total
    )


def parse(data, order, number):
    try:
        if data["status"] != "OK" or len(data["payload"]) != 1:
            raise ValueError
        record = data["payload"][0]
        if record["inboundOrderId"] != order["inboundOrderId"]:
            raise ValueError
        expected = {
            (item["sku"], item["productId"]): item["itemQty"] for item in order["orderItems"]
        }
        plans = {}
        for plan in record["previews"]:
            kind = plan["previewType"]
            if kind not in ("inbound", "selfMirroring"):
                continue
            if kind in plans:
                raise ValueError
            destinations = [destination(row) for row in plan["preview"]]
            actual = Counter()
            for d in destinations:
                for item in d.items:
                    actual[item.sku, item.gtin] += item.units
            if destinations and actual != expected:
                raise ValueError
            plans[kind] = destinations
        if not plans:
            raise ValueError

        def option(key):
            rows = plans.get(key, [])
            fees = [d.fee for d in rows if d.fee is not None]
            total = None
            if len(fees) == len(rows) and len({f.currency_code for f in fees}) == 1:
                total = Charge(
                    currency_code=fees[0].currency_code, amount=sum(f.amount for f in fees)
                )
            return Option(
                status="available" if rows else "unavailable", destinations=rows, total_fee=total
            )

        return PreviewResult(
            ticket_number=number,
            units=sum(expected.values()),
            ordinary=option("selfMirroring"),
            its=option("inbound"),
        )
    except (
        TypeError,
        KeyError,
        ValueError,
        IndexError,
        AttributeError,
        ArithmeticError,
    ):
        raise ApiError(code="WFS_PREVIEW_INVALID_RESPONSE", status_code=502) from None


def set_preview_cartons(order, expected_boxes):
    """Count cases separately from units per case for each aggregated SKU."""
    total = 0
    for item in order["orderItems"]:
        units, pack = item["itemQty"], item["innerPackQty"]
        if pack <= 0 or units <= 0 or units % pack:
            conflict("WFS_PACK_QTY_MIXED")
        item["vendorPackQty"] = units // pack
        total += item["vendorPackQty"]
    if total != expected_boxes:
        conflict("ALLOCATION_PREVIEW_CHANGED")


def estimate(service, cmd, uid):
    allocation = service.preview(cmd)
    if allocation.preview_hash != cmd.preview_hash:
        conflict("ALLOCATION_PREVIEW_CHANGED")
    ticket = allocation.tickets[cmd.ticket_number - 1]
    orders = [service._order_snapshot(s.order_id) for s in allocation.selections]
    sid = orders[0]["store_id"]
    if not sid or any(
        o["source_account_ref"] != cmd.source_account_ref or o["store_id"] != sid for o in orders
    ):
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    if any(o["is_test"] for o in orders):
        raise ApiError(code="WFS_TEST_ORDER", status_code=409)
    verify_selection(service.reader, sid, cmd)
    snapshot = dict(
        source_account_ref=cmd.source_account_ref,
        order=orders[0],
        orders=orders,
        return_address=cmd.return_address.model_dump(),
        expected_delivery_at=cmd.expected_delivery_at.isoformat(),
    )
    try:
        order = inbound_order(
            "PMC-PV-" + cmd.idempotency_key.hex, snapshot, ticket.model_dump(mode="json")
        )
    except NotSent as exc:
        raise ApiError(code=exc.code, status_code=422) from None
    if len(
        {
            (o.get("msku") or o["sku"], o.get("gtin"))
            for o in orders
            if any(r.order_id == UUID(o["id"]) for r in ticket.ranges)
        }
    ) != len(order["orderItems"]):
        conflict("SKU_IDENTITY_CONFLICT")
    if len(order["orderItems"]) > 20:
        raise ApiError(code="WFS_PREVIEW_ITEM_LIMIT", status_code=422)
    set_preview_cartons(order, ticket.boxes)
    data = service.gateway.preview_destinations(snapshot, order, uid)
    return parse(data, order, cmd.ticket_number)
