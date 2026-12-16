"""Offline staged transfer regressions with a synthetic provider and owner."""

from __future__ import annotations

import base64
from contextlib import contextmanager

import httpx
import pytest

from app.integrations.walmart import file_stage, public_wire
from app.integrations.walmart.cloud_executor import WalmartCloudExecutor
from app.integrations.walmart.contract_signing import (
    ContractSigner,
    ContractVerifier,
    RedisReplayStore,
)
from app.integrations.walmart.contracts import (
    ContractError,
    ContractRegistry,
    Operation,
    sha256_hex,
)
from app.integrations.walmart.https_transport import ClientCredentials, WalmartHttpsTransport
from app.integrations.walmart.owner_approval import approve_reviewed_event
from app.integrations.walmart.scf_bridge import GatewayNotDispatched, ProtectedScfBridge

STORE = "CN2601"
FUNCTION = "synthetic-file-stage"
MIB = 1024 * 1024


class MemoryRedis:
    """Shared in-memory test double; no actual Redis connection or credentials."""

    def __init__(self):
        self.values = {}

    def set(self, key, value, *, nx, **kwargs):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)


@pytest.fixture
def stage(monkeypatch):
    redis = MemoryRedis()

    @contextmanager
    def required_stage(*, role, bound_store=None):
        yield file_stage.RedisFileStage(redis, role=role, bound_store=bound_store)

    monkeypatch.setattr(file_stage, "required_stage", required_stage)
    return redis


class Credentials:
    def get_store_credentials(self, store_code):
        assert store_code == STORE
        return ClientCredentials("fixture-client", "fixture-secret")


class DenyLegacy:
    def authorize(self, **kwargs):
        raise AssertionError("legacy policy must not execute a shared signed call")


def operation(method, size):
    upload = method == "POST"
    return Operation(
        key="synthetic_stage_upload" if upload else "synthetic_stage_download",
        method=method,
        path="/v4/synthetic/transfer",
        fields=(),
        enabled=True,
        source="synthetic-test",
        family="test",
        permission="action:walmart:test:write" if upload else "action:walmart:test:read",
        has_body=upload,
        body_required=upload,
        request_schema={"type": "string", "format": "binary"} if upload else None,
        request_content_type="application/octet-stream" if upload else "application/json",
        response_kind="json" if upload else "file",
        wire={
            "large_transfer": True,
            "max_request_bytes": size if upload else 0,
            "max_response_bytes": 1024 if upload else size,
            "response_media": ["application/json" if upload else "application/octet-stream"],
            "rate_rules": [{"group": "synthetic-stage", "limit": 1, "window_ms": 60000}],
            "return_write_response": upload,
        },
    )


@pytest.mark.parametrize("size_mb", [25, 50])
@pytest.mark.parametrize("method", ["POST", "GET"])
def test_signed_large_transfer_roundtrip(monkeypatch, stage, method, size_mb):
    raw = b"x" * (size_mb * MIB)
    upload = method == "POST"
    op = operation(method, len(raw))
    registry = ContractRegistry((op,))
    body = (
        {
            "filename": "fixture.bin",
            "content_type": "application/octet-stream",
            "data_base64": base64.b64encode(raw).decode("ascii"),
        }
        if upload
        else None
    )
    prepared = registry.prepare(op.key, body=body, allow_writes=True)
    signer = ContractSigner.generate(kid="stage-test", registry=registry)
    verifier = ContractVerifier.from_env_json(
        public_wire.json_bytes({signer.kid: signer.public_key_b64()}).decode(),
        bound_store=STORE,
        bound_function=FUNCTION,
        replay=RedisReplayStore(MemoryRedis()),
    )
    approved = set()
    requests = []
    events = []

    class OwnerGrant:
        def eval(self, script, key_count, *args):
            # Only Redis is simulated. The owner verifier resolves the staged
            # upload independently and must match the approved contract.
            digest, _, _, _ = args[key_count:]
            approved.add(digest)
            return 1

    def owner_review(event):
        assert upload
        assert len(public_wire.json_bytes(event)) < public_wire.INLINE_EVENT_MAX
        assert file_stage.read_event_body(event, op.wire, role="owner") == body
        digest = sha256_hex(event)
        receipt = approve_reviewed_event(
            OwnerGrant(),
            event,
            reviewed_digest=digest,
            public_keys_json=public_wire.json_bytes({signer.kid: signer.public_key_b64()}).decode(),
            store=STORE,
            function=FUNCTION,
            operation_key=op.key,
            shared_policy=True,
            trusted_registry=registry,
        )
        return receipt["approval_sha256"]

    def admit(event, request):
        assert request.key == op.key
        assert request.body == body
        if upload:
            digest = sha256_hex(event)
            if digest not in approved:
                raise ContractError("WALMART_CLOUD_APPROVAL_DENIED")
            approved.remove(digest)

    def provider(request):
        assert request.url.host == "marketplace.walmartapis.com"
        if request.url.path == "/v3/token":
            return httpx.Response(200, json={"access_token": "fixture-token"})
        assert request.url.path == op.path
        assert request.method == method
        assert request.headers["wm_sec.access_token"] == "fixture-token"
        requests.append(request.method)
        if upload:
            assert request.headers["content-type"] == "application/octet-stream"
            assert request.content == raw
            return httpx.Response(202, json={"receipt": "fixture"})
        return httpx.Response(
            200, content=raw, headers={"content-type": "application/octet-stream"}
        )

    client_class = httpx.Client

    def client(**kwargs):
        return client_class(transport=httpx.MockTransport(provider), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    executor = WalmartCloudExecutor(
        registry=ContractRegistry(()),
        store_allowlist=frozenset({STORE}),
        policy=DenyLegacy(),
        transport=WalmartHttpsTransport(
            proxy_by_store={},
            secret_resolver=Credentials(),
            protected_contracts=True,
            direct_bound_store=STORE,
        ),
        verifier=verifier,
        max_risk="write",
        authorize_signed=admit,
        shared_contract_policy=True,
    )

    class Invoker:
        def invoke(self, event):
            events.append(event)
            result = executor.handle(event)
            assert result["success"], result.get("status")
            assert len(public_wire.json_bytes(result)) < public_wire.INLINE_EVENT_MAX
            return result

    bridge = ProtectedScfBridge(
        Invoker(),
        version=3,
        signer=signer,
        function_name=FUNCTION,
        owner_approval=owner_review,
    )
    result = bridge.execute(
        store_code=STORE,
        request=prepared,
        approval_ref="fixture-approval" if upload else None,
        actor={"kind": "user", "uid": "fixture"},
    )
    assert requests == [method]
    assert not approved
    if upload:
        assert result.status_code == 202
        assert result.verification_required
        assert result.data == {"receipt": "fixture"}
    else:
        assert result.status_code == 200
        assert result.file_bytes == raw
        assert not result.verification_required
    assert executor.handle(events[0])["success"] is False
    assert requests == [method]


def test_stage_integrity_and_scope(stage):
    rid = "1" * 32
    main = file_stage.RedisFileStage(stage, role="main", bound_store=STORE)
    executor = file_stage.RedisFileStage(stage, role="executor", bound_store=STORE)
    reference = main.put(STORE, "upload", rid, b"a" * (MIB + 1))
    assert executor.get(STORE, "upload", rid, reference) == b"a" * (MIB + 1)
    with pytest.raises(file_stage.StageRejected, match="COLLISION"):
        main.put(STORE, "upload", rid, b"b")
    with pytest.raises(file_stage.StageRejected, match="SCOPE_INVALID"):
        executor.get("CN2602", "upload", rid, reference)
    with pytest.raises(file_stage.StageRejected, match="SCOPE_INVALID"):
        main.get(STORE, "upload", rid, reference)
    chunk = f"walmart:file-stage:v1:{STORE}:upload:{rid}:0"
    stage.values[chunk] = b"b" * MIB
    with pytest.raises(file_stage.StageRejected, match="DIGEST_MISMATCH"):
        executor.get(STORE, "upload", rid, reference)
    del stage.values[chunk]
    with pytest.raises(file_stage.StageRejected, match="INCOMPLETE"):
        executor.get(STORE, "upload", rid, reference)


def test_stage_missing_before_dispatch(monkeypatch):
    op = operation("GET", 50 * MIB)
    registry = ContractRegistry((op,))

    @contextmanager
    def denied(**kwargs):
        raise file_stage.StageRejected("WALMART_FILE_STAGE_REQUIRED")
        yield

    monkeypatch.setattr(file_stage, "required_stage", denied)

    class NoInvoke:
        def invoke(self, event):
            pytest.fail("unavailable staging must refuse before dispatch")

    bridge = ProtectedScfBridge(
        NoInvoke(),
        version=3,
        signer=ContractSigner.generate(kid="stage-test", registry=registry),
        function_name=FUNCTION,
        owner_approval=lambda event: pytest.fail("must not reach approval"),
    )
    with pytest.raises(GatewayNotDispatched, match="WALMART_FILE_STAGE_REQUIRED"):
        bridge.execute(
            store_code=STORE,
            request=registry.prepare(op.key),
            approval_ref=None,
            actor={"kind": "user", "uid": "fixture"},
        )
