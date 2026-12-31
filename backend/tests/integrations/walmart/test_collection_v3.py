"""Offline V3 collection and artifact recovery, no token or real API."""

import csv
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.integrations.walmart import remote_pipeline as pipeline
from app.integrations.walmart.remote_dispatch import DispatchRejected, verify_result


@pytest.fixture
def case(tmp_path, monkeypatch):
    for name, value in {
        "REMOTE_COLLECTION_ENABLED": "0",
        "REMOTE_ARCHIVE_ROOT": str(tmp_path),
        "REMOTE_APPROVED_STORES": "CN2502",
        "SCF_STORE_ID_MAP": '{"123":"HK2612"}',
        "PUBLIC_EXECUTION_MODE": "protected-shared",
        "REMOTE_CLEANUP_ENABLED": "1",
    }.items():
        monkeypatch.setenv("SZZSBJ_WALMART_" + name, value)
    monkeypatch.delenv("SZZSBJ_WALMART_REMOTE_ROUTES", raising=False)
    gateway = Mock()
    gateway.authorize.return_value = SimpleNamespace(enabled=True, method="GET")
    monkeypatch.setattr(pipeline, "_gateway", lambda: gateway)
    monkeypatch.setattr(pipeline, "_inputs", lambda *a: [("a", "01234567890123")])
    monkeypatch.setattr(pipeline.time, "sleep", lambda x: None)
    monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("external command"))
    args = dict(
        store_id="123",
        store_code="HK2612",
        source_account_ref="acct",
        operations=(
            "wfs_inventory",
            "inbound_shipments",
            "inbound_shipment_items",
            "inventory_log",
        ),
        run_id="wmt-12345678",
        archive_root=tmp_path,
    )
    return gateway, args


def reply(payload, **meta):
    return SimpleNamespace(ok=True, status_code=200, data={"payload": payload, **meta})


def test_four_gets_and_local_recovery(case):
    g, a = case
    g.call.side_effect = [
        reply({"inventory": [{"sku": "one"}]}),
        reply([{"shipmentId": "S"}]),
        reply([{"sku": "two"}]),
        reply({"inventoryLog": [{"id": 1, "qty": 3}]}),
    ]
    assert pipeline.collect_store_read_only(**a)["files_converted"] == 4
    assert [x.args[1] for x in g.call.call_args_list] == list(a["operations"])
    assert g.call.call_args_list[2].kwargs["params"]["shipmentId"] == "S"
    root = a["archive_root"]
    raw = root / a["store_code"] / a["run_id"]
    verify_result(raw, run_id=a["run_id"])
    assert len(list((root / "daily").rglob("*.csv"))) == 4
    assert pipeline.collect_store_read_only(**a, recover=True)["files_converted"] == 4
    assert g.call.call_count == 4
    with pytest.raises(DispatchRejected):
        pipeline.collect_store_read_only(**(a | {"source_account_ref": "other"}), recover=True)
    (raw / "raw/wfs_inventory.jsonl").write_bytes(b"corrupt")
    with pytest.raises(DispatchRejected):
        pipeline.collect_store_read_only(**a, recover=True)
    assert g.call.call_count == 4


def test_missing_local_run_never_restarts(case):
    g, a = case
    with pytest.raises(DispatchRejected):
        pipeline.collect_store_read_only(**a, recover=True)
    g.call.assert_not_called()


def test_checkpoint_resumes_only_missing_page(case):
    g, a = case
    a["operations"] = ("wfs_inventory",)
    g.call.side_effect = [
        reply({"inventory": [{"sku": "A"}]}, headers={"totalCount": 2}),
        reply({"inventory": []}, headers={"totalCount": 2}),
        reply({"inventory": [{"sku": "B"}]}, headers={"totalCount": 2}),
    ]
    with pytest.raises(DispatchRejected):
        pipeline.collect_store_read_only(**a)
    pipeline.collect_store_read_only(**a, recover=True)
    assert [v.kwargs["params"]["offset"] for v in g.call.call_args_list] == [0, 1, 1]


@pytest.mark.parametrize("body", [{}, {"inventory": "bad"}, {"inventory": [{"storeId": "999"}]}])
def test_malformed_or_wrong_store_never_published(case, body):
    g, a = case
    g.call.return_value = reply(body)
    with pytest.raises(DispatchRejected):
        pipeline.collect_store_read_only(**a)
    assert not (a["archive_root"] / "daily").exists()


def test_legacy_and_unapproved_denied(case, monkeypatch):
    g, a = case
    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "legacy")
    with pytest.raises(DispatchRejected):
        pipeline.collect_store_read_only(**a)
    g.call.assert_not_called()


def test_missing_gtin_only_uses_unique_item_in_same_run(case, monkeypatch):
    g, a = case
    a["operations"] = ("wfs_inventory", "inventory_log")
    monkeypatch.setattr(
        pipeline, "_inputs", lambda *a: [("A", ""), ("B", ""), ("A", "01234567890123")]
    )
    g.call.side_effect = [
        reply({"inventory": [{"itemId": "A", "gtin": "01234567890123"}]}),
        reply({"inventoryLog": []}),
    ]
    pipeline.collect_store_read_only(**a)
    assert g.call.call_count == 2
    assert g.call.call_args.kwargs["params"]["gtin"] == "01234567890123"


def test_recovery_rejects_changed_input(case, monkeypatch):
    g, a = case
    a["operations"] = ("wfs_inventory", "inventory_log")
    g.call.side_effect = [reply({"inventory": []}), TimeoutError()]
    with pytest.raises(DispatchRejected):
        pipeline.collect_store_read_only(**a)
    monkeypatch.setattr(pipeline, "_inputs", lambda *a: [("B", "01234567890124")])
    with pytest.raises(DispatchRejected, match="CHECKPOINT"):
        pipeline.collect_store_read_only(**a, recover=True)
    assert g.call.call_count == 2


@pytest.mark.parametrize("target", ["", "relative", "missing", "file"])
def test_unavailable_archive_blocks_before_gateway(case, monkeypatch, target):
    g, a = case
    root = a["archive_root"]
    (root / "file").write_bytes(b"invalid")
    monkeypatch.setenv(
        "SZZSBJ_WALMART_REMOTE_ARCHIVE_ROOT",
        str(root / target) if target in ("missing", "file") else target,
    )
    with pytest.raises(DispatchRejected, match="REMOTE_ARCHIVE_INVALID"):
        pipeline.authorize_reads("HK2612", a["operations"])
    g.authorize.assert_not_called()
    g.call.assert_not_called()


@pytest.mark.parametrize("resume", [False, True])
def test_inventory_overlap_never_publishes(case, resume):
    g, a = case
    a["operations"] = ("wfs_inventory",)

    def page(skus, qty):
        return reply(
            {
                "inventory": [
                    {
                        "itemInformation": {"sku": sku, "itemID": sku},
                        "inventoryData": {"availableUnits": qty},
                    }
                    for sku in skus
                ]
            },
            headers={"totalCount": 4},
        )

    g.call.side_effect = [page("AB", 1), *([TimeoutError()] if resume else []), page("BC", 2)]
    if resume:
        with pytest.raises(DispatchRejected, match="REQUEST_FAILED"):
            pipeline.collect_store_read_only(**a)
    with pytest.raises(DispatchRejected, match="IDENTITY_INVALID"):
        pipeline.collect_store_read_only(**a, recover=resume)
    assert not (a["archive_root"] / "daily").exists()
    assert not (a["archive_root"] / a["store_code"] / a["run_id"]).exists()
    assert [v.kwargs["params"]["offset"] for v in g.call.call_args_list] == (
        [0, 2, 2] if resume else [0, 2]
    )


@pytest.mark.parametrize("nested", [True, False])
def test_inventory_gtin_from_unique_item_only(case, monkeypatch, nested):
    g, a = case
    a["operations"] = ("wfs_inventory", "inventory_log")
    monkeypatch.setattr(
        pipeline, "_inputs", lambda *_: [("1", ""), ("2", ""), ("3", "01234567890123")]
    )

    def item(sku, i, gtin):
        if nested:
            return {"itemInformation": {"itemID": i, "sku": sku, "gtin": gtin}}
        return {"itemId": i, "sku": sku, "gtin": gtin}

    g.call.side_effect = [
        reply(
            {
                "inventory": [
                    item("A", 1, "01234567890121"),
                    item("B", 2, "01234567890122"),
                    item("C", 2, "01234567890124"),
                ]
            }
        ),
        reply({"inventoryLog": [{"id": 1, "sku": "A"}, {"id": 2, "sku": "A"}]}),
        reply({"inventoryLog": []}),
    ]
    pipeline.collect_store_read_only(**a)
    assert [v.kwargs["params"]["gtin"] for v in g.call.call_args_list[1:]] == [
        "01234567890121",
        "01234567890123",
    ]


def _stock_row(offer, sku, inbound):
    return {
        "itemInformation": {
            "sku": sku,
            "offerID": offer,
            "itemID": "test-item",
            "gtin": "01234567890123",
        },
        "inventoryData": {
            "publishingStatus": "Published" if inbound else "WFS Ineligible",
            "inboundUnits": inbound,
            "availableUnits": 0,
        },
    }


@pytest.mark.parametrize("resume", [False, True])
def test_distinct_offers_preserve_stock_without_repeating_movements(case, monkeypatch, resume):
    gateway, args = case
    args["operations"] = ("wfs_inventory", "inventory_log")
    monkeypatch.setattr(pipeline, "_inputs", lambda *a: [("test-item", ""), ("test-item", "")])
    rows = [_stock_row("offer-a", "shared", 20), _stock_row("offer-b", "shared", 0)]
    gateway.call.side_effect = [
        reply({"inventory": rows[:1]}, headers={"totalCount": 2}),
        *([TimeoutError()] if resume else []),
        reply({"inventory": rows[1:]}, headers={"totalCount": 2}),
        reply({"inventoryLog": [{"id": 123, "changedUnits": 20}]}),
    ]
    if resume:
        with pytest.raises(DispatchRejected, match="REQUEST_FAILED"):
            pipeline.collect_store_read_only(**args)
    pipeline.collect_store_read_only(**args, recover=resume)
    root = args["archive_root"]
    raw = root / args["store_code"] / args["run_id"] / "raw/wfs_inventory.jsonl"
    assert [
        json.loads(line)["body"]["payload"]["inventory"][0] for line in raw.read_text().splitlines()
    ] == rows
    (stock_file,) = (root / "daily").rglob("wfs_inventory.csv")
    with stock_file.open(encoding="utf-8-sig", newline="") as fh:
        stock = list(csv.DictReader(fh))
    assert [(r["itemInformation.offerID"], r["inventoryData.inboundUnits"]) for r in stock] == [
        ("offer-a", "20"),
        ("offer-b", "0"),
    ]
    assert sum(int(r["inventoryData.inboundUnits"]) for r in stock) == 20
    assert [
        c.kwargs["params"]["gtin"]
        for c in gateway.call.call_args_list
        if c.args[1] == "inventory_log"
    ] == ["01234567890123"]


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize(
    ("first", "second", "sku"),
    [
        ("offer-a", "offer-a", "different"),
        ("offer-a", "offer-a", "shared"),
        ("offer-a", None, "shared"),
        ("", "offer-b", "shared"),
    ],
)
def test_offer_overlap_or_ambiguous_sku_blocks_publication(case, first, second, sku, resume):
    gateway, args = case
    args["operations"] = ("wfs_inventory",)
    gateway.call.side_effect = [
        reply({"inventory": [_stock_row(first, "shared", 20)]}, headers={"totalCount": 2}),
        *([TimeoutError()] if resume else []),
        reply({"inventory": [{"offerId": second, "sku": sku}]}, headers={"totalCount": 2}),
    ]
    if resume:
        with pytest.raises(DispatchRejected, match="REQUEST_FAILED"):
            pipeline.collect_store_read_only(**args)
    with pytest.raises(DispatchRejected, match="REMOTE_PAGE_IDENTITY_INVALID"):
        pipeline.collect_store_read_only(**args, recover=resume)
    assert not (args["archive_root"] / "daily").exists()
    assert not (args["archive_root"] / args["store_code"] / args["run_id"]).exists()


@pytest.mark.parametrize("invalid", [False, {}, ["offer"], 1.5])
def test_invalid_offer_cannot_override_sku(invalid):
    with pytest.raises(DispatchRejected, match="REMOTE_PAGE_IDENTITY_INVALID"):
        pipeline._inventory_fields(_stock_row(invalid, "shared", 0))


def test_inventory_fallbacks_and_offer_aliases():
    keys = pipeline._InventoryKeys()
    keys.add("", "", "legacy-item")
    with pytest.raises(DispatchRejected):
        keys.add("", "offer", "legacy-item")
    keys = pipeline._InventoryKeys()
    keys.add("", "123", "")
    sku, offer, item, _ = pipeline._inventory_fields({"offerId": 123, "sku": "other"})
    with pytest.raises(DispatchRejected):
        keys.add(sku, offer, item)
    with pytest.raises(DispatchRejected):
        pipeline._inventory_fields({"offerId": "a", "itemInformation": {"offerID": "b"}})
