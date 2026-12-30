"""WFS fees: page, field, action and store are checked independently."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Final
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, get_request_id, success_response
from app.core.auth import Principal
from app.core.config import get_settings
from app.core.permissions import require_permission
from app.db.session import get_db_session
from app.modules.wfs_fees import amount_edits, period_read, period_review, reader
from app.modules.wfs_fees.models import WalmartWfsFeeLine
from app.modules.wfs_fees.parsing import ParseError, expand_upload
from app.modules.wfs_fees.report_sync import backfill
from app.modules.wfs_fees.report_sync import page as report_page
from app.modules.wfs_fees.schemas import (
    WfsFeeAdjustRequest,
    WfsFeeCheckListData,
    WfsFeeCheckRead,
    WfsFeeFileListData,
    WfsFeeImportData,
    WfsFeeImportListData,
    WfsFeeLineListData,
    WfsFeeLineRead,
    WfsFeePeriodListData,
    WfsFeeSummaryData,
    WfsFeeTypeRead,
    WfsFeeVerifyRequest,
    WfsReportJobListData,
    WfsReportSyncStatus,
)
from app.modules.wfs_fees.service import SOURCE_REF, WfsFeeError, WfsFeeService

READ_PERMISSION: Final = "page:finance:wfs-fees:view"
IMPORT_PERMISSION: Final = "action:finance:wfs-fees:import"
ADJUST_PERMISSION: Final = "action:finance:wfs-fees:adjust"
SYNC_PERMISSION: Final = "action:finance:wfs-fees:sync"
ERR_EMPTY_UPLOAD: Final = "WFS_FEE_EMPTY_UPLOAD"
ERR_TOO_LARGE: Final = "WFS_FEE_UPLOAD_TOO_LARGE"
ERR_BAD_ZIP: Final = "WFS_FEE_BAD_ZIP"
MAX_UPLOAD_BYTES: Final = 16 * 1024 * 1024

router = APIRouter(prefix="/api/finance/wfs-fees", tags=["Finance WFS Fees"])

db_session = Annotated[Session, Depends(get_db_session)]
viewer = Annotated[Principal, Depends(require_permission(READ_PERMISSION))]
importer = Annotated[Principal, Depends(require_permission(IMPORT_PERMISSION))]
verifier = Annotated[Principal, Depends(require_permission("action:finance:wfs-fees:check-verify"))]
adjuster = Annotated[Principal, Depends(require_permission(ADJUST_PERMISSION))]
syncer = Annotated[Principal, Depends(require_permission(SYNC_PERMISSION))]

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    404: {"model": ErrorEnvelope},
    409: {"model": ErrorEnvelope},
    413: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
    503: {"model": ErrorEnvelope},
}


def _api_error(exc: WfsFeeError) -> ApiError:
    return ApiError(code=exc.code, status_code=exc.status_code, message=exc.message)


async def _read_limited_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        raise ApiError(code=ERR_TOO_LARGE, status_code=413, message="文件超过 16MB")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_UPLOAD_BYTES:
            raise ApiError(code=ERR_TOO_LARGE, status_code=413, message="文件超过 16MB")
        chunks.append(chunk)
    return b"".join(chunks)


@router.get(
    "/fee-types",
    responses=ERRORS,
    operation_id="listFinanceWfsFeeTypes",
    summary="费用类型（中英文、来源）",
)
def list_fee_types(request: Request, _: viewer) -> SuccessEnvelope[list[WfsFeeTypeRead], None]:
    return success_response(request, data=reader.fee_types())


@router.get(
    "/periods",
    responses=ERRORS,
    operation_id="listFinanceWfsFeePeriods",
    summary="店铺 × 账单期（领星账单），做筛选用",
)
def list_periods(
    request: Request, session: db_session, principal: viewer
) -> SuccessEnvelope[WfsFeePeriodListData, None]:
    return success_response(
        request,
        data=WfsFeePeriodListData(
            items=reader.list_periods(
                session, SOURCE_REF, period_read.allowed_stores(session, principal, [])
            )
        ),
    )


def _scoped_csv(session: Session, actor: Principal, requested: str | None) -> str | None:
    stores = period_read.allowed_stores(session, actor, requested.split(",") if requested else [])
    return ",".join(stores) if stores is not None else None


@router.get(
    "/periods/reconciliation",
    responses=ERRORS,
    operation_id="reconcileFinanceWfsPeriods",
    summary="按店铺与账期核对 WFS 账单及报表，含分类与未归期异常",
)
def reconcile_periods(
    request: Request,
    session: db_session,
    principal: viewer,
    store_id: Annotated[list[str] | None, Query(max_length=100)] = None,
    report_key: Annotated[list[str] | None, Query(max_length=500)] = None,
    period: Annotated[list[str] | None, Query(max_length=500)] = None,
    month: Annotated[str | None, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")] = None,
    status: period_read.Status | None = None,
    review_status: Annotated[str | None, Query(max_length=32)] = None,
    finalizable: bool = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> SuccessEnvelope[period_read.PeriodPage, period_read.PeriodMeta]:
    pairs: set[tuple[str, str]] = set()
    for token in period or []:
        sid, _, key = token.partition("|")
        if not sid.isdecimal() or not key or len(key) > 64 or report_key:
            raise ApiError(code="INVALID_PERIOD", status_code=422)
        pairs.add((sid, key))
    stores = period_read.allowed_stores(session, principal, store_id or [])
    if stores is not None and any(sid not in stores for sid, _ in pairs):
        raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
    data = period_read.read_periods(
        session,
        stores=stores,
        keys=report_key or [key for _, key in pairs],
        pairs=pairs,
        month=month,
        status=status,
        page=1 if finalizable or review_status else page,
        page_size=2**31 - 1 if finalizable or review_status else page_size,
    )
    rules = period_review.active_rules(session)
    for p in data.items:
        period_review.annotate(session, p, rules, principal)
    if finalizable or review_status:
        items = [
            p
            for p in data.items
            if (not finalizable or p.can_finalize)
            and (not review_status or p.review_status == review_status)
        ]
        data.total = len(items)
        data.page = page
        data.page_size = page_size
        data.items = items[(page - 1) * page_size : page * page_size]
    from app.modules.wfs_fees.cross_period import annotate_cross_period

    annotate_cross_period(session, data.items)
    return success_response(request, data=data, meta=period_read.PeriodMeta())


@router.post(
    "/periods/review",
    responses=ERRORS,
    operation_id="reviewFinanceWfsPeriods",
    summary="批量初审、终审、退回或撤销 WFS 账期",
)
def review_periods(
    request: Request,
    session: db_session,
    principal: viewer,
    body: period_review.Command,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[list[period_review.Outcome], None]:
    return success_response(request, data=period_review.submit(session, principal, body, key))


@router.get(
    "/periods/history",
    responses=ERRORS,
    operation_id="historyFinanceWfsPeriods",
    summary="WFS 账期审批历史",
)
def review_history(
    request: Request, session: db_session, principal: viewer, store_id: str, report_key: str
) -> SuccessEnvelope[list[period_review.History], None]:
    return success_response(
        request, data=period_review.history(session, principal, store_id, report_key)
    )


def line_filter(
    session: db_session,
    principal: viewer,
    unassigned: bool = False,
    store_id: Annotated[str | None, Query(pattern=r"^[0-9]+(,[0-9]+)*$", max_length=600)] = None,
    report_key: Annotated[str | None, Query(max_length=2000)] = None,
    fee_type: Annotated[str | None, Query(max_length=600)] = None,
    fee_source: Annotated[
        str | None, Query(pattern=r"^(settlement|storage|inbound)(,(settlement|storage|inbound))*$")
    ] = None,
    attribution: Annotated[
        str | None, Query(max_length=120, pattern=r"^[a-z_]+(,[a-z_]+)*$")
    ] = None,
    split: Annotated[str | None, Query(pattern=r"^(yes|no)(,(yes|no))?$")] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: Annotated[str | None, Query(max_length=64)] = None,
    include_missing: bool = False,
) -> reader.LineFilter:
    """明细和合计共用的筛选；都可逗号分隔多选（Rocky 11-13）。split = 有 / 无分摊。"""
    return reader.LineFilter(
        store_id=_scoped_csv(session, principal, store_id),
        unassigned=unassigned,
        report_key=report_key,
        fee_type=fee_type,
        fee_source=fee_source,
        attribution=attribution,
        date_from=date_from,
        date_to=date_to,
        q=q,
        include_missing=include_missing,
        split=split,
    )


filters = Annotated[reader.LineFilter, Depends(line_filter)]


@router.get(
    "/lines",
    responses=ERRORS,
    operation_id="listFinanceWfsFeeLines",
    summary="费用明细（原行带分摊子行），新到旧",
)
def list_lines(
    request: Request,
    session: db_session,
    _: viewer,
    f: filters,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=reader.MAX_PAGE_SIZE)] = 50,
) -> SuccessEnvelope[WfsFeeLineListData, None]:
    items, total = reader.list_lines(session, f, page=page, page_size=page_size)
    return success_response(
        request, data=WfsFeeLineListData(items=items, total=total, page=page, page_size=page_size)
    )


@router.get(
    "/summary",
    responses=ERRORS,
    operation_id="summarizeFinanceWfsFees",
    summary="店铺 × 账单期 × 费用类型 合计（筛选与明细相同）",
)
def summarize(
    request: Request, session: db_session, _: viewer, f: filters
) -> SuccessEnvelope[WfsFeeSummaryData, None]:
    items, total = reader.summary(session, f)
    quantity = reader.total_quantity(session, f)
    return success_response(
        request,
        data=WfsFeeSummaryData(
            items=items,
            total_amount_usd=f"{total:.4f}",
            total_quantity=f"{quantity:.4f}",
            by_attribution=reader.attribution_totals(session, f),
        ),
    )


@router.get(
    "/checks",
    responses=ERRORS,
    operation_id="listFinanceWfsFeeChecks",
    summary="和领星账单的核对结果",
)
def list_checks(
    request: Request,
    session: db_session,
    principal: viewer,
    store_id: Annotated[str | None, Query(pattern=r"^[0-9]+(,[0-9]+)*$", max_length=600)] = None,
    report_key: Annotated[str | None, Query(max_length=2000)] = None,
    only_problem: bool = True,
) -> SuccessEnvelope[WfsFeeCheckListData, None]:
    return success_response(
        request,
        data=WfsFeeCheckListData(
            items=reader.list_checks(
                session,
                store_id=_scoped_csv(session, principal, store_id),
                report_key=report_key,
                only_problem=only_problem,
            )
        ),
    )


@router.get(
    "/files",
    responses=ERRORS,
    operation_id="listFinanceWfsFeeFiles",
    summary="导入 / 同步过的报表文件记录",
)
def list_files(
    request: Request,
    session: db_session,
    principal: viewer,
    store_id: Annotated[str | None, Query(pattern=r"^[0-9]+(,[0-9]+)*$", max_length=600)] = None,
    fee_source: Annotated[
        str | None, Query(pattern=r"^(settlement|storage|inbound)(,(settlement|storage|inbound))*$")
    ] = None,
) -> SuccessEnvelope[WfsFeeFileListData, None]:
    return success_response(
        request,
        data=WfsFeeFileListData(
            items=reader.list_files(
                session, store_id=_scoped_csv(session, principal, store_id), fee_source=fee_source
            )
        ),
    )


@router.post(
    "/imports",
    responses=ERRORS,
    operation_id="uploadFinanceWfsFeeReport",
    summary="上传一份报表（仅入库运输 CSV，或卖家后台 ZIP）；多文件 = 多次调用",
)
async def upload_report(
    request: Request,
    session: db_session,
    principal: importer,
    _: viewer,
    file_name: Annotated[str | None, Header(alias="X-File-Name")] = None,
    store_id: Annotated[str | None, Header(alias="X-Store-Id", pattern=r"^[0-9]+$")] = None,
    period_start: Annotated[date | None, Header(alias="X-Period-Start")] = None,
    period_end: Annotated[date | None, Header(alias="X-Period-End")] = None,
) -> SuccessEnvelope[WfsFeeImportListData, None]:
    content = await _read_limited_body(request)
    if not content:
        raise ApiError(code=ERR_EMPTY_UPLOAD, status_code=422, message="文件不能为空")
    name = unquote(file_name or "未命名文件")[:200]
    try:
        parts = list(expand_upload(name, content))
    except ParseError as exc:
        raise ApiError(code=ERR_BAD_ZIP, status_code=422, message=str(exc)) from exc
    service = WfsFeeService(session, get_settings())
    allowed = period_read.allowed_stores(session, principal, [])
    # Check the entire archive before upload() can persist even a rejected file.
    resolved = [
        service.checked_upload_store(data, store_id, period_start, period_end, allowed)
        for _, data in parts
    ]
    items: list[WfsFeeImportData] = []
    try:
        for (part_name, part), actual in zip(parts, resolved, strict=True):
            result = service.upload(
                inbound_only=True,
                file_name=part_name[:255],
                content=part,
                actor=principal.user_id,
                request_id=get_request_id(request),
                store_id=actual,
                period_start=period_start,
                period_end=period_end,
            )
            items.append(WfsFeeImportData(**result.__dict__))
    except WfsFeeError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=WfsFeeImportListData(items=items))


@router.post(
    "/lines/{line_id}/adjust",
    responses=ERRORS,
    operation_id="adjustFinanceWfsFeeLine",
    summary="调整归属：改分摊 / 记公司（必填原因，留痕）",
)
def adjust_line(
    request: Request,
    session: db_session,
    principal: adjuster,
    _: viewer,
    line_id: UUID,
    body: WfsFeeAdjustRequest,
) -> SuccessEnvelope[WfsFeeLineRead, None]:
    stores = period_read.allowed_stores(session, principal, [])
    target = session.scalar(
        select(WalmartWfsFeeLine.store_id).where(
            WalmartWfsFeeLine.id == line_id, WalmartWfsFeeLine.source_account_ref == SOURCE_REF
        )
    )
    if target is None or (stores is not None and target not in stores):
        raise ApiError(code="WFS_FEE_LINE_NOT_FOUND", status_code=404)
    try:
        row = WfsFeeService(session, get_settings()).adjust(
            line_id,
            kind=body.kind,
            payload=body.payload,
            reason=body.reason,
            actor=principal.user_id,
            request_id=get_request_id(request),
        )
    except WfsFeeError as exc:
        raise _api_error(exc) from exc
    item = reader.get_line(session, row.id)
    assert item is not None
    return success_response(request, data=item)


@router.post(
    "/checks/verify",
    responses=ERRORS,
    operation_id="verifyFinanceWfsFeeCheck",
    summary="核对差异标已核实（必填原因）",
)
def verify_check(
    request: Request, session: db_session, principal: verifier, _: viewer, body: WfsFeeVerifyRequest
) -> SuccessEnvelope[WfsFeeCheckRead, None]:
    period_read.allowed_stores(session, principal, [body.store_id])
    try:
        check = WfsFeeService(session, get_settings()).verify_check(
            store_id=body.store_id,
            report_key=body.report_key,
            fee_type=body.fee_type,
            reason=body.reason,
            actor=principal.user_id,
        )
    except WfsFeeError as exc:
        raise _api_error(exc) from exc
    # 同一店铺 × 账单期下有多种费用类型：返回刚标的这一条（复审 P3）
    items = reader.list_checks(
        session, store_id=check.store_id, report_key=check.report_key, only_problem=False
    )
    return success_response(
        request, data=next(item for item in items if item.fee_type == check.fee_type)
    )


# ---------------------------------------------------------------- 自动拉取（WF-2）

LIST_PATTERN: Final = r"^[A-Z0-9_]+(,[A-Z0-9_]+)*$"


@router.post(
    "/lines/{line_id}/amount-preview",
    responses=ERRORS,
    operation_id="previewFinanceWfsAmount",
    summary="预览原行平账和分摊",
)
def preview_amount(
    request: Request,
    session: db_session,
    principal: viewer,
    line_id: UUID,
    body: amount_edits.Target,
) -> SuccessEnvelope[amount_edits.Preview, None]:
    return success_response(
        request, data=amount_edits.preview_for(session, principal, line_id, body)
    )


@router.post(
    "/lines/{line_id}/amount-edits",
    responses=ERRORS,
    operation_id="editFinanceWfsAmount",
    summary="确认平账或撤销当前平账",
)
def edit_amount(
    request: Request,
    session: db_session,
    principal: viewer,
    line_id: UUID,
    body: amount_edits.Confirm,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> SuccessEnvelope[amount_edits.Record, None]:
    data = amount_edits.save(session, principal, line_id, body, key, get_request_id(request))
    return success_response(request, data=data)


@router.get(
    "/lines/{line_id}/amount-edits",
    responses=ERRORS,
    operation_id="listFinanceWfsAmountEdits",
    summary="查看原行平账记录",
)
def amount_history(
    request: Request, session: db_session, principal: viewer, line_id: UUID
) -> SuccessEnvelope[list[amount_edits.Record], None]:
    return success_response(request, data=amount_edits.history(session, principal, line_id))


def _split(value: str | None) -> list[str] | None:
    return [part for part in value.split(",") if part] if value else None


@router.get(
    "/report-sync",
    responses=ERRORS,
    operation_id="getFinanceWfsReportSync",
    summary="自动拉取状态：能拉的店、现在拉会拉哪些、今天拉过跳过的、线路和失败提示",
)
def get_report_sync(
    request: Request, session: db_session, principal: viewer
) -> SuccessEnvelope[WfsReportSyncStatus, None]:
    allowed = period_read.allowed_stores(session, principal, [])
    data = report_page.sync_status(session, allowed_ids=allowed)
    return success_response(request, data=data)


@router.post(
    "/report-sync",
    status_code=202,
    responses=ERRORS,
    operation_id="startFinanceWfsReportSync",
    summary="立即拉取：一键全拉（不选店不选期，当天拉过的跳过；建任务中心手动运行）",
)
def post_report_sync(
    request: Request, session: db_session, principal: syncer, _: viewer
) -> SuccessEnvelope[WfsReportSyncStatus, None]:
    try:
        if period_read.allowed_stores(
            session, principal, []
        ) is not None or not backfill.full_pull_allowed(session, principal.user_id, SOURCE_REF):
            raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
        data = report_page.start_pull(
            session, actor=principal.user_id, request_id=get_request_id(request)
        )
    except WfsFeeError as exc:
        raise _api_error(exc) from exc
    return success_response(request, data=data)


@router.get(
    "/report-sync/jobs",
    responses=ERRORS,
    operation_id="listFinanceWfsReportJobs",
    summary="拉取记录：一店一类一段日期一行，新的在前",
)
def list_report_jobs(
    request: Request,
    session: db_session,
    principal: viewer,
    store_code: Annotated[str | None, Query(pattern=LIST_PATTERN, max_length=200)] = None,
    report_type: Annotated[str | None, Query(pattern=LIST_PATTERN, max_length=200)] = None,
    status: Annotated[str | None, Query(pattern=r"^[a-z_]+(,[a-z_]+)*$", max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=report_page.MAX_PAGE_SIZE)] = 50,
) -> SuccessEnvelope[WfsReportJobListData, None]:
    return success_response(
        request,
        data=report_page.list_jobs(
            session,
            allowed_ids=period_read.allowed_stores(session, principal, []),
            store_codes=_split(store_code),
            report_types=_split(report_type),
            statuses=_split(status),
            page=page,
            page_size=page_size,
        ),
    )
