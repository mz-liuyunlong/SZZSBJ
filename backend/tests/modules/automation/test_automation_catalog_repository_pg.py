"""Versioned catalog admission against disposable PostgreSQL only."""

from __future__ import annotations

import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.modules.automation.catalog_repository import load_approved_source_catalog
from app.modules.automation.contracts import ContractError, config_hash


def _synthetic_manifest(source_key: str) -> dict:
    field = {
        "label": "Synthetic field",
        "dictionary_ref": "synthetic.dictionary",
        "type": "id",
        "nullable": False,
        "lineage_ref": "synthetic.lineage",
        "owner_ref": "synthetic.owner",
        "sensitivity": "internal",
        "field_permission": "synthetic.read",
    }
    return {
        "schema_version": 1,
        "source_key": source_key,
        "version": 1,
        "lifecycle": "approved",
        "contract_ref": "synthetic.contract",
        "authority_ref": "synthetic.authority",
        "owner_ref": "synthetic.owner",
        "provider_kind": "approved_read_model",
        "adapter_key": "synthetic.adapter",
        "capabilities": ["get_by_keys"],
        "grain": "synthetic_object",
        "identity": ["object_id"],
        "scope_fields": ["scope_id"],
        "source_revision": "revision",
        "as_of": "as_of",
        "fields": [
            {"field_id": "object_id", **field},
            {"field_id": "scope_id", **field},
            {"field_id": "revision", **field},
            {"field_id": "as_of", **{**field, "type": "timestamp", "timezone": "UTC"}},
        ],
        "freshness": {"max_age_seconds": 86400, "timezone": "UTC"},
        "approval_ref": "synthetic.approval",
    }


def _insert_source(
    conn,
    *,
    source_key: str,
    checksum_ok: bool = True,
    publish_state: str = "approved",
) -> None:
    source_id, version_id = uuid4(), uuid4()
    manifest = _synthetic_manifest(source_key)
    conn.execute(
        text("""
            INSERT INTO automation_sources (
                id, source_key, owner_ref, state, contract_ref, created_by, updated_by
            ) VALUES (
                :id, :key, 'synthetic.owner', 'approved', 'synthetic.contract',
                'synthetic.actor', 'synthetic.actor'
            )
        """),
        {"id": source_id, "key": source_key},
    )
    conn.execute(
        text("""
            INSERT INTO automation_source_versions (
                id, source_id, version, manifest, authority_ref, approval_ref,
                publish_state, schema_version, checksum
            ) VALUES (
                :id, :source_id, 1, CAST(:manifest AS jsonb), 'synthetic.authority',
                'synthetic.approval', :publish_state, 1, :checksum
            )
        """),
        {
            "id": version_id,
            "source_id": source_id,
            "manifest": json.dumps(manifest),
            "publish_state": publish_state,
            "checksum": config_hash(manifest) if checksum_ok else "synthetic.bad.checksum",
        },
    )
    conn.execute(
        text("UPDATE automation_sources SET active_version_id = :version WHERE id = :source"),
        {"version": version_id, "source": source_id},
    )


def test_catalog_requires_persisted_active_version_hash_allowlist_and_approval() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing catalog test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    key = f"synthetic.catalog.{uuid4().hex}"
    bad_key = f"synthetic.catalog.{uuid4().hex}"
    candidate_key = f"synthetic.catalog.{uuid4().hex}"
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            _insert_source(conn, source_key=key)
            session = Session(bind=conn)
            args = {
                "adapter_allowlist": frozenset({"synthetic.adapter"}),
                "source_keys": frozenset({key}),
            }
            with pytest.raises(ContractError, match="APPROVAL_VERIFIER_REQUIRED"):
                load_approved_source_catalog(session, **args, verify_approval=None)
            with pytest.raises(ContractError, match="SOURCE_NOT_APPROVED"):
                load_approved_source_catalog(session, **args, verify_approval=lambda _: False)
            with pytest.raises(ContractError, match="ADAPTER_NOT_ALLOWLISTED"):
                load_approved_source_catalog(
                    session,
                    source_keys=frozenset({key}),
                    adapter_allowlist=frozenset(),
                    verify_approval=lambda _: True,
                )
            snapshot = load_approved_source_catalog(session, **args, verify_approval=lambda _: True)
            assert snapshot.source(key, 1).adapter_key == "synthetic.adapter"
            with pytest.raises(ContractError, match="CAPABILITY_NOT_READY"):
                load_approved_source_catalog(
                    session,
                    **{**args, "source_keys": frozenset({"synthetic.missing"})},
                    verify_approval=lambda _: True,
                )
            _insert_source(conn, source_key=bad_key, checksum_ok=False)
            with pytest.raises(ContractError, match="SOURCE_VERSION_CONTRACT_MISMATCH"):
                load_approved_source_catalog(
                    session,
                    **{**args, "source_keys": frozenset({bad_key})},
                    verify_approval=lambda _: True,
                )
            _insert_source(conn, source_key=candidate_key, publish_state="candidate")
            with pytest.raises(ContractError, match="SOURCE_NOT_APPROVED"):
                load_approved_source_catalog(
                    session,
                    **{**args, "source_keys": frozenset({candidate_key})},
                    verify_approval=lambda _: True,
                )
            conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_sources WHERE source_key = :key"),
                    {"key": key},
                )
                == 0
            )
    finally:
        engine.dispose()
