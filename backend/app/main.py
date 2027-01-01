from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, Request
from pydantic import BaseModel

from app.core.api import SuccessEnvelope, install_api_foundation, success_response
from app.core.auth import enforce_protected_by_default
from app.core.local_scoped_writes import install_local_scoped_write_guard
from app.db.session import dispose_engine
from app.modules.after_sales.router import router as after_sales_router
from app.modules.ai_runtime.general_routes import router as ai_runtime_router
from app.modules.ai_runtime.listing_routes import router as ai_listing_router
from app.modules.ai_runtime.skill_library_routes import router as skill_library_router
from app.modules.alert_scripts.action_router import router as alert_actions_router
from app.modules.alert_scripts.report_router import router as performance_report_router
from app.modules.approvals.router import router as approvals_router
from app.modules.business_connectors.router import router as business_connectors_router
from app.modules.business_rules.router import router as business_rules_router
from app.modules.clearance.router import router as clearance_router
from app.modules.data_pages.router import router as data_pages_router
from app.modules.data_pages.table_views import router as sales_table_views_router
from app.modules.decodo.router import (
    research_router as decodo_research_router,
)
from app.modules.decodo.router import (
    settings_router as decodo_settings_router,
)
from app.modules.finance_cashflow.router import router as finance_cashflow_router
from app.modules.iam.password_reset_router import router as password_reset_router
from app.modules.iam.rbac_router import router as rbac_router
from app.modules.iam.router import router as iam_router
from app.modules.integration_sync.router import router as integration_sync_router
from app.modules.keyword_planning.router import router as keyword_planning_router
from app.modules.listing_match.router import router as listing_match_router
from app.modules.listing_rule_config.preview_router import router as listing_preview_router
from app.modules.listing_rule_config.router import router as listing_rule_config_router
from app.modules.media_assets.router import router as media_assets_router
from app.modules.new_products.router import (
    router as new_products_router,
)  # PR337_PHASE2_REAL_API_V1
from app.modules.notification_rules.pilot_router import router as notification_pilot_router
from app.modules.notification_rules.router import router as notification_rules_router
from app.modules.notification_rules.studio_api import router as studio_router
from app.modules.operation_logs.router import router as operation_logs_router
from app.modules.operation_logs.rows_router import router as operation_logs_rows_router
from app.modules.operation_plans.router import router as operation_plans_router
from app.modules.pmc_domestic.inbound_router import router as domestic_inbound_router
from app.modules.pmc_domestic.packing_router import (
    router as domestic_packing_approval_router,
)
from app.modules.pmc_domestic.router import router as pmc_domestic_router
from app.modules.pmc_domestic.warehouse_router import (
    router as domestic_packing_warehouse_router,
)
from app.modules.pmc_purchase.router import router as pmc_purchase_router
from app.modules.pmc_wfs.board_router import router as pmc_wfs_board_router
from app.modules.pmc_wfs.pending_router import router as pmc_wfs_pending_router
from app.modules.pmc_wfs.store_defaults_router import router as pmc_wfs_store_settings_router
from app.modules.product_management.router import router as product_management_router
from app.modules.product_report_exports.export_router import router as product_report_exports_router
from app.modules.products.router import router as products_router
from app.modules.review_accelerator.router import router as review_accelerator_router
from app.modules.sem_ads.router import router as sem_ads_router
from app.modules.settlement_profit.order_review.router import router as order_review_router
from app.modules.settlement_profit.store_month.router import router as settlement_profit_router
from app.modules.shopify.pricing import router as shopify_products_router
from app.modules.shopify.router import router as shopify_router
from app.modules.sku_detail.router import router as sku_detail_router
from app.modules.walmart_bills.bills_router import router as settlement_bills_router
from app.modules.walmart_bills.payout_router import router as payout_recon_router
from app.modules.walmart_bills.router import router as walmart_bills_router
from app.modules.walmart_monitor.router import router as walmart_monitor_router
from app.modules.walmart_monitor_targets.router import router as walmart_monitor_targets_router
from app.modules.walmart_remote.router import router as walmart_remote_router
from app.modules.walmart_scf.router import router as walmart_scf_router
from app.modules.warehouse_wfs.router import router as warehouse_wfs_router
from app.modules.wfs_fees.router import router as wfs_fees_router
from app.modules.woocommerce_config.router import router as woocommerce_config_router
from app.modules.woocommerce_products.router import router as woocommerce_products_router


class HealthData(BaseModel):
    status: Literal["ok"] = "ok"


@asynccontextmanager
async def app_lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    dispose_engine()


def create_app() -> FastAPI:
    application = FastAPI(
        title="YC System API",
        dependencies=[Depends(enforce_protected_by_default)],
        docs_url=None,
        lifespan=app_lifespan,
        redoc_url=None,
        openapi_url=None,
    )
    install_api_foundation(application)
    install_local_scoped_write_guard(application)
    application.include_router(after_sales_router)
    application.include_router(ai_runtime_router)
    application.include_router(skill_library_router)
    application.include_router(ai_listing_router)
    application.include_router(approvals_router)
    application.include_router(clearance_router)
    application.include_router(business_rules_router)
    application.include_router(notification_rules_router)
    application.include_router(notification_pilot_router)
    application.include_router(studio_router)
    application.include_router(business_connectors_router)
    application.include_router(woocommerce_config_router)
    application.include_router(shopify_router)
    application.include_router(shopify_products_router)
    application.include_router(woocommerce_products_router)
    application.include_router(decodo_settings_router)
    application.include_router(decodo_research_router)
    application.include_router(data_pages_router)
    application.include_router(sales_table_views_router)
    application.include_router(performance_report_router)
    application.include_router(alert_actions_router)
    application.include_router(iam_router)
    application.include_router(rbac_router)
    application.include_router(integration_sync_router)
    application.include_router(keyword_planning_router)
    application.include_router(password_reset_router)
    application.include_router(media_assets_router)
    application.include_router(listing_rule_config_router)
    application.include_router(new_products_router)  # PR337_PHASE2_REAL_API_V1
    application.include_router(product_report_exports_router)
    application.include_router(listing_match_router)
    application.include_router(listing_preview_router)
    application.include_router(operation_logs_rows_router)
    application.include_router(operation_logs_router)
    application.include_router(finance_cashflow_router)
    application.include_router(walmart_bills_router)
    application.include_router(order_review_router)
    application.include_router(settlement_profit_router)
    application.include_router(payout_recon_router)
    application.include_router(settlement_bills_router)
    application.include_router(wfs_fees_router)
    from app.modules.ads_campaigns.router import router as delivery_router

    application.include_router(delivery_router)
    application.include_router(sem_ads_router)
    from app.modules.ads_group_items.router import router as ads_group_items_router

    application.include_router(ads_group_items_router)
    from app.modules.ads_billing.router import router as ads_billing_router

    application.include_router(ads_billing_router)
    application.include_router(review_accelerator_router)
    application.include_router(operation_plans_router)
    application.include_router(pmc_purchase_router)
    application.include_router(pmc_domestic_router)
    application.include_router(pmc_wfs_pending_router)
    application.include_router(pmc_wfs_board_router)
    application.include_router(pmc_wfs_store_settings_router)
    application.include_router(domestic_inbound_router)
    application.include_router(domestic_packing_approval_router)
    application.include_router(domestic_packing_warehouse_router)
    application.include_router(product_management_router)
    application.include_router(products_router)
    application.include_router(sku_detail_router)
    application.include_router(warehouse_wfs_router)
    application.include_router(walmart_monitor_router)
    application.include_router(walmart_monitor_targets_router)
    application.include_router(walmart_scf_router)
    application.include_router(walmart_remote_router)

    @application.get("/health", response_model=SuccessEnvelope[HealthData, None])
    def health_check(request: Request) -> SuccessEnvelope[HealthData, None]:
        return success_response(request, data=HealthData(), meta=None)

    return application


app = create_app()
