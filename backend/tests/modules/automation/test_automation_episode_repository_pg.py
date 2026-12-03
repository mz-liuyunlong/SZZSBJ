"""Episode persistence checks only against a disposable PostgreSQL database."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError
from app.modules.automation.episode_repository import (
    list_episode_history,
    record_episode_observation,
)
from app.modules.automation.run_repository import RunLease
from app.modules.automation.tri_state import Truth


def test_episode_state_and_history_are_atomic_and_fenced() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing episode test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    rule_id, version_id, run_id, token = uuid4(), uuid4(), uuid4(), uuid4()
    t0 = datetime(2026, 1, 15, tzinfo=UTC)
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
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
                {"id": rule_id, "key": f"synthetic.episode.{rule_id.hex}"},
            )
            conn.execute(
                text("""
                    INSERT INTO automation_rule_versions (
                        id, rule_id, version, definition, dependency_lock,
                        scope_snapshot, config_hash, schema_version, validation_result
                    ) VALUES (
                        :id, :rule_id, 1,
                        CAST(:definition AS jsonb),
                        '{}'::jsonb,
                        '{}'::jsonb, 'synthetic hash', 1, '{}'::jsonb
                    )
                """),
                {
                    "id": version_id,
                    "rule_id": rule_id,
                    "definition": '{"root_source":{"key":"synthetic.source","version":1}}',
                },
            )
            conn.execute(
                text("""
                    UPDATE automation_rules SET status = 'active', published_version_id = :version
                    WHERE id = :rule
                """),
                {"version": version_id, "rule": rule_id},
            )
            conn.execute(
                text("""
                    INSERT INTO automation_runs (
                        id, rule_version_id, epoch, trigger_key, run_kind,
                        trigger_identity, shard_key, status, as_of, due_at,
                        auth_snapshot, lease_token, lease_until, fence
                    ) VALUES (
                        :id, :version, 1, 'synthetic', 'evaluation',
                        'synthetic-event', 'synthetic-shard', 'LEASED', :as_of, :as_of,
                        '{}'::jsonb, :token, now() + interval '5 minutes', 1
                    )
                """),
                {"id": run_id, "version": version_id, "as_of": t0, "token": token},
            )
            session = Session(bind=conn)
            command = dict(
                lease=RunLease(run_id, token, 1),
                source_key="synthetic.source",
                scope_key="synthetic.scope",
                object_key="synthetic.object",
            )
            with pytest.raises(ContractError, match="AUTOMATION_RUNTIME_DISABLED"):
                record_episode_observation(
                    session,
                    **command,
                    truth=Truth.FALSE,
                    observation_key="synthetic.slot.0",
                    observed_at=t0,
                )
            conn.execute(
                text("""
                    INSERT INTO automation_settings (
                        id, singleton_key, runtime_enabled, global_outbound_enabled,
                        created_by, updated_by
                    ) VALUES (:id, 'global', true, false, 'synthetic', 'synthetic')
                """),
                {"id": uuid4()},
            )
            with pytest.raises(ContractError, match="EPISODE_SOURCE_MISMATCH"):
                record_episode_observation(
                    session,
                    **{**command, "source_key": "synthetic.other"},
                    truth=Truth.FALSE,
                    observation_key="synthetic.slot.0",
                    observed_at=t0,
                )
            conn.execute(
                text("UPDATE automation_runs SET run_kind = 'preview' WHERE id = :id"),
                {"id": run_id},
            )
            with pytest.raises(ContractError, match="RUN_LEASE_LOST"):
                record_episode_observation(
                    session,
                    **command,
                    truth=Truth.FALSE,
                    observation_key="synthetic.slot.0",
                    observed_at=t0,
                )
            conn.execute(
                text("UPDATE automation_runs SET run_kind = 'evaluation' WHERE id = :id"),
                {"id": run_id},
            )
            baseline = record_episode_observation(
                session,
                **command,
                truth=Truth.FALSE,
                observation_key="synthetic.slot.0",
                observed_at=t0,
            )
            assert baseline.transition_kind == "BASELINE"
            repeated = record_episode_observation(
                session,
                **command,
                truth=Truth.FALSE,
                observation_key="synthetic.slot.0",
                observed_at=t0,
            )
            assert repeated.transition_kind is None
            with pytest.raises(ContractError, match="EPISODE_OBSERVATION_CONFLICT"):
                record_episode_observation(
                    session,
                    **command,
                    truth=Truth.TRUE,
                    observation_key="synthetic.slot.0",
                    observed_at=t0,
                )
            active = record_episode_observation(
                session,
                **command,
                truth=Truth.TRUE,
                observation_key="synthetic.slot.1",
                observed_at=t0 + timedelta(hours=1),
            )
            assert active.transition_kind == "ENTER" and active.state.episode_no == 1
            unknown = record_episode_observation(
                session,
                **command,
                truth=Truth.UNKNOWN,
                observation_key="synthetic.slot.2",
                observed_at=t0 + timedelta(hours=2),
            )
            assert unknown.transition_kind == "UNKNOWN" and unknown.state.last_definite_active
            recovered = record_episode_observation(
                session,
                **command,
                truth=Truth.FALSE,
                observation_key="synthetic.slot.3",
                observed_at=t0 + timedelta(hours=3),
            )
            assert recovered.transition_kind == "RECOVER"
            assert conn.execute(
                text("""
                    SELECT first_match_at, last_match_at, recovered_at
                    FROM automation_instances WHERE id = :id
                """),
                {"id": baseline.instance_id},
            ).one() == (
                t0 + timedelta(hours=1),
                t0 + timedelta(hours=1),
                t0 + timedelta(hours=3),
            )
            assert (
                conn.scalar(
                    text(
                        "SELECT count(*) FROM automation_instance_history WHERE instance_id = :id"
                    ),
                    {"id": baseline.instance_id},
                )
                == 4
            )
            first_page = list_episode_history(
                session,
                instance_id=baseline.instance_id,
                allowed_scope_keys=frozenset({"synthetic.scope"}),
                limit=2,
            )
            assert [item.transition_kind for item in first_page.items] == ["RECOVER", "UNKNOWN"]
            assert first_page.next_cursor is not None
            second_page = list_episode_history(
                session,
                instance_id=baseline.instance_id,
                allowed_scope_keys=frozenset({"synthetic.scope"}),
                limit=2,
                before=first_page.next_cursor,
            )
            assert [item.transition_kind for item in second_page.items] == ["ENTER", "BASELINE"]
            assert second_page.next_cursor is None
            assert (
                list_episode_history(
                    session,
                    instance_id=baseline.instance_id,
                    allowed_scope_keys=frozenset({"other.scope"}),
                ).items
                == ()
            )
            with pytest.raises(ContractError, match="INVALID_EPISODE_HISTORY_PAGE"):
                list_episode_history(
                    session,
                    instance_id=baseline.instance_id,
                    allowed_scope_keys=frozenset(),
                )
            conn.execute(
                text("""
                    UPDATE automation_instances
                    SET ack_at = :at, ack_actor = 'synthetic actor',
                        last_reminder_slot = 'synthetic.slot.3'
                    WHERE id = :id
                """),
                {"at": t0 + timedelta(hours=3), "id": baseline.instance_id},
            )
            reopened = record_episode_observation(
                session,
                **command,
                truth=Truth.TRUE,
                observation_key="synthetic.slot.4",
                observed_at=t0 + timedelta(hours=4),
            )
            assert reopened.transition_kind == "ENTER" and reopened.state.episode_no == 2
            assert conn.execute(
                text("""
                    SELECT ack_at, ack_actor, last_reminder_slot
                    FROM automation_instances WHERE id = :id
                """),
                {"id": baseline.instance_id},
            ).one() == (None, None, None)
            with pytest.raises(ContractError, match="RUN_LEASE_LOST"):
                record_episode_observation(
                    session,
                    **{**command, "lease": RunLease(run_id, uuid4(), 1)},
                    truth=Truth.TRUE,
                    observation_key="synthetic.slot.5",
                    observed_at=t0 + timedelta(hours=5),
                )
            with pytest.raises(ContractError, match="STALE_EPISODE_OBSERVATION"):
                record_episode_observation(
                    session,
                    **command,
                    truth=Truth.TRUE,
                    observation_key="synthetic.old",
                    observed_at=t0,
                )
            conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_instances WHERE rule_id = :id"),
                    {"id": rule_id},
                )
                == 0
            )
            assert (
                conn.scalar(
                    text(
                        "SELECT count(*) FROM automation_instance_history WHERE instance_id = :id"
                    ),
                    {"id": baseline.instance_id},
                )
                == 0
            )
    finally:
        engine.dispose()
