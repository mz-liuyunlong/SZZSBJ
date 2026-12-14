"""Explicit, independently reviewed exact-event handoff. No automatic approval."""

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

from app.integrations.walmart.cloud_contracts import builtin_for
from app.integrations.walmart.cloud_safety import _CONSUMED, _KEYS
from app.integrations.walmart.contract_signing import ContractVerifier, MemoryReplayStore
from app.integrations.walmart.contracts import ContractRegistry, canonical_json, sha256_hex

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
_GRANT = """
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
return redis.call('HSETNX', KEYS[1], 'approval:' .. ARGV[1], expires)
"""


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
            or len(data) > _MAX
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
) -> dict[str, Any]:
    """Owner-side only. Explicit human review of the entire event precedes this call.

    The verifier uses a PRIVATE memory replay store, never the executor replay store.
    The executor independently verifies and consumes the exact grant before transport.
    """
    try:
        if (
            not isinstance(event, dict)
            or set(event) != _EVENT_FIELDS
            or event["version"] != 3
            or event["operation"] != "marketplace_call"
            or event["method"] == "GET"
            or not event["approval_ref"]
            or not _DIGEST.fullmatch(reviewed_digest)
            or len(canonical_json(event)) > _MAX
            or sha256_hex(event) != reviewed_digest
        ):
            raise ValueError
        verified = ContractVerifier.from_env_json(
            public_keys_json,
            bound_store=store,
            bound_function=function,
            replay=MemoryReplayStore(),
        ).verify(event)
        operation = builtin_for(event["contract"])
        if operation.key != operation_key or operation.key != verified.operation.key:
            raise ValueError
        prepared = ContractRegistry((operation,)).prepare(
            operation.key,
            params=event["params"],
            body=event["body"],
            allow_writes=True,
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
        outcome = redis_client.eval(
            _GRANT, len(keys), *keys, reviewed_digest, key_digest, expires * 1000
        )
        if type(outcome) is not int or outcome != 1:
            raise ValueError
        return {"approval_sha256": reviewed_digest, "expires_at": expires}
    except Exception:
        raise OwnerApprovalError("WALMART_CLOUD_APPROVAL_DENIED") from None
