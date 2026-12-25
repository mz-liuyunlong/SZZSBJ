import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.clearance.router import router


@pytest.mark.parametrize(
    ("endpoint", "parameter", "key"),
    [
        ("apply", "principal", "action:products:clearance-center:request"),
        ("cancel", "principal", "action:products:clearance-center:cancel"),
        ("complete", "principal", "action:products:clearance-center:complete"),
        ("recalculate", "principal", "action:products:clearance-center:recalculate"),
        ("reconcile", "principal", "action:products:clearance-center:reconcile"),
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
