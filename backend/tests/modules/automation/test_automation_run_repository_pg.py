"""Run lease safety against a disposable PostgreSQL database only."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError
from app.modules.automation.run_repository import (
    RunLease,
    claim_due_run,
    enqueue_evaluation_run,
    finish_claimed_run,
    list_preview_summaries,
    list_rule_runs,
)


def test_run_lease_requires_switch_and_exact_epoch_and_fence() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing lease test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    rule_id, version_id, run_id = uuid4(), uuid4(), uuid4()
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
                {"id": rule_id, "key": f"synthetic.lease.{rule_id.hex}"},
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
                    UPDATE automation_rules
                    SET status = 'active', published_version_id = :version_id
                    WHERE id = :rule_id
                """),
                {"version_id": version_id, "rule_id": rule_id},
            )
            conn.execute(
                text("""
                    INSERT INTO automation_runs (
                        id, rule_version_id, epoch, trigger_key, run_kind,
                        trigger_identity, shard_key, status, as_of, due_at, auth_snapshot
                    ) VALUES (
                        :id, :version_id, 1, 'synthetic', 'evaluation',
                        'synthetic-event', 'synthetic-shard', 'PENDING', now(), now(), '{}'::jsonb
                    )
                """),
                {"id": run_id, "version_id": version_id},
            )
            session = Session(bind=conn)
            assert claim_due_run(session) is None  # no global settings row
            conn.execute(
                text("""
                    INSERT INTO automation_settings (
                        id, singleton_key, runtime_enabled, global_outbound_enabled,
                        created_by, updated_by
                    ) VALUES (:id, 'global', true, false, 'synthetic', 'synthetic')
                """),
                {"id": uuid4()},
            )
            conn.execute(
                text("UPDATE automation_rules SET activation_epoch = 2 WHERE id = :id"),
                {"id": rule_id},
            )
            assert claim_due_run(session) is None
            conn.execute(
                text("UPDATE automation_rules SET activation_epoch = 1 WHERE id = :id"),
                {"id": rule_id},
            )
            lease = claim_due_run(session)
            assert lease is not None and lease.run_id == run_id and lease.fence == 1
            assert claim_due_run(session) is None
            with pytest.raises(ContractError, match="RUN_LEASE_LOST"):
                finish_claimed_run(
                    session,
                    lease=RunLease(run_id, uuid4(), 1),
                    status="SUCCEEDED",
                )
            with pytest.raises(ContractError, match="INVALID_RUN_ERROR_CODE"):
                finish_claimed_run(session, lease=lease, status="FAILED", error_code="secret text")
            conn.execute(
                text("UPDATE automation_rules SET activation_epoch = 2 WHERE id = :id"),
                {"id": rule_id},
            )
            with pytest.raises(ContractError, match="RUN_LEASE_LOST"):
                finish_claimed_run(session, lease=lease, status="SUCCEEDED")
            conn.execute(
                text("UPDATE automation_rules SET activation_epoch = 1 WHERE id = :id"),
                {"id": rule_id},
            )
            finish_claimed_run(session, lease=lease, status="SUCCEEDED")
            assert conn.execute(
                text("SELECT status, fence, lease_token FROM automation_runs WHERE id = :id"),
                {"id": run_id},
            ).one() == ("SUCCEEDED", 1, None)
            with pytest.raises(ContractError, match="RUN_LEASE_LOST"):
                finish_claimed_run(session, lease=lease, status="SUCCEEDED")
            second_run_id = uuid4()
            conn.execute(
                text("""
                    INSERT INTO automation_runs (
                        id, rule_version_id, epoch, trigger_key, run_kind,
                        trigger_identity, shard_key, status, as_of, due_at,
                        auth_snapshot, created_at
                    ) VALUES (
                        :id, :version_id, 1, 'synthetic', 'evaluation',
                        'synthetic-event-2', 'synthetic-shard', 'SUCCEEDED',
                        now(), now(), '{}'::jsonb, now() + interval '1 second'
                    )
                """),
                {"id": second_run_id, "version_id": version_id},
            )
            first_page = list_rule_runs(session, rule_id=rule_id, limit=1)
            assert [item.run_id for item in first_page.items] == [second_run_id]
            assert first_page.next_cursor is not None
            second_page = list_rule_runs(
                session, rule_id=rule_id, limit=1, before=first_page.next_cursor
            )
            assert [item.run_id for item in second_page.items] == [run_id]
            assert second_page.next_cursor is None
            assert list_rule_runs(session, rule_id=uuid4()).items == ()
            preview_ids = sorted((uuid4(), uuid4(), uuid4()))
            conn.execute(
                text("""
                    INSERT INTO automation_preview_items (
                        id, run_id, item_key, scope_key, object_key, result,
                        reason_codes, as_of
                    ) VALUES (
                        :id, :run_id, :item_key, :scope_key, 'synthetic-object',
                        'MATCH', '["SYNTHETIC_MATCH"]'::jsonb, now()
                    )
                """),
                [
                    {
                        "id": item_id,
                        "run_id": run_id,
                        "item_key": f"synthetic-item-{index}",
                        "scope_key": "synthetic-allowed" if index < 2 else "synthetic-denied",
                    }
                    for index, item_id in enumerate(preview_ids)
                ],
            )
            preview_first = list_preview_summaries(
                session,
                rule_id=rule_id,
                run_id=run_id,
                allowed_scope_keys=frozenset({"synthetic-allowed"}),
                limit=1,
            )
            assert [item.item_id for item in preview_first.items] == [preview_ids[0]]
            assert preview_first.next_cursor == preview_ids[0]
            assert preview_first.items[0].reason_codes == ("SYNTHETIC_MATCH",)
            preview_second = list_preview_summaries(
                session,
                rule_id=rule_id,
                run_id=run_id,
                allowed_scope_keys=frozenset({"synthetic-allowed"}),
                limit=1,
                after_id=preview_first.next_cursor,
            )
            assert [item.item_id for item in preview_second.items] == [preview_ids[1]]
            assert preview_second.next_cursor is None
            assert (
                list_preview_summaries(
                    session,
                    rule_id=uuid4(),
                    run_id=run_id,
                    allowed_scope_keys=frozenset({"synthetic-allowed"}),
                ).items
                == ()
            )
            with pytest.raises(ContractError, match="INVALID_PREVIEW_PAGE"):
                list_preview_summaries(
                    session, rule_id=rule_id, run_id=run_id, allowed_scope_keys=frozenset()
                )
            with pytest.raises(ContractError, match="INVALID_RUN_CURSOR"):
                list_rule_runs(session, rule_id=rule_id, before=("unsafe", run_id))
            conn.execute(
                text("UPDATE automation_runs SET error_code = 'unsafe detail' WHERE id = :id"),
                {"id": second_run_id},
            )
            with pytest.raises(ContractError, match="UNSAFE_RUN_ERROR_CODE"):
                list_rule_runs(session, rule_id=rule_id, limit=1)
            conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_runs WHERE id = :id"), {"id": run_id}
                )
                == 0
            )
    finally:
        engine.dispose()


def test_enqueue_run_requires_active_version_and_rejects_identity_conflict() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing run queue test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    rule_id, version_id = uuid4(), uuid4()
    as_of = datetime.now(UTC).replace(microsecond=0)
    due_at = as_of + timedelta(minutes=1)
    try:
        with engine.connect() as conn:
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
                {"id": rule_id, "key": f"synthetic.queue.{rule_id.hex}"},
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
            args = dict(
                rule_version_id=version_id,
                epoch=1,
                trigger_key="synthetic",
                trigger_identity="synthetic-event",
                shard_key="synthetic-shard",
                as_of=as_of,
                due_at=due_at,
                auth_snapshot={"scope": "synthetic"},
            )
            assert enqueue_evaluation_run(session, **args) is None
            conn.execute(
                text("""
                    INSERT INTO automation_settings (
                        id, singleton_key, runtime_enabled, global_outbound_enabled,
                        created_by, updated_by
                    ) VALUES (:id, 'global', true, false, 'synthetic', 'synthetic')
                """),
                {"id": uuid4()},
            )
            assert enqueue_evaluation_run(session, **args) is None  # draft, not active
            conn.execute(
                text("""
                    UPDATE automation_rules
                    SET status = 'active', published_version_id = :version_id
                    WHERE id = :rule_id
                """),
                {"version_id": version_id, "rule_id": rule_id},
            )
            assert enqueue_evaluation_run(session, **{**args, "epoch": 2}) is None
            run_id = enqueue_evaluation_run(session, **args)
            assert run_id is not None
            assert enqueue_evaluation_run(session, **args) == run_id
            with pytest.raises(ContractError, match="RUN_IDENTITY_CONFLICT"):
                enqueue_evaluation_run(session, **{**args, "due_at": due_at + timedelta(days=1)})
            with pytest.raises(ContractError, match="INVALID_RUN_COMMAND"):
                enqueue_evaluation_run(session, **{**args, "trigger_key": "unsafe key"})
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_runs WHERE id = :id"), {"id": run_id}
                )
                == 1
            )
            conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_runs WHERE id = :id"), {"id": run_id}
                )
                == 0
            )
    finally:
        engine.dispose()
