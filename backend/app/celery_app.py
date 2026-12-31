from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

from celery import Celery
from celery.schedules import crontab
from kombu import Exchange, Queue

APP_NAME = "szzsbj"
BROKER_URL_ENV = "CELERY_BROKER_URL"
REQUIRE_BROKER_ENV = "SZZSBJ_CELERY_REQUIRE_BROKER"
APP_ENV_ENV = "APP_ENV"

MEDIA_QUEUE = "media"
INTEGRATION_QUEUE = "integration"
INTEGRATION_CONTROL_QUEUE = "integration-control"
INTEGRATION_SYNC_QUEUE = "integration-sync"
OPERATION_LOG_QUEUE = "operation-logs"
NOTIFICATION_QUEUE = "notifications"
AI_QUEUE = "ai-keyword"

TASK_IMPORTS = (
    "app.modules.media_assets.tasks",
    "app.modules.integration_sync.tasks",
    "app.modules.integration_sync.ad_campaign_tasks",
    "app.modules.ads_billing.daily",
    "app.modules.listing_match.tasks",
    "app.modules.walmart_scf.tasks",
    "app.modules.walmart_remote.tasks",
    "app.modules.walmart_bills.tasks",
    "app.modules.wfs_fees.tasks",
    "app.modules.settlement_profit.tasks",
    "app.modules.operation_logs.tasks",
    "app.modules.business_connectors.tasks",
    "app.modules.listing_rule_config.tasks",
    "app.modules.clearance.tasks",
    "app.modules.new_products.trust_tasks",  # PR337_TRUST_EVIDENCE_V7_0092
    "app.modules.new_products.pr337_daily_tasks",  # PR337_DAILY_PERSIST_V1
    "app.modules.ai_runtime.tasks",
    "app.modules.new_products.unified_tasks",
    "app.modules.new_products.sku_progress_tasks",
    "app.modules.alert_scripts.tasks",
    "app.modules.pmc_wfs.board_tasks",
)

TASK_ROUTES = {
    "media_assets.*": {"queue": MEDIA_QUEUE, "routing_key": MEDIA_QUEUE},
    "operation_logs.*": {"queue": OPERATION_LOG_QUEUE, "routing_key": OPERATION_LOG_QUEUE},
    "business_connectors.*": {"queue": NOTIFICATION_QUEUE, "routing_key": NOTIFICATION_QUEUE},
    "listing_evaluation.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "listing_lifecycle.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "clearance.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "new_products.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "ai_runtime.*": {"queue": AI_QUEUE, "routing_key": AI_QUEUE},
    "walmart_scf.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "walmart_remote.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "pmc_wfs.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "walmart_bills.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "wfs_fees.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "settlement_profit.*": {"queue": INTEGRATION_QUEUE, "routing_key": INTEGRATION_QUEUE},
    "alert_scripts.*": {"queue": NOTIFICATION_QUEUE, "routing_key": NOTIFICATION_QUEUE},
    "integration_sync.*": {
        "queue": INTEGRATION_QUEUE,
        "routing_key": INTEGRATION_QUEUE,
    },
}


def _env_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def integration_sync_execution_queue_enabled() -> bool:
    """Enable only after the dedicated single-concurrency consumer is ready."""
    return _env_truthy(os.getenv("INTEGRATION_SYNC_EXECUTION_QUEUE_ENABLED"))


SYNC_QUEUES = {
    "lingxing": "sync-lingxing",
    "walmart": "sync-walmart",
    "internal": INTEGRATION_SYNC_QUEUE,
    "shopify": INTEGRATION_SYNC_QUEUE,
    "woocommerce": INTEGRATION_SYNC_QUEUE,
    "feishu": INTEGRATION_SYNC_QUEUE,
}


def split_sync_enabled() -> bool:
    return integration_sync_execution_queue_enabled() and _env_truthy(
        os.getenv("INTEGRATION_SYNC_SPLIT_ENABLED")
    )


def integration_sync_execution_queue(provider: str | None = None) -> str:
    if split_sync_enabled() and provider is not None:
        return SYNC_QUEUES[provider]
    return (
        INTEGRATION_SYNC_QUEUE if integration_sync_execution_queue_enabled() else INTEGRATION_QUEUE
    )


def _is_production_env() -> bool:
    return (os.environ.get(APP_ENV_ENV) or "").strip().lower() == "production"


def sku_progress_refresh_enabled() -> bool:
    """Production default on; explicit false/invalid values stop both Beat and worker."""
    return _is_production_env() and _env_truthy(
        os.getenv("SZZSBJ_SKU_PROGRESS_REFRESH_ENABLED", "1")
    )


def get_broker_url(*, require: bool | None = None) -> str:
    """Return the Celery broker URL with a fail-closed production guard."""
    broker_url = (os.environ.get(BROKER_URL_ENV) or "").strip()
    if broker_url:
        return broker_url

    require_broker = (
        _env_truthy(os.environ.get(REQUIRE_BROKER_ENV)) or _is_production_env()
        if require is None
        else require
    )
    if require_broker:
        raise RuntimeError("CELERY_BROKER_URL must be configured before starting a Celery worker.")

    # Local tests need importability without a broker service. Production is guarded above.
    return "memory://"


def create_celery_app(
    *,
    broker_url: str | None = None,
    require_broker: bool | None = None,
) -> Celery:
    effective_broker_url = (broker_url or "").strip() or get_broker_url(require=require_broker)
    exchange = Exchange(APP_NAME, type="direct")
    celery = Celery(APP_NAME, broker=effective_broker_url, include=TASK_IMPORTS)

    celery.conf.update(
        broker_url=effective_broker_url,
        task_queues=(
            Queue(MEDIA_QUEUE, exchange, routing_key=MEDIA_QUEUE),
            Queue(INTEGRATION_QUEUE, exchange, routing_key=INTEGRATION_QUEUE),
            Queue(OPERATION_LOG_QUEUE, exchange, routing_key=OPERATION_LOG_QUEUE),
            Queue(NOTIFICATION_QUEUE, exchange, routing_key=NOTIFICATION_QUEUE),
            Queue(AI_QUEUE, exchange, routing_key=AI_QUEUE),
        ),
        task_routes=TASK_ROUTES,
        task_default_queue=INTEGRATION_QUEUE,
        task_default_exchange=APP_NAME,
        task_default_exchange_type="direct",
        task_default_routing_key=INTEGRATION_QUEUE,
        task_create_missing_queues=False,
        result_backend=None,
        task_ignore_result=True,
        worker_prefetch_multiplier=1,
        worker_hijack_root_logger=False,
        timezone="UTC",
        enable_utc=True,
        beat_schedule={
            "operation-logs-mirror-incremental": {
                "task": "operation_logs.mirror_incremental",
                "schedule": crontab(minute=0, hour="0,5,10,13"),
            },
            "operation-logs-mirror-reconcile": {
                "task": "operation_logs.mirror_reconcile",
                "schedule": crontab(hour=3, minute=0),
            },
            "business-notifications-retry": {
                "task": "business_connectors.notification_tick",
                "schedule": 60.0,
            },
            "listing-match-tick": {
                "task": "listing_match.tick",
                "schedule": 15.0,
                "options": {"expires": 14, "queue": INTEGRATION_QUEUE},
            },
            "walmart-report-429-readback": {
                "task": "walmart_scf.reconcile_report_throttles",
                "schedule": 300.0,
                "options": {"expires": 270},
            },
            "walmart-remote-recovery": {
                "task": "walmart_remote.recovery_tick",
                "schedule": 600.0,
            },
            "walmart-remote-scheduler": {
                "task": "walmart_remote.scheduler_tick",
                "schedule": 600.0,
            },
            "ads-campaign-reconcile": {
                "task": "integration_sync.ads_campaign_reconcile",
                "schedule": crontab(minute="7,22,37,52"),
                "options": {
                    "queue": integration_sync_execution_queue("lingxing"),
                    "routing_key": integration_sync_execution_queue("lingxing"),
                    "expires": 600,
                },
            },
            "integration-sync-scheduler": {
                "task": "integration_sync.scheduler_tick",
                "schedule": 60.0,
            },
            # WFS 货件看板（PMC PR-4）：来源有新同步或换了一天才重算，否则只查一次就返回
            "pmc-wfs-shipment-board-tick": {
                "task": "pmc_wfs.shipment_board_tick",
                "schedule": 300.0,
                "options": {"expires": 290},
            },
            # 订单审核重算队列兜底（#377）：有可取的行才扫，空队列只一条 SELECT
            "settlement-order-review-recalc-sweep": {
                "task": "settlement_profit.order_review_recalc_sweep",
                "schedule": 600.0,
            },
            # 告警脚本第一批（见 app/modules/alert_scripts）。
            # 全部使用 UTC：01:00 UTC = 09:00 台北时间。
            "alert-scripts-sale-no-order": {
                "task": "alert_scripts.sale_no_order",
                "schedule": crontab(hour=1, minute=0),
            },
            "alert-scripts-sale-low-margin": {
                "task": "alert_scripts.sale_low_margin",
                "schedule": crontab(hour=1, minute=45, day_of_week="1,4"),
            },
            "alert-scripts-sale-11": {
                "task": "alert_scripts.sale_11",
                "schedule": crontab(hour=1, minute=30),
            },
            # 08:00–22:00 Asia/Shanghai, including the 22:00 scan.
            "alert-scripts-ads-04": {
                "task": "alert_scripts.ads_04",
                "schedule": crontab(hour="0-14", minute=0),
            },
            "alert-scripts-wfs-arrival": {
                "task": "alert_scripts.wfs_arrival",
                "schedule": crontab(hour=1, minute=20),
            },
            "alert-scripts-wfs-no-ads": {
                "task": "alert_scripts.wfs_no_ads",
                "schedule": crontab(hour=1, minute=30),
            },
            "alert-scripts-prod-09": {
                "task": "alert_scripts.prod_09",
                "schedule": crontab(hour=1, minute=50, day_of_week="1,4"),
            },
            # WFSFEE-01 每天 10:10（上海）= 02:10 UTC，扫描当天立案的 WFS 费用异常案。
            "alert-scripts-wfs-fee-anomaly": {
                "task": "alert_scripts.wfs_fee_anomaly",
                "schedule": crontab(hour=2, minute=10),
            },
            # 告警补全 W-01: REPORT-03/04/05 业绩播报（UTC 01:05 = 台北 09:05）。
            "alert-scripts-report-03": {
                "task": "alert_scripts.report_03",
                "schedule": crontab(hour=1, minute=5),
            },
            "alert-scripts-report-04": {
                "task": "alert_scripts.report_04",
                "schedule": crontab(hour=1, minute=5, day_of_week="1"),
            },
            "alert-scripts-report-05": {
                "task": "alert_scripts.report_05",
                "schedule": crontab(hour=1, minute=5, day_of_month="1"),
            },
        },
    )
    # Recovery ticks accumulate without a consumer. Keep manual AI jobs routable.
    if _env_truthy(os.getenv("SZZSBJ_AI_KEYWORD_RECOVERY_ENABLED")):
        celery.conf.beat_schedule = {
            **celery.conf.beat_schedule,
            "ai-keyword-recovery": {
                "task": "ai_runtime.recover_keyword_jobs",
                "schedule": 60.0,
            },
        }
    # Opt-in only after a dedicated consumer has been provisioned. Existing
    # queues and schedules stay intact on deployments without that consumer.
    if _env_truthy(os.getenv("INTEGRATION_SYNC_CONTROL_QUEUE_ENABLED")):
        celery.conf.task_queues = (
            *celery.conf.task_queues,
            Queue(INTEGRATION_CONTROL_QUEUE, exchange, routing_key=INTEGRATION_CONTROL_QUEUE),
        )
        celery.conf.beat_schedule = {
            **celery.conf.beat_schedule,
            "integration-sync-scheduler": {
                **celery.conf.beat_schedule["integration-sync-scheduler"],
                "options": {
                    "queue": INTEGRATION_CONTROL_QUEUE,
                    "routing_key": INTEGRATION_CONTROL_QUEUE,
                    "expires": 60,
                },
            },
        }
    if os.getenv("ADS_QUEUE_ENABLED") == "1":
        celery.conf.beat_schedule["ads-device-transfer"] = {
            "task": "ads_billing.transfer",
            "schedule": 5.0,
            "options": {"expires": 10, "queue": INTEGRATION_QUEUE},
        }
    if integration_sync_execution_queue_enabled():
        celery.conf.task_queues = (
            *celery.conf.task_queues,
            *(
                Queue(name, exchange, routing_key=name)
                for name in (
                    sorted(set(SYNC_QUEUES.values()))
                    if split_sync_enabled()
                    else [INTEGRATION_SYNC_QUEUE]
                )
            ),
        )
        # Exact route must precede the integration_sync.* wildcard.
        celery.conf.task_routes = {
            "integration_sync.execute_sync_run": {
                "queue": INTEGRATION_SYNC_QUEUE,
                "routing_key": INTEGRATION_SYNC_QUEUE,
            },
            **TASK_ROUTES,
        }
    # 0097 沃尔玛对账报表打款额：只有生产 + SZZSBJ_WALMART_RECON_PAYOUT_ENABLED=1 才排期；
    # 每周三上海 04:30（UTC 周二 20:30），在领星账单同步（周三 03:00）之后。
    if _is_production_env() and _env_truthy(os.getenv("SZZSBJ_WALMART_RECON_PAYOUT_ENABLED")):
        celery.conf.beat_schedule = {
            **celery.conf.beat_schedule,
            "walmart-bills-recon-payout-weekly": {
                "task": "walmart_bills.recon_payout_sync",
                "schedule": crontab(minute=30, hour=20, day_of_week="2"),
            },
        }
    # Never enqueue disabled clearance ticks; unrelated Beat entries are untouched.
    if _is_production_env() and _env_truthy(os.getenv("SZZSBJ_CLEARANCE_AUTO_ENABLED")):
        celery.conf.beat_schedule = {
            **celery.conf.beat_schedule,
            "clearance-la-daily-scheduler": {
                "task": "clearance.scheduler_tick",
                "schedule": crontab(
                    minute=0,
                    hour=0,
                    nowfun=lambda: datetime.now(ZoneInfo("America/Los_Angeles")),
                ),
            },
        }
    # 0094 local verification: reuse the current Celery Beat instance.
    # No production schedule is added; catalog auto ingest starts only after
    # the local test DB has migrated, as enforced in ad_catalog_tick.
    if (os.getenv(APP_ENV_ENV) or "").strip().lower() in {"local", "dev", "development"}:
        celery.conf.beat_schedule = {
            **celery.conf.beat_schedule,
            "walmart-ad-catalog-local-incremental": {
                "task": "new_products.ad_catalog_tick",
                "schedule": 600.0,
            },
        }
    # Exactly one PR337 scoring scheduler, independent of the SKU projection refresh.
    # LA calendar midnight, DST-aware, while all unrelated jobs keep UTC.
    if _is_production_env() and _env_truthy(os.getenv("SZZSBJ_NEW_PRODUCTS_DAILY_ENABLED")):
        from app.modules.new_products.la_midnight_schedule import LosAngelesMidnightSchedule

        celery.conf.beat_schedule = {
            **celery.conf.beat_schedule,
            "new-products-la-midnight": {
                "task": "new_products.daily_score_tick",
                "schedule": LosAngelesMidnightSchedule(app=celery),
            },
        }
    if sku_progress_refresh_enabled():
        celery.conf.beat_schedule = {
            **celery.conf.beat_schedule,
            "new-products-sku-progress-refresh": {
                "task": "new_products.sku_progress_refresh",
                "schedule": 600.0,
            },
        }
    return celery


celery_app = create_celery_app()
