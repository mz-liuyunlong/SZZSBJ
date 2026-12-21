"""Independent Lingxing item reports, one coherent daily publication."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import delete, select, text, update

from app.modules.data_pages.models import WalmartAdDailyCoverage as Coverage
from app.modules.data_pages.models import WalmartAdItemSpDailyFact as Fact
from app.modules.integration_sync.models import ApiRawBlob
from app.modules.integration_sync.parsers.lingxing_data_pages import DataPagesParserKey

if TYPE_CHECKING:
    from app.modules.integration_sync.data_pages_real_sync import DataPagesRealSyncRunner


@dataclass(frozen=True)
class ItemReport:
    parser: DataPagesParserKey
    filters: tuple[str, ...]
    response_type: str


REPORTS = {
    "SP": ItemReport(
        "walmart_ad_item_sp_list",
        ("sponsoredProducts-manual", "sponsoredProducts-auto"),
        "sponsoredProducts",
    ),
    "SB": ItemReport("walmart_ad_item_sb_list", ("sba",), "sba"),
    "SV": ItemReport("walmart_ad_item_sv_list", ("video",), "video"),
}
INTERFACES = {f"walmartAdItem{kind.title()}List": kind for kind in REPORTS}
AD_TYPES = {report.response_type: key.lower() for key, report in REPORTS.items()}
ITEM_PARSERS = frozenset(report.parser for report in REPORTS.values())


def validate_row(row: dict[str, Any], kind: str, advertiser: str) -> Decimal:
    from app.modules.integration_sync.data_pages_real_sync import DataPagesRealSyncError, _field

    if _field(row, "advertiserId") != advertiser:
        raise DataPagesRealSyncError("ADS_ADVERTISER_MISMATCH")
    if row.get("campaignType") != REPORTS[kind].response_type:
        raise DataPagesRealSyncError("ADS_REPORT_TYPE_MISMATCH")
    if not _field(row, "itemId") or not _field(row, "campaignId"):
        raise DataPagesRealSyncError("ADS_IDENTITY_MISSING")
    if any(row.get(k) not in (None, "", "USD") for k in ("currency", "currencyCode")):
        raise DataPagesRealSyncError("ADS_CURRENCY_INVALID")
    try:
        amount = Decimal(str(row.get("adSpend")))
        if (
            not amount.is_finite()
            or not 0 <= amount < 10**14
            or amount != amount.quantize(Decimal("0.0001"))
        ):
            raise InvalidOperation
        return amount
    except InvalidOperation:
        raise DataPagesRealSyncError("ADS_SPEND_INVALID") from None


def stage_report(
    runner: DataPagesRealSyncRunner, run_id: UUID, rows: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """Persist only this type. Replay sibling RAW pages for a complete snapshot.

    The normal task lock is shared by Data Pages. The transaction lock additionally
    serializes the day check and replacement with any concurrent replay.
    """
    from app.modules.integration_sync.data_pages_real_sync import (
        DataPagesRealSyncError,
        _ad_identity_hash,
        _dedupe_ad_rows_for_resolution,
    )

    session = runner.session
    account, day, kind = runner.source_account_ref, runner.business_date, runner.campaign_type
    session.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"ad-day:{account}:{day}"},
    )
    scope = (Coverage.source_account_ref == account, Coverage.business_date_la == day)
    ids = set(runner.advertiser_ids)
    if not ids or set(runner.ad_pages) != ids:
        raise DataPagesRealSyncError("ADS_REPORT_SCOPE_INCOMPLETE")
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in _dedupe_ad_rows_for_resolution(rows):
        grouped[str(row["advertiserId"]).strip()].append(row)
    runner.summary.report_written = sum(len(items) for items in grouped.values())
    previous = set(session.scalars(select(Coverage.advertiser_id).where(*scope)))
    if not previous:
        previous = set(
            session.scalars(
                select(Fact.advertiser_id)
                .where(
                    Fact.source_account_ref == account,
                    Fact.business_date_la == day,
                )
                .distinct()
            )
        )
    if previous - ids:
        raise DataPagesRealSyncError("ADS_ADVERTISER_SCOPE_SHRANK")
    session.execute(delete(Coverage).where(*scope, Coverage.ad_type == kind.lower()))
    now = datetime.now(UTC)
    for advertiser in sorted(ids):
        items = grouped[advertiser]
        session.add(
            Coverage(
                source_account_ref=account,
                business_date_la=day,
                ad_type=kind.lower(),
                advertiser_id=advertiser,
                run_id=run_id,
                pages=runner.ad_pages[advertiser],
                row_count=len(items),
                currency_code="USD",
                fetched_at=now,
                ad_spend_amount=sum(
                    (validate_row(row, kind, advertiser) for row in items), Decimal(0)
                ),
            )
        )
    session.flush()
    records = list(
        session.scalars(
            select(Coverage).where(*scope).order_by(Coverage.ad_type, Coverage.advertiser_id)
        )
    )
    if len(records) != len(ids) * len(REPORTS):
        return None

    # Do not label video/brand pages as SP in the downstream observation ledger.
    pages = [
        page
        for page in getattr(runner, "_foundation_ad_pages", [])
        if page[0] == "walmart_advertiser_list"
    ]
    combined: list[dict[str, Any]] = []
    identities: set[tuple[str, str]] = set()
    for record in records:
        report = REPORTS[record.ad_type.upper()]
        batch: list[dict[str, Any]] = []
        for page in record.pages:
            blob = session.get(ApiRawBlob, UUID(page["id"]))
            if blob is None or not isinstance(blob.payload_json, dict):
                raise DataPagesRealSyncError("ADS_RAW_PAGE_UNAVAILABLE")
            payload = blob.payload_json["data"]
            items = payload["list"] if isinstance(payload, dict) else payload
            pages.append((report.parser, blob.id, datetime.fromisoformat(page["at"]), items))
            batch.extend(items)
        unique = _dedupe_ad_rows_for_resolution(batch)
        amount = Decimal(0)
        for item in unique:
            amount += validate_row(item, record.ad_type.upper(), record.advertiser_id)
            key = (record.advertiser_id, _ad_identity_hash(item))
            if key in identities:
                raise DataPagesRealSyncError("ADS_CROSS_REPORT_COLLISION")
            identities.add(key)
        if len(unique) != record.row_count or amount != record.ad_spend_amount:
            raise DataPagesRealSyncError("ADS_REPLAY_TOTAL_MISMATCH")
        combined.extend(unique)
    runner._foundation_ad_pages = pages
    session.execute(update(Coverage).where(*scope).values(published_at=now))
    return combined
