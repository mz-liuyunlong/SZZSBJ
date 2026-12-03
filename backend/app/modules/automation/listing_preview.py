"""Bounded B01 Listing condition preview; no publication or actions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.modules.automation.contracts import ContractError
from app.modules.automation.expressions import (
    CompareExpr,
    Expr,
    FieldExpr,
    LiteralExpr,
    LogicExpr,
    parse_expression,
)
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
from app.modules.data_pages.automation_listing_source import (
    MAX_PAGE,
    ListingSnapshot,
    scan_listing_snapshots,
)

_PREVIEW_FIELDS = frozenset({"listing_status", "wfs_available_quantity", "calculated_at"})
_MAX_SCAN = 10_000


@dataclass(frozen=True, slots=True)
class ListingPreviewCounts:
    scanned: int
    matched: int
    not_matched: int
    unknown: int


def _value(node: Expr, row: ListingSnapshot) -> object:
    if isinstance(node, FieldExpr):
        if node.relation_path or node.source_ref is not None or node.id not in _PREVIEW_FIELDS:
            raise ContractError("LISTING_PREVIEW_FIELD_NOT_ALLOWED")
        return getattr(row, node.id)
    if isinstance(node, LiteralExpr):
        if node.type in {"decimal", "percent", "money"}:
            return Decimal(node.value)
        if node.type == "date":
            return date.fromisoformat(node.value)
        if node.type == "timestamp":
            return datetime.fromisoformat(node.value)
        if node.type in {"null", "integer", "boolean", "string", "enum", "id"}:
            return node.value
    raise ContractError("LISTING_PREVIEW_EXPRESSION_UNSUPPORTED")


def _compare(node: CompareExpr, row: ListingSnapshot) -> TruthResult:
    left = _value(node.left, row)
    if node.op == "is_null":
        return TRUE if left is None else FALSE
    if node.op == "is_not_null":
        return FALSE if left is None else TRUE
    right = _value(node.right, row) if node.right is not None else None
    bounds = tuple(_value(bound, row) for bound in node.bounds or ())
    operands = bounds if bounds else (right,)
    if left is None or any(value is None for value in operands):
        return unknown(UnknownReason.MISSING)
    if any(type(left) is not type(value) for value in operands):
        return unknown(UnknownReason.INVALID)
    try:
        result = {
            "eq": lambda: left == right,
            "ne": lambda: left != right,
            "gt": lambda: left > right,
            "gte": lambda: left >= right,
            "lt": lambda: left < right,
            "lte": lambda: left <= right,
            "between": lambda: bounds[0] <= left <= bounds[1],
        }[node.op]()
    except (KeyError, TypeError, ValueError):
        raise ContractError("LISTING_PREVIEW_EXPRESSION_UNSUPPORTED") from None
    return TRUE if result else FALSE


def _evaluate(node: Expr, row: ListingSnapshot) -> TruthResult:
    if isinstance(node, LogicExpr):
        if node.op == "NOT":
            return tri_not(_evaluate(node.args[0], row))
        return tri_logic(node.op, (_evaluate(child, row) for child in node.args))
    if isinstance(node, CompareExpr):
        return _compare(node, row)
    if isinstance(node, LiteralExpr) and node.type == "boolean":
        return TRUE if node.value else FALSE
    raise ContractError("LISTING_PREVIEW_EXPRESSION_UNSUPPORTED")


def evaluate_listing_condition(expression: Expr, row: ListingSnapshot) -> TruthResult:
    """Evaluate one approved-field condition without treating missing values as zero."""
    return _evaluate(expression, row)


def preview_listing_condition(
    engine: Engine,
    *,
    principal: Principal,
    source_account_ref: str,
    condition: dict[str, object],
    max_scan: int = _MAX_SCAN,
) -> ListingPreviewCounts:
    """Evaluate a narrow condition in one repeatable, read-only DB snapshot.

    The result contains only counts. This is an isolated internal preview, not a
    rule publication gate or evidence that the source has event/history support.
    """
    if type(max_scan) is not int or not 1 <= max_scan <= _MAX_SCAN:
        raise ContractError("LISTING_PREVIEW_SCAN_LIMIT")
    expression = parse_expression(condition)
    # Validate every branch before touching the database, including branches
    # whose truth value could otherwise short-circuit evaluation.
    probe = ListingSnapshot("", "", None, None, datetime.now(UTC))
    _evaluate(expression, probe)
    counts = {Truth.TRUE: 0, Truth.FALSE: 0, Truth.UNKNOWN: 0}
    scanned = 0
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            connection.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
            with Session(bind=connection) as session:
                cursor: tuple[str, str] | None = None
                while True:
                    page = scan_listing_snapshots(
                        session,
                        principal=principal,
                        source_account_ref=source_account_ref,
                        limit=min(MAX_PAGE, max_scan - scanned),
                        after=cursor,
                    )
                    for row in page.rows:
                        counts[evaluate_listing_condition(expression, row).value] += 1
                    scanned += len(page.rows)
                    if page.next_cursor is None:
                        break
                    if scanned >= max_scan:
                        raise ContractError("LISTING_PREVIEW_SCAN_LIMIT")
                    cursor = page.next_cursor
        finally:
            # Even a successful preview is never committed.
            transaction.rollback()
    return ListingPreviewCounts(
        scanned=scanned,
        matched=counts[Truth.TRUE],
        not_matched=counts[Truth.FALSE],
        unknown=counts[Truth.UNKNOWN],
    )
