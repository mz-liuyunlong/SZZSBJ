"""Store-scoped immutable manual entries and independently rebuildable shipment facts."""

import json
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import DateTime, String, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Mapped, mapped_column

from app.core.api import ApiError
from app.db.base import Base
from app.modules.data_pages.models import LingxingStoreDimension as Store
from app.modules.pmc_domestic.packing_service import conflict, require_writable_database
from app.modules.pmc_wfs.store_defaults import ReturnAddress, Strict

STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI "
    "MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)


class Manual(Base):
    """Append-only. This row is also the audit event for a successful creation."""

    __tablename__ = "evt_wfs_address_added"
    account: Mapped[str] = mapped_column(String(128), primary_key=True)
    store_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    address_id: Mapped[UUID] = mapped_column(primary_key=True)
    address: Mapped[dict] = mapped_column(JSONB)
    actor_uid: Mapped[str] = mapped_column(String(128))
    request_id: Mapped[str] = mapped_column(String(128))
    version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Usage(Base):
    __tablename__ = "fact_wfs_address_usage"
    account: Mapped[str] = mapped_column(String(128), primary_key=True)
    store_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    shipment_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    address_id: Mapped[UUID]
    address: Mapped[dict] = mapped_column(JSONB)
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    run_id: Mapped[str] = mapped_column(String(80))


class Address(ReturnAddress):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    @field_validator("state_code")
    @classmethod
    def valid_state(cls, v):
        if v not in STATES:
            raise ValueError("Invalid US state")
        return v


class NewAddress(Address):
    source_account_ref: str = Field(min_length=1, max_length=128)
    store_id: str = Field(min_length=1, max_length=64)


class Candidate(Strict):
    address_id: UUID
    address: Address
    use_count: int
    last_used_at: datetime | None


class Results(Strict):
    items: list[Candidate]
    total: int
    synced_at: datetime | None
    first_used_at: datetime | None
    last_used_at: datetime | None


def identity(account, sid, address):
    fields = [" ".join((v or "").upper().split()) for _, v in sorted(address.items())]
    return uuid5(NAMESPACE_URL, json.dumps([account, sid, *fields]))


def authorize(reader, account, sid):
    if (
        not sid
        or sid == "*"
        or account not in reader.accounts
        or reader.stores is not None
        and sid not in reader.stores
        or not reader.session.scalar(
            select(Store.id).where(
                Store.source_account_ref == account,
                Store.store_id == sid,
                or_(Store.platform_code == "walmart", Store.platform_code_raw == "10008"),
            )
        )
    ):
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)


def candidates(reader, account, sid, keyword="", page=1, size=50, ident=None):
    authorize(reader, account, sid)
    db = reader.session

    def scoped(stmt, model):
        stmt = stmt.where(model.account == account, model.store_id == sid)
        return stmt.where(model.address_id == ident) if ident else stmt

    history = scoped(
        select(Usage.address_id, Usage.address, func.count(), func.max(Usage.used_at))
        .group_by(Usage.address_id, Usage.address)
        .order_by(func.max(Usage.used_at)),
        Usage,
    )
    entries = {}
    for key, address, count, last in db.execute(history):
        entries[key] = Candidate(
            address_id=key,
            address=address,
            use_count=count + (entries[key].use_count if key in entries else 0),
            last_used_at=last,
        )
    for row in db.scalars(scoped(select(Manual).order_by(Manual.created_at.desc()), Manual)):
        if row.address_id in entries:
            entries[row.address_id].address = Address.model_validate(row.address)
        else:
            entries[row.address_id] = Candidate(
                address_id=row.address_id, address=row.address, use_count=0, last_used_at=None
            )
    items = [
        e
        for e in entries.values()
        if keyword.strip().casefold()
        in " ".join(e.address.model_dump(exclude_none=True).values()).casefold()
    ]
    items.sort(
        key=lambda e: (e.use_count, e.last_used_at or datetime.min.replace(tzinfo=UTC)),
        reverse=True,
    )
    start, end, sync = db.execute(
        scoped(
            select(func.min(Usage.used_at), func.max(Usage.used_at), func.max(Usage.synced_at)),
            Usage,
        )
    ).one()
    return Results(
        items=items[(page - 1) * size : page * size],
        total=len(items),
        synced_at=sync,
        first_used_at=start,
        last_used_at=end,
    )


def add(reader, body, actor, request_id):
    db = reader.session
    require_writable_database(db)
    account, sid = body.source_account_ref, body.store_id
    authorize(reader, account, sid)
    data = body.model_dump(exclude={"source_account_ref", "store_id"}, exclude_none=True)
    key = identity(account, sid, data)
    try:
        db.execute(
            insert(Manual)
            .values(
                account=account,
                store_id=sid,
                address_id=key,
                address=data,
                actor_uid=actor,
                request_id=request_id,
                version=1,
                created_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing()
        )
        result = candidates(reader, account, sid, ident=key).items[0]
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def verify_selection(reader, sid, cmd):
    found = candidates(reader, cmd.source_account_ref, sid, ident=cmd.address_id).items
    if not found or found[0].address.model_dump() != cmd.return_address.model_dump():
        conflict("WFS_ADDRESS_CHANGED")
