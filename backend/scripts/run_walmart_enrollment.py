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


def run_probe(number, code, version, pin):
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
            "-e",
            "SZZSBJ_WALMART_PROBE_CLIENT_SHA256=" + pin,
            "szzsbj-production-api-1",
            "python",
            "-B",
            "-m",
            "app.integrations.walmart.enrollment_probe",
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
    e.preflight(db, state, registry, release, code)
    e.provision_acl(db, code, grant)
    db.acl_save()
    pin = target["seller_clients"][code]
    staged = e.prepare(db, state, registry, release, code, encoded, pin)
    try:
        field = "group:provider_wfs_inventory"
        prior = db.hget(e._RATE_PREFIX + code, field)
        run_probe(number, code, grant["version"], pin)
        e._require(
            time.time() < grant["expires"]
            and db.hget(e._RATE_PREFIX + code, field) not in (None, prior)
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
    with open(env["OWNER_RULES"], "rb") as lock, mailbox_client(env[prefix + "REDIS_URL"]) as db:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = reconcile(db, registry, path)
        with create_engine(env[prefix + "DATABASE_URL"]).begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            stores = discover(connection, env[prefix + "SOURCE"])
        return process(stores, db, registry, path, state, env)


def process(stores, db, registry, path, state, env):
    from app.integrations.walmart.tenc_sts_identity import CachedScfAssumeRoleIdentity
    from app.integrations.walmart.tencent_api import TencentApiClient

    prefix = "SZZSBJ_WALMART_ENROLL_"
    failed = False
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
        if len(sys.argv) == 1:
            sys.exit(main())
        else:
            sys.exit(2)
    except Exception:
        sys.exit("WALMART_ENROLLMENT_STOPPED")
