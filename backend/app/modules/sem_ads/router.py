"""SEM 活动及账单分别授权，共用元数据需要其中一个页面。"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorEnvelope, SuccessEnvelope, success_response
from app.core.auth import Principal
from app.db.session import get_db_session
from app.modules.finance_export.common import export_xlsx, too_large
from app.modules.iam.global_access import require_global_access
from app.modules.sem_ads import export, service
from app.modules.sem_ads.schemas import (
    SemBillingListData,
    SemBillingRowRead,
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
CAMPAIGNS = "page:ads:sem-campaigns:view"
BILLING = "page:ads:sem-billing:view"
sem_reader = Annotated[Principal, Depends(require_global_access(CAMPAIGNS, BILLING))]
campaign_reader = Annotated[Principal, Depends(require_global_access(CAMPAIGNS))]
billing_reader = Annotated[Principal, Depends(require_global_access(BILLING))]
campaign_exporter = Annotated[
    Principal, Depends(require_global_access(CAMPAIGNS, action=export.CAMPAIGNS_EXPORT))
]
billing_exporter = Annotated[
    Principal, Depends(require_global_access(BILLING, action=export.BILLING_EXPORT))
]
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


def _campaign_row(row: service.CampaignItemRow) -> SemCampaignRowRead:
    return SemCampaignRowRead(
        period=row.period,
        store_id=row.store_id,
        store_name=row.store_name,
        campaign_id=row.campaign_id,
        campaign_name=row.campaign_name,
        item_id=row.item_id,
        matched=row.matched,
        msku=row.msku,
        local_sku=row.local_sku,
        product_name=row.product_name,
        owner=row.owner,
        metrics=_metrics(row.metrics),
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
    principal: billing_reader,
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
    summary="SEM 广告活动：一行 = 时间 × 店铺 × 广告活动 × 商品 ID，商品信息来自 Listing 管理",
)
def list_sem_campaigns(
    request: Request,
    session: db_session,
    principal: campaign_reader,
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
            rows=[_campaign_row(row) for row in result.rows],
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
    request: Request, session: db_session, principal: sem_reader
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
    request: Request, session: db_session, principal: sem_reader
) -> SuccessEnvelope[SemStoreListData, None]:
    items = [
        SemStoreRead(store_id=s.store_id, store_name=s.store_name)
        for s in service.sem_stores(session)
    ]
    return success_response(request, data=SemStoreListData(items=items))


@router.get(
    "/campaigns/export",
    response_class=Response,
    responses=ERRORS,
    operation_id="exportAdsSemCampaigns",
    summary="SEM 广告活动导出 Excel：同页面筛选和排序，全部行，最多 5 万行（超过 422）",
)
def export_sem_campaigns(
    request: Request,
    session: db_session,
    principal: campaign_reader,
    exporter: campaign_exporter,
    granularity: GranularityParam,
    start: date,
    end: date,
    currency: CurrencyParam = "USD",
    store_id: StoreIds = None,
    campaign: Text = None,
    sku_or_item: Text = None,
    owner: Text = None,
) -> Response:
    del exporter
    filters = {
        "granularity": granularity,
        "start": start,
        "end": end,
        "currency": currency,
        "store_ids": _stores(store_id),
        "campaign": campaign or None,
        "sku_or_item": sku_or_item or None,
        "owner": owner or None,
    }

    def load() -> tuple[int, list[service.CampaignItemRow]]:
        try:
            rows, _totals, _missing = service.campaign_rows(session, **filters)
        except service.SemQueryError as exc:
            raise _query_error(exc) from None
        if len(rows) > export.EXPORT_MAX_ROWS:
            raise too_large(len(rows))
        service.attach_details(session, rows)
        return len(rows), rows

    return export_xlsx(
        session=session,
        request=request,
        principal=principal,
        page_key=export.CAMPAIGNS_PAGE_KEY,
        title="SEM广告活动",
        slug="sem-campaigns",
        filters=filters,
        columns=export.campaign_columns(granularity, currency),
        load=load,
    )


@router.get(
    "/billing/export",
    response_class=Response,
    responses=ERRORS,
    operation_id="exportAdsSemBilling",
    summary="SEM 账单导出 Excel：同页面筛选，全部行，最多 5 万行（超过 422）",
)
def export_sem_billing(
    request: Request,
    session: db_session,
    principal: billing_reader,
    exporter: billing_exporter,
    granularity: GranularityParam,
    start: date,
    end: date,
    currency: CurrencyParam = "USD",
    store_id: StoreIds = None,
) -> Response:
    del exporter
    filters = {
        "granularity": granularity,
        "start": start,
        "end": end,
        "currency": currency,
        "store_ids": _stores(store_id),
    }

    def load() -> tuple[int, list[service.BillingSummaryRow]]:
        try:
            result = service.billing_summary(session, **filters)
        except service.SemQueryError as exc:
            raise _query_error(exc) from None
        return len(result.rows), result.rows

    return export_xlsx(
        session=session,
        request=request,
        principal=principal,
        page_key=export.BILLING_PAGE_KEY,
        title="SEM账单",
        slug="sem-billing",
        filters=filters,
        columns=export.billing_columns(granularity, currency),
        load=load,
    )
