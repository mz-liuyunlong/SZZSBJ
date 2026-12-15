"""V3-only remote collection GETs; never extend the legacy worker's allowlist."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from typing import Any

from app.integrations.walmart.store_server import store_exec as wire

ROUTES = {
    "wfs_inventory": ("/v3/wfs/inventory", frozenset()),
    "inbound_shipments": (
        "/v3/fulfillment/inbound-shipments",
        frozenset({"fromCreatedDate", "toCreatedDate", "shipmentId", "inboundOrderId", "status"}),
    ),
    "inbound_shipment_items": (
        "/v3/fulfillment/inbound-shipment-items",
        frozenset({"shipmentId"}),
    ),
    "inventory_log": (
        "/v3/fulfillment/inventory-log",
        frozenset(
            {
                "gtin",
                "fromDate",
                "toDate",
                "shipmentId",
                "transactionType",
                "transactionLocation",
                "sort_by",
                "sort_order",
            }
        ),
    ),
}
OPERATIONS = frozenset(ROUTES)
_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
_GTIN = re.compile(r"(?:[0-9]{8}|[0-9]{12,14})")


def validate(token: str, request: dict[str, Any], store: str) -> tuple[str, dict[str, Any]]:
    if not token or len(token) > 8192 or any(c.isspace() for c in token):
        raise wire.Rejected("WFS_EXEC_TOKEN_INVALID")
    if (
        request.get("v") != 1
        or request.get("store") != store
        or request.get("method") != "GET"
        or request.get("response_kind") != "json"
        or request.get("body") is not None
        or request.get("key") not in OPERATIONS
    ):
        raise wire.Rejected("WFS_EXEC_OPERATION_DENIED")
    path, allowed = ROUTES[request["key"]]
    query = request.get("query")
    if (
        request.get("path") != path
        or not isinstance(query, dict)
        or not set(query) <= allowed | {"limit", "offset"}
    ):
        raise wire.Rejected("WFS_EXEC_QUERY_DENIED")
    if (
        type(query.get("limit", 50)) is not int
        or not 1 <= query.get("limit", 50) <= 100
        or type(query.get("offset", 0)) is not int
        or not 0 <= query.get("offset", 0) <= 10000
    ):
        raise wire.Rejected("WFS_EXEC_QUERY_DENIED")
    key = request["key"]
    if key == "inbound_shipments":
        start, end = query.get("fromCreatedDate"), query.get("toCreatedDate")
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start <= end
            or end - start > 366 * 86400000
        ):
            raise wire.Rejected("WFS_EXEC_QUERY_DENIED")
    if key == "inbound_shipment_items" and "shipmentId" not in query:
        raise wire.Rejected("WFS_EXEC_QUERY_DENIED")
    if key == "inventory_log":
        try:
            if not _GTIN.fullmatch(query["gtin"]):
                raise ValueError
            start_time = datetime.strptime(query["fromDate"], "%Y-%m-%dT%H:%M:%SZ")
            end_time = datetime.strptime(query["toDate"], "%Y-%m-%dT%H:%M:%SZ")
            if not 0 <= (end_time - start_time).total_seconds() <= 366 * 86400:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise wire.Rejected("WFS_EXEC_QUERY_DENIED") from None
    for name in allowed - {"fromDate", "toDate", "fromCreatedDate", "toCreatedDate", "gtin"}:
        if name in query and (not isinstance(query[name], str) or not _ID.fullmatch(query[name])):
            raise wire.Rejected("WFS_EXEC_QUERY_DENIED")
    return path, query


def execute(token: str, request: dict[str, Any], store: str, opener: Any = None) -> dict[str, Any]:
    try:
        path, query = validate(token, request, store)
    except wire.Rejected as error:
        return wire._reply(False, error=str(error))
    url = "https://" + wire.HOST + path
    if query:
        url += "?" + urllib.parse.urlencode(sorted(query.items()))
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "WM_SEC.ACCESS_TOKEN": token,
            "WM_SVC.NAME": "Walmart Marketplace",
            "WM_QOS.CORRELATION_ID": str(uuid.uuid4()),
            "WM_MARKET": "US",
            "Accept": "application/json",
        },
    )
    try:
        response = (opener or wire._opener()).open(req, timeout=wire.TIMEOUT)
        with response:
            status = response.status
            raw = wire._read(response, wire.MAX_JSON)
        if status == 204:
            return wire._reply(True, status)
        data = json.loads(raw)
        if wire._sensitive(data):
            raise ValueError
        return wire._reply(True, status, data=data)
    except urllib.error.HTTPError as error:
        # A status is sufficient for retry/authorization decisions; no raw error body.
        return wire._reply(True, error.code, data={"code": "WALMART_PROVIDER_ERROR"})
    except Exception:
        return wire._reply(True, error="WFS_EXEC_TRANSPORT_FAILURE")
