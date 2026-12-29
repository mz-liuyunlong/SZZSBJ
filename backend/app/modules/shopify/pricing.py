"""Independent-site table. Only the explicit, scoped PUT may edit an online variant."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Path, Query, Request

from app.core.api import ApiError, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_permission
from app.db.session import get_session_factory
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.woocommerce_products.permissions import LISTING_VIEW, deny_scope
from app.modules.woocommerce_products.price_edit import PriceEditRequest
from app.modules.woocommerce_products.router import PRICE_EDIT_PERMISSION, CatalogReader

from . import catalog as view
from .client import Client, Rejected, check
from .contracts import PREFIX
from .operations import PRICE
from .router import writing
from .schema_0161 import catalog, stores

router = APIRouter(prefix="/api/shopify/products", tags=["Shopify"])
Number = Annotated[str, Path(pattern=r"^[1-9][0-9]{0,19}$")]
LIVE = """query($id:ID!,$pub:ID!){productVariant(id:$id){
 id sku price product{id status publishedOnPublication(publicationId:$pub)}}}"""


def scope(session, principal):
    # Catalog access does not confer permission to run Shopify tasks.
    if has_permission(principal, "*"):
        return None
    if not principal.user_id.isdecimal():
        deny_scope()
    refs = RbacRepository(session).resolve_business_scope(principal, scope_type="source_account")
    if "*" in refs:
        return None
    return {ref.removeprefix(PREFIX) for ref in refs if ref.startswith(PREFIX)}


def online(product):
    return product["status"] == "ACTIVE" and product["publishedOnPublication"] is True


def editable(store):
    return bool(
        store["enabled"]
        and store["last_test_code"] == "OK"
        and store["synced_at"]
        and store["shop_gid"]
        and store["publication"]
    )


@router.get("", operation_id="listShopifyProducts")
def listing(
    request: Request,
    principal: CatalogReader,
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(50, ge=1, le=1000),
    keyword: str = Query("", max_length=255),
    search_type: Literal["all", "name", "sku", "id"] = "all",
    status: Literal["all", "publish", "draft", "other"] = "all",
    sort_key: str = "createdAt",
    sort_order: Literal["ascend", "descend"] = "descend",
    brand: Annotated[list[str] | None, Query()] = None,
    link_status: Literal["all", "linked", "unlinked"] = "all",
) -> SuccessEnvelope[dict, None]:
    with get_session_factory()() as s:
        allowed = scope(s, principal)
        if allowed is not None and not allowed:
            deny_scope()
        rows = s.execute(
            sa.select(
                stores.c.id,
                stores.c.domain,
                stores.c.brand,
                stores.c.enabled,
                stores.c.last_test_code,
                stores.c.synced_at,
                stores.c.shop_gid,
                stores.c.publication,
            )
        ).mappings()
        shops = {r["id"]: r for r in rows if allowed is None or str(r["id"]) in allowed}
        items = []
        summary = dict(all=0, publish=0, draft=0, other=0)
        can_write = has_permission(principal, PRICE_EDIT_PERMISSION)
        accounts = None
        if not has_permission(principal, LISTING_VIEW):
            accounts = set()
        elif allowed is not None:
            accounts = RbacRepository(s).resolve_business_scope(
                principal, scope_type="source_account"
            )
        index = (
            view.listings(s, accounts)
            if any(x["synced_at"] for x in shops.values())
            else view.ListingIndex()
        )
        term = keyword.strip().casefold()
        brands = set()
        for shop in shops.values():
            if not shop["synced_at"]:
                continue
            for row in view.rows(s, shop, index, can_write and editable(shop)):
                brands.update(row["brands"])
                if brand and not set(brand).intersection(row["brands"] or ["missing"]):
                    continue
                if link_status != "all" and (link_status == "linked") != bool(row["sources"]):
                    continue
                fields = ("name", "sku", "id") if search_type == "all" else (search_type,)
                if term and not any(term in row[k].casefold() for k in fields):
                    if search_type != "all" or not any(
                        term in source[k].casefold()
                        for source in row["sources"]
                        for k in ("itemId", "storeName", "msku")
                        if source[k]
                    ):
                        continue
                summary["all"] += 1
                summary[row["status"]] += 1
                if status in ("all", row["status"]):
                    items.append(row)
        view.sort_rows(items, sort_key, sort_order)
        start = (page - 1) * page_size
        selected = items[start : start + page_size]
        for sid, shop in shops.items():
            group = [r for r in selected if r["storeId"] == str(sid)]
            if group:
                details = view.descriptions(s, shop, {r["id"] for r in group})
                for r in group:
                    r.update(details.get(r["id"]) or view.description(None))
        return success_response(
            request,
            data=dict(
                items=selected,
                total=len(items),
                summary=summary,
                stores=[dict(value=str(sid), label=shop["domain"]) for sid, shop in shops.items()],
                brands=sorted(brands),
            ),
            meta=None,
        )


@router.get("/description/{store_id}/{product_id}", operation_id="getShopifyProductDescription")
def description(
    request: Request, store_id: UUID, product_id: Number, principal: CatalogReader
) -> SuccessEnvelope[dict, None]:
    with get_session_factory()() as s:
        allowed = scope(s, principal)
        if allowed is not None and str(store_id) not in allowed:
            deny_scope()
        shop = (
            s.execute(sa.select(stores.c.id, stores.c.synced_at).where(stores.c.id == store_id))
            .mappings()
            .first()
        )
        if (
            not shop
            or not shop["synced_at"]
            or not (result := view.descriptions(s, shop, [product_id], False).get(product_id))
        ):
            raise ApiError(code="SHOPIFY_PRODUCT_NOT_FOUND", status_code=404)
        return success_response(request, data=result, meta=None)


def live(client, gid, vid, sku, price):
    v = client.api(LIVE, id=vid, pub=client.pub)["productVariant"]
    check(
        v
        and v["id"] == vid
        and v["product"]["id"] == gid
        and online(v["product"])
        and v["sku"] == sku
        and Decimal(v["price"]) == price,
        "SHOPIFY_PRICE_CHANGED_REFRESH",
    )


@router.put(
    "/{store_id}/{product_id}/variants/{variant_id}/price", operation_id="updateShopifyVariantPrice"
)
def edit(
    request: Request,
    store_id: UUID,
    product_id: Number,
    variant_id: Number,
    payload: PriceEditRequest,
    _: CatalogReader,
    principal: Annotated[Principal, Depends(require_permission(PRICE_EDIT_PERMISSION))],
) -> SuccessEnvelope[dict, None]:
    before, after = Decimal(payload.expected_price), Decimal(payload.price)
    if payload.currency != "USD" or after <= 0:
        raise ApiError(code="SHOPIFY_PRICE_INVALID", status_code=422)
    gid = "gid://shopify/Product/" + product_id
    vid = "gid://shopify/ProductVariant/" + variant_id
    with writing() as s:
        allowed = scope(s, principal)
        if allowed is not None and str(store_id) not in allowed:
            deny_scope()
        s.execute(sa.text("SET LOCAL lock_timeout='5s'"))
        check(
            s.scalar(
                sa.text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"),
                dict(key=PREFIX + str(store_id)),
            ),
            "SHOPIFY_BUSY",
        )
        store = (
            s.execute(sa.select(stores).filter_by(id=store_id).with_for_update())
            .mappings()
            .one_or_none()
        )
        check(store and editable(store), "SHOPIFY_DISABLED")
        where = sa.and_(
            catalog.c.store_id == store_id,
            catalog.c.gid == gid,
            catalog.c.seen_at == store["synced_at"],
        )
        p = s.scalar(sa.select(catalog.c.snapshot).where(where).with_for_update())
        check(p and p["id"] == gid and online(p), "SHOPIFY_PRICE_CHANGED_REFRESH")
        matches = [v for v in p["variants"] if v["id"] == vid]
        check(
            len(matches) == 1 and Decimal(matches[0]["price"]) == before,
            "SHOPIFY_PRICE_CHANGED_REFRESH",
        )
        v = matches[0]
        client = Client(store)
        check(
            all(store[k] == value for k, value in client.verify().items()),
            "SHOPIFY_IDENTITY_CHANGED",
        )
        live(client, gid, vid, v["sku"], before)
        changed = before != after
        value = format(after, ".2f")
        outcome = "verified"
        if changed:
            try:
                client.mutate(PRICE, id=gid, v=[dict(id=vid, price=value)])
                live(client, gid, vid, v["sku"], after)
            except Rejected:
                outcome = "rejected"
            except Exception:
                # Never replay an ambiguous remote write.
                outcome = "unverified"
            if outcome == "verified":
                v["price"] = value
                s.execute(catalog.update().where(where).values(snapshot=p))
            s.execute(
                sa.text(
                    "INSERT INTO biz_config_audit (id,actor,action,object_id) "
                    "VALUES (:id,:actor,:action,:obj)"
                ),
                dict(
                    id=uuid4(),
                    actor=principal.user_id,
                    action="shopify.price." + outcome,
                    obj=f"{store_id}:{product_id}:{variant_id}:{before}:{value}",
                ),
            )
    if outcome != "verified":
        raise ApiError(code="SHOPIFY_PRICE_" + outcome.upper(), status_code=409)
    return success_response(
        request, data=dict(price=value, currency="USD", changed=changed), meta=None
    )
