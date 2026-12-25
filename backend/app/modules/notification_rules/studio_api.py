"""V2 notification studio. Publishing is an explicit versioned operation."""

import json
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError, SuccessEnvelope, success_response

from . import live_targets, quarantine
from . import studio_runtime as rt
from .capabilities import Editor, HistoryReader, StudioReader, Tester, require_action
from .pilot_router import runtime_db
from .studio_sources import DATA, SCOPES, Parameter, ScopeItem, Spec, Strict, bound

router = APIRouter(prefix="/api/business-rules/notification-studio", tags=["Notification studio"])


class RuleOut(Spec):
    id: str
    version: int
    status: str
    checked_at: datetime | None = None
    error_code: str | None = None


class Studio(BaseModel):
    public_fields: dict[str, list[str]] = Field(default_factory=dict)
    pages: dict[str, dict[str, Parameter]]
    accounts: list[str]
    scopes: dict[str, list[str]]
    options: list[ScopeItem]
    people: dict[str, str]
    outbound: bool
    trial_enabled: bool
    auto_enabled: bool
    installed: bool
    rules: list[RuleOut]


class Change(Strict):
    id: str = Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
    )
    version: int = Field(ge=0)
    action: Literal["保存草稿", "上线", "暂停"]
    spec: Spec


class Trial(Strict):
    request_id: str = Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
    )
    spec: Spec


class Queued(BaseModel):
    count: int


class Log(BaseModel):
    id: UUID
    title: str
    target: str
    status: str
    attempts: int
    reason: str | None
    receipt: str | None
    created_at: datetime
    rule_id: UUID | None
    version: int | None


def fail(code: str, status: int = 409) -> ApiError:
    return ApiError(code=code, status_code=status)


def installed(db: Session) -> bool:
    return bool(db.scalar(text("SELECT to_regclass('ops_notice_heads') IS NOT NULL")))


def gate(db: Session) -> None:
    if not installed(db):
        raise fail("NOTIFICATION_STUDIO_MIGRATION_REQUIRED")
    try:
        quarantine.acquire_write_lock(db)
        quarantine.assert_writes_allowed(db)
    except quarantine.QuarantineError as exc:
        raise fail(exc.code) from None


def require_send(db: Session, spec: Spec, trial: bool = False) -> None:
    if not spec.to or trial and "owner" in spec.to:
        raise fail("NOTICE_SELECT_FIXED_RECIPIENT", 422)
    if not trial and not spec.maxAge:
        raise fail("NOTICE_AGE_REQUIRED", 422)
    if not rt.delivery_enabled(trial=trial):
        raise fail("NOTICE_TRIAL_DISABLED" if trial else "NOTICE_AUTO_DISABLED")
    if not rt.channels_ready(spec.to, trial=trial):
        raise fail("NOTICE_APPLICATION_UNAVAILABLE")
    try:
        if not rt.valid_targets(
            db, [t for t in spec.to if t != "owner"], rt.DirectorySnapshot(refresh=False)
        ):
            raise fail("NOTICE_TARGET_DENIED", 403)
    except live_targets.FeishuTargetsError:
        raise fail("FEISHU_DIRECTORY_READ_FAILED", 503) from None


def choices(
    db: Session,
    refs: set[str],
    page: str,
    kind: str,
    search: str = "",
    selected: list[ScopeItem] | None = None,
) -> list[ScopeItem]:
    if kind not in SCOPES.get(page, []):
        raise fail("NOTICE_SCOPE_INVALID", 422)
    if not refs:
        return []
    day = datetime.now(rt.LA).date()
    rows = db.execute(
        text(f"""WITH src AS ({rt.scoped_source(page, kind)})
        SELECT origin AS ref,scope_code AS code,max(scope_label) AS label FROM src
        WHERE nullif(scope_code,'') IS NOT NULL
        AND strpos(lower(scope_label||' '||scope_code),lower(:term))>0
        AND (:searching OR EXISTS (
           SELECT 1 FROM jsonb_to_recordset(CAST(:chosen AS jsonb)) pick(ref text,code text)
           WHERE pick.ref=origin AND pick.code=scope_code))
        GROUP BY origin,scope_code ORDER BY label,ref,code LIMIT 101"""),
        dict(
            refs=sorted(refs),
            business_day=day,
            previous_day=day - timedelta(days=1),
            term=search.strip(),
            searching=selected is None,
            chosen=json.dumps([i.model_dump() for i in selected or []]),
        ),
    ).mappings()
    return [ScopeItem(**row) for row in rows]


def bind_rule(db: Session, spec: Spec, refs: set[str]) -> Spec:
    chosen = bound(spec.account) if spec.account is not None else refs
    if not chosen or not chosen <= refs:
        raise fail("NOTICE_ACCOUNT_DENIED", 403)
    spec = spec.model_copy(update={"account": spec.account or sorted(chosen)})
    if spec.scope != "all":
        items = choices(db, chosen, spec.k, spec.scope, selected=spec.selections)
        if len(items) != len(spec.selections):
            raise fail("NOTICE_SCOPE_INVALID", 422)
        spec.selections = items
    return spec


@router.get("", response_model=SuccessEnvelope[Studio, None])
def studio(
    request: Request,
    user: StudioReader,
    db: runtime_db,
    scope_page: str = "",
    scope_kind: str = "",
    term: str = "",
) -> SuccessEnvelope[Studio, None]:
    ready = installed(db)
    refs = rt.accounts(db, user.user_id)
    rules = []
    if ready and not scope_kind:
        for row in db.execute(text(rt.CURRENT + " ORDER BY v.created_at DESC")).mappings():
            if bound(row["spec"]["account"]) and bound(row["spec"]["account"]) <= refs:
                rules.append(
                    RuleOut(
                        **row["spec"],
                        id=str(row["rule_id"]),
                        status=row["status"],
                        version=row["version"],
                        checked_at=row["checked_at"],
                        error_code=row["error_code"],
                    )
                )
    return success_response(
        request,
        data=Studio(
            pages=DATA,
            public_fields={
                page: sorted(set(fields) & rt.privacy.PUBLIC) for page, fields in DATA.items()
            },
            accounts=sorted(refs),
            scopes=SCOPES,
            options=choices(db, refs, scope_page, scope_kind, term) if scope_kind else [],
            people=dict(
                db.execute(
                    text("""
                SELECT feishu_open_id,coalesce(nullif(display_name,''),username)
                FROM app_users WHERE is_active::int=1
                AND feishu_open_id ~ '^ou_[a-zA-Z0-9_-]{8,128}$'
                ORDER BY id""")
                )
                .tuples()
                .all()
            )
            if refs and not scope_kind
            else {},
            rules=rules,
            installed=ready,
            outbound=rt.delivery_enabled(trial=False),
            trial_enabled=rt.delivery_enabled(trial=True),
            auto_enabled=rt.delivery_enabled(trial=False),
        ),
    )


@router.post("", response_model=SuccessEnvelope[RuleOut, None])
def change(
    payload: Change, request: Request, user: Editor, db: runtime_db
) -> SuccessEnvelope[RuleOut, None]:
    gate(db)
    actor = user.user_id
    refs = rt.accounts(db, actor)
    ident = UUID(payload.id)
    row = (
        db.execute(text(rt.CURRENT + " WHERE h.rule_id=:id FOR UPDATE"), {"id": ident})
        .mappings()
        .first()
    )
    if payload.version != (row["version"] if row else 0):
        raise fail("NOTICE_VERSION_CONFLICT")
    spec = payload.spec
    if spec.groupFields and payload.action != "暂停":
        require_action("notice-channel")(user)
    if not refs or row and not bound(row["spec"]["account"]) <= refs:
        raise fail("NOTICE_ACCOUNT_DENIED", 403)
    if payload.action == "暂停":
        if not row or row["status"] != "运行中":
            raise fail("NOTICE_NOT_ACTIVE")
        spec = Spec.model_validate(row["spec"])
    else:
        if not rt.privacy.safe_config(spec):
            raise fail("NOTICE_UNSAFE_TEMPLATE", 422)
        spec = bind_rule(db, spec, refs)
    if payload.action == "上线":
        require_action("notice-send")(user)
        require_send(db, spec)
    status = {"保存草稿": "草稿", "暂停": "已暂停", "上线": "运行中"}[payload.action]
    ver = payload.version + 1
    args = dict(id=ident, v=ver, status=status, actor=actor, spec=spec.model_dump_json())
    db.execute(
        text("""INSERT INTO ops_notice_versions(rule_id,version,spec,status,actor)
        VALUES(:id,:v,CAST(:spec AS jsonb),:status,:actor)"""),
        args,
    )
    db.execute(
        text("""INSERT INTO ops_notice_heads(rule_id,version) VALUES(:id,:v)
        ON CONFLICT(rule_id) DO UPDATE SET version=excluded.version,
        checked_at=NULL,error_code=NULL"""),
        args,
    )
    db.execute(
        text("""UPDATE ops_notice_outbox SET status='blocked',reason='RULE_CHANGED',
        title='系统通知',body='[redacted]'
        WHERE rule_id=:id AND status IN ('queued','retry')"""),
        args,
    )
    return success_response(
        request, data=RuleOut(**spec.model_dump(), id=payload.id, status=status, version=ver)
    )


@router.get("/{rule_id}/versions", response_model=SuccessEnvelope[list[RuleOut], None])
def versions(
    rule_id: UUID, request: Request, user: StudioReader, db: runtime_db
) -> SuccessEnvelope[list[RuleOut], None]:
    refs = rt.accounts(db, user.user_id)
    rows = (
        db.execute(
            text(
                "SELECT * FROM ops_notice_versions WHERE rule_id=:id ORDER BY version DESC LIMIT 50"
            ),
            {"id": rule_id},
        ).mappings()
        if installed(db)
        else []
    )
    return success_response(
        request,
        data=[
            RuleOut(**r["spec"], id=str(rule_id), status=r["status"], version=r["version"])
            for r in rows
            if bound(r["spec"]["account"]) and bound(r["spec"]["account"]) <= refs
        ],
    )


@router.post("/trial", response_model=SuccessEnvelope[Queued, None])
def trial(
    payload: Trial, request: Request, user: Tester, db: runtime_db
) -> SuccessEnvelope[Queued, None]:
    gate(db)
    spec = bind_rule(db, payload.spec, rt.accounts(db, user.user_id))
    if not rt.privacy.safe_config(spec):
        raise fail("NOTICE_UNSAFE_TEMPLATE", 422)
    if spec.groupFields:
        require_action("notice-channel")(user)
    require_send(db, spec, True)
    now = datetime.now(UTC)
    count = db.scalar(
        text("""SELECT count(*) FROM ops_notice_outbox WHERE rule_id IS NULL
        AND actor=:actor AND created_at>=:since"""),
        dict(actor=user.user_id, since=now - timedelta(minutes=10)),
    )
    if (count or 0) + len(spec.to) > 10:
        raise fail("NOTICE_RATE_LIMIT", 429)
    # Keep trial metadata out of the outbox. No head => never scheduled as a rule.
    trial_id = uuid5(UUID(payload.request_id), "trial:" + user.user_id)
    db.execute(
        text("""INSERT INTO ops_notice_versions(rule_id,version,spec,status,actor)
        VALUES (:id,1,CAST(:spec AS jsonb),'草稿',:actor) ON CONFLICT DO NOTHING"""),
        dict(id=trial_id, spec=spec.model_dump_json(), actor=user.user_id),
    )
    if not db.scalar(
        text("""SELECT 1 FROM ops_notice_versions WHERE rule_id=:id AND version=1
        AND actor=:actor AND spec=CAST(:spec AS jsonb) AND status='草稿'"""),
        dict(id=trial_id, spec=spec.model_dump_json(), actor=user.user_id),
    ):
        raise fail("NOTICE_VERSION_CONFLICT")
    for target in spec.to:
        rt.enqueue(
            db,
            uuid5(UUID(payload.request_id), user.user_id + ":" + target),
            user.user_id,
            spec,
            target,
            "trial-ref:" + str(trial_id),
            now,
        )
    return success_response(request, data=Queued(count=len(spec.to)))


@router.get("/deliveries", response_model=SuccessEnvelope[list[Log], None])
def logs(request: Request, user: HistoryReader, db: runtime_db) -> SuccessEnvelope[list[Log], None]:
    refs = rt.accounts(db, user.user_id)
    if not refs:
        raise fail("NOTICE_ACCOUNT_DENIED", 403)
    rows = (
        db.execute(
            text("""SELECT o.id,coalesce(v.spec->>'name',o.title) title,
            o.target,o.status,o.attempts,
            o.reason,o.receipt,o.created_at,o.rule_id,o.version,
            v.spec->'account' as sources FROM ops_notice_outbox o
            LEFT JOIN ops_notice_versions v ON v.rule_id=o.rule_id AND v.version=o.version
            WHERE :root OR o.actor=:actor ORDER BY o.created_at DESC LIMIT 200"""),
            dict(root=user.is_super_admin, actor=user.user_id),
        ).mappings()
        if installed(db)
        else []
    )
    return success_response(
        request,
        data=[
            Log(**r)
            for r in rows
            if user.is_super_admin
            or not r["rule_id"]
            or (bound(r["sources"]) and bound(r["sources"]) <= refs)
        ],
    )
