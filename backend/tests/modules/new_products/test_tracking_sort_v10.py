"""V10 sorting regression: global order, stable ties, missing dates last."""

from app.modules.new_products.tracking_read import _sort_tracking_rows


def test_tracking_start_date_both_directions():
    rows = [
        {"id": "missing", "arrival": None},
        {"id": "b", "arrival": "2026-10-02"},
        {"id": "a", "arrival": "2026-10-02"},
        {"id": "old", "arrival": "2025-01-01"},
        {"id": "invalid", "arrival": "bad"},
    ]
    _sort_tracking_rows(rows, "tracking_start", "desc")
    assert [r["id"] for r in rows] == ["a", "b", "old", "invalid", "missing"]
    _sort_tracking_rows(rows, "tracking_start", "asc")
    assert [r["id"] for r in rows] == ["old", "a", "b", "invalid", "missing"]


def test_grade_sort_across_pages():
    rows = [
        {"id": f"{i:03}", "grade": ["S", "B", "S", "B", "C", "A", "D", "Pass", "待评分"][i % 9]}
        for i in range(90)
    ]
    _sort_tracking_rows(rows, "initial_grade", "desc")
    assert [r["grade"] for r in rows[:20]] == ["S"] * 20
    assert [r["grade"] for r in rows[-10:]] == ["待评分"] * 10
    _sort_tracking_rows(rows, "initial_grade", "asc")
    assert [r["grade"] for r in rows[:10]] == ["Pass"] * 10
    assert [r["grade"] for r in rows[-10:]] == ["待评分"] * 10
