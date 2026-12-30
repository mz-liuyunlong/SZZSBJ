"""Read-only Walmart SP contracts shared by the scheduled reader and offline replay."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from .ad_campaign_data import SOURCE, InvalidReport
from .models import utc_now

LA = ZoneInfo("America/Los_Angeles")
ACCOUNT = "advertisers"
PREFIX = "/basicOpen/multiplatform/ads/"


@dataclass(frozen=True)
class Contract:
    dimension: str
    api: str
    cron: str
    title: str
    slug: str

    @property
    def path(self):
        return (
            "/basicOpen/adReport/advertiser/list"
            if self.dimension == ACCOUNT
            else PREFIX + self.api
        )

    @property
    def handler(self):
        return "lingxing.data_pages.walmart_" + self.slug.replace("-", "_") + ".v1"

    @property
    def policy(self):
        return "lingxing-data-pages-walmart-" + self.slug + "-v1"


SPECS = {
    "walmartAdvertiserList": Contract(
        ACCOUNT, "advertiserList", "40 22 * * *", "广告账户同步", "advertiser-list"
    ),
    "walmartGroupSpList": Contract(
        "adGroups", "queryGroupSpList", "35 1,13 * * *", "SP 广告组", "group-sp-list"
    ),
    "walmartKeywordSpList": Contract(
        "keywords", "reportKeywordSpList", "35 2,8 * * *", "SP 关键词", "keyword-sp-list"
    ),
    "walmartSearchImpressionSpList": Contract(
        "searchTerms",
        "reportSearchImpressionSpList",
        "45 2,8 * * *",
        "SP 买家搜索词",
        "search-impression-sp-list",
    ),
    "walmartPlatformSpList": Contract(
        "platforms", "reportPlatformSpList", "35 6 * * *", "SP 平台", "platform-sp-list"
    ),
}


def matches_contract(i, source):
    spec = SPECS.get(i.interface_key)
    return bool(
        spec
        and source == SOURCE
        and i.provider == "lingxing"
        and i.method == "POST"
        and i.handler_key == spec.handler
        and i.endpoint_path == spec.path
        and i.outbound_enabled
        and i.request_kind == "offset_page"
        and i.contract_version == "v1"
    )


def valid_window(spec, trigger, start, end):
    if trigger not in {"manual", "schedule", "retry", "backfill"}:
        return False
    if start is None and end is None:
        return trigger != "backfill"
    if spec.dimension == ACCOUNT or not start or not end or end < start:
        return False
    first, last = (x.astimezone(LA).date() for x in (start, end))
    return last < utc_now().astimezone(LA).date() and last - first < timedelta(days=7)


def body_for(spec, aid, day, page, size):
    if spec.dimension == ACCOUNT:
        return {"paging": True, "page": page, "limit": size}
    body = dict(
        advertiserIds=[int(aid)],
        startDate=str(day),
        endDate=str(day),
        day=14,
        pageNum=page,
        pageSize=size,
        paging=True,
        operationSourceType="gateway",
    )
    if spec.dimension != "searchTerms":
        body["campaignType"] = ["sponsoredProducts-manual", "sponsoredProducts-auto"]
    return body


FIELDS = {
    "impressions": "numAdsShown",
    "clicks": "numAdsClicks",
    "spend_amount": "adSpend",
    "attributed_orders": "attributedOrders",
    "attributed_sales_amount": "attributedSales",
    "attributed_units": "attributedUnits",
    "direct_sales_amount": "advertisedSkuSales",
    "other_sales_amount": "otherSkuSales",
    "direct_units": "advertisedSkuUnits",
    "other_units": "otherSkuUnits",
}


def number(value):
    if value in (None, ""):
        return None
    x = Decimal(str(value))
    if not x.is_finite() or x < 0:
        raise InvalidReport("invalid amount")
    return x


def identity(row, key):
    value = str(row.get(key) or "").strip()
    if not value.isascii() or not value.isdecimal() or int(value) <= 0:
        raise InvalidReport("missing or invalid " + key)
    return value


def fact(kind, row):
    if any(row.get(k) not in (None, "", "USD") for k in ("currency", "currencyCode")):
        raise InvalidReport("unexpected currency")
    if row.get("campaignType") not in (
        None,
        "SP",
        "sp",
        "sponsoredProducts",
        "sponsoredProducts-manual",
        "sponsoredProducts-auto",
    ):
        raise InvalidReport("unexpected campaign type")
    campaign = identity(row, "campaignId")
    group = identity(row, "adGroupId") if kind in {"keywords", "adGroups"} else None
    target = identity(row, "keywordId") if kind == "keywords" else None
    term = row.get("searchedKeyword") if kind == "searchTerms" else None
    word = row.get("keywordName") if target else None
    platform = row.get("platform") if kind == "platforms" else None
    grain = {"keywords": word, "adGroups": group, "searchTerms": term, "platforms": platform}[kind]
    if not isinstance(grain, str) or not grain.strip():
        raise InvalidReport("missing dimension")
    metrics = {}
    for col, key in FIELDS.items():
        value = number(row.get(key))
        if not col.endswith("_amount") and value is not None and int(value) != value:
            raise InvalidReport("fractional count")
        metrics[col] = value
    if all(x is None for x in metrics.values()):
        raise InvalidReport("missing metrics")
    attrs = {
        k: row[k]
        for k in (
            "keywordBid",
            "keywordState",
            "keywordStatus",
            "adGroupName",
            "adGroupStatus",
            "campaignName",
            "campaignType",
        )
        if k in row
    }
    if kind == "searchTerms":
        attrs["spend_quality"] = "provider_reported_unverified"
        for suffix in ("sales_amount", "units"):
            a, b = (metrics[p + suffix] for p in ("direct_", "other_"))
            if metrics["attributed_" + suffix] is None and a is not None and b is not None:
                metrics["attributed_" + suffix] = a + b
                attrs["derived_" + suffix] = True
    required = set(FIELDS)
    if kind in {"platforms", "adGroups"}:
        required = {k for k in required if not k.startswith(("direct_", "other_"))}
    if any(metrics[k] is None for k in required):
        raise InvalidReport("incomplete metrics")
    return dict(
        campaign_id=campaign,
        ad_group_id=group,
        target_id=target,
        entity_key=(group + "/" + target if target else grain),
        bidded_keyword=word,
        searched_keyword=term,
        match_type=row.get("matchType") if target else None,
        platform=platform,
        attributes=attrs,
        metrics={k: row[k] for k in FIELDS.values() if k in row},
        currency_code="USD",
        **metrics,
    )


class Batch:
    def __init__(self, spec, aid, day, seen):
        self.spec, self.aid, self.day, self.seen = spec, aid, day, seen
        self.pages = []
        self.rows = {}
        self.total = None
        self.complete = False

    def append(self, body, response):
        if self.complete or str(response.get("code")) not in (
            {"0", "200"} if self.spec.dimension == ACCOUNT else {"0"}
        ):
            raise InvalidReport("unexpected page or provider error")
        kind = self.spec.dimension
        data = response["data"]
        rows = data if isinstance(data, list) else data.get("list", data.get("records"))
        if not isinstance(rows, list):
            raise InvalidReport("missing list")
        total = data.get("total") if isinstance(data, dict) else None
        if total is None and kind == ACCOUNT:
            total = response.get("total")
            if total in (0, "0") and rows:
                total = None
        if total is not None:
            total = int(str(total))
            if total < 0 or (self.pages and self.total != total):
                raise InvalidReport("unstable total")
            self.total = total
        elif kind != ACCOUNT or self.total is not None:
            raise InvalidReport("missing total")
        before = len(self.rows)
        for row in rows:
            if kind == ACCOUNT:
                key = identity(row, "advertiserId")
                item = row
            else:
                if row.get("campaignId") in (None, "", 0, "0", "--") and not any(
                    row.get(k) not in (None, "", 0, "0", "--", "汇总", "Total")
                    for k in ("keywordId", "adGroupId", "searchedKeyword", "platform")
                ):
                    if total == 0 and any(number(row.get(k)) for k in FIELDS.values()):
                        raise InvalidReport("orphan summary")
                    continue
                if identity(row, "advertiserId") != self.aid:
                    raise InvalidReport("wrong account")
                item = fact(kind, row)
                key = item["campaign_id"], item["entity_key"]
            if key in self.rows:
                raise InvalidReport("duplicate entity")
            self.rows[key] = (len(self.pages), item)
        count = len(self.rows) - before
        size = body.get("limit") or body["pageSize"]
        if body["paging"] and count > size:
            raise InvalidReport("oversize page")
        self.complete = len(self.rows) == total if total is not None else count < size
        if not self.complete and (
            not body["paging"] or count != size or (total is not None and len(self.rows) > total)
        ):
            raise InvalidReport("incomplete page")
        if self.complete and kind == ACCOUNT and not self.rows:
            raise InvalidReport("empty directory")
        self.pages.append((body, response, count))
        return count
