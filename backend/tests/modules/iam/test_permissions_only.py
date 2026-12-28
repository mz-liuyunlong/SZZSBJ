"""Exercise the actual FastAPI dependencies without invoking providers or queues."""

from inspect import getclosurevars
from unittest.mock import MagicMock

import pytest

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.ai_runtime import keyword_routes, listing_routes
from app.modules.iam.global_access import require_global_access
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.keyword_planning import (
    analysis_routes,
    governance_routes,
    library_routes,
    source_routes,
)
from app.modules.pmc_wfs import pending_router

PAGE = "page:ai-center:keyword-launch:view"
PREFIX = "action:ai-center:keyword-launch:"
WRITES = {
    "upload_keyword_xlsx": "upload",
    "create_analysis": "analyze",
    "confirm_walmart_source": "confirm-walmart",
    "import_asin_source": "import-asin",
    "update_library_translation": "translate",
    "add_manual_words": "add-words",
    "draft": "listing-draft",
    "create_keyword_ai_job": "job-create",
    "cancel_keyword_ai_job": "job-cancel",
    "retry_keyword_ai_job": "job-retry",
    "create_scoring_rule_set": "ruleset-create",
    "create_draft": "draft-create",
    "save_draft": "draft-edit",
    "retire_rule": "retire",
    "submit_decision": "submit",
    "review_decision": "review",
    "publish_rule": "publish",
}


def actor(*keys):
    return Principal("123", frozenset(keys))


def denied(fn, *args):
    with pytest.raises(ApiError) as exc:
        fn(*args)
    assert exc.value.status_code == 403


@pytest.mark.parametrize("name,action", WRITES.items())
def test_keyword_route(name, action, monkeypatch):
    routes = [
        r
        for module in (
            analysis_routes,
            source_routes,
            library_routes,
            governance_routes,
            keyword_routes,
            listing_routes,
        )
        for r in module.router.routes
        if r.endpoint.__name__ == name
    ]
    (route,) = routes
    (auth,) = [
        d.call for d in route.dependant.dependencies if "require_capability" in d.call.__qualname__
    ]
    key = (
        "action:ai-center:keyword-rules:" if action in ("submit", "review", "publish") else PREFIX
    ) + action
    assert getclosurevars(auth).nonlocals["actions"] == (key,)
    for value in ("0", "1"):
        monkeypatch.setenv("KEYWORD_V11_WRITE_ENABLED", value)
        denied(auth, actor(PAGE, PREFIX + "manage"))
        denied(auth, actor(key))
        denied(auth, Principal("admin"))
        user = actor(PAGE, key)
        assert auth(user) == user
        assert auth(Principal("1", is_super_admin=True)).is_super_admin


def test_no_cross_role_or_personal_scope_escalation(monkeypatch):
    check = require_global_access("page", action="export")
    session = MagicMock()
    session.scalar.return_value = None
    user = actor("page", "export")
    monkeypatch.setattr(RbacRepository, "resolve_user_data_scope", lambda *a, **k: {"*"})
    denied(check, user, session)
    session.scalar.return_value = 1
    assert check(user, session) == user
    denied(check, actor("page"), session)
    denied(check, actor("export"), session)
    monkeypatch.setattr(RbacRepository, "resolve_user_data_scope", lambda *a, **k: set())
    denied(check, user, session)
    assert check(actor("*"), session) == actor("*")


@pytest.mark.usefixtures("pmc_creation_test_settings")
def test_pmc_no_effect_without_specific_permission():
    service = MagicMock()
    body = MagicMock(shipment_count=2)
    user = actor(pending_router.VIEW_PERMISSION, pending_router.CREATE_PERMISSION)
    denied(pending_router.confirm, None, body, service, user, None)
    for action in ("retry", "reconcile", "labels"):
        denied(pending_router.recover, None, None, MagicMock(action=action), service, user, None)
    assert not service.mock_calls
