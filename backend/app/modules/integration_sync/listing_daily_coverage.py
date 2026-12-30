"""Positive, dated Daily Sales coverage; use only committed source/MART receipts.

An absent row is not zero until the relevant source scope has been captured
and its Daily Sales MART refresh succeeded. The existing sync event journal
provides the durable evidence; this module does not change provider requests.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

COVERAGE_EVENT = "LISTING_DAILY_COVERAGE_V1"
SALES = "saleStatPageList"
ADS = "walmartAdItemSpList"
REFUNDS = "walmartReturnOrderList"
AD_LANES = (ADS, "walmartAdItemSbList", "walmartAdItemSvList")
LANES = (SALES, *AD_LANES, REFUNDS)
REFUND_PENDING = "SYNC_REFUND_MART_PENDING"
REFUND_VALIDATED = "SYNC_REFUND_MART_VALIDATED"


def _zero_count(summary, name: str) -> bool:
    value = getattr(summary, name, None)
    return type(value) is int and value == 0


def _scope(values) -> list[str]:
    if not isinstance(values, (tuple, list)):
        return []
    if any(not isinstance(v, str) or not v.strip() or v != v.strip() for v in values):
        return []
    return sorted(set(values))


def start_receipt(day: date) -> dict:
    return {"business_date": day.isoformat(), "phase": "started"}


def completed_receipt(interface: str, runner, *, sample_conflicted: bool = False) -> dict:
    """Call only after the authoritative daily sales and profit refresh returns."""
    summary = runner.summary
    stores = _scope(getattr(runner, "store_ids", ()))
    advertisers = _scope(getattr(runner, "advertiser_ids", ()))
    if interface == SALES:
        valid = (
            bool(stores)
            and not sample_conflicted
            and all(
                _zero_count(summary, name)
                for name in (
                    "sales_unallocated_rows",
                    "order_unresolved_rows",
                    "sample_unresolved_rows",
                )
            )
        )
    elif interface in AD_LANES:
        cap = getattr(runner, "max_advertisers", None)
        spend = getattr(summary, "ad_unresolved_positive_spend", None)
        valid = (
            bool(advertisers)
            and type(cap) is int
            and len(advertisers) <= cap
            and getattr(runner, "campaign_type", None) in {"SP", "SB", "SV"}
            and isinstance(spend, (int, Decimal))
            and not isinstance(spend, bool)
            and (type(spend) is int or spend.is_finite())
            and spend >= 0
        )
        # Only a fully localized shortfall can certify other stores. Preserve
        # the legacy all-or-nothing receipt for unknown or malformed scopes.
        pending = getattr(summary, "ad_pending_sku_rows", 0)
        if (
            valid
            and type(pending) is int
            and pending > 0
            and type(getattr(summary, "ad_unresolved_rows", None)) is int
            and pending == getattr(summary, "ad_unresolved_rows", None)
        ):
            complete = _scope(getattr(summary, "ad_complete_stores", ()))
            if complete:
                return dict(
                    business_date=runner.business_date.isoformat(),
                    phase="partial",
                    store_ids=complete,
                    advertiser_ids=advertisers,
                )
        valid = valid and _zero_count(summary, "ad_unresolved_rows") and spend == 0
    elif interface == REFUNDS:
        valid = (
            bool(stores)
            and getattr(summary, "return_permission_403", None) is False
            and _zero_count(summary, "refund_unresolved_rows")
        )
    else:
        raise ValueError("LISTING_DAILY_COVERAGE_INTERFACE_INVALID")
    return {
        "business_date": runner.business_date.isoformat(),
        "phase": "committed" if valid else "incomplete",
        "store_ids": stores,
        "advertiser_ids": advertisers if interface in AD_LANES else [],
    }


def coverage_days(rows, *, store: str, start: date, cutoff: date):
    """Rows must be scoped to one account and ordered by persisted event id/time.

    Latest attempt wins. An exact refund-event date is not a purchase-day
    certificate: for sparse finance, require refund event coverage from the
    purchase day through the cutoff, and no unvalidated affected-day rebuild.
    """
    latest = {}
    refund_pending = {}
    for interface, code, payload, *_identity in rows:
        if interface not in LANES or not isinstance(payload, dict):
            continue
        try:
            day = date.fromisoformat(payload["business_date"])
        except (KeyError, TypeError, ValueError):
            continue
        if not start <= day <= cutoff:
            continue
        if code == COVERAGE_EVENT:
            latest[(ADS if interface in AD_LANES else interface, day)] = payload
        elif interface == REFUNDS and code in (REFUND_PENDING, REFUND_VALIDATED):
            refund_pending[day] = code == REFUND_PENDING

    def covered(interface, day):
        proof = latest.get((interface, day), {})
        if interface == ADS and proof.get("phase") == "partial":
            return bool(_scope(proof.get("advertiser_ids"))) and store in _scope(
                proof.get("store_ids")
            )
        if proof.get("phase") != "committed":
            return False
        if interface == ADS:
            return bool(_scope(proof.get("advertiser_ids")))
        return store in _scope(proof.get("store_ids"))

    sales_days = set()
    finance_days = set()
    refund_tail_complete = True
    day = cutoff
    while day >= start:
        refund_tail_complete = refund_tail_complete and covered(REFUNDS, day)
        if covered(SALES, day):
            sales_days.add(day)
            if covered(ADS, day) and refund_tail_complete and not refund_pending.get(day, False):
                finance_days.add(day)
        day -= timedelta(days=1)
    return frozenset(sales_days), frozenset(finance_days)


def load_coverage_rows(session, account: str, start: date, cutoff: date):
    """Read committed, account-scoped worker receipts, not SEM reports or run counters."""
    from sqlalchemy import select

    from app.modules.integration_sync.models import IntegrationSyncRun, IntegrationSyncRunEvent

    run = IntegrationSyncRun
    event = IntegrationSyncRunEvent
    day = event.safe_details["business_date"].astext
    return tuple(
        tuple(row)
        for row in session.execute(
            select(run.interface_key, event.message_code, event.safe_details, event.id)
            .join(run, run.id == event.run_id)
            .where(
                run.provider == "lingxing",
                run.source_account_ref == account,
                run.interface_key.in_(LANES),
                event.actor_ref == "worker",
                event.message_code.in_((COVERAGE_EVENT, REFUND_PENDING, REFUND_VALIDATED)),
                day.between(start.isoformat(), cutoff.isoformat()),
            )
            .order_by(event.occurred_at, event.id)
        ).all()
    )
