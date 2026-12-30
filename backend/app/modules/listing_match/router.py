from datetime import date, datetime, time, timedelta
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, success_response
from app.core.auth import Principal
from app.core.permissions import require_permission
from app.db.session import get_db_session
from app.modules.integration_sync.dependencies import require_source_account_scope

from .models import Match, now
from .service import (
    ACTION,
    Access,
    Retry,
    Selection,
    Submit,
    preview,
    refresh_for_retry,
    submit,
    valid,
)

router = APIRouter(prefix="/api/listings/cross-sell", tags=["Listing 跨店跟卖"])


def allowed(
    db: Annotated[Session, Depends(get_db_session)],
    actor: Annotated[Principal, Depends(require_permission(ACTION))],
    accounts: Annotated[frozenset[str], Depends(require_source_account_scope)],
):
    return Access(db, actor, accounts)


Scope = Annotated[Access, Depends(allowed)]


def result(request, data):
    return success_response(request, data=data, meta={"source": "new_system_postgresql"})


@router.post("/preview")
def options(request: Request, access: Scope, payload: Selection):
    return result(request, preview(access, payload.ids))


@router.post("/submit")
def enqueue(request: Request, access: Scope, payload: Submit):
    return result(request, submit(access, payload))


@router.get("/records")
def records(
    request: Request,
    access: Scope,
    page: int = Query(1, ge=1),
    keyword: str = Query("", max_length=100),
    store: str = "",
    actor: str = "",
    day: date | None = None,
    status: str = "",
):
    stmt = access.scope(select(Match))
    if keyword:
        stmt = stmt.where(
            or_(
                *(
                    col.icontains(keyword, autoescape=True)
                    for col in (Match.sku, Match.msku, Match.item_id)
                )
            )
        )
    if store:
        stmt = stmt.where(Match.target_code == store)
    if actor:
        stmt = stmt.where(Match.actor_name == actor)
    if day:
        start = datetime.combine(day, time.min, ZoneInfo("Asia/Taipei"))
        stmt = stmt.where(Match.created_at >= start, Match.created_at < start + timedelta(days=1))
    counts = {}
    for key, n in access.db.execute(
        stmt.with_only_columns(Match.status, func.count()).group_by(Match.status)
    ):
        group = {"released": "failed", "review": "running", "checking": "running"}.get(key, key)
        counts[group] = counts.get(group, 0) + n

    total = sum(counts.values())
    counts["all"] = total

    if status:
        groups = {
            "running": ["running", "review", "checking"],
            "failed": ["failed", "released"],
        }
        stmt = stmt.where(Match.status.in_(groups.get(status, [status])))
        total = counts.get(status, 0)
        if status in ("review", "released", "checking"):
            total = access.db.scalar(select(func.count()).select_from(stmt.subquery()))

    def options(col):
        return list(access.db.scalars(access.scope(select(col)).distinct().order_by(col)))

    rows = access.db.scalars(
        stmt.order_by(Match.created_at.desc(), Match.id).offset((page - 1) * 30).limit(30)
    )
    fields = "id batch_id actor_name source_code target_code item_id sku "
    fields += "msku price quantity status phase reason feed_id history created_at"
    fields = fields.split()
    return result(
        request,
        dict(
            total=total,
            counts=counts,
            stores=options(Match.target_code),
            actors=options(Match.actor_name),
            items=[
                {
                    **{k: getattr(j, k) for k in fields if k != "history"},
                    "history": [
                        {k: v for k, v in e.items() if k != "previous_snapshot"} for e in j.history
                    ],
                    "can_check": j.status == "review"
                    and (access.user.is_business_super_admin or j.actor_id == access.user.user_id),
                    "retryable": bool(
                        j.status in ("failed", "released")
                        and j.snapshot
                        and (
                            access.user.is_business_super_admin or j.actor_id == access.user.user_id
                        )
                    ),
                }
                for j in rows
            ],
        ),
    )


@router.post("/retry")
def retry(request: Request, access: Scope, payload: Retry):
    db = access.db
    rows = list(
        db.scalars(
            access.scope(select(Match))
            .where(Match.id.in_(payload.ids))
            .order_by(Match.id)
            .with_for_update(skip_locked=True)
        )
    )
    valid(len(rows) == len(payload.ids))
    for j in rows:
        valid(j.status in ("failed", "released"))
        valid(
            j.snapshot
            and (access.user.is_business_super_admin or j.actor_id == access.user.user_id)
        )
        refresh_for_retry(access, j)
        j.event("申请继续 " + access.user.user_id)
        j.status = "running"
        j.next_at = now()
        j.polls = 0
        j.reason = ""
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(code=ErrorCode.INVALID_REQUEST, status_code=409) from None
    return result(request, dict(queued=len(rows)))


@router.post("/recheck/{job_id}")
def recheck(request: Request, access: Scope, job_id: UUID):
    job = access.db.scalar(
        access.scope(select(Match)).where(Match.id == job_id).with_for_update(skip_locked=True)
    )
    valid(job is not None and job.status == "review")
    valid(access.user.is_business_super_admin or job.actor_id == access.user.user_id)
    job.event("申请只读核实 " + access.user.user_id)
    job.status = "checking"
    job.next_at = now()
    access.db.commit()
    return result(request, dict(queued=1))
