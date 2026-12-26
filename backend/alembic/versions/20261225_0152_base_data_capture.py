# ruff: noqa: E501
"""Install disabled, transactional operating-data change capture triggers.

Activation is deliberately a separate reviewed step after worker and PostgreSQL
acceptance. Actual WFS settlement evidence is excluded.
"""

from collections.abc import Sequence

from sqlalchemy import DDL

from alembic import op

revision: str = "20261225_0152_base_data_capture"
down_revision: str | Sequence[str] | None = "20261225_0151_wfs_order_unit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TRIGGER = "trg_base_data_capture"
SOURCES = (
    "dwd_lingxing_sku_product_info_current",
    "dwd_lingxing_sku_identity_index",
    "products",
    "dim_walmart_listings",
    "fact_lingxing_fx_rate",
    "ref_product_pricing_rule_versions",
    "ref_store_commission_rule_versions",
)

# Use the same structured scope contract as ImpactScope. No financial amounts,
# names, raw payloads, secrets or dynamically supplied SQL enter the queue.
SCOPE_SQL = """
CREATE FUNCTION public.base_linkage_scope(
    aliases text[], identities text[], stores text[], items text[],
    first_day date, end_day date, entire_account boolean
) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, public AS $$
    SELECT jsonb_build_object(
        'account_wide', entire_account OR NOT EXISTS (
            SELECT 1 FROM unnest(aliases || identities || stores || items) AS v
            WHERE v IS NOT NULL AND btrim(v) <> '' AND length(btrim(v)) <= 255
        ) OR EXISTS (
            SELECT 1 FROM unnest(aliases || identities || stores || items) AS v
            WHERE length(btrim(v)) > 255 OR v ~ '[[:cntrl:]]'
        ),
        'sku_aliases', (SELECT coalesce(jsonb_agg(v ORDER BY v), '[]'::jsonb)
            FROM (SELECT DISTINCT btrim(x) v FROM unnest(aliases) x
                  WHERE nullif(btrim(x),'') IS NOT NULL AND length(btrim(x)) <= 255
                    AND x !~ '[[:cntrl:]]') a),
        'identity_ids', (SELECT coalesce(jsonb_agg(v ORDER BY v), '[]'::jsonb)
            FROM (SELECT DISTINCT btrim(x) v FROM unnest(identities) x
                  WHERE nullif(btrim(x),'') IS NOT NULL AND length(btrim(x)) <= 255
                    AND x !~ '[[:cntrl:]]') a),
        'store_ids', (SELECT coalesce(jsonb_agg(v ORDER BY v), '[]'::jsonb)
            FROM (SELECT DISTINCT btrim(x) v FROM unnest(stores) x
                  WHERE nullif(btrim(x),'') IS NOT NULL AND length(btrim(x)) <= 255
                    AND x !~ '[[:cntrl:]]') a),
        'item_ids', (SELECT coalesce(jsonb_agg(v ORDER BY v), '[]'::jsonb)
            FROM (SELECT DISTINCT btrim(x) v FROM unnest(items) x
                  WHERE nullif(btrim(x),'') IS NOT NULL AND length(btrim(x)) <= 255
                    AND x !~ '[[:cntrl:]]') a),
        'date_from', first_day, 'date_to_exclusive', end_day
    )
$$
"""

EMIT_SQL = """
CREATE FUNCTION public.base_linkage_emit(
    account_ref text, kind text, before_scope jsonb, after_scope jsonb
) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
    event_id uuid := gen_random_uuid();
    at_time timestamptz := clock_timestamp();
BEGIN
    IF before_scope IS NULL AND after_scope IS NULL THEN RETURN; END IF;
    IF account_ref IS NULL OR btrim(account_ref) = '' OR length(account_ref) > 128
       OR account_ref <> btrim(account_ref) OR account_ref ~ '[[:cntrl:]]' THEN
        RAISE EXCEPTION 'BASE_LINKAGE_ACCOUNT_INVALID';
    END IF;
    INSERT INTO public.gov_base_data_change_intents (
        id, source_account_ref, source_kind, source_event_key, payload_hash,
        old_scope, new_scope, status, generation, attempts,
        not_before, requested_at, updated_at
    ) VALUES (
        event_id, account_ref, kind, 'db:' || event_id::text,
        encode(sha256(convert_to(jsonb_build_array(before_scope, after_scope)::text,
                                 'UTF8')), 'hex'),
        before_scope, after_scope, 'queued', 1, 0,
        at_time, at_time, at_time
    );
END;
$$
"""

ROW_SCOPE_SQL = """
CREATE FUNCTION public.base_linkage_row_scope(source_name text, row_data jsonb)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public AS $$
DECLARE
    alias_value text;
    identity_value text;
    internal_sku text;
    first_day date;
    end_day date;
BEGIN
    IF row_data IS NULL THEN RETURN NULL; END IF;
    IF source_name IN ('dwd_lingxing_sku_product_info_current',
                       'dwd_lingxing_sku_identity_index') THEN
        alias_value := row_data->>'lingxing_sku_code';
        IF source_name = 'dwd_lingxing_sku_identity_index' THEN
            identity_value := row_data->>'id';
            IF row_data->>'mapping_status' = 'confirmed' THEN
                SELECT p.sku INTO internal_sku FROM public.products p
                WHERE p.id = (row_data->>'product_id')::uuid;
            END IF;
        ELSE
            identity_value := row_data->>'identity_id';
            SELECT p.sku INTO internal_sku
            FROM public.dwd_lingxing_sku_identity_index i
            JOIN public.products p ON p.id = i.product_id
            WHERE i.id = identity_value::uuid
              AND i.source_account_ref = row_data->>'source_account_ref'
              AND i.mapping_status = 'confirmed';
        END IF;
        RETURN public.base_linkage_scope(ARRAY[alias_value, internal_sku],
            ARRAY[identity_value], ARRAY[]::text[], ARRAY[]::text[], NULL, NULL, false);
    ELSIF source_name = 'dim_walmart_listings' THEN
        RETURN public.base_linkage_scope(ARRAY[row_data->>'local_sku'], ARRAY[]::text[],
            ARRAY[row_data->>'store_id'], ARRAY[row_data->>'item_id'], NULL, NULL, false) || jsonb_build_object('msku',btrim(row_data->>'msku'));
    ELSIF source_name = 'ref_store_commission_rule_versions' THEN
        IF lower(coalesce(row_data->>'platform_code','')) <> 'walmart' THEN RETURN NULL; END IF;
        first_day := (row_data->>'effective_from')::date;
        end_day := (row_data->>'effective_to')::date;
        RETURN public.base_linkage_scope(ARRAY[]::text[], ARRAY[]::text[],
            ARRAY[row_data->>'store_id'], ARRAY[row_data->>'item_id'],
            first_day, end_day, false) || jsonb_build_object(
                'rule_scope', row_data->>'rule_scope',
                'price_min_amount', row_data->>'price_min_amount',
                'price_max_amount', row_data->>'price_max_amount');
    ELSIF source_name = 'ref_product_pricing_rule_versions' THEN
        -- The current pricing policy feeds historical operating costs. Conservatively
        -- invalidate all history for this account, not the locked settlement marts.
        RETURN public.base_linkage_scope(ARRAY[]::text[], ARRAY[]::text[],
            ARRAY[]::text[], ARRAY[]::text[], NULL, NULL, true);
    ELSIF source_name = 'fact_lingxing_fx_rate' THEN
        IF row_data->>'currency_code' <> 'USD' THEN RETURN NULL; END IF;
        first_day := (row_data->>'rate_month' || '-01')::date;
        end_day := (first_day + interval '1 month')::date;
        RETURN public.base_linkage_scope(ARRAY[]::text[], ARRAY[]::text[],
            ARRAY[]::text[], ARRAY[]::text[], first_day, end_day, true);
    END IF;
    RAISE EXCEPTION 'BASE_LINKAGE_SOURCE_UNKNOWN';
END;
$$
"""

CAPTURE_SQL = """
CREATE FUNCTION public.base_linkage_capture_row()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
    before_row jsonb;
    after_row jsonb;
    before_scope jsonb;
    after_scope jsonb;
    before_account text;
    after_account text;
    watched text[];
    field_name text;
    changed boolean := false;
    kind text;
    account text;
    linked record;
BEGIN
    IF TG_OP <> 'INSERT' THEN before_row := to_jsonb(OLD); END IF;
    IF TG_OP <> 'DELETE' THEN after_row := to_jsonb(NEW); END IF;
    CASE TG_TABLE_NAME
        WHEN 'dwd_lingxing_sku_product_info_current' THEN
            kind := 'sku_detail';
            watched := ARRAY['source_account_ref','identity_id','lingxing_sku_code',
                'business_hash','source_snapshot_id','purchase_cost_cny',
                'purchase_cost_currency_code','us_first_leg_cost','us_first_leg_currency',
                'owner_uid','owner_name','product_developer_uid','product_developer_name',
                'product_gross_weight_g','package_length_cm','package_width_cm','package_height_cm'];
        WHEN 'dwd_lingxing_sku_identity_index' THEN
            kind := 'sku_identity';
            watched := ARRAY['source_account_ref','lingxing_sku_code','product_id',
                'mapping_status','mapping_evidence_ref','is_active'];
        WHEN 'products' THEN
            kind := 'sku_identity'; watched := ARRAY['sku','deleted_at'];
        WHEN 'dim_walmart_listings' THEN
            kind := 'sku_identity';
            watched := ARRAY['source_account_ref','store_id','item_id','msku','local_sku'];
        WHEN 'fact_lingxing_fx_rate' THEN
            kind := 'fx'; watched := ARRAY['rate_month','currency_code','my_rate'];
        WHEN 'ref_product_pricing_rule_versions' THEN
            kind := 'storage';
            watched := ARRAY['source_account_ref','effective_from','effective_to','is_active',
                'wfs_storage_rates_json','storage_month_basis_days','pricing_storage_days',
                'wfs_fulfillment_rates_json','identity_wfs_overrides_json','usd_cny_rate',
                'platform_commission_rate','suggested_gross_margin_rate','minimum_gross_margin_rate',
                'include_storage_fee','include_wfs_fulfillment_fee','include_first_leg_fee'];
        WHEN 'ref_store_commission_rule_versions' THEN
            kind := 'commission';
            watched := ARRAY['source_account_ref','platform_code','store_id','item_id',
                'rule_scope','price_min_amount','price_max_amount','priority','commission_rate',
                'effective_from','effective_to','is_active'];
        ELSE RAISE EXCEPTION 'BASE_LINKAGE_SOURCE_UNKNOWN';
    END CASE;
    IF TG_OP = 'UPDATE' THEN
        FOREACH field_name IN ARRAY watched LOOP
            IF (before_row->field_name) IS DISTINCT FROM (after_row->field_name) THEN
                changed := true; EXIT;
            END IF;
        END LOOP;
        IF NOT changed THEN RETURN NULL; END IF;
    END IF;

    IF TG_TABLE_NAME = 'products' THEN
        FOR linked IN SELECT i.source_account_ref, i.id::text AS identity_id,
                             i.lingxing_sku_code
            FROM public.dwd_lingxing_sku_identity_index i
            WHERE i.product_id = coalesce(after_row->>'id', before_row->>'id')::uuid
              AND i.mapping_status = 'confirmed'
            ORDER BY i.source_account_ref, i.id
        LOOP
            before_scope := CASE WHEN before_row IS NULL THEN NULL ELSE
                public.base_linkage_scope(ARRAY[before_row->>'sku',linked.lingxing_sku_code],
                    ARRAY[linked.identity_id],ARRAY[]::text[],ARRAY[]::text[],NULL,NULL,false) END;
            after_scope := CASE WHEN after_row IS NULL THEN NULL ELSE
                public.base_linkage_scope(ARRAY[after_row->>'sku',linked.lingxing_sku_code],
                    ARRAY[linked.identity_id],ARRAY[]::text[],ARRAY[]::text[],NULL,NULL,false) END;
            PERFORM public.base_linkage_emit(linked.source_account_ref,kind,before_scope,after_scope);
        END LOOP;
        RETURN NULL;
    END IF;

    before_scope := public.base_linkage_row_scope(TG_TABLE_NAME,before_row);
    after_scope := public.base_linkage_row_scope(TG_TABLE_NAME,after_row);
    IF TG_TABLE_NAME = 'fact_lingxing_fx_rate' THEN
        IF before_scope IS NULL AND after_scope IS NULL THEN RETURN NULL; END IF;
        -- FX is global (month,currency), not owned by the sync task's account.
        FOR account IN SELECT DISTINCT source_account_ref FROM (
            SELECT source_account_ref FROM public.dim_lingxing_stores
            UNION SELECT source_account_ref FROM public.dwd_lingxing_sku_identity_index
            UNION SELECT source_account_ref FROM public.dim_walmart_listings
            UNION SELECT source_account_ref FROM public.fact_walmart_sales_item_daily
            UNION SELECT source_account_ref FROM public.fact_walmart_ad_item_sp_daily
            UNION SELECT source_account_ref FROM public.mart_daily_sales_item_day
            UNION SELECT source_account_ref FROM public.mart_order_profit_sku_day
            UNION SELECT source_account_ref FROM public.mart_listing_management_current
        ) refs WHERE nullif(btrim(source_account_ref),'') IS NOT NULL
        ORDER BY source_account_ref
        LOOP
            PERFORM public.base_linkage_emit(account,kind,before_scope,after_scope);
        END LOOP;
        RETURN NULL;
    END IF;

    before_account := before_row->>'source_account_ref';
    after_account := after_row->>'source_account_ref';
    IF before_account IS NOT DISTINCT FROM after_account THEN
        PERFORM public.base_linkage_emit(after_account,kind,before_scope,after_scope);
        IF TG_TABLE_NAME = 'ref_product_pricing_rule_versions' THEN
            PERFORM public.base_linkage_emit(after_account,'wfs_standard',before_scope,after_scope);
        END IF;
    ELSE
        IF before_account IS NOT NULL THEN
            PERFORM public.base_linkage_emit(before_account,kind,before_scope,NULL);
            IF TG_TABLE_NAME = 'ref_product_pricing_rule_versions' THEN
                PERFORM public.base_linkage_emit(before_account,'wfs_standard',before_scope,NULL);
            END IF;
        END IF;
        IF after_account IS NOT NULL THEN
            PERFORM public.base_linkage_emit(after_account,kind,NULL,after_scope);
            IF TG_TABLE_NAME = 'ref_product_pricing_rule_versions' THEN
                PERFORM public.base_linkage_emit(after_account,'wfs_standard',NULL,after_scope);
            END IF;
        END IF;
    END IF;
    RETURN NULL;
END;
$$
"""


def upgrade() -> None:
    for statement in (SCOPE_SQL, EMIT_SQL, ROW_SCOPE_SQL, CAPTURE_SQL):
        op.execute(DDL(statement))
    for table in SOURCES:
        op.execute(
            f"CREATE TRIGGER {TRIGGER} AFTER INSERT OR UPDATE OR DELETE ON public.{table} "
            "FOR EACH ROW EXECUTE FUNCTION public.base_linkage_capture_row()"
        )
        # The worker, actual-fee gate, reconciliation and isolated PG acceptance
        # must exist before capture is explicitly enabled in a later migration.
        op.execute(f"ALTER TABLE public.{table} DISABLE TRIGGER {TRIGGER}")


def downgrade() -> None:
    for table in reversed(SOURCES):
        op.execute(f"DROP TRIGGER {TRIGGER} ON public.{table}")
    op.execute("DROP FUNCTION public.base_linkage_capture_row()")
    op.execute("DROP FUNCTION public.base_linkage_row_scope(text,jsonb)")
    op.execute("DROP FUNCTION public.base_linkage_emit(text,text,jsonb,jsonb)")
    op.execute(
        "DROP FUNCTION public.base_linkage_scope(text[],text[],text[],text[],date,date,boolean)"
    )
