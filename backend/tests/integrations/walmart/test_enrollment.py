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
        seller_client_sha256=hashlib.sha256(("direct-" + code).encode()).hexdigest(),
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
        session.exec_driver_sql("UPDATE dim_lingxing_stores SET is_sync=true WHERE store_id='103'")
        candidates = e.discover(session, "primary")
        assert candidates == {"102": "CN2502", "103": "HK2701"}
    from urllib.parse import urlsplit

    target_url = urlsplit(os.environ["TEST_REDIS_URL"])
    assert (target_url.scheme, target_url.hostname, target_url.port) == (
        "rediss",
        "127.0.0.1",
        16483,
    )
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
    from app.integrations.walmart.owner_approval import OwnerApprovalError

    with pytest.raises(OwnerApprovalError):
        e.candidate(
            state,
            ("102", code),
            {**g, "seller_client_sha256": state["seller_clients"]["CN2601"]},
            reg,
            release,
            kid,
        )
    e.provision_acl(db, code, g)
    e.provision_acl(db, code, g)
    with (
        redis.Redis.from_url("rediss://wmt-cn2502-gate:test-gateCN2502@127.0.0.1:16483/0") as gate,
        pytest.raises(redis.exceptions.NoPermissionError),
    ):
        gate.hset(_RATE_PREFIX + "CN2501", "a", "b")
    staged = e.prepare(db, state, reg, release, code, encoded, g["seller_client_sha256"])
    assert len(json.loads(staged)["scopes"]) == 1
    assert len(deployed_rules(db, reg, e.rules_for(state))) == 8
    db.hset(_KEYS[0], "seller-client:" + code, "c" * 64)
    with pytest.raises(OwnerApprovalError):
        e.activate(db, state, target, reg, release, code, staged, encoded)
    assert db.hget(_KEYS[0], "policy:" + code) == staged
    db.hset(_KEYS[0], "seller-client:" + code, g["seller_client_sha256"])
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
    monkeypatch.setattr(
        job, "read_snapshot", lambda p: cohort._read_owned_snapshot(p, os.geteuid())
    )
    assert job.reconcile(db, reg, path) == target
    assert not path.with_suffix(".pending").exists()
    assert json.loads(path.read_text()) == target
    monkeypatch.setattr(cohort, "read_snapshot", job.read_snapshot)
    assert len(cohort.owner_scope(e.rules_for(state), path)) == 9
    other = "HK2701"
    fresh = grant(reg, other, "103")
    db.acl_save()
    db.acl_load()
    e.provision_acl(db, code, g)

    def fail(*args):
        raise TimeoutError

    monkeypatch.setattr(job, "run_probe", fail)
    with pytest.raises(TimeoutError):
        job.enroll(db, reg, path, target, ("103", other), fresh, release, kid)
    assert not db.hexists(_KEYS[0], "policy:" + other)
    assert len(deployed_rules(db, reg, e.rules_for(target))) == 9
    assert json.loads(path.read_text()) == target

    monkeypatch.setattr(job, "run_probe", lambda *args: None)
    with pytest.raises(OwnerApprovalError):
        job.enroll(db, reg, path, target, ("103", other), fresh, release, kid)
    assert not db.hexists(_KEYS[0], "policy:" + other)

    monkeypatch.undo()
    monkeypatch.setenv("SZZSBJ_WALMART_FILE_STAGE_APPROVED", "1")
    exercise_probe(monkeypatch, tmp_path, db, reg, job, path, target, fresh, candidates)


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
        dict(seller_client_sha256=""),
        dict(seller_client_sha256=None),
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
    pin = "a" * 64
    monkeypatch.setenv("SZZSBJ_WALMART_PROBE_CLIENT_SHA256", pin)
    for name in ["payload", "elements"]:
        with pytest.raises(ValueError):
            validate_inventory({name: {"inventory": []}}, "CN2502")
    client = Mock()
    invoker = TencentScfInvoker(client, function_name="szzsbj-walmart-cn2502-executor")
    monkeypatch.setenv("SZZSBJ_WALMART_PROBE_VERSION", "12")
    from app.integrations.walmart import file_stage

    monkeypatch.setattr(file_stage, "probe_upload", Mock())
    monkeypatch.setattr(file_stage, "read_response", lambda store, rid, data: data)
    event = {
        "store_code": "CN2502",
        "auth": {"request_id": "one"},
        "method": "GET",
        "actor": {"kind": "system", "uid": "enrollment"},
        "contract": {"key": "wfs_inventory"},
    }
    for change in [{"executor_version": v} for v in ["$LATEST", "1", None]] + [
        {"seller_client_sha256": None},
        {"seller_client_sha256": "b" * 64},
        {"probe_id": "two"},
        {"stage_proof": None},
        {"stage_proof": ["CN2502", "two", "write"]},
        {"stage_proof": ["CN2502", "one", "read"]},
        {"store_code": "HK2612"},
        {},
    ]:
        reply = dict(
            success=True,
            store_code="CN2502",
            api_key="wfs_inventory",
            executor_version="12",
            seller_client_sha256=pin,
            probe_id="one",
            stage_proof=["CN2502", "one", "write"],
        )
        client.request.return_value = {
            "Result": {"InvokeResult": 0, "RetMsg": json.dumps({**reply, **change})}
        }
        if change:
            with pytest.raises(ScfInvokeRejected):
                invoker.invoke(event)
        else:
            invoker.invoke(event)
            validate_inventory({"payload": {"inventory": []}}, "CN2502")
            invoker.invoke(event)
            with pytest.raises(ValueError):
                validate_inventory({"payload": {"inventory": [{"storeId": "999"}]}}, "CN2502")


def exercise_probe(monkeypatch, tmp_path, db, reg, job, path, state, fresh, candidates):
    import subprocess
    from unittest.mock import patch

    import httpx

    from app.integrations.walmart import enrollment_probe
    from app.integrations.walmart import scf_runtime as runtime
    from app.integrations.walmart.contract_signing import ContractSigner
    from app.integrations.walmart.gateway import GatewayError
    from app.integrations.walmart.tenc_sts_identity import CachedScfAssumeRoleIdentity
    from app.integrations.walmart.tencent_api import TemporaryTencentIdentity

    code = "HK2701"
    signer = ContractSigner.generate(kid=kid, registry=reg)
    pem = tmp_path / "key"
    pem.write_bytes(signer.private_pem())
    pem.chmod(0o600)
    url = os.environ["TEST_REDIS_URL"]

    def account(user, secret):
        return f"rediss://{user}:{secret}@127.0.0.1:16483/0"

    db.execute_command("ACL", "SETUSER", "relay", "on", ">fixture", "+ping")
    db.set(_KEYS[1], "0")
    db.hset(
        "walmart:global:request_budget:v1",
        mapping={"limit": 100, "window_ms": 60000, "start_ms": 0, "last_ms": 0, "used": 0},
    )
    files = redis.Redis.from_url(url.replace(":16483/", ":16484/"))
    assert files.dbsize() == 0 and files.acl_users() == ["default"]
    scope = "walmart:file-stage:v1:" + code + ":"

    def stage_acl(name, write, read, *, allow=True):
        rules = ["reset", "on", ">fixture", f"(+get ~{scope}{read}:*)"]
        if allow:
            rules.append(f"(+set ~{scope}{write}:*)")
        files.execute_command("ACL", "SETUSER", name, *rules)

    stage_acl("main", "upload", "download")
    stage_acl("executor", "download", "upload")
    app_env = dict(
        FILE_STAGE_APPROVED="1",
        FILE_STAGE_REDIS_URL="rediss://main:fixture@127.0.0.1:16484/0",
        SCF_CVM_ROLE="test",
        SCF_TARGET_ROLE_ARN="qcs::cam::uin/1:roleName/test",
        GATEWAY_AUTHORIZATION="all-authorized-v3",
        APPROVAL_RELAY_REDIS_URL=account("relay", "fixture"),
        OWNER_APPROVAL_DIR=str(tmp_path),
        AUDIT_OUTBOX_DIR=str(tmp_path / "outbox"),
        CONTRACT_SIGNING_KEY_FILE=str(pem),
        CONTRACT_SIGNING_KEY_ID=kid,
        SCAN_REDIS_URL=url,
        REQUEST_BUDGET_LIMIT="100",
        REQUEST_BUDGET_WINDOW_MS="60000",
        REQUEST_BUDGET_REDIS_URL=url,
    )
    for k, v in app_env.items():
        monkeypatch.setenv("SZZSBJ_WALMART_" + k, v)
    cloud = {
        "SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS": json.dumps({kid: signer.public_key_b64()}),
        "SZZSBJ_WALMART_BOUND_STORE": code,
        "SZZSBJ_WALMART_FUNCTION_NAME": "szzsbj-walmart-hk2701-executor",
        "SZZSBJ_WALMART_LIVE_MODE": "owner-approved-read-write",
        runtime.MAX_RISK_ENV: "write",
        "SZZSBJ_WALMART_FILE_STAGE_REDIS_URL": "rediss://executor:fixture@127.0.0.1:16484/0",
        "SZZSBJ_WALMART_STORE_REPLAY": "1",
        "SZZSBJ_WALMART_FILE_STAGE_APPROVED": "1",
        runtime.EGRESS_MODE_ENV: "direct-vpc-protected",
        runtime.DIRECT_PROTECTED_APPROVED_ENV: "1",
        runtime.REPLAY_REDIS_ENV: account("wmt-hk2701-replay", "replayHK2701"),
        "SZZSBJ_WALMART_CLOUD_SECURITY_REDIS_URL": account("wmt-hk2701-gate", "test-gateHK2701"),
        "TENCENTCLOUD_SECRETID": "test-id",
        "TENCENTCLOUD_SECRETKEY": "test-key",
        "TENCENTCLOUD_SESSIONTOKEN": "test-session",
        "SSL_CERT_FILE": os.environ["SSL_CERT_FILE"],
    }
    monkeypatch.setattr(
        CachedScfAssumeRoleIdentity,
        "get_identity",
        lambda self: TemporaryTencentIdentity("test-id", "test-key", "test-session"),
    )
    monkeypatch.setattr(runtime, "_REPLAY_CACHE", {})
    seller = "direct-CN2601"
    calls = []
    replies = []

    def external(req):
        if req.url.host == "scf.tencentcloudapi.com":
            args = json.loads(req.content)
            assert args["Qualifier"] == "protected-shared"
            with patch.dict(os.environ, cloud, clear=True):
                reply = runtime.main_handler(
                    json.loads(args["ClientContext"]), {"function_version": "2"}
                )
                replies.append(reply)
            return httpx.Response(
                200, json={"Response": {"Result": {"InvokeResult": 0, "RetMsg": json.dumps(reply)}}}
            )
        if req.url.host == "ssm.tencentcloudapi.com":
            if json.loads(req.content)["SecretName"] == "walmart-enrollment-" + code:
                return httpx.Response(200, json={"Response": {"SecretString": json.dumps(fresh)}})
            assert json.loads(req.content)["SecretName"] == "walmart-" + code
            record = dict(
                WALMART_MARKET="US", WALMART_CLIENT_ID=seller, WALMART_CLIENT_SECRET="secret"
            )
            return httpx.Response(200, json={"Response": {"SecretString": json.dumps(record)}})
        assert req.url.host == "marketplace.walmartapis.com"
        calls.append((req.method, req.url.path))
        if req.url.path == "/v3/token":
            return httpx.Response(200, json={"access_token": "test-access"})
        assert req.url.path == "/v3/wfs/inventory" and req.method == "GET"
        return httpx.Response(200, json={"payload": {"inventory": []}})

    original = httpx.Client

    def transport(**kwargs):
        return original(**{**kwargs, "transport": httpx.MockTransport(external)})

    monkeypatch.setattr(httpx, "Client", transport)

    def docker(args, **opts):
        assert args[:2] == ["/usr/bin/docker", "exec"] and args[-2:] == [
            "app.integrations.walmart.enrollment_probe",
            code,
        ]
        values = dict(args[i + 1].split("=", 1) for i, k in enumerate(args) if k == "-e")
        with patch.dict(os.environ, values):
            enrollment_probe.probe(code)

    monkeypatch.setattr(subprocess, "run", docker)

    def enroll():
        return job.enroll(db, reg, path, state, ("103", code), fresh, release, kid)

    with pytest.raises(GatewayError):
        enroll()
    assert not calls and replies and not replies[-1]["success"], replies
    assert not db.hexists(_KEYS[0], "policy:" + code) and json.loads(path.read_text()) == state
    seller = "direct-" + code

    def blocked():
        with pytest.raises(GatewayError):
            enroll()
        assert not db.hexists(_KEYS[0], "policy:" + code)
        assert json.loads(path.read_text()) == state

    for key, value in [
        ("SZZSBJ_WALMART_LIVE_MODE", "owner-approved-read-only"),
        (runtime.MAX_RISK_ENV, None),
        (runtime.MAX_RISK_ENV, "read"),
        ("SZZSBJ_WALMART_FILE_STAGE_REDIS_URL", None),
    ]:
        with patch.dict(cloud):
            if value is None:
                del cloud[key]
            else:
                cloud[key] = value
            blocked()
    for role, write, read in [("executor", "download", "upload"), ("main", "upload", "download")]:
        stage_acl(role, write, read, allow=False)
        blocked()
        stage_acl(role, write, "unrelated")
        blocked()
        stage_acl(role, write, read)
    assert calls == [("POST", "/v3/token"), ("GET", "/v3/wfs/inventory")] * 4, replies
    calls.clear()
    from app.integrations.walmart.cohort import _read_owned_snapshot

    env = {
        "SZZSBJ_WALMART_ENROLL_" + k: v
        for k, v in dict(
            ROLE="owner", ARN="qcs::cam::uin/1:roleName/owner", RELEASE=release, KID=kid
        ).items()
    }
    assert (
        job.process(candidates, db, reg, path, _read_owned_snapshot(path, os.geteuid()), env) == 0
    )
    updated = _read_owned_snapshot(path, os.geteuid())
    rid = replies[-1]["probe_id"]
    for direction in ("upload", "download"):
        assert 0 < files.ttl(f"{scope}{direction}:{rid}:0") <= 900
    assert job.process(candidates, db, reg, path, updated, env) == 0
    assert calls == [("POST", "/v3/token"), ("GET", "/v3/wfs/inventory")]
    assert len(deployed_rules(db, reg, e.rules_for(updated))) == 10
    assert json.loads(path.read_text()) == updated
    db.acl_load()
    e.provision_acl(db, code, fresh)
    seller = "direct-CN2601"
    with pytest.raises(GatewayError):
        job.run_probe("103", code, "2", fresh["seller_client_sha256"])
    # No special enrollment actor or probe environment on an ordinary sync.
    with patch.dict(
        os.environ,
        {job.MAPPING: json.dumps(updated["mapping"]), job.APPROVED: ",".join(updated["active"])},
    ):
        from app.db.session import get_session_factory
        from app.integrations.walmart.gateway import Actor
        from app.modules.walmart_scf.persistence import build_production_gateway

        gw = build_production_gateway(get_session_factory())
        actor = Actor.system("routine-sync", operations=["wfs_inventory"], store_codes=[code])
        with pytest.raises(GatewayError):
            gw.call(code, "wfs_inventory", actor=actor, params={"limit": 1})
    assert len(calls) == 2
    for old in state["active"]:
        if old != "CN2502":
            assert db.hget(_RATE_PREFIX + old, "counter") == b"42"
        assert updated["rules"]["stores"][old] == state["rules"]["stores"][old]
    with sa.create_engine(os.environ["TEST_DATABASE_URL"]).connect() as connection:
        assert connection.scalar(
            sa.text(
                "SELECT count(*) FROM integration_walmart_calls "
                "WHERE store_code='HK2701' AND actor_uid='enrollment' "
                "AND operation_key='wfs_inventory' AND status_code=200"
            )
        )
