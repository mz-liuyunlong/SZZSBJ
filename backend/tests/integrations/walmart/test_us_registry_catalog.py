"""Offline regression cases for US Marketplace contracts already registered on main."""

from typing import Any

import pytest

from app.integrations.walmart.contracts import ContractError, contract_dict, operation_from_contract
from app.integrations.walmart.provider_rate_catalog import selected_rules_for_request
from app.integrations.walmart.unified_api import reviewed_registry

REG = reviewed_registry()
PAGE = {"page": {"limit": 10, "offset": 0}}
BY_SKU = {"filters": [{"field": "sku", "values": ["example"]}]}
CAMPAIGN = {
    "metadata": {
        "name": "Sample",
        "startDate": "2030-01-01",
        "dailyBudget": 20,
        "totalBudget": 30,
        "biddingStrategyType": "TARGET_ROAS",
        "targetRoas": 3.0,
    },
    "itemsOperations": [{"operationType": "ADD", "skus": ["example"]}],
}
DATES = {"fromCreateDate": "2026-10-01T00:00:00.000Z", "toCreateDate": "2026-10-03T23:59:59.999Z"}


@pytest.mark.parametrize(
    ("key", "params", "body"),
    [
        ("wfs_inventory", {"gtin": "00012345678905", "customerFavorite": True}, None),
        (
            "inventory_log",
            {"gtin": "00012345678905", "startDate": "2026-10-01", "endDate": "2026-10-03"},
            None,
        ),
        ("inbound_shipments", DATES, None),
        ("review_accelerator_categories", {}, {"itemStatus": ["ELIGIBLE"]}),
        ("assortment_recommendations", {}, {"recommendationType": "ITEM", "meta": {"limit": 10}}),
        ("assortment_categorization_counts", {}, {"categorizationType": "BRAND"}),
        (
            "insights_listing_quality_items",
            {"limit": 200},
            {"query": {"field": "itemId", "value": "123,124"}},
        ),
        (
            "insights_unpublished_items",
            {"fromDate": "2026-12-01", "itemsWithInventory": True},
            None,
        ),
        (
            "sem_campaigns_performance_summary",
            {},
            {
                **PAGE,
                "sort": {"field": "gmv", "order": "DESC"},
                "filters": [{"field": "duration", "values": ["2026-10-01", "2026-11-01"]}],
            },
        ),
        ("sem_item_level_summary", {"campaignId": "123"}, PAGE),
        ("sem_item_issues_search", {}, None),
        ("sem_item_issues_search", {}, PAGE),
        ("sem_items_eligibility", {}, BY_SKU),
        ("sww_ship_on_date_get", {"shipNodeId": "123", "estimatedShipDate": "12/23/2026"}, None),
        (
            "price_incentives_list",
            {"limit": 200, "incentiveStatus": "ELIGIBLE", "incentiveType": "REDUCED_REFERRAL"},
            None,
        ),
        ("items_list", {"gtin": "00012345678905", "bundleType": "VIRTUALPACK"}, None),
        ("item_get", {"itemId": "sku", "showDuplicateItemDetails": True}, None),
        ("items_search", {"asin": "B012345678", "responseFormat": "SPEC"}, None),
        ("orders_list", {"createdStartDate": "2026-10-01", "shipNodeType": "WFSFulfilled"}, None),
        ("orders_released", {"createdStartDate": "2026-10-01"}, None),
        ("order_get", {"purchaseOrderId": "123", "productInfo": True}, None),
        ("items_taxonomy", {"feedType": "MP_WFS_ITEM", "version": "5.0"}, None),
        ("utilities_taxonomy", {"feedType": "MP_ITEM", "version": "4.1"}, None),
        ("inventories_sku_get", {"sku": "sku", "shipNode": "A"}, None),
        ("shipping_shipnodes_list", {"includeCalendarDayConfiguration": True}, None),
        ("webhooks_subscriptions_list", {"eventType": "ITEM"}, None),
        (
            "report_request_create",
            {"reportType": "ITEM", "reportVersion": "v1"},
            {"excludeColumns": ["gtin"]},
        ),
        (
            "review_accelerator_items",
            {"scrollId": "*"},
            {
                "filter": {"itemStatus": "ELIGIBLE", "dateRange": "7DAYS"},
                "search": [{"field": "sku", "value": "example"}],
            },
        ),
    ],
)
def test_reviewed_read_fields(key: str, params: dict[str, Any], body: Any):
    request = REG.prepare(key, params=params, body=body)
    assert not request.is_write and request.body == body
    assert request.query == {
        k: v
        for k, v in params.items()
        if any(f.name == k and f.location == "query" for f in REG.get(key).fields)
    }
    assert selected_rules_for_request(request)
    assert (
        contract_dict(operation_from_contract(request.contract), registry_version=REG.version())
        == request.contract
    )


@pytest.mark.parametrize(
    ("key", "params", "body"),
    [
        ("inbound_shipments", {"fromCreatedDate": 123}, None),
        ("inbound_shipments", {"fromCreateDate": "2026-10-01"}, None),
        ("inbound_shipments", {"fromCreateDate": "2026-10-01T00:00:00"}, None),
        (
            "inventory_update_single",
            {"sku": "one"},
            {
                "sku": "one",
                "quantity": {"unit": "EACH", "amount": 1},
                "inventoryAvailableDate": "2026-12-30",
            },
        ),
        ("inbound_shipments", {**DATES, "toCreateDate": "2026-09-01T00:00:00Z"}, None),
        ("inventory_log", {"gtin": "1", "fromDate": "2026-12-01"}, None),
        ("inventory_log", {"gtin": "1", "startDate": "2026-02-30"}, None),
        ("sww_ship_on_date_get", {"shipNodeId": "1"}, None),
        ("sww_ship_on_date_get", {"shipNodeId": "1", "estimatedShipDate": "02/30/2026"}, None),
        ("inbound_shipments_quote_get", {"shipmentId": "1", "quoteType": "Parcel"}, None),
        ("items_spec", {}, {"feedType": "MP_WFS_ITEM", "version": "5.0"}),
        (
            "items_spec",
            {},
            {"feedType": "MP_VIRTUAL_PACK_BUNDLE", "version": "5.0", "productTypes": ["A"]},
        ),
        ("items_search", {"asin": "B012345678"}, None),
        ("items_search", {"asin": "B012345678", "responseFormat": "SPEC", "query": "X"}, None),
        ("items_search", {"asin": "B012345678", "responseFormat": "SPEC", "ean": "123"}, None),
        ("insights_unpublished_counts", {}, None),
        ("insights_unpublished_items", {}, None),
        ("price_incentives_list", {}, None),
        ("assortment_recommendations", {}, {}),
        ("assortment_categorization_counts", {}, {"categorizationType": "OTHER"}),
        ("sem_items_eligibility", {}, {}),
        ("sem_items_eligibility", {}, {"filters": [{"field": "sku", "values": []}]}),
        ("sem_campaigns_performance_summary", {}, {"page": {"offset": 0}}),
        (
            "webhook_subscription_status_update",
            {"subscriptionId": "1"},
            {"status": "ACTIVE", "eventUrl": "https://example.invalid"},
        ),
        (
            "price_update_single",
            {},
            {
                "sku": "one",
                "pricing": [
                    {
                        "currentPriceType": "REDUCED",
                        "currentPrice": {"currency": "USD", "amount": 1},
                    }
                ],
                "replaceAll": "true",
            },
        ),
    ],
)
def test_invalid_or_out_of_scope(key, params, body):
    with pytest.raises(ContractError):
        REG.prepare(key, params=params, body=body, allow_writes=True)


@pytest.mark.parametrize("key", ["sem_campaign_create", "sem_campaign_update"])
def test_campaign_shape_still_requires_authorization(key):
    params = {} if key == "sem_campaign_create" else {"campaignId": "123"}
    with pytest.raises(ContractError, match="WRITE_NOT_AUTHORIZED"):
        REG.prepare(key, params=params, body=CAMPAIGN)
    assert REG.prepare(key, params=params, body=CAMPAIGN, allow_writes=True).is_write
    for body in (
        {"dailyBudget": 5},
        {},
        *[
            {**CAMPAIGN, "metadata": {**CAMPAIGN["metadata"], "dailyBudget": n}}
            for n in (4, 31, 2501)
        ],
    ):
        with pytest.raises(ContractError):
            REG.prepare(key, params=params, body=body, allow_writes=True)


def test_shared_limits_and_search_daily_cap():
    def rules(key, **params):
        return selected_rules_for_request(REG.prepare(key, params=params))

    assert rules("inventories_sku_get", sku="x") == rules("inventory_by_sku_nodes", sku="x")
    assert rules("shipping_settings_get") == rules("shipping_profile_get")
    assert rules("price_incentives_list", incentiveStatus="ELIGIBLE")[0]["limit"] == 3
    assert len(rules("items_search", query="example")) == 1
    caps = rules("items_search", responseFormat="SPEC", asin="B012345678")
    assert {(r["limit"], r["window_ms"]) for r in caps} == {(200, 60000), (1000, 86400000)}


def test_reporting_jobs_use_distinct_store_limits():
    def rules(report):
        req = REG.prepare(
            "report_request_create", params={"reportType": report, "reportVersion": "v1"}, body={}
        )
        return [
            {k: r[k] for k in ("group", "limit", "window_ms")}
            for r in selected_rules_for_request(req)
        ]

    assert rules("ITEM") == rules("INVENTORY")
    groups = [rules(r) for r in ("ITEM", "SEM_PERFORMANCE", "SETTLEMENT", "WFS_STORAGE_FEE")]
    for i, group in enumerate(groups):
        assert group and group[0]["limit"] == 1 and group not in groups[:i]
