"""订单审核只读建议。历史样本按页批量取，决不把建议写回结算或审核事实。"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Date, String, column, select, tuple_, values
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import (
    SettlementMonthClose,
)
from app.modules.settlement_profit.models import (
    SettlementOrderLine as Line,
)
from app.modules.settlement_profit.models import (
    SettlementOrderReview as Review,
)
from app.modules.settlement_profit.transaction_types import categorize

from .calc import CHANGED_AFTER_REVIEW
from .rules import money as round_money
from .schemas import AverageAmount, FixedValueSuggestion, money

type Window = tuple[str, str, str, date, date]
type Totals = dict[str, tuple[Decimal, Decimal]]
COSTS = {"purchase": "purchase_cny", "head": "head_cny", "last_leg": "last_leg_cny"}


def _fixed(segment: dict[str, Any]) -> bool:
    # 逐格保存后 kind 变成 entry，仍需识别未录的其他项，也不能将其当作历史样本。
    return segment.get("kind") == "fixed_value" or segment.get("source_kind") == "fixed_value"


def _window(line: Line, review: Review) -> Window | None:
    if (
        review.review_status not in {"pending", "rejected"}
        or line.frozen_at
        or review.frozen_at
        or line.line_kind != "sale"
        or line.quantity <= 0
        or not line.posted_date
        or not line.msku
        or not any(_fixed(s) for s in line.cost_sources)
        or any(s.get("msku") and s["msku"] != line.msku for s in line.cost_sources)
    ):
        return None
    end = line.posted_date.replace(day=1)
    year, month = divmod(end.month - 4, 12)
    return (
        line.store_id,
        line.msku,
        line.fulfillment_type,
        date(end.year + year, month + 1, 1),
        end,
    )


def _accumulate(totals: Totals, row: Any) -> None:
    if any(
        _fixed(s)
        or s.get("kind") == "cancelled_refund"
        or (s.get("msku") and s["msku"] != row.msku)
        for s in row.cost_sources
    ):
        return
    # 事实列缺费用时也存 0。只有存在对应账单明细的零费用才计入件数。
    categories = {
        categorize(*parts) for code in row.transaction_types if len(parts := code.split("|")) == 3
    }
    for key, amount in (
        ("commission", row.commission_usd),
        ("wfs_fulfillment_fee", row.wfs_fulfillment_fee_usd),
        ("purchase", row.purchase_cny),
        ("head", row.head_cny),
        ("last_leg", row.last_leg_cny),
    ):
        if amount is None or (key in {"purchase", "head"} and amount <= 0):
            continue
        if key not in COSTS and amount == 0 and key not in categories:
            continue
        total, qty = totals.get(key, (Decimal(0), Decimal(0)))
        totals[key] = total + amount, qty + row.quantity


def _history(session: Session, account: str, windows: set[Window]) -> dict[Window, Totals]:
    w = values(
        column("store", String),
        column("msku", String),
        column("mode", String),
        column("start", Date),
        column("stop", Date),
        name="windows",
    ).data(list(windows))
    stmt = (
        select(
            *w.c,
            Line.quantity,
            Line.transaction_types,
            Line.cost_sources,
            Line.commission_usd,
            Line.wfs_fulfillment_fee_usd,
            Line.purchase_cny,
            Line.head_cny,
            Line.last_leg_cny,
        )
        .select_from(w)
        .join(
            Line,
            (Line.store_id == w.c.store)
            & (Line.msku == w.c.msku)
            & (Line.fulfillment_type == w.c.mode)
            & (Line.posted_date >= w.c.start)
            & (Line.posted_date < w.c.stop),
        )
        .join(
            Review,
            (Review.store_id == Line.store_id)
            & (Review.period_key == Line.period_key)
            & (Review.line_key == Line.line_key)
            & (Review.content_hash == Line.content_hash),
        )
        .where(
            Line.source_account_ref == account,
            Line.is_current.is_(True),
            Line.line_kind == "sale",
            Line.quantity > 0,
            Review.row_kind == "order",
            ~Review.reasons.contains([CHANGED_AFTER_REVIEW]),
            Review.review_status.in_(("auto", "final_passed")),
        )
    )
    result: dict[Window, Totals] = defaultdict(dict)
    for row in session.execute(stmt.execution_options(yield_per=500)):
        _accumulate(result[(row.store, row.msku, row.mode, row.start, row.stop)], row)
    return result


def _suggest(line: Line, window: Window, totals: Totals) -> FixedValueSuggestion:
    fixed = [s for s in line.cost_sources if _fixed(s)]
    qty = sum((Decimal(s.get("quantity") or "0") for s in fixed), Decimal(0))
    mixed = len(fixed) != len(line.cost_sources) or qty != line.quantity
    amounts = {}
    for key in (
        "commission",
        "purchase",
        "head",
        "last_leg" if line.fulfillment_type == "seller" else "wfs_fulfillment_fee",
    ):
        cost = key in COSTS
        if cost and getattr(line, COSTS[key]) is not None:
            continue
        currency = "CNY" if cost else "USD"
        amount, count = totals.get(key, (Decimal(0), Decimal(0)))
        applicable = qty if cost else line.quantity
        unit = round_money(amount / count) if count and applicable > 0 else None
        reason = None
        if unit is None:
            reason = "无有效样本" if count == 0 else "固定值件数缺失"
        elif cost and mixed:
            reason = "仅固定值段，混合来源请人工核实"
        amounts[key] = AverageAmount(
            unit=money(unit, currency),
            total=money(round_money(unit * applicable) if unit is not None else None, currency),
            sample_quantity=str(count),
            applicable_quantity=str(applicable),
            can_prefill=cost and reason is None,
            reason=reason,
        )
    return FixedValueSuggestion(start=window[3], end=window[4] - timedelta(days=1), amounts=amounts)


def suggestions(
    session: Session, account: str, rows: list[tuple[Line, Review]]
) -> dict[UUID, FixedValueSuggestion]:
    targets = [(line, window) for line, review in rows if (window := _window(line, review))]
    if not targets:
        return {}
    close = SettlementMonthClose
    months = {(line.store_id, line.bill_month) for line, _ in targets}
    states = session.execute(
        select(close.store_id, close.bill_month, close.action)
        .where(tuple_(close.store_id, close.bill_month).in_(months))
        .distinct(close.store_id, close.bill_month)
        .order_by(close.store_id, close.bill_month, close.seq.desc())
    )
    locked = {(store, month) for store, month, action in states if action == "close"}
    targets = [(line, w) for line, w in targets if (line.store_id, line.bill_month) not in locked]
    if not targets:
        return {}
    history = _history(session, account, {w for _, w in targets})
    return {line.id: _suggest(line, w, history.get(w, {})) for line, w in targets}
