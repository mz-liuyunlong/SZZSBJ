"""Real disposable PostgreSQL and a mocked Feishu HTTP transport."""

import importlib.util
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, create_engine, make_url, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.api import ApiError, install_api_foundation
from app.core.auth import Principal, enforce_protected_by_default, get_optional_principal
from app.core.config import AppEnvironment
from app.modules.business_connectors import tasks
from app.modules.iam.feishu_service import FeishuDeliveryError, FeishuService
from app.modules.notification_rules import pilot_router, runtime_service
from app.modules.notification_rules import router as rule_routes
from app.modules.notification_rules.engine import RuleSpec
from app.modules.notification_rules.live_targets import FeishuTargetsError
from app.modules.notification_rules.router import new_history_entry, save_rule
from app.modules.notification_rules.runtime_repository import RuntimeRepository
from app.modules.notification_rules.runtime_service import (
    PilotConfig,
    bind_pilot,
    collect,
    deliver_one,
    queue_test,
)

CHAT = "oc_" + "a" * 32
API = "/api/business-rules/notification-rules/pilot"


@pytest.fixture
def factory(monkeypatch: pytest.MonkeyPatch) -> Iterator[sessionmaker[Session]]:
    url = os.getenv("NOTIFICATION_PILOT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires a disposable loopback notification-runtime test database")
    parsed = make_url(url)
    if not (
        parsed.host in {"localhost", "127.0.0.1", "::1"}
        and parsed.database
        and parsed.database.endswith("_test")
        and not parsed.query
    ):
        pytest.fail("Notification test PostgreSQL URL must identify a loopback _test database")
    admin = create_engine(parsed, hide_parameters=True)
    schema = f"notices_{uuid4().hex}"
    with admin.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    engine = create_engine(
        parsed, connect_args={"options": f"-csearch_path={schema}"}, hide_parameters=True
    )
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with engine.begin() as conn:
            baseline(conn)
            migration = (
                Path(__file__).resolve().parents[3]
                / "alembic/versions/20261217_0123_notification_pilot.py"
            )
            module = importlib.util.spec_from_file_location("notification_migration", migration)
            assert module and module.loader
            version = importlib.util.module_from_spec(module)
            module.loader.exec_module(version)
            with Operations.context(MigrationContext.configure(conn)):
                version.upgrade()
        monkeypatch.setattr(pilot_router, "get_session_factory", lambda: session_factory)
        monkeypatch.setattr(runtime_service, "get_session_factory", lambda: session_factory)
        monkeypatch.setattr(
            "app.modules.notification_rules.router.get_session_factory", lambda: session_factory
        )
        yield session_factory
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        admin.dispose()


def baseline(conn: Connection) -> None:
    for ddl in (
        """CREATE TABLE gov_integration_interfaces
           (id uuid PRIMARY KEY, provider text, interface_key text)""",
        """CREATE TABLE gov_integration_sync_configs
           (id uuid PRIMARY KEY, interface_id uuid, source_account_ref text)""",
        """CREATE TABLE gov_integration_sync_runs
           (id uuid PRIMARY KEY, config_id uuid, provider text, interface_key text,
            source_account_ref text, status text, finished_at timestamptz)""",
        """CREATE TABLE biz_connectors
           (id uuid PRIMARY KEY, name text, enabled boolean, kind text)""",
        """CREATE TABLE biz_notification_templates
           (id uuid PRIMARY KEY, event_key text UNIQUE, title text, body_template text,
            enabled boolean, updated_by text, updated_at timestamptz DEFAULT now(),
            version int DEFAULT 1)""",
    ):
        conn.exec_driver_sql(ddl)


def add_config(factory: sessionmaker[Session], account: str = "primary") -> PilotConfig:
    interface_id, config_id = uuid4(), uuid4()
    with factory.begin() as session:
        session.execute(
            text(
                "INSERT INTO gov_integration_interfaces VALUES (:id,'lingxing','purchasePlanList')"
            ),
            {"id": interface_id},
        )
        session.execute(
            text("INSERT INTO gov_integration_sync_configs VALUES (:id,:interface,:account)"),
            {"id": config_id, "interface": interface_id, "account": account},
        )
    return PilotConfig(config_id, CHAT)


def add_run(
    factory: sessionmaker[Session],
    config: PilotConfig,
    when: datetime,
    *,
    account: str = "primary",
    status: str = "failed",
) -> UUID:
    ident = uuid4()
    with factory.begin() as session:
        session.execute(
            text("""INSERT INTO gov_integration_sync_runs
                         VALUES (:id,:config,'lingxing','purchasePlanList',
                                 :account,:status,:when)"""),
            {
                "id": ident,
                "config": config.config_id,
                "account": account,
                "status": status,
                "when": when,
            },
        )
    return ident


def make_rule(chat_id: str = CHAT) -> RuleSpec:
    return RuleSpec.model_validate(
        {
            "name": "采购计划失败",
            "event_key": "sync_failed",
            "condition": {
                "groups": [
                    {
                        "conditions": [
                            {"field": "job_type", "op": "eq", "value": "purchasePlanList"},
                        ]
                    }
                ]
            },
            "recipients": {"group_ids": [chat_id]},
            "policy": {"cooldown_minutes": 60, "send_recovery": False},
        }
    )


def mock_feishu(
    monkeypatch: pytest.MonkeyPatch, *, transient: bool = False
) -> tuple[FeishuService, list[dict]]:
    bot = FeishuService(
        enabled=True,
        base_url="https://feishu.invalid",
        app_id="synthetic",
        app_secret="synthetic",
        timeout_seconds=1,
    )
    calls: list[dict] = []

    def post(url, payload, *, headers):
        if "/tenant_access_token/" in url:
            return {"code": 0, "tenant_access_token": "synthetic-bearer"}
        assert url.endswith("/messages?receive_id_type=chat_id")
        assert headers["Authorization"] == "Bearer synthetic-bearer"
        calls.append(payload)
        if transient and len(calls) == 1:
            raise FeishuDeliveryError("network_error")
        return {"code": 0, "data": {"message_id": "om_synthetic_receipt"}}

    monkeypatch.setattr(bot, "_post_json", post)
    return bot, calls


def test_collect_then_deliver_real_postgres(factory, monkeypatch):
    config = add_config(factory)
    with factory.begin() as session:
        repository = RuntimeRepository(session)
        repository.lock()
        pilot = bind_pilot(
            repository, config, rule_id=uuid4(), version=2, rule=make_rule(), actor="admin"
        )
    assert pilot.activated_at is not None
    when = datetime.now(UTC)
    add_run(factory, config, pilot.activated_at - timedelta(seconds=5))
    add_run(factory, config, when, account="other")
    add_run(factory, config, when, status="succeeded")
    expected = add_run(factory, config, when)
    bot, calls = mock_feishu(monkeypatch)
    monkeypatch.setattr(runtime_service, "configured_pilot", lambda: config)
    monkeypatch.setattr(runtime_service, "pilot_sender", lambda: bot)
    tasks.notification_tick.run()
    tasks.notification_tick.run()
    with factory.begin() as session:
        rows = RuntimeRepository(session).list_deliveries(10)
    assert len(rows) == 1
    assert rows[0]["source_run_id"] == expected
    assert rows[0]["rule_version"] == 2
    assert rows[0]["status"] == "sent"
    assert rows[0]["provider_message_id"] == "om_synthetic_receipt"
    assert len(calls) == 1
    assert calls[0]["receive_id"] == CHAT
    assert calls[0]["uuid"] == str(rows[0]["id"])


def test_retry_keeps_provider_uuid_and_durable_receipt(factory, monkeypatch):
    config = add_config(factory)
    when = datetime.now(UTC)
    request = uuid4()
    bot, calls = mock_feishu(monkeypatch, transient=True)
    with factory.begin() as session:
        repo = RuntimeRepository(session)
        repo.lock()
        first = queue_test(repo, config, request, "admin", when)
        assert queue_test(repo, config, request, "admin", when).id == first.id
        assert deliver_one(repo, config, bot, when)
        assert repo.by_key(f"test:{request}")["status"] == "retry"
    with factory.begin() as session:
        repo = RuntimeRepository(session)
        repo.lock()
        assert deliver_one(repo, config, bot, when + timedelta(minutes=3))
        assert repo.by_key(f"test:{request}")["status"] == "sent"
    assert [call["uuid"] for call in calls] == [str(first.id), str(first.id)]
    assert all("SZZSBJ 通知链路验收" in call["content"] for call in calls)


def test_prior_unknown_result_is_preserved_if_retry_is_rejected(factory, monkeypatch):
    config = add_config(factory)
    when = datetime.now(UTC)
    bot, calls = mock_feishu(monkeypatch, transient=True)
    post = bot._post_json

    def reject_retry(url, payload, *, headers):
        if "/tenant_access_token/" not in url and calls:
            return {"code": 230013}
        return post(url, payload, headers=headers)

    monkeypatch.setattr(bot, "_post_json", reject_retry)
    with factory.begin() as session:
        repo = RuntimeRepository(session)
        request = uuid4()
        queue_test(repo, config, request, "admin", when)
        assert deliver_one(repo, config, bot, when)
        assert deliver_one(repo, config, bot, when + timedelta(minutes=3))
        assert repo.by_key(f"test:{request}")["status"] == "unknown"


def test_pause_blocks_queued_automatic_notification(factory, monkeypatch):
    config = add_config(factory)
    with factory.begin() as session:
        repo = RuntimeRepository(session)
        active = bind_pilot(
            repo, config, rule_id=uuid4(), version=1, rule=make_rule(), actor="admin"
        )
    when = active.activated_at + timedelta(seconds=5)
    add_run(factory, config, when)
    bot, calls = mock_feishu(monkeypatch)
    with factory.begin() as session:
        repo = RuntimeRepository(session)
        collect(repo, config, when)
        repo.pause("admin")
        assert deliver_one(repo, config, bot, when)
        assert repo.list_deliveries(1)[0]["status"] == "blocked"
    assert calls == []


def test_management_api_permissions_activation_and_test_queue(factory, monkeypatch):
    config = add_config(factory)
    monkeypatch.setattr(pilot_router, "configured_pilot", lambda: config)
    monkeypatch.setattr(pilot_router, "require_config", lambda: config)
    monkeypatch.setattr(rule_routes, "configured_pilot", lambda: config)

    def directory_disabled():
        raise FeishuTargetsError("FEISHU_APP_NOT_CONFIGURED_IN_CURRENT_BACKEND")

    monkeypatch.setattr(rule_routes, "fetch_live_targets", directory_disabled)
    saved = save_rule(make_rule(), None, "admin")
    app = FastAPI(dependencies=[Depends(enforce_protected_by_default)])
    install_api_foundation(app)
    app.include_router(pilot_router.router)
    app.include_router(rule_routes.router)
    client = TestClient(app)
    payload = {"rule_id": saved["id"], "expected_version": 1}
    assert client.post(f"{API}/activate", json=payload).status_code == 401
    app.dependency_overrides[get_optional_principal] = lambda: Principal(
        "staff", frozenset({"business-rules:read"})
    )
    assert client.post(f"{API}/activate", json=payload).status_code == 403
    app.dependency_overrides[get_optional_principal] = lambda: Principal("admin", frozenset({"*"}))
    assert client.get(API).json()["data"]["rule_id"] is None
    targets = client.get("/api/business-rules/notification-rules/targets").json()["data"]
    assert targets["source"] == "configured_notification_pilot"
    assert targets["groups"] == [{"id": CHAT, "name": "采购计划试点群", "enabled": True}]
    assert (
        client.post(f"{API}/activate", json={**payload, "expected_version": 2}).status_code == 409
    )
    activated = client.post(f"{API}/activate", json=payload)
    assert activated.status_code == 200, activated.text
    assert activated.json()["data"]["rule_id"] == saved["id"]
    req = {"request_id": str(uuid4())}
    first = client.post(f"{API}/test", json=req)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["status"] == "queued"
    assert client.post(f"{API}/test", json=req).json()["data"]["id"] == first.json()["data"]["id"]
    assert client.get(f"{API}/deliveries").json()["data"][0]["id"] == first.json()["data"]["id"]
    assert client.post(f"{API}/pause").json()["data"]["rule_id"] is None


def test_default_off_and_production_fail_closed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SZZSBJ_NOTIFICATION_PILOT_ENABLED", raising=False)
    monkeypatch.setattr(
        runtime_service, "get_session_factory", lambda: pytest.fail("database touched")
    )
    runtime_service.run_pilot_tick()
    monkeypatch.setenv("SZZSBJ_NOTIFICATION_PILOT_ENABLED", "true")
    monkeypatch.setattr(
        runtime_service, "get_settings", lambda: SimpleNamespace(app_env=AppEnvironment.PRODUCTION)
    )
    runtime_service.run_pilot_tick()


def test_unapproved_account_and_group_rejected(factory):
    wrong_account = add_config(factory, "other")
    config = add_config(factory)
    with factory.begin() as session:
        repository = RuntimeRepository(session)
        with pytest.raises(ApiError) as scope:
            bind_pilot(
                repository,
                wrong_account,
                rule_id=uuid4(),
                version=1,
                rule=make_rule(),
                actor="admin",
            )
        assert scope.value.code == "NOTIFICATION_PILOT_SOURCE_NOT_APPROVED"
        with pytest.raises(ApiError) as target:
            bind_pilot(
                repository,
                config,
                rule_id=uuid4(),
                version=1,
                rule=make_rule("oc_" + "b" * 32),
                actor="admin",
            )
        assert target.value.code == "NOTIFICATION_PILOT_RULE_UNSUPPORTED"
    entry = new_history_entry(1, "admin", make_rule())
    assert entry["spec"]["enabled"] is False
