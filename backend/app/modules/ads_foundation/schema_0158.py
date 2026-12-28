"""Immutable 0158 SQLAlchemy Core definitions shared by migration and metadata.

Append future changes in separate revisions. The external tables below
are reference targets only, never part of this revision's create/drop list.
"""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

metadata = sa.MetaData()
EXTERNAL = {
    "user_table_views",
    "products",
    "dim_kw_term",
    "biz_kw_source_event",
    "ai_kw_analysis_run",
    "ai_kw_listing_version",
}
for existing in sorted(EXTERNAL):
    sa.Table(
        existing,
        metadata,
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("source_account_ref", sa.String(128)),
    )

TS = sa.DateTime(timezone=True)
NUM = sa.Numeric(22, 8)
S = sa.String(128)
SRC = "source_account_ref"


def col(
    name: str, typ: Any = S, *, optional: bool = False, default: str | None = None
) -> sa.Column[Any]:
    return sa.Column(
        name, typ, nullable=optional, server_default=sa.text(default) if default else None
    )


def opt(name: str, typ: Any = S) -> sa.Column[Any]:
    return col(name, typ, optional=True)


def obj(name: str) -> sa.Column[Any]:
    return col(name, JSONB, default="'{}'::jsonb")


def ext(name: str, table: str, *, optional: bool = False) -> sa.Column[Any]:
    return sa.Column(name, sa.Uuid, sa.ForeignKey(table + ".id"), nullable=optional)


def product(*, optional: bool = False) -> sa.Column[Any]:
    return ext("product_id", "products", optional=optional)


def term(*, optional: bool = False) -> sa.Column[Any]:
    return ext("term_id", "dim_kw_term", optional=optional)


def link(name: str, target: str, *, optional: bool = False) -> tuple[Any, ...]:
    return (
        col(name, sa.Uuid, optional=optional),
        sa.ForeignKeyConstraint([SRC, name], [target + "." + SRC, target + ".id"]),
    )


def unique(*keys: str) -> sa.UniqueConstraint:
    return sa.UniqueConstraint(SRC, *keys)


def check(condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition)


def table(name: str, description: str, *items: Any) -> sa.Table:
    return sa.Table(
        name,
        metadata,
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        col(SRC),
        col("created_at", TS, default="now()"),
        unique("id"),
        check("btrim(source_account_ref) <> ''"),
        *(x for x in items if isinstance(x, sa.Column)),
        *(x for x in items if not isinstance(x, sa.Column)),
        comment=description,
    )


def window() -> tuple[Any, ...]:
    return (
        col("valid_from", TS),
        opt("valid_until", TS),
        check("valid_until IS NULL OR valid_until > valid_from"),
    )


WINDOWS: dict[str, tuple[str, ...]] = {}


def active(t: sa.Table, *keys: str) -> None:
    WINDOWS[t.name] = (SRC, *keys)
    sa.Index(
        "uq_" + t.name + "_open",
        t.c[SRC],
        *(t.c[k] for k in keys),
        unique=True,
        postgresql_nulls_not_distinct=True,
        postgresql_where=t.c.valid_until.is_(None),
    )


def currency() -> tuple[Any, ...]:
    return col("currency_code", sa.String(3)), check("currency_code ~ '^[A-Z]{3}$'")


def account() -> tuple[Any, ...]:
    return (
        col("advertiser_id"),
        col("ad_type", sa.String(2)),
        check("ad_type IN ('SP','SB','SV')"),
    )


def metrics() -> tuple[Any, ...]:
    counts = (
        "impressions",
        "clicks",
        "attributed_orders",
        "attributed_units",
        "direct_units",
        "other_units",
        "ntb_orders",
        "ntb_units",
        "video_impressions",
        "video_5s_views",
        "video_first_quartile_views",
        "video_midpoint_views",
        "video_third_quartile_views",
        "video_complete_views",
        "video_unmutes",
        "viewable_impressions",
        "view_through_orders",
        "view_through_units",
        "complete_view_orders",
        "complete_view_units",
    )
    amounts = (
        "spend_amount",
        "attributed_sales_amount",
        "direct_sales_amount",
        "other_sales_amount",
        "ntb_revenue",
        "view_through_sales",
        "complete_view_revenue",
        "halo_complete_view_revenue",
    )
    fields = (*counts, *amounts)
    return (
        *(opt(k, sa.BigInteger) for k in counts),
        *(opt(k, NUM) for k in amounts),
        check("num_nonnulls(" + ",".join(fields) + ")>0"),
        check(" AND ".join(k + ">=0" for k in fields)),
    )


def attr() -> tuple[Any, ...]:
    return (col("attribution_days", sa.SmallInteger, default="14"), check("attribution_days > 0"))


# Preserve 0094 writers. External campaign_id is never the internal UUID.
campaign = table(
    "biz_ads_campaign_config",
    "Source-scoped extension of the Walmart campaign catalog",
    *account(),
    col("campaign_id"),
    opt("store_id"),
    col("campaign_name", sa.Text),
    col("campaign_status"),
    opt("targeting_type"),
    opt("start_date_la", sa.Date),
    opt("end_date_la", sa.Date),
    opt("budget_type"),
    opt("daily_budget", NUM),
    opt("total_budget", NUM),
    *currency(),
    opt("bidding_strategy"),
    opt("target_roas", NUM),
    opt("rollover", sa.Boolean),
    opt("is_apply_time", sa.Boolean),
    obj("settings"),
    col("config_source"),
    col("observed_at", TS),
    opt("source_effective_at", TS),
    col("config_hash"),
    opt("source_blob_id", sa.Uuid),
    opt("last_complete_run_id", sa.Uuid),
    col("config_quality"),
    opt("missing_since", TS),
    opt("archived_at", TS),
    unique("advertiser_id", "ad_type", "campaign_id"),
    check("target_roas >= 0"),
    check("end_date_la >= start_date_la AND daily_budget >= 0 AND total_budget >= 0"),
    sa.Index("ix_ads_store_status", SRC, "store_id", "campaign_status", "ad_type"),
)
C = campaign.name


def campaign_ref() -> tuple[Any, ...]:
    return link("campaign_ref", C)


version = table(
    "hist_ads_config_version",
    "Version observed for one scoped platform object",
    col("object_type"),
    col("object_key", sa.Text),
    col("version", sa.Integer),
    *window(),
    col("observed_at", TS),
    opt("effective_at", TS),
    col("origin"),
    col("config_hash"),
    col("snapshot", JSONB),
    obj("changes"),
    opt("source_blob_id", sa.Uuid),
    check("version > 0"),
    unique("object_type", "object_key", "version"),
)
active(version, "object_type", "object_key")

table(
    "mart_ads_campaign_daily",
    "Latest published campaign grain for one day/window/currency",
    *campaign_ref(),
    col("business_date_la", sa.Date),
    *attr(),
    *currency(),
    *metrics(),
    check("revision>0"),
    col("metric_source"),
    col("published_at", TS),
    col("run_id", sa.Uuid),
    col("revision", sa.Integer, default="1"),
    unique("campaign_ref", "business_date_la", "attribution_days", "currency_code"),
    sa.Index("ix_ads_day_campaign", SRC, "business_date_la", "campaign_ref"),
)

group = table(
    "biz_ads_ad_group",
    "Current ad group and platform-provided limits",
    *campaign_ref(),
    col("ad_group_id"),
    col("name", sa.Text),
    col("status"),
    opt("default_bid", NUM),
    opt("budget_type"),
    opt("budget_amount", NUM),
    *currency(),
    col("observed_at", TS),
    unique("campaign_ref", "ad_group_id"),
    unique("campaign_ref", "id"),
    check("default_bid >= 0 AND budget_amount >= 0"),
)


def group_ref() -> tuple[Any, ...]:
    return (
        opt("group_ref", sa.Uuid),
        sa.ForeignKeyConstraint(
            [SRC, "campaign_ref", "group_ref"],
            [group.name + "." + k for k in (SRC, "campaign_ref", "id")],
        ),
    )


listing = table(
    "bridge_ads_campaign_listing",
    "Effective ad item to Listing or unresolved match",
    *campaign_ref(),
    *group_ref(),
    col("ad_item_id"),
    col("item_id"),
    opt("store_id"),
    opt("msku", sa.Text),
    product(optional=True),
    col("match_status"),
    opt("delivery_eligibility"),
    opt("ineligible_reason", sa.Text),
    opt("eligibility_observed_at", TS),
    opt("evidence_ref"),
    *window(),
    sa.Index("ix_ads_listing", SRC, "store_id", "item_id", "campaign_ref"),
)
active(listing, "campaign_ref", "group_ref", "ad_item_id", "item_id")

owner = table(
    "hist_ads_listing_owner",
    "Owner assignment and handover at Listing scope",
    col("store_id"),
    col("item_id"),
    col("owner_ref"),
    col("owner_name", sa.Text),
    *window(),
    opt("assigned_by"),
    opt("reason", sa.Text),
    obj("handover_snapshot"),
    sa.Index("ix_ads_owner", SRC, "owner_ref", "valid_from"),
)
active(owner, "store_id", "item_id", "owner_ref")

target = table(
    "biz_ads_target",
    "Keyword, automatic or product targeting, including exclusions",
    *campaign_ref(),
    *group_ref(),
    col("target_key", sa.Text),
    opt("platform_target_id"),
    col("scope_kind"),
    col("kind"),
    col("negative", sa.Boolean),
    term(optional=True),
    opt("raw_keyword", sa.Text),
    opt("match_type"),
    obj("expression"),
    opt("bid", NUM),
    *currency(),
    col("status"),
    col("observed_at", TS),
    *window(),
    check("kind IN ('keyword','product','automatic','category') AND bid >= 0"),
    check("kind <> 'keyword' OR (term_id IS NOT NULL AND match_type IS NOT NULL)"),
    check("NOT negative OR bid IS NULL"),
    check(
        "(scope_kind='campaign' AND group_ref IS NULL) OR "
        "(scope_kind='group' AND group_ref IS NOT NULL)"
    ),
    unique("campaign_ref", "term_id", "id"),
    sa.Index("ix_ads_term_campaign", SRC, "term_id", "campaign_ref"),
)
active(target, "campaign_ref", "target_key")

table(
    "biz_ads_bid_setting",
    "Placement, page, platform, schedule or bidding modifier",
    *campaign_ref(),
    *group_ref(),
    col("setting_key"),
    col("kind"),
    opt("placement"),
    opt("page_type"),
    opt("platform"),
    opt("multiplier", NUM),
    opt("adjustment_ratio", NUM),
    opt("strategy"),
    opt("target_roas", NUM),
    opt("min_bid", NUM),
    opt("max_bid", NUM),
    opt("time_zone"),
    opt("schedule", JSONB),
    check("target_roas>=0 AND min_bid>=0 AND max_bid>=0 AND min_bid<=max_bid"),
    obj("parameters"),
    col("enabled", sa.Boolean),
    col("observed_at", TS),
    unique("campaign_ref", "setting_key"),
    check("multiplier >= 0 AND adjustment_ratio >= -1"),
)


# Unreleased 0158 report contract: preserve column names, widen report grains.
def report() -> tuple[Any, ...]:
    return (
        *account(),
        opt("store_id"),
        col("business_date_la", sa.Date),
        col("dimension"),
        col("provider", default="'lingxing'"),
        *attr(),
        col("observed_at", TS),
        check(
            "dimension IN ('campaigns','adGroups','pageTypes','platforms','keywords',"
            "'searchTerms','placements','adItems','targets','config')"
        ),
    )


grain = (
    "provider",
    "advertiser_id",
    "ad_type",
    "business_date_la",
    "dimension",
    "attribution_days",
)
coverage = table(
    "gov_ads_delivery_coverage",
    "One acquisition attempt for one report scope",
    *report(),
    col("run_id", sa.Uuid, default="gen_random_uuid()"),
    col("row_count", sa.BigInteger),
    opt("expected_rows", sa.BigInteger),
    opt("pages", sa.Integer),
    opt("expected_pages", sa.Integer),
    col("status", default="'pending'"),
    opt("published_at", TS),
    opt("failure_code"),
    col("maturity", default="'unknown'"),
    unique(*grain, "run_id"),
    check("row_count >= 0 AND pages >= 0 AND expected_rows >= 0 AND expected_pages >= 0"),
    check("status IN ('pending','partial','failed','published','superseded')"),
    check(
        "status <> 'published' OR (published_at IS NOT NULL AND "
        "(expected_rows IS NULL OR expected_rows=row_count) AND "
        "(expected_pages IS NULL OR expected_pages IS NOT DISTINCT FROM pages))"
    ),
)
sa.Index(
    "uq_ads_published_slice",
    *(coverage.c[k] for k in (SRC, *grain)),
    unique=True,
    postgresql_where=coverage.c.status == "published",
)

table(
    "fact_ads_delivery_daily",
    "One native dimension key per report day and window",
    *report(),
    col("campaign_id"),
    col("entity_key", sa.Text),
    opt("ad_group_id"),
    opt("target_id"),
    term(optional=True),
    opt("searched_keyword", sa.Text),
    opt("bidded_keyword", sa.Text),
    opt("match_type"),
    opt("placement"),
    opt("platform"),
    opt("page_type"),
    opt("item_id"),
    col("attributes", JSONB),
    col("metrics", JSONB),
    *currency(),
    col("source_blob_id", sa.Uuid),
    col("run_id", sa.Uuid),
    *metrics(),
    sa.ForeignKeyConstraint(
        [SRC, *grain, "run_id"], [coverage.name + "." + k for k in (SRC, *grain, "run_id")]
    ),
    check("dimension <> 'config'"),
    *(
        check(f"dimension <> '{dim}' OR nullif(btrim({field}),'') IS NOT NULL")
        for dim, field in (
            ("searchTerms", "searched_keyword"),
            ("keywords", "bidded_keyword"),
            ("placements", "placement"),
            ("adGroups", "ad_group_id"),
            ("adItems", "item_id"),
            ("pageTypes", "page_type"),
            ("platforms", "platform"),
            ("targets", "target_id"),
        )
    ),
    unique(*grain, "run_id", "campaign_id", "entity_key", "currency_code"),
    check("jsonb_typeof(metrics)='object' AND jsonb_typeof(attributes)='object'"),
    sa.Index(
        "ix_delivery_dimension_date",
        SRC,
        "dimension",
        "business_date_la",
        "advertiser_id",
        "campaign_id",
    ),
    sa.Index("ix_ads_report_term", SRC, "term_id", "business_date_la"),
)

table(
    "fact_ads_intraday",
    "Non-additive snapshots or explicit deltas within a US business day",
    *campaign_ref(),
    col("provider"),
    col("grain"),
    col("entity_key"),
    col("business_date_la", sa.Date),
    col("period_start", TS),
    col("period_end", TS),
    col("value_mode"),
    *attr(),
    *currency(),
    *metrics(),
    col("observed_at", TS),
    opt("source_blob_id", sa.Uuid),
    check("value_mode IN ('cumulative','delta') AND period_end > period_start"),
    unique(
        "campaign_ref",
        "provider",
        "grain",
        "entity_key",
        "period_start",
        "period_end",
        "value_mode",
        "attribution_days",
        "currency_code",
    ),
)

table(
    "fact_ads_purchase_attribution",
    "Only observed joint advertised and purchased item data",
    *campaign_ref(),
    col("provider"),
    col("source_key"),
    col("business_date_la", sa.Date),
    col("advertised_item_id"),
    col("purchased_item_id"),
    *attr(),
    *currency(),
    opt("sales_amount", NUM),
    opt("units", sa.BigInteger),
    opt("orders", sa.BigInteger),
    col("observed_at", TS),
    col("source_blob_id", sa.Uuid),
    unique("campaign_ref", "provider", "business_date_la", "attribution_days", "source_key"),
)

table(
    "hist_ads_metric_revision",
    "Changed values by original grain, never summed across revisions",
    col("provider"),
    col("grain"),
    col("entity_key", sa.Text),
    col("business_date_la", sa.Date),
    *attr(),
    *currency(),
    col("revision", sa.Integer),
    col("observed_at", TS),
    col("published_at", TS),
    col("metrics", JSONB),
    opt("source_blob_id", sa.Uuid),
    check("revision > 0"),
    unique(
        "provider",
        "grain",
        "entity_key",
        "business_date_la",
        "attribution_days",
        "currency_code",
        "revision",
    ),
)

table(
    "fact_ads_keyword_rank",
    "One organic or sponsored placement observation for a listing",
    term(),
    col("store_id"),
    col("item_id"),
    col("observed_at", TS),
    col("rank_kind"),
    col("rank_position", sa.Integer, optional=True),
    col("provider"),
    col("context_key"),
    obj("search_context"),
    opt("evidence_ref"),
    check("rank_position > 0"),
    check("rank_kind IN ('organic','sponsored')"),
    unique("store_id", "item_id", "term_id", "rank_kind", "provider", "context_key", "observed_at"),
)

project = table(
    "biz_ads_project",
    "Promotion or product trial, including independent loss cap",
    col("name", sa.Text),
    col("objective"),
    col("owner_ref"),
    *window(),
    *currency(),
    opt("trial_budget", NUM),
    opt("loss_limit", NUM),
    col("status"),
    obj("success_criteria"),
    check("trial_budget >= 0 AND loss_limit >= 0"),
)
member = table(
    "bridge_ads_project_listing",
    "Time-bound product enrollment and trial outcome",
    *link("project_id", project.name),
    product(),
    col("store_id"),
    opt("item_id"),
    *window(),
    opt("first_launch_at", TS),
    opt("outcome"),
    obj("review"),
    opt("operation_plan_ref"),
)
active(member, "project_id", "product_id", "store_id", "item_id")
table(
    "mart_ads_trial_daily",
    "Non-overlapping amounts allocated to one project membership per day",
    *link("member_id", member.name),
    col("business_date_la", sa.Date),
    *currency(),
    opt("spend_amount", NUM),
    opt("net_profit_amount", NUM),
    opt("ad_orders", sa.BigInteger),
    opt("organic_orders", sa.BigInteger),
    col("allocation_basis"),
    col("published_at", TS),
    unique("member_id", "business_date_la", "currency_code"),
)

plan = table(
    "biz_ads_plan_version",
    "Versioned template or pre-stock listing plan",
    col("plan_id", sa.Uuid),
    col("version", sa.Integer),
    col("kind"),
    col("name", sa.Text),
    *link("template_version_id", "biz_ads_plan_version", optional=True),
    product(optional=True),
    opt("store_id"),
    opt("item_id"),
    ext("listing_version_id", "ai_kw_listing_version", optional=True),
    *link("keyword_run_id", "ai_kw_analysis_run", optional=True),
    opt("owner_ref"),
    opt("lifecycle_stage"),
    col("status"),
    obj("activation_conditions"),
    opt("approved_by"),
    opt("approved_at", TS),
    check(
        "version > 0 AND (kind='template' OR (kind='plan' AND product_id IS NOT NULL "
        "AND store_id IS NOT NULL))"
    ),
    unique("plan_id", "version"),
)
unit = table(
    "biz_ads_plan_unit",
    "Stable campaign, group or item node in a plan version",
    *link("plan_version_id", plan.name),
    col("node_key"),
    opt("parent_key"),
    col("kind"),
    col("ad_type"),
    opt("targeting_type"),
    product(optional=True),
    opt("budget_type"),
    opt("budget_amount", NUM),
    opt("default_bid", NUM),
    *currency(),
    opt("strategy"),
    obj("settings"),
    unique("plan_version_id", "node_key"),
    check("ad_type IN ('SP','SB','SV')"),
    sa.Column(
        "parent_kind",
        S,
        sa.Computed(
            "CASE kind WHEN 'group' THEN 'campaign' WHEN 'item' THEN 'group' END", persisted=True
        ),
    ),
    unique("plan_version_id", "node_key", "kind", "ad_type", "currency_code"),
    sa.ForeignKeyConstraint(
        [SRC, "plan_version_id", "parent_key", "parent_kind", "ad_type", "currency_code"],
        [
            "biz_ads_plan_unit." + k
            for k in (SRC, "plan_version_id", "node_key", "kind", "ad_type", "currency_code")
        ],
    ),
    check(
        "(kind='campaign' AND parent_key IS NULL) OR (kind IN ('group','item') "
        "AND parent_key IS NOT NULL AND parent_key <> node_key)"
    ),
    check("budget_amount >= 0 AND default_bid >= 0"),
)
plan_target = table(
    "biz_ads_plan_target",
    "Planned keyword, expression or scoped exclusion",
    *link("unit_id", unit.name),
    col("target_key"),
    term(optional=True),
    opt("match_type"),
    col("negative", sa.Boolean),
    obj("expression"),
    opt("bid", NUM),
    *currency(),
    *link("source_event_id", "biz_kw_source_event", optional=True),
    opt("reason", sa.Text),
    col("priority", sa.Integer, default="0"),
    check("bid >= 0 AND (NOT negative OR bid IS NULL)"),
    check("term_id IS NOT NULL OR expression <> '{}'::jsonb"),
    unique("unit_id", "target_key"),
    unique("unit_id", "id"),
)
binding = table(
    "biz_ads_plan_binding",
    "Stable deployment identity across restocks and plan upgrades",
    *link("unit_id", unit.name),
    opt("plan_target_id", sa.Uuid),
    sa.ForeignKeyConstraint(
        [SRC, "unit_id", "plan_target_id"],
        [plan_target.name + "." + k for k in (SRC, "unit_id", "id")],
    ),
    *campaign_ref(),
    col("store_id"),
    col("item_id"),
    col("deployment_key"),
    col("object_kind"),
    col("platform_object_id"),
    col("origin"),
    *window(),
    opt("verified_at", TS),
)
active(binding, "deployment_key")

goal = table(
    "biz_ads_listing_goal_version",
    "Effective economic target at product or listing scope",
    product(),
    col("store_id"),
    opt("item_id"),
    col("scope_key"),
    col("objective"),
    col("stage"),
    col("version", sa.Integer),
    *window(),
    *currency(),
    opt("target_profit_rate", NUM),
    opt("target_profit_amount", NUM),
    opt("target_daily_units", NUM),
    opt("override_cpa", NUM),
    opt("target_acos", NUM),
    opt("max_cpc", NUM),
    opt("daily_limit", NUM),
    opt("trial_loss_limit", NUM),
    col("allow_automation", sa.Boolean, default="false"),
    opt("approved_by"),
    check(
        "version > 0 AND override_cpa >= 0 AND max_cpc >= 0 AND daily_limit >= 0 "
        "AND trial_loss_limit >= 0"
    ),
    unique("scope_key", "version"),
    unique("store_id", "id"),
)
active(goal, "scope_key")
economics = table(
    "fact_ads_listing_economics_daily",
    "As-of per-order limits and cost inputs",
    col("goal_version_id", sa.Uuid),
    sa.ForeignKeyConstraint(
        [SRC, "store_id", "goal_version_id"], [goal.name + "." + k for k in (SRC, "store_id", "id")]
    ),
    col("store_id"),
    col("item_id"),
    col("business_date_la", sa.Date),
    col("revision", sa.Integer),
    col("cost_version"),
    col("price_amount", NUM),
    *currency(),
    col("cost_status"),
    obj("cost_components"),
    opt("units_per_order", NUM),
    opt("unit_contribution", NUM),
    opt("order_contribution", NUM),
    opt("break_even_cpa", NUM),
    opt("target_cpa", NUM),
    opt("conversion_rate", NUM),
    opt("reference_cpc", NUM),
    opt("sample_size", sa.Integer),
    col("observed_at", TS),
    unique("store_id", "item_id", "business_date_la", "revision"),
    check("conversion_rate BETWEEN 0 AND 1 AND units_per_order>0 AND reference_cpc>=0"),
    check("revision > 0 AND sample_size >= 0 AND price_amount >= 0"),
)

pool = table(
    "biz_ads_budget_pool",
    "Internal budget envelope, independent of platform limits",
    *link("parent_id", "biz_ads_budget_pool", optional=True),
    col("scope_kind"),
    col("scope_key"),
    col("period_kind"),
    *window(),
    *currency(),
    col("limit_amount", NUM),
    col("status"),
    unique("currency_code", "id"),
    check("limit_amount >= 0 AND parent_id <> id"),
    check("period_kind IN ('day','week','month','lifetime','custom')"),
)
active(pool, "scope_kind", "scope_key", "period_kind", "currency_code")
share = table(
    "bridge_ads_budget_campaign",
    "Campaign membership in a shared budget",
    *link("pool_id", pool.name),
    *campaign_ref(),
    *window(),
    opt("weight", NUM),
    opt("cap_amount", NUM),
    check("weight >= 0 AND cap_amount >= 0"),
)
active(share, "pool_id", "campaign_ref")
table(
    "fact_ads_budget_entry",
    "Reservations, releases and reconciled spend in pool currency",
    *link("pool_id", pool.name),
    *link("campaign_ref", C, optional=True),
    col("business_date_la", sa.Date),
    *currency(),
    sa.ForeignKeyConstraint(
        [SRC, "currency_code", "pool_id"],
        [pool.name + "." + k for k in (SRC, "currency_code", "id")],
    ),
    col("event_key"),
    col("kind"),
    col("amount", NUM),
    col("occurred_at", TS),
    check("kind IN ('reserve','release','spend','refund','allocate','withdraw') AND amount > 0"),
    unique("pool_id", "event_key"),
    sa.Index("ix_ads_budget_day", SRC, "pool_id", "business_date_la"),
)

rule = table(
    "biz_ads_rule_version",
    "Effective automation policy and limits, inactive by default",
    col("rule_id", sa.Uuid),
    col("version", sa.Integer),
    col("scope_key"),
    col("trigger_kind"),
    col("priority", sa.Integer),
    col("enabled", sa.Boolean, default="false"),
    *window(),
    obj("conditions"),
    obj("actions"),
    obj("limits"),
    opt("max_bid", NUM),
    opt("min_sample", sa.Integer),
    opt("cooldown_seconds", sa.Integer),
    opt("max_change_ratio", NUM),
    *currency(),
    col("require_approval", sa.Boolean, default="true"),
    opt("approved_by"),
    check("max_bid>=0 AND min_sample>=0 AND cooldown_seconds>=0 AND max_change_ratio>=0"),
    unique("rule_id", "version"),
)
active(rule, "rule_id")
schedule = table(
    "biz_ads_calendar",
    "Local-time recurring or one-off placement and budget events",
    col("scope_key"),
    col("time_zone"),
    *window(),
    opt("recurrence"),
    col("priority", sa.Integer),
    col("enabled", sa.Boolean, default="false"),
    col("action", JSONB),
    *link("restore_version_id", version.name, optional=True),
    opt("next_run_at", TS),
    sa.Index("ix_ads_calendar_due", SRC, "enabled", "next_run_at"),
)

control = table(
    "biz_ads_control",
    "Time-limited human lock, stock hold or emergency stop",
    col("scope_key"),
    col("kind"),
    col("reason", sa.Text),
    col("actor_ref"),
    *window(),
    col("allow_stock_recovery", sa.Boolean, default="false"),
    opt("released_by"),
    check("NOT allow_stock_recovery OR kind='out_of_stock'"),
)
active(control, "scope_key", "kind")

decision = table(
    "fact_ads_decision",
    "Evaluation of a trigger, including skipped and simulated actions",
    *link("rule_version_id", rule.name, optional=True),
    *link("economics_id", economics.name, optional=True),
    *link("plan_version_id", plan.name, optional=True),
    *link("calendar_id", schedule.name, optional=True),
    col("trigger_key"),
    col("scope_key"),
    col("decision_key"),
    col("origin"),
    col("evaluated_at", TS),
    col("input_snapshot", JSONB),
    col("reason", sa.Text),
    col("result"),
    obj("proposal"),
    opt("evidence_at", TS),
    col("simulation", sa.Boolean, default="true"),
    unique("decision_key"),
    sa.Index("ix_ads_decision_history", SRC, "scope_key", "evaluated_at"),
)

batch = table(
    "biz_ads_batch",
    "Operator request grouping independently retryable operations",
    col("request_key"),
    col("actor_ref"),
    col("reason", sa.Text),
    col("status"),
    col("name", sa.Text),
    col("action"),
    col("origin"),
    col("selection_snapshot", JSONB),
    obj("parameters"),
    col("failure_policy", default="'stop'"),
    opt("scheduled_at", TS),
    opt("started_at", TS),
    opt("finished_at", TS),
    opt("cancelled_at", TS),
    opt("cancel_reason", sa.Text),
    col("reversible", sa.Boolean, default="false"),
    *link("undo_batch_id", "biz_ads_batch", optional=True),
    check("undo_batch_id <> id AND finished_at>=started_at AND cancelled_at>=started_at"),
    check("failure_policy IN ('stop','continue','compensate')"),
    check("status IN ('draft','pending','running','partial','confirmed','failed','cancelled')"),
    unique("request_key"),
)
operation = table(
    "biz_ads_operation",
    "One intended mutation, no execution authority",
    *link("batch_id", batch.name, optional=True),
    *link("decision_id", decision.name, optional=True),
    *link("depends_on_id", "biz_ads_operation", optional=True),
    *link("reverses_id", "biz_ads_operation", optional=True),
    *link("before_version_id", version.name, optional=True),
    col("scope_key"),
    col("action"),
    col("origin"),
    col("actor_ref"),
    col("reason", sa.Text),
    col("idempotency_key", sa.Text),
    col("desired_state", JSONB),
    opt("expected_platform_version"),
    col("status", default="'draft'"),
    opt("scheduled_at", TS),
    opt("confirmed_at", TS),
    col("approval_required", sa.Boolean, default="true"),
    # 0037 owns approvals and immutable snapshots. Record the exact approved payload.
    opt("approval_request_id", sa.Uuid),
    col("attempt_count", sa.Integer, default="0"),
    col("max_attempts", sa.Integer, default="3"),
    opt("next_retry_at", TS),
    opt("claimed_at", TS),
    opt("lease_owner"),
    opt("lease_until", TS),
    opt("last_error_code"),
    opt("cancel_reason", sa.Text),
    col("timeout_seconds", sa.Integer, default="60"),
    col("verification_status", default="'pending'"),
    check("verification_status IN ('pending','verified','mismatch','unknown')"),
    check("max_attempts>0 AND attempt_count BETWEEN 0 AND max_attempts AND timeout_seconds>0"),
    check("(lease_owner IS NULL)=(lease_until IS NULL) AND lease_until>claimed_at"),
    sa.Index("ix_ads_operation_retry", SRC, "status", "next_retry_at"),
    check("approval_snapshot_hash ~ '^[a-f0-9]{64}$'"),
    check("NOT approval_required OR status <> 'unknown' OR approval_request_id IS NOT NULL"),
    opt("approval_snapshot_hash", sa.String(64)),
    check("(approval_request_id IS NULL) = (approval_snapshot_hash IS NULL)"),
    check(
        "NOT approval_required OR status NOT IN ('approved','running','confirmed') "
        "OR approval_request_id IS NOT NULL"
    ),
    unique("idempotency_key"),
    check("id <> depends_on_id AND id <> reverses_id"),
    check(
        "status IN ('draft','pending','approved','running','unknown','confirmed','failed',"
        "'rejected','cancelled','skipped') AND (status <> 'confirmed' OR confirmed_at IS NOT NULL)"
    ),
    sa.Index("ix_ads_operation_due", SRC, "status", "scheduled_at"),
    sa.Index("ix_ads_operation_object", SRC, "scope_key", "created_at"),
)
table(
    "audit_ads_operation_event",
    "Attempt, redacted platform receipt or observed external change",
    *link("operation_id", operation.name, optional=True),
    *link("before_id", version.name, optional=True),
    *link("after_id", version.name, optional=True),
    col("event_key"),
    col("scope_key"),
    col("kind"),
    col("occurred_at", TS),
    opt("attempt", sa.Integer),
    opt("actor_ref"),
    opt("platform_request_id"),
    opt("error_code"),
    obj("redacted_receipt"),
    unique("event_key"),
    check("attempt > 0 AND (operation_id IS NOT NULL OR kind='external')"),
    sa.Index("ix_ads_events_operation", SRC, "operation_id", "occurred_at"),
    sa.Index("ix_ads_events_scope", SRC, "scope_key", "occurred_at"),
)

action = table(
    "biz_ads_term_action",
    "Independent promotion, exclusion or reuse of a term",
    term(),
    col("raw_term", sa.Text),
    col("action_group_id", sa.Uuid),
    col("kind"),
    *campaign_ref(),
    *group_ref(),
    opt("target_ref", sa.Uuid),
    sa.ForeignKeyConstraint(
        [SRC, "campaign_ref", "term_id", "target_ref"],
        [target.name + "." + k for k in (SRC, "campaign_ref", "term_id", "id")],
    ),
    *link("operation_id", operation.name, optional=True),
    col("match_type"),
    opt("proposed_bid", NUM),
    *currency(),
    col("actor_ref"),
    col("reason", sa.Text),
    col("decided_at", TS),
    opt("executed_at", TS),
    opt("confirmed_at", TS),
    col("status"),
    check("kind IN ('promote','exclude','reuse')"),
    check("kind <> 'exclude' OR proposed_bid IS NULL"),
    check("kind <> 'promote' OR match_type='exact'"),
    check("confirmed_at IS NULL OR (executed_at IS NOT NULL AND confirmed_at>=executed_at)"),
    check("proposed_bid >= 0 AND executed_at >= decided_at AND confirmed_at >= decided_at"),
    unique("operation_id", "id"),
    unique("term_id", "id"),
    sa.Index("ix_ads_term_destination", SRC, "term_id", "campaign_ref", "decided_at"),
)
table(
    "bridge_ads_term_action_source",
    "Multiple source observations per term decision",
    col("action_id", sa.Uuid),
    sa.ForeignKeyConstraint(
        [SRC, "term_id", "action_id"], [action.name + "." + k for k in (SRC, "term_id", "id")]
    ),
    *campaign_ref(),
    *group_ref(),
    term(),
    opt("source_target_id"),
    *link("source_event_id", "biz_kw_source_event", optional=True),
    product(optional=True),
    col("evidence_key", sa.Text),
    col("window_start_la", sa.Date),
    col("window_end_la", sa.Date),
    col("observed_at", TS),
    col("evidence", JSONB),
    unique("action_id", "evidence_key"),
    check("window_end_la >= window_start_la"),
    sa.Index("ix_ads_term_origin", SRC, "term_id", "campaign_ref", "window_end_la"),
)
table(
    "fact_ads_action_review",
    "Versioned before and after observations with confounders",
    *link("operation_id", operation.name),
    opt("term_action_id", sa.Uuid),
    sa.ForeignKeyConstraint(
        [SRC, "operation_id", "term_action_id"],
        [action.name + "." + k for k in (SRC, "operation_id", "id")],
    ),
    col("baseline_start_la", sa.Date),
    col("start_date_la", sa.Date),
    col("window_days", sa.Integer),
    col("as_of", TS),
    col("baseline", JSONB),
    col("outcome", JSONB),
    obj("confounders"),
    opt("confidence", NUM),
    check("window_days>0 AND start_date_la>baseline_start_la AND confidence BETWEEN 0 AND 1"),
    unique("operation_id", "window_days", "as_of"),
)

incident = table(
    "biz_ads_incident",
    "Eligibility, spend anomaly or delivery failure case",
    col("scope_key"),
    col("kind"),
    col("status"),
    col("detected_at", TS),
    opt("resolved_at", TS),
    opt("owner_ref"),
    obj("evidence"),
    opt("last_impression_at", TS),
    check("resolved_at >= detected_at"),
    sa.Index("ix_ads_cases", SRC, "status", "owner_ref"),
)
table(
    "audit_ads_incident_event",
    "Investigation, reassignment and resolution history",
    *link("incident_id", incident.name),
    col("actor_ref"),
    col("occurred_at", TS),
    col("kind"),
    col("note", sa.Text),
    obj("evidence"),
    sa.Index("ix_ads_case_events", SRC, "incident_id", "occurred_at"),
)
table(
    "biz_ads_view_filter",
    "Source-specific filter and order for an existing user table view",
    sa.Column(
        "view_id", sa.Uuid, sa.ForeignKey("user_table_views.id", ondelete="CASCADE"), nullable=False
    ),
    obj("filters"),
    col("sort_order", JSONB, default="'[]'::jsonb"),
    col("updated_at", TS, default="now()"),
    unique("view_id"),
    check("jsonb_typeof(filters)='object' AND jsonb_typeof(sort_order)='array'"),
)

TABLES = tuple(t for t in metadata.sorted_tables if t.name not in EXTERNAL)
