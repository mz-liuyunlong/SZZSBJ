"""Resume only the same fenced run. Raw pages are not published facts."""

import time
from datetime import date, timedelta
from types import SimpleNamespace

from sqlalchemy import text

from .ad_campaign_data import InvalidReport
from .ad_delivery_contract import ACCOUNT, Batch, body_for
from .ad_delivery_store import raw_pages, trace
from .models import utc_now

PAGE_BUDGET = 40
TIME_BUDGET = 60


class YieldTurn(Exception):
    pass


def release(service, run):
    service._renew_live_lease(run.id, commit=False)
    lock = service.repository.get_lock_for_run_for_update(run.id)
    run.status = "queued"
    run.queued_at = utc_now()
    service._event(run.id, "running", "queued", "ADS_DELIVERY_YIELD")
    service.repository.delete_lock(lock)
    service.session.commit()


def frozen(service, run, spec, planner, today):
    db = service.session

    def events(rid):
        return db.execute(
            text("""
          SELECT e.message_code,e.safe_details FROM gov_integration_sync_run_events e
          JOIN gov_integration_sync_runs r ON r.id=e.run_id
          WHERE e.run_id=:rid AND r.source_account_ref='primary' AND r.provider='lingxing'
          AND r.interface_key=:key AND r.config_id=:config AND e.to_status='running'
          AND e.message_code IN
          ('ADS_DELIVERY_PLAN','ADS_DELIVERY_STORED','ADS_DELIVERY_UNCHANGED',
           'ADS_DELIVERY_SLICE_FAILED') ORDER BY e.sequence_no
        """),
            dict(rid=rid, key=run.interface_key, config=run.config_id),
        ).all()

    history = events(run.id)
    resume = bool(history)
    if not resume and run.retry_of_run_id:
        history = events(run.retry_of_run_id)
        if not history:
            raise InvalidReport("missing plan")
    failed = written = seen = 0
    if history:
        if history[0][0] != "ADS_DELIVERY_PLAN":
            raise InvalidReport("missing plan")
        original = history[0][1]
        observe = original.get("observe")
        completed = set()
        for code, v in history[1:]:
            if code == "ADS_DELIVERY_SLICE_FAILED":
                if not resume:
                    continue
                failed += 1
            elif resume:
                seen += v["rows"]
                if code == "ADS_DELIVERY_STORED":
                    written += v["rows"]
            completed.add((v["advertiser_id"], v["date"]))
        jobs = [
            (a, date.fromisoformat(d)) for a, d in original["slices"] if (a, d) not in completed
        ]
    else:
        jobs = planner(db, spec, run, today)
        observe = None if run.window_start else str(today - timedelta(days=2))
    if not resume:
        service._renew_live_lease(run.id, commit=False)
        service._event(
            run.id,
            "running",
            "running",
            "ADS_DELIVERY_PLAN",
            dict(slices=[[a, str(d)] for a, d in jobs], observe=observe),
        )
        db.commit()
    return jobs, observe, failed, written, seen


class Turn:
    def __init__(self, service, run):
        self.service = service
        self.db = service.session
        self.rid = run.id
        self.key = run.interface_key
        self.deadline = time.monotonic() + TIME_BUDGET
        self.requests = 0
        self.ordinal = self.db.scalar(
            text("""
          SELECT coalesce(max(ordinal),0) FROM gov_integration_sync_run_work_items
          WHERE run_id=:rid
        """),
            dict(rid=self.rid),
        )

    def collect(self, spec, aid, day, cfg, read):
        db = self.db
        size = min(cfg.page_size or 200, 100 if spec.dimension == ACCOUNT else 200)
        batch = Batch(spec, aid, day, utc_now())
        ids = []
        for blob, ts, payload in db.execute(
            text("""
            SELECT b.id,w.started_at,b.payload_json FROM gov_integration_sync_run_work_items w
            JOIN ods_api_raw_request_refs x ON x.work_item_id=w.id AND x.run_id=w.run_id
            JOIN ods_api_raw_blobs b ON b.id=x.raw_blob_id
            WHERE w.run_id=:rid AND w.scope_key=:scope AND x.is_success
            ORDER BY w.offset_value
        """),
            dict(rid=self.rid, scope=f"{spec.dimension}:{aid}:{day}"),
        ):
            if not ids:
                batch.seen = ts
            if payload["request"] != body_for(spec, aid, day, len(ids) + 1, size):
                raise InvalidReport("checkpoint scope")
            batch.append(payload["request"], payload["response"])
            ids.append(blob)
        while not batch.complete:
            if len(ids) >= min(cfg.max_pages or 1000, 2000):
                raise InvalidReport("page limit")
            if self.requests >= PAGE_BUDGET or time.monotonic() >= self.deadline:
                raise YieldTurn
            body = body_for(spec, aid, day, len(ids) + 1, size)
            self.requests += 1
            response = read(body)
            part = SimpleNamespace(
                spec=spec, aid=aid, day=day, seen=batch.seen, pages=[(body, response, 0)]
            )
            self.service._renew_live_lease(self.rid, commit=False)
            blobs = raw_pages(db, part, self.key)
            try:
                count = batch.append(body, response)
            except Exception:
                self.service._event(
                    self.rid,
                    "running",
                    "running",
                    "ADS_DELIVERY_REJECTED",
                    dict(blob=str(blobs[0])),
                )
                db.commit()
                raise
            part.pages = [(body, response, count)]
            trace(db, part, blobs, self.rid, self.ordinal, start=len(ids))
            db.commit()
            self.ordinal += 1
            ids.extend(blobs)
        return batch, ids
