from datetime import date
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.modules.business_rules import manual_commission as manual
from app.modules.business_rules.repository import BusinessRulesRepository
from app.modules.business_rules.service import BusinessRulesService
from app.modules.integration_sync import data_pages_business_rules_v4


def _job(**values):
    row = {
        "operation_type": "commission_recalculate",
        "source_account_ref": "test-account",
        "store_id": "test-store",
        "rule_scope": "item",
        "item_ids": ["test-item"],
        "start_date": None,
        "end_date": None,
    }
    row.update(values)
    return row


def _service(job, claimed=True):
    session = MagicMock(spec=Session)
    service = BusinessRulesService(session)
    service.repository = MagicMock(spec=BusinessRulesRepository)
    service.repository.get_operation_job.return_value = job
    service.repository.mark_job_running.return_value = claimed
    return service, session


@pytest.mark.parametrize("job", [None, _job(operation_type="unrelated")])
def test_unrelated_job_is_not_executed(job):
    service, session = _service(job)
    service.execute_recalculate_job("synthetic-job")
    service.repository.mark_job_running.assert_not_called()
    session.commit.assert_not_called()


def test_duplicate_delivery_does_not_recalculate():
    service, session = _service(_job(), claimed=False)
    service.execute_recalculate_job("synthetic-job")
    service.repository.business_dates_for_recalculate.assert_not_called()
    service.repository.mark_job_succeeded.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_called_once()


@pytest.mark.parametrize("returned_id, expected", [("job", True), (None, False)])
def test_job_claim_uses_atomic_queued_predicate(returned_id, expected):
    session = MagicMock(spec=Session)
    session.execute.return_value.scalar_one_or_none.return_value = returned_id
    assert BusinessRulesRepository(session).mark_job_running(job_id="job") is expected
    statement, parameters = session.execute.call_args.args
    assert "and status='queued'" in str(statement)
    assert "and operation_type='commission_recalculate'" in str(statement)
    assert "returning id" in str(statement)
    assert parameters == {"job_id": "job"}


@pytest.mark.parametrize(
    "requested_start, requested_end, expected_start, expected_end",
    [
        (None, None, date(2025, 1, 1), date(2026, 11, 30)),
        (date(2026, 10, 1), None, date(2026, 10, 1), date(2026, 11, 30)),
        (None, date(2026, 10, 31), date(2025, 1, 1), date(2026, 10, 31)),
        (date(2026, 10, 1), date(2026, 10, 31), date(2026, 10, 1), date(2026, 10, 31)),
    ],
)
def test_date_scope_and_canonical_runner(
    monkeypatch, requested_start, requested_end, expected_start, expected_end
):
    service, session = _service(_job(start_date=requested_start, end_date=requested_end))
    service.repository.date_bounds_for_recalculate.return_value = (
        date(2025, 1, 1),
        date(2026, 11, 30),
    )
    service.repository.business_dates_for_recalculate.return_value = [expected_start, expected_end]
    factory = MagicMock(return_value=(4, 2))
    monkeypatch.setattr(manual, "apply_day", factory)
    service.execute_recalculate_job("job")
    service.repository.business_dates_for_recalculate.assert_called_once_with(
        source_account_ref="test-account",
        store_id="test-store",
        item_ids=["test-item"],
        start_date=expected_start,
        end_date=expected_end,
    )
    assert [c.args[2] for c in factory.call_args_list] == [expected_start, expected_end]
    assert all(
        c.args[0] is session and c.args[1]["item_ids"] == ["test-item"]
        for c in factory.call_args_list
    )
    service.repository.mark_job_succeeded.assert_called_once_with(
        job_id="job",
        start_date=expected_start,
        end_date=expected_end,
        days_recalculated=2,
        daily_sales_rows=8,
        order_profit_rows=4,
    )
    assert session.commit.call_count == 2


def test_no_dates_in_requested_range(monkeypatch):
    service, _ = _service(_job(start_date=date(2027, 1, 1)))
    service.repository.date_bounds_for_recalculate.return_value = (
        date(2025, 1, 1),
        date(2026, 11, 30),
    )
    factory = MagicMock()
    monkeypatch.setattr(data_pages_business_rules_v4, "DataPagesRealSyncRunner", factory)
    service.execute_recalculate_job("job")
    factory.assert_not_called()
    service.repository.business_dates_for_recalculate.assert_not_called()
    assert service.repository.mark_job_succeeded.call_args.kwargs["days_recalculated"] == 0


def test_runner_failure_rolls_back_and_does_not_publish_success(monkeypatch):
    service, session = _service(_job(start_date=date(2026, 10, 1), end_date=date(2026, 10, 2)))
    service.repository.business_dates_for_recalculate.return_value = [date(2026, 10, 1)]
    monkeypatch.setattr(
        manual, "apply_day", MagicMock(side_effect=RuntimeError("synthetic failure"))
    )
    with pytest.raises(RuntimeError, match="synthetic failure"):
        service.execute_recalculate_job("job")
    session.rollback.assert_called_once()
    service.repository.mark_job_failed.assert_called_once()
    service.repository.mark_job_succeeded.assert_not_called()


@pytest.mark.parametrize(
    "job",
    [
        _job(item_ids=[]),
        _job(rule_scope="unknown"),
        _job(rule_scope="price_range", item_ids=[]),
        _job(rule_scope="price_range", item_ids=[], price_min_amount=8, price_max_amount=8),
    ],
)
def test_no_unsafe_scope(job):
    with pytest.raises(ValueError):
        manual.validate(job)


def test_no_change_not_counted(monkeypatch):
    service, _ = _service(_job(start_date=date(2026, 1, 1), end_date=date(2026, 1, 2)))
    service.repository.business_dates_for_recalculate.return_value = [date(2026, 1, 1)]
    monkeypatch.setattr(manual, "apply_day", MagicMock(return_value=(0, 0)))
    service.execute_recalculate_job("job")
    assert service.repository.mark_job_succeeded.call_args.kwargs["days_recalculated"] == 0


def test_commission_write_columns():
    db = MagicMock()
    db.execute.return_value.all.return_value = [("SKU", False)]
    db.execute.return_value.one.return_value = (1, 1)
    assert manual.apply_day(db, _job(), date(2026, 1, 1)) == (1, 1)
    daily, profit = [str(call.args[0]).lower() for call in db.execute.call_args_list[-2:]]
    assert "k.item_id=any(:items)" in daily and "k.store_id=:shop" in daily
    for stmt in (daily, profit):
        assert "delete from" not in stmt and "insert into" not in stmt
        changes = stmt.split(" set", 1)[1].split("from ", 1)[0]
        assert "commission_fee_amount=" in changes and "wfs" not in changes
