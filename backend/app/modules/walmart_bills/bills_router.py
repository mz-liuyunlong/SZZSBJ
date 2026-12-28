"""Scoped reconciliation view and audited downloads of unchanged official files."""

from collections import Counter
from datetime import date
from decimal import Decimal
from io import BytesIO
from typing import Annotated, Any
from zipfile import ZipFile

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, SuccessEnvelope, get_request_id, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_permission
from app.db.session import get_db_session
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.walmart_bills import official_files as files
from app.modules.walmart_bills.bill_schedule import ScheduleBoard, read_schedules
from app.modules.walmart_bills.models import WalmartBillPeriod as Period

VIEW = "page:finance:settlement-bills:view"
DOWNLOAD = "action:finance:settlement-bills:download"
SENSITIVE = "field:finance:settlement-bills:original"
router = APIRouter(prefix="/api/finance/settlement-bills", tags=["Finance Settlement Bills"])
DB = Annotated[Session, Depends(get_db_session)]
Reader = Annotated[Principal, Depends(require_permission(VIEW))]


class Key(BaseModel):
    store: str = Field(pattern="^[0-9]{1,32}$")
    day: date


class Batch(BaseModel):
    items: list[Key] = Field(min_length=1, max_length=100)


class Bill(Key):
    name: str
    currency: str | None
    start: date | None = None
    end: date | None = None
    official: Decimal | None
    lingxing: Decimal | None
    difference: Decimal | None
    complete: bool = False
    duplicate: bool = False
    available: bool = False
    fees: dict[str, str] = {}
    accounts: dict[str, Decimal] = {}
    count: int = 0
    official_net_gap: Decimal | None = None
    official_count: int | None = None
    official_types: dict[str, Decimal] = {}
    key: str


class Board(BaseModel):
    items: list[Bill]
    can_download: bool
    schedules: ScheduleBoard | None = None
    has_scope: bool = True


def allowed(db: Session, user: Principal) -> set[str] | None:
    if user.is_super_admin and user.user_id.isdecimal() and int(user.user_id) > 0:
        return None
    if not user.user_id.isdecimal():
        return set()
    repo = RbacRepository(db)
    if not {"primary", "*"}.intersection(
        repo.resolve_user_data_scope(user_id=int(user.user_id), scope_type="source_account")
    ):
        return set()
    values = repo.resolve_user_data_scope(user_id=int(user.user_id), scope_type="finance_store")
    return None if "*" in values else {v for v in values if v.isdecimal()}


def can_download(user: Principal) -> bool:
    return user.user_id.isdecimal() and all(
        has_permission(user, k) for k in (VIEW, DOWNLOAD, SENSITIVE)
    )


def board(db: Session, user: Principal) -> Board:
    scope = allowed(db, user)
    query = select(Period).where(Period.source_account_ref == "primary", Period.status != "voided")
    if scope is not None:
        query = query.where(Period.store_id.in_(scope))
    periods = db.scalars(query).all()
    index = files.catalog(files.directory(), scope)
    reports = files.report_catalog(files.directory(), scope)
    evidence = {k: x.details for k, x in reports.items()}
    evidence.update({k: f.details for k, f in index.items() if f.details is not None})
    names = {p.store_id: p.store_name for p in periods if p.store_name}
    pairs = Counter((p.store_id, p.report_date) for p in periods)
    items = []
    for p in periods:
        pair = (p.store_id, p.report_date)
        file = index.get(pair)
        duplicate = pairs[pair] > 1
        usable = bool(
            file
            and not duplicate
            and file.currency == p.currency_code
            and p.walmart_total_payable in (None, file.total)
        )
        detail = evidence.get(pair)
        if detail and (
            duplicate
            or p.currency_code != detail.currency
            or p.walmart_total_payable not in (None, detail.total)
        ):
            detail = None
        official = (
            p.walmart_total_payable
            if p.walmart_total_payable is not None
            else detail.total
            if detail
            else file.total
            if file and usable
            else None
        )
        complete = p.walmart_total_payable is not None and p.walmart_account_rows_complete
        accounts: dict[str, Decimal] = {}
        if complete:
            for line in p.walmart_account_rows:
                kind = str(line.get("Transaction Type") or "其他")
                amount = Decimal(str(line.get("Amount") or 0).replace(",", ""))
                accounts[kind] = accounts.get(kind, Decimal(0)) + amount
        if detail is not None:
            accounts = detail.accounts
            complete = True
        items.append(
            Bill(
                store=p.store_id,
                official_net_gap=detail.net_gap if detail else None,
                official_count=detail.transactions if detail else None,
                official_types=detail.types if detail else {},
                day=p.report_date,
                name=p.store_name or p.store_id,
                currency=p.currency_code,
                start=p.walmart_period_start_date
                or (detail.start if detail else None)
                or p.period_start_date,
                end=p.walmart_period_end_date
                or (detail.end if detail else None)
                or p.period_end_date,
                official=official,
                lingxing=p.amount_sum,
                difference=official - p.amount_sum
                if official is not None and not duplicate
                else None,
                available=usable,
                complete=complete,
                duplicate=duplicate,
                fees=p.amounts_by_type,
                accounts=accounts,
                count=p.line_count,
                key=p.store_id + "-" + p.report_key,
            )
        )
    for pair, item in {**reports, **index}.items():
        if pair not in pairs:
            items.append(
                Bill(
                    store=item.store,
                    name=names.get(item.store) or item.code,
                    day=item.day,
                    currency=item.details.currency
                    if item.details
                    else getattr(item, "currency", None),
                    official=item.details.total if item.details else getattr(item, "total", None),
                    start=item.details.start if item.details else None,
                    end=item.details.end if item.details else None,
                    official_net_gap=item.details.net_gap if item.details else None,
                    official_count=item.details.transactions if item.details else None,
                    official_types=item.details.types if item.details else {},
                    accounts=item.details.accounts if item.details else {},
                    complete=item.details is not None,
                    lingxing=None,
                    difference=None,
                    available=pair in index,
                    key=item.store + "-" + item.day.isoformat(),
                )
            )
    return Board(
        items=sorted(items, key=lambda b: (-b.day.toordinal(), b.name)),
        can_download=can_download(user),
        schedules=read_schedules(db) if scope is None or scope else None,
        has_scope=scope is None or bool(scope),
    )


@router.get("", summary="按授权店铺读取结算账单及双来源差额")
def list_bills(request: Request, db: DB, user: Reader) -> SuccessEnvelope[Board, None]:
    return success_response(request, data=board(db, user))


@router.post(
    "/download",
    summary="按店铺及账单日打包官方原件",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
def download(request: Request, db: DB, user: Reader, batch: Batch) -> Response:
    if not can_download(user):
        raise ApiError(code=ErrorCode.FORBIDDEN, status_code=403)
    pairs = {(k.store, k.day) for k in batch.items}
    if len(pairs) != len(batch.items):
        raise ApiError(code="BILL_DUPLICATE", status_code=422, message="请勿重复选择同一期")
    permitted = {(b.store, b.day) for b in board(db, user).items if b.available}
    root = files.directory()
    if not root or not pairs <= permitted:
        raise ApiError(
            code="BILL_UNAVAILABLE", status_code=409, message="原件不可用或不在授权范围，请刷新"
        )
    index = files.catalog(root, {s for s, _ in pairs})
    buf = BytesIO()
    audit: list[dict[str, Any]] = []
    try:
        with ZipFile(buf, "w") as z:
            for pair in sorted(pairs):
                item = index[pair]
                data = item.read(root)
                if buf.tell() + len(data) > 96 * 1024 * 1024:
                    raise ApiError(
                        code="BILL_BATCH_SIZE", status_code=413, message="超过 96 MB，请分批下载"
                    )
                z.writestr(f"{item.code}/{item.day.isoformat()}.{item.suffix}", data)
                audit.append(
                    {"store": item.store, "day": item.day.isoformat(), "sha256": item.digest}
                )
    except (OSError, ValueError, KeyError) as exc:
        raise ApiError(
            code="BILL_FILE_CHANGED", status_code=409, message="原件校验失败，请重新归档"
        ) from exc
    RbacRepository(db).append_audit_event(
        actor_user_id=int(user.user_id),
        event_type="settlement.original.download",
        target_type="finance",
        target_key="settlement-bills",
        before=None,
        after={"files": audit},
        request_id=get_request_id(request),
        request_ip=None,
        user_agent=None,
    )
    db.commit()
    return Response(
        buf.getvalue(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": 'attachment; filename="Walmart-Settlement.zip"',
            "Cache-Control": "private, no-store",
        },
    )
