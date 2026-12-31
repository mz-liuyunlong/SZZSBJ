from app.core.auth import Principal
from app.core.permissions import has_permission, is_approval_admin
from app.modules.iam.permission_catalog_v2 import LEGACY_PERMISSION_MAPPINGS, PERMISSION_DEFINITIONS

PAGE = "page:data-center:approval-workspace:view"
VIEW_ALL = "action:data-center:approval-workspace:view-all"


def test_view_all_is_an_explicit_approval_workspace_action():
    (item,) = (p for p in PERMISSION_DEFINITIONS if p.permission_key == VIEW_ALL)
    assert item.permission_type == "action"
    assert item.page_key == "data_center_approval_workspace"
    assert item.name == "查看全部审批单"
    assert item.risk_level == "high"
    assert not any(VIEW_ALL in grants for grants in LEGACY_PERMISSION_MAPPINGS.values())


def test_view_all_is_separate_from_page_and_decision_permissions():
    assert not has_permission(Principal("1", frozenset({PAGE})), VIEW_ALL)
    assert not has_permission(Principal("2", frozenset({VIEW_ALL})), PAGE)
    viewer = Principal("3", frozenset({PAGE, VIEW_ALL}))
    assert has_permission(viewer, VIEW_ALL)
    assert not is_approval_admin(viewer)
    assert not has_permission(viewer, "action:warehouse:wfs-fee-alert:archive-review")
    assert not has_permission(viewer, "action:products:clearance-center:review")
    assert not has_permission(viewer, "action:products:new-product-analysis:review")
