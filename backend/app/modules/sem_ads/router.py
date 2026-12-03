"""SEM 页面接口（广告 → SEM：SEM 广告活动、SEM 账单），只读。

权限（Rocky 2026-12-01）：暂时只给超管，后续统一设计权限时再新增权限点、分给角色。
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.core.permissions import require_super_admin
from app.db.session import get_db_session
from app.modules.sem_ads import service
from app.modules.sem_ads.schemas import (
    SemBillingListData,
    SemBillingRowRead,
    SemCampaignItemRead,
    SemCampaignListData,
    SemCampaignRowRead,
    SemFreshnessRead,
    SemMetricsRead,
    SemStoreListData,
    SemStoreRead,
)

ERR_STORE_INVALID: Final = "SEM_STORE_INVALID"

router = APIRouter(prefix="/api/ads/sem", tags=["Ads SEM"])

db_session = Annotated[Session, Depends(get_db_session)]
admin_principal = Annotated[Principal, Depends(require_super_admin)]
GranularityParam = Annotated[service.Granularity, Query()]
CurrencyParam = Annotated[service.Currency, Query()]
StoreIds = Annotated[list[str] | None, Query(max_length=50)]
Text = Annotated[str | None, Query(max_length=128)]

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope},
    403: {"model": ErrorEnvelope},
    422: {"model": ErrorEnvelope},
}


def _stores(values: list[str] | None) -> list[str] | None:
    if not values:
        return None
    cleaned = sorted({v.strip() for v in values if v and v.strip()})
    if any(not v.isdigit() or len(v) > 32 for v in cleaned):
        raise ApiError(code=ERR_STORE_INVALID, status_code=422, message="店铺参数不合格")
    return cleaned or None


def _query_error(exc: service.SemQueryError) -> ApiError:
    return ApiError(code=exc.code, status_code=422, message=exc.message)


def _metrics(m: service.Metrics) -> SemMetricsRead:
    return SemMetricsRead(
        impressions=m.impressions,
        clicks=m.clicks,
        ctr=m.ctr,
        ad_spend=m.ad_spend,
        sales=m.sales,
        roas=m.roas,
    )


def _billing_row(row: service.BillingSummaryRow) -> SemBillingRowRead:
    return SemBillingRowRead(
        period=row.period,
        store_id=row.store_id,
        store_name=row.store_name,
        bill_charge=row.bill_charge,
        bill_refund=row.bill_refund,
        bill_net=row.bill_net,
        api_charge=row.api_charge,
        api_refund=row.api_refund,
        charge_diff=row.charge_diff,
        refund_diff=row.refund_diff,
    )


@router.get(
    "/billing",
    responses=ERRORS,
    operation_id="listAdsSemBilling",
    summary="SEM 账单：按时间 × 店铺，账单扣费 / 返还 / 净额，接口扣费 / 返还及差额",
)
def list_sem_billing(
    request: Request,
    session: db_session,
    principal: admin_principal,
    granularity: GranularityParam,
    start: date,
    end: date,
    currency: CurrencyParam = "USD",
    store_id: StoreIds = None,
) -> SuccessEnvelope[SemBillingListData, None]:
    try:
        result = service.billing_summary(
            session,
            granularity=granularity,
            start=start,
            end=end,
            currency=currency,
            store_ids=_stores(store_id),
        )
    except service.SemQueryError as exc:
        raise _query_error(exc) from None
    return success_response(
        request,
        data=SemBillingListData(
            granularity=granularity,
            currency=currency,
            start=start,
            end=end,
            rows=[_billing_row(r) for r in result.rows],
            totals=_billing_row(result.totals) if result.totals else None,
            fx_missing_months=result.fx_missing_months,
        ),
    )


@router.get(
    "/campaigns",
    responses=ERRORS,
    operation_id="listAdsSemCampaigns",
    summary="SEM 广告活动：按时间 × 店铺 × 广告活动，展开看商品",
)
def list_sem_campaigns(
    request: Request,
    session: db_session,
    principal: admin_principal,
    granularity: GranularityParam,
    start: date,
    end: date,
    currency: CurrencyParam = "USD",
    store_id: StoreIds = None,
    campaign: Text = None,
    sku_or_item: Text = None,
    owner: Text = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=service.MAX_PAGE_SIZE)] = 50,
) -> SuccessEnvelope[SemCampaignListData, None]:
    try:
        result = service.campaign_page(
            session,
            granularity=granularity,
            start=start,
            end=end,
            currency=currency,
            store_ids=_stores(store_id),
            campaign=campaign or None,
            sku_or_item=sku_or_item or None,
            owner=owner or None,
            page=page,
            page_size=page_size,
        )
    except service.SemQueryError as exc:
        raise _query_error(exc) from None
    return success_response(
        request,
        data=SemCampaignListData(
            granularity=granularity,
            currency=currency,
            start=start,
            end=end,
            page=page,
            page_size=page_size,
            total=result.total,
            totals=_metrics(result.totals),
            rows=[
                SemCampaignRowRead(
                    period=row.period,
                    store_id=row.store_id,
                    store_name=row.store_name,
                    campaign_id=row.campaign_id,
                    campaign_name=row.campaign_name,
                    metrics=_metrics(row.metrics),
                    items=[
                        SemCampaignItemRead(
                            item_id=item.item_id,
                            sku=item.sku,
                            local_sku=item.local_sku,
                            product_name=item.product_name,
                            owner=item.owner,
                            metrics=_metrics(item.metrics),
                        )
                        for item in row.sorted_items()
                    ],
                )
                for row in result.rows
            ],
            fx_missing_months=result.fx_missing_months,
        ),
    )


@router.get(
    "/freshness",
    responses=ERRORS,
    operation_id="getAdsSemFreshness",
    summary="SEM 数据新鲜度：效果报表 / 扣费记录最新日期、最后同步时间（开关和运行记录在任务中心）",
)
def get_sem_freshness(
    request: Request, session: db_session, principal: admin_principal
) -> SuccessEnvelope[SemFreshnessRead, None]:
    fresh = service.freshness(session)
    return success_response(
        request,
        data=SemFreshnessRead(
            latest_report_date=fresh.latest_report_date,
            latest_invoice_date=fresh.latest_invoice_date,
            last_synced_at=fresh.last_synced_at,
        ),
    )


@router.get(
    "/stores",
    responses=ERRORS,
    operation_id="listAdsSemStores",
    summary="有 SEM 数据的店铺（给页面店铺下拉；名称只从店铺维表取）",
)
def list_sem_stores(
    request: Request, session: db_session, principal: admin_principal
) -> SuccessEnvelope[SemStoreListData, None]:
    items = [
        SemStoreRead(store_id=s.store_id, store_name=s.store_name)
        for s in service.sem_stores(session)
    ]
    return success_response(request, data=SemStoreListData(items=items))
