"""Isolated, migrated PostgreSQL only. Never dispatch or contact a provider."""

import os
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.modules.integration_sync.ad_daily import INTERFACES, REPORTS, validate_row
from app.modules.integration_sync.catalog import IntegrationCatalogService
from app.modules.integration_sync.data_pages_real_sync import (
    DataPagesRealSyncError,
    ProviderResponse,
)
from app.modules.integration_sync.execution import DataPagesRealSyncRunner, SyncRunExecutionService
from app.modules.integration_sync.execution_registry import EXECUTION_FAMILIES
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
)
from app.modules.integration_sync.scheduler import IntegrationSchedulerService
from app.modules.integration_sync.schemas import BackfillRequest, SyncConfigUpdate, TriggerRequest
from app.modules.integration_sync.service import IntegrationSyncService


def item(kind, spend):
    return {
        "advertiserId": "123",
        "campaignType": REPORTS[kind].response_type,
        "campaignId": kind,
        "itemId": "77",
        "adItemId": kind,
        "adSpend": spend,
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"advertiserId": "456"},
        {"campaignType": "video"},
        {"currencyCode": "CNY"},
        {"adSpend": None},
        {"adSpend": "NaN"},
        {"adSpend": "-1"},
        {"adSpend": "0.00001"},
        {"itemId": ""},
        {"campaignId": ""},
    ],
)
def test_reject_invalid_report_data(bad):
    with pytest.raises(DataPagesRealSyncError):
        validate_row(item("SB", "3.5") | bad, "SB", "123")


def _isolated_engine():
    if os.environ.get("ADS_DAILY_POSTGRES_TESTS") != "1":
        pytest.skip("requires migrated isolated local test database")
    url = make_url(os.environ["TEST_DATABASE_URL"])
    assert os.environ["APP_ENV"] == "test"
    assert (
        url.host in {"127.0.0.1", "localhost"} and url.database == "szzsbj_test" and not url.query
    )
    return create_engine(url, hide_parameters=True)


def test_task_center_ad_schedules_create_independent_due_runs():
    engine = _isolated_engine()
    with engine.begin() as conn, Session(conn, join_transaction_mode="create_savepoint") as db:
        account = "ad-cron-" + uuid4().hex
        IntegrationCatalogService(db).bootstrap_data_pages_governance(account, ads_only=True)
        configs = dict(
            db.execute(
                select(IntegrationInterface.interface_key, IntegrationSyncConfig.id)
                .join(
                    IntegrationSyncConfig,
                    IntegrationSyncConfig.interface_id == IntegrationInterface.id,
                )
                .where(IntegrationSyncConfig.source_account_ref == account)
            ).all()
        )
        task_center = IntegrationSyncService(db)
        scheduler = IntegrationSchedulerService(db)
        actor = dict(account_refs=frozenset({account}), actor_ref="fixture", request_id="cron-test")
        due_times = []
        for key in INTERFACES:
            config = task_center.update_config(
                configs[key],
                SyncConfigUpdate(is_enabled=True, schedule_enabled=True, schedule_cron="0 5 * * *"),
                **actor,
            )
            due_times.append(config.next_run_at)
        assert len(set(due_times)) == 1
        due = due_times[0]
        assert due is not None
        sv = "walmartAdItemSvList"
        task_center.update_config(configs[sv], SyncConfigUpdate(schedule_enabled=False), **actor)
        assert scheduler.create_due_runs(now=due - timedelta(seconds=1)) == []
        runs = [db.get(IntegrationSyncRun, id_) for id_ in scheduler.create_due_runs(now=due)]
        assert {r.interface_key for r in runs} == set(INTERFACES) - {sv}
        assert all(r.trigger_type == "schedule" and r.status == "queued" for r in runs)
        assert scheduler.create_due_runs(now=due) == []
        assert db.get(IntegrationSyncConfig, configs[sv]).next_run_at is None
        for run in runs:
            assert db.get(IntegrationSyncConfig, run.config_id).next_run_at == due + timedelta(
                days=1
            )
        conn.rollback()
    engine.dispose()


@pytest.mark.parametrize("mixed", [False, True])
def test_separate_reports_merge_once_on_postgres(monkeypatch, mixed):
    engine = _isolated_engine()
    with (
        engine.connect() as conn,
        conn.begin() as outer,
        Session(conn, join_transaction_mode="create_savepoint") as session,
    ):
        account = "ad-test-" + uuid4().hex
        IntegrationCatalogService(session).bootstrap_data_pages_governance(account, ads_only=True)
        service = SyncRunExecutionService(session)
        service._heartbeat_data_pages_lock = MagicMock()
        api = IntegrationSyncService(session)
        actor = dict(account_refs=frozenset({account}), actor_ref="fixture", request_id="test")
        monkeypatch.setattr(
            "app.modules.integration_sync.execution.integration_sync_execution_queue_enabled",
            lambda: False,
        )
        monkeypatch.setattr(
            "app.modules.integration_sync.ad_campaign_tasks.notify_day", MagicMock()
        )
        if mixed:
            session.execute(
                text("""INSERT INTO dim_lingxing_stores
              (id,source_account_ref,store_id,platform_code_raw,store_name,
               synced_at,created_at,updated_at)
              values(gen_random_uuid(),:acct,'s1','10008','Good shop',now(),now(),now()),
                    (gen_random_uuid(),:acct,'s2','10008','Second shop',now(),now(),now())"""),
                dict(acct=account),
            )
            session.execute(
                text("""INSERT INTO dim_walmart_listings
              (id,source_account_ref,store_id,item_id,msku,synced_at,created_at,updated_at)
              values(gen_random_uuid(),:acct,'s1','123','m1',now(),now(),now()),
                    (gen_random_uuid(),:acct,'s2','456','m2',now(),now(),now())"""),
                dict(acct=account),
            )
            session.commit()
        else:
            monkeypatch.setattr(
                DataPagesRealSyncRunner, "_refresh_daily_sales_mart", lambda self: 0
            )
            monkeypatch.setattr(
                DataPagesRealSyncRunner, "_refresh_order_profit_mart", lambda self: 0
            )
            monkeypatch.setattr(
                "app.modules.new_products.sku_ad_foundation_runtime.after_ad_fact_commit",
                MagicMock(),
            )
        assert (
            session.scalar(
                text(
                    "select count(*) from gov_integration_sync_configs c "
                    "join gov_integration_interfaces i "
                    "on i.id=c.interface_id where c.source_account_ref=:a and not c.is_enabled "
                    "and not c.schedule_enabled and i.interface_key like 'walmartAdItem%'"
                ),
                {"a": account},
            )
            == 3
        )

        config_ids = dict(
            session.execute(
                text(
                    "select i.interface_key,c.id from gov_integration_sync_configs c "
                    "join gov_integration_interfaces i on i.id=c.interface_id "
                    "where c.source_account_ref=:a"
                ),
                {"a": account},
            ).all()
        )
        request = BackfillRequest(
            window_start=datetime.fromisoformat("2026-12-19T00:00:00-08:00"),
            window_end=datetime.fromisoformat("2026-12-19T23:59:59-08:00"),
            reason="isolated test",
        )
        sb_id = config_ids["walmartAdItemSbList"]
        with pytest.raises(ApiError):
            api.create_backfill_run(sb_id, request, **actor)
        for key in INTERFACES:
            session.get(IntegrationSyncConfig, config_ids[key]).is_enabled = True
        session.commit()
        with pytest.raises(ApiError):
            api.create_backfill_run(
                sb_id, request, **(actor | {"account_refs": frozenset({"other"})})
            )
        with pytest.raises(ApiError):
            api.create_backfill_run(
                sb_id,
                request.model_copy(
                    update={"window_start": datetime.fromisoformat("2026-11-18T00:00:00-08:00")}
                ),
                **actor,
            )

        def pull(kind, spend, *, collision=False, retry=None):
            key = next(name for name, k in INTERFACES.items() if k == kind)
            assert EXECUTION_FAMILIES["lingxing", key] == "data_pages"

            def post(parser, body, **kw):
                if parser == "walmart_advertiser_list":
                    rows = [{"advertiserId": "123", "storeId": "1234"}]
                    if mixed:
                        rows = [
                            {"advertiserId": "123", "mpSellerName": "Good shop"},
                            {"advertiserId": "456", "mpSellerName": "no-match"},
                        ]
                else:
                    assert body["startDate"] == body["endDate"] == "2026-12-19"
                    assert parser == REPORTS[kind].parser
                    assert body["campaignType"] == list(REPORTS[kind].filters)
                    rows = [] if spend is None else [item(kind, spend)]
                    if mixed and spend is not None:
                        aid = str(body["advertiserIds"][0])
                        rows = [
                            item(kind, spend[aid])
                            | dict(
                                advertiserId=aid,
                                itemId=aid,
                                adGroupId="12",
                                mpSellerName="Good shop" if aid == "123" else "no-match",
                            )
                        ]
                    if collision:
                        rows[0].update(campaignId="SP", adItemId="SP")
                return ProviderResponse(
                    parser,
                    {"code": 0, "data": {"list": rows, "total": str(len(rows))}},
                    tuple(rows),
                    1,
                    100,
                    datetime.now(UTC),
                    0,
                    200,
                )

            client = MagicMock()
            client.post.side_effect = post
            monkeypatch.setattr(
                "app.modules.integration_sync.execution.data_pages_client",
                lambda: nullcontext(client),
            )
            created = (
                api.create_retry_run(retry, TriggerRequest(reason="retry"), **actor)
                if retry
                else api.create_backfill_run(config_ids[key], request, **actor)
            )
            service.execute(created.run_id)
            run = session.get(IntegrationSyncRun, created.run_id)
            assert run.status == ("failed" if collision else "succeeded"), run.error_code
            return run

        def facts():
            return session.execute(
                text(
                    "select ad_type,ad_spend_amount from fact_walmart_ad_item_sp_daily "
                    "where source_account_ref=:a order by ad_type"
                ),
                {"a": account},
            ).all()

        if mixed:
            pull("SV", None)
            pull("SB", None)
            for good, pending in [(3, 0), (5, 20), (7, 21), (7, 21)]:
                run = pull("SP", {"123": str(good), "456": str(pending)})
                assert run.records_written == 2
                assert session.execute(
                    text("""
                  SELECT advertiser_id,store_id,msku,ad_spend_amount
                  FROM fact_walmart_ad_item_sp_daily WHERE source_account_ref=:a ORDER BY 1
                """),
                    dict(a=account),
                ).all() == [("123", "s1", "m1", good), ("456", None, None, pending)]
                for table in ("mart_daily_sales_item_day", "mart_order_profit_sku_day"):
                    assert (
                        session.scalar(
                            text(
                                "SELECT sum(ad_spend_amount) FROM "
                                + table
                                + " WHERE source_account_ref=:a"
                            ),
                            dict(a=account),
                        )
                        == good
                    )
                events = dict(
                    session.execute(
                        text("""
                  SELECT message_code,safe_details FROM gov_integration_sync_run_events
                  WHERE run_id=:id ORDER BY sequence_no
                """),
                        dict(id=run.id),
                    ).all()
                )
                assert events["LISTING_DAILY_COVERAGE_V1"]["phase"] == "incomplete"
                if pending:
                    assert Decimal(events["ADS_DAILY_ALLOCATION_PENDING"]["pending_usd"]) == pending
            session.close()
            outer.rollback()
            return

        assert pull("SV", "2.75").records_written == 1
        assert pull("SP", "3.25").records_written == 1
        assert not facts()
        assert pull("SB", None).records_written == 0
        assert facts() == [("sp", Decimal("3.25")), ("sv", Decimal("2.75"))]
        # An empty response is evidence of zero spend. A missing report above
        # withheld publication, whereas two confirmed empty types permit SP.
        assert pull("SV", None).records_written == 0
        assert facts() == [("sp", Decimal("3.25"))]
        assert (
            session.scalar(
                text(
                    "select count(*) from gov_walmart_ad_daily_coverage "
                    "where source_account_ref=:a and ad_type in ('sb','sv') and row_count=0 "
                    "and ad_spend_amount=0 and published_at is not null"
                ),
                {"a": account},
            )
            == 2
        )
        assert pull("SV", "2.75").records_written == 1
        for _ in range(2):
            assert pull("SB", "1.23").records_written == 1
            assert facts() == [
                ("sb", Decimal("1.23")),
                ("sp", Decimal("3.25")),
                ("sv", Decimal("2.75")),
            ]
        failed = pull("SB", "1.23", collision=True)
        assert failed.error_code == "ADS_CROSS_REPORT_COLLISION"
        assert len(facts()) == 3
        assert pull("SB", "2.00", retry=failed.id).retry_of_run_id == failed.id
        assert facts()[0] == ("sb", Decimal("2.00"))
        assert (
            session.scalar(
                text(
                    "select count(*) from gov_walmart_ad_daily_coverage "
                    "where source_account_ref=:a "
                    "and published_at is not null"
                ),
                {"a": account},
            )
            == 3
        )
        session.close()
        outer.rollback()
    engine.dispose()
