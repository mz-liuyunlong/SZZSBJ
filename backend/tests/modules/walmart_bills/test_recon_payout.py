"""沃尔玛对账报表打款额（0097）：解析、同步写期表、领星重算保留、页面字段。全部合成数据。"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings, SettingsError, get_test_database_url
from app.modules.walmart_bills import recon_payout as rp
from app.modules.walmart_bills import recon_payout_sync as sync
from app.modules.walmart_bills.models import WalmartBillPeriod, WalmartReconReportPage
from app.modules.walmart_bills.payout_models import WalmartPayoutMatch, WalmartPayoutReviewEvent
from app.modules.walmart_bills.payout_service import PayoutReconService
from app.modules.walmart_bills.periods import refresh_periods

STORE_A = "900000000000000001"
STORE_B = "900000000000000002"
CODES = {STORE_A: "SYN01", STORE_B: "SYN02"}
TODAY = date(2026, 11, 20)
NOW = datetime(2026, 11, 20, 2, 0, tzinfo=UTC)
D1117 = date(2026, 11, 17)
D1103 = date(2026, 11, 3)
D1006 = date(2026, 10, 6)


def row(
    kind: str, amount: str, *, order: str = "", po: str = "", gtin: str = "", **extra: Any
) -> dict:
    base = {
        "Transaction Type": kind,
        "Transaction Description": extra.pop("desc", ""),
        "Amount": amount,
        "Customer Order #": order,
        "Purchase Order #": po,
        "Partner GTIN": gtin,
        "Ship to City": "合成城市",
        "Partner Item Name": "合成商品",
        "Currency": "USD",
    }
    base.update(extra)
    return base


def page(
    total: str,
    *,
    extra_rows: list[dict] | None = None,
    next_offset: int | None = -1,
    start: str = "10/29/2026",
    end: str = "11/13/2026",
) -> dict:
    rows = [
        row("Sale", "10.00", order="ORD-SYN-1", gtin="00000000000001"),
        row("Service Fee", "-1.00", order="ORD-SYN-1"),
        {
            "Transaction Type": "PaymentSummary",
            "Transaction Description": "Deposited in SYNTHETIC account",
            "Total Payable": total,
            "Period Start Date": start,
            "Period End Date": end,
            "Transaction Posted Timestamp": end,
            "Currency": "USD",
            "Amount": "",
            "Customer Order #": "",
        },
    ] + (extra_rows or [])
    return {"reportData": rows, "nextOffset": next_offset, "totalRecords": len(rows)}


# --------------------------------------------------------------------------- 纯函数


def test_parse_dates_and_summary_shapes() -> None:
    assert rp.parse_available_dates({"availableApReportDates": ["11172026", "11032026"]}) == [
        D1103,
        D1117,
    ]
    assert rp.report_date_param(D1117) == "11172026"
    for bad in ("2026-11-17", "1117202", 20261117, ""):
        with pytest.raises(rp.ReconPayoutError, match="WALMART_RECON_DATE_INVALID"):
            rp.parse_report_date(bad)
    with pytest.raises(rp.ReconPayoutError, match="WALMART_RECON_DATES_INVALID"):
        rp.parse_available_dates({"dates": []})


def test_extract_summary_keeps_account_rows_without_order_or_gtin() -> None:
    release = row("Release Reserve", "600", desc="Reserve released", **{"Transaction Key": "k1"})
    summary = rp.extract_payment_summary(
        D1117, page("1600", extra_rows=[release, row("Adjustment", "-2", order="ORD-SYN-2")])
    )
    assert summary.total_payable == Decimal("1600")
    assert (summary.period_start_date, summary.period_end_date) == (
        date(2026, 10, 29),
        date(2026, 11, 13),
    )
    assert summary.posted_date == date(2026, 11, 13)
    assert summary.currency_code == "USD"
    assert summary.page_rows == 5 and not summary.has_more  # 不满一页就没有下一页
    full = page(
        "1.00",
        next_offset=19904,
        extra_rows=[row("Sale", "1", order=f"o{i}") for i in range(rp.RECON_PAGE_SIZE - 3)],
    )
    assert rp.extract_payment_summary(D1117, full).has_more
    assert not rp.extract_payment_summary(D1117, {**full, "nextOffset": None}).has_more
    assert [r["Transaction Type"] for r in summary.account_rows] == ["Release Reserve"]
    # 账户级行只留固定字段，不带商品名 / 城市
    assert set(summary.account_rows[0]) <= set(rp._ACCOUNT_ROW_KEYS)
    assert rp.account_rows_note(summary.account_rows) == "Release Reserve 1 行"
    assert rp.account_rows_note([]) == ""
    assert "只看了第一页" in rp.account_rows_note([], complete=False)


@pytest.mark.parametrize(
    "payload",
    [
        {"reportData": []},
        {"reportData": [row("Sale", "1", order="o")]},
        {"reportData": [page("1")["reportData"][2], page("2")["reportData"][2]]},
        {"reportData": [{**page("1")["reportData"][2], "Total Payable": ""}]},
        {"rows": []},
        "nope",
    ],
)
def test_extract_summary_rejects_missing_or_duplicate_summary(payload: Any) -> None:
    with pytest.raises(rp.ReconPayoutError, match="WALMART_RECON_(SUMMARY_MISSING|REPORT_INVALID)"):
        rp.extract_payment_summary(D1117, payload)


def test_summary_not_on_first_page_gets_its_own_code() -> None:
    full = {
        "reportData": [row("Sale", "1", order=f"o{i}") for i in range(rp.RECON_PAGE_SIZE)],
        "nextOffset": 100,
    }
    with pytest.raises(rp.ReconPayoutError, match="WALMART_RECON_SUMMARY_NOT_ON_FIRST_PAGE"):
        rp.extract_payment_summary(D1117, full)


# --------------------------------------------------------------------------- 同步（假通道）


@dataclass
class Result:
    status_code: int
    data: Any
    request_id: str | None = "req-syn"


class FakeWalmart:
    """只记录调用；按店给可用日期和第一页。pages 里的值是 dict → 200，int → 该 HTTP 状态。"""

    def __init__(self, dates: dict[str, list[str]], pages: dict[tuple[str, str], Any]) -> None:
        self.dates = dates
        self.pages = pages
        self.calls: list[tuple[str, str, str, dict]] = []

    def __call__(
        self, store_code: str, method: str, path: str, *, query: dict, response_kind: str
    ) -> Result:
        self.calls.append((store_code, method, path, dict(query)))
        assert method == "GET" and response_kind == "json"
        if path == rp.RECON_DATES_PATH:
            dates = self.dates.get(store_code)
            if dates is None:
                return Result(400, {"error": "no store"})
            return Result(200, {"availableApReportDates": dates})
        if path == rp.RECON_FILE_PATH:
            assert query["offset"] == 0 and query["noOfRecords"] == rp.RECON_PAGE_SIZE
            found = self.pages.get((store_code, query["reportDate"]))
            if isinstance(found, int):
                return Result(found, {"error": "synthetic"})
            return Result(200, found) if found is not None else Result(400, {"error": "no report"})
        raise AssertionError(path)

    def fetched(self) -> list[tuple[str, str]]:
        return sorted((c[0], c[3]["reportDate"]) for c in self.calls if c[2] == rp.RECON_FILE_PATH)


def test_sync_refuses_paths_outside_the_two_allowed() -> None:
    def call(*args: Any, **kwargs: Any) -> Result:
        raise AssertionError("must not be called")

    with pytest.raises(rp.ReconPayoutError, match="WALMART_RECON_PATH_NOT_ALLOWED"):
        sync._get(call, "SYN01", "/v3/report/payment/statement", {})


def test_enabled_flag_default_off_and_task_returns_without_calling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not sync.enabled({})
    assert not sync.enabled({sync.ENABLED_ENV: "true"})
    assert sync.enabled({sync.ENABLED_ENV: "1"})
    from app.modules.walmart_bills import tasks

    monkeypatch.delenv(sync.ENABLED_ENV, raising=False)

    def boom() -> Any:
        raise AssertionError("must not touch Walmart or the database when disabled")

    monkeypatch.setattr(tasks, "production_call", boom)
    monkeypatch.setattr(tasks, "get_session_factory", boom)
    tasks.recon_payout_sync_task.run()


def test_error_code_keeps_filtered_gateway_codes() -> None:
    class GatewayRejected(RuntimeError):
        pass

    assert sync._error_code(
        GatewayRejected("WALMART_GATEWAY_REJECTED:WALMART_RESPONSE_TOO_LARGE")
    ) == ("WALMART_GATEWAY_REJECTED:WALMART_RESPONSE_TOO_LARGE")
    assert (
        sync._error_code(rp.ReconPayoutError("WALMART_RECON_HTTP_400")) == "WALMART_RECON_HTTP_400"
    )
    assert sync._error_code(ValueError("secret text")) == "ValueError"


# --------------------------------------------------------------------------- PostgreSQL


@pytest.fixture
def session() -> Iterator[Session]:
    try:
        url = get_test_database_url(Settings())  # type: ignore[call-arg]
    except (SettingsError, ValidationError):
        pytest.skip("isolated PostgreSQL test database is not configured")
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
            yield db
        transaction.rollback()
    engine.dispose()


def add_period(
    session: Session,
    store: str,
    key: str,
    day: date,
    payable: str,
    *,
    line_count: int = 3,
    currency: str = "USD",
    start: date = date(2026, 10, 29),
    end: date = date(2026, 11, 13),
) -> WalmartBillPeriod:
    period = WalmartBillPeriod(
        source_account_ref="primary",
        store_id=store,
        report_key=key,
        store_name="CN9901-合成店",
        report_date=day,
        period_start_date=start,
        period_end_date=end,
        currency_code=currency,
        line_count=line_count,
        excluded_line_count=0,
        amount_sum=Decimal(payable),
        payable_amount=Decimal(payable),
        status="normal" if Decimal(payable) > 0 and line_count else "not_payable",
        refreshed_at=NOW,
    )
    session.add(period)
    session.flush()
    return period


def run(session: Session, fake: FakeWalmart, **kwargs: Any) -> sync.ReconPayoutSyncResult:
    # 测试事务里不能真 commit（外层会回滚），用保存点语义
    return sync.sync_recon_payouts(
        session, call=fake, store_codes=CODES, now=NOW, commit_each_store=False, **kwargs
    )


def test_sync_writes_walmart_payable_raw_page_and_keeps_lingxing_as_reference(
    session: Session,
) -> None:
    a = add_period(session, STORE_A, "rk-a", D1117, "1000")
    add_period(session, STORE_A, "rk-a0", D1103, "100", start=date(2026, 10, 15), end=D1103)
    old = add_period(session, STORE_A, "rk-old", D1006, "50", start=date(2026, 9, 17), end=D1006)
    b = add_period(session, STORE_B, "rk-b", D1117, "2000")
    fake = FakeWalmart(
        dates={"SYN01": ["10062026", "11032026", "11172026"], "SYN02": ["11172026", "12012026"]},
        pages={
            ("SYN01", "11172026"): page("1600", extra_rows=[row("Release Reserve", "600")]),
            ("SYN01", "11032026"): page("100", start="10/15/2026", end="11/03/2026"),
            ("SYN01", "10062026"): page(
                "999", start="09/17/2026", end="10/06/2026"
            ),  # 10 月：不该拉
            ("SYN02", "11172026"): page("2000"),
            # 12-01 沃尔玛有、领星还没有这期：不该去拉
        },
    )
    result = run(session, fake)
    assert result.failed == [] and result.written == 3 and result.reset == []
    assert [c[2] for c in fake.calls].count(rp.RECON_DATES_PATH) == 2
    assert fake.fetched() == [("SYN01", "11032026"), ("SYN01", "11172026"), ("SYN02", "11172026")]

    session.refresh(a)
    assert a.payable_source == "walmart"
    assert a.payable_amount == Decimal("1600.0000")
    assert a.walmart_total_payable == Decimal("1600.0000")
    assert a.walmart_diff == Decimal("600.0000")
    assert a.amount_sum == Decimal("1000.0000")  # 领星值不动
    assert a.walmart_account_rows[0]["Transaction Type"] == "Release Reserve"
    assert a.walmart_account_rows_complete and a.walmart_synced_at == NOW and a.status == "normal"
    session.refresh(b)
    assert b.walmart_diff == Decimal("0.0000") and b.payable_amount == Decimal("2000.0000")
    session.refresh(old)
    assert old.payable_source == "lingxing" and old.walmart_total_payable is None

    raw = session.get(WalmartReconReportPage, ("primary", STORE_A, D1117, 0))
    assert raw is not None and raw.store_code == "SYN01" and raw.request_id == "req-syn"
    assert raw.payload["reportData"][2]["Transaction Type"] == "PaymentSummary"
    assert len(raw.sha256) == 64 and raw.payload_bytes > 0

    # 第二次：已有沃尔玛数据的期不再拉
    fake.calls.clear()
    again = run(session, fake)
    assert again.written == 0 and fake.fetched() == []

    # 页面字段
    items = {r.report_key: r for r in PayoutReconService(session).list_periods(today=TODAY).items}
    assert items["rk-a"].payable_source == "walmart"
    assert items["rk-a"].lingxing_payable == Decimal("1000.0000")
    assert items["rk-a"].walmart_diff == Decimal("600.0000")
    assert items["rk-a"].walmart_note == "Release Reserve 1 行"
    assert items["rk-b"].walmart_note is None


def test_each_period_has_its_own_savepoint_and_store_keeps_going(session: Session) -> None:
    a1 = add_period(session, STORE_A, "rk-a1", D1103, "10", start=date(2026, 10, 15), end=D1103)
    a2 = add_period(session, STORE_A, "rk-a2", D1117, "20")
    a3 = add_period(session, STORE_A, "rk-a3", date(2026, 11, 20), "30", end=date(2026, 11, 20))
    fake = FakeWalmart(
        dates={"SYN01": ["11032026", "11172026", "11202026"], "SYN02": []},
        pages={
            ("SYN01", "11032026"): page("10", start="10/15/2026", end="11/03/2026"),
            ("SYN01", "11172026"): {"reportData": [row("Sale", "1", order="o")]},  # 没有汇总行
            ("SYN01", "11202026"): page("31", end="11/20/2026"),
        },
    )
    result = run(session, fake)
    store = result.stores[0]
    assert store.error is None
    assert [(p.report_date, p.status) for p in store.periods] == [
        (D1103, "written"),
        (D1117, "error"),
        (date(2026, 11, 20), "written"),
    ]
    assert store.failed_periods == [(D1117, "WALMART_RECON_SUMMARY_MISSING")]
    for period in (a1, a2, a3):
        session.refresh(period)
    assert a1.payable_source == "walmart" and a3.payable_source == "walmart"
    assert a2.payable_source == "lingxing" and a2.walmart_total_payable is None
    # 解析失败的期：期表不写，但原始页留着（Rocky：原始数据要存）
    raw = session.get(WalmartReconReportPage, ("primary", STORE_A, D1117, 0))
    assert raw is not None and raw.payload["reportData"][0]["Transaction Type"] == "Sale"


def test_summary_not_on_first_page_keeps_raw_but_not_period(session: Session) -> None:
    a = add_period(session, STORE_A, "rk-a", D1117, "20")
    full = {
        "reportData": [row("Sale", "1", order=f"o{i}") for i in range(rp.RECON_PAGE_SIZE)],
        "nextOffset": 100,
    }
    fake = FakeWalmart(
        dates={"SYN01": ["11172026"], "SYN02": []}, pages={("SYN01", "11172026"): full}
    )
    result = run(session, fake)
    assert result.stores[0].failed_periods == [(D1117, "WALMART_RECON_SUMMARY_NOT_ON_FIRST_PAGE")]
    session.refresh(a)
    assert a.payable_source == "lingxing"
    assert session.get(WalmartReconReportPage, ("primary", STORE_A, D1117, 0)) is not None


def test_rate_limit_stops_the_store_but_keeps_what_was_fetched(session: Session) -> None:
    a1 = add_period(session, STORE_A, "rk-a1", D1103, "10", start=date(2026, 10, 15), end=D1103)
    a2 = add_period(session, STORE_A, "rk-a2", D1117, "20")
    b = add_period(session, STORE_B, "rk-b", D1117, "30")
    fake = FakeWalmart(
        dates={"SYN01": ["11032026", "11172026"], "SYN02": ["11172026"]},
        pages={
            ("SYN01", "11032026"): page("10", start="10/15/2026", end="11/03/2026"),
            ("SYN01", "11172026"): 429,
            ("SYN02", "11172026"): page("30"),
        },
    )
    result = run(session, fake)
    assert result.failed == ["SYN01"] and result.stores[0].error == "WALMART_RECON_RATE_LIMITED"
    assert fake.fetched() == [("SYN01", "11032026"), ("SYN01", "11172026"), ("SYN02", "11172026")]
    for period in (a1, a2, b):
        session.refresh(period)
    # 限流前已拉到的那期保留（RAW 和期表都在），限流那期没写
    assert a1.payable_source == "walmart" and a2.payable_source == "lingxing"
    assert b.payable_source == "walmart"
    assert session.get(WalmartReconReportPage, ("primary", STORE_A, D1103, 0)) is not None
    assert session.get(WalmartReconReportPage, ("primary", STORE_A, D1117, 0)) is None
    assert [p.status for p in result.stores[0].periods] == ["written", "error"]


def test_commit_failure_is_recorded_and_next_store_still_runs(session: Session) -> None:
    add_period(session, STORE_A, "rk-a", D1117, "1")
    b = add_period(session, STORE_B, "rk-b", D1117, "2")
    fake = FakeWalmart(
        dates={"SYN01": ["11172026"], "SYN02": ["11172026"]},
        pages={("SYN01", "11172026"): page("1"), ("SYN02", "11172026"): page("2")},
    )
    calls: list[str] = []
    real_commit, real_rollback = session.commit, session.rollback

    def commit() -> None:
        calls.append("commit")
        if len(calls) == 1:
            raise RuntimeError("synthetic commit failure")
        session.flush()  # 测试事务里不能真 commit

    session.commit = commit  # type: ignore[method-assign]
    session.rollback = lambda: calls.append("rollback")  # type: ignore[method-assign]
    try:
        result = sync.sync_recon_payouts(session, call=fake, store_codes=CODES, now=NOW)
    finally:
        session.commit, session.rollback = real_commit, real_rollback  # type: ignore[method-assign]
    assert calls == ["commit", "rollback", "commit"]
    assert result.stores[0].error == "COMMIT_FAILED:RuntimeError"
    assert result.stores[1].error is None and result.stores[1].written == 1
    session.refresh(b)
    assert b.payable_source == "walmart"


def test_dates_endpoint_failure_fails_only_that_store(session: Session) -> None:
    a = add_period(session, STORE_A, "rk-a", D1117, "1")
    b = add_period(session, STORE_B, "rk-b", D1117, "2")
    fake = FakeWalmart(dates={"SYN02": ["11172026"]}, pages={("SYN02", "11172026"): page("2")})
    result = run(session, fake)
    assert result.failed == ["SYN01"] and result.stores[0].error == "WALMART_RECON_HTTP_400"
    session.refresh(a)
    session.refresh(b)
    assert a.payable_source == "lingxing" and b.payable_source == "walmart"


def test_period_or_currency_mismatch_and_duplicate_dates_are_skipped(session: Session) -> None:
    add_period(
        session, STORE_A, "rk-cur", D1103, "10", currency="CNY", start=date(2026, 10, 15), end=D1103
    )
    add_period(session, STORE_A, "rk-dup1", D1117, "20")
    add_period(session, STORE_A, "rk-dup2", D1117, "21")
    add_period(
        session,
        STORE_A,
        "rk-span",
        date(2026, 11, 20),
        "30",
        start=date(2026, 9, 1),
        end=date(2026, 9, 30),
    )
    fake = FakeWalmart(
        dates={"SYN01": ["11032026", "11172026", "11202026"], "SYN02": []},
        pages={
            ("SYN01", "11032026"): page("10", start="10/15/2026", end="11/03/2026"),
            ("SYN01", "11172026"): page("20"),
            ("SYN01", "11202026"): page("30", end="11/20/2026"),
        },
    )
    result = run(session, fake)
    assert sorted(result.stores[0].failed_periods) == [
        (D1103, "WALMART_RECON_CURRENCY_MISMATCH"),
        (D1117, "WALMART_RECON_DUPLICATE_PERIOD"),
        (date(2026, 11, 20), "WALMART_RECON_PERIOD_MISMATCH"),
    ]
    assert fake.fetched() == [("SYN01", "11032026"), ("SYN01", "11202026")]  # 重复日期不去拉
    sources = {
        p.report_key: p.payable_source
        for p in session.scalars(
            select(WalmartBillPeriod).where(WalmartBillPeriod.store_id == STORE_A)
        )
    }
    assert set(sources.values()) == {"lingxing"}


def test_earlier_lingxing_start_date_is_written_with_note(session: Session) -> None:
    # 对账单带了计费区间更早的广告服务费：领星起始日比沃尔玛早 9 天、结束日差 1 天，
    # 同一张对账单照写沃尔玛口径，不再按起始日拒绝（Rocky 2026-11-27）
    period = add_period(
        session, STORE_A, "rk-early", D1103, "12", start=date(2026, 9, 17), end=date(2026, 10, 30)
    )
    fake = FakeWalmart(
        dates={"SYN01": ["11032026"], "SYN02": []},
        pages={("SYN01", "11032026"): page("9", start="09/26/2026", end="10/31/2026")},
    )
    result = run(session, fake)
    assert result.stores[0].failed_periods == []
    session.refresh(period)
    assert period.payable_source == "walmart"
    assert period.payable_amount == Decimal("9.0000")
    assert period.walmart_period_start_date == date(2026, 9, 26)
    assert period.period_start_date == date(2026, 9, 17)  # 领星的起始日不改


def test_period_start_note() -> None:
    assert rp.period_start_note(date(2026, 9, 17), date(2026, 9, 26)) == (
        "起始日不一致：领星 2026-09-17 / 沃尔玛 2026-09-26"
    )
    assert rp.period_start_note(date(2026, 10, 15), date(2026, 10, 17)) == ""  # 3 天内不提
    assert rp.period_start_note(None, date(2026, 9, 26)) == ""
    assert rp.period_start_note(date(2026, 9, 17), None) == ""


def test_not_payable_and_voided_on_both_paths(session: Session) -> None:
    neg = add_period(session, STORE_A, "rk-neg", D1103, "5", start=date(2026, 10, 15), end=D1103)
    void = add_period(session, STORE_A, "rk-void", D1117, "7", line_count=0)
    fake = FakeWalmart(
        dates={"SYN01": ["11032026", "11172026"], "SYN02": []},
        pages={
            ("SYN01", "11032026"): page("-3", start="10/15/2026", end="11/03/2026"),
            ("SYN01", "11172026"): page("7"),
        },
    )
    assert run(session, fake).written == 2
    session.refresh(neg)
    session.refresh(void)
    assert neg.status == "not_payable" and neg.payable_amount == Decimal("-3.0000")
    assert void.status == "voided" and void.payable_amount == Decimal("7.0000")
    # 领星重算只动有明细的期；这两期没有明细行，重算不碰它们，沃尔玛写的状态保留
    refresh_periods(
        session,
        source_account_ref="primary",
        keys={(STORE_A, "rk-neg"), (STORE_A, "rk-void")},
        store_names={},
        run_id=None,
    )
    session.expire_all()
    neg = session.get(WalmartBillPeriod, ("primary", STORE_A, "rk-neg"))
    void = session.get(WalmartBillPeriod, ("primary", STORE_A, "rk-void"))
    assert neg is not None and void is not None
    assert neg.status == "not_payable" and neg.payable_amount == Decimal("-3.0000")
    assert void.status == "voided" and void.payable_source == "walmart"


def test_matched_or_reviewed_period_gets_reset_when_payable_changes(session: Session) -> None:
    from app.modules.finance_cashflow.models import FinanceCashAccount
    from tests.modules.walmart_bills.test_payout_postgresql import ACC, add_line

    session.add(
        FinanceCashAccount(
            account_key=ACC,
            display_name="合成 · 账户",
            entity="合成主体",
            currency_code="USD",
            kind="platform",
            provider="pingpong",
        )
    )
    session.flush()
    add_line(session, "syn-line-1", "2026-11-05", "100")
    matched = add_period(
        session, STORE_A, "rk-m", D1103, "100", start=date(2026, 10, 15), end=D1103
    )
    reviewed = add_period(session, STORE_A, "rk-r", D1117, "200")
    same = add_period(session, STORE_B, "rk-s", D1117, "300")
    session.add(
        WalmartPayoutMatch(
            match_id=uuid4(),
            seq=0,
            line_uid="syn-line-1",
            source_account_ref="primary",
            store_id=STORE_A,
            report_key="rk-m",
            payable_amount=Decimal("100"),
            method="auto",
            created_by="u",
        )
    )
    for store, key in ((STORE_A, "rk-r"), (STORE_B, "rk-s")):
        session.add(
            WalmartPayoutReviewEvent(
                source_account_ref="primary",
                store_id=store,
                report_key=key,
                kind="review1_pass",
                actor="u",
            )
        )
    session.flush()
    fake = FakeWalmart(
        dates={"SYN01": ["11032026", "11172026"], "SYN02": ["11172026"]},
        pages={
            ("SYN01", "11032026"): page("160", start="10/15/2026", end="11/03/2026"),
            ("SYN01", "11172026"): page("190"),
            ("SYN02", "11172026"): page("300.004"),  # 差 < 0.01：不重置
        },
    )
    result = run(session, fake)
    assert sorted(result.reset) == [("SYN01", D1103), ("SYN01", D1117)]
    for period in (matched, reviewed, same):
        session.refresh(period)
    assert matched.payable_amount == Decimal("160.0000")
    assert reviewed.payable_amount == Decimal("190.0000")
    resets = session.scalars(
        select(WalmartPayoutReviewEvent).where(WalmartPayoutReviewEvent.kind == "reset")
    ).all()
    assert sorted(e.report_key for e in resets) == ["rk-m", "rk-r"]
    assert all(e.actor == sync.SYNC_ACTOR for e in resets)
    assert {Decimal(e.payload["payable_before"]) for e in resets} == {
        Decimal("100"),
        Decimal("200"),
    }
    assert {Decimal(e.payload["payable_after"]) for e in resets} == {Decimal("160"), Decimal("190")}
    items = {r.report_key: r for r in PayoutReconService(session).list_periods(today=TODAY).items}
    assert items["rk-r"].stage == "todo"  # 退回待初审
    assert items["rk-s"].stage == "ok1"  # 没变，不动
    # 已配对的期：到账 100 对新应付 160 → 金额不符，财务一眼能看到
    assert items["rk-m"].pay_state == "mismatch" and items["rk-m"].diff == Decimal("-60.0000")


def test_lingxing_refresh_keeps_walmart_payable_and_recomputes_diff(session: Session) -> None:
    from app.modules.walmart_bills.models import WalmartBillLine

    for i, amount in enumerate(("10", "5.5"), start=1):
        session.add(
            WalmartBillLine(
                source_account_ref="primary",
                store_id=STORE_A,
                line_key=f"syn-line-{i}",
                lx_line_id=str(i),
                report_key="rk-a",
                report_date=D1117,
                posted_at=datetime(2026, 11, 10, 8, 0),
                posted_date=date(2026, 11, 10),
                transaction_type="Sale",
                amount_type="Product Price",
                amount=Decimal(amount),
                currency_code="USD",
                delete_flag=0,
                row_hash=f"h{i}",
                first_seen_at=NOW,
                last_seen_at=NOW,
            )
        )
    session.flush()
    refresh_periods(
        session, source_account_ref="primary", keys={(STORE_A, "rk-a")}, store_names={}, run_id=None
    )
    period = session.get(WalmartBillPeriod, ("primary", STORE_A, "rk-a"))
    assert period is not None and period.payable_amount == Decimal("15.5000")
    sync.apply_summary(
        session,
        period,
        rp.extract_payment_summary(D1117, page("20", start="11/10/2026", end="11/10/2026")),
        now=NOW,
    )
    session.flush()
    session.expire_all()
    # 领星再同步重算这一期：应付仍是沃尔玛的 20，差额按新的领星合计重算
    refresh_periods(
        session, source_account_ref="primary", keys={(STORE_A, "rk-a")}, store_names={}, run_id=None
    )
    session.expire_all()
    period = session.get(WalmartBillPeriod, ("primary", STORE_A, "rk-a"))
    assert period is not None
    assert period.payable_amount == Decimal("20.0000")
    assert period.walmart_diff == Decimal("4.5000")
    assert period.payable_source == "walmart" and period.amount_sum == Decimal("15.5000")
    assert period.walmart_synced_at == NOW


def test_payable_source_and_walmart_value_must_agree(session: Session) -> None:
    period = add_period(session, STORE_A, "rk-x", D1117, "1")
    period.payable_source = "walmart"  # 没有沃尔玛金额却标 walmart
    with pytest.raises(IntegrityError):
        session.flush()


def test_recon_protected_mode_uses_scoped_v3_gateway(monkeypatch):
    from app.db import session as db_session
    from app.integrations.walmart import generic_client
    from app.integrations.walmart.client import WalmartResult
    from app.integrations.walmart.gateway import GatewayError
    from app.modules.walmart_scf import persistence

    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared")
    monkeypatch.setattr(
        generic_client, "call_walmart", lambda *a, **kw: pytest.fail("legacy fallback")
    )
    monkeypatch.setattr(db_session, "get_session_factory", lambda: object())
    calls = []

    class FakeGateway:
        stores = frozenset({"CN2601"})

        def call(self, store_code, operation, *, actor, params):
            calls.append((store_code, operation, actor, params))
            if store_code not in self.stores:
                raise GatewayError("WALMART_STORE_NOT_AUTHORIZED")
            return WalmartResult(200, {"ok": True}, request_id="a" * 32)

    monkeypatch.setattr(persistence, "build_production_gateway", lambda factory: FakeGateway())
    call = sync.production_call()
    result = call(
        "CN2601", "GET", rp.RECON_DATES_PATH, query={"reportVersion": "v1"}, response_kind="json"
    )
    assert result.request_id == "a" * 32
    store, operation, actor, params = calls[0]
    assert store == "CN2601" and operation == "recon_report_dates"
    assert actor.store_codes == {"CN2601"}
    assert actor.operations == {"recon_report_dates", "recon_report_json"}
    assert params == {"reportVersion": "v1"}
    with pytest.raises(rp.ReconPayoutError, match="WALMART_RECON_PATH_NOT_ALLOWED"):
        call("CN2601", "POST", rp.RECON_FILE_PATH, query={}, response_kind="json")
    with pytest.raises(rp.ReconPayoutError, match="WALMART_RECON_PATH_NOT_ALLOWED"):
        call("CN2601", "GET", "/v3/synthetic", query={}, response_kind="json")
    assert len(calls) == 1
    with pytest.raises(rp.ReconPayoutError, match="WALMART_STORE_NOT_AUTHORIZED"):
        call("CN2602", "GET", rp.RECON_DATES_PATH, query={}, response_kind="json")


def test_recon_coexistence_keeps_existing_route(monkeypatch):
    from app.integrations.walmart import generic_client
    from app.modules.walmart_scf import persistence

    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared-coexist")
    monkeypatch.setattr(
        persistence, "build_production_gateway", lambda *a, **kw: pytest.fail("unexpected switch")
    )
    assert sync.production_call() is generic_client.call_walmart


def test_recon_coexistence_per_store_and_no_fallback(monkeypatch):
    from unittest.mock import Mock

    from app.db import session
    from app.integrations.walmart import generic_client
    from app.integrations.walmart.gateway import GatewayError
    from app.modules.walmart_scf import persistence

    monkeypatch.setenv("SZZSBJ_WALMART_PUBLIC_EXECUTION_MODE", "protected-shared-coexist")
    monkeypatch.setenv("SZZSBJ_FINANCE_WALMART_GATEWAY_RECON", "CN9901")
    gateway = Mock(stores=frozenset({"CN9901", "CN9902"}))
    builder = Mock(return_value=gateway)
    legacy = Mock()
    monkeypatch.setattr(generic_client, "call_walmart", legacy)
    monkeypatch.setattr(persistence, "build_production_gateway", builder)
    monkeypatch.setattr(session, "get_session_factory", lambda: object())
    call = sync.production_call()
    call("CN9902", "GET", rp.RECON_DATES_PATH, query={}, response_kind="json")
    builder.assert_not_called()
    for path in (rp.RECON_DATES_PATH, rp.RECON_FILE_PATH):
        call("CN9901", "GET", path, query={}, response_kind="json")
    assert [c.args[1] for c in gateway.call.call_args_list] == [
        "recon_report_dates",
        "recon_report_json",
    ]
    assert gateway.call.call_args.kwargs["actor"].uid == "walmart-finance-recon"
    gateway.call.side_effect = GatewayError("WALMART_STORE_NOT_AUTHORIZED")
    with pytest.raises(rp.ReconPayoutError, match="WALMART_STORE_NOT_AUTHORIZED"):
        call("CN9901", "GET", rp.RECON_FILE_PATH, query={}, response_kind="json")
    legacy.assert_called_once()


def paged(session: Session, replies: dict[int, Any], offsets: list[int]) -> sync.StoreOutcome:
    def call(code: str, method: str, path: str, *, query: dict, response_kind: str) -> Result:
        if path == rp.RECON_DATES_PATH:
            return Result(200, {"availableApReportDates": ["11032026", "11172026"]})
        assert query["reportDate"] == "11172026"
        offsets.append(query["offset"])
        payload = replies[query["offset"]]
        return Result(payload, None) if isinstance(payload, int) else Result(200, payload)

    return sync.sync_recon_payouts(
        session,
        call=call,
        store_codes={STORE_A: "SYN01"},
        commit_each_store=False,
        repair_date=D1117,
    ).stores[0]


def incomplete(session: Session) -> WalmartBillPeriod:
    period = add_period(session, STORE_A, "repair", D1117, "95")
    sync.apply_summary(
        session, period, rp.extract_payment_summary(D1117, page("100", next_offset=34171)), now=NOW
    )
    session.flush()
    return period


def test_resume_and_repair_only_the_selected_period(session: Session) -> None:
    period = incomplete(session)
    add_period(session, STORE_A, "other", D1103, "99")
    offsets: list[int] = []
    fee = row("Adjustment", "-5")
    replies: dict[int, Any] = {
        0: page("100", next_offset=34171),
        34171: {
            "reportData": [fee, row("Sale", "3", order="order")],
            "nextOffset": 67011,
            "totalRecords": 2,
        },
        67011: 429,
    }
    assert paged(session, replies, offsets).error == "WALMART_RECON_RATE_LIMITED"
    assert offsets == [0, 34171, 67011]
    assert not period.walmart_account_rows_complete and period.walmart_account_rows == []
    replies[67011] = {"reportData": [fee], "nextOffset": -1, "totalRecords": 1}
    offsets.clear()
    assert paged(session, replies, offsets).written == 1
    assert offsets == [0, 67011]
    assert period.walmart_account_rows_complete
    assert [line["Amount"] for line in period.walmart_account_rows] == ["-5", "-5"]
    assert all("Ship to City" not in line for line in period.walmart_account_rows)
    assert period.walmart_diff == 5 and period.payable_amount == 100
    assert session.get(WalmartReconReportPage, ("primary", STORE_A, D1117, 67011))
    assert paged(session, replies, offsets).written == 0 and offsets == [0, 67011]


@pytest.mark.parametrize("cursor", [None, 0, False, "-1", 34171, 2**31])
def test_bad_cursor_can_be_retried(session: Session, cursor: Any) -> None:
    period = incomplete(session)
    tail = {"reportData": [row("Fee", "-1")], "totalRecords": 1, "nextOffset": cursor}
    replies = {0: page("100", next_offset=34171), 34171: tail}
    assert paged(session, replies, []).failed_periods == [(D1117, "WALMART_RECON_CURSOR_INVALID")]
    assert not period.walmart_account_rows_complete
    replies[34171] = {**tail, "nextOffset": -1}
    assert paged(session, replies, []).written == 1


def test_changed_header_and_bad_pages_do_not_publish(session: Session) -> None:
    period = incomplete(session)
    head = page("100", next_offset=34171)
    for tail in [
        page("100"),
        {**head, "totalRecords": 0},
        {"reportData": [], "totalRecords": 0, "nextOffset": -1},
    ]:
        assert paged(session, {0: head, 34171: tail}, []).failed_periods
    assert paged(session, {0: page("101")}, []).failed_periods == [
        (D1117, "WALMART_RECON_HISTORY_CHANGED")
    ]
    assert period.payable_amount == 100 and not period.walmart_account_rows_complete
    assert period.walmart_synced_at == NOW


@pytest.mark.parametrize(
    "issue",
    ["ok", "no_release", "wrong_date", "different_count", "closed", "reviewed", "same_amount"],
)
def test_sparse_period_needs_exact_evidence(
    session: Session, issue: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.settlement_profit.order_review import calc

    period = add_period(
        session, STORE_A, "sparse", D1117, "14.94", line_count=1, end=date(2026, 11, 5)
    )
    period.first_posted_date = period.last_posted_date = date(2026, 11, 5)
    if issue == "different_count":
        period.line_count = 2
    if issue == "closed":
        monkeypatch.setattr(calc, "month_is_closed", lambda *a, **kw: True)
    if issue in {"reviewed", "same_amount"}:
        monkeypatch.setattr(sync, "_period_is_in_review", lambda *a: True)
    data = page("14.94" if issue == "same_amount" else "31.75")
    items = data["reportData"]
    items[:2] = [
        row(
            "Adjustment",
            "14.94",
            **{
                "Transaction Posted Timestamp": "11/04/2026"
                if issue == "wrong_date"
                else "11/05/2026"
            },
        )
    ]
    if issue not in {"no_release", "same_amount"}:
        items.append(
            row("Release Reserve", "16.81", **{"Transaction Posted Timestamp": "11/13/2026"})
        )
    data["totalRecords"] = len(items)
    fake = FakeWalmart({"SYN01": ["11172026"], "SYN02": []}, {("SYN01", "11172026"): data})
    result = run(session, fake)
    if issue in {"ok", "same_amount"}:
        assert result.written == 1 and not result.reset
        assert period.payable_amount == Decimal("14.94" if issue == "same_amount" else "31.75")
        assert period.payable_source == "walmart"
        assert run(session, fake).written == 0
    else:
        assert result.stores[0].failed_periods
        assert period.walmart_total_payable is None and period.payable_amount == Decimal("14.94")


def test_partial_task_is_not_reported_as_success(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.walmart_bills import tasks

    monkeypatch.setattr(tasks, "enabled", lambda: True)
    monkeypatch.setattr(tasks, "get_session_factory", lambda: Session)
    monkeypatch.setattr(tasks, "production_call", lambda: None)
    monkeypatch.setattr(tasks, "production_store_codes", lambda: {})
    failure = sync.StoreOutcome(
        "SYN01", [sync.PeriodOutcome(D1117, "error", "WALMART_RECON_PERIOD_MISMATCH")]
    )
    monkeypatch.setattr(
        tasks,
        "sync_recon_payouts",
        lambda *a, **kw: sync.ReconPayoutSyncResult(NOW, stores=[failure]),
    )
    with pytest.raises(RuntimeError, match="WALMART_RECON_INCOMPLETE"):
        tasks.recon_payout_sync_task.run()
