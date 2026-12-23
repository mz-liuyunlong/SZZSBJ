from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.api import install_api_foundation
from app.core.auth import Principal, get_optional_principal
from app.modules.iam.feishu_service import FeishuDeliveryError
from app.modules.notification_rules import pilot_router
from app.modules.notification_rules import studio_api as api
from app.modules.notification_rules import studio_runtime as rt
from app.modules.notification_rules.studio_sources import DATA, QUERIES, Spec, evaluate
from tests.modules.notification_rules._pg_support import REVISION_0122, alembic, isolated_database

TARGET = "oc_" + "a" * 32
BASE = "/api/business-rules/notification-studio"
STUDIO_MERGE_REVISION = "20261219_0126_notice_main_merge"


def rule():
    return dict(
        k="data_center_task_center",
        name="同步异常",
        account="primary",
        maxAge=60,
        match="全部满足",
        conditions=[dict(key="status", op="属于", value=["失败"])],
        to=[TARGET],
        timing="立即发送",
        time="09:00",
        cooldown="24 小时",
        trigger="首次满足时",
        limit=2,
        quiet=False,
        body="{页面} {业务对象}",
    )


def test_catalog():
    assert set(DATA) == set(QUERIES) and len(DATA) == 8
    spec = Spec.model_validate(rule())
    assert evaluate(spec, {"status": "failed"})
    assert evaluate(spec, {"status": "succeeded"}) is False
    assert evaluate(spec, {}) is None
    with pytest.raises(ValueError):
        Spec.model_validate(dict(rule(), k="pmc_purchase_board"))
    with pytest.raises(ValueError):
        Spec.model_validate(dict(rule(), conditions=[dict(key="elapsed", op="大于", value=True)]))


def seed_main_dependencies(conn):
    """Only the pre-0123 tables used by the settlement and WFS migrations."""
    for ddl in [
        "CREATE TABLE manual_settlement_order_adjustments "
        "(line_key text,status text,kind text,amount_field text)",
        "CREATE TABLE fact_settlement_store_month_items (id uuid PRIMARY KEY)",
        """CREATE TABLE app_permissions (permission_key text PRIMARY KEY,name text,
        group_key text,description text,permission_type text,module_key text,page_key text,
        action_key text,field_key text,risk_level text,sort_order int,is_active bool,
        created_at timestamptz,updated_at timestamptz)""",
        "CREATE TABLE app_role_permissions (permission_key text)",
        "CREATE TABLE ods_api_raw_request_refs (id uuid PRIMARY KEY)",
    ]:
        conn.execute(text(ddl))


def verify_merge(target, engine, first):
    # This fixture seeds only the two notification merge parents' dependencies.
    for rev in (first, STUDIO_MERGE_REVISION):
        result = alembic(target, rev)
        assert result.returncode == 0, result.stderr[-800:]
    with engine.connect() as conn:
        assert conn.scalars(text("SELECT version_num FROM alembic_version")).all() == [
            STUDIO_MERGE_REVISION
        ]
        assert conn.scalar(text("SELECT count(*) FROM app_permissions")) == 4
        assert conn.scalar(text("SELECT to_regclass('ops_notice_heads') IS NOT NULL"))


def test_studio_pg(monkeypatch):
    monkeypatch.setenv("BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED", "true")
    monkeypatch.delenv("SZZSBJ_NOTICE_TARGETS", raising=False)
    monkeypatch.delenv("NOTICE_STUDIO_AUTO_ENABLED", raising=False)
    monkeypatch.delenv("NOTICE_STUDIO_TRIAL_ENABLED", raising=False)
    directory = {"groups": [], "people": []}
    monkeypatch.setattr(rt.live_targets, "fetch_live_targets", lambda **_: directory)
    with isolated_database("studio") as url:
        assert alembic(url, REVISION_0122, command="stamp").returncode == 0
        engine = create_engine(url, hide_parameters=True)
        with engine.begin() as conn:
            seed_main_dependencies(conn)
            conn.execute(
                text("""CREATE TABLE gov_integration_sync_runs (id uuid PRIMARY KEY,
                interface_key text,source_account_ref text,
                provider text,started_at timestamptz,finished_at timestamptz,status text,
                work_items_total int,work_items_failed int,
                work_items_succeeded int,records_seen int, records_written int)""")
            )
        verify_merge(url, engine, "20261216_0124_pmc_wfs_lingxing_shipments")
        factory = sessionmaker(engine)
        with factory.begin() as s:
            for ddl in [
                "CREATE TABLE app_users (id int, username text,display_name text,"
                "is_active bool,is_super_admin bool,feishu_open_id text)",
                "INSERT INTO app_users VALUES (1,'admin','tester',true,true,NULL)",
                "CREATE TABLE gov_integration_sync_configs (source_account_ref text)",
                "INSERT INTO gov_integration_sync_configs VALUES ('primary')",
                """CREATE TABLE dws_purchase_board (order_sn text,order_item_id text,plan_key text,
                source_account_ref text,calculated_at timestamptz,owner_uid text,overdue_days int,
                stage_code text,wfs_not_ready bool, quantity_total int,store_attributed bool,
                due_date date,
                quantity_allocated int,quantity_received int,
                remaining_quantity int,threshold_days int,
                store_id text,store_name text,sku text,owner_name text)""",
            ]:
                s.execute(text(ddl))
        monkeypatch.setattr(pilot_router, "get_session_factory", lambda: factory)
        monkeypatch.setattr(rt, "get_session_factory", lambda: factory)
        app = FastAPI()
        install_api_foundation(app)
        app.include_router(api.router)
        app.dependency_overrides[get_optional_principal] = lambda: Principal("1", frozenset({"*"}))
        c = TestClient(app)
        assert c.get(BASE).json()["data"]["accounts"] == ["primary"]
        cmd = dict(id=str(uuid4()), version=0, action="保存草稿", spec=rule())
        assert c.post(BASE, json=cmd).status_code == 200
        assert c.post(BASE, json=cmd).status_code == 409
        cmd.update(version=1, action="上线")
        monkeypatch.setattr(rt, "application_ready", lambda: False)
        assert c.post(BASE, json=cmd).status_code == 409
        monkeypatch.setattr(rt, "application_ready", lambda: True)
        assert c.post(BASE, json=cmd).status_code == 403

        def unavailable(**_):
            raise rt.live_targets.FeishuTargetsError("FEISHU_DIRECTORY_READ_FAILED")

        with monkeypatch.context() as failed:
            failed.setattr(rt.live_targets, "fetch_live_targets", unavailable)
            assert c.post(BASE, json=cmd).status_code == 503
            assert (
                c.post(BASE + "/trial", json=dict(request_id=str(uuid4()), spec=rule())).status_code
                == 503
            )
        directory["groups"].append(dict(id=TARGET, enabled=True))
        monkeypatch.setenv("NOTICE_STUDIO_AUTO_ENABLED", "false")
        state = c.get(BASE).json()["data"]
        assert state["trial_enabled"] and not state["auto_enabled"]
        assert c.post(BASE, json=cmd).status_code == 409
        assert (
            c.post(
                BASE + "/trial",
                json=dict(request_id=str(uuid4()), spec=dict(rule(), to=["ou_nonexistent"])),
            ).status_code
            == 403
        )
        monkeypatch.setenv("NOTICE_STUDIO_AUTO_ENABLED", "true")
        assert c.post(BASE, json=dict(cmd, spec=dict(rule(), account="other"))).status_code == 403
        assert c.post(BASE, json=dict(cmd, spec=dict(rule(), maxAge=None))).status_code == 422
        assert c.post(BASE, json=cmd).status_code == 200
        payload = dict(request_id=str(uuid4()), spec=rule())
        for _ in range(2):
            assert c.post(BASE + "/trial", json=payload).status_code == 200
        sent = []

        class Sender:
            def send_notice_text(self, *, chat_id, message, delivery_id):
                assert chat_id == TARGET
                sent.append((message, delivery_id))
                if len(sent) == 1:
                    raise FeishuDeliveryError("network_error")
                return "receipt"

        monkeypatch.setattr(rt.FeishuService, "from_settings", lambda: Sender())
        with factory.begin() as s:
            for a, status in [("primary", "failed"), ("primary", "succeeded"), ("other", "failed")]:
                s.execute(
                    text("""INSERT INTO gov_integration_sync_runs VALUES
                 (gen_random_uuid(),'purchasePlanList',:a,'lingxing',now(),now(),:status)"""),
                    dict(a=a, status=status),
                )
        rt.run_studio_tick()
        with factory.begin() as s:
            assert s.scalar(text("SELECT count(*) FROM ops_notice_outbox")) == 2
            s.execute(text("UPDATE ops_notice_outbox SET due_at=now()"))
        rt.run_studio_tick()
        assert len(sent) == 3 and sent[0] == sent[2]
        assert all(
            item["receipt"] == "receipt" for item in c.get(BASE + "/deliveries").json()["data"]
        )
        purchase = dict(
            rule(),
            k="pmc_purchase_board",
            conditions=[dict(key="overdue_days", op="大于", value=2)],
        )
        pub = dict(cmd, id=str(uuid4()), version=0, spec=purchase)
        assert c.post(BASE, json=pub).status_code == 200
        with factory.begin() as s:
            for idx, stage, attributed in [(1, "S3", True), (2, "S1", True), (3, "S2", False)]:
                s.execute(
                    text("""INSERT INTO dws_purchase_board VALUES
                    (:sn,'1','','primary',now(),NULL,4,:stage,true,5,:flag,
                     (now() AT TIME ZONE 'UTC')::date-4)"""),
                    dict(sn=str(idx), stage=stage, flag=attributed),
                )
        rt.run_studio_tick()
        rt.run_studio_tick()
        assert len(sent) == 4 and "逾期天数" in sent[-1][0]
        with factory.begin() as s:
            rt.enqueue(
                s,
                uuid4(),
                "1",
                Spec.model_validate(rule()),
                TARGET,
                "pending",
                datetime.now(UTC),
                UUID(cmd["id"]),
                2,
            )
        assert c.post(BASE, json=dict(cmd, version=2, action="暂停")).status_code == 200
        assert len(c.get(BASE + "/" + cmd["id"] + "/versions").json()["data"]) == 3
        rt.run_studio_tick()
        assert len(sent) == 4
        assert c.get(BASE + "/deliveries").json()["data"][0]["status"] == "blocked"
        person = "ou_" + "b" * 32
        with factory.begin() as s:
            s.execute(
                text(
                    "CREATE TABLE ops_lingxing_owner_user_mappings ("
                    "source_account_ref text,owner_uid text,app_user_id int)"
                )
            )
            s.execute(
                text("INSERT INTO app_users VALUES (2,'owner','owner',true,false,:id)"),
                {"id": person},
            )
            s.execute(
                text("INSERT INTO ops_lingxing_owner_user_mappings VALUES ('primary','abc',2)")
            )
            assert rt.resolve_owner(s, "primary", "abc") == person
            assert not rt.resolve_owner(s, "secondary", "abc")
            assert not rt.resolve_owner(s, "primary", None)
        assert c.get(BASE).json()["data"]["people"][person] == "owner"
        exercise_trial_only(c, factory, monkeypatch, directory, person)
        exercise_connector(app, factory, monkeypatch)
        with factory.begin() as db:
            db.execute(text("INSERT INTO gov_integration_sync_configs VALUES ('secondary')"))
            db.execute(text("UPDATE dws_purchase_board SET store_id='1',store_name='Shop',sku='X'"))
        result = c.get(BASE).json()["data"]
        assert result["accounts"] == ["primary", "secondary"]
        assert all(r["account"] == "primary" for r in result["rules"])
        opts = c.get(BASE + "?scope_page=pmc_purchase_board&scope_kind=store").json()["data"][
            "options"
        ]
        assert opts == [dict(ref="primary", code="1", label="Shop")]
        multi = dict(pub, id=str(uuid4()), spec=dict(purchase, account=None))
        assert c.post(BASE, json=multi).json()["data"]["account"] == ["primary", "secondary"]
        single = dict(
            pub, id=str(uuid4()), spec=dict(purchase, account=None, scope="store", selections=opts)
        )
        assert c.post(BASE, json=single).status_code == 200
        invalid = dict(
            single,
            id=str(uuid4()),
            spec=dict(single["spec"], selections=[dict(opts[0], ref="other")]),
        )
        assert c.post(BASE, json=invalid).status_code == 422
        with factory.begin() as db:
            for ref in ["primary", "secondary", "outside"]:
                db.execute(
                    text("""INSERT INTO dws_purchase_board
                (order_sn,order_item_id,plan_key,source_account_ref,calculated_at,
                 overdue_days,stage_code,store_attributed,due_date,store_id,store_name)
                VALUES ('same','1','',:ref,now(),4,'S2',true,
                (now() AT TIME ZONE 'UTC')::date-4,'1','Shop')"""),
                    dict(ref=ref),
                )
        rt.run_studio_tick()
        rt.run_studio_tick()
        with factory.begin() as db:
            for cmd2, count in [(multi, 2), (single, 1)]:
                assert (
                    db.scalar(
                        text("SELECT count(*) FROM ops_notice_states WHERE rule_id=:id"),
                        dict(id=UUID(cmd2["id"])),
                    )
                    == count
                )
                assert (
                    db.scalar(
                        text("SELECT count(*) FROM ops_notice_outbox WHERE rule_id=:id"),
                        dict(id=UUID(cmd2["id"])),
                    )
                    == count
                )
        with factory.begin() as s:
            s.execute(text("UPDATE ops_notification_rule_maintenance SET maintenance_on=true"))
        assert c.post(BASE + "/trial", json=payload).status_code == 409
        app.dependency_overrides[get_optional_principal] = lambda: Principal("2", frozenset())
        assert c.get(BASE).status_code == 403
        assert c.post(BASE + "/trial", json=payload).status_code == 403
        engine.dispose()


def test_actual_model_projections_and_empty_rollback():
    from sqlalchemy import Column, MetaData, Table

    import app.modules.products.models  # noqa: F401
    from app.modules.data_pages.models import (
        DailySalesItemDayMart,
        ListingManagementCurrentMart,
        OrderProfitSkuDayMart,
    )
    from app.modules.integration_sync.models import IntegrationSyncRun
    from app.modules.pmc_purchase.gate3_models import DwsPurchaseBoard
    from app.modules.product_management.models import ProductManagementPricingCurrent
    from app.modules.sku_detail.models import LingxingSkuIdentity
    from app.modules.wfs_fees.models import WalmartWfsFeeCheck

    with isolated_database("projections") as target:
        assert alembic(target, REVISION_0122, command="stamp").returncode == 0
        engine = create_engine(target, hide_parameters=True)
        with engine.begin() as conn:
            # Replicate actual PG column types without unrelated FK dependencies.
            meta = MetaData()
            for model in (
                DailySalesItemDayMart,
                OrderProfitSkuDayMart,
                ListingManagementCurrentMart,
                WalmartWfsFeeCheck,
                ProductManagementPricingCurrent,
                LingxingSkuIdentity,
                DwsPurchaseBoard,
                IntegrationSyncRun,
            ):
                Table(
                    model.__tablename__,
                    meta,
                    *[
                        Column(c.name, c.type, primary_key=c.primary_key)
                        for c in model.__table__.columns
                    ],
                )
            meta.create_all(conn)
            seed_main_dependencies(conn)
        verify_merge(target, engine, "20261218_0125_notice_studio")
        with engine.begin() as conn:
            day = datetime.now(UTC).date()
            for key, sql in QUERIES.items():
                result = conn.execute(
                    text(sql), dict(account="primary", business_day=day, previous_day=day)
                )
                assert {"obj", "label", "observed", *DATA[key]} <= set(result.keys())
        engine.dispose()
        result = alembic(target, REVISION_0122, command="downgrade")
        assert result.returncode == 0, result.stderr[-550:]
        assert alembic(target, STUDIO_MERGE_REVISION).returncode == 0


def test_schedule_boundaries():
    from datetime import timedelta

    now = datetime(2026, 12, 18, 1, 0, tzinfo=UTC)
    daily = Spec.model_validate(dict(rule(), timing="每日定时"))
    assert rt.due(daily, now, None)
    assert not rt.due(daily, now - timedelta(minutes=1), None)
    assert not rt.due(daily, now + timedelta(minutes=1), now)
    hourly = Spec.model_validate(dict(rule(), timing="每小时汇总"))
    assert not rt.due(hourly, now + timedelta(minutes=50), now)
    assert rt.due(hourly, now + timedelta(hours=1), now)
    quiet = Spec.model_validate(dict(rule(), quiet=True))
    assert not rt.due(quiet, now + timedelta(hours=13), None)


def test_rejects_unsupported_field_op_target():
    for patch in [
        dict(to=["owner"]),
        dict(to=["invalid"]),
        dict(conditions=[dict(key="status", op="小于", value=1)]),
        dict(conditions=[dict(key="status", op="属于", value=["unknown"])]),
        dict(trigger="恢复正常时"),
        dict(maxAge=0),
    ]:
        with pytest.raises(ValueError):
            Spec.model_validate(dict(rule(), **patch))


def test_inventory_template():
    d = dict(
        rule(),
        k="warehouse_inventory_alert",
        conditions=[dict(key="wfs_available_quantity", op="小于", value=8)],
        messageFields=["sales_7d"],
        body="{业务对象} {在途数量} {近14天销量}",
        to=["webhook:" + str(uuid4())],
    )
    spec = Spec.model_validate(d)
    row = dict(label="ABC", wfs_available_quantity=3, sales_7d=25, inbound_quantity=0)
    assert evaluate(spec, row)
    assert rt.render(spec, row) == "ABC · 近7天销量：25件\nABC 0件 暂无数据"
    for bad in [
        dict(to=["webhook:https://example.invalid"]),
        dict(messageFields=["status"]),
        dict(body="{采购阶段}"),
    ]:
        with pytest.raises(ValueError):
            Spec.model_validate(d | bad)


def test_webhook_channels(monkeypatch):
    hook = "webhook:" + str(uuid4())
    monkeypatch.setattr(rt, "application_ready", lambda: False)
    monkeypatch.setenv("BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED", "false")
    assert not rt.channels_ready([hook])
    monkeypatch.setenv("BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED", "true")
    assert rt.channels_ready([hook])
    assert not rt.channels_ready([hook, TARGET])


def exercise_connector(app, factory, monkeypatch):
    from cryptography.fernet import Fernet

    from app.modules.business_connectors import router as robots

    with factory.begin() as db:
        db.execute(
            text("""CREATE TABLE biz_connectors(id uuid primary key,kind text,name text,
        enabled bool,ciphertext text,secret_ciphertext text,config jsonb,created_by text,
        updated_by text,last_test_at timestamptz,last_test_ok bool,updated_at timestamptz)""")
        )
        db.execute(
            text("""CREATE TABLE biz_config_audit(id uuid,actor text,action text,
        object_id text)""")
        )
    key = Fernet(Fernet.generate_key())
    monkeypatch.setattr(robots, "get_business_fernet", lambda: key)
    monkeypatch.setattr(robots, "get_session_factory", lambda: factory)
    app.include_router(robots.router)
    c = TestClient(app)
    path = "/api/business-rules/connectors"
    url = "https://open.feishu.cn/open-apis/bot/v2/hook/synthetic_test_only"
    created = c.post(
        path,
        json=dict(
            kind="feishu_webhook",
            name="测试机器人",
            enabled=True,
            endpoint=url,
            signing_secret="synthetic-signature",
            daily_limit=1,
        ),
    )
    assert created.status_code == 200
    assert "synthetic" not in created.text and "ciphertext" not in created.text
    ident = created.json()["data"]["id"]
    target = "webhook:" + ident
    spec = dict(rule(), to=[target], messageFields=["records_written"], body="{运行状态}")
    payload = dict(spec=spec, request_id=str(uuid4()))
    monkeypatch.setenv("BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED", "false")
    assert c.post(BASE + "/trial", json=payload).status_code == 409
    monkeypatch.setenv("BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED", "true")
    assert c.post(BASE + "/trial", json=payload).status_code == 200
    sent = []
    monkeypatch.setattr(robots, "_post_feishu", lambda row, body: sent.append(body))
    now = datetime.now(UTC)
    with factory.begin() as db:
        row = rt.connector(db, target)
        assert robots._decrypt(row["config"]["webhook_endpoint_ciphertext"]) == url
        assert robots._decrypt(row["secret_ciphertext"]) == "synthetic-signature"
        item = dict(
            target=target,
            body=db.scalar(
                text("select body from ops_notice_outbox where target=:t"), dict(t=target)
            ),
        )
        assert "写入记录数" in item["body"] and "失败" in item["body"]
        assert rt.send_hook(db, item, now) == ("sent", None)
        db.execute(
            text("UPDATE ops_notice_outbox SET first_attempt_at=:n WHERE target=:t"),
            dict(n=now, t=target),
        )
        assert rt.send_hook(db, item, now) == ("blocked", "DAILY_LIMIT")
    assert c.delete(path + "/" + ident).status_code == 200
    assert c.post(BASE + "/trial", json=payload).status_code == 403
    with factory.begin() as db:
        assert rt.send_hook(db, item, now)[0] == "blocked"
    assert len(sent) == 1


def test_directory_without_sending(monkeypatch):
    from types import SimpleNamespace

    from app.modules.notification_rules import live_targets as directory

    settings = SimpleNamespace(
        feishu_bot_enabled=False, feishu_app_id="fixture", feishu_app_secret="fixture"
    )
    monkeypatch.setattr(directory, "get_settings", lambda: settings)
    monkeypatch.setattr(directory, "_CACHED", None)
    monkeypatch.setattr(directory, "_CACHED_UNTIL", 0)
    monkeypatch.delenv("SZZSBJ_FEISHU_DIRECTORY_READ_ENABLED", raising=False)
    with pytest.raises(directory.FeishuTargetsError):
        directory.fetch_live_targets()
    monkeypatch.setenv("SZZSBJ_FEISHU_DIRECTORY_READ_ENABLED", "true")
    client = SimpleNamespace(
        _fetch_tenant_access_token=lambda: "fixture", list_visible_users=lambda: []
    )
    monkeypatch.setattr(directory.FeishuDirectoryService, "from_settings", lambda _: client)
    monkeypatch.setattr(directory, "_list_groups", lambda *_: [])
    assert directory.fetch_live_targets() == {"groups": [], "people": []}


def exercise_trial_only(c, factory, monkeypatch, directory, person):
    trial = BASE + "/trial"
    user = "ou_visible_person"
    directory["people"] = [dict(id=user, enabled=True)]
    before = c.get(BASE).json()["data"]["rules"]
    attempted = []

    class Sender:
        def send_notice_text(self, *, chat_id, message, delivery_id):
            assert message.startswith("【试发】")
            attempted.append(chat_id)
            return "test-receipt"

    with monkeypatch.context() as mp:
        mp.setattr(rt.FeishuService, "from_settings", lambda: Sender())
        mp.setenv("NOTICE_STUDIO_AUTO_ENABLED", "false")
        payload = dict(request_id=str(uuid4()), spec=dict(rule(), to=[TARGET, person, user]))
        assert c.post(trial, json=payload).status_code == 200
        directory["people"] = []
        rt.run_studio_tick()
        assert set(attempted) == {TARGET, person} and len(attempted) == 2
        with factory.begin() as db:
            assert (
                db.scalar(
                    text("select status from ops_notice_outbox where target=:t"), dict(t=user)
                )
                == "blocked"
            )
            db.execute(text("update app_users set is_active=false where id=2"))
        assert (
            c.post(
                trial, json=dict(request_id=str(uuid4()), spec=dict(rule(), to=[person]))
            ).status_code
            == 403
        )
        assert c.get(BASE).json()["data"]["rules"] == before
        over_limit = [f"ou_fixture_{i}" for i in range(10)]
        directory["people"] = [dict(id=t, enabled=True) for t in over_limit]
        assert (
            c.post(
                trial, json=dict(request_id=str(uuid4()), spec=dict(rule(), to=over_limit))
            ).status_code
            == 429
        )
        mp.setenv("NOTICE_STUDIO_TRIAL_ENABLED", "false")
        assert c.post(trial, json=payload).status_code == 409
        mp.setenv("NOTICE_STUDIO_AUTO_ENABLED", "true")
        state = c.get(BASE).json()["data"]
        assert state["auto_enabled"] and not state["trial_enabled"]
        assert c.post(trial, json=payload).status_code == 409


def test_production_mode_defaults_and_emergency_stop(monkeypatch):
    from types import SimpleNamespace

    for key in (
        "BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED",
        "NOTICE_STUDIO_TRIAL_ENABLED",
        "NOTICE_STUDIO_AUTO_ENABLED",
        "SZZSBJ_NOTICE_TARGETS",
    ):
        monkeypatch.delenv(key, raising=False)
    settings = SimpleNamespace(app_env=rt.AppEnvironment.LOCAL)
    monkeypatch.setattr(rt, "get_settings", lambda: settings)
    assert not rt.delivery_enabled(trial=True) and not rt.delivery_enabled(trial=False)
    settings.app_env = rt.AppEnvironment.PRODUCTION
    assert rt.delivery_enabled(trial=True) and rt.delivery_enabled(trial=False)
    monkeypatch.setenv("NOTICE_STUDIO_TRIAL_ENABLED", "true")
    monkeypatch.setenv("NOTICE_STUDIO_AUTO_ENABLED", "true")
    for stop in ("false", "", "invalid"):
        monkeypatch.setenv("BUSINESS_NOTIFICATIONS_OUTBOUND_ENABLED", stop)
        assert not rt.delivery_enabled(trial=True) and not rt.delivery_enabled(trial=False)
