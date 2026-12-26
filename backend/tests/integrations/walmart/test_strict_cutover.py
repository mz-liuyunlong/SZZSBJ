"""Strict cutover is not permission to run an unsigned worker or change egress."""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.integrations.walmart import remote_dispatch, remote_pipeline
from scripts import audit_walmart_strict_cutover as audit


def test_audit_separates_source_from_deployment(capsys, monkeypatch):
    for key in audit.OLD_SETTINGS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED", "1")
    audit.main()
    output = capsys.readouterr().out
    assert "BUSINESS_SSH_SOURCE_CHECK=PASS" in output
    assert "STRICT_CUTOVER_READY=NOT_ASSESSED" in output
    for lane in audit.LANES:
        assert f"{lane}_GATEWAY_FACTORY=YES" in output
    monkeypatch.setenv("FINANCE_WFS_REPORT_STORES", "synthetic-store")
    with pytest.raises(SystemExit, match="1"):
        audit.main()
    output = capsys.readouterr().out
    assert "RETIRED_SETTINGS_PRESENT=YES" in output
    assert "synthetic-store" not in output


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess as sp",
        "from paramiko import SSHClient",
        "from . import legacy_execution",
        'run(["scp", "file"])',
        'run("ssh host")',
        'run(["/usr/bin/ssh", "host"])',
    ],
)
def test_reintroduced_transport_fails_audit(tmp_path, source):
    path = tmp_path / "transport.py"
    path.write_text(source, encoding="utf-8")
    assert not audit.clean_source(path)


def test_strict_mode_requires_verified_v3_executor(monkeypatch, tmp_path):
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    monkeypatch.setenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED", "1")
    with pytest.raises(remote_dispatch.DispatchRejected, match="REMOTE_V3_EXECUTOR_REQUIRED"):
        remote_pipeline.collect_store_read_only(
            store_code="HK2612", operations=("wfs_inventory",), archive_root=tmp_path
        )


def test_strict_mode_prevents_legacy_scheduling_and_preserves_queued_jobs(monkeypatch):
    from datetime import UTC, datetime
    from uuid import uuid4

    from app.modules.walmart_remote import schedule, tasks

    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    monkeypatch.setenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED", "1")
    monkeypatch.setenv("SZZSBJ_WALMART_REMOTE_SCHEDULE_ENABLED", "1")
    session = Mock()
    monkeypatch.setattr(tasks, "get_session_factory", Mock(side_effect=AssertionError("database")))
    job_id = uuid4()
    assert schedule.queue_due_stores(session, now=datetime(2026, 12, 16, 19, tzinfo=UTC)) == []
    session.scalars.assert_not_called()
    with pytest.raises(remote_dispatch.DispatchRejected, match="REMOTE_V3_EXECUTOR_REQUIRED"):
        tasks.dispatch_remote_job(job_id)
    tasks.scheduler_tick()
    tasks.execute_remote_job(str(job_id))


def test_wfs_report_planning_requires_mapping_in_strict_mode(monkeypatch):
    from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
        WalmartWfsFeeReportsHandler,
        WalmartWfsFeeSyncError,
    )

    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    monkeypatch.delenv("SZZSBJ_WALMART_SCF_STORE_ID_MAP", raising=False)
    with pytest.raises(WalmartWfsFeeSyncError, match="WFS_REPORT_MAPPING_MISSING"):
        WalmartWfsFeeReportsHandler._production_stores()


def test_business_factory_has_no_store_server_fallback(monkeypatch):
    from app.db import session
    from app.modules.pmc_wfs import gateway
    from app.modules.walmart_scf import persistence

    monkeypatch.setattr(session, "get_session_factory", lambda: object())

    def unavailable(factory):
        raise RuntimeError

    monkeypatch.setattr(persistence, "build_production_gateway", unavailable)
    monkeypatch.setenv("SZZSBJ_WALMART_WFS_ROUTE", "store-server")
    monkeypatch.setenv("WFS_CREATION_MODE", "batch")
    assert gateway.get_creation_gateway().code == "WFS_GATEWAY_UNAVAILABLE"
    assert not hasattr(gateway, "_store_server_gateway")


def test_executor_imports_from_packaged_sources_only(tmp_path):
    from scripts import build_walmart_scf_direct_bundle as bundle

    root = Path(bundle.__file__).resolve().parents[1]
    archive = tmp_path / "executor.zip"
    with zipfile.ZipFile(archive, "w") as output:
        for parent in ("app", "app/integrations", "app/integrations/walmart"):
            output.writestr(f"{parent}/__init__.py", "")
        output.writestr("index.py", bundle.ENTRYPOINT)
        for module in bundle.MODULES:
            path = bundle.PACKAGE / module
            output.write(root / path, path.as_posix())

    # No checkout or PYTHONPATH to mask a missing transitive dependency.
    probe = """
import sys
sys.path.insert(0, sys.argv[1])
import index
assert callable(index.main_handler)
assert not any(name.endswith((".token_broker", ".token_client")) for name in sys.modules)
"""
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", probe, str(archive)],
        cwd=tmp_path,
        check=True,
        timeout=30,
    )
