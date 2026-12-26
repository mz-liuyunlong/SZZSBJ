"""Offline source and configuration checks. No network or credential output."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
LANES = {
    "PMC_WFS_CREATION": "modules/pmc_wfs/gateway.py",
    "WFS_FEE_REPORTS": "modules/wfs_fees/report_sync/store_route.py",
    "REMOTE_COLLECTION": "integrations/walmart/remote_pipeline.py",
}
OLD_SETTINGS = (
    "SZZSBJ_WALMART_WFS_ROUTE",
    "SZZSBJ_WALMART_WFS_STORE_HOSTS",
    "SZZSBJ_WALMART_REMOTE_ROUTES",
    "FINANCE_WFS_REPORT_STORES",
)
RETIRED = {
    "legacy_execution",
    "legacy_worker_contract",
    "store_server",
    "remote_transfer",
    "wfs_store_exec",
    "token_client",
    "token_broker",
    "worker_artifact",
}


def clean_source(path: Path) -> bool:
    if path.stem in RETIRED:
        return False
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names]
            if isinstance(node, ast.ImportFrom) and node.module:
                names.append(node.module)
            if any(
                set(name.split(".")) & (RETIRED | {"subprocess", "paramiko", "asyncssh"})
                for name in names
            ):
                return False
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in OLD_SETTINGS or re.match(
                r"^\s*(?:/[^\s]*/)?(?:ssh|scp|sftp|rsync)(?:\s|$)", node.value
            ):
                return False
    return True


def main() -> None:
    ok = True
    for lane, file in LANES.items():
        path = APP / file
        present = path.is_file() and "build_production_gateway" in path.read_text(encoding="utf-8")
        print(f"{lane}_GATEWAY_FACTORY={'YES' if present else 'NO'}")
        ok &= present
    for folder in (
        "integrations/walmart",
        "modules/walmart_remote",
        "modules/pmc_wfs",
        "modules/wfs_fees",
        "modules/walmart_scf",
        "modules/finance_walmart",
    ):
        root = APP / folder
        if not root.is_dir() or not all(clean_source(p) for p in root.rglob("*.py")):
            ok = False
            print(f"CHECK_SOURCE={folder}")
    for file in ("handlers/walmart_wfs_fee_reports.py", "walmart_wfs_fee_catalog.py"):
        path = APP / "modules/integration_sync" / file
        if not path.is_file() or not clean_source(path):
            ok = False
            print(f"CHECK_SOURCE={file}")
    print(f"BUSINESS_SSH_SOURCE_CHECK={'PASS' if ok else 'FAIL'}")
    stale = any(os.environ.get(key, "").strip() for key in OLD_SETTINGS)
    print(f"RETIRED_SETTINGS_PRESENT={'YES' if stale else 'NO'}")
    print("LIVE_CLOUD_ACCEPTANCE=NOT_RUN")
    print("STRICT_CUTOVER_READY=NOT_ASSESSED")
    if stale or not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
