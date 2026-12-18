"""SP-3a 公司级费用（层二）的页面接口：看本月结果、手动「重算公司级费用」。

手动重算同步跑一次层二（拿月锁，拿不到 409）；幂等照店铺 × 月手动重算（终审 P2-04）：
同一个 Idempotency-Key = 同一次重算，日志 details.board = company_cost。
"""

from __future__ import annotations

import time
from datetime import date
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import SettlementCompanyCostMonth
from app.modules.settlement_profit.store_month.company_cost_calc import (
    CompanyMonthBusy,
    recalc_company_month,
)
from app.modules.settlement_profit.store_month.schemas import (
    CompanyCostGroup,
    CompanyCostMonthData,
    CompanyCostRecalcData,
    CompanyCostRecalcRequest,
)
from app.modules.settlement_profit.store_month.service import (
    ERR_IDEMPOTENCY,
    ERR_TIMEOUT,
    RECALC_TIMEOUT_MS,
    StoreMonthError,
)

ERR_COMPANY_BUSY = "COMPANY_COST_RECALC_BUSY"


def _money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.4f}"


def month_data(session: Session, bill_month: date) -> CompanyCostMonthData:
    month = SettlementCompanyCostMonth
    row = session.scalars(select(month).where(month.bill_month == bill_month)).one_or_none()
    if row is None:
        return CompanyCostMonthData(
            bill_month=bill_month,
            calculated=False,
            status=None,
            total_cny=None,
            g_cny=None,
            f_cny=None,
            fixed_cny=None,
            owner_count=0,
            remainder_cny=None,
            groups=[],
            provisional_reasons=[],
            gaps=[],
            journal_not_final=0,
            journal_cny_missing=0,
            calculated_at=None,
        )
    return CompanyCostMonthData(
        bill_month=bill_month,
        calculated=True,
        status=row.status,
        total_cny=_money(row.total_cny),
        g_cny=_money(row.g_cny),
        f_cny=_money(row.f_cny),
        fixed_cny=_money(row.fixed_cny),
        owner_count=row.owner_count,
        remainder_cny=_money(row.remainder_cny),
        groups=[CompanyCostGroup.model_validate(g) for g in (row.groups or [])],
        provisional_reasons=list(row.provisional_reasons or []),
        gaps=list(row.gaps or []),
        journal_not_final=row.journal_not_final,
        journal_cny_missing=row.journal_cny_missing,
        calculated_at=row.calculated_at,
    )


def _replay(
    session: Session, key: str, actor: str, payload: CompanyCostRecalcRequest
) -> CompanyCostRecalcData | None:
    from app.modules.settlement_profit.models import OpsSettlementRecalcControlLog as Log

    record = session.scalars(select(Log).where(Log.idempotency_key == key)).one_or_none()
    if record is None:
        return None
    details = record.details or {}
    same = (
        record.action == "manual_recalc"
        and record.actor_id == actor
        and details.get("board") == "company_cost"
        and details.get("bill_month") == payload.bill_month.isoformat()
        and isinstance(details.get("result"), dict)
    )
    if not same:
        raise StoreMonthError(
            409, ERR_IDEMPOTENCY, "这个请求编号已用于另一次重算；要再算一次请换新的请求编号"
        )
    return CompanyCostRecalcData.model_validate({**details["result"], "replayed": True})


def recalc(
    session: Session,
    payload: CompanyCostRecalcRequest,
    *,
    actor: str,
    request_id: str | None,
    idempotency_key: str,
) -> CompanyCostRecalcData:
    from app.modules.settlement_profit.order_review.recalc_control import log_manual_recalc

    key = idempotency_key.strip()
    replay = _replay(session, key, actor, payload)
    if replay is not None:
        session.rollback()
        return replay
    started = time.monotonic()
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text(f"SET LOCAL statement_timeout = {RECALC_TIMEOUT_MS}"))
    try:
        result = recalc_company_month(session, bill_month=payload.bill_month)
        data = CompanyCostRecalcData(
            bill_month=payload.bill_month,
            status=result.status,
            rows_written=result.rows_written,
            rows_unchanged=result.rows_unchanged,
            stores_skipped=result.stores_skipped,
            month=month_data(session, payload.bill_month),
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
        log_manual_recalc(
            session,
            actor=actor,
            request_id=request_id,
            idempotency_key=key,
            details={
                "board": "company_cost",
                "bill_month": payload.bill_month.isoformat(),
                "status": result.status,
                "result": data.model_dump(mode="json"),
            },
        )
        session.flush()
        session.commit()
    except CompanyMonthBusy:
        session.rollback()
        raise StoreMonthError(
            409, ERR_COMPANY_BUSY, "这个月的公司级费用正在重算，稍后再试"
        ) from None
    except IntegrityError:
        session.rollback()
        replay = _replay(session, key, actor, payload)
        if replay is None:
            raise
        return replay
    except DBAPIError as exc:
        session.rollback()
        if getattr(getattr(exc, "orig", None), "sqlstate", None) == "57014":
            raise StoreMonthError(
                503, ERR_TIMEOUT, "重算超过 60 秒，已取消；请稍后再试或找管理员"
            ) from None
        raise
    return data
