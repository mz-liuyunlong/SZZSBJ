"""WFS creation adapter against the real unified Walmart gateway, contracts and write ledger.

Only the per-store cloud transport is replaced by a scripted fake: no network, no credential.
Ported from the 5173 standard version (b3dfc4f4) without the probe / preview cases (C2b,
Rocky 2026-12-08). Store ids and order ids are synthetic.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.api import ApiError
from app.integrations.walmart import gateway as walmart_gateway_routes
from app.integrations.walmart.client import WalmartClient, WalmartResult
from app.integrations.walmart.gateway import (
    GatewayError,
    InMemoryWriteLedger,
    WalmartGateway,
)
from app.integrations.walmart.unified_api import reviewed_registry
from app.modules.pmc_wfs import creation_config
from app.modules.pmc_wfs.walmart_gateway import (
    NotSent,
    ResultUnknown,
    WalmartCreationGateway,
    gtin14,
    inbound_order,
    load_types,
    shipments_from,
    walmart_date,
)

STORE_ID, STORE = "lx-store-1", "HK9901"
TICKET = "PMC-HK9901-20261104-01"  # our order id: same format as the 8088 creations
NOW = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def synthetic_store_route(monkeypatch):
    """HK9901 is a made-up store: give it a route for this module only (documentation-range
    address, no credential), so no test names a real store (#413 review P3-1)."""
    monkeypatch.setitem(walmart_gateway_routes.STORE_ROUTES, STORE, (STORE, "192.0.2.1"))


class ScriptedTransport:
    """Plays the cloud function: returns queued results or raises queued errors."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def execute(self, *, store_code, request, approval_ref, actor=None, write_guard=None):
        self.requests.append(SimpleNamespace(store=store_code, request=request, ref=approval_ref))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def snapshot(**extra):
    order = {
        "id": "o-1",
        "sku": "SKU-1",
        "msku": "MSKU-1",
        "gtin": "123456789012",
        "product_name": "Test product",
        "store_id": STORE_ID,
    }
    return {
        "source_account_ref": "acct",
        "shipment_count": 1,
        "order": order,
        "orders": [order],
        "return_address": {
            "address_line1": "1 Test St",
            "city": "Katy",
            "state_code": "TX",
            "postal_code": "77449",
            "country_code": "US",
        },
        "expected_delivery_at": "2026-11-25T00:00:00+08:00",
        "its": False,
        "approval_ref": "confirm:00000000-0000-4000-8000-000000000001",
        "creation_defaults": {"mixed_boxes": 0},
        "ticket_boxes": 3,
        **extra,
    }


ALLOCATION = {
    "boxes": 3,
    "ranges": [
        {"order_id": "o-1", "units_per_box": 4, "units": 8},
        {"order_id": "o-1", "units_per_box": 4, "units": 4},
    ],
}


def adapter(transport, mode="batch", ledger=None):
    client = WalmartClient(
        reviewed_registry(), allowed_stores=frozenset({STORE}), gateway=transport
    )
    audit = []
    walmart = WalmartGateway(client, audit=audit.append, ledger=ledger or InMemoryWriteLedger())
    gateway = WalmartCreationGateway(
        walmart, mode=mode, store_map={STORE_ID: STORE}, clock=lambda: NOW
    )
    from contextlib import nullcontext

    gateway.write_fence = lambda: nullcontext(lambda: 60.0)
    return gateway, walmart, audit


CREATED = WalmartResult(
    200,
    {
        "status": "OK",
        "payload": [
            {
                "inboundOrderId": TICKET,
                "shipmentId": "SHIP123",
                "shipToAddress": {"fcName": "ATL1", "city": "Atlanta", "stateCode": "GA"},
                "shipmentItems": [{"sku": "MSKU-1", "itemQty": 12, "vendorPackQty": 4}],
            }
        ],
    },
)


# ----- pure mapping ------------------------------------------------------------------


def test_body_passes_reviewed_contract_and_aggregates_sku():
    body = inbound_order(TICKET, snapshot(), ALLOCATION)
    assert body["inboundOrderId"] == TICKET
    assert body["orderItems"] == [
        {
            "productId": "00123456789012",
            "productType": "GTIN",
            "sku": "MSKU-1",
            "itemDesc": "Test product",
            "itemQty": 12,
            "vendorPackQty": 4,
            "innerPackQty": 4,
            "expectedDeliveryDate": "2026-11-24T16:00:00.000Z",
        }
    ]
    assert "inboundServices" not in body
    reviewed_registry().prepare(
        "wfs_inbound_shipment_create", body=body, allow_writes=True
    )  # the cloud side validates the same schema
    its = inbound_order(TICKET, snapshot(its=True), ALLOCATION)
    assert its["inboundServices"] == {"inventoryTransferService": "Y"}


def test_mapping_guards():
    assert gtin14("0-12345-67890-5") == "00012345678905"
    with pytest.raises(NotSent):
        gtin14(None)
    mixed = {
        **ALLOCATION,
        "ranges": [*ALLOCATION["ranges"], {"order_id": "o-1", "units_per_box": 6, "units": 6}],
    }
    with pytest.raises(NotSent) as err:
        inbound_order(TICKET, snapshot(), mixed)
    assert err.value.code == "WFS_PACK_QTY_MIXED"
    assert walmart_date("2026-11-30T00:00:00Z") == "2026-11-30T00:00:00.000Z"
    assert load_types(10, 0) == [{"loadType": "SINGLE SKU", "count": "10"}]
    assert load_types(10, 3) == [
        {"loadType": "SINGLE SKU", "count": "7"},
        {"loadType": "MIXED SKUS", "count": "3"},
    ]


def test_response_parsing():
    shipments = shipments_from(CREATED.data, TICKET)
    assert shipments == [
        {
            "shipment_id": "SHIP123",
            "fc": "ATL1",
            "ship_to": {"city": "Atlanta", "stateCode": "GA"},
            "status": None,
            "cartons": 3,
        }
    ]
    with pytest.raises(ResultUnknown):
        shipments_from({"payload": [{"inboundOrderId": "other", "shipmentId": "X1"}]}, TICKET)


def test_create_sends_once_with_business_key_and_approval():
    transport = ScriptedTransport(CREATED)
    gateway, walmart, audit = adapter(transport)
    assert gateway.create(TICKET, snapshot(), ALLOCATION)[0]["shipment_id"] == "SHIP123"
    sent = transport.requests[0]
    assert sent.store == STORE and sent.ref == "confirm:00000000-0000-4000-8000-000000000001"
    assert sent.request.path == "/v3/fulfillment/inbound-shipments"
    assert walmart.ledger.status(f"create:{TICKET}") == "ok"
    # Same ticket again: the ledger refuses before anything is sent -> read back instead.
    with pytest.raises(ResultUnknown) as err:
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert err.value.code == "WFS_RESULT_UNKNOWN"
    assert len(transport.requests) == 1
    assert [r.outcome for r in audit].count("attempt") == 1


def test_unverified_400_does_not_allow_retry():
    rejected = WalmartResult(
        400, None, provider_error={"errors": [{"description": "Invalid postal code"}]}
    )
    transport = ScriptedTransport(rejected, CREATED)
    gateway, walmart, _ = adapter(transport)
    for _ in range(2):
        with pytest.raises(ResultUnknown):
            gateway.create(TICKET, snapshot(), ALLOCATION)
    assert len(transport.requests) == 1


def test_timeout_is_unknown_and_blocks_a_second_post_until_read_back():
    transport = ScriptedTransport(TimeoutError("socket"), WalmartResult(200, {"payload": []}))
    gateway, walmart, _ = adapter(transport)
    with pytest.raises(ResultUnknown):
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert walmart.ledger.status(f"create:{TICKET}") == "unknown"
    with pytest.raises(ResultUnknown) as err:
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert err.value.code == "WFS_RESULT_UNKNOWN"
    assert len(transport.requests) == 1  # never posted twice
    assert gateway.reconcile(TICKET, snapshot()) is None
    query = transport.requests[1].request.query
    assert query["inboundOrderId"] == TICKET and query["toCreateDate"] > query["fromCreateDate"]
    assert walmart.ledger.status(f"create:{TICKET}") == "unknown"


def test_server_error_is_unknown_and_not_retried():
    transport = ScriptedTransport(WalmartResult(503, None))
    gateway, walmart, _ = adapter(transport)
    with pytest.raises(ResultUnknown):
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert walmart.ledger.status(f"create:{TICKET}") == "unknown"


def test_refusal_before_sending_is_not_sent():
    class Refuse:
        ledger = InMemoryWriteLedger()

        def call(self, *a, **k):
            raise GatewayError("WALMART_STORE_NOT_AUTHORIZED")

    gateway = WalmartCreationGateway(Refuse(), mode="batch", store_map={STORE_ID: STORE})
    with pytest.raises(ApiError) as err:
        gateway.create(TICKET, snapshot(), ALLOCATION)
    assert err.value.code == "WFS_GATEWAY_UNAVAILABLE"


def test_rollout_modes_and_store_mapping(monkeypatch):
    off, *_ = adapter(ScriptedTransport(), mode="off")
    with pytest.raises(ApiError) as err:
        off.validate(snapshot())
    assert err.value.code == "WFS_WRITE_PAUSED" and not off.enabled
    single, *_ = adapter(ScriptedTransport(), mode="single")
    single.validate(snapshot())
    with pytest.raises(ApiError) as err:
        single.validate(snapshot(shipment_count=2))
    assert err.value.code == "WFS_SINGLE_MODE_ONE_SHIPMENT"
    batch, *_ = adapter(ScriptedTransport(), mode="batch")
    batch.validate(snapshot(shipment_count=5))
    with pytest.raises(ApiError) as err:
        batch.validate(snapshot(order={**snapshot()["order"], "store_id": "unknown"}))
    assert err.value.code == "WFS_STORE_NOT_MAPPED"
    monkeypatch.setenv("WFS_CREATION_MODE", "BATCH")
    assert creation_config.creation_mode() == "batch"
    for value in ("probe", "everything", ""):
        monkeypatch.setenv("WFS_CREATION_MODE", value)
        assert creation_config.creation_mode() == "off"  # no probe mode on main


def test_read_back_404_is_not_absence():
    for status in (204,):
        gateway, *_ = adapter(ScriptedTransport(WalmartResult(status, None)))
        assert gateway.reconcile(TICKET, snapshot()) is None
    gateway, *_ = adapter(ScriptedTransport(WalmartResult(404, None)))
    with pytest.raises(ResultUnknown):
        gateway.reconcile(TICKET, snapshot())
    assert gateway.store_code(snapshot()) == STORE


def test_label_uses_carton_count_and_mixed_boxes():
    pdf = WalmartResult(200, None, content_type="application/pdf", pdf=b"%PDF-1.4 x")
    transport = ScriptedTransport(pdf)
    gateway, *_ = adapter(transport)
    snap = snapshot(creation_defaults={"mixed_boxes": 1})
    assert gateway.label("SHIP123", snap, cartons=3) == b"%PDF-1.4 x"
    assert transport.requests[0].request.body["loadTypes"] == [
        {"loadType": "SINGLE SKU", "count": "2"},
        {"loadType": "MIXED SKUS", "count": "1"},
    ]


def test_legacy_mode_never_builds_gateway(monkeypatch):
    from app.integrations.walmart.gateway import PUBLIC_EXECUTION_MODE_ENV
    from app.modules.pmc_wfs.gateway import DisabledGateway, get_creation_gateway

    monkeypatch.setenv(PUBLIC_EXECUTION_MODE_ENV, "legacy")
    assert isinstance(get_creation_gateway(), DisabledGateway)


def test_full_pagination_or_no_result():
    def page(sid):
        return WalmartResult(
            200,
            {
                "total": 2,
                "payload": [{"inboundOrderId": TICKET, "shipmentId": sid, "status": "OPEN"}],
            },
        )

    transport = ScriptedTransport(page("S1"), page("S2"))
    gw, *_ = adapter(transport, mode="off")
    rows = gw.reconcile(TICKET, snapshot())
    assert [r["shipment_id"] for r in rows] == ["S1", "S2"]
    assert rows[1]["status"] == "OPEN"
    assert transport.requests[1].request.query["offset"] in ("1", 1)
    for bad in (
        page("S1"),
        WalmartResult(204, None),
        WalmartResult(200, {"payload": [{"shipmentId": "S2"}]}),
    ):
        gw, *_ = adapter(ScriptedTransport(page("S1"), bad))
        with pytest.raises(ResultUnknown):
            gw.reconcile(TICKET, snapshot())


@pytest.mark.parametrize("status", [202, 429, 503])
def test_ambiguous_response_cannot_repost(status):
    transport = ScriptedTransport(WalmartResult(status, CREATED.data), CREATED)
    gw, *_ = adapter(transport)
    for _ in range(2):
        with pytest.raises(ResultUnknown):
            gw.create(TICKET, snapshot(), ALLOCATION)
    assert len(transport.requests) == 1


def test_protected_factory_and_pause_matrix(monkeypatch):
    from unittest.mock import MagicMock

    from app.db import session
    from app.integrations.walmart import gateway as public
    from app.modules.pmc_wfs.gateway import get_creation_gateway
    from app.modules.walmart_scf import persistence

    factory = MagicMock()
    factory.return_value.__enter__.return_value.scalars.return_value = ["acct"]
    walmart = MagicMock()
    walmart.delegated_stores = {STORE}
    build = MagicMock(return_value=walmart)
    monkeypatch.setattr(session, "get_session_factory", lambda: factory)
    monkeypatch.setattr(persistence, "build_production_gateway", build)
    monkeypatch.setattr(public, "reviewed_store_id_map", lambda: {STORE_ID: STORE})
    monkeypatch.setenv(public.PUBLIC_EXECUTION_MODE_ENV, "protected-shared-coexist")
    monkeypatch.setenv("WFS_CREATION_MODE", "off")
    monkeypatch.setenv("WFS_V3_EXCLUSIVE", "1")
    monkeypatch.setenv("WFS_V3_LABELS", "1")
    gw = get_creation_gateway()
    build.assert_called_once_with(factory)
    assert gw.check(snapshot(), "labels") == STORE
    with pytest.raises(ApiError):
        gw.validate(snapshot())
    monkeypatch.setenv("WFS_V3_EXCLUSIVE", "0")
    with pytest.raises(ApiError):
        gw.check(snapshot(), "labels")
    assert gw.check(snapshot(), "reconcile") == STORE
    actor = walmart.authorize.call_args.kwargs["actor"]
    assert actor.store_codes == {STORE} and actor.operations == {"inbound_shipments"}
    factory.return_value.__enter__.return_value.scalars.return_value = ["acct", "other"]
    with pytest.raises(ApiError) as exc:
        gw.check(snapshot(), "reconcile")
    assert exc.value.code == "WFS_STORE_MAPPING_AMBIGUOUS"
    walmart.call.assert_not_called()
