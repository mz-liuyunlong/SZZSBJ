"""Independent deployment only. The executor never reads the deployment marker."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from app.integrations.walmart.auto_approval import OwnerRules
from app.integrations.walmart.cloud_safety import _KEYS, _RATE_PREFIX, shared_contract_scope
from app.integrations.walmart.contracts import (
    ContractRegistry,
    canonical_json,
    operation_from_contract,
    sha256_hex,
)
from app.integrations.walmart.owner_approval import (
    MAX_POLICY_RELEASE_BYTES,
    OwnerApprovalError,
    _prepare_publication,
    build_policy_manifest,
)

# A pinned cohort shares a single marker. Store selection, signing keys and the
# bootstrap manifest pins cannot drift between deployments or consumers.
_MARKER = "registry-sync:v1"
_SHA = re.compile("[a-f0-9]{40}")
_DENIED = "WALMART_POLICY_SYNC_DENIED"

# Also run these checks inside the commit: a stop or key revocation wins even
# when the operator changes it during offline manifest generation.
_READ = """
local function current()
    if redis.call('PTTL', KEYS[1]) ~= -1 or redis.call('PTTL', KEYS[2]) ~= -1
       or redis.call('HGET', KEYS[1], 'enabled') ~= '1' then return 'CONTROL_NOT_READY' end
    local marker = redis.call('HGET', KEYS[1], ARGV[1])
    if marker and (#marker == 0 or #marker > 1024) then return 'MARKER_INVALID' end
    local values = {marker or ''}
    for i, row in ipairs(cjson.decode(ARGV[2])) do
        if #KEYS > 2 then
            local key = KEYS[i+2]
            if redis.call('PTTL',key) ~= -1 or redis.call('HGET',key,'store') ~= row.store then
                return 'RATE_STATE_NOT_READY:' .. row.store
            end
        end
        if redis.call('HGET', KEYS[1], row.key) ~= '1' then return 'KEY_INACTIVE:' .. row.store end
        if row.seller_pin and redis.call('HGET',KEYS[1],'seller-client:' .. row.store)
            ~= row.seller_pin then return 'SELLER_CHANGED' end
        local raw = redis.call('HGET', KEYS[1], 'policy:' .. row.store)
        if not raw or #raw > 65536 then return 'POLICY_UNAVAILABLE:' .. row.store end
        values[#values+1] = raw
    end
    return values
end
"""
_COMMIT = (
    _READ
    + """
local values = current()
if type(values) ~= 'table' then return 0 end
for i, value in ipairs(values) do
    if value ~= ARGV[i+5] then return 0 end
end
local fields = {ARGV[1], ARGV[3]}
for _, change in ipairs(cjson.decode(ARGV[4])) do
    fields[#fields+1] = 'policy:' .. change.store
    fields[#fields+1] = change.snapshot
    if change.seal_enrollment then
        fields[#fields+1] = 'enrollment:' .. change.store
        fields[#fields+1] = 'active'
    end
end
-- Redis script errors do not roll back previous commands. Audit the intent
-- first, then write the complete batch and consumer marker in the last command.
redis.call('XADD', KEYS[2], 'NOMKSTREAM', '*',
           'event', 'contract_policy_sync_intent', 'summary', ARGV[5])
redis.call('HSET', KEYS[1], unpack(fields))
return 1
"""
)


def _require(condition: object) -> None:
    if not condition:
        raise OwnerApprovalError(_DENIED)


def _snapshot(raw: bytes, store: str) -> dict[str, Any]:
    value = json.loads(raw)
    _require(
        canonical_json(value) == raw
        and set(value) == {"schema", "store", "revision", "manifest_sha256", "scopes"}
        and type(value["schema"]) is int
        and value["schema"] == 1
        and value["store"] == store
        and type(value["revision"]) is int
        and 1 <= value["revision"] <= 2147483647
        and re.fullmatch("[a-f0-9]{64}", value["manifest_sha256"])
        and isinstance(value["scopes"], dict)
        and 1 <= len(value["scopes"]) <= 256
        and all(
            re.fullmatch("contract:" + store + ":[a-f0-9]{64}", key)
            and type(flag) is int
            and flag == 1
            for key, flag in value["scopes"].items()
        )
    )
    return value


class PolicyMismatch(OwnerApprovalError):
    """Only emit fixed diagnostics and validated store codes, never remote data."""

    def __init__(self, reason: str, store: str = ""):
        suffix = f" store={store}" if re.fullmatch(r"(?:HK|CN)[0-9]{4}", store) else ""
        super().__init__(f"{_DENIED} reason={reason}{suffix}")


def _verify_bootstrap(
    archive: Any, rules: dict[str, OwnerRules], policies: dict[str, dict[str, Any]]
) -> None:
    # These are archived contracts, not today's catalog: a legitimate first
    # deployment can already contain additions, edits and removals.
    if archive is None:
        raise PolicyMismatch("BOOTSTRAP_ARCHIVE_REQUIRED")
    if (
        not isinstance(archive, dict)
        or set(archive) not in ({"schema", "manifests"}, {"schema", "release", "manifests"})
        or type(archive["schema"]) is not int
        or archive["schema"] != 1
        or not isinstance(archive["manifests"], list)
        or len(archive["manifests"]) != len(rules)
        or len(canonical_json(archive)) > MAX_POLICY_RELEASE_BYTES
    ):
        raise PolicyMismatch("BOOTSTRAP_ARCHIVE_INVALID")
    seen = set()
    for manifest in archive["manifests"]:
        store = manifest.get("store") if isinstance(manifest, dict) else None
        if not isinstance(store, str) or store not in rules or store in seen:
            raise PolicyMismatch("BOOTSTRAP_STORE_SET")
        seen.add(store)
        pin = rules[store].manifest
        live = policies[store]
        if sha256_hex(manifest) != pin or live["manifest_sha256"] != pin:
            raise PolicyMismatch("MANIFEST_DIGEST_MISMATCH", store)
        try:
            # Authenticate the entire archive row before interpreting contracts.
            # Recompute the snapshot from the pinned historic document, without
            # rebuilding its registry_version from a store-specific subset.
            revision = manifest["revision"]
            contracts = manifest["contracts"]
            previous = manifest["previous_sha256"]
            keys = [operation_from_contract(c).key for c in contracts]
            if (
                set(manifest)
                != {"schema", "store", "release", "revision", "previous_sha256", "contracts"}
                or type(manifest["schema"]) is not int
                or manifest["schema"] != 1
                or not _SHA.fullmatch(manifest["release"])
                or archive.get("release", manifest["release"]) != manifest["release"]
                or type(revision) is not int
                or not 1 <= revision <= 2147483647
                or (revision == 1 and previous != "")
                or (revision > 1 and not re.fullmatch("[a-f0-9]{64}", previous))
                or not isinstance(contracts, list)
                or not 1 <= len(contracts) <= 256
                or keys != sorted(set(keys))
            ):
                raise ValueError
            expected = {shared_contract_scope(store, c): 1 for c in contracts}
        except Exception:
            raise PolicyMismatch("BOOTSTRAP_MANIFEST_INVALID", store) from None
        if revision != live["revision"]:
            raise PolicyMismatch("POLICY_REVISION_MISMATCH", store)
        if expected != live["scopes"]:
            raise PolicyMismatch("POLICY_SCOPES_MISMATCH", store)


def _read(client: Any, rules: dict[str, OwnerRules], archive: Any = None, *, rates: bool = False):
    _require(1 <= len(rules) <= 200 and all(r.delegated for r in rules.values()))
    identity = [
        {"store": store, "key": "key:" + hashlib.sha256(rule.kid.encode()).hexdigest()}
        for store, rule in sorted(rules.items())
    ]
    # Declare the exact reviewed cohort for both preflight and the atomic commit.
    # Approval workers keep their existing ACL and never read rate hashes.
    keys = [_KEYS[0], _KEYS[2]]
    if rates:
        keys.extend(_RATE_PREFIX + store for store in sorted(rules))
    args = (len(keys), *keys, _MARKER, canonical_json(identity))
    values = client.eval(_READ + "return current()", *args)
    if isinstance(values, bytes):
        reason, _, store = values.decode("ascii").partition(":")
        if reason in {
            "CONTROL_NOT_READY",
            "MARKER_INVALID",
            "KEY_INACTIVE",
            "POLICY_UNAVAILABLE",
            "RATE_STATE_NOT_READY",
        }:
            raise PolicyMismatch(reason, store)
    _require(isinstance(values, list) and len(values) == len(rules) + 1)
    policies = {}
    for store, raw in zip(sorted(rules), values[1:], strict=True):
        try:
            policies[store] = _snapshot(raw, store)
        except Exception:
            raise PolicyMismatch("POLICY_SNAPSHOT_INVALID", store) from None
    pins = sha256_hex({s: [r.kid, r.manifest] for s, r in rules.items()})
    previous = None
    if values[0]:
        try:
            marker = json.loads(values[0])
            previous = marker["release"]
            _require(_SHA.fullmatch(previous))
        except Exception:
            raise PolicyMismatch("MARKER_INVALID") from None
        if values[0] != _marker(pins, previous, policies):
            raise PolicyMismatch("DEPLOYMENT_SNAPSHOT_DRIFT")
    else:
        _verify_bootstrap(archive, rules, policies)
    return args, values, policies, pins, previous


def _marker(pins: str, release: str, policies: dict[str, Any]) -> bytes:
    return canonical_json({"anchor": pins, "release": release, "policies": sha256_hex(policies)})


def _validate_catalog(registry: ContractRegistry) -> None:
    _require(1 <= len(registry.keys()) <= 256)
    for key in registry.keys():
        operation = registry.get(key)
        _require(
            operation.enabled
            and operation.family
            and operation.permission
            and operation.media_supported
            and operation.source
            and operation.source != "unverified"
        )
        # Validate the serialized representation the runtime will actually see.
        operation_from_contract(registry.contract_for(key))


def _scopes(registry: ContractRegistry, store: str) -> dict[str, int]:
    return {shared_contract_scope(store, registry.contract_for(k)): 1 for k in registry.keys()}


def deployed_rules(
    client: Any, registry: ContractRegistry, rules: dict[str, OwnerRules]
) -> dict[str, OwnerRules]:
    """Follow only a complete deployment matching this worker's own trusted code."""
    _validate_catalog(registry)
    _, _, policies, _, previous = _read(client, rules)
    _require(previous is not None)
    for store, policy in policies.items():
        _require(policy["scopes"] == _scopes(registry, store))
    return {s: replace(rule, manifest=policies[s]["manifest_sha256"]) for s, rule in rules.items()}


def verify_rate_rollout(
    client: Any,
    registry: ContractRegistry,
    rules: dict[str, OwnerRules],
    *,
    release: str,
    since_ms: int,
) -> dict[str, Any]:
    """Read-only check after fresh approved read probes, before resuming queues."""
    _validate_catalog(registry)
    _require(bool(_SHA.fullmatch(release)))
    args, values, policies, _, previous = _read(client, rules, rates=True)
    if previous != release:
        raise PolicyMismatch("RATE_RELEASE_MISMATCH")
    # Read receipts in one round trip. Recheck the complete snapshot after the probes.
    receipts = client.eval(
        _READ
        + """
local state = current()
if type(state) ~= 'table' then return state end
local proofs = {}
for i=3,#KEYS do
    proofs[#proofs+1] = redis.call('HGET', KEYS[i], 'last_approved') or ''
end
return {state, proofs}
""",
        *args,
    )
    if not isinstance(receipts, list) or len(receipts) != 2 or receipts[0] != values:
        raise PolicyMismatch("RATE_SNAPSHOT_DRIFT")
    now = time.time_ns() // 1_000_000
    if type(since_ms) is not int or not now - 900000 <= since_ms <= now:
        raise PolicyMismatch("RATE_PROBE_WINDOW_INVALID")
    for store, raw in zip(sorted(rules), receipts[1], strict=True):
        policy = policies[store]
        if policy["scopes"] != _scopes(registry, store):
            raise PolicyMismatch("RATE_SCOPES_MISMATCH", store)
        try:
            at, manifest, scope = json.loads(raw)
            if (
                type(at) is not int
                or not since_ms <= at <= now
                or manifest != policy["manifest_sha256"]
                or not any(
                    shared_contract_scope(store, registry.contract_for(k)) == scope
                    for k in registry.keys()
                    if registry.get(k).method == "POST"
                    and not registry.get(k).is_write
                    and k != "report_request_create"
                )
            ):
                raise ValueError
        except (ValueError, TypeError):
            raise PolicyMismatch("RATE_PROBE_MISSING_OR_STALE", store) from None
    return {"status": "RATE_ADMISSION_VERIFIED", "release": release, "stores": len(rules)}


def sync_deployment(
    client: Any,
    registry: ContractRegistry,
    rules: dict[str, OwnerRules],
    *,
    release: str,
    check_ancestry: Callable[[str, str], None],
    preview: bool,
    bootstrap: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve the whole registered catalog, never a caller-supplied key list."""
    _require(_SHA.fullmatch(release) and type(preview) is bool)
    _validate_catalog(registry)
    rates = any(registry.get(k).rate_rules is not None for k in registry.keys())
    args, values, policies, pins, previous = _read(client, rules, bootstrap, rates=rates)
    if previous and previous != release:
        check_ancestry(previous, release)
    changes = []
    revisions = {}
    for store, old in policies.items():
        if old["scopes"] == _scopes(registry, store):
            continue
        _require(previous != release)
        candidate = build_policy_manifest(
            registry,
            store=store,
            release=release,
            revision=old["revision"] + 1,
            previous_sha256=old["manifest_sha256"],
            operation_keys=list(registry.keys()),
        )
        digest = sha256_hex(candidate)
        _, encoded = _prepare_publication(
            registry, candidate, reviewed_digest=digest, expected_release=release
        )
        policies[store] = _snapshot(encoded.encode(), store)
        changes.append({"store": store, "snapshot": encoded})
        revisions[store] = {
            "revision": candidate["revision"],
            "previous": old["manifest_sha256"],
            "manifest": digest,
        }
    marker = _marker(pins, release, policies)
    summary = {
        "previous_release": previous,
        "release": release,
        "stores": len(rules),
        "operations": len(registry.keys()),
        "changed": revisions,
        "registry": registry.version(),
    }
    if marker == values[0]:
        return {**summary, "status": "UNCHANGED"}
    if preview:
        return {**summary, "status": "PREVIEW"}
    result = client.eval(
        _COMMIT, *args, marker, canonical_json(changes), canonical_json(summary), *values
    )
    if type(result) is not int or result != 1:
        raise PolicyMismatch("CONCURRENT_POLICY_CHANGE")
    return {**summary, "status": "PUBLISHED" if changes else "CHECKPOINTED"}
