"""一步一个 Celery 任务：投递（claim_due）和执行（run_step）。

状态机（任务表 ops_walmart_wfs_report_jobs）：
  queued     → submit：先列已有请求，同类同范围 30 天内有就复用请求号；没有才下单
               （同店同类一小时只下一单；下单前先把 last_post_at 写进库，被杀也不会一小时内再下）
  submitted  → poll：前 30 分钟每 5 分钟一次，之后每 15 分钟；仓储费满 1 小时重申，结算满 6 小时失败
  submitted + walmart_status=READY → download：下载 → 个人信息检查 → （仓储费）天数核对 → 导入
  queued 的评价加速器任务 → review_accelerator：按状态过滤、scrollId 翻页、写快照

防重复投递（导师回复 21 第 1 条）：投一步时同一事务写新的 dispatch_token、dispatched_at，并把
next_action_at 推到「现在 + 这一步的 time_limit + 120 秒」；Celery 任务一开始锁行核对 token，
对得上就把 token 清掉（用掉）再干活，对不上直接退出、不调沃尔玛。干完把 dispatched_at 清空。
上一步没干完（被硬杀 / 丢了）的任务，下次投递时 dispatched_at 还在 → 记一次远端失败（超时）。

失败：429 只顺延不算失败；远端没跑成（网关拒绝、非 2xx、超时）连续 12 次 failed；
沃尔玛 ERROR 直接 failed；导入出错连续 12 次 failed；个人信息命中 pii_blocked（只记列名）。

由 store_route 按店选择线路，迁移店不回退。
- 暂停即停：锁行、核对 token 之后、调沃尔玛之前先过 ``ctx.gate``（任务开关、店铺线路），
  不通过就把任务退回排队、不计失败（``WFS_REPORT_PAUSED``），一次沃尔玛都不调。
- 线路没就绪（一定没发出）：任务留在原状态、不计入 12 次失败，记原因和「从什么时候起没就绪」；
  同一家店连续超过 1 小时没就绪，任务中心这次运行标红（导师回复 28）。
- 下单结果不明（请求已发出、没拿到可信答复）：任务留在 queued、``walmart_status`` 记
  ``SUBMIT_UNKNOWN``；下一轮先列请求找它。未获得可信回查证据前（即使超过一小时）也不重下。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select, true
from sqlalchemy.orm import Session

from app.modules.wfs_fees.parsing import (
    FEE_SOURCE_STORAGE,
    ParseError,
    expand_upload,
    parse,
    storage_days_check,
)
from app.modules.wfs_fees.report_models import (
    ACTIVE_STATUSES,
    REVIEW_ACCELERATOR,
    WalmartWfsReportJob,
)
from app.modules.wfs_fees.report_sync import pii, receipt, store_route
from app.modules.wfs_fees.report_sync import walmart as wm
from app.modules.wfs_fees.report_sync.planner import (
    SELLER_NOT_ENROLLED,
    SETTLEMENT,
    STORAGE,
    submission_ready_at,
)

logger = logging.getLogger("app.wfs_fees.report_sync")

ACTOR: Final = "walmart-wfs-report-sync"

STEP_SUBMIT: Final = "submit"
STEP_POLL: Final = "poll"
STEP_DOWNLOAD: Final = "download"
STEP_REVIEW: Final = "review_accelerator"
# Submit may make two sequential calls. Review remains a bounded multi-page step.
SOFT_LIMIT_SECONDS: Final = {
    STEP_SUBMIT: 540,
    STEP_POLL: 300,
    STEP_DOWNLOAD: 420,
    STEP_REVIEW: 600,
}
HARD_GRACE_SECONDS: Final = 30
LEASE_GRACE_SECONDS: Final = 120

RATE_WINDOW: Final = timedelta(hours=1)
RATE_WAIT: Final = timedelta(minutes=61)
REUSE_DAYS: Final = 30
FAST_POLL: Final = timedelta(minutes=5)
SLOW_POLL: Final = timedelta(minutes=15)
FAST_POLL_FOR: Final = timedelta(minutes=30)
GENERATION_LIMIT: Final = timedelta(hours=6)
STORAGE_LIMIT: Final = timedelta(hours=1)
REMOTE_RETRY: Final = timedelta(minutes=5)
NOT_READY_RETRY: Final = timedelta(minutes=15)
PAUSED_RETRY: Final = timedelta(minutes=5)
NOT_READY_ALERT: Final = timedelta(hours=1)
ROUTE_SINCE: Final = "route_not_ready_since"
SUBMIT_UNKNOWN: Final = "SUBMIT_UNKNOWN"
IMPORT_RETRY: Final = timedelta(minutes=15)
MAX_REMOTE_FAILURES: Final = 12
MAX_IMPORT_FAILURES: Final = 12
MAX_SUBMITS: Final = 3
# 生产 integration 队列 worker 是 prefork、并发 1（票 sp-wf1-check_v1）：一轮默认投 1 步
DEFAULT_MAX_STEPS: Final = 1
MAX_DOWNLOADS_PER_TICK: Final = 1
CLAIM_SCAN_LIMIT: Final = 50

READY: Final = "READY"
WALMART_FAILED: Final = frozenset({"ERROR", "FAILED"})

# 解析器按设计给的三种说明（方案 §2）：每天重拉每天都有，不当失败、不在页面提示
KNOWN_WARNING_PREFIXES: Final = (
    "配送费",
    "仓储费汇总行没有交易日期",
    "仓储费 / 入库运费店铺周汇总",
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def time_limits(step: str) -> tuple[int, int]:
    soft = SOFT_LIMIT_SECONDS[step]
    return soft, soft + HARD_GRACE_SECONDS


def step_of(job: WalmartWfsReportJob) -> str | None:
    if job.status == "queued":
        return STEP_REVIEW if job.report_type == REVIEW_ACCELERATOR else STEP_SUBMIT
    if job.status == "submitted":
        return STEP_DOWNLOAD if job.walmart_status == READY else STEP_POLL
    return None


def known_warning(text: str) -> bool:
    return any(text.startswith(prefix) for prefix in KNOWN_WARNING_PREFIXES)


def warning_entries(texts: Iterable[str]) -> list[dict[str, Any]]:
    return [{"text": text[:500], "known": known_warning(text)} for text in texts]


# ---------------------------------------------------------------- 投递


@dataclass(frozen=True, slots=True)
class Dispatch:
    job_id: UUID
    step: str
    token: UUID
    soft_limit: int
    hard_limit: int


def _finish(job: WalmartWfsReportJob, status: str, now: datetime, code: str | None = None) -> None:
    job.status = status
    job.error_code = code
    job.finished_at = now
    job.dispatch_token = None
    job.dispatched_at = None
    job.updated_at = now


def _remote_failure(job: WalmartWfsReportJob, code: str, now: datetime) -> str:
    job.remote_failures += 1
    job.error_code = code[:64]
    job.dispatched_at = None
    job.updated_at = now
    if job.remote_failures >= MAX_REMOTE_FAILURES:
        _finish(job, "failed", now, code[:64])
        return "failed"
    job.next_action_at = now + REMOTE_RETRY
    return "remote_failure"


def claim_due(
    session: Session,
    now: datetime,
    *,
    max_steps: int = DEFAULT_MAX_STEPS,
    max_downloads: int = MAX_DOWNLOADS_PER_TICK,
    store_ids: frozenset[str] | None = None,
    job_ids: list[UUID] | None = None,
) -> list[Dispatch]:
    """挑出到点的任务步，写 token 和租约；调用方提交事务后再投 Celery。

    一轮最多 max_steps 步、下载最多 max_downloads 步、同一家店最多一步（一家店卡住不拖别的店）。
    """
    jobs = session.scalars(
        select(WalmartWfsReportJob)
        .where(
            WalmartWfsReportJob.status.in_(ACTIVE_STATUSES),
            WalmartWfsReportJob.next_action_at <= now,
            true() if job_ids is None else WalmartWfsReportJob.id.in_(job_ids),
            # 只投能跑的店（按店铺线路核验）；None 只给测试用
            true() if store_ids is None else WalmartWfsReportJob.store_id.in_(list(store_ids)),
        )
        .order_by(WalmartWfsReportJob.next_action_at, WalmartWfsReportJob.created_at)
        .limit(CLAIM_SCAN_LIMIT)
        .with_for_update(skip_locked=True)
    ).all()
    out: list[Dispatch] = []
    stores: set[str] = set()
    downloads = 0
    for job in jobs:
        if len(out) >= max_steps:
            break
        if job.dispatched_at is not None:
            # 上一步投了却没干完（被硬杀、worker 重启、消息丢了）：算一次超时
            if _remote_failure(job, "WFS_REPORT_STEP_TIMEOUT", now) == "failed":
                continue
        step = step_of(job)
        if step is None or job.store_id in stores:
            continue
        if step == STEP_DOWNLOAD and downloads >= max_downloads:
            continue
        soft, hard = time_limits(step)
        token = uuid4()
        job.dispatch_token = token
        job.dispatched_at = now
        job.next_action_at = now + timedelta(seconds=hard + LEASE_GRACE_SECONDS)
        job.updated_at = now
        stores.add(job.store_id)
        downloads += step == STEP_DOWNLOAD
        out.append(Dispatch(job.id, step, token, soft, hard))
    return out


# ---------------------------------------------------------------- 执行


@dataclass
class StepContext:
    walmart: wm.WalmartCall
    # (session) -> WfsFeeService 一类对象，只用 upload(...)
    service_factory: Callable[[Session], Any]
    now: Callable[[], datetime] = utc_now
    # Celery 软超时抛的异常；测试可换成自己的
    soft_timeout_errors: tuple[type[BaseException], ...] = ()
    review_statuses: tuple[str, ...] = ("ENROLLED",)
    review_date_range: str = "7DAYS"
    # (session, job, items, now) -> 写入行数；默认写 ods_walmart_review_accelerator_snapshots
    review_writer: Callable[..., int] | None = None
    # (session, store_code) -> None 放行 / 错误码 不放行：
    # 调沃尔玛之前的开关和线路复查（刘云龙第 4 条）
    gate: Callable[[Session, str, str], str | None] | None = None
    calls: list[str] = field(default_factory=list)  # 观察用：调了哪些路径（不含参数）


def run_step(session: Session, job_id: UUID, token: UUID, ctx: StepContext) -> str:
    """执行一步；返回结果码（给日志和测试看，不含金额、不含响应正文）。"""
    job = session.scalars(
        select(WalmartWfsReportJob).where(WalmartWfsReportJob.id == job_id).with_for_update()
    ).one_or_none()
    if job is None or job.status not in ACTIVE_STATUSES or job.dispatch_token != token:
        session.rollback()
        return "stale"
    step = step_of(job)
    job.dispatch_token = None  # 用掉：同一个 token 的第二个任务进来就对不上
    blocked = ctx.gate(session, job.store_code, job.store_id) if ctx.gate is not None else None
    if not blocked and job.submission_ref and not store_route.routed_gateway(job.store_code):
        blocked = "WFS_REPORT_GATEWAY_REQUIRED"
    if not blocked and (job.last_run_id is not None or job.origin == "manual"):
        from app.modules.wfs_fees.report_sync.backfill import scoped_step_block

        blocked = scoped_step_block(session, job)
    if blocked:
        # 暂停即停：一次沃尔玛都不调，退回排队，不计失败
        now = ctx.now()
        job.dispatched_at = None
        job.error_code = blocked[:64]
        job.next_action_at = now + PAUSED_RETRY
        job.updated_at = now
        session.commit()
        return "paused"
    if job.report_type == STORAGE:
        from app.modules.wfs_fees.report_sync.storage_periods import loaded_state

        state = loaded_state(session, job.store_id, job.period_start, job.period_end)
        if state != "missing":
            if state == "covered":
                _finish(job, "imported", ctx.now())
            else:
                _finish(job, "failed", ctx.now(), "WFS_STORAGE_PERIOD_OVERLAP")
            session.commit()
            return job.status
    session.commit()
    handler = {
        STEP_SUBMIT: _submit,
        STEP_POLL: _poll,
        STEP_DOWNLOAD: _download,
        STEP_REVIEW: _review,
    }[step or ""]
    try:
        outcome = handler(session, job, ctx)
    except ctx.soft_timeout_errors:
        return _after_error(session, job_id, ctx, "WFS_REPORT_STEP_TIMEOUT", remote=True)
    except wm.NotReady as error:
        return _not_ready(session, job_id, ctx, str(error))
    except wm.TooLarge:
        return _too_large(session, job_id, ctx)
    except wm.OutcomeUnknown as error:
        return _after_error(session, job_id, ctx, str(error), remote=True, unknown=True)
    except wm.RemoteFailure as error:
        return _after_error(session, job_id, ctx, str(error), remote=True)
    except Exception:
        logger.exception("wfs_report_step_error job_id=%s step=%s", job_id, step)
        return _after_error(session, job_id, ctx, "WFS_REPORT_STEP_ERROR", remote=False)
    if job.status in ACTIVE_STATUSES:
        job.dispatched_at = None
    _clear_not_ready(job)
    session.commit()
    return outcome


def _after_error(
    session: Session,
    job_id: UUID,
    ctx: StepContext,
    code: str,
    *,
    remote: bool,
    unknown: bool = False,
) -> str:
    session.rollback()
    job = session.get(WalmartWfsReportJob, job_id)
    if job is None or job.status not in ACTIVE_STATUSES:
        return "stale"
    now = ctx.now()
    _clear_not_ready(job)
    if remote:
        outcome = _remote_failure(job, code, now)
    else:
        outcome = _import_failure(job, code, now)
    if unknown and job.status == "queued":
        # 下单请求可能已发出：下一轮先列请求找它（last_post_at 早已提交，一小时内不重下）
        job.walmart_status = SUBMIT_UNKNOWN
    session.commit()
    return outcome


def not_ready_since(job: WalmartWfsReportJob) -> datetime | None:
    for entry in job.warnings or []:
        if isinstance(entry, dict) and entry.get(ROUTE_SINCE):
            try:
                return datetime.fromisoformat(str(entry[ROUTE_SINCE]))
            except ValueError:
                return None
    return None


def _clear_not_ready(job: WalmartWfsReportJob) -> None:
    if not_ready_since(job) is not None:
        job.warnings = [
            e for e in job.warnings or [] if not (isinstance(e, dict) and e.get(ROUTE_SINCE))
        ]


def _not_ready(session: Session, job_id: UUID, ctx: StepContext, code: str) -> str:
    """线路没就绪（一定没发出）：任务留在原状态、不计入 12 次失败。

    记原因和「从什么时候起没就绪」（导师回复 28）。
    """
    session.rollback()
    job = session.get(WalmartWfsReportJob, job_id)
    if job is None or job.status not in ACTIVE_STATUSES:
        return "stale"
    now = ctx.now()
    since = not_ready_since(job) or now
    others = [e for e in job.warnings or [] if not (isinstance(e, dict) and e.get(ROUTE_SINCE))]
    job.warnings = [
        *others,
        {"text": f"线路未就绪：{code}", "known": False, ROUTE_SINCE: since.isoformat()},
    ]
    job.error_code = code[:64]
    job.dispatched_at = None
    job.next_action_at = now + NOT_READY_RETRY
    job.updated_at = now
    session.commit()
    return "not_ready"


def _too_large(session: Session, job_id: UUID, ctx: StepContext) -> str:
    """报表超过通道体积上限：重试没用，直接失败并写明（审核 P2-1）。"""
    session.rollback()
    job = session.get(WalmartWfsReportJob, job_id)
    if job is None or job.status not in ACTIVE_STATUSES:
        return "stale"
    job.warnings = [
        *receipt.timed_out(job),
        {
            "text": ("报表超过通道体积上限（ZIP 3.5MB）；结算报表可调小回看天数后重新拉取"),
            "known": False,
        },
    ]
    _finish(job, "failed", ctx.now(), "WFS_REPORT_TOO_LARGE")
    session.commit()
    return "failed"


def _import_failure(job: WalmartWfsReportJob, code: str, now: datetime) -> str:
    job.import_failures += 1
    job.error_code = code[:64]
    job.dispatched_at = None
    job.updated_at = now
    if job.import_failures >= MAX_IMPORT_FAILURES:
        _finish(job, "failed", now, code[:64])
        return "failed"
    job.next_action_at = now + IMPORT_RETRY
    return "import_failure"


def _call(session: Session, ctx: StepContext, job: WalmartWfsReportJob, key: str, **kw: Any) -> Any:
    if job.last_run_id is not None or job.origin == "manual":
        from app.modules.wfs_fees.report_sync.backfill import scoped_step_block

        block = (
            ctx.gate(session, job.store_code, job.store_id) if ctx.gate else None
        ) or scoped_step_block(session, job)
        if block:
            raise wm.NotReady(block)
    if job.submission_ref:
        kw["submission_ref"] = job.submission_ref
    ctx.calls.append(key)
    return wm.call(ctx.walmart, job.store_code, key, passthrough=ctx.soft_timeout_errors, **kw)


def _data(result: Any) -> dict[str, Any]:
    data = getattr(result, "data", None)
    return data if isinstance(data, dict) else {}


def _range_body(job: WalmartWfsReportJob) -> dict[str, str]:
    return {
        "dataStartTime": f"{job.period_start.isoformat()}T00:00:00.000Z",
        "dataEndTime": f"{job.period_end.isoformat()}T23:59:59.000Z",
    }


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def reusable_request(
    requests: Iterable[Mapping[str, Any]],
    start: date,
    end: date,
    now: datetime,
    *,
    not_before: datetime | None = None,
) -> tuple[str, str, datetime | None] | None:
    """沃尔玛那边 30 天内同范围、没失败的请求：(请求号, 状态, 提交时间)。

    READY 的优先，再挑最新的。
    """
    found: list[tuple[int, datetime, str, str]] = []
    for item in requests:
        payload = item.get("payload") if isinstance(item.get("payload"), Mapping) else {}
        rng = (
            str(payload.get("dataStartTime") or "")[:10],
            str(payload.get("dataEndTime") or "")[:10],
        )
        if rng != (start.isoformat(), end.isoformat()):
            continue
        request_id = item.get("requestId")
        status = str(item.get("requestStatus") or "").upper()
        if not isinstance(request_id, str) or not wm.REQUEST_ID_RE.fullmatch(request_id):
            continue
        if status in WALMART_FAILED:
            continue
        submitted = _parse_time(item.get("requestSubmissionDate"))
        if submitted is not None and now - submitted > timedelta(days=REUSE_DAYS):
            continue
        if not_before is not None and (
            submitted is None
            or submitted < not_before
            or status not in {"RECEIVED", "INPROGRESS", "READY"}
        ):
            continue
        found.append((status == READY, submitted or now, request_id, status))
    if not found or (not_before is not None and len({row[2] for row in found}) != 1):
        return None
    _, submitted, request_id, status = max(found)
    return request_id, status, submitted


def _mark_submitted(
    job: WalmartWfsReportJob, request_id: str, status: str, submitted: datetime, now: datetime
) -> None:
    job.status = "submitted"
    job.request_id = request_id
    # Even an immediately READY report needs an independent status read-back.
    job.walmart_status = "RECEIVED" if job.submission_ref else status or "RECEIVED"
    job.submitted_at = submitted
    job.polls = 0
    job.remote_failures = 0
    job.error_code = None
    job.next_action_at = now if status == READY else now + FAST_POLL
    if job.report_type == STORAGE:
        job.next_action_at = min(job.next_action_at, max(now, submitted + STORAGE_LIMIT))
    job.updated_at = now


def _last_post(session: Session, job: WalmartWfsReportJob) -> datetime | None:
    return session.scalar(
        select(WalmartWfsReportJob.last_post_at)
        .where(
            WalmartWfsReportJob.source_account_ref == job.source_account_ref,
            WalmartWfsReportJob.store_id == job.store_id,
            WalmartWfsReportJob.report_type == job.report_type,
            WalmartWfsReportJob.last_post_at.is_not(None),
        )
        .order_by(WalmartWfsReportJob.last_post_at.desc())
        .limit(1)
    )


def _complete_report_list(
    session: Session, ctx: StepContext, job: WalmartWfsReportJob, data: dict[str, Any]
) -> list[Mapping[str, Any]] | None:
    """The gateway supports submission dates, but not Walmart's nextCursor."""
    first = data["requests"]
    total = data.get("totalCount")
    if (
        job.report_type not in {SETTLEMENT, STORAGE}
        or not data.get("nextCursor")
        or not first
        or not str(total).isascii()
        or not str(total).isdigit()
        or len(str(total)) > 3
        or not len(first) < int(total) <= 100
    ):
        return None
    expected = int(total)
    if any(
        k in meta and str(meta[k]) != str(expected)
        for meta in (data, data.get("meta"), data.get("pagination"))
        if isinstance(meta, Mapping)
        for k in ("totalCount", "totalRecords")
    ) or any(r.get("reportType", job.report_type) != job.report_type for r in first):
        return None
    seen = {r["requestId"]: r for r in first}
    times = [_parse_time(r.get("requestSubmissionDate")) for r in first]
    if len(seen) != len(first) or None in times:
        return None
    # Include the oldest second again: multiple receipts may share a timestamp.
    end = min(t for t in times if t is not None).astimezone(UTC).replace(microsecond=0)
    floor = ctx.now().astimezone(UTC) - timedelta(days=REUSE_DAYS)
    for _ in range(10):
        if end <= floor:
            break
        start = max(floor, end - timedelta(days=7))
        params = {
            "reportType": job.report_type,
            "requestSubmissionStartDate": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "requestSubmissionEndDate": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        page = _data(_call(session, ctx, job, "report_requests_list", params=params))
        rows = page.get("requests")
        if not isinstance(rows, list) or str(page.get("totalCount")) != str(len(rows)):
            return None
        if any(
            meta.get("nextCursor")
            or meta.get("nextPageToken")
            or meta.get("hasMore")
            or any(
                k in meta and str(meta[k]) != str(len(rows)) for k in ("totalCount", "totalRecords")
            )
            for meta in (page, page.get("meta"), page.get("pagination"))
            if isinstance(meta, Mapping)
        ):
            return None
        page_ids: set[str] = set()
        for row in rows:
            if not isinstance(row, Mapping):
                return None
            key = row.get("requestId")
            submitted = _parse_time(row.get("requestSubmissionDate"))
            if (
                not isinstance(key, str)
                or not wm.REQUEST_ID_RE.fullmatch(key)
                or row.get("storeCode", job.store_code) != job.store_code
                or str(row.get("storeId", job.store_id)) != job.store_id
                or row.get("reportType", job.report_type) != job.report_type
                or submitted is None
                or not start.replace(microsecond=0) <= submitted <= end
                or key in page_ids
                or (key in seen and seen[key] != row)
            ):
                return None
            page_ids.add(key)
            seen[key] = row
        if len(seen) == expected:
            return list(seen.values())
        if len(seen) > expected:
            return None
        end = start
    return None


def _covered_prior_storage(
    session: Session, job: WalmartWfsReportJob, prior: WalmartWfsReportJob
) -> bool:
    """A separately imported period without a gateway attempt cannot duplicate a later period."""
    from app.modules.wfs_fees.report_sync.storage_periods import loaded_state

    return (
        job.report_type == STORAGE
        and prior.status == "imported"
        and prior.store_code == job.store_code
        and prior.period_end < job.period_start
        and prior.last_post_at is not None
        and prior.request_id is None
        and prior.submission_ref == receipt.reference(prior)
        and store_route.routed_gateway(job.store_code)
        and receipt.ledger_status(session, prior) is None
        and loaded_state(session, prior.store_id, prior.period_start, prior.period_end) == "covered"
    )


def _submit(session: Session, job: WalmartWfsReportJob, ctx: StepContext) -> str:
    # 1. 先列已有请求：同范围就复用，不下新单（也兜住「下单发出、请求号没存上就被杀」）
    now = ctx.now()
    if job.request_id:
        # A migrated job may still be queued despite having a durable receipt.
        job.status = "submitted"
        job.next_action_at = now
        return "reused"
    expired = {w["expired_request"] for w in receipt.timed_out(job)}
    if job.submission_ref or (not expired and (job.last_post_at or job.submit_attempts)):
        job.walmart_status = SUBMIT_UNKNOWN
    ready_at = submission_ready_at(job.report_type, job.period_end, now)
    if ready_at > now and job.walmart_status != SUBMIT_UNKNOWN:
        job.next_action_at = ready_at
        job.updated_at = now
        return "deferred_utc_window"
    params = {"reportType": job.report_type}
    listed = _call(session, ctx, job, "report_requests_list", params=params)
    data = _data(listed)
    requests = data.get("requests")
    if not isinstance(requests, list) or any(
        not isinstance(r, Mapping)
        or not isinstance(r.get("requestId"), str)
        or not wm.REQUEST_ID_RE.fullmatch(r["requestId"])
        or r.get("storeCode", job.store_code) != job.store_code
        or str(r.get("storeId", job.store_id)) != job.store_id
        for r in requests
    ):
        raise wm.RemoteFailure("WFS_REPORT_LIST_INVALID")
    for meta in (data, data.get("meta"), data.get("pagination")):
        if isinstance(meta, Mapping) and (
            meta.get("nextCursor")
            or meta.get("nextPageToken")
            or meta.get("hasMore")
            or any(
                k in meta and str(meta[k]) != str(len(requests))
                for k in ("totalCount", "totalRecords")
            )
        ):
            completed = _complete_report_list(session, ctx, job, data)
            if completed is not None:
                requests = completed
                break
            _finish(job, "failed", now, "WFS_REPORT_LIST_INCOMPLETE")
            return "failed"
    # Keep the ledger reference through deferrals. Dropping it before the
    # rate window closes would turn a proven refusal into a legacy unknown.
    refused = bool(
        job.submission_ref
        and job.submission_ref == receipt.reference(job)
        and receipt.ledger_status(session, job) in {"failed", "provider_error"}
    )
    if refused:
        job.walmart_status = None
        session.flush()
    reuse = reusable_request(
        [
            r
            for r in requests or []
            if isinstance(r, Mapping)
            and r.get("reportType", job.report_type) == job.report_type
            and str(r.get("requestId")) not in expired
        ],
        job.period_start,
        job.period_end,
        now,
        not_before=job.last_post_at if job.walmart_status == SUBMIT_UNKNOWN else None,
    )
    if reuse is not None:
        request_id, status, submitted = reuse
        if refused:
            # A matching report from another attempt cannot close this refusal.
            job.submission_ref = None
        _mark_submitted(job, request_id, status, submitted or now, now)
        return "reused"
    # A previously unknown attempt can become a confirmed refusal during read-back.
    if ready_at > now:
        job.next_action_at = ready_at
        job.updated_at = now
        return "deferred_utc_window"
    # 2. 同店同类一小时一单
    last = _last_post(session, job)
    interval = RATE_WINDOW
    if job.report_type == SETTLEMENT:
        # Local intent precedes the actual POST by a list call and gateway approval.
        # A different date range still consumes the same store/type quota.
        interval = RATE_WAIT
        for row in requests:
            if row.get("reportType", job.report_type) != job.report_type:
                continue
            submitted = _parse_time(row.get("requestSubmissionDate"))
            if submitted is not None and (last is None or submitted > last):
                last = submitted
    if last is not None and now - last < interval:
        job.next_action_at = last + RATE_WAIT
        job.updated_at = now
        return "deferred_rate_window"
    # An absent request in a bounded list is not proof that a previous POST
    # did not execute. This also fences new jobs after an older job failed.
    pending = session.scalars(
        select(WalmartWfsReportJob).where(
            WalmartWfsReportJob.source_account_ref == job.source_account_ref,
            WalmartWfsReportJob.store_id == job.store_id,
            WalmartWfsReportJob.report_type == job.report_type,
            WalmartWfsReportJob.walmart_status == SUBMIT_UNKNOWN,
        )
    )
    if job.walmart_status == SUBMIT_UNKNOWN or any(
        not _covered_prior_storage(session, job, prior)
        and not (
            job.report_type == SETTLEMENT
            and job.store_code == prior.store_code
            and prior.period_end < job.period_start
            and store_route.routed_gateway(job.store_code)
            and receipt.verified_pending(session, prior, now)
        )
        for prior in pending
    ):
        job.error_code = "WFS_REPORT_SUBMIT_PENDING_REVIEW"
        job.next_action_at = now + (RATE_WINDOW if job.report_type == SETTLEMENT else SLOW_POLL)
        job.updated_at = now
        return "pending_review"
    if job.submit_attempts >= MAX_SUBMITS:
        _finish(job, "failed", now, "WFS_REPORT_SUBMIT_EXHAUSTED")
        return "failed"
    # Persist uncertain intent BEFORE dispatch, including a worker hard kill.
    previous_post, previous_attempts = job.last_post_at, job.submit_attempts
    previous_status, previous_ref = job.walmart_status, job.submission_ref
    job.submission_ref = receipt.reference(job)
    job.last_post_at = now
    job.walmart_status = SUBMIT_UNKNOWN
    job.submit_attempts += 1
    job.updated_at = now
    session.commit()
    try:
        posted = _call(
            session,
            ctx,
            job,
            "report_request_create",
            params={"reportType": job.report_type, "reportVersion": "v1"},
            body=_range_body(job),
        )
    except (wm.NotReady, wm.NotSent):
        # 确定没发出（交出请求之前就失败，或执行前拒绝）：把下单标记还原，
        # 否则要白等一小时才能再下单；也不记 SUBMIT_UNKNOWN（导师回复 33）
        job.last_post_at = previous_post
        job.submit_attempts = previous_attempts
        job.walmart_status = previous_status
        job.submission_ref = previous_ref
        session.commit()
        raise
    except wm.RemoteFailure as exc:
        if str(exc) in {
            "WFS_REPORT_REMOTE_WRITE_PAYLOAD_CHANGED",
            "WFS_REPORT_REMOTE_LEDGER_KEY_REUSED",
        }:
            _finish(job, "failed", now, str(exc))
            return "failed"
        if str(exc) == "WFS_REPORT_REMOTE_WRITE_PENDING_REVIEW":
            if job.submission_ref and receipt.ledger_status(session, job) not in {
                "unknown",
                "attempting",
                "ok",
            }:
                job.submission_ref = previous_ref
                job.last_post_at = previous_post
                job.submit_attempts = previous_attempts
                job.walmart_status = previous_status
            job.next_action_at = now + SLOW_POLL
            job.error_code = "WFS_REPORT_SUBMIT_PENDING_REVIEW"
            return "pending_review"
        if str(exc) == "WFS_REPORT_REMOTE_WRITE_ALREADY_DONE":
            job.next_action_at = now + SLOW_POLL
            return "pending_review"
        raise
    except wm.RateLimited:
        # A received provider rate-limit response is not a transport timeout.
        job.next_action_at = ctx.now() + RATE_WAIT
        job.error_code = "WFS_REPORT_RATE_LIMITED"
        return "rate_limited"
    data = _data(posted)
    request_id = data.get("requestId")
    if not isinstance(request_id, str) or not wm.REQUEST_ID_RE.fullmatch(request_id):
        raise wm.RemoteFailure("WFS_REPORT_NO_REQUEST_ID")
    status = str(data.get("requestStatus") or "RECEIVED").upper()
    _mark_submitted(job, request_id, status, now, ctx.now())
    return "submitted"


def _poll(session: Session, job: WalmartWfsReportJob, ctx: StepContext) -> str:
    try:
        result = _call(
            session, ctx, job, "report_request_status_get", params={"requestId": job.request_id}
        )
    except wm.RateLimited:
        job.next_action_at = ctx.now() + SLOW_POLL
        return "rate_limited"
    now = ctx.now()
    status = str(_data(result).get("requestStatus") or "").upper()
    data = _data(result)
    if (
        data.get("requestId", job.request_id) != job.request_id
        or data.get("reportType", job.report_type) != job.report_type
        or data.get("storeCode", job.store_code) != job.store_code
        or str(data.get("storeId", job.store_id)) != job.store_id
    ):
        raise wm.RemoteFailure("WFS_REPORT_RECEIPT_UNVERIFIED")
    if job.submission_ref:
        receipt.verify_receipt(session, job, _data(result), _range_body(job))
    job.polls += 1
    job.error_code = None
    job.walmart_status = status[:32] or None
    job.remote_failures = 0
    job.updated_at = now
    if status == READY:
        job.next_action_at = now
        return "ready"
    if status in WALMART_FAILED:
        _finish(job, "failed", now, "WFS_REPORT_WALMART_ERROR")
        return "failed"
    age = now - (job.submitted_at or now)
    if job.report_type == STORAGE and age >= STORAGE_LIMIT and status in {"RECEIVED", "INPROGRESS"}:
        if job.submit_attempts >= MAX_SUBMITS:
            _finish(job, "failed", now, "WFS_REPORT_NOT_GENERATED")
            return "failed"
        # Preserve the task center job link and the per-store POST window.
        job.warnings = [
            *(job.warnings or []),
            {
                "expired_request": job.request_id,
                "failed_at": now.isoformat(),
                "text": "仓储费报表等待满一小时仍未生成，本次申请失败，重新申请",
                "known": True,
            },
        ]
        job.status = "queued"
        job.error_code = "WFS_REPORT_NOT_GENERATED"
        job.request_id = job.submission_ref = job.walmart_status = job.submitted_at = None
        job.next_action_at = now
        return "generation_retry"
    if age >= GENERATION_LIMIT:
        _finish(job, "failed", now, "WFS_REPORT_NOT_GENERATED")
        return "failed"
    job.next_action_at = now + (FAST_POLL if age < FAST_POLL_FOR else SLOW_POLL)
    if job.report_type == STORAGE and age < STORAGE_LIMIT:
        job.next_action_at = min(job.next_action_at, now + (STORAGE_LIMIT - age))
    return "pending"


def _download(session: Session, job: WalmartWfsReportJob, ctx: StepContext) -> str:
    try:
        result = _call(session, ctx, job, "report_download", params={"requestId": job.request_id})
    except wm.RateLimited:
        job.next_action_at = ctx.now() + SLOW_POLL
        return "rate_limited"
    blob = getattr(result, "zip_bytes", None)
    if not isinstance(blob, bytes | bytearray) or not blob:
        raise wm.RemoteFailure("WFS_REPORT_DOWNLOAD_EMPTY")
    job.remote_failures = 0
    return import_report(session, job, bytes(blob), ctx)


def import_report(session: Session, job: WalmartWfsReportJob, blob: bytes, ctx: StepContext) -> str:
    """下载后：拆 ZIP → 个人信息检查 → 仓储费天数核对 → 走现有导入。"""
    now = ctx.now()
    name = f"{job.report_type}_{job.store_id}_{job.period_start:%Y%m%d}_{job.period_end:%Y%m%d}.zip"
    try:
        files = expand_upload(name, blob)
    except ParseError:
        return _import_failure(job, "WFS_REPORT_BAD_ZIP", now)
    hits = sorted({column for _, content in files for column in pii.scan(content)})
    if hits:
        # 不存原件、不导入，只记列名；定时和按钮都不自动重排
        job.warnings = [
            *receipt.timed_out(job),
            {"text": "疑似个人信息列：" + "、".join(hits)[:400], "known": False},
        ]
        _finish(job, "pii_blocked", now, "WFS_REPORT_PII_BLOCKED")
        return "pii_blocked"
    if job.report_type == STORAGE:
        from app.modules.wfs_fees.report_sync.storage_periods import check_boundary, loaded_state
        from app.modules.wfs_fees.service import lock_store

        lock_store(session, job.store_id)
        state = loaded_state(session, job.store_id, job.period_start, job.period_end)
        if state != "missing":
            if state == "covered":
                _finish(job, "imported", now)
            else:
                _finish(job, "failed", now, "WFS_STORAGE_PERIOD_OVERLAP")
            return job.status
        mismatch: list[str] = []
        total = Decimal(0)
        parsed_files = 0
        for _, content in files:
            try:
                report = parse(
                    content,
                    fee_source=FEE_SOURCE_STORAGE,
                    period_start=job.period_start,
                    period_end=job.period_end,
                )
            except ParseError:
                continue  # 交给导入拒收，原因原样给财务
            if (report.period_start, report.period_end) != (job.period_start, job.period_end):
                mismatch.append("仓储原件起止日期与申请不符，未导入")
            mismatch.extend(storage_days_check(report))
            total += sum((line.amount_usd for line in report.lines), Decimal(0))
            parsed_files += 1
        if not mismatch and parsed_files == len(files) and files:
            mismatch.extend(
                check_boundary(
                    session,
                    job.store_id,
                    job.period_start,
                    job.period_end,
                    now.astimezone(ZoneInfo("America/Los_Angeles")).date(),
                    total,
                )
            )
        if mismatch:
            job.warnings = receipt.timed_out(job) + warning_entries(mismatch)
            _finish(job, "failed", now, "WFS_STORAGE_DAYS_MISMATCH")
            return "failed"
    service = ctx.service_factory(session)
    job_id = job.id
    results = [
        service.upload(
            file_name=file_name,
            content=content,
            actor=ACTOR,
            request_id=None,
            store_id=job.store_id,
            period_start=job.period_start,
            period_end=job.period_end,
            origin="sync",
            sync_run_id=job_id,
            # 结算报表一律存原件（_fulfillment_base 要读里面的配送费行，导师定前按「甲」）
            archive_when_no_new=job.report_type == SETTLEMENT,
        )
        for file_name, content in files
    ]
    # upload 自己会提交；任务行重新取一次再改
    job = session.get(WalmartWfsReportJob, job_id)
    assert job is not None
    now = ctx.now()
    job.file_ids = [str(r.file_id) for r in results]
    warnings = [w for r in results for w in r.warnings]
    rejected = [r for r in results if r.status == "rejected"]
    if rejected:
        warnings += [f"拒收：{r.reject_reason or ''}" for r in rejected]
        job.warnings = receipt.timed_out(job) + warning_entries(warnings)
        _finish(job, "failed", now, "WFS_REPORT_IMPORT_REJECTED")
        return "failed"
    job.warnings = receipt.timed_out(job) + warning_entries(warnings)
    job.import_failures = 0
    status = "empty" if all(r.status == "empty" for r in results) else "imported"
    _finish(job, status, now)
    from app.modules.wfs_fees.period_review import refresh

    session.flush()
    # 补拉完成只重核与任务范围相交的账期，避免同店无关历史账期被顺带初审。
    if job.report_type == SETTLEMENT:
        from app.modules.walmart_bills.models import WalmartBillPeriod as Bill

        keys = set(
            session.scalars(
                select(Bill.report_key).where(
                    Bill.source_account_ref == job.source_account_ref,
                    Bill.store_id == job.store_id,
                    Bill.period_start_date <= job.period_end,
                    Bill.period_end_date >= job.period_start,
                    Bill.status != "voided",
                )
            )
        )
        refresh(session, job.store_id, keys)
    return status


# ---------------------------------------------------------------- 评价加速器

REVIEW_MAX_PAGES: Final = 20


def _review(session: Session, job: WalmartWfsReportJob, ctx: StepContext) -> str:
    from app.modules.wfs_fees.report_sync.review_accelerator import collect, write_snapshots

    requests_made = 0

    def page(status: str, scroll_id: str) -> Any:
        nonlocal requests_made
        requests_made += 1
        return _call(
            session,
            ctx,
            job,
            "review_accelerator_items",
            params={"scrollId": scroll_id},
            body={"filter": {"itemStatus": status, "dateRange": ctx.review_date_range}},
        )

    try:
        items = collect(page, ctx.review_statuses, max_pages=REVIEW_MAX_PAGES)
    except wm.SellerNotEnrolled:
        # 后续状态也会重置游标为 *，不得把部分成功的响应当作整店未开通。
        if requests_made != 1:
            raise
        _finish(job, "empty", ctx.now(), SELLER_NOT_ENROLLED)
        return "empty"
    except wm.RateLimited:
        job.next_action_at = ctx.now() + RATE_WAIT
        return "rate_limited"
    writer = ctx.review_writer or write_snapshots
    now = ctx.now()
    written = writer(session, job, items, now, date_range=ctx.review_date_range)
    job.warnings = [{"text": f"快照 {written} 个商品", "known": True}]
    _finish(job, "imported" if written else "empty", now)
    return "imported" if written else "empty"
