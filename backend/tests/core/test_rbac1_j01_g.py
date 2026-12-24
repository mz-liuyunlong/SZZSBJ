from unittest.mock import Mock, patch

import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.finance_cashflow.access import (
    EVENTS,
    PAGE,
    PAIRS,
    PREFIX,
    JournalAccess,
    sync_still_allowed,
)


@pytest.mark.parametrize(("kind", "op"), [*EVENTS.items(), *PAIRS.items()])
def test_specific_grant(kind, op):
    access = JournalAccess(Principal("1", frozenset({PAGE, PREFIX + op})), frozenset({"a"}))
    access.check_event(kind, pair=kind in PAIRS)
    access.check_accounts("a")
    with pytest.raises(ApiError):
        access.check_accounts("a", "b")
    for other, action in {
        **EVENTS,
        **PAIRS,
        "auto_reset": "internal",
        "unknown": "unknown",
    }.items():
        if action != op:
            with pytest.raises(ApiError):
                access.check_event(other, pair=other in PAIRS)


def test_sync_rechecks_active_user_permissions_and_full_scope():
    with (
        patch("app.modules.finance_cashflow.access.IamRepository") as iam,
        patch("app.modules.finance_cashflow.access.RbacRepository") as rb,
    ):
        user = {"is_active": True, "is_super_admin": False}
        iam.return_value.get_user_by_id.return_value = user
        repo = rb.return_value
        repo.permissions_for_roles.return_value = {PAGE, PREFIX + "sync"}
        repo.resolve_user_data_scope.return_value = ["*"]
        assert sync_still_allowed(Mock(), "5")
        user["is_active"] = False
        assert not sync_still_allowed(Mock(), "5")
        user["is_active"] = True
        repo.resolve_user_data_scope.return_value = ["wallet"]
        assert not sync_still_allowed(Mock(), "5")
        repo.resolve_user_data_scope.return_value = ["*"]
        repo.permissions_for_roles.return_value = {PAGE}
        assert not sync_still_allowed(Mock(), "5")
