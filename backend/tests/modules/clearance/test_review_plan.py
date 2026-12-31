from datetime import date
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.api import ApiError
from app.modules.clearance import hybrid_v28, lifecycle_v28, service
from app.modules.clearance.router import ClearanceDecision


@pytest.mark.parametrize("value", [0, -1, 1.5, True, "2"])
def test_invalid_quantity(value):
    with pytest.raises(ValidationError):
        ClearanceDecision(decision="approved", expected_version=1, approved_qty=value)


def test_review_limits_and_legacy_clients():
    assert service.review_terms("approved", 9, 5, None, None) == (5, {})
    assert service.review_terms("approved", 9, 0, 4, date.max) == (None, {})
    assert service.review_terms("rejected", 9, 5, None, None) == (None, {})
    with pytest.raises(ApiError):
        service.review_terms("approved", 9, 5, 6, None)
    with pytest.raises(ApiError):
        service.review_terms("approved", 9, 5, 3, date.min)
    with pytest.raises(ApiError):
        service.review_terms("rejected", 9, 5, 3, date.max)


@pytest.mark.parametrize("split,qty", [(False, 3), (True, 12)])
def test_review_persists_plan_and_preserves_submission(monkeypatch, split, qty):
    write = MagicMock()
    read = MagicMock() if split else write
    row = dict(
        id=uuid4(),
        approval_id=uuid4(),
        applicant_ref="applicant",
        version=2,
        status="pending",
        source_account_ref="a",
        store_id="s",
        item_id="1",
        requested_qty=7,
    )
    monkeypatch.setattr(service, "_application_row", lambda *a, **kw: row)
    monkeypatch.setattr(service, "_get_request_listing", MagicMock())
    monkeypatch.setattr(hybrid_v28, "_source_listing", MagicMock())
    monkeypatch.setattr(service, "current_available", lambda *a: 12)
    monkeypatch.setattr(lifecycle_v28, "publish_approved_lifecycle", MagicMock())
    monkeypatch.setattr(hybrid_v28, "publish_approved_lifecycle", MagicMock())
    event = MagicMock()
    monkeypatch.setattr(service, "_event", event)
    write.execute.return_value.mappings.return_value.one.return_value = {"status": "submitted"}
    result = hybrid_v28.review_application(
        read,
        write,
        row["id"],
        frozenset({"a"}),
        "user",
        "approved",
        "",
        2,
        approved_qty=qty,
        due=date.max,
    )
    assert result["approved_qty"] == qty
    assert any(args[1].get("qty") == qty for args, _ in write.execute.call_args_list)
    assert row["requested_qty"] == 7
    _, app_id, kind, _, details = event.call_args.args
    assert kind == "running" and details["approved_qty"] == qty
    assert details["planned_completion_date"] == date.max.isoformat()
    snapshot = {**row, "planned_completion_date": "2026-01-01"}
    write.execute.return_value.mappings.return_value.all.return_value = [
        dict(application_id=app_id, event_type=kind, detail_json=details)
    ]
    plan = service.application_saved_metadata(
        write, [{**row, "approved_qty": qty}], {str(row["approval_id"]): snapshot}
    )
    assert plan[str(app_id)]["planned_completion_date"] == date.max.isoformat()
    assert snapshot["planned_completion_date"] == "2026-01-01"

    # An approved extension must also move the LA reconciliation cutoff.
    monkeypatch.setattr(service, "la_today", lambda: date(2027, 1, 1))
    events = write.execute.return_value.mappings.return_value.all.return_value
    write.execute.return_value.mappings.return_value.all.side_effect = [
        [{"id": row["approval_id"], "snapshot": snapshot}],
        events,
    ]
    running = {**row, "status": "running", "approved_qty": qty}
    assert service._reconcile_window(write, running) == (date(2027, 1, 1), False)
