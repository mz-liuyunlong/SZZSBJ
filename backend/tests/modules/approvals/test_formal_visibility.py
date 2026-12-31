"""Run the production relationship predicates against disposable fixture rows."""

import sqlite3
from unittest.mock import MagicMock

import pytest

from app.modules.approvals import formal_visibility as policy
from app.modules.approvals.schemas import ApprovalQuery
from app.modules.approvals.service import ApprovalService


@pytest.fixture
def visible():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        create table app_approval_requests(id, applicant_id, status, approval_type, reviewed_by);
        create table app_approval_step_decisions(approval_id, reviewer_id, decision);
        insert into app_approval_requests values
        (1,'A','submitted','arr05_reason',null),
        (2,'A','approved','arr05_reason','B'),
        (3,'A','rejected','wfs_case_abandon','C'),
        (4,'A','withdrawn','wfs_case_abandon',null),
        (5,'B','submitted','wfs_case_abandon',null),
        (6,'C','submitted','wfs_case_abandon',null),
        (7,'C','submitted','new_product_evaluation_review',null),
        (8,'C','submitted','wfs_case_abandon',null);
        insert into app_approval_step_decisions values (3,'B','approved'),(6,'B','approved');
        create table cases(id, archive_requested_by, archive_reviewed_by,
            status,archive_review_status,archive_review_note);
        insert into cases values
        (9,'A',null,'archive_pending','pending',null),
        (10,'A','C','archived','approved','[当前审批] 好'),
        (11,'A','C','archived','approved','无可核验身份');
    """)

    def read(tab, actor="B", *, legacy=False, **kwargs):
        params = policy.params([], actor, False, False, False, False, False) | kwargs
        if legacy:
            source, condition = "cases c", policy.LEGACY[tab]
        else:
            source = "app_approval_requests a"
            condition = (policy.FORMAL | {"detail": policy.DETAIL, "action": policy.CAN_REVIEW})[
                tab
            ]
        return {row[0] for row in db.execute(f"select id from {source} where {condition}", params)}

    yield read
    db.close()


def test_applicant_and_assigned_reviewer(visible):
    assert visible("my_submissions", "A", view_all=True) == {1, 2, 3, 4}
    assert visible("pending", "A", arr05_reviewer=True) == set()
    assert visible("pending", arr05_reviewer=True) == {1}
    assert visible("pending", np_reviewer=True) == {7}
    assert visible("pending", wfs_reviewer=True) == {8}
    assert visible("detail", wfs_reviewer=True) == {2, 3, 5, 6, 8}


def test_step_history_and_read_only(visible):
    assert visible("approved") == {2, 3, 6}
    assert visible("rejected") == set()
    assert visible("rejected", "C") == {3}
    assert visible("pending", view_all=True) == {1, 5, 6, 7, 8}
    assert visible("action", view_all=True) == set()
    assert visible("action", view_all=True, wfs_reviewer=True) == {8}
    assert visible("approved", view_all=True) == {2}
    assert visible("detail", "D") == set()


def test_legacy_history_is_personal(visible):
    assert visible("my_submissions", "A", legacy=True) == {9, 10}
    assert visible("pending", legacy=True, wfs_reviewer=True) == {9}
    assert visible("pending", "A", legacy=True, wfs_reviewer=True) == set()
    assert visible("approved", legacy=True, wfs_reviewer=True) == set()
    assert visible("approved", "C", legacy=True) == {10}


def test_filtered_fallback_group_excludes_legacy():
    session = MagicMock()
    session.execute.return_value.scalar_one.return_value = 0
    session.execute.return_value.mappings.return_value.all.return_value = []
    ApprovalService(session).list_requests(
        ApprovalQuery(tab="my_submissions", view="all"),
        frozenset({"allowed"}),
        "A",
        False,
        view_all=True,
        exclude_types=("wfs_case_abandon",),
    )
    for call in session.execute.call_args_list:
        sql = str(call.args[0])
        assert "a.applicant_id=:actor" in sql
        assert "union all" not in sql
        assert "not (a.approval_type=any(:exclude_types))" in sql
        assert call.args[1]["exclude_types"] == ["wfs_case_abandon"]
