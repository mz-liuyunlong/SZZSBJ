"""Packing approval contract; unknown source measurements remain null."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class PackingFilter(Strict):
    returned_only: bool = False
    store_id: list[str] = Field(default_factory=list, max_length=50)
    overdue: Literal["all", "overdue", "not_overdue"] = "all"
    arrival: Literal["all", "full", "partial", "none", "unknown"] = "all"
    split_arrival: Literal["all", "yes", "no", "unknown"] = "all"
    keyword: str = Field(default="", max_length=1800)
    created_from: date | None = None
    created_to: date | None = None

    @model_validator(mode="after")
    def dates(self):
        if self.created_from and self.created_to and self.created_from > self.created_to:
            raise ValueError("invalid date range")
        return self


class PackingQuery(PackingFilter):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)
    sort: Literal["created_desc", "created_asc"] = "created_desc"


class QuantitySuggestion(Strict):
    rule: Literal["single", "plan_ratio", "manual"]
    plan_weights: dict[str, float] = Field(default_factory=dict)
    box_pcs: int | None = None
    tail_quantity: int | None = None
    notes: list[str] = Field(default_factory=list)
    source_refs: list[str] = Field(default_factory=list)


class SplitLine(Strict):
    """One target of a split packing draft: approval creates one packing order per line."""

    store_id: str
    store_name: str | None = None
    item_id: str
    gtin: str | None = None
    msku: str | None = None
    listing_version: str
    qty: int = Field(strict=True, ge=1, le=1000000)


class Candidate(Strict):
    review_reason: str | None = None
    check_listing: bool = False
    id: UUID
    candidate_version: str
    source_account_ref: str
    warehouse_id: str
    warehouse_name: str | None = None
    publication_id: UUID
    board_id: UUID
    inbound_order_sn: str
    sku: str
    product_name: str | None
    store_id: str | None
    store_name: str | None
    item_id: str | None
    gtin: str | None
    msku: str | None
    purchase_order_sns: list[str]
    draft_nos: list[str] = Field(default_factory=list)
    arrival_purchased: int | None
    arrival_received: int | None = None
    arrival_pending: int | None = None
    arrival_status: Literal["full", "partial", "none", "unknown"] = "unknown"
    arrival_source_refs: list[str] = Field(default_factory=list)
    split_arrival: bool | None = None
    arrival_batch_count: int | None = None
    arrival_batch_index: int | None = None
    quantity_suggestion: QuantitySuggestion | None = None
    customs_default: bool = False
    customs_default_src: Literal[
        "default", "product_remark", "purchase_remark", "purchase_order"
    ] = "default"
    customs_proof: dict | None = None
    waiting_days: int | None = None
    history_complete: bool = False
    origin: Literal["automatic", "manual"] = "automatic"
    manual_reason: str | None = None
    source_store_id: str | None = None
    manual_customs: Literal["default", "declare", "skip"] | None = None
    manual_rwh: str | None = None
    candidate_created_on: date | None
    overdue: bool | None
    stock_balance: int | None
    available_quantity: int | None
    default_quantity: int | None
    can_approve: bool
    blocked_reasons: list[str]
    split_lines: list[SplitLine] = Field(default_factory=list)
    source_observed_at: datetime
    edit_draft_pending: bool = False
    edit_draft_stale: bool = False


class CandidateList(Strict):
    items: list[Candidate]
    total: int


class PackingSummary(Strict):
    pending: int
    overdue: int
    blocked: int
    approved: int
    rejected: int


class PackingCommand(Strict):
    source_account_ref: str = Field(min_length=1, max_length=128)
    warehouse_id: Literal["16168"] = "16168"
    candidate_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: UUID


class ApproveCommand(PackingCommand):
    qty: int = Field(strict=True, ge=1, le=1000000)
    customs: Literal["default", "declare", "skip"] = "default"
    rwh: str | None = Field(default=None, max_length=128)
    target_store_id: str | None = Field(default=None, min_length=1, max_length=64)
    target_item_id: str | None = Field(default=None, min_length=1, max_length=64)
    listing_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    edit_reason: str | None = Field(default=None, min_length=2, max_length=500)
    # 旧页面还会带这两个字段：照常接收但不再使用（审批不要口令，身份取登录账号）
    operator_name: str | None = Field(default=None, max_length=40)
    passcode: str | None = Field(default=None, max_length=128)


class RejectCommand(PackingCommand):
    note: str = Field(min_length=1, max_length=500)
    operator_name: str | None = Field(default=None, max_length=40)
    passcode: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def reason(self):
        self.note = self.note.strip()
        if not self.note:
            raise ValueError("reason required")
        return self


class OrderRead(Strict):
    id: UUID
    candidate_id: UUID
    pk: str | None
    status: Literal["approved", "rejected", "voided"]
    qty: int | None
    version: int
    is_test: bool
    customs_value: bool | None
    customs_src: str
    rwh: str | None
    actor_uid: str
    note: str | None
    created_at: datetime
    snapshot: Candidate
    source_snapshot: Candidate | None = None
    voided_at: datetime | None = None
    void_note: str | None = None
    split_pks: list[str] = Field(default_factory=list)


class OrderList(Strict):
    items: list[OrderRead]
    total: int


class PackingOption(Strict):
    value: str
    label: str


class PackingOptions(Strict):
    stores: list[PackingOption]
    manual_enabled: bool = False


class EventRead(Strict):
    id: UUID
    event_kind: str
    actor_uid: str
    order_version: int
    occurred_at: datetime
    note: str | None


class EventList(Strict):
    items: list[EventRead]


class ListingChoice(Strict):
    store_id: str
    store_name: str | None
    item_id: str
    gtin: str | None
    msku: str | None
    listing_version: str
    cross_store: bool
    # Listing found through the attributed ItemID whose own local SKU is set and differs
    # from the row SKU (rule v2, 2026-10-31): offered, but flagged for the approver.
    local_sku: str | None = None
    sku_mismatch: bool = False


class ListingHit(Strict):
    """ItemID search hit from Listing 管理; unusable hits are returned with reasons."""

    store_id: str
    store_name: str | None
    item_id: str
    gtin: str | None
    msku: str | None
    local_sku: str | None
    listing_version: str
    cross_store: bool
    # Only "already converted to WFS" (fulfillment_type == "1"); whether the hit may be
    # packed is ``usable`` / ``blocked_reasons`` (WFS Eligible is packable, Rocky 2026-12-14).
    wfs_converted: bool
    usable: bool
    blocked_reasons: list[str]


class ListingSearch(Strict):
    items: list[ListingHit]


class EditLine(Strict):
    target_store_id: str = Field(min_length=1, max_length=64)
    target_item_id: str = Field(min_length=1, max_length=64)
    listing_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    qty: int = Field(strict=True, ge=1, le=1000000)


class EditOptions(Strict):
    candidate: Candidate
    listings: list[ListingChoice]
    cross_store_proof_available: bool = False


class EditDraftCommand(Strict):
    """Modify form. ``lines`` (1-10) splits the candidate into several target Listings;
    the legacy single-target fields are still accepted when ``lines`` is absent."""

    source_account_ref: str = Field(min_length=1, max_length=128)
    warehouse_id: Literal["16168"] = "16168"
    candidate_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    lines: list[EditLine] | None = Field(default=None, min_length=1, max_length=10)
    target_store_id: str | None = Field(default=None, min_length=1, max_length=64)
    target_item_id: str | None = Field(default=None, min_length=1, max_length=64)
    listing_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    qty: int | None = Field(default=None, strict=True, ge=1, le=1000000)
    customs: Literal["default", "declare", "skip"] = "default"
    edit_reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def normalize(self):
        if self.edit_reason is not None:
            self.edit_reason = self.edit_reason.strip() or None
        if self.lines is None:
            if not (self.target_store_id and self.target_item_id and self.listing_version):
                raise ValueError("lines or a single target are required")
            if self.qty is None:
                raise ValueError("qty required")
            self.lines = [
                EditLine(
                    target_store_id=self.target_store_id,
                    target_item_id=self.target_item_id,
                    listing_version=self.listing_version,
                    qty=self.qty,
                )
            ]
        return self

    @property
    def total_qty(self) -> int:
        return sum(line.qty for line in self.lines or [])


class EditDraftSaved(Strict):
    candidate_id: UUID
    edit_draft_pending: bool = True
    snapshot: Candidate


class ManualCommand(Strict):
    source_account_ref: str = Field(min_length=1, max_length=128)
    warehouse_id: Literal["16168"] = "16168"
    board_id: UUID
    source_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    target_store_id: str = Field(min_length=1, max_length=64)
    target_item_id: str = Field(min_length=1, max_length=64)
    listing_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    qty: int = Field(strict=True, ge=1, le=1000000)
    customs: Literal["default", "declare", "skip"] = "default"
    rwh: str | None = Field(default=None, max_length=128)
    reason: str = Field(min_length=2, max_length=500)
    idempotency_key: UUID

    @model_validator(mode="after")
    def reason_not_blank(self):
        self.reason = self.reason.strip()
        if len(self.reason) < 2:
            raise ValueError("reason required")
        return self


class ManualSubmitted(Strict):
    id: UUID
    status: Literal["pending"] = "pending"


class ReviewCommand(Strict):
    version: int = Field(strict=True, ge=1)
    idempotency_key: UUID
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class ReapproveCommand(ReviewCommand):
    store_id: str = Field(min_length=1, max_length=64)
    item_id: str = Field(min_length=1, max_length=64)
    listing_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    qty: int = Field(strict=True, ge=1, le=1000000)
