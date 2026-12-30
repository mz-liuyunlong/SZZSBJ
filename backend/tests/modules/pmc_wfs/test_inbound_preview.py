from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.core.api import ApiError
from app.modules.pmc_wfs import shipping_addresses as addresses
from app.modules.pmc_wfs.creation_models import WfsBoxHold, WfsCreation, WfsCreationTicket
from app.modules.pmc_wfs.creation_schemas import AllocationCommand
from app.modules.pmc_wfs.inbound_preview import PreviewCommand, estimate, parse
from tests.modules.pmc_domestic.test_packing_fee import seed
from tests.modules.pmc_wfs import test_creation_walmart as w
from tests.modules.pmc_wfs.test_creation_flow import _service, engine, factory  # noqa: F401


def response(ident, sku="MSKU-1", gtin="00123456789012"):
    def node(code, n, fee=None):
        return dict(
            shipNode=code,
            shipToAddress={"fcName": code, "city": "Test City"},
            shipmentItems=[
                dict(
                    vendorSku=sku,
                    productId=gtin,
                    itemQty=n,
                    netTransferCharge=fee,
                    currencyUnit="USD",
                )
            ],
        )

    return dict(
        status="OK",
        payload=[
            dict(
                inboundOrderId=ident,
                previews=[
                    dict(previewType="selfMirroring", preview=[node("A", 3), node("B", 1)]),
                    dict(previewType="inbound", preview=[node("C", 4, "2.50")]),
                ],
            )
        ],
    )


def test_two_plans_and_partial():
    order = dict(
        inboundOrderId="PV", orderItems=[dict(sku="MSKU-1", productId="00123456789012", itemQty=4)]
    )
    data = response("PV")
    data["payload"][0]["previews"][0]["preview"][0].update(isSortable=False, isNonSortable=True)
    result = parse(data, order, 1)
    assert [d.fc for d in result.ordinary.destinations] == ["A", "B"]
    assert result.ordinary.destinations[0].destination_info.kind == "bulky"
    assert result.ordinary.destinations[1].destination_info.kind == "unknown"
    assert result.ordinary.destinations[0].fee is None
    assert str(result.its.destinations[0].fee.amount) == "2.50"
    assert result.its.total_fee == result.its.destinations[0].fee
    assert result.ordinary.total_fee is None
    data["payload"][0]["previews"].pop()
    assert parse(data, order, 1).its.status == "unavailable"
    for invalid in (response("stale"), response("PV", "other"), response("PV", gtin="bad"), {}):
        with pytest.raises(ApiError):
            parse(invalid, order, 1)
    data["payload"][0]["previews"][0]["preview"][0]["shipmentItems"][0]["itemQty"] = 5
    with pytest.raises(ApiError):
        parse(data, order, 1)


def test_preview_one_ticket_no_mutations(factory, monkeypatch):  # noqa: F811
    monkeypatch.setitem(w.walmart_gateway_routes.STORE_ROUTES, w.STORE, (w.STORE, "192.0.2.1"))
    key = uuid4()
    transport = w.ScriptedTransport(
        w.WalmartResult(200, response("PMC-PV-" + key.hex, "TEST-MSKU", "00000000000001"))
    )
    audit = []
    walmart = w.WalmartGateway(
        w.WalmartClient(
            w.reviewed_registry(), allowed_stores=frozenset({w.STORE}), gateway=transport
        ),
        ledger=w.InMemoryWriteLedger(),
        audit=audit.append,
        protected_non_get=True,
        delegated_stores=frozenset({w.STORE}),
    )
    gateway = w.WalmartCreationGateway(
        walmart, store_map={"fixture-store": w.STORE}, factory=factory
    )
    with factory() as db:
        account, o, box, _ = seed(db)
        db.add(
            addresses.Store(
                source_account_ref=account,
                platform_code_raw="10008",
                store_id=o.store_id,
                synced_at=datetime.now(UTC),
            )
        )
        dispatched = []
        svc = _service(db, account, gateway, dispatched)
        address = addresses.add(
            svc.reader,
            addresses.NewAddress(
                source_account_ref=account,
                store_id=o.store_id,
                address_line1="1 Test St",
                address_line2="Unit B",
                city="Boston",
                state_code="MA",
                postal_code="02111",
            ),
            "user",
            "test",
        )
        allocation = AllocationCommand(
            order_id=o.id,
            expected_version=o.version,
            expected_box_version=box.version,
            shipping_boxes=2,
            shipment_count=2,
            shipment_boxes=[1, 1],
            selected_boxes=2,
        )
        cmd = PreviewCommand(
            **allocation.model_dump(),
            source_account_ref=account,
            preview_hash=svc.preview(allocation).preview_hash,
            ticket_number=1,
            idempotency_key=key,
            expected_delivery_at=datetime.now(UTC),
            address_id=address.address_id,
            return_address=address.address,
        )
        with pytest.raises(ApiError, match="WFS_TEST_ORDER"):
            estimate(svc, cmd, "user")
        o.business_test = False
        db.commit()
        for change in (
            dict(address_id=uuid4()),
            dict(source_account_ref="wrong"),
            dict(preview_hash="0" * 64),
        ):
            with pytest.raises(ApiError):
                estimate(svc, cmd.model_copy(update=change), "user")
        assert not transport.requests
        from types import SimpleNamespace

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.core.api import api_error_handler
        from app.core.auth import require_principal
        from app.modules.pmc_wfs import pending_router as router

        app = FastAPI()
        app.include_router(router.router)
        app.add_exception_handler(ApiError, api_error_handler)
        viewer = SimpleNamespace(
            user_id="user", permissions={router.VIEW_PERMISSION}, is_super_admin=False
        )
        app.dependency_overrides[require_principal] = lambda: viewer
        app.dependency_overrides[router.creation_service] = lambda: svc
        url = "/api/pmc/wfs/pending-packing/inbound-preview"
        payload = cmd.model_dump(mode="json")
        with TestClient(app) as client:
            assert client.post(url, json=payload).status_code == 403
            viewer.permissions.add(router.ACTION + "preview")
            assert client.post(url, json={**payload, "ticket_number": 3}).status_code == 422
            assert client.post(url, json={**payload, "operation": "create"}).status_code == 422
            assert not transport.requests
            answer = client.post(url, json=payload)
            assert answer.status_code == 200, answer.text
            result = answer.json()
            assert result["success"] and result["request_id"]
            assert result["data"]["units"] == 4 and result["data"]["its"]["status"] == "available"
            assert client.post(url, json=payload).status_code != 200
        assert len(transport.requests) == 1 and audit
        request = transport.requests[0].request
        item = request.body["payload"]["orderItems"][0]
        assert (item["vendorPackQty"], item["innerPackQty"]) == (1, 4)
        assert request.path == "/v3/fulfillment/inbound-preview"
        assert request.body["payload"]["returnAddress"]["addressLine2"] == "Unit B"
        assert "inboundServices" not in request.body["payload"]
        assert not dispatched
        for table in (WfsCreation, WfsCreationTicket, WfsBoxHold):
            assert db.scalar(select(func.count()).select_from(table)) == 0


def test_preview_receipt_does_not_create_or_retry():
    from unittest.mock import Mock

    from app.integrations.walmart.gateway import GatewayError

    api = Mock(delegated_stores={w.STORE})
    api.call.side_effect = GatewayError("WALMART_WRITE_VERIFICATION_REQUIRED")
    gateway = w.WalmartCreationGateway(api, store_map={w.STORE_ID: w.STORE})
    with pytest.raises(ApiError, match="WFS_PREVIEW_RECEIPT_ONLY"):
        gateway.preview_destinations(w.snapshot(), {"inboundOrderId": "TEST"}, "operator")
    api.call.assert_called_once()
    assert api.call.call_args.args[1] == "wfs_inbound_preview"


@pytest.mark.usefixtures("pmc_creation_test_settings")
def test_production_uses_normal_creation_permissions(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.modules.pmc_wfs import pending_router as router

    actor = SimpleNamespace(user_id="operator")
    service = Mock()
    snapshot = {"order": {"store_id": "A"}, "source_account_ref": "scope"}
    allowed = {router.ACTION + "create"}
    monkeypatch.setattr(router, "has_permission", lambda _, key: key in allowed)
    monkeypatch.setattr(router, "_response", lambda _, data, *_args: data)
    monkeypatch.setattr(router, "success_response", lambda _, **kw: kw["data"])
    preview = Mock()
    monkeypatch.setattr(router, "estimate", preview)

    assert router.capabilities(service, actor, snapshot)["create"]["enabled"]
    service.gateway.validate.assert_called_once_with(snapshot)
    service.task_check.assert_called_once_with(service.s, "scope")
    body = SimpleNamespace(shipment_count=1)
    assert router.inbound_preview(None, body, service, actor) is preview.return_value
    preview.assert_called_once_with(service, body, "operator")
    service.confirm.assert_not_called()
    assert router.confirm(None, body, service, actor, None) is service.confirm.return_value
    service.confirm.assert_called_once_with(body, "operator")
    with pytest.raises(ApiError) as denied:
        router.confirm(None, SimpleNamespace(shipment_count=2), service, actor, None)
    assert denied.value.code == "FORBIDDEN" and service.confirm.call_count == 1
    retry = SimpleNamespace(action="retry")
    ident = uuid4()
    with pytest.raises(ApiError) as denied:
        router.recover(None, ident, retry, service, actor, None)
    assert denied.value.code == "FORBIDDEN"
    service.recover.assert_not_called()
    allowed.add(router.ACTION + "retry")
    router.recover(None, ident, retry, service, actor, None)
    service.recover.assert_called_once_with(ident, "operator", "retry")
    allowed.clear()
    assert not router.capabilities(service, actor, snapshot)["create"]["enabled"]


def test_warehouse_classification_does_not_infer_from_suffix():
    from app.modules.pmc_wfs.destination_rules import classify

    assert classify(" lax2t ").status == "normal"
    assert classify(None).status == classify(" ").status == "pending"
    assert classify(" lax2t ").kind == "transfer"
    for code, kind in [
        ("IND2T", "transfer"),
        ("ORD1s", "standard"),
        ("lax2n", "bulky"),
        ("PHL4", "hybrid"),
        ("KY1R", "returns"),
    ]:
        assert classify(code).status == "exception"
        assert classify(code).kind == kind
    for code in ["PHL4N", "NEW", "NEW1S", "NEW1N"]:
        assert classify(code).status == "exception"
        assert classify(code).kind == "unknown"
    for flag in (True, False, "false", 0, None):
        assert classify("X", dict(isSortable=flag, isNonSortable=flag)).kind == "unknown"
    assert classify("X", dict(isSortable=True, isNonSortable=False)).kind == "standard"
    assert classify("X", dict(isNonSortable=True)).kind == "unknown"
