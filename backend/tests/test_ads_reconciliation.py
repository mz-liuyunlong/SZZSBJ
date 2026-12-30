from datetime import UTC, date, datetime
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.api import ApiError
from app.core.auth import Principal, require_principal
from app.db.session import get_db_session
from app.modules.ads_billing.reconcile import CARD, Debit, Report, compare
from app.modules.ads_billing.reconciliation import (
    WPA_CREDITS,
    authorized_stores,
    read_debits,
    reconcile,
)
from app.modules.ads_billing.router import router
from app.modules.ads_billing.schemas import Store, Summary
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.settlement_profit.store_month.ad_billing import WPA
from app.modules.settlement_profit.store_month.sources import AdReports, read_ads

DAY = date(2026, 11, 1)
END = date(2026, 11, 30)
STORE = Store(store_code="CN2501", store_name="示例", store_id="123", advertiser_id="497124")
REFS = frozenset({"primary", "ads:CN2501"})


def invoice(**changes: object) -> Summary:
    return Summary.model_validate(
        dict(
            id=uuid4(),
            invoice_id="1",
            store_id="123",
            payment_status="PAID",
            transaction_date=DAY,
            period_start=DAY,
            period_end=DAY,
            amount="10.25",
            payment_method="SELLER_CENTER_DEDUCTION",
            total_delivery_amount="10",
            bill_type="1000",
            credit_amount="1",
            tax_amount=".25",
            net_billable_amount="9",
            captured_at=datetime.now(UTC),
        )
        | changes
    )


def debit(**changes: object) -> Debit:
    return Debit.model_validate(
        dict(posted=DAY, amount="-9.25", start=DAY, end=DAY, complete=False, corroborated=True)
        | changes
    )


def trial(items: list[Summary], rows: list[Debit], coverage: bool = True) -> Report:
    result = Report(checked_at=datetime.now(UTC), stores=[STORE])
    ads = AdReports(spend=[(DAY, "1", "sp", D("20"))])
    if coverage:
        ads.covered = {(DAY, k) for k in ("sp", "sb", "sv")}
    compare(result, STORE, DAY, END, items, {str(i.id): D(10) for i in items}, rows, ads)
    return result


def test_mixed_payments_deduct_once_and_compare_full_period() -> None:
    r = trial([invoice(), invoice(payment_method=CARD)], [debit()])
    (c,) = r.cycles
    assert c.delivery == 20 and c.difference == 0 and all(e.balanced for e in c.invoices)
    assert [e.payment for e in c.invoices] == ["candidate", "credit"]
    assert "结算报表分页不全" in c.issues and "缺少唯一平台行" not in c.issues
    assert c.invoices[0].payment_difference == 0
    assert c.invoices[1].payment_difference is None
    assert r.totals.card == r.totals.balance == r.totals.observed == D("9.25")
    assert r.totals.due == D("18.50") and not r.unlinked


def test_cross_month_and_competing_invoice() -> None:
    r = trial([invoice(), invoice(transaction_date=date(2026, 12, 1))], [debit()])
    assert r.totals.invoices == 1 and r.cycles[0].delivery == 20
    assert not r.cycles[0].invoices[1].in_month
    assert all(e.payment == "ambiguous" for e in r.cycles[0].invoices)
    assert all(e.payment_difference is None for e in r.cycles[0].invoices)
    assert r.totals.observed == D("9.25")
    r = trial([invoice()], [debit(posted=date(2026, 10, 29))])
    assert r.totals.observed is None and r.cycles[0].invoices[0].payment == "candidate"


def test_duplicate_debits_reversal_unpaid_and_unknown_coverage() -> None:
    r = trial(
        [invoice(), invoice(payment_status="FAILED"), invoice(payment_status="PENDING")],
        [debit(), debit(), debit(amount="9.25")],
        False,
    )
    assert [e.payment for e in r.cycles[0].invoices] == ["ambiguous", "failed", "pending"]
    assert r.cycles[0].difference is None and len(r.unlinked) == 1
    assert r.totals.balance == D("9.25") and r.totals.observed == D("18.50")
    assert r.totals.failed == r.totals.pending == 1


def test_payment_amount_is_independent_of_report_and_identity() -> None:
    for complete in (True, False, None):
        (cycle,) = trial([invoice()], [debit(complete=complete, corroborated=False)]).cycles
        assert cycle.invoices[0].payment_difference == 0
        assert "账单关联待确认" in cycle.issues and "缺少唯一平台行" in cycle.issues
        assert ("结算报表分页不全" in cycle.issues) == (complete is False)
        assert ("结算报表未获取" in cycle.issues) == (complete is None)
    for row in [
        invoice(amount="10.24"),
        invoice(payment_status="FAILED"),
        invoice(payment_status="PENDING"),
    ]:
        assert trial([row], [debit()]).cycles[0].invoices[0].payment_difference is None
    assert trial([invoice()], []).cycles[0].invoices[0].payment_difference is None


def test_overlap_and_exact_amounts() -> None:
    r = trial([invoice(), invoice(period_start=date(2026, 10, 31))], [])
    assert all("账期重叠" in c.issues and c.spend is None for c in r.cycles)
    c = trial([invoice(amount="9.2501")], []).cycles[0]
    assert c.difference == 10 and "账单金额异常" in c.issues


def test_advertiser_filter_excludes_unrelated_coverage() -> None:
    db = MagicMock()
    ownership = MagicMock()
    ownership.all.return_value = []
    db.execute.side_effect = [
        ownership,
        [SimpleNamespace(business_date_la=DAY, advertiser_id="other", ad_type="sp")],
    ]
    assert not read_ads(db, store_id="123", start=DAY, end=DAY, advertiser_id="497124").covered
    assert db.execute.call_args_list[0].args[1]["aid"] == "497124"


@pytest.mark.parametrize(
    "refs,grants,requested",
    [
        ({"primary"}, {"*"}, None),
        ({"ads:CN2501"}, {"*"}, None),
        (REFS, {"456"}, "CN2501"),
        (REFS, {"123"}, "CN2601"),
        (REFS, set(), None),
    ],
)
def test_source_and_store_scope(
    refs: frozenset[str], grants: set[str], requested: str | None
) -> None:
    db = MagicMock()
    db.execute.return_value.all.return_value = [
        SimpleNamespace(store_id="123", code="CN2501", name="CN2501-示例")
    ]
    with (
        patch(
            "app.modules.ads_billing.reconciliation.RbacRepository.resolve_user_data_scope",
            return_value=grants,
        ),
        pytest.raises(ApiError) as e,
    ):
        authorized_stores(db, Principal(user_id="1"), frozenset(refs), requested)
    assert e.value.status_code == 403


def test_api_and_permission_intersection() -> None:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db_session] = MagicMock
    app.dependency_overrides[require_source_account_scope] = lambda: REFS
    path = "/api/ads/billing/reconciliation"
    assert path in app.openapi()["paths"]
    client = TestClient(app)
    app.dependency_overrides[get_db_session] = lambda: MagicMock()
    for perm in ("page:finance:settlement-profit:view", "page:ads:billing:view"):
        app.dependency_overrides[require_principal] = lambda p=perm: Principal(
            user_id="1", permissions=frozenset({p})
        )
        with pytest.raises(ApiError) as e:
            client.get(path + "?month=2026-11")
        assert e.value.status_code == 403
    app.dependency_overrides[require_principal] = lambda: Principal(
        user_id="1", permissions=frozenset({"*"})
    )
    assert client.get(path + "?month=2026-13").status_code == 422
    with (
        patch("app.modules.ads_billing.reconciliation.authorized_stores", return_value=[STORE]),
        patch("app.modules.ads_billing.reconciliation.load_store"),
    ):
        assert client.get(path + "?month=2026-11").json()["data"]["total"] == 0


def test_balanced_debit_is_read_only_even_with_review_permissions() -> None:
    db = MagicMock()
    db.execute.return_value.mappings.return_value.all.return_value = [
        dict(
            invoice().model_dump(),
            advertiser_id=STORE.advertiser_id,
            currency_code="USD",
            charges=D("10"),
        )
    ]
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[require_source_account_scope] = lambda: REFS
    app.dependency_overrides[require_principal] = lambda: Principal(
        user_id="1", permissions=frozenset({"*"})
    )
    path = "/api/ads/billing/reconciliation"
    assert set(app.openapi()["paths"][path]) == {"get"}
    module = "app.modules.ads_billing.reconciliation"
    with (
        patch(f"{module}.authorized_stores", return_value=[STORE]),
        patch(f"{module}.read_ads", return_value=AdReports()),
        patch(f"{module}.read_debits", return_value=[debit(complete=True)]),
    ):
        response = TestClient(app).get(path + "?month=2026-11")
    assert response.status_code == 200
    cycle = response.json()["data"]["cycles"][0]
    entry = cycle["invoices"][0]
    assert D(str(entry["payment_difference"])) == 0
    assert entry["payment"] == "candidate" and "账单关联待确认" in cycle["issues"]
    assert [call[0] for call in db.method_calls] == ["execute"]
    assert str(db.execute.call_args.args[0]).strip().startswith("WITH current_invoices")


def test_pagination_keeps_unfiltered_totals() -> None:
    def load(db: object, r: Report, s: Store, first: date, last: date, method: str | None) -> None:
        compare(r, s, first, last, [invoice()], {}, [debit(amount="-55")], AdReports())

    with (
        patch("app.modules.ads_billing.reconciliation.authorized_stores", return_value=[STORE]),
        patch("app.modules.ads_billing.reconciliation.load_store", load),
    ):
        r = reconcile(MagicMock(), Principal(user_id="1"), REFS, "2026-11", None, 2, 1, None)
        assert r.total == 2 and not r.cycles and len(r.unlinked) == 1
        r = reconcile(
            MagicMock(), Principal(user_id="1"), REFS, "2026-11", None, 1, 1, "未关联流水"
        )
        assert r.total == 1 and r.totals.invoices == 1 and not r.cycles


def test_method_subtotal_preserves_full_cycle_and_all_candidates() -> None:
    a, b = invoice(), invoice(payment_method=CARD)
    report = Report(checked_at=datetime.now(UTC), stores=[STORE])
    compare(
        report,
        STORE,
        DAY,
        END,
        [a, b],
        {str(i.id): D(10) for i in [a, b]},
        [debit()],
        AdReports(),
        CARD,
    )
    assert report.totals.invoices == 1 and report.totals.due == D("9.25")
    assert report.cycles[0].delivery == 20 and report.totals.observed is None
    assert report.cycles[0].issues == ["待信用卡流水", "消耗覆盖不足"]
    assert [i.included for i in report.cycles[0].invoices] == [False, True]


def credit_rows() -> list[SimpleNamespace]:
    evidence = [
        {
            "Transaction Description": label,
            "Amount": value,
            "Transaction Posted Timestamp": "11/01/2026",
            "Period Start Date": "10/31/2026",
            "Period End Date": "11/01/2026",
        }
        for label, value in [(WPA, "-10.25"), (WPA_CREDITS, "1.00")]
    ]
    return [
        SimpleNamespace(
            report_key="r1",
            posted_date=DAY,
            transaction_description=line["Transaction Description"],
            evidence=evidence,
            amount=D(line["Amount"]),
            copies=1,
            walmart_account_rows_complete=True,
            walmart_synced_at=datetime.now(UTC),
        )
        for line in evidence
    ]


def ledger(rows: list[SimpleNamespace]) -> list[Debit]:
    db = MagicMock()
    db.execute.return_value = rows
    return read_debits(db, "123", DAY, END)


def test_combined_credit_preserves_signs_and_never_posts_a_review() -> None:
    rows = ledger(credit_rows()[::-1])
    r = trial([invoice()], rows)
    assert len(rows) == 1 and not r.unlinked
    entry = r.cycles[0].invoices[0]
    assert entry.payment_difference == 0 and entry.payment == "candidate"
    assert rows[0].amount == D("-10.25") and rows[0].settlement_credit == 1
    assert r.totals.observed == D("10.25") and r.totals.observed_net == D("9.25")
    assert r.totals.settlement_credit == 1
    assert (
        r.model_dump(mode="json")["cycles"][0]["invoices"][0]["candidates"][0]["net_debit"]
        == "9.25"
    )
    assert "账单关联待确认" in r.cycles[0].issues
    dup = trial([invoice(), invoice(invoice_id="2")], rows)
    assert all(
        x.payment == "ambiguous" and x.payment_difference is None for x in dup.cycles[0].invoices
    )
    assert dup.totals.settlement_credit == 1
    other = invoice(amount="9.25", credit_amount="0", total_delivery_amount="9")
    assert trial([other], rows).cycles[0].invoices[0].payment == "missing"
    invalid = trial([invoice(amount="8.25")], rows)
    assert invalid.cycles[0].invoices[0].payment_difference is None


@pytest.mark.parametrize(
    "case",
    [
        "period",
        "day",
        "duplicate",
        "partial",
        "amount",
        "different_cycle",
        "missing_ledger",
        "missing_platform",
        "bad_date",
        "negative",
        "duplicate_platform",
    ],
)
def test_unverified_ad_credit_is_not_netted(case: str) -> None:
    rows = credit_rows()
    debit_row, credit = rows
    if case == "period":
        credit.report_key = "r2"
    elif case == "day":
        credit.posted_date = END
    elif case == "duplicate":
        rows.append(credit)
    elif case == "partial":
        debit_row.walmart_account_rows_complete = False
    elif case == "amount":
        credit.amount = D("1.01")
    elif case == "different_cycle":
        credit.evidence[1]["Period Start Date"] = "11/01/2026"
    elif case == "missing_ledger":
        rows.pop()
    elif case == "missing_platform":
        credit.evidence.pop()
    elif case == "bad_date":
        credit.evidence[1]["Period End Date"] = "invalid"
    elif case == "negative":
        credit.amount = -credit.amount
    elif case == "duplicate_platform":
        credit.evidence.append(credit.evidence[1])
    r = trial([invoice()], ledger(rows))
    assert r.totals.observed_net is None and r.totals.settlement_credit == 0
    assert r.totals.observed == D("10.25")
    assert r.cycles[0].invoices[0].payment_difference is None
    assert len(r.unlinked) == len(rows)
