from collections import defaultdict
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import has_permission, require_permission
from app.db.session import get_db_session
from app.modules.data_pages.field_access import (
    ORDER_PROFIT_GROSS_PROFIT_PERMISSION,
    ORDER_PROFIT_MARGIN_PERMISSION,
)
from app.modules.data_pages.models import DailySalesItemDayMart as Mart
from app.modules.data_pages.order_profit_range_aggregation import _filtered_daily_sales_rows
from app.modules.data_pages.schemas import OrderProfitQuery
from app.modules.data_pages.service import OrderProfitService

from .performance_report import _key, _split, _totals
from .report_schemas import (
    Change,
    Currency,
    Options,
    Point,
    Rank,
    ReportData,
    ReportQuery,
    Store,
    TotalsRead,
)
from .report_scope import denied, own_keys, scopes, visible

PAGE = "page:sales:performance-report:view"
ALL = "action:sales:performance-report:view-all"
ORDER = "page:sales:order-profit:view"
PATH = "/api/sales/performance-report"
router = APIRouter(tags=["运营业绩报表"])


def change(current: Decimal | None, previous: Decimal | None) -> Decimal | None:
    if current is None or not previous:
        return None
    return (current - previous) / abs(previous) * 100


def usd_report(days: dict[date, list[Mart]], start: date, profit: bool, margin: bool) -> Currency:
    def totals(rows: list[Mart]) -> TotalsRead:
        value = _totals(rows, "USD", profit, margin)
        warnings = []
        if value.profit_warning:
            warnings.append(value.profit_warning)
        for key, label in (
            ("incomplete_cost", "成本不完整"),
            ("currency", "缺少币种"),
            ("currency_mismatch", "币种不一致"),
            ("sales_amount", "缺少销售额"),
        ):
            if count := value.missing.get(key):
                warnings.append(f"{count} 行{label}")
        for field, label in (("store_id", "店铺"), ("owner_ref", "负责人")):
            if count := sum(not _key(getattr(row, field)) for row in rows):
                warnings.append(f"{count} 行未归属{label}")
        return TotalsRead(**asdict(value), warnings=warnings)

    now = [row for d, rows in days.items() if d >= start for row in rows]
    before = [row for d, rows in days.items() if d < start for row in rows]
    current = totals(now) if now else None
    previous = totals(before) if before else None

    def ranking(field: str) -> list[Rank]:
        groups = defaultdict(list)
        for row in now:
            groups[_key(getattr(row, field))].append(row)
        values = [(key, totals(rows)) for key, rows in groups.items()]
        values.sort(
            key=lambda pair: (pair[1].sales is None, -(pair[1].sales or Decimal(0)), pair[0] or "")
        )
        return [Rank(rank=i, key=key, totals=value) for i, (key, value) in enumerate(values, 1)]

    def comparable(total: TotalsRead | None, rows: list[Mart], key: str) -> Decimal | None:
        # Page totals can be zero even when every input is absent. A measured
        # zero, including offsetting amounts, remains a valid current value.
        value = getattr(total, key, None)
        if value is None:
            return None
        fields = {
            "sales": ("sales_amount",),
            "order_profit": ("gross_profit_amount",),
            "ads_including_sem": ("ad_spend_amount", "sem_ad_spend_amount"),
        }[key]
        return value if any(getattr(r, f) is not None for r in rows for f in fields) else None

    return Currency(
        currency_code="USD",
        current=current,
        previous=previous,
        change_pct=Change(
            **{
                key: change(comparable(current, now, key), comparable(previous, before, key))
                for key in ("sales", "order_profit", "ads_including_sem")
            }
        ),
        trend=[Point(date_la=d, totals=totals(days[d])) for d in sorted(days) if d >= start],
        stores=ranking("store_id"),
        owners=ranking("owner_ref"),
    )


def report(session: Session, user: Principal, q: ReportQuery) -> ReportData:
    require_permission(PAGE)(user)
    require_permission(ORDER)(user)
    view_all = has_permission(user, ALL)
    if not view_all and q.owner_ref is not None:
        raise denied()
    accounts, stores = scopes(session, user)
    own = None if view_all else own_keys(session, accounts, int(user.user_id))
    profit = has_permission(user, ORDER_PROFIT_GROSS_PROFIT_PERMISSION)
    margin = profit and has_permission(user, ORDER_PROFIT_MARGIN_PERMISSION)
    first, last = q.previous()
    rows = _filtered_daily_sales_rows(
        OrderProfitService(session),
        query=OrderProfitQuery(start_date=first, end_date=q.end_date_la),
        account_refs=accounts,
    )
    names = {}
    owners = set()
    days = defaultdict(list)
    anomalies = {"当期": 0, "上期": 0}
    for row in rows:
        if (
            not visible(row, accounts, stores, own)
            or not first <= row.business_date_la <= q.end_date_la
        ):
            continue
        store, owner = _key(row.store_id), _key(row.owner_ref)
        # Reuse the field-aware partition before deriving options or warnings.
        # Hidden expenses must never affect even the existence of a USD bucket.
        parts = dict(_split(row, profit))
        if "USD" in parts and store:
            names[store] = row.store_name or names.get(store)
        if "USD" in parts and view_all and owner:
            owners.add(owner)
        if (q.store_id and store != q.store_id) or (q.owner_ref and owner != q.owner_ref):
            continue
        if any(code != "USD" for code in parts):
            anomalies["当期" if row.business_date_la >= q.start_date_la else "上期"] += 1
        if "USD" in parts:
            days[row.business_date_la].append(parts["USD"])
    return ReportData(
        period=q.period,
        start_date_la=q.start_date_la,
        end_date_la=q.end_date_la,
        previous_start_date_la=first,
        previous_end_date_la=last,
        can_view_all=view_all,
        can_view_profit=profit,
        can_view_margin=margin,
        options=Options(
            stores=[Store(store_id=k, store_name=names[k]) for k in sorted(names)],
            owners=sorted(owners),
        ),
        warnings=[
            f"{period}有 {count} 行币种异常，仅统计美元指标。"
            for period, count in anomalies.items()
            if count
        ],
        currencies=[usd_report(days, q.start_date_la, profit, margin)] if days else [],
    )


@router.get(
    PATH,
    response_model=SuccessEnvelope[ReportData, None],
    responses={status: {"model": ErrorEnvelope} for status in (401, 403, 422, 500)},
    summary="运营业绩日周月报",
)
def get_report(
    request: Request,
    response: Response,
    query: Annotated[ReportQuery, Query()],
    user: Annotated[Principal, Depends(require_permission(PAGE))],
    session: Annotated[Session, Depends(get_db_session)],
):
    if len(request.query_params.multi_items()) != len(request.query_params):
        raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422)
    response.headers["Cache-Control"] = "private, no-store"
    return success_response(request, data=report(session, user, query))
