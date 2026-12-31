"""Manual monthly expenses. One revision, recalculation and audit in one transaction."""

import hashlib
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import SampleFeeEntry as Entry
from ..models import SettlementProfitItemMonth
from ..models import SettlementReconcileStorePeriod as Period
from ..order_review.calc import month_is_closed
from . import review, service
from .sample_allocation import SNAPSHOT, current
from .service import StoreMonthError


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    store_id: str = Field(pattern=r"^[0-9]{1,32}$")
    bill_month: date

    @field_validator("bill_month")
    @classmethod
    def first(cls, value: date) -> date:
        if value.day != 1:
            raise ValueError("账单月请使用当月一日")
        return value


class Revoke(Scope):
    version: int = Field(ge=1, strict=True)
    reason: str = Field(min_length=1, max_length=500)


class Save(Scope):
    version: int = Field(ge=0, strict=True)
    amount: Decimal = Field(ge=0, max_digits=18, decimal_places=4, allow_inf_nan=False)
    currency_code: Literal["CNY", "USD"]
    reason: str = Field(default="", max_length=500)


class Revision(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    version: int
    amount: Decimal
    currency_code: str
    reason: str
    actor: str
    created_at: datetime
    revoked: bool


class Ledger(Scope):
    history: list[Revision]
    locked: bool
    status: Literal[
        "empty", "revoked", "pending_sales", "pending_fx", "pending_recalc", "allocated"
    ]
    allocated_usd: str | None = None
    allocated_cny: str | None = None
    replayed: bool = False


def locked(db: Session, scope: Scope) -> bool:
    if month_is_closed(db, store_id=scope.store_id, bill_month=scope.bill_month):
        return True
    return any(
        db.scalar(
            select(model.id)
            .where(
                model.store_id == scope.store_id,
                model.bill_month == scope.bill_month,
                model.frozen_at.is_not(None),
            )
            .limit(1)
        )
        is not None
        for model in (Period, SettlementProfitItemMonth)
    )


def ledger(db: Session, scope: Scope) -> Ledger:
    history = list(
        db.scalars(
            select(Entry)
            .where(Entry.store_id == scope.store_id, Entry.bill_month == scope.bill_month)
            .order_by(Entry.version.desc())
        )
    )
    result = Ledger(
        store_id=scope.store_id,
        bill_month=scope.bill_month,
        locked=locked(db, scope),
        history=[Revision.model_validate(row) for row in history],
        status="empty",
    )
    if not history:
        return result
    if history[0].revoked:
        result.status = "revoked"
        return result
    snapshots = list(
        db.scalars(
            select(Period.detail[SNAPSHOT]).where(
                Period.store_id == scope.store_id, Period.bill_month == scope.bill_month
            )
        )
    )
    result.status = "pending_recalc"
    if snapshots and all(
        d and d["version"] == history[0].version and d["status"] == snapshots[0]["status"]
        for d in snapshots
    ):
        result.status = snapshots[0]["status"]
        if result.status == "allocated":
            result.allocated_usd = str(-sum(Decimal(d["sample_fee_usd"]) for d in snapshots))
            result.allocated_cny = str(-sum(Decimal(d["sample_fee_cny"]) for d in snapshots))
    return result


def change(
    db: Session, payload: Save | Revoke, actor: str, token: str, entry_id: UUID | None = None
) -> Ledger:
    store, month = payload.store_id, payload.bill_month
    if not token.strip():
        raise StoreMonthError(422, "VALIDATION_ERROR", "请求编号不能为空")
    digest = hashlib.sha256(f"{entry_id}:{payload.model_dump_json()}".encode()).hexdigest()
    try:
        replay = db.scalar(select(Entry).where(Entry.idempotency_key == token))
        if replay:
            if replay.request_hash != digest or replay.actor != actor:
                raise StoreMonthError(409, "IDEMPOTENCY_KEY_CONFLICT", "重复请求参数不同")
            return ledger(db, payload).model_copy(update={"replayed": True})
        review._lock_month(db, store, month)
        if locked(db, payload):
            raise StoreMonthError(409, "MONTH_CLOSED", "已结账或冻结")
        last = current(db, store, month)
        if payload.version != (last.version if last else 0):
            raise StoreMonthError(409, "SAMPLE_VERSION", "费用已经更新，请刷新")
        if isinstance(payload, Revoke):
            if last is None or last.revoked or entry_id != last.id:
                raise StoreMonthError(409, "SAMPLE_VERSION", "只能撤销当前生效记录")
            amount, currency = last.amount, last.currency_code
        else:
            amount, currency = payload.amount, payload.currency_code
        if not any(
            o.store_id == store and o.has_periods
            for o in service.stores(db, bill_month=month).items
        ):
            raise StoreMonthError(422, "SAMPLE_PERIOD", "该店当月无账期")
        db.add(
            Entry(
                store_id=store,
                bill_month=month,
                version=payload.version + 1,
                amount=amount,
                currency_code=currency,
                reason=payload.reason,
                actor=actor,
                revoked=isinstance(payload, Revoke),
                previous_id=last.id if last else None,
                idempotency_key=token,
                request_hash=digest,
            )
        )
        db.flush()
        if review._recalc_in_transaction(db, store, month) not in ("calculated", "unchanged"):
            raise StoreMonthError(409, "SAMPLE_PERIOD", "账期已改变，请刷新后重试")
        result = ledger(db, payload)
        db.commit()
        return result
    except IntegrityError as exc:
        db.rollback()
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) in {
            "uq_sample_fee_request",
            "uq_sample_fee_version",
        }:
            raise StoreMonthError(409, "SAMPLE_VERSION", "费用已经更新，请刷新") from None
        raise
    except Exception:
        db.rollback()
        raise
