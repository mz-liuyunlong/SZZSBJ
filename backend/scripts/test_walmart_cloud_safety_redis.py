"""Exercise the bundled admission Lua against an isolated CI Redis 7 instance.

Never run against an application Redis or a cloud account.
"""

from __future__ import annotations

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor

import redis

from app.integrations.walmart.cloud_safety import CloudSafetyGate
from app.integrations.walmart.contracts import ContractError

CONTROL = "{walmart-cloud-safety}:control"
LAST = "{walmart-cloud-safety}:last-admission"
AUDIT = "{walmart-cloud-safety}:audit"
CONSUMED = "{walmart-cloud-safety}:consumed-approvals"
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


def main() -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("isolated CI only")
    owner = redis.Redis(host="127.0.0.1", port=6379, socket_timeout=3)
    assert owner.dbsize() == 0, "Redis service is not empty"
    assert owner.execute_command("ACL", "GETUSER", USER) is None, "test identity already exists"
    owner.hset(CONTROL, mapping={"enabled": "1", "min_interval_ms": "60000", KEY_FIELD: "1"})
    owner.set(LAST, 0)
    owner.xadd(AUDIT, {"event": "ci_seed"})
    owner.hset(CONSUMED, "ci_seed", "1")
    owner.execute_command(
        "ACL",
        "SETUSER",
        USER,
        "reset",
        "on",
        ">ci-only-password",
        "+eval",
        "+hmget",
        "+hget",
        "+hexists",
        "+hsetnx",
        "+pttl",
        "+get",
        "+time",
        "+set",
        "+xadd",
        "%R~" + CONTROL,
        "%RW~" + LAST,
        "%RW~" + AUDIT,
        "%RW~" + CONSUMED,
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
        with ThreadPoolExecutor(max_workers=16) as executor:
            results = list(executor.map(compete, range(64)))
        assert results.count("admitted") == 1, results
        assert results.count("WALMART_CLOUD_QUOTA_DENIED") == 63, results
        assert owner.xlen(AUDIT) == 2
        with runtime() as client:
            gate = CloudSafetyGate(client)
            try:
                client.hset(CONTROL, "enabled", "0")
            except redis.exceptions.NoPermissionError:
                pass
            else:
                raise AssertionError("runtime can change owner policy")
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
        owner.delete(CONTROL, LAST, AUDIT, CONSUMED)
        owner.close()


if __name__ == "__main__":
    main()
