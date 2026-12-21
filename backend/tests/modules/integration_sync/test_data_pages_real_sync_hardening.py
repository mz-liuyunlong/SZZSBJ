from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.integrations.lingxing.token_manager import LingxingTokenError
from app.modules.integration_sync import data_pages_real_sync
from app.modules.integration_sync.data_pages_real_sync import (
    SP_CAMPAIGN_TYPES,
    DataPagesRealHttpClient,
    DataPagesRealSyncError,
    DataPagesRealSyncRunner,
    ProviderResponse,
    _ad_identity_hash,
    _ad_metric_signature,
    _resolve_ad_identity,
    _scalar_candidates,
)
from app.modules.integration_sync.execution import _safe_error_code

SYNTHETIC_DATABASE_URL = "postgresql+psycopg://synthetic@db.invalid/synthetic"


class _SequenceClient:
    def __init__(self, responses: list[ProviderResponse]) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    def post(self, parser_key: str, body: dict[str, Any], **kwargs: Any) -> ProviderResponse:
        self.calls.append({"parser_key": parser_key, "body": body, **kwargs})
        return self.responses.pop(0)


def _response(
    *,
    parser_key: str,
    rows: tuple[dict[str, Any], ...] = (),
    code: int = 0,
    total: int | None = None,
    page_no: int = 1,
    page_size: int = 100,
) -> ProviderResponse:
    data: dict[str, Any] = {"list": list(rows)}
    if total is not None:
        data["total"] = total
    return ProviderResponse(
        parser_key=cast(Any, parser_key),
        response_json={"code": code, "data": data},
        rows=rows,
        page_no=page_no,
        page_size=page_size,
        pulled_at=datetime.now(UTC),
        provider_code=code,
        response_code=200,
    )


def _runner(client: _SequenceClient, *, page_size: int = 100) -> DataPagesRealSyncRunner:
    runner = DataPagesRealSyncRunner(
        session=cast(Session, object()),
        client=cast(Any, client),
        source_account_ref="primary",
        business_date=date(2026, 9, 2),
        page_size=page_size,
        campaign_type="SP",
        max_advertisers=10,
    )
    runner.store_ids = ("store-a", "store-b")
    runner._persist_raw_blob = cast(Any, lambda *args, **kwargs: None)
    return runner


def test_sale_stat_real_body_keeps_data_type_one() -> None:
    runner = _runner(_SequenceClient([]))

    body = runner._sale_stat_body(page=2, size=100, result_type=3)

    assert body["data_type"] == 1
    assert body["date_unit"] == "4"
    assert body["result_type"] == "3"
    assert body["page"] == 2


def test_grouped_sale_stat_identity_is_not_silently_collapsed() -> None:
    assert _scalar_candidates(["item-a", "item-b"]) == ["item-a", "item-b"]
    assert _scalar_candidates(["store-a", "store-a"]) == ["store-a"]


def test_ad_identity_uses_seller_store_item_msku_triple() -> None:
    result = _resolve_ad_identity(
        {"mpSellerName": " Seller A "},
        item_id="item-1",
        store_name_map={"seller a": {"store-a"}},
        store_item_map={("store-a", "item-1"): {"msku-a"}},
        item_map={"item-1": {("store-a", "msku-a"), ("store-b", "msku-b")}},
    )

    assert result == ("store-a", "msku-a", "seller_store_item")


def test_ad_identity_only_uses_global_item_fallback_when_unique() -> None:
    unique = _resolve_ad_identity(
        {},
        item_id="item-1",
        store_name_map={},
        store_item_map={},
        item_map={"item-1": {("store-a", "msku-a")}},
    )
    ambiguous = _resolve_ad_identity(
        {},
        item_id="item-2",
        store_name_map={},
        store_item_map={},
        item_map={
            "item-2": {
                ("store-a", "msku-a"),
                ("store-b", "msku-b"),
            }
        },
    )

    assert unique == ("store-a", "msku-a", "unique_item_store_msku")
    assert ambiguous == (None, None, None)


def test_return_provider_403_is_recorded_and_does_not_block_other_syncs() -> None:
    client = _SequenceClient([_response(parser_key="walmart_return_order_list", code=403)])
    runner = _runner(client)

    rows = runner._fetch_return_all()

    assert rows == []
    assert runner.summary.return_permission_403 is True
    assert "walmartReturnOrderList:provider_permission_403" in runner.summary.skipped_interfaces
    assert len(client.calls) == 1


def test_ads_ignore_unreliable_total_and_stop_on_short_page() -> None:
    base = {
        "advertiserId": "123",
        "campaignType": "sponsoredProducts",
        "campaignId": "c",
        "adSpend": "0",
    }
    full_page = tuple({**base, "itemId": f"item-{index}"} for index in range(2))
    short_page = ({**base, "itemId": "item-last"},)
    client = _SequenceClient(
        [
            _response(
                parser_key="walmart_ad_item_sp_list",
                rows=full_page,
                total=0,
                page_no=1,
                page_size=2,
            ),
            _response(
                parser_key="walmart_ad_item_sp_list",
                rows=short_page,
                total=0,
                page_no=2,
                page_size=2,
            ),
        ]
    )
    runner = _runner(client, page_size=2)

    rows = runner._fetch_ads_all("123")

    assert len(rows) == 3
    assert len(client.calls) == 2
    assert client.calls[0]["body"]["pageNum"] == 1
    assert client.calls[1]["body"]["pageNum"] == 2


def test_each_provider_page_renews_the_run_lease() -> None:
    client = _SequenceClient([_response(parser_key="sale_stat_page_list")])
    heartbeats: list[str] = []
    runner = DataPagesRealSyncRunner(
        session=cast(Session, object()),
        client=cast(Any, client),
        source_account_ref="primary",
        business_date=date(2026, 9, 2),
        page_size=100,
        campaign_type="SP",
        max_advertisers=10,
        heartbeat=lambda: heartbeats.append("beat"),
    )
    runner._persist_raw_blob = cast(Any, lambda *args, **kwargs: None)

    runner._request_page(
        "sale_stat_page_list",
        {},
        page_no=1,
        page_size=100,
    )

    assert heartbeats == ["beat", "beat"]


def test_data_pages_client_requires_explicit_runtime_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        data_pages_real_sync,
        "get_settings",
        lambda: SimpleNamespace(data_pages_real_sync_authorized=False),
    )

    with pytest.raises(DataPagesRealSyncError, match="DATA_PAGES_REAL_SYNC_NOT_AUTHORIZED"):
        with data_pages_real_sync.data_pages_client():
            pass


def test_data_pages_client_reuses_process_token_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(data_pages_real_sync_authorized=True)
    token_manager = MagicMock()
    shared_manager = MagicMock(return_value=token_manager)
    client = MagicMock()
    client_factory = MagicMock(return_value=client)
    monkeypatch.setattr(data_pages_real_sync, "get_settings", lambda: settings)
    monkeypatch.setattr(
        data_pages_real_sync,
        "get_shared_lingxing_token_manager",
        shared_manager,
    )
    monkeypatch.setattr(data_pages_real_sync, "DataPagesRealHttpClient", client_factory)

    with data_pages_real_sync.data_pages_client() as value:
        assert value is client

    shared_manager.assert_called_once_with(settings)
    client_factory.assert_called_once_with(settings, token_manager)
    client.close.assert_called_once_with()


def test_data_pages_token_transport_error_is_safe_and_skips_business_transport() -> None:
    settings = Settings.model_validate(
        {
            "APP_ENV": "test",
            "TEST_DATABASE_URL": SYNTHETIC_DATABASE_URL,
            "LINGXING_BASE_URL": "https://provider.invalid",
            "LINGXING_APP_ID": "synthetic-app-id",
        }
    )
    token_manager = MagicMock()
    token_manager.get_access_token.side_effect = LingxingTokenError(
        "TOKEN_TRANSPORT_ERROR",
        retryable=True,
    )
    transport_calls = 0

    def transport(_: httpx.Request) -> httpx.Response:
        nonlocal transport_calls
        transport_calls += 1
        return httpx.Response(200, json={"code": 0, "data": []})

    client = DataPagesRealHttpClient(
        settings,
        token_manager,
        transport=httpx.MockTransport(transport),
    )
    try:
        with pytest.raises(
            DataPagesRealSyncError,
            match="DATA_PAGES_TOKEN_TRANSPORT_ERROR",
        ) as error:
            client.post(
                "sale_stat_page_list",
                {},
                page_no=1,
                page_size=1,
                label="synthetic",
            )
    finally:
        client.close()

    assert transport_calls == 0
    assert _safe_error_code(error.value) == "DATA_PAGES_TOKEN_TRANSPORT_ERROR"


def test_data_pages_auth_recovery_error_keeps_safe_token_category() -> None:
    settings = Settings.model_validate(
        {
            "APP_ENV": "test",
            "TEST_DATABASE_URL": SYNTHETIC_DATABASE_URL,
            "LINGXING_BASE_URL": "https://provider.invalid",
            "LINGXING_APP_ID": "synthetic-app-id",
        }
    )
    token_manager = MagicMock()
    token_manager.get_access_token.return_value = SecretStr("synthetic-access-token")
    token_manager.recover_from_access_error.side_effect = LingxingTokenError(
        "TOKEN_TRANSPORT_ERROR",
        retryable=True,
    )
    transport_calls = 0

    def transport(_: httpx.Request) -> httpx.Response:
        nonlocal transport_calls
        transport_calls += 1
        return httpx.Response(200, json={"code": 2001003, "data": []})

    client = DataPagesRealHttpClient(
        settings,
        token_manager,
        transport=httpx.MockTransport(transport),
    )
    try:
        with pytest.raises(
            DataPagesRealSyncError,
            match="DATA_PAGES_TOKEN_TRANSPORT_ERROR",
        ) as error:
            client.post(
                "sale_stat_page_list",
                {},
                page_no=1,
                page_size=1,
                label="synthetic",
            )
    finally:
        client.close()

    assert transport_calls == 1
    token_manager.recover_from_access_error.assert_called_once_with(2001003)
    assert _safe_error_code(error.value) == "DATA_PAGES_TOKEN_TRANSPORT_ERROR"


def test_sp_campaign_types_are_product_only() -> None:
    assert SP_CAMPAIGN_TYPES == (
        "sponsoredProducts-manual",
        "sponsoredProducts-auto",
    )


def test_ad_identity_hash_ignores_mutable_metrics() -> None:
    original = {
        "key": "stable-provider-key",
        "adSpend": "10.00",
        "numAdsClicks": 3,
    }
    refreshed = {
        "key": "stable-provider-key",
        "adSpend": "8.50",
        "numAdsClicks": 9,
    }

    assert _ad_identity_hash(original) == _ad_identity_hash(refreshed)


def test_ad_identity_hash_distinguishes_same_source_key_across_campaign_context() -> None:
    first = {
        "key": "same-provider-key",
        "campaignId": "campaign-a",
        "adGroupId": "group-a",
        "adItemId": "ad-item-a",
        "itemId": "item-1",
        "msku": "sku-a",
    }
    second = {
        "key": "same-provider-key",
        "campaignId": "campaign-b",
        "adGroupId": "group-b",
        "adItemId": "ad-item-b",
        "itemId": "item-1",
        "msku": "sku-a",
    }

    assert _ad_identity_hash(first) != _ad_identity_hash(second)


class _CaptureSession:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, Any]] = []

    def execute(self, statement: Any, params: Any = None) -> None:
        self.calls.append((statement, params))


def _ad_writer_runner(session: _CaptureSession) -> DataPagesRealSyncRunner:
    return DataPagesRealSyncRunner(
        session=cast(Session, session),
        client=cast(Any, object()),
        source_account_ref="primary",
        business_date=date(2026, 9, 11),
        page_size=100,
        campaign_type="SP",
        max_advertisers=20,
    )


def test_ad_metric_signature_treats_missing_and_zero_metrics_as_same() -> None:
    missing_metrics = {"key": "provider-key"}
    zero_metrics = {
        "key": "provider-key",
        "adSpend": "0",
        "attributedSales": "0",
        "attributedOrders": "0",
        "attributedUnits": "0",
        "advertisedSkuSales": "0",
        "advertisedSkuUnits": "0",
        "numAdsClicks": 0,
        "numAdsShown": 0,
        "acos": "0",
        "roas": "0",
        "cpc": "0",
        "ctr": "0",
        "cvr": "0",
    }

    assert _ad_metric_signature(missing_metrics) == _ad_metric_signature(zero_metrics)


def test_write_ads_persists_usd_attribution_currency() -> None:
    session = _CaptureSession()
    runner = _ad_writer_runner(session)
    row = {
        "advertiserId": "advertiser-us",
        "key": "usd-attribution",
        "adSpend": "6.19",
        "attributedSales": "20.99",
        "attributedOrders": "1",
        "advertisedSkuSales": "0",
        "numAdsClicks": 13,
    }

    assert runner._write_ads([row]) == 1
    sql = str(session.calls[-1][0])
    values = session.calls[-1][1]

    assert values["attributed_sales_amount"] == Decimal("20.99")
    assert values["attributed_sales_currency_code"] == "USD"
    assert values["advertised_sku_sales_currency_code"] == "USD"
    assert ":attributed_sales_currency_code" in sql
    assert ":advertised_sku_sales_currency_code" in sql
    assert "attributed_sales_currency_code = excluded.attributed_sales_currency_code" in sql


def test_write_ads_preserves_missing_amount_as_null() -> None:
    session = _CaptureSession()
    runner = _ad_writer_runner(session)

    assert runner._write_ads([{"advertiserId": "advertiser-us", "key": "missing-amount"}]) == 1

    values = session.calls[-1][1]
    assert values["attributed_sales_amount"] is None
    assert values["attributed_sales_currency_code"] is None
    assert values["advertised_sku_sales_currency_code"] is None


def test_write_ads_collapses_duplicate_identity_with_same_metrics() -> None:
    session = _CaptureSession()
    runner = _ad_writer_runner(session)
    row = {
        "advertiserId": "advertiser-1",
        "key": "duplicate-zero-spend-key",
        "adSpend": "0",
        "numAdsClicks": 0,
        "numAdsShown": 0,
    }

    count = runner._write_ads([row, dict(row)])

    assert count == 1
    assert len(session.calls) == 2


def test_write_ads_rejects_duplicate_identity_with_conflicting_metrics() -> None:
    session = _CaptureSession()
    runner = _ad_writer_runner(session)
    first = {
        "advertiserId": "advertiser-1",
        "key": "duplicate-conflict-key",
        "adSpend": "0",
        "attributedSales": "10",
        "attributedOrders": "1",
        "attributedUnits": "1",
        "advertisedSkuSales": "10",
        "advertisedSkuUnits": "1",
    }
    second = {
        "advertiserId": "advertiser-1",
        "key": "duplicate-conflict-key",
        "adSpend": "1.25",
        "attributedSales": "0",
        "attributedOrders": "0",
        "attributedUnits": "0",
        "advertisedSkuSales": "0",
        "advertisedSkuUnits": "0",
    }

    with pytest.raises(DataPagesRealSyncError, match="DATA_PAGES_AD_SOURCE_IDENTITY_DUPLICATE"):
        runner._write_ads([first, second])


def test_write_ads_collapses_duplicate_identity_when_activity_counters_differ() -> None:
    session = _CaptureSession()
    runner = _ad_writer_runner(session)
    first = {
        "advertiserId": "advertiser-1",
        "key": "duplicate-zero-spend-key-with-activity-diff",
        "adSpend": "0",
        "attributedSales": "0",
        "attributedOrders": "0",
        "attributedUnits": "0",
        "advertisedSkuSales": "0",
        "advertisedSkuUnits": "0",
        "numAdsClicks": 0,
        "numAdsShown": 0,
    }
    second = {
        "advertiserId": "advertiser-1",
        "key": "duplicate-zero-spend-key-with-activity-diff",
        "adSpend": "0",
        "attributedSales": "0",
        "attributedOrders": "0",
        "attributedUnits": "0",
        "advertisedSkuSales": "0",
        "advertisedSkuUnits": "0",
        "numAdsClicks": 7,
        "numAdsShown": 30,
    }

    count = runner._write_ads([first, second])

    assert count == 1
    assert len(session.calls) == 2
    inserted_params = session.calls[-1][1]
    assert inserted_params["num_ads_clicks"] == 7
    assert inserted_params["num_ads_shown"] == 30


def test_zero_attribution_ad_duplicate_conflict_is_allowed() -> None:
    from app.modules.integration_sync.data_pages_real_sync import (
        _is_zero_attribution_ad_duplicate_conflict,
    )

    existing = {
        "advertiserId": "adv-1",
        "key": "same-source-key",
        "adSpend": "6.42",
        "attributedSales": "0",
        "attributedOrders": "0",
        "attributedUnits": "0",
        "advertisedSkuSales": "0",
        "advertisedSkuUnits": "0",
    }
    candidate = {
        "advertiserId": "adv-1",
        "key": "same-source-key",
        "adSpend": "3.23",
        "attributedSales": "0",
        "attributedOrders": "0",
        "attributedUnits": "0",
        "advertisedSkuSales": "0",
        "advertisedSkuUnits": "0",
    }

    assert _is_zero_attribution_ad_duplicate_conflict(existing, candidate)


def test_non_zero_attribution_ad_duplicate_conflict_is_not_allowed() -> None:
    from app.modules.integration_sync.data_pages_real_sync import (
        _is_zero_attribution_ad_duplicate_conflict,
    )

    existing = {
        "advertiserId": "adv-1",
        "key": "same-source-key",
        "adSpend": "6.42",
        "attributedSales": "10",
        "attributedOrders": "1",
        "attributedUnits": "1",
        "advertisedSkuSales": "10",
        "advertisedSkuUnits": "1",
    }
    candidate = {
        "advertiserId": "adv-1",
        "key": "same-source-key",
        "adSpend": "3.23",
        "attributedSales": "0",
        "attributedOrders": "0",
        "attributedUnits": "0",
        "advertisedSkuSales": "0",
        "advertisedSkuUnits": "0",
    }

    assert not _is_zero_attribution_ad_duplicate_conflict(existing, candidate)


def test_preferred_ad_duplicate_row_uses_higher_spend_then_activity() -> None:
    from app.modules.integration_sync.data_pages_real_sync import _preferred_ad_duplicate_row

    existing = {
        "adSpend": "3.23",
        "numAdsShown": "1223",
        "numAdsClicks": "4",
        "acos": "0",
        "roas": "0",
        "cpc": "0.81",
        "ctr": "0.33",
        "cvr": "0",
    }
    candidate = {
        "adSpend": "6.42",
        "numAdsShown": "2775",
        "numAdsClicks": "8",
        "acos": "0",
        "roas": "0",
        "cpc": "0.80",
        "ctr": "0.29",
        "cvr": "0",
    }

    assert _preferred_ad_duplicate_row(existing, candidate) is candidate


def test_dedupe_ad_rows_for_resolution_matches_write_ads_identity_collapse() -> None:
    from app.modules.integration_sync.data_pages_real_sync import _dedupe_ad_rows_for_resolution

    rows = [
        {
            "advertiserId": "adv-1",
            "key": "same-source-key",
            "adSpend": "6.42",
            "attributedSales": "0",
            "attributedOrders": "0",
            "attributedUnits": "0",
            "advertisedSkuSales": "0",
            "advertisedSkuUnits": "0",
            "numAdsShown": "2775",
            "numAdsClicks": "8",
        },
        {
            "advertiserId": "adv-1",
            "key": "same-source-key",
            "adSpend": "3.23",
            "attributedSales": "0",
            "attributedOrders": "0",
            "attributedUnits": "0",
            "advertisedSkuSales": "0",
            "advertisedSkuUnits": "0",
            "numAdsShown": "1223",
            "numAdsClicks": "4",
        },
        {
            "advertiserId": "adv-1",
            "key": "same-source-key",
            "adSpend": "0",
            "attributedSales": "0",
            "attributedOrders": "0",
            "attributedUnits": "0",
            "advertisedSkuSales": "0",
            "advertisedSkuUnits": "0",
            "numAdsShown": "8",
            "numAdsClicks": "0",
        },
    ]

    deduped = _dedupe_ad_rows_for_resolution(rows)

    assert len(deduped) == 1
    assert deduped[0]["adSpend"] == "6.42"
    assert deduped[0]["numAdsShown"] == "2775"


@pytest.mark.parametrize(
    ("kind", "parser", "types"),
    [
        ("SP", "walmart_ad_item_sp_list", ["sponsoredProducts-manual", "sponsoredProducts-auto"]),
        ("SB", "walmart_ad_item_sb_list", ["sba"]),
        ("SV", "walmart_ad_item_sv_list", ["video"]),
    ],
)
def test_independent_ad_routes(kind, parser, types):
    client = _SequenceClient([_response(parser_key=parser, total=0)])
    runner = _runner(client)
    runner.campaign_type = kind
    assert runner._fetch_ads_all("123") == []
    assert client.calls[0]["parser_key"] == parser
    assert client.calls[0]["body"]["campaignType"] == types


@pytest.mark.parametrize("total", [1, None, -1])
def test_empty_page_without_zero_total_cannot_replace_ad_day(total):
    client = _SequenceClient([_response(parser_key="walmart_ad_item_sb_list", total=total)])
    runner = _runner(client)
    runner.campaign_type = "SB"
    with pytest.raises(DataPagesRealSyncError):
        runner._fetch_ads_all("123")


def test_readonly_ad_probe_uses_one_advertiser_per_type():
    from scripts.probe_walmart_ad_reports import probe

    client = _SequenceClient(
        [
            _response(parser_key="walmart_advertiser_list", rows=({"advertiserId": "123"},)),
            _response(parser_key="walmart_ad_item_sb_list", total=0),
            _response(
                parser_key="walmart_ad_item_sv_list",
                rows=(
                    {
                        "advertiserId": "123",
                        "campaignType": "video",
                        "campaignId": "17",
                        "itemId": "71",
                        "adSpend": "10.00",
                    },
                ),
                total=1,
            ),
        ]
    )
    assert probe(cast(Any, client), date(2026, 12, 19))
    assert [x["body"]["campaignType"] for x in client.calls[1:]] == [["sba"], ["video"]]
    assert all(x["body"]["pageSize"] == 3 for x in client.calls[1:])


@pytest.mark.parametrize("code", [403, 3001008])
def test_ad_permission_failure_never_publishes_empty_page(code):
    client = _SequenceClient([_response(parser_key="walmart_ad_item_sb_list", code=code, total=0)])
    runner = _runner(client)
    runner.campaign_type = "SB"
    with pytest.raises(DataPagesRealSyncError, match=f"ADS_SB_PROVIDER_{code}"):
        runner._fetch_ads_all("123")


def test_incomplete_ad_report_cannot_replace_ad_day():
    row = {
        "advertiserId": "123",
        "campaignType": "sba",
        "campaignId": "1",
        "itemId": "2",
        "adSpend": "3.00",
    }
    client = _SequenceClient(
        [_response(parser_key="walmart_ad_item_sb_list", rows=(row,), total=2)]
    )
    runner = _runner(client)
    runner.campaign_type = "SB"
    with pytest.raises(DataPagesRealSyncError, match="ADS_PAGINATION_INCOMPLETE"):
        runner._fetch_ads_all("123")
