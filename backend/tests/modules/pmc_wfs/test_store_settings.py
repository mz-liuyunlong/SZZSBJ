"""WFS 店铺设置（Rocky 2026-12-08，迁移 0113）。

Unit tests run everywhere; database tests need the disposable domestic_chain_ci cluster
(DOMESTIC_CHAIN_DB_TESTS=1; the CI "Domestic chain" job), never the dev or production database.
Store IDs, accounts and addresses are synthetic.
"""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal, get_optional_principal
from app.db.base import Base
from app.db.model_registry import register_productlist_sync_models
from app.db.session import get_db_session
from app.main import create_app
from app.modules.data_pages.models import LingxingStoreDimension
from app.modules.iam.permission_catalog_v2 import PERMISSION_KEYS
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.pmc_domestic import packing_service
from app.modules.pmc_wfs import store_defaults_router
from app.modules.pmc_wfs.store_defaults import (
    StoreDefaultsService,
    StoreDefaultsUpdate,
    resolve_defaults,
)
from app.modules.pmc_wfs.store_defaults_models import (
    COMMON_STORE,
    SYSTEM_DEFAULTS,
    WfsSettingsChange,
)
from app.modules.pmc_wfs.store_defaults_router import MANAGE_PERMISSION, VIEW_PERMISSION
from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic, _version
from tests.modules.pmc_domestic.test_packing_fee_migration import table_structure

MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "20261208_0113_wfs_store_settings.py"
)
HEAD_0113 = "20261208_0113_wfs_store_settings"
BEFORE_0113 = "20261207_0112_settlement_order_lines_purchase_order_no"
TABLES = ("ref_wfs_store_creation_defaults", "evt_wfs_settings_changes")
ADDRESS = {
    "address_line1": "100 Test Way",
    "city": "Testville",
    "state_code": "CA",
    "postal_code": "90000",
}


def _migration():
    spec = importlib.util.spec_from_file_location("wfs_store_settings_0113", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _update(**overrides) -> StoreDefaultsUpdate:
    body = {
        "transport": "LTL",
        "ship_date_offset": 15,
        "pallet_boxes": 16,
        "mixed_boxes": 0,
        "carrier_opt": "own",
        **overrides,
    }
    return StoreDefaultsUpdate(**body)


# ----- unit -----------------------------------------------------------------------------------


def test_permissions_are_in_the_catalog_and_the_migration():
    keys = {row[0] for row in _migration().PERMISSIONS}
    assert keys == {VIEW_PERMISSION, MANAGE_PERMISSION}
    assert keys <= PERMISSION_KEYS


@pytest.mark.parametrize(
    "bad",
    [
        {"transport": "AIR"},
        {"carrier_opt": "ups"},
        {"ship_date_offset": -1},
        {"pallet_boxes": 0},
        {"return_address": {**ADDRESS, "state_code": "ca"}},
        {"return_address": {**ADDRESS, "postal_code": "9000"}},
        {"return_address": {**ADDRESS, "address_line1": "   "}},
        {"unknown": 1},
    ],
)
def test_update_rejects_bad_values(bad):
    with pytest.raises(ValidationError):
        _update(**bad)


@pytest.mark.parametrize("env", ["local", "test", "production"])
def test_save_is_refused_on_a_database_the_write_guard_does_not_allow(env, monkeypatch):
    """和国内仓所有写入同一道数据库写入保护：被拒时一行都不读不写。"""
    # A URL the guard refuses in every environment (query parameters are never allowed).
    url = make_url("postgresql+psycopg://user:x@127.0.0.1:55432/szzsbj_dev?options=-c%20x=1")
    assert not packing_service.database_write_allowed(env, url)
    monkeypatch.setattr(
        packing_service, "get_settings", lambda: SimpleNamespace(app_env=SimpleNamespace(value=env))
    )
    touched = []
    session = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(engine=SimpleNamespace(url=url)),
        get=lambda *a, **k: touched.append("get"),
        add=lambda *a: touched.append("add"),
        execute=lambda *a, **k: touched.append("execute"),
        scalars=lambda *a, **k: touched.append("scalars"),
        commit=lambda: touched.append("commit"),
    )
    svc = StoreDefaultsService(session, frozenset({"acct"}), None)
    for store_id in (COMMON_STORE, "9900000001"):
        with pytest.raises(ApiError) as caught:
            svc.update(store_id, _update(), "tester")
        assert caught.value.status_code == 403
        assert caught.value.details == {"reason": "LOCAL_DATABASE_ONLY"}
    assert touched == []


# ----- database -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def wfs_engine():
    """One disposable database at alembic head for this module; dropped afterwards."""
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "wfs_store")
    engine = None
    try:
        upgraded = _alembic(url, database, "head")
        assert upgraded.returncode == 0, upgraded.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        drop_database(url, database)


@pytest.fixture
def db(wfs_engine, monkeypatch):
    # The write guard only knows the local dev / test databases; this one is a disposable
    # database on the CI cluster, created and dropped by this module.
    monkeypatch.setattr(packing_service, "database_write_allowed", lambda env, url: True)
    with wfs_engine.connect() as conn:
        outer = conn.begin()
        session = Session(
            bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        try:
            yield session
        finally:
            session.close()
            outer.rollback()


def _stores(s, account, *store_ids):
    for sid in store_ids:
        s.add(
            LingxingStoreDimension(
                source_account_ref=account,
                platform_code_raw="10008",
                platform_code="walmart",
                store_id=sid,
                store_name=f"测试店 {sid}",
                synced_at=datetime.now(UTC),
            )
        )
    s.flush()


def _account():
    return "wfs-store-fixture-" + uuid4().hex


def test_migration_0113_matches_orm(wfs_engine):
    register_productlist_sync_models()
    orm = f"wfs_orm0113_{uuid4().hex[:12]}"
    try:
        with wfs_engine.begin() as c:
            c.execute(text(f'CREATE SCHEMA "{orm}"'))
        with wfs_engine.begin() as c:
            c.execute(text(f'SET LOCAL search_path TO "{orm}"'))
            Base.metadata.create_all(c, tables=[Base.metadata.tables[n] for n in TABLES])
        with wfs_engine.connect() as c:
            assert table_structure(c, "public", TABLES) == table_structure(c, orm, TABLES)
            for key, *_ in _migration().PERMISSIONS:
                count = c.scalar(
                    text("select count(*) from app_permissions where permission_key = :k"),
                    {"k": key},
                )
                assert count == 1
    finally:
        with wfs_engine.begin() as c:
            assert orm.startswith("wfs_orm0113_")
            c.execute(text(f'DROP SCHEMA IF EXISTS "{orm}" CASCADE'))


def test_unsaved_stores_use_the_system_defaults(db):
    account = _account()
    _stores(db, account, "9900000001", "9900000002")
    listed = StoreDefaultsService(db, frozenset({account}), None).list()
    assert [r.store_id for r in listed.common] == [COMMON_STORE]
    assert [r.store_id for r in listed.items] == ["9900000001", "9900000002"]
    for row in [*listed.common, *listed.items]:
        assert row.level == "default"
        assert row.transport == SYSTEM_DEFAULTS["transport"]
        assert row.ship_date_offset == SYSTEM_DEFAULTS["ship_date_offset"]
        assert row.return_address is None and row.updated_by is None
    assert listed.can_manage is False


def test_store_falls_back_to_common_then_its_own_row_wins(db):
    account = _account()
    _stores(db, account, "9900000011", "9900000012")
    svc = StoreDefaultsService(db, frozenset({account}), None)
    svc.update(COMMON_STORE, _update(ship_date_offset=20, return_address=ADDRESS), "tester")
    assert resolve_defaults(db, account, "9900000011")["level"] == "common"
    assert resolve_defaults(db, account, "9900000011")["ship_date_offset"] == 20
    saved = svc.update(
        "9900000012", _update(transport="SMALL_PARCEL", its=True, reason="小包店"), "tester"
    )
    assert saved.level == "store" and saved.transport == "SMALL_PARCEL" and saved.its
    assert saved.return_address is None  # its own row, not merged with common
    listed = {r.store_id: r for r in svc.list().items}
    assert listed["9900000011"].level == "common"
    assert listed["9900000011"].return_address.postal_code == "90000"
    assert listed["9900000012"].level == "store"
    assert listed["9900000012"].updated_by == "tester"
    assert listed["9900000012"].updated_by_name == "tester"  # not an app user: shown as it is


def test_every_save_leaves_a_change_record(db):
    account = _account()
    _stores(db, account, "9900000021")
    svc = StoreDefaultsService(db, frozenset({account}), None)
    svc.update("9900000021", _update(pallet_boxes=10), "first")
    svc.update("9900000021", _update(pallet_boxes=12, reason="托盘改小"), "second")
    rows = db.scalars(
        select(WfsSettingsChange)
        .where(WfsSettingsChange.entity_key == f"{account}:9900000021")
        .order_by(WfsSettingsChange.created_at)
    ).all()
    assert [r.actor for r in rows] == ["first", "second"]
    assert rows[0].before_json is None and rows[0].reason == "按店铺设置建货件默认值"
    assert rows[1].before_json["pallet_boxes"] == 10 and rows[1].after_json["pallet_boxes"] == 12
    assert rows[1].reason == "托盘改小"


def test_stores_outside_the_scope_are_refused(db):
    account, other = _account(), _account()
    _stores(db, account, "9900000031", "9900000032")
    _stores(db, other, "9900000033")
    svc = StoreDefaultsService(db, frozenset({account}), frozenset({"9900000031"}))
    assert [r.store_id for r in svc.list().items] == ["9900000031"]
    for sid in ("9900000032", "9900000033", "not-a-store"):
        with pytest.raises(ApiError) as caught:
            svc.update(sid, _update(), "tester")
        assert caught.value.status_code == 403
    with pytest.raises(ApiError) as caught:
        svc.update(COMMON_STORE, _update(source_account_ref=other), "tester")
    assert caught.value.status_code == 403


def test_common_row_needs_an_account_when_several_are_visible(db):
    a, b = _account(), _account()
    _stores(db, a, "9900000041")
    _stores(db, b, "9900000042")
    svc = StoreDefaultsService(db, frozenset({a, b}), None)
    assert sorted(r.source_account_ref for r in svc.list().common) == sorted([a, b])
    with pytest.raises(ApiError) as caught:
        svc.update(COMMON_STORE, _update(), "tester")
    assert caught.value.status_code == 409
    saved = svc.update(COMMON_STORE, _update(source_account_ref=b, mixed_boxes=2), "tester")
    assert saved.source_account_ref == b and saved.mixed_boxes == 2
    assert resolve_defaults(db, a, "9900000041")["level"] == "default"


def test_routes_need_view_and_manage(db, monkeypatch):
    account = _account()
    _stores(db, account, "9900000051")
    monkeypatch.setattr(store_defaults_router, "store_scope", lambda session, actor: None)
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[require_source_account_scope] = lambda: frozenset({account})
    actor = {"value": Principal(user_id="1", permissions=frozenset())}
    app.dependency_overrides[get_optional_principal] = lambda: actor["value"]
    prefix = "/api/pmc/wfs/store-settings"
    body = {
        "transport": "FTL",
        "ship_date_offset": 7,
        "pallet_boxes": 20,
        "mixed_boxes": 1,
        "carrier_opt": "wm",
    }
    with TestClient(app) as client:
        assert client.get(prefix).status_code == 403
        actor["value"] = Principal(user_id="1", permissions=frozenset({VIEW_PERMISSION}))
        listed = client.get(prefix)
        assert listed.status_code == 200
        assert listed.json()["data"]["can_manage"] is False
        assert client.put(prefix + "/9900000051", json=body).status_code == 403
        actor["value"] = Principal(
            user_id="1", permissions=frozenset({VIEW_PERMISSION, MANAGE_PERMISSION})
        )
        assert client.get(prefix).json()["data"]["can_manage"] is True
        saved = client.put(prefix + "/9900000051", json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["data"]["level"] == "store"
        assert saved.json()["data"]["transport"] == "FTL"
        assert saved.json()["data"]["updated_by"] == "1"
        assert saved.json()["data"]["updated_by_name"]  # app user 1 by name, or "1" if absent
    count = db.scalar(select(func.count()).select_from(WfsSettingsChange))
    assert count >= 1


@pytest.mark.parametrize("table", TABLES)
def test_downgrade_0113_refuses_when_rows_were_written(table):
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, f"wfs0113_{table[:6]}")
    try:
        upgraded = _alembic(url, database, HEAD_0113)
        assert upgraded.returncode == 0, upgraded.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.begin() as c:
                if table == TABLES[0]:
                    c.execute(
                        text(
                            f"insert into {table} (source_account_ref, store_id, transport,"
                            " ship_date_offset, pallet_boxes, mixed_boxes, carrier_opt, its,"
                            " updated_by, updated_at) values"
                            " ('acct', '*', 'LTL', 15, 16, 0, 'own', false, 'fixture', now())"
                        )
                    )
                else:
                    c.execute(
                        text(
                            f"insert into {table} (id, entity, entity_key, after_json, reason,"
                            " actor, created_at) values (:id, 'creation_defaults', 'acct:*',"
                            " '{}', 'fixture', 'fixture', now())"
                        ),
                        {"id": uuid4()},
                    )
        finally:
            engine.dispose()
        refused = _alembic(url, database, BEFORE_0113, command="downgrade")
        assert refused.returncode != 0
        assert "written after 0112; refusing to drop" in refused.stderr, refused.stderr
        assert _version(url, database) == [HEAD_0113]
    finally:
        drop_database(url, database)


def test_downgrade_0113_on_untouched_database_succeeds_and_upgrades_again():
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1 on the dedicated CI cluster
    database = create_database(url, "wfs0113_clean")
    try:
        upgraded = _alembic(url, database, HEAD_0113)
        assert upgraded.returncode == 0, upgraded.stderr
        downgraded = _alembic(url, database, BEFORE_0113, command="downgrade")
        assert downgraded.returncode == 0, downgraded.stderr
        assert _version(url, database) == [BEFORE_0113]
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.connect() as c:
                for table in TABLES:
                    assert c.scalar(text(f"select to_regclass('public.{table}')")) is None
                for key, *_ in _migration().PERMISSIONS:
                    count = c.scalar(
                        text("select count(*) from app_permissions where permission_key = :k"),
                        {"k": key},
                    )
                    assert count == 0
        finally:
            engine.dispose()
        again = _alembic(url, database, HEAD_0113)
        assert again.returncode == 0, again.stderr
        assert _version(url, database) == [HEAD_0113]
    finally:
        drop_database(url, database)
