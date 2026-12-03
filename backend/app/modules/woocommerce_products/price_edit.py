"""Explicit single-product price edits; never use catalog page reads to mutate upstream."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import logging
import re
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_session_factory
from app.modules.woocommerce_config import repository
from app.modules.woocommerce_config.client import (
    ProbeFailure,
    _PinnedHTTPSConnection,
    _resolve_public_ips,
)
from app.modules.woocommerce_config.schemas import normalize_store_url
from app.modules.woocommerce_config.service import WooCommerceConfigError, _decrypt

from .catalog import MAX_BYTES, normalize_product, request_json
from .models import dim_woocommerce_products as products
from .models import raw_woocommerce_products as raw

log = logging.getLogger(__name__)


class PriceEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    price: str = Field(pattern=r"^[0-9]{1,12}(?:\.[0-9]{1,2})?$", max_length=15)
    expected_price: str = Field(pattern=r"^[0-9]{1,12}(?:\.[0-9]{1,4})?$", max_length=17)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


def fail(code: str, status: int = 422):
    raise WooCommerceConfigError(code, status)


def parse_price(value: str) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,4})?", value):
        fail("WOO_PRICE_INVALID")
    return Decimal(value)


def assert_editable(item, product_id: int):
    if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] != product_id:
        fail("WOO_PRICE_PRODUCT_ID_MISMATCH", 502)
    if item.get("type") != "simple" or item.get("status") in ("trash", "missing"):
        fail("WOO_PRICE_PRODUCT_TYPE_UNSUPPORTED", 409)
    # Do not clear a promotion or modify a future scheduled sale implicitly.
    if item.get("sale_price") not in (None, "") or item.get("on_sale") is True:
        fail("WOO_PRICE_PROMOTION_REVIEW", 409)


def put_price_once(host, address, key, secret, path, value):
    """A write is never retried automatically. The caller always verifies via GET."""
    auth = base64.b64encode(f"{key}:{secret}".encode()).decode()
    conn = _PinnedHTTPSConnection(host, address)
    conn.timeout = 25
    try:
        conn.request(
            "PUT",
            path,
            body=json.dumps({"regular_price": value}).encode(),
            headers={
                "Authorization": "Basic " + auth,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "SZZSBJ-WooCommerce-Connector/1.0",
            },
        )
        res = conn.getresponse()
        body = res.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            return False
        return res.status == 200
    except (OSError, TimeoutError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def audit(session, actor, store_id, product_id, before, after, state):
    # Existing configuration audit, no schema changes. No credential or response body.
    session.execute(
        sa.text("""
        INSERT INTO biz_config_audit (id, actor, action, object_id)
        VALUES (:id, :actor, :action, :object_id)
    """),
        {
            "id": uuid4(),
            "actor": actor,
            "action": "woocommerce.price." + state,
            "object_id": f"{store_id}:{product_id}:{before}:{after}",
        },
    )


def update_price(store_id: UUID, product_id: int, payload: PriceEditRequest, *, actor: str):
    new_price = parse_price(payload.price)
    old_price = parse_price(payload.expected_price)
    if product_id <= 0 or new_price <= 0:
        fail("WOO_PRICE_INVALID")
    if payload.currency != "USD":
        fail("WOO_PRICE_CURRENCY_UNSUPPORTED", 409)
    desired = format(new_price, ".2f")
    attempted = False
    try:
        with get_session_factory()() as session:
            # Same store lock as the existing full/incremental catalog sync.
            if not session.execute(
                sa.text("SELECT pg_try_advisory_xact_lock(hashtextextended(:k, 0))"),
                {"k": "woo-catalog:" + str(store_id)},
            ).scalar_one():
                fail("WOO_SYNC_ALREADY_RUNNING", 409)
            cfg = repository.get_store(session, store_id, for_update=True)
            if not cfg or not cfg["enabled"] or cfg["last_test_ok"] is not True:
                fail("WOO_STORE_NOT_ENABLED_AND_VERIFIED", 409)
            current = (
                session.execute(
                    sa.select(products)
                    .where(
                        products.c.store_id == store_id,
                        products.c.woo_product_id == product_id,
                    )
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            if not current or current["publish_status"] == "missing":
                fail("WOO_PRICE_PRODUCT_NOT_FOUND", 404)
            if current["price"] != old_price or current["currency_code"] != payload.currency:
                fail("WOO_PRICE_CHANGED_REFRESH", 409)
            origin = cfg["store_url"]
            if normalize_store_url(origin) != origin:
                fail("WOO_STORE_URL_INVALID")
            host = urlsplit(origin).hostname
            try:
                addresses = _resolve_public_ips(host)
            except ProbeFailure as exc:
                fail(exc.code, 502)
            key = _decrypt(cfg["consumer_key_ciphertext"])
            secret = _decrypt(cfg["consumer_secret_ciphertext"])
            path = f"/wp-json/wc/v3/products/{product_id}"
            currency, _, _ = request_json(
                host, addresses, key, secret, "/wp-json/wc/v3/settings/general/woocommerce_currency"
            )
            if not isinstance(currency, dict) or currency.get("value") != payload.currency:
                fail("WOO_PRICE_CURRENCY_CHANGED", 409)
            before, _, _ = request_json(host, addresses, key, secret, path)
            assert_editable(before, product_id)
            if parse_price(before.get("price")) != old_price:
                fail("WOO_PRICE_CHANGED_REFRESH", 409)
            if parse_price(before.get("regular_price")) != old_price:
                fail("WOO_PRICE_PROMOTION_REVIEW", 409)
            if new_price == old_price:
                return {"price": desired, "currency": payload.currency, "changed": False}
            # Execute a DB write before the remote write: read-only dev DBs fail here,
            # not after changing a live independent store. Never bypass the DB guard.
            audit(session, actor, store_id, product_id, old_price, new_price, "attempt")
            session.flush()
            attempted = True
            acknowledged = put_price_once(host, addresses[0], key, secret, path, desired)
            try:
                after, _, _ = request_json(host, addresses, key, secret, path)
                assert_editable(after, product_id)
                if (
                    parse_price(after.get("price")) != new_price
                    or parse_price(after.get("regular_price")) != new_price
                ):
                    fail("WOO_PRICE_READBACK_MISMATCH", 502)
                evidence, values = normalize_product(after, payload.currency)
                if values["source_modified_at"] is None:
                    fail("WOO_PRICE_READBACK_TIMESTAMP_MISSING", 502)
            except (WooCommerceConfigError, ValueError, TypeError, KeyError):
                audit(session, actor, store_id, product_id, old_price, new_price, "unverified")
                session.commit()
                fail("WOO_PRICE_WRITE_UNVERIFIED", 502)
            digest = hashlib.sha256(
                json.dumps(
                    evidence,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode()
            ).hexdigest()
            now = datetime.now(UTC)
            raw_id = uuid4()
            session.execute(
                raw.insert().values(
                    id=raw_id,
                    store_id=store_id,
                    woo_product_id=product_id,
                    sync_run_id=str(uuid4()),
                    payload_hash=digest,
                    raw_payload=evidence,
                    source_modified_at=values["source_modified_at"],
                    fetched_at=now,
                )
            )
            session.execute(
                products.update()
                .where(products.c.store_id == store_id, products.c.woo_product_id == product_id)
                .values(**values, raw_id=raw_id, last_synced_at=now)
            )
            audit(session, actor, store_id, product_id, old_price, new_price, "verified")
            session.commit()
            return {
                "price": desired,
                "currency": payload.currency,
                "changed": True,
                "upstream_acknowledged": acknowledged,
            }
    except SQLAlchemyError:
        # No database exception text or remote credentials in API/logs.
        log.warning("Woo price edit persistence error; remote_attempted=%s", attempted)
        fail("WOO_PRICE_WRITE_UNVERIFIED" if attempted else "WOO_PRICE_DB_NOT_WRITABLE", 503)
