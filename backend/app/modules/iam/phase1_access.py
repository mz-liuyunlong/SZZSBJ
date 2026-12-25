"""M1-M7: explicit recipient and shared-scope bounds. No identity-based runtime policy."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

WFS = "page:finance:wfs-fees:view"
AMOUNT = "field:finance:wfs-fees:amount"
ACTION = "action:finance:wfs-fees:"
BILLING = "page:ads:billing:view"
PROFIT = "page:finance:settlement-profit:view"
FIRST_KEY = "finance_review_1"
DUTIES = {
    "finance": {"amount-edit", "period-confirm"},
    FIRST_KEY: {"review1"},
    "supervisor": {"review2"},
}
SPLIT = {
    "adjust": ["check-verify", "period-confirm"],
    "amount-edit": ["amount-revoke"],
    "review1": ["review1-revert"],
    "review2": ["review2-revert"],
}
NEW = {ACTION + k for group in SPLIT.values() for k in group}
TYPES = ("store", "source_account")
BATCH_TYPES = (*TYPES, "finance_store")


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    members: str = Field(pattern=r"^[a-f0-9]{64}$")
    wfs: bool = Field(strict=True)
    ads: Literal["none", "billing", "reconcile"]
    stores: list[str] = Field(min_length=1, max_length=100)
    # Complete ADS source -> store mapping, not a Cartesian product.
    billing: dict[str, str]
    shared_pages: list[str]
    retained: list[str] = Field(default_factory=list)


def members(state, key):
    from .phase1_plan import digest

    return digest(sorted(uid for uid, u in state["users"].items() if key in u["roles"]))


def scope(state, uid, kind):
    u = state["users"][uid]
    if u["super"]:
        return ["*"]
    if kind == "finance_store":
        stores = {v for k in u["roles"] for v in state["roles"][k].get(kind, [])}
        if not stores:
            return scope(state, uid, "store")
        if "store" in u["blocked"]:
            return []
        personal = set(u["store"])
        return sorted(stores if not personal or "*" in personal else stores & personal)
    if kind in u["blocked"]:
        return []
    return sorted(set(u[kind]) or {v for k in u["roles"] for v in state["roles"][k][kind]})


def sections(keys):
    result = {"original": [], "wfs": [], "ads": []}
    for key in sorted(keys):
        group = (
            "wfs"
            if key.startswith(ACTION) or key in (WFS, AMOUNT)
            else ("ads" if key in (BILLING, PROFIT) else "original")
        )
        result[group].append(key)
    return result


def lost(keys, after=None):
    retained = keys if after is None else after
    return sorted(
        ACTION + y
        for x, group in SPLIT.items()
        if ACTION + x in keys
        for y in group
        if ACTION + y not in retained
    )


def extend(m, state, target, delta):
    from .phase1_plan import effective, require

    require(m.assignments and set(m.assignments) <= set(DUTIES), "missing-assignments")
    from app.modules.ads_billing.schemas import ADVERTISERS

    mapping = {"ads:" + code: state["ads"].get("ads:" + code) for code in ADVERTISERS}
    require(
        set(m.assignments) == set(DUTIES)
        and None not in mapping.values()
        and len(set(mapping.values())) == 8,
        "eight-store-roster",
    )
    target["roles"][FIRST_KEY].update(store=[], source_account=[])
    isolated = m.template == "rbac511-v2.2"
    if isolated:
        require(
            not any(r.get("finance_store") for r in state["roles"].values()),
            "existing-finance-scope",
        )
        target["roles"][FIRST_KEY]["finance_store"] = []
    affected = {}
    for slot, entry in m.assignments.items():
        key = FIRST_KEY if slot == FIRST_KEY else m.roles[slot].key
        require(entry.members == members(state, key), "member-drift")
        stores = set(entry.stores)
        require(
            len(stores) == len(entry.stores)
            and stores <= set(state["stores"])
            and all(v.isascii() and v.isdecimal() for v in stores),
            "invalid-stores",
        )
        require(
            len(entry.shared_pages) == len(set(entry.shared_pages))
            and all(
                p.startswith("page:")
                and "*" not in p
                and any(p in r["permissions"] for r in state["roles"].values())
                for p in entry.shared_pages
            ),
            "unknown-shared-page",
        )
        require(entry.wfs and stores == set(mapping.values()), "eight-store-roster")
        require(
            entry.ads == ("none" if slot == FIRST_KEY else "reconcile")
            and entry.billing == ({} if slot == FIRST_KEY else mapping),
            "billing-roster",
        )
        keys = set()
        sources = set()
        if entry.wfs:
            sources.add("primary")
            keys.update({WFS, AMOUNT, *(ACTION + a for a in DUTIES[slot])})
        if entry.ads == "none":
            require(not entry.billing, "unexpected-billing")
        else:
            require(
                slot != FIRST_KEY
                and entry.billing
                and set(entry.billing.values()) <= stores
                and all(state["ads"].get(k) == v for k, v in entry.billing.items()),
                "billing-mapping",
            )
            keys.add(BILLING)
            sources.update(entry.billing)
            if entry.ads == "reconcile":
                keys.add(PROFIT)
                sources.add("primary")
        require(sources <= set(state["sources"]), "unknown-source")
        r = target["roles"][key]
        changes = delta[key]
        old = state["roles"].get(key)
        # Retention is evidence of an existing finance grant, never a grant source.
        retained = set(entry.retained)
        require(
            len(retained) == len(entry.retained)
            and retained
            <= ({ACTION + x for x in ("adjust", "sync", "import")} if slot == "finance" else set())
            and retained <= set(r["permissions"]),
            "unapproved-retention",
        )
        require(
            {p for p in r["permissions"] if p.startswith(ACTION)} - keys == retained,
            "mixed-wfs-actions",
        )
        changes["permissions"] = sorted(
            set(changes["permissions"]) | (keys - set(r["permissions"]))
        )
        r["permissions"] = sorted(keys | set(r["permissions"]))
        if isolated and slot == "finance":
            # Only preserve a pre-existing wildcard. Never add one, or change the
            # source set of the mixed finance/operations user.
            require(set(r["source_account"]) == {"*"} and not r["store"], "mixed-baseline")
            sources = {"*"}
        elif isolated:
            require(
                not any(key in u["roles"] for u in state["users"].values()), "review-role-in-use"
            )
        for kind, values in (
            ("finance_store" if isolated else "store", stores),
            ("source_account", sources),
        ):
            r.setdefault(kind, [])
            if values:
                require(set(r[kind]) <= values, "role-excess-" + kind)
            changes[kind] = sorted(values - set(r[kind]))
            r[kind] = sorted(set(r[kind]) | values)
        if old and any(changes.values()):
            r["version"] = old["version"] + 1
        for uid, u in state["users"].items():
            if key not in u["roles"]:
                continue
            require(uid not in affected and not u["super"], "mixed-duties")
            affected[uid] = (entry, keys | retained, stores, sources)
    for uid, (entry, keys, stores, sources) in affected.items():
        after = effective(target, uid)["permissions"]
        require(
            set(scope(target, uid, "finance_store" if isolated else "store")) == stores,
            "store-override",
        )
        if isolated:
            require(
                all(scope(target, uid, t) == scope(state, uid, t) for t in TYPES),
                "shared-scope-change",
            )
            require(
                not state["users"][uid]["source_account"] and not state["users"][uid]["store"],
                "personal-scope-conflict",
            )
        if sources:
            require(set(scope(target, uid, "source_account")) == sources, "source-override")
        if entry.wfs:
            require(
                not any(p.startswith(ACTION) and p not in keys for p in after), "mixed-wfs-actions"
            )
        if entry.ads == "none":
            require(
                BILLING not in after
                or not any(delta.get(k, {}).get("store") for k in state["users"][uid]["roles"]),
                "unapproved-ads",
            )
        if entry.ads == "billing":
            require(PROFIT not in after, "unapproved-profit")
        if any(scope(target, uid, t) != scope(state, uid, t) for t in TYPES):
            pages = {p for p in after if p.startswith("page:")} - keys
            require(
                pages <= set(entry.shared_pages) and "*" not in entry.shared_pages,
                "shared-page-expansion",
            )


def impact(m, state):
    """Read-only simulation, including users whose role scope blocks a real plan."""
    from .phase1_plan import digest, effective

    report = []
    for slot, entry in (m.assignments or {}).items():
        if slot not in m.roles:
            continue
        key = m.roles[slot].key
        if key not in state["roles"]:
            continue
        candidate = {"store": set(entry.stores), "source_account": set(entry.billing) | {"primary"}}
        for uid, u in state["users"].items():
            if key not in u["roles"]:
                continue
            grants = effective(state, uid)["permissions"]
            pages = sorted(p for p in grants if p.startswith("page:"))
            scopes = {}
            isolated = m.template == "rbac511-v2.2"
            if isolated:
                candidate = {kind: set(scope(state, uid, kind)) for kind in TYPES}
                candidate["finance_store"] = set(entry.stores)
            for kind, values in candidate.items():
                before = set(scope(state, uid, kind))
                after = before if u["super"] else (set() if kind in u["blocked"] else values)
                if isolated and kind == "finance_store":
                    if "store" in u["blocked"]:
                        after = set()
                    elif u["store"] and "*" not in u["store"]:
                        after = after.intersection(u["store"])
                scopes[kind] = {
                    "role_excess": bool(set(state["roles"][key].get(kind, [])) - values),
                    "personal": bool(u.get(kind)),
                    "denied": kind in u["blocked"],
                    "before": sorted(digest(v)[:12] for v in before),
                    ("proposed_effective" if isolated else "proposed_personal"): sorted(
                        digest(v)[:12] for v in after
                    ),
                    "changed": before != after,
                }
            report.append(
                {
                    "subject": digest(uid)[:12],
                    "slot": slot,
                    "active": u["active"],
                    "scope": scopes,
                    "pages": pages,
                    "unapproved_pages": []
                    if isolated
                    else sorted(set(pages) - set(entry.shared_pages) - {WFS, PROFIT, BILLING}),
                    "actions_by_page": {
                        p: sorted(a for a in grants if a.startswith("action:" + p[5:-4]))
                        for p in pages
                    },
                    "retained": sorted(set(grants) & set(entry.retained)),
                    "full_pull": not isolated
                    and "*" in candidate["store"]
                    and "*" in candidate["source_account"],
                }
            )
    return report
