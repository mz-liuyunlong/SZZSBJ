import hashlib
import json
import os
import time

import pytest
import redis
import sqlalchemy as sa

from app.integrations.walmart import enrollment as e
from app.integrations.walmart.cloud_safety import _KEYS, _RATE_PREFIX
from app.integrations.walmart.contracts import sha256_hex
from app.integrations.walmart.policy_sync import _marker, deployed_rules
from app.integrations.walmart.unified_api import reviewed_registry

release = "f" * 40
kid = "test-key"


def grant(reg, code, number):
    digest = sha256_hex(
        e.build_policy_manifest(
            reg,
            store=code,
            release=release,
            revision=1,
            previous_sha256="",
            operation_keys=list(reg.keys()),
        )
    )
    return dict(
        store_id=number,
        store=code,
        function=f"szzsbj-walmart-{code.lower()}-executor",
        alias="protected-shared",
        version="2",
        expires=int(time.time()) + 600,
        rule=dict(kid=kid, mode="all-authorized-v3", manifest_sha256=digest),
        gate=hashlib.sha256(("test-gate" + code).encode()).hexdigest(),
        replay=hashlib.sha256(("replay" + code).encode()).hexdigest(),
    )


@pytest.mark.skipif(
    os.getenv("WALMART_ENROLLMENT_TESTS") != "1",
    reason="requires dedicated empty Redis & PostgreSQL",
)
def test_real_store_activation(monkeypatch, tmp_path):
    monkeypatch.setenv("SZZSBJ_WALMART_FILE_STAGE_APPROVED", "1")
    url = os.environ["TEST_DATABASE_URL"]
    assert sa.engine.make_url(url).database == "walmart_ledger_test"
    with sa.create_engine(url).begin() as session:
        session.exec_driver_sql(
            "CREATE TEMP TABLE dim_lingxing_stores(store_id text,store_name text,"
            "source_account_ref text,platform_code text,is_sync boolean) ON COMMIT DROP"
        )
        session.exec_driver_sql("""INSERT INTO dim_lingxing_stores VALUES
          ('102','CN2502-demo','primary','walmart',true),
          ('103','HK2701-demo','primary','walmart',false),
          ('104','HK2702-demo','other','walmart',true),
          ('105','HK2703-a','primary','walmart',true),
          ('106','HK2703-b','primary','walmart',true)""")
        assert e.discover(session, "primary") == {"102": "CN2502"}
    assert os.environ["TEST_REDIS_URL"].startswith("redis://127.0.0.1:")
    db = redis.Redis.from_url(os.environ["TEST_REDIS_URL"])
    assert db.dbsize() == 0 and db.acl_users() == ["default"]
    reg = reviewed_registry()
    state = dict(active=[], mapping={"102": "CN2502"}, rules={"schema": 2, "stores": {}})
    policies = {}
    for i, code in enumerate("CN2501 CN2601 CN2602 CN2603 HK2612 HK2613 HK2614 HK2615".split()):
        state, raw = e.candidate(
            state, (str(i + 1), code), grant(reg, code, str(i + 1)), reg, release, kid
        )
        policies[code] = json.loads(raw)
        db.hset(_KEYS[0], "policy:" + code, raw)
        db.hset(_RATE_PREFIX + code, mapping={"store": code, "counter": 42})
    pins = sha256_hex({s: [kid, p["manifest_sha256"]] for s, p in policies.items()})
    db.hset(
        _KEYS[0],
        mapping={
            "enabled": 1,
            "key:" + hashlib.sha256(kid.encode()).hexdigest(): 1,
            "registry-sync:v1": _marker(pins, release, policies),
        },
    )
    db.xadd(_KEYS[2], {"event": "test"})
    code = "CN2502"
    g = grant(reg, code, "102")
    target, encoded = e.candidate(state, ("102", code), g, reg, release, kid)
    e.provision_acl(db, code, g)
    e.provision_acl(db, code, g)
    with (
        redis.Redis.from_url(
            os.environ["TEST_REDIS_URL"], username="wmt-cn2502-gate", password="test-gateCN2502"
        ) as gate,
        pytest.raises(redis.exceptions.NoPermissionError),
    ):
        gate.hset(_RATE_PREFIX + "CN2501", "a", "b")
    staged = e.prepare(db, state, reg, release, code, encoded)
    assert len(json.loads(staged)["scopes"]) == 1
    assert len(deployed_rules(db, reg, e.rules_for(state))) == 8
    e.activate(db, state, target, reg, release, code, staged, encoded)
    assert len(deployed_rules(db, reg, e.rules_for(target))) == 9
    for s, p in policies.items():
        assert json.loads(db.hget(_KEYS[0], "policy:" + s)) == p
        assert db.hget(_RATE_PREFIX + s, "counter") == b"42"
    assert db.execute_command("HPTTL", _KEYS[0], "FIELDS", 1, "policy:" + code) == [-1]
    from app.integrations.walmart import cohort
    from scripts import run_walmart_enrollment as job

    # Simulate a crash after Redis CAS but before the active file rename.
    path = tmp_path / "active.json"
    job.publish(path, state)
    job.publish(path.with_suffix(".pending"), target)
    monkeypatch.setattr(job, "read_snapshot", lambda p: json.loads(p.read_text()))
    assert job.reconcile(db, reg, path) == target
    assert not path.with_suffix(".pending").exists()
    assert json.loads(path.read_text()) == target
    monkeypatch.setattr(cohort, "read_snapshot", job.read_snapshot)
    assert len(cohort.owner_scope(e.rules_for(state), path)) == 9
    other = "HK2701"
    fresh = grant(reg, other, "103")
    monkeypatch.setattr(db, "config_get", lambda k: {k: "test.acl"})
    monkeypatch.setattr(db, "acl_save", lambda: True)

    def fail(*args):
        raise TimeoutError

    monkeypatch.setattr(job, "run_probe", fail)
    with pytest.raises(TimeoutError):
        job.enroll(db, reg, path, target, ("103", other), fresh, release, kid)
    assert not db.hexists(_KEYS[0], "policy:" + other)
    assert len(deployed_rules(db, reg, e.rules_for(target))) == 9
    assert json.loads(path.read_text()) == target

    monkeypatch.setattr(job, "run_probe", lambda *args: None)
    from app.integrations.walmart.owner_approval import OwnerApprovalError

    with pytest.raises(OwnerApprovalError):
        job.enroll(db, reg, path, target, ("103", other), fresh, release, kid)
    assert not db.hexists(_KEYS[0], "policy:" + other)

    def ok(number, store, version):
        assert (number, store, version) == ("103", other, "2")
        db.hset(_RATE_PREFIX + store, "group:provider_wfs_inventory", "1")

    monkeypatch.setattr(job, "run_probe", ok)
    updated = job.enroll(db, reg, path, target, ("103", other), fresh, release, kid)
    assert len(deployed_rules(db, reg, e.rules_for(updated))) == 10
    assert json.loads(path.read_text()) == updated


@pytest.mark.parametrize("count", [8, 9, 11, 50, 100, 200])
def test_snapshot_scale(monkeypatch, count):
    from app.integrations.walmart import cohort
    from app.integrations.walmart.gateway import active_store_id_map

    mapping = {str(i): f"HK{i:04d}" for i in range(count)}
    data = {"active": list(mapping.values()), "mapping": {**mapping, "999": "CN2502"}}
    monkeypatch.setattr(cohort, "read_snapshot", lambda path: data)
    assert active_store_id_map({cohort.SNAPSHOT: "fixture"}) == mapping


@pytest.mark.parametrize(
    "change",
    [
        dict(alias="stable"),
        dict(version="0"),
        dict(expires=0),
        dict(store_id="999"),
        dict(store="HK2614"),
        dict(advertiser="497124"),
        dict(rule={}),
    ],
)
def test_untrusted_grant_rejected(change):
    from app.integrations.walmart.owner_approval import OwnerApprovalError

    reg = reviewed_registry()
    state = dict(active=[], mapping={}, rules={"schema": 2, "stores": {}})
    g = grant(reg, "HK2701", "101")
    with pytest.raises(OwnerApprovalError):
        e.candidate(state, ("101", "HK2701"), {**g, **change}, reg, release, kid)
    assert state["active"] == []


def test_probe_inventory_and_runtime_version(monkeypatch):
    from unittest.mock import Mock

    from app.integrations.walmart import cohort
    from app.integrations.walmart.enrollment_probe import validate_inventory
    from app.integrations.walmart.tencent_scf import ScfInvokeRejected, TencentScfInvoker

    monkeypatch.setenv(cohort.MAPPING, '{"123":"CN2502"}')
    for name in ["payload", "elements"]:
        validate_inventory({name: {"inventory": []}}, "CN2502")
        with pytest.raises(ValueError):
            validate_inventory({name: {"inventory": [{"storeId": "999"}]}}, "CN2502")
    with pytest.raises(ValueError):
        validate_inventory({"verification_required": True}, "CN2502")
    client = Mock()
    invoker = TencentScfInvoker(client, function_name="szzsbj-walmart-cn2502-executor")
    monkeypatch.setenv("SZZSBJ_WALMART_PROBE_VERSION", "12")
    for version in ["$LATEST", "1", None, "12"]:
        client.request.return_value = {
            "Result": {"InvokeResult": 0, "RetMsg": json.dumps({"executor_version": version})}
        }
        if version == "12":
            assert invoker.invoke({})["executor_version"] == "12"
        else:
            with pytest.raises(ScfInvokeRejected, match="VERSION_MISMATCH"):
                invoker.invoke({})
