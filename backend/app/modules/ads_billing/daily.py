"""Private ADS device channel. Postgres owns jobs; the streams are disposable delivery."""

import argparse
import hashlib
import logging
import os
import re
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from redis import Redis
from sqlalchemy import select, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.celery_app import celery_app
from app.db.session import get_session_factory
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncLock,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    utc_now,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.scheduler import next_cron_instant

from .publish import digest, finish
from .schemas import ADVERTISERS, HANDLER, KEY, PATH, Receipt, StoreBatch
from .store_import import check, official_store, write_batch
from .task import event

CRON = "0 22 * * *"
LEASE = timedelta(minutes=5)
WAIT = timedelta(hours=6)
ERRORS = {
    "blocked": "平台拦截，需人工检查",
    "login_timeout": "登录超时",
    "login": "登录失败",
    "navigation": "账单页面打开失败",
    "coverage": "账单完整性检查失败",
    "capture": "采集失败",
    "interrupted": "采集进程中断",
    "timeout": "采集超时",
    "busy": "已有窗口占用，跳过",
    "validation": "回传数据校验失败",
    "storage": "入库失败",
    "offline": "采集机未在期限内领取",
    "disabled": "店铺任务已停用",
}
STEPS = {
    "start": "专机准备",
    "browser": "打开店铺",
    "login": "登录卖家中心",
    "seller": "进入卖家中心",
    "advertising": "进入广告中心",
    "billing": "打开账单页",
    "identity": "校验广告主",
    "list": "查询账单列表",
    "compare": "核对全量及分段列表",
    "history": "核对历史覆盖",
    "detail": "获取明细",
    "captured": "采集完成",
    "cleanup": "关闭本次窗口",
    "upload": "回传校验",
}


class DailyReceipt(Receipt):
    captured_at: datetime


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    v: Literal[1]
    run: UUID
    code: str = Field(pattern=r"^(CN|HK)[0-9]{4}$")
    lease: str = Field(pattern=r"^[a-f0-9]{64}$", repr=False)
    kind: Literal["claim", "beat", "step", "chunk", "result", "failed"]
    label: str = Field(default="", max_length=24)
    seq: int = Field(default=0, ge=0, le=200)
    elapsed: int = Field(default=0, ge=0, le=7200000)
    http: int = Field(default=0, ge=0, le=599)
    count: int = Field(default=0, ge=0, le=5000000)
    sha: str = Field(default="", pattern="^([0-9a-f]{64})?$")
    part: int = Field(default=0, ge=0, le=127)
    parts: int = Field(default=0, ge=0, le=128)
    body: str = Field(default="", max_length=131072, repr=False)


def configured() -> bool:
    return (
        os.getenv("ADS_QUEUE_ENABLED") == "1"
        and bool(os.getenv("ADS_QUEUE_URL"))
        and bool(re.fullmatch("[a-zA-Z0-9_-]{1,40}", os.getenv("ADS_DEVICE_ID", "")))
    )


def configure(db: Session, codes: list[str], enabled: bool) -> None:
    if enabled and not configured():
        raise ValueError("private queue disabled")
    repo = IntegrationSyncRepository(db)
    interface = repo.get_interface_by_key("walmart", KEY)
    if not interface or interface.handler_key != HANDLER or interface.endpoint_path != PATH:
        raise ValueError("ADS baseline unavailable")
    for code in codes:
        if code not in ADVERTISERS:
            raise ValueError("unknown store")
        ref = "ads:" + code
        if enabled:
            official_store(db, code)
        cfg = repo.get_config_by_scope(interface.id, ref)
        if not cfg:
            raise ValueError("missing store config")
        reset = (
            not cfg.schedule_enabled or cfg.schedule_cron != CRON or cfg.schedule_timezone != "UTC"
        )
        cfg.is_enabled = cfg.schedule_enabled = enabled
        cfg.schedule_timezone = "UTC"
        cfg.schedule_cron = CRON
        if not enabled:
            cfg.next_run_at = None
        elif reset or cfg.next_run_at is None:
            cfg.next_run_at = next_cron_instant(CRON, utc_now())
    if enabled:
        interface.outbound_enabled = True
    elif set(codes) == set(ADVERTISERS):
        interface.outbound_enabled = False


def allowed(db: Session, run: IntegrationSyncRun, interface: IntegrationInterface | None) -> bool:
    if not (
        configured()
        and interface
        and interface.outbound_enabled
        and interface.handler_key == HANDLER
        and interface.endpoint_path == PATH
        and run.interface_key == KEY
        and run.provider == "walmart"
        and run.source_account_ref in {"ads:" + c for c in ADVERTISERS}
    ):
        return False
    cfg = IntegrationSyncRepository(db).get_config_by_scope(interface.id, run.source_account_ref)
    return bool(cfg and cfg.is_enabled and (run.trigger_type != "schedule" or cfg.schedule_enabled))


def _oldest_billing_date(db: Session, ref: str) -> date | None:
    # A transaction can be inside our window while its billing period starts earlier.
    return db.scalar(
        text(
            "SELECT min(least(period_start, transaction_date)) FROM fact_ads_billing_invoices "
            "WHERE source_account_ref=:ref AND is_current"
        ),
        dict(ref=ref),
    )


def prepare_daily(db: Session, run: IntegrationSyncRun, interface: IntegrationInterface) -> None:
    if not allowed(db, run, interface) or run.trigger_type not in ("schedule", "manual", "retry"):
        run.finished_at = utc_now()
        run.error_code = "ADS_INVALID_SCOPE"
        event(db, run, run.error_code, "failed")
    else:
        run.window_end = run.queued_at.astimezone(ZoneInfo("Asia/Taipei")).replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        oldest = _oldest_billing_date(db, run.source_account_ref)
        run.window_start = run.window_end - timedelta(days=367)
        if oldest:
            run.window_start = min(
                run.window_start,
                run.window_end.replace(year=oldest.year, month=oldest.month, day=oldest.day),
            )
        db.execute(
            text("""INSERT INTO gov_ads_billing_attempts(run_id,stage,expires_at)
        VALUES (:id,'waiting',:expires)"""),
            dict(id=run.id, expires=run.queued_at + WAIT),
        )
        event(db, run, "ADS_WAITING_FOR_WINDOWS", "queued")
    db.commit()


def fail(db: Session, run: IntegrationSyncRun, reason: str) -> None:
    repo = IntegrationSyncRepository(db)
    lock = repo.get_lock_for_run_for_update(run.id)
    if lock:
        repo.delete_lock(lock)
    run.error_code = "ADS_" + reason.upper()
    run.error_message = ERRORS[reason]
    run.finished_at = utc_now()
    db.execute(
        text("UPDATE gov_ads_billing_attempts SET stage='failed',payload=NULL WHERE run_id=:id"),
        {"id": run.id},
    )
    event(db, run, run.error_code, "canceled" if reason == "disabled" else "failed")
    db.commit()


def log_step(db: Session, run: IntegrationSyncRun, msg: Message) -> None:
    if msg.label not in STEPS or not msg.seq:
        return
    details = {"seq": msg.seq, "elapsed": msg.elapsed, "count": msg.count, "http": msg.http}
    latest = db.scalar(
        text("""SELECT (safe_details->>'seq')::int FROM gov_integration_sync_run_events
        WHERE run_id=:id AND event_type='ads_step' ORDER BY sequence_no DESC LIMIT 1"""),
        dict(id=run.id),
    )
    if latest and latest >= msg.seq:
        return
    db.add(
        IntegrationSyncRunEvent(
            run_id=run.id,
            sequence_no=IntegrationSyncRepository(db).next_event_sequence(run.id),
            event_type="ads_step",
            message_code=msg.label,
            safe_details=details,
            actor_ref="ads-device",
        )
    )


def publish_batch(db: Session, run: IntegrationSyncRun, msg: Message, data: bytes) -> None:
    try:
        b = StoreBatch.model_validate_json(data)
        check(b)
        ref, sid = official_store(db, msg.code)
        if (
            b.store_code != msg.code
            or not run.window_start
            or not run.window_end
            or any(
                not (
                    run.window_start.astimezone(ZoneInfo("Asia/Taipei")).date()
                    <= i.transaction_date
                    < run.window_end.astimezone(ZoneInfo("Asia/Taipei")).date()
                )
                for i in b.invoices
            )
            or run.started_at is None
            or b.captured_at < run.started_at - timedelta(minutes=2)
        ):
            raise ValueError("wrong batch")
        with db.begin_nested():
            existing = set(
                db.scalars(
                    text("""SELECT invoice_id FROM fact_ads_billing_invoices
                WHERE source_account_ref=:ref AND is_current"""),
                    {"ref": ref},
                )
            )
            if not existing.issubset({i.invoice_id for i in b.invoices}):
                raise ValueError("coverage")
            if db.scalar(
                text("""SELECT 1 FROM fact_ads_billing_invoices WHERE source_account_ref=:ref
                 AND (store_id<>:sid OR advertiser_id<>:adv OR currency_code<>'USD') LIMIT 1"""),
                dict(ref=ref, sid=sid, adv=b.advertiser_id),
            ):
                raise ValueError("mapping")
            run.records_seen = len(b.invoices)
            receipt = DailyReceipt(run_id=run.id, stage="published", captured_at=b.captured_at)
            write_batch(db, run, b, receipt, ref, sid)
            db.execute(
                text("UPDATE gov_ads_billing_attempts SET digest=:sha WHERE run_id=:id"),
                dict(sha=msg.sha, id=run.id),
            )
    except ValueError:
        fail(db, run, "validation")
        return
    except (IntegrityError, DataError):
        fail(db, run, "storage")
        return
    finish(db, run, receipt, None)


class Bridge:
    """Single bounded pump. A lost XDEL or reply is repaired by replaying the same envelope."""

    def __init__(self, redis: Any, device: str):
        self.redis = redis
        self.prefix = "ads:v1:" + device + ":"
        self.jobs = self.prefix + "jobs"
        self.inbox = self.prefix + "events"

    def dispatch(self, db: Session) -> None:
        ids = list(
            db.scalars(
                select(IntegrationSyncRun.id)
                .where(
                    IntegrationSyncRun.provider == "walmart",
                    IntegrationSyncRun.interface_key == KEY,
                    IntegrationSyncRun.source_account_ref.in_(["ads:" + c for c in ADVERTISERS]),
                    IntegrationSyncRun.status.in_(["queued", "running"]),
                )
                .order_by(IntegrationSyncRun.queued_at, IntegrationSyncRun.id)
                .limit(64)
            )
        )
        outstanding = {}
        for entry, row in self.redis.xrange(self.jobs, count=128):
            try:
                rid = UUID(row[b"run"].decode())
                if row[b"v"] != b"1" or ADVERTISERS[row[b"code"].decode()] != row[b"adv"].decode():
                    raise ValueError("invalid job")
            except (ValueError, KeyError):
                self.redis.xdel(self.jobs, entry)
                continue
            if rid not in ids or rid in outstanding:
                self.redis.xdel(self.jobs, entry)
            else:
                outstanding[rid] = entry
        for rid in ids:
            repo = IntegrationSyncRepository(db)
            run = repo.get_run_for_update(rid, skip_locked=True)
            if (
                run
                and run.status == "running"
                and run.started_at
                and run.started_at + timedelta(hours=1) <= utc_now()
            ):
                fail(db, run, "timeout")
                continue
            if not run or run.status != "queued":
                db.rollback()
                continue
            interface = repo.get_interface(run.interface_id)
            if not allowed(db, run, interface):
                fail(db, run, "disabled")
                continue
            if run.queued_at + WAIT <= utc_now():
                fail(db, run, "offline")
                continue
            code = run.source_account_ref[4:]
            try:
                official_store(db, code)
            except ValueError:
                if rid in outstanding:
                    self.redis.xdel(self.jobs, outstanding[rid])
                fail(db, run, "validation")
                continue
            if not db.scalar(
                text("select 1 from gov_ads_billing_attempts where run_id=:id"), {"id": rid}
            ):
                assert interface is not None
                prepare_daily(db, run, interface)
            else:
                db.commit()
            if (
                rid not in outstanding
                and run.status == "queued"
                and run.window_start
                and run.window_end
            ):
                tz = ZoneInfo("Asia/Taipei")
                self.redis.xadd(
                    self.jobs,
                    {
                        "v": "1",
                        "run": str(rid),
                        "code": code,
                        "adv": ADVERTISERS[code],
                        "start": run.window_start.astimezone(tz).date().isoformat(),
                        "end": run.window_end.astimezone(tz).date().isoformat(),
                    },
                )

    def handle(self, db: Session, m: Message) -> str:
        repo = IntegrationSyncRepository(db)
        db.execute(text("SELECT pg_advisory_xact_lock(2501497124)"))
        run = repo.get_run_for_update(m.run)
        if (
            not run
            or run.interface_key != KEY
            or run.provider != "walmart"
            or run.source_account_ref != "ads:" + m.code
        ):
            return "rejected"
        attempt = db.execute(
            text(
                "select stage,expires_at,lease_hash,digest from gov_ads_billing_attempts "
                "where run_id=:id for update"
            ),
            dict(id=m.run),
        ).one_or_none()
        if not attempt:
            return "rejected"
        now = utc_now()
        hashed = digest(m.lease)
        if attempt.lease_hash and attempt.lease_hash != hashed:
            return "rejected"
        if run.status == "succeeded":
            if m.kind == "result":
                return "published" if attempt.digest and attempt.digest == m.sha else "rejected"
            return "ok" if attempt.lease_hash == hashed else "rejected"
        if run.status in ("failed", "canceled"):
            return run.status
        if not allowed(db, run, repo.get_interface(run.interface_id)):
            fail(db, run, "disabled")
            return "canceled"
        if attempt.expires_at <= now:
            fail(db, run, "offline" if run.status == "queued" else "timeout")
            return "failed"
        if run.status == "queued":
            if m.kind != "claim" or attempt.stage != "waiting":
                return "rejected"
            if repo.get_lock_for_interface("walmart", KEY):
                return "wait"
            try:
                official_store(db, m.code)
            except ValueError:
                fail(db, run, "validation")
                return "failed"
            db.add(
                IntegrationSyncLock(
                    provider="walmart",
                    interface_key=KEY,
                    run_id=m.run,
                    lock_token_hash=hashed,
                    acquired_at=now,
                    heartbeat_at=now,
                    expires_at=now + LEASE,
                )
            )
            db.execute(
                text("""UPDATE gov_ads_billing_attempts SET stage='collecting',
                lease_hash=:h,expires_at=:e WHERE run_id=:id"""),
                dict(h=hashed, e=now + LEASE, id=m.run),
            )
            run.started_at = now
            event(db, run, "ADS_WINDOWS_CLAIMED", "running")
            db.commit()
            return "granted"
        lock = repo.get_lock_for_run_for_update(m.run)
        if (
            not lock
            or lock.lock_token_hash != hashed
            or lock.expires_at <= now
            or attempt.stage != "collecting"
        ):
            return "rejected"
        if not run.started_at or now - run.started_at > timedelta(hours=1):
            fail(db, run, "timeout")
            return "failed"
        if m.kind == "failed":
            reason = (
                m.label
                if m.label
                in {
                    "busy",
                    "timeout",
                    "login",
                    "login_timeout",
                    "blocked",
                    "interrupted",
                    "navigation",
                    "coverage",
                    "capture",
                }
                else "capture"
            )
            fail(db, run, reason)
            return run.status
        lock.heartbeat_at = now
        lock.expires_at = now + LEASE
        db.execute(
            text("UPDATE gov_ads_billing_attempts SET expires_at=:e WHERE run_id=:id"),
            dict(e=now + LEASE, id=m.run),
        )
        if m.kind == "step":
            log_step(db, run, m)
        if m.kind in ("chunk", "result"):
            if not m.sha or not m.parts or m.part >= m.parts:
                return "rejected"
            key = self.prefix + "parts:" + str(m.run)
            if m.kind == "chunk":
                import base64
                import binascii

                try:
                    data = base64.b64decode(m.body, validate=True)
                except binascii.Error:
                    return "rejected"
                if not data or len(data) > 65536:
                    return "rejected"
                with self.redis.pipeline() as pipe:
                    pipe.hsetnx(key, str(m.part), data)
                    pipe.expire(key, 3600)
                    pipe.execute()
                if self.redis.hget(key, str(m.part)) != data:
                    fail(db, run, "validation")
                    return "failed"
            else:
                chunks = self.redis.hmget(key, [str(i) for i in range(m.parts)])
                if not all(chunks):
                    return "resend"
                data = b"".join(chunks)
                if hashlib.sha256(data).hexdigest() != m.sha:
                    fail(db, run, "validation")
                    return "failed"
                publish_batch(db, run, m, data)
                self.redis.delete(key)
                return "published" if run.status == "succeeded" else "failed"
        db.commit()
        return "granted" if m.kind == "claim" else "ok"

    def pump(self, db: Session) -> None:
        self.dispatch(db)
        if self.redis.xlen(self.inbox) > 500:
            logging.getLogger(__name__).warning("ADS device events delayed")
        for entry, row in self.redis.xrange(self.inbox, count=64):
            try:
                raw = row.get(b"data", b"")
                if len(raw) > 140000:
                    raise ValueError("size")
                m = Message.model_validate_json(raw)
            except ValueError:
                self.redis.xdel(self.inbox, entry)
                continue
            try:
                status = self.handle(db, m)
            finally:
                db.rollback()
            if m.kind in ("claim", "result", "failed") and status != "ok":
                key = self.prefix + "ack:" + str(m.run) + ":" + digest(m.lease)
                with self.redis.pipeline() as pipe:
                    pipe.xadd(key, {"status": status, "sha": m.sha}, maxlen=8, approximate=False)
                    pipe.expire(key, 86400)
                    pipe.execute()
            self.redis.xdel(self.inbox, entry)


@celery_app.task(name="ads_billing.transfer", ignore_result=True)  # type: ignore[untyped-decorator]
def transfer() -> None:
    if not configured():
        return
    try:
        redis = Redis.from_url(
            os.environ["ADS_QUEUE_URL"], socket_timeout=4, socket_connect_timeout=3
        )
        bridge = Bridge(redis, os.environ["ADS_DEVICE_ID"])
        with (
            redis,
            get_session_factory()() as db,
            redis.lock(bridge.prefix + "pump", timeout=90, blocking_timeout=0.1),
        ):
            bridge.pump(db)
    except Exception as exc:  # noqa: BLE001 - never log endpoint or payload
        logging.getLogger(__name__).warning("ads_transfer %s", type(exc).__name__)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["enable", "disable", "check"])
    parser.add_argument("stores", nargs="+", choices=list(ADVERTISERS))
    parser.add_argument("--commit", action="store_true")
    args = parser.parse_args()
    with get_session_factory()() as session:
        if args.mode == "check":
            failed = False
            for code in args.stores:
                try:
                    official_store(session, code)
                except ValueError:
                    failed = True
                    print(code, "unconfirmed or mismatched")
                else:
                    print(code, "confirmed")
            raise SystemExit(int(failed))
        configure(session, args.stores, args.mode == "enable")
        session.flush()
        if args.commit:
            session.commit()
        print("committed" if args.commit else "preview", args.stores)
