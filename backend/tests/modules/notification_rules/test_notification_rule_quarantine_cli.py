"""The manual quarantine CLI: guards plus full stop-write -> quarantine -> restore flow."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import pytest
import sqlalchemy as sa

from tests.modules.notification_rules._metric_test_support import metric_rule_dict
from tests.modules.notification_rules._pg_support import (
    create_notification_template_table,
    isolated_database,
    prepare_0124,
)

BACKEND = Path(__file__).resolve().parents[3]
SCRIPT = BACKEND / "scripts" / "notification_rule_quarantine.py"
FORMAT = "SZZSBJ_NO_DDL_NOTIFICATION_RULE_V2"


def _run(target, *args: str, extra_env: dict | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["APP_ENV"] = "test"
    env["TEST_DATABASE_URL"] = target.render_as_string(hide_password=False)
    env["PYTHONUTF8"] = "1"
    env.pop("NOTIFICATION_RULE_QUARANTINE_ISOLATED", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), *args],
        cwd=BACKEND,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )


@pytest.fixture(scope="module")
def target():
    with isolated_database("cli") as url:
        prepare_0124(url)
        create_notification_template_table(url)
        yield url


def _seed_metric(engine) -> str:
    spec = metric_rule_dict()
    document = json.dumps(
        {
            "format": FORMAT,
            "spec": spec,
            "history": [
                {
                    "version": 1,
                    "actor": "seed",
                    "created_at": "2026-12-18T00:00:00+00:00",
                    "spec": spec,
                }
            ],
        },
        ensure_ascii=False,
    )
    key = "nr2_" + "a" * 32
    ident = UUID("a" * 32)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO biz_notification_templates "
                "(id,event_key,title,body_template,enabled,updated_by,version) "
                "VALUES (:id,:k,'采购逾期草稿',:b,false,'seed',1)"
            ),
            {"id": ident, "k": key, "b": document},
        )
    return key


def test_cli_guards_and_full_flow(target) -> None:
    engine = sa.create_engine(target, hide_parameters=True)
    try:
        env = {"NOTIFICATION_RULE_QUARANTINE_ISOLATED": "true"}
        no_confirm = _run(target, "quarantine", "--actor", "a", "--reason", "r", extra_env=env)
        assert no_confirm.returncode == 2
        assert "CONFIRM_ISOLATED" in no_confirm.stdout

        no_env = _run(target, "quarantine", "--actor", "a", "--reason", "r", "--confirm-isolated")
        assert no_env.returncode == 2
        assert "NOTIFICATION_RULE_QUARANTINE_ISOLATED" in no_env.stdout

        key = _seed_metric(engine)
        quarantined = _run(
            target,
            "quarantine",
            "--actor",
            "alice",
            "--reason",
            "drill",
            "--confirm-isolated",
            extra_env=env,
        )
        assert quarantined.returncode == 0, quarantined.stderr
        assert json.loads(quarantined.stdout) == {"quarantined": 1}
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    sa.text("SELECT count(*) FROM biz_notification_templates WHERE event_key=:k"),
                    {"k": key},
                )
                == 0
            )
            assert conn.scalar(
                sa.text("SELECT maintenance_on FROM ops_notification_rule_maintenance")
            )

        blocked = _run(
            target,
            "end-maintenance",
            "--actor",
            "a",
            "--reason",
            "r",
            "--confirm-isolated",
            extra_env=env,
        )
        assert blocked.returncode == 1
        assert "UNRESOLVED_RECORDS" in blocked.stdout

        restored = _run(
            target,
            "restore",
            "--actor",
            "bob",
            "--reason",
            "restore",
            "--confirm-isolated",
            extra_env=env,
        )
        assert restored.returncode == 0, restored.stderr
        assert json.loads(restored.stdout)["restored"] == 1

        ended = _run(
            target,
            "end-maintenance",
            "--actor",
            "bob",
            "--reason",
            "done",
            "--confirm-isolated",
            extra_env=env,
        )
        assert ended.returncode == 0, ended.stderr
        with engine.connect() as conn:
            assert (
                conn.scalar(sa.text("SELECT maintenance_on FROM ops_notification_rule_maintenance"))
                is False
            )

        status = _run(target, "status")
        assert status.returncode == 0
        payload = json.loads(status.stdout)
        assert payload["storage_ready"] is True
        assert payload["maintenance_on"] is False
        assert payload["quarantine_records"] == 1
    finally:
        engine.dispose()


def _metric_document(name: str = "采购逾期草稿", version: int = 1) -> str:
    spec = metric_rule_dict(name=name)
    return json.dumps(
        {
            "format": FORMAT,
            "spec": spec,
            "history": [
                {
                    "version": version,
                    "actor": "seed",
                    "created_at": "2026-12-18T00:00:00+00:00",
                    "spec": spec,
                }
            ],
        },
        ensure_ascii=False,
    )


def test_cli_target_guard_rejects_wrong_database_user_port_host_and_schema(target) -> None:
    """t12 F-03: the CLI resolves and validates the actual settings URL before writing."""

    args = ("quarantine", "--actor", "a", "--reason", "r", "--confirm-isolated")
    extra = {"NOTIFICATION_RULE_QUARANTINE_ISOLATED": "true"}
    options = target.query["options"]
    cases = [
        ("database", target.set(database="notification_p1_prod"), "TARGET_DATABASE_INVALID"),
        ("user", target.set(username="other_user"), "TARGET_USERNAME_INVALID"),
        ("port", target.set(port=5432), "TARGET_PORT_INVALID"),
        ("host", target.set(host="127.0.0.2"), "TARGET_HOST_INVALID"),
        (
            "schema",
            target.set(query={"options": "-csearch_path=public"}),
            "TARGET_SCHEMA_INVALID",
        ),
        (
            "extra-query",
            target.set(query={"options": options, "sslmode": "disable"}),
            "TARGET_SCHEMA_INVALID",
        ),
        ("no-query", target.set(query={}), "TARGET_SCHEMA_INVALID"),
    ]
    for label, url, code in cases:
        env = dict(extra)
        env["TEST_DATABASE_URL"] = url.render_as_string(hide_password=False)
        result = _run(target, *args, extra_env=env)
        assert result.returncode == 2, (label, result.stdout, result.stderr)
        assert code in result.stdout, (label, result.stdout)
        assert "Traceback" not in result.stderr

    wrong_driver = target.set(drivername="postgresql")
    env = dict(extra)
    env["TEST_DATABASE_URL"] = wrong_driver.render_as_string(hide_password=False)
    result = _run(target, *args, extra_env=env)
    assert result.returncode == 2
    assert "NOTIFICATION_RULE_QUARANTINE_TARGET" in result.stdout

    local_env = _run(target, *args, extra_env={"APP_ENV": "local"})
    assert local_env.returncode == 2
    assert "REQUIRES_APP_ENV_TEST" in local_env.stdout

    # Refused URLs must never leak a password or the full URL text.
    leaky = target.set(database="notification_p1_prod", password="super-secret-password")
    env = dict(extra)
    env["TEST_DATABASE_URL"] = leaky.render_as_string(hide_password=False)
    result = _run(target, *args, extra_env=env)
    assert result.returncode == 2
    combined = result.stdout + result.stderr
    assert "super-secret-password" not in combined
    assert leaky.render_as_string(hide_password=False) not in combined
    assert "postgresql+psycopg://" not in combined


def test_target_error_unit_accepts_allowed_hosts_and_rejects_driver() -> None:
    from sqlalchemy.engine import make_url

    from scripts import notification_rule_quarantine as cli

    good = make_url(
        "postgresql+psycopg://notification_p1_test@127.0.0.1:55432/"
        "notification_p1_test?options=-csearch_path%3Dnrq_cli_schema"
    )
    for host in ("127.0.0.1", "localhost", "::1", "172.21.192.1"):
        assert cli._target_error(good.set(host=host)) is None
    assert cli._target_error(good.set(drivername="postgresql")) == cli.TARGET_DRIVER_INVALID
    assert cli._target_error(good.set(username="x")) == cli.TARGET_USERNAME_INVALID
    assert cli._target_error(good.set(database="x")) == cli.TARGET_DATABASE_INVALID
    assert cli._target_error(good.set(port=5432)) == cli.TARGET_PORT_INVALID
    assert cli._target_error(good.set(host="example.com")) == cli.TARGET_HOST_INVALID
    assert cli._target_error(good.set(query={"options": "x"})) == cli.TARGET_SCHEMA_INVALID


def test_cli_help_documents_resolve_conflict() -> None:
    root = subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), "--help"],
        cwd=BACKEND,
        text=True,
        capture_output=True,
        check=False,
    )
    assert root.returncode == 0
    assert "resolve-conflict" in root.stdout
    sub = subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), "resolve-conflict", "--help"],
        cwd=BACKEND,
        text=True,
        capture_output=True,
        check=False,
    )
    assert sub.returncode == 0
    for option in ("--resolution", "--record-id", "--confirm-restore-original"):
        assert option in sub.stdout


def test_cli_missing_maintenance_control_record_fails_closed() -> None:
    """t12 F-02: begin/end-maintenance must not upsert a missing control record."""

    with isolated_database("clinos") as target:
        prepare_0124(target)
        create_notification_template_table(target)
        engine = sa.create_engine(target, hide_parameters=True)
        try:
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "DELETE FROM ops_notification_rule_maintenance "
                        "WHERE control_key='notification_rule_write'"
                    )
                )
            env = {"NOTIFICATION_RULE_QUARANTINE_ISOLATED": "true"}
            begin = _run(
                target,
                "begin-maintenance",
                "--actor",
                "a",
                "--reason",
                "r",
                "--confirm-isolated",
                extra_env=env,
            )
            assert begin.returncode == 1
            assert "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID" in begin.stdout
            with engine.connect() as conn:
                assert (
                    conn.scalar(sa.text("SELECT count(*) FROM ops_notification_rule_maintenance"))
                    == 0
                )
            ended = _run(
                target,
                "end-maintenance",
                "--actor",
                "a",
                "--reason",
                "r",
                "--confirm-isolated",
                extra_env=env,
            )
            assert ended.returncode == 1
            assert "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID" in ended.stdout
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "INSERT INTO ops_notification_rule_maintenance "
                        "(control_key, maintenance_on, updated_by, reason) "
                        "VALUES ('notification_rule_write', false, 'test', 'restore')"
                    )
                )
            status = _run(target, "status")
            payload = json.loads(status.stdout)
            assert payload["storage_ready"] is True
            assert payload["maintenance_state_valid"] is True
        finally:
            engine.dispose()


def _seed_conflict(target, engine, name: str) -> tuple[str, dict]:
    """Quarantine a fresh metric draft and place a valid higher-version conflict row."""

    key = _seed_metric(engine)
    env = {"NOTIFICATION_RULE_QUARANTINE_ISOLATED": "true"}
    quarantined = _run(
        target, "quarantine", "--actor", "a", "--reason", "r", "--confirm-isolated", extra_env=env
    )
    assert quarantined.returncode == 0, quarantined.stderr
    with engine.connect() as conn:
        record = (
            conn.execute(
                sa.text("SELECT * FROM ops_notification_rule_quarantine WHERE event_key=:k"),
                {"k": key},
            )
            .mappings()
            .one()
        )
    original = dict(record["original_row"])
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO biz_notification_templates "
                "(id,event_key,title,body_template,enabled,updated_by,version) "
                "VALUES (:id,:k,'higher',:body,false,'seed',99)"
            ),
            {"id": original["id"], "k": key, "body": _metric_document(name=name, version=99)},
        )
    return key, dict(record)


def test_cli_resolve_conflict_keep_existing_then_end_maintenance() -> None:
    with isolated_database("clires") as target:
        prepare_0124(target)
        create_notification_template_table(target)
        engine = sa.create_engine(target, hide_parameters=True)
        try:
            env = {"NOTIFICATION_RULE_QUARANTINE_ISOLATED": "true"}
            key, record = _seed_conflict(target, engine, "冲突高版本")
            restored = _run(
                target,
                "restore",
                "--actor",
                "bob",
                "--reason",
                "restore",
                "--confirm-isolated",
                extra_env=env,
            )
            assert restored.returncode == 0
            assert json.loads(restored.stdout)["conflicts"] == 1
            blocked = _run(
                target,
                "end-maintenance",
                "--actor",
                "bob",
                "--reason",
                "done",
                "--confirm-isolated",
                extra_env=env,
            )
            assert blocked.returncode == 1
            assert "UNRESOLVED_RECORDS" in blocked.stdout

            resolved = _run(
                target,
                "resolve-conflict",
                "--resolution",
                "keep-existing",
                "--actor",
                "carol",
                "--reason",
                "keep current",
                "--confirm-isolated",
                extra_env=env,
            )
            assert resolved.returncode == 0, resolved.stderr
            payload = json.loads(resolved.stdout)
            assert payload == {
                "resolved": 1,
                "kept_existing": 1,
                "restored_original": 0,
                "already_resolved": 0,
            }
            again = _run(
                target,
                "resolve-conflict",
                "--resolution",
                "keep-existing",
                "--record-id",
                str(record["id"]),
                "--actor",
                "carol",
                "--reason",
                "keep current",
                "--confirm-isolated",
                extra_env=env,
            )
            assert again.returncode == 0
            assert json.loads(again.stdout)["already_resolved"] == 1
            ended = _run(
                target,
                "end-maintenance",
                "--actor",
                "bob",
                "--reason",
                "done",
                "--confirm-isolated",
                extra_env=env,
            )
            assert ended.returncode == 0
            with engine.connect() as conn:
                assert (
                    conn.scalar(
                        sa.text("SELECT maintenance_on FROM ops_notification_rule_maintenance")
                    )
                    is False
                )
        finally:
            engine.dispose()


def test_cli_resolve_conflict_restore_original_needs_explicit_confirmation() -> None:
    with isolated_database("clires2") as target:
        prepare_0124(target)
        create_notification_template_table(target)
        engine = sa.create_engine(target, hide_parameters=True)
        try:
            env = {"NOTIFICATION_RULE_QUARANTINE_ISOLATED": "true"}
            key, record = _seed_conflict(target, engine, "恢复原版冲突")
            restored = _run(
                target,
                "restore",
                "--actor",
                "bob",
                "--reason",
                "restore",
                "--confirm-isolated",
                extra_env=env,
            )
            assert json.loads(restored.stdout)["conflicts"] == 1
            no_confirm = _run(
                target,
                "resolve-conflict",
                "--resolution",
                "restore-original",
                "--actor",
                "carol",
                "--reason",
                "restore original",
                "--confirm-isolated",
                extra_env=env,
            )
            assert no_confirm.returncode == 2
            assert "CONFIRM_RESTORE_ORIGINAL_REQUIRED" in no_confirm.stdout
            confirmed = _run(
                target,
                "resolve-conflict",
                "--resolution",
                "restore-original",
                "--confirm-restore-original",
                "--actor",
                "carol",
                "--reason",
                "restore original",
                "--confirm-isolated",
                extra_env=env,
            )
            assert confirmed.returncode == 0, confirmed.stderr
            assert json.loads(confirmed.stdout)["restored_original"] == 1
            with engine.connect() as conn:
                row = (
                    conn.execute(
                        sa.text(
                            "SELECT body_template,version FROM biz_notification_templates "
                            "WHERE event_key=:k"
                        ),
                        {"k": key},
                    )
                    .mappings()
                    .one()
                )
                assert row["body_template"] == record["original_row"]["body_template"]
                assert row["version"] == 1
                assert (
                    conn.scalar(
                        sa.text(
                            "SELECT restore_status FROM ops_notification_rule_quarantine "
                            "WHERE id=:id"
                        ),
                        {"id": record["id"]},
                    )
                    == "conflict_restored_original"
                )
            ended = _run(
                target,
                "end-maintenance",
                "--actor",
                "bob",
                "--reason",
                "done",
                "--confirm-isolated",
                extra_env=env,
            )
            assert ended.returncode == 0
        finally:
            engine.dispose()


def test_cli_restore_requires_active_maintenance() -> None:
    """T14 F-11: CLI restore fails non-zero when the maintenance state is off."""

    with isolated_database("clirestm") as target:
        prepare_0124(target)
        create_notification_template_table(target)
        engine = sa.create_engine(target, hide_parameters=True)
        try:
            env = {"NOTIFICATION_RULE_QUARANTINE_ISOLATED": "true"}
            key = _seed_metric(engine)
            quarantined = _run(
                target,
                "quarantine",
                "--actor",
                "a",
                "--reason",
                "r",
                "--confirm-isolated",
                extra_env=env,
            )
            assert quarantined.returncode == 0, quarantined.stderr
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "UPDATE ops_notification_rule_maintenance SET maintenance_on=false "
                        "WHERE control_key='notification_rule_write'"
                    )
                )
            blocked = _run(
                target,
                "restore",
                "--actor",
                "bob",
                "--reason",
                "restore",
                "--confirm-isolated",
                extra_env=env,
            )
            assert blocked.returncode == 1
            assert "NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE" in blocked.stdout
            with engine.connect() as conn:
                assert (
                    conn.scalar(
                        sa.text(
                            "SELECT restore_status FROM ops_notification_rule_quarantine "
                            "WHERE event_key=:k"
                        ),
                        {"k": key},
                    )
                    == "quarantined"
                )
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "UPDATE ops_notification_rule_maintenance SET maintenance_on=true "
                        "WHERE control_key='notification_rule_write'"
                    )
                )
            allowed = _run(
                target,
                "restore",
                "--actor",
                "bob",
                "--reason",
                "restore",
                "--confirm-isolated",
                extra_env=env,
            )
            assert allowed.returncode == 0, allowed.stderr
            assert json.loads(allowed.stdout)["restored"] == 1
        finally:
            engine.dispose()


def test_cli_resolve_conflict_requires_active_maintenance() -> None:
    """T14 F-11: CLI resolve-conflict fails non-zero when maintenance is off."""

    with isolated_database("cliresm") as target:
        prepare_0124(target)
        create_notification_template_table(target)
        engine = sa.create_engine(target, hide_parameters=True)
        try:
            env = {"NOTIFICATION_RULE_QUARANTINE_ISOLATED": "true"}
            key, record = _seed_conflict(target, engine, "维护关闭冲突")
            restored = _run(
                target,
                "restore",
                "--actor",
                "bob",
                "--reason",
                "restore",
                "--confirm-isolated",
                extra_env=env,
            )
            assert restored.returncode == 0, restored.stderr
            assert json.loads(restored.stdout)["conflicts"] == 1
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "UPDATE ops_notification_rule_maintenance SET maintenance_on=false "
                        "WHERE control_key='notification_rule_write'"
                    )
                )
            blocked = _run(
                target,
                "resolve-conflict",
                "--resolution",
                "keep-existing",
                "--actor",
                "carol",
                "--reason",
                "keep current",
                "--confirm-isolated",
                extra_env=env,
            )
            assert blocked.returncode == 1
            assert "NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE" in blocked.stdout
            with engine.connect() as conn:
                assert (
                    conn.scalar(
                        sa.text(
                            "SELECT restore_status FROM ops_notification_rule_quarantine "
                            "WHERE id=:id"
                        ),
                        {"id": record["id"]},
                    )
                    == "conflict"
                )
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "UPDATE ops_notification_rule_maintenance SET maintenance_on=true "
                        "WHERE control_key='notification_rule_write'"
                    )
                )
            allowed = _run(
                target,
                "resolve-conflict",
                "--resolution",
                "keep-existing",
                "--actor",
                "carol",
                "--reason",
                "keep current",
                "--confirm-isolated",
                extra_env=env,
            )
            assert allowed.returncode == 0, allowed.stderr
            assert json.loads(allowed.stdout)["resolved"] == 1
        finally:
            engine.dispose()


def test_cli_begin_maintenance_from_valid_false_to_true() -> None:
    """T14 F-11: begin-maintenance can move a valid false record to true."""

    with isolated_database("clibegin") as target:
        prepare_0124(target)
        create_notification_template_table(target)
        env = {"NOTIFICATION_RULE_QUARANTINE_ISOLATED": "true"}
        before = _run(target, "status")
        assert before.returncode == 0
        assert json.loads(before.stdout)["maintenance_on"] is False

        begun = _run(
            target,
            "begin-maintenance",
            "--actor",
            "a",
            "--reason",
            "r",
            "--confirm-isolated",
            extra_env=env,
        )
        assert begun.returncode == 0, begun.stderr
        assert json.loads(begun.stdout)["maintenance_on"] is True

        ended = _run(
            target,
            "end-maintenance",
            "--actor",
            "a",
            "--reason",
            "r",
            "--confirm-isolated",
            extra_env=env,
        )
        assert ended.returncode == 0, ended.stderr
        assert json.loads(ended.stdout)["maintenance_on"] is False
