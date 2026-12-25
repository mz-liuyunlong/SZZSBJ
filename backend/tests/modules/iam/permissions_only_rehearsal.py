"""Real IAM joins on a synthetic account. Only runs on the disposable HTTP rehearsal."""

from pathlib import Path
from runpy import run_path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.core.config import get_database_url, get_settings
from app.modules.iam.global_access import require_global_access
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.iam.rbac_schemas import RbacRoleUpdateRequest
from app.modules.iam.rbac_service import AuditContext, RbacService


def main():
    url = get_database_url()
    if (
        not __debug__
        or get_settings().app_env.value != "test"
        or url.host != "db"
        or url.database != "restore_http_test"
    ):
        raise RuntimeError("Requires disposable restore_http_test")
    engine = create_engine(url)
    with Session(engine) as s:
        assert (
            s.scalar(text("select count(*) from app_users where username like 'fixture_%'")) == 23
        )
        uid = 9004
        assert s.scalar(text("select username from app_users where id=9004")) == "fixture_4"
        role = s.scalar(text("select id from app_roles where role_key='sample'"))
        assert s.scalar(text("select count(*) from app_user_roles where user_id=9004")) == 1
        page = "page:ads:sem-billing:view"
        actor = Principal(str(uid), frozenset({page}))
        check = require_global_access(page)

        def blocked():
            try:
                check(actor, s)
            except ApiError as e:
                assert e.status_code == 403
            else:
                raise AssertionError("scope leak")

        s.execute(text("delete from app_role_data_scopes where role_id=:r"), {"r": role})
        s.execute(
            text(
                "insert into app_role_permissions(role_id,permission_key,created_at) "
                "values(:r,:p,now())"
            ),
            {"r": role, "p": page},
        )
        s.execute(
            text(
                "insert into app_role_data_scopes(role_id,scope_type,"
                "scope_value,created_at) "
                "values(:r,'store','*',now())"
            ),
            {"r": role},
        )
        blocked()
        other = s.scalar(text("select id from app_roles where role_key='finance'"))
        assert other
        s.execute(
            text("insert into app_user_roles(user_id,role_id,created_at) values(9004,:r,now())"),
            {"r": other},
        )
        s.execute(
            text(
                "insert into app_role_data_scopes(role_id,scope_type,"
                "scope_value,created_at) "
                "values(:r,'source_account','*',now()) on conflict do nothing"
            ),
            {"r": other},
        )
        blocked()
        s.execute(
            text(
                "insert into app_role_data_scopes(role_id,scope_type,"
                "scope_value,created_at) "
                "values(:r,'source_account','*',now())"
            ),
            {"r": role},
        )
        assert check(actor, s) == actor
        repo = RbacRepository(s)
        assert "*" in repo.resolve_user_data_scope(user_id=uid, scope_type="store")
        s.execute(
            text("insert into app_user_data_scope_denials(user_id,scope_type) values(9004,'store')")
        )
        blocked()
        assert not repo.resolve_user_data_scope(user_id=uid, scope_type="finance_store")
        assert check(Principal("9000", is_super_admin=True), s).is_super_admin
        s.rollback()
    # Service methods commit. Contain every commit in the outer test transaction.
    with engine.connect() as connection:
        with (
            connection.begin() as transaction,
            Session(connection, join_transaction_mode="create_savepoint") as s,
        ):
            migration = (
                Path(__file__).resolve().parents[3]
                / "alembic/versions/20261225_0148_permissions_only.py"
            )
            keys = {r[0] for r in run_path(str(migration))["ENTRIES"]}
            service = RbacService(s)
            pages = [p for module in service.permission_catalog().modules for p in module.pages]
            published = {item.permission_key for p in pages for item in (p, *p.actions)}
            assert not (keys - published), keys - published
            baseline = sorted(p.permission_key for p in pages if p.permission_key not in keys)
            assert len(baseline) >= 43

            def sample():
                return next(r for r in service.list_roles() if r.role_key == "sample")

            current = sample()

            def save(version, grants):
                return service.update_role(
                    actor=Principal("9000", is_super_admin=True),
                    role_key="sample",
                    payload=RbacRoleUpdateRequest(
                        expected_version=version, permission_keys=sorted(grants)
                    ),
                    audit=AuditContext(),
                )

            before = set(current.permission_keys) | set(baseline)
            saved = save(current.version, before)
            saved = save(saved.version, before | keys)
            assert set(sample().permission_keys) == before | keys
            try:
                save(current.version, before)
            except ApiError as e:
                assert e.status_code == 409
            else:
                raise AssertionError("stale grant accepted")
            save(saved.version, before)
            assert set(sample().permission_keys) == before
            print(
                "PASS grant and revoke",
                len(keys),
                "catalog entries with",
                len(baseline),
                "existing pages",
            )
            transaction.rollback()
    print("PASS role separation, global scopes, personal denial, super administrator, rollback")


if __name__ == "__main__":
    main()
