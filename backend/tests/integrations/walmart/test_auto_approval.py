"""Independent V3 read approval. All inputs are synthetic, no live services."""

import json
from contextlib import nullcontext
from dataclasses import replace

import pytest

from app.integrations.walmart import auto_approval as auto
from app.integrations.walmart.contract_signing import READ_SEMANTIC_NON_GET_KEYS, ContractSigner
from app.integrations.walmart.contracts import canonical_json, sha256_hex
from app.integrations.walmart.owner_approval import OwnerApprovalError
from app.integrations.walmart.scf_bridge import GatewayNotDispatched, ProtectedScfBridge
from app.integrations.walmart.unified_api import reviewed_registry

STORE = "CN2601"
FN = "szzsbj-walmart-cn2601-executor"
KID = "synthetic-owner"
BILL = "sem_billing_history"
REPORT = "report_request_create"
ACTOR = {"kind": "system", "uid": "walmart-sem-sync"}
MANIFEST = "a" * 64
REF = "sem:report:" + "b" * 64
OPS = sorted(READ_SEMANTIC_NON_GET_KEYS)
BODY = {
    "rowFilters": [
        {"type": "rangeFilter", "columnName": "Date", "from": "2025-01-01", "to": "2025-01-02"}
    ]
}
QUERY = {"reportType": "SEM_PERFORMANCE", "reportVersion": "v1"}


def plan():
    return {
        "schema": 1,
        "stores": {
            STORE: {
                "manifest_sha256": MANIFEST,
                "kid": KID,
                "actors": {"system:walmart-sem-sync": OPS.copy()},
                "sem_max_days": 2,
            }
        },
    }


class Mailbox:
    def __init__(self):
        self.messages = {}
        self.queue = []
        self.grants = []

    def rpop(self, key):
        assert key == auto.QUEUE
        return self.queue.pop() if self.queue else None

    def lpush(self, key, digest):
        assert key == auto.QUEUE
        self.queue.insert(0, digest.encode())

    def ltrim(self, key, start, end):
        assert (key, start, end) == (auto.QUEUE, 0, 255)

    def set(self, key, value, *, ex, nx):
        assert 0 < ex <= 15 and nx
        if key in self.messages:
            return False
        self.messages[key] = value
        return True

    def get(self, key):
        return self.messages.get(key)

    def eval(self, code, num, *args):
        self.grants.append(args[num:])
        return 1


@pytest.fixture
def system():
    registry = reviewed_registry()
    signer = ContractSigner.generate(kid=KID, registry=registry)
    bridge = ProtectedScfBridge(None, version=3, signer=signer, function_name=FN)
    worker = auto.OwnerWorker(
        auto.load_rules(plan(), reviewed_digest=sha256_hex(plan())),
        registry,
        json.dumps({KID: signer.public_key_b64()}),
    )

    def sign(k=BILL, *, params=None, body=None, actor=ACTOR, ref="ticket", store=STORE):
        req = registry.prepare(
            k,
            params=params or {},
            body=None if k == "item_retire" else (body or {}),
            allow_writes=True,
        )
        return bridge._signed_event(store_code=store, request=req, actor=actor, approval_ref=ref)

    return worker, sign, Mailbox(), signer


def submit(worker, client, event):
    digest = sha256_hex(event)
    client.messages[auto.PREFIX + "request:" + digest] = canonical_json(event)
    client.queue.append(digest.encode())
    return worker.step(client)


@pytest.mark.parametrize("key", OPS)
def test_reviewed_queries_grant_only_exact_event(system, key):
    worker, sign, client, _ = system
    data = {
        "assortment_recommendations": dict(body={"recommendationType": "ITEM"}),
        "assortment_categorization_counts": dict(body={"categorizationType": "BRAND"}),
        "sem_items_eligibility": dict(body={"filters": [{"field": "sku", "values": ["example"]}]}),
        "items_spec": dict(body={"feedType": "TEST", "version": "1"}),
        "sem_item_level_summary": dict(params={"campaignId": "123"}),
        "review_accelerator_items": dict(
            params={"scrollId": "*"},
            body={"filter": {"itemStatus": "ELIGIBLE", "dateRange": "7DAYS"}},
        ),
        BILL: dict(body={"page": {"offset": 0, "limit": 200}}),
        REPORT: dict(params=QUERY, body=BODY, ref=REF),
    }
    event = sign(key, **data.get(key, {}))
    assert submit(worker, client, event) == "approved"
    digest = sha256_hex(event)
    (grant,) = client.grants
    assert grant[0] == digest and grant[-1] == MANIFEST
    assert grant[-2].startswith("contract:" + STORE + ":")
    assert json.loads(client.messages[auto.PREFIX + "reply:" + digest]) == {
        "approval_sha256": digest,
        "expires_at": event["auth"]["expires_at"],
    }


@pytest.mark.parametrize(
    "change",
    [
        {"sem_max_days": True},
        {"sem_max_days": 0},
        {"manifest_sha256": "invalid"},
        {"actors": {"system:*": [BILL]}},
        {"actors": {"system:worker": ["item_retire"]}},
        {"actors": {"system:worker": ["wfs_inbound_preview"]}},
        {"actors": {"system:worker": ["unknown"]}},
        {"actors": {"system:worker": ["report_request_create"]}},
        {"allow_writes": True},
        {"actors": {"system:worker": [BILL, BILL]}},
    ],
)
def test_no_wildcard_write_or_ambiguous_config(change):
    doc = plan()
    doc["stores"][STORE].update(change)
    with pytest.raises(OwnerApprovalError):
        auto.load_rules(doc, reviewed_digest=sha256_hex(doc))


def test_independent_review_required():
    with pytest.raises(OwnerApprovalError):
        auto.load_rules(plan(), reviewed_digest="b" * 64)


def test_signed_wrong_actor_or_write_and_forgery_rejected(system):
    worker, sign, client, _ = system
    valid = sign()
    for e in [
        sign(actor={"kind": "user", "uid": "walmart-sem-sync"}),
        sign(actor={"kind": "system", "uid": "another"}),
        sign(store="HK2614"),
        sign("item_retire", params={"sku": "SYNTHETIC"}, body=None),
        dict(valid, method="PUT"),
        dict(valid, body={"page": {"offset": 1, "limit": 2}}),
        dict(valid, auth={**valid["auth"], "sig": "AAAA"}),
        dict(valid, contract={**valid["contract"], "wire": {}}),
        dict(valid, approval_ref=None),
        dict(valid, function_name="synthetic-executor"),
        dict(valid, version=2),
        dict(valid, risk="write"),
    ]:
        assert submit(worker, client, e) == "denied"
    assert not client.grants


def test_no_operation_or_kid_escalation(system):
    worker, sign, client, _ = system
    for rule in [
        replace(worker.rules[STORE], kid="another-key"),
        replace(worker.rules[STORE], actors={"system:walmart-sem-sync": frozenset()}),
    ]:
        assert submit(replace(worker, rules={STORE: rule}), client, sign()) == "denied"
    assert not client.grants


def test_all_write_operations_stay_manual(system):
    worker, sign, client, _ = system
    calls = []
    relay = auto.ReadRelay(frozenset({STORE}), lambda: pytest.fail("relay used"), calls.append)
    writes = [k for k in worker.registry.keys() if worker.registry.get(k).is_write]
    assert len(writes) == 102
    for key in writes:
        e = sign()
        e.update(
            contract=worker.registry.contract_for(key),
            method=worker.registry.get(key).method,
            risk="write",
        )
        relay(e)
        assert submit(worker, client, e) == "denied"
    assert len(calls) == len(writes) and not client.grants


@pytest.mark.parametrize(
    "body,params,ref",
    [
        ({}, QUERY, REF),
        (BODY, dict(QUERY, reportType="ITEM"), REF),
        (BODY, QUERY, "unrelated"),
        ({"rowFilters": [dict(BODY["rowFilters"][0], to="2025-01-03")]}, QUERY, REF),
        ({"rowFilters": [dict(BODY["rowFilters"][0], to="2024-12-31")]}, QUERY, REF),
        (
            {
                "rowFilters": [
                    dict(BODY["rowFilters"][0], to="2099-01-02", **{"from": "2099-01-01"})
                ]
            },
            QUERY,
            REF,
        ),
        (dict(BODY, dataStartTime="2025-01-01T00:00:00Z"), QUERY, REF),
    ],
)
def test_report_limits_enforced_even_for_signed_request(system, body, params, ref):
    worker, sign, client, _ = system
    assert submit(worker, client, sign(REPORT, body=body, params=params, ref=ref)) == "denied"
    assert not client.grants


def test_relay_and_no_fallback(system, monkeypatch):
    worker, sign, client, signer = system
    manual = []
    relay = auto.ReadRelay(frozenset({STORE}), lambda: nullcontext(client), manual.append)
    old_get = client.get

    def on_get(key):
        if key.startswith(auto.PREFIX + "reply:"):
            worker.step(client)
        return old_get(key)

    monkeypatch.setattr(client, "get", on_get)
    event = sign()
    assert relay(event) == sha256_hex(event)
    with pytest.raises(OwnerApprovalError):
        relay(event)
    calls = []

    class NeverInvoke:
        def invoke(self, e):
            calls.append(e)

    bridge = ProtectedScfBridge(
        NeverInvoke(), version=3, signer=signer, function_name=FN, owner_approval=relay
    )
    with pytest.raises(GatewayNotDispatched, match=auto.DENIED):
        bridge.execute(
            store_code=STORE,
            request=worker.registry.prepare(BILL, body={}),
            actor={"kind": "system", "uid": "other"},
            approval_ref="t",
        )
    assert not calls and not manual
    relay(sign(store="HK2614"))
    assert len(manual) == 1


def test_stale_worker_and_corrupt_reply_fail_closed(system, monkeypatch):
    worker, sign, client, _ = system
    relay = auto.ReadRelay(frozenset({STORE}), lambda: nullcontext(client), lambda e: pytest.fail())
    for invalid in [b"denied", b"{}", b"other"]:
        event = sign()
        client.messages[auto.PREFIX + "reply:" + sha256_hex(event)] = invalid
        with pytest.raises(OwnerApprovalError, match=auto.DENIED):
            relay(event)
    ticks = iter([0, 11])
    monkeypatch.setattr(auto.time, "monotonic", lambda: next(ticks))
    with pytest.raises(OwnerApprovalError, match=auto.DENIED):
        relay(sign())
    assert not client.grants


def test_worker_survives_invalid_and_expired_mail(system):
    worker, sign, client, _ = system
    assert worker.step(client) == "idle"
    client.queue.extend([b"a" * 64, b"malformed"])
    assert worker.step(client) == "denied"
    assert worker.step(client) == "expired"
    for payload in [
        b"invalid",
        b"null",
        b'{"a":1,"a":2}',
        b"a" * (auto.MAX_BYTES + 1),
        canonical_json(sign()),
    ]:
        client.queue.append(b"a" * 64)
        client.messages[auto.PREFIX + "request:" + "a" * 64] = payload
        assert worker.step(client) == "denied"
    assert not client.grants


def test_relay_configuration_is_explicit_and_tls_only():
    kwargs = {"manual": str, "stores": frozenset({STORE}), "shared": True}
    assert auto.route_approval({}, **kwargs) is str
    env = {auto.STORES_ENV: STORE, auto.RELAY_ENV: "rediss://relay:fixture@localhost:6382/0"}
    assert isinstance(auto.route_approval(env, **kwargs), auto.ReadRelay)
    for bad in (
        {auto.STORES_ENV: STORE},
        {auto.RELAY_ENV: env[auto.RELAY_ENV]},
        dict(env, **{auto.STORES_ENV: "HK2614"}),
        dict(env, **{auto.STORES_ENV: "*"}),
        dict(env, **{auto.RELAY_ENV: "redis://localhost:1234"}),
        dict(env, **{auto.RELAY_ENV: "rediss://localhost:1234"}),
        dict(env, **{auto.RELAY_ENV: "rediss://%64efault:test@localhost:1234"}),
        dict(env, **{auto.RELAY_ENV: env[auto.RELAY_ENV] + "?ssl_cert_reqs=none"}),
    ):
        with pytest.raises(OwnerApprovalError):
            auto.route_approval(bad, **kwargs)
    for change in [{"manual": None}, {"shared": False}]:
        with pytest.raises(OwnerApprovalError):
            auto.route_approval(env, **(kwargs | change))


def delegated_worker(worker):
    plan2 = {
        "schema": 2,
        "stores": {STORE: {"manifest_sha256": MANIFEST, "kid": KID, "mode": "all-authorized-v3"}},
    }
    return replace(worker, rules=auto.load_rules(plan2, reviewed_digest=sha256_hex(plan2)))


def test_delegation_requires_exact_signed_store_and_contract(system):
    worker, sign, client, _ = system
    owner = delegated_worker(worker)
    finance = {"kind": "system", "uid": "walmart-finance-recon"}
    events = [
        sign(BILL, actor=finance),
        sign(REPORT, params={"reportType": "SETTLEMENT", "reportVersion": "v1"}, actor=finance),
        sign(
            "review_accelerator_items",
            params={"scrollId": "*"},
            body={"filter": {"itemStatus": "ELIGIBLE", "dateRange": "7DAYS"}},
            actor=finance,
        ),
        sign("item_retire", params={"sku": "SYNTHETIC"}, actor={"kind": "user", "uid": "42"}),
    ]
    for event in events:
        assert submit(owner, client, event) == "approved"
        assert client.grants[-1][-2:] == (MANIFEST, "auto_authorized_approval_intent")
    for bad in [
        dict(events[-1], actor=finance),
        dict(events[-1], store_code="HK2614"),
        dict(events[-1], path="/changed"),
        dict(events[1], approval_ref=None),
        dict(events[0], risk="write"),
    ]:
        assert submit(owner, client, bad) == "denied"
    assert len(client.grants) == 4


def test_delegated_relay_configuration(monkeypatch):
    monkeypatch.setattr(
        auto, "mailbox_client", lambda url: type("Stub", (), {"close": lambda self: None})()
    )
    stores = frozenset({STORE, "HK2614"})
    relay = auto.route_approval(
        {
            auto.STORES_ENV: STORE,
            "SZZSBJ_WALMART_GATEWAY_AUTHORIZATION": "all-authorized-v3",
            auto.RELAY_ENV: "test",
        },
        shared=True,
        stores=stores,
        manual=lambda e: pytest.fail("manual"),
    )
    assert relay.delegated and relay.stores == frozenset({STORE})
