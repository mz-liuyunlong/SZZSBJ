import hashlib
import logging
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.celery_app import integration_sync_execution_queue_enabled
from app.db.session import get_session_factory
from app.modules.integration_sync.ad_daily import INTERFACES as AD_INTERFACES
from app.modules.integration_sync.ad_daily import stage_report
from app.modules.integration_sync.data_pages_ad_spend_recovery import recover_standard_ad_spend
from app.modules.integration_sync.data_pages_business_rules_v4 import DataPagesRealSyncRunner
from app.modules.integration_sync.data_pages_mart_invariants import (
    DataPagesMartInvariantError,
)
from app.modules.integration_sync.data_pages_real_sync import (
    DataPagesRealSyncError,
    DataPagesRealSyncSummary,
    data_pages_client,
    notify_listing_inventory_synced,
)
from app.modules.integration_sync.data_pages_sample_isolation import (
    SampleIsolation,
    complete_sample_financial_review,
)
from app.modules.integration_sync.execution_registry import (
    DATA_PAGES_EXECUTABLE_INTERFACE_KEYS as DATA_PAGES_EXECUTABLE_INTERFACE_KEYS,
)
from app.modules.integration_sync.execution_registry import (
    EXECUTION_FAMILIES,
    sync_dispatch_capacity,
)
from app.modules.integration_sync.finance_approval_catalog import FINANCE_APPROVAL_PROVIDER
from app.modules.integration_sync.handlers.feishu_finance_approval_sync import (
    FeishuFinanceApprovalSyncHandler,
)
from app.modules.integration_sync.handlers.lingxing_batch_product_info import (
    BatchPlan,
    LingxingBatchGetProductInfoSyncHandler,
)
from app.modules.integration_sync.handlers.lingxing_fin_shipping_sync import (
    LingxingFinShippingDetailSyncHandler,
    LingxingFinShippingListSyncHandler,
)
from app.modules.integration_sync.handlers.lingxing_fin_sync_base import (
    FinSyncError,
)
from app.modules.integration_sync.handlers.lingxing_fin_sync_base import (
    FinSyncHandlerBase as FinSyncHandlerType,
)
from app.modules.integration_sync.handlers.lingxing_fin_wms_outbound_sync import (
    LingxingFinWmsOutboundSyncHandler,
)
from app.modules.integration_sync.handlers.lingxing_fx_rate_sync import (
    FxRateSyncError,
    LingxingFxRateSyncHandler,
)
from app.modules.integration_sync.handlers.lingxing_pmc_domestic_sync import (
    PMC_DOMESTIC_HANDLERS,
)
from app.modules.integration_sync.handlers.lingxing_pmc_purchase_sync import (
    PMC_PURCHASE_HANDLERS,
)
from app.modules.integration_sync.handlers.lingxing_pmc_wfs_sync import (
    PMC_WFS_HANDLERS,
    PmcWfsSyncError,
)
from app.modules.integration_sync.handlers.lingxing_product_info_executor import (
    PRODUCT_INFO_BATCH_SIZE,
    LingxingProductInfoExecutor,
    product_info_client,
)
from app.modules.integration_sync.handlers.lingxing_product_list_sync import (
    LingxingProductListSyncHandler,
)
from app.modules.integration_sync.handlers.lingxing_walmart_bill_sync import (
    LingxingWalmartBillSyncHandler,
    WalmartBillSyncError,
)
from app.modules.integration_sync.handlers.lingxing_wfs_cost_valuation_sync import (
    LingxingWfsCostValuationSyncHandler,
    WfsCostValuationSyncError,
)
from app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync import (
    LingxingWfsSettlementSyncHandler,
    WfsSettlementSyncError,
)
from app.modules.integration_sync.handlers.lingxing_wfs_settlement_v2_sync import (
    LingxingWfsSettlementV2SyncHandler,
)
from app.modules.integration_sync.handlers.walmart_sem_sync import WalmartSemSyncHandler
from app.modules.integration_sync.handlers.walmart_wfs_fee_reports import (
    WalmartWfsFeeReportsHandler,
)
from app.modules.integration_sync.models import (
    IntegrationSyncConfig,
    IntegrationSyncLock,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    utc_now,
)
from app.modules.integration_sync.product_info_runner import ProductInfoOneTimeRunError
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.walmart_sem_catalog import (
    WALMART_SEM_PROVIDER,
    WALMART_SEM_SYNC_SPEC,
)
from app.modules.integration_sync.walmart_wfs_fee_catalog import (
    WALMART_WFS_FEE_PROVIDER,
    WALMART_WFS_FEE_SYNC_SPEC,
)
from app.modules.integration_sync.wfs_cost_valuation_catalog import (
    WFS_COST_VALUATION_SYNC_SPEC,
)
from app.modules.settlement_profit.order_review.recalc_scope import AffectedKeys
from app.modules.settlement_profit.tasks import kick_order_review_recalc

logger = logging.getLogger(__name__)

LOCK_LEASE_DURATION = timedelta(minutes=5)
# A single protected SEM invocation can wait 270 seconds for SCF; the
# default five-minute lease has too little margin for transport and polling.
SEM_LOCK_LEASE_DURATION = timedelta(minutes=10)
DATA_PAGES_LA_TZ = ZoneInfo("America/Los_Angeles")
DATA_PAGES_DEFAULT_PAGE_SIZE = 100
DATA_PAGES_DEFAULT_CAMPAIGN_TYPE = "SP"
DATA_PAGES_DEFAULT_MAX_ADVERTISERS = 20
DATA_PAGES_MAX_BACKFILL_DAYS = 31


FIN_SHIPPING_HANDLERS: dict[str, type[FinSyncHandlerType]] = {
    LingxingFinShippingListSyncHandler.spec.interface_key: LingxingFinShippingListSyncHandler,
    LingxingFinShippingDetailSyncHandler.spec.interface_key: LingxingFinShippingDetailSyncHandler,
    LingxingFinWmsOutboundSyncHandler.spec.interface_key: LingxingFinWmsOutboundSyncHandler,
}


class SyncRunExecutionService:
    """Durable governed execution for supported integration runs."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.repository = IntegrationSyncRepository(session)

    def execute(self, run_id: UUID) -> None:
        run = self.repository.get_run_for_update(run_id)
        if run is None or run.status != "queued":
            return
        if (
            integration_sync_execution_queue_enabled()
            and self.repository.cancel_covered_scheduled_run(run, now=utc_now(), actor_ref="worker")
        ):
            self.session.commit()
            logger.info("integration_sync_run_superseded run_id=%s", run.id)
            return
        interface = self.repository.get_interface(run.interface_id)
        if interface is None:
            self._fail(run, "SYNC_INTERFACE_NOT_FOUND")
            return
        family = EXECUTION_FAMILIES.get((run.provider, run.interface_key))
        if family == "ads_billing":
            from app.modules.ads_billing.task import prepare

            prepare(self.session, run, interface)
            return
        if family is None:
            self._fail(run, "SYNC_HANDLER_NOT_EXECUTABLE")
            return
        # LISTING_TASK_CENTER_V3: internal global calculation; no provider request.
        if family == "listing_lifecycle_grade":
            from app.modules.listing_rule_config.task_center import is_listing_interface

            if not is_listing_interface(interface) or not interface.outbound_enabled:
                self._fail(run, "LISTING_TASK_CONTRACT_INVALID")
                return
        is_specs = family == "sales_spec"
        if is_specs:
            from app.modules.product_management.sales_spec_sync import HANDLER, PATH

            if (
                not interface.outbound_enabled
                or interface.handler_key != HANDLER
                or interface.endpoint_path != PATH
                or interface.interface_key != run.interface_key
                or interface.provider != run.provider
                or run.trigger_type not in {"manual", "schedule", "retry"}
            ):
                self._fail(run, "SALES_SPEC_CONTRACT_INVALID")
                return
        is_linkage = family == "base_data_linkage"
        if is_linkage:
            from app.modules.base_data_linkage.task_center import is_linkage_interface

            if not is_linkage_interface(interface) or not interface.outbound_enabled:
                self._fail(run, "BASE_LINKAGE_TASK_CONTRACT_INVALID")
                return
            if run.trigger_type not in {"manual", "schedule", "retry"}:
                self._fail(run, "SYNC_TRIGGER_NOT_EXECUTABLE")
                return
        is_listing = family == "listing_lifecycle_grade"
        is_feishu = (
            family == "feishu"
            and run.provider == FINANCE_APPROVAL_PROVIDER
            and interface.handler_key == FeishuFinanceApprovalSyncHandler.handler_key
        )
        from app.modules.woocommerce_products.task_center import is_woo_interface

        is_woo = (
            family == "woo"
            and run.provider == "woocommerce"
            and run.interface_key == "woocommerceProducts"
            and is_woo_interface(interface)
        )
        from app.modules.woocommerce_products.auto_publish_task import is_publish_interface

        is_woo_publish = family == "woo_publish" and is_publish_interface(interface)
        from app.modules.shopify.contracts import matches

        is_shopify = family == "shopify"
        if is_shopify and (
            not matches(interface)
            or interface.interface_key != run.interface_key
            or not interface.outbound_enabled
            or run.trigger_type not in {"manual", "schedule", "retry"}
        ):
            self._fail(run, "SHOPIFY_CONTRACT_CONFLICT")
            return
        if run.provider == "woocommerce" and not (is_woo or is_woo_publish):
            self._fail(run, "WOO_TASK_CONTRACT_CONFLICT")
            return
        if (is_woo or is_woo_publish) and not interface.outbound_enabled:
            self._fail(run, "SYNC_INTERFACE_DISABLED")
            return
        is_data_pages = (
            family == "data_pages"
            and run.provider == "lingxing"
            and run.interface_key in DATA_PAGES_EXECUTABLE_INTERFACE_KEYS
            and interface.method == "POST"
        )
        if is_data_pages and run.interface_key in AD_INTERFACES:
            from app.modules.integration_sync.ad_daily import REPORTS
            from app.modules.integration_sync.data_pages_catalog import (
                DATA_PAGES_SYNC_INTERFACE_SPECS_BY_KEY,
            )

            spec = DATA_PAGES_SYNC_INTERFACE_SPECS_BY_KEY[
                REPORTS[AD_INTERFACES[run.interface_key]].parser
            ]
            if (
                interface.provider != run.provider
                or interface.interface_key != run.interface_key
                or interface.endpoint_path != spec.endpoint_path
                or interface.handler_key != spec.handler_key
            ):
                self._fail(run, "ADS_TASK_CONTRACT_INVALID")
                return
        is_delivery = family == "ads_delivery"
        if is_delivery:
            from app.modules.integration_sync.ad_delivery_contract import SPECS as delivery_specs
            from app.modules.integration_sync.ad_delivery_contract import (
                matches_contract,
                valid_window,
            )

            if (
                interface.interface_key != run.interface_key
                or not matches_contract(interface, run.source_account_ref)
                or not valid_window(
                    delivery_specs[run.interface_key],
                    run.trigger_type,
                    run.window_start,
                    run.window_end,
                )
            ):
                self._fail(run, "ADS_DELIVERY_CONTRACT_INVALID")
                return
        is_campaign = family == "ads_campaign"
        if is_campaign:
            from app.modules.integration_sync.ad_campaign_job import matches

            if not matches(interface, run.source_account_ref) or run.trigger_type not in {
                "manual",
                "schedule",
                "retry",
            }:
                self._fail(run, "ADS_CAMPAIGN_CONTRACT_INVALID")
                return
        is_productlist = family == "productlist"
        is_wfs = (
            family == "wfs"
            and run.provider == "lingxing"
            and run.interface_key == "wfsProfitOrder"
            and interface.handler_key
            in {
                LingxingWfsSettlementSyncHandler.handler_key,
                LingxingWfsSettlementV2SyncHandler.handler_key,
            }
        )
        is_fx = (
            family == "fx"
            and run.provider == "lingxing"
            and run.interface_key == "lingxingFxRate"
            and interface.handler_key == LingxingFxRateSyncHandler.handler_key
        )
        is_walmart_bill = (
            family == "walmart_bill"
            and run.provider == "lingxing"
            and run.interface_key == "walmartBillStatementList"
            and interface.handler_key == LingxingWalmartBillSyncHandler.handler_key
        )
        fin_handler = FIN_SHIPPING_HANDLERS.get(run.interface_key)
        is_fin = (
            family == "fin"
            and run.provider == "lingxing"
            and fin_handler is not None
            and interface.handler_key == fin_handler.handler_key
        )
        # PMC · WFS 货件看板 PR-1：领星货件列表 / 发货单（只读，按键覆盖写）
        pmc_wfs_handler = PMC_WFS_HANDLERS.get(run.interface_key)
        is_pmc_wfs = (
            family == "pmc_wfs"
            and run.provider == "lingxing"
            and pmc_wfs_handler is not None
            and interface.handler_key == pmc_wfs_handler.handler_key
        )
        is_wfs_cost_flow = (
            family == "wfs_cost_flow"
            and run.provider == "lingxing"
            and run.interface_key == WFS_COST_VALUATION_SYNC_SPEC.interface_key
            and interface.handler_key == LingxingWfsCostValuationSyncHandler.handler_key
        )
        # 沃尔玛 SEM（#381 审核 P2-1）：一次运行最长要等报表几十分钟，走标准租约，
        # 进程被杀后由锁过期回收，不会永久卡在 running
        is_walmart_sem = (
            family == "walmart_sem"
            and run.provider == WALMART_SEM_PROVIDER
            and run.interface_key == WALMART_SEM_SYNC_SPEC.interface_key
            and interface.handler_key == WalmartSemSyncHandler.handler_key
        )
        if is_walmart_sem and not interface.outbound_enabled:
            self._fail(run, "SYNC_INTERFACE_DISABLED")
            return
        # 财务 · WFS 费用报表自动拉取（WF-1）：只排期、投步骤，几秒结束；调沃尔玛的是
        # wfs_fees.report_step 这个 Celery 任务（每步独立时间限制）
        is_walmart_wfs_fee = (
            family == "walmart_wfs_fee"
            and run.provider == WALMART_WFS_FEE_PROVIDER
            and run.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
            and interface.handler_key == WalmartWfsFeeReportsHandler.handler_key
        )
        if is_walmart_wfs_fee:
            if not interface.outbound_enabled:
                self._fail(run, "SYNC_INTERFACE_DISABLED")
                return
            if run.trigger_type not in {"manual", "schedule", "retry", "backfill"}:
                self._fail(run, "SYNC_TRIGGER_NOT_EXECUTABLE")
                return
            if run.config_id is None:
                self._fail(run, "SYNC_CONFIG_NOT_FOUND")
                return
            config = self.repository.get_config(
                run.config_id,
                frozenset({run.source_account_ref}),
            )
            if config is None:
                self._fail(run, "SYNC_CONFIG_NOT_FOUND")
                return
            if not config.is_enabled:
                self._fail(run, "SYNC_CONFIG_DISABLED")
                return

        # PMC · WFS「WFS 创建结果拉取」：确认创建后发 Walmart、每 3 分钟回查（不补数据）
        from app.modules.pmc_wfs.creation_task import (
            HANDLER_KEY as WFS_CREATION_HANDLER_KEY,
        )
        from app.modules.pmc_wfs.creation_task import (
            INTERFACE_KEY as WFS_CREATION_INTERFACE_KEY,
        )

        is_wfs_creation = (
            family == "wfs_creation"
            and run.provider == "walmart"
            and run.interface_key == WFS_CREATION_INTERFACE_KEY
            and interface.handler_key == WFS_CREATION_HANDLER_KEY
        )
        if is_wfs_creation:
            if not interface.outbound_enabled:
                self._fail(run, "SYNC_INTERFACE_DISABLED")
                return
            if run.trigger_type not in {"manual", "schedule", "retry"}:
                self._fail(run, "SYNC_TRIGGER_NOT_EXECUTABLE")
                return
            if run.config_id is None:
                self._fail(run, "SYNC_CONFIG_NOT_FOUND")
                return
            config = self.repository.get_config(
                run.config_id,
                frozenset({run.source_account_ref}),
            )
            if config is None:
                self._fail(run, "SYNC_CONFIG_NOT_FOUND")
                return
            if not config.is_enabled:
                self._fail(run, "SYNC_CONFIG_DISABLED")
                return

        purchase_handler = PMC_PURCHASE_HANDLERS.get(run.interface_key)
        is_purchase = (
            family == "purchase"
            and run.provider == "lingxing"
            and purchase_handler is not None
            and interface.handler_key == purchase_handler.handler_key
        )

        domestic_handler = PMC_DOMESTIC_HANDLERS.get(run.interface_key)
        is_domestic = (
            family == "domestic"
            and run.provider == "lingxing"
            and domestic_handler is not None
            and interface.handler_key == domestic_handler.handler_key
        )

        is_productinfo = (
            family == "productinfo"
            and run.provider == "lingxing"
            and run.interface_key == "batchGetProductInfo"
            and interface.handler_key == LingxingBatchGetProductInfoSyncHandler.handler_key
        )
        if is_productinfo:
            if not interface.outbound_enabled:
                self._fail(run, "SYNC_INTERFACE_DISABLED")
                return
            if run.trigger_type not in {"manual", "schedule", "retry"}:
                self._fail(run, "SYNC_TRIGGER_NOT_EXECUTABLE")
                return
            if run.config_id is None:
                self._fail(run, "SYNC_CONFIG_NOT_FOUND")
                return
            config = self.repository.get_config(
                run.config_id,
                frozenset({run.source_account_ref}),
            )
            if config is None:
                self._fail(run, "SYNC_CONFIG_NOT_FOUND")
                return
            if not config.is_enabled:
                self._fail(run, "SYNC_CONFIG_DISABLED")
                return

        if (is_wfs_cost_flow or is_pmc_wfs) and not interface.outbound_enabled:
            self._fail(run, "SYNC_INTERFACE_DISABLED")
            return

        if (
            is_woo
            or is_woo_publish
            or is_shopify
            or is_listing
            or is_linkage
            or is_specs
            or is_data_pages
            or is_campaign
            or is_delivery
            or is_wfs
            or is_fx
            or is_walmart_bill
            or is_wfs_cost_flow
            or is_pmc_wfs
            or is_fin
            or is_walmart_sem
        ):
            if run.trigger_type not in {"manual", "schedule", "retry", "backfill"}:
                self._fail(run, "SYNC_TRIGGER_NOT_EXECUTABLE")
                return
            if run.config_id is None:
                self._fail(run, "SYNC_CONFIG_NOT_FOUND")
                return
            config = self.repository.get_config(
                run.config_id,
                frozenset({run.source_account_ref}),
            )
            if config is None:
                self._fail(run, "SYNC_CONFIG_NOT_FOUND")
                return
            if (
                is_campaign or is_delivery or run.interface_key in AD_INTERFACES
            ) and config.interface_id != interface.id:
                self._fail(run, "ADS_CONFIG_MISMATCH")
                return
            if is_specs and (
                config.interface_id != interface.id
                or (run.trigger_type == "schedule" and not config.schedule_enabled)
            ):
                self._fail(run, "SYNC_CONFIG_DISABLED")
                return
            if not config.is_enabled:
                self._fail(run, "SYNC_CONFIG_DISABLED")
                return

        parallel = integration_sync_execution_queue_enabled() and sync_dispatch_capacity() > 1
        if parallel and not self.repository.claim_has_reservation(run_id):
            self.session.rollback()
            return

        now = utc_now()
        lock_interface_key = "dataPages" if is_data_pages else run.interface_key
        existing_lock = self.repository.get_lock_for_interface(run.provider, lock_interface_key)
        if existing_lock is not None:
            if existing_lock.expires_at > now:
                self.session.rollback()
                return
            stale_run = self.repository.get_run_for_update(existing_lock.run_id, skip_locked=True)
            if stale_run is None:
                self.session.rollback()
                return
            if stale_run.status == "running":
                stale_run.status = "failed"
                stale_run.finished_at = now
                stale_run.error_code = "SYNC_LOCK_LEASE_EXPIRED"
                stale_run.error_message = "同步锁租约已过期"
                running_work_items = self.repository.list_running_work_items_for_update(
                    stale_run.id
                )
                for work in running_work_items:
                    work.status = "failed"
                    work.finished_at = now
                    work.error_code = "SYNC_LOCK_LEASE_EXPIRED"
                    work.error_message = "同步锁租约已过期"
                stale_run.work_items_failed += len(running_work_items)
                self._event(
                    stale_run.id,
                    "running",
                    "failed",
                    "SYNC_LOCK_LEASE_EXPIRED",
                )
            self.repository.delete_lock(existing_lock)

        token = uuid4().hex
        lease = IntegrationSyncLock(
            id=uuid4(),
            provider=run.provider,
            interface_key=lock_interface_key,
            run_id=run.id,
            lock_token_hash=hashlib.sha256(token.encode()).hexdigest(),
            acquired_at=now,
            heartbeat_at=now,
            expires_at=now + (SEM_LOCK_LEASE_DURATION if is_walmart_sem else LOCK_LEASE_DURATION),
        )
        try:
            self.repository.add_lock(lease)
            run.status = "running"
            run.started_at = now
            self._event(run.id, "queued", "running", "SYNC_RUN_STARTED")
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            return

        yielded_delivery = False
        try:
            # All task-center handlers share the durable lease and failure boundary.
            if is_delivery:
                from app.modules.integration_sync.ad_delivery_job import execute_delivery

                yielded_delivery = execute_delivery(self, run)
                return
            if is_campaign:
                from app.modules.integration_sync.ad_campaign_job import execute_campaign

                execute_campaign(self, run)
                return
            if is_feishu:
                FeishuFinanceApprovalSyncHandler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_data_pages_lock(run_id),
                    commit_guard=lambda: self._guard_managed_commit(run_id),
                ).execute(run, interface)
                return
            if is_purchase and purchase_handler is not None:
                purchase_handler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_data_pages_lock(run_id),
                    commit_guard=lambda: self._guard_managed_commit(run_id),
                ).execute(run, interface)
                return
            if is_domestic and domestic_handler is not None:
                domestic_handler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_data_pages_lock(run_id),
                    commit_guard=lambda: self._guard_managed_commit(run_id),
                ).execute(run, interface)
                return
            if is_specs:
                from app.modules.product_management.sales_spec_sync import execute_specs

                execute_specs(self, run)
                return
            if is_linkage:
                from app.modules.base_data_linkage.task_center import execute_linkage

                execute_linkage(self, run)
                return
            if is_listing:
                from app.modules.listing_rule_config.task_center import execute_listing

                execute_listing(self, run)
                return
            if is_shopify:
                from app.modules.shopify.worker import execute

                execute(self, run, interface.id)
                return
            if is_woo_publish:
                from app.modules.woocommerce_products.auto_publish_task import execute_publish

                execute_publish(self, run)
                return
            if is_woo:
                from app.modules.woocommerce_products.task_center import execute_woo

                execute_woo(self, run)
                return
            if is_data_pages:
                self._execute_data_pages_run(run)
                return

            if is_walmart_bill:
                # 沃尔玛账单一个店一个保存点：心跳必须用独立 session 续锁，不能提交业务事务。
                bill_result = LingxingWalmartBillSyncHandler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_data_pages_lock(run.id),
                ).execute(run, interface)
                # 账单变了 → 只重算成功店里明细真的变了的期（§8.1；重算修复 P0-01）。入队已在
                # 处理器里和明细同一事务提交（评审 P1-1），这里只踢任务。
                self._kick_recalc(
                    run, int(getattr(bill_result, "enqueued", 0) or 0), "walmart_bill_sync"
                )
                return

            if is_fin and fin_handler is not None:
                fin_result = fin_handler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_lock(run.id),
                ).execute(run, interface)
                # 发货单 / 明细 / 出库单内容变了的行（部分店失败时，成功店已提交的页也算）
                # → 只重算这些行所在的期；入队已和各页数据一起提交（评审 P1-1）
                self._after_recalc_enqueued(
                    run, fin_result.affected, fin_result.enqueued, f"{run.interface_key}_sync"
                )
                return

            if is_wfs_cost_flow:
                flow_result = LingxingWfsCostValuationSyncHandler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_lock(run.id),
                ).execute(run, interface)
                # 成本计价流水整段替换只在批次成功时生效；入队和替换同一事务提交（评审 P1-1）
                if flow_result.status == "succeeded":
                    self._after_recalc_enqueued(
                        run, flow_result.affected, flow_result.enqueued, "wfs_cost_flow_sync"
                    )
                return

            if is_pmc_wfs and pmc_wfs_handler is not None:
                # 整窗拉完、条数与去重后单数都对上才一次事务写入；
                # 写入前在同一事务里锁租约行（#452 P2-2），租约过期就不续也不写（#452 复审）
                pmc_wfs_handler(
                    self.session,
                    heartbeat=lambda: self._renew_live_lease(run.id, commit=True),
                    commit_guard=lambda: self._renew_live_lease(run.id, commit=False),
                ).execute(run, interface)
                return

            if is_wfs_creation:
                # 每个创建操作一条明细；续租用独立 session，不提交业务事务
                from app.modules.pmc_wfs.creation_task import WfsCreationResultPollHandler

                WfsCreationResultPollHandler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_data_pages_lock(run.id),
                ).execute(run, interface)
                return

            if is_walmart_wfs_fee:
                WalmartWfsFeeReportsHandler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_data_pages_lock(run.id),
                ).execute(run, interface)
                return

            if is_walmart_sem:
                # 独立续租不提交业务事务；最终写入必须在同一事务中持有租约锁。
                WalmartSemSyncHandler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_sem_lock(run_id),
                    commit_guard=lambda: self._renew_sem_lease(self.session, run_id),
                ).execute(run, interface)
                return

            if is_fx:
                LingxingFxRateSyncHandler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_lock(run.id),
                ).execute(run, interface)
                return

            if is_wfs:
                wfs_handler = (
                    LingxingWfsSettlementV2SyncHandler
                    if interface.handler_key == LingxingWfsSettlementV2SyncHandler.handler_key
                    else LingxingWfsSettlementSyncHandler
                )
                wfs_handler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_lock(run.id),
                ).execute(run, interface)
                return

            if is_productlist:
                result = LingxingProductListSyncHandler(
                    self.session,
                    heartbeat=lambda: self._heartbeat_lock(run.id),
                ).execute(run, interface)
                if getattr(result, "status", None) == "succeeded":
                    child_run = self._queue_product_info_child_run(run)
                    # Parallel mode queues the durable child through the same
                    # reservation path instead of consuming a slot recursively.
                    if not parallel and child_run is not None and child_run.status == "queued":
                        self.execute(child_run.id)
                return

            if not is_productinfo:
                self._fail(run, "SYNC_HANDLER_NOT_EXECUTABLE")
                return

            plan = self.load_or_freeze_product_info_plan(run)
            if plan is None:
                return

            with product_info_client() as client:
                LingxingProductInfoExecutor(
                    self.session,
                    client=client,
                    heartbeat=lambda: self._heartbeat_lock(run.id),
                ).execute_existing_run(
                    run=run,
                    plan=plan,
                )
        except SoftTimeLimitExceeded:
            self.session.rollback()
            recovered = self.repository.get_run_for_update(run_id)
            if recovered is not None and recovered.status == "running":
                self._fail(recovered, "SYNC_EXECUTION_TIMEOUT")
        except (
            DataPagesRealSyncError,
            ProductInfoOneTimeRunError,
            WfsSettlementSyncError,
            FxRateSyncError,
            WalmartBillSyncError,
            FinSyncError,
            WfsCostValuationSyncError,
            PmcWfsSyncError,
        ) as error:
            self.session.rollback()
            recovered = self.repository.get_run_for_update(run_id)
            if recovered is not None and recovered.status == "running":
                self._fail(recovered, _safe_error_code(error))
        except Exception:
            self.session.rollback()
            recovered = self.repository.get_run_for_update(run_id)
            if recovered is not None and recovered.status == "running":
                self._fail(recovered, "SYNC_EXECUTION_FAILED")
            raise
        finally:
            # A nonterminal return must not orphan its run. If status persistence
            # fails, retain the lease for the recovery sweep.
            try:
                self.session.rollback()
                recovered = self.repository.get_run_for_update(run_id)
                if not yielded_delivery and recovered is not None and recovered.status == "running":
                    self._fail(recovered, "SYNC_HANDLER_NON_TERMINAL")
                if recovered is not None and recovered.status in {
                    "succeeded",
                    "failed",
                    "canceled",
                }:
                    current_lock = self.repository.get_lock_for_run(run_id)
                    if current_lock is not None:
                        self.repository.delete_lock(current_lock)
                    self.session.commit()
                else:
                    self.session.rollback()
            except Exception:
                self.session.rollback()
                raise

    def _queue_product_info_child_run(
        self,
        parent_run: IntegrationSyncRun,
    ) -> IntegrationSyncRun | None:
        """Queue ProductInfo as the second phase of Product Management sync."""

        interface = self.repository.get_interface_by_key("lingxing", "batchGetProductInfo")
        if interface is None:
            self.repository.add_event(
                IntegrationSyncRunEvent(
                    run_id=parent_run.id,
                    sequence_no=self.repository.next_event_sequence(parent_run.id),
                    event_type="dependency_missing",
                    from_status=parent_run.status,
                    to_status=parent_run.status,
                    message_code="PRODUCT_INFO_INTERFACE_MISSING",
                    safe_details=None,
                    occurred_at=utc_now(),
                    actor_ref="worker",
                )
            )
            self.session.commit()
            return None

        config = self.repository.get_config_by_scope(
            interface.id,
            parent_run.source_account_ref,
        )
        idempotency_key = f"product-management:{parent_run.id}:batchGetProductInfo"
        existing = self.repository.find_run_by_idempotency(idempotency_key)
        if existing is not None:
            return existing

        child = IntegrationSyncRun(
            config_id=config.id if config is not None else None,
            interface_id=interface.id,
            provider=interface.provider,
            interface_key=interface.interface_key,
            source_account_ref=parent_run.source_account_ref,
            trigger_type=parent_run.trigger_type,
            status="queued",
            parent_run_id=parent_run.id,
            retry_of_run_id=None,
            idempotency_key=idempotency_key,
            requested_by=parent_run.requested_by or "worker",
            request_id=parent_run.request_id,
            reason="product_management_detail_sync",
            window_start=parent_run.window_start,
            window_end=parent_run.window_end,
            queued_at=utc_now(),
            work_items_total=0,
            work_items_succeeded=0,
            work_items_failed=0,
            records_seen=0,
            records_written=0,
        )
        self.repository.add_run(child)
        self.repository.add_event(
            IntegrationSyncRunEvent(
                run_id=child.id,
                sequence_no=1,
                event_type="state_transition",
                from_status=None,
                to_status="queued",
                message_code="SYNC_RUN_QUEUED",
                safe_details={"parent_interface_key": parent_run.interface_key},
                occurred_at=utc_now(),
                actor_ref="worker",
            )
        )
        self.session.commit()
        return child

    def _execute_data_pages_run(self, run: IntegrationSyncRun) -> None:
        """Execute configured DATA-PAGES business tasks.

        Six frontend-configurable Data Pages tasks are executable:
        - walmartListingList: store + listing + Listing MART.
        - saleStatPageList: sales + orders + Daily Sales/Profit MARTs.
        - walmartReturnOrderList: refunds + Daily Sales/Profit MARTs.
        - walmartAdItemSpList/SbList/SvList: independent ad reports + Daily Sales/Profit MARTs.
        Raw child interfaces remain visible for governance but are not standalone
        production schedules.
        """

        if run.interface_key == "walmartListingList":
            self._execute_listing_management_run(run)
            return

        config = None
        if run.config_id is not None:
            config = self.repository.get_config(run.config_id, frozenset({run.source_account_ref}))

        days = self._data_pages_business_dates_for_run(run, config)
        if not days:
            self._fail(run, "DATA_PAGES_RUN_DATE_RANGE_INVALID")
            return

        page_size = (
            config.page_size
            if config is not None and config.page_size is not None
            else DATA_PAGES_DEFAULT_PAGE_SIZE
        )
        if not 1 <= page_size <= 200:
            self._fail(run, "DATA_PAGES_PAGE_SIZE_INVALID")
            return

        # Freeze the original refund-event dates before execution. A retry must
        # repeat the failed historical dates, not drift to the current last 7 days.
        if (
            (run.interface_key == "walmartReturnOrderList" or run.interface_key in AD_INTERFACES)
            and run.window_start is None
            and run.window_end is None
            and len(days) == (days[-1] - days[0]).days + 1
        ):
            run.window_start = datetime.combine(days[0], time.min, tzinfo=DATA_PAGES_LA_TZ)
            run.window_end = datetime.combine(days[-1], time.max, tzinfo=DATA_PAGES_LA_TZ)
        run.work_items_total = len(days)
        self.session.commit()

        records_seen = 0
        records_written = 0
        mart_failures: list[DataPagesMartInvariantError] = []
        capture_failures: list[DataPagesMartInvariantError] = []

        with data_pages_client() as client:
            for business_date in days:
                runner = DataPagesRealSyncRunner(
                    session=self.session,
                    client=client,
                    source_account_ref=run.source_account_ref,
                    business_date=business_date,
                    page_size=page_size,
                    campaign_type=DATA_PAGES_DEFAULT_CAMPAIGN_TYPE,
                    max_advertisers=DATA_PAGES_DEFAULT_MAX_ADVERTISERS,
                    heartbeat=lambda: self._heartbeat_data_pages_lock(run.id),
                )
                # Freeze the exact attempted LA day, even for unbounded scheduled runs.
                from app.modules.integration_sync.listing_daily_coverage import (
                    COVERAGE_EVENT,
                    start_receipt,
                )

                self._event(
                    run.id,
                    "running",
                    "running",
                    COVERAGE_EVENT,
                    safe_details=start_receipt(business_date),
                )
                self.session.commit()
                try:
                    summary = self._execute_data_pages_interface(
                        run.interface_key, runner, run_id=run.id
                    )
                except DataPagesMartInvariantError as error:
                    self.session.rollback()
                    active_run = self.repository.get_run_for_update(run.id)
                    if active_run is None or active_run.status != "running":
                        return
                    source_committed = bool(getattr(runner, "_source_fact_commit_completed", False))
                    if source_committed:
                        # An independent SEM attribution failure must not strand standard
                        # SP ad costs in a stale Daily Sales snapshot. Recover only the
                        # already-existing sales rows, keeping SEM pending for review.
                        sp_recovery_status = "not_applicable"
                        if (
                            run.interface_key in AD_INTERFACES
                            and error.code == "DATA_PAGES_SEM_SPEND_UNATTRIBUTED"
                        ):
                            try:
                                recover_standard_ad_spend(
                                    self.session,
                                    active_run.source_account_ref,
                                    error.business_date or business_date,
                                )
                                self.session.commit()
                                sp_recovery_status = "recovered"
                            except Exception:
                                self.session.rollback()
                                sp_recovery_status = "failed"
                            # Record a durable audit event even when SP recovery rolled back.
                            active_run = self.repository.get_run_for_update(run.id)
                            if active_run is None or active_run.status != "running":
                                return
                            self._event(
                                active_run.id,
                                "running",
                                "running",
                                "DATA_PAGES_SP_AD_SPEND_RECOVERED"
                                if sp_recovery_status == "recovered"
                                else "DATA_PAGES_SP_AD_SPEND_RECOVERY_FAILED",
                                safe_details={
                                    "business_date": (
                                        error.business_date or business_date
                                    ).isoformat(),
                                },
                            )
                        mart_failures.append(error)
                        # Capture is durable even when the financial MART is rolled back.
                        # Count those source rows exactly once; do not count failed MART writes.
                        records_seen += self._data_pages_source_row_count(runner.summary)
                    else:
                        capture_failures.append(error)
                    self.repository.record_business_anomaly(
                        run_id=active_run.id,
                        account=active_run.source_account_ref,
                        interface_key=active_run.interface_key,
                        business_date=error.business_date or business_date,
                        error_code=error.code,
                        details={
                            "phase": "financial_validation"
                            if source_committed
                            else "source_processing",
                            "financial_status": "pending" if source_committed else "not_ready",
                            "sp_recovery_status": sp_recovery_status
                            if source_committed
                            else "not_applicable",
                        },
                    )
                    if error.code == "DATA_PAGES_CONFIRMED_SAMPLE_EXCEEDS_SALESTAT":
                        self.repository.record_sample_exceedance_details(
                            run_id=active_run.id,
                            account=active_run.source_account_ref,
                            interface_key=active_run.interface_key,
                            business_date=error.business_date or business_date,
                        )
                    self._event(
                        active_run.id,
                        "running",
                        "running",
                        error.code,
                        safe_details={
                            "business_date": (error.business_date or business_date).isoformat(),
                        },
                    )
                    self.session.commit()
                    continue

                if run.interface_key in AD_INTERFACES:
                    records_seen += summary.report_rows
                    records_written += summary.report_written
                else:
                    records_seen += self._data_pages_source_row_count(summary)
                    records_written += (
                        summary.mart_daily_sales_rows
                        + summary.mart_order_profit_rows
                        + summary.mart_listing_rows
                    )
                self._heartbeat_data_pages_lock(run.id)

        completed = self.repository.get_run_for_update(run.id)
        if completed is None:
            return
        from_status = completed.status
        # A financial MART invariant must not undo completed source ingestion.
        # Its exception is tracked independently and invalid MART writes stay rolled back.
        completed.status = "failed" if capture_failures else "succeeded"
        completed.finished_at = utc_now()
        completed.work_items_succeeded = len(days) - len(capture_failures)
        completed.work_items_failed = len(capture_failures)
        completed.records_seen = records_seen
        completed.records_written = records_written
        completed.error_code = capture_failures[0].code if capture_failures else None
        completed.error_message = (
            "source processing failed; capture not confirmed" if capture_failures else None
        )
        self._event(
            completed.id,
            from_status,
            completed.status,
            capture_failures[0].code
            if capture_failures
            else "SYNC_CAPTURE_SUCCEEDED_WITH_FINANCIAL_ANOMALIES"
            if mart_failures
            else "SYNC_RUN_SUCCEEDED",
            safe_details=(
                {
                    "failed_capture_dates": len(capture_failures),
                    "pending_financial_dates": len(mart_failures),
                }
                if capture_failures or mart_failures
                else None
            ),
        )
        self.session.commit()

    @staticmethod
    def _data_pages_source_row_count(summary: DataPagesRealSyncSummary) -> int:
        """Count durable source rows, independent of financial MART publication."""
        return (
            summary.store_rows
            + summary.listing_rows
            + summary.advertiser_rows
            + summary.sales_rows
            + summary.order_rows
            + summary.refund_rows
            + summary.ad_rows
        )

    def _execute_data_pages_interface(
        self,
        interface_key: str,
        runner: DataPagesRealSyncRunner,
        *,
        run_id: UUID | None = None,
    ) -> DataPagesRealSyncSummary:
        """Run only the dataset represented by the configured task."""

        def heartbeat() -> None:
            if runner.heartbeat is not None:
                runner.heartbeat()

        if interface_key in {"saleStatPageList", "walmartReturnOrderList"}:
            stores = runner._fetch_offset_all(
                "seller_list_multi_platform",
                runner._seller_body,
                minimum_page_size=20,
            )
            runner.store_ids = tuple(
                dict.fromkeys(
                    value
                    for row in stores
                    if (value := str(row.get("store_id") or row.get("sid") or "").strip())
                )
            )
            if not runner.store_ids:
                raise ValueError("Data Pages store scope is empty")
            heartbeat()
            runner.summary.store_rows = runner._write_stores(stores)

        sample_isolation: SampleIsolation | None = None
        if interface_key == "saleStatPageList":
            sales_rows: list[dict[str, Any]] = []
            for result_type in (1, 2, 3):
                rows = runner._fetch_page_all(
                    "sale_stat_page_list",
                    lambda page, size, result_type=result_type: runner._sale_stat_body(
                        page,
                        size,
                        result_type,
                    ),
                    body_suffix=f"result_type={result_type}",
                )
                sales_rows.extend({**row, "_result_type": result_type} for row in rows)
            orders = runner._fetch_offset_all(
                "order_v2_list",
                runner._order_body,
                minimum_page_size=20,
            )
            heartbeat()
            runner.summary.sales_rows = runner._write_sales(sales_rows)
            heartbeat()
            if run_id is not None:
                sample_isolation = SampleIsolation(
                    self.session, runner.source_account_ref, runner.business_date, run_id
                )
                runner._sample_isolation = sample_isolation
            # Verify protected samples before ordinary order writes: a disputed
            # provider Item ID must not abort the unrelated order capture.
            runner.summary.sample_rows = runner._write_sample_orders(orders)
            heartbeat()
            order_facts = (
                sample_isolation.filter_order_facts(orders) if sample_isolation else orders
            )
            runner.summary.order_rows = runner._write_orders(order_facts)
            heartbeat()
            runner.summary.order_unresolved_rows += runner._resolve_order_items()
            heartbeat()
            runner.summary.sample_unresolved_rows += runner._resolve_sample_items()
            if sample_isolation is not None:
                runner._sample_affected_business_dates = tuple(
                    sorted(sample_isolation.affected_days)
                )
            # Unconfirmed sample candidates never fail the entire multi-store
            # sales sync. They remain excluded from financial aggregation.

        elif interface_key == "walmartReturnOrderList":
            refunds = runner._fetch_return_all()
            if getattr(runner.summary, "return_permission_403", False):
                # A denied provider request must not masquerade as an empty, successful day.
                raise DataPagesRealSyncError("DATA_PAGES_REFUND_PERMISSION_DENIED")
            heartbeat()
            runner.summary.refund_rows = runner._write_refunds(refunds)
            heartbeat()
            runner.summary.refund_unresolved_rows = runner._resolve_refund_items()
            heartbeat()
            runner._reprice_refunds()

            # Refund facts and their source-store scope are a durable ingestion phase.
            # Do not roll back the facts when an affected purchase day's financial
            # MART fails its independent SEM, sample, or replay invariants.
            if run_id is not None:
                self._event(
                    run_id,
                    "running",
                    "running",
                    "SYNC_REFUND_FACTS_COMMITTED",
                    safe_details={
                        "business_date": runner.business_date.isoformat(),
                        "refund_rows": runner.summary.refund_rows,
                        "refund_unresolved_rows": runner.summary.refund_unresolved_rows,
                        "affected_purchase_days": len(
                            getattr(runner, "_refund_affected_business_dates", ())
                        ),
                        "purchase_dates": [
                            day.isoformat()
                            for day in getattr(runner, "_refund_affected_business_dates", ())
                        ],
                    },
                )
            if run_id is not None:
                for purchase_day in sorted(
                    set(
                        (
                            runner.business_date,
                            *getattr(runner, "_refund_affected_business_dates", ()),
                        )
                    )
                ):
                    self._event(
                        run_id,
                        "running",
                        "running",
                        "SYNC_REFUND_MART_PENDING",
                        safe_details={"business_date": purchase_day.isoformat()},
                    )
            self.session.commit()

        elif interface_key in AD_INTERFACES:
            runner.campaign_type = AD_INTERFACES[interface_key]
            advertisers = runner._fetch_page_all(
                "walmart_advertiser_list",
                runner._advertiser_body,
            )
            runner.advertiser_ids = tuple(
                dict.fromkeys(
                    value
                    for row in advertisers
                    if (
                        value := str(
                            row.get("advertiserId") or row.get("advertiser_id") or ""
                        ).strip()
                    )
                )
            )
            if (
                not runner.advertiser_ids
                or len(runner.advertiser_ids) != len(advertisers)
                or len(runner.advertiser_ids) > runner.max_advertisers
            ):
                raise DataPagesRealSyncError("ADS_ADVERTISER_SCOPE_INCOMPLETE")
            ad_rows = []
            for advertiser_id in runner.advertiser_ids:
                ad_rows.extend(runner._fetch_ads_all(advertiser_id))
            heartbeat()
            runner.summary.advertiser_rows = runner._write_advertisers(advertisers)
            heartbeat()
            if run_id is None:
                raise DataPagesRealSyncError("ADS_RUN_REQUIRED")
            snapshot = stage_report(runner, run_id, ad_rows)
            runner.summary.report_rows = len(ad_rows)
            if snapshot is None:
                self._event(
                    run_id,
                    "running",
                    "running",
                    "ADS_WAITING_FOR_REPORTS",
                    safe_details={
                        "business_date": runner.business_date.isoformat(),
                        "ad_type": runner.campaign_type,
                        "rows": len(ad_rows),
                    },
                )
                self.session.commit()
                return runner.summary
            ad_rows = snapshot
            self._event(
                run_id,
                "running",
                "running",
                "ADS_DAILY_SNAPSHOT_READY",
                safe_details={
                    # References only. The existing commit publishes the snapshot
                    # and these replay pointers together, without new SQL or I/O.
                    "sp_observations": [
                        [str(blob), seen.isoformat()]
                        for parser, blob, seen, _ in getattr(runner, "_foundation_ad_pages", ())
                        if parser == "walmart_ad_item_sp_list"
                    ],
                    "business_date": runner.business_date.isoformat(),
                    "ad_type": runner.campaign_type,
                    "rows": len(ad_rows),
                },
            )
            heartbeat()
            runner.summary.ad_rows = runner._write_ads(ad_rows)
            heartbeat()
            runner._resolve_ads(ad_rows)
            if runner.summary.ad_unresolved_positive_spend:
                self._event(
                    run_id,
                    "running",
                    "running",
                    "ADS_DAILY_ALLOCATION_PENDING",
                    safe_details={
                        "business_date": runner.business_date.isoformat(),
                        "unresolved_rows": runner.summary.ad_unresolved_rows,
                        "pending_usd": str(runner.summary.ad_unresolved_positive_spend),
                    },
                )

        else:
            raise ValueError("unsupported Data Pages interface")

        # Commit provider facts before financial MART validation. Financial failures
        # then roll back only the MART transaction, never already-captured facts.
        # An incomplete provider request still rolls back via the outer exception path.
        self.session.commit()
        runner._source_fact_commit_completed = True
        heartbeat()
        if interface_key in AD_INTERFACES:
            # Source facts are already durable. Extension errors cannot undo them.
            try:
                from app.modules.new_products.sku_ad_foundation_runtime import after_ad_fact_commit

                after_ad_fact_commit(runner, ad_rows)
            except Exception as exc:
                import logging

                self.session.rollback()
                logging.getLogger(__name__).warning(
                    "foundation_ad_hook_failed error_type=%s", type(exc).__name__
                )
            # A missed notification is recovered from published coverage by the sweep.
            try:
                from app.modules.integration_sync.ad_campaign_tasks import notify_day

                notify_day(runner.source_account_ref, runner.business_date)
            except Exception as exc:
                logger.warning("campaign_notice_failed error_type=%s", type(exc).__name__)
            heartbeat()
        runner.summary.mart_daily_sales_rows = runner._refresh_daily_sales_mart()
        heartbeat()
        runner.summary.mart_order_profit_rows = runner._refresh_order_profit_mart()
        if interface_key == "walmartReturnOrderList" and run_id is not None:
            for purchase_day in sorted(
                set(
                    (
                        runner.business_date,
                        *getattr(runner, "_refund_affected_business_dates", ()),
                    )
                )
            ):
                self._event(
                    run_id,
                    "running",
                    "running",
                    "SYNC_REFUND_MART_VALIDATED",
                    safe_details={"business_date": purchase_day.isoformat()},
                )
        if sample_isolation is not None and run_id is not None:
            for day in sorted(sample_isolation.affected_days):
                complete_sample_financial_review(
                    self.session, runner.source_account_ref, day, run_id
                )
            if sample_isolation.conflicted:
                self._event(
                    run_id,
                    "running",
                    "running",
                    "DATA_PAGES_SAMPLE_EVIDENCE_ISOLATED",
                    safe_details={
                        "business_date": runner.business_date.isoformat(),
                        "isolated_lines": len(sample_isolation.conflicted),
                    },
                )
        # Publish the receipt in the very transaction that validates the MART.
        # A failed refresh rolls back this receipt, while the start marker survives.
        if run_id is not None:
            from app.modules.integration_sync.listing_daily_coverage import (
                COVERAGE_EVENT,
                completed_receipt,
            )

            self._event(
                run_id,
                "running",
                "running",
                COVERAGE_EVENT,
                safe_details=completed_receipt(
                    interface_key,
                    runner,
                    sample_conflicted=bool(
                        sample_isolation is not None and sample_isolation.conflicted
                    ),
                ),
            )
        self.session.commit()
        return runner.summary

    def _execute_listing_management_run(self, run: IntegrationSyncRun) -> None:
        """Refresh Store/Listings and Listing Management MART only."""

        config = None
        if run.config_id is not None:
            config = self.repository.get_config(run.config_id, frozenset({run.source_account_ref}))

        page_size = (
            config.page_size
            if config is not None and config.page_size is not None
            else DATA_PAGES_DEFAULT_PAGE_SIZE
        )
        if not 1 <= page_size <= 200:
            self._fail(run, "DATA_PAGES_PAGE_SIZE_INVALID")
            return

        run.work_items_total = 1
        self.session.commit()

        business_date = datetime.now(DATA_PAGES_LA_TZ).date()

        with data_pages_client() as client:
            runner = DataPagesRealSyncRunner(
                session=self.session,
                client=client,
                source_account_ref=run.source_account_ref,
                business_date=business_date,
                page_size=page_size,
                campaign_type=DATA_PAGES_DEFAULT_CAMPAIGN_TYPE,
                max_advertisers=DATA_PAGES_DEFAULT_MAX_ADVERTISERS,
                heartbeat=lambda: self._heartbeat_lock(run.id),
            )
            stores = runner._fetch_offset_all(
                "seller_list_multi_platform",
                runner._seller_body,
                minimum_page_size=20,
            )
            listings = runner._fetch_offset_all("walmart_listing_list", runner._listing_body)

            runner.summary.store_rows = runner._write_stores(stores)
            runner.summary.listing_rows = runner._write_listings(listings)
            self._heartbeat_lock(run.id)
            created_since = utc_now()
            runner.summary.mart_listing_rows = runner._refresh_listing_mart()
            runner.session.commit()
            notify_listing_inventory_synced(runner.session, runner.summary.listing_rows)

        # Independent transaction: do not roll back the successful source sync
        # or replay its full daily evaluation when initialization is deferred.
        from app.modules.listing_rule_config.workflow_event_hooks import (
            initialize_new_listing_startups,
        )

        try:
            initialized = initialize_new_listing_startups(
                self.session,
                source_account_ref=run.source_account_ref,
                created_since=created_since,
                now=utc_now(),
            )
            self.session.commit()
            if initialized:
                logger.info("LISTING_NEW_STARTUPS_INITIALIZED count=%s", initialized)
        except SoftTimeLimitExceeded:
            self.session.rollback()
            raise
        except Exception:
            self.session.rollback()
            logger.warning("LISTING_NEW_STARTUPS_DEFERRED_TO_DAILY_EVALUATION")

        completed = self.repository.get_run_for_update(run.id)
        if completed is None:
            return
        from_status = completed.status
        completed.status = "succeeded"
        completed.finished_at = utc_now()
        completed.work_items_succeeded = 1
        completed.work_items_failed = 0
        completed.records_seen = runner.summary.store_rows + runner.summary.listing_rows
        completed.records_written = runner.summary.mart_listing_rows
        completed.error_code = None
        completed.error_message = None
        self._event(completed.id, from_status, "succeeded", "SYNC_RUN_SUCCEEDED")
        self.session.commit()

    def _data_pages_business_dates_for_run(
        self,
        run: IntegrationSyncRun,
        config: IntegrationSyncConfig | None = None,
    ) -> tuple[date, ...]:
        # Legacy refund runs did not freeze their date window. Recover only
        # dates proven by durable refund capture events on the original Run.
        if (
            run.interface_key == "walmartReturnOrderList"
            and run.retry_of_run_id is not None
            and run.window_start is None
            and run.window_end is None
        ):
            persisted_days = self.repository.refund_capture_business_dates(
                run.retry_of_run_id, run.source_account_ref
            )
            if persisted_days:
                if len(persisted_days) > DATA_PAGES_MAX_BACKFILL_DAYS + 1:
                    return ()
                return persisted_days
            # No trusted date evidence: fail closed rather than silently
            # replaying today's unrelated last-seven-day window.
            return ()
        if run.window_start is not None or run.window_end is not None:
            if run.window_start is None or run.window_end is None:
                return ()
            start = _as_la_date(run.window_start)
            end = _as_la_date(run.window_end)
            if end < start:
                return ()
            if (end - start).days > DATA_PAGES_MAX_BACKFILL_DAYS:
                return ()
            return tuple(_date_range(start, end))

        default_days = 2
        if run.interface_key == "saleStatPageList":
            default_days = 3
        elif run.interface_key == "walmartReturnOrderList":
            default_days = 7
        elif run.interface_key in AD_INTERFACES:
            default_days = 3

        configured_days = config.max_pages if config is not None else None
        if configured_days is None or configured_days < 1 or configured_days > 14:
            configured_days = default_days

        backfill_days = max(1, min(configured_days, DATA_PAGES_MAX_BACKFILL_DAYS))
        today = datetime.now(DATA_PAGES_LA_TZ).date()
        start = today - timedelta(days=backfill_days - 1)
        return tuple(_date_range(start, today))

    def load_or_freeze_product_info_plan(
        self,
        run: IntegrationSyncRun,
    ) -> BatchPlan | None:
        """Return persisted plan, freezing active identity membership exactly once."""
        work_items = self.repository.list_work_items_for_run(run.id)
        batch_items = self.repository.list_batch_items_for_run(run.id)

        if work_items or batch_items:
            if not work_items or not batch_items:
                self._fail(run, "SYNC_FROZEN_PLAN_INVALID")
                return None
            run.work_items_total = len(work_items)
            return BatchPlan(tuple(work_items), tuple(batch_items))

        ids = self.repository.list_active_lingxing_sku_ids(run.source_account_ref)
        if not ids:
            self._fail(run, "SYNC_IDENTITY_SET_EMPTY")
            return None

        batch_size = self.repository.batch_size_for_run(run) or PRODUCT_INFO_BATCH_SIZE
        if not 1 <= batch_size <= PRODUCT_INFO_BATCH_SIZE:
            self._fail(run, "SYNC_BATCH_SIZE_INVALID")
            return None

        plan = LingxingBatchGetProductInfoSyncHandler().build_plan(
            run_id=run.id,
            source_account_ref=run.source_account_ref,
            lingxing_sku_ids=ids,
            batch_size=batch_size,
        )
        try:
            self.repository.add_work_items(plan.work_items)
            self.repository.add_batch_items(plan.batch_items)
            run.work_items_total = len(plan.work_items)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return plan

    def _heartbeat_lock(self, run_id: UUID) -> None:
        # Renew before outbound/provider publication work so another worker
        # cannot mistake a healthy long-running run for an expired lease.
        lock = self.repository.get_lock_for_run_for_update(run_id)
        if lock is None:
            raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")
        now = utc_now()
        lock.heartbeat_at = now
        lock.expires_at = now + LOCK_LEASE_DURATION
        self.session.commit()

    @staticmethod
    def _heartbeat_data_pages_lock(run_id: UUID, *, lock_timeout_ms: int | None = None) -> None:
        """Renew a DATA-PAGES lease without committing its business-day transaction."""

        heartbeat_session = get_session_factory()()
        try:
            if lock_timeout_ms is not None:
                heartbeat_session.execute(
                    text("SELECT set_config('lock_timeout', :timeout, true)"),
                    {"timeout": f"{lock_timeout_ms}ms"},
                )
            repository = IntegrationSyncRepository(heartbeat_session)
            lock = repository.get_lock_for_run_for_update(run_id)
            if lock is None:
                raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")
            now = utc_now()
            lock.heartbeat_at = now
            lock.expires_at = now + LOCK_LEASE_DURATION
            heartbeat_session.commit()
        except Exception:
            heartbeat_session.rollback()
            raise
        finally:
            heartbeat_session.close()

    @staticmethod
    def _renew_sem_lease(session: Session, run_id: UUID) -> None:
        """Fence SEM dispatch/commit on an existing, still-live task lease."""
        with session.no_autoflush:
            lock = IntegrationSyncRepository(session).get_lock_for_run_for_update(run_id)
            if lock is None:
                raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")
            # Production sessions do not expire on commit; another session may
            # have renewed this ORM row. Re-read under the acquired row lock.
            session.refresh(lock, attribute_names=["expires_at"])
        now = utc_now()
        if lock.expires_at <= now:
            raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")
        lock.heartbeat_at = now
        lock.expires_at = now + SEM_LOCK_LEASE_DURATION

    @staticmethod
    def _heartbeat_sem_lock(run_id: UUID) -> None:
        with get_session_factory()() as heartbeat_session:
            SyncRunExecutionService._renew_sem_lease(heartbeat_session, run_id)
            heartbeat_session.commit()

    def _renew_live_lease(self, run_id: UUID, *, commit: bool) -> None:
        """Renew only a lease that has not expired yet (PMC WFS, #452 re-review).

        An expired lease may already be handed to another worker even while lease recovery
        has not removed the row, so it is never renewed: the caller stops and writes nothing.
        ``commit=False`` keeps the caller's transaction open (fence before the ODS commit).
        """
        with self.session.no_autoflush:
            lock = self.repository.get_lock_for_run_for_update(run_id)
            if lock is None:
                raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")
            self.session.refresh(lock, attribute_names=["expires_at"])
        now = utc_now()
        if lock.expires_at <= now:
            raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")
        lock.heartbeat_at = now
        lock.expires_at = now + LOCK_LEASE_DURATION
        if commit:
            self.session.commit()

    def _guard_managed_commit(self, run_id: UUID) -> None:
        """Fence managed business commits against concurrent lease recovery."""
        with self.session.no_autoflush:
            lock = self.repository.get_lock_for_run_for_update(run_id)
        if lock is None:
            raise ProductInfoOneTimeRunError("SYNC_LOCK_LEASE_LOST")
        now = utc_now()
        lock.heartbeat_at = now
        lock.expires_at = now + LOCK_LEASE_DURATION
        # The caller owns the transaction; never commit business changes here.

    def _fail(self, run: IntegrationSyncRun, error_code: str) -> None:
        from_status = run.status
        now = utc_now()
        if from_status == "running":
            work_items = self.repository.list_running_work_items_for_update(run.id)
            for work in work_items:
                work.status = "failed"
                work.finished_at = now
                work.error_code = error_code
                work.error_message = "同步执行失败"
            if work_items:
                run.work_items_failed += len(work_items)
        run.status = "failed"
        run.finished_at = now
        run.error_code = error_code
        run.error_message = "同步执行失败"
        self._event(run.id, from_status, "failed", error_code)
        self.session.commit()

    def _after_recalc_enqueued(
        self, run: IntegrationSyncRun, keys: AffectedKeys, enqueued: int, reason: str
    ) -> None:
        """成本数据同步后（#377 终审；评审 P1-1）：受影响的期已由处理器和数据同一事务写进队列，
        这里只做两件事——有拿不到 MSKU / 订单号的行：不投递那部分、不退回全量，记日志和运行事件
        ORDER_REVIEW_RECALC_MANUAL_NEEDED，财务在页面「重算」补；有入队就踢任务。出错只记日志。
        """
        try:
            if keys.unresolved:
                logger.warning(
                    "order review recalc needs manual run (%s): unresolved_rows=%s",
                    reason,
                    keys.unresolved,
                )
                self._recalc_event(run, "ORDER_REVIEW_RECALC_MANUAL_NEEDED", keys.summary())
        except Exception:
            self.session.rollback()
            logger.warning("order review recalc event failed (%s)", reason)
        self._kick_recalc(run, enqueued, reason)

    def _kick_recalc(self, run: IntegrationSyncRun, enqueued: int, reason: str) -> None:
        """队列行已提交，踢一次任务；踢失败记运行事件 ORDER_REVIEW_RECALC_KICK_FAILED，由 Beat
        的 sweep 最迟 10 分钟内补上（入队不会因踢失败丢）。"""
        if not enqueued:
            return
        try:
            if not kick_order_review_recalc(reason=reason):
                self._recalc_event(run, "ORDER_REVIEW_RECALC_KICK_FAILED", {"reason": reason})
        except Exception:
            self.session.rollback()
            logger.warning("order review recalc kick failed (%s)", reason)

    def _recalc_event(self, run: IntegrationSyncRun, code: str, details: dict[str, object]) -> None:
        self.repository.add_event(
            IntegrationSyncRunEvent(
                run_id=run.id,
                sequence_no=self.repository.next_event_sequence(run.id),
                event_type="order_review_recalc",
                from_status=None,
                to_status=None,
                message_code=code,
                safe_details=details,
                occurred_at=utc_now(),
                actor_ref="worker",
            )
        )
        self.session.commit()

    def _event(
        self,
        run_id: UUID,
        from_status: str | None,
        to_status: str,
        message_code: str,
        safe_details: dict[str, object] | None = None,
    ) -> None:
        self.repository.add_event(
            IntegrationSyncRunEvent(
                run_id=run_id,
                sequence_no=self.repository.next_event_sequence(run_id),
                event_type="state_transition",
                from_status=from_status,
                to_status=to_status,
                message_code=message_code,
                safe_details=safe_details,
                occurred_at=utc_now(),
                actor_ref="worker",
            )
        )


def _as_la_date(value: datetime) -> date:
    if value.tzinfo is None:
        return value.date()
    return value.astimezone(DATA_PAGES_LA_TZ).date()


def _date_range(start: date, end: date) -> list[date]:
    days: list[date] = []
    current = start
    while current <= end:
        days.append(current)
        current += timedelta(days=1)
    return days


def _safe_error_code(error: Exception) -> str:
    code = str(error)
    return code if code.isupper() and len(code) <= 128 else "SYNC_EXECUTION_FAILED"
