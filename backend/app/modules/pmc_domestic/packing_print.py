"""打印打包单次数（Rocky 2026-11-05）：每次打开打印对话框记一笔，只追加。

Printing only adds a log row: the order, its version and its boxes are untouched (Rocky
2026-11-05: 打印只是记一笔). Like every packing write it still passes the database write guard
(``require_writable_database``), which only refuses a mis-pointed database, never production.
"""

from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.pmc_domestic.packing_models import PackingOrder, now
from app.modules.pmc_domestic.packing_service import missing, require_writable_database
from app.modules.pmc_domestic.packing_users import user_names
from app.modules.pmc_domestic.warehouse_models import PackingPrintLog
from app.modules.pmc_domestic.warehouse_schemas import PrintCountRead, PrintLogRead


def print_counts(session: Session, order_ids) -> dict[UUID, PrintCountRead]:
    ids = list(order_ids)
    if not ids:
        return {}
    latest = (
        select(
            PackingPrintLog.order_id,
            func.count().label("n"),
            func.max(PackingPrintLog.printed_at).label("last_at"),
        )
        .where(PackingPrintLog.order_id.in_(ids))
        .group_by(PackingPrintLog.order_id)
        .subquery()
    )
    rows = session.execute(
        select(latest.c.order_id, latest.c.n, latest.c.last_at, PackingPrintLog.printed_by)
        .join(
            PackingPrintLog,
            (PackingPrintLog.order_id == latest.c.order_id)
            & (PackingPrintLog.printed_at == latest.c.last_at),
        )
        .order_by(PackingPrintLog.id)
    ).all()
    names = user_names(session, (r.printed_by for r in rows))
    result = {}
    for order_id, count, last_at, by in rows:
        result[order_id] = PrintCountRead(
            order_id=order_id,
            print_count=count,
            last_printed_at=last_at,
            last_printed_by=names.get(by, by),
        )
    return result


def record_prints(
    session: Session, order_ids: list[UUID], actor: str, accounts: frozenset[str]
) -> PrintLogRead:
    require_writable_database(session)  # same write protection as every packing write
    unique = list(dict.fromkeys(order_ids))
    visible = set(
        session.scalars(
            select(PackingOrder.id).where(
                PackingOrder.id.in_(unique),
                PackingOrder.source_account_ref.in_(accounts),
                PackingOrder.status == "approved",
            )
        )
    )
    if visible != set(unique):
        missing()
    batch = uuid4()
    at = now()
    for ident in unique:
        session.add(
            PackingPrintLog(order_id=ident, batch_id=batch, printed_by=actor, printed_at=at)
        )
    session.commit()
    counts = print_counts(session, unique)
    return PrintLogRead(batch_id=batch, items=[counts[i] for i in unique])
