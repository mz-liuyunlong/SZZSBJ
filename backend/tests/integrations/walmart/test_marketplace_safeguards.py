"""Offline rate feedback, transfer mode selection and signed inline delivery."""

import base64
from types import SimpleNamespace

import pytest

from app.integrations.walmart import file_stage, provider_rate, public_wire
from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import ContractError, ContractRegistry, sha256_hex
from app.integrations.walmart.marketplace_transfers import INLINE_FILE_MAX
from app.integrations.walmart.public_catalog import reviewed_public_operations
from app.integrations.walmart.scf_bridge import GatewayRejected, ProtectedScfBridge
from app.integrations.walmart.unified_api import reviewed_registry

STORE = "HK0001"
FILE_KEY = "feed_submit_mp_item"
LABEL_KEY = "inbound_label_download"
LABEL = {
    "WM_GLOBAL_VERSION": "3.1",
    "shipmentId": "example",
    "labelType": "BOX",
    "labelSize": "4x6",
}


class Calls:
    def __init__(self):
        self.calls = []

    def eval(self, *args):
        self.calls.append(args)
        return 1


@pytest.mark.parametrize(
    ("code", "headers", "delay"),
    [
        (429, {}, 60000),
        (429, {"retry-after": "120"}, 120000),
        (429, {"retry-after": "invalid"}, 60000),
        (200, {"x-current-token-count": "0"}, 60000),
        (200, {"x-current-token-count": "5"}, None),
    ],
)
def test_spec_feedback_keeps_ordinary_search_and_daily_balance_separate(code, headers, delay):
    reg = reviewed_registry()
    spec = reg.prepare("items_search", params={"asin": "B012345678", "responseFormat": "SPEC"})
    plain = reg.prepare("items_search", params={"query": "example"})
    redis = Calls()
    assert provider_rate.claim(redis, STORE, spec) == 1
    assert provider_rate.claim(redis, STORE, plain) == 1
    _, count, shared, daily, *limits = redis.calls[0]
    assert count == 2 and shared != daily and redis.calls[1][2] == shared
    assert limits == [200, 60000, 1000, 86400000]
    reply = SimpleNamespace(status_code=code, headers=headers)
    redis.calls.clear()
    assert provider_rate.observe(redis, STORE, spec, reply) == 1
    assert redis.calls == (
        [] if delay is None else [(provider_rate._SPEC_COOLDOWN, 1, daily, delay)]
    )
    assert provider_rate.observe(redis, STORE, plain, reply) == 1
    assert redis.calls[-1][:3] == (provider_rate._OBSERVE, 1, shared)


@pytest.fixture
def inline(monkeypatch):
    monkeypatch.delenv(file_stage.APPROVED_ENV, raising=False)
    monkeypatch.delenv(file_stage.REDIS_ENV, raising=False)
    return ContractRegistry(reviewed_public_operations())


def test_staging_profiles_are_explicit_and_scope_limited(monkeypatch, inline):
    monkeypatch.setenv(file_stage.APPROVED_ENV, "1")
    staged = ContractRegistry(reviewed_public_operations())
    changed = {k for k in inline.keys() if inline.get(k) != staged.get(k)}
    assert len(changed) == 28
    assert sum(inline.get(k).family == "feeds" for k in changed) == 17
    for k in changed:
        assert not inline.get(k).wire["large_transfer"]
        assert staged.get(k).wire["large_transfer"]
        assert inline.get(k).permission == staged.get(k).permission
    assert inline.get("feed_submit_price").wire["large_transfer"]
    assert inline.get(LABEL_KEY).wire["max_response_bytes"] == INLINE_FILE_MAX
    assert staged.get(LABEL_KEY).wire["max_response_bytes"] == public_wire.MAX_TRANSFER_BYTES
    with pytest.raises(file_stage.StageRejected, match="CONFIG_INVALID"):
        file_stage.write_event_body(
            store=STORE, request_id="0" * 32, body=None, profile=staged.get(LABEL_KEY).wire
        )
    monkeypatch.delenv(file_stage.APPROVED_ENV)
    monkeypatch.setenv(file_stage.REDIS_ENV, "invalid")
    assert ContractRegistry(reviewed_public_operations()).get(FILE_KEY).wire["large_transfer"]


def _feed(reg, size):
    return reg.prepare(
        FILE_KEY,
        params={"feedType": "MP_ITEM"},
        body={
            "file": {
                "content_type": "application/json",
                "filename": "sample.json",
                "data_base64": base64.b64encode(b"{}" + b" " * (size - 2)).decode("ascii"),
            }
        },
        allow_writes=True,
    )


def test_inline_file_envelope_limit(inline):
    assert _feed(inline, public_wire.INLINE_BODY_MAX - 1024)
    with pytest.raises(ContractError, match="TOO_LARGE"):
        _feed(inline, public_wire.INLINE_BODY_MAX - 1023)


@pytest.mark.parametrize("mode", ["upload", "label", "oversize"])
def test_inline_signed_roundtrip(inline, mode):
    upload = mode == "upload"
    request = _feed(inline, 100) if upload else inline.prepare(LABEL_KEY, params=LABEL)
    signer = ContractSigner.generate(kid="fixture", registry=inline)
    raw = b"%PDF" if mode != "oversize" else b"z" * (INLINE_FILE_MAX + 1)
    approvals = []

    def approve(event):
        assert upload and event["body"] == request.body
        approvals.append(sha256_hex(event))
        return approvals[-1]

    class Invoker:
        def invoke(self, event):
            assert len(approvals) == int(upload)
            assert event["body"] == request.body
            media = "application/json" if upload else "application/pdf"
            return {
                "success": True,
                "protocol": 3,
                "status_code": 200,
                "request_id": event["auth"]["request_id"],
                "store_code": STORE,
                "api_key": request.key,
                "contract_sha256": sha256_hex(request.contract),
                "verification_required": upload,
                "content_type": media,
                "data": {"receipt": "example"}
                if upload
                else {"content_type": media, "data_base64": base64.b64encode(raw).decode("ascii")},
            }

    bridge = ProtectedScfBridge(
        Invoker(),
        version=3,
        signer=signer,
        function_name="fixture-executor",
        owner_approval=approve,
    )

    def send():
        return bridge.execute(
            store_code=STORE,
            request=request,
            approval_ref="approved" if upload else None,
            actor={"kind": "user", "uid": "fixture"},
        )

    if mode == "oversize":
        with pytest.raises(GatewayRejected, match="RESPONSE_INVALID"):
            send()
    elif upload:
        assert send().verification_required
    else:
        assert send().file_bytes == raw
