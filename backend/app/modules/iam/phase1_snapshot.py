"""Consistent authorization projection and read-only finance checks for #511."""

from collections import Counter

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.modules.finance_cashflow import journal as j
from app.modules.finance_cashflow.models import FinanceCashLine, FinanceCashLineState
from app.modules.finance_cashflow.month_guard import closed_months
from app.modules.finance_cashflow.review_evidence import evidence, receipts_for, validate_review

from .phase1_plan import BASE, HEAD, NEW_ACTIONS, REQUIRED, TARGET, digest, effective, require
from .rbac_repository import RbacRepository


def rows(s, sql):
    return [tuple(row) for row in s.execute(text(sql))]


def expand_scopes(s, roles, users, isolated=False):
    from app.modules.ads_billing.schemas import ADVERTISERS

    from .phase1_access import TYPES

    for r in roles.values():
        r.update(store=[], source_account=[])
        if isolated:
            r["finance_store"] = []
    for u in users.values():
        u.update(store=[], source_account=[], blocked=[])
        if isolated:
            u["finance_store"] = []
    for key, kind, v in rows(
        s,
        "select role_key,scope_type,scope_value from app_role_data_scopes "
        "join app_roles on role_id=id order by 1,2,3",
    ):
        if kind in TYPES or (isolated and kind == "finance_store"):
            roles[key][kind].append(v)
    for uid, kind, v in rows(
        s, "select user_id,scope_type,scope_value from app_user_data_scopes order by 1,2,3"
    ):
        if kind in TYPES:
            users[str(uid)][kind].append(v)
    for uid, kind in rows(
        s, "select user_id,scope_type from app_user_data_scope_denials order by 1,2"
    ):
        if kind in TYPES:
            users[str(uid)]["blocked"].append(kind)
    stores = rows(
        s,
        """select store_id,split_part(trim(store_name),'-',1)
        from dim_lingxing_stores where source_account_ref='primary' and
        (lower(platform_code)='walmart' or lower(platform_code_raw)='walmart'
         or lower(platform_name_raw) in ('walmart','沃尔玛')) order by 1,2""",
    )
    codes = Counter(k for _, k in stores)
    ids = Counter(v for v, _ in stores)
    return {
        "stores": sorted(v for v in ids if ids[v] == 1),
        "ads": {"ads:" + k: v for v, k in stores if k in ADVERTISERS and codes[k] == ids[v] == 1},
        "sources": sorted(RbacRepository(s).list_configured_source_account_refs()),
    }


def snapshot(s: Session, *, v2=False, legacy=False, isolated=False):
    from .phase1_access import ACTION, AMOUNT, BILLING, NEW, PROFIT, WFS

    version = s.execute(text("select version_num from alembic_version")).scalar_one()
    require(version in {BASE, HEAD} or (legacy and version == "20261224_0145_j01g"), "wrong-schema")
    if v2:
        require(
            s.scalar(
                text(
                    "select indisvalid and indisready from pg_index "
                    "where indexrelid=to_regclass('ix_ad_source_obs_blob_scope')"
                )
            ),
            "ads-index",
        )
    extra = NEW if v2 else set()
    if version == HEAD:
        extra = extra | RESTORED_ACTIONS
    keys = set.union(*TARGET.values(), *REQUIRED.values())
    if v2:
        keys.update(
            {
                WFS,
                AMOUNT,
                ACTION + "amount-edit",
                ACTION + "review1",
                ACTION + "review2",
                BILLING,
                PROFIT,
            }
        )
    if version == BASE:
        keys -= NEW_ACTIONS
    else:
        keys |= NEW_ACTIONS | extra
    require(
        set(RbacRepository(s).existing_permission_keys(keys)) == keys,
        "inactive-or-missing-permission",
    )
    roles = {
        key: {
            "id": str(rid),
            "name": name,
            "description_digest": digest(description),
            "version": v,
            "system": bool(system),
            "permissions": [],
            "cash": [],
        }
        for key, rid, name, v, system, description in rows(
            s,
            "select role_key,id,name,version,is_system,description from app_roles order by 1",
        )
    }
    for key, perm in rows(
        s,
        (
            "select role_key,permission_key from app_role_permissions join "
            "app_roles on role_id=id order by 1,2"
        ),
    ):
        roles[key]["permissions"].append(perm)
    for key, value in rows(
        s,
        (
            "select role_key,scope_value from app_role_data_scopes join "
            "app_roles on role_id=id where scope_type='cash_account' order by "
            "1,2"
        ),
    ):
        roles[key]["cash"].append(value)
    for role in roles.values():
        role["permissions"].sort()
        role["cash"].sort()
    users = {
        str(uid): {
            "active": bool(active),
            "super": bool(admin),
            "roles": [],
            "cash": [],
            "deny": False,
        }
        for uid, active, admin in rows(
            s, "select id,is_active,is_super_admin from app_users order by id"
        )
    }
    for uid, key in rows(
        s, "select user_id,role_key from app_user_roles join app_roles on role_id=id order by 1,2"
    ):
        users[str(uid)]["roles"].append(key)
    for uid, value in rows(
        s,
        (
            "select user_id,scope_value from app_user_data_scopes where "
            "scope_type='cash_account' order by 1,2"
        ),
    ):
        users[str(uid)]["cash"].append(value)
    for (uid,) in rows(
        s, "select user_id from app_user_data_scope_denials where scope_type='cash_account'"
    ):
        users[str(uid)]["deny"] = True
    accounts = rows(
        s,
        (
            "select "
            "account_key,kind,currency_code,is_active,display_name,entity,provider "
            "from dim_finance_cash_accounts order by 1"
        ),
    )
    catalog = rows(s, "select permission_key,is_active,risk_level from app_permissions order by 1")
    registered = {k for k, active, risk in catalog if k in RESTORED_ACTIONS}
    require(registered == (RESTORED_ACTIONS if version == HEAD else set()), "restore-catalog")
    require(
        all(active and risk == "high" for k, active, risk in catalog if k in RESTORED_ACTIONS),
        "restore-risk",
    )
    exclude = (
        "('cash_account','store','source_account','finance_store')"
        if isolated
        else "('cash_account','store','source_account')"
    )
    baseline = [
        [item for item in catalog if item[0] not in NEW_ACTIONS | extra | RESTORED_ACTIONS],
    ] + [
        rows(s, sql)
        for sql in (
            (
                "select role_id,scope_type,scope_value from app_role_data_scopes "
                + (
                    f"where scope_type not in {exclude} order by 1,2,3"
                    if v2
                    else "where scope_type<>'cash_account' order by 1,2,3"
                )
            ),
            "select user_id,scope_type,scope_value from app_user_data_scopes order by 1,2,3",
            "select user_id,scope_type from app_user_data_scope_denials order by 1,2",
            "select id,username from app_users order by id",
        )
    ]
    return {
        **(expand_scopes(s, roles, users, isolated) if v2 else {}),
        "schema": version,
        "catalog": digest(catalog),
        "roles": roles,
        "users": users,
        "preserved": digest(baseline),
        "account_source": digest(accounts),
        "active_accounts": sorted(r[0] for r in accounts if r[3]),
    }


def check_effective(s, state):
    repo = RbacRepository(s)
    for uid, u in state["users"].items():
        if u["super"]:
            continue
        expected = effective(state, uid)
        if "blocked" in u:
            from .phase1_access import TYPES, scope

            for kind in (*TYPES, "finance_store") if "finance_store" in u else TYPES:
                require(
                    sorted(repo.resolve_user_data_scope(user_id=int(uid), scope_type=kind))
                    == scope(state, uid, kind),
                    "shared-scope-mismatch",
                )
        require(
            sorted(repo.resolve_user_data_scope(user_id=int(uid), scope_type="cash_account"))
            == expected["accounts"],
            "scope-mismatch",
        )
        require(
            sorted(repo.permissions_for_roles(tuple(u["roles"]))) == expected["permissions"],
            "permission-mismatch",
        )


def finance(s, state, *, supplement=None):
    # Only the existing super admins are assigned to cover reviews in D5.
    reviewers = [uid for uid, u in state["users"].items() if u["active"] and u["super"]]
    stages = Counter()
    missing = 0
    unresolved = []
    lines = s.execute(
        select(FinanceCashLine, FinanceCashLineState.stage)
        .outerjoin(FinanceCashLineState, FinanceCashLine.line_uid == FinanceCashLineState.line_uid)
        .where(FinanceCashLine.voided_at.is_(None))
    ).all()
    closed = closed_months(s, {line.account_key for line, _ in lines})
    locked = 0
    for line, stage in lines:
        stages[stage or j.STAGE_TODO] += 1
        locked += int((line.account_key, line.business_date.replace(day=1)) in closed)
        if stage == j.STAGE_OK2:
            continue
        second = stage == j.STAGE_OK1
        need = 1 if second else 2
        try:
            uploaders, events = evidence(s, line, supplement=supplement)
        except ApiError:
            missing += 1
            unresolved.append(
                {
                    "line": digest(line.line_uid)[:16],
                    "account": digest(line.account_key)[:12],
                    "month": line.business_date.strftime("%Y-%m"),
                    "reason": "unverified-import",
                }
            )
            continue
        receipts = receipts_for(s, events)
        for uid in reviewers:
            try:
                validate_review(
                    uid,
                    j.KIND_REVIEW2_PASS if second else j.KIND_REVIEW1_PASS,
                    uploaders,
                    events,
                    receipts,
                )
            except ApiError:
                continue
            need -= 1
            if not need:
                break
        if need or (stage and not second and stage not in j.FIRST_PENDING):
            missing += 1
    # Never return amounts, event contents or account identifiers to the console.
    amounts = rows(
        s,
        (
            "select account_key,currency_code,count(*),sum(amount) from "
            "std_finance_cashflow_lines where voided_at is null group by 1,2 "
            "order by 1,2"
        ),
    )
    facts = rows(
        s,
        (
            "select "
            "l.line_uid,l.account_key,l.business_date,l.amount,l.currency_code, "
            "l.voided_at,st.stage,st.version,l.first_import_id,l.last_import_id "
            "from std_finance_cashflow_lines l left join "
            "manual_finance_cash_line_state st using(line_uid) order by 1"
        ),
    )
    history = rows(
        s, "select id,line_uid,kind,actor,created_at from evt_finance_cash_line_reviews order by id"
    )
    return {
        **({"wfs": wfs_evidence(s)} if "stores" in state else {}),
        **(
            {
                "unverified_imports": sorted(unresolved, key=lambda x: x["line"]),
                "import_evidence": digest(
                    rows(
                        s,
                        "select import_id,uploader,voided_at "
                        "from landing_finance_cashflow_imports order by import_id",
                    )
                    + rows(
                        s,
                        "select line_uid,import_id "
                        "from std_finance_cashflow_line_occurrences order by 1,2",
                    )
                ),
            }
            if "stores" in state
            else {}
        ),
        "active_lines": len(lines),
        "stages": dict(stages),
        "locked_months": len(closed),
        "locked_lines": locked,
        "uncovered": missing,
        "fingerprint": digest([amounts, facts, history, sorted(closed)]),
    }


def wfs_evidence(s):
    # Stable row fingerprints, never include fee amounts or operator details in CLI output.
    evidence = {}
    for table in (
        "fact_walmart_wfs_fee_lines",
        "manual_wfs_amount_versions",
        "manual_walmart_wfs_fee_adjustments",
        "mart_walmart_wfs_fee_checks",
        "cfg_wfs_period_review",
        "audit_wfs_period_actions",
    ):
        evidence[table] = digest(
            rows(s, f"select md5(to_jsonb(t)::text) from {table} t order by 1")
        )
    return evidence


def listing_delivery(s):
    """Inventory only. Never fetch a directory, scan metrics, render or dispatch."""
    from app.modules.notification_rules.studio_privacy import identity
    from app.modules.notification_rules.studio_runtime import CURRENT
    from app.modules.notification_rules.studio_sources import LISTING

    result = []
    for rule in s.execute(text(CURRENT + " ORDER BY v.rule_id")).mappings():
        spec = rule["spec"]
        if rule["status"] != "运行中" or spec.get("k") != LISTING:
            continue
        for target in spec.get("to", []):
            person = target.startswith("ou_")
            reason = "business-channel-blocked"
            if person:
                reason = "row-check-required" if identity(s, target) else "unverified-recipient"
            result.append(
                {
                    "rule": digest(rule["rule_id"])[:12],
                    "version": rule["version"],
                    "channel": "person" if person else "shared",
                    "reason": reason,
                }
            )
    return result


# 0147 registers these actions without adding them to any grant template.
RESTORED_ACTIONS = {
    "action:finance:cash-flow:journal-exclude",
    "action:finance:cash-flow:journal-export",
    "action:finance:cash-flow:journal-review1-undo",
    "action:finance:cash-flow:journal-review2-undo",
    "action:finance:cash-flow:journal-unexclude",
    "action:finance:cash-flow:journal-void-import",
    "action:settings:business-config:ai-generate",
    "action:settings:business-config:ai-usage",
    "action:settings:business-config:connector-audit",
    "action:settings:business-config:connector-edit",
    "action:settings:business-config:connector-test",
    "action:settings:business-config:decodo-edit",
    "action:settings:business-config:notice-channel",
    "action:settings:business-config:notice-deliveries",
    "action:settings:business-config:notice-dispatch",
    "action:settings:business-config:notice-edit",
    "action:settings:business-config:notice-instances",
    "action:settings:business-config:notice-legacy",
    "action:settings:business-config:notice-send",
    "action:settings:business-config:notice-trial",
    "action:settings:business-config:route-edit",
    "action:settings:business-config:template-edit",
}
