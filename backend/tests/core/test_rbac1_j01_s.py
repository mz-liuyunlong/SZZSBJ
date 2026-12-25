from unittest.mock import Mock

import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.iam.rbac_schemas import UserDataScopeUpdateRequest
from app.modules.iam.rbac_service import RbacService


def test_cash_account_is_distinct_and_rejects_unknown_or_mixed_scope():
    service = RbacService(Mock())
    service.repository = Mock()
    service.repository.registered_cash_accounts.return_value = {"wallet"}
    actor = Principal("1", frozenset({"*"}))
    service._assert_actor_can_grant_scopes(actor, (("cash_account", "wallet"),))
    for bad in [("missing",), ("wallet", "*")]:
        with pytest.raises(ApiError):
            service._assert_actor_can_grant_scopes(actor, tuple(("cash_account", v) for v in bad))
    assert UserDataScopeUpdateRequest(
        items=[], deny_scope_types=["cash_account"]
    ).deny_scope_types == ["cash_account"]
