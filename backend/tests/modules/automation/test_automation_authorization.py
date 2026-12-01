from __future__ import annotations

import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.automation.authorization import require_automation_access
from app.modules.iam.permission_catalog_v2 import ACTIONS, PERMISSION_KEYS, action_permission_key

SOURCE = "page:products:listing-management:view"
FIELD = "field:sales:order-profit:gross-profit"
VIEW = action_permission_key("settings_business_config", "automation-view")


def _check(principal: Principal, *, fields: tuple[str, ...] = ()) -> None:
    require_automation_access(
        principal=principal,
        action="view",
        source_permission_key=SOURCE,
        source_account_ref="synthetic-account",
        allowed_source_accounts=frozenset({"synthetic-account"}),
        field_permission_keys=fields,
    )


def test_automation_grants_are_new_and_high_risk_actions_stay_high_risk() -> None:
    for action in ("view", "edit", "preview", "publish", "control", "channel", "audit", "retry"):
        assert (
            action_permission_key("settings_business_config", f"automation-{action}")
            in PERMISSION_KEYS
        )
    high_risk = {item.action_key for item in ACTIONS if item.risk_level == "high"}
    assert {
        "automation-publish",
        "automation-control",
        "automation-channel",
        "automation-retry",
    } <= high_risk


def test_module_grant_never_implies_source_or_field_access() -> None:
    with pytest.raises(ApiError):
        _check(Principal("1", frozenset({VIEW})))
    with pytest.raises(ApiError):
        _check(Principal("1", frozenset({VIEW, SOURCE})), fields=(FIELD,))
    _check(Principal("1", frozenset({VIEW, SOURCE, FIELD})), fields=(FIELD,))


def test_source_scope_and_unknown_action_fail_closed() -> None:
    principal = Principal("1", frozenset({VIEW, SOURCE}))
    with pytest.raises(ApiError):
        require_automation_access(
            principal=principal,
            action="view",
            source_permission_key=SOURCE,
            source_account_ref="other-account",
            allowed_source_accounts=frozenset({"synthetic-account"}),
        )
    with pytest.raises(ApiError):
        require_automation_access(
            principal=principal,
            action="unknown",
            source_permission_key=SOURCE,
            source_account_ref="synthetic-account",
            allowed_source_accounts=frozenset({"synthetic-account"}),
        )
