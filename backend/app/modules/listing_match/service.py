"""Cross-store listing operations. Business scope is enforced at enqueue AND execution."""

import re
from decimal import ROUND_DOWN, Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from app.core.api import ApiError, ErrorCode
from app.core.auth import Principal
from app.core.permissions import has_permission
from app.integrations.walmart.gateway import reviewed_store_id_map
from app.modules.data_pages.models import LingxingStoreDimension as Store
from app.modules.data_pages.models import ListingArchiveState as Archive
from app.modules.data_pages.models import ListingManagementCurrentMart as Listing
from app.modules.data_pages.models import WalmartListingDimension as Dim
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.sku_detail.models import LingxingSkuProductInfoCurrent as Pack

from .models import Match

ACTION = "action:products:listing-management:cross-sell"
PAGE = "page:products:listing-management:view"


def require(ok):
    if not ok:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)


def valid(ok):
    if not ok:
        raise ApiError(code=ErrorCode.INVALID_REQUEST, status_code=409)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Selection(Strict):
    ids: list[UUID] = Field(min_length=1, max_length=200)


class Retry(Selection):
    confirmed: Literal[True]


def refresh_for_retry(access, job):
    if job.feed_id:
        return
    account, rows, catalog = source_rows(access, [job.listing_id])
    row = rows[job.listing_id]
    valid(
        (account, row.store_id, row.item_id, row.local_sku)
        == (job.source_account_ref, job.source_id, job.item_id, job.sku)
    )
    valid(
        catalog[row.store_id][0] == job.source_code
        and catalog.get(job.target_id, (None,))[0] == job.target_code
    )
    try:
        fresh = snapshot(access.db, row)
    except DimensionError as exc:
        raise ApiError(code=ErrorCode.INVALID_REQUEST, status_code=409) from exc
    valid(fresh["gtin"] == job.gtin and fresh["source_msku"] == job.snapshot["source_msku"])
    if fresh != job.snapshot:
        job.event("重新确认源商品资料")
        job.history[-1]["previous_snapshot"] = job.snapshot
        job.snapshot = fresh


def price_ending(value: Decimal) -> Decimal:
    if int(value * 100) % 10 != 9:
        raise ValueError("售价小数第二位须为 9")
    return value


Price = Annotated[
    Decimal, Field(gt=0, max_digits=10, decimal_places=2), AfterValidator(price_ending)
]


class Line(Strict):
    listing_id: UUID
    msku: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,50}$")
    price: Price
    quantity: int = Field(ge=1, le=99999, strict=True)
    overrides: dict[str, Price] = Field(default_factory=dict, max_length=50)
    item_id: str
    sku: str
    source_id: str
    destinations: dict[str, str] = Field(max_length=50)


class Submit(Strict):
    batch_id: UUID
    lines: list[Line] = Field(min_length=1, max_length=200)
    targets: list[str] = Field(min_length=1, max_length=50)
    confirmed: Literal[True]


def principal(db, uid):
    require(uid.isdecimal() and int(uid) > 0)
    repo = RbacRepository(db)
    user = repo.get_user(int(uid))
    require(user and user["is_active"])
    keys = repo.permissions_for_roles(repo.user_role_keys(int(uid)))
    return Principal(uid, frozenset(keys), user["is_super_admin"])


class Access:
    def __init__(self, db, user, accounts):
        self.db = db
        self.user = user
        self.accounts = accounts
        require(user.user_id.isdecimal() and all(has_permission(user, k) for k in (PAGE, ACTION)))
        self.stores = (
            {"*"}
            if "*" in user.permissions
            else RbacRepository(db).resolve_business_scope(user, scope_type="store")
        )
        require(self.stores)

    def scope(self, stmt):
        stmt = stmt.where(Match.source_account_ref.in_(self.accounts))
        if "*" not in self.stores:
            stmt = stmt.where(Match.source_id.in_(self.stores), Match.target_id.in_(self.stores))
        return stmt

    def catalog(self, account):
        require(account in self.accounts)
        stmt = select(Store).where(
            Store.source_account_ref == account,
            Store.platform_code == "walmart",
            Store.is_sync.is_(True),
        )
        if "*" not in self.stores:
            stmt = stmt.where(Store.store_id.in_(self.stores))
        mapping = reviewed_store_id_map()
        result = {}
        for row in self.db.scalars(stmt):
            code = mapping.get(row.store_id)
            if code:
                valid(row.store_id not in result)
                result[row.store_id] = (code, row.store_name or code)
        return result


def check_scope(db, job):
    user = principal(db, job.actor_id)
    access = Access(db, user, require_source_account_scope(user, None, db))
    catalog = access.catalog(job.source_account_ref)
    for sid, code in [(job.source_id, job.source_code), (job.target_id, job.target_code)]:
        require(sid in catalog and catalog[sid][0] == code)

    return access


def source_rows(access, ids):
    stmt = (
        select(Listing)
        .outerjoin(Archive, Archive.listing_id == Listing.id)
        .where(
            Listing.source_account_ref.in_(access.accounts),
            Listing.id.in_(ids),
            Archive.is_archived.is_not(True),
        )
    )
    rows = {x.id: x for x in access.db.scalars(stmt)}
    require(len(rows) == len(ids) and len({x.source_account_ref for x in rows.values()}) == 1)
    account = next(iter(rows.values())).source_account_ref
    cat = access.catalog(account)
    require(all(x.store_id in cat for x in rows.values()))
    return account, rows, cat


def pack_count(title):
    match = re.search(r"\b(\d{1,5})[ -]*(?:pack|pcs|count|ct|pieces?)\b", title or "", re.I)
    return int(match[1]) if match else None


class DimensionError(ValueError):
    """Only operator-facing dimension messages may be stored in the task history."""


def dimension_inches(cm: Decimal | str) -> float:
    # Truncate once, directly from centimeters. Never round at an intermediate precision.
    inches = Decimal(cm) / Decimal("2.54")
    truncated = inches.quantize(Decimal("0.1"), rounding=ROUND_DOWN)
    if truncated <= 0:
        raise DimensionError("尺寸换算后为 0 英寸，请在产品管理核实长、宽、高")
    return float(truncated)


def dimensions_cm(product):
    # Never mix axes from different units of sale or substitute shipping cartons.
    for dims in (
        (product.package_length_cm, product.package_width_cm, product.package_height_cm),
        (product.product_length_cm, product.product_width_cm, product.product_height_cm),
    ):
        if all(x is not None and Decimal(x).is_finite() and x > 0 for x in dims):
            dimension_inches(min(dims))  # Fail before queuing if any axis truncates to zero.
            return dims
    raise DimensionError("请在产品管理补充完整的包装尺寸或产品尺寸（长、宽、高，cm）")


def snapshot(db, row):
    def where(t):
        return (
            t.source_account_ref == row.source_account_ref,
            t.store_id == row.store_id,
            t.item_id == row.item_id,
        )

    dim = db.scalar(select(Dim).where(*where(Dim)))
    pack = db.scalars(
        select(Pack)
        .where(
            Pack.source_account_ref == row.source_account_ref,
            Pack.lingxing_sku_code == row.local_sku,
            Pack.provider == "lingxing",
        )
        .limit(2)
    ).all()
    if not pack:
        raise DimensionError("请在产品管理补充 SKU 资料、毛重和完整包装尺寸或产品尺寸")
    valid(
        dim
        and dim.local_sku == row.local_sku
        and dim.msku == row.msku
        and row.msku
        and len(pack) == 1
    )
    valid(dim.gtin and re.fullmatch(r"\d{14}", dim.gtin) and (not row.gtin or dim.gtin == row.gtin))
    p = pack[0]
    measures = [p.product_gross_weight_g, *dimensions_cm(p)]
    valid(p.product_gross_weight_g and p.product_gross_weight_g > 0)
    return dict(
        source_msku=dim.msku,
        title=dim.title,
        brand=dim.brand,
        image=dim.picture_url,
        gtin=dim.gtin,
        measures=list(map(str, measures)),
    )


def preview(access, ids):
    account, rows, cat = source_rows(access, ids)
    items = [r.item_id for r in rows.values()]
    gtins = [r.gtin for r in rows.values() if r.gtin]
    seen = set()
    for t in (Listing, Dim):
        for sid, item, g in access.db.execute(
            select(t.store_id, t.item_id, t.gtin).where(
                t.source_account_ref == account,
                t.store_id.in_(cat),
                or_(t.item_id.in_(items), t.gtin.in_(gtins)),
            )
        ):
            seen.update([(sid, item), (sid, g)])
    for sid, item, g in access.db.execute(
        access.scope(select(Match.target_id, Match.item_id, Match.gtin)).where(
            Match.source_account_ref == account,
            Match.status.not_in(["released", "skipped"]),
            or_(Match.item_id.in_(items), Match.gtin.in_(gtins)),
        )
    ):
        seen.update([(sid, item), (sid, g)])
    return [
        dict(
            id=sid,
            code=code,
            name=name,
            skip=[
                str(r.id)
                for r in rows.values()
                if sid == r.store_id
                or (sid, r.item_id) in seen
                or (r.gtin and (sid, r.gtin) in seen)
            ],
        )
        for sid, (code, name) in sorted(cat.items(), key=lambda x: x[1][0])
    ]


def submit(access, payload):
    db = access.db
    lines = payload.lines
    ids = [x.listing_id for x in lines]
    targets = payload.targets
    valid(len(set(targets)) == len(targets) and len(targets) * len(lines) <= 1000)
    account, rows, cat = source_rows(access, ids)
    require(set(targets) <= cat.keys())
    user = RbacRepository(db).get_user(int(access.user.user_id))
    require(user and user["is_active"])
    skipped = {s["id"]: set(s["skip"]) for s in preview(access, ids)}
    count = 0
    used = set()
    for line in sorted(lines, key=lambda x: str(x.listing_id)):
        row = rows[line.listing_id]
        valid(
            (line.sku, line.item_id, line.source_id) == (row.local_sku, row.item_id, row.store_id)
            and line.sku
            and line.overrides.keys() <= line.destinations.keys() <= set(targets)
            and all(cat[sid][0] == code for sid, code in line.destinations.items())
        )
        problem = "请在产品管理核实 SKU、GTIN 和毛重后重新提交"
        try:
            snap = snapshot(db, row)
        except DimensionError as exc:
            snap = None
            problem = str(exc)
        except ApiError:
            snap = None
        for sid in sorted(targets):
            # A skipped item becoming available after preview must not silently expand consent.
            skip = sid not in line.destinations or str(row.id) in skipped[sid]
            if not skip:
                valid((sid, line.msku) not in used)
                used.add((sid, line.msku))
            reason = "已有商品、任务或同店，已跳过" if skip else ""
            if not snap and not skip:
                reason = problem
            status = "skipped" if skip else ("running" if snap else "released")
            data = dict(
                batch_id=payload.batch_id,
                actor_id=access.user.user_id,
                actor_name=user["display_name"] or user["username"],
                source_account_ref=account,
                listing_id=row.id,
                source_id=row.store_id,
                target_id=sid,
                source_code=cat[row.store_id][0],
                target_code=cat[sid][0],
                item_id=row.item_id,
                sku=line.sku,
                msku=line.msku,
                price=line.overrides.get(sid, line.price),
                quantity=line.quantity,
                gtin=snap["gtin"] if snap else "",
                snapshot=snap or {},
                status=status,
                reason=reason,
            )
            inserted = db.scalar(
                insert(Match).values(**data).on_conflict_do_nothing().returning(Match.id)
            )
            if inserted and status == "running":
                count += 1
            if not inserted and status == "running":
                data.update(status="skipped", reason="目标商品或 MSKU 已有任务")
                db.execute(insert(Match).values(**data).on_conflict_do_nothing())
    db.commit()
    return dict(queued=count, batch_id=payload.batch_id)
