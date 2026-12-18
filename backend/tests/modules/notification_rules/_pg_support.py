"""Isolated synthetic PostgreSQL helpers for notification-rules P1 tests."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
REVISION_0122 = "20261215_0122_woo_site_coverage"
REVISION_0124 = "20261218_0124_notification_quarantine"


def admin_url() -> URL:
    raw = os.environ.get("TEST_DATABASE_URL")
    if not raw or os.environ.get("APP_ENV") != "test":
        pytest.skip("notification P1 PostgreSQL tests require APP_ENV=test + TEST_DATABASE_URL")
    url = make_url(raw)
    if (
        url.drivername != "postgresql+psycopg"
        or url.host not in {"127.0.0.1", "localhost", "::1", "172.21.192.1"}
        or not url.port
        or url.username != "notification_p1_test"
        or url.database != "notification_p1_test"
        or url.query
    ):
        pytest.fail("refusing PostgreSQL target outside the dedicated notification_p1_test cluster")
    return url


@contextmanager
def isolated_database(label: str) -> Iterator[URL]:
    """Yield a URL whose connections use a fresh synthetic schema in the allowed DB.

    pg_hba.conf only admits the notification_p1_test database, so the test isolation
    unit is a schema (search_path) rather than a new database.
    """

    url = admin_url()
    schema = f"nrq_{label[:20]}_{uuid4().hex[:16]}"
    with psycopg.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        dbname=url.database,
        autocommit=True,
    ) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        yield url.set(query={"options": f"-csearch_path={schema}"})
    finally:
        with psycopg.connect(
            host=url.host,
            port=url.port,
            user=url.username,
            password=url.password,
            dbname=url.database,
            autocommit=True,
        ) as admin:
            admin.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
            )


def alembic(
    target: URL, revision: str, command: str = "upgrade"
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["APP_ENV"] = "test"
    env["TEST_DATABASE_URL"] = target.render_as_string(hide_password=False)
    env["PYTHONUTF8"] = "1"
    env.pop("PRODUCTION_MIGRATIONS_AUTHORIZED", None)
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "alembic", command, revision],
        cwd=BACKEND_ROOT,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )


def prepare_0124(target: URL) -> None:
    """Mark the schema at baseline 0122 then run only the 0124 migration.

    The full historical chain has baseline-only assumptions (for example 0036 reads
    public.* by absolute name), so the isolated synthetic schema starts at the
    documented baseline revision without executing unrelated old migrations.
    """

    stamped = alembic(target, REVISION_0122, command="stamp")
    assert stamped.returncode == 0, stamped.stderr
    upgraded = alembic(target, REVISION_0124)
    assert upgraded.returncode == 0, upgraded.stderr


NOTIFICATION_TEMPLATE_DDL = """
CREATE TABLE biz_notification_templates (
    id uuid PRIMARY KEY,
    event_key varchar(80) NOT NULL UNIQUE,
    version integer NOT NULL DEFAULT 1,
    title varchar(120) NOT NULL,
    body_template text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    updated_by varchar(128) NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
)
"""


def create_notification_template_table(target: URL) -> None:
    created = create_engine(target, hide_parameters=True)
    try:
        with created.begin() as conn:
            conn.execute(text(NOTIFICATION_TEMPLATE_DDL))
    finally:
        created.dispose()


def version(target: URL) -> list[str]:
    created = create_engine(target, hide_parameters=True)
    try:
        with created.connect() as conn:
            rows = conn.execute(text("SELECT version_num FROM alembic_version ORDER BY 1")).all()
            return [row[0] for row in rows]
    finally:
        created.dispose()
