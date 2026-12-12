"""SKU forced exits: no database or marketplace calls."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.modules.listing_rule_config.clearance_workflow import (
    build_exit_plan,
    event_marker,
    positive_inbound,
)
from app.modules.listing_rule_config.new_product_workflow import DecisionEvidence
from app.modules.listing_rule_config.sku_lifecycle import merge_sku_evidence

A = ("a", "store-a", "item-a")
B = ("b", "store-b", "item-b")
C = ("c", "store-c", "item-c")
NOW = datetime(2026, 12, 8, tzinfo=UTC)


def decision(event="promotion_fail", event_id="event-a", **kwargs):
    return DecisionEvidence(A, event, event_id, NOW, **kwargs)


def plan(d, **kwargs):
    values = dict(
        key=d.key,
        decision=d,
        provider_tags=[],
        tags_confirmed=False,
        actual_stock=12,
        archived=False,
        methods=("降价",),
    )
    values.update(kwargs)
    return build_exit_plan(**values)


def test_inherited_same_cause_reuses_verified_old_marker():
    d = merge_sku_evidence(
        target=C,
        sku="YC01",
        decisions=[
            decision(),
            DecisionEvidence(B, "promotion_fail", "event-b", NOW),
        ],
    )
    assert d.sku_event_ids == ("event-a", "event-b")
    marker = event_marker(C, "promotion_fail", "event-b")
    p = plan(d, existing=dict(note=marker, applicant_ref="system", status="running"))
    assert (p.action, p.marker) == ("reconcile", marker)


def test_unverified_marker_never_takes_over_existing_task():
    d = decision(sku_event_ids=("event-a", "event-b"))
    marker = event_marker(A, "promotion_fail", "event-old")
    assert (
        plan(d, existing=dict(note=marker, applicant_ref="system", status="running")).reason
        == "EXISTING_CLEARANCE_NOT_OWNED_BY_EVENT"
    )


def test_manual_task_never_reused_even_with_matching_marker():
    d = decision()
    marker = event_marker(A, "promotion_fail", "event-a")
    assert (
        plan(d, existing=dict(note=marker, applicant_ref="operator", status="running")).action
        == "pending"
    )


def test_other_exit_reason_cannot_take_over_old_task():
    d = decision(event="infringement", event_id="provider-infringement-label")
    old = event_marker(A, "promotion_fail", "event-a")
    assert (
        plan(d, existing=dict(note=old, applicant_ref="system", status="running")).action
        == "pending"
    )


@pytest.mark.parametrize(
    "reason",
    [
        "SKU_SCOPE_INCOMPLETE",
        "SKU_IDENTITY_CONFLICT",
        "SKU_INFRINGEMENT_TAG_UNVERIFIED",
        "SKU_TERMINAL_DECISION_CONFLICT",
    ],
)
def test_sku_conflict_is_not_bypassed_by_local_infringement_label(reason):
    d = DecisionEvidence(A, None, reason=reason)
    p = plan(d, provider_tags=[{"label": "侵权产品"}], tags_confirmed=True)
    assert (p.action, p.reason) == ("pending", reason)


@pytest.mark.parametrize("event", ["testing_fail", "promotion_fail", "infringement"])
def test_only_target_stock_and_inbound_control_exit(event):
    d = decision(event=event)
    assert (
        plan(d, actual_stock=0, inbound_stock=Decimal(3)).reason
        == "INBOUND_STOCK_REQUIRES_RECONCILIATION"
    )
    assert plan(d, actual_stock=0, inbound_stock=Decimal(0)).action == "archive"
    assert plan(d, actual_stock=None).action == "pending"
    assert plan(d, actual_stock=12).qty == 12


def test_unknown_inbound_does_not_invent_positive_stock():
    assert not positive_inbound(None)
    assert not positive_inbound(Decimal("NaN"))
    assert positive_inbound(Decimal("1"))


def test_archived_listing_never_reopens_due_to_sku_conflict():
    d = DecisionEvidence(A, None, reason="SKU_IDENTITY_CONFLICT")
    assert plan(d, archived=True).action == "none"


def test_same_event_done_is_verified_not_recreated():
    d = decision(sku_event_ids=("event-b",))
    marker = event_marker(A, "promotion_fail", "event-b")
    p = plan(d, existing=dict(note=marker, applicant_ref="system", status="done"))
    assert (p.action, p.marker) == ("verify_done", marker)
