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
from .ad_delivery_contract import ACCOUNT, LA, SPECS, Batch, body_for
from .ad_delivery_store import publish
from .models import utc_now
from .repository import IntegrationSyncRepository


def plan(db, spec, run):
    today = utc_now().astimezone(LA).date()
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
          AND e.message_code='ADS_DELIVERY_UNCHANGED' AND e.occurred_at>=now()-interval '35 days'
    """),
        dict(key=run.interface_key),
    ):
        scope = (details["advertiser_id"], date.fromisoformat(details["date"]))
        if scope in coverage:
            coverage[scope] = max(coverage[scope], ts.astimezone(LA).date())
    jobs = []
    for aid in accounts:
        recent = today - timedelta(days=2)
        jobs.append((aid, recent))
        if run.trigger_type == "manual":
            continue
        start = min([recent - timedelta(days=19)] + [d for a, d in coverage if a == aid])
        due = []
        for age in range(3, (today - start).days + 1):
            d = today - timedelta(days=age)
            last = coverage.get((aid, d))
            checkpoint = max(x for x in (3, 7, 14, 16, 21) if x <= age)
            if last is None or (age <= 21 and last < d + timedelta(days=checkpoint)):
                due.append(d)
        # Rotate a second slot so an unavailable date cannot block other gaps.
        if due:
            jobs.append((aid, due[0]))
        if len(due) > 1:
            jobs.append((aid, due[1 + today.toordinal() % (len(due) - 1)]))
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
    if run.retry_of_run_id:
        # Freeze the original date/account list across midnight, partial failures
        # and directory changes. No success can be credited to a different scope.
        prior = db.execute(
            text("""
        SELECT e.message_code,e.safe_details FROM gov_integration_sync_run_events e
        JOIN gov_integration_sync_runs r ON r.id=e.run_id
        WHERE e.run_id=:parent AND r.source_account_ref='primary' AND r.provider='lingxing'
        AND r.interface_key=:key AND r.config_id=:config
        AND e.message_code IN ('ADS_DELIVERY_PLAN','ADS_DELIVERY_STORED','ADS_DELIVERY_UNCHANGED')
        ORDER BY e.sequence_no
        """),
            dict(parent=run.retry_of_run_id, key=key, config=cfg.id),
        ).all()
        if not prior or prior[0][0] != "ADS_DELIVERY_PLAN":
            service._fail(run, "ADS_DELIVERY_PLAN_MISSING")
            return
        completed = {(v["advertiser_id"], v["date"]) for _, v in prior[1:]}
        jobs = [
            (a, date.fromisoformat(d)) for a, d in prior[0][1]["slices"] if (a, d) not in completed
        ]
    else:
        jobs = plan(db, spec, run)
    service._renew_live_lease(run_id, commit=False)
    service._event(
        run_id,
        "running",
        "running",
        "ADS_DELIVERY_PLAN",
        {"slices": [[a, str(d)] for a, d in jobs]},
    )
    db.commit()
    attempts = cfg.max_attempts
    manager = get_shared_lingxing_token_manager(s)

    def heartbeat():
        service._renew_live_lease(run_id, commit=True)

    def read(body):
        return fetch(client, manager, s, spec, body, attempts, heartbeat)

    failed = ordinal = written = seen = 0
    with campaign_client(s) as client:
        for aid, day in jobs:
            info = dict(advertiser_id=aid, date=str(day), dimension=spec.dimension)
            try:
                batch = collect(spec, aid, day, cfg, read)
                seen += len(batch.rows)
                for attempt in range(3):
                    try:
                        stored = publish(
                            db,
                            key,
                            batch,
                            historical=bool(run.window_start)
                            or day != utc_now().astimezone(LA).date() - timedelta(days=2),
                            run_id=run_id,
                            ordinal=ordinal,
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
                        ordinal += len(batch.pages)
                        if stored:
                            written += len(batch.rows)
                        break
                    except Exception as exc:
                        db.rollback()
                        if attempt == 2 or not transient(exc):
                            raise
                        time.sleep(2**attempt)
                        heartbeat()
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
    run.work_items_total = ordinal + failed
    run.work_items_succeeded = ordinal
    run.work_items_failed = failed
    if failed:
        service._fail(run, "ADS_DELIVERY_SLICE_FAILED")
        return
    run.status = "succeeded"
    run.finished_at = utc_now()
    service._event(
        run_id,
        "running",
        "succeeded",
        "ADS_DELIVERY_COMPLETE",
        dict(slices=len(jobs), rows=written),
    )
    db.commit()
