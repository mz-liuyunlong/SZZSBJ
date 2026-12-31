"""Governed V2 collector. No facts are published before store/window proof."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import select

from app.integrations.lingxing.token_manager import get_shared_lingxing_token_manager
from app.integrations.lingxing.wfs_settlement_v2_client import (
    WFS_V2_ENDPOINT,
    WfsV2PageClient,
    v2_page_total,
)
from app.modules.data_pages.models import WalmartListingDimension
from app.modules.integration_sync.handlers.lingxing_wfs_settlement_sync import (
    LingxingWfsSettlementSyncHandler,
    WfsSettlementPageClient,
    WfsSettlementSyncError,
    WfsSettlementSyncResult,
    _require_wfs_runtime,
)
from app.modules.integration_sync.models import (
    ApiRawRequestRef,
    DataLineage,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
    RawRetentionPolicy,
    utc_now,
)
from app.modules.integration_sync.wfs_catalog import WFS_SETTLEMENT_V2_SPEC
from app.modules.integration_sync.wfs_recovery import (
    load_resume_pages,
    persist_reused_page,
    select_resume_stores,
    wfs_retry_chain,
)
from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow
from app.modules.warehouse_wfs.models import WalmartWfsFeeActualFact, WfsSettlementCollection
from app.modules.warehouse_wfs.settlement_repository import (
    V2_ORDER_REVIEW_CODE,
    V2_ORDER_REVIEW_EVENT,
    WfsSettlementRepository,
)
from app.modules.warehouse_wfs.settlement_v2 import (
    WfsV2OrderReview,
    normalize_v2_collection,
)
from app.modules.warehouse_wfs.store_discovery import WfsSettlementStore

PRIOR_LOOKBACK_DAYS = 60
ORDER_BATCH_SIZE = 10
MAX_PRIOR_ORDER_LOOKUPS = 5000
MAX_STORE_ROWS = 250000


class LingxingWfsSettlementV2SyncHandler(LingxingWfsSettlementSyncHandler):
    spec = WFS_SETTLEMENT_V2_SPEC
    handler_key = WFS_SETTLEMENT_V2_SPEC.handler_key

    def execute(self, run: IntegrationSyncRun, interface: Any) -> WfsSettlementSyncResult:
        from .. import offsite_backfill as offsite

        if not run.idempotency_key.startswith(offsite.PREFIX):
            return super().execute(run, interface)
        config, policy = self._preflight(run, interface)
        saved = offsite.recheck(self.session, run, run.requested_by or "")
        assert run.window_start is not None and run.window_end is not None
        try:
            with self._client_context() as client:
                self._collect_store(
                    run,
                    client,
                    policy,
                    store_id=saved["offsite_store"],
                    start_date=run.window_start.date(),
                    end_date=run.window_end.date(),
                    page_size=config.page_size or 20,
                    max_pages=config.max_pages or 500,
                    collection=None,
                )
        except Exception as exc:
            self.session.rollback()
            self._terminalize_store_work_items(
                run, saved["offsite_store"], self._safe_error_code(exc)
            )
            self.session.commit()
            raise
        return WfsSettlementSyncResult(run.id, "completed", 1, 1, 0, run.records_seen, 0)

    def _select_stores(
        self, run: IntegrationSyncRun, stores: tuple[WfsSettlementStore, ...]
    ) -> tuple[WfsSettlementStore, ...]:
        selected, self._resume_isolated_count = select_resume_stores(self.session, run, stores)
        return selected

    @contextmanager
    def _client_context(self) -> Iterator[WfsSettlementPageClient]:
        if self._client is not None:
            yield self._client
            return
        _require_wfs_runtime(self.settings)
        client = WfsV2PageClient(
            self.settings,
            token_provider=get_shared_lingxing_token_manager(self.settings),
            heartbeat=self.heartbeat,
        )
        try:
            yield client
        finally:
            client.close()

    def _collect_store(
        self,
        run: IntegrationSyncRun,
        client: WfsSettlementPageClient,
        policy: RawRetentionPolicy,
        *,
        store_id: str,
        start_date: date,
        end_date: date,
        page_size: int,
        max_pages: int,
        collection: WfsSettlementCollection | None,
    ) -> None:
        if not 1 <= page_size <= 20 or not 1 <= max_pages <= 500:
            raise WfsSettlementSyncError("SYNC_WFS_V2_INVALID_PAGINATION")
        if not 0 <= (end_date - start_date).days < 366:
            raise WfsSettlementSyncError("SYNC_WFS_V2_INVALID_WINDOW")

        refs: dict[str, tuple[ApiRawRequestRef, int]] = {}
        ancestors = wfs_retry_chain(self.session, run) if collection is not None else []

        def collect(
            start: date,
            end: date,
            orders: tuple[str, ...] = (),
            size: int = page_size,
        ) -> list[dict[str, Any]]:
            # The scope includes the query variant and size so discarded
            # oversized pages and split-window probes have unique work items.
            query_hash = hashlib.sha256(
                json.dumps(orders, ensure_ascii=False).encode()
            ).hexdigest()[:24]
            scope = f"{store_id}:{start}:{end}:v2:{size}:{query_hash}"
            output: list[dict[str, Any]] = []
            total = None
            cache = (
                load_resume_pages(self.session, ancestors, scope, size)
                if not orders and ancestors
                else {}
            )
            last_cached = max(cache, default=-1)

            for page in range(1, max_pages + 1):
                offset = (page - 1) * size
                work = self._start_work_item(run, scope, store_id, page, offset, size, start, end)
                work.request_safe_params = {
                    **work.request_safe_params,
                    "endpoint": WFS_V2_ENDPOINT,
                    "order_lookup_count": len(orders),
                    "order_lookup_hash": query_hash,
                }
                self.session.commit()
                self.heartbeat()
                cached = cache.get(offset)
                if cached is not None and offset not in {0, last_cached}:
                    self._failure_stage = "raw_reuse"
                    raw, payload = persist_reused_page(self.session, run, work, cached)
                else:
                    self._failure_stage = "provider_request"
                    envelope = cast(WfsV2PageClient, client).fetch_wfs_settlement_page(
                        store_id=store_id,
                        offset=offset,
                        length=size,
                        page_no=page,
                        start_date=start,
                        end_date=end,
                        source_account_ref=run.source_account_ref,
                        run_id=str(run.id),
                        work_item_id=str(work.id),
                        order_numbers=orders,
                    )
                    self._failure_stage = "raw_persist"
                    raw = self._persist_raw(run, work, policy, envelope, store_id)
                    if not envelope.is_success:
                        if envelope.error_code == "RESPONSE_TOO_LARGE" and page == 1 and size > 1:
                            self._fail_work(run, work, "SYNC_WFS_V2_RESPONSE_TOO_LARGE")
                            return collect(start, end, orders, max(1, size // 2))
                        self._fail_work(
                            run, work, envelope.error_code or "SYNC_WFS_V2_RESPONSE_FAILED"
                        )
                        raise WfsSettlementSyncError("SYNC_WFS_V2_RESPONSE_FAILED")
                    payload = envelope.response_json
                    if cached is not None and not cached.matches(payload):
                        if offset == 0:
                            cache.clear()
                        else:
                            raise WfsSettlementSyncError("SYNC_WFS_V2_RESUME_ANCHOR_CHANGED")

                self._failure_stage = "page_validation"
                if not isinstance(payload, dict) or str(payload.get("code")) != "0":
                    raise WfsSettlementSyncError("SYNC_WFS_V2_INVALID_PAYLOAD")
                data = payload.get("data")
                if not isinstance(data, dict):
                    raise WfsSettlementSyncError("SYNC_WFS_V2_INVALID_PAYLOAD")
                batch = data.get("dataList")
                count = v2_page_total(payload)
                if (
                    not isinstance(batch, list)
                    or not all(isinstance(row, dict) for row in batch)
                    or count is None
                    or len(batch) > size
                    or (payload.get("total") is not None and payload["total"] != count)
                ):
                    raise WfsSettlementSyncError("SYNC_WFS_V2_INVALID_PAGE")
                if total is None:
                    total = count
                if count != total:
                    raise WfsSettlementSyncError("SYNC_WFS_V2_TOTAL_CHANGED")

                if page == 1 and count > max_pages * size:
                    work.status = "succeeded"
                    work.finished_at = utc_now()
                    work.response_count = len(batch)
                    run.work_items_succeeded += 1
                    self.session.commit()
                    if start == end:
                        raise WfsSettlementSyncError("SYNC_WFS_V2_DAY_PAGE_LIMIT")
                    midpoint = start + timedelta(days=(end - start).days // 2)
                    children = collect(start, midpoint, orders, size) + collect(
                        midpoint + timedelta(days=1), end, orders, size
                    )
                    if len(children) != count:
                        raise WfsSettlementSyncError("SYNC_WFS_V2_SPLIT_TOTAL_CHANGED")
                    return children

                if offset + len(batch) > count or (
                    offset + len(batch) < count and len(batch) != size
                ):
                    raise WfsSettlementSyncError("SYNC_WFS_V2_INCOMPLETE_PAGE")

                for index, item in enumerate(batch):
                    row = cast(dict[str, Any], item)
                    uid = row.get("uniqueId")
                    if not isinstance(uid, (str, int)) or isinstance(uid, bool):
                        raise WfsSettlementSyncError("SYNC_WFS_V2_MISSING_ID")
                    identity = str(uid).strip()
                    if not identity or identity in refs:
                        raise WfsSettlementSyncError("SYNC_WFS_V2_DUPLICATE_ID")
                    if orders and str(row.get("platformOrderNo")) not in orders:
                        raise WfsSettlementSyncError("SYNC_WFS_V2_LOOKUP_SCOPE_MISMATCH")
                    refs[identity] = (raw, index)
                    output.append(row)
                    if len(refs) > MAX_STORE_ROWS:
                        raise WfsSettlementSyncError("SYNC_WFS_V2_STORE_ROW_LIMIT")
                work.status = "succeeded"
                work.finished_at = utc_now()
                work.response_count = len(batch)
                run.work_items_succeeded += 1
                run.records_seen += len(batch)
                self.session.commit()
                self.heartbeat()
                if len(output) == count:
                    return output

            raise WfsSettlementSyncError("SYNC_WFS_V2_MAX_PAGES")

        rows = collect(start_date, end_date)
        if collection is None:
            from ..offsite_backfill import publish

            publish(self.session, run, rows, self.repository)
            return
        self._failure_stage = "normalization"
        collection.expected_total = len(rows)
        collection.captured_count = len(rows)
        self.session.commit()
        result = normalize_v2_collection(
            rows,
            expected_total=len(rows),
            expected_store_id=store_id,
            window_start=start_date,
            window_end=end_date,
        )
        prior_start = start_date - timedelta(days=PRIOR_LOOKBACK_DAYS)
        missing_orders = sorted({key[1] for key in result.missing_sales_keys})
        # Bound automatic historical lookups without discarding other orders.
        # Remaining missing sales are explicitly isolated and can be retried.
        missing_orders = missing_orders[:MAX_PRIOR_ORDER_LOOKUPS]
        if missing_orders:
            prior_rows = []
            for offset in range(0, len(missing_orders), ORDER_BATCH_SIZE):
                prior_rows.extend(
                    collect(
                        prior_start,
                        start_date - timedelta(days=1),
                        tuple(missing_orders[offset : offset + ORDER_BATCH_SIZE]),
                    )
                )
            result = normalize_v2_collection(
                rows,
                expected_total=len(rows),
                expected_store_id=store_id,
                window_start=start_date,
                window_end=end_date,
                prior_rows=prior_rows,
                prior_window_start=prior_start,
            )

        self._failure_stage = "listing_resolution"
        reviews = list(result.order_reviews)
        # Pre-resolve identity for all orders in bounded batches. A missing or
        # ambiguous Listing is an order review, not a store-wide DB failure.
        listing_counts: dict[str, int] = {}
        mskus = sorted({order.msku for order in result.orders})
        for offset in range(0, len(mskus), 500):
            for msku, _item_id in self.session.execute(
                select(WalmartListingDimension.msku, WalmartListingDimension.item_id).where(
                    WalmartListingDimension.source_account_ref == run.source_account_ref,
                    WalmartListingDimension.store_id == store_id,
                    WalmartListingDimension.msku.in_(mskus[offset : offset + 500]),
                )
            ).all():
                listing_counts[msku] = listing_counts.get(msku, 0) + 1
            self.heartbeat()

        self._failure_stage = "fact_publication"
        repository = WfsSettlementRepository(self.session)
        facts = []
        for order in result.orders:
            if listing_counts.get(order.msku, 0) != 1:
                reviews.append(
                    WfsV2OrderReview(
                        store_id=store_id,
                        platform_order_no=order.platform_order_no,
                        msku=order.msku,
                        reason="listing_identity_unresolved",
                        fee_source_ids=order.fee_source_ids,
                        settlement_date=order.settlement_date,
                    )
                )
                continue
            # Snapshot identity keeps previously verified overlapping windows
            # readable, without moving their facts into the newest collection.
            source_hash = hashlib.sha256(
                json.dumps(
                    [str(collection.id), order.store_id, order.platform_order_no, order.msku],
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            row = SettlementFeeRow(
                source_account_ref=run.source_account_ref,
                store_id=store_id,
                msku=order.msku,
                platform_order_no=order.platform_order_no,
                sales_num=order.sales_units,
                platform_logistics_amount=Decimal("0"),
                wfs_shipment_fee_amount=order.actual_fee,
                settlement_date=order.settlement_date.isoformat(),
                source_line_ref=f"v2:{source_hash}",
                fee_scope_status=collection.wfs_scope_status,
            )
            facts.append((order, row))

        # Batch listing resolution and insert by RAW reference; keep all writes
        # in the same transaction as finalizing the store's collection.
        by_raw: dict[object, list[SettlementFeeRow]] = {}
        for order, row in facts:
            raw, _ = refs[order.fee_source_ids[0]]
            by_raw.setdefault(raw.id, []).append(row)
        for raw_id, batch in by_raw.items():
            for offset in range(0, len(batch), 500):
                repository.upsert_rows(
                    tuple(batch[offset : offset + 500]),
                    raw_request_ref_id=cast(Any, raw_id),
                    collection_id=collection.id,
                    source_type="lingxing_profit_order_v2",
                )

        fact_ids = dict(
            self.session.execute(
                select(WalmartWfsFeeActualFact.source_line_ref, WalmartWfsFeeActualFact.id).where(
                    WalmartWfsFeeActualFact.collection_id == collection.id
                )
            ).all()
        )
        for order, row in facts:
            for uid, field, provider_field in [
                (order.sale_source_id, "sales_num", "commonSalesVolume"),
                *[
                    (uid, "actual_fee_amount", "walmartWfsDeliveryFee")
                    for uid in order.fee_source_ids
                ],
            ]:
                raw, index = refs[uid]
                self.session.add(
                    DataLineage(
                        run_id=run.id,
                        raw_request_ref_id=raw.id,
                        raw_blob_id=raw.raw_blob_id,
                        source_path=f"data.dataList[{index}].profitItems.{provider_field}",
                        target_table="fact_walmart_wfs_fee_actual",
                        target_record_id=str(fact_ids[row.source_line_ref]),
                        target_field=field,
                        transform_key="wfs_profit_order_v2",
                        transform_version="v2",
                    )
                )

        # Keep a durable order-level exception plus an immutable snapshot
        # isolation manifest. Retry uses a fresh provider collection, and the
        # detection reader never depends on mutable exception status.
        repository.reconcile_v2_order_reviews(
            collection,
            reviews=reviews,
            accepted_orders=[order for order, _ in facts],
        )

        if reviews:
            self.repository.add_event(
                IntegrationSyncRunEvent(
                    run_id=run.id,
                    sequence_no=self.repository.next_event_sequence(run.id),
                    event_type=V2_ORDER_REVIEW_EVENT,
                    message_code=V2_ORDER_REVIEW_CODE,
                    safe_details={
                        "collection_id": str(collection.id),
                        "store_id": store_id,
                        "review_count": len(reviews),
                        "isolated_mskus": sorted({review.msku for review in reviews}),
                    },
                    occurred_at=utc_now(),
                    actor_ref="worker",
                )
            )

        # Count one normalized fact or one isolated fee-order per raw
        # population; remaining source rows are not facts.
        repository.finalize_collection(
            collection,
            expected_total=len(rows),
            captured_count=len(rows),
            accepted_count=len(facts),
            business_excluded_count=len(rows) - len(facts) - len(reviews),
            invalid_count=len(reviews),
            missing_store_count=0,
            duplicate_count=0,
            missing_identity_count=0,
            latest_settlement_date=max((order.settlement_date for order, _ in facts), default=None),
            allow_v2_order_reviews=bool(reviews),
        )
        run.records_written += len(facts)
        self.session.commit()
        self.heartbeat()
