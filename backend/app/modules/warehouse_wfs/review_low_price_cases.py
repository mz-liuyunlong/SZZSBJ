"""Read-only review of existing cases against a selected stored V2 collection run."""

from __future__ import annotations

import argparse
import json
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_session_factory
from app.modules.warehouse_wfs.anomaly_detection import detect_wfs_anomalies
from app.modules.warehouse_wfs.fee_detection import resolve_wfs_fees
from app.modules.warehouse_wfs.models import (
    WfsFeeAnomalyCase,
    WfsFeeDetectionEvidence,
    WfsSettlementCollection,
)
from app.modules.warehouse_wfs.settlement_repository import (
    V2_ORDER_REVIEW_CODE,
    WfsSettlementRepository,
)
from app.modules.warehouse_wfs.standard_fee_reader import read_product_management_wfs_fees


def review_run(session: Session, run_id: UUID) -> dict[str, object]:
    """Report normal/overcharged/insufficient cases, without changing any case."""
    settings = get_settings()
    repository = WfsSettlementRepository(session)
    collections = session.scalars(
        select(WfsSettlementCollection).where(WfsSettlementCollection.run_id == run_id)
    ).all()
    stores: list[dict[str, object]] = []
    for collection in collections:
        store: dict[str, object] = {
            "store_id": collection.store_id,
            "collection_id": str(collection.id),
            "window_start": str(collection.window_start),
            "window_end": str(collection.window_end),
            "collection_status": collection.collection_status,
        }
        stores.append(store)
        if collection.collection_status != "verified" and not (
            collection.collection_status == "partial"
            and collection.error_code == V2_ORDER_REVIEW_CODE
        ):
            store["result"] = "COLLECTION_NOT_VERIFIED"
            continue
        try:
            rows = repository.list_rows(
                source_account_ref=collection.source_account_ref,
                store_id=collection.store_id,
                start_date=collection.window_start,
                end_date=collection.window_end,
                collection_id=collection.id,
            )
        except ValueError:
            store["result"] = "COLLECTION_FACTS_UNAVAILABLE"
            continue
        resolved = {
            item.msku: item
            for item in resolve_wfs_fees(
                list(rows), min_sample_units=settings.wfs_detect_min_sample_units
            )
        }
        cases = session.scalars(
            select(WfsFeeAnomalyCase).where(
                WfsFeeAnomalyCase.source_account_ref == collection.source_account_ref,
                WfsFeeAnomalyCase.store_id == collection.store_id,
                WfsFeeAnomalyCase.is_deleted.is_(False),
            )
        ).all()
        identities = frozenset(
            (case.source_account_ref, case.store_id, case.item_id, case.msku)
            for case in cases
        )
        standards = read_product_management_wfs_fees(session, identities=identities)
        prior_same_window = set(
            session.execute(
                select(WfsFeeDetectionEvidence.item_id, WfsFeeDetectionEvidence.msku)
                .join(
                    WfsSettlementCollection,
                    WfsFeeDetectionEvidence.collection_id == WfsSettlementCollection.id,
                )
                .where(
                    WfsFeeDetectionEvidence.source_account_ref == collection.source_account_ref,
                    WfsFeeDetectionEvidence.store_id == collection.store_id,
                    WfsSettlementCollection.window_start == collection.window_start,
                    WfsSettlementCollection.window_end == collection.window_end,
                    WfsFeeDetectionEvidence.unit_fee_diff > 0,
                    WfsFeeDetectionEvidence.is_backtest.is_(False),
                )
            ).all()
        )
        report: list[dict[str, object]] = []
        store["facts"] = len(rows)
        store["facts_with_price"] = sum(row.retail_unit_price_usd is not None for row in rows)
        store["cases"] = report
        for case in cases:
            identity = (case.source_account_ref, case.store_id, case.item_id, case.msku)
            actual = resolved.get(case.msku)
            standard = standards.get(identity)
            entry: dict[str, object] = {
                "case_id": str(case.id),
                "item_id": case.item_id,
                "msku": case.msku,
                "case_status": case.status,
                "original_unit_diff": str(case.unit_fee_diff),
                "same_window_positive_evidence": (case.item_id, case.msku) in prior_same_window,
            }
            report.append(entry)
            if actual is None or standard is None:
                entry["result"] = "INSUFFICIENT_EVIDENCE"
                continue
            result = detect_wfs_anomalies(
                [actual],
                [standard],
                as_of=collection.window_end,
                max_stale_days=settings.wfs_detect_max_stale_days,
                min_sample_units=settings.wfs_detect_min_sample_units,
            )
            if result.candidates:
                candidate = result.candidates[0]
                entry["result"] = (
                    "OVERCHARGE_AT_CURRENT_STANDARD"
                    if candidate.case_eligible
                    else "INSUFFICIENT_EVIDENCE"
                )
                entry["corrected_unit_diff"] = str(candidate.unit_overcharge)
                entry["sample_overcharge"] = str(candidate.theoretical_overcharge)
            elif result.normal_evidence and (
                result.normal_evidence[0].evidence_status == "NO_OVERCHARGE"
            ):
                entry["result"] = "NO_OVERCHARGE_IN_SELECTED_WINDOW"
                entry["corrected_unit_diff"] = "0"
            else:
                entry["result"] = "INSUFFICIENT_EVIDENCE"
    return {"run_id": str(run_id), "read_only": True, "stores": stores}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, type=UUID)
    args = parser.parse_args()
    with get_session_factory()() as session, session.begin():
        session.execute(text("SET TRANSACTION READ ONLY"))
        result = review_run(session, args.run_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
