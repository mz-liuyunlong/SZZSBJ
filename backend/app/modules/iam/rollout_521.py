"""One approved release step for #521. No API, startup hook or business jobs."""

import argparse
import json
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_database_url, get_settings
from app.modules.iam.rbac_repository import RbacRepository

ROLE = "custom_1796970906139"
HEAD = "20261225_0148_permissions_only"
PREFIX = "action:pmc:wfs-pending-packing:"
ACTIONS = {PREFIX + key for key in ("batch", "retry", "reconcile", "labels", "download", "print")}
REQUIRED = {"page:pmc:wfs-pending-packing:view", PREFIX + "create"}
MEMBERS = [41, 45]
STORES = {
    "110711149541688320",
    "110704872940532224",
    "110711146247224320",
    "110711149920800256",
    "110687423514268160",
    "110687427724845056",
    "110687428693128704",
    "110689966555011584",
    "110704863834580480",
}
APPLY = "rbac.521.apply"
UNDO = "rbac.521.rollback"


class Blocked(Exception):
    pass


def check(condition, reason):
    if not condition:
        raise Blocked(reason)


def snapshot(session, write):
    check(
        session.scalars(text("select version_num from alembic_version")).all() == [HEAD], "revision"
    )
    if write:
        # Hold membership and scope stable until the audit and the grants commit.
        session.execute(
            text("""LOCK TABLE app_user_roles, app_role_data_scopes,
        app_user_data_scopes, app_user_data_scope_denials, app_permissions IN SHARE MODE""")
        )
    row = session.execute(
        text(
            "select id,name,version,is_system from app_roles where role_key=:role"
            + (" for update" if write else "")
        ),
        {"role": ROLE},
    ).one_or_none()
    check(row is not None and row.name == "中台" and not row.is_system, "role")
    params = {"id": row.id}
    members = session.execute(
        text(
            """
        select u.id,u.is_active,u.is_super_admin from app_users u
        join app_user_roles ur on ur.user_id=u.id where ur.role_id=:id order by u.id
        """
            + (" for share of u" if write else "")
        ),
        params,
    ).all()
    check(members == [(uid, 1, 0) for uid in MEMBERS], "members")
    scopes = session.execute(
        text("""
        select scope_type,scope_value from app_role_data_scopes
        where role_id=:id and scope_type in ('store','source_account')
    """),
        params,
    ).all()
    check(set(scopes) == {("store", v) for v in STORES} | {("source_account", "*")}, "scopes")
    check(
        not session.scalar(
            text("""
        select 1 from (select user_id,scope_type from app_user_data_scopes
          union all select user_id,scope_type from app_user_data_scope_denials) t
        where user_id=any(:uids) and scope_type in ('store','source_account') limit 1
    """),
            {"uids": MEMBERS},
        ),
        "personal scope",
    )
    enabled = set(
        session.scalars(
            text("""
        select permission_key from app_permissions where is_active
          and page_key='pmc_wfs_pending_packing' and permission_key=any(:keys)
    """),
            {"keys": sorted(REQUIRED | ACTIONS)},
        )
    )
    check(enabled == REQUIRED | ACTIONS, "catalog")
    grants = set(
        session.scalars(
            text("select permission_key from app_role_permissions where role_id=:id"), params
        )
    )
    check(REQUIRED <= grants, "missing page or create")
    return row, grants


def run(engine, mode):
    check(mode in ("preview", "apply", "rollback"), "mode")
    write = mode != "preview"
    with Session(engine) as session, session.begin():
        if not write:
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL lock_timeout='3s'"))
        session.execute(text("SET LOCAL statement_timeout='10s'"))
        row, grants = snapshot(session, write)
        last = session.execute(
            text("""
            select event_type,after_json from iam_audit_events
            where target_type='role' and target_key=:role and event_type in (:apply,:undo)
            order by created_at desc,id desc limit 1
        """),
            {"role": ROLE, "apply": APPLY, "undo": UNDO},
        ).one_or_none()
        pending = sorted(ACTIONS - grants)
        undo = mode == "rollback"
        owned = last is not None and last.event_type == APPLY
        delta = pending
        if owned:
            record = last.after_json
            check(
                record["id"] == str(row.id)
                and record["version"] == row.version
                and record["keys"] == sorted(grants),
                "role changed after grant",
            )
            delta = record["added"] if undo else []
            check(set(delta) <= ACTIONS and set(delta) <= grants, "audit mismatch")
        elif undo:
            delta = []
        result = dict(
            mode=mode,
            role=ROLE,
            members=MEMBERS,
            stores=len(STORES),
            version=row.version,
            add=[] if undo else delta,
            remove=delta if undo else [],
            changed=False,
        )
        if not write or not delta:
            return result
        if undo:
            count = session.execute(
                text("""
                delete from app_role_permissions where role_id=:id and permission_key=any(:keys)
            """),
                {"id": row.id, "keys": delta},
            ).rowcount
            check(count == len(delta), "rollback mismatch")
        else:
            for key in delta:
                session.execute(
                    text("""
                    insert into app_role_permissions(role_id,permission_key,created_at)
                    values(:id,:key,now())
                """),
                    {"id": row.id, "key": key},
                )
        session.execute(
            text("""
            update app_roles set version=version+1,updated_at=now() where id=:id
        """),
            {"id": row.id},
        )
        updated, actual = snapshot(session, write)
        expected = grants - set(delta) if undo else grants | set(delta)
        check(actual == expected and updated.version == row.version + 1, "verification")
        request_id = str(uuid4())
        RbacRepository(session).append_audit_event(
            actor_user_id=None,
            event_type=UNDO if undo else APPLY,
            target_type="role",
            target_key=ROLE,
            before=dict(id=str(row.id), version=row.version, keys=sorted(grants)),
            after=dict(
                id=str(row.id),
                version=updated.version,
                keys=sorted(actual),
                added=result["add"],
                removed=result["remove"],
                members=MEMBERS,
            ),
            request_id=request_id,
            request_ip=None,
            user_agent="release/521",
        )
        return result | dict(changed=True, version=updated.version, request_id=request_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode", choices=["preview", "apply", "rollback"], nargs="?", default="preview"
    )
    parser.add_argument("--target", required=True, choices=["test", "staging", "production"])
    args = parser.parse_args()
    settings = get_settings()
    if args.target != settings.app_env.value:
        parser.error("environment mismatch")
    url = get_database_url(settings)
    if (args.target == "production") != (url.database == "szzsbj_app"):
        parser.error("database mismatch")
    engine = create_engine(url, hide_parameters=True)
    try:
        print(json.dumps(run(engine, args.mode), sort_keys=True))
    except Blocked as exc:
        raise SystemExit(f"BLOCKED {exc}") from None
    except SQLAlchemyError:
        raise SystemExit("BLOCKED database error, check status before retry") from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
