"""Use only an explicitly selected loopback PostgreSQL sandbox for persistence tests."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.api import install_api_foundation
from app.core.auth import Principal, get_optional_principal
from app.db.session import get_db_session
from app.modules.data_pages.table_views import DAILY_SALES, router
from app.modules.product_management.models import UserTableView
from app.modules.table_views import table_view_router

PATH = DAILY_SALES.path
KEYS = [*DAILY_SALES.fixed, "platform", "date"]
OTHER = "/api/test/other/table-views"


@pytest.fixture
def app():
    api = FastAPI()
    install_api_foundation(api)
    api.include_router(router)
    api.include_router(
        table_view_router(
            replace(
                DAILY_SALES,
                path=OTHER,
                page="test_other",
                permission="page:test:other:view",
                allowed=frozenset(KEYS),
            )
        )
    )
    api.dependency_overrides[get_db_session] = lambda: None
    return api


def test_permissions_contract_and_validation(app):
    client = TestClient(app)
    assert set(app.openapi()["paths"][PATH]) == {"get", "put", "delete"}
    app.dependency_overrides[get_optional_principal] = lambda: None
    assert client.get(PATH).status_code == 401
    app.dependency_overrides[get_optional_principal] = lambda: Principal("1")
    for method in ("GET", "PUT", "DELETE"):
        assert client.request(method, PATH).status_code == 403
    app.dependency_overrides[get_optional_principal] = lambda: Principal(
        "1", frozenset({DAILY_SALES.permission})
    )
    assert client.get(OTHER).status_code == 403
    for invalid in (
        {"keys": []},
        {"keys": KEYS[1:]},
        {"keys": KEYS + ["date"]},
        {"keys": KEYS + ["unregistered"]},
        {"name": "  "},
        {"name": "a" * 41},
        {"principal_ref": "2"},
        {"page_key": "test_other"},
    ):
        response = client.put(PATH, json={"keys": KEYS, **invalid})
        assert response.status_code == 422
        assert response.json()["success"] is False


@pytest.fixture
def database(app):
    port = os.environ.get("TABLE_VIEWS_TEST_PORT")
    if not port:
        pytest.skip("Set TABLE_VIEWS_TEST_PORT for isolated PostgreSQL integration tests")
    schema = "test_views_" + uuid4().hex
    engine = create_engine(
        f"postgresql+psycopg://test646@127.0.0.1:{int(port)}/postgres",
        connect_args={"options": f"-csearch_path={schema}"},
    )
    with engine.begin() as connection:
        connection.exec_driver_sql(f"CREATE SCHEMA {schema}")
        UserTableView.__table__.create(connection)

    def session():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db_session] = session
    try:
        yield TestClient(app)
    finally:
        with engine.begin() as connection:
            connection.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        engine.dispose()


def test_account_page_isolation_and_concurrent_create(app, database):
    client = database

    def login(user):
        app.dependency_overrides[get_optional_principal] = lambda: Principal(
            user, frozenset({DAILY_SALES.permission, "page:test:other:view"})
        )

    login("1")
    template = {"name": " 工作 ", "keys": KEYS}

    def create(_):
        return client.put(PATH, json=template).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(create, range(2))) == [200, 409]
    assert client.put(PATH, json={"keys": KEYS}).status_code == 200
    empty = {"applied": None, "templates": []}
    assert client.get(OTHER).json()["data"] == empty
    assert client.put(OTHER, json=template).status_code == 200
    assert client.put(OTHER, json={"keys": KEYS + ["owner"]}).status_code == 422
    login("2")
    assert client.get(PATH).json()["data"] == empty
    assert client.request("DELETE", PATH, json={"name": "工作"}).status_code == 404
    assert client.put(PATH, json=template).status_code == 200
    login("1")
    assert client.get(PATH).json()["data"] == {
        "applied": KEYS,
        "templates": [{"name": "工作", "keys": KEYS}],
    }
    assert client.request("DELETE", PATH, json={"name": "工作"}).json()["data"] == {
        "applied": KEYS,
        "templates": [],
    }
    assert client.put(PATH, json={"keys": KEYS[:-1]}).json()["data"]["applied"] == KEYS[:-1]
    assert client.get(OTHER).json()["data"]["templates"]
    login("2")
    assert client.get(PATH).json()["data"]["templates"]
