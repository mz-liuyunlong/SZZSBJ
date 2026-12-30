"""Two approved offer feeds. Never issue item/content maintenance or inventory writes."""

import base64
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import urlsplit

from app.integrations.walmart.gateway import Actor

from .service import dimension_inches, pack_count


class Stop(Exception):
    """Business validation failed before a write."""


class Later(Exception):
    """Read side may still be eventually consistent."""


class Exists(Exception):
    """Existing offer is never adopted."""


class Unknown(Exception):
    """Missing authoritative write receipt."""


class Rejected(Exception):
    """Confirmed final item-level rejection."""


def ensure(ok, message):
    if not ok:
        raise Stop(message)


def convert(value, div, digits):
    return float((Decimal(value) / Decimal(div)).quantize(Decimal(digits), rounding=ROUND_HALF_UP))


def pack_fields(job, item):
    s = job.snapshot
    title = s["title"]
    brand = s["brand"]
    url = urlsplit(s["image"] or "")
    ensure(
        title
        and len(title) <= 199
        and item.get("productName") == title
        and brand
        and brand.strip(),
        "源标题或品牌缺失、与原链接不符",
    )
    ensure(
        url.scheme == "https"
        and (url.hostname or "").endswith(".walmartimages.com")
        and url.path
        and not url.username
        and not url.password
        and len(s["image"]) <= 2500,
        "请核对源商品主图",
    )
    ensure(not item.get("brand") or item["brand"] == brand, "原链接品牌不一致")
    kind = item.get("productType")
    ensure(
        kind
        and item.get("condition") == "New"
        and item.get("wpid")
        and item.get("mart") == "WALMART_US",
        "只支持已核实的美国站新品",
    )
    variant = item.get("variantGroupInfo") or {}
    attrs = variant.get("groupingAttributes") or []
    ensure(not item.get("variantGroupId") or attrs, "缺少变体属性")
    count = pack_count(title)
    ensure(not count or job.quantity == count, "净含量与标题件数冲突")
    for attr in attrs:
        if attr.get("name") == "count_per_pack":
            ensure(str(attr.get("value")) == str(job.quantity), "净含量与变体件数冲突")
    g, length, w, h = s["measures"]
    each = dict(
        eachDepth=dimension_inches(length),
        eachWidth=dimension_inches(w),
        eachHeight=dimension_inches(h),
        eachWeight=convert(g, "453.59237", "0.0001"),
    )
    weight = convert(g, "453.59237", "0.001")
    ensure(min(*each.values(), weight) > 0, "包装尺寸或毛重无效")
    common = dict(
        sku=job.msku,
        price=float(job.price),
        productIdentifiers=dict(productIdType="GTIN", productId=job.gtin),
    )
    visible = {
        kind: dict(
            productName=title,
            brand=brand,
            mainImageUrl=s["image"],
            condition="New",
            isProp65WarningRequired="No",
            netContent=dict(productNetContentUnit="Count", productNetContentMeasure=job.quantity),
        )
    }
    order = dict(
        **common,
        stateRestrictions=[dict(stateRestrictionsText="None")],
        electronicsIndicator="No",
        batteryTechnologyType="Does Not Contain a Battery",
        isChemical="No",
        isAerosol="No",
        isPesticide="No",
        thirdPartyProductFulfillmentType=["Walmart Fulfilled"],
    )
    trade = dict(sku=job.msku, countryOfOriginAssembly=["CN - China"], each=each)
    return dict(**common, condition="New", ShippingWeight=weight), dict(
        Visible=visible, Orderable=order, TradeItem=trade
    )


def feed(phase, row):
    kind, root, version = (
        ("MP_ITEM_MATCH", "MPItem", "5.0.20260607-22_38_54-api")
        if phase == "match"
        else ("OMNI_WFS", "SupplierItem", "5.0.20260829-12_49_39-api")
    )
    doc = {
        root + "FeedHeader": dict(businessUnit="WALMART_US", locale="en", version=version),
        root: [row],
    }
    raw = json.dumps(doc, separators=(",", ":")).encode()
    return (
        "feed_submit_" + kind.lower(),
        {"feedType": kind},
        {
            "file": {
                "filename": kind + ".json",
                "content_type": "application/json",
                "data_base64": base64.b64encode(raw).decode(),
            }
        },
    )


def rejection(entry):
    errors = (entry.get("ingestionErrors") or {}).get("ingestionError") or []
    if "brand" in str(errors).lower():
        return "品牌校验失败，请核实品牌和目标店销售授权，系统不会修改原链接"
    codes = [str(e.get("code", "")) for e in errors if isinstance(e, dict)]
    return (
        "沃尔玛拒绝商品，请按 Feed ID 核对资料 "
        + ",".join(x for x in codes if re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", x))[:150]
    )


class Remote:
    def __init__(self, gw, job):
        self.gw = gw
        self.job = job
        self.dest = job.target_code
        self.uid = "listing-match-" + job.actor_id
        self.reader = Actor.system(
            self.uid,
            operations={
                "item_get",
                "wfs_inventory",
                "shipping_shipnodes_list",
                "inventory_by_sku_nodes",
                "feed_item_status",
            },
            store_codes={job.source_code, self.dest},
        )

    def read(self, op, store=None, missing=False, **params):
        result = self.gw.call(store or self.dest, op, actor=self.reader, params=params)
        if missing and result.status_code == 404:
            return None
        if result.status_code == 429 or result.status_code >= 500:
            raise Later("沃尔玛暂时不可用")
        ensure(result.ok and result.data is not None, f"{op} 查询失败 HTTP {result.status_code}")
        return result.data

    def item(self, value, kind="SKU", source=False):
        d = self.read(
            "item_get",
            self.job.source_code if source else self.dest,
            not source,
            itemId=value,
            productIdType=kind,
        )
        if d is None:
            return None
        items = d.get("ItemResponse", [])
        ensure(len(items) == 1 and int(d.get("totalItems", 1)) == 1, "商品查询结果不唯一")
        return items[0]

    def identity(self, item, msku):
        j = self.job
        ensure(
            item
            and item.get("sku") == msku
            and str(item.get("itemId")) == j.item_id
            and item.get("gtin") == j.gtin,
            "Item ID、GTIN 或 MSKU 不符，停止",
        )

    def source(self):
        j = self.job
        src = self.item(j.snapshot["source_msku"], source=True)
        self.identity(src, j.snapshot["source_msku"])
        ensure(
            src.get("lifecycleStatus") == "ACTIVE"
            and src.get("price", {}).get("currency") == "USD",
            "原商品未启用或非美元",
        )
        return src

    def centers(self):
        data = self.read("shipping_shipnodes_list")
        if isinstance(data, dict):
            data = data.get("shipNodes", data.get("fulfillmentCenters"))
        ensure(isinstance(data, list), "无法识别仓库")
        active = [n for n in data if n.get("status") == "ACTIVE"]
        ensure(
            active
            and all(
                n.get("shipNode") and n.get("nodeType") in ("PHYSICAL", "VIRTUAL", "3PL")
                for n in active
            ),
            "未核实有效的 FBM 节点",
        )
        return {str(n["shipNode"]) for n in active}

    def wfs(self, *, require_active=True):
        j = self.job
        d = self.read("wfs_inventory", gtin=j.gtin, limit=10, offset=0)
        rows = d["payload"]["inventory"]
        ensure(len(rows) == int(d["headers"]["totalCount"]) <= 1, "WFS 返回不唯一")
        if not rows:
            return False
        if not require_active:
            return True
        a = rows[0]["itemInformation"]
        ensure(
            a["sku"] == j.msku
            and a["gtin"] == j.gtin
            and str(a["itemID"]) == j.item_id
            and a["brand"] == j.snapshot["brand"],
            "WFS 商品标识或品牌不符",
        )
        stock = rows[0]["inventoryData"]
        if (
            str(stock.get("publishingStatus")).upper(),
            str(stock.get("itemLifecycle")).upper(),
        ) != ("PUBLISHED", "ACTIVE"):
            raise Later("等待 WFS 商品发布并启用")
        ensure(
            all(
                Decimal(str(stock[x])) == 0
                for x in ("availableUnits", "onhandUnits", "inboundUnits", "reservedUnits")
            ),
            "WFS 库存非零",
        )
        return True

    def verify(self, src, *, final=False):
        j = self.job
        a = self.item(j.msku)
        if not a or not a.get("price"):
            raise Later("等待目标商品同步")
        self.identity(a, j.msku)
        for k in ("wpid", "productType", "productName", "condition", "variantGroupId"):
            ensure(a.get(k) == src.get(k), f"目标商品 {k} 不匹配")

        def attrs(x):
            return sorted(
                (v["name"], v["value"])
                for v in (x.get("variantGroupInfo") or {}).get("groupingAttributes", [])
            )

        ensure(attrs(a) == attrs(src), "变体属性不一致")
        ensure(
            a["price"]["currency"] == "USD" and Decimal(str(a["price"]["amount"])) == j.price,
            "目标售价不一致",
        )
        ensure(a.get("availability") == "Out_of_stock", "目标未确认缺货")
        if final and (a.get("publishedStatus"), a.get("lifecycleStatus")) != (
            "PUBLISHED",
            "ACTIVE",
        ):
            raise Later("等待目标商品发布并启用")
        d = self.read("inventory_by_sku_nodes", sku=j.msku)
        nodes = d.get("nodes") or d.get("shipNodes") or []
        if not nodes:
            raise Later("等待 FBM 库存同步")
        ensure(
            d.get("sku") == j.msku and self.centers() <= {str(x.get("shipNode")) for x in nodes},
            "库存未覆盖全部 FBM 节点",
        )
        for n in nodes:
            ensure(not n.get("errors"), "库存节点异常")
            for key in ("inputQty", "availToSellQty", "reservedQty"):
                val = n.get(key)
                if isinstance(val, dict):
                    val = val.get("amount")
                ensure(val is not None and Decimal(str(val)) == 0, "FBM 库存非零或未知")

    def prepare(self):
        j = self.job
        src = self.source()
        fb, conv = pack_fields(j, src)
        req = feed("convert", conv)

        def validate(request):
            op, params, body = request
            self.gw.registry.prepare(op, params=params, body=body, allow_writes=True)

        validate(req)
        if j.phase == "match":
            for value, kind in [(j.msku, "SKU"), (j.gtin, "GTIN"), (j.item_id, "ITEM_ID")]:
                if self.item(value, kind) is not None:
                    raise Exists("目标商品或 MSKU 已存在")
            fb["inventory"] = [
                dict(fulfillmentCenterID=n, quantity=0) for n in sorted(self.centers())
            ]
            req = feed("match", {"Item": fb})
            validate(req)
        else:
            self.verify(src)
        ensure(not self.wfs(require_active=False), "已有 WFS 记录，禁止重复写入")
        return req

    def send(self, req):
        j = self.job
        op, params, body = req
        actor = Actor.system(self.uid, operations={op}, store_codes={self.dest})
        r = self.gw.call(
            self.dest, op, actor=actor, params=params, body=body, idempotency_key=j.key
        )
        fid = r.data.get("feedId") if r.http_ok and isinstance(r.data, dict) else None
        if not isinstance(fid, str) or not re.fullmatch(r"[A-Za-z0-9@_.+-]{1,180}", fid):
            raise Unknown(f"HTTP {r.status_code} 未取得回执，请核对写账本")
        return fid

    def confirm_not_applied(self):
        j = self.job
        if j.phase == "match":
            for value, kind in [(j.msku, "SKU"), (j.gtin, "GTIN"), (j.item_id, "ITEM_ID")]:
                if self.item(value, kind) is not None:
                    raise Unknown("失败回执与目标商品冲突，请核实")
        else:
            self.verify(self.source())
        if self.wfs(require_active=False):
            raise Unknown("失败回执与 WFS 记录冲突，请核实")

    def confirm_applied(self):
        j = self.job
        self.verify(self.source(), final=j.phase == "convert")
        if j.phase == "convert" and not self.wfs():
            raise Later("等待 WFS 库存记录")

    def receipt(self):
        j = self.job
        d = self.read(
            "feed_item_status",
            missing=True,
            feedId=j.feed_id,
            includeDetails=True,
            offset=0,
            limit=50,
        )
        if d is None:
            raise Later("等待沃尔玛处理")
        if not isinstance(d, dict) or d.get("feedId") != j.feed_id:
            raise Unknown("Feed ID 不符")
        kind = "MP_ITEM_MATCH" if j.phase == "match" else "OMNI_WFS"
        if d.get("feedType", kind) != kind:
            raise Unknown("Feed 类型不符")
        status = d.get("feedStatus")
        if status not in ("PROCESSED", "ERROR", "FAILED"):
            raise Later("等待沃尔玛处理")
        details = d.get("itemDetails")
        if details is not None and not isinstance(details, dict):
            raise Unknown("回执结构异常")
        rows = (details or {}).get("itemIngestionStatus", [])
        if not isinstance(rows, list):
            raise Unknown("回执明细异常")
        received, ok, failed = (
            d.get(k) for k in ("itemsReceived", "itemsSucceeded", "itemsFailed")
        )
        if any(
            type(n) is not int or n not in (0, 1) for n in (received, ok, failed) if n is not None
        ):
            raise Unknown("单商品回执数量异常")
        if status in ("ERROR", "FAILED") and not rows:
            if ok != 0 or received is None or received != failed:
                raise Unknown("整批失败但成功数不明确或数量冲突，请核实回执")
            self.confirm_not_applied()
            raise Rejected("沃尔玛整批拒绝，请核对 Feed ID")
        if len(rows) != 1 or not isinstance(rows[0], dict) or received != 1:
            raise Unknown("回执明细或接收数不符")
        row = rows[0]
        if row.get("sku") != j.msku or any(
            str(row[k]) != j.item_id
            for k in ("itemid", "itemId", "itemID")
            if row.get(k) not in ("", None)
        ):
            raise Unknown("回执商品或 MSKU 不符")
        identifiers = row.get("productIdentifiers")
        if identifiers is not None and not isinstance(identifiers, dict):
            raise Unknown("回执商品标识异常")
        ids = (identifiers or {}).get("productIdentifier", [])
        if not isinstance(ids, list) or any(
            not isinstance(x, dict)
            or (x.get("productIdType") == "GTIN" and x.get("productId") != j.gtin)
            for x in ids
        ):
            raise Unknown("回执 GTIN 不符")
        if failed == 1 and ok == 0 and row.get("ingestionStatus") in ("ERROR", "FAILED"):
            self.confirm_not_applied()
            raise Rejected(rejection(row))
        if (
            status != "PROCESSED"
            or ok != 1
            or failed != 0
            or row.get("ingestionStatus") != "SUCCESS"
        ):
            raise Unknown("批次与商品回执状态冲突")
        self.confirm_applied()
