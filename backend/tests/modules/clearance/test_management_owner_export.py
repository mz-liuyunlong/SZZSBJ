"""Keep clearance management export filters in sync with the visible owner."""

from app.modules.product_report_exports.export_rows import management, matches_management
from app.modules.product_report_exports.export_service import ClearanceFilters


def test_management_owner_filter_uses_displayed_value():
    row = {"display_owner_name": " 王一 ", "owner_ref": "uid-42"}
    assert management(row)["owner"] == "王一"
    assert matches_management(row, ClearanceFilters(owner_names=["王一", "李二"]))
    assert matches_management(row, ClearanceFilters(keyword="王一"))
    assert not matches_management(row, ClearanceFilters(owner_names=["uid-42"]))
    assert matches_management({"owner_ref": "uid-42"}, ClearanceFilters(owner_names=["uid-42"]))
    assert matches_management({"owner_ref": " "}, ClearanceFilters(owner_names=["未分配"]))
