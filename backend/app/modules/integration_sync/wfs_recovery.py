"""Account-scoped WFS retry planning and provenance-preserving RAW reuse."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from app.integrations.lingxing.security import canonical_json, redact_json
from app.integrations.lingxing.wfs_settlement_v2_client import WFS_V2_ENDPOINT, v2_page_total
from app.modules.integration_sync.models import (
    ApiRawBlob,
    ApiRawRequestRef,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    IntegrationSyncRunWorkItem,
    utc_now,
)
from app.modules.integration_sync.repository import IntegrationSyncRepository
from app.modules.integration_sync.wfs_catalog import WFS_SETTLEMENT_V2_SPEC
from app.modules.warehouse_wfs.models import WfsSettlementCollection
from app.modules.warehouse_wfs.settlement_repository import WfsSettlementRepository
from app.modules.warehouse_wfs.store_discovery import WfsSettlementStore

PLAN_EVENT = "wfs_v2_store_plan"
STORE_COMPLETE_EVENT = "wfs_store_completed"
AUTO_EXHAUSTED_EVENT = "wfs_auto_retry_exhausted"
AUTO_REASON = "wfs_auto_resume"
MAX_AUTO_RETRIES = 2
REUSE_AGE = timedelta(hours=24)
RETRY_CODES = (
    "SYNC_WFS_STORE_PARTIAL",
    "SYNC_WFS_ALL_STORES_FAILED",
    "SYNC_WFS_DETECTION_FAILED",
    "SYNC_EXECUTION_TIMEOUT",
    "SYNC_LOCK_LEASE_EXPIRED",
    "SYNC_EXECUTION_FAILED",
)
FRESH_CODES = (
    "SYNC_WFS_V2_RESUME_ANCHOR_CHANGED",
    "SYNC_WFS_V2_RAW_REUSE_INVALID",
    "SYNC_WFS_V2_TOTAL_CHANGED",
    "SYNC_WFS_V2_SPLIT_TOTAL_CHANGED",
    "SYNC_WFS_V2_DUPLICATE_ID",
)


def wfs_retry_chain(session: Session, run: IntegrationSyncRun) -> list[IntegrationSyncRun]:
    parents: list[IntegrationSyncRun] = []
    visited = {run.id}
    parent_id = run.retry_of_run_id
    while parent_id is not None:
        if parent_id in visited or len(parents) >= 32:
            raise ValueError("SYNC_WFS_V2_RETRY_CHAIN_INVALID")
        parent = session.get(IntegrationSyncRun, parent_id)
        if (
            parent is None
            or parent.status not in {"failed", "canceled"}
            or parent.provider != run.provider
            or parent.interface_key != run.interface_key
            or parent.interface_id != run.interface_id
            or parent.source_account_ref != run.source_account_ref
            or parent.window_start != run.window_start
            or parent.window_end != run.window_end
        ):
            raise ValueError("SYNC_WFS_V2_RETRY_SCOPE_INVALID")
        parents.append(parent)
        visited.add(parent.id)
        parent_id = parent.retry_of_run_id
    return parents


def select_resume_stores(
    session: Session,
    run: IntegrationSyncRun,
    stores: tuple[WfsSettlementStore, ...],
) -> tuple[tuple[WfsSettlementStore, ...], int]:
    parents = wfs_retry_chain(session, run)
    allowed = {store.store_id for store in stores}
    planned = allowed
    if parents:
        plan = session.scalar(
            select(IntegrationSyncRunEvent).where(
                IntegrationSyncRunEvent.run_id == parents[-1].id,
                IntegrationSyncRunEvent.event_type == PLAN_EVENT,
            )
        )
        if plan is not None:
            ids = (plan.safe_details or {}).get("stores")
            if (
                not isinstance(ids, list)
                or not ids
                or any(not isinstance(value, str) for value in ids)
            ):
                raise ValueError("SYNC_WFS_V2_PLAN_INVALID")
            planned = set(ids)
            if not planned <= allowed:
                raise ValueError("SYNC_WFS_V2_PLAN_STORE_MISSING")
    pending = set(planned)
    decided: set[str] = set()
    skipped_isolated = 0
    repo = WfsSettlementRepository(session)
    for parent in parents:
        marked = (
            session.scalar(
                select(IntegrationSyncRunEvent.id)
                .where(
                    IntegrationSyncRunEvent.run_id == parent.id,
                    IntegrationSyncRunEvent.event_type == PLAN_EVENT,
                )
                .limit(1)
            )
            is not None
        )
        completed = {
            str((event.safe_details or {}).get("collection_id"))
            for event in session.scalars(
                select(IntegrationSyncRunEvent).where(
                    IntegrationSyncRunEvent.run_id == parent.id,
                    IntegrationSyncRunEvent.event_type == STORE_COMPLETE_EVENT,
                )
            )
        }
        failures = {
            str((event.safe_details or {}).get("store_id"))
            for event in session.scalars(
                select(IntegrationSyncRunEvent).where(
                    IntegrationSyncRunEvent.run_id == parent.id,
                    IntegrationSyncRunEvent.event_type.in_(
                        ["wfs_store_failed", "wfs_detection_failed"]
                    ),
                )
            )
        }
        for collection in session.scalars(
            select(WfsSettlementCollection).where(
                WfsSettlementCollection.run_id == parent.id,
                WfsSettlementCollection.source_account_ref == run.source_account_ref,
            )
        ):
            if collection.store_id not in pending or collection.store_id in decided:
                continue
            # The newest attempted collection controls; never hide its failure
            # by falling back to an older verified snapshot.
            decided.add(collection.store_id)
            if (
                collection.store_id in failures
                or (marked and str(collection.id) not in completed)
                or collection.wfs_scope_status != "verified_wfs"
                or collection.expected_total is None
                or collection.captured_count != collection.expected_total
                or collection.verified_count != collection.accepted_count
            ):
                continue
            if collection.collection_status == "verified":
                pending.discard(collection.store_id)
            elif run.reason == AUTO_REASON and collection.collection_status == "partial":
                try:
                    repo.isolated_skus(collection)
                except ValueError:
                    continue
                pending.discard(collection.store_id)
                skipped_isolated += 1

    repository = IntegrationSyncRepository(session)
    repository.add_event(
        IntegrationSyncRunEvent(
            run_id=run.id,
            sequence_no=repository.next_event_sequence(run.id),
            event_type=PLAN_EVENT,
            message_code="WFS_V2_STORE_PLAN",
            safe_details={
                "stores": sorted(planned),
                "pending_stores": sorted(pending),
                "skipped_count": len(planned - pending),
                "skipped_isolated": skipped_isolated,
            },
            occurred_at=utc_now(),
            actor_ref="worker",
        )
    )
    session.commit()
    return tuple(store for store in stores if store.store_id in pending), skipped_isolated


def _page_data(payload: JsonValue) -> tuple[int, list[JsonValue]] | None:
    if not isinstance(payload, dict) or str(payload.get("code")) != "0":
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    total, rows = v2_page_total(payload), data.get("dataList")
    if total is None or not isinstance(rows, list):
        return None
    if any(not isinstance(row, dict) for row in rows):
        return None
    return total, rows


def _hash(payload: JsonValue) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class WfsResumePage:
    ref_id: UUID
    source_run_id: UUID
    total: int
    row_count: int
    data_hash: str

    def matches(self, payload: JsonValue) -> bool:
        data = _page_data(redact_json(payload))
        return (
            data is not None
            and data[0] == self.total
            and len(data[1]) == self.row_count
            and _hash(data[1]) == self.data_hash
        )


def load_resume_pages(
    session: Session,
    parents: list[IntegrationSyncRun],
    scope: str,
    size: int,
) -> dict[int, WfsResumePage]:
    """Use one recent ancestor's contiguous prefix, never splice snapshots."""
    cutoff = utc_now() - REUSE_AGE
    store, start, end, *_ = scope.split(":")
    W, R, B = IntegrationSyncRunWorkItem, ApiRawRequestRef, ApiRawBlob
    for parent in parents:
        if parent.finished_at is None or parent.finished_at < cutoff:
            return {}
        invalidated = session.scalar(
            select(IntegrationSyncRunEvent.id)
            .where(
                IntegrationSyncRunEvent.run_id == parent.id,
                IntegrationSyncRunEvent.message_code.in_(FRESH_CODES),
                IntegrationSyncRunEvent.safe_details["store_id"].astext == store,
            )
            .limit(1)
        )
        if invalidated is not None:
            return {}
        records = session.execute(
            select(W.offset_value, W.response_count, R, B)
            .join(R, R.work_item_id == W.id)
            .join(B, B.id == R.raw_blob_id)
            .where(
                W.run_id == parent.id,
                R.run_id == parent.id,
                W.scope_key == scope,
                W.length_value == size,
                W.status == "succeeded",
                R.is_success.is_(True),
                R.http_status == 200,
                R.provider_code == "0",
                R.received_at >= cutoff,
                B.storage_mode == "database",
            )
            .order_by(W.offset_value)
        )
        pages: dict[int, WfsResumePage] = {}
        total = None
        for offset, count, ref, blob in records:
            params = ref.request_safe_params
            if (
                offset != len(pages) * size
                or params.get("scope_key") != scope
                or params.get("endpoint") != WFS_V2_ENDPOINT
                or params.get("store_id") != store
                or params.get("offset") != offset
                or params.get("length") != size
                or params.get("start_date") != start
                or params.get("end_date") != end
            ):
                return {}
            payload = blob.payload_json
            if _hash(payload) != blob.response_hash:
                return {}
            data = _page_data(payload)
            if data is None:
                return {}
            current, rows = data
            if total is None:
                total = current
            if (
                current != total
                or offset > total
                or count != ref.response_count
                or count != len(rows)
                or len(rows) != min(size, total - offset)
            ):
                return {}
            pages[offset] = WfsResumePage(ref.id, parent.id, current, len(rows), _hash(rows))
        if pages:
            return pages
    return {}


def persist_reused_page(
    session: Session,
    run: IntegrationSyncRun,
    work: IntegrationSyncRunWorkItem,
    page: WfsResumePage,
) -> tuple[ApiRawRequestRef, JsonValue]:
    source = session.get(ApiRawRequestRef, page.ref_id)
    if source is None or source.run_id != page.source_run_id or not source.is_success:
        raise ValueError("SYNC_WFS_V2_RAW_REUSE_INVALID")
    blob = session.get(ApiRawBlob, source.raw_blob_id)
    if (
        blob is None
        or blob.storage_mode != "database"
        or _hash(blob.payload_json) != blob.response_hash
        or not page.matches(blob.payload_json)
    ):
        raise ValueError("SYNC_WFS_V2_RAW_REUSE_INVALID")
    provenance = {
        "reused_raw": True,
        "reused_from_run_id": str(source.run_id),
        "reused_from_raw_ref_id": str(source.id),
    }
    work.request_safe_params = {**work.request_safe_params, **provenance}
    ref = ApiRawRequestRef(
        run_id=run.id,
        work_item_id=work.id,
        raw_blob_id=blob.id,
        request_kind=source.request_kind,
        attempt_no=source.attempt_no,
        request_safe_params={**source.request_safe_params, **provenance},
        http_status=source.http_status,
        provider_code=source.provider_code,
        is_success=True,
        response_count=source.response_count,
        requested_at=source.requested_at,
        received_at=source.received_at,
    )
    session.add(ref)
    session.commit()
    return ref, blob.payload_json


def enqueue_wfs_retries(session: Session, now: datetime, *, limit: int = 20) -> None:
    """Only new, marked V2 failures; never sweep historic failed jobs."""
    child = aliased(IntegrationSyncRun)
    candidates = session.scalars(
        select(IntegrationSyncRun)
        .where(
            IntegrationSyncRun.provider == "lingxing",
            IntegrationSyncRun.interface_key == WFS_SETTLEMENT_V2_SPEC.interface_key,
            IntegrationSyncRun.status == "failed",
            ~IntegrationSyncRun.idempotency_key.startswith("offsite-v1:"),
            IntegrationSyncRun.error_code.in_(RETRY_CODES),
            IntegrationSyncRun.finished_at >= now - REUSE_AGE,
            IntegrationSyncRun.finished_at <= now,
            select(IntegrationSyncRunEvent.id)
            .where(
                IntegrationSyncRunEvent.run_id == IntegrationSyncRun.id,
                IntegrationSyncRunEvent.event_type == PLAN_EVENT,
            )
            .exists(),
            ~select(child.id).where(child.retry_of_run_id == IntegrationSyncRun.id).exists(),
            ~select(IntegrationSyncRunEvent.id)
            .where(
                IntegrationSyncRunEvent.run_id == IntegrationSyncRun.id,
                IntegrationSyncRunEvent.event_type == AUTO_EXHAUSTED_EVENT,
            )
            .exists(),
        )
        .order_by(IntegrationSyncRun.finished_at.desc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    if not candidates:
        return
    repo = IntegrationSyncRepository(session)
    changed = False
    for parent in candidates:
        chain = wfs_retry_chain(session, parent)
        if sum(row.reason == AUTO_REASON for row in [parent, *chain]) >= MAX_AUTO_RETRIES:
            repo.add_event(
                IntegrationSyncRunEvent(
                    run_id=parent.id,
                    sequence_no=repo.next_event_sequence(parent.id),
                    event_type=AUTO_EXHAUSTED_EVENT,
                    message_code="WFS_V2_AUTO_RETRY_EXHAUSTED",
                    occurred_at=now,
                    actor_ref="scheduler",
                )
            )
            changed = True
            continue
        if parent.config_id is None:
            continue
        config = repo.get_config(parent.config_id, frozenset({parent.source_account_ref}))
        interface = repo.get_interface(parent.interface_id)
        if (
            config is None
            or not config.is_enabled
            or interface is None
            or not interface.outbound_enabled
            or interface.handler_key != WFS_SETTLEMENT_V2_SPEC.handler_key
            or (
                any(row.trigger_type == "schedule" for row in [parent, *chain])
                and not config.schedule_enabled
            )
        ):
            continue
        retry = IntegrationSyncRun(
            config_id=parent.config_id,
            interface_id=parent.interface_id,
            provider=parent.provider,
            interface_key=parent.interface_key,
            source_account_ref=parent.source_account_ref,
            trigger_type="retry",
            status="queued",
            parent_run_id=parent.id,
            retry_of_run_id=parent.id,
            idempotency_key=f"wfs-auto-resume:{parent.id}",
            reason=AUTO_REASON,
            requested_by=parent.requested_by,
            window_start=parent.window_start,
            window_end=parent.window_end,
            queued_at=now,
        )
        repo.add_run(retry)
        repo.add_event(
            IntegrationSyncRunEvent(
                run_id=retry.id,
                sequence_no=1,
                event_type="state_transition",
                to_status="queued",
                message_code="WFS_V2_AUTO_RETRY_QUEUED",
                safe_details={"source_run_id": str(parent.id)},
                occurred_at=now,
                actor_ref="scheduler",
            )
        )
        changed = True
    if changed:
        session.commit()
