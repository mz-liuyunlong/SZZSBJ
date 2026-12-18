"""Independent cloud admission boundary for previously authorized operations.

No request can create/reset control state, expand an allowlist or grant a write.
The cloud owner must independently control the shared state and audit retention.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from app.integrations.walmart.contracts import ContractError, sha256_hex

MODE_ENV = "SZZSBJ_WALMART_CLOUD_SECURITY_MODE"
REDIS_ENV = "SZZSBJ_WALMART_CLOUD_SECURITY_REDIS_URL"
_KEYS = (
    "{walmart-cloud-safety}:control",
    "{walmart-cloud-safety}:last-admission",
    "{walmart-cloud-safety}:audit",
)
_CONSUMED = "{walmart-cloud-safety}:consumed-approvals"


def shared_contract_scope(store: str, contract: dict[str, Any]) -> str:
    """Bind the full contract and store, not an unrelated aggregate registry version."""
    if not re.fullmatch(r"(?:HK|CN)[0-9]{4}", store) or not isinstance(contract, dict):
        raise ContractError("WALMART_CLOUD_POLICY_CONFIG_INVALID")
    digest = sha256_hex(
        {key: value for key, value in contract.items() if key != "registry_version"}
    )
    return f"contract:{store}:{digest}"


# Only the independently administered, versioned snapshot is authoritative.
# Raw legacy per-scope fields cannot grant access. This Lua is shared by the
# admission and owner-side publication/approval commands.
_POLICY_LOOKUP = """
local function load_policy(raw, store)
    if not raw or #raw > 65536 then return nil end
    local ok, policy = pcall(cjson.decode, raw)
    if not ok or type(policy) ~= 'table' or policy.schema ~= 1
       or policy.store ~= store or type(policy.revision) ~= 'number'
       or policy.revision % 1 ~= 0 or policy.revision < 1
       or policy.revision > 2147483647
       or type(policy.manifest_sha256) ~= 'string'
       or #policy.manifest_sha256 ~= 64
       or not string.match(policy.manifest_sha256, '^[0-9a-f]+$')
       or type(policy.scopes) ~= 'table' then return nil end
    return policy
end
local function lookup_policy(control, scope)
    local store = string.match(scope, '^contract:([A-Z][A-Z]%d%d%d%d):[0-9a-f]+$')
    if not store or #scope ~= 80 then return nil end
    local policy = load_policy(redis.call('HGET', control, 'policy:' .. store), store)
    if not policy or policy.scopes[scope] ~= 1 then return nil end
    return policy
end
"""


# One global, conservative admission interval across all workers. The control
# hash is read-only to the runtime identity. No key may be created by admission.
# A consumed interval is not refunded if audit persistence fails.
_ADMIT = (
    _POLICY_LOOKUP
    + """
local control = redis.call('HMGET', KEYS[1], 'enabled', 'min_interval_ms')
if control[1] == '0' then return 0 end
local interval = tonumber(control[2])
if control[1] ~= '1' or not interval or interval % 1 ~= 0
   or interval < 1 or interval > 86400000 then return -1 end
for i = 1, #KEYS do
    if redis.call('PTTL', KEYS[i]) ~= -1 then return -1 end
end
if redis.call('HGET', KEYS[1], 'key:' .. ARGV[2]) ~= '1' then return 3 end
local contract_scope = ARGV[4] or ''
local policy_sha = ''
local policy_revision = ''
if contract_scope ~= '' then
    local policy = lookup_policy(KEYS[1], contract_scope)
    if not policy then return 5 end
    policy_sha = policy.manifest_sha256
    policy_revision = tostring(policy.revision)
end
local last = tonumber(redis.call('GET', KEYS[2]))
if not last or last < 0 or last % 1 ~= 0 then return -1 end
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
if now < last then return -1 end
local kind = 'read_admission'
local approval = ''
if #KEYS == 4 then
    approval = ARGV[3]
    local deadline = tonumber(redis.call('HGET', KEYS[1], 'approval:' .. approval))
    if not deadline or deadline % 1 ~= 0 or deadline <= now
       or deadline - now > 900000 then return 4 end
    if redis.call('HEXISTS', KEYS[4], approval) == 1 then return 4 end
    if policy_sha ~= '' and redis.call('HGET', KEYS[1], 'approval-policy:' .. approval)
       ~= policy_sha then return 4 end
    kind = 'write_admission'
end
if now - last < interval then return 2 end
if #KEYS == 4 then
    if redis.call('HSETNX', KEYS[4], approval, now) ~= 1 then return 4 end
end
if not redis.call('SET', KEYS[2], now, 'XX') then return -1 end
if not redis.call('XADD', KEYS[3], 'NOMKSTREAM', '*',
                  'event', kind, 'request_sha256', ARGV[1],
                  'key_id_sha256', ARGV[2], 'approval_sha256', approval,
                  'contract_scope', contract_scope, 'policy_sha256', policy_sha,
                  'policy_revision', policy_revision) then return -1 end
return 1
"""
)


def security_mode(env: Mapping[str, str]) -> str:
    """Legacy compatibility is not a protected release or an approval."""
    mode = env.get(MODE_ENV, "protected-contracts")
    if mode not in ("legacy", "halted", "protected-read", "protected-contracts"):
        return "halted"
    return mode


class CloudSafetyGate:
    def __init__(self, redis_client: Any) -> None:
        self._redis = redis_client

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> CloudSafetyGate:
        try:
            url = env[REDIS_ENV]
            parts = urlsplit(url)
            if (
                parts.scheme != "rediss"
                or not parts.hostname
                or parts.port == 0
                or parts.query
                or parts.fragment
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
            ):
                raise ValueError
            import redis

            client = redis.Redis.from_url(
                url,
                ssl_cert_reqs="required",
                ssl_check_hostname=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
        except Exception:
            raise ContractError("WALMART_CLOUD_CONTROL_UNAVAILABLE") from None
        return cls(client)

    def admit(
        self,
        request_id: str,
        *,
        key_id: str,
        approval_digest: str | None = None,
        contract_scope: str | None = None,
    ) -> None:
        # Called only after signature verification and the existing operation policy.
        try:
            if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
                raise ValueError
            if not isinstance(key_id, str) or not key_id or len(key_id) > 128:
                raise ValueError
            digest = hashlib.sha256(request_id.encode("utf-8")).hexdigest()
            key_digest = hashlib.sha256(key_id.encode("utf-8")).hexdigest()
            if contract_scope is not None and (
                not isinstance(contract_scope, str)
                or not re.fullmatch(r"contract:(?:HK|CN)[0-9]{4}:[0-9a-f]{64}", contract_scope)
            ):
                raise ValueError
            keys = _KEYS
            args = [digest, key_digest]
            if approval_digest is not None:
                if not re.fullmatch(r"[0-9a-f]{64}", approval_digest):
                    raise ValueError
                keys = (*_KEYS, _CONSUMED)
                args.append(approval_digest)
            if contract_scope is not None:
                if approval_digest is None:
                    args.append("")
                args.append(contract_scope)
            result = self._redis.eval(_ADMIT, len(keys), *keys, *args)
        except Exception:
            raise ContractError("WALMART_CLOUD_CONTROL_UNAVAILABLE") from None
        if type(result) is int:
            if result == 1:
                return
            if result == 0:
                raise ContractError("WALMART_CLOUD_HALTED")
            if result == 2:
                raise ContractError("WALMART_CLOUD_QUOTA_DENIED")
            if result == 3:
                raise ContractError("WALMART_CLOUD_KEY_DENIED")
            if result == 4:
                raise ContractError("WALMART_CLOUD_APPROVAL_DENIED")
            if result == 5:
                raise ContractError("WALMART_CLOUD_CONTRACT_DENIED")
        raise ContractError("WALMART_CLOUD_CONTROL_UNAVAILABLE")
