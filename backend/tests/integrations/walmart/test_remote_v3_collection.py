"""V3 remote collection: complete source-compatible archives, no live dispatch."""

from __future__ import annotations

import csv
import json
from datetime import date
from unittest.mock import Mock

import pytest

from app.integrations.walmart import remote_pipeline
from app.integrations.walmart import remote_v3_collection as v3
from app.integrations.walmart.client import WalmartResult
from app.integrations.walmart.remote_dispatch import DispatchRejected
from app.integrations.walmart.store_server import child_read_exec, store_exec

STORE = "HK2614"
STORE_ID = "123"
RUN = "wmt-v3-synthetic-1"
DAY = date(2026, 12, 15)
KEYS = ("wfs_inventory", "inbound_shipments", "inbound_shipment_items", "inventory_log")


def _config(monkeypatch, gateway):
    monkeypatch.setattr(v3, "reviewed_store_id_map", lambda env: {STORE_ID: STORE})
    monkeypatch.setattr(v3, "collection_store_codes", lambda: frozenset({STORE}))
    monkeypatch.setattr(v3, "build_child_gateway", Mock(return_value=(gateway, Mock())))


def test_all_four_operations_archive_and_convert_with_local_only_recovery(tmp_path, monkeypatch):
    def call(store, key, **kwargs):
        assert store == STORE
        assert kwargs["actor"].store_codes == frozenset({STORE})
        params = kwargs["params"]
        assert params["offset"] == 0
        if key == "wfs_inventory":
            data = {
                "payload": {
                    "inventory": [{"itemInformation": {"itemID": "1234", "gtin": "12345678"}}]
                }
            }
        elif key == "inbound_shipments":
            data = {"payload": [{"shipmentId": "ship-1"}]}
        elif key == "inbound_shipment_items":
            assert params["shipmentId"] == "ship-1"
            data = {"payload": [{"gtin": "12345678", "sku": "A", "itemQty": 2}]}
        else:
            assert key == "inventory_log"
            assert params["gtin"] == "12345678"
            data = {"payload": {"inventoryLog": [{"id": "log-1"}]}}
        return WalmartResult(200, data, request_id="synthetic-request")

    gateway = Mock()
    gateway.call.side_effect = call
    _config(monkeypatch, gateway)
    gtin = tmp_path / "gtins.csv"
    gtin.write_text("store_id,item_id,gtin\n123,1234,\n", encoding="utf-8")
    result = v3.collect_v3(
        store=STORE,
        store_id=STORE_ID,
        run_id=RUN,
        operations=KEYS,
        archive_root=tmp_path,
        day=DAY,
        gtin_csv=gtin,
        guard=lambda: None,
    )
    assert result["files_converted"] == 4
    assert gateway.call.call_count == 4
    destination = tmp_path / "daily" / "20261215" / "walmart" / STORE_ID / RUN
    with (destination / "items.csv").open(encoding="utf-8-sig", newline="") as handle:
        assert next(csv.DictReader(handle))["shipmentId"] == "ship-1"
    with (destination / "inventory_log.csv").open(encoding="utf-8-sig", newline="") as handle:
        assert next(csv.DictReader(handle))["gtin_query"] == "12345678"
    manifest = json.loads((tmp_path / STORE / RUN / "manifest.json").read_text())
    assert manifest["execution_route"] == "child-v3"
    assert manifest["endpoints"]["inventory_log"]["rows"] == 1
    recovered = v3.recover_local_collection(
        store=STORE,
        store_id=STORE_ID,
        run_id=RUN,
        operations=KEYS,
        archive_root=tmp_path,
    )
    assert recovered == result
    assert gateway.call.call_count == 4


def test_invalid_response_never_publishes_partial_archive(tmp_path, monkeypatch):
    gateway = Mock()
    gateway.call.return_value = WalmartResult(200, {"unexpected": []})
    _config(monkeypatch, gateway)
    with pytest.raises(DispatchRejected, match="REMOTE_V3_RESPONSE_SHAPE_INVALID"):
        v3.collect_v3(
            store=STORE,
            store_id=STORE_ID,
            run_id=RUN,
            operations=("wfs_inventory",),
            archive_root=tmp_path,
            day=DAY,
            gtin_csv=None,
            guard=lambda: None,
        )
    assert not (tmp_path / STORE / RUN).exists()
    assert not (tmp_path / "daily").exists()
    assert gateway.call.call_count == 1


def test_repeated_page_and_changed_total_refuse_complete_status():
    page = {
        "payload": {"inventory": [{"i": i} for i in range(100)]},
        "headers": {"totalCount": 201},
    }
    gateway = Mock()
    gateway.call.return_value = WalmartResult(200, page)
    collector = v3.PageCollector(
        gateway, store=STORE, operations=frozenset({"wfs_inventory"}), guard=lambda: None
    )
    with pytest.raises(DispatchRejected, match="REMOTE_V3_REPEATED_PAGE"):
        collector.collect("wfs_inventory", {}, None)
    assert gateway.call.call_count == 2


def test_v3_read_allowlist_does_not_change_legacy_executor():
    request = {
        "v": 1,
        "store": STORE,
        "key": "inventory_log",
        "method": "GET",
        "path": "/v3/fulfillment/inventory-log",
        "response_kind": "json",
        "query": {
            "gtin": "12345678",
            "fromDate": "2026-09-16T00:00:00Z",
            "toDate": "2026-12-15T23:59:59Z",
            "limit": 100,
            "offset": 0,
        },
        "body": None,
    }
    assert child_read_exec.validate("synthetic", request, STORE)[0] == request["path"]
    with pytest.raises(store_exec.Rejected):
        store_exec._validate("synthetic", request, STORE)
    for invalid in (
        {**request, "store": "CN2601"},
        {**request, "method": "POST"},
        {**request, "path": "/v3/items"},
        {**request, "query": {**request["query"], "limit": 101}},
    ):
        opener = Mock()
        reply = child_read_exec.execute("synthetic", invalid, STORE, opener=opener)
        assert reply["sent"] is False
        opener.open.assert_not_called()


@pytest.mark.parametrize(
    ("protected", "run_id"),
    [(False, "wmt-v3-synthetic"), (True, "wmt-synthetic")],
)
def test_claimed_route_cannot_change_during_dispatch(monkeypatch, tmp_path, protected, run_id):
    monkeypatch.setenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED", "1")
    monkeypatch.setattr(remote_pipeline, "require_collection_route", lambda: protected)
    legacy = Mock(side_effect=AssertionError("legacy dispatch"))
    monkeypatch.setattr(remote_pipeline, "collect_with_legacy_worker", legacy)
    with pytest.raises(DispatchRejected, match="REMOTE_COLLECTION_ROUTE_CHANGED"):
        remote_pipeline.collect_store_read_only(
            store_code=STORE,
            operations=("wfs_inventory",),
            archive_root=tmp_path,
            run_id=run_id,
            store_id=STORE_ID,
        )
    legacy.assert_not_called()


def test_removed_store_approval_stops_existing_collection(monkeypatch, tmp_path):
    monkeypatch.setenv("SZZSBJ_WALMART_REMOTE_COLLECTION_ENABLED", "1")
    monkeypatch.setenv("SZZSBJ_WALMART_REMOTE_APPROVED_STORES", STORE)
    monkeypatch.setattr(remote_pipeline, "require_collection_route", lambda: True)
    monkeypatch.setattr(remote_pipeline, "collection_store_codes", lambda: frozenset())

    def collect(**kwargs):
        kwargs["guard"]()
        pytest.fail("collection must not continue after approval removal")

    monkeypatch.setattr(v3, "collect_v3", collect)
    with pytest.raises(DispatchRejected, match="REMOTE_STORE_NOT_APPROVED"):
        remote_pipeline.collect_store_read_only(
            store_code=STORE,
            operations=("wfs_inventory",),
            archive_root=tmp_path,
            run_id=RUN,
            store_id=STORE_ID,
        )
