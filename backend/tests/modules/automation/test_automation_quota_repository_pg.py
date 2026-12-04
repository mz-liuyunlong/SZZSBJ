"""Quota reservation safety on a disposable PostgreSQL database only."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError
from app.modules.automation.quota_repository import (
    QuotaBucket,
    reserve_action_quota,
    reserve_action_quotas,
    settle_action_quota,
)


def test_quota_reserve_unknown_consume_release_and_rollback() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing quota test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    rule_id, version_id, run_id = uuid4(), uuid4(), uuid4()
    action_a, action_b = uuid4(), uuid4()
    start = datetime(2026, 1, 15, tzinfo=UTC)
    bucket = QuotaBucket(
        "synthetic.scope", "synthetic.policy.v1", start, start + timedelta(hours=1), 1
    )
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            session = Session(bind=conn)
            conn.execute(
                text("""
                    INSERT INTO automation_rules (
                        id, rule_key, name, owner_ref, status,
                        created_by, updated_by
                    ) VALUES (
                        :id, :key, 'synthetic rule', 'synthetic owner', 'draft',
                        'synthetic actor', 'synthetic actor'
                    )
                """),
                {"id": rule_id, "key": f"synthetic.quota.{rule_id.hex}"},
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
                    INSERT INTO automation_runs (
                        id, rule_version_id, epoch, trigger_key, run_kind,
                        trigger_identity, shard_key, status, as_of, due_at,
                        auth_snapshot
                    ) VALUES (
                        :id, :version_id, 1, 'synthetic', 'evaluation',
                        'synthetic-event', 'synthetic-shard', 'SUCCEEDED',
                        now(), now(), '{}'::jsonb
                    )
                """),
                {"id": run_id, "version_id": version_id},
            )
            conn.execute(
                text("""
                    INSERT INTO automation_actions (
                        id, rule_version_id, epoch, run_id, action_key,
                        logical_key, target_key, channel_key, scope_key,
                        status, payload, auth_snapshot, scheduled_at,
                        idempotency_key
                    ) VALUES (
                        :id, :version_id, 1, :run_id, 'synthetic',
                        :logical_key, 'synthetic-target', 'synthetic-channel',
                        'synthetic.scope', 'PENDING', '{}'::jsonb, '{}'::jsonb,
                        now(), :idempotency_key
                    )
                """),
                [
                    {
                        "id": action_id,
                        "version_id": version_id,
                        "run_id": run_id,
                        "logical_key": f"synthetic-{index}",
                        "idempotency_key": f"synthetic-quota-{action_id.hex}",
                    }
                    for index, action_id in enumerate((action_a, action_b))
                ],
            )
            with pytest.raises(ContractError, match="AUTOMATION_OUTBOUND_DISABLED"):
                reserve_action_quota(session, action_id=action_a, attempt_no=1, bucket=bucket)
            conn.execute(
                text("""
                    INSERT INTO automation_settings (
                        id, singleton_key, runtime_enabled, global_outbound_enabled,
                        created_by, updated_by
                    ) VALUES (:id, 'global', true, true, 'synthetic', 'synthetic')
                """),
                {"id": uuid4()},
            )
            with pytest.raises(ContractError, match="QUOTA_ACTION_NOT_ELIGIBLE"):
                reserve_action_quota(session, action_id=action_a, attempt_no=1, bucket=bucket)
            conn.execute(
                text("""
                    UPDATE automation_rules
                    SET status = 'active', published_version_id = :version_id,
                        activation_epoch = 1
                    WHERE id = :rule_id
                """),
                {"version_id": version_id, "rule_id": rule_id},
            )
            assert (
                reserve_action_quota(session, action_id=action_a, attempt_no=1, bucket=bucket)
                == "RESERVED"
            )
            assert (
                reserve_action_quota(session, action_id=action_a, attempt_no=1, bucket=bucket)
                == "RESERVED"
            )
            with pytest.raises(ContractError, match="QUOTA_LIMIT_REACHED"):
                reserve_action_quota(session, action_id=action_b, attempt_no=1, bucket=bucket)
            settle_action_quota(
                session, action_id=action_a, attempt_no=1, bucket=bucket, outcome="UNKNOWN"
            )
            with pytest.raises(ContractError, match="QUOTA_SETTLEMENT_CONFLICT"):
                settle_action_quota(
                    session, action_id=action_a, attempt_no=1, bucket=bucket, outcome="RELEASED"
                )
            with pytest.raises(ContractError, match="QUOTA_LIMIT_REACHED"):
                reserve_action_quota(session, action_id=action_b, attempt_no=1, bucket=bucket)
            settle_action_quota(
                session, action_id=action_a, attempt_no=1, bucket=bucket, outcome="CONSUMED"
            )
            settle_action_quota(
                session, action_id=action_a, attempt_no=1, bucket=bucket, outcome="CONSUMED"
            )
            assert conn.execute(
                text("""
                SELECT reserved_count, accepted_count
                FROM automation_rate_buckets WHERE scope_key = 'synthetic.scope'
            """)
            ).one() == (0, 1)
            second_bucket = QuotaBucket(
                bucket.scope_key,
                bucket.bucket_key,
                start + timedelta(hours=1),
                start + timedelta(hours=2),
                1,
            )
            assert (
                reserve_action_quota(
                    session, action_id=action_b, attempt_no=1, bucket=second_bucket
                )
                == "RESERVED"
            )
            settle_action_quota(
                session, action_id=action_b, attempt_no=1, bucket=second_bucket, outcome="RELEASED"
            )
            assert conn.execute(
                text("""
                SELECT reserved_count, accepted_count
                FROM automation_rate_buckets
                WHERE window_start = :window_start
            """),
                {"window_start": second_bucket.window_start},
            ).one() == (0, 0)
            third_start = start + timedelta(hours=3)
            free_bucket = QuotaBucket(
                bucket.scope_key,
                "synthetic.policy.a",
                third_start,
                third_start + timedelta(hours=1),
                1,
            )
            full_bucket = QuotaBucket(
                bucket.scope_key,
                "synthetic.policy.z",
                third_start,
                third_start + timedelta(hours=1),
                1,
            )
            assert (
                reserve_action_quota(session, action_id=action_a, attempt_no=2, bucket=full_bucket)
                == "RESERVED"
            )
            with pytest.raises(ContractError, match="DUPLICATE_QUOTA_BUCKET"):
                reserve_action_quotas(
                    session,
                    action_id=action_b,
                    attempt_no=2,
                    buckets=(free_bucket, free_bucket),
                )
            with pytest.raises(ContractError, match="QUOTA_LIMIT_REACHED"):
                reserve_action_quotas(
                    session,
                    action_id=action_b,
                    attempt_no=2,
                    buckets=(full_bucket, free_bucket),
                )
            assert (
                conn.scalar(
                    text("""
                SELECT count(*) FROM automation_rate_buckets
                WHERE bucket_key = 'synthetic.policy.a'
            """)
                )
                == 0
            )
            conn.rollback()
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM automation_rate_buckets")) == 0
            assert conn.scalar(text("SELECT count(*) FROM automation_rate_reservations")) == 0
    finally:
        engine.dispose()


def test_two_connections_cannot_reserve_past_same_bucket_limit() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing quota test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    rule_id, version_id, run_id = uuid4(), uuid4(), uuid4()
    action_a, action_b = uuid4(), uuid4()
    bucket = QuotaBucket(
        "synthetic.scope",
        "synthetic.concurrent",
        datetime(2026, 1, 15, tzinfo=UTC),
        datetime(2026, 1, 15, tzinfo=UTC) + timedelta(hours=1),
        1,
    )
    try:
        with engine.begin() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            assert conn.scalar(text("SELECT count(*) FROM automation_rules")) == 0
            assert conn.scalar(text("SELECT count(*) FROM automation_settings")) == 0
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
                {"id": rule_id, "key": f"synthetic.concurrent.{rule_id.hex}"},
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
                    UPDATE automation_rules SET status = 'active',
                        published_version_id = :version_id WHERE id = :rule_id
                """),
                {"version_id": version_id, "rule_id": rule_id},
            )
            conn.execute(
                text("""
                    INSERT INTO automation_runs (
                        id, rule_version_id, epoch, trigger_key, run_kind,
                        trigger_identity, shard_key, status, as_of, due_at,
                        auth_snapshot
                    ) VALUES (
                        :id, :version_id, 1, 'synthetic', 'evaluation',
                        'synthetic-event', 'synthetic-shard', 'SUCCEEDED',
                        now(), now(), '{}'::jsonb
                    )
                """),
                {"id": run_id, "version_id": version_id},
            )
            conn.execute(
                text("""
                    INSERT INTO automation_actions (
                        id, rule_version_id, epoch, run_id, action_key,
                        logical_key, target_key, channel_key, scope_key,
                        status, payload, auth_snapshot, scheduled_at,
                        idempotency_key
                    ) VALUES (
                        :id, :version_id, 1, :run_id, 'synthetic',
                        :logical_key, 'synthetic-target', 'synthetic-channel',
                        'synthetic.scope', 'PENDING', '{}'::jsonb, '{}'::jsonb,
                        now(), :idempotency_key
                    )
                """),
                [
                    {
                        "id": action_id,
                        "version_id": version_id,
                        "run_id": run_id,
                        "logical_key": f"synthetic-{index}",
                        "idempotency_key": f"synthetic-concurrent-{action_id.hex}",
                    }
                    for index, action_id in enumerate((action_a, action_b))
                ],
            )
            conn.execute(
                text("""
                    INSERT INTO automation_settings (
                        id, singleton_key, runtime_enabled, global_outbound_enabled,
                        created_by, updated_by
                    ) VALUES (:id, 'global', true, true, 'synthetic', 'synthetic')
                """),
                {"id": uuid4()},
            )
        with engine.connect() as first, engine.connect() as second:
            assert (
                reserve_action_quota(
                    Session(bind=first), action_id=action_a, attempt_no=1, bucket=bucket
                )
                == "RESERVED"
            )
            second.execute(text("SET LOCAL lock_timeout = '200ms'"))
            with pytest.raises(OperationalError) as exc:
                reserve_action_quota(
                    Session(bind=second), action_id=action_b, attempt_no=1, bucket=bucket
                )
            assert exc.value.orig.sqlstate == "55P03"
            second.rollback()
            first.commit()
            with pytest.raises(ContractError, match="QUOTA_LIMIT_REACHED"):
                reserve_action_quota(
                    Session(bind=second), action_id=action_b, attempt_no=1, bucket=bucket
                )
            second.rollback()
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT reserved_count FROM automation_rate_buckets")) == 1
    finally:
        with engine.begin() as conn:
            # This test accepts only a disposable automation database.
            # Immutable committed versions intentionally reject DELETE.
            owned = conn.scalar(
                text("SELECT count(*) FROM automation_rules WHERE id = :id"),
                {"id": rule_id},
            )
            total = conn.scalar(text("SELECT count(*) FROM automation_rules"))
            if total != owned:
                raise AssertionError("Isolated concurrency database contains other rules")
            if owned:
                conn.execute(text("TRUNCATE automation_rules CASCADE"))
            conn.execute(
                text(
                    "DELETE FROM automation_rate_buckets WHERE bucket_key = 'synthetic.concurrent'"
                )
            )
            conn.execute(text("DELETE FROM automation_settings WHERE singleton_key = 'global'"))
        engine.dispose()
