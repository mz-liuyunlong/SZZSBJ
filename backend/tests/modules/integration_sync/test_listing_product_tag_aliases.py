from sqlalchemy import create_engine, text

from app.modules.integration_sync.listing_product_tags_sync import (
    SKU_ALIAS_CTE,
)


def test_tag_aliases_use_unique_active_account_identity():
    engine = create_engine("sqlite://")

    with engine.begin() as connection:
        connection.execute(
            text("""
            CREATE TABLE products (
                id TEXT,
                sku TEXT,
                deleted_at TEXT
            )
        """)
        )

        connection.execute(
            text("""
            CREATE TABLE dwd_lingxing_sku_identity_index (
                id TEXT,
                source_account_ref TEXT,
                lingxing_sku_code TEXT,
                product_id TEXT,
                mapping_status TEXT,
                is_active BOOLEAN
            )
        """)
        )

        connection.execute(
            text("""
            CREATE TABLE dwd_lingxing_sku_product_info_current (
                identity_id TEXT,
                source_account_ref TEXT,
                lingxing_sku_code TEXT,
                source_snapshot_id TEXT
            )
        """)
        )

        connection.execute(
            text("""
            INSERT INTO products VALUES
                ('p1', 'LOCAL-A', NULL),
                ('p2', 'LOCAL-B', NULL),
                ('p3', 'UNCONFIRMED', NULL),
                ('p4', 'DELETED-SKU', 'deleted')
        """)
        )

        connection.execute(
            text("""
            INSERT INTO dwd_lingxing_sku_identity_index VALUES
                ('i1', 'a', 'LX-A', 'p1', 'confirmed', true),
                ('i2', 'a', 'SHARED', 'p2', 'confirmed', true),
                ('i3', 'a', 'SHARED', NULL, 'unmapped', true),
                ('i4', 'a', 'INACTIVE', NULL, 'unmapped', false),
                ('i5', 'a', 'NO-SNAPSHOT', NULL, 'unmapped', true),
                ('i6', 'b', 'LX-A', NULL, 'unmapped', true),
                ('i7', 'a', 'LX-C', 'p3', 'unmapped', true),
                ('i8', 'a', 'LX-D', 'p4', 'confirmed', true)
        """)
        )

        connection.execute(
            text("""
            INSERT INTO dwd_lingxing_sku_product_info_current VALUES
                ('i1', 'a', 'CURRENT-A', 'snapshot-a'),
                ('i2', 'a', ' shared ', 'snapshot-b'),
                ('i3', 'a', 'SHARED', 'snapshot-c'),
                ('i4', 'a', 'INACTIVE', 'snapshot-inactive'),
                ('i6', 'b', 'LX-A', 'snapshot-other-account'),
                ('i7', 'a', 'LX-C', 'snapshot-d'),
                ('i8', 'a', 'LX-D', 'snapshot-e')
        """)
        )

        def resolve(account):
            rows = (
                connection.execute(
                    text(
                        SKU_ALIAS_CTE
                        + " SELECT sku, candidates, snapshot_ref "
                        + "FROM sku_candidates"
                    ),
                    {"account": account},
                )
                .mappings()
                .all()
            )

            return {
                row["sku"]: (
                    row["candidates"],
                    row["snapshot_ref"],
                )
                for row in rows
            }

        account_a = resolve("a")
        account_b = resolve("b")

        assert account_a["local-a"] == (1, "snapshot-a")
        assert account_a["lx-a"] == (1, "snapshot-a")
        assert account_a["current-a"] == (1, "snapshot-a")

        assert account_a["shared"][0] == 2

        assert "inactive" not in account_a
        assert "unconfirmed" not in account_a
        assert "deleted-sku" not in account_a

        assert account_a["no-snapshot"] == (1, None)

        assert account_b["lx-a"] == (1, "snapshot-other-account")

        assert "local-a" not in account_b

    engine.dispose()
