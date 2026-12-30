"""Deployment fixtures use the reviewed catalog, isolated Git and no live services."""

import json
import os
import subprocess
import sys
import time
from contextlib import nullcontext
from dataclasses import replace

import pytest

from app.integrations.walmart.auto_approval import OwnerRules
from app.integrations.walmart.cloud_safety import _KEYS, _RATE_PREFIX, shared_contract_scope
from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import ContractRegistry, canonical_json, sha256_hex
from app.integrations.walmart.file_stage import APPROVED_ENV
from app.integrations.walmart.owner_approval import (
    OwnerApprovalError,
    _prepare_publication,
    build_policy_manifest,
)
from app.integrations.walmart.policy_sync import deployed_rules, sync_deployment
from app.integrations.walmart.unified_api import reviewed_registry
from scripts import run_walmart_auto_approval as cli

BASE = "a" * 40
NEXT = "b" * 40


class Deployment:
    def __init__(self, catalog, count=1):
        self.archive = {"schema": 1, "manifests": []}
        self.rules = {}
        self.rows = {}
        self.probes = {}
        self.rate_reads = []
        self.marker = b""
        self.history = []
        for i in range(count):
            store = f"CN{9000 + i}"
            doc = build_policy_manifest(
                catalog,
                store=store,
                release=BASE,
                revision=2,
                previous_sha256="0" * 64,
                operation_keys=list(catalog.keys()),
            )
            self.archive["manifests"].append(doc)
            digest = sha256_hex(doc)
            self.rules[store] = OwnerRules(digest, "test-owner", {}, 0, True)
            _, snapshot = _prepare_publication(
                catalog, doc, reviewed_digest=digest, expected_release=BASE
            )
            self.rows[store] = snapshot.encode()

    def eval(self, script, n, *params):
        keys = params[:n]
        key, selection, *args = params[n:]
        assert keys[:2] == (_KEYS[0], _KEYS[2]) and key == "registry-sync:v1"
        stores = [row["store"] for row in json.loads(selection)]
        assert stores == sorted(self.rules)
        extra = tuple(_RATE_PREFIX + store for store in stores)
        assert keys[2:] in ((), extra)
        self.rate_reads.append(keys[2:])
        seen = [self.marker] + [self.rows[store] for store in stores]
        if "last_approved" in script:
            assert keys[2:] == extra and not args
            return [seen, [self.probes.get(store, b"") for store in stores]]
        if not args:
            return seen
        marker, changes, summary, *expected = args
        assert expected == seen
        self.history.append(json.loads(summary))
        for row in json.loads(changes):
            self.rows[row["store"]] = row["snapshot"].encode()
        self.marker = marker
        return 1

    def deploy(self, catalog, release=NEXT, **kwargs):
        return sync_deployment(
            self,
            catalog,
            self.rules,
            release=release,
            preview=kwargs.get("preview", False),
            bootstrap=kwargs.get("bootstrap", self.archive),
            check_ancestry=kwargs.get("check", lambda *_: None),
        )


def subset(*keys):
    return ContractRegistry(tuple(reviewed_registry().get(k) for k in keys))


def test_all_stores_add_update_remove_and_redeploy():
    full = reviewed_registry()
    old = subset("sem_billing_history", "recon_report_dates")
    db = Deployment(old, 8)
    before = dict(db.rows)
    assert db.deploy(old, BASE)["status"] == "CHECKPOINTED"
    assert db.rows == before
    expected = tuple(_RATE_PREFIX + store for store in sorted(db.rules))
    assert db.rate_reads == [expected, expected]
    receipt = db.deploy(full)
    assert receipt["operations"] == len(full.keys()) and len(receipt["changed"]) == 8
    assert all(len(json.loads(v)["scopes"]) == len(full.keys()) for v in db.rows.values())
    assert db.deploy(full)["status"] == "UNCHANGED"
    assert len(db.history) == 2
    assert deployed_rules(db, full, db.rules).keys() == db.rules.keys()
    assert db.rate_reads[-1] == ()  # Consumer keeps the original two-key ACL.
    # A change to one method's business permission also changes the registry.
    revised = ContractRegistry(
        (
            replace(old.get("sem_billing_history"), permission="action:walmart:sem:other"),
            old.get("recon_report_dates"),
        )
    )
    assert db.deploy(old, "c" * 40)["status"] == "PUBLISHED"
    assert db.deploy(revised, "d" * 40)["status"] == "PUBLISHED"
    assert all(json.loads(v)["revision"] == 5 for v in db.rows.values())
    with pytest.raises(OwnerApprovalError):
        deployed_rules(db, old, db.rules)


def test_pins_and_manual_changes_are_not_overwritten():
    r = subset("recon_report_dates")
    db = Deployment(r)
    saved = db.rows["CN9000"]
    db.rows["CN9000"] = saved.replace(db.rules["CN9000"].manifest.encode(), b"f" * 64)
    with pytest.raises(OwnerApprovalError):
        db.deploy(r)
    db.rows["CN9000"] = saved
    db.deploy(r, BASE)
    pins = db.rules["CN9000"]
    for wrong in [replace(pins, kid="another-key"), replace(pins, delegated=False)]:
        db.rules["CN9000"] = wrong
        with pytest.raises(OwnerApprovalError):
            db.deploy(r)
    db.rules["CN9000"] = pins
    db.rows["CN9000"] = saved.replace(b'"revision":2', b'"revision":3')
    with pytest.raises(OwnerApprovalError):
        db.deploy(r)
    assert len(db.history) == 1


def test_no_empty_registry_or_conflicting_release():
    r = subset("recon_report_dates")
    db = Deployment(r)
    db.deploy(r)
    for invalid in [
        ContractRegistry(()),
        subset("sem_billing_history"),
        ContractRegistry((replace(r.get("recon_report_dates"), source="unverified"),)),
    ]:
        with pytest.raises(OwnerApprovalError):
            db.deploy(invalid)
    assert len(db.history) == 1


def test_old_release_cannot_rewind_git(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_ROOT", tmp_path)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.invalid", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-q")
    git("commit", "--allow-empty", "-qm", "first")
    first = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "next")
    second = git("rev-parse", "HEAD")
    cli._verify_release(second)
    with pytest.raises(ValueError):
        cli._verify_release(first)
    db = Deployment(subset("sem_billing_history"))
    db.deploy(reviewed_registry(), first)
    db.deploy(reviewed_registry(), second, check=cli._check_ancestry)
    with pytest.raises(subprocess.CalledProcessError):
        db.deploy(subset("sem_billing_history"), first, check=cli._check_ancestry)
    (tmp_path / "untracked").touch()
    with pytest.raises(ValueError):
        cli._verify_release(second)
    (tmp_path / "untracked").unlink()
    git("commit", "--allow-empty", "-qm", "forward revert")
    third = git("rev-parse", "HEAD")
    cli._verify_release(third)
    rollback = db.deploy(subset("sem_billing_history"), third, check=cli._check_ancestry)
    assert rollback["status"] == "PUBLISHED"
    assert db.deploy(subset("sem_billing_history"), third)["status"] == "UNCHANGED"


def test_deployment_cli_separates_publisher_and_consumer(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    r = reviewed_registry()
    db = Deployment(subset("sem_billing_history"))
    signer = ContractSigner.generate(kid="test-owner", registry=r)
    monkeypatch.setenv(
        "SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS", json.dumps({signer.kid: signer.public_key_b64()})
    )
    plan = {
        "schema": 2,
        "stores": {
            "CN9000": {
                "kid": signer.kid,
                "mode": "all-authorized-v3",
                "manifest_sha256": db.rules["CN9000"].manifest,
            }
        },
    }
    tmp_path.chmod(0o700)
    private = tmp_path / "rules.json"
    private.write_bytes(canonical_json(plan))
    private.chmod(0o600)
    common = ["test", "--rules", str(private), "--reviewed-digest", sha256_hex(plan)]
    monkeypatch.setattr(cli, "mailbox_client", lambda url: nullcontext(db))
    monkeypatch.setattr(cli, "_verify_release", lambda expected: None)
    baseline = tmp_path / "baseline.json"
    baseline.write_bytes(canonical_json(db.archive))
    baseline.chmod(0o600)
    monkeypatch.setenv(cli._PUBLISHER, "publisher")
    publish = [*common, "--bootstrap-manifests", str(baseline)]
    monkeypatch.setattr(sys, "argv", [*publish, "--preview-deployment", "--release", NEXT])
    assert cli.main() == 2 and not db.history and not db.marker
    monkeypatch.setenv(APPROVED_ENV, "0")
    assert cli.main() == 2 and not db.history
    monkeypatch.setenv(APPROVED_ENV, "1")
    assert cli.main() == 0 and not db.history
    monkeypatch.setattr(sys, "argv", [*publish, "--sync-deployment", "--release", NEXT])
    monkeypatch.setenv(cli._OWNER, "consumer")
    assert cli.main() == 2 and not db.history
    monkeypatch.delenv(cli._OWNER)
    assert cli.main() == 0 and len(db.history) == 1
    since = time.time_ns() // 1_000_000
    verify = [*common, "--verify-rate-rollout", str(since), "--release", NEXT]
    monkeypatch.setattr(sys, "argv", verify)
    assert cli.main() == 2  # Missing evidence.
    policy = json.loads(db.rows["CN9000"])
    for key, expected in [
        ("item_retire", 2),
        ("report_request_create", 2),
        ("sem_billing_history", 0),
    ]:
        scope = shared_contract_scope("CN9000", r.contract_for(key))
        db.probes["CN9000"] = canonical_json([since, policy["manifest_sha256"], scope])
        assert cli.main() == expected
    assert len(db.history) == 1
    monkeypatch.setattr(sys, "argv", [*common, "--follow-deployment"])
    assert cli.main() == 2
    monkeypatch.delenv(cli._PUBLISHER)
    monkeypatch.setenv(cli._OWNER, "consumer")

    def stop(worker, client):
        assert worker.rules["CN9000"].manifest == db.history[0]["changed"]["CN9000"]["manifest"]
        raise SystemExit(0)

    monkeypatch.setattr(cli.OwnerWorker, "step", stop)
    with pytest.raises(SystemExit, match="0"):
        cli.main()


@pytest.mark.parametrize("field", ["scopes", "revision"])
@pytest.mark.parametrize("preview", [True, False])
def test_first_sync_refuses_tampering_even_with_original_digest(field, preview):
    catalog = reviewed_registry()
    db = Deployment(catalog, 8)
    store = "CN9007"
    original = json.loads(db.rows[store])
    if field == "scopes":
        original["scopes"].popitem()
    else:
        original["revision"] += 1
    assert original["manifest_sha256"] == db.rules[store].manifest
    db.rows[store] = canonical_json(original)
    before = dict(db.rows)
    with pytest.raises(OwnerApprovalError, match=f"POLICY_{field.upper()}_MISMATCH store={store}"):
        db.deploy(catalog, preview=preview)
    assert db.rows == before and not db.history and not db.marker


def test_first_sync_requires_authentic_archive_then_tracks_new_registry():
    old = subset("recon_report_dates")
    db = Deployment(old, 2)
    new = reviewed_registry()
    first, second = db.archive["manifests"]
    for archive in [
        None,
        {"schema": 1, "manifests": [first, first]},
        {"schema": 1, "manifests": [first, {**second, "revision": 3}]},
    ]:
        with pytest.raises(OwnerApprovalError, match="BOOTSTRAP|DIGEST_MISMATCH"):
            db.deploy(new, bootstrap=archive)
        assert not db.history and not db.marker
    assert db.deploy(new)["status"] == "PUBLISHED"
    assert db.deploy(old, "c" * 40, bootstrap=None)["status"] == "PUBLISHED"
    assert deployed_rules(db, old, db.rules).keys() == db.rules.keys()
