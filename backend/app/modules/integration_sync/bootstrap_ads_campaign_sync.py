"""Register SP snapshots after 0159. Default to offline preview."""

import argparse
import os

from sqlalchemy import text

from app.db.session import get_session_factory
from app.modules.integration_sync.ad_campaign_job import CRON, KEY, SOURCE, register


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(KEY, SOURCE, CRON, "UTC")
    if not args.apply:
        print("PREVIEW_ONLY")
        return 0
    if os.getenv("WALMART_AD_BOOTSTRAP_AUTHORIZED") != "true":
        print("ADS_BOOTSTRAP_AUTHORIZATION_REQUIRED")
        return 2
    try:
        with get_session_factory().begin() as db:
            db.execute(text("SET LOCAL lock_timeout='3s'"))
            db.execute(
                text("""SELECT 1 FROM biz_ads_campaign_config,
                gov_ads_delivery_coverage,mart_ads_campaign_daily LIMIT 0""")
            )
            if not db.scalar(
                text("""SELECT position('adItemsWithdrawn' in
                pg_get_functiondef('guard_0158_mart_ads_campaign_daily()'::regprocedure))>0""")
            ):
                raise RuntimeError("ADS_WITHDRAW_MIGRATION_REQUIRED")
            result = register(db)
    except Exception as exc:
        print("ADS_BOOTSTRAP_FAILED", type(exc).__name__)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
