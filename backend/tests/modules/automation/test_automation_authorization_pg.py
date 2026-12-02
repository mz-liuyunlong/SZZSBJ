"""Current IAM grant revocation against a disposable PostgreSQL database."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.automation import authorization
from app.modules.iam.permission_catalog_v2 import action_permission_key

VIEW = action_permission_key("settings_business_config", "automation-view")
SOURCE = "page:products:listing-management:view"


def test_persisted_role_revocation_denies_existing_principal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing IAM test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    role_id = uuid4()
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            user_id = int(conn.scalar(text("SELECT COALESCE(MAX(id), 0) + 1 FROM app_users")))
            for key in (VIEW, SOURCE):
                conn.execute(
                    text("""
                        INSERT INTO app_permissions (
                            permission_key, name, group_key, permission_type,
                            risk_level, sort_order, is_active, created_at, updated_at
                        ) VALUES (:key, :key, 'synthetic', 'legacy',
                                  'normal', 0, true, now(), now())
                        ON CONFLICT (permission_key) DO NOTHING
                    """),
                    {"key": key},
                )
            conn.execute(
                text("""
                    INSERT INTO app_roles (
                        id, role_key, name, is_system, created_at, updated_at, version
                    ) VALUES (:id, :key, 'Synthetic automation role',
                              0, now(), now(), 1)
                """),
                {"id": role_id, "key": f"synthetic-automation-{role_id.hex}"},
            )
            conn.execute(
                text("""
                    INSERT INTO app_users (
                        id, username, password_hash, is_active, is_super_admin,
                        display_name, created_at, updated_at
                    ) VALUES (:id, :name, 'synthetic-disabled-login', 1, 0,
                              'Synthetic automation user', now(), now())
                """),
                {"id": user_id, "name": f"synthetic-automation-{role_id.hex}"},
            )
            conn.execute(
                text("""
                    INSERT INTO app_user_roles (user_id, role_id, created_at)
                    VALUES (:user_id, :role_id, now())
                """),
                {"user_id": user_id, "role_id": role_id},
            )
            for key in (VIEW, SOURCE):
                conn.execute(
                    text("""
                        INSERT INTO app_role_permissions (role_id, permission_key, created_at)
                        VALUES (:role_id, :key, now())
                    """),
                    {"role_id": role_id, "key": key},
                )
            monkeypatch.setattr(
                authorization,
                "require_source_account_scope",
                lambda _principal, _provider, _session: frozenset({"synthetic-account"}),
            )
            principal = Principal(str(user_id), frozenset({VIEW, SOURCE}))

            def check() -> None:
                authorization.require_automation_access(
                    session=Session(bind=conn),
                    principal=principal,
                    action="view",
                    source_permission_key=SOURCE,
                    source_account_ref="synthetic-account",
                )

            check()
            conn.execute(
                text("""
                    DELETE FROM app_role_permissions
                    WHERE role_id = :role_id AND permission_key = :key
                """),
                {"role_id": role_id, "key": SOURCE},
            )
            with pytest.raises(ApiError):
                check()
            conn.rollback()
    finally:
        engine.dispose()
