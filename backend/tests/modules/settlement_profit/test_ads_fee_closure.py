"""广告读数契约与结算计算，所有金额和来源均为合成数据。"""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.settlement_profit.store_month import calc, service, sources
from app.modules.settlement_profit.store_month.compute import compute
from tests.modules.settlement_profit.test_store_month_compute import (
    P1,
    P2,
    STORE,
    bill,
    by_item,
    inputs,
    line,
)

DAY = P1.start


def sql_text(session):
    stmt = session.execute.call_args.args[0]
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def report(kind="sp", advertiser="A", **changes):
    record = dict(
        business_date_la=DAY,
        advertiser_id=advertiser,
        ad_type=kind,
        published_at=P1.report_date,
        currency_code="USD",
        row_count=1,
        ad_spend_amount=D("2.5000"),
        actual_rows=1,
        actual_spend=D("2.5000"),
        invalid=0,
        unassigned=0,
        witnesses=None,
        missing_spend=None,
        direct_spend=None,
        item_id="1",
        spend=D("2.5000"),
    )
    return SimpleNamespace(**(record | changes))


def read_reports(*records, paid=()):
    session = Mock()
    ownership = Mock()
    ownership.all.return_value = list(paid)
    bindings = Mock()
    bindings.all.return_value = []
    session.execute.side_effect = [ownership, records, bindings]
    result = sources.read_ads(session, store_id=STORE, start=DAY, end=P1.end)
    ownership_sql, scope = session.execute.call_args_list[0].args
    assert "biz_walmart_ad_account_store_mapping" in str(ownership_sql)
    assert scope == {"account": "primary", "start": DAY, "end": P1.end, "aid": None}
    sql, params = session.execute.call_args_list[1].args
    assert params == {"account": "primary", "store": STORE, "start": DAY, "end": P1.end}
    statement = str(sql.compile(dialect=postgresql.dialect()))
    assert "gov_walmart_ad_daily_coverage" in statement
    assert "fact_walmart_ad_item_sp_daily_ext" not in statement and "payload_json" not in statement
    assert "FULL JOIN totals USING (business_date_la, advertiser_id, ad_type)" in statement
    assert "ad_spend_currency_code IS DISTINCT FROM 'USD'" in statement
    assert "FROM facts WHERE store_id = " in statement
    return result


def one_day(result):
    return compute(
        inputs(
            periods=[replace(P1, end=DAY)],
            order_lines=[line("2", "20", "0")],
            ads=result.spend,
            ad_covered=result.covered,
            ad_issues=result.issues,
            sem=[(DAY, "2", D("0"))],
        )
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"published_at": None},
        {"currency_code": "CAD"},
        {"invalid": 1},
        {"actual_rows": 2},
        {"actual_spend": D("2.5001")},
        {"ad_type": None},
        {"ad_type": "video"},
        {"advertiser_id": "  "},
        {"actual_rows": 0, "actual_spend": D(0), "item_id": None, "spend": None},
    ],
)
def test_unverified_batches_do_not_book_or_clear_coverage(bad):
    result = read_reports(report(**bad))
    assert not result.spend and not result.covered and result.issues[DAY] == 1
    out = one_day(result)
    assert out.reconcile[0].values["ad_vs_bill_usd"] == 0
    assert "ad_sp" in out.items[0].values["data_gaps"]


def test_confirmed_empty_report_clears_only_its_type_and_incomplete_month_stays_pending():
    empty = dict(
        row_count=0,
        actual_rows=0,
        ad_spend_amount=D(0),
        actual_spend=D(0),
        item_id=None,
        spend=None,
    )
    result = read_reports(report("sb", **empty))
    assert result.covered == {(DAY, "sb")} and not result.spend
    out = one_day(result)
    gaps = out.items[0].values["data_gaps"]
    assert "ad_sb_no_source" not in gaps and {"ad_sp", "ad_sv"} <= set(gaps)
    assert out.reconcile[0].values["detail"]["ad_spend_by_type"] == {"sb": "0", "sem": "0"}
    month = compute(inputs(order_lines=[line("2", "20", "0")], ad_covered=result.covered))
    assert "ad_sb_no_source" in month.items[0].values["data_gaps"]
    all_empty = one_day(read_reports(*(report(k, **empty) for k in ("sp", "sb", "sv"))))
    assert all_empty.reconcile[0].values["detail"]["ad_period_coverage_gaps"] == []
    assert "ad_coverage_incomplete" not in all_empty.items[0].values["data_gaps"]


def test_two_advertisers_multiple_stores_only_scoped_items_are_charged_once():
    # A 共三行 52.50，本店两个商品合计 2.50。B 本店商品一行 2.50。
    totals = dict(row_count=3, actual_rows=3, ad_spend_amount=D("52.50"), actual_spend=D("52.50"))
    result = read_reports(
        report("sv", **totals, item_id="1", spend=D("1.20")),
        report("sv", **totals, item_id="2", spend=D("1.30")),
        report("sv", "B"),
        report("sp", "B", published_at=None),
    )
    assert result.covered == {(DAY, "sv")}
    out = one_day(result)
    assert one_day(result) == out
    rows = by_item(out)
    assert rows["1", None]["ad_sv_usd"] == D("3.70")
    assert rows["2", None]["ad_sv_usd"] == D("1.30")
    assert out.reconcile[0].values["ad_vs_bill_usd"] == D(5)
    assert "ad_sp" in rows["2", None]["data_gaps"]


def test_paid_conflict_keeps_other_advertiser_and_marks_incomplete():
    result = read_reports(
        report("sp", "A"),
        report("sp", "B"),
        paid=[
            (DAY, "A", "sp", [STORE], "confirmed", "other", "other", []),
            (DAY, "B", "sp", [STORE], "confirmed", STORE, STORE, []),
        ],
    )
    assert result.spend == [(DAY, "1", "sp", D("2.50"))]
    assert not result.covered and result.issues[DAY] == 1
    out = one_day(result)
    assert out.reconcile[0].values["ad_vs_bill_usd"] == D("2.50")
    assert "ad_sp" in by_item(out)["2", None]["data_gaps"]


def test_missing_advertiser_batch_never_confirms_day_from_one_item():
    result = read_reports(report("sp"), report("sb", "B"))
    assert not result.covered
    out = one_day(result)
    assert by_item(out)["1", None]["ad_sp_usd"] == D("2.50")
    assert "ad_sp" in by_item(out)["2", None]["data_gaps"]
    assert out.reconcile[0].values["detail"]["ad_period_coverage_gaps"] == ["sp", "sb", "sv"]


def test_unassigned_and_partial_publication_preserve_confirmed_spend_only():
    result = read_reports(
        report("sp", unassigned=1, actual_rows=2, row_count=2, spend=D("1.25")),
        report("sb", published_at=None),
        report("sv", item_id=None, spend=None),
    )
    assert result.spend == [(DAY, "1", "sp", D("1.25"))]
    assert result.covered == {(DAY, "sv")}
    out = one_day(result)
    detail = out.reconcile[0].values["detail"]
    assert detail["ad_unresolved_rows"] == 2 and detail["ads"] == "partial"
    assert detail["ad_period_coverage_gaps"] == ["sp", "sb"]
    assert "ad_coverage_incomplete" in out.items[0].values["data_gaps"]


def test_sem_read_has_same_account_and_active_scope_as_sem_report():
    session = Mock()
    session.execute.return_value.all.return_value = [(DAY, "3", D("5"))]
    assert sources.sem_spend(session, store_id=STORE, start=DAY, end=P1.end) == [(DAY, "3", D("5"))]
    sql = sql_text(session)
    assert "source_account_ref = 'primary'" in sql and "missing_since IS NULL" in sql
    assert f"store_id = '{STORE}'" in sql and "GROUP BY" in sql


def test_no_sales_all_channels_refund_and_settlement_net():
    data = inputs(
        ads=[(DAY, "1", k, D(n)) for k, n in [("sp", 2), ("sb", 3), ("sv", 5)]],
        sem=[(DAY, "1", D(7))],
        bill_rows={
            P1.key: [
                bill("Walmart Product Advertising", "-10"),
                bill("SEM Marketing", "-7", ttype="Campaigns", atype="SEM Marketing Fee"),
                bill("SEM Marketing", "4", ttype="Campaigns", atype="SEM Marketing Fee"),
                bill("Walmart Product Advertising Credits", "6"),
            ]
        },
    )
    out = compute(data)
    assert out == compute(data)
    row = by_item(out)[("1", None)]
    assert row["quantity"] == 0 and row["settlement_profit_usd"] == -17
    assert row["ad_sb_usd"] == 3 and "ad_sb_no_source" not in row["data_gaps"]
    assert "ad_coverage_incomplete" in row["data_gaps"]
    rec = out.reconcile[0].values
    assert rec["ad_vs_bill_usd"] == rec["bill_total_usd"] == rec["diff_usd"] == 0
    assert rec["company_income_usd"] == 10
    assert rec["detail"]["sem_refund_usd"] == "4"
    assert rec["detail"]["sem_bill_usd"] == "-7"
    assert rec["detail"]["onsite_ad_bill_usd"] == "-10"
    assert rec["detail"]["ads"] == "partial"


def test_pending_unknown_null_zero_and_period_gap_remain_distinct():
    data = inputs(
        periods=[P1, P2],
        order_lines=[line("2", "1", "0")],
        ads=[
            (DAY, "1", "sp", D(0)),
            (DAY, "1", None, D(81)),
            (DAY, "1", "sv", None),
            (DAY, " ", "sb", D(14)),
            (P2.end, "3", "sv", D(2)),
            (P2.report_date, "4", "sp", D(88)),
        ],
    )
    out = compute(data)
    rows = by_item(out)
    assert set(rows) == {("1", None), ("2", None), ("3", None)}
    gaps = rows[("1", None)]["data_gaps"]
    assert "ad_sp" not in gaps and {"sem", "ad_sv", "ad_sb_no_source"} <= set(gaps)
    assert "ad_sp" in rows[("2", None)]["data_gaps"]
    assert rows[("3", None)]["settlement_profit_usd"] == -2
    rec1, rec2 = (r.values for r in out.reconcile)
    assert rec1["detail"]["ad_unresolved_rows"] == 3
    assert rec1["detail"]["ad_spend_by_type"] == {"sp": "0"}
    assert rec1["detail"]["sem_spend"] is None
    assert rec2["ad_vs_bill_usd"] == 2
    assert "ads_outside_periods:1" in out.warnings


@pytest.mark.parametrize("ads", [None, []])
def test_absent_report_never_clears_pending(ads):
    out = compute(inputs(order_lines=[line("2", "1", "0")], ads=ads))
    assert {"ad_sp", "ad_sv", "ad_sb_no_source", "sem"} <= set(out.items[0].values["data_gaps"])
    assert out.reconcile[0].values["detail"]["ads"] == "pending_data"


def test_unclassified_spend_preserves_item_and_overlapping_windows_skip_booking():
    overlapping = replace(P2, start=P1.end)
    out = compute(
        inputs(
            periods=[P1, overlapping],
            ads=[(P1.start, "1", None, D(4)), (P1.end, "2", "sb", D(6))],
        )
    )
    assert list(by_item(out)) == [("1", None)]
    assert {"ad_sp", "ad_sv", "ad_sb_no_source"} <= set(out.items[0].values["data_gaps"])
    assert all(r.values["ad_vs_bill_usd"] == 0 for r in out.reconcile)
    assert [r.values["detail"]["ad_unresolved_rows"] for r in out.reconcile] == [2, 1]
    assert "ads_overlapping_periods:1" in out.warnings


def test_old_untyped_video_never_duplicates_published_video_or_certifies_zeros():
    result = read_reports(report("sv"), report(None, published_at=None))
    assert result.spend == [(DAY, "1", "sv", D("2.5000"))]
    assert not result.covered
    out = one_day(result)
    assert out.reconcile[0].values["ad_vs_bill_usd"] == D("2.50")
    assert "ad_sv" in by_item(out)["2", None]["data_gaps"]


def test_two_products_profit_and_closed_month_path(monkeypatch):
    result = read_reports(report("sb"), report("sp"), report("sv", item_id="2"))
    data = inputs(
        periods=[replace(P1, end=DAY)],
        order_lines=[line("1", "40", "0"), line("2", "30", "0")],
        ads=result.spend,
        ad_covered=result.covered,
        ad_issues=result.issues,
        sem=[(DAY, "1", D("3.50"))],
    )
    # 销售 70，货本 6，站内 7.50，SEM 3.50。
    out = compute(data)
    assert sum(row.values["settlement_profit_usd"] for row in out.items) == D("53")
    assert out.reconcile[0].values["detail"]["ads"] == "observed"
    monkeypatch.setattr(calc, "load_inputs", Mock(return_value=data))
    monkeypatch.setattr(calc, "month_is_closed", Mock(return_value=True))
    diffs, write = Mock(return_value=1), Mock()
    monkeypatch.setattr(calc, "_post_close_diffs", diffs)
    monkeypatch.setattr(calc, "_write", write)
    closed = calc.recalc_store_month(Mock(), store_id=STORE, bill_month=data.bill_month, lock=False)
    assert closed.status == "skipped_closed" and diffs.call_args.args[3] == out
    write.assert_not_called()


def _sem_snapshot(**changes):
    return SimpleNamespace(
        detail={
            "store_profit": {"line_count": 10},
            "sem_pending_charges": [],
            "ad_period_coverage_gaps": [],
            "ad_unresolved_rows": 0,
            "sem_spend": "12.34",
            "sem_bill_usd": "-12.3400",
            **changes,
        }
    )


@pytest.mark.parametrize(
    "issue",
    [
        {"sem_spend": None},
        {"sem_spend": "12.33"},
        {"sem_bill_usd": "bad"},
        {"ad_period_coverage_gaps": ["sem"]},
        {"sem_pending_charges": ["pending"]},
        {"ad_unresolved_rows": 1},
        {"ad_unresolved_rows": 2, "offsite_pending_debits": 1},
        {"ad_unresolved_rows": 1, "offsite_pending_debits": 2},
        {"ad_unresolved_rows": None, "offsite_pending_debits": None},
        {"store_profit": {"line_count": 9}},
    ],
)
def test_sem_zero_requires_matching_evidence_for_every_period_of_this_store(issue):
    expected = {(store, key): (10, None) for store in ("1", "2") for key in ("a", "b")}
    records = {key: _sem_snapshot() for key in expected}
    records["2", "b"] = _sem_snapshot(**issue)
    assert service._confirmed_sem_stores(expected, records) == {"1"}
    del records["2", "b"]
    assert service._confirmed_sem_stores(expected, records) == {"1"}
    records["1", "extra"] = _sem_snapshot()
    assert not service._confirmed_sem_stores(expected, records)


def test_only_offsite_pending_debits_do_not_block_sem_zero():
    expected = {("1", key): (10, None) for key in ("a", "b")}
    records = {
        ("1", "a"): _sem_snapshot(
            ad_unresolved_rows=2,
            offsite_pending_debits=2,
            ad_period_coverage_gaps=["sp", "sb", "sv"],
        ),
        ("1", "b"): _sem_snapshot(),
    }
    assert service._confirmed_sem_stores(expected, records) == {"1"}
    records["1", "a"].detail["sem_pending_charges"] = ["pending"]
    assert not service._confirmed_sem_stores(expected, records)


def test_resolved_sem_zero_only_changes_display_and_preserves_stored_gaps():
    row = SimpleNamespace(
        **dict.fromkeys(service.MONEY_COLUMNS, D(0)),
        **dict.fromkeys(service.NULLABLE_MONEY),
        store_id="1",
        item_id="2",
        sku=None,
        msku=None,
        owner_id=None,
        bill_month=DAY,
        period_start=None,
        period_end=None,
        cost_incomplete_lines=0,
        fx_status="final",
        fx_rate=None,
        data_gaps=["sem", "packing_fee"],
        flags=[],
        calc_version=1,
        updated_at=datetime.now(UTC),
    )
    original = service._row(row, {})
    resolved = service._row(row, {}, sem_confirmed=True)
    assert resolved.sem_usd == "0.0000"
    assert resolved == original.model_copy(update={"data_gaps": ["packing_fee"]})
    assert row.data_gaps == original.data_gaps == ["sem", "packing_fee"]
    row.data_gaps.append("sem_outside_periods")
    assert "sem" in service._row(row, {}, sem_confirmed=True).data_gaps
