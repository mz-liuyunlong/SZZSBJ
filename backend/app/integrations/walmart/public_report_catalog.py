"""Main-side report parameter review, independent of packaged v1 approvals.

References:
https://developer.walmart.com/us-marketplace/reference/generatereport
https://developer.walmart.com/global-marketplace/reference/generatereport

Resolving parameters does not publish a policy, mint a write permission or
silently turn the server's one approved read-semantic POST into a wildcard.
"""

import re
from datetime import datetime, timedelta

from app.integrations.walmart.contracts import ContractError
from app.integrations.walmart.reports_catalog import REPORT_TYPES

# Existing, probed names stay compatible. Keep guide-only alternative spellings
# out of the request until the store's actual enum is known.
_V1 = frozenset(REPORT_TYPES) | {
    "ASSORTMENT_RECOMMENDATIONS",
    "PRICING_INSIGHTS_ISSUES",
    "PRICING_INSIGHTS_STALE_INVENTORY",
    "PRICING_INSIGHTS_IMPROVE_BUYBOX_WINS",
    "PRICING_INSIGHTS_IMPROVE_PCS",
    "PRICING_INSIGHTS_REPRICER_OPPORTUNITIES",
    "PRICING_INSIGHTS_UPDATE_REPRICER_PRICE",
    "PRICING_INSIGHTS_REDUCED_REFERRAL_FEE_OPPORTUNITIES",
    "WALMART_FUNDED_OPTED_OUT_REPORT",
    "RRF_ELIGIBLE_ENROLLED_REPORT",
    "INCENTIVES_ELIGIBLE_ENROLLED_REPORT",
    "SHIPPING_CONFIGURATION",
    "SHIPPING_PROGRAM",
    "RETURN_OVERRIDES",
    "CANCELLATION",
    "DELIVERY_DEFECT",
}
REPORT_VERSIONS = {name: ("v1",) for name in sorted(_V1)}
REPORT_VERSIONS["ITEM"] = ("v1", "v2", "v3", "v4", "v5", "v6")
REPORT_VERSIONS["ITEM_PERFORMANCE"] = ("v1", "v2", "v3")
# Shared per store, across ALL types and versions. Creation has no published
# value in the US table, so no implicit default or per-type budget is created.
REPORT_LIMITS = {
    "report_requests_list": (200, 60_000),
    "report_request_status_get": (20, 3_600_000),
    "report_download": (20, 3_600_000),
}


def _utc(value: str) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", value
    ):
        raise ContractError("WALMART_REPORT_DATE_INVALID")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ContractError("WALMART_REPORT_DATE_INVALID") from None


def report_parameters(
    report_type: str,
    version: str,
    *,
    start: str | None = None,
    end: str | None = None,
    granularity: str | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Validate query and optional time window before a contract is approved.

    This does not cover type-specific row filters or expand the legacy enum.
    """
    if not isinstance(report_type, str) or version not in REPORT_VERSIONS.get(report_type, ()):
        raise ContractError("WALMART_REPORT_VARIANT_INVALID")
    performance = (report_type, version) == ("ITEM_PERFORMANCE", "v3")
    body = {}
    if performance:
        if granularity not in ("DAILY", "WEEKLY", "MONTHLY", "QUARTERLY"):
            raise ContractError("WALMART_REPORT_GRANULARITY_INVALID")
        body["dateGranularity"] = granularity
    elif granularity is not None:
        raise ContractError("WALMART_REPORT_GRANULARITY_INVALID")
    if performance or start is not None or end is not None:
        if start is None or end is None:
            raise ContractError("WALMART_REPORT_WINDOW_REQUIRED")
        delta = _utc(end) - _utc(start)
        if delta < timedelta(0) or (performance and delta > timedelta(days=730)):
            raise ContractError("WALMART_REPORT_WINDOW_INVALID")
        body.update(dataStartTime=start, dataEndTime=end)
    return {"reportType": report_type, "reportVersion": version}, body
