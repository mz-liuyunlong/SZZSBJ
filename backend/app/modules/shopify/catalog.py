"""Read-only Shopify catalog enrichment. Never infer publish claims from these matches."""

from collections import defaultdict
from decimal import Decimal
from urllib.parse import quote

import sqlalchemy as sa

from app.modules.data_pages.models import ListingManagementCurrentMart, WalmartListingDimension
from app.modules.woocommerce_products.auto_publish_policy import valid_item_id
from app.modules.woocommerce_products.description_fields import bullets, description_payload
from app.modules.woocommerce_products.service import _linked_listing_fields, listing_projection

from .publish import aliases, key
from .schema_0161 import catalog, claims


class ListingIndex:
    def __init__(self):
        self.items = defaultdict(list)
        self.exact = defaultdict(set)
        self.local = defaultdict(set)

    def add(self, row):
        item = row["item_id"]
        if not valid_item_id(item):
            return
        source = _linked_listing_fields(row)
        source["msku"] = source["msku"] or row["msku"]
        source["brand"] = source["brand"] or row["brand"]
        self.items[item].append(
            dict(
                account=row["source_account_ref"],
                storeId=row["store_id"],
                storeName=row["store_name"] or row["store_id"],
                itemId=item,
                url="https://www.walmart.com/ip/" + item,
                **source,
            )
        )
        if source["msku"]:
            self.exact[key(source["msku"])].add(item)
        if row["local_sku"]:
            self.local[key(row["local_sku"])].add(item)

    def match(self, p, sku, claim):
        code = key(sku)
        ids = set()
        if len(p["variants"]) == 1:
            if claim:
                ids.add(claim)
            for token, prefix in [(p["handle"], "lyl-"), *((t, "wm-") for t in p.get("tags", []))]:
                value = key(token)
                if value.startswith(prefix) and valid_item_id(value[len(prefix) :]):
                    ids.add(value[len(prefix) :])
        if code in self.items:
            ids.add(code)
        if not ids and code:
            ids = self.exact.get(code) or self.local.get(code) or set()
            if not ids and len(p["variants"]) == 1:
                ids = set().union(*(self.local.get(a, set()) for a in aliases(code)))
        if len(ids) > 1:
            return [], "SHOPIFY_IDENTITY_REVIEW"
        if ids:
            sources = self.items.get(next(iter(ids)))
            if sources:
                return sources, None
        return [], "SKU_NOT_FOUND_IN_LISTING" if code or ids else "SKU_EMPTY"


def listings(session, accounts):
    index = ListingIndex()
    if accounts is not None and not accounts:
        return index
    wm = WalmartListingDimension.__table__
    mart = ListingManagementCurrentMart.__table__
    identity = sa.and_(
        *(wm.c[k] == mart.c[k] for k in ("source_account_ref", "store_id", "item_id"))
    )
    stmt = listing_projection(
        wm,
        identity,
        wm.c.source_account_ref,
        wm.c.store_id,
        wm.c.store_name,
        wm.c.item_id,
        wm.c.msku,
        wm.c.brand,
        sa.func.coalesce(mart.c.local_sku, wm.c.local_sku).label("local_sku"),
    ).order_by(wm.c.source_account_ref, wm.c.store_id, wm.c.item_id)
    if accounts is not None:
        stmt = stmt.where(wm.c.source_account_ref.in_(accounts))
    for row in session.execute(stmt).mappings():
        index.add(row)
    return index


def stock(v):
    tracked = (v.get("inventoryItem") or {}).get("tracked")
    qty = v.get("inventoryQuantity") if tracked is True else None
    state = "unknown"
    if qty is not None:
        state = (
            "instock"
            if qty > 0
            else "onbackorder"
            if v.get("inventoryPolicy") == "CONTINUE"
            else "outofstock"
        )
    return dict(manageStock=tracked, stockStatus=state, stockQuantity=qty)


def images(p, v):
    urls = {}

    def add(image):
        url = (image or {}).get("url")
        if url and url.startswith("https://"):
            urls[url] = None

    add(v.get("image"))
    media = p.get("media") or {}
    for node in media.get("nodes", []):
        if node.get("status") == "READY":
            add(node.get("image"))
    return dict(imageUrl=next(iter(urls), None), images=len(urls) if "pageInfo" in media else None)


def description(html, preview=True):
    result = description_payload(None, html, preview=preview)
    if not result["points"] and html and len(bullets(html)) == 5:
        # Shopify publishes the five features as separate paragraphs.
        parsed = description_payload(html, None, preview=preview)
        result["points"] = parsed["points"]
        if preview:
            result["pointCount"] = parsed["pointCount"]
    return result


def rows(session, shop, index, can_edit):
    sid = shop["id"]
    stmt = (
        sa.select(
            catalog.c.gid,
            catalog.c.snapshot.op("-")(sa.literal("descriptionHtml", sa.Text)),
            claims.c.item_id,
        )
        .select_from(
            catalog.outerjoin(
                claims,
                sa.and_(
                    claims.c.store_id == catalog.c.store_id,
                    claims.c.gid == catalog.c.gid,
                    claims.c.state == "VERIFIED",
                ),
            )
        )
        .where(catalog.c.store_id == sid, catalog.c.seen_at == shop["synced_at"])
    )
    for gid, p, claim in session.execute(stmt):
        vendor = (p.get("vendor", shop["brand"]) or "").strip()
        state = (
            "publish"
            if p["status"] == "ACTIVE" and p["publishedOnPublication"] is True
            else "draft"
            if p["status"] == "DRAFT"
            else "other"
        )
        for v in p["variants"]:
            sku = v.get("sku") or ""
            sources, reason = index.match(p, sku, claim)
            yield dict(
                id=gid.split("/")[-1],
                name=p["title"],
                sku=sku,
                variantId=v["id"].split("/")[-1],
                platform="shopify",
                storeId=str(sid),
                store=shop["domain"],
                brands=[vendor] if vendor else [],
                status=state,
                price=v["price"],
                currency="USD",
                regularPrice=v.get("compareAtPrice") or "",
                lastSyncedAt=shop["synced_at"].isoformat(),
                url=f"https://{shop['domain']}/products/{quote(p['handle'], safe='')}"
                if state == "publish" and p["handle"]
                else "",
                canEditPrice=can_edit and state == "publish",
                createdAt=p.get("createdAt") or "",
                listedAt=p.get("publishedAt"),
                sources=sources,
                linkReason=reason,
                **images(p, v),
                **stock(v),
            )


def sort_rows(items, field, order):
    def value(r):
        if field == "price":
            return Decimal(r["price"])
        if field == "brand":
            return next(iter(r["brands"]), None)
        if field == "stock":
            return r["stockQuantity"]
        if field == "id":
            return int(r["id"])
        return (
            r[field]
            if field in ("images", "name", "sku", "store", "status", "listedAt", "createdAt")
            else r["createdAt"]
        )

    items.sort(
        key=lambda r: (
            (value(r), r["storeId"], r["id"], r["variantId"]) if value(r) is not None else ()
        ),
        reverse=order == "descend",
    )
    items.sort(key=lambda r: value(r) is None)


def descriptions(session, shop, ids, preview=True):
    stmt = sa.select(catalog.c.gid, catalog.c.snapshot["descriptionHtml"].astext).where(
        catalog.c.store_id == shop["id"],
        catalog.c.seen_at == shop["synced_at"],
        catalog.c.gid.in_(["gid://shopify/Product/" + pid for pid in ids]),
    )
    return {gid.split("/")[-1]: description(html, preview) for gid, html in session.execute(stmt)}
