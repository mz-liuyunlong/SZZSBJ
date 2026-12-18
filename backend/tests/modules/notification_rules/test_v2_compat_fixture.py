"""V2 sync_failed compatibility stand-in: quarantine must not touch it."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from app.modules.notification_rules import quarantine as quarantine_ops
from tests.modules.notification_rules._metric_test_support import metric_rule_dict
from tests.modules.notification_rules._pg_support import (
    create_notification_template_table,
    isolated_database,
    prepare_0124,
)
from tests.modules.notification_rules._v2_compat_fixture import (
    build_v2_compat_fixture,
    fixture_digest,
)

FORMAT = "SZZSBJ_NO_DDL_NOTIFICATION_RULE_V2"


@pytest.fixture(scope="module")
def target():
    with isolated_database("v2") as url:
        prepare_0124(url)
        create_notification_template_table(url)
        yield url


def _row(session, event_key: str) -> dict | None:
    row = (
        session.execute(
            sa.text(
                "SELECT id::text AS id,event_key,title,body_template,enabled,updated_by,version "
                "FROM biz_notification_templates WHERE event_key=:k"
            ),
            {"k": event_key},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def test_v2_compat_fixture_is_unchanged_by_quarantine(target) -> None:
    engine = sa.create_engine(target, hide_parameters=True)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    fixture = build_v2_compat_fixture()
    before_digest = fixture_digest(fixture)
    metric_document = json.dumps(
        {
            "format": FORMAT,
            "spec": metric_rule_dict(),
            "history": [
                {
                    "version": 1,
                    "actor": "seed",
                    "created_at": "2026-12-18T00:00:00+00:00",
                    "spec": metric_rule_dict(),
                }
            ],
        },
        ensure_ascii=False,
    )
    metric_id = uuid4()
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM ops_notification_rule_quarantine"))
        conn.execute(sa.text("DELETE FROM biz_notification_templates"))
        conn.execute(
            sa.text(
                "INSERT INTO biz_notification_templates "
                "(id,event_key,title,body_template,enabled,updated_by,version) "
                "VALUES (CAST(:id AS uuid),:k,:title,:body,:enabled,:updated_by,:version)"
            ),
            {
                "id": fixture["template_row"]["id"],
                "k": fixture["template_row"]["event_key"],
                "title": fixture["template_row"]["title"],
                "body": fixture["template_row"]["body_template"],
                "enabled": fixture["template_row"]["enabled"],
                "updated_by": fixture["template_row"]["updated_by"],
                "version": fixture["template_row"]["version"],
            },
        )
        conn.execute(
            sa.text(
                "INSERT INTO biz_notification_templates "
                "(id,event_key,title,body_template,enabled,updated_by,version) "
                "VALUES (CAST(:id AS uuid),:k,'采购逾期草稿',:body,false,'seed',1)"
            ),
            {
                "id": str(metric_id),
                "k": "nr2_" + metric_id.hex,
                "body": metric_document,
            },
        )
    try:
        with factory() as session:
            before_v2 = _row(session, fixture["event_key"])
            assert before_v2 is not None
            assert before_v2["body_template"] == fixture["template_row"]["body_template"]

            result = quarantine_ops.quarantine_metric_rules(session, actor="a", reason="r")
            session.commit()
            assert result == {"quarantined": 1}
            assert _row(session, "nr2_" + metric_id.hex) is None
            after_v2 = _row(session, fixture["event_key"])
            assert after_v2 == before_v2
            assert fixture_digest(fixture) == before_digest
            assert fixture["binding"]["rule_version"] == 1
            assert fixture["delivery_sentinel"]["status"] == "sent"

            restored = quarantine_ops.restore_quarantined_rules(session, actor="b", reason="r")
            session.commit()
            assert restored["restored"] == 1
            assert _row(session, fixture["event_key"]) == before_v2
            assert fixture_digest(fixture) == before_digest
    finally:
        engine.dispose()
