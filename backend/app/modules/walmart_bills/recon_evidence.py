"""账期截止日差异过大时，仅接受完整明细能证明的同一账期。"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.modules.walmart_bills.models import WalmartBillPeriod


@dataclass(slots=True)
class DetailEvidence:
    valid: bool = True
    count: int = 0
    first: date | None = None
    last: date | None = None
    net: Decimal = Decimal(0)
    releases: Decimal = Decimal(0)
    currency: str | None = None

    def collect(self, rows: list[dict[str, Any]], currency: str | None) -> None:
        self.currency = currency
        for item in rows:
            kind = item["Transaction Type"]
            if kind == "PaymentSummary":
                continue
            try:
                value = Decimal(str(item.get("Amount")).replace(",", ""))
                posted = datetime.strptime(
                    item["Transaction Posted Timestamp"].split()[0], "%m/%d/%Y"
                ).date()
            except (InvalidOperation, ValueError, KeyError, IndexError, AttributeError):
                self.valid = False
                return
            if not value.is_finite() or item.get("Currency") not in (None, "", currency):
                self.valid = False
                return
            if kind == "Release Reserve":
                if value <= 0 or any(
                    item.get(k) for k in ("Customer Order #", "Purchase Order #", "Partner GTIN")
                ):
                    self.valid = False
                self.releases += value
                continue
            self.count += 1
            self.net += value
            self.first = min(self.first or posted, posted)
            self.last = max(self.last or posted, posted)

    def matches(self, row: WalmartBillPeriod, total: Decimal) -> bool:
        return bool(
            self.valid
            and self.currency
            and self.currency == row.currency_code
            and self.count == row.line_count > 0
            and self.first == row.first_posted_date
            and self.last == row.last_posted_date
            and self.net == row.amount_sum == row.payable_amount
            and self.net + self.releases == total
        )
