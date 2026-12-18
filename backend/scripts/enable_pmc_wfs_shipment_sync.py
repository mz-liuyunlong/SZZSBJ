"""Turn on the PMC WFS shipment board Lingxing syncs (shipment list, shipping list). No request.

两步，各要负责人（Rocky）书面授权（同 scripts/enable_pmc_sync.py）：
1. 只开手动（默认）：PMC_WFS_SYNC_ENABLE_AUTHORIZED=true
   → 任务中心这 2 个同步可手动运行；定时被强制关掉，不会自动运行；先各手动跑一次当作受控探测。
2. 开定时（每天 2 次）：再加 PMC_WFS_SYNC_SCHEDULE_AUTHORIZED=true 重跑 → 之后自动调领星（只读）。
账号：PMC_WFS_SOURCE_ACCOUNT_REF。只改这 2 个接口的开关，不动其他同步。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.session import get_session_factory  # noqa: E402
from app.modules.integration_sync.catalog import (  # noqa: E402
    IntegrationCatalogService,
    PmcDomesticGovernanceBootstrapError,
    validate_pmc_domestic_source_account_ref,
)

AUTHORIZATION_ENV = "PMC_WFS_SYNC_ENABLE_AUTHORIZED"
SOURCE_ACCOUNT_ENV = "PMC_WFS_SOURCE_ACCOUNT_REF"
SCHEDULE_ENV = "PMC_WFS_SYNC_SCHEDULE_AUTHORIZED"


def main() -> int:
    if os.getenv(AUTHORIZATION_ENV, "").casefold() != "true":
        print("PMC_WFS_SYNC_ENABLE_REQUIRES_AUTHORIZATION")
        return 2
    try:
        source_account_ref = validate_pmc_domestic_source_account_ref(
            os.getenv(SOURCE_ACCOUNT_ENV, "")
        )
    except PmcDomesticGovernanceBootstrapError:
        print("PMC_WFS_SOURCE_ACCOUNT_REF_REQUIRED")
        return 2
    schedule = os.getenv(SCHEDULE_ENV, "").casefold() == "true"
    try:
        with get_session_factory()() as session:
            counts = IntegrationCatalogService(session).enable_pmc_wfs_shipment_sync(
                source_account_ref, schedule=schedule
            )
    except Exception:
        print("PMC_WFS_SYNC_ENABLE_FAILED")
        return 1
    if counts is None:
        print("PMC_WFS_SYNC_GOVERNANCE_NOT_BOOTSTRAPPED")
        return 1
    print(f"interfaces={counts['interfaces']}")
    print("outbound_enabled=true")
    print("is_enabled=true")
    if schedule:
        print(f"scheduled_now={counts['scheduled_now']} kept={counts['kept']}")
    else:
        print(f"schedule_off={counts['schedule_off']} (manual only, no automatic runs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
