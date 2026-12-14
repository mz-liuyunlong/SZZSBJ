"""Offline owner handoff; the cloud state remains the independent authority."""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.owner_approval import (
    FileOwnerApproval,
    OwnerApprovalError,
    approve_reviewed_event,
)
from app.integrations.walmart.scf_bridge import ProtectedScfBridge
from app.integrations.walmart.unified_api import reviewed_registry

STORE = "HK2614"
FUNCTION = "synthetic-executor"


def event_and_keys():
    signer = ContractSigner.generate(kid="owner-test", registry=reviewed_registry())
    bridge = ProtectedScfBridge(None, version=3, signer=signer, function_name=FUNCTION)
    request = reviewed_registry().prepare(
        "item_retire", params={"sku": "SYNTHETIC"}, allow_writes=True
    )
    event = bridge._signed_event(
        store_code=STORE,
        request=request,
        approval_ref="test-ticket",
        actor={"kind": "system", "uid": "test"},
    )
    return event, json.dumps({signer.kid: signer.public_key_b64()})


class FakeOwner:
    def __init__(self):
        self.calls = []

    def eval(self, *args):
        self.calls.append(args)
        return 1


def test_owner_grant_only_exact_reviewed_event():
    event, keys = event_and_keys()
    owner = FakeOwner()
    digest = sha256_hex(event)
    kwargs = dict(
        reviewed_digest=digest,
        public_keys_json=keys,
        store=STORE,
        function=FUNCTION,
        operation_key="item_retire",
    )
    receipt = approve_reviewed_event(owner, event, **kwargs)
    assert receipt == {"approval_sha256": digest, "expires_at": event["auth"]["expires_at"]}
    assert len(owner.calls) == 1
    for change in (
        {"reviewed_digest": "a" * 64},
        {"store": "HK2615"},
        {"operation_key": "inventory_update_single"},
    ):
        with pytest.raises(OwnerApprovalError, match="WALMART_CLOUD_APPROVAL_DENIED"):
            approve_reviewed_event(owner, event, **(kwargs | change))
    altered = dict(event, params={"sku": "different"})
    with pytest.raises(OwnerApprovalError):
        approve_reviewed_event(
            owner, altered, **(kwargs | {"reviewed_digest": sha256_hex(altered)})
        )
    assert len(owner.calls) == 1


def test_private_file_handoff_and_receipt_cleanup(tmp_path):
    tmp_path.chmod(0o700)
    event, _ = event_and_keys()
    digest = sha256_hex(event)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(FileOwnerApproval(tmp_path, wait_seconds=5), event)
        request = tmp_path / (digest + ".request.json")
        deadline = time.monotonic() + 3
        while not request.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert json.loads(request.read_text()) == event
        assert request.stat().st_mode & 0o777 == 0o600
        temp = tmp_path / "owner-receipt.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(
                {"approval_sha256": digest, "expires_at": event["auth"]["expires_at"]}, handle
            )
        temp.rename(tmp_path / (digest + ".receipt.json"))
        assert future.result(timeout=6) == digest
    assert not list(tmp_path.iterdir())


def test_unsafe_directory_and_wrong_receipt_are_denied(tmp_path):
    tmp_path.chmod(0o755)
    with pytest.raises(OwnerApprovalError):
        FileOwnerApproval(tmp_path)
    tmp_path.chmod(0o700)
    event, _ = event_and_keys()
    digest = sha256_hex(event)
    receipt = tmp_path / (digest + ".receipt.json")
    receipt.write_text('{"approval_sha256":"wrong","expires_at":0}')
    receipt.chmod(0o600)
    with pytest.raises(OwnerApprovalError):
        FileOwnerApproval(tmp_path)(event)
    assert not (tmp_path / (digest + ".request.json")).exists()
