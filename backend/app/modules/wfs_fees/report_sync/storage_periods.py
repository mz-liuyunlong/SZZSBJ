"""Schedule completed storage weeks. Use official payout windows for reconciliation."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.modules.walmart_bills.models import WalmartBillLine, WalmartBillPeriod
from app.modules.wfs_fees.models import WalmartWfsFeeFile
from app.modules.wfs_fees.report_models import WalmartWfsReportJob
from app.modules.wfs_fees.service import CHECK_TOLERANCE, SOURCE_REF

Window = tuple[date, date]
State = Literal["missing", "covered", "partial", "active", "review"]
DAY = timedelta(days=1)


def weekly_gaps(today: date, since: date, blocked: Iterable[Window]) -> list[Window]:
    """Inclusive missing runs in Sat–Fri weeks ending in [since, today), LA dates."""
    end = today - DAY
    end -= (end.weekday() - 4) % 7 * DAY
    spans = sorted(blocked)
    gaps = []
    while end >= since:
        cursor = end - 6 * DAY
        for left, right in spans:
            if right < cursor:
                continue
            if left > end or cursor > end:
                break
            if cursor < left:
                gaps.append((cursor, left - DAY))
            cursor = max(cursor, right + DAY)
        if cursor <= end:
            gaps.append((cursor, end))
        end -= 7 * DAY
    return sorted(gaps)


def automatic_windows(
    session: Session, stores: list[str], today: date, since: date, run_day: date
) -> list[tuple[str, date, date]]:
    """At most one outstanding download per store. Leave manual period options intact."""
    from zoneinfo import ZoneInfo

    from app.modules.wfs_fees.report_models import ACTIVE_STATUSES
    from app.modules.wfs_fees.report_sync.planner import DONE_OK, NEEDS_PERSON, STORAGE

    blocked = files(session, stores)
    busy: set[str] = set()
    j = WalmartWfsReportJob
    for row in session.scalars(
        select(j).where(
            j.source_account_ref == SOURCE_REF,
            j.store_id.in_(stores),
            j.report_type == STORAGE,
            j.period_end >= since - 6 * DAY,
        )
    ):
        if row.status in ACTIVE_STATUSES:
            busy.add(row.store_id)
        if (
            row.status in (*DONE_OK, "pii_blocked")
            or row.error_code in NEEDS_PERSON
            or row.error_code in {"WFS_REPORT_LIST_INCOMPLETE", "WFS_REPORT_SUBMIT_PENDING_REVIEW"}
            or row.walmart_status == "SUBMIT_UNKNOWN"
            or row.created_at.astimezone(ZoneInfo("Asia/Shanghai")).date() == run_day
        ):
            blocked[row.store_id].append((row.period_start, row.period_end))
    result = []
    for store in stores:
        if store not in busy and (gaps := weekly_gaps(today, since, blocked[store])):
            result.append((store, *gaps[0]))
    return result


def actual(
    session: Session, stores: list[str], today: date, since: date | None = None
) -> dict[str, set[Window]]:
    result: dict[str, set[Window]] = defaultdict(set)
    for (store, _), window in by_period(session, stores, today, since).items():
        result[store].add(window)
    return dict(result)


def by_period(
    session: Session, stores: list[str], today: date, since: date | None = None
) -> dict[tuple[str, str], Window]:
    if not stores:
        return {}
    p = WalmartBillPeriod
    result: dict[tuple[str, str], Window] = {}
    missing = []

    def add(store: str, key: str, start: date, stop: date) -> None:
        if start < stop <= today and (since is None or stop > since):
            result[store, key] = (start, stop - DAY)

    for store, key, start, stop in session.execute(
        select(
            p.store_id, p.report_key, p.walmart_period_start_date, p.walmart_period_end_date
        ).where(
            p.source_account_ref == SOURCE_REF,
            p.store_id.in_(stores),
            p.line_count > 0,
            p.status != "voided",
            p.report_date <= today,
        )
    ):
        if start and stop:
            add(store, key, start, stop)
        elif not start and not stop:
            missing.append((store, key))
    if missing:
        # Some newer statements have no PaymentSummary yet. Only a unique explicit
        # periodRange on the same bill qualifies. Posting dates can overlap.
        line = WalmartBillLine
        ranges: dict[tuple[str, str], set[str]] = defaultdict(set)
        for store, key, value in session.execute(
            select(line.store_id, line.report_key, line.extra_fields["periodRange"].astext)
            .where(
                line.source_account_ref == SOURCE_REF,
                tuple_(line.store_id, line.report_key).in_(missing),
                line.transaction_description == "WFS StorageFee",
                line.delete_flag == 0,
                line.missing_since.is_(None),
            )
            .distinct()
        ):
            if value:
                ranges[store, key].add(value)
        for (store, key), values in ranges.items():
            if len(values) != 1:
                continue
            value = next(iter(values))
            if len(value) == 21 and value[10] == "-":
                try:
                    add(store, key, date.fromisoformat(value[:10]), date.fromisoformat(value[11:]))
                except ValueError:
                    continue
    return dict(result)


def coverage(start: date, end: date, intervals: list[Window]) -> State:
    cursor = start
    for left, right in sorted(intervals):
        if right < start or left > end:
            continue
        if left > cursor:
            return "partial"
        if right >= end:
            return "covered"
        cursor = max(cursor, right + DAY)
    return "partial" if cursor > start else "missing"


def files(session: Session, stores: list[str]) -> dict[str, list[Window]]:
    saved: dict[str, list[Window]] = defaultdict(list)
    f = WalmartWfsFeeFile
    for store, a, b in session.execute(
        select(f.store_id, f.period_start, f.period_end).where(
            f.source_account_ref == SOURCE_REF,
            f.store_id.in_(stores),
            f.fee_source == "storage",
            f.status.in_(("parsed", "empty")),
        )
    ):
        if a and b and a <= b:
            saved[store].append((a, b))
    return saved


def loaded_state(session: Session, store: str, start: date, end: date) -> State:
    return coverage(start, end, files(session, [store])[store])


def states(
    session: Session, stores: list[str], today: date, since: date | None = None
) -> dict[tuple[str, date, date], State]:
    windows = actual(session, stores, today, since)
    if not windows:
        return {}
    saved = files(session, stores)
    active: dict[str, list[Window]] = defaultdict(list)
    review: set[tuple[str, date, date]] = set()
    j = WalmartWfsReportJob
    for store, a, b, status, error in session.execute(
        select(j.store_id, j.period_start, j.period_end, j.status, j.error_code).where(
            j.source_account_ref == SOURCE_REF,
            j.store_id.in_(stores),
            j.report_type == "WFS_STORAGE_FEE",
        )
    ):
        if status in ("imported", "empty"):
            saved[store].append((a, b))
        elif status in ("queued", "submitted"):
            active[store].append((a, b))
        elif status == "pii_blocked" or error in (
            "WFS_STORAGE_DAYS_MISMATCH",
            "WFS_REPORT_PII_BLOCKED",
            "WFS_REPORT_LIST_INCOMPLETE",
        ):
            review.add((store, a, b))
    result: dict[tuple[str, date, date], State] = {}
    for store, spans in windows.items():
        for start, end in spans:
            state = coverage(start, end, saved[store])
            if state == "missing":
                if (store, start, end) in review or any(
                    a <= end and b >= start and (a, b) != (start, end) for a, b in spans
                ):
                    state = "review"
                elif any(a <= end and b >= start for a, b in active[store]):
                    state = "active"
            result[store, start, end] = state
    return result


def check_boundary(
    session: Session, store: str, start: date, end: date, today: date, total: Decimal
) -> list[str]:
    """Review a Sunday boundary before it can block adjacent weekly storage reports."""
    if start.weekday() != 6 and end.weekday() != 5:
        return []
    periods = by_period(session, [store], today)
    keys = [key for (_, key), span in periods.items() if span == (start, end)]
    if len(keys) != 1:
        return []
    line = WalmartBillLine
    charges = (
        session.execute(
            select(line.posted_date, line.amount).where(
                line.source_account_ref == SOURCE_REF,
                line.store_id == store,
                line.report_key == keys[0],
                line.transaction_description == "WFS StorageFee",
                line.delete_flag == 0,
                line.missing_since.is_(None),
            )
        )
        .tuples()
        .all()
    )
    return boundary_warnings(start, end, charges, total)


def boundary_warnings(
    start: date, end: date, charges: Iterable[tuple[date | None, Decimal]], total: Decimal
) -> list[str]:
    if start.weekday() != 6 and end.weekday() != 5:
        return []
    rows = list(charges)
    if not rows or any(day is None or day.weekday() != 4 for day, _ in rows):
        return []
    if abs(sum((amount for _, amount in rows), Decimal(0)) - total) >= CHECK_TOLERANCE:
        return ["仓储区间与周五扣费不符，请核对相邻周六及整期金额，未导入"]
    return []
