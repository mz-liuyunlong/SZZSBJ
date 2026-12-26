"""Opt-in, rollback-only ADS scope regression on a dedicated migrated test database."""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.ads_billing.reconciliation import authorized_stores
from app.modules.ads_billing.schemas import ADVERTISERS
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.iam.repository import IamRepository


def test_ads_scope_reloads_from_same_session():
    try:
        url = get_test_database_url(Settings())
    except (SettingsError, ValidationError):
        pytest.skip("requires isolated IAM test database")
    if url.database != "iam_policy_test" or url.host not in ("localhost", "127.0.0.1"):
        pytest.skip("requires local iam_policy_test")
    with Session(create_engine(url, hide_parameters=True)) as db:
        assert db.scalar(text("select current_database()")) == "iam_policy_test"
        uid = db.scalar(
            text(
                """
                insert into app_users (username, password_hash, is_active, is_super_admin,
                created_at, updated_at) values ('fixture', 'disabled', 1, 1, now(), now())
                returning id
                """
            )
        )
        digest = uuid4().hex * 2
        db.execute(
            text(
                """
                insert into app_sessions (id, user_id, token_hash, created_at, expires_at)
                values(gen_random_uuid(), :uid, :h, now(), now()+interval '1 hour')
                """
            ),
            dict(uid=uid, h=digest),
        )
        for i, c in enumerate(ADVERTISERS, 100):
            db.execute(
                text(
                    """
                insert into dim_lingxing_stores(id, store_id, store_name, synced_at,
                created_at, updated_at, source_account_ref, platform_code_raw)
                values(gen_random_uuid(), :s, :n, now(), now(), now(), 'primary', 'walmart')
                """
                ),
                dict(s=str(i), n=c + "-test"),
            )
        refs = frozenset(["primary"] + ["ads:" + c for c in ADVERTISERS])

        def actor():
            p = IamRepository(db).get_session_principal(digest)
            return Principal(str(uid), frozenset(p["permission_keys"]), p["is_super_admin"] == 1)

        def count():
            try:
                return len(authorized_stores(db, actor(), refs, None))
            except ApiError as e:
                assert e.status_code == 403
                return 0

        assert not RbacRepository(db).resolve_user_data_scope(
            user_id=uid, scope_type="finance_store"
        )
        assert count() == len(ADVERTISERS)
        db.execute(text("update app_users set is_super_admin=0 where id=:uid"), dict(uid=uid))
        assert count() == 0
        db.execute(
            text(
                """
                insert into app_user_data_scopes(user_id, scope_type, scope_value)
                values(:uid, 'store', '100')
                """
            ),
            dict(uid=uid),
        )
        assert count() == 1
        db.execute(
            text(
                "insert into app_user_data_scope_denials(user_id,scope_type) values(:uid,'store')"
            ),
            dict(uid=uid),
        )
        assert count() == 0
        db.execute(text("update app_users set is_super_admin=1 where id=:uid"), dict(uid=uid))
        assert count() == len(ADVERTISERS)
        db.execute(text("update app_users set is_active=0 where id=:uid"), dict(uid=uid))
        assert IamRepository(db).get_session_principal(digest) is None
        db.rollback()
