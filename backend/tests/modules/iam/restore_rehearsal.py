"""Authenticated HTTP checks on a disposable copy of the synthetic grant rehearsal."""

from secrets import token_urlsafe
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.core.config import get_database_url, get_settings
from app.main import create_app
from app.modules.iam.security import hash_password

BASE = "/api/finance/cashflow"
PAGE = "page:finance:cash-flow:view"
PREFIX = "action:finance:cash-flow:journal-"


def main():
    url = get_database_url()
    if (
        not __debug__
        or get_settings().app_env.value != "test"
        or url.host != "db"
        or url.database != "restore_http_test"
    ):
        raise RuntimeError("Requires disposable restore_http_test")
    db = create_engine(url, hide_parameters=True)
    secret = token_urlsafe(30)
    with db.begin() as c:
        assert c.scalar(text("select count(*) from app_users")) == 23
        assert (
            c.scalar(text("select count(*) from app_users where username like 'fixture_%'")) == 23
        )
        c.execute(
            text("update app_users set password_hash=:h where id in (9000,9004)"),
            {"h": hash_password(secret)},
        )
        c.execute(text("delete from app_user_roles where user_id in (9000,9004)"))
        c.execute(
            text(
                "insert into app_user_roles(user_id,role_id,created_at) "
                "select 9004,id,now() from app_roles where role_key='sample'"
            )
        )
        role = c.scalar(text("select id from app_roles where role_key='sample'"))
        assert role
        c.execute(
            text(
                "insert into app_role_data_scopes(role_id,scope_type,scope_value,created_at) "
                "values(:r,'cash_account','T00',now())"
            ),
            {"r": role},
        )

    def assign(*keys):
        with db.begin() as c:
            c.execute(text("delete from app_role_permissions where role_id=:r"), {"r": role})
            for key in keys:
                c.execute(
                    text(
                        "insert into app_role_permissions(role_id,permission_key,created_at) "
                        "values(:r,:k,now())"
                    ),
                    {"r": role, "k": key},
                )

    client = TestClient(create_app())

    def login(name):
        response = client.post("/api/auth/login", json={"username": name, "password": secret})
        assert response.status_code == 200, response.status_code
        return {"Authorization": "Bearer " + response.json()["data"]["access_token"]}

    root = login("fixture_0")
    plain = login("fixture_4")
    assert client.get("/api/auth/me", headers=root).json()["data"]["is_super_admin"]
    rows = client.get(BASE + "/lines", headers=root).json()["data"]["items"]
    row = next(r for r in rows if r["stage"] == "todo")
    uid = row["line_uid"]
    version = row["version"]

    def event(who, kind, status=200, **payload):
        nonlocal version
        r = client.post(
            BASE + "/lines/" + uid + "/events",
            headers=who,
            json=dict(
                kind=kind,
                expected_version=version,
                reason="synthetic",
                payload=payload,
                idempotency_key=str(uuid4()),
            ),
        )
        assert r.status_code == status, (kind, r.status_code, r.json().get("error"))
        if status == 200:
            version = r.json()["data"]["version"]
            return r.json()["data"]["stage"]

    event({}, "exclude", 401)
    assign(PAGE)
    event(plain, "exclude", 403)
    assign(PREFIX + "exclude")
    event(plain, "exclude", 403)
    assign(PAGE, PREFIX + "exclude")
    event(plain, "exclude", amount="2.3456")
    event(plain, "unexclude", 403)
    assign(PAGE, PREFIX + "unexclude")
    event(plain, "unexclude")
    event(plain, "exclude", 403)
    for kind, stage in [
        ("review1_pass", "ok1"),
        ("review2_pass", "ok2"),
        ("review2_undo", "ok1"),
        ("review1_undo", "todo"),
        ("exclude", "todo"),
        ("unexclude", "todo"),
        ("review1_reject", "rej1"),
        ("review1_undo", "todo"),
        ("review1_pass", "ok1"),
        ("review2_reject", "rej2"),
        ("review2_undo", "ok1"),
        ("review2_pass", "ok2"),
    ]:
        assert event(root, kind) == stage
    for who, status in [(plain, 403), (root, 200)]:
        result = client.post(BASE + "/exports", headers=who, json={"versions": {uid: version}})
        assert result.status_code == status, result.status_code
    assert (
        client.post(
            BASE + "/exports", headers=root, json={"versions": {uid: version - 1}}
        ).status_code
        == 409
    )
    assert event(root, "exclude") == "todo"
    event(root, "unexclude")
    with db.connect() as c:
        assert (
            c.scalar(
                text(
                    "select count(*) from iam_audit_events "
                    "where event_type='journal.export.authorized'"
                )
            )
            == 1
        )
    print(
        "PASS HTTP root, grants, revocation, stages, export and audit",
        version,
    )


if __name__ == "__main__":
    main()
