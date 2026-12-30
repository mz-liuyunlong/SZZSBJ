"""Keep legacy settlement keys while separating repeated charges on different days."""

from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import select

from app.modules.walmart_bills.models import WalmartBillLine
from app.modules.wfs_fees.models import WalmartWfsFeeLine
from app.modules.wfs_fees.parsing import INBOUND_FEE, ParsedLine, _key

DATED_FEES = frozenset({INBOUND_FEE, "Refund"})


def dated_keys(lines: list[ParsedLine], prior: Iterable[WalmartWfsFeeLine]) -> None:
    """Called under the store lock. Match old ordinal keys by content, never file order."""
    groups = defaultdict(list)
    history = defaultdict(list)
    for line in lines:
        if line.source_ref and line.fee_type in DATED_FEES:
            groups[line.source_ref, line.fee_type, line.transaction_date].append(line)
    for row in prior:
        history[row.source_ref, row.fee_type, row.transaction_date].append(row)
    for identity, incoming in groups.items():
        ref, kind, day = identity
        saved = sorted(history[identity], key=lambda row: row.line_key)
        used = {row.line_key for row in saved}
        pending = []
        for item in sorted(incoming, key=lambda x: (x.po_number, x.amount_usd)):
            match = next(
                (
                    row
                    for row in saved
                    if row.amount_usd == item.amount_usd
                    and (kind != INBOUND_FEE or row.po_number == item.po_number)
                ),
                None,
            )
            if match is None:
                pending.append(item)
            else:
                item.line_key = match.line_key
                saved.remove(match)
        if saved and pending:
            if (
                len(saved) != 1
                or len(pending) != 1
                or (kind == INBOUND_FEE and saved[0].po_number != pending[0].po_number)
            ):
                raise ValueError("同日同引用号有多条费用，无法唯一匹配更正记录")
            pending[0].line_key = saved[0].line_key
            continue
        ordinal = 0
        for item in pending:
            while True:
                ordinal += 1
                key = _key("settlement-date", ref, kind, day.isoformat(), str(ordinal))
                if key not in used:
                    item.line_key = key
                    break


DISPOSAL = "RC_InventoryDisposalFee"


def confirmed_repeats(session, account, store, lines, history) -> set[int]:
    """Skip an echo only if one active bill confirms the already stored posting."""
    by_ref = defaultdict(list)
    for row in history:
        if row.fee_type == DISPOSAL and row.missing_since is None:
            by_ref[row.source_ref].append(row)
    candidates = {}
    for index, line in enumerate(lines):
        if line.fee_type != DISPOSAL or not line.source_ref:
            continue
        previous = by_ref[line.source_ref]
        if len(previous) != 1:
            continue
        old = previous[0]
        order = line.extra.get("order_id")
        gtin = line.gtin.lstrip("0")
        if (
            order
            and gtin
            and order == old.extra.get("order_id")
            and gtin == old.gtin.lstrip("0")
            and line.amount_usd == old.amount_usd
            and line.transaction_date != old.transaction_date
        ):
            candidates[index] = (order, gtin, line.amount_usd, old.transaction_date)
    if not candidates:
        return set()
    b = WalmartBillLine
    evidence = defaultdict(list)
    for order, gtin, amount, posted in session.execute(
        select(b.customer_order_no, b.partner_gtin, b.amount, b.posted_date).where(
            b.source_account_ref == account,
            b.store_id == store,
            b.customer_order_no.in_({v[0] for v in candidates.values()}),
            b.transaction_description == "WFS Returned Item Disposal Fee",
            b.delete_flag == 0,
            b.missing_since.is_(None),
        )
    ):
        evidence[order, (gtin or "").lstrip("0"), amount].append(posted)
    # If the CSV contains both weeks, the ordinal of the original may have
    # changed. Keep the existing posting when there is exactly one bill and
    # both the stored and billed dates are represented. Never shift a fee.
    repeats = set()
    originals = defaultdict(list)
    for i, line in enumerate(lines):
        if line.fee_type != DISPOSAL or len(by_ref[line.source_ref]) != 1:
            continue
        old = by_ref[line.source_ref][0]
        if (
            line.transaction_date == old.transaction_date
            and line.extra.get("order_id") == old.extra.get("order_id")
            and line.gtin.lstrip("0") == old.gtin.lstrip("0")
            and line.amount_usd == old.amount_usd
        ):
            originals[line.source_ref].append(i)
    for i, (order, gtin, amount, day) in candidates.items():
        dates = evidence[order, gtin, amount]
        same = originals[lines[i].source_ref]
        if dates == [day] or (len(same) == 1 and dates == [lines[i].transaction_date]):
            repeats.add(i)
            repeats.update(same)
    return repeats
