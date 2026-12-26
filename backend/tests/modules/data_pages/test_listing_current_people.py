from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.modules.data_pages.repository import ListingManagementRepository


def test_current_people_are_consistent_and_account_scoped():
    engine = create_engine("sqlite://")
    with engine.begin() as c:
        c.execute(text("""CREATE TABLE products (id TEXT, sku TEXT, deleted_at TEXT)"""))
        c.execute(
            text("""CREATE TABLE dwd_lingxing_sku_identity_index (
          id TEXT, source_account_ref TEXT, lingxing_sku_code TEXT,
          product_id TEXT, mapping_status TEXT, is_active BOOLEAN)""")
        )
        c.execute(
            text("""CREATE TABLE dwd_lingxing_sku_product_info_current (
          identity_id TEXT, source_account_ref TEXT, lingxing_sku_code TEXT,
          source_snapshot_id TEXT, owner_uid TEXT, owner_name TEXT,
          product_developer_uid TEXT, product_developer_name TEXT)""")
        )
        c.execute(
            text("""INSERT INTO products VALUES
          ('p1','LOCAL-1',NULL),('p2','UNCONFIRMED',NULL),('p3','DELETED','yes')""")
        )
        c.execute(
            text("""INSERT INTO dwd_lingxing_sku_identity_index VALUES
          ('i1','a','SKU-1','p1','confirmed',true),
          ('i2','b','SKU-1',NULL,'unmapped',true),
          ('i3','a','SKU-2',NULL,'unmapped',true),
          ('i4','a','SKU-3',NULL,'unmapped',true),
          ('i5','a',' sku-3 ',NULL,'unmapped',true),
          ('i6','a','INACTIVE',NULL,'unmapped',false),
          ('i7','a','SKU-5','p2','unmapped',true),
          ('i8','a','NO-SNAPSHOT',NULL,'unmapped',true),
          ('i9','a','SKU-9','p3','confirmed',true)""")
        )
        c.execute(
            text("""INSERT INTO dwd_lingxing_sku_product_info_current VALUES
          ('i1','a','CURRENT-1','s1','2','new-owner','3','developer'),
          ('i2','b','SKU-1','s2','7','other-owner','8','other-dev'),
          ('i3','a','SKU-2','s3',NULL,NULL,'3','developer'),
          ('i4','a','SKU-3','s4','1','owner-a','3','developer'),
          ('i5','a','SKU-3','s5','2','owner-b','4','different-developer'),
          ('i6','a','INACTIVE','s6','5','old','6','old-dev'),
          ('i7','a','SKU-5','s7',' ',' ',NULL,NULL),
          ('i8','b','NO-SNAPSHOT','s8','9','wrong-account','9','wrong-dev'),
          ('i9','a','SKU-9','s9','9','owner-nine','9','dev-nine')""")
        )
    with Session(engine) as session:
        lookup = ListingManagementRepository(session)._owner_lookup()
        rows = session.execute(select(lookup)).mappings().all()
        result = {(r["source_account_ref"], r["lingxing_sku_code"]): r for r in rows}
        assert len(result) == len(rows)
        for alias in ("sku-1", "current-1", "local-1"):
            assert result["a", alias]["owner_uid"] == "2"
            assert result["a", alias]["owner_name"] == "new-owner"
            assert result["a", alias]["product_developer_uid"] == "3"
        assert result["b", "sku-1"]["owner_name"] == "other-owner"
        assert result["a", "sku-2"]["owner_name"] is None
        assert result["a", "sku-2"]["product_developer_uid"] == "3"
        assert result["a", "sku-3"]["owner_uid"] is None
        assert result["a", "sku-3"]["owner_name"] is None
        assert result["a", "sku-3"]["product_developer_uid"] is None
        assert result["a", "sku-3"]["product_developer_name"] is None
        assert result["a", "sku-5"]["owner_name"] is None
        assert result["a", "no-snapshot"]["owner_name"] is None
        assert ("a", "inactive") not in result
        assert ("a", "unconfirmed") not in result
        assert ("a", "deleted") not in result
    engine.dispose()
