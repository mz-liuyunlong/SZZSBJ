"""Business decisions consume the verified IAM principal, never client-supplied role names."""

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from starlette.requests import Request

from app.core.api import ApiError
from app.core.auth import PREVIEW_PRINCIPAL_ID, Principal
from app.modules.ads_billing import router as ads
from app.modules.ads_billing.reconciliation import authorized_stores
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.integration_sync.dependencies import require_source_account_scope
from app.modules.settlement_profit.order_review import service as orders
from app.modules.settlement_profit.store_month import review as months
from app.modules.walmart_remote.router import list_jobs

ROOT = Principal("17", is_super_admin=True)
USER = Principal("18", frozenset({"page:ads:billing:view"}))
REFS = frozenset({"primary", "ads:CN2501", "ads:CN2601"})


@pytest.mark.parametrize(
    "kind", ["store", "finance_store", "source_account", "cash_account", "sku", "owner"]
)
def test_effective_scope_without_mutating_grants(kind, monkeypatch):
    raw = MagicMock(return_value={"12"})
    monkeypatch.setattr(RbacRepository, "resolve_user_data_scope", raw)
    repo = RbacRepository(MagicMock())
    assert repo.resolve_business_scope(ROOT, scope_type=kind) == {"*"}
    for uid in ("admin", PREVIEW_PRINCIPAL_ID, "device"):
        assert not repo.resolve_business_scope(Principal(uid), scope_type=kind)
    raw.assert_not_called()
    for actor in (USER, Principal("19", frozenset({"*"})), Principal("17")):
        assert repo.resolve_business_scope(actor, scope_type=kind) == {"12"}
        raw.assert_called_with(user_id=int(actor.user_id), scope_type=kind)


def test_ads_and_remote_scope(monkeypatch):
    db = MagicMock()
    raw = MagicMock(return_value=set())
    monkeypatch.setattr(RbacRepository, "resolve_user_data_scope", raw)
    monkeypatch.setattr(ads, "local", lambda: False)
    monkeypatch.setattr(ads, "staging_preview", lambda _: False)
    rows = [
        SimpleNamespace(store_id=str(i), code=c, name=c + "-fixture")
        for i, c in enumerate(["CN2501", "CN2601"], 12)
    ]
    db.execute.return_value.all.return_value = rows
    refs = require_source_account_scope(ROOT, lambda _: REFS, db)
    assert ads.access(db, ROOT, refs) == {"ads:CN2501": "12", "ads:CN2601": "13"}
    assert len(authorized_stores(db, ROOT, refs, None)) == 2
    req = Request({"type": "http"})
    db.scalars.return_value.all.return_value = []
    list_jobs(req, db, ROOT, refs)
    assert "store_id IN" not in str(db.scalars.call_args.args[0].whereclause)
    raw.assert_not_called()
    db.scalars.reset_mock()
    assert list_jobs(req, db, USER, refs).data == []
    db.scalars.assert_not_called()
    with pytest.raises(ApiError) as denied:
        ads.access(db, USER, refs)
    assert denied.value.status_code == 403
    raw.return_value = {"12"}
    assert ads.access(db, USER, refs) == {"ads:CN2501": "12"}
    list_jobs(req, db, USER, refs)
    assert "store_id IN" in str(db.scalars.call_args.args[0].whereclause)
    with pytest.raises(ApiError):
        authorized_stores(db, USER, refs, "CN2601")
    with pytest.raises(ApiError):
        authorized_stores(db, ROOT, refs, "UNKNOWN")
    db.execute.return_value.all.return_value = rows + rows
    with pytest.raises(ApiError) as conflict:
        ads.access(db, ROOT, refs)
    assert conflict.value.status_code == 409


@pytest.mark.parametrize("decision,status", [("pass", "final_passed"), ("reject", "rejected")])
def test_month_review_requires_first_stage(decision, status):
    payload = SimpleNamespace(stage="final", decision=decision)

    def advance(current, actor):
        return months._next_status(
            current,
            "pending",
            payload,
            actor.user_id,
            actor.user_id,
            allow_same_reviewer=actor.is_business_super_admin,
        )

    assert advance("first_passed", ROOT) == status
    with pytest.raises(months.StoreMonthError):
        advance("first_passed", USER)
    with pytest.raises(months.StoreMonthError):
        advance("pending", ROOT)


def test_order_review_preserves_audit_and_close(monkeypatch):
    db = MagicMock()
    row = SimpleNamespace(
        id=uuid4(),
        store_id="12",
        bill_month=None,
        period_key="p",
        line_key="l",
        review_status="first_passed",
        first_reviewed_by="17",
        version=1,
        reasons=[],
    )
    payload = SimpleNamespace(stage="final", decision="pass", comment=None)
    closed = MagicMock(return_value=False)
    monkeypatch.setattr(orders, "month_is_closed", closed)

    def approve(allowed):
        orders._apply_review(
            db, row, None, payload, "17", "review2", "req", allow_same_reviewer=allowed
        )

    with pytest.raises(orders.OrderReviewError):
        approve(False)
    closed.return_value = True
    with pytest.raises(orders.OrderReviewError):
        approve(True)
    db.add.assert_not_called()
    closed.return_value = False
    approve(True)
    assert row.review_status == "final_passed"
    assert row.final_reviewed_by == db.add.call_args.args[0].actor_id == "17"


def test_raw_scope_reads_stay_out_of_new_business_handlers():
    # Existing IAM maintenance, offline tasks and target-user checks use persisted grants.
    # A new interactive handler must use resolve_business_scope instead.
    allowed = {
        "iam/rbac_repository.py",
        "iam/rbac_service.py",
        "iam/phase1_snapshot.py",
        "finance_cashflow/access.py",
        "wfs_fees/report_sync/backfill.py",
        "notification_rules/studio_privacy.py",
        "notification_rules/studio_runtime.py",
        "operation_logs/access.py",
        "operation_logs/router.py",
    }
    root = Path(__file__).resolve().parents[3] / "app" / "modules"
    assert root.is_dir()
    unexpected = []
    for path in root.rglob("*.py"):
        source = path.read_text(encoding="utf-8-sig")
        if not path.is_relative_to(root / "iam") and any(
            table in source
            for table in (
                "app_user_data_scopes",
                "app_role_data_scopes",
                "app_user_data_scope_denials",
            )
        ):
            unexpected.append((path.relative_to(root).as_posix(), "direct scope table"))
        if "resolve_user_data_scope" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Attribute) and node.attr == "resolve_user_data_scope":
                name = path.relative_to(root).as_posix()
                if name not in allowed:
                    unexpected.append((name, node.lineno))
    assert not unexpected


def test_supplement_preserves_state_and_actual_actor(monkeypatch):
    from app.modules.approvals.service import ApprovalService

    db = MagicMock()
    service = ApprovalService(db)
    record = dict(
        status="info_required",
        version=2,
        applicant_id="91",
        approval_type="wfs_case_abandon",
        business_ref="case",
    )
    service._record = MagicMock(return_value=record)
    service._case = MagicMock(return_value={"status": "archive_pending"})
    service._event = MagicMock()
    payload = SimpleNamespace(expected_version=2, note="fixture", evidence="fixture")
    key = uuid4()
    with pytest.raises(ApiError):
        service.supplement(key, payload, REFS, USER.user_id)
    payload.expected_version = 1
    with pytest.raises(ApiError):
        service.supplement(key, payload, REFS, ROOT.user_id, allow_other_applicant=True)
    db.commit.assert_not_called()
    payload.expected_version = 2
    service.supplement(key, payload, REFS, ROOT.user_id, allow_other_applicant=True)
    service._event.assert_called_once_with(str(key), "resubmitted", ROOT.user_id, "fixture")


def test_clearance_cancel_preserves_system_workflow_and_actor(monkeypatch):
    from app.modules.clearance import hybrid_v28, service
    from app.modules.listing_rule_config import decision_reversal

    db = MagicMock()
    row = dict(status="pending", applicant_ref="91", approval_id=uuid4())
    monkeypatch.setattr(service, "_application_row", MagicMock(return_value=row))
    event = MagicMock()
    monkeypatch.setattr(service, "_event", event)
    monkeypatch.setattr(service, "_approval_event", MagicMock())
    key = uuid4()

    def cancel(actor):
        return hybrid_v28.cancel_application(
            db,
            db,
            key,
            REFS,
            actor.user_id,
            "fixture",
            allow_other_applicant=actor.is_business_super_admin,
        )

    with pytest.raises(ApiError):
        cancel(USER)
    row.update(applicant_ref=decision_reversal.ACTOR, note=decision_reversal.PREFIX)
    with pytest.raises(ApiError):
        cancel(ROOT)
    db.commit.assert_not_called()
    row.update(applicant_ref="91", note="")
    assert cancel(ROOT)["status"] == "cancelled"
    assert event.call_args.args[3] == ROOT.user_id


@pytest.mark.parametrize("super_admin", [True, False])
def test_review_http_routes_use_server_identity(monkeypatch, super_admin):
    from app.modules.settlement_profit.order_review import router as order_routes
    from app.modules.settlement_profit.store_month import router as month_routes

    principal = Principal(
        "17",
        frozenset({order_routes.REVIEW2_PERMISSION, month_routes.REVIEW2_PERMISSION}),
        is_super_admin=super_admin,
    )
    for route, module, method in [
        (order_routes.post_review, orders, "review_lines"),
        (month_routes.post_store_items_review, months, "review"),
        (month_routes.post_adjustments_review, months, "review"),
    ]:
        call = MagicMock(return_value={})
        monkeypatch.setattr(module, method, call)
        route(
            Request({"type": "http"}), MagicMock(), principal, SimpleNamespace(stage="final"), "key"
        )
        assert call.call_args.kwargs["allow_same_reviewer"] is super_admin
        assert call.call_args.kwargs["actor"] == "17"


@pytest.mark.parametrize("admin", [True, False])
def test_pending_wfs_mine_does_not_require_previous_reviewer(admin):
    from app.modules.approvals.schemas import ApprovalQuery
    from app.modules.approvals.service import ApprovalService

    session = MagicMock()
    session.execute.return_value.scalar_one.return_value = 0
    session.execute.return_value.mappings.return_value.all.return_value = []
    ApprovalService(session).list_requests(
        ApprovalQuery(tab="pending", view="mine"),
        REFS,
        "17",
        True,
        is_admin=admin,
    )
    for call in session.execute.call_args_list:
        sql = str(call.args[0])
        assert "c.archive_reviewed_by=:actor" not in sql
        params = call.args[1]
        assert params["actor"] == "17"
        assert params["is_admin"] is admin
        assert params["view_all"] is admin
        assert params["wfs_reviewer"] is True
        assert (
            "(:view_all or (:is_admin or (:wfs_reviewer and c.archive_requested_by "
            "is distinct from :actor)))" in " ".join(sql.split())
        )
