"""ARR-05 reason submission and 林翔 approval API (reuses approval tables)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal, require_principal
from app.core.permissions import has_permission, is_approval_admin, require_permission
from app.db.session import get_db_session
from app.modules.approvals.access import ARR05_REVIEWER_USERNAME as REVIEWER_USERNAME
from app.modules.iam.feishu_service import FeishuDeliveryError, FeishuService
from app.modules.integration_sync.dependencies import (
    SourceAccountScopeProvider,
    get_source_account_scope_provider,
    require_source_account_scope,
)

from . import cards, service

router = APIRouter(tags=["告警处理"])
APPROVAL_TYPE = "arr05_reason"
WORKBENCH_VIEW = "page:data-center:approval-workspace:view"
HR_USERNAME = "huangshaoru"
SHANGHAI = service.SHANGHAI


class Arr05FillItem(BaseModel):
    base_key: str
    target_open_id: str
    owner_name: str
    store_name: str
    sku: str
    msku: str
    product_name: str
    launch_date_cn: str
    no_ads_days: int
    cycle: int


class Arr05ReviewItem(BaseModel):
    approval_id: str
    business_ref: str
    source_account_ref: str
    applicant_id: str
    title: str
    reason: str
    status: str
    submitted_at: str
    snapshot: dict


class Arr05NotifyRecipient(BaseModel):
    id: int
    username: str
    display_name: str


class Arr05PendingData(BaseModel):
    actor_username: str
    actor_display_name: str
    is_reviewer: bool
    target_open_id: str | None
    fill_items: list[Arr05FillItem]
    review_items: list[Arr05ReviewItem]
    notify_recipients: list[Arr05NotifyRecipient] = []
    default_notify_user_id: int | None = None


class Arr05SubmitBody(BaseModel):
    target_open_id: str = Field(min_length=8, max_length=128)
    base_key: str = Field(min_length=5, max_length=500)
    cycle: int = Field(ge=3)
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def non_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("原因必填")
        return cleaned


class Arr05SubmitData(BaseModel):
    approval_id: str
    status: str


class Arr05DecisionBody(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)
    notify_user_id: int | None = Field(default=None, ge=1)


class Arr05DecisionData(BaseModel):
    approval_id: str
    status: str
    hr_notified: bool | None = None
    hr_notify_error: str | None = None
    notified_user_name: str | None = None


def _actor(session: Session, principal: Principal) -> dict:
    try:
        user_id = int(principal.user_id)
    except ValueError:
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403) from None
    row = (
        session.execute(
            text(
                """
                SELECT id, username, display_name, feishu_open_id, is_super_admin,
                       is_active
                FROM app_users WHERE id=:id
                """
            ),
            {"id": user_id},
        )
        .mappings()
        .first()
    )
    if not row or not row["is_active"]:
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    actor = dict(row)
    actor["is_reviewer"] = has_permission(principal, WORKBENCH_VIEW) and (
        str(actor.get("username") or "") == REVIEWER_USERNAME
        or is_approval_admin(principal)
    )
    return actor


def _cycle_requests(session: Session) -> dict[tuple[str, int], dict]:
    out: dict[tuple[str, int], dict] = {}
    rows = (
        session.execute(
            text(
                """
                SELECT id, business_ref, status, snapshot
                FROM app_approval_requests
                WHERE approval_type=:approval_type
                ORDER BY submitted_at DESC
                """
            ),
            {"approval_type": APPROVAL_TYPE},
        )
        .mappings()
        .all()
    )
    for row in rows:
        snapshot = row["snapshot"]
        if isinstance(snapshot, str):
            try:
                snapshot = json.loads(snapshot)
            except ValueError:
                snapshot = {}
        if not isinstance(snapshot, dict):
            continue
        cycle = snapshot.get("cycle")
        if isinstance(cycle, int):
            out.setdefault((str(row["business_ref"]), cycle), dict(row, snapshot=snapshot))
    return out


def _fill_items(
    session: Session,
    *,
    target: str,
    existing: dict[tuple[str, int], dict] | None = None,
) -> list[Arr05FillItem]:
    evaluation = service.evaluate_wfs_no_ads(session, datetime.now(UTC))
    requests = existing if existing is not None else _cycle_requests(session)
    out: list[Arr05FillItem] = []
    for item in evaluation.action_items:
        if item.get("target") != target:
            continue
        existing_request = requests.get((str(item["base_key"]), int(item["cycle"])))
        if existing_request and existing_request["status"] in ("submitted", "approved"):
            continue
        out.append(
            Arr05FillItem(
                base_key=str(item["base_key"]),
                target_open_id=target,
                owner_name=str(item.get("owner_name") or ""),
                store_name=str(item.get("store_name") or ""),
                sku=str(item.get("local_sku") or ""),
                msku=str(item.get("msku") or ""),
                product_name=str(item.get("local_name") or ""),
                launch_date_cn=str(item.get("launch_date_cn") or ""),
                no_ads_days=int(item.get("no_ads_days") or 0),
                cycle=int(item.get("cycle") or 0),
            )
        )
    return out


@router.get(
    "/api/alert-scripts/arr05/pending",
    response_model=SuccessEnvelope[Arr05PendingData, None],
    responses={status: {"model": ErrorEnvelope} for status in (401, 403, 422, 500)},
    summary="ARR-05 待填写原因与待审批列表",
)
def arr05_pending(
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[Session, Depends(get_db_session)],
    provider: Annotated[
        SourceAccountScopeProvider | None, Depends(get_source_account_scope_provider)
    ],
    target: Annotated[str | None, Query(max_length=128)] = None,
):
    response.headers["Cache-Control"] = "private, no-store"
    actor = _actor(session, principal)
    is_reviewer = bool(actor["is_reviewer"])
    actor_open_id = str(actor.get("feishu_open_id") or "")
    requested_target = (target or "").strip() or None
    if requested_target and requested_target != actor_open_id and not is_reviewer:
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    visible_target = requested_target or (actor_open_id if not is_reviewer else None)
    requests = _cycle_requests(session)
    fill_items = (
        _fill_items(session, target=visible_target, existing=requests)
        if visible_target
        else []
    )
    review_items: list[Arr05ReviewItem] = []
    notify_recipients: list[Arr05NotifyRecipient] = []
    default_notify_user_id: int | None = None
    if is_reviewer:
        accounts = require_source_account_scope(principal, provider, session)
        rows = (
            session.execute(
                text(
                    """
                    SELECT id, business_ref, source_account_ref, applicant_id, title,
                           reason, status, submitted_at, snapshot
                    FROM app_approval_requests
                    WHERE approval_type=:approval_type AND status='submitted'
                      AND source_account_ref=ANY(:accounts)
                      AND (:admin OR applicant_id<>:actor)
                    ORDER BY submitted_at ASC
                    """
                ),
                {
                    "approval_type": APPROVAL_TYPE,
                    "accounts": list(accounts),
                    "admin": is_approval_admin(principal),
                    "actor": principal.user_id,
                },
            )
            .mappings()
            .all()
        )
        for row in rows:
            snapshot = row["snapshot"]
            if isinstance(snapshot, str):
                try:
                    snapshot = json.loads(snapshot)
                except ValueError:
                    snapshot = {}
            review_items.append(
                Arr05ReviewItem(
                    approval_id=str(row["id"]),
                    business_ref=str(row["business_ref"]),
                    source_account_ref=str(row["source_account_ref"]),
                    applicant_id=str(row["applicant_id"]),
                    title=str(row["title"]),
                    reason=str(row["reason"]),
                    status=str(row["status"]),
                    submitted_at=row["submitted_at"].isoformat(),
                    snapshot=snapshot if isinstance(snapshot, dict) else {},
                )
            )
        notify_rows = (
            session.execute(
                text(
                    """
                    SELECT id, username, display_name
                    FROM app_users
                    WHERE is_active::int = 1
                      AND feishu_open_id ~ '^ou_[a-zA-Z0-9_-]{8,128}$'
                    ORDER BY btrim(coalesce(display_name, username)), id
                    """
                )
            )
            .mappings()
            .all()
        )
        notify_recipients = [
            Arr05NotifyRecipient(
                id=int(item["id"]),
                username=str(item["username"]),
                display_name=str(item.get("display_name") or item["username"]),
            )
            for item in notify_rows
        ]
        default_notify_user_id = next(
            (
                item.id
                for item in notify_recipients
                if item.username == HR_USERNAME
            ),
            notify_recipients[0].id if notify_recipients else None,
        )
    return success_response(
        request,
        data=Arr05PendingData(
            actor_username=str(actor["username"]),
            actor_display_name=str(actor.get("display_name") or actor["username"]),
            is_reviewer=is_reviewer,
            target_open_id=visible_target,
            fill_items=fill_items,
            review_items=review_items,
            notify_recipients=notify_recipients,
            default_notify_user_id=default_notify_user_id,
        ),
    )


@router.post(
    "/api/alert-scripts/arr05/requests",
    response_model=SuccessEnvelope[Arr05SubmitData, None],
    responses={status: {"model": ErrorEnvelope} for status in (401, 403, 409, 422, 500)},
    summary="提交 ARR-05 原因审批",
)
def arr05_submit(
    request: Request,
    body: Arr05SubmitBody,
    principal: Annotated[Principal, Depends(require_principal)],
    session: Annotated[Session, Depends(get_db_session)],
):
    actor = _actor(session, principal)
    actor_open_id = str(actor.get("feishu_open_id") or "")
    if actor_open_id != body.target_open_id and not bool(actor["is_reviewer"]):
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)

    requests = _cycle_requests(session)
    existing = requests.get((body.base_key, body.cycle))
    if existing and existing["status"] in ("submitted", "approved"):
        raise ApiError(code=ErrorCode.INVALID_REQUEST, status_code=409)
    items = _fill_items(session, target=body.target_open_id, existing=requests)
    item = next(
        (
            candidate
            for candidate in items
            if candidate.base_key == body.base_key and candidate.cycle == body.cycle
        ),
        None,
    )
    if item is None:
        raise ApiError(code=ErrorCode.INVALID_REQUEST, status_code=409)

    parts = body.base_key.split("|")
    if len(parts) != 3:
        raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422)
    source_account_ref = parts[0]
    now = datetime.now(UTC)
    approval_id = uuid4()
    snapshot = {
        "rule_code": "ARR-05",
        "object_key": body.base_key,
        "base_key": body.base_key,
        "cycle": body.cycle,
        "owner_target": body.target_open_id,
        "owner_name": item.owner_name,
        "store_name": item.store_name,
        "sku": item.sku,
        "msku": item.msku,
        "product_name": item.product_name,
        "launch_date_cn": item.launch_date_cn,
        "no_ads_days": item.no_ads_days,
        "reason": body.reason,
        "applicant_username": str(actor["username"]),
        "applicant_name": str(actor.get("display_name") or actor["username"]),
        "submitted_at": now.isoformat(),
    }
    snapshot_text = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    snapshot_hash = hashlib.sha256(snapshot_text.encode("utf-8")).hexdigest()
    reviewer = session.execute(
        text(
            "SELECT id FROM app_users WHERE username=:username AND is_active::int=1 LIMIT 1"
        ),
        {"username": REVIEWER_USERNAME},
    ).scalar()
    try:
        session.execute(
            text(
                """
                INSERT INTO app_approval_requests (
                    id, approval_type, business_ref, source_account_ref,
                    applicant_id, title, reason, evidence, status, risk_level,
                    snapshot, snapshot_hash, version, submitted_at, updated_at
                ) VALUES (
                    :id, :approval_type, :business_ref, :source_account_ref,
                    :applicant_id, :title, :reason, :evidence, 'submitted', 'medium',
                    CAST(:snapshot AS jsonb), :snapshot_hash, 1, :now, :now
                )
                """
            ),
            {
                "id": approval_id,
                "approval_type": APPROVAL_TYPE,
                "business_ref": body.base_key,
                "source_account_ref": source_account_ref,
                "applicant_id": str(actor["id"]),
                "title": f"ARR-05 原因说明 · {item.store_name} / {item.msku}",
                "reason": body.reason,
                "evidence": snapshot_text,
                "snapshot": snapshot_text,
                "snapshot_hash": snapshot_hash,
                "now": now,
            },
        )
        if reviewer is not None:
            session.execute(
                text(
                    """
                    INSERT INTO app_approval_notifications (
                        id, approval_id, event_key, recipient_id, status, created_at
                    ) VALUES (:id, :approval_id, 'submitted', :recipient_id, 'unread', :now)
                    """
                ),
                {
                    "id": uuid4(),
                    "approval_id": approval_id,
                    "recipient_id": str(reviewer),
                    "now": now,
                },
            )
        session.execute(
            text(
                """
                INSERT INTO app_approval_events (
                    id, approval_id, event_type, actor_id, note, created_at
                ) VALUES (:id, :approval_id, 'submitted', :actor_id, :note, :now)
                """
            ),
            {
                "id": uuid4(),
                "approval_id": approval_id,
                "actor_id": str(actor["id"]),
                "note": f"提交 ARR-05 原因：{body.reason}",
                "now": now,
            },
        )
        session.commit()
    except IntegrityError:
        session.rollback()
        raise ApiError(code=ErrorCode.INVALID_REQUEST, status_code=409) from None
    return success_response(
        request,
        data=Arr05SubmitData(approval_id=str(approval_id), status="submitted"),
    )


@router.post(
    "/api/alert-scripts/arr05/requests/{approval_id}/decision",
    response_model=SuccessEnvelope[Arr05DecisionData, None],
    responses={status: {"model": ErrorEnvelope} for status in (401, 403, 404, 409, 422, 500)},
    summary="林翔审批 ARR-05 原因",
)
def arr05_decide(
    request: Request,
    approval_id: str,
    body: Arr05DecisionBody,
    principal: Annotated[Principal, Depends(require_permission(WORKBENCH_VIEW))],
    session: Annotated[Session, Depends(get_db_session)],
    accounts: Annotated[frozenset[str], Depends(require_source_account_scope)],
):
    actor = _actor(session, principal)
    if not actor["is_reviewer"]:
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    row = (
        session.execute(
            text(
                """
                SELECT * FROM app_approval_requests
                WHERE id=CAST(:id AS uuid) AND approval_type=:approval_type
                  AND source_account_ref=ANY(:accounts)
                FOR UPDATE
                """
            ),
            {"id": approval_id, "approval_type": APPROVAL_TYPE, "accounts": list(accounts)},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
    if row["applicant_id"] == principal.user_id and not is_approval_admin(principal):
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    if row["status"] != "submitted":
        raise ApiError(code=ErrorCode.INVALID_REQUEST, status_code=409)
    snapshot = row["snapshot"]
    if isinstance(snapshot, str):
        snapshot = json.loads(snapshot)
    now = datetime.now(UTC)
    note = body.note.strip()
    updated = session.execute(
        text(
            """
            UPDATE app_approval_requests
            SET status=:status, reviewed_by=:reviewed_by, review_note=:note,
                reviewed_at=:now, updated_at=:now, version=version+1
            WHERE id=CAST(:id AS uuid) AND status='submitted'
            RETURNING id
            """
        ),
        {
            "status": body.decision,
            "reviewed_by": str(actor["id"]),
            "note": note,
            "now": now,
            "id": approval_id,
        },
    ).scalar()
    if updated is None:
        session.rollback()
        raise ApiError(code=ErrorCode.INVALID_REQUEST, status_code=409)
    session.execute(
        text(
            """
            INSERT INTO app_approval_step_decisions (
                id, approval_id, step_number, reviewer_id, decision, note, decided_at
            ) VALUES (:id, CAST(:approval_id AS uuid), 1, :reviewer_id, :decision, :note, :now)
            """
        ),
        {
            "id": uuid4(),
            "approval_id": approval_id,
            "reviewer_id": str(actor["id"]),
            "decision": body.decision,
            "note": note,
            "now": now,
        },
    )
    session.execute(
        text(
            """
            INSERT INTO app_approval_events (
                id, approval_id, event_type, actor_id, note, created_at
            ) VALUES (:id, CAST(:approval_id AS uuid), :event_type, :actor_id, :note, :now)
            """
        ),
        {
            "id": uuid4(),
            "approval_id": approval_id,
            "event_type": body.decision,
            "actor_id": str(actor["id"]),
            "note": note or ("审批通过" if body.decision == "approved" else "驳回原因审批"),
            "now": now,
        },
    )
    hr_notified: bool | None = None
    hr_error: str | None = None
    notified_user_name: str | None = None
    if body.decision == "rejected":
        hr_notified = False
        if body.notify_user_id is not None:
            notify_user = (
                session.execute(
                    text(
                        """
                        SELECT id, username, display_name, feishu_open_id
                        FROM app_users
                        WHERE id=:id AND is_active::int=1
                          AND feishu_open_id ~ '^ou_[a-zA-Z0-9_-]{8,128}$'
                        LIMIT 1
                        """
                    ),
                    {"id": body.notify_user_id},
                )
                .mappings()
                .first()
            )
        else:
            notify_user = (
                session.execute(
                    text(
                        """
                        SELECT id, username, display_name, feishu_open_id
                        FROM app_users
                        WHERE username=:username AND is_active::int=1
                          AND feishu_open_id ~ '^ou_[a-zA-Z0-9_-]{8,128}$'
                        LIMIT 1
                        """
                    ),
                    {"username": HR_USERNAME},
                )
                .mappings()
                .first()
            )
        if not notify_user:
            hr_error = "notify_user_unavailable"
        else:
            hr_open_id = str(notify_user["feishu_open_id"])
            notified_user_name = str(
                notify_user.get("display_name") or notify_user["username"]
            )
            reviewer_name = str(actor.get("display_name") or actor["username"])
            body_text = "\n".join(
                [
                    "【ARR-05 原因审批未通过】",
                    f"店铺：{snapshot.get('store_name') or '-'}",
                    f"SKU：{snapshot.get('sku') or '-'}｜MSKU：{snapshot.get('msku') or '-'}",
                    f"商品：{snapshot.get('product_name') or '-'}",
                    f"可售日：{snapshot.get('launch_date_cn') or '-'}｜"
                    f"已无广告 {snapshot.get('no_ads_days')} 天｜"
                    f"周期：可售满 {snapshot.get('cycle')} 天",
                    f"负责人：{snapshot.get('owner_name') or '-'}"
                    f"（申请账号：{snapshot.get('applicant_username') or '-'}）",
                    f"填写原因：{snapshot.get('reason') or '-'}",
                    f"审批人：{reviewer_name}",
                    f"审批意见：{note or '（未填写）'}",
                    f"审批时间：{now.astimezone(SHANGHAI).isoformat(timespec='seconds')}",
                ]
            )
            try:
                sender = FeishuService.from_settings()
                message = sender.send_notice_text(
                    chat_id=cards.delivery_target(str(hr_open_id)),
                    message=body_text,
                    delivery_id=uuid5(
                        NAMESPACE_URL, f"arr05-rejected-hr:{approval_id}:{now.isoformat()}"
                    ),
                    card=cards.decision_card(
                        color="red",
                        title="ARR-05 原因审批未通过",
                        body=body_text,
                    ),
                )
                hr_notified = bool(message)
            except (FeishuDeliveryError, TimeoutError) as exc:
                hr_error = getattr(exc, "reason_code", str(exc))[:120]
            except Exception:
                hr_error = "feishu_send_failed"
    session.commit()
    return success_response(
        request,
        data=Arr05DecisionData(
            approval_id=approval_id,
            status=body.decision,
            hr_notified=hr_notified,
            hr_notify_error=hr_error,
            notified_user_name=notified_user_name,
        ),
    )
