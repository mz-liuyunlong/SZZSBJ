from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from app.modules.product_management import sales_spec_sync as sync
from app.modules.product_management.sales_spec_batch import execute, revoke
from app.modules.product_management.sales_specs import Spec, Target, targets


def item(title, **attrs):
    return {
        "productName": title,
        "variantGroupInfo": {
            "groupingAttributes": [{"name": k, "value": v} for k, v in attrs.items()]
        },
    }


def test_bilingual_and_conflicting_evidence():
    assert sync.extract("黑色不锈钢碗2件套", [item("Black stainless steel bowl 2 pcs")]) == {
        "颜色": "黑色",
        "材质": "不锈钢",
        "数量": "2件",
    }
    assert (
        sync.extract(
            "黄色碗5件套", [item("Green bowl 3 pcs", actual_color="Green", number_of_pieces="3")]
        )
        == {}
    )
    assert (
        sync.extract("碗", [item("Bowl", actual_color="Blue"), item("Bowl", actual_color="Red")])
        == {}
    )
    assert sync.extract("碗", [item("2 pcs", sports_team="2 pcs", actual_color="2 pcs")]) == {}
    assert sync.extract("碗", [item("Blue bowl")]) == {}
    assert sync.extract("碗", [item("Blue bowl", actual_color="Blue")]) == {"颜色": "蓝色"}


def test_rate_limit_ends_batch_without_publishing(monkeypatch):
    from app.modules.walmart_scf import persistence

    service = Mock()
    run = SimpleNamespace(id=uuid4(), source_account_ref="a", records_written=0)
    gateway = Mock()
    gateway.call.return_value = SimpleNamespace(status_code=429, ok=False)
    monkeypatch.setattr(persistence, "build_production_gateway", lambda _: gateway)
    monkeypatch.setattr(sync, "get_session_factory", lambda: None)
    monkeypatch.setattr(
        sync,
        "targets",
        lambda *_: {s: Target(uuid4(), "a", s, "碗", (("CN2501", s, s, "123"),)) for s in "AB"},
    )
    writer = Mock()
    monkeypatch.setattr(sync, "publish", writer)
    sync.execute_specs(service, run)
    service._fail.assert_called_once_with(run, "SALES_SPEC_RATE_LIMIT")
    assert gateway.call.call_count == 1 and run.records_seen == 1 and not run.records_written
    assert gateway.call.call_args.kwargs["params"] == {"itemId": "A", "productIdType": "SKU"}
    writer.assert_not_called()


def test_sql_preview_import_protection_and_join():
    import os

    if os.getenv("APP_ENV") != "test" or not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("requires migrated test PostgreSQL")
    from app.db.session import get_session_factory
    from app.modules.integration_sync.models import IntegrationSyncConfig, IntegrationSyncRun
    from app.modules.product_management.repository import ProductManagementRepository

    with get_session_factory()() as session:
        for table in [
            "dwd_lingxing_sku_identity_index",
            "dwd_lingxing_sku_product_info_current",
            "dim_walmart_listings",
            "manual_product_sales_specs",
            "gov_integration_interfaces",
            "gov_integration_sync_configs",
            "gov_integration_sync_runs",
            "gov_integration_sync_run_events",
        ]:
            session.execute(
                text(
                    f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL) ON COMMIT DROP"
                )
            )
        rows = []
        ids = {}
        for sku in "ABC":
            ids[sku] = uuid4()
            params = {"sku": sku, "id": ids[sku]}
            session.execute(
                text("""INSERT INTO dwd_lingxing_sku_identity_index
            (id,source_account_ref,lingxing_sku_id,lingxing_sku_code,first_seen_run_id,last_seen_run_id,first_seen_at,last_seen_at,created_at,updated_at,is_active)
            VALUES (:id,'a',:sku,:sku,gen_random_uuid(),gen_random_uuid(),
            now(),now(),now(),now(),true)"""),
                params,
            )
            session.execute(
                text("""INSERT INTO dwd_lingxing_sku_product_info_current
            (id,provider,source_account_ref,lingxing_sku_id,identity_id,product_name,source_run_id,source_snapshot_id,source_observed_at,updated_at)
            VALUES (gen_random_uuid(),'lingxing','a',:sku,:id,'碗',
            gen_random_uuid(),gen_random_uuid(),now(),now())"""),
                params,
            )
            session.execute(
                text("""INSERT INTO dim_walmart_listings
            (id,source_account_ref,store_id,store_name,msku,local_sku,item_id,gtin,synced_at,created_at,updated_at)
            VALUES (gen_random_uuid(),'a','s','CN2501',:sku,:sku,
            CAST(:sku AS text),'123',now(),now(),now())"""),
                params,
            )
            rows.append(
                dict(
                    sku=sku,
                    name="碗",
                    listings=[["CN2501", sku, sku, "123"]],
                    fields={"颜色": "白色"},
                    source="direct",
                    evidence="a" * 64,
                )
            )
        session.add(
            Spec(
                identity_id=ids["C"],
                source_account_ref="a",
                sku="C",
                origin="manual",
                value=None,
                batch_id=uuid4(),
                evidence="b" * 64,
                actor="tester",
                reason="manual blank",
            )
        )
        session.flush()

        def apply(confirm=None):
            return execute(session, "a", rows, "tester", confirm)

        preview = apply()
        assert preview["eligible"] == 2
        with pytest.raises(ValueError, match="preview changed"):
            apply("changed")
        result = apply(preview["preview"])
        session.flush()
        batch = UUID(result["batch"])
        config = session.scalar(select(IntegrationSyncConfig))
        assert not config.schedule_enabled and not config.is_enabled and not config.next_run_at
        log = session.get(IntegrationSyncRun, batch)
        assert log.records_seen == log.records_written == 2
        assert not targets(session, "a") and apply()["eligible"] == 0
        repo = ProductManagementRepository(session)
        assert repo.get_projection(ids["A"], frozenset({"a"}))[7] == "颜色 白色"
        assert repo.get_projection(ids["A"], frozenset({"b"})) is None
        page, total = repo.list_projections(
            account_refs=frozenset({"a"}),
            page=1,
            page_size=3,
            sku=None,
            sku_batch=[],
            product_name=None,
            category=None,
            internal_tag=None,
            product_grade=None,
            calculation_status=None,
            sort_by="sku",
            sort_order="asc",
        )
        assert total == len(page) == 3 and [r[7] for r in page] == ["颜色 白色", "颜色 白色", None]
        session.get(Spec, ids["B"]).value = "人工修改"
        session.flush()
        sig = revoke(session, "a", batch, "tester", None)["preview"]
        assert revoke(session, "a", batch, "tester", sig)["revoked"] == 1
        session.flush()
        assert repo.get_projection(ids["A"], frozenset({"a"}))[7] is None
        assert session.get(Spec, ids["B"]).value == "人工修改"
        assert not targets(session, "a")
        session.rollback()


def test_incremental_counts_once_and_does_not_requery_filled(monkeypatch):
    from app.modules.walmart_scf import persistence

    service = Mock()
    config = SimpleNamespace(is_enabled=True, schedule_enabled=True, interface_id=uuid4())
    service.repository.get_config.return_value = config
    run = SimpleNamespace(
        id=uuid4(),
        source_account_ref="a",
        config_id=uuid4(),
        interface_id=config.interface_id,
        trigger_type="schedule",
        requested_by=None,
    )
    target = Target(
        uuid4(), "a", "A", "黑色碗", (("CN2501", "M", "1", "0001"), ("CN2601", "M", "1", "0001"))
    )
    pending = {"A": target}
    monkeypatch.setattr(sync, "targets", lambda *_: pending)
    monkeypatch.setattr(sync, "get_session_factory", lambda: None)
    gateway = Mock()
    gateway.call.return_value = SimpleNamespace(
        status_code=200,
        ok=True,
        data={
            "ItemResponse": [
                dict(
                    sku="M",
                    itemId="1",
                    gtin="0001",
                    publishedStatus="PUBLISHED",
                    productName="Black bowl",
                )
            ]
        },
    )
    monkeypatch.setattr(persistence, "build_production_gateway", lambda _: gateway)

    def publish(session, account, plan, *args):
        if plan:
            assert plan["A"][1] == {"颜色": "黑色"}
            pending.clear()
        return len(plan)

    monkeypatch.setattr(sync, "publish", publish)
    sync.execute_specs(service, run)
    assert run.records_seen == run.records_written == 1
    sync.execute_specs(service, run)
    assert run.records_seen == run.records_written == 0 and gateway.call.call_count == 2
