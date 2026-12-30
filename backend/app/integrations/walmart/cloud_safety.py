"""Independent cloud admission boundary for previously authorized operations.

No request can create/reset control state, expand an allowlist or grant a write.
The cloud owner must independently control the shared state and audit retention.
"""

from __future__ import annotations

import hashlib
import json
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
_RATE_PREFIX = "{walmart-cloud-safety}:rates:v1:"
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


# Shared V3: an owner-provisioned hash per store, one field per reviewed
# provider group. Select all buckets before charging any or consuming approval.
# Legacy admission retains its original global interval and keys.
_ADMIT = (
    _POLICY_LOOKUP
    + """
local enabled = redis.call('HGET', KEYS[1], 'enabled')
if enabled == '0' then return 0 end
if enabled ~= '1' then return -1 end
for i = 1, #KEYS do
    if redis.call('PTTL', KEYS[i]) ~= -1 then return -1 end
end
if redis.call('HGET', KEYS[1], 'key:' .. ARGV[2]) ~= '1' then return 3 end
local contract_scope = ARGV[4] or ''
local policy_sha = ''
local policy_revision = ''
if contract_scope ~= '' then
    local policy = lookup_policy(KEYS[1], contract_scope)
    if not policy or (policy.probe_kid and #KEYS ~= 4) then return 5 end
    policy_sha = policy.manifest_sha256
    policy_revision = tostring(policy.revision)
end
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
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
local changes = {}
if contract_scope ~= '' then
    local store = string.sub(contract_scope, 10, 15)
    if redis.call('HGET', KEYS[2], 'store') ~= store then return -1 end
    local rules = cjson.decode(ARGV[5])
    if #rules < 1 or #rules > 32 then return -1 end
    for _, rule in ipairs(rules) do
        local field = 'group:' .. rule[1]
        local cap, window = rule[2], rule[3]
        local tokens = cap
        local raw = redis.call('HGET', KEYS[2], field)
        if raw then
            local old = cjson.decode(raw)
            local balance, last, previous, period = unpack(old)
            if #old ~= 4 or previous < 1 or previous > 1000000 or period < 1000
                or period > 86400000 or last < 0 or last > now or balance < 0
                or balance > previous or last%1 ~= 0 or previous%1 ~= 0
                or period%1 ~= 0 then return -1 end
            -- Match the main limiter during a rolling policy change.
            -- Only an idle bucket can pick up a looser limit.
            if now-last < 2*period then
                cap = math.min(cap,previous)
                window = math.max(window,period)
                tokens = math.min(cap, balance + (now-last)*cap/window)
            end
        end
        if tokens < 1 then return 2 end
        changes[#changes+1] = field
        changes[#changes+1] = cjson.encode({tokens-1,now,cap,window})
    end
else
    local interval = tonumber(redis.call('HGET', KEYS[1], 'min_interval_ms'))
    local last = tonumber(redis.call('GET', KEYS[2]))
    if not interval or interval % 1 ~= 0 or interval < 1 or interval > 86400000
        or not last or last < 0 or last % 1 ~= 0 or now < last then return -1 end
    if now - last < interval then return 2 end
end
if #KEYS == 4 then
    if redis.call('HSETNX', KEYS[4], approval, now) ~= 1 then return 4 end
end
if #changes > 0 then
    if #KEYS == 4 then
        -- Only a consumed approval on this exact policy can attest the new SCF path.
        changes[#changes+1] = 'last_approved'
        changes[#changes+1] = cjson.encode({now,policy_sha,contract_scope})
    end
    redis.call('HSET', KEYS[2], unpack(changes))
elseif not redis.call('SET', KEYS[2], now, 'XX') then return -1 end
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
    if mode not in ("halted", "protected-contracts"):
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

    def seller_pin(self, store: str) -> bytes | None:
        return self._redis.hget(_KEYS[0], "seller-client:" + store)

    def admit(
        self,
        request_id: str,
        *,
        key_id: str,
        approval_digest: str | None = None,
        contract_scope: str | None = None,
        rate_rules: list[dict[str, Any]] | None = None,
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
            if (contract_scope is None) != (rate_rules is None):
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
                if not rate_rules or len(rate_rules) > 32:
                    raise ValueError
                groups = set()
                charges = []
                for rule in rate_rules:
                    group, limit, window = rule["group"], rule["limit"], rule["window_ms"]
                    if (
                        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}", group)
                        or group in groups
                        or type(limit) is not int
                        or not 1 <= limit <= 1_000_000
                        or type(window) is not int
                        or not 1_000 <= window <= 86_400_000
                    ):
                        raise ValueError
                    groups.add(group)
                    charges.append((group, limit, window))
                keys = (keys[0], _RATE_PREFIX + contract_scope.split(":")[1], *keys[2:])
                args.extend([contract_scope, json.dumps(charges, separators=(",", ":"))])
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
