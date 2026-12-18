"""Offline checks for the PMC WFS shipment board Lingxing syncs (PR-1; synthetic data only)."""

from __future__ import annotations

import ast
import json
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.config import Settings
from app.integrations.lingxing.client import (
    _ENDPOINT_CONTRACTS,
    LingxingCaptureRequest,
    LingxingClientError,
    LingxingPageRequest,
    LingxingReadonlyClient,
)
from app.integrations.lingxing.pmc_wfs_contracts import (
    WFS_SHIPMENT_LIST_ENDPOINT,
    WFS_SHIPPING_LIST_ENDPOINT,
    PmcWfsContractError,
    build_pmc_wfs_page_body,
    pmc_wfs_records,
    pmc_wfs_response_succeeded,
    pmc_wfs_total,
)
from app.modules.integration_sync.execution_registry import EXECUTION_FAMILIES
from app.modules.integration_sync.handlers.lingxing_pmc_wfs_sync import (
    PMC_WFS_HANDLERS,
    PmcWfsSyncError,
    default_window,
    parse_quantity,
    parse_shipment,
    parse_shipping_list,
    parse_time,
    payload_has_warnings,
    row_hash,
    strip_sensitive,
)
from app.modules.integration_sync.handlers.lingxing_wfs_cost_valuation_sync import (
    StoreDirectory,
)
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
)
from app.modules.integration_sync.pmc_wfs_catalog import (
    PMC_WFS_SHIPMENT_SCHEDULE_CRONS,
    PMC_WFS_SYNC_INTERFACE_SPECS,
    PmcWfsSyncInterfaceSpec,
)
from app.modules.integration_sync.schemas import SyncRunCreated, TriggerRequest
from app.modules.integration_sync.service import IntegrationSyncService
from app.modules.pmc_wfs.lingxing_models import (
    PMC_WFS_LINGXING_TABLES,
    LingxingShippingListItem,
    LingxingWfsShipment,
    LingxingWfsShipmentItem,
)

BACKEND_ROOT = Path(__file__).resolve().parents[3]
REVISION = "20261216_0124_pmc_wfs_lingxing_shipments"
PREVIOUS = "20261215_0123_settlement_profit_review_permissions"
EMPTY = StoreDirectory(by_sid={}, by_code={})
STORES = StoreDirectory(by_sid={"880001": "9001"}, by_code={"ZZ0002": "9002", "ZZ0003": "abc"})


def cargo(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "id": "70001",
        "in_bound_order_id": "IB-SYN-1",
        "store_id": "880001",
        "store_name": "ZZ0001-合成店铺",
        "cargo_code": "SYN0000001GDM",
        "cargo_status": "RECEIVING_IN_PROGRESS",
        "status": 3,
        "status_name": "收货中",
        "cargo_sync_status": "1",
        "logistics_code": "SYNFC1",
        "distribution_addresses": "synthetic address",
        "return_addresses": "",
        "creator": "",
        "shipping_list_codes": ["SP-SYN-1", "SP-SYN-1", ""],
        "cargo_create_date": "2026-10-05 10:00:00",
        "update_date": "2026-10-06 09:30:00",
        "to_pending_time": "1759630000000",
        "to_await_time": 0,
        "to_receive_time": "",
        "to_closed_time": None,
        "to_cancelled_time": "0",
        "cargo_good_list": [
            {
                "msku": "SYN-MSKU-1",
                "sku": "SYN-SKU-1",
                "product_name": "合成品",
                "gtin": "00000000000011",
                "declare_num": "10",
                "shipments_num": "",
                "received_num": "0",
                "dameged_qty": None,
            }
        ],
    }
    value.update(overrides)
    return value


def shipping_list(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "shipping_code": "SP-SYN-1",
        "shipping_status": "已发货",
        "order_logistics_status": "运输中",
        "logistics_provider_id": 12,
        "logistics_channel_id": "34",
        "logistics_code": "SYNLC",
        "warehouse_id": 5,
        "head_fee_type": "按SKU数量",
        "creator": "",
        "principal_user_name": "",
        "shipping_remark": "",
        "gmt_create": "2026-10-04 08:00:00",
        "delivery_time": "2026-10-06",
        "actual_delivery_time": "2026-10-06 12:00:00",
        "sail_time": "",
        "expected_arrival_time": "2026-11-01",
        "arrival_time": None,
        "actual_due_ime": "",
        "shipping_first_lets": [{"price": "9.99", "msku": "SYN-MSKU-1"}],
        "shipping_accessories": [{"accessories_price": "1.00"}],
        "shipping_logistics": [
            {
                "logistics_number": "LN-SYN-1",
                "tracking_number": "TN-SYN-1",
                "transportation_cost": "100.00",
                "transportation_currency": "CNY",
            },
            {"logistics_number": "", "tracking_number": ""},
        ],
        "shipping_goods": [
            {
                "cargo_code": "SYN0000001GDM",
                "store_id": "880001",
                "store_name": "ZZ0001-合成店铺",
                "msku": "SYN-MSKU-1",
                "sku": "SYN-SKU-1",
                "product_name": "合成品",
                "shipments_num": "6",
                "apply_num": "",
                "box_num": "1",
                "quantity_in_case": 6,
                "goods_url": "https://example.invalid/a.png",
                "tax_amount": "1.00",
            },
            {
                "cargo_code": "SYN0000001GDM",
                "store_id": "880001",
                "store_name": "ZZ0001-合成店铺",
                "msku": "SYN-MSKU-1",
                "sku": "SYN-SKU-1",
                "shipments_num": "4",
                "apply_num": "",
                "box_num": "1",
            },
        ],
    }
    value.update(overrides)
    return value


# ------------------------------------------------------------------ contract / client
def test_request_body_is_creation_window_only() -> None:
    body = build_pmc_wfs_page_body(
        WFS_SHIPMENT_LIST_ENDPOINT,
        start=date(2026, 1, 1),
        end=date(2026, 12, 15),
        offset=0,
        length=200,
    )
    assert body == {
        "offset": 0,
        "length": 200,
        "start_time": "2026-01-01",
        "end_time": "2026-12-15",
    }
    for path in (WFS_SHIPMENT_LIST_ENDPOINT, WFS_SHIPPING_LIST_ENDPOINT):
        contract = _ENDPOINT_CONTRACTS[path]  # type: ignore[index]
        assert contract.allowed_body_fields == {"offset", "length", "start_time", "end_time"}
        assert contract.required_body_fields == contract.allowed_body_fields
        assert contract.store_field is None
        assert contract.auth_strategy == "query_sign"


@pytest.mark.parametrize(
    ("start", "end", "offset", "length"),
    [
        (date(2026, 10, 2), date(2026, 10, 1), 0, 200),
        (date(2025, 1, 1), date(2026, 10, 1), 0, 200),
        (date(2026, 10, 1), date(2026, 10, 2), -1, 200),
        (date(2026, 10, 1), date(2026, 10, 2), 0, 201),
        (date(2026, 10, 1), date(2026, 10, 2), 0, 0),
    ],
)
def test_request_body_rejects_out_of_contract_values(
    start: date, end: date, offset: int, length: int
) -> None:
    with pytest.raises(PmcWfsContractError):
        build_pmc_wfs_page_body(
            WFS_SHIPPING_LIST_ENDPOINT, start=start, end=end, offset=offset, length=length
        )
    with pytest.raises(PmcWfsContractError):
        build_pmc_wfs_page_body(
            "/cepf/warehouse/api/openApi/other",
            start=date(2026, 1, 1),
            end=date(2026, 1, 2),
            offset=0,
            length=1,
        )


class FakeTokenProvider:
    def get_access_token(self) -> SecretStr:
        return SecretStr("synthetic-access")

    def recover_from_access_error(self, provider_code: int | str) -> SecretStr:
        del provider_code
        return SecretStr("synthetic-access")


def _client(
    *, real_calls: bool, transport: httpx.BaseTransport | None = None
) -> LingxingReadonlyClient:
    settings = Settings.model_validate(
        {
            "APP_ENV": "test",
            "TEST_DATABASE_URL": "postgresql+psycopg://synthetic@db.invalid/synthetic",
            "LINGXING_BASE_URL": "https://provider.invalid",
            "LINGXING_APP_ID": "0123456789ABCDEF",
            "LINGXING_ENABLE_REAL_CALLS": real_calls,
        }
    )
    return LingxingReadonlyClient(
        settings,
        token_provider=FakeTokenProvider(),
        success_evaluator=pmc_wfs_response_succeeded,
        transport=transport,
    )


def _fetch(client: LingxingReadonlyClient, **overrides: object):  # noqa: ANN202
    kwargs: dict[str, object] = {
        "api_path": WFS_SHIPMENT_LIST_ENDPOINT,
        "start_date": date(2026, 10, 1),
        "end_date": date(2026, 10, 2),
        "offset": 0,
        "length": 200,
        "page_no": 1,
        "source_account_ref": "fixture",
        "run_id": "run",
        "work_item_id": "work",
    }
    kwargs.update(overrides)
    return client.fetch_pmc_wfs_page(**kwargs)  # type: ignore[arg-type]


def test_client_refuses_when_real_calls_are_disabled() -> None:
    client = _client(real_calls=False)
    try:
        with pytest.raises(LingxingClientError):
            _fetch(client)
    finally:
        client.close()


def test_client_sends_only_contract_fields_and_generic_fetch_is_refused() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "data": {"records": [], "total": "0"}})

    client = _client(real_calls=True, transport=httpx.MockTransport(handler))
    try:
        shipment = _fetch(client)
        shipping = _fetch(client, api_path=WFS_SHIPPING_LIST_ENDPOINT)
        with pytest.raises(LingxingClientError):
            _fetch(client, length=201)
        with pytest.raises(LingxingClientError):
            _fetch(client, api_path="/basicOpen/multiplatform/query/shippingList")
        page = LingxingPageRequest.model_construct(page_no=1, page_size=1, params=None, body={})
        with pytest.raises(LingxingClientError):
            client.fetch_pages(
                LingxingCaptureRequest(
                    api_path=WFS_SHIPMENT_LIST_ENDPOINT,
                    pages=(page,),
                    store_ids=("fixture",),
                    object_type="pmc_wfs_shipment_list",
                    trace_id="t",
                    run_id="r",
                    batch_id="b",
                )
            )
    finally:
        client.close()
    assert shipment.is_success and shipping.is_success
    assert [request.url.path for request in seen] == [
        WFS_SHIPMENT_LIST_ENDPOINT,
        WFS_SHIPPING_LIST_ENDPOINT,
    ]
    for request in seen:
        assert set(json.loads(request.content)) == {"offset", "length", "start_time", "end_time"}


def test_response_helpers_accept_records_or_list_and_string_total() -> None:
    payload = {"code": 0, "data": {"records": [{}], "total": "5"}}
    assert pmc_wfs_records(payload) == [{}]
    assert pmc_wfs_total(payload) == 5
    assert pmc_wfs_records({"code": 0, "data": {"list": [1]}}) == [1]
    assert pmc_wfs_response_succeeded(WFS_SHIPMENT_LIST_ENDPOINT, None, payload)
    assert not pmc_wfs_response_succeeded(WFS_SHIPMENT_LIST_ENDPOINT, None, {"code": 1, "data": {}})
    assert not pmc_wfs_response_succeeded("/other", None, payload)
    assert pmc_wfs_total({"code": 0, "data": {"records": []}}) is None


# --------------------------------------------------------------------------- parsing
def test_parse_time_reads_beijing_wall_clock_and_epoch_as_utc() -> None:
    assert parse_time("2026-10-05 10:00:00") == datetime(2026, 10, 5, 2, 0, tzinfo=UTC)
    assert parse_time("2026-10-05") == datetime(2026, 10, 4, 16, 0, tzinfo=UTC)
    assert parse_time("2026/10/05 08:00:00") == datetime(2026, 10, 5, 0, 0, tzinfo=UTC)
    assert parse_time("2026-10-05T10:00:00+00:00") == datetime(2026, 10, 5, 10, 0, tzinfo=UTC)
    assert parse_time("1759630000000") == datetime.fromtimestamp(1759630000, UTC)
    assert parse_time(1759630000) == datetime.fromtimestamp(1759630000, UTC)
    for empty in (None, "", "0", 0, "0000-00-00 00:00:00"):
        assert parse_time(empty) is None
    for bad in ("05/10/2026", "12345", True, {"a": 1}):
        with pytest.raises(PmcWfsSyncError):
            parse_time(bad)  # type: ignore[arg-type]


def test_parse_time_treats_abnormal_timestamps_as_unreadable_not_as_a_crash() -> None:
    """#452 复审：超大时间戳、超出 2000～2100 年的时间只算这个字段认不出，不抛别的异常。"""
    for odd in (
        "99999999999999999999",  # 换算溢出
        "253402300800000",  # 10000 年（毫秒）
        "0001-01-01 00:00:00",  # 换 UTC 时溢出
        "1990-01-01",
        "2150-01-01 00:00:00",
        99999999999999999999,
    ):
        with pytest.raises(PmcWfsSyncError):
            parse_time(odd)  # type: ignore[arg-type]
    assert parse_time("2000-01-01 08:00:00") == datetime(2000, 1, 1, 0, 0, tzinfo=UTC)


def test_parse_quantity_keeps_empty_as_null_not_zero() -> None:
    assert parse_quantity(None) is None
    assert parse_quantity("") is None
    assert parse_quantity("0") == 0
    assert parse_quantity("12.00") == 12
    assert parse_quantity(7) == 7
    for bad in ("1.5", "abc", True, [1]):
        with pytest.raises(PmcWfsSyncError):
            parse_quantity(bad)  # type: ignore[arg-type]


def test_parse_shipment_maps_store_times_and_items() -> None:
    header, items = parse_shipment(cargo(), STORES)
    assert header["shipment_id"] == "SYN0000001GDM"
    assert header["store_id"] == "9001"
    assert header["store_key"] == "9001"
    assert header["lingxing_store_id"] == "880001"
    assert header["store_mapping_status"] == "mapped"
    assert header["lingxing_shipment_ref"] == "70001"
    assert header["inbound_order_id"] == "IB-SYN-1"
    assert header["fc_code"] == "SYNFC1"
    assert header["shipping_list_codes"] == ["SP-SYN-1"]
    assert header["lx_created_at"] == datetime(2026, 10, 5, 2, 0, tzinfo=UTC)
    assert header["to_await_at"] is None and header["to_closed_at"] is None
    assert header["to_pending_at"] == datetime.fromtimestamp(1759630000, UTC)
    assert header["return_address"] is None
    item = items[("SYN-MSKU-1", "00000000000011")]
    assert item["declared_qty"] == 10
    assert item["shipped_qty"] is None
    assert item["received_qty"] == 0
    assert item["damaged_qty"] is None
    assert item["store_id"] == "9001"


def test_parse_shipment_unmapped_store_uses_lingxing_store_key() -> None:
    header, items = parse_shipment(cargo(store_id="880404", store_name="ZZ0404-合成"), STORES)
    assert header["store_id"] is None
    assert header["store_mapping_status"] == "unmapped"
    assert header["store_key"] == "lx:880404"
    assert next(iter(items.values()))["store_mapping_status"] == "unmapped"
    # 店铺目录里不是纯数字的 ID 不算映射上（财务约束 store_id 纯数字）
    header, _ = parse_shipment(cargo(store_id="880405", store_name="ZZ0003-合成"), STORES)
    assert header["store_id"] is None
    # 按店铺名前缀映射
    header, _ = parse_shipment(cargo(store_id="880406", store_name="ZZ0002-合成"), STORES)
    assert header["store_id"] == "9002"


def test_parse_shipment_merges_duplicate_item_keys_and_rejects_bad_rows() -> None:
    good = cargo()["cargo_good_list"][0]  # type: ignore[index]
    twice = cargo(
        cargo_good_list=[
            good,
            {**good, "declare_num": "5", "received_num": "", "shipments_num": ""},
        ]
    )
    _, items = parse_shipment(twice, EMPTY)
    assert len(items) == 1
    merged = next(iter(items.values()))
    assert merged["declared_qty"] == 15
    assert merged["received_qty"] == 0
    assert merged["shipped_qty"] is None
    for bad in (
        cargo(cargo_code=""),
        cargo(cargo_good_list=[{"msku": "", "gtin": ""}]),
        cargo(cargo_good_list="x"),
        cargo(cargo_good_list=["x"]),
    ):
        with pytest.raises(PmcWfsSyncError):
            parse_shipment(bad, EMPTY)


def test_dirty_non_key_fields_become_null_with_parse_warnings() -> None:
    """#452 审核 P2：非键字段认不出不挡整批，存 NULL、行上记 parse_warnings。"""
    good = cargo()["cargo_good_list"][0]  # type: ignore[index]
    dirty = cargo(
        update_date="2026-13-01",
        to_receive_time="N/A",
        cargo_status="X" * 80,
        cargo_good_list=[{**good, "received_num": "1.5", "declare_num": "abc"}],
    )
    header, items = parse_shipment(dirty, EMPTY)
    assert header["lx_updated_at"] is None
    assert header["to_receive_at"] is None
    assert header["shipment_status"] is None
    assert header["lx_created_at"] is not None  # 认得出的照常
    assert {w["field"] for w in header["payload_json"]["parse_warnings"]} == {
        "update_date",
        "to_receive_time",
        "cargo_status",
    }
    assert header["row_hash"] == row_hash(dirty)  # 行哈希照旧
    item = next(iter(items.values()))
    assert item["received_qty"] is None and item["declared_qty"] is None
    assert item["payload_json"]["parse_warnings"] == [
        {"field": "declare_num", "raw": "abc"},
        {"field": "received_num", "raw": "1.5"},
    ]
    assert payload_has_warnings(item["payload_json"])
    clean_header, clean_items = parse_shipment(cargo(), EMPTY)
    assert "parse_warnings" not in clean_header["payload_json"]
    assert not payload_has_warnings(next(iter(clean_items.values()))["payload_json"])
    sp_header, sp_items, _ = parse_shipping_list(
        shipping_list(expected_arrival_time="soon", warehouse_id="W" * 70), EMPTY
    )
    assert sp_header["expected_arrival_at"] is None and sp_header["warehouse_id"] is None
    assert len(sp_header["payload_json"]["parse_warnings"]) == 2
    with pytest.raises(PmcWfsSyncError):  # 键字段仍整批失败
        parse_shipping_list(shipping_list(shipping_code=""), EMPTY)


def test_parse_shipping_list_links_cargo_logistics_and_drops_prices() -> None:
    header, items, logistics = parse_shipping_list(shipping_list(), STORES)
    assert header["shipping_list_code"] == "SP-SYN-1"
    assert header["cargo_codes"] == ["SYN0000001GDM"]
    assert header["warehouse_id"] == "5"
    assert header["head_fee_type"] == "按SKU数量"
    assert header["delivery_at"] == datetime(2026, 10, 5, 16, 0, tzinfo=UTC)
    assert header["actual_due_at"] is None
    assert list(logistics) == [("LN-SYN-1", "TN-SYN-1")]
    item = items[("SYN0000001GDM", "880001", "SYN-MSKU-1", "SYN-SKU-1")]
    assert item["lingxing_store_key"] == "880001"
    assert item["shipped_qty"] == 10
    assert item["applied_qty"] is None
    assert item["box_count"] == 2
    assert item["store_id"] == "9001"
    payload = json.dumps(header["payload_json"], ensure_ascii=False)
    for word in (
        "shipping_first_lets",
        "shipping_accessories",
        "9.99",
        "transportation_cost",
        "tax_amount",
        "goods_url",
    ):
        assert word not in payload
    assert "head_fee_type" in payload
    assert "LN-SYN-1" in payload


def test_row_hash_ignores_images_and_prices_but_not_quantities() -> None:
    base = shipping_list()
    assert row_hash(base) == row_hash({**base, "shipping_first_lets": [{"price": "1"}]})
    goods = base["shipping_goods"]  # type: ignore[index]
    changed_url = [{**goods[0], "goods_url": "https://example.invalid/b.png"}, goods[1]]
    assert row_hash(base) == row_hash({**base, "shipping_goods": changed_url})
    changed_qty = [{**goods[0], "shipments_num": "7"}, goods[1]]
    assert row_hash(base) != row_hash({**base, "shipping_goods": changed_qty})
    assert strip_sensitive({"a": {"unit_price": 1, "b": 2}}) == {"a": {"b": 2}}


def test_default_window_is_366_beijing_days_up_to_tomorrow() -> None:
    start, end = default_window(datetime(2026, 12, 14, 17, 0, tzinfo=UTC))  # 北京 12-15 01:00
    assert end == date(2026, 12, 16)
    assert (end - start).days + 1 == 366


# ---------------------------------------------------------------- catalog / tables
def test_catalog_is_default_off_and_dispatchable() -> None:
    assert [spec.interface_key for spec in PMC_WFS_SYNC_INTERFACE_SPECS] == [
        "wfsShipmentList",
        "wfsShippingList",
    ]
    for spec in PMC_WFS_SYNC_INTERFACE_SPECS:
        assert spec.initial_outbound_enabled is False
        assert spec.schedule_enabled is False
        assert spec.default_page_size == 200
        assert EXECUTION_FAMILIES[("lingxing", spec.interface_key)] == "pmc_wfs"
        assert PMC_WFS_HANDLERS[spec.interface_key].handler_key == spec.handler_key
        assert set(spec.target_tables) <= set(PMC_WFS_LINGXING_TABLES)
    assert set(PMC_WFS_SHIPMENT_SCHEDULE_CRONS) == {"wfsShipmentList", "wfsShippingList"}


def _uniques(table: object) -> list[tuple[str, ...]]:
    return [
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints  # type: ignore[attr-defined]
        if constraint.__class__.__name__ == "UniqueConstraint"
    ]


def test_keys_follow_the_prp_contract_without_row_ordinals() -> None:
    shipments = LingxingWfsShipment.__table__
    items = LingxingWfsShipmentItem.__table__
    assert _uniques(shipments) == [("source_account_ref", "store_key", "shipment_id")]
    assert _uniques(items) == [("shipment_ref_id", "msku", "gtin")]
    assert _uniques(LingxingShippingListItem.__table__) == [
        ("shipping_list_ref_id", "cargo_code", "lingxing_store_key", "msku", "local_sku")
    ]
    for table in (shipments, items):
        assert "freight" not in " ".join(table.c.keys())
        for name in ("last_seen_at", "content_changed_at", "missing_since", "row_hash"):
            assert name in table.c
    for name in ("declared_qty", "shipped_qty", "received_qty", "damaged_qty"):
        assert items.c[name].nullable is True
    assert shipments.c.lx_created_at.type.timezone is True


def test_migration_follows_0123_and_creates_only_its_tables() -> None:
    script = ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini")))
    # 头断言只在 test_alembic_scaffold / ci.yml；这里只看 0124 在主链上、前驱是 0123
    assert REVISION in {item.revision for item in script.walk_revisions()}
    assert script.get_revision(REVISION).down_revision == PREVIOUS
    source = (BACKEND_ROOT / "alembic" / "versions" / f"{REVISION}.py").read_text("utf-8")
    tree = ast.parse(source)
    created: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "op"
        ):
            assert node.func.attr in {"create_table", "create_index", "drop_table", "get_bind"}
            if node.func.attr == "create_table":
                first = node.args[0]
                assert isinstance(first, ast.Name)
                created.add(first.id)
    assert created == {
        "SHIPMENTS",
        "SHIPMENT_ITEMS",
        "SHIPPING_LISTS",
        "SHIPPING_LIST_ITEMS",
        "SHIPPING_LIST_LOGISTICS",
    }
    for table in PMC_WFS_LINGXING_TABLES:
        assert f'"{table}"' in source
    downgrade = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "downgrade"
    )
    body = (ast.get_source_segment(source, downgrade) or "").upper()
    assert "ROLLBACK BLOCKED" in body
    assert "DELETE" not in body and "TRUNCATE" not in body


# ------------------------------------------------------------------ bootstrap / enable
@pytest.fixture
def catalog_session():  # noqa: ANN201
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from app.db.base import Base
    from app.modules.integration_sync.models import RawRetentionPolicy

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    try:
        Base.metadata.create_all(
            engine,
            tables=(
                IntegrationInterface.__table__,
                RawRetentionPolicy.__table__,
                IntegrationSyncConfig.__table__,
                IntegrationSyncRun.__table__,
            ),
        )
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def _switches(session) -> dict[str, tuple[bool, bool, bool, str | None]]:  # noqa: ANN001
    rows = session.execute(
        select(IntegrationInterface, IntegrationSyncConfig).join(
            IntegrationSyncConfig, IntegrationSyncConfig.interface_id == IntegrationInterface.id
        )
    ).all()
    return {
        interface.interface_key: (
            interface.outbound_enabled,
            config.is_enabled,
            config.schedule_enabled,
            config.schedule_cron,
        )
        for interface, config in rows
    }


def test_bootstrap_is_default_off_and_enable_is_two_steps(catalog_session) -> None:  # noqa: ANN001
    from app.modules.integration_sync.catalog import (
        PMC_SYNC_SCHEDULE_CRONS,
        IntegrationCatalogService,
    )
    from app.modules.integration_sync.scheduler import validate_cron_expression

    catalog = IntegrationCatalogService(catalog_session)
    result = catalog.bootstrap_pmc_wfs_shipment_governance("primary")
    assert result.interfaces_created == 2 and result.sync_configs_created == 2
    assert _switches(catalog_session) == {
        "wfsShipmentList": (False, False, False, None),
        "wfsShippingList": (False, False, False, None),
    }
    assert catalog.enable_pmc_wfs_shipment_sync("other") is None  # 账号不对：什么都不改
    counts = catalog.enable_pmc_wfs_shipment_sync("primary")
    assert counts == {"interfaces": 2, "scheduled_now": 0, "kept": 0, "schedule_off": 2}
    assert set(_switches(catalog_session).values()) == {(True, True, False, None)}
    # 重跑登记只修目录字段，不关已经打开的开关
    rerun = catalog.bootstrap_pmc_wfs_shipment_governance("primary")
    assert rerun.interfaces_created == 0
    assert set(_switches(catalog_session).values()) == {(True, True, False, None)}
    counts = catalog.enable_pmc_wfs_shipment_sync("primary", schedule=True)
    assert counts is not None and counts["scheduled_now"] == 2
    switches = _switches(catalog_session)
    for key, cron in PMC_WFS_SHIPMENT_SCHEDULE_CRONS.items():
        assert switches[key] == (True, True, True, cron)
        validate_cron_expression(cron)
        assert cron not in PMC_SYNC_SCHEDULE_CRONS.values()


@pytest.mark.parametrize("spec", PMC_WFS_SYNC_INTERFACE_SPECS, ids=lambda spec: spec.interface_key)
@pytest.mark.parametrize(
    ("change", "error"),
    [
        (None, None),
        (("schedule_enabled", False), None),
        (("is_enabled", False), "SYNC_INTERFACE_DISABLED"),
        (("outbound_enabled", False), "SYNC_INTERFACE_DISABLED"),
        (("provider", "other"), "SYNC_PRODUCTLIST_ONLY"),
        (("method", "GET"), "SYNC_PRODUCTLIST_ONLY"),
        (("endpoint_path", "/other"), "SYNC_PRODUCTLIST_ONLY"),
        (("request_kind", "id_batch_page"), "SYNC_PRODUCTLIST_ONLY"),
        (("handler_key", "other"), "SYNC_PRODUCTLIST_ONLY"),
    ],
)
def test_manual_wfs_run_requires_enabled_matching_interface(
    catalog_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    spec: PmcWfsSyncInterfaceSpec,
    change: tuple[str, str | bool] | None,
    error: str | None,
) -> None:
    from app.modules.integration_sync.catalog import IntegrationCatalogService

    catalog = IntegrationCatalogService(catalog_session)
    catalog.bootstrap_pmc_wfs_shipment_governance("primary")
    catalog.enable_pmc_wfs_shipment_sync("primary", schedule=True)
    interface, config = catalog_session.execute(
        select(IntegrationInterface, IntegrationSyncConfig)
        .join(IntegrationSyncConfig)
        .where(IntegrationInterface.interface_key == spec.interface_key)
    ).one()
    if change:
        field, value = change
        target = config if field in {"is_enabled", "schedule_enabled"} else interface
        setattr(target, field, value)
        catalog_session.commit()

    schedule = (config.schedule_enabled, config.schedule_cron, config.next_run_at)
    service = IntegrationSyncService(catalog_session)
    # The event table uses PostgreSQL JSONB. Keep the catalog and run inserts real.
    add_event = Mock()
    monkeypatch.setattr(service.repository, "add_event", add_event)

    def trigger() -> SyncRunCreated:
        return service.create_manual_run(
            config.id,
            TriggerRequest(reason="synthetic"),
            actor_ref="synthetic-user",
            request_id="synthetic-request",
            account_refs=frozenset({"primary"}),
        )

    if error:
        with pytest.raises(ApiError) as exc:
            trigger()
        assert (exc.value.status_code, exc.value.code) == (409, error)
        assert catalog_session.scalar(select(IntegrationSyncRun)) is None
        add_event.assert_not_called()
        return

    created = trigger()
    run = catalog_session.get(IntegrationSyncRun, created.run_id)
    assert run is not None
    assert (run.interface_key, run.trigger_type, run.status) == (
        spec.interface_key,
        "manual",
        "queued",
    )
    assert run.config_id == config.id and run.source_account_ref == "primary"
    assert run.window_start is None and run.window_end is None
    assert (config.schedule_enabled, config.schedule_cron, config.next_run_at) == schedule
    add_event.assert_called_once()
