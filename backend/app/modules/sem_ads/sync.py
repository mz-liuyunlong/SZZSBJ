"""沃尔玛 SEM 同步的取数和写库（PR-SEM-1，Rocky 2026-12-01）。任务编排在任务中心的处理器里
（integration_sync/handlers/walmart_sem_sync.py），这里不管运行记录。

走 V4 通用通道（call_walmart，和回款对账拉打款额同一条），生产不用改网关配置。
只允许 parsing 里这四个路径（path_allowed），全部只读（报表请求只是生成报表）。

- 扣费记录：每页 200 条翻到最后一页，接口每次返回全部历史（2026-12-01 实测最早到 2025-11）。
  按「店铺 + 扣费时间」upsert；全部拉齐（条数 = totalCount）才把本次没再返回的旧行记
  missing_since（不删）。
- 效果报表：提交时带日期范围（rowFilters），范围记在请求行上；下载后按「店铺 + 日期 + 广告活动 +
  商品 ID」upsert，这个范围内本次没再出现的旧行记 missing_since，范围外的不动；空报表什么都不改。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.sem_ads.models import (
    WalmartSemBillingRecord,
    WalmartSemPerformanceDaily,
    WalmartSemReportRequest,
)
from app.modules.sem_ads.parsing import (
    BILLING_PATH,
    MAX_BILLING_PAGES,
    REPORT_DOWNLOAD_PATH,
    REPORT_QUERY,
    REPORT_REQUEST_PATH,
    REPORT_STATUS_PATH,
    BillingRow,
    PerformanceReport,
    billing_body,
    parse_billing_page,
    parse_report_csv,
    read_report_csv,
    report_body,
    request_id_of,
    request_status_of,
)

SOURCE_REF: Final = "primary"
READY: Final = "READY"
FAILED_STATUSES: Final = frozenset({"ERROR", "FAILED"})
REQUEST_ID_PATTERN: Final = re.compile(r"[A-Za-z0-9-]{1,128}")

# 和 call_walmart 同形：store_code, method, path, query=, body=, response_kind=
# → 带 status_code / data / zip_bytes / provider_error 的结果
WalmartCall = Callable[..., Any]


class SemSyncError(RuntimeError):
    """args[0] 是稳定错误码。"""


def utc_now() -> datetime:
    return datetime.now(UTC)


def error_code(exc: BaseException) -> str:
    """稳定码（SemSyncError / SemParseError / GatewayRejected 的 args[0]）原样记；别的只记类名。"""
    text = str(exc.args[0]) if exc.args else ""
    if type(exc).__name__ in ("SemSyncError", "SemParseError", "GatewayRejected") and text:
        return text[:128]
    return type(exc).__name__


def path_allowed(path: str) -> bool:
    """只允许这四个路径；查状态的路径里请求号只能是字母、数字、短横线。"""
    if path in (BILLING_PATH, REPORT_REQUEST_PATH, REPORT_DOWNLOAD_PATH):
        return True
    prefix = REPORT_REQUEST_PATH + "/"
    return path.startswith(prefix) and REQUEST_ID_PATTERN.fullmatch(path[len(prefix) :]) is not None


def call(
    walmart: WalmartCall,
    store_code: str,
    method: str,
    path: str,
    *,
    query: Mapping[str, Any] | None = None,
    body: Any = None,
    response_kind: str = "json",
) -> Any:
    """非 2xx 抛 SemSyncError：429 → WALMART_SEM_RATE_LIMITED（实测同店同小时第二次提交报表就是
    429，沃尔玛码 REQUEST_THRESHOLD_VIOLATED），其他 → WALMART_SEM_HTTP_<码>。"""
    if not path_allowed(path):
        raise SemSyncError("WALMART_SEM_PATH_NOT_ALLOWED")
    result = walmart(
        store_code,
        method,
        path,
        query=dict(query) if query is not None else None,
        body=body,
        response_kind=response_kind,
    )
    code = getattr(result, "status_code", None)
    if code == 429:
        raise SemSyncError("WALMART_SEM_RATE_LIMITED")
    if not isinstance(code, int) or not 200 <= code < 300:
        raise SemSyncError(f"WALMART_SEM_HTTP_{code}")
    return result


@dataclass(slots=True)
class WriteCounts:
    rows: int = 0
    inserted: int = 0
    updated: int = 0
    missing: int = 0


# --------------------------------------------------------------------------- 扣费记录


@dataclass(slots=True)
class BillingFetch:
    rows: list[BillingRow]
    total_count: int

    @property
    def complete(self) -> bool:
        """拉齐 = 有行且行数等于接口给的总数（0 条不算拉齐：不当作"全部历史都没了"）。"""
        return bool(self.rows) and len(self.rows) == self.total_count


def fetch_billing(walmart: WalmartCall, store_code: str) -> BillingFetch:
    """翻完所有页。

    请求体 {"page": {"offset": 页码, "limit": 200}}（offset 实测是页码）。返回的页码和请求的
    不一致说明翻页参数不再生效，整店拒绝。扣费时间重复也拒绝（实测全量无重复）。
    是否拉齐由调用方看 complete：没拉齐不能算成功（#381 终审问题一）。"""
    rows: list[BillingRow] = []
    total_count = 0
    for page_no in range(MAX_BILLING_PAGES):
        result = call(walmart, store_code, "POST", BILLING_PATH, body=billing_body(page_no))
        page = parse_billing_page(result.data)
        if page.page_no != page_no:
            raise SemSyncError("WALMART_SEM_BILLING_PAGING_MISMATCH")
        total_count = page.total_count
        rows.extend(page.rows)
        if not page.rows or page_no + 1 >= page.total_pages:
            break
    else:
        raise SemSyncError("WALMART_SEM_BILLING_TOO_MANY_PAGES")
    if len({r.invoice_at for r in rows}) != len(rows):
        raise SemSyncError("WALMART_SEM_BILLING_DUPLICATE_ROW")
    return BillingFetch(rows=rows, total_count=total_count)


def has_billing(session: Session, *, store_id: str, source_ref: str = SOURCE_REF) -> bool:
    return (
        session.scalar(
            select(WalmartSemBillingRecord.id)
            .where(
                WalmartSemBillingRecord.source_account_ref == source_ref,
                WalmartSemBillingRecord.store_id == store_id,
            )
            .limit(1)
        )
        is not None
    )


def write_billing(
    session: Session,
    *,
    store_id: str,
    store_code: str,
    rows: list[BillingRow],
    complete: bool,
    now: datetime,
    source_ref: str = SOURCE_REF,
) -> WriteCounts:
    counts = WriteCounts(rows=len(rows))
    existing = {
        r.invoice_at: r
        for r in session.scalars(
            select(WalmartSemBillingRecord).where(
                WalmartSemBillingRecord.source_account_ref == source_ref,
                WalmartSemBillingRecord.store_id == store_id,
            )
        )
    }
    seen = set()
    for row in rows:
        seen.add(row.invoice_at)
        record = existing.get(row.invoice_at)
        if record is None:
            session.add(
                WalmartSemBillingRecord(
                    source_account_ref=source_ref,
                    store_id=store_id,
                    store_code=store_code,
                    invoice_at=row.invoice_at,
                    invoice_date=row.invoice_at.date(),
                    billing_date_from=row.billing_date_from,
                    billing_date_to=row.billing_date_to,
                    amount=row.amount,
                    kind=row.kind,
                    currency_code=row.currency_code,
                    status=row.status,
                    payment_mode=row.payment_mode,
                    row_hash=row.row_hash,
                    first_seen_at=now,
                    last_seen_at=now,
                )
            )
            counts.inserted += 1
            continue
        if record.row_hash != row.row_hash or record.missing_since is not None:
            record.billing_date_from = row.billing_date_from
            record.billing_date_to = row.billing_date_to
            record.amount = row.amount
            record.kind = row.kind
            record.currency_code = row.currency_code
            record.status = row.status
            record.payment_mode = row.payment_mode
            record.row_hash = row.row_hash
            record.missing_since = None
            counts.updated += 1
        record.store_code = store_code
        record.last_seen_at = now
    if complete:
        for invoice_at, record in existing.items():
            if invoice_at not in seen and record.missing_since is None:
                record.missing_since = now
                counts.missing += 1
    session.flush()
    return counts


# --------------------------------------------------------------------------- 效果报表


def latest_request(
    session: Session, *, store_id: str, source_ref: str = SOURCE_REF
) -> WalmartSemReportRequest | None:
    return session.scalars(
        select(WalmartSemReportRequest)
        .where(
            WalmartSemReportRequest.source_account_ref == source_ref,
            WalmartSemReportRequest.store_id == store_id,
        )
        .order_by(WalmartSemReportRequest.requested_at.desc())
        .limit(1)
        .with_for_update()
    ).first()


def submit_report(
    session: Session,
    walmart: WalmartCall,
    *,
    store_id: str,
    store_code: str,
    start: date,
    end: date,
    now: datetime,
    source_ref: str = SOURCE_REF,
) -> WalmartSemReportRequest:
    result = call(
        walmart,
        store_code,
        "POST",
        REPORT_REQUEST_PATH,
        query=REPORT_QUERY,
        body=report_body(start, end),
    )
    request_id = request_id_of(result.data)
    if request_id is None or REQUEST_ID_PATTERN.fullmatch(request_id) is None:
        raise SemSyncError("WALMART_SEM_REPORT_REQUEST_ID_INVALID")
    request = WalmartSemReportRequest(
        source_account_ref=source_ref,
        store_id=store_id,
        store_code=store_code,
        request_id=request_id,
        status="submitted",
        walmart_status=request_status_of(result.data),
        requested_at=now,
        data_start_date=start,
        data_end_date=end,
    )
    session.add(request)
    session.flush()
    return request


def check_report(
    walmart: WalmartCall, request: WalmartSemReportRequest, *, now: datetime
) -> str | None:
    """查一次状态，写回请求行（不提交）。返回沃尔玛状态：RECEIVED / INPROGRESS / READY / ERROR。"""
    path = REPORT_STATUS_PATH.format(request_id=request.request_id)
    result = call(walmart, request.store_code, "GET", path)
    status = request_status_of(result.data)
    request.walmart_status = status
    request.checked_at = now
    return status


def download_report(
    session: Session,
    walmart: WalmartCall,
    request: WalmartSemReportRequest,
    *,
    now: datetime,
) -> WriteCounts:
    """下载、解析、写入，并把请求行记为 downloaded。解析失败抛错、不写任何数据。"""
    result = call(
        walmart,
        request.store_code,
        "GET",
        REPORT_DOWNLOAD_PATH,
        query={"requestId": request.request_id},
        response_kind="zip",
    )
    raw = getattr(result, "zip_bytes", None)
    if not raw:
        raise SemSyncError("WALMART_SEM_REPORT_DOWNLOAD_EMPTY")
    report = parse_report_csv(read_report_csv(raw))
    if request.data_start_date is None or request.data_end_date is None:
        raise SemSyncError("WALMART_SEM_REPORT_RANGE_MISSING")
    outside = [
        r
        for r in report.rows
        if not request.data_start_date <= r.report_date <= request.data_end_date
    ]
    if outside:
        raise SemSyncError("WALMART_SEM_REPORT_OUT_OF_RANGE")
    # 空报表（"No Content found"）不当作"这段时间没有花费"去清已有数据，什么都不改
    counts = WriteCounts()
    if report.rows:
        counts = write_report(
            session,
            store_id=request.store_id,
            store_code=request.store_code,
            report=report,
            start=request.data_start_date,
            end=request.data_end_date,
            request_id=request.request_id,
            now=now,
            source_ref=request.source_account_ref,
        )
    request.status = "downloaded"
    request.finished_at = now
    request.row_count = len(report.rows)
    request.csv_sha256 = report.csv_sha256
    request.error = None
    session.flush()
    return counts


def write_report(
    session: Session,
    *,
    store_id: str,
    store_code: str,
    report: PerformanceReport,
    start: date,
    end: date,
    request_id: str | None,
    now: datetime,
    source_ref: str = SOURCE_REF,
) -> WriteCounts:
    from app.modules.integration_sync.data_pages_sem_source import lock_sem_mart

    lock_sem_mart(session, source_ref, end)
    counts = WriteCounts(rows=len(report.rows))
    existing = {
        (r.report_date, r.campaign_id, r.item_id): r
        for r in session.scalars(
            select(WalmartSemPerformanceDaily).where(
                WalmartSemPerformanceDaily.source_account_ref == source_ref,
                WalmartSemPerformanceDaily.store_id == store_id,
                WalmartSemPerformanceDaily.report_date.between(start, end),
            )
        )
    }
    seen = set()
    for row in report.rows:
        seen.add(row.key)
        record = existing.get(row.key)
        if record is None:
            session.add(
                WalmartSemPerformanceDaily(
                    source_account_ref=source_ref,
                    store_id=store_id,
                    store_code=store_code,
                    report_date=row.report_date,
                    campaign_id=row.campaign_id,
                    campaign_name=row.campaign_name,
                    sku=row.sku,
                    item_id=row.item_id,
                    impressions=row.impressions,
                    clicks=row.clicks,
                    ad_spend=row.ad_spend,
                    sales=row.sales,
                    report_request_id=request_id,
                    row_hash=row.row_hash,
                    first_seen_at=now,
                    last_seen_at=now,
                )
            )
            counts.inserted += 1
            continue
        if record.row_hash != row.row_hash or record.missing_since is not None:
            record.campaign_name = row.campaign_name
            record.sku = row.sku
            record.impressions = row.impressions
            record.clicks = row.clicks
            record.ad_spend = row.ad_spend
            record.sales = row.sales
            record.row_hash = row.row_hash
            record.missing_since = None
            counts.updated += 1
        record.store_code = store_code
        record.report_request_id = request_id
        record.last_seen_at = now
    for key, record in existing.items():
        if key not in seen and record.missing_since is None:
            record.missing_since = now
            counts.missing += 1
    session.flush()
    return counts


def production_call() -> WalmartCall:
    from app.integrations.walmart.generic_client import call_walmart

    return call_walmart


def production_store_codes(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    from app.integrations.walmart.gateway import reviewed_store_id_map

    return reviewed_store_id_map(environ)
