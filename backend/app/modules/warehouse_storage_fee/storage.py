"""Read official amounts and dimensions from already imported, non-superseded rows."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.wfs_fees.models import WalmartWfsFeeLine as Line
from app.modules.wfs_fees.models import not_superseded
from app.modules.wfs_fees.parsing import STORAGE_COLUMNS


def project(line: Line, store: str, *, specs_only: bool) -> dict[str, str]:
    raw = line.extra.get("storage_fields", {})
    start, end = line.period_start.isoformat(), line.period_end.isoformat()
    row = {
        "store": store,
        "period_start": start,
        "period_end": end,
        "month": f"{start} ~ {end}",
        "sku": raw.get("sku") or line.msku,
        "gtin": line.gtin,
        "item_id": raw.get("item_id") or line.item_id,
    }
    for key in ("length_in", "width_in", "height_in", "weight_lb"):
        row[key] = raw.get(key, "")
    # This is a separate server-side projection. Product access never exposes fees.
    if specs_only:
        return row
    for key in STORAGE_COLUMNS:
        row.setdefault(key, raw.get(key, ""))
    row["row_id"] = str(line.id)
    row["days_in_period"] = str(line.extra.get("days") or "")
    # Historical rows predate the retained metadata. The financial ledger uses
    # negative debits, while the original storage report shows positive cost.
    for key, value in (
        ("final_storage_fee", -line.amount_usd),
        ("original_amount", None if line.original_amount is None else -line.original_amount),
        ("discount_savings", line.discount_savings),
        ("standard_avg_units", line.quantity),
    ):
        if not row[key] and value is not None:
            row[key] = format(value, "f")
    return row


def read_storage(
    session: Session, scope: frozenset[str], store_id: str, store: str, *, specs_only: bool
) -> dict[str, Any]:
    from app.modules.wfs_fees.service import SOURCE_REF

    filters = (
        Line.source_account_ref == SOURCE_REF,
        Line.source_account_ref.in_(scope),
        Line.store_id == store_id,
        Line.fee_source == "storage",
        Line.parent_line_id.is_(None),
        not_superseded(Line.extra),
        Line.period_start.is_not(None),
        Line.period_end.is_not(None),
    )
    periods = (
        select(Line.period_end).where(*filters).distinct().order_by(Line.period_end.desc()).limit(3)
    )
    records = session.scalars(
        select(Line)
        .where(*filters, Line.period_end.in_(periods))
        .order_by(Line.period_end.desc(), Line.id)
    )
    rows = [project(line, store, specs_only=specs_only) for line in records]
    if specs_only:
        return {"rows": rows}
    keys = sorted({row["month"] for row in rows})
    return {
        "source": "finance_storage_periods",
        "stores": [store],
        "rows": rows,
        "rejected": [],
        "reports": [
            {"store": store, "month": k, "rows": sum(row["month"] == k for row in rows)}
            for k in keys
        ],
    }
