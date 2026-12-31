"""Period review state is derived from immutable events and the current financial snapshot."""

from datetime import date, datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.core.permissions import has_permission
from app.modules.settlement_profit.order_review.calc import month_is_closed
from app.modules.walmart_bills.models import WalmartBillLine, WalmartBillPeriod
from app.modules.wfs_fees.models import (
    AmountVersion,
    WalmartWfsFeeAdjustment,
    WalmartWfsFeeCheck,
    WalmartWfsFeeLine,
    WfsReviewEvent,
    WfsReviewRule,
    not_superseded,
)
from app.modules.wfs_fees.period_read import Period, allowed_stores, read_periods
from app.modules.wfs_fees.report_models import WalmartWfsReportJob
from app.modules.wfs_fees.service import (
    CHECK_TOLERANCE,
    SOURCE_REF,
    bill_fee_filter,
    lock_store,
    utc_now,
)

FIRST = "action:finance:wfs-fees:review1"
FINAL = "action:finance:wfs-fees:review2"
SYSTEM = "system:wfs"
CONFIRM = "action:finance:wfs-fees:period-confirm"
PASSED = {"first_passed", "final_passed"}


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    store_id: str = Field(pattern=r"^[0-9]{1,32}$")
    report_key: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=0)
    snapshot: str = Field(min_length=64, max_length=64)


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    items: list[Selection] = Field(min_length=1, max_length=100)
    stage: Literal["confirm", "first", "final"]
    decision: Literal["pass", "reject", "revert"]
    comment: str = Field(max_length=2000, default="")
    confirmed: Literal[True]

    @model_validator(mode="after")
    def validate_batch(self) -> "Command":
        if self.stage == "confirm" and (
            self.decision != "pass" or not self.comment or len(self.items) != 1
        ):
            raise ValueError("请逐期填写差异确认原因")
        if self.decision == "reject" and not self.comment:
            raise ValueError("退回需要填写原因")
        if len({(i.store_id, i.report_key) for i in self.items}) != len(self.items):
            raise ValueError("账期不能重复")
        return self


class Outcome(BaseModel):
    store_id: str
    report_key: str
    status: str | None = None
    error: str | None = None
    replayed: bool = False


class History(BaseModel):
    actor: str
    created_at: datetime
    version: int
    stage: str
    decision: str
    comment: str
    status: str
    rule_version: str
    currency_code: Literal["USD"] = "USD"
    delta: str | None


def active_rules(session: Session) -> list[WfsReviewRule]:
    return list(
        session.scalars(select(WfsReviewRule).where(WfsReviewRule.approved_at <= utc_now()))
    )


def rule_for(rules: list[WfsReviewRule], day: date | None) -> WfsReviewRule | None:
    if not day:
        return None
    matches = [
        r
        for r in rules
        if r.effective_from <= day and (not r.effective_to or day <= r.effective_to)
    ]
    if len(matches) > 1:
        raise ApiError(code="WFS_RULE_OVERLAP", status_code=409)
    return matches[0] if matches else None


def latest(session: Session, sid: str, key: str) -> WfsReviewEvent | None:
    return session.scalar(
        select(WfsReviewEvent)
        .where(WfsReviewEvent.store_id == sid, WfsReviewEvent.report_key == key)
        .order_by(WfsReviewEvent.version.desc())
        .limit(1)
    )


def history(session: Session, actor: Principal, sid: str, key: str) -> list[History]:
    allowed_stores(session, actor, [sid])
    return [
        History(actor=e.actor, created_at=e.created_at, version=e.version, **e.payload)
        for e in session.scalars(
            select(WfsReviewEvent)
            .where(WfsReviewEvent.store_id == sid, WfsReviewEvent.report_key == key)
            .order_by(WfsReviewEvent.version.desc())
        )
    ]


def covered(session: Session, p: Period) -> bool:
    # 只用已成功的结算报表区间证明覆盖，未覆盖的天数不能靠金额碰巧相等放行。
    start, end = p.period_start_date, p.period_end_date
    if not start or not end or end < start:
        return False
    job = WalmartWfsReportJob
    windows = session.execute(
        select(job.period_start, job.period_end, job.status)
        .where(
            job.source_account_ref == SOURCE_REF,
            job.store_id == p.store_id,
            job.report_type == "SETTLEMENT",
            job.period_start <= end,
            job.period_end >= start,
        )
        .order_by(job.period_start)
    )
    cursor = start
    for a, b, status in windows:
        if status in ("submitted", "queued", "pii_blocked"):
            return False
        if status in ("empty", "imported") and a <= cursor:
            cursor = max(cursor, b + timedelta(days=1))
    return cursor > end


def stamp(session: Session, p: Period, rule: WfsReviewRule) -> str:
    # 不把导入时间、文件编号或核实备注纳入签名，重传相同内容应保持结论。
    digest = sha256(
        str(
            (
                rule.rule_version,
                CHECK_TOLERANCE,
                p.bill_month,
                p.report_date,
                p.bill_amount,
                p.report_amount,
                p.status,
                p.period_start_date,
                p.period_end_date,
            )
        ).encode()
    )
    f = WalmartWfsFeeLine
    b = WalmartBillLine
    for row in session.execute(
        select(
            f.line_key,
            f.amount_usd,
            f.override_usd,
            f.edit_version,
            f.fee_type,
            f.attribution,
            f.gtin,
            f.msku,
            f.item_id,
            f.local_sku,
            f.edit_conflict,
        )
        .where(
            f.source_account_ref == SOURCE_REF,
            f.store_id == p.store_id,
            f.report_key == p.report_key,
            f.missing_since.is_(None),
            not_superseded(f.extra),
        )
        .order_by(f.line_key)
    ):
        digest.update(repr(tuple(row)).encode())
    for row in session.execute(
        select(b.line_key, b.amount, b.transaction_description)
        .where(
            b.source_account_ref == SOURCE_REF,
            b.store_id == p.store_id,
            b.report_key == p.report_key,
            b.delete_flag == 0,
            b.missing_since.is_(None),
            bill_fee_filter(),
        )
        .order_by(b.line_key)
    ):
        digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def annotate(
    session: Session, p: Period, rules: list[WfsReviewRule], actor: Principal | None
) -> None:
    rule = rule_for(rules, p.report_date)
    if not p.report_key or not p.bill_month:
        return
    if p.status in ("matched", "diff") and covered(session, p):
        p.confirmation_status = "auto_confirmed" if p.status == "matched" else "pending"
    if not rule:
        return
    p.rule_version = rule.rule_version
    p.review_status = "pending"
    event = latest(session, p.store_id, p.report_key)
    p.snapshot = stamp(session, p, rule)
    if event:
        p.review_version = event.version
        p.review_status = event.payload["status"]
        p.first_actor = event.payload["first_actor"]
        p.final_actor = event.payload["final_actor"]
        p.review_comment = event.payload["comment"]
        if p.review_status == "auto_first" or (
            p.review_status in PASSED and p.first_actor in (None, SYSTEM)
        ):
            p.review_status = "pending"
            p.first_actor = p.final_actor = None
        if (
            p.confirmation_status == "pending"
            and event.payload.get("confirmation_status") == "manual_confirmed"
            and event.payload["snapshot"] == p.snapshot
        ):
            p.confirmation_status = "manual_confirmed"
        p.changed_after_review = (
            p.review_status in PASSED and event.payload["snapshot"] != p.snapshot
        )
    p.closed = month_is_closed(
        session, store_id=p.store_id, bill_month=date.fromisoformat(p.bill_month + "-01")
    )
    if p.closed:
        p.blocker = "MONTH_CLOSED"
    elif p.changed_after_review:
        p.blocker = "CHANGED_AFTER_REVIEW"
    elif p.confirmation_status == "pending":
        p.blocker = "CONFIRMATION_REQUIRED"
    elif p.confirmation_status == "incomplete":
        p.blocker = "SOURCE_INCOMPLETE"
    else:
        p.blocker = None
    if not p.blocker and p.review_status == "first_passed":
        if p.unresolved:
            p.final_blocker = "ALLOCATION_PENDING"
        elif actor and not actor.is_super_admin and actor.user_id == p.first_actor:
            p.final_blocker = "SAME_REVIEWER"
        elif (
            actor
            and not actor.is_super_admin
            and session.scalar(
                select(AmountVersion.version)
                .join(WalmartWfsFeeLine, WalmartWfsFeeLine.id == AmountVersion.line_id)
                .where(
                    WalmartWfsFeeLine.store_id == p.store_id,
                    WalmartWfsFeeLine.report_key == p.report_key,
                    WalmartWfsFeeLine.source_account_ref == SOURCE_REF,
                    AmountVersion.actor == actor.user_id,
                )
                .limit(1)
            )
            is not None
        ):
            p.final_blocker = "EDITOR_CANNOT_FINALIZE"
        elif actor and has_permission(actor, FINAL):
            p.can_finalize = True


def _event(
    session: Session,
    p: Period,
    status: str,
    actor: str,
    stage: str,
    decision: str,
    comment: str,
    request_key: str,
    signature: str,
) -> None:
    assert p.report_key
    first = actor if status == "first_passed" and stage == "first" else p.first_actor
    session.add(
        WfsReviewEvent(
            store_id=p.store_id,
            report_key=p.report_key,
            version=p.review_version + 1,
            actor=actor,
            request_key=request_key,
            signature=signature,
            payload={
                "status": status,
                "confirmation_status": p.confirmation_status,
                "stage": stage,
                "decision": decision,
                "comment": comment,
                "snapshot": p.snapshot,
                "rule_version": p.rule_version,
                "currency_code": "USD",
                "first_actor": first if status in PASSED else None,
                "final_actor": actor if status == "final_passed" else None,
                "bill_amount": str(p.bill_amount),
                "effective": str(p.report_amount),
                "delta": str(p.delta) if p.delta is not None else None,
                "tolerance": str(CHECK_TOLERANCE),
            },
        )
    )
    session.flush()


def refresh(session: Session, sid: str, keys: set[str] | None = None) -> None:
    rules = active_rules(session)
    if not rules or keys == set():
        return
    lock_store(session, sid)
    page = read_periods(
        session,
        stores=[sid],
        keys=sorted(keys or []),
        month=None,
        status=None,
        page=1,
        page_size=2**31 - 1,
    )
    for p in page.items:
        annotate(session, p, rules, None)
        if not p.rule_version or p.closed or p.review_status in PASSED:
            continue
        last = latest(session, sid, p.report_key or "")
        previous = last.payload.get("confirmation_status") if last else None
        if last and previous == p.confirmation_status and last.payload["snapshot"] == p.snapshot:
            continue
        if p.confirmation_status == "auto_confirmed":
            _event(
                session,
                p,
                p.review_status,
                SYSTEM,
                "confirm",
                "auto",
                "整期总额在容差内",
                uuid4().hex,
                p.snapshot,
            )
        elif previous in ("manual_confirmed", "auto_confirmed"):
            _event(
                session,
                p,
                p.review_status,
                SYSTEM,
                "confirm",
                "invalidate",
                "来源发生变化",
                uuid4().hex,
                p.snapshot,
            )


def guard_edit(session: Session, sid: str, key: str | None) -> None:
    if not key:
        return
    period = session.get(WalmartBillPeriod, (SOURCE_REF, sid, key))
    if period:
        from app.modules.settlement_profit.order_review.calc import load_settings
        from app.modules.settlement_profit.order_review.rules import bill_month_of

        month = bill_month_of(
            period.report_date,
            load_settings(session, bill_month=period.report_date).bill_month_cutoff_day,
        )
        if month_is_closed(session, store_id=sid, bill_month=month):
            raise ApiError(code="MONTH_CLOSED", status_code=409)
    event = latest(session, sid, key)
    if event and event.payload["status"] in PASSED:
        raise ApiError(code="REVIEWED_LOCKED", status_code=409, message="请先撤销审批")


def transition(p: Period, cmd: Command) -> str:
    first = cmd.stage == "first"
    current = p.review_status
    if p.closed or not p.rule_version:
        raise ApiError(code=p.blocker or "REVIEW_DISABLED", status_code=409)
    if cmd.stage == "confirm":
        if current not in ("pending", "rejected") or p.blocker != "CONFIRMATION_REQUIRED":
            raise ApiError(code=p.blocker or "STAGE_ORDER", status_code=409)
        p.confirmation_status = "manual_confirmed"
        return current
    if cmd.decision == "revert":
        if first and current == "first_passed":
            return "pending"
        if not first and current == "final_passed":
            if p.changed_after_review:
                # A stale final cannot give a fresh first approval to changed financial data.
                return "pending"
            return "first_passed"
        raise ApiError(code="STAGE_ORDER", status_code=409)
    expected = ("pending", "rejected") if first else ("first_passed",)
    if current not in expected:
        raise ApiError(code="STAGE_ORDER", status_code=409)
    if cmd.decision == "reject":
        return "rejected"
    if p.blocker:
        raise ApiError(code=p.blocker, status_code=409)
    if not first and not p.can_finalize:
        raise ApiError(code=p.final_blocker or "FORBIDDEN", status_code=409)
    return "first_passed" if first else "final_passed"


def review_permission(cmd: Command) -> str:
    key = {"confirm": CONFIRM, "first": FIRST, "final": FINAL}[cmd.stage]
    return key + "-revert" if cmd.decision == "revert" else key


def handler_conflict(session: Session, p: Period, actor: str) -> bool:
    # Preserve contributors across reimports and previous confirmation rounds.
    line = WalmartWfsFeeLine
    for model in (AmountVersion, WalmartWfsFeeAdjustment):
        if session.scalar(
            select(model.line_id)
            .join(line, line.id == model.line_id)
            .where(
                line.store_id == p.store_id,
                line.source_account_ref == SOURCE_REF,
                line.report_key == p.report_key,
                model.actor == actor,
            )
            .limit(1)
        ):
            return True
    check = WalmartWfsFeeCheck
    if session.scalar(
        select(check.verified_by)
        .where(
            check.source_account_ref == SOURCE_REF,
            check.store_id == p.store_id,
            check.report_key == p.report_key,
            check.verified_by == actor,
        )
        .limit(1)
    ):
        return True
    event = WfsReviewEvent
    return bool(
        session.scalar(
            select(event.version)
            .where(
                event.store_id == p.store_id,
                event.report_key == p.report_key,
                event.actor == actor,
                event.payload["stage"].astext == "confirm",
            )
            .limit(1)
        )
    )


def submit(session: Session, actor: Principal, cmd: Command, key: str) -> list[Outcome]:
    if actor.user_id == SYSTEM or not has_permission(actor, review_permission(cmd)):
        raise ApiError(code="FORBIDDEN", status_code=403)
    allowed_stores(session, actor, list({i.store_id for i in cmd.items}))
    signature = sha256(cmd.model_dump_json().encode()).hexdigest()
    results = []
    for item in cmd.items:
        sid, rk = item.store_id, item.report_key
        out = Outcome(store_id=sid, report_key=rk)
        try:
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"),
                {"k": f"wfs-review:{actor.user_id}:{key}"},
            )
            prior = list(
                session.scalars(
                    select(WfsReviewEvent).where(
                        WfsReviewEvent.actor == actor.user_id, WfsReviewEvent.request_key == key
                    )
                )
            )
            if any(e.signature != signature for e in prior):
                raise ApiError(code="IDEMPOTENCY_KEY_REUSED", status_code=409)
            replay = next((e for e in prior if e.store_id == sid and e.report_key == rk), None)
            if replay:
                out.status = replay.payload["status"]
                out.replayed = True
            else:
                lock_store(session, sid)
                session.scalar(
                    select(WalmartBillPeriod)
                    .where(
                        WalmartBillPeriod.source_account_ref == SOURCE_REF,
                        WalmartBillPeriod.store_id == sid,
                        WalmartBillPeriod.report_key == rk,
                    )
                    .with_for_update()
                )
                rows = read_periods(
                    session, stores=[sid], keys=[rk], month=None, status=None, page=1, page_size=1
                )
                if not rows.items:
                    raise ApiError(code="NOT_FOUND", status_code=404)
                p = rows.items[0]
                annotate(session, p, active_rules(session), actor)
                if not p.rule_version:
                    raise ApiError(code="REVIEW_DISABLED", status_code=409)
                if item.snapshot != p.snapshot or item.version != p.review_version:
                    raise ApiError(code="STALE_VERSION", status_code=409)
                if (
                    cmd.stage == "final"
                    and not actor.is_super_admin
                    and actor.user_id == p.first_actor
                ):
                    raise ApiError(code="SAME_REVIEWER", status_code=409)
                if cmd.stage == "final" and p.final_blocker == "EDITOR_CANNOT_FINALIZE":
                    raise ApiError(code=p.final_blocker, status_code=409)
                if (
                    cmd.stage != "confirm"
                    and not actor.is_super_admin
                    and handler_conflict(session, p, actor.user_id)
                ):
                    raise ApiError(code="WFS_HANDLER_CONFLICT", status_code=409)
                out.status = transition(p, cmd)
                _event(
                    session,
                    p,
                    out.status,
                    actor.user_id,
                    cmd.stage,
                    cmd.decision,
                    cmd.comment,
                    key,
                    signature,
                )
            session.commit()
        except ApiError as exc:
            session.rollback()
            out.error = str(exc.code)
        results.append(out)
    return results


def match_late_bills(
    session: Session, sid: str, keys: set[str], *, recover_unassigned: bool = False
) -> None:
    """Revisit affected open periods only. Caller holds the WFS store lock."""
    from app.core.config import get_settings
    from app.modules.settlement_profit.order_review.calc import load_settings
    from app.modules.settlement_profit.order_review.rules import bill_month_of
    from app.modules.wfs_fees.inbound_period import reconcile_inbound
    from app.modules.wfs_fees.parsing import FEE_SOURCE_INBOUND, FEE_SOURCE_STORAGE
    from app.modules.wfs_fees.service import WfsFeeService, _BillIndex

    if recover_unassigned:
        lock_store(session, sid)
    rules = active_rules(session)
    if not keys:
        return
    storage_only = not rules and not recover_unassigned
    bills = _BillIndex(session, sid)
    valid = {(k, d) for k, d, _, _ in bills.periods}
    fee = WalmartWfsFeeLine
    changed = set() if storage_only else set(keys)
    from functools import cache

    @cache
    def eligible(rd: date | None) -> bool:
        if not rd or (rules and not rule_for(rules, rd)):
            return False
        month = bill_month_of(rd, load_settings(session, bill_month=rd).bill_month_cutoff_day)
        return not month_is_closed(session, store_id=sid, bill_month=month)

    rows = session.scalars(
        select(fee).where(
            fee.source_account_ref == SOURCE_REF,
            fee.store_id == sid,
            fee.parent_line_id.is_(None),
            fee.missing_since.is_(None),
            (
                (fee.report_key.is_(None) & (fee.fee_source == FEE_SOURCE_STORAGE))
                if storage_only
                else (fee.report_key.is_(None) | fee.report_key.in_(keys))
            ),
        )
    )
    for row in rows:
        if (recover_unassigned or storage_only) and (
            row.report_key is not None
            or row.edit_conflict
            or row.override_usd is not None
            or row.report_date is not None
        ):
            continue
        if row.fee_source == FEE_SOURCE_INBOUND:
            continue
        rk, rd, reason = bills.locate(
            row.fee_type, row.date_charged, row.period_start, row.period_end
        )
        if (recover_unassigned or storage_only) and (
            rk not in keys
            or "待核" in reason
            or (rk, rd) not in valid
            or (row.fee_type, row.date_charged) in bills.ambiguous
        ):
            continue
        if not rk or not eligible(rd) or (rk, rd) == (row.report_key, row.report_date):
            continue
        if row.report_key:
            if not eligible(row.report_date):
                continue
            changed.add(row.report_key)
        elif rk not in keys:
            continue
        changed.add(rk)
        if row.override_usd is not None:
            row.edit_conflict = True
        for part in [row, *session.scalars(select(fee).where(fee.parent_line_id == row.id))]:
            part.report_key, part.report_date, part.bill_match = rk, rd, reason
            part.updated_at = utc_now()
    if not changed:
        return
    session.flush()
    service = WfsFeeService(session, get_settings())
    if not storage_only:
        reconcile_inbound(session, sid, changed, eligible=eligible)
    service._supersede_summary_rows(sid, changed)
    session.flush()
    service.refresh_checks(sid, changed)
    refresh(session, sid, changed)
