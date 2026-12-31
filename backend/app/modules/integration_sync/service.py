import logging
from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from app.modules.wfs_fees.report_sync.backfill import Target
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.core.config import get_settings
from app.modules.integration_sync.ad_daily import INTERFACES as AD_INTERFACES
from app.modules.integration_sync.execution_registry import DATA_PAGES_EXECUTABLE_INTERFACE_KEYS
from app.modules.integration_sync.fin_shipping_catalog import FIN_SHIPPING_SYNC_SPECS
from app.modules.integration_sync.finance_approval_catalog import (
    FINANCE_APPROVAL_PROVIDER,
    FINANCE_APPROVAL_SYNC_SPEC,
)
from app.modules.integration_sync.fx_catalog import FX_RATE_SYNC_SPEC
from app.modules.integration_sync.handlers.lingxing_batch_product_info import ordered_id_hash
from app.modules.integration_sync.models import (
    IntegrationSyncConfig,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    IntegrationSyncRunWorkItem,
    LingxingProductInfoBatchItem,
    utc_now,
)
from app.modules.integration_sync.pmc_domestic_catalog import (
    PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY,
)
from app.modules.integration_sync.pmc_purchase_catalog import (
    PMC_PURCHASE_SPECS_BY_INTERFACE_KEY,
)
from app.modules.integration_sync.pmc_wfs_catalog import PMC_WFS_SPECS_BY_INTERFACE_KEY
from app.modules.integration_sync.refund_window import refund_window
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.scheduler import (
    ScheduleExpressionError,
    next_cron_instant,
    validate_cron_expression,
)
from app.modules.integration_sync.schemas import (
    BackfillRequest,
    IntegrationInterfaceRead,
    InterfaceListData,
    InterfaceListQuery,
    RawRequestMetadataListData,
    RawRequestMetadataRead,
    RefundMartPendingData,
    RefundMartPendingDay,
    RequestKind,
    RunStatus,
    SyncConfigListData,
    SyncConfigListQuery,
    SyncConfigRead,
    SyncConfigUpdate,
    SyncFailureData,
    SyncFailureQuery,
    SyncFailureRead,
    SyncRunCreated,
    SyncRunListData,
    SyncRunListQuery,
    SyncRunRead,
    SyncTaskDashboardData,
    SyncTaskTodayStat,
    TriggerRequest,
    TriggerType,
    WorkItemListData,
    WorkItemListQuery,
    WorkItemRead,
)
from app.modules.integration_sync.walmart_bill_catalog import WALMART_BILL_SYNC_SPEC
from app.modules.integration_sync.walmart_sem_catalog import (
    WALMART_SEM_PROVIDER,
    WALMART_SEM_SYNC_SPEC,
)
from app.modules.integration_sync.walmart_wfs_fee_catalog import (
    WALMART_WFS_FEE_PROVIDER,
    WALMART_WFS_FEE_SYNC_SPEC,
)
from app.modules.integration_sync.wfs_catalog import (
    WFS_SETTLEMENT_SYNC_SPEC,
    WFS_SETTLEMENT_V2_SPEC,
)
from app.modules.integration_sync.wfs_cost_valuation_catalog import WFS_COST_VALUATION_SYNC_SPEC
from app.modules.integration_sync.wfs_cost_valuation_window import (
    wfs_cost_valuation_rolling_window,
)
from app.modules.integration_sync.wfs_settlement_window import wfs_settlement_rolling_window

SYNC_INTERFACE_DISABLED = "SYNC_INTERFACE_DISABLED"
SYNC_RUN_NOT_RETRYABLE = "SYNC_RUN_NOT_RETRYABLE"
SYNC_RUN_ALREADY_RUNNING = "SYNC_RUN_ALREADY_RUNNING"
SYNC_PRODUCTLIST_ONLY = "SYNC_PRODUCTLIST_ONLY"
SYNC_PRODUCTLIST_MANUAL_ONLY = "SYNC_PRODUCTLIST_MANUAL_ONLY"
SYNC_PRODUCTINFO_RETRY_PLAN_INVALID = "SYNC_PRODUCTINFO_RETRY_PLAN_INVALID"
SYNC_PRODUCTINFO_BACKFILL_NOT_SUPPORTED = "SYNC_PRODUCTINFO_BACKFILL_NOT_SUPPORTED"

audit_logger = logging.getLogger("app.audit.integration_sync")


class IntegrationSyncService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.repository = IntegrationSyncRepository(session)

    def list_interfaces(self, query: InterfaceListQuery) -> tuple[InterfaceListData, int]:
        rows, total = self.repository.list_interfaces(
            provider=query.provider,
            enabled=query.enabled,
            page=query.page,
            page_size=query.page_size,
        )
        return (
            InterfaceListData(items=[IntegrationInterfaceRead.model_validate(row) for row in rows]),
            total,
        )

    def list_configs(
        self, query: SyncConfigListQuery, account_refs: frozenset[str]
    ) -> tuple[SyncConfigListData, int]:
        rows, total = self.repository.list_configs(
            account_refs=account_refs,
            provider=query.provider,
            interface_key=query.interface_key,
            enabled=query.enabled,
            page=query.page,
            page_size=query.page_size,
        )
        return (
            SyncConfigListData(items=[SyncConfigRead.model_validate(row) for row in rows]),
            total,
        )

    def update_config(
        self,
        config_id: UUID,
        payload: SyncConfigUpdate,
        account_refs: frozenset[str],
        *,
        actor_ref: str,
        request_id: str,
    ) -> SyncConfigRead:
        config = self._require_config(config_id, account_refs)
        values = payload.model_dump(exclude_unset=True)
        if getattr(config, "source_account_ref", None) == "system:listing-evaluation":
            from app.modules.listing_rule_config.task_center import validate_schedule_edit

            validate_schedule_edit(config, values)
        # DATA-PAGES max_pages is a business-date window, not an API page limit.
        # Reject unsupported windows before persisting an inert schedule.
        if values.get("max_pages") is not None:
            interface_for_window = self.repository.get_interface(config.interface_id)
            if (
                interface_for_window is not None
                and interface_for_window.interface_key
                in {
                    "saleStatPageList",
                    "walmartReturnOrderList",
                    "walmartAdItemSpList",
                    "walmartAdItemSbList",
                    "walmartAdItemSvList",
                }
                and not 1 <= values["max_pages"] <= 14
            ):
                raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422)
        schedule_enabled = values.get("schedule_enabled", config.schedule_enabled)
        schedule_cron = values.get("schedule_cron", config.schedule_cron)
        if schedule_enabled and not schedule_cron:
            raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422)
        if schedule_enabled:
            interface = self.repository.get_interface(config.interface_id)
            if interface is None:
                raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)

        schedule_changed = "schedule_enabled" in values or "schedule_cron" in values
        schedule_now = utc_now()
        if "schedule_cron" in values and schedule_cron:
            try:
                validate_cron_expression(str(schedule_cron))
            except ScheduleExpressionError:
                raise ApiError(
                    code=ErrorCode.VALIDATION_ERROR,
                    status_code=422,
                ) from None

        persist_values = dict(values)
        if schedule_changed:
            if schedule_enabled:
                try:
                    persist_values["next_run_at"] = next_cron_instant(
                        str(schedule_cron),
                        schedule_now,
                    )
                except ScheduleExpressionError:
                    raise ApiError(
                        code=ErrorCode.VALIDATION_ERROR,
                        status_code=422,
                    ) from None
            else:
                persist_values["next_run_at"] = None

        try:
            self.repository.update_config(config, persist_values)
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422) from None
        field_names = ",".join(changed_field_names(values))
        audit_logger.info(
            "integration_sync_config_updated actor_ref=%s request_id=%s "
            "config_id=%s reason=config_update before_fields=%s after_fields=%s",
            actor_ref,
            request_id,
            config_id,
            field_names,
            field_names,
        )
        return SyncConfigRead.model_validate(config)

    def create_manual_run(
        self,
        config_id: UUID,
        payload: TriggerRequest,
        *,
        actor_ref: str,
        request_id: str,
        account_refs: frozenset[str],
        require_wfs_selection: bool = False,
    ) -> SyncRunCreated:
        return self._create_config_run(
            config_id,
            trigger=TriggerType.MANUAL,
            payload=payload,
            actor_ref=actor_ref,
            request_id=request_id,
            account_refs=account_refs,
            productlist_only=True,
            require_wfs_selection=require_wfs_selection,
        )

    def create_backfill_run(
        self,
        config_id: UUID,
        payload: BackfillRequest,
        *,
        actor_ref: str,
        request_id: str,
        account_refs: frozenset[str],
    ) -> SyncRunCreated:
        return self._create_config_run(
            config_id,
            trigger=TriggerType.BACKFILL,
            payload=payload,
            actor_ref=actor_ref,
            request_id=request_id,
            account_refs=account_refs,
            window_start=payload.window_start,
            window_end=payload.window_end,
        )

    def create_retry_run(
        self,
        source_run_id: UUID,
        payload: TriggerRequest,
        *,
        actor_ref: str,
        request_id: str,
        account_refs: frozenset[str],
    ) -> SyncRunCreated:
        source = self._require_run(source_run_id, account_refs)
        # Product Management retry is allowed from the Sync Task page.
        if source.status not in {RunStatus.FAILED, RunStatus.CANCELED}:
            raise ApiError(code=SYNC_RUN_NOT_RETRYABLE, status_code=409)
        if source.provider == "lingxing" and source.interface_key == "batchGetProductInfo":
            if getattr(source, "error_code", None) == "PRODUCT_INFO_ANOMALY_BREAKER_TRIPPED":
                raise ApiError(code=SYNC_RUN_NOT_RETRYABLE, status_code=409)
            return self._create_productinfo_retry_run(
                source,
                payload,
                actor_ref=actor_ref,
                request_id=request_id,
            )
        if (
            source.provider == "walmart"
            and source.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
        ):
            from app.modules.wfs_fees.report_sync.backfill import snapshot

            if source.config_id is None:
                raise ApiError(code="WFS_REPORT_SELECTION_REQUIRED", status_code=409)
            selected = snapshot(self.session, source)
            return self.create_wfs_backfill(
                source.config_id,
                selected,
                payload.reason,
                actor_ref,
                request_id,
                account_refs,
                retry_of=source.id,
                idempotency_key=payload.idempotency_key,
            )
        from . import offsite_backfill as offsite

        saved = None
        if source.idempotency_key.startswith(offsite.PREFIX):
            saved = offsite.recheck(self.session, source, actor_ref)
            payload = payload.model_copy(
                update={
                    "idempotency_key": offsite.key(
                        source.config_id,
                        actor_ref,
                        f"{source.id}/{payload.idempotency_key or uuid4()}",
                    )
                }
            )
        retry_window_start = source.window_start
        retry_window_end = source.window_end
        if source.provider == "lingxing" and source.interface_key == "walmartReturnOrderList":
            retry_window_start, retry_window_end = self._refund_retry_window(source, account_refs)
        run = self._new_run(
            config_id=source.config_id,
            interface_id=source.interface_id,
            provider=source.provider,
            interface_key=source.interface_key,
            source_account_ref=source.source_account_ref,
            trigger=TriggerType.RETRY,
            payload=payload,
            actor_ref=actor_ref,
            request_id=request_id,
            parent_run_id=source.id,
            retry_of_run_id=source.id,
            window_start=retry_window_start,
            window_end=retry_window_end,
        )
        if saved:
            offsite.bind(run, saved, self.session, actor_ref, retry_window_start, retry_window_end)
        return self._persist_queued_run(run, actor_ref, offsite_scope=saved)

    def create_wfs_backfill(
        self,
        config_id: UUID,
        selected: list["Target"],
        reason: str,
        actor_ref: str,
        request_id: str,
        account_refs: frozenset[str],
        *,
        retry_of: UUID | None = None,
        idempotency_key: str | None = None,
    ) -> SyncRunCreated:
        from app.modules.wfs_fees.report_sync.backfill import (
            checked_config,
            decide,
            lock_planning,
            options,
            require_missing_storage,
            snapshot,
        )

        config = checked_config(self.session, config_id, account_refs)
        lock_planning(self.session, config.interface_id)
        available = options(self.session, config, actor_ref)
        if available.diagnostic:
            raise ApiError(
                code=available.diagnostic,
                status_code=403 if available.diagnostic == "DATA_SCOPE_DENIED" else 409,
            )
        for target in selected:
            if available.stores.get(target.store_id) != target.store_code:
                raise ApiError(code="DATA_SCOPE_DENIED", status_code=403)
        key = None
        if idempotency_key:
            key = "wfs-scoped:" + str(
                uuid5(NAMESPACE_URL, f"{config_id}/{actor_ref}/{retry_of}/{idempotency_key}")
            )
            existing = self.repository.find_run_by_idempotency(key)
            if existing is not None:
                if (
                    existing.config_id != config_id
                    or existing.requested_by != actor_ref
                    or existing.retry_of_run_id != retry_of
                    or existing.reason != reason
                    or snapshot(self.session, existing) != selected
                ):
                    raise ApiError(code="IDEMPOTENCY_CONFLICT", status_code=409)
                # Release the planning lock before the route wakes the dispatcher.
                self.session.commit()
                return self._created(existing)
        require_missing_storage(self.session, selected, utc_now())
        for target in selected:
            if decide(self.session, target)[0].action in ("conflict", "review"):
                raise ApiError(code="WFS_REPORT_RANGE_BLOCKED", status_code=409)
        run = self._new_run(
            config_id=config.id,
            interface_id=config.interface_id,
            provider="walmart",
            interface_key=WALMART_WFS_FEE_SYNC_SPEC.interface_key,
            source_account_ref=config.source_account_ref,
            trigger=TriggerType.RETRY if retry_of else TriggerType.BACKFILL,
            actor_ref=actor_ref,
            request_id=request_id,
            payload=TriggerRequest(reason=reason, idempotency_key=key),
            retry_of_run_id=retry_of,
            parent_run_id=retry_of,
        )
        run.work_items_total = len(selected)
        return self._persist_queued_run(run, actor_ref, wfs_targets=selected)

    def _refund_retry_window(
        self,
        source: IntegrationSyncRun,
        account_refs: frozenset[str],
    ) -> tuple[datetime, datetime]:
        """Resolve a bounded, evidenced refund retry window; never use today's default."""
        from app.modules.integration_sync.execution import (
            DATA_PAGES_LA_TZ,
            DATA_PAGES_MAX_BACKFILL_DAYS,
        )

        visited: set[UUID] = set()
        current: IntegrationSyncRun | None = source
        for _ in range(32):
            if current is None or current.id in visited:
                break
            visited.add(current.id)
            if (
                current.source_account_ref != source.source_account_ref
                or current.provider != source.provider
                or current.interface_key != source.interface_key
            ):
                break
            start, end = current.window_start, current.window_end
            if start is not None and end is not None:
                if start.tzinfo is None or end.tzinfo is None:
                    break
                day_start = start.astimezone(DATA_PAGES_LA_TZ).date()
                day_end = end.astimezone(DATA_PAGES_LA_TZ).date()
                if 0 <= (day_end - day_start).days <= DATA_PAGES_MAX_BACKFILL_DAYS:
                    return start, end
                break
            if start is not None or end is not None:
                break
            evidence = self.repository.refund_capture_business_dates(
                current.id, current.source_account_ref
            )
            if evidence:
                if (
                    getattr(current, "work_items_total", 0) == len(evidence)
                    and len(evidence) == (evidence[-1] - evidence[0]).days + 1
                    and (evidence[-1] - evidence[0]).days <= DATA_PAGES_MAX_BACKFILL_DAYS
                ):
                    return (
                        datetime.combine(evidence[0], time.min, tzinfo=DATA_PAGES_LA_TZ),
                        datetime.combine(evidence[-1], time.max, tzinfo=DATA_PAGES_LA_TZ),
                    )
                break
            if current.retry_of_run_id is None:
                break
            current = self.repository.get_run(current.retry_of_run_id, account_refs)
        raise ApiError(code="SYNC_REFUND_RETRY_DATE_EVIDENCE_MISSING", status_code=409)

    def _create_productinfo_retry_run(
        self,
        source: IntegrationSyncRun,
        payload: TriggerRequest,
        *,
        actor_ref: str,
        request_id: str,
    ) -> SyncRunCreated:
        source_work_items = self.repository.list_work_items_for_run(source.id)
        failed_work_items = [item for item in source_work_items if item.status == "failed"]
        if not failed_work_items:
            raise ApiError(code=SYNC_RUN_NOT_RETRYABLE, status_code=409)

        source_batch_items = self.repository.list_batch_items_for_run(source.id)
        batch_items_by_work_id: dict[UUID, list[LingxingProductInfoBatchItem]] = {}
        for item in source_batch_items:
            batch_items_by_work_id.setdefault(item.work_item_id, []).append(item)

        run = self._new_run(
            config_id=source.config_id,
            interface_id=source.interface_id,
            provider=source.provider,
            interface_key=source.interface_key,
            source_account_ref=source.source_account_ref,
            trigger=TriggerType.RETRY,
            payload=payload,
            actor_ref=actor_ref,
            request_id=request_id,
            parent_run_id=source.id,
            retry_of_run_id=source.id,
            window_start=source.window_start,
            window_end=source.window_end,
        )
        existing = self.repository.find_run_by_idempotency(run.idempotency_key)
        if existing is not None:
            return self._created(existing)

        try:
            self.repository.add_run(run)
            copied_work_items: list[IntegrationSyncRunWorkItem] = []
            copied_batch_items: list[LingxingProductInfoBatchItem] = []

            for source_work in failed_work_items:
                members = sorted(
                    batch_items_by_work_id.get(source_work.id, []),
                    key=lambda item: item.item_ordinal,
                )
                product_ids = [item.lingxing_sku_id for item in members]
                if (
                    source_work.request_kind != "id_batch_page"
                    or source_work.batch_no is None
                    or source_work.id_count is None
                    or source_work.id_hash is None
                    or len(members) != source_work.id_count
                    or [item.item_ordinal for item in members] != list(range(len(members)))
                    or len(set(product_ids)) != len(product_ids)
                    or ordered_id_hash(product_ids) != source_work.id_hash
                ):
                    raise ApiError(
                        code=SYNC_PRODUCTINFO_RETRY_PLAN_INVALID,
                        status_code=409,
                    )

                copied_work = IntegrationSyncRunWorkItem(
                    id=uuid4(),
                    run_id=run.id,
                    ordinal=source_work.ordinal,
                    request_kind="id_batch_page",
                    status="queued",
                    attempt_count=0,
                    batch_no=source_work.batch_no,
                    id_count=source_work.id_count,
                    id_hash=source_work.id_hash,
                    request_safe_params=dict(source_work.request_safe_params),
                )
                copied_work_items.append(copied_work)
                for member in members:
                    copied_batch_items.append(
                        LingxingProductInfoBatchItem(
                            id=uuid4(),
                            run_id=run.id,
                            work_item_id=copied_work.id,
                            source_account_ref=member.source_account_ref,
                            batch_no=member.batch_no,
                            item_ordinal=member.item_ordinal,
                            lingxing_sku_id=member.lingxing_sku_id,
                            raw_request_ref_id=None,
                            item_status="queued",
                        )
                    )

            self.repository.add_work_items(copied_work_items)
            self.repository.add_batch_items(copied_batch_items)
            run.work_items_total = len(copied_work_items)
            self.repository.add_event(
                IntegrationSyncRunEvent(
                    run_id=run.id,
                    sequence_no=1,
                    event_type="state_transition",
                    from_status=None,
                    to_status=RunStatus.QUEUED.value,
                    message_code="SYNC_RUN_QUEUED",
                    safe_details={"retry_failed_work_items": len(copied_work_items)},
                    occurred_at=utc_now(),
                    actor_ref=actor_ref,
                )
            )
            self.session.commit()
        except ApiError:
            self.session.rollback()
            raise
        except IntegrityError:
            self.session.rollback()
            raise ApiError(code=SYNC_RUN_ALREADY_RUNNING, status_code=409) from None
        except Exception:
            self.session.rollback()
            raise

        return self._created(run)

    def refund_mart_pending_days(self, account_refs: frozenset[str]) -> RefundMartPendingData:
        return RefundMartPendingData(
            items=[
                RefundMartPendingDay(source_account_ref=account, business_date=day, run_id=run_id)
                for account, day, run_id in self.repository.refund_mart_pending_days(account_refs)
            ]
        )

    def _read_runs(self, rows, actor_ref: str | None) -> list[SyncRunRead]:
        from app.modules.ads_billing.task import attach_billing_progress
        from app.modules.wfs_fees.report_sync.progress import attach_progress

        runs = attach_progress(
            self.session, [SyncRunRead.model_validate(row) for row in rows], actor_ref
        )
        attach_billing_progress(self.session, runs)
        return runs

    def task_dashboard(
        self, account_refs: frozenset[str], actor_ref: str | None = None
    ) -> SyncTaskDashboardData:
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        start = datetime(today.year, today.month, today.day, tzinfo=ZoneInfo("Asia/Shanghai"))
        latest, counts = self.repository.task_dashboard(
            account_refs, start, start + timedelta(days=1)
        )
        return SyncTaskDashboardData(
            latest_runs=self._read_runs(latest, actor_ref),
            today_stats=[
                SyncTaskTodayStat(
                    interface_id=interface_id,
                    source_account_ref=account,
                    runs=runs,
                    success=success,
                    failed=failed,
                )
                for interface_id, account, runs, success, failed in counts
            ],
        )

    def list_failures(
        self, query: SyncFailureQuery, account_refs: frozenset[str]
    ) -> tuple[SyncFailureData, int]:
        rows, total = self.repository.list_failures(
            account_refs, query.from_at, query.to_at, query.page, query.page_size
        )
        items = []
        for row in rows:
            category: Literal["timeout", "partial", "failed"] = "failed"
            if row.error_code in {"SYNC_EXECUTION_TIMEOUT", "SYNC_LOCK_LEASE_EXPIRED"}:
                category = "timeout"
            elif (
                row.status == "succeeded"
                or row.work_items_succeeded > 0
                or row.error_code == "SYNC_WFS_STORE_PARTIAL"
            ):
                category = "partial"
            items.append(
                SyncFailureRead(
                    run_id=row.id,
                    provider=row.provider,
                    interface_key=row.interface_key,
                    status=row.status,
                    category=category,
                    occurred_at=row.finished_at or row.created_at,
                    time_source="finished_at" if row.finished_at else "created_at",
                    work_items_failed=row.work_items_failed,
                    retry_of_run_id=row.retry_of_run_id,
                )
            )
        return SyncFailureData(items=items), total

    def list_runs(
        self, query: SyncRunListQuery, account_refs: frozenset[str], actor_ref: str | None = None
    ) -> tuple[SyncRunListData, int]:
        rows, total = self.repository.list_runs(
            account_refs=account_refs,
            source_account_ref=query.source_account_ref,
            include_product_detail=query.include_product_detail,
            provider=query.provider,
            interface_key=query.interface_key,
            status=query.status.value if query.status else None,
            trigger_type=query.trigger_type.value if query.trigger_type else None,
            created_from=query.created_from,
            created_to=query.created_to,
            page=query.page,
            page_size=query.page_size,
        )
        return SyncRunListData(items=self._read_runs(rows, actor_ref)), total

    def get_run(
        self, run_id: UUID, account_refs: frozenset[str], actor_ref: str | None = None
    ) -> SyncRunRead:
        run = self._read_runs([self._require_run(run_id, account_refs)], actor_ref)[0]
        if run.ads_execution:
            from app.modules.ads_billing.progress import timeline

            run.ads_execution.steps = timeline(self.session, run.id)
        return run

    def list_work_items(
        self,
        run_id: UUID,
        query: WorkItemListQuery,
        account_refs: frozenset[str],
        actor_ref: str | None = None,
    ) -> tuple[WorkItemListData, int]:
        run = self._require_run(run_id, account_refs)
        scope_keys = None
        if (
            run.provider == "walmart"
            and run.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
        ):
            from app.modules.wfs_fees.report_sync.backfill import store_grants

            grants = store_grants(
                self.session,
                actor_ref or "",
                run.source_account_ref,
                "page:data-center:task-center:view",
            )
            if "*" not in grants:
                scope_keys = grants
        rows, total = self.repository.list_work_items(
            scope_keys=scope_keys,
            run_id=run_id,
            status=query.status.value if query.status else None,
            request_kind=query.request_kind.value if query.request_kind else None,
            page=query.page,
            page_size=query.page_size,
        )
        return WorkItemListData(items=[WorkItemRead.model_validate(row) for row in rows]), total

    def list_raw_request_refs(
        self,
        run_id: UUID,
        *,
        page: int,
        page_size: int,
        account_refs: frozenset[str],
    ) -> tuple[RawRequestMetadataListData, int]:
        self._require_run(run_id, account_refs)
        rows, total = self.repository.list_raw_request_refs(
            run_id=run_id, page=page, page_size=page_size
        )
        items = [
            RawRequestMetadataRead(
                id=ref.id,
                run_id=ref.run_id,
                work_item_id=ref.work_item_id,
                raw_blob_id=ref.raw_blob_id,
                request_kind=RequestKind(ref.request_kind),
                attempt_no=ref.attempt_no,
                request_safe_params=ref.request_safe_params,
                http_status=ref.http_status,
                provider_code=ref.provider_code,
                is_success=ref.is_success,
                response_count=ref.response_count,
                response_hash=blob.response_hash,
                payload_bytes=blob.payload_bytes,
                storage_mode=cast(Literal["database", "archive"], blob.storage_mode),
                archive_present=blob.archive_uri is not None,
                requested_at=ref.requested_at,
                received_at=ref.received_at,
            )
            for ref, blob in rows
        ]
        return RawRequestMetadataListData(items=items), total

    def _create_config_run(
        self,
        config_id: UUID,
        *,
        trigger: TriggerType,
        payload: TriggerRequest,
        actor_ref: str,
        request_id: str,
        account_refs: frozenset[str],
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        productlist_only: bool = False,
        require_wfs_selection: bool = False,
    ) -> SyncRunCreated:
        config = self._require_config(config_id, account_refs)
        interface = self.repository.get_interface(config.interface_id)
        if interface is None:
            raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
        from app.modules.woocommerce_products.task_center import is_woo_interface

        is_woo = is_woo_interface(interface)
        from app.modules.shopify.contracts import matches

        is_shopify = matches(interface)
        if interface.provider == "shopify" and (not is_shopify or trigger is TriggerType.BACKFILL):
            raise ApiError(code="SHOPIFY_CONTRACT_CONFLICT", status_code=409)
        from app.modules.woocommerce_products.auto_publish_task import is_publish_interface

        is_woo_publish = is_publish_interface(interface)
        from app.modules.listing_rule_config.task_center import is_listing_interface

        is_listing = is_listing_interface(interface)
        from app.modules.base_data_linkage.task_center import is_linkage_interface

        is_linkage = is_linkage_interface(interface)
        if is_linkage and trigger is TriggerType.BACKFILL:
            raise ApiError(code="BASE_LINKAGE_BACKFILL_NOT_SUPPORTED", status_code=409)
        if is_listing and trigger is TriggerType.BACKFILL:
            raise ApiError(code="LISTING_BACKFILL_NOT_SUPPORTED", status_code=409)
        if (is_woo or is_woo_publish) and trigger is TriggerType.BACKFILL:
            raise ApiError(code="WOO_BACKFILL_NOT_SUPPORTED", status_code=409)
        # PMC · WFS「WFS 创建结果拉取」（#413 审核 P1-1）：确认创建 / 重试 / 立即回查 /
        # 补取箱唛要立即建一次手动运行；它只处理待办的票，没有日期窗口，不补数据
        from app.modules.pmc_wfs.creation_task import is_creation_interface

        is_wfs_creation = is_creation_interface(interface)
        if is_wfs_creation and trigger is TriggerType.BACKFILL:
            raise ApiError(code="WFS_CREATION_BACKFILL_NOT_SUPPORTED", status_code=409)
        # 沃尔玛 WFS 费用报表自动拉取（WF-1）：只接手动 / 定时 / 重试；排期自己算日期，不接补数据
        is_walmart_wfs_fee = (
            interface.provider == WALMART_WFS_FEE_PROVIDER
            and interface.interface_key == WALMART_WFS_FEE_SYNC_SPEC.interface_key
            and interface.handler_key == WALMART_WFS_FEE_SYNC_SPEC.handler_key
        )
        if is_walmart_wfs_fee and require_wfs_selection:
            raise ApiError(code="WFS_REPORT_SELECTION_REQUIRED", status_code=409)
        if is_walmart_wfs_fee and trigger is TriggerType.BACKFILL:
            raise ApiError(code="WFS_REPORT_BACKFILL_NOT_SUPPORTED", status_code=409)
        is_data_pages = (
            interface.provider == "lingxing"
            and interface.interface_key in DATA_PAGES_EXECUTABLE_INTERFACE_KEYS
            and interface.method == "POST"
        )
        if not config.is_enabled or (not interface.outbound_enabled and not is_data_pages):
            raise ApiError(code=SYNC_INTERFACE_DISABLED, status_code=409)
        is_productlist = (
            interface.provider == "lingxing"
            and interface.interface_key == "productList"
            and interface.method == "POST"
            and interface.endpoint_path == "/erp/sc/routing/data/local_inventory/productList"
            and interface.request_kind == "offset_page"
        )
        is_productinfo = (
            interface.provider == "lingxing"
            and interface.interface_key == "batchGetProductInfo"
            and interface.method == "POST"
            and interface.endpoint_path
            == "/erp/sc/routing/data/local_inventory/batchGetProductInfo"
            and interface.request_kind == "id_batch_page"
        )
        purchase_spec = PMC_PURCHASE_SPECS_BY_INTERFACE_KEY.get(interface.interface_key)
        is_pmc_purchase = (
            purchase_spec is not None
            and interface.provider == "lingxing"
            and interface.method == "POST"
            and interface.endpoint_path == purchase_spec.endpoint_path
            and interface.request_kind == "offset_page"
            and interface.handler_key == purchase_spec.handler_key
        )
        is_finance_approval = (
            interface.provider == FINANCE_APPROVAL_PROVIDER
            and interface.interface_key == FINANCE_APPROVAL_SYNC_SPEC.interface_key
            and interface.handler_key == FINANCE_APPROVAL_SYNC_SPEC.handler_key
        )
        is_fx = (
            interface.provider == "lingxing"
            and interface.interface_key == FX_RATE_SYNC_SPEC.interface_key
            and interface.method == "POST"
            and interface.endpoint_path == FX_RATE_SYNC_SPEC.endpoint_path
            and interface.handler_key == FX_RATE_SYNC_SPEC.handler_key
        )
        is_walmart_bill = (
            interface.provider == "lingxing"
            and interface.interface_key == WALMART_BILL_SYNC_SPEC.interface_key
            and interface.method == "POST"
            and interface.endpoint_path == WALMART_BILL_SYNC_SPEC.endpoint_path
            and interface.handler_key == WALMART_BILL_SYNC_SPEC.handler_key
        )
        is_wfs_settlement = (
            interface.provider == "lingxing"
            and interface.method == "POST"
            and any(
                interface.interface_key == spec.interface_key
                and interface.endpoint_path == spec.endpoint_path
                and interface.handler_key == spec.handler_key
                for spec in (WFS_SETTLEMENT_SYNC_SPEC, WFS_SETTLEMENT_V2_SPEC)
            )
        )
        is_wfs_cost_flow = (
            interface.provider == "lingxing"
            and interface.interface_key == WFS_COST_VALUATION_SYNC_SPEC.interface_key
            and interface.endpoint_path == WFS_COST_VALUATION_SYNC_SPEC.endpoint_path
            and interface.handler_key == WFS_COST_VALUATION_SYNC_SPEC.handler_key
        )
        is_fin_shipping = interface.provider == "lingxing" and any(
            interface.interface_key == spec.interface_key
            and interface.handler_key == spec.handler_key
            for spec in FIN_SHIPPING_SYNC_SPECS
        )
        # 沃尔玛 SEM（PR-SEM-1）：走沃尔玛通用签名通道；补数据 = 补效果报表的日期范围
        is_walmart_sem = (
            interface.provider == WALMART_SEM_PROVIDER
            and interface.interface_key == WALMART_SEM_SYNC_SPEC.interface_key
            and interface.endpoint_path == WALMART_SEM_SYNC_SPEC.endpoint_path
            and interface.handler_key == WALMART_SEM_SYNC_SPEC.handler_key
        )
        domestic_spec = PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY.get(interface.interface_key)
        is_pmc_domestic = (
            domestic_spec is not None
            and interface.provider == "lingxing"
            and interface.method == "POST"
            and interface.endpoint_path == domestic_spec.endpoint_path
            and interface.request_kind == domestic_spec.request_kind
            and interface.handler_key == domestic_spec.handler_key
        )
        # Manual runs must match the registered Lingxing contract, even for a known WFS key.
        pmc_wfs_spec = PMC_WFS_SPECS_BY_INTERFACE_KEY.get(interface.interface_key)
        is_pmc_wfs = (
            pmc_wfs_spec is not None
            and interface.provider == "lingxing"
            and interface.method == "POST"
            and interface.endpoint_path == pmc_wfs_spec.endpoint_path
            and interface.request_kind == pmc_wfs_spec.request_kind
            and interface.handler_key == pmc_wfs_spec.handler_key
        )
        from app.modules.integration_sync.ad_delivery_contract import SPECS as delivery_specs
        from app.modules.integration_sync.ad_delivery_contract import (
            matches_contract,
            valid_window,
        )

        is_delivery = interface.provider == "lingxing" and interface.interface_key in delivery_specs
        if is_delivery and (
            not matches_contract(interface, config.source_account_ref)
            or not valid_window(
                delivery_specs[interface.interface_key], trigger.value, window_start, window_end
            )
        ):
            raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422)
        is_campaign = False
        if interface.provider == "lingxing" and interface.interface_key == "walmartCampaignSpList":
            from app.modules.integration_sync.ad_campaign_job import matches

            is_campaign = matches(interface, config.source_account_ref)
            if not is_campaign or trigger is TriggerType.BACKFILL:
                raise ApiError(code=SYNC_PRODUCTLIST_ONLY, status_code=409)
        if productlist_only and not (
            is_campaign
            or is_delivery
            or is_productlist
            or is_productinfo
            or is_pmc_purchase
            or is_pmc_domestic
            or is_pmc_wfs
            or is_data_pages
            or is_finance_approval
            or is_fx
            or is_walmart_bill
            or is_wfs_cost_flow
            or is_wfs_settlement
            or is_fin_shipping
            or is_woo
            or is_woo_publish
            or is_shopify
            or is_listing
            or is_linkage
            or is_walmart_sem
            or (
                interface.provider == "walmart"
                and interface.interface_key == "walmartAdsBilling"
                and interface.handler_key == "walmart.ads_billing.v1"
                and trigger is not TriggerType.BACKFILL
            )
            or is_wfs_creation
            or is_walmart_wfs_fee
        ):
            raise ApiError(code=SYNC_PRODUCTLIST_ONLY, status_code=409)
        # PMC purchase and domestic feeds run from the task center with every trigger
        # (manual, schedule, retry, backfill; Rocky 2026-11-04). The handler fills a rolling
        # window when a run carries none and keeps the per-run window cap.
        if (
            is_data_pages
            and interface.interface_key in AD_INTERFACES
            and trigger is TriggerType.BACKFILL
        ):
            tz = ZoneInfo("America/Los_Angeles")
            if window_start is None or window_end is None:
                raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422)
            start, end = window_start.astimezone(tz).date(), window_end.astimezone(tz).date()
            if not 0 <= (end - start).days < 31 or end > utc_now().astimezone(tz).date():
                raise ApiError(code=ErrorCode.VALIDATION_ERROR, status_code=422)
        if is_productinfo and trigger is TriggerType.BACKFILL:
            raise ApiError(
                code=SYNC_PRODUCTINFO_BACKFILL_NOT_SUPPORTED,
                status_code=409,
            )
        # Freeze new manual refund date windows before the queue write, so
        # retries cannot drift when worker execution fails or is delayed.
        if (
            trigger is TriggerType.MANUAL
            and interface.provider == "lingxing"
            and interface.interface_key == "walmartReturnOrderList"
        ):
            window_start, window_end = refund_window(utc_now(), config.max_pages)
        # 成本计价流水每次必须带窗口：手动同步也按最近 60 天，入队前定死，重试不漂移
        if trigger is TriggerType.MANUAL and is_wfs_settlement:
            window_start, window_end = wfs_settlement_rolling_window(utc_now(), get_settings())
        from . import offsite_backfill as offsite

        saved = None
        if isinstance(payload, BackfillRequest) and (
            payload.offsite_store is not None or payload.revisit or is_wfs_settlement
        ):
            if (
                not is_wfs_settlement
                or interface.handler_key != WFS_SETTLEMENT_V2_SPEC.handler_key
                or not payload.offsite_store
                or not window_start
                or not window_end
            ):
                raise ApiError(code="OFFSITE_SCOPE_REQUIRED", status_code=422)
            window_start = window_start.astimezone(UTC)
            window_end = window_end.astimezone(UTC)
            saved = offsite.plan(
                self.session,
                config.source_account_ref,
                actor_ref,
                payload.offsite_store,
                window_start,
                window_end,
                payload.revisit,
            )
            payload = payload.model_copy(
                update={
                    "idempotency_key": offsite.key(
                        config.id, actor_ref, payload.idempotency_key or uuid4()
                    )
                }
            )
        if trigger is TriggerType.MANUAL and is_wfs_cost_flow:
            window_start, window_end = wfs_cost_valuation_rolling_window(utc_now())
        run = self._new_run(
            config_id=config.id,
            interface_id=interface.id,
            provider=interface.provider,
            interface_key=interface.interface_key,
            source_account_ref=config.source_account_ref,
            trigger=trigger,
            payload=payload,
            actor_ref=actor_ref,
            request_id=request_id,
            window_start=window_start,
            window_end=window_end,
        )
        if saved:
            offsite.bind(run, saved, self.session, actor_ref, window_start, window_end)
        return self._persist_queued_run(
            run, actor_ref, record_event=not is_productlist, offsite_scope=saved
        )

    def _new_run(
        self,
        *,
        config_id: UUID | None,
        interface_id: UUID,
        provider: str,
        interface_key: str,
        source_account_ref: str,
        trigger: TriggerType,
        payload: TriggerRequest,
        actor_ref: str,
        request_id: str,
        parent_run_id: UUID | None = None,
        retry_of_run_id: UUID | None = None,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> IntegrationSyncRun:
        idempotency_key = payload.idempotency_key or f"{trigger.value}:{uuid4()}"
        existing = self.repository.find_run_by_idempotency(idempotency_key)
        if existing is not None:
            if existing.source_account_ref != source_account_ref:
                raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
            return existing
        return IntegrationSyncRun(
            config_id=config_id,
            interface_id=interface_id,
            provider=provider,
            interface_key=interface_key,
            source_account_ref=source_account_ref,
            trigger_type=trigger.value,
            status=RunStatus.QUEUED.value,
            parent_run_id=parent_run_id,
            retry_of_run_id=retry_of_run_id,
            idempotency_key=idempotency_key,
            requested_by=actor_ref,
            request_id=request_id,
            reason=payload.reason,
            window_start=window_start,
            window_end=window_end,
            queued_at=utc_now(),
            work_items_total=0,
            work_items_succeeded=0,
            work_items_failed=0,
            records_seen=0,
            records_written=0,
        )

    def _persist_queued_run(
        self,
        run: IntegrationSyncRun,
        actor_ref: str,
        *,
        record_event: bool = True,
        wfs_targets: list["Target"] | None = None,
        offsite_scope: dict | None = None,
    ) -> SyncRunCreated:
        if (
            run.id is not None
            and self.repository.find_run_by_idempotency(run.idempotency_key) is run
        ):
            return self._created(run)
        try:
            self.repository.add_run(run)
            if wfs_targets:
                self.repository.add_work_items(
                    [
                        IntegrationSyncRunWorkItem(
                            run_id=run.id,
                            ordinal=n,
                            request_kind="offset_page",
                            status="queued",
                            offset_value=n - 1,
                            length_value=1,
                            scope_key=t.store_id,
                            attempt_count=0,
                            request_safe_params={
                                **t.model_dump(mode="json"),
                                "auto_follow_up": True,
                            },
                        )
                        for n, t in enumerate(wfs_targets, start=1)
                    ]
                )
            if record_event:
                self.repository.add_event(
                    IntegrationSyncRunEvent(
                        run_id=run.id,
                        sequence_no=1,
                        event_type="state_transition",
                        from_status=None,
                        to_status=RunStatus.QUEUED.value,
                        message_code="SYNC_RUN_QUEUED",
                        safe_details=offsite_scope,
                        occurred_at=utc_now(),
                        actor_ref=actor_ref,
                    )
                )
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            raise ApiError(code=SYNC_RUN_ALREADY_RUNNING, status_code=409) from None
        return self._created(run)

    @staticmethod
    def _created(run: IntegrationSyncRun) -> SyncRunCreated:
        return SyncRunCreated(
            run_id=run.id,
            trigger_type=TriggerType(run.trigger_type),
            status=RunStatus(run.status),
            retry_of_run_id=run.retry_of_run_id,
        )

    def _require_config(
        self, config_id: UUID, account_refs: frozenset[str]
    ) -> IntegrationSyncConfig:
        config = self.repository.get_config(config_id, account_refs)
        if config is None:
            raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
        return config

    def _require_run(self, run_id: UUID, account_refs: frozenset[str]) -> IntegrationSyncRun:
        run = self.repository.get_run(run_id, account_refs)
        if run is None:
            raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
        return run


def changed_field_names(values: Mapping[str, object]) -> list[str]:
    """Return audit-safe field names only; values remain outside logs/events."""
    return sorted(values)
