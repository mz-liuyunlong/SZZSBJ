"""Actual launch age, independent of first WFS and final decision."""

from datetime import UTC, date, datetime

import pytest

from app.modules.new_products.tracking_read import _listing_days, _sort_tracking_rows


@pytest.mark.parametrize(
    "start,today,expected",
    [
        (datetime(2026, 12, 7, 0, tzinfo=UTC), date(2026, 12, 7), 1),
        (datetime(2026, 12, 6, 17, tzinfo=UTC), date(2026, 12, 7), 1),
        (datetime(2026, 12, 1, 0, tzinfo=UTC), date(2026, 12, 7), 7),
        (datetime(2026, 12, 8, 0, tzinfo=UTC), date(2026, 12, 7), None),
        (None, date(2026, 12, 7), None),
        (datetime(2026, 12, 6, 17), date(2026, 12, 7), 1),
    ],
)
def test_listing_days(start, today, expected):
    assert _listing_days(start, today) == expected


@pytest.mark.parametrize(
    "order,expected",
    [
        ("asc", ["young", "a", "b", "old", "missing"]),
        ("desc", ["old", "a", "b", "young", "missing"]),
    ],
)
def test_age_sort(order, expected):
    rows = [
        {"id": k, "listing_days": v}
        for k, v in [
            ("b", 10),
            ("missing", None),
            ("old", 90),
            ("young", 1),
            ("a", 10),
        ]
    ]
    _sort_tracking_rows(rows, "listing_days", order)
    assert [r["id"] for r in rows] == expected
