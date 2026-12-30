"""待创建货件 · 读侧：哪些打包单还有箱子没建 WFS 货件。

本地版 WfsService.rows，2026-12-08 搬到 main。

* 来源只有国内仓：惠州仓（16168）已审批、已点打包完成的打包单；箱子来自国内仓装箱。
* 已占用的箱子 = ``ops_wfs_box_holds`` 里的行（本地版还看旧草稿表，旧草稿不搬，Rocky 2026-12-08）。
* 不能建的原因：没点打包完成、缺店铺 / ItemID / MSKU、GTIN 不是 14 位数字、没有箱子。
* 打包完成满 ``PENDING_OVERDUE_DAYS`` 天还有箱子没建货件 → 标红（Rocky 2026-11-02，先固定
  3 天；被挡住的单也算，Rocky 2026-12-08）。
* 起算日 ``pending_from``（配置 ``WFS_PENDING_FROM``）：打包完成日期早于它的历史单不列入
  （Rocky 2026-12-08）。
只读，不调领星、不调 Walmart。
"""

from collections import defaultdict
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from sqlalchemy import String, cast, func, or_, select

from app.modules.data_pages.models import LingxingStoreDimension as Store
from app.modules.pmc_domestic.packing_models import PackingOrder
from app.modules.pmc_domestic.packing_service import missing
from app.modules.pmc_domestic.packing_users import user_names
from app.modules.pmc_domestic.warehouse_models import PackingBoxSet
from app.modules.pmc_domestic.warehouse_schemas import Strict, WarehouseOrderRead
from app.modules.pmc_domestic.warehouse_service import WarehouseService
from app.modules.pmc_wfs.creation_models import WfsBoxHold
from app.modules.pmc_wfs.holds import DOMESTIC_PACKING_WAREHOUSE_ID

PENDING_OVERDUE_DAYS = 3
BUSINESS_TZ = ZoneInfo("Asia/Shanghai")


class PendingFilter(Strict):
    store_id: str | None = Field(default=None, max_length=64)
    keyword: str = Field(default="", max_length=200)
    only_test: bool = False
    completed_from: date | None = None
    completed_to: date | None = None

    @field_validator("completed_to")
    @classmethod
    def completed_range(cls, value, info):
        start = info.data.get("completed_from")
        if value is not None and start is not None and value < start:
            raise ValueError("completed_to must be on or after completed_from")
        return value


class PendingRow(Strict):
    order: WarehouseOrderRead
    business_test: bool
    occupied_line_ids: list[UUID]
    available_line_ids: list[UUID]
    available_by_line: dict[UUID, int] = {}
    blocked_reasons: list[str]
    total_boxes: int = 0
    occupied_boxes: int = 0
    available_boxes: int = 0
    available_units: int = 0
    packed_days: int | None = None
    overdue: bool = False
    completed_by_name: str | None = None  # 点打包完成的人，显示姓名


class StoreOption(Strict):
    value: str
    label: str


class PendingOptions(Strict):
    stores: list[StoreOption]
    overdue_days: int = PENDING_OVERDUE_DAYS


def packed_days(completed_at: datetime | None, today: date) -> int | None:
    if completed_at is None:
        return None
    aware = completed_at if completed_at.tzinfo else completed_at.replace(tzinfo=ZoneInfo("UTC"))
    return (today - aware.astimezone(BUSINESS_TZ).date()).days


def _escape(word: str) -> str:
    return word.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class PendingReader:
    def __init__(
        self,
        session,
        accounts: frozenset[str],
        stores: frozenset[str] | None,
        pending_from: date | None = None,
    ):
        self.session, self.accounts, self.stores = session, accounts, stores
        self.pending_from = pending_from
        self.warehouse = WarehouseService(session)

    def query(self, q: PendingFilter):
        stmt = (
            select(PackingOrder)
            .join(PackingBoxSet, PackingBoxSet.order_id == PackingOrder.id)
            .where(
                PackingOrder.status == "approved",
                PackingOrder.snapshot_json["review_reason"].as_string().is_(None),
                PackingOrder.warehouse_id == DOMESTIC_PACKING_WAREHOUSE_ID,
                PackingOrder.source_account_ref.in_(self.accounts),
                PackingBoxSet.completed_at.is_not(None),
            )
        )
        if self.stores is not None:
            stmt = stmt.where(PackingOrder.store_id.in_(self.stores))
        if q.store_id:
            stmt = stmt.where(PackingOrder.store_id == q.store_id)
        if q.only_test:
            stmt = stmt.where(PackingOrder.business_test.is_(True))
        day = func.date(func.timezone("Asia/Shanghai", PackingBoxSet.completed_at))
        if self.pending_from is not None:
            stmt = stmt.where(day >= self.pending_from)
        if q.completed_from is not None:
            stmt = stmt.where(day >= q.completed_from)
        if q.completed_to is not None:
            stmt = stmt.where(day <= q.completed_to)
        if q.keyword.strip():
            pattern = f"%{_escape(q.keyword)}%"
            stmt = stmt.where(
                or_(
                    *[
                        column.ilike(pattern, escape="\\")
                        for column in (
                            PackingOrder.pk,
                            PackingOrder.sku,
                            PackingOrder.item_id,
                            cast(PackingOrder.snapshot_json["gtin"], String),
                            cast(PackingOrder.snapshot_json["msku"], String),
                        )
                    ]
                )
            )
        return stmt.order_by(PackingBoxSet.completed_at.desc(), PackingOrder.id)

    def order(self, ident: UUID, lock: bool = False) -> PackingOrder:
        row = self.warehouse.repo.order(ident, self.accounts, lock=lock)
        if (
            row is None
            or row.status != "approved"
            or row.snapshot_json.get("review_reason")
            or (self.stores is not None and row.store_id not in self.stores)
        ):
            missing()
        return row

    def detail(self, ident: UUID, lock: bool = False) -> PendingRow:
        """One approved packing order in scope, with its boxes and blocked reasons."""
        return self.rows([self.order(ident, lock=lock)])[0]

    def rows(self, orders: list[PackingOrder]) -> list[PendingRow]:
        if not orders:
            return []
        held = defaultdict(set)
        for hold in self.session.scalars(
            select(WfsBoxHold).where(WfsBoxHold.order_id.in_([o.id for o in orders]))
        ):
            held[hold.box_line_id].add(hold.box_ordinal)
        today = datetime.now(BUSINESS_TZ).date()
        result = []
        read = self.warehouse.read_rows(orders)
        names = user_names(self.session, (o.box_set.completed_by for o in read if o.box_set))
        # A listing may be published between packing and shipping. Never use an
        # unrelated store's MSKU, or silently substitute a different printed GTIN.
        from sqlalchemy import tuple_

        from app.modules.data_pages.models import WalmartListingDimension as Listing

        lookup = {}
        keys = [
            (r.source_account_ref, r.store_id, r.item_id)
            for r in orders
            if r.snapshot_json.get("check_listing")
        ]
        for start in range(0, len(keys), 500):
            for item in self.session.scalars(
                select(Listing).where(
                    tuple_(Listing.source_account_ref, Listing.store_id, Listing.item_id).in_(
                        keys[start : start + 500]
                    )
                )
            ):
                key = (item.source_account_ref, item.store_id, item.item_id)
                lookup[key] = item if key not in lookup else None
        for raw, order in zip(orders, read, strict=True):
            box = order.box_set
            reasons = []
            if not box or not box.completed_at:
                reasons.append("PACKING_NOT_COMPLETED")
            if raw.snapshot_json.get("check_listing"):
                listing = lookup.get((raw.source_account_ref, raw.store_id, raw.item_id))
                if (
                    not listing
                    or listing.standard_status != "PUBLISHED"
                    or listing.fulfillment_type not in ("1", "0")
                    or not listing.msku
                    or listing.gtin != order.gtin
                    or (listing.local_sku and listing.local_sku != order.sku)
                ):
                    reasons.append("LISTING_NOT_READY")
                else:
                    order = order.model_copy(update={"msku": listing.msku})
            if not order.store_id or not order.item_id or not order.msku:
                reasons.append("IDENTITY_MISSING")
            gtin = order.gtin or ""
            if len(gtin) != 14 or not gtin.isascii() or not gtin.isdigit():
                reasons.append("GTIN_INVALID")
            lines = box.lines if box else []
            if not lines:
                reasons.append("BOXES_REQUIRED")
            free = {line.id: max(0, line.boxes - len(held[line.id])) for line in lines}
            used = [line.id for line in lines if held[line.id]]
            unplaced = sum(free.values())
            days = packed_days(box.completed_at if box else None, today)
            result.append(
                PendingRow(
                    order=order,
                    business_test=raw.business_test,
                    occupied_line_ids=used,
                    available_by_line=free if not reasons else {},
                    available_line_ids=[i for i, n in free.items() if n] if not reasons else [],
                    blocked_reasons=reasons,
                    total_boxes=sum(line.boxes for line in lines),
                    occupied_boxes=sum(line.boxes - free[line.id] for line in lines),
                    available_boxes=unplaced if not reasons else 0,
                    available_units=(
                        sum(free[line.id] * line.units_per_box for line in lines)
                        if not reasons
                        else 0
                    ),
                    packed_days=days,
                    overdue=days is not None and days >= PENDING_OVERDUE_DAYS and unplaced > 0,
                    completed_by_name=(
                        names.get(box.completed_by, box.completed_by)
                        if box and box.completed_by
                        else None
                    ),
                )
            )
        return result

    def open_rows(self, q: PendingFilter) -> list[PendingRow]:
        """待创建 = 还有箱子没建货件的打包单（被挡住的也列出来，写明原因）。"""
        orders = list(self.session.scalars(self.query(q)))
        return [
            row
            for row in self.rows(orders)
            if row.available_boxes > 0 or (row.blocked_reasons and row.occupied_boxes == 0)
        ]

    def options(self) -> PendingOptions:
        """店铺下拉：和国内仓筛选同一个店铺维度（dim_lingxing_stores）。"""
        name = func.nullif(func.trim(Store.store_name), "")
        stmt = (
            select(Store.store_id, func.count(func.distinct(name)), func.max(name))
            .where(Store.source_account_ref.in_(self.accounts), func.trim(Store.store_id) != "")
            .group_by(Store.store_id)
            .order_by(Store.store_id)
        )
        if self.stores is not None:
            stmt = stmt.where(Store.store_id.in_(self.stores))
        values = {
            store_id: (label if count == 1 and label else store_id)
            for store_id, count, label in self.session.execute(stmt).all()
        }
        return PendingOptions(
            stores=[StoreOption(value=k, label=v) for k, v in sorted(values.items())]
        )
