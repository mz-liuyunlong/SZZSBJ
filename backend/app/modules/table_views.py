"""Account-owned table layouts. Each page registers its own static route and policy."""

import logging
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import require_permission
from app.db.session import get_db_session
from app.modules.product_management.models import UserTableView

audit = logging.getLogger("audit.table_views")
Name = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=40, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]
PREFIX = "tpl:"


@dataclass(frozen=True)
class TableViewPolicy:
    page: str
    path: str
    permission: str
    fixed: tuple[str, ...]
    allowed: frozenset[str]


class SaveView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    keys: list[str] = Field(min_length=1)


class NamedView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name


class Template(NamedView):
    keys: list[str]


class TableViews(BaseModel):
    applied: list[str] | None = None
    templates: list[Template] = Field(default_factory=list)


Response = SuccessEnvelope[TableViews, dict[str, str]]
Database = Annotated[Session, Depends(get_db_session)]


def table_view_router(policy: TableViewPolicy) -> APIRouter:
    router = APIRouter(
        tags=["个人列模板"],
        responses={status: {"model": ErrorEnvelope} for status in (401, 403, 404, 409, 422)},
    )
    owner = Annotated[Principal, Depends(require_permission(policy.permission))]

    def scope(user: str):
        return (UserTableView.principal_ref == user, UserTableView.page_key == policy.page)

    def read(request: Request, session: Session, user: str) -> Response:
        rows = session.execute(
            select(UserTableView.view_key, UserTableView.applied_column_keys_json)
            .where(*scope(user), UserTableView.schema_version == 1)
            .order_by(UserTableView.view_key)
        )
        result = TableViews()
        for key, stored in rows:
            # Old layouts may contain fields retired since the last save.
            keys = list(dict.fromkeys([*policy.fixed, *(k for k in stored if k in policy.allowed)]))
            if key == "default":
                result.applied = keys
            elif key.startswith(PREFIX):
                result.templates.append(Template(name=key[len(PREFIX) :], keys=keys))
        return success_response(request, data=result, meta={"page": policy.page})

    @router.get(policy.path, response_model=Response, name=f"{policy.page}_get_table_views")
    def get_views(request: Request, session: Database, principal: owner) -> Response:
        return read(request, session, principal.user_id)

    @router.put(policy.path, response_model=Response, name=f"{policy.page}_save_table_view")
    def save_view(
        request: Request, payload: SaveView, session: Database, principal: owner
    ) -> Response:
        user = principal.user_id
        keys = payload.keys
        if (
            tuple(keys[: len(policy.fixed)]) != policy.fixed
            or len(keys) != len(set(keys))
            or not set(keys) <= policy.allowed
        ):
            raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422)
        statement = insert(UserTableView).values(
            principal_ref=user,
            page_key=policy.page,
            schema_version=1,
            view_key=PREFIX + payload.name if payload.name else "default",
            applied_column_keys_json=keys,
            column_widths_json={},
        )
        unique = ["principal_ref", "page_key", "view_key"]
        if payload.name:
            statement = statement.on_conflict_do_nothing(index_elements=unique)
        else:
            statement = statement.on_conflict_do_update(
                index_elements=unique,
                set_={"applied_column_keys_json": keys, "updated_at": func.now()},
            )
        if session.scalar(statement.returning(UserTableView.id)) is None:
            raise ApiError(code="TABLE_VIEW_NAME_EXISTS", status_code=409)
        result = read(request, session, user)
        session.commit()
        audit.info(
            "table_view %s saved actor=%s page=%s",
            "template" if payload.name else "default",
            user,
            policy.page,
        )
        return result

    @router.delete(policy.path, response_model=Response, name=f"{policy.page}_delete_table_view")
    def remove_view(
        request: Request, payload: NamedView, session: Database, principal: owner
    ) -> Response:
        user = principal.user_id
        deleted = session.scalar(
            delete(UserTableView)
            .where(*scope(user), UserTableView.view_key == PREFIX + payload.name)
            .returning(UserTableView.id)
        )
        if deleted is None:
            raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
        result = read(request, session, user)
        session.commit()
        audit.info("table_view template deleted actor=%s page=%s", user, policy.page)
        return result

    return router
