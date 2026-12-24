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
from app.modules.notification_rules.studio_sources import DATA, QUERIES, SCOPES, Spec, evaluate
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
    assert set(DATA) == set(QUERIES) and len(DATA) == 12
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
    monkeypatch.delenv("<repo>_NOTICE_TARGETS", raising=False)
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
                work_items_succeeded int,records_seen int, records_written int,
                trigger_type text)""")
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
                store_id text,store_name text,sku text,owner_name text,
                purchase_cycle_days int,sku_cycle_days numeric,sku_cycle_unstable bool,
                approval_cycle_days int,amount_allocated numeric,unit_price numeric,
                progress_ratio numeric)""",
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
            item["receipt"] is None and item["target"] == "***"
            for item in c.get(BASE + "/deliveries").json()["data"]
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
        assert len(sent) == 3 and sent[1][0] == rt.privacy.GENERIC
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
        assert len(sent) == 3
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
                    == 0  # purchase conditions cannot trigger group messages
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
        LingxingStoreDimension,
        ListingManagementCurrentMart,
        OrderProfitSkuDayMart,
    )
    from app.modules.integration_sync.models import IntegrationSyncRun
    from app.modules.new_products.models import (
        NewProductPerformanceCurrent,
        NewProductRegistry,
        NewProductTrackingCurrent,
    )
    from app.modules.pmc_purchase.gate3_models import DwsPurchaseBoard
    from app.modules.product_management.models import ProductManagementPricingCurrent
    from app.modules.sem_ads.models import WalmartSemPerformanceDaily
    from app.modules.settlement_profit.models import ReviewAcceleratorSnapshot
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
                LingxingStoreDimension,
                WalmartSemPerformanceDaily,
                ReviewAcceleratorSnapshot,
                NewProductRegistry,
                NewProductPerformanceCurrent,
                NewProductTrackingCurrent,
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
        assert item["body"] == "trial-v2"
        item["body"] = rt.privacy.TRIAL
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
        "<repo>_NOTICE_TARGETS",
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


OLD_FIELDS = {
    "pmc_purchase_board": [
        "overdue_days",
        "stage_code",
        "wfs_not_ready",
        "quantity_total",
        "quantity_allocated",
        "quantity_received",
        "remaining_quantity",
        "threshold_days",
    ],
    "data_center_task_center": [
        "status",
        "interface_key",
        "elapsed",
        "work_items_total",
        "work_items_failed",
        "work_items_succeeded",
        "records_seen",
        "records_written",
    ],
    "products_listing_management": [
        "wfs_available_quantity",
        "inbound_quantity",
        "sales_7d",
        "available_quantity",
        "sales_14d",
        "sales_30d",
        "average_rating",
        "review_count",
    ],
    "sales_daily_sales": [
        "sales_amount",
        "order_count",
        "sales_qty",
        "return_qty",
        "gross_sales_qty",
        "gross_order_count",
        "wfs_available_quantity",
    ],
    "sales_order_profit": [
        "gross_profit_amount",
        "sales_amount",
        "refund_amount",
        "sales_qty",
        "order_count",
        "return_qty",
        "store_count",
        "item_count",
    ],
    "warehouse_wfs_fee_alert": ["status", "lingxing_rows", "report_rows", "row_gap"],
    "products_product_management": [
        "calculation_status",
        "suggested_price_usd",
        "minimum_price_usd",
        "wfs_fulfillment_fee_usd",
        "estimated_storage_fee_usd",
        "clearance_price_usd",
        "package_volume_cuft",
    ],
    "warehouse_inventory_alert": [
        "wfs_available_quantity",
        "inbound_quantity",
        "sales_7d",
        "available_quantity",
        "sales_14d",
        "sales_30d",
    ],
}

# (label, unit, sample, initial, op); transcribed from the NSC-FC-REQ-001 §3.1 ledger.
FIELD_COVERAGE = {
    "pmc_purchase_board": {
        "purchase_cycle_days": ("采购交期", "天", 7, 7, "大于"),
        "sku_cycle_days": ("实际采购交期", "天", 7, 7, "大于"),
        "sku_cycle_unstable": ("实际采购交期不稳定", "", "是", 0, "属于"),
        "approval_cycle_days": ("审批周期", "天", 3, 3, "大于"),
        "amount_allocated": ("金额", "USD", 120, 100, "大于"),
        "unit_price": ("单价", "USD", 12, 10, "大于"),
        "progress_percent": ("收货进度", "%", 40, 50, "小于"),
    },
    "data_center_task_center": {
        "trigger_type": ("触发", "", "自动", 0, "属于"),
    },
    "products_listing_management": {
        "strike_price_amount": ("划线价", "USD", 19.99, 20, "小于"),
        "sale_price_amount": ("在售价", "USD", 16.99, 15, "小于"),
        "ad_spend_30d_amount": ("近30天广告费", "USD", 25, 20, "大于"),
        "lifecycle_status": ("生命周期", "", "稳定期", 0, "属于"),
        "product_grade": ("listing等级", "", "A级", 0, "属于"),
        "buybox_status": ("购物车状态", "", "购物车丢失", 0, "属于"),
        "is_hijacked": ("是否被跟卖", "", "是", 0, "属于"),
        "fulfillment_type_name": ("发货方式", "", "WFS", 0, "属于"),
    },
    "sales_daily_sales": {
        "average_price": ("平均售价", "USD", 25, 20, "小于"),
        "sample_qty": ("送样量", "件", 12, 10, "大于"),
        "sample_amount": ("送样金额", "USD", 120, 100, "大于"),
        "refund_amount": ("退款金额", "USD", 24, 20, "大于"),
        "return_rate_30d": ("退货率30天", "%", 25, 20, "大于"),
        "ad_spend_amount": ("广告费", "USD", 25, 20, "大于"),
        "sem_ad_spend_amount": ("SEM费用", "USD", 25, 20, "大于"),
        "total_ad_spend_amount": ("总广告费", "USD", 50, 40, "大于"),
        "ad_ratio": ("广告占比", "%", 10, 5, "大于"),
        "wfs_fee_total_amount": ("WFS总配送费", "USD", 12, 10, "大于"),
        "wfs_low_price_surcharge_amount": ("低价配送附加费", "USD", 3, 2, "大于"),
        "wfs_fee_unit_amount": ("WFS配送单价", "USD", 1.5, 1, "大于"),
        "commission_fee_amount": ("佣金", "USD", 12, 10, "大于"),
        "purchase_cost_total_usd": ("采购总成本", "USD", 100, 80, "大于"),
        "purchase_cost_unit_cny": ("采购单价", "CNY", 20, 15, "大于"),
        "first_leg_cost_total_usd": ("头程总成本", "USD", 50, 40, "大于"),
        "first_leg_cost_unit_cny": ("头程单价", "CNY", 5, 4, "大于"),
        "storage_fee_total_amount": ("总仓储费", "USD", 10, 8, "大于"),
        "storage_fee_unit_amount": ("仓储单价", "USD", 0.5, 0.4, "大于"),
        "gross_profit_amount": ("订单利润", "USD", 20, 10, "小于"),
        "gross_margin": ("利润率", "%", 15, 10, "小于"),
        "roi": ("ROI", "%", 50, 30, "小于"),
        "cost_status": ("成本状态", "", "待补齐", 0, "属于"),
    },
    "sales_order_profit": {
        "average_price": ("平均售价", "USD", 25, 20, "小于"),
        "ad_spend_amount": ("广告费", "USD", 25, 20, "大于"),
        "sem_ad_spend_amount": ("SEM费用", "USD", 25, 20, "大于"),
        "total_ad_spend_amount": ("总广告费", "USD", 50, 40, "大于"),
        "ad_ratio": ("广告占比", "%", 10, 5, "大于"),
        "wfs_fee_total_amount": ("WFS总配送费", "USD", 12, 10, "大于"),
        "wfs_low_price_surcharge_amount": ("低价配送附加费", "USD", 3, 2, "大于"),
        "commission_fee_amount": ("佣金", "USD", 12, 10, "大于"),
        "purchase_cost_total_usd": ("采购总成本", "USD", 100, 80, "大于"),
        "first_leg_cost_total_usd": ("头程总成本", "USD", 50, 40, "大于"),
        "storage_fee_total_amount": ("总仓储费", "USD", 10, 8, "大于"),
        "total_cost_amount": ("总成本", "USD", 80, 100, "大于"),
        "average_profit_per_order": ("平均利润/单", "USD", 6.8, 5, "大于"),
        "gross_margin": ("利润率", "%", 15, 10, "小于"),
        "roi": ("ROI", "%", 50, 30, "小于"),
        "cost_status": ("成本状态", "", "待补齐", 0, "属于"),
    },
    "warehouse_wfs_fee_alert": {},
    "products_product_management": {
        "first_leg_fee_cny": ("头程运费", "CNY", 12, 10, "大于"),
        "daily_storage_fee_per_unit_usd": ("每日仓储费", "USD", 0.5, 0.4, "大于"),
        "product_grade": ("产品等级", "", "A级", 0, "属于"),
    },
    "warehouse_inventory_alert": {
        "average_rating": ("平均评分", "分", 3, 4, "小于"),
        "review_count": ("评论数", "条", 24, 20, "大于"),
        "strike_price_amount": ("划线价", "USD", 19.99, 20, "小于"),
        "sale_price_amount": ("在售价", "USD", 16.99, 15, "小于"),
        "ad_spend_30d_amount": ("近30天广告费", "USD", 25, 20, "大于"),
        "lifecycle_status": ("生命周期", "", "稳定期", 0, "属于"),
        "product_grade": ("listing等级", "", "A级", 0, "属于"),
        "buybox_status": ("购物车状态", "", "购物车丢失", 0, "属于"),
        "is_hijacked": ("是否被跟卖", "", "是", 0, "属于"),
        "fulfillment_type_name": ("发货方式", "", "WFS", 0, "属于"),
    },
}


def test_field_coverage_catalog_counts_and_order():
    assert len(DATA) == 12 and set(DATA) == set(QUERIES)
    assert [len(DATA[key]) for key in DATA] == [15, 9, 16, 30, 24, 4, 10, 16, 6, 2, 13, 14]
    assert sum(len(value) for value in DATA.values()) == 159
    for key, old in OLD_FIELDS.items():
        assert list(DATA[key])[: len(old)] == old
        assert set(DATA[key]) - set(old) == set(FIELD_COVERAGE[key])
        assert len(DATA[key]) == len(old) + len(FIELD_COVERAGE[key])
    assert (
        "warehouse_wfs_fee_alert" not in FIELD_COVERAGE
        or not FIELD_COVERAGE["warehouse_wfs_fee_alert"]
    )
    assert set(DATA["warehouse_inventory_alert"]) == set(DATA["products_listing_management"])
    for key, fields in DATA.items():
        labels = [field.label for field in fields.values()]
        assert len(labels) == len(set(labels)), key


def test_field_coverage_metadata_matches_spec():
    for key, coverage in FIELD_COVERAGE.items():
        for field_key, (label, unit, sample, initial, op) in coverage.items():
            field = DATA[key][field_key]
            assert (field.label, field.unit, field.sample, field.initial, field.op) == (
                label,
                unit,
                sample,
                initial,
                op,
            ), (key, field_key)


def test_field_coverage_enum_choices():
    assert DATA["pmc_purchase_board"]["sku_cycle_unstable"].choices == {"true": "是", "false": "否"}
    assert DATA["data_center_task_center"]["trigger_type"].choices == {
        "schedule": "自动",
        "retry": "重试",
        "manual": "手动",
    }
    assert set(DATA["products_listing_management"]["lifecycle_status"].choices.values()) == {
        "测品期",
        "打品期",
        "启动期",
        "上升期",
        "稳定期",
        "下滑期",
        "滞销期",
        "断货期",
        "修复期",
    }
    assert DATA["products_listing_management"]["product_grade"].choices == {
        "A": "A级",
        "B": "B级",
        "C": "C级",
        "exception": "异常",
    }
    assert DATA["products_listing_management"]["buybox_status"].choices["LOST"] == "购物车丢失"
    assert DATA["products_listing_management"]["buybox_status"].choices["lost"] == "购物车丢失"
    assert DATA["products_listing_management"]["is_hijacked"].choices == {
        "true": "是",
        "false": "否",
    }
    assert DATA["products_listing_management"]["fulfillment_type_name"].choices["WFS"] == "WFS"
    assert DATA["sales_daily_sales"]["cost_status"].choices == {
        "complete": "已完成",
        "partial": "部分缺失",
        "missing": "待补齐",
    }
    assert DATA["warehouse_inventory_alert"]["average_rating"].label == "平均评分"
    assert DATA["warehouse_inventory_alert"]["review_count"].label == "评论数"


def test_field_coverage_evaluate_examples():
    cases = [
        ("pmc_purchase_board", "purchase_cycle_days", "大于", 7, {"purchase_cycle_days": 8}, True),
        ("pmc_purchase_board", "purchase_cycle_days", "大于", 7, {"purchase_cycle_days": 3}, False),
        ("pmc_purchase_board", "purchase_cycle_days", "大于", 7, {}, None),
        (
            "pmc_purchase_board",
            "sku_cycle_unstable",
            "属于",
            ["是"],
            {"sku_cycle_unstable": True},
            True,
        ),
        (
            "pmc_purchase_board",
            "sku_cycle_unstable",
            "属于",
            ["是"],
            {"sku_cycle_unstable": False},
            False,
        ),
        ("pmc_purchase_board", "progress_percent", "小于", 50, {"progress_percent": 40}, True),
        ("pmc_purchase_board", "progress_percent", "小于", 50, {"progress_percent": 60}, False),
        (
            "data_center_task_center",
            "trigger_type",
            "属于",
            ["自动"],
            {"trigger_type": "schedule"},
            True,
        ),
        (
            "data_center_task_center",
            "trigger_type",
            "属于",
            ["自动"],
            {"trigger_type": "manual"},
            False,
        ),
        (
            "products_listing_management",
            "sale_price_amount",
            "小于",
            15,
            {"sale_price_amount": 12},
            True,
        ),
        (
            "products_listing_management",
            "sale_price_amount",
            "小于",
            15,
            {"sale_price_amount": 20},
            False,
        ),
        (
            "products_listing_management",
            "lifecycle_status",
            "属于",
            ["稳定期"],
            {"lifecycle_status": "稳定期"},
            True,
        ),
        (
            "products_listing_management",
            "lifecycle_status",
            "属于",
            ["稳定期"],
            {"lifecycle_status": "测品期"},
            False,
        ),
        ("sales_daily_sales", "ad_spend_amount", "大于", 100, {"ad_spend_amount": 150}, True),
        ("sales_daily_sales", "ad_spend_amount", "大于", 100, {"ad_spend_amount": 20}, False),
        ("sales_daily_sales", "return_rate_30d", "大于", 20, {"return_rate_30d": 25}, True),
        ("sales_daily_sales", "return_rate_30d", "大于", 20, {"return_rate_30d": 5}, False),
        (
            "products_listing_management",
            "buybox_status",
            "属于",
            ["购物车丢失"],
            {"buybox_status": "lost"},
            True,
        ),
        ("sales_order_profit", "gross_margin", "小于", 10, {"gross_margin": 5}, True),
        ("sales_order_profit", "gross_margin", "小于", 10, {"gross_margin": 15}, False),
        ("sales_order_profit", "cost_status", "属于", ["待补齐"], {"cost_status": "missing"}, True),
        (
            "sales_order_profit",
            "cost_status",
            "属于",
            ["待补齐"],
            {"cost_status": "complete"},
            False,
        ),
        (
            "products_product_management",
            "daily_storage_fee_per_unit_usd",
            "大于",
            1,
            {"daily_storage_fee_per_unit_usd": 2},
            True,
        ),
        (
            "products_product_management",
            "daily_storage_fee_per_unit_usd",
            "大于",
            1,
            {"daily_storage_fee_per_unit_usd": 0.5},
            False,
        ),
        ("warehouse_inventory_alert", "average_rating", "小于", 4, {"average_rating": 3}, True),
        ("warehouse_inventory_alert", "average_rating", "小于", 4, {"average_rating": 4.5}, False),
        ("warehouse_wfs_fee_alert", "status", "属于", ["差异"], {"status": "diff"}, True),
        ("warehouse_wfs_fee_alert", "status", "属于", ["差异"], {"status": "ok"}, False),
    ]
    for key, field, op, value, row, expected in cases:
        spec = Spec.model_validate(
            dict(rule(), k=key, conditions=[dict(key=field, op=op, value=value)])
        )
        assert evaluate(spec, row) is expected, (key, field, row)


def test_field_coverage_validation_and_render():
    listing = dict(
        rule(),
        k="products_listing_management",
        conditions=[dict(key="sale_price_amount", op="小于", value=15)],
    )
    spec = Spec.model_validate(
        dict(listing, messageFields=["strike_price_amount"], body="{划线价} {页面}")
    )
    assert spec.messageFields == ["strike_price_amount"]
    assert (
        rt.render(spec, {"label": "示例记录", "strike_price_amount": 12})
        == "示例记录 · 划线价：12USD\n12USD Listing管理"
    )
    for patch in [
        dict(conditions=[dict(key="not_a_field", op="大于", value=1)]),
        dict(conditions=[dict(key="lifecycle_status", op="属于", value=["未知"])]),
        dict(conditions=[dict(key="sale_price_amount", op="属于", value=15)]),
        dict(messageFields=["not_a_field"]),
        dict(body="{不存在的用途}"),
    ]:
        with pytest.raises(ValueError):
            Spec.model_validate(dict(listing) | patch)


def test_field_coverage_query_projections():
    for key, coverage in FIELD_COVERAGE.items():
        sql = QUERIES[key]
        assert "select *" not in sql.lower()
        for field_key in coverage:
            assert field_key in sql, (key, field_key)
    assert "round(return_rate_30d*100,2) AS return_rate_30d" in QUERIES["sales_daily_sales"]
    assert "round(gross_margin*100,2) AS gross_margin" in QUERIES["sales_daily_sales"]
    assert "round(roi*100,2) AS roi" in QUERIES["sales_daily_sales"]
    assert "round(progress_ratio*100) AS progress_percent" in QUERIES["pmc_purchase_board"]
    assert "nullif(sales_amount,0) * 100, 2) AS ad_ratio" in QUERIES["sales_order_profit"]


# 2026-12-24 产品/销售/广告/仓库 菜单数据源覆盖：t1 §3 可接入 4 页的 35 个候选字段。
# (label, unit, sample, initial, op) 转写自 NSC-FG-REQ-001 §3.1-3.4 字段台账。
FOUR_GROUP_FIELD_COVERAGE = {
    "ads_sem_campaigns": {
        "impressions": ("展示", "次", 1200, 1000, "大于"),
        "clicks": ("点击", "次", 60, 50, "大于"),
        "ad_spend": ("花费", "USD", 25, 20, "大于"),
        "sales": ("销售额", "USD", 100, 80, "大于"),
        "ctr": ("点击率", "%", 0.5, 1, "小于"),
        "roas": ("ROAS", "倍", 1.5, 2, "小于"),
    },
    "sales_review_accelerator": {
        "reviews_collected": ("近7天新增评论", "条", 12, 10, "大于"),
        "status": ("报名状态", "", "报名中", 0, "属于"),
    },
    "products_new_product_analysis": {
        "score": ("自动评分", "分", 55, 60, "小于"),
        "sales_units": ("销量", "件", 120, 100, "大于"),
        "sales_orders": ("订单量", "单", 40, 30, "大于"),
        "sales_amount_usd": ("销售额", "USD", 800, 600, "大于"),
        "ad_spend_usd": ("广告费", "USD", 80, 60, "大于"),
        "ad_clicks": ("广告点击", "次", 500, 400, "大于"),
        "ad_spend_ratio_pct": ("广告占比", "%", 12, 10, "大于"),
        "acos_pct": ("ACOS", "%", 35, 30, "大于"),
        "profit_usd": ("利润", "USD", 120, 100, "大于"),
        "profit_margin_pct": ("利润率", "%", 5, 10, "小于"),
        "roi": ("ROI", "%", 30, 50, "小于"),
        "returned_units": ("退货数量", "件", 5, 10, "大于"),
        "return_rate_units_pct": ("退货率", "%", 8, 5, "大于"),
    },
    "products_launch_tracking": {
        "wfs_available_qty": ("WFS可售库存", "件", 20, 10, "小于"),
        "purchase_suggested_qty": ("采购建议数量", "件", 30, 20, "大于"),
        "purchase_approved_qty": ("采购批准数量", "件", 30, 20, "大于"),
        "cumulative_sales_units": ("累计销量", "件", 150, 100, "大于"),
        "cumulative_sales_orders": ("累计订单量", "单", 60, 50, "大于"),
        "cumulative_sales_amount_usd": ("累计销售额", "USD", 1200, 1000, "大于"),
        "cumulative_ad_spend_usd": ("累计广告费", "USD", 120, 100, "大于"),
        "cumulative_ad_clicks": ("累计广告点击", "次", 800, 600, "大于"),
        "cumulative_profit_usd": ("累计利润", "USD", 200, 150, "大于"),
        "cumulative_roi": ("累计ROI", "%", 40, 30, "小于"),
        "cumulative_profit_margin_pct": ("累计利润率", "%", 15, 10, "小于"),
        "returned_units": ("退货数量", "件", 5, 10, "大于"),
        "return_rate_units_pct": ("退货率", "%", 8, 5, "大于"),
        "final_result": ("最终结果", "", "打品成功", 0, "属于"),
    },
}

FOUR_GROUP_EXCLUDED = (
    "products_woocommerce_product_management",
    "products_clearance_center",
    "ads_sem_billing",
    "ads_keyword_library",
    "ads_campaigns",
    "products_claim_center",
    "products_lifecycle",
    "products_grade",
    "sales_review_dashboard",
    "sales_restock_suggestion",
    "sales_shipping_plan",
    "sales_trend",
    "warehouse_inventory_detail",
    "warehouse_storage_fee",
    "warehouse_inbound_transport",
    "warehouse_removal_disposal",
    "warehouse_pmc_dashboard",
    "warehouse_inbound_difference",
    "warehouse_inventory_age",
    "ads_overview",
    "ads_keyword_rank",
    "ads_negative_keywords",
    "ads_search_terms",
    "ads_ai_optimization_log",
    "ads_bid_adjustment_log",
    "ads_operation_log",
)


def test_four_group_new_pages_catalog_order_and_metadata():
    assert list(DATA)[:8] == list(OLD_FIELDS)
    assert list(DATA)[8:] == list(FOUR_GROUP_FIELD_COVERAGE)
    assert set(DATA) == set(OLD_FIELDS) | set(FOUR_GROUP_FIELD_COVERAGE)
    assert sum(len(fields) for fields in FOUR_GROUP_FIELD_COVERAGE.values()) == 35
    for key, coverage in FOUR_GROUP_FIELD_COVERAGE.items():
        assert list(DATA[key]) == list(coverage), key
        for field_key, expected in coverage.items():
            field = DATA[key][field_key]
            assert (field.label, field.unit, field.sample, field.initial, field.op) == expected, (
                key,
                field_key,
            )
        labels = [field.label for field in DATA[key].values()]
        assert len(labels) == len(set(labels)), key
    assert DATA["sales_review_accelerator"]["status"].choices == {
        "ENROLLED": "报名中",
        "COMPLETED": "已完成",
        "EXPIRED": "已过期",
        "UNENROLLED": "已退出",
        "CANCELLED": "已取消",
    }
    assert DATA["products_launch_tracking"]["final_result"].choices == {
        "打品成功": "打品成功",
        "打品失败": "打品失败",
    }
    assert rt.TITLES["ads_sem_campaigns"] == "SEM 广告活动"
    assert rt.TITLES["sales_review_accelerator"] == "评价加速器"
    assert rt.TITLES["products_new_product_analysis"] == "新品表现"
    assert rt.TITLES["products_launch_tracking"] == "打品跟踪"
    assert SCOPES["ads_sem_campaigns"] == ["store"]
    assert SCOPES["sales_review_accelerator"] == ["store"]
    assert SCOPES["products_new_product_analysis"] == ["store", "sku"]
    assert SCOPES["products_launch_tracking"] == ["store", "sku"]


def test_four_group_new_pages_evaluate_examples():
    cases = [
        ("ads_sem_campaigns", "impressions", "大于", 1000, {"impressions": 1200}, True),
        ("ads_sem_campaigns", "impressions", "大于", 1000, {"impressions": 800}, False),
        ("ads_sem_campaigns", "impressions", "大于", 1000, {}, None),
        ("ads_sem_campaigns", "ad_spend", "大于", 100, {"ad_spend": 150}, True),
        ("ads_sem_campaigns", "ad_spend", "大于", 100, {"ad_spend": 20}, False),
        ("ads_sem_campaigns", "ctr", "小于", 1, {"ctr": 0.5}, True),
        ("ads_sem_campaigns", "ctr", "小于", 1, {"ctr": 1.2}, False),
        ("ads_sem_campaigns", "roas", "小于", 2, {"roas": 1.5}, True),
        ("ads_sem_campaigns", "roas", "小于", 2, {"roas": 3.0}, False),
        (
            "sales_review_accelerator",
            "reviews_collected",
            "大于",
            10,
            {"reviews_collected": 12},
            True,
        ),
        (
            "sales_review_accelerator",
            "reviews_collected",
            "大于",
            10,
            {"reviews_collected": 3},
            False,
        ),
        ("sales_review_accelerator", "status", "属于", ["报名中"], {"status": "ENROLLED"}, True),
        ("sales_review_accelerator", "status", "属于", ["报名中"], {"status": "EXPIRED"}, False),
        ("products_new_product_analysis", "score", "小于", 60, {"score": 55}, True),
        ("products_new_product_analysis", "score", "小于", 60, {"score": 80}, False),
        ("products_new_product_analysis", "acos_pct", "大于", 30, {"acos_pct": 35}, True),
        ("products_new_product_analysis", "acos_pct", "大于", 30, {"acos_pct": 10}, False),
        (
            "products_new_product_analysis",
            "profit_margin_pct",
            "小于",
            10,
            {"profit_margin_pct": 5},
            True,
        ),
        (
            "products_new_product_analysis",
            "profit_margin_pct",
            "小于",
            10,
            {"profit_margin_pct": 15},
            False,
        ),
        (
            "products_launch_tracking",
            "cumulative_sales_units",
            "大于",
            100,
            {"cumulative_sales_units": 150},
            True,
        ),
        (
            "products_launch_tracking",
            "cumulative_sales_units",
            "大于",
            100,
            {"cumulative_sales_units": 50},
            False,
        ),
        (
            "products_launch_tracking",
            "final_result",
            "属于",
            ["打品成功"],
            {"final_result": "打品成功"},
            True,
        ),
        (
            "products_launch_tracking",
            "final_result",
            "属于",
            ["打品成功"],
            {"final_result": "打品失败"},
            False,
        ),
    ]
    for key, field, op, value, row, expected in cases:
        spec = Spec.model_validate(
            dict(rule(), k=key, conditions=[dict(key=field, op=op, value=value)])
        )
        assert evaluate(spec, row) is expected, (key, field, row)
    with pytest.raises(ValueError, match="invalid page field"):
        Spec.model_validate(
            dict(
                rule(),
                k="ads_sem_campaigns",
                conditions=[dict(key="not_a_field", op="大于", value=1)],
            )
        )


def test_four_group_new_pages_validation_and_render():
    spec = Spec.model_validate(
        dict(
            rule(),
            k="ads_sem_campaigns",
            conditions=[dict(key="ctr", op="小于", value=1)],
            messageFields=["impressions"],
            body="{页面} {点击率}",
        )
    )
    assert (
        rt.render(spec, {"label": "示例记录", "impressions": 1200, "ctr": 0.5})
        == "示例记录 · 展示：1200次\nSEM 广告活动 0.5%"
    )
    sku_spec = Spec.model_validate(
        dict(
            rule(),
            k="products_new_product_analysis",
            scope="sku",
            selections=[dict(ref="primary", code="SKU-1", label="SKU-1")],
            conditions=[dict(key="score", op="小于", value=60)],
        )
    )
    assert sku_spec.scope == "sku"
    for patch in [
        dict(conditions=[dict(key="not_a_field", op="大于", value=1)]),
        dict(conditions=[dict(key="status", op="属于", value=["未知"])]),
        dict(conditions=[dict(key="impressions", op="属于", value=1200)]),
        dict(messageFields=["not_a_field"]),
        dict(body="{不存在的用途}"),
        dict(
            k="ads_sem_campaigns",
            conditions=[dict(key="impressions", op="大于", value=1000)],
            scope="owner",
            selections=[dict(ref="primary", code="1", label="店铺")],
        ),
        dict(k="ads_campaigns", conditions=[dict(key="impressions", op="大于", value=1)]),
    ]:
        with pytest.raises(ValueError):
            Spec.model_validate(dict(rule()) | patch)


def test_four_group_new_pages_query_projections():
    for key, coverage in FOUR_GROUP_FIELD_COVERAGE.items():
        sql = QUERIES[key]
        assert "select *" not in sql.lower()
        for field_key in coverage:
            assert field_key in sql, (key, field_key)
    ads_sql = QUERIES["ads_sem_campaigns"]
    assert "round(100.0*d.clicks/nullif(d.impressions,0),2) AS ctr" in ads_sql
    assert "round(d.sales/nullif(d.ad_spend,0),2) AS roas" in ads_sql
    assert "missing_since IS NULL" in ads_sql
    assert "dim_lingxing_stores" in ads_sql
    review_sql = QUERIES["sales_review_accelerator"]
    assert "dim_lingxing_stores" in review_sql
    assert "date_range='7DAYS'" in review_sql
    for key in ("products_new_product_analysis", "products_launch_tracking"):
        assert "biz_new_product_registry" in QUERIES[key]
        assert "is_currently_tagged" in QUERIES[key]
    assert "biz_new_product_performance_current" in QUERIES["products_new_product_analysis"]
    assert "biz_new_product_tracking_current" in QUERIES["products_launch_tracking"]


def test_four_group_excluded_pages_are_not_registered():
    assert len(FOUR_GROUP_EXCLUDED) == 26
    for key in FOUR_GROUP_EXCLUDED:
        assert key not in DATA and key not in QUERIES and key not in SCOPES, key
