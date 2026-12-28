from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.celery_app import TASK_IMPORTS, TASK_ROUTES, create_celery_app
from app.modules.alert_scripts import smoke
from app.modules.alert_scripts.pure import (
    classify_no_order,
    evaluate_no_ads,
    is_low_margin,
    is_wfs_first_available,
    weighted_margin_pct,
)
from app.modules.alert_scripts.recipients import ENV_KEY as TARGETS_ENV
from app.modules.alert_scripts.recipients import configured_targets
from app.modules.alert_scripts.service import _group_messages


def test_no_order_bucket_is_exclusive_with_7_first() -> None:
    assert classify_no_order(0, 0, 0) == 7
    assert classify_no_order(1, 0, 0) == 5
    assert classify_no_order(1, 1, 0) == 3
    assert classify_no_order(1, 1, 1) is None


def test_weighted_margin_uses_total_profit_over_total_sales() -> None:
    assert weighted_margin_pct(Decimal("100"), Decimal("5")) == Decimal("5")
    assert is_low_margin(Decimal("100"), Decimal("7.99")) is True
    assert is_low_margin(Decimal("100"), Decimal("8")) is False
    assert weighted_margin_pct(Decimal("0"), Decimal("5")) is None


def test_wfs_first_available_needs_positive_jump_and_over_five() -> None:
    assert is_wfs_first_available(Decimal("0"), Decimal("6")) is True
    assert is_wfs_first_available(None, Decimal("6")) is True
    assert is_wfs_first_available(Decimal("1"), Decimal("6")) is False
    assert is_wfs_first_available(Decimal("0"), Decimal("5")) is False


def test_no_ads_daily_reminder_stops_after_30_days_and_on_ads() -> None:
    start = date(2026, 12, 1)
    d = evaluate_no_ads(
        sellable_date=start,
        data_through=date(2026, 12, 1),
        ad_spend_sum=Decimal("0"),
        impressions_sum=Decimal("0"),
        ad_row_count=0,
    )
    assert d.remind and not d.escalate and d.no_ads_days == 1
    d3 = evaluate_no_ads(
        sellable_date=start,
        data_through=date(2026, 12, 3),
        ad_spend_sum=Decimal("0"),
        impressions_sum=Decimal("0"),
        ad_row_count=0,
    )
    assert d3.escalate is True
    resolved = evaluate_no_ads(
        sellable_date=start,
        data_through=date(2026, 12, 3),
        ad_spend_sum=Decimal("0.01"),
        impressions_sum=Decimal("0"),
        ad_row_count=1,
    )
    assert resolved.resolved and not resolved.remind and not resolved.escalate
    late = evaluate_no_ads(
        sellable_date=start,
        data_through=date(2027, 1, 1),
        ad_spend_sum=Decimal("0"),
        impressions_sum=Decimal("0"),
        ad_row_count=0,
    )
    assert late.no_ads_days == 32 and late.remind is False


def test_alert_script_tasks_are_imported_and_routed_to_notifications() -> None:
    assert "app.modules.alert_scripts.tasks" in TASK_IMPORTS
    assert TASK_ROUTES["alert_scripts.*"]["queue"] == "notifications"
    schedule = create_celery_app(broker_url="memory://").conf.beat_schedule
    expected = {
        "alert-scripts-sale-no-order": "alert_scripts.sale_no_order",
        "alert-scripts-sale-low-margin": "alert_scripts.sale_low_margin",
        "alert-scripts-wfs-arrival": "alert_scripts.wfs_arrival",
        "alert-scripts-wfs-no-ads": "alert_scripts.wfs_no_ads",
        "alert-scripts-prod-09": "alert_scripts.prod_09",
    }
    for key, task in expected.items():
        assert schedule[key]["task"] == task


def test_low_margin_schedule_is_monday_thursday_0945_taipei() -> None:
    entry = create_celery_app(broker_url="memory://").conf.beat_schedule[
        "alert-scripts-sale-low-margin"
    ]
    assert entry["schedule"].minute == {45}
    assert entry["schedule"].hour == {1}
    assert entry["schedule"].day_of_week == {1, 4}


def test_smoke_sender_covers_every_implemented_rule(monkeypatch) -> None:
    assert [code for code, _ in smoke.SAMPLES] == [
        "SALE-01",
        "SALE-02",
        "SALE-03",
        "SALE-04",
        "ARR-03",
        "ARR-04",
        "ARR-05",
        "PROD-09",
    ]
    sent: list[str] = []
    monkeypatch.setenv(smoke.ENV_KEY, "https://example.invalid/hook")
    monkeypatch.setattr(smoke, "post_text", lambda url, text: sent.append(text) or {"code": 0})
    assert smoke.main() == 0
    assert len(sent) == 8 and all("【测试" in text for text in sent)


def test_smoke_sender_requires_env(monkeypatch) -> None:
    monkeypatch.delenv(smoke.ENV_KEY, raising=False)
    assert smoke.main() == 2


def test_configured_targets_reads_rule_targets_from_env(monkeypatch) -> None:
    monkeypatch.setenv(
        TARGETS_ENV, '{"PROD-09": ["oc_aaaaaaaaaaaaaaaa", "bad"], "ARR-05": ["ou_x"]}'
    )
    assert configured_targets("PROD-09") == ["oc_aaaaaaaaaaaaaaaa"]
    assert configured_targets("ARR-05") == ["ou_x"]
    assert configured_targets("SALE-01") == []


def test_group_message_mentions_the_owner_and_shows_sku() -> None:
    owners = {("acct", "SKU-1"): ("u1", "张三")}
    open_ids = {("acct", "u1"): "ou_aaaaaaaa"}
    messages, unmatched = _group_messages(
        "SALE-01",
        [
            {
                "source_account_ref": "acct",
                "local_sku": "SKU-1",
                "store_name": "店A",
                "msku": "M-1",
                "local_name": "商品A",
            }
        ],
        owners,
        open_ids,
        "标题",
        lambda r: f"- {r['store_name']} / SKU {r['local_sku']}",
    )
    assert unmatched == 0 and len(messages) == 1
    assert '<at user_id="ou_aaaaaaaa">张三</at>' in messages[0].body
    assert "SKU-1" in messages[0].body
