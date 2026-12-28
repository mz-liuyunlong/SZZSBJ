from types import SimpleNamespace as Obj
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.api import ApiError
from app.modules.pmc_wfs.allocation import allocate
from app.modules.pmc_wfs.creation_schemas import AllocationCommand
from tests.modules.pmc_domestic.test_packing_fee import fee_db, fee_engine  # noqa: F401


def source(pk, count):
    order = Obj(id=uuid4(), version=1, pk=pk, sku=pk)
    line = Obj(
        id=uuid4(),
        line_no=1,
        boxes=count,
        units_per_box=5,
        length_cm=12,
        width_cm=10,
        height_cm=20,
        gross_weight_kg=1,
    )
    return order, Obj(version=1, completed_at=True, total_qty=count * 5, lines=[line])


def selection(order, n):
    return dict(order_id=order.id, expected_version=1, expected_box_version=1, selected_boxes=n)


@pytest.mark.parametrize("invalid", [None, 0, 1.2, True, 4, "1"])
def test_invalid_share(invalid):
    with pytest.raises(ValidationError):
        AllocationCommand(
            **selection(source("A", 3)[0], invalid),
            additional_selections=[selection(source("B", 4)[0], 2)],
            shipping_boxes=3,
            shipment_count=1,
            shipment_boxes=[3],
        )


def test_each_order_is_bounded():
    a, b = source("A", 22), source("B", 3)
    cmd = AllocationCommand(
        **selection(a[0], 8),
        additional_selections=[selection(b[0], 2)],
        shipping_boxes=10,
        shipment_count=1,
        shipment_boxes=[10],
    )
    line = b[1].lines[0].id
    result = allocate(cmd, [b, a], {(line, 1)})
    assert [(r.pk, r.start, r.units) for r in result.tickets[0].ranges] == [
        ("A", 1, 40),
        ("B", 2, 10),
    ]
    assert result.remaining_boxes == 14
    with pytest.raises(ApiError):
        allocate(cmd, [b, a], {(line, 1), (line, 2)})


def test_warehouse_rebox_updates_pending_data(fee_db):  # noqa: F811
    from app.modules.pmc_domestic.warehouse_service import WarehouseService
    from app.modules.pmc_wfs.pending import PendingReader
    from tests.modules.pmc_domestic.test_packing_fee import rebox, seed

    account, order, _, _ = seed(fee_db)
    scope = frozenset({account})
    reader = PendingReader(fee_db, scope, None)
    before = reader.detail(order.id).order
    data = [
        dict(
            packaging_mode="original",
            boxes=line.boxes,
            units_per_box=line.units_per_box,
            length_cm="36.1234",
            width_cm=20,
            height_cm=20,
            gross_weight_kg="2.4567",
        )
        for line in before.box_set.lines
    ]
    WarehouseService(fee_db).command(
        order.id, "rebox", rebox(account, before, data), "operator", scope
    )
    after = reader.detail(order.id).order
    assert after.box_set.version > before.box_set.version
    assert after.box_set.total_qty == before.box_set.total_qty
    assert str(after.box_set.lines[0].length_cm) == "36.1234"
    assert str(after.box_set.lines[0].gross_weight_kg) == "2.4567"


def test_choose_only_second_line_and_never_borrow():
    order, box = source("A", 2)
    second = Obj(
        **{**vars(box.lines[0]), "id": uuid4(), "line_no": 2, "units_per_box": 12, "boxes": 3}
    )
    box.lines.append(second)
    box.total_qty += 36
    cmd = AllocationCommand(
        **selection(order, 2),
        selected_lines=[dict(line_id=second.id, boxes=2)],
        shipping_boxes=2,
        shipment_count=1,
        shipment_boxes=[2],
    )
    result = allocate(cmd, [(order, box)], {(second.id, 1)})
    (line,) = result.tickets[0].ranges
    assert (line.line_id, line.start, line.end, line.units) == (second.id, 2, 3, 24)
    with pytest.raises(ApiError):
        allocate(cmd, [(order, box)], {(second.id, 1), (second.id, 2)})
    with pytest.raises(ApiError):
        allocate(cmd, [(order, source("B", 5)[1])], set())


@pytest.mark.parametrize("counts", [[], [1], [1, 1], [0, 2], [-1, 3], [2.5], ["2"]])
def test_reject_invalid_line_selection(counts):
    order, box = source("A", 2)
    with pytest.raises(ValidationError):
        AllocationCommand(
            **selection(order, 2),
            selected_lines=[dict(line_id=box.lines[0].id, boxes=n) for n in counts],
            shipping_boxes=2,
            shipment_count=1,
            shipment_boxes=[2],
        )
