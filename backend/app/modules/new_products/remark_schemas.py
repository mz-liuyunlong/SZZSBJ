"""Versioned, independent note contract for the performance list."""

from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints, field_validator

from .schemas import Identity, Strict


class PerformanceRemarkWrite(Identity):
    remark: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
    expected_version: int = Field(ge=0, le=2147483646)

    @field_validator("remark")
    @classmethod
    def valid_text(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("remark contains invalid character")
        return value


class PerformanceRemarkRead(Strict):
    remark: str = ""
    version: int = 0
    updated_at: datetime | None = None
