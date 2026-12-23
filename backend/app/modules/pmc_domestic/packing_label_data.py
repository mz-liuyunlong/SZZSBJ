"""Resolve titles in one query for already scoped packing orders."""

from sqlalchemy import select, tuple_

from app.modules.data_pages.models import WalmartListingDimension as Listing
from app.modules.pmc_domestic.packing_schemas import Candidate
from app.modules.pmc_domestic.product_label import block_reason, printable_title


def label_data(session, orders):
    """The Listing supplies title only. Never substitute a different identity for the snapshot."""
    snapshots = {o.id: Candidate.model_validate(o.snapshot_json) for o in orders}
    keys = {
        o.id: (o.source_account_ref, snapshots[o.id].store_id, snapshots[o.id].item_id)
        for o in orders
    }
    # The three columns form the unique key of dim_walmart_listings.
    listings = {
        (r.source_account_ref, r.store_id, r.item_id): r
        for r in session.execute(
            select(
                Listing.source_account_ref,
                Listing.store_id,
                Listing.item_id,
                Listing.gtin,
                Listing.local_sku,
                Listing.msku,
                Listing.title,
            ).where(
                tuple_(Listing.source_account_ref, Listing.store_id, Listing.item_id).in_(
                    set(keys.values())
                )
            )
        )
    }
    result = {}
    for ident, snap in snapshots.items():
        listing = listings.get(keys[ident])
        reason = block_reason(snap.gtin, snap.msku)
        title = ""
        if not reason:
            if (
                not listing
                or listing.local_sku != snap.sku
                or listing.msku != snap.msku
                or not listing.gtin
                or not listing.gtin.isascii()
                or not listing.gtin.isdigit()
                or len(listing.gtin) not in (12, 13, 14)
                or listing.gtin.zfill(14) != snap.gtin.strip().zfill(14)
            ):
                reason = "PACKING_LABEL_LISTING_MISMATCH"
            else:
                title = printable_title(listing.title)
                if (
                    not title
                    or not snap.sku.strip()
                    or not snap.sku.isascii()
                    or not snap.sku.isprintable()
                ):
                    reason = "PACKING_LABEL_TEXT_INVALID"
        result[ident] = snap, title, reason
    return result
