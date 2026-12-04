"""Synthetic, source-independent expression evaluation checks."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.modules.automation.contracts import ContractError
from app.modules.automation.evaluation import evaluate_condition, plan_rule_branches
from app.modules.automation.expressions import parse_expression
from app.modules.automation.rule_spec import parse_rule
from app.modules.automation.tri_state import Truth, UnknownReason


def test_shared_evaluator_keeps_missing_and_false_distinct() -> None:
    condition = parse_expression(
        {
            "kind": "compare",
            "op": "gt",
            "left": {"kind": "field", "id": "synthetic_value"},
            "right": {"kind": "literal", "type": "decimal", "value": "0"},
        }
    )
    assert (
        evaluate_condition(condition, resolve_field=lambda _field: Decimal("1")).value is Truth.TRUE
    )
    assert (
        evaluate_condition(condition, resolve_field=lambda _field: Decimal("0")).value
        is Truth.FALSE
    )
    result = evaluate_condition(condition, resolve_field=lambda _field: None)
    assert result.value is Truth.UNKNOWN
    assert result.reasons == frozenset({UnknownReason.MISSING})


def test_shared_evaluator_never_executes_unregistered_function() -> None:
    condition = parse_expression({"kind": "function", "name": "synthetic_function", "args": []})
    with pytest.raises(ContractError, match="EXPRESSION_NOT_READY"):
        evaluate_condition(condition, resolve_field=lambda _field: True)


def test_decisive_false_does_not_hide_an_unsupported_branch() -> None:
    condition = parse_expression(
        {
            "kind": "logic",
            "op": "AND",
            "args": [
                {"kind": "literal", "type": "boolean", "value": False},
                {"kind": "function", "name": "synthetic_function", "args": []},
            ],
        }
    )
    with pytest.raises(ContractError, match="EXPRESSION_NOT_READY"):
        evaluate_condition(condition, resolve_field=lambda _field: True)


def test_text_operator_preserves_missing_as_unknown() -> None:
    condition = parse_expression(
        {
            "kind": "compare",
            "op": "contains",
            "left": {"kind": "field", "id": "synthetic_value"},
            "right": {"kind": "literal", "type": "string", "value": "x"},
        }
    )
    assert evaluate_condition(condition, resolve_field=lambda _field: "abcx").value is Truth.TRUE
    assert evaluate_condition(condition, resolve_field=lambda _field: "abc").value is Truth.FALSE
    assert evaluate_condition(condition, resolve_field=lambda _field: None).reasons == frozenset(
        {UnknownReason.MISSING}
    )


def test_exact_list_and_date_operators_do_not_guess_types_or_timezones() -> None:
    member = parse_expression(
        {
            "kind": "compare",
            "op": "in",
            "left": {"kind": "field", "id": "synthetic_id"},
            "right": {"kind": "literal", "type": "list", "value": ["first", "second"]},
        }
    )
    assert evaluate_condition(member, resolve_field=lambda _: "second").value is Truth.TRUE
    assert evaluate_condition(member, resolve_field=lambda _: "Second").value is Truth.FALSE
    assert evaluate_condition(member, resolve_field=lambda _: 2).reasons == frozenset(
        {UnknownReason.INVALID}
    )
    not_member = member.model_copy(update={"op": "not_in"})
    assert evaluate_condition(not_member, resolve_field=lambda _: "third").value is Truth.TRUE
    assert evaluate_condition(not_member, resolve_field=lambda _: None).reasons == frozenset(
        {UnknownReason.MISSING}
    )
    before = parse_expression(
        {
            "kind": "compare",
            "op": "before",
            "left": {"kind": "field", "id": "synthetic_at"},
            "right": {"kind": "literal", "type": "timestamp", "value": "2026-01-16T00:00:00+00:00"},
        }
    )
    assert (
        evaluate_condition(before, resolve_field=lambda _: datetime(2026, 1, 15, tzinfo=UTC)).value
        is Truth.TRUE
    )
    assert evaluate_condition(before, resolve_field=lambda _: "2026-01-15").reasons == frozenset(
        {UnknownReason.INVALID}
    )
    after = before.model_copy(update={"op": "after"})
    assert (
        evaluate_condition(after, resolve_field=lambda _: datetime(2026, 1, 17, tzinfo=UTC)).value
        is Truth.TRUE
    )


def test_starts_with_matches_exact_text_without_normalization() -> None:
    condition = parse_expression(
        {
            "kind": "compare",
            "op": "starts_with",
            "left": {"kind": "field", "id": "synthetic_name"},
            "right": {"kind": "literal", "type": "string", "value": "Ab"},
        }
    )
    assert evaluate_condition(condition, resolve_field=lambda _: "Abc").value is Truth.TRUE
    assert evaluate_condition(condition, resolve_field=lambda _: "abc").value is Truth.FALSE


def test_ordering_a_string_is_not_a_valid_condition() -> None:
    condition = parse_expression(
        {
            "kind": "compare",
            "op": "gt",
            "left": {"kind": "field", "id": "synthetic_status"},
            "right": {"kind": "literal", "type": "string", "value": "active"},
        }
    )
    with pytest.raises(ContractError, match="EXPRESSION_NOT_READY"):
        evaluate_condition(condition, resolve_field=lambda _field: "inactive")


def _synthetic_branch_rule(*, mode: str = "first_match"):
    yes = {"kind": "literal", "type": "boolean", "value": True}
    comparison = {
        "kind": "compare",
        "op": "eq",
        "left": {"kind": "field", "id": "synthetic_status"},
        "right": {"kind": "literal", "type": "string", "value": "ready"},
    }

    def branch(key: str, priority: int, when: dict):
        return {
            "key": key,
            "priority": priority,
            "when": when,
            "actions": [
                {
                    "key": f"{key}_action",
                    "type": "notify",
                    "recipient": {"kind": "employee_ids", "employee_ids": ["synthetic-employee"]},
                    "channels": ["feishu"],
                    "template": {"key": "synthetic.template", "version": 1},
                    "delivery": {"mode": "immediate"},
                }
            ],
        }

    return {
        "schema_version": 1,
        "root_source": {"key": "synthetic.source", "version": 1},
        "scope": {"mode": "dynamic", "max_grant_ref": "synthetic-grant", "filter": yes},
        "triggers": [{"key": "daily", "type": "schedule", "cron": "0 9 * * *", "timezone": "UTC"}],
        "detection_grain": ["synthetic_key"],
        "condition": yes,
        "branches": [branch("later", 20, yes), branch("earlier", 10, comparison)],
        "branch_mode": mode,
    }


def test_branch_plan_respects_priority_and_first_match() -> None:
    rule = parse_rule(_synthetic_branch_rule())
    selected = plan_rule_branches(rule, resolve_field=lambda _: "ready")
    assert selected.result.value is Truth.TRUE
    assert selected.branch_keys == ("earlier",)
    assert selected.enter_action_keys == ("earlier_action",)
    later = plan_rule_branches(rule, resolve_field=lambda _: "other")
    assert later.branch_keys == ("later",)
    assert later.enter_action_keys == ("later_action",)


def test_branch_plan_blocks_unknown_and_uses_explicit_order_on_tie() -> None:
    raw = _synthetic_branch_rule()
    rule = parse_rule(raw)
    blocked = plan_rule_branches(rule, resolve_field=lambda _: None)
    assert blocked.result.value is Truth.UNKNOWN
    assert blocked.result.reasons == frozenset({UnknownReason.MISSING})
    assert blocked.enter_action_keys == ()
    raw["branches"][1]["priority"] = 20
    tied = plan_rule_branches(parse_rule(raw), resolve_field=lambda _: "ready")
    assert tied.branch_keys == ("later",)


def test_all_match_plan_requires_every_branch_to_be_known() -> None:
    rule = parse_rule(_synthetic_branch_rule(mode="all_match"))
    selected = plan_rule_branches(rule, resolve_field=lambda _: "ready")
    assert selected.branch_keys == ("earlier", "later")
    assert selected.enter_action_keys == ("earlier_action", "later_action")
    blocked = plan_rule_branches(rule, resolve_field=lambda _: None)
    assert blocked.result.value is Truth.UNKNOWN
    assert blocked.enter_action_keys == ()
