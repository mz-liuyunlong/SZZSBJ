"""Independent owner handoff and exact-event grants for the shared cloud gate."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.integrations.walmart import file_stage, public_wire
from app.integrations.walmart.cloud_contracts import builtin_for
from app.integrations.walmart.cloud_safety import (
    _CONSUMED,
    _KEYS,
    _POLICY_LOOKUP,
    shared_contract_scope,
)
from app.integrations.walmart.contract_signing import (
    RISK_WRITE,
    ContractVerifier,
    MemoryReplayStore,
)
from app.integrations.walmart.contracts import (
    ContractRegistry,
    canonical_json,
    operation_from_contract,
    sha256_hex,
)
from app.integrations.walmart.public_wire import INLINE_EVENT_MAX

APPROVAL_DIR_ENV = "SZZSBJ_WALMART_OWNER_APPROVAL_DIR"
_MAX = 3 * 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")
_EVENT_FIELDS = frozenset(
    {
        "version",
        "operation",
        "store_code",
        "function_name",
        "contract",
        "method",
        "path",
        "params",
        "body",
        "accept",
        "risk",
        "approval_ref",
        "actor",
        "auth",
    }
)

# Only the independent owner executes this. Never give the main host this Redis identity.
# The runtime's existing ACL must deny HSET on the control hash.
_GRANT = (
    _POLICY_LOOKUP
    + """
for i=1,#KEYS do
    if redis.call('PTTL', KEYS[i]) ~= -1 then return -1 end
end
if redis.call('HGET', KEYS[1], 'enabled') ~= '1' then return 0 end
if redis.call('HGET', KEYS[1], 'key:' .. ARGV[2]) ~= '1' then return 0 end
local t=redis.call('TIME')
local now=tonumber(t[1])*1000+math.floor(tonumber(t[2])/1000)
local expires=tonumber(ARGV[3])
if not expires or expires <= now+5000 or expires-now > 300000 then return 0 end
if redis.call('HEXISTS', KEYS[4], ARGV[1]) == 1 then return 0 end
local scope = ARGV[4] or ''
local policy_sha = ''
if scope ~= '' then
    local policy = lookup_policy(KEYS[1], scope)
    if not policy then return 0 end
    policy_sha = policy.manifest_sha256
end
-- Automatic approval is valid only for the policy the owner reviewed.
-- Serialize publication/revocation and authorization in the same transaction.
if ARGV[5] then
    if policy_sha == '' or ARGV[5] ~= policy_sha then return 0 end
    local grant = 'approval:' .. ARGV[1]
    local binding = 'approval-policy:' .. ARGV[1]
    if redis.call('HEXISTS', KEYS[1], grant) == 1
        or redis.call('HEXISTS', KEYS[1], binding) == 1 then return 0 end
    if not redis.call('XADD', KEYS[3], 'NOMKSTREAM', '*',
        'event', ARGV[6] or 'auto_read_approval_intent', 'approval_sha256', ARGV[1],
        'contract_scope', scope, 'policy_sha256', policy_sha,
        'key_id_sha256', ARGV[2], 'expires_ms', ARGV[3]) then return -1 end
    -- Set the binding first. If field expiry is unavailable no usable grant exists.
    if redis.call('HSETNX', KEYS[1], binding, policy_sha) ~= 1 then return -1 end
    local bound = redis.call('HPEXPIREAT', KEYS[1], ARGV[3], 'FIELDS', 1, binding)
    if bound[1] ~= 1 then return -1 end
    if redis.call('HSETNX', KEYS[1], grant, expires) ~= 1 then return -1 end
    local issued = redis.call('HPEXPIREAT', KEYS[1], ARGV[3], 'FIELDS', 1, grant)
    if issued[1] ~= 1 then return -1 end
    return 1
end
if redis.call('HSETNX', KEYS[1], 'approval:' .. ARGV[1], expires) ~= 1 then
    return 0
end
if policy_sha ~= '' then
    redis.call('HSET', KEYS[1], 'approval-policy:' .. ARGV[1], policy_sha)
end
return 1
"""
)


class OwnerApprovalError(RuntimeError):
    """No envelopes, provider payloads or credentials in error messages."""


def _directory(path: Path) -> int:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise OwnerApprovalError("WALMART_APPROVAL_DIRECTORY_UNSAFE")
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_private_json(directory: int, name: str, *, limit: int = _MAX) -> Any:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != 0o600
            or st.st_nlink != 1
        ):
            raise OwnerApprovalError("WALMART_APPROVAL_FILE_UNSAFE")
        raw = handle.read(limit + 1)
        if len(raw) > limit:
            raise OwnerApprovalError("WALMART_APPROVAL_FILE_INVALID")

        def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError
                result[key] = value
            return result

        return json.loads(raw, object_pairs_hook=unique)


def _event_limit(event: Mapping[str, Any]) -> int:
    contract = event.get("contract")
    return (
        INLINE_EVENT_MAX
        if isinstance(contract, dict) and isinstance(contract.get("wire"), dict)
        else _MAX
    )


class FileOwnerApproval:
    """Main-side handoff. Receipt is NOT authority: SCF consumes owner state separately.

    The operator transfers the private request and receipt through an approved independent
    channel. This class never connects to the owner's Redis or creates any approval.
    """

    def __init__(self, directory: Path, *, wait_seconds: int = 90) -> None:
        if type(wait_seconds) is not int or not 1 <= wait_seconds <= 90:
            raise OwnerApprovalError("WALMART_APPROVAL_CONFIG_INVALID")
        self._directory = directory
        self._wait = wait_seconds
        try:
            os.close(_directory(directory))
        except OSError:
            raise OwnerApprovalError("WALMART_APPROVAL_CONFIG_INVALID") from None

    def __call__(self, event: Mapping[str, Any]) -> str:
        digest = sha256_hex(dict(event))
        data = canonical_json(dict(event))
        expiry = event.get("auth", {}).get("expires_at")
        if (
            set(event) != _EVENT_FIELDS
            or event.get("method") == "GET"
            or type(expiry) is not int
            or len(data) > _event_limit(event)
            or expiry <= time.time() + 5
        ):
            raise OwnerApprovalError("WALMART_CLOUD_APPROVAL_DENIED")
        name, receipt = digest + ".request.json", digest + ".receipt.json"
        directory = _directory(self._directory)
        created = accepted = False
        try:
            # Atomic publication via a private temporary file and no-overwrite hard link.
            temporary = name + ".pending"
            fd = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory,
            )
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.link(
                    temporary,
                    name,
                    src_dir_fd=directory,
                    dst_dir_fd=directory,
                    follow_symlinks=False,
                )
                created = True
            finally:
                os.unlink(temporary, dir_fd=directory)
            os.fsync(directory)
            until = time.monotonic() + self._wait
            while time.monotonic() < until and time.time() < expiry - 5:
                try:
                    value = read_private_json(directory, receipt, limit=1024)
                except FileNotFoundError:
                    time.sleep(0.25)
                    continue
                if value != {"approval_sha256": digest, "expires_at": expiry}:
                    raise OwnerApprovalError("WALMART_CLOUD_APPROVAL_DENIED")
                accepted = True
                return digest
            raise OwnerApprovalError("WALMART_CLOUD_APPROVAL_DENIED")
        except (OSError, ValueError, TypeError):
            raise OwnerApprovalError("WALMART_CLOUD_APPROVAL_DENIED") from None
        finally:
            try:
                if created:
                    os.unlink(name, dir_fd=directory)
                if accepted:
                    os.unlink(receipt, dir_fd=directory)
                os.fsync(directory)
            finally:
                os.close(directory)


def approval_from_env(env: Mapping[str, str]) -> FileOwnerApproval | None:
    if APPROVAL_DIR_ENV not in env:
        return None
    raw = env[APPROVAL_DIR_ENV]
    if not raw or not Path(raw).is_absolute():
        raise OwnerApprovalError("WALMART_APPROVAL_CONFIG_INVALID")
    return FileOwnerApproval(Path(raw))


def approve_reviewed_event(
    redis_client: Any,
    event: dict[str, Any],
    *,
    reviewed_digest: str,
    public_keys_json: str,
    store: str,
    function: str,
    operation_key: str,
    shared_policy: bool = False,
    trusted_registry: ContractRegistry | None = None,
) -> dict[str, Any]:
    """Owner-side only. Explicit human review of the entire event precedes this call.

    The verifier uses a PRIVATE memory replay store, never the executor replay store.
    The executor independently verifies and consumes the exact grant before transport.
    """
    return _grant_exact_event(
        redis_client,
        event,
        reviewed_digest=reviewed_digest,
        public_keys_json=public_keys_json,
        store=store,
        function=function,
        operation_key=operation_key,
        shared_policy=shared_policy,
        trusted_registry=trusted_registry,
        automatic_manifest=None,
    )


def _grant_exact_event(
    redis_client: Any,
    event: dict[str, Any],
    *,
    reviewed_digest: str,
    public_keys_json: str,
    store: str,
    function: str,
    operation_key: str,
    automatic_manifest: str | None,
    delegated: bool = False,
    inventory_probe: bool = False,
    probe_files_owner: str | None = None,
    shared_policy: bool,
    trusted_registry: ContractRegistry | None = None,
) -> dict[str, Any]:
    if inventory_probe and not (
        delegated
        and shared_policy
        and automatic_manifest
        and operation_key == "wfs_inventory"
        and event.get("actor") == {"kind": "system", "uid": "enrollment"}
        and event.get("method") == "GET"
        and event.get("body") is None
        and event.get("params") == {"limit": 1}
        and type(event["params"]["limit"]) is int
        and event.get("risk") == "read"
        and re.fullmatch(r"enrollment:files:[0-9a-f]{32}", event.get("approval_ref") or "")
    ):
        raise OwnerApprovalError("WALMART_CLOUD_APPROVAL_DENIED")
    try:
        if (
            not isinstance(event, dict)
            or set(event) != _EVENT_FIELDS
            or event["version"] != 3
            or event["operation"] != "marketplace_call"
            or (event["method"] == "GET" and not inventory_probe)
            or not event["approval_ref"]
            or not _DIGEST.fullmatch(reviewed_digest)
            or len(canonical_json(event)) > _event_limit(event)
            or sha256_hex(event) != reviewed_digest
        ):
            raise ValueError
        verified = ContractVerifier.from_env_json(
            public_keys_json,
            bound_store=store,
            bound_function=function,
            replay=MemoryReplayStore(),
        ).verify(event)
        if not shared_policy:
            operation = builtin_for(event["contract"])
        else:
            # Use only the owner's independently reviewed registry. This also
            # covers a new version of an existing contract in a stale SCF package.
            if trusted_registry is None:
                raise ValueError
            operation = trusted_registry.get(operation_key)
            if (
                not operation.enabled
                or not operation.family
                or not operation.permission
                or (operation.method == "GET" and not inventory_probe)
                or operation.is_write != (verified.risk == RISK_WRITE)
                or shared_contract_scope(store, trusted_registry.contract_for(operation_key))
                != shared_contract_scope(store, event["contract"])
            ):
                raise ValueError
        if operation.key != operation_key or operation.key != verified.operation.key:
            raise ValueError
        if inventory_probe:
            file_stage.verify_owner_upload(store, event["auth"]["request_id"], probe_files_owner)
        body = file_stage.read_event_body(event, operation.wire, role="owner")
        prepared = ContractRegistry((operation,)).prepare(
            operation.key,
            params=event["params"],
            body=body,
            allow_writes=True,
        )
        if prepared.wire is not None:
            public_wire.validate_store_headers(
                prepared.wire, prepared.headers, store, prepared.query
            )
        if (
            prepared.method != event["method"]
            or prepared.path != event["path"]
            or prepared.response_kind != event["accept"]
        ):
            raise ValueError
        expires = event["auth"]["expires_at"]
        key_digest = hashlib.sha256(verified.kid.encode()).hexdigest()
        keys = (*_KEYS, _CONSUMED)
        args = [reviewed_digest, key_digest, expires * 1000]
        if shared_policy:
            args.append(shared_contract_scope(store, event["contract"]))
        if automatic_manifest is not None:
            if (
                not shared_policy
                or not _DIGEST.fullmatch(automatic_manifest)
                or (
                    not delegated
                    and (
                        verified.risk != "read"
                        or prepared.is_write
                        or prepared.method != "POST"
                        or prepared.wire is not None
                    )
                )
            ):
                raise ValueError
            args.append(automatic_manifest)
            if delegated:
                args.append("auto_authorized_approval_intent")
        outcome = redis_client.eval(_GRANT, len(keys), *keys, *args)
        if type(outcome) is not int or outcome != 1:
            raise ValueError
        return {"approval_sha256": reviewed_digest, "expires_at": expires}
    except Exception:
        raise OwnerApprovalError("WALMART_CLOUD_APPROVAL_DENIED") from None


# Owner-side policy release. This code is not part of the SCF artifact. Do not
# give the main host or executor the publisher's Redis identity.
_MAX_POLICY_OPERATIONS = 256
_MAX_POLICY_REVISION = 2147483647
_POLICY_FIELDS = {"schema", "store", "release", "revision", "previous_sha256", "contracts"}
_PUBLISH = (
    _POLICY_LOOKUP
    + """
for i=1,#KEYS do
    if redis.call('PTTL', KEYS[i]) ~= -1 then return -1 end
end
local field = 'policy:' .. ARGV[1]
local previous = redis.call('HGET', KEYS[1], field)
local revision = tonumber(ARGV[3])
if not previous then
    if ARGV[2] ~= '' or revision ~= 1 then return 0 end
else
    local current = load_policy(previous, ARGV[1])
    if not current or current.manifest_sha256 ~= ARGV[2]
       or revision ~= current.revision + 1 then return 0 end
end
local candidate = load_policy(ARGV[5], ARGV[1])
if not candidate or candidate.revision ~= revision
   or candidate.manifest_sha256 ~= ARGV[4] then return -1 end
-- Write audit intent before publication. If audit fails, do not publish.
if not redis.call('XADD', KEYS[2], 'NOMKSTREAM', '*',
                  'event', 'contract_policy_publish_intent', 'store', ARGV[1],
                  'policy_sha256', ARGV[4], 'policy_revision', ARGV[3],
                  'previous_policy_sha256', ARGV[2], 'release', ARGV[6])
   then return -1 end
redis.call('HSET', KEYS[1], field, ARGV[5])
return 1
"""
)


def build_policy_manifest(
    registry: ContractRegistry,
    *,
    store: str,
    release: str,
    revision: int,
    previous_sha256: str,
    operation_keys: list[str],
) -> dict[str, Any]:
    """Offline review artifact. A manifest is not a grant."""
    try:
        if (
            not re.fullmatch(r"(?:HK|CN)[0-9]{4}", store)
            or not re.fullmatch(r"[0-9a-f]{40}", release)
            or type(revision) is not int
            or not 1 <= revision <= _MAX_POLICY_REVISION
            or (revision == 1 and previous_sha256 != "")
            or (revision > 1 and not _DIGEST.fullmatch(previous_sha256))
            or not isinstance(operation_keys, list)
            or len(operation_keys) > _MAX_POLICY_OPERATIONS
            or any(not isinstance(key, str) for key in operation_keys)
            or len(set(operation_keys)) != len(operation_keys)
        ):
            raise ValueError
        contracts = []
        for key in sorted(operation_keys):
            op = registry.get(key)
            if (
                not op.enabled
                or not op.permission
                or not op.family
                or not op.media_supported
                or op.path.split("/")[2].casefold() == "token"
            ):
                raise ValueError
            contracts.append(registry.contract_for(key))
        manifest = {
            "schema": 1,
            "store": store,
            "release": release,
            "revision": revision,
            "previous_sha256": previous_sha256,
            "contracts": contracts,
        }
        if len(canonical_json(manifest)) > _MAX:
            raise ValueError
        return manifest
    except Exception:
        raise OwnerApprovalError("WALMART_POLICY_MANIFEST_INVALID") from None


def _prepare_publication(
    registry: ContractRegistry,
    manifest: dict[str, Any],
    *,
    reviewed_digest: str,
    expected_release: str,
) -> tuple[dict[str, Any], str]:
    """Validate the exact reviewed manifest against the independent checkout."""
    if (
        not isinstance(manifest, dict)
        or set(manifest) != _POLICY_FIELDS
        or type(manifest["schema"]) is not int
        or manifest["schema"] != 1
        or manifest["release"] != expected_release
        or not isinstance(manifest["contracts"], list)
        or len(manifest["contracts"]) > _MAX_POLICY_OPERATIONS
        or not _DIGEST.fullmatch(reviewed_digest)
        or sha256_hex(manifest) != reviewed_digest
    ):
        raise ValueError
    expected = build_policy_manifest(
        registry,
        store=manifest["store"],
        release=manifest["release"],
        revision=manifest["revision"],
        previous_sha256=manifest["previous_sha256"],
        operation_keys=[contract["key"] for contract in manifest["contracts"]],
    )
    if canonical_json(expected) != canonical_json(manifest):
        raise ValueError
    store = manifest["store"]
    snapshot = {
        "schema": 1,
        "store": store,
        "revision": manifest["revision"],
        "manifest_sha256": reviewed_digest,
        "scopes": {shared_contract_scope(store, contract): 1 for contract in manifest["contracts"]},
    }
    encoded = canonical_json(snapshot).decode("utf-8")
    if len(encoded.encode("utf-8")) > 65536:
        raise ValueError
    return {
        "store": store,
        "revision": manifest["revision"],
        "manifest_sha256": reviewed_digest,
        "release": expected_release,
        "contract_count": len(manifest["contracts"]),
    }, encoded


def publish_reviewed_policy(
    redis_client: Any,
    registry: ContractRegistry,
    manifest: dict[str, Any],
    *,
    reviewed_digest: str,
    expected_release: str,
) -> dict[str, Any]:
    """Owner-only CAS publication of an explicitly reviewed complete store policy."""
    try:
        receipt, encoded = _prepare_publication(
            registry, manifest, reviewed_digest=reviewed_digest, expected_release=expected_release
        )
        result = redis_client.eval(
            _PUBLISH,
            2,
            _KEYS[0],
            _KEYS[2],
            receipt["store"],
            manifest["previous_sha256"],
            manifest["revision"],
            reviewed_digest,
            encoded,
            expected_release,
        )
        if type(result) is not int or result != 1:
            raise ValueError
        return receipt
    except Exception:
        raise OwnerApprovalError("WALMART_POLICY_PUBLICATION_DENIED") from None


MAX_POLICY_RELEASE_BYTES = 32 * 1024 * 1024
_MAX_RELEASE_STORES = 200
_SELECTION_FIELDS = {"store", "revision", "previous_sha256", "operation_keys"}
_PUBLISH_BATCH = (
    _POLICY_LOOKUP
    + """
for i=1,#KEYS do
    if redis.call('PTTL', KEYS[i]) ~= -1 then return -1 end
end
local ok, rows = pcall(cjson.decode, ARGV[1])
if not ok or type(rows) ~= 'table' or #rows < 1 or #rows > 200 then return -1 end
local fields = {}
local seen = {}
for _, row in ipairs(rows) do
    local store = row.store
    if type(store) ~= 'string' or seen[store] then return -1 end
    seen[store] = true
    local field = 'policy:' .. store
    local previous = redis.call('HGET', KEYS[1], field)
    if not previous then
        if row.previous_sha256 ~= '' or row.revision ~= 1 then return 0 end
    else
        local current = load_policy(previous, store)
        if not current or current.manifest_sha256 ~= row.previous_sha256
           or row.revision ~= current.revision + 1 then return 0 end
    end
    local candidate = load_policy(row.snapshot, store)
    if not candidate or candidate.revision ~= row.revision
       or candidate.manifest_sha256 ~= row.manifest_sha256 then return -1 end
    fields[#fields+1] = field
    fields[#fields+1] = row.snapshot
end
-- All stores passed CAS before any publication. One HSET replaces the full batch.
if not redis.call('XADD', KEYS[2], 'NOMKSTREAM', '*',
                  'event', 'contract_policy_batch_publish_intent',
                  'release_sha256', ARGV[2], 'release', ARGV[3],
                  'stores', ARGV[4]) then return -1 end
redis.call('HSET', KEYS[1], unpack(fields))
return 1
"""
)


def build_policy_release(
    registry: ContractRegistry, *, release: str, selections: list[dict[str, Any]]
) -> dict[str, Any]:
    """Build one offline review artifact for up to 200 explicitly selected stores."""
    try:
        if not isinstance(selections, list) or not 1 <= len(selections) <= _MAX_RELEASE_STORES:
            raise ValueError
        if any(not isinstance(row, dict) or set(row) != _SELECTION_FIELDS for row in selections):
            raise ValueError
        stores = [row["store"] for row in selections]
        if len(set(stores)) != len(stores):
            raise ValueError
        manifests = [
            build_policy_manifest(registry, release=release, **row)
            for row in sorted(selections, key=lambda row: row["store"])
        ]
        candidate = {"schema": 1, "release": release, "manifests": manifests}
        if len(canonical_json(candidate)) > MAX_POLICY_RELEASE_BYTES:
            raise ValueError
        return candidate
    except Exception:
        raise OwnerApprovalError("WALMART_POLICY_MANIFEST_INVALID") from None


def publish_reviewed_release(
    redis_client: Any,
    registry: ContractRegistry,
    release: dict[str, Any],
    *,
    reviewed_digest: str,
    expected_release: str,
) -> dict[str, Any]:
    """Publish an exact independently reviewed batch; a stale store aborts all stores."""
    try:
        if (
            not isinstance(release, dict)
            or set(release) != {"schema", "release", "manifests"}
            or type(release["schema"]) is not int
            or release["schema"] != 1
            or release["release"] != expected_release
            or not isinstance(release["manifests"], list)
            or not 1 <= len(release["manifests"]) <= _MAX_RELEASE_STORES
            or len(canonical_json(release)) > MAX_POLICY_RELEASE_BYTES
            or not _DIGEST.fullmatch(reviewed_digest)
            or sha256_hex(release) != reviewed_digest
        ):
            raise ValueError
        entries, receipts, audit = [], [], []
        for manifest in release["manifests"]:
            receipt, encoded = _prepare_publication(
                registry,
                manifest,
                reviewed_digest=sha256_hex(manifest),
                expected_release=expected_release,
            )
            metadata = {
                **receipt,
                "previous_sha256": manifest["previous_sha256"],
            }
            entries.append({**metadata, "snapshot": encoded})
            receipts.append(receipt)
            audit.append(metadata)
        stores = [row["store"] for row in receipts]
        if stores != sorted(set(stores)):
            raise ValueError
        result = redis_client.eval(
            _PUBLISH_BATCH,
            2,
            _KEYS[0],
            _KEYS[2],
            canonical_json(entries).decode("utf-8"),
            reviewed_digest,
            expected_release,
            canonical_json(audit).decode("utf-8"),
        )
        if type(result) is not int or result != 1:
            raise ValueError
        return {
            "release": expected_release,
            "release_sha256": reviewed_digest,
            "store_count": len(receipts),
            "stores": receipts,
        }
    except Exception:
        raise OwnerApprovalError("WALMART_POLICY_PUBLICATION_DENIED") from None


def build_next_policy_release(
    registry: ContractRegistry,
    *,
    release: str,
    baseline: dict[str, Any],
    baseline_digest: str,
    selections: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Offline delta from an archived successful publication, not a live-state probe.

    Existing selections carry forward. New capabilities or removals require an
    explicit complete per-store key selection. Unrelated registry changes do not
    rotate a store's policy or invalidate its exact-event approvals.
    """
    try:
        if (
            not re.fullmatch(r"[0-9a-f]{40}", release)
            or not _DIGEST.fullmatch(baseline_digest)
            or not isinstance(baseline, dict)
            or set(baseline)
            not in (
                {"schema", "manifests"},
                {"schema", "release", "manifests"},
            )
            or type(baseline["schema"]) is not int
            or baseline["schema"] != 1
            or not isinstance(baseline["manifests"], list)
            or not 1 <= len(baseline["manifests"]) <= _MAX_RELEASE_STORES
            or len(canonical_json(baseline)) > MAX_POLICY_RELEASE_BYTES
            or sha256_hex(baseline) != baseline_digest
            or not isinstance(selections, list)
            or len(selections) > _MAX_RELEASE_STORES
        ):
            raise ValueError
        overrides = {}
        for row in selections:
            if (
                not isinstance(row, dict)
                or set(row) != {"store", "operation_keys"}
                or not isinstance(row["store"], str)
                or row["store"] in overrides
                or not isinstance(row["operation_keys"], list)
                or any(not isinstance(key, str) for key in row["operation_keys"])
            ):
                raise ValueError
            overrides[row["store"]] = sorted(row["operation_keys"])

        previous, next_manifests, changes = {}, [], []
        for old in baseline["manifests"]:
            if (
                not isinstance(old, dict)
                or set(old) != _POLICY_FIELDS
                or type(old["schema"]) is not int
                or old["schema"] != 1
                or not re.fullmatch(r"(?:HK|CN)[0-9]{4}", old["store"])
                or old["store"] in previous
                or not re.fullmatch(r"[0-9a-f]{40}", old["release"])
                or ("release" in baseline and old["release"] != baseline["release"])
                or type(old["revision"]) is not int
                or not 1 <= old["revision"] <= _MAX_POLICY_REVISION
                or (old["revision"] == 1 and old["previous_sha256"] != "")
                or (old["revision"] > 1 and not _DIGEST.fullmatch(old["previous_sha256"]))
                or not isinstance(old["contracts"], list)
                or len(old["contracts"]) > _MAX_POLICY_OPERATIONS
                or len(canonical_json(old)) > _MAX
            ):
                raise ValueError
            store = old["store"]
            # Validate the archived shape without requiring it to equal today's registry.
            old_ops = [operation_from_contract(contract) for contract in old["contracts"]]
            ContractRegistry(tuple(old_ops))
            old_keys = [op.key for op in old_ops]
            if old_keys != sorted(set(old_keys)):
                raise ValueError
            previous[store] = old
            keys = overrides.get(store, old_keys)
            # Compare exact store scopes before creating a new revision. In particular,
            # aggregate registry_version and release SHA are not contract changes.
            candidate = build_policy_manifest(
                registry,
                store=store,
                release=release,
                revision=1,
                previous_sha256="",
                operation_keys=keys,
            )
            old_scopes = {
                contract["key"]: shared_contract_scope(store, contract)
                for contract in old["contracts"]
            }
            new_scopes = {
                contract["key"]: shared_contract_scope(store, contract)
                for contract in candidate["contracts"]
            }
            if old_scopes == new_scopes:
                next_manifests.append(old)
                continue
            if old["revision"] == _MAX_POLICY_REVISION:
                raise ValueError
            candidate["revision"] = old["revision"] + 1
            candidate["previous_sha256"] = sha256_hex(old)
            changes.append(
                {
                    "store": store,
                    "revision": candidate["revision"],
                    "added": sorted(new_scopes.keys() - old_scopes.keys()),
                    "removed": sorted(old_scopes.keys() - new_scopes.keys()),
                    "changed": sorted(
                        key
                        for key in new_scopes.keys() & old_scopes.keys()
                        if new_scopes[key] != old_scopes[key]
                    ),
                }
            )
            next_manifests.append(candidate)
        if set(overrides) - set(previous):
            # New stores must be provisioned and published explicitly first.
            raise ValueError
        changed_stores = {row["store"] for row in changes}
        next_manifests.sort(key=lambda row: row["store"])
        publication = {
            "schema": 1,
            "release": release,
            "manifests": [row for row in next_manifests if row["store"] in changed_stores],
        }
        next_baseline = {"schema": 1, "manifests": next_manifests}
        plan = {
            "schema": 1,
            "release": release,
            "previous_baseline_sha256": baseline_digest,
            "selections": [
                {"store": store, "operation_keys": keys}
                for store, keys in sorted(overrides.items())
            ],
            "changes": sorted(changes, key=lambda row: row["store"]),
            "publication": publication,
            "next_baseline_sha256": sha256_hex(next_baseline),
        }
        if (
            len(canonical_json(plan)) > MAX_POLICY_RELEASE_BYTES
            or len(canonical_json(next_baseline)) > MAX_POLICY_RELEASE_BYTES
        ):
            raise ValueError
        return plan, next_baseline
    except Exception:
        raise OwnerApprovalError("WALMART_POLICY_BASELINE_INVALID") from None


def apply_next_policy_release(
    redis_client: Any,
    registry: ContractRegistry,
    plan: dict[str, Any],
    *,
    baseline: dict[str, Any],
    baseline_digest: str,
    reviewed_digest: str,
    expected_release: str,
) -> dict[str, Any]:
    """Rebuild the reviewed plan, publish its CAS delta and return the next archive.

    The returned archive is eligible for future planning only after success.
    A no-change result never calls Redis and does not assert live-state equality.
    """
    try:
        if not _DIGEST.fullmatch(reviewed_digest) or sha256_hex(plan) != reviewed_digest:
            raise ValueError
        expected, next_baseline = build_next_policy_release(
            registry,
            release=expected_release,
            baseline=baseline,
            baseline_digest=baseline_digest,
            selections=plan["selections"],
        )
        if canonical_json(plan) != canonical_json(expected):
            raise ValueError
        publication = expected["publication"]
        if publication["manifests"]:
            receipt = publish_reviewed_release(
                redis_client,
                registry,
                publication,
                reviewed_digest=sha256_hex(publication),
                expected_release=expected_release,
            )
            status = "PUBLISHED"
        else:
            receipt = None
            status = "NO_POLICY_CHANGE"
        return {
            "status": status,
            "receipt": receipt,
            "plan_sha256": reviewed_digest,
            "baseline": {"manifest": next_baseline, "sha256": sha256_hex(next_baseline)},
        }
    except Exception:
        raise OwnerApprovalError("WALMART_POLICY_PUBLICATION_DENIED") from None
