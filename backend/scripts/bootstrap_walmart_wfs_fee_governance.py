"""登记沃尔玛 WFS 费用报表自动拉取任务（幂等，WF-1）。不调沃尔玛，不打开同步，不开定时。

打开同步、打开定时（建议 */5 * * * *）都在任务中心页面上做；步骤见
docs/runbooks/finance-wfs-fee-report-sync.md。部署AI 按已批准票据运行，需带
WALMART_WFS_FEE_BOOTSTRAP_AUTHORIZED=true。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.session import get_session_factory  # noqa: E402
from app.modules.integration_sync.catalog import IntegrationCatalogService  # noqa: E402

AUTHORIZATION_ENV = "WALMART_WFS_FEE_BOOTSTRAP_AUTHORIZED"


def main() -> int:
    if os.getenv(AUTHORIZATION_ENV, "").casefold() != "true":
        print("WALMART_WFS_FEE_BOOTSTRAP_REQUIRES_AUTHORIZATION")
        return 2
    try:
        with get_session_factory()() as session:
            statuses = IntegrationCatalogService(session).bootstrap_walmart_wfs_fee_governance()
    except Exception:
        print("WALMART_WFS_FEE_BOOTSTRAP_FAILED")
        return 1
    print(f"interface_status={statuses[0]}")
    print(f"retention_policy_status={statuses[1]}")
    print(f"sync_config_status={statuses[2]}")
    print("config_enabled=false schedule_enabled=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
