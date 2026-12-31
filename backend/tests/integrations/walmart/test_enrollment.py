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
        source_account_ref="primary",
        store_id=number,
        store=code,
        function=f"szzsbj-walmart-{code.lower()}-executor",
        alias="protected-shared",
        version="2",
        expires=int(time.time()) + 600,
        rule=dict(kid=kid, mode="all-authorized-v3", manifest_sha256=digest),
        files=hashlib.sha256(("file" + code).encode()).hexdigest(),
        gate=hashlib.sha256(("test-gate" + code).encode()).hexdigest(),
        replay=hashlib.sha256(("replay" + code).encode()).hexdigest(),
    )


@pytest.mark.skipif(
    os.getenv("WALMART_ENROLLMENT_TESTS") != "1",
    reason="requires dedicated empty Redis & PostgreSQL",
)
def test_real_store_activation(monkeypatch, tmp_path, request):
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
    state = dict(
        source_account_ref="primary",
        active=[],
        mapping={"102": "CN2502"},
        rules={"schema": 2, "stores": {}},
    )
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
    staged = e.prepare(
        db, state, reg, release, code, encoded, g["seller_client_sha256"], kid, "owner"
    )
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
    from app.integrations.walmart.enrollment_files import FileAccounts
    from scripts import run_walmart_enrollment as job

    files = redis.Redis.from_url(os.environ["TEST_REDIS_URL"].replace(":16483/", ":16484/"))
    assert files.dbsize() == 0 and files.acl_users() == ["default"]
    for name in ("main", "owner"):
        files.execute_command("ACL", "SETUSER", name, "on", ">fixture" + name, "+ping")
    roles = FileAccounts(files, "main", "owner")
    with pytest.raises(OwnerApprovalError):
        FileAccounts(db, "main", "owner").check(db)
    with pytest.raises(OwnerApprovalError):
        FileAccounts(files, "main", "main").check(db)
    roles.check(db)
    for old in target["active"]:
        roles.provision(old, grant(reg, old, "1"))
    files.acl_save()
    files.acl_load()
    before = {u: files.acl_getuser(u) for u in files.acl_users() if u.endswith("-files")}
    assert len(before) == 9

    # Simulate a crash after Redis CAS but before the active file rename.
    path = tmp_path / "active.json"
    job.publish(path, state)
    job.publish(path.with_suffix(".pending"), {**target, "file_proof": roles.proof(code)})
    monkeypatch.setattr(
        job, "read_snapshot", lambda p: cohort._read_owned_snapshot(p, os.geteuid())
    )
    files.execute_command("ACL", "SETUSER", "wmt-cn2502-files", "off")
    with pytest.raises(OwnerApprovalError):
        job.reconcile(db, reg, path, roles)
    assert path.with_suffix(".pending").exists() and json.loads(path.read_text()) == state
    files.acl_load()
    assert job.reconcile(db, reg, path, roles) == target
    assert not path.with_suffix(".pending").exists()
    assert json.loads(path.read_text()) == target
    monkeypatch.setattr(cohort, "read_snapshot", job.read_snapshot)
    assert len(cohort.owner_scope(e.rules_for(state), path)) == 9
    other = "HK2701"
    fresh = grant(reg, other, "103")
    db.acl_save()
    db.acl_load()
    e.provision_acl(db, code, g)

    # Lose ACL SAVE between the two services. Neither a policy nor a snapshot may activate.
    files.execute_command(
        "ACL",
        "SETUSER",
        "fixture-manager",
        "on",
        ">testing",
        "+info",
        "+config|get",
        "+acl|users",
        "+acl|getuser",
        "+acl|setuser",
        "+acl|dryrun",
    )
    files.acl_save()
    from app.integrations.walmart.auto_approval import mailbox_client

    with mailbox_client("rediss://fixture-manager:testing@127.0.0.1:16484/0") as manager:
        restricted = FileAccounts(manager, "main", "owner")
        with pytest.raises(redis.exceptions.NoPermissionError):
            job.enroll(db, reg, path, target, ("103", other), fresh, release, kid, restricted)
        assert (
            not db.hexists(_KEYS[0], "policy:" + other) and json.loads(path.read_text()) == target
        )
        files.acl_load()
        db.acl_load()
        assert "wmt-hk2701-files" not in files.acl_users() and "wmt-hk2701-gate" in db.acl_users()
    # Existing conflicting hashes and overbroad ACLs must never be repaired by resetting a user.
    files.execute_command("ACL", "SETUSER", "wmt-hk2701-files", "on", ">unrelated", "+ping")
    conflict = files.acl_getuser("wmt-hk2701-files")
    with pytest.raises(OwnerApprovalError):
        roles.provision(other, fresh)
    assert files.acl_getuser("wmt-hk2701-files") == conflict
    files.acl_load()
    with pytest.raises(OwnerApprovalError):
        roles.provision(other, {**fresh, "files": g["files"]})

    def fail(*args):
        raise TimeoutError

    monkeypatch.setattr(job, "run_probe", fail)
    with pytest.raises(TimeoutError):
        job.enroll(db, reg, path, target, ("103", other), fresh, release, kid, roles)
    assert not db.hexists(_KEYS[0], "policy:" + other)
    assert len(deployed_rules(db, reg, e.rules_for(target))) == 9
    assert json.loads(path.read_text()) == target

    monkeypatch.setattr(job, "run_probe", lambda *args: None)
    with pytest.raises(OwnerApprovalError):
        job.enroll(db, reg, path, target, ("103", other), fresh, release, kid, roles)
    assert not db.hexists(_KEYS[0], "policy:" + other)

    def counter_without_approval(*args):
        db.hset(_RATE_PREFIX + other, "group:provider_wfs_inventory", "1")

    monkeypatch.setattr(job, "run_probe", counter_without_approval)
    with pytest.raises(OwnerApprovalError):
        job.enroll(db, reg, path, target, ("103", other), fresh, release, kid, roles)
    db.hdel(_RATE_PREFIX + other, "group:provider_wfs_inventory")
    assert not db.hexists(_KEYS[0], "policy:" + other) and json.loads(path.read_text()) == target
    assert all(files.acl_getuser(u) == v for u, v in before.items())
    monkeypatch.undo()
    monkeypatch.setenv("SZZSBJ_WALMART_FILE_STAGE_APPROVED", "1")
    exercise_probe(
        request, monkeypatch, tmp_path, db, reg, job, path, target, fresh, candidates, roles
    )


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
        dict(files=""),
        dict(files=hashlib.sha256(b"replayHK2701").hexdigest()),
        dict(expires=0),
        dict(store_id="999"),
        dict(source_account_ref="secondary"),
        dict(store="HK2614"),
        dict(advertiser="497124"),
        dict(rule={}),
    ],
)
def test_untrusted_grant_rejected(change):
    from app.integrations.walmart.owner_approval import OwnerApprovalError

    reg = reviewed_registry()
    state = dict(
        source_account_ref="primary", active=[], mapping={}, rules={"schema": 2, "stores": {}}
    )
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


def exercise_probe(
    request, monkeypatch, tmp_path, db, reg, job, path, state, fresh, candidates, roles
):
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
    files = roles.client
    scope = "walmart:file-stage:v1:" + code + ":"
    app_env = dict(
        FILE_STAGE_APPROVED="1",
        FILE_STAGE_REDIS_URL="rediss://main:fixturemain@127.0.0.1:16484/0",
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
        "SZZSBJ_WALMART_FILE_STAGE_REDIS_URL": "rediss://wmt-hk2701-files:fileHK2701@127.0.0.1:16484/0",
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
    seller = "direct-" + code
    calls = []
    replies = []
    events = []

    def external(req):
        if req.url.host == "scf.tencentcloudapi.com":
            args = json.loads(req.content)
            assert args["Qualifier"] == "protected-shared"
            with patch.dict(os.environ, cloud, clear=True):
                events.append(json.loads(args["ClientContext"]))
                reply = runtime.main_handler(
                    json.loads(args["ClientContext"]), {"function_version": "2"}
                )
                replies.append(reply)
            return httpx.Response(
                200, json={"Response": {"Result": {"InvokeResult": 0, "RetMsg": json.dumps(reply)}}}
            )
        if req.url.host == "ssm.tencentcloudapi.com":
            if json.loads(req.content)["SecretName"] == "walmart-enrollment-HK2702":
                if error == "timeout":
                    raise httpx.ReadTimeout("fixture")
                return httpx.Response(200, json={"Response": {"Error": {"Code": error}}})
            if json.loads(req.content)["SecretName"] == "walmart-retry-" + code:
                return httpx.Response(200, json={"Response": {"SecretString": json.dumps(ticket)}})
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
        assert opts["env"] == {"PATH": "/usr/bin:/bin"}
        if args[1] == "inspect":
            return subprocess.CompletedProcess(args, 0, "running szzsbj-backend:" + image_sha)
        assert args[:2] == ["/usr/bin/docker", "exec"] and args[-2:] == [
            "app.integrations.walmart.enrollment_probe",
            code,
        ]
        values = dict(args[i + 1].split("=", 1) for i, k in enumerate(args) if k == "-e")
        with patch.dict(os.environ, values):
            enrollment_probe.probe(code)

    monkeypatch.setattr(subprocess, "run", docker)

    def enroll():
        return job.enroll(db, reg, path, state, ("103", code), fresh, release, kid, roles)

    import sys

    from app.integrations.walmart.cloud_safety import _CONSUMED

    db.hset(_CONSUMED, "initialized", "1")

    with pytest.raises(GatewayError):
        enroll()
    assert not calls and not replies and not db.hexists(_KEYS[0], "policy:" + code)
    db.execute_command(
        "ACL",
        "SETUSER",
        "relay",
        "(+set ~{walmart-read-approval}:request:*)",
        "(+get ~{walmart-read-approval}:reply:*)",
        "(+lpush +ltrim ~{walmart-read-approval}:queue)",
    )
    db.execute_command(
        "ACL",
        "SETUSER",
        "owner",
        "on",
        ">ownersecret",
        "+ping",
        "+time",
        "+eval",
        "+pttl",
        *["~" + k for k in (*_KEYS, _CONSUMED)],
        "(+get ~{walmart-read-approval}:request:*)",
        "(+set ~{walmart-read-approval}:reply:*)",
        "(+rpop ~{walmart-read-approval}:queue)",
        "(+hget +hexists +hsetnx +hpexpireat ~{walmart-cloud-safety}:control)",
        "(+hexists ~{walmart-cloud-safety}:consumed-approvals)",
        "(+xadd ~{walmart-cloud-safety}:audit)",
    )
    db.acl_save()
    rule_path = tmp_path / "owner.json"
    rule_path.write_text(json.dumps(state["rules"]))
    rule_path.chmod(0o600)
    # Test uid owns the snapshot. Worker receives no signing key or admin credentials.
    from app.integrations.walmart import file_stage
    from app.integrations.walmart.auto_approval import PREFIX

    owner_url = "rediss://owner:fixtureowner@127.0.0.1:16484/0"

    def launch_owner(url):
        return subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-u",
                "-c",
                "import os;from app.integrations.walmart import cohort;"
                "cohort.read_snapshot=lambda p:cohort._read_owned_snapshot(p,os.geteuid());"
                "from scripts.run_walmart_auto_approval import main;raise SystemExit(main())",
                "--rules",
                str(rule_path),
                "--reviewed-digest",
                sha256_hex(state["rules"]),
                "--follow-deployment",
            ],
            env={
                "SZZSBJ_WALMART_AUTO_OWNER_REDIS_URL": account("owner", "ownersecret"),
                "SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS": cloud["SZZSBJ_WALMART_CONTRACT_PUBLIC_KEYS"],
                "SZZSBJ_WALMART_FILE_STAGE_APPROVED": "1",
                **({file_stage.REDIS_ENV: url} if url else {}),
                "SZZSBJ_WALMART_ACTIVE_SNAPSHOT": str(path),
                "SSL_CERT_FILE": os.environ["SSL_CERT_FILE"],
            },
        )

    def stop(worker):
        worker.terminate()
        worker.wait(timeout=10)

    def denied_before_dispatch(worker):
        before = set(db.keys(PREFIX + "reply:*"))
        with pytest.raises(GatewayError):
            enroll()
        assert worker.poll() is None and not calls and not replies
        (reply_key,) = set(db.keys(PREFIX + "reply:*")) - before
        assert db.get(reply_key) == b"denied"
        digest = reply_key.split(b":")[-1]
        assert not db.hexists(_KEYS[0], b"approval:" + digest)
        assert not db.hexists(_CONSUMED, digest)
        assert not db.hexists(_KEYS[0], "policy:" + code)
        assert not path.with_suffix(".pending").exists() and json.loads(path.read_text()) == state

    for invalid in (
        None,
        owner_url.replace("fixtureowner", "wrong"),
        owner_url.replace("rediss:", "redis:"),
        account("owner", "ownersecret"),  # control Redis cannot serve files
        cloud[file_stage.REDIS_ENV],  # executor can read this upload but is not the owner
    ):
        worker = launch_owner(invalid)
        try:
            denied_before_dispatch(worker)
        finally:
            stop(worker)

    proc = launch_owner(owner_url)
    request.addfinalizer(lambda: stop(proc))
    upload = file_stage.probe_upload

    def damage(store, rid, *, executor):
        assert not executor
        upload(store, rid, executor=False)
        key = f"{scope}upload:{rid}:0"
        assert files.exists(key)
        if fault == "permissions":
            files.execute_command("ACL", "SETUSER", "owner", "clearselectors")
        elif fault == "missing":
            files.delete(key)
        else:
            bad_store = "CN2601" if fault == "store" else store
            bad_id = "0" * 32 if fault == "request" else rid
            files.set(key, f"v3-stage-check:{bad_store}:{bad_id}", xx=True, keepttl=True)

    for problem in ("permissions", "missing", "store", "request"):
        fault = problem
        with patch.object(file_stage, "probe_upload", damage):
            try:
                denied_before_dispatch(proc)
            finally:
                files.acl_load()
    seller = "direct-CN2601"
    with pytest.raises(GatewayError):
        enroll()
    assert proc.poll() is None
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
        (runtime.REPLAY_DIR_ENV, str(tmp_path)),
        (runtime.REPLAY_REDIS_ENV, None),
        (runtime.REPLAY_REDIS_ENV, account("wmt-cn2601-replay", "fixture")),
        (runtime.REPLAY_REDIS_ENV, cloud[runtime.REPLAY_REDIS_ENV].replace("rediss:", "redis:")),
        ("SZZSBJ_WALMART_CLOUD_SECURITY_REDIS_URL", account("wmt-cn2601-gate", "fixture")),
        ("SZZSBJ_WALMART_STORE_REPLAY", None),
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
    # Wrong file identities have no permissions on the new store.
    with patch.dict(
        cloud,
        {
            "SZZSBJ_WALMART_FILE_STAGE_REDIS_URL": "rediss://wmt-cn2601-files:fileCN2601@127.0.0.1:16484/0"
        },
    ):
        blocked()
    with patch.dict(
        os.environ,
        {"SZZSBJ_WALMART_FILE_STAGE_REDIS_URL": "rediss://owner:fixtureowner@127.0.0.1:16484/0"},
    ):
        blocked()
    assert not calls, replies
    calls.clear()
    from app.integrations.walmart.cohort import _read_owned_snapshot

    env = {
        "SZZSBJ_WALMART_ENROLL_" + k: v
        for k, v in dict(
            SOURCE="primary",
            ROLE="owner",
            ARN="qcs::cam::uin/1:roleName/owner",
            RELEASE="follow-deployment",
            KID=kid,
        ).items()
    }
    image_sha = "e" * 40
    assert job.process(candidates, db, reg, path, state, env, roles) == 1
    assert not calls and json.loads(path.read_text()) == state
    image_sha = release
    for code_from_ssm, status in [
        ("ResourceNotFound", 0),
        ("UnauthorizedOperation", 1),
        ("InternalError", 1),
        ("timeout", 1),
    ]:
        error = code_from_ssm
        assert job.process({"104": "HK2702"}, db, reg, path, state, env, roles) == status
        assert not db.hexists(_KEYS[0], "policy:HK2702") and json.loads(path.read_text()) == state
    error = "ResourceNotFound"
    candidates = {"101": "HK2702", **candidates}
    # Prior enrollment attempts used a fixture store. Start this timer pass
    # with no file executor at all and the original shared rights.
    files.acl_deluser("wmt-hk2701-files")
    for name in ("main", "owner"):
        files.execute_command("ACL", "SETUSER", name, "clearselectors")
    for old in state["active"]:
        roles.provision(old, grant(reg, old, "1"))
    original_roles = {
        user: files.acl_getuser(user) for user in files.acl_users() if user.endswith("-files")
    }
    with patch.dict(cloud, {runtime.MAX_RISK_ENV: "read"}):
        assert job.process(candidates, db, reg, path, state, env, roles) == 1
        assert not db.hexists(_KEYS[0], "policy:" + code) and json.loads(path.read_text()) == state
    files.acl_load()
    db.acl_load()
    assert files.acl_getuser("wmt-hk2701-files")["enabled"]
    selectors = {name: files.acl_getuser(name)["selectors"] for name in ("main", "owner")}
    from app.integrations.walmart.enrollment_retry import binding

    first = dict(fresh)
    seller = "corrected-" + code
    secrets = {
        "gate": "newgateHK2701",
        "replay": "newreplayHK2701",
        "files": "newfilesHK2701",
        "seller_client_sha256": seller,
    }
    corrected = {
        **first,
        "generation": 2,
        **{k: hashlib.sha256(v.encode()).hexdigest() for k, v in secrets.items()},
    }
    fresh = corrected
    approved = dict(
        source_account_ref="primary",
        store=code,
        store_id="103",
        previous=binding(first),
        generation=2,
        target=sha256_hex(fresh),
        expires=int(time.time()) + 300,
    )
    key = "enrollment:" + code
    raw = db.hget(_KEYS[0], key)
    assert raw
    db.hset(_RATE_PREFIX + code, "history", "42")
    for invalid in [
        {},
        *[
            {**approved, k: v}
            for k, v in dict(
                expires=1,
                store_id="102",
                store="CN2601",
                source_account_ref="secondary",
                previous="0" * 64,
                target="1" * 64,
                generation=1,
            ).items()
        ],
    ]:
        ticket = invalid
        assert job.process({"103": code}, db, reg, path, state, env, roles) == 1
        assert db.hget(_KEYS[0], key) == raw and not db.hexists(_KEYS[0], "policy:" + code)
        assert json.loads(path.read_text()) == state
    ticket = approved
    with patch.object(files, "acl_save", side_effect=TimeoutError):
        assert job.process({"103": code}, db, reg, path, state, env, roles) == 1
    assert json.loads(db.hget(_KEYS[0], key))["next"]["generation"] == 2
    fresh = first
    assert job.process({"103": code}, db, reg, path, state, env, roles) == 1
    fresh = corrected
    db.acl_load()
    files.acl_load()
    previous_urls = [
        cloud[k]
        for k in [
            runtime.REPLAY_REDIS_ENV,
            "SZZSBJ_WALMART_CLOUD_SECURITY_REDIS_URL",
            "SZZSBJ_WALMART_FILE_STAGE_REDIS_URL",
        ]
    ]
    cloud[runtime.REPLAY_REDIS_ENV] = account("wmt-hk2701-replay", secrets["replay"])
    cloud["SZZSBJ_WALMART_CLOUD_SECURITY_REDIS_URL"] = account("wmt-hk2701-gate", secrets["gate"])
    cloud["SZZSBJ_WALMART_FILE_STAGE_REDIS_URL"] = (
        "rediss://wmt-hk2701-files:newfilesHK2701@127.0.0.1:16484/0"
    )
    runtime._REPLAY_CACHE.clear()
    assert (
        job.process(candidates, db, reg, path, _read_owned_snapshot(path, os.geteuid()), env, roles)
        == 0
    )
    updated = _read_owned_snapshot(path, os.geteuid())
    assert db.hget(_KEYS[0], key) == b"active"
    assert db.hget(_RATE_PREFIX + code, "history") == b"42"
    assert any(
        row.get(b"event") == b"enrollment_correction_reserved" for _, row in db.xrange(_KEYS[2])
    )
    for url in previous_urls:
        with (
            redis.Redis.from_url(url) as retired,
            pytest.raises(redis.exceptions.AuthenticationError),
        ):
            retired.ping()
    assert all(files.acl_getuser(user) == value for user, value in original_roles.items())
    assert all(files.acl_getuser(user)["selectors"] == value for user, value in selectors.items())
    assert events[-1]["approval_ref"].startswith("enrollment:files:")
    assert db.hexists(_CONSUMED, sha256_hex(events[-1]))
    with patch.dict(os.environ, cloud, clear=True):
        runtime._REPLAY_CACHE.clear()
        again = runtime.main_handler(events[-1], {"function_version": "2"})
        assert again["status"] == "WALMART_SIGNATURE_REPLAYED", again
    rid = replies[-1]["probe_id"]
    for direction in ("upload", "download"):
        assert 0 < files.ttl(f"{scope}{direction}:{rid}:0") <= 900
    assert job.process(candidates, db, reg, path, updated, env, roles) == 0
    assert calls == [("POST", "/v3/token"), ("GET", "/v3/wfs/inventory")]
    assert len(deployed_rules(db, reg, e.rules_for(updated))) == 10
    assert json.loads(path.read_text()) == updated
    db.acl_load()
    e.provision_acl(db, code, fresh)
    files.acl_load()
    roles.provision(code, fresh, verify_only=True)
    with redis.Redis.from_url(cloud["SZZSBJ_WALMART_FILE_STAGE_REDIS_URL"]) as scoped:
        with pytest.raises(redis.exceptions.NoPermissionError):
            scoped.get(scope.replace(code, "CN2601") + "upload:" + rid + ":0")
        with pytest.raises(redis.exceptions.NoPermissionError):
            scoped.set(scope.replace(code, "HK2614") + "download:" + rid + ":0", b"blocked")
        with pytest.raises(redis.exceptions.NoPermissionError):
            scoped.set(scope + "upload:" + rid + ":0", b"blocked")
        assert scoped.get(scope + "upload:" + rid + ":0")
    with redis.Redis.from_url("rediss://owner:fixtureowner@127.0.0.1:16484/0") as owner:
        assert owner.get(scope + "upload:" + rid + ":0")
        with pytest.raises(redis.exceptions.NoPermissionError):
            owner.get(scope + "download:" + rid + ":0")
    from app.integrations.walmart import cohort
    from app.integrations.walmart.policy_sync import sync_deployment

    with patch.object(
        cohort, "read_snapshot", lambda path: _read_owned_snapshot(path, os.geteuid())
    ):
        dynamic = cohort.owner_scope(e.rules_for(state), path)
        assert set(dynamic) == set(updated["active"])
        next_sha = "a" * 40

        def check_version(old, new):
            assert old == release and new == next_sha

        for preview, expected in [(True, "PREVIEW"), (False, "CHECKPOINTED"), (True, "UNCHANGED")]:
            receipt = sync_deployment(
                db, reg, dynamic, release=next_sha, check_ancestry=check_version, preview=preview
            )
            assert (
                receipt["stores"] == 10 and receipt["status"] == expected and not receipt["changed"]
            )
        assert len(deployed_rules(db, reg, dynamic)) == 10
        image_sha = next_sha
        e.preflight(db, updated, reg, job.deployed_release("follow-deployment"), "HK2703")
    with (
        patch.object(
            cohort, "read_snapshot", lambda path: _read_owned_snapshot(path, os.geteuid())
        ),
        patch.dict(
            os.environ,
            {cohort.SNAPSHOT: str(path), "SZZSBJ_WALMART_REMOTE_ARCHIVE_ROOT": str(tmp_path)},
        ),
    ):
        from app.db.session import get_session_factory
        from app.integrations.walmart.gateway import Actor
        from app.modules.walmart_scf.persistence import build_production_gateway

        check_sources(updated["mapping"])
        gw = build_production_gateway(get_session_factory())
        actor = Actor.system("routine-sync", operations=["wfs_inventory"], store_codes=[code])
        time.sleep(2)
        response = gw.call(code, "wfs_inventory", actor=actor, params={"limit": 1})
        assert response.status_code == 200 and events[-1].get("approval_ref") is None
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
    assert len(calls) == 4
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


def check_sources(mapping):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from sqlalchemy.orm import Session

    from app.modules.walmart_remote.schedule import queue_due_stores
    from app.modules.walmart_remote.tasks import WalmartRemoteJob, _available

    with Session(sa.create_engine(os.environ["TEST_DATABASE_URL"])) as session:

        def q(stmt, **kw):
            return session.execute(sa.text(stmt), kw)

        for t in ["dim_lingxing_stores", "walmart_remote_jobs"]:
            q("create temp table " + t + " (like public." + t + " including all) on commit drop")

        def add(i, src, code):
            q(
                "insert into pg_temp.dim_lingxing_stores"
                "(id,source_system,source_account_ref,platform_code_raw,"
                "platform_code,store_id,store_name,is_sync,synced_at,created_at,updated_at) "
                "values(gen_random_uuid(),'lingxing',:src,'10008','walmart',:id,"
                ":name,true,now(),now(),now())",
                src=src,
                id=i,
                name=code + "-demo",
            )

        for i, code in mapping.items():
            add(i, "primary", code)
            if code in ("CN2501", "HK2701"):
                add(i, "secondary", code)
        now = datetime(2026, 12, 30, 19, tzinfo=UTC)
        assert len(queue_due_stores(session, now=now)) == 10
        jobs = session.scalars(sa.select(WalmartRemoteJob)).all()
        assert {j.store_code for j in jobs} == set(mapping.values())
        for j in jobs:
            assert j.source_account_ref == "primary" and _available(session, j)
            assert not _available(
                session,
                SimpleNamespace(
                    store_id=j.store_id, source_account_ref="secondary", store_code=j.store_code
                ),
            )
        q(
            "update pg_temp.dim_lingxing_stores set is_sync=false "
            "where source_account_ref='primary' and store_id='103'"
        )
        assert not _available(session, next(j for j in jobs if j.store_code == "HK2701"))
        q("truncate pg_temp.walmart_remote_jobs")
        assert len(queue_due_stores(session, now=now)) == 9
        assert not q("select 1 from pg_temp.walmart_remote_jobs where store_id='103'").first()
