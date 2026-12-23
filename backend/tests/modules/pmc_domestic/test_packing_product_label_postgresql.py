"""产品标签接口、分开计次和迁移 0132（PRP pmc-domestic-packing-product-label §5）。

在一次性的 domestic_chain_ci 库上跑（DOMESTIC_CHAIN_DB_TESTS=1，CI「Domestic chain」作业），
夹具沿用 test_packing_fee；GTIN / MSKU 都是测试值。
"""

import io
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.main import create_app
from app.modules.data_pages.models import WalmartListingDimension as Listing
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.pmc_domestic import packing_service
from app.modules.pmc_domestic.packing_print import record_prints
from app.modules.pmc_domestic.warehouse_models import PackingPrintLog
from app.modules.pmc_domestic.warehouse_service import WarehouseService
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version
from tests.modules.pmc_domestic.test_packing_fee import (  # noqa: F401  (fixtures)
    fee_db,
    fee_engine,
    seed,
)

VIEW = "page:pmc:domestic-warehouse-board:view"
PREFIX = "/api/pmc/domestic/packing-warehouse"
GOOD_GTIN = "00614141000036"  # 公开示例号，校验位正确
REV_0132 = "20261223_0132_domestic_packing_print_kind"
REV_0131 = "20261222_0131_wfs_ref"


def _labelled(db, **snapshot):
    """seed() 的单（快照 GTIN 校验位是错的），按需改快照里的 GTIN / MSKU。"""
    account, order, _box, _lines = seed(db)
    if snapshot:
        order.snapshot_json = {**order.snapshot_json, **snapshot}
        db.flush()
    db.add(
        Listing(
            source_account_ref=account,
            store_id=order.store_id,
            item_id=order.item_id,
            local_sku=order.sku,
            msku=order.snapshot_json["msku"],
            gtin=GOOD_GTIN,
            title="Wooden Tray",
            synced_at=sa.func.now(),
        )
    )
    db.flush()
    return account, order, frozenset({account})


def test_seed_order_with_a_wrong_check_digit_is_blocked_everywhere(fee_db):  # noqa: F811
    db = fee_db
    _account, order, scope = _labelled(db)
    row = WarehouseService(db).detail(order.id, scope)
    assert row.label_ready is False
    assert row.label_block_reason == "PACKING_LABEL_GTIN_INVALID"
    with pytest.raises(ApiError) as refused:
        WarehouseService(db).product_label(order.id, scope)
    assert refused.value.code == "PACKING_LABEL_GTIN_INVALID" and refused.value.status_code == 422
    with pytest.raises(ApiError) as counted:
        record_prints(db, [order.id], "fixture", scope, "product_label")
    assert counted.value.code == "PACKING_LABEL_GTIN_INVALID"
    assert db.scalar(sa.select(sa.func.count()).select_from(PackingPrintLog)) == 0


def test_label_opens_are_counted_apart_from_packing_slip_prints(fee_db):  # noqa: F811
    db = fee_db
    _account, order, scope = _labelled(db, gtin=GOOD_GTIN)
    record_prints(db, [order.id], "printer", scope)
    opened = record_prints(db, [order.id], "packer", scope, "product_label")
    again = record_prints(db, [order.id], "packer", scope, "product_label")
    assert opened.kind == "product_label" and opened.items[0].print_count == 1
    assert again.items[0].print_count == 2
    row = WarehouseService(db).detail(order.id, scope)
    assert row.label_ready is True and row.label_block_reason is None
    assert row.print_count == 1 and row.last_printed_by == "printer"  # 打包单口径不变
    assert row.label_open_count == 2 and row.label_last_opened_by == "packer"
    assert row.version == 1  # 计次不改打包单
    kinds = db.scalars(
        sa.select(PackingPrintLog.kind).where(PackingPrintLog.order_id == order.id)
    ).all()
    assert sorted(kinds) == ["packing_slip", "product_label", "product_label"]


def test_label_count_takes_exactly_one_visible_order(fee_db):  # noqa: F811
    db = fee_db
    _account, order, scope = _labelled(db, gtin=GOOD_GTIN)
    _other_account, other, other_scope = _labelled(db, gtin=GOOD_GTIN)
    with pytest.raises(ApiError) as two:
        record_prints(db, [order.id, other.id], "x", scope | other_scope, "product_label")
    assert two.value.status_code == 422
    with pytest.raises(ApiError) as hidden:
        record_prints(db, [order.id], "x", other_scope, "product_label")
    assert hidden.value.status_code == 404


def _client(db, account, actor):
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({account})
    app.dependency_overrides[get_optional_principal] = lambda: actor["value"]
    return TestClient(app)


def test_label_endpoint_serves_an_inline_pdf_and_the_count_route_records_it(fee_db):  # noqa: F811
    db = fee_db
    account, order, _scope = _labelled(db, gtin=GOOD_GTIN, msku="TEST-MSKU-1A")
    actor = {"value": Principal(user_id="packer", permissions=frozenset({VIEW}))}
    with _client(db, account, actor) as client:
        got = client.get(f"{PREFIX}/orders/{order.id}/product-label.pdf")
        assert got.status_code == 200
        assert got.headers["content-type"] == "application/pdf"
        assert got.headers["content-disposition"] == (
            'inline; filename="TEST-MSKU-1A_00614141000036.pdf"'
        )
        assert got.headers["cache-control"] == "no-store"
        assert got.headers["x-content-type-options"] == "nosniff"
        text_ = PdfReader(io.BytesIO(got.content)).pages[0].extract_text()
        assert GOOD_GTIN in text_ and "TEST-SKU" in text_ and "TEST-MSKU-1A" not in text_
        assert "Wooden Tray" in text_ and "CN" in text_
        # 打开标签本身不写库
        assert db.scalar(sa.select(sa.func.count()).select_from(PackingPrintLog)) == 0
        counted = client.post(
            f"{PREFIX}/print-logs", json={"order_ids": [str(order.id)], "kind": "product_label"}
        )
        assert counted.status_code == 200
        assert counted.json()["data"]["kind"] == "product_label"
        assert counted.json()["data"]["items"][0]["print_count"] == 1
        detail = client.get(f"{PREFIX}/orders/{order.id}").json()["data"]
        assert detail["label_open_count"] == 1 and detail["print_count"] == 0
        assert client.get(f"{PREFIX}/orders/{uuid4()}/product-label.pdf").status_code == 404
        actor["value"] = Principal(user_id="nobody", permissions=frozenset())
        assert client.get(f"{PREFIX}/orders/{order.id}/product-label.pdf").status_code == 403


@pytest.mark.parametrize(
    ("snapshot", "code"),
    [
        ({"gtin": None}, "PACKING_LABEL_GTIN_MISSING"),
        ({"gtin": "00000000000001"}, "PACKING_LABEL_GTIN_INVALID"),
        ({"gtin": GOOD_GTIN, "msku": None}, "PACKING_LABEL_MSKU_MISSING"),
        ({"gtin": GOOD_GTIN, "msku": "测试-1A"}, "PACKING_LABEL_MSKU_INVALID"),
        ({"gtin": GOOD_GTIN}, None),
    ],
)
def test_list_flag_and_endpoint_always_agree(fee_db, snapshot, code):  # noqa: F811
    db = fee_db
    account, order, _scope = _labelled(db, **snapshot)
    actor = {"value": Principal(user_id="packer", permissions=frozenset({VIEW}))}
    with _client(db, account, actor) as client:
        listed = client.get(f"{PREFIX}/orders?status=all&page_size=200").json()["data"]["items"]
        row = next(item for item in listed if item["id"] == str(order.id))
        got = client.get(f"{PREFIX}/orders/{order.id}/product-label.pdf")
        if code is None:
            assert row["label_ready"] is True and row["label_block_reason"] is None
            assert got.status_code == 200
        else:
            assert row["label_ready"] is False and row["label_block_reason"] == code
            assert got.status_code == 422 and got.json()["error"]["code"] == code


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("msku", "OTHER", "PACKING_LABEL_LISTING_MISMATCH"),
        ("local_sku", "OTHER", "PACKING_LABEL_LISTING_MISMATCH"),
        ("gtin", "00012345678905", "PACKING_LABEL_LISTING_MISMATCH"),
        ("source_account_ref", "OTHER", "PACKING_LABEL_LISTING_MISMATCH"),
        ("store_id", "OTHER", "PACKING_LABEL_LISTING_MISMATCH"),
        ("item_id", "OTHER", "PACKING_LABEL_LISTING_MISMATCH"),
        ("title", "", "PACKING_LABEL_TEXT_INVALID"),
    ],
)
def test_mismatch_blocks_label_and_count(fee_db, field, value, reason):  # noqa: F811
    db = fee_db
    account, order, scope = _labelled(db, gtin=GOOD_GTIN)
    listing = db.scalars(sa.select(Listing).where(Listing.source_account_ref == account)).one()
    setattr(listing, field, value)
    db.flush()
    service = WarehouseService(db)
    assert service.detail(order.id, scope).label_block_reason == reason
    with pytest.raises(ApiError) as refused:
        service.product_label(order.id, scope)
    assert refused.value.code == reason
    with pytest.raises(ApiError) as counted:
        record_prints(db, [order.id], "fixture", scope, "product_label")
    assert counted.value.code == reason
    assert db.scalar(sa.select(sa.func.count()).select_from(PackingPrintLog)) == 0


def test_migration_0132_defaults_old_rows_and_refuses_to_drop_label_rows(monkeypatch):
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "packing_0132")
    try:
        assert _alembic(url, database, REV_0131).returncode == 0
        monkeypatch.setattr(packing_service, "database_write_allowed", lambda env, url: True)
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with Session(engine) as db:
                _account, order, _box, _lines = seed(db)
                db.commit()
                order_id = order.id
            with engine.begin() as c:  # 0131 时代的一笔打印（还没有 kind 列）
                c.execute(
                    text(
                        "insert into ops_domestic_packing_print_logs "
                        "(id, order_id, batch_id, printed_by, printed_at) "
                        "values (:id, :order_id, :batch, 'fixture', now())"
                    ),
                    {"id": uuid4(), "order_id": order_id, "batch": uuid4()},
                )
            upgraded = _alembic(url, database, REV_0132)
            assert upgraded.returncode == 0, upgraded.stderr
            with engine.connect() as c:
                assert c.scalar(text("select kind from ops_domestic_packing_print_logs")) == (
                    "packing_slip"
                )
            with engine.begin() as c, pytest.raises(sa.exc.IntegrityError):
                c.execute(text("update ops_domestic_packing_print_logs set kind = 'other'"))
            with engine.begin() as c:
                c.execute(
                    text(
                        "insert into ops_domestic_packing_print_logs "
                        "(id, order_id, batch_id, printed_by, printed_at, kind) "
                        "values (:id, :order_id, :batch, 'fixture', now(), 'product_label')"
                    ),
                    {"id": uuid4(), "order_id": order_id, "batch": uuid4()},
                )
            refused = _alembic(url, database, REV_0131, command="downgrade")
            assert refused.returncode != 0
            assert "refusing to drop kind" in refused.stderr, refused.stderr
            assert _version(url, database) == [REV_0132]
            with engine.begin() as c:
                c.execute(
                    text("delete from ops_domestic_packing_print_logs where kind = 'product_label'")
                )
            down = _alembic(url, database, REV_0131, command="downgrade")
            assert down.returncode == 0, down.stderr
            with engine.connect() as c:
                columns = {
                    col["name"]
                    for col in sa.inspect(c).get_columns("ops_domestic_packing_print_logs")
                }
                assert "kind" not in columns
                assert c.scalar(text("select count(*) from ops_domestic_packing_print_logs")) == 1
            again = _alembic(url, database, REV_0132)
            assert again.returncode == 0, again.stderr
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
