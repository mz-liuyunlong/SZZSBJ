"""Global tracking sort regression tests; no production connections."""

from decimal import Decimal

import pytest

from app.modules.new_products.tracking_read import _sort_tracking_rows


@pytest.mark.parametrize(
    "direction,expected",
    [
        ("desc", ["s", "a", "b", "c", "d", "pass", "none"]),
        ("asc", ["pass", "d", "c", "b", "a", "s", "none"]),
    ],
)
def test_grade_order(direction, expected):
    grades = {"s": "S", "a": "A", "b": "B", "c": "C", "d": "D", "pass": "Pass", "none": "待评分"}
    rows = [{"id": k, "grade": v} for k, v in grades.items()]
    _sort_tracking_rows(rows, "initial_grade", direction)
    assert [row["id"] for row in rows] == expected


@pytest.mark.parametrize(
    "direction,expected",
    [
        ("desc", ["a", "b", "small", "zero", "missing", "nan"]),
        ("asc", ["zero", "small", "a", "b", "missing", "nan"]),
    ],
)
def test_stock_numeric_null_last(direction, expected):
    values = {
        "a": Decimal("100"),
        "b": "100",
        "small": "9",
        "zero": 0,
        "missing": None,
        "nan": "NaN",
    }
    rows = [{"id": k, "wfs_inventory": v} for k, v in values.items()]
    _sort_tracking_rows(rows, "wfs_inventory", direction)
    assert [row["id"] for row in rows] == expected


def test_global_sort_cross_page():
    rows = [{"id": f"{n:03}", "wfs_inventory": n} for n in range(82)]
    _sort_tracking_rows(rows, "wfs_inventory", "desc")
    assert [row["wfs_inventory"] for row in rows[:20]] == list(range(81, 61, -1))
    assert [row["wfs_inventory"] for row in rows[20:40]] == list(range(61, 41, -1))


def test_default_order():
    rows = [{"id": "z"}, {"id": "a"}]
    _sort_tracking_rows(rows, "default", "desc")
    assert [row["id"] for row in rows] == ["a", "z"]
