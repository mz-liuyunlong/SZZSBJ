from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.modules.iam.rbac_repository import RbacRepository
from app.modules.iam.rbac_schemas import RbacRoleUpdateRequest


def test_metadata_patch_never_deletes_grants():
    session = Mock()
    payload = RbacRoleUpdateRequest(expected_version=1, name="新名")
    assert payload.permission_keys is None
    assert RbacRepository(session).set_role_permissions(role_key="sample", **payload.model_dump())
    assert session.execute.call_count == 1
    with pytest.raises(ValidationError):
        RbacRoleUpdateRequest(expected_version=1, permission_keys=None)
    assert RbacRoleUpdateRequest(expected_version=1, permission_keys=[]).permission_keys == []


def test_role_edit_diff_and_mixed_write_are_atomic():
    from app.core.api import ApiError
    from app.core.auth import Principal
    from app.modules.iam.rbac_service import RbacService

    svc = RbacService(Mock())
    svc.repository = Mock()
    svc._audit = Mock()
    svc.repository.get_role.return_value = dict(
        id=1, role_key="sample", name="old", version=2, permission_keys=["test:view"]
    )
    svc.repository.user_role_keys.return_value = ("sample",)
    page = "page:settings:role-management:view"
    edit = "action:settings:role-management:edit"
    grant = "action:settings:role-management:configure-permissions"

    def request(actions, role="sample", version=2, **updates):
        return svc.update_role(
            actor=Principal("7", frozenset({page, *actions})),
            role_key=role,
            payload=RbacRoleUpdateRequest(expected_version=version, **updates),
            audit=Mock(),
        )

    for actions, updates in [
        ([edit], dict(name="new", permission_keys=[])),
        ([grant], dict(name="new", permission_keys=[])),
        ([grant, edit], dict(permission_keys=[])),
        ([edit], dict(role="admin", name="new")),
        ([edit], dict(version=1)),
    ]:
        with pytest.raises(ApiError):
            request(actions, **updates)
    svc.repository.set_role_permissions.assert_not_called()
    svc._audit.assert_not_called()
    request([edit], name="new", permission_keys=["test:view"])
    assert svc.repository.set_role_permissions.call_args.kwargs["permission_keys"] is None
    assert svc._audit.call_args.kwargs["event_type"] == "role.metadata.updated"
