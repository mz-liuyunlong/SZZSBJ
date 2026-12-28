"""Offline regression tests for the isolated SP task and IAM boundaries."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.orm import Session

from app.modules.ads_search_terms.schemas import SearchTermQuery
from app.modules.ads_search_terms.service import SearchScope, _keyword_evidence, _scope
from app.modules.integration_sync.data_pages_real_sync import (
    DataPagesRealSyncError,
    DataPagesRealSyncRunner,
)
from app.modules.integration_sync.execution_registry import DATA_PAGES_EXECUTABLE_INTERFACE_KEYS


def runner():
    db = Mock()
    db.scalars.return_value = ["71"]
    r = DataPagesRealSyncRunner(
        session=db,
        client=None,
        source_account_ref="example",
        business_date=date(2026, 12, 1),
        page_size=100,
        campaign_type="SP",
        max_advertisers=1,
    )
    r._advertiser_context_cache["71"] = ("s1", "a", "A")
    r._fetch_sp_campaigns_all = Mock(
        return_value=[
            {"advertiserId": 71, "campaignId": 301, "targetingType": "auto"},
            {"advertiserId": 71, "campaignId": 302, "targetingType": "manual"},
        ]
    )
    r._fetch_sp_search_terms_all = Mock(
        return_value=[
            {
                "advertiserId": 71,
                "campaignId": 301,
                "searchedKeyword": "  Test Word  ",
                "attributedOrders": 0,
                "adSpend": "1.23",
            }
        ]
    )
    r._fetch_sp_manual_keywords_all = Mock(
        return_value=[
            {"advertiserId": 71, "campaignId": 302, "keywordName": "test word", "adGroupId": 1}
        ]
    )
    return r


def test_isolated_task_keeps_zero_orders_without_publishing_item_spend():
    r = runner()
    assert "walmartSpSearchTermList" in DATA_PAGES_EXECUTABLE_INTERFACE_KEYS
    assert "walmartSpKeywordList" not in DATA_PAGES_EXECUTABLE_INTERFACE_KEYS
    summary = r.sync_search_terms()
    assert summary.search_term_rows == summary.manual_keyword_rows == 1
    term, keyword = [call.args[0] for call in r.session.add.call_args_list]
    assert term.attributed_orders == 0 and term.normalized_search_term == keyword.normalized_keyword
    assert term.store_id == keyword.store_id == "s1"
    assert not r.session.commit.called
    assert all(
        "fact_walmart_ad_item_sp_daily" not in str(c.args[0])
        for c in r.session.execute.call_args_list
    )


def test_wrong_store_is_rejected():
    r = runner()
    r._fetch_sp_search_terms_all.return_value[0]["storeId"] = "s2"
    with pytest.raises(DataPagesRealSyncError, match="STORE_MISMATCH"):
        r.sync_search_terms()
    r.session.commit.assert_not_called()


def test_partial_page_never_replaces_history():
    r = runner()
    records = [{"advertiserId": "71"}]
    r._request_page = Mock(
        return_value=SimpleNamespace(
            rows=records, response_json={"data": {"list": records, "total": 8}}
        )
    )
    with pytest.raises(DataPagesRealSyncError, match="INCOMPLETE"):
        r._fetch_page_all(
            "walmart_sp_search_term_list",
            lambda page, size: {},
            body_suffix="71",
            require_complete_total=True,
        )


def test_store_scope_and_exact_term_are_intersected():
    q = SearchTermQuery(
        start_date=date.today(), end_date=date.today(), store_ids=["s2"], exact_term=" Test  Word "
    )
    scope = SearchScope(frozenset({"primary"}), frozenset({"s1"}))
    sql = str(_scope(q, scope).compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "store_id IN ('s1')" in sql and "store_id IN ('s2')" in sql
    assert "normalized_search_term = 'test word'" in sql
    assert not scope.allows("s2") and not scope.allows(None)


def test_other_store_or_day_is_not_evidence_of_keyword_coverage():
    from sqlalchemy import literal

    engine = create_engine("sqlite://")
    with Session(engine) as db:
        db.connection().exec_driver_sql(
            "CREATE TABLE fact_walmart_keyword_sp_daily("
            "id int,source_account_ref text,store_id text,"
            "advertiser_id text,business_date_la text,attribution_days int)"
        )
        db.connection().exec_driver_sql(
            "INSERT INTO fact_walmart_keyword_sp_daily "
            "VALUES(1,'primary','s1','71','2026-12-01',14)"
        )

        def found(store, day):
            source = select(
                literal("primary").label("source_account_ref"),
                literal(store).label("store_id"),
                literal("71").label("advertiser_id"),
                literal(day).label("business_date_la"),
            ).subquery()
            return db.scalar(select(_keyword_evidence(source)).select_from(source))

        assert found("s1", "2026-12-01")
        assert not found("s2", "2026-12-01")
        assert not found("s1", "2026-12-02")


def test_empty_advertiser_does_not_block_active_store_or_lose_history():
    r = runner()
    r.session.scalars.return_value = ["71", "72"]
    r._fetch_sp_campaigns_all.side_effect = [r._fetch_sp_campaigns_all.return_value, []]
    assert r.sync_search_terms().search_term_rows == 1
    r._fetch_sp_search_terms_all.assert_called_once_with("71", ["301", "302"])
    replacements = [
        c.args[1]["advertisers"]
        for c in r.session.execute.call_args_list
        if "delete from fact_" in str(c.args[0])
    ]
    assert replacements == [["71"], ["71"]]


def test_all_campaigns_missing_preserves_history():
    r = runner()
    r._fetch_sp_campaigns_all.return_value = []
    with pytest.raises(DataPagesRealSyncError, match="INVALID_CAMPAIGNS"):
        r.sync_search_terms()
    r.session.execute.assert_not_called()
