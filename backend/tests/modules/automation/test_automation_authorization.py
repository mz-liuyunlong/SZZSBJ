from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.automation import authorization
from app.modules.automation.authorization import require_automation_access
from app.modules.iam.permission_catalog_v2 import ACTIONS, PERMISSION_KEYS, action_permission_key

SOURCE = "page:products:listing-management:view"
FIELD = "field:sales:order-profit:gross-profit"
VIEW = action_permission_key("settings_business_config", "automation-view")


@pytest.fixture(autouse=True)
def _synthetic_iam_scope(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    iam = MagicMock()
    iam.get_user.return_value = {"is_active": 1, "is_super_admin": 0}
    iam.user_role_keys.return_value = ("synthetic-role",)
    iam.permissions_for_roles.return_value = {VIEW, SOURCE, FIELD}
    monkeypatch.setattr(authorization, "RbacRepository", lambda _session: iam)
    monkeypatch.setattr(
        "app.modules.automation.authorization.require_source_account_scope",
        lambda _principal, _provider, _session: frozenset({"synthetic-account"}),
    )
    return iam


def _check(principal: Principal, *, fields: tuple[str, ...] = ()) -> None:
    require_automation_access(
        session=MagicMock(spec=Session),
        principal=principal,
        action="view",
        source_permission_key=SOURCE,
        source_account_ref="synthetic-account",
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
            session=MagicMock(spec=Session),
            principal=principal,
            action="view",
            source_permission_key=SOURCE,
            source_account_ref="other-account",
        )
    with pytest.raises(ApiError):
        require_automation_access(
            session=MagicMock(spec=Session),
            principal=principal,
            action="unknown",
            source_permission_key=SOURCE,
            source_account_ref="synthetic-account",
        )


def test_scope_is_resolved_from_existing_iam_not_caller_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = MagicMock(spec=Session)
    principal = Principal("1", frozenset({VIEW, SOURCE}))
    resolver = MagicMock(return_value=frozenset())
    monkeypatch.setattr(
        "app.modules.automation.authorization.require_source_account_scope", resolver
    )
    with pytest.raises(ApiError):
        require_automation_access(
            session=session,
            principal=principal,
            action="view",
            source_permission_key=SOURCE,
            source_account_ref="synthetic-account",
        )
    assert resolver.call_count == 1
    assert resolver.call_args.args[0].user_id == principal.user_id
    assert resolver.call_args.args[1:] == (None, session)


def test_role_revocation_and_disabled_user_reject_stale_principal(
    _synthetic_iam_scope: MagicMock,
) -> None:
    principal = Principal("1", frozenset({VIEW, SOURCE, FIELD}))
    _check(principal, fields=(FIELD,))
    _synthetic_iam_scope.permissions_for_roles.return_value = {VIEW, SOURCE}
    with pytest.raises(ApiError):
        _check(principal, fields=(FIELD,))
    _synthetic_iam_scope.permissions_for_roles.return_value = {VIEW, SOURCE, FIELD}
    _synthetic_iam_scope.get_user.return_value = {"is_active": 0, "is_super_admin": 0}
    with pytest.raises(ApiError):
        _check(principal, fields=(FIELD,))


def test_demoted_admin_does_not_keep_wildcard(
    _synthetic_iam_scope: MagicMock,
) -> None:
    principal = Principal("1", frozenset({"*"}))
    _synthetic_iam_scope.get_user.return_value = {"is_active": 1, "is_super_admin": 1}
    _check(principal)
    _synthetic_iam_scope.get_user.return_value = {"is_active": 1, "is_super_admin": 0}
    _synthetic_iam_scope.permissions_for_roles.return_value = set()
    with pytest.raises(ApiError):
        _check(principal)


def test_persisted_iam_scope_intersects_configured_account_universe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Exercise the real existing dependency instead of the synthetic scope stub.
    from app.modules.integration_sync import dependencies

    monkeypatch.setattr(
        authorization,
        "require_source_account_scope",
        dependencies.require_source_account_scope,
    )
    configured = MagicMock()
    configured.list_configured_source_account_refs.return_value = {
        "synthetic-account",
        "other-account",
    }
    scoped = MagicMock()
    scoped.resolve_user_data_scope.return_value = {"synthetic-account"}
    monkeypatch.setattr(dependencies, "IntegrationSyncRepository", lambda _session: configured)
    monkeypatch.setattr(dependencies, "RbacRepository", lambda _session: scoped)
    session = MagicMock(spec=Session)
    principal = Principal("1", frozenset({VIEW, SOURCE}))
    require_automation_access(
        session=session,
        principal=principal,
        action="view",
        source_permission_key=SOURCE,
        source_account_ref="synthetic-account",
    )
    with pytest.raises(ApiError):
        require_automation_access(
            session=session,
            principal=principal,
            action="view",
            source_permission_key=SOURCE,
            source_account_ref="other-account",
        )
    scoped.resolve_user_data_scope.assert_called_with(user_id=1, scope_type="source_account")
