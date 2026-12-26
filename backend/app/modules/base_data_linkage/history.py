"""Validate WFS sale-day intent ranges."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date


from app.modules.base_data_linkage import queue as q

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
