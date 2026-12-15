"""Tencent TC3 / SSM / SCF mocked tests. No external API calls."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.integrations.walmart.tencent_api import (
    PROTECTED_SCF_READ_TIMEOUT_SECONDS,
    TOKEN_BROKER_SCF_READ_TIMEOUT_SECONDS,
    TemporaryTencentIdentity,
    TencentApiClient,
    TencentApiRejected,
    tc3_headers,
)
from app.integrations.walmart.tencent_scf import ScfInvokeRejected, TencentScfInvoker
from app.integrations.walmart.tencent_ssm import SsmRejected, TencentSsmResolver


def fake_identity() -> TemporaryTencentIdentity:
    return TemporaryTencentIdentity("fixture-id", "fixture-key", "fixture-session")


def test_tc3_headers_signed_but_never_print_credentials() -> None:
    identity = fake_identity()
    headers = tc3_headers("scf", b"{}", identity, region="ap-guangzhou", timestamp=1700000000)
    assert headers["X-TC-Action"] == "Invoke"
    assert headers["X-TC-Version"] == "2018-04-16"
    assert "Signature=" in headers["Authorization"]
    assert "fixture-key" not in repr(identity)
    with pytest.raises(TencentApiRejected, match="TC_SERVICE_NOT_ALLOWED"):
        tc3_headers("other", b"{}", identity, region="ap-guangzhou", timestamp=1)


def test_tencent_transport_action_allowlist() -> None:
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.headers["X-TC-Action"] == "GetSecretValue":
            body: dict[str, Any] = {"Response": {"SecretString": "{}"}}
        else:
            body = {"Response": {"Result": {"InvokeResult": 0, "RetMsg": "{}"}}}
        return httpx.Response(200, json=body)

    client = TencentApiClient(fake_identity(), transport=httpx.MockTransport(respond))
    assert client.request("ssm", {"SecretName": "fixture", "VersionId": "v1"})
    assert client.request("scf", {"FunctionName": "fixture"})
    assert len(calls) == 2
    assert calls[0].url.host == "ssm.tencentcloudapi.com"
    assert calls[1].url.host == "scf.tencentcloudapi.com"
    with pytest.raises(TencentApiRejected, match="TC_SERVICE_NOT_ALLOWED"):
        client.request("other", {})


class FakeTencentApi:
    def __init__(self, response: dict[str, Any]) -> None:
        self.response = response
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def request(self, service: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.requests.append((service, payload))
        return self.response


def test_ssm_resolves_exact_store_secret_only() -> None:
    api = FakeTencentApi(
        {
            "SecretString": json.dumps(
                {
                    "WALMART_CLIENT_ID": "synthetic-id",
                    "WALMART_CLIENT_SECRET": "synthetic-secret",
                    "WALMART_MARKET": "us",
                }
            )
        }
    )
    resolver = TencentSsmResolver(api, approved_stores=frozenset({"HK2615"}), version="v1")
    secret = resolver.get_store_credentials("HK2615")
    assert secret.client_id == "synthetic-id"
    assert "synthetic-secret" not in repr(secret)
    assert api.requests == [("ssm", {"SecretName": "walmart-HK2615", "VersionId": "v1"})]
    with pytest.raises(SsmRejected, match="SSM_STORE_FORBIDDEN"):
        resolver.get_store_credentials("CN2502")


def test_scf_invokes_with_client_context() -> None:
    api = FakeTencentApi(
        {
            "Result": {
                "InvokeResult": 0,
                "RetMsg": json.dumps({"success": True, "store_code": "HK2615"}),
            }
        }
    )
    invoker = TencentScfInvoker(api, function_name="szzsbj-walmart-prod-executor")
    assert invoker.invoke({"operation": "health"})["success"] is True
    service, payload = api.requests[0]
    assert service == "scf"
    assert payload["InvocationType"] == "RequestResponse"
    assert json.loads(payload["ClientContext"]) == {"operation": "health"}
    assert payload["LogType"] == "None"


def test_scf_rejects_provider_errors_without_data_leak() -> None:
    api = FakeTencentApi({"Result": {"InvokeResult": 1, "RetMsg": "sensitive"}})
    invoker = TencentScfInvoker(api, function_name="szzsbj-walmart-prod-executor")
    with pytest.raises(ScfInvokeRejected, match="SCF_INVOKE_FAILED"):
        invoker.invoke({"operation": "health"})


def test_protected_invoke_waits_longer_but_ssm_keeps_short_timeout() -> None:
    timeouts = {}

    def respond(request: httpx.Request) -> httpx.Response:
        timeouts[request.headers["X-TC-Action"]] = request.extensions["timeout"]
        return httpx.Response(200, json={"Response": {}})

    client = TencentApiClient(
        fake_identity(),
        transport=httpx.MockTransport(respond),
        scf_read_timeout=PROTECTED_SCF_READ_TIMEOUT_SECONDS,
    )
    client.request("ssm", {})
    client.request("scf", {})
    assert timeouts["GetSecretValue"]["read"] == 12.0
    assert timeouts["Invoke"] == {"connect": 5.0, "read": 270.0, "write": 12.0, "pool": 5.0}
    with pytest.raises(TencentApiRejected, match="TC_TIMEOUT_INVALID"):
        TencentApiClient(fake_identity(), scf_read_timeout=301.0)


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_strict_mode_rejects_old_marketplace_alias_before_network(monkeypatch, version):
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    client = TencentApiClient(
        fake_identity(),
        transport=httpx.MockTransport(lambda request: pytest.fail("legacy network call")),
    )
    with pytest.raises(TencentApiRejected, match="WALMART_USE_PUBLIC_GATEWAY"):
        client.request(
            "scf",
            {
                "FunctionName": "szzsbj-walmart-cn2601-executor",
                "Qualifier": "stable",
                "ClientContext": json.dumps({"version": version, "operation": "marketplace_call"}),
            },
        )


def test_legacy_token_broker_timeout_and_strict_raw_token_denial(monkeypatch) -> None:
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "legacy")
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"Response": {}})

    client = TencentApiClient(fake_identity(), transport=httpx.MockTransport(respond))
    payload = {
        "FunctionName": "szzsbj-walmart-cn2601-token-broker",
        "Qualifier": "stable",
        "ClientContext": json.dumps(
            {"version": 1, "operation": "issue_store_token", "store_code": "CN2601"}
        ),
    }
    client.request("scf", payload)
    assert calls[0].extensions["timeout"]["read"] == TOKEN_BROKER_SCF_READ_TIMEOUT_SECONDS
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    for changed in (
        {},
        {"FunctionName": "szzsbj-walmart-cn2602-token-broker"},
        {"FunctionName": "legacy-generic-proxy"},
        {"Qualifier": "$LATEST"},
        {"Namespace": "other"},
    ):
        with pytest.raises(TencentApiRejected, match="WALMART_USE_PUBLIC_GATEWAY"):
            client.request("scf", {**payload, **changed})
    assert len(calls) == 1


def test_invalid_public_execution_mode_never_downgrades(monkeypatch) -> None:
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "typo")
    client = TencentApiClient(
        fake_identity(),
        transport=httpx.MockTransport(lambda request: pytest.fail("unexpected network call")),
    )
    with pytest.raises(TencentApiRejected, match="WALMART_PUBLIC_EXECUTION_MODE_INVALID"):
        client.request("scf", {"FunctionName": "legacy-generic-proxy"})


def test_strict_broker_alias_accepts_only_store_bound_v3(monkeypatch):
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"Response": {}})

    client = TencentApiClient(fake_identity(), transport=httpx.MockTransport(respond))
    function = "szzsbj-walmart-cn2601-token-broker"
    event = {
        "version": 3,
        "operation": "marketplace_call",
        "store_code": "CN2601",
        "function_name": function,
    }
    payload = {
        "FunctionName": function,
        "Qualifier": "protected-child",
        "ClientContext": json.dumps(event),
    }
    client.request("scf", payload)
    for bad in (
        {**event, "version": 1, "operation": "issue_store_token"},
        {**event, "store_code": "CN2602"},
        {**event, "function_name": "szzsbj-walmart-cn2602-token-broker"},
    ):
        with pytest.raises(TencentApiRejected, match="WALMART_USE_PUBLIC_GATEWAY"):
            client.request("scf", {**payload, "ClientContext": json.dumps(bad)})
    with pytest.raises(TencentApiRejected, match="WALMART_USE_PUBLIC_GATEWAY"):
        client.request("scf", {**payload, "Qualifier": "stable"})
    assert len(requests) == 1
