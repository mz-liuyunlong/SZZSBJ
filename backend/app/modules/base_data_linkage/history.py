"""Date-level history expansion; no external requests, commits or finance writes.

The operating runner rebuilds an entire account/day. Identity changes therefore
conservatively invalidate all existing operating dates for that account. Date
ranges in both the old and new scope are honored, even if they are disjoint.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue as q

PAGE_SIZE = 64
# Static, governed source/target names only. No RAW or settlement tables.
DAY_SOURCES = (
    ("fact_walmart_sales_item_daily", "business_date_la"),
    ("fact_walmart_order_items", "business_date_la"),
    ("fact_walmart_ad_item_sp_daily", "business_date_la"),
    ("fact_walmart_sample_order_items", "business_date_utc_minus_7"),
    ("mart_daily_sales_item_day", "business_date_la"),
    ("mart_order_profit_sku_day", "business_date_la"),
)
_SCOPE_KEYS = frozenset(
    {
        "account_wide",
        "sku_aliases",
        "identity_ids",
        "store_ids",
        "item_ids",
        "date_from",
        "date_to_exclusive",
    }
)


@dataclass(frozen=True, slots=True)
class DateRange:
    start: date | None
    end: date | None


def _parse_day(value: object) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    result = date.fromisoformat(value)
    if result.isoformat() != value:
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    return result


def _parse_scope(value: object) -> DateRange:
    if not isinstance(value, dict) or set(value) != _SCOPE_KEYS:
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    values: dict[str, tuple[str, ...]] = {}
    for key in ("sku_aliases", "identity_ids", "store_ids", "item_ids"):
        entries = value[key]
        if not isinstance(entries, list) or any(not isinstance(v, str) for v in entries):
            raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
        values[key] = tuple(entries)
    start, end = _parse_day(value["date_from"]), _parse_day(value["date_to_exclusive"])
    account_wide = value["account_wide"]
    if type(account_wide) is not bool:
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    q.ImpactScope(
        account_wide=account_wide,
        sku_aliases=values["sku_aliases"],
        identity_ids=values["identity_ids"],
        store_ids=values["store_ids"],
        item_ids=values["item_ids"],
        date_from=start,
        date_to_exclusive=end,
    ).payload()
    return DateRange(start, end)


def scope_ranges(payload: Mapping[str, object]) -> tuple[DateRange, ...]:
    if payload.get("source_kind") not in q.SOURCE_KINDS:
        raise ValueError("BASE_LINKAGE_SOURCE_NOT_APPROVED")
    result = tuple(
        _parse_scope(value)
        for value in (payload.get("old_scope"), payload.get("new_scope"))
        if value is not None
    )
    if not result:
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    return result


def date_page(
    session: Session,
    *,
    account: str,
    ranges: tuple[DateRange, ...],
    cursor: date | None,
    limit: int = PAGE_SIZE,
) -> tuple[date, ...]:
    """Return at most limit+1 distinct days, keyset-paged without a lookback cap."""
    if not 1 <= limit <= 256 or not ranges:
        raise ValueError("BASE_LINKAGE_PAGE_INVALID")
    q._key(account, 128)
    queries = []
    for table_name, day_name in DAY_SOURCES:
        t = sa.table(
            table_name, sa.column("source_account_ref", sa.String()), sa.column(day_name, sa.Date())
        )
        day = t.c[day_name]
        windows = []
        for window in ranges:
            bounds = []
            if window.start is not None:
                bounds.append(day >= window.start)
            if window.end is not None:
                bounds.append(day < window.end)
            windows.append(sa.and_(*bounds) if bounds else sa.true())
        predicates = [t.c.source_account_ref == account, day.is_not(None), sa.or_(*windows)]
        if cursor is not None:
            predicates.append(day > cursor)
        queries.append(sa.select(day.label("day")).where(*predicates))
    from app.modules.integration_sync.data_pages_sem_source import HISTORY_ACCOUNT, OFFICIAL_START

    if account == HISTORY_ACCOUNT:
        perf = sa.table(
            "ods_walmart_sem_performance_daily",
            sa.column("source_account_ref", sa.String()),
            sa.column("store_id", sa.String()),
            sa.column("report_date", sa.Date()),
            sa.column("report_request_id", sa.String()),
            sa.column("missing_since", sa.DateTime(timezone=True)),
            sa.column("ad_spend", sa.Numeric()),
        )
        report = sa.table(
            "ods_walmart_sem_report_requests",
            sa.column("source_account_ref", sa.String()),
            sa.column("store_id", sa.String()),
            sa.column("request_id", sa.String()),
            sa.column("status", sa.String()),
            sa.column("row_count", sa.Integer()),
            sa.column("csv_sha256", sa.String()),
            sa.column("data_start_date", sa.Date()),
            sa.column("data_end_date", sa.Date()),
            sa.column("finished_at", sa.DateTime(timezone=True)),
        )
        day = perf.c.report_date
        bounds_by_range = []
        for window in ranges:
            bounds = []
            if window.start is not None:
                bounds.append(day >= window.start)
            if window.end is not None:
                bounds.append(day < window.end)
            bounds_by_range.append(sa.and_(*bounds) if bounds else sa.true())
        evidence = (
            sa.select(sa.literal(1))
            .select_from(report)
            .where(
                report.c.source_account_ref == perf.c.source_account_ref,
                report.c.store_id == perf.c.store_id,
                report.c.request_id == perf.c.report_request_id,
                report.c.status == "downloaded",
                report.c.row_count > 0,
                report.c.csv_sha256.is_not(None),
                report.c.finished_at.is_not(None),
                report.c.data_start_date <= day,
                report.c.data_end_date >= day,
            )
            .exists()
        )
        predicates = [
            perf.c.source_account_ref == account,
            perf.c.missing_since.is_(None),
            perf.c.ad_spend > 0,
            day >= OFFICIAL_START,
            sa.or_(*bounds_by_range),
            evidence,
        ]
        if cursor is not None:
            predicates.append(day > cursor)
        queries.append(sa.select(day.label("day")).where(*predicates))
    union = sa.union(*queries).subquery()
    result = session.scalars(sa.select(union.c.day).order_by(union.c.day).limit(limit + 1))
    return tuple(result)


def expand_intent(
    session: Session, claim: q.Claim, payload: dict[str, object], *, page_size: int = PAGE_SIZE
) -> bool:
    if claim.queue != "intent" or payload.get("source_account_ref") != claim.source_account_ref:
        raise ValueError("BASE_LINKAGE_SCOPE_INVALID")
    ranges = scope_ranges(payload)
    cursor = payload.get("cursor_date")
    if cursor is not None and type(cursor) is not date:
        raise ValueError("BASE_LINKAGE_CURSOR_INVALID")
    days = date_page(
        session, account=claim.source_account_ref, ranges=ranges, cursor=cursor, limit=page_size
    )
    if cursor is None and payload["source_kind"] in {
        "sku_detail",
        "sku_identity",
        "storage",
        "wfs_standard",
        "fx",
        "initial",
    }:
        q.enqueue_work(session, claim=claim, target_kind="listing_current")
        q.enqueue_work(session, claim=claim, target_kind="product_current")
    selected = days[:page_size]
    for day in selected:
        q.enqueue_work(session, claim=claim, target_kind="operating_day", business_date=day)
    if selected:
        q.advance_intent(session, claim, selected[-1])
    return len(days) <= page_size


def seed_account(session: Session, *, account: str, plan_key: str) -> UUID:
    """Create a repeatable initial full-history intent; explicit caller transaction.

    Caller must establish authorized account scope and approve the backfill plan.
    No scheduling, activation, database connection or commit occurs here.
    """
    q._key(plan_key, 247)
    return q.record_intent(
        session,
        source_account_ref=account,
        source_kind="initial",
        source_event_key=f"initial:{plan_key}",
        old_scope=None,
        new_scope=q.ImpactScope(account_wide=True),
    )
