"""Opt-in migration contract against a disposable PostgreSQL database only."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import ForeignKeyConstraint, PrimaryKeyConstraint, create_engine, inspect, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.modules.automation.models  # noqa: F401
from app.db.base import Base
from app.modules.automation.contracts import ContractError
from app.modules.automation.settings_repository import (
    IsolatedQuotaPolicy,
    IsolatedRetentionPolicy,
    RuntimeSwitches,
    initialize_disabled_settings,
    read_policy_snapshot,
    read_runtime_switches,
    save_disabled_policy,
)

BACKEND = Path(__file__).resolve().parents[3]
REVISION = "20261204_0110_automation_engine_storage"


def _business_columns(conn: Connection) -> list[tuple[str, str, str, str]]:
    return conn.execute(
        text("""
        SELECT table_name, column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name NOT LIKE 'automation\\_%' ESCAPE '\\'
        ORDER BY table_name, ordinal_position
    """)
    ).all()


def test_automation_metadata_matches_isolated_database() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing metadata test outside an isolated automation test database")
    engine = create_engine(url, hide_parameters=True)
    try:
        inspector = inspect(engine)
        names = {name for name in Base.metadata.tables if name.startswith("automation_")}
        assert len(names) == 29
        assert names == {
            name for name in inspector.get_table_names() if name.startswith("automation_")
        }
        for name in names:
            table = Base.metadata.tables[name]
            database_columns = {column["name"]: column for column in inspector.get_columns(name)}
            assert set(table.c.keys()) == set(database_columns), name
            assert all(
                column.nullable == database_columns[column.name]["nullable"] for column in table.c
            ), name
            database_constraints = {
                constraint["name"]
                for getter in (
                    inspector.get_unique_constraints,
                    inspector.get_check_constraints,
                )
                for constraint in getter(name)
            }
            model_constraints = {
                constraint.name
                for constraint in table.constraints
                if constraint.name
                and not isinstance(constraint, (PrimaryKeyConstraint, ForeignKeyConstraint))
            }
            assert model_constraints == database_constraints, name
            database_foreign_keys = {
                (
                    tuple(key["constrained_columns"]),
                    key["referred_table"],
                    tuple(key["referred_columns"]),
                    key["options"].get("ondelete"),
                )
                for key in inspector.get_foreign_keys(name)
            }
            model_foreign_keys = {
                (
                    tuple(element.parent.name for element in key.elements),
                    key.referred_table.name,
                    tuple(element.column.name for element in key.elements),
                    key.ondelete,
                )
                for key in table.foreign_key_constraints
            }
            assert model_foreign_keys == database_foreign_keys, name
            database_indexes = {
                index["name"]
                for index in inspector.get_indexes(name)
                if not index.get("duplicates_constraint")
            }
            assert {index.name for index in table.indexes} == database_indexes, name
    finally:
        engine.dispose()


def test_isolated_automation_storage_and_downgrade_guards() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing migration test outside an isolated automation test database")
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            business_columns_before = _business_columns(conn)
            assert conn.scalar(text("select current_database()")) == make_url(url).database
            assert conn.scalar(text("select version_num from alembic_version")) == REVISION
            assert (
                conn.scalar(
                    text("""
                select count(*) from pg_tables
                where schemaname = 'public' and tablename like 'automation\\_%' escape '\\'
            """)
                )
                == 29
            )
            assert (
                conn.scalar(
                    text("""
                select count(*) from app_role_permissions
                where permission_key like 'action:settings:business-config:automation-%'
            """)
                )
                == 0
            )
            assert (
                conn.scalar(
                    text("""
                select count(*) from app_permissions
                where permission_key like 'action:settings:business-config:automation-%'
                  and is_active = true
            """)
                )
                == 8
            )
            assert (
                conn.scalar(
                    text("""
                select count(*) from pg_constraint c
                join pg_class t on t.oid = c.conrelid
                where t.relname like 'automation\\_%' escape '\\' and c.contype = 'f'
            """)
                )
                >= 25
            )
            assert (
                conn.scalar(
                    text("""
                    select count(*) from pg_indexes
                    where schemaname = 'public'
                      and tablename like 'automation\\_%' escape '\\'
                """)
                )
                >= 80
            )
            assert (
                conn.scalar(
                    text("""
                    select count(*) from pg_constraint c
                    join pg_class t on t.oid = c.conrelid
                    where t.relname like 'automation\\_%' escape '\\'
                      and c.contype in ('u', 'c')
                """)
                )
                >= 90
            )
            assert (
                conn.scalar(
                    text("""
                select array_length(c.conkey, 1)
                from pg_constraint c join pg_class t on t.oid = c.conrelid
                where t.relname = 'automation_rate_buckets' and c.contype = 'p'
            """)
                )
                == 3
            )
        row_id = uuid4()
        with engine.begin() as conn:
            conn.execute(
                text("""
                insert into automation_settings (id, singleton_key, created_by, updated_by)
                values (:id, 'synthetic-settings', 'synthetic-actor', 'synthetic-actor')
            """),
                {"id": row_id},
            )
            assert conn.execute(
                text("""
                select runtime_enabled, global_outbound_enabled
                from automation_settings where id = :id
            """),
                {"id": row_id},
            ).one() == (False, False)
            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        text("""
                        insert into automation_settings (id, singleton_key, created_by, updated_by)
                        values (:id, 'synthetic-settings', 'synthetic-actor', 'synthetic-actor')
                    """),
                        {"id": uuid4()},
                    )
            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        text("""
                        insert into automation_sources
                            (id, source_key, owner_ref, state, contract_ref, created_by, updated_by)
                        values (:id, 'synthetic-source', 'synthetic-owner', 'unknown',
                                'synthetic-contract', 'synthetic-actor', 'synthetic-actor')
                    """),
                        {"id": uuid4()},
                    )
        env = os.environ.copy()
        env.update(APP_ENV="test", TEST_DATABASE_URL=url)
        blocked = subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "-1"],
            cwd=BACKEND,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert blocked.returncode != 0
        assert "AUTOMATION_STORAGE_NOT_EMPTY" in blocked.stderr + blocked.stdout
        with engine.begin() as conn:
            assert conn.scalar(text("select version_num from alembic_version")) == REVISION
            conn.execute(text("delete from automation_settings where id = :id"), {"id": row_id})
        empty = subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "-1"],
            cwd=BACKEND,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert empty.returncode == 0, empty.stderr[-1000:]
        with engine.connect() as conn:
            assert conn.scalar(text("select version_num from alembic_version")) == (
                "20261204_0109_domestic_bags_per_box_limit"
            )
            assert _business_columns(conn) == business_columns_before
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM app_permissions
                    WHERE permission_key LIKE 'action:settings:business-config:automation-%'
                """)
                )
                == 8
            )
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM app_role_permissions
                    WHERE permission_key LIKE 'action:settings:business-config:automation-%'
                """)
                )
                == 0
            )
        upgraded = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert upgraded.returncode == 0, upgraded.stderr[-1000:]
        with engine.connect() as conn:
            assert conn.scalar(text("select version_num from alembic_version")) == REVISION
            assert _business_columns(conn) == business_columns_before
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM pg_trigger
                    WHERE tgname IN (
                        'tr_automation_source_versions_immutable',
                        'tr_automation_metric_versions_immutable',
                        'tr_automation_template_versions_immutable',
                        'tr_automation_rule_versions_immutable'
                    ) AND NOT tgisinternal
                """)
                )
                == 4
            )
            try:
                session = Session(bind=conn)
                assert read_runtime_switches(session) == RuntimeSwitches()
                first = initialize_disabled_settings(
                    session, actor_ref="synthetic-actor", request_id="synthetic-request"
                )
                assert first == RuntimeSwitches(False, False, 1)
                assert (
                    initialize_disabled_settings(
                        session, actor_ref="synthetic-actor", request_id="synthetic-request"
                    )
                    == first
                )
                assert (
                    session.scalar(
                        text("""
                        SELECT count(*) FROM automation_audit_events
                        WHERE operation = 'initialize_disabled_settings'
                    """)
                    )
                    == 1
                )
            finally:
                conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_settings WHERE singleton_key = 'global'")
                )
                == 0
            )
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM automation_audit_events
                    WHERE operation = 'initialize_disabled_settings'
                """)
                )
                == 0
            )
    finally:
        engine.dispose()


def test_disabled_policy_cas_idempotency_audit_and_rollback() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing settings test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    command = dict(
        expected_revision=1,
        quotas=IsolatedQuotaPolicy(
            source_chunk_rows=500,
            source_query_timeout_seconds=30,
            max_objects_per_run=10_000,
        ),
        retention=IsolatedRetentionPolicy(
            preview_detail_days=7,
            run_detail_days=90,
            audit_summary_days=365,
        ),
        actor_ref="synthetic-actor",
        request_id="synthetic-request",
        idempotency_key=f"synthetic-{uuid4().hex}",
    )
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("select current_database()")) == make_url(url).database
            assert conn.scalar(text("select version_num from alembic_version")) == REVISION
            session = Session(bind=conn)
            initialize_disabled_settings(
                session, actor_ref="synthetic-actor", request_id="synthetic-init"
            )
            assert read_policy_snapshot(session) is None
            saved = save_disabled_policy(session, **command)
            assert (saved.revision, saved.policy_version, saved.replayed) == (2, 2, False)
            snapshot = read_policy_snapshot(session)
            assert snapshot is not None
            assert (snapshot.revision, snapshot.policy_version) == (2, 2)
            assert snapshot.quotas == command["quotas"]
            assert snapshot.retention == command["retention"]
            assert len(snapshot.config_hash) == 64
            assert save_disabled_policy(session, **command).replayed is True
            with pytest.raises(ContractError, match="IDEMPOTENCY_KEY_CONFLICT"):
                save_disabled_policy(
                    session,
                    **{
                        **command,
                        "quotas": command["quotas"].model_copy(update={"source_chunk_rows": 400}),
                    },
                )
            with pytest.raises(ContractError, match="SETTINGS_REVISION_CONFLICT"):
                save_disabled_policy(session, **{**command, "idempotency_key": "synthetic-other"})
            row = conn.execute(
                text("""
                    SELECT runtime_enabled, global_outbound_enabled, quotas,
                           retention_policy, policy_version, revision
                    FROM automation_settings WHERE singleton_key = 'global'
                """)
            ).one()
            assert row[:2] == (False, False)
            assert row.quotas["source_chunk_rows"] == 500
            assert row.retention_policy["run_detail_days"] == 90
            assert row[4:] == (2, 2)
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM automation_audit_events
                    WHERE operation = 'save_disabled_policy'
                      AND redacted_details = '{}'::jsonb
                """)
                )
                == 1
            )
            conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_settings WHERE singleton_key = 'global'")
                )
                == 0
            )
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM automation_audit_events
                    WHERE operation = 'save_disabled_policy'
                """)
                )
                == 0
            )
    finally:
        engine.dispose()


def test_two_admin_policy_updates_serialize_and_audit_only_the_winner() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing concurrency test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    test_key = f"synthetic-policy-{uuid4().hex}"
    quotas = IsolatedQuotaPolicy(
        source_chunk_rows=500,
        source_query_timeout_seconds=30,
        max_objects_per_run=10_000,
    )
    retention = IsolatedRetentionPolicy(
        preview_detail_days=7,
        run_detail_days=90,
        audit_summary_days=365,
    )
    common = dict(expected_revision=1, quotas=quotas, retention=retention)
    try:
        with engine.begin() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            initialize_disabled_settings(
                Session(bind=conn), actor_ref=test_key, request_id=f"{test_key}-init"
            )

        def contender() -> str:
            with Session(engine) as session, session.begin():
                try:
                    save_disabled_policy(
                        session,
                        **common,
                        actor_ref=f"{test_key}-second",
                        request_id=f"{test_key}-second",
                        idempotency_key=f"{test_key}-second",
                    )
                except ContractError as exc:
                    return str(exc)
                return "unexpected success"

        with ThreadPoolExecutor(max_workers=1) as pool:
            with Session(engine) as session, session.begin():
                save_disabled_policy(
                    session,
                    **common,
                    actor_ref=f"{test_key}-first",
                    request_id=f"{test_key}-first",
                    idempotency_key=f"{test_key}-first",
                )
                future = pool.submit(contender)
                time.sleep(0.1)
                assert not future.done()
            assert future.result(timeout=10) == "SETTINGS_REVISION_CONFLICT"
        with engine.connect() as conn:
            assert conn.execute(
                text("""
                SELECT revision, policy_version, runtime_enabled, global_outbound_enabled
                FROM automation_settings WHERE singleton_key = 'global'
            """)
            ).one() == (2, 2, False, False)
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM automation_audit_events
                    WHERE request_id IN (:first, :second)
                """),
                    {"first": f"{test_key}-first", "second": f"{test_key}-second"},
                )
                == 1
            )
            assert (
                conn.scalar(
                    text("""
                    SELECT count(*) FROM automation_command_receipts
                    WHERE idempotency_key IN (:first, :second)
                """),
                    {"first": f"{test_key}-first", "second": f"{test_key}-second"},
                )
                == 1
            )
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM automation_command_receipts WHERE idempotency_key LIKE :key"),
                {"key": f"{test_key}%"},
            )
            conn.execute(
                text("DELETE FROM automation_audit_events WHERE request_id LIKE :key"),
                {"key": f"{test_key}%"},
            )
            conn.execute(text("DELETE FROM automation_settings WHERE singleton_key = 'global'"))
        engine.dispose()
