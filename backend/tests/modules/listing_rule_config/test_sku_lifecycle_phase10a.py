from datetime import UTC, datetime

from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence
from app.modules.listing_rule_config.sku_lifecycle import canonical_sku, merge_sku_evidence

A = ("account-a", "store-a", "item-a")
B = ("account-b", "store-b", "item-b")
NOW = datetime(2026, 12, 8, tzinfo=UTC)


def test_sku_inherits_testing_without_inventory():
    row = DecisionEvidence(A, None, active_stage="测品期", active_status="待到货")
    result = merge_sku_evidence(target=B, sku="YC00001", decisions=[row])
    assert result.key == B and result.active_stage == "测品期"


def test_sku_inherits_promotion():
    row = DecisionEvidence(A, None, active_stage="打品期")
    assert merge_sku_evidence(target=B, sku="YC00001", decisions=[row]).active_stage == "打品期"


def test_sku_pass_and_fail_events_project_onto_target():
    for event in ("testing_fail", "promotion_fail", "promotion_pass", "testing_pass"):
        row = DecisionEvidence(A, event, "confirmed-event", NOW)
        result = merge_sku_evidence(target=B, sku="YC00001", decisions=[row])
        assert (result.key, result.event, result.event_id) == (B, event, "confirmed-event")


def test_sku_infringement_overrides_other_business_states():
    row = DecisionEvidence(A, "promotion_pass", "old-pass", NOW)
    result = merge_sku_evidence(
        target=B, sku="YC00001", decisions=[row], confirmed_infringement=True
    )
    assert (result.key, result.event, result.event_id) == (
        B,
        "infringement",
        "provider-infringement-label",
    )


def test_sku_conflicting_terminal_decisions_are_not_arbitrary():
    a = DecisionEvidence(A, "promotion_fail", "fail", NOW)
    b = DecisionEvidence(B, "promotion_pass", "pass", NOW)
    result = merge_sku_evidence(target=B, sku="YC00001", decisions=[a, b])
    assert result.event is None and result.reason == "SKU_TERMINAL_DECISION_CONFLICT"


def test_sku_preserves_own_event_marker():
    a = DecisionEvidence(A, "promotion_fail", "event-a", NOW)
    b = DecisionEvidence(B, "promotion_fail", "event-b", NOW)
    assert merge_sku_evidence(target=B, sku="YC00001", decisions=[a, b]).event_id == "event-b"


def test_sku_pending_evidence_blocks_new_terminal_fanout():
    a = DecisionEvidence(A, "testing_fail", "fail", NOW)
    b = DecisionEvidence(B, None, reason="TRACKING_TRANSITION_UNVERIFIED")
    result = merge_sku_evidence(target=B, sku="YC00001", decisions=[a, b])
    assert result.event is None and result.reason == "SKU_DECISION_EVIDENCE_PENDING"


def test_sku_identity_is_exact_not_msku_guess():
    assert canonical_sku(None) is None
    assert canonical_sku("") is None
    assert canonical_sku(" X ") is None
    assert canonical_sku("YC00001-1A") == "YC00001-1A"
