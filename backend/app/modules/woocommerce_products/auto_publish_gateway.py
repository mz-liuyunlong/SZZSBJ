"""Create-only WooCommerce transport for the per-site publisher.

All requests remain HTTPS pinned to validated public IPs. Only reads retry;
an uncertain POST must be reconciled, never automatically repeated.
"""

from __future__ import annotations

import base64
import http.client
import json
from time import sleep
from urllib.parse import urlencode

from celery.exceptions import SoftTimeLimitExceeded

from app.modules.woocommerce_config.client import (
    ProbeFailure,
    _PinnedHTTPSConnection,
    _resolve_public_ips,
    _status_code,
)
from app.modules.woocommerce_config.service import WooCommerceConfigError

from .auto_publish_policy import (
    LEGACY_MARKERS,
    RemoteProduct,
    authorized_sites,
    normalize,
    valid_item_id,
)
from .catalog import parse_count

BASE = "/wp-json/wc/v3/products"
MAX_BYTES = 4 * 1024 * 1024
PAGE_SIZE = 20
MAX_PRODUCTS = 25000
RECHECK_BATCH_SIZE = 50


def fail(code: str):
    raise WooCommerceConfigError(code, 502)


# Only known REST validation rejections are eligible for a new attempt.
# A bare HTTP 400/401/409/429, plugin error, or any 5xx is not proof.
REJECTION_CODES = {
    "rest_invalid_param": "WOO_CREATE_INVALID_PARAM",
    "rest_missing_callback_param": "WOO_CREATE_MISSING_PARAM",
    "rest_invalid_json": "WOO_CREATE_INVALID_JSON",
    "woocommerce_product_image_upload_error": "WOO_CREATE_IMAGE_UPLOAD_ERROR",
    "woocommerce_product_invalid_image_id": "WOO_CREATE_INVALID_IMAGE_ID",
}


class PublishLeaseError(WooCommerceConfigError):
    """A local lease failure, not a remote product rejection."""


class CreateRejected(WooCommerceConfigError):
    """Recognized validation rejection; caller must still verify SKU absence."""


def rejection_code(status, value):
    if status != 400 or not isinstance(value, dict):
        return None
    data = value.get("data")
    code = value.get("code")
    if (
        not isinstance(code, str)
        or not isinstance(data, dict)
        or data.get("status") != 400
        or any(key in value or key in data for key in ("id", "product_id", "resource_id"))
        or value.get("additional_errors")
        or data.get("additional_errors")
    ):
        return None
    return REJECTION_CODES.get(code)


class PublishGateway:
    def __init__(self, host: str, key: str, secret: str, heartbeat=lambda: None, *, retries=3):
        if host not in authorized_sites():
            fail("WOO_PUBLISH_HOST_NOT_ALLOWED")
        self.host = host
        try:
            self.addresses = _resolve_public_ips(host)
        except ProbeFailure as exc:
            fail(exc.code)
        self._key = key
        self._secret = secret
        self._authorization = base64.b64encode(f"{key}:{secret}".encode()).decode()
        self.heartbeat = heartbeat
        self.before_write = lambda: None
        self.retries = max(0, min(20, int(retries)))

    def _request(self, method, path, address, body=None):
        conn = _PinnedHTTPSConnection(self.host, address)
        conn.timeout = 30 if method == "GET" else 90
        try:
            conn.request(
                method,
                path,
                body=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
                headers={
                    "Authorization": "Basic " + self._authorization,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "SZZSBJ-WooCommerce-Connector/1.0",
                },
            )
            response = conn.getresponse()
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                fail("WOO_RESPONSE_TOO_LARGE")
            try:
                value = json.loads(data.decode("utf-8"))
                serialized = json.dumps(value, ensure_ascii=False, allow_nan=False)
            except (ValueError, UnicodeError, RecursionError):
                fail("WOO_RESPONSE_INVALID")
            if any(
                v and v in serialized
                for v in (
                    self._key,
                    self._secret,
                    self._authorization,
                )
            ):
                fail("WOO_RESPONSE_CONTAINS_CREDENTIAL")
            if response.status not in ({200} if method == "GET" else {200, 201}):
                if method == "POST" and path == BASE:
                    if code := rejection_code(response.status, value):
                        raise CreateRejected(code, 400)
                fail(_status_code(response.status))
            return value, response.getheader("X-WP-Total"), response.getheader("X-WP-TotalPages")
        finally:
            conn.close()

    def get(self, path):
        # A limit of N means at most N additional requests, not N per IP.
        addresses = self.addresses[:2]
        last_code = "WOO_CONNECTION_FAILED"
        for attempt in range(self.retries + 1):
            self.heartbeat()
            try:
                return self._request("GET", path, addresses[attempt % len(addresses)])
            except (OSError, TimeoutError, http.client.HTTPException):
                last_code = "WOO_CONNECTION_FAILED"
            except WooCommerceConfigError as exc:
                if exc.code not in {"WOO_RATE_LIMITED", "WOO_UPSTREAM_ERROR"}:
                    raise
                last_code = exc.code
            if attempt < self.retries:
                sleep(min(2**attempt, 30))
        fail(last_code)

    def post_once(self, path, body, *, before_send=None):
        # No update/delete endpoints, no cross-host credential use.
        if path not in (BASE, BASE + "/brands", BASE + "/categories"):
            fail("WOO_PUBLISH_WRITE_SCOPE")
        address = self.addresses[0]
        self.heartbeat()
        self.before_write()
        if before_send is not None:
            before_send()
        return self._request("POST", path, address, body)[0]

    def pages(self, path, params):
        seen = {}
        expected = None
        for page in range(1, MAX_PRODUCTS // PAGE_SIZE + 2):
            query = urlencode(dict(params, page=page, per_page=PAGE_SIZE))
            rows, total_header, pages_header = self.get(path + "?" + query)
            total, pages = parse_count(total_header), parse_count(pages_header)
            if total > MAX_PRODUCTS or pages != (total + PAGE_SIZE - 1) // PAGE_SIZE:
                fail("WOO_PUBLISH_PAGINATION_INVALID")
            if expected is None:
                expected = (total, pages)
            if expected != (total, pages) or not isinstance(rows, list):
                fail("WOO_CATALOG_CHANGED_DURING_SYNC")
            if len(rows) != min(PAGE_SIZE, max(0, total - (page - 1) * PAGE_SIZE)):
                fail("WOO_PAGE_COUNT_MISMATCH")
            for row in rows:
                if (
                    not isinstance(row, dict)
                    or type(row.get("id")) is not int
                    or row["id"] <= 0
                    or row["id"] in seen
                ):
                    fail("WOO_PRODUCT_ID_INVALID_OR_DUPLICATE")
                seen[row["id"]] = row
            if page >= pages:
                break
        if expected is None or len(seen) != expected[0]:
            fail("WOO_CATALOG_COUNT_MISMATCH")
        return list(seen.values())

    def inventory(self, mapping):
        rows = self.pages(
            BASE,
            {
                "status": "any",
                "orderby": "id",
                "order": "asc",
                "_fields": "id,sku,name,status,meta_data",
            },
        )
        result = []
        for row in rows:
            ids = set(mapping.get(row["id"], ()))
            for meta in row.get("meta_data") or []:
                if isinstance(meta, dict) and meta.get("key") in LEGACY_MARKERS:
                    ids.add(str(meta.get("value") or ""))
            result.append(
                RemoteProduct(
                    row["id"],
                    row.get("sku"),
                    row.get("name") or "",
                    row.get("status") or "",
                    tuple(sorted(ids)),
                )
            )
        return result

    def lookup(self, item_id):
        return self.pages(
            BASE,
            {
                "sku": item_id,
                "status": "any",
                "_fields": "id,sku,status,brands,categories,price,regular_price,"
                "stock_status,purchasable,images,manage_stock,meta_data",
            },
        )

    def lookup_batch(self, item_ids, controls):
        """Prove multi-SKU support using two positive controls on each query."""
        wanted = set(item_ids)
        control_ids = set(controls)
        if (
            not wanted
            or len(wanted) > RECHECK_BATCH_SIZE
            or len(control_ids) != 2
            or wanted & control_ids
            or not all(valid_item_id(v) for v in wanted | control_ids)
        ):
            fail("WOO_BATCH_SKU_QUERY_INVALID")
        requested = wanted | control_ids
        rows = self.pages(
            BASE,
            {
                "sku": ",".join(sorted(requested)),
                "status": "any",
                "_fields": "id,sku",
                "orderby": "id",
                "order": "asc",
            },
        )
        observed = {row.get("sku") for row in rows}
        if not observed <= requested or not control_ids <= observed:
            fail("WOO_BATCH_SKU_FILTER_UNVERIFIED")
        return observed & wanted

    def currency(self):
        data, _, _ = self.get("/wp-json/wc/v3/settings/general/woocommerce_currency")
        if not isinstance(data, dict) or data.get("value") != "USD":
            fail("WOO_PUBLISH_CURRENCY_INVALID")

    def _term(self, kind):
        path = BASE + "/" + kind
        name = authorized_sites()[self.host]

        def find():
            rows = self.pages(path, {"hide_empty": "false", "_fields": "id,name,parent"})
            matches = [
                row["id"]
                for row in rows
                if normalize(row.get("name")) == normalize(name)
                and (kind != "categories" or row.get("parent") == 0)
            ]
            if len(matches) > 1:
                fail("WOO_PUBLISH_TERM_AMBIGUOUS")
            return matches[0] if matches else None

        existing = find()
        if existing is not None:
            return existing
        sending = False

        def mark_sending():
            nonlocal sending
            sending = True

        try:
            self.post_once(
                path,
                {"name": name, **({"parent": 0} if kind == "categories" else {})},
                before_send=mark_sending,
            )
        except (PublishLeaseError, SoftTimeLimitExceeded):
            raise
        except Exception:
            if not sending:
                raise
            # Term creation may have succeeded despite a transport failure.
            # Never repeat the POST in this attempt; require readback.
            pass
        found = find()
        if found is None:
            fail("WOO_PUBLISH_TERM_UNVERIFIED")
        return found

    def terms(self):
        self.currency()
        return self._term("brands"), self._term("categories")

    def create_once(self, payload, *, before_send=None):
        return self.post_once(BASE, payload, before_send=before_send)

    def product(self, product_id: int):
        if type(product_id) is not int or product_id <= 0:
            fail("WOO_PRODUCT_ID_INVALID_OR_DUPLICATE")
        return self.get(f"{BASE}/{product_id}")[0]
