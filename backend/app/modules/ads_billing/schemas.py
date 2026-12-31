"""Local single-account contract. Do not infer a real store ID from a browser label."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .billing_config import ADVERTISER, STORE
from .billing_config import ADVERTISERS as ADVERTISERS
from .billing_config import REF as REF

KEY = "walmartAdsBilling"
HANDLER = "walmart.ads_billing.v1"
PATH = "/api/ads/billing/device/claim"

Money = Annotated[Decimal, Field(max_digits=18, decimal_places=4, ge=0)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Line(Strict):
    campaign_id: Identifier
    campaign_name: str = Field(max_length=512)
    source_system: str = Field(pattern="^[a-zA-Z0-9_]{1,24}$")
    source_system_id: Identifier
    charge: Money
    ad_spend: Money


class Header(Strict):
    invoice_id: Identifier
    transaction_date: date
    period_start: date
    period_end: date
    amount: Money
    total_delivery_amount: Money
    net_billable_amount: Money
    credit_amount: Money
    tax_amount: Money
    payment_method: Literal["CREDIT_CARD_PANGAEA", "SELLER_CENTER_DEDUCTION"]
    payment_status: Literal["PAID", "PENDING", "FAILED"]
    bill_type: Literal["1000"]


class Invoice(Header):
    lines: list[Line] = Field(min_length=1, max_length=5000)


class StoreBatch(Strict):
    store_code: str
    advertiser_id: Identifier
    currency_code: Literal["USD"]
    captured_at: AwareDatetime
    invoices: list[Invoice] = Field(min_length=1, max_length=500)


class Batch(Strict):
    source: Literal["live", "windows_export"] = "live"
    advertiser_id: Identifier
    store_code: str
    currency_code: Literal["USD"]
    captured_at: AwareDatetime
    start: date
    end: date
    # Independent subwindow reads detect a truncated full response even when total=0.
    verified_ids: list[Identifier] = Field(min_length=1, max_length=500)
    invoices: list[Invoice] = Field(min_length=1, max_length=500)

    @field_validator("advertiser_id")
    @classmethod
    def assigned_account(cls, value: str) -> str:
        if value != ADVERTISER:
            raise ValueError("Unexpected pilot advertiser")
        return value

    @field_validator("store_code")
    @classmethod
    def assigned_store(cls, value: str) -> str:
        if value != STORE:
            raise ValueError("Unexpected pilot store")
        return value


class Receipt(Strict):
    run_id: UUID
    stage: str
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    lines: int = 0
    total: Decimal = Decimal(0)


class Claim(Strict):
    run_id: UUID
    start: date
    end: date
    store_code: str = STORE
    advertiser_id: str = ADVERTISER
    lease: str


class Store(Strict):
    store_id: str
    store_name: str
    store_code: str
    advertiser_id: str


class Summary(Header):
    id: UUID
    captured_at: datetime
    store_id: str


class Listing(Strict):
    is_preview: bool = False
    last_success: datetime | None
    stores: list[Store]
    currency_code: str = "USD"
    invoices: list[Summary]
