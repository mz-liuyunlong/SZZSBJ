from decimal import Decimal

from sqlalchemy import and_
from sqlalchemy.dialects import postgresql

from app.modules.data_pages.models import WalmartListingDimension
from app.modules.woocommerce_products.service import (
    _linked_listing_fields,
    _linked_listing_statement,
    links,
)


def test_linked_listing_projection_keeps_exact_identity_and_no_strike_flag():
    wm = WalmartListingDimension.__table__
    identity = and_(
        links.c.source_account_ref == wm.c.source_account_ref,
        links.c.source_store_id == wm.c.store_id,
        links.c.source_item_id == wm.c.item_id,
    )
    statement = _linked_listing_statement([], wm, identity)
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "LEFT OUTER JOIN mart_listing_management_current" in sql
    assert "LEFT OUTER JOIN mart_walmart_monitor_listing_current" in sql
    assert "source_raw_event_id" in sql
    assert "jsonb_extract_path_text" in sql
    assert "CASE WHEN" in sql
    assert "listing_msku" in sql
    assert "listing_sale_price" in sql
    assert "listing_strike_price" in sql
    assert "local_sku" not in sql
    assert "source_account_ref" in sql and "source_store_id" in sql and "source_item_id" in sql


def test_missing_price_is_not_zero_and_amount_is_decimal_string():
    result = _linked_listing_fields(
        {
            "listing_msku": "YC00001-1A",
            "listing_brand": "BRAND",
            "listing_sale_price": Decimal("0.0000"),
            "listing_sale_currency": "USD",
            "listing_strike_price": None,
            "listing_strike_currency": None,
        }
    )
    assert result == {
        "msku": "YC00001-1A",
        "brand": "BRAND",
        "salePrice": "0.0000",
        "saleCurrency": "USD",
        "strikePrice": None,
        "strikeCurrency": None,
    }
