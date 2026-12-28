"""Persistence for normalized WFS settlement evidence."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.data_pages.models import WalmartListingDimension
from app.modules.integration_sync.models import (
    IntegrationSyncAnomaly,
    IntegrationSyncAnomalyAudit,
    IntegrationSyncRunEvent,
)
from app.modules.warehouse_wfs.fee_detection import SettlementFeeRow
from app.modules.warehouse_wfs.lingxing_order_price import settlement_prices
from app.modules.warehouse_wfs.models import (
    WalmartWfsFeeActualFact,
    WfsSettlementCollection,
)
from app.modules.warehouse_wfs.settlement_v2 import WfsV2Order, WfsV2OrderReview

V2_ORDER_REVIEW_CODE = "SYNC_WFS_V2_ORDER_REVIEW_REQUIRED"
V2_ORDER_REVIEW_EVENT = "wfs_v2_order_isolation"


class WfsSettlementPersistenceError(ValueError):
    """Safe persistence error."""


def rate_batch_candidate(c: WfsSettlementCollection) -> bool:
    """Precheck only. Both callers must use list_rows for the isolation proof."""
    return (
        c.finished_at is not None
        and c.wfs_scope_status == "verified_wfs"
        and (
            c.collection_status == "verified"
            or (c.collection_status == "partial" and c.error_code == V2_ORDER_REVIEW_CODE)
        )
    )


class WfsSettlementRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def reconcile_v2_order_reviews(
        self,
        collection: WfsSettlementCollection,
        *,
        reviews: list[WfsV2OrderReview],
        accepted_orders: list[WfsV2Order],
    ) -> None:
        """Refresh reviews and resolve only with positive, same-order fee proof.

        A missing order, a shifted window or a failed fetch is not recovery.
        Historical isolation manifests remain immutable. The caller owns the
        transaction containing the new facts and the completed collection.
        """
        now = datetime.now(UTC)
        existing = self.session.scalars(
            select(IntegrationSyncAnomaly)
            .where(
                IntegrationSyncAnomaly.source_account_ref == collection.source_account_ref,
                IntegrationSyncAnomaly.interface_key == "wfsProfitOrder",
                IntegrationSyncAnomaly.error_code == V2_ORDER_REVIEW_CODE,
                IntegrationSyncAnomaly.store_id == collection.store_id,
                IntegrationSyncAnomaly.business_date >= collection.window_start,
                IntegrationSyncAnomaly.business_date <= collection.window_end,
            )
            .with_for_update()
        ).all()
        by_key = {(entry.business_date, entry.subject_key): entry for entry in existing}
        reviewed = set()
        for review in reviews:
            subject = hashlib.sha256(
                json.dumps(
                    [review.store_id, review.platform_order_no, review.msku],
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            key = (review.settlement_date, subject)
            reviewed.add(key)
            details = {
                "reason": review.reason,
                "fee_source_ids": list(review.fee_source_ids),
                "collection_id": str(collection.id),
            }
            entry = by_key.get(key)
            if entry is None:
                self.session.add(
                    IntegrationSyncAnomaly(
                        id=uuid4(),
                        run_id=collection.run_id,
                        source_account_ref=collection.source_account_ref,
                        interface_key="wfsProfitOrder",
                        business_date=review.settlement_date,
                        error_code=V2_ORDER_REVIEW_CODE,
                        subject_key=subject,
                        store_id=review.store_id,
                        msku=review.msku,
                        platform_order_no=review.platform_order_no,
                        details=details,
                        status="pending",
                        first_seen_at=now,
                        last_seen_at=now,
                        occurrence_count=1,
                    )
                )
                continue
            entry.run_id = collection.run_id
            entry.details = details
            entry.last_seen_at = now
            entry.occurrence_count += 1
            if entry.status in {"resolved", "dismissed"}:
                previous = entry.status
                entry.status = "pending"
                entry.resolved_at = None
                entry.updated_by = "worker"
                self.session.add(
                    IntegrationSyncAnomalyAudit(
                        anomaly_id=entry.id,
                        actor_ref="worker",
                        from_status=previous,
                        to_status="pending",
                        note=f"WFS V2 review recurred; collection={collection.id}",
                    )
                )

        accepted = {(order.platform_order_no, order.msku): order for order in accepted_orders}
        for entry in existing:
            if (entry.business_date, entry.subject_key) in reviewed or entry.status in {
                "resolved",
                "dismissed",
            }:
                continue
            order = accepted.get((entry.platform_order_no, entry.msku))
            old_ids = (entry.details or {}).get("fee_source_ids")
            if (
                order is None
                or not isinstance(old_ids, list)
                or not old_ids
                or any(not isinstance(uid, str) or not uid for uid in old_ids)
                or not set(old_ids).issubset(order.fee_source_ids)
            ):
                continue
            previous = entry.status
            entry.status = "resolved"
            entry.resolved_at = now
            entry.last_seen_at = now
            entry.updated_by = "worker"
            entry.run_id = collection.run_id
            entry.details = {
                **entry.details,
                "resolution_collection_id": str(collection.id),
                "resolution_sale_source_id": order.sale_source_id,
                "resolution_fee_source_ids": list(order.fee_source_ids),
            }
            self.session.add(
                IntegrationSyncAnomalyAudit(
                    anomaly_id=entry.id,
                    actor_ref="worker",
                    from_status=previous,
                    to_status="resolved",
                    note=f"WFS V2 order and fee proof matched; collection={collection.id}",
                )
            )

    def upsert_rows(
        self,
        rows: tuple[SettlementFeeRow, ...],
        *,
        raw_request_ref_id: UUID,
        collection_id: UUID,
        observed_at: datetime | None = None,
        source_type: str = "lingxing_profit_order",
    ) -> int:
        """Upsert one canonical source line; RAW retains every response version."""

        if source_type not in {"lingxing_profit_order", "lingxing_profit_order_v2"}:
            raise WfsSettlementPersistenceError("WFS_SETTLEMENT_SOURCE_INVALID")
        if not rows:
            return 0
        source_identities = {(row.source_account_ref, row.source_line_ref) for row in rows}
        if len(source_identities) != len(rows):
            raise WfsSettlementPersistenceError("WFS_SETTLEMENT_DUPLICATE_SOURCE_IDENTITY")
        now = observed_at or datetime.now(UTC)
        identity_keys = {(row.source_account_ref, row.store_id, row.msku) for row in rows}
        listing_rows = self.session.execute(
            select(
                WalmartListingDimension.source_account_ref,
                WalmartListingDimension.store_id,
                WalmartListingDimension.msku,
                WalmartListingDimension.item_id,
            ).where(
                tuple_(
                    WalmartListingDimension.source_account_ref,
                    WalmartListingDimension.store_id,
                    WalmartListingDimension.msku,
                ).in_(identity_keys)
            )
        ).all()
        item_ids_by_key: dict[tuple[str, str, str], list[str]] = {}
        for account_ref, store_id, msku, item_id in listing_rows:
            item_ids_by_key.setdefault((account_ref, store_id, msku), []).append(item_id)

        values: list[dict[str, object]] = []
        for row in rows:
            item_ids = item_ids_by_key.get(
                (row.source_account_ref, row.store_id, row.msku),
                [],
            )
            if len(item_ids) != 1:
                raise WfsSettlementPersistenceError("WFS_SETTLEMENT_IDENTITY_UNRESOLVED")

            values.append(
                {
                    "id": uuid4(),
                    "source_account_ref": row.source_account_ref,
                    "business_date_la": date.fromisoformat(row.settlement_date),
                    "store_id": row.store_id,
                    "item_id": item_ids[0],
                    "msku": row.msku,
                    "source_line_ref": row.source_line_ref,
                    "platform_order_no": row.platform_order_no,
                    "sales_num": row.sales_num,
                    "platform_logistics_amount": row.platform_logistics_amount,
                    "settlement_date": date.fromisoformat(row.settlement_date),
                    "actual_fee_amount": abs(row.wfs_shipment_fee_amount),
                    "currency_code": "USD",
                    "source_type": source_type,
                    "source_observed_at": now,
                    "source_raw_request_ref_id": raw_request_ref_id,
                    "collection_id": collection_id,
                    "created_at": now,
                    "updated_at": now,
                }
            )

        statement = insert(WalmartWfsFeeActualFact).values(values)
        statement = statement.on_conflict_do_update(
            index_elements=["source_account_ref", "source_line_ref"],
            set_={
                "business_date_la": statement.excluded.business_date_la,
                "item_id": statement.excluded.item_id,
                "platform_order_no": statement.excluded.platform_order_no,
                "sales_num": statement.excluded.sales_num,
                "platform_logistics_amount": statement.excluded.platform_logistics_amount,
                "settlement_date": statement.excluded.settlement_date,
                "actual_fee_amount": statement.excluded.actual_fee_amount,
                "source_observed_at": statement.excluded.source_observed_at,
                "source_raw_request_ref_id": statement.excluded.source_raw_request_ref_id,
                "collection_id": statement.excluded.collection_id,
                "updated_at": statement.excluded.updated_at,
            },
            where=and_(
                WalmartWfsFeeActualFact.store_id == statement.excluded.store_id,
                WalmartWfsFeeActualFact.item_id == statement.excluded.item_id,
                WalmartWfsFeeActualFact.msku == statement.excluded.msku,
            ),
        ).returning(WalmartWfsFeeActualFact.id)
        persisted_ids = self.session.execute(statement).scalars().all()
        if len(persisted_ids) != len(rows):
            raise WfsSettlementPersistenceError("WFS_SETTLEMENT_SOURCE_IDENTITY_CONFLICT")
        return len(persisted_ids)

    def list_rows(
        self,
        *,
        source_account_ref: str,
        store_id: str,
        start_date: date,
        end_date: date,
        collection_id: UUID | None = None,
    ) -> tuple[SettlementFeeRow, ...]:
        collection = (
            self.get_detection_collection(
                source_account_ref=source_account_ref,
                store_id=store_id,
                start_date=start_date,
                end_date=end_date,
            )
            if collection_id is None
            else self.session.get(WfsSettlementCollection, collection_id)
        )
        if (
            collection is None
            or (
                collection.collection_status != "verified"
                and not (
                    collection.collection_status == "partial"
                    and collection.error_code == V2_ORDER_REVIEW_CODE
                )
            )
            or collection.source_account_ref != source_account_ref
            or collection.store_id != store_id
            or collection.window_start != start_date
            or collection.window_end != end_date
        ):
            raise WfsSettlementPersistenceError("WFS_COLLECTION_NOT_VERIFIED")
        isolated_skus = self.isolated_skus(collection)
        facts = self.session.scalars(
            select(WalmartWfsFeeActualFact).where(
                WalmartWfsFeeActualFact.collection_id == collection.id,
                WalmartWfsFeeActualFact.source_account_ref == source_account_ref,
                WalmartWfsFeeActualFact.store_id == store_id,
                WalmartWfsFeeActualFact.settlement_date >= start_date,
                WalmartWfsFeeActualFact.settlement_date <= end_date,
            )
        ).all()
        if len(facts) != collection.verified_count:
            raise WfsSettlementPersistenceError("WFS_COLLECTION_FACT_COUNT_MISMATCH")
        if isolated_skus:
            facts = [f for f in facts if f.msku.strip() not in isolated_skus]
            if any(
                f.currency_code != "USD" or f.source_type != "lingxing_profit_order_v2"
                for f in facts
            ):
                raise WfsSettlementPersistenceError("WFS_COLLECTION_NOT_VERIFIED")
        prices = settlement_prices(
            self.session,
            facts=facts,
            collection_id=collection.id,
            source_account_ref=source_account_ref,
            store_id=store_id,
        )
        rows = []
        for fact in facts:
            if (
                fact.platform_order_no is None
                or fact.sales_num is None
                or fact.platform_logistics_amount is None
                or fact.settlement_date is None
            ):
                raise WfsSettlementPersistenceError("WFS_SETTLEMENT_EVIDENCE_INCOMPLETE")
            rows.append(
                SettlementFeeRow(
                    source_account_ref=fact.source_account_ref,
                    store_id=fact.store_id,
                    msku=fact.msku,
                    platform_order_no=fact.platform_order_no,
                    sales_num=Decimal(fact.sales_num),
                    platform_logistics_amount=Decimal(fact.platform_logistics_amount),
                    wfs_shipment_fee_amount=Decimal(fact.actual_fee_amount),
                    settlement_date=fact.settlement_date.isoformat(),
                    source_line_ref=fact.source_line_ref,
                    fee_scope_status=collection.wfs_scope_status,
                    retail_unit_price_usd=prices.get(fact.id),
                )
            )
        return tuple(rows)

    def isolated_skus(self, collection: WfsSettlementCollection) -> frozenset[str]:
        if collection.collection_status == "verified":
            return frozenset()
        if (
            collection.collection_status != "partial"
            or collection.error_code != V2_ORDER_REVIEW_CODE
            or collection.expected_total != collection.captured_count
            or collection.verified_count != collection.accepted_count
            or collection.invalid_count <= 0
            or collection.missing_store_count
            or collection.duplicate_count
            or collection.missing_identity_count
            or collection.accepted_count
            + collection.business_excluded_count
            + collection.invalid_count
            != collection.captured_count
        ):
            raise WfsSettlementPersistenceError("WFS_COLLECTION_NOT_VERIFIED")
        # Immutable run event, not mutable operator status: a later retry or
        # dismissal must never make a historical partial snapshot detectable.
        events = self.session.scalars(
            select(IntegrationSyncRunEvent).where(
                IntegrationSyncRunEvent.run_id == collection.run_id,
                IntegrationSyncRunEvent.event_type == V2_ORDER_REVIEW_EVENT,
                IntegrationSyncRunEvent.safe_details["collection_id"].astext == str(collection.id),
            )
        ).all()
        if len(events) != 1:
            raise WfsSettlementPersistenceError("WFS_COLLECTION_ISOLATION_PROOF_MISSING")
        details = events[0].safe_details or {}
        if not isinstance(details, dict):
            raise WfsSettlementPersistenceError("WFS_COLLECTION_ISOLATION_PROOF_INVALID")
        skus = details.get("isolated_mskus")
        if (
            details.get("store_id") != collection.store_id
            or type(details.get("review_count")) is not int
            or details.get("review_count") != collection.invalid_count
            or not isinstance(skus, list)
            or not skus
            or any(not isinstance(sku, str) or not sku.strip() for sku in skus)
            or len({sku.strip() for sku in skus}) != len(skus)
            or len(skus) > collection.invalid_count
        ):
            raise WfsSettlementPersistenceError("WFS_COLLECTION_ISOLATION_PROOF_INVALID")
        return frozenset(sku.strip() for sku in skus)

    def get_detection_collection(
        self,
        *,
        source_account_ref: str,
        store_id: str,
        start_date: date,
        end_date: date,
    ) -> WfsSettlementCollection | None:
        # Do not fall back to an older fully verified snapshot when the newest
        # complete fetch identifies an unresolved order for the same window.
        return cast(
            WfsSettlementCollection | None,
            self.session.scalar(
                select(WfsSettlementCollection)
                .where(
                    WfsSettlementCollection.source_account_ref == source_account_ref,
                    WfsSettlementCollection.store_id == store_id,
                    WfsSettlementCollection.window_start == start_date,
                    WfsSettlementCollection.window_end == end_date,
                    or_(
                        WfsSettlementCollection.collection_status == "verified",
                        and_(
                            WfsSettlementCollection.collection_status == "partial",
                            WfsSettlementCollection.error_code == V2_ORDER_REVIEW_CODE,
                        ),
                    ),
                )
                .order_by(
                    WfsSettlementCollection.finished_at.desc(),
                    WfsSettlementCollection.created_at.desc(),
                    WfsSettlementCollection.id.desc(),
                )
                .limit(1)
            ),
        )

    def create_collection(
        self,
        *,
        run_id: UUID,
        source_account_ref: str,
        store_id: str,
        start_date: date,
        end_date: date,
        wfs_scope_status: str = "unverified",
    ) -> WfsSettlementCollection:
        if wfs_scope_status not in {"verified_wfs", "unverified"}:
            raise WfsSettlementPersistenceError("WFS_SETTLEMENT_SCOPE_INVALID")
        collection = WfsSettlementCollection(
            id=uuid4(),
            run_id=run_id,
            source_account_ref=source_account_ref,
            store_id=store_id,
            window_start=start_date,
            window_end=end_date,
            collection_status="running",
            wfs_scope_status=wfs_scope_status,
            expected_total=None,
            captured_count=0,
            accepted_count=0,
            business_excluded_count=0,
            invalid_count=0,
            missing_store_count=0,
            duplicate_count=0,
            missing_identity_count=0,
            verified_count=0,
            started_at=datetime.now(UTC),
            created_at=datetime.now(UTC),
        )
        self.session.add(collection)
        self.session.flush()
        return collection

    def finalize_collection(
        self,
        collection: WfsSettlementCollection,
        *,
        expected_total: int,
        captured_count: int,
        accepted_count: int,
        business_excluded_count: int,
        invalid_count: int,
        missing_store_count: int,
        duplicate_count: int,
        missing_identity_count: int,
        latest_settlement_date: date | None,
        allow_v2_order_reviews: bool = False,
    ) -> None:
        classified = (
            accepted_count
            + business_excluded_count
            + invalid_count
            + missing_store_count
            + duplicate_count
            + missing_identity_count
        )
        persisted = self.session.scalar(
            select(func.count())
            .select_from(WalmartWfsFeeActualFact)
            .where(WalmartWfsFeeActualFact.collection_id == collection.id)
        )
        collection.expected_total = expected_total
        collection.captured_count = captured_count
        collection.accepted_count = accepted_count
        collection.business_excluded_count = business_excluded_count
        collection.invalid_count = invalid_count
        collection.missing_store_count = missing_store_count
        collection.duplicate_count = duplicate_count
        collection.missing_identity_count = missing_identity_count
        collection.verified_count = int(persisted or 0)
        collection.latest_settlement_date = latest_settlement_date
        collection.finished_at = datetime.now(UTC)
        if (
            captured_count == expected_total
            and classified == captured_count
            and invalid_count == 0
            and missing_store_count == 0
            and duplicate_count == 0
            and missing_identity_count == 0
            and collection.verified_count == accepted_count
        ):
            collection.collection_status = "verified"
            collection.error_code = None
            return
        if (
            allow_v2_order_reviews
            and captured_count == expected_total
            and classified == captured_count
            and invalid_count > 0
            and missing_store_count == 0
            and duplicate_count == 0
            and missing_identity_count == 0
            and collection.verified_count == accepted_count
        ):
            collection.collection_status = "partial"
            collection.error_code = V2_ORDER_REVIEW_CODE
            self.isolated_skus(collection)
            return
        collection.collection_status = "partial"
        collection.error_code = "SYNC_WFS_COLLECTION_INCOMPLETE"
        raise WfsSettlementPersistenceError("WFS_COLLECTION_INCOMPLETE")

    def fail_collection(self, collection: WfsSettlementCollection, code: str) -> None:
        collection.collection_status = "partial" if collection.captured_count else "failed"
        collection.error_code = code
        collection.finished_at = datetime.now(UTC)

    def get_verified_collection(
        self,
        *,
        source_account_ref: str,
        store_id: str,
        start_date: date,
        end_date: date,
    ) -> WfsSettlementCollection | None:
        return cast(
            WfsSettlementCollection | None,
            self.session.scalar(
                select(WfsSettlementCollection)
                .where(
                    WfsSettlementCollection.source_account_ref == source_account_ref,
                    WfsSettlementCollection.store_id == store_id,
                    WfsSettlementCollection.window_start == start_date,
                    WfsSettlementCollection.window_end == end_date,
                    WfsSettlementCollection.collection_status == "verified",
                )
                .order_by(WfsSettlementCollection.finished_at.desc())
                .limit(1)
            ),
        )

    def has_completed_collection(
        self,
        *,
        source_account_ref: str,
        store_id: str,
        start_date: date,
        end_date: date,
    ) -> bool:
        """Require an exact store/window proof, independent of sibling stores."""

        return (
            self.get_verified_collection(
                source_account_ref=source_account_ref,
                store_id=store_id,
                start_date=start_date,
                end_date=end_date,
            )
            is not None
        )
