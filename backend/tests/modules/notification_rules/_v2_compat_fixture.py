"""Independent synthetic stand-in for the out-of-baseline V2 sync_failed pilot.

This is NOT the original 0123 implementation and does not copy its files.  It only
models three shapes the P1 quarantine must leave untouched: a sync_failed draft, a
pilot binding/version snapshot, and a delivery sentinel.
"""

from __future__ import annotations

import json
from uuid import uuid4

FORMAT = "SZZSBJ_NO_DDL_NOTIFICATION_RULE_V2"


def build_v2_compat_fixture() -> dict:
    rule_id = uuid4()
    activation_id = uuid4()
    config_id = uuid4()
    spec = {
        "name": "采购计划同步失败试点草稿",
        "event_key": "sync_failed",
        "enabled": False,
        "condition": {
            "logic": "and",
            "groups": [
                {
                    "logic": "and",
                    "conditions": [{"field": "job_type", "op": "eq", "value": "purchasePlanList"}],
                }
            ],
        },
        "scope": {"job_type": ["purchasePlanList"]},
    }
    document = json.dumps(
        {
            "format": FORMAT,
            "spec": spec,
            "history": [
                {
                    "version": 1,
                    "actor": "v2-compat-fixture",
                    "created_at": "2026-12-18T00:00:00+00:00",
                    "spec": spec,
                }
            ],
        },
        ensure_ascii=False,
    )
    return {
        "rule_id": str(rule_id),
        "event_key": "nr2_" + rule_id.hex,
        "template_row": {
            "id": str(rule_id),
            "event_key": "nr2_" + rule_id.hex,
            "title": "采购计划同步失败试点草稿",
            "body_template": document,
            "enabled": False,
            "updated_by": "v2-compat-fixture",
            "version": 1,
        },
        "binding": {
            "activation_id": str(activation_id),
            "rule_id": str(rule_id),
            "rule_version": 1,
            "config_id": str(config_id),
            "chat_id": "oc_" + "a" * 32,
        },
        "version_snapshot": {"rule_id": str(rule_id), "rule_version": 1, "snapshot": spec},
        "delivery_sentinel": {
            "source_key": f"run:{uuid4()}",
            "status": "sent",
            "provider_message_id": "om_synthetic_v2_fixture",
        },
    }


def fixture_digest(fixture: dict) -> str:
    return json.dumps(fixture, sort_keys=True, ensure_ascii=False)
