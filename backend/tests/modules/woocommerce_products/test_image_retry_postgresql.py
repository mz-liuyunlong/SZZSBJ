"""Exercise the actual checkpoint with a simulated network boundary."""

import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from test_auto_publish_recovery_postgresql import (
    engine as engine,
)
from test_auto_publish_recovery_postgresql import (
    remote_product,
)
from test_auto_publish_recovery_postgresql import (
    seeded as seeded,
)
from test_image_repair import URLS, png

from app.modules.woocommerce_products import auto_publish_images as images
from app.modules.woocommerce_products.auto_publish_gateway import CreateRejected
from app.modules.woocommerce_products.auto_publish_policy import PublishPolicy, product_payload
from app.modules.woocommerce_products.auto_publish_repository import get_claim, reserve
from app.modules.woocommerce_products.auto_publish_task import (
    _repair_rejected_images,
    submit_reserved,
)

pytestmark = pytest.mark.skipif(
    os.getenv("WOO_PUBLISH_PG_CI") != "1", reason="isolated PostgreSQL only"
)


@pytest.mark.parametrize(
    "outcome", ["success", "exhausted", "unknown", "already_created", "all_bad"]
)
def test_post_image_failure(seeded, monkeypatch, outcome):
    s, plan, stores, gateways, g = seeded
    sid = stores[plan.site][0]
    plan = replace(plan, listing=replace(plan.listing, images=tuple(URLS[:4])))
    payload = product_payload(plan, 10, 20)
    work = SimpleNamespace(run_id=uuid4(), attempt_count=0)
    policy = PublishPolicy(retry_limit=2)
    assert reserve(s, plan, sid, payload, work.run_id, 1, policy)
    s.commit()

    def post(method, path, address, body):
        assert method == "POST"
        if g._request.call_count == 1 or outcome == "exhausted":
            raise CreateRejected("WOO_CREATE_IMAGE_UPLOAD_ERROR", 400)
        if outcome == "unknown":
            raise TimeoutError
        return {}, None, None

    g._request.side_effect = post

    def lookup(item):
        if outcome == "already_created" or (outcome == "success" and g._request.call_count == 2):
            return [{"sku": item, "id": 101}]
        return []

    g.lookup.side_effect = lookup
    g.product.return_value = remote_product(plan)
    download = MagicMock(
        side_effect=[b"bad"] * 4
        if outcome == "all_bad"
        else [png("red"), png("red"), b"bad", png("blue")]
    )
    monkeypatch.setattr(images, "_download", download)
    result = submit_reserved(
        s, gateways, stores, g, plan.item_id, sid, payload, "ci", lambda: None, work=work
    )
    ok, _ = _repair_rejected_images(
        s, gateways, stores, g, plan, sid, payload, "ci", lambda: None, policy, work, result
    )
    claim = get_claim(s, plan.item_id, sid)
    expected = {
        "success": ("SUCCEEDED", 2),
        "unknown": ("UNKNOWN", 2),
        "exhausted": ("REJECTED", 3),
        "already_created": ("SUCCEEDED", 1),
        "all_bad": ("REJECTED", 1),
    }
    assert (claim["state"], claim["attempt_count"]) == expected[outcome]
    assert ok == (claim["state"] == "SUCCEEDED")
    assert g._request.call_count == work.attempt_count == claim["attempt_count"]
    assert download.call_count == (0 if outcome == "already_created" else 4)
    assert g._request.call_args_list[0].args[-1] == payload
    if work.attempt_count >= 2:
        assert g._request.call_args_list[1].args[-1] == {
            **payload,
            "images": [{"src": URLS[0]}, {"src": URLS[3]}],
        }
    if outcome != "all_bad":
        assert not reserve(s, plan, sid, payload, uuid4(), 1, policy)
