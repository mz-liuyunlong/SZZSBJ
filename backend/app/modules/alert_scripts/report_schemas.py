from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

type Period = Literal["day", "week", "month"]


class ReportQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: Period
    start_date_la: date
    end_date_la: date
    store_id: str | None = Field(None, min_length=1, max_length=128)
    owner_ref: str | None = Field(None, min_length=1, max_length=255)

    @field_validator("start_date_la", "end_date_la", mode="before")
    @classmethod
    def iso_date(cls, value):
        if type(value) is date:
            return value
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError("Expected YYYY-MM-DD")
        return value

    @field_validator("store_id", "owner_ref")
    @classmethod
    def exact_filter(cls, value):
        if value is not None and (value != value.strip() or "\x00" in value):
            raise ValueError("Invalid filter")
        return value

    @model_validator(mode="after")
    def check_window(self):
        start, end = self.start_date_la, self.end_date_la
        if self.period == "day":
            valid = start == end
        elif self.period == "week":
            valid = start.weekday() == 5 and (end - start).days == 6
        else:
            valid = start.day == 1 and end == start.replace(
                day=monthrange(start.year, start.month)[1]
            )
        if not valid or start.toordinal() <= (7 if self.period == "week" else 1):
            raise ValueError("Expected one complete LA period with a prior period")
        return self

    def previous(self) -> tuple[date, date]:
        last = self.start_date_la - timedelta(days=1)
        if self.period == "month":
            return last.replace(day=1), last
        return last - (self.end_date_la - self.start_date_la), last


class TotalsRead(BaseModel):
    rows: int
    sales: Decimal | None
    order_profit: Decimal | None
    margin_pct: Decimal | None
    ads: Decimal | None
    sem: Decimal | None
    ads_including_sem: Decimal | None
    missing: dict[str, int]
    warnings: list[str]


class Rank(BaseModel):
    rank: int
    key: str | None
    totals: TotalsRead


class Point(BaseModel):
    date_la: date
    totals: TotalsRead


class Change(BaseModel):
    sales: Decimal | None
    order_profit: Decimal | None
    ads_including_sem: Decimal | None


class Currency(BaseModel):
    currency_code: Literal["USD"]
    current: TotalsRead | None
    previous: TotalsRead | None
    change_pct: Change
    trend: list[Point]
    stores: list[Rank]
    owners: list[Rank]


class Store(BaseModel):
    store_id: str
    store_name: str | None


class Options(BaseModel):
    stores: list[Store]
    owners: list[str]


class ReportData(BaseModel):
    period: Period
    start_date_la: date
    end_date_la: date
    previous_start_date_la: date
    previous_end_date_la: date
    can_view_all: bool
    can_view_profit: bool
    can_view_margin: bool
    options: Options
    warnings: list[str]
    currencies: list[Currency] = Field(max_length=1)
