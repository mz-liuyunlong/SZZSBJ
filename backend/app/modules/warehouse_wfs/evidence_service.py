import json
from decimal import Decimal
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.api import ApiError, ErrorCode
from app.modules.warehouse_wfs.evidence_repository import WfsEvidenceRepository
from app.modules.warehouse_wfs.evidence_schemas import (
    EvidenceMeta,
    EvidencePage,
    EvidenceQuery,
    FeeEvidenceData,
    FeeEvidenceQuery,
    FeeEvidenceRow,
    FeeSnapshot,
    FeeSnapshotsData,
    RawEvidenceData,
    RawEvidenceDetail,
    RawEvidenceRow,
    RawTransactionData,
    RawTransactionRow,
    flatten_raw_transaction,
    request_transactions,
)


def _meta(query: EvidencePage, total: int) -> EvidenceMeta:
    return EvidenceMeta(page=query.page, page_size=query.page_size, total=total)


class WfsEvidenceService:
    def __init__(self, session: Session) -> None:
        self.repository = WfsEvidenceRepository(session)

    def fees(
        self, query: FeeEvidenceQuery, accounts: frozenset[str]
    ) -> tuple[FeeEvidenceData, EvidenceMeta]:
        rows, total = self.repository.fees(query, accounts)
        return FeeEvidenceData(items=[FeeEvidenceRow.model_validate(row) for row in rows]), _meta(
            query, total
        )

    def snapshots(
        self, fact_id: UUID, query: EvidencePage, accounts: frozenset[str]
    ) -> tuple[FeeSnapshotsData, EvidenceMeta]:
        result = self.repository.snapshots(fact_id, query, accounts)
        if result is None:
            raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
        rows, total = result
        return FeeSnapshotsData(items=[FeeSnapshot.model_validate(row) for row in rows]), _meta(
            query, total
        )

    def raw_pages(
        self, query: EvidenceQuery, accounts: frozenset[str]
    ) -> tuple[RawEvidenceData, EvidenceMeta]:
        rows, total = self.repository.raw_pages(query, accounts)
        return RawEvidenceData(items=[RawEvidenceRow.model_validate(row) for row in rows]), _meta(
            query, total
        )

    def raw_detail(self, ref_id: UUID, accounts: frozenset[str]) -> RawEvidenceDetail:
        row = self.repository.raw_detail(ref_id, accounts)
        if row is None:
            raise ApiError(code=ErrorCode.NOT_FOUND, status_code=404)
        return RawEvidenceDetail.model_validate(
            {**row, "transactions": request_transactions(row.get("payload_text"))}
        )

    def raw_transactions(
        self, query: EvidenceQuery, accounts: frozenset[str]
    ) -> tuple[RawTransactionData, EvidenceMeta]:
        rows, total = self.repository.raw_transactions(query, accounts)
        for row in rows:
            # Preserve long numeric order IDs and decimal precision, without JS Number coercion.
            value = json.loads(row["raw_json"], parse_float=Decimal)
            row["fields"] = flatten_raw_transaction(value)
        return RawTransactionData(
            items=[RawTransactionRow.model_validate(row) for row in rows]
        ), _meta(query, total)
