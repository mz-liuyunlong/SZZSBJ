import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select, text, tuple_
from sqlalchemy.orm import Session, aliased, load_only

from app.celery_app import SYNC_QUEUES, integration_sync_execution_queue_enabled, split_sync_enabled
from app.modules.integration_sync.execution_registry import (
    DATA_PAGES_EXECUTABLE_INTERFACE_KEYS,
    DISPATCH_RESERVATION_SECONDS,
    dispatch_group,
    sync_dispatch_capacity,
)
from app.modules.integration_sync.execution_registry import (
    RECOVERABLE_INTERFACE_KEYS as RECOVERABLE_INTERFACE_KEYS,
)
from app.modules.integration_sync.execution_registry import (
    RECOVERABLE_RUNS as RECOVERABLE_RUNS,
)
from app.modules.integration_sync.models import (
    ApiRawBlob,
    ApiRawRequestRef,
    DataLineage,
    IntegrationInterface,
    IntegrationInterfaceDependency,
    IntegrationSyncConfig,
    IntegrationSyncLock,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    IntegrationSyncRunWorkItem,
    LingxingProductInfoBatchItem,
    LingxingProductListSkuRef,
    ParseJob,
    RawRetentionPolicy,
    utc_now,
)
from app.modules.sku_detail.models import LingxingSkuIdentity


class IntegrationSyncRepository:
    """Persistence only: callers own commit/rollback and task dispatch."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def list_configured_source_account_refs(self) -> frozenset[str]:
        """Return the governed account universe; RBAC decides the caller's subset."""
        values = self.session.scalars(
            select(IntegrationSyncConfig.source_account_ref).distinct()
        ).all()
        return frozenset(value for raw_value in values if (value := str(raw_value).strip()))

    def list_interfaces(
        self, *, provider: str | None, enabled: bool | None, page: int, page_size: int
    ) -> tuple[list[IntegrationInterface], int]:
        statement = select(IntegrationInterface)
        if provider is not None:
            statement = statement.where(IntegrationInterface.provider == provider)
        if enabled is not None:
            statement = statement.where(IntegrationInterface.outbound_enabled == enabled)
        return self._page(
            statement.order_by(
                IntegrationInterface.provider,
                IntegrationInterface.interface_key,
                IntegrationInterface.id,
            ),
            page,
            page_size,
        )

    def list_configs(
        self,
        *,
        account_refs: frozenset[str],
        provider: str | None,
        interface_key: str | None,
        enabled: bool | None,
        page: int,
        page_size: int,
    ) -> tuple[list[IntegrationSyncConfig], int]:
        statement = (
            select(IntegrationSyncConfig)
            .join(IntegrationInterface)
            .where(IntegrationSyncConfig.source_account_ref.in_(account_refs))
        )
        if provider is not None:
            statement = statement.where(IntegrationInterface.provider == provider)
        if interface_key is not None:
            statement = statement.where(IntegrationInterface.interface_key == interface_key)
        if enabled is not None:
            statement = statement.where(IntegrationSyncConfig.is_enabled == enabled)
        return self._page(
            statement.order_by(IntegrationSyncConfig.updated_at.desc(), IntegrationSyncConfig.id),
            page,
            page_size,
        )

    def get_config(
        self, config_id: UUID, account_refs: frozenset[str]
    ) -> IntegrationSyncConfig | None:
        return self.session.scalar(
            select(IntegrationSyncConfig).where(
                IntegrationSyncConfig.id == config_id,
                IntegrationSyncConfig.source_account_ref.in_(account_refs),
            )
        )

    def get_interface(self, interface_id: UUID) -> IntegrationInterface | None:
        return self.session.get(IntegrationInterface, interface_id)

    def get_interface_by_key(
        self, provider: str, interface_key: str
    ) -> IntegrationInterface | None:
        return self.session.scalar(
            select(IntegrationInterface).where(
                IntegrationInterface.provider == provider,
                IntegrationInterface.interface_key == interface_key,
            )
        )

    def get_retention_policy(self, policy_key: str) -> RawRetentionPolicy | None:
        return self.session.scalar(
            select(RawRetentionPolicy).where(
                RawRetentionPolicy.policy_key == policy_key,
                RawRetentionPolicy.is_active.is_(True),
            )
        )

    def get_retention_policy_by_key(self, policy_key: str) -> RawRetentionPolicy | None:
        return self.session.scalar(
            select(RawRetentionPolicy).where(RawRetentionPolicy.policy_key == policy_key)
        )

    def get_config_by_scope(
        self,
        interface_id: UUID,
        source_account_ref: str,
    ) -> IntegrationSyncConfig | None:
        return self.session.scalar(
            select(IntegrationSyncConfig).where(
                IntegrationSyncConfig.interface_id == interface_id,
                IntegrationSyncConfig.source_account_ref == source_account_ref,
            )
        )

    def add_catalog_record[ModelT](self, record: ModelT) -> ModelT:
        self.session.add(record)
        self.session.flush()
        return record

    def has_dependency(self, source_id: UUID, target_id: UUID) -> bool:
        return (
            self.session.scalar(
                select(IntegrationInterfaceDependency.id).where(
                    IntegrationInterfaceDependency.source_interface_id == source_id,
                    IntegrationInterfaceDependency.target_interface_id == target_id,
                )
            )
            is not None
        )

    def update_config(
        self, config: IntegrationSyncConfig, values: Mapping[str, object]
    ) -> IntegrationSyncConfig:
        for name, value in values.items():
            setattr(config, name, value)
        self.session.flush()
        return config

    def get_run(self, run_id: UUID, account_refs: frozenset[str]) -> IntegrationSyncRun | None:
        return self.session.scalar(
            select(IntegrationSyncRun).where(
                IntegrationSyncRun.id == run_id,
                IntegrationSyncRun.source_account_ref.in_(account_refs),
            )
        )

    def get_run_for_update(
        self, run_id: UUID, *, skip_locked: bool = False
    ) -> IntegrationSyncRun | None:
        return self.session.scalar(
            select(IntegrationSyncRun)
            .where(IntegrationSyncRun.id == run_id)
            .with_for_update(skip_locked=skip_locked)
            .execution_options(populate_existing=True)
        )

    def batch_size_for_run(self, run: IntegrationSyncRun) -> int | None:
        if run.config_id is None:
            return None
        return self.session.scalar(
            select(IntegrationSyncConfig.batch_size).where(
                IntegrationSyncConfig.id == run.config_id
            )
        )

    def max_attempts_for_run(self, run: IntegrationSyncRun) -> int:
        if run.config_id is None:
            return 1
        value = self.session.scalar(
            select(IntegrationSyncConfig.max_attempts).where(
                IntegrationSyncConfig.id == run.config_id
            )
        )
        return int(value or 1)

    def find_run_by_idempotency(self, idempotency_key: str) -> IntegrationSyncRun | None:
        return self.session.scalar(
            select(IntegrationSyncRun).where(IntegrationSyncRun.idempotency_key == idempotency_key)
        )

    def has_running_run(self, provider: str, interface_key: str) -> bool:
        return (
            self.session.scalar(
                select(IntegrationSyncRun.id)
                .where(
                    IntegrationSyncRun.provider == provider,
                    IntegrationSyncRun.interface_key == interface_key,
                    IntegrationSyncRun.status == "running",
                )
                .limit(1)
            )
            is not None
        )

    def productlist_run_aggregate_counts(
        self,
        run_id: UUID,
        source_account_ref: str,
    ) -> tuple[int, int, int, int]:
        raw_blobs = self.session.scalar(
            select(func.count(func.distinct(ApiRawRequestRef.raw_blob_id))).where(
                ApiRawRequestRef.run_id == run_id
            )
        )
        request_refs = self.session.scalar(
            select(func.count())
            .select_from(ApiRawRequestRef)
            .where(ApiRawRequestRef.run_id == run_id)
        )
        productlist_refs = self.session.scalar(
            select(func.count())
            .select_from(LingxingProductListSkuRef)
            .where(LingxingProductListSkuRef.run_id == run_id)
        )
        active_identities = self.session.scalar(
            select(func.count())
            .select_from(LingxingSkuIdentity)
            .where(
                LingxingSkuIdentity.provider == "lingxing",
                LingxingSkuIdentity.source_account_ref == source_account_ref,
                LingxingSkuIdentity.is_active.is_(True),
            )
        )
        return (
            int(raw_blobs or 0),
            int(request_refs or 0),
            int(productlist_refs or 0),
            int(active_identities or 0),
        )

    def add_run(self, run: IntegrationSyncRun) -> IntegrationSyncRun:
        self.session.add(run)
        self.session.flush()
        return run

    def record_business_anomaly(
        self,
        *,
        run_id: UUID,
        account: str,
        interface_key: str,
        business_date: date,
        error_code: str,
        details: dict[str, object] | None = None,
        subject_key: str = "date-scope",
        store_id: str | None = None,
        item_id: str | None = None,
        msku: str | None = None,
        local_sku: str | None = None,
        platform_order_no: str | None = None,
    ) -> None:
        """Upsert one scoped exception; never create guessed SKU/order identities."""
        self.session.execute(
            text(
                "insert into gov_integration_sync_anomalies "
                "(id,run_id,source_account_ref,interface_key,business_date,error_code,"
                "subject_key,store_id,item_id,msku,local_sku,platform_order_no,"
                "details,first_seen_at,last_seen_at,occurrence_count,status) "
                "values (:id,:run_id,:account,:interface_key,:day,:code,:subject_key,"
                ":store_id,:item_id,:msku,:local_sku,:platform_order_no,"
                "cast(:details as jsonb),now(),now(),1,'pending') "
                "on conflict on constraint uq_gov_sync_anomaly_identity do update set "
                "run_id=excluded.run_id,last_seen_at=now(),"
                "occurrence_count=gov_integration_sync_anomalies.occurrence_count+1,"
                "details=case when excluded.details ? 'sample_isolation_active' "
                "then excluded.details else gov_integration_sync_anomalies.details end,"
                "status=case when gov_integration_sync_anomalies.status "
                "in ('resolved','dismissed') "
                "then 'pending' else gov_integration_sync_anomalies.status end"
            ),
            {
                "id": uuid4(),
                "run_id": run_id,
                "account": account,
                "interface_key": interface_key,
                "day": business_date,
                "code": error_code,
                "details": json.dumps(details or {}),
                "subject_key": subject_key,
                "store_id": store_id,
                "item_id": item_id,
                "msku": msku,
                "local_sku": local_sku,
                "platform_order_no": platform_order_no,
            },
        )

    def record_sample_exceedance_details(
        self, *, run_id: UUID, account: str, interface_key: str, business_date: date
    ) -> int:
        """Materialize item/order evidence for verified sample > direct SaleStat."""
        rows = (
            self.session.execute(
                text(
                    "with gross as ("
                    "select store_id,item_id,trim(msku) msku,"
                    "sum(coalesce(sales_qty,0)) sales_qty,"
                    "sum(coalesce(sales_amount,0)) sales_amount "
                    "from fact_walmart_sales_item_daily "
                    "where source_account_ref=:account and business_date_la=:day "
                    "and allocation_status='direct' group by 1,2,3),"
                    "sample as (select store_id,item_id,trim(msku) msku,"
                    "sum(coalesce(quantity,0)) sample_qty,"
                    "sum(coalesce(unit_price_amount,0)*coalesce(quantity,0)) sample_amount "
                    "from fact_walmart_sample_order_items "
                    "where source_account_ref=:account and business_date_utc_minus_7=:day "
                    "and is_valid_sample=true and is_cancelled=false "
                    "group by 1,2,3),"
                    "bad as (select s.store_id,s.item_id,s.msku,s.sample_qty,s.sample_amount,"
                    "g.sales_qty,g.sales_amount from sample s join gross g "
                    "on g.store_id=s.store_id and g.item_id=s.item_id and g.msku=s.msku "
                    "where s.sample_qty>g.sales_qty or s.sample_amount>g.sales_amount) "
                    "select f.store_id,f.item_id,f.msku,f.local_sku,f.platform_order_no,"
                    "f.source_order_line_id,f.quantity,f.unit_price_amount,f.order_total_amount,"
                    "b.sample_qty,b.sample_amount,b.sales_qty,b.sales_amount "
                    "from fact_walmart_sample_order_items f join bad b "
                    "on b.store_id=f.store_id and b.item_id=f.item_id "
                    "and b.msku=trim(f.msku) "
                    "where f.source_account_ref=:account "
                    "and f.business_date_utc_minus_7=:day and f.is_valid_sample=true "
                    "and f.is_cancelled=false "
                    "order by f.store_id,f.item_id,f.platform_order_no "
                    "limit 200"
                ),
                {"account": account, "day": business_date},
            )
            .mappings()
            .all()
        )
        for row in rows:
            identity = "|".join(
                str(row[key] or "")
                for key in (
                    "store_id",
                    "item_id",
                    "msku",
                    "platform_order_no",
                    "source_order_line_id",
                )
            )
            self.record_business_anomaly(
                run_id=run_id,
                account=account,
                interface_key=interface_key,
                business_date=business_date,
                error_code="DATA_PAGES_CONFIRMED_SAMPLE_EXCEEDS_SALESTAT",
                subject_key=hashlib.sha256(identity.encode()).hexdigest(),
                store_id=row["store_id"],
                item_id=row["item_id"],
                msku=row["msku"],
                local_sku=row["local_sku"],
                platform_order_no=row["platform_order_no"],
                details={
                    "sample_line_quantity": str(row["quantity"]),
                    "sample_unit_price": str(row["unit_price_amount"]),
                    "sample_order_total": str(row["order_total_amount"]),
                    "sku_day_sample_qty": str(row["sample_qty"]),
                    "sku_day_sample_reference_amount": str(row["sample_amount"]),
                    "sku_day_salestat_qty": str(row["sales_qty"]),
                    "sku_day_salestat_sales": str(row["sales_amount"]),
                },
            )
        return len(rows)

    def refund_capture_business_dates(
        self, source_run_id: UUID, source_account_ref: str
    ) -> tuple[date, ...]:
        """Recover exact refund-event days from durable, account-scoped capture events."""
        rows = self.session.scalars(
            select(IntegrationSyncRunEvent.safe_details["business_date"].astext)
            .join(IntegrationSyncRun, IntegrationSyncRun.id == IntegrationSyncRunEvent.run_id)
            .where(
                IntegrationSyncRun.id == source_run_id,
                IntegrationSyncRun.source_account_ref == source_account_ref,
                IntegrationSyncRun.interface_key == "walmartReturnOrderList",
                IntegrationSyncRunEvent.message_code == "SYNC_REFUND_FACTS_COMMITTED",
            )
        ).all()
        return tuple(sorted({date.fromisoformat(value) for value in rows if value}))

    def refund_mart_pending_days(self, account_refs: frozenset[str]) -> list[tuple[str, str, UUID]]:
        """Latest pending/validated state per scoped purchase day; no data writes."""
        date_expr = IntegrationSyncRunEvent.safe_details["business_date"].astext
        statuses = (
            select(
                IntegrationSyncRun.source_account_ref.label("account"),
                date_expr.label("business_date"),
                IntegrationSyncRunEvent.run_id.label("run_id"),
                IntegrationSyncRunEvent.message_code.label("state"),
                func.row_number()
                .over(
                    partition_by=(IntegrationSyncRun.source_account_ref, date_expr),
                    order_by=(
                        IntegrationSyncRunEvent.occurred_at.desc(),
                        IntegrationSyncRunEvent.id.desc(),
                    ),
                )
                .label("rank"),
            )
            .join(IntegrationSyncRun, IntegrationSyncRun.id == IntegrationSyncRunEvent.run_id)
            .where(
                IntegrationSyncRun.source_account_ref.in_(account_refs),
                IntegrationSyncRun.interface_key == "walmartReturnOrderList",
                IntegrationSyncRunEvent.message_code.in_(
                    (
                        "SYNC_REFUND_MART_PENDING",
                        "SYNC_REFUND_MART_VALIDATED",
                    )
                ),
                date_expr.is_not(None),
            )
            .subquery()
        )
        rows = self.session.execute(
            select(statuses.c.account, statuses.c.business_date, statuses.c.run_id)
            .where(
                statuses.c.rank == 1,
                statuses.c.state == "SYNC_REFUND_MART_PENDING",
            )
            .order_by(statuses.c.business_date.desc(), statuses.c.account)
            .limit(200)
        ).all()
        return [(str(a), str(d), r) for a, d, r in rows]

    def task_dashboard(
        self, account_refs: frozenset[str], today_start: datetime, tomorrow_start: datetime
    ) -> tuple[list[IntegrationSyncRun], list[tuple[UUID, str, int, int, int]]]:
        """One latest Run per scoped interface/account, and today's Run status counts."""
        ranked = (
            select(
                IntegrationSyncRun.id.label("id"),
                func.row_number()
                .over(
                    partition_by=(
                        IntegrationSyncRun.interface_id,
                        IntegrationSyncRun.source_account_ref,
                    ),
                    order_by=(IntegrationSyncRun.created_at.desc(), IntegrationSyncRun.id.desc()),
                )
                .label("rank"),
            )
            .where(IntegrationSyncRun.source_account_ref.in_(account_refs))
            .subquery()
        )
        latest = list(
            self.session.scalars(
                select(IntegrationSyncRun)
                .join(ranked, IntegrationSyncRun.id == ranked.c.id)
                .where(ranked.c.rank == 1)
            ).all()
        )
        counts = self.session.execute(
            select(
                IntegrationSyncRun.interface_id,
                IntegrationSyncRun.source_account_ref,
                func.count(),
                func.sum(case((IntegrationSyncRun.status == "succeeded", 1), else_=0)),
                func.sum(case((IntegrationSyncRun.status == "failed", 1), else_=0)),
            )
            .where(
                IntegrationSyncRun.source_account_ref.in_(account_refs),
                func.coalesce(IntegrationSyncRun.started_at, IntegrationSyncRun.queued_at)
                >= today_start,
                func.coalesce(IntegrationSyncRun.started_at, IntegrationSyncRun.queued_at)
                < tomorrow_start,
            )
            .group_by(IntegrationSyncRun.interface_id, IntegrationSyncRun.source_account_ref)
        ).all()
        return latest, [(row[0], row[1], int(row[2]), int(row[3]), int(row[4])) for row in counts]

    def list_failures(
        self,
        account_refs: frozenset[str],
        start: datetime,
        end: datetime,
        page: int,
        page_size: int,
    ) -> tuple[list[IntegrationSyncRun], int]:
        run = IntegrationSyncRun
        # A long-running sync can finish well after the poll that saw its creation.
        occurred = func.coalesce(run.finished_at, run.created_at)
        statement = (
            select(run)
            .options(
                load_only(
                    run.id,
                    run.provider,
                    run.interface_key,
                    run.status,
                    run.finished_at,
                    run.created_at,
                    run.work_items_failed,
                    run.work_items_succeeded,
                    run.error_code,
                    run.retry_of_run_id,
                    raiseload=True,
                )
            )
            .where(
                run.source_account_ref.in_(account_refs),
                occurred >= start,
                occurred < end,
                or_(
                    run.status == "failed",
                    and_(run.status == "succeeded", run.work_items_failed > 0),
                ),
            )
            .order_by(occurred, run.id)
        )
        # Count only matching IDs. A subquery over the entity would select raw error text.
        count = statement.with_only_columns(func.count(run.id)).order_by(None)
        total = int(self.session.scalar(count) or 0)
        rows = self.session.scalars(statement.offset((page - 1) * page_size).limit(page_size))
        return list(rows.all()), total

    def list_runs(
        self,
        *,
        account_refs: frozenset[str],
        provider: str | None,
        interface_key: str | None,
        status: str | None,
        trigger_type: str | None,
        created_from: datetime | None,
        created_to: datetime | None,
        page: int,
        page_size: int,
        source_account_ref: str | None = None,
        include_product_detail: bool = False,
    ) -> tuple[list[IntegrationSyncRun], int]:
        statement = select(IntegrationSyncRun).where(
            IntegrationSyncRun.source_account_ref.in_(account_refs)
        )
        filters = (
            (IntegrationSyncRun.source_account_ref, source_account_ref),
            (IntegrationSyncRun.provider, provider),
            (IntegrationSyncRun.interface_key, None if include_product_detail else interface_key),
            (IntegrationSyncRun.status, status),
            (IntegrationSyncRun.trigger_type, trigger_type),
        )
        for column, value in filters:
            if value is not None:
                statement = statement.where(column == value)
        if include_product_detail:
            if interface_key != "productList" or source_account_ref is None:
                raise ValueError("Product detail merged logs require account and ProductList")
            statement = statement.where(
                IntegrationSyncRun.interface_key.in_(("productList", "batchGetProductInfo"))
            )
        if created_from is not None:
            statement = statement.where(IntegrationSyncRun.created_at >= created_from)
        if created_to is not None:
            statement = statement.where(IntegrationSyncRun.created_at <= created_to)
        return self._page(
            statement.order_by(IntegrationSyncRun.created_at.desc(), IntegrationSyncRun.id),
            page,
            page_size,
        )

    def list_work_items(
        self,
        *,
        run_id: UUID,
        status: str | None,
        request_kind: str | None,
        page: int,
        page_size: int,
        scope_keys: set[str] | None = None,
    ) -> tuple[list[IntegrationSyncRunWorkItem], int]:
        statement = select(IntegrationSyncRunWorkItem).where(
            IntegrationSyncRunWorkItem.run_id == run_id
        )
        if scope_keys is not None:
            statement = statement.where(IntegrationSyncRunWorkItem.scope_key.in_(scope_keys))
        if status is not None:
            statement = statement.where(IntegrationSyncRunWorkItem.status == status)
        if request_kind is not None:
            statement = statement.where(IntegrationSyncRunWorkItem.request_kind == request_kind)
        return self._page(
            statement.order_by(IntegrationSyncRunWorkItem.ordinal, IntegrationSyncRunWorkItem.id),
            page,
            page_size,
        )

    def list_work_items_for_run(
        self,
        run_id: UUID,
    ) -> list[IntegrationSyncRunWorkItem]:
        return list(
            self.session.scalars(
                select(IntegrationSyncRunWorkItem)
                .where(IntegrationSyncRunWorkItem.run_id == run_id)
                .order_by(IntegrationSyncRunWorkItem.ordinal, IntegrationSyncRunWorkItem.id)
            ).all()
        )

    def list_batch_items_for_run(
        self,
        run_id: UUID,
    ) -> list[LingxingProductInfoBatchItem]:
        return list(
            self.session.scalars(
                select(LingxingProductInfoBatchItem)
                .where(LingxingProductInfoBatchItem.run_id == run_id)
                .order_by(
                    LingxingProductInfoBatchItem.batch_no,
                    LingxingProductInfoBatchItem.item_ordinal,
                    LingxingProductInfoBatchItem.id,
                )
            ).all()
        )

    def list_work_items_for_run_for_update(
        self,
        run_id: UUID,
    ) -> list[IntegrationSyncRunWorkItem]:
        return list(
            self.session.scalars(
                select(IntegrationSyncRunWorkItem)
                .where(IntegrationSyncRunWorkItem.run_id == run_id)
                .order_by(IntegrationSyncRunWorkItem.ordinal, IntegrationSyncRunWorkItem.id)
                .with_for_update()
            ).all()
        )

    def list_batch_items_for_run_for_update(
        self,
        run_id: UUID,
    ) -> list[LingxingProductInfoBatchItem]:
        return list(
            self.session.scalars(
                select(LingxingProductInfoBatchItem)
                .where(LingxingProductInfoBatchItem.run_id == run_id)
                .order_by(
                    LingxingProductInfoBatchItem.batch_no,
                    LingxingProductInfoBatchItem.item_ordinal,
                    LingxingProductInfoBatchItem.id,
                )
                .with_for_update()
            ).all()
        )

    def get_work_item_for_update(
        self,
        run_id: UUID,
        work_item_id: UUID,
    ) -> IntegrationSyncRunWorkItem | None:
        return self.session.scalar(
            select(IntegrationSyncRunWorkItem)
            .where(
                IntegrationSyncRunWorkItem.id == work_item_id,
                IntegrationSyncRunWorkItem.run_id == run_id,
            )
            .with_for_update()
        )

    def list_running_work_items_for_update(
        self,
        run_id: UUID,
    ) -> list[IntegrationSyncRunWorkItem]:
        return list(
            self.session.scalars(
                select(IntegrationSyncRunWorkItem)
                .where(
                    IntegrationSyncRunWorkItem.run_id == run_id,
                    IntegrationSyncRunWorkItem.status == "running",
                )
                .order_by(IntegrationSyncRunWorkItem.ordinal)
                .with_for_update()
            ).all()
        )

    def list_raw_request_refs(
        self, *, run_id: UUID, page: int, page_size: int
    ) -> tuple[list[tuple[ApiRawRequestRef, ApiRawBlob]], int]:
        base = (
            select(ApiRawRequestRef, ApiRawBlob)
            .join(ApiRawBlob, ApiRawBlob.id == ApiRawRequestRef.raw_blob_id)
            .where(ApiRawRequestRef.run_id == run_id)
        )
        total = self.session.scalar(
            select(func.count())
            .select_from(ApiRawRequestRef)
            .where(ApiRawRequestRef.run_id == run_id)
        )
        rows = self.session.execute(
            base.order_by(ApiRawRequestRef.requested_at, ApiRawRequestRef.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return [(row[0], row[1]) for row in rows], int(total or 0)

    def add_event(self, event: IntegrationSyncRunEvent) -> IntegrationSyncRunEvent:
        self.session.add(event)
        self.session.flush()
        return event

    def add_lock(self, lock: IntegrationSyncLock) -> IntegrationSyncLock:
        self.session.add(lock)
        self.session.flush()
        return lock

    def get_lock_for_run(self, run_id: UUID) -> IntegrationSyncLock | None:
        return self.session.scalar(
            select(IntegrationSyncLock).where(IntegrationSyncLock.run_id == run_id)
        )

    def get_lock_for_run_for_update(self, run_id: UUID) -> IntegrationSyncLock | None:
        return self.session.scalar(
            select(IntegrationSyncLock)
            .where(IntegrationSyncLock.run_id == run_id)
            .with_for_update()
        )

    def get_lock_for_interface(
        self, provider: str, interface_key: str
    ) -> IntegrationSyncLock | None:
        return self.session.scalar(
            select(IntegrationSyncLock)
            .where(
                IntegrationSyncLock.provider == provider,
                IntegrationSyncLock.interface_key == interface_key,
            )
            .with_for_update()
        )

    def delete_lock(self, lock: IntegrationSyncLock) -> None:
        self.session.delete(lock)
        self.session.flush()

    def next_event_sequence(self, run_id: UUID) -> int:
        current = self.session.scalar(
            select(func.max(IntegrationSyncRunEvent.sequence_no)).where(
                IntegrationSyncRunEvent.run_id == run_id
            )
        )
        return int(current or 0) + 1

    def add_work_items(
        self, items: Sequence[IntegrationSyncRunWorkItem]
    ) -> list[IntegrationSyncRunWorkItem]:
        self.session.add_all(items)
        self.session.flush()
        return list(items)

    def add_batch_items(
        self, items: Sequence[LingxingProductInfoBatchItem]
    ) -> list[LingxingProductInfoBatchItem]:
        self.session.add_all(items)
        self.session.flush()
        return list(items)

    def add_raw_blob(self, blob: ApiRawBlob) -> ApiRawBlob:
        self.session.add(blob)
        self.session.flush()
        return blob

    def find_blob_by_hash(self, response_hash: str) -> ApiRawBlob | None:
        return self.session.scalar(
            select(ApiRawBlob).where(ApiRawBlob.response_hash == response_hash)
        )

    def add_raw_request_ref(self, ref: ApiRawRequestRef) -> ApiRawRequestRef:
        self.session.add(ref)
        self.session.flush()
        return ref

    def get_raw_request_ref(self, ref_id: UUID) -> ApiRawRequestRef | None:
        return self.session.get(ApiRawRequestRef, ref_id)

    def get_raw_request_ref_for_work_item(self, work_item_id: UUID) -> ApiRawRequestRef | None:
        return self.session.scalar(
            select(ApiRawRequestRef).where(ApiRawRequestRef.work_item_id == work_item_id)
        )

    def add_productlist_refs(
        self, refs: Sequence[LingxingProductListSkuRef]
    ) -> list[LingxingProductListSkuRef]:
        self.session.add_all(refs)
        self.session.flush()
        return list(refs)

    def add_ods_records(self, records: Sequence[object]) -> None:
        """Append ODS rows (PMC purchase) in one flush; callers own the transaction."""
        if records:
            self.session.add_all(records)
            self.session.flush()

    def add_parse_job(self, job: ParseJob) -> ParseJob:
        self.session.add(job)
        self.session.flush()
        return job

    def get_parse_job(
        self,
        raw_request_ref_id: UUID,
        parser_key: str,
        parser_version: str,
    ) -> ParseJob | None:
        return self.session.scalar(
            select(ParseJob).where(
                ParseJob.raw_request_ref_id == raw_request_ref_id,
                ParseJob.parser_key == parser_key,
                ParseJob.parser_version == parser_version,
            )
        )

    def add_lineage(self, entries: Sequence[DataLineage]) -> list[DataLineage]:
        self.session.add_all(entries)
        self.session.flush()
        return list(entries)

    def list_active_lingxing_sku_ids(self, source_account_ref: str) -> list[str]:
        return list(
            self.session.scalars(
                select(LingxingSkuIdentity.lingxing_sku_id)
                .where(
                    LingxingSkuIdentity.provider == "lingxing",
                    LingxingSkuIdentity.source_account_ref == source_account_ref,
                    LingxingSkuIdentity.is_active.is_(True),
                )
                .order_by(LingxingSkuIdentity.lingxing_sku_id)
            ).all()
        )

    def get_lingxing_identity(
        self, source_account_ref: str, lingxing_sku_id: str
    ) -> LingxingSkuIdentity | None:
        return self.session.scalar(
            select(LingxingSkuIdentity).where(
                LingxingSkuIdentity.provider == "lingxing",
                LingxingSkuIdentity.source_account_ref == source_account_ref,
                LingxingSkuIdentity.lingxing_sku_id == lingxing_sku_id,
            )
        )

    def add_identity(self, identity: LingxingSkuIdentity) -> LingxingSkuIdentity:
        self.session.add(identity)
        self.session.flush()
        return identity

    def deactivate_absent_identities(
        self,
        *,
        source_account_ref: str,
        observed_ids: set[str],
        run_id: UUID,
        inactive_at: datetime,
    ) -> int:
        identities = self.session.scalars(
            select(LingxingSkuIdentity).where(
                LingxingSkuIdentity.provider == "lingxing",
                LingxingSkuIdentity.source_account_ref == source_account_ref,
                LingxingSkuIdentity.is_active.is_(True),
            )
        ).all()
        changed = 0
        for identity in identities:
            if identity.lingxing_sku_id not in observed_ids:
                identity.is_active = False
                identity.last_seen_run_id = run_id
                identity.inactive_at = inactive_at
                changed += 1
        self.session.flush()
        return changed

    def list_due_configs(self, now: datetime, *, limit: int) -> list[IntegrationSyncConfig]:
        return list(
            self.session.scalars(
                select(IntegrationSyncConfig)
                .where(
                    IntegrationSyncConfig.is_enabled.is_(True),
                    IntegrationSyncConfig.schedule_enabled.is_(True),
                    IntegrationSyncConfig.next_run_at.is_not(None),
                    IntegrationSyncConfig.next_run_at <= now,
                    # Leave the due slot pending, rather than accumulating scheduled
                    # runs for a config whose previous execution has not finished.
                    ~select(IntegrationSyncRun.id)
                    .where(
                        IntegrationSyncRun.config_id == IntegrationSyncConfig.id,
                        IntegrationSyncRun.status.in_(("queued", "running")),
                    )
                    .exists(),
                )
                .order_by(IntegrationSyncConfig.next_run_at, IntegrationSyncConfig.id)
                .with_for_update(skip_locked=True)
                .limit(limit)
            ).all()
        )

    def list_recoverable_queued_run_ids(
        self,
        queued_before: datetime,
        *,
        limit: int,
    ) -> list[UUID]:
        return list(
            self.session.scalars(
                self._runnable_query(queued_before)
                .order_by(IntegrationSyncRun.queued_at, IntegrationSyncRun.id)
                .limit(limit)
            ).all()
        )

    @staticmethod
    def _runnable_query(queued_before: datetime) -> Select[tuple[UUID]]:
        lock_key = case(
            (
                (IntegrationSyncRun.provider == "lingxing")
                & IntegrationSyncRun.interface_key.in_(
                    sorted(DATA_PAGES_EXECUTABLE_INTERFACE_KEYS)
                ),
                "dataPages",
            ),
            else_=IntegrationSyncRun.interface_key,
        )
        active = aliased(IntegrationSyncRun)
        return select(IntegrationSyncRun.id).where(
            IntegrationSyncRun.status == "queued",
            tuple_(IntegrationSyncRun.provider, IntegrationSyncRun.interface_key).in_(
                list(RECOVERABLE_RUNS)
            ),
            IntegrationSyncRun.queued_at <= queued_before,
            ~select(IntegrationSyncRunEvent.id)
            .where(
                IntegrationSyncRunEvent.run_id == IntegrationSyncRun.id,
                IntegrationSyncRunEvent.message_code == "ADS_WAITING_FOR_WINDOWS",
            )
            .exists(),
            ~select(IntegrationSyncLock.id)
            .where(
                IntegrationSyncLock.provider == IntegrationSyncRun.provider,
                IntegrationSyncLock.interface_key == lock_key,
            )
            .exists(),
            ~select(active.id)
            .where(
                active.provider == IntegrationSyncRun.provider,
                active.interface_key == IntegrationSyncRun.interface_key,
                active.status == "running",
            )
            .exists(),
            ~select(IntegrationSyncRunEvent.id)
            .where(
                IntegrationSyncRunEvent.run_id == IntegrationSyncRun.id,
                *IntegrationSyncRepository._reserved_since(queued_before),
            )
            .exists(),
        )

    @staticmethod
    def _unstarted_wfs_schedule_conditions():
        """Only WFS full-window replacement is verified to be safe to supersede.

        Other interfaces can have incremental side effects even for identical
        windows. Manual/retry/backfill runs and previously started work remain.
        """
        run = IntegrationSyncRun
        return (
            run.provider == "lingxing",
            run.interface_key == "wfsCostValuationFlow",
            run.trigger_type == "schedule",
            run.status == "queued",
            run.config_id.is_not(None),
            run.parent_run_id.is_(None),
            run.retry_of_run_id.is_(None),
            run.started_at.is_(None),
            run.finished_at.is_(None),
            run.window_start.is_not(None),
            run.window_end.is_not(None),
            run.window_end >= run.window_start,
            run.work_items_total == 0,
            run.work_items_succeeded == 0,
            run.work_items_failed == 0,
            run.records_seen == 0,
            run.records_written == 0,
            ~select(IntegrationSyncRunWorkItem.id)
            .where(IntegrationSyncRunWorkItem.run_id == run.id)
            .exists(),
            ~select(IntegrationSyncRunEvent.id)
            .where(
                IntegrationSyncRunEvent.run_id == run.id,
                IntegrationSyncRunEvent.to_status == "running",
            )
            .exists(),
        )

    @staticmethod
    def _covering_wfs_run_query(now: datetime):
        old = IntegrationSyncRun
        newer = aliased(IntegrationSyncRun)
        # A successful full-window WFS promotion is evidence, even for a
        # legitimately empty window. Do not infer coverage from queued work,
        # completion order alone or the mere presence of overlapping dates.
        return (
            select(newer.id)
            .where(
                newer.provider == old.provider,
                newer.interface_key == old.interface_key,
                newer.interface_id == old.interface_id,
                newer.source_account_ref == old.source_account_ref,
                newer.config_id == old.config_id,
                newer.trigger_type.in_(("schedule", "manual", "backfill")),
                newer.status == "succeeded",
                newer.queued_at > old.queued_at,
                newer.started_at >= newer.queued_at,
                newer.finished_at >= newer.started_at,
                newer.finished_at <= now,
                newer.window_start <= old.window_start,
                newer.window_end >= old.window_end,
                newer.work_items_total > 0,
                newer.work_items_succeeded == newer.work_items_total,
                newer.work_items_failed == 0,
                newer.records_seen == newer.records_written,
            )
            .order_by(newer.queued_at.desc(), newer.id)
            .limit(1)
            .correlate(old)
        )

    def cancel_covered_scheduled_run(
        self, run: IntegrationSyncRun, *, now: datetime, actor_ref: str
    ) -> bool:
        """Caller owns the run row lock and commits the transition atomically."""
        if (
            run.provider != "lingxing"
            or run.interface_key != "wfsCostValuationFlow"
            or run.trigger_type != "schedule"
            or run.status != "queued"
        ):
            return False
        covering = self._covering_wfs_run_query(now).scalar_subquery()
        replacement_id = self.session.scalar(
            select(covering)
            .select_from(IntegrationSyncRun)
            .where(
                IntegrationSyncRun.id == run.id,
                *self._unstarted_wfs_schedule_conditions(),
            )
        )
        if replacement_id is None:
            return False
        run.status = "canceled"
        run.finished_at = now
        run.error_code = "SYNC_SCHEDULE_SUPERSEDED"
        run.error_message = "已由更新的成功同步完整覆盖，无需重复执行"
        self.add_event(
            IntegrationSyncRunEvent(
                run_id=run.id,
                sequence_no=self.next_event_sequence(run.id),
                event_type="state_transition",
                from_status="queued",
                to_status="canceled",
                message_code="SYNC_SCHEDULE_SUPERSEDED",
                safe_details={"covering_run_id": str(replacement_id)},
                occurred_at=now,
                actor_ref=actor_ref,
            )
        )
        return True

    def cancel_covered_scheduled_runs(self, now: datetime, *, limit: int = 100) -> int:
        """Bounded sweep: skip locked rows and leave all uncertain work intact."""
        runs = self.session.scalars(
            select(IntegrationSyncRun)
            .where(
                *self._unstarted_wfs_schedule_conditions(),
                self._covering_wfs_run_query(now).exists(),
            )
            .order_by(IntegrationSyncRun.queued_at, IntegrationSyncRun.id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
            .limit(limit)
        ).all()
        return sum(
            self.cancel_covered_scheduled_run(run, now=now, actor_ref="scheduler") for run in runs
        )

    @staticmethod
    def _reserved_since(now: datetime) -> tuple[ColumnElement[bool], ...]:
        # A cooperative delivery yield releases only reservations preceding
        # that transition. Leave all other interface reservations untouched.
        released = aliased(IntegrationSyncRunEvent)
        return (
            ~select(released.id)
            .where(
                released.run_id == IntegrationSyncRunEvent.run_id,
                released.sequence_no > IntegrationSyncRunEvent.sequence_no,
                released.message_code == "ADS_DELIVERY_YIELD",
            )
            .correlate(IntegrationSyncRunEvent)
            .exists(),
            IntegrationSyncRunEvent.event_type == "dispatch_reserved",
            IntegrationSyncRunEvent.occurred_at
            > now - timedelta(seconds=DISPATCH_RESERVATION_SECONDS),
        )

    def dispatch_candidates(self, now: datetime) -> list[UUID]:
        """Oldest runnable heads across independent groups, bounded by free slots."""
        run = IntegrationSyncRun
        event = IntegrationSyncRunEvent
        # One snapshot across queued -> running. Count each run once even after
        # retries. Purchase sync commits success before its board refresh ends,
        # so the remaining worker lease still occupies the group and slot.
        occupied_ids = (
            select(run.id)
            .where(run.status == "running")
            .union(
                select(event.run_id)
                .join(run, run.id == event.run_id)
                .where(run.status == "queued", *self._reserved_since(now)),
                select(IntegrationSyncLock.run_id),
            )
        )
        occupied = self.session.execute(
            select(run.provider, run.interface_key).where(
                tuple_(run.provider, run.interface_key).in_(list(RECOVERABLE_RUNS)),
                run.id.in_(occupied_ids),
            )
        ).all()
        free = sync_dispatch_capacity() - len(occupied)
        if free <= 0:
            return []
        blocked = {dispatch_group(provider, key) for provider, key in occupied}
        split = split_sync_enabled()
        used = {SYNC_QUEUES[provider] for provider, _ in occupied} if split else set()
        # Bound the result by interface count, not by an arbitrary oldest-N
        # backlog: 100 queued SP runs must not hide an unrelated task.
        heads = (
            self._runnable_query(now)
            .add_columns(
                run.provider,
                run.interface_key,
                run.queued_at,
                func.row_number()
                .over(
                    partition_by=(run.provider, run.interface_key),
                    order_by=(run.queued_at, run.id),
                )
                .label("position"),
            )
            .subquery()
        )
        rows = self.session.execute(
            select(heads.c.id, heads.c.provider, heads.c.interface_key)
            .where(heads.c.position == 1)
            .order_by(heads.c.queued_at, heads.c.id)
        )
        chosen: list[UUID] = []
        for run_id, provider, key in rows:
            group = dispatch_group(provider, key)
            if split and SYNC_QUEUES[provider] in used:
                continue
            if group not in blocked:
                if split:
                    used.add(SYNC_QUEUES[provider])
                chosen.append(run_id)
                blocked.add(group)
                if len(chosen) == free:
                    break
        return chosen

    def claim_has_reservation(self, run_id: UUID) -> bool:
        """Fence a delayed message against slot reuse during lease expiry."""
        if self.session.get_bind().dialect.name == "postgresql":
            # The worker already owns the run row. Publishers use SKIP LOCKED
            # for that row, so they never wait in the opposite lock order.
            self.session.scalar(select(func.pg_advisory_xact_lock(20261208, 701)))
        return (
            self.session.scalar(
                select(IntegrationSyncRunEvent.id)
                .where(IntegrationSyncRunEvent.run_id == run_id, *self._reserved_since(utc_now()))
                .limit(1)
            )
            is not None
        )

    def _try_dispatch_lock(self) -> bool:
        if self.session.get_bind().dialect.name != "postgresql":
            return True
        return bool(self.session.scalar(select(func.pg_try_advisory_xact_lock(20261208, 701))))

    def reserve_scheduled_batch(self, now: datetime) -> list[IntegrationSyncRun]:
        """Commit the whole batch before the first worker can race the next slot."""
        if not self._try_dispatch_lock():
            return []
        return [
            run
            for run_id in self.dispatch_candidates(now)
            if (run := self._reserve_run(run_id, now)) is not None
        ]

    def reserve_dispatch(self, run_id: UUID, now: datetime) -> IntegrationSyncRun | None:
        """Manual and retry requests cannot overtake the oldest eligible run."""
        if integration_sync_execution_queue_enabled():
            if not self._try_dispatch_lock():
                return None
            candidates = self.dispatch_candidates(now)
            if run_id not in (candidates if split_sync_enabled() else candidates[:1]):
                return None
        return self._reserve_run(run_id, now)

    def _reserve_run(self, run_id: UUID, now: datetime) -> IntegrationSyncRun | None:
        run = self.get_run_for_update(run_id, skip_locked=True)
        if run is None or run.status != "queued":
            return None
        if (run.provider, run.interface_key) not in RECOVERABLE_RUNS:
            return None
        recent = self.session.scalar(
            select(IntegrationSyncRunEvent.id)
            .where(
                IntegrationSyncRunEvent.run_id == run_id,
                *self._reserved_since(now),
            )
            .limit(1)
        )
        if recent is not None:
            return None
        self.add_event(
            IntegrationSyncRunEvent(
                run_id=run_id,
                sequence_no=self.next_event_sequence(run_id),
                event_type="dispatch_reserved",
                from_status="queued",
                to_status="queued",
                message_code="SYNC_DISPATCH_RESERVED",
                occurred_at=now,
                actor_ref="dispatcher",
            )
        )
        return run

    def list_expired_locks_for_update(
        self,
        now: datetime,
        *,
        limit: int,
    ) -> list[IntegrationSyncLock]:
        return list(
            self.session.scalars(
                select(IntegrationSyncLock)
                .where(IntegrationSyncLock.expires_at <= now)
                .order_by(IntegrationSyncLock.expires_at, IntegrationSyncLock.id)
                .with_for_update(skip_locked=True)
                .limit(limit)
            ).all()
        )

    def list_stale_unleased_productlist_runs_for_update(
        self,
        started_before: datetime,
        *,
        limit: int,
    ) -> list[IntegrationSyncRun]:
        return list(
            self.session.scalars(
                select(IntegrationSyncRun)
                .where(
                    IntegrationSyncRun.status == "running",
                    IntegrationSyncRun.started_at.is_not(None),
                    IntegrationSyncRun.started_at <= started_before,
                    or_(
                        and_(
                            IntegrationSyncRun.provider == "lingxing",
                            IntegrationSyncRun.interface_key == "productList",
                        ),
                        and_(
                            tuple_(
                                IntegrationSyncRun.provider, IntegrationSyncRun.interface_key
                            ).in_(list(RECOVERABLE_RUNS)),
                            select(IntegrationSyncRunEvent.id)
                            .where(
                                IntegrationSyncRunEvent.run_id == IntegrationSyncRun.id,
                                IntegrationSyncRunEvent.event_type == "state_transition",
                                IntegrationSyncRunEvent.message_code == "SYNC_RUN_STARTED",
                                IntegrationSyncRunEvent.actor_ref == "worker",
                            )
                            .exists(),
                        ),
                    ),
                    ~select(IntegrationSyncLock.id)
                    .where(IntegrationSyncLock.run_id == IntegrationSyncRun.id)
                    .exists(),
                )
                .order_by(IntegrationSyncRun.started_at, IntegrationSyncRun.id)
                .with_for_update(skip_locked=True)
                .limit(limit)
            ).all()
        )

    def _page[ModelT](
        self, statement: Select[tuple[ModelT]], page: int, page_size: int
    ) -> tuple[list[ModelT], int]:
        count_statement = select(func.count()).select_from(statement.order_by(None).subquery())
        total = int(self.session.scalar(count_statement) or 0)
        values = self.session.scalars(
            statement.offset((page - 1) * page_size).limit(page_size)
        ).all()
        return list(values), total
