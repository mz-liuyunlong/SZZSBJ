"""结算利润 SP-2：店铺级审核、指定商品 / 备注调整的请求与返回（方案 v0.8 §5，导师回复 44）。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LastAction(BaseModel):
    stage: str
    decision: str
    actor_id: str
    acted_at: datetime
    comment: str | None


class StoreItemRow(BaseModel):
    id: UUID
    store_id: str
    store_name: str | None
    bill_month: date
    period_key: str | None
    source_kind: str
    source_ref: str
    line_key: str
    transaction_type: str | None
    amount_usd: str
    allocation_method: str | None
    allocation: dict[str, str]
    assign_status: str  # assigned / pending（待指定）/ not_applicable
    review_status: str  # pending / auto / first_passed / final_passed / rejected
    needs_review: bool
    reasons: list[str]
    notes: list[str]
    version: int
    last_action: LastAction | None
    active_adjustment_id: UUID | None  # 这一行生效中的调整（指定商品 / 改按销售额分）


class StoreItemsData(BaseModel):
    items: list[StoreItemRow]
    total: int
    page: int
    page_size: int


class ReviewTargetRef(BaseModel):
    """审核的一行：带上列表里看到的版本，后端逐行比对（终审 P1：防止审到已变的数据）。"""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    expected_version: int = Field(ge=1)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ReviewTargetRef] = Field(min_length=1, max_length=500)
    stage: Literal["first", "final"]
    decision: Literal["pass", "reject", "revert"]
    comment: str | None = Field(default=None, max_length=1000)
    confirm_token: str | None = Field(default=None, max_length=64)

    @field_validator("items")
    @classmethod
    def _no_duplicate_ids(cls, value: list[ReviewTargetRef]) -> list[ReviewTargetRef]:
        if len({ref.id for ref in value}) != len(value):
            raise ValueError("同一行不能在一次审核里出现两次")
        return value

    @property
    def ids(self) -> list[UUID]:
        return [ref.id for ref in self.items]


class ReviewItemResult(BaseModel):
    id: UUID
    ok: bool
    review_status: str
    version: int
    error_code: str | None = None
    message: str | None = None


class ReviewResultData(BaseModel):
    items: list[ReviewItemResult]
    succeeded: int
    failed: int


class AdjustmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store_item_id: UUID
    kind: Literal["assign_item", "note"]
    target_item_id: str | None = Field(default=None, pattern=r"^[0-9A-Za-z-]{1,64}$")
    # note 调整的动作标记：sales_weight = 评价加速器缺售价「改按销售额分」；普通备注不填
    action: Literal["sales_weight"] | None = None
    note: str | None = Field(default=None, max_length=1000)
    reason: str = Field(min_length=1, max_length=1000)
    expected_version: int = Field(ge=1)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reason is blank")
        return value.strip()


class AdjustmentRevoke(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=1000)
    expected_version: int = Field(ge=1)


class AdjustmentRow(BaseModel):
    id: UUID
    store_id: str
    bill_month: date
    period_key: str | None
    line_key: str
    kind: str
    target_item_id: str | None
    action: str | None  # sales_weight = 改按销售额分
    note: str | None
    reason: str
    status: str  # active / revoked
    review_status: str  # pending_first / first_passed / final_passed / rejected / revoked
    version: int
    actor_id: str
    created_at: datetime
    revoked_by: str | None
    revoked_at: datetime | None
    revoke_reason: str | None
    last_action: LastAction | None


class AdjustmentsData(BaseModel):
    items: list[AdjustmentRow]


class AdjustmentResult(BaseModel):
    adjustment: AdjustmentRow
    store_item_version: int | None  # 重算后这一行店铺级项目的新版本（行不在了为空）
    recalc_status: str
    replayed: bool = False
