"""财务页面「导出」的共用部分（Rocky 2026-12-14）。

规矩（features/finance/context/decisions.md 2026-12-14 第 3～5 条）：
- 按页面当前的筛选、搜索、排序导出全部行（不只当前页），列名、列序和页面一致；
- Excel：订单号 / ItemID 这类长数字写成文字，金额写成数字，时间按北京时间；
- 一次最多 EXPORT_MAX_ROWS（5 万）行，超过 422，提示先缩小筛选，不截断；
- 每个页面单独一个导出动作键（action:<模块>:<页面>:export），默认只给管理员；
- 每次导出（成功或失败）写一条审计事件（iam_audit_events，event_type = finance_export）：
  谁、哪个页面、筛选条件、行数；审计写不进去就不给文件。

xlsx 写法沿用订单审核导出（标准库流式写，不加依赖）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Final
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, get_request_id
from app.core.auth import Principal
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.settlement_profit.order_review.export import (
    BEIJING,
    EXPORT_MAX_ROWS,
    MONEY_STYLE,
    XLSX_MEDIA_TYPE,
    Column,
    beijing_time,
    write_xlsx,
)

__all__ = [
    "BEIJING",
    "EXPORT_MAX_ROWS",
    "ERR_EXPORT_TOO_LARGE",
    "MONEY_STYLE",
    "Column",
    "beijing_time",
    "export_xlsx",
    "too_large",
]

ERR_EXPORT_TOO_LARGE: Final = "EXPORT_TOO_LARGE"
AUDIT_EVENT: Final = "finance_export"


def too_large(total: int) -> ApiError:
    return ApiError(
        code=ERR_EXPORT_TOO_LARGE,
        status_code=422,
        message=f"符合条件的有 {total} 行，超过 {EXPORT_MAX_ROWS} 行，请先缩小筛选再导出",
        details={"total": total, "max_rows": EXPORT_MAX_ROWS},
    )


def _actor(principal: Principal) -> int:
    """审计要真实账号：user_id 是正整数（同产品报表导出的做法）。"""
    try:
        actor = int(principal.user_id)
    except (TypeError, ValueError):
        actor = 0
    if actor <= 0:
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403, message="请使用真实登录账号导出")
    return actor


def _audit(
    session: Session,
    request: Request,
    actor: int,
    page_key: str,
    data: Mapping[str, Any],
) -> None:
    RbacRepository(session).append_audit_event(
        actor_user_id=actor,
        event_type=AUDIT_EVENT,
        target_type="page",
        target_key=page_key,
        before=None,
        after=dict(data),
        request_id=get_request_id(request),
        request_ip=request.client.host if request.client else None,
        user_agent=request.headers.get("User-Agent"),
    )
    session.commit()


def filter_fingerprint(filters: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(filters, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def export_xlsx(
    *,
    session: Session,
    request: Request,
    principal: Principal,
    page_key: str,
    title: str,
    slug: str,
    filters: Mapping[str, Any],
    columns: Sequence[Column],
    load: Callable[[], tuple[int, Iterable[Any]]],
) -> Response:
    """统一的导出流程：取行（load 返回 (总行数, 行)，超过上限由 load 抛 too_large）→ 写 xlsx →
    写审计 → 返回文件。失败也写一条审计（status = failed）再把错误抛出去。"""
    actor = _actor(principal)
    evidence = {"filters": dict(filters), "filter_sha256": filter_fingerprint(filters)}
    try:
        total, rows = load()
        if total > EXPORT_MAX_ROWS:
            raise too_large(total)
        content = write_xlsx(title, columns, rows)
    except Exception as exc:
        session.rollback()
        code = exc.code if isinstance(exc, ApiError) else type(exc).__name__
        _audit(session, request, actor, page_key, {**evidence, "status": "failed", "error": code})
        raise
    stamp = datetime.now(BEIJING).strftime("%Y%m%d_%H%M")
    filename = f"{title}_{stamp}.xlsx"
    _audit(
        session,
        request,
        actor,
        page_key,
        {**evidence, "status": "success", "rows": total, "file": filename, "bytes": len(content)},
    )
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"{slug}-{stamp}.xlsx\"; filename*=UTF-8''{quote(filename)}"
            ),
            "X-Export-Rows": str(total),
        },
    )
