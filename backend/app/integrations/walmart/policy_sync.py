"""Independent deployment only. The executor never reads the deployment marker."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from app.integrations.walmart.auto_approval import OwnerRules
from app.integrations.walmart.cloud_safety import _KEYS, shared_contract_scope
from app.integrations.walmart.contracts import (
    ContractRegistry,
    canonical_json,
    operation_from_contract,
    sha256_hex,
)
from app.integrations.walmart.owner_approval import (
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
       or redis.call('HGET', KEYS[1], 'enabled') ~= '1' then return nil end
    local marker = redis.call('HGET', KEYS[1], ARGV[1])
    if marker and (#marker == 0 or #marker > 1024) then return nil end
    local values = {marker or ''}
    for _, row in ipairs(cjson.decode(ARGV[2])) do
        if redis.call('HGET', KEYS[1], row.key) ~= '1' then return nil end
        local raw = redis.call('HGET', KEYS[1], 'policy:' .. row.store)
        if not raw or #raw > 65536 then return nil end
        values[#values+1] = raw
    end
    return values
end
"""
_COMMIT = (
    _READ
    + """
local values = current()
if not values then return 0 end
for i, value in ipairs(values) do
    if value ~= ARGV[i+5] then return 0 end
end
local fields = {ARGV[1], ARGV[3]}
for _, change in ipairs(cjson.decode(ARGV[4])) do
    fields[#fields+1] = 'policy:' .. change.store
    fields[#fields+1] = change.snapshot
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


def _read(client: Any, rules: dict[str, OwnerRules]):
    _require(1 <= len(rules) <= 200 and all(r.delegated for r in rules.values()))
    identity = [
        {"store": store, "key": "key:" + hashlib.sha256(rule.kid.encode()).hexdigest()}
        for store, rule in sorted(rules.items())
    ]
    args = (2, _KEYS[0], _KEYS[2], _MARKER, canonical_json(identity))
    values = client.eval(_READ + "return current()", *args)
    _require(isinstance(values, list) and len(values) == len(rules) + 1)
    policies = {s: _snapshot(raw, s) for s, raw in zip(sorted(rules), values[1:], strict=True)}
    pins = sha256_hex({s: [r.kid, r.manifest] for s, r in rules.items()})
    previous = None
    if values[0]:
        marker = json.loads(values[0])
        previous = marker["release"]
        _require(_SHA.fullmatch(previous))
        _require(values[0] == _marker(pins, previous, policies))
    else:
        _require(all(p["manifest_sha256"] == rules[s].manifest for s, p in policies.items()))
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


def sync_deployment(
    client: Any,
    registry: ContractRegistry,
    rules: dict[str, OwnerRules],
    *,
    release: str,
    check_ancestry: Callable[[str, str], None],
    preview: bool,
) -> dict[str, Any]:
    """Resolve the whole registered catalog, never a caller-supplied key list."""
    _require(_SHA.fullmatch(release) and type(preview) is bool)
    _validate_catalog(registry)
    args, values, policies, pins, previous = _read(client, rules)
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
    _require(type(result) is int and result == 1)
    return {**summary, "status": "PUBLISHED" if changes else "CHECKPOINTED"}
