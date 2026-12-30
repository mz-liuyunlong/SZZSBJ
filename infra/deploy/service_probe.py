"""Stream to the service's Python interpreter. Never print settings or URLs."""

import json
import os
import sys


def main():
    from app.core.config import get_settings

    service, split, *switches = sys.argv[1:]
    if os.getenv("INTEGRATION_SYNC_SPLIT_ENABLED", "0") != split:
        raise SystemExit("unexpected split mode")
    settings = get_settings()
    settings.sqlalchemy_url()
    if split == "1":
        from app.celery_app import integration_sync_execution_queue, split_sync_enabled

        if (
            not split_sync_enabled()
            or os.getenv("INTEGRATION_SYNC_CONTROL_QUEUE_ENABLED") != "1"
        ):
            raise SystemExit("sync routing disabled")
        for provider, expected in {
            "lingxing": "sync-lingxing",
            "walmart": "sync-walmart",
            "shopify": "integration-sync",
            "woocommerce": "integration-sync",
            "internal": "integration-sync",
            "feishu": "integration-sync",
        }.items():
            if integration_sync_execution_queue(provider) != expected:
                raise SystemExit("unexpected sync route")
        if service == "sync-walmart" and (
            settings.productlist_real_sync_authorized or settings.lingxing_app_secret
        ):
            raise SystemExit("unexpected Lingxing settings")
        if service in ("integration-sync", "sync-lingxing", "sync-walmart"):
            from app.db.session import get_engine

            with get_engine().connect() as db:
                if db.exec_driver_sql("SELECT 1").scalar_one() != 1:
                    raise SystemExit("database probe failed")
    print(json.dumps({k: os.getenv("SZZSBJ_" + k, "0") for k in switches}))


if __name__ == "__main__":
    main()
