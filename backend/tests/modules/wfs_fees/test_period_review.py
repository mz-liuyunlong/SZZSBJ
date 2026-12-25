from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

import tests.modules.wfs_fees.synth as S
from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.wfs_fees import period_review as review
from app.modules.wfs_fees.models import WfsReviewRule
from app.modules.wfs_fees.period_read import AMOUNTS, RbacRepository
from app.modules.wfs_fees.report_models import WalmartWfsReportJob
from tests.modules.wfs_fees.test_amount_edits import ACTOR, prepare, upload
from tests.modules.wfs_fees.test_period_read import read
from tests.modules.wfs_fees.test_postgresql import (
    NOW,
    RK_1103,
    _lines,
)
from tests.modules.wfs_fees.test_postgresql import (
    service as service,
)
from tests.modules.wfs_fees.test_postgresql import (
    session as session,
)

SECOND = Principal(user_id="bob", permissions=frozenset({"*"}))


def test_legacy_switch_only_confirms(session, service, monkeypatch):
    monkeypatch.setenv("SZZSBJ_WFS_AUTO_FIRST_ENABLED", "1")
    enable(session)
    upload(service, "-6.26")
    p = state(session)
    assert p.review_status == "pending"
    assert review.submit(session, ACTOR, command(p, "first"), "manual")[0].status == "first_passed"


def enable(db):
    db.add(
        WfsReviewRule(
            rule_version="test",
            effective_from=date(2026, 10, 1),
            approved_by="test",
            approved_at=NOW,
            change_reason="synthetic",
        )
    )
    db.add(
        WalmartWfsReportJob(
            source_account_ref="primary",
            store_id=S.STORE_A,
            store_code="ZZ",
            report_type="SETTLEMENT",
            origin="manual",
            requested_by="test",
            period_start=date(2026, 10, 17),
            period_end=date(2026, 10, 30),
            status="imported",
            next_action_at=NOW,
        )
    )
    db.commit()


def state(db, actor=ACTOR):
    p = read(db, keys=[RK_1103]).items[0]
    review.annotate(db, p, review.active_rules(db), actor)
    return p


def command(p, stage="final", decision="pass"):
    return review.Command(
        items=[
            review.Selection(
                store_id=p.store_id,
                report_key=p.report_key,
                version=p.review_version,
                snapshot=p.snapshot or "x" * 64,
            )
        ],
        stage=stage,
        decision=decision,
        comment="合成记录",
        confirmed=True,
    )


def test_disabled_by_default_and_over_tolerance(session, service, monkeypatch):
    upload(service)
    p = state(session)
    assert p.review_status == "disabled"
    assert review.submit(session, ACTOR, command(p, "first"), "a")[0].error == "REVIEW_DISABLED"
    enable(session)
    p = state(session)
    assert p.blocker == "CONFIRMATION_REQUIRED"
    assert (
        review.submit(session, ACTOR, command(p, "first"), "b")[0].error == "CONFIRMATION_REQUIRED"
    )

    confirm = command(p, "confirm")
    with pytest.raises(ValueError):
        review.Command.model_validate({**confirm.model_dump(), "comment": " "})
    monkeypatch.setattr(
        RbacRepository,
        "resolve_user_data_scope",
        lambda *a, **kw: {"primary"} if kw["scope_type"] == "source_account" else {S.STORE_A},
    )
    with pytest.raises(ApiError):
        review.submit(
            session,
            Principal("123", frozenset({"action:finance:wfs-fees:adjust", AMOUNTS})),
            confirm,
            "legacy",
        )
    verifier = Principal(user_id="123", permissions=frozenset({review.CONFIRM, AMOUNTS}))
    with pytest.raises(ApiError):
        review.submit(session, verifier, command(p, "first"), "no")
    assert review.submit(session, verifier, confirm, "confirm")[0].status == "pending"
    assert review.submit(session, verifier, confirm, "confirm")[0].replayed
    current = state(session)
    assert (
        review.submit(
            session,
            Principal("123", frozenset({review.FIRST, AMOUNTS})),
            command(current, "first"),
            "self",
        )[0].error
        == "WFS_HANDLER_CONFLICT"
    )
    assert current.confirmation_status == "manual_confirmed" and current.delta == p.delta
    assert (
        review.submit(session, ACTOR, command(current, "first"), "first")[0].status
        == "first_passed"
    )
    assert (
        review.submit(session, SECOND, command(state(session)), "final")[0].status == "final_passed"
    )


def test_change_requires_new_confirmation(session, service):
    enable(session)
    upload(service)
    assert (
        review.submit(session, ACTOR, command(state(session), "confirm"), "confirm")[0].status
        == "pending"
    )
    upload(service, "-4.27")
    assert state(session).blocker == "CONFIRMATION_REQUIRED"


def test_auto_manual_revert_reject_and_separation(session, service):
    enable(session)
    upload(service, "-6.26")
    p = state(session)
    assert not p.can_finalize and p.review_status == "pending" and not p.first_actor
    assert p.confirmation_status == "auto_confirmed"
    assert review.submit(session, ACTOR, command(p), "skip")[0].error == "STAGE_ORDER"
    assert (
        review.submit(session, SECOND, command(p, "first"), "initial")[0].status == "first_passed"
    )
    p = state(session)
    assert p.can_finalize
    [line] = _lines(session, fee_type="LostInventory")
    with pytest.raises(ApiError) as error:
        prepare(session, line, "6.27")
    assert error.value.code == "REVIEWED_LOCKED"
    cmd = command(p, decision="reject")
    assert review.submit(session, ACTOR, cmd, "a")[0].status == "rejected"
    assert review.submit(session, ACTOR, cmd, "a")[0].replayed
    review.refresh(session, S.STORE_A)
    p = state(session)
    assert p.review_status == "rejected"
    assert review.submit(session, ACTOR, command(p, "first"), "b")[0].status == "first_passed"
    p = state(session)
    assert review.submit(session, ACTOR, command(p), "c")[0].error == "SAME_REVIEWER"
    assert review.submit(session, SECOND, command(p), "d")[0].status == "final_passed"
    upload(service, "-5.26")
    assert state(session).changed_after_review
    assert len(review.history(session, SECOND, S.STORE_A, RK_1103)) == 5
    root = Principal("9000", frozenset({"*"}), is_super_admin=True)
    changed = state(session, root)
    result = review.submit(session, root, command(changed, "final", "revert"), "undo-stale-final")
    assert result[0].status == "pending"
    assert len(review.history(session, root, S.STORE_A, RK_1103)) == 6


def test_missing_coverage_and_stale(session, service):
    enable(session)
    job = session.scalar(
        select(WalmartWfsReportJob).where(WalmartWfsReportJob.store_id == S.STORE_A)
    )
    job.period_start = date(2026, 10, 19)
    session.flush()
    upload(service, "-6.27")
    assert state(session).blocker == "SOURCE_INCOMPLETE"
    job.period_start = date(2026, 10, 17)
    session.flush()
    review.refresh(session, S.STORE_A)
    p = state(session)
    assert p.confirmation_status == "auto_confirmed" and p.delta == Decimal(0)
    upload(service, "-5.27")
    assert state(session).review_status == "pending"
    assert review.submit(session, ACTOR, command(p), "late")[0].error == "STALE_VERSION"


def test_late_bill_restores_unassigned_without_reimport(session, service):
    upload(service, "-6.27")
    [row] = _lines(session, fee_type="LostInventory")
    row.report_key = row.report_date = None
    session.flush()
    review.match_late_bills(session, S.STORE_A, {RK_1103})
    assert row.report_key is None
    enable(session)
    review.match_late_bills(session, S.STORE_A, {RK_1103})
    assert row.report_key == RK_1103 and state(session).confirmation_status == "auto_confirmed"


@pytest.mark.parametrize(("stage", "key"), [("first", review.FIRST), ("final", review.FINAL)])
def test_revert_and_pass_are_distinct_grants(stage, key):
    cmd = review.Command(
        stage=stage,
        decision="revert",
        confirmed=True,
        items=[review.Selection(store_id="1", report_key="test", version=0, snapshot="a" * 64)],
    )
    for permission, reason in [
        (key, "FORBIDDEN"),
    ]:
        with pytest.raises(ApiError) as error:
            review.submit(None, Principal("42", frozenset({permission})), cmd, "fixture")
        assert error.value.code == reason
    cmd.decision = "pass"
    with pytest.raises(ApiError) as error:
        review.submit(None, Principal("42", frozenset({key + "-revert"})), cmd, "fixture")
    assert error.value.code == "FORBIDDEN"


def test_super_admin_can_handle_both_stages_without_skipping_state_checks(session, service):
    enable(session)
    upload(service)
    root = Principal("9000", frozenset({"*"}), is_super_admin=True)
    p = state(session, root)
    assert (
        review.submit(session, root, command(p, "confirm"), "confirm-root")[0].status == "pending"
    )
    p = state(session, root)
    assert review.submit(session, root, command(p), "skip-root")[0].error == "STAGE_ORDER"
    assert (
        review.submit(session, root, command(p, "first"), "first-root")[0].status == "first_passed"
    )
    p = state(session, root)
    assert p.can_finalize and not p.final_blocker
    assert review.submit(session, root, command(p), "final-root")[0].status == "final_passed"

    for stage, status in [("final", "first_passed"), ("first", "pending")]:
        p = state(session, root)
        assert (
            review.submit(session, root, command(p, stage, "revert"), "undo-" + stage)[0].status
            == status
        )

    for stage, expected in [("first", "first_passed"), ("final", "final_passed")]:
        row = state(session, root)
        assert (
            review.submit(session, root, command(row, stage), "again-" + stage)[0].status
            == expected
        )
