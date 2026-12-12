from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.listing_rule_config.evaluation_cycle import make_review
from app.modules.listing_rule_config.new_product_workflow import (
    DecisionEvidence,
    plan_decision,
    resolve_decision,
)
from app.modules.listing_rule_config.sku_lifecycle import merge_sku_evidence

A = ("primary", "store-a", "item-a")
B = ("primary", "store-b", "item-b")
NOW = datetime(2026, 12, 4, 10, 51, tzinfo=UTC)
REASON = "历史打品结果补录（原表未填写复盘说明）"


def resolve(*, legacy):
    identity = dict(zip(("source_account_ref", "store_id", "item_id"), A, strict=True))
    manual = SimpleNamespace(
        **identity,
        id="decision",
        decision="打品成功",
        reason=REASON,
        version=1,
        rule_version=0,
        decided_at=NOW,
    )
    payload = {"version": 1, "rule_version": 0, "decision": "打品成功", "reason": REASON}
    if not legacy:
        payload["before"] = {"decision": None}
    event = SimpleNamespace(
        **identity,
        id="event",
        event_type="tracking_decision",
        created_at=NOW + timedelta(microseconds=1),
        payload_json=payload,
    )
    return resolve_decision(
        key=A,
        assessment=None,
        current_result=None,
        current_result_at=None,
        manual=manual,
        events=[event],
    )


def listing(key, stage=None):
    return SimpleNamespace(
        source_account_ref=key[0],
        store_id=key[1],
        item_id=key[2],
        lifecycle_status=stage,
        product_tags_json=[],
        product_tags_match_status="matched",
        inbound_quantity=None,
    )


def review(decision, *, stage=None, stock=20, archived=False, existing=None, locked=False):
    return make_review(
        decision=decision,
        listing=listing(decision.key, stage),
        archived=archived,
        actual_stock=stock,
        existing=existing,
        manual_locked=locked,
        methods=("降价",),
    )


@pytest.mark.parametrize("stock", [0, 20, None])
@pytest.mark.parametrize("inherited", [False, True])
def test_historical_success_no_new_launch_or_receipt_gate(stock, inherited):
    d = resolve(legacy=True)
    assert d.event == "promotion_pass" and d.legacy_imported_success
    assert d.event_id == "tracking-event:event"
    if inherited:
        d = merge_sku_evidence(target=B, sku="YC", decisions=[d, DecisionEvidence(B, None)])
        assert d.key == B and d.legacy_imported_success
    outcome = review(d, stock=stock)
    assert outcome.pass_stage is None and not outcome.blocks_calculation
    assert outcome.pass_reason == "HISTORICAL_SUCCESS_ALREADY_ESTABLISHED"


@pytest.mark.parametrize("stage", ["启动期", "上升期", "稳定期", "修复期", "断货期", "滞销期"])
def test_operating_stage_not_restarted(stage):
    result = plan_decision(resolve(legacy=True), current_stage=stage, archived=False)
    assert result.stage == stage and result.action == "none"


def test_real_transition_retains_new_launch_gate():
    d = resolve(legacy=False)
    assert d.event == "promotion_pass" and not d.legacy_imported_success
    outcome = review(d)
    assert outcome.pass_stage == "启动期" and outcome.blocks_calculation


def test_current_event_not_masked_by_historical_import():
    old = resolve(legacy=True)
    live = replace(
        resolve(legacy=False), key=B, event_id="live", effective_at=NOW + timedelta(days=1)
    )
    result = merge_sku_evidence(target=A, sku="YC", decisions=[old, live])
    assert result.event_id == "live" and not result.legacy_imported_success
    assert set(result.sku_event_ids) == {"tracking-event:event", "live"}
    assert review(result).blocks_calculation


def test_conflicting_failure_still_blocked():
    d = merge_sku_evidence(
        target=A,
        sku="YC",
        decisions=[resolve(legacy=True), DecisionEvidence(B, "promotion_fail", "fail", NOW)],
    )
    assert d.event is None and d.reason == "SKU_TERMINAL_DECISION_CONFLICT"
    assert review(d).blocks_calculation


@pytest.mark.parametrize("stage", ["清货期", "已归档"])
def test_protected_stage_never_replayed(stage):
    result = plan_decision(resolve(legacy=True), current_stage=stage, archived=stage == "已归档")
    assert result.action != "enter_stage"


def test_active_clearance_not_overridden():
    result = plan_decision(
        resolve(legacy=True),
        current_stage=None,
        archived=False,
        active_clearance=True,
    )
    assert result.action != "enter_stage"


def test_archived_review_not_reopened():
    outcome = review(resolve(legacy=True), stage="已归档", archived=True)
    assert outcome.pass_stage is None and outcome.exit.action == "none"
