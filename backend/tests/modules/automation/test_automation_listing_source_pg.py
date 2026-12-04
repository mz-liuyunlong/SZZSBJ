"""B01 Listing reads use only the approved current MART columns and IAM account scope."""

from __future__ import annotations

import os
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.automation import authorization
from app.modules.automation.contracts import ContractError
from app.modules.automation.listing_preview import preview_listing_condition
from app.modules.data_pages.automation_listing_source import (
    LISTING_VIEW_PERMISSION,
    get_listing_snapshots_by_keys,
    scan_listing_snapshots,
)
from app.modules.iam.permission_catalog_v2 import action_permission_key


def test_listing_snapshot_is_scoped_paginated_and_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing B01 test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    preview = action_permission_key("settings_business_config", "automation-preview")
    permissions = {preview, LISTING_VIEW_PERMISSION}
    iam = MagicMock()
    iam.get_user.return_value = {"is_active": 1, "is_super_admin": 0}
    iam.user_role_keys.return_value = ("synthetic-role",)
    iam.permissions_for_roles.return_value = permissions
    monkeypatch.setattr(authorization, "RbacRepository", lambda _session: iam)
    monkeypatch.setattr(
        authorization,
        "require_source_account_scope",
        lambda _principal, _provider, _session: frozenset({"synthetic-account-a"}),
    )
    principal = Principal("1", frozenset(permissions))
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            for account, store, item, status, quantity in (
                ("synthetic-account-a", "store-a", "item-a", "active", Decimal("2")),
                ("synthetic-account-a", "store-b", "item-b", None, None),
                ("synthetic-account-b", "store-c", "item-c", "active", Decimal("9")),
            ):
                conn.execute(
                    text("""
                        INSERT INTO mart_listing_management_current (
                            id, source_account_ref, store_id, item_id, listing_status,
                            wfs_available_quantity, calculated_at, created_at, updated_at,
                            sales_7d, sales_14d, sales_30d, title
                        ) VALUES (
                            :id, :account, :store, :item, :status, :quantity,
                            now(), now(), now(), 0, 0, 0, 'synthetic private title'
                        )
                    """),
                    {
                        "id": uuid4(),
                        "account": account,
                        "store": store,
                        "item": item,
                        "status": status,
                        "quantity": quantity,
                    },
                )
            session = Session(bind=conn)
            first = scan_listing_snapshots(
                session, principal=principal, source_account_ref="synthetic-account-a", limit=1
            )
            assert len(first.rows) == 1
            assert first.rows[0].wfs_available_quantity == Decimal("2")
            assert not hasattr(first.rows[0], "title")
            assert first.next_cursor == ("store-a", "item-a")
            second = scan_listing_snapshots(
                session,
                principal=principal,
                source_account_ref="synthetic-account-a",
                limit=1,
                after=first.next_cursor,
            )
            assert len(second.rows) == 1 and second.next_cursor is None
            assert second.rows[0].listing_status is None
            assert second.rows[0].wfs_available_quantity is None
            assert (
                get_listing_snapshots_by_keys(
                    session,
                    principal=principal,
                    source_account_ref="synthetic-account-a",
                    keys=(("store-b", "item-b"), ("store-c", "item-c")),
                )
                == second.rows
            )
            with pytest.raises(ApiError):
                scan_listing_snapshots(
                    session, principal=principal, source_account_ref="synthetic-account-b"
                )
            with pytest.raises(ContractError, match="INVALID_LISTING_PAGE"):
                scan_listing_snapshots(
                    session,
                    principal=principal,
                    source_account_ref="synthetic-account-a",
                    limit=501,
                )
            with pytest.raises(ContractError, match="INVALID_LISTING_PAGE"):
                scan_listing_snapshots(
                    session,
                    principal=principal,
                    source_account_ref="x" * 129,
                )
            with pytest.raises(ContractError, match="INVALID_LISTING_KEYS"):
                get_listing_snapshots_by_keys(
                    session,
                    principal=principal,
                    source_account_ref="synthetic-account-a",
                    keys=(("store-a", "x" * 129),),
                )
            conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM mart_listing_management_current
                    WHERE source_account_ref LIKE 'synthetic-account-%'
                """)
                )
                == 0
            )
    finally:
        engine.dispose()


def test_listing_condition_preview_uses_real_read_only_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing B01 preview test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    account = f"synthetic-preview-{uuid4().hex}"
    permissions = {
        action_permission_key("settings_business_config", "automation-preview"),
        LISTING_VIEW_PERMISSION,
    }
    iam = MagicMock()
    iam.get_user.return_value = {"is_active": 1, "is_super_admin": 0}
    iam.user_role_keys.return_value = ("synthetic-role",)
    iam.permissions_for_roles.return_value = permissions
    monkeypatch.setattr(authorization, "RbacRepository", lambda _session: iam)
    monkeypatch.setattr(
        authorization,
        "require_source_account_scope",
        lambda _principal, _provider, _session: frozenset({account}),
    )
    principal = Principal("1", frozenset(permissions))
    condition = {
        "kind": "compare",
        "op": "gte",
        "left": {"kind": "field", "id": "wfs_available_quantity"},
        "right": {"kind": "literal", "type": "decimal", "value": "1"},
    }
    try:
        with engine.begin() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            for index, quantity in enumerate((Decimal("2"), None)):
                conn.execute(
                    text("""
                        INSERT INTO mart_listing_management_current (
                            id, source_account_ref, store_id, item_id, listing_status,
                            wfs_available_quantity, calculated_at, created_at, updated_at,
                            sales_7d, sales_14d, sales_30d
                        ) VALUES (
                            :id, :account, :store, :item, 'active',
                            :quantity, now(), now(), now(), 0, 0, 0
                        )
                    """),
                    {
                        "id": uuid4(),
                        "account": account,
                        "store": "synthetic-store",
                        "item": f"synthetic-item-{index}",
                        "quantity": quantity,
                    },
                )
        result = preview_listing_condition(
            engine,
            principal=principal,
            source_account_ref=account,
            condition=condition,
        )
        assert (result.scanned, result.matched, result.not_matched, result.unknown) == (
            2,
            1,
            0,
            1,
        )
        with pytest.raises(ContractError, match="LISTING_PREVIEW_SCAN_LIMIT"):
            preview_listing_condition(
                engine,
                principal=principal,
                source_account_ref=account,
                condition=condition,
                max_scan=1,
            )
        with pytest.raises(ApiError):
            preview_listing_condition(
                engine,
                principal=principal,
                source_account_ref="synthetic-other-account",
                condition=condition,
            )

        def attempted_write(session: Session, **_kwargs: object) -> None:
            session.execute(
                text("""
                    UPDATE mart_listing_management_current
                    SET listing_status = 'changed'
                    WHERE source_account_ref = :account
                """),
                {"account": account},
            )

        monkeypatch.setattr(
            "app.modules.automation.listing_preview.scan_listing_snapshots", attempted_write
        )
        with pytest.raises(DBAPIError, match="read-only transaction"):
            preview_listing_condition(
                engine,
                principal=principal,
                source_account_ref=account,
                condition=condition,
            )
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("""
                    SELECT COUNT(*) FROM mart_listing_management_current
                    WHERE source_account_ref = :account
                """),
                    {"account": account},
                )
                == 2
            )
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("""
                    DELETE FROM mart_listing_management_current
                    WHERE source_account_ref = :account
                """),
                {"account": account},
            )
        engine.dispose()
