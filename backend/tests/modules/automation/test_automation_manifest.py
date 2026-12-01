"""Source declaration fixtures, not actual source approvals."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.modules.automation.manifest import SourceManifest, parse_manifest


def field(key, kind="id", **overrides):
    return {
        "field_id": key,
        "label": key,
        "dictionary_ref": "fixture.dictionary",
        "type": kind,
        "nullable": False,
        "sensitivity": "internal",
        "field_permission": "fixture.read",
        "lineage_ref": "fixture.lineage",
        "owner_ref": "fixture.owner",
        **overrides,
    }


def fixture():
    return {
        "schema_version": 1,
        "source_key": "hr.employee_contract",
        "version": 1,
        "lifecycle": "approved",
        "contract_ref": "fixture.contract",
        "authority_ref": "fixture.authority",
        "owner_ref": "fixture.owner",
        "approval_ref": "fixture.approval",
        "provider_kind": "approved_read_model",
        "adapter_key": "fixture.hr",
        "capabilities": ["scan", "get_by_keys"],
        "grain": "employee_contract",
        "identity": ["employee_id", "contract_id"],
        "scope_fields": ["department_id"],
        "source_revision": "revision",
        "as_of": "calculated_at",
        "fields": [
            field("employee_id"),
            field("contract_id"),
            field("department_id"),
            field("revision"),
            field("calculated_at", "timestamp"),
            field("contract_end", "date", nullable=True, null_semantics="unknown"),
        ],
        "freshness": {"max_age_seconds": 86400, "timezone": "Asia/Taipei"},
    }


def test_unknown_hr_source_shape_and_json_schema():
    value = parse_manifest(fixture())
    assert value.source_key == "hr.employee_contract"
    assert SourceManifest.model_json_schema()["additionalProperties"] is False


@pytest.mark.parametrize("case", ["scope", "nullable", "pending", "duplicate", "as_of", "version"])
def test_invalid_publishable_manifest(case):
    raw = fixture()
    if case == "scope":
        raw["scope_fields"] = ["missing"]
    elif case == "nullable":
        raw["fields"][0]["nullable"] = True
        raw["fields"][0]["null_semantics"] = "unknown"
    elif case == "pending":
        raw["fields"][0]["dictionary_ref"] = "pending"
    elif case == "duplicate":
        raw["fields"].append(deepcopy(raw["fields"][0]))
    elif case == "as_of":
        raw["as_of"] = "revision"
    elif case == "version":
        raw["schema_version"] = True
    with pytest.raises(ValidationError):
        parse_manifest(raw)


def test_candidate_pending_does_not_become_approved():
    raw = fixture()
    raw["lifecycle"] = "candidate"
    raw["approval_ref"] = None
    raw["fields"][0]["dictionary_ref"] = "pending"
    assert parse_manifest(raw).lifecycle == "candidate"


def test_missing_event_capability_rejected():
    raw = fixture()
    raw["events"] = [
        {
            "event_key": "contract.updated",
            "version": 1,
            "producer_key": "fixture.hr",
            "payload_schema": {},
            "idempotency_ref": "fixture.event",
            "reliability": "transactional_outbox",
        },
    ]
    with pytest.raises(ValidationError, match="EVENT_CAPABILITY_REQUIRED"):
        parse_manifest(raw)


def test_blank_approval_evidence_rejected():
    raw = fixture()
    raw["approval_ref"] = " "
    with pytest.raises(ValidationError, match="SOURCE_EVIDENCE_REQUIRED"):
        parse_manifest(raw)
