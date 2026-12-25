"""Guard existing whole-dataset operations that cannot filter individual rows."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.core.auth import Principal, require_principal
from app.core.permissions import has_any_permission, has_permission
from app.db.session import get_db_session
from app.modules.iam.rbac_repository import RbacRepository


def require_global_access(
    *pages: str, action: str | None = None, scopes=("store", "source_account")
):
    def dependency(
        principal: Annotated[Principal, Depends(require_principal)],
        session: Annotated[Session, Depends(get_db_session)],
    ) -> Principal:
        if has_permission(principal, "*"):
            return principal
        if (
            not principal.user_id.isdecimal()
            or not has_any_permission(principal, pages)
            or (action and not has_permission(principal, action))
        ):
            raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
        uid = int(principal.user_id)
        repo = RbacRepository(session)
        # Check personal restrictions as well as the role. Never combine a page
        # from one role with unrelated unrestricted scopes on other roles.
        if all(
            "*" in repo.resolve_user_data_scope(user_id=uid, scope_type=k) for k in scopes
        ) and session.scalar(
            text("""
            SELECT 1 FROM app_user_roles u JOIN app_role_permissions p ON p.role_id=u.role_id
            JOIN app_role_data_scopes s ON s.role_id=u.role_id
            WHERE u.user_id=:uid AND p.permission_key=ANY(:pages)
              AND s.scope_value='*' AND s.scope_type=ANY(:scopes)
            GROUP BY u.role_id HAVING COUNT(DISTINCT s.scope_type)=:n LIMIT 1
        """),
            dict(uid=uid, pages=list(pages), scopes=list(scopes), n=len(scopes)),
        ):
            return principal
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)

    return dependency
