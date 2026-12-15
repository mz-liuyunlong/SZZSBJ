"""Synthetic full relay/admission/child chain; never connect to a provider or SSH."""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet

from app.integrations.walmart.cloud_safety import CloudSafetyGate
from app.integrations.walmart.contract_signing import (
    ContractSigner,
    ContractVerifier,
    FileReplayStore,
)
from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.scf_bridge import GatewayRejected, ProtectedScfBridge
from app.integrations.walmart.store_server import store_exec
from app.integrations.walmart.store_server.v3_admission import (
    ChildExecutor,
    ChildGrantBroker,
    ChildRouteInvoker,
)
from app.integrations.walmart.unified_api import reviewed_registry

STORE = "HK2614"
FUNCTION = "szzsbj-walmart-hk2614-token-broker"
TOKEN = "synthetic-short-lived-bearer-not-for-main"


@pytest.fixture
def chain(tmp_path):
    registry = reviewed_registry()
    signer = ContractSigner.generate(kid="child-v3-test", registry=registry)
    broker_replay = tmp_path / "broker"
    child_replay = tmp_path / "child"
    broker_replay.mkdir()
    child_replay.mkdir()
    verifier = ContractVerifier.from_env_json(
        json.dumps({signer.kid: signer.public_key_b64()}),
        bound_store=STORE,
        bound_function=FUNCTION,
        replay=FileReplayStore(broker_replay),
    )
    redis = Mock()
    redis.eval.return_value = 1
    token = Mock(return_value=(TOKEN, 900))
    cipher = Fernet(Fernet.generate_key())
    broker = ChildGrantBroker(
        store=STORE,
        verifier=verifier,
        gate=CloudSafetyGate(redis),
        cipher=cipher,
        token_provider=token,
    )
    provider = Mock(return_value=store_exec._reply(True, 200, data={"requestId": "synthetic"}))
    child = ChildExecutor(
        store=STORE, cipher=cipher, replay=FileReplayStore(child_replay), execute=provider
    )
    relay = ChildRouteInvoker(broker.invoke, child.invoke)
    bridge = ProtectedScfBridge(
        relay,
        version=3,
        signer=signer,
        function_name=FUNCTION,
        owner_approval=sha256_hex,
    )
    request = registry.prepare("report_requests_list", params={"reportType": "SETTLEMENT"})

    def event():
        return bridge._signed_event(
            store_code=STORE,
            request=request,
            approval_ref=None,
            actor={"kind": "system", "uid": "finance-wfs-fee-report-sync"},
        )

    return broker, child, bridge, request, event, redis, token, provider


def test_grant_is_bound_to_event_and_consumed_only_once(chain):
    broker, child, _, _, event, redis, token, provider = chain
    signed = event()
    reply = broker.invoke(signed)
    assert reply["success"] is True
    assert TOKEN not in json.dumps(reply)
    assert redis.eval.call_count == 1
    token.assert_called_once_with(STORE)
    payload = {"event": signed, "grant": reply["grant"]}
    modified = {**signed, "path": "/v3/items"}
    assert child.invoke({**payload, "event": modified})["success"] is False
    provider.assert_not_called()
    assert child.invoke(payload)["data"] == {"requestId": "synthetic"}
    assert child.invoke(payload)["success"] is False
    provider.assert_called_once()
    assert provider.call_args.args[0] == TOKEN
    assert broker.invoke(signed)["success"] is False
    token.assert_called_once()


def test_denied_independent_policy_never_issues_token_or_dispatches(chain):
    _, _, bridge, request, _, redis, token, provider = chain
    redis.eval.return_value = 5
    with pytest.raises(GatewayRejected, match="WALMART_GATEWAY_REJECTED"):
        bridge.execute(
            store_code=STORE,
            request=request,
            approval_ref=None,
            actor={"kind": "system", "uid": "finance-wfs-fee-report-sync"},
        )
    token.assert_not_called()
    provider.assert_not_called()


def test_main_relay_reuses_v3_result_validation(chain):
    _, _, bridge, request, _, _, _, provider = chain
    result = bridge.execute(
        store_code=STORE,
        request=request,
        approval_ref=None,
        actor={"kind": "system", "uid": "finance-wfs-fee-report-sync"},
    )
    assert result.status_code == 200
    assert result.data == {"requestId": "synthetic"}
    assert result.request_id
    provider.assert_called_once()


def test_different_child_key_or_expired_grant_never_reaches_provider(chain, tmp_path):
    broker, child, _, _, event, _, _, provider = chain
    signed = event()
    grant = broker.invoke(signed)["grant"]
    payload = {"event": signed, "grant": grant}
    wrong = tmp_path / "wrong-child"
    wrong.mkdir()
    other_child = ChildExecutor(
        store=STORE,
        cipher=Fernet(Fernet.generate_key()),
        replay=FileReplayStore(wrong),
        execute=provider,
    )
    assert other_child.invoke(payload)["success"] is False
    expired = {**signed, "auth": {**signed["auth"], "expires_at": 1}}
    assert child.invoke({**payload, "event": expired})["success"] is False
    provider.assert_not_called()
