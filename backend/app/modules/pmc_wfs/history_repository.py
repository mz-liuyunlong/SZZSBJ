"""Read current Lingxing shipments without importing creation tickets or raw payloads."""

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.modules.pmc_wfs.lingxing_models import LingxingWfsShipment as Cargo
from app.modules.pmc_wfs.lingxing_models import LingxingWfsShipmentItem as Item


def history_lines(
    session: Session, accounts: frozenset[str], stores: frozenset[str] | None, store_id: str | None
):
    stmt = (
        select(
            Cargo.id,
            Cargo.source_account_ref,
            Cargo.store_id,
            Cargo.shipment_id,
            Cargo.lx_created_at,
            Cargo.fc_code,
            Cargo.shipment_status,
            Cargo.lingxing_status_name,
            Item.id.label("line_id"),
            Item.local_sku,
            Item.msku,
            Item.gtin,
            Item.product_name,
            Item.declared_qty,
        )
        .outerjoin(
            Item,
            and_(
                Item.shipment_ref_id == Cargo.id,
                Item.source_account_ref == Cargo.source_account_ref,
                Item.store_id == Cargo.store_id,
                Item.shipment_id == Cargo.shipment_id,
                Item.store_mapping_status == "mapped",
                Item.missing_since.is_(None),
            ),
        )
        .where(
            Cargo.source_account_ref.in_(accounts),
            Cargo.store_mapping_status == "mapped",
            Cargo.store_id.is_not(None),
            Cargo.missing_since.is_(None),
        )
        .order_by(Cargo.last_seen_at.desc(), Cargo.id, Item.msku, Item.gtin, Item.id)
    )
    if stores is not None:
        stmt = stmt.where(Cargo.store_id.in_(stores))
    if store_id:
        stmt = stmt.where(Cargo.store_id == store_id)
    return session.execute(stmt).mappings()
