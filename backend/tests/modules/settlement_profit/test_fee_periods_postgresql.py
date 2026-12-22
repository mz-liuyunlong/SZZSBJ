"""仅隔离 PostgreSQL 中的合成账单。"""

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from app.modules.sem_ads.models import WalmartSemBillingRecord, WalmartSemPerformanceDaily
from app.modules.settlement_profit.models import SettlementReconcileStorePeriod
from app.modules.settlement_profit.store_month.calc import load_inputs, recalc_store_month
from app.modules.walmart_bills.models import WalmartBillPeriod
from app.modules.wfs_fees.models import WalmartWfsFeeFile, WalmartWfsFeeLine
from tests.modules.settlement_profit.test_store_month_calc_postgresql import (
    ACCOUNT,
    MONTH,
    NOW,
    P1,
    P1_DATE,
    P2,
    P2_DATE,
    STORE,
    engine,  # noqa: F401 - pytest fixture
    rows,
    seed_bill,
    seed_period,
    session,  # noqa: F401 - pytest fixture
)


@pytest.mark.parametrize("inverted", [False, True])
def test_invoice_links_to_later_charge_and_inbound_not_deducted(session, inverted):  # noqa: F811
    issued = date(2026, 10, 20)
    day = date(2026, 10, 18)
    seed_period(session, P1, P1_DATE, date(2026, 10, 6), date(2026, 10, 19))
    seed_period(session, P2, P2_DATE, issued, date(2026, 11, 2))
    seed_bill(
        session,
        P2,
        P2_DATE,
        [
            ("Campaigns", "SEM Marketing", "SEM Marketing Fee", "-8", None),
            ("Adjustment", "WFS InboundTransportationFee", "Fee/Reimbursement", "-102.69", None),
        ],
    )
    base = dict(source_account_ref=ACCOUNT, store_id=STORE)
    common = dict(**base, store_code="TEST", first_seen_at=NOW, last_seen_at=NOW, row_hash="s")
    session.add(
        WalmartSemBillingRecord(
            **common,
            invoice_at=NOW.replace(tzinfo=None),
            invoice_date=issued,
            billing_date_from=date(2026, 10, 19) if inverted else day,
            payment_mode="SETTLEMENT" if inverted else None,
            billing_date_to=day,
            amount=D("-8"),
            currency_code="USD",
            kind="charge",
            status="SUCCESS",
        )
    )
    session.add(
        WalmartSemPerformanceDaily(
            **common,
            report_date=day,
            campaign_id="1",
            item_id="111",
            impressions=10,
            clicks=5,
            ad_spend=D("8"),
            sales=0,
        )
    )
    for source, fee in [("settlement", "-102.68"), ("inbound", "-102.68")]:
        f = WalmartWfsFeeFile(
            **base,
            fee_source=source,
            origin="upload",
            file_name="demo.csv",
            sha256=source.ljust(64, "0"),
            storage_path="demo",
            status="parsed",
            actor="test",
        )
        session.add(f)
        session.flush()
        session.add(
            WalmartWfsFeeLine(
                **base,
                fee_source=source,
                fee_type="InboundTransportationFee",
                line_key=source,
                transaction_date=issued,
                date_charged=issued,
                report_key=P2,
                report_date=P2_DATE,
                amount_usd=D(fee),
                attribution="company",
                raw_file_id=f.id,
                last_file_id=f.id,
            )
        )
    session.flush()
    period = session.get(WalmartBillPeriod, (ACCOUNT, STORE, P2))
    period.walmart_period_start_date = date(2026, 10, 19)
    period.walmart_period_end_date = date(2026, 11, 3)
    session.flush()
    plan = load_inputs(session, store_id=STORE, bill_month=MONTH).fee_periods
    # 整期只给未匹配日报定位，没有广告扣款时不能据此给商品扣费。
    assert plan.offsite == {}
    assert plan.billing is not None and not plan.billing.matched
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    [item] = rows(session)
    assert item.sem_usd == 8 and item.settlement_profit_usd == -8
    periods = {
        p.period_key: p
        for p in session.scalars(
            select(SettlementReconcileStorePeriod).where(
                SettlementReconcileStorePeriod.store_id == STORE
            )
        )
    }
    assert periods[P1].detail["sem_spend"] is None
    assert D(periods[P2].detail["sem_spend"]) == 8
    assert periods[P2].detail["sem_corrected_dates"] == ([day.isoformat()] if inverted else [])
    assert periods[P2].inbound_vs_bill_usd == D("0.01")
    assert (
        recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW).status == "unchanged"
    )


def test_charge_window_changes_item_day_not_store_debit(session, monkeypatch):  # noqa: F811
    from app.modules.settlement_profit.store_month import sources

    seed_period(session, P1, P1_DATE, date(2026, 10, 20), date(2026, 10, 21))
    seed_bill(
        session,
        P1,
        P1_DATE,
        [("Service Fee", "Walmart Product Advertising", "Fee/Reimbursement", "-8", None)],
    )
    session.flush()
    period = session.get(WalmartBillPeriod, (ACCOUNT, STORE, P1))
    period.walmart_account_rows = [
        {
            "Transaction Description": "Walmart Product Advertising",
            "Transaction Posted Timestamp": "10/20/2026",
            "Amount": "-8",
            "Period Start Date": "10/18/2026",
            "Period End Date": "10/20/2026",
        }
    ]
    period.payable_source = "walmart"
    period.walmart_total_payable = D("-8")
    session.flush()

    def daily(session, *, store_id, start, end):
        assert store_id == STORE and start == date(2026, 10, 19) and end == P1_DATE
        return sources.AdReports(
            spend=[
                (start, "101", "sp", D(5)),
                (date(2026, 10, 20), "101", "sp", D(3)),
                (end, "102", "sv", D(2)),
            ],
            covered={(date(2026, 10, d), k) for d in (19, 20, 21) for k in ("sp", "sb", "sv")},
        )

    monkeypatch.setattr(sources, "read_ads", daily)
    recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    [item] = rows(session)
    assert item.item_id == "101" and item.ad_sp_usd == 8 and item.settlement_profit_usd == -8
    rec = session.scalar(
        select(SettlementReconcileStorePeriod).where(
            SettlementReconcileStorePeriod.store_id == STORE
        )
    )
    assert rec.ad_vs_bill_usd == 0
    assert D(rec.detail["store_profit"]["ads_charged_usd"]) == 8
    assert rec.detail["offsite_unmatched_usd"] == {"sv": "2"}
    again = recalc_store_month(session, store_id=STORE, bill_month=MONTH, now=NOW)
    assert again.items_written == 0
