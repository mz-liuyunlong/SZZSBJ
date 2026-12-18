"""Read back rejected report submissions. This worker never creates a report."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app.integrations.walmart.client import WalmartResult
from app.integrations.walmart.gateway import Actor
from app.integrations.walmart.reports_catalog import REPORT_TYPES
from app.modules.walmart_scf.persistence import build_production_gateway
from app.modules.walmart_scf.report_recovery_repository import claim, complete, due_stores

logger = logging.getLogger(__name__)
LIST = "report_requests_list"
_ID = re.compile("[a-f0-9]{32}")


def throttle_note(report_type: str, request_id: str, provider_error: Any) -> str | None:
    # Do not reinterpret historic unknown writes, mixed errors or a receipt as a rejection.
    if report_type not in REPORT_TYPES or not _ID.fullmatch(request_id):
        return None
    if provider_error is None or provider_error == {}:
        return f"wm429:{report_type}:{request_id}:HTTP_429"
    error = provider_error
    if isinstance(error, dict) and set(error) == {"errors"}:
        error = error["errors"]
    if isinstance(error, dict) and set(error) == {"error"}:
        error = error["error"]
    if isinstance(error, list) and len(error) == 1:
        error = error[0]
    if not (
        isinstance(error, dict)
        and error.get("code")
        in (
            "RATE_LIMIT_EXCEEDED",
            "TOO_MANY_REQUESTS",
            "THROTTLED",
            "REQUEST_THRESHOLD_VIOLATED",
            "REQUEST_THRESHOLD_VIOLATED.GMP_GATEWAY_API",
        )
        and error.get("severity", "ERROR") == "ERROR"
        and error.keys()
        <= {"code", "description", "info", "severity", "category", "field", "message"}
        and all(v is None or isinstance(v, str) for v in error.values())
    ):
        return None
    return f"wm429:{report_type}:{request_id}:{error['code']}"


def _classify(result: WalmartResult) -> str:
    if result.status_code != 200:
        return "retry"
    if (
        not result.ok
        or result.provider_error is not None
        or result.report_request_id is not None
        or not isinstance(result.request_id, str)
        or not _ID.fullmatch(result.request_id)
    ):
        return "hold"
    data = result.data
    if isinstance(data, dict):
        # Reject unknown envelopes, pagination, errors and conflicting totals.
        keys = set(data) & {
            "requests",
            "reportRequests",
            "reportRequestList",
            "reportRequestStatuses",
        }
        if len(keys) != 1 or set(data) - keys - {"totalCount"}:
            return "hold"
        if "totalCount" in data and (
            type(data["totalCount"]) is not int or data["totalCount"] != 0
        ):
            return "hold"
        data = data[keys.pop()]
    return "empty" if isinstance(data, list) and not data else "hold"


def reconcile_due(
    factory: Callable[[], Any], *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> None:
    now = clock()
    stores = due_stores(factory, now)
    if not stores:
        return
    gateway = build_production_gateway(factory)
    for store in stores:
        if store not in gateway.delegated_stores:
            continue
        attempt = claim(factory, store, clock())
        if attempt is None:
            continue
        try:
            result = gateway.call(
                store,
                LIST,
                actor=Actor.system(
                    "walmart-report-readback", operations={LIST}, store_codes={store}
                ),
                params={
                    "reportType": attempt.report_type,
                    "requestSubmissionStartDate": (attempt.at - timedelta(minutes=10)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                    "requestSubmissionEndDate": (attempt.at + timedelta(minutes=10)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                },
            )
            verdict = _classify(result)
            reference = result.request_id if verdict != "retry" else None
        except Exception:
            verdict, reference = "retry", None
        state = complete(factory, attempt, clock(), verdict, reference)
        logger.info(
            "Walmart report 429 store=%s type=%s state=%s", store, attempt.report_type, state
        )
