"""Strict cutover is not permission to run an unsigned worker or change egress."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from app.integrations.walmart import legacy_execution, remote_dispatch, remote_pipeline
from scripts import audit_walmart_strict_cutover as audit


def test_audit_exposes_unmigrated_lanes_without_printing_routes(capsys, monkeypatch):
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
    for lane in audit.UNMIGRATED_LANES:
        assert f"{lane}_V3_MIGRATED=NO" in output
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
