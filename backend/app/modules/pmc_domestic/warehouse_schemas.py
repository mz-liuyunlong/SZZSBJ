"""Warehouse contracts keep stock, approval quantity and physical packing distinct."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, allow_inf_nan=False)


Dimension = Annotated[Decimal, Field(ge=1, le=300, max_digits=12, decimal_places=4)]
Weight = Annotated[Decimal, Field(ge=Decimal("0.01"), le=200, max_digits=12, decimal_places=4)]
NOTE_LABELS = {
    "arrival_incomplete": "到货不齐",
    "labels": "等标签",
    "materials": "等包材",
    "operations": "等运营确认",
    "schedule": "仓库排期",
    "quality": "质检问题",
    "other": "其他",
    "resolved": "已处理",
}


class WarehouseFilter(Strict):
    exception: Literal["overpack"] | None = None
    store_id: str | None = Field(default=None, max_length=64)
    status: Literal["todo", "packed", "all"] = "todo"
    keyword: str = Field(default="", max_length=200)
    approved_from: date | None = None
    approved_to: date | None = None

    @model_validator(mode="after")
    def dates(self):
        if self.approved_from and self.approved_to and self.approved_from > self.approved_to:
            raise ValueError("invalid date range")
        return self


class WarehouseQuery(WarehouseFilter):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)
    sort: Literal["approved_desc", "approved_asc"] = "approved_desc"


class BoxLineInput(Strict):
    """One box line. 换箱 picks a carton from 耗材清单 (sizes come from it); 原箱 types the
    sizes. A bag is optional; one unit goes in one bag, so with a bag bags_per_box must equal
    units_per_box (Rocky 2026-11-04). Lines saved earlier keep their stored count."""

    packaging_mode: Literal["original", "replaced"]
    carton_material_id: UUID | None = None
    bag_material_id: UUID | None = None
    bags_per_box: int = Field(default=0, strict=True, ge=0, le=100000)
    boxes: int = Field(strict=True, ge=1, le=9999)
    units_per_box: int = Field(strict=True, ge=1, le=100000)
    gross_weight_kg: Weight
    length_cm: Dimension | None = None
    width_cm: Dimension | None = None
    height_cm: Dimension | None = None

    @model_validator(mode="after")
    def materials(self):
        if self.packaging_mode == "replaced":
            if self.carton_material_id is None:
                raise ValueError("carton required")
        else:
            if self.carton_material_id is not None:
                raise ValueError("original box takes no carton")
            if any(v is None for v in (self.length_cm, self.width_cm, self.height_cm)):
                raise ValueError("custom dimensions required")
        if (self.bag_material_id is None) != (self.bags_per_box == 0):
            raise ValueError("bag and bags_per_box go together")
        if self.bag_material_id is not None and self.bags_per_box != self.units_per_box:
            raise ValueError("bags_per_box must equal units_per_box (one unit per bag)")
        return self

    @property
    def box_type(self) -> str:
        return "carton" if self.packaging_mode == "replaced" else "custom"


class BoxLineView(Strict):
    """Stored line as read back. Lines saved before 耗材清单 keep A/B/C and no materials."""

    box_type: str
    packaging_mode: Literal["original", "replaced"] | None = None
    carton_material_id: UUID | None = None
    bag_material_id: UUID | None = None
    bags_per_box: int | None = None
    boxes: int
    units_per_box: int
    gross_weight_kg: Decimal
    length_cm: Decimal | None = None
    width_cm: Decimal | None = None
    height_cm: Decimal | None = None


class BoxLineRead(BoxLineView):
    id: UUID
    line_no: int


class PackageInput(Strict):
    length_cm: Annotated[Decimal, Field(ge=Decimal("0.1"), le=500, decimal_places=4)]
    width_cm: Annotated[Decimal, Field(ge=Decimal("0.1"), le=500, decimal_places=4)]
    height_cm: Annotated[Decimal, Field(ge=Decimal("0.1"), le=500, decimal_places=4)]
    gross_weight_g: Annotated[Decimal, Field(ge=1, le=100000, decimal_places=4)]
    net_weight_g: Annotated[Decimal, Field(ge=0, le=100000, decimal_places=4)] | None = None

    @model_validator(mode="after")
    def weights(self):
        if self.net_weight_g is not None and self.net_weight_g > self.gross_weight_g:
            raise ValueError("net exceeds gross")
        return self


class WarehouseCommand(Strict):
    source_account_ref: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(strict=True, ge=1)
    idempotency_key: UUID


class BoxesCommand(WarehouseCommand):
    lines: list[BoxLineInput] = Field(min_length=1, max_length=20)
    reason: str | None = Field(default=None, max_length=500)
    package: PackageInput | None = None

    @model_validator(mode="after")
    def bounded_total(self):
        if sum(r.boxes * r.units_per_box for r in self.lines) > 1000000:
            raise ValueError("packed total exceeds limit")
        return self


class ReboxCommand(BoxesCommand):
    confirm_extra: bool = Field(default=False, strict=True)
    reason: str = Field(min_length=2, max_length=500)
    expected_box_version: int = Field(strict=True, ge=1)
    reason_category: Literal["shortage", "damage", "box_capacity", "other"] | None = None

    @model_validator(mode="after")
    def change_reason(self):
        if len(self.reason.strip()) < 2:
            raise ValueError("rebox reason required")
        return self


class DoneCommand(WarehouseCommand):
    reason_category: Literal["shortage", "damage", "box_capacity", "other"] | None = None
    reason: str | None = Field(default=None, max_length=500)
    confirm_extra: bool = Field(default=False, strict=True)
    package: PackageInput | None = None
    expected_box_version: int = Field(strict=True, ge=1)
    requirement_version: str = Field(pattern=r"^[a-f0-9]{64}$")


class SupplementalInboundCommand(WarehouseCommand):
    inbound_order_sn: str = Field(pattern=r"^IB[A-Z0-9_-]{1,62}$")


class SupplementalSyncCommand(WarehouseCommand):
    pass


class UnpackedDispositionCommand(WarehouseCommand):
    # Rocky 2026-11-05：resend = 供应商补发，void = 供应商赔付；备注选填，只记处置结果。
    action: Literal["resend", "void"]
    reason: str | None = Field(default=None, max_length=500)


class CustomsCommand(WarehouseCommand):
    value: bool | None = Field(strict=True)
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def reason_text(self):
        if self.reason is None:
            return self
        self.reason = self.reason.strip()
        if len(self.reason) < 2:
            raise ValueError("reason required")
        return self


class NoteCommand(WarehouseCommand):
    category: Literal[
        "arrival_incomplete",
        "labels",
        "materials",
        "operations",
        "schedule",
        "quality",
        "other",
        "resolved",
    ]
    text: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def note_text(self):
        self.text = self.text.strip()
        if self.category == "other" and len(self.text) < 2:
            raise ValueError("description required")
        return self


class ProductRequirement(Strict):
    state: Literal["complete", "missing", "unknown"]
    version: str
    source_snapshot_id: UUID | None = None
    package: PackageInput | None = None
    reason: str | None = None


class CartonSpec(Strict):
    """领星产品管理里的外箱规格（只读）：仓库选「原箱」时带入，仍可手改（中台 2026-12-12）。"""

    length_cm: Decimal | None = None
    width_cm: Decimal | None = None
    height_cm: Decimal | None = None
    units_per_box: int | None = None
    gross_weight_kg: Decimal | None = None


class BoxSetRead(Strict):
    id: UUID
    version: int
    total_qty: int
    variance_qty: int
    variance_reason: str | None
    lines: list[BoxLineRead]
    completed_at: datetime | None
    completed_by: str | None
    package_snapshot: dict | None


class NoteRead(Strict):
    category: str
    category_label: str
    text: str
    resolved: bool
    actor_uid: str
    updated_at: datetime


class VarianceRead(Strict):
    proposed_lines: list[BoxLineView] | None = None
    last_sync_code: str | None = None
    last_sync_gap: int | None = None
    notification_state: str | None = None
    kind: str
    state: str
    quantity: int
    gap_qty: int | None
    reason_category: str | None
    reason: str | None
    supplemental_ib: str | None


class ExtraAllocationRead(Strict):
    source_publication_id: UUID
    source_board_id: UUID
    inbound_order_sn: str
    quantity: int


class PackingFeeRead(Strict):
    """Computed on read (方案 2026-11-04): 包材费 + 打包单价 × 装箱件数, total to the cent.

    ``total`` is None when the order is not charged (boxes saved before 耗材清单) or a price
    is missing; ``missing`` says why. Prices are taken on ``priced_on`` (completion day, or
    today while the order is still open)."""

    total: Decimal | None
    material_fee: Decimal | None
    labor_fee: Decimal | None
    packed_units: int
    labor_unit_price: Decimal | None
    labor_month: str
    labor_rate_month: str | None
    labor_estimated: bool
    priced_on: date
    final: bool
    missing: list[str] = []
    # 打包费 TAB（迁移 0110）：已审核通过的单读冻结金额，review_state = "approved"。
    review_state: Literal["pending", "approved"] | None = None
    missing_materials: list[str] = []


PrintKind = Literal["packing_slip", "product_label"]
LabelBlockReason = Literal[
    "PACKING_LABEL_GTIN_MISSING",
    "PACKING_LABEL_GTIN_INVALID",
    "PACKING_LABEL_MSKU_MISSING",
    "PACKING_LABEL_MSKU_INVALID",
    "PACKING_LABEL_LISTING_MISMATCH",
    "PACKING_LABEL_TEXT_INVALID",
]


class WarehouseOrderRead(Strict):
    extra_allocations: list[ExtraAllocationRead] = Field(default_factory=list)
    id: UUID
    source_account_ref: str
    version: int
    pk: str
    is_test: bool
    approved_at: datetime
    approved_date: date
    inbound_order_sn: str
    inbound_date: date | None
    arrival_date: date | None = None
    arrival_status: Literal["inbound_date", "unknown"] = "unknown"
    warehouse_days: int | None = None
    received_dates: list[date] = Field(default_factory=list)
    receipt_order_sns: list[str] = Field(default_factory=list)
    purchase_order_sns: list[str]
    draft_nos: list[str] = Field(default_factory=list)
    sku: str
    product_name: str | None
    store_id: str | None
    store_name: str | None
    item_id: str | None
    gtin: str | None
    msku: str | None
    approved_quantity: int
    stock_balance: int | None
    balance_publication_id: UUID | None
    balance_observed_at: datetime | None
    status: Literal["todo", "packed"]
    packing_days: int
    customs_value: bool | None
    customs_src: str
    product_requirement: ProductRequirement
    lingxing_carton: CartonSpec | None = None
    box_set: BoxSetRead | None
    packing_fee: PackingFeeRead | None = None
    current_note: NoteRead | None
    variance_case: VarianceRead | None = None
    extra_available: int | None = None
    extra_publication_id: UUID | None = None
    command_outcome: Literal["saved", "completed", "blocked", "ready"] | None = None
    # 打印打包单（迁移 0110）与产品主图（只读，来源产品资料主图）
    product_image_url: str | None = None
    print_count: int = 0
    last_printed_at: datetime | None = None
    last_printed_by: str | None = None
    # 产品标签（PRP pmc-domestic-packing-product-label）：能否出标签与原因，与标签接口同一个校验；
    # 打开次数只算 kind=product_label，上面的打印次数只算 kind=packing_slip
    label_ready: bool = False
    label_block_reason: LabelBlockReason | None = None
    label_open_count: int = 0
    label_last_opened_at: datetime | None = None
    label_last_opened_by: str | None = None
    can_complete: bool
    completion_blocked_reasons: list[str]
    shipment_status: Literal["not_connected"] = "not_connected"
    boxspec_sync_status: Literal["not_connected"] = "not_connected"


class WarehouseList(Strict):
    items: list[WarehouseOrderRead]
    total: int


class WarehouseSummary(Strict):
    overpack_blocked: int = 0
    unpacked_pending: int = 0
    todo: int
    packed: int


class WarehouseOption(Strict):
    value: str
    label: str


class WarehouseOptions(Strict):
    stores: list[WarehouseOption]


class WarehouseEventRead(Strict):
    id: UUID
    kind: str
    actor_uid: str
    actor_name: str
    order_version: int
    occurred_at: datetime
    reason: str | None = None
    before: dict | None = None
    result: dict


class WarehouseEvents(Strict):
    items: list[WarehouseEventRead]
    total: int


MaterialKind = Literal["carton", "bag"]
Price = Annotated[Decimal, Field(ge=0, le=10000, max_digits=12, decimal_places=4)]
LaborPrice = Annotated[Decimal, Field(ge=0, le=1000, max_digits=12, decimal_places=4)]
Month = Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]


class MaterialPriceRead(Strict):
    unit_price: Decimal
    effective_from: date
    reason: str | None
    created_by: str
    created_at: datetime


class MaterialRead(Strict):
    id: UUID
    kind: MaterialKind
    spec: str
    length_cm: Decimal
    width_cm: Decimal
    height_cm: Decimal | None
    color: str | None
    is_active: bool
    sort_no: int
    current_price: Decimal | None
    current_effective_from: date | None
    prices: list[MaterialPriceRead]
    updated_by: str
    updated_at: datetime
    # 来源与新增人（迁移 0110）：catalog = 正式录入，warehouse_custom = 仓库现场新增
    source: Literal["catalog", "warehouse_custom"] = "catalog"
    created_by: str = ""
    created_by_name: str = ""
    created_at: datetime | None = None
    created_from_order_pk: str | None = None
    price_missing: bool = False


class LaborRateRead(Strict):
    month: str
    unit_price: Decimal
    reason: str | None
    created_by: str
    created_at: datetime


class CurrentLaborRead(Strict):
    month: str
    unit_price: Decimal | None
    rate_month: str | None
    estimated: bool


class MaterialsRead(Strict):
    materials: list[MaterialRead]
    labor_rates: list[LaborRateRead]
    labor_current: CurrentLaborRead
    can_manage: bool = False
    can_create_custom: bool = False
    # 补价 / 改价后的影响（只读统计）：用到这个耗材、未冻结的打包单数，
    # 以及其中从「待定价」变成有金额的单数
    affected_orders: int | None = None
    newly_priced_orders: int | None = None


class UnpricedMaterialRead(Strict):
    id: UUID
    kind: MaterialKind
    spec: str
    source: str
    created_by_name: str | None
    created_at: datetime
    created_from_order_pk: str | None
    days_waiting: int
    orders: int


class UnpricedMaterials(Strict):
    """「未设单价」提醒清单：页面横幅用，上线后飞书 / 钉钉推送也用同一份。"""

    items: list[UnpricedMaterialRead]
    total: int


class MaterialCreate(Strict):
    kind: MaterialKind
    length_cm: Dimension
    width_cm: Dimension
    height_cm: Dimension | None = None
    color: str | None = Field(default=None, max_length=32)
    unit_price: Price
    effective_from: date
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def shape(self):
        if (self.kind == "carton") != (self.height_cm is not None):
            raise ValueError("cartons have a height, bags do not")
        return self


class MaterialPriceCreate(Strict):
    unit_price: Price
    effective_from: date
    reason: str | None = Field(default=None, max_length=500)


class MaterialActiveUpdate(Strict):
    is_active: bool = Field(strict=True)


class LaborRateCreate(Strict):
    month: Month
    unit_price: LaborPrice
    reason: str | None = Field(default=None, max_length=500)


class MaterialCustomCreate(Strict):
    """填写装箱时新增自定义规格；单价选填，填了当天起生效（Rocky 2026-11-05）。"""

    kind: MaterialKind
    length_cm: Dimension
    width_cm: Dimension
    height_cm: Dimension | None = None
    color: str | None = Field(default=None, max_length=32)
    order_id: UUID
    unit_price: Price | None = None

    @model_validator(mode="after")
    def shape(self):
        if (self.kind == "carton") != (self.height_cm is not None):
            raise ValueError("cartons have a height, bags do not")
        return self


class MaterialCustomRead(Strict):
    material_id: UUID
    created: bool
    materials: MaterialsRead


class PrintLogCreate(Strict):
    order_ids: list[UUID] = Field(min_length=1, max_length=100)
    # product_label：打开产品标签计一次，每次只许 1 张单
    # （PRP pmc-domestic-packing-product-label §2）
    kind: PrintKind = "packing_slip"


class PrintCountRead(Strict):
    order_id: UUID
    print_count: int
    last_printed_at: datetime | None
    last_printed_by: str | None


class PrintLogRead(Strict):
    batch_id: UUID
    kind: PrintKind = "packing_slip"
    items: list[PrintCountRead]


FeeState = Literal["pending", "approved"]
FeeAmount = Annotated[Decimal, Field(ge=0, le=10000000, max_digits=14, decimal_places=2)]
Reason = Annotated[str, Field(min_length=2, max_length=500)]


class FeeQuery(Strict):
    month: Month
    store_id: str | None = Field(default=None, max_length=64)
    state: FeeState | None = None
    flag: Literal["unpriced", "adjusted", "estimated"] | None = None
    keyword: str = Field(default="", max_length=200)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)


class FeeLineRead(Strict):
    line_no: int
    packaging_mode: str
    size: str
    boxes: int
    units_per_box: int
    carton_spec: str | None = None
    carton_price: Decimal | None = None
    bag_spec: str | None = None
    bag_price: Decimal | None = None
    bags_per_box: int = 0
    material_fee: Decimal | None = None


class FeeAmountsRead(Strict):
    material_fee: Decimal | None
    labor_fee: Decimal | None
    total: Decimal | None


class FeeRowRead(Strict):
    order_id: UUID
    source_account_ref: str
    pk: str
    sku: str
    product_name: str | None
    store_id: str | None
    store_name: str | None
    completed_at: datetime
    completed_date: date
    box_set_version: int
    boxes: int
    packed_units: int
    lines: list[FeeLineRead]
    labor_unit_price: Decimal | None
    labor_rate_month: str | None
    labor_estimated: bool
    priced_on: date
    missing: list[str]
    system: FeeAmountsRead
    reviewed: FeeAmountsRead
    frozen: bool
    adjusted: bool
    adjusted_material_fee: Decimal | None
    adjusted_labor_fee: Decimal | None
    adjust_reason: str | None
    note: str | None
    state: FeeState
    stale: bool
    reviewed_by: str | None
    reviewed_at: datetime | None
    updated_by: str | None
    can_approve: bool
    approve_blocked: list[str]


class FeeSummaryRead(Strict):
    orders: int = 0
    packed_units: int = 0
    system_total: Decimal = Decimal(0)
    reviewed_total: Decimal = Decimal(0)
    pending: int = 0
    approved: int = 0
    unpriced: int = 0
    adjusted: int = 0
    # 人工单价为预估、没改人工费、还没冻结的单（这些单「通过」是灰的）
    estimated_blocked: int = 0


class FeeList(Strict):
    month: str
    items: list[FeeRowRead]
    total: int
    summary: FeeSummaryRead
    can_edit: bool = False
    can_review: bool = False


class FeeEditCommand(Strict):
    """审核后金额：空 = 沿用系统金额。必须写原因（Rocky 2026-11-05：要能修改，要留痕）。"""

    box_set_version: int = Field(ge=1)
    adjusted_material_fee: FeeAmount | None = None
    adjusted_labor_fee: FeeAmount | None = None
    note: str | None = Field(default=None, max_length=500)
    reason: Reason


class FeeApproveItem(Strict):
    order_id: UUID
    box_set_version: int = Field(ge=1)


class FeeApproveCommand(Strict):
    items: list[FeeApproveItem] = Field(min_length=1, max_length=200)


class FeeEventRead(Strict):
    id: UUID
    action: Literal["edit", "approve", "return"]
    before: dict | None
    after: dict
    reason: str | None
    actor: str
    actor_name: str
    created_at: datetime


class FeeEvents(Strict):
    items: list[FeeEventRead]


class FeeApproveRead(Strict):
    approved: list[UUID]
    skipped: list[dict]
