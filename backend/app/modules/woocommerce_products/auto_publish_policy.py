"""Pure policy for per-site WooCommerce publishing.

Only missing (site, Item ID) pairs can be created. Existing products and
uncertain submissions remain protected in their original site.
"""

from __future__ import annotations

import html
import re
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal
from urllib.parse import urlsplit

SITE_BRANDS = {
    "aqdmz.com": "AQDMZ",
    "buhelor.com": "BUHELOR",
    "hijunmi.com": "Rinima",
    "indigywve.com": "indigywve",
    "llsngfown.com": "llsngfown",
    # lylhzrmdgc.com now resolves to Shopify. Do not send Woo credentials there.
    "nytyu.com": "NYTYU",
    "stlrmhawer.com": "stlrmhawer",
}
BRAND = "LYLHZRMDGC"
extra_site: ContextVar[str | None] = ContextVar("verified_woo_site", default=None)


def bindable(host):
    return bool(
        host
        and host not in SITE_BRANDS
        and host not in ("lylhzrmdgc.com", "www.lylhzrmdgc.com")
        and not host.endswith(".myshopify.com")
    )


def authorized_sites():
    host = extra_site.get()
    return {**SITE_BRANDS, host: BRAND} if host else SITE_BRANDS


MARKER = "szzsbj_all8_site_unique_item_id_v2"
LEGACY_MARKERS = frozenset(
    {
        MARKER,
        "szzsbj_all8_global_unique_item_id_v1",
        "szzsbj_all8_sales_item_id_v4",
        "szzsbj_all8_sales_item_id_v2",
        "szzsbj_all8_public_catalog_item_id_v1",
        "szzsbj_woo_new_item_v6",
    }
)
CENT = Decimal("0.01")
MAX_PRICE = Decimal("1000000")


def normalize(value: str | None) -> str:
    return html.unescape(value or "").strip().casefold()


def valid_item_id(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9]{5,30}", value) is not None


def valid_price(value: object) -> Decimal | None:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and 0 < result < MAX_PRICE else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def valid_image(value: str) -> bool:
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        return bool(
            url.scheme == "https"
            and (host == "walmartimages.com" or host.endswith(".walmartimages.com"))
            and url.username is None
            and url.password is None
            and url.port in (None, 443)
            and url.path
        )
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True, slots=True)
class PublishPolicy:
    enabled: bool = True
    price_mode: Literal["original", "fixed", "percent"] = "fixed"
    price_markup: Decimal = Decimal("2.00")
    retry_enabled: bool = True
    retry_limit: int = 3

    def __post_init__(self) -> None:
        if self.price_mode not in ("original", "fixed", "percent"):
            raise ValueError("WOO_PRICE_MODE_INVALID")
        if not self.price_markup.is_finite() or not 0 <= self.price_markup < MAX_PRICE:
            raise ValueError("WOO_MARKUP_INVALID")
        if not 0 <= self.retry_limit <= 20:
            raise ValueError("WOO_RETRY_LIMIT_INVALID")

    def retail(self, source_price: Decimal) -> Decimal:
        if valid_price(source_price) is None:
            raise ValueError("WOO_SOURCE_PRICE_INVALID")
        result = source_price
        if self.price_mode == "fixed":
            result += self.price_markup
        elif self.price_mode == "percent":
            result *= Decimal(1) + self.price_markup / Decimal(100)
        result = result.quantize(CENT, rounding=ROUND_HALF_UP)
        if valid_price(result) is None:
            raise ValueError("WOO_RETAIL_PRICE_INVALID")
        return result


@dataclass(frozen=True, slots=True)
class Listing:
    item_id: str
    account_ref: str
    store_id: str
    title: str
    price: Decimal | None
    currency: str | None
    images: tuple[str, ...] = ()
    features: tuple[str, ...] = ()
    msku: str | None = None
    local_sku: str | None = None
    alternate_title: str | None = None


@dataclass(frozen=True, slots=True)
class RemoteProduct:
    product_id: int
    sku: str | None
    title: str
    status: str
    # Only audited mapping rows and recognized historical Item-ID metadata.
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Decision:
    item_id: str
    status: str
    site: str | None = None
    listing: Listing | None = None
    retail: Decimal | None = None
    product_id: int | None = None


def _candidate(item_id: str, rows: list[Listing], policy: PublishPolicy) -> Decision:
    if not policy.enabled:
        return Decision(item_id, "DISABLED")
    prices = {
        price
        for row in rows
        if row.currency == "USD" and (price := valid_price(row.price)) is not None
    }
    if len(prices) != 1:
        return Decision(item_id, "PRICE_CONFLICT" if prices else "PRICE_MISSING")
    source_price = next(iter(prices))
    eligible = [
        row
        for row in rows
        if row.currency == "USD"
        and valid_price(row.price) == source_price
        and row.title.strip()
        and any(valid_image(image) for image in row.images)
    ]
    if not eligible:
        return Decision(item_id, "TITLE_OR_IMAGE_MISSING")
    row = min(
        eligible,
        key=lambda x: (
            -sum(valid_image(v) for v in x.images),
            -len(x.features),
            x.account_ref,
            x.store_id,
            x.title,
        ),
    )
    try:
        price = policy.retail(source_price)
    except ValueError:
        return Decision(item_id, "RETAIL_PRICE_INVALID")
    return Decision(item_id, "READY", listing=row, retail=price)


def make_plan(
    listings: list[Listing],
    remote: dict[str, list[RemoteProduct]],
    policy: PublishPolicy,
    pending_pairs: frozenset[tuple[str, str]] = frozenset(),
    *,
    expected_sites: frozenset[str] = frozenset(SITE_BRANDS),
) -> list[Decision]:
    """Plan every unique Item ID against the requested complete catalogs.

    Existing or ambiguous evidence on one site cannot block another site.
    Legacy titles and MSKUs remain review evidence, not a verified identity.
    The caller holds the global publisher lock and rechecks the target site.
    """
    if (
        not expected_sites
        or not expected_sites.issubset(authorized_sites())
        or set(remote) != expected_sites
    ):
        raise ValueError("WOO_GLOBAL_SCAN_INCOMPLETE")
    grouped: dict[str, list[Listing]] = defaultdict(list)
    aliases: dict[str, set[str]] = defaultdict(set)
    titles: dict[str, set[str]] = defaultdict(set)
    for row in listings:
        if not valid_item_id(row.item_id):
            continue
        grouped[row.item_id].append(row)
        for sku in (row.msku, row.local_sku):
            if key := normalize(sku):
                aliases[key].add(row.item_id)
        for title in (row.title, row.alternate_title):
            if key := normalize(title):
                titles[key].add(row.item_id)
    if not grouped:
        raise ValueError("WOO_SOURCE_EMPTY")

    candidates = {
        item_id: _candidate(item_id, rows, policy) for item_id, rows in sorted(grouped.items())
    }
    result: list[Decision] = []
    for host in sorted(expected_sites):
        exact: dict[str, list[RemoteProduct]] = defaultdict(list)
        ambiguous: set[str] = set()
        seen: set[int] = set()
        for product in remote[host]:
            if product.product_id <= 0 or product.product_id in seen:
                raise ValueError("WOO_REMOTE_ID_INVALID")
            seen.add(product.product_id)
            ids = {value for value in product.evidence_ids if valid_item_id(value)}
            sku = (product.sku or "").strip()
            if valid_item_id(sku):
                ids.add(sku)
            if len(ids) > 1:
                ambiguous.update(ids)
            elif ids:
                exact[next(iter(ids))].append(product)
            else:
                ambiguous.update(aliases.get(normalize(sku), ()))
                ambiguous.update(titles.get(normalize(product.title), ()))

        for item_id, candidate in candidates.items():
            if item_id in ambiguous:
                result.append(Decision(item_id, "IDENTITY_REVIEW", host))
                continue
            if locations := exact.get(item_id):
                product = min(locations, key=lambda p: p.product_id)
                state = (
                    "EXISTING_MULTIPLE"
                    if len(locations) > 1
                    else "EXISTING"
                    if product.status == "publish"
                    else "EXISTING_UNPUBLISHED"
                )
                result.append(Decision(item_id, state, host, product_id=product.product_id))
                continue
            if (host, item_id) in pending_pairs:
                result.append(Decision(item_id, "RECONCILE_PENDING", host))
                continue
            result.append(replace(candidate, site=host))
    return result


def product_payload(decision: Decision, brand_id: int, category_id: int) -> dict:
    """Construct a create-only payload. Existing products are never updated."""
    if (
        decision.status != "READY"
        or decision.site not in authorized_sites()
        or decision.listing is None
        or decision.retail is None
        or decision.item_id != decision.listing.item_id
        or type(brand_id) is not int
        or brand_id <= 0
        or type(category_id) is not int
        or category_id <= 0
        or valid_price(decision.retail) is None
    ):
        raise ValueError("WOO_CREATE_PLAN_INVALID")
    row = decision.listing
    images = list(dict.fromkeys(v for v in row.images if valid_image(v)))[:8]
    if not images or not row.title.strip():
        raise ValueError("WOO_CREATE_PLAN_INVALID")
    features = [
        html.escape(v.strip())
        for v in row.features
        if v.strip() and not re.match(r"^\s*brand\s*:", v, re.I)
    ]
    description = "<ul>" + "".join(f"<li>{v}</li>" for v in features) + "</ul>" if features else ""
    return {
        "name": row.title.strip(),
        "sku": decision.item_id,
        "type": "simple",
        "status": "publish",
        "catalog_visibility": "visible",
        "regular_price": str(decision.retail),
        "sale_price": "",
        # Owner-approved fulfillment rule: no Walmart inventory filter.
        "manage_stock": False,
        "stock_status": "instock",
        "backorders": "no",
        "brands": [{"id": brand_id}],
        "categories": [{"id": category_id}],
        "description": description,
        "short_description": description,
        "images": [{"src": v} for v in images],
        "meta_data": [{"key": MARKER, "value": decision.item_id}],
    }
