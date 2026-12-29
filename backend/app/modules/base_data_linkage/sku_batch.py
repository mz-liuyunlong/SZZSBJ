"""Batch only unrestricted SKU-day work. Never change persistent work keys."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage import scoped
from app.modules.base_data_linkage.history import scope_ranges

MAX_GROUP = 20
SKU_KINDS = ("sku_detail", "sku_profile", "sku_identity")


class AccountBusy(Exception):
    """Contention is not a failed business attempt."""


def lock_timeout(exc):
    return getattr(exc.orig, "sqlstate", None) == "55P03"


def acquire(session, account):
    # Same transaction fence as lock_operating_mart. Yield to a normal sync
    # instead of sitting on the integration worker waiting for the writer.
    if not session.scalar(
        sa.text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"data-pages-sem-mart:{account}"},
    ):
        raise AccountBusy
    session.execute(sa.text("SET LOCAL lock_timeout = '500ms'"))


def defer(session, claim):
    table, row, now = q._locked_claim(session, claim)
    session.execute(
        table.update()
        .where(table.c.id == claim.row_id)
        .values(
            **q._released("queued", now, attempts=row["attempts"] - 1, delay=timedelta(seconds=15))
        )
    )


def _targets(intent):
    scope_ranges(
        dict(old_scope=intent["old_scope"], new_scope=intent["new_scope"], source_kind="sku_detail")
    )
    names, ids = set(), set()
    for raw in (intent["old_scope"], intent["new_scope"]):
        if raw is None:
            continue
        if any(
            raw[key]
            for key in ("store_ids", "item_ids", "account_wide", "date_from", "date_to_exclusive")
        ):
            return None
        if not raw["sku_aliases"]:
            return None
        names.update(raw["sku_aliases"])
        ids.update(raw["identity_ids"])
    return (names, ids) if ids or names else None


def replay_group(session, claim, work):
    """Companions stay row-locked until primary finish, task fence and atomic commit.

    A failed group rolls back its companions and retries the primary alone.
    Previously failed, restricted and non-SKU tasks always take the single path.
    """
    if work["target_kind"] != "operating_day" or not q.release_policy.allow_operating():
        return None
    account = claim.source_account_ref
    t = q.change_intents
    intent = (
        session.execute(
            sa.select(t).where(
                t.c.source_account_ref == account,
                t.c.id == work["last_intent_id"],
                t.c.source_kind == "sku_detail",
            )
        )
        .mappings()
        .one_or_none()
    )
    if intent is None:
        return None
    acquire(session, account)
    try:
        with session.begin_nested():
            return _run_group(session, claim, work, intent)
    except sa.exc.OperationalError as exc:
        # The savepoint has rolled back. A peer may be the only locked row.
        if not lock_timeout(exc):
            raise
        return None
    except (ValueError, ArithmeticError, sa.exc.IntegrityError, sa.exc.DataError):
        # Retry the primary alone. Peers keep their individual retry budgets.
        return None


def _run_group(session, claim, work, intent):
    account = claim.source_account_ref
    t, w = q.change_intents, q.recalc_work
    first = _targets(intent)
    if first is None or claim.attempt != 1 or MAX_GROUP == 1:
        return None
    day = date.fromisoformat(work["scope_key"][:10])
    if (
        work["scope_key"] != f"{day}:{intent['id']}"
        or day > datetime.now(ZoneInfo("America/Los_Angeles")).date()
    ):
        raise ValueError(scoped.ERR)
    names, ids = first
    now = q._now(session)
    peers = session.execute(
        sa.select(w.c.id.label("wid"), w.c.generation.label("gen"), t.c.old_scope, t.c.new_scope)
        .join(t, t.c.id == w.c.last_intent_id)
        .where(
            w.c.source_account_ref == account,
            t.c.source_account_ref == account,
            t.c.source_kind == "sku_detail",
            w.c.target_kind == "operating_day",
            w.c.status == "queued",
            w.c.attempts == 0,
            w.c.not_before <= now,
            w.c.scope_key.like(f"{day}:%"),
            w.c.scope_key == sa.literal(f"{day}:") + sa.cast(t.c.id, sa.Text),
        )
        .order_by(w.c.not_before, w.c.id)
        .limit(MAX_GROUP - 1)
        .with_for_update(of=w, skip_locked=True)
    ).mappings()
    group = []
    for peer in peers:
        part = _targets(peer)
        if part is not None:
            names.update(part[0])
            ids.update(part[1])
            group.append(q.Claim("work", peer["wid"], account, peer["gen"], claim.token, 1))
    if not group:
        return None
    selection = q.ImpactScope(sku_aliases=tuple(names), identity_ids=tuple(ids)).payload()
    scoped.replay(session, dict(intent, old_scope=None, new_scope=selection), day)
    finished = session.execute(
        w.update()
        .where(
            w.c.source_account_ref == account,
            w.c.status == "queued",
            w.c.id.in_([item.row_id for item in group]),
        )
        .values(**q._released("done", q._now(session), attempts=1))
        .returning(w.c.id, w.c.generation)
    )
    if {tuple(row) for row in finished} != {(x.row_id, x.generation) for x in group}:
        raise q.LinkageLeaseLostError("BASE_LINKAGE_LEASE_LOST")
    return group


def has_blockers(session, account):
    """A pending WFS, retry or non-SKU job still uses the existing pending status."""
    t, w = q.change_intents, q.recalc_work
    for table in (t, w):
        stmt = sa.select(table.c.id).where(
            table.c.source_account_ref == account,
            table.c.status == "queued",
            q.released_row(t, account),
            sa.or_(table.c.attempts > 0, t.c.source_kind.not_in(SKU_KINDS)),
        )
        if table is w:
            stmt = stmt.select_from(w.join(t, t.c.id == w.c.last_intent_id)).where(
                t.c.source_account_ref == account
            )
        if session.scalar(stmt.limit(1)) is not None:
            return True
    return False
