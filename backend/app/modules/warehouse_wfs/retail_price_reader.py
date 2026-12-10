"""Read the original Walmart sale amount from the V2 settlement sales lineage."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session


def _positive_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return result if result.is_finite() and result > 0 else None


def retail_unit_price_from_sale(
    row: object,
    *,
    store_id: str,
    msku: str,
    order_no: str,
    units: Decimal,
    config_list: object = None,
) -> Decimal | None:
    """Use the original Product Price amount, not profit, tax or today's price.

    Walmart salesAmount is the Product Price total (Lingxing V2 profit guide).
    Prefer the detailed commonProductAmount where present. A disagreement or
    missing identity/quantity is unresolved, not a zero-price or high-price sale.
    """
    if not isinstance(row, dict) or not units.is_finite():
        return None
    if (
        str(row.get("platformCode")) != "10008"
        or str(row.get("storeId")) != store_id
        or row.get("currency") != "USD"
        or row.get("transactionType") != "销售"
        or row.get("fulfilmentType") != "平台发货"
        or str(row.get("platformOrderNo")) != order_no
        or row.get("msku") != msku
        or not row.get("uniqueId")
        or units <= 0
        or units != units.to_integral_value()
    ):
        return None
    items = row.get("profitItems")
    if not isinstance(items, dict) or _positive_decimal(items.get("commonSalesVolume")) != units:
        return None
    fields = {"commonProductAmount", "salesAmount"}
    # V2 returns a dynamic profit-item configuration. Use additional fields
    # explicitly mapped to Walmart Product Price rather than guessing names.
    if isinstance(config_list, list):
        for config in config_list:
            if not isinstance(config, dict) or config.get("itemField") != "salesAmount":
                continue
            children = config.get("fields")
            if not isinstance(children, list):
                continue
            for field in children:
                if not isinstance(field, dict) or field.get("displayName") != "商品金额":
                    continue
                platforms = field.get("platformCodes")
                name = field.get("fieldName")
                if (
                    isinstance(platforms, list)
                    and "10008" in {str(platform) for platform in platforms}
                    and isinstance(name, str)
                    and name
                ):
                    fields.add(name)
    amounts = []
    for field in sorted(fields):
        if field not in items or items[field] in (None, ""):
            continue
        amount = _positive_decimal(items[field])
        if amount is None:
            return None
        amounts.append(amount)
    if not amounts or len(set(amounts)) != 1:
        return None
    # Do not round before comparing the strict USD 10 boundary.
    return amounts[0] / units


def read_v2_retail_unit_prices(
    session: Session,
    *,
    collection_id: UUID,
    run_id: UUID,
    source_account_ref: str,
    store_id: str,
) -> dict[UUID, Decimal]:
    """One scoped query; only exact sales lineage from the same run is accepted."""
    rows = session.execute(
        text(
            """
            select f.id, f.msku, f.platform_order_no, f.sales_num,
                   b.payload_json #> array[
                       'data', 'dataList',
                       split_part(split_part(l.source_path, '[', 2), ']', 1)
                   ] as sale_row,
                   b.payload_json #> '{data,configList}' as config_list
            from fact_walmart_wfs_fee_actual f
            join gov_data_lineage l on l.target_record_id = f.id::text
             and l.target_table = 'fact_walmart_wfs_fee_actual'
             and l.target_field = 'sales_num'
             and l.transform_key = 'wfs_profit_order_v2'
             and l.transform_version = 'v2'
             and l.run_id = :run_id
            join ods_api_raw_request_refs rr on rr.id = l.raw_request_ref_id
             and rr.run_id = l.run_id and rr.is_success
             and rr.raw_blob_id = l.raw_blob_id
            join ods_api_raw_blobs b on b.id = rr.raw_blob_id
            where f.collection_id = :collection_id
              and f.source_account_ref = :source_account_ref
              and f.store_id = :store_id
              and f.currency_code = 'USD'
              and f.source_type = 'lingxing_profit_order_v2'
              and b.storage_mode = 'database'
              and l.source_path ~ '^data[.]dataList[[][0-9]+[]][.]profitItems[.]commonSalesVolume
            """
        ),
        {
            "collection_id": collection_id,
            "run_id": run_id,
            "source_account_ref": source_account_ref,
            "store_id": store_id,
        },
    ).mappings()
    results: dict[UUID, Decimal] = {}
    seen: set[UUID] = set()
    for record in rows:
        fact_id = record["id"]
        if fact_id in seen:
            results.pop(fact_id, None)
            continue
        seen.add(fact_id)
        price = retail_unit_price_from_sale(
            record["sale_row"],
            store_id=store_id,
            msku=record["msku"],
            order_no=record["platform_order_no"],
            units=record["sales_num"],
            config_list=record["config_list"],
        )
        if price is not None:
            results[fact_id] = price
    return results

            """
        ),
        {
            "collection_id": collection_id,
            "run_id": run_id,
            "source_account_ref": source_account_ref,
            "store_id": store_id,
        },
    ).mappings()
    results: dict[UUID, Decimal] = {}
    seen: set[UUID] = set()
    for record in rows:
        fact_id = record["id"]
        if fact_id in seen:
            results.pop(fact_id, None)
            continue
        seen.add(fact_id)
        price = retail_unit_price_from_sale(
            record["sale_row"],
            store_id=store_id,
            msku=record["msku"],
            order_no=record["platform_order_no"],
            units=record["sales_num"],
        )
        if price is not None:
            results[fact_id] = price
    return results
