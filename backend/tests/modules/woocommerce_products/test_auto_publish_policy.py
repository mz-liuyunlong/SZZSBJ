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


def test_global_dedupe_and_no_recreation_of_draft():
    remote = sites()
    remote["hijunmi.com"] = [RemoteProduct(1, "21600573921", "Dough hook", "draft")]
    assert make_plan([listing()], remote, PublishPolicy())[0].status == "EXISTING_UNPUBLISHED"
    remote["buhelor.com"] = [RemoteProduct(2, "21600573921", "Dough hook", "publish")]
    assert make_plan([listing()], remote, PublishPolicy())[0].status == "EXISTING_MULTIPLE"


def test_complete_scan_required_and_disabled():
    remote = sites()
    del remote["hijunmi.com"]
    with pytest.raises(ValueError, match="WOO_GLOBAL_SCAN_INCOMPLETE"):
        make_plan([listing()], remote, PublishPolicy())
    assert make_plan([listing()], sites(), PublishPolicy(enabled=False))[0].status == "DISABLED"


def test_balance_and_fixed_site_taxonomy_payload():
    remote = sites()
    remote["aqdmz.com"] = [RemoteProduct(1, "legacy", "Different", "publish")]
    plans = make_plan([listing(), listing("21600573922")], remote, PublishPolicy())
    assert [p.site for p in plans] == ["buhelor.com", "hijunmi.com"]
    payload = product_payload(plans[0], 10, 20)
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
    assert make_plan([row], remote, PublishPolicy())[0].status == "IDENTITY_REVIEW"
    assert (
        make_plan([row, listing(price=Decimal("29.99"))], sites(), PublishPolicy())[0].status
        == "PRICE_CONFLICT"
    )
    assert (
        make_plan([listing(price=Decimal("0"))], sites(), PublishPolicy())[0].status
        == "PRICE_MISSING"
    )
    assert (
        make_plan([listing(images=())], sites(), PublishPolicy())[0].status
        == "TITLE_OR_IMAGE_MISSING"
    )
    assert (
        make_plan(
            [listing(images=("https://walmartimages.com.evil.example/image.jpg",))],
            sites(),
            PublishPolicy(),
        )[0].status
        == "TITLE_OR_IMAGE_MISSING"
    )


def test_persisted_pending_submission_is_not_reallocated():
    plan = make_plan([listing()], sites(), PublishPolicy(), frozenset({"21600573921"}))
    assert plan[0].status == "RECONCILE_PENDING"
    assert plan[0].site is None
    with pytest.raises(ValueError):
        product_payload(plan[0], 1, 2)


def test_conflicting_identity_evidence_is_not_creation_permission():
    remote = sites()
    remote["aqdmz.com"] = [RemoteProduct(1, "21600573921", "Hook", "publish", ("21600573922",))]
    result = make_plan([listing(), listing("21600573922")], remote, PublishPolicy())
    assert [row.status for row in result] == ["IDENTITY_REVIEW", "IDENTITY_REVIEW"]
