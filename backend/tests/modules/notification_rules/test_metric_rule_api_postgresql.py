"""Isolated PostgreSQL tests for metric rule save/list/restore/simulate."""

from __future__ import annotations

import json
from collections.abc import Iterator
from uuid import UUID

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.core.auth import Principal, get_optional_principal
from app.core.config import get_settings
from app.main import create_app
from app.modules.notification_rules import quarantine as quarantine_ops
from app.modules.notification_rules import router as nr_router
from tests.modules.notification_rules._metric_test_support import (
    METRIC_KEY,
    expression,
    metric_rule_dict,
    valid_facts,
)
from tests.modules.notification_rules._pg_support import (
    create_notification_template_table,
    isolated_database,
    prepare_0124,
)

BASE = "/api/business-rules/notification-rules"
DIRECTORY = "page:settings:business-config:view"
SOURCE = "page:pmc:purchase-board:view"
ADMIN = Principal("tester-admin", frozenset({"*"}))
DIRECTORY_ONLY = Principal("tester-directory", frozenset({DIRECTORY}))
BOTH_READ = Principal("tester-both", frozenset({DIRECTORY, SOURCE}))


@pytest.fixture(scope="module")
def migrated_target():
    with isolated_database("api") as target:
        prepare_0124(target)
        create_notification_template_table(target)
        yield target


@pytest.fixture
def engine(migrated_target):
    created = sa.create_engine(migrated_target, hide_parameters=True)
    try:
        yield created
    finally:
        created.dispose()


@pytest.fixture
def client_for(monkeypatch: pytest.MonkeyPatch, engine) -> Iterator:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("TEST_DATABASE_URL", str(migrated_target_url(engine)))
    get_settings.cache_clear()
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(nr_router, "get_session_factory", lambda: session_factory)
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM ops_notification_rule_quarantine"))
        conn.execute(sa.text("DELETE FROM biz_notification_templates"))
        conn.execute(
            sa.text(
                "UPDATE ops_notification_rule_maintenance SET maintenance_on=false "
                "WHERE control_key='notification_rule_write'"
            )
        )
    get_settings.cache_clear()

    def build(principal: Principal | None = ADMIN) -> TestClient:
        app = create_app()
        app.dependency_overrides[get_optional_principal] = lambda: principal
        return TestClient(app, raise_server_exceptions=False)

    yield build
    get_settings.cache_clear()


def migrated_target_url(engine) -> str:
    return engine.url.render_as_string(hide_password=False)


def test_save_read_update_restore_roundtrip(client_for) -> None:
    client = client_for()
    response = client.post(BASE, json=metric_rule_dict())
    assert response.status_code == 200, response.text
    saved = response.json()["data"]
    assert saved["enabled"] is False
    assert saved["spec"]["page_key"] == "pmc_purchase_board"
    assert saved["spec"]["metric_key"] == METRIC_KEY
    identifier = saved["id"]
    assert saved["version"] == 1

    listed = client.get(BASE)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["data"]] == [identifier]

    versions = client.get(f"{BASE}/{identifier}/versions")
    assert versions.status_code == 200
    assert [row["version"] for row in versions.json()["data"]] == [1]

    changed = client.put(f"{BASE}/{identifier}", json=metric_rule_dict(name="采购逾期草稿二"))
    assert changed.status_code == 200
    assert changed.json()["data"]["version"] == 2
    assert changed.json()["data"]["name"] == "采购逾期草稿二"

    restored = client.post(f"{BASE}/{identifier}/restore/1")
    assert restored.status_code == 200
    assert restored.json()["data"]["enabled"] is False
    assert restored.json()["data"]["name"] == "采购逾期草稿"


def test_enabled_true_is_409_before_any_write(client_for, engine) -> None:
    client = client_for()
    response = client.post(BASE, json=metric_rule_dict(enabled=True))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "NOTIFICATION_METRICS_DISABLED"
    with engine.connect() as conn:
        assert (
            conn.execute(sa.text("SELECT count(*) FROM biz_notification_templates")).scalar() == 0
        )

    old = {
        "name": "旧库存草稿",
        "event_key": "inventory_alert",
        "enabled": True,
        "recipients": {"group_ids": ["g1"]},
        "condition": {
            "logic": "and",
            "groups": [
                {
                    "logic": "and",
                    "conditions": [{"field": "available_stock", "op": "lt", "value": 1}],
                }
            ],
        },
    }
    old_response = client.post(BASE, json=old)
    assert old_response.status_code == 409
    assert old_response.json()["error"]["code"] == "RULE_ACTIVATION_BLOCKED_NO_DDL_RUNTIME"


@pytest.mark.parametrize(
    ("body_overrides", "code"),
    [
        ({"page_key": "other_page"}, "NOTIFICATION_METRIC_PAGE_MISMATCH"),
        ({"event_key": "inventory_alert"}, "NOTIFICATION_METRIC_EVENT_MISMATCH"),
        (
            {"metric_key": "pmc_purchase_board.pending_purchase_plan"},
            "NOTIFICATION_METRIC_NOT_APPROVED",
        ),
        ({"metric_key": None}, "NOTIFICATION_METRIC_NOT_APPROVED"),
        (
            {"condition": expression(("store_attributed", "eq", True))},
            "NOTIFICATION_METRIC_FIELD_UNREGISTERED",
        ),
        (
            {"condition": expression(("overdue_days", "contains", "x"))},
            "NOTIFICATION_METRIC_OPERATOR_UNSUPPORTED",
        ),
        ({"scope": {"store": ["s1"]}}, "NOTIFICATION_METRIC_FIELD_UNREGISTERED"),
    ],
)
def test_metric_rule_validation_error_codes(client_for, body_overrides, code) -> None:
    client = client_for()
    response = client.post(BASE, json=metric_rule_dict(**body_overrides))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code


def test_http_simulate_contract_and_legacy_shape(client_for) -> None:
    client = client_for()
    response = client.post(
        f"{BASE}/simulate",
        json={
            "rule": metric_rule_dict(),
            "samples": [{"object_key": "o1", "facts": valid_facts()}],
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["delivery_count"] == 0
    assert data["matches"] == 1
    row = data["results"][0]
    assert row["result"] == "match"
    assert "rendered" in row and "reason" in row
    assert row["rendered"]["group"].startswith("【metric_alert】")

    old = {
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
    old_response = client.post(
        f"{BASE}/simulate",
        json={"rule": old, "samples": [{"object_key": "o1", "facts": {"available_stock": 3}}]},
    )
    assert old_response.status_code == 200
    assert old_response.json()["data"]["matches"] == 1
    assert "delivery_count" not in old_response.json()["data"]

    invalid = client.post(
        f"{BASE}/simulate",
        json={
            "rule": metric_rule_dict(condition=expression(("store_attributed", "eq", True))),
            "samples": [],
        },
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "NOTIFICATION_METRIC_FIELD_UNREGISTERED"


def test_metric_read_paths_recheck_source_permission(client_for) -> None:
    admin_client = client_for(ADMIN)
    created = admin_client.post(BASE, json=metric_rule_dict())
    metric_id = created.json()["data"]["id"]
    old = {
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
    old_created = admin_client.post(BASE, json=old)
    assert old_created.status_code == 200
    old_id = old_created.json()["data"]["id"]

    fees = client_for(Principal("fees", frozenset({"page:settings:fee-rules:view", SOURCE})))
    assert fees.get(BASE).status_code == 403
    directory_only = client_for(DIRECTORY_ONLY)
    assert [row["id"] for row in directory_only.get(BASE).json()["data"]] == [old_id]
    assert directory_only.get(f"{BASE}/{metric_id}/versions").status_code == 403
    assert (
        directory_only.post(
            f"{BASE}/simulate",
            json={
                "rule": metric_rule_dict(),
                "samples": [{"object_key": "o1", "facts": valid_facts()}],
            },
        ).status_code
        == 403
    )
    assert directory_only.get(f"{BASE}/pages").json()["data"] == []
    assert directory_only.get(f"{BASE}/metrics?page_key=pmc_purchase_board").json()["data"] == []

    both = client_for(BOTH_READ)
    assert {row["id"] for row in both.get(BASE).json()["data"]} == {old_id, metric_id}
    assert both.get(f"{BASE}/{metric_id}/versions").status_code == 200
    assert (
        both.post(
            f"{BASE}/simulate",
            json={
                "rule": metric_rule_dict(),
                "samples": [{"object_key": "o1", "facts": valid_facts()}],
            },
        ).status_code
        == 200
    )
    assert both.post(BASE, json=metric_rule_dict(name="无权写入")).status_code == 403


def test_missing_migration_is_409_storage_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    with isolated_database("bare") as target:
        engine = sa.create_engine(target, hide_parameters=True)
        try:
            monkeypatch.setenv("APP_ENV", "test")
            monkeypatch.setenv(
                "TEST_DATABASE_URL", str(target.render_as_string(hide_password=False))
            )
            get_settings.cache_clear()
            session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
            monkeypatch.setattr(nr_router, "get_session_factory", lambda: session_factory)
            app = create_app()
            app.dependency_overrides[get_optional_principal] = lambda: ADMIN
            client = TestClient(app, raise_server_exceptions=False)
            response = client.post(BASE, json=metric_rule_dict())
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "NOTIFICATION_STORAGE_UNAVAILABLE"
        finally:
            engine.dispose()
            get_settings.cache_clear()


def test_maintenance_gate_blocks_save_update_and_restore(client_for, engine) -> None:
    client = client_for()
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE ops_notification_rule_maintenance SET maintenance_on=true "
                "WHERE control_key='notification_rule_write'"
            )
        )
    blocked = client.post(BASE, json=metric_rule_dict())
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "NOTIFICATION_RULE_MAINTENANCE"

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE ops_notification_rule_maintenance SET maintenance_on=false "
                "WHERE control_key='notification_rule_write'"
            )
        )
    saved = client.post(BASE, json=metric_rule_dict())
    assert saved.status_code == 200
    identifier = saved.json()["data"]["id"]

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE ops_notification_rule_maintenance SET maintenance_on=true "
                "WHERE control_key='notification_rule_write'"
            )
        )
    assert client.put(f"{BASE}/{identifier}", json=metric_rule_dict(name="改名")).status_code == 409
    assert client.post(f"{BASE}/{identifier}/restore/1").status_code == 409


def _legacy_payload(name: str = "legacy payload") -> dict:
    return {
        "name": name,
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


def _persisted(engine, identifier: str) -> dict:
    key = "nr2_" + identifier.replace("-", "")
    with engine.connect() as conn:
        row = (
            conn.execute(
                sa.text(
                    "SELECT version,body_template,event_key FROM biz_notification_templates "
                    "WHERE event_key=:k"
                ),
                {"k": key},
            )
            .mappings()
            .first()
        )
        return dict(row) if row is not None else {}


def test_legacy_payload_cannot_bypass_maintenance_gate_for_metric_rule(client_for, engine) -> None:
    client = client_for()
    created = client.post(BASE, json=metric_rule_dict())
    assert created.status_code == 200
    identifier = created.json()["data"]["id"]
    before = _persisted(engine, identifier)
    assert before["version"] == 1

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE ops_notification_rule_maintenance SET maintenance_on=true "
                "WHERE control_key='notification_rule_write'"
            )
        )
    blocked = client.put(f"{BASE}/{identifier}", json=_legacy_payload())
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "NOTIFICATION_RULE_MAINTENANCE"
    assert _persisted(engine, identifier) == before

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE ops_notification_rule_maintenance SET maintenance_on=false "
                "WHERE control_key='notification_rule_write'"
            )
        )
    rejected = client.put(f"{BASE}/{identifier}", json=_legacy_payload())
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "NOTIFICATION_METRIC_EVENT_MISMATCH"
    assert _persisted(engine, identifier) == before

    # Normal metric update still works after the gate and cross-type checks.
    updated = client.put(f"{BASE}/{identifier}", json=metric_rule_dict(name="正常 metric 更新"))
    assert updated.status_code == 200
    assert updated.json()["data"]["version"] == 2


def test_legacy_history_restore_cannot_bypass_maintenance_gate(client_for, engine) -> None:
    client = client_for()
    created = client.post(BASE, json=metric_rule_dict())
    assert created.status_code == 200
    identifier = created.json()["data"]["id"]
    key = "nr2_" + identifier.replace("-", "")
    before = _persisted(engine, identifier)

    document = json.loads(before["body_template"])
    document["history"].append(
        {
            "version": 2,
            "actor": "synthetic-legacy-history",
            "created_at": "2026-12-18T00:00:00+00:00",
            "spec": _legacy_payload("legacy history"),
        }
    )
    with engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE biz_notification_templates SET body_template=:body WHERE event_key=:k"),
            {"body": json.dumps(document, ensure_ascii=False), "k": key},
        )
    with_history = _persisted(engine, identifier)

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE ops_notification_rule_maintenance SET maintenance_on=true "
                "WHERE control_key='notification_rule_write'"
            )
        )
    blocked = client.post(f"{BASE}/{identifier}/restore/2")
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "NOTIFICATION_RULE_MAINTENANCE"
    assert _persisted(engine, identifier) == with_history

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE ops_notification_rule_maintenance SET maintenance_on=false "
                "WHERE control_key='notification_rule_write'"
            )
        )
    rejected = client.post(f"{BASE}/{identifier}/restore/2")
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "NOTIFICATION_METRIC_EVENT_MISMATCH"
    assert _persisted(engine, identifier) == with_history

    restored = client.post(f"{BASE}/{identifier}/restore/1")
    assert restored.status_code == 200


def test_cross_type_legacy_to_metric_rejected_and_legacy_under_maintenance_allowed(
    client_for, engine
) -> None:
    client = client_for()
    created = client.post(BASE, json=_legacy_payload())
    assert created.status_code == 200
    legacy_id = created.json()["data"]["id"]

    against_metric = client.put(f"{BASE}/{legacy_id}", json=metric_rule_dict())
    assert against_metric.status_code == 422
    assert against_metric.json()["error"]["code"] == "NOTIFICATION_METRIC_EVENT_MISMATCH"

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE ops_notification_rule_maintenance SET maintenance_on=true "
                "WHERE control_key='notification_rule_write'"
            )
        )
    legacy_update = client.put(f"{BASE}/{legacy_id}", json=_legacy_payload("旧规则改名"))
    assert legacy_update.status_code == 200


def test_cross_type_guard_matrix_and_copy_creates_independent_id(client_for, engine) -> None:
    """t12 F-07 backend regressions around the existing_is_metric cross-type guard."""

    client = client_for()
    created_metric = client.post(BASE, json=metric_rule_dict(name="跨型指标草稿"))
    assert created_metric.status_code == 200
    metric_id = created_metric.json()["data"]["id"]
    created_legacy = client.post(BASE, json=_legacy_payload())
    assert created_legacy.status_code == 200
    legacy_id = created_legacy.json()["data"]["id"]

    # legacy -> metric edit is rejected, including the existing row unchanged.
    legacy_before = _persisted(engine, legacy_id)
    rejected_l2m = client.put(f"{BASE}/{legacy_id}", json=metric_rule_dict())
    assert rejected_l2m.status_code == 422
    assert rejected_l2m.json()["error"]["code"] == "NOTIFICATION_METRIC_EVENT_MISMATCH"
    assert _persisted(engine, legacy_id) == legacy_before

    # metric -> legacy edit is rejected.
    metric_before = _persisted(engine, metric_id)
    rejected_m2l = client.put(f"{BASE}/{metric_id}", json=_legacy_payload())
    assert rejected_m2l.status_code == 422
    assert rejected_m2l.json()["error"]["code"] == "NOTIFICATION_METRIC_EVENT_MISMATCH"
    assert _persisted(engine, metric_id) == metric_before

    # restoring a legacy-shaped history item for a metric rule is rejected too.
    document = json.loads(metric_before["body_template"])
    document["history"].append(
        {
            "version": 2,
            "actor": "synthetic-legacy-history",
            "created_at": "2026-12-18T00:00:00+00:00",
            "spec": _legacy_payload("legacy history"),
        }
    )
    with engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE biz_notification_templates SET body_template=:body WHERE event_key=:k"),
            {
                "body": json.dumps(document, ensure_ascii=False),
                "k": "nr2_" + metric_id.replace("-", ""),
            },
        )
    with_history = _persisted(engine, metric_id)
    rejected_restore = client.post(f"{BASE}/{metric_id}/restore/2")
    assert rejected_restore.status_code == 422
    assert rejected_restore.json()["error"]["code"] == "NOTIFICATION_METRIC_EVENT_MISMATCH"
    assert _persisted(engine, metric_id) == with_history

    # A "copy" is a plain POST of the same spec: it must create an independent new id.
    copied = client.post(BASE, json=metric_rule_dict(name="跨型指标草稿（副本）"))
    assert copied.status_code == 200
    copy_id = copied.json()["data"]["id"]
    assert copy_id != metric_id
    assert copied.json()["data"]["version"] == 1
    listed = client.get(BASE)
    assert {row["id"] for row in listed.json()["data"]} == {legacy_id, metric_id, copy_id}

    changed_copy = client.put(f"{BASE}/{copy_id}", json=metric_rule_dict(name="副本改名"))
    assert changed_copy.status_code == 200
    assert changed_copy.json()["data"]["version"] == 2
    assert _persisted(engine, metric_id)["version"] == 1


def test_missing_maintenance_control_record_is_409_fail_closed(client_for, engine) -> None:
    """t12 F-02: deleting the trusted control record makes metric writes fail closed."""

    client = client_for()
    created = client.post(BASE, json=metric_rule_dict(name="控制记录草稿"))
    assert created.status_code == 200
    identifier = created.json()["data"]["id"]
    before = _persisted(engine, identifier)

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "DELETE FROM ops_notification_rule_maintenance "
                "WHERE control_key='notification_rule_write'"
            )
        )
    try:
        responses = [
            client.post(BASE, json=metric_rule_dict(name="控制记录缺失新建")),
            client.put(f"{BASE}/{identifier}", json=metric_rule_dict(name="控制记录缺失更新")),
            client.post(f"{BASE}/{identifier}/restore/1"),
        ]
        for response in responses:
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "NOTIFICATION_RULE_MAINTENANCE_STATE_INVALID"
        assert _persisted(engine, identifier) == before
        with engine.connect() as conn:
            assert conn.scalar(sa.text("SELECT count(*) FROM biz_notification_templates")) == 1
    finally:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO ops_notification_rule_maintenance "
                    "(control_key, maintenance_on, updated_by, reason) "
                    "VALUES ('notification_rule_write', false, 'test-restore', "
                    "'restore control row') "
                    "ON CONFLICT (control_key) DO UPDATE SET maintenance_on=false"
                )
            )
    allowed = client.post(BASE, json=metric_rule_dict(name="控制记录恢复后新建"))
    assert allowed.status_code == 200


def _template_snapshot(engine, event_key: str) -> dict | None:
    with engine.connect() as conn:
        row = (
            conn.execute(
                sa.text(
                    "SELECT id, event_key, title, body_template, enabled, updated_by, "
                    "updated_at, version FROM biz_notification_templates WHERE event_key=:k"
                ),
                {"k": event_key},
            )
            .mappings()
            .first()
        )
    return quarantine_ops._row_to_jsonable(row) if row is not None else None


def test_metric_rule_api_quarantine_restore_full_roundtrip_real_api(client_for, engine) -> None:
    """T14 F-09 main acceptance over the real FastAPI TestClient and isolated PostgreSQL."""

    client = client_for()
    created = client.post(BASE, json=metric_rule_dict(name="采购逾期草稿"))
    assert created.status_code == 200, created.text
    saved = created.json()["data"]
    identifier = saved["id"]
    assert saved["version"] == 1
    assert saved["enabled"] is False
    assert saved["event_key"] == "metric_alert"
    assert saved["spec"]["metric_key"] == METRIC_KEY
    assert saved["spec"]["page_key"] == "pmc_purchase_board"
    event_key = "nr2_" + identifier.replace("-", "")
    assert str(UUID(event_key[len("nr2_") :])) == identifier

    # F-09 root cause: the DB row id must equal the public rule id (= event_key suffix).
    with engine.connect() as conn:
        stored = (
            conn.execute(
                sa.text(
                    "SELECT id::text AS id, event_key FROM biz_notification_templates "
                    "WHERE event_key=:k"
                ),
                {"k": event_key},
            )
            .mappings()
            .one()
        )
    assert stored["id"] == identifier
    assert stored["event_key"] == event_key

    readback = client.get(BASE)
    assert readback.status_code == 200
    readback_rows = [row for row in readback.json()["data"] if row["id"] == identifier]
    assert len(readback_rows) == 1
    assert readback_rows[0]["name"] == saved["name"]
    assert readback_rows[0]["spec"] == saved["spec"]
    assert readback_rows[0]["version"] == 1

    v2 = client.put(f"{BASE}/{identifier}", json=metric_rule_dict(name="采购逾期草稿二"))
    assert v2.status_code == 200, v2.text
    assert v2.json()["data"]["version"] == 2
    assert v2.json()["data"]["name"] == "采购逾期草稿二"

    versions = client.get(f"{BASE}/{identifier}/versions")
    assert versions.status_code == 200
    assert [row["version"] for row in versions.json()["data"]] == [2, 1]

    restored_v1 = client.post(f"{BASE}/{identifier}/restore/1")
    assert restored_v1.status_code == 200, restored_v1.text
    assert restored_v1.json()["data"]["version"] == 3
    assert restored_v1.json()["data"]["name"] == "采购逾期草稿"
    document_at_v3 = json.loads(_persisted(engine, identifier)["body_template"])
    assert [entry["version"] for entry in document_at_v3["history"]] == [1, 2, 3]

    for round_index in range(2):
        before = _template_snapshot(engine, event_key)
        assert before is not None
        before_version = int(before["version"])
        assert before_version == 3 + round_index
        assert before["enabled"] is False

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        with factory() as session:
            assert quarantine_ops.maintenance_on(session) is False
            quarantine_ops.set_maintenance(session, True, "ops", "t14 drill")
            session.commit()
            assert quarantine_ops.maintenance_on(session) is True

            quarantined = quarantine_ops.quarantine_metric_rules(
                session, actor="ops", reason="t14 drill"
            )
            session.commit()
            assert quarantined == {"quarantined": 1}
            assert quarantine_ops.maintenance_on(session) is True
            assert quarantine_ops.unresolved_count(session) == 1
            with engine.connect() as conn:
                assert (
                    conn.scalar(
                        sa.text(
                            "SELECT count(*) FROM biz_notification_templates WHERE event_key=:k"
                        ),
                        {"k": event_key},
                    )
                    == 0
                )

            record = (
                session.execute(
                    sa.text(
                        "SELECT * FROM ops_notification_rule_quarantine "
                        "WHERE event_key=:k AND restore_status='quarantined'"
                    ),
                    {"k": event_key},
                )
                .mappings()
                .one()
            )
            assert str(record["original_id"]) == identifier
            assert record["event_key"] == event_key
            assert int(record["rule_version"]) == before_version
            assert record["restore_status"] == "quarantined"
            assert record["original_row"] == before

            restored = quarantine_ops.restore_quarantined_rules(
                session, actor="ops", reason="t14 restore"
            )
            session.commit()
            assert restored == {
                "restored": 1,
                "replaced": 0,
                "already_present": 0,
                "conflicts": 0,
            }
            assert quarantine_ops.unresolved_count(session) == 0
            record_after = (
                session.execute(
                    sa.text(
                        "SELECT restore_status, conflict_detail FROM "
                        "ops_notification_rule_quarantine WHERE id=:id"
                    ),
                    {"id": record["id"]},
                )
                .mappings()
                .one()
            )
            assert record_after["restore_status"] == "restored"
            assert record_after["conflict_detail"] is None

            assert _template_snapshot(engine, event_key) == before
            quarantine_ops.set_maintenance(session, False, "ops", "t14 done")
            session.commit()
            assert quarantine_ops.maintenance_on(session) is False
            quarantine_ops.assert_writes_allowed(session)

        reread = client.get(BASE)
        assert reread.status_code == 200
        reread_rows = [row for row in reread.json()["data"] if row["id"] == identifier]
        assert len(reread_rows) == 1
        assert reread_rows[0]["version"] == before_version
        assert reread_rows[0]["name"] == json.loads(before["body_template"])["spec"]["name"]
        assert reread_rows[0]["spec"] == json.loads(before["body_template"])["spec"]
        assert reread_rows[0]["enabled"] is False

        next_name = f"采购逾期草稿二轮{round_index + 1}"
        updated = client.put(f"{BASE}/{identifier}", json=metric_rule_dict(name=next_name))
        assert updated.status_code == 200, updated.text
        assert updated.json()["data"]["version"] == before_version + 1
        assert updated.json()["data"]["name"] == next_name

        simulated = client.post(
            f"{BASE}/simulate",
            json={
                "rule": metric_rule_dict(name=next_name),
                "samples": [{"object_key": "o1", "facts": valid_facts()}],
            },
        )
        assert simulated.status_code == 200, simulated.text
        assert simulated.json()["data"]["delivery_count"] == 0
        assert simulated.json()["data"]["matches"] == 1

    assert _template_snapshot(engine, event_key)["version"] == 5
