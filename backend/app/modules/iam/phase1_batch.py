"""One authorized grant batch, serialized with IAM writes, with a guarded inverse."""

from copy import deepcopy
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.auth import Principal

from .phase1_access import BATCH_TYPES, impact, lost, members, sections
from .phase1_plan import FIRST, HEAD, NEW_ROLE, Manifest, digest, proposal, public_diff, require
from .phase1_snapshot import check_effective, finance, listing_delivery, snapshot
from .rbac_service import AuditContext, RbacService
from .security import token_hash

TARGET_TYPE = "rbac511_batch"


@dataclass(frozen=True, repr=False)
class Approval:
    operator: str
    reviewer: str
    confirmation: str


@dataclass(frozen=True, repr=False)
class GrantApproval:
    operator: str
    confirmation: str


def _active_admin(s, secret):
    row = RbacService(s).iam_repository.get_session_principal(token_hash(secret))
    require(row and row["is_super_admin"] == 1, "active-super-admin-required")
    return int(row["id"])


def authorize_grant(s, approval, batch, mode, plan_id):
    require(
        isinstance(approval, GrantApproval)
        and approval.confirmation == f"{mode}:{batch}:{plan_id}",
        "confirmation",
    )
    uid = _active_admin(s, approval.operator)
    return Principal(str(uid), frozenset({"*"}), is_super_admin=True)


def authorize(s, approval, batch, mode, plan_id):
    """Separate approval for the test-only historical correction rehearsal."""
    require(
        isinstance(approval, Approval) and approval.confirmation == f"{mode}:{batch}:{plan_id}",
        "confirmation",
    )
    people = [_active_admin(s, secret) for secret in (approval.operator, approval.reviewer)]
    require(people[0] != people[1], "separate-approval-required")
    return Principal(str(people[0]), frozenset({"*"})), people[1]


def audit(service, actor, batch, event, key, before, after):
    service._audit(
        actor=actor,
        event_type="rbac511." + event,
        target_type=TARGET_TYPE if key == batch else "rbac511_role",
        target_key=key,
        before=before,
        after=after,
        context=AuditContext(request_id=batch),
    )


def committed(s, batch):
    events = s.execute(
        text("select target_key,event_type,after_json from iam_audit_events where target_type=:t"),
        {"t": TARGET_TYPE},
    ).all()
    if not events:
        return None
    require(all(key == batch for key, _, _ in events), "different-batch-already-executed")
    by_type = {evt: payload for _, evt, payload in events}
    require(
        len(events) == len(by_type) and "rbac511.apply" in by_type and len(events) <= 2,
        "batch-history",
    )
    return by_type.get("rbac511.rollback", by_type["rbac511.apply"])


def change(s, actor, batch, expected, original, delta, undo):
    service = RbacService(s)
    for key, items in sorted(delta.items()):
        perms = items["permissions"]
        cash = items["cash"]
        scopes = [("cash_account", v) for v in cash] + [
            (k, v) for k in BATCH_TYPES for v in items.get(k, [])
        ]
        if not perms and not scopes:
            continue
        prev = original["roles"].get(key)
        dest = expected["roles"].get(key)
        if key == FIRST and not undo:
            rid = service.iam_repository.create_role(
                role_key=FIRST, name=NEW_ROLE, description="日记账初审与驳回"
            )
            dest["id"] = str(rid)
        else:
            rid = prev["id"]
        if key != FIRST:
            require(
                service.repository.set_role_permissions(
                    role_key=key, permission_keys=None, expected_version=prev["version"]
                ),
                "version-conflict",
            )
        service._assert_actor_can_grant(actor, service._validated_permission_keys(perms))
        service._assert_actor_can_grant_scopes(actor, tuple(scopes))
        for perm in perms:
            sql = (
                "delete from app_role_permissions where role_id=:id and permission_key=:value"
                if undo
                else (
                    "insert into "
                    "app_role_permissions(role_id,permission_key,created_at) values "
                    "(:id,:value,now())"
                )
            )
            require(
                s.execute(text(sql), {"id": rid, "value": perm}).rowcount == 1,
                "permission-conflict",
            )
        for kind, acct in scopes:
            sql = (
                (
                    "delete from app_role_data_scopes where role_id=:id and "
                    "scope_type=:kind and scope_value=:value"
                )
                if undo
                else (
                    "insert into "
                    "app_role_data_scopes(role_id,scope_type,scope_value,created_at) "
                    "values (:id,:kind,:value,now())"
                )
            )
            require(
                s.execute(text(sql), {"id": rid, "kind": kind, "value": acct}).rowcount == 1,
                "account-conflict",
            )
        if undo and key == FIRST:
            require(
                s.execute(
                    text(
                        "delete from app_roles where id=:id and role_key=:key and "
                        "is_system=0 and not exists (select 1 from app_user_roles where "
                        "role_id=:id)"
                    ),
                    {"id": rid, "key": key},
                ).rowcount
                == 1,
                "new-role-in-use",
            )
        audit(service, actor, batch, "revoke" if undo else "grant", key, prev, dest)


def inverse(state, delta):
    desired = deepcopy(state)
    del desired["roles"][FIRST]
    for key, items in delta.items():
        if key == FIRST or not any(items.values()):
            continue
        r = desired["roles"][key]
        for col in items:
            r[col] = sorted(set(r[col]) - set(items[col]))
        # Keep optimistic locking monotonic even after compensating changes.
        r["version"] += 1
    return desired


def logical(state):
    copy = deepcopy(state)
    for role in copy["roles"].values():
        role.pop("version")
    return digest(copy)


def begin(s, write):
    if not write:
        s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    s.execute(text("SET LOCAL lock_timeout='3s'"))
    s.execute(text("SET LOCAL statement_timeout='60s'"))
    if write:
        # READ COMMITTED obtains a fresh snapshot after the lock wait.
        s.execute(
            text(
                "LOCK TABLE app_roles, app_role_permissions, app_role_data_scopes "
                "IN SHARE ROW EXCLUSIVE MODE"
            )
        )
        s.execute(
            text(
                "LOCK TABLE app_users, app_sessions, app_permissions, "
                "app_user_roles, app_user_data_scopes, "
                "app_user_data_scope_denials, dim_finance_cash_accounts, "
                "std_finance_cashflow_lines, manual_finance_cash_line_state, "
                "evt_finance_cash_line_reviews, "
                "std_finance_cashflow_line_occurrences, "
                "landing_finance_cashflow_imports IN SHARE MODE"
            )
        )


def execute(
    s: Session, mode: str, manifest: Manifest, batch: str, approval: GrantApproval | None = None
):
    require(mode in {"inventory", "plan", "apply", "verify", "rollback"}, "mode")
    write = mode in {"apply", "rollback"}
    begin(s, write)
    db = s.execute(
        text("select current_database(),oid from pg_database where datname=current_database()")
    ).one()
    require(db[0] == manifest.database, "database")
    v2 = manifest.template != "rbac511-v1"
    require(v2 or manifest.assignments is None, "v1-fields")
    require(v2 or mode in ("inventory", "verify", "rollback"), "v2-required")
    if mode in ("plan", "apply"):
        require(manifest.template == "rbac511-v2.2", "v2.2-required")
    if write and v2:
        s.execute(
            text(
                "LOCK TABLE dim_lingxing_stores, gov_integration_sync_configs, "
                "fact_walmart_wfs_fee_lines,manual_wfs_amount_versions,"
                "manual_walmart_wfs_fee_adjustments,"
                "mart_walmart_wfs_fee_checks,cfg_wfs_period_review,"
                "audit_wfs_period_actions IN SHARE MODE"
            )
        )
    state = snapshot(s, v2=v2, legacy=not v2, isolated=manifest.template == "rbac511-v2.2")
    money = finance(s, state)
    if mode == "inventory":
        return {
            "schema": state["schema"],
            (
                "scope_simulation" if manifest.template == "rbac511-v2.2" else "personal_simulation"
            ): impact(manifest, state) if v2 else [],
            "listing_delivery": listing_delivery(s) if v2 else [],
            "state": digest(state),
            "people": public_diff(state, state),
            "finance": money,
            "roles": {
                k: {
                    "version": r["version"],
                    "permissions": r["permissions"],
                    "members": members(state, k),
                    "lost": lost(r["permissions"]),
                    "cash_count": len(r["cash"]),
                }
                for k, r in state["roles"].items()
            },
        }
    marker = committed(s, batch)
    identity = [db[1], s.get_bind().url.host, s.get_bind().url.port]
    binding = digest(
        [
            manifest.model_dump(
                mode="json",
                exclude=(
                    {"assignments": {"__all__": {"retained"}}}
                    if manifest.template == "rbac511-v2"
                    else set()
                )
                if v2
                else {"assignments"},
            ),
            identity,
            batch,
        ]
    )
    if marker:
        require(marker["binding"] == binding, "batch-content-drift")
        require(marker["state"] == digest(state), "post-image-conflict")
        check_effective(s, state)
        plan_id = marker["plan"]
        if write:
            actor = authorize_grant(s, approval, batch, mode, plan_id)
        if mode != "rollback" or marker["status"] == "rolled-back":
            return {
                "status": marker["status"],
                "plan": plan_id,
                "changed": False,
                "finance": money,
                "finance_matches": money == marker["finance"],
                "logical": logical(state),
            }
        delta = marker["delta"]
        target = inverse(state, delta)
        require(logical(target) == marker["baseline"], "inverse-mismatch")
        baseline = marker["baseline"]
    else:
        require(mode in {"plan", "apply"}, "unknown-batch")
        target, delta = proposal(manifest, state)
        # Only catalog registrations and the Alembic revision may differ from 0139.
        forecast = digest(
            [
                identity,
                batch,
                manifest.model_dump(mode="json", exclude={"forecast"}),
                {k: v for k, v in state.items() if k not in ("schema", "catalog")},
                delta,
                money,
            ]
        )

        plan_id = digest([binding, state, delta, money])
        baseline = logical(state)
        if mode == "plan":
            if manifest.forecast is not None:
                require(manifest.forecast == forecast, "forecast-drift")
            return {
                "status": "preview" if state["schema"] == HEAD else "forecast-only",
                "historical_writes": False,
                "ordinary_review_conflicts": money["uncovered"],
                "plan": plan_id,
                "forecast": forecast,
                "roles": {
                    k: {
                        "add": v["permissions"],
                        "add_by_module": sections(v["permissions"]),
                        "lost": lost(
                            state["roles"].get(k, {}).get("permissions", []),
                            target["roles"][k]["permissions"],
                        ),
                        "scope_add": {
                            kind: [digest(x)[:12] for x in v.get(kind, [])] for kind in BATCH_TYPES
                        },
                        "already": state["roles"].get(k, {}).get("permissions", []),
                        "add_accounts": len(v["cash"]),
                        "account_digest": digest(v["cash"]),
                    }
                    for k, v in delta.items()
                },
                "people": public_diff(state, target),
                "finance": money,
                "logical": baseline,
            }
        require(state["schema"] == HEAD, "migration-required")
        # The grant batch never corrects the journal. Ordinary-role conflicts remain
        # visible in the report, but authenticated super admins can review those rows.
        if manifest.forecast is not None:
            require(manifest.forecast == forecast, "forecast-drift")
        if manifest.environment in ("staging", "production"):
            require(manifest.forecast == forecast, "forecast-required")
        require(
            s.scalar(text("select clock_timestamp() < :expiry"), {"expiry": manifest.expires}),
            "plan-expired",
        )
        actor = authorize_grant(s, approval, batch, mode, plan_id)
    change(s, actor, batch, target, state, delta, mode == "rollback")
    actual = snapshot(s, v2=v2, legacy=not v2, isolated=manifest.template == "rbac511-v2.2")
    require(actual == target, "unexpected-grants")
    check_effective(s, actual)
    require(finance(s, actual) == money, "financial-change")
    status = "applied" if mode == "apply" else "rolled-back"
    after = {
        "binding": binding,
        "status": status,
        "state": digest(actual),
        "baseline": baseline,
        "approval_mode": "single_super_admin",
        "operator": int(actor.user_id),
        "release": manifest.release,
        "environment": manifest.environment,
        "template": manifest.template,
        "delta": delta,
        "plan": plan_id,
        "finance": money,
    }
    audit(RbacService(s), actor, batch, mode, batch, {"state": digest(state)}, after)
    return {
        "status": status,
        "changed": True,
        "plan": plan_id,
        "logical": logical(actual),
        "finance": money,
    }
