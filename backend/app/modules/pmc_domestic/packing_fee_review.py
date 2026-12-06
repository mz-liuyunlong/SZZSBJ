"""打包费 TAB（Rocky 2026-11-05）：中台核对每单打包费，可以改审核后金额，审核通过后冻结。

- 列出打包完成在所选月份（北京时间）、按新格式装箱的打包单；上线前的旧单不计费，不列。
- 系统金额 = 读时计算的打包费（packing_fee.PackingPrices）。审核后金额 = 改过的用改过的，
  没改的沿用系统金额。
- 能改：审核后包材费、审核后人工费、备注，必须写原因。不能改装箱数据和单价（改装箱去仓库 /
  改价去耗材清单）。已审核通过的单不能再改，装箱也锁住（FEE_APPROVED_LOCKED）。
- 审核通过：把当时的系统金额、审核后金额和明细写进 snapshot 冻结，之后改价不影响。
  待定价、打包单价还是预估的，要先把对应金额改成确定值才能通过。
- 「退回」动作已取消（Rocky 2026-11-05）。state / action 的 CHECK 仍保留 returned / return，
  只为兼容 5173 本地版本留下的旧行：旧 returned 行按「待审核」显示，不冻结。
- 每次修改、通过都写一条只追加的记录。
- 修改 / 审核和所有国内仓写入一样先过数据库写入保护（require_writable_database），再靠
  packing-fee-edit / packing-fee-review 权限把关（和耗材维护一致）。
"""

from collections import defaultdict
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.modules.pmc_domestic.packing_fee import CENT, SHANGHAI, PackingPrices, business_day
from app.modules.pmc_domestic.packing_models import PackingOrder, now
from app.modules.pmc_domestic.packing_service import conflict, missing, require_writable_database
from app.modules.pmc_domestic.packing_users import user_names
from app.modules.pmc_domestic.warehouse_models import (
    PackingBoxLine,
    PackingBoxSet,
    PackingFeeReview,
    PackingFeeReviewEvent,
)
from app.modules.pmc_domestic.warehouse_schemas import (
    FeeAmountsRead,
    FeeApproveCommand,
    FeeApproveRead,
    FeeEditCommand,
    FeeEventRead,
    FeeEvents,
    FeeLineRead,
    FeeList,
    FeeQuery,
    FeeRowRead,
    FeeSummaryRead,
)

PAGE = "action:pmc:domestic-warehouse-board"
VIEW_PERMISSION = f"{PAGE}:packing-fee-view"
EDIT_PERMISSION = f"{PAGE}:packing-fee-edit"
REVIEW_PERMISSION = f"{PAGE}:packing-fee-review"


def _cent(value: Decimal | None) -> Decimal | None:
    return None if value is None else Decimal(value).quantize(CENT, ROUND_HALF_UP)


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _num(value) -> str:
    return format(Decimal(value).normalize(), "f")


def month_range(month: str) -> tuple[datetime, datetime]:
    year, mon = (int(x) for x in month.split("-"))
    start = date(year, mon, 1)
    end = date(year + (mon == 12), mon % 12 + 1, 1)
    return (
        datetime.combine(start, time.min, SHANGHAI),
        datetime.combine(end, time.min, SHANGHAI),
    )


class PackingFeeReviewService:
    def __init__(self, session: Session):
        self.session = session

    # ---- read -------------------------------------------------------------------------------

    def _orders(self, month: str, accounts: frozenset[str], ids=None):
        query = (
            select(PackingOrder, PackingBoxSet)
            .join(PackingBoxSet, PackingBoxSet.order_id == PackingOrder.id)
            .where(
                PackingOrder.status == "approved",
                PackingOrder.source_account_ref.in_(accounts),
                PackingBoxSet.completed_at.is_not(None),
            )
            .order_by(PackingBoxSet.completed_at.desc(), PackingOrder.pk)
        )
        if ids is not None:
            query = query.where(PackingOrder.id.in_(ids))
        else:
            start, end = month_range(month)
            query = query.where(
                PackingBoxSet.completed_at >= start, PackingBoxSet.completed_at < end
            )
        return self.session.execute(query).all()

    def _rows(self, pairs) -> list[FeeRowRead]:
        if not pairs:
            return []
        set_ids = [box.id for _, box in pairs]
        lines: dict[UUID, list] = defaultdict(list)
        for line in self.session.scalars(
            select(PackingBoxLine)
            .where(PackingBoxLine.box_set_id.in_(set_ids))
            .order_by(PackingBoxLine.line_no)
        ):
            lines[line.box_set_id].append(line)
        reviews = {
            r.order_id: r
            for r in self.session.scalars(
                select(PackingFeeReview).where(
                    PackingFeeReview.order_id.in_([o.id for o, _ in pairs])
                )
            )
        }
        prices = PackingPrices(self.session)
        names = user_names(
            self.session,
            [x for r in reviews.values() for x in (r.reviewed_by, r.updated_by)],
        )
        result = []
        for order, box in pairs:
            box_lines = lines[box.id]
            if not box_lines or any(line.packaging_mode is None for line in box_lines):
                continue  # 上线前装箱的旧单不计费
            result.append(self._row(order, box, box_lines, reviews.get(order.id), prices, names))
        return result

    def _row(self, order, box, box_lines, review, prices: PackingPrices, names) -> FeeRowRead:
        fee = prices.fee(box_lines, box.completed_at)
        day = business_day(box.completed_at)
        current = review is not None and review.box_set_version == box.version
        # 「退回」已取消（Rocky 2026-11-05）：0110 之前（5173 本地版本）留下的 returned
        # 记录按待审核显示
        state = review.state if current and review.state == "approved" else "pending"
        frozen = current and review.state == "approved"
        snap = review.snapshot if frozen else None
        if snap:
            system = FeeAmountsRead(
                material_fee=_cent(Decimal(snap["system"]["material_fee"]))
                if snap["system"]["material_fee"] is not None
                else None,
                labor_fee=_cent(Decimal(snap["system"]["labor_fee"]))
                if snap["system"]["labor_fee"] is not None
                else None,
                total=Decimal(snap["system"]["total"]) if snap["system"]["total"] else None,
            )
            reviewed = FeeAmountsRead(
                material_fee=Decimal(snap["reviewed"]["material_fee"]),
                labor_fee=Decimal(snap["reviewed"]["labor_fee"]),
                total=Decimal(snap["reviewed"]["total"]),
            )
            line_reads = [FeeLineRead.model_validate(x) for x in snap["lines"]]
            labor_price = Decimal(snap["labor_unit_price"]) if snap["labor_unit_price"] else None
            rate_month, estimated = snap["labor_rate_month"], snap["labor_estimated"]
            missing_reasons = snap["missing"]
            units = snap["packed_units"]
        else:
            line_reads, material_ok = self._lines(box_lines, prices, day)
            labor_price, rate_month, estimated = prices.labor_for(day.strftime("%Y-%m"))
            units = fee.packed_units
            material = _cent(fee.material_fee) if material_ok else None
            labor = _cent(labor_price * units) if labor_price is not None else None
            system = FeeAmountsRead(
                material_fee=material,
                labor_fee=labor,
                total=fee.total,
            )
            adj_m = review.adjusted_material_fee if current else None
            adj_l = review.adjusted_labor_fee if current else None
            r_m = adj_m if adj_m is not None else material
            r_l = adj_l if adj_l is not None else labor
            reviewed = FeeAmountsRead(
                material_fee=r_m,
                labor_fee=r_l,
                total=_cent(r_m + r_l) if r_m is not None and r_l is not None else None,
            )
            missing_reasons = list(fee.missing)
        adj_m = review.adjusted_material_fee if current else None
        adj_l = review.adjusted_labor_fee if current else None
        blocked = []
        if not frozen:
            if adj_m is None and "MATERIAL_PRICE_MISSING" in missing_reasons:
                blocked.append("MATERIAL_PRICE_MISSING")
            if adj_l is None and labor_price is None:
                blocked.append("LABOR_RATE_MISSING")
            elif adj_l is None and estimated:
                blocked.append("LABOR_RATE_ESTIMATED")
        else:
            blocked.append("ALREADY_APPROVED")
        return FeeRowRead(
            order_id=order.id,
            source_account_ref=order.source_account_ref,
            pk=order.pk,
            sku=order.sku,
            product_name=(order.snapshot_json or {}).get("product_name"),
            store_id=order.store_id,
            store_name=(order.snapshot_json or {}).get("store_name"),
            completed_at=box.completed_at,
            completed_date=day,
            box_set_version=box.version,
            boxes=sum(line.boxes for line in box_lines),
            packed_units=units,
            lines=line_reads,
            labor_unit_price=labor_price,
            labor_rate_month=rate_month,
            labor_estimated=estimated,
            priced_on=day,
            missing=missing_reasons,
            system=system,
            reviewed=reviewed,
            frozen=frozen,
            adjusted=adj_m is not None or adj_l is not None,
            adjusted_material_fee=adj_m,
            adjusted_labor_fee=adj_l,
            adjust_reason=review.adjust_reason if current else None,
            note=review.note if review is not None else None,
            state=state,
            stale=review is not None and not current,
            reviewed_by=names.get(review.reviewed_by, review.reviewed_by)
            if current and review.reviewed_by
            else None,
            reviewed_at=review.reviewed_at if current else None,
            updated_by=names.get(review.updated_by, review.updated_by) if review else None,
            can_approve=not blocked,
            approve_blocked=blocked,
        )

    def _lines(self, box_lines, prices: PackingPrices, day: date):
        reads, ok = [], True
        for line in box_lines:
            carton = (
                prices.materials.get(line.carton_material_id)
                if line.packaging_mode == "replaced"
                else None
            )
            bag = prices.materials.get(line.bag_material_id) if line.bag_material_id else None
            carton_price = prices.price_row(carton.id, day) if carton else None
            bag_price = prices.price_row(bag.id, day) if bag and line.bags_per_box else None
            fee = Decimal(0)
            line_ok = True
            if carton is not None:
                if carton_price is None:
                    line_ok = False
                else:
                    fee += carton_price.unit_price * line.boxes
            if bag is not None and line.bags_per_box:
                if bag_price is None:
                    line_ok = False
                else:
                    fee += bag_price.unit_price * line.bags_per_box * line.boxes
            ok = ok and line_ok
            reads.append(
                FeeLineRead(
                    line_no=line.line_no,
                    packaging_mode=line.packaging_mode,
                    size=f"{_num(line.length_cm)}×{_num(line.width_cm)}×{_num(line.height_cm)}",
                    boxes=line.boxes,
                    units_per_box=line.units_per_box,
                    carton_spec=carton.spec if carton else None,
                    carton_price=carton_price.unit_price if carton_price else None,
                    bag_spec=bag.spec if bag else None,
                    bag_price=bag_price.unit_price if bag_price else None,
                    bags_per_box=line.bags_per_box or 0,
                    material_fee=fee.quantize(Decimal("0.0001")) if line_ok else None,
                )
            )
        return reads, ok

    def list(self, q: FeeQuery, accounts, can_edit: bool, can_review: bool) -> FeeList:
        rows = self._rows(self._orders(q.month, accounts))
        keyword = q.keyword.strip().lower()
        if q.store_id:
            rows = [r for r in rows if r.store_id == q.store_id]
        if keyword:
            rows = [
                r
                for r in rows
                if keyword in r.pk.lower()
                or keyword in r.sku.lower()
                or keyword in (r.product_name or "").lower()
            ]
        summary = FeeSummaryRead()
        for r in rows:
            summary.orders += 1
            summary.packed_units += r.packed_units
            summary.system_total += r.system.total or 0
            summary.reviewed_total += r.reviewed.total or 0
            setattr(summary, r.state, getattr(summary, r.state) + 1)
            summary.unpriced += r.reviewed.total is None
            summary.adjusted += r.adjusted
            summary.estimated_blocked += "LABOR_RATE_ESTIMATED" in r.approve_blocked
        if q.state:
            rows = [r for r in rows if r.state == q.state]
        if q.flag == "unpriced":
            rows = [r for r in rows if r.reviewed.total is None]
        elif q.flag == "adjusted":
            rows = [r for r in rows if r.adjusted]
        elif q.flag == "estimated":
            rows = [r for r in rows if r.labor_estimated and not r.frozen]
        start = (q.page - 1) * q.page_size
        return FeeList(
            month=q.month,
            items=rows[start : start + q.page_size],
            total=len(rows),
            summary=summary,
            can_edit=can_edit,
            can_review=can_review,
        )

    def row(self, ident: UUID, accounts) -> FeeRowRead:
        rows = self._rows(self._orders("", accounts, ids=[ident]))
        if not rows:
            missing()
        return rows[0]

    def events(self, ident: UUID, accounts) -> FeeEvents:
        self.row(ident, accounts)
        rows = list(
            self.session.scalars(
                select(PackingFeeReviewEvent)
                .where(PackingFeeReviewEvent.order_id == ident)
                .order_by(PackingFeeReviewEvent.created_at.desc(), PackingFeeReviewEvent.id)
            )
        )
        names = user_names(self.session, (r.actor for r in rows))
        return FeeEvents(
            items=[
                FeeEventRead(
                    id=r.id,
                    action=r.action,
                    before=r.before,
                    after=r.after,
                    reason=r.reason,
                    actor=r.actor,
                    actor_name=names.get(r.actor, r.actor),
                    created_at=r.created_at,
                )
                for r in rows
            ]
        )

    # ---- write ------------------------------------------------------------------------------

    def _locked(self, ident: UUID, accounts, version: int):
        order = self.session.get(PackingOrder, ident)
        if order is None or order.source_account_ref not in accounts:
            missing()
        box = self.session.scalar(
            select(PackingBoxSet).where(PackingBoxSet.order_id == ident).with_for_update()
        )
        if box is None or box.completed_at is None:
            missing()
        if box.version != version:
            conflict("BOX_VERSION_CHANGED")
        review = self.session.get(PackingFeeReview, ident, with_for_update=True)
        return order, box, review

    @staticmethod
    def _state(review, box) -> dict:
        if review is None or review.box_set_version != box.version:
            return {
                "state": "pending",
                "adjusted_material_fee": None,
                "adjusted_labor_fee": None,
                "note": review.note if review is not None else None,
            }
        return {
            "state": review.state,
            "adjusted_material_fee": _text(review.adjusted_material_fee),
            "adjusted_labor_fee": _text(review.adjusted_labor_fee),
            "note": review.note,
        }

    def _event(self, ident, action, before, after, reason, actor):
        self.session.add(
            PackingFeeReviewEvent(
                order_id=ident,
                action=action,
                before=before,
                after=after,
                reason=reason,
                actor=actor,
            )
        )

    def edit(self, ident: UUID, cmd: FeeEditCommand, actor: str, accounts) -> FeeRowRead:
        require_writable_database(self.session)  # same write protection as every packing write
        _order, box, review = self._locked(ident, accounts, cmd.box_set_version)
        before = self._state(review, box)
        if before["state"] == "approved":
            conflict("FEE_ALREADY_APPROVED")
        note = (cmd.note or "").strip() or None
        if review is None:
            review = PackingFeeReview(order_id=ident, state="pending", updated_by=actor)
            self.session.add(review)
        else:
            # Not approved (checked above): a stale row from an earlier box version, or a legacy
            # 5173 "returned" row, becomes an ordinary pending row again; the frozen fields must
            # go with it or the packing_fee_approved CHECK would reject the row.
            review.state = "pending"
            review.snapshot = review.reviewed_by = review.reviewed_at = None
        review.box_set_version = box.version
        review.adjusted_material_fee = cmd.adjusted_material_fee
        review.adjusted_labor_fee = cmd.adjusted_labor_fee
        review.adjust_reason = cmd.reason.strip()
        review.note = note
        review.updated_by, review.updated_at = actor, now()
        after = {
            "state": review.state,
            "adjusted_material_fee": _text(cmd.adjusted_material_fee),
            "adjusted_labor_fee": _text(cmd.adjusted_labor_fee),
            "note": note,
        }
        if after == before:
            conflict("NO_CHANGE")
        self._event(ident, "edit", before, after, cmd.reason.strip(), actor)
        self.session.commit()
        return self.row(ident, accounts)

    def approve(self, cmd: FeeApproveCommand, actor: str, accounts) -> FeeApproveRead:
        require_writable_database(self.session)  # same write protection as every packing write
        approved, skipped = [], []
        for item in cmd.items:
            try:
                _order, box, review = self._locked(item.order_id, accounts, item.box_set_version)
            except ApiError as error:  # report per order, keep the batch going
                self.session.rollback()
                reason = error.details or {}
                skipped.append(
                    {"order_id": str(item.order_id), "reason": reason.get("reason", "NOT_FOUND")}
                )
                continue
            row = self.row(item.order_id, accounts)
            if not row.can_approve:
                self.session.rollback()
                skipped.append(
                    {"order_id": str(item.order_id), "reason": ",".join(row.approve_blocked)}
                )
                continue
            before = self._state(review, box)
            snapshot = {
                "system": {
                    "material_fee": _text(row.system.material_fee),
                    "labor_fee": _text(row.system.labor_fee),
                    "total": _text(row.system.total),
                },
                "reviewed": {
                    "material_fee": _text(row.reviewed.material_fee),
                    "labor_fee": _text(row.reviewed.labor_fee),
                    "total": _text(row.reviewed.total),
                },
                "lines": [line.model_dump(mode="json") for line in row.lines],
                "labor_unit_price": _text(row.labor_unit_price),
                "labor_rate_month": row.labor_rate_month,
                "labor_estimated": row.labor_estimated,
                "missing": row.missing,
                "packed_units": row.packed_units,
                "priced_on": row.priced_on.isoformat(),
            }
            if review is None:
                review = PackingFeeReview(order_id=item.order_id, updated_by=actor)
                self.session.add(review)
            elif review.box_set_version != box.version:
                review.adjusted_material_fee = review.adjusted_labor_fee = None
                review.adjust_reason = None
            at = now()
            review.state, review.box_set_version, review.snapshot = (
                "approved",
                box.version,
                snapshot,
            )
            review.reviewed_by, review.reviewed_at = actor, at
            review.updated_by, review.updated_at = actor, at
            self._event(
                item.order_id,
                "approve",
                before,
                {"state": "approved", "reviewed": snapshot["reviewed"]},
                None,
                actor,
            )
            self.session.commit()
            approved.append(item.order_id)
        return FeeApproveRead(approved=approved, skipped=skipped)


def frozen_fees(session: Session, boxes: dict[UUID, PackingBoxSet]) -> dict[UUID, dict]:
    """order id → approved snapshot, only while the box version still matches."""
    if not boxes:
        return {}
    rows = session.scalars(
        select(PackingFeeReview).where(
            PackingFeeReview.order_id.in_(list(boxes)),
            PackingFeeReview.state == "approved",
        )
    )
    return {
        r.order_id: {"state": r.state, "snapshot": r.snapshot}
        for r in rows
        if r.box_set_version == boxes[r.order_id].version
    }
