"""Owner grant and shared scan exclusion against the isolated CI Redis only."""

from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor

import redis

from app.integrations.walmart.cloud_contracts import builtin_non_get_registry
from app.integrations.walmart.cloud_safety import _CONSUMED, _KEYS, CloudSafetyGate
from app.integrations.walmart.contract_signing import ContractSigner
from app.integrations.walmart.contracts import ContractError, sha256_hex
from app.integrations.walmart.owner_approval import OwnerApprovalError, approve_reviewed_event
from app.integrations.walmart.pagination import PaginationRejected
from app.integrations.walmart.scan_recovery import SCAN_STATE_KEY, RedisScanJournal
from app.integrations.walmart.scf_bridge import ProtectedScfBridge


def expect_error(call, cls, code):
    try:
        call()
    except cls as exc:
        assert str(exc) == code, str(exc)
    else:
        raise AssertionError("expected rejection")


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("isolated CI only")
    client = redis.Redis(host="127.0.0.1", port=6379, socket_timeout=3)
    assert client.dbsize() == 0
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
        print("FOUNDATION_REAL_REDIS_OK owner_exact_once=1 concurrent_denied=32 recovery_cas=PASS")
    finally:
        client.delete(control, last, audit, _CONSUMED, SCAN_STATE_KEY)
        client.close()


if __name__ == "__main__":
    main()
