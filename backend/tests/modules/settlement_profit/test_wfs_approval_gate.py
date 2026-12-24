from datetime import date
from decimal import Decimal

import pytest

import tests.modules.wfs_fees.synth as S
from app.core.auth import Principal
from app.modules.settlement_profit.store_month.calc import _wfs_in, recalc_store_month
from app.modules.settlement_profit.store_month.service import summary
from app.modules.settlement_profit.store_month.sources import Period
from app.modules.settlement_profit.store_month.wfs_gate import WfsApprovalRequired, approved_periods
from app.modules.wfs_fees import amount_edits, period_review
from app.modules.wfs_fees.models import WfsReviewRule
from tests.modules.wfs_fees.test_amount_edits import ACTOR, prepare, upload
from tests.modules.wfs_fees.test_period_review import SECOND, command, enable, state
from tests.modules.wfs_fees.test_postgresql import (
    RK_1103,
    _lines,
)
from tests.modules.wfs_fees.test_postgresql import (
    service as service,
)
from tests.modules.wfs_fees.test_postgresql import (
    session as session,
)


def test_default_off_edited_auto_confirm_final_and_stale(session, service, monkeypatch):
    monkeypatch.setenv("SZZSBJ_WFS_AUTO_FIRST_ENABLED", "1")
    period = Period(
        RK_1103, date(2026, 11, 3), date(2026, 10, 17), date(2026, 10, 30), None, Decimal(6)
    )

    def gate(closing=False):
        return approved_periods(
            session,
            store_id=S.STORE_A,
            bill_month=date(2026, 10, 1),
            periods=[period],
            closing=closing,
        )

    upload(service)
    [row] = _lines(session, fee_type="LostInventory")
    assert gate() == set()
    enable(session)
    assert gate() == set()
    rule = session.get(WfsReviewRule, "test")
    rule.effective_from = date(2026, 11, 1)
    rule.profit_enabled = True
    session.flush()
    with pytest.raises(WfsApprovalRequired):
        gate()
    _, edit = prepare(session, row, "6.27")
    amount_edits.save(session, ACTOR, row.id, edit, "edit", "test")
    with pytest.raises(WfsApprovalRequired):
        gate()
    finance = Principal(user_id="finance-test", permissions=frozenset({"*"}))
    assert (
        period_review.submit(session, finance, command(state(session), "first"), "first")[0].status
        == "first_passed"
    )
    assert gate() == {RK_1103}
    assert _wfs_in(row, gate()).amount_usd == Decimal("6.27")
    assert _wfs_in(row, set()).amount_usd == Decimal("5.27")
    with pytest.raises(WfsApprovalRequired):
        gate(True)
    p = state(session)
    assert (
        period_review.submit(session, ACTOR, command(p), "self")[0].error
        == "EDITOR_CANNOT_FINALIZE"
    )
    assert period_review.submit(session, SECOND, command(p), "final")[0].status == "final_passed"
    assert gate(True) == {RK_1103}

    def published():
        return summary(session, bill_month=date(2026, 10, 1), store_ids=[S.STORE_A])

    assert published().store_profit_pending == "wfs_review_pending"
    result = recalc_store_month(session, store_id=S.STORE_A, bill_month=date(2026, 10, 1))
    assert result.status == "calculated"
    session.flush()
    assert published().store_profit_pending != "wfs_review_pending"
    upload(service, "-4.00")
    assert published().store_profit_pending == "wfs_review_pending"
    with pytest.raises(WfsApprovalRequired):
        gate()
