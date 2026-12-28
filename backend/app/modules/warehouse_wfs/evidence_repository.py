"""Existing WFS evidence only. Never write facts or call external providers."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.warehouse_wfs.evidence_schemas import (
    EvidencePage,
    EvidenceQuery,
    FeeEvidenceQuery,
)
from app.modules.warehouse_wfs.history_fee_basis import DISPLAY_UNIT_SQL

# A blank order identity must never collapse unrelated records into one group.
# The latest snapshot is for display only, not an accepted financial amount.
_GROUPS = """
WITH base AS MATERIALIZED (
    SELECT f.*, trim(f.msku) AS msku_key,
           coalesce('order:' || nullif(trim(f.platform_order_no), ''),
                    'missing:' || f.id::text) AS order_key,
           l.local_sku, l.store_name
    FROM fact_walmart_wfs_fee_actual f
    LEFT JOIN dim_walmart_listings l ON l.source_account_ref=f.source_account_ref
         AND l.store_id=f.store_id AND l.item_id=f.item_id
    WHERE f.source_account_ref = ANY(:accounts)
      AND f.source_type = 'lingxing_profit_order_v2'
      AND (CAST(:store_id AS text) IS NULL OR f.store_id=:store_id)
), groups AS (
    SELECT source_account_ref, store_id, order_key, msku_key,
           (array_agg(id ORDER BY source_observed_at DESC NULLS LAST,
                      created_at DESC, id DESC))[1] AS latest_id,
           count(*) AS snapshot_count,
           count(DISTINCT (item_id, sales_num, actual_fee_amount, settlement_date,
                           currency_code)) AS version_count
    FROM base
    GROUP BY source_account_ref, store_id, order_key, msku_key
    HAVING bool_or(
        (CAST(:keyword AS text) IS NULL OR platform_order_no=:keyword
         OR msku_key=:keyword OR item_id=:keyword OR local_sku=:keyword)
        AND (CAST(:settlement_start AS date) IS NULL OR settlement_date>=:settlement_start)
        AND (CAST(:settlement_end AS date) IS NULL OR settlement_date<=:settlement_end)
    )
), selected AS (
    SELECT b.*, g.snapshot_count, g.version_count
    FROM groups g JOIN base b ON b.id=g.latest_id
)
"""

# Match current order lines at the same account/store/item/MSKU/order identity.
# Multiple lines can belong to one order; different source orders or dates are ambiguous.
_ORDER_MATCH = """
LEFT JOIN LATERAL (
    SELECT CASE WHEN count(DISTINCT o.business_date_la)=1
                     AND count(o.business_date_la)=count(*)
                     AND count(o.item_id)=count(*) AND bool_and(o.item_id=p.item_id)
                     AND min(o.quantity)>0 AND count(o.quantity)=count(*)
                     AND count(DISTINCT o.source_order_id)=1
                     AND count(nullif(trim(o.source_order_id), ''))=count(*)
                THEN min(o.business_date_la) END AS sale_date,
           CASE WHEN count(o.quantity)=count(*) THEN sum(o.quantity) END AS order_quantity,
           count(*) AS line_count
    FROM fact_walmart_order_items o
    WHERE o.source_account_ref=p.source_account_ref AND o.store_id=p.store_id
      AND trim(o.msku)=p.msku_key
      AND o.platform_order_no=p.platform_order_no AND o.is_identity_current=true
) ord ON true
"""

_FEE_FIELDS = """
p.id, p.source_account_ref, p.store_id, p.item_id, p.msku, p.platform_order_no,
p.sales_num, p.actual_fee_amount, p.currency_code, p.settlement_date, p.business_date_la,
p.source_observed_at, p.collection_id, c.collection_status, c.wfs_scope_status,
p.source_raw_request_ref_id
"""

_RAW_FROM = """
FROM ods_api_raw_request_refs r
JOIN gov_integration_sync_runs s ON s.id=r.run_id
JOIN ods_api_raw_blobs b ON b.id=r.raw_blob_id
WHERE s.source_account_ref=ANY(:accounts) AND s.interface_key='wfsProfitOrder'
  AND s.provider='lingxing'
"""
_RAW_FIELDS = """
r.id, r.run_id, s.source_account_ref, r.request_safe_params->>'store_id' AS store_id,
r.request_safe_params->>'start_date' AS start_date,
r.request_safe_params->>'end_date' AS end_date,
r.request_safe_params->>'page_no' AS page_no,
r.received_at, r.is_success, r.response_count, r.http_status, r.provider_code,
b.storage_mode, (b.payload_json IS NOT NULL) AS payload_available
"""
_RAW_ROW_ARRAY = """
CASE WHEN jsonb_typeof(b.payload_json #> '{data,dataList}')='array'
     THEN b.payload_json #> '{data,dataList}'
     WHEN jsonb_typeof(b.payload_json #> '{data,list}')='array'
     THEN b.payload_json #> '{data,list}' ELSE '[]'::jsonb END
"""


def _params(query: EvidencePage, accounts: frozenset[str]) -> dict[str, Any]:
    values = query.model_dump()
    values.update(
        accounts=sorted(accounts), limit=query.page_size, offset=(query.page - 1) * query.page_size
    )
    for key in ("keyword", "store_id"):
        if key in values and values[key] is not None:
            values[key] = values[key].strip() or None
    return values


class WfsEvidenceRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _page(
        self, sql: str, count_sql: str, params: Mapping[str, Any]
    ) -> tuple[list[dict[str, Any]], int]:
        # Per-request guard; this changes no persisted state and makes expensive
        # searches fail closed rather than monopolize a production connection.
        self.session.execute(text("SET LOCAL statement_timeout = '20s'"))
        rows = [dict(row) for row in self.session.execute(text(sql), params).mappings()]
        if rows:
            total = int(rows[0]["total_count"])
            for row in rows:
                row.pop("total_count", None)
        elif params["offset"]:
            total = int(self.session.execute(text(count_sql), params).scalar_one())
        else:
            total = 0
        return rows, total

    def fees(
        self, query: FeeEvidenceQuery, accounts: frozenset[str]
    ) -> tuple[list[dict[str, Any]], int]:
        params = _params(query, accounts)
        cte = _GROUPS
        if query.sale_start or query.sale_end:
            # Expensive order matching is restricted by store or exact keyword.
            cte += f""", qualified AS (
                SELECT p.* FROM selected p {_ORDER_MATCH}
                WHERE ord.sale_date IS NOT NULL
                  AND (CAST(:sale_start AS date) IS NULL OR ord.sale_date>=:sale_start)
                  AND (CAST(:sale_end AS date) IS NULL OR ord.sale_date<=:sale_end)
            )"""
            source = "qualified"
        else:
            source = "selected"
        cte += f""", page_rows AS (
            SELECT *, count(*) OVER () AS total_count FROM {source}
            ORDER BY settlement_date DESC NULLS LAST, id DESC LIMIT :limit OFFSET :offset
        )"""
        sql = (
            cte
            + f"""
        SELECT {_FEE_FIELDS}, p.local_sku, p.store_name, p.snapshot_count, p.version_count,
               ord.sale_date, ord.order_quantity AS matched_order_quantity,
               exp.expected_unit AS stored_expected_unit,
               CASE WHEN ord.sale_date IS NOT NULL AND p.sales_num>0
                         AND ord.order_quantity=p.sales_num
                    THEN exp.expected_unit*p.sales_num END AS stored_expected_total,
               CASE WHEN ord.sale_date IS NOT NULL AND p.sales_num>0
                         AND ord.order_quantity=p.sales_num AND p.version_count=1
                         AND p.currency_code='USD' AND p.settlement_date>=ord.sale_date
                         AND c.collection_status='verified' AND c.wfs_scope_status='verified_wfs'
                         AND p.actual_fee_amount>0
                    THEN p.actual_fee_amount-exp.expected_unit*p.sales_num
                    END AS candidate_fee_difference,
               p.actual_fee_amount / nullif(p.sales_num,0) AS actual_unit,
               CASE WHEN p.version_count>1 THEN 'snapshot_conflict'
                    WHEN ord.line_count=0 THEN 'order_unmatched'
                    WHEN ord.sale_date IS NULL THEN 'order_ambiguous'
                    WHEN p.sales_num IS NULL OR p.sales_num<=0
                         OR ord.order_quantity IS DISTINCT FROM p.sales_num
                         THEN 'quantity_mismatch'
                    WHEN p.currency_code IS DISTINCT FROM 'USD'
                      OR c.collection_status IS DISTINCT FROM 'verified'
                      OR c.wfs_scope_status IS DISTINCT FROM 'verified_wfs'
                      OR p.settlement_date IS NULL OR p.settlement_date<ord.sale_date
                      OR p.actual_fee_amount<=0 THEN 'unverified_fee'
                    WHEN exp.expected_unit IS NULL THEN 'uncertain_standard'
                    ELSE 'matched_candidate' END AS match_status,
               p.total_count
        FROM page_rows p
        LEFT JOIN gov_wfs_settlement_collections c ON c.id=p.collection_id
             AND c.source_account_ref=p.source_account_ref AND c.store_id=p.store_id
        {_ORDER_MATCH}
        LEFT JOIN LATERAL (
            SELECT CASE WHEN count(*)=1 THEN min(
                {DISPLAY_UNIT_SQL}) END
                   AS expected_unit
            FROM mart_daily_sales_item_day d
            WHERE d.source_account_ref=p.source_account_ref AND d.store_id=p.store_id
              AND d.item_id=p.item_id AND trim(d.msku)=p.msku_key
              AND d.business_date_la=ord.sale_date
        ) exp ON true
        ORDER BY p.settlement_date DESC NULLS LAST, p.id DESC
        """
        )
        return self._page(sql, cte + f" SELECT count(*) FROM {source}", params)

    def snapshots(
        self, fact_id: UUID, query: EvidencePage, accounts: frozenset[str]
    ) -> tuple[list[dict[str, Any]], int] | None:
        params = _params(query, accounts)
        params["fact_id"] = fact_id
        identity_sql = """
            SELECT 1 FROM fact_walmart_wfs_fee_actual
            WHERE id=:fact_id AND source_account_ref=ANY(:accounts)
              AND source_type='lingxing_profit_order_v2'
        """
        if self.session.execute(text(identity_sql), params).scalar_one_or_none() is None:
            return None
        source = """
        FROM fact_walmart_wfs_fee_actual p
        JOIN fact_walmart_wfs_fee_actual anchor ON anchor.id=:fact_id
             AND anchor.source_account_ref=p.source_account_ref
             AND anchor.store_id=p.store_id AND trim(anchor.msku)=trim(p.msku)
             AND (p.id=anchor.id OR (
                 nullif(trim(anchor.platform_order_no),'') IS NOT NULL
                 AND trim(p.platform_order_no)=trim(anchor.platform_order_no)))
        LEFT JOIN gov_wfs_settlement_collections c ON c.id=p.collection_id
             AND c.source_account_ref=p.source_account_ref AND c.store_id=p.store_id
        WHERE p.source_account_ref=ANY(:accounts) AND p.source_type='lingxing_profit_order_v2'
        """
        sql = (
            f"SELECT {_FEE_FIELDS}, count(*) OVER () AS total_count "
            + source
            + " ORDER BY p.source_observed_at DESC NULLS LAST, p.created_at DESC, p.id DESC"
            + " LIMIT :limit OFFSET :offset"
        )
        return self._page(sql, "SELECT count(*) " + source, params)

    def raw_pages(
        self, query: EvidenceQuery, accounts: frozenset[str]
    ) -> tuple[list[dict[str, Any]], int]:
        params = _params(query, accounts)
        source = (
            _RAW_FROM
            + """
        AND (CAST(:store_id AS text) IS NULL OR r.request_safe_params->>'store_id'=:store_id)
        """
        )
        if query.keyword or query.settlement_start or query.settlement_end:
            # Search the actual transaction array, not merely the requested date window.
            # Retain all requests by default (including failures and repeated payloads).
            source += f"""
            AND EXISTS (
                SELECT 1 FROM jsonb_array_elements({_RAW_ROW_ARRAY}) AS t(row_json)
                WHERE (CAST(:keyword AS text) IS NULL
                   OR t.row_json->>'platformOrderNo'=:keyword
                   OR t.row_json->>'msku'=:keyword OR t.row_json->>'uniqueId'=:keyword
                   OR t.row_json->>'sku'=:keyword OR EXISTS (
                       SELECT 1 FROM dim_walmart_listings l
                       WHERE l.source_account_ref=s.source_account_ref
                         AND l.store_id=r.request_safe_params->>'store_id'
                         AND l.msku=t.row_json->>'msku' AND l.local_sku=:keyword
                   ))
                AND (CAST(:settlement_start AS date) IS NULL OR
                     left(t.row_json->>'settlementTime',10)>=CAST(:settlement_start AS text))
                AND (CAST(:settlement_end AS date) IS NULL OR
                     left(t.row_json->>'settlementTime',10)<=CAST(:settlement_end AS text))
            )
            """
        sql = (
            f"SELECT {_RAW_FIELDS}, count(*) OVER () AS total_count "
            + source
            + " ORDER BY r.received_at DESC, r.id DESC LIMIT :limit OFFSET :offset"
        )
        return self._page(sql, "SELECT count(*) " + source, params)

    def raw_detail(self, ref_id: UUID, accounts: frozenset[str]) -> dict[str, Any] | None:
        sql = (
            f"SELECT {_RAW_FIELDS}, b.payload_json AS payload, "
            "b.payload_json::text AS payload_text " + _RAW_FROM + " AND r.id=:id"
        )
        row = self.session.execute(text(sql), {"accounts": sorted(accounts), "id": ref_id})
        value = row.mappings().one_or_none()
        return dict(value) if value is not None else None

    def raw_transactions(
        self, query: EvidenceQuery, accounts: frozenset[str]
    ) -> tuple[list[dict[str, Any]], int]:
        """One row per saved request/array ordinal; preserve every returned transaction."""
        params = _params(query, accounts)
        self.session.execute(text("SET LOCAL statement_timeout = '20s'"))
        # Scope by request provenance, not by identifiers supplied by the provider.
        # Page only narrow request/ordinal keys before returning the complete JSON.
        source = self._raw_transaction_source()
        if not (query.keyword or query.settlement_start or query.settlement_end):
            # Count saved arrays, expand only the page's ordinals. Keep the count
            # and keys in one statement even when the requested page is empty.
            sql = f"""
            WITH sizes AS MATERIALIZED (
                SELECT r.id, r.received_at, jsonb_array_length({_RAW_ROW_ARRAY}) AS n
                {_RAW_FROM}
              AND (CAST(:store_id AS text) IS NULL OR r.request_safe_params->>'store_id'=:store_id)
            ), bounds AS (
                SELECT *,sum(n) OVER (ORDER BY received_at DESC,id DESC) AS last_no FROM sizes
            ), page_keys AS (
                SELECT id AS request_id, received_at, seq.ordinal FROM bounds
                CROSS JOIN LATERAL generate_series(
                  greatest(1, :offset+1-last_no+n),
                  least(n, :offset+:limit-last_no+n)
                ) AS seq(ordinal)
                WHERE last_no>:offset AND last_no-n<:offset+:limit
            ), totals AS (SELECT coalesce(sum(n),0) AS total FROM sizes)
            """
        else:
            sql = f"""
            WITH hits AS MATERIALIZED (
                SELECT r.id AS request_id, t.ordinal, r.received_at
                {source}
            ), page_keys AS (
                SELECT * FROM hits r
                ORDER BY r.received_at DESC, r.request_id DESC, r.ordinal
                LIMIT :limit OFFSET :offset
            ), totals AS (SELECT count(*) AS total FROM hits)
            """
        sql += f"""
        SELECT totals.total, page.* FROM totals LEFT JOIN LATERAL (
        SELECT r.id AS request_id, r.run_id, s.source_account_ref,
               r.request_safe_params->>'store_id' AS request_store_id,
               r.request_safe_params->>'page_no' AS request_page_no,
               r.received_at, r.is_success, p.ordinal,
               ({_RAW_ROW_ARRAY} -> CAST(p.ordinal-1 AS integer))::text AS raw_json
        FROM page_keys p
        JOIN ods_api_raw_request_refs r ON r.id=p.request_id
        JOIN gov_integration_sync_runs s ON s.id=r.run_id
        JOIN ods_api_raw_blobs b ON b.id=r.raw_blob_id
        ) page ON true
        ORDER BY page.received_at DESC, page.request_id DESC, page.ordinal
        """
        result = [dict(row) for row in self.session.execute(text(sql), params).mappings()]
        total = int(result[0]["total"]) if result else 0
        for row in result:
            row.pop("total")
        return [r for r in result if r["request_id"] is not None], total

    @staticmethod
    def _raw_transaction_source() -> str:
        source = (
            _RAW_FROM.replace(
                "WHERE s.source_account_ref",
                f"""CROSS JOIN LATERAL
            jsonb_array_elements({_RAW_ROW_ARRAY}) WITH ORDINALITY AS t(row_json, ordinal)
            WHERE s.source_account_ref""",
                1,
            )
            + """
        AND (CAST(:store_id AS text) IS NULL OR r.request_safe_params->>'store_id'=:store_id)
        AND (CAST(:keyword AS text) IS NULL OR
             t.row_json->>'platformOrderNo'=:keyword OR t.row_json->>'msku'=:keyword
             OR t.row_json->>'uniqueId'=:keyword OR t.row_json->>'sku'=:keyword
             OR nullif(trim(t.row_json->>'localSku'), '')=:keyword
             OR EXISTS (SELECT 1 FROM dim_walmart_listings l
                  WHERE l.source_account_ref=s.source_account_ref
                    AND l.store_id=r.request_safe_params->>'store_id'
                    AND l.msku=t.row_json->>'msku' AND l.local_sku=:keyword))
        AND (CAST(:settlement_start AS date) IS NULL OR
             left(coalesce(t.row_json->>'settlementTime',t.row_json->>'settlementDate'),10)
                >=CAST(:settlement_start AS text))
        AND (CAST(:settlement_end AS date) IS NULL OR
             left(coalesce(t.row_json->>'settlementTime',t.row_json->>'settlementDate'),10)
                <=CAST(:settlement_end AS text))
        """
        )
        return source
