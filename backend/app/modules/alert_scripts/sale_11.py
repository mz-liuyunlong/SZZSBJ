"""SALE-11 row coverage and independent first-fill evidence checks."""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

type Key = tuple[str, str, str]
type LogId = tuple[str, int]
_BEIJING = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class Listing:
    key: Key
    msku: str | None
    grade: str | None
    available: Decimal | None
    lifecycle: str | None
    archived: bool


@dataclass(frozen=True)
class Log:
    key: Key
    msku: str | None
    source: str
    row_id: int
    day: date


@dataclass(frozen=True)
class Preview:
    # Empty tuple preserves candidates without any matching records.
    matches: dict[Key, tuple[Log, ...]]
    ambiguous_mskus: dict[tuple[str, str, str], tuple[str, ...]]
    multiple_listing_mskus: dict[Key, tuple[str, ...]]
    msku_mismatches: set[LogId]
    diagnostics: Counter[str]

    @property
    def covered(self) -> int:
        return sum(bool(rows) for rows in self.matches.values())

    @property
    def days(self) -> dict[Key, tuple[date, ...]]:
        return {key: tuple(sorted({r.day for r in rows})) for key, rows in self.matches.items()}


def _valid(key: Key) -> bool:
    return all(part and part.strip() for part in key)


def candidate_preview(listings: Iterable[Listing], logs: Iterable[Log]) -> Preview:
    counts: Counter[str] = Counter()
    candidates: dict[Key, set[str]] = {}
    excluded: set[Key] = set()
    # Include non-candidates in the reverse index to expose collisions across grades.
    items: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for row in listings:
        key = row.key
        if not _valid(key):
            counts["missing_listing_key"] += 1
            continue
        sku = (row.msku or "").strip()
        if sku:
            items[key[0], key[1], sku].add(key[2])
        if (
            row.archived
            or row.grade != "D"
            or row.available is None
            or not row.available.is_finite()
            or row.available <= 0
            or (row.lifecycle or "").strip()
            in {"已归档", "归档", "测品期", "清货期", "断货期", "测品", "清货", "断货"}
        ):
            excluded.add(key)
            continue
        if key in candidates:
            counts["duplicate_listing"] += 1
        skus = candidates.setdefault(key, set())
        if sku:
            skus.add(sku)

    # On conflicting copies, exclusions win regardless of iteration order.
    for key in excluded:
        candidates.pop(key, None)
    ambiguous = {
        k: tuple(sorted(ids))
        for k, ids in items.items()
        if len(ids) > 1 and any((*k[:2], item) in candidates for item in ids)
    }
    multiple = {k: tuple(sorted(v)) for k, v in candidates.items() if len(v) > 1}
    unique: dict[LogId, Log] = {}
    conflicts: set[LogId] = set()
    # Count repeats of every variant, even when a different one arrived first.
    conflict_variants: set[Log] = set()
    for log in logs:
        identity = (log.source, log.row_id)
        if identity not in unique:
            unique[identity] = log
        elif unique[identity] == log or log in conflict_variants:
            counts["duplicate_log"] += 1
        else:
            conflict_variants.add(log)
            conflicts.add(identity)
    counts["conflicting_log_ids"] = len(conflicts)
    matched: dict[Key, list[Log]] = {key: [] for key in sorted(candidates)}
    mismatches: set[LogId] = set()
    for identity, log in unique.items():
        if identity in conflicts:
            continue
        if not _valid(log.key):
            counts["missing_log_key"] += 1
        elif log.key not in candidates:
            counts["outside_candidates"] += 1
        else:
            sku = (log.msku or "").strip()
            if sku and candidates[log.key] and sku not in candidates[log.key]:
                mismatches.add(identity)
            matched[log.key].append(log)
    return Preview(
        {
            k: tuple(sorted(v, key=lambda r: (r.day, r.source, r.row_id)))
            for k, v in matched.items()
        },
        ambiguous,
        multiple,
        mismatches,
        counts,
    )


@dataclass(frozen=True)
class Fill:
    """Only a proven first nonblank save belongs in first_filled_at."""

    key: Key
    source: str
    row_id: int
    has_content: bool
    first_filled_at: datetime | None
    revision: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class FillDecision:
    eligible: frozenset[Key]
    excluded: frozenset[Key]
    pending: dict[Key, set[str]]
    query_issue: str | None


def fill_window(notify_at: datetime) -> tuple[datetime, datetime]:
    if notify_at.utcoffset() is None:
        raise ValueError("notify_at must include a UTC offset")
    start_day = notify_at.astimezone(_BEIJING).date() - timedelta(days=4)
    start = datetime.combine(start_day, time.min, _BEIJING)
    return start.astimezone(UTC), notify_at.astimezone(UTC)


def decide_fills(
    listings: Iterable[Listing],
    fills: Iterable[Fill],
    notify_at: datetime,
    *,
    complete: bool = False,
    query_issue: str | None = None,
) -> FillDecision:
    """Only absence requires complete evidence. One independent proof excludes."""
    start, end = fill_window(notify_at)
    keys = frozenset(candidate_preview(listings, ()).matches)
    excluded: set[Key] = set()
    pending: dict[Key, set[str]] = defaultdict(set)
    if complete is not True and not query_issue:
        query_issue = "incomplete"
    if query_issue:
        for key in keys:
            pending[key].add(query_issue)

    def mark_possible(partial: Key, reason: str) -> None:
        # Missing components can never prove a match, but may mask one.
        if _valid(partial):
            if partial in keys:
                pending[partial].add(reason)
            return
        for key in keys:
            if all(not v or not v.strip() or v == k for v, k in zip(partial, key, strict=True)):
                pending[key].add(reason)

    groups: dict[LogId, set[Fill]] = defaultdict(set)
    for row in fills:
        if row.source != "system":
            groups[row.source, row.row_id].add(row)
    for variants in groups.values():
        if len(variants) > 1:
            for row in variants:
                mark_possible(row.key, "conflicting_id")
            continue
        row = next(iter(variants))
        if not row.has_content and row.first_filled_at is None:
            # An edited blank can conceal a previous fill, even when both
            # timestamps are identical within the same transaction.
            if not (
                row.source == "manual"
                and row.revision == 1
                and row.created_at is not None
                and row.created_at.utcoffset() is not None
                and row.created_at == row.updated_at
            ):
                mark_possible(row.key, "blank_history_unknown")
            continue
        if not _valid(row.key):
            mark_possible(row.key, "missing_key")
        elif row.key in keys:
            stamp = row.first_filled_at
            if row.source not in {"manual", "legacy"}:
                pending[row.key].add("unknown_source")
            elif stamp is None or stamp.utcoffset() is None:
                pending[row.key].add(f"{row.source}_time_unknown")
            elif start <= stamp.astimezone(UTC) <= end:
                excluded.add(row.key)
    for key in excluded:
        pending.pop(key, None)
    return FillDecision(
        keys.difference(excluded, pending), frozenset(excluded), dict(pending), query_issue
    )
