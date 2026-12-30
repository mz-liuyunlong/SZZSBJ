"""Shared V3 only. An unprivileged mailbox client and an independent owner worker.

A mailbox reply is not an authorization. Only the owner can issue a grant,
and SCF consumes that grant against the current store policy and signed event.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

from app.integrations.walmart.cloud_safety import REDIS_ENV, CloudSafetyGate
from app.integrations.walmart.contract_signing import READ_SEMANTIC_NON_GET_KEYS
from app.integrations.walmart.contracts import ContractRegistry, canonical_json, sha256_hex
from app.integrations.walmart.owner_approval import OwnerApprovalError, _grant_exact_event
from app.integrations.walmart.public_wire import INLINE_EVENT_MAX

STORES_ENV = "SZZSBJ_WALMART_AUTO_APPROVAL_STORES"
RELAY_ENV = "SZZSBJ_WALMART_APPROVAL_RELAY_REDIS_URL"
PREFIX = "{walmart-read-approval}:"
QUEUE = PREFIX + "queue"
MAX_BYTES = 65536
INVALID = "WALMART_APPROVAL_CONFIG_INVALID"
DENIED = "WALMART_CLOUD_APPROVAL_DENIED"
_REPORT = "report_request_create"
_DIGEST = re.compile(r"[a-f0-9]{64}")
_STORE = re.compile(r"(?:HK|CN)[0-9]{4}")
_ACTOR = re.compile(r"(?:user|system):[A-Za-z0-9_.:-]{1,128}")


def _require(value: object) -> None:
    if not value:
        raise OwnerApprovalError(INVALID)


def _is_read_post(event: Mapping[str, Any]) -> bool:
    contract = event.get("contract")
    return (
        isinstance(contract, dict)
        and event.get("version") == 3
        and event.get("method") == contract.get("method") == "POST"
        and event.get("risk") == "read"
        and contract.get("wire") is None
        and contract.get("key") in READ_SEMANTIC_NON_GET_KEYS
    )


def mailbox_client(url: str) -> Any:
    # Use the same mandatory TLS/hostname checks as cloud admission. Never
    # substitute the control connection for a missing main-side relay identity.
    try:
        parts = urlsplit(url)
        _require(parts.username and unquote(parts.username) != "default" and parts.password)
        return CloudSafetyGate.from_env({REDIS_ENV: url})._redis
    except Exception:
        raise OwnerApprovalError(INVALID) from None


@dataclass(frozen=True)
class ReadRelay:
    stores: frozenset[str]
    connect: Callable[[], Any]
    manual: Callable[[Mapping[str, Any]], str]

    delegated: bool = False

    def __call__(self, event: Mapping[str, Any]) -> str:
        if event.get("store_code") not in self.stores or not (
            self.delegated or _is_read_post(event)
        ):
            return self.manual(event)
        try:
            payload = canonical_json(dict(event))
            digest = sha256_hex(dict(event))
            expires = event["auth"]["expires_at"]
            limit = INLINE_EVENT_MAX if self.delegated else MAX_BYTES
            if len(payload) > limit or type(expires) is not int or expires <= time.time() + 5:
                raise ValueError
            deadline = time.monotonic() + min(10.0, expires - time.time() - 5)
            with self.connect() as client:
                # Queue digests only. The signed payload is short-lived even
                # during a worker outage. Never retry a provider operation here.
                if not client.set(PREFIX + "request:" + digest, payload, nx=True, ex=15):
                    raise ValueError
                client.lpush(QUEUE, digest)
                client.ltrim(QUEUE, 0, 255)
                while time.monotonic() < deadline:
                    reply = client.get(PREFIX + "reply:" + digest)
                    if reply is not None:
                        expected = canonical_json(
                            {"approval_sha256": digest, "expires_at": expires}
                        )
                        if (
                            reply != expected
                            or time.time() >= expires - 5
                            or time.monotonic() >= deadline
                        ):
                            raise ValueError
                        return digest
                    time.sleep(0.1)
        except Exception:
            raise OwnerApprovalError(DENIED) from None
        raise OwnerApprovalError(DENIED)


def route_approval(
    env: Mapping[str, str],
    *,
    shared: bool,
    stores: frozenset[str],
    manual: Callable[[Mapping[str, Any]], str] | None,
) -> Callable[[Mapping[str, Any]], str] | None:
    if (
        STORES_ENV not in env
        and RELAY_ENV not in env
        and "SZZSBJ_WALMART_GATEWAY_AUTHORIZATION" not in env
    ):
        return manual
    mode = env.get("SZZSBJ_WALMART_GATEWAY_AUTHORIZATION", "reviewed-read-v3")
    if mode not in {"reviewed-read-v3", "all-authorized-v3"}:
        raise OwnerApprovalError(INVALID)
    delegated = mode == "all-authorized-v3"
    selected = env.get(STORES_ENV, "").split(",")
    if (
        not shared
        or manual is None
        or len(set(selected)) != len(selected)
        or not set(selected) <= stores
    ):
        raise OwnerApprovalError(INVALID)
    url = env.get(RELAY_ENV, "")
    mailbox_client(url).close()
    return ReadRelay(frozenset(selected), lambda: mailbox_client(url), manual, delegated)


def _check_report(event: Mapping[str, Any], max_days: int) -> None:
    # Report creation is a provider job. Never approve an unbounded/default
    # range, arbitrary report type, or a user-supplied generic create request.
    _require(event["params"] == {"reportType": "SEM_PERFORMANCE", "reportVersion": "v1"})
    _require(event["actor"] == {"kind": "system", "uid": "walmart-sem-sync"})
    _require(re.fullmatch(r"sem:report:[a-f0-9]{64}", event["approval_ref"]))
    body = event["body"]
    (item,) = body["rowFilters"]
    start = date.fromisoformat(item["from"])
    end = date.fromisoformat(item["to"])
    _require(
        body
        == {
            "rowFilters": [
                {
                    "type": "rangeFilter",
                    "columnName": "Date",
                    "from": start.isoformat(),
                    "to": end.isoformat(),
                }
            ]
        }
    )
    _require(
        0 <= (end - start).days < max_days
        and end <= datetime.now(ZoneInfo("America/Los_Angeles")).date()
    )


@dataclass(frozen=True)
class OwnerRules:
    """Loaded only from a private, independently reviewed artifact on the owner host."""

    manifest: str
    kid: str
    actors: dict[str, frozenset[str]]
    sem_max_days: int
    delegated: bool = False

    @classmethod
    def delegated_store(cls, raw: Any) -> OwnerRules:
        _require(isinstance(raw, dict) and set(raw) == {"manifest_sha256", "kid", "mode"})
        _require(raw["mode"] == "all-authorized-v3")
        _require(_DIGEST.fullmatch(raw["manifest_sha256"]))
        _require(re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", raw["kid"]))
        return cls(raw["manifest_sha256"], raw["kid"], {}, 0, True)

    @classmethod
    def load(cls, raw: Any) -> OwnerRules:
        _require(
            isinstance(raw, dict)
            and set(raw) == {"manifest_sha256", "kid", "actors", "sem_max_days"}
        )
        _require(_DIGEST.fullmatch(raw["manifest_sha256"]))
        _require(re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", raw["kid"]))
        days = raw["sem_max_days"]
        _require(type(days) is int and 0 <= days <= 366)
        actors = raw["actors"]
        _require(isinstance(actors, dict) and actors)
        allowed = {}
        for principal, ops in actors.items():
            _require(_ACTOR.fullmatch(principal))
            _require(isinstance(ops, list) and ops and len(set(ops)) == len(ops))
            _require(set(ops) <= READ_SEMANTIC_NON_GET_KEYS)
            if _REPORT in ops:
                _require(principal == "system:walmart-sem-sync" and days > 0)
            allowed[principal] = frozenset(ops)
        return cls(raw["manifest_sha256"], raw["kid"], allowed, days)


def load_rules(raw: Any, *, reviewed_digest: str) -> dict[str, OwnerRules]:
    try:
        _require(isinstance(raw, dict) and set(raw) == {"schema", "stores"})
        _require(
            type(raw["schema"]) is int
            and raw["schema"] in (1, 2)
            and sha256_hex(raw) == reviewed_digest
        )
        stores = raw["stores"]
        _require(isinstance(stores, dict) and stores and all(_STORE.fullmatch(k) for k in stores))
        loader = OwnerRules.delegated_store if raw["schema"] == 2 else OwnerRules.load
        return {k: loader(v) for k, v in stores.items()}
    except Exception:
        raise OwnerApprovalError(INVALID) from None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


@dataclass(frozen=True)
class OwnerWorker:
    rules: Mapping[str, OwnerRules]
    registry: ContractRegistry
    public_keys_json: str
    allow_enrollment: bool = False

    def _approve(self, client: Any, raw: bytes, digest: str) -> bytes:
        if not isinstance(raw, bytes) or len(raw) > INLINE_EVENT_MAX:
            raise ValueError
        event = json.loads(raw, object_pairs_hook=_unique)
        _require(sha256_hex(event) == digest)
        store = event["store_code"]
        actor = event["actor"]
        key = event["contract"]["key"]
        probe = actor == {"kind": "system", "uid": "enrollment"} and key == "wfs_inventory"
        if probe:
            from app.integrations.walmart.cloud_safety import _KEYS, shared_contract_scope

            _require(self.allow_enrollment and store not in self.rules and _STORE.fullmatch(store))
            staged = json.loads(client.hget(_KEYS[0], "policy:" + store))
            scope = shared_contract_scope(store, self.registry.contract_for(key))
            _require(staged["store"] == store and staged["scopes"] == {scope: 1})
            rule = OwnerRules.delegated_store(
                {
                    "manifest_sha256": staged["manifest_sha256"],
                    "kid": staged["probe_kid"],
                    "mode": "all-authorized-v3",
                }
            )
        else:
            rule = self.rules[store]
        _require(event["auth"]["kid"] == rule.kid)
        if rule.delegated:
            # Only the gateway signer identified by this independently pinned
            # key may attest authorization. The grant still verifies the full event.
            _require(_ACTOR.fullmatch(actor["kind"] + ":" + actor["uid"]))
        else:
            _require(len(raw) <= MAX_BYTES and _is_read_post(event))
            _require(key in rule.actors[actor["kind"] + ":" + actor["uid"]])
            if key == _REPORT:
                _check_report(event, rule.sem_max_days)
        receipt = _grant_exact_event(
            client,
            event,
            reviewed_digest=digest,
            public_keys_json=self.public_keys_json,
            store=store,
            function=f"szzsbj-walmart-{store.lower()}-executor",
            operation_key=key,
            shared_policy=True,
            trusted_registry=self.registry,
            automatic_manifest=rule.manifest,
            delegated=rule.delegated,
            inventory_probe=probe,
            probe_files_owner=staged["probe_files_owner"] if probe else None,
        )
        return canonical_json(receipt)

    def step(self, client: Any) -> str:
        """Drain one notification. Invalid input never yields a positive receipt."""
        value = client.rpop(QUEUE)
        if value is None:
            return "idle"
        if not isinstance(value, bytes) or not re.fullmatch(rb"[a-f0-9]{64}", value):
            return "denied"
        digest = value.decode("ascii")
        raw = client.get(PREFIX + "request:" + digest)
        if raw is None:
            return "expired"
        try:
            receipt = self._approve(client, raw, digest)
        except Exception:
            receipt = b"denied"
        client.set(PREFIX + "reply:" + digest, receipt, nx=True, ex=15)
        return "denied" if receipt == b"denied" else "approved"
