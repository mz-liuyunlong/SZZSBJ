"""Compose automation grants with the source's existing IAM access boundary."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.core.auth import Principal
from app.core.permissions import has_permission
from app.modules.iam.permission_catalog_v2 import action_permission_key
from app.modules.integration_sync.dependencies import require_source_account_scope

AUTOMATION_PAGE = "settings_business_config"
AUTOMATION_ACTIONS = frozenset(
    {"view", "edit", "preview", "publish", "control", "channel", "audit", "retry"}
)


def require_automation_access(
    *,
    session: Session,
    principal: Principal,
    action: str,
    source_permission_key: str,
    source_account_ref: str,
    field_permission_keys: Iterable[str] = (),
) -> None:
    """Fail closed unless both the module and source/field grants permit access.

    Account scope is resolved here from persisted IAM plus the configured
    integration account universe. A rule payload cannot supply its own grant.
    """
    if action not in AUTOMATION_ACTIONS:
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    module_key = action_permission_key(AUTOMATION_PAGE, f"automation-{action}")
    required = (module_key, source_permission_key, *field_permission_keys)
    if (
        not source_permission_key
        or source_permission_key != source_permission_key.strip()
        or not source_account_ref
        or source_account_ref != source_account_ref.strip()
        or any(not key or key != key.strip() for key in required)
        or any(not has_permission(principal, key) for key in required)
    ):
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    allowed_source_accounts = require_source_account_scope(principal, None, session)
    if source_account_ref not in allowed_source_accounts:
        raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
