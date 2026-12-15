"""The business callers select the protected child route without legacy fallback."""

from __future__ import annotations

from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.integrations.walmart.gateway import GatewayError
from app.modules.pmc_wfs import gateway as pmc
from app.modules.walmart_scf import child_gateway
from app.modules.wfs_fees.report_sync import store_route

STORE = "HK2614"


def _enable(monkeypatch):
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_PROTOCOL", "3")
    monkeypatch.setenv(child_gateway.ENABLE_ENV, "1")
    monkeypatch.setenv(child_gateway.HOSTS_ENV, '{"HK2614":"restricted-child"}')


def test_strict_route_requires_explicit_child_acceptance(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.delenv(child_gateway.ENABLE_ENV)
    with pytest.raises(GatewayError, match="WFS_STORE_SERVER_V3_REQUIRED"):
        child_gateway.child_route_selected(__import__("os").environ)
    assert not pmc.channel_can_write()


def test_pmc_constructs_protected_gateway_instead_of_legacy_token_route(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setenv(pmc.ROUTE_ENV, "store-server")
    monkeypatch.setenv("WFS_CREATION_MODE", "batch")
    monkeypatch.setenv(pmc.HOSTS_ENV, '{"HK2614":"legacy-child"}')
    monkeypatch.setenv("SZZSBJ_WALMART_SCF_STORE_ID_MAP", '{"123": "HK2614"}')
    transport = Mock()
    walmart = Mock()
    build = Mock(return_value=(walmart, transport))
    monkeypatch.setattr(child_gateway, "build_child_gateway", build)
    pmc._store_server_gateway.cache_clear()
    try:
        adapter = pmc.get_creation_gateway()
        assert adapter.enabled
        assert adapter._protected
        build.assert_called_once()
        assert build.call_args.kwargs["stores"] == frozenset({STORE})
    finally:
        pmc._store_server_gateway.cache_clear()


def test_protected_wfs_submission_requires_job_key_and_independent_approval(monkeypatch):
    _enable(monkeypatch)
    gateway, actor = Mock(), Mock()
    lookup = Mock(return_value=(gateway, actor))
    monkeypatch.setattr(store_route, "_gateway", lookup)
    caller = store_route.ReportCall()
    with pytest.raises(RuntimeError, match="WFS_REPORT_SUBMISSION_KEY_REQUIRED"):
        caller(STORE, "report_request_create")
    gateway.call.assert_not_called()
    job = Mock(id=uuid4(), submit_attempts=1)
    key = store_route.report_submission_key(job)
    caller(STORE, "report_request_create", submission_key=key)
    assert gateway.call.call_args.kwargs["approval_ref"] == key
    assert gateway.call.call_args.kwargs["idempotency_key"] == key
    assert lookup.call_args.args[-1] is True
