"""A past account month closes as soon as its last active line is final."""

from collections.abc import Iterable
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.api import ApiError

from .journal import STAGE_OK2
from .models import FinanceCashAccount, FinanceCashLine, FinanceCashLineState


def closed_months(session: Session, keys: set[str]) -> set[tuple[str, date]]:
    if not keys:
        return set()
    cutoff = datetime.now(ZoneInfo("Asia/Taipei")).date().replace(day=1)
    month = func.date_trunc("month", FinanceCashLine.business_date)
    rows = session.execute(
        select(FinanceCashLine.account_key, month)
        .outerjoin(FinanceCashLineState, FinanceCashLine.line_uid == FinanceCashLineState.line_uid)
        .where(
            FinanceCashLine.account_key.in_(keys),
            FinanceCashLine.voided_at.is_(None),
            FinanceCashLine.business_date < cutoff,
        )
        .group_by(FinanceCashLine.account_key, month)
        .having(func.count() == func.count().filter(FinanceCashLineState.stage == STAGE_OK2))
    )
    return {(key, day.date()) for key, day in rows}


def guard_months(session: Session, targets: Iterable[tuple[str, date]]) -> None:
    periods = {(key, day.replace(day=1)) for key, day in targets}
    if not periods:
        return
    keys = {key for key, _ in periods}
    # Order all accounts first, then read a fresh READ COMMITTED snapshot. This
    # serializes final review against imports even when the new line has no ID yet.
    session.scalars(
        select(FinanceCashAccount.account_key)
        .where(FinanceCashAccount.account_key.in_(keys))
        .order_by(FinanceCashAccount.account_key)
        .with_for_update()
    ).all()
    if periods & closed_months(session, keys):
        raise ApiError(
            code="CASHFLOW_MONTH_CLOSED",
            status_code=409,
            message="该资金账户当月已全部终审并锁账，不能新增、补录或修改",
        )
