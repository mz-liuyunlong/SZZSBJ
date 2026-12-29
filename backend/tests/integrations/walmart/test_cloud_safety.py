"""Offline denial tests for the independent cloud admission boundary."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from app.integrations.walmart.cloud_safety import (
    MODE_ENV,
    CloudSafetyGate,
    security_mode,
)
from app.integrations.walmart.contracts import ContractError

RATES = [{"group": "ci", "limit": 2, "window_ms": 60000}]


class FakeControl:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[tuple[Any, ...]] = []

    def eval(self, *args: Any) -> Any:
        self.calls.append(args)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.mark.parametrize(
    ("result", "error"),
    [
        (0, "WALMART_CLOUD_HALTED"),
        (2, "WALMART_CLOUD_QUOTA_DENIED"),
        (3, "WALMART_CLOUD_KEY_DENIED"),
        (4, "WALMART_CLOUD_APPROVAL_DENIED"),
        (-1, "WALMART_CLOUD_CONTROL_UNAVAILABLE"),
        (None, "WALMART_CLOUD_CONTROL_UNAVAILABLE"),
        (True, "WALMART_CLOUD_CONTROL_UNAVAILABLE"),
        (RuntimeError("private diagnostic"), "WALMART_CLOUD_CONTROL_UNAVAILABLE"),
    ],
)
def test_control_denials(result: Any, error: str) -> None:
    client = FakeControl(result)
    with pytest.raises(ContractError, match=error):
        CloudSafetyGate(client).admit("synthetic-request", key_id="synthetic-key")
    assert len(client.calls) == 1


def test_admission_uses_fixed_global_keys_and_digest() -> None:
    client = FakeControl(1)
    CloudSafetyGate(client).admit("synthetic-request", key_id="synthetic-key")
    _, count, control, last, audit, digest, key_digest = client.calls[0]
    assert count == 3
    assert control == "{walmart-cloud-safety}:control"
    assert last == "{walmart-cloud-safety}:last-admission"
    assert audit == "{walmart-cloud-safety}:audit"
    assert digest == hashlib.sha256(b"synthetic-request").hexdigest()
    assert key_digest == hashlib.sha256(b"synthetic-key").hexdigest()


@pytest.mark.parametrize("request_id", ["", "x" * 129])
def test_invalid_request_id_denied_without_redis(request_id: str) -> None:
    client = FakeControl(1)
    with pytest.raises(ContractError, match="WALMART_CLOUD_CONTROL_UNAVAILABLE"):
        CloudSafetyGate(client).admit(request_id, key_id="synthetic-key")
    assert not client.calls


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("protected-read", "protected-read"),
        ("protected-contracts", "protected-contracts"),
        ("legacy", "legacy"),
        ("halted", "halted"),
        ("unknown", "halted"),
        ("", "halted"),
    ],
)
def test_security_mode(value: str, expected: str) -> None:
    assert security_mode({MODE_ENV: value}) == expected


def test_missing_control_configuration_denied() -> None:
    with pytest.raises(ContractError, match="WALMART_CLOUD_CONTROL_UNAVAILABLE"):
        CloudSafetyGate.from_env({})


@pytest.mark.parametrize("key_id", ["", "x" * 129])
def test_invalid_key_id_denied_without_redis(key_id: str) -> None:
    client = FakeControl(1)
    with pytest.raises(ContractError, match="WALMART_CLOUD_CONTROL_UNAVAILABLE"):
        CloudSafetyGate(client).admit("synthetic-request", key_id=key_id)
    assert not client.calls


def test_write_approval_is_bound_to_exact_digest_and_separate_consumption_state() -> None:
    client = FakeControl(1)
    approval_digest = "a" * 64
    CloudSafetyGate(client).admit(
        "synthetic-request", key_id="synthetic-key", approval_digest=approval_digest
    )
    assert client.calls[0][1] == 4
    assert client.calls[0][5] == "{walmart-cloud-safety}:consumed-approvals"
    assert client.calls[0][-1] == approval_digest


@pytest.mark.parametrize("digest", ["", "a" * 63, "z" * 64])
def test_invalid_approval_digest_is_denied_without_redis(digest: str) -> None:
    client = FakeControl(1)
    with pytest.raises(ContractError, match="WALMART_CLOUD_CONTROL_UNAVAILABLE"):
        CloudSafetyGate(client).admit(
            "synthetic-request", key_id="synthetic-key", approval_digest=digest
        )
    assert not client.calls


@pytest.mark.parametrize("scope", ["", "contract:HK2614:bad", "contract:other:" + "a" * 64])
def test_shared_contract_scope_invalid(scope: str) -> None:
    client = FakeControl(1)
    with pytest.raises(ContractError, match="WALMART_CLOUD_CONTROL_UNAVAILABLE"):
        CloudSafetyGate(client).admit(
            "synthetic-request", key_id="test", rate_rules=RATES, contract_scope=scope
        )
    assert not client.calls


@pytest.mark.parametrize("approval", [None, "b" * 64])
def test_shared_contract_admission_binds_scope_without_changing_approval(approval) -> None:
    scope = "contract:HK2614:" + "a" * 64
    client = FakeControl(1)
    CloudSafetyGate(client).admit(
        "synthetic-request",
        key_id="test",
        approval_digest=approval,
        rate_rules=RATES,
        contract_scope=scope,
    )
    args = client.calls[0]
    assert args[1] == (3 if approval is None else 4)
    assert args[-3:-1] == (approval or "", scope)
    assert args[3] == "{walmart-cloud-safety}:rates:v1:HK2614"
    assert args[-1] == '[["ci",2,60000]]'


def test_shared_contract_denial_is_fail_closed() -> None:
    client = FakeControl(5)
    with pytest.raises(ContractError, match="WALMART_CLOUD_CONTRACT_DENIED"):
        CloudSafetyGate(client).admit(
            "synthetic-request",
            key_id="test",
            rate_rules=RATES,
            contract_scope="contract:HK2614:" + "a" * 64,
        )


@pytest.mark.parametrize(
    "rules", [None, [], RATES * 2, [{**RATES[0], "limit": 0}], [{**RATES[0], "window_ms": True}]]
)
def test_shared_scope_without_valid_quota_cannot_use_legacy_interval(rules):
    client = FakeControl(1)
    with pytest.raises(ContractError, match="WALMART_CLOUD_CONTROL_UNAVAILABLE"):
        CloudSafetyGate(client).admit(
            "test", key_id="test", contract_scope="contract:HK0001:" + "a" * 64, rate_rules=rules
        )
    assert not client.calls
