"""Run isolated WFS regressions on a new, disposable PostgreSQL instance."""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree

import psycopg


def main():
    backend = Path(__file__).resolve().parents[1]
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
    with tempfile.TemporaryDirectory(prefix="szzsbj-wfs-evidence.", dir="/tmp") as d:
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
                "fixture",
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
                user="fixture",
                password=password,
                autocommit=True,
            ) as cx:
                if cx.execute("show data_directory").fetchone()[0] != str(data):
                    raise RuntimeError("Unexpected cluster")
                cx.execute("CREATE DATABASE wfs_dev_test")
            report = root / "tests.xml"
            env["WFS_TEST_CLUSTER"] = str(root)
            tests = backend / "tests/modules/warehouse_wfs"
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-rs",
                    "--tb=short",
                    "-p",
                    "no:cacheprovider",
                    "--junitxml",
                    report,
                    tests / "test_fee_evidence_isolated_pg.py",
                    tests / "test_wfs_v12.py",
                    tests / "test_release_replay_pg.py",
                ],
                cwd=backend,
                check=True,
                env=env,
            )
            xml = ElementTree.parse(report)
            cases = xml.findall(".//testcase")
            expected = (
                21
                if (backend / "alembic/versions/20261226_0157_base_data_capture.py").exists()
                else 19
            )
            core = sum(
                c.get("classname", "").endswith("test_fee_evidence_isolated_pg") for c in cases
            )
            if core < expected or any(
                list(c) and any(c.find(tag) is not None for tag in ("skipped", "failure", "error"))
                for c in cases
            ):
                raise SystemExit("Incomplete WFS PostgreSQL acceptance")
            print(f"WFS PostgreSQL verified: {core} original, {len(cases)} total, zero skips")
            # These tests need real PostgreSQL, unlike the settings-free unit suite.
            ads = tests.parent / "new_products/test_testing_profit_ads_postgresql.py"
            url = f"postgresql+psycopg://fixture:{password}@127.0.0.1:{port}/wfs_dev_test"
            subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "--junitxml", report, ads],
                cwd=backend,
                check=True,
                env=dict(env, TEST_DATABASE_URL=url),
            )
            results = ElementTree.parse(report).findall(".//testcase")
            if len(results) < 2 or any(c.find("skipped") is not None for c in results):
                raise SystemExit("Incomplete testing-profit PostgreSQL acceptance")
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=True)


if __name__ == "__main__":
    main()
