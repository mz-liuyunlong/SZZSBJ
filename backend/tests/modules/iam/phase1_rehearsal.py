"""Disposable Compose rehearsal. Run stages in docs/delivery/rbac-phase1/grants.md."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.core.config import get_database_url, get_settings
from app.modules.ads_billing.schemas import ADVERTISERS
from app.modules.finance_cashflow.access import PAGE, PREFIX, JournalAccess
from app.modules.finance_cashflow.account_schemas import ManualLineCreate
from app.modules.finance_cashflow.manual_lines import create_manual_line
from app.modules.finance_cashflow.models import FinanceCashAccount
from app.modules.finance_cashflow.schemas import CashflowLineEventRequest
from app.modules.finance_cashflow.service import CashflowService
from app.modules.iam.phase1_access import ACTION, PROFIT, WFS
from app.modules.iam.phase1_batch import GrantApproval
from app.modules.iam.phase1_cli import run
from app.modules.iam.phase1_plan import BASE, FIRST, HEAD, REQUIRED, Blocked, Manifest
from app.modules.iam.rbac_repository import RbacRepository
from app.modules.iam.repository import IamRepository
from app.modules.iam.security import issue_access_token

NAME = "rbac511_accept_test"
BATCH = "RBAC511-acceptance"
MAPPING = {"ads:" + code: str(517 + n) for n, code in enumerate(sorted(ADVERTISERS))}
KEEP = [ACTION + k for k in ("import", "sync", "adjust")]
KEYS = [f"T{i:02}" for i in range(17)]


def command(s, sql, **values):
    return s.execute(text(sql), values)


def seed_roles(engine):
    with Session(engine) as s, s.begin():
        assert s.scalar(text("select version_num from alembic_version")) == BASE
        assert not s.scalar(text("select count(*) from app_users"))
        assert not s.scalar(text("select count(*) from dim_finance_cash_accounts"))
        for ref, store in MAPPING.items():
            command(
                s,
                """insert into dim_lingxing_stores
           (id,source_account_ref,platform_code_raw,store_id,store_name,synced_at,created_at,updated_at)
           values(gen_random_uuid(),'primary','walmart',:store,:name,now(),now(),now())""",
                store=store,
                name=ref[4:] + "-SYNTH",
            )
        command(
            s,
            """insert into gov_integration_interfaces
            (id,provider,interface_key,display_name,method,endpoint_path,request_kind,handler_key,
             contract_version,created_at,updated_at)
            values(gen_random_uuid(),'walmart','fake511','test','GET','/fake','offset_page',
            'test','v1',now(),now())""",
        )
        for ref in ("primary", *MAPPING):
            command(
                s,
                """insert into gov_integration_sync_configs
                (id,interface_id,source_account_ref,is_enabled,schedule_enabled,max_attempts,
                 created_at,updated_at) select gen_random_uuid(),id,:ref,false,false,1,now(),now()
                 from gov_integration_interfaces where interface_key='fake511'""",
                ref=ref,
            )
        repo = IamRepository(s)
        for key, label in [("supervisor", "财务主管"), ("middle", "中台"), ("sample", "测试")]:
            repo.create_role(role_key=key, name=label, description=None)
        for key, perms in REQUIRED.items():
            perms = set(perms)
            if key in ("supervisor", "finance"):
                perms.update((WFS, PROFIT))
            if key == "finance":
                perms.update(KEEP)
            for perm in sorted(perms):
                command(
                    s,
                    (
                        "insert into "
                        "app_role_permissions(role_id,permission_key,created_at) select "
                        "id,:p,now() from app_roles where role_key=:k on conflict do "
                        "nothing"
                    ),
                    p=perm,
                    k=key,
                )
        for n in range(23):
            groups = ["admin"] if n < 4 else ["operations"]
            if n == 4:
                groups += ["finance"]
            if n in (5, 6):
                groups += ["middle"]
            command(
                s,
                (
                    "insert into "
                    "app_users(id,username,password_hash,is_active,is_super_admin,"
                    "created_at,updated_at) "
                    "values(:id,:name,:disabled,1,:admin,now(),now())"
                ),
                id=9000 + n,
                name=f"fixture_{n}",
                admin=int(n < 3),
                disabled="!",
            )
            for group in groups:
                command(
                    s,
                    (
                        "insert into app_user_roles(user_id,role_id,created_at) select "
                        ":id,id,now() from app_roles where role_key=:k"
                    ),
                    id=9000 + n,
                    k=group,
                )
        command(
            s,
            (
                "insert into "
                "app_role_data_scopes(role_id,scope_type,scope_value,created_at) "
                "select id,'source_account','*',now() from app_roles where "
                "role_key in ('finance','operations') on conflict do nothing"
            ),
        )
        command(
            s, ("insert into app_user_data_scope_denials(user_id,scope_type) values(9007,'store')")
        )
        for i, key in enumerate(KEYS):
            kind = (["现金"] + ["对公"] * 6 + ["平台"] * 8 + ["对私"] * 2)[i]
            s.add(
                FinanceCashAccount(
                    account_key=key,
                    display_name=f"样本{i}",
                    entity="验收",
                    currency_code="CNY",
                    kind=kind,
                    provider="manual",
                    identity_hint={},
                    is_active=True,
                    sort_order=i,
                )
            )


def seed(engine):
    seed_roles(engine)
    today = datetime.now(ZoneInfo("Asia/Taipei")).date()
    for n in range(3):
        with Session(engine) as s:
            dto = ManualLineCreate(
                account_key=KEYS[0],
                business_date=today if n < 2 else today.replace(day=1) - timedelta(days=1),
                direction="out",
                amount=Decimal("12.50"),
                description="演练",
                category_code="G01",
                idempotency_key=f"rehearsal-entry-{n}",
            )
            line = create_manual_line(s, dto, actor="9000", request_id=f"sample-{n}")
            s.commit()
            for j in range(n):
                op = f"review{j + 1}"
                uid = str(9001 + j)
                service = CashflowService(s, get_settings())
                service.access = JournalAccess(
                    Principal(uid, frozenset({PAGE, PREFIX + op})), frozenset(KEYS)
                )
                service.post_event(
                    line.line_uid,
                    CashflowLineEventRequest(
                        kind=op + "_pass",
                        payload={},
                        expected_version=j,
                        idempotency_key=f"rehearse-{n}-{j}",
                    ),
                    actor=uid,
                    request_id=f"review-{n}-{j}",
                )
                s.commit()


def manifest(engine):
    with Session(engine) as s:
        roles = {
            k: {"key": k, "id": rid}
            for k, rid in command(s, "select role_key,id from app_roles")
            if k in REQUIRED
        }
        from app.modules.iam.phase1_access import members
        from app.modules.iam.phase1_snapshot import snapshot

        state = snapshot(s, v2=True)
        pages = sorted(
            {
                p
                for role in state["roles"].values()
                for p in role["permissions"]
                if p.startswith("page:")
            }
        )
        assignments = {
            key: dict(
                members=members(state, key),
                wfs=True,
                stores=sorted(MAPPING.values()),
                retained=KEEP if key == "finance" else [],
                ads="reconcile" if key != FIRST else "none",
                billing=MAPPING if key != FIRST else {},
                shared_pages=pages,
            )
            for key in ("finance", "supervisor", FIRST)
        }
    return Manifest(
        template="rbac511-v2.2",
        assignments=assignments,
        environment="test",
        database=NAME,
        release="a" * 40,
        expires=datetime.now(UTC) + timedelta(hours=1),
        accounts=KEYS,
        roles=roles,
    )


def sessions(engine):
    with Session(engine) as s, s.begin():
        result = []
        for uid in (9000, 9003):
            token, h, expires = issue_access_token()
            IamRepository(s).create_session(user_id=uid, token_hash=h, expires_at=expires)
            result.append(token)
        return result


def blocked(fn, code):
    try:
        fn()
    except Blocked as error:
        assert str(error) == code, (str(error), code)
    else:
        raise AssertionError(code)
    print("blocked", code)


def exercise(engine, m):
    operator, ordinary = sessions(engine)

    def invoke(mode, app=None):
        return run(engine, mode, m, BATCH, app)

    expired = m.model_copy(
        update={"expires": datetime.now(UTC) - timedelta(minutes=1), "forecast": None}
    )
    blocked(lambda: run(engine, "apply", expired, BATCH), "plan-expired")
    blocked(
        lambda: run(
            engine,
            "plan",
            m.model_copy(update={"template": "rbac511-v1", "assignments": None}),
            BATCH,
        ),
        "v2-required",
    )
    for field, value, error in [
        ("retained", [], "mixed-wfs-actions"),
        ("retained", [*KEEP, ACTION + "check-verify"], "unapproved-retention"),
        ("billing", dict.fromkeys(MAPPING, "517"), "billing-roster"),
        ("members", "0" * 64, "member-drift"),
        ("stores", ["*"], "invalid-stores"),
        ("stores", ["999"], "invalid-stores"),
        ("shared_pages", ["*"], "unknown-shared-page"),
    ]:
        invalid = m.model_copy(deep=True)
        setattr(invalid.assignments["finance"], field, value)
        blocked(lambda invalid=invalid: run(engine, "plan", invalid, BATCH), error)
    plan = invoke("plan")
    assert plan["status"] == "preview"
    assert plan["finance"]["locked_lines"] == 1 and not plan["finance"]["uncovered"]
    assert len(plan["people"]) == 23
    sections = [r["add_by_module"] for r in plan["roles"].values()]
    assert {
        group: sum(len(v[group]) for v in sections) for group in ("original", "wfs", "ads")
    } == {"original": 30, "wfs": 8, "ads": 2}
    assert sum(len(r["add"]) for r in plan["roles"].values()) == 40
    assert sum(r["add_accounts"] for r in plan["roles"].values()) == 51
    print("preview 23 users, 40 grants, 51 scopes, stages", plan["finance"]["stages"])
    a = GrantApproval(operator, f"apply:{BATCH}:{plan['plan']}")
    undo = GrantApproval(operator, f"rollback:{BATCH}:{plan['plan']}")
    blocked(
        lambda: invoke("apply", GrantApproval(ordinary, a.confirmation)),
        "active-super-admin-required",
    )
    blocked(
        lambda: invoke("apply", GrantApproval("invalid", a.confirmation)),
        "active-super-admin-required",
    )
    blocked(lambda: invoke("apply", undo), "confirmation")

    def write(sql):
        with engine.begin() as c:
            c.execute(text(sql))

    write("update dim_finance_cash_accounts set is_active=false where account_key='T01'")
    blocked(lambda: invoke("apply", a), "account-drift")
    write("update dim_finance_cash_accounts set is_active=true where account_key='T01'")
    write("update app_users set is_active=0 where id=9002")
    blocked(lambda: invoke("apply", a), "forecast-drift" if m.forecast else "confirmation")
    write("update app_users set is_active=1 where id=9002")
    write("insert into app_user_data_scope_denials(user_id,scope_type) values(9004,'cash_account')")
    blocked(lambda: invoke("apply", a), "cash-override")
    write(
        "delete from app_user_data_scope_denials where user_id=9004 and scope_type='cash_account'"
    )
    write("update app_users set is_active=0 where id=9007")
    blocked(lambda: invoke("apply", a), "forecast-drift" if m.forecast else "confirmation")
    write("update app_users set is_active=1 where id=9007")
    with patch.object(RbacRepository, "append_audit_event", side_effect=Blocked("audit-failure")):
        blocked(lambda: invoke("apply", a), "audit-failure")
    assert invoke("plan") == plan
    blocked_at_commit = RbacRepository.append_audit_event

    def fail_last(self, **kw):
        if kw["event_type"] == "rbac511.apply":
            raise Blocked("commit-marker")
        blocked_at_commit(self, **kw)

    with patch.object(RbacRepository, "append_audit_event", fail_last):
        blocked(lambda: invoke("apply", a), "commit-marker")
    assert invoke("plan") == plan
    with ThreadPoolExecutor(max_workers=2) as pool:
        actions = list(pool.map(lambda _: invoke("apply", a), range(2)))
    assert sorted(r["changed"] for r in actions) == [False, True]
    assert invoke("verify")["finance_matches"]
    print("concurrency 1 commit + 1 no-op, read-back PASS")
    blocked(lambda: run(engine, "plan", m, BATCH + "-2"), "different-batch-already-executed")
    with Session(engine) as s:
        repo = RbacRepository(s)
        assert repo.resolve_user_data_scope(user_id=9004, scope_type="cash_account") == set(KEYS)
        assert repo.resolve_user_data_scope(user_id=9004, scope_type="source_account") == {"*"}
        assert not repo.resolve_user_data_scope(user_id=9004, scope_type="store")
        assert repo.resolve_user_data_scope(user_id=9004, scope_type="finance_store") == set(
            MAPPING.values()
        )
        from app.modules.ads_billing.reconciliation import authorized_stores
        from app.modules.pmc_wfs.store_defaults_router import store_scope
        from app.modules.wfs_fees.period_read import allowed_stores

        actor = Principal("9004", frozenset(repo.permissions_for_roles(repo.user_role_keys(9004))))
        assert set(allowed_stores(s, actor, [])) == set(MAPPING.values())
        assert len(authorized_stores(s, actor, frozenset({"primary", *MAPPING}), None)) == 8
        try:
            store_scope(s, actor)
        except ApiError as exc:
            assert exc.status_code == 403
        else:
            raise AssertionError("PMC store leak")
        from app.modules.iam.rbac_service import RbacService
        from app.modules.integration_sync.dependencies import require_source_account_scope

        refs = frozenset(
            {"primary", *MAPPING, "walmart-wfs-fee-reports", *(f"woo:{n}" for n in range(8))}
        )
        assert require_source_account_scope(actor, lambda _: refs, s) == refs
        service = RbacService(s)
        assert (
            len(
                [
                    v
                    for v in service.user_data_scopes(9004).effective_items
                    if v.scope_type == "finance_store"
                ]
            )
            == 8
        )
        with s.begin_nested() as probe:
            s.execute(
                text(
                    "insert into app_user_data_scope_denials(user_id,scope_type) "
                    "values(9004,'store')"
                )
            )
            assert not repo.resolve_user_data_scope(user_id=9004, scope_type="finance_store")
            assert not any(
                v.scope_type == "finance_store"
                for v in service.user_data_scopes(9004).effective_items
            )
            probe.rollback()
        print("finance only: 8 WFS and ADS stores, global unchanged, PMC denied")
        assert set(KEEP) <= set(repo.role_permission_keys("finance"))
        assert ACTION + "check-verify" not in repo.role_permission_keys("finance")
        assert repo.resolve_user_data_scope(user_id=9003, scope_type="cash_account") == set()
        assert len(repo.role_permission_keys(FIRST)) == 7
        assert s.scalar(text("select count(*) from app_user_roles")) == 26
        assert (
            s.scalar(text("select count(*) from iam_audit_events where event_type='rbac511.grant'"))
            == 5
        )
        for uid in [9003, 9004, 9005, 9008]:
            grants = repo.permissions_for_roles(repo.user_role_keys(uid))
            if uid == 9004:
                assert PREFIX + "manual-entry" in grants and PREFIX + "review1" not in grants
            else:
                assert PAGE not in grants
            assert "action:products:listing-management:manage-followups" in grants
            if uid == 9003:
                assert "action:data-center:task-center:handle-anomaly" in grants
            else:
                assert "action:products:clearance-center:request" in grants
        limits = JournalAccess(
            Principal("9004", frozenset(repo.permissions_for_roles(repo.user_role_keys(9004)))),
            frozenset(KEYS),
        )
        for kind in ("review1_undo", "review2_undo", "exclude", "unexclude"):
            try:
                limits.check_event(kind)
            except ApiError as exc:
                assert exc.status_code == 403
            else:
                raise AssertionError("unassigned action allowed")
        assert not limits.allowed("void-import")
    with Session(engine) as s:
        row = s.execute(
            text(
                "select actor_user_id,after_json from iam_audit_events "
                "where event_type='rbac511.apply'"
            )
        ).one()
        assert row.actor_user_id == row.after_json["operator"] == 9000
        assert row.after_json["approval_mode"] == "single_super_admin"
        assert "reviewer" not in row.after_json and operator not in str(row.after_json)
    print("grants and scopes verified")
    downgrade = subprocess.run(
        ["alembic", "downgrade", BASE], capture_output=True, text=True, check=False
    )
    assert downgrade.returncode and "Revoke assigned WFS actions" in downgrade.stderr
    assert invoke("verify")["finance_matches"]
    print("downgrade blocked while in use")
    write(
        "insert into app_user_roles(user_id,role_id,created_at) select "
        "9006,id,now() from app_roles where role_key='finance_review_1'"
    )
    blocked(lambda: invoke("rollback", undo), "post-image-conflict")
    write(
        "delete from app_user_roles where user_id=9006 and role_id=(select "
        "id from app_roles where role_key='finance_review_1')"
    )
    write(
        "delete from app_role_permissions where "
        "permission_key='action:finance:cash-flow:journal-import' and "
        "role_id=(select id from app_roles where role_key='finance')"
    )
    blocked(lambda: invoke("apply", a), "post-image-conflict")
    blocked(lambda: invoke("rollback", undo), "post-image-conflict")
    write(
        "insert into "
        "app_role_permissions(role_id,permission_key,created_at) select "
        "id,'action:finance:cash-flow:journal-import',now() from app_roles "
        "where role_key='finance'"
    )
    assert invoke("verify")["finance_matches"]
    out = invoke("rollback", undo)
    assert out["verified"] and out["logical"] == plan["logical"]
    assert invoke("verify")["finance_matches"]
    assert not invoke("rollback", undo)["changed"]
    assert invoke("apply", a)["status"] == "rolled-back"
    print("rollback, data equality, no replay PASS")
    with Session(engine) as s:
        assert (
            s.scalar(
                text("select count(*) from iam_audit_events where target_type='rbac511_batch'")
            )
            == 2
        )
        assert not s.scalar(
            text("select count(*) from app_roles where role_key='finance_review_1'")
        )
        assert not s.scalar(
            text("select count(*) from app_role_data_scopes where scope_type='cash_account'")
        )
        assert s.scalar(text("select version_num from alembic_version")) == HEAD


def assert_main_catalog(engine, granted=False):
    # Explicit assignments only. Migrations must not grant any actions.
    keys = [
        "field:finance:wfs-fees:amount",
        "action:finance:wfs-fees:amount-edit",
        "action:finance:wfs-fees:review1",
        "action:finance:wfs-fees:review2",
    ]
    with Session(engine) as s:
        for table, expected in (
            ("app_permissions", 4),
            ("app_role_permissions", 6 if granted else 0),
        ):
            assert (
                s.scalar(
                    text(f"select count(*) from {table} where permission_key=any(:keys)"),
                    {"keys": keys},
                )
                == expected
            )
        assert s.scalar(
            text(
                "select indisvalid from pg_index "
                "where indexrelid='ix_ad_source_obs_blob_scope'::regclass"
            )
        )


def main(stage):
    url = get_database_url()
    if (
        not __debug__
        or get_settings().app_env.value != "test"
        or url.host != "db"
        or url.database != NAME
    ):
        raise RuntimeError("disposable test Compose only")
    engine = create_engine(url, hide_parameters=True)
    if stage == "full":

        def migrate(way, rev):
            subprocess.run(["alembic", way, rev], check=True, stdout=subprocess.DEVNULL)

        from app.modules.iam.phase1_snapshot import snapshot

        migrate("upgrade", "20261223_0135_ads_permission")
        with Session(engine) as s:
            blocked(lambda: snapshot(s, v2=True), "wrong-schema")
        migrate("upgrade", BASE)
        with Session(engine) as s:
            s.execute(text("alter index ix_ad_source_obs_blob_scope rename to test_hidden_index"))
            blocked(lambda: snapshot(s, v2=True), "ads-index")
            s.rollback()
        assert_main_catalog(engine)
        seed(engine)
        m = manifest(engine)
        before = run(engine, "plan", m, BATCH)
        assert before["status"] == "forecast-only"
        m = m.model_copy(update={"forecast": before["forecast"]})
        migrate("upgrade", "20261224_0145_j01g")
        migrate("upgrade", HEAD)
        with Session(engine) as s:
            from app.modules.iam.phase1_access import NEW

            assert (
                s.scalar(
                    text(
                        "select count(*) from app_permissions where permission_key=any(:p) "
                        "and page_key='finance_wfs_fees' and permission_type='action' "
                        "and is_active "
                        "and risk_level='high'"
                    ),
                    dict(p=list(NEW)),
                )
                == 5
            )
            assert not s.scalar(
                text("select count(*) from app_role_permissions where permission_key=any(:p)"),
                dict(p=list(NEW)),
            )
        assert run(engine, "plan", m, BATCH)["forecast"] == before["forecast"]
        print("0139 to 0147 forecast matched")
        exercise(engine, m)
        migrate("downgrade", BASE)
        assert_main_catalog(engine)
        main("restored")
        migrate("upgrade", HEAD)
        assert_main_catalog(engine)
        main("restored")
        print("full PASS")
        return
    if stage == "seed":
        seed(engine)
        stage = "forecast"
    m = manifest(engine)
    if stage == "forecast":
        assert run(engine, "plan", m, BATCH)["status"] == "forecast-only"
    elif stage == "exercise":
        exercise(engine, m)
    elif stage == "restored":
        result = run(engine, "inventory", m, BATCH)
        print(result["schema"], result["finance"]["stages"])
        assert result["finance"]["active_lines"] == 3
        assert len(result["people"]) == 23 and FIRST not in result["roles"]
    else:
        raise ValueError("unknown stage")
    print(stage, "PASS")


if __name__ == "__main__":
    main(sys.argv[1])
