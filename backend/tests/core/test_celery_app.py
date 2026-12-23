from __future__ import annotations

import importlib

import pytest

from app.celery_app import (
    AI_QUEUE,
    BROKER_URL_ENV,
    INTEGRATION_QUEUE,
    MEDIA_QUEUE,
    NOTIFICATION_QUEUE,
    OPERATION_LOG_QUEUE,
    REQUIRE_BROKER_ENV,
    TASK_IMPORTS,
    TASK_ROUTES,
    create_celery_app,
    get_broker_url,
)


def test_task_routes_are_queue_isolated() -> None:
    assert TASK_ROUTES["media_assets.*"]["queue"] == MEDIA_QUEUE
    assert TASK_ROUTES["integration_sync.*"]["queue"] == INTEGRATION_QUEUE
    assert TASK_ROUTES["operation_logs.*"]["queue"] == OPERATION_LOG_QUEUE
    assert TASK_ROUTES["business_connectors.*"]["queue"] == NOTIFICATION_QUEUE
    assert TASK_ROUTES["ai_runtime.*"]["queue"] == AI_QUEUE
    assert TASK_ROUTES["media_assets.*"]["queue"] != TASK_ROUTES["integration_sync.*"]["queue"]


def test_celery_app_declares_only_expected_queues() -> None:
    celery = create_celery_app(broker_url="memory://")

    assert celery.conf.task_routes == TASK_ROUTES
    assert {queue.name for queue in celery.conf.task_queues} == {
        MEDIA_QUEUE,
        INTEGRATION_QUEUE,
        OPERATION_LOG_QUEUE,
        NOTIFICATION_QUEUE,
        AI_QUEUE,
    }
    assert celery.conf.task_create_missing_queues is False
    assert celery.conf.task_default_queue == INTEGRATION_QUEUE
    assert celery.conf.broker_url == "memory://"
    assert "app.modules.ai_runtime.tasks" in TASK_IMPORTS
    assert "app.modules.approvals.tasks" not in TASK_IMPORTS
    assert "approvals.*" not in TASK_ROUTES
    assert "approval-reminder-scheduler" not in celery.conf.beat_schedule
    assert celery.conf.beat_schedule["business-notifications-retry"] == {
        "task": "business_connectors.notification_tick",
        "schedule": 60.0,
    }
    assert celery.conf.beat_schedule["integration-sync-scheduler"] == {
        "task": "integration_sync.scheduler_tick",
        "schedule": 60.0,
    }
    # 订单审核重算队列兜底（#377）：每 10 分钟，有可取的行才扫
    assert celery.conf.beat_schedule["settlement-order-review-recalc-sweep"] == {
        "task": "settlement_profit.order_review_recalc_sweep",
        "schedule": 600.0,
    }


@pytest.mark.parametrize("value", [None, "", "0", "false", "off", "unexpected"])
def test_keyword_recovery_is_opt_in(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    key = "SZZSBJ_AI_KEYWORD_RECOVERY_ENABLED"
    if value is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("INTEGRATION_SYNC_CONTROL_QUEUE_ENABLED", "1")
    disabled = create_celery_app(broker_url="memory://")
    assert "ai-keyword-recovery" not in disabled.conf.beat_schedule
    assert all(
        entry["task"] != "ai_runtime.recover_keyword_jobs"
        for entry in disabled.conf.beat_schedule.values()
    )
    for task in ("ai_runtime.execute_keyword_ai_job", "ai_runtime.recover_keyword_jobs"):
        assert disabled.amqp.router.route({}, task)["queue"].name == AI_QUEUE

    monkeypatch.setenv(key, "1")
    enabled = create_celery_app(broker_url="memory://")
    assert enabled.conf.beat_schedule == {
        **disabled.conf.beat_schedule,
        "ai-keyword-recovery": {"task": "ai_runtime.recover_keyword_jobs", "schedule": 60.0},
    }


def test_task_modules_are_importable() -> None:
    for module_name in TASK_IMPORTS:
        importlib.import_module(module_name)


def test_missing_broker_fails_closed_when_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BROKER_URL_ENV, raising=False)
    monkeypatch.setenv(REQUIRE_BROKER_ENV, "true")

    with pytest.raises(RuntimeError, match=BROKER_URL_ENV):
        get_broker_url()


def test_missing_broker_fails_closed_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BROKER_URL_ENV, raising=False)
    monkeypatch.delenv(REQUIRE_BROKER_ENV, raising=False)
    monkeypatch.setenv("APP_ENV", "production")

    with pytest.raises(RuntimeError, match=BROKER_URL_ENV):
        get_broker_url()


def test_non_production_import_uses_memory_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BROKER_URL_ENV, raising=False)
    monkeypatch.delenv(REQUIRE_BROKER_ENV, raising=False)
    monkeypatch.setenv("APP_ENV", "test")

    assert get_broker_url() == "memory://"


def test_explicit_broker_url_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(BROKER_URL_ENV, "redis://127.0.0.1:6379/0")
    monkeypatch.setenv(REQUIRE_BROKER_ENV, "true")

    assert get_broker_url() == "redis://127.0.0.1:6379/0"


def test_walmart_recon_payout_beat_only_in_production_with_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "walmart-bills-recon-payout-weekly"
    assert "app.modules.walmart_bills.tasks" in TASK_IMPORTS
    assert TASK_ROUTES["walmart_bills.*"]["queue"] == INTEGRATION_QUEUE
    assert "app.modules.settlement_profit.tasks" in TASK_IMPORTS
    assert TASK_ROUTES["settlement_profit.*"]["queue"] == INTEGRATION_QUEUE
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("SZZSBJ_WALMART_RECON_PAYOUT_ENABLED", "1")
    assert key not in create_celery_app(broker_url="memory://").conf.beat_schedule
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("SZZSBJ_WALMART_RECON_PAYOUT_ENABLED", raising=False)
    assert key not in create_celery_app(broker_url="memory://").conf.beat_schedule
    monkeypatch.setenv("SZZSBJ_WALMART_RECON_PAYOUT_ENABLED", "1")
    entry = create_celery_app(broker_url="memory://").conf.beat_schedule[key]
    assert entry["task"] == "walmart_bills.recon_payout_sync"


@pytest.mark.parametrize(
    ("environment", "switch", "enabled"),
    [
        ("production", None, True),
        ("production", "YES", True),
        ("production", "0", False),
        ("production", "false", False),
        ("production", "", False),
        ("production", "invalid", False),
        ("local", None, False),
        ("test", "YES", False),
        ("staging", "YES", False),
    ],
)
def test_sku_progress_refresh_beat_and_worker_share_gate(
    monkeypatch: pytest.MonkeyPatch, environment: str, switch: str | None, enabled: bool
) -> None:
    from unittest.mock import MagicMock

    from app.modules.new_products import sku_progress_tasks as tasks

    monkeypatch.setenv("APP_ENV", environment)
    monkeypatch.delenv("SZZSBJ_SKU_PROGRESS_REFRESH_ENABLED", raising=False)
    if switch is not None:
        monkeypatch.setenv("SZZSBJ_SKU_PROGRESS_REFRESH_ENABLED", switch)
    schedule = create_celery_app(broker_url="memory://").conf.beat_schedule
    key = "new-products-sku-progress-refresh"
    assert (key in schedule) is enabled
    if enabled:
        assert schedule[key] == {"task": "new_products.sku_progress_refresh", "schedule": 600.0}
    factory = MagicMock()
    refresh = MagicMock(return_value={"status": "complete"})
    monkeypatch.setattr(tasks, "get_session_factory", factory)
    monkeypatch.setattr(tasks, "refresh_sources", refresh)
    assert tasks.sku_progress_refresh.run() == {"status": "complete" if enabled else "disabled"}
    if enabled:
        factory.assert_called_once_with()
        refresh.assert_called_once()
    else:
        factory.assert_not_called()
        refresh.assert_not_called()


def test_sync_control_queue_is_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.celery_app import INTEGRATION_CONTROL_QUEUE

    monkeypatch.delenv("INTEGRATION_SYNC_CONTROL_QUEUE_ENABLED", raising=False)
    default = create_celery_app(broker_url="memory://")
    assert INTEGRATION_CONTROL_QUEUE not in {queue.name for queue in default.conf.task_queues}
    monkeypatch.setenv("INTEGRATION_SYNC_CONTROL_QUEUE_ENABLED", "1")
    isolated = create_celery_app(broker_url="memory://")
    assert INTEGRATION_CONTROL_QUEUE in {queue.name for queue in isolated.conf.task_queues}
    assert isolated.conf.beat_schedule["integration-sync-scheduler"]["options"] == {
        "queue": INTEGRATION_CONTROL_QUEUE,
        "routing_key": INTEGRATION_CONTROL_QUEUE,
        "expires": 60,
    }
    for key, schedule in default.conf.beat_schedule.items():
        if key != "integration-sync-scheduler":
            assert isolated.conf.beat_schedule[key] == schedule


def test_pmc_wfs_shipment_board_tick_is_scheduled_on_the_integration_queue() -> None:
    celery = create_celery_app(broker_url="memory://")
    assert "app.modules.pmc_wfs.board_tasks" in TASK_IMPORTS
    assert celery.conf.beat_schedule["pmc-wfs-shipment-board-tick"] == {
        "task": "pmc_wfs.shipment_board_tick",
        "schedule": 300.0,
        "options": {"expires": 290},
    }
    assert TASK_ROUTES["pmc_wfs.*"]["queue"] == INTEGRATION_QUEUE
