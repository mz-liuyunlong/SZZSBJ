from __future__ import annotations

import json
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    SerializationInfo,
    StringConstraints,
    field_validator,
)

from app.modules.data_pages.listing_exact_facets import FACET_FIELDS, parse_exact_filters
from app.modules.data_pages.listing_sort import parse_listing_sort

Nonblank128 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


def _api_decimal(value: Decimal, info: SerializationInfo) -> str:
    if info.context and info.context.get("preserve_decimal_places"):
        return format(value, "f")
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


Money = Annotated[
    Decimal,
    Field(max_digits=18),
    PlainSerializer(_api_decimal, return_type=str, when_used="json"),
]
Ratio = Annotated[
    Decimal,
    Field(max_digits=18, decimal_places=6),
    PlainSerializer(_api_decimal, return_type=str, when_used="json"),
]


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True, hide_input_in_errors=True)

    @field_validator("start_date", "end_date", check_fields=False)
    @classmethod
    def normalize_date(cls, value: date | None) -> date | None:
        return value


class DataPageFilterOptionRead(StrictSchema):
    value: str
    label: str
    count: int = 0


class DataPageFilterOptionsData(StrictSchema):
    platforms: list[DataPageFilterOptionRead] = Field(default_factory=list)
    owners: list[DataPageFilterOptionRead] = Field(default_factory=list)
    stores: list[DataPageFilterOptionRead] = Field(default_factory=list)


class DailySalesQuery(StrictSchema):
    start_date: date | None = None
    end_date: date | None = None
    platform: Nonblank128 | None = None
    store_id: Nonblank128 | None = None
    owner_ref: Nonblank128 | None = None
    search_field: Literal["sku", "msku", "item_id", "product_name"] = "sku"
    keyword: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] = ""
    batch_values: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=32768),
    ] = ""
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=100, ge=1, le=1000)
    include_table_totals: bool = False
    summary_only: bool = False
    sort_field: (
        Literal[
            "ad_ratio",
            "ad_spend",
            "avg_price",
            "commission",
            "cost_status",
            "first_leg_cost_total",
            "first_leg_unit_cny",
            "gross_margin",
            "order_count",
            "order_profit",
            "period",
            "platform",
            "purchase_cost_total",
            "purchase_unit_cny",
            "refund_amount",
            "return_qty",
            "return_rate_30d",
            "roi",
            "sales_amount",
            "sales_qty",
            "sample_amount",
            "sample_qty",
            "sem_ad_spend",
            "storage_fee_total",
            "storage_unit",
            "total_ad_spend",
            "wfs_fee_total",
            "wfs_fee_unit",
            "wfs_inventory",
            "wfs_low_price_surcharge",
        ]
        | None
    ) = None
    sort_direction: Literal["asc", "desc"] = "asc"
    sort_currency: Literal["USD", "CNY"] = "USD"


class DailySalesTrendPointRead(StrictSchema):
    date: date
    sales_qty: Money


class DailySalesItemRead(StrictSchema):
    id: str
    business_date_la: date
    business_timezone: str
    source_account_ref: str = ""
    store_id: str
    store_name: str | None
    owner_ref: str | None
    item_id: str
    msku: str | None
    local_sku: str | None
    local_name: str | None
    title: str | None
    picture_url: str | None
    platform_code: str | None
    gross_sales_qty: Money = Decimal("0")
    gross_order_count: Money = Decimal("0")
    gross_sales_amount: Money = Decimal("0")
    sample_order_count: Money = Decimal("0")
    sample_qty: Money = Decimal("0")
    cost_quantity: Money = Decimal("0")
    sales_qty: Money
    order_count: Money
    sales_amount: Money
    sales_currency_code: str | None
    sample_amount: Money | None
    sales_amount_excluding_sample: Money | None
    return_qty: Money | None
    refund_amount: Money | None
    refund_loss_amount: Money | None = None
    refund_currency_code: str | None
    return_rate_30d: Ratio | None
    ad_spend_amount: Money | None
    sem_ad_spend_amount: Money | None = Decimal("0")
    total_ad_spend_amount: Money | None = Decimal("0")
    ad_spend_currency_code: str | None
    ad_ratio: Ratio | None
    wfs_available_quantity: Money | None
    wfs_fee_unit_amount: Money | None
    wfs_fee_total_amount: Money | None
    wfs_low_price_surcharge_amount: Money | None = Decimal("0")
    wfs_fee_currency_code: str | None
    wfs_fee_expected_unit_amount: Money | None = None
    wfs_fee_expected_total_amount: Money | None = None
    wfs_fee_actual_total_amount: Money | None = None
    wfs_fee_variance_amount: Money | None = None
    wfs_fee_variance_rate: Ratio | None = None
    wfs_fee_source: str | None = None
    purchase_cost_unit_cny: Money | None
    purchase_cost_total_usd: Money | None
    purchase_cost_estimated_total_usd: Money | None = None
    purchase_cost_actual_total_usd: Money | None = None
    purchase_cost_source: str | None = None
    first_leg_cost_unit_cny: Money | None
    first_leg_cost_total_usd: Money | None
    first_leg_cost_estimated_total_usd: Money | None = None
    first_leg_cost_actual_total_usd: Money | None = None
    first_leg_cost_source: str | None = None
    storage_fee_unit_amount: Money | None
    storage_fee_total_amount: Money | None
    storage_fee_currency_code: str | None
    storage_fee_estimated_total_amount: Money | None = None
    storage_fee_actual_total_amount: Money | None = None
    storage_fee_source: str | None = None
    exchange_rate: Ratio | None = None
    fx_date: date | None = None
    fx_source: str | None = None
    commission_rate: Ratio | None
    commission_fee_amount: Money | None
    commission_fee_currency_code: str | None
    commission_source: str | None = None
    gross_profit_amount: Money | None
    gross_profit_currency_code: str | None
    total_cost_amount: Money | None = None
    average_profit_per_order: Money | None = None
    gross_margin: Ratio | None
    roi: Ratio | None
    cost_status: Literal["complete", "partial", "missing"]
    missing_cost_codes: list[str]
    calculation_warnings: list[str] = Field(default_factory=list)
    sales_7d_trend: list[DailySalesTrendPointRead]
    calc_version: str
    calculated_at: datetime
    system_operation_log: str = ""
    system_highlight: bool = False
    operation_log: str = ""
    operation_log_revision: int = 0
    operation_log_status: str = "draft"


class SalesReportTableTotalsRead(StrictSchema):
    """Full filtered scope, independent of page, order and row selection.

    Money uses the existing table display conversion; ratios are percentages
    except ROI, which remains a ratio. Unknown values are null, never page sums.
    """

    usd: dict[str, Decimal | None] = Field(default_factory=dict)
    cny: dict[str, Decimal | None] = Field(default_factory=dict)
    sample_evidence: Literal["pending", "unknown"] | None = None


class DailySalesSummaryRead(StrictSchema):
    table_totals: SalesReportTableTotalsRead | None = None
    sales_qty: Money = Decimal("0")
    order_count: Money = Decimal("0")
    sales_amount: Money = Decimal("0")
    sales_currency_code: str | None = "USD"
    order_profit_amount: Money | None = Decimal("0")
    order_profit_currency_code: str | None = "USD"
    ad_spend_amount: Money | None = Decimal("0")
    sem_ad_spend_amount: Money | None = Decimal("0")
    total_ad_spend_amount: Money | None = Decimal("0")
    ad_spend_currency_code: str | None = "USD"
    wfs_available_quantity: Money | None = None
    refund_event_qty: Money = Decimal("0")
    refund_event_amount: Money | None = Decimal("0")
    refund_loss_amount: Money | None = Decimal("0")
    refund_event_currency_code: str | None = "USD"


class DailySalesListData(StrictSchema):
    items: list[DailySalesItemRead]
    summary: DailySalesSummaryRead = Field(default_factory=DailySalesSummaryRead)


class DailySalesReadMeta(StrictSchema):
    source: Literal["new_system_postgresql"] = "new_system_postgresql"
    source_objects: list[str]
    latest_calculated_at: datetime | None = None
    page: int
    page_size: int
    total: int
    partial: bool = False
    input_missing: bool = False


class OrderProfitQuery(StrictSchema):
    start_date: date | None = None
    end_date: date | None = None
    platform: Nonblank128 | None = None
    store_id: Nonblank128 | None = None
    owner_ref: Nonblank128 | None = None
    search_field: Literal["sku", "item_id", "product_name"] = "sku"
    keyword: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] = ""
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=100, ge=1, le=1000)
    include_table_totals: bool = False
    summary_only: bool = False
    sort_field: (
        Literal[
            "ad_ratio",
            "ad_spend",
            "avg_price",
            "avg_profit_per_order",
            "commission",
            "cost_status",
            "first_leg_cost_total",
            "first_leg_unit_cny",
            "gross_margin",
            "order_count",
            "order_profit",
            "platform",
            "purchase_cost_total",
            "purchase_unit_cny",
            "refund_amount",
            "return_qty",
            "return_rate_30d",
            "roi",
            "sales_amount",
            "sales_qty",
            "sample_amount",
            "sample_qty",
            "sem_ad_spend",
            "storage_fee_total",
            "storage_unit",
            "total_ad_spend",
            "total_cost",
            "wfs_fee_total",
            "wfs_fee_unit",
            "wfs_inventory",
            "wfs_low_price_surcharge",
        ]
        | None
    ) = None
    sort_direction: Literal["asc", "desc"] = "asc"
    sort_currency: Literal["USD", "CNY"] = "USD"


class OrderProfitItemRead(StrictSchema):
    id: str
    business_date_la: date
    business_timezone: str
    local_sku: str
    item_ids: list[str]
    store_ids: list[str]
    store_names: list[str] = Field(default_factory=list)
    owner_refs: list[str] = Field(default_factory=list)
    mskus: list[str] = Field(default_factory=list)
    product_name: str | None = None
    picture_url: str | None = None
    store_count: int
    item_count: int
    sales_qty: Money
    order_count: Money
    sales_amount: Money
    sales_currency_code: str | None
    sample_qty: Money = Decimal("0")
    sample_amount: Money | None = None
    return_qty: Money = Decimal("0")
    refund_amount: Money | None
    refund_loss_amount: Money | None = Decimal("0")
    return_rate_30d: Ratio | None = None
    ad_spend_amount: Money | None
    sem_ad_spend_amount: Money | None = Decimal("0")
    total_ad_spend_amount: Money | None = Decimal("0")
    ad_ratio: Ratio | None = None
    wfs_available_quantity: Money | None = None
    wfs_fee_unit_amount: Money | None = None
    commission_fee_amount: Money | None
    wfs_fee_total_amount: Money | None
    wfs_low_price_surcharge_amount: Money | None = Decimal("0")
    purchase_cost_unit_cny: Money | None = None
    purchase_cost_total_usd: Money | None
    first_leg_cost_unit_cny: Money | None = None
    first_leg_cost_total_usd: Money | None
    storage_fee_unit_amount: Money | None = None
    storage_fee_total_amount: Money | None
    gross_profit_amount: Money | None
    gross_profit_currency_code: str | None
    total_cost_amount: Money | None = None
    average_profit_per_order: Money | None = None
    gross_margin: Ratio | None
    roi: Ratio | None
    cost_status: Literal["complete", "partial", "missing"]
    missing_cost_codes: list[str]
    calc_version: str
    calculated_at: datetime


class OrderProfitSummaryRead(StrictSchema):
    table_totals: SalesReportTableTotalsRead | None = None
    sales_qty: Money = Decimal("0")
    order_count: Money = Decimal("0")
    sales_amount: Money = Decimal("0")
    sales_currency_code: str | None = "USD"
    return_qty: Money = Decimal("0")
    refund_amount: Money | None = Decimal("0")
    refund_loss_amount: Money | None = Decimal("0")
    refund_currency_code: str | None = "USD"
    order_profit_amount: Money | None = Decimal("0")
    order_profit_currency_code: str | None = "USD"
    ad_spend_amount: Money | None = Decimal("0")
    sem_ad_spend_amount: Money | None = Decimal("0")
    total_ad_spend_amount: Money | None = Decimal("0")
    ad_spend_currency_code: str | None = "USD"
    ad_ratio: Ratio | None = None


class OrderProfitTrendPointRead(StrictSchema):
    date: date
    sales_qty: Money = Decimal("0")
    order_count: Money = Decimal("0")
    sales_amount: Money = Decimal("0")
    sales_currency_code: str | None = "USD"
    return_qty: Money = Decimal("0")
    refund_amount: Money | None = Decimal("0")
    refund_loss_amount: Money | None = Decimal("0")
    refund_currency_code: str | None = "USD"
    order_profit_amount: Money | None = Decimal("0")
    order_profit_currency_code: str | None = "USD"
    profit_margin: Ratio | None = None
    ad_spend_amount: Money | None = Decimal("0")
    sem_ad_spend_amount: Money | None = Decimal("0")
    total_ad_spend_amount: Money | None = Decimal("0")
    ad_spend_currency_code: str | None = "USD"
    ad_ratio: Ratio | None = None


class OrderProfitTrendData(StrictSchema):
    items: list[OrderProfitTrendPointRead]


class OrderProfitListData(StrictSchema):
    items: list[OrderProfitItemRead]
    summary: OrderProfitSummaryRead = Field(default_factory=OrderProfitSummaryRead)


class OrderProfitReadMeta(StrictSchema):
    source: Literal["new_system_postgresql"] = "new_system_postgresql"
    source_objects: list[str]
    latest_calculated_at: datetime | None = None
    page: int
    page_size: int
    total: int
    partial: bool = False
    input_missing: bool = False


class ListingManagementQuery(StrictSchema):
    sort_by: Annotated[str, StringConstraints(max_length=1024)] = ""

    @field_validator("sort_by")
    @classmethod
    def validate_sort_by(cls, value: str) -> str:
        parse_listing_sort(value)
        return value

    store_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32768)] = ""
    owner_ref: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32768)] = ""
    product_type: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32768)] = ""
    status: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32768)] = ""
    archive_status: str | None = Field(
        default=None,
        description="Archive status csv: active,archived",
    )
    tag: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32768)] = ""
    # Tags use JSON string arrays to preserve names containing commas.
    product_tag: Annotated[str, StringConstraints(max_length=32768)] = ""
    custom_tag: Annotated[str, StringConstraints(max_length=32768)] = ""
    lifecycle: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32768)] = ""
    grade: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32768)] = ""
    exact_filters: Annotated[str, StringConstraints(max_length=1000000)] = ""

    @field_validator("exact_filters")
    @classmethod
    def validate_exact_filters(cls, value: str) -> str:
        parse_exact_filters(value)
        return value

    summary_filter: Literal[
        "total",
        "online",
        "offline",
        "listing_exception",
        "buybox",
        "rating",
        "resold",
        "strike",
        "disabled",
    ] = "total"
    search_field: Literal["sku", "msku", "item_id", "title"] = "sku"
    keyword: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] = ""
    batch_values: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=32768),
    ] = ""
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=1000)

    @field_validator("product_tag", "custom_tag")
    @classmethod
    def validate_tag_filter(cls, value: str) -> str:
        if not value:
            return ""
        try:
            labels = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("tag filter must be a JSON array of names") from exc
        if (
            not isinstance(labels, list)
            or len(labels) > 1000
            or any(
                not isinstance(label, str) or not label.strip() or len(label) > 512
                for label in labels
            )
        ):
            raise ValueError("invalid tag filter names")
        return value


class ListingProductTagRead(StrictSchema):
    id: str | None = None
    label: str
    color: str | None = None


class ListingManagementBatchSearchRequest(StrictSchema):
    """Read-only Listing batch search in a JSON request body (1..1000 IDs).

    The existing GET query retains its 32768-character limit. After validating
    every list item, internal conversion reuses the exact existing service and
    SQL filtering without exposing the long values in an HTTP request URL.
    """

    query: ListingManagementQuery = Field(default_factory=ListingManagementQuery)
    batch_values: list[Nonblank128] = Field(min_length=1, max_length=1000)
    columns: list[Nonblank128] = Field(default_factory=list, max_length=100)

    @field_validator("batch_values")
    @classmethod
    def normalize_batch_values(cls, values: list[str]) -> list[str]:
        if any("," in value or "\r" in value or "\n" in value for value in values):
            raise ValueError("batch SKU/MSKU/Item ID cannot contain commas or line breaks")
        return list(dict.fromkeys(values))

    def as_query(self) -> ListingManagementQuery:
        # Each entry and the maximum batch size have already been validated.
        # model_copy intentionally avoids the legacy GET-only 32768-char cap.
        # No user-supplied unvalidated query fields enter this update.
        return self.query.model_copy(update={"batch_values": ",".join(self.batch_values)})


class ListingManagementExactRequest(ListingManagementBatchSearchRequest):
    """Read-only JSON request, including exact filters without batch IDs."""

    batch_values: list[Nonblank128] = Field(default_factory=list, max_length=1000)

    def as_query(self) -> ListingManagementQuery:
        if self.batch_values:
            return super().as_query()
        return self.query


class ListingManagementFacetRequest(ListingManagementExactRequest):
    field: str
    offset: int = Field(default=0, ge=0, le=1_000_000)
    limit: int = Field(default=1000, ge=1, le=1000)

    @field_validator("field")
    @classmethod
    def validate_exact_facet_field(cls, value: str) -> str:
        if value not in FACET_FIELDS:
            raise ValueError("unknown Listing facet field")
        return value


class ListingManagementFacetData(StrictSchema):
    options: list[DataPageFilterOptionRead] = Field(default_factory=list)
    has_more: bool = False


class ListingManagementFacetBatchRequest(ListingManagementExactRequest):
    """Fetch several exact-value facets in one scoped read-only request."""

    fields: dict[str, Annotated[int, Field(ge=0, le=1_000_000)]] = Field(
        min_length=1, max_length=19
    )
    limit: int = Field(default=500, ge=1, le=1000)
    complete: bool = False
    compact_labels: bool = False

    @field_validator("fields")
    @classmethod
    def validate_fields(cls, value: dict[str, int]) -> dict[str, int]:
        if any(field not in FACET_FIELDS for field in value):
            raise ValueError("unknown Listing facet field")
        return value


class ListingManagementFacetBatchData(StrictSchema):
    items: dict[str, ListingManagementFacetData]


class ListingManagementItemRead(StrictSchema):
    ad_enabled: bool | None = None
    ad_status_checked_at: datetime | None = None
    id: str
    source_account_ref: str
    platform_code: str | None
    store_id: str
    store_name: str | None
    item_id: str
    msku: str | None
    local_sku: str | None
    local_name: str | None
    title: str | None
    picture_url: str | None
    item_url: str | None
    owner_ref: str | None
    owner_uid: str | None = None
    owner_name: str | None = None
    product_developer_uid: str | None = None
    product_developer_name: str | None = None
    product_grade: str | None
    tags: list[str]
    product_tags: list[ListingProductTagRead] = Field(default_factory=list)
    product_tags_match_status: str = "pending"
    strike_price_amount: Money | None
    strike_price_currency_code: str | None
    sale_price_amount: Money | None
    sale_price_currency_code: str | None
    listing_status: str | None
    lifecycle_status: str | None
    fulfillment_type: str | None = None
    fulfillment_type_name: str | None = None
    listing_start_at_utc: datetime | None
    listing_start_source_raw: str | None = None
    launch_date_cn: date | None = None
    first_wfs_seen_at_utc: datetime | None = None
    first_wfs_available_date_la: date | None = None
    monitor_checked_at: datetime | None = None
    monitor_source: str | None = None
    monitor_has_strikethrough: bool | None = None
    monitor_strikethrough_source: str | None = None
    monitor_seller_names: list[str] = Field(default_factory=list)
    monitor_seller_offer_count: int | None = None
    monitor_other_sellers_present: bool | None = None
    monitor_image_urls: list[str] = Field(default_factory=list)
    monitor_image_count: int | None = None
    monitor_key_features: list[str] = Field(default_factory=list)
    monitor_review_fetch_status: str | None = None
    category: str | None
    wfs_available_quantity: Money | None
    available_quantity: Money | None
    inbound_quantity: Money | None
    sales_7d: Money
    sales_14d: Money
    sales_30d: Money
    ad_spend_30d_amount: Money | None
    ad_spend_currency_code: str | None
    buybox_status: str | None
    walmart_seller: str | None
    is_hijacked: bool | None
    average_rating: Ratio | None
    review_count: int | None
    brand: str | None
    disabled_reason: str | None
    wfs_fee_amount: Money | None
    wfs_fee_currency_code: str | None
    gtin: str | None
    upc: str | None
    calculated_at: datetime
    is_archived: bool = False
    archive_reason: str | None = None


class ListingManagementSummaryData(StrictSchema):
    total: int = 0
    active_total: int = 0
    archived: int = 0
    online: int = 0
    listing_exception: int = 0
    buybox_exception: int = 0
    rating_warning: int = 0
    resold_warning: int = 0
    strike_price_exception: int = 0


class ListingManagementFilterOptionsData(StrictSchema):
    stores: list[DataPageFilterOptionRead] = Field(default_factory=list)
    owners: list[DataPageFilterOptionRead] = Field(default_factory=list)
    product_types: list[DataPageFilterOptionRead] = Field(default_factory=list)
    tags: list[DataPageFilterOptionRead] = Field(default_factory=list)
    product_tags: list[DataPageFilterOptionRead] = Field(default_factory=list)
    lifecycles: list[DataPageFilterOptionRead] = Field(default_factory=list)
    grades: list[DataPageFilterOptionRead] = Field(default_factory=list)
    archive_statuses: list[DataPageFilterOptionRead] = Field(default_factory=list)


class ListingManagementListData(StrictSchema):
    items: list[ListingManagementItemRead]


class ListingManagementReadMeta(StrictSchema):
    source: Literal["new_system_postgresql"] = "new_system_postgresql"
    source_objects: list[str]
    latest_calculated_at: datetime | None = None
    page: int
    page_size: int
    total: int
    partial: bool = False
    input_missing: bool = False


class ListingTagRead(StrictSchema):
    id: str
    name: str
    color: str
    usage: int = 0
    sort_order: int = 0
    is_active: bool = True


class ListingTagListData(StrictSchema):
    items: list[ListingTagRead] = Field(default_factory=list)


class ListingTagCreateRequest(StrictSchema):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16)]
    color: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
    sort_order: int = 0


class ListingTagUpdateRequest(StrictSchema):
    name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16)] | None
    ) = None
    color: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)] | None
    ) = None
    sort_order: int | None = None
    is_active: bool | None = None


class ListingTagBatchSetRequest(StrictSchema):
    listing_ids: list[Nonblank128] = Field(min_length=1, max_length=1000)
    tag_ids: list[Nonblank128] = Field(default_factory=list, max_length=1000)
    tag_values: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16)]
    ] = Field(default_factory=list, max_length=1000)
    mode: Literal["replace", "append", "remove"] = "append"


class ListingTagBatchSetData(StrictSchema):
    updated_listings: int = 0
    tag_count: int = 0
    mode: Literal["replace", "append", "remove"]


class ListingGptAnalysisLinkRead(StrictSchema):
    listing_id: str
    keyword_analysis_url: str = ""
    ad_analysis_url: str = ""
    updated_by: str | None = None
    updated_at: datetime | None = None


class ListingGptAnalysisLinkUpdateRequest(StrictSchema):
    keyword_analysis_url: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=2048),
    ] = ""
    ad_analysis_url: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=2048),
    ] = ""


# Only operational stages are manually editable. Workflow stages require their own approvals.
ManualLifecycleStage = Literal[
    "测品期",
    "打品期",
    "启动期",
    "上升期",
    "稳定期",
    "下滑期",
    "滞销期",
    "断货期",
    "修复期",
]


class ListingLifecycleBatchSetRequest(StrictSchema):
    listing_ids: list[UUID] = Field(min_length=1, max_length=200)
    stage: ManualLifecycleStage
    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)
    ] = "人工调整"


class ListingLifecycleBatchSetData(StrictSchema):
    updated_listings: int
    unchanged_listings: int
    stage: ManualLifecycleStage


class ListingArchiveActionData(StrictSchema):
    listing_id: str
    is_archived: bool
    archive_reason: str | None = None
    archived_at: datetime | None = None
    archived_by: str | None = None
    restored_at: datetime | None = None
    restored_by: str | None = None


class ListingArchiveRequest(StrictSchema):
    reason: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=2, max_length=200),
    ]
