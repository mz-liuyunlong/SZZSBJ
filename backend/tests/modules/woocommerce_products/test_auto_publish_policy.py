from decimal import Decimal

import pytest

from app.modules.woocommerce_products.auto_publish_policy import (
    SITE_BRANDS,
    Listing,
    PublishPolicy,
    RemoteProduct,
    make_plan,
    product_payload,
)


def listing(item_id="21600573921", **kwargs):
    fields = dict(
        item_id=item_id,
        account_ref="primary",
        store_id="1",
        title="Dough hook",
        price=Decimal("28.99"),
        currency="USD",
        images=("https://i5.walmartimages.com/asr/test.jpeg",),
    )
    fields.update(kwargs)
    return Listing(**fields)


def sites():
    return {host: [] for host in SITE_BRANDS}


def test_default_fixed_markup_and_modes():
    assert PublishPolicy().enabled
    assert PublishPolicy().retail(Decimal("19.99")) == Decimal("21.99")
    assert PublishPolicy(price_mode="percent", price_markup=Decimal("10")).retail(
        Decimal("19.95")
    ) == Decimal("21.95")
    assert PublishPolicy(price_mode="original").retail(Decimal("19.99")) == Decimal("19.99")
    with pytest.raises(ValueError):
        PublishPolicy().retail(Decimal("0"))


def test_every_item_planned_on_all_allowed_sites():
    remote = sites()
    item = listing()
    plans = make_plan([item, item, listing("21600573922")], remote, PublishPolicy())
    assert len(plans) == 2 * len(SITE_BRANDS)
    assert {(p.site, p.item_id) for p in plans} == {
        (site, item_id) for site in SITE_BRANDS for item_id in ("21600573921", "21600573922")
    }
    assert all(p.status == "READY" for p in plans)


def test_site_dedupe_and_no_recreation_of_draft():
    remote = sites()
    remote["hijunmi.com"] = [RemoteProduct(1, "21600573921", "Dough hook", "draft")]
    remote["buhelor.com"] = [RemoteProduct(2, "21600573921", "Dough hook", "publish")]
    plans = {p.site: p for p in make_plan([listing()], remote, PublishPolicy())}
    assert plans["hijunmi.com"].status == "EXISTING_UNPUBLISHED"
    assert plans["buhelor.com"].status == "EXISTING"
    assert sum(p.status == "READY" for p in plans.values()) == len(SITE_BRANDS) - 2
    remote["buhelor.com"].append(RemoteProduct(3, "21600573921", "Hook", "publish"))
    plans = {p.site: p for p in make_plan([listing()], remote, PublishPolicy())}
    assert plans["buhelor.com"].status == "EXISTING_MULTIPLE"
    assert sum(p.status == "READY" for p in plans.values()) == len(SITE_BRANDS) - 2


def test_complete_scan_required_and_disabled():
    remote = sites()
    del remote["hijunmi.com"]
    with pytest.raises(ValueError, match="WOO_GLOBAL_SCAN_INCOMPLETE"):
        make_plan([listing()], remote, PublishPolicy())
    plans = make_plan([listing()], sites(), PublishPolicy(enabled=False))
    assert len(plans) == len(SITE_BRANDS)
    assert {p.status for p in plans} == {"DISABLED"}


def test_all_sites_and_fixed_site_taxonomy_payload():
    remote = sites()
    remote["aqdmz.com"] = [RemoteProduct(1, "legacy", "Different", "publish")]
    plans = make_plan([listing()], remote, PublishPolicy())
    assert {p.site for p in plans} == set(SITE_BRANDS)
    for plan in plans:
        payload = product_payload(plan, 10, 20)
        assert payload["sku"] == "21600573921"
        assert payload["regular_price"] == "30.99"
        assert payload["brands"] == [{"id": 10}]
        assert payload["categories"] == [{"id": 20}]
        assert payload["status"] == "publish"
        assert payload["stock_status"] == "instock"


def test_conflicts_and_missing_data_fail_closed():
    row = listing(msku="ABC")
    remote = sites()
    remote["aqdmz.com"] = [RemoteProduct(1, "ABC", "Old", "publish")]
    plans = {p.site: p for p in make_plan([row], remote, PublishPolicy())}
    assert plans["aqdmz.com"].status == "IDENTITY_REVIEW"
    assert sum(p.status == "READY" for p in plans.values()) == len(SITE_BRANDS) - 1
    assert {
        p.status
        for p in make_plan([row, listing(price=Decimal("29.99"))], sites(), PublishPolicy())
    } == {"PRICE_CONFLICT"}
    assert {
        p.status for p in make_plan([listing(price=Decimal("0"))], sites(), PublishPolicy())
    } == {"PRICE_MISSING"}
    assert {p.status for p in make_plan([listing(images=())], sites(), PublishPolicy())} == {
        "TITLE_OR_IMAGE_MISSING"
    }
    assert {
        p.status
        for p in make_plan(
            [listing(images=("https://walmartimages.com.evil.example/image.jpg",))],
            sites(),
            PublishPolicy(),
        )
    } == {"TITLE_OR_IMAGE_MISSING"}


def test_persisted_pending_submission_protects_only_original_site():
    plans = make_plan(
        [listing()], sites(), PublishPolicy(), frozenset({("aqdmz.com", "21600573921")})
    )
    pending = [p for p in plans if p.status == "RECONCILE_PENDING"]
    assert len(pending) == 1
    assert pending[0].site == "aqdmz.com"
    assert sum(p.status == "READY" for p in plans) == len(SITE_BRANDS) - 1
    with pytest.raises(ValueError):
        product_payload(pending[0], 1, 2)


def test_conflicting_identity_evidence_is_not_creation_permission():
    remote = sites()
    remote["aqdmz.com"] = [RemoteProduct(1, "21600573921", "Hook", "publish", ("21600573922",))]
    result = make_plan([listing(), listing("21600573922")], remote, PublishPolicy())
    assert [p.status for p in result if p.site == "aqdmz.com"] == [
        "IDENTITY_REVIEW",
        "IDENTITY_REVIEW",
    ]
    assert sum(p.status == "READY" for p in result) == 2 * (len(SITE_BRANDS) - 1)


def test_historical_mapped_product_protects_only_its_site():
    remote = sites()
    remote["nytyu.com"] = [
        RemoteProduct(5, "legacy-msku", "Old title", "publish", ("21600573921",))
    ]
    plans = {p.site: p for p in make_plan([listing()], remote, PublishPolicy())}
    assert plans["nytyu.com"].status == "EXISTING"
    assert sum(p.status == "READY" for p in plans.values()) == len(SITE_BRANDS) - 1
