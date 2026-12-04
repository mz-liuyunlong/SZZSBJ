"""Bounded B01 Listing condition preview; no publication or actions."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.modules.automation.contracts import ContractError
from app.modules.automation.evaluation import evaluate_condition
from app.modules.automation.expressions import (
    CompareExpr,
    Expr,
    FieldExpr,
    LiteralExpr,
    LogicExpr,
    parse_expression,
)
from app.modules.automation.tri_state import Truth, TruthResult
from app.modules.data_pages.automation_listing_source import (
    MAX_PAGE,
    ListingSnapshot,
    scan_listing_snapshots,
)

_PREVIEW_FIELDS = frozenset({"listing_status", "wfs_available_quantity", "calculated_at"})
_PREVIEW_TYPES = {
    "listing_status": "string",
    "wfs_available_quantity": "decimal",
    "calculated_at": "timestamp",
}
_MAX_SCAN = 10_000


@dataclass(frozen=True, slots=True)
class ListingPreviewCounts:
    scanned: int
    matched: int
    not_matched: int
    unknown: int


def evaluate_listing_condition(expression: Expr, row: ListingSnapshot) -> TruthResult:
    """Evaluate one approved-field condition without treating missing values as zero."""

    def resolve(field: str) -> object:
        if field not in _PREVIEW_FIELDS:
            raise ContractError("LISTING_PREVIEW_FIELD_NOT_ALLOWED")
        return getattr(row, field)

    return evaluate_condition(expression, resolve_field=resolve)


def _validate_preview_expression(expression: Expr) -> None:
    """Restrict the isolated preview to approved fields and supported operations."""
    if isinstance(expression, LogicExpr):
        if not expression.args:
            raise ContractError("LISTING_PREVIEW_EXPRESSION_UNSUPPORTED")
        for child in expression.args:
            _validate_preview_expression(child)
        return
    if isinstance(expression, LiteralExpr) and expression.type == "boolean":
        return
    if not isinstance(expression, CompareExpr):
        raise ContractError("LISTING_PREVIEW_EXPRESSION_UNSUPPORTED")
    field = expression.left
    if (
        not isinstance(field, FieldExpr)
        or field.relation_path
        or field.source_ref is not None
        or field.id not in _PREVIEW_FIELDS
    ):
        raise ContractError("LISTING_PREVIEW_FIELD_NOT_ALLOWED")
    if expression.op in {"is_null", "is_not_null"}:
        return
    if expression.op not in {"eq", "ne", "gt", "gte", "lt", "lte", "between"}:
        raise ContractError("LISTING_PREVIEW_EXPRESSION_UNSUPPORTED")
    if field.id == "listing_status" and expression.op not in {"eq", "ne"}:
        raise ContractError("LISTING_PREVIEW_EXPRESSION_UNSUPPORTED")
    operands = expression.bounds if expression.bounds is not None else [expression.right]
    if any(
        not isinstance(item, LiteralExpr) or item.type != _PREVIEW_TYPES[field.id]
        for item in operands
    ):
        raise ContractError("LISTING_PREVIEW_EXPRESSION_UNSUPPORTED")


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
    _validate_preview_expression(expression)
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
