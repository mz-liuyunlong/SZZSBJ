"""Read-only, account-scoped SKU alias and current personnel resolution."""

from sqlalchemy import String, text

# One canonical alias rule for provider tags and current people.
SKU_ALIAS_CTE = """
WITH identity_rows AS (
    SELECT
        i.source_account_ref,
        i.id AS identity_id,
        i.lingxing_sku_code AS identity_sku,
        c.lingxing_sku_code AS current_sku,
        CASE
            WHEN i.mapping_status = 'confirmed'
            THEN p.sku
        END AS product_sku,
        CAST(c.source_snapshot_id AS TEXT) AS snapshot_ref
    FROM dwd_lingxing_sku_identity_index i
    LEFT JOIN products p
      ON p.id = i.product_id
     AND p.deleted_at IS NULL
    LEFT JOIN dwd_lingxing_sku_product_info_current c
      ON c.identity_id = i.id
     AND c.source_account_ref = i.source_account_ref
    WHERE i.source_account_ref = :account
      AND i.is_active = true
),
sku_aliases AS (
    SELECT source_account_ref, identity_id, snapshot_ref,
           lower(trim(identity_sku)) AS sku
    FROM identity_rows
    UNION
    SELECT source_account_ref, identity_id, snapshot_ref,
           lower(trim(current_sku)) AS sku
    FROM identity_rows
    UNION
    SELECT source_account_ref, identity_id, snapshot_ref,
           lower(trim(product_sku)) AS sku
    FROM identity_rows
),
sku_candidates AS (
    SELECT source_account_ref, sku,
           COUNT(*) AS candidates,
           MIN(snapshot_ref) AS snapshot_ref,
           MIN(CAST(identity_id AS TEXT)) AS identity_ref
    FROM sku_aliases
    WHERE nullif(sku, '') IS NOT NULL
    GROUP BY source_account_ref, sku
)
"""

PEOPLE_SQL = (
    SKU_ALIAS_CTE.replace(
        "WHERE i.source_account_ref = :account\n      AND i.is_active = true",
        "WHERE i.is_active = true",
    )
    + """
SELECT a.source_account_ref, a.sku AS lingxing_sku_code,
       a.candidates, a.snapshot_ref,
       nullif(trim(c.owner_uid), '') AS owner_uid,
       nullif(trim(c.owner_name), '') AS owner_name,
       nullif(trim(c.product_developer_uid), '') AS product_developer_uid,
       nullif(trim(c.product_developer_name), '') AS product_developer_name
FROM sku_candidates a
LEFT JOIN dwd_lingxing_sku_product_info_current c
  ON a.candidates = 1
 AND a.source_account_ref = c.source_account_ref
 AND a.identity_ref = CAST(c.identity_id AS TEXT)
 AND a.snapshot_ref = CAST(c.source_snapshot_id AS TEXT)
"""
)


def current_people_lookup():
    return (
        text(PEOPLE_SQL)
        .columns(
            source_account_ref=String(),
            lingxing_sku_code=String(),
            owner_uid=String(),
            owner_name=String(),
            product_developer_uid=String(),
            product_developer_name=String(),
        )
        .subquery()
    )
