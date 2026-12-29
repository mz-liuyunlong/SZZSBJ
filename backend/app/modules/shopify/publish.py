"""One Shopify product per local SKU/title. Only marked drafts are resumable."""

import re
import time
import unicodedata
from collections import defaultdict
from decimal import Decimal
from html import escape
from uuid import uuid4

from app.modules.woocommerce_products.auto_publish_images import repair_candidates
from app.modules.woocommerce_products.auto_publish_policy import (
    BRAND,
    PublishPolicy,
    _candidate,
    normalize,
    valid_image,
    valid_item_id,
)

from . import operations as op
from .client import Rejected, check


def key(value):
    return " ".join(unicodedata.normalize("NFKC", normalize(value)).split())


def aliases(value):
    sku = key(value)
    return {sku, re.sub(r"[-_]\d+[a-z]+$", "", sku)} - {""}


def identity(p):
    ids = {key(p["handle"]).removeprefix("lyl-")}
    ids.update(key(t).removeprefix("wm-") for t in p["tags"])
    for variant in p["variants"]:
        ids.update(aliases(variant["sku"]))
    return ids | {"title:" + key(p["title"])}


def candidates(rows, stock):
    groups = defaultdict(list)
    for row in rows:
        if valid_item_id(row.item_id):
            groups[row.item_id].append(row)

    def rank(item):
        return max(stock.get((r.account_ref, r.store_id, item), 0) for r in groups[item])

    for item in sorted(groups, key=lambda i: (-rank(i), i)):
        group = groups[item]
        skus = {key(r.local_sku) for r in group if key(r.local_sku)}
        if not skus or skus & {"qh888", "xy2007"}:
            continue
        watch = {item}
        for r in group:
            watch.update(aliases(r.local_sku) | aliases(r.msku))
            watch.update("title:" + key(t) for t in (r.title, r.alternate_title) if key(t))
        plan = _candidate(item, group, PublishPolicy())
        yield plan, sorted(skus)[0].upper(), watch, len(skus) > 1


def available(client, plan, watch, own):
    keys = sorted(k for k in watch if not k.startswith("title:"))
    check(len(keys) <= 60 and all(re.fullmatch(r"[\w./+ -]{1,100}", k) for k in keys), "SKU_REVIEW")
    item = plan.item_id
    data = client.api(
        op.DUP,
        sku=" OR ".join("sku:" + op.quoted(k) for k in keys),
        title="title:" + op.quoted(plan.listing.title),
        h={"handle": "lyl-" + item},
    )
    check(
        not data["productByIdentifier"] or data["productByIdentifier"]["id"] == own, "HANDLE_EXISTS"
    )
    for name in ("products", "productVariants"):
        check(not data[name]["pageInfo"]["hasNextPage"], "IDENTITY_REVIEW")
    check(
        not any(
            p["id"] != own and "title:" + key(p["title"]) in watch
            for p in data["products"]["nodes"]
        ),
        "TITLE_EXISTS",
    )
    check(
        not any(
            v["product"]["id"] != own and aliases(v["sku"]) & watch
            for v in data["productVariants"]["nodes"]
        ),
        "SKU_EXISTS",
    )
    check(not any(p["id"] != own for p in client.products("tag:wm-" + item)), "ITEM_EXISTS")


def ready(product):
    return any(m["status"] == "READY" and m.get("image") for m in product["media"]["nodes"])


def images(client, read, product, urls):
    def attach(batch):
        nonlocal product
        if batch:
            try:
                client.mutate(
                    op.MEDIA,
                    p={"id": product["id"]},
                    m=[dict(originalSource=u, mediaContentType="IMAGE") for u in batch],
                )
            except Rejected:
                return False
        for _ in range(12):
            time.sleep(2)
            product = read()
            media = product["media"]["nodes"]
            if media and all(m["status"] in ("READY", "FAILED") for m in media):
                return ready(product)
        check(False, "MEDIA_PENDING")

    if attach([] if product["media"]["nodes"] else urls[:8]):
        return
    for batch in repair_candidates(urls, urls[:8], client.guard):
        if attach(batch):
            return
    check(False, "IMAGE_FAILED")


def publish(client, plan, sku, watch, previous, save):
    item = plan.item_id
    source = plan.listing
    gid = previous and previous["gid"]
    marker = previous and previous["marker"]
    if marker:
        check(previous["price"] == plan.retail and previous["sku"] == sku, "SOURCE_CHANGED")
        if not gid:
            found = list(client.products("tag:" + marker))
            check(len(found) == 1 and marker in found[0]["tags"], "UNKNOWN_CREATE")
            gid = found[0]["id"]
    available(client, plan, watch, gid)
    if not marker:
        marker = "erp-" + uuid4().hex
        save("SUBMITTING", marker, None)
        result = client.mutate(
            op.CREATE,
            p=dict(
                title=source.title,
                handle="lyl-" + item,
                descriptionHtml="".join("<p>" + escape(v) + "</p>" for v in source.features),
                vendor=BRAND,
                status="DRAFT",
                tags=[marker, "wm-" + item],
            ),
        )
        gid = result["product"]["id"]
        save("DRAFT", marker, gid)

    def read(draft=True):
        p = client.api(op.GET, id=gid, pub=client.pub)["product"]
        check(
            p
            and p["id"] == gid
            and marker in p["tags"]
            and "wm-" + item in p["tags"]
            and p["handle"] == "lyl-" + item
            and key(p["title"]) == key(source.title)
            and len(p["variants"]["nodes"]) == 1
            and not p["media"]["pageInfo"]["hasNextPage"],
            "OWNERSHIP_REVIEW",
        )
        if draft:
            check(p["status"] == "DRAFT" and not p["publishedOnPublication"], "NOT_OWN_DRAFT")
        return p

    def priced(p):
        variant = p["variants"]["nodes"][0]
        return variant["sku"] == sku and Decimal(variant["price"]) == plan.retail

    p = read(False)
    if p["status"] == "DRAFT" and not p["publishedOnPublication"]:
        variant = p["variants"]["nodes"][0]
        if not priced(p):
            check(not variant["sku"] and not Decimal(variant["price"]), "PRICE_REVIEW")
            client.mutate(
                op.PRICE,
                id=gid,
                v=[dict(id=variant["id"], price=str(plan.retail), inventoryItem={"sku": sku})],
            )
        if not ready(p):
            images(client, read, p, [u for u in source.images if valid_image(u)])
        available(client, plan, watch, gid)
        p = read()
        check(priced(p) and ready(p), "DRAFT_REVIEW")
        client.mutate(op.ACTIVE, p={"id": gid, "status": "ACTIVE"})
        p = read(False)
    check(p["status"] == "ACTIVE" and priced(p) and ready(p), "PRODUCT_REVIEW")
    if not p["publishedOnPublication"]:
        client.mutate(op.PUBLISH, id=gid, pub=client.pub)
        p = read(False)
    check(
        p["status"] == "ACTIVE" and p["publishedOnPublication"] and priced(p) and ready(p),
        "PUBLISH_REVIEW",
    )
    save("VERIFIED", marker, gid, snapshot={**p, "variants": p["variants"]["nodes"]})
