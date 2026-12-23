"""Isolated PostgreSQL tests: 0124 migration, maintenance gate and quarantine flow."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from app.modules.notification_rules import quarantine as quarantine_ops
from tests.modules.notification_rules._metric_test_support import metric_rule_dict
from tests.modules.notification_rules._pg_support import (
    BACKEND_ROOT,
    REVISION_0122,
    REVISION_0124,
    alembic,
    create_notification_template_table,
    isolated_database,
    prepare_0124,
    version,
)

FORMAT = "SZZSBJ_NO_DDL_NOTIFICATION_RULE_V2"
QUARANTINE = "ops_notification_rule_quarantine"
MAINTENANCE = "ops_notification_rule_maintenance"


def _metric_document(name: str = "采购逾期草稿", version: int = 1) -> str:
    spec = metric_rule_dict(name=name)
    return _document_from_spec(spec, version=version)


def _document_from_spec(spec: dict, *, version: int = 1) -> str:
    history = [
        {
            "version": version,
            "actor": "seed",
            "created_at": "2026-12-18T00:00:00+00:00",
            "spec": spec,
        }
    ]
    return json.dumps({"format": FORMAT, "spec": spec, "history": history}, ensure_ascii=False)


def _old_document() -> str:
    spec = {
        "name": "旧库存草稿",
        "event_key": "inventory_alert",
        "condition": {
            "logic": "and",
            "groups": [
                {
                    "logic": "and",
                    "conditions": [{"field": "available_stock", "op": "lt", "value": 10}],
                }
            ],
        },
    }
    return json.dumps(
        {
            "format": FORMAT,
            "spec": spec,
            "history": [
                {
                    "version": 1,
                    "actor": "seed",
                    "created_at": "2026-12-18T00:00:00+00:00",
                    "spec": spec,
                }
            ],
        },
        ensure_ascii=False,
    )


def _insert_template(
    session,
    *,
    document: str,
    title: str = "合成规则",
    version: int = 1,
    enabled: bool = False,
    ident=None,
    event_key: str | None = None,
) -> dict:
    ident = ident or uuid4()
    key = event_key if event_key is not None else "nr2_" + ident.hex
    session.execute(
        sa.text(
            "INSERT INTO biz_notification_templates "
            "(id,event_key,title,body_template,enabled,updated_by,version) "
            "VALUES (:id,:key,:title,:body,:enabled,'seed',:version)"
        ),
        {
            "id": ident,
            "key": key,
            "title": title,
            "body": document,
            "enabled": enabled,
            "version": version,
        },
    )
    return {"id": ident, "event_key": key, "title": title, "body_template": document}


@pytest.fixture(scope="module")
def target():
    with isolated_database("quar") as url:
        prepare_0124(url)
        create_notification_template_table(url)
        yield url


@pytest.fixture
def engine(target):
    created = sa.create_engine(target, hide_parameters=True)
    try:
        yield created
    finally:
        created.dispose()


@pytest.fixture
def session(engine):
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with engine.begin() as conn:
        conn.execute(sa.text(f"DELETE FROM {QUARANTINE}"))
        conn.execute(sa.text("DELETE FROM biz_notification_templates"))
        conn.execute(
            sa.text(
                f"UPDATE {MAINTENANCE} SET maintenance_on=false "
                "WHERE control_key='notification_rule_write'"
            )
        )
    with factory() as value:
        yield value


def test_migration_0122_0124_roundtrip_and_schema() -> None:
    with isolated_database("mig") as url:
        first = alembic(url, REVISION_0122, command="stamp")
        assert first.returncode == 0, first.stderr
        assert version(url) == [REVISION_0122]

        upgraded = alembic(url, REVISION_0124)
        assert upgraded.returncode == 0, upgraded.stderr
        assert version(url) == [REVISION_0124]
        with sa.create_engine(url, hide_parameters=True).connect() as conn:
            assert conn.scalar(sa.text("SELECT to_regclass(:t) IS NOT NULL"), {"t": QUARANTINE})
            assert conn.scalar(sa.text("SELECT to_regclass(:t) IS NOT NULL"), {"t": MAINTENANCE})
            columns = set(conn.execute(sa.text(f"SELECT * FROM {QUARANTINE} LIMIT 0")).keys())
            assert {
                "original_id",
                "event_key",
                "rule_version",
                "original_row",
                "actor",
                "reason",
                "quarantined_at",
                "restore_status",
                "restored_at",
                "restored_by",
                "conflict_detail",
            } <= set(columns)
            assert conn.scalar(sa.text(f"SELECT maintenance_on FROM {MAINTENANCE}")) is False

        back = alembic(url, REVISION_0122, command="downgrade")
        assert back.returncode == 0, back.stderr
        assert version(url) == [REVISION_0122]
        with sa.create_engine(url, hide_parameters=True).connect() as conn:
            assert not conn.scalar(sa.text("SELECT to_regclass(:t) IS NOT NULL"), {"t": QUARANTINE})
            assert not conn.scalar(
                sa.text("SELECT to_regclass(:t) IS NOT NULL"), {"t": MAINTENANCE}
            )

        again = alembic(url, REVISION_0124)
        assert again.returncode == 0, again.stderr
        assert version(url) == [REVISION_0124]


def test_downgrade_refuses_with_records_or_active_maintenance() -> None:
    with isolated_database("down") as url:
        assert alembic(url, REVISION_0122, command="stamp").returncode == 0
        assert alembic(url, REVISION_0124).returncode == 0
        engine = sa.create_engine(url, hide_parameters=True)
        try:
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        f"INSERT INTO {QUARANTINE} "
                        "(original_id,event_key,rule_version,original_row,actor,reason) "
                        "VALUES (gen_random_uuid(),'nr2_x',1,'{}'::jsonb,'a','r')"
                    )
                )
            denied = alembic(url, REVISION_0122, command="downgrade")
            assert denied.returncode != 0
            assert "NOTIFICATION_RULE_QUARANTINE_RECORDS_PRESENT" in denied.stderr + denied.stdout
            assert version(url) == [REVISION_0124]
            with engine.begin() as conn:
                conn.execute(sa.text(f"DELETE FROM {QUARANTINE}"))
                conn.execute(
                    sa.text(
                        f"UPDATE {MAINTENANCE} SET maintenance_on=true "
                        "WHERE control_key='notification_rule_write'"
                    )
                )
            still = alembic(url, REVISION_0122, command="downgrade")
            assert still.returncode != 0
            assert "NOTIFICATION_RULE_MAINTENANCE_ACTIVE" in still.stderr + still.stdout
            assert version(url) == [REVISION_0124]
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        f"UPDATE {MAINTENANCE} SET maintenance_on=false "
                        "WHERE control_key='notification_rule_write'"
                    )
                )
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        f"DELETE FROM {MAINTENANCE} WHERE control_key='notification_rule_write'"
                    )
                )
            missing = alembic(url, REVISION_0122, command="downgrade")
            assert missing.returncode != 0
            assert "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID" in missing.stderr + missing.stdout
            assert version(url) == [REVISION_0124]
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        f"INSERT INTO {MAINTENANCE} "
                        "(control_key, maintenance_on, updated_by, reason) "
                        "VALUES ('notification_rule_write', false, 'test', 'restore')"
                    )
                )
            allowed = alembic(url, REVISION_0122, command="downgrade")
            assert allowed.returncode == 0, allowed.stderr
            assert version(url) == [REVISION_0122]
        finally:
            engine.dispose()


def _alembic_downgrade_process(target) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env["APP_ENV"] = "test"
    env["TEST_DATABASE_URL"] = target.render_as_string(hide_password=False)
    env["PYTHONUTF8"] = "1"
    env.pop("PRODUCTION_MIGRATIONS_AUTHORIZED", None)
    return subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "alembic", "downgrade", REVISION_0122],
        cwd=BACKEND_ROOT,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _wait_for_downgrade_blocked(proc: subprocess.Popen[str], monitor) -> bool:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        with monitor.connect() as conn:
            waiting = conn.scalar(
                sa.text("SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted")
            )
        if waiting:
            return True
        time.sleep(0.2)
    return False


def test_downgrade_waits_for_advisory_lock_then_rechecks_quarantine_records() -> None:
    """t12 F-08: downgrade blocks on the shared advisory lock, then rechecks records."""

    with isolated_database("downlock") as url:
        assert alembic(url, REVISION_0122, command="stamp").returncode == 0
        assert alembic(url, REVISION_0124).returncode == 0
        engine = sa.create_engine(url, hide_parameters=True)
        monitor = sa.create_engine(url, hide_parameters=True)
        try:
            with engine.connect() as conn:
                tx = conn.begin()
                conn.execute(
                    sa.text(
                        "SELECT pg_advisory_xact_lock(hashtext('notification_rule_quarantine'))"
                    )
                )
                conn.execute(
                    sa.text(
                        f"INSERT INTO {QUARANTINE} "
                        "(original_id,event_key,rule_version,original_row,actor,reason) "
                        "VALUES (gen_random_uuid(),'nr2_lockrecord',1,'{}'::jsonb,'a','r')"
                    )
                )
                proc = _alembic_downgrade_process(url)
                try:
                    assert _wait_for_downgrade_blocked(proc, monitor)
                    assert proc.poll() is None
                    tx.commit()
                    out, err = proc.communicate(timeout=60)
                    assert proc.returncode != 0
                    assert "NOTIFICATION_RULE_QUARANTINE_RECORDS_PRESENT" in (out or "") + (
                        err or ""
                    )
                    assert version(url) == [REVISION_0124]
                    with engine.connect() as check:
                        assert check.scalar(sa.text(f"SELECT count(*) FROM {QUARANTINE}")) == 1
                        assert (
                            check.scalar(
                                sa.text(
                                    f"SELECT original_row FROM {QUARANTINE} "
                                    "WHERE event_key='nr2_lockrecord'"
                                )
                            )
                            == {}
                        )
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()
        finally:
            monitor.dispose()
            engine.dispose()


def test_downgrade_waits_for_advisory_lock_then_rechecks_active_maintenance() -> None:
    """t12 F-08: a concurrently set maintenance gate is seen after the lock is acquired."""

    with isolated_database("downlockm") as url:
        assert alembic(url, REVISION_0122, command="stamp").returncode == 0
        assert alembic(url, REVISION_0124).returncode == 0
        engine = sa.create_engine(url, hide_parameters=True)
        monitor = sa.create_engine(url, hide_parameters=True)
        try:
            with engine.connect() as conn:
                tx = conn.begin()
                conn.execute(
                    sa.text(
                        "SELECT pg_advisory_xact_lock(hashtext('notification_rule_quarantine'))"
                    )
                )
                conn.execute(
                    sa.text(
                        f"UPDATE {MAINTENANCE} SET maintenance_on=true "
                        "WHERE control_key='notification_rule_write'"
                    )
                )
                proc = _alembic_downgrade_process(url)
                try:
                    assert _wait_for_downgrade_blocked(proc, monitor)
                    assert proc.poll() is None
                    tx.commit()
                    out, err = proc.communicate(timeout=60)
                    assert proc.returncode != 0
                    assert "NOTIFICATION_RULE_MAINTENANCE_ACTIVE" in (out or "") + (err or "")
                    assert version(url) == [REVISION_0124]
                    with engine.connect() as check:
                        assert (
                            check.scalar(
                                sa.text(
                                    f"SELECT maintenance_on FROM {MAINTENANCE} "
                                    "WHERE control_key='notification_rule_write'"
                                )
                            )
                            is True
                        )
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()
        finally:
            monitor.dispose()
            engine.dispose()


def test_quarantine_only_metric_rows_and_record_shape(session) -> None:
    old = _insert_template(session, document=_old_document(), title="旧库存草稿")
    metric = _insert_template(session, document=_metric_document(), title="采购逾期草稿")
    session.commit()

    result = quarantine_ops.quarantine_metric_rules(session, actor="alice", reason="rollback drill")
    session.commit()
    assert result == {"quarantined": 1}
    assert quarantine_ops.maintenance_on(session) is True
    rows = (
        session.execute(sa.text(f"SELECT * FROM {QUARANTINE} ORDER BY quarantined_at"))
        .mappings()
        .all()
    )
    assert len(rows) == 1
    record = rows[0]
    assert str(record["original_id"]) == str(metric["id"])
    assert record["event_key"] == metric["event_key"]
    assert record["rule_version"] == 1
    assert record["actor"] == "alice"
    assert record["reason"] == "rollback drill"
    assert record["restore_status"] == "quarantined"
    assert str(record["original_row"]["id"]) == str(metric["id"])
    assert "body_template" in record["original_row"]

    remaining = (
        session.execute(
            sa.text(
                "SELECT event_key FROM biz_notification_templates WHERE left(event_key,4)='nr2_'"
            )
        )
        .scalars()
        .all()
    )
    assert remaining == [old["event_key"]]

    again = quarantine_ops.quarantine_metric_rules(session, actor="alice", reason="rollback drill")
    session.commit()
    assert again == {"quarantined": 0}
    assert session.execute(sa.text(f"SELECT count(*) FROM {QUARANTINE}")).scalar() == 1

    restored = quarantine_ops.restore_quarantined_rules(session, actor="bob", reason="restore")
    session.commit()
    assert restored["restored"] == 1
    assert (
        session.execute(sa.text(f"SELECT restore_status FROM {QUARANTINE}")).scalar() == "restored"
    )
    got = (
        session.execute(
            sa.text(
                "SELECT id,event_key,title,body_template,version "
                "FROM biz_notification_templates WHERE event_key=:k"
            ),
            {"k": metric["event_key"]},
        )
        .mappings()
        .one()
    )
    assert str(got["id"]) == str(metric["id"])
    assert got["title"] == "采购逾期草稿"
    assert got["version"] == 1
    assert got["body_template"] == metric["body_template"]

    again_restore = quarantine_ops.restore_quarantined_rules(session, actor="bob", reason="restore")
    session.commit()
    assert again_restore == {"restored": 0, "replaced": 0, "already_present": 0, "conflicts": 0}


def test_quarantine_failure_rolls_back_everything(session, monkeypatch) -> None:
    metric = _insert_template(session, document=_metric_document(), title="采购逾期草稿")
    session.commit()
    original_execute = session.execute

    def boom(statement, *args, **kwargs):
        if "DELETE FROM biz_notification_templates" in str(statement):
            raise RuntimeError("injected-quarantine-failure")
        return original_execute(statement, *args, **kwargs)

    monkeypatch.setattr(session, "execute", boom)
    with pytest.raises(RuntimeError, match="injected-quarantine-failure"):
        quarantine_ops.quarantine_metric_rules(session, actor="alice", reason="drill")
    session.rollback()
    monkeypatch.setattr(session, "execute", original_execute)

    assert (
        session.execute(
            sa.text("SELECT count(*) FROM biz_notification_templates WHERE event_key=:k"),
            {"k": metric["event_key"]},
        ).scalar()
        == 1
    )
    assert session.execute(sa.text(f"SELECT count(*) FROM {QUARANTINE}")).scalar() == 0
    assert quarantine_ops.maintenance_on(session) is False


def test_restore_version_conflicts_are_recorded_not_silently_overwritten(session) -> None:
    # four quarantined metric rules, one per conflict scenario
    targets = []
    for i in range(4):
        row = _insert_template(session, document=_metric_document(name=f"规则{i}"))
        targets.append(row)
    session.commit()
    assert (
        quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r")["quarantined"] == 4
    )
    session.commit()

    # 1) existing lower version -> replaced by quarantine version (higher).
    #    The existing row must be a legal same-identity same-metric document: same
    #    original id and a valid metric document (t12 F-01 corrected expectation).
    t0 = targets[0]
    _insert_template(
        session,
        document=_metric_document(name="低版本同指标", version=0),
        title="lower",
        version=0,
        ident=t0["id"],
    )
    # 2) existing higher version -> kept and recorded conflict
    t1 = targets[1]
    _insert_template(
        session,
        document=_metric_document(name="高版本同指标", version=99),
        title="higher",
        version=99,
        ident=t1["id"],
    )
    # 3) same version different content -> conflict, no overwrite
    t2 = targets[2]
    _insert_template(
        session,
        document=_metric_document(name="同版不同内容", version=1),
        title="same",
        version=1,
        ident=t2["id"],
    )
    # 4) same version identical content -> already_present
    t3 = targets[3]
    session.execute(
        sa.text(
            "INSERT INTO biz_notification_templates "
            "(id,event_key,title,body_template,enabled,updated_by,version) "
            "VALUES (:id,:k,:title,:body,false,'seed',1)"
        ),
        {"id": t3["id"], "k": t3["event_key"], "title": t3["title"], "body": t3["body_template"]},
    )
    session.commit()

    result = quarantine_ops.restore_quarantined_rules(session, actor="bob", reason="restore")
    session.commit()
    assert result == {"restored": 0, "replaced": 1, "already_present": 1, "conflicts": 2}

    statuses = {
        str(row["event_key"]): dict(row)
        for row in session.execute(sa.text(f"SELECT * FROM {QUARANTINE}")).mappings().all()
    }
    assert statuses[t0["event_key"]]["restore_status"] == "replaced"
    assert (
        statuses[t0["event_key"]]["conflict_detail"]["reason"] == "EXISTING_LOWER_VERSION_REPLACED"
    )
    assert statuses[t1["event_key"]]["restore_status"] == "conflict"
    assert statuses[t1["event_key"]]["conflict_detail"]["reason"] == "EXISTING_HIGHER_VERSION_KEPT"
    assert statuses[t2["event_key"]]["restore_status"] == "conflict"
    assert (
        statuses[t2["event_key"]]["conflict_detail"]["reason"] == "SAME_VERSION_DIFFERENT_CONTENT"
    )
    assert statuses[t3["event_key"]]["restore_status"] == "already_present"

    kept = (
        session.execute(
            sa.text(
                "SELECT title,body_template,version FROM biz_notification_templates "
                "WHERE event_key=:k"
            ),
            {"k": t1["event_key"]},
        )
        .mappings()
        .one()
    )
    assert kept["title"] == "higher" and kept["version"] == 99
    unchanged = session.execute(
        sa.text("SELECT body_template FROM biz_notification_templates WHERE event_key=:k"),
        {"k": t2["event_key"]},
    ).scalar()
    assert unchanged == _metric_document(name="同版不同内容", version=1)
    replaced = session.execute(
        sa.text("SELECT version FROM biz_notification_templates WHERE event_key=:k"),
        {"k": t0["event_key"]},
    ).scalar()
    assert replaced == 1
    assert quarantine_ops.unresolved_count(session) == 2


def test_restore_conflict_matrix_rejects_cross_type_identity_corrupt_and_metric_mismatch(
    session,
) -> None:
    """t12 F-01: any identity/type/metric/document mismatch is conflict, never replaced."""

    targets = [
        _insert_template(session, document=_metric_document(name=f"冲突矩阵{i}")) for i in range(7)
    ]
    session.commit()
    assert (
        quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r")["quarantined"] == 7
    )
    session.commit()

    # 0) Codex repro: an existing legacy inventory_alert row, different id, lower version.
    _insert_template(
        session,
        document=_old_document(),
        title="旧库存草稿",
        version=0,
        ident=uuid4(),
        event_key=targets[0]["event_key"],
    )
    # 1) different original_id, same metric, lower version -> must not overwrite.
    _insert_template(
        session,
        document=_metric_document(name="同指标不同标识", version=0),
        title="other-id",
        version=0,
        ident=uuid4(),
        event_key=targets[1]["event_key"],
    )
    # 2) corrupted existing document.
    _insert_template(
        session, document="{not-json", title="corrupt", version=0, ident=targets[2]["id"]
    )
    # 3) metric_key mismatch (unapproved other metric).
    mismatch_spec = metric_rule_dict(
        name="指标不一致", metric_key="pmc_purchase_board.other_metric"
    )
    _insert_template(
        session,
        document=_document_from_spec(mismatch_spec),
        title="metric-mismatch",
        version=0,
        ident=targets[3]["id"],
    )
    # 4) quarantine snapshot identity mismatch: original_row.id != record.original_id.
    # 5) quarantine snapshot document corrupt.
    # 6) quarantine snapshot is not a metric_alert document.
    records = {
        str(row["event_key"]): dict(row)
        for row in session.execute(sa.text(f"SELECT * FROM {QUARANTINE}")).mappings().all()
    }
    mutations = (
        (4, lambda doc: {**doc, "id": str(uuid4())}),
        (5, lambda doc: {**doc, "body_template": "{}"}),
        (6, lambda doc: {**doc, "body_template": _old_document()}),
    )
    for index, mutate in mutations:
        record = records[targets[index]["event_key"]]
        original = dict(record["original_row"])
        original.update(mutate(original))
        session.execute(
            sa.text(f"UPDATE {QUARANTINE} SET original_row=CAST(:doc AS jsonb) WHERE id=:id"),
            {"doc": json.dumps(original, ensure_ascii=False), "id": record["id"]},
        )
    session.commit()

    snapshots_before = {
        str(row["event_key"]): row["original_row"]
        for row in session.execute(sa.text(f"SELECT * FROM {QUARANTINE}")).mappings().all()
    }
    existing_before = {
        str(row["event_key"]): dict(row)
        for row in session.execute(
            sa.text(
                "SELECT id,event_key,title,body_template,version FROM biz_notification_templates"
            )
        )
        .mappings()
        .all()
    }
    assert len(existing_before) == 4

    result = quarantine_ops.restore_quarantined_rules(session, actor="bob", reason="restore")
    session.commit()
    assert result == {"restored": 0, "replaced": 0, "already_present": 0, "conflicts": 7}

    statuses = {
        str(row["event_key"]): dict(row)
        for row in session.execute(sa.text(f"SELECT * FROM {QUARANTINE}")).mappings().all()
    }
    expected_reasons = {
        targets[0]["event_key"]: "EXISTING_RULE_TYPE_MISMATCH",
        targets[1]["event_key"]: "EXISTING_ORIGINAL_ID_MISMATCH",
        targets[2]["event_key"]: "EXISTING_DOCUMENT_CORRUPT",
        targets[3]["event_key"]: "EXISTING_METRIC_KEY_MISMATCH",
        targets[4]["event_key"]: "QUARANTINE_SNAPSHOT_IDENTITY_MISMATCH",
        targets[5]["event_key"]: "QUARANTINE_ORIGINAL_DOCUMENT_CORRUPT",
        targets[6]["event_key"]: "QUARANTINE_ORIGINAL_RULE_TYPE_MISMATCH",
    }
    for key, reason in expected_reasons.items():
        assert statuses[key]["restore_status"] == "conflict"
        assert statuses[key]["conflict_detail"]["reason"] == reason
        assert statuses[key]["conflict_detail"]["evidence"]
        assert statuses[key]["original_row"] == snapshots_before[key]

    existing_after = {
        str(row["event_key"]): dict(row)
        for row in session.execute(
            sa.text(
                "SELECT id,event_key,title,body_template,version FROM biz_notification_templates"
            )
        )
        .mappings()
        .all()
    }
    assert existing_after == existing_before
    assert quarantine_ops.unresolved_count(session) == 7


def test_missing_maintenance_control_record_fails_closed_and_is_not_recreated(session) -> None:
    """t12 F-02: a missing trusted control record must not silently allow writes."""

    _insert_template(session, document=_metric_document(name="维护状态规则"))
    session.commit()
    quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r")
    session.commit()
    assert quarantine_ops.maintenance_on(session) is True

    session.execute(
        sa.text(f"DELETE FROM {MAINTENANCE} WHERE control_key='notification_rule_write'")
    )
    session.commit()
    try:
        assert session.execute(sa.text(f"SELECT count(*) FROM {MAINTENANCE}")).scalar() == 0
        with pytest.raises(quarantine_ops.QuarantineError) as state_error:
            quarantine_ops.maintenance_on(session)
        assert state_error.value.code == "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID"

        with pytest.raises(quarantine_ops.QuarantineError) as blocked:
            quarantine_ops.assert_writes_allowed(session)
        assert blocked.value.code == "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID"

        with pytest.raises(quarantine_ops.QuarantineError) as no_update:
            quarantine_ops.set_maintenance(session, False, "bob", "try")
        assert no_update.value.code == "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID"
        assert session.execute(sa.text(f"SELECT count(*) FROM {MAINTENANCE}")).scalar() == 0

        with pytest.raises(quarantine_ops.QuarantineError) as quarantining:
            quarantine_ops.quarantine_metric_rules(session, actor="bob", reason="try")
        assert quarantining.value.code == "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID"
        assert session.execute(sa.text(f"SELECT count(*) FROM {MAINTENANCE}")).scalar() == 0

        status = quarantine_ops.quarantine_status(session)
        assert status["maintenance_state_valid"] is False
        assert status["maintenance_on"] is None
    finally:
        session.execute(
            sa.text(
                f"INSERT INTO {MAINTENANCE} (control_key, maintenance_on, updated_by, reason) "
                "VALUES ('notification_rule_write', true, 'test-restore', 'restore control row') "
                "ON CONFLICT (control_key) DO UPDATE SET maintenance_on=EXCLUDED.maintenance_on"
            )
        )
        session.commit()
    assert quarantine_ops.maintenance_on(session) is True
    assert quarantine_ops.quarantine_status(session)["maintenance_state_valid"] is True


def _make_restore_conflict(
    session,
    name: str,
    *,
    existing_document: str | None = None,
    existing_version: int = 99,
    existing_ident=None,
) -> tuple[dict, dict]:
    """Quarantine a metric draft, put a conflicting row in place, restore -> conflict."""

    target = _insert_template(session, document=_metric_document(name=name))
    session.commit()
    quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r")
    session.commit()
    _insert_template(
        session,
        document=existing_document
        if existing_document is not None
        else _metric_document(name=f"{name}高版", version=existing_version),
        title="existing",
        version=existing_version,
        ident=existing_ident if existing_ident is not None else target["id"],
        event_key=target["event_key"],
    )
    session.commit()
    quarantine_ops.restore_quarantined_rules(session, actor="bob", reason="restore")
    session.commit()
    record = (
        session.execute(
            sa.text(f"SELECT * FROM {QUARANTINE} WHERE event_key=:k"),
            {"k": target["event_key"]},
        )
        .mappings()
        .one()
    )
    return target, dict(record)


def test_resolve_conflict_keep_existing_then_restore_original_flow(session) -> None:
    """t12 F-04: controlled resolution records evidence and unblocks end-maintenance."""

    target, record = _make_restore_conflict(session, "保留现有")
    assert record["restore_status"] == "conflict"
    assert record["conflict_detail"]["reason"] == "EXISTING_HIGHER_VERSION_KEPT"
    assert quarantine_ops.unresolved_count(session) == 1

    kept = quarantine_ops.resolve_quarantine_conflicts(
        session, actor="carol", reason="keep current", resolution="keep-existing"
    )
    session.commit()
    assert kept == {
        "resolved": 1,
        "kept_existing": 1,
        "restored_original": 0,
        "already_resolved": 0,
    }
    after = (
        session.execute(sa.text(f"SELECT * FROM {QUARANTINE} WHERE id=:id"), {"id": record["id"]})
        .mappings()
        .one()
    )
    assert after["restore_status"] == "conflict_kept_existing"
    detail = after["conflict_detail"]
    assert detail["reason"] == "EXISTING_HIGHER_VERSION_KEPT"
    assert detail["resolution"] == "keep-existing"
    assert detail["resolved_by"] == "carol"
    assert detail["resolution_reason"] == "keep current"
    assert detail["resolved_at"]
    assert detail["resolution_evidence"]["existing_version"] == 99
    assert detail["resolution_evidence"]["quarantine_version"] == 1
    assert detail["evidence"]
    kept_row = (
        session.execute(
            sa.text("SELECT version FROM biz_notification_templates WHERE event_key=:k"),
            {"k": target["event_key"]},
        )
        .scalars()
        .one()
    )
    assert kept_row == 99
    assert quarantine_ops.unresolved_count(session) == 0

    # Repeating the same resolution is idempotent, addressed by --record-id.
    repeated = quarantine_ops.resolve_quarantine_conflicts(
        session,
        actor="carol",
        reason="keep current",
        resolution="keep-existing",
        record_id=str(record["id"]),
    )
    assert repeated == {
        "resolved": 0,
        "kept_existing": 0,
        "restored_original": 0,
        "already_resolved": 1,
    }
    assert (
        quarantine_ops.resolve_quarantine_conflicts(
            session, actor="carol", reason="again", resolution="keep-existing"
        )["resolved"]
        == 0
    )

    # A legal conflict may be restored to the quarantined snapshot only with confirmation.
    target2, record2 = _make_restore_conflict(session, "恢复原版")
    with pytest.raises(quarantine_ops.QuarantineError) as missing_confirm:
        quarantine_ops.resolve_quarantine_conflicts(
            session, actor="carol", reason="restore", resolution="restore-original"
        )
    assert (
        missing_confirm.value.code
        == "NOTIFICATION_RULE_QUARANTINE_CONFIRM_RESTORE_ORIGINAL_REQUIRED"
    )
    still = (
        session.execute(
            sa.text(f"SELECT restore_status FROM {QUARANTINE} WHERE id=:id"), {"id": record2["id"]}
        )
        .scalars()
        .one()
    )
    assert still == "conflict"

    restored = quarantine_ops.resolve_quarantine_conflicts(
        session,
        actor="carol",
        reason="restore original",
        resolution="restore-original",
        confirm_restore_original=True,
    )
    session.commit()
    assert restored == {
        "resolved": 1,
        "kept_existing": 0,
        "restored_original": 1,
        "already_resolved": 0,
    }
    after2 = (
        session.execute(sa.text(f"SELECT * FROM {QUARANTINE} WHERE id=:id"), {"id": record2["id"]})
        .mappings()
        .one()
    )
    assert after2["restore_status"] == "conflict_restored_original"
    assert after2["conflict_detail"]["resolution"] == "restore-original"
    assert after2["conflict_detail"]["resolution_evidence"]["resolved_version"] == 1
    row = (
        session.execute(
            sa.text(
                "SELECT title,body_template,version FROM biz_notification_templates "
                "WHERE event_key=:k"
            ),
            {"k": target2["event_key"]},
        )
        .mappings()
        .one()
    )
    assert row["body_template"] == target2["body_template"]
    assert row["version"] == 1
    assert quarantine_ops.unresolved_count(session) == 0

    quarantine_ops.set_maintenance(session, False, "bob", "done")
    session.commit()
    quarantine_ops.assert_writes_allowed(session)


def test_resolve_conflict_never_force_restores_illegal_conflicts(session) -> None:
    """Cross-type / identity-mismatch conflicts are never force-restorable."""

    target, record = _make_restore_conflict(
        session,
        "跨型冲突",
        existing_document=_old_document(),
        existing_version=0,
        existing_ident=uuid4(),
    )
    assert record["restore_status"] == "conflict"
    assert record["conflict_detail"]["reason"] == "EXISTING_RULE_TYPE_MISMATCH"
    with pytest.raises(quarantine_ops.QuarantineError) as not_restorable:
        quarantine_ops.resolve_quarantine_conflicts(
            session,
            actor="carol",
            reason="force",
            resolution="restore-original",
            confirm_restore_original=True,
        )
    assert not_restorable.value.code == "NOTIFICATION_RULE_QUARANTINE_CONFLICT_NOT_RESTORABLE"
    session.rollback()
    unchanged = (
        session.execute(
            sa.text(f"SELECT restore_status FROM {QUARANTINE} WHERE id=:id"), {"id": record["id"]}
        )
        .scalars()
        .one()
    )
    assert unchanged == "conflict"

    kept = quarantine_ops.resolve_quarantine_conflicts(
        session, actor="carol", reason="accept", resolution="keep-existing"
    )
    session.commit()
    assert kept["resolved"] == 1

    # Identity-mismatched conflict (different original_id) is also not force-restorable.
    target2, record2 = _make_restore_conflict(
        session,
        "不同标识冲突",
        existing_document=_metric_document(name="同指标其他标识", version=0),
        existing_version=0,
        existing_ident=uuid4(),
    )
    assert record2["conflict_detail"]["reason"] == "EXISTING_ORIGINAL_ID_MISMATCH"
    with pytest.raises(quarantine_ops.QuarantineError) as not_restorable2:
        quarantine_ops.resolve_quarantine_conflicts(
            session,
            actor="carol",
            reason="force",
            resolution="restore-original",
            confirm_restore_original=True,
        )
    assert not_restorable2.value.code == "NOTIFICATION_RULE_QUARANTINE_CONFLICT_NOT_RESTORABLE"
    session.rollback()


def test_resolve_conflict_failure_rolls_back_partial_resolution(session, monkeypatch) -> None:
    """A failure mid-resolution rolls the whole transaction back."""

    first_target, first = _make_restore_conflict(session, "回滚甲")
    second_target, second = _make_restore_conflict(session, "回滚乙")
    before = {
        str(row["event_key"]): int(row["version"])
        for row in session.execute(
            sa.text("SELECT event_key,version FROM biz_notification_templates")
        )
        .mappings()
        .all()
    }
    real_replace = quarantine_ops._replace_row
    calls = {"count": 0}

    def boom(ses, original):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("injected-resolve-failure")
        return real_replace(ses, original)

    monkeypatch.setattr(quarantine_ops, "_replace_row", boom)
    with pytest.raises(RuntimeError, match="injected-resolve-failure"):
        quarantine_ops.resolve_quarantine_conflicts(
            session,
            actor="carol",
            reason="restore",
            resolution="restore-original",
            confirm_restore_original=True,
        )
    session.rollback()
    monkeypatch.setattr(quarantine_ops, "_replace_row", real_replace)

    statuses = {
        str(row["id"]): row["restore_status"]
        for row in session.execute(
            sa.text(f"SELECT id,restore_status FROM {QUARANTINE}")
        ).mappings()
    }
    assert statuses[str(first["id"])] == "conflict"
    assert statuses[str(second["id"])] == "conflict"
    after = {
        str(row["event_key"]): int(row["version"])
        for row in session.execute(
            sa.text("SELECT event_key,version FROM biz_notification_templates")
        )
        .mappings()
        .all()
    }
    assert after == before
    assert quarantine_ops.unresolved_count(session) == 2


def test_resolve_conflict_waits_for_shared_advisory_lock(session, engine) -> None:
    """t12 F-04 concurrency: resolution is serialized by the shared advisory lock."""

    from concurrent.futures import ThreadPoolExecutor

    _make_restore_conflict(session, "并发冲突")
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    blocker = engine.connect()
    tx = blocker.begin()
    blocker.execute(
        sa.text("SELECT pg_advisory_xact_lock(hashtext('notification_rule_quarantine'))")
    )

    def resolve() -> dict[str, int]:
        with factory() as worker_session:
            result = quarantine_ops.resolve_quarantine_conflicts(
                worker_session,
                actor="carol",
                reason="concurrent resolve",
                resolution="keep-existing",
            )
            worker_session.commit()
            return result

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(resolve)
            deadline = time.monotonic() + 15
            waiting = 0
            while time.monotonic() < deadline and not future.done():
                with engine.connect() as monitor_conn:
                    waiting = monitor_conn.scalar(
                        sa.text(
                            "SELECT count(*) FROM pg_locks "
                            "WHERE locktype='advisory' AND NOT granted"
                        )
                    )
                if waiting:
                    break
                time.sleep(0.2)
            assert waiting
            assert not future.done()
            tx.commit()
            assert future.result(timeout=30)["resolved"] == 1
    finally:
        if tx.is_active:
            tx.rollback()
        blocker.close()

    status = (
        session.execute(
            sa.text(
                f"SELECT restore_status FROM {QUARANTINE} WHERE restore_status LIKE 'conflict%'"
            )
        )
        .scalars()
        .all()
    )
    assert status == ["conflict_kept_existing"]


def test_resolve_conflict_restore_original_allows_same_version_legal_conflict(session) -> None:
    """A same-version-different-content conflict is legal and explicitly restorable."""

    target, record = _make_restore_conflict(
        session,
        "同版合法冲突",
        existing_document=_metric_document(name="另一份同版草稿", version=1),
        existing_version=1,
    )
    assert record["restore_status"] == "conflict"
    assert record["conflict_detail"]["reason"] == "SAME_VERSION_DIFFERENT_CONTENT"
    result = quarantine_ops.resolve_quarantine_conflicts(
        session,
        actor="carol",
        reason="explicit restore",
        resolution="restore-original",
        confirm_restore_original=True,
    )
    session.commit()
    assert result["restored_original"] == 1
    row = (
        session.execute(
            sa.text(
                "SELECT body_template,version FROM biz_notification_templates WHERE event_key=:k"
            ),
            {"k": target["event_key"]},
        )
        .mappings()
        .one()
    )
    assert row["body_template"] == target["body_template"]
    assert row["version"] == 1


def test_legacy_reader_and_legacy_endpoints_after_quarantine(session, engine, monkeypatch) -> None:
    """Old reader (no registry support) cannot read metric_alert rows before quarantine."""

    def old_reader_list() -> list[str]:
        rows = session.execute(
            sa.text(
                "SELECT event_key,body_template FROM biz_notification_templates "
                "WHERE left(event_key,4)='nr2_'"
            )
        ).all()
        out = []
        for key, body in rows:
            spec = json.loads(body)["spec"]
            if spec.get("event_key") == "metric_alert":
                raise RuntimeError("RULE_STORAGE_CORRUPT")
            out.append(key)
        return out

    _insert_template(session, document=_metric_document(), title="采购逾期草稿")
    old = _insert_template(session, document=_old_document(), title="旧库存草稿")
    session.commit()
    with pytest.raises(RuntimeError, match="RULE_STORAGE_CORRUPT"):
        old_reader_list()

    quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r")
    session.commit()
    assert old_reader_list() == [old["event_key"]]

    from app.core.auth import Principal, get_optional_principal
    from app.core.config import get_settings
    from app.main import create_app
    from app.modules.business_connectors import router as bc_router

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("TEST_DATABASE_URL", str(engine.url.render_as_string(hide_password=False)))
    get_settings.cache_clear()
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(bc_router, "get_session_factory", lambda: factory)
    app = create_app()
    app.dependency_overrides[get_optional_principal] = lambda: Principal("tester", frozenset({"*"}))
    from fastapi.testclient import TestClient

    client = TestClient(app, raise_server_exceptions=False)
    listed = client.get("/api/business-rules/connectors/templates/list")
    assert listed.status_code == 200
    assert all(not item["event_key"].startswith("nr2_") for item in listed.json()["data"])

    queued = client.post(
        "/api/business-rules/connectors/notifications/queue",
        json={"event_key": "metric_alert", "source_event_id": "evt-synthetic-0001", "text": "x"},
    )
    assert queued.status_code == 422
    assert queued.json()["error"]["code"] == "EVENT_NOT_ALLOWED"
    get_settings.cache_clear()


def test_quarantine_snapshot_accepts_historical_dual_uuid_identity(session) -> None:
    """T14 F-09: a historic row whose db id differs from the event_key suffix is legal."""

    db_id = uuid4()
    suffix = uuid4()
    event_key = "nr2_" + suffix.hex
    assert str(db_id) != str(suffix)
    target = _insert_template(
        session,
        document=_metric_document(name="历史双UUID草稿"),
        ident=db_id,
        event_key=event_key,
    )
    session.commit()

    assert quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r") == {
        "quarantined": 1
    }
    session.commit()
    record = (
        session.execute(sa.text(f"SELECT * FROM {QUARANTINE} WHERE event_key=:k"), {"k": event_key})
        .mappings()
        .one()
    )
    assert str(record["original_id"]) == str(db_id)
    assert record["event_key"] == event_key

    result = quarantine_ops.restore_quarantined_rules(session, actor="bob", reason="restore")
    session.commit()
    assert result == {"restored": 1, "replaced": 0, "already_present": 0, "conflicts": 0}
    row = (
        session.execute(
            sa.text(
                "SELECT id::text AS id, event_key, title, body_template, enabled, version "
                "FROM biz_notification_templates WHERE event_key=:k"
            ),
            {"k": event_key},
        )
        .mappings()
        .one()
    )
    assert row["id"] == str(db_id)
    assert row["event_key"] == event_key
    assert row["title"] == target["title"]
    assert row["body_template"] == target["body_template"]
    assert row["enabled"] is False
    assert row["version"] == 1
    assert (
        session.execute(
            sa.text(f"SELECT restore_status FROM {QUARANTINE} WHERE event_key=:k"),
            {"k": event_key},
        ).scalar()
        == "restored"
    )


def test_quarantine_snapshot_identity_mismatch_rejects_id_and_event_key(session) -> None:
    """T14 F-09: true id / event_key identity mismatches are still conflicts."""

    targets = [
        _insert_template(session, document=_metric_document(name=f"身份冲突{i}")) for i in range(2)
    ]
    session.commit()
    assert quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r") == {
        "quarantined": 2
    }
    session.commit()
    records = {
        str(row["event_key"]): dict(row)
        for row in session.execute(sa.text(f"SELECT * FROM {QUARANTINE}")).mappings().all()
    }
    for index, field, value in (
        (0, "id", str(uuid4())),
        (1, "event_key", "nr2_" + uuid4().hex),
    ):
        record = records[targets[index]["event_key"]]
        original = dict(record["original_row"])
        original[field] = value
        session.execute(
            sa.text(f"UPDATE {QUARANTINE} SET original_row=CAST(:doc AS jsonb) WHERE id=:id"),
            {"doc": json.dumps(original, ensure_ascii=False), "id": record["id"]},
        )
    session.commit()

    result = quarantine_ops.restore_quarantined_rules(session, actor="bob", reason="restore")
    session.commit()
    assert result == {"restored": 0, "replaced": 0, "already_present": 0, "conflicts": 2}
    statuses = {
        str(row["event_key"]): dict(row)
        for row in session.execute(sa.text(f"SELECT * FROM {QUARANTINE}")).mappings().all()
    }
    for index in (0, 1):
        detail = statuses[targets[index]["event_key"]]["conflict_detail"]
        assert detail["reason"] == "QUARANTINE_SNAPSHOT_IDENTITY_MISMATCH"
    assert "original_id" in statuses[targets[0]["event_key"]]["conflict_detail"]["evidence"]
    assert "event_key" in statuses[targets[1]["event_key"]]["conflict_detail"]["evidence"]
    assert "event_key_from_original_id" not in statuses[targets[0]["event_key"]]["conflict_detail"]
    assert session.execute(sa.text("SELECT count(*) FROM biz_notification_templates")).scalar() == 0
    assert quarantine_ops.unresolved_count(session) == 2


def test_resolve_conflict_keep_existing_requires_existing_row(session) -> None:
    """T14 F-10: keep-existing with a missing target is rejected, not falsely resolved."""

    target, record = _make_restore_conflict(session, "缺失目标")
    assert record["restore_status"] == "conflict"
    before_detail = record["conflict_detail"]
    session.execute(
        sa.text("DELETE FROM biz_notification_templates WHERE event_key=:k"),
        {"k": target["event_key"]},
    )
    session.commit()

    with pytest.raises(quarantine_ops.QuarantineError) as missing:
        quarantine_ops.resolve_quarantine_conflicts(
            session, actor="carol", reason="keep current", resolution="keep-existing"
        )
    assert missing.value.code == "NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND"
    session.rollback()
    after = (
        session.execute(sa.text(f"SELECT * FROM {QUARANTINE} WHERE id=:id"), {"id": record["id"]})
        .mappings()
        .one()
    )
    assert after["restore_status"] == "conflict"
    assert after["conflict_detail"] == before_detail
    assert quarantine_ops.unresolved_count(session) == 1
    assert quarantine_ops.maintenance_on(session) is True
    with pytest.raises(quarantine_ops.QuarantineError) as cannot_end:
        quarantine_ops.set_maintenance(session, False, "bob", "end")
    assert cannot_end.value.code == "NOTIFICATION_RULE_QUARANTINE_UNRESOLVED_RECORDS"
    session.rollback()
    assert quarantine_ops.maintenance_on(session) is True


def test_resolve_conflict_keep_existing_batch_is_atomic_when_target_missing(session) -> None:
    """T14 F-10: a batch with one unprocessable item makes no partial change."""

    first_target, first_record = _make_restore_conflict(session, "批量甲")
    second_target, second_record = _make_restore_conflict(session, "批量乙")
    session.execute(
        sa.text("DELETE FROM biz_notification_templates WHERE event_key=:k"),
        {"k": second_target["event_key"]},
    )
    session.commit()

    with pytest.raises(quarantine_ops.QuarantineError) as missing:
        quarantine_ops.resolve_quarantine_conflicts(
            session, actor="carol", reason="keep batch", resolution="keep-existing"
        )
    assert missing.value.code == "NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND"
    session.rollback()
    statuses = {
        str(row["id"]): row["restore_status"]
        for row in session.execute(
            sa.text(f"SELECT id, restore_status FROM {QUARANTINE}")
        ).mappings()
    }
    assert statuses[str(first_record["id"])] == "conflict"
    assert statuses[str(second_record["id"])] == "conflict"
    assert quarantine_ops.unresolved_count(session) == 2
    assert (
        session.execute(
            sa.text("SELECT version FROM biz_notification_templates WHERE event_key=:k"),
            {"k": first_target["event_key"]},
        ).scalar()
        == 99
    )


def test_resolve_conflict_keep_existing_rechecks_existing_after_lock(session, engine) -> None:
    """T14 F-10: the existing row is re-read inside the advisory-lock transaction."""

    from concurrent.futures import ThreadPoolExecutor

    target, record = _make_restore_conflict(session, "锁内重查")
    assert record["restore_status"] == "conflict"
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    blocker = engine.connect()
    tx = blocker.begin()
    blocker.execute(
        sa.text("SELECT pg_advisory_xact_lock(hashtext('notification_rule_quarantine'))")
    )
    blocker.execute(
        sa.text("DELETE FROM biz_notification_templates WHERE event_key=:k"),
        {"k": target["event_key"]},
    )

    def resolve() -> str:
        with factory() as worker_session:
            try:
                quarantine_ops.resolve_quarantine_conflicts(
                    worker_session,
                    actor="carol",
                    reason="concurrent keep",
                    resolution="keep-existing",
                )
            except quarantine_ops.QuarantineError as exc:
                worker_session.rollback()
                return exc.code
            worker_session.commit()
            return "resolved"

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(resolve)
            deadline = time.monotonic() + 15
            waiting = 0
            while time.monotonic() < deadline and not future.done():
                with engine.connect() as monitor_conn:
                    waiting = monitor_conn.scalar(
                        sa.text(
                            "SELECT count(*) FROM pg_locks "
                            "WHERE locktype='advisory' AND NOT granted"
                        )
                    )
                if waiting:
                    break
                time.sleep(0.2)
            assert waiting
            assert not future.done()
            tx.commit()
            assert (
                future.result(timeout=30)
                == "NOTIFICATION_RULE_QUARANTINE_CONFLICT_EXISTING_NOT_FOUND"
            )
    finally:
        if tx.is_active:
            tx.rollback()
        blocker.close()

    after = (
        session.execute(
            sa.text(f"SELECT restore_status FROM {QUARANTINE} WHERE id=:id"),
            {"id": record["id"]},
        )
        .mappings()
        .one()
    )
    assert after["restore_status"] == "conflict"
    assert quarantine_ops.unresolved_count(session) == 1


def test_restore_requires_active_maintenance_state(session) -> None:
    """T14 F-11: restore must refuse when the control record says maintenance is off."""

    _insert_template(session, document=_metric_document(name="维护关闭恢复"))
    session.commit()
    assert quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r") == {
        "quarantined": 1
    }
    session.commit()
    session.execute(
        sa.text(
            f"UPDATE {MAINTENANCE} SET maintenance_on=false "
            "WHERE control_key='notification_rule_write'"
        )
    )
    session.commit()

    with pytest.raises(quarantine_ops.QuarantineError) as blocked:
        quarantine_ops.restore_quarantined_rules(session, actor="b", reason="r")
    assert blocked.value.code == "NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE"
    session.rollback()
    assert (
        session.execute(sa.text(f"SELECT restore_status FROM {QUARANTINE}")).scalar()
        == "quarantined"
    )
    assert quarantine_ops.unresolved_count(session) == 1
    assert session.execute(sa.text("SELECT count(*) FROM biz_notification_templates")).scalar() == 0

    session.execute(
        sa.text(
            f"UPDATE {MAINTENANCE} SET maintenance_on=true "
            "WHERE control_key='notification_rule_write'"
        )
    )
    session.commit()
    assert quarantine_ops.restore_quarantined_rules(session, actor="b", reason="r")["restored"] == 1


def test_resolve_requires_active_maintenance_state(session) -> None:
    """T14 F-11: resolve-conflict must refuse when maintenance is off."""

    target, record = _make_restore_conflict(session, "维护关闭解除")
    assert record["restore_status"] == "conflict"
    session.execute(
        sa.text(
            f"UPDATE {MAINTENANCE} SET maintenance_on=false "
            "WHERE control_key='notification_rule_write'"
        )
    )
    session.commit()

    with pytest.raises(quarantine_ops.QuarantineError) as blocked:
        quarantine_ops.resolve_quarantine_conflicts(
            session, actor="carol", reason="keep", resolution="keep-existing"
        )
    assert blocked.value.code == "NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE"
    session.rollback()
    assert (
        session.execute(
            sa.text(f"SELECT restore_status FROM {QUARANTINE} WHERE id=:id"), {"id": record["id"]}
        ).scalar()
        == "conflict"
    )
    assert quarantine_ops.unresolved_count(session) == 1

    session.execute(
        sa.text(
            f"UPDATE {MAINTENANCE} SET maintenance_on=true "
            "WHERE control_key='notification_rule_write'"
        )
    )
    session.commit()
    assert (
        quarantine_ops.resolve_quarantine_conflicts(
            session, actor="carol", reason="keep", resolution="keep-existing"
        )["resolved"]
        == 1
    )


def test_restore_fails_closed_when_maintenance_control_record_missing(session) -> None:
    """T14 F-11: missing control record stays NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID."""

    _insert_template(session, document=_metric_document(name="缺控制行恢复"))
    session.commit()
    quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r")
    session.commit()
    session.execute(
        sa.text(f"DELETE FROM {MAINTENANCE} WHERE control_key='notification_rule_write'")
    )
    session.commit()
    try:
        with pytest.raises(quarantine_ops.QuarantineError) as invalid:
            quarantine_ops.restore_quarantined_rules(session, actor="b", reason="r")
        assert invalid.value.code == "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID"
        session.rollback()
        assert quarantine_ops.unresolved_count(session) == 1
    finally:
        session.rollback()
        session.execute(
            sa.text(
                f"INSERT INTO {MAINTENANCE} (control_key, maintenance_on, updated_by, reason) "
                "VALUES ('notification_rule_write', false, 'test-restore', 'restore control row')"
            )
        )
        session.commit()


def test_resolve_fails_closed_when_maintenance_control_record_missing(session) -> None:
    """T14 F-11: resolve-conflict also fail-closes on a missing control record."""

    target, record = _make_restore_conflict(session, "缺控制行解除")
    session.execute(
        sa.text(f"DELETE FROM {MAINTENANCE} WHERE control_key='notification_rule_write'")
    )
    session.commit()
    try:
        with pytest.raises(quarantine_ops.QuarantineError) as invalid:
            quarantine_ops.resolve_quarantine_conflicts(
                session, actor="carol", reason="keep", resolution="keep-existing"
            )
        assert invalid.value.code == "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID"
        session.rollback()
        assert (
            session.execute(
                sa.text(f"SELECT restore_status FROM {QUARANTINE} WHERE id=:id"),
                {"id": record["id"]},
            ).scalar()
            == "conflict"
        )
    finally:
        session.rollback()
        session.execute(
            sa.text(
                f"INSERT INTO {MAINTENANCE} (control_key, maintenance_on, updated_by, reason) "
                "VALUES ('notification_rule_write', false, 'test-restore', 'restore control row')"
            )
        )
        session.commit()


def test_restore_rechecks_maintenance_state_after_lock_switch(session, engine) -> None:
    """T14 F-11: a concurrent switch to maintenance off is seen after the lock."""

    from concurrent.futures import ThreadPoolExecutor

    _insert_template(session, document=_metric_document(name="并发维护切换"))
    session.commit()
    quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r")
    session.commit()
    assert quarantine_ops.maintenance_on(session) is True

    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    blocker = engine.connect()
    tx = blocker.begin()
    blocker.execute(
        sa.text("SELECT pg_advisory_xact_lock(hashtext('notification_rule_quarantine'))")
    )
    blocker.execute(
        sa.text(
            f"UPDATE {MAINTENANCE} SET maintenance_on=false "
            "WHERE control_key='notification_rule_write'"
        )
    )

    def restore_after_lock() -> str:
        with factory() as worker_session:
            try:
                quarantine_ops.restore_quarantined_rules(worker_session, actor="b", reason="r")
            except quarantine_ops.QuarantineError as exc:
                worker_session.rollback()
                return exc.code
            worker_session.commit()
            return "restored"

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(restore_after_lock)
            deadline = time.monotonic() + 15
            waiting = 0
            while time.monotonic() < deadline and not future.done():
                with engine.connect() as monitor_conn:
                    waiting = monitor_conn.scalar(
                        sa.text(
                            "SELECT count(*) FROM pg_locks "
                            "WHERE locktype='advisory' AND NOT granted"
                        )
                    )
                if waiting:
                    break
                time.sleep(0.2)
            assert waiting
            assert not future.done()
            tx.commit()
            assert future.result(timeout=30) == "NOTIFICATION_RULE_MAINTENANCE_NOT_ACTIVE"
    finally:
        if tx.is_active:
            tx.rollback()
        blocker.close()

    assert (
        session.execute(sa.text(f"SELECT restore_status FROM {QUARANTINE}")).scalar()
        == "quarantined"
    )
    assert quarantine_ops.unresolved_count(session) == 1
    assert quarantine_ops.maintenance_on(session) is False
