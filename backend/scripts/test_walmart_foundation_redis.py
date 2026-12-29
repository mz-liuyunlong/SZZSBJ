"""Owner grant and shared scan exclusion against the isolated CI Redis only."""

from __future__ import annotations

import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import redis

from app.integrations.walmart import provider_rate
from app.integrations.walmart.auto_approval import PREFIX, QUEUE, OwnerWorker, ReadRelay, load_rules
from app.integrations.walmart.cloud_contracts import builtin_non_get_registry
from app.integrations.walmart.cloud_safety import (
    _CONSUMED,
    _KEYS,
    _RATE_PREFIX,
    CloudSafetyGate,
    shared_contract_scope,
)
from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import (
    ContractError,
    ContractRegistry,
    sha256_hex,
    with_authorization,
)
from app.integrations.walmart.owner_approval import (
    OwnerApprovalError,
    approve_reviewed_event,
    build_policy_manifest,
    build_policy_release,
    publish_reviewed_policy,
    publish_reviewed_release,
)
from app.integrations.walmart.pagination import PaginationRejected
from app.integrations.walmart.policy_sync import (
    deployed_rules,
    sync_deployment,
    verify_rate_rollout,
)
from app.integrations.walmart.scan_recovery import SCAN_STATE_KEY, RedisScanJournal
from app.integrations.walmart.scf_bridge import ProtectedScfBridge


def expect_error(call, cls, code):
    try:
        call()
    except cls as exc:
        assert str(exc) == code, str(exc)
    else:
        raise AssertionError("expected rejection")


def verify_provider_rates(client):
    store, other = "HK0001", "HK0002"
    keys = set()

    def request(*rules, query=None):
        keys.update(provider_rate._keys(store, list(rules)))
        keys.update(provider_rate._keys(other, list(rules)))
        return SimpleNamespace(
            wire={
                "response_media": ["application/json"],
                "max_request_bytes": 1000,
                "max_response_bytes": 1000,
                "rate_rules": list(rules),
            },
            query=query or {},
        )

    def rule(group, limit, **extra):
        return {"group": group, "limit": limit, "window_ms": 3600000, **extra}

    try:
        shared = rule("ci-shared", 2)
        first = request(shared, query={"feedType": "A"})
        second = request(shared, query={"feedType": "B"})
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(
                pool.map(
                    lambda i: provider_rate.claim(client, store, first if i % 2 else second),
                    range(32),
                )
            )
        assert results.count(1) == 2 and results.count(0) == 30
        assert provider_rate.claim(client, other, first) == 1
        # A stale higher-rate definition does not refill the already exhausted group.
        assert provider_rate.claim(client, store, request(rule("ci-shared", 100))) == 0

        a, b = rule("ci-atomic-a", 2), rule("ci-atomic-b", 1)
        assert provider_rate.claim(client, store, request(b)) == 1
        assert provider_rate.claim(client, store, request(a, b)) == 0
        assert provider_rate.claim(client, store, request(a)) == 1
        assert provider_rate.claim(client, store, request(a)) == 1
        assert provider_rate.claim(client, store, request(a)) == 0

        cooldown = request(rule("ci-429", 4))
        assert provider_rate.claim(client, store, cooldown) == 1
        throttle = SimpleNamespace(
            status_code=429,
            headers={"x-current-token-count": "0", "retry-after": "60"},
        )
        assert provider_rate.observe(client, store, cooldown, throttle) == 1
        assert provider_rate.claim(client, store, cooldown) == 0
        assert provider_rate.claim(client, other, cooldown) == 1
        # A delayed success response cannot clear an earlier 429 block.
        assert (
            provider_rate.observe(
                client,
                store,
                cooldown,
                SimpleNamespace(status_code=200, headers={"x-current-token-count": "4"}),
            )
            == 1
        )
        assert provider_rate.claim(client, store, cooldown) == 0
        key = provider_rate._keys(store, cooldown.wire["rate_rules"])[0]
        assert int(client.hget(key, "blocked")) > 0
        client.hset(key, "tokens", "invalid")
        assert provider_rate.claim(client, store, cooldown) == -1
        # Both rules must admit the call. One ambiguous response must never
        # replace the day balance or impose a day-long block on other searches.
        path = "/v3/items/walmart/search"
        search = SimpleNamespace(
            key="items_search",
            wire=None,
            method="GET",
            contract={"key": "items_search", "method": "GET", "path": path},
            query={"asin": "B012345678", "responseFormat": "SPEC"},
        )
        ordinary = SimpleNamespace(**{**vars(search), "query": {"query": "fixture"}})
        groups = provider_rate.selected_rules_for_request(search)
        assert groups and len(groups) == 2
        minute, day = provider_rate._keys(store, groups)
        keys.update((minute, day))
        assert provider_rate.claim(client, store, search) == 1
        assert int(client.hget(day, "tokens")) == 999
        no_hint = SimpleNamespace(status_code=429, headers={})
        assert provider_rate.observe(client, store, search, no_hint) == 1
        wait = int(client.hget(day, "blocked")) - int(client.hget(day, "last"))
        assert 60000 <= wait < 90000
        assert provider_rate.claim(client, store, search) == 0
        assert provider_rate.claim(client, store, ordinary) == 1
        longer = SimpleNamespace(status_code=429, headers={"retry-after": "180"})
        assert provider_rate.observe(client, store, search, longer) == 1
        deadline = client.hget(day, "blocked")
        assert provider_rate.observe(client, store, search, no_hint) == 1
        assert (
            provider_rate.observe(
                client,
                store,
                search,
                SimpleNamespace(status_code=200, headers={"x-current-token-count": "3"}),
            )
            == 1
        )
        assert client.hget(day, "blocked") == deadline
        assert int(client.hget(day, "tokens")) == 999
        # Advance the isolated fixture past its block without a wall-clock sleep.
        client.hset(day, "blocked", 0)
        assert provider_rate.claim(client, store, search) == 1
        assert float(client.hget(day, "tokens")) < 999
        print("SPEC_REAL_REDIS_OK default_wait=60s retry_after=PASS quota_isolation=PASS")
        print("PROVIDER_RATE_REAL_REDIS_OK concurrent=32 admitted=2 atomic=PASS throttle=PASS")
    finally:
        if keys:
            client.delete(*sorted(keys))


TEST_RATES = [{"group": "ci", "limit": 10, "window_ms": 60000}]
TEST_STORES = ("HK2614", "CN2601", "CN9801", "HK9802")


def verify_auto_approval(client):
    store, key = "CN2601", "sem_billing_history"
    op = with_authorization(
        builtin_non_get_registry().get(key), family="sem", permission="action:walmart:sem:read"
    )
    registry = ContractRegistry((op,))
    signer = ContractSigner.generate(kid="ci-owner-key", registry=registry)
    bridge = ProtectedScfBridge(
        None, version=3, signer=signer, function_name="szzsbj-walmart-cn2601-executor"
    )
    control, _, audit = _KEYS

    def publish(revision, previous):
        manifest = build_policy_manifest(
            registry,
            store=store,
            release="a" * 40,
            revision=revision,
            previous_sha256=previous,
            operation_keys=[key],
        )
        return publish_reviewed_policy(
            client,
            registry,
            manifest,
            reviewed_digest=sha256_hex(manifest),
            expected_release="a" * 40,
        )["manifest_sha256"]

    policy = publish(1, "")
    plan = {
        "schema": 1,
        "stores": {
            store: {
                "kid": signer.kid,
                "manifest_sha256": policy,
                "sem_max_days": 0,
                "actors": {"system:walmart-sem-sync": [key]},
            }
        },
    }
    worker = OwnerWorker(
        load_rules(plan, reviewed_digest=sha256_hex(plan)),
        registry,
        json.dumps({signer.kid: signer.public_key_b64()}),
    )

    def connect():
        return redis.Redis(
            host="127.0.0.1", port=6379, username="ci-relay", password=password, socket_timeout=3
        )

    relay = ReadRelay(frozenset({store}), connect, lambda e: "unexpected-manual")
    mailbox = set()

    def exchange(*, denied=False):
        event = bridge._signed_event(
            store_code=store,
            request=registry.prepare(key, body={"page": {"offset": 0, "limit": 200}}),
            actor={"kind": "system", "uid": "walmart-sem-sync"},
            approval_ref="ci-read",
        )
        digest = sha256_hex(event)
        fields = ["approval:" + digest, "approval-policy:" + digest]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(relay, event)
            deadline = time.monotonic() + 5
            while (state := worker.step(client)) == "idle":
                assert time.monotonic() < deadline
                time.sleep(0.01)
            if denied:
                assert state == "denied"
                expect_error(future.result, OwnerApprovalError, "WALMART_CLOUD_APPROVAL_DENIED")
                assert client.hmget(control, fields) == [None, None]
            else:
                assert state == "approved" and future.result() == digest
                assert client.hget(control, fields[1]) == policy.encode()
                assert all(
                    t > 0 for t in client.execute_command("HPTTL", control, "FIELDS", 2, *fields)
                )
                assert (
                    client.xrevrange(audit, count=1)[0][1][b"event"] == b"auto_read_approval_intent"
                )
        for kind in ("request:", "reply:"):
            name = PREFIX + kind + digest
            mailbox.add(name)
            assert 0 < client.pttl(name) <= 15000
        return digest, shared_contract_scope(store, event["contract"])

    def admit(pair):
        digest, scope = pair
        CloudSafetyGate(client).admit(
            "ci-auto",
            key_id=signer.kid,
            approval_digest=digest,
            contract_scope=scope,
            rate_rules=TEST_RATES,
        )

    password = os.urandom(16).hex()
    client.execute_command(
        "ACL",
        "SETUSER",
        "ci-relay",
        "reset",
        "on",
        ">" + password,
        f"(+set ~{PREFIX}request:*)",
        f"(+lpush +ltrim ~{QUEUE})",
        f"(+get ~{PREFIX}reply:*)",
    )
    try:
        with connect() as limited:
            try:
                limited.hget(control, "enabled")
            except redis.exceptions.NoPermissionError:
                pass
            else:
                raise AssertionError("relay has control access")
        once = exchange()
        admit(once)
        assert client.hexists(_CONSUMED, once[0])
        time.sleep(0.01)
        expect_error(lambda: admit(once), ContractError, "WALMART_CLOUD_APPROVAL_DENIED")
        stale = exchange()
        publish(2, policy)
        expect_error(lambda: admit(stale), ContractError, "WALMART_CLOUD_APPROVAL_DENIED")
        exchange(denied=True)
        print("AUTO_APPROVAL_REDIS_OK relay_acl=PASS expiry=PASS replay=PASS revocation=PASS")
    finally:
        client.execute_command("ACL", "DELUSER", "ci-relay")
        client.delete(QUEUE, *mailbox)


def verify_policy_sync(client):
    control, _, audit = _KEYS
    store_a, store_b = "CN9801", "HK9802"
    kid = "ci-owner-key"
    registry = builtin_non_get_registry()
    first = with_authorization(
        registry.get("sem_billing_history"), family="sem", permission="action:walmart:sem:read"
    )
    second = with_authorization(
        registry.get("item_retire"), family="items", permission="action:walmart:items:retire"
    )
    small = ContractRegistry((first,))
    both = ContractRegistry((first, second))
    anchors = {}
    manifests = []
    for store in (store_a, store_b):
        m = build_policy_manifest(
            small,
            store=store,
            release="a" * 40,
            revision=1,
            previous_sha256="",
            operation_keys=[first.key],
        )
        digest = sha256_hex(m)
        publish_reviewed_policy(client, small, m, reviewed_digest=digest, expected_release="a" * 40)
        manifests.append(m)
        anchors[store] = {"mode": "all-authorized-v3", "kid": kid, "manifest_sha256": digest}
    plan = {"schema": 2, "stores": anchors}
    pins = load_rules(plan, reviewed_digest=sha256_hex(plan))

    def deploy(reg, rev, preview=False, check=lambda a, b: None):
        return sync_deployment(
            client,
            reg,
            pins,
            release=rev * 40,
            preview=preview,
            check_ancestry=check,
            bootstrap={"schema": 1, "manifests": manifests},
        )

    def snapshot():
        return client.hmget(control, ["registry-sync:v1", "policy:" + store_a, "policy:" + store_b])

    before = snapshot()
    for field, value in (("revision", 2), ("scopes", {"contract:HK9802:" + "f" * 64: 1})):
        changed = json.loads(before[2])
        changed[field] = value
        client.hset(
            control, "policy:" + store_b, json.dumps(changed, sort_keys=True, separators=(",", ":"))
        )
        tampered = snapshot()
        prior = client.xlen(audit)
        expect_error(
            lambda: deploy(both, "b"),
            OwnerApprovalError,
            f"WALMART_POLICY_SYNC_DENIED reason=POLICY_{field.upper()}_MISMATCH store={store_b}",
        )
        assert snapshot() == tampered and client.xlen(audit) == prior
        client.hset(control, "policy:" + store_b, before[2])
    assert deploy(both, "b", True)["status"] == "PREVIEW"
    assert snapshot() == before
    assert deploy(small, "b")["status"] == "CHECKPOINTED"
    assert snapshot()[1:] == before[1:]
    assert deployed_rules(client, small, pins) == pins
    before = snapshot()
    other = client.hget(control, "policy:CN2601")

    def intervene(a, b):
        # Concurrent out-of-band change to just one store: check the other did not advance.
        client.hset(control, "policy:" + store_b, b"changed")

    expect_error(
        lambda: deploy(both, "c", check=intervene),
        OwnerApprovalError,
        "WALMART_POLICY_SYNC_DENIED reason=CONCURRENT_POLICY_CHANGE",
    )
    assert snapshot()[:2] == before[:2]
    client.hset(control, "policy:" + store_b, before[2])
    client.hset(control, "enabled", "0")
    expect_error(
        lambda: deploy(both, "c"),
        OwnerApprovalError,
        "WALMART_POLICY_SYNC_DENIED reason=CONTROL_NOT_READY",
    )
    assert snapshot() == before
    client.hset(control, "enabled", "1")
    receipt = deploy(both, "c")
    assert receipt["status"] == "PUBLISHED" and len(receipt["changed"]) == 2
    audit_count = client.xlen(audit)
    assert deploy(both, "c")["status"] == "UNCHANGED" and client.xlen(audit) == audit_count
    expect_error(
        lambda: deployed_rules(client, small, pins),
        OwnerApprovalError,
        "WALMART_POLICY_SYNC_DENIED",
    )
    current = deployed_rules(client, both, pins)
    assert all(current[s].manifest != pins[s].manifest for s in pins)

    # No provider transport. A real signed write must consume exactly the new grant.
    signer = ContractSigner.generate(kid=kid, registry=both)
    bridge = ProtectedScfBridge(
        None, version=3, signer=signer, function_name="szzsbj-walmart-cn9801-executor"
    )
    event = bridge._signed_event(
        store_code=store_a,
        request=both.prepare(second.key, params={"sku": "SYNTHETIC"}, allow_writes=True),
        actor={"kind": "user", "uid": "42"},
        approval_ref="ci-approved",
    )
    owner = OwnerWorker(current, both, json.dumps({kid: signer.public_key_b64()}))
    digest = sha256_hex(event)
    owner._approve(client, json.dumps(event).encode(), digest)
    time.sleep(0.01)
    CloudSafetyGate(client).admit(
        "ci-sync",
        key_id=kid,
        approval_digest=digest,
        contract_scope=shared_contract_scope(store_a, event["contract"]),
        rate_rules=TEST_RATES,
    )
    assert client.hexists(_CONSUMED, digest)
    assert deploy(small, "d")["status"] == "PUBLISHED"
    assert all(json.loads(v)["revision"] == 3 for v in snapshot()[1:])
    assert client.hget(control, "policy:CN2601") == other
    # Rehearse upgrading an existing policy and a forward revert. The archived
    # contract has no rate_rules, and the previous release may never be replayed.
    rates = [{"group": "ci_probe", "limit": 10, "window_ms": 60000}]
    upgraded = ContractRegistry((replace(first, rate_rules=rates),))
    baseline = snapshot()
    missing = _RATE_PREFIX + store_b
    client.hdel(missing, "store")
    expect_error(
        lambda: deploy(upgraded, "e", True),
        OwnerApprovalError,
        f"WALMART_POLICY_SYNC_DENIED reason=RATE_STATE_NOT_READY store={store_b}",
    )
    client.hset(missing, "store", store_b)
    client.expire(missing, 60)
    expect_error(
        lambda: deploy(upgraded, "e"),
        OwnerApprovalError,
        f"WALMART_POLICY_SYNC_DENIED reason=RATE_STATE_NOT_READY store={store_b}",
    )
    client.persist(missing)

    def lose_state(_old, _new):
        client.hdel(missing, "store")

    expect_error(
        lambda: deploy(upgraded, "e", check=lose_state),
        OwnerApprovalError,
        "WALMART_POLICY_SYNC_DENIED reason=CONCURRENT_POLICY_CHANGE",
    )
    client.hset(missing, "store", store_b)
    assert snapshot() == baseline
    assert deploy(upgraded, "e")["status"] == "PUBLISHED"
    assert deploy(upgraded, "e", True)["status"] == "UNCHANGED"
    started = time.time_ns() // 1000000

    def verify(release="e", since=started):
        return verify_rate_rollout(client, upgraded, pins, release=release * 40, since_ms=since)

    def missing_probe(store):
        expect_error(
            verify,
            OwnerApprovalError,
            f"WALMART_POLICY_SYNC_DENIED reason=RATE_PROBE_MISSING_OR_STALE store={store}",
        )

    expect_error(
        lambda: verify("d"),
        OwnerApprovalError,
        "WALMART_POLICY_SYNC_DENIED reason=RATE_RELEASE_MISMATCH",
    )
    expect_error(
        lambda: verify(since=started - 901000),
        OwnerApprovalError,
        "WALMART_POLICY_SYNC_DENIED reason=RATE_PROBE_WINDOW_INVALID",
    )
    missing_probe(store_a)
    active = deployed_rules(client, upgraded, pins)
    probe_signer = ContractSigner.generate(kid=kid, registry=upgraded)
    worker = OwnerWorker(active, upgraded, json.dumps({kid: probe_signer.public_key_b64()}))
    for store in (store_a, store_b):
        probe = ProtectedScfBridge(
            None,
            version=3,
            signer=probe_signer,
            function_name=f"szzsbj-walmart-{store.lower()}-executor",
        )
        signed = probe._signed_event(
            store_code=store,
            request=upgraded.prepare(first.key, body={"page": {"offset": 0, "limit": 200}}),
            actor={"kind": "system", "uid": "walmart-sem-sync"},
            approval_ref="ci-read",
        )
        digest = sha256_hex(signed)
        worker._approve(client, json.dumps(signed).encode(), digest)
        CloudSafetyGate(client).admit(
            "ci-proof-" + store,
            key_id=kid,
            approval_digest=digest,
            contract_scope=shared_contract_scope(store, signed["contract"]),
            rate_rules=rates,
        )
        if store == store_a:
            missing_probe(store_b)
    saved = client.hgetall(missing)
    assert verify()["status"] == "RATE_ADMISSION_VERIFIED"
    assert saved == client.hgetall(missing)
    for index, invalid in enumerate([started - 2000, "f" * 64, "wrong-scope"]):
        proof = json.loads(saved[b"last_approved"])
        proof[index] = invalid
        client.hset(missing, "last_approved", json.dumps(proof))
        missing_probe(store_b)
    client.hset(missing, "last_approved", saved[b"last_approved"])

    def forward_only(previous, release):
        if not (previous == "e" * 40 and release == "f" * 40):
            raise ValueError("not a descendant")

    expect_error(lambda: deploy(small, "d", check=forward_only), ValueError, "not a descendant")
    assert verify()["stores"] == 2
    assert deploy(small, "f", check=forward_only)["status"] == "PUBLISHED"
    assert deploy(small, "f", True)["status"] == "UNCHANGED"
    assert deployed_rules(client, small, pins)
    for original, restored in zip(baseline[1:], snapshot()[1:], strict=True):
        assert json.loads(restored)["revision"] == 5
        assert json.loads(restored)["scopes"] == json.loads(original)["scopes"]
    assert saved == client.hgetall(missing)
    print("RATE_ROLLOUT_REDIS_OK preflight=PASS probes=PASS forward_revert=PASS")
    print("POLICY_SYNC_REDIS_OK preview=PASS atomic=PASS owner=PASS revoke=PASS")


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("isolated CI only")
    client = redis.Redis(host="127.0.0.1", port=6379, socket_timeout=3)
    assert client.dbsize() == 0
    for shop in TEST_STORES:
        client.hset(_RATE_PREFIX + shop, "store", shop)
    control, last, audit = _KEYS
    try:
        registry = builtin_non_get_registry()
        signer = ContractSigner.generate(kid="ci-owner-key", registry=registry)
        store, function = "HK2614", "synthetic-executor"
        bridge = ProtectedScfBridge(None, version=3, signer=signer, function_name=function)
        request = registry.prepare("item_retire", params={"sku": "SYNTHETIC"}, allow_writes=True)
        event = bridge._signed_event(
            store_code=store,
            request=request,
            approval_ref="ci-ticket",
            actor={"kind": "system", "uid": "ci"},
        )
        digest = sha256_hex(event)
        key_field = "key:" + hashlib.sha256(signer.kid.encode()).hexdigest()
        client.hset(control, mapping={"enabled": "1", "min_interval_ms": "1", key_field: "1"})
        client.set(last, 0)
        client.xadd(audit, {"event": "ci_seed"})
        client.hset(_CONSUMED, "ci_seed", "1")

        def grant():
            return approve_reviewed_event(
                client,
                event,
                reviewed_digest=digest,
                public_keys_json=json.dumps({signer.kid: signer.public_key_b64()}),
                store=store,
                function=function,
                operation_key="item_retire",
            )

        gate = CloudSafetyGate(client)
        expect_error(
            lambda: gate.admit("ci-before", key_id=signer.kid, approval_digest=digest),
            ContractError,
            "WALMART_CLOUD_APPROVAL_DENIED",
        )
        assert grant()["approval_sha256"] == digest
        expect_error(grant, OwnerApprovalError, "WALMART_CLOUD_APPROVAL_DENIED")
        gate.admit("ci-once", key_id=signer.kid, approval_digest=digest)
        assert client.hexists(_CONSUMED, digest)
        expect_error(grant, OwnerApprovalError, "WALMART_CLOUD_APPROVAL_DENIED")
        expect_error(
            lambda: gate.admit("ci-replay", key_id=signer.kid, approval_digest=digest),
            ContractError,
            "WALMART_CLOUD_APPROVAL_DENIED",
        )

        # An independent owner publishes a complete reviewed policy, with CAS
        # and exact-event grants bound to its version. All data is synthetic.
        op = with_authorization(
            registry.get("item_retire"),
            family="operations",
            permission="action:walmart:items:retire",
        )
        release_registry = ContractRegistry((op,))
        release = "a" * 40
        policy_signer = ContractSigner.generate(kid=signer.kid, registry=release_registry)
        policy_bridge = ProtectedScfBridge(
            None, version=3, signer=policy_signer, function_name=function
        )
        policy_request = release_registry.prepare(
            "item_retire", params={"sku": "SYNTHETIC"}, allow_writes=True
        )
        policy_event = policy_bridge._signed_event(
            store_code=store,
            request=policy_request,
            approval_ref="ci-policy-ticket",
            actor={"kind": "system", "uid": "ci"},
        )
        policy_digest = sha256_hex(policy_event)
        contract_scope = shared_contract_scope(store, policy_event["contract"])

        def publish(revision, previous, keys):
            manifest = build_policy_manifest(
                release_registry,
                store=store,
                release=release,
                revision=revision,
                previous_sha256=previous,
                operation_keys=keys,
            )
            return publish_reviewed_policy(
                client,
                release_registry,
                manifest,
                reviewed_digest=sha256_hex(manifest),
                expected_release=release,
            )["manifest_sha256"]

        def shared_grant():
            return approve_reviewed_event(
                client,
                policy_event,
                reviewed_digest=policy_digest,
                public_keys_json=json.dumps({policy_signer.kid: policy_signer.public_key_b64()}),
                store=store,
                function=function,
                operation_key="item_retire",
                shared_policy=True,
                trusted_registry=release_registry,
            )

        expect_error(shared_grant, OwnerApprovalError, "WALMART_CLOUD_APPROVAL_DENIED")
        first_policy = publish(1, "", ["item_retire"])
        expect_error(
            lambda: publish(1, "", ["item_retire"]),
            OwnerApprovalError,
            "WALMART_POLICY_PUBLICATION_DENIED",
        )
        assert shared_grant()["approval_sha256"] == policy_digest
        second_policy = publish(2, first_policy, [])
        expect_error(
            lambda: gate.admit(
                "ci-revoked",
                key_id=signer.kid,
                approval_digest=policy_digest,
                contract_scope=contract_scope,
                rate_rules=TEST_RATES,
            ),
            ContractError,
            "WALMART_CLOUD_CONTRACT_DENIED",
        )
        third_policy = publish(3, second_policy, ["item_retire"])
        expect_error(
            lambda: gate.admit(
                "ci-stale-approval",
                key_id=signer.kid,
                approval_digest=policy_digest,
                contract_scope=contract_scope,
                rate_rules=TEST_RATES,
            ),
            ContractError,
            "WALMART_CLOUD_APPROVAL_DENIED",
        )
        assert not client.hexists(_CONSUMED, policy_digest)

        # A stale member must not publish any other store in the same release.
        def publish_batch(previous):
            plan = build_policy_release(
                release_registry,
                release=release,
                selections=[
                    {
                        "store": store,
                        "revision": 4,
                        "previous_sha256": previous,
                        "operation_keys": [],
                    },
                    {
                        "store": "HK2615",
                        "revision": 1,
                        "previous_sha256": "",
                        "operation_keys": ["item_retire"],
                    },
                ],
            )
            return publish_reviewed_release(
                client,
                release_registry,
                plan,
                reviewed_digest=sha256_hex(plan),
                expected_release=release,
            )

        prior = client.hget(control, "policy:" + store)
        expect_error(
            lambda: publish_batch("f" * 64),
            OwnerApprovalError,
            "WALMART_POLICY_PUBLICATION_DENIED",
        )
        assert client.hget(control, "policy:" + store) == prior
        assert not client.hexists(control, "policy:HK2615")
        receipt = publish_batch(third_policy)
        assert receipt["store_count"] == 2
        assert client.hget(control, "policy:" + store) != prior
        assert client.hexists(control, "policy:HK2615")

        client.hset(SCAN_STATE_KEY, "version", "1")
        scope, session = "a" * 64, "b" * 64
        first = RedisScanJournal(client)

        def compete(index):
            with redis.Redis(host="127.0.0.1", port=6379, socket_timeout=3) as other:
                try:
                    with RedisScanJournal(other).scan(
                        f"other-{index}", scope, session_scope=session
                    ):
                        raise AssertionError("parallel scan admitted")
                except PaginationRejected as exc:
                    return str(exc)

        try:
            with first.scan("job", scope, session_scope=session) as progress:
                progress(1, 5)
                with ThreadPoolExecutor(max_workers=8) as pool:
                    results = list(pool.map(compete, range(32)))
                assert results == ["WALMART_SCAN_BUSY"] * 32
                raise RuntimeError("synthetic interruption")
        except RuntimeError as exc:
            assert str(exc) == "synthetic interruption"
        state = first.interrupted_attempt("job", scope, session_scope=session)
        assert state and state["status"] == "interrupted" and state["pages"] == 1
        assert compete(100) == "WALMART_SCAN_BUSY"
        expect_error(
            lambda: first.release_after_quiescence(
                "job",
                scope,
                session_scope=session,
                attempt_token="0" * 32,
                evidence_ref="ci:quiesced",
            ),
            PaginationRejected,
            "WALMART_SCAN_ATTEMPT_CHANGED",
        )
        first.release_after_quiescence(
            "job",
            scope,
            session_scope=session,
            attempt_token=state["token"],
            evidence_ref="ci:quiesced",
        )
        with first.scan("job", scope, session_scope=session) as progress:
            progress(1, 3)
        assert first.interrupted_attempt("job", scope, session_scope=session) is None
        expect_error(
            lambda: first.release_after_quiescence(
                "job",
                scope,
                session_scope=session,
                attempt_token=state["token"],
                evidence_ref="ci:stale",
            ),
            PaginationRejected,
            "WALMART_SCAN_ATTEMPT_CHANGED",
        )
        with first.scan("other", scope, session_scope=session) as progress:
            progress(1, 0)
        client.delete(SCAN_STATE_KEY)
        expect_error(
            lambda: first.scan("lost", scope, session_scope=session).__enter__(),
            PaginationRejected,
            "WALMART_SCAN_JOURNAL_UNAVAILABLE",
        )
        assert not client.exists(SCAN_STATE_KEY)
        verify_provider_rates(client)
        verify_auto_approval(client)
        verify_policy_sync(client)
        print("FOUNDATION_REAL_REDIS_OK owner_exact_once=1 concurrent_denied=32 recovery_cas=PASS")
    finally:
        client.delete(
            control,
            last,
            audit,
            _CONSUMED,
            SCAN_STATE_KEY,
            *(_RATE_PREFIX + s for s in TEST_STORES),
        )
        client.close()


if __name__ == "__main__":
    main()
