"""Offline regression checks for the owner-reviewed deployment plan."""

from __future__ import annotations

import json

import pytest

from scripts.prepare_walmart_token_broker import (
    PlanRejected,
    _no_duplicate_keys,
    make_plan,
)


@pytest.fixture
def config():
    return {
        "HK2612": {
            "execution_role": "test-hk2612",
            "secret_version": "v1",
            "private_proxy": "http://10.0.0.1:3128",
            "expected_egress_ipv4": "8.8.8.8",
        },
        "HK2613": {
            "execution_role": "test-hk2613",
            "secret_version": "v1",
            "private_proxy": "http://10.0.0.2:3128",
            "expected_egress_ipv4": "1.1.1.1",
        },
    }


def test_single_store_plan_is_disabled_and_review_only(config):
    plan = make_plan(config, ["HK2612"])
    assert plan["network_and_cam_verified"] is False
    assert len(plan["stores"]) == 1
    item = plan["stores"][0]
    assert item["function_name"] == "szzsbj-walmart-hk2612-token-broker"
    assert item["secret_name"] == "walmart-HK2612"
    assert item["target_alias"] == "stable"
    assert item["public_trigger"] is False
    assert item["function_url"] is False
    assert item["environment"]["SZZSBJ_WALMART_TOKEN_BROKER_ENABLED"] == "0"
    assert json.loads(item["environment"]["SZZSBJ_WALMART_PRIVATE_PROXIES"]) == {
        "HK2612": "http://10.0.0.1:3128"
    }


@pytest.mark.parametrize(
    "field", ["execution_role", "private_proxy", "expected_egress_ipv4"]
)
def test_store_isolation_checks_even_unselected_store(config, field):
    config["HK2613"][field] = config["HK2612"][field]
    with pytest.raises(PlanRejected, match="STORE_ISOLATION_CONFLICT"):
        make_plan(config, ["HK2612"])


@pytest.mark.parametrize(
    "proxy",
    [
        "http://8.8.8.8:3128",
        "http://10.0.0.1:3128/path",
        "https://10.0.0.1:3128",
        "http://user:pass@10.0.0.1:3128",
        "http://10.0.0.1",
    ],
)
def test_invalid_proxy(config, proxy):
    config["HK2612"]["private_proxy"] = proxy
    with pytest.raises(PlanRejected, match="PRIVATE_PROXY_REQUIRED"):
        make_plan(config, ["HK2612"])


@pytest.mark.parametrize("selection", [[], ["HK2612", "HK2612"], ["CN2502"]])
def test_explicit_selection_required(config, selection):
    with pytest.raises(PlanRejected, match="EXPLICIT_STORE_SELECTION_REQUIRED"):
        make_plan(config, selection)


def test_private_egress_rejected(config):
    config["HK2612"]["expected_egress_ipv4"] = "10.0.0.3"
    with pytest.raises(PlanRejected, match="PUBLIC_EGRESS_IP_REQUIRED"):
        make_plan(config, ["HK2612"])


def test_duplicate_json_keys_rejected():
    with pytest.raises(PlanRejected, match="DUPLICATE_CONFIG_KEY"):
        json.loads('{"HK2612": {}, "HK2612": {}}', object_pairs_hook=_no_duplicate_keys)
