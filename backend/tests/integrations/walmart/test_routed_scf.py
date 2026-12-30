"""Per-store SCF routing tests, using a synthetic cloud invoker."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.planner import WalmartPlanError
from app.integrations.walmart.routed_scf import RoutedScfGateway, create_scoped_client
from app.integrations.walmart.unified_api import reviewed_registry


def signing():
    return dict(
        signer=ContractSigner.generate(kid="test-key", registry=reviewed_registry()),
        owner_approval=sha256_hex,
    )


class MockCloudApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def request(self, service: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert service == "scf"
        event = json.loads(payload["ClientContext"])
        self.calls.append((event["store_code"], payload["FunctionName"]))
        reply = {
            "success": True,
            "status_code": 200,
            "store_code": event["store_code"],
            "api_key": event["contract"]["key"],
            "protocol": 3,
            "contract_sha256": sha256_hex(event["contract"]),
            "request_id": event["auth"]["request_id"],
            "data": {"items": []},
        }
        return {"Result": {"InvokeResult": 0, "RetMsg": json.dumps(reply)}}


def test_each_store_uses_own_cloud_function() -> None:
    api = MockCloudApi()
    client = create_scoped_client(
        reviewed_registry(),
        allowed_stores=frozenset({"HK2615", "CN2502"}),
        function_by_store={
            "HK2615": "szzsbj-walmart-hk2615-executor",
            "CN2502": "szzsbj-walmart-cn2502-executor",
        },
        cloud_api=api,
        **signing(),
    )
    assert (
        client.call(
            "HK2615",
            "wfs_inventory",
            params={"limit": 1},
            actor={"kind": "system", "uid": "fixture"},
        ).status_code
        == 200
    )
    assert (
        client.call(
            "CN2502",
            "wfs_inventory",
            params={"limit": 1},
            actor={"kind": "system", "uid": "fixture"},
        ).status_code
        == 200
    )
    assert api.calls == [
        ("HK2615", "szzsbj-walmart-hk2615-executor"),
        ("CN2502", "szzsbj-walmart-cn2502-executor"),
    ]


def test_shared_function_name_is_rejected() -> None:
    with pytest.raises(WalmartPlanError, match="WALMART_SHARED_FUNCTION_FORBIDDEN"):
        RoutedScfGateway(
            MockCloudApi(),
            function_by_store={
                "HK2615": "shared",
                "CN2502": "shared",
            },
        )


def test_missing_function_fails_closed() -> None:
    api = MockCloudApi()
    client = create_scoped_client(
        reviewed_registry(),
        allowed_stores=frozenset({"HK2615"}),
        function_by_store={"CN2502": "szzsbj-walmart-cn2502-executor"},
        cloud_api=api,
        **signing(),
    )
    with pytest.raises(WalmartPlanError, match="WALMART_STORE_GATEWAY_UNAVAILABLE"):
        client.call("HK2615", "wfs_inventory", actor={"kind": "system", "uid": "fixture"})
    assert api.calls == []


def test_routed_facade_preserves_zip_and_report_identity(monkeypatch):
    from app.integrations.walmart.contracts import PreparedRequest
    from app.integrations.walmart.scf_bridge import SafeResult

    gateway = RoutedScfGateway(
        MockCloudApi(), function_by_store={"HK2615": "synthetic"}, **signing()
    )
    monkeypatch.setattr(
        gateway._gateways["HK2615"],
        "execute",
        lambda **_: SafeResult(
            status_code=200,
            data=None,
            content_type="application/zip",
            zip_bytes=b"PK\x03\x04test",
            report_request_id="report-1",
        ),
    )
    result = gateway.execute(
        store_code="HK2615",
        approval_ref=None,
        request=PreparedRequest(
            key="report_download",
            method="GET",
            path="/v3/reports/downloadReport",
            query={},
            body=None,
            is_write=False,
            response_kind="zip",
        ),
    )
    assert result.zip_bytes == b"PK\x03\x04test"
    assert result.report_request_id == "report-1"
