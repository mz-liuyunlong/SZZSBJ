"""Offline owner handoff; the cloud state remains the independent authority."""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import ContractRegistry, Field, Operation, sha256_hex
from app.integrations.walmart.owner_approval import (
    FileOwnerApproval,
    OwnerApprovalError,
    apply_next_policy_release,
    approve_reviewed_event,
    build_next_policy_release,
    build_policy_manifest,
    build_policy_release,
    publish_reviewed_policy,
    publish_reviewed_release,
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


def test_shared_policy_publication_requires_explicit_exact_review_and_current_registry():
    registry = reviewed_registry()
    owner = FakeOwner()
    release = "a" * 40
    manifest = build_policy_manifest(
        registry,
        store=STORE,
        release=release,
        revision=1,
        previous_sha256="",
        operation_keys=["wfs_inventory", "item_retire"],
    )
    digest = sha256_hex(manifest)
    receipt = publish_reviewed_policy(
        owner, registry, manifest, reviewed_digest=digest, expected_release=release
    )
    assert receipt["contract_count"] == 2
    assert receipt["manifest_sha256"] == digest
    assert len(owner.calls) == 1
    for wrong in (
        {"reviewed_digest": "b" * 64, "expected_release": release},
        {"reviewed_digest": digest, "expected_release": "b" * 40},
    ):
        with pytest.raises(OwnerApprovalError, match="WALMART_POLICY_PUBLICATION_DENIED"):
            publish_reviewed_policy(owner, registry, manifest, **wrong)
    tampered = json.loads(json.dumps(manifest))
    tampered["contracts"][0]["path"] = "/v3/unauthorized-synthetic"
    with pytest.raises(OwnerApprovalError, match="WALMART_POLICY_PUBLICATION_DENIED"):
        publish_reviewed_policy(
            owner,
            registry,
            tampered,
            reviewed_digest=sha256_hex(tampered),
            expected_release=release,
        )
    assert len(owner.calls) == 1


@pytest.mark.parametrize("keys", [["*"], ["wfs_inventory", "wfs_inventory"]])
def test_policy_manifest_requires_explicit_unique_registered_keys(keys):
    with pytest.raises(OwnerApprovalError, match="WALMART_POLICY_MANIFEST_INVALID"):
        build_policy_manifest(
            reviewed_registry(),
            store=STORE,
            release="a" * 40,
            revision=1,
            previous_sha256="",
            operation_keys=keys,
        )


def test_shared_event_approval_requires_independently_registered_new_contract():
    op = Operation(
        key="synthetic_new_write",
        method="POST",
        path="/v3/synthetic-review-only",
        fields=(),
        source="synthetic-owner-review",
        has_body=True,
        request_schema={"type": "object", "properties": {}, "additionalProperties": False},
        enabled=True,
        family="operations",
        permission="action:walmart:operations:write",
    )
    registry = ContractRegistry((op,))
    signer = ContractSigner.generate(kid="owner-test", registry=registry)
    bridge = ProtectedScfBridge(None, version=3, signer=signer, function_name=FUNCTION)
    request = registry.prepare(op.key, body={}, allow_writes=True)
    event = bridge._signed_event(
        store_code=STORE,
        request=request,
        approval_ref="test-ticket",
        actor={"kind": "system", "uid": "test"},
    )
    digest = sha256_hex(event)
    owner = FakeOwner()
    kwargs = dict(
        reviewed_digest=digest,
        public_keys_json=json.dumps({signer.kid: signer.public_key_b64()}),
        store=STORE,
        function=FUNCTION,
        operation_key=op.key,
    )
    for registry_candidate in (None, reviewed_registry()):
        with pytest.raises(OwnerApprovalError, match="WALMART_CLOUD_APPROVAL_DENIED"):
            approve_reviewed_event(
                owner,
                event,
                **kwargs,
                shared_policy=True,
                trusted_registry=registry_candidate,
            )
    assert not owner.calls
    receipt = approve_reviewed_event(
        owner,
        event,
        **kwargs,
        shared_policy=True,
        trusted_registry=registry,
    )
    assert receipt["approval_sha256"] == digest
    assert len(owner.calls) == 1


def test_reviewed_batch_release_validates_every_store_before_publication():
    registry = reviewed_registry()
    owner = FakeOwner()
    release = "a" * 40
    selections = [
        {
            "store": STORE,
            "revision": 1,
            "previous_sha256": "",
            "operation_keys": ["item_retire"],
        },
        {
            "store": "HK2615",
            "revision": 1,
            "previous_sha256": "",
            "operation_keys": ["wfs_inventory"],
        },
    ]
    plan = build_policy_release(registry, release=release, selections=selections)
    digest = sha256_hex(plan)
    receipt = publish_reviewed_release(
        owner, registry, plan, reviewed_digest=digest, expected_release=release
    )
    assert receipt["store_count"] == 2
    assert len(owner.calls) == 1
    tampered = json.loads(json.dumps(plan))
    tampered["manifests"][1]["contracts"][0]["path"] = "/v3/synthetic-altered"
    with pytest.raises(OwnerApprovalError, match="WALMART_POLICY_PUBLICATION_DENIED"):
        publish_reviewed_release(
            owner,
            registry,
            tampered,
            reviewed_digest=sha256_hex(tampered),
            expected_release=release,
        )
    with pytest.raises(OwnerApprovalError, match="WALMART_POLICY_MANIFEST_INVALID"):
        build_policy_release(registry, release=release, selections=[selections[0]] * 2)
    assert len(owner.calls) == 1


def _baseline(registry):
    return build_policy_release(
        registry,
        release="a" * 40,
        selections=[
            {
                "store": STORE,
                "revision": 1,
                "previous_sha256": "",
                "operation_keys": ["item_retire"],
            },
            {
                "store": "HK2615",
                "revision": 1,
                "previous_sha256": "",
                "operation_keys": ["wfs_inventory"],
            },
        ],
    )


def test_next_release_ignores_unrelated_contract_and_release_changes():
    registry = reviewed_registry()
    baseline = _baseline(registry)
    changed = ContractRegistry(
        tuple(
            replace(registry.get(key), source="synthetic-review")
            if key == "inventory_log"
            else registry.get(key)
            for key in registry.keys()
        )
    )
    plan, next_baseline = build_next_policy_release(
        changed,
        release="b" * 40,
        baseline=baseline,
        baseline_digest=sha256_hex(baseline),
        selections=[],
    )
    assert plan["changes"] == []
    assert plan["publication"]["manifests"] == []
    assert next_baseline["manifests"] == baseline["manifests"]
    owner = FakeOwner()
    result = apply_next_policy_release(
        owner,
        changed,
        plan,
        baseline=baseline,
        baseline_digest=sha256_hex(baseline),
        reviewed_digest=sha256_hex(plan),
        expected_release="b" * 40,
    )
    assert result["status"] == "NO_POLICY_CHANGE"
    assert not owner.calls


def test_next_release_only_updates_changed_store_and_preserves_archive():
    registry = reviewed_registry()
    baseline = _baseline(registry)
    op = registry.get("item_retire")
    changed = ContractRegistry(
        tuple(
            replace(op, fields=(*op.fields, Field("syntheticFilter", "query")))
            if key == op.key
            else registry.get(key)
            for key in registry.keys()
        )
    )
    plan, next_baseline = build_next_policy_release(
        changed,
        release="b" * 40,
        baseline=baseline,
        baseline_digest=sha256_hex(baseline),
        selections=[],
    )
    assert plan["changes"] == [
        {"store": STORE, "revision": 2, "added": [], "removed": [], "changed": ["item_retire"]}
    ]
    updated = plan["publication"]["manifests"]
    assert len(updated) == 1
    assert updated[0]["previous_sha256"] == sha256_hex(baseline["manifests"][0])
    assert next_baseline["manifests"][1] == baseline["manifests"][1]
    owner = FakeOwner()
    result = apply_next_policy_release(
        owner,
        changed,
        plan,
        baseline=baseline,
        baseline_digest=sha256_hex(baseline),
        reviewed_digest=sha256_hex(plan),
        expected_release="b" * 40,
    )
    assert result["status"] == "PUBLISHED"
    assert result["baseline"]["manifest"] == next_baseline
    assert len(owner.calls) == 1
    # A tampered summary, even with a fresh digest, cannot be published.
    plan["changes"][0]["removed"] = ["wfs_inventory"]
    with pytest.raises(OwnerApprovalError, match="WALMART_POLICY_PUBLICATION_DENIED"):
        apply_next_policy_release(
            owner,
            changed,
            plan,
            baseline=baseline,
            baseline_digest=sha256_hex(baseline),
            reviewed_digest=sha256_hex(plan),
            expected_release="b" * 40,
        )
    assert len(owner.calls) == 1


def test_next_release_requires_explicit_store_selection_and_exact_baseline():
    registry = reviewed_registry()
    baseline = _baseline(registry)
    kwargs = {
        "release": "b" * 40,
        "baseline": baseline,
        "baseline_digest": sha256_hex(baseline),
    }
    plan, _ = build_next_policy_release(
        registry,
        **kwargs,
        selections=[{"store": STORE, "operation_keys": ["wfs_inventory"]}],
    )
    assert plan["changes"][0]["added"] == ["wfs_inventory"]
    assert plan["changes"][0]["removed"] == ["item_retire"]
    for selections in (
        [{"store": "CN2601", "operation_keys": ["wfs_inventory"]}],
        [{"store": STORE, "operation_keys": ["*"]}],
        [{"store": STORE, "operation_keys": ["item_retire", "item_retire"]}],
    ):
        with pytest.raises(OwnerApprovalError, match="WALMART_POLICY_BASELINE_INVALID"):
            build_next_policy_release(registry, **kwargs, selections=selections)
    with pytest.raises(OwnerApprovalError, match="WALMART_POLICY_BASELINE_INVALID"):
        build_next_policy_release(
            registry, **(kwargs | {"baseline_digest": "f" * 64}), selections=[]
        )
