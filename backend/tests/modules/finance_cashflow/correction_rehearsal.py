"""Two isolated 247 rehearsal branches. Never execute against a shared database."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import phase1_rehearsal as grants
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.core.config import get_database_url, get_settings
from app.modules.finance_cashflow import correction_batch as batch
from app.modules.finance_cashflow import journal as j
from app.modules.finance_cashflow.access import JournalAccess
from app.modules.finance_cashflow.account_schemas import ManualLineCreate
from app.modules.finance_cashflow.correction_plan import CorrectionManifest, ledger
from app.modules.finance_cashflow.manual_lines import create_manual_line
from app.modules.finance_cashflow.models import (
    FinanceCashLineEvent as Event,
)
from app.modules.finance_cashflow.models import (
    FinanceCashLineState as State,
)
from app.modules.finance_cashflow.review_evidence import CORRECT, REVERT
from app.modules.finance_cashflow.schemas import CashflowLineEventRequest
from app.modules.finance_cashflow.service import CashflowService
from app.modules.iam.phase1_batch import Approval
from app.modules.iam.phase1_plan import BASE, HEAD, Blocked
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.iam.security import issue_access_token


def seed(engine):
    grants.seed_roles(engine)
    targets = [(0, 11)] * 4 + [
        (k, 12) for k, n in enumerate([2, 4, 6, 13, 2, 6, 9, 11, 18, 38]) for _ in range(n)
    ]
    finished = [(1 + n % 12, 10 + n % 24 // 12) for n in range(346)] + [(1, 12)] * 34
    pending = [(n % 9, 12) for n in range(19)] + [(15, 12)] * 2 + [(16, 12)] * 9
    with Session(engine) as s:
        ids = []
        for n, (k, month) in enumerate(targets + finished + pending):
            line = create_manual_line(
                s,
                ManualLineCreate(
                    account_key=grants.KEYS[k],
                    business_date=date(2026, month, 1 + n % 20),
                    direction="out",
                    amount=Decimal(n + 1) / 100,
                    description=f"演练样本{n:03}",
                    category_code="G01" if n < 493 else None,
                    idempotency_key=f"fixture-correction-{n}",
                ),
                actor="9000",
                request_id=f"seed-{n}",
            )
            ids.append(line.line_uid)
        for n, uid in enumerate(ids[:493]):
            st = s.get(State, uid)
            tick = datetime.now(UTC)
            st.stage = "ok1" if n < 113 else "ok2"
            st.review_note = "旧意见"
            st.version = 1 if n < 113 else 2
            if n < 38 or 113 <= n < 123:
                s.add(
                    Event(
                        line_uid=uid,
                        actor="9000" if n < 113 else "legacy",
                        kind="set_text",
                        payload={},
                        created_at=tick,
                    )
                )
                st.version += 1
            if n in (0, 113):
                st.manual_pair = "pair-test"
                st.parts = [{"amount": "0.0100", "category_code": "G01"}]
            s.add(
                Event(
                    line_uid=uid,
                    actor="9000",
                    kind="review1_pass",
                    payload={"note": "旧意见"},
                    created_at=tick + timedelta(microseconds=2),
                )
            )
            if n >= 113:
                s.add(
                    Event(
                        line_uid=uid,
                        actor="9000",
                        kind="review2_pass",
                        payload={},
                        created_at=tick + timedelta(microseconds=4),
                    )
                )
        # Single supplemental batch and file. Keep a different original file.
        s.flush()

        def raw(key):
            return s.execute(
                text(
                    "select first_import_id,first_raw_file_id from "
                    "std_finance_cashflow_lines where line_uid=:k"
                ),
                {"k": key},
            ).one()

        batch_id, file_id = raw(ids[-1])
        original = raw(ids[-12])[1]
        args = {"batch": batch_id, "file": file_id, "orig": original, "keys": ids[-11:]}
        s.execute(
            text(
                "update raw_finance_cashflow_files set provider='pingpong' "
                "where file_id in (:orig,:file)"
            ),
            args,
        )
        s.execute(
            text(
                "update landing_finance_cashflow_imports set uploader='service:9000' "
                "where import_id=:batch"
            ),
            args,
        )
        s.execute(
            text(
                "update std_finance_cashflow_lines set first_import_id=:batch,"
                "last_import_id=:batch,first_raw_file_id=:file,last_raw_file_id=:file "
                "where line_uid=any(:keys)"
            ),
            args,
        )
        s.execute(
            text(
                "update std_finance_cashflow_line_occurrences set import_id=:batch,"
                "raw_file_id=:file where line_uid=any(:keys)"
            ),
            args,
        )
        s.commit()
    print("seeded 523 synthetic lines")


def roster(engine):
    with Session(engine) as s:
        ids = list(
            s.scalars(text("select line_uid from std_finance_cashflow_lines order by description"))
        )
        assert len(ids) == 523
        original, sha = s.execute(
            text(
                "select f.file_id,f.sha256 from raw_finance_cashflow_files f "
                "join std_finance_cashflow_lines l on l.first_raw_file_id=f.file_id "
                "where l.line_uid=:k"
            ),
            {"k": ids[-12]},
        ).one()
        bid = s.scalar(
            text("select first_import_id from std_finance_cashflow_lines where line_uid=:k"),
            {"k": ids[-1]},
        )
    m = CorrectionManifest(
        template="review511-v2",
        batch="RC511-rehearse",
        database=grants.NAME,
        environment="test",
        release="b" * 40,
        expires=datetime(2099, 1, 1, tzinfo=UTC),
        supplement=dict(
            original_file=original, original_sha=sha, handler=9000, import_id=bid, lines=ids[-11:]
        ),
        original=ids[:75],
        targets=ids[:113],
        protected=ids[113:493],
    )
    with Session(engine) as s:
        s.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        m.protected_digest = ledger(s, m)["protected"]
    return m


def tokens(engine):
    with Session(engine) as s, s.begin():
        values = []
        for uid in [9000, 9001, 9002]:
            token, h, t = issue_access_token()
            grants.IamRepository(s).create_session(user_id=uid, token_hash=h, expires_at=t)
            values.append(token)
        return values


def migrate(direction, rev):
    subprocess.run(["alembic", direction, rev], check=True)


def authorize(mode, key, digest, users):
    if key == grants.BATCH:
        return grants.GrantApproval(users[1], f"{mode}:{key}:{digest}")
    return Approval(users[1], users[2], f"{mode}:{key}:{digest}")


def scenario(engine, branch):
    m = roster(engine)
    users = tokens(engine)
    if branch == "undo":
        grants.blocked(
            lambda: batch.run(engine, "plan", m.model_copy(update={"protected_digest": "0" * 64})),
            "protected-drift",
        )
        from app.modules.iam.phase1_snapshot import finance, snapshot

        for field, value, code in [
            ("handler", 9001, "wrong-original-actor"),
            ("original_sha", "0" * 64, "wrong-original-actor"),
            ("lines", [m.supplement.lines[0]] * 11, "supplement-roster"),
        ]:
            bad = m.model_copy(deep=True)
            setattr(bad.supplement, field, value)
            grants.blocked(lambda bad=bad: batch.run(engine, "plan", bad), code)
        with Session(engine) as s:
            report = finance(s, snapshot(s, v2=True))
            assert report["uncovered"] == 124 and len(report["unverified_imports"]) == 11
            assert "service:9000" not in str(report)
            print("identity gate PASS 124 uncovered, 11 unverified")
            s.rollback()
    plan = batch.run(engine, "plan", m)
    before = plan["ledger"]
    assert plan["uncovered_before"] == 124 and before["locked_months"] == 24
    gm = grants.manifest(engine)
    old = grants.run(engine, "plan", gm, grants.BATCH)
    assert old["finance"]["uncovered"] == 124 and old["finance"]["locked_lines"] == 346
    print("baseline 523 / 30 todo / 124 blocked / 380 final / 24 locked months")
    auth = authorize("apply", m.batch, plan["plan"], users)

    def apply():
        return batch.run(engine, "apply", m, auth)

    if branch == "undo":
        bad = m.model_copy(update={"targets": [*m.targets[:-1], m.targets[1]]})
        grants.blocked(lambda: batch.run(engine, "plan", bad), "invalid-roster")
        grants.blocked(
            lambda: batch.run(engine, "apply", m, Approval(users[0], users[1], auth.confirmation)),
            "original-reviewer",
        )
        with patch.object(
            RbacRepository, "append_audit_event", side_effect=Blocked("audit-failure")
        ):
            grants.blocked(apply, "audit-failure")
        change = batch.change

        def fail_half(s, line, *args):
            if line.line_uid == sorted(m.targets)[37]:
                raise Blocked("half-failure")
            return change(s, line, *args)

        with patch.object(batch, "change", fail_half):
            grants.blocked(apply, "half-failure")
        assert batch.run(engine, "plan", m) == plan

        def competing(_):
            try:
                return apply()
            except Blocked as exc:
                assert str(exc) == "batch-busy"
                print("blocked batch-busy")
                return {"changed": False}

        with ThreadPoolExecutor(max_workers=2) as pool:
            outputs = list(pool.map(competing, range(2)))
        assert sum(r["changed"] for r in outputs) == 1
        out = next(r for r in outputs if r["changed"])
    else:
        out = apply()
    assert out["verified"] and out["finance"]["uncovered"] == 0
    assert out["finance"]["stages"] == {"todo": 143, "ok2": 380}
    assert out["finance"]["locked_lines"] == 346
    assert not apply()["changed"]
    from app.modules.finance_cashflow.models import FinanceCashLine
    from app.modules.finance_cashflow.review_evidence import check_review, evidence

    with Session(engine) as s:
        for uid in m.supplement.lines:
            line = s.get(FinanceCashLine, uid)
            assert evidence(s, line)[0] == {"9000"}
            try:
                check_review(s, line, "9000", "review1_pass")
            except ApiError:
                pass
            else:
                raise AssertionError("supplement self-review")
            check_review(s, line, "9001", "review1_pass")
        print("11 bound, self-review denied, independent reviewer allowed")
    with Session(engine) as s:
        assert all(s.get(State, uid).review_note is None for uid in m.targets)
    forecast = grants.run(engine, "plan", gm, grants.BATCH)
    assert old["forecast"] != forecast["forecast"]
    migrate("upgrade", HEAD)
    grants.blocked(
        lambda: grants.run(
            engine, "plan", gm.model_copy(update={"forecast": old["forecast"]}), grants.BATCH
        ),
        "forecast-drift",
    )
    gm = gm.model_copy(update={"forecast": forecast["forecast"]})
    approved = grants.run(engine, "plan", gm, grants.BATCH)
    gauth = authorize("apply", grants.BATCH, approved["plan"], users)
    gout = grants.run(engine, "apply", gm, grants.BATCH, gauth)
    grants.assert_main_catalog(engine, granted=True)
    assert gout["verified"] and gout["finance"] == forecast["finance"]
    assert all(gout["finance"][k] == v for k, v in out["finance"].items())
    print("corrected 113; 143 todo; protected 380; uncovered=0; grant verified")
    revoke = authorize("rollback", m.batch, plan["plan"], users)
    grants.blocked(lambda: batch.run(engine, "rollback", m, revoke), "correction-requires-0139")
    if branch == "undo":
        undo = authorize("rollback", grants.BATCH, approved["plan"], users)
        assert grants.run(engine, "rollback", gm, grants.BATCH, undo)["verified"]
        migrate("downgrade", BASE)
        back = batch.run(engine, "rollback", m, revoke)
        assert back["verified"] and back["finance"]["uncovered"] == 124
        assert not batch.run(engine, "rollback", m, revoke)["changed"]
        assert not apply()["changed"]
        with Session(engine) as s:
            tail = ledger(s, m)
            assert (
                tail["invariant"] == before["invariant"]
                and tail["events"] == before["events"] + 226
            )
            assert all(s.get(State, k).review_note == "旧意见" for k in m.targets)
            assert not s.scalar(
                text("select count(*) from app_role_data_scopes where scope_type='cash_account'")
            )
            assert (
                s.scalar(
                    text(
                        "select count(*) from iam_audit_events where "
                        "target_type='journal511_correction'"
                    )
                )
                == 2
            )
        print(
            "full rollback PASS; 113 original conclusions restored by compensation, 226 new events"
        )
    else:
        rereview(engine, m)
        undo = authorize("rollback", grants.BATCH, approved["plan"], users)
        assert grants.run(engine, "rollback", gm, grants.BATCH, undo)["verified"]
        migrate("downgrade", BASE)
        grants.blocked(lambda: batch.run(engine, "rollback", m, revoke), "post-image-conflict")
        print("legitimate later reviews protected PASS")


def rereview(engine, m):
    def act(k, uid, kind, reason=None, version=None):
        with Session(engine) as s:
            svc = CashflowService(s, get_settings())
            svc.access = JournalAccess(Principal(uid, frozenset({"*"})), frozenset({"*"}))
            svc.access.check_event(kind)
            st = s.get(State, k)
            dto = CashflowLineEventRequest(
                kind=kind,
                payload={},
                reason=reason,
                expected_version=st.version if version is None else version,
                idempotency_key=f"flow-{k}-{kind}-{st.version}",
            )
            return svc.post_event(k, dto, actor=uid, request_id="recheck")

    def denied(*args):
        try:
            act(*args)
        except ApiError as e:
            assert e.status_code == 403
        else:
            raise AssertionError("expected denial")

    k = m.targets[1]
    denied(k, "9000", "review1_pass")
    denied(k, "9000", "review1_reject", "拒绝")
    denied(k, "9001", CORRECT)
    denied(k, "9001", REVERT)
    try:
        act(k, "9001", "review1_pass", None, 0)
    except j.EventRejectedError:
        pass
    else:
        raise AssertionError("stale version")
    assert act(k, "9001", "review1_reject", "资料待核对").stage == "rej1"
    assert act(k, "9001", "review1_pass").stage == "ok1"
    denied(k, "9001", "review2_pass")
    denied(k, "9000", "review2_pass")
    assert act(k, "9002", "review2_reject", "重新复核").stage == "rej2"
    for uid in m.targets:
        assert act(uid, "9001", "review1_pass").stage == "ok1"
        assert act(uid, "9002", "review2_pass").stage == "ok2"
    status = batch.run(engine, "verify", m)
    assert status["progress"] == {"ok2": 113} and not status["exact"]
    with Session(engine) as s:
        assert ledger(s, m)["locked_months"] == 25
        assert (
            s.scalar(text("select count(*) from manual_finance_cash_line_state where stage='ok2'"))
            == 493
        )
    print("113 independent re-reviews PASS; previous month locked, 493 total final")


def grants_without_correction(engine):
    from app.modules.iam.service import resolve_principal_from_token

    m = roster(engine)
    users = tokens(engine)
    root = resolve_principal_from_token(users[0])
    assert root and root.is_super_admin and root.user_id == "9000"
    manifest = grants.manifest(engine)

    def facts():
        with Session(engine) as s:
            s.execute(text("SET LOCAL TIME ZONE 'UTC'"))
            assert not s.scalar(
                text(
                    "select count(*) from iam_audit_events "
                    "where target_type='journal511_correction'"
                )
            )
            return ledger(s, m)

    original = facts()
    forecast = grants.run(engine, "plan", manifest, grants.BATCH)
    assert forecast["ordinary_review_conflicts"] == 124 and not forecast["historical_writes"]
    manifest = manifest.model_copy(update={"forecast": forecast["forecast"]})
    migrate("upgrade", HEAD)
    plan = grants.run(engine, "plan", manifest, grants.BATCH)
    assert plan["finance"]["stages"] == {"ok2": 380, "ok1": 113, "todo": 30}
    assert len(plan["finance"]["unverified_imports"]) == 11
    for mode in ("apply", "rollback"):
        auth = authorize(mode, grants.BATCH, plan["plan"], users)
        result = grants.run(engine, mode, manifest, grants.BATCH, auth)
        assert result["verified"] and facts() == original
        assert grants.run(engine, "verify", manifest, grants.BATCH)["finance_matches"]
        print(mode, "PASS 523 unchanged, no corrections or handler assignments")

    # Separate, intentional user actions in this disposable database after rollback.
    def act(k, principal, kind, version):
        with Session(engine) as s:
            svc = CashflowService(s, get_settings())
            svc.access = JournalAccess(principal, frozenset({"*"}))
            svc.access.check_event(kind)
            dto = CashflowLineEventRequest(
                kind=kind,
                payload={},
                expected_version=version,
                idempotency_key=f"root-{k}-{kind}-{version}",
            )
            return svc.post_event(k, dto, actor=principal.user_id, request_id="explicit-review")

    key = m.targets[1]
    with Session(engine) as s:
        version = s.get(State, key).version
    try:
        act(
            key,
            Principal("9001", frozenset({"action:finance:cash-flow:journal-review2"})),
            "review2_pass",
            version,
        )
    except ApiError as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("ordinary reviewer accepted self-review")
    try:
        act(key, root, "review2_pass", version - 1)
    except j.EventRejectedError:
        pass
    else:
        raise AssertionError("stale version accepted")
    assert act(key, root, "review2_pass", version).stage == "ok2"
    print("PASS super admin explicit final review, ordinary conflict denied")


def main():
    url = get_database_url()
    if (
        not __debug__
        or get_settings().app_env.value != "test"
        or url.host != "db"
        or url.database != grants.NAME
    ):
        raise RuntimeError("isolated Compose only")
    engine = create_engine(url, hide_parameters=True)
    mode = sys.argv[1]
    if mode in {"undo", "review", "ui", "grants-only"}:
        migrate("upgrade", BASE)
        seed(engine)
    if mode == "grants-only":
        grants_without_correction(engine)
        return
    if mode == "ui":
        m = roster(engine)
        users = tokens(engine)
        p = batch.run(engine, "plan", m)
        assert batch.run(engine, "apply", m, authorize("apply", m.batch, p["plan"], users))[
            "verified"
        ]
        return
    assert mode in {"undo", "review", "retry", "retry-review"}
    scenario(engine, {"retry": "undo", "retry-review": "review"}.get(mode, mode))


if __name__ == "__main__":
    main()
