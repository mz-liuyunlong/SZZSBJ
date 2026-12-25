"""Journal capabilities. A source account does not confer a cash account grant."""

import logging
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, get_request_id
from app.core.auth import Principal
from app.core.permissions import has_permission, require_permission
from app.db.session import get_db_session
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.iam.repository import IamRepository

from .journal import part_refs
from .models import FinanceCashLine, FinanceCashLineState

PAGE = "page:finance:cash-flow:view"
PREFIX = "action:finance:cash-flow:journal-"
EVENTS = {
    "review1_undo": "review1-undo",
    "review2_undo": "review2-undo",
    "exclude": "exclude",
    "unexclude": "unexclude",
    "review1_pass": "review1",
    "review1_reject": "reject1",
    "review2_pass": "review2",
    "review2_reject": "reject2",
    "set_text": "edit-text",
    "set_part_text": "edit-text",
    "set_category": "edit-category",
    "set_part_category": "edit-category",
    "attach_ref": "attach",
    "attach_part_ref": "attach",
    "detach_ref": "detach",
    "detach_part_ref": "detach",
    "set_cny": "set-cny",
    "confirm_fee": "confirm-fee",
    "split": "split",
    "unsplit": "unsplit",
}
PAIRS = {"pair": "pair", "unpair": "unpair"}


def denied() -> None:
    raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)


@dataclass(frozen=True)
class JournalAccess:
    principal: Principal
    accounts: frozenset[str]

    @property
    def user_id(self) -> str:
        return self.principal.user_id

    @property
    def full(self) -> bool:
        return "*" in self.accounts

    def allowed(self, action: str) -> bool:
        return has_permission(self.principal, PREFIX + action)

    def check_event(self, kind: str, *, pair: bool = False) -> None:
        action = (PAIRS if pair else EVENTS).get(kind)
        if not action or not self.allowed(action):
            raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)

    def check_accounts(self, *keys: str) -> None:
        if not self.full and (not keys or not all(keys) or not set(keys) <= self.accounts):
            denied()

    def visible_alert(self, key: str) -> bool:
        ref = key.partition("|")[2]
        return self.full or (":" in ref and ref.split(":", 1)[0] in self.accounts)

    def visible_refs(self, session: Session) -> set[str]:
        owners: dict[str, set[str]] = defaultdict(set)
        for key, refs, parts in session.execute(
            select(
                FinanceCashLine.account_key, FinanceCashLineState.refs, FinanceCashLineState.parts
            )
            .join(FinanceCashLineState, FinanceCashLineState.line_uid == FinanceCashLine.line_uid)
            .where(FinanceCashLine.voided_at.is_(None))
        ):
            for ref in [*(refs or []), *part_refs(parts)]:
                owners[ref].add(key)
        return {ref for ref, keys in owners.items() if keys <= self.accounts}

    def check_refs(self, session: Session, refs: list[str]) -> None:
        if not self.full and refs and not set(refs) <= self.visible_refs(session):
            denied()


def journal_access(
    action: str = "", *, global_only: bool = False
) -> Callable[..., Iterator[JournalAccess]]:
    def resolve(
        request: Request,
        principal: Annotated[Principal, Depends(require_permission(PAGE))],
        session: Annotated[Session, Depends(get_db_session)],
    ) -> Iterator[JournalAccess]:
        try:
            access = validate(principal, session)
            yield access
        except ApiError as error:
            logging.getLogger("app.finance_cashflow").warning(
                "journal_denied actor=%s action=%s status=%s code=%s request_id=%s",
                principal.user_id,
                action or "view",
                error.status_code,
                error.code,
                get_request_id(request),
            )
            raise

    def validate(principal: Principal, session: Session) -> JournalAccess:
        options = (
            EVENTS.values()
            if action == "event"
            else PAIRS.values()
            if action == "pair-event"
            else (action,)
        )
        if action and not any(has_permission(principal, PREFIX + op) for op in options):
            raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
        if has_permission(principal, "*"):
            accounts = frozenset({"*"})
        elif principal.user_id.isdecimal():
            accounts = frozenset(
                RbacRepository(session).resolve_user_data_scope(
                    user_id=int(principal.user_id), scope_type="cash_account"
                )
            )
        else:
            accounts = frozenset()
        access = JournalAccess(principal, accounts)
        if not accounts or (global_only and not access.full):
            denied()
        return access

    return resolve


SYNC_REASON = "财务手动同步审批单"


def sync_still_allowed(session: Session, actor: str | None) -> bool:
    if not actor or not actor.isdecimal():
        return False
    uid = int(actor)
    user = IamRepository(session).get_user_by_id(uid)
    if not user or not user["is_active"]:
        return False
    if user["is_super_admin"]:
        return True
    repo = RbacRepository(session)
    keys = repo.permissions_for_roles(repo.user_role_keys(uid))
    return {PAGE, PREFIX + "sync"} <= keys and "*" in repo.resolve_user_data_scope(
        user_id=uid, scope_type="cash_account"
    )
