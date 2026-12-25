"""One transactional correction on 0139; compensation requires exact post-images."""

from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.iam.phase1_batch import authorize, begin
from app.modules.iam.phase1_plan import BASE, digest, require
from app.modules.iam.phase1_snapshot import finance, snapshot
from app.modules.iam.rbac_repository import RbacRepository

from . import journal as j
from .correction_plan import current_lines, inspect_targets, ledger
from .models import FinanceCashLine, FinanceCashLineEvent, FinanceCashLineState
from .month_guard import guard_months
from .review_evidence import (
    AUDIT_TYPE,
    CORRECT,
    REVERT,
    event_digest,
    evidence,
    receipts_for,
    replay,
)


def receipt(s, m):
    records = s.execute(
        text("select target_key,event_type,after_json from iam_audit_events where target_type=:t"),
        {"t": AUDIT_TYPE},
    ).all()
    require(all(key == m.batch for key, _, _ in records), "batch-already-used")
    found = {kind: data for _, kind, data in records}
    require(
        len(records) == len(found)
        and (
            not records
            or set(found)
            in ({"journal511." + CORRECT}, {"journal511." + CORRECT, "journal511." + REVERT})
        ),
        "invalid-audit",
    )
    return found.get("journal511." + REVERT, found.get("journal511." + CORRECT))


def lock_targets(s, m):
    pairs = s.execute(
        select(FinanceCashLine.account_key, FinanceCashLine.business_date).where(
            FinanceCashLine.line_uid.in_(m.targets)
        )
    ).all()
    require(len(pairs) == len(m.targets), "missing-line")
    guard_months(s, pairs)
    for model in (FinanceCashLine, FinanceCashLineState):
        locked = s.scalars(
            select(model.line_uid)
            .where(model.line_uid.in_(m.targets))
            .order_by(model.line_uid)
            .with_for_update()
        ).all()
        require(locked == sorted(m.targets), "missing-state")


def allowed_schema(s):
    require(
        s.execute(text("select version_num from alembic_version")).scalar_one() == BASE,
        "correction-requires-0139",
    )
    require(
        s.scalar(
            text(
                "select indisvalid and indisready from pg_index "
                "where indexrelid=to_regclass('ix_ad_source_obs_blob_scope')"
            )
        ),
        "ads-index",
    )
    pending = s.scalar(
        text(
            "select count(*) from iam_audit_events where "
            "target_type='rbac511_batch' and event_type='rbac511.apply'"
        )
    )
    require(
        not pending
        or s.scalar(
            text(
                "select count(*) from iam_audit_events where "
                "target_type='rbac511_batch' and event_type='rbac511.rollback'"
            )
        )
        == pending,
        "rollback-grants-first",
    )


def change(s, line, st, prior, actor, batch, undo):
    version = st.version
    if undo:
        uploaders, events = evidence(s, line)
        _, active = replay(uploaders, events, receipts_for(s, events))
        last = events[-1]
        require(
            st.stage == j.STAGE_TODO
            and not active
            and last.kind == CORRECT
            and last.request_id == batch
            and version == last.payload["version"] + 1,
            "compensation-conflict",
        )
        old = last.payload
        source = old["prior"]
        payload = {"undo": str(last.id), "version": version, "prior": source}
        values = dict(stage=j.STAGE_OK1, stage_reason=old["reason"], review_note=old["note"])
    else:
        source = str(prior.id)
        payload = {
            "prior": source,
            "version": version,
            "reason": st.stage_reason,
            "note": st.review_note,
        }
        values = dict(stage=j.STAGE_TODO, stage_reason=None, review_note=None)
    now = datetime.now(UTC)
    kind = REVERT if undo else CORRECT
    event = FinanceCashLineEvent(
        line_uid=line.line_uid,
        kind=kind,
        payload=payload,
        actor=actor.user_id,
        request_id=batch,
        created_at=now,
        idempotency_key=f"rc511:{source}:{kind}",
        reason="撤回历史初审纠正" if undo else "原初审人与上传人相同，退回独立初审",
    )
    s.add(event)
    require(
        s.execute(
            text(
                "update manual_finance_cash_line_state set "
                "stage=:stage,stage_reason=:stage_reason,review_note=:review_note, "
                "version=version+1,updated_at=:now "
                "where line_uid=:uid and version=:v and stage=:previous"
            ),
            {**values, "now": now, "uid": line.line_uid, "v": version, "previous": st.stage},
        ).rowcount
        == 1,
        "stale-state",
    )
    s.flush()
    s.refresh(st)
    require(
        st.version == version + 1 and all(getattr(st, k) == v for k, v in values.items()),
        "state-mismatch",
    )
    return event


def result(s, m, record, current, lines):
    require(current["protected"] == record["ledger"]["protected"], "protected-drift")
    exact = current == record["ledger"]
    progress = {}
    for k in m.targets:
        require(k in lines and lines[k][1], "missing-target")
        line, st = lines[k]
        stage = st.stage
        progress[stage] = progress.get(stage, 0) + 1
        uploaders, events = evidence(s, line)
        correction = [e for e in events if e.kind == record["kind"]]
        require(
            len(correction) == 1
            and event_digest(correction[0]) == record["members"].get(str(correction[0].id)),
            "event-proof",
        )
        replay(uploaders, events, receipts_for(s, events))
    return {
        "status": record["kind"],
        "changed": False,
        "exact": exact,
        "progress": progress,
        "protected_count": len(m.protected),
        "plan": record["plan"],
    }


def execute(s, mode, m, approval):
    require(mode in ("plan", "apply", "verify", "rollback"), "unknown-mode")
    m.check()
    write = mode in ("apply", "rollback")
    if write:
        require(
            get_settings().app_env.value == "test" and m.environment == "test",
            "historical-writes-disabled",
        )
        # Fail before contending for any IAM or journal table locks.
        require(s.scalar(text("select pg_try_advisory_xact_lock(511, 75)")), "batch-busy")
    begin(s, write)
    s.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    name, oid = s.execute(
        text("select current_database(),oid from pg_database where datname=current_database()")
    ).one()
    require(name == m.database and m.environment == get_settings().app_env.value, "target-database")
    identity = digest(
        [
            m.model_dump(mode="json", exclude_none=True),
            oid,
            s.get_bind().url.host,
            s.get_bind().url.port,
        ]
    )
    if write:
        allowed_schema(s)
        s.execute(text("LOCK TABLE raw_finance_cashflow_files IN SHARE MODE"))
    lines = current_lines(s)
    before = ledger(s, m)
    previous = receipt(s, m)
    prior = {}
    undo = mode == "rollback"
    if previous:
        require(previous["identity"] == identity, "manifest-changed")
        status = result(s, m, previous, before, lines)
        if not write:
            return status
        plan = previous["plan"]
        actor, reviewer = authorize(s, approval, m.batch, mode, plan)
        require(status["exact"], "post-image-conflict")
        if not undo or previous["kind"] == REVERT:
            return status
        require(
            digest(actor.user_id) not in previous["excluded"]
            and digest(str(reviewer)) not in previous["excluded"],
            "original-reviewer",
        )
    else:
        require(mode in ("plan", "apply"), "no-correction")
        allowed_schema(s)
        require(m.template == "review511-v2", "new-roster-required")
        require(before["protected"] == m.protected_digest, "protected-drift")
        require(len(lines) == 523 and before["locked_months"] == 24, "ledger-drift")
        prior = inspect_targets(s, m, lines)
        iam = snapshot(s)
        from .supplement import attribution

        require(m.supplement is not None, "supplement-required")
        attachment = attribution(s, m.supplement, lines, prior)
        blocked = finance(s, iam)
        projected = finance(s, iam, supplement=attachment)
        require(projected["uncovered"] == len(m.targets), "unresolved-supplement")
        require(
            blocked["locked_lines"] == 346
            and blocked["stages"] == {"todo": 30, "ok1": 113, "ok2": 380},
            "stage-drift",
        )
        require(blocked["uncovered"] == len(m.targets) + 11, "other-uncovered")
        plan = digest([identity, iam, before, blocked, attachment])
        if mode == "plan":
            return {
                "status": "preview",
                "plan": plan,
                "changed": False,
                "protected_count": 380,
                "target_count": len(m.targets),
                "uncovered_before": blocked["uncovered"],
                "supplement_count": 11,
                "supplement_proof": digest(attachment),
                "expected_after": 0,
                "ledger": before,
                "members": [
                    {
                        "ref": digest(k)[:16],
                        "prior": digest(str(e.id)),
                        "version": lines[k][1].version,
                        "month": lines[k][0].business_date.strftime("%Y-%m"),
                    }
                    for k, e in prior.items()
                ],
            }
        actor, reviewer = authorize(s, approval, m.batch, mode, plan)
        require(
            s.scalar(text("select clock_timestamp() < :expiry"), {"expiry": m.expires}), "expired"
        )
        require(
            not {actor.user_id, str(reviewer)} & {e.actor for e in prior.values()},
            "original-reviewer",
        )
    lock_targets(s, m)
    events = [change(s, *lines[k], prior.get(k), actor, m.batch, undo) for k in sorted(m.targets)]
    after = ledger(s, m)
    require(
        after["events"] == before["events"] + len(m.targets)
        and after["invariant"] == before["invariant"]
        and after["protected"] == before["protected"],
        "ledger-drift",
    )
    kind = REVERT if undo else CORRECT
    record = {
        **({"supplement": attachment} if not undo else {}),
        "identity": identity,
        "plan": plan,
        "kind": kind,
        "reviewer": reviewer,
        "release": m.release,
        "ledger": after,
        "excluded": previous["excluded"]
        if undo
        else sorted({digest(e.actor) for e in prior.values()}),
        "members": {str(e.id): event_digest(e) for e in events},
    }
    RbacRepository(s).append_audit_event(
        actor_user_id=int(actor.user_id),
        event_type="journal511." + kind,
        target_type=AUDIT_TYPE,
        target_key=m.batch,
        before=before,
        after=record,
        request_id=m.batch,
        request_ip=None,
        user_agent=None,
    )
    check = result(s, m, record, after, lines)
    require(
        check["progress"] == {j.STAGE_OK1 if undo else j.STAGE_TODO: len(m.targets)},
        "transition-count",
    )
    totals = finance(s, snapshot(s))
    require(
        totals["uncovered"] == (len(m.targets) + (11 if m.supplement else 0) if undo else 0),
        "coverage-mismatch",
    )
    return {**check, "changed": True, "finance": totals}


def run(engine, mode, m, approval=None):
    with Session(engine) as s, s.begin():
        out = execute(s, mode, m, approval)
    if out["changed"]:
        with Session(engine) as s, s.begin():
            post = execute(s, "verify", m, None)
            require(
                post["exact"]
                and post["status"] == out["status"]
                and finance(s, snapshot(s)) == out["finance"],
                "committed-recheck-failed",
            )
            out["verified"] = True
    return out
