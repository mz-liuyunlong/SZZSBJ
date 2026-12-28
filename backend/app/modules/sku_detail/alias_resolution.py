"""WFS account-scoped alias resolution."""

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
