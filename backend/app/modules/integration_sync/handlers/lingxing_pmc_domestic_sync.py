"""Governed sync handlers for domestic warehouse Lingxing feeds (Gate 2, phase 1)."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from time import sleep
from typing import Protocol
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import AppEnvironment, get_settings
from app.db.model_registry import register_productlist_sync_models
from app.integrations.lingxing.client import LingxingRawEnvelope, LingxingReadonlyClient
from app.integrations.lingxing.pmc_domestic_contracts import (
    PmcDomesticContractError,
    build_pmc_domestic_page_body,
    pmc_domestic_provider_code,
    pmc_domestic_response_items,
    pmc_domestic_response_succeeded,
    validate_pmc_domestic_window,
)
from app.integrations.lingxing.security import canonical_json, redact_json
from app.integrations.lingxing.token_manager import get_shared_lingxing_token_manager
from app.modules.integration_sync.models import (
    ApiRawBlob,
    ApiRawRequestRef,
    DataLineage,
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
    IntegrationSyncRunWorkItem,
    RawRetentionPolicy,
    utc_now,
)
from app.modules.integration_sync.parsers.lingxing_domestic import (
    PARSER_KEYS,
    PARSER_VERSION,
    DomesticPageParse,
    DomesticParseError,
    parse_domestic_page,
)
from app.modules.integration_sync.pmc_domestic_catalog import (
    PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY,
    PmcDomesticSyncInterfaceSpec,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.pmc_domestic.inbound_auto_publish import publish_latest_inbound
from app.modules.pmc_domestic.inbound_models import DomesticWarehouseStatement
from app.modules.pmc_domestic.models import (
    LingxingDomesticBatchOds,
    LingxingDomesticInventoryEventOds,
    LingxingDomesticInventoryOds,
    LingxingDomesticWarehouseOds,
)

logger = logging.getLogger("app.integration_sync.pmc_domestic")

DomesticOdsRow = (
    DomesticWarehouseStatement
    | LingxingDomesticWarehouseOds
    | LingxingDomesticInventoryOds
    | LingxingDomesticBatchOds
    | LingxingDomesticInventoryEventOds
)

DEFAULT_MAX_PAGES = 1000

# Every task-center trigger may execute (Rocky 2026-11-04): manual, schedule, retry and
# backfill. Backfill carries its own window; the per-run window cap still applies.
EXECUTABLE_TRIGGERS = frozenset({"manual", "schedule", "retry", "backfill"})
# The two feeds the batch board publishes from are pulled one local warehouse at a time,
# batch details with zero stock, exactly as the owner-authorized one-time script does.
WAREHOUSE_SCOPED_INTERFACES = frozenset({"domesticBatchDetailList", "domesticWarehouseStatement"})
# Lingxing warehouse list ``type``: 1 = 本地仓. Only undeleted local warehouses are pulled.
LOCAL_WAREHOUSE_TYPE = "1"
# Source business calendar for statement windows (owner-confirmed Asia/Shanghai).
SOURCE_TIMEZONE = "Asia/Shanghai"
# Rolling statement window when a run carries none: the last 30 source days including
# today (end_date is exclusive), the same span as the published board.
DEFAULT_STATEMENT_WINDOW_DAYS = 30


def default_statement_window(today: date) -> tuple[date, date]:
    """``[today - 29, today + 1)`` in source business days."""

    return today - timedelta(days=DEFAULT_STATEMENT_WINDOW_DAYS - 1), today + timedelta(days=1)


ODS_MODELS: dict[str, tuple[type[DomesticOdsRow], str]] = {
    "domesticWarehouseStatement": (DomesticWarehouseStatement, "statement_id"),
    "domesticWarehouseList": (LingxingDomesticWarehouseOds, "source_warehouse_id"),
    "domesticInventoryDetails": (LingxingDomesticInventoryOds, "source_warehouse_id"),
    "domesticBatchDetailList": (LingxingDomesticBatchOds, "batch_no"),
    "domesticBatchStatementList": (LingxingDomesticInventoryEventOds, "statement_id"),
}


class PmcDomesticPageClient(Protocol):
    def fetch_inbound_page(
        self,
        *,
        api_path: str,
        body: dict[str, JsonValue],
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope: ...

    def fetch_pmc_domestic_page(
        self,
        *,
        api_path: str,
        offset: int,
        length: int,
        page_no: int,
        start_date: date | None,
        end_date: date | None,
        source_account_ref: str,
        run_id: str,
        work_item_id: str,
    ) -> LingxingRawEnvelope: ...


class PmcDomesticSyncError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class PmcDomesticSyncResult:
    run_id: UUID
    interface_key: str
    status: str
    records_written: int
    duplicates_skipped: int


@contextmanager
def pmc_domestic_client() -> Iterator[LingxingReadonlyClient]:
    settings = get_settings()
    if settings.app_env is not AppEnvironment.PRODUCTION:
        raise PmcDomesticSyncError("SYNC_DOMESTIC_SERVER_ENVIRONMENT_REQUIRED")
    token_manager = get_shared_lingxing_token_manager(settings)
    client = LingxingReadonlyClient(
        settings,
        token_provider=token_manager,
        success_evaluator=pmc_domestic_response_succeeded,
    )
    try:
        yield client
    finally:
        client.close()


def local_warehouse_ids(session: Session, source_account_ref: str) -> tuple[str, ...]:
    """Undeleted local warehouses from the account's latest successful warehouse list."""

    latest = session.scalars(
        select(IntegrationSyncRun.id)
        .where(
            IntegrationSyncRun.provider == "lingxing",
            IntegrationSyncRun.interface_key == "domesticWarehouseList",
            IntegrationSyncRun.source_account_ref == source_account_ref,
            IntegrationSyncRun.status == "succeeded",
        )
        .order_by(IntegrationSyncRun.finished_at.desc())
        .limit(1)
    ).first()
    if latest is None:
        return ()
    rows = session.scalars(
        select(LingxingDomesticWarehouseOds).where(
            LingxingDomesticWarehouseOds.run_id == latest,
            LingxingDomesticWarehouseOds.source_account_ref == source_account_ref,
        )
    )
    return tuple(
        sorted(
            {
                row.source_warehouse_id
                for row in rows
                if (row.warehouse_type or "").strip() == LOCAL_WAREHOUSE_TYPE
                and str((row.payload_json or {}).get("is_delete", 0)).strip() in {"0", ""}
            }
        )
    )


class LingxingPmcDomesticSyncHandler:
    spec: PmcDomesticSyncInterfaceSpec
    handler_key: str

    def __init__(
        self,
        session: Session,
        *,
        client: PmcDomesticPageClient | None = None,
        warehouse_id: str | None = None,
        heartbeat: Callable[[], None] | None = None,
        commit_guard: Callable[[], None] | None = None,
    ) -> None:
        register_productlist_sync_models()
        self.session = session
        self.repository = IntegrationSyncRepository(session)
        self._client = client
        # Explicit standalone runners retain their existing contract.
        self._heartbeat = heartbeat or (lambda: None)
        self._commit_guard = commit_guard or (lambda: None)
        if warehouse_id is not None and (
            not warehouse_id.strip()
            or warehouse_id != warehouse_id.strip()
            or len(warehouse_id) > 64
            or self.spec.interface_key
            not in {"domesticBatchDetailList", "domesticWarehouseStatement"}
        ):
            raise PmcDomesticSyncError("SYNC_DOMESTIC_WAREHOUSE_SCOPE_INVALID")
        # An explicit scope (one-time script) pins one warehouse; otherwise the warehouse
        # scoped feeds resolve every local warehouse at run time.
        self._warehouse_ids: tuple[str, ...] | None = (
            (warehouse_id,) if warehouse_id is not None else None
        )
        self._warehouse_id: str | None = warehouse_id
        self._current_work_id: UUID | None = None

    def execute(
        self, run: IntegrationSyncRun, interface: IntegrationInterface
    ) -> PmcDomesticSyncResult:
        try:
            config, policy, window = self._preflight(run, interface)
        except PmcDomesticSyncError as error:
            return self._fail_run(run, None, str(error))
        page_size = config.page_size or self.spec.default_page_size
        max_pages = config.max_pages or DEFAULT_MAX_PAGES
        if not 1 <= page_size <= self.spec.default_page_size:
            return self._fail_run(run, None, "SYNC_DOMESTIC_PAGE_SIZE_INVALID")
        warehouses = self._warehouse_ids
        if warehouses is None and self.spec.interface_key in WAREHOUSE_SCOPED_INTERFACES:
            warehouses = local_warehouse_ids(self.session, run.source_account_ref)
            if not warehouses:
                return self._fail_run(run, None, "SYNC_DOMESTIC_LOCAL_WAREHOUSES_MISSING")
        try:
            if run.status != "running":
                run.status = "running"
                run.started_at = utc_now()
            self._commit_guard()
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            recovered = self.repository.get_run_for_update(run.id)
            if recovered is None:
                raise PmcDomesticSyncError("SYNC_DOMESTIC_RUN_MISSING") from None
            return self._fail_run(recovered, None, "SYNC_DOMESTIC_ALREADY_RUNNING")
        if self._client is not None:
            result = self._execute_pages(
                run, self._client, policy, window, page_size, max_pages, warehouses
            )
        else:
            with pmc_domestic_client() as client:
                result = self._execute_pages(
                    run, client, policy, window, page_size, max_pages, warehouses
                )
        if (
            result.status == "succeeded"
            and self._warehouse_ids is None
            and self.spec.interface_key in WAREHOUSE_SCOPED_INTERFACES
        ):
            # Task-center runs publish the batch board once both feeds have a fresh
            # success; one-time script runs keep the explicit publication script.
            publish_latest_inbound(self.session, run.id, run.source_account_ref, SOURCE_TIMEZONE)
        if (
            result.status == "succeeded"
            and self._warehouse_ids is None
            and run.trigger_type != "backfill"
            and self.spec.interface_key
            in WAREHOUSE_SCOPED_INTERFACES | {"domesticBatchStatementList"}
        ):
            from app.modules.pmc_domestic.packing_release import after_sync

            after_sync(self.session, run.source_account_ref, run.id)
        return result

    def _preflight(
        self,
        run: IntegrationSyncRun,
        interface: IntegrationInterface,
    ) -> tuple[IntegrationSyncConfig, RawRetentionPolicy, tuple[date | None, date | None]]:
        spec = self.spec
        if (
            run.trigger_type not in EXECUTABLE_TRIGGERS
            or run.provider != "lingxing"
            or run.interface_key != spec.interface_key
            or interface.handler_key != spec.handler_key
            or not interface.outbound_enabled
            or run.config_id is None
        ):
            raise PmcDomesticSyncError("SYNC_DOMESTIC_EXECUTION_NOT_AUTHORIZED")
        config = self.repository.get_config(run.config_id, frozenset({run.source_account_ref}))
        policy = self.repository.get_retention_policy(spec.retention_policy_key)
        if config is None or policy is None or not config.is_enabled:
            raise PmcDomesticSyncError("SYNC_DOMESTIC_CONFIG_DISABLED")
        window: tuple[date | None, date | None] = (None, None)
        if spec.requires_date_window:
            if (run.window_start is None) != (run.window_end is None):
                raise PmcDomesticSyncError("SYNC_DOMESTIC_WINDOW_REQUIRED")
            if run.window_start is None:
                today = utc_now().astimezone(ZoneInfo(SOURCE_TIMEZONE)).date()
                start, end = default_statement_window(today)
                run.window_start = datetime.combine(start, time.min, tzinfo=UTC)
                run.window_end = datetime.combine(end, time.min, tzinfo=UTC)
            assert run.window_start is not None and run.window_end is not None
            window = (run.window_start.date(), run.window_end.date())
            try:
                validate_pmc_domestic_window(*window)
            except PmcDomesticContractError:
                raise PmcDomesticSyncError("SYNC_DOMESTIC_WINDOW_INVALID") from None
        return config, policy, window

    def _execute_pages(
        self,
        run: IntegrationSyncRun,
        client: PmcDomesticPageClient,
        policy: RawRetentionPolicy,
        window: tuple[date | None, date | None],
        page_size: int,
        max_pages: int,
        warehouses: tuple[str, ...] | None = None,
    ) -> PmcDomesticSyncResult:
        seen_keys: set[str] = set()
        written_total = 0
        duplicates = 0
        ordinal = 0
        run_id = run.id
        self._current_work_id = None
        try:
            for warehouse in warehouses or self._warehouse_ids or (None,):
                self._warehouse_id = warehouse
                outcome = self._collect_scope(
                    run, client, policy, window, page_size, max_pages, seen_keys, ordinal
                )
                if not isinstance(outcome, tuple):
                    return outcome
                written, dup, ordinal = outcome
                written_total += written
                duplicates += dup
            return self._succeed(run, written_total, duplicates)
        except PmcDomesticSyncError as error:
            self.session.rollback()
            return self._recover_and_fail(run_id, self._current_work_id, str(error))

    def _collect_scope(
        self,
        run: IntegrationSyncRun,
        client: PmcDomesticPageClient,
        policy: RawRetentionPolicy,
        window: tuple[date | None, date | None],
        page_size: int,
        max_pages: int,
        seen_keys: set[str],
        ordinal: int,
    ) -> PmcDomesticSyncResult | tuple[int, int, int]:
        """Page one scope (one warehouse, or the whole account) until its total is reached.

        Returns a failed result, or ``(written, duplicates, last work-item ordinal)``.
        """

        written_total = 0
        duplicates = 0
        expected_total: int | None = None
        offset = 0
        run_id = run.id
        for page_no in range(1, max_pages + 1):
            self._heartbeat()
            ordinal += 1
            self._commit_guard()
            work = self._start_work_item(run, ordinal, offset, page_size, window)
            self._current_work_id = work.id
            current_work_id = work.id
            try:
                if self._warehouse_id is not None:
                    # Governed scoped jobs share the provider single-request rate budget.
                    sleep(1.25)
                    extras: dict[str, JsonValue] = {"wids": self._warehouse_id}
                    if self.spec.interface_key == "domesticBatchDetailList":
                        extras["show_zero_stock"] = 1
                    body = build_pmc_domestic_page_body(
                        self.spec.endpoint_path,
                        offset=offset,
                        length=page_size,
                        start_date=window[0],
                        end_date=window[1],
                        extra=extras,
                    )
                    assert isinstance(body, dict)
                    envelope = client.fetch_inbound_page(
                        api_path=self.spec.endpoint_path,
                        body=body,
                        source_account_ref=run.source_account_ref,
                        run_id=str(run.id),
                        work_item_id=str(work.id),
                    )
                else:
                    envelope = client.fetch_pmc_domestic_page(
                        api_path=self.spec.endpoint_path,
                        offset=offset,
                        length=page_size,
                        page_no=page_no,
                        start_date=window[0],
                        end_date=window[1],
                        source_account_ref=run.source_account_ref,
                        run_id=str(run.id),
                        work_item_id=str(work.id),
                    )
            except Exception:
                return self._fail_run(run, work, "SYNC_DOMESTIC_TRANSPORT_FAILED")
            if envelope.response_json is not None:
                self._commit_guard()
                self._persist_raw_response(run, work, policy, envelope)
            else:
                work.attempt_count = envelope.attempt_no
            if not envelope.is_success or envelope.response_json is None:
                return self._fail_run(
                    run, work, envelope.error_code or "SYNC_DOMESTIC_RESPONSE_FAILED"
                )
            try:
                parsed = parse_domestic_page(self.spec.endpoint_path, envelope.response_json)
            except DomesticParseError as error:
                return self._fail_run(run, work, error.code)
            if self.spec.returns_total and parsed.provider_total is not None:
                if expected_total is None:
                    expected_total = parsed.provider_total
                elif parsed.provider_total != expected_total:
                    return self._fail_run(run, work, "SYNC_DOMESTIC_TOTAL_CHANGED")
            if self._warehouse_id is not None and parsed.provider_total is None:
                return self._fail_run(run, work, "SYNC_DOMESTIC_TOTAL_REQUIRED")
            projected = offset + parsed.response_count
            if (
                self._warehouse_id is not None
                and expected_total is not None
                and parsed.response_count < page_size
                and projected < expected_total
            ):
                return self._fail_run(run, work, "SYNC_DOMESTIC_INCOMPLETE_PAGE")
            if expected_total is not None and projected > expected_total:
                return self._fail_run(run, work, "SYNC_DOMESTIC_TOTAL_MISMATCH")
            try:
                self._commit_guard()
                written, dup = self._publish_page(run, work, envelope.pulled_at, parsed, seen_keys)
            except PmcDomesticSyncError as error:
                self.session.rollback()
                return self._recover_and_fail(run_id, current_work_id, str(error))
            except Exception:
                self.session.rollback()
                return self._recover_and_fail(
                    run_id, current_work_id, "SYNC_DOMESTIC_PUBLISH_FAILED"
                )
            written_total += written
            duplicates += dup
            offset = projected
            if (
                parsed.response_count == 0
                and expected_total is not None
                and offset < expected_total
            ):
                return self._fail_run(run, work, "SYNC_DOMESTIC_INCOMPLETE_PAGE")
            if parsed.response_count == 0:
                return written_total, duplicates, ordinal
            if expected_total is not None and offset >= expected_total:
                return written_total, duplicates, ordinal
            if expected_total is None and parsed.response_count < page_size:
                return written_total, duplicates, ordinal
        return self._fail_run(run, None, "SYNC_DOMESTIC_MAX_PAGES_REACHED")

    def _start_work_item(
        self,
        run: IntegrationSyncRun,
        page_no: int,
        offset: int,
        length: int,
        window: tuple[date | None, date | None],
    ) -> IntegrationSyncRunWorkItem:
        params: dict[str, object] = {"offset": offset, "length": length}
        if self._warehouse_id is not None:
            params["wids"] = self._warehouse_id
        if self.spec.interface_key == "domesticBatchDetailList":
            params["show_zero_stock"] = 1
        if window[0] is not None and window[1] is not None:
            params["start_date"] = window[0].isoformat()
            params["end_date"] = window[1].isoformat()
        work = IntegrationSyncRunWorkItem(
            id=uuid4(),
            run_id=run.id,
            ordinal=page_no,
            request_kind="offset_page",
            # 每个仓库各自从 offset 0 翻页；scope_key 带上仓库号，同一次运行里第二个仓库的
            # 第一页才不会和第一个仓库的第一页撞唯一键 uq_gov_sync_work_offset（2026-12-14 生产）。
            scope_key=self._warehouse_id or "",
            status="running",
            attempt_count=0,
            offset_value=offset,
            length_value=length,
            request_safe_params=params,
            started_at=utc_now(),
        )
        self.repository.add_work_items([work])
        run.work_items_total += 1
        self._commit_guard()
        self.session.commit()
        return work

    def _persist_raw_response(
        self,
        run: IntegrationSyncRun,
        work: IntegrationSyncRunWorkItem,
        policy: RawRetentionPolicy,
        envelope: LingxingRawEnvelope,
    ) -> None:
        payload = redact_json(envelope.response_json)
        response_hash = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
        encoded = canonical_json(payload).encode("utf-8")
        blob = self.repository.find_blob_by_hash(response_hash)
        if blob is None:
            blob = self.repository.add_raw_blob(
                ApiRawBlob(
                    id=uuid4(),
                    response_hash=response_hash,
                    payload_json=payload,
                    payload_bytes=len(encoded),
                    content_type="application/json",
                    storage_mode="database",
                    retention_policy_id=policy.id,
                    received_at=envelope.pulled_at,
                )
            )
        items = pmc_domestic_response_items(self.spec.endpoint_path, payload)
        response_count = len(items) if items is not None else None
        self.repository.add_raw_request_ref(
            ApiRawRequestRef(
                id=uuid4(),
                run_id=run.id,
                work_item_id=work.id,
                raw_blob_id=blob.id,
                request_kind="offset_page",
                attempt_no=envelope.attempt_no,
                request_safe_params=work.request_safe_params,
                http_status=envelope.response_code,
                provider_code=pmc_domestic_provider_code(payload),
                is_success=envelope.is_success,
                response_count=response_count,
                requested_at=work.started_at or envelope.pulled_at,
                received_at=envelope.pulled_at,
            )
        )
        work.attempt_count = envelope.attempt_no
        work.response_count = response_count
        run.records_seen += response_count or 0
        self._commit_guard()
        self.session.commit()

    def _publish_page(
        self,
        run: IntegrationSyncRun,
        work: IntegrationSyncRunWorkItem,
        observed_at: datetime,
        parsed: DomesticPageParse,
        seen_keys: set[str],
    ) -> tuple[int, int]:
        # Reject a provider ignoring wids before any structured rows can be committed.
        if self._warehouse_id is not None and any(
            header.columns.get("source_warehouse_id") != self._warehouse_id
            for header in parsed.headers
        ):
            raise PmcDomesticSyncError("SYNC_DOMESTIC_WAREHOUSE_MISMATCH")
        raw_ref = self.repository.get_raw_request_ref_for_work_item(work.id)
        if raw_ref is None:
            raise PmcDomesticSyncError("SYNC_DOMESTIC_RAW_REF_MISSING")
        model, key_field = ODS_MODELS[self.spec.interface_key]
        # gov_parse_jobs is reserved for DWD by its existing database contract.
        # ODS keeps parse/version evidence on lineage and counts on run/work-item;
        # do not mislabel ODS as DWD or widen a shared table for this module.
        rows: list[object] = []
        lineage: list[DataLineage] = []
        written = 0
        duplicates = 0
        for ordinal, header in enumerate(parsed.headers):
            if header.business_key in seen_keys:
                if self.spec.interface_key in {
                    "domesticWarehouseStatement",
                    "domesticBatchDetailList",
                }:
                    raise PmcDomesticSyncError("SYNC_DOMESTIC_DUPLICATE_IDENTITY")
                duplicates += 1
                continue
            seen_keys.add(header.business_key)
            row = model(
                id=uuid4(),
                run_id=run.id,
                raw_request_ref_id=raw_ref.id,
                source_account_ref=run.source_account_ref,
                source_item_ordinal=ordinal,
                observed_at=observed_at,
                **header.columns,
            )
            rows.append(row)
            written += 1
            lineage.append(
                DataLineage(
                    id=uuid4(),
                    run_id=run.id,
                    parse_job_id=None,
                    raw_request_ref_id=raw_ref.id,
                    raw_blob_id=raw_ref.raw_blob_id,
                    source_path=header.source_path,
                    target_table=model.__tablename__,
                    target_record_id=str(row.id),
                    target_field=key_field,
                    transform_key=PARSER_KEYS[self.spec.endpoint_path],
                    transform_version=PARSER_VERSION,
                )
            )
        self.repository.add_ods_records(rows)
        self.repository.add_lineage(lineage)
        work.status = "succeeded"
        work.finished_at = utc_now()
        run.work_items_succeeded += 1
        run.records_written += written
        self._commit_guard()
        self.session.commit()
        return written, duplicates

    def _succeed(
        self, run: IntegrationSyncRun, written: int, duplicates: int
    ) -> PmcDomesticSyncResult:
        run.status = "succeeded"
        run.finished_at = utc_now()
        self._commit_guard()
        self.session.commit()
        logger.info(
            "pmc_domestic_sync_succeeded interface=%s run_id=%s written=%s duplicates=%s",
            self.spec.interface_key,
            run.id,
            written,
            duplicates,
        )
        return PmcDomesticSyncResult(
            run_id=run.id,
            interface_key=self.spec.interface_key,
            status=run.status,
            records_written=written,
            duplicates_skipped=duplicates,
        )

    def _recover_and_fail(
        self, run_id: UUID, work_item_id: UUID | None, error_code: str
    ) -> PmcDomesticSyncResult:
        run = self.repository.get_run_for_update(run_id)
        if run is None:
            raise PmcDomesticSyncError("SYNC_DOMESTIC_RUN_MISSING")
        work = (
            self.repository.get_work_item_for_update(run_id, work_item_id)
            if work_item_id is not None
            else None
        )
        return self._fail_run(run, work, error_code)

    def _fail_run(
        self,
        run: IntegrationSyncRun,
        work: IntegrationSyncRunWorkItem | None,
        error_code: str,
    ) -> PmcDomesticSyncResult:
        now = utc_now()
        if work is not None and work.status == "running":
            work.status = "failed"
            work.error_code = error_code
            work.finished_at = now
            run.work_items_failed += 1
        run.status = "failed"
        run.error_code = error_code
        run.finished_at = now
        self._commit_guard()
        self.session.commit()
        return PmcDomesticSyncResult(
            run_id=run.id,
            interface_key=self.spec.interface_key,
            status=run.status,
            records_written=0,
            duplicates_skipped=0,
        )


class LingxingDomesticWarehouseListSyncHandler(LingxingPmcDomesticSyncHandler):
    spec = PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY["domesticWarehouseList"]
    handler_key = spec.handler_key


class LingxingDomesticInventoryDetailsSyncHandler(LingxingPmcDomesticSyncHandler):
    spec = PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY["domesticInventoryDetails"]
    handler_key = spec.handler_key


class LingxingDomesticBatchDetailListSyncHandler(LingxingPmcDomesticSyncHandler):
    spec = PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY["domesticBatchDetailList"]
    handler_key = spec.handler_key


class LingxingDomesticBatchStatementListSyncHandler(LingxingPmcDomesticSyncHandler):
    spec = PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY["domesticBatchStatementList"]
    handler_key = spec.handler_key


class LingxingDomesticWarehouseStatementSyncHandler(LingxingPmcDomesticSyncHandler):
    spec = PMC_DOMESTIC_SPECS_BY_INTERFACE_KEY["domesticWarehouseStatement"]
    handler_key = spec.handler_key


PMC_DOMESTIC_HANDLERS: dict[str, type[LingxingPmcDomesticSyncHandler]] = {
    handler.spec.interface_key: handler
    for handler in (
        LingxingDomesticWarehouseStatementSyncHandler,
        LingxingDomesticWarehouseListSyncHandler,
        LingxingDomesticInventoryDetailsSyncHandler,
        LingxingDomesticBatchDetailListSyncHandler,
        LingxingDomesticBatchStatementListSyncHandler,
    )
}
