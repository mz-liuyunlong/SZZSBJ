"""Exercise the bundled admission Lua against an isolated CI Redis 7 instance.

Never run against an application Redis or a cloud account.
"""

from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import redis

from app.integrations.walmart.cloud_safety import _RATE_PREFIX, CloudSafetyGate
from app.integrations.walmart.contracts import ContractError

CONTROL = "{walmart-cloud-safety}:control"
LAST = "{walmart-cloud-safety}:last-admission"
AUDIT = "{walmart-cloud-safety}:audit"
CONSUMED = "{walmart-cloud-safety}:consumed-approvals"
RATE_KEYS = [_RATE_PREFIX + s for s in ("HK2614", "HK2613")]
RATES = [{"group": "ci", "limit": 1, "window_ms": 60000}]
USER = "ci-admission-runtime"
KEY = "ci-key"
KEY_FIELD = "key:" + hashlib.sha256(KEY.encode()).hexdigest()


def expect_denied(gate: CloudSafetyGate, code: str, request_id: str) -> None:
    try:
        gate.admit(request_id, key_id=KEY)
    except ContractError as exc:
        assert str(exc) == code, str(exc)
    else:
        raise AssertionError("unexpected admission")


def verify_scoped_admission(owner, gate, scope, other_scope):
    # The old interval can still be busy. It must not fence a store bucket.
    before = owner.get(LAST)
    policy = {
        "schema": 1,
        "store": "HK2613",
        "revision": 1,
        "manifest_sha256": "a" * 64,
        "scopes": {other_scope: 1},
    }
    owner.hset(CONTROL, "policy:HK2613", json.dumps(policy))

    def take(index, scope=scope, groups=("shipment",), approval=None):
        try:
            gate.admit(
                f"rate-{index}",
                key_id=KEY,
                contract_scope=scope,
                approval_digest=approval,
                rate_rules=[{"group": g, "limit": 2, "window_ms": 3600000} for g in groups],
            )
            return "allowed"
        except ContractError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(take, range(32)))
    quota = "WALMART_CLOUD_QUOTA_DENIED"
    assert results.count("allowed") == 2 and results.count(quota) == 30, results
    assert take(32, other_scope) == "allowed"
    assert take(33, groups=("items", "shipment")) == quota
    assert take(34, groups=("items",)) == "allowed"
    assert take(35, groups=("items",)) == "allowed"
    assert take(36, groups=("items",)) == quota
    digest = "e" * 64
    owner.hset(
        CONTROL,
        mapping={
            "approval:" + digest: owner.time()[0] * 1000 + 60000,
            "approval-policy:" + digest: "a" * 64,
        },
    )
    assert take(37, approval=digest) == quota
    assert not owner.hexists(CONSUMED, digest)
    owner.hset(CONTROL, "enabled", "0")
    assert take(38, other_scope) == "WALMART_CLOUD_HALTED"
    owner.hset(CONTROL, "enabled", "1")
    assert owner.get(LAST) == before
    owner.delete(RATE_KEYS[1])
    assert take(39, other_scope) == "WALMART_CLOUD_CONTROL_UNAVAILABLE"
    assert not owner.exists(RATE_KEYS[1])
    prepare = Path(__file__).with_name("prepare_walmart_store_rates.lua").read_text()
    saved = owner.hgetall(RATE_KEYS[0])
    assert owner.eval(prepare, 3, CONTROL, *RATE_KEYS)[3] == b"would_create=1"
    assert not owner.exists(RATE_KEYS[1])
    bad = _RATE_PREFIX + "CN9999"
    try:
        owner.eval(prepare, 4, CONTROL, *RATE_KEYS, bad, "apply")
    except redis.ResponseError as exc:
        assert "STOP" in str(exc)
    else:
        raise AssertionError("invalid policy accepted")
    assert not owner.exists(RATE_KEYS[1], bad)
    for count in (1, 0):
        assert (
            owner.eval(prepare, 3, CONTROL, *RATE_KEYS, "apply")[3] == f"created={count}".encode()
        )
    assert owner.hgetall(RATE_KEYS[0]) == saved
    assert owner.hget(RATE_KEYS[1], "store") == b"HK2613"
    print("STORE_QUOTA_REDIS_OK isolation=PASS multigroup=PASS no_double_spend=PASS")


def main() -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("isolated CI only")
    owner = redis.Redis(host="127.0.0.1", port=6379, socket_timeout=3)
    assert owner.dbsize() == 0, "Redis service is not empty"
    assert owner.execute_command("ACL", "GETUSER", USER) is None, "test identity already exists"
    owner.hset(CONTROL, mapping={"enabled": "1", "min_interval_ms": "60000", KEY_FIELD: "1"})
    owner.set(LAST, 0)
    for k in RATE_KEYS:
        owner.hset(k, "store", k.split(":")[-1])
    owner.xadd(AUDIT, {"event": "ci_seed"})
    owner.hset(CONSUMED, "ci_seed", "1")
    owner.execute_command(
        "ACL",
        "SETUSER",
        USER,
        "reset",
        "on",
        ">ci-only-password",
        # EVAL declares every key as potentially writable. The root grants
        # EVAL only, while selectors restrict each actual Lua command by key.
        "+eval",
        "+time",
        "~" + CONTROL,
        "~" + LAST,
        "~" + _RATE_PREFIX + "*",
        f"(+hget +hset +pttl ~{_RATE_PREFIX}*)",
        "~" + AUDIT,
        "~" + CONSUMED,
        f"(+hmget +hget +pttl ~{CONTROL})",
        f"(+get +set +pttl ~{LAST})",
        f"(+xadd +pttl ~{AUDIT})",
        f"(+hexists +hsetnx +pttl ~{CONSUMED})",
    )

    def runtime() -> redis.Redis:
        return redis.Redis(
            host="127.0.0.1",
            port=6379,
            username=USER,
            password="ci-only-password",
            socket_timeout=3,
        )

    def compete(index: int) -> str:
        with runtime() as client:
            try:
                CloudSafetyGate(client).admit(f"ci-request-{index}", key_id=KEY)
            except ContractError as exc:
                return str(exc)
            return "admitted"

    try:
        # Report ACL configuration errors from this synthetic service before
        # the production gate masks them as a stable fail-closed status.
        for command in (
            ("EVAL", "return 1", 3, CONTROL, LAST, AUDIT),
            ("HGET", CONTROL, "enabled"),
            ("SET", LAST, "0"),
            ("XADD", AUDIT, "*", "event", "ci_probe"),
            ("HSETNX", CONSUMED, "probe", "1"),
        ):
            assert owner.execute_command("ACL", "DRYRUN", USER, *command) == b"OK"
        with ThreadPoolExecutor(max_workers=16) as executor:
            results = list(executor.map(compete, range(64)))
        if results.count("admitted") != 1:
            # Only this test Redis has synthetic keys and users.
            print("CI_ACL_DIAGNOSTIC", owner.execute_command("ACL", "LOG", 5))
        assert results.count("admitted") == 1, results
        assert results.count("WALMART_CLOUD_QUOTA_DENIED") == 63, results
        assert owner.xlen(AUDIT) == 2
        with runtime() as client:
            gate = CloudSafetyGate(client)
            for command in (
                ("HSET", CONTROL, "enabled", "0"),
                ("SET", CONTROL, "invalid"),
                ("SET", AUDIT, "invalid"),
                ("DEL", AUDIT),
                ("DEL", CONSUMED),
            ):
                try:
                    client.execute_command(*command)
                except redis.exceptions.NoPermissionError:
                    pass
                else:
                    raise AssertionError("runtime can mutate owner or audit state")
            owner.hset(CONTROL, KEY_FIELD, "0")
            expect_denied(gate, "WALMART_CLOUD_KEY_DENIED", "ci-revoked")
            owner.hset(CONTROL, KEY_FIELD, "1")
            owner.hset(CONTROL, "enabled", "0")
            expect_denied(gate, "WALMART_CLOUD_HALTED", "ci-halted")
            owner.hset(CONTROL, "enabled", "1")
            # An independent exact approval is consumed once. A valid caller
            # cannot substitute a different digest or extend its deadline.
            digest = "a" * 64
            seconds, micros = owner.time()
            now_ms = seconds * 1000 + micros // 1000
            owner.hset(CONTROL, "approval:" + digest, now_ms + 60000)
            owner.set(LAST, 0)
            gate.admit("ci-write", key_id=KEY, approval_digest=digest)
            assert owner.hexists(CONSUMED, digest)
            owner.set(LAST, 0)
            for denied_digest in (digest, "b" * 64):
                try:
                    gate.admit("ci-denied-write", key_id=KEY, approval_digest=denied_digest)
                except ContractError as exc:
                    assert str(exc) == "WALMART_CLOUD_APPROVAL_DENIED"
                else:
                    raise AssertionError("unapproved or consumed write admitted")
            owner.hset(CONTROL, "approval:" + "c" * 64, now_ms - 1)
            try:
                gate.admit("ci-expired-write", key_id=KEY, approval_digest="c" * 64)
            except ContractError as exc:
                assert str(exc) == "WALMART_CLOUD_APPROVAL_DENIED"
            else:
                raise AssertionError("expired approval admitted")
            # Central contract policy is owner-only, revocable, and scoped.
            scope = "contract:HK2614:" + "d" * 64
            other_scope = "contract:HK2613:" + "d" * 64
            owner.set(LAST, 0)
            for denied_scope in (scope, other_scope):
                try:
                    gate.admit(
                        "ci-unapproved-contract",
                        key_id=KEY,
                        contract_scope=denied_scope,
                        rate_rules=RATES,
                    )
                except ContractError as exc:
                    assert str(exc) == "WALMART_CLOUD_CONTRACT_DENIED"
                else:
                    raise AssertionError("unapproved contract admitted")
            try:
                client.hset(CONTROL, scope, "1")
            except redis.exceptions.NoPermissionError:
                pass
            else:
                raise AssertionError("runtime can grant a contract")
            # Raw scope fields are not a policy publication.
            owner.hset(CONTROL, scope, "1")
            try:
                gate.admit("ci-raw-field", key_id=KEY, contract_scope=scope, rate_rules=RATES)
            except ContractError as exc:
                assert str(exc) == "WALMART_CLOUD_CONTRACT_DENIED"
            else:
                raise AssertionError("raw policy field admitted")
            snapshot = {
                "schema": 1,
                "store": "HK2614",
                "revision": 1,
                "manifest_sha256": "a" * 64,
                "scopes": {scope: 1},
            }
            owner.hset(CONTROL, "policy:HK2614", json.dumps(snapshot))
            gate.admit("ci-approved-contract", key_id=KEY, contract_scope=scope, rate_rules=RATES)
            admitted = owner.xrevrange(AUDIT, count=1)[0][1]
            assert admitted[b"contract_scope"] == scope.encode()
            assert admitted[b"policy_sha256"] == b"a" * 64
            verify_scoped_admission(owner, gate, scope, other_scope)
            snapshot["revision"] = 2
            snapshot["manifest_sha256"] = "b" * 64
            snapshot["scopes"] = {}
            owner.hset(CONTROL, "policy:HK2614", json.dumps(snapshot))
            owner.set(LAST, 0)
            try:
                gate.admit(
                    "ci-revoked-contract", key_id=KEY, contract_scope=scope, rate_rules=RATES
                )
            except ContractError as exc:
                assert str(exc) == "WALMART_CLOUD_CONTRACT_DENIED"
            else:
                raise AssertionError("revoked contract admitted")
            owner.delete(LAST)
            expect_denied(gate, "WALMART_CLOUD_CONTROL_UNAVAILABLE", "ci-missing")
            assert not owner.exists(LAST), "runtime recreated missing state"
            owner.set(LAST, 0)
            owner.delete(AUDIT)
            expect_denied(gate, "WALMART_CLOUD_CONTROL_UNAVAILABLE", "ci-no-audit")
            assert not owner.exists(AUDIT), "runtime recreated missing audit"
        print("CLOUD_ADMISSION_REAL_REDIS_OK admitted=1 quota_denied=63")
    finally:
        owner.execute_command("ACL", "DELUSER", USER)
        owner.delete(CONTROL, LAST, AUDIT, CONSUMED, *RATE_KEYS)
        owner.close()


if __name__ == "__main__":
    main()
