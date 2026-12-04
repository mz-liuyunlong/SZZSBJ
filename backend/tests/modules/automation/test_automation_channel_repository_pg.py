"""Channel CAS and audit on a disposable PostgreSQL database only."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.modules.automation.channel_repository import disable_channel
from app.modules.automation.contracts import ContractError


def test_channel_disable_is_cas_idempotent_audited_and_rolled_back() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing channel test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    channel_id = uuid4()
    command = {
        "channel_id": channel_id,
        "expected_revision": 1,
        "actor_ref": "synthetic.actor",
        "request_id": "synthetic.request",
        "idempotency_key": "synthetic.disable",
    }
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            session = Session(bind=conn)
            conn.execute(
                text("""
                    INSERT INTO automation_channels (
                        id, channel_key, adapter_key, adapter_version,
                        app_scope_ref, enabled, readiness, created_by, updated_by
                    ) VALUES (
                        :id, 'synthetic', 'synthetic', 1, 'synthetic-app',
                        true, 'ready', 'synthetic actor', 'synthetic actor'
                    )
                """),
                {"id": channel_id},
            )
            result = disable_channel(session, **command)
            assert result.revision == 2 and not result.replayed
            replay = disable_channel(session, **command)
            assert replay.revision == 2 and replay.replayed
            with pytest.raises(ContractError, match="IDEMPOTENCY_KEY_CONFLICT"):
                disable_channel(session, **{**command, "expected_revision": 2})
            with pytest.raises(ContractError, match="CHANNEL_REVISION_CONFLICT"):
                disable_channel(session, **{**command, "idempotency_key": "other"})
            with pytest.raises(ContractError, match="CHANNEL_ALREADY_DISABLED"):
                disable_channel(
                    session,
                    **{**command, "expected_revision": 2, "idempotency_key": "other"},
                )
            assert conn.execute(
                text("SELECT enabled, revision FROM automation_channels WHERE id = :id"),
                {"id": channel_id},
            ).one() == (False, 2)
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM automation_audit_events
                    WHERE resource_type = 'channel' AND resource_id = :id
                """),
                    {"id": str(channel_id)},
                )
                == 1
            )
            conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_channels WHERE id = :id"),
                    {"id": channel_id},
                )
                == 0
            )
    finally:
        engine.dispose()


def test_two_administrators_cannot_disable_same_channel_twice() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing channel test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    channel_id = uuid4()
    try:
        with engine.begin() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            conn.execute(
                text("""
                    INSERT INTO automation_channels (
                        id, channel_key, adapter_key, adapter_version,
                        app_scope_ref, enabled, readiness, created_by, updated_by
                    ) VALUES (
                        :id, :key, 'synthetic', 1, 'synthetic-app',
                        true, 'ready', 'synthetic actor', 'synthetic actor'
                    )
                """),
                {"id": channel_id, "key": f"synthetic-{channel_id.hex}"},
            )
        with engine.connect() as first, engine.connect() as second:
            assert (
                disable_channel(
                    Session(bind=first),
                    channel_id=channel_id,
                    expected_revision=1,
                    actor_ref="synthetic.first",
                    request_id="synthetic.first",
                    idempotency_key="synthetic.first",
                ).revision
                == 2
            )
            second.execute(text("SET LOCAL lock_timeout = '200ms'"))
            with pytest.raises(OperationalError) as exc:
                disable_channel(
                    Session(bind=second),
                    channel_id=channel_id,
                    expected_revision=1,
                    actor_ref="synthetic.second",
                    request_id="synthetic.second",
                    idempotency_key="synthetic.second",
                )
            assert exc.value.orig.sqlstate == "55P03"
            second.rollback()
            first.commit()
            with pytest.raises(ContractError, match="CHANNEL_REVISION_CONFLICT"):
                disable_channel(
                    Session(bind=second),
                    channel_id=channel_id,
                    expected_revision=1,
                    actor_ref="synthetic.second",
                    request_id="synthetic.second",
                    idempotency_key="synthetic.second",
                )
            second.rollback()
        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT enabled, revision FROM automation_channels WHERE id = :id"),
                {"id": channel_id},
            ).one() == (False, 2)
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_audit_events WHERE resource_id = :id"),
                    {"id": str(channel_id)},
                )
                == 1
            )
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM automation_command_receipts WHERE resource_key = :id"),
                {"id": str(channel_id)},
            )
            conn.execute(
                text("DELETE FROM automation_audit_events WHERE resource_id = :id"),
                {"id": str(channel_id)},
            )
            conn.execute(
                text("DELETE FROM automation_channels WHERE id = :id"),
                {"id": channel_id},
            )
        engine.dispose()
