"""Strict cutover is not permission to run an unsigned worker or change egress."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from app.integrations.walmart import legacy_execution, remote_dispatch, remote_pipeline
from scripts import audit_walmart_strict_cutover as audit


def test_audit_distinguishes_code_and_live_acceptance_without_printing_routes(capsys, monkeypatch):
    monkeypatch.setenv("WFS_CREATION_MODE", "batch")
    monkeypatch.setenv("SZZSBJ_WALMART_WFS_ROUTE", "store-server")
    monkeypatch.setenv("FINANCE_WFS_REPORT_STORES", "synthetic-store")
    monkeypatch.setenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED", "1")
    with pytest.raises(SystemExit) as error:
        audit.main()
    assert error.value.code == 1
    output = capsys.readouterr().out
    assert "STRICT_CUTOVER_READY=NO" in output
    assert "synthetic-store" not in output
    for lane in audit.LANES:
        assert f"{lane}_V3_CODE_WIRED=YES" in output
        assert f"{lane}_LIVE_ACCEPTANCE=NOT_VERIFIED" in output
        assert f"{lane}_ENV_CONFIGURED=YES" in output


def test_strict_mode_blocks_all_legacy_remote_dispatch_entrypoints(monkeypatch, tmp_path):
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    monkeypatch.setenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED", "1")
    route = remote_dispatch.WorkerRoute("HK2612", "synthetic-host", "/synthetic")
    token_supplier = Mock(side_effect=AssertionError("legacy token issuance"))
    with pytest.raises(remote_dispatch.DispatchRejected, match="REMOTE_V3_EXECUTOR_REQUIRED"):
        remote_pipeline.collect_store_read_only(
            store_code="HK2612", operations=("wfs_inventory",), archive_root=tmp_path
        )
    with pytest.raises(remote_dispatch.DispatchRejected, match="REMOTE_V3_EXECUTOR_REQUIRED"):
        legacy_execution.collect_with_legacy_worker(
            route=route,
            store_id="synthetic-store",
            run_id="synthetic-run",
            operations=("wfs_inventory",),
            date_iso="2026-12-15",
            archive_root=tmp_path,
            token_supplier=token_supplier,
            expected_worker_hash="0" * 64,
        )
    with pytest.raises(remote_dispatch.DispatchRejected, match="REMOTE_V3_EXECUTOR_REQUIRED"):
        remote_dispatch.run_existing_worker(
            route=route,
            run_id="synthetic-run",
            operations=("wfs_inventory",),
            token="synthetic-token",
        )
    token_supplier.assert_not_called()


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


def test_wfs_report_planning_refuses_unmigrated_route(monkeypatch):
    from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
        WalmartWfsFeeReportsHandler,
        WalmartWfsFeeSyncError,
    )

    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    with pytest.raises(WalmartWfsFeeSyncError, match="WFS_STORE_SERVER_V3_REQUIRED"):
        WalmartWfsFeeReportsHandler._production_stores()
