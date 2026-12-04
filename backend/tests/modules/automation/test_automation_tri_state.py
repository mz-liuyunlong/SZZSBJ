"""Synthetic truth tables; no business source or channel is accessed."""

from itertools import product

import pytest

from app.modules.automation.contracts import ContractError
from app.modules.automation.tri_state import (
    FALSE,
    TRUE,
    Truth,
    TruthResult,
    UnknownReason,
    tri_logic,
    tri_not,
    unknown,
)


@pytest.mark.parametrize("left,right", list(product(Truth, repeat=2)))
def test_three_state_and_or_truth_tables(left: Truth, right: Truth):
    def result(value: Truth) -> TruthResult:
        return unknown(UnknownReason.MISSING) if value is Truth.UNKNOWN else TruthResult(value)

    pair = (result(left), result(right))
    expected_and = (
        Truth.FALSE
        if Truth.FALSE in (left, right)
        else Truth.UNKNOWN
        if Truth.UNKNOWN in (left, right)
        else Truth.TRUE
    )
    expected_or = (
        Truth.TRUE
        if Truth.TRUE in (left, right)
        else Truth.UNKNOWN
        if Truth.UNKNOWN in (left, right)
        else Truth.FALSE
    )
    assert tri_logic("AND", pair).value is expected_and
    assert tri_logic("OR", pair).value is expected_or


def test_unknown_reasons_survive_only_without_decisive_value():
    missing = unknown(UnknownReason.MISSING)
    stale = unknown(UnknownReason.STALE)
    assert tri_logic("AND", (TRUE, missing, stale)).reasons == {
        UnknownReason.MISSING,
        UnknownReason.STALE,
    }
    assert tri_logic("AND", (FALSE, missing)) == FALSE
    assert tri_logic("OR", (TRUE, stale)) == TRUE
    assert tri_not(missing) == missing
    assert tri_not(TRUE) == FALSE
    assert tri_not(FALSE) == TRUE


def test_unknown_cannot_be_silent_or_attached_to_known_result():
    with pytest.raises(ContractError, match="INVALID_UNKNOWN_REASON_STATE"):
        TruthResult(Truth.UNKNOWN)
    with pytest.raises(ContractError, match="INVALID_UNKNOWN_REASON_STATE"):
        TruthResult(Truth.FALSE, frozenset({UnknownReason.INVALID}))
    with pytest.raises(ContractError, match="INVALID_TRUTH_RESULT"):
        TruthResult("TRUE")


def test_empty_or_unsupported_logic_is_rejected():
    with pytest.raises(ContractError, match="EMPTY_LOGIC"):
        tri_logic("AND", ())
    with pytest.raises(ContractError, match="INVALID_LOGIC_OPERATOR"):
        tri_logic("XOR", (TRUE, FALSE))
    with pytest.raises(ContractError, match="LOGIC_COMPLEXITY_LIMIT"):
        tri_logic("AND", (TRUE for _ in range(101)))
