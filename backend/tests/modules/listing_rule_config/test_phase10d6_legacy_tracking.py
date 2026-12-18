from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence, resolve_decision
from app.modules.listing_rule_config.sku_lifecycle import merge_sku_evidence

A = ("primary", "store-a", "item-a")
B = ("primary", "store-b", "item-b")
NOW = datetime(2026, 12, 4, 10, 51, tzinfo=UTC)
REASON = "历史打品结果补录（原表未填写复盘说明）"
PASS = "打品成功"
FAIL = "打品失败"


def records():
    identity = dict(zip(("source_account_ref", "store_id", "item_id"), A, strict=True))
    manual = SimpleNamespace(
        **identity,
        id="decision-1",
        decision=PASS,
        reason=REASON,
        version=1,
        rule_version=0,
        decided_at=NOW,
    )
    event = SimpleNamespace(
        **identity,
        id="event-1",
        event_type="tracking_decision",
        created_at=NOW + timedelta(microseconds=1),
        payload_json={"version": 1, "rule_version": 0, "decision": PASS, "reason": REASON},
    )
    return manual, event


def resolve(manual, *events, current_result=None):
    return resolve_decision(
        key=A,
        assessment=None,
        current_result=current_result,
        current_result_at=None,
        manual=manual,
        events=events,
    )


def test_imported_initial_success_is_authoritative_and_inherited():
    manual, event = records()
    result = resolve(manual, event)
    assert result.event == "promotion_pass"
    assert result.event_id == "tracking-event:event-1"
    assert result.effective_at == event.created_at
    inherited = merge_sku_evidence(
        target=B,
        sku="SKU",
        decisions=[result, DecisionEvidence(B, None)],
    )
    assert inherited.key == B and inherited.event == "promotion_pass"
    assert inherited.effective_at == event.created_at


@pytest.mark.parametrize(
    "change",
    ["revision", "rule", "note", "blank_note", "malformed_before", "conflicting_failure"],
)
def test_legacy_exception_does_not_accept_unproven_transitions(change):
    manual, event = records()
    payload = event.payload_json
    if change == "revision":
        manual.version = payload["version"] = 2
    elif change == "rule":
        manual.rule_version = payload["rule_version"] = 2
    elif change == "note":
        payload["reason"] = "different"
    elif change == "blank_note":
        manual.reason = payload["reason"] = " "
    elif change == "malformed_before":
        payload["before"] = None
    elif change == "conflicting_failure":
        manual.decision = FAIL
    result = resolve(manual, event)
    assert result.event is None
    if change == "conflicting_failure":
        assert result.reason == "TRACKING_EVENT_NOT_CURRENT"
    else:
        assert result.reason == "TRACKING_TRANSITION_UNVERIFIED"


@pytest.mark.parametrize("decision, expected", [(PASS, "promotion_pass"), (FAIL, "promotion_fail")])
def test_consistent_historical_terminal_decision_with_business_note(decision, expected):
    manual, event = records()
    manual.decision = event.payload_json["decision"] = decision
    manual.reason = event.payload_json["reason"] = "原始业务复盘说明"
    result = resolve(manual, event)
    assert result.event == expected
    assert result.event_id == "tracking-event:event-1"
    assert result.effective_at == event.created_at
    assert result.legacy_imported_success == (decision == PASS)
    inherited = merge_sku_evidence(
        target=B,
        sku="SKU",
        decisions=[result, DecisionEvidence(B, None)],
    )
    assert inherited.key == B
    assert inherited.event == expected
    assert inherited.effective_at == event.created_at


def test_conflicting_current_result_remains_blocked():
    manual, event = records()
    result = resolve(manual, event, current_result=FAIL)
    assert result.event is None and result.reason == "TRACKING_RESULT_CONFLICT"


def test_duplicate_revision_remains_blocked():
    manual, event = records()
    result = resolve(manual, event, event)
    assert result.event is None and result.reason == "DUPLICATE_TRACKING_REVISION"
