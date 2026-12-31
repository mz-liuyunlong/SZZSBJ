"""Bounded finance replay through the existing V2 queue. Never publish WFS facts."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.modules.settlement_profit.models import SettlementReconcileStorePeriod as Rec
from app.modules.settlement_profit.order_review.calc import load_settings, month_is_closed
from app.modules.settlement_profit.order_review.rules import bill_month_of
from app.modules.settlement_profit.store_month.display_sources import dates_for
from app.modules.settlement_profit.store_month.sources import SOURCE_REF
from app.modules.walmart_bills.models import WalmartBillPeriod as Period
from app.modules.warehouse_wfs.store_discovery import discover_walmart_stores
from app.modules.wfs_fees.report_sync.backfill import store_grants

from .models import IntegrationSyncRun as Run
from .models import IntegrationSyncRunEvent as Event
from .models import utc_now

PREFIX = "offsite-v1:"


def scope(session: Session, run: Run) -> dict:
    value = session.scalar(
        select(Event.safe_details).where(Event.run_id == run.id, Event.sequence_no == 1)
    )
    if not value or not value.get("offsite_store"):
        raise ApiError(code="OFFSITE_SCOPE_REQUIRED", status_code=409)
    return value


def plan(
    session: Session,
    account: str,
    actor: str,
    code: str,
    start: datetime,
    end: datetime,
    revisit: bool,
) -> dict:
    if account != SOURCE_REF or not code.strip():
        raise ApiError(code="OFFSITE_SCOPE_REQUIRED", status_code=422)
    grants = store_grants(session, actor, account, "action:data-center:task-center:execute")
    stores = [
        x
        for x in discover_walmart_stores(session, source_account_ref=account)
        if (x.store_id in grants or "*" in grants)
        and code.strip().upper() in {x.store_id, x.store_name.split("-", 1)[0].strip().upper()}
    ]
    if len(stores) != 1:
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    store = stores[0].store_id
    first, last = start.astimezone(UTC).date(), end.astimezone(UTC).date()
    if not 0 <= (last - first).days < 62 or last > utc_now().date():
        raise ApiError(code="OFFSITE_WINDOW_INVALID", status_code=422)
    reports = dict(
        session.execute(
            select(Period.report_key, Period.report_date).where(
                Period.store_id == store,
                Period.source_account_ref == account,
                Period.line_count > 0,
                Period.report_date >= first - timedelta(days=31),
                Period.report_date <= last + timedelta(days=62),
            )
        ).all()
    )
    dates = dates_for(session, store, list(reports))
    selected = [dates.get(first + timedelta(days=n), set()) for n in range((last - first).days + 1)]
    keys = set().union(*selected)
    if (
        any(len(v) != 1 for v in selected)
        or not keys <= reports.keys()
        or any(v & keys and not first <= d <= last for d, v in dates.items())
    ):
        raise ApiError(code="OFFSITE_FULL_PERIOD_REQUIRED", status_code=422)
    months = set()
    for key in keys:
        day = reports[key]
        month = day.replace(day=1)
        candidates = {month, (month - timedelta(days=1)).replace(day=1)}
        owners = [
            m
            for m in candidates
            if bill_month_of(day, load_settings(session, bill_month=m).bill_month_cutoff_day) == m
        ]
        if len(owners) != 1:
            raise ApiError(code="OFFSITE_SCOPE_CHANGED", status_code=409)
        months.add(owners[0])
    if any(
        month_is_closed(session, store_id=store, bill_month=month) for month in months
    ) or session.scalar(
        select(Rec.period_key)
        .where(Rec.store_id == store, Rec.bill_month.in_(months), Rec.frozen_at.is_not(None))
        .limit(1)
    ):
        raise ApiError(code="OFFSITE_MONTH_LOCKED", status_code=409)
    return {
        "offsite_store": store,
        "periods": sorted(keys),
        "months": sorted(d.isoformat() for d in months),
        "revisit": revisit,
    }


def recheck(session: Session, run: Run, actor: str) -> dict:
    saved = scope(session, run)
    if (
        run.window_start is None
        or run.window_end is None
        or saved
        != plan(
            session,
            run.source_account_ref,
            actor,
            saved["offsite_store"],
            run.window_start,
            run.window_end,
            saved["revisit"],
        )
    ):
        raise ApiError(code="OFFSITE_SCOPE_CHANGED", status_code=409)
    return saved


def bind(
    run: Run, saved: dict, session: Session, actor: str, start: datetime, end: datetime
) -> None:
    if run.id is not None and (
        run.requested_by != actor
        or run.window_start != start
        or run.window_end != end
        or scope(session, run) != saved
    ):
        raise ApiError(code="IDEMPOTENCY_CONFLICT", status_code=409)


def key(config, actor, value):
    return PREFIX + str(uuid5(NAMESPACE_URL, f"{config}/{actor}/{value}"))


def publish(session: Session, run: Run, rows: list[dict], repo) -> None:
    from app.modules.settlement_profit.store_month import platform_sources, recalc_queue

    saved = recheck(session, run, run.requested_by or "")
    store = saved["offsite_store"]
    days = set(dates_for(session, store, saved["periods"]))
    current = {}
    for row in rows:
        value = Decimal(str(row["profitItems"]["customPromotionFee"]))
        day = date.fromisoformat(row["settlementTime"][:10])
        if (
            str(row["storeId"]) != store
            or str(row["platformCode"]) != "10008"
            or row["currency"] != "USD"
            or day not in days
            or not value.is_finite()
        ):
            raise ValueError("OFFSITE_INVALID_ROW")
        if value:
            current[str(row["uniqueId"])] = (
                day,
                (row.get("platformOrderNo") or "").strip(),
                (row.get("msku") or "").strip(),
                row.get("localSku"),
                value,
            )
    before, missing = platform_sources.promotions(session, store, days)
    old = {uid: (d, o, m, s, v) for d, o, m, s, v, uid in before}
    changed = sum(old.get(k) != current.get(k) for k in old.keys() | current.keys())
    recorded = dict(
        session.execute(
            select(Rec.period_key, Rec.detail).where(
                Rec.store_id == store, Rec.period_key.in_(saved["periods"])
            )
        ).all()
    )
    stale = any(
        not (recorded.get(k) or {}).get("offsite_v1") or (recorded[k]["offsite_v1"].get("issues"))
        for k in saved["periods"]
    )
    sources = {
        r[1]: (r[3], r[4], r[5], Decimal(r[2]))
        for k in saved["periods"]
        for r in (((recorded.get(k) or {}).get("offsite_v1") or {}).get("sources", []))
    }
    target = {
        uid: (d.isoformat(), order, msku, value)
        for uid, (d, order, msku, _, value) in current.items()
    }
    if changed or missing or stale or sources != target:
        recalc_queue.enqueue(
            session,
            pairs=[(store, date.fromisoformat(m)) for m in saved["months"]],
            reason="offsite_v1",
        )
    run.status = "succeeded"
    run.finished_at = utc_now()
    run.records_seen = len(rows)
    repo.add_event(
        Event(
            run_id=run.id,
            sequence_no=repo.next_event_sequence(run.id),
            event_type="offsite_verified",
            message_code="OFFSITE_VERIFIED",
            safe_details={
                "offsite_store": store,
                "count": len(rows),
                "changed": changed,
                "delta_usd": None
                if missing
                else str(
                    sum((x[-1] for x in current.values()), Decimal(0))
                    - sum((x[-1] for x in old.values()), Decimal(0))
                ),
                "amount_usd": str(sum((x[-1] for x in current.values()), Decimal(0))),
                "prior_incomplete": bool(missing),
            },
            occurred_at=run.finished_at,
            actor_ref="worker",
        )
    )
    session.commit()


def queue_revisit(session: Session, repo, scheduled: Run, now: datetime):
    """One due window per existing schedule tick. Last explicit successful choice wins."""
    history = session.execute(
        select(Run, Event.safe_details)
        .join(Event, Event.run_id == Run.id)
        .where(
            Run.config_id == scheduled.config_id,
            Run.idempotency_key.startswith(PREFIX),
            Event.sequence_no == 1,
            Event.safe_details["offsite_store"].astext.is_not(None),
        )
        .order_by(Run.queued_at.desc())
    )
    latest = {}
    active = set()
    for run, saved in history:
        identity = (saved["offsite_store"], run.window_start, run.window_end)
        if run.status in ("queued", "running"):
            active.add(identity)
        if run.status == "succeeded":
            latest.setdefault(identity, (run, saved))
    for identity, (prior, saved) in reversed(latest.items()):
        if (
            identity in active
            or not saved["revisit"]
            or not prior.finished_at
            or now - prior.finished_at < timedelta(days=1)
        ):
            continue
        actor = prior.requested_by or ""
        try:
            recheck(session, prior, actor)
        except ApiError:
            continue
        token = key(scheduled.config_id, actor, f"recheck/{identity}/{now.date()}")
        if repo.find_run_by_idempotency(token):
            continue
        run = Run(
            config_id=scheduled.config_id,
            interface_id=scheduled.interface_id,
            provider="lingxing",
            interface_key="wfsProfitOrder",
            source_account_ref=scheduled.source_account_ref,
            trigger_type="schedule",
            status="queued",
            requested_by=actor,
            idempotency_key=token,
            reason="未关账推广费回溯",
            window_start=prior.window_start,
            window_end=prior.window_end,
            queued_at=now,
        )
        repo.add_run(run)
        repo.add_event(
            Event(
                run_id=run.id,
                sequence_no=1,
                event_type="state_transition",
                to_status="queued",
                message_code="SYNC_RUN_QUEUED",
                safe_details=saved,
                occurred_at=now,
                actor_ref="scheduler",
            )
        )
        return run.id
    return None
