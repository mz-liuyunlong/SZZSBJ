"""打包单审批不要口令：有审批 / 驳回权限、有该账号数据范围就能操作（Rocky 2026-12-12）。"""

import typing
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.pmc_domestic import packing_router
from app.modules.pmc_domestic.packing_schemas import ApproveCommand, RejectCommand

SCOPE = frozenset({"synthetic"})


@pytest.fixture
def service(monkeypatch):
    # No passcode configuration anywhere: approval must still go through.
    monkeypatch.delenv("PMC_DOMESTIC_PASSCODE_SHA256", raising=False)
    fake = Mock()
    monkeypatch.setattr(packing_router, "PackingService", fake)
    monkeypatch.setattr(packing_router, "success_response", lambda request, *, data, meta: data)
    return fake


def test_approve_needs_no_passcode(service):
    ident = uuid4()
    command = ApproveCommand(
        source_account_ref="synthetic", candidate_version="a" * 64, idempotency_key=uuid4(), qty=1
    )
    packing_router.approve(None, ident, command, "session", Principal("actor-1"), SCOPE)
    service.assert_called_once_with("session")
    service.return_value.decide.assert_called_once_with(ident, command, "approve", "actor-1", SCOPE)


def test_reject_needs_no_passcode(service):
    ident = uuid4()
    command = RejectCommand(
        source_account_ref="synthetic",
        candidate_version="b" * 64,
        idempotency_key=uuid4(),
        note="数量不对",
    )
    packing_router.reject(None, ident, command, "session", Principal("actor-2"), SCOPE)
    service.return_value.decide.assert_called_once_with(ident, command, "reject", "actor-2", SCOPE)


def test_an_old_page_that_still_sends_a_passcode_is_not_refused(service):
    command = ApproveCommand(
        source_account_ref="synthetic",
        candidate_version="c" * 64,
        idempotency_key=uuid4(),
        qty=2,
        operator_name="当前登录用户",
        passcode="anything",
    )
    packing_router.approve(None, uuid4(), command, "session", Principal("actor-3"), SCOPE)
    service.return_value.decide.assert_called_once()


@pytest.mark.parametrize(
    ("alias", "permission"),
    [
        (packing_router.Approve, "action:pmc:domestic-warehouse-board:packing-approve"),
        (packing_router.Reject, "action:pmc:domestic-warehouse-board:packing-reject"),
    ],
)
def test_the_action_permission_still_decides(alias, permission):
    dependency = typing.get_args(alias)[1].dependency
    allowed = Principal("actor-ok", permissions=frozenset({permission}))
    assert dependency(allowed, None) is allowed
    with pytest.raises(ApiError):
        dependency(Principal("actor-no", permissions=frozenset()), None)
