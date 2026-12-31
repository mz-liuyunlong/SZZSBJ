"""Freeze the signed promotion allocation alongside each period's product snapshot."""

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from .compute import OrderLineIn, ReconcileOut, StoreMonthOut
from .display_sources import DisplayInputs, DisplayLine, dates_for
from .platform_fees import VERSION, attach_platform


def bookings(
    session: Session, store: str, month: date, keys: list[str], lines: list[OrderLineIn]
) -> dict[str, dict[str, Any]]:
    if not keys:
        return {}
    inputs = DisplayInputs(
        store,
        month,
        [
            DisplayLine(r.line_key, r.period_key, r.item_id, r.msku, r.sku, dict(r.amounts))
            for r in lines
        ],
        {},
        [],
        None,
        dates_for(session, store, keys),
    )
    scratch = StoreMonthOut([], [], [ReconcileOut(k, {"detail": {}}) for k in keys], [])
    attach_platform(session, inputs, scratch, promotion_only=True)
    return {r.period_key: r.values["detail"][VERSION] for r in scratch.reconcile}
