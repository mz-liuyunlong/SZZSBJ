"""Window identity and rollback against a disposable PostgreSQL database only."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError
from app.modules.automation.window_repository import (
    add_aggregation_member,
    freeze_aggregation_window,
    open_aggregation_window,
)


def test_window_requires_live_rule_channel_and_preserves_identity() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing window test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    rule_id, version_id, channel_id = uuid4(), uuid4(), uuid4()
    start = datetime(2026, 1, 15, tzinfo=UTC)
    params = {
        "rule_version_id": version_id,
        "epoch": 1,
        "action_key": "synthetic.action",
        "recipient_key": "synthetic.recipient",
        "channel_id": channel_id,
        "scope_key": "synthetic.scope",
        "group_key": "synthetic.group",
        "window_start": start,
        "window_end": start + timedelta(minutes=30),
    }
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            session = Session(bind=conn)
            conn.execute(
                text("""
                    INSERT INTO automation_rules (
                        id, rule_key, name, owner_ref, status, activation_epoch,
                        created_by, updated_by
                    ) VALUES (
                        :id, :key, 'synthetic rule', 'synthetic owner', 'draft', 1,
                        'synthetic actor', 'synthetic actor'
                    )
                """),
                {"id": rule_id, "key": f"synthetic.window.{rule_id.hex}"},
            )
            conn.execute(
                text("""
                    INSERT INTO automation_rule_versions (
                        id, rule_id, version, definition, dependency_lock,
                        scope_snapshot, config_hash, schema_version, validation_result
                    ) VALUES (
                        :id, :rule_id, 1, '{}'::jsonb, '{}'::jsonb,
                        '{}'::jsonb, 'synthetic hash', 1, '{}'::jsonb
                    )
                """),
                {"id": version_id, "rule_id": rule_id},
            )
            conn.execute(
                text("""
                    INSERT INTO automation_channels (
                        id, channel_key, adapter_key, adapter_version,
                        app_scope_ref, enabled, readiness, created_by, updated_by
                    ) VALUES (
                        :id, 'synthetic', 'synthetic', 1, 'synthetic-app',
                        false, 'ready', 'synthetic actor', 'synthetic actor'
                    )
                """),
                {"id": channel_id},
            )
            assert open_aggregation_window(session, **params) is None
            conn.execute(
                text("""
                    INSERT INTO automation_settings (
                        id, singleton_key, runtime_enabled,
                        global_outbound_enabled, created_by, updated_by
                    ) VALUES (:id, 'global', true, false, 'synthetic', 'synthetic')
                """),
                {"id": uuid4()},
            )
            assert open_aggregation_window(session, **params) is None
            conn.execute(
                text(
                    "UPDATE automation_rules SET status = 'active', "
                    "published_version_id = :version_id WHERE id = :rule_id"
                ),
                {"version_id": version_id, "rule_id": rule_id},
            )
            assert open_aggregation_window(session, **params) is None
            conn.execute(
                text("UPDATE automation_channels SET enabled = true WHERE id = :id"),
                {"id": channel_id},
            )
            with pytest.raises(ContractError, match="INVALID_AGGREGATION_WINDOW"):
                open_aggregation_window(session, **{**params, "window_end": params["window_start"]})
            window_id = open_aggregation_window(session, **params)
            assert window_id is not None
            assert open_aggregation_window(session, **params) == window_id
            assert conn.scalar(text("SELECT count(*) FROM automation_aggregation_windows")) == 1
            with pytest.raises(ContractError, match="AGGREGATION_WINDOW_IDENTITY_CONFLICT"):
                open_aggregation_window(
                    session,
                    **{**params, "window_end": start + timedelta(minutes=45)},
                )
            with pytest.raises(ContractError, match="AGGREGATION_WINDOW_EMPTY"):
                freeze_aggregation_window(session, window_id=window_id)
            member = {
                "window_id": window_id,
                "occurrence_key": "synthetic.occurrence",
                "member_key": "synthetic.member",
                "source_scope_key": params["scope_key"],
                "source_revision": "synthetic.revision.1",
            }
            with pytest.raises(ContractError, match="AGGREGATION_MEMBER_SCOPE_MISMATCH"):
                add_aggregation_member(session, **{**member, "source_scope_key": "synthetic.other"})
            assert add_aggregation_member(session, **member)
            assert not add_aggregation_member(session, **member)
            with pytest.raises(ContractError, match="AGGREGATION_MEMBER_IDENTITY_CONFLICT"):
                add_aggregation_member(
                    session, **{**member, "source_revision": "synthetic.revision.2"}
                )
            manifest = freeze_aggregation_window(session, window_id=window_id)
            assert len(manifest) == 64
            assert conn.execute(
                text("""
                    SELECT status, freeze_revision, manifest_hash
                    FROM automation_aggregation_windows WHERE id = :id
                """),
                {"id": window_id},
            ).one() == ("FROZEN", 1, manifest)
            with pytest.raises(ContractError, match="AGGREGATION_WINDOW_NOT_OPEN"):
                add_aggregation_member(session, **{**member, "member_key": "synthetic.new"})
            with pytest.raises(ContractError, match="AGGREGATION_WINDOW_NOT_OPEN"):
                open_aggregation_window(session, **params)
            conn.rollback()
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM automation_aggregation_windows")) == 0
    finally:
        engine.dispose()
