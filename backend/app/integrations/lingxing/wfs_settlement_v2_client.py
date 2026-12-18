"""Dedicated read-only transport for the verified Walmart V2 profit API."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from time import sleep

import httpx
from pydantic import JsonValue

from app.core.config import Settings
from app.integrations.lingxing.client import (
    LingxingAccessTokenProvider,
    LingxingCaptureRequest,
    LingxingClientError,
    LingxingEndpointContract,
    LingxingPageRequest,
    LingxingRawEnvelope,
    LingxingReadonlyClient,
)

WFS_V2_ENDPOINT = "/basicOpen/finance/settlement/profitList"
_FIELDS = frozenset(
    {
        "summaryField",
        "queryMode",
        "pageNum",
        "pageSize",
        "dateRangeType",
        "startDate",
        "endDate",
        "sids",
        "platformCodes",
        "currency",
    }
)
# Not added to the generic capture registry: only this scoped method can call it.
_CONTRACT = LingxingEndpointContract(
    method="POST",
    outbound_enabled=True,
    allow_query_parameters=False,
    require_json_body=True,
    allowed_body_fields=_FIELDS | {"orderSearchField", "orderSearchValues", "transactionTypes"},
    required_body_fields=_FIELDS,
    store_field="sids",
    page_size_field="pageSize",
    auth_strategy="query_sign",
)


def v2_page_total(payload: JsonValue) -> int | None:
    """Return the page's total count, or None when the page is not trustworthy.

    Empty-result shape observed in production on 2026-12-15 (not defined in the
    Lingxing documentation): ``data.totalCount`` is present and explicitly null,
    ``data.dataList`` is empty and the top-level ``total`` is the integer 0. Only
    that exact shape counts as zero, and ``data.total`` must be absent, null or 0.
    A missing ``totalCount`` key, or any other null or non-integer count, stays
    invalid so an incomplete page can never be recorded as a verified store.
    """
    if not isinstance(payload, dict) or str(payload.get("code")) != "0":
        return None
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("dataList"), list):
        return None
    if "totalCount" not in data:
        return None
    count = data["totalCount"]
    if type(count) is int:
        return count if count >= 0 else None
    inner = data.get("total")
    if (
        count is None
        and data["dataList"] == []
        and type(payload.get("total")) is int
        and payload["total"] == 0
        and (inner is None or (type(inner) is int and inner == 0))
    ):
        return 0
    return None


def v2_page_succeeded(endpoint: str, response: httpx.Response, payload: JsonValue) -> bool:
    del response
    return endpoint == WFS_V2_ENDPOINT and v2_page_total(payload) is not None


class WfsV2PageClient(LingxingReadonlyClient):
    def __init__(
        self,
        settings: Settings,
        *,
        token_provider: LingxingAccessTokenProvider,
        heartbeat: Callable[[], None],
        transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] = sleep,
    ) -> None:
        self._heartbeat = heartbeat
        self._wait = sleeper
        self._has_requested = False

        def retry_wait(delay: float) -> None:
            # Refresh the five-minute run lease between bounded request attempts.
            heartbeat()
            sleeper(max(5.0, delay * 100))

        super().__init__(
            settings,
            token_provider=token_provider,
            success_evaluator=v2_page_succeeded,
            transport=transport,
            sleeper=retry_wait,
        )
        self._client.timeout = httpx.Timeout(120.0, connect=15.0)

    def fetch_wfs_settlement_page(
        self,
        *,
        store_id: str,
        offset: int,
        length: int,
        page_no: int,
        start_date: date,
        end_date: date,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
        msku: str | None = None,
        order_numbers: tuple[str, ...] = (),
    ) -> LingxingRawEnvelope:
        if (
            not self._settings.lingxing_enable_real_calls
            or not source_account_ref
            or not store_id.isdigit()
            or start_date > end_date
            or type(length) is not int
            or not 1 <= length <= 20
            or type(page_no) is not int
            or page_no < 1
            or offset != (page_no - 1) * length
            or msku is not None
            or len(order_numbers) > 10
            or any(not x or len(x) > 255 for x in order_numbers)
            or len(set(order_numbers)) != len(order_numbers)
        ):
            raise LingxingClientError("Lingxing WFS V2 scope is invalid")

        body: dict[str, JsonValue] = {
            "summaryField": "1",
            "queryMode": 2,
            "pageNum": page_no,
            "pageSize": length,
            "dateRangeType": 0,
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
            "sids": [store_id],
            "platformCodes": ["10008"],
            "currency": "USD",
        }
        if order_numbers:
            body["orderSearchField"] = 1
            body["orderSearchValues"] = list(order_numbers)

        page = LingxingPageRequest.model_construct(
            page_no=page_no, page_size=length, params=None, body=body
        )
        capture = LingxingCaptureRequest(
            api_path=WFS_V2_ENDPOINT,
            pages=(page,),
            store_ids=(store_id,),
            object_type="wfs_settlement_profit_order_v2",
            trace_id=run_id,
            run_id=run_id,
            batch_id=work_item_id,
            data_date=end_date,
            extra={"source_account_ref": source_account_ref},
        )
        self._validate_outbound_contract(
            capture, page, _CONTRACT, page_size_limit=20, first_page_only=False
        )
        if self._has_requested:
            self._wait(3.0)
        self._has_requested = True
        self._heartbeat()
        return self._fetch_v2_with_provider_retry(capture, page)

    def _fetch_v2_with_provider_retry(
        self,
        capture: LingxingCaptureRequest,
        page: LingxingPageRequest,
    ) -> LingxingRawEnvelope:
        """Retry transient V2 provider failures within the page attempt budget."""
        attempts = 0
        while attempts < 3:
            envelope = self._fetch_page(
                capture,
                page,
                _CONTRACT,
                max_attempts=3 - attempts,
            )
            attempts += envelope.attempt_no
            payload = envelope.response_json

            retryable = not envelope.is_success and (
                (envelope.error_code == "HTTP_ERROR" and envelope.response_code == 429)
                or (
                    envelope.error_code == "PROVIDER_ERROR"
                    and envelope.response_code == 200
                    and isinstance(payload, dict)
                    and str(payload.get("code")).strip() in {"429", "500"}
                )
            )

            if not retryable or attempts >= 3:
                return envelope.model_copy(update={"attempt_no": attempts})

            self._heartbeat()
            self._wait(60.0 if envelope.response_code == 429 else 5.0 * attempts)
            self._heartbeat()

        raise RuntimeError("WFS_V2_RETRY_BUDGET_EXHAUSTED")
