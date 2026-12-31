"""Exercise the actual PostgreSQL queries with a disposable local cluster only."""

import os
import secrets
import shutil
import socket
import subprocess
from tempfile import NamedTemporaryFile
from uuid import UUID

import pytest
from sqlalchemy import URL, create_engine, text
from sqlalchemy.orm import Session

from app.core.api import ApiError
from app.core.auth import Principal
from app.modules.approvals.access import can_view_all, is_arr05_reviewer
from app.modules.approvals.schemas import ApprovalQuery
from app.modules.approvals.service import ApprovalService


@pytest.fixture(scope="module")
def local_engine(tmp_path_factory):
    if os.environ.get("RUN_LOCAL_APPROVAL_PG") != "1":
        pytest.skip("Opt in to the disposable initdb fixture with RUN_LOCAL_APPROVAL_PG=1")
    root = tmp_path_factory.mktemp("approval-pg")
    data = str(root / "cluster")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    password = secrets.token_hex(24)
    init, control = shutil.which("initdb"), shutil.which("pg_ctl")
    assert init and control
    with NamedTemporaryFile(dir=root, delete_on_close=False) as seed:
        seed.write(password.encode())
        seed.close()
        subprocess.run(
            [
                init,
                "-D",
                data,
                "-U",
                "fixture",
                "-A",
                "scram-sha-256",
                f"--pwfile={seed.name}",
                "--no-locale",
                "-E",
                "UTF8",
                "--no-sync",
            ],
            check=True,
        )
    command = [control, "-D", data, "-w"]
    subprocess.run(
        [*command, "-l", str(root / "server.log"), "-o", f"-h 127.0.0.1 -p {port}", "start"],
        check=True,
    )
    try:
        engine = create_engine(
            URL.create(
                "postgresql+psycopg",
                username="fixture",
                password=password,
                host="127.0.0.1",
                port=port,
                database="postgres",
            )
        )
        try:
            yield engine
        finally:
            engine.dispose()
    finally:
        subprocess.run([*command, "stop", "-m", "fast"], check=True)


@pytest.fixture
def db(local_engine):
    with Session(local_engine) as session:
        session.execute(
            text("""
            create temp table app_users(id bigint, username text, is_active int,
                display_name text, feishu_open_id text, is_super_admin boolean default false);
            insert into app_users values(1,'applicant',1),(2,'linxiang',1),(3,'other',1);
            create temp table app_approval_requests(
                id uuid, approval_type text, applicant_id text, status text,
                reviewed_by text, source_account_ref text, version int default 1,
                title text default 'SKU', business_ref text default 'item',
                risk_level text default 'medium', snapshot jsonb default '{}',
                submitted_at timestamptz default now(), reviewed_at timestamptz,
                evidence text default '', reason text default 'reason');
            create temp table app_approval_step_decisions(
                approval_id uuid, reviewer_id text, decision text);
            create temp table app_approval_events(
                id uuid, approval_id uuid, event_type text, actor_id text,
                note text, created_at timestamptz);
            create temp table ops_wfs_fee_anomaly_cases(
                id uuid, source_account_ref text, source_kind text, is_deleted boolean,
                archive_requested_by text, archive_requested_at timestamptz,
                archive_review_status text, archive_review_note text, archive_reason text,
                archive_reviewed_at timestamptz, archive_reviewed_by text,
                updated_at timestamptz, status text, currency_code text,
                estimated_recover_amount numeric, recovered_amount numeric,
                follow_log text, follow_count int, first_alert_at timestamptz,
                case_opened_at timestamptz, store_name_snapshot text, case_nos text,
                owner_name_snapshot text, item_id text);
            insert into app_approval_requests
                (id,approval_type,applicant_id,status,reviewed_by,source_account_ref)
            select md5(i::text)::uuid, 'arr05_reason','1',s,r,account from (values
                (1,'submitted',null,'a'),(2,'approved','2','a'),(3,'rejected','3','a'),
                (4,'withdrawn',null,'a'),(5,'submitted',null,'b')) t(i,s,r,account);
            insert into app_approval_step_decisions values(md5('3')::uuid,'2','approved');
        """)
        )
        yield session


def test_actual_queries_respect_relationships_and_scope(db):
    service = ApprovalService(db)
    accounts = frozenset({"a"})

    def read(actor, tab, **kwargs):
        return service.list_requests(
            ApprovalQuery(tab=tab, view="all", keyword="sku", page_size=1),
            accounts,
            actor,
            False,
            **kwargs,
        )

    assert read("1", "my_submissions")[1] == 4
    assert read("1", "pending", arr05_reviewer=True)[1] == 0
    assert read("2", "my_submissions", view_all=True)[1] == 0
    assert read("2", "approved")[1] == 2
    assert read("3", "rejected")[1] == 1
    assert read("3", "approved")[1] == 0
    assert read("3", "pending", wfs_may_review=True)[1] == 0
    pending, total = read("2", "pending", arr05_reviewer=True)
    assert total == 1 and pending.items[0].can_review
    observed, total = read("3", "pending", view_all=True)
    assert total == 1 and not observed.items[0].can_review
    approval_id = UUID(pending.items[0].id)
    assert service.detail(approval_id, accounts, "1", False).reason == "reason"
    with pytest.raises(ApiError) as exc:
        service.detail(approval_id, accounts, "3", False)
    assert exc.value.status_code == 404
    assert not service.detail(approval_id, accounts, "3", False, view_all=True).can_review
    assert service.summary(accounts, "2", False, arr05_reviewer=True).pending == 1
    assert service.summary(accounts, "3", False).pending == 0
    assert service.summary(accounts, "3", False, view_all=True).pending == 1


def test_view_all_does_not_confer_personal_assignment(db):
    principal = Principal(
        user_id="3", permissions=("action:data-center:approval-workspace:view-all",)
    )
    assert can_view_all(principal) and not is_arr05_reviewer(db, principal)
    assert is_arr05_reviewer(db, Principal(user_id="2", permissions=()))


def test_staging_upgrade_is_one_additive_revision(db):
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    from app.modules.iam.permission_catalog_v2 import PERMISSION_DEFINITIONS

    graph = ScriptDirectory.from_config(Config("alembic.ini"))
    target = "20261231_0168_approval_view"
    (step,) = graph.iterate_revisions(target, "20261225_0147_restore_actions")
    assert step.revision == target
    db.execute(
        text("""
        CREATE TEMP TABLE app_permissions (
            permission_key text PRIMARY KEY, name text, description text, group_key text,
            permission_type text, module_key text, page_key text, action_key text,
            field_key text, risk_level text, sort_order int, is_active bool
        );
        CREATE TEMP TABLE app_role_permissions (role_id int, permission_key text);
        INSERT INTO app_role_permissions VALUES (1, 'existing');
    """)
    )
    with Operations.context(MigrationContext.configure(db.connection())):
        step.module.upgrade()
        step.module.upgrade()
        row = db.execute(text("SELECT * FROM app_permissions")).mappings().one()
        expected = next(p for p in PERMISSION_DEFINITIONS if p.permission_key == row.permission_key)
        for key in set(row) - {"is_active", "group_key"}:
            assert row[key] == getattr(expected, key)
        assert row.is_active and row.group_key == expected.module_key
        db.execute(text("UPDATE app_permissions SET is_active=false"))
        with pytest.raises(RuntimeError, match="Conflicting"):
            step.module.upgrade()
        assert db.scalar(text("SELECT is_active FROM app_permissions")) is False
        assert db.execute(text("SELECT * FROM app_role_permissions")).all() == [(1, "existing")]


def test_merged_workbench_counts_before_pagination(db, monkeypatch):
    from contextlib import nullcontext

    from app.modules.approvals import workbench_read as wb
    from app.modules.approvals.schemas import ApprovalListData, ApprovalMeta
    from app.modules.new_products import replenishment

    def empty(*args, **kwargs):
        return ApprovalListData(items=[]), ApprovalMeta(total=0, page=1, page_size=1)

    monkeypatch.setattr(wb, "storage_session", nullcontext)
    monkeypatch.setattr(
        wb.hybrid_v28, "list_applications", lambda *a, **kw: {"total": 0, "items": []}
    )
    monkeypatch.setattr(wb.NewProductPurchaseBridge, "list", empty)
    monkeypatch.setattr(replenishment, "list_page", empty)
    monkeypatch.setattr(wb, "attach_approval_names", lambda *a: None)
    db.execute(
        text("""
        insert into app_approval_requests
          (id,approval_type,applicant_id,status,reviewed_by,source_account_ref) values
          (md5('6')::uuid,'operations_plan_ack','1','approved','2','a'),
          (md5('7')::uuid,'finance_exception','1','submitted',null,'a'),
          (md5('8')::uuid,'wfs_case_abandon','1','submitted',null,'a')
    """)
    )

    def read(actor, tab, *permissions, **filters):
        return wb.read_workbench(
            db,
            Principal(user_id=actor, permissions=permissions),
            frozenset({"a"}),
            None,
            ApprovalQuery(tab=tab, view="all", **filters),
        )

    page, meta = read("1", "my_submissions", page=2, page_size=4)
    assert len(page.items) == 3 and meta.total == page.business_counts["all"] == 7
    for kind in ("operations_plan_ack", "finance_exception", "arr05_reason"):
        page, meta = read("1", "my_submissions", approval_type=kind)
        assert page.business_counts["all"] == 7
        assert meta.total == (4 if kind == "arr05_reason" else 1)
        assert {r.approval_type for r in page.items} == {kind}
    page, meta = read("2", "pending")
    assert meta.total == 1 and page.items[0].can_review
    page, meta = read("3", "pending", "action:warehouse:wfs-fee-alert:archive-review")
    assert meta.total == 1 and page.items[0].approval_type == "wfs_case_abandon"
    page, meta = read("3", "pending", "action:data-center:approval-workspace:view-all")
    assert meta.total == 3 and not any(row.can_review for row in page.items)
    page, meta = read("3", "pending", keyword="sku")
    assert meta.total == 0 and not any(page.business_counts.values())


def test_arr05_decision_requires_assignment_and_rechecks_scope_and_state(db):
    from app.modules.alert_scripts.action_router import Arr05DecisionBody, arr05_decide

    def denied(user, number, expected):
        principal = Principal(
            user_id=user,
            permissions=(
                "page:data-center:approval-workspace:view",
                "action:data-center:approval-workspace:view-all",
            ),
        )
        approval = db.scalar(text("select md5(:n)::uuid"), {"n": str(number)})
        with pytest.raises(ApiError) as exc:
            arr05_decide(
                None,
                str(approval),
                Arr05DecisionBody(decision="approved"),
                principal,
                db,
                frozenset({"a"}),
            )
        assert exc.value.status_code == expected

    denied("3", 1, 403)
    denied("2", 5, 404)
    denied("2", 2, 409)
    db.execute(text("update app_approval_requests set applicant_id='2' where id=md5('1')::uuid"))
    denied("2", 1, 403)
    assert (
        db.scalar(text("select status from app_approval_requests where id=md5('1')::uuid"))
        == "submitted"
    )
