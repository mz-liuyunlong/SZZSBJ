"""Resolve published ad facts for store analysis without modifying shared item identities."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.integration_sync.ad_daily import REPORTS, validate_row

Batch = tuple[date, str, str]  # LA day, advertiser, channel within one source account


@dataclass(frozen=True)
class StoreSpend:
    day: date
    channel: str
    amount: Decimal
    source_line_hash: str
    method: str
    advertiser_id: str
    store_id: str
    run_id: UUID
    evidence: tuple[tuple[UUID, int], ...] = ()


# Snapshot page IDs come from the same SELECT as the spend, never from a
# second "latest" query. Observations supply identity evidence only.
_EVIDENCE = text("""
    WITH pages AS (
        SELECT DISTINCT * FROM jsonb_to_recordset(CAST(:pages AS jsonb))
          AS p(day date, advertiser text, kind text, parser text, blob uuid)
    ), requested_days AS (
        SELECT day, array_agg(DISTINCT blob) AS blobs FROM pages GROUP BY day
    ), names AS (
        SELECT trim(store_name) AS name, array_agg(DISTINCT store_id) AS stores
        FROM dim_lingxing_stores
        WHERE source_account_ref = :account AND platform_code = 'walmart'
          AND is_sync IS NOT FALSE AND nullif(trim(store_name),'') IS NOT NULL
        GROUP BY trim(store_name)
    )
    SELECT p.day, p.advertiser, p.kind, o.source_blob_id, o.source_ordinal,
           o.payload_json AS evidence,
           n.stores, m.mapping_status, m.store_id AS mapped_store
    FROM requested_days d
    -- Keep each day as a parameterized scope-index lookup, even when PostgreSQL
    -- estimates 100 rows for jsonb_to_recordset. Scan once per day, not per page.
    CROSS JOIN LATERAL (
        SELECT business_date_la, source_blob_id, source_interface, source_ordinal, payload_json
        FROM dwd_walmart_ad_source_observations
        WHERE source_account_ref = :account AND business_date_la = d.day
          AND source_blob_id = ANY(d.blobs)
        OFFSET 0
    ) o
    JOIN pages p ON p.day = o.business_date_la
     AND o.source_blob_id = p.blob AND o.source_interface = p.parser
     AND trim(o.payload_json->>'advertiserId') = p.advertiser
    LEFT JOIN names n ON n.name = trim(o.payload_json->>'mpSellerName')
    LEFT JOIN biz_walmart_ad_account_store_mapping m
      ON m.source_account_ref = :account AND m.advertiser_id = p.advertiser
""")


def _candidate(row: Any, witnesses: set[str]) -> str | None:
    if not isinstance(row.evidence.get("mpSellerName"), str):
        return None
    if not row.stores or len(row.stores) != 1:
        return None
    store: str = row.stores[0]
    if not store.strip() or witnesses != {store} or row.mapping_status == "rejected":
        return None
    if row.mapping_status == "confirmed" and row.mapped_store != store:
        return None
    return store


def resolve_store_spend(
    session: Session,
    *,
    account: str,
    store: str,
    batches: dict[Batch, Any],
    witnesses: dict[tuple[date, str], set[str]],
) -> tuple[list[StoreSpend], dict[Batch, int]]:
    """Only return the requested store's amounts and counts of remaining unknowns."""
    from app.modules.integration_sync.data_pages_real_sync import (
        DataPagesRealSyncError,
        _ad_identity_hash,
        _field,
    )

    pages = []
    for (day, advertiser, kind), batch in batches.items():
        try:
            ids = {str(UUID(page["id"])) for page in batch.pages}
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        for blob in ids:
            pages.append(
                dict(
                    day=day.isoformat(),
                    advertiser=advertiser,
                    kind=kind,
                    parser=REPORTS[kind.upper()].parser,
                    blob=blob,
                )
            )

    candidates: dict[tuple[Batch, str], set[str | None]] = defaultdict(set)
    refs: dict[tuple[Batch, str], set[tuple[UUID, int]]] = defaultdict(set)
    if pages:
        for row in session.execute(_EVIDENCE, {"account": account, "pages": json.dumps(pages)}):
            key = (row.day, row.advertiser, row.kind)
            raw = row.evidence
            if not isinstance(raw, dict):
                continue
            digest = _ad_identity_hash(raw)
            expected = batches[key].missing_spend.get(digest)
            if expected is None:
                continue
            # Same identity on multiple pages must agree. A conflicting copy
            # cannot be discarded simply because another row matches.
            owner = _candidate(row, witnesses.get(key[:2], set()))
            try:
                spend = validate_row(raw, row.kind.upper(), row.advertiser)
            except DataPagesRealSyncError:
                owner = None
            else:
                if spend != Decimal(expected) or _field(raw, "storeId", "store_id") not in (
                    None,
                    owner,
                ):
                    owner = None
            refs[key, digest].add((row.source_blob_id, row.source_ordinal))
            candidates[key, digest].add(owner)

    resolved = []
    pending: dict[Batch, int] = defaultdict(int)
    for key, batch in batches.items():
        for digest, amount in batch.missing_spend.items():
            owners = candidates[key, digest]
            if len(owners) != 1 or None in owners:
                pending[key] += 1
            elif store in owners:
                resolved.append(
                    StoreSpend(
                        key[0],
                        key[2],
                        Decimal(amount),
                        digest,
                        "seller_positive",
                        key[1],
                        store,
                        batch.run_id,
                        tuple(sorted(refs[key, digest])),
                    )
                )
    return resolved, pending
