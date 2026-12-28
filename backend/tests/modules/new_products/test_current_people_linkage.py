"""Offline contracts: no application database, no provider access."""

from sqlalchemy import column, select, table
from sqlalchemy.dialects import postgresql

from app.modules.new_products import sku_progress_query as q
from app.modules.new_products.current_people import current_owner_filter, sku_people_key


def test_people_key_preserves_account_and_normalizes_alias():
    assert sku_people_key("account-a", " SKU-A ") == ("account-a", "sku-a")
    assert sku_people_key("account-b", "SKU-A") != sku_people_key("account-a", "SKU-A")


def test_owner_filter_uses_current_scoped_alias_not_old_listing_owner():
    mart = table("listing_test", column("source_account_ref"), column("local_sku"))
    sql = str(
        select(mart)
        .where(current_owner_filter(mart, ["A", "未分配"]))
        .compile(dialect=postgresql.dialect())
    )
    assert "listing_test.source_account_ref" in sql
    assert "lower(trim(listing_test.local_sku))" in sql
    assert "owner_uid" in sql and "owner_name" in sql
    assert "NOT (EXISTS" in sql
    assert "listing_test.owner_ref" not in sql


def test_progress_uses_live_developer_in_all_read_queries():
    for statement in (q.list_statement("date", "desc"), q.summary_statement(), q.facet_statement()):
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "NULLIF(btrim(o.product_developer_name),'') AS developer_name" in sql
        assert "NULLIF(btrim(o.product_developer_uid),'') AS developer_uid" in sql
        assert "o.identity_id=oi.id" in sql
        assert "o.source_account_ref=oi.source_account_ref" in sql


def test_owner_filter_correlates_real_listing_model():
    from app.modules.data_pages.models import ListingManagementCurrentMart

    mart = ListingManagementCurrentMart
    name = mart.__tablename__
    stmt = select(mart).where(current_owner_filter(mart, ["A", "未分配"]))
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert f"{name}.source_account_ref" in sql
    assert f"lower(trim({name}.local_sku))" in sql
    assert "NOT (EXISTS" in sql
    # The outer MART must not be reintroduced into the correlated subquery.
    assert sql.count(f"FROM {name}") == 1
    assert f", {name}" not in sql.split("WHERE", 1)[-1]
