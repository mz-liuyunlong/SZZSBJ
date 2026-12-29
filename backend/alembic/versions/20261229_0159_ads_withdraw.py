"""Allow validated, reversible retirement of missing adItems summaries only."""

from alembic import op
from app.modules.ads_foundation.guards_0158 import ERROR, rules

revision = "20261229_0159_ads_withdraw"
down_revision = "20261228_0158_ads_foundation"
branch_labels = None
depends_on = None

TABLE = "mart_ads_campaign_daily"
WITHDRAW = """
IF NEW.metric_source='adItemsWithdrawn' THEN
  IF TG_OP <> 'UPDATE' OR OLD.metric_source <> 'adItems'
     OR NEW.currency_code <> 'USD' OR NEW.attribution_days <> 14
     OR NEW.revision <> OLD.revision+1
     OR NEW.spend_amount IS DISTINCT FROM 0
     OR num_nonnulls(NEW.attributed_sales_amount,NEW.attributed_orders,
                     NEW.attributed_units,NEW.clicks,NEW.impressions) <> 0
     OR (to_jsonb(NEW)-changed) IS DISTINCT FROM (to_jsonb(OLD)-changed)
     OR NOT EXISTS (
        SELECT 1 FROM biz_ads_campaign_config c JOIN gov_walmart_ad_daily_coverage g
          ON g.source_account_ref=c.source_account_ref AND g.advertiser_id=c.advertiser_id
          AND upper(g.ad_type)=c.ad_type AND g.currency_code=c.currency_code
        WHERE c.id=NEW.campaign_ref AND c.source_account_ref=NEW.source_account_ref
          AND g.business_date_la=NEW.business_date_la AND g.run_id=NEW.run_id
          AND g.currency_code=NEW.currency_code AND g.published_at IS NOT NULL
          AND g.ad_type IN ('sp','sv','sb')
          AND NOT EXISTS (
            SELECT 1 FROM fact_walmart_ad_item_sp_daily f
            WHERE f.source_account_ref=g.source_account_ref AND f.advertiser_id=g.advertiser_id
              AND f.ad_type=g.ad_type AND f.business_date_la=g.business_date_la
              AND f.campaign_id=c.campaign_id
          ) FOR SHARE OF g
     ) THEN
    RAISE EXCEPTION 'invalid ad withdrawal' USING ERRCODE='23514';
  END IF;
  RETURN NEW;
END IF;
"""


def _replace(extra):
    op.execute(f"""
    CREATE OR REPLACE FUNCTION guard_0158_mart_ads_campaign_daily() RETURNS trigger
    LANGUAGE plpgsql SET search_path FROM CURRENT AS $guard$
    DECLARE changed CONSTANT text[] := ARRAY['metric_source','revision','published_at',
      'run_id','spend_amount','attributed_sales_amount','attributed_orders',
      'attributed_units','clicks','impressions'];
    BEGIN
      IF TG_OP IN ('DELETE','TRUNCATE') THEN {ERROR} END IF;
      {extra}
      {rules(TABLE)}
      RETURN NEW;
    END; $guard$""")


def upgrade() -> None:
    _replace(WITHDRAW)


def downgrade() -> None:
    op.execute("LOCK TABLE mart_ads_campaign_daily IN SHARE ROW EXCLUSIVE MODE NOWAIT")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM mart_ads_campaign_daily
        WHERE metric_source='adItemsWithdrawn') THEN
        RAISE EXCEPTION 'ADS_WITHDRAWALS_PRESENT'; END IF; END $$""")
    _replace("")
