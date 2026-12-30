from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.modules.pmc_wfs import creation_worker as worker
from app.modules.pmc_wfs.creation_models import WfsCreation, WfsCreationTicket
from app.modules.pmc_wfs.creation_service import binding, delivery_state, eligible
from app.modules.pmc_wfs.creation_worker import validate_pdf
from app.modules.pmc_wfs.walmart_gateway import ResultUnknown, shipments_from

pytestmark = pytest.mark.usefixtures("pmc_creation_test_settings")


def test_old_failure_is_not_proof():
    assert delivery_state(NS(state="FAILED", result={})) == "UNRESOLVED"


def test_missing_order_is_never_a_match():
    with pytest.raises(ResultUnknown):
        shipments_from([{"shipmentId": "ABC"}], "ORDER")


def test_pdf_header_is_not_a_label():
    with pytest.raises(ValueError):
        validate_pdf(b"%PDF-fake", "SHIP", 1)


def label_bytes(sid, ordinals):
    writer = PdfWriter()
    for ordinal in ordinals:
        page = writer.add_blank_page(width=288, height=432)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(
            f"BT /F1 12 Tf 20 200 Td ({sid} Box {ordinal} of {len(ordinals)}) Tj ET".encode()
        )
        page[NameObject("/Contents")] = writer._add_object(stream)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def test_pdf_identity_and_coverage():
    validate_pdf(label_bytes("A1", [2, 1]), "A1", 2)
    for pdf in (
        label_bytes("A12", [1, 2]),
        label_bytes("A1", [1, 1]),
        label_bytes("A1", [1]),
        b"%PDF-" + bytes(6 * 1024 * 1024) + b"%%EOF",
    ):
        with pytest.raises(ValueError):
            validate_pdf(pdf, "A1", 2)


@pytest.fixture
def scenario():
    # In-memory identity map. Lock ordering and database durability need PostgreSQL.
    key = uuid4()
    op = NS(
        id=uuid4(),
        snapshot={
            "execution_version": 3,
            "gateway_store": "ZZ01",
            "order": {"store_id": "1"},
            "creation_defaults": {},
            "source_account_ref": "acct",
            "shipment_count": 1,
            "confirmation": {
                "approval_ref": f"confirm:{key}",
                "by": "u",
                "at": datetime.now(UTC).isoformat(),
            },
        },
        source_account_ref="acct",
        store_id="1",
        request_hash="hash",
        idempotency_key=key,
    )
    hold = NS(order_id=uuid4(), box_line_id=uuid4(), box_version=1, box_ordinal=1)
    t = NS(
        id=uuid4(),
        operation_id=op.id,
        number=1,
        state="QUEUED",
        inbound_order_id=None,
        allocation={
            "boxes": 1,
            "ranges": [
                {
                    "order_id": str(hold.order_id),
                    "line_id": str(hold.box_line_id),
                    "box_version": 1,
                    "start": 1,
                    "end": 1,
                }
            ],
        },
    )
    t.result = {"binding": binding(op, t), "dispatch": "initial"}
    session = MagicMock()
    session.__enter__.return_value = session
    session.get.side_effect = lambda model, *a, **kw: {WfsCreation: op, WfsCreationTicket: t}[model]
    session.scalar.return_value = t
    session.scalars.side_effect = lambda stmt: [hold] if "ops_wfs_box_holds" in str(stmt) else []
    gateway = MagicMock()
    gateway.factory = None
    gateway.unused.return_value = True
    gateway.reconcile.return_value = None
    gateway.create.side_effect = ResultUnknown()

    def run(action):
        return worker.execute_ticket(lambda: session, gateway, op.id, t.id, action)

    return op, t, session, gateway, run


def test_ten_empty_and_late_recovery(scenario):
    op, t, session, g, run = scenario
    run("reconcile")
    run("labels")
    g.create.assert_not_called()
    run("execute")
    order = t.inbound_order_id
    run("execute")
    g.reconcile.side_effect = TimeoutError()
    t.result["polling"]["next_at"] = None
    run("poll")
    assert t.result["polling"]["count"] == 0
    g.reconcile.side_effect = None
    for _ in range(10):
        t.result["polling"]["next_at"] = None
        run("poll")
    assert t.state == "UNKNOWN" and delivery_state(t) == "UNRESOLVED"
    assert eligible(op, [t], g) == set()
    session.execute.assert_not_called()
    g.resolve.assert_not_called()
    g.reconcile.return_value = [{"shipment_id": "A1", "cartons": 1, "fc": "X", "status": "OPEN"}]
    run("reconcile")
    assert t.state == "SUCCEEDED" and t.inbound_order_id == order
    g.label.assert_not_called()
    g.label.return_value = label_bytes("A1", [1])
    run("labels")
    run("labels")
    run("retry")
    assert t.result["labels"]["A1"]["state"] == "READY"
    g.label.assert_called_once()
    g.create.assert_called_once()


def test_batch_retry_requires_whole_batch_and_matching_evidence(scenario):
    op, t, session, g, run = scenario
    op.snapshot["shipment_count"] = 2
    t.result["binding"] = binding(op, t)
    g.validate.side_effect = ValueError()
    run("execute")
    assert delivery_state(t) == "NOT_SENT_PROVEN"
    other = NS(**{**vars(t), "id": uuid4(), "number": 2, "state": "UNKNOWN", "result": {}})
    other.result["binding"] = binding(op, other)
    assert not eligible(op, [t, other], g)
    other.state = "SUCCEEDED"
    other.inbound_order_id = "second"
    other.result["binding"] = binding(op, other)
    other.result.update(delivery_state="ACCEPTED", shipments={"A": {}})
    assert eligible(op, [t, other], g) == {t.id}
    g.unused.return_value = False
    assert not eligible(op, [t, other], g)
    g.unused.return_value = True
    t.allocation["boxes"] = 2
    assert not eligible(op, [t, other], g)


def test_legacy_and_order_collision_do_not_send(scenario):
    op, t, session, g, run = scenario
    op.snapshot.pop("execution_version")
    run("execute")
    assert t.state == "QUEUED"
    op.snapshot["execution_version"] = 3
    g.reconcile.return_value = [{"shipment_id": "other"}]
    run("execute")
    assert t.state == "UNKNOWN"
    g.create.assert_not_called()
    session.execute.assert_not_called()


def test_openapi_contract():
    from fastapi import FastAPI

    from app.modules.pmc_wfs.pending_router import router

    app = FastAPI()
    app.include_router(router)
    schema = app.openapi()
    models = schema["components"]["schemas"]
    assert {"delivery_state", "retry_allowed", "retry_block_code"} <= models["TicketRead"][
        "properties"
    ].keys()
    ref = models["TicketRead"]["properties"]["shipments"]["items"]["$ref"].split("/")[-1]
    assert "platform_status" in models[ref]["properties"]
    assert len(schema["paths"]) == 14
    ticket = "/api/pmc/wfs/pending-packing/creation-operations/{ident}/tickets/{ticket_id}"
    assert set(schema["paths"][ticket + "/refresh"]) == {"post"}
    assert set(schema["paths"][ticket + "/cancel"]) == {"post"}
    assert set(models["CancelCommand"]["required"]) == {
        "inbound_order_id",
        "shipment_ids",
        "reason",
        "confirmed",
    }
    assert set(schema["paths"]["/api/pmc/wfs/pending-packing/label-batch"]) == {"post"}
    assert set(models["LabelBatch"]["properties"]) == {"action", "items"}
    assert set(schema["paths"]["/api/pmc/wfs/pending-packing/inbound-preview"]) == {"post"}
    assert set(schema["paths"]["/api/pmc/wfs/pending-packing/shipping-addresses"]) == {
        "get",
        "post",
    }
    assert set(models["RecoverAction"]["properties"]) == {"action"}


def test_retry_permission_is_independent_and_old_body_cannot_select_tickets(monkeypatch):
    from pydantic import ValidationError

    from app.core.api import ApiError
    from app.modules.pmc_wfs import pending_router as router
    from app.modules.pmc_wfs.creation_schemas import RecoverAction

    actor = NS(user_id="admin", is_super_admin=False, permissions={router.ACTION + "retry"})
    service = MagicMock()
    monkeypatch.setattr(router, "_response", lambda req, data, *args: data)
    action = RecoverAction(action="retry")
    ident = uuid4()
    router.recover(None, ident, action, service, actor, None)
    service.recover.assert_called_once_with(ident, "admin", "retry")
    with pytest.raises(ValidationError):
        RecoverAction(action="retry", tickets=[1])
    actor.permissions = {router.ACTION + "create", router.ACTION + "batch"}
    with pytest.raises(ApiError) as exc:
        router.recover(None, ident, action, service, actor, None)
    assert exc.value.status_code == 403


def test_capabilities_require_action_identity_and_technical_checks():
    from app.core.api import ApiError
    from app.modules.pmc_wfs import pending_router as router

    actor = NS(is_super_admin=True, permissions=set())
    service = MagicMock()
    service.gateway.validate.side_effect = ApiError(code="WFS_WRITE_PAUSED", status_code=503)
    context = {"order": {"store_id": "01"}, "source_account_ref": "acct"}
    caps = router.capabilities(service, actor, context)
    assert caps == {
        "create": {"enabled": False, "reason_code": "WFS_WRITE_PAUSED"},
        "reconcile": {"enabled": True, "reason_code": None},
        "labels": {"enabled": True, "reason_code": None},
    }
    assert not any(c["enabled"] for c in router.capabilities(service, actor, {}).values())
    actor.is_super_admin = False
    actor.permissions = {router.ACTION + "reconcile"}
    caps = router.capabilities(service, actor, context)
    assert caps["labels"]["reason_code"] == "FORBIDDEN" and caps["reconcile"]["enabled"]


def test_multi_shipment_missing_count_never_guesses(scenario):
    _, t, _, g, run = scenario
    g.create.side_effect = None
    g.create.return_value = [
        {"shipment_id": "S1", "fc": "X", "cartons": 1},
        {"shipment_id": "S2", "fc": "Y", "cartons": None},
    ]
    run("execute")
    run("labels")
    assert t.state == "SUCCEEDED"
    g.create.assert_called_once()
    g.label.assert_not_called()
    assert all(v["state"] == "FAILED" for v in t.result["labels"].values())


def test_replayed_manual_read_cannot_launch_queue():
    from app.modules.pmc_wfs.creation_task import due_actions

    tickets = [
        NS(state="QUEUED", result={}),
        NS(state="UNKNOWN", result={"requested": "reconcile"}),
    ]
    assert due_actions(tickets, datetime.now(UTC)) == ["reconcile"]


def test_precheck_ambiguous_result_keeps_holds(scenario):
    _, t, session, g, run = scenario
    g.reconcile.side_effect = ResultUnknown()
    run("execute")
    assert t.state == "UNKNOWN"
    session.execute.assert_not_called()
    g.create.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "state", "error_code"),
    [
        ("paused", "PENDING", None),
        ("unavailable", "FAILED", "WFS_LABEL_UNAVAILABLE"),
        ("transport", "FAILED", "WFS_LABEL_UNAVAILABLE"),
        ("invalid", "FAILED", "WFS_LABEL_INVALID"),
    ],
)
def test_b06_label_outcomes_and_recovery(scenario, failure, state, error_code):
    from app.core.api import ApiError

    _, ticket, _, gateway, run = scenario
    gateway.create.side_effect = None
    gateway.create.return_value = [{"shipment_id": "S1", "fc": "X", "cartons": 1}]
    if failure == "invalid":
        gateway.label.return_value = b"%PDF-truncated"
    elif failure == "transport":
        gateway.label.side_effect = ResultUnknown()
    else:
        code = "WFS_WRITE_PAUSED" if failure == "paused" else "WFS_LABEL_UNAVAILABLE"
        gateway.label.side_effect = ApiError(code=code, status_code=503)
    run("execute")
    assert ticket.state == "SUCCEEDED" and delivery_state(ticket) == "ACCEPTED"
    assert ticket.error_code == error_code
    assert ticket.result["labels"]["S1"]["state"] == state
    gateway.label.side_effect = None
    gateway.label.return_value = label_bytes("S1", [1])
    run("labels")
    saved = ticket.result["labels"]["S1"].copy()
    assert ticket.error_code is None and saved["state"] == "READY"
    run("labels")
    run("retry")
    assert ticket.result["labels"]["S1"] == saved
    assert gateway.label.call_count == 2
    gateway.create.assert_called_once()


@pytest.mark.parametrize("action", ["create", "batch", "reconcile", "retry", "labels"])
def test_role_and_super_admin_action_routes(action, monkeypatch):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from app.core.api import ApiError
    from app.core.auth import Principal, require_principal
    from app.modules.pmc_wfs import pending_router as router

    app = FastAPI()
    app.include_router(router.router)
    service = MagicMock()
    app.dependency_overrides[router.creation_service] = lambda: service
    app.dependency_overrides[router.get_creation_gateway] = lambda: service.gateway
    monkeypatch.setattr(router, "_response", lambda *_: JSONResponse({"ok": True}))

    @app.exception_handler(ApiError)
    async def error_response(request, exc):
        return JSONResponse({}, status_code=exc.status_code)

    url = "/api/pmc/wfs/pending-packing/creation-operations"
    required = {router.ACTION + action}
    if action in {"create", "batch"}:
        required.add(router.CREATE_PERMISSION)
        count = 2 if action == "batch" else 1
        body = {
            "order_id": str(uuid4()),
            "expected_version": 1,
            "expected_box_version": 1,
            "shipping_boxes": count,
            "shipment_count": count,
            "shipment_boxes": [1] * count,
            "source_account_ref": "fixture",
            "preview_hash": "a" * 64,
            "idempotency_key": str(uuid4()),
            "return_address": {
                "address_line1": "100 Test Way",
                "city": "Austin",
                "state_code": "TX",
                "postal_code": "78701",
            },
        }
        target = service.confirm
    else:
        url += f"/{uuid4()}/actions"
        body = {"action": action}
        target = service.recover

    def post(permissions, *, super_admin=False):
        actor = Principal("7", frozenset(permissions), is_super_admin=super_admin)
        app.dependency_overrides[require_principal] = lambda: actor
        return client.post(url, json=body).status_code

    with TestClient(app) as client:
        allowed = required | {router.VIEW_PERMISSION}
        for key in allowed:
            assert post(allowed - {key}) == 403
        target.assert_not_called()
        assert post(allowed) == 200
        assert post(set(), super_admin=True) == 200
        assert target.call_count == 2
