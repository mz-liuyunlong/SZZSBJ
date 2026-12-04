"""Opt-in transaction tests on the disposable automation PostgreSQL database."""

from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.modules.automation.contracts import ContractError
from app.modules.automation.rule_draft_repository import (
    copy_historical_rule_to_draft,
    create_disabled_rule,
    save_rule_draft,
)

ROOT = Path(__file__).resolve().parents[4]
REVISION = "20261204_0110_automation_engine_storage"


def _synthetic_rule() -> dict:
    document = (ROOT / "PRPs/automation-engine/rule-execution.md").read_text(encoding="utf-8")
    examples = re.findall(r"~~~json\n(.*?)\n~~~", document, re.DOTALL)
    return json.loads(examples[1])


def test_create_rule_is_disabled_audited_idempotent_and_rolled_back() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing rule test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    key = f"synthetic.created.{uuid4().hex}"
    command = dict(
        rule_key=key,
        name="synthetic rule",
        owner_ref="synthetic owner",
        actor_ref="synthetic actor",
        request_id="synthetic request",
        idempotency_key="synthetic key",
    )
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == make_url(url).database
            session = Session(bind=conn)
            rule_id = create_disabled_rule(session, **command)
            assert create_disabled_rule(session, **command) == rule_id
            with pytest.raises(ContractError, match="IDEMPOTENCY_KEY_CONFLICT"):
                create_disabled_rule(session, **{**command, "name": "changed rule"})
            with pytest.raises(ContractError, match="RULE_KEY_EXISTS"):
                create_disabled_rule(session, **{**command, "idempotency_key": "other key"})
            assert conn.execute(
                text("""
                    SELECT status, draft_version_id, published_version_id, revision
                    FROM automation_rules WHERE id = :id
                """),
                {"id": rule_id},
            ).one() == ("disabled", None, None, 1)
            assert (
                conn.scalar(
                    text(
                        "SELECT count(*) FROM automation_command_receipts WHERE resource_key = :key"
                    ),
                    {"key": key},
                )
                == 1
            )
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_audit_events WHERE resource_id = :id"),
                    {"id": str(rule_id)},
                )
                == 1
            )
            conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_rules WHERE rule_key = :key"),
                    {"key": key},
                )
                == 0
            )
    finally:
        engine.dispose()


def test_draft_versions_cas_idempotency_audit_and_rollback() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing transaction test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    rule_id = uuid4()
    try:
        with engine.connect() as conn:
            assert conn.scalar(text("select current_database()")) == make_url(url).database
            assert conn.scalar(text("select version_num from alembic_version")) == REVISION
            conn.execute(
                text("""
                    INSERT INTO automation_rules
                        (id, rule_key, name, owner_ref, status, created_by, updated_by)
                    VALUES (:id, :key, 'synthetic rule', 'synthetic owner', 'disabled',
                            'synthetic actor', 'synthetic actor')
                """),
                {"id": rule_id, "key": f"synthetic.rule.{rule_id.hex}"},
            )
            session = Session(bind=conn)
            definition = _synthetic_rule()
            command = dict(
                rule_id=rule_id,
                expected_revision=1,
                definition=definition,
                dependency_lock={"synthetic": "lock-v1"},
                scope_snapshot={"synthetic": "scope-v1"},
                actor_ref="synthetic actor",
                request_id="synthetic request 1",
                idempotency_key="synthetic key 1",
            )
            first = save_rule_draft(session, **command)
            assert (first.version, first.rule_revision, first.replayed) == (1, 2, False)
            assert save_rule_draft(session, **command) == type(first)(
                first.version_id, 1, 2, replayed=True
            )
            with pytest.raises(ContractError, match="IDEMPOTENCY_KEY_CONFLICT"):
                save_rule_draft(session, **{**command, "expected_revision": 2})
            with pytest.raises(ContractError, match="RULE_REVISION_CONFLICT"):
                save_rule_draft(session, **{**command, "idempotency_key": "new key"})
            second_definition = deepcopy(definition)
            second_definition["name"] = "synthetic revision two"
            second = save_rule_draft(
                session,
                **{
                    **command,
                    "expected_revision": 2,
                    "definition": second_definition,
                    "idempotency_key": "synthetic key 2",
                    "request_id": "synthetic request 2",
                },
            )
            assert (second.version, second.rule_revision) == (2, 3)
            copy_command = dict(
                rule_id=rule_id,
                source_version_id=first.version_id,
                expected_revision=3,
                dependency_lock={"synthetic": "current-lock"},
                scope_snapshot={"synthetic": "current-scope"},
                actor_ref="synthetic actor",
                request_id="synthetic request 3",
                idempotency_key="synthetic key 3",
            )
            with pytest.raises(ContractError, match="RULE_VERSION_NOT_FOUND"):
                copy_historical_rule_to_draft(
                    session, **{**copy_command, "source_version_id": uuid4()}
                )
            copied = copy_historical_rule_to_draft(session, **copy_command)
            assert (copied.version, copied.rule_revision, copied.replayed) == (3, 4, False)
            assert copy_historical_rule_to_draft(session, **copy_command).replayed is True
            assert conn.execute(
                text("""
                    SELECT status, revision, draft_version_id, published_version_id
                    FROM automation_rules WHERE id = :id
                """),
                {"id": rule_id},
            ).one() == ("draft", 4, copied.version_id, None)
            versions = conn.execute(
                text("""
                    SELECT version, definition, dependency_lock, scope_snapshot,
                           validation_result
                    FROM automation_rule_versions WHERE rule_id = :id ORDER BY version
                """),
                {"id": rule_id},
            ).all()
            assert len(versions) == 3
            assert versions[0].definition.get("name") is None
            assert versions[1].definition["name"] == "synthetic revision two"
            assert versions[2].definition == versions[0].definition
            assert versions[2].dependency_lock == {"synthetic": "current-lock"}
            assert versions[2].scope_snapshot == {"synthetic": "current-scope"}
            assert all(version.validation_result == {} for version in versions)
            with pytest.raises(DBAPIError, match="AUTOMATION_VERSION_IMMUTABLE"):
                with conn.begin_nested():
                    conn.execute(
                        text("""
                            UPDATE automation_rule_versions
                            SET config_hash = 'changed' WHERE id = :id
                        """),
                        {"id": first.version_id},
                    )
            with pytest.raises(DBAPIError, match="AUTOMATION_VERSION_IMMUTABLE"):
                with conn.begin_nested():
                    conn.execute(
                        text("DELETE FROM automation_rule_versions WHERE id = :id"),
                        {"id": first.version_id},
                    )
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_audit_events WHERE resource_id = :id"),
                    {"id": str(rule_id)},
                )
                == 3
            )
            assert (
                conn.scalar(
                    text(
                        "SELECT count(*) FROM automation_command_receipts WHERE resource_key = :id"
                    ),
                    {"id": str(rule_id)},
                )
                == 3
            )
            conn.rollback()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_rules WHERE id = :id"), {"id": rule_id}
                )
                == 0
            )
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_rule_versions WHERE rule_id = :id"),
                    {"id": rule_id},
                )
                == 0
            )
    finally:
        engine.dispose()


def test_concurrent_drafts_serialize_on_rule_revision() -> None:
    url = os.getenv("AUTOMATION_ISOLATED_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AUTOMATION_ISOLATED_TEST_DATABASE_URL for disposable PostgreSQL")
    if os.getenv("APP_ENV") != "test" or not (make_url(url).database or "").startswith(
        "automation_isolated_"
    ):
        pytest.fail("Refusing concurrency test outside isolated automation database")
    engine = create_engine(url, hide_parameters=True)
    rule_id = uuid4()
    command = dict(
        rule_id=rule_id,
        expected_revision=1,
        definition=_synthetic_rule(),
        dependency_lock={"synthetic": "lock"},
        scope_snapshot={"synthetic": "scope"},
        actor_ref="synthetic actor",
        request_id="synthetic request",
    )
    try:
        with engine.begin() as conn:
            assert conn.scalar(text("select current_database()")) == make_url(url).database
            conn.execute(
                text("""
                    INSERT INTO automation_rules
                        (id, rule_key, name, owner_ref, status, created_by, updated_by)
                    VALUES (:id, :key, 'synthetic rule', 'synthetic owner', 'disabled',
                            'synthetic actor', 'synthetic actor')
                """),
                {"id": rule_id, "key": f"synthetic.rule.{rule_id.hex}"},
            )

        def contender() -> str:
            with Session(engine) as session, session.begin():
                try:
                    save_rule_draft(session, **command, idempotency_key="second key")
                except ContractError as exc:
                    return str(exc)
                return "unexpected success"

        with ThreadPoolExecutor(max_workers=1) as pool:
            with Session(engine) as session, session.begin():
                save_rule_draft(session, **command, idempotency_key="first key")
                future = pool.submit(contender)
                time.sleep(0.1)
                assert not future.done()
            assert future.result(timeout=10) == "RULE_REVISION_CONFLICT"
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM automation_rule_versions WHERE rule_id = :id"),
                    {"id": rule_id},
                )
                == 1
            )
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM automation_command_receipts WHERE resource_key = :id"),
                {"id": str(rule_id)},
            )
            conn.execute(
                text("DELETE FROM automation_audit_events WHERE resource_id = :id"),
                {"id": str(rule_id)},
            )
            # This database is disposable and dedicated to this test suite;
            # version rows are intentionally not deletable via ordinary DML.
            conn.execute(text("TRUNCATE automation_rules CASCADE"))
        engine.dispose()
