"""Owner-only, add-only enrollment. No signing key or seller credentials here."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter

from sqlalchemy import text

from app.integrations.walmart.auto_approval import OwnerRules, load_rules
from app.integrations.walmart.cloud_safety import _CONSUMED, _KEYS, _RATE_PREFIX
from app.integrations.walmart.contracts import canonical_json, sha256_hex
from app.integrations.walmart.owner_approval import _prepare_publication, build_policy_manifest
from app.integrations.walmart.planner import valid_store
from app.integrations.walmart.policy_sync import (
    _COMMIT,
    _marker,
    _read,
    _require,
    _scopes,
    _snapshot,
    _validate_catalog,
)


def discover(session, account: str) -> dict[str, str]:
    rows = list(
        session.execute(
            text("""
        SELECT store_id, split_part(store_name, '-', 1) AS code
        FROM dim_lingxing_stores WHERE source_account_ref=:account
        AND platform_code='walmart' AND is_sync IS TRUE AND store_name LIKE '%-%'
    """),
            {"account": account},
        )
    )
    ids = Counter(row.store_id for row in rows)
    codes = Counter(row.code for row in rows)
    return {
        row.store_id: row.code
        for row in rows
        if valid_store(row.code)
        and re.fullmatch("[0-9]{1,32}", row.store_id)
        and ids[row.store_id] == codes[row.code] == 1
    }


def candidate(state, identity, grant, registry, release, kid):
    store_id, code = identity
    _require(
        isinstance(state.get("source_account_ref"), str) and state["source_account_ref"].strip()
    )
    _require(valid_store(code) and re.fullmatch("[0-9]{1,32}", store_id))
    _require(code not in state["active"] and len(state["active"]) < 200)
    mapping = {**state["mapping"]}
    _require(mapping.get(store_id, code) == code)
    mapping[store_id] = code
    _require(len(set(mapping.values())) == len(mapping))
    _validate_catalog(registry)
    # Independently reviewed *direct seller* client IDs. Never derive these
    # from the secrets being tested. A collision with an existing store blocks.
    pins = dict(state.get("seller_clients", {}))
    _require(set(pins) == set(state["active"]))
    pins[code] = grant.get("seller_client_sha256")
    _require(
        all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in pins.values())
        and len(set(pins.values())) == len(pins)
    )
    manifest = build_policy_manifest(
        registry,
        store=code,
        release=release,
        revision=1,
        previous_sha256="",
        operation_keys=list(registry.keys()),
    )
    digest = sha256_hex(manifest)
    rule = {"kid": kid, "mode": "all-authorized-v3", "manifest_sha256": digest}
    OwnerRules.delegated_store(rule)
    _require(
        grant["store_id"] == store_id
        and grant["store"] == code
        and grant.get("source_account_ref") == state["source_account_ref"]
        and grant["rule"] == rule
        and grant["function"] == f"szzsbj-walmart-{code.lower()}-executor"
        and grant["alias"] == "protected-shared"
        and re.fullmatch("[1-9][0-9]*", grant["version"])
        and type(grant["expires"]) is int
        and time.time() < grant["expires"] <= time.time() + 86400
    )
    _require(
        all(re.fullmatch("[a-f0-9]{64}", grant[k]) for k in ("gate", "replay", "files"))
        and len({grant["gate"], grant["replay"], grant["files"]}) == 3
    )
    ads = dict(state.get("advertisers", {}))
    if adv := grant.get("advertiser"):
        from app.modules.ads_billing.schemas import _BASE

        _require(code not in _BASE and adv not in _BASE.values())
        _require(re.fullmatch("[0-9]{1,32}", adv) and adv not in ads.values() and code not in ads)
        ads[code] = adv
    rules = {"schema": 2, "stores": {**state["rules"]["stores"], code: rule}}
    _require(set(rules["stores"]) == set(state["active"]) | {code})
    _, encoded = _prepare_publication(
        registry, manifest, reviewed_digest=digest, expected_release=release
    )
    return dict(
        source_account_ref=state["source_account_ref"],
        mapping=mapping,
        active=sorted(rules["stores"]),
        rules=rules,
        advertisers=ads,
        seller_clients=pins,
    ), encoded


def acl_rules(store, grant):
    _require(valid_store(store))
    control, last, audit = _KEYS
    rate = _RATE_PREFIX + store
    base = "wmt-" + store.lower()
    return {
        base + "-gate": [
            "+ping",
            "+eval",
            "+time",
            "~" + control,
            "~" + last,
            "~" + audit,
            "~" + _CONSUMED,
            "~" + rate,
            f"(+hget +hset +pttl ~{rate})",
            f"(+hmget +hget +pttl ~{control})",
            f"(+get +set +pttl ~{last})",
            f"(+xadd +pttl ~{audit})",
            f"(+hexists +hsetnx +pttl ~{_CONSUMED})",
        ],
        base + "-replay": ["+ping", "+set", f"~szzsbj:walmart:replay:{store}:*"],
    }


def matches_permissions(current, permissions):
    if current["categories"] != ["-@all"] or current["channels"]:
        return False
    root = {item for item in permissions if not item.startswith("(")}
    selectors = {frozenset(item[1:-1].split()) for item in permissions if item.startswith("(")}
    actual = set()
    for row in current["selectors"]:
        selector = dict(zip(row[::2], row[1::2], strict=True))
        if selector["channels"] or not selector["commands"].startswith("-@all "):
            return False
        actual.add(frozenset(selector["commands"].split()[1:] + selector["keys"].split()))
    return actual == selectors and set(current["commands"] + current["keys"]) == root


def provision_acl(db, store, grant):
    """Only create absent identities. Never reset a pre-existing user."""
    expected = acl_rules(store, grant)
    for other in db.acl_users():
        if other not in expected:
            record = db.acl_getuser(other)
            _require(
                record
                and not set(record["passwords"]) & {grant["gate"], grant["replay"], grant["files"]}
            )
    for user, permissions in expected.items():
        password_hash = grant[user.rsplit("-", 1)[1]]
        _require(re.fullmatch("[0-9a-f]{64}", password_hash))
        # The enrollment supervisor serializes ACL provisioning under the owner lock.
        # An existing identity must match the owner-issued fingerprint on retries.
        current = db.acl_getuser(user)
        if current is None:
            db.execute_command("ACL", "SETUSER", user, "on", "#" + password_hash, *permissions)
            current = db.acl_getuser(user)
        _require(
            current is not None
            and current["passwords"] == [password_hash]
            and "on" in current["flags"]
            and "nopass" not in current["flags"]
            and matches_permissions(current, permissions)
        )
    _require(
        db.execute_command(
            "ACL",
            "DRYRUN",
            "wmt-" + store.lower() + "-gate",
            "HSET",
            _RATE_PREFIX + store,
            "field",
            "1",
        )
        == b"OK"
    )


def rules_for(state):
    raw = state["rules"]
    _require(raw["schema"] == 2 and sorted(raw["stores"]) == sorted(state["active"]))
    return load_rules(raw, reviewed_digest=sha256_hex(raw))


def preflight(db, state, registry, release, code):
    rules = rules_for(state)
    _, _, policies, _, previous = _read(db, rules, rates=True)
    _require(
        previous == release
        and code not in rules
        and all(policies[k]["scopes"] == _scopes(registry, k) for k in rules)
    )


def prepare(db, state, registry, release, code, encoded, pin, kid, files_owner):
    """Stage a single inventory-only grant. Never activate a new signing key."""
    preflight(db, state, registry, release, code)
    policy = _snapshot(encoded.encode(), code)
    scope = next(iter(_inventory_scope(registry, code)))
    policy["scopes"] = {scope: 1}
    policy["probe_kid"] = kid
    policy["probe_files_owner"] = files_owner
    staged = canonical_json(policy)
    rate = _RATE_PREFIX + code
    control = _KEYS[0]
    with db.pipeline() as pipe:
        pipe.watch(rate, control)
        _require(re.fullmatch("[0-9a-f]{64}", pin) and pin not in state["seller_clients"].values())
        field = "seller-client:" + code
        _require(pipe.hget(control, field) in (None, pin.encode()))
        current = pipe.hget(control, "policy:" + code)
        _require(current in (None, staged))
        if pipe.exists(rate):
            _require(pipe.pttl(rate) == -1 and pipe.hget(rate, "store") == code.encode())
        pipe.multi()
        pipe.hsetnx(control, field, pin)
        pipe.hsetnx(rate, "store", code)
        pipe.hsetnx(control, "policy:" + code, staged)
        pipe.execute_command("HPEXPIRE", control, 120000, "FIELDS", 1, "policy:" + code)
        pipe.execute()
    return staged


def _inventory_scope(registry, code):
    from app.integrations.walmart.cloud_safety import shared_contract_scope

    return {shared_contract_scope(code, registry.contract_for("wfs_inventory"))}


def activate(db, state, target, registry, release, code, staged, encoded):
    """CAS all policy bytes, including the previous marker. No existing policy writes."""
    old = rules_for(state)
    rules = rules_for(target)
    _require(rules == {**old, code: rules[code]} and code not in old)
    args, values, policies, _, previous = _read(db, old, rates=True)
    _require(previous == release)
    new = _snapshot(encoded.encode(), code)
    _require(
        new["manifest_sha256"] == rules[code].manifest and new["scopes"] == _scopes(registry, code)
    )
    policies[code] = new
    pins = sha256_hex({s: [r.kid, r.manifest] for s, r in rules.items()})
    marker = _marker(pins, release, policies)
    *keys, field, identity = args
    identity = json.loads(identity)
    identity.append(
        {
            "store": code,
            "key": "key:" + hashlib.sha256(rules[code].kid.encode()).hexdigest(),
            "seller_pin": target["seller_clients"][code],
        }
    )
    keys[0] += 1
    changes = canonical_json([{"store": code, "snapshot": encoded, "seal_enrollment": True}])
    summary = canonical_json({"enroll": code, "release": release, "anchor": pins})
    result = db.eval(
        _COMMIT,
        *keys,
        _RATE_PREFIX + code,
        field,
        canonical_json(identity),
        marker,
        changes,
        summary,
        *values,
        staged,
    )
    _require(result == 1)
