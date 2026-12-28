from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from time import sleep
from typing import Literal, Protocol, cast

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr, field_validator

from app.core.config import Settings
from app.integrations.lingxing.data_pages_contracts import (
    data_pages_probe_page_size,
    data_pages_probe_page_size_limit,
    normalize_data_pages_body,
)
from app.integrations.lingxing.pmc_domestic_contracts import (
    PMC_DOMESTIC_ENDPOINT_SPECS,
    PmcDomesticContractError,
    build_pmc_domestic_page_body,
    get_pmc_domestic_spec,
)
from app.integrations.lingxing.pmc_purchase_contracts import (
    PMC_PURCHASE_ENDPOINT_SPECS,
    PMC_PURCHASE_MAX_PAGE_SIZE,
    PmcPurchaseContractError,
    build_pmc_purchase_page_body,
    get_pmc_purchase_spec,
)
from app.integrations.lingxing.pmc_wfs_contracts import (
    PMC_WFS_BODY_FIELDS,
    PMC_WFS_ENDPOINTS,
    PMC_WFS_MAX_PAGE_SIZE,
    PmcWfsContractError,
    build_pmc_wfs_page_body,
    get_pmc_wfs_spec,
)
from app.integrations.lingxing.query_sign import LingxingQuerySignError, build_query_auth_params
from app.integrations.lingxing.security import redact_json
from app.integrations.lingxing.wfs_cost_valuation_contracts import (
    WFS_COST_VALUATION_ALLOWED_BODY_FIELDS,
    WFS_COST_VALUATION_ENDPOINT,
    WFS_COST_VALUATION_MAX_PAGE_SIZE,
    WFS_COST_VALUATION_OBJECT_TYPE,
    WFS_COST_VALUATION_REQUIRED_BODY_FIELDS,
    WfsCostValuationContractError,
    build_wfs_cost_valuation_body,
)

type LingxingEndpoint = Literal[
    "/erp/sc/routing/inventoryLog/WareHouseInventory/wareHouseCenterStatement",
    "/basicOpen/multiplatform/walmart/list",
    "/basicOpen/platformStatisticsV2/saleStat/pageList",
    "/erp/sc/routing/data/local_inventory/batchGetProductInfo",
    "/pb/mp/shop/v2/getSellerList",
    "/basicOpen/multiplatform/profit/report/order",
    "/basicOpen/finance/settlement/profitList",
    "/erp/sc/routing/data/local_inventory/productList",
    "/erp/sc/routing/finance/currency/currencyMonth",
    "/basicOpen/multiplatformFinance/walmart/bill/statement/list",
    "/pb/mp/order/v2/list",
    "/basicOpen/openapi/multiplatform/walmart/returnOrder/list",
    "/basicOpen/adReport/advertiser/list",
    "/basicOpen/multiplatform/ads/reportAdItemSpList",
    "/basicOpen/multiplatform/ads/queryCampaignSpList",
    "/basicOpen/multiplatform/ads/reportSearchImpressionSpList",
    "/basicOpen/multiplatform/ads/reportKeywordSpList",
    "/basicOpen/multiplatform/ads/reportAdItemSbList",
    "/basicOpen/multiplatform/ads/reportAdItemSvList",
    "/erp/sc/routing/data/local_inventory/getPurchasePlans",
    "/erp/sc/routing/data/local_inventory/purchaseOrderList",
    "/erp/sc/routing/deliveryReceipt/PurchaseReceiptOrder/getOrderList",
    "/erp/sc/data/local_inventory/warehouse",
    "/erp/sc/routing/data/local_inventory/inventoryDetails",
    "/erp/sc/routing/data/local_inventory/getBatchDetailList",
    "/erp/sc/routing/data/local_inventory/getBatchStatementList",
    "/basicOpen/multiplatform/query/shippingList",
    "/basicOpen/multiplatform/query/shippingDetail",
    "/erp/sc/routing/wms/order/wmsOrderList",
    "/basicOpen/multiplatform/wfs/cost/valuation/detail",
    "/cepf/warehouse/api/openApi/queryWFSCargoPage",
    "/cepf/warehouse/api/openApi/queryShippingListPage",
]
type QueryValue = str | int | float | bool | None
type SuccessEvaluator = Callable[[LingxingEndpoint, httpx.Response, JsonValue], bool]
type AuthStrategy = Literal["authorization_header", "query_sign"]

MAX_ATTEMPTS = 2
# 结算利润 PR-2：发货单列表每页上限（接口文档默认 50，探测 200 可用，保守取 100）；
# 销售出库单文档上限 200；Walmart 平台代码 10008。
FIN_SHIPPING_LIST_PAGE_LIMIT = 100
FIN_WMS_ORDER_PAGE_LIMIT = 200
WALMART_PLATFORM_CODE = "10008"
# 这三个路径只能走 fetch_fin_* 三个受控方法（脱敏后落原始层），通用抓取入口 fetch_pages 拒绝。
FIN_SHIPPING_ONLY_PATHS: frozenset[str] = frozenset(
    {
        "/basicOpen/multiplatform/query/shippingList",
        "/basicOpen/multiplatform/query/shippingDetail",
        "/erp/sc/routing/wms/order/wmsOrderList",
    }
)
RETRY_BACKOFF_SECONDS = 0.05
DATA_PAGES_OBJECT_PREFIX = "data_pages_"


class LingxingClientError(RuntimeError):
    """Safe integration error that does not expose request details."""


class LingxingAccessTokenProvider(Protocol):
    def get_access_token(self) -> SecretStr: ...

    def recover_from_access_error(self, provider_code: int | str) -> SecretStr: ...


@dataclass(frozen=True)
class LingxingEndpointContract:
    method: Literal["POST"]
    outbound_enabled: bool
    allow_query_parameters: bool
    require_json_body: bool
    allowed_body_fields: frozenset[str]
    required_body_fields: frozenset[str]
    store_field: str | None
    page_size_field: str | None
    page_field: str | None = None
    offset_field: str | None = None
    rejection_reason: str | None = None
    auth_strategy: AuthStrategy = "authorization_header"


_ENDPOINT_CONTRACTS: dict[LingxingEndpoint, LingxingEndpointContract] = {
    "/basicOpen/multiplatform/walmart/list": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {
                "offset",
                "length",
                "store_ids",
                "listing_time_field",
                "listing_start_time",
                "listing_end_time",
                "status",
                "fulfillment_types",
                "search_field",
                "search_single_value",
                "principalUids",
            }
        ),
        required_body_fields=frozenset({"offset", "length"}),
        store_field="store_ids",
        page_size_field="length",
        offset_field="offset",
    ),
    "/basicOpen/platformStatisticsV2/saleStat/pageList": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {
                "data_type",
                "date_unit",
                "start_date",
                "end_date",
                "page",
                "length",
                "result_type",
                "sids",
            }
        ),
        required_body_fields=frozenset({"page", "length"}),
        store_field="sids",
        page_size_field="length",
        page_field="page",
    ),
    "/basicOpen/multiplatform/profit/report/order": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {
                "offset",
                "length",
                "sids",
                "mids",
                "platformCodeS",
                "transactionTypeS",
                "currencyCode",
                "searchDateType",
                "startDate",
                "endDate",
                "searchField",
                "searchValue",
            }
        ),
        required_body_fields=frozenset({"offset", "length", "sids"}),
        store_field="sids",
        page_size_field="length",
        offset_field="offset",
    ),
    "/pb/mp/shop/v2/getSellerList": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset({"offset", "length", "platform_code", "status", "is_sync"}),
        required_body_fields=frozenset({"offset", "length"}),
        store_field=None,
        page_size_field="length",
        offset_field="offset",
        rejection_reason="pending_store_scope: explicit seller pagination scope is required",
    ),
    "/pb/mp/order/v2/list": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {
                "date_type",
                "start_time",
                "end_time",
                "offset",
                "length",
                "platform_code",
                "store_id",
                "order_status",
                "include_delete",
                "global_order_nos",
                "platform_order_nos",
                "platform_order_names",
            }
        ),
        required_body_fields=frozenset({"date_type", "offset", "length"}),
        store_field="store_id",
        page_size_field="length",
        offset_field="offset",
    ),
    "/basicOpen/openapi/multiplatform/walmart/returnOrder/list": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {
                "dateType",
                "startDate",
                "endDate",
                "pageNum",
                "pageSize",
                "returnTypeList",
                "returnStatusList",
                "storeIdList",
                "searchType",
                "searchSingleValue",
                "searchMultiValue",
                "sortField",
                "sortType",
                "fulfilmentTypeList",
                "returnReasonList",
                "siteCodeList",
            }
        ),
        required_body_fields=frozenset({"dateType", "pageNum", "pageSize"}),
        store_field="storeIdList",
        page_size_field="pageSize",
        page_field="pageNum",
    ),
    "/basicOpen/adReport/advertiser/list": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset({"paging", "page", "limit", "searchText"}),
        required_body_fields=frozenset({"paging", "page", "limit"}),
        store_field=None,
        page_size_field="limit",
        page_field="page",
    ),
    "/basicOpen/multiplatform/ads/reportAdItemSpList": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {
                "advertiserIds",
                "campaignType",
                "startDate",
                "endDate",
                "pageNum",
                "pageSize",
                "paging",
                "day",
                "orderField",
                "orderType",
                "adGroupIds",
                "campaignIds",
                "status",
                "searchText",
                "searchType",
            }
        ),
        required_body_fields=frozenset(
            {"advertiserIds", "campaignType", "startDate", "endDate", "pageNum", "pageSize"}
        ),
        store_field=None,
        page_size_field="pageSize",
        page_field="pageNum",
    ),
    "/basicOpen/multiplatform/ads/queryCampaignSpList": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {
                "advertiserIds",
                "campaignType",
                "startDate",
                "endDate",
                "day",
                "operationSourceType",
                "pageNum",
                "pageSize",
                "paging",
                "orderField",
                "orderType",
                "searchText",
                "status",
            }
        ),
        required_body_fields=frozenset(
            {
                "advertiserIds",
                "campaignType",
                "startDate",
                "endDate",
                "pageNum",
                "pageSize",
                "operationSourceType",
                "paging",
            }
        ),
        store_field=None,
        page_size_field="pageSize",
        page_field="pageNum",
        auth_strategy="query_sign",
    ),
    "/basicOpen/multiplatform/ads/reportSearchImpressionSpList": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {
                "advertiserIds",
                "campaignIds",
                "startDate",
                "endDate",
                "pageNum",
                "pageSize",
                "day",
                "reportFieldFilter",
                "orderField",
                "orderType",
                "operationSourceType",
                "paging",
            }
        ),
        required_body_fields=frozenset(
            {
                "advertiserIds",
                "campaignIds",
                "startDate",
                "endDate",
                "pageNum",
                "pageSize",
            }
        ),
        store_field=None,
        page_size_field="pageSize",
        page_field="pageNum",
        auth_strategy="query_sign",
    ),
    "/basicOpen/multiplatform/ads/reportKeywordSpList": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {
                "advertiserIds",
                "campaignType",
                "startDate",
                "endDate",
                "adGroupIds",
                "campaignIds",
                "day",
                "orderField",
                "orderType",
                "pageNum",
                "pageSize",
                "paging",
                "searchText",
                "status",
            }
        ),
        required_body_fields=frozenset(
            {
                "advertiserIds",
                "campaignType",
                "startDate",
                "endDate",
                "pageNum",
                "pageSize",
            }
        ),
        store_field=None,
        page_size_field="pageSize",
        page_field="pageNum",
        auth_strategy="query_sign",
    ),
    "/erp/sc/routing/data/local_inventory/batchGetProductInfo": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset({"productIds"}),
        required_body_fields=frozenset({"productIds"}),
        store_field=None,
        page_size_field=None,
        auth_strategy="query_sign",
    ),
    # Monthly FX rates. Read-only; one request per month, no pagination.
    "/erp/sc/routing/finance/currency/currencyMonth": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset({"date"}),
        required_body_fields=frozenset({"date"}),
        store_field=None,
        page_size_field=None,
        auth_strategy="query_sign",
    ),
    # Walmart bill (settlement) lines. Read-only; one store per request, offset/length paging,
    # startDate / endDate filter on the transaction posted date (confirmed on 2026-10-26 data).
    # Auth: query sign (the provider rejects the Authorization header on this path).
    "/basicOpen/multiplatformFinance/walmart/bill/statement/list": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset({"offset", "length", "sids", "startDate", "endDate"}),
        required_body_fields=frozenset({"offset", "length", "sids", "startDate", "endDate"}),
        store_field="sids",
        page_size_field="length",
        offset_field="offset",
        auth_strategy="query_sign",
    ),
    # 结算利润 PR-2（财务发货单 / 发货单明细 / 销售出库单）。只读；分页由同步处理器控制，
    # 一个店一次请求。三个接口都走 query sign（basicOpen 与 wms 路径不认 Authorization 头）。
    "/basicOpen/multiplatform/query/shippingList": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {"platformCodes", "storeIds", "timeField", "startTime", "endTime", "offset", "length"}
        ),
        required_body_fields=frozenset(
            {"platformCodes", "storeIds", "timeField", "startTime", "endTime", "offset", "length"}
        ),
        store_field="storeIds",
        page_size_field="length",
        offset_field="offset",
        auth_strategy="query_sign",
    ),
    "/basicOpen/multiplatform/query/shippingDetail": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset({"shippingListCode"}),
        required_body_fields=frozenset({"shippingListCode"}),
        store_field=None,
        page_size_field=None,
        auth_strategy="query_sign",
    ),
    # 页码分页（page/page_size）。这里不填 page_field：合同层的 page_field 只允许第 1 页，
    # 翻页由 fetch_fin_wms_order_page 自己校验 page == page_no。
    "/erp/sc/routing/wms/order/wmsOrderList": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset(
            {"sid_arr", "time_type", "start_date", "end_date", "page", "page_size"}
        ),
        required_body_fields=frozenset(
            {"sid_arr", "time_type", "start_date", "end_date", "page", "page_size"}
        ),
        store_field="sid_arr",
        page_size_field="page_size",
        auth_strategy="query_sign",
    ),
    "/erp/sc/routing/data/local_inventory/productList": LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=frozenset({"offset", "length"}),
        required_body_fields=frozenset(),
        store_field=None,
        page_size_field="length",
        offset_field="offset",
        auth_strategy="query_sign",
    ),
    # PMC purchase board (Gate 2, PR-A). Read-only, offset/length, max 500 per page.
    # Field sets mirror official_verified_interfaces.csv; see pmc_purchase_contracts.py.
    **{
        spec.api_path: LingxingEndpointContract(
            method="POST",
            outbound_enabled=True,
            allow_query_parameters=False,
            require_json_body=True,
            allowed_body_fields=spec.allowed_body_fields,
            required_body_fields=spec.required_body_fields,
            store_field=spec.store_field,
            page_size_field="length",
            offset_field="offset",
            auth_strategy="query_sign",
        )
        for spec in PMC_PURCHASE_ENDPOINT_SPECS.values()
    },
    **{
        spec.api_path: LingxingEndpointContract(
            method="POST",
            outbound_enabled=True,
            allow_query_parameters=False,
            require_json_body=True,
            allowed_body_fields=spec.allowed_body_fields,
            required_body_fields=spec.required_body_fields,
            store_field=None,
            page_size_field="length",
            offset_field="offset",
            auth_strategy="query_sign",
        )
        for spec in PMC_DOMESTIC_ENDPOINT_SPECS.values()
    },
    # LX-8437AD0BCB9E WFS cost valuation flow (inventory claim PR 1). Read-only; the
    # governed sync is disabled by default and never filters businessType.
    WFS_COST_VALUATION_ENDPOINT: LingxingEndpointContract(
        method="POST",
        outbound_enabled=True,
        allow_query_parameters=False,
        require_json_body=True,
        allowed_body_fields=WFS_COST_VALUATION_ALLOWED_BODY_FIELDS,
        required_body_fields=WFS_COST_VALUATION_REQUIRED_BODY_FIELDS,
        store_field=None,
        page_size_field="length",
        offset_field="offset",
        auth_strategy="query_sign",
    ),
    # PMC WFS 货件看板 PR-1：领星 WFS 货件列表（LX-C95DBD64F2A9）、平台仓发货单（LX-C99E2D00C76D）。
    # 只读；请求体只有 offset / length / start_time / end_time（按创建时间），
    # 只能走 fetch_pmc_wfs_page。
    **{
        path: LingxingEndpointContract(
            method="POST",
            outbound_enabled=True,
            allow_query_parameters=False,
            require_json_body=True,
            allowed_body_fields=PMC_WFS_BODY_FIELDS,
            required_body_fields=PMC_WFS_BODY_FIELDS,
            store_field=None,
            page_size_field="length",
            offset_field="offset",
            auth_strategy="query_sign",
        )
        for path in sorted(PMC_WFS_ENDPOINTS)
    },
}


def _required_integer(value: JsonValue, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise LingxingClientError("Lingxing outbound pagination scope is invalid")
    return value


def _required_store_ids(value: JsonValue) -> set[str]:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        normalized_single = str(value).strip()
        if not normalized_single:
            raise LingxingClientError("Lingxing outbound store scope is invalid")
        return {normalized_single}
    if not isinstance(value, list) or not value:
        raise LingxingClientError("Lingxing outbound store scope is invalid")
    stores: set[str] = set()
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (str, int)):
            raise LingxingClientError("Lingxing outbound store scope is invalid")
        normalized = str(item).strip()
        if not normalized:
            raise LingxingClientError("Lingxing outbound store scope is invalid")
        stores.add(normalized)
    return stores


def _provider_code(value: JsonValue) -> int | None:
    if not isinstance(value, dict):
        return None
    code = value.get("code")
    if isinstance(code, bool):
        return None
    if isinstance(code, int):
        return code
    if isinstance(code, str):
        try:
            return int(code.strip())
        except ValueError:
            return None
    return None


class LingxingPageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    page_no: int = Field(ge=1)
    page_size: int = Field(ge=1, le=3)
    params: dict[str, QueryValue] | None = None
    body: JsonValue = None


class LingxingCaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    api_path: LingxingEndpoint
    pages: tuple[LingxingPageRequest, ...] = Field(min_length=1, max_length=1)
    store_ids: tuple[str, ...] = Field(min_length=1)
    object_type: str = Field(min_length=1, max_length=128)
    trace_id: str = Field(min_length=1, max_length=255)
    run_id: str = Field(min_length=1, max_length=255)
    batch_id: str = Field(min_length=1, max_length=255)
    data_date: date | None = None
    store_name: str | None = Field(default=None, max_length=255)
    extra: JsonValue = None

    @field_validator("store_ids")
    @classmethod
    def validate_store_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(store_id.strip() for store_id in value)
        if any(not store_id for store_id in normalized) or len(set(normalized)) != len(normalized):
            raise ValueError("store_ids must be nonblank and unique")
        return normalized


class LingxingRawEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    api_path: LingxingEndpoint
    request_method: Literal["POST"] = "POST"
    request_params_json: JsonValue = None
    request_body_json: JsonValue = None
    response_json: JsonValue = None
    response_code: int | None = None
    is_success: bool
    error_code: str | None = None
    error_message: str | None = None
    data_date: date | None = None
    pulled_at: datetime
    page_no: int = Field(ge=1)
    page_size: int = Field(ge=1, le=1000)
    store_id: str | None = Field(default=None, min_length=1)
    store_name: str | None = Field(default=None, min_length=1, max_length=255)
    object_type: str = Field(min_length=1, max_length=128)
    trace_id: str = Field(min_length=1, max_length=255)
    run_id: str = Field(min_length=1, max_length=255)
    batch_id: str = Field(min_length=1, max_length=255)
    attempt_no: int = Field(ge=1)
    extra_json: JsonValue = None


class LingxingReadonlyClient:
    def __init__(
        self,
        settings: Settings,
        *,
        token_provider: LingxingAccessTokenProvider,
        success_evaluator: SuccessEvaluator,
        transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] = sleep,
    ) -> None:
        if settings.lingxing_base_url is None:
            raise LingxingClientError("Lingxing client configuration is unavailable")
        self._settings = settings
        self._token_provider = token_provider
        self._success_evaluator = success_evaluator
        self._sleeper = sleeper
        self._client = httpx.Client(
            base_url=settings.lingxing_base_url,
            timeout=settings.lingxing_timeout_ms / 1_000,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def fetch_pages(self, request: LingxingCaptureRequest) -> list[LingxingRawEnvelope]:
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        contract = _ENDPOINT_CONTRACTS.get(request.api_path)
        if contract is None:
            raise LingxingClientError("Lingxing endpoint is not approved")
        if request.api_path == "/erp/sc/routing/data/local_inventory/batchGetProductInfo":
            raise LingxingClientError("Use the controlled ProductInfo batch method")
        if request.api_path in FIN_SHIPPING_ONLY_PATHS:
            raise LingxingClientError("Use the controlled settlement sync methods")
        if request.api_path in PMC_WFS_ENDPOINTS:
            raise LingxingClientError("Use the controlled PMC WFS shipment method")
        if not contract.outbound_enabled:
            raise LingxingClientError(contract.rejection_reason or "Lingxing endpoint is disabled")
        if not request.store_ids:
            raise LingxingClientError("Lingxing store allowlist is required")
        if len(request.pages) != 1 or len(request.pages) > self._settings.lingxing_max_sample_pages:
            raise LingxingClientError("Lingxing page limit exceeded")

        is_data_pages = request.object_type.startswith(DATA_PAGES_OBJECT_PREFIX)
        if not is_data_pages and any(
            page.page_size > self._settings.lingxing_sample_page_size for page in request.pages
        ):
            raise LingxingClientError("Lingxing page size limit exceeded")

        page_size_limit = (
            data_pages_probe_page_size_limit(
                request.api_path,
                self._settings.lingxing_sample_page_size,
            )
            if is_data_pages
            else self._settings.lingxing_sample_page_size
        )
        pages = tuple(
            page.model_copy(
                update={
                    "page_size": data_pages_probe_page_size(request.api_path, page.page_size),
                    "body": normalize_data_pages_body(
                        request.api_path,
                        page.body,
                        page_size=page.page_size,
                    ),
                }
            )
            if is_data_pages
            else page
            for page in request.pages
        )
        for page in pages:
            self._validate_outbound_contract(
                request,
                page,
                contract,
                page_size_limit=page_size_limit,
                first_page_only=True,
            )
        return [
            self._fetch_page(
                request,
                page,
                contract,
                force_query_sign=is_data_pages,
            )
            for page in pages
        ]

    def fetch_product_list_page(
        self,
        *,
        offset: int,
        length: int,
        page_no: int,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """Fetch one authorized ProductList page for the governed server sync."""
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        if not source_account_ref or source_account_ref != source_account_ref.strip():
            raise LingxingClientError("Lingxing source account scope is invalid")
        _required_integer(offset, minimum=0)
        _required_integer(page_no, minimum=1)
        if _required_integer(length, minimum=1) > 1000:
            raise LingxingClientError("Lingxing outbound page size is invalid")
        page = LingxingPageRequest.model_construct(
            page_no=page_no,
            page_size=length,
            params=None,
            body={"offset": offset, "length": length},
        )
        capture = LingxingCaptureRequest(
            api_path="/erp/sc/routing/data/local_inventory/productList",
            pages=(page,),
            store_ids=(source_account_ref,),
            object_type="lingxing_product_list",
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=1000,
            first_page_only=False,
        )
        return self._fetch_page(capture, page, contract)

    def fetch_fx_month(
        self,
        *,
        month: str,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """Fetch one month of Lingxing FX rates for the governed sync."""
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        if not source_account_ref or source_account_ref != source_account_ref.strip():
            raise LingxingClientError("Lingxing source account scope is invalid")
        page = LingxingPageRequest.model_construct(
            page_no=1,
            page_size=1,
            params=None,
            body={"date": month},
        )
        capture = LingxingCaptureRequest(
            api_path="/erp/sc/routing/finance/currency/currencyMonth",
            pages=(page,),
            store_ids=(source_account_ref,),
            object_type="lingxing_fx_rate",
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=1,
            first_page_only=True,
        )
        return self._fetch_page(capture, page, contract)

    def fetch_walmart_bill_page(
        self,
        *,
        store_id: str,
        offset: int,
        length: int,
        page_no: int,
        start_date: date,
        end_date: date,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """Fetch one governed page of Walmart bill lines for a single store and date window."""
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        if (
            not source_account_ref
            or source_account_ref != source_account_ref.strip()
            or not store_id.isdigit()
            or start_date > end_date
        ):
            raise LingxingClientError("Lingxing Walmart bill scope is invalid")
        _required_integer(offset, minimum=0)
        _required_integer(page_no, minimum=1)
        if _required_integer(length, minimum=1) > 200:
            raise LingxingClientError("Lingxing Walmart bill page size is invalid")
        page = LingxingPageRequest.model_construct(
            page_no=page_no,
            page_size=length,
            params=None,
            body={
                "offset": offset,
                "length": length,
                "sids": [store_id],
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
            },
        )
        capture = LingxingCaptureRequest(
            api_path="/basicOpen/multiplatformFinance/walmart/bill/statement/list",
            pages=(page,),
            store_ids=(store_id,),
            object_type="lingxing_walmart_bill_statement",
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
            data_date=end_date,
            extra={"source_account_ref": source_account_ref},
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=200,
            first_page_only=False,
        )
        return self._fetch_page(capture, page, contract)

    # ------------------------------------------------------------ 结算利润 PR-2

    def _fin_scope_check(self, source_account_ref: str, store_id: str) -> None:
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        if (
            not source_account_ref
            or source_account_ref != source_account_ref.strip()
            or not store_id.isdigit()
        ):
            raise LingxingClientError("Lingxing settlement scope is invalid")

    def fetch_fin_shipping_list_page(
        self,
        *,
        store_id: str,
        offset: int,
        length: int,
        page_no: int,
        start_date: date,
        end_date: date,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """一页平台仓发货单（v2，只查 Walmart 10008，按发货时间 timeField=2 过滤）。"""
        self._fin_scope_check(source_account_ref, store_id)
        if start_date > end_date:
            raise LingxingClientError("Lingxing settlement scope is invalid")
        _required_integer(offset, minimum=0)
        _required_integer(page_no, minimum=1)
        if _required_integer(length, minimum=1) > FIN_SHIPPING_LIST_PAGE_LIMIT:
            raise LingxingClientError("Lingxing shipping list page size is invalid")
        page = LingxingPageRequest.model_construct(
            page_no=page_no,
            page_size=length,
            params=None,
            body={
                "platformCodes": [WALMART_PLATFORM_CODE],
                "storeIds": [store_id],
                "timeField": 2,
                "startTime": start_date.isoformat(),
                "endTime": end_date.isoformat(),
                "offset": offset,
                "length": length,
            },
        )
        capture = LingxingCaptureRequest(
            api_path="/basicOpen/multiplatform/query/shippingList",
            pages=(page,),
            store_ids=(store_id,),
            object_type="lingxing_fin_shipping_list",
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
            data_date=end_date,
            extra={"source_account_ref": source_account_ref},
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=FIN_SHIPPING_LIST_PAGE_LIMIT,
            first_page_only=False,
        )
        return self._fetch_page(capture, page, contract)

    def fetch_fin_shipping_detail(
        self,
        *,
        store_id: str,
        shipping_list_code: str,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """一张发货单的详情（含 firstLetListResponseList 货本），一次请求一张。"""
        self._fin_scope_check(source_account_ref, store_id)
        code = shipping_list_code.strip()
        if not code or code != shipping_list_code or len(code) > 64:
            raise LingxingClientError("Lingxing shipping list code is invalid")
        page = LingxingPageRequest.model_construct(
            page_no=1,
            page_size=1,
            params=None,
            body={"shippingListCode": code},
        )
        capture = LingxingCaptureRequest(
            api_path="/basicOpen/multiplatform/query/shippingDetail",
            pages=(page,),
            store_ids=(store_id,),
            object_type="lingxing_fin_shipping_detail",
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
            extra={"source_account_ref": source_account_ref},
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=1,
            first_page_only=True,
        )
        return self._fetch_page(capture, page, contract)

    def fetch_fin_wms_order_page(
        self,
        *,
        store_id: str,
        page_no: int,
        page_size: int,
        start_date: date,
        end_date: date,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """一页销售出库单（按变更时间 update_at 过滤，页码分页）。"""
        self._fin_scope_check(source_account_ref, store_id)
        if start_date > end_date:
            raise LingxingClientError("Lingxing settlement scope is invalid")
        _required_integer(page_no, minimum=1)
        if _required_integer(page_size, minimum=1) > FIN_WMS_ORDER_PAGE_LIMIT:
            raise LingxingClientError("Lingxing wms order page size is invalid")
        page = LingxingPageRequest.model_construct(
            page_no=page_no,
            page_size=page_size,
            params=None,
            body={
                "sid_arr": [store_id],
                "time_type": "update_at",
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "page": page_no,
                "page_size": page_size,
            },
        )
        capture = LingxingCaptureRequest(
            api_path="/erp/sc/routing/wms/order/wmsOrderList",
            pages=(page,),
            store_ids=(store_id,),
            object_type="lingxing_fin_wms_outbound_order",
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
            data_date=end_date,
            extra={"source_account_ref": source_account_ref},
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=FIN_WMS_ORDER_PAGE_LIMIT,
            first_page_only=False,
        )
        return self._fetch_page(capture, page, contract)

    def fetch_wfs_settlement_page(
        self,
        *,
        store_id: str,
        offset: int,
        length: int,
        page_no: int,
        start_date: date,
        end_date: date,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
        msku: str | None = None,
    ) -> LingxingRawEnvelope:
        """Fetch one governed WFS settlement page.

        Pagination is intentionally controlled by the Integration Sync handler;
        this method cannot issue unscoped or unbounded requests.
        """
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        if (
            not source_account_ref
            or source_account_ref != source_account_ref.strip()
            or not store_id.isdigit()
            or start_date > end_date
        ):
            raise LingxingClientError("Lingxing WFS scope is invalid")
        _required_integer(offset, minimum=0)
        _required_integer(page_no, minimum=1)
        if _required_integer(length, minimum=1) > 20:
            raise LingxingClientError("Lingxing WFS page size is invalid")

        body: dict[str, JsonValue] = {
            "offset": offset,
            "length": length,
            "sids": store_id,
            "platformCodeS": ["10008"],
            "transactionTypeS": [0],
            "currencyCode": "USD",
            "searchDateType": "2",
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
        }
        if msku is not None:
            normalized_msku = msku.strip()
            if not normalized_msku:
                raise LingxingClientError("Lingxing WFS MSKU is invalid")
            body["searchField"] = "msku"
            body["searchValue"] = normalized_msku

        page = LingxingPageRequest.model_construct(
            page_no=page_no,
            page_size=length,
            params=None,
            body=body,
        )
        capture = LingxingCaptureRequest(
            api_path="/basicOpen/multiplatform/profit/report/order",
            pages=(page,),
            store_ids=(store_id,),
            object_type="wfs_settlement_profit_order",
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
            data_date=end_date,
            extra={"source_account_ref": source_account_ref},
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=20,
            first_page_only=False,
        )
        return self._fetch_page(capture, page, contract)

    def fetch_pmc_purchase_page(
        self,
        *,
        api_path: str,
        offset: int,
        length: int,
        page_no: int,
        start_date: date,
        end_date: date,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
        date_dimension: str | int | None = None,
        extra: JsonValue = None,
    ) -> LingxingRawEnvelope:
        """Fetch one authorized PMC purchase-board page for the governed server sync.

        Restricted to the three registered purchase endpoints; the body is built by
        ``build_pmc_purchase_page_body`` so it can only contain reviewed fields.
        """
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        if not source_account_ref or source_account_ref != source_account_ref.strip():
            raise LingxingClientError("Lingxing source account scope is invalid")
        _required_integer(page_no, minimum=1)
        try:
            spec = get_pmc_purchase_spec(api_path)
            body = build_pmc_purchase_page_body(
                api_path,
                offset=offset,
                length=length,
                start_date=start_date,
                end_date=end_date,
                date_dimension=date_dimension,
                extra=extra,
            )
        except PmcPurchaseContractError as exc:
            raise LingxingClientError(str(exc)) from exc
        page = LingxingPageRequest.model_construct(
            page_no=page_no,
            page_size=length,
            params=None,
            body=body,
        )
        capture = LingxingCaptureRequest(
            api_path=spec.api_path,
            pages=(page,),
            store_ids=(source_account_ref,),
            object_type=spec.object_type,
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=PMC_PURCHASE_MAX_PAGE_SIZE,
            first_page_only=False,
        )
        return self._fetch_page(capture, page, contract, max_attempts=1)

    def fetch_pmc_domestic_page(
        self,
        *,
        api_path: str,
        offset: int,
        length: int,
        page_no: int,
        start_date: date | None,
        end_date: date | None,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        if not source_account_ref or source_account_ref != source_account_ref.strip():
            raise LingxingClientError("Lingxing source account scope is invalid")
        _required_integer(page_no, minimum=1)
        try:
            spec = get_pmc_domestic_spec(api_path)
            body = build_pmc_domestic_page_body(
                api_path,
                offset=offset,
                length=length,
                start_date=start_date,
                end_date=end_date,
                extra={"show_zero_stock": 1} if api_path.endswith("/getBatchDetailList") else None,
            )
        except PmcDomesticContractError as exc:
            raise LingxingClientError(str(exc)) from exc
        page = LingxingPageRequest.model_construct(
            page_no=page_no,
            page_size=length,
            params=None,
            body=body,
        )
        capture = LingxingCaptureRequest(
            api_path=spec.api_path,
            pages=(page,),
            store_ids=(source_account_ref,),
            object_type=spec.object_type,
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=spec.max_page_size,
            first_page_only=False,
        )
        return self._fetch_page(capture, page, contract, max_attempts=1)

    def fetch_inbound_page(
        self,
        *,
        api_path: str,
        body: dict[str, JsonValue],
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """File-only caller still uses the shared allowlist, query signing and real-call gate."""
        from app.integrations.lingxing.pmc_domestic_contracts import (
            BATCH_DETAIL_LIST_ENDPOINT,
            WAREHOUSE_STATEMENT_ENDPOINT,
        )

        if not self._settings.lingxing_enable_real_calls or api_path not in {
            BATCH_DETAIL_LIST_ENDPOINT,
            WAREHOUSE_STATEMENT_ENDPOINT,
        }:
            raise LingxingClientError("Inbound collection is not authorized")
        if (
            not source_account_ref.strip()
            or not isinstance(body.get("wids"), str)
            or not body["wids"].strip()
        ):
            raise LingxingClientError("Inbound source scope is missing")
        spec = get_pmc_domestic_spec(api_path)
        page = LingxingPageRequest.model_construct(
            page_no=1, page_size=body.get("length"), params=None, body=body
        )
        capture = LingxingCaptureRequest(
            api_path=spec.api_path,
            pages=(page,),
            store_ids=(source_account_ref,),
            object_type=spec.object_type,
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture, page, contract, page_size_limit=spec.max_page_size, first_page_only=False
        )
        if api_path == WAREHOUSE_STATEMENT_ENDPOINT:
            try:
                start = date.fromisoformat(str(body["start_date"]))
                end = date.fromisoformat(str(body["end_date"]))
                if not 0 < (end - start).days <= 30:
                    raise ValueError
            except (ValueError, KeyError):
                raise LingxingClientError("Inbound date window invalid") from None
        elif body.get("show_zero_stock") != 1:
            raise LingxingClientError("Inbound batch snapshot must include zero stock")
        return self._fetch_page(capture, page, contract)

    def fetch_wfs_cost_valuation_page(
        self,
        *,
        start_date: date,
        end_date: date,
        offset: int,
        length: int,
        page_no: int,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """Fetch one governed LX-8437AD0BCB9E page; pagination is owned by the handler."""
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        if not source_account_ref or source_account_ref != source_account_ref.strip():
            raise LingxingClientError("Lingxing WFS cost valuation scope is invalid")
        _required_integer(page_no, minimum=1)
        try:
            body = build_wfs_cost_valuation_body(
                start=start_date, end=end_date, offset=offset, length=length
            )
        except WfsCostValuationContractError:
            raise LingxingClientError("Lingxing WFS cost valuation request is invalid") from None
        page = LingxingPageRequest.model_construct(
            page_no=page_no, page_size=length, params=None, body=body
        )
        capture = LingxingCaptureRequest(
            api_path=WFS_COST_VALUATION_ENDPOINT,
            pages=(page,),
            store_ids=(source_account_ref,),
            object_type=WFS_COST_VALUATION_OBJECT_TYPE,
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
            data_date=end_date,
            extra={"source_account_ref": source_account_ref},
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=WFS_COST_VALUATION_MAX_PAGE_SIZE,
            first_page_only=False,
        )
        return self._fetch_page(capture, page, contract)

    def fetch_pmc_wfs_page(
        self,
        *,
        api_path: str,
        start_date: date,
        end_date: date,
        offset: int,
        length: int,
        page_no: int,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """Fetch one governed PMC WFS shipment / shipping-list page; the handler pages."""
        if not self._settings.lingxing_enable_real_calls:
            raise LingxingClientError("Lingxing calls are disabled")
        if not source_account_ref or source_account_ref != source_account_ref.strip():
            raise LingxingClientError("Lingxing PMC WFS scope is invalid")
        _required_integer(page_no, minimum=1)
        try:
            spec = get_pmc_wfs_spec(api_path)
            body = build_pmc_wfs_page_body(
                api_path, start=start_date, end=end_date, offset=offset, length=length
            )
        except PmcWfsContractError:
            raise LingxingClientError("Lingxing PMC WFS request is invalid") from None
        page = LingxingPageRequest.model_construct(
            page_no=page_no, page_size=length, params=None, body=body
        )
        capture = LingxingCaptureRequest(
            api_path=spec.api_path,
            pages=(page,),
            store_ids=(source_account_ref,),
            object_type=spec.object_type,
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
            data_date=end_date,
            extra={"source_account_ref": source_account_ref},
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=PMC_WFS_MAX_PAGE_SIZE,
            first_page_only=False,
        )
        return self._fetch_page(capture, page, contract)

    def fetch_batch_product_info(
        self,
        *,
        product_ids: tuple[str, ...],
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope:
        """Fetch one owner-authorized ProductInfo ID batch with one attempt."""
        if not (
            self._settings.lingxing_enable_real_calls
            and self._settings.lingxing_enable_batch_product_info_requests
        ):
            raise LingxingClientError("Lingxing ProductInfo calls are disabled")
        if not source_account_ref or source_account_ref != source_account_ref.strip():
            raise LingxingClientError("Lingxing source account scope is invalid")
        if (
            not 1 <= len(product_ids) <= 20
            or len(set(product_ids)) != len(product_ids)
            or any(not value or value != value.strip() for value in product_ids)
        ):
            raise LingxingClientError("Lingxing ProductInfo batch scope is invalid")
        page = LingxingPageRequest.model_construct(
            page_no=1,
            page_size=len(product_ids),
            params=None,
            body={"productIds": list(product_ids)},
        )
        capture = LingxingCaptureRequest(
            api_path="/erp/sc/routing/data/local_inventory/batchGetProductInfo",
            pages=(page,),
            store_ids=(source_account_ref,),
            object_type="lingxing_batch_product_info",
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
        )
        contract = _ENDPOINT_CONTRACTS[capture.api_path]
        self._validate_outbound_contract(
            capture,
            page,
            contract,
            page_size_limit=20,
            first_page_only=True,
        )
        return self._fetch_page(capture, page, contract, max_attempts=1)

    def _validate_outbound_contract(
        self,
        capture: LingxingCaptureRequest,
        page: LingxingPageRequest,
        contract: LingxingEndpointContract,
        *,
        page_size_limit: int,
        first_page_only: bool,
    ) -> None:
        if page.params and not contract.allow_query_parameters:
            raise LingxingClientError("Lingxing endpoint does not allow query parameters")
        body = page.body
        if not contract.require_json_body or not isinstance(body, dict):
            raise LingxingClientError("Lingxing endpoint requires a JSON object body")
        body_fields = frozenset(body)
        if not body_fields and contract.rejection_reason is not None:
            raise LingxingClientError(contract.rejection_reason)
        if not contract.required_body_fields.issubset(body_fields):
            raise LingxingClientError("Lingxing outbound body does not match endpoint contract")
        if not body_fields.issubset(contract.allowed_body_fields):
            raise LingxingClientError("Lingxing outbound body does not match endpoint contract")

        if contract.store_field is not None and contract.store_field in body:
            stores = _required_store_ids(body[contract.store_field])
            if not stores.issubset(set(capture.store_ids)):
                raise LingxingClientError(
                    "Lingxing outbound store scope is missing or unauthorized"
                )
        if contract.page_size_field is not None and contract.page_size_field in body:
            length = _required_integer(body[contract.page_size_field], minimum=1)
            if length != page.page_size or length > page_size_limit:
                raise LingxingClientError("Lingxing outbound page size is missing or inconsistent")
        if first_page_only and page.page_no != 1:
            raise LingxingClientError("Lingxing outbound page number is inconsistent")
        if contract.page_field is not None and contract.page_field in body:
            if _required_integer(body[contract.page_field], minimum=1) != 1:
                raise LingxingClientError("Lingxing outbound page number is inconsistent")
        if contract.offset_field is not None and contract.offset_field in body:
            _required_integer(body[contract.offset_field], minimum=0)
        if contract.auth_strategy == "query_sign" and not self._settings.lingxing_app_id:
            raise LingxingClientError("Lingxing query-sign configuration is unavailable")

    def _fetch_page(
        self,
        capture: LingxingCaptureRequest,
        page: LingxingPageRequest,
        contract: LingxingEndpointContract,
        *,
        max_attempts: int = MAX_ATTEMPTS,
        force_query_sign: bool = False,
    ) -> LingxingRawEnvelope:
        last_status: int | None = None
        response_json: JsonValue = None
        next_access_token: SecretStr | None = None
        recovery_attempted = False
        for attempt in range(1, max_attempts + 1):
            try:
                access_token = next_access_token or self._token_provider.get_access_token()
                next_access_token = None
            except Exception:
                return self._envelope(
                    capture,
                    page,
                    attempt=attempt,
                    response_code=last_status,
                    response_json=response_json,
                    error_code="AUTH_ERROR",
                    error_message="Lingxing authorization is unavailable",
                )
            try:
                headers: dict[str, str]
                query_params: dict[str, str] | None = None
                if force_query_sign or contract.auth_strategy == "query_sign":
                    if not self._settings.lingxing_app_id:
                        raise LingxingClientError(
                            "Lingxing query-sign configuration is unavailable"
                        )
                    headers = {"Accept": "application/json"}
                    query_params = build_query_auth_params(
                        cast(dict[str, JsonValue], page.body),
                        access_token=access_token,
                        app_id=self._settings.lingxing_app_id,
                    )
                else:
                    headers = {"Authorization": access_token.get_secret_value()}
                outbound = self._client.build_request(
                    contract.method,
                    capture.api_path,
                    headers=headers,
                    params=query_params,
                    json=page.body,
                )
                response = self._client.send(outbound)
                last_status = response.status_code
                if len(response.content) > self._settings.lingxing_max_response_bytes:
                    return self._envelope(
                        capture,
                        page,
                        attempt=attempt,
                        response_code=last_status,
                        response_json=None,
                        error_code="RESPONSE_TOO_LARGE",
                        error_message="Lingxing response exceeded configured byte limit",
                    )
                try:
                    response_json = cast(JsonValue, response.json())
                except ValueError:
                    return self._envelope(
                        capture,
                        page,
                        attempt=attempt,
                        response_code=last_status,
                        response_json=None,
                        error_code="INVALID_JSON",
                        error_message="Lingxing response was not valid JSON",
                    )
                if response.status_code >= 500 and attempt < max_attempts:
                    self._sleeper(RETRY_BACKOFF_SECONDS * attempt)
                    continue
                if not response.is_success:
                    return self._envelope(
                        capture,
                        page,
                        attempt=attempt,
                        response_code=last_status,
                        response_json=response_json,
                        error_code="HTTP_ERROR",
                        error_message="Lingxing HTTP request failed",
                    )
                provider_code = _provider_code(response_json)
                if provider_code == 2001003:
                    if recovery_attempted or attempt >= max_attempts:
                        return self._envelope(
                            capture,
                            page,
                            attempt=attempt,
                            response_code=last_status,
                            response_json=response_json,
                            error_code="PROVIDER_ERROR",
                            error_message="Lingxing provider reported failure",
                        )
                    try:
                        next_access_token = self._token_provider.recover_from_access_error(
                            provider_code
                        )
                    except Exception:
                        return self._envelope(
                            capture,
                            page,
                            attempt=attempt,
                            response_code=last_status,
                            response_json=response_json,
                            error_code="AUTH_ERROR",
                            error_message="Lingxing authorization recovery failed",
                        )
                    recovery_attempted = True
                    continue
                try:
                    provider_succeeded = self._success_evaluator(
                        capture.api_path,
                        response,
                        response_json,
                    )
                except Exception:
                    provider_succeeded = False
                if not provider_succeeded:
                    return self._envelope(
                        capture,
                        page,
                        attempt=attempt,
                        response_code=last_status,
                        response_json=response_json,
                        error_code="PROVIDER_ERROR",
                        error_message="Lingxing provider reported failure",
                    )
                return self._envelope(
                    capture,
                    page,
                    attempt=attempt,
                    response_code=last_status,
                    response_json=response_json,
                )
            except (LingxingClientError, LingxingQuerySignError):
                return self._envelope(
                    capture,
                    page,
                    attempt=attempt,
                    response_code=last_status,
                    response_json=response_json,
                    error_code="AUTH_ERROR",
                    error_message="Lingxing query-sign authentication is unavailable",
                )
            except httpx.HTTPError:
                if attempt < max_attempts:
                    self._sleeper(RETRY_BACKOFF_SECONDS * attempt)
                    continue
        return self._envelope(
            capture,
            page,
            attempt=max_attempts,
            response_code=last_status,
            response_json=response_json,
            error_code="TRANSPORT_ERROR",
            error_message="Lingxing transport request failed",
        )

    @staticmethod
    def _envelope(
        capture: LingxingCaptureRequest,
        page: LingxingPageRequest,
        *,
        attempt: int,
        response_code: int | None,
        response_json: JsonValue,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> LingxingRawEnvelope:
        return LingxingRawEnvelope(
            api_path=capture.api_path,
            request_params_json=redact_json(cast(JsonValue, page.params)),
            request_body_json=redact_json(page.body),
            response_json=redact_json(response_json),
            response_code=response_code,
            is_success=error_code is None,
            error_code=error_code,
            error_message=error_message,
            data_date=capture.data_date,
            pulled_at=datetime.now(UTC),
            page_no=page.page_no,
            page_size=page.page_size,
            store_id=capture.store_ids[0] if len(capture.store_ids) == 1 else None,
            store_name=capture.store_name,
            object_type=capture.object_type,
            trace_id=capture.trace_id,
            run_id=capture.run_id,
            batch_id=capture.batch_id,
            attempt_no=attempt,
            extra_json=redact_json(capture.extra),
        )
