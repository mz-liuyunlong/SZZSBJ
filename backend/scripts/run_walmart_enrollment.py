"""Owner timer entrypoint. No seller credentials, only add stores approved via SSM."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from app.integrations.walmart.cohort import APPROVED, MAPPING, SNAPSHOT, read_snapshot
from app.integrations.walmart.planner import valid_store


def probe(code):
    from app.db.session import get_session_factory
    from app.integrations.walmart.gateway import Actor
    from app.modules.walmart_scf.persistence import build_production_gateway

    if not valid_store(code):
        raise ValueError
    gateway = build_production_gateway(get_session_factory())
    result = gateway.call(
        code,
        "wfs_inventory",
        actor=Actor.system("enrollment", operations=["wfs_inventory"], store_codes=[code]),
        params={"limit": 1},
    )
    if result.status_code != 200 or gateway.pending_audit:
        raise ValueError
    validate_inventory(result.data, code)


def validate_inventory(data, code):
    mapping = json.loads(os.environ[MAPPING])
    if len(mapping) != 1 or list(mapping.values()) != [code] or not isinstance(data, dict):
        raise ValueError
    number = next(iter(mapping))
    payload = data.get("payload", data.get("elements"))
    if not isinstance(payload, dict) or data.get("verification_required") or data.get("errors"):
        raise ValueError
    rows = payload.get("inventory")
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError
    for row in [data, payload, *rows]:
        if (
            not isinstance(row, dict)
            or row.get("storeCode", code) != code
            or str(row.get("storeId", number)) != number
        ):
            raise ValueError


def run_probe(number, code, version):
    subprocess.run(
        [
            "/usr/bin/docker",
            "exec",
            "-w",
            "/srv/backend",
            "-e",
            SNAPSHOT + "=",
            "-e",
            MAPPING + "=" + json.dumps({number: code}),
            "-e",
            APPROVED + "=" + code,
            "-e",
            "SZZSBJ_WALMART_PROBE_VERSION=" + version,
            "szzsbj-production-api-1",
            "python",
            "-B",
            "-m",
            "scripts.run_walmart_enrollment",
            "--probe",
            code,
        ],
        capture_output=True,
        timeout=100,
        check=True,
    )


def publish(path, state):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(json.dumps(state, sort_keys=True).encode())
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def reconcile(db, registry, path):
    from app.integrations.walmart.enrollment import rules_for
    from app.integrations.walmart.policy_sync import PolicyMismatch, deployed_rules

    pending = path.with_suffix(".pending")
    state = read_snapshot(path)
    if pending.exists():
        target = read_snapshot(pending)
        try:
            deployed_rules(db, registry, rules_for(state))
        except PolicyMismatch:
            deployed_rules(db, registry, rules_for(target))
            publish(path, target)
            state = target
        pending.unlink()
    return state


def enroll(db, registry, path, state, identity, grant, release, kid):
    from app.integrations.walmart import enrollment as e

    number, code = identity
    target, encoded = e.candidate(state, identity, grant, registry, release, kid)
    pending = path.with_suffix(".pending")
    e._require(not pending.exists() and db.config_get("aclfile").get("aclfile"))
    e.provision_acl(db, code, grant)
    db.acl_save()
    staged = e.prepare(db, state, registry, release, code, encoded)
    try:
        run_probe(number, code, grant["version"])
        e._require(
            time.time() < grant["expires"]
            and db.hexists(e._RATE_PREFIX + code, "group:provider_wfs_inventory")
        )
        publish(pending, target)
        e.activate(db, state, target, registry, release, code, staged, encoded)
        publish(path, target)
        pending.unlink()
    finally:
        db.eval(
            "if redis.call('HGET',KEYS[1],ARGV[1])==ARGV[2] then "
            "return redis.call('HDEL',KEYS[1],ARGV[1]) end return 0",
            1,
            e._KEYS[0],
            "policy:" + code,
            staged,
        )
    return target


def main():
    from sqlalchemy import create_engine

    from app.integrations.walmart.auto_approval import mailbox_client
    from app.integrations.walmart.enrollment import discover
    from app.integrations.walmart.tenc_sts_identity import CachedScfAssumeRoleIdentity
    from app.integrations.walmart.tencent_api import TencentApiClient
    from app.integrations.walmart.unified_api import reviewed_registry

    env = os.environ
    prefix = "SZZSBJ_WALMART_ENROLL_"
    path = Path(env[SNAPSHOT])
    if (
        not path.is_absolute()
        or path.parent.stat().st_uid != 0
        or path.parent.stat().st_mode & 0o022
        or path.suffix != ".json"
        or os.geteuid() != 0
    ):
        raise ValueError
    registry = reviewed_registry()
    failed = False
    with open(env["OWNER_RULES"], "rb") as lock, mailbox_client(env[prefix + "REDIS_URL"]) as db:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = reconcile(db, registry, path)
        with create_engine(env[prefix + "DATABASE_URL"]).begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            stores = discover(connection, env[prefix + "SOURCE"])
        provider = CachedScfAssumeRoleIdentity(
            cvm_role=env[prefix + "ROLE"], target_role_arn=env[prefix + "ARN"]
        )
        for number, code in sorted(stores.items()):
            if code in state["active"]:
                continue
            try:
                client = TencentApiClient(provider.get_identity())
                value = client.request(
                    "ssm", {"SecretName": "walmart-enrollment-" + code, "VersionId": "v1"}
                )
                grant = json.loads(value["SecretString"])
                state = enroll(
                    db,
                    registry,
                    path,
                    state,
                    (number, code),
                    grant,
                    env[prefix + "RELEASE"],
                    env[prefix + "KID"],
                )
                print(code, "ACTIVE")
            except Exception:
                failed = True
                print(code, "NOT_READY")
                if path.with_suffix(".pending").exists():
                    break
    return int(failed)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--probe":
            probe(sys.argv[2])
        elif len(sys.argv) == 1:
            sys.exit(main())
        else:
            sys.exit(2)
    except Exception:
        sys.exit("WALMART_ENROLLMENT_STOPPED")
