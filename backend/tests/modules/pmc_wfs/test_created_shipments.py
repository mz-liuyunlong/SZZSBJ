"""Synthetic WFS shipments; no network or production database."""

from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from pypdf import PdfReader, PdfWriter

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.pmc_wfs import board, pending_router
from app.modules.pmc_wfs.creation_schemas import LabelBatch
from app.modules.pmc_wfs.creation_service import CreationService
from app.modules.pmc_wfs.walmart_gateway import shipments_from


def test_per_fc_quantities():
    info = NS(boxes=11, units=187)
    allocation = {"ranges": [{"units_per_box": 17}]}
    assert board.shipment_quantities(info, allocation, {"cartons": 6}, 2) == (6, 102)
    assert board.shipment_quantities(info, allocation, {}, 2) == (None, None)
    assert board.shipment_quantities(info, allocation, {}, 1) == (11, 187)
    allocation["ranges"].append({"units_per_box": 13})
    assert board.shipment_quantities(info, allocation, {"cartons": 6}, 2) == (6, None)
    record = shipments_from(
        [
            {
                "shipmentId": "WFB1",
                "shipmentItems": [
                    {"itemQty": 34, "vendorPackQty": 17},
                    {"itemQty": 13, "vendorPackQty": 13},
                ],
            }
        ]
    )[0]
    assert board.shipment_quantities(info, allocation, record, 2) == (3, 47)


def test_created_scopes_filters_and_counts(monkeypatch):
    op = NS(
        id=uuid4(),
        order_id=uuid4(),
        store_id="A",
        source_account_ref="scope",
        created_at=datetime(2026, 12, 27, 20, tzinfo=UTC),
        actor_uid="1",
        snapshot={"order": {"pk": "PK1"}, "its": True},
    )
    ticket = NS(
        id=uuid4(),
        number=1,
        inbound_order_id="T",
        state="SUCCEEDED",
        error_code=None,
        allocation={"boxes": 2, "units": 6, "ranges": [{"units_per_box": 3}]},
        result={
            "shipments": {"X": {"fc": "A", "cartons": 1}, "Y": {"fc": "B", "cartons": 1}},
            "labels": {"X": {"state": "READY", "prints": 2}, "Y": {"state": "FAILED"}},
        },
    )
    reader = MagicMock(accounts={"scope"}, stores={"A"})
    reader.session.execute.return_value.all.return_value = [(op, ticket)]
    monkeypatch.setattr(board, "user_names", lambda *_: {})

    def ship(_, rows):
        for row in rows:
            if row.shipment_id == "X":
                row.status = "shipped"

    monkeypatch.setattr(board, "attach_shipping", ship)
    svc = board.CreationRows(reader)
    result = svc.list(
        board.RowQuery(
            created_only=True, created_from="2026-12-28", page_size=1, dispatch_filter="shipped"
        )
    )
    reader.open_rows.assert_not_called()
    assert result.total == 1 and result.items[0].group_count == 2
    assert result.created_counts.model_dump() == dict(
        all=2, shipped=1, linked=0, unlinked=1, attention=1
    )
    assert result.destinations == ["A", "B"]
    assert result.items[0].destination_info.status == "exception"
    assert svc.list(board.RowQuery(created_only=True, route_status="normal")).total == 0
    assert svc.list(board.RowQuery(created_only=True, warehouse_kind="unknown")).total == 2
    for filters in [
        dict(created_to="2026-12-27"),
        dict(shipment_type="normal"),
        dict(destination="Z"),
    ]:
        assert svc.list(board.RowQuery(created_only=True, **filters)).total == 0
    result = svc.list(
        board.RowQuery(created_only=True, label_filter="attention", shipment_type="its")
    )
    assert result.total == 1 and result.items[0].shipment_id == "Y"


def test_labels_authorization_and_atomic_merge():
    ident = uuid4()
    items = [dict(operation_id=ident, shipment_id=s) for s in ("S1", "S2")]
    with pytest.raises(ValidationError):
        LabelBatch(action="print", items=items * 2)
    command = LabelBatch(action="print", items=items)
    service = CreationService(MagicMock(), None, None)
    service.label = MagicMock()
    viewer = Principal(
        user_id="u",
        permissions=frozenset({pending_router.VIEW_PERMISSION, pending_router.ACTION + "download"}),
    )
    with pytest.raises(ApiError) as error:
        pending_router.label_batch(command, service, viewer)
    assert error.value.status_code == 403
    service.label.assert_not_called()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    output = BytesIO()
    writer.write(output)
    service.label.side_effect = [output.getvalue(), b"broken"]
    with pytest.raises(ApiError):
        service.batch_labels(command.items, "u")
    service.s.rollback.assert_called_once()
    service.s.commit.assert_not_called()
    service.label.side_effect = [output.getvalue()] * 4
    assert len(PdfReader(BytesIO(service.batch_labels(command.items))).pages) == 2
    service.s.commit.assert_not_called()
    service.batch_labels(command.items, "u")
    service.s.commit.assert_called_once()
    service.label.assert_called_with(ident, "S2", "u", commit=False)
