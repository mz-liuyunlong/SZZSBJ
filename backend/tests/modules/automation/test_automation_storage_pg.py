"""Opt-in migration contract against a disposable PostgreSQL database only."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.automation.settings_repository import (
    RuntimeSwitches,
    initialize_disabled_settings,
    read_runtime_switches,
)

BACKEND = Path(__file__).resolve().parents[3]
REVISION = "20261201_0107_automation_engine_storage"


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
                "20261201_0106_walmart_sem_ads"
            )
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
