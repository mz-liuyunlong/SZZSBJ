"""按整箱确定性分票：同一打包单内按箱行号、箱序号顺序取，没被占用的箱子依次分给每票。"""

from decimal import Decimal

from app.modules.pmc_domestic.packing_rules import fingerprint
from app.modules.pmc_domestic.packing_service import conflict
from app.modules.pmc_wfs.creation_schemas import AllocationPreview, AllocationTicket, BoxRange


def _text(value) -> str:
    return "" if value is None else format(Decimal(str(value)).normalize(), "f")


def allocate(command, sources, occupied) -> AllocationPreview:
    """``sources`` = [(PackingOrder, PackingBoxSet)]；``occupied`` = {(box_line_id, 第几箱)}。"""
    boxes = []
    available = 0
    requested = {s.order_id: s for s in [command, *command.additional_selections]}
    for order, box_set in sorted(sources, key=lambda source: source[0].pk):
        if not box_set.completed_at:
            conflict("WFS_PACKING_NOT_COMPLETED")
        if sum(line.boxes * line.units_per_box for line in box_set.lines) != box_set.total_qty:
            conflict("WFS_PACKING_TOTAL_MISMATCH")
        free = [
            (order, box_set.version, line, ordinal)
            for line in sorted(box_set.lines, key=lambda line: line.line_no)
            for ordinal in range(1, line.boxes + 1)
            if (line.id, ordinal) not in occupied
        ]
        available += len(free)
        choice = requested[order.id]
        count = choice.selected_boxes
        if choice.selected_lines is not None:
            # Never substitute another specification when a requested line is short.
            remaining = {line.line_id: line.boxes for line in choice.selected_lines}
            for box in free:
                key = box[2].id
                if remaining.get(key, 0):
                    boxes.append(box)
                    remaining[key] -= 1
            if any(remaining.values()):
                conflict("WFS_INSUFFICIENT_BOXES")
            continue
        if count is not None and count > len(free):
            conflict("WFS_INSUFFICIENT_BOXES")
        # Apply per-order limits before combining orders. Never borrow from a sibling order.
        boxes.extend(free[:count])
    if command.shipping_boxes > len(boxes):
        conflict("WFS_INSUFFICIENT_BOXES")
    cursor, tickets = 0, []
    for number, count in enumerate(command.shipment_boxes, 1):
        ranges: list[BoxRange] = []
        for order, version, line, ordinal in boxes[cursor : cursor + count]:
            if ranges and ranges[-1].line_id == line.id and ranges[-1].end + 1 == ordinal:
                last = ranges[-1]
                last.end, last.boxes = ordinal, last.boxes + 1
                last.units += line.units_per_box
            else:
                ranges.append(
                    BoxRange(
                        order_id=order.id,
                        pk=order.pk,
                        sku=order.sku,
                        box_version=version,
                        line_id=line.id,
                        line_no=line.line_no,
                        start=ordinal,
                        end=ordinal,
                        boxes=1,
                        units_per_box=line.units_per_box,
                        units=line.units_per_box,
                        length_cm=_text(line.length_cm),
                        width_cm=_text(line.width_cm),
                        height_cm=_text(line.height_cm),
                        gross_weight_kg=_text(line.gross_weight_kg),
                    )
                )
        tickets.append(
            AllocationTicket(
                number=number, boxes=count, units=sum(r.units for r in ranges), ranges=ranges
            )
        )
        cursor += count
    data = dict(
        order_id=command.order_id,
        order_version=command.expected_version,
        box_version=command.expected_box_version,
        selections=[
            dict(order_id=o.id, expected_version=o.version, expected_box_version=b.version)
            for o, b in sorted(sources, key=lambda source: str(source[0].id))
        ],
        available_boxes=available,
        remaining_boxes=available - cursor,
        tickets=tickets,
    )
    result = AllocationPreview(**data, preview_hash="")
    result.preview_hash = fingerprint(result.model_dump(mode="json", exclude={"preview_hash"}))
    return result
