import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.business_connectors.router import router


@pytest.mark.parametrize(
    ("endpoint", "parameter", "key"),
    [
        ("list_connectors", "_", "page:settings:business-config:view"),
        ("list_routes", "_", "page:settings:business-config:view"),
        ("list_templates", "_", "page:settings:business-config:view"),
        ("usage_summary", "_", "page:settings:business-config:view"),
    ],
)
def test_route_grant(endpoint, parameter, key):
    route = next(r for r in router.routes if r.endpoint.__name__ == endpoint)
    check = next(d.call for d in route.dependant.dependencies if d.name == parameter)
    principal = Principal("1", frozenset({key}))
    assert check(principal) == principal
    for wrong in (
        "page:settings:fee-rules:view",
        "page:data-center:task-center:view",
        "page:products:clearance-center:view",
    ):
        with pytest.raises(ApiError):
            check(Principal("1", frozenset({wrong})))


@pytest.mark.parametrize(
    ("endpoint", "action"),
    [
        ("create_connector", "connector-edit"),
        ("update_connector", "connector-edit"),
        ("disable_connector", "connector-edit"),
        ("test_connector", "connector-test"),
        ("list_deliveries", "notice-deliveries"),
        ("list_audit", "connector-audit"),
        ("ai_usage_rows", "ai-usage"),
        ("save_route", "route-edit"),
        ("save_template", "template-edit"),
        ("enqueue_notification", "notice-dispatch"),
        ("dispatch_notifications", "notice-dispatch"),
        ("ai_generate", "ai-generate"),
    ],
)
def test_delegate_one_business_action(endpoint, action):
    page = "page:settings:business-config:view"
    perm = "action:settings:business-config:" + action
    route = next(r for r in router.routes if r.endpoint.__name__ == endpoint)
    check = next(d.call for d in route.dependant.dependencies if d.name in {"principal", "_"})
    p = Principal("1", frozenset({page, perm}))
    assert check(p) == p
    for keys in [{page}, {perm}, {page, "action:settings:business-config:notice-edit"}]:
        with pytest.raises(ApiError) as denied:
            check(Principal("1", frozenset(keys)))
        assert denied.value.status_code == 403
