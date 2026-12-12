"""Fail-closed Listing grade publisher for scheduled or explicit runs.

Official ratings consume only the existing Daily Sales MART. Recheck actual
amounts, costs, currency and day coverage before publishing; never fabricate
missing days or claim independent upstream closure.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.data_pages.models import DailySalesItemDayMart

PROOF_KEY = "listing_grade_finance_ads_closure_v1"
PROOF_ORIGIN = "trusted_finance_ads_reconciliation"


@dataclass(frozen=True)
class GradePublishOutcome:
    examined: int
    published: int
    blocked: int
    already_published: int


def _all_stores_day_ad_spend_positive(value: Decimal | None) -> bool:
    """The total across all Walmart stores must not be zero for a whole LA day."""
    return value is not None and value > Decimal("0")


def _all_stores_day_ad_spend_totals(session: Session, start, cutoff) -> dict:
    """All accounts and stores, same LA day; standard plus SEM spend."""
    return {
        day: spend
        for day, spend in session.execute(
            select(
                DailySalesItemDayMart.business_date_la,
                func.sum(
                    func.coalesce(DailySalesItemDayMart.ad_spend_amount, 0)
                    + func.coalesce(DailySalesItemDayMart.sem_ad_spend_amount, 0)
                ),
            )
            .where(
                DailySalesItemDayMart.business_date_la.between(start, cutoff),
            )
            .group_by(DailySalesItemDayMart.business_date_la)
        ).all()
    }


def _day_is_attested(row: DailySalesItemDayMart) -> bool:
    """Historical marker reader only; not a prerequisite for Daily Sales rating."""
    lineage = row.source_lineage_json
    if not isinstance(lineage, dict):
        return False
    proof = lineage.get(PROOF_KEY)
    if not isinstance(proof, dict):
        return False
    token = proof.get("evidence_sha256")
    return bool(
        proof.get("origin") == PROOF_ORIGIN
        and proof.get("financial_complete") is True
        and proof.get("advertising_complete") is True
        and proof.get("zero_sales_coverage_confirmed") is True
        and isinstance(token, str)
        and len(token) == 64
        and all(c in "0123456789abcdef" for c in token)
        and row.sales_currency_code == "USD"
        and row.gross_profit_currency_code == "USD"
        and row.ad_spend_currency_code == "USD"
        and row.ad_spend_amount is not None
        and row.sem_ad_spend_amount is not None
        and row.cost_status == "complete"
        and not row.missing_cost_codes_json
        and row.gross_profit_amount is not None
    )


def daily_sales_digest(rows, *, invalid_dates, all_stores_ad_totals):
    """Audit hash of actual valid inputs; it is not a provider closure marker."""
    evidence = [
        {
            "row_id": str(getattr(row, "id", "")),
            "day": row.business_date_la.isoformat(),
            "source_account_ref": getattr(row, "source_account_ref", None),
            "store_id": getattr(row, "store_id", None),
            "item_id": getattr(row, "item_id", None),
            "msku": getattr(row, "msku", None),
            "sales": str(row.sales_amount),
            "profit": str(row.gross_profit_amount),
            "sp": str(row.ad_spend_amount),
            "sem": str(row.sem_ad_spend_amount),
            "all_stores_ad": str(all_stores_ad_totals[row.business_date_la]),
            "cost_status": row.cost_status,
            "calculated_at": str(getattr(row, "calculated_at", "")),
            "updated_at": str(getattr(row, "updated_at", "")),
        }
        for row in sorted(rows, key=lambda value: value.business_date_la)
        if row.business_date_la not in invalid_dates
    ]
    payload = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


class ListingGradePublicationService:
    """Compatibility contract for retired direct-publication callers."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def publish_run(self, *, run_id: UUID, automatic: bool = False) -> GradePublishOutcome:
        raise RuntimeError("LISTING_LEGACY_PUBLICATION_RETIRED")
