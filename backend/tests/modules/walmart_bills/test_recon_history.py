"""合成九店及旧账期测试，禁止真实网关。"""

from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.walmart_bills.models import WalmartBillPeriod, WalmartReconReportPage
from app.modules.walmart_bills.recon_history import archive

from . import test_recon_payout as fixtures
from .test_recon_payout import FakeWalmart, Result, page, row, rp

session = fixtures.session


def test_history_no_period_required_and_idempotent(session: Session) -> None:
    stores = {str(i + 1): f"SYN{i}" for i in range(9)}
    dates = {
        code: [f"01{d:02d}2025" for d in range(1, n + 1)]
        for code, n in zip(stores.values(), [28, 31, 16, 16, 13, 12, 11, 10, 12], strict=True)
    }
    dates["SYN1"] += ["02012025", "02022025", "02032025"]
    fake = FakeWalmart(dates, {(code, d): page("9") for code, days in dates.items() for d in days})
    assert archive(session, fake, stores, pause=lambda _: None) == 152
    assert not fake.fetched()
    for _ in range(2):
        assert not archive(session, fake, stores, apply=True, pause=lambda _: None)
        assert len(fake.fetched()) == 152
    assert session.scalar(select(func.count()).select_from(WalmartReconReportPage)) == 152
    assert session.scalar(select(func.count()).select_from(WalmartBillPeriod)) == 0


def test_archive_limit_and_resume(session: Session) -> None:
    calls: list[int] = []

    def call(
        code: str, method: str, path: str, *, query: dict[str, Any], response_kind: str
    ) -> Result:
        if path == rp.RECON_DATES_PATH:
            return Result(200, {"availableApReportDates": ["10062026"]})
        pos = query["offset"]
        calls.append(pos)
        if not pos:
            return Result(200, page("9", next_offset=705))
        if len(calls) == 2:
            return Result(429, {})
        return Result(
            200, {"reportData": [row("Service Fee", "-1")], "nextOffset": -1, "totalRecords": 1}
        )

    stores = {"123": "SYN"}
    assert archive(session, call, stores, apply=True, pause=lambda _: None) == 1
    assert session.get(WalmartReconReportPage, ("primary", "123", date(2026, 10, 6), 0))
    assert archive(session, call, stores, apply=True, pause=lambda _: None) == 0
    assert archive(session, call, stores, apply=True, pause=lambda _: None) == 0
    assert calls == [0, 705, 0, 705]
