import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.walmart_remote.router import router


@pytest.mark.parametrize(
    ("endpoint", "parameter", "key"),
    [
        ("create_job", "principal", "action:data-center:walmart-remote:create"),
        ("request_remote_recovery", "principal", "action:data-center:walmart-remote:recover"),
        ("list_jobs", "principal", "page:data-center:walmart-remote:view"),
    ],
)
def test_route_grant(endpoint, parameter, key):
    route = next(r for r in router.routes if r.endpoint.__name__ == endpoint)
    check = next(d.call for d in route.dependant.dependencies if d.name == parameter)
    principal = Principal("1", frozenset({key}))
    assert check(principal) == principal
    assert check(Principal("2", frozenset({"*"})))
    for wrong in (
        "page:settings:fee-rules:view",
        "page:data-center:task-center:view",
        "page:products:clearance-center:view",
    ):
        with pytest.raises(ApiError):
            check(Principal("1", frozenset({wrong})))


def test_missing_archive_never_dispatches(monkeypatch):
    from unittest.mock import Mock

    from app.modules.walmart_remote.router import create_job

    monkeypatch.delenv("SZZSBJ_WALMART_REMOTE_ARCHIVE_ROOT", raising=False)
    db = Mock()
    with pytest.raises(ApiError, match="REMOTE_ARCHIVE_INVALID"):
        create_job(Mock(), Mock(), db, Principal("2", frozenset({"*"})), frozenset({"test"}))
    assert not db.mock_calls
