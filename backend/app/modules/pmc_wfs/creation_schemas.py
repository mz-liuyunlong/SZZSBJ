"""确认创建（C2b）的请求 / 返回结构。按箱数分票；没有「待批准」输入（Rocky 2026-11-04 / 12-08）。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from app.modules.pmc_domestic.warehouse_schemas import Strict
from app.modules.pmc_wfs.store_defaults import ReturnAddress

Count = Annotated[int, Field(strict=True, ge=1, le=9999)]
State = Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "UNKNOWN", "PARTIAL"]


class LabelRef(Strict):
    operation_id: UUID
    shipment_id: str = Field(min_length=1, max_length=128)


class LabelBatch(Strict):
    action: Literal["download", "print"]
    items: list[LabelRef] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_items(self):
        if len({(i.operation_id, i.shipment_id) for i in self.items}) != len(self.items):
            raise ValueError("duplicate shipment")
        return self


class OrderSelection(Strict):
    order_id: UUID
    expected_version: int = Field(strict=True, ge=1)
    expected_box_version: int = Field(strict=True, ge=1)


class LineSelection(Strict):
    line_id: UUID
    boxes: Count


class BoxSelection(OrderSelection):
    selected_boxes: Count | None = None
    selected_lines: list[LineSelection] | None = Field(
        default=None, min_length=1, max_length=9999, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def validate_lines(self):
        lines = self.selected_lines
        if lines is not None:
            if len({line.line_id for line in lines}) != len(lines):
                raise ValueError("duplicate box line")
            if sum(line.boxes for line in lines) != self.selected_boxes:
                raise ValueError("line quantities must sum to selected_boxes")
        return self


class AllocationCommand(BoxSelection):
    """第一张打包单在顶层，同一店铺的其余打包单放 ``additional_selections``。"""

    additional_selections: list[BoxSelection] = Field(default_factory=list, max_length=99)
    shipping_boxes: Count
    shipment_count: Count
    shipment_boxes: list[Count] = Field(min_length=1, max_length=9999)

    @model_validator(mode="after")
    def conserved(self):
        ids = [self.order_id, *(s.order_id for s in self.additional_selections)]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate packing order")
        amounts = [self.selected_boxes, *(s.selected_boxes for s in self.additional_selections)]
        if any(n is not None for n in amounts):
            if None in amounts or sum(n for n in amounts if n is not None) != self.shipping_boxes:
                raise ValueError("each order must specify its share of the shipment")
        if len(self.shipment_boxes) != self.shipment_count:
            raise ValueError("shipment count does not match allocations")
        if sum(self.shipment_boxes) != self.shipping_boxes:
            raise ValueError("box allocations must sum to shipping boxes")
        return self


class BoxRange(Strict):
    order_id: UUID
    pk: str
    sku: str
    box_version: int
    line_id: UUID
    line_no: int
    start: int
    end: int
    boxes: int
    units_per_box: int
    units: int
    length_cm: str
    width_cm: str
    height_cm: str
    gross_weight_kg: str


class AllocationTicket(Strict):
    number: int
    boxes: int
    units: int
    ranges: list[BoxRange]


class AllocationPreview(Strict):
    order_id: UUID
    order_version: int
    box_version: int
    selections: list[OrderSelection]
    available_boxes: int
    remaining_boxes: int
    tickets: list[AllocationTicket]
    preview_hash: str


class CreationCommand(AllocationCommand):
    source_account_ref: str = Field(min_length=1, max_length=128)
    preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: UUID
    address_id: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    remark: str | None = Field(default=None, max_length=300, exclude_if=lambda v: v is None)
    return_address: ReturnAddress
    # 空 = WFS 店铺设置里的「发货日往后天数」（今天 + N 天）。
    expected_delivery_at: AwareDatetime | None = None
    its: bool = Field(strict=True, default=False)


class ShipmentRead(Strict):
    shipment_id: str
    label_state: Literal["PENDING", "READY", "FAILED"] = "PENDING"
    platform_status: str | None = None
    fc: str | None = None
    prints: int = 0


class TicketRead(Strict):
    delivery_state: Literal["NOT_SENT_PROVEN", "UNRESOLVED", "ACCEPTED", "REJECTED"] = "UNRESOLVED"
    retry_allowed: bool = False
    retry_block_code: str | None = "WFS_RETRY_UNSAFE"
    id: UUID
    number: int
    inbound_order_id: str | None = None  # 我方单号 = Walmart inboundOrderId（提交后才有）
    state: State
    allocation: AllocationTicket
    shipments: list[ShipmentRead]
    error_code: str | None = None
    error_message: str | None = None
    submissions: int = 0
    polls: int | None = None
    max_polls: int | None = None
    next_poll_at: datetime | None = None


class OperationRead(Strict):
    id: UUID
    order_id: UUID
    state: State
    created_at: datetime
    created_by: str
    created_by_name: str | None = None
    tickets: list[TicketRead]


class OperationList(Strict):
    items: list[OperationRead]
    total: int


class CreationDefaultsRead(Strict):
    """创建弹窗自动带出的默认值（本店铺 → 全部店铺通用 → 系统默认，C1「WFS 店铺设置」）。"""

    source_account_ref: str
    store_id: str | None = None
    transport: str
    ship_date_offset: int
    pallet_boxes: int
    mixed_boxes: int
    carrier_opt: str
    its: bool = False
    return_address: ReturnAddress | None = None
    level: Literal["store", "common", "default"]
    expected_delivery_date: str  # 今天（北京）+ ship_date_offset


class RecoverAction(Strict):
    action: Literal["retry", "reconcile", "labels"]
