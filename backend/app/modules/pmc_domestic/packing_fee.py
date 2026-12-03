"""仓库打包费（方案 2026-11-04）：耗材清单、按月打包单价，以及读时计算的每单费用。

费用 = 包材费 + 人工打包费，读的时候算，不落表：
- 包材费 = Σ 箱行（换箱 ? 纸箱单价 × 箱数 : 0）+ 快递袋单价 × 每箱袋数 × 箱数；原箱、胶带不收费。
- 人工打包费 = 打包单价（元/件）× 装箱件数，装箱件数 = Σ 箱数 × 每箱件数。
- 计价日 = 打包完成日（Asia/Shanghai）；未完成的单按今天预估。耗材取计价日当天生效的单价；
  打包单价取计价日所在月，该月没填就沿用最近一个已填月份，并标「预估」。
- 合计按分四舍五入；上线前保存的箱行（没有包材字段）不收费，显示「—」。
"""

from collections import defaultdict
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.modules.pmc_domestic.packing_models import PackingOrder, now
from app.modules.pmc_domestic.packing_service import conflict, missing, require_writable_database
from app.modules.pmc_domestic.packing_users import user_names
from app.modules.pmc_domestic.warehouse_models import (
    PackingBoxLine,
    PackingBoxSet,
    PackingFeeReview,
    PackingLaborRate,
    PackingMaterial,
    PackingMaterialPrice,
)
from app.modules.pmc_domestic.warehouse_schemas import (
    CurrentLaborRead,
    LaborRateCreate,
    LaborRateRead,
    MaterialActiveUpdate,
    MaterialCreate,
    MaterialCustomCreate,
    MaterialPriceCreate,
    MaterialPriceRead,
    MaterialRead,
    MaterialsRead,
    PackingFeeRead,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
CENT = Decimal("0.01")
FOUR = Decimal("0.0001")
MANAGE_PERMISSION = "action:pmc:domestic-warehouse-board:packing-materials-manage"
CUSTOM_PERMISSION = "action:pmc:domestic-warehouse-board:packing-materials-custom-create"


def business_day(moment: datetime) -> date:
    return moment.astimezone(SHANGHAI).date()


def _num(value: Decimal) -> str:
    text = format(Decimal(value).normalize(), "f")
    return text


def material_spec(kind: str, length, width, height=None) -> tuple[str, Decimal, Decimal]:
    """Canonical spec text. Bags are short side × long side so 25×35 and 35×25 are one bag."""
    length, width = Decimal(length), Decimal(width)
    if kind == "bag":
        width, length = sorted((length, width))
        return f"{_num(width)}×{_num(length)}", length, width
    return f"{_num(length)}×{_num(width)}×{_num(Decimal(height))}", length, width


class PackingPrices:
    """Loads 耗材清单 and 打包单价 once so a page of orders is priced with one read."""

    def __init__(self, session: Session):
        self.materials = {m.id: m for m in session.scalars(select(PackingMaterial))}
        self.prices: dict[UUID, list[PackingMaterialPrice]] = defaultdict(list)
        for row in session.scalars(
            select(PackingMaterialPrice).order_by(
                PackingMaterialPrice.effective_from, PackingMaterialPrice.created_at
            )
        ):
            self.prices[row.material_id].append(row)
        self.labor: dict[str, PackingLaborRate] = {}
        for row in session.scalars(select(PackingLaborRate).order_by(PackingLaborRate.created_at)):
            self.labor[row.month] = row  # later rows of the same month replace earlier ones

    def price_row(self, material_id: UUID, day: date) -> PackingMaterialPrice | None:
        rows = [r for r in self.prices.get(material_id, []) if r.effective_from <= day]
        return rows[-1] if rows else None

    def labor_for(self, month: str) -> tuple[Decimal | None, str | None, bool]:
        if month in self.labor:
            return self.labor[month].unit_price, month, False
        earlier = sorted(m for m in self.labor if m < month)
        if not earlier:
            return None, None, True
        return self.labor[earlier[-1]].unit_price, earlier[-1], True

    def fee(self, lines, completed_at: datetime | None) -> PackingFeeRead | None:
        if not lines:
            return None
        day = business_day(completed_at or now())
        month = day.strftime("%Y-%m")
        units = sum(line.boxes * line.units_per_box for line in lines)
        labor_price, rate_month, estimated = self.labor_for(month)
        reasons: list[str] = []
        unpriced: list[str] = []
        material = Decimal(0)
        if any(line.packaging_mode is None for line in lines):
            reasons.append("LEGACY_BOXES")
        else:
            for line in lines:
                for material_id, count in (
                    (line.carton_material_id if line.packaging_mode == "replaced" else None, 1),
                    (line.bag_material_id, line.bags_per_box or 0),
                ):
                    if material_id is None or count == 0:
                        continue
                    price = self.price_row(material_id, day)
                    if price is None:
                        reasons.append("MATERIAL_PRICE_MISSING")
                        known = self.materials.get(material_id)
                        unpriced.append(known.spec if known is not None else str(material_id))
                        continue
                    material += price.unit_price * count * line.boxes
        if labor_price is None:
            reasons.append("LABOR_RATE_MISSING")
        labor = labor_price * units if labor_price is not None else None
        charged = not reasons
        return PackingFeeRead(
            total=(material + labor).quantize(CENT, ROUND_HALF_UP) if charged else None,
            # A partly priced material fee would understate the box cost: no number at all.
            material_fee=(
                material.quantize(FOUR)
                if not {"LEGACY_BOXES", "MATERIAL_PRICE_MISSING"} & set(reasons)
                else None
            ),
            labor_fee=labor.quantize(FOUR) if labor is not None and charged else None,
            packed_units=units,
            labor_unit_price=labor_price,
            labor_month=month,
            labor_rate_month=rate_month,
            labor_estimated=estimated,
            priced_on=day,
            final=completed_at is not None,
            missing=sorted(set(reasons)),
            missing_materials=sorted(set(unpriced)),
        )


class PackingMaterialService:
    def __init__(self, session: Session):
        self.session = session

    def read(self, can_manage: bool, can_create_custom: bool = False) -> MaterialsRead:
        prices = PackingPrices(self.session)
        today = business_day(now())
        materials = sorted(
            prices.materials.values(), key=lambda m: (m.kind, not m.is_active, m.sort_no, m.spec)
        )
        names = user_names(self.session, (m.created_by for m in materials))
        order_ids = {m.created_from_order_id for m in materials if m.created_from_order_id}
        pks = (
            dict(
                self.session.execute(
                    select(PackingOrder.id, PackingOrder.pk).where(PackingOrder.id.in_(order_ids))
                ).all()
            )
            if order_ids
            else {}
        )
        result = []
        for m in materials:
            current = prices.price_row(m.id, today)
            result.append(
                MaterialRead(
                    id=m.id,
                    kind=m.kind,
                    spec=m.spec,
                    length_cm=m.length_cm,
                    width_cm=m.width_cm,
                    height_cm=m.height_cm,
                    color=m.color,
                    is_active=m.is_active,
                    sort_no=m.sort_no,
                    current_price=current.unit_price if current else None,
                    current_effective_from=current.effective_from if current else None,
                    prices=[
                        MaterialPriceRead(
                            unit_price=r.unit_price,
                            effective_from=r.effective_from,
                            reason=r.reason,
                            created_by=r.created_by,
                            created_at=r.created_at,
                        )
                        for r in reversed(prices.prices.get(m.id, []))
                    ],
                    updated_by=m.updated_by,
                    updated_at=m.updated_at,
                    source=m.source,
                    created_by=m.created_by,
                    created_by_name=names.get(m.created_by, m.created_by),
                    created_at=m.created_at,
                    created_from_order_pk=pks.get(m.created_from_order_id),
                    price_missing=not prices.prices.get(m.id),
                )
            )
        rates = sorted(
            self.session.scalars(select(PackingLaborRate)),
            key=lambda r: (r.month, r.created_at),
            reverse=True,
        )
        month = today.strftime("%Y-%m")
        price, rate_month, estimated = prices.labor_for(month)
        return MaterialsRead(
            materials=result,
            labor_rates=[
                LaborRateRead(
                    month=r.month,
                    unit_price=r.unit_price,
                    reason=r.reason,
                    created_by=r.created_by,
                    created_at=r.created_at,
                )
                for r in rates
            ],
            labor_current=CurrentLaborRead(
                month=month, unit_price=price, rate_month=rate_month, estimated=estimated
            ),
            can_manage=can_manage,
            can_create_custom=can_create_custom,
        )

    def create(self, body: MaterialCreate, actor: str) -> None:
        require_writable_database(self.session)  # same write protection as every packing write
        spec, length, width = material_spec(
            body.kind, body.length_cm, body.width_cm, body.height_cm
        )
        exists = self.session.scalar(
            select(PackingMaterial.id).where(
                PackingMaterial.kind == body.kind, PackingMaterial.spec == spec
            )
        )
        if exists:
            conflict("MATERIAL_SPEC_EXISTS")
        last = self.session.scalar(
            select(PackingMaterial.sort_no)
            .where(PackingMaterial.kind == body.kind)
            .order_by(PackingMaterial.sort_no.desc())
            .limit(1)
        )
        row = PackingMaterial(
            kind=body.kind,
            spec=spec,
            length_cm=length,
            width_cm=width,
            height_cm=body.height_cm,
            color=(body.color or "").strip() or None,
            is_active=True,
            sort_no=(last or 0) + 10,
            created_by=actor,
            updated_by=actor,
        )
        self.session.add(row)
        try:
            self.session.flush()
        except IntegrityError:
            self.session.rollback()
            conflict("MATERIAL_SPEC_EXISTS")
        self.session.add(
            PackingMaterialPrice(
                material_id=row.id,
                unit_price=body.unit_price,
                effective_from=body.effective_from,
                reason=_reason(body.reason),
                created_by=actor,
            )
        )
        self.session.commit()

    def create_custom(
        self, body: MaterialCustomCreate, actor: str, accounts: frozenset[str]
    ) -> tuple[UUID, bool]:
        """仓库填写装箱时新增规格，单价选填（填了从今天起生效）。

        已有同规格就直接用那一条、不重复新增，也不改它的单价。
        """
        require_writable_database(self.session)  # same write protection as every packing write
        order = self.session.get(PackingOrder, body.order_id)
        if order is None or order.source_account_ref not in accounts or order.status != "approved":
            missing()
        spec, length, width = material_spec(
            body.kind, body.length_cm, body.width_cm, body.height_cm
        )
        existing = self.session.scalar(
            select(PackingMaterial).where(
                PackingMaterial.kind == body.kind, PackingMaterial.spec == spec
            )
        )
        if existing is not None:
            if not existing.is_active:
                conflict("MATERIAL_DISABLED")
            return existing.id, False
        last = self.session.scalar(
            select(PackingMaterial.sort_no)
            .where(PackingMaterial.kind == body.kind)
            .order_by(PackingMaterial.sort_no.desc())
            .limit(1)
        )
        row = PackingMaterial(
            kind=body.kind,
            spec=spec,
            length_cm=length,
            width_cm=width,
            height_cm=body.height_cm,
            color=(body.color or "").strip() or None,
            is_active=True,
            sort_no=(last or 0) + 10,
            source="warehouse_custom",
            created_from_order_id=order.id,
            created_by=actor,
            updated_by=actor,
        )
        self.session.add(row)
        try:
            self.session.flush()
        except IntegrityError:
            # Someone added the same spec at the same moment: use theirs.
            self.session.rollback()
            again = self.session.scalar(
                select(PackingMaterial).where(
                    PackingMaterial.kind == body.kind, PackingMaterial.spec == spec
                )
            )
            if again is None:
                conflict("MATERIAL_SPEC_EXISTS")
            return again.id, False
        ident = row.id
        if body.unit_price is not None:
            self.session.add(
                PackingMaterialPrice(
                    material_id=ident,
                    unit_price=body.unit_price,
                    effective_from=datetime.now(SHANGHAI).date(),
                    reason="仓库新增规格时填写",
                    created_by=actor,
                )
            )
        self.session.commit()
        return ident, True

    def price_effect(self, ident: UUID, before: "PackingPrices") -> tuple[int, int]:
        """用到这个耗材、没被打包费 TAB 冻结的单数，以及其中从「待定价」变成有金额的单数。"""
        after = PackingPrices(self.session)
        uses = (
            (PackingBoxLine.carton_material_id == ident)
            & (PackingBoxLine.packaging_mode == "replaced")
        ) | (PackingBoxLine.bag_material_id == ident)
        set_ids = set(self.session.scalars(select(PackingBoxLine.box_set_id).where(uses)))
        if not set_ids:
            return 0, 0
        sets = {
            b.id: b
            for b in self.session.scalars(
                select(PackingBoxSet).where(PackingBoxSet.id.in_(set_ids))
            )
        }
        frozen = {
            (r.order_id, r.box_set_version)
            for r in self.session.scalars(
                select(PackingFeeReview).where(
                    PackingFeeReview.order_id.in_([b.order_id for b in sets.values()]),
                    PackingFeeReview.state == "approved",
                )
            )
        }
        lines: dict[UUID, list] = defaultdict(list)
        for line in self.session.scalars(
            select(PackingBoxLine).where(PackingBoxLine.box_set_id.in_(set_ids))
        ):
            lines[line.box_set_id].append(line)
        affected = newly = 0
        for box in sets.values():
            if (box.order_id, box.version) in frozen:
                continue
            affected += 1
            old = before.fee(lines[box.id], box.completed_at)
            new = after.fee(lines[box.id], box.completed_at)
            if old is not None and new is not None and old.total is None and new.total is not None:
                newly += 1
        return affected, newly

    def add_price(self, ident: UUID, body: MaterialPriceCreate, actor: str) -> None:
        require_writable_database(self.session)  # same write protection as every packing write
        row = self.session.get(PackingMaterial, ident, with_for_update=True)
        if row is None:
            missing()
        self.session.add(
            PackingMaterialPrice(
                material_id=row.id,
                unit_price=body.unit_price,
                effective_from=body.effective_from,
                reason=_reason(body.reason),
                created_by=actor,
            )
        )
        row.updated_by, row.updated_at = actor, now()
        self.session.commit()

    def set_active(self, ident: UUID, body: MaterialActiveUpdate, actor: str) -> None:
        require_writable_database(self.session)  # same write protection as every packing write
        row = self.session.get(PackingMaterial, ident, with_for_update=True)
        if row is None:
            missing()
        row.is_active = body.is_active
        row.updated_by, row.updated_at = actor, now()
        self.session.commit()

    def add_labor_rate(self, body: LaborRateCreate, actor: str) -> None:
        require_writable_database(self.session)  # same write protection as every packing write
        self.session.add(
            PackingLaborRate(
                month=body.month,
                unit_price=body.unit_price,
                reason=_reason(body.reason),
                created_by=actor,
            )
        )
        self.session.commit()


def _reason(value: str | None) -> str | None:
    return (value or "").strip() or None


def resolve_line_materials(session: Session, lines, kept: set[UUID]):
    """Check the materials a command names; returns (carton dims or None) per line.

    A disabled material can no longer be picked, except one this box set already uses
    (so changing an existing box does not force a new carton)."""
    ids = {i for line in lines for i in (line.carton_material_id, line.bag_material_id) if i}
    found = {
        m.id: m for m in session.scalars(select(PackingMaterial).where(PackingMaterial.id.in_(ids)))
    }
    result = []
    for line in lines:
        for material_id, kind in (
            (line.carton_material_id, "carton"),
            (line.bag_material_id, "bag"),
        ):
            if material_id is None:
                continue
            material = found.get(material_id)
            if material is None or material.kind != kind:
                raise ApiError(
                    code=ErrorCode.VALIDATION_ERROR,
                    status_code=422,
                    details={"reason": "MATERIAL_NOT_FOUND", "kind": kind},
                )
            if not material.is_active and material_id not in kept:
                conflict("MATERIAL_DISABLED")
        carton = found.get(line.carton_material_id) if line.carton_material_id else None
        result.append(
            (carton.length_cm, carton.width_cm, carton.height_cm) if carton is not None else None
        )
    return result
