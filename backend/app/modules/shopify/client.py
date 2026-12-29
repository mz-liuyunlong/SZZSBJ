"""Pinned Shopify Admin API transport. Never redirect or replay a mutation."""

import json
import re
import time
from http.client import HTTPException
from urllib.parse import urlencode

from app.modules.woocommerce_config.client import (
    ProbeFailure,
    _PinnedHTTPSConnection,
    _resolve_public_ips,
)
from app.modules.woocommerce_config.service import _decrypt

from .operations import DETAILS, VARIANT_FIELDS

ENDPOINT = "/admin/api/2026-10/graphql.json"
HOST_PATTERN = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.myshopify\.com"
LIMIT = 8 * 1024 * 1024
INFO = """query {shop{id myshopifyDomain primaryDomain{host} currencyCode}
 currentAppInstallation{accessScopes{handle}}}"""
PUBS = """query($c:String){publications(first:50,after:$c){
 nodes{id autoPublish catalog{title}} pageInfo{hasNextPage endCursor}}}"""
PRODUCTS = (
    """query($c:String,$pub:ID!,$q:String){products(first:10,after:$c,query:$q){
 nodes{id title handle tags status """
    + DETAILS
    + """ publishedOnPublication(publicationId:$pub)
 variants(first:5){nodes{"""
    + VARIANT_FIELDS
    + """} pageInfo{hasNextPage endCursor}}
 media(first:10){nodes{id status ... on MediaImage{image{url}}} pageInfo{hasNextPage endCursor}}}
 pageInfo{hasNextPage endCursor}}}"""
)
VARIANTS = (
    """query($c:String,$id:ID!){product(id:$id){variants(first:100,after:$c){
 nodes{"""
    + VARIANT_FIELDS
    + """} pageInfo{hasNextPage endCursor}}}}"""
)
MEDIA_PAGE = """query($c:String,$id:ID!){product(id:$id){media(first:100,after:$c){
 nodes{id status ... on MediaImage{image{url}}} pageInfo{hasNextPage endCursor}}}}"""
COUNTS = """query {productsCount(limit:null){count precision}
 productVariantsCount(limit:null){count precision}}"""


class Fault(Exception):
    """Only constant, non-sensitive codes may leave the adapter."""


class Rejected(Fault):
    pass


def check(condition, code):
    if not condition:
        raise Fault(code)


def _is_online_store(publication):
    title = ((publication.get("catalog") or {}).get("title") or "").strip().lower()
    if title == "online store":
        return True
    match = re.fullmatch(r"channel catalog ([0-9]+) for online store", title)
    if not match:
        return False
    check(publication["id"] == f"gid://shopify/Publication/{match[1]}", "SHOPIFY_CHANNEL_UNSAFE")
    return True


class Client:
    def __init__(self, row, guard=lambda: None):
        self.host = row["host"]
        self.row = row
        self.guard = guard
        self.expires = 0
        self.pub = row["publication"]
        check(re.fullmatch(HOST_PATTERN, self.host), "SHOPIFY_HOST_INVALID")

    def post(self, path, body, headers):
        try:
            ip = _resolve_public_ips(self.host)[0]
            conn = _PinnedHTTPSConnection(self.host, ip)
            try:
                conn.request("POST", path, body, headers)
                res = conn.getresponse()
                check(
                    res.status == 200,
                    "SHOPIFY_AUTH_FAILED" if res.status in (401, 403) else "SHOPIFY_HTTP_ERROR",
                )
                data = res.read(LIMIT + 1)
                check(len(data) <= LIMIT, "SHOPIFY_RESPONSE_LIMIT")
                return json.loads(data)
            finally:
                conn.close()
        except (ProbeFailure, HTTPException, OSError, ValueError):
            raise Fault("SHOPIFY_CONNECTION_FAILED") from None

    def api(self, query, **variables):
        self.guard()
        if time.monotonic() >= self.expires:
            body = urlencode(
                dict(
                    grant_type="client_credentials",
                    client_id=_decrypt(self.row["client_cipher"]),
                    client_secret=_decrypt(self.row["secret_cipher"]),
                )
            )
            auth = self.post(
                "/admin/oauth/access_token",
                body,
                {"Content-Type": "application/x-www-form-urlencoded"},
            )
            self.token = auth["access_token"]
            self.expires = time.monotonic() + int(auth["expires_in"]) - 90
        result = self.post(
            ENDPOINT,
            json.dumps(dict(query=query, variables=variables)),
            {"Content-Type": "application/json", "X-Shopify-Access-Token": self.token},
        )
        check(not result.get("errors") and result.get("data"), "SHOPIFY_GRAPHQL_ERROR")
        throttle = result.get("extensions", {}).get("cost", {}).get("throttleStatus", {})
        if throttle.get("currentlyAvailable", 1000) < 500:
            time.sleep(min(10, 500 / max(1, throttle.get("restoreRate", 50))))
        return result["data"]

    def mutate(self, query, **variables):
        result = next(iter(self.api(query, **variables).values()))
        if result["userErrors"]:
            raise Rejected("SHOPIFY_MUTATION_REJECTED")
        return result

    def pages(self, query, key, *, cursor=None, **variables):
        seen = {cursor}
        while True:
            data = self.api(query, c=cursor, **variables)
            page = (data["product"] if key in ("variants", "media") else data)[key]
            yield from page["nodes"]
            info = page["pageInfo"]
            if not info["hasNextPage"]:
                return
            cursor = info["endCursor"]
            check(cursor and cursor not in seen, "SHOPIFY_CURSOR_INVALID")
            seen.add(cursor)

    def verify(self):
        data = self.api(INFO)
        shop = data["shop"]
        domain = shop["primaryDomain"]["host"]
        check(
            shop["myshopifyDomain"] == self.host
            and shop["currencyCode"] == "USD"
            and self.row["shop_gid"] in (None, shop["id"]),
            "SHOPIFY_IDENTITY_INVALID",
        )
        scopes = {s["handle"] for s in data["currentAppInstallation"]["accessScopes"]}
        check({"write_products", "write_publications"} <= scopes, "SHOPIFY_SCOPE_REQUIRED")
        pubs = list(self.pages(PUBS, "publications"))
        online = [p["id"] for p in pubs if _is_online_store(p)]
        check(
            len(online) == 1 and not any(p["autoPublish"] for p in pubs), "SHOPIFY_CHANNEL_UNSAFE"
        )
        self.pub = online[0]
        return dict(domain=domain, shop_gid=shop["id"], publication=self.pub)

    def products(self, q=None):
        for product in self.pages(PRODUCTS, "products", pub=self.pub, q=q):
            for field, query in (("variants", VARIANTS), ("media", MEDIA_PAGE)):
                connection = product[field]
                info = connection["pageInfo"]
                if info["hasNextPage"]:
                    check(bool(info["endCursor"]), "SHOPIFY_CURSOR_INVALID")
                    connection["nodes"].extend(
                        self.pages(query, field, cursor=info["endCursor"], id=product["id"])
                    )
                    connection["pageInfo"] = {"hasNextPage": False}
            product["variants"] = product["variants"]["nodes"]
            yield product

    def counts(self):
        data = self.api(COUNTS)
        check(all(v["precision"] == "EXACT" for v in data.values()), "SHOPIFY_COUNT_INEXACT")
        return data["productsCount"]["count"], data["productVariantsCount"]["count"]

    def scan(self):
        before = self.counts()
        rows = list(self.products())
        ids = [v["id"] for p in rows for v in p["variants"]]
        check(
            before == self.counts() == (len(rows), len(ids))
            and len({p["id"] for p in rows}) == len(rows)
            and len(set(ids)) == len(ids),
            "SHOPIFY_SCAN_INCOMPLETE",
        )
        return rows
