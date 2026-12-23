"""Management contracts for the scoped notification pilot."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

STATUS = Literal["queued", "retry", "sent", "failed", "unknown", "blocked", "skipped"]


class PilotRead(BaseModel):
    configured: bool
    rule_id: UUID | None = None
    rule_version: int | None = None
    activated_at: datetime | None = None


class ActivatePilot(BaseModel):
    rule_id: UUID
    expected_version: int = Field(ge=1)


class TestDelivery(BaseModel):
    request_id: UUID


class DeliveryRead(BaseModel):
    id: UUID
    source_run_id: UUID | None
    rule_id: UUID | None
    rule_version: int | None
    status: STATUS
    attempts: int
    reason: str | None
    provider_message_id: str | None
    created_at: datetime
