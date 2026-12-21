"""Preview task-center ad rows. Registration requires explicit authorization."""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.session import get_session_factory  # noqa: E402
from app.modules.integration_sync.ad_daily import INTERFACES  # noqa: E402
from app.modules.integration_sync.catalog import IntegrationCatalogService  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--source-account-ref", required=True)
    args = parser.parse_args()
    for interface in INTERFACES:
        print(interface)
    if not args.apply:
        print("PREVIEW_ONLY: existing settings preserved, new schedules disabled")
        return 0
    if os.getenv("WALMART_AD_BOOTSTRAP_AUTHORIZED") != "true":
        print("ADS_BOOTSTRAP_AUTHORIZATION_REQUIRED")
        return 2
    try:
        with get_session_factory()() as session:
            result = IntegrationCatalogService(session).bootstrap_data_pages_governance(
                args.source_account_ref, ads_only=True
            )
            print(f"configs_created={result.sync_configs_created}")
    except Exception:
        print("ADS_BOOTSTRAP_FAILED")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
