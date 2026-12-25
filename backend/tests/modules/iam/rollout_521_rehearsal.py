"""Synthetic disposable PostgreSQL only. Run via scripts in the #521 release guide."""

import sys
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.config import get_database_url, get_settings
from app.modules.iam import rollout_521 as job
from app.modules.iam.repository import IamRepository


def seed(engine):
    with Session(engine) as s, s.begin():
        assert s.scalar(text("select count(*) from app_users")) == 0
        for role in (job.ROLE, "control"):
            rid = IamRepository(s).create_role(
                role_key=role, name="中台" if role == job.ROLE else "对照", description=None
            )
            for key in job.REQUIRED:
                s.execute(
                    text("""insert into app_role_permissions(role_id,permission_key,created_at)
                           values(:id,:key,now())"""),
                    dict(id=rid, key=key),
                )
            for uid in job.MEMBERS if role == job.ROLE else [99]:
                s.execute(
                    text("""insert into app_users(id,username,password_hash,is_active,
                     is_super_admin,created_at,updated_at) values(:i,:n,'!',1,0,now(),now())"""),
                    dict(i=uid, n=f"fixture_{uid}"),
                )
                s.execute(
                    text("""insert into app_user_roles(user_id,role_id,created_at)
                         values(:i,:id,now())"""),
                    dict(i=uid, id=rid),
                )
            for store in job.STORES:
                s.execute(
                    text("""insert into app_role_data_scopes(
                role_id,scope_type,scope_value,created_at)
                         values(:id,'store',:v,now())"""),
                    dict(id=rid, v=store),
                )
            s.execute(
                text("""insert into app_role_data_scopes(
                role_id,scope_type,scope_value,created_at)
                         values(:id,'source_account','*',now())"""),
                dict(id=rid),
            )


def state(engine):
    with engine.connect() as c:
        return {
            k: c.execute(text("select * from " + k + " order by 1,2,3")).all()
            for k in ("app_users", "app_user_roles", "app_role_permissions", "app_role_data_scopes")
        }


def check_all(engine):
    def run(mode):
        return job.run(engine, mode)

    def change(sql):
        with engine.begin() as c:
            c.execute(text(sql), dict(role=job.ROLE))

    def reject(mode, reason):
        try:
            run(mode)
        except job.Blocked as exc:
            assert str(exc) == reason
        else:
            raise AssertionError("unexpected success")

    before = state(engine)
    assert len(run("preview")["add"]) == 6
    assert not run("rollback")["changed"]
    assert before == state(engine)
    with patch.object(
        job.RbacRepository, "append_audit_event", side_effect=RuntimeError("synthetic")
    ):
        try:
            run("apply")
        except RuntimeError as exc:
            assert str(exc) == "synthetic"
        else:
            raise AssertionError("expected failure")
    assert state(engine) == before and run("preview")["version"] == 1
    with ThreadPoolExecutor(2) as pool:
        assert sorted(r["changed"] for r in pool.map(run, ["apply", "apply"])) == [False, True]
    assert not run("preview")["add"]
    with engine.connect() as c:
        for uid in [41, 45, 99]:
            keys = set(
                c.scalars(
                    text("""
                select permission_key from app_role_permissions p join app_user_roles u
                on u.role_id=p.role_id where u.user_id=:uid
            """),
                    {"uid": uid},
                )
            )
            assert keys == (job.REQUIRED if uid == 99 else job.REQUIRED | job.ACTIONS)
    assert len(run("rollback")["remove"]) == 6
    assert not run("rollback")["changed"]
    assert before == state(engine)
    change("update app_users set is_active=0 where id=45")
    reject("apply", "members")
    change("update app_users set is_active=1 where id=45")
    change("update app_role_data_scopes set scope_value='other' where scope_type='source_account'")
    reject("apply", "scopes")
    change("update app_role_data_scopes set scope_value='*' where scope_type='source_account'")
    change("""insert into app_role_permissions(role_id,permission_key,created_at)
          select id,'action:pmc:wfs-pending-packing:print',now()
          from app_roles where role_key=:role""")
    preserved = state(engine)
    assert len(run("apply")["add"]) == 5
    assert len(run("rollback")["remove"]) == 5
    assert preserved == state(engine)
    run("apply")
    change("update app_roles set version=version+1 where role_key=:role")
    reject("rollback", "role changed after grant")
    with engine.connect() as c:
        assert (
            c.scalar(
                text("select count(*) from iam_audit_events where event_type like 'rbac.521.%'")
            )
            == 5
        )
    print(
        "PASS concurrency, six actions, scope preservation, atomic rollback, drift, partial grants"
    )


if __name__ == "__main__":
    url = get_database_url()
    if (
        not __debug__
        or get_settings().app_env.value != "test"
        or url.host != "db"
        or url.database != "rollout521_test"
    ):
        raise RuntimeError("Disposable rollout521_test only")
    engine = create_engine(url)
    {"seed": seed, "check": check_all}[sys.argv[1]](engine)
