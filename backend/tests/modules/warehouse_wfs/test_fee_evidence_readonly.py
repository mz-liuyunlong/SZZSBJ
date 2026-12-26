from datetime import date
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.modules.warehouse_wfs.evidence_repository import WfsEvidenceRepository
from app.modules.warehouse_wfs.evidence_schemas import EvidencePage, EvidenceQuery, FeeEvidenceQuery


def test_sale_date_requires_bounded_search() -> None:
    with pytest.raises(ValidationError):
        FeeEvidenceQuery(sale_start=date(2026, 11, 1), store_id="  ")
    assert FeeEvidenceQuery(sale_start=date(2026, 11, 1), keyword=" SKU ").keyword == "SKU"


def test_invalid_ranges_and_pagination() -> None:
    with pytest.raises(ValidationError):
        EvidenceQuery(settlement_start=date(2026, 12, 1), settlement_end=date(2026, 11, 1))
    with pytest.raises(ValidationError):
        EvidencePage(page_size=201)


def _query_session() -> MagicMock:
    session = MagicMock()
    session.execute.return_value.mappings.return_value = []
    return session


def test_order_list_preserves_snapshot_identity_and_uses_page_scoped_order_lookup() -> None:
    session = _query_session()
    rows, total = WfsEvidenceRepository(session).fees(
        FeeEvidenceQuery(keyword="MOCK808"), frozenset({"primary"})
    )
    assert (rows, total) == ([], 0)
    statement, params = session.execute.call_args.args
    sql = str(statement).lower()
    assert "source_account_ref = any(:accounts)" in sql
    assert "array_agg(id order by source_observed_at desc" in sql
    assert "count(distinct (item_id, sales_num, actual_fee_amount, settlement_date" in sql
    assert "sum(actual_fee_amount)" not in sql
    assert "from page_rows p" in sql
    assert "o.is_identity_current=true" in sql
    assert "o.item_id=p.item_id" in sql
    assert "wfs_fee_expected_unit_amount" in sql
    assert params["keyword"] == "MOCK808"
    assert params["accounts"] == ["primary"]


def test_raw_pages_filter_saved_transactions_and_scope() -> None:
    session = _query_session()
    WfsEvidenceRepository(session).raw_pages(
        EvidenceQuery(keyword="order-a"), frozenset({"account-a"})
    )
    statement, params = session.execute.call_args.args
    sql = str(statement)
    assert "s.source_account_ref=ANY(:accounts)" in sql
    assert "s.interface_key='wfsProfitOrder'" in sql
    assert "jsonb_array_elements" in sql
    assert "platformOrderNo" in sql
    assert params["keyword"] == "order-a"
    assert params["accounts"] == ["account-a"]


def test_raw_detail_is_scoped_and_does_not_retrieve_by_unscoped_blob_id() -> None:
    session = MagicMock()
    session.execute.return_value.mappings.return_value.one_or_none.return_value = None
    ref = uuid4()
    assert WfsEvidenceRepository(session).raw_detail(ref, frozenset({"account-a"})) is None
    statement, params = session.execute.call_args.args
    assert "s.source_account_ref=ANY(:accounts)" in str(statement)
    assert "r.id=:id" in str(statement)
    assert params == {"accounts": ["account-a"], "id": ref}


def test_snapshot_lookup_fails_closed_on_out_of_scope_anchor() -> None:
    session = MagicMock()
    session.execute.return_value.scalar_one_or_none.return_value = None
    assert (
        WfsEvidenceRepository(session).snapshots(uuid4(), EvidencePage(), frozenset({"account-a"}))
        is None
    )
    assert session.execute.call_count == 1
    assert "source_account_ref=ANY(:accounts)" in str(session.execute.call_args.args[0])


def test_raw_transaction_flatten_preserves_all_fields_and_exact_numbers() -> None:
    import json
    from decimal import Decimal

    from app.modules.warehouse_wfs.evidence_schemas import flatten_raw_transaction

    raw = (
        '{"uniqueId":'
        + str(2**60 + 1)
        + (
            ',"profitItems":{"walmartWfsDeliveryFee":-22.2800,"other":null},'
            '"extra":{"a/b":true},"array":[1,2]}'
        )
    )
    value = json.loads(raw, parse_float=Decimal)
    fields = flatten_raw_transaction(value)
    assert fields["/uniqueId"] == str(2**60 + 1)
    assert fields["/profitItems/walmartWfsDeliveryFee"] == "-22.2800"
    assert fields["/profitItems/other"] is None
    assert fields["/extra/a~1b"] == "true"
    assert fields["/array"] == "[1,2]"


def test_raw_transaction_query_pages_rows_not_requests_and_preserves_scope() -> None:
    session = _query_session()
    session.execute.return_value.scalar_one.return_value = 2
    WfsEvidenceRepository(session).raw_transactions(
        EvidenceQuery(keyword="order-a", page_size=1), frozenset({"primary"})
    )
    statement, params = session.execute.call_args.args
    sql = str(statement)
    assert "WITH ORDINALITY" in sql
    assert "s.source_account_ref=ANY(:accounts)" in sql
    assert "s.interface_key='wfsProfitOrder'" in sql
    assert "t.row_json->>'platformOrderNo'=:keyword" in sql
    assert "ORDER BY r.received_at DESC, r.request_id DESC, r.ordinal" in sql
    assert "::text AS raw_json" in sql
    assert params["limit"] == 1 and params["accounts"] == ["primary"]
