"""Current grants are re-read at execution. Only test transactions are used."""

from uuid import uuid4

import pytest
from sqlalchemy import text

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.ads_billing.reconciliation import authorized_stores
from app.modules.iam.phase1_access import ACTION, AMOUNT, WFS
from app.modules.wfs_fees.period_read import allowed_stores
from app.modules.wfs_fees.report_sync.backfill import full_pull_allowed
from tests.modules.wfs_fees.test_postgresql import session  # noqa: F401


def test_recheck_and_intersection(session):  # noqa: F811
    uid = 78983114
    rid = uuid4()
    actor = Principal(str(uid), frozenset({WFS, AMOUNT, ACTION + "sync"}))

    def run(sql, **params):
        return session.execute(text(sql), dict(uid=uid, rid=rid, **params))

    run("""insert into app_users(id,username,password_hash,is_active,is_super_admin,
        created_at,updated_at) values (:uid,'synthetic-m8','!',1,0,now(),now())""")
    run("""insert into app_roles(id,role_key,name,is_system,created_at,updated_at)
        values (:rid,'synthetic-m8','synthetic',0,now(),now())""")
    run("insert into app_user_roles(user_id,role_id,created_at) values (:uid,:rid,now())")
    for permission in actor.permissions:
        run(
            """insert into app_role_permissions(role_id,permission_key,created_at)
            values (:rid,:p,now())""",
            p=permission,
        )
    for kind, value in (("source_account", "primary"), ("store", "*")):
        run(
            """insert into app_role_data_scopes(role_id,scope_type,scope_value,created_at)
            values (:rid,:k,:v,now())""",
            k=kind,
            v=value,
        )
    assert full_pull_allowed(session, str(uid), "primary")
    assert not full_pull_allowed(session, str(uid), "secondary")
    run("update app_users set is_active=0 where id=:uid")
    assert not full_pull_allowed(session, str(uid), "primary")
    run("update app_users set is_active=1 where id=:uid")
    run("""insert into app_user_data_scopes(user_id,scope_type,scope_value,created_at)
        values (:uid,'store','8101',now())""")
    assert not full_pull_allowed(session, str(uid), "primary")
    assert allowed_stores(session, actor, []) == ["8101"]
    with pytest.raises(ApiError):
        allowed_stores(session, actor, ["8101", "8102"])
    for source, sid, code in (
        ("primary", "8101", "CN2501"),
        ("primary", "8102", "HK2612"),
        ("secondary", "8103", "CN2501"),
    ):
        run(
            """insert into dim_lingxing_stores
            (id,source_account_ref,platform_code_raw,store_id,store_name,synced_at,created_at,updated_at)
            values(gen_random_uuid(),:src,'walmart',:sid,:name,now(),now(),now())""",
            src=source,
            sid=sid,
            name=code + "-fixture",
        )
    ads = frozenset({"ads:CN2501"})
    assert authorized_stores(session, actor, ads, None, billing_only=True)[0].store_id == "8101"
    with pytest.raises(ApiError):
        authorized_stores(session, actor, ads, None)
    refs = ads | {"primary"}
    assert authorized_stores(session, actor, refs, None)[0].store_id == "8101"
    with pytest.raises(ApiError):
        authorized_stores(session, actor, refs, "HK2612")
    for kind in ("store", "source_account"):
        run("insert into app_user_data_scope_denials(user_id,scope_type) values (:uid,:k)", k=kind)
        with pytest.raises(ApiError):
            allowed_stores(session, actor, [])
        if kind == "store":
            with pytest.raises(ApiError):
                authorized_stores(session, actor, refs, None)
        run("delete from app_user_data_scope_denials where user_id=:uid")
    run("delete from app_user_data_scopes where user_id=:uid")
    assert full_pull_allowed(session, str(uid), "primary")
    run("delete from app_role_permissions where role_id=:rid and permission_key=:k", k=AMOUNT)
    assert not full_pull_allowed(session, str(uid), "primary")

    from app.modules.notification_rules.studio_privacy import permissions

    target = "ou_synthetic_person_m8"
    run("update app_users set feishu_open_id=:t where id=:uid", t=target)
    row = {"origin": "primary", "store_id": "8101", "local_sku": "A", "owner_uid": "B"}
    page = "sales_order_profit"
    assert not permissions(session, target, page, row)
    run("""insert into app_role_permissions(role_id,permission_key,created_at)
        values (:rid,'page:sales:order-profit:view',now())""")
    for kind, value in (("sku", "A"), ("owner", "B")):
        run(
            """insert into app_role_data_scopes(role_id,scope_type,scope_value,created_at)
            values (:rid,:k,:v,now())""",
            k=kind,
            v=value,
        )
    assert permissions(session, target, page, row)[0] == uid
    assert not permissions(session, target, page, dict(row, local_sku="foreign"))
    assert not permissions(session, target, page, dict(row, owner_uid="foreign"))
    assert not permissions(session, target, page, dict(row, origin="secondary"))
    run("update app_users set is_active=0 where id=:uid")
    assert not permissions(session, target, page, row)
