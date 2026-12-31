"""Mock-only SCF bridge tests: no network, secrets or production execution."""

import pytest

from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import PreparedRequest
from app.integrations.walmart.scf_bridge import GatewayRejected, ProtectedScfBridge
from app.integrations.walmart.unified_api import reviewed_registry


class FakeInvoker:
    def __init__(self, response: dict[str, object]) -> None:
        self.response = response
        self.calls: list[object] = []

    def invoke(self, payload: object) -> dict[str, object]:
        self.calls.append(payload)
        from app.integrations.walmart.contracts import sha256_hex

        return {
            **self.response,
            "protocol": 3,
            "contract_sha256": sha256_hex(payload["contract"]),
            "request_id": payload["auth"]["request_id"],
        }


def request(*, write: bool = False) -> PreparedRequest:
    if not write:
        return reviewed_registry().prepare("wfs_inventory", params={"limit": 1})
    return PreparedRequest(
        "wfs_inventory" if not write else "updateInventory",
        "GET" if not write else "PUT",
        "/v3/wfs/inventory",
        {},
        None if not write else {"sku": "fixture"},
        write,
    )


def signed(invoker):
    return ProtectedScfBridge(
        invoker,
        signer=ContractSigner.generate(kid="test-key", registry=reviewed_registry()),
        function_name="szzsbj-walmart-hk2615-executor",
    )


def test_mock_success_with_store_scope() -> None:
    fake = FakeInvoker(
        {
            "success": True,
            "store_code": "HK2615",
            "api_key": "wfs_inventory",
            "status_code": 200,
            "data": {"items": []},
        }
    )
    bridge = signed(fake)
    result = bridge.execute(
        store_code="HK2615",
        request=request(),
        approval_ref=None,
        actor={"kind": "system", "uid": "fixture"},
    )
    assert result.status_code == 200
    assert result.data == {"items": []}
    assert len(fake.calls) == 1


def test_write_stops_before_invocation_without_approval() -> None:
    fake = FakeInvoker({})
    bridge = signed(fake)
    with pytest.raises(GatewayRejected, match="WALMART_WRITE_APPROVAL_REQUIRED"):
        bridge.execute(
            store_code="HK2615",
            request=request(write=True),
            approval_ref=None,
            actor={"kind": "system", "uid": "fixture"},
        )
    assert fake.calls == []


def test_rejects_wrong_store() -> None:
    fake = FakeInvoker(
        {
            "success": True,
            "store_code": "HK2614",
            "api_key": "wfs_inventory",
            "status_code": 200,
            "data": {},
        }
    )
    with pytest.raises(GatewayRejected, match="WALMART_GATEWAY_SCOPE_MISMATCH"):
        signed(fake).execute(
            store_code="HK2615",
            request=request(),
            approval_ref=None,
            actor={"kind": "system", "uid": "fixture"},
        )


def test_rejects_sensitive_response() -> None:
    fake = FakeInvoker(
        {
            "success": True,
            "store_code": "HK2615",
            "api_key": "wfs_inventory",
            "status_code": 200,
            "data": {"AccessToken": "should_not_return"},
        }
    )
    with pytest.raises(GatewayRejected, match="WALMART_GATEWAY_SECRET_RESPONSE"):
        signed(fake).execute(
            store_code="HK2615",
            request=request(),
            approval_ref=None,
            actor={"kind": "system", "uid": "fixture"},
        )


def test_rejects_invoker_failure_without_leakage() -> None:
    class Broken:
        def invoke(self, payload: object) -> None:
            raise ValueError("sensitive data must not escape")

    with pytest.raises(GatewayRejected, match="^WALMART_GATEWAY_UNAVAILABLE$"):
        signed(Broken()).execute(
            store_code="HK2615",
            request=request(),
            approval_ref=None,
            actor={"kind": "system", "uid": "fixture"},
        )
