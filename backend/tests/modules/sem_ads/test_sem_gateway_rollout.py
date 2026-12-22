from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.db import session
from app.integrations.walmart import generic_client
from app.integrations.walmart.gateway import GatewayError
from app.modules.finance_walmart.routing import gateway_stores
from app.modules.sem_ads import sync
from app.modules.walmart_scf import persistence


@pytest.mark.parametrize(
    "mode,selected",
    [
        ("protected-shared-coexist", "CN9901"),
        ("protected-shared-coexist", "*"),
        ("protected-shared", ""),
    ],
)
def test_sem_routes_all_four_operations_without_fallback(monkeypatch, mode, selected):
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", mode)
    monkeypatch.setenv("SZZSBJ_FINANCE_WALMART_GATEWAY_SEM", selected)
    legacy = Mock()
    monkeypatch.setattr(generic_client, "call_walmart", legacy)
    monkeypatch.setattr(session, "get_session_factory", lambda: Mock())
    gateway = Mock(stores=frozenset({"CN9901", "CN9902"}))
    gateway.call.return_value = SimpleNamespace(status_code=200, data={"requestId": "request1"})
    builder = Mock(return_value=gateway)
    monkeypatch.setattr(persistence, "build_production_gateway", builder)
    call = sync.production_call()
    call.bind_heartbeat(lambda: None)
    call._ledger = Mock()
    call._ledger.has_open_for_actor.return_value = False
    if selected == "CN9901":
        call("CN9902", "POST", sync.BILLING_PATH, body={})
        legacy.assert_called_once()
        legacy.reset_mock()
        builder.assert_not_called()
    call("CN9901", "POST", sync.BILLING_PATH, body={})
    key = "sem:report:" + "a" * 64
    call(
        "CN9901",
        "POST",
        sync.REPORT_REQUEST_PATH,
        query=sync.REPORT_QUERY,
        body=sync.report_body(date(2026, 10, 28), date(2026, 12, 1)),
        submission_key=key,
    )
    call("CN9901", "GET", sync.REPORT_REQUEST_PATH + "/request1")
    call(
        "CN9901",
        "GET",
        sync.REPORT_DOWNLOAD_PATH,
        query={"requestId": "request1"},
        response_kind="zip",
    )
    assert [c.args[1] for c in gateway.call.call_args_list] == [
        "sem_billing_history",
        "report_request_create",
        "report_request_status_get",
        "report_download",
    ]
    submit = gateway.call.call_args_list[1].kwargs
    assert submit["approval_ref"] == submit["idempotency_key"] == key
    assert submit["actor"].uid == "walmart-sem-sync"
    gateway.call.side_effect = GatewayError("WALMART_PERMISSION_DENIED")
    with pytest.raises(sync.SemSyncError, match="WALMART_PERMISSION_DENIED"):
        call("CN9901", "POST", sync.BILLING_PATH, body={})
    legacy.assert_not_called()


@pytest.mark.parametrize("value", ["CN9901,,CN9902", "*,CN9901", "wrong"])
def test_invalid_finance_rollout_fails_closed(value):
    with pytest.raises(GatewayError, match="WALMART_FINANCE_ROUTE_INVALID"):
        gateway_stores("SEM", {"SZZSBJ_FINANCE_WALMART_GATEWAY_SEM": value})
