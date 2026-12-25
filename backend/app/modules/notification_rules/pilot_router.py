"""Privileged controls for the scoped notification rules pilot."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError, SuccessEnvelope, success_response
from app.db.session import get_session_factory

from .capabilities import Dispatcher, HistoryReader
from .engine import RuleSpec
from .router import decode_rule, read_rule
from .runtime_repository import RuntimeRepository
from .runtime_schemas import ActivatePilot, DeliveryRead, PilotRead, TestDelivery
from .runtime_service import bind_pilot, configured_pilot, queue_test, read_pilot, require_config

router = APIRouter(
    prefix="/api/business-rules/notification-rules/pilot", tags=["Notification rules"]
)


def runtime_session():
    with get_session_factory().begin() as session:
        yield session


runtime_db = Annotated[Session, Depends(runtime_session, scope="function")]


def storage_ready(session: Session) -> bool:
    return bool(
        session.scalar(
            text(
                "SELECT to_regclass('ops_notification_pilot') IS NOT NULL "
                "AND to_regclass('ops_notification_deliveries') IS NOT NULL"
            )
        )
    )


def require_storage(session: Session) -> None:
    if not storage_ready(session):
        raise ApiError(code="NOTIFICATION_PILOT_STORAGE_UNAVAILABLE", status_code=409)


@router.get("")
def pilot(request: Request, _: Dispatcher, session: runtime_db) -> SuccessEnvelope[PilotRead, None]:
    config = configured_pilot()
    ready = storage_ready(session)
    current = RuntimeRepository(session).pilot() if ready else None
    return success_response(request, data=read_pilot(config if ready else None, current))


@router.post("/activate")
def activate(
    request: Request,
    body: ActivatePilot,
    principal: Dispatcher,
    session: runtime_db,
) -> SuccessEnvelope[PilotRead, None]:
    config = require_config()
    require_storage(session)
    repo = RuntimeRepository(session)
    repo.lock()
    row = read_rule(session, body.rule_id, lock=True)
    if row is None:
        raise ApiError(code="RULE_NOT_FOUND", status_code=404)
    if row["version"] != body.expected_version:
        raise ApiError(code="NOTIFICATION_PILOT_RULE_CHANGED", status_code=409)
    _, spec = decode_rule(row)
    data = bind_pilot(
        repo,
        config,
        rule_id=body.rule_id,
        version=body.expected_version,
        rule=RuleSpec.model_validate(spec),
        actor=str(principal.user_id),
    )
    return success_response(request, data=data)


@router.post("/pause")
def pause(
    request: Request, principal: Dispatcher, session: runtime_db
) -> SuccessEnvelope[PilotRead, None]:
    require_storage(session)
    repo = RuntimeRepository(session)
    repo.lock()
    repo.pause(str(principal.user_id))
    return success_response(request, data=read_pilot(configured_pilot(), None))


@router.post("/test")
def enqueue_test(
    request: Request,
    body: TestDelivery,
    principal: Dispatcher,
    session: runtime_db,
) -> SuccessEnvelope[DeliveryRead, None]:
    config = require_config()
    require_storage(session)
    repo = RuntimeRepository(session)
    repo.lock()
    result = queue_test(repo, config, body.request_id, str(principal.user_id), datetime.now(UTC))
    return success_response(request, data=result)


@router.get("/deliveries")
def deliveries(
    request: Request,
    _: HistoryReader,
    session: runtime_db,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> SuccessEnvelope[list[DeliveryRead], None]:
    rows = RuntimeRepository(session).list_deliveries(limit) if storage_ready(session) else []
    return success_response(request, data=[DeliveryRead.model_validate(row) for row in rows])
