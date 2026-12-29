"""Independent-site table. Only the explicit, scoped PUT may edit an online variant."""

from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Path, Query, Request

from app.core.api import ApiError, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_permission
from app.db.session import get_session_factory
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.woocommerce_products.permissions import deny_scope
from app.modules.woocommerce_products.price_edit import PriceEditRequest
from app.modules.woocommerce_products.router import PRICE_EDIT_PERMISSION, CatalogReader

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
        for sid, shop in shops.items():
            if not shop["synced_at"]:
                continue
            # Project only the fields used by the table, one row per variant.
            result = s.execute(
                sa.text("""
                SELECT split_part(gid,'/',5) AS pid, snapshot->>'title' AS title,
                    snapshot->>'handle' AS handle, snapshot->>'status' AS status,
                    snapshot->'publishedOnPublication' AS published,
                    split_part(v->>'id','/',5) AS vid, v->>'sku' AS sku, v->>'price' AS price
                FROM dim_shopify_products
                CROSS JOIN LATERAL jsonb_array_elements(snapshot->'variants') AS v
                WHERE store_id=:sid AND seen_at=:stamp
            """),
                dict(sid=sid, stamp=shop["synced_at"]),
            ).mappings()
            for p in result:
                fields = dict(name=p.title, sku=p.sku or "", id=p.pid)
                if keyword and not any(
                    keyword.casefold() in x.casefold()
                    for x in (fields.values() if search_type == "all" else [fields[search_type]])
                ):
                    continue
                state = (
                    "publish"
                    if p.status == "ACTIVE" and p.published is True
                    else "draft"
                    if p.status == "DRAFT"
                    else "other"
                )
                summary["all"] += 1
                summary[state] += 1
                if status not in ("all", state):
                    continue
                items.append(
                    dict(
                        **fields,
                        variantId=p.vid,
                        platform="shopify",
                        storeId=str(sid),
                        store=shop["domain"],
                        brands=[shop["brand"]],
                        status=state,
                        price=p.price,
                        currency="USD",
                        regularPrice="",
                        lastSyncedAt=shop["synced_at"].isoformat(),
                        url=f"https://{shop['domain']}/products/{quote(p.handle, safe='')}"
                        if state == "publish" and p.handle
                        else "",
                        canEditPrice=can_write and editable(shop) and state == "publish",
                    )
                )

        def order(r):
            key = (
                Decimal(r["price"])
                if sort_key == "price"
                else r.get(sort_key)
                if sort_key in ("name", "sku", "store", "status")
                else int(r["id"])
            )
            return key, r["storeId"], r["variantId"]

        items.sort(key=order, reverse=sort_order == "descend")
        start = (page - 1) * page_size
        return success_response(
            request,
            data=dict(
                items=items[start : start + page_size],
                total=len(items),
                summary=summary,
                stores=[],
                brands=[],
            ),
            meta=None,
        )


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
