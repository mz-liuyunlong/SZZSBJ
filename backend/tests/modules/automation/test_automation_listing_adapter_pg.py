"""B01 adapter acceptance against disposable PostgreSQL and synthetic approvals only."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.automation import authorization
from app.modules.automation.catalog import build_catalog_snapshot
from app.modules.automation.listing_adapter import ListingReadAdapter
from app.modules.automation.manifest import SourceManifest
from app.modules.automation.provider_sdk import AdapterBinding, ProviderReader
from app.modules.data_pages.automation_listing_source import LISTING_VIEW_PERMISSION
from app.modules.iam.permission_catalog_v2 import action_permission_key


def _manifest() -> SourceManifest:
    base = {
        "label": "Synthetic",
        "dictionary_ref": "synthetic.dictionary",
        "lineage_ref": "synthetic.lineage",
        "owner_ref": "synthetic.owner",
        "sensitivity": "internal",
        "field_permission": LISTING_VIEW_PERMISSION,
    }

    def field(name: str, kind: str, nullable: bool = False) -> dict:
        item = {"field_id": name, "type": kind, "nullable": nullable, **base}
        if nullable:
            item["null_semantics"] = "synthetic.missing"
        if kind == "timestamp":
            item["timezone"] = "UTC"
        return item

    return SourceManifest.model_validate(
        {
            "schema_version": 1,
            "source_key": "synthetic.listing",
            "version": 1,
            "lifecycle": "approved",
            "contract_ref": "synthetic.contract",
            "authority_ref": "synthetic.authority",
            "owner_ref": "synthetic.owner",
            "provider_kind": "approved_read_model",
            "adapter_key": "synthetic.listing_adapter",
            "capabilities": ["scan", "get_by_keys"],
            "grain": "listing",
            "identity": ["store_id", "item_id"],
            "scope_fields": ["source_account_ref"],
            "source_revision": "snapshot_revision",
            "as_of": "calculated_at",
            "fields": [
                field("source_account_ref", "id"),
                field("store_id", "id"),
                field("item_id", "id"),
                field("snapshot_revision", "id"),
                field("listing_status", "string", nullable=True),
                field("wfs_available_quantity", "decimal", nullable=True),
                field("calculated_at", "timestamp"),
            ],
            "freshness": {"max_age_seconds": 86400, "timezone": "UTC"},
            "limits": {"max_page": 1, "max_scan": 3, "timeout_seconds": 3},
            "approval_ref": "synthetic.approval",
        }
    )


def test_listing_adapter_scans_only_approved_fields_under_current_account_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing B01 adapter test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    account = f"synthetic-adapter-{uuid4().hex}"
    other = f"synthetic-adapter-{uuid4().hex}"
    t0 = datetime(2026, 1, 15, tzinfo=UTC)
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
    catalog = build_catalog_snapshot(
        [],
        [_manifest()],
        implementation_allowlist={},
        adapter_allowlist=frozenset({"synthetic.listing_adapter"}),
        verify_approval=lambda _: True,  # Synthetic test double; never a live approval.
    )
    reader = ProviderReader(
        engine=engine,
        catalog=catalog,
        bindings={
            "synthetic.listing_adapter": AdapterBinding(
                ListingReadAdapter(), LISTING_VIEW_PERMISSION
            )
        },
    )
    try:
        with engine.begin() as conn:
            for owner, item, quantity in (
                (account, "synthetic-a", Decimal("2")),
                (account, "synthetic-b", None),
                (other, "synthetic-c", Decimal("9")),
            ):
                conn.execute(
                    text("""
                        INSERT INTO mart_listing_management_current (
                            id, source_account_ref, store_id, item_id, listing_status,
                            wfs_available_quantity, calculated_at, created_at, updated_at,
                            sales_7d, sales_14d, sales_30d, title
                        ) VALUES (
                            :id, :account, 'synthetic-store', :item, 'active',
                            :quantity, :at, :at, :at, 0, 0, 0, 'synthetic private title'
                        )
                    """),
                    {"id": uuid4(), "account": owner, "item": item, "quantity": quantity, "at": t0},
                )
        principal = Principal("1", frozenset(permissions))
        args = dict(
            principal=principal,
            source_key="synthetic.listing",
            version=1,
            source_account_ref=account,
            fields=frozenset({"listing_status", "wfs_available_quantity"}),
            as_of=t0 + timedelta(hours=1),
        )
        records = reader.scan_snapshot(**args, max_records=3)
        assert [record.object_key for record in records] == [
            ("synthetic-store", "synthetic-a"),
            ("synthetic-store", "synthetic-b"),
        ]
        assert [record.values["wfs_available_quantity"] for record in records] == [
            Decimal("2"),
            None,
        ]
        assert all(set(record.values) == set(args["fields"]) for record in records)
        assert all(record.scope_key == account for record in records)
        assert reader.get_by_keys(
            **args,
            keys=(("synthetic-store", "synthetic-b"),),
        ) == (records[1],)
        with pytest.raises(ApiError):
            reader.scan_snapshot(**{**args, "source_account_ref": other}, max_records=3)
        with engine.begin() as conn:
            conn.execute(
                text("""
                    UPDATE mart_listing_management_current
                    SET wfs_available_quantity = 3
                    WHERE source_account_ref = :account AND item_id = 'synthetic-a'
                """),
                {"account": account},
            )
        revised = reader.get_by_keys(
            **args,
            keys=(("synthetic-store", "synthetic-a"),),
        )[0]
        assert revised.source_revision != records[0].source_revision
        assert revised.as_of == records[0].as_of  # Fingerprint is not a sync event clock.
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("""
                    DELETE FROM mart_listing_management_current
                    WHERE source_account_ref IN (:account, :other)
                """),
                {"account": account, "other": other},
            )
        engine.dispose()
