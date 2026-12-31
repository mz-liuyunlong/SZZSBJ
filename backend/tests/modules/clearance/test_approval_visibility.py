"""Exercise the actual clearance SQL predicates against in-memory business rows."""

import sqlite3
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.core.api import ApiError
from app.modules.clearance import hybrid_v28, service, visibility


@pytest.fixture
def records():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE biz_clearance_applications(
            id TEXT, approval_id TEXT, source_account_ref TEXT, applicant_ref TEXT,
            status TEXT, note TEXT);
        CREATE TABLE app_approval_requests(
            id TEXT, source_account_ref TEXT, approval_type TEXT, reviewed_by TEXT,
            status TEXT, reviewed_at TEXT);
        INSERT INTO biz_clearance_applications VALUES
            ('1','1','a','me','pending',NULL), ('2','2','a','alice','pending',NULL),
            ('3','3','a','alice','done',NULL), ('4','4','a','alice','running',NULL),
            ('5','5','a','alice','rejected',NULL), ('6','6','a','me','cancelled',NULL),
            ('7','7','a','alice','rejected',NULL), ('8','8','a','me','rejected',NULL);
        INSERT INTO app_approval_requests VALUES
            ('1','a','clearance_request',NULL,'submitted',NULL),
            ('2','a','clearance_request',NULL,'submitted',NULL),
            ('3','a','clearance_request','me','approved',NULL),
            ('4','a','clearance_request','bob','approved',NULL),
            ('5','a','clearance_request','me','rejected',NULL),
            ('7','b','clearance_request','me','rejected',NULL),
            ('8','a','clearance_request','bob','rejected',NULL);
    """)
    yield db
    db.close()


@pytest.mark.parametrize(
    ("tab", "reviewer", "view_all", "admin", "expected"),
    [
        ("my_submissions", True, True, True, "168"),
        ("pending", False, False, False, ""),
        ("pending", True, False, False, "2"),
        ("pending", False, True, False, "12"),
        ("approved", True, False, False, "3"),
        ("approved", False, True, False, "34"),
        ("rejected", False, False, False, "5"),
        ("related", False, False, False, "13568"),
        ("related", True, False, False, "123568"),
        ("related", False, False, True, "12345678"),
        (None, False, False, False, "12345678"),
    ],
)
def test_clearance_scope(records, tab, reviewer, view_all, admin, expected):
    params = {}
    clause = visibility.condition(params, "me", reviewer, tab, view_all, admin)
    query = f"SELECT a.id FROM {visibility.SOURCE} WHERE {clause} ORDER BY a.id"
    assert "".join(r[0] for r in records.execute(query, params)) == expected
    query = f"SELECT COUNT(*) FROM {visibility.SOURCE} WHERE {clause}"
    assert records.execute(query, params).fetchone()[0] == len(expected)


@pytest.mark.parametrize(
    ("reviewer", "admin", "expected"),
    [(False, False, []), (True, False, ["2"]), (True, True, ["1", "2"])],
)
def test_view_all_does_not_grant_actions(records, reviewer, admin, expected):
    records.row_factory = sqlite3.Row
    params = {}
    clause = visibility.condition(params, "me", reviewer, "pending", True, admin)
    rows = records.execute(
        f"SELECT {visibility.FIELDS} FROM {visibility.SOURCE} WHERE {clause} ORDER BY a.id", params
    )
    assert [row["id"] for row in rows if row["can_review"]] == expected


@pytest.mark.parametrize("split", [False, True])
def test_unrelated_detail_stops_before_loading_events_and_snapshots(split):
    write = MagicMock()
    read = MagicMock() if split else write
    write.execute.return_value.mappings.return_value.first.return_value = None
    with pytest.raises(ApiError) as error:
        hybrid_v28.application_detail(read, write, uuid4(), frozenset({"a"}), "me", reviewer=False)
    assert error.value.status_code == 404
    assert write.execute.call_count == 1
    sql = str(write.execute.call_args.args[0])
    assert "a.applicant_ref=:actor" in sql and "cr.reviewed_by=:actor" in sql
    assert "a.source_account_ref=ANY(:accounts)" in sql


@pytest.mark.parametrize("split", [False, True])
def test_reject_self_review_before_mutating(split, monkeypatch):
    write = MagicMock()
    read = MagicMock() if split else write
    row = MagicMock(return_value={"applicant_ref": "me", "status": "pending", "version": 1})
    monkeypatch.setattr(service, "_application_row", row)
    with pytest.raises(ApiError) as error:
        hybrid_v28.review_application(
            read, write, uuid4(), frozenset({"a"}), "me", "approved", "", 1
        )
    assert error.value.status_code == 403
    assert row.call_args.kwargs["lock"]
    write.execute.assert_not_called()
