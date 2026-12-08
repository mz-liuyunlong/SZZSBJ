"""国内仓 ↔ WFS 的箱子占用边界（本地版 repository.assert_not_occupied，2026-12-08 搬到 main）。

箱子建进 WFS 货件（``ops_wfs_box_holds`` 有行）以后，国内仓不能再改这张打包单的装箱、改装箱、
报关、打包完成、未装处置，否则 Walmart 上的货件和系统里的箱子就对不上了。

国内仓的这些写入在同一把锁（``domestic_packing_lock_key``）下调用 ``assert_not_held``；
WFS 建货件（C2b）占箱子时也拿同一把锁，两边不会交错。
"""

from sqlalchemy import select, text

# The only domestic warehouse whose packing orders feed WFS (same literal as
# pmc_domestic.packing_schemas / WarehouseService.command).
DOMESTIC_PACKING_WAREHOUSE_ID = "16168"


def domestic_packing_lock_key(source_account_ref: str) -> str:
    """Advisory-lock key shared with the domestic packing module.

    ``WarehouseService.command`` takes ``pg_advisory_xact_lock`` on exactly
    ``f"{source_account_ref}\\0{warehouse_id}"``. WFS creation takes the same lock so a
    creation never interleaves with a domestic change to the same account's boxes. Do not
    change the format without changing the domestic side in the same commit.

    Pass the returned string to ``PackingService.lock`` (``base.lock(...)``), which turns it
    into the ``pg_advisory_xact_lock`` integer; never hash it yourself.
    """
    return f"{source_account_ref}\0{DOMESTIC_PACKING_WAREHOUSE_ID}"


def assert_not_held(session, order_id) -> None:
    """409 ``WFS_BOXES_OCCUPIED`` when any box of this packing order is on a WFS shipment."""
    from app.modules.pmc_domestic.packing_service import conflict
    from app.modules.pmc_wfs.creation_models import WfsBoxHold

    # A database without the WFS tables (before 0114) cannot hold anything.
    if not session.scalar(text("SELECT to_regclass('ops_wfs_box_holds') IS NOT NULL")):
        return
    if session.scalar(select(WfsBoxHold.id).where(WfsBoxHold.order_id == order_id).limit(1)):
        conflict("WFS_BOXES_OCCUPIED")
