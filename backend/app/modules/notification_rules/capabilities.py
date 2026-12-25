"""Explicit business configuration capabilities, never inherited from page visibility."""

from typing import Annotated

from fastapi import Depends

from app.core.api import ApiError, ErrorCode
from app.core.auth import Principal, require_principal
from app.core.permissions import has_any_permission, has_permission

PAGE = "page:settings:business-config:view"
PREFIX = "action:settings:business-config:"


def require_action(*names: str):
    def check(user: Annotated[Principal, Depends(require_principal)]) -> Principal:
        if not has_permission(user, PAGE) or not has_any_permission(
            user, tuple(PREFIX + name for name in names)
        ):
            raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
        return user

    return check


TargetReader = Annotated[
    Principal,
    Depends(require_action("notice-legacy", "notice-edit", "notice-trial", "notice-dispatch")),
]
ConnectorEditor = Annotated[Principal, Depends(require_action("connector-edit"))]
ConnectorTester = Annotated[Principal, Depends(require_action("connector-test"))]
RouteEditor = Annotated[Principal, Depends(require_action("route-edit"))]
TemplateEditor = Annotated[Principal, Depends(require_action("template-edit"))]
DecodoEditor = Annotated[Principal, Depends(require_action("decodo-edit"))]
LegacyEditor = Annotated[Principal, Depends(require_action("notice-legacy"))]
Dispatcher = Annotated[Principal, Depends(require_action("notice-dispatch"))]
Generator = Annotated[Principal, Depends(require_action("ai-generate"))]
HistoryReader = Annotated[Principal, Depends(require_action("notice-deliveries"))]
InstanceReader = Annotated[Principal, Depends(require_action("notice-instances"))]
AuditReader = Annotated[Principal, Depends(require_action("connector-audit"))]
UsageReader = Annotated[Principal, Depends(require_action("ai-usage"))]
StudioReader = Annotated[
    Principal,
    Depends(require_action("notice-edit", "notice-trial", "notice-send", "notice-deliveries")),
]
Editor = Annotated[Principal, Depends(require_action("notice-edit"))]
Tester = Annotated[Principal, Depends(require_action("notice-trial"))]
