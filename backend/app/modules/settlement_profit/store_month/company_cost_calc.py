"""层二（SP-3a）：一个账单月、全部店铺的公司级费用与纯利入库。

入口 recalc_company_month(账单月)：
1. 拿（账单月）一把事务级 advisory lock，拿不到 → CompanyMonthBusy（队列行留到下一轮）。
2. 读设置（公司级费用分摊参数、参与分摊的公司主体，取生效月 ≤ 账单月的最新一行）、
   日记账（finance_cashflow.category_amounts，和日记账页面同一份计算）、本月全部结果行。
3. 纯函数（company_cost.py）算总额 C、暂算原因、各行分摊；纯利 = 结算利润（人民币）− 分摊。
4. 月表 fact_settlement_company_cost_month 按输入摘要判断，不变不写。
5. 结果行按店铺写（审核 P2-3）：先对这家店 try_lock（不等待，和层一同一把锁）；拿不到 / 读后
   销售额或负责人变了 → 跳过这家店，并再放一行「全店」行。行逐行比「两列 + data_gaps」，不同才写
   （审核 P2-4）。层二**不动** content_hash / calc_version：层一按 content_hash 判断内容有没有变，
   层二写的两列不会让层一误以为变了；层一真重写一行时才把两列置空、记 pending_layer2。
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import (
    SettlementCompanyCostMonth,
    SettlementProfitItemMonth,
    SettlementSetting,
)
from app.modules.settlement_profit.order_review.calc import load_settings
from app.modules.settlement_profit.order_review.rules import bill_month_of
from app.modules.settlement_profit.store_month.calc import try_lock
from app.modules.settlement_profit.store_month.company_cost import (
    COMPANY_CATEGORIES,
    AllocationSettings,
    CostLineIn,
    RowIn,
    allocate_company_cost,
    bill_month_total,
    month_costs,
    net_profit,
    parse_settings,
    source_months,
)
from app.modules.settlement_profit.store_month.compute import GAP_LAYER2

COMPANY_CALC_VERSION: Final = "2026-12-18.1"
SHANGHAI: Final = ZoneInfo("Asia/Shanghai")
ALLOCATION_KEY: Final = "company_cost_allocation"
ENTITIES_KEY: Final = "company_cost_entities"

CostLoader = Callable[[Session, date, date], Iterable[Any]]


class CompanyMonthBusy(Exception):  # noqa: N818 - 业务信号：这个月的层二正在跑
    code = "COMPANY_COST_RECALC_BUSY"


@dataclass(slots=True)
class CompanyMonthResult:
    status: str  # calculated / unchanged
    total_cny: Decimal | None = None
    provisional_reasons: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    month_written: bool = False
    rows_written: int = 0
    rows_unchanged: int = 0
    stores_skipped: list[str] = field(default_factory=list)


def month_lock_key(bill_month: date) -> int:
    digest = hashlib.sha256(f"company_cost:{bill_month.isoformat()}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def try_month_lock(session: Session, bill_month: date) -> bool:
    if session.get_bind().dialect.name != "postgresql":
        return True
    return bool(
        session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": month_lock_key(bill_month)}
        )
    )


def _setting(session: Session, key: str, bill_month: date) -> dict[str, Any] | None:
    row = session.scalars(
        select(SettlementSetting)
        .where(
            SettlementSetting.setting_key == key, SettlementSetting.effective_month <= bill_month
        )
        .order_by(SettlementSetting.effective_month.desc())
        .limit(1)
    ).one_or_none()
    return None if row is None else dict(row.value or {})


def day_to_bill_month(session: Session) -> Callable[[date], date]:
    """每天归哪个账单月：和账单期归月同一个算法（full_recalc._period_pairs，审核 P2-1）。

    先按 5 号猜月，再取那个月生效的分界日。"""
    cutoffs: dict[date, int] = {}

    def of(day: date) -> date:
        guess = bill_month_of(day, 5)
        cutoff = cutoffs.setdefault(
            guess, load_settings(session, bill_month=guess).bill_month_cutoff_day
        )
        return bill_month_of(day, cutoff)

    return of


def _default_loader(session: Session, start: date, end: date) -> Iterable[Any]:
    # 导师的只读入口（finance_cashflow 由代码AI-1 维护，本模块只调用）
    from app.modules.finance_cashflow.category_amounts import category_amounts

    return category_amounts(session, start=start, end=end, categories=COMPANY_CATEGORIES)


def _cost_lines(rows: Iterable[Any]) -> list[CostLineIn]:
    return [
        CostLineIn(
            business_date=row.business_date,
            entity=row.entity,
            category_code=row.category_code,
            stage=row.stage,
            expense_cny=row.expense_cny,
        )
        for row in rows
    ]


def _month_end(month: date) -> date:
    return (month.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _digest(payload: dict[str, Any]) -> str:
    body = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _target(
    row: SettlementProfitItemMonth, cost: Decimal | None, gaps: Sequence[str]
) -> tuple[Decimal | None, Decimal | None, list[str]]:
    keep = [g for g in (row.data_gaps or []) if g != GAP_LAYER2 and not g.startswith("company_")]
    new_gaps = sorted({*keep, *gaps})
    return cost, net_profit(row.settlement_profit_cny, cost), new_gaps


def _same(a: Decimal | None, b: Decimal | None) -> bool:
    return (a is None and b is None) or (a is not None and b is not None and a == b)


def recalc_company_month(
    session: Session,
    *,
    bill_month: date,
    now: datetime | None = None,
    today: date | None = None,
    lock: bool = True,
    loader: CostLoader | None = None,
) -> CompanyMonthResult:
    if bill_month.day != 1:
        raise ValueError("bill_month must be the first day of a month")
    if lock and not try_month_lock(session, bill_month):
        raise CompanyMonthBusy(bill_month.isoformat())
    at = now or datetime.now(UTC)
    today = today or at.astimezone(SHANGHAI).date()

    allocation, gap = parse_settings(
        _setting(session, ALLOCATION_KEY, bill_month), _setting(session, ENTITIES_KEY, bill_month)
    )
    profit = SettlementProfitItemMonth
    rows = list(
        session.scalars(
            select(profit).where(profit.bill_month == bill_month).order_by(profit.id)
        ).all()
    )
    snapshot = {row.id: (row.store_id, row.owner_id, row.sales_usd) for row in rows}

    result = CompanyMonthResult(status="calculated")
    by_row: dict[Any, Decimal | None]
    month_payload: dict[str, Any]
    if allocation is None:
        result.gaps = [gap or "company_cost_settings_missing"]
        by_row = {row.id: None for row in rows}
        month_payload = {"gaps": result.gaps}
        month_values: dict[str, Any] = {
            "total_cny": None,
            "g_cny": None,
            "f_cny": None,
            "fixed_cny": None,
            "owner_count": 0,
            "remainder_cny": None,
            "groups": [],
            "provisional_reasons": [],
            "gaps": result.gaps,
            "journal_not_final": 0,
            "journal_cny_missing": 0,
        }
    else:
        first, second = source_months(bill_month)
        lines = _cost_lines((loader or _default_loader)(session, first, _month_end(second)))
        costs = month_costs(lines, allocation.entities)
        total = bill_month_total(bill_month, costs, day_to_bill_month(session), today)
        out = allocate_company_cost(
            total.total_cny,
            [RowIn(str(r.id), r.owner_id, r.sales_usd) for r in rows],
            allocation,
        )
        result.total_cny = total.total_cny
        result.provisional_reasons = total.provisional
        result.gaps = out.gaps
        if out.gaps:
            by_row = {row.id: None for row in rows}
        else:
            by_row = {row.id: out.by_row.get(str(row.id)) for row in rows}
        groups = [
            {
                "owner_id": g.owner_id or None,
                "excluded": g.excluded,
                "fixed_cny": str(g.fixed_cny),
                "sales_usd": str(g.sales_usd),
                "allocated_cny": str(g.allocated_cny),
            }
            for g in out.groups
        ]
        month_values = {
            "total_cny": total.total_cny,
            "g_cny": total.g_cny,
            "f_cny": total.f_cny,
            "fixed_cny": allocation.fixed_cny,
            "owner_count": out.owner_count,
            "remainder_cny": out.remainder_cny,
            "groups": groups,
            "provisional_reasons": total.provisional,
            "gaps": out.gaps,
            "journal_not_final": total.not_final,
            "journal_cny_missing": total.cny_missing,
        }
        month_payload = {**month_values, "by_row": {str(k): v for k, v in by_row.items()}}

    digest = _digest({"v": COMPANY_CALC_VERSION, **month_payload})
    month_row = session.scalars(
        select(SettlementCompanyCostMonth).where(
            SettlementCompanyCostMonth.bill_month == bill_month
        )
    ).one_or_none()
    if month_row is None or month_row.input_hash != digest:
        if month_row is None:
            month_row = SettlementCompanyCostMonth(bill_month=bill_month)
            session.add(month_row)
        for name, value in month_values.items():
            setattr(month_row, name, value)
        month_row.input_hash = digest
        month_row.calc_version = COMPANY_CALC_VERSION
        month_row.calculated_at = at
        month_row.updated_at = at
        result.month_written = True

    by_store: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        by_store[row.store_id].append(row.id)
    for store_id in sorted(by_store):
        if lock and not try_lock(session, store_id, bill_month):
            result.stores_skipped.append(store_id)
            continue
        current = list(
            session.scalars(
                select(profit)
                .where(profit.store_id == store_id, profit.bill_month == bill_month)
                .order_by(profit.id)
                .with_for_update()
            ).all()
        )
        ids = {row.id for row in current}
        if ids != set(by_store[store_id]) or any(
            (row.store_id, row.owner_id, row.sales_usd) != snapshot[row.id] for row in current
        ):
            # 读完以后层一改过这家店：这轮不写，层一已（或这里再）放「全店」行
            result.stores_skipped.append(store_id)
            continue
        for row in current:
            if row.frozen_at is not None:
                continue  # 已结账冻结的行不动（SP-4）
            cost, net, gaps = _target(row, by_row.get(row.id), result.gaps)
            if (
                _same(row.company_cost_cny, cost)
                and _same(row.net_profit_cny, net)
                and list(row.data_gaps or []) == gaps
            ):
                result.rows_unchanged += 1
                continue
            row.company_cost_cny = cost
            row.net_profit_cny = net
            row.data_gaps = gaps
            row.updated_at = at
            result.rows_written += 1
    if result.stores_skipped:
        from app.modules.settlement_profit.store_month.recalc_queue import enqueue_all_stores

        enqueue_all_stores(session, bill_month=bill_month, reason="layer2_store_busy", now=at)
    session.flush()
    if not (result.month_written or result.rows_written):
        result.status = "unchanged"
    return result


def settings_for(session: Session, bill_month: date) -> AllocationSettings | None:
    """给页面 / 脚本用：本月生效的分摊设置（没配好返回 None）。"""
    parsed, _ = parse_settings(
        _setting(session, ALLOCATION_KEY, bill_month), _setting(session, ENTITIES_KEY, bill_month)
    )
    return parsed
