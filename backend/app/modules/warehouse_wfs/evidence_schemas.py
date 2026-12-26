"""Read-only evidence contracts; never imply a fee is ready for profit publication."""

import json
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field, JsonValue, field_validator, model_validator


class EvidencePage(BaseModel):
    page: int = Field(default=1, ge=1, le=100000)
    page_size: int = Field(default=50, ge=1, le=200)


class EvidenceQuery(EvidencePage):
    store_id: str | None = Field(default=None, max_length=128)
    keyword: str | None = Field(default=None, max_length=255)
    settlement_start: date | None = None
    settlement_end: date | None = None

    @field_validator("store_id", "keyword", mode="before")
    @classmethod
    def clean_text(cls, value: object) -> object:
        return value.strip() or None if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_dates(self) -> "EvidenceQuery":
        if self.settlement_start and self.settlement_end:
            if self.settlement_start > self.settlement_end:
                raise ValueError("settlement date range is reversed")
        return self


class FeeEvidenceQuery(EvidenceQuery):
    sale_start: date | None = None
    sale_end: date | None = None

    @model_validator(mode="after")
    def validate_sale_dates(self) -> "FeeEvidenceQuery":
        if self.sale_start and self.sale_end and self.sale_start > self.sale_end:
            raise ValueError("sale date range is reversed")
        if (self.sale_start or self.sale_end) and not (self.store_id or self.keyword):
            raise ValueError("sale date filter requires store or exact keyword")
        return self


class EvidenceMeta(BaseModel):
    page: int
    page_size: int
    total: int


class FeeSnapshot(BaseModel):
    id: UUID
    source_account_ref: str
    store_id: str
    item_id: str
    msku: str
    platform_order_no: str | None
    sales_num: Decimal | None
    actual_fee_amount: Decimal
    currency_code: str
    settlement_date: date | None
    business_date_la: date
    source_observed_at: datetime | None
    collection_id: UUID | None
    collection_status: str | None
    wfs_scope_status: str | None
    source_raw_request_ref_id: UUID | None


class FeeEvidenceRow(FeeSnapshot):
    local_sku: str | None
    store_name: str | None
    snapshot_count: int
    version_count: int
    sale_date: date | None
    matched_order_quantity: Decimal | None
    stored_expected_unit: Decimal | None
    stored_expected_total: Decimal | None
    candidate_fee_difference: Decimal | None
    actual_unit: Decimal | None
    match_status: str


class FeeEvidenceData(BaseModel):
    items: list[FeeEvidenceRow]


class FeeSnapshotsData(BaseModel):
    items: list[FeeSnapshot]


class RawEvidenceRow(BaseModel):
    id: UUID
    run_id: UUID
    source_account_ref: str
    store_id: str | None
    start_date: str | None
    end_date: str | None
    page_no: str | None
    received_at: datetime
    is_success: bool
    response_count: int | None
    http_status: int | None
    provider_code: str | None
    storage_mode: str
    payload_available: bool


class RawEvidenceData(BaseModel):
    items: list[RawEvidenceRow]


def _encode_exact(item: object) -> str:
    if isinstance(item, Decimal):
        return str(item)
    if isinstance(item, list):
        return "[" + ",".join(_encode_exact(child) for child in item) + "]"
    if isinstance(item, dict):
        return (
            "{"
            + ",".join(
                json.dumps(key, ensure_ascii=False) + ":" + _encode_exact(child)
                for key, child in item.items()
            )
            + "}"
        )
    return json.dumps(item, ensure_ascii=False, separators=(",", ":"))


class RequestTransaction(BaseModel):
    raw_json: str
    fields: dict[str, str | None]


def request_transactions(payload_text: str | None) -> list[RequestTransaction]:
    if not payload_text:
        return []
    payload = json.loads(payload_text, parse_float=Decimal)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return []
    rows = data.get("dataList")
    if not isinstance(rows, list):
        rows = data.get("list")
    if not isinstance(rows, list):
        return []
    return [
        RequestTransaction(raw_json=_encode_exact(row), fields=flatten_raw_transaction(row))
        for row in rows
    ]


class RawEvidenceDetail(RawEvidenceRow):
    payload: JsonValue | None
    payload_text: str | None = None
    transactions: list[RequestTransaction] = Field(default_factory=list)


class RawTransactionRow(BaseModel):
    request_id: UUID
    run_id: UUID
    source_account_ref: str
    request_store_id: str | None
    request_page_no: str | None
    received_at: datetime
    is_success: bool
    ordinal: int
    raw_json: str
    fields: dict[str, str | None]


class RawTransactionData(BaseModel):
    items: list[RawTransactionRow]


def flatten_raw_transaction(value: object) -> dict[str, str | None]:
    """Use JSON Pointer paths. Preserve exact numeric text and nested array contents."""
    fields: dict[str, str | None] = {}

    def visit(item: object, path: str) -> None:
        if isinstance(item, dict) and item:
            for key, child in item.items():
                visit(child, path + "/" + str(key).replace("~", "~0").replace("/", "~1"))
        else:
            fields[path or "/"] = (
                item if isinstance(item, str) or item is None else _encode_exact(item)
            )

    visit(value, "")
    return fields
