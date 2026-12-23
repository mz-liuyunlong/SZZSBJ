"""Offline fixtures for US uploads, report variants and download contracts."""

import base64

import pytest

from app.integrations.walmart.contracts import (
    ContractError,
    ContractRegistry,
    operation_from_contract,
)
from app.integrations.walmart.public_catalog import reviewed_public_operations
from app.integrations.walmart.public_feed_catalog import (
    DAY,
    FEED_LIMITS,
    HOUR,
    feed_rules,
    reviewed_feed_operations,
)
from app.integrations.walmart.public_report_catalog import REPORT_VERSIONS, report_parameters
from app.integrations.walmart.public_wire import MAX_TRANSFER_BYTES, selected_rules
from app.integrations.walmart.reports_catalog import reports_registry


@pytest.fixture
def registry():
    return ContractRegistry(reviewed_public_operations())


def upload(raw=b"{}", media="application/json"):
    return {
        "file": {
            "filename": "upload.dat",
            "content_type": media,
            "data_base64": base64.b64encode(raw).decode("ascii"),
        }
    }


def price():
    return {
        "MPItemFeedHeader": {"businessUnit": "WALMART_US", "locale": "en", "version": "2.0"},
        "MPItem": [{"Promo&Discount": {"sku": "sample", "price": 2.5}}],
    }


@pytest.mark.parametrize("op", reviewed_feed_operations(), ids=lambda op: op.key)
def test_feed_type_is_bound_to_approval_and_media(registry, op):
    (value,) = op.fields[0].enum
    if value == "PRICE_AND_PROMOTION":
        body = price()
    elif value in {
        "PROGRAM_ACTIONS",
        "WALMART_FUNDED_INCENTIVES_ENROLLMENT",
        "INCENTIVE_ENROLLMENT",
    }:
        body = {"ProgramActionFeedHeader": {"version": "1"}, "ProgramAction": [{"sku": "A"}]}
    elif value == "lagtime":
        body = {"lagTimeHeader": {"version": "1.0"}, "lagTime": [{"sku": "A", "lagTime": 2}]}
    elif value == "OMNI_RICH_MEDIA":
        body = {
            "SupplierItemFeedHeader": {"version": "1"},
            "SupplierItem": [{"Orderable": {"sku": "A"}, "Visible": {"video": {"title": "test"}}}],
        }
    elif value == "RETURNS_OVERRIDES":
        body = upload(b"PK", "application/zip")
    elif value in {"promo", "price", "CPT_SELLER_ELIGIBILITY"}:
        body = upload(b"<feed/>", "application/xml")
    else:
        body = upload()
    params = {"feedType": value}
    if value == "PROGRAM_ACTIONS":
        with pytest.raises(ContractError):
            registry.prepare(op.key, params=params, body=body, allow_writes=True)
        params["requestType"] = "SHIPPING_CONFIG"
    with pytest.raises(ContractError, match="WRITE_NOT_AUTHORIZED"):
        registry.prepare(op.key, params=params, body=body)
    for wrong in (
        {},
        {**params, "feedType": "MP_ITEM" if value == "DELETE_ITEM" else "DELETE_ITEM"},
        {"feedType": value, "url": "external"},
    ):
        with pytest.raises(ContractError):
            registry.prepare(op.key, params=wrong, body=body, allow_writes=True)
    request = registry.prepare(op.key, params=params, body=body, allow_writes=True)
    assert request.is_write and request.query == params
    scope = {
        "CPT_SELLER_ELIGIBILITY": "price",
        "MP_INVENTORY": "inventory",
        "inventory": "inventory",
        "PRICE_AND_PROMOTION": "price",
        "price": "price",
        "promo": "price",
        "PROGRAM_ACTIONS": "shipping",
        "WALMART_FUNDED_INCENTIVES_ENROLLMENT": "incentives",
        "INCENTIVE_ENROLLMENT": "incentives",
        "OMNI_RICH_MEDIA": "items",
        "RETURNS_OVERRIDES": "returns",
        "OMNI_WFS": "wfs_items",
        "lagtime": "shipping",
        "MP_ITEM": "items",
        "MP_ITEM_MATCH": "items",
        "MP_MAINTENANCE": "items",
        "DELETE_ITEM": "items_delete",
        "ITEM": "items",
        "SPLIT_AND_MERGE": "items",
        "MP_VIRTUAL_PACK_BUNDLE": "items",
        "OMNI_MAINTENANCE": "items",
        "MP_ITEM_PRICE_UPDATE": "price",
        "MP_WFS_ITEM": "items",
        "MP_WFS_MAINTENANCE": "items",
        "SKU_TEMPLATE_MAP": "shipping",
        "SHIPPING_OVERRIDES": "shipping",
    }[value]
    assert op.permission == "action:walmart:" + scope + ":write"
    assert request.wire["return_write_response"] is True
    assert selected_rules(request.wire, request.query) == sorted(
        feed_rules(value.upper()), key=lambda rule: rule["group"]
    )
    rebuilt = operation_from_contract(request.contract)
    assert (
        ContractRegistry((rebuilt,))
        .prepare(op.key, params=params, body=body, allow_writes=True)
        .body
        == body
    )


def test_shared_price_quota_and_daily_cap():
    shared = {"group": "feeds.price_shared", "limit": 10, "window_ms": HOUR}
    assert feed_rules("PRICE") == feed_rules("PRICE_AND_PROMOTION") == [shared]
    assert feed_rules("PROMO") == [shared, {"group": "feeds.promo", "limit": 6, "window_ms": DAY}]
    assert len(FEED_LIMITS) == 28
    assert FEED_LIMITS["OMNI_RICH_MEDIA"] == (10, HOUR, 25_000_000)
    assert FEED_LIMITS["RETURNS_OVERRIDES"] == (20, DAY, 400_000)
    with pytest.raises(KeyError):
        feed_rules("UNKNOWN")


def test_mp_inventory_file_boundary(registry):
    def prepare(body):
        return registry.prepare(
            "feed_submit_mp_inventory",
            params={"feedType": "MP_INVENTORY"},
            body=body,
            allow_writes=True,
        )

    assert prepare(upload(b"{}" + b" " * 999998)).content_type == "multipart/form-data"
    for invalid in (
        upload(b"{}" + b" " * 999999),
        upload(b""),
        upload(b"<x/>", "application/xml"),
        {"file": "path"},
        {**upload(), "payload": "second part"},
        {"file": {**upload()["file"], "filename": "../escape"}},
    ):
        with pytest.raises(ContractError):
            prepare(invalid)


def test_price_strict_envelope(registry):
    for item in (
        {"sku": "sample", "price": -1},
        {"sku": "sample", "price": True},
        {"price": 1},
        {"sku": "sample", "price": 2, "extra": 1},
    ):
        body = price()
        body["MPItem"] = [{"Promo&Discount": item}]
        with pytest.raises(ContractError):
            registry.prepare(
                "feed_submit_price_and_promotion",
                params={"feedType": "PRICE_AND_PROMOTION"},
                body=body,
                allow_writes=True,
            )


def test_download_rules(registry, monkeypatch):
    from app.integrations.walmart import file_stage

    monkeypatch.setenv(file_stage.APPROVED_ENV, "1")
    for op in reviewed_public_operations():
        if op.response_kind == "json":
            continue
        assert op.method == (
            "POST" if op.key in {"carrier_label_print", "inbound_label_generate"} else "GET"
        )
        assert op.wire["large_transfer"]
        assert op.wire["max_response_bytes"] == MAX_TRANSFER_BYTES
        assert "download" not in op.wire
    key = "wfs_inventory_reconciliation_download"
    args = {"monthYear": "12-2026", "WM_GLOBAL_VERSION": "3.1"}
    request = registry.prepare(key, params=args)
    assert request.query == {"monthYear": "12-2026"}
    assert request.headers == {"wm_global_version": "3.1"}
    assert selected_rules(request.wire, request.query) == [
        {"group": key, "limit": 1, "window_ms": HOUR}
    ]
    for bad in ({"monthYear": "13-2026"}, {"WM_GLOBAL_VERSION": "3.0"}):
        with pytest.raises(ContractError):
            registry.prepare(key, params={**args, **bad})
    with pytest.raises(ContractError):
        registry.prepare("feed_error_report", params={"feedId": "123", "feedType": "MP_ITEM"})
    with pytest.raises(ContractError):
        registry.prepare("report_schedules_list")
    with pytest.raises(ContractError):
        registry.prepare("seller_response_rate_report", params={"shippingMethod": "ONE_DAY"})


def test_report_pairs_cannot_expand_packaged_approval():
    for name, versions in REPORT_VERSIONS.items():
        expected = 6 if name == "ITEM" else 3 if name == "ITEM_PERFORMANCE" else 1
        assert versions == tuple(f"v{i}" for i in range(1, expected + 1))
        with pytest.raises(ContractError):
            report_parameters(name, f"v{expected + 1}")
    with pytest.raises(ContractError):
        report_parameters("NOT_A_REPORT", "v1")
    params, body = report_parameters("ITEM", "v6")
    assert params == {"reportType": "ITEM", "reportVersion": "v6"} and body == {}
    key = "report_request_create"
    with pytest.raises(ContractError):
        reports_registry(approved_keys=frozenset({key})).prepare(key, params=params, body=body)


def test_performance_v3_exact_window():
    args = {"start": "2024-01-01T00:00:00Z", "end": "2025-12-31T00:00:00Z", "granularity": "DAILY"}
    _, body = report_parameters("ITEM_PERFORMANCE", "v3", **args)
    assert body == {
        "dataStartTime": args["start"],
        "dataEndTime": args["end"],
        "dateGranularity": "DAILY",
    }
    for change in (
        {"end": "2025-12-31T00:00:00.001Z"},
        {"end": "2023-12-31T00:00:00Z"},
        {"start": None},
        {"end": None},
        {"granularity": "YEARLY"},
        {"granularity": None},
        {"start": "2024-02-30T00:00:00Z"},
        {"start": "2024-01-01"},
    ):
        with pytest.raises(ContractError):
            report_parameters("ITEM_PERFORMANCE", "v3", **{**args, **change})
    with pytest.raises(ContractError):
        report_parameters("ITEM_PERFORMANCE", "v2", **args)


def test_workbook_rows_do_not_turn_discovery_into_authorization():
    import csv
    import hashlib
    import json
    import re
    from pathlib import Path
    from urllib.parse import parse_qs

    from app.integrations.walmart import public_catalog
    from app.integrations.walmart.reports_catalog import REPORT_TYPES
    from app.integrations.walmart.unified_api import reviewed_registry

    path = Path(public_catalog.__file__).with_name("public_catalog_coverage.csv")
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    expected = {"API接口": 205, "Reports报表": 46, "Feeds批量操作": 28, "Webhook事件": 19}
    assert [(r["sheet"], int(r["row"])) for r in rows] == [
        (sheet, index) for sheet, size in expected.items() for index in range(2, size + 2)
    ]
    # Pin the five workbook columns, including duplicate events with different uses.
    # Contract review status and evidence can evolve without changing source data.
    columns = ("sheet", "row", "capability", "request", "suggested_frequency")
    snapshot = json.dumps(
        [[row[key] for key in columns] for row in rows], ensure_ascii=False, separators=(",", ":")
    )
    assert hashlib.sha256(snapshot.encode()).hexdigest() == (
        "99b9212eccdfbe4b91e0a579ab91802003bf18dcc0e46831107042ea524ec703"
    )
    registered = reviewed_registry()
    matched = set()
    feeds = set()
    for row in rows:
        assert row["suggested_frequency"] and row["qualification"]
        status = row["status"]
        route = row["request"]
        query = parse_qs(route.partition("?")[2])
        keys = row["operation_keys"].split("|") if row["operation_keys"] else []
        if row["sheet"] == "Webhook事件":
            assert status == "inbound_deferred" and not keys
            continue
        assert status != "inbound_deferred"
        if row["sheet"] == "API接口":
            assert status in {"registered", "path_only", "review", "excluded"}
            if status == "excluded":
                assert not keys
            if status == "path_only":
                assert keys
        for key in keys:
            op = registered.get(key)
            assert re.sub(r"{[^}]+}", "{}", op.method + " " + op.path) == re.sub(
                r"{[^}]+}", "{}", route.partition("?")[0]
            )
        if status == "registered":
            assert len(keys) == 1
            matched.add(keys[0])
        if row["sheet"] == "Feeds批量操作":
            name = query["feedType"][0]
            feeds.add(name)
            assert status in ("quota_only", "registered")
            if keys:
                assert registered.get(keys[0]).fields[0].enum[0].upper() == name
            else:
                assert status == "quota_only"
        if row["sheet"] == "Reports报表":
            if not query:
                assert row["row"] == "10" and status == "review" and not keys
                continue
            name = query["reportType"][0]
            version = query["reportVersion"][0]
            assert version in REPORT_VERSIONS[name]
            if name in REPORT_TYPES and version == "v1":
                assert status == "packaged_v1" and keys == ["report_request_create"]
            else:
                assert status == "registered" and len(keys) == 1
                fields = registered.get(keys[0]).fields
                assert name in fields[0].enum and version in fields[1].enum
    # The workbook uses old paths or methods for these routes and omits legacy cancel.
    outside = {
        "orders_wfs_list",
        "wfs_quantity_recommendations",
        "inbound_quote_create",
        "inbound_booking_create",
        "inbound_booking_delete",
        "inbound_label_generate",
        "inbound_label_download",
        "inbound_bol",
        "sem_item_recommendations",
        "carrier_quote_legacy_cancel",
    }
    assert matched.isdisjoint(outside)
    assert matched | outside == {op.key for op in reviewed_public_operations()}
    assert feeds == set(FEED_LIMITS)


def test_reject_incomplete_media_and_wrong_lagtime_envelopes(registry):
    for field in ("Orderable", "Visible"):
        with pytest.raises(ContractError):
            registry.prepare(
                "feed_submit_omni_rich_media",
                params={"feedType": "OMNI_RICH_MEDIA"},
                body={
                    "SupplierItemFeedHeader": {"version": "1"},
                    "SupplierItem": [{field: {"sku": "one"}}],
                },
                allow_writes=True,
            )
    for name, payload in [
        ("LAGTIME", {"lagTimeHeader": {"version": "1"}, "lagTime": [{"sku": "one"}]}),
        ("lagtime", upload()),
    ]:
        with pytest.raises(ContractError):
            registry.prepare(
                "feed_submit_lagtime", params={"feedType": name}, body=payload, allow_writes=True
            )
