"""Read-only cross-period evidence. Never used by approval, allocation or profit."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.modules.walmart_bills.models import WalmartBillLine as Bill
from app.modules.walmart_bills.models import WalmartBillPeriod as PeriodRow
from app.modules.wfs_fees.inbound_period import PENDING
from app.modules.wfs_fees.models import SUPERSEDED_BY_KEY
from app.modules.wfs_fees.models import WalmartWfsFeeLine as Line
from app.modules.wfs_fees.parsing import INBOUND_FEE
from app.modules.wfs_fees.service import SOURCE_REF

if TYPE_CHECKING:
    from app.modules.wfs_fees.period_read import Period

RC = "RC_InventoryDisposalFee"


class Share(BaseModel):
    report_date: date
    amount: Decimal
    rows: int


class CrossEvidence(BaseModel):
    kind: Literal["disposal", "inbound"]
    total: Decimal
    shares: list[Share]
    bill_date: date | None = None
    settlement_date: date | None = None


def _disposal(session, periods, dates):
    neighbours = set()
    by_store = defaultdict(list)
    for pair, day in dates.items():
        by_store[pair[0]].append((day, pair))
    for values in by_store.values():
        values.sort()
        days = Counter(d for d, _ in values)
        for (d1, a), (d2, b) in zip(values, values[1:], strict=False):
            if (a in periods or b in periods) and days[d1] == days[d2] == 1:
                neighbours.add((a, b))
    if not neighbours:
        return
    keys = {key for pair in neighbours for key in pair}
    ledger = defaultdict(Counter)
    fees = defaultdict(Counter)
    bad = set()
    for sid, key, order, gtin, amount, currency in session.execute(
        select(
            Bill.store_id,
            Bill.report_key,
            Bill.customer_order_no,
            Bill.partner_gtin,
            Bill.amount,
            Bill.currency_code,
        ).where(
            Bill.source_account_ref == SOURCE_REF,
            tuple_(Bill.store_id, Bill.report_key).in_(keys),
            Bill.transaction_description == "WFS Returned Item Disposal Fee",
            Bill.delete_flag == 0,
            Bill.missing_since.is_(None),
        )
    ):
        if currency != "USD" or not order or not (gtin or "").lstrip("0"):
            bad.add((sid, key))
        ledger[sid, key][order, (gtin or "").lstrip("0"), amount] += 1
    for sid, key, order, gtin, amount, edited, conflict in session.execute(
        select(
            Line.store_id,
            Line.report_key,
            Line.extra["order_id"].astext,
            Line.gtin,
            Line.amount_usd,
            Line.override_usd,
            Line.edit_conflict,
        ).where(
            Line.source_account_ref == SOURCE_REF,
            tuple_(Line.store_id, Line.report_key).in_(keys),
            Line.parent_line_id.is_(None),
            Line.missing_since.is_(None),
            Line.fee_type == RC,
            Line.fee_source == "settlement",
            ~func.jsonb_exists(Line.extra, SUPERSEDED_BY_KEY),
        )
    ):
        if edited is not None or conflict or not order or not gtin.lstrip("0"):
            bad.add((sid, key))
        fees[sid, key][order, gtin.lstrip("0"), amount] += 1
    options = defaultdict(list)
    for a, b in neighbours:
        if a in bad or b in bad:
            continue
        # Subtract equal occurrences in each period first, preserving multiplicity.
        x, y = ledger[a] - fees[a], ledger[b] - fees[b]
        if not (x or y) or x != fees[b] - ledger[b] or y != fees[a] - ledger[a]:
            continue
        for pair in (a, b):
            options[pair].append((a, b, x, y))
    for pair, p in periods.items():
        if len(options[pair]) != 1:
            continue
        ((a, b, x, y),) = options[pair]
        if len(options[a]) > 1 or len(options[b]) > 1:
            continue

        def net(counter):
            return sum((k[2] * n for k, n in counter.items()), Decimal(0))

        # A category present on one side only has a null delta in the board.
        # Check both amounts and multiplicities, without replacing its original delta.
        if not any(
            c.fee_type == RC
            and c.bill_rows == ledger[pair].total()
            and c.report_rows == fees[pair].total()
            and (c.bill_amount or 0) == net(ledger[pair])
            and (c.report_amount or 0) == net(fees[pair])
            for c in p.categories
        ):
            continue
        for src, dst, counts in ((a, b, x), (b, a, y)):
            if counts:
                p.cross_period.append(
                    CrossEvidence(
                        kind="disposal",
                        total=net(counts),
                        bill_date=dates[src],
                        settlement_date=dates[dst],
                        shares=[
                            Share(report_date=dates[dst], amount=net(counts), rows=counts.total())
                        ],
                    )
                )


def _inbound(session, periods, dates):
    cargo = func.upper(func.trim(Line.po_number))
    active = (
        Line.source_account_ref == SOURCE_REF,
        Line.fee_type == INBOUND_FEE,
        Line.parent_line_id.is_(None),
        Line.missing_since.is_(None),
    )
    needed = select(Line.store_id, cargo).where(
        *active,
        Line.fee_source == "settlement",
        tuple_(Line.store_id, Line.report_key).in_(list(periods)),
        ~func.jsonb_exists(Line.extra, SUPERSEDED_BY_KEY),
        cargo != "",
    )
    groups = defaultdict(list)
    for row in session.execute(
        select(
            Line.id,
            Line.store_id,
            cargo.label("cargo"),
            Line.fee_source,
            Line.report_key,
            Line.report_date,
            Line.period_start,
            Line.period_end,
            Line.transaction_date,
            Line.amount_usd,
            Line.bill_match,
            Line.override_usd,
            Line.edit_conflict,
            func.jsonb_exists(Line.extra, SUPERSEDED_BY_KEY).label("hidden"),
        ).where(
            *active,
            tuple_(Line.store_id, cargo).in_(needed),
            Line.fee_source.in_(("inbound", "settlement")),
        )
    ):
        groups[row.store_id, row.cargo].append(row)
    for (sid, _), group in groups.items():
        details = [r for r in group if r.fee_source == "inbound"]
        for d in details:
            if (
                d.report_key
                or d.report_date
                or d.bill_match != PENDING
                or not d.period_start
                or not d.period_end
                or d.hidden
                or d.override_usd is not None
                or d.edit_conflict
            ):
                continue
            if any(
                o.id != d.id
                and (
                    not o.period_start
                    or not o.period_end
                    or (o.period_start <= d.period_end and d.period_start <= o.period_end)
                )
                for o in details
            ):
                continue
            rows = [
                r
                for r in group
                if r.fee_source == "settlement"
                and d.period_start <= r.transaction_date <= d.period_end
            ]
            if any(
                not r.report_date
                or dates.get((sid, r.report_key)) != r.report_date
                or r.hidden
                or "待核" in r.bill_match
                or r.override_usd is not None
                or r.edit_conflict
                for r in rows
            ):
                continue
            if sum((r.amount_usd for r in rows), Decimal(0)) != d.amount_usd:
                continue
            parts = defaultdict(list)
            for r in rows:
                parts[sid, r.report_key].append(r.amount_usd)
            if len(parts) < 2 or len({dates[k] for k in parts}) != len(parts):
                continue
            proof = CrossEvidence(
                kind="inbound",
                total=d.amount_usd,
                shares=[
                    Share(
                        report_date=dates[k], amount=sum(parts[k], Decimal(0)), rows=len(parts[k])
                    )
                    for k in sorted(parts, key=dates.__getitem__)
                ],
            )
            for k in parts:
                if k in periods:
                    periods[k].cross_period.append(proof)


def annotate_cross_period(session: Session, items: list[Period]) -> None:
    """Enrich only the authorized, paginated results. Do not alter review inputs."""
    for p in items:
        p.cross_period = []
    selected = {
        (p.store_id, p.report_key): p
        for p in items
        if p.report_key
        and p.report_date
        and p.currency_code == "USD"
        and p.status in ("diff", "missing_report", "bill_only", "report_only")
        and not p.edited_rows
    }
    disposal = {
        k: p
        for k, p in selected.items()
        if any(c.fee_type == RC and c.status != "matched" for c in p.categories)
    }
    inbound = {k: p for k, p in selected.items() if "inbound" in p.missing_sources}
    if not (disposal or inbound):
        return
    dates = {
        (sid, key): day
        for sid, key, day in session.execute(
            select(PeriodRow.store_id, PeriodRow.report_key, PeriodRow.report_date).where(
                PeriodRow.source_account_ref == SOURCE_REF,
                PeriodRow.store_id.in_({k[0] for k in disposal.keys() | inbound.keys()}),
                PeriodRow.status != "voided",
                PeriodRow.currency_code == "USD",
                PeriodRow.report_date.is_not(None),
            )
        )
    }
    if disposal:
        _disposal(session, disposal, dates)
    if inbound:
        _inbound(session, inbound, dates)
