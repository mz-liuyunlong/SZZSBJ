"""Resolve read scope independently from business decision authority."""

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.core.permissions import has_permission, is_approval_admin

VIEW_ALL = "action:data-center:approval-workspace:view-all"
ARR05_REVIEWER_USERNAME = "linxiang"


def can_view_all(principal: Principal) -> bool:
    return has_permission(principal, VIEW_ALL)


def is_arr05_reviewer(session: Session, principal: Principal) -> bool:
    if is_approval_admin(principal):
        return True
    if not principal.user_id.isdecimal():
        return False
    return bool(
        session.scalar(
            text(
                "SELECT 1 FROM app_users WHERE id=:actor "
                "AND username=:reviewer AND is_active::int=1"
            ),
            {"actor": int(principal.user_id), "reviewer": ARR05_REVIEWER_USERNAME},
        )
    )
