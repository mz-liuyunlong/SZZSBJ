"""Local single-account contract. Do not infer a real store ID from a browser label."""

import os
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

KEY = "walmartAdsBilling"
HANDLER = "walmart.ads_billing.v1"
REF = "pilot:CN2501"
PATH = "/api/ads/billing/device/claim"
STORE = "CN2501"
ADVERTISER = "497124"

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


_BASE = {
    "CN2501": "497124",
    "CN2601": "571910",
    "CN2602": "574861",
    "CN2603": "583087",
    "HK2612": "583324",
    "HK2613": "584494",
    "HK2614": "585251",
    "HK2615": "585910",
}


class Advertisers(Mapping[str, str]):
    def _values(self):
        from app.integrations.walmart.cohort import SNAPSHOT, read_snapshot

        path = os.environ.get(SNAPSHOT)
        if not path:
            return _BASE
        snapshot = read_snapshot(path)
        extra = snapshot.get("advertisers", {})
        values = {**_BASE, **extra}
        if (
            not extra.keys() <= set(snapshot["active"])
            or not _BASE.items() <= values.items()
            or len(set(values.values())) != len(values)
            or not all(isinstance(v, str) and v.isascii() and v.isdigit() for v in values.values())
        ):
            raise ValueError("WALMART_ADVERTISER_INVALID")
        return values

    def __iter__(self):
        return iter(self._values())

    def __getitem__(self, key):
        return self._values()[key]

    def __len__(self):
        return len(self._values())


ADVERTISERS = Advertisers()


class StoreBatch(Strict):
    store_code: str
    advertiser_id: Identifier
    currency_code: Literal["USD"]
    captured_at: AwareDatetime
    invoices: list[Invoice] = Field(min_length=1, max_length=500)


class Batch(Strict):
    source: Literal["live", "windows_export"] = "live"
    advertiser_id: Literal["497124"]
    store_code: Literal["CN2501"]
    currency_code: Literal["USD"]
    captured_at: AwareDatetime
    start: date
    end: date
    # Independent subwindow reads detect a truncated full response even when total=0.
    verified_ids: list[Identifier] = Field(min_length=1, max_length=500)
    invoices: list[Invoice] = Field(min_length=1, max_length=500)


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
