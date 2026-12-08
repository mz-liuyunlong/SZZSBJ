"""No database or broker is contacted by these configuration/scope tests."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.core.api import ApiError
from app.modules.listing_rule_config.task_center import (
    ACCOUNT,
    cron_for_time,
    restrict_global_scope,
    validate_schedule_edit,
)


def test_all_five_listing_switches_default_to_true():
    from app.core.config import Settings

    for name in (
        "listing_lifecycle_auto_enabled",
        "listing_lifecycle_production_approved",
        "listing_evaluation_scheduler_enabled",
        "listing_evaluation_publish_enabled",
        "listing_evaluation_preview_enabled",
    ):
        assert Settings.model_fields[name].default is True


def test_listing_daily_schedule_uses_china_time():
    assert cron_for_time("22:30") == "30 14 * * *"
    assert cron_for_time("02:05") == "5 18 * * *"
    with pytest.raises(ValueError):
        cron_for_time("24:00")


def test_listing_global_scope_cannot_be_granted_with_partial_accounts():
    session = MagicMock()
    session.scalars.return_value.all.return_value = ["account-a", "account-b"]
    assert restrict_global_scope(session, frozenset({ACCOUNT, "account-a"})) == {"account-a"}
    all_refs = frozenset({ACCOUNT, "account-a", "account-b"})
    assert restrict_global_scope(session, all_refs) == all_refs


def test_listing_rule_time_is_not_overridden_by_task_center():
    config = SimpleNamespace(schedule_cron="30 14 * * *")
    values = {"schedule_enabled": False, "schedule_cron": None}
    validate_schedule_edit(config, values)
    assert values["schedule_cron"] == config.schedule_cron
    with pytest.raises(ApiError) as exc:
        validate_schedule_edit(config, {"schedule_cron": "0 0 * * *"})
    assert exc.value.status_code == 409
    assert exc.value.code == "LISTING_SCHEDULE_RULE_MANAGED"


def test_listing_interface_rejects_unrelated_or_incomplete_contract():
    from app.modules.listing_rule_config.task_center import (
        ENDPOINT,
        HANDLER_KEY,
        INTERFACE_KEY,
        PROVIDER,
        is_listing_interface,
    )

    unrelated = SimpleNamespace(provider="lingxing", interface_key="unsupportedRead")
    assert not is_listing_interface(unrelated)
    assert not is_listing_interface(None)
    contract = dict(
        provider=PROVIDER,
        interface_key=INTERFACE_KEY,
        method="POST",
        endpoint_path=ENDPOINT,
        request_kind="offset_page",
    )
    assert not is_listing_interface(SimpleNamespace(**contract))
    assert not is_listing_interface(SimpleNamespace(**contract, handler_key="wrong"))
    assert is_listing_interface(SimpleNamespace(**contract, handler_key=HANDLER_KEY))
