"""Disposable local PostgreSQL for Listing acceptance. Never use an existing DSN."""

import os
import secrets
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

import psycopg
import pytest


@pytest.fixture(scope="session")
def listing_cluster():
    pg = shutil.which("initdb")
    if not pg:
        bins = sorted(
            Path("/usr/lib/postgresql").glob("*/bin/initdb"), key=lambda p: int(p.parents[1].name)
        )
        if not bins:
            raise SystemExit("PostgreSQL server binaries required")
        pg = bins[-1]
    bindir = Path(pg).parent
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PG", "SZZSBJ_", "WFS_"))
        and k not in {"DATABASE_URL", "TEST_DATABASE_URL", "PYTEST_ADDOPTS"}
    }
    env.update(APP_ENV="test", PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="listing-match-pg.", dir="/tmp") as d:
        root = Path(d).resolve()
        password = secrets.token_hex(24)
        pwfile = root / "password"
        pwfile.write_text(password + "\n")
        pwfile.chmod(0o600)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        data = root / "data"
        subprocess.run(
            [
                bindir / "initdb",
                "-D",
                data,
                "-U",
                "domestic_chain_ci",
                "--pwfile",
                pwfile,
                "--no-locale",
                "-E",
                "UTF8",
                "--auth=scram-sha-256",
            ],
            check=True,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        ctl = [bindir / "pg_ctl", "-D", data, "-w"]
        subprocess.run(
            [
                *ctl,
                "-o",
                f"-c unix_socket_directories='' -p {port} -c listen_addresses=127.0.0.1 -F",
                "-l",
                root / "pg.log",
                "start",
            ],
            check=True,
            env=env,
        )
        try:
            with psycopg.connect(
                host="127.0.0.1",
                port=port,
                dbname="postgres",
                user="domestic_chain_ci",
                password=password,
                autocommit=True,
            ) as cx:
                if cx.execute("show data_directory").fetchone()[0] != str(data):
                    raise RuntimeError("Unexpected cluster")
                cx.execute("CREATE DATABASE domestic_chain_ci")
            yield (
                f"postgresql+psycopg://domestic_chain_ci:{password}"
                f"@127.0.0.1:{port}/domestic_chain_ci"
            )
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=True)


@pytest.fixture
def listing_db(listing_cluster, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("PRODUCTION_MIGRATIONS_AUTHORIZED", raising=False)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DOMESTIC_CHAIN_DB_TESTS", "1")
    monkeypatch.setenv("TEST_DATABASE_URL", listing_cluster)
    from tests.db.domestic_postgresql_support import admin_url

    return admin_url()
