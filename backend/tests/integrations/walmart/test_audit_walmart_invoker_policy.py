"""Static policy evidence tests; no CAM credentials or cloud calls."""

import json

import pytest

from scripts.audit_walmart_invoker_policy import audit_snapshot


def test_exact_snapshot_is_not_activation_approval() -> None:
    policy = {
        "version": "2.0",
        "statement": [{"effect": "allow", "action": ["scf:Invoke"], "resource": ["*"]}],
    }
    assert audit_snapshot(json.dumps(policy).encode()) == (
        "STATIC_MATCH_BROAD_INVOKE_REVIEW_REQUIRED"
    )
    policy["statement"][0]["action"].append("ssm:GetSecretValue")
    assert audit_snapshot(json.dumps(policy).encode()) == "STATIC_POLICY_REVIEW_REQUIRED"


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"invalid",
        b'{"version":"2.0","version":"2.0"}',
        b" " * 65537,
        b"\xff",
    ],
)
def test_invalid_snapshot(raw: bytes) -> None:
    assert audit_snapshot(raw) == "INVALID_SNAPSHOT"


@pytest.mark.parametrize("raw", [b"[]", b"null", b"{}", b'{"statement":[]}'])
def test_other_snapshot_requires_review(raw: bytes) -> None:
    assert audit_snapshot(raw) == "STATIC_POLICY_REVIEW_REQUIRED"
