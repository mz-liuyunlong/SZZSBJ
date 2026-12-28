from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.integration_sync.data_pages_catalog import (
    DATA_PAGES_SYNC_INTERFACE_SPECS,
)
from app.modules.integration_sync.fin_shipping_catalog import FIN_SHIPPING_SYNC_SPECS
from app.modules.integration_sync.finance_approval_catalog import (
    FINANCE_APPROVAL_PROVIDER,
    FINANCE_APPROVAL_SOURCE_REF,
    FINANCE_APPROVAL_SYNC_SPEC,
)
from app.modules.integration_sync.fx_catalog import FX_RATE_SCHEDULE_CRON, FX_RATE_SYNC_SPEC
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationInterfaceDependency,
    IntegrationSyncConfig,
    RawRetentionPolicy,
)
from app.modules.integration_sync.pmc_domestic_catalog import (
    PMC_DOMESTIC_SYNC_INTERFACE_SPECS,
)
from app.modules.integration_sync.pmc_purchase_catalog import (
    PMC_PURCHASE_SYNC_INTERFACE_SPECS,
)
from app.modules.integration_sync.pmc_wfs_catalog import (
    PMC_WFS_SHIPMENT_SCHEDULE_CRONS,
    PMC_WFS_SYNC_INTERFACE_SPECS,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.walmart_bill_catalog import (
    WALMART_BILL_SCHEDULE_CRON,
    WALMART_BILL_SYNC_SPEC,
)
from app.modules.integration_sync.walmart_sem_catalog import (
    WALMART_SEM_PROVIDER,
    WALMART_SEM_SOURCE_REF,
    WALMART_SEM_SYNC_SPEC,
)
from app.modules.integration_sync.walmart_wfs_fee_catalog import (
    WALMART_WFS_FEE_PROVIDER,
    WALMART_WFS_FEE_SOURCE_REF,
    WALMART_WFS_FEE_SYNC_SPEC,
)
from app.modules.integration_sync.wfs_catalog import WFS_SETTLEMENT_SYNC_SPEC
from app.modules.integration_sync.wfs_cost_valuation_catalog import (
    WFS_COST_VALUATION_SYNC_SPEC,
)

# PMC 同步定时（UTC，北京时间 11:xx / 23:xx 和 12:xx / 00:xx，每天 2 次）：8 个接口错开 5 分钟，
# 避开其他领星同步每小时占用的 :05 / :15 / :25 / :45（Rocky 2026-12-12：先低频）。
PMC_SYNC_SCHEDULE_CRONS: dict[str, str] = {
    "domesticWarehouseList": "30 3,15 * * *",
    "domesticInventoryDetails": "35 3,15 * * *",
    "domesticBatchDetailList": "40 3,15 * * *",
    "domesticWarehouseStatement": "50 3,15 * * *",
    "domesticBatchStatementList": "55 3,15 * * *",
    "purchasePlanList": "30 4,16 * * *",
    "purchaseOrderList": "35 4,16 * * *",
    "purchaseReceiptOrderList": "40 4,16 * * *",
}

BootstrapStatus = Literal["created", "updated", "unchanged"]


class ProductListGovernanceBootstrapError(RuntimeError):
    """Safe bootstrap validation error without environment or account values."""


class DataPagesGovernanceBootstrapError(RuntimeError):
    """Safe DATA-PAGES bootstrap validation error without account values."""


class PmcPurchaseGovernanceBootstrapError(RuntimeError):
    """Safe PMC purchase bootstrap validation error without account values."""


class PmcDomesticGovernanceBootstrapError(RuntimeError):
    """Safe PMC domestic bootstrap validation error without account values."""


class SyncInterfaceSpecLike(Protocol):
    """Fields the disabled-catalog bootstrap needs from any static interface spec."""

    @property
    def interface_key(self) -> str: ...
    @property
    def display_name(self) -> str: ...
    @property
    def endpoint_path(self) -> str: ...
    @property
    def request_kind(self) -> str: ...
    @property
    def handler_key(self) -> str: ...
    @property
    def retention_policy_key(self) -> str: ...
    @property
    def default_page_size(self) -> int: ...
    @property
    def default_max_pages(self) -> int: ...
    @property
    def initial_outbound_enabled(self) -> bool: ...
    @property
    def schedule_enabled(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class ProductListGovernanceBootstrapResult:
    interface_status: BootstrapStatus
    retention_policy_status: BootstrapStatus
    sync_config_status: BootstrapStatus
    product_info_interface_status: BootstrapStatus = "unchanged"
    product_info_sync_config_status: BootstrapStatus = "unchanged"


@dataclass(frozen=True, slots=True)
class DataPagesGovernanceBootstrapResult:
    interface_statuses: tuple[BootstrapStatus, ...]
    retention_policy_statuses: tuple[BootstrapStatus, ...]
    sync_config_statuses: tuple[BootstrapStatus, ...]

    @property
    def interfaces_created(self) -> int:
        return self.interface_statuses.count("created")

    @property
    def retention_policies_created(self) -> int:
        return self.retention_policy_statuses.count("created")

    @property
    def sync_configs_created(self) -> int:
        return self.sync_config_statuses.count("created")


PmcPurchaseGovernanceBootstrapResult = DataPagesGovernanceBootstrapResult
PmcDomesticGovernanceBootstrapResult = DataPagesGovernanceBootstrapResult
WfsGovernanceBootstrapResult = DataPagesGovernanceBootstrapResult
PmcWfsShipmentGovernanceBootstrapResult = DataPagesGovernanceBootstrapResult


class IntegrationCatalogService:
    """Idempotent application bootstrap; never runs implicitly at startup."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.repository = IntegrationSyncRepository(session)

    def bootstrap_lingxing_v1(self) -> None:
        try:
            product_list = self._interface(
                interface_key="productList",
                display_name="Lingxing ProductList",
                endpoint_path="/erp/sc/routing/data/local_inventory/productList",
                request_kind="offset_page",
                handler_key="lingxing.product_list_import.v1",
            )
            batch = self._interface(
                interface_key="batchGetProductInfo",
                display_name="Lingxing Batch Product Info",
                endpoint_path="/erp/sc/routing/data/local_inventory/batchGetProductInfo",
                request_kind="id_batch_page",
                handler_key="lingxing.batch_get_product_info.v1",
            )
            if self.repository.get_retention_policy("lingxing-productlist-v1") is None:
                self.repository.add_catalog_record(
                    RawRetentionPolicy(
                        id=uuid4(),
                        policy_key="lingxing-productlist-v1",
                        provider="lingxing",
                        interface_key="productList",
                        hot_retention_days=30,
                        archive_after_days=None,
                        delete_after_days=None,
                        archive_required=False,
                        legal_hold=False,
                        is_active=True,
                    )
                )
            if not self.repository.has_dependency(product_list.id, batch.id):
                self.repository.add_catalog_record(
                    IntegrationInterfaceDependency(
                        id=uuid4(),
                        source_interface_id=product_list.id,
                        target_interface_id=batch.id,
                        dependency_key="lingxing_sku_id",
                        dependency_type="requires_sku_ids",
                        is_required=True,
                    )
                )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_productlist_governance(
        self,
        source_account_ref: str,
    ) -> ProductListGovernanceBootstrapResult:
        source_account_ref = validate_productlist_source_account_ref(source_account_ref)
        try:
            interface = self.repository.get_interface_by_key("lingxing", "productList")
            if interface is None:
                interface = self.repository.add_catalog_record(
                    IntegrationInterface(
                        id=uuid4(),
                        provider="lingxing",
                        interface_key="productList",
                        display_name="Lingxing ProductList",
                        method="POST",
                        endpoint_path="/erp/sc/routing/data/local_inventory/productList",
                        request_kind="offset_page",
                        handler_key="lingxing.product_list_sync.v1",
                        contract_version="v1",
                        outbound_enabled=True,
                    )
                )
                interface_status: BootstrapStatus = "created"
            else:
                interface_status = _apply_approved_values(
                    interface,
                    display_name="Lingxing ProductList",
                    method="POST",
                    endpoint_path="/erp/sc/routing/data/local_inventory/productList",
                    request_kind="offset_page",
                    handler_key="lingxing.product_list_sync.v1",
                    contract_version="v1",
                    outbound_enabled=True,
                )

            policy = self.repository.get_retention_policy_by_key("lingxing-productlist-v1")
            if policy is None:
                policy = self.repository.add_catalog_record(
                    RawRetentionPolicy(
                        id=uuid4(),
                        policy_key="lingxing-productlist-v1",
                        provider="lingxing",
                        interface_key="productList",
                        hot_retention_days=365,
                        archive_after_days=None,
                        delete_after_days=None,
                        archive_required=False,
                        legal_hold=False,
                        is_active=True,
                    )
                )
                retention_policy_status: BootstrapStatus = "created"
            else:
                retention_policy_status = _apply_approved_values(
                    policy,
                    provider="lingxing",
                    interface_key="productList",
                    hot_retention_days=365,
                    archive_after_days=None,
                    delete_after_days=None,
                    archive_required=False,
                    legal_hold=False,
                    is_active=True,
                )

            config = self.repository.get_config_by_scope(interface.id, source_account_ref)
            if config is None:
                # 首次创建仍然默认手动任务；是否自动同步由任务中心配置。
                self.repository.add_catalog_record(
                    IntegrationSyncConfig(
                        id=uuid4(),
                        interface_id=interface.id,
                        source_account_ref=source_account_ref,
                        is_enabled=True,
                        schedule_enabled=False,
                        schedule_cron=None,
                        schedule_timezone="UTC",
                        page_size=1000,
                        max_pages=10000,
                        max_attempts=1,
                        retention_policy_id=policy.id,
                    )
                )
                sync_config_status: BootstrapStatus = "created"
            else:
                # 已有配置是任务中心维护的运行配置，bootstrap 不允许覆盖。
                sync_config_status = _apply_approved_values(
                    config,
                    retention_policy_id=policy.id,
                )

            product_info_interface = self.repository.get_interface_by_key(
                "lingxing",
                "batchGetProductInfo",
            )
            if product_info_interface is None:
                product_info_interface = self.repository.add_catalog_record(
                    IntegrationInterface(
                        id=uuid4(),
                        provider="lingxing",
                        interface_key="batchGetProductInfo",
                        display_name="Lingxing Batch Product Info",
                        method="POST",
                        endpoint_path="/erp/sc/routing/data/local_inventory/batchGetProductInfo",
                        request_kind="id_batch_page",
                        handler_key="lingxing.batch_get_product_info.v1",
                        contract_version="v1",
                        outbound_enabled=True,
                    )
                )
                product_info_interface_status: BootstrapStatus = "created"
            else:
                product_info_interface_status = _apply_approved_values(
                    product_info_interface,
                    display_name="Lingxing Batch Product Info",
                    method="POST",
                    endpoint_path="/erp/sc/routing/data/local_inventory/batchGetProductInfo",
                    request_kind="id_batch_page",
                    handler_key="lingxing.batch_get_product_info.v1",
                    contract_version="v1",
                    outbound_enabled=True,
                )

            product_info_config = self.repository.get_config_by_scope(
                product_info_interface.id,
                source_account_ref,
            )
            if product_info_config is None:
                self.repository.add_catalog_record(
                    IntegrationSyncConfig(
                        id=uuid4(),
                        interface_id=product_info_interface.id,
                        source_account_ref=source_account_ref,
                        is_enabled=True,
                        schedule_enabled=False,
                        schedule_cron=None,
                        schedule_timezone="UTC",
                        page_size=None,
                        batch_size=20,
                        max_pages=None,
                        max_attempts=3,
                        retention_policy_id=policy.id,
                    )
                )
                product_info_sync_config_status: BootstrapStatus = "created"
            else:
                product_info_sync_config_status = _apply_approved_values(
                    product_info_config,
                    is_enabled=True,
                    schedule_enabled=False,
                    schedule_cron=None,
                    schedule_timezone="UTC",
                    batch_size=20,
                    max_attempts=3,
                    retention_policy_id=policy.id,
                    next_run_at=None,
                )

            self.session.commit()
            return ProductListGovernanceBootstrapResult(
                interface_status=interface_status,
                retention_policy_status=retention_policy_status,
                sync_config_status=sync_config_status,
                product_info_interface_status=product_info_interface_status,
                product_info_sync_config_status=product_info_sync_config_status,
            )
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_data_pages_governance(
        self,
        source_account_ref: str,
        *,
        ads_only: bool = False,
    ) -> DataPagesGovernanceBootstrapResult:
        """Create disabled governance metadata for approved DATA-PAGES interfaces.

        This bootstrap is catalog-only. It does not enable outbound calls, schedules, or
        production execution; callers must still explicitly authorize any future run.
        """

        source_account_ref = validate_data_pages_source_account_ref(source_account_ref)
        interface_statuses: list[BootstrapStatus] = []
        retention_policy_statuses: list[BootstrapStatus] = []
        sync_config_statuses: list[BootstrapStatus] = []
        try:
            for spec in DATA_PAGES_SYNC_INTERFACE_SPECS:
                if ads_only and spec.interface_key not in {
                    "walmartAdvertiserList",
                    "walmartAdItemSpList",
                    "walmartAdItemSbList",
                    "walmartAdItemSvList",
                }:
                    continue
                interface, interface_status = self._bootstrap_data_pages_interface(
                    spec,
                    preserve_outbound=ads_only
                    or spec.interface_key.startswith(("walmartAdItem", "walmartSp")),
                )
                policy, retention_policy_status = self._bootstrap_data_pages_retention_policy(spec)
                sync_config_status = self._bootstrap_data_pages_sync_config(
                    interface,
                    policy,
                    spec,
                    source_account_ref,
                    preserve_runtime_config=True,
                )
                interface_statuses.append(interface_status)
                retention_policy_statuses.append(retention_policy_status)
                sync_config_statuses.append(sync_config_status)
            self.session.commit()
            return DataPagesGovernanceBootstrapResult(
                interface_statuses=tuple(interface_statuses),
                retention_policy_statuses=tuple(retention_policy_statuses),
                sync_config_statuses=tuple(sync_config_statuses),
            )
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_pmc_purchase_governance(
        self,
        source_account_ref: str,
    ) -> PmcPurchaseGovernanceBootstrapResult:
        """Create disabled governance metadata for the PMC purchase-board interfaces.

        Reuses the DATA-PAGES bootstrap helpers; the three rows per interface are created
        with ``outbound_enabled=False``, ``is_enabled=False`` and ``schedule_enabled=False``.
        This never authorizes calls, schedules, migrations or production execution.
        Re-running repairs catalog fields only: switches and schedules already turned on
        (``enable_pmc_sync`` / task centre) are kept.
        """

        source_account_ref = validate_pmc_purchase_source_account_ref(source_account_ref)
        interface_statuses: list[BootstrapStatus] = []
        retention_policy_statuses: list[BootstrapStatus] = []
        sync_config_statuses: list[BootstrapStatus] = []
        try:
            for spec in PMC_PURCHASE_SYNC_INTERFACE_SPECS:
                # 重跑登记只修目录字段，不改已打开的开关和定时（刘云龙 #431 终审 P2）。
                interface, interface_status = self._bootstrap_data_pages_interface(
                    spec, preserve_outbound=True
                )
                policy, retention_policy_status = self._bootstrap_data_pages_retention_policy(spec)
                sync_config_status = self._bootstrap_data_pages_sync_config(
                    interface,
                    policy,
                    spec,
                    source_account_ref,
                    preserve_runtime_config=True,
                )
                interface_statuses.append(interface_status)
                retention_policy_statuses.append(retention_policy_status)
                sync_config_statuses.append(sync_config_status)
            self.session.commit()
            return PmcPurchaseGovernanceBootstrapResult(
                interface_statuses=tuple(interface_statuses),
                retention_policy_statuses=tuple(retention_policy_statuses),
                sync_config_statuses=tuple(sync_config_statuses),
            )
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_pmc_domestic_governance(
        self,
        source_account_ref: str,
    ) -> PmcDomesticGovernanceBootstrapResult:
        """Create disabled governance metadata for domestic warehouse Lingxing interfaces.

        Re-running repairs catalog fields only: switches and schedules already turned on
        (``enable_pmc_sync`` / task centre) are kept.
        """

        source_account_ref = validate_pmc_domestic_source_account_ref(source_account_ref)
        interface_statuses: list[BootstrapStatus] = []
        retention_policy_statuses: list[BootstrapStatus] = []
        sync_config_statuses: list[BootstrapStatus] = []
        try:
            for spec in PMC_DOMESTIC_SYNC_INTERFACE_SPECS:
                # 重跑登记只修目录字段，不改已打开的开关和定时（刘云龙 #431 终审 P2）。
                interface, interface_status = self._bootstrap_data_pages_interface(
                    spec, preserve_outbound=True
                )
                policy, retention_policy_status = self._bootstrap_data_pages_retention_policy(spec)
                sync_config_status = self._bootstrap_data_pages_sync_config(
                    interface,
                    policy,
                    spec,
                    source_account_ref,
                    preserve_runtime_config=True,
                )
                interface_statuses.append(interface_status)
                retention_policy_statuses.append(retention_policy_status)
                sync_config_statuses.append(sync_config_status)
            self.session.commit()
            return PmcDomesticGovernanceBootstrapResult(
                interface_statuses=tuple(interface_statuses),
                retention_policy_statuses=tuple(retention_policy_statuses),
                sync_config_statuses=tuple(sync_config_statuses),
            )
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_wfs_governance(
        self,
        source_account_ref: str,
    ) -> WfsGovernanceBootstrapResult:
        """Create the WFS catalog/config with outbound and schedule disabled."""

        source_account_ref = validate_data_pages_source_account_ref(source_account_ref)
        spec = WFS_SETTLEMENT_SYNC_SPEC
        try:
            interface, interface_status = self._bootstrap_data_pages_interface(spec)
            policy, policy_status = self._bootstrap_data_pages_retention_policy(spec)
            config_status = self._bootstrap_data_pages_sync_config(
                interface,
                policy,
                spec,
                source_account_ref,
            )
            self.session.commit()
            return WfsGovernanceBootstrapResult(
                interface_statuses=(interface_status,),
                retention_policy_statuses=(policy_status,),
                sync_config_statuses=(config_status,),
            )
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_finance_approval_governance(self) -> tuple[BootstrapStatus, ...]:
        """登记财务审批单同步：接口和配置打开，定时保持关闭，以后在任务中心开。"""

        spec = FINANCE_APPROVAL_SYNC_SPEC
        try:
            interface = self.repository.get_interface_by_key(
                FINANCE_APPROVAL_PROVIDER, spec.interface_key
            )
            values = {
                "display_name": spec.display_name,
                "method": spec.method,
                "endpoint_path": spec.endpoint_path,
                "request_kind": spec.request_kind,
                "handler_key": spec.handler_key,
                "contract_version": "v1",
                "outbound_enabled": True,
            }
            interface_status: BootstrapStatus
            if interface is None:
                interface = self.repository.add_catalog_record(
                    IntegrationInterface(
                        id=uuid4(),
                        provider=FINANCE_APPROVAL_PROVIDER,
                        interface_key=spec.interface_key,
                        **values,
                    )
                )
                interface_status = "created"
            else:
                interface_status = _apply_approved_values(interface, **values)

            policy_values = {
                "provider": FINANCE_APPROVAL_PROVIDER,
                "interface_key": spec.interface_key,
                "hot_retention_days": 365,
                "archive_after_days": None,
                "delete_after_days": None,
                "archive_required": False,
                "legal_hold": False,
                "is_active": True,
            }
            policy = self.repository.get_retention_policy_by_key(spec.retention_policy_key)
            policy_status: BootstrapStatus
            if policy is None:
                policy = self.repository.add_catalog_record(
                    RawRetentionPolicy(
                        id=uuid4(), policy_key=spec.retention_policy_key, **policy_values
                    )
                )
                policy_status = "created"
            else:
                policy_status = _apply_approved_values(policy, **policy_values)

            config = self.repository.get_config_by_scope(interface.id, FINANCE_APPROVAL_SOURCE_REF)
            config_status: BootstrapStatus = "unchanged"
            # 已有配置不覆盖：定时开关等运行参数归任务中心管。
            if config is None:
                self.repository.add_catalog_record(
                    IntegrationSyncConfig(
                        id=uuid4(),
                        interface_id=interface.id,
                        source_account_ref=FINANCE_APPROVAL_SOURCE_REF,
                        is_enabled=True,
                        schedule_enabled=False,
                        schedule_cron=None,
                        schedule_timezone="UTC",
                        page_size=spec.default_page_size,
                        batch_size=None,
                        max_pages=spec.default_max_pages,
                        max_attempts=1,
                        retention_policy_id=policy.id,
                        next_run_at=None,
                        last_scheduled_at=None,
                    )
                )
                config_status = "created"
            self.session.commit()
            return interface_status, policy_status, config_status
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_walmart_sem_governance(self) -> tuple[BootstrapStatus, ...]:
        """登记沃尔玛 SEM 同步（PR-SEM-1）：接口可用；配置关闭、定时关闭（Rocky 2026-12-01：
        打开同步、改运行时间都在任务中心页面上做）。已有配置不覆盖。不调沃尔玛。"""

        spec = WALMART_SEM_SYNC_SPEC
        try:
            interface = self.repository.get_interface_by_key(
                WALMART_SEM_PROVIDER, spec.interface_key
            )
            values = {
                "display_name": spec.display_name,
                "method": spec.method,
                "endpoint_path": spec.endpoint_path,
                "request_kind": spec.request_kind,
                "handler_key": spec.handler_key,
                "contract_version": "v1",
                "outbound_enabled": True,
            }
            interface_status: BootstrapStatus
            if interface is None:
                interface = self.repository.add_catalog_record(
                    IntegrationInterface(
                        id=uuid4(),
                        provider=WALMART_SEM_PROVIDER,
                        interface_key=spec.interface_key,
                        **values,
                    )
                )
                interface_status = "created"
            else:
                interface_status = _apply_approved_values(interface, **values)

            policy_values = {
                "provider": WALMART_SEM_PROVIDER,
                "interface_key": spec.interface_key,
                "hot_retention_days": 365,
                "archive_after_days": None,
                "delete_after_days": None,
                "archive_required": False,
                "legal_hold": False,
                "is_active": True,
            }
            policy = self.repository.get_retention_policy_by_key(spec.retention_policy_key)
            policy_status: BootstrapStatus
            if policy is None:
                policy = self.repository.add_catalog_record(
                    RawRetentionPolicy(
                        id=uuid4(), policy_key=spec.retention_policy_key, **policy_values
                    )
                )
                policy_status = "created"
            else:
                policy_status = _apply_approved_values(policy, **policy_values)

            config = self.repository.get_config_by_scope(interface.id, WALMART_SEM_SOURCE_REF)
            config_status: BootstrapStatus = "unchanged"
            if config is None:
                self.repository.add_catalog_record(
                    IntegrationSyncConfig(
                        id=uuid4(),
                        interface_id=interface.id,
                        source_account_ref=WALMART_SEM_SOURCE_REF,
                        is_enabled=False,
                        schedule_enabled=False,
                        schedule_cron=None,
                        schedule_timezone="UTC",
                        page_size=spec.default_page_size,
                        batch_size=None,
                        max_pages=spec.default_max_pages,
                        max_attempts=1,
                        retention_policy_id=policy.id,
                        next_run_at=None,
                        last_scheduled_at=None,
                    )
                )
                config_status = "created"
            self.session.commit()
            return interface_status, policy_status, config_status
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_walmart_wfs_fee_governance(self) -> tuple[BootstrapStatus, ...]:
        """登记沃尔玛 WFS 费用报表自动拉取（WF-1）：接口可用；配置关闭、定时关闭（建议值
        */5 只写在目录里，上线时在任务中心打开）。已有配置不覆盖。不调沃尔玛。"""

        spec = WALMART_WFS_FEE_SYNC_SPEC
        try:
            interface = self.repository.get_interface_by_key(
                WALMART_WFS_FEE_PROVIDER, spec.interface_key
            )
            values = {
                "display_name": spec.display_name,
                "method": spec.method,
                "endpoint_path": spec.endpoint_path,
                "request_kind": spec.request_kind,
                "handler_key": spec.handler_key,
                "contract_version": "v1",
                "outbound_enabled": True,
            }
            interface_status: BootstrapStatus
            if interface is None:
                interface = self.repository.add_catalog_record(
                    IntegrationInterface(
                        id=uuid4(),
                        provider=WALMART_WFS_FEE_PROVIDER,
                        interface_key=spec.interface_key,
                        **values,
                    )
                )
                interface_status = "created"
            else:
                interface_status = _apply_approved_values(interface, **values)

            policy_values = {
                "provider": WALMART_WFS_FEE_PROVIDER,
                "interface_key": spec.interface_key,
                "hot_retention_days": 365,
                "archive_after_days": None,
                "delete_after_days": None,
                "archive_required": False,
                "legal_hold": False,
                "is_active": True,
            }
            policy = self.repository.get_retention_policy_by_key(spec.retention_policy_key)
            policy_status: BootstrapStatus
            if policy is None:
                policy = self.repository.add_catalog_record(
                    RawRetentionPolicy(
                        id=uuid4(), policy_key=spec.retention_policy_key, **policy_values
                    )
                )
                policy_status = "created"
            else:
                policy_status = _apply_approved_values(policy, **policy_values)

            config = self.repository.get_config_by_scope(interface.id, WALMART_WFS_FEE_SOURCE_REF)
            config_status: BootstrapStatus = "unchanged"
            if config is None:
                self.repository.add_catalog_record(
                    IntegrationSyncConfig(
                        id=uuid4(),
                        interface_id=interface.id,
                        source_account_ref=WALMART_WFS_FEE_SOURCE_REF,
                        is_enabled=False,
                        schedule_enabled=False,
                        schedule_cron=None,
                        schedule_timezone="UTC",
                        page_size=spec.default_page_size,
                        batch_size=None,
                        max_pages=spec.default_max_pages,
                        max_attempts=1,
                        retention_policy_id=policy.id,
                        next_run_at=None,
                        last_scheduled_at=None,
                    )
                )
                config_status = "created"
            self.session.commit()
            return interface_status, policy_status, config_status
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_fx_governance(
        self,
        source_account_ref: str,
    ) -> WfsGovernanceBootstrapResult:
        """Create the FX catalog/config with outbound and schedule disabled."""

        source_account_ref = validate_data_pages_source_account_ref(source_account_ref)
        spec = FX_RATE_SYNC_SPEC
        try:
            interface, interface_status = self._bootstrap_data_pages_interface(spec)
            policy, policy_status = self._bootstrap_data_pages_retention_policy(spec)
            config_status = self._bootstrap_data_pages_sync_config(
                interface,
                policy,
                spec,
                source_account_ref,
            )
            self.session.commit()
            return WfsGovernanceBootstrapResult(
                interface_statuses=(interface_status,),
                retention_policy_statuses=(policy_status,),
                sync_config_statuses=(config_status,),
            )
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_wfs_cost_valuation_governance(
        self,
        source_account_ref: str,
    ) -> WfsGovernanceBootstrapResult:
        """Create the WFS cost valuation catalog/config with outbound and schedule disabled.

        Re-running resets the config to disabled; enabling is a separate, owner-approved step.
        """

        source_account_ref = validate_data_pages_source_account_ref(source_account_ref)
        spec = WFS_COST_VALUATION_SYNC_SPEC
        try:
            interface, interface_status = self._bootstrap_data_pages_interface(spec)
            policy, policy_status = self._bootstrap_data_pages_retention_policy(spec)
            config_status = self._bootstrap_data_pages_sync_config(
                interface,
                policy,
                spec,
                source_account_ref,
            )
            self.session.commit()
            return WfsGovernanceBootstrapResult(
                interface_statuses=(interface_status,),
                retention_policy_statuses=(policy_status,),
                sync_config_statuses=(config_status,),
            )
        except Exception:
            self.session.rollback()
            raise

    def bootstrap_pmc_wfs_shipment_governance(
        self,
        source_account_ref: str,
    ) -> PmcWfsShipmentGovernanceBootstrapResult:
        """登记 PMC WFS 货件看板的 2 个领星同步（货件列表、发货单），默认关闭、不排定时。

        重跑只修目录字段：接口开关、配置开关和定时一旦在任务中心打开就保留（同国内仓）。
        """

        source_account_ref = validate_pmc_domestic_source_account_ref(source_account_ref)
        interface_statuses: list[BootstrapStatus] = []
        retention_policy_statuses: list[BootstrapStatus] = []
        sync_config_statuses: list[BootstrapStatus] = []
        try:
            for spec in PMC_WFS_SYNC_INTERFACE_SPECS:
                interface, interface_status = self._bootstrap_data_pages_interface(
                    spec, preserve_outbound=True
                )
                policy, policy_status = self._bootstrap_data_pages_retention_policy(spec)
                config_status = self._bootstrap_data_pages_sync_config(
                    interface,
                    policy,
                    spec,
                    source_account_ref,
                    preserve_runtime_config=True,
                )
                interface_statuses.append(interface_status)
                retention_policy_statuses.append(policy_status)
                sync_config_statuses.append(config_status)
            self.session.commit()
            return PmcWfsShipmentGovernanceBootstrapResult(
                interface_statuses=tuple(interface_statuses),
                retention_policy_statuses=tuple(retention_policy_statuses),
                sync_config_statuses=tuple(sync_config_statuses),
            )
        except Exception:
            self.session.rollback()
            raise

    def enable_fx_sync(self, source_account_ref: str) -> bool:
        """Turn on the FX sync: manual runs and the weekly schedule.

        Safe to repeat: a cron or next run already set in the task centre is kept.
        """
        from app.modules.integration_sync.scheduler import next_cron_instant

        source_account_ref = validate_data_pages_source_account_ref(source_account_ref)
        interface = self.session.scalars(
            select(IntegrationInterface).where(
                IntegrationInterface.provider == "lingxing",
                IntegrationInterface.interface_key == FX_RATE_SYNC_SPEC.interface_key,
            )
        ).one_or_none()
        if interface is None:
            return False
        config = self.session.scalars(
            select(IntegrationSyncConfig).where(
                IntegrationSyncConfig.interface_id == interface.id,
                IntegrationSyncConfig.source_account_ref == source_account_ref,
            )
        ).one_or_none()
        if config is None:
            return False
        interface.outbound_enabled = True
        config.is_enabled = True
        config.schedule_enabled = True
        config.schedule_cron = config.schedule_cron or FX_RATE_SCHEDULE_CRON
        config.schedule_timezone = "UTC"
        config.next_run_at = config.next_run_at or next_cron_instant(
            config.schedule_cron, datetime.now(UTC)
        )
        self.session.commit()
        return True

    def bootstrap_walmart_bill_governance(
        self,
        source_account_ref: str,
    ) -> WfsGovernanceBootstrapResult:
        """Create the Walmart bill catalog/config with outbound and schedule disabled."""

        source_account_ref = validate_data_pages_source_account_ref(source_account_ref)
        spec = WALMART_BILL_SYNC_SPEC
        try:
            interface, interface_status = self._bootstrap_data_pages_interface(spec)
            policy, policy_status = self._bootstrap_data_pages_retention_policy(spec)
            config_status = self._bootstrap_data_pages_sync_config(
                interface,
                policy,
                spec,
                source_account_ref,
            )
            self.session.commit()
            return WfsGovernanceBootstrapResult(
                interface_statuses=(interface_status,),
                retention_policy_statuses=(policy_status,),
                sync_config_statuses=(config_status,),
            )
        except Exception:
            self.session.rollback()
            raise

    def enable_walmart_bill_sync(self, source_account_ref: str, *, schedule: bool = False) -> bool:
        """Turn on the Walmart bill sync.

        schedule=False（默认）只开手动：任务中心和回款对账的「手动同步」能用，定时不开；首次手动
        同步当作受控探测。探测通过后再用 schedule=True 单独打开每周定时。
        Safe to repeat: a cron or next run already set in the task centre is kept.
        """
        from app.modules.integration_sync.scheduler import next_cron_instant

        source_account_ref = validate_data_pages_source_account_ref(source_account_ref)
        interface = self.session.scalars(
            select(IntegrationInterface).where(
                IntegrationInterface.provider == "lingxing",
                IntegrationInterface.interface_key == WALMART_BILL_SYNC_SPEC.interface_key,
            )
        ).one_or_none()
        if interface is None:
            return False
        config = self.session.scalars(
            select(IntegrationSyncConfig).where(
                IntegrationSyncConfig.interface_id == interface.id,
                IntegrationSyncConfig.source_account_ref == source_account_ref,
            )
        ).one_or_none()
        if config is None:
            return False
        interface.outbound_enabled = True
        config.is_enabled = True
        if not schedule:
            self.session.commit()
            return True
        config.schedule_enabled = True
        config.schedule_cron = config.schedule_cron or WALMART_BILL_SCHEDULE_CRON
        config.schedule_timezone = "UTC"
        config.next_run_at = config.next_run_at or next_cron_instant(
            config.schedule_cron, datetime.now(UTC)
        )
        self.session.commit()
        return True

    def bootstrap_fin_shipping_governance(
        self,
        source_account_ref: str,
    ) -> WfsGovernanceBootstrapResult:
        """结算利润 PR-2 三个接口（发货单 / 明细 / 出库单）的登记，全部默认关闭。"""

        source_account_ref = validate_data_pages_source_account_ref(source_account_ref)
        interface_statuses: list[BootstrapStatus] = []
        policy_statuses: list[BootstrapStatus] = []
        config_statuses: list[BootstrapStatus] = []
        try:
            for spec in FIN_SHIPPING_SYNC_SPECS:
                interface, interface_status = self._bootstrap_data_pages_interface(spec)
                policy, policy_status = self._bootstrap_data_pages_retention_policy(spec)
                config_status = self._bootstrap_data_pages_sync_config(
                    interface,
                    policy,
                    spec,
                    source_account_ref,
                )
                interface_statuses.append(interface_status)
                policy_statuses.append(policy_status)
                config_statuses.append(config_status)
            self.session.commit()
            return WfsGovernanceBootstrapResult(
                interface_statuses=tuple(interface_statuses),
                retention_policy_statuses=tuple(policy_statuses),
                sync_config_statuses=tuple(config_statuses),
            )
        except Exception:
            self.session.rollback()
            raise

    def enable_fin_shipping_sync(self, source_account_ref: str, *, schedule: bool = False) -> bool:
        """打开结算利润 PR-2 三个接口的同步。

        schedule=False（默认）只开手动：首次手动同步当作受控探测；探测通过后再用 schedule=True
        打开每周定时（三个接口的 cron 错开：发货单 → 出库单 → 明细）。
        Safe to repeat: a cron or next run already set in the task centre is kept.
        """
        from app.modules.integration_sync.scheduler import next_cron_instant

        source_account_ref = validate_data_pages_source_account_ref(source_account_ref)
        for spec in FIN_SHIPPING_SYNC_SPECS:
            interface = self.session.scalars(
                select(IntegrationInterface).where(
                    IntegrationInterface.provider == "lingxing",
                    IntegrationInterface.interface_key == spec.interface_key,
                )
            ).one_or_none()
            if interface is None:
                self.session.rollback()
                return False
            config = self.session.scalars(
                select(IntegrationSyncConfig).where(
                    IntegrationSyncConfig.interface_id == interface.id,
                    IntegrationSyncConfig.source_account_ref == source_account_ref,
                )
            ).one_or_none()
            if config is None:
                self.session.rollback()
                return False
            interface.outbound_enabled = True
            config.is_enabled = True
            if not schedule:
                continue
            config.schedule_enabled = True
            config.schedule_cron = config.schedule_cron or spec.schedule_cron
            config.schedule_timezone = "UTC"
            config.next_run_at = config.next_run_at or next_cron_instant(
                config.schedule_cron, datetime.now(UTC)
            )
        self.session.commit()
        return True

    def enable_pmc_sync(
        self, source_account_ref: str, *, schedule: bool = False
    ) -> dict[str, int] | None:
        """打开 PMC 国内仓（5 个）和采购（3 个）领星同步（只读接口）。全有或全无。

        schedule=False（默认，第一步）：只开手动 / 补数，并**强制关掉这 8 个的定时**
        （``schedule_enabled=False``、``next_run_at=None``），所以打开接口后不会有任何自动运行
        （刘云龙 #431 终审 P1）。
        schedule=True（第二步，探测通过后单独授权）：打开定时；还没开定时的用
        ``PMC_SYNC_SCHEDULE_CRONS``，已经开着的保留任务中心现有 cron。
        返回 ``{"interfaces", "scheduled_now", "kept", "schedule_off"}``；缺接口 / 配置返回 None。
        """
        return self._enable_lingxing_specs(
            (*PMC_DOMESTIC_SYNC_INTERFACE_SPECS, *PMC_PURCHASE_SYNC_INTERFACE_SPECS),
            PMC_SYNC_SCHEDULE_CRONS,
            source_account_ref,
            schedule=schedule,
        )

    def enable_pmc_wfs_shipment_sync(
        self, source_account_ref: str, *, schedule: bool = False
    ) -> dict[str, int] | None:
        """打开 PMC WFS 货件看板的 2 个领星只读同步（货件列表、发货单），规则同 enable_pmc_sync。

        schedule=False 只开手动 / 补数并强制关定时；
        schedule=True 用 PMC_WFS_SHIPMENT_SCHEDULE_CRONS。
        """
        return self._enable_lingxing_specs(
            PMC_WFS_SYNC_INTERFACE_SPECS,
            PMC_WFS_SHIPMENT_SCHEDULE_CRONS,
            source_account_ref,
            schedule=schedule,
        )

    def _enable_lingxing_specs(
        self,
        specs: tuple[SyncInterfaceSpecLike, ...],
        crons: dict[str, str],
        source_account_ref: str,
        *,
        schedule: bool,
    ) -> dict[str, int] | None:
        """全有或全无；缺接口 / 配置返回 None。"""
        from app.modules.integration_sync.scheduler import next_cron_instant

        source_account_ref = validate_pmc_domestic_source_account_ref(source_account_ref)
        counts = {"interfaces": 0, "scheduled_now": 0, "kept": 0, "schedule_off": 0}
        for spec in specs:
            interface = self.session.scalars(
                select(IntegrationInterface).where(
                    IntegrationInterface.provider == "lingxing",
                    IntegrationInterface.interface_key == spec.interface_key,
                )
            ).one_or_none()
            if interface is None or interface.handler_key != spec.handler_key:
                self.session.rollback()
                return None
            config = self.session.scalars(
                select(IntegrationSyncConfig).where(
                    IntegrationSyncConfig.interface_id == interface.id,
                    IntegrationSyncConfig.source_account_ref == source_account_ref,
                )
            ).one_or_none()
            if config is None:
                self.session.rollback()
                return None
            interface.outbound_enabled = True
            config.is_enabled = True
            counts["interfaces"] += 1
            if not schedule:
                config.schedule_enabled = False
                config.next_run_at = None
                counts["schedule_off"] += 1
            elif config.schedule_enabled and config.schedule_cron:
                counts["kept"] += 1
            else:
                config.schedule_enabled = True
                config.schedule_cron = crons[spec.interface_key]
                config.schedule_timezone = "UTC"
                config.next_run_at = next_cron_instant(config.schedule_cron, datetime.now(UTC))
                counts["scheduled_now"] += 1
        self.session.commit()
        return counts

    def _bootstrap_data_pages_interface(
        self,
        spec: SyncInterfaceSpecLike,
        *,
        preserve_outbound: bool = False,
    ) -> tuple[IntegrationInterface, BootstrapStatus]:
        interface = self.repository.get_interface_by_key("lingxing", spec.interface_key)
        if interface is None:
            interface = self.repository.add_catalog_record(
                IntegrationInterface(
                    id=uuid4(),
                    provider="lingxing",
                    interface_key=spec.interface_key,
                    display_name=spec.display_name,
                    method="POST",
                    endpoint_path=spec.endpoint_path,
                    request_kind=spec.request_kind,
                    handler_key=spec.handler_key,
                    contract_version="v1",
                    outbound_enabled=spec.initial_outbound_enabled,
                )
            )
            return interface, "created"
        approved: dict[str, object] = {
            "display_name": spec.display_name,
            "method": "POST",
            "endpoint_path": spec.endpoint_path,
            "request_kind": spec.request_kind,
            "handler_key": spec.handler_key,
            "contract_version": "v1",
        }
        if not preserve_outbound:
            approved["outbound_enabled"] = spec.initial_outbound_enabled
        status = _apply_approved_values(interface, **approved)
        return interface, status

    def _bootstrap_data_pages_retention_policy(
        self,
        spec: SyncInterfaceSpecLike,
    ) -> tuple[RawRetentionPolicy, BootstrapStatus]:
        policy = self.repository.get_retention_policy_by_key(spec.retention_policy_key)
        if policy is None:
            policy = self.repository.add_catalog_record(
                RawRetentionPolicy(
                    id=uuid4(),
                    policy_key=spec.retention_policy_key,
                    provider="lingxing",
                    interface_key=spec.interface_key,
                    hot_retention_days=365,
                    archive_after_days=None,
                    delete_after_days=None,
                    archive_required=False,
                    legal_hold=False,
                    is_active=True,
                )
            )
            return policy, "created"
        status = _apply_approved_values(
            policy,
            provider="lingxing",
            interface_key=spec.interface_key,
            hot_retention_days=365,
            archive_after_days=None,
            delete_after_days=None,
            archive_required=False,
            legal_hold=False,
            is_active=True,
        )
        return policy, status

    def _bootstrap_data_pages_sync_config(
        self,
        interface: IntegrationInterface,
        policy: RawRetentionPolicy,
        spec: SyncInterfaceSpecLike,
        source_account_ref: str,
        *,
        preserve_runtime_config: bool = False,
    ) -> BootstrapStatus:
        config = self.repository.get_config_by_scope(interface.id, source_account_ref)
        create_values = {
            "is_enabled": False,
            "schedule_enabled": spec.schedule_enabled,
            "schedule_cron": None,
            "schedule_timezone": "UTC",
            "page_size": spec.default_page_size,
            "batch_size": None,
            "max_pages": 3
            if spec.interface_key.startswith("walmartAdItem")
            or spec.interface_key == "walmartSpSearchTermList"
            else spec.default_max_pages,
            "max_attempts": 1,
            "retention_policy_id": policy.id,
            "next_run_at": None,
            "last_scheduled_at": None,
        }
        if config is None:
            self.repository.add_catalog_record(
                IntegrationSyncConfig(
                    id=uuid4(),
                    interface_id=interface.id,
                    source_account_ref=source_account_ref,
                    **create_values,
                )
            )
            return "created"

        if preserve_runtime_config:
            # Data Pages configs are edited from the Sync Task page. Bootstrap is
            # allowed to repair catalog references only; it must not wipe runtime
            # scheduling fields such as is_enabled, schedule_enabled, schedule_cron,
            # max_pages, next_run_at or last_scheduled_at.
            return _apply_approved_values(
                config,
                retention_policy_id=policy.id,
            )

        # PMC purchase governance remains catalog-managed and disabled by default.
        return _apply_approved_values(config, **create_values)

    def _interface(
        self,
        *,
        interface_key: str,
        display_name: str,
        endpoint_path: str,
        request_kind: str,
        handler_key: str,
    ) -> IntegrationInterface:
        existing = self.repository.get_interface_by_key("lingxing", interface_key)
        if existing is not None:
            return existing
        return self.repository.add_catalog_record(
            IntegrationInterface(
                id=uuid4(),
                provider="lingxing",
                interface_key=interface_key,
                display_name=display_name,
                method="POST",
                endpoint_path=endpoint_path,
                request_kind=request_kind,
                handler_key=handler_key,
                contract_version="v1",
                outbound_enabled=False,
            )
        )


def validate_productlist_source_account_ref(value: str) -> str:
    if not value or value != value.strip() or len(value) > 128:
        raise ProductListGovernanceBootstrapError(
            "PRODUCTLIST_GOVERNANCE_BOOTSTRAP_SOURCE_ACCOUNT_REF_INVALID"
        )
    return value


def validate_pmc_purchase_source_account_ref(value: str) -> str:
    if not value or value != value.strip() or len(value) > 128:
        raise PmcPurchaseGovernanceBootstrapError(
            "PMC_PURCHASE_GOVERNANCE_BOOTSTRAP_SOURCE_ACCOUNT_REF_INVALID"
        )
    return value


def validate_pmc_domestic_source_account_ref(value: str) -> str:
    if not value or value != value.strip() or len(value) > 128:
        raise PmcDomesticGovernanceBootstrapError(
            "PMC_DOMESTIC_GOVERNANCE_BOOTSTRAP_SOURCE_ACCOUNT_REF_INVALID"
        )
    return value


def validate_data_pages_source_account_ref(value: str) -> str:
    if not value or value != value.strip() or len(value) > 128:
        raise DataPagesGovernanceBootstrapError(
            "DATA_PAGES_GOVERNANCE_BOOTSTRAP_SOURCE_ACCOUNT_REF_INVALID"
        )
    return value


def _apply_approved_values(record: object, **values: object) -> BootstrapStatus:
    changed = False
    for name, value in values.items():
        if getattr(record, name) != value:
            setattr(record, name, value)
            changed = True
    return "updated" if changed else "unchanged"
