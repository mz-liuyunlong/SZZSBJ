"""Approved D1–D14 release manifest. No role names in runtime authorization."""

import json
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.modules.finance_cashflow.access import PAGE, PREFIX

from . import phase1_access as access

FIRST = "finance_review_1"
NEW_ROLE = "财务初审"
LABELS = {
    "finance": "财务",
    "supervisor": "财务主管",
    "operations": "运营",
    "admin": "管理员",
    FIRST: NEW_ROLE,
}
JOURNAL = {"finance", "supervisor", FIRST}
LISTING = "action:products:listing-management:manage-followups"
CLEARANCE = "action:products:clearance-center:"
TASK = "action:data-center:task-center:handle-anomaly"
PAGES = {"page:products:listing-management:view", "page:products:clearance-center:view"}
REQUIRED = {
    "finance": {PAGE},
    "supervisor": {PAGE},
    "admin": PAGES | {"page:data-center:task-center:view"},
    "operations": PAGES,
}
TARGET = {
    "finance": {
        PREFIX + x
        for x in (
            "imports-view import manual-entry edit-text edit-category set-cny "
            "confirm-fee attach detach split unsplit pair unpair"
        ).split()
    },
    "supervisor": {
        PREFIX + x for x in "imports-view review2 reject2 close-alert reopen-alert".split()
    },
    FIRST: {PAGE, PREFIX + "imports-view", PREFIX + "review1", PREFIX + "reject1"},
    "operations": {LISTING, CLEARANCE + "request", CLEARANCE + "cancel"},
    "admin": {
        LISTING,
        TASK,
        CLEARANCE + "cancel",
        CLEARANCE + "reconcile",
        CLEARANCE + "recalculate",
    },
}
NEW_ACTIONS = set.union(*TARGET.values()) - {PAGE, CLEARANCE + "request"} | {
    PREFIX + "sync",
    PREFIX + "sync-status",
    "action:data-center:walmart-remote:create",
    "action:data-center:walmart-remote:recover",
}
BASE = "20261224_0139_ads_evidence"
HEAD = "20261225_0147_restore_actions"


class Blocked(Exception):
    """Safe diagnostic code suitable for the release console."""


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def digest(obj):
    return sha256(
        json.dumps(obj, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-z0-9:_-]{1,64}$")
    id: UUID


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: Literal["rbac511-v1", "rbac511-v2", "rbac511-v2.1", "rbac511-v2.2"]
    assignments: dict[str, access.Assignment] | None = None
    environment: Literal["test", "local", "dev", "staging", "production"]
    database: str
    release: str = Field(pattern=r"^[0-9a-f]{40}$")
    forecast: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expires: AwareDatetime
    roles: dict[str, Binding]
    accounts: list[str] = Field(min_length=15, max_length=17)


def effective(state, uid):
    u = state["users"][uid]
    if u["super"]:
        return {"permissions": ["*"], "accounts": ["*"]}
    perms = set()
    accounts = set()
    for key in u["roles"]:
        role = state["roles"][key]
        perms.update(role["permissions"])
        accounts.update(role["cash"])
    return {
        "permissions": sorted(perms),
        "accounts": [] if u["deny"] else sorted(u["cash"] or accounts),
    }


def public_diff(before, after):
    result = []
    for uid, u in before["users"].items():
        old = effective(before, uid)
        new = effective(after, uid)
        result.append(
            {
                "subject": digest(uid)[:12],
                "active": u["active"],
                "super": u["super"],
                "roles": u["roles"],
                "before": old["permissions"],
                "after": new["permissions"],
                "added": sorted(set(new["permissions"]) - set(old["permissions"])),
                **(
                    {
                        "scope_diff": {
                            k: {
                                "before": [digest(x)[:12] for x in access.scope(before, uid, k)],
                                "after": [digest(x)[:12] for x in access.scope(after, uid, k)],
                            }
                            for k in access.TYPES
                        },
                        **(
                            {
                                "finance_store_after": [
                                    digest(v)[:12]
                                    for v in access.scope(after, uid, "finance_store")
                                ]
                            }
                            if "finance_store" in u
                            else {}
                        ),
                        "denied": u["blocked"],
                        "lost": access.lost(old["permissions"], new["permissions"]),
                        "add_by_module": access.sections(
                            set(new["permissions"]) - set(old["permissions"])
                        ),
                        "shared_pages_changed": sorted(
                            p
                            for p in new["permissions"]
                            if p.startswith("page:")
                            and p in old["permissions"]
                            and any(
                                access.scope(before, uid, t) != access.scope(after, uid, t)
                                for t in access.TYPES
                            )
                        ),
                    }
                    if "blocked" in u
                    else {}
                ),
                "cash_before": len(old["accounts"]),
                "cash_after": len(new["accounts"]),
                "coverage": "denied" if u["deny"] else "personal" if u["cash"] else "inherited",
                "cross_module": sorted(
                    p
                    for p in new["permissions"]
                    if p.startswith(("action:products:", "action:data-center:"))
                    and PAGE in new["permissions"]
                ),
            }
        )
    return result


def proposal(m, state):
    require(len({b.id for b in m.roles.values()}) == 4, "duplicate-role")
    require(set(m.roles) == set(REQUIRED), "bindings")
    require(
        len(m.accounts)
        == len(set(m.accounts))
        == (17 if m.template in {"rbac511-v2.1", "rbac511-v2.2"} else 15)
        and "*" not in m.accounts
        and all(m.accounts),
        "account-list",
    )
    require(sorted(m.accounts) == state["active_accounts"], "account-drift")
    roles = state["roles"]
    require(
        FIRST not in roles and all(r["name"] != NEW_ROLE for r in roles.values()),
        "new-role-conflict",
    )
    expected = deepcopy(state)
    expected["roles"][FIRST] = {
        "id": None,
        "name": NEW_ROLE,
        "description_digest": digest("日记账初审与驳回"),
        "system": False,
        "version": 1,
        "permissions": [],
        "cash": [],
    }
    delta = {}
    for slot, actions in TARGET.items():
        key = FIRST if slot == FIRST else m.roles[slot].key
        require(key in expected["roles"], "missing-role")
        r = expected["roles"][key]
        if slot != FIRST:
            require(
                (not r["system"] if slot == "supervisor" else key == slot and r["system"])
                and r["id"] == str(m.roles[slot].id)
                and r["name"] == LABELS[slot],
                "role-identity",
            )
            require(REQUIRED[slot].issubset(r["permissions"]), "missing-page")
        cash = set(m.accounts) if slot in JOURNAL else set()
        if cash:
            require(set(r["cash"]) <= cash, "excess-scope")
        add = sorted(actions - set(r["permissions"]))
        scope = sorted(cash - set(r["cash"]))
        delta[key] = {"permissions": add, "cash": scope}
        r["permissions"] = sorted(r["permissions"] + add)
        r["cash"] = sorted(r["cash"] + scope)
        if slot != FIRST and (add or scope):
            r["version"] += 1
    for uid, u in state["users"].items():
        if not u["active"] or u["super"]:
            continue
        resolved = effective(expected, uid)
        keys = set(resolved["permissions"])
        require("*" not in keys, "wildcard-grant")
        require(not ({PREFIX + "sync", PREFIX + "sync-status"} & keys), "sync-grant")
        if PAGE in keys:
            require(
                bool(resolved["accounts"]) and set(resolved["accounts"]) <= set(m.accounts),
                "cash-override",
            )
        if set(u["roles"]) & {m.roles[k].key for k in ("finance", "supervisor")}:
            require(set(resolved["accounts"]) == set(m.accounts), "personal-override")
        if PAGE not in effective(state, uid)["permissions"]:
            require(PAGE not in keys, "unexpected-journal-reader")
    if m.template != "rbac511-v1":
        access.extend(m, state, expected, delta)
    return expected, delta
