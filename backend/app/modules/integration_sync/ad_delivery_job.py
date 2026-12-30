"""Task-center reader. Each complete account/date has its own fenced commit."""

import time
from datetime import date, timedelta

import httpx
from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy import text

from app.core.config import get_settings
from app.integrations.lingxing.query_sign import build_query_auth_params
from app.integrations.lingxing.token_manager import get_shared_lingxing_token_manager

from .ad_campaign_data import SOURCE, InvalidReport, transient
from .ad_campaign_job import allowed, campaign_client
from .ad_delivery_checkpoint import Turn, YieldTurn, frozen, release
from .ad_delivery_contract import ACCOUNT, LA, SPECS, Batch, body_for
from .ad_delivery_history import replay_auto
from .ad_delivery_store import publish
from .models import utc_now
from .repository import IntegrationSyncRepository


def plan(db, spec, run, today=None):
    today = today or utc_now().astimezone(LA).date()
    if spec.dimension == ACCOUNT:
        return [(None, today)]
    accounts = db.scalars(
        text("""
        SELECT advertiser_id FROM dim_walmart_advertisers
        WHERE source_account_ref='primary' ORDER BY advertiser_id
    """)
    ).all()
    if not accounts or any(not a.isascii() or not a.isdecimal() or int(a) <= 0 for a in accounts):
        raise InvalidReport("invalid directory")
    if run.window_start:
        first, last = (v.astimezone(LA).date() for v in (run.window_start, run.window_end))
        return [
            (a, first + timedelta(days=i)) for i in range((last - first).days + 1) for a in accounts
        ]
    # Always refresh D-2. Repair missing slices and late attribution in bounded passes.
    coverage = {
        (a, d): ts.astimezone(LA).date()
        for a, d, ts in db.execute(
            text("""
        SELECT advertiser_id,business_date_la,observed_at FROM gov_ads_delivery_coverage
        WHERE source_account_ref='primary' AND provider='lingxing' AND ad_type='SP'
        AND dimension=:kind AND attribution_days=14 AND status='published'
    """),
            dict(kind=spec.dimension),
        )
    }
    # A validated no-change audit is also a completed attribution checkpoint.
    for details, ts in db.execute(
        text("""
        SELECT e.safe_details,e.occurred_at FROM gov_integration_sync_run_events e
        JOIN gov_integration_sync_runs r ON r.id=e.run_id
        WHERE r.provider='lingxing' AND r.source_account_ref='primary' AND r.interface_key=:key
          AND e.message_code='ADS_DELIVERY_UNCHANGED'
    """),
        dict(key=run.interface_key),
    ):
        scope = (details["advertiser_id"], date.fromisoformat(details["date"]))
        if scope in coverage:
            coverage[scope] = max(coverage[scope], ts.astimezone(LA).date())
    # Source publication predates the first delivery slice. Remember failed plans
    # too, even if the account was subsequently removed and re-registered.
    anchors = dict(
        db.execute(
            text("""
      SELECT advertiser_id,min(business_date_la) FROM gov_walmart_ad_daily_coverage
      WHERE source_account_ref='primary' AND ad_type='sp' AND published_at IS NOT NULL
      GROUP BY advertiser_id
    """)
        ).all()
    )
    for aid, first in db.execute(
        text("""
      SELECT pair->>0,min((pair->>1)::date) FROM gov_integration_sync_run_events e
      JOIN gov_integration_sync_runs r ON r.id=e.run_id
      CROSS JOIN LATERAL jsonb_array_elements(e.safe_details->'slices') pair
      WHERE r.provider='lingxing' AND r.source_account_ref='primary' AND r.interface_key=:key
      AND e.message_code='ADS_DELIVERY_PLAN' GROUP BY 1
    """),
        dict(key=run.interface_key),
    ):
        anchors[aid] = min(first, anchors.get(aid, first))
    failures = {
        (v["advertiser_id"], date.fromisoformat(v["date"])): ts
        for v, ts in db.execute(
            text("""
          SELECT e.safe_details,e.occurred_at FROM gov_integration_sync_run_events e
          JOIN gov_integration_sync_runs r ON r.id=e.run_id
          WHERE r.provider='lingxing' AND r.source_account_ref='primary'
            AND r.interface_key=:key AND e.message_code='ADS_DELIVERY_SLICE_FAILED'
            AND e.to_status='running' AND e.safe_details ? 'advertiser_id'
            AND e.safe_details ? 'date'
          ORDER BY e.occurred_at
        """),
            dict(key=run.interface_key),
        )
    }
    jobs = []
    for aid in accounts:
        recent = today - timedelta(days=2)
        jobs.append((aid, recent))
        if run.trigger_type == "manual":
            continue
        start = min(
            [recent - timedelta(days=19), anchors.get(aid, recent)]
            + [d for a, d in coverage if a == aid]
        )
        due = []
        late = []
        for age in range(3, (today - start).days + 1):
            d = today - timedelta(days=age)
            last = coverage.get((aid, d))
            checkpoint = max(x for x in (3, 7, 14, 16, 21) if x <= age)
            if last is None:
                due.append(d)
            elif last < d + timedelta(days=checkpoint):
                if age <= 21:
                    jobs.append((aid, d))
                else:
                    late.append(d)

        # Keep final attribution debt separate from missing days. Failed dates
        # cannot monopolize all slots, and no overdue revision ages out.
        def priority(d, account=aid):
            failure = failures.get((account, d))
            return (failure is not None, failure, d)

        jobs.extend((aid, d) for d in sorted(late, key=priority)[:2])
        if due:
            jobs.append((aid, due[0]))
        if len(due) > 1:
            jobs.append((aid, min(due[1:], key=priority)))
    return sorted(jobs, key=lambda x: x[1], reverse=True)


def fetch(client, manager, s, spec, body, attempts, heartbeat):
    for n in range(min(4, attempts)):
        time.sleep(1 if n == 0 else 5 * 2**n)
        heartbeat()
        q = build_query_auth_params(
            body, access_token=manager.get_access_token(), app_id=s.lingxing_app_id
        )
        try:
            r = client.post(spec.path, params=q, json=body)
        except httpx.TransportError:
            continue
        if r.status_code in (429, 500, 502, 503, 504):
            continue
        if not r.is_success or len(r.content) > s.lingxing_max_response_bytes:
            raise InvalidReport("HTTP or size")
        data = r.json()
        if str(data.get("code")) in {"429", "3001008", "2001003"}:
            continue
        return data
    raise InvalidReport("retry limit")


def collect(spec, aid, day, cfg, read):
    size = min(cfg.page_size or 200, 100 if spec.dimension == ACCOUNT else 200)
    batch = Batch(spec, aid, day, utc_now())
    for page in range(1, min(cfg.max_pages or 1000, 2000) + 1):
        body = body_for(spec, aid, day, page, size)
        batch.append(body, read(body))
        if batch.complete:
            return batch
    raise InvalidReport("page limit")


def execute_delivery(service, run):
    db = service.session
    s = get_settings()
    repo = IntegrationSyncRepository(db)
    key = run.interface_key
    spec = SPECS[key]
    cfg = repo.get_config_by_scope(run.interface_id, SOURCE)
    policy = repo.get_retention_policy(spec.policy)
    if (
        not allowed(s)
        or not cfg
        or not cfg.is_enabled
        or cfg.id != run.config_id
        or (run.trigger_type == "schedule" and not cfg.schedule_enabled)
        or not policy
        or policy.id != cfg.retention_policy_id
        or policy.provider != "lingxing"
        or policy.interface_key != key
    ):
        service._fail(run, "ADS_DELIVERY_DISABLED")
        return
    run_id = run.id
    try:
        jobs, observe, failed, written, seen = frozen(
            service, run, spec, plan, utc_now().astimezone(LA).date()
        )
    except InvalidReport:
        service._fail(run, "ADS_DELIVERY_PLAN_MISSING")
        return
    turn = Turn(service, run)
    if spec.dimension == "adGroups" and not run.window_start:
        try:
            while replay_auto(service, run.id):
                if time.monotonic() >= turn.deadline:
                    release(service, run)
                    return True
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            # Keep the failed receipt outstanding. A bad page must not block
            # the independent group report or allow later bids to pass it.
            db.rollback()
            service._renew_live_lease(run_id, commit=False)
            service._event(
                run_id,
                "running",
                "running",
                "ADS_AUTO_DEFERRED",
                dict(error_type=type(exc).__name__),
            )
            db.commit()
            failed += 1
    attempts = cfg.max_attempts
    manager = get_shared_lingxing_token_manager(s)

    def heartbeat():
        if time.monotonic() >= turn.deadline:
            raise YieldTurn
        service._renew_live_lease(run_id, commit=True)

    def read(body):
        return fetch(client, manager, s, spec, body, attempts, heartbeat)

    with campaign_client(s) as client:
        for aid, day in jobs:
            info = dict(advertiser_id=aid, date=str(day), dimension=spec.dimension)
            try:
                batch, ids = turn.collect(spec, aid, day, cfg, read)
                seen += len(batch.rows)
                for attempt in range(3):
                    try:
                        stored = publish(
                            db,
                            key,
                            batch,
                            historical=str(day) != observe,
                            page_ids=ids,
                            run_id=run_id,
                        )
                        service._renew_live_lease(run_id, commit=False)
                        service._event(
                            run_id,
                            "running",
                            "running",
                            "ADS_DELIVERY_STORED" if stored else "ADS_DELIVERY_UNCHANGED",
                            dict(info, rows=len(batch.rows), pages=len(batch.pages)),
                        )
                        db.commit()

                        if stored:
                            written += len(batch.rows)
                        break
                    except Exception as exc:
                        db.rollback()
                        if attempt == 2 or not transient(exc):
                            raise
                        time.sleep(2**attempt)
                        heartbeat()
            except YieldTurn:
                release(service, run)
                return True
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                db.rollback()
                service._renew_live_lease(run_id, commit=False)
                service._event(
                    run_id,
                    "running",
                    "running",
                    "ADS_DELIVERY_SLICE_FAILED",
                    dict(info, error_type=type(exc).__name__),
                )
                db.commit()
                failed += 1
                if isinstance(exc, InvalidReport) and str(exc) == "retry limit":
                    break
    service._renew_live_lease(run_id, commit=False)
    run.records_seen = seen
    run.records_written = written
    run.work_items_total = turn.ordinal + failed
    run.work_items_succeeded = turn.ordinal
    run.work_items_failed = failed
    if failed:
        service._fail(run, "ADS_DELIVERY_INCOMPLETE")
        return
    run.status = "succeeded"
    run.finished_at = utc_now()
    service._event(
        run_id,
        "running",
        "succeeded",
        "ADS_DELIVERY_COMPLETE",
        dict(pages=turn.ordinal, rows=written),
    )
    db.commit()
