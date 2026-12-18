from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.modules.listing_rule_config.new_product_workflow import (
    DecisionEvidence,
    approved_testing_purchase,
    classify_active_workflow,
    gate_testing_pass,
)
from app.modules.listing_rule_config.sku_lifecycle import merge_sku_evidence

KEY = ("primary", "store-a", "item-a")
PEER = ("primary", "store-b", "item-b")


@pytest.mark.parametrize(
    "purchase,status",
    [
        (None, "待申请采购"),
        (SimpleNamespace(status="submitted", approved_qty=None), "采购审批中"),
        (SimpleNamespace(status="rejected", approved_qty=200), "采购已驳回"),
        (SimpleNamespace(status="approved", approved_qty=0), "采购已批准"),
    ],
)
def test_assessment_without_approved_purchase_stays_testing(purchase, status):
    evidence = DecisionEvidence(KEY, "testing_pass", "assessment:confirmed", datetime.now(UTC))
    assert not approved_testing_purchase(purchase)
    decision = gate_testing_pass(evidence, purchase_approved=False)
    assert decision.event is None and decision.event_id is None and decision.effective_at is None
    assert (
        classify_active_workflow(
            decision,
            status=status,
            registered_testing=True,
            tracking_enrolled=False,
            tracking_archived=False,
        )
        == "测品期"
    )
    from dataclasses import replace

    decision = replace(decision, active_stage="测品期", active_status=status)
    inherited = merge_sku_evidence(target=PEER, sku="YC00779", decisions=[decision])
    assert inherited.event is None and inherited.active_stage == "测品期"


def test_valid_purchase_preserves_pass_and_promotion():
    evidence = DecisionEvidence(KEY, "testing_pass", "assessment:confirmed", datetime.now(UTC))
    assert approved_testing_purchase(SimpleNamespace(status="approved", approved_qty=200))
    assert gate_testing_pass(evidence, purchase_approved=True) == evidence
    assert (
        classify_active_workflow(
            evidence,
            status="采购已批准",
            registered_testing=True,
            tracking_enrolled=True,
            tracking_archived=False,
        )
        == "打品期"
    )


@pytest.mark.parametrize(
    "event", ["testing_fail", "promotion_pass", "promotion_fail", "infringement"]
)
def test_other_confirmed_events_not_rewritten(event):
    evidence = DecisionEvidence(KEY, event, "event", datetime.now(UTC))
    assert gate_testing_pass(evidence, purchase_approved=False) == evidence
