from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from app.modules.woocommerce_config.client import ProbeFailure
from app.modules.woocommerce_products import auto_publish_images as images
from app.modules.woocommerce_products import auto_publish_task as task
from app.modules.woocommerce_products.auto_publish_policy import PublishPolicy

URLS = [f"https://i5.walmartimages.com/asr/{i}.png" for i in range(18)]
ERROR = "WOO_CREATE_INVALID_IMAGE_ID"


def png(color, note=""):
    out = BytesIO()
    meta = PngInfo()
    meta.add_text("note", note)
    Image.new("RGB", (5, 4), color).save(out, format="PNG", pnginfo=meta)
    return out.getvalue()


def test_repair_compares_pixels_drops_invalid_and_fills_eighth_slot(monkeypatch):
    blobs = [png("red"), png("red", "same pixels"), b"<html>", *(png((i, 0, 0)) for i in range(7))]
    get = MagicMock(side_effect=blobs)
    monkeypatch.setattr(images, "_download", get)
    expected = [URLS[0], *URLS[3:10]]
    assert images.repair_candidates(URLS, URLS[:8], lambda: None) == [
        expected,
        expected[:3],
        expected[:1],
    ]
    assert get.call_count == 10


def test_bad_and_oversized_images_do_not_enter_payload(monkeypatch):
    monkeypatch.setattr(images, "MAX_PIXELS", 10)
    monkeypatch.setattr(
        images,
        "_download",
        MagicMock(side_effect=[TimeoutError(), ProbeFailure("dns"), png("green"), b"bad file"]),
    )
    assert not images.repair_candidates(URLS[:4], URLS[:4], lambda: None)


def test_only_approved_https_sources_and_no_redirects(monkeypatch):
    dns = MagicMock(return_value=["203.0.113.1"])
    monkeypatch.setattr(images, "_resolve_public_ips", dns)
    for url in [
        "http://i5.walmartimages.com/a",
        "https://walmartimages.com.evil.example/a",
        "https://user@walmartimages.com/a",
        "https://walmartimages.com:123/a",
    ]:
        with pytest.raises(ValueError):
            images._download(url, float("inf"))
    dns.assert_not_called()
    conn = MagicMock()
    monkeypatch.setattr(images, "_PinnedHTTPSConnection", MagicMock(return_value=conn))
    response = conn.getresponse.return_value
    response.status = 302
    with pytest.raises(ValueError):
        images._download(URLS[0], float("inf"))
    assert conn.request.call_count == 1
    assert set(conn.request.call_args.kwargs["headers"]) == {"Accept", "Accept-Encoding"}
    response.status = 200
    response.getheader.return_value = str(images.MAX_BYTES + 1)
    with pytest.raises(ValueError):
        images._download(URLS[0], float("inf"))
    response.read1.assert_not_called()
    assert conn.close.call_count == 2


@pytest.fixture
def submit(monkeypatch):
    send = MagicMock()
    monkeypatch.setattr(task, "submit_reserved", send)
    monkeypatch.setattr(
        task, "get_claim", MagicMock(return_value={"attempt_count": 1, "state": "REJECTED"})
    )
    monkeypatch.setattr(task, "prepare_image_retry", MagicMock(return_value=True))
    repair = MagicMock(return_value=[URLS[:3], URLS[:1]])
    monkeypatch.setattr(task, "repair_candidates", repair)
    g = MagicMock()
    g.lookup.return_value = []
    plan = SimpleNamespace(item_id="12345678", listing=SimpleNamespace(images=URLS))

    def run(policy=None):
        policy = policy or PublishPolicy()
        return task._repair_rejected_images(
            MagicMock(),
            {},
            {},
            g,
            plan,
            uuid4(),
            {"images": [{"src": u} for u in URLS[:8]]},
            "test",
            MagicMock(),
            policy,
            MagicMock(),
            send(),
        )

    return run, send, repair, g


@pytest.mark.parametrize(
    "result", [(True, None), (False, None), (False, "WOO_CREATE_INVALID_PARAM")]
)
def test_normal_ambiguous_and_non_image_results_skip_download(submit, result):
    run, send, repair, _ = submit
    send.return_value = result
    assert run() == result
    repair.assert_not_called()
    assert send.call_count == 1


@pytest.mark.parametrize("reason", ["disabled", "exhausted", "unknown"])
def test_policy_and_claim_gates(submit, reason):
    run, send, repair, _ = submit
    send.return_value = (False, ERROR)
    policy = PublishPolicy()
    if reason == "disabled":
        policy = replace(policy, retry_enabled=False)
    elif reason == "unknown":
        task.get_claim.return_value["state"] = "UNKNOWN"
    else:
        task.get_claim.return_value["attempt_count"] = 4
    assert run(policy) == (False, ERROR)
    repair.assert_not_called()


def test_recheck_and_ambiguous_retry_stop(submit):
    run, send, repair, g = submit
    send.side_effect = [(False, ERROR), (False, None)]
    assert run() == (False, None)
    assert send.call_count == 2
    assert g.lookup.call_count == 2
    assert send.call_args.kwargs["retry_images"] == URLS[:3]
    repair.assert_called_once()


@pytest.mark.parametrize("result", ["exists", "failed", "invalid", "race"])
def test_never_recreate_or_send_without_valid_images(submit, result):
    run, send, repair, g = submit
    send.return_value = (False, ERROR)
    if result == "exists":
        g.lookup.return_value = [{"sku": "12345678", "id": 2}]
    elif result == "failed":
        g.lookup.side_effect = TimeoutError()
    elif result == "invalid":
        repair.return_value = []
    else:
        task.prepare_image_retry.return_value = False
    assert not run()[0]
    assert send.call_count == 1
