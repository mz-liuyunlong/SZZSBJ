"""#511 policy tests with no connection or production identifiers."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.modules.iam.phase1_batch import inverse, logical
from app.modules.iam.phase1_plan import (
    FIRST,
    LABELS,
    PAGE,
    PREFIX,
    REQUIRED,
    TARGET,
    Blocked,
    Manifest,
    effective,
    proposal,
    public_diff,
)


@pytest.fixture()
def example():
    keys = [f"sample{x:02}" for x in range(15)]
    roles = {}
    for key, perms in REQUIRED.items():
        roles[key] = {
            "name": LABELS[key],
            "id": str(uuid4()),
            "version": 7,
            "system": key != "supervisor",
            "permissions": sorted(perms),
            "cash": [],
        }
    m = Manifest(
        template="rbac511-v1",
        environment="test",
        release="b" * 40,
        accounts=keys,
        expires=datetime.now(UTC) + timedelta(hours=1),
        database="sample_test",
        roles={key: {"id": row["id"], "key": key} for key, row in roles.items()},
    )
    users = {
        "42": {
            "roles": ["finance", "operations"],
            "active": True,
            "super": False,
            "cash": [],
            "deny": False,
        }
    }
    return m, {"roles": roles, "users": users, "active_accounts": keys.copy()}


def test_matrix_and_inverse(example):
    manifest, state = example
    before = deepcopy(state)
    target, delta = proposal(manifest, state)
    assert before == state
    assert sum(len(d["cash"]) for d in delta.values()) == 45
    assert sum(len(d["permissions"]) for d in delta.values()) == 30
    assert set(target["roles"][FIRST]["permissions"]) == {
        PAGE,
        PREFIX + "imports-view",
        PREFIX + "review1",
        PREFIX + "reject1",
    }
    assert not (TARGET["finance"] & {PREFIX + "review1", PREFIX + "review2", PREFIX + "sync"})
    report = public_diff(state, target)
    assert report[0]["cash_after"] == 15 and len(report[0]["added"]) == 16
    assert logical(inverse(target, delta)) == logical(before)


def test_existing_grant_and_scope_are_not_removed(example):
    m, state = example
    r = state["roles"]["finance"]
    r["permissions"] = sorted(r["permissions"] + [PREFIX + "import", "other:legacy"])
    r["cash"] = [m.accounts[0]]
    target, delta = proposal(m, state)
    assert PREFIX + "import" not in delta["finance"]["permissions"]
    assert len(delta["finance"]["cash"]) == 14
    assert "other:legacy" in target["roles"]["finance"]["permissions"]
    assert logical(inverse(target, delta)) == logical(state)


@pytest.mark.parametrize(
    "fault",
    [
        "wildcard",
        "duplicate",
        "inactive",
        "different",
        "collision",
        "wrong_id",
        "missing_page",
        "personal",
        "denial",
        "sync",
        "extra_role",
    ],
)
def test_block_drift(example, fault):
    m, state = example
    user = state["users"]["42"]
    finance = state["roles"]["finance"]
    if fault == "wildcard":
        finance["cash"] = ["*"]
    if fault == "duplicate":
        m.accounts[0] = m.accounts[1]
    if fault == "inactive":
        state["active_accounts"].pop()
    if fault == "different":
        state["active_accounts"][-1] = "replacement"
    if fault == "collision":
        finance["name"] = LABELS[FIRST]
    if fault == "wrong_id":
        m.roles["finance"].id = uuid4()
    if fault == "missing_page":
        finance["permissions"] = []
    if fault == "personal":
        user["cash"] = [m.accounts[1]]
    if fault == "denial":
        user["deny"] = True
    if fault == "sync":
        finance["permissions"].append(PREFIX + "sync")
    if fault == "extra_role":
        m.roles["extra"] = m.roles["finance"]
    with pytest.raises(Blocked):
        proposal(m, state)


def test_personal_precedence_and_super(example):
    m, state = example
    target, _ = proposal(m, state)
    user = target["users"]["42"]
    user["cash"] = [m.accounts[1]]
    assert effective(target, "42")["accounts"] == user["cash"]
    user["deny"] = True
    assert effective(target, "42")["accounts"] == []
    user["super"] = True
    assert effective(target, "42") == {"permissions": ["*"], "accounts": ["*"]}


def test_no_arbitrary_manifest_grants(example):
    m, _ = example
    with pytest.raises(ValidationError):
        Manifest.model_validate({**m.model_dump(), "permissions": ["*"]})


def test_v2_reports_only_actual_losses_and_splits_new_grants():
    from app.modules.iam.phase1_access import ACTION, BILLING, PROFIT, WFS, lost, sections

    old = [ACTION + "adjust"]
    assert lost(old, old + [ACTION + "period-confirm"]) == [ACTION + "check-verify"]
    assert sections([BILLING, PROFIT, WFS, PAGE]) == dict(
        original=[PAGE], wfs=[WFS], ads=sorted([BILLING, PROFIT])
    )
