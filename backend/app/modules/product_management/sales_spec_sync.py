"""Only query missing SKUs, never issue a full item list request."""

import re
from collections import defaultdict

from app.db.session import get_session_factory
from app.integrations.walmart.gateway import Actor
from app.modules.product_management.models import utc_now
from app.modules.product_management.sales_specs import digest, publish, targets

KEY = "productSalesSpec"
HANDLER = "walmart.sales_spec.v1"
PATH = "/v3/items/{itemId}"
COLORS = {
    "black": "黑色",
    "white": "白色",
    "red": "红色",
    "pink": "粉色",
    "blue": "蓝色",
    "green": "绿色",
    "purple": "紫色",
    "yellow": "黄色",
    "grey": "灰色",
    "gray": "灰色",
    "orange": "橙色",
    "silver": "银色",
    "gold": "金色",
    "brown": "棕色",
    "clear": "透明",
}
MATERIALS = {
    "stainless steel": "不锈钢",
    "silicone": "硅胶",
    "ceramic": "陶瓷",
    "acrylic": "亚克力",
    "plastic": "塑料",
}
COUNTS = {"number_of_pieces": "件数", "count_per_pack": "每包数量"}


def words(text, choices):
    return {v for k, v in choices.items() if re.search(r"\b" + re.escape(k) + r"\b", text, re.I)}


def extract(name, items):
    """Only single, typed attributes or literal bilingual consensus. Never guess units."""
    if not items or not name.strip():
        return {}
    attrs = defaultdict(set)
    titles = []
    for item in items:
        titles.append(item.get("productName") or "")
        for pair in (item.get("variantGroupInfo") or {}).get("groupingAttributes") or []:
            attrs[pair.get("name")].add(str(pair.get("value")).strip().lower())
    fields = {}
    for key, label, choices in [("actual_color", "颜色", COLORS), ("material", "材质", MATERIALS)]:
        cn = {v for v in choices.values() if v in name}
        en = [words(t, choices) for t in titles]
        direct = attrs[key]
        if direct:
            if len(direct) != 1 or not direct <= choices.keys():
                continue
            candidate = {choices[next(iter(direct))]}
        elif len(cn) == 1 and all(v == cn for v in en):
            candidate = cn
        else:
            continue
        if (not cn or cn == candidate) and all(not v or v == candidate for v in en):
            if label == "颜色" and re.search("多色|混色|玫瑰金|彩色|浅|深|[+＋]|透明.*色", name):
                continue
            if label == "颜色" and re.search(
                r"rose gold|multi.?color|assorted|light |dark ", " ".join(titles), re.I
            ):
                continue
            fields[label] = next(iter(candidate))
    counts = set().union(*(attrs[k] for k in COUNTS))
    cn_qty = set(re.findall(r"(?<![\d.])([1-9]\d*)\s*(?:pcs?|件|个装|片)", name, re.I))
    en_qty = [
        set(re.findall(r"(?<![\d.])([1-9]\d*)[\s-]*(?:pcs?|pieces?|packs?|count)\b", t, re.I))
        for t in titles
    ]
    for title, qty in zip(titles, en_qty, strict=True):
        qty.update(re.findall(r"\b(?:set|pack) of (\d+)\b", title, re.I))
    numbers = counts.union(cn_qty, *en_qty)
    if len(numbers) == 1 and not re.search(
        r"[+＋双对]|配\d|含\d|带\d|\b(?:pairs?|each|sets|per pack)\b",
        " ".join([name, *titles]),
        re.I,
    ):
        value = next(iter(numbers))
        if re.fullmatch("[1-9][0-9]{0,4}", value):
            if counts and not re.search("[一二三四五六七八九十]件", name):
                fields[next(COUNTS[k] for k in COUNTS if attrs[k])] = value
            elif cn_qty and all(en_qty):
                fields["数量"] = value + "件"
    for label, units in [("尺寸", "in|inch|inches|cm|mm|ft"), ("容量", "ml|l|gal")]:

        def measures(s, units=units):
            return {
                (n, u.lower())
                for n, u in re.findall(
                    r"(?<![\d.x×])(\d+(?:\.\d+)?)\s*(" + units + r")(?![a-z])", s, re.I
                )
            }

        values = measures(name)
        if (
            len(values) == 1
            and not attrs["size" if label == "尺寸" else "volume_capacity"]
            and all(measures(t) == values for t in titles)
            and not re.search(r"\d\s*[×x*]\s*\d", name, re.I)
        ):
            fields[label] = " ".join(next(iter(values)))
    return fields


class ReadStopped(Exception):
    pass


def fetch(gateway, store, msku):
    result = gateway.call(
        store,
        "item_get",
        actor=Actor.system("product-sales-spec", operations={"item_get"}, store_codes={store}),
        params={"itemId": msku, "productIdType": "SKU"},
    )
    if result.status_code == 404:
        return None
    if not result.ok or result.status_code == 429:
        raise ReadStopped(
            "SALES_SPEC_RATE_LIMIT" if result.status_code == 429 else "SALES_SPEC_READ_FAILED"
        )
    rows = (result.data or {}).get("ItemResponse", [])
    if (
        (result.data or {}).get("totalItems", 1) not in (1, "1")
        or len(rows) != 1
        or rows[0].get("sku") != msku
        or rows[0].get("publishedStatus") != "PUBLISHED"
    ):
        return None
    return rows[0]


def execute_specs(service, run):
    from app.modules.walmart_scf.persistence import build_production_gateway

    session = service.session
    account = run.source_account_ref
    batch = run.id
    pending = targets(session, account)
    session.commit()
    gateway = build_production_gateway(get_session_factory()) if pending else None
    plan = {}
    seen = 0
    try:
        for sku, target in sorted(pending.items()):
            seen += 1
            items = []
            if len({link[:2] for link in target.listings}) != len(target.listings):
                continue
            for store, msku, item_id, gtin in target.listings:
                service._heartbeat_data_pages_lock(batch)
                item = fetch(gateway, store, msku)
                if (
                    item is None
                    or str(item.get("itemId")) != item_id
                    or not gtin
                    or str(item.get("gtin")) != gtin
                ):
                    break
                items.append(item)
            else:
                fields = extract(target.name, items)
                if fields:
                    plan[sku] = (target, fields, "incremental", digest([target, items]))
    except ReadStopped as exc:
        run.records_seen = seen
        service._fail(run, str(exc))
        return
    service._guard_managed_commit(batch)
    config = service.repository.get_config(run.config_id, frozenset({account}))
    if config is not None:
        session.refresh(config, with_for_update=True)
    if (
        config is None
        or not config.is_enabled
        or config.interface_id != run.interface_id
        or (run.trigger_type == "schedule" and not config.schedule_enabled)
    ):
        run.records_seen = seen
        service._fail(run, "SYNC_CONFIG_DISABLED")
        return
    written = publish(session, account, plan, batch, run.requested_by or "scheduler", "增量补录")
    run.records_seen = seen
    run.records_written = written
    run.finished_at = utc_now()
    run.status = "succeeded"
    service._event(
        batch,
        "running",
        "succeeded",
        "SALES_SPEC_SYNC",
        safe_details={"records_seen": seen, "records_written": written, "skipped": seen - written},
    )
    session.commit()
