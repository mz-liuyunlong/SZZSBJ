"""Amount edits use immutable source amounts, an append-only ledger and a current projection."""

from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.core.config import get_settings
from app.modules.settlement_profit.order_review.calc import month_is_closed
from app.modules.walmart_bills.models import WalmartBillPeriod
from app.modules.wfs_fees.attribution import Share, split_amount
from app.modules.wfs_fees.models import SUPERSEDED_BY_KEY, AmountVersion, WalmartWfsFeeLine
from app.modules.wfs_fees.period_read import allowed_stores, read_periods
from app.modules.wfs_fees.service import SOURCE_REF, WfsFeeService, lock_store, utc_now

EDIT = "action:finance:wfs-fees:amount-edit"
type Money = Annotated[Decimal, Field(max_digits=18, decimal_places=4, allow_inf_nan=False)]


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    currency_code: Literal["USD"]
    amount: Money | None
    expected_version: int = Field(ge=0)


class Confirm(Target):
    reason: str = Field(min_length=1, max_length=500)
    evidence: str = Field(min_length=1, max_length=255)
    preview_token: str = Field(min_length=64, max_length=64)
    confirmed: Literal[True]


class Portion(BaseModel):
    line_id: UUID
    msku: str
    before: Decimal
    after: Decimal


class Preview(BaseModel):
    store_id: str
    report_key: str
    fee_type: str
    currency_code: Literal["USD"] = "USD"
    original: Decimal
    before: Decimal
    after: Decimal
    category_before: Decimal | None
    category_after: Decimal | None
    delta_before: Decimal | None
    delta_after: Decimal | None
    portions: list[Portion]
    preview_token: str = ""


class Record(BaseModel):
    version: int
    actor: str
    created_at: datetime
    reason: str
    evidence: str
    action: Literal["edit", "revoke"]
    preview: Preview


def _error(code: str, msg: str) -> ApiError:
    return ApiError(code=code, message=msg, status_code=409)


def _line(session: Session, actor: Principal, line_id: UUID) -> WalmartWfsFeeLine:
    from .reader import consistent_line

    stores = allowed_stores(session, actor, [])
    row = session.get(WalmartWfsFeeLine, line_id)
    if (
        not row
        or row.parent_line_id
        or not consistent_line(session, line_id)
        or row.source_account_ref != SOURCE_REF
        or (stores is not None and row.store_id not in stores)
    ):
        raise ApiError(code="WFS_FEE_LINE_NOT_FOUND", status_code=404)
    return row


def _record(entry: AmountVersion) -> Record:
    return Record(
        version=entry.version, actor=entry.actor, created_at=entry.created_at, **entry.payload
    )


def history(session: Session, actor: Principal, line_id: UUID) -> list[Record]:
    _line(session, actor, line_id)
    return [
        _record(e)
        for e in session.scalars(
            select(AmountVersion)
            .where(AmountVersion.line_id == line_id)
            .order_by(AmountVersion.version.desc())
        )
    ]


def preview(session: Session, row: WalmartWfsFeeLine, target: Target) -> Preview:
    from app.modules.wfs_fees.period_review import guard_edit

    guard_edit(session, row.store_id, row.report_key)
    if row.edit_version != target.expected_version:
        raise _error("STALE_VERSION", "金额已改变，请刷新后重新预览")
    if not row.report_key or row.missing_since or SUPERSEDED_BY_KEY in row.extra:
        raise _error("SOURCE_INCOMPLETE", "只能编辑已归期的有效原行")
    page = read_periods(
        session,
        stores=[row.store_id],
        keys=[row.report_key],
        month=None,
        status=None,
        page=1,
        page_size=1,
    )
    if not page.items:
        raise _error("STALE_VERSION", "账期已变化")
    period = page.items[0]
    if not period.bill_month or period.currency_code != "USD":
        raise _error("SOURCE_INCOMPLETE", "账期或币种待核实")
    if month_is_closed(
        session,
        store_id=row.store_id,
        bill_month=datetime.strptime(period.bill_month, "%Y-%m").date(),
    ):
        raise _error("MONTH_CLOSED", "已月结，禁止修改")
    if target.amount is None:
        if row.override_usd is None:
            raise _error("NO_EDIT", "当前没有可撤销的金额编辑")
        after = row.amount_usd
    else:
        if period.delta is None or period.missing_sources or period.status == "pending_period":
            raise _error("SOURCE_INCOMPLETE", "请先补齐账单和应到报表")
        after = target.amount.quantize(Decimal("0.0001"))
        if after == row.effective_usd and not row.edit_conflict:
            raise _error("NO_CHANGE", "金额没有变化")
    children = list(
        session.scalars(
            select(WalmartWfsFeeLine)
            .where(WalmartWfsFeeLine.parent_line_id == row.id)
            .order_by(WalmartWfsFeeLine.id)
        )
    )
    portions = []
    if children:
        if target.amount is None:
            amounts = [c.amount_usd for c in children]
        else:
            amounts = [
                value
                for _, value in split_amount(
                    after, [Share(weight=abs(c.amount_usd)) for c in children]
                )
            ]
        if len(amounts) != len(children) or sum(amounts) != after:
            raise _error("ALLOCATION_PENDING", "原分摊与报表不符，请先核实")
        portions = [
            Portion(line_id=c.id, msku=c.msku, before=c.effective_usd, after=value)
            for c, value in zip(children, amounts, strict=True)
        ]
    category = next(c for c in period.categories if c.fee_type == row.fee_type)
    change = after - row.effective_usd
    result = Preview(
        store_id=row.store_id,
        report_key=row.report_key,
        fee_type=row.fee_type,
        original=row.amount_usd,
        before=row.effective_usd,
        after=after,
        portions=portions,
        category_before=category.delta,
        category_after=None if category.delta is None else category.delta - change,
        delta_before=period.delta,
        delta_after=None if period.delta is None else period.delta - change,
    )
    # Include the full period, even when two categories changed in opposite directions.
    stamp = f"{row.id}|{row.updated_at}|{row.edit_version}|{target.amount is None}"
    result.preview_token = sha256(
        (stamp + result.model_dump_json() + period.model_dump_json()).encode()
    ).hexdigest()
    return result


def authorize_amount(actor: Principal, target: Target) -> None:
    from app.core.permissions import has_permission

    revoke = target.amount is None
    key = "action:finance:wfs-fees:amount-revoke" if revoke else EDIT
    if not has_permission(actor, key):
        raise ApiError(code="FORBIDDEN", status_code=403)
    if revoke:
        # No independent approval receipt is available in this flow.
        raise ApiError(code="WFS_APPROVAL_REQUIRED", status_code=403)


def preview_for(session: Session, actor: Principal, line_id: UUID, target: Target) -> Preview:
    authorize_amount(actor, target)
    return preview(session, _line(session, actor, line_id), target)


def save(
    session: Session, actor: Principal, line_id: UUID, body: Confirm, key: str, request_id: str
) -> Record:
    authorize_amount(actor, body)
    row = _line(session, actor, line_id)
    signature = sha256((str(line_id) + body.model_dump_json()).encode()).hexdigest()
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"),
        {"k": f"wfs-edit:{actor.user_id}:{key}"},
    )
    existing = session.scalar(
        select(AmountVersion).where(
            AmountVersion.actor == actor.user_id, AmountVersion.request_key == key
        )
    )
    if existing:
        if signature != existing.signature:
            raise _error("IDEMPOTENCY_KEY_REUSED", "相同请求编号不能用于不同编辑")
        return _record(existing)
    # Serialize concurrent edits of different lines in the same period before revalidation.
    lock_store(session, row.store_id)
    period_key = row.report_key
    locked = session.scalar(
        select(WalmartBillPeriod)
        .where(
            WalmartBillPeriod.source_account_ref == SOURCE_REF,
            WalmartBillPeriod.store_id == row.store_id,
            WalmartBillPeriod.report_key == period_key,
        )
        .with_for_update()
    )
    if not locked:
        raise _error("SOURCE_INCOMPLETE", "账期不存在")
    session.refresh(row, with_for_update=True)
    if row.report_key != period_key:
        raise _error("STALE_VERSION", "费用已重新归期")
    result = preview(session, row, body)
    if body.preview_token != result.preview_token:
        raise _error("STALE_VERSION", "预览已过期，请重新核对")
    revoke = body.amount is None
    row.override_usd = None if revoke else result.after
    row.edit_version += 1
    row.edit_conflict = False
    row.updated_at = utc_now()
    for portion in result.portions:
        child = session.get(WalmartWfsFeeLine, portion.line_id, with_for_update=True)
        if not child or child.parent_line_id != line_id:
            raise _error("STALE_VERSION", "分摊已变化")
        child.override_usd = None if revoke else portion.after
        child.updated_at = row.updated_at
    entry = AmountVersion(
        line_id=line_id,
        version=row.edit_version,
        actor=actor.user_id,
        request_key=key,
        request_id=request_id,
        signature=signature,
        payload={
            "action": "revoke" if revoke else "edit",
            "preview": result.model_dump(mode="json"),
            "reason": body.reason,
            "evidence": body.evidence,
        },
    )
    session.add(entry)
    session.flush()
    WfsFeeService(session, get_settings()).refresh_checks(row.store_id, {result.report_key})
    from app.modules.wfs_fees.period_review import refresh

    refresh(session, row.store_id, {result.report_key})
    record = _record(entry)
    session.commit()
    return record
