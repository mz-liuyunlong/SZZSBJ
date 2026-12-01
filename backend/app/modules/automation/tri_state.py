"""Pure three-state boolean algebra for compiled automation conditions."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from itertools import islice
from typing import Literal

from app.modules.automation.contracts import ContractError


class Truth(StrEnum):
    TRUE = "TRUE"
    FALSE = "FALSE"
    UNKNOWN = "UNKNOWN"


class UnknownReason(StrEnum):
    MISSING = "MISSING"
    STALE = "STALE"
    INVALID = "INVALID"
    AMBIGUOUS = "AMBIGUOUS"
    INCOMPLETE_HISTORY = "INCOMPLETE_HISTORY"
    DIVISION_BY_ZERO = "DIVISION_BY_ZERO"


@dataclass(frozen=True, slots=True)
class TruthResult:
    value: Truth
    reasons: frozenset[UnknownReason] = frozenset()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.value, Truth)
            or not isinstance(self.reasons, frozenset)
            or any(not isinstance(reason, UnknownReason) for reason in self.reasons)
        ):
            raise ContractError("INVALID_TRUTH_RESULT")
        if (self.value is Truth.UNKNOWN) != bool(self.reasons):
            raise ContractError("INVALID_UNKNOWN_REASON_STATE")


TRUE = TruthResult(Truth.TRUE)
FALSE = TruthResult(Truth.FALSE)


def unknown(reason: UnknownReason) -> TruthResult:
    return TruthResult(Truth.UNKNOWN, frozenset({reason}))


def tri_not(value: TruthResult) -> TruthResult:
    if value.value is Truth.UNKNOWN:
        return value
    return FALSE if value.value is Truth.TRUE else TRUE


def tri_logic(op: Literal["AND", "OR"], values: Iterable[TruthResult]) -> TruthResult:
    """Evaluate all children so UNKNOWN provenance is kept when decisive values are absent."""
    items = tuple(islice(values, 101))
    if len(items) > 100:
        raise ContractError("LOGIC_COMPLEXITY_LIMIT")
    if not items:
        raise ContractError("EMPTY_LOGIC")
    if op == "AND":
        if any(item.value is Truth.FALSE for item in items):
            return FALSE
        if all(item.value is Truth.TRUE for item in items):
            return TRUE
    elif op == "OR":
        if any(item.value is Truth.TRUE for item in items):
            return TRUE
        if all(item.value is Truth.FALSE for item in items):
            return FALSE
    else:
        raise ContractError("INVALID_LOGIC_OPERATOR")
    reasons = frozenset().union(*(item.reasons for item in items))
    return TruthResult(Truth.UNKNOWN, reasons)
