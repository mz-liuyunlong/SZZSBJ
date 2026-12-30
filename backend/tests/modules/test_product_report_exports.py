import csv
import io
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.product_report_exports import export_core as c
from app.modules.product_report_exports import export_rows as r


def principal(*permissions):
    return Principal(user_id="42", permissions=frozenset(permissions))


def test_five_catalogs_unique_and_full():
    assert set(c.CATALOG) == set(c.PAGE)
    for report, groups in c.CATALOG.items():
        keys = [f.key for _, fs in groups for f in fs]
        assert len(set(keys)) == len(keys) and len(keys) > 15
        full = c.public_catalog(principal("*"), report)
        assert sum(len(g["fields"]) for g in full["groups"]) == len(keys)
    assert {"remark", "wfs", "days", "automatic", "review_opinion"} <= {
        f.key for _, fs in c.CATALOG["performance"] for f in fs
    }


def test_permission_and_column_allowlist():
    p = principal(c.PAGE["clearance-analysis"], c.LISTING_EXPORT)
    allowed = {f.key for _, fs in c.allowed_fields(p, "clearance-analysis") for f in fs}
    assert "stock_cost" not in allowed and "profit" not in allowed and "margin" not in allowed
    assert "wfs" in allowed
    for keys in [["profit"], ["bogus"], ["wfs", "wfs"], []]:
        with pytest.raises(ApiError):
            c.selected_fields(p, "clearance-analysis", keys)
    with pytest.raises(ApiError):
        c.public_catalog(principal(c.PAGE["tracking"]), "tracking")
    assert c.selected_fields(p, "clearance-analysis", ["wfs"])[0].numeric


def test_csv_safety_and_nulls():
    content = c.make_csv(
        [{"sku": "00012", "note": "=SUM(1,2)\ntext", "amount": "-1.25", "none": None, "zero": 0}],
        c.fields("sku:SKU|note:备注|amount#:金额|none#:缺失|zero#:零"),
    )
    data = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
    assert data[1] == ["'00012", "'=SUM(1,2)\ntext", "-1.25", "", "0"]
    assert content.startswith(b"\xef\xbb\xbf")
    assert c.csv_cell("  @cmd", c.Field("remark", "备注")).startswith("'")
    assert c.csv_cell("NaN", c.Field("x", "x", True)) == ""


def test_global_page_collection_and_limits():
    def fetch(page, size):
        source = [{"a": "a", "id": str(i)} for i in range(5)]
        return {"items": source[(page - 1) * size : page * size], "total": len(source)}

    batches = list(
        c.iter_pages(fetch, size=2, limit=10, key=lambda r: (r["a"], r["id"]), accounts={"a"})
    )
    assert [len(b) for b in batches] == [2, 2, 1]
    with pytest.raises(ApiError):
        list(c.iter_pages(fetch, size=2, limit=4, key=lambda r: (r["a"], r["id"]), accounts={"a"}))
    with pytest.raises(ApiError):
        list(c.iter_pages(fetch, size=2, limit=10, key=lambda r: (r["a"], r["id"]), accounts={"b"}))

    def duplicate(page, size):
        return {"items": [{"a": "a", "id": "same"}], "total": 2}

    with pytest.raises(ApiError):
        list(
            c.iter_pages(
                duplicate, size=1, limit=10, key=lambda r: (r["a"], r["id"]), accounts={"a"}
            )
        )


def test_sku_expand_and_missing_listing():
    source = {
        "sku": "001",
        "product_name": "name",
        "source_account_ref": "a",
        "sku_identity_id": "s",
        "progress_status": "in_progress",
        "listing_status": "listed",
        "listings": [
            {"item_id": "i1", "store_id": "s1", "sale_price": "1.20", "sale_currency": "USD"},
            {"item_id": "i2", "store_id": "s2", "strike_price": "0", "strike_currency": "USD"},
        ],
    }
    data = list(r.sku_rows(source))
    assert len(data) == 2 and [x["item"] for x in data] == ["i1", "i2"]
    assert all(x["sku"] == "001" and x["listing_count"] == 2 for x in data)
    assert data[1]["strike"] == "0"
    empty = list(r.sku_rows({**source, "listings": [], "listing_status": "unlisted"}))
    assert len(empty) == 1 and empty[0]["listing_status"] == "未上架"


def test_clearance_analysis_and_task_progress():
    raw = {
        "source_account_ref": "a",
        "store_id": "s",
        "item_id": "i",
        "sku": "1",
        "available": 5,
        "risk": "high",
        "metrics": {
            "sales_7d": "14",
            "sales_30d": "30",
            "returns_30d": "3",
            "profit_7d_usd": "-2",
            "sellout_is_infinite": True,
            "listing_days": 180,
            "purchase_unit_cost_usd": "2",
        },
        "product_name": "name",
    }
    result = r.analysis(
        raw, 7, {"id": "t", "status": "running", "approved_qty": 10, "plan_sold_qty": 2}
    )
    assert result["daily"] == Decimal(2) and result["return_rate"] == Decimal(10)
    assert (
        result["profit"] == "-2"
        and result["sellout"] is None
        and result["sellout_infinite"] == "是"
    )
    assert result["task_progress"] == 20
    q = SimpleNamespace(quick="untreated", high_coverage=180, keyword="", search_type="all")
    assert r.matches_analysis(raw, q, None) and not r.matches_analysis(raw, q, {"id": "t"})
    q.quick = "coverage"
    assert r.matches_analysis(raw, q, None)


def test_clearance_management_null_zero_and_dates():
    raw = {
        "approved_qty": 10,
        "requested_qty": 12,
        "plan_sold_qty": 0,
        "v44_current_target_cost_usd": 0,
        "target_inventory_cost_usd": 99,
        "submitted_at": "2026-12-03T06:00:00Z",
        "status": "running",
        "methods_json": ["降价", "广告清货"],
    }
    result = r.management(raw)
    assert result["target"] == 10 and result["progress"] == 0 and result["target_cost"] == 0
    assert result["planned_start"] == "2026-12-03" and result["methods"] == "降价 / 广告清货"


def test_tracking_period_unavailable_and_real_inventory():
    data = {
        "listing": {"sales_30d": "5", "wfs_available_quantity": "0"},
        "facts": {"gross_margin_pct": "-5", "acos_pct": "17"},
        "tracking_page_decision": "打品成功",
    }
    assert r.tracking(data, 30)["sales"] is None
    assert r.tracking(data, 30)["margin"] is None
    data["tracking_period"] = {
        "days": 30,
        "elapsed": 15,
        "sales_qty": 0,
        "gross_margin_pct": "-3.40",
    }
    assert r.tracking(data, 30)["sales"] == 0
    assert r.tracking(data, 30)["margin"] == "-3.40"
    assert r.tracking(data, 60)["sales"] is None and r.tracking(data, 180)["sales"] is None
    assert r.tracking(data, 30)["wfs"] == "0"
