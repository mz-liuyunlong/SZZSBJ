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


def n12(example):
    from app.modules.ads_billing.schemas import ADVERTISERS
    from app.modules.iam.phase1_access import Assignment, members

    m, state = example
    m.template = "rbac511-v2.1"
    m.accounts = [*m.accounts, "sample15", "sample16"]
    state["active_accounts"] = sorted(m.accounts)
    mapping = {"ads:" + k: str(n) for n, k in enumerate(ADVERTISERS, 1)}
    state.update(stores=list(mapping.values()), sources=["primary", *mapping], ads=mapping)
    for item in [*state["roles"].values(), *state["users"].values()]:
        item.update(store=[], source_account=[], blocked=[])
    pages = sorted(
        {p for r in state["roles"].values() for p in r["permissions"] if p.startswith("page:")}
    )
    m.assignments = {
        k: Assignment(
            members=members(state, k),
            wfs=True,
            stores=state["stores"],
            ads="none" if k == FIRST else "reconcile",
            billing={} if k == FIRST else mapping,
            shared_pages=pages,
        )
        for k in ("finance", "supervisor", FIRST)
    }
    return m, state


def test_n12_simulation_cannot_authorize_shared_wildcard(example):
    from app.modules.iam.phase1_access import impact

    m, state = n12(example)
    state["roles"]["finance"]["source_account"] = ["*"]
    snapshot = deepcopy(state)
    report = impact(m, state)
    assert report and report[0]["scope"]["source_account"]["role_excess"]
    assert state == snapshot
    with pytest.raises(Blocked, match="role-excess-source_account"):
        proposal(m, state)


def test_n12_drift_and_denials(example):
    m, state = n12(example)
    target, delta = proposal(m, state)
    assert sum(len(v["cash"]) for v in delta.values()) == 51
    for accounts in [m.accounts + ["extra"], m.accounts[:-1] + ["replaced"], m.accounts[:-1]]:
        with pytest.raises(Blocked, match="account-drift"):
            proposal(m, dict(state, active_accounts=accounts))
    uid = next(uid for uid, u in state["users"].items() if "finance" in u["roles"])
    u = state["users"][uid]
    u["blocked"] = ["store"]
    with pytest.raises(Blocked, match="store-override"):
        proposal(m, state)
    u["blocked"] = []
    u["source_account"] = ["*"]
    with pytest.raises(Blocked, match="source-override"):
        proposal(m, state)
    u["source_account"] = []
    state["users"]["new"] = {**u, "active": False}
    with pytest.raises(Blocked, match="member-drift"):
        proposal(m, state)


def test_listing_binding_is_not_delivery_authorization(monkeypatch):
    from types import SimpleNamespace

    from app.modules.iam.phase1_snapshot import listing_delivery
    from app.modules.notification_rules import studio_privacy

    spec = {"k": "products_listing_management", "to": ["ou_PRIVATE", "webhook:PRIVATE"]}
    row = {"spec": spec, "status": "运行中", "version": 2, "rule_id": "PRIVATE"}
    db = SimpleNamespace(execute=lambda *_: SimpleNamespace(mappings=lambda: [row]))
    for match, expected in [(None, "unverified-recipient"), ((1, 1, 0), "row-check-required")]:
        monkeypatch.setattr(studio_privacy, "identity", lambda *_args, match=match: match)
        report = listing_delivery(db)
        assert [v["reason"] for v in report] == [expected, "business-channel-blocked"]
        assert "PRIVATE" not in str(report)


def test_isolated_finance_stores_preserve_mixed_roles(example):
    from app.modules.iam.phase1_access import impact, scope

    m, state = n12(example)
    m.template = "rbac511-v2.2"
    for row in [*state["roles"].values(), *state["users"].values()]:
        row["finance_store"] = []
    with pytest.raises(Blocked, match="mixed-baseline"):
        proposal(m, state)
    for k in ("finance", "operations"):
        state["roles"][k]["source_account"] = ["*"]
    state["sources"].append("woo:sample")
    snapshot = deepcopy(state)
    view = impact(m, state)[0]["scope"]
    assert not view["store"]["changed"] and not view["source_account"]["changed"]
    assert len(view["finance_store"]["proposed_effective"]) == 8
    target, _ = proposal(m, state)
    assert state == snapshot
    assert scope(target, "42", "store") == []
    assert scope(target, "42", "source_account") == ["*"]
    assert scope(target, "42", "finance_store") == sorted(state["stores"])
    state["users"]["42"]["blocked"] = ["store"]
    with pytest.raises(Blocked, match="store-override"):
        proposal(m, state)


@pytest.mark.parametrize(
    "mode,matched,expected", [("plan", True, 0), ("verify", True, 0), ("verify", False, 3)]
)
def test_grants_only_cli_preserves_finance_verification(
    monkeypatch, tmp_path, example, mode, matched, expected
):
    import sys
    from unittest.mock import MagicMock

    from app.modules.iam import phase1_cli as cli

    m, _ = n12(example)
    m.template = "rbac511-v2.2"
    path = tmp_path / "manifest.json"
    path.write_text(m.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["grant", mode, "--manifest", str(path), "--batch", "RBAC511-test"]
    )
    monkeypatch.setattr(cli, "get_database_url", lambda: "unused")
    monkeypatch.setattr(cli, "create_engine", MagicMock())
    monkeypatch.setattr(
        cli, "run", lambda *_: {"finance": {"uncovered": 124}, "finance_matches": matched}
    )
    assert cli.main() == expected


@pytest.mark.parametrize("mode", ["apply", "rollback"])
def test_grant_cli_prompts_once(monkeypatch, tmp_path, example, mode, capsys):
    import sys
    from unittest.mock import MagicMock

    from app.modules.iam import phase1_cli as cli

    m, _ = n12(example)
    m.template = "rbac511-v2.2"
    path = tmp_path / "manifest.json"
    path.write_text(m.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["grant", mode, "--manifest", str(path), "--batch", "RBAC511-test"]
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    proof = f"{mode}:RBAC511-test:approved"
    monkeypatch.setattr("builtins.input", lambda _: proof)
    prompt = MagicMock(return_value="synthetic-secret")
    monkeypatch.setattr(cli, "getpass", prompt)
    monkeypatch.setattr(cli, "get_database_url", lambda: "unused")
    monkeypatch.setattr(cli, "create_engine", MagicMock())
    run = MagicMock(return_value={"verified": True})
    monkeypatch.setattr(cli, "run", run)
    assert cli.main() == 0
    prompt.assert_called_once()
    approval = run.call_args.args[-1]
    assert approval == cli.GrantApproval("synthetic-secret", proof)
    assert approval.operator not in repr(approval) + capsys.readouterr().out
